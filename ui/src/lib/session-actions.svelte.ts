// Rail row lifecycle commands (TD-1715).
//
// Archive, Delete, and Move to project: what the rail's row affordances send,
// and the small amount of open/confirm state those affordances need. Split
// out of sessions.svelte.ts so the store stays "the daemon's list plus the
// filter" and this file is "what a row can be told to do" — one direction of
// import, store → actions, never back.
//
// Every action is fire-and-listen. The daemon answers each one with a
// refreshed `session_list`, which re-runs the store's reducer and — through
// the chat store's own binding rule — moves the pane off a session that just
// left the default shelf. Nothing here rebinds the pane itself: one authority
// for "which session is bound" is the whole point.
//
// Nothing here decides whether an action is *allowed*, either. Only the
// daemon knows if a turn is in flight, so Delete and Move are always offered
// and a refusal comes back typed (`session_busy`) with its own copy
// (AGENTS §6: the UI never derives truth it wasn't given).

import { sendToDaemon } from "./connection-status.svelte.js";
import { isBridged } from "./bridged-id";
import { openSessionWindow } from "./open-session-window";
import { openScheduledFromSession } from "./scheduled.svelte.js";
import { closeRowMenus, noteDeleting, sessions } from "./sessions.svelte.js";
import { workspaces } from "./workspaces.svelte.js";

/** Swap the history section between the live shelf and the archived one. */
export function toggleArchivedView(): void {
	sessions.showArchived = !sessions.showArchived;
	closeRowMenus();
}

/** Restrict the current shelf to starred rows, or show all of it. */
export function toggleStarredOnly(): void {
	sessions.showStarredOnly = !sessions.showStarredOnly;
	closeRowMenus();
}

/** Open (or close) a row's action menu. One row's menu at a time. */
export function toggleRowMenu(sessionId: string): void {
	const wasOpen = sessions.menuFor === sessionId;
	closeRowMenus();
	sessions.menuFor = wasOpen ? null : sessionId;
}

/** File a row away, or restore it.
 *
 *  Offered in every state, including mid-turn: the daemon honours it without
 *  cancelling the turn, which is exactly why Archive is the answer the
 *  Delete/Move refusal points at. */
/** Run distill for a session (TD-2302). Not a kill. */
export function endSession(sessionId: string): boolean {
	const sent = sendToDaemon({ type: "end_session", session_id: sessionId });
	if (sent) closeRowMenus();
	return sent;
}

export function setArchived(sessionId: string, archived: boolean): boolean {
	const sent = sendToDaemon({ type: "archive_session", session_id: sessionId, archived });
	if (sent) closeRowMenus();
	return sent;
}

export function setStarred(sessionId: string, starred: boolean): boolean {
	const sent = sendToDaemon({ type: "set_session_star", session_id: sessionId, starred });
	if (sent) closeRowMenus();
	return sent;
}

/** Open Scheduled with this chat filled in. Nothing is saved until Create. */
export function scheduleThisChat(sessionId: string): boolean {
	// The scheduler is this computer's; another computer's chat isn't its to copy.
	if (isBridged(sessionId)) return false;
	const sent = openScheduledFromSession(sessionId);
	if (sent) closeRowMenus();
	return sent;
}

/** Start an in-place rename. Offered in every state, including mid-turn. */
export function requestRename(sessionId: string): void {
	closeRowMenus();
	sessions.renameFor = sessionId;
}

/** Send the new title. Empty or whitespace-only restores the auto-title. */
export function renameSession(sessionId: string, title: string): boolean {
	const sent = sendToDaemon({ type: "rename_session", session_id: sessionId, title });
	if (sent) sessions.renameFor = null;
	return sent;
}

export function openInTerminal(sessionId: string): boolean {
	// A terminal opens on this computer, in a folder that is on another (TD-5015).
	if (isBridged(sessionId)) return false;
	const sent = sendToDaemon({ type: "open_in_terminal", session_id: sessionId });
	if (sent) closeRowMenus();
	return sent;
}

export function cancelRename(): void {
	sessions.renameFor = null;
}

/** First click on Delete: arm the confirm. Nothing has been sent yet. */
export function requestDelete(sessionId: string): void {
	closeRowMenus();
	sessions.confirmDeleteFor = sessionId;
}

/** Second click: send it. The daemon still gets to refuse, and its refusal
 *  lands in `sessions.refusal` rather than being guessed at here. */
export function confirmDelete(): boolean {
	const sessionId = sessions.confirmDeleteFor;
	if (sessionId === null) return false;
	const sent = sendToDaemon({ type: "delete_session", session_id: sessionId });
	if (sent) {
		sessions.confirmDeleteFor = null;
		noteDeleting(sessionId);
	}
	return sent;
}

/** Open a row's move-to-project picker. */
export function requestMove(sessionId: string): void {
	closeRowMenus();
	// Projects are this computer's folders (TD-5015): no picker for another's row.
	if (isBridged(sessionId)) return;
	sessions.moveFor = sessionId;
}

/** Where a row can move to: every workspace the app knows, minus the one it
 *  is already in.
 *
 *  Known workspaces come from the recents store, which derives them from the
 *  daemon's own session list — so the picker can only ever offer a project
 *  the daemon has already seen, and the daemon re-validates the target
 *  anyway. */
export function moveTargets(sessionId: string): string[] {
	const row = sessions.rows.find((r) => r.sessionId === sessionId);
	if (row === undefined || isBridged(sessionId)) return [];
	return workspaces.entries.map((e) => e.path).filter((p) => p !== row.workspacePath);
}

export function moveRow(sessionId: string, workspacePath: string): boolean {
	const sent = sendToDaemon({
		type: "move_session",
		session_id: sessionId,
		workspace_path: workspacePath,
	});
	if (sent) sessions.moveFor = null;
	return sent;
}

/** Open this session in a dedicated viewer window (TD-4703). */
export function openSessionInNewWindow(sessionId: string): void {
	closeRowMenus();
	void openSessionWindow(sessionId);
}

/** Close a row's worktree (TD-5126). Asks first: an unchanged worktree is
 *  simply removed, and one with changes comes back as `worktree_has_changes`,
 *  which opens the keep / merge back / remove choice on the row. */
export function requestCloseWorktree(sessionId: string): boolean {
	closeRowMenus();
	// A merge writes the main checkout of the computer the session is on.
	if (isBridged(sessionId)) return false;
	const sent = sendToDaemon({ type: "close_worktree", session_id: sessionId });
	if (sent) sessions.closeWorktreeFor = sessionId;
	return sent;
}

/** The user's choice for a worktree with changes. Merge back names the ticked
 *  files, so nothing that came after the list was shown goes along (TD-5581).
 *  *unchecked* merges without the project's own check, after it refused for
 *  want of something the worktree lacks (TD-5608). */
export function closeWorktree(action: "keep" | "merge" | "remove", unchecked = false): boolean {
	const sessionId = sessions.closeWorktreeFor;
	if (sessionId === null) return false;
	sessions.refusal = null;
	if (action !== "merge") return sendToDaemon({ type: "close_worktree", session_id: sessionId, action });
	const listed = sessions.worktreeFiles;
	const sent = sendToDaemon({
		type: "close_worktree",
		session_id: sessionId,
		action,
		...(listed.length > 0 ? { files: listed.filter((f) => f.take).map((f) => f.name) } : {}),
		...(unchecked ? { skip_check: true } : {}),
	});
	sessions.worktreeMerging = sent;
	return sent;
}

/** "Start in the main checkout instead" on a fresh chat's start screen. The
 *  worktree is new and the chat has no turn yet, so it is removed outright. */
export function startInMainCheckout(sessionId: string): boolean {
	if (isBridged(sessionId)) return false;
	return sendToDaemon({ type: "close_worktree", session_id: sessionId, action: "remove" });
}
