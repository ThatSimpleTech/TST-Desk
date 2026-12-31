// @vitest-environment jsdom
//
// Switching chats shows the chat once, whole (TD-5511). The real connection,
// stores and chat pane, over a socket the test answers for. What the owner
// saw: every switch played the conversation back from its first message.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import ChatPane from "./components/chat/ChatPane.svelte";
import { chat, loadPart, retryLastUserMessage, selectSession, sendUserMessage } from "./chat-store.svelte.js";
import { attachToSession, connectRemote, disconnect, onDaemonEvent } from "./connection-status.svelte.js";
import { jumpToTurn } from "./chat-jump.svelte.js";
import { FIRST_FRAME_MS, HOLD_MS, QUIET_MS, STALL_MS } from "./replay-hold";
import { liveActivity, resetSessions, selectRow, sessions, startSessions } from "./sessions.svelte.js";
import { resetOsNotify, setWindowFocused, startOsNotify } from "./os-notify.svelte.js";
import type { DaemonEventUnion } from "./protocol";

class FakeSocket {
  static last: FakeSocket;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readyState = 1;
  sent: { type: string; session_id?: string; from_seq?: number; message_id?: string; user_index?: number }[] = [];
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

/** The same events, in a log that starts after `seq`. */
const later = (events: DaemonEventUnion[], seq: number): DaemonEventUnion[] =>
  events.map((event) => ({ ...event, seq: (event.seq ?? 0) + seq }) as DaemonEventUnion);

// A long chat: five turns before the first one its log still has.
const TRIMMED = { type: "log_trimmed", session_id: "two", requested_from_seq: 1, earliest_seq: 101, seq: 1 };
const HISTORY = {
  type: "conversation_history",
  session_id: "two",
  seq: 1,
  user_turns: 5,
  truncated: false,
  messages: [0, 1, 2, 3, 4].flatMap((turn) => [
    { role: "user", text: `old ask ${turn}`, tools: [], user_index: turn, folded_turns: 0 },
    { role: "assistant", text: `old answer ${turn}`, tools: [], user_index: null, folded_turns: 0 },
  ]),
};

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

  it("and while nothing of it has come at all", async () => {
    const stop = startSessions();
    await start("two");
    const activity = (id: string) => liveActivity(sessions.rows.find((row) => row.sessionId === id)!);
    selectRow("one");
    flushSync();
    serve(...log("one", 1), done("one", 4));
    vi.useFakeTimers();
    selectRow("two");
    flushSync();
    vi.advanceTimersByTime(FIRST_FRAME_MS + 1_000);
    flushSync();
    expect(opening()).toBeNull();
    expect(activity("two")).toBe("working");
    selectRow("one");
    flushSync();
    expect(activity("two")).toBe("working");

    // A message sent from here says more than the list.
    expect(activity("one")).not.toBe("working");
    expect(sendUserMessage("go on")).toBe(true);
    expect(activity("one")).toBe("working");
    selectRow("two");
    flushSync();
    expect(activity("one")).toBe("working");
    stop();
    resetSessions();
  });

  it("keeps out an older part still on its way from the last time", async () => {
    await start();
    vi.useFakeTimers();
    open("two");
    serve(TRIMMED);
    open("one");
    open("two");
    serveUnseen([HISTORY]);
    for (const event of later(log("two", 12), 100)) {
      vi.advanceTimersByTime(3_500);
      serveUnseen([event]);
    }
    serveUnseen([TRIMMED, HISTORY, ...later(log("two", 3), 100)]);
    serve(done("two", 112));
    expect(chat.messages).toHaveLength(16);
    expect(list()).not.toBeNull();
  });

  it("is not started partway by a late answer about the chat that was left", async () => {
    const stack = (id: string) => ({ type: "instruction_stack", session_id: id, seq: 1, layers: [] });
    await start();
    const two = log("two", 4);
    open("two");
    serve(...two.slice(0, 5));
    open("one");
    serve(...two.slice(5), done("two", 16), stack("two"));
    open("two");
    expect(FakeSocket.last.attached().at(-1)).toMatchObject({ session_id: "two", from_seq: 1 });
    open("one");
    open("two");
    serve(stack("two"));
    serveUnseen(two);
    serve(done("two", 16));
    expect(chat.messages).toHaveLength(8);
    expect(chat.messages[0].text).toBe("two ask 1");
  });

  it("is not played back, or doubled, by pairing again", async () => {
    await start();
    open("two");
    const two = log("two", 4);
    serve(...two.slice(0, 12), done("two", 12));
    vi.useFakeTimers();
    await offline(STALL_MS);
    FakeSocket.last.onopen?.();
    serve({ type: "error", code: "auth_failed", message: "no", session_id: null, seq: 1 });
    const refused = FakeSocket.last;
    expect(connectRemote("ws://127.0.0.1:4567", "another")).toBe(true);
    await vi.advanceTimersByTimeAsync(0);
    expect(FakeSocket.last).not.toBe(refused);
    online();
    expect(FakeSocket.last.attached()).toMatchObject([{ session_id: "two", from_seq: 13 }]);
    serve(...two.slice(12), done("two", 16));
    expect(chat.messages.map((m) => m.text)).toEqual(
      [1, 2, 3, 4].flatMap((n) => [`two ask ${n}`, `two answer ${n}`]),
    );
  });

  it("goes on opening after pairing again", async () => {
    await start();
    open("two");
    const two = log("two", 4);
    serveUnseen(two.slice(0, 5));
    vi.useFakeTimers();
    await offline(STALL_MS);
    FakeSocket.last.onopen?.();
    serve({ type: "error", code: "auth_failed", message: "no", session_id: null, seq: 1 });
    expect(connectRemote("ws://127.0.0.1:4567", "another")).toBe(true);
    await vi.advanceTimersByTimeAsync(0);
    online();
    expect(FakeSocket.last.attached()).toMatchObject([{ session_id: "two", from_seq: 6 }]);
    serveUnseen(two.slice(5));
    serve(done("two", 16));
    expect(chat.messages).toHaveLength(8);
  });

  it("opens in one step on a paired computer that was asleep", async () => {
    const id = "two:mch_0123456789ab";
    await start();
    vi.useFakeTimers();
    open(id);
    vi.advanceTimersByTime(FIRST_FRAME_MS * 3);
    flushSync();
    serveUnseen(log(id, 3));
    serve(done(id, 12));
    expect(chat.messages).toHaveLength(6);
  });

  describe("rings for what still waits in it, not for its past:", () => {
    const rung: string[] = [];
    let stopNotify = (): void => {};
    const settle = async (): Promise<void> => {
      for (let i = 0; i < 20; i++) await Promise.resolve();
    };
    const about = (type: string, id: string, seq: number, rest: object = {}) => ({
      type,
      session_id: "two",
      tool_call_id: id,
      seq,
      ...rest,
    });
    const ask = (id: string, seq: number, summary = `run ${id}`) =>
      about("approval_request", id, seq, {
        tool_name: "shell",
        arguments: {},
        decision_class: "B",
        summary,
        reason: "class B",
      });
    const result = (id: string, seq: number) =>
      about("tool_result", id, seq, { tool_name: "shell", status: "ok", content: "" });

    beforeEach(async () => {
      rung.length = 0;
      stopNotify = startOsNotify({
        isPermissionGranted: async () => {
          await Promise.resolve();
          return true;
        },
        requestPermission: async () => "granted",
        send: async (notice) => void rung.push(`${notice.title}: ${notice.body}`),
      });
      await start();
      open("two");
      setWindowFocused(false);
    });

    afterEach(() => {
      stopNotify();
      resetOsNotify();
    });

    it("answered, running and waiting calls", async () => {
      const runs = about("shell_output", "runs", 16, { stream: "stdout", chunk: "." });
      serve(...log("two", 3), ask("old", 13), result("old", 14), ask("runs", 15), runs, ask("new", 17), done("two", 17));
      await settle();
      expect(rung).toEqual([expect.stringContaining("run new")]);

      serve(result("new", 18), { ...log("two", 1)[3], seq: 19 });
      await settle();
      expect(rung).toHaveLength(2);
      expect(rung[1]).toContain("Turn complete");
    });

    it("a call that was answered and runs without a word yet", async () => {
      serve(...log("two", 3), ask("quiet", 13), about("approval_answered", "quiet", 14, { outcome: "approved" }), ask("new", 15), done("two", 15));
      await settle();
      expect(rung).toEqual([expect.stringContaining("run new")]);
    });

    it("a model that numbers its calls from 0 in every turn", async () => {
      const [asked, said, , over] = log("two", 1);
      serve(asked, said, ask("call_0", 3, "ls docs"), result("call_0", 4), { ...over, seq: 5 });
      serve({ ...asked, user_index: 1, seq: 6 }, ask("call_0", 7, "make clean"), done("two", 7));
      await settle();
      expect(rung).toEqual([expect.stringContaining("make clean")]);
    });

    it("a message that joined the turn while it waited", async () => {
      const [asked] = log("two", 1);
      serve(asked, ask("run-abc/call_0", 2, "npm install"));
      serve({ ...asked, content: "also this", user_index: 1, steer: { turn_id: "t", step: 1, after_tool_call_ids: [] }, seq: 3 }, done("two", 3));
      await settle();
      expect(rung).toEqual([expect.stringContaining("npm install")]);
    });

    it("two calls side by side", async () => {
      serve(log("two", 1)[0], ask("a", 2), ask("b", 3), done("two", 3));
      await settle();
      expect(rung).toEqual([expect.stringContaining("run a"), expect.stringContaining("run b")]);
    });
  });

  it("does not play back when a changed instruction file is in the rest of the replay before", async () => {
    const id = "two:mch_0123456789ab";
    const all = log(id, 20);
    const stack = { type: "instruction_stack", session_id: id, seq: 10, layers: [] };
    const frames = [...all.slice(0, 9), stack, ...all.slice(9).map((e) => ({ ...e, seq: e.seq + 1 }))];
    await start();
    vi.useFakeTimers();
    open(id);
    serve(...frames.slice(0, 5));
    open("one");
    open(id);
    for (const frame of frames.slice(5)) {
      serveUnseen([frame]);
      vi.advanceTimersByTime(QUIET_MS / 20);
    }
    serveUnseen(frames);
    serve(done(id, 81));
    expect(chat.messages).toHaveLength(40);
  });

  it.each([false, true])("has its older part when cut off just before that, paired again: %s", async (again) => {
    await start();
    open("two");
    vi.useFakeTimers();
    serveUnseen([TRIMMED]);
    await offline(STALL_MS);
    if (again) {
      FakeSocket.last.onopen?.();
      serve({ type: "error", code: "auth_failed", message: "no", session_id: null, seq: 1 });
      expect(connectRemote("ws://127.0.0.1:4567", "another")).toBe(true);
      await vi.advanceTimersByTimeAsync(0);
    }
    online();
    expect(FakeSocket.last.attached()).toMatchObject([{ session_id: "two", from_seq: 1 }]);
    const rest = later(log("two", 3), 100);
    serveUnseen([TRIMMED, HISTORY, ...rest]);
    serve(done("two", 112));
    expect(chat.messages).toHaveLength(HISTORY.messages.length + 6);
    expect(chat.messages[0].text).toBe("old ask 0");
  });

  it.each([false, true])("asks for its older part again when the window comes back before it came, live: %s", async (live) => {
    await start();
    open("two");
    serveUnseen([TRIMMED]);
    window.dispatchEvent(new Event("focus"));
    expect(FakeSocket.last.attached().at(-1)).toMatchObject({ session_id: "two", from_seq: 1 });
    const rest = [HISTORY, ...later(log("two", 3), 100)];
    // A link that is still up sends the rest of the first replay as well.
    if (live) serve(...rest, done("two", 112));
    serve(TRIMMED, ...rest, done("two", 112));
    expect(chat.messages).toHaveLength(HISTORY.messages.length + 6);
    expect(chat.messages[0].text).toBe("old ask 0");
    window.dispatchEvent(new Event("focus"));
    expect(FakeSocket.last.attached().at(-1)).toMatchObject({ session_id: "two", from_seq: 113 });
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

describe("older messages that were asked for (TD-5597)", () => {
  it("come in front, and the reader stays where they were", async () => {
    const asked: ScrollToOptions[] = [];
    const real = Element.prototype.scrollTo;
    Element.prototype.scrollTo = function (options?: ScrollToOptions | number): void {
      if (typeof options === "object") asked.push(options);
    };
    try {
      await start();
      open("two");
      serve(TRIMMED, { ...HISTORY, truncated: true, older: "s7" }, ...later(log("two", 3), 100), done("two", 112));
      asked.length = 0;
      expect(loadPart(chat.messages[0].id)).toBe(true);
      expect(FakeSocket.last.sent.at(-1)).toEqual({ type: "load_history", session_id: "two", part: "s7" });
      flushSync();
      expect(asked).toEqual([]);
      const tall = vi.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(5000);
      const older = [0, 1, 2].map((n) => ({ role: "user", text: `older ${n}`, tools: [], user_index: null, folded_turns: 0 }));
      serve({ type: "history_part", session_id: "two", seq: 1, part: "s7", messages: older, older: null });
      expect(chat.messages.slice(0, 4).map((m) => m.text)).toEqual(["older 0", "older 1", "older 2", "old ask 0"]);
      expect(asked.at(-1)?.top).toBe(3 * 96); // a row that nobody measured counts 96
      tall.mockRestore();
    } finally {
      Element.prototype.scrollTo = real;
    }
  });
});

describe("a message sent while its chat opens (TD-5511)", () => {
  const texts = () => chat.messages.map((m) => m.text);
  const numbers = () => chat.messages.filter((m) => m.role === "user").map((m) => m.userIndex);
  const sentId = () => FakeSocket.last.sent.filter((m) => m.type === "user_message").at(-1)!.message_id!;
  const accepted = (id: string) => ({ type: "user_message_accepted", session_id: "two", message_id: id, seq: 1 });
  const turn = (id: string, content: string, seq: number) => ({
    type: "user_turn",
    session_id: "two",
    turn_id: id,
    content,
    seq,
  });

  async function openTwo(): Promise<void> {
    await start();
    open("one");
    serve(...log("one", 1), done("one", 4));
    open("two");
  }

  /** Sends "and now?" after so many of these frames. */
  function sendAfter(count: number, frames: unknown[]): string {
    serve(...frames.slice(0, count));
    expect(sendUserMessage("and now?")).toBe(true);
    const id = sentId();
    serve(...frames.slice(count));
    return id;
  }

  const long = [TRIMMED, HISTORY, ...later(log("two", 3), 100)];

  it.each([0, 1, 2, 7, long.length])("leaves a long chat whole and numbered, after %i frames", async (count) => {
    await openTwo();
    const id = sendAfter(count, long);
    serve(accepted(id), done("two", 112));
    expect(texts().slice(0, 2)).toEqual(["old ask 0", "old answer 0"]);
    expect(texts().slice(-3)).toEqual(["two ask 3", "two answer 3", "and now?"]);
    expect(chat.messages).toHaveLength(17);
    expect(numbers()).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8]);
    expect(chat.awaitingFirstToken).toBe(true);

    serve(turn(id, "and now?", 113));
    serve({ type: "assistant_delta", session_id: "two", delta: "new answer", seq: 114 });
    serve({ ...log("two", 1)[3], seq: 115 });
    expect(texts().slice(-2)).toEqual(["and now?", "new answer"]);
    expect(chat.messages).toHaveLength(18);
    expect(retryLastUserMessage()).toBe(true);
    expect(FakeSocket.last.sent.at(-1)).toMatchObject({ type: "fork_from", user_index: 8 });
  });

  it("does the same when nothing of the chat had come for a while", async () => {
    await start();
    vi.useFakeTimers();
    open("two");
    vi.advanceTimersByTime(FIRST_FRAME_MS);
    flushSync();
    sendAfter(0, []);
    flushSync();
    expect(texts()).toEqual(["and now?"]);
    expect(list()).not.toBeNull();
    serveUnseen(long);
    serve(done("two", 112));
    expect(texts().slice(-2)).toEqual(["two answer 3", "and now?"]);
    expect(numbers()).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8]);
  });

  it("does not cut a reply that is still being written in two", async () => {
    await openTwo();
    const running = log("two", 3).slice(0, -1);
    const id = sendAfter(5, running);
    serve(accepted(id), done("two", 11));
    expect(texts().slice(-3)).toEqual(["two ask 3", "and now?", "two answer 3"]);

    serve({ type: "assistant_delta", session_id: "two", delta: ", and more", seq: 12 });
    serve({ ...log("two", 1)[3], seq: 13 });
    serve(turn(id, "and now?", 14));
    expect(texts().slice(-3)).toEqual(["two ask 3", "two answer 3, and more", "and now?"]);
    expect(chat.messages.filter((m) => m.role === "assistant").every((m) => m.complete)).toBe(true);
    expect(numbers()).toEqual([0, 1, 2, 3]);
  });

  it("shows it once when its turn began before the chat was open", async () => {
    await openTwo();
    const id = sendAfter(3, log("two", 2));
    serve(accepted(id), turn(id, "and now?", 9));
    serve({ type: "assistant_delta", session_id: "two", delta: "yes", seq: 10 }, done("two", 10));
    expect(texts()).toEqual(["two ask 1", "two answer 1", "two ask 2", "two answer 2", "and now?", "yes"]);
    expect(numbers()).toEqual([0, 1, 2]);
  });

  it("does not take an earlier message with the same words for it", async () => {
    await openTwo();
    const id = sendAfter(0, [turn("t1", "and now?", 1), ...log("two", 1).slice(1)]);
    serve(accepted(id), done("two", 4));
    expect(texts()).toEqual(["and now?", "two answer 1", "and now?"]);
    serve(turn(id, "and now?", 5));
    expect(texts()).toEqual(["and now?", "two answer 1", "and now?"]);
    expect(numbers()).toEqual([0, 1]);
  });

  it("is not lost by leaving again at once", async () => {
    await openTwo();
    sendAfter(2, log("two", 2).slice(0, 4));
    open("one");
    serve(...log("one", 1), done("one", 4));
    expect(texts()).toEqual(["one ask 1", "one answer 1"]);
    open("two");
    serve(...log("two", 2), done("two", 8));
    expect(texts().slice(-2)).toEqual(["two answer 2", "and now?"]);
  });

  it.each([false, true])("stands once in an older engine's chat, its turn begun meanwhile: %s", async (begun) => {
    await start();
    serve({ type: "hello_ack", version: 1 });
    vi.useFakeTimers();
    open("two");
    sendAfter(3, log("two", 2));
    if (begun) serve(turn("its-own-id", "and now?", 9));
    vi.advanceTimersByTime(QUIET_MS);
    flushSync();
    expect(texts().slice(-2)).toEqual(["two answer 2", "and now?"]);
    if (!begun) serve(turn("its-own-id", "and now?", 9));
    expect(texts()).toHaveLength(5);
    expect(numbers()).toEqual([0, 1, 2]);
  });

  const held = (seq: number, ...entries: [string, string][]) => ({
    type: "queued_messages",
    session_id: "two",
    seq,
    messages: entries.map(([id, content]) => ({ queued_id: id, content, images_dropped: 0 })),
  });

  it.each([false, true])("is only in the held list after an engine restart, removed since: %s", async (removed) => {
    await openTwo();
    vi.useFakeTimers();
    const id = sendAfter(0, []);
    await offline(STALL_MS);
    online();
    serve(...log("two", 2), held(9, [id, "and now?"]));
    if (removed) serve(held(10));
    serve(done("two", removed ? 10 : 9));
    expect(chat.held.map((row) => row.text)).toEqual(removed ? [] : ["and now?"]);
    expect(texts()).toEqual(["two ask 1", "two answer 1", "two ask 2", "two answer 2"]);
    expect(chat.awaitingFirstToken).toBe(false);
  });

  it("waits for nothing in a chat that has failed meanwhile", async () => {
    await openTwo();
    const id = sendAfter(3, log("two", 2));
    serve(accepted(id), { type: "session_state", session_id: "two", state: "failed", seq: 9 }, done("two", 9));
    expect(texts().slice(-1)).toEqual(["and now?"]);
    expect(chat.awaitingFirstToken).toBe(false);
  });

  it("stands once when the log no longer has the start of its turn", async () => {
    await openTwo();
    const id = sendAfter(0, []);
    const known = { role: "user", text: "and now?", tools: [], user_index: 5, folded_turns: 0 };
    serve(accepted(id), TRIMMED, { ...HISTORY, user_turns: 6, messages: [...HISTORY.messages, known] });
    serve({ type: "assistant_delta", session_id: "two", delta: "a long reply", seq: 101 });
    serve({ ...log("two", 1)[3], seq: 102 }, done("two", 102));
    expect(texts().slice(-2)).toEqual(["and now?", "a long reply"]);
    expect(texts().filter((text) => text === "and now?")).toHaveLength(1);
    expect(chat.awaitingFirstToken).toBe(false);
  });

  it("does not empty a chat whose older part comes late", async () => {
    const id = "two:mch_0123456789ab";
    const there = (frame: object) => ({ ...frame, session_id: id });
    await start();
    vi.useFakeTimers();
    open(id);
    serve(there(TRIMMED));
    vi.advanceTimersByTime(QUIET_MS);
    flushSync();
    sendAfter(0, []);
    serve(there(HISTORY), ...later(log("two", 3), 100).map(there));
    expect(texts().slice(0, 2)).toEqual(["old ask 0", "old answer 0"]);
    expect(numbers().slice().sort((a, b) => a! - b!)).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8]);
  });

  it("is found by its words when the engine names no ids", async () => {
    await openTwo();
    const old = (seq: number) => ({ type: "replay_done", session_id: "two", seq });
    const running = log("two", 3).slice(0, -1);
    sendAfter(5, running);
    serve(old(11));
    serve({ ...log("two", 1)[3], seq: 12 }, turn("its-own-id", "and now?", 13));
    expect(texts().slice(-3)).toEqual(["two ask 3", "two answer 3", "and now?"]);
    expect(texts().filter((text) => text === "and now?")).toHaveLength(1);
    expect(numbers()).toEqual([0, 1, 2, 3]);
  });

  it.each([500, 1500, 5000])("is found by its words when the engine never says that a replay ends, after %i ms", async (ms) => {
    await start();
    serve({ type: "hello_ack", version: 1 });
    vi.useFakeTimers();
    open("two");
    serve(...log("two", 3).slice(0, -2));
    let seq = 10;
    const write = (until: number) => {
      for (let at = 0; at < until; at += 500) {
        vi.advanceTimersByTime(500);
        serve({ type: "assistant_delta", session_id: "two", delta: ".", seq: ++seq });
      }
    };
    write(ms);
    sendAfter(0, []);
    write(HOLD_MS);
    serve({ ...log("two", 1)[3], seq: ++seq }, turn("its-own-id", "and now?", ++seq));
    expect(texts().filter((text) => text === "and now?")).toHaveLength(1);
    expect(texts().at(-1)).toBe("and now?");
    expect(numbers()).toEqual([0, 1, 2, 3]);
  });

  it("two in a row are found by their words there too", async () => {
    await start();
    serve({ type: "hello_ack", version: 1 });
    vi.useFakeTimers();
    open("two");
    serve(...log("two", 1));
    vi.advanceTimersByTime(HOLD_MS);
    flushSync();
    expect(sendUserMessage("first")).toBe(true);
    expect(sendUserMessage("second")).toBe(true);
    flushSync();
    serve(turn("a", "first", 5), { ...log("two", 1)[3], seq: 6 }, turn("b", "second", 7));
    expect(texts()).toEqual(["two ask 1", "two answer 1", "first", "second"]);
    expect(numbers()).toEqual([0, 1, 2]);
  });

  describe("and a paired computer has yet to say that it knows ids:", () => {
    const id = "two:mch_0123456789ab";
    const there = (frame: object) => ({ ...frame, session_id: id });
    const file = { name: "n.txt", mime: "text/plain", bytes: new Uint8Array([104, 105]) };
    const rows = () => chat.messages.filter((m) => m.role === "user").map((m) => [m.userIndex, m.text, m.attachments?.length ?? 0]);

    /** Four questions, a pause after `before` of them, and ours sent in it. */
    async function sendInPause(before: number, same: object, files: unknown[] = []): Promise<string> {
      await start();
      vi.useFakeTimers();
      open(id);
      const all = log("two", 4).map(there);
      Object.assign(all[8], { content: "go on" }, same);
      serve(...all.slice(0, before * 4));
      vi.advanceTimersByTime(QUIET_MS);
      flushSync();
      expect(sendUserMessage("go on", files as never)).toBe(true);
      serve(...all.slice(before * 4));
      return sentId();
    }

    const seconds = (ago: number) => ({ ts: Date.now() / 1000 - ago });
    const longer = "go on\n\nand add the tests";
    it.each([
      ["with no time", 1, () => ({}), "go on"],
      ["with no time, the next one", 2, () => ({}), "go on"],
      ["asked 40 s ago", 1, () => seconds(40), "go on"],
      ["asked an hour ago, the next one", 2, () => seconds(3600), "go on"],
      ["that says more", 1, () => ({ content: longer }), longer],
      ["that says more, the next one", 2, () => ({ content: longer }), longer],
    ] as const)("an earlier question with the same words stays, %s", async (_, before, same, text) => {
      const mine = await sendInPause(before, same(), [file]);
      const asked = [[0, "two ask 1", 0], [1, "two ask 2", 0], [2, text, 0], [3, "two ask 4", 0]];
      serve(there(done("two", 16)), there(accepted(mine)));
      expect(rows()).toEqual([...asked, [4, "go on", 1]]);
      expect(texts().at(-1)).toBe("go on");
      expect(chat.awaitingFirstToken).toBe(true);

      serve(there({ ...turn(mine, "go on\n\nhi", 17), typed: "go on", attachments: [{ name: "n.txt", size: 2 }] }));
      serve(there({ type: "assistant_delta", session_id: "two", delta: "new answer", seq: 18 }));
      expect(rows()).toEqual([...asked, [4, "go on", 1]]);
      expect(texts().slice(4, 6)).toEqual([text, "two answer 3"]);
      expect(texts().slice(-2)).toEqual(["go on", "new answer"]);
    });

    it("one from an hour ago stays too, ours in its place until its turn", async () => {
      const mine = await sendInPause(1, seconds(3600), [file]);
      serve(there(done("two", 16)), there(accepted(mine)));
      expect(rows().map(([at]) => at)).toEqual([0, 4, 1, 2, 3]);
      serve(there(turn(mine, "go on", 17)));
      expect(rows().map(([at, , files]) => [at, files])).toEqual([[0, 0], [1, 0], [2, 0], [3, 0], [4, 1]]);
      expect(texts().slice(4, 6)).toEqual(["go on", "two answer 3"]);
    });

    const kept = [[0, "two ask 1", 0], [1, "two ask 2", 0], [2, "go on", 0], [3, "two ask 4", 0]];

    it.each([0, 40, 3600])("a message that engine holds is only in the held list, an earlier one asked %i s ago", async (ago) => {
      const mine = await sendInPause(1, ago === 0 ? {} : seconds(ago));
      serve(there(held(17, [mine, "go on"])), there(done("two", 17)));
      expect(rows()).toEqual(kept);
      expect(chat.awaitingFirstToken).toBe(false);
      serve(there(held(18)), there(turn(mine, "go on", 19)));
      expect(rows()).toEqual([...kept, [4, "go on", 0]]);
    });

    it("a refused message is only back in the composer", async () => {
      const mine = await sendInPause(1, {}, [file]);
      serve(there({ type: "error", code: "machine_unreachable", message: "Gone.", in_reply_to: "user_message", message_id: mine }));
      serve(there(done("two", 16)));
      expect(rows()).toEqual(kept);
      expect(chat.draft).toBe("go on");
      expect(chat.awaitingFirstToken).toBe(false);
    });

    it.each([1, 2])("also when ours was accepted, and begun, before that, after %i questions", async (before) => {
      await start();
      vi.useFakeTimers();
      open(id);
      const all = log("two", 3).map(there);
      Object.assign(all[8], { content: "go on" });
      serve(...all.slice(0, before * 4));
      vi.advanceTimersByTime(QUIET_MS);
      flushSync();
      expect(sendUserMessage("go on")).toBe(true);
      const mine = sentId();
      serve(there(accepted(mine)), ...all.slice(before * 4), there(turn(mine, "go on", 13)));
      serve(there({ type: "assistant_delta", session_id: "two", delta: "new answer", seq: 14 }), there(done("two", 14)));
      expect(rows()).toEqual([[0, "two ask 1", 0], [1, "two ask 2", 0], [2, "go on", 0], [3, "go on", 0]]);
      expect(texts().slice(-4)).toEqual(["go on", "two answer 3", "go on", "new answer"]);
    });
  });

  it.each([false, true])("keeps its file as a chip when an old engine folds it into the words, shown: %s", async (shown) => {
    await start();
    serve({ type: "hello_ack", version: 1 });
    vi.useFakeTimers();
    open("two");
    serve(...log("two", 1));
    if (shown) vi.advanceTimersByTime(QUIET_MS);
    const file = { name: "n.txt", mime: "text/plain", bytes: new Uint8Array([104, 105]) };
    expect(sendUserMessage("and now?", [file as never])).toBe(true);
    serve(turn("its-own-id", "and now?\n\nn.txt:\nhi", 5));
    vi.advanceTimersByTime(QUIET_MS);
    flushSync();
    expect(texts()).toEqual(["two ask 1", "two answer 1", "and now?"]);
    expect(chat.messages[2].attachments).toMatchObject([{ name: "n.txt" }]);
  });

  it.each([
    ["the same words", "and now?", false],
    ["more words", "and now?\n\nadd the tests", false],
    ["the same words, no end of replay", "and now?", true],
  ])("with a file, leaves an earlier question without one as it was on an engine without ids: %s", async (_, asked, quiet) => {
    await start();
    serve({ type: "hello_ack", version: 1 });
    vi.useFakeTimers();
    open("two");
    const all = log("two", 3);
    Object.assign(all[4], { content: asked });
    serve(...all);
    const file = { name: "n.txt", mime: "text/plain", bytes: new Uint8Array([104, 105]) };
    expect(sendUserMessage("and now?", [file as never])).toBe(true);
    if (quiet) vi.advanceTimersByTime(QUIET_MS);
    else serve({ type: "replay_done", session_id: "two", seq: 12 });
    serve({ ...turn("its-own-id", "and now?\n\nhi", 13), typed: "and now?", attachments: [{ name: "n.txt", size: 2 }] });
    flushSync();
    const questions = chat.messages.filter((m) => m.role === "user");
    expect(questions.map((m) => [m.text, m.attachments?.length ?? 0])).toEqual([
      ["two ask 1", 0],
      [asked, 0],
      ["two ask 3", 0],
      ["and now?", 1],
    ]);
  });

  it("leaves an older question with the same words in place when it is held", async () => {
    await openTwo();
    vi.useFakeTimers();
    const id = sendAfter(0, []);
    await offline(STALL_MS);
    online();
    const messages = HISTORY.messages.map((m) => (m.user_index === 2 ? { ...m, text: "and now?" } : m));
    serve(TRIMMED, { ...HISTORY, messages }, ...later(log("two", 1), 100), held(105, [id, "and now?"]), done("two", 105));
    expect(chat.held.map((row) => row.text)).toEqual(["and now?"]);
    expect(texts().filter((text) => text === "and now?")).toHaveLength(1);
    expect(numbers()).toEqual([0, 1, 2, 3, 4, 5]);
  });

  describe("from the queue", () => {
    const running = (turns: number) => log("two", turns).slice(0, -1);
    const ended = (seq: number) => ({ ...log("two", 1)[3], seq });
    const wrote = () => FakeSocket.last.sent.filter((m) => m.type === "user_message").length;

    it.each([0, 3, 12])("stays there when its chat is left after %i frames", async (count) => {
      await openTwo();
      serve(...running(4), done("two", 15));
      expect(sendUserMessage("later 1")).toBe(true);
      expect(sendUserMessage("later 2")).toBe(true);
      open("one");
      open("two");
      serve(...running(4).slice(0, count));
      open("one");
      open("two");
      serve(...running(4), done("two", 15));
      expect(wrote()).toBe(0);
      expect(chat.queued.map((row) => row.text)).toEqual(["later 1", "later 2"]);
      serve(ended(16));
      expect(wrote()).toBe(1);
      expect(texts().at(-1)).toBe("later 1");
    });

    it.each([false, true])("goes out when the turn is over, over before it opened: %s", async (over) => {
      await start();
      selectSession("two", "awaiting_approval");
      flushSync();
      expect(sendUserMessage("also this")).toBe(true);
      serve(...running(4));
      if (over) serve(ended(16), done("two", 16));
      else {
        serve(done("two", 15));
        expect(wrote()).toBe(0);
        expect(chat.queued).toHaveLength(1);
        serve(ended(16));
      }
      expect(wrote()).toBe(1);
      expect(chat.queued).toHaveLength(0);
      expect(texts().slice(-3)).toEqual(["two ask 4", "two answer 4", "also this"]);
    });

    it("is not sent after a turn that a restart cut off", async () => {
      await start();
      selectSession("two", "awaiting_approval");
      flushSync();
      expect(sendUserMessage("also this")).toBe(true);
      serve(...running(4), { ...ended(16), failed: true, error_code: "interrupted_by_restart" }, done("two", 16));
      expect(wrote()).toBe(0);
      expect(chat.queued).toHaveLength(1);
    });
  });

  it("gives its files back when refused, whatever was said before", async () => {
    await openTwo();
    const file = { name: "shot.png", mime: "image/png", bytes: new Uint8Array([1]) };
    expect(sendUserMessage("two ask 1", [file as never])).toBe(true);
    const id = sentId();
    serve(...log("two", 2), done("two", 8));
    serve({
      type: "error",
      code: "attachment_no_vision",
      message: "no pictures",
      session_id: "two",
      message_id: id,
    });
    flushSync();
    expect(document.body.textContent).toContain("shot.png");
    expect(chat.messages).toHaveLength(4);
  });
});
