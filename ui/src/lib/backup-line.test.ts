// @vitest-environment jsdom
//
// A turn that goes on with a backup because the account is empty says so in
// the chat itself, not only on the Activity rail: which model is out of
// credit, and which one answers from here.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  sendToDaemon: () => true,
}));

import MessageBubble from "./components/chat/MessageBubble.svelte";
import type { ChatMessage } from "./chat-message";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { DaemonEventUnion } from "./protocol";
import { replyRows } from "./reply-parts";
import { eventToEntry } from "./timeline";

let seq = 1;

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

const turn = (id = "t1"): DaemonEventUnion => ev({ type: "user_turn", turn_id: id, content: "fix it" });
const delta = (text: string, responseId: string): DaemonEventUnion =>
  ev({ type: "assistant_delta", delta: text, response_id: responseId });
const retract = (responseId: string, reason: string): DaemonEventUnion =>
  ev({ type: "assistant_retract", response_id: responseId, reason });
const moved = (extra: Record<string, unknown> = {}): DaemonEventUnion =>
  ev({
    type: "model_fallback",
    tier: "brain",
    from_model: "own-model",
    from_host: "primary.local",
    to_model: "backup-model",
    to_host: "backup.local",
    fallback: 1,
    reason: "insufficient_credits",
    ...extra,
  });
const turnComplete = (): DaemonEventUnion =>
  ev({ type: "turn_complete", tokens: 0, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null });

const LINE =
  "The account for own-model on primary.local is out of credit; " +
  "backup 1, backup-model on backup.local, takes over.";

function bound() {
  const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
  const state = createChatState();
  const store = createChatStore(deps, state);
  store.applyEvent({
    type: "session_list",
    seq: 1,
    sessions: [
      {
        session_id: "s1",
        workspace_path: "/workspace",
        state: "idle",
        created_at: "2026-12-24T10:00:00Z",
        updated_at: "2026-12-24T10:00:00Z",
        event_count: 0,
        archived: false,
        starred: false,
      },
    ],
  });
  const apply = (...events: DaemonEventUnion[]) => events.forEach((e) => store.applyEvent(e));
  const replies = () => state.messages.filter((m) => m.role === "assistant");
  /** What the replies show, top to bottom: their text and the lines on them. */
  const shown = () =>
    replies().flatMap((row) =>
      (row.parts ?? []).flatMap((part) =>
        part.kind === "text" ? (part.text ? [part.text] : []) : part.kind === "moved" ? [`(${part.line})`] : [],
      ),
    );
  return { state, apply, replies, shown };
}

describe("a turn that goes on with a backup because the account is empty", () => {
  it("says so above what the backup writes", () => {
    const { state, apply, shown } = bound();
    apply(turn(), moved());
    expect(shown()).toEqual([`(${LINE})`]);
    // The backup has not answered yet: the Working line stays.
    expect(state.awaitingFirstToken).toBe(true);

    apply(delta("From the backup.", "r2"), turnComplete());
    expect(shown()).toEqual([`(${LINE})`, "From the backup."]);
  });

  it("stands where the half reply was taken back, once", () => {
    const { apply, shown } = bound();
    apply(
      turn(),
      delta("Half an answer", "r1"),
      retract("r1", "insufficient_credits"),
      moved(),
      delta("From the", "r2"),
      // The backup's own reply is taken back and asked again: the line stays.
      retract("r2", "stream_stalled"),
      delta("From the backup.", "r3"),
      turnComplete(),
    );
    expect(shown()).toEqual([`(${LINE})`, "From the backup."]);
  });

  it("says quota for an account whose quota is spent", () => {
    const { apply, shown } = bound();
    apply(turn(), moved({ reason: "quota_exhausted" }));
    expect(shown()).toEqual([`(${LINE.replace("out of credit", "out of quota or credit")})`]);
  });

  it("is not said twice when the same move is announced again", () => {
    const { apply, shown } = bound();
    apply(turn(), moved(), delta("Working on it.", "r2"), moved());
    expect(shown()).toEqual([`(${LINE})`, "Working on it."]);
    // The next turn starts at the empty account again, and says so again.
    apply(turnComplete(), turn("t2"), moved());
    expect(shown()).toEqual([`(${LINE})`, "Working on it.", `(${LINE})`]);
  });

  it("names each account when a backup's is empty too", () => {
    const { apply, shown } = bound();
    apply(
      turn(),
      moved(),
      moved({ from_model: "backup-model", from_host: "backup.local", to_model: "second", to_host: "c.local", fallback: 2 }),
    );
    expect(shown()).toEqual([
      `(${LINE})`,
      "(The account for backup-model on backup.local is out of credit; backup 2, second on c.local, takes over.)",
    ]);
  });

  it("reads on a paired computer, which is not told the hosts", () => {
    const { apply, shown } = bound();
    apply(turn(), moved({ from_host: "", to_host: "" }));
    expect(shown()).toEqual([
      "(The account for own-model is out of credit; backup 1, backup-model, takes over.)",
    ]);
  });

  it("stands there again when the chat is opened later", () => {
    const events = [turn(), delta("Half", "r1"), retract("r1", "insufficient_credits"), moved(), delta("Done.", "r2"), turnComplete()];
    const live = bound();
    live.apply(...events);
    const reopened = bound();
    reopened.apply(...events);
    expect(reopened.shown()).toEqual(live.shown());
    expect(reopened.shown()).toEqual([`(${LINE})`, "Done."]);
  });

  it("leaves a move for another reason on the Activity rail", () => {
    const { apply, shown } = bound();
    const lost = moved({ reason: "connection_error" });
    apply(turn(), lost, delta("From the backup.", "r2"));
    expect(shown()).toEqual(["From the backup."]);
    expect(eventToEntry(lost)?.preview).toContain("backup-model");
  });

  it("keeps the same words as the Activity row", () => {
    const { apply, shown } = bound();
    const event = moved();
    apply(turn(), event);
    expect(shown()).toEqual([`(${eventToEntry(event)?.preview})`]);
  });
});

describe("the line on the reply", () => {
  let target: HTMLElement;
  let component: ReturnType<typeof mount> | null = null;

  beforeEach(() => {
    target = document.createElement("div");
    document.body.append(target);
  });
  afterEach(() => {
    if (component) unmount(component);
    component = null;
    target.remove();
  });

  it("shows on the finished reply without a click", () => {
    const { apply, replies } = bound();
    apply(turn(), moved(), delta("From the backup.", "r2"), turnComplete());
    const message = replies()[0] as ChatMessage;
    expect(replyRows(message.parts ?? [], true).rows.some((row) => row.kind === "part" && row.part.kind === "moved")).toBe(true);
    component = mount(MessageBubble, { target, props: { message } as never });
    flushSync();
    const note = target.querySelector(".moved");
    expect(note?.textContent).toBe(LINE);
    expect(note?.getAttribute("role")).toBe("note");
    // The answer is drawn in a shadow root of its own, below the line.
    const answer = [...target.querySelectorAll("*")].find((el) => el.shadowRoot !== null);
    expect(answer?.shadowRoot?.textContent).toContain("From the backup.");
    expect(note!.compareDocumentPosition(answer!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
