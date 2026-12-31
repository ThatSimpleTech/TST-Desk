// @vitest-environment jsdom
//
// TD-5529: a one-line fix left about seven of the loop's own notes in the
// answer. They stand behind one line under the reply now, the agent's bare
// answers go with the notes that repeat them, and what the person must know
// stays where it happened.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  sendToDaemon: () => true,
}));

import type { ChatMessage, ChatPart, GoalNote, TodoNote, ToolBlock } from "./chat-message";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import { replyRows } from "./reply-parts";
import { clearance } from "./toast-clearance";

let calls = 0;
const tool = (name: string): ChatPart => {
  calls += 1;
  const block: ToolBlock = { id: `c${calls}`, name, arguments: {}, status: "success", output: "" } as unknown as ToolBlock;
  return { kind: "tool", tool: block };
};
const text = (value: string): ChatPart => ({ kind: "text", text: value });
const todo = (kind: TodoNote["kind"], extra: Partial<TodoNote> = {}): ChatPart => ({
  kind: "todo",
  todo: { kind, round: 1, openItems: 0, nextItem: null, goal: null, ...extra },
});
const goal = (item: string, reason: string, extra: Partial<GoalNote> = {}): ChatPart => ({
  kind: "goal",
  goal: { scope: "item", answer: "closer", items: [item], reason, undone: [], ...extra } as GoalNote,
});

/** The audit's example, "Fix the dates from UK sellers. Prove it works.",
 *  part by part as the window received it. */
function oneLineFix(): ChatPart[] {
  return [
    tool("fs_grep"),
    tool("fs_read"),
    todo("list_asked"),
    tool("task_list"),
    todo("goal_set", { goal: { request: "Make UK dates read correctly", quality: "", check: "" } }),
    tool("shell"),
    text("Yes: I read the only function that parses dates."),
    goal("Find where invoice dates are read", "I read the only function that parses dates."),
    tool("fs_edit"),
    tool("shell"),
    text("Yes, all three tests passed after the edit.\n\nLast is a real US and UK date."),
    goal("Read the day first outside the US", "all three tests passed after the edit."),
    tool("shell"),
    text("**Yes** - both dates read as 28 March 2026."),
    goal("US dates still read as before", "both dates read as 28 March 2026."),
    todo("review_started"),
    tool("shell"),
    todo("review_clean"),
    text("UK invoices now read the day first. US dates read as before."),
  ];
}

const texts = (parts: ChatPart[]) =>
  replyRows(parts, true).rows.flatMap((row) =>
    row.kind === "part" && row.part.kind === "text" ? [row.part.text] : [],
  );

describe("the loop's notes on a reply", () => {
  it("leave only the agent's words in the one-line-fix example", () => {
    const { rows, notes } = replyRows(oneLineFix(), true);
    expect(rows.some((row) => row.kind === "part" && ["todo", "goal"].includes(row.part.kind))).toBe(false);
    // The list, the goal and the round: the three answers stand in no note (TD-5607).
    expect(notes.map((part) => part.kind === "todo" && part.todo.kind)).toEqual([
      ...["list_asked", "goal_set", "review_started", "review_clean"],
    ]);
    expect(texts(oneLineFix())).toEqual([
      "Last is a real US and UK date.",
      "UK invoices now read the day first. US dates read as before.",
    ]);
  });

  it("keep what the person must know where it happened", () => {
    const parts = [
      text("Working."),
      goal("", "the test broke", { scope: "step", answer: "not_closer", undone: ["menu.js"] }),
      todo("paused", { openItems: 1 }),
      text("Done."),
    ];
    const { rows, notes } = replyRows(parts, true);
    expect(notes).toHaveLength(0);
    expect(rows).toHaveLength(parts.length);
  });

  it("say nothing of the goal in the reply, also when it changed or the app wrote it", () => {
    const parts = [text("Working."), todo("goal_changed"), todo("goal_set", { byApp: true }), text("Done.")];
    const { rows, notes } = replyRows(parts, true);
    expect(notes).toEqual(parts.slice(1, 3));
    expect(rows.map((row) => row.kind === "part" && row.part.kind)).toEqual(["text", "text"]);
  });

  it("never take away the last thing a reply says, or words the note does not repeat", () => {
    const last = [text("Yes: the page loads."), goal("Page", "the page loads.")];
    expect(texts(last)).toEqual(["Yes: the page loads."]);
    const more = [
      text("The date parser was wrong in two places, and I fixed both. Yes, tests pass."),
      goal("Parser", "tests pass."),
      text("All done."),
    ];
    expect(texts(more)).toHaveLength(2);
    const other = [text("Yes: it works."), goal("Parser", "tests pass."), text("All done.")];
    expect(texts(other)).toHaveLength(2);
  });

  // The engine keeps 500 characters of a reason, so the line stood on in the reply.
  it("take a long answer off too, whose note was cut", () => {
    const reason = `all 41 tests passed ${"and the page of each order opens 🙂 ".repeat(20)}`;
    const note = [...reason].slice(0, 500).join("");
    const parts = [text(`Yes: ${reason}\n\nThe orders page loads.`), goal("Orders", note)];
    expect(texts(parts)).toEqual(["The orders page loads."]);
    // One a character shorter was not cut: the line says more than the note.
    const whole = [text(`Yes: ${reason}\n\nThe orders page loads.`), goal("Orders", [...note].slice(0, 499).join(""))];
    expect(texts(whole)[0]).toContain("all 41 tests passed");
  });

  it("put how the job ended last, under the notes", () => {
    const ending = { kind: "ending", ending: {} } as unknown as ChatPart;
    const { rows, closing } = replyRows([text("Done."), ending, { kind: "not_loaded", files: "AGENTS.md" }], true);
    expect(rows).toHaveLength(1);
    expect(closing.map((part) => part.kind)).toEqual(["ending", "not_loaded"]);
  });
});

describe("the reply on screen", () => {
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

  function show(parts: ChatPart[]): void {
    const message = { id: "m1", role: "assistant", text: "", complete: true, at: null, parts } as ChatMessage;
    component = mount(MessageBubble, { target, props: { message } as never });
    flushSync();
  }

  it("has the notes one click away", () => {
    show(oneLineFix());
    expect(target.textContent).not.toContain("Review round");
    const line = [...target.querySelectorAll("button")].find((b) => b.textContent?.includes("Notes on the work"));
    expect(line?.textContent).toContain("4");
    line?.click();
    flushSync();
    const notes = [...target.querySelectorAll('[role="note"]')].map((n) => n.textContent ?? "");
    expect(notes).toHaveLength(4);
    expect(notes[0]).toContain("Asked the agent to write its todo list");
    expect(notes[3]).toContain("found nothing to fix");
  });

  it("says when the turn ran without the project's own files", () => {
    show([text("Done."), { kind: "not_loaded", files: "AGENTS.md and 2 more" }]);
    expect(target.querySelector(".not-loaded")?.textContent).toBe("Ran without AGENTS.md and 2 more");
  });

  it("shows no notes line on a reply without notes", () => {
    show([text("Hello.")]);
    expect(target.textContent).not.toContain("Notes on the work");
  });
});

describe("notices", () => {
  it("start above the highest thing that waits for an answer", () => {
    expect(clearance(800, [])).toBe(0);
    expect(clearance(800, [690, 640])).toBe(160);
    expect(clearance(800, [900])).toBe(0);
  });
});
