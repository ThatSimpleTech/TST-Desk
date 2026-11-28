// COMPOSER-05: queued messages belong to their chat. Looking at another chat
// and coming back keeps every row, files included, and a replayed old turn
// never sends one; the turn that was running when you left still drains them.

import { describe, expect, it } from "vitest";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

function summary(id: string) {
  return {
    session_id: id,
    workspace_path: "/workspace",
    state: "idle",
    created_at: "2026-10-20T10:00:00Z",
    updated_at: "2026-10-20T10:00:00Z",
    event_count: 0,
    archived: false,
    starred: false,
  };
}

function setup() {
  const sent: ClientMessageUnion[] = [];
  const deps: ChatDeps = {
    send: (msg) => {
      sent.push(msg);
      return true;
    },
    attach: () => {},
    detach: () => {},
    drafts: { restore: () => "", schedule: () => {}, flush: () => {} },
  };
  const state = createChatState();
  const store = createChatStore(deps, state);
  store.applyEvent({ type: "session_list", seq: 1, sessions: [summary("s1"), summary("s2")] } as DaemonEventUnion);
  store.selectSession("s1", "idle");
  const userSends = () =>
    sent.filter((m) => m.type === "user_message").map((m) => (m as { content: string }).content);
  return { store, state, userSends };
}

function turn(seq: number, content: string): DaemonEventUnion[] {
  return [
    { type: "user_turn", session_id: "s1", turn_id: `t${seq}`, content, steer: null, seq } as DaemonEventUnion,
    { type: "assistant_delta", session_id: "s1", delta: "working", seq: seq + 1 } as DaemonEventUnion,
  ];
}

function done(seq: number): DaemonEventUnion {
  return { type: "turn_complete", session_id: "s1", tokens: 1, cost: 0, tier: "brain", duration: 1, seq } as DaemonEventUnion;
}

const file = { name: "notes.txt", size: 3, content_b64: "YWJj" };

describe("a queue across a chat switch", () => {
  it("keeps every row, files included, and sends nothing on the replay", () => {
    const { store, state, userSends } = setup();
    store.sendUserMessage("long job");
    for (const e of turn(10, "long job")) store.applyEvent(e);
    store.sendUserMessage("A");
    store.sendUserMessage("B", [file]);
    state.draft = "half-typed";
    expect(state.queued.map((r) => r.text)).toEqual(["A", "B"]);

    store.selectSession("s2", "idle");
    store.selectSession("s1", "idle");
    // The attach replays the running turn, and an older finished one.
    store.applyEvent(done(5));
    for (const e of turn(10, "long job")) store.applyEvent(e);

    expect(state.queued.map((r) => r.text)).toEqual(["A", "B"]);
    expect(state.queued[1].attachments.map((a) => a.name)).toEqual(["notes.txt"]);
    expect(state.draft).toBe("");
    expect(userSends()).toEqual(["long job"]);
  });

  it("drains when the turn that was running ends", () => {
    const { store, state, userSends } = setup();
    store.sendUserMessage("long job");
    for (const e of turn(10, "long job")) store.applyEvent(e);
    store.sendUserMessage("A");
    store.selectSession("s2", "idle");
    store.selectSession("s1", "idle");
    for (const e of turn(10, "long job")) store.applyEvent(e);
    store.applyEvent(done(12));
    expect(userSends()).toEqual(["long job", "A"]);
    expect(state.queued).toEqual([]);
  });
});
