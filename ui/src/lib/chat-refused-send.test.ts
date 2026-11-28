// COMPOSER-04: a send the daemon refuses comes back. Its bubble goes, the
// text and files return to the composer with the reason, and the chat stops
// waiting for a turn that will never start.

import { describe, expect, it } from "vitest";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { createDraftStore } from "./draft-store";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

function memoryDrafts() {
  const map = new Map<string, string>();
  return createDraftStore({
    getItem: (k) => map.get(k) ?? null,
    setItem: (k, v) => void map.set(k, v),
    removeItem: (k) => void map.delete(k),
  });
}

function bound() {
  const sent: ClientMessageUnion[] = [];
  const deps: ChatDeps = {
    send: (msg) => {
      sent.push(msg);
      return true;
    },
    attach: () => {},
    detach: () => {},
    drafts: memoryDrafts(),
  };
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
  } as DaemonEventUnion);
  return { store, state, sent };
}

const png = { name: "chart.png", size: 4, content_b64: "AAAA" };

function refusal(): DaemonEventUnion {
  return {
    type: "error",
    code: "attachment_no_vision",
    message: "chart.png is an image, and this chat's model cannot read images. Nothing was sent.",
    session_id: "s1",
    in_reply_to: "user_message",
  } as DaemonEventUnion;
}

describe("a refused send", () => {
  it("gives back the text, the files and the reason, and stops waiting", () => {
    const { store, state } = bound();
    expect(store.sendUserMessage("what does this show?", [png])).toBe(true);
    expect(state.messages.filter((m) => m.role === "user")).toHaveLength(1);
    expect(state.awaitingFirstToken).toBe(true);

    store.applyEvent(refusal());

    expect(state.messages.filter((m) => m.role === "user")).toHaveLength(0);
    expect(state.draft).toBe("what does this show?");
    expect(state.awaitingFirstToken).toBe(false);
    expect(state.refusedSend?.files.map((f) => f.name)).toEqual(["chart.png"]);
    expect(state.refusedSend?.message).toContain("Nothing was sent");
  });

  it("keeps whatever was typed after it", () => {
    const { store, state } = bound();
    store.sendUserMessage("first", [png]);
    state.draft = "typed since";
    store.applyEvent(refusal());
    expect(state.draft).toBe("first\n\ntyped since");
  });

  it("lets an accepted send's files go", () => {
    const { store, state } = bound();
    store.sendUserMessage("ok", [png]);
    store.applyEvent({
      type: "user_turn",
      session_id: "s1",
      turn_id: "t1",
      content: "ok",
      steer: null,
      seq: 2,
    } as DaemonEventUnion);
    store.applyEvent(refusal());
    expect(state.refusedSend).toBeNull();
  });
});
