// Rail row activity (TD-1720).
//
// The daemon's session `state: "running"` is loop liveness — set once at
// open and spanning the session's whole life (TD-1714). The rail must not
// paint that as "still working". Activity is turn-level: a turn in flight,
// an approval park, or finished.
//
// `busy` is daemon truth from `turn_in_flight` (additive on session_list).
// The bound pane's evidentiary turnState overlays that for the attached
// row so the dot moves with the composer, not the next list refresh.

import type { CardState, SessionAttention, SessionEnding, SessionState, SessionSummary } from "./protocol";
import { SERVER_WAIT } from "./server-wait";
import { isTerminal } from "./session-binding";
import { cardTitle } from "./turn-ending";

/** Display cap for rail / recents names. Storage stays at 60 (TD-3001). */
export const ROW_TITLE_MAX_LEN = 20;

export type RowActivity =
	| "working" | "waiting_server" | "waiting" | "paused" | "failed" | "cut_off"
	| "needs_you" | "not_finished" | "waits" | "finished";

export type ActivityTone = "info" | "warning" | "danger" | "success" | "muted";

/** The fields activity and the title cap read. SessionRow satisfies this. */
export interface ActivityRow {
	sessionId: string;
	state: SessionSummary["state"];
	busy: boolean;
	/** Its turn waits for the model server (daemon truth); absent: no. */
	waitingForServer?: boolean;
	title: string | null;
	/** Why the chat stands on top of the list (TD-5523), daemon truth. */
	attention?: SessionAttention | null;
	/** How its last turn ended when that was not well, daemon truth (TD-5522). */
	ended?: SessionEnding | null;
	/** The title of its last ending's card (TD-5607). Absent from an older engine. */
	card?: CardState | null;
}

/** Overlay from the pane that follows one session (TD-1714 evidence). */
export interface BoundTurn {
	sessionId: string | null;
	turnState: SessionState["state"] | null;
	awaitingFirstToken: boolean;
	/** The turn waits for its model server and goes on by itself. */
	waitingForServer?: boolean;
	/** The changes are being read once more after the turn (TD-5522). */
	reviewing?: boolean;
}

export const ACTIVITY_LABELS: Record<RowActivity, string> = {
	working: "Working",
	waiting_server: SERVER_WAIT,
	waiting: "Waiting for you",
	paused: "Paused",
	failed: "Failed",
	cut_off: "Cut off",
	needs_you: cardTitle("needs_you"),
	not_finished: cardTitle("not_finished"),
	waits: cardTitle("waiting"),
	finished: cardTitle("done"),
};

const ENDED_LABELS: Record<SessionEnding, string> = {
	failed: "Failed",
	cut_off: "Cut off",
	needs_you: cardTitle("needs_you"),
	stopped: "Stopped",
};

/** The row's state in words. Opening a chat takes its mark away (TD-5523), so
 *  the row is quiet from then on; how its last turn ended stays true. */
export function rowWord(row: ActivityRow, bound?: BoundTurn): string {
	const activity = rowActivity(row, bound);
	if (activity !== "finished") return ACTIVITY_LABELS[activity];
	if (row.card && (!row.ended || row.ended === "needs_you")) return cardTitle(row.card);
	return (row.ended ? ENDED_LABELS[row.ended] : undefined) ?? ACTIVITY_LABELS[activity];
}

/** Dot tone for turn activity — working is accent, not "the session exists". */
export function activityTone(activity: RowActivity): ActivityTone {
	if (activity === "working" || activity === "waiting_server") return "info";
	if (activity === "waiting" || activity === "paused" || activity === "needs_you") return "warning";
	if (activity === "failed" || activity === "cut_off" || activity === "not_finished") return "danger";
	return "muted";
}

/** Turn activity for a rail row. The bound overlay wins for that session. */
export function rowActivity(row: ActivityRow, bound?: BoundTurn): RowActivity {
	if (bound !== undefined && bound.sessionId === row.sessionId) {
		return activityFromBound(bound, row);
	}
	return activityFromRow(row);
}

/** Its turn is over, and it goes on once a command ends (TD-5602): "Waiting", with no
 *  mark, and at work. The next turn takes the card away. */
function wakesItself(row: Pick<ActivityRow, "attention" | "card" | "busy">): boolean {
	return row.busy && row.card === "waiting" && !row.attention;
}

/** How the last turn ended, when the engine still marks it (TD-5523): until
 *  the chat is opened or runs again. The card says which way it needs a look. */
function lastTurn(row: Pick<ActivityRow, "attention" | "card" | "busy">): RowActivity {
	const told = row.attention;
	if (told === "needs_you" && row.card === "not_finished") return "not_finished";
	if (row.card === "waiting" && (told === "needs_you" || wakesItself(row))) return "waits";
	return told === "failed" || told === "cut_off" || told === "needs_you" ? told : "finished";
}

function activityFromBound(bound: BoundTurn, row: ActivityRow): RowActivity {
	const state = row.state;
	if (bound.turnState === "awaiting_approval") return "waiting";
	if (bound.turnState === "paused") return "paused";
	if (bound.turnState === "failed") return "failed";
	if (bound.waitingForServer) return "waiting_server";
	if (bound.turnState === "running" || bound.awaitingFirstToken || bound.reviewing) return "working";
	// A null turnState is "no turn" (TD-1714), even if the list still says
	// running. Fall through to the row's parked/terminal state only.
	if (bound.turnState === null || bound.turnState === "idle") {
		if (state === "awaiting_approval") return "waiting";
		if (state === "paused") return "paused";
		if (state === "failed") return "failed";
		return lastTurn(row);
	}
	if (bound.turnState === "interrupted") return "cut_off"; // as the open chat says
	if (isTerminal(bound.turnState)) return "finished";
	return activityFromRow({ sessionId: "", state, busy: false, title: null });
}

function activityFromRow(row: ActivityRow): RowActivity {
	if (row.state === "awaiting_approval") return "waiting";
	if (row.state === "paused") return "paused";
	if (row.state === "failed") return "failed";
	if (row.busy && !isTerminal(row.state) && !wakesItself(row)) {
		return row.waitingForServer ? "waiting_server" : "working";
	}
	return lastTurn(row);
}

/** What a chat is called until its first message names it (TD-5527). */
export const UNTITLED_CHAT = "New chat";

/** Daemon display title, or "New chat". Never truncated. */
export function rowTitleFull(row: Pick<ActivityRow, "sessionId" | "title">): string {
	const titled = row.title?.trim();
	return titled ? titled : UNTITLED_CHAT;
}

/** Rail label: full title, capped at ROW_TITLE_MAX_LEN with an ellipsis. */
export function rowTitle(
	row: Pick<ActivityRow, "sessionId" | "title">,
	maxLen: number = ROW_TITLE_MAX_LEN,
): string {
	const full = rowTitleFull(row);
	if (full.length <= maxLen) return full;
	return `${full.slice(0, maxLen)}…`;
}
