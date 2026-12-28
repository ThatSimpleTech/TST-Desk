// @vitest-environment jsdom
//
// Several cards at once (TD-5567). In Modern and Retro no answer is in view
// without what it answers: of several proposals one is open and the others are
// a line each, a button and no answers; a request for a yes says which one it
// is, and names its keys only where they work. Classic shows every card whole,
// as before there were looks.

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
import ScheduleProposalBar from "./components/ScheduleProposalBar.svelte";
import SteeringProposalBar from "./components/SteeringProposalBar.svelte";
import { bindApprovals, pending as approvals } from "./approval-store.svelte.js";
import type { LookId } from "./looks/looks";
import { setLook } from "./looks/store.svelte.js";
import { bindMemoryProposal } from "./memory-proposal-store.svelte.js";
import fixtures from "./protocol-fixtures.json";
import { projects } from "./projects.svelte.js";
import { bindScheduleProposal } from "./schedule-proposal-store.svelte.js";
import { bindSteeringProposal } from "./steering-proposal-store.svelte.js";

const S = { session_id: "s1" };
const steering = (id: string, more = {}) => ({ ...fixtures.steering_proposal, ...S, proposal_id: id, ...more });
const schedule = { ...fixtures.schedule_proposal, ...S, proposal_id: "job-1" };
const memory = { ...fixtures.memory_proposal, ...S, proposal_id: "mem-1" };
const approval = (id: string) => ({ ...fixtures.approval_request, ...S, tool_call_id: id, summary: `Run ${id}` });

let page: HTMLElement;
let apps: ReturnType<typeof mount>[] = [];

/** The bars that hold cards, in the order of the shell. */
function open(look: LookId): void {
  setLook(look);
  apps = [ApprovalBar, SteeringProposalBar, ScheduleProposalBar, MemoryProposalBar].map((bar) => mount(bar, { target: page }));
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
  for (const bind of [bindApprovals, bindSteeringProposal, bindScheduleProposal, bindMemoryProposal]) {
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
