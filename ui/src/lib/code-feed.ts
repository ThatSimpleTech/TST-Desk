// The Code section's layout rules (TD-5440). Pure and rune-free, so every
// rule here is unit-testable without rendering a component.
//
// The daemon sends one `code_feed` per computer: this one (machine null) and
// each paired computer the hub has a copy of. Nothing here invents a card,
// a time or a state the daemon did not send; it only orders and words them.

import type { CodeFeed, CodeFeedCard, CodeFeedEntry, CodeFeedEventKind, CodeFeedState, MachineSummary } from "./protocol";
import { relativeWords } from "./device-words";

/** The key a feed is kept under: "" for this computer, else the machine id. */
export const THIS_COMPUTER = "";

export function feedKey(feed: Pick<CodeFeed, "machine">): string {
  return feed.machine ?? THIS_COMPUTER;
}

/** The whole feed after `delta` (TD-5442), from `held`, the feed at `delta.base`; null when
 *  `held` is not that version (a push was missed), so the caller asks for the whole feed. A
 *  feed without `base` is whole already. */
export function applyDelta(held: CodeFeed | undefined, delta: CodeFeed): CodeFeed | null {
  if (delta.base == null) return delta;
  if (held === undefined || held.rev == null || held.rev !== delta.base) return null;
  const byId = new Map<string, CodeFeedCard>();
  for (const card of held.cards ?? []) byId.set(card.id, card);
  // Two cards alike (both redacted the same) can't be named apart: take the whole feed again.
  if (byId.size !== (held.cards ?? []).length) return null;
  for (const card of delta.cards ?? []) byId.set(card.id, card);
  const ids = delta.card_ids ?? (held.cards ?? []).map((c) => c.id);
  const cards: CodeFeedCard[] = [];
  for (const id of ids) {
    const card = byId.get(id);
    if (card === undefined) return null;
    cards.push(card);
  }
  const fresh = delta.events ?? [];
  const events = delta.events_total == null ? fresh : [...fresh, ...(held.events ?? [])].slice(0, delta.events_total);
  return { ...delta, base: null, card_ids: null, events_total: null, cards, events };
}

export interface FeedGroup {
  key: string;
  /** Null for this computer: its heading shows only when other groups exist. */
  name: string | null;
  feed: CodeFeed;
}

/** This computer first, then paired computers in the machine list's order.
 *
 *  Once a `machine_list` has arrived, a feed from a computer that is no longer
 *  listed (removed) is left out. Before that, every feed is kept: dropping
 *  one on a list that hasn't come yet would hide a real card. */
export function feedGroups(
  feeds: Record<string, CodeFeed>,
  machines: readonly MachineSummary[],
  machinesLoaded: boolean,
): FeedGroup[] {
  const groups: FeedGroup[] = [];
  const own = feeds[THIS_COMPUTER];
  if (own !== undefined) groups.push({ key: THIS_COMPUTER, name: null, feed: own });
  const order = machines.map((m) => m.id);
  const others = Object.keys(feeds)
    .filter((key) => key !== THIS_COMPUTER)
    .filter((key) => !machinesLoaded || order.includes(key))
    .sort((a, b) => rank(order, a) - rank(order, b) || a.localeCompare(b));
  for (const key of others) {
    const feed = feeds[key];
    groups.push({ key, name: feed.machine_name ?? key, feed });
  }
  return groups;
}

function rank(order: string[], key: string): number {
  const at = order.indexOf(key);
  return at === -1 ? order.length : at;
}

/** A card that needs you comes first; otherwise the daemon's order stands. */
export function orderedCards(cards: readonly CodeFeedCard[]): CodeFeedCard[] {
  const needs = cards.filter((card) => needsYou(card));
  return [...needs, ...cards.filter((card) => !needsYou(card))];
}

export function needsYou(card: CodeFeedCard): boolean {
  return (card.needs_you ?? "").trim() !== "";
}

/** One card's events, newest first (the order the daemon sent). */
export function eventsFor(feed: CodeFeed, cardId: string): CodeFeedEntry[] {
  return (feed.events ?? []).filter((event) => event.card === cardId);
}

/** Events whose card has no card file: shown under "Other", never dropped. */
export function orphanEvents(feed: CodeFeed): CodeFeedEntry[] {
  const ids = new Set((feed.cards ?? []).map((card) => card.id));
  return (feed.events ?? []).filter((event) => !ids.has(event.card));
}

/** How many of a card's events show before "Show all". */
export const EVENTS_SHOWN = 5;

export const STATE_WORDS: Record<CodeFeedState, string> = {
  running: "Running",
  waiting: "Waiting",
  blocked: "Blocked",
  paused: "Paused",
  done: "Done",
};

export type FeedTone = "ok" | "info" | "warn" | "err" | "muted";

export function stateTone(state: CodeFeedState): FeedTone {
  if (state === "running") return "ok";
  if (state === "blocked") return "err";
  if (state === "waiting") return "warn";
  if (state === "done") return "info";
  return "muted";
}

export const KIND_WORDS: Record<CodeFeedEventKind, string> = {
  milestone: "Milestone",
  report: "Report",
  needs_you: "Needs you",
  window: "Window",
  note: "Note",
};

/** "1:40 PM CST" in the device's own time zone; null for a missing or bad time. */
export function clockWords(iso: string | null | undefined, timeZone?: string): string | null {
  if (!iso) return null;
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return null;
  return new Intl.DateTimeFormat("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
    timeZone,
  }).format(then);
}

/** "Dec 2, 1:40 PM CST" when the time is not today in that zone, else the clock. */
export function stampWords(
  iso: string | null | undefined,
  now: number = Date.now(),
  timeZone?: string,
): string | null {
  const clock = clockWords(iso, timeZone);
  if (clock === null || !iso) return null;
  const day = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone });
  const then = day.format(new Date(iso));
  return then === day.format(new Date(now)) ? clock : `${then}, ${clock}`;
}

/** "Updated 1:40 PM CST · 4 minutes ago", or null when the card has no time. */
export function updatedWords(
  card: CodeFeedCard,
  now: number = Date.now(),
  timeZone?: string,
): string | null {
  const stamp = stampWords(card.updated, now, timeZone);
  if (stamp === null || !card.updated) return null;
  return `Updated ${stamp} · ${relativeWords(card.updated, now)}`;
}

export interface EmptyCopy {
  title: string;
  body: string;
}

/** What the section says when there is nothing to show, or null when there is. */
export function emptyCopy(groups: readonly FeedGroup[], outdated: boolean): EmptyCopy | null {
  if (outdated) {
    return {
      title: "This computer needs an update",
      body: "Its TST Desk is older than this app. Update it to see Code.",
    };
  }
  const anything = groups.some(
    (g) => (g.feed.cards ?? []).length > 0 || (g.feed.events ?? []).length > 0 || g.feed.unsupported,
  );
  if (anything) return null;
  const folder = groups.find((g) => g.key === THIS_COMPUTER)?.feed.folder ?? "";
  return {
    title: "Nothing here yet",
    body:
      folder === ""
        ? "Your tools can write project cards to the Code feed folder."
        : `Your tools can write project cards to ${folder}.`,
  };
}
