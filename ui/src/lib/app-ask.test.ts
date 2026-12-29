// @vitest-environment jsdom
//
// The app's own questions at the end of a turn ("does the message want the older
// work?", "is the goal met?", "do it now") and the answers that are only a line
// for the app: the chat shows neither, live or on a replay, and still shows every
// other reply to them.

import { describe, expect, it } from "vitest";
import { createAppAsk, mayBeForApp } from "./app-ask";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import type { DaemonEventUnion, TodoLoopKind } from "./protocol";
import fixtures from "./protocol-fixtures.json";
import { renderMarkdown } from "./markdown";
import { eventToEntry } from "./timeline";

let seq = 1;

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

const delta = (text: string, responseId: string) => ev({ type: "assistant_delta", delta: text, response_id: responseId });
const thinking = (text: string, responseId: string) =>
  ev({ type: "assistant_reasoning", delta: text, response_id: responseId });
const asked = (kind: TodoLoopKind = "older_asked") => ev({ type: "todo_loop", kind, round: 0, open_items: 1 });
const retract = (responseId: string, reason: string) =>
  ev({ type: "assistant_retract", response_id: responseId, reason });
const toolCall = () =>
  ev({ type: "tool_call", tool_call_id: "c1", name: "read_file", arguments: { path: "a" }, decision_class: "A" });
const ended = () =>
  ev({ type: "turn_complete", tokens: 1, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null });

function chat() {
  const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
  const state = createChatState();
  const store = createChatStore(deps, state);
  const row = { state: "idle", created_at: "2026-12-24T10:00:00Z", updated_at: "2026-12-24T10:00:00Z" };
  const flags = { event_count: 0, archived: false, starred: false };
  const sessions = [{ session_id: "s1", workspace_path: "/w", ...row, ...flags }];
  store.applyEvent({ type: "session_list", seq: 1, sessions } as unknown as DaemonEventUnion);
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "what does it do?" }));
  store.applyEvent(delta("It reads the year.", "r1"));
  return {
    state,
    /** Apply each event; the reply's text after every one of them. */
    seen: (...events: DaemonEventUnion[]) =>
      events.map((event) => {
        store.applyEvent(event);
        return state.messages[state.messages.length - 1].text;
      }),
  };
}

/** The question the chat shows no line for, its answer in two pieces, and the reason it goes. */
const ANSWERS: [TodoLoopKind, string, string, string][] = [
  ["older_asked", "Not ask", "ed for.", "not_asked_for"],
  ["compared", "Goal:", " met", "goal_met"],
  ["promise_asked", "Nothing to ", "do now", "nothing_to_do"],
];

// Two answers of one turn were set against each other: "...reads the year.No, ...",
// and one after a table went into its cells, which are not drawn (TD-5582).
describe("another reply in the same turn", () => {
  it("stands in a paragraph of its own, also after a table", () => {
    const { state, seen } = chat();
    seen(delta("\n\n| tea | 3 |\n| - | - |\n| bread | 4 |", "r1"), delta("Tea has", "r2"), delta(" no price.", "r2"), ended());
    const [part] = state.messages[state.messages.length - 1].parts!;
    if (part.kind !== "text") throw new Error("no text");
    expect(renderMarkdown(part.text)).toContain("<p>Tea has no price.</p>");
  });

  it("goes on in the same line when it was cut at the length limit", () => {
    const { seen } = chat();
    const cut = ev({ type: "assistant_model", response_id: "r2", tier: "brain", model: "m", continues: true });
    expect(seen(cut, delta(" And the mon", "r2"), delta("th.", "r2")).pop()).toBe("It reads the year. And the month.");
  });

  it("is a paragraph of its own in what is copied, too, when a step came between", () => {
    const { seen } = chat();
    expect(seen(toolCall(), delta("It is a leap year.", "r2")).pop()).toBe("It reads the year.\n\nIt is a leap year.");
  });
});

describe("the app's questions at the end of a turn", () => {
  it.each(ANSWERS)("%s: shows neither the question nor its answer, and asks nothing again", (kind, one, two, why) => {
    const { state, seen } = chat();
    const texts = seen(asked(kind), delta(one, "r2"), delta(two, "r2"), retract("r2", why));
    expect(new Set(texts)).toEqual(new Set(["It reads the year."]));
    expect(state.retryingReply).toBe(false);
    expect(state.awaitingFirstToken).toBe(false);

    seen(ended());
    const reply = state.messages[state.messages.length - 1];
    expect(reply.parts).toEqual([{ kind: "text", text: "It reads the year." }]);
    expect(reply.complete).toBe(true);
    expect(state.turnState).toBeNull();
  });

  it.each(["review_started", "sent_back"] as const)("%s keeps its line, and the goal line after it is hidden", (kind) => {
    const { state, seen } = chat();
    const texts = seen(asked(kind), toolCall(), delta("Goal: ", "r3"), delta("met", "r3"), retract("r3", "goal_met"));
    expect(new Set(texts)).toEqual(new Set(["It reads the year."]));
    seen(ended());
    const parts = state.messages[state.messages.length - 1].parts ?? [];
    expect(parts.map((part) => part.kind)).toEqual(["text", "todo", "tool"]);
  });

  it("takes a reply off again that repeats the one before it", () => {
    const { state, seen } = chat();
    const texts = seen(asked("compared"), delta("It reads the year.", "r2"), retract("r2", "nothing_new"), ended());
    expect(texts.pop()).toBe("It reads the year.");
    expect(state.retryingReply).toBe(false);
    expect(eventToEntry(retract("r2", "nothing_new"))).toBeNull();
  });

  it("takes the thinking before that answer off again", () => {
    const { state, seen } = chat();
    seen(asked(), thinking("The message asks for nothing older.", "r2"), delta("Not asked for", "r2"));
    seen(retract("r2", "not_asked_for"), ended());
    expect(state.messages[state.messages.length - 1].parts).toEqual([{ kind: "text", text: "It reads the year." }]);
  });

  it("shows any other reply to it in full, from the first piece that differs", () => {
    const { seen } = chat();
    const texts = seen(asked(), delta("Not ", "r2"), delta("yet: ", "r2"), delta("on it.", "r2"));
    expect(texts).toEqual([
      "It reads the year.",
      "It reads the year.",
      "It reads the year.\n\nNot yet: ",
      "It reads the year.\n\nNot yet: on it.",
    ]);
  });

  it("shows a goal that is not met", () => {
    const { seen } = chat();
    const texts = seen(asked("compared"), delta("Goal: ", "r2"), delta("not met, the footer", "r2"), ended());
    expect(texts.pop()).toBe("It reads the year.\n\nGoal: not met, the footer");
  });

  it("loses no words that a tool call or the end of the turn follows", () => {
    const first = chat();
    expect(first.seen(asked(), delta("No", "r2"), toolCall()).pop()).toBe("It reads the year.\n\nNo");
    const second = chat();
    expect(second.seen(asked(), delta("No", "r2"), ended()).pop()).toBe("It reads the year.\n\nNo");
    // Nothing withdrew it: it is the only answer there is.
    const third = chat();
    expect(third.seen(asked("compared"), delta("Goal: met", "r2"), ended()).pop()).toBe(
      "It reads the year.\n\nGoal: met",
    );
  });

  it("hides the answer after a tool call too, since it still ends the turn", () => {
    const { seen } = chat();
    const texts = seen(asked(), toolCall(), delta("Not asked for", "r3"), retract("r3", "not_asked_for"));
    expect(new Set(texts)).toEqual(new Set(["It reads the year."]));
  });

  it("holds nothing in a turn without a question", () => {
    const { seen } = chat();
    expect(seen(delta("Not", "r2"))).toEqual(["It reads the year.\n\nNot"]);
    seen(asked(), ended(), ev({ type: "user_turn", turn_id: "t2", content: "and now?" }));
    expect(seen(delta("Not", "r3"))).toEqual(["Not"]);
  });

  it("leaves no entry in the activity list", () => {
    for (const [, , , why] of ANSWERS) expect(eventToEntry(retract("r2", why)), why).toBeNull();
    expect(eventToEntry(fixtures.assistant_retract_goal_met as unknown as DaemonEventUnion)).toBeNull();
    expect(eventToEntry(retract("r2", "stream_stalled"))).not.toBeNull();
  });
});

describe("mayBeForApp", () => {
  it("reads the start of each answer, whatever its case, full stop or markdown", () => {
    const starts = ["", " ", "No", "not asked", "Not asked for", "**Not asked for**", "NOT ASKED FOR.\n"];
    starts.push("Goal", "**Goal: met.**", "goal: MET", "Nothing to", "Nothing to do now.");
    starts.push("The goal is", "Goal: done.", "Objetivo: cumplido");
    for (const text of starts) expect(mayBeForApp(text), text).toBe(true);
    const others = ["Now", "Not asked for that", "Done", "è", "Goal: met, except the footer", "Goal: not", "Nothing is"];
    for (const text of others) expect(mayBeForApp(text), text).toBe(false);
  });

  it("drops what it holds of a reply that broke off, and gives a new one its own start", () => {
    const hold = createAppAsk();
    hold.asked();
    expect(hold.pass("r1", "Not")).toBe("");
    hold.drop("r1");
    expect(hold.pass("r2", "Not")).toBe("");
    expect(hold.pass("r2", " now")).toBe("Not now");
    expect(hold.rest()).toBe("");
  });
});
