// @vitest-environment jsdom
//
// TD-5607: the reply is the result. What the agent wrote for the app comes as
// thinking, a report that takes the place of the one above it says so, and once
// the job has ended all that came below its report folds into one row.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  sendToDaemon: () => true,
}));

import { applyHistory } from "./chat-history";
import { CORRECTED, standingText, type ChatMessage } from "./chat-message";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import TaskStrip from "./components/chat/TaskStrip.svelte";
import type { ConversationHistory, DaemonEventUnion } from "./protocol";
import { replyRows } from "./reply-parts";
import { deepText } from "./shadow-query.test-util";
import { showTaskStrip } from "./task-list";
import { jobEnded } from "./turn-ending";

let seq = 1;

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

const model = (id: string, extra: Record<string, unknown> = {}) =>
  ev({ type: "assistant_model", response_id: id, tier: "brain", model: "m", clean: true, ...extra });
const say = (id: string, delta: string) => ev({ type: "assistant_delta", response_id: id, delta });
const think = (id: string, delta: string) => ev({ type: "assistant_reasoning", response_id: id, delta });
const forApp = (id: string, delta: string) =>
  ev({ type: "assistant_reasoning", response_id: id, delta, for_app: true });
const retract = (id: string) => ev({ type: "assistant_retract", response_id: id, reason: "goal_met" });
const call = (id: string, name = "shell") =>
  ev({ type: "tool_call", tool_call_id: id, name, arguments: {}, decision_class: "A" });
const result = (id: string) => ev({ type: "tool_result", tool_call_id: id, status: "success", output: "ok" });
const loop = (kind: string, extra: Record<string, unknown> = {}) =>
  ev({ type: "todo_loop", kind, round: 1, round_limit: 5, open_items: 0, next_item: null, ...extra });
const goalCheck = (extra: Record<string, unknown>) =>
  ev({ type: "goal_check", scope: "goal", answer: "closer", reason: null, item: null, kept: false, undone: [], ...extra });
const ended = (outcome: string | null = "checked") =>
  ev({ type: "turn_complete", tokens: 1, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null, outcome, needs: [], before: [] });

function chat(...events: DaemonEventUnion[]) {
  const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
  const state = createChatState();
  const store = createChatStore(deps, state);
  const row = { state: "idle", created_at: "2026-12-29T10:00:00Z", updated_at: "2026-12-29T10:00:00Z" };
  const flags = { event_count: 0, archived: false, starred: false };
  store.applyEvent({
    type: "session_list",
    seq: 1,
    sessions: [{ session_id: "s1", workspace_path: "/w", ...row, ...flags }],
  } as unknown as DaemonEventUnion);
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "Make the menu page" }));
  events.forEach((e) => store.applyEvent(e));
  return { state, reply: () => state.messages[state.messages.length - 1] };
}

/** Each part of a reply as "kind: text", for a short comparison. */
const parts = (message: ChatMessage) =>
  (message.parts ?? []).map((part) => {
    if (part.kind === "text") return `text: ${part.text}`;
    if (part.kind === "reasoning") return `thought: ${part.thinking.text}`;
    if (part.kind === "moved") return `line: ${part.line}`;
    return part.kind;
  });

const REPORT = "The menu page is ready: menu.html";
const NEW = "The menu page is ready, but Monday's hours are missing.";

/** A job with its report, a last check that ran a command and looked, and its end. */
const JOB = () => [
  ...[model("r1"), call("c1"), result("c1"), model("r2"), say("r2", REPORT), loop("review_started")],
  ...[model("r3"), think("r3", "Look again."), call("c2"), result("c2")],
  ...[model("r4"), forApp("r4", "All of it is there.\n\nGoal: met"), goalCheck({}), loop("review_clean")],
];

describe("what the agent wrote for the app", () => {
  it("stands with the thinking of its response, before the text, in a paragraph of its own", () => {
    const { reply } = chat(model("r1"), think("r1", "Three pages."), say("r1", REPORT), forApp("r1", "Goal:"), forApp("r1", " met"));
    expect(parts(reply())).toEqual(["thought: Three pages.\n\nGoal: met", `text: ${REPORT}`]);
    expect(reply().text).toBe(REPORT);
    expect(reply().reasoning).toBe("Three pages.\n\nGoal: met");
  });

  it("gets a thinking part where the model has none, and says no time", () => {
    const { reply } = chat(model("r1"), forApp("r1", "Yes: the page loads.\n"), say("r1", REPORT));
    expect(parts(reply())).toEqual(["thought: Yes: the page loads.\n", `text: ${REPORT}`]);
    const first = reply().parts?.[0];
    expect(first?.kind === "reasoning" && first.thinking).toMatchObject({ forApp: true, ms: 0 });
  });

  it("never lands in an earlier response's words", () => {
    const { reply } = chat(model("r1"), say("r1", REPORT), loop("review_started"), model("r2"), forApp("r2", "Goal: met"));
    expect(parts(reply())).toEqual([`text: ${REPORT}`, "todo", "thought: Goal: met"]);
    const joined = chat(model("r1"), say("r1", "Half a"), model("r2", { continues: true }), say("r2", " page."), forApp("r2", "Goal: met"));
    expect(parts(joined.reply())).toEqual(["text: Half a page.", "thought: Goal: met"]);
  });

  it("goes with a response that is taken back", () => {
    const { reply } = chat(model("r1"), think("r1", "One."), say("r1", REPORT), model("r2"), forApp("r2", "Goal: met"), retract("r2"));
    expect(parts(reply())).toEqual(["thought: One.", `text: ${REPORT}`]);
    expect(reply().reasoning).toBe("One.");
  });

  it("lets later thinking begin apart from it", () => {
    const { reply } = chat(model("r1"), forApp("r1", "Yes."), think("r1", "Now the footer."), say("r1", "Done."));
    expect(reply().reasoning).toBe("Yes.\n\nNow the footer.");
    expect(reply().text).toBe("Done.");
  });
});

describe("a corrected report", () => {
  const corrected = () =>
    chat(...JOB().slice(0, 6), model("r3"), forApp("r3", "New reply:"), model("r3", { corrects: true }), say("r3", NEW), forApp("r3", "Goal: met"));

  it("stands below the wrong one, with a line that says so", () => {
    const { reply } = corrected();
    expect(parts(reply())).toEqual([
      "tool",
      `text: ${REPORT}`,
      "todo",
      "thought: New reply:\n\nGoal: met",
      `line: ${CORRECTED}`,
      `text: ${NEW}`,
    ]);
  });

  it("is all that copying and reading aloud take", () => {
    const { reply } = corrected();
    expect(reply().text).toContain(REPORT);
    expect(standingText(reply())).toBe(NEW);
    expect(standingText({ text: REPORT })).toBe(REPORT);
  });

  it("taken back, leaves the report as it stood", () => {
    const { state, reply } = corrected();
    const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
    createChatStore(deps, state).applyEvent(retract("r3"));
    expect(parts(reply())).toEqual(["tool", `text: ${REPORT}`, "todo"]);
    expect(standingText(reply())).toBe(REPORT);
  });

  it("says so in a chat's older messages too", () => {
    const state = createChatState();
    let n = 0;
    const message = { role: "assistant", tools: [], user_index: null, folded_turns: 0 };
    applyHistory(
      state,
      {
        type: "conversation_history",
        session_id: "s1",
        seq: 1,
        truncated: false,
        user_turns: 1,
        messages: [
          { ...message, text: REPORT },
          { ...message, text: NEW, corrects: true },
        ],
      } as unknown as ConversationHistory,
      () => `h${(n += 1)}`,
    );
    expect(state.messages.map(parts)).toEqual([[`text: ${REPORT}`], [`line: ${CORRECTED}`, `text: ${NEW}`]]);
  });
});

describe("once the job has ended", () => {
  const kinds = (message: ChatMessage) => {
    const { rows, after, notes, closing } = replyRows(message.parts ?? [], message.complete);
    const name = (row: (typeof rows)[number]) => (row.kind === "run" ? row.name : row.part.kind);
    return { rows: rows.map(name), after: after.map(name), notes: notes.length, closing: closing.map((p) => p.kind) };
  };

  it("what the last check did stands in one row, and no answer about the goal in any", () => {
    const { state, reply } = chat(...JOB());
    expect(kinds(reply()).after).toEqual([]);
    expect(kinds(reply()).rows).toEqual(["tool", "text", "reasoning", "tool", "reasoning"]);
    createChatStore({ send: () => true, attach: () => {}, detach: () => {} }, state).applyEvent(ended());
    expect(kinds(reply())).toEqual({
      rows: ["tool", "text"],
      after: ["reasoning", "tool", "reasoning"],
      notes: 2,
      closing: ["ending"],
    });
  });

  it("what it did between a wrong report and the new one folds as well", () => {
    const { reply } = chat(...JOB().slice(0, 10), model("r4"), model("r4", { corrects: true }), say("r4", NEW), ended());
    expect(kinds(reply())).toEqual({
      rows: ["tool", "text", "moved", "text"],
      after: ["reasoning", "tool"],
      notes: 1,
      closing: ["ending"],
    });
  });

  it("a file it sent and a question it asked stay where they are", () => {
    const sent = [call("c3", "send_file"), result("c3"), call("c4", "ask_user"), result("c4")];
    const { reply } = chat(...JOB(), model("r5"), ...sent, ended());
    expect(kinds(reply()).rows).toEqual(["tool", "text", "tool", "tool"]);
  });

  it("work without a word below it stays: there is no report to fold it under", () => {
    const { reply } = chat(model("r1"), think("r1", "Look."), call("c1"), result("c1"), ended("unchecked"));
    expect(kinds(reply())).toMatchObject({ rows: ["reasoning", "tool"], after: [] });
  });

  it("a plain answer folds nothing", () => {
    const { reply } = chat(model("r1"), say("r1", "It is Tuesday."), model("r2"), call("c1"), result("c1"), ended(null));
    expect(kinds(reply())).toMatchObject({ rows: ["text", "tool"], after: [], closing: [] });
  });
});

describe("on the screen", () => {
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
    vi.unstubAllGlobals();
  });

  function show(message: ChatMessage): void {
    component = mount(MessageBubble, { target, props: { message } as never });
    flushSync();
  }

  it("nothing about the goal stands in the reply, closed or open", () => {
    const { reply } = chat(...JOB(), goalCheck({ scope: "item", answer: "not_closer", item: "Hours", reason: "none" }), ended());
    show(reply());
    expect(deepText(target)).toContain(REPORT);
    expect(deepText(target)).not.toMatch(/goal|falls short|Hours/i);
    const fold = [...target.querySelectorAll("button")].find((b) => b.textContent?.includes("From the last check"));
    expect(target.textContent).not.toContain("Notes on the work");
    fold?.click();
    flushSync();
    expect(deepText(target)).toContain("Review round 1");
    expect(deepText(target)).not.toMatch(/Compared with|falls short/i);
  });

  it("the copy button takes the new report only", async () => {
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    const { reply } = chat(...JOB().slice(0, 6), model("r3"), model("r3", { corrects: true }), say("r3", NEW), ended());
    show(reply());
    expect(target.textContent).toContain(CORRECTED);
    target.querySelector<HTMLButtonElement>('button[aria-label^="Copy"]')?.click();
    expect(writeText).toHaveBeenCalledWith(NEW);
  });

  it("the strip above the message box goes with the job, whatever is left on the list", () => {
    const items = [
      { content: "Hours", status: "in_progress" as const },
      { content: "Menu", status: "done" as const },
    ];
    const over = chat(...JOB(), ended("needs_you"));
    expect(jobEnded(over.state.messages)).toBe(true);
    expect(jobEnded(chat(...JOB()).state.messages)).toBe(false);
    expect(jobEnded(chat(say("r1", "Tuesday."), ended(null)).state.messages)).toBe(false);
    expect(jobEnded([])).toBe(false);
    expect([showTaskStrip(items), showTaskStrip(items, false, true), showTaskStrip(items, true, true)]).toEqual([true, false, true]);
    component = mount(TaskStrip, { target, props: { items, ended: true } });
    flushSync();
    expect(target.textContent?.trim()).toBe("");
  });
});
