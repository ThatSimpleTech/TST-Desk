// @vitest-environment jsdom
//
// How a job ended, in the chat (TD-5521, TD-5607). The engine makes the card,
// a title and at most one plain sentence; the window shows it and never works
// it out itself. What the card leaves out stands on the Plan pane.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const wire = vi.hoisted(() => ({ sent: [] as { type: string; content?: string }[] }));

vi.mock("./connection-status.svelte.js", async (real) => {
  const before = await real<typeof import("./connection-status.svelte.js")>();
  return { ...before, sendToDaemon: (msg: { type: string }) => wire.sent.push(msg) > 0 };
});

import type { CardState, DaemonEventUnion, TaskListItem, TurnCard, TurnComplete, TurnNeed } from "./protocol";
import fixtures from "./protocol-fixtures.json";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import PlanPane from "./components/PlanPane.svelte";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { chat as shown } from "./chat-store.svelte.js";
import { ws } from "./connection-status.svelte.js";
import { createAnnouncer, endedLine } from "./reply-announce";
import { resetRightPane, rightPane } from "./right-pane.svelte.js";
import { session } from "./session-status.svelte.js";
import { resetShellJobs, shellJobs } from "./shell-jobs-store.svelte.js";
import { resetTaskLists, taskLists, workGoals } from "./task-list-store.svelte.js";
import { jobEnded, leftGroups } from "./turn-ending";

const DAY = "Which day is the open day?";
const NEEDS: TurnNeed[] = [
  { kind: "blocked", text: "Deploy the page", reason: "No login for the host" },
  { kind: "open", text: "Write the footer", reason: null },
  { kind: "check", text: "npm test", reason: "exited with code 1" },
  { kind: "goal", text: "The agent never wrote its goal", reason: "4 changes were sent back" },
];

let seq = 1;
let mounted: ReturnType<typeof mount>[] = [];
let target: HTMLElement;

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

function card(state: CardState, line: string | null = null, more = 0): TurnCard {
  return { state, line, more };
}

function ended(how: Partial<TurnComplete> = {}): DaemonEventUnion {
  const turn = { tokens: 1, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null };
  return ev({ type: "turn_complete", ...turn, ...how });
}

function chat() {
  const deps: ChatDeps = { send: () => true, attach: () => {}, detach: () => {} };
  const state = createChatState();
  const store = createChatStore(deps, state);
  const row = { state: "idle", created_at: "2026-12-24T10:00:00Z", updated_at: "2026-12-24T10:00:00Z" };
  const flags = { event_count: 0, archived: false, starred: false };
  const sessions = [{ session_id: "s1", workspace_path: "/w", ...row, ...flags }];
  store.applyEvent({ type: "session_list", seq: 1, sessions } as unknown as DaemonEventUnion);
  store.applyEvent(ev({ type: "user_turn", turn_id: "t1", content: "build the page" }));
  store.applyEvent(ev({ type: "assistant_delta", delta: "All done." }));
  return { state, apply: (e: DaemonEventUnion) => store.applyEvent(e) };
}

function show(...events: DaemonEventUnion[]): HTMLElement | null {
  const { state, apply } = chat();
  events.forEach(apply);
  shown.messages = state.messages;
  const message = state.messages[state.messages.length - 1];
  mounted.push(mount(MessageBubble, { target, props: { message } }));
  flushSync();
  return target.querySelector<HTMLElement>(".ending");
}

function words(element: Element | null | undefined): string {
  return (element?.textContent ?? "").replace(/\s+/g, " ").trim();
}

function button(name: string): HTMLButtonElement | undefined {
  return [...target.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? words(b)) === name);
}

beforeEach(() => {
  target = document.createElement("div");
  document.body.appendChild(target);
  resetRightPane();
  wire.sent.length = 0;
  ws.state = "connected";
  shown.sessionId = session.sessionId = "s1";
});

afterEach(() => {
  for (const one of mounted) void unmount(one);
  mounted = [];
  target.remove();
  shown.messages = [];
  shown.sessionId = session.sessionId = null;
  resetTaskLists();
  resetShellJobs();
});

describe("the card at the end of a chat", () => {
  it.each([
    ["needs_you", "Needs you", DAY],
    ["not_finished", "Not finished", "A test still fails, so it may not work."],
    ["waiting", "Waiting", "The third measurement ends at about 3 AM."],
    ["unchecked", "Done, not checked", "rents.xlsx was changed after the last test."],
    ["done", "Done", "One part was left out."],
  ] as const)("%s is a title and one sentence, and names no step", (state, title, line) => {
    const row = show(ended({ outcome: "needs_you", needs: NEEDS, card: card(state, line) }));
    expect(row?.dataset.state).toBe(state);
    expect(words(row?.querySelector(".title"))).toBe(title);
    expect(words(row?.querySelector(".line"))).toBe(line);
    expect(words(row)).toBe(state === "waiting" ? `${title} ${line} It's finished, go on` : `${title} ${line}`);
    expect(row?.getAttribute("aria-label")).toBe("How the job ended");
  });

  it("is the title alone when that says it all, with nothing to open", () => {
    const row = show(ended({ outcome: "checked", needs: [], card: card("done") }));
    expect(words(row)).toBe("Done");
    expect(row?.querySelector("button, .arrow")).toBeNull();
  });

  it.each([
    [1, "1 more thing"],
    [2, "2 more things"],
  ])("counts %i more, and that opens the Plan pane", (more, line) => {
    show(ended({ outcome: "needs_you", needs: NEEDS, card: card("needs_you", DAY, more) }));
    button(line)!.click();
    expect([rightPane.open, rightPane.tab]).toEqual([true, "plan"]);
  });

  it("opens the Plan pane from its whole title row", () => {
    const row = show(ended({ outcome: "needs_you", needs: NEEDS, card: card("needs_you", DAY) }));
    const open = button("Needs you. Open the tasks")!;
    expect(open.querySelector(".arrow svg")).not.toBeNull();
    expect(row?.contains(open)).toBe(true);
    open.click();
    expect([rightPane.open, rightPane.tab]).toEqual([true, "plan"]);
  });

  it("goes on when the person says so, and only the newest card offers it", () => {
    const waits = ended({ outcome: "needs_you", card: card("waiting", "The bank's list comes on Friday.") });
    show(waits);
    button("It's finished, go on")!.click();
    expect(wire.sent).toEqual([expect.objectContaining({ type: "user_message", content: "It's finished. Continue." })]);
    shown.messages = [...shown.messages, { ...shown.messages[0], id: "later" }];
    flushSync();
    expect(button("It's finished, go on")).toBeUndefined();
  });

  it("offers nothing where a command wakes the agent, until that was stopped (TD-5602)", () => {
    const wakes = { ...card("waiting", "The build is running."), wakes: true };
    const job = { job_id: "job-1", command: "make", exit_code: null, started_at: 1, ended_at: null };
    shellJobs.bySession["s1"] = [{ ...job, status: "running", awaited: true }];
    const row = show(ended({ outcome: "needs_you", needs: NEEDS, card: wakes }));
    expect(words(row)).toBe("Waiting The build is running.");
    shellJobs.bySession["s1"] = [{ ...job, status: "stopped", awaited: true }];
    flushSync();
    expect(button("It's finished, go on")).toBeDefined();
  });

  it("waits with the button while the engine cannot be reached", () => {
    show(ended({ outcome: "needs_you", card: card("waiting", "It comes on Friday.") }));
    ws.state = "disconnected";
    flushSync();
    expect(button("It's finished, go on")?.disabled).toBe(true);
  });

  it("is absent from a plain answer, also when a step from before is open", () => {
    const before = [{ kind: "open", text: "Write the footer", reason: null }] satisfies TurnNeed[];
    expect(show(ended({ outcome: null, needs: [], card: null }))).toBeNull();
    expect(show(ended({ outcome: null, needs: [], before, card: null }))).toBeNull();
  });

  it("has nothing below it: what never ran is on the Plan pane", () => {
    const not_run = "Not run: npm run deploy";
    expect(show(ended({ outcome: null, needs: [], card: null, not_run }))).toBeNull();
    expect(target.textContent).not.toContain(not_run);
    const row = show(ended({ outcome: "checked", needs: [], card: card("done"), not_run }));
    expect(words(row)).toBe("Done");
    expect(row?.querySelector(".open"), "the way to the pane").not.toBeNull();
    expect(target.textContent).not.toContain(not_run);
  });

  it("is the reply's last part, and the next message takes it off the status line", () => {
    const { state, apply } = chat();
    apply(ended({ outcome: "checked", card: card("done") }));
    const message = state.messages[state.messages.length - 1];
    expect(message).toMatchObject({ text: "All done.", complete: true });
    expect(message.parts?.map((part) => part.kind)).toEqual(["text", "ending"]);
    expect(state.lastTurnCard).toEqual(card("done"));
    expect(jobEnded(state.messages)).toBe(true);
    apply(ev({ type: "user_turn", turn_id: "t2", content: "and now?" }));
    expect(state.lastTurnCard).toBeNull();
  });
});

describe("an engine from before the card", () => {
  it.each([
    ["checked", "Done"],
    ["unchecked", "Done, not checked"],
    ["needs_you", "Needs you"],
  ] as const)("%s is the title, and the rest is on the Plan pane", (outcome, title) => {
    const row = show(ended({ outcome, needs: NEEDS }));
    expect(words(row)).toBe(title);
    expect(row?.querySelector(".open")).not.toBeNull();
  });

  it.each([null, undefined])("a turn that was no job (%s) has none", (outcome) => {
    expect(show(ended(outcome === undefined ? {} : { outcome, needs: NEEDS.slice(1, 2) }))).toBeNull();
  });

  it("a state this window does not know reads as its own name", () => {
    expect(words(show(ended({ card: card("resting" as CardState, "It sleeps.") })))).toBe("resting It sleeps.");
  });
});

describe("what is behind the card, on the Plan pane", () => {
  const item = (content: string, more: Partial<TaskListItem> = {}): TaskListItem => ({ content, status: "done", ...more });
  const STEPS = [
    item("Build the page"),
    item("Set the date", { status: "blocked", note: "It is not in the notes", ask: DAY }),
    item("Compare all three", { status: "blocked", note: "The run is not over", waits_for: "The third one is measured." }),
    item("Write the footer", { status: "in_progress" }),
  ];

  function pane(...events: DaemonEventUnion[]): string[] {
    taskLists.bySession = { s1: STEPS };
    workGoals.bySession = { s1: { request: "A page", quality: "Good", check: "Look" } };
    show(...events);
    target.replaceChildren();
    mounted.push(mount(PlanPane, { target }));
    flushSync();
    return [...target.querySelectorAll(".task, .rest li, .progress, dd")].map(words);
  }

  it("has each question above its step, the checks, and what an earlier job left", () => {
    const compared = ev({ type: "goal_check", scope: "goal", answer: "needs_user", reason: "the date", item: null, kept: false, undone: [] });
    const needs: TurnNeed[] = [
      { kind: "blocked", text: "Set the date", reason: DAY },
      { kind: "check", text: "npm test", reason: "exited with code 1" },
      { kind: "unsettled", text: "npm run lint; true", reason: "its exit code was hidden" },
      { kind: "changed", text: "CHANGELOG.md", reason: null },
      { kind: "left", text: "notes.md", reason: "It has two versions" },
    ];
    const before: TurnNeed[] = [{ kind: "unsettled", text: "make old", reason: "exited with code 2" }];
    expect(pane(compared, ended({ outcome: "needs_you", needs, before, card: card("needs_you", DAY, 1) }))).toEqual([
      "A page",
      "Good",
      "Look",
      "Needs you: the date",
      "Tasks · 1 of 4 done, 1 needs you, 1 waiting",
      "✓ Build the page Done",
      `⊘ ${DAY} Set the date It is not in the notes Needs you`,
      "⊘ The third one is measured. Compare all three The run is not over Waiting",
      "○ Write the footer Not done",
      "Checks",
      "Failed: npm test exited with code 1",
      "No result: npm run lint; true its exit code was hidden",
      "Changed after the last test: CHANGELOG.md",
      "Also left",
      "Not finished: notes.md It has two versions",
      "From an earlier job",
      "Failed: make old exited with code 2",
    ]);
  });

  it.each([
    ["with its card", card("done")],
    ["of a turn that was no job", null],
  ])("has what never ran, %s", (_, of) => {
    const not_run = "Not run: npm run deploy";
    expect(pane(ended({ outcome: null, needs: [], card: of, not_run })).slice(-2)).toEqual(["Also left", not_run]);
  });

  it("says while the job runs what it works on", () => {
    expect(pane().slice(-1)).toEqual(["▸ Write the footer In progress"]);
  });

  it("loses nothing that has no step on the list", () => {
    const rows = leftGroups({ card: null, needs: NEEDS, before: [], notRun: null }, []).flatMap((group) => group.rows);
    expect(rows.map((row) => row.text).sort()).toEqual(NEEDS.map((need) => need.text).sort());
    const listed = leftGroups({ card: null, needs: NEEDS, before: [], notRun: null }, [item("Deploy the page"), item("Write the footer")]);
    expect(listed.map((group) => [group.title, group.rows.length])).toEqual([["Checks", 1], ["Also left", 1]]);
  });

  it("has the engine's own example of an earlier job", () => {
    const from = fixtures.turn_complete_from_before as TurnComplete;
    const groups = leftGroups({ card: from.card ?? null, needs: [], before: from.before ?? [], notRun: null }, []);
    expect(groups.map((group) => group.title)).toEqual(["From an earlier job"]);
    expect(groups[0].rows).toHaveLength(from.before!.length);
  });
});

describe("what a screen reader is told", () => {
  it("adds the card to the reply line, once", () => {
    expect(endedLine(null)).toBe("Reply ready");
    expect(endedLine(null, card("done"))).toBe("Reply ready. Done");
    expect(endedLine(null, card("needs_you", DAY, 2))).toBe(`Reply ready. Needs you: ${DAY} 2 more things.`);
    // The person took the first version as it is (TD-5601).
    expect(endedLine("stopped", card("unchecked"))).toBe("Done, not checked");
    const say = createAnnouncer();
    const now = { sessionId: "s1", live: true, stalled: false, error: null, caughtUp: true };
    say(now);
    const over = { ...now, live: false, card: card("unchecked", "No test shows yet that it is right.") };
    expect(say(over)).toBe("Reply ready. Done, not checked: No test shows yet that it is right.");
  });
});
