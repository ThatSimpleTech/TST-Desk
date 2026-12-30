// @vitest-environment jsdom
//
// The agent waits for a background command, a file or a time (TD-5602): a card says what for, with
// Go on now and Stop, what the person writes ends the wait at once, and the turn the app
// starts when a command ends is a quiet line in the chat, no message of the person's. The
// chat pane is mounted for real; only the socket and the clock are faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, TurnWaitsFor } from "./protocol";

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
import { agentWaitTitle } from "./agent-wait";
import { chat, retryLastUserMessage, sendUserMessage } from "./chat-store.svelte.js";
import { ws } from "./connection-status.svelte.js";
import { liveWord, sessions, startSessions } from "./sessions.svelte.js";
import { waitClock } from "./server-wait";
import { chatStatus } from "./work-status.svelte.js";

const START = new Date(2026, 10, 4, 10, 0, 0).getTime();
const UNTIL = START + 20 * 60 * 1000;

let app: ReturnType<typeof mount> | null = null;
let stop: () => void = () => {};
let seq = 1;

function emit(event: Record<string, unknown>): void {
  seq += 1;
  const full = { session_id: "s1", seq, ...event } as DaemonEventUnion;
  for (const handler of [...mocks.handlers]) handler(full);
  flushSync();
}

async function open(): Promise<void> {
  app = mount(ChatPane, { target: document.body });
  flushSync();
  const at = "2026-11-04T10:00:00Z";
  const row = { session_id: "s1", workspace_path: "/workspace", state: "running", created_at: at, updated_at: at };
  emit({ type: "session_list", sessions: [{ ...row, event_count: 0, archived: false, starred: false }] });
  emit({ type: "replay_done" });
  await tick();
  emit({ type: "user_turn", turn_id: "t1", content: "build it" });
  emit({ type: "tool_call", tool_call_id: "c1", name: "wait_for", arguments: { job_id: "job-2" } });
}

const JOB: TurnWaitsFor = {
  job_id: "job-2",
  command: "npm run build",
  file: null,
  until: null,
  why: "The build has to finish.",
};
const FILE: TurnWaitsFor = { job_id: null, command: null, file: "inbox/sales.csv", until: null, why: "" };
const waits = (waiting: TurnWaitsFor | null, woken_by: string | null = null) =>
  emit({ type: "turn_wait", waiting, woken_by });
const ended = (fields: Record<string, unknown> = {}) =>
  emit({ type: "turn_complete", tokens: 0, cost: 0, tier: "brain", duration: 9, failed: false, ...fields });

const card = () => document.querySelector<HTMLElement>('section[aria-label^="Waiting"]');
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

describe("a turn that waits for a command or a time", () => {
  it("names the file it waits for when the agent gave no reason", async () => {
    await open();
    waits(FILE);
    expect(words()).toBe("Waiting for sales.csv Go on now Stop");
    expect(chatStatus()).toMatchObject({ label: "Waiting", step: "for sales.csv", line: "Waiting for sales.csv" });
    expect(spoken()).toBe("Waiting for sales.csv.");
    waits({ ...FILE, why: "The numbers of the shop." });
    expect(words()).toBe("Waiting for sales.csv The numbers of the shop. Go on now Stop");
    waits(null, "file");
    expect(card()).toBeNull();
  });

  it("names all that it waits for: the first of them ends it", () => {
    const until = UNTIL / 1000;
    const at = waitClock(UNTIL, START);
    expect(agentWaitTitle({ ...JOB, file: "inbox/sales.csv" }, START)).toBe("Waiting for job-2 or sales.csv");
    expect(agentWaitTitle({ ...FILE, until }, START)).toBe(`Waiting for sales.csv, until ${at} at most`);
    expect(agentWaitTitle({ ...FILE, file: "D:/shared/sales.csv" }, START)).toBe("Waiting for sales.csv");
    // An engine from before the file says nothing of one.
    const { file: _, ...older } = JOB;
    expect(agentWaitTitle(older as TurnWaitsFor, START)).toBe("Waiting for job-2");
  });

  it("the call itself stays folded: the card says it", async () => {
    await open();
    waits(JOB);
    expect(words()).toContain("Waiting for job-2");
    expect(document.body.textContent).toContain("wait_for");
    expect(document.body.textContent).not.toContain('"job_id"');
  });

  it("says what for, in place of the Working line, until something wakes the agent", async () => {
    await open();
    waits(JOB);
    expect(words()).toBe("Waiting for job-2 The build has to finish. Go on now Stop");
    expect(status()).toBe("");
    expect(chatStatus()).toMatchObject({ label: "Waiting", step: "for job-2", line: "Waiting for job-2", tone: "info" });
    expect(spoken()).toBe("Waiting for job-2.");
    expect(liveWord(sessions.rows[0])).toBe("Working");

    waits(null, "job");
    expect(card()).toBeNull();
    expect(spoken()).toBe("");
    emit({ type: "tool_result", tool_call_id: "c1", status: "success", output: "job-2: exited with code 0" });
    expect(status()).toContain("Thinking");
  });

  it("says until when, and both when there are both", () => {
    const at = waitClock(UNTIL, START);
    const until = UNTIL / 1000;
    expect(agentWaitTitle({ ...JOB, job_id: null, until }, START)).toBe(`Waiting until ${at}`);
    expect(agentWaitTitle({ ...JOB, until }, START)).toBe(`Waiting for job-2, until ${at} at most`);
  });

  it("shows the command when the agent said nothing", async () => {
    await open();
    waits({ ...JOB, why: "" });
    expect(words()).toContain("Waiting for job-2 npm run build Go on now");
  });

  it("goes on at once on Go on now, asked once per wait", async () => {
    await open();
    waits(JOB);
    button("Go on now").focus();
    button("Go on now").click();
    flushSync();
    button("Go on now").click();
    expect(sentOf("end_wait")).toEqual([{ type: "end_wait", session_id: "s1" }]);
    expect(document.activeElement).toBe(button("Go on now"));
    waits(null, "go_on");
    waits({ ...JOB, job_id: "job-3" });
    button("Go on now").click();
    expect(sentOf("end_wait")).toHaveLength(2);
  });

  it("stays when the socket takes no press", async () => {
    await open();
    waits(JOB);
    mocks.up = false;
    button("Go on now").click();
    flushSync();
    expect(button("Go on now").getAttribute("aria-disabled")).toBeNull();
  });

  it("stops the turn on Stop", async () => {
    await open();
    waits(JOB);
    button("Stop").click();
    flushSync();
    expect(sentOf("stop_turn")).toEqual([{ type: "stop_turn", session_id: "s1" }]);
    expect(card()).toBeNull();
  });

  it("lets go of the card with the turn, also when nothing said that the wait is over", async () => {
    await open();
    waits(JOB);
    ended({ failed: true, error_code: "stopped" });
    expect(card()).toBeNull();
    expect(status()).toContain("Turn stopped");
  });

  it("hands over what the person writes at once, and what was queued before", async () => {
    await open();
    sendUserMessage("Then the tests.");
    expect(sentOf("user_message")).toEqual([]);
    waits(JOB);
    expect(sentOf("user_message").map((m) => m.content)).toEqual(["Then the tests."]);
    sendUserMessage("And the docs.");
    expect(sentOf("user_message").map((m) => [m.content, m.steer])).toEqual([
      ["Then the tests.", true],
      ["And the docs.", true],
    ]);
  });

  it("sends nothing while the log of a chat that is opened is read again", async () => {
    await open();
    waits(JOB);
    // A pane that comes back reads the same: the card is there from the log alone.
    emit({ type: "session_state", state: "running" });
    expect(words()).toContain("Waiting for job-2");
    expect(chat.turnState).toBe("running");
  });
});

describe("a turn that the app starts for a command that ended", () => {
  const LINE = "npm run build has ended with exit code 1.";
  const wake = () => emit({ type: "user_turn", turn_id: "t2", content: LINE, from_app: true });

  it("shows a quiet line, not a message of the person's, and counts it as a turn", async () => {
    await open();
    ended();
    wake();
    const line = document.querySelector<HTMLElement>(".from-app")!;
    expect(line.textContent).toBe(LINE);
    expect(line.closest('[role="article"]')?.getAttribute("aria-label")).toBe("Notice");
    expect(document.querySelectorAll('[data-part="message-bubble"]')).toHaveLength(1);
    expect(document.querySelectorAll('[data-part="message-own-bar"]')).toHaveLength(1);
    expect(chat.messages.filter((m) => m.role === "user").map((m) => m.userIndex)).toEqual([0, 1]);
  });

  it("is not sent again as the person's words by Retry", async () => {
    await open();
    ended();
    wake();
    emit({ type: "assistant_delta", delta: "It failed.", response_id: "r2" });
    ended();
    expect(retryLastUserMessage()).toBe(true);
    expect(sentOf("fork_from")).toEqual([]);
    expect(sentOf("user_message").map((m) => m.content)).toEqual(["Continue"]);
  });
});
