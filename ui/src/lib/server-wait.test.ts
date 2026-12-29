// @vitest-environment jsdom
//
// The model server fails for longer than the engine's short tries: the turn
// waits and goes on by itself. The pane used to say "Trying again (2 of 2)"
// for as long as that took. Now a card says what is waited for and when the
// server is asked next, with Try now and Stop, and what the person writes
// meanwhile goes out at once. The chat pane is mounted for real; only the
// socket and the clock are faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, ProviderWait } from "./protocol";

const mocks = vi.hoisted(() => ({
  handlers: new Set<(event: DaemonEventUnion) => void>(),
  sent: [] as Record<string, unknown>[],
  up: true,
}));

vi.mock("./connection-status.svelte.js", async (importOriginal) => {
  const real = await importOriginal<typeof import("./connection-status.svelte.js")>();
  const listen = (handler: (event: DaemonEventUnion) => void) => {
    mocks.handlers.add(handler);
    return () => mocks.handlers.delete(handler);
  };
  return {
    ...real,
    onDaemonEvent: listen,
    onEvent: listen,
    sendToDaemon: (msg: ClientMessageUnion) => {
      if (mocks.up) mocks.sent.push(msg as unknown as Record<string, unknown>);
      return mocks.up;
    },
    attachToSession: () => {},
    detachFromSession: () => {},
  };
});

import ChatPane from "./components/chat/ChatPane.svelte";
import { chat, sendQueuedNow, sendUserMessage } from "./chat-store.svelte.js";
import { ws } from "./connection-status.svelte.js";
import { waitClock, waitLines } from "./server-wait";
import { liveActivity, liveWord, sessions, snapshotBoundActivity, startSessions } from "./sessions.svelte.js";
import { activityTone } from "./rail-activity";
import { chatStatus } from "./work-status.svelte.js";

const START = new Date(2026, 10, 4, 10, 0, 0).getTime();
const SECOND = 1000;
const MINUTE = 60 * SECOND;
const FAILURE = "The model server isn't answering (503: busy).";

let app: ReturnType<typeof mount> | null = null;
let stop: () => void = () => {};
let seq = 1;

function emit(event: Record<string, unknown>): void {
  seq += 1;
  const full = { session_id: "s1", seq, ...event } as DaemonEventUnion;
  for (const handler of [...mocks.handlers]) handler(full);
  flushSync();
}

function list(fields: Record<string, unknown> = {}): void {
  const at = "2026-11-04T10:00:00Z";
  const row = { session_id: "s1", workspace_path: "/workspace", state: "running", created_at: at, updated_at: at };
  emit({ type: "session_list", sessions: [{ ...row, event_count: 0, archived: false, starred: false, ...fields }] });
}

async function open(): Promise<void> {
  app = mount(ChatPane, { target: document.body });
  flushSync();
  list();
  emit({ type: "replay_done" });
  await tick();
}

const iso = (at: number) => new Date(at).toISOString();
const clock = (at: number) => new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

function waiting(tries: number, next: number, since = START): ProviderWait {
  return { failure: FAILURE, since: iso(since), next_try: iso(next), tries };
}

/** The engine's own event for one wait: `attempt` and `of` are the next try. */
function waits(tries: number, next: number, since = START): void {
  const at = tries + 1;
  emit({ type: "provider_retry", attempt: at, of: at, code: "server_error", waiting: waiting(tries, next, since) });
}

function ask(): void {
  emit({ type: "user_turn", turn_id: "t1", content: "plan the trip" });
}

function pass(ms: number): void {
  vi.advanceTimersByTime(ms);
  flushSync();
}

const card = () => document.querySelector<HTMLElement>('section[aria-label="Waiting for the model server"]');
const words = () => card()?.textContent?.replace(/\s+/g, " ").trim() ?? "";
const status = () => document.querySelector(".turn-status")?.textContent?.trim() ?? "";
const spoken = () => document.querySelector('.sr-only[role="status"]')?.textContent ?? "";
const button = (label: string) =>
  [...(card()?.querySelectorAll<HTMLButtonElement>("button") ?? [])].find((b) => b.textContent?.trim() === label)!;
const sentOf = (type: string) => mocks.sent.filter((m) => m.type === type);

beforeEach(() => {
  vi.useFakeTimers({ now: START });
  mocks.handlers.clear();
  mocks.sent.length = 0;
  mocks.up = true;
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
  if (typeof globalThis.ResizeObserver === "undefined") {
    globalThis.ResizeObserver = class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    } as unknown as typeof ResizeObserver;
  }
  // The list draws only the rows its height has room for, and jsdom has none.
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(800);
  ws.state = "connected";
  stop = startSessions();
});

afterEach(() => {
  if (app !== null) unmount(app);
  app = null;
  stop();
  ws.state = "disconnected";
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("a turn that waits for its model server", () => {
  it("says so on a card in place of the count, and the card goes with the first word", async () => {
    await open();
    ask();
    emit({ type: "provider_retry", attempt: 2, of: 2, code: "server_error" });
    expect(status()).toContain("Trying again (2 of 2)");
    expect(card()).toBeNull();

    waits(1, START + 30 * SECOND);
    expect(words()).toBe(
      `Waiting for the model server ${FAILURE} The work goes on by itself when it answers. ` +
        `Next try at ${clock(START + 30 * SECOND)}. 1 try so far. Try now Stop`,
    );
    expect(document.querySelector(".failure-card")).toBeNull();
    expect(status()).toBe("");

    emit({ type: "assistant_delta", delta: "Here is the plan.", response_id: "r1" });
    expect(card()).toBeNull();
    expect(chat.messages.map((m) => [m.role, m.text])).toEqual([
      ["user", "plan the trip"],
      ["assistant", "Here is the plan."],
    ]);
  });

  it("counts the tries, never says there is no response yet, and after an hour says since when", async () => {
    await open();
    ask();
    waits(1, START + 2 * MINUTE);
    pass(MINUTE);
    expect(document.body.textContent).not.toContain("No response yet");
    expect(words()).toContain(`Next try at ${clock(START + 2 * MINUTE)}.`);
    // The time has come: the server is being asked, however long it takes.
    pass(2 * MINUTE);
    expect(words()).toContain("Trying again now.");
    expect(words()).not.toContain("Next try at");
    expect(document.body.textContent).not.toContain("No response yet");

    waits(2, START + 5 * MINUTE);
    expect(words()).toContain(`Next try at ${clock(START + 5 * MINUTE)}. 2 tries so far. Try now`);

    waits(14, START + 62 * MINUTE);
    pass(56 * MINUTE);
    expect(words()).not.toContain("Waiting since");
    pass(MINUTE);
    expect(words()).toContain(`14 tries so far. Waiting since ${clock(START)}.`);
  });

  it("asks again at once on Try now, once per wait, and keeps the keyboard there", async () => {
    await open();
    ask();
    waits(1, START + 5 * MINUTE);
    button("Try now").focus();
    button("Try now").click();
    flushSync();
    expect(sentOf("retry_turn")).toEqual([{ type: "retry_turn", session_id: "s1" }]);
    expect(words()).toContain("Trying again now.");
    expect(document.activeElement).toBe(button("Try now"));
    expect(button("Try now").getAttribute("aria-disabled")).toBe("true");
    button("Try now").click();
    expect(sentOf("retry_turn")).toHaveLength(1);

    // It failed once more: the next wait has a Try now of its own.
    waits(2, START + 6 * MINUTE);
    expect(words()).toContain("Next try at");
    expect(document.activeElement).toBe(button("Try now"));
    button("Try now").click();
    expect(sentOf("retry_turn")).toHaveLength(2);
  });

  it("stops the turn on Stop", async () => {
    await open();
    ask();
    waits(1, START + 5 * MINUTE);
    button("Stop").click();
    flushSync();
    expect(sentOf("stop_turn")).toEqual([{ type: "stop_turn", session_id: "s1" }]);
    expect(card()).toBeNull();
    emit({ type: "turn_complete", tokens: 0, cost: 0, tier: "brain", duration: 9, failed: true, error_code: "stopped" });
    expect(status()).toContain("Turn stopped");
  });

  // The engine's log after a crash, and after a stop: that one ends the session's
  // state with its own reason, although the turn goes on waiting.
  const restarts = [
    ["a crash", []],
    ["a stop", [{ type: "session_state", state: "cancelled", reason: "daemon shutdown" }]],
  ] as const;
  it.each(restarts)("is still there after %s, with Stop in the message box", async (_name, stopped) => {
    app = mount(ChatPane, { target: document.body });
    flushSync();
    list({ busy: true, waiting_for_server: true });
    // The log as the engine replays it on an attach, an hour and a half later.
    ask();
    emit({ type: "assistant_delta", delta: "Looking.", response_id: "r1" });
    emit({ type: "provider_retry", attempt: 2, of: 2, code: "server_error" });
    waits(1, START + 30 * SECOND);
    waits(2, START + 92 * MINUTE);
    for (const event of stopped) emit(event);
    emit({ type: "session_state", state: "running" });
    emit({ type: "replay_done" });
    await tick();
    pass(91 * MINUTE);
    expect(words()).toContain("2 tries so far. Waiting since");
    expect(chat.turnState).toBe("running");
    expect(document.querySelector('.composer button[aria-label*="Stop"], .composer button[title*="Stop"]')).not.toBeNull();
    // Old news is not read out.
    expect(spoken()).toBe("");

    // What comes then belongs to the same reply. It is another response of the
    // model, which does not say that it goes on from a cut one, so it has a
    // paragraph of its own (TD-5582).
    emit({ type: "assistant_model", response_id: "r2", tier: "brain", model: "m" });
    emit({ type: "assistant_delta", delta: "It is there.", response_id: "r2" });
    expect(card()).toBeNull();
    const replies = chat.messages.filter((message) => message.role === "assistant");
    expect(replies.map((message) => message.text)).toEqual(["Looking.\n\nIt is there."]);
  });

  it("goes when a stop ends the session for good", async () => {
    await open();
    ask();
    waits(1, START + 5 * MINUTE);
    emit({ type: "session_state", state: "cancelled", reason: "cancelled by user" });
    expect(card()).toBeNull();
  });

  it("offers nothing to press while the engine cannot be reached", async () => {
    await open();
    ask();
    waits(1, START + 5 * MINUTE);
    ws.state = "connecting";
    flushSync();
    expect(button("Try now").disabled).toBe(true);
    expect(button("Stop").disabled).toBe(true);
    ws.state = "connected";
    flushSync();
    expect(button("Try now").disabled).toBe(false);
  });

  it("goes when the helper that waited is back, not before the last one is", async () => {
    await open();
    ask();
    for (const id of ["d1", "d2"]) {
      emit({ type: "tool_call", tool_call_id: id, name: "delegate", arguments: { task: "look" }, decision_class: "A" });
    }
    waits(1, START + 5 * MINUTE);
    emit({ type: "tool_result", tool_call_id: "d1", status: "success", output: "ok" });
    expect(card()).not.toBeNull();
    emit({ type: "tool_result", tool_call_id: "d2", status: "success", output: "ok" });
    expect(card()).toBeNull();
  });

  it("goes when the list says a helper's server answered, not on an older list", async () => {
    await open();
    ask();
    waits(1, START + 5 * MINUTE);
    list({ busy: true, waiting_for_server: false });
    expect(card()).not.toBeNull();
    list({ busy: true, waiting_for_server: true });
    expect(card()).not.toBeNull();
    list({ busy: true, waiting_for_server: false });
    expect(card()).toBeNull();
    expect(chat.turnState).toBe("running");
  });

  it("says it to a screen reader once per outage, not at every try", async () => {
    await open();
    ask();
    const line = "Waiting for the model server. The work goes on by itself when it answers.";
    waits(1, START + 30 * SECOND);
    expect(spoken()).toBe(line);
    waits(2, START + 90 * SECOND);
    expect(spoken()).toBe(line);
    expect(card()!.querySelector("[aria-live], [role=status], [role=alert]")).toBeNull();
    // Emptied in between, or the same words would not be read again.
    emit({ type: "assistant_delta", delta: "Here", response_id: "r1" });
    expect(spoken()).toBe("");
    waits(1, START + 30 * SECOND);
    expect(spoken()).toBe(line);
  });
});

describe("a message typed during the wait", () => {
  it("goes out at once, and the card goes when the turn takes it", async () => {
    await open();
    ask();
    emit({ type: "assistant_delta", delta: "Looking.", response_id: "r1" });
    sendUserMessage("queued while it worked");
    expect(sentOf("user_message")).toEqual([]);

    waits(1, START + 5 * MINUTE);
    expect(sendUserMessage("use the other server")).toBe(true);
    flushSync();
    // What was queued before goes first: messages are read as they were typed.
    expect(sentOf("user_message")).toEqual([
      expect.objectContaining({ content: "queued while it worked", steer: true }),
      expect.objectContaining({ content: "use the other server", steer: true }),
    ]);
    expect(chat.queued.map((q) => [q.text, q.waiting === true])).toEqual([
      ["queued while it worked", true],
      ["use the other server", true],
    ]);

    const steer = { turn_id: "t1", step: 0, after_tool_call_ids: [] };
    emit({ type: "user_turn", turn_id: "t2", content: "queued while it worked", steer });
    expect(card()).toBeNull();
    expect(status()).not.toBe("");
    expect(chat.queued.map((q) => q.text)).toEqual(["use the other server"]);
  });

  it("stays queued when it could not be sent, and goes with Send now", async () => {
    await open();
    ask();
    waits(1, START + 5 * MINUTE);
    mocks.up = false;
    sendUserMessage("use the other server");
    expect(chat.queued.map((q) => [q.text, q.waiting === true])).toEqual([["use the other server", false]]);
    mocks.up = true;
    expect(sendQueuedNow(chat.queued[0].id)).toBe(true);
    expect(sentOf("user_message")).toHaveLength(1);
  });
});

describe("the chat list and the title bar during the wait", () => {
  const row = () => sessions.rows.find((r) => r.sessionId === "s1")!;

  it("name the wait for the open chat, and Working again after it", async () => {
    await open();
    ask();
    expect(liveWord(row())).toBe("Working");
    waits(1, START + 5 * MINUTE);
    expect(liveWord(row())).toBe("Waiting for the model server");
    expect(activityTone(liveActivity(row()))).toBe("info");
    expect(chatStatus()).toMatchObject({ label: "Waiting for the model server", step: "", live: true });
    emit({ type: "assistant_delta", delta: "Here", response_id: "r1" });
    expect(liveWord(row())).toBe("Working");
    expect(chatStatus()?.label).toBe("Working");
  });

  it("name it for a chat that is not open, from the list and after leaving it", async () => {
    await open();
    ask();
    waits(1, START + 5 * MINUTE);
    snapshotBoundActivity();
    const left = { ...row() };
    chat.sessionId = null;
    expect(liveWord(left)).toBe("Waiting for the model server");
    list({ busy: true, waiting_for_server: true });
    chat.sessionId = null;
    expect(liveWord(row())).toBe("Waiting for the model server");
    list({ busy: true });
    chat.sessionId = null;
    expect(liveWord(row())).toBe("Working");
    // A chat at rest waits for nothing, whatever the row still says.
    list({ busy: false, waiting_for_server: true });
    chat.sessionId = null;
    expect(liveWord(row())).toBe("Done");
  });
});

describe("the wait in words", () => {
  it("names the day when it is not today's", () => {
    const yesterday = START - 24 * 60 * MINUTE;
    expect(waitClock(START, START + MINUTE)).toBe(clock(START));
    expect(waitClock(yesterday, START)).toContain(clock(yesterday));
    expect(waitClock(yesterday, START)).toContain("3");
    expect(waitClock(yesterday, START)).not.toBe(clock(yesterday));
  });

  it("keeps two lines: what is next, and what was", () => {
    const now = START + 61 * MINUTE;
    expect(waitLines(waiting(1, now + MINUTE, now), now, false).past).toBe("1 try so far.");
    expect(waitLines(waiting(9, now + MINUTE), now, true)).toEqual({
      body: `${FAILURE} The work goes on by itself when it answers. Trying again now.`,
      past: `9 tries so far. Waiting since ${clock(START)}.`,
    });
  });
});
