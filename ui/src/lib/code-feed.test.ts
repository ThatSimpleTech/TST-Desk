// @vitest-environment jsdom
//
// TD-5440: the Code section's rules, its store, and the pane mounted for real.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => {
  const handlers = new Set<(event: unknown) => void>();
  const states = new Set<(state: string) => void>();
  return { handlers, states, sent: [] as Array<Record<string, unknown>>, up: true };
});

vi.mock("./connection-status.svelte.js", async (orig) => ({
  ...(await orig<Record<string, unknown>>()),
  onEvent: (handler: (event: unknown) => void) => {
    connection.handlers.add(handler);
    return () => connection.handlers.delete(handler);
  },
  onConnectionState: (handler: (state: string) => void) => {
    connection.states.add(handler);
    return () => connection.states.delete(handler);
  },
  sendToDaemon: (msg: Record<string, unknown>) => {
    if (!connection.up) return false;
    connection.sent.push(msg);
    return true;
  },
}));

import CodePane from "./components/CodePane.svelte";
import {
  EVENTS_SHOWN,
  THIS_COMPUTER,
  emptyCopy,
  eventsFor,
  feedGroups,
  orderedCards,
  orphanEvents,
  stampWords,
  updatedWords,
} from "./code-feed";
import { codeFeed, refreshCodeFeed, resetCodeFeed, startCodeFeed } from "./code-feed.svelte.js";
import { hub } from "./hub.svelte.js";
import { machines } from "./machines.svelte.js";
import type { CodeFeed, CodeFeedCard, MachineSummary } from "./protocol";

const CHICAGO = "America/Chicago";
const NOW = Date.parse("2026-12-02T13:44:00Z");

function feed(fields: Partial<CodeFeed> = {}): CodeFeed {
  return { type: "code_feed", seq: 1, folder: "/feeds/code", available: true, cards: [], events: [], problems: [], ...fields };
}

function card(id: string, fields: Partial<CodeFeedCard> = {}): CodeFeedCard {
  return { id, title: id.toUpperCase(), ...fields };
}

function machine(id: string, name: string, status: MachineSummary["status"] = "connected"): MachineSummary {
  return { id, name, host: null, port: null, status, last_seen: null, paired_at: "2026-10-14T00:00:00Z", same_computer: false, detail: null };
}

function emit(event: unknown): void {
  for (const handler of connection.handlers) handler(event);
  flushSync();
}

// ── pure rules ──────────────────────────────────────────────────────────

describe("feed groups", () => {
  it("puts this computer first, then paired computers in the machine list's order", () => {
    const feeds = {
      mch_b: feed({ machine: "mch_b", machine_name: "Bravo" }),
      [THIS_COMPUTER]: feed(),
      mch_a: feed({ machine: "mch_a", machine_name: "Alpha" }),
    };
    const groups = feedGroups(feeds, [machine("mch_b", "Bravo"), machine("mch_a", "Alpha")], true);
    expect(groups.map((g) => g.key)).toEqual(["", "mch_b", "mch_a"]);
    expect(groups.map((g) => g.name)).toEqual([null, "Bravo", "Alpha"]);
  });

  it("drops a removed computer's feed only once the machine list has arrived", () => {
    const feeds = { mch_gone: feed({ machine: "mch_gone", machine_name: "Gone" }) };
    expect(feedGroups(feeds, [], false).map((g) => g.key)).toEqual(["mch_gone"]);
    expect(feedGroups(feeds, [], true)).toEqual([]);
  });
});

describe("cards and events", () => {
  it("puts a card that needs you first and keeps the daemon's order otherwise", () => {
    const cards = [card("a"), card("b", { needs_you: "Pick a day." }), card("c"), card("d", { needs_you: "  " })];
    expect(orderedCards(cards).map((c) => c.id)).toEqual(["b", "a", "c", "d"]);
  });

  it("files events under their card, and an event with no card under Other", () => {
    const f = feed({
      cards: [card("a")],
      events: [
        { ts: "2026-12-02T13:00:00Z", card: "a", text: "one" },
        { ts: "2026-12-02T12:00:00Z", card: "zz", text: "stray" },
      ],
    });
    expect(eventsFor(f, "a").map((e) => e.text)).toEqual(["one"]);
    expect(orphanEvents(f).map((e) => e.text)).toEqual(["stray"]);
  });

  it("shows times in the device's zone, with the day when it is not today", () => {
    expect(stampWords("2026-12-02T13:40:00Z", NOW, CHICAGO)).toBe("7:40 AM CST");
    expect(stampWords("2026-12-01T20:05:00Z", NOW, CHICAGO)).toBe("Dec 1, 2:05 PM CST");
    expect(stampWords("not a time", NOW, CHICAGO)).toBeNull();
    expect(stampWords(null, NOW, CHICAGO)).toBeNull();
    expect(updatedWords(card("a", { updated: "2026-12-02T13:40:00Z" }), NOW, CHICAGO)).toBe(
      "Updated 7:40 AM CST · 4 minutes ago",
    );
    expect(updatedWords(card("a"), NOW, CHICAGO)).toBeNull();
  });
});

describe("empty copy", () => {
  it("names the folder when there is nothing to show", () => {
    const groups = feedGroups({ [THIS_COMPUTER]: feed({ available: false }) }, [], true);
    expect(emptyCopy(groups, false)?.body).toBe("Your tools can write project cards to /feeds/code.");
  });

  it("says this computer needs an update when its daemon predates the feed", () => {
    expect(emptyCopy([], true)?.title).toBe("This computer needs an update");
  });

  it("is null once any computer has a card, an event, or an update notice", () => {
    const withCard = feedGroups({ [THIS_COMPUTER]: feed({ cards: [card("a")] }) }, [], true);
    expect(emptyCopy(withCard, false)).toBeNull();
    const old = feedGroups({ mch_a: feed({ machine: "mch_a", unsupported: true }) }, [], false);
    expect(emptyCopy(old, false)).toBeNull();
  });
});

// ── the store ───────────────────────────────────────────────────────────

describe("the store", () => {
  let stop: () => void = () => {};

  beforeEach(() => {
    resetCodeFeed();
    connection.sent.length = 0;
    connection.up = true;
    stop = startCodeFeed();
  });

  afterEach(() => stop());

  it("asks once when opened, keeps each computer's feed apart, and takes pushes", () => {
    expect(refreshCodeFeed()).toBe(true);
    expect(connection.sent).toEqual([{ type: "get_code_feed" }]);
    expect(codeFeed.loading).toBe(true);
    emit(feed({ cards: [card("a")] }));
    emit(feed({ machine: "mch_a", machine_name: "Alpha", cards: [card("b")] }));
    expect(codeFeed.loading).toBe(false);
    expect(Object.keys(codeFeed.feeds).sort()).toEqual(["", "mch_a"]);
    emit(feed({ cards: [card("a", { now: "pushed" })] }));
    expect(codeFeed.feeds[THIS_COMPUTER].cards?.[0].now).toBe("pushed");
    expect(connection.sent).toHaveLength(1);
  });

  it("asks again after a reconnect once the section was opened, not before", () => {
    for (const handler of connection.states) handler("connected");
    expect(connection.sent).toEqual([]);
    refreshCodeFeed();
    for (const handler of connection.states) handler("reconnecting");
    for (const handler of connection.states) handler("connected");
    expect(connection.sent).toEqual([{ type: "get_code_feed" }, { type: "get_code_feed" }]);
  });

  it("drops the kept feeds when the window reaches a different computer", () => {
    hub.machineId = "mid_aaaaaaaaaaaaaaaa";
    for (const handler of connection.states) handler("connected");
    emit(feed({ cards: [card("a")] }));
    for (const handler of connection.states) handler("connected");
    expect(Object.keys(codeFeed.feeds)).toEqual([""]);
    hub.machineId = "mid_bbbbbbbbbbbbbbbb";
    for (const handler of connection.states) handler("connected");
    expect(codeFeed.feeds).toEqual({});
    hub.machineId = null;
  });

  it("marks an older daemon's refusal, and only a refusal of get_code_feed", () => {
    refreshCodeFeed();
    emit({ type: "error", seq: 1, code: "unknown_message", message: "x", in_reply_to: "list_jobs" });
    expect(codeFeed.outdated).toBe(false);
    emit({ type: "error", seq: 1, code: "unknown_message", message: "x", in_reply_to: "get_code_feed" });
    expect(codeFeed.outdated).toBe(true);
    expect(codeFeed.loading).toBe(false);
  });

  it("is not loading when the frame could not be sent", () => {
    connection.up = false;
    expect(refreshCodeFeed()).toBe(false);
    expect(codeFeed.loading).toBe(false);
  });
});

// ── the pane ────────────────────────────────────────────────────────────

describe("the pane", () => {
  let app: ReturnType<typeof mount> | null = null;
  let target: HTMLElement;
  let stop: () => void = () => {};

  beforeEach(() => {
    resetCodeFeed();
    stop = startCodeFeed();
    machines.list = [];
    machines.loaded = false;
    target = document.createElement("div");
    document.body.appendChild(target);
    app = mount(CodePane, { target });
    flushSync();
  });

  afterEach(() => {
    if (app) unmount(app);
    target.remove();
    stop();
  });

  it("shows the empty state with the folder", () => {
    emit(feed({ available: false }));
    expect(target.textContent).toContain("Nothing here yet");
    expect(target.textContent).toContain("/feeds/code");
  });

  it("renders a card that needs you first, with its fields and newest events", () => {
    const events = Array.from({ length: EVENTS_SHOWN + 2 }, (_, n) => ({
      ts: "2026-12-02T13:00:00Z",
      card: "b",
      kind: "milestone" as const,
      text: `event ${n}`,
    }));
    emit(
      feed({
        cards: [
          card("a", { title: "Quiet project", where: "Idle." }),
          card("b", { title: "Busy project", state: "running", owner: "Build agent", where: "Live.", now: "A test.", next: "Ship.", needs_you: "Pick a day." }),
        ],
        events,
        problems: [{ file: "cards/old.json", reason: "format: isn't one of the allowed values" }],
      }),
    );
    const titles = [...target.querySelectorAll(".card-title")].map((n) => n.textContent);
    expect(titles.slice(0, 2)).toEqual(["Busy project", "Quiet project"]);
    const busy = target.querySelector(".card-needs");
    expect(busy?.textContent).toContain("Needs you");
    expect(busy?.textContent).toContain("Pick a day.");
    expect(busy?.textContent).toContain("Run by Build agent");
    expect(busy?.textContent).toContain("Where it stands");
    expect(busy?.textContent).toContain("Running now");
    expect(busy?.querySelectorAll(".event")).toHaveLength(EVENTS_SHOWN);
    const more = busy?.querySelector<HTMLButtonElement>(".more");
    expect(more?.textContent?.trim()).toBe(`Show all ${EVENTS_SHOWN + 2}`);
    more?.click();
    flushSync();
    expect(busy?.querySelectorAll(".event")).toHaveLength(EVENTS_SHOWN + 2);
    expect(target.textContent).toContain("Couldn't read");
    expect(target.textContent).toContain("cards/old.json");
  });

  it("lists several problems for one file, and a count with no file", () => {
    emit(
      feed({
        problems: [
          { file: "events.jsonl", reason: "2 lines: ts: bad" },
          { file: "events.jsonl", reason: "1 line over 16 KiB left out" },
          { file: "", reason: "and 3 more problems" },
        ],
      }),
    );
    const items = [...target.querySelectorAll(".problems li")].map((n) => n.textContent?.replace(/\s+/g, " ").trim());
    expect(items).toEqual([
      "events.jsonl: 2 lines: ts: bad",
      "events.jsonl: 1 line over 16 KiB left out",
      "and 3 more problems",
    ]);
  });

  it("groups another computer's feed under its name, and says when it is too old", () => {
    machines.list = [machine("mch_a", "Tower", "unreachable"), machine("mch_b", "Laptop")];
    machines.loaded = true;
    emit(feed({ cards: [card("a", { title: "Mine" })] }));
    emit(feed({ machine: "mch_a", machine_name: "Tower", cards: [card("t", { title: "Theirs" })] }));
    emit(feed({ machine: "mch_b", machine_name: "Laptop", unsupported: true }));
    const headings = [...target.querySelectorAll(".group-name")].map((n) => n.textContent?.replace(/\s+/g, " ").trim());
    expect(headings).toEqual(["This computer", "Tower Not reachable", "Laptop"]);
    expect(target.textContent).toContain("Laptop has an older TST Desk without Code");
  });

  it("names another computer even when its feed is the only one so far", () => {
    emit(feed({ machine: "mch_a", machine_name: "Tower", cards: [card("t", { title: "Theirs" })] }));
    const headings = [...target.querySelectorAll(".group-name")].map((n) => n.textContent?.trim());
    expect(headings).toEqual(["Tower"]);
  });

  it("shows no heading when only this computer has a feed", () => {
    emit(feed({ cards: [card("a", { title: "Mine" })] }));
    expect(target.querySelectorAll(".group-name")).toHaveLength(0);
  });
});
