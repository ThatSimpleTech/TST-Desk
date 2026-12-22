// Opening a chat in one step (TD-5511).
//
// The engine answers an attach with the chat's whole log, one event at a
// time, then `replay_done`. Handed on as they came, those thousands of events
// each redrew the window: the conversation played back from the top on every
// switch, and a long reply was formatted again for each of its pieces.
//
// A replay is held here instead and handed on in one go when it is through.
// The stores still see every event, in order, so what they build is the same;
// the window draws once, at the end.
//
// The order rules (gaps, duplicates, a replay left by switching away) stay in
// client.ts: only what it accepted reaches this.
//
// An engine older than 0.5.14 sends no `replay_done`, so a hold also
// ends when the frames stop, or after a while whatever comes. The rest then
// arrives as it did before.

import type { DaemonEventUnion } from "./protocol";

/** No first frame for this long: stop waiting for one. */
export const FIRST_FRAME_MS = 5_000;
/** The replay went quiet for this long without its `replay_done`. */
export const QUIET_MS = 2_000;
/** A hold ends this long after its first frame, even while frames come. Long,
 *  because a phone on a slow link takes a while over a long chat. */
export const HOLD_MS = 30_000;

export interface ReplayHoldDeps {
  /** Hands one event on, as if it had just arrived. */
  deliver: (event: DaemonEventUnion) => void;
  /** Whether this chat's replay is being held; the pane shows it as opening. */
  onHolding: (sessionId: string, holding: boolean) => void;
}

interface Hold {
  events: DaemonEventUnion[];
  quiet: ReturnType<typeof setTimeout>;
  limit: ReturnType<typeof setTimeout> | null;
}

export interface ReplayHold {
  /** The chat is being attached from its first event: hold what comes. */
  begin(sessionId: string): void;
  /** True when the event was kept for later, or was handed on from here. */
  take(event: DaemonEventUnion): boolean;
  /** The window let the chat go: what was held belongs to no one. */
  drop(sessionId: string): void;
  /** The connection itself was replaced or stopped. */
  clear(): void;
}

export function createReplayHold(deps: ReplayHoldDeps): ReplayHold {
  const holds = new Map<string, Hold>();

  function forget(sessionId: string): void {
    const hold = holds.get(sessionId);
    if (hold === undefined) return;
    clearTimeout(hold.quiet);
    if (hold.limit !== null) clearTimeout(hold.limit);
    holds.delete(sessionId);
    deps.onHolding(sessionId, false);
  }

  function release(sessionId: string): void {
    const hold = holds.get(sessionId);
    if (hold === undefined) return;
    for (const event of hold.events) {
      // An event can make a store let the chat go, or open it again.
      if (holds.get(sessionId) !== hold) return;
      try {
        deps.deliver(event);
      } catch (error) {
        // One event at a time, a store that threw lost only that event. It
        // still does, and the error is still reported as uncaught.
        queueMicrotask(() => {
          throw error;
        });
      }
    }
    if (holds.get(sessionId) === hold) forget(sessionId);
  }

  return {
    begin(sessionId) {
      if (holds.has(sessionId)) return;
      holds.set(sessionId, {
        events: [],
        quiet: setTimeout(() => release(sessionId), FIRST_FRAME_MS),
        limit: null,
      });
      deps.onHolding(sessionId, true);
    },

    take(event) {
      if (!("session_id" in event) || typeof event.session_id !== "string") return false;
      const sessionId = event.session_id;
      const hold = holds.get(sessionId);
      if (hold === undefined) return false;
      hold.events.push(event);
      if (event.type === "replay_done") {
        release(sessionId);
        return true;
      }
      clearTimeout(hold.quiet);
      hold.quiet = setTimeout(() => release(sessionId), QUIET_MS);
      hold.limit ??= setTimeout(() => release(sessionId), HOLD_MS);
      return true;
    },

    drop: forget,

    clear() {
      for (const sessionId of [...holds.keys()]) forget(sessionId);
    },
  };
}
