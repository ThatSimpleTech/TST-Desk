// @vitest-environment jsdom
//
// Several cards at once (TD-5567). In Modern and Retro no answer is in view
// without what it answers: one kind of card is open, a request for a yes before
// a question before a plan before a proposal, and the others are a line each, a
// button and no answers; a request for a yes says which one it is, and names its
// keys only where they work. Classic shows every card whole, as before there
// were looks.

import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";

const connection = vi.hoisted(() => {
  const handlers = new Set<(event: unknown) => void>();
  return { handlers, sent: [] as unknown[] };
});

vi.mock("./connection-status.svelte.js", async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  onDaemonEvent: (handler: (event: unknown) => void) => {
    connection.handlers.add(handler);
    return () => connection.handlers.delete(handler);
  },
  sendToDaemon: (msg: unknown) => (connection.sent.push(msg), true),
}));

import ApprovalBar from "./components/ApprovalBar.svelte";
import MemoryProposalBar from "./components/MemoryProposalBar.svelte";
import PlanReviewBar from "./components/PlanReviewBar.svelte";
import QuestionBar from "./components/QuestionBar.svelte";
import ScheduleProposalBar from "./components/ScheduleProposalBar.svelte";
import SteeringProposalBar from "./components/SteeringProposalBar.svelte";
import { bindApprovals, pending as approvals } from "./approval-store.svelte.js";
import type { LookId } from "./looks/looks";
import { setLook } from "./looks/store.svelte.js";
import { bindMemoryProposal } from "./memory-proposal-store.svelte.js";
import { bindPlanReviews } from "./plan-review-store.svelte.js";
import { forgetChatAnswers } from "./card-answers";
import fixtures from "./protocol-fixtures.json";
import { projects } from "./projects.svelte.js";
import { bindQuestions } from "./question-store.svelte.js";
import { bindScheduleProposal } from "./schedule-proposal-store.svelte.js";
import { bindSteeringProposal } from "./steering-proposal-store.svelte.js";

const S = { session_id: "s1" };
const steering = (id: string, more = {}) => ({ ...fixtures.steering_proposal, ...S, proposal_id: id, ...more });
const schedule = { ...fixtures.schedule_proposal, ...S, proposal_id: "job-1" };
const memory = { ...fixtures.memory_proposal, ...S, proposal_id: "mem-1" };
const question = (id: string) => ({ ...fixtures.question_request, ...S, tool_call_id: id });
const questionDone = (id: string) => ({ ...fixtures.question_answered, ...S, tool_call_id: id });
const plan = { ...fixtures.plan_review, ...S, tool_call_id: "p1" };
const planDone = { ...fixtures.plan_reviewed, ...S, tool_call_id: "p1" };
const approval = (id: string) => ({ ...fixtures.approval_request, ...S, tool_call_id: id, summary: `Run ${id}` });

let page: HTMLElement;
let apps: ReturnType<typeof mount>[] = [];

/** The bars that hold cards, in the order of the shell. */
function open(look: LookId): void {
  setLook(look);
  apps = [ApprovalBar, QuestionBar, PlanReviewBar, SteeringProposalBar, ScheduleProposalBar, MemoryProposalBar].map((bar) => mount(bar, { target: page }));
  flushSync();
}

function come(...events: unknown[]): void {
  for (const event of events) {
    for (const handler of connection.handlers) handler(event);
    flushSync();
  }
}

const part = (name: string, root: ParentNode = page): HTMLElement[] => [...root.querySelectorAll<HTMLElement>(`[data-part~="${name}"]`)];
const lines = (): string[] => part("proposal-line").map((line) => line.textContent?.replace(/\s+/g, " ").trim() ?? "");
const answers = (): string[] => part("card-actions").flatMap((row) => part("button", row).map((b) => b.textContent?.trim() ?? ""));
const line = (words: string): HTMLElement => part("proposal-line").find((l) => l.textContent?.includes(words))!;

async function press(target: HTMLElement): Promise<void> {
  target.focus();
  target.click();
  await tick();
  flushSync();
}

beforeEach(() => {
  // What the last test typed on a card with the same id (TD-5611).
  forgetChatAnswers("s1");
  for (const bind of [bindApprovals, bindQuestions, bindPlanReviews, bindSteeringProposal, bindScheduleProposal, bindMemoryProposal]) {
    bind(null);
    bind("s1");
  }
  approvals.splice(0, approvals.length);
  connection.sent.length = 0;
  projects.surface = "home";
  page = document.createElement("main");
  document.body.appendChild(page);
});

afterEach(() => {
  for (const app of apps) unmount(app);
  apps = [];
  page.remove();
  setLook("classic");
});

describe("Classic", () => {
  it("shows every proposal whole, and no line in place of one", () => {
    open("classic");
    come(steering("sp-1"), schedule, memory);
    expect(lines()).toEqual([]);
    expect(answers()).toEqual(["Accept", "Edit", "Reject", "Save", "Edit", "Dismiss", "Accept", "Reject"]);
    expect(part("bar-folded")).toEqual([]);
  });

  it("shows a request, a question and a plan whole beside them, and names the key of Skip at all times", () => {
    open("classic");
    come(approval("a"), question("q1"), plan, memory);
    expect(lines()).toEqual([]);
    expect(part("bar-folded")).toEqual([]);
    for (const name of ["approval-approve", "question-send", "plan-review-go", "memory-card-accept"]) expect(part(name), name).toHaveLength(1);
    expect(part("kbd", part("question-card")[0]).map((key) => key.textContent)).toEqual(["Esc"]);
  });

  it("says neither how many requests wait nor anything else new on them", () => {
    open("classic");
    come(approval("a"), approval("b"));
    expect(page.textContent).not.toContain("of 2");
    expect(part("kbd")).toHaveLength(4);
  });
});

describe.each<LookId>(["modern", "retro"])("several proposals in %s", (look) => {
  it("one alone is whole", () => {
    open(look);
    come(schedule);
    expect(lines()).toEqual([]);
    expect(answers()).toEqual(["Save", "Edit", "Dismiss"]);
  });

  it("keeps the one that waits longest open; the others are a name and what it is about", () => {
    open(look);
    come(schedule, memory, steering("sp-1"));
    expect(answers()).toEqual(["Save", "Edit", "Dismiss"]);
    expect(lines()).toEqual(["The agent proposes a steering edit Change AGENTS.md", "Remember this? .tst/memory/MEMORY.md"]);
  });

  it("a line is a button that says it opens something, and a bar of lines alone is no share of the window", () => {
    open(look);
    come(schedule, memory);
    const folded = line("Remember this?");
    expect(folded.tagName).toBe("BUTTON");
    expect(folded.getAttribute("aria-expanded")).toBe("false");
    expect(part("memory-card-bar")[0].dataset.part).toBe("memory-card-bar bar-folded");
    expect(part("schedule-card-bar")[0].dataset.part).toBe("schedule-card-bar bar");
  });

  it("a press opens it, folds the other, and takes the focus to the open card", async () => {
    open(look);
    come(steering("sp-1"), schedule);
    await press(line("The agent proposes a scheduled job"));
    expect(answers()).toEqual(["Save", "Edit", "Dismiss"]);
    expect(lines()).toEqual(["The agent proposes a steering edit Change AGENTS.md"]);
    expect(document.activeElement).toBe(part("schedule-card")[0]);
  });

  it("two of one kind fold like two of different kinds", async () => {
    open(look);
    come(steering("sp-1"), steering("sp-2"));
    expect(lines()).toHaveLength(1);
    const [first, second] = part("steering-card");
    expect([first.dataset.state, second.dataset.state]).toEqual([undefined, "folded"]);
    await press(part("proposal-line")[0]);
    expect([first.dataset.state, second.dataset.state]).toEqual(["folded", undefined]);
  });

  it("a new one never folds the one that is open, and an answer opens the next", () => {
    open(look);
    come(schedule, steering("sp-1"));
    expect(answers()).toEqual(["Save", "Edit", "Dismiss"]);
    come(steering("sp-2"));
    expect(answers()).toEqual(["Save", "Edit", "Dismiss"]);
    bindScheduleProposal(null);
    flushSync();
    expect(answers()).toEqual(["Accept", "Edit", "Reject"]);
    expect(part("steering-card").map((card) => card.dataset.state)).toEqual([undefined, "folded"]);
    come({ ...fixtures.steering_decision, ...S, proposal_id: "sp-1" });
    expect(lines()).toEqual([]);
    expect(answers()).toEqual(["Accept", "Edit", "Reject"]);
  });

  it("a fresh diff opens where the stale one stood open", () => {
    open(look);
    come(steering("sp-1"), schedule);
    come(steering("sp-2", { replaces: "sp-1" }));
    expect(answers()).toEqual(["Accept", "Edit", "Reject"]);
    expect(page.textContent).toContain("This is a fresh diff");
    expect(lines()).toHaveLength(1);
  });

  it("keeps what was typed while the card is a line", async () => {
    open(look);
    come(steering("sp-1"), schedule);
    part("steering-button")[0].click();
    flushSync();
    const editor = part("steering-editor")[0] as HTMLTextAreaElement;
    editor.value = "my own words";
    editor.dispatchEvent(new Event("input", { bubbles: true }));
    await press(line("scheduled job"));
    expect(part("steering-editor")).toEqual([]);
    await press(line("steering edit"));
    expect((part("steering-editor")[0] as HTMLTextAreaElement).value).toBe("my own words");
  });

  it("a request for a yes goes first: the proposals wait as lines, and stand open again after it", () => {
    open(look);
    come(steering("sp-1"), approval("a"));
    expect(lines()).toEqual(["The agent proposes a steering edit Change AGENTS.md"]);
    approvals.splice(0, approvals.length);
    flushSync();
    expect(answers()).toEqual(["Accept", "Edit", "Reject"]);
  });

  it("a proposal the person went into, or opened, stays open beside it", async () => {
    open(look);
    come(steering("sp-1"));
    part("steering-button")[0].focus();
    come(approval("a"), schedule);
    expect(part("steering-accept")).toHaveLength(1);
    await press(line("scheduled job"));
    expect(part("schedule-card-accept")).toHaveLength(1);
    expect(part("steering-accept")).toHaveLength(0);
  });
});

describe.each<LookId>(["modern", "retro"])("several requests for a yes in %s", (look) => {
  const heads = (): string[] => part("approval-chat").map((el) => el.textContent ?? "");
  const hints = (): number[] => part("approval-card").map((card) => part("kbd", card).length);

  it("each says which one it is, and one alone does not", () => {
    open(look);
    come(approval("a"));
    expect(heads().join()).not.toContain("1 of 1");
    come(approval("b"), approval("c"));
    expect(heads().map((words) => words.split(" · ")[0])).toEqual(["1 of 3", "2 of 3", "3 of 3"]);
    approvals.splice(0, 1);
    flushSync();
    expect(heads().map((words) => words.split(" · ")[0])).toEqual(["1 of 2", "2 of 2"]);
  });

  it("names the keys only on the card they work on", () => {
    open(look);
    come(approval("a"), approval("b"));
    expect(hints()).toEqual([0, 0]);
    part("approval-card")[1].focus();
    flushSync();
    expect(hints()).toEqual([0, 2]);
    (page.ownerDocument.activeElement as HTMLElement).dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    flushSync();
    expect(connection.sent).toMatchObject([{ type: "deny", tool_call_id: "b" }]);
  });

  it("keeps them while the focus moves inside the card, and drops them when it leaves", () => {
    open(look);
    come(approval("a"), approval("b"));
    part("approval-card")[0].focus();
    part("approval-deny")[0].focus();
    flushSync();
    expect(hints()).toEqual([2, 0]);
    part("approval-card")[1].focus();
    flushSync();
    expect(hints()).toEqual([0, 2]);
  });
});

describe.each<LookId>(["modern", "retro"])("one kind of card open at a time in %s", (look) => {
  const REQUEST = "Approval needed · dangerous Run a";
  const QUESTION = "The agent has 2 questions Which database? Which features first?";
  const PLAN = "The agent's plan Add greet() to src/app.py.";
  const MEMORY = "Remember this? .tst/memory/MEMORY.md";
  const own = (): HTMLInputElement => part("question-own")[0] as HTMLInputElement;
  /** The cards that show their answers. */
  const whole = (): string[] =>
    ["approval-card", "question-card", "plan-review-card", "steering-card", "schedule-card", "memory-card"].filter((name) =>
      part(name).some((card) => card.dataset.state?.includes("folded") !== true),
    );
  const type = (field: HTMLElement, words: string): void => {
    (field as HTMLInputElement).value = words;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    flushSync();
  };
  const key = (target: Element, name: string, more = {}): void => {
    target.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true, ...more }));
    flushSync();
  };

  it("a request goes first, then a question, then a plan, then a proposal, whatever came first", () => {
    open(look);
    come(memory, plan, question("q1"), approval("a"));
    expect(whole()).toEqual(["approval-card"]);
    expect(lines()).toEqual([QUESTION, PLAN, MEMORY]);
    approvals.splice(0, approvals.length);
    flushSync();
    expect(whole()).toEqual(["question-card"]);
    expect(lines()).toEqual([PLAN, MEMORY]);
    come(questionDone("q1"));
    expect(whole()).toEqual(["plan-review-card"]);
    expect(lines()).toEqual([MEMORY]);
    come(planDone);
    expect(whole()).toEqual(["memory-card"]);
    expect(lines()).toEqual([]);
    expect(connection.sent).toEqual([]);
  });

  it("a bar of lines alone is no share of the window, for a request, a question and a plan too", async () => {
    open(look);
    come(approval("a"), question("q1"), plan);
    const bars = (): (string | undefined)[] => ["approval-bar", "question-bar", "plan-review-bar"].map((name) => part(name)[0].dataset.part);
    expect(bars()).toEqual(["approval-bar bar", "question-bar bar-folded", "plan-review-bar bar-folded"]);
    await press(line("The agent has 2 questions"));
    expect(bars()).toEqual(["approval-bar bar-folded", "question-bar bar", "plan-review-bar bar-folded"]);
  });

  it("a press on a line opens that card and folds the open one; a folded request keeps its mark and its title, and has no answers", async () => {
    open(look);
    come(approval("a"), question("q1"), plan);
    await press(line("The agent has 2 questions"));
    expect(whole()).toEqual(["question-card"]);
    expect(document.activeElement).toBe(part("question-card")[0]);
    expect(lines()).toEqual([REQUEST, PLAN]);
    const request = part("approval-card")[0];
    expect(part("button", request).filter((button) => !button.matches("[aria-expanded]"))).toEqual([]);
    expect(part(look === "retro" ? "proposal-line-sign" : "card-sign", request)).toHaveLength(1);
    await press(line("Approval needed"));
    expect(whole()).toEqual(["approval-card"]);
    expect(lines()).toEqual([QUESTION, PLAN]);
    expect(connection.sent).toEqual([]);
  });

  it("several requests open and fold together, and each line says which one it is", async () => {
    open(look);
    come(approval("a"), approval("b"), plan);
    expect(part("approval-approve")).toHaveLength(2);
    await press(line("The agent's plan"));
    expect(lines()).toEqual(["Approval needed · 1 of 2 · dangerous Run a", "Approval needed · 2 of 2 · dangerous Run b"]);
    await press(line("2 of 2"));
    expect(part("approval-approve")).toHaveLength(2);
    expect(document.activeElement).toBe(part("approval-card")[1]);
    expect(lines()).toEqual([PLAN]);
  });

  it("of two questions the one that waits longer is open, and the next opens when it is through", () => {
    open(look);
    come(question("q1"), question("q2"));
    expect(part("question-card").map((card) => card.dataset.state)).toEqual([undefined, "folded"]);
    come(questionDone("q1"));
    expect(part("question-card").map((card) => card.dataset.state)).toEqual([undefined]);
    expect(lines()).toEqual([]);
  });

  it("a request takes the place of a card nobody is in", () => {
    open(look);
    come(question("q1"));
    come(approval("a"));
    expect(whole()).toEqual(["approval-card"]);
    expect(lines()).toEqual([QUESTION]);
  });

  it.each<[string, () => void]>([
    ["with the keyboard in it", () => part("question-option")[1].focus()],
    ["with something typed in it", () => type(own(), "my own words")],
    ["with something picked in it", () => (part("question-option")[1].click(), flushSync())],
  ])("a card %s stays open, and a request that comes is a line", (_how, act) => {
    open(look);
    come(question("q1"));
    act();
    come(approval("a"));
    expect(whole()).toEqual(["question-card"]);
    expect(lines()).toEqual([REQUEST]);
  });

  it("a card that a press opened stays open when another comes, also when the focus has left it", async () => {
    open(look);
    come(question("q1"), plan);
    await press(line("The agent's plan"));
    (document.activeElement as HTMLElement).blur();
    come(approval("a"));
    expect(whole()).toEqual(["plan-review-card"]);
    expect(lines()).toEqual([REQUEST, QUESTION]);
  });

  it("keeps what was typed and picked in a request, a question and a plan while they are lines", async () => {
    open(look);
    come(approval("a"), question("q1"), plan);
    type(part("approval-note")[0], "not on a Friday");
    await press(line("The agent has 2 questions"));
    part("question-option")[0].click();
    type(own(), "and an index");
    await press(line("The agent's plan"));
    type(part("plan-review-note")[0], "keep it small");
    await press(line("Approval needed"));
    expect((part("approval-note")[0] as HTMLInputElement).value).toBe("not on a Friday");
    await press(line("The agent has 2 questions"));
    expect(part("question-option")[0].getAttribute("aria-pressed")).toBe("true");
    expect(own().value).toBe("and an index");
    await press(line("The agent's plan"));
    expect((part("plan-review-note")[0] as HTMLInputElement).value).toBe("keep it small");
    expect(connection.sent).toEqual([]);
  });

  it("an answer goes out once, with what was typed before the card was folded", async () => {
    open(look);
    come(approval("a"), plan);
    type(part("approval-note")[0], "not on a Friday");
    await press(line("The agent's plan"));
    await press(line("Approval needed"));
    part("approval-deny")[0].click();
    part("approval-deny")[0]?.click();
    flushSync();
    expect(connection.sent).toMatchObject([{ type: "deny", tool_call_id: "a", reason: "not on a Friday" }]);
    expect(whole()).toEqual(["plan-review-card"]);
    part("plan-review-go")[0].click();
    part("plan-review-go")[0].click();
    flushSync();
    expect(connection.sent.slice(1)).toMatchObject([{ type: "review_plan", tool_call_id: "p1", decision: "approve" }]);
  });

  it("no key decides anything on a line", async () => {
    open(look);
    come(approval("a"), question("q1"), plan);
    for (const words of ["The agent has 2 questions", "The agent's plan"]) {
      const folded = line(words);
      folded.focus();
      key(folded, "Escape");
      key(folded, "Enter", { ctrlKey: true });
    }
    await press(line("The agent's plan"));
    const folded = line("Approval needed");
    folded.focus();
    key(folded, "Escape");
    key(folded, "Enter", { ctrlKey: true });
    expect(connection.sent).toEqual([]);
  });

  it("names Esc at Skip only while the keyboard is in the question, and there it skips", () => {
    open(look);
    come(question("q1"));
    const card = part("question-card")[0];
    expect(part("kbd", card)).toEqual([]);
    card.focus();
    flushSync();
    expect(part("kbd", card).map((hint) => hint.textContent)).toEqual(["Esc"]);
    card.blur();
    flushSync();
    expect(part("kbd", card)).toEqual([]);
    key(document.body, "Escape");
    expect(connection.sent).toEqual([]);
    card.focus();
    key(card, "Escape");
    expect(connection.sent).toMatchObject([{ type: "answer_question", tool_call_id: "q1", declined: true }]);
    // It is sent: the key does nothing more, so it is no longer named.
    expect(part("kbd", card)).toEqual([]);
    key(card, "Escape");
    expect(connection.sent).toHaveLength(1);
  });

  it("is one line while the list of chats lies over the window, and Review puts that away (TD-5611)", async () => {
    open("classic");
    come(approval("a"));
    projects.listOut = true;
    flushSync();
    expect(part("approval-approve")).toHaveLength(0);
    part("approval-strip-review")[0].click();
    flushSync();
    await tick();
    expect(projects.listOut).toBe(false);
    expect(part("approval-approve")).toHaveLength(1);
    // The other cards go with the chat that they belong to.
    const shell = readFileSync("src/lib/components/AppShell.svelte", "utf8");
    expect(shell).toMatch(/shell-show-rail ~ :global\(:is\(\[data-part~='bar'\], \[data-part~='bar-folded'\]\):not\(\[data-part~='approval-strip'\]\)\) \{\s*display: none/);
  });

  it("Review on another page brings the requests, whichever card was open", async () => {
    open(look);
    come(approval("a"), plan);
    await press(line("The agent's plan"));
    projects.surface = "projects";
    flushSync();
    expect(part("approval-card")).toEqual([]);
    part("approval-strip-review")[0].click();
    await tick();
    await tick();
    flushSync();
    expect(whole()).toEqual(["approval-card"]);
    expect(lines()).toEqual([PLAN]);
  });
});

/** A press of the pointer on whatever lies at that place; the page has no layout here. */
function tap(target: Element, more: MouseEventInit = {}, by = "touch"): void {
  const event = new MouseEvent("click", { bubbles: true, cancelable: true, detail: 1, clientX: 300, clientY: 560, ...more });
  Object.defineProperty(event, "timeStamp", { value: now });
  Object.defineProperty(event, "pointerType", { value: by });
  target.dispatchEvent(event);
  flushSync();
}

/** One clock for both looks: it never goes back. */
let now = 10_000;

const decided = (): unknown[] => connection.sent.map((msg) => (msg as { type: string }).type);

describe.each<LookId>(["modern", "retro"])("a double press in %s", (look) => {
  beforeEach(() => void (now += 60_000));

  it("on a request answers the request, not the plan that opens in its place", () => {
    open(look);
    come(approval("a"), plan);
    tap(part("approval-approve")[0]);
    expect(part("plan-review-go")).toHaveLength(1);
    now += 130;
    tap(part("plan-review-go")[0], { clientX: 306, clientY: 552 });
    now += 130;
    tap(part("plan-review-go")[0]);
    // Whoever goes on tapping has not read it either.
    now += 300;
    tap(part("plan-review-go")[0]);
    expect(decided()).toEqual(["approve"]);
    now += 510;
    tap(part("plan-review-go")[0]);
    expect(decided()).toEqual(["approve", "review_plan"]);
  });

  it("on a line opens the card and gives no answer in it", () => {
    open(look);
    come(approval("a"), plan);
    tap(line("The agent's plan"));
    now += 200;
    tap(part("plan-review-go")[0], { detail: 2 });
    expect(decided()).toEqual([]);
  });

  it("on the last card does not press what lies under it, such as Stop", () => {
    open(look);
    come(approval("a"));
    const stop = document.createElement("button");
    const stopped = vi.fn();
    stop.addEventListener("click", stopped);
    page.append(stop);
    tap(part("approval-approve")[0]);
    now += 200;
    tap(stop);
    expect(stopped).not.toHaveBeenCalled();
    now += 510;
    tap(stop);
    expect(stopped).toHaveBeenCalledOnce();
  });

  it("holds back no press on another spot, and none by key", () => {
    open(look);
    come(approval("a"), question("q1"), plan);
    tap(part("approval-approve")[0]);
    now += 100;
    tap(part("question-skip")[0], { clientX: 90 });
    come(questionDone("q1"));
    now += 100;
    part("plan-review-go")[0].click();
    expect(decided()).toEqual(["approve", "answer_question", "review_plan"]);
  });

  it("holds back no press after one that was not on a card: two chats or pages, one after the other", () => {
    open(look);
    come(memory);
    const [first, second] = [0, 1].map(() => page.appendChild(document.createElement("button")));
    const went = vi.fn();
    // The first page has no place for the card, so it goes.
    first.addEventListener("click", () => (bindMemoryProposal(null), flushSync()));
    second.addEventListener("click", went);
    tap(first);
    expect(part("memory-card")).toEqual([]);
    now += 200;
    tap(second, { clientY: 578 });
    expect(went).toHaveBeenCalledOnce();
  });

  it("holds a mouse to the spot: the next line down is another one", () => {
    open(look);
    come(question("q1"), plan, steering("sp-1"));
    tap(line("The agent's plan"), {}, "mouse");
    now += 300;
    tap(line("steering edit"), { clientY: 594 }, "mouse");
    expect(part("steering-accept")).toHaveLength(1);
    now += 300;
    tap(part("steering-accept")[0], { clientY: 596 }, "mouse");
    expect(decided()).toEqual([]);
  });
});

/** One card stands where the last one stood, or all are whole (Classic): what
 *  comes up under the finger was not read (W-DBL). */
describe.each<LookId>(["classic", "modern", "retro"])("a double press on a request in %s", (look) => {
  beforeEach(() => void (now += 60_000));

  it("answers nothing on a card that came up under it: the first press was for Send, or for a chat (TD-5611)", () => {
    open(look);
    const send = page.appendChild(document.createElement("button"));
    tap(send);
    come(approval("a"));
    now += 180;
    tap(part("approval-approve")[0], { clientX: 304 });
    expect(connection.sent).toEqual([]);
    now += 510;
    tap(part("approval-approve")[0]);
    expect(connection.sent).toHaveLength(1);
  });

  it("a press on another spot right after Send still answers", () => {
    open(look);
    const send = page.appendChild(document.createElement("button"));
    tap(send);
    come(approval("a"));
    now += 180;
    tap(part("approval-approve")[0], { clientX: 120 });
    expect(connection.sent).toHaveLength(1);
  });

  const approved = (): unknown[] => connection.sent.map((msg) => (msg as { tool_call_id: string }).tool_call_id);

  it("answers that one, and not the next request that came up under it", () => {
    open(look);
    come(approval("a"), approval("b"), approval("c"));
    tap(part("approval-approve")[0]);
    now += 150;
    tap(part("approval-approve")[0], { clientX: 304, clientY: 566, detail: 2 });
    expect(approved()).toEqual(["a"]);
    // The next one may come only when the first is through.
    now += 100;
    tap(part("approval-approve")[0]);
    expect(approved()).toEqual(["a"]);
  });

  it("answers no second one when the hand slips 20 px with the mouse (TD-5605)", () => {
    open(look);
    come(approval("a"), approval("b"));
    tap(part("approval-approve")[0], {}, "mouse");
    now += 160;
    tap(part("approval-approve")[0], { clientX: 320, detail: 2 }, "mouse");
    expect(approved()).toEqual(["a"]);
  });

  it("loses no press of who answers many: half a second apart, on another spot, or by key", () => {
    open(look);
    come(...["a", "b", "c", "d", "e", "f"].map(approval));
    for (let i = 0; i < 3; i++) {
      tap(part("approval-approve")[0]);
      now += 500;
    }
    expect(approved()).toEqual(["a", "b", "c"]);
    now += 60_000;
    tap(part("approval-deny")[0], { clientX: 120 });
    now += 80;
    tap(part("approval-approve")[0]);
    part("approval-approve")[0].click();
    expect(approved()).toEqual(["a", "b", "c", "d", "e", "f"]);
  });

  it("counts again half a second after the answer, however often it was pressed meanwhile", () => {
    open(look);
    come(approval("a"), approval("b"));
    for (const wait of [100, 100, 100, 100, 100]) {
      tap(part("approval-approve")[0]);
      now += wait;
    }
    expect(approved()).toEqual(["a"]);
    tap(part("approval-approve")[0]);
    expect(approved()).toEqual(["a", "b"]);
  });

  it("a press beside the answers does not hold back the answer after it", () => {
    open(look);
    come(approval("a"), approval("b"));
    tap(part("approval-note")[0]);
    now += 60;
    tap(part("approval-approve")[0]);
    expect(approved()).toEqual(["a"]);
  });
});

it("Classic: the second press does not answer a plan that came up under a request", () => {
  open("classic");
  come(approval("a"), plan);
  now += 60_000;
  tap(part("approval-approve")[0]);
  now += 120;
  tap(part("plan-review-go")[0]);
  expect(decided()).toEqual(["approve"]);
  now += 510;
  tap(part("plan-review-go")[0]);
  expect(decided()).toEqual(["approve", "review_plan"]);
});

it("brings the field one types in into view when the keyboard has taken its place (W-JO1)", () => {
  open("modern");
  come(approval("a"));
  const seen = vi.fn();
  Element.prototype.scrollIntoView = seen;
  window.dispatchEvent(new Event("resize"));
  part("approval-approve")[0].focus();
  window.dispatchEvent(new Event("resize"));
  expect(seen).not.toHaveBeenCalled();
  part("approval-note")[0].focus();
  window.dispatchEvent(new Event("resize"));
  expect(seen.mock.contexts).toEqual([part("approval-note")[0]]);
  expect(seen).toHaveBeenCalledWith({ block: "nearest" });
});

/** W-FO2: the card that had the focus is gone with the answer. */
describe.each<LookId>(["classic", "modern", "retro"])("the focus after an answer in %s", (look) => {
  let box: HTMLTextAreaElement;

  beforeEach(() => {
    now += 60_000;
    const composer = document.createElement("div");
    composer.className = "composer";
    box = composer.appendChild(document.createElement("textarea"));
    document.body.appendChild(composer);
  });

  afterEach(() => box.parentElement?.remove());

  /** Enter on a button: the browser makes a click of it, with no pointer behind it. */
  async function byKey(button: HTMLElement): Promise<void> {
    button.focus();
    button.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    button.click();
    flushSync();
    await tick();
    await tick();
  }

  it("goes to the next card, and to the message box when a key answered the last one", async () => {
    open(look);
    come(approval("a"), approval("b"));
    await byKey(part("approval-deny")[0]);
    // A screen reader says which one it is (TD-5605); it was left on the page itself.
    expect(document.activeElement).toBe(part("approval-card")[0]);
    await byKey(part("approval-deny")[0]);
    expect(decided()).toEqual(["deny", "deny"]);
    expect(document.activeElement).toBe(box);
  });

  /** A key where the focus is, *after* ms from now. True when the window took it. */
  function key(name: string, after: number, more: KeyboardEventInit = {}): boolean {
    const event = new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true, ...more });
    Object.defineProperty(event, "timeStamp", { value: performance.now() + after });
    let came = false;
    const hear = (): void => void (came = true);
    window.addEventListener("keydown", hear);
    document.activeElement!.dispatchEvent(event);
    window.removeEventListener("keydown", hear);
    flushSync();
    return came;
  }

  it("the second press of that key, or the key held down, answers no other card and reaches no message box", async () => {
    open(look);
    come(approval("a"), approval("b"));
    await byKey(part("approval-approve")[0]);
    key("Control", 100, { ctrlKey: true });
    expect(key("Enter", 180, { ctrlKey: true })).toBe(false);
    expect(key("Escape", 300)).toBe(false);
    // Held for as long as it likes.
    for (const at of [700, 1900]) expect(key("Enter", at, { ctrlKey: true, repeat: true })).toBe(false);
    expect(decided()).toEqual(["approve"]);
    // Half a second after the last one it is a press for this card.
    key("Enter", 2500, { ctrlKey: true });
    expect(decided()).toEqual(["approve", "approve"]);
    await tick();
    await tick();
    expect(document.activeElement).toBe(box);
    expect(key("Escape", 180)).toBe(false);
    // Any other key says that the person is there.
    expect(key("a", 200)).toBe(true);
    expect(key("Enter", 220)).toBe(true);
  });

  it("stays where a pointer left it, and leaves who types elsewhere alone", async () => {
    open(look);
    come(approval("a"));
    part("approval-approve")[0].focus();
    tap(part("approval-approve")[0], {}, "mouse");
    await tick();
    expect(document.activeElement).not.toBe(box);
    come(approval("b"));
    const field = page.appendChild(document.createElement("input"));
    part("approval-approve")[0].focus();
    field.focus();
    field.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    come({ type: "tool_result", ...S, tool_call_id: "b" });
    await tick();
    expect(part("approval-card")).toEqual([]);
    expect(document.activeElement).toBe(field);
  });
});

it.each<LookId>(["modern", "retro"])("a dangerous request says so on its line in %s, for the ear too", async (look) => {
  open(look);
  come({ ...approval("a"), decision_class: "C" }, { ...approval("b"), decision_class: "B" }, plan);
  await press(line("The agent's plan"));
  expect(lines()).toEqual(["Approval needed · 1 of 2 · dangerous Run a", "Approval needed · 2 of 2 Run b"]);
});
