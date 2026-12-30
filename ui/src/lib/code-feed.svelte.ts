// Code feed store (TD-5440).
//
// Fed by `code_feed`: the reply to `get_code_feed`, and pushed by the daemon
// whenever the feed folder changes, so the section is live without asking
// again. One feed per computer, keyed by `machine` ("" for this one). The
// feed is asked for when the section opens and again on every reconnect,
// because a push missed while disconnected is not replayed.

import { onConnectionState, onEvent, sendToDaemon } from "./connection-status.svelte.js";
import { projects } from "./projects.svelte.js";
import { claimInline } from "./inline-errors";
import { THIS_COMPUTER, applyDelta, feedKey } from "./code-feed";
import { hub } from "./hub.svelte.js";
import type { CodeFeed, DaemonEventUnion } from "./protocol";

export const codeFeed = $state({
  feeds: {} as Record<string, CodeFeed>,
  /** A get_code_feed is out and unanswered. */
  loading: false,
  /** This computer's daemon refused get_code_feed: it predates the feed. */
  outdated: false,
  /** The section is showing, so a reconnect asks again. */
  wanted: false,
});

let stopEvents: (() => void) | null = null;
let stopState: (() => void) | null = null;
/** The computer (`mid_`) the kept feeds came from. Reaching another one
 *  drops them, so no other computer's cards stay on screen. */
let feedHub: string | null = null;

function onConnected(): void {
  if (hub.machineId !== feedHub) {
    codeFeed.feeds = {};
    codeFeed.outdated = false;
  }
  feedHub = hub.machineId;
  if (codeFeed.wanted) askForFeed();
}

/** Subscribe for the window's life: pushes arrive whatever surface is open. */
export function startCodeFeed(): () => void {
  if (stopEvents === null) stopEvents = onEvent(reduceCodeFeed);
  if (stopState === null) {
    stopState = onConnectionState((state) => {
      if (state === "connected") onConnected();
      if (state !== "connected") codeFeed.loading = false;
    });
  }
  return () => {
    stopEvents?.();
    stopState?.();
    stopEvents = null;
    stopState = null;
  };
}

/** The section opened: ask for the feed, and again after each reconnect. */
export function refreshCodeFeed(): boolean {
  codeFeed.wanted = true;
  return askForFeed();
}

function askForFeed(since?: string | null): boolean {
  const sent = sendToDaemon(since ? { type: "get_code_feed", since } : { type: "get_code_feed" });
  codeFeed.loading = sent;
  return sent;
}

export function reduceCodeFeed(event: DaemonEventUnion): void {
  if (event.type === "code_feed") {
    const key = feedKey(event);
    // TD-5442: a push may carry only what changed since the version held. One that does not
    // start from it (a push was missed) asks again: this computer's from the version held,
    // a paired computer's whole (the hub sends every copy it has).
    const whole = applyDelta(codeFeed.feeds[key], event);
    if (whole === null) {
      askForFeed(key === THIS_COMPUTER ? codeFeed.feeds[key]?.rev : null);
      return;
    }
    codeFeed.feeds = { ...codeFeed.feeds, [key]: whole };
    if ((event.machine ?? null) === null) {
      codeFeed.loading = false;
      codeFeed.outdated = false;
    }
    return;
  }
  if (event.type === "error" && event.in_reply_to === "get_code_feed") {
    codeFeed.loading = false;
    codeFeed.outdated = event.code === "unknown_message";
    if (codeFeed.outdated && projects.surface === "code") claimInline(event);
  }
}

export function resetCodeFeed(): void {
  stopEvents?.();
  stopState?.();
  stopEvents = null;
  stopState = null;
  codeFeed.feeds = {};
  codeFeed.loading = false;
  codeFeed.outdated = false;
  codeFeed.wanted = false;
  feedHub = null;
}
