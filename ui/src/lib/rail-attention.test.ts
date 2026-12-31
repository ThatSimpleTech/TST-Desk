// @vitest-environment jsdom
//
// Chats that wait for the person, failed or were cut off stay on top of the
// list with a mark, and the "1 waiting" count opens the first one (TD-5523).

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import SessionRail from "./components/SessionRail.svelte";
import { chat } from "./chat-store.svelte.js";
import { connectRemote, disconnect } from "./connection-status.svelte.js";
import { machines } from "./machines.svelte.js";
import { sessionOrderAcross, stripRows } from "./machines";
import { projects, showScheduled } from "./projects.svelte.js";
import type { SessionAttention, SessionSummary } from "./protocol";
import { firstWaitingId, groupRowsForRail, rowAttention } from "./rail";
import { rowActivity } from "./rail-activity";
import { resetSessions, sessions, setFilter } from "./sessions.svelte.js";

class FakeSocket {
  static last: FakeSocket;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readyState = 1;
  sent: { type: string; session_id?: string }[] = [];
  constructor() {
    FakeSocket.last = this;
  }
  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }
  close(): void {
    this.onclose?.();
  }
}

function summary(id: string, minute: number, over: Partial<SessionSummary> = {}): SessionSummary {
  return {
    session_id: id,
    workspace_path: "/work/app",
    state: "running",
    created_at: "2026-12-01T00:00:00Z",
    updated_at: new Date(Date.UTC(2026, 11, 1, 0, minute)).toISOString(),
    event_count: 3,
    archived: false,
    starred: false,
    title: id,
    ...over,
  };
}

// The three oldest chats, then 30 newer ones.
const CROWD: SessionSummary[] = [
  summary("cut", 0, { attention: "cut_off" }),
  summary("failed", 1, { attention: "failed" }),
  summary("asks", 2, { state: "awaiting_approval", attention: "waiting" }),
  ...Array.from({ length: 30 }, (_, i) => summary(`new-${i}`, 10 + i)),
];

const frame = (rows: SessionSummary[]) => ({ type: "session_list", seq: 1, sessions: rows });
const TOP = '[aria-label="Needs attention"]';
const titles = (root: ParentNode | null) =>
  [...(root?.querySelectorAll(".row-title") ?? [])].map((el) => el.textContent);
const words = () => [...document.querySelectorAll(`${TOP} .row-state`)].map((el) => el.textContent);
const attached = () => FakeSocket.last.sent.filter((m) => m.type === "attach").map((m) => m.session_id);

let app: ReturnType<typeof mount> | null = null;

function serve(message: unknown): void {
  FakeSocket.last.onmessage?.({ data: JSON.stringify(message) });
  flushSync();
}

async function show(rows: SessionSummary[]): Promise<void> {
  vi.stubGlobal("WebSocket", FakeSocket);
  app = mount(SessionRail, { target: document.body });
  flushSync();
  expect(connectRemote("ws://127.0.0.1:4567", "token")).toBe(true);
  await vi.waitFor(() => expect(FakeSocket.last?.onopen).toBeTruthy());
  FakeSocket.last.onopen?.();
  serve({ type: "hello_ack", version: 1, message_ids: true });
  serve(frame(rows));
}

afterEach(() => {
  if (app !== null) unmount(app);
  app = null;
  disconnect();
  chat.sessionId = null;
  resetSessions();
  projects.surface = "home";
  localStorage.clear();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("the list", () => {
  it("keeps one of each on top with its mark, over 30 newer chats", async () => {
    await show(CROWD);
    const groups = [...document.querySelectorAll(".list .group")].map((g) => g.getAttribute("aria-label"));
    expect(groups).toEqual(["Needs attention", "Recent"]);
    expect(titles(document.querySelector(TOP))).toEqual(["asks", "failed", "cut"]);
    expect(words()).toEqual(["Waiting for you", "Failed", "Cut off"]);
    expect(document.querySelector(".show-all")?.textContent).toContain("25 more");
  });

  it("takes a chat down once the engine says it was opened", async () => {
    await show(CROWD);
    serve(frame(CROWD.map((row) => ({ ...row, attention: null, state: "running" }))));
    expect(document.querySelector(TOP)).toBeNull();
    expect(document.querySelector(".badge--attention")).toBeNull();
  });

  it("draws them first in the icon strip too", async () => {
    await show(CROWD);
    sessions.collapsed = true;
    flushSync();
    const dots = [...document.querySelectorAll(".mini")].slice(0, 4).map((b) => b.getAttribute("title"));
    expect(dots).toEqual(["asks · Waiting for you", "failed · Failed", "cut · Cut off", "new-29 · Done"]);
  });
});

describe("a job that ended needing the person (TD-5521)", () => {
  it("stands on top with its words, and never counts as waiting", async () => {
    await show([summary("job", 0, { attention: "needs_you" }), ...CROWD.slice(3)]);
    expect(titles(document.querySelector(TOP))).toEqual(["job"]);
    expect(words()).toEqual(["Needs you"]);
    expect(document.querySelector(".badge--attention")).toBeNull();
  });

  it.each([
    ["not_finished", "Not finished"],
    ["waiting", "Waiting"],
  ] as const)("says it as its card does: %s (TD-5607)", async (card, title) => {
    await show([summary("job", 0, { attention: "needs_you", ended: "needs_you", card }), ...CROWD.slice(3)]);
    expect(titles(document.querySelector(TOP))).toEqual(["job"]);
    expect(words()).toEqual([title]);
  });

  it("says in the hint what the list says, not that the chat is open", async () => {
    await show([summary("job", 0, { attention: "needs_you" }), summary("quiet", 1)]);
    const hints = [...document.querySelectorAll(".list [title]")].map((el) => el.getAttribute("title") ?? "");
    expect(hints.some((hint) => hint.startsWith("job\n") && hint.endsWith("· Needs you"))).toBe(true);
    expect(hints.some((hint) => hint.startsWith("quiet\n") && hint.endsWith("· Done"))).toBe(true);
    expect(hints.some((hint) => hint.endsWith("· Running"))).toBe(false);
  });
});

describe("the count", () => {
  it("is a button that opens the first waiting chat, from any page and filter", async () => {
    await show(CROWD);
    showScheduled();
    setFilter("new-3");
    flushSync();
    const badge = document.querySelector<HTMLButtonElement>("button.badge--attention");
    expect(badge?.textContent?.trim()).toBe("1 waiting");
    badge?.click();
    flushSync();
    expect(chat.sessionId).toBe("asks");
    expect(attached()).toContain("asks");
    expect(projects.surface).toBe("home");
  });

  it("opens it from the icon strip", async () => {
    await show(CROWD);
    sessions.collapsed = true;
    flushSync();
    document.querySelector<HTMLButtonElement>("button.mini-attention")?.click();
    expect(chat.sessionId).toBe("asks");
  });

  it("goes on to the next one when the first is already open", () => {
    const rows = ["a", "b", "c"].map((sessionId) => ({ sessionId, state: "awaiting_approval" }));
    const order = ["c", "a", "b"];
    expect(firstWaitingId(rows, order, null)).toBe("c");
    expect(firstWaitingId(rows, order, "c")).toBe("a");
    expect(firstWaitingId([rows[2]!], order, "c")).toBe("c");
    expect(firstWaitingId([], order, null)).toBeNull();
  });
});

describe("the rules", () => {
  const row = (sessionId: string, over: object = {}) => ({
    sessionId,
    updatedAt: "2026-12-01T00:00:00Z",
    starred: false,
    state: "running",
    ...over,
  });

  it("reads waiting from the state, the rest from the engine, nothing from a filed chat", () => {
    expect(rowAttention(row("a", { state: "paused" }))).toBe("waiting");
    // The answer went out; the list that says so is still on its way.
    expect(rowAttention(row("a", { attention: "waiting" }))).toBeNull();
    expect(rowAttention(row("a", { attention: "failed" }))).toBe("failed");
    expect(rowAttention(row("a", { attention: "needs_you" }))).toBe("needs_you");
    expect(rowAttention(row("a", { attention: "failed", archived: true }))).toBeNull();
    // A newer engine's reason on another computer.
    expect(rowAttention(row("a", { attention: "something_new" as SessionAttention }))).toBeNull();
    expect(rowAttention({})).toBeNull();
  });

  it("keeps the keyboard, the strip and the drawn list in one order", () => {
    const rows = [row("s", { starred: true }), row("n"), row("f", { attention: "failed" }), row("w", { state: "paused" })];
    const drawn = groupRowsForRail(rows).groups.flatMap((g) => g.rows.map((r) => r.sessionId));
    expect(drawn).toEqual(["w", "f", "s", "n"]);
    expect(sessionOrderAcross(rows, machines.list)).toEqual(drawn);
    expect(stripRows(rows, []).map((r) => r.sessionId)).toEqual(drawn);
  });

  it("shows a running turn over an old mark, on the open chat too", () => {
    const failed = { sessionId: "a", state: "running" as const, busy: false, title: null, attention: "failed" as const };
    expect(rowActivity(failed)).toBe("failed");
    expect(rowActivity({ ...failed, busy: true })).toBe("working");
    const open = { sessionId: "a", turnState: null, awaitingFirstToken: false };
    expect(rowActivity(failed, open)).toBe("failed");
    expect(rowActivity(failed, { ...open, awaitingFirstToken: true })).toBe("working");
  });
});
