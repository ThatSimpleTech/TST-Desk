// @vitest-environment jsdom
//
// A turn that a restart cut goes on by itself (TD-5587): one line in the reply
// with Stop, the half answer gone, and a card that was open shown once. Only the
// socket is faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
  handlers: new Set<(event: DaemonEventUnion) => void>(),
  sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./connection-status.svelte.js")>()),
  onDaemonEvent: (handler: (event: DaemonEventUnion) => void) => {
    mocks.handlers.add(handler);
    return () => mocks.handlers.delete(handler);
  },
  sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg), true),
  attachToSession: () => {},
  detachFromSession: () => {},
}));

import ApprovalBar from "./components/ApprovalBar.svelte";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import { bindApprovals } from "./approval-store.svelte.js";
import { chat, initChat, teardownChat } from "./chat-store.svelte.js";
import { showCancel } from "./chat-store";
import { ws } from "./connection-status.svelte.js";
import { entryTone } from "./entry-view";
import { toolLabel } from "./reasoning-disclosure.svelte.js";
import { Timeline } from "./timeline";

const LINE = "TST Desk restarted. The agent goes on.";
const COMMAND = { tool_call_id: "c1", name: "shell", arguments: { command: "make" }, decision_class: "B" };
const CARD = {
  type: "approval_request",
  tool_call_id: "c1",
  tool_name: "shell",
  arguments: { command: "make" },
  decision_class: "B",
  summary: "Run make",
  reason: "It runs a command",
};

let seq = 1;
/** Each test has a chat of its own: the window keeps the last one. */
let chats = 0;
const ev = (event: Record<string, unknown>): DaemonEventUnion =>
  ({ session_id: `s${chats}`, seq: ++seq, ...event }) as unknown as DaemonEventUnion;
const list = (): DaemonEventUnion =>
  ({
    type: "session_list",
    seq: 1,
    sessions: [
      {
        session_id: `s${chats}`,
        workspace_path: "/w",
        state: "running",
        created_at: "2026-12-28T10:00:00Z",
        updated_at: "2026-12-28T10:00:00Z",
        event_count: 0,
        archived: false,
        starred: false,
      },
    ],
  }) as unknown as DaemonEventUnion;
const asked = () => ev({ type: "user_turn", turn_id: "t1", content: "build it" });
const says = (delta: string, response_id: string) => ev({ type: "assistant_delta", delta, response_id });
const resumed = () => ev({ type: "turn_resumed", turn_id: "t1" });
const stopped = () => ev({ type: "session_state", state: "interrupted", reason: "daemon_shutdown" });
const done = () => ev({ type: "turn_complete", tokens: 1, cost: 0, tier: "brain", duration: 1 });

let mounted: ReturnType<typeof mount>[] = [];

function show(...events: DaemonEventUnion[]): void {
  for (const event of events) for (const handler of [...mocks.handlers]) handler(event);
  flushSync();
}

/** The reply as the chat shows it now. */
function reply(): void {
  for (const view of mounted.splice(0)) void unmount(view);
  document.body.innerHTML = "";
  const message = chat.messages[chat.messages.length - 1];
  mounted.push(mount(MessageBubble, { target: document.body, props: { message, turnLive: showCancel(chat.turnState) } }));
  flushSync();
}

const lines = () => [...document.querySelectorAll('[data-part~="message-resumed"]')];
const stop = () => document.querySelector<HTMLButtonElement>('[data-part~="message-resumed-stop"]');

beforeEach(() => {
  mocks.sent.length = 0;
  chats += 1;
  initChat();
  ws.state = "connected";
});

afterEach(() => {
  for (const view of mounted) void unmount(view);
  mounted = [];
  document.body.innerHTML = "";
  bindApprovals(null);
  teardownChat();
  ws.state = "disconnected";
});

describe("a turn that a restart cut", () => {
  it("says so once in its reply, with Stop until it ends", () => {
    show(list(), asked(), says("I look first.", "r1"), resumed());
    reply();
    expect(lines().map((line) => line.querySelector("span")?.textContent)).toEqual([LINE]);

    stop()?.click();
    expect(mocks.sent.filter((msg) => msg.type === "stop_turn")).toEqual([
      { type: "stop_turn", session_id: `s${chats}` },
    ]);

    show(says("Done.", "r2"), done());
    reply();
    expect(lines()).toHaveLength(1);
    expect(stop()).toBeNull();
  });

  it("shows the answer that was asked for again, and not the half one", () => {
    show(
      list(),
      asked(),
      says("The first thr", "r1"),
      stopped(),
      ev({ type: "assistant_retract", response_id: "r1", reason: "restart" }),
      resumed(),
    );
    expect(chat.messages.map((row) => [row.role, row.text])).toEqual([
      ["user", "build it"],
      ["assistant", ""],
    ]);
    show(says("The first three.", "r2"), done());
    expect(chat.messages.map((row) => [row.role, row.text])).toEqual([
      ["user", "build it"],
      ["assistant", "The first three."],
    ]);
  });

  it("has one line when it is cut again before anything new was said", () => {
    show(
      list(),
      asked(),
      says("half", "r1"),
      ev({ type: "assistant_retract", response_id: "r1", reason: "restart" }),
      resumed(),
      says("hal", "r2"),
      ev({ type: "assistant_retract", response_id: "r2", reason: "restart" }),
      resumed(),
    );
    reply();
    expect(lines()).toHaveLength(1);
    show(says("Something new.", "r3"), resumed());
    reply();
    expect(lines()).toHaveLength(2);
    expect(document.querySelectorAll('[data-part~="message-resumed-stop"]')).toHaveLength(1);
  });

  it("is still at work on the call it was cut in", () => {
    show(list(), asked(), ev({ type: "tool_call", ...COMMAND }), stopped());
    expect(chat.messages.at(-1)?.complete).toBe(true);
    show(resumed());
    expect(chat.messages.filter((row) => row.role === "assistant")).toHaveLength(1);
    expect(chat.messages.at(-1)?.complete).toBe(false);
    expect(chat.turnState).toBe("running");
    show(ev({ type: "tool_result", tool_call_id: "c1", status: "success", output: "ok" }));
    expect(chat.messages.at(-1)?.tools?.[0].status).toBe("success");
  });

  it("shows a card that was open once, and again after it was answered in vain", () => {
    mounted.push(mount(ApprovalBar, { target: document.body }));
    bindApprovals(`s${chats}`);
    const cards = () => document.querySelectorAll('[data-part~="approval-approve"]');
    show(asked(), ev(CARD));
    expect(cards()).toHaveLength(1);
    show(stopped(), resumed(), ev(CARD));
    expect(cards()).toHaveLength(1);
    (cards()[0] as HTMLButtonElement).click();
    flushSync();
    expect(cards()).toHaveLength(0);
    // The engine died with the answer on its way.
    show(resumed(), ev(CARD));
    expect(cards()).toHaveLength(1);
  });
});

describe("a card that was open at the restart", () => {
  it("is answered before the turn asks again, and does not come back for it", () => {
    mounted.push(mount(ApprovalBar, { target: document.body }));
    bindApprovals(`s${chats}`);
    const cards = () => document.querySelectorAll('[data-part~="approval-approve"]');
    show(asked(), ev(CARD), stopped(), resumed());
    (cards()[0] as HTMLButtonElement).click();
    show(ev(CARD));
    expect(cards()).toHaveLength(0);
    expect(mocks.sent.filter((msg) => msg.type === "approve")).toHaveLength(1);
    // The same call id in a later answer is another call.
    show(ev({ type: "tool_result", tool_call_id: "c1", status: "success", output: "ok" }), ev(CARD));
    expect(cards()).toHaveLength(1);
  });
});

describe("the activity of a turn that a restart cut", () => {
  it("has the turn open again, its card once, and what became of each call", () => {
    const timeline = new Timeline();
    timeline.bind(`s${chats}`);
    timeline.pushAll([asked(), ev({ type: "tool_call", ...COMMAND }), ev(CARD), stopped()]);
    expect(timeline.entries[0].details.status).toBe("interrupted");
    timeline.pushAll([resumed(), ev(CARD)]);
    expect(timeline.entries[0].details.status).toBe("running");
    expect(timeline.entries.filter((entry) => entry.kind === "approval")).toHaveLength(1);
    expect(timeline.entries.find((entry) => entry.title === "TST Desk restarted")?.preview).toBe("The agent goes on.");

    timeline.pushAll([
      ev({ type: "tool_result", tool_call_id: "c1", status: "error", output: "", error_code: "cut_by_restart" }),
      ev({ type: "tool_result", tool_call_id: "c2", status: "error", output: "", error_code: "not_begun" }),
      done(),
      ev({ type: "user_turn", turn_id: "t2", content: "again" }),
      ev(CARD),
    ]);
    const results = timeline.entries.filter((entry) => entry.kind === "tool_result");
    expect(results.map((entry) => entry.title)).toEqual(["Cut off by a restart", "Not run"]);
    expect(results.map(entryTone)).toEqual(["warning", "warning"]);
    // A later turn's own call with the same id has a card of its own.
    expect(timeline.entries.filter((entry) => entry.kind === "approval")).toHaveLength(2);
  });

  it("has a card that was approved before the call began once, waiting again", () => {
    const timeline = new Timeline();
    timeline.bind(`s${chats}`);
    const cards = () => timeline.entries.filter((entry) => entry.kind === "approval").map((entry) => entry.details.status);
    const answered = () => ev({ type: "approval_answered", tool_call_id: "c1", outcome: "approved" });
    timeline.pushAll([asked(), ev(CARD), answered()]);
    expect(cards()).toEqual(["approved"]);
    timeline.pushAll([stopped(), resumed(), ev(CARD)]);
    expect(cards()).toEqual(["pending"]);
    timeline.pushAll([answered(), ev({ type: "tool_result", tool_call_id: "c1", status: "success", output: "" })]);
    expect(cards()).toEqual(["approved"]);
    timeline.push(ev(CARD));
    expect(cards()).toEqual(["approved", "pending"]);
  });

  it("does not call a cut command failed", () => {
    const call = { toolCallId: "c1", name: "shell", status: "error" as const, arguments: { command: "make" } };
    expect(toolLabel({ ...call, errorCode: "cut_by_restart" })).toMatch(/^shell cut off/);
    expect(toolLabel({ ...call, errorCode: "not_begun" })).toMatch(/^shell not run/);
  });
});
