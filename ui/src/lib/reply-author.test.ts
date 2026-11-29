// JOURNEY1-10: each reply names the role and model that wrote it, and a
// line marks the hand-over when the chat moves from one role to another.

import { describe, expect, it } from "vitest";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { DaemonEventUnion } from "./protocol";

function chat() {
  const deps: ChatDeps = {
    send: () => true,
    attach: () => {},
    detach: () => {},
    drafts: { restore: () => "", schedule: () => {}, flush: () => {} },
  };
  const state = createChatState();
  const store = createChatStore(deps, state);
  store.selectSession("s1", "idle");
  return { store, state };
}

function said(response: string, tier: "brain" | "worker", model: string): DaemonEventUnion {
  return { type: "assistant_model", session_id: "s1", response_id: response, tier, model, seq: 1 };
}

function text(response: string, delta: string): DaemonEventUnion {
  return { type: "assistant_delta", session_id: "s1", response_id: response, delta, seq: 1 };
}

function done(): DaemonEventUnion {
  return {
    type: "turn_complete",
    session_id: "s1",
    tokens: 1,
    cost: 0,
    tier: "worker",
    duration: 1,
    seq: 1,
  } as DaemonEventUnion;
}

describe("who wrote each reply", () => {
  it("labels each reply and marks the hand-over to the worker", () => {
    const { store, state } = chat();
    store.applyEvent(said("r1", "brain", "acme/sonnet-large"));
    store.applyEvent(text("r1", "Plan: two steps."));
    store.applyEvent(done());
    store.applyEvent(said("r2", "worker", "acme/haiku-small"));
    store.applyEvent(text("r2", "Done."));
    const replies = state.messages.filter((m) => m.role === "assistant");
    expect(replies.map((m) => m.author)).toEqual([
      { tier: "brain", model: "acme/sonnet-large" },
      { tier: "worker", model: "acme/haiku-small" },
    ]);
    const notices = state.messages.filter((m) => m.role === "notice");
    expect(notices.map((m) => m.text)).toEqual(["Now on Worker · acme/haiku-small"]);
  });

  it("marks no hand-over while the tier stays the same", () => {
    const { store, state } = chat();
    store.applyEvent(said("r1", "worker", "m"));
    store.applyEvent(text("r1", "a"));
    store.applyEvent(done());
    store.applyEvent(said("r2", "worker", "m"));
    store.applyEvent(text("r2", "b"));
    expect(state.messages.some((m) => m.role === "notice")).toBe(false);
  });

  it("seals the Brain's reply when the Worker takes over mid-turn", () => {
    // TD-5393 review: the notice was pushed under the open Brain row, which
    // then never completed.
    const { store, state } = chat();
    store.applyEvent(said("r1", "brain", "acme/sonnet-large"));
    store.applyEvent(text("r1", "Plan: two steps."));
    store.applyEvent(said("r2", "worker", "acme/haiku-small"));
    store.applyEvent(text("r2", "Step one done."));
    store.applyEvent(done());
    const rows = state.messages.map((m) => [m.role, m.complete]);
    expect(rows).toEqual([
      ["assistant", true],
      ["notice", true],
      ["assistant", true],
    ]);
    expect(state.messages[2].text).toBe("Step one done.");
  });
});
