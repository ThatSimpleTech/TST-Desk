// @vitest-environment jsdom
//
// TD-5470: the model's thinking in step order. Each step's thinking is an
// ordered part of the reply, right before the tool calls or text that step
// produced, so the live step's thinking sits under the earlier tool calls
// instead of above the whole reply.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion } from "./protocol";
import type { ChatMessage, ChatPart } from "./chat-message";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { cloneMessages } from "./chat-fork";
import {
  isThinkingPartExpanded,
  resetDisclosures,
  thinkingPartLabel,
} from "./reasoning-disclosure.svelte.js";
import MessageBubble from "./components/chat/MessageBubble.svelte";

let seq = 1;
const T0 = 1_797_000_000;

function ev(event: Record<string, unknown>, at: number): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ts: T0 + at, ...event } as DaemonEventUnion;
}

const think = (delta: string, at: number, response = "r1") =>
  ev({ type: "assistant_reasoning", delta, response_id: response }, at);
const say = (delta: string, at: number, response = "r1") =>
  ev({ type: "assistant_delta", delta, response_id: response }, at);
const call = (id: string, at: number) =>
  ev({ type: "tool_call", tool_call_id: id, name: "shell", arguments: { command: "ls" } }, at);
const result = (id: string, at: number) =>
  ev({ type: "tool_result", tool_call_id: id, status: "success", output: "ok" }, at);
const done = (at: number) =>
  ev({ type: "turn_complete", tokens: 0, cost: 0, tier: "brain", duration: 1, failed: false }, at);
const retract = (response: string, at: number) =>
  ev({ type: "assistant_retract", response_id: response, reason: "stalled" }, at);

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
        created_at: "2026-12-17T10:00:00Z",
        updated_at: "2026-12-17T10:00:00Z",
        event_count: 0,
        archived: false,
        starred: false,
      },
    ],
  });
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "build it" }, 0));
  const apply = (...events: DaemonEventUnion[]) => events.forEach((e) => store.applyEvent(e));
  return { state, apply };
}

function kinds(row: ChatMessage): ChatPart["kind"][] {
  return (row.parts ?? []).map((p) => p.kind);
}

function thinking(row: ChatMessage, index: number) {
  const part = (row.parts ?? [])[index];
  if (part === undefined || part.kind !== "reasoning") throw new Error(`part ${index} is not thinking`);
  return part.thinking;
}

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;

beforeEach(() => {
  resetDisclosures();
  target = document.createElement("div");
  document.body.appendChild(target);
});

afterEach(() => {
  if (component !== null) unmount(component);
  component = null;
  target.remove();
});

describe("thinking in step order", () => {
  it("puts each step's thinking right before what it did, the live step last", () => {
    const { state, apply } = bound();
    apply(
      think("Look at the files first.", 1),
      call("c1", 3),
      result("c1", 4),
      think("Now the shell ", 5, "r2"),
      think("output says ok.", 6, "r2"),
    );
    const row = state.messages[1];
    expect(kinds(row)).toEqual(["reasoning", "tool", "reasoning"]);
    expect(thinking(row, 0)).toMatchObject({ text: "Look at the files first.", ms: 2000 });
    expect(thinking(row, 2).text).toBe("Now the shell output says ok.");
    expect(thinking(row, 2).ms).toBeUndefined();
    // The live step is open; the earlier one folded once its step moved on.
    expect(isThinkingPartExpanded(row.id, 2, thinking(row, 2), row.complete)).toBe(true);
    expect(isThinkingPartExpanded(row.id, 0, thinking(row, 0), row.complete)).toBe(false);
    // The row still carries the whole thinking for copy and older readers.
    expect(row.reasoning).toBe("Look at the files first.Now the shell output says ok.");
  });

  it("keeps a one-step reply as before: thinking, then the answer", () => {
    const { state, apply } = bound();
    apply(think("Short thought.", 1), say("The answer.", 4), done(5));
    const row = state.messages[1];
    expect(kinds(row)).toEqual(["reasoning", "text"]);
    expect(thinkingPartLabel(thinking(row, 0))).toBe("Thought for 3s");
    expect(row.text).toBe("The answer.");
  });

  it("stops the clock on thinking a turn ends on", () => {
    const { state, apply } = bound();
    apply(think("Thinking, then stopped.", 1), done(6));
    const row = state.messages[1];
    expect(thinking(row, 0).ms).toBe(5000);
    expect(isThinkingPartExpanded(row.id, 0, thinking(row, 0), row.complete)).toBe(false);
  });

  it("closes a step's thinking at a todo note too", () => {
    const { state, apply } = bound();
    apply(
      think("All items are done.", 1),
      ev({ type: "todo_loop", kind: "review_started", round: 1, open_items: 0, next_item: null }, 2),
      think("Rerun the checks.", 3, "r2"),
    );
    const row = state.messages[1];
    expect(kinds(row)).toEqual(["reasoning", "todo", "reasoning"]);
    expect(thinking(row, 0).ms).toBe(1000);
  });

  it("takes a withdrawn response's thinking back off the row", () => {
    const { state, apply } = bound();
    apply(think("First step.", 1), call("c1", 2), result("c1", 3), think("Stalled thought", 4, "r2"));
    apply(retract("r2", 5));
    const row = state.messages[1];
    expect(kinds(row)).toEqual(["reasoning", "tool"]);
    expect(row.reasoning).toBe("First step.");
    apply(think("Retried thought.", 6, "r3"));
    expect(kinds(row)).toEqual(["reasoning", "tool", "reasoning"]);
    expect(thinking(row, 2).text).toBe("Retried thought.");
  });

  it("cuts back thinking a withdrawn response grew", () => {
    const { state, apply } = bound();
    apply(think("Kept part. ", 1, "r1"), think("withdrawn part", 2, "r2"));
    apply(retract("r2", 3));
    const row = state.messages[1];
    expect(kinds(row)).toEqual(["reasoning"]);
    expect(thinking(row, 0).text).toBe("Kept part. ");
  });

  it("keeps the order, and its own copy, in a fork's snapshot", () => {
    const { state, apply } = bound();
    apply(think("Plan.", 1), call("c1", 2), result("c1", 3), think("Next.", 4, "r2"));
    const [, copy] = cloneMessages(state.messages);
    expect(kinds(copy)).toEqual(["reasoning", "tool", "reasoning"]);
    apply(think(" More.", 5, "r2"));
    expect(thinking(copy, 2).text).toBe("Next.");
    expect(copy.tools?.[0]).toBe((copy.parts?.[1] as Extract<ChatPart, { kind: "tool" }>).tool);
  });
});

describe("in the window", () => {
  function labels(): string[] {
    return [...target.querySelectorAll(".fold .label")].map((el) => el.textContent?.trim() ?? "");
  }

  it("draws the live thinking under the earlier tool calls", () => {
    const { state, apply } = bound();
    apply(
      think("Look at the files first.", 1),
      call("c1", 3),
      result("c1", 4),
      call("c2", 5),
      result("c2", 6),
      think("Now fix the shader.", 7, "r2"),
    );
    component = mount(MessageBubble, { target, props: { message: state.messages[1] } });
    flushSync();
    // TD-5522: two finished calls of one tool are one row.
    expect(labels()).toEqual(["Thought for 2s", "shell × 2", "Thinking"]);
    const folds = [...target.querySelectorAll(".fold")];
    expect(folds[2].textContent).toContain("Now fix the shader.");
    expect(folds[0].textContent).not.toContain("Look at the files first.");
  });

  it("still shows an older row's thinking, which has no parts, above the answer", () => {
    const message: ChatMessage = {
      id: "m9",
      role: "assistant",
      text: "The answer.",
      complete: true,
      at: null,
      reasoning: "An older thought.",
      reasoningStartedAt: 0,
      reasoningMs: 2000,
      parts: [{ kind: "text", text: "The answer." }],
    };
    component = mount(MessageBubble, { target, props: { message } });
    flushSync();
    expect(labels()).toEqual(["Thought for 2s"]);
    // The one block sits first in the reply, above the answer.
    const reply = target.querySelector(".assistant-msg");
    expect(reply?.firstElementChild?.classList.contains("fold")).toBe(true);
  });
});
