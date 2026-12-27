// @vitest-environment jsdom
//
// TD-5459: the todo loop in the window. The daemon sends `todo_loop` when it
// asks for a list, sends the agent back to an open item, starts or ends a
// review round, or pauses; the chat shows each as one line on the reply.
// Its note to the model is never a user bubble.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion, GoalCheck, TaskListItem, TodoLoop } from "./protocol";
import fixtures from "./protocol-fixtures.json";
import TaskListView from "./components/TaskListView.svelte";
import TodoNoteRow from "./components/chat/TodoNoteRow.svelte";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { replyRows } from "./reply-parts";
import { progressLabel, showTaskStrip, statusLabel } from "./task-list";
import { goalFromEvent, goalLabel, todoFromEvent, todoLabel } from "./todo-loop";

let seq = 1;

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

function todo(kind: TodoLoop["kind"], extra: Partial<TodoLoop> = {}): DaemonEventUnion {
  return ev({ type: "todo_loop", kind, round: 0, open_items: 0, next_item: null, ...extra });
}

const delta = (text: string): DaemonEventUnion => ev({ type: "assistant_delta", delta: text });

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
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "build the page" }));
  const apply = (...events: DaemonEventUnion[]) => events.forEach((e) => store.applyEvent(e));
  return { state, apply };
}

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;

beforeEach(() => {
  target = document.createElement("div");
  document.body.appendChild(target);
});

afterEach(() => {
  if (component !== null) unmount(component);
  component = null;
  target.remove();
});

describe("the todo loop on the reply", () => {
  it("lands each step on the reply it followed, never as a user bubble", () => {
    const { state, apply } = bound();
    apply(
      delta("Next I'll do the footer."),
      todo("sent_back", { open_items: 1, next_item: "Footer" }),
      delta("Footer done."),
      todo("review_started", { round: 1 }),
      delta("Checked: all good."),
      todo("review_clean", { round: 1 }),
    );
    expect(state.messages.map((m) => m.role)).toEqual(["user", "assistant"]);
    const parts = state.messages[1].parts ?? [];
    expect(parts.map((p) => p.kind)).toEqual(["text", "todo", "text", "todo", "text", "todo"]);
    const notes = parts.flatMap((p) => (p.kind === "todo" ? [p.todo.kind] : []));
    expect(notes).toEqual(["sent_back", "review_started", "review_clean"]);
  });

  it("ignores another session's step", () => {
    const { state, apply } = bound();
    apply(delta("Working."), { ...todo("sent_back"), session_id: "other" } as DaemonEventUnion);
    expect(state.messages[1].parts?.map((p) => p.kind)).toEqual(["text"]);
  });

  it("reads the daemon's fixture", () => {
    const note = todoFromEvent(fixtures.todo_loop as TodoLoop);
    expect(note).toEqual({
      kind: "sent_back",
      round: 0,
      openItems: 2,
      nextItem: "Fix the date parser",
      goal: null,
    });
  });
});

describe("wording", () => {
  it("says what the loop did in plain words", () => {
    const label = (kind: TodoLoop["kind"], extra: Partial<TodoLoop> = {}) =>
      todoLabel(todoFromEvent(todo(kind, extra) as TodoLoop));
    expect(label("list_asked")).toBe("Asked the agent to write its todo list before going on");
    expect(label("sent_back", { open_items: 2, next_item: "Footer" })).toBe(
      "Sent back to work: 2 items still open, next “Footer”",
    );
    expect(label("sent_back", { open_items: 1 })).toBe("Sent back to work: 1 item still open");
    expect(label("review_started", { round: 2 })).toBe("Review round 2: re-running each item's check");
    expect(label("review_clean", { round: 2 })).toBe("Review round 2 found nothing to fix");
    expect(label("review_limit", { round: 5 })).toBe(
      "Review stopped at the limit of 5 rounds; the last round still changed files",
    );
    expect(label("review_limit", { round: 5, open_items: 2, blocked_items: ["Deploy"] })).toBe(
      "Review stopped at the limit of 5 rounds; 2 items still open; blocked: “Deploy”",
    );
    expect(label("review_limit", { round: 1, open_items: 1 })).toBe(
      "Review stopped at the limit of 1 round; 1 item still open",
    );
    expect(label("paused", { open_items: 1 })).toBe("Paused: the agent stopped twice with 1 item open");
  });

  it("says how much is open when the review stops at its limit", () => {
    const label = (open: number) =>
      todoLabel(todoFromEvent(todo("review_limit", { round: 5, open_items: open }) as TodoLoop));
    expect(label(2)).toBe("Review stopped at the limit of 5 rounds; 2 items still open");
    expect(label(1)).toBe("Review stopped at the limit of 5 rounds; 1 item still open");
  });

  it("never calls a failed or missing check clean, and names what is blocked (TD-5520)", () => {
    const label = (kind: TodoLoop["kind"], extra: Partial<TodoLoop> = {}) =>
      todoLabel(todoFromEvent(todo(kind, { round: 1, ...extra }) as TodoLoop));
    expect(label("review_failed", { check: "pytest -q" })).toBe(
      "Review round 1 ended with a check that still fails: pytest -q",
    );
    expect(label("review_unchecked")).toBe(
      "Review round 1 not checked: no check gave a clear result",
    );
    expect(label("review_unchecked", { check: "pytest -q", blocked_items: ["Deploy"] })).toBe(
      "Review round 1 not checked: pytest -q has not passed; blocked: “Deploy”",
    );
    expect(label("review_clean", { blocked_items: ["Deploy", "Sign the build"] })).toBe(
      "Review round 1 found nothing to fix; blocked: “Deploy”, “Sign the build”",
    );
    for (const kind of ["review_failed", "review_unchecked"] as const) {
      expect(label(kind)).not.toContain("nothing to fix");
    }
  });

  it("names the stronger model the app asked for advice", () => {
    const label = (kind: TodoLoop["kind"], extra: Partial<TodoLoop> = {}) =>
      todoLabel(todoFromEvent(todo(kind, extra) as TodoLoop));
    expect(label("advice_asked", { model: "planner-large" })).toBe(
      "Still not right, so the app asked planner-large for advice",
    );
    expect(todoLabel(todoFromEvent(fixtures.todo_loop_advice as TodoLoop))).toBe(
      "Advice from planner-large: The parser reads the year twice. Drop the second read, then run the tests.",
    );
    expect(label("advice_failed", { model: "planner-large" })).toBe("No advice came from planner-large");
    expect(label("advice_failed")).toBe("No advice came from the stronger model");
  });

  it("keeps the ask on the reply and the answer behind the notes line", () => {
    const { state, apply } = bound();
    apply(
      delta("One test still fails."),
      todo("advice_asked", { round: 4, model: "planner-large" }),
      todo("advice_given", { round: 4, model: "planner-large", advice: "Read the year once.\nRun the tests." }),
      delta("Fixed."),
      todo("advice_failed", { round: 5, model: "planner-large" }),
    );
    const layout = replyRows(state.messages[1].parts ?? [], true);
    const shown = layout.rows.map((row) =>
      row.kind !== "part" ? row.name : row.part.kind === "todo" ? row.part.todo.kind : row.part.kind,
    );
    expect(shown).toEqual(["text", "advice_asked", "text", "advice_failed"]);
    expect(layout.notes.map((note) => note.kind === "todo" && note.todo.advice)).toEqual([
      "Read the year once.\nRun the tests.",
    ]);
  });

  it("renders as one line", () => {
    component = mount(TodoNoteRow, {
      target,
      props: { note: { kind: "review_clean", round: 1, openItems: 0, nextItem: null, goal: null } },
    });
    flushSync();
    const row = target.querySelector(".todo-note");
    expect(row?.textContent).toBe("Review round 1 found nothing to fix");
    expect(row?.getAttribute("role")).toBe("note");
  });
});

describe("checks, notes and blocked items", () => {
  const ITEMS: TaskListItem[] = [
    { content: "Header", status: "done", note: "Matches the mockup" },
    { content: "Footer", status: "in_progress", check: "screenshot at 375 and 1280" },
    { content: "Deploy", status: "blocked", note: "Needs the user's login" },
  ];

  it("count blocked items apart and keep the strip for open work only", () => {
    expect(statusLabel("blocked")).toBe("Blocked");
    expect(progressLabel(ITEMS)).toBe("1 of 3 done, 1 blocked");
    expect(showTaskStrip(ITEMS)).toBe(true);
    expect(showTaskStrip([ITEMS[0], ITEMS[2]])).toBe(false);
  });

  it("show each item's check and note under it", () => {
    component = mount(TaskListView, { target, props: { items: ITEMS } });
    flushSync();
    const rows = [...target.querySelectorAll("li.task")];
    expect(rows.map((r) => r.getAttribute("data-status"))).toEqual(["done", "in_progress", "blocked"]);
    expect(rows[0].querySelector(".note")?.textContent).toBe("Matches the mockup");
    expect(rows[1].querySelector(".check")?.textContent).toBe("Check: screenshot at 375 and 1280");
    expect(rows[2].querySelector(".note")?.textContent).toBe("Blocked: Needs the user's login");
    expect(rows[2].querySelector(".mark")?.textContent).toBe("⊘");
  });

  it("show an older daemon's item with neither", () => {
    component = mount(TaskListView, { target, props: { items: [{ content: "Run it", status: "pending" }] } });
    flushSync();
    expect(target.querySelector(".detail")).toBeNull();
  });
});

describe("the goal (TD-5466)", () => {
  function check(extra: Partial<GoalCheck>): GoalCheck {
    return {
      type: "goal_check",
      session_id: "s1",
      seq: ++seq,
      scope: "step",
      answer: "closer",
      reason: null,
      item: null,
      kept: false,
      undone: [],
      undo_note: null,
      ...extra,
    } as GoalCheck;
  }

  it("puts each answer on the reply", () => {
    const { state, apply } = bound();
    apply(
      delta("Wrote the parser."),
      check({ answer: "not_closer", reason: "it rejects valid dates", undone: ["src/dates.py"] }),
      delta("Closer: tests pass."),
      check({ answer: "closer", reason: "tests pass" }),
    );
    const parts = state.messages[1].parts ?? [];
    expect(parts.map((p) => p.kind)).toEqual(["text", "goal", "text", "goal"]);
  });

  it("words each answer", () => {
    const label = (extra: Partial<GoalCheck>) => goalLabel(goalFromEvent(check(extra)));
    expect(label({ reason: "tests pass" })).toBe("Step brought it closer to the goal: tests pass");
    expect(label({ answer: "not_closer", undone: ["a.py", "b.py"] })).toBe(
      "Step not closer, undone: a.py, b.py",
    );
    expect(label({ answer: "not_closer", kept: true, reason: "next step needs it" })).toBe(
      "Step not closer, kept: next step needs it",
    );
    expect(label({ answer: "not_closer", undo_note: "checkpoints are off here" })).toBe(
      "Step not closer; nothing undone (checkpoints are off here)",
    );
    expect(label({ answer: "not_sure" })).toBe("Step not checked yet; the check runs next");
    expect(label({ answer: "unanswered" })).toBe(
      "Step not compared with the goal: the agent did not answer",
    );
    expect(label({ scope: "item", item: "Footer", answer: "closer" })).toBe(
      "“Footer” does its part of the goal",
    );
    expect(label({ scope: "item", item: "Footer", answer: "not_closer", reason: "misaligned" })).toBe(
      "“Footer” falls short, reopened: misaligned",
    );
    expect(label({ scope: "item", item: "Footer", answer: "not_sure", reason: "only read" })).toBe(
      "“Footer” not sure, reopened to check: only read",
    );
  });

  it("tells a change that is left from one that waits for its check", () => {
    const label = (extra: Partial<GoalCheck>) =>
      goalLabel(goalFromEvent(check({ answer: "not_sure", reason: "only read", ...extra })));
    expect(label({})).toBe("Step not checked yet; the check runs next: only read");
    expect(label({ kept: true })).toBe("Step still not sure, left as it is (nothing changed since): only read");
  });

  it("tells an item that stayed done from one that was reopened", () => {
    const label = (extra: Partial<GoalCheck>) =>
      goalLabel(goalFromEvent(check({ scope: "item", item: "Footer", kept: true, ...extra })));
    expect(label({ answer: "not_closer", reason: "misaligned" })).toBe(
      "“Footer” falls short, left as done (no change seen since it was reopened): misaligned",
    );
    expect(label({ answer: "not_sure", reason: "only read" })).toBe(
      "“Footer” not sure, left as done (no change seen since it was reopened): only read",
    );
  });

  it("words the comparison of the work with the goal before the turn ends", () => {
    const label = (extra: Partial<GoalCheck>) => goalLabel(goalFromEvent(check({ scope: "goal", ...extra })));
    expect(label({ answer: "closer" })).toBe("Compared with the goal: met");
    expect(label({ answer: "not_closer", reason: "the footer" })).toBe(
      "Compared with the goal: not met, now on the list: the footer",
    );
    expect(label({ answer: "needs_user", reason: "the login for the server" })).toBe(
      "Compared with the goal: needs you: the login for the server",
    );
    expect(label({ answer: "unanswered" })).toBe("Not compared with the goal: the agent did not answer");
  });

  it("keeps what is missing on the reply, and the other answers behind the notes line", () => {
    const { state, apply } = bound();
    apply(
      delta("Not done: the footer\nGoal: not met, the footer"),
      check({ scope: "goal", answer: "not_closer", reason: "the footer" }),
      delta("The footer needs a login."),
      check({ scope: "goal", answer: "needs_user", reason: "the login" }),
      delta("All there."),
      check({ scope: "goal", answer: "closer" }),
    );
    const layout = replyRows(state.messages[1].parts ?? [], true);
    const shown = layout.rows.map((row) =>
      row.kind !== "part" ? row.name : row.part.kind === "goal" ? row.part.goal.answer : row.part.kind,
    );
    expect(shown).toEqual(["text", "not_closer", "text", "needs_user", "text"]);
    expect(layout.notes.map((note) => note.kind === "goal" && note.goal.answer)).toEqual(["closer"]);
    // The comparison is read off the reply itself: none of its words go.
    const first = layout.rows[0];
    expect(first.kind === "part" && first.part.kind === "text" && first.part.text).toContain("Not done: the footer");
  });

  it("does not call an item reopened that stays done", () => {
    const label = (extra: Partial<GoalCheck>) =>
      goalLabel(goalFromEvent(check({ scope: "item", item: "Footer", kept: true, ...extra })));
    expect(label({ answer: "not_closer", reason: "misaligned" })).toBe(
      "“Footer” falls short, left as done (no change seen since it was reopened): misaligned",
    );
    expect(label({ answer: "not_sure" })).toBe(
      "“Footer” not sure, left as done (no change seen since it was reopened)",
    );
  });

  it("says when the app wrote the goal, and from whose words (TD-5524)", () => {
    const note = todoFromEvent(fixtures.todo_loop_goal_by_app as TodoLoop);
    expect(note.byApp).toBe(true);
    expect(todoLabel(note)).toBe(
      "The agent wrote no goal, so the app wrote it from your message: Fix the dates before 1970",
    );
    // An older engine sends no such field: the goal is the agent's.
    const { by_app: _, ...older } = fixtures.todo_loop_goal_by_app as TodoLoop;
    expect(todoLabel(todoFromEvent(older as TodoLoop))).toBe("Goal set: Fix the dates before 1970");
  });

  it("shows a goal change, never silently", () => {
    const note = todoFromEvent(fixtures.todo_loop_goal_changed as TodoLoop);
    expect(todoLabel(note)).toBe("Goal changed: Dates before 1970 and after 2038 parse correctly");
    expect(goalLabel(goalFromEvent(fixtures.goal_check as GoalCheck))).toBe(
      "Step not closer, undone: src/dates.py: the new regex rejects valid dates",
    );
  });
});
