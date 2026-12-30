// Session rail store (TD-1701).
//
// Owns the left rail's data: the daemon's session list (session_list events
// plus live session_state touches), the client-side filter, and the rail's
// collapsed state persisted to localStorage. Rows are keyed by session id
// and never invented client-side — the daemon's list is the record
// (AGENTS §6).
//
// Row actions re-target the two stores that follow one session each: the
// chat pane (attach + replay, TD-1004) and the title bar's session-scoped
// fields (TD-1006). Wiring mirrors the workspaces store: connection fan-out
// in, no client reference, no import cycle.
//
// TD-1712 added the dispatcher for the rail's function entries. The entries
// themselves — and which of them can be clicked — live in the pure rail.ts.
// TD-2801 made Home / Projects a real surface swap, not a recents-menu alias.
//
// TD-1715 added the archived shelf and the open/confirm state the row
// affordances need. The commands those affordances send live in
// session-actions.svelte.ts; what stays here is the list, the filter, and the
// shelf split. One daemon list feeds both shelves — the daemon marks each row
// `archived` and the filter decides which shelf it lands on, so the recents
// menu and the chat pane keep reading the same complete event they always did.
//
// TD-1720: rail dots are turn activity (`busy` / bound turnState), not
// `state: "running"` liveness. Presentation helpers live in rail-activity.ts.

import {
	onEvent,
	onConnectionState,
	sendToDaemon,
	ws,
} from "./connection-status.svelte.js";
import { isChatUnheard } from "./chat-opening.svelte.js";
import { chat, selectSession as selectChatSession, sendUserMessage } from "./chat-store.svelte.js";
import { forgetChat } from "./message-outbox";
import { forgetChatAnswers, forgetSettled } from "./card-answers";
import { shellJobsFor } from "./shell-jobs-store.svelte.js";
import { goesOnByItself } from "./turn-ending";
import {
	focusSession,
	openWorkspace,
	retargetWorkspace,
	session,
	workspaceName,
} from "./session-status.svelte.js";
import { showHome, showProjects, showArtifacts, showScheduled, showCode, projects } from "./projects.svelte.js";
import { firstWaitingId, railFunctions, type RailSurface } from "./rail";
import { rowActivity, rowWord, type BoundTurn, type RowActivity } from "./rail-activity";
import { showCancel } from "./chat-store";
import { onFolderOpening } from "./folder-opening";
import { modal } from "./modal-open.svelte.js";
import { isBridged, machineOf } from "./bridged-id";
import { sessionOrderAcross } from "./machines";
import { machines, sessionMachineUp } from "./machines.svelte.js";
import { focusComposer } from "./composer-focus";
import { keepForNextChat, openNewChatBox, setBoxText, takeNewChatBox } from "./new-chat-box.svelte.js";
import { claimInline } from "./inline-errors";
import { notify } from "./notifications.svelte.js";
import {
	newChatPending,
	pendingFolder,
	pendingNewAnchor,
	setPendingFolder,
	setPendingNew,
	takeAnswer,
	takeCarried,
	takeRefusal,
} from "./pending-new-session";
import {
	applySearchResults,
	contentHit,
	resetSessionSearch,
	searchContent,
} from "./session-search.svelte.js";
import type {
	DaemonEventUnion,
	SessionAttention,
	SessionEnding,
	CardState,
	SessionSearchHit,
	SessionSummary,
	SessionWorktreeInfo,
} from "./protocol";

export {
	ACTIVITY_LABELS,
	activityTone,
	ROW_TITLE_MAX_LEN,
	rowActivity,
	rowTitle,
	rowTitleFull,
} from "./rail-activity";
export type { BoundTurn, RowActivity } from "./rail-activity";

/** Refusals of `close_worktree` the row shows in place (TD-5126). */
const WORKTREE_REFUSALS: ReadonlySet<string> = new Set([
	"worktree_failed",
	"worktree_busy",
	"no_worktree",
	"worktree_session",
]);

/** localStorage key for the rail's collapsed flag. */
export const COLLAPSED_STORAGE_KEY = "tstdesk.sessionRailCollapsed";

export interface SessionRow {
	sessionId: string;
	workspacePath: string;
	state: SessionSummary["state"];
	/** Daemon's updated_at — drives newest-first ordering. Never clocks locally. */
	updatedAt: string;
	/** Filed away (TD-1715). Daemon truth; the rail only decides which shelf
	 *  it renders on. */
	archived: boolean;
	/** Pinned above newer unstarred rows (TD-3003). Daemon truth. */
	starred: boolean;
	/** Display title (TD-3001 / TD-3002). Null until the first message:
	 *  rowTitle says "New chat". */
	title: string | null;
	/** Catalog preset this session is using (TD-1721). Empty on old lists. */
	preset: string;
	/** A turn is in flight (TD-1720). Daemon truth from session_list.busy;
	 *  live events and the bound pane may update it in place. */
	busy: boolean;
	/** Its turn waits for the model server and goes on by itself. From
	 *  session_list, and updated in place as `busy` is. */
	waitingForServer?: boolean;
	/** The paired computer this row lives on (`mch_…`), or null for this
	 *  computer's own (TD-5015). Gates still read `machineOf(sessionId)`. */
	machine: string | null;
	/** The git worktree this session works in (TD-5126), null in its folder.
	 *  Daemon truth from session_list. */
	worktree: SessionWorktreeInfo | null;
	/** Why the chat stands on top of the list, null when nothing (TD-5523).
	 *  Daemon truth from session_list, pushed when it changes. */
	attention?: SessionAttention | null;
	/** How its last turn ended when that was not well (TD-5522), daemon truth. */
	ended?: SessionEnding | null;
	/** The title of its last ending's card (TD-5607), daemon truth. */
	card?: CardState | null;
}

export const sessions = $state({
	rows: [] as SessionRow[],
	/** The daemon has said what there is, so no rows means none (TD-5567). */
	listed: false,
	filter: "",
	collapsed: false,
	/** Which shelf the history section is showing (TD-1715). */
	showArchived: false,
	/** Restrict the current shelf to starred rows (TD-3003). */
	showStarredOnly: false,
	/** Row whose action menu is open; one at a time. */
	menuFor: null as string | null,
	/** Row whose Delete is awaiting confirmation — Delete is irreversible, so
	 *  it never fires on the first click. */
	confirmDeleteFor: null as string | null,
	/** Row whose move-to-project picker is open. */
	moveFor: null as string | null,
	/** Row whose title is being edited (TD-3002). Kept across list
	 *  refreshes so a running turn doesn't abort the rename. */
	renameFor: null as string | null,
	/** The daemon's refusal copy for the last lifecycle action, or null.
	 *  Rendered in the rail so the answer lands where the click did. */
	refusal: null as string | null,
	/** The refusal after which a merge may go without the project's own check,
	 *  which seems to need something the worktree lacks (TD-5608). It is offered
	 *  only while that refusal is the one shown. */
	refusalWithoutCheck: null as string | null,
	/** Row whose Close worktree step is open (TD-5126). */
	closeWorktreeFor: null as string | null,
	/** The daemon's "this worktree has changes" copy: the step then offers
	 *  keep, merge back and remove. Null while it is still checking. */
	worktreeAsk: null as string | null,
	/** The files in that worktree that are in no commit, and whether Merge back
	 *  takes each one (TD-5581). Empty from an engine that doesn't name them. */
	worktreeFiles: [] as { name: string; take: boolean }[],
	/** Merge back was pressed and has no answer yet: the project's own checks
	 *  may take a while. */
	worktreeMerging: false,
});

/** Under a worktree's step whose answer went with the connection. */
export const WORKTREE_ANSWER_LOST =
	"The connection was lost before the answer came. If this worktree is still here, do it again to see what holds it.";

// Coalesce refresh storms: a turn's state transitions each touch updated_at,
// but one in-flight list_sessions covers them all.
let listInFlight = false;

let started = false;

/** Register the reducer and the connect-time refresh. Idempotent; returns
 *  the unsubscribe for tests/teardown. */
export function startSessions(): () => void {
	if (started) return () => {};
	started = true;
	sessions.collapsed = loadCollapsed();
	const offEvents = onEvent(reduce);
	const offStates = onConnectionState((state) => {
		if (state === "connected") return refresh();
		// The reply to a new_session comes on the socket that sent it. So does
		// the one to a worktree's step; the next list says if it is closed (TD-5605).
		setPendingNew(null);
		if (sessions.closeWorktreeFor === null || (sessions.worktreeAsk !== null && !sessions.worktreeMerging)) return;
		sessions.worktreeMerging = false;
		sessions.refusal = WORKTREE_ANSWER_LOST;
	});
	onFolderOpening(awaitFolderChat);
	// The rail can mount after the handshake completed; catch that case.
	if (ws.state === "connected") refresh();
	return () => {
		started = false;
		offEvents();
		offStates();
		onFolderOpening(null);
	};
}

/** Reset for tests (also releases the start guard so start re-loads storage). */
export function resetSessions(): void {
	started = false;
	setPendingNew(null);
	listInFlight = false;
	sessions.rows = [];
	sessions.filter = "";
	resetSessionSearch();
	sessions.collapsed = false;
	sessions.showArchived = false;
	sessions.showStarredOnly = false;
	closeRowMenus();
}

/** Chats the person deleted that the daemon's list still has. */
const deleting = new Set<string>();

/** A delete went out. The daemon may refuse it, so what is unconfirmed in
 *  the chat goes only once the list comes back without it (TD-5508). */
export function noteDeleting(sessionId: string): void {
	deleting.add(sessionId);
}

/** Ask the daemon for the authoritative list (answer: session_list). */
export function refresh(): void {
	listInFlight = sendToDaemon({ type: "list_sessions" });
}

/** How long a lookup waits for the daemon's fresh list before giving up. */
export const LOOKUP_TIMEOUT_MS = 3000;

/**
 * True when *sessionId* is a session the daemon has, asking it when the
 * rail's list does not name it (ARTSCHED-01). A scheduled run opens its own
 * session and only `job_list` was pushed after it, so "Open session" on a
 * run (even one parked on an approval) read the stale list and said the
 * session no longer existed. Only the daemon's own answer can say that.
 */
export async function findOrFetchSession(
	sessionId: string,
	timeoutMs: number = LOOKUP_TIMEOUT_MS,
): Promise<boolean> {
	const listed = (): boolean => sessions.rows.some((row) => row.sessionId === sessionId);
	if (listed()) return true;
	return new Promise((resolve) => {
		let done = false;
		const finish = (found: boolean): void => {
			if (done) return;
			done = true;
			off();
			clearTimeout(timer);
			resolve(found);
		};
		const off = onEvent((event) => {
			// Read after the reducer ran: it is registered first.
			if (event.type === "session_list") queueMicrotask(() => finish(listed()));
		});
		const timer = setTimeout(() => finish(listed()), timeoutMs);
		if (!sendToDaemon({ type: "list_sessions" })) finish(false);
	});
}

function requestRefreshIfIdle(): void {
	if (!listInFlight) refresh();
}

function reduce(event: DaemonEventUnion): void {
	// ARTSCHED-01: a run opened a session the rail has not been told about,
	// so its row (and a waiting badge) appear without a reconnect.
	if (event.type === "job_list") {
		const unknown = event.jobs.some(
			(job) =>
				job.last_session_id !== null &&
				job.last_session_id !== "" &&
				!sessions.rows.some((row) => row.sessionId === job.last_session_id),
		);
		if (unknown) requestRefreshIfIdle();
		return;
	}
	if (event.type === "session_search_results") {
		applySearchResults(event);
		return;
	}
	if (event.type === "session_list") {
		listInFlight = false;
		sessions.listed = true;
		sessions.rows = event.sessions
			.map((s) => ({
				sessionId: s.session_id,
				workspacePath: s.workspace_path,
				state: s.state,
				updatedAt: s.updated_at,
				archived: s.archived,
				starred: s.starred,
				title: s.title ?? null,
				preset: s.preset ?? "",
				busy: s.busy === true,
				waitingForServer: s.waiting_for_server === true,
				machine: s.machine ?? machineOf(s.session_id),
				worktree: s.worktree ?? null,
				attention: s.attention ?? null,
				ended: s.ended ?? null,
				card: s.card ?? null,
			}))
			.sort((a, b) => {
				if (a.starred !== b.starred) return a.starred ? -1 : 1;
				return a.updatedAt < b.updatedAt ? 1 : a.updatedAt > b.updatedAt ? -1 : 0;
			});
		for (const id of deleting) {
			if (sessions.rows.some((r) => r.sessionId === id)) continue;
			deleting.delete(id);
			forgetChat(id);
			forgetChatAnswers(id);
		}
		forgetSettled(sessions.rows, chat.sessionId);
		// A move re-homes the bound session without unbinding it (TD-1715),
		// so the title bar's workspace has to follow the list rather than the
		// attach it never re-ran.
		const bound = sessions.rows.find((r) => r.sessionId === chat.sessionId);
		if (bound !== undefined) retargetWorkspace(bound.sessionId, bound.workspacePath);
		// TD-5015: the hub pushes merged lists whenever another computer's
		// rows change, so a list is no longer always the answer to a click.
		// An open menu, confirm or picker stays while its row does; the
		// actions close their own menus when they send. Leave renameFor: a
		// running turn refreshes the list constantly, and aborting an
		// in-progress rename would make busy-session rename a lie.
		const present = new Set(sessions.rows.map((r) => r.sessionId));
		const keep = (id: string | null): string | null => (id !== null && present.has(id) ? id : null);
		sessions.menuFor = keep(sessions.menuFor);
		sessions.confirmDeleteFor = keep(sessions.confirmDeleteFor);
		sessions.moveFor = keep(sessions.moveFor);
		// A closed worktree leaves its row without one: the step is done.
		const closing = sessions.rows.find((r) => r.sessionId === sessions.closeWorktreeFor);
		if (closing === undefined || closing.worktree === null) {
			sessions.closeWorktreeFor = null;
			forgetWorktreeAsk();
		}
		// The refusal is shown inside one of those; with none left it is stale.
		if (
			sessions.menuFor === null &&
			sessions.confirmDeleteFor === null &&
			sessions.moveFor === null &&
			sessions.closeWorktreeFor === null
		) {
			sessions.refusal = null;
		}
		return;
	}
	// TD-5126: a worktree changed (made, set up, closed). The list carries it.
	if (event.type === "worktree_state") {
		requestRefreshIfIdle();
		return;
	}
	// The question is the answer to it, so no second notice says it (TD-5532).
	if (event.type === "error" && event.code === "worktree_has_changes") {
		claimInline(event);
		sessions.closeWorktreeFor = event.session_id ?? sessions.closeWorktreeFor;
		sessions.worktreeAsk = event.message;
		sessions.worktreeFiles = (event.files ?? []).map((name) => ({ name, take: true }));
		sessions.worktreeMerging = false;
		sessions.refusal = null;
		return;
	}
	if (event.type === "error" && WORKTREE_REFUSALS.has(event.code)) {
		if (sessions.closeWorktreeFor !== null) claimInline(event);
		sessions.worktreeMerging = false;
		sessions.refusal = event.message;
		sessions.refusalWithoutCheck = event.check_lacks === true ? event.message : null;
		return;
	}
	// A refused lifecycle action (TD-1715): the daemon owns "is a turn in
	// flight", so the copy it sends is the copy the rail shows — the UI never
	// second-guesses it or invents its own reason.
	if (event.type === "error" && event.code === "session_busy") {
		sessions.refusal = event.message;
		sessions.worktreeMerging = false;
		if (typeof event.session_id === "string") deleting.delete(event.session_id);
		sessions.confirmDeleteFor = null;
		sessions.moveFor = null;
		return;
	}
	if (event.type === "error" && takeRefusal(event)) return;
	if (applyTurnEvidence(event)) return;
	if (event.type !== "session_state") return;

	// The new_session reply arrives as the fresh session's first
	// session_state — before the refreshed list names it. Focus immediately.
	const answered = event.session_id === chat.sessionId ? null : takeAnswer(event.session_id);
	// The chat of a place that was left again before it opened: the list has it.
	if (answered === "passed") return refresh();
	if (answered !== null) {
		const { anchor, folder } = answered;
		const carried = takeCarried();
		const typed = takeNewChatBox();
		// The new session shares the anchor's workspace by definition; the
		// anchor's row is the authoritative path, session-status the fallback.
		const workspacePath =
			folder ??
			sessions.rows.find((r) => r.sessionId === anchor)?.workspacePath ??
			session.workspacePath ??
			undefined;
		snapshotBoundActivity();
		selectChatSession(event.session_id, event.state);
		focusSession(event.session_id, event.state, workspacePath);
		// What waited is read with the chat's own engine: "/plan" is a command
		// of the built-in one, and words to Grok (TD-5553).
		session.engine = event.engine ?? null;
		if (folder === null) focusComposer();
		else cursorToFolderChat();
		if (carried?.send) sendUserMessage(carried.text);
		const back = typed.sends.filter((message) => message.send() === false).map((message) => message.text);
		const kept = carried?.send === false ? carried.text : "";
		setBoxText([kept, ...back, typed.text].filter((part) => part.trim() !== "").join("\n\n"));
		refresh();
		return;
	}

	const row = sessions.rows.find((r) => r.sessionId === event.session_id);
	if (row === undefined) {
		// A session the list doesn't know yet (opened by another window, or
		// the post-open_workspace transition before the first list lands).
		requestRefreshIfIdle();
		return;
	}
	if (row.state !== event.state) {
		row.state = event.state;
		// States are daemon truth per row; ordering comes from the refreshed
		// list so newest-first stays the store's updated_at, not a local clock.
		requestRefreshIfIdle();
	}
}

/** The rendered rows: the current shelf, newest first, narrowed by the
 *  filter. Matches the session id, the workspace path (its basename
 *  included via the path), the title, and what the session said: the
 *  daemon's full-text index names those rows (TD-5129).
 *
 *  The shelf split is why archived sessions are "hidden from the default
 *  list" (TD-1715): one daemon list, one filter, two views — never a second
 *  request whose scope the other stores would also have to reason about. */
export function visibleRows(): SessionRow[] {
	const needle = sessions.filter.trim().toLowerCase();
	return sessions.rows.filter(
		(r) =>
			r.archived === sessions.showArchived &&
			(!sessions.showStarredOnly || r.starred) &&
			(needle === "" ||
				r.sessionId.toLowerCase().includes(needle) ||
				r.workspacePath.toLowerCase().includes(needle) ||
				(r.title !== null && r.title.toLowerCase().includes(needle)) ||
				contentHit(r.sessionId, sessions.filter) !== null),
	);
}

/** Why *row* matched the search box by its words, or null (TD-5129). */
export function rowHit(row: SessionRow): SessionSearchHit | null {
	return contentHit(row.sessionId, sessions.filter);
}

/** Rows on the shelf being shown, before the filter — tells "nothing here"
 *  apart from "nothing matches". */
export function shelfRowCount(): number {
	return sessions.rows.filter(
		(r) => r.archived === sessions.showArchived && (!sessions.showStarredOnly || r.starred),
	).length;
}

export function setFilter(value: string): void {
	sessions.filter = value;
	searchContent(value);
}

/** Click a row: show that session, from whatever page the window is on, with the
 *  cursor in the message box. No-op when unknown; nothing is attached again when
 *  it is the open one — the chat store's own switch no-ops the same id too. */
export function selectRow(sessionId: string): void {
	const row = sessions.rows.find((r) => r.sessionId === sessionId);
	if (row === undefined) return;
	showHome();
	focusComposer();
	if (row.sessionId === chat.sessionId) return;
	snapshotBoundActivity();
	selectChatSession(row.sessionId, row.state);
	focusSession(row.sessionId, row.state, row.workspacePath);
}

/** The "N waiting" count's button (TD-5523): open the first chat that waits
 *  for the person, on whatever shelf, filter or page the window is. */
export function openFirstWaiting(): void {
	const shelf = sessions.rows.filter((r) => !r.archived);
	const id = firstWaitingId(shelf, sessionOrderAcross(shelf, machines.list), chat.sessionId);
	if (id === null) return;
	selectRow(id);
}

/** Stamp the leaving session's turn evidence onto its row so the rail
 *  keeps "Working" after detach (events stop flowing once we unbind). */
export function snapshotBoundActivity(): void {
	if (chat.sessionId === null || rowKnowsBetter()) return;
	const row = sessions.rows.find((r) => r.sessionId === chat.sessionId);
	if (row === undefined) return;
	row.busy = showCancel(chat.turnState) || chat.awaitingFirstToken || chatGoesOn();
	row.waitingForServer = chat.serverWait != null;
	if (chat.turnState === "awaiting_approval") row.state = "awaiting_approval";
}

/** In-place busy from turn evidence that already landed on this connection.
 *  session_list.busy is the other source; this covers the attached session
 *  between refreshes. Returns true when the event was consumed here. */
function applyTurnEvidence(event: DaemonEventUnion): boolean {
	// A background worker's call relayed onto the log (TD-5423) can come
	// after its turn ended: it is no evidence of a turn running.
	if (event.type === "tool_call" && event.worker_id) return true;
	if (
		event.type === "user_turn" ||
		event.type === "turn_retried" ||
		event.type === "turn_resumed" ||
		event.type === "provider_retry" ||
		event.type === "assistant_delta" ||
		event.type === "assistant_reasoning" ||
		event.type === "assistant_retract" ||
		event.type === "model_fallback" ||
		event.type === "tool_call" ||
		event.type === "approval_request" ||
		event.type === "question_request" ||
		event.type === "plan_review"
	) {
		setRowBusy(event.session_id, true, event.type === "provider_retry" && event.waiting != null);
		return true;
	}
	if (event.type === "turn_complete") {
		setRowBusy(event.session_id, false);
		return true;
	}
	return false;
}

function setRowBusy(sessionId: string, busy: boolean, waitingForServer = false): void {
	const row = sessions.rows.find((r) => r.sessionId === sessionId);
	if (row === undefined) return;
	row.busy = busy;
	row.waitingForServer = waitingForServer;
}

/** Activity for a row, overlaying the bound pane's turn evidence. */
export function liveActivity(row: SessionRow): RowActivity {
	return rowActivity(row, boundTurn());
}

/** The row's state in words, for its tooltip, a screen reader and the pages. */
export function liveWord(row: SessionRow): string {
	return rowWord(row, boundTurn());
}

/** The pane has heard nothing of its chat yet (TD-5511), so it cannot say
 *  whether a turn runs. Unless a message just went out from here. */
function rowKnowsBetter(): boolean {
	return isChatUnheard(chat.sessionId) && !chat.awaitingFirstToken;
}

export function boundTurn(): BoundTurn {
	return {
		sessionId: rowKnowsBetter() ? null : chat.sessionId,
		turnState: chat.turnState,
		awaitingFirstToken: chat.awaitingFirstToken,
		waitingForServer: chat.serverWait != null,
		reviewing: chat.reviewRunning,
		goesOn: chatGoesOn(),
	};
}

/** The open chat's turn is over, and a command it waits for wakes the agent (TD-5602). */
function chatGoesOn(): boolean {
	return goesOnByItself(chat.lastTurnCard, shellJobsFor(chat.sessionId));
}

/** New-session action: a fresh session in the attached session's workspace.
 *  Focus moves when the daemon's reply (its first session_state) lands.
 *  The window returns to Home, so the chat is what you see from any page.
 *
 *  With nothing bound (TD-1711: auto-bind refuses terminal sessions, so a
 *  restart can leave the app unbound) the newest listed session is the
 *  anchor instead — the daemon only needs its workspace, and a tombstone
 *  anchor works. With no rows at all (fresh install) there is nothing to
 *  anchor on, so the wired directory picker runs instead of silently
 *  no-op'ing — the chosen path goes through new_session_in_workspace. */
export function newSession(preset?: string): boolean {
	if (newChatPending()) {
		// A folder brings a new chat itself. It said nothing for up to 15 s (TD-5605).
		if (preset === undefined && pendingFolder() !== null) sayFolderOpens();
		return false;
	}
	// A bound session on another computer grows there; unbound, the fallback
	// anchor is this computer's own newest row (TD-5015).
	const anchor = chat.sessionId ?? sessions.rows.find((r) => !isBridged(r.sessionId))?.sessionId ?? null;
	if (anchor === null) {
		chooseFolder();
		return false;
	}
	// A computer that isn't connected can't answer; the chat pane already
	// says it isn't reachable.
	if (!sessionMachineUp(anchor)) return false;
	// TD-5235: on a named model, with its engine, when the picker asks for one.
	const message =
		preset === undefined
			? ({ type: "new_session", session_id: anchor } as const)
			: ({ type: "new_session", session_id: anchor, preset } as const);
	if (!sendToDaemon(message)) return false;
	awaitNewChat(anchor);
	return true;
}

/** New chat was asked for while a folder opens. */
function sayFolderOpens(): void {
	showHome();
	focusComposer();
	notify("folder-opens", {
		severity: "toast",
		title: "The folder is still opening",
		body: "A new chat comes with it. What you write now goes into that chat.",
	});
}

/** A new_session for *anchor* went out: its chat opens with the answer, and
 *  what is typed until then is for it. */
function awaitNewChat(anchor: string): void {
	const instead = newChatPending();
	setPendingNew(
		anchor,
		sessions.rows.map((r) => r.sessionId),
	);
	openNewChatBox();
	if (instead) keepForNextChat();
	showHome();
	focusComposer();
}

/** An open_workspace for *path* went out (TD-5547): the engine answers with a
 *  chat in that folder, as it does to New chat, and until then what is typed
 *  is for that chat. The last one asked for has the box: a wrong folder and
 *  the right one after it sent the words to the wrong one (TD-5605). */
function awaitFolderChat(path: string): void {
	const instead = newChatPending() && pendingFolder() !== path;
	setPendingFolder(
		path,
		sessions.rows.map((r) => r.sessionId),
	);
	openNewChatBox();
	if (instead) keepForNextChat();
	showHome();
	cursorToFolderChat();
}

/** The first steps open a folder too, from a dialog that keeps the cursor. */
function cursorToFolderChat(): void {
	if (!modal.open) focusComposer();
}

/** Directory picker for the no-anchor fallback, wired by the shell.
 *  Null until then — the fallback just stays a no-op, same as before. */
let pickForNewSession: (() => Promise<string | null>) | null = null;

/** No chat, and no folder of this computer to start one in (TD-5567): "+" has
 *  nothing to hold on to, and what is left to do is to open a folder. */
export function needsFolder(): boolean {
	return chat.sessionId === null && sessions.listed && !sessions.rows.some((r) => !isBridged(r.sessionId));
}

/** Ask for a folder and open a chat in it. False when there is no picker to
 *  ask with (tests, or a shell that never mounts it). */
export function chooseFolder(): boolean {
	const pick = pickForNewSession;
	if (pick === null) return false;
	void pick().then((path) => {
		if (path !== null) newSessionInWorkspace(path);
	});
	return true;
}

/** Wire the picker used when a new session has no workspace to anchor on.
 *  Mirrors TitleBar/WorkspacePicker's injectable pickDirectory so tests
 *  can stub it. */
export function setPickForNewSession(
	pick: (() => Promise<string | null>) | null,
): void {
	pickForNewSession = pick;
}

function forgetWorktreeAsk(): void {
	sessions.worktreeAsk = null;
	sessions.worktreeFiles = [];
	sessions.worktreeMerging = false;
}

/** Close whatever row affordance is open (TD-1715). Lives here rather than
 *  with the actions themselves because the reducer above closes menus on
 *  every refreshed list, and a store must not import from its own consumer. */
export function closeRowMenus(): void {
	sessions.closeWorktreeFor = null;
	forgetWorktreeAsk();
	sessions.menuFor = null;
	sessions.confirmDeleteFor = null;
	sessions.moveFor = null;
	sessions.renameFor = null;
	sessions.refusal = null;
}

export function setCollapsed(collapsed: boolean): void {
	sessions.collapsed = collapsed;
	saveCollapsed(collapsed);
}

export function toggleCollapsed(): void {
	setCollapsed(!sessions.collapsed);
}

/** Activate a rail function entry (TD-1712 / TD-2801 / TD-3202 / TD-3805).
 *  Returns false — having done nothing — for any entry the live registry
 *  doesn't call `ready`. Home, Projects, Artifacts, and Scheduled swap
 *  current/ready with the surface. */
export function activateRailFunction(id: RailSurface): boolean {
	const entry = railFunctions(projects.surface).find((e) => e.id === id);
	if (entry === undefined || entry.state !== "ready") return false;
	if (id === "projects") {
		showProjects();
		return true;
	}
	if (id === "home") {
		showHome();
		return true;
	}
	if (id === "artifacts") {
		showArtifacts();
		return true;
	}
	if (id === "scheduled") {
		showScheduled();
		return true;
	}
	if (id === "code") {
		showCode();
		return true;
	}
	// Marking an entry ready without wiring it here lands back here;
	// sessions.test.ts asserts every ready entry activates.
	return false;
}

/** New chat on a project home: `new_session` in that workspace.
 *
 *  The daemon only grows a session from an anchor it already has, so a
 *  folder with no session yet opens the workspace instead (that verb
 *  creates one). Either way the window returns to Home so the chat is
 *  what you see. */
export function newSessionInWorkspace(workspacePath: string): boolean {
	// Projects are this computer's folders: only an own row anchors here.
	const anchor = sessions.rows.find((r) => r.workspacePath === workspacePath && !isBridged(r.sessionId));
	if (anchor === undefined) {
		openWorkspace(workspacePath);
		showHome();
		return true;
	}
	if (pendingNewAnchor() === anchor.sessionId) return false;
	if (!sendToDaemon({ type: "new_session", session_id: anchor.sessionId })) return false;
	awaitNewChat(anchor.sessionId);
	return true;
}

/** "+ New here" on another computer's section (TD-5015): a fresh session
 *  in the workspace `anchorId` lives in, on that computer. The hub forwards
 *  new_session with the anchor's raw id; the reply is focused on sight. */
export function newSessionFrom(anchorId: string): boolean {
	if (pendingNewAnchor() === anchorId) return false;
	if (!sessions.rows.some((r) => r.sessionId === anchorId)) return false;
	if (!sessionMachineUp(anchorId)) return false;
	if (!sendToDaemon({ type: "new_session", session_id: anchorId })) return false;
	awaitNewChat(anchorId);
	return true;
}

// ── Row presentation (pure; the component renders, these decide) ────────

/** Short per-row state text (title bar wording, minus its "none"). */
export const ROW_STATE_LABELS: Record<SessionSummary["state"], string> = {
	idle: "Idle",
	running: "Running",
	awaiting_approval: "Waiting for you",
	paused: "Paused",
	complete: "Complete",
	failed: "Failed",
	cancelled: "Cancelled",
	interrupted: "Interrupted",
};

/** Dot tone per state — the same mapping the title bar's indicator uses. */
export function stateTone(state: SessionSummary["state"]): "info" | "warning" | "danger" | "success" | "muted" {
	if (state === "running") return "info";
	if (state === "awaiting_approval" || state === "paused") return "warning";
	if (state === "failed") return "danger";
	if (state === "complete") return "success";
	return "muted";
}

/** Compact recency for a row ("now", 4m, 2h, 3d, then short date). The
 *  timestamp is the daemon's; only the phrasing is local. */
export function recencyLabel(iso: string, nowMs: number = Date.now()): string {
	const then = Date.parse(iso);
	if (Number.isNaN(then)) return "";
	const seconds = Math.max(0, Math.round((nowMs - then) / 1000));
	if (seconds < 60) return "now";
	const minutes = Math.floor(seconds / 60);
	if (minutes < 60) return `${minutes}m`;
	const hours = Math.floor(minutes / 60);
	if (hours < 24) return `${hours}h`;
	const days = Math.floor(hours / 24);
	if (days < 7) return `${days}d`;
	return new Date(then).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/** Row subtitle: workspace and preset. Recency stays in the day groups. */
export function rowSubtitle(row: SessionRow): string {
	const where = workspaceName(row.workspacePath);
	if (!row.preset) return where;
	return `${where} · ${row.preset}`;
}

// ── Persistence (localStorage; guarded for node-env tests) ──────────────

function storage(): Storage | null {
	return typeof localStorage === "undefined" ? null : localStorage;
}

function loadCollapsed(): boolean {
	try {
		return storage()?.getItem(COLLAPSED_STORAGE_KEY) === "1";
	} catch {
		return false;
	}
}

function saveCollapsed(collapsed: boolean): void {
	try {
		storage()?.setItem(COLLAPSED_STORAGE_KEY, collapsed ? "1" : "0");
	} catch {
		// Storage unavailable (private mode quota, etc.) — the flag just won't
		// survive a restart. Not an error worth surfacing.
	}
}
