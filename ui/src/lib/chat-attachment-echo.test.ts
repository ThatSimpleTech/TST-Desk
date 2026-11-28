// CHAT-02: a message sent with a text file shows once, as typed, with its
// chip. The daemon's copy folds the file's body in for the model; the window
// never shows that copy, so Edit and Retry keep counting turns right.

import { describe, expect, it } from "vitest";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { DaemonEventUnion } from "./protocol";

function bound() {
  const deps: ChatDeps = {
    send: () => true,
    attach: () => {},
    detach: () => {},
    drafts: { restore: () => "", schedule: () => {}, flush: () => {} },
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
  return { store, state };
}

const folded = "message with a file\n\n--- attached file: notes.txt (3 B) ---\nabc\n--- end of notes.txt ---";

function userTurn(seq: number, extra: Record<string, unknown>): DaemonEventUnion {
  return { type: "user_turn", session_id: "s1", turn_id: `t${seq}`, content: folded, seq, ...extra } as DaemonEventUnion;
}

const users = (state: ReturnType<typeof createChatState>) => state.messages.filter((m) => m.role === "user");

describe("a message with a text attachment", () => {
  it("is one row, as typed, with its chip", () => {
    const { store, state } = bound();
    store.sendUserMessage("message with a file", [{ name: "notes.txt", size: 3, content_b64: "YWJj" }]);
    store.applyEvent(
      userTurn(2, { typed: "message with a file", attachments: [{ name: "notes.txt", size: 3 }] }),
    );
    expect(users(state)).toHaveLength(1);
    expect(users(state)[0].text).toBe("message with a file");
    expect(users(state)[0].attachments?.map((a) => a.name)).toEqual(["notes.txt"]);
    expect(users(state)[0].turnId).toBe("t2");
  });

  it("replays as typed with its chip, never as the file's body", () => {
    const { store, state } = bound();
    store.applyEvent(
      userTurn(2, { typed: "message with a file", attachments: [{ name: "notes.txt", size: 3 }] }),
    );
    expect(users(state)[0].text).toBe("message with a file");
    expect(users(state)[0].text).not.toContain("attached file");
    expect(users(state)[0].attachments?.map((a) => a.name)).toEqual(["notes.txt"]);
  });

  it("is still one row from a daemon that sends no typed text", () => {
    const { store, state } = bound();
    store.sendUserMessage("message with a file", [{ name: "notes.txt", size: 3, content_b64: "YWJj" }]);
    store.applyEvent(userTurn(2, {}));
    expect(users(state)).toHaveLength(1);
    expect(users(state)[0].text).toBe("message with a file");
  });

  it("numbers the next message's turn right, so Edit finds it", () => {
    const { store, state } = bound();
    store.sendUserMessage("message with a file", [{ name: "notes.txt", size: 3, content_b64: "YWJj" }]);
    store.applyEvent(userTurn(2, { typed: "message with a file", attachments: [{ name: "notes.txt", size: 3 }] }));
    store.applyEvent({ type: "turn_complete", session_id: "s1", tokens: 1, cost: 0, tier: "brain", duration: 1, seq: 3 } as DaemonEventUnion);
    store.sendUserMessage("plain follow-up");
    store.applyEvent({ type: "user_turn", session_id: "s1", turn_id: "t4", content: "plain follow-up", seq: 4 } as DaemonEventUnion);
    expect(users(state).map((m) => m.userIndex)).toEqual([0, 1]);
  });
});
