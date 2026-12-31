// A chat after it was shortened for the agent (TD-5597): one line where that
// happened, and what the first frame of an old chat left out comes when asked
// for. Node environment: the store is driven as the connection drives it.

import { describe, expect, it } from "vitest";
import { nextUserIndex, noticeCopy } from "./chat-history";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { ClientMessageUnion, DaemonEventUnion, HistoryMessage } from "./protocol";

const LINE = "The agent now works from a summary of what is above. The full chat is still here.";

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
  sent.length = 0;
  return { store, state, sent };
}

type Store = ReturnType<typeof boundStore>;

const said = (role: "user" | "assistant", text: string, more: Partial<HistoryMessage> = {}): HistoryMessage => ({
  role,
  text,
  tools: [],
  user_index: null,
  folded_turns: 0,
  ...more,
});

function history(messages: HistoryMessage[], older: string | null, userTurns = 4): DaemonEventUnion {
  return {
    type: "conversation_history",
    session_id: "s1",
    seq: 1,
    messages,
    user_turns: userTurns,
    truncated: older !== null,
    older,
  };
}

const part = (key: string, messages: HistoryMessage[], older: string | null = null): DaemonEventUnion => ({
  type: "history_part",
  session_id: "s1",
  seq: 1,
  part: key,
  messages,
  truncated: older !== null,
  older,
});

let seq = 100;
const turn = (n: number, answer = `answer ${n}`): DaemonEventUnion[] => [
  { type: "user_turn", session_id: "s1", turn_id: `t${n}`, content: `ask ${n}`, seq: ++seq },
  { type: "assistant_delta", session_id: "s1", delta: answer, seq: ++seq },
  {
    type: "turn_complete",
    session_id: "s1",
    tokens: 1,
    cost: 0,
    tier: "brain",
    duration: 1,
    failed: false,
    error_code: null,
    seq: ++seq,
  },
];

const compacted = (more: Partial<Extract<DaemonEventUnion, { type: "context_compacted" }>> = {}): DaemonEventUnion => ({
  type: "context_compacted",
  session_id: "s1",
  dropped_messages: 6,
  kept_messages: 3,
  tokens_before: 9000,
  tokens_after: 900,
  seq: ++seq,
  ...more,
});

const refused = (session_id: string): DaemonEventUnion =>
  ({ type: "error", code: "history_not_found", message: "", in_reply_to: "load_history", seq: 1, session_id }) as DaemonEventUnion;
const apply = ({ store }: Store, ...events: DaemonEventUnion[]): void => events.forEach((e) => store.applyEvent(e));
const texts = ({ state }: Store): string[] => state.messages.map((m) => (m.role === "notice" ? noticeCopy(m) : m.text));

describe("the line where a chat was shortened", () => {
  it.each(["auto", "manual", "from_here", undefined] as const)("stands under what the summary is of (%s)", (trigger) => {
    const chat = boundStore();
    apply(chat, ...turn(0), ...turn(1), compacted({ trigger }));
    expect(texts(chat)).toEqual(["ask 0", "answer 0", "ask 1", "answer 1", LINE]);
    apply(chat, ...turn(2));
    expect(texts(chat).slice(4)).toEqual([LINE, "ask 2", "answer 2"]);
    expect(chat.state.messages[5].userIndex).toBe(2);
    expect(nextUserIndex(chat.state)).toBe(3);
  });

  it("stands before the message that waits for its answer", () => {
    const chat = boundStore();
    const [ask, ...reply] = turn(1);
    apply(chat, ...turn(0), ask, compacted(), ...reply);
    expect(texts(chat)).toEqual(["ask 0", "answer 0", LINE, "ask 1", "answer 1"]);
  });

  it("ends the text written so far when it comes in the middle of a turn", () => {
    const chat = boundStore();
    const [ask, delta, end] = turn(0, "I look.");
    apply(chat, ask, delta, compacted());
    expect(chat.state.messages[1].complete).toBe(true);
    apply(chat, { type: "assistant_delta", session_id: "s1", delta: "Done.", seq: ++seq }, end);
    expect(texts(chat)).toEqual(["ask 0", "I look.", LINE, "Done."]);
  });

  it("is there once for two in a row, and says when the summary failed", () => {
    const chat = boundStore();
    apply(chat, ...turn(0), compacted(), compacted({ fallback: "the model did not answer" }));
    expect(texts(chat).slice(2)).toEqual([
      "The agent now works from a shortened copy of what is above. The full chat is still here.",
    ]);
  });

  it.each(["fold", "inflight_trim", "clear_stale", "size_refusal"] as const)("is not there for %s", (trigger) => {
    const chat = boundStore();
    apply(chat, ...turn(0), compacted({ trigger }));
    apply(chat, compacted({ session_id: "s2" }));
    expect(texts(chat)).toEqual(["ask 0", "answer 0"]);
  });
});

describe("older messages", () => {
  it("come in parts, in front of what is shown, until there are none", () => {
    const chat = boundStore();
    apply(chat, history([said("user", "old 2", { user_index: 2 }), said("assistant", "said 2")], "t2", 3), ...turn(3));
    const line = chat.state.messages[0];
    expect(noticeCopy(line)).toBe("Older messages in this chat are not shown.");
    expect(chat.store.loadPart(line.id)).toBe(true);
    expect(chat.store.loadPart(line.id)).toBe(true);
    expect(chat.sent).toEqual([{ type: "load_history", session_id: "s1", part: "t2" }]);
    expect(chat.state.messages[0].loading).toBe(true);

    apply(chat, part("t2", [said("user", "old 1", { user_index: 1 }), said("assistant", "said 1")], "s7"));
    expect(texts(chat).slice(1)).toEqual(["old 1", "said 1", "old 2", "said 2", "ask 3", "answer 3"]);
    expect(chat.state.messages[0]).toMatchObject({ notice: "truncated", part: "s7" });
    expect(chat.state.messages[0].loading).toBeUndefined();

    chat.store.loadPart(chat.state.messages[0].id);
    apply(chat, part("s7", [said("user", "old 0"), said("assistant", "said 0")]));
    expect(texts(chat)).toEqual(["old 0", "said 0", "old 1", "said 1", "old 2", "said 2", "ask 3", "answer 3"]);
    expect(chat.state.messages.at(-2)?.userIndex).toBe(3);
    expect(nextUserIndex(chat.state)).toBe(4);
    expect(new Set(chat.state.messages.map((m) => m.id)).size).toBe(8);
  });

  it("say at the end when the chat had more that is gone", () => {
    const chat = boundStore();
    apply(chat, history([said("user", "old", { user_index: 3 })], "s4"));
    apply(chat, { ...part("s4", [said("user", "older")]), truncated: true } as DaemonEventUnion);
    expect(texts(chat)).toEqual(["Older messages in this chat are not shown.", "older", "old"]);
    expect(chat.store.loadPart(chat.state.messages[0].id)).toBe(false);
  });

  it("are not offered by an engine that cannot send them", () => {
    const chat = boundStore();
    apply(chat, { ...history([said("user", "old", { user_index: 0 })], null), truncated: true } as DaemonEventUnion);
    expect(chat.state.messages[0].notice).toBe("truncated");
    expect(chat.store.loadPart(chat.state.messages[0].id)).toBe(false);
    expect(chat.sent).toEqual([]);
  });

  it("can be asked for again after a refusal and after the connection was lost", () => {
    const chat = boundStore();
    apply(chat, history([said("user", "old", { user_index: 3 })], "t3"));
    const { id } = chat.state.messages[0];
    chat.store.loadPart(id);
    apply(chat, refused("s2"));
    expect(chat.state.messages[0].loading).toBe(true);
    apply(chat, refused("s1"));
    expect(chat.state.messages[0].loading).toBeUndefined();
    chat.store.loadPart(id);
    chat.store.reconnected();
    expect(chat.state.messages[0].loading).toBeUndefined();
    chat.store.loadPart(id);
    expect(chat.sent).toHaveLength(3);
  });

  it("of another chat, or that nobody asked for, change nothing", () => {
    const chat = boundStore();
    apply(chat, history([said("user", "old", { user_index: 3 })], "t3"));
    apply(chat, { ...part("t3", [said("user", "no")]), session_id: "s2" } as DaemonEventUnion, part("t2", [said("user", "no")]));
    expect(texts(chat).slice(1)).toEqual(["old"]);
  });
});

describe("a message that was cut", () => {
  const cut = [
    said("user", "start ...", { user_index: 0, whole: "w1" }),
    said("assistant", "reply ...", { whole: "w2", tools: [{ tool_call_id: "c", name: "fs_read", arguments: {} }] }),
    said("summary" as "user", "sum ...", { whole: "w3", folded_turns: 1 }),
  ];

  it("shows its whole text in its place", () => {
    const chat = boundStore();
    apply(chat, history(cut, null, 2));
    for (const row of [...chat.state.messages]) chat.store.loadPart(row.id);
    apply(
      chat,
      part("w1", [said("user", "start to [REDACTED] end", { masked: true })]),
      part("w2", [said("assistant", "reply to the end")]),
      part("w3", [said("assistant", "sum to the end")]),
    );
    const [mine, reply, summary] = chat.state.messages;
    expect(mine).toMatchObject({ text: "start to [REDACTED] end", masked: true, userIndex: 0 });
    expect(reply.parts?.map((p) => p.kind)).toEqual(["text", "tool"]);
    expect(reply.parts?.[0]).toMatchObject({ text: "reply to the end" });
    expect(summary).toMatchObject({ notice: "summarized", text: "sum to the end", foldedTurns: 1 });
    expect(chat.state.messages.every((m) => m.part === undefined && m.loading === undefined)).toBe(true);
  });

  it("is sent again whole", () => {
    const chat = boundStore();
    apply(chat, history(cut.slice(0, 2), null, 1));
    expect(chat.store.retryLastUserMessage()).toBe(true);
    expect(chat.sent.map((m) => m.type)).toEqual(["load_history"]);
    apply(chat, part("w1", [said("user", "start to end")]));
    expect(chat.sent[1]).toMatchObject({ type: "fork_from", user_index: 0, content: "start to end" });
  });

  it("is not sent again later when its whole text did not come at first", () => {
    for (const lost of ["refused", "reconnected"]) {
      const chat = boundStore();
      apply(chat, history([said("user", "start to", { whole: "w1", user_index: 0 })], null, 1));
      chat.store.retryLastUserMessage();
      if (lost === "refused") apply(chat, refused("s1"));
      else chat.store.reconnected();
      chat.store.loadPart(chat.state.messages[0].id);
      apply(chat, part("w1", [said("user", "start to end")]));
      expect(chat.sent.map((m) => m.type), lost).toEqual(["load_history", "load_history"]);
      expect(texts(chat)).toEqual(["start to end"]);
    }
  });
});
