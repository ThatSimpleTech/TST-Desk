// Held messages after a restart (TD-5155). Node environment: the store is
// driven exactly as the connection fan-out and the components drive it.

import { describe, expect, it } from "vitest";
import { droppedNote, FOLLOWS } from "./chat-held";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { ClientMessageUnion, DaemonEventUnion, QueuedMessageEntry } from "./protocol";

function boundStore(sendResult = true) {
  const sent: ClientMessageUnion[] = [];
  const deps: ChatDeps = {
    send: (msg) => {
      sent.push(msg);
      return sendResult;
    },
    attach: () => {},
    detach: () => {},
    drafts: { schedule: () => {}, flush: () => {}, restore: () => "" },
  };
  const state = createChatState();
  const store = createChatStore(deps, state);
  store.applyEvent({
    type: "session_list",
    seq: 1,
    sessions: ["s1", "s2"].map((id, i) => ({
      session_id: id,
      workspace_path: "/workspace",
      state: "idle",
      created_at: "2026-10-19T10:00:00Z",
      updated_at: `2026-10-19T1${i === 0 ? 1 : 0}:00:00Z`,
      event_count: 0,
      archived: false,
      starred: false,
    })),
  });
  return { store, state, sent };
}

function entries(messages: Partial<QueuedMessageEntry>[]): QueuedMessageEntry[] {
  return messages.map((m, i) => ({
    queued_id: m.queued_id ?? `q${i + 1}`,
    content: m.content ?? `message ${i + 1}`,
    images_dropped: m.images_dropped ?? 0,
  }));
}

function held(messages: Partial<QueuedMessageEntry>[], sessionId = "s1"): DaemonEventUnion {
  return { type: "queued_messages", session_id: sessionId, seq: 9, messages: entries(messages) };
}

/** What begins by itself after the restart, beside nothing that is held. */
function follows(...messages: Partial<QueuedMessageEntry>[]): DaemonEventUnion {
  return { type: "queued_messages", session_id: "s1", seq: 9, messages: [], following: entries(messages) };
}

describe("held messages", () => {
  it("shows the daemon's latest list, whole", () => {
    const { store, state } = boundStore();
    store.applyEvent(held([{ content: "also check b" }, { content: "and c", images_dropped: 2 }]));
    expect(state.held.map((r) => [r.id, r.text, r.imagesDropped])).toEqual([
      ["q1", "also check b", 0],
      ["q2", "and c", 2],
    ]);
    store.applyEvent(held([{ queued_id: "q2", content: "and c" }]));
    expect(state.held.map((r) => r.id)).toEqual(["q2"]);
  });

  it("ignores another session's list, and a bind starts empty", () => {
    const { store, state } = boundStore();
    store.applyEvent(held([{ content: "not mine" }], "s2"));
    expect(state.held).toEqual([]);
    store.applyEvent(held([{ content: "mine" }]));
    store.selectSession("s2", "idle");
    expect(state.held).toEqual([]);
  });

  it("Send asks the daemon and keeps the row until its next list", () => {
    const { store, state, sent } = boundStore();
    store.applyEvent(held([{ content: "also check b" }]));
    expect(store.sendHeldMessage("q1")).toBe(true);
    expect(sent).toEqual([{ type: "send_queued", session_id: "s1", queued_id: "q1" }]);
    // No user_message, no local echo: the user_turn will bring the row.
    expect(state.messages).toEqual([]);
    expect(state.held[0].pending).toBe(true);
    expect(state.awaitingFirstToken).toBe(true);
    // A second click cannot ask twice.
    expect(store.sendHeldMessage("q1")).toBe(false);
    expect(store.removeHeldMessage("q1")).toBe(false);
    expect(sent).toHaveLength(1);
    store.applyEvent(held([]));
    expect(state.held).toEqual([]);
  });

  it("Remove asks the daemon to drop it", () => {
    const { store, sent } = boundStore();
    store.applyEvent(held([{ content: "never mind" }]));
    expect(store.removeHeldMessage("q1")).toBe(true);
    expect(sent).toEqual([{ type: "remove_queued", session_id: "s1", queued_id: "q1" }]);
  });

  it("a refused Send leaves the row held and the composer alone", () => {
    const { store, state } = boundStore();
    state.draft = "typing";
    store.applyEvent(held([{ content: "also check b" }]));
    store.sendHeldMessage("q1");
    store.applyEvent({
      type: "error",
      seq: 1,
      code: "daemon_draining",
      message: "TST Desk is about to restart.",
      session_id: "s1",
      in_reply_to: "send_queued",
    });
    expect(state.held.map((r) => [r.id, r.pending])).toEqual([["q1", false]]);
    expect(state.draft).toBe("typing");
    expect(state.awaitingFirstToken).toBe(false);
  });

  it("a send the daemon held loses its echo row: it is held, not in the transcript", () => {
    const { store, state } = boundStore();
    store.applyEvent({ type: "session_state", session_id: "s1", state: "paused", seq: 2 });
    expect(store.sendUserMessage("also check b")).toBe(true);
    expect(state.messages.map((m) => m.text)).toEqual(["also check b"]);
    // The daemon restarted; the window re-attached and got the list.
    store.applyEvent(held([{ content: "also check b" }]));
    expect(state.messages).toEqual([]);
    expect(state.held.map((r) => r.text)).toEqual(["also check b"]);
  });

  it("a fresh send that matches a row already held keeps its echo (TD-5158)", () => {
    const { store, state } = boundStore();
    store.applyEvent(held([{ queued_id: "q1", content: "yes" }, { queued_id: "q2", content: "no" }]));
    store.applyEvent({ type: "session_state", session_id: "s1", state: "paused", seq: 2 });
    expect(store.sendUserMessage("yes")).toBe(true);
    // Another window removes "no"; the daemon logs the list again.
    store.applyEvent(held([{ queued_id: "q1", content: "yes" }]));
    expect(state.messages.map((m) => m.text)).toEqual(["yes"]);
    // The send is still ours: its user_turn adopts the echo row.
    store.applyEvent({ type: "user_turn", session_id: "s1", turn_id: "t1", content: "yes", seq: 3 });
    expect(state.messages.filter((m) => m.role === "user").map((m) => m.turnId)).toEqual(["t1"]);
  });

  it("an attachment send the daemon held loses its echo too", () => {
    const { store, state } = boundStore();
    store.applyEvent({ type: "session_state", session_id: "s1", state: "paused", seq: 2 });
    store.sendUserMessage("read this", [{ name: "notes.txt", size: 5, content_b64: "aGVsbG8=" }]);
    expect(state.messages.map((m) => m.text)).toEqual(["read this"]);
    // The daemon's copy folds the file in after a blank line.
    store.applyEvent(held([{ content: "read this\n\n--- attached file: notes.txt (5 bytes) ---\nhello" }]));
    expect(state.messages).toEqual([]);
  });

  it("a list that still names a pending row frees it, and so does a reconnect", () => {
    const { store, state } = boundStore();
    store.applyEvent(held([{ content: "also check b" }]));
    store.sendHeldMessage("q1");
    expect(state.held[0].pending).toBe(true);
    store.reconnected();
    expect(state.held[0].pending).toBe(false);
    store.sendHeldMessage("q1");
    // The daemon restarted before it took the Send: its revive lists the row again.
    store.applyEvent(held([{ content: "also check b" }]));
    expect(state.held[0].pending).toBe(false);
    expect(store.sendHeldMessage("q1")).toBe(true);
  });

  it("does nothing for an id that is not held", () => {
    const { store, sent } = boundStore();
    expect(store.sendHeldMessage("q9")).toBe(false);
    expect(sent).toEqual([]);
  });
});

describe("messages that follow the turn that goes on (TD-5587)", () => {
  function begins(turnId: string, content: string, seq = 12): DaemonEventUnion {
    return { type: "user_turn", session_id: "s1", turn_id: turnId, content, seq };
  }

  it("are shown until their turn begins, each once", () => {
    const { store, state } = boundStore();
    store.applyEvent(begins("t1", "the first", 2));
    store.applyEvent(follows({ content: "two" }, { content: "three" }));
    expect(state.following.map((r) => [r.id, r.text])).toEqual([["q1", "two"], ["q2", "three"]]);
    expect(state.held).toEqual([]);
    store.applyEvent(begins("q1", "two"));
    expect(state.following.map((r) => r.text)).toEqual(["three"]);
    expect(state.messages.map((m) => [m.text, m.turnId])).toEqual([["the first", "t1"], ["two", "q1"]]);
    // The list again, as a second window's Remove makes it, does not bring it back.
    store.applyEvent(follows({ content: "two" }, { content: "three" }));
    expect(state.following.map((r) => r.text)).toEqual(["three"]);
    store.applyEvent(begins("q2", "three", 14));
    expect(state.following).toEqual([]);
    expect(state.messages).toHaveLength(3);
  });

  it("can be taken out, and never sent a second time", () => {
    const { store, state, sent } = boundStore();
    store.applyEvent(follows({ content: "two" }, { content: "three" }));
    expect(store.sendHeldMessage("q1")).toBe(false);
    expect(store.removeHeldMessage("q1")).toBe(true);
    expect(store.removeHeldMessage("q1")).toBe(false);
    expect(sent).toEqual([{ type: "remove_queued", session_id: "s1", queued_id: "q1" }]);
    // Its turn began first: the row can be clicked again until its user_turn is here.
    store.applyEvent({
      type: "error",
      seq: 1,
      code: "queued_not_found",
      message: "That queued message is no longer waiting: it was sent or removed.",
      session_id: "s1",
      in_reply_to: "remove_queued",
    });
    expect(state.following.map((r) => r.pending)).toEqual([false, false]);
    store.applyEvent(follows({ queued_id: "q2", content: "three" }));
    expect(state.following.map((r) => r.text)).toEqual(["three"]);
  });

  it("take the place of the bubble that this window sent them with", () => {
    const { store, state, sent } = boundStore();
    store.sendUserMessage("two");
    const [message] = sent;
    if (message?.type !== "user_message" || message.message_id == null) throw new Error("no message id");
    expect(state.messages.map((m) => m.text)).toEqual(["two"]);
    store.applyEvent(follows({ queued_id: message.message_id, content: "two" }));
    expect(state.messages).toEqual([]);
    expect(state.following.map((r) => r.text)).toEqual(["two"]);
    expect(state.awaitingFirstToken).toBe(true);
    store.applyEvent(begins(message.message_id, "two"));
    expect(state.messages.map((m) => m.text)).toEqual(["two"]);
    expect(state.following).toEqual([]);
  });

  it("are another chat's, or gone with the end of this one", () => {
    const { store, state } = boundStore();
    store.applyEvent(follows({ content: "two" }));
    store.selectSession("s2", "idle");
    expect(state.following).toEqual([]);
    store.selectSession("s1", "idle");
    store.applyEvent(follows({ content: "two" }));
    // The engine stopped once more: its next start lists it again.
    const ends = { type: "session_state", session_id: "s1", state: "cancelled", seq: 20 } as const;
    store.applyEvent({ ...ends, reason: "daemon shutdown" });
    expect(state.following).toHaveLength(1);
    store.applyEvent(ends);
    expect(state.following).toEqual([]);
  });

  it("say what an engine without them never did", () => {
    const { store, state } = boundStore();
    store.applyEvent(held([{ content: "also check b" }]));
    expect(state.following).toEqual([]);
    expect(FOLLOWS).toBe("Sent, waiting for its turn");
  });
});

describe("droppedNote", () => {
  it("names lost images, and is null when none were", () => {
    expect(droppedNote(0)).toBeNull();
    expect(droppedNote(1)).toBe("1 attached image was not kept and will not be sent");
    expect(droppedNote(3)).toBe("3 attached images were not kept and will not be sent");
  });
});
