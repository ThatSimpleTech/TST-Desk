// @vitest-environment jsdom
//
// Switching chats shows the chat once, whole (TD-5511). The real connection,
// stores and chat pane, over a socket the test answers for. What the owner
// saw: every switch played the conversation back from its first message.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import ChatPane from "./components/chat/ChatPane.svelte";
import { chat, selectSession } from "./chat-store.svelte.js";
import { attachToSession, connectRemote, disconnect, onDaemonEvent } from "./connection-status.svelte.js";
import { jumpToTurn } from "./chat-jump.svelte.js";
import { FIRST_FRAME_MS, QUIET_MS, STALL_MS } from "./replay-hold";
import { liveActivity, resetSessions, selectRow, sessions, startSessions } from "./sessions.svelte.js";
import type { DaemonEventUnion } from "./protocol";

class FakeSocket {
  static last: FakeSocket;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readyState = 1;
  sent: { type: string; session_id?: string; from_seq?: number }[] = [];
  constructor() {
    FakeSocket.last = this;
  }
  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }
  close(): void {
    this.onclose?.();
  }
  attached(): { session_id?: string; from_seq?: number }[] {
    return this.sent.filter((m) => m.type === "attach");
  }
}

const SESSIONS = ["one", "two"];
let app: ReturnType<typeof mount> | null = null;

/** One frame, and whatever the window redraws for it. */
function serve(...frames: unknown[]): void {
  for (const frame of frames) {
    FakeSocket.last.onmessage?.({ data: JSON.stringify(frame) });
    flushSync();
  }
}

function log(id: string, turns: number): DaemonEventUnion[] {
  const out: DaemonEventUnion[] = [];
  let seq = 0;
  for (let t = 1; t <= turns; t++) {
    out.push(
      { type: "user_turn", session_id: id, turn_id: `${id}-t${t}`, content: `${id} ask ${t}`, seq: ++seq },
      { type: "assistant_delta", session_id: id, delta: `${id} answer `, seq: ++seq },
      { type: "assistant_delta", session_id: id, delta: `${t}`, seq: ++seq },
      {
        type: "turn_complete",
        session_id: id,
        tokens: 1,
        cost: 0,
        tier: "brain",
        duration: 1,
        failed: false,
        error_code: null,
        seq: ++seq,
      },
    );
  }
  return out;
}

/** `seq` names the last event the replay sent. */
const done = (id: string, seq = 1) => ({ type: "replay_done", session_id: id, seq, message_ids: true });
const list = () => document.querySelector(".list-wrap");
const opening = () => document.querySelector(".opening");
const greeting = () => document.querySelector(".greeting");

const HELLO = { type: "hello_ack", version: 1, message_ids: true };

/** The socket goes away, and stays away for this long. */
async function offline(ms: number, meanwhile = (): void => {}): Promise<void> {
  const gone = FakeSocket.last;
  gone.onclose?.();
  meanwhile();
  flushSync();
  await vi.advanceTimersByTimeAsync(ms);
  expect(FakeSocket.last).not.toBe(gone);
}

function online(): void {
  FakeSocket.last.onopen?.();
  serve(HELLO);
}

/** Every frame is heard, and none of them shows a part of the chat. */
function serveUnseen(frames: unknown[]): void {
  for (const frame of frames) {
    serve(frame);
    expect(list()).toBeNull();
    expect(greeting()).toBeNull();
    expect(opening()).not.toBeNull();
  }
}

async function start(running?: string): Promise<void> {
  app = mount(ChatPane, { target: document.body });
  flushSync();
  expect(connectRemote("ws://127.0.0.1:4567", "token")).toBe(true);
  await vi.waitFor(() => expect(FakeSocket.last?.onopen).toBeTruthy());
  FakeSocket.last.onopen?.();
  serve(HELLO);
  serve({
    type: "session_list",
    seq: 1,
    sessions: SESSIONS.map((id) => ({
      session_id: id,
      workspace_path: `/work/${id}`,
      state: running === id ? "running" : "idle",
      busy: running === id,
      created_at: "2026-10-14T10:00:00Z",
      updated_at: "2026-10-14T10:00:00Z",
      event_count: 8,
      archived: false,
      starred: false,
    })),
  });
}

function open(id: string): void {
  selectSession(id, "idle");
  flushSync();
}

beforeEach(() => {
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
  );
  const data = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => data.get(key) ?? null,
      setItem: (key: string, value: string) => void data.set(key, value),
      removeItem: (key: string) => void data.delete(key),
      clear: () => data.clear(),
      key: (index: number) => [...data.keys()][index] ?? null,
      get length() {
        return data.size;
      },
    },
  });
});

afterEach(() => {
  if (app !== null) unmount(app);
  app = null;
  disconnect();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

describe("switching chats (TD-5511)", () => {
  it("shows nothing of the conversation until all of it is here", async () => {
    await start();
    open("one");
    serve(...log("one", 3), done("one"));
    expect(chat.messages).toHaveLength(6);
    expect(list()).not.toBeNull();

    open("two");
    for (const event of log("two", 4)) {
      serve(event);
      expect(chat.messages).toHaveLength(0);
      expect(list()).toBeNull();
      expect(greeting()).toBeNull();
      expect(opening()).not.toBeNull();
    }
    serve(done("two"));
    expect(opening()).toBeNull();
    expect(list()).not.toBeNull();
    expect(chat.messages.map((m) => m.text).slice(-2)).toEqual(["two ask 4", "two answer 4"]);
    expect(chat.caughtUp).toBe(true);
  });

  it("follows the chat live from there", async () => {
    await start();
    open("one");
    serve(...log("one", 1), done("one"));
    serve({ type: "user_turn", session_id: "one", turn_id: "n", content: "new ask", seq: 5 });
    serve({ type: "assistant_delta", session_id: "one", delta: "new", seq: 6 });
    expect(chat.messages.at(-1)?.text).toBe("new");
    serve({ type: "assistant_delta", session_id: "one", delta: " answer", seq: 7 });
    expect(chat.messages.at(-1)?.text).toBe("new answer");
  });

  it("loses nothing when left partway and opened again", async () => {
    await start();
    open("one");
    const one = log("one", 3);
    serve(...one.slice(0, 5));
    open("two");
    serve(...one.slice(5), done("one")); // was already on its way
    expect(chat.messages).toHaveLength(0);
    serve(...log("two", 1), done("two"));
    expect(chat.messages.map((m) => m.text)).toEqual(["two ask 1", "two answer 1"]);

    open("one");
    expect(FakeSocket.last.sent.filter((m) => m.type === "attach").at(-1)).toMatchObject({
      session_id: "one",
      from_seq: 1,
    });
    serve(...one, done("one"));
    expect(chat.messages).toHaveLength(6);
    expect(list()).not.toBeNull();
  });

  it("still tells other parts of the window about other chats meanwhile", async () => {
    await start();
    const heard: string[] = [];
    const off = onDaemonEvent((event) => void heard.push(event.type));
    open("two");
    serve(log("two", 1)[0]);
    serve({ type: "session_list", seq: 2, sessions: [] });
    off();
    expect(heard).toContain("session_list");
    expect(heard).not.toContain("user_turn");
  });

  it("shows a chat clicked with no connection once, when it is back", async () => {
    await start();
    vi.useFakeTimers();
    await offline(FIRST_FRAME_MS * 2, () => open("two"));
    flushSync();
    expect(opening()).not.toBeNull();
    online();
    expect(FakeSocket.last.attached()).toMatchObject([{ session_id: "two", from_seq: 1 }]);
    serveUnseen(log("two", 3));
    serve(done("two", 12));
    expect(chat.messages).toHaveLength(6);
    expect(list()).not.toBeNull();
  });

  it("goes on with a chat that lost its connection partway", async () => {
    await start();
    vi.useFakeTimers();
    open("two");
    const two = log("two", 4);
    serveUnseen(two.slice(0, 5));
    await offline(STALL_MS * 2);
    expect(list()).toBeNull();
    online();
    expect(FakeSocket.last.attached()).toMatchObject([{ session_id: "two", from_seq: 6 }]);
    serveUnseen(two.slice(5));
    serve(done("two", 16));
    expect(chat.messages.map((m) => m.text).slice(0, 2)).toEqual(["two ask 1", "two answer 1"]);
    expect(chat.messages).toHaveLength(8);
    expect(list()).not.toBeNull();
  });

  it("is not hurried by the rest of a long chat that was left", async () => {
    await start();
    vi.useFakeTimers();
    open("one");
    const one = log("one", 10);
    serve(...one.slice(0, 4));
    open("two");
    for (const event of one.slice(4)) {
      vi.advanceTimersByTime(500);
      serveUnseen([event]);
    }
    serve(done("one", 40));
    serveUnseen(log("two", 3));
    serve(done("two", 12));
    expect(chat.messages.map((m) => m.text).slice(-1)).toEqual(["two answer 3"]);
  });

  it("does not keep back, or lose, the answer to something asked before", async () => {
    await start();
    const heard: string[] = [];
    const off = onDaemonEvent((event) => void heard.push(event.type));
    open("two");
    serve(log("two", 1)[0]);
    serve({ type: "error", code: "over_budget", message: "no", session_id: "two", message_id: "m" });
    off();
    expect(heard).toEqual(["error"]);
  });

  it("goes on calling a running chat working while it opens, and after", async () => {
    const stop = startSessions();
    await start("two");
    const two = () => liveActivity(sessions.rows.find((row) => row.sessionId === "two")!);
    selectRow("one");
    flushSync();
    serve(...log("one", 1), done("one", 4));
    selectRow("two");
    flushSync();
    serveUnseen(log("two", 2).slice(0, -1));
    expect(two()).toBe("working");
    selectRow("one");
    flushSync();
    expect(two()).toBe("working");
    stop();
    resetSessions();
  });

  it("lets go of a half-opened chat when the window disconnects", async () => {
    await start();
    vi.useFakeTimers();
    open("two");
    serve(...log("two", 2));
    const heard: string[] = [];
    const off = onDaemonEvent((event) => void heard.push(event.type));
    disconnect();
    vi.advanceTimersByTime(STALL_MS * 2);
    flushSync();
    off();
    expect(opening()).toBeNull();
    expect(heard).toEqual([]);
  });

  it("does not hide a chat it already follows", async () => {
    await start();
    open("one");
    serve(...log("one", 2), done("one", 8));
    attachToSession("one");
    flushSync();
    expect(opening()).toBeNull();
    expect(list()).not.toBeNull();
  });

  it("opens a chat of an engine that does not say when a replay ends", async () => {
    await start();
    serve({ type: "hello_ack", version: 1 });
    vi.useFakeTimers();
    open("two");
    serve(...log("two", 2));
    expect(list()).toBeNull();
    vi.advanceTimersByTime(QUIET_MS);
    flushSync();
    expect(chat.messages).toHaveLength(4);
    expect(list()).not.toBeNull();
  });

  it("gives an empty chat its greeting", async () => {
    await start();
    open("two");
    expect(greeting()).toBeNull();
    serve(done("two", 0));
    expect(greeting()).not.toBeNull();
    expect(opening()).toBeNull();
  });

  it("starts each chat at its end, whatever it was asked to scroll to before", async () => {
    const asked: ScrollToOptions[] = [];
    const real = Element.prototype.scrollTo;
    Element.prototype.scrollTo = function (options?: ScrollToOptions | number): void {
      if (typeof options === "object") asked.push(options);
    };
    try {
      await start();
      open("one");
      serve(...log("one", 3), done("one", 12));
      jumpToTurn("one-t1");
      flushSync();
      expect(asked.at(-1)?.top).toBe(0);
      open("two");
      serve(...log("two", 3), done("two", 12));
      asked.length = 0;
      open("one");
      serve(...log("one", 3), done("one", 12));
      expect(list()).not.toBeNull();
      expect(asked.filter((options) => options.top === 0)).toEqual([]);
    } finally {
      Element.prototype.scrollTo = real;
    }
  });
});
