// What the window tells a screen reader about a turn (TD-5411, A11Y-05, the
// UI inspection of 2026-11-28). The only live region was the turn-status
// line, so a reader heard the rotating working verb ("Whittling…") and was
// never told a reply had arrived. Now one polite status says "Reply ready",
// or what went wrong, once, when a turn ends while the chat is on screen.
// Opening another chat, its replayed log, or a turn that starts, says
// nothing. A turn that waits for its model server says so once.

import type { TurnOutcome } from "./protocol";
import { agentWaitTitle } from "./agent-wait";
import type { TurnWaitsFor } from "./protocol";
import { GOES_ON, SERVER_WAIT } from "./server-wait";
import { endingTitle } from "./turn-ending";

export interface TurnSnapshot {
	sessionId: string | null;
	/** A turn is running or parked (chat-store showCancel). */
	live: boolean;
	stalled: boolean;
	/** The turn waits for its model server and goes on by itself. */
	serverWait?: boolean;
	/** The agent waits for a command or a time, and goes on by itself (TD-5602). */
	agentWait?: TurnWaitsFor | null;
	/** The line for a message the engine has not confirmed, while the pane
	 *  shows it (TD-5508). */
	undelivered?: string | null;
	/** The last turn_complete's error_code, or null. */
	error: string | null;
	/** How that turn's job ended (TD-5521), or null. */
	outcome?: TurnOutcome | null;
	/** The attach's replay is over and the socket is up: events are live. A
	 *  replayed old turn starts and ends before this, and says nothing. */
	caughtUp: boolean;
}

export const STALLED = "No response yet. The model may be slow or unreachable.";

/** The sentence for a turn that ended with *error*, or as *outcome*. */
export function endedLine(error: string | null, outcome: TurnOutcome | null = null): string {
	if (error === null) {
		return outcome === null ? "Reply ready" : `Reply ready. ${endingTitle({ outcome })}`;
	}
	if (error === "interrupted_by_restart") return "Cut off by a restart";
	// The loop's code for a Stop the person pressed (loop.py, grok_loop.py).
	if (error === "stopped") return "Turn stopped";
	return "The turn ended with an error";
}

/** A tracker: feed it each snapshot, read back what the status should say. */
export function createAnnouncer(): (now: TurnSnapshot) => string {
	let last: TurnSnapshot | null = null;
	let said = "";
	return (now) => {
		const before = last;
		last = { ...now };
		if (before === null || before.sessionId !== now.sessionId) {
			said = "";
		} else if ((now.undelivered ?? null) !== (before.undelivered ?? null)) {
			said = now.undelivered ?? "";
		} else if (now.live && !before.live) {
			said = "";
		} else if (!now.caughtUp || !before.caughtUp) {
			// The log replayed on attach, or a reconnect's: old news.
		} else if (now.live && now.stalled && !before.stalled) {
			said = STALLED;
		} else if (before.live && !now.live) {
			said = endedLine(now.error, now.outcome ?? null);
		} else if (Boolean(now.serverWait) !== Boolean(before.serverWait)) {
			// Once per wait, not at every try. Emptied when it is over, or the
			// same words would not be read out for the next one.
			said = now.serverWait ? `${SERVER_WAIT}. ${GOES_ON}` : "";
		} else if ((now.agentWait ?? null) !== (before.agentWait ?? null)) {
			said = now.agentWait ? `${agentWaitTitle(now.agentWait, Date.now())}.` : "";
		}
		return said;
	};
}
