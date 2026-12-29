// A stalled reply withdrawn and asked again (TD-5159). The daemon tags each
// model response's deltas with a `response_id`, and `assistant_retract` takes
// one back off the row: the user ends up with one reply, not the stalled half
// followed by the whole. Before this story the pane dropped the retract and
// glued the two together.

import { describe, expect, it } from "vitest";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { retryLine } from "./chat-retract";
import type { DaemonEventUnion } from "./protocol";
import { entryTone } from "./entry-view";
import { eventToEntry } from "./timeline";

let seq = 1;

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

const delta = (text: string, responseId?: string): DaemonEventUnion =>
  ev({ type: "assistant_delta", delta: text, ...(responseId ? { response_id: responseId } : {}) });
const thinking = (text: string, responseId: string): DaemonEventUnion =>
  ev({ type: "assistant_reasoning", delta: text, response_id: responseId });
const retract = (responseId: string, reason = "stream_stalled"): DaemonEventUnion =>
  ev({ type: "assistant_retract", response_id: responseId, reason });
const toolCall = (): DaemonEventUnion =>
  ev({ type: "tool_call", tool_call_id: "c1", name: "echo", arguments: { message: "hi" }, decision_class: "A" });
const toolResult = (): DaemonEventUnion =>
  ev({ type: "tool_result", tool_call_id: "c1", status: "success", output: "Echo: hi" });
const turnComplete = (errorCode: string | null = null): DaemonEventUnion =>
  ev({ type: "turn_complete", tokens: 0, cost: 0, tier: "brain", duration: 1, failed: errorCode !== null, error_code: errorCode });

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
        created_at: "2026-10-20T10:00:00Z",
        updated_at: "2026-10-20T10:00:00Z",
        event_count: 0,
        archived: false,
        starred: false,
      },
    ],
  });
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "fix it" }));
  const apply = (...events: DaemonEventUnion[]) => events.forEach((e) => store.applyEvent(e));
  const reply = () => {
    const rows = state.messages.filter((m) => m.role === "assistant");
    expect(rows).toHaveLength(1);
    return rows[0];
  };
  return { state, store, apply, reply };
}

describe("a reply withdrawn after a stall", () => {
  it("is replaced by the retry: one reply on the row", () => {
    const { state, apply, reply } = bound();
    apply(delta("The fix is to dele", "r1"), retract("r1"));

    expect(reply().text).toBe("");
    // Until the retry's first token the Working line says what happened.
    expect(state.awaitingFirstToken).toBe(true);
    expect(state.retryingReply).toBe(true);

    apply(delta("Done.", "r2"));
    expect(state.awaitingFirstToken).toBe(false);
    expect(state.retryingReply).toBe(false);

    apply(turnComplete());
    expect(reply().text).toBe("Done.");
    expect(reply().parts).toEqual([{ kind: "text", text: "Done." }]);
    expect(reply().complete).toBe(true);
  });

  it("keeps a tool that already ran and the text before it", () => {
    const { apply, reply } = bound();
    apply(
      delta("Checking. ", "r1"),
      toolCall(),
      toolResult(),
      delta("It says hi, so the fi", "r2"),
      retract("r2"),
      delta("It says hi.", "r3"),
      turnComplete(),
    );

    const row = reply();
    expect(row.text).toBe("Checking. \n\nIt says hi.");
    expect(row.parts?.map((p) => (p.kind === "text" ? p.text : p.kind === "tool" ? `tool:${p.tool.name}` : p.kind))).toEqual([
      "Checking. ",
      "tool:echo",
      "It says hi.",
    ]);
    expect(row.tools).toHaveLength(1);
    expect(row.tools?.[0].status).toBe("success");
  });

  it("takes the stalled response's thinking too", () => {
    const { apply, reply } = bound();
    apply(thinking("Let me look", "r1"), retract("r1"));
    expect(reply().reasoning).toBeUndefined();
    expect(reply().reasoningStartedAt).toBeUndefined();

    apply(thinking("Looked.", "r2"), delta("Done.", "r2"), turnComplete());
    expect(reply().reasoning).toBe("Looked.");
    expect(reply().text).toBe("Done.");
  });

  it("leaves an earlier response's thinking and its timing alone", () => {
    const { apply, reply } = bound();
    apply(thinking("First.", "r1"), delta("Checking. ", "r1"), toolCall());
    const ms = reply().reasoningMs;
    expect(ms).toBeDefined();

    apply(thinking(" Second.", "r2"), retract("r2"));
    expect(reply().reasoning).toBe("First.");
    expect(reply().reasoningMs).toBe(ms);
    expect(reply().text).toBe("Checking. ");
  });

  it("never withdraws text the daemon wrote without a response id", () => {
    const { apply, reply } = bound();
    // A progress note, then a response appended to the same text part.
    apply(delta("Next: tests. "), delta("Running the te", "r2"), retract("r2"));
    expect(reply().text).toBe("Next: tests. ");
    expect(reply().parts).toEqual([{ kind: "text", text: "Next: tests. " }]);
  });

  it("changes nothing for a response the row never showed", () => {
    const { apply, reply } = bound();
    apply(delta("hello", "r1"), retract("r9"));
    expect(reply().text).toBe("hello");
  });

  it("is a timeline entry that says why the text went, as a warning", () => {
    const entry = eventToEntry(retract("r1"));
    expect(entry?.kind).toBe("retry");
    expect(entry?.title).toBe("Provider went quiet");
    expect(entry?.preview).toBe("The partial reply was withdrawn; asking again.");
    expect(entry?.details).toMatchObject({ reason: "stream_stalled", response_id: "r1" });
    if (entry) expect(entryTone(entry)).toBe("warning");
  });

  it("names a reply the endpoint cut off (TD-5183)", () => {
    const entry = eventToEntry(
      ev({ type: "assistant_retract", response_id: "r1", reason: "stream_interrupted" }),
    );
    expect(entry?.title).toBe("Reply cut off");
    expect(entry?.kind).toBe("retry");
  });

  it.each(["insufficient_credits", "quota_exhausted"])(
    "names an account that ran out partway, and who is asked (%s)",
    (reason) => {
      const { state, apply, reply } = bound();
      apply(delta("The fix is to dele", "r1"), retract("r1", reason));
      expect(reply().text).toBe("");
      expect(state.retryReason).toBe(reason);
      expect(retryLine(state.retryReason)).toBe("The account is out of credit. Asking the backup");
      const entry = eventToEntry(retract("r1", reason));
      expect(entry?.title).toBe("Account ran out of credit");
      expect(entry?.preview).toBe("The partial reply was withdrawn; asking the backup.");
    },
  );

  it("is taken off both rows when a Send now split it (TD-5160)", () => {
    // Send now of files with no text, mid-stream, is echoed at once (the
    // `behind` mode), so the stalled response's later deltas open a second
    // assistant row after that user row.
    const { state, store, apply } = bound();
    apply(delta("The fix is ", "r1"));
    store.sendUserMessage("", [{ name: "log.txt", size: 3, content_b64: "YWJj" }]);
    const queued = state.queued[0];
    expect(queued).toBeDefined();
    expect(store.sendQueuedNow(queued.id)).toBe(true);
    apply(delta("to dele", "r1"));
    expect(state.messages.filter((m) => m.role === "assistant")).toHaveLength(2);
    apply(retract("r1"), delta("Done.", "r2"));

    const shown = state.messages.map((m) => `${m.role}:${m.text}`);
    expect(shown).toEqual(["user:fix it", "user:", "assistant:Done."]);
    expect(state.messages.some((m) => m.text.includes("The fix is"))).toBe(false);
  });
});

// TD-5233: a reasoning model spent the whole output limit thinking and wrote
// nothing. The daemon withdraws that thinking and asks once more with a larger
// limit; if that also ends empty, the turn fails with a line of its own.
describe("a reply that spent the output limit thinking", () => {
  const CAP_LINE =
    "No answer: the model used its whole output limit thinking, even at a raised limit of 16,384 tokens. Raise max_output_tokens for the brain tier (now 4,096) in Settings → Configuration. New chats use the new limit.";

  it("is a timeline entry that says the retry gets a larger limit", () => {
    const entry = eventToEntry(retract("r1", "output_cap_thinking"));
    expect(entry?.kind).toBe("retry");
    expect(entry?.title).toBe("Thinking used the output limit");
    expect(entry?.preview).toBe("Asking again with a larger output limit.");
    expect(entry?.details).toMatchObject({ reason: "output_cap_thinking", response_id: "r1" });
  });

  it("says why on the Working line until the retry's first token", () => {
    const { state, apply } = bound();
    apply(thinking("Let me weigh every option", "r1"), retract("r1", "output_cap_thinking"));
    expect(state.awaitingFirstToken).toBe(true);
    expect(state.retryingReply).toBe(true);
    expect(state.retryReason).toBe("output_cap_thinking");
    expect(retryLine(state.retryReason)).toBe("Out of room to think. Asking again with a larger limit");

    apply(thinking("Shorter.", "r2"));
    expect(state.awaitingFirstToken).toBe(false);
    expect(state.retryingReply).toBe(false);
    expect(state.retryReason).toBeNull();
  });

  it("says a cut tool call is asked again with a larger limit (TD-5461)", () => {
    const { state, apply } = bound();
    apply(delta("Writing the page now.", "r1"), retract("r1", "output_cap_tool_call"));
    expect(state.retryReason).toBe("output_cap_tool_call");
    expect(retryLine(state.retryReason)).toBe(
      "Out of room for a tool call. Asking again with a larger limit",
    );
    const entry = eventToEntry(retract("r1", "output_cap_tool_call"));
    expect(entry?.title).toBe("Tool call ran past the output limit");
    expect(entry?.preview).toBe("Asking again with a larger output limit.");
  });

  it("keeps the interrupted wording for a stall", () => {
    const { state, apply } = bound();
    apply(delta("The fix is", "r1"), retract("r1"));
    expect(state.retryReason).toBe("stream_stalled");
    expect(retryLine(state.retryReason)).toBe("Reply interrupted. Asking again");
    expect(retryLine(null)).toBe("Reply interrupted. Asking again");
  });

  it("leaves only the retry's thinking and the failure line when the retry is empty too", () => {
    const { state, apply, reply } = bound();
    apply(
      thinking("First pass, far too long", "r1"),
      retract("r1", "output_cap_thinking"),
      thinking("Second pass", "r2"),
      // The failure line carries no response id, so nothing withdraws it.
      delta(CAP_LINE),
      turnComplete("output_cap_thinking"),
    );

    expect(reply().reasoning).toBe("Second pass");
    expect(reply().text).toBe(CAP_LINE);
    expect(reply().complete).toBe(true);
    expect(state.lastTurnError).toBe("output_cap_thinking");
    expect(state.awaitingFirstToken).toBe(false);
  });
});
