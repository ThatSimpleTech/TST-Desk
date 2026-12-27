// @vitest-environment jsdom
//
// TD-5521: how a job ended, in the chat. The daemon sends the outcome on
// `turn_complete`; the window words it and never works it out itself.

import { afterEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion, TurnNeed, TurnOutcome } from "./protocol";
import fixtures from "./protocol-fixtures.json";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { createAnnouncer, endedLine } from "./reply-announce";

const NEEDS: TurnNeed[] = [
  { kind: "blocked", text: "Deploy the page", reason: "No login for the host" },
  { kind: "open", text: "Write the footer", reason: null },
  { kind: "check", text: "npm test", reason: "exited with code 1" },
  { kind: "goal", text: "The agent never wrote its goal", reason: "4 changes were sent back" },
];

let seq = 1;
let component: ReturnType<typeof mount> | null = null;
const target = document.createElement("div");

function ev(event: Record<string, unknown>): DaemonEventUnion {
  seq += 1;
  return { session_id: "s1", seq, ...event } as DaemonEventUnion;
}

function ended(
  outcome: TurnOutcome | null | undefined,
  needs: TurnNeed[] = [],
  more: { before?: TurnNeed[]; not_run?: string } = {},
): DaemonEventUnion {
  const turn = { tokens: 1, cost: 0, tier: "brain", duration: 1, failed: false, error_code: null };
  return ev({ type: "turn_complete", ...turn, ...(outcome === undefined ? {} : { outcome, needs }), ...more });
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

const OLDER: TurnNeed[] = [
  { kind: "open", text: "Write the footer", reason: null },
  { kind: "blocked", text: "Deploy the page", reason: "No login for the host" },
];

function show(event: DaemonEventUnion): HTMLElement | null {
  const { state, apply } = chat();
  apply(event);
  const message = state.messages[state.messages.length - 1];
  component = mount(MessageBubble, { target, props: { message } });
  flushSync();
  return target.querySelector<HTMLElement>(".ending");
}

afterEach(() => {
  if (component !== null) void unmount(component);
  component = null;
  target.replaceChildren();
});

describe("a job's ending in the chat", () => {
  it.each([
    ["checked", "Done and checked"],
    ["unchecked", "Done, not checked"],
  ] as const)("%s is one line on the reply", (outcome, line) => {
    expect(show(ended(outcome))?.textContent?.trim()).toBe(line);
  });

  it.each([
    ["npm test", "exited with code 1"],
    ["npm test | tail -3", "gave no result: its exit code was hidden"],
  ])("not checked: names %s, which has not passed, and says why", (text, reason) => {
    const row = show(ended("unchecked", [{ kind: "unsettled", text, reason }]));
    expect(row?.querySelector(".title")?.textContent).toBe("Done, not checked");
    expect(row?.querySelector("li code")?.textContent).toBe(text);
    expect(row?.querySelector("li")?.textContent?.replace(/\s+/g, " ").trim()).toBe(
      `Has not passed: ${text} ${reason}`,
    );
  });

  it("not checked: names the files that changed after the last pass", () => {
    const row = show(ended("unchecked", [{ kind: "changed", text: "CHANGELOG.md" }]));
    expect(row?.querySelector(".title")?.textContent).toBe("Done, not checked");
    expect(row?.querySelector("li")?.textContent?.replace(/\s+/g, " ").trim()).toBe(
      "Files changed after the last check passed: CHANGELOG.md",
    );
  });

  it("needs you: every item left is listed with its reason", () => {
    const row = show(ended("needs_you", NEEDS));
    expect(row?.querySelector(".title")?.textContent).toBe("Needs you");
    const items = [...(row?.querySelectorAll("li") ?? [])].map((li) =>
      li.textContent?.replace(/\s+/g, " ").trim(),
    );
    expect(items).toEqual([
      "Blocked: Deploy the page No login for the host",
      "Not done: Write the footer",
      "Check still fails: npm test exited with code 1",
      "No goal: The agent never wrote its goal 4 changes were sent back",
    ]);
  });

  it("names what an earlier job left, apart from its own ending", () => {
    const before = fixtures.turn_complete_from_before.before as TurnNeed[];
    const row = show(ended("checked", [], { before }));
    expect(row?.querySelector(".title")?.textContent).toBe("Done and checked");
    const items = [...(row?.querySelectorAll("li") ?? [])].map((li) => li.textContent?.replace(/\s+/g, " ").trim());
    expect(items).toEqual([
      "From before, has not passed: npm test exited with code 1",
      "Still open from before: Deploy the page (No login for the host)",
    ]);
  });

  it("says what never ran, with no outcome of its own", () => {
    const line = "Nothing was changed: 1 change was sent back because no goal was written";
    expect(show(ended(null, [], { not_run: line }))).toBeNull();
    expect(target.querySelector(".not-run")?.textContent).toBe(line);
  });

  it("says it below the outcome of a turn that has one", () => {
    const { state, apply } = chat();
    apply(ended("unchecked", [], { not_run: "Not run: npm run deploy" }));
    const parts = state.messages[state.messages.length - 1].parts;
    expect(parts?.map((part) => part.kind)).toEqual(["text", "ending", "not_run"]);
  });

  it.each([
    ["under a job that is done", "checked", "Done and checked"],
    ["under a turn that was no job", null, undefined],
  ] as const)("a dropped step is named %s", (_name, outcome, title) => {
    const row = show(ended(outcome, [{ kind: "dropped", text: "Rename it", reason: "Nothing uses it" }]));
    expect(row?.querySelector(".title")?.textContent).toBe(title);
    expect(row?.querySelector("li")?.textContent?.replace(/\s+/g, " ").trim()).toBe(
      "Dropped: Rename it Nothing uses it",
    );
    expect(row?.getAttribute("aria-label")).toBe(title === undefined ? "Steps on the list" : "How the job ended");
  });

  it("names what stays open and what the last reply left unclear, each in its own words", () => {
    const row = show(ended("unchecked", fixtures.turn_complete_left_open.needs as TurnNeed[]));
    expect(row?.querySelector(".title")?.textContent).toBe("Done, not checked");
    const lines = [...(row?.querySelectorAll("li") ?? [])].map((li) => li.textContent?.replace(/\s+/g, " ").trim());
    expect(lines).toEqual([
      "Not clear: The agent did not say whether the goal is met",
      "Left open: The approved plan 1. Write page.html.",
    ]);
  });

  it("names a step that stayed done though it fell short, with its reason", () => {
    const short: TurnNeed = { kind: "short", text: "Write the footer", reason: "Fell short: no phone number" };
    const row = show(ended("unchecked", [short]));
    expect(row?.querySelector(".title")?.textContent).toBe("Done, not checked");
    expect(row?.querySelector("li")?.textContent?.replace(/\s+/g, " ").trim()).toBe(
      "Left as done: Write the footer Fell short: no phone number",
    );
  });

  it.each([
    ["checked", "Done and checked"],
    ["needs_you", "Needs you"],
    [null, undefined],
  ] as const)("names the steps from before on one line, last, under %s", (outcome, title) => {
    const dropped: TurnNeed = { kind: "dropped", text: "Rename it", reason: "Nothing uses it" };
    const row = show(ended(outcome, [dropped], { before: OLDER }));
    expect(row?.querySelector(".title")?.textContent).toBe(title);
    const lines = [...(row?.querySelectorAll("li") ?? [])].map((li) => li.textContent?.replace(/\s+/g, " ").trim());
    expect(lines).toEqual([
      "Dropped: Rename it Nothing uses it",
      "Still open from before: Write the footer; Deploy the page (No login for the host)",
    ]);
  });

  it("names them alone under a turn that was no job", () => {
    const row = show(ended(null, [], { before: OLDER.slice(0, 1) }));
    expect(row?.textContent?.replace(/\s+/g, " ").trim()).toBe("Still open from before: Write the footer");
  });

  it.each([
    ["was no job", null],
    ["came from an older daemon", undefined],
  ])("a turn that %s ends as it did before", (_name, outcome) => {
    expect(show(ended(outcome))).toBeNull();
  });

  it("is the reply's last part, and the reply is sealed", () => {
    const { state, apply } = chat();
    apply(ended("checked"));
    const message = state.messages[state.messages.length - 1];
    expect(message).toMatchObject({ text: "All done.", complete: true });
    expect(message.parts?.map((part) => part.kind)).toEqual(["text", "ending"]);
    expect(state.lastTurnOutcome).toBe("checked");
    apply(ev({ type: "user_turn", turn_id: "t2", content: "and now?" }));
    expect(state.lastTurnOutcome).toBeNull();
  });
});

describe("what a screen reader is told", () => {
  it("adds how the job ended to the reply line", () => {
    expect(endedLine(null)).toBe("Reply ready");
    expect(endedLine(null, "needs_you")).toBe("Reply ready. Needs you");
    const say = createAnnouncer();
    const now = { sessionId: "s1", live: true, stalled: false, error: null, caughtUp: true };
    say(now);
    expect(say({ ...now, live: false, outcome: "unchecked" })).toBe("Reply ready. Done, not checked");
  });
});
