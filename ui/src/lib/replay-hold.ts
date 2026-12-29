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
// client.ts: only what it accepted reaches this. When the socket is lost
// partway the client asks for the rest on the next one, so a hold waits for
// that too, with its clocks stopped.
//
// An engine older than 0.5.14 sends no `replay_done`. For a computer that has
// not shown that it does, a hold also ends when the frames stop, or after a
// while whatever comes; the rest then arrives as it did before.

import { machineOf } from "./bridged-id";
import type { ChatOpening } from "./chat-opening.svelte.js";
import { CONNECTION_SCOPED } from "./client";
import type { DaemonEventUnion } from "./protocol";

/** Nothing of the chat came for this long: the pane stops saying it opens. */
export const FIRST_FRAME_MS = 5_000;
/** The replay stopped coming partway, without its end, for this long. */
export const STALL_MS = 30_000;
/** The same for an engine that may never announce the end. */
export const QUIET_MS = 2_000;
/** And this long after its first frame, even while frames come. */
export const HOLD_MS = 10_000;

/** Sent straight to one window, but as part of what an attach answers. */
const OF_THE_REPLAY: ReadonlySet<string> = new Set(["conversation_history", "folder_trust_local", "replay_done"]);

/** The chat a replay's frame belongs to. Null for anything else, such as the
 *  answer to something this window asked (a refused message, a piece of a
 *  file): that is not in the chat's log, so it could not be asked for again. */
function replayedChat(event: DaemonEventUnion): string | null {
  if (!("session_id" in event) || typeof event.session_id !== "string") return null;
  if (!("seq" in event) || typeof event.seq !== "number") return null;
  if (CONNECTION_SCOPED.has(event.type) && !OF_THE_REPLAY.has(event.type)) return null;
  // In the log, but as often the answer to an ask, or left of the replay
  // before. Always the whole list, so it needs no place among the others.
  if (event.type === "instruction_stack") return null;
  return event.session_id;
}

export interface ReplayHoldDeps {
  /** Hands one event on, as if it had just arrived. */
  deliver: (event: DaemonEventUnion) => void;
  /** How far the opening of this chat is; null when it is over. */
  onOpening: (sessionId: string, state: ChatOpening | null) => void;
  /** Around the handing on of what was held: before the first event, and
   *  after the last unless the chat was let go meanwhile. */
  onReplay: (sessionId: string, stage: "start" | "end") => void;
  /** The engine this window talks to is new enough to send `replay_done`. */
  engineAnnounces: () => boolean;
}

interface Hold {
  events: DaemonEventUnion[];
  shown: ChatOpening | null;
  quiet: ReturnType<typeof setTimeout> | undefined;
  limit: ReturnType<typeof setTimeout> | undefined;
}

export interface ReplayHold {
  /** The chat is being attached from its first event: hold what comes. */
  begin(sessionId: string): void;
  /** True when the event was kept for later, or was handed on from here. */
  take(event: DaemonEventUnion): boolean;
  /** The rest of a chat the window left is still coming, ahead of this one. */
  busy(): void;
  /** The socket came up or was lost. */
  connected(up: boolean): void;
  /** The window let the chat go: what was held belongs to no one. */
  drop(sessionId: string): void;
  /** The connection was stopped, and another computer may answer next. What
   *  is held stays: the client keeps its place in each log too. */
  stopped(): void;
  /** The window let go of the connection and all its chats. */
  clear(): void;
}

export function createReplayHold(deps: ReplayHoldDeps): ReplayHold {
  const holds = new Map<string, Hold>();
  // Computers whose engine has sent a `replay_done`; null is this one.
  const announcers = new Set<string | null>();
  let up = false;

  function announces(sessionId: string): boolean {
    const machine = machineOf(sessionId);
    return announcers.has(machine) || (machine === null && deps.engineAnnounces());
  }

  function show(sessionId: string, hold: Hold, state: ChatOpening | null): void {
    if (hold.shown === state) return;
    hold.shown = state;
    deps.onOpening(sessionId, state);
  }

  function stopClocks(hold: Hold): void {
    clearTimeout(hold.quiet);
    clearTimeout(hold.limit);
    hold.quiet = hold.limit = undefined;
  }

  function wait(sessionId: string, hold: Hold): void {
    clearTimeout(hold.quiet);
    if (!up) return;
    if (hold.events.length === 0) {
      // Its replay may still come, as from a paired computer that was asleep,
      // and is held if it does.
      hold.quiet = setTimeout(() => show(sessionId, hold, "late"), FIRST_FRAME_MS);
    } else if (announces(sessionId)) {
      clearTimeout(hold.limit); // set before another of its chats told
      hold.quiet = setTimeout(() => release(sessionId), STALL_MS);
    } else {
      hold.quiet = setTimeout(() => release(sessionId), QUIET_MS);
      hold.limit ??= setTimeout(() => release(sessionId), HOLD_MS);
    }
  }

  function forget(sessionId: string): void {
    const hold = holds.get(sessionId);
    if (hold === undefined) return;
    stopClocks(hold);
    holds.delete(sessionId);
    show(sessionId, hold, null);
  }

  function release(sessionId: string): void {
    const hold = holds.get(sessionId);
    if (hold === undefined) return;
    deps.onReplay(sessionId, "start");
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
    if (holds.get(sessionId) !== hold) return;
    forget(sessionId);
    deps.onReplay(sessionId, "end");
  }

  return {
    begin(sessionId) {
      let hold = holds.get(sessionId);
      if (hold === undefined) {
        hold = { events: [], shown: null, quiet: undefined, limit: undefined };
        holds.set(sessionId, hold);
      }
      show(sessionId, hold, "opening");
      wait(sessionId, hold);
    },

    take(event) {
      if (event.type === "error" && event.code === "session_not_found") {
        // An older engine names no chat. If it was the one being opened, nothing comes.
        for (const [id, hold] of holds) if (hold.events.length === 0) show(id, hold, "late");
        return false;
      }
      const sessionId = replayedChat(event);
      if (sessionId === null) return false;
      if (event.type === "replay_done") announcers.add(machineOf(sessionId));
      const hold = holds.get(sessionId);
      if (hold === undefined) return false;
      hold.events.push(event);
      if (event.type === "replay_done") {
        release(sessionId);
        return true;
      }
      show(sessionId, hold, "opening");
      wait(sessionId, hold);
      return true;
    },

    busy() {
      for (const [id, hold] of holds) if (hold.events.length === 0) wait(id, hold);
    },

    connected(now) {
      if (up === now) return;
      up = now;
      for (const [id, hold] of holds) {
        stopClocks(hold);
        wait(id, hold);
      }
    },

    drop: forget,

    stopped: () => announcers.clear(),

    clear() {
      for (const sessionId of [...holds.keys()]) forget(sessionId);
      announcers.clear();
    },
  };
}
