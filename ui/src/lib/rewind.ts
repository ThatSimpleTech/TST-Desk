// "Restore files to here" (TD-5125): the dialog's state, kept pure.
//
// One flow at a time: a user row asks the daemon what restoring to that turn
// would undo (`preview_restore_files`), the dialog shows the files and the
// diff, and Restore sends back the preview's `plan_id` with the hand-edited
// files the person ticked. The daemon's `files_restored` closes the loop.
// Edit and resend (AC 3) rides the same flow with the edited text kept in
// `resend`, sent as a fork once the files are back. If it never goes out,
// closing the dialog hands it back to the row's edit box. A restore can be
// taken back the same way (TD-5585): `undoes` names it, and the dialog shows
// what that would change.
//
// The store (rewind-store.svelte.ts) owns the wiring; everything here takes
// the state and an event, so it unit-tests without a socket.

import type {
  DaemonEventUnion,
  FilesRestored,
  FilesRestorePreview,
  PreviewRestoreFiles,
  RestoreFileEntry,
  RestoreFiles,
} from "./protocol";
import { notDone } from "./restore-groups";

export type RewindPhase = "closed" | "loading" | "ready" | "restoring" | "done" | "error";

export interface RewindState {
  phase: RewindPhase;
  sessionId: string | null;
  turnId: string | null;
  /** The row's place among user turns, for the resend's fork. */
  userIndex: number | null;
  preview: FilesRestorePreview | null;
  /** Files that others changed too, which the person ticked to restore anyway. */
  ticked: string[];
  /** Repositories whose own state (branch, commits) goes back too. */
  gitTicked: string[];
  /** The restore that this one takes back, null for a restore to a message. */
  undo: UndoOf | null;
  result: FilesRestored | null;
  error: string | null;
  /** Edit and resend: the edited text, forked once the files are back. */
  resend: string | null;
  /** The edited text went out as a fork after the restore. */
  resent: boolean;
}

/** A finished restore, to be taken back: its place in the log, and the
 *  repositories it had put back. */
export interface UndoOf {
  seq: number;
  gitState: string[];
}

/** What the reducer asks the store to do next. */
export type RewindAction = "fork" | null;

const VERBS: ReadonlySet<string> = new Set(["preview_restore_files", "restore_files"]);

export function createRewindState(): RewindState {
  return {
    phase: "closed",
    sessionId: null,
    turnId: null,
    userIndex: null,
    preview: null,
    ticked: [],
    gitTicked: [],
    undo: null,
    result: null,
    error: null,
    resend: null,
    resent: false,
  };
}

/** Open the dialog on one user row; returns the preview request to send. */
export function openRewind(
  state: RewindState,
  sessionId: string,
  turnId: string,
  userIndex: number | null,
  resend: string | null = null,
  undo: UndoOf | null = null,
): PreviewRestoreFiles {
  Object.assign(state, createRewindState(), {
    phase: "loading",
    sessionId,
    turnId,
    userIndex,
    resend,
    undo,
  });
  return {
    type: "preview_restore_files",
    session_id: sessionId,
    turn_id: turnId,
    ...(undo !== null ? { undoes: undo.seq } : {}),
  };
}

/** Edit and resend's text that never went out, and the row it belongs to. */
export interface UnsentEdit {
  turnId: string;
  text: string;
}

/**
 * Close the dialog. Returns Edit and resend's text when it was not sent
 * (cancelled, refused, or the fork failed), so the row's edit box can take
 * it back instead of losing it.
 */
export function closeRewind(state: RewindState): UnsentEdit | null {
  const unsent =
    state.resend !== null && state.turnId !== null
      ? { turnId: state.turnId, text: state.resend }
      : null;
  Object.assign(state, createRewindState());
  return unsent;
}

/** The restore request for the preview on screen, or null when there is none. */
export function restoreRequest(state: RewindState): RestoreFiles | null {
  const preview = state.preview;
  if (state.phase !== "ready" || preview === null || !hasWork(state)) return null;
  const asks = new Set(tickable(preview).map((f) => f.path));
  state.phase = "restoring";
  return {
    type: "restore_files",
    session_id: preview.session_id,
    turn_id: preview.turn_id,
    plan_id: preview.plan_id,
    include_hand_edited: state.ticked.filter((path) => asks.has(path)),
    ...(state.gitTicked.length > 0 ? { git_state: [...state.gitTicked] } : {}),
    ...(state.undo !== null ? { undoes: state.undo.seq } : {}),
  };
}

/** Whether Restore would do anything, with the ticks as they are. */
export function hasWork(state: RewindState): boolean {
  return restoreCount(state) > 0 || state.gitTicked.length > 0;
}

export function toggleTicked(state: RewindState, path: string): void {
  setTicked(state, [path], !state.ticked.includes(path));
}

/** Tick or untick these files, as a whole folder of them. */
export function setTicked(state: RewindState, paths: readonly string[], on: boolean): void {
  const changed = new Set(paths);
  const others = state.ticked.filter((path) => !changed.has(path));
  state.ticked = on ? [...others, ...changed] : others;
}

export function toggleGit(state: RewindState, folder: string): void {
  state.gitTicked = state.gitTicked.includes(folder)
    ? state.gitTicked.filter((f) => f !== folder)
    : [...state.gitTicked, folder];
}

/** True for an error this dialog asked for, so no global notice repeats it. */
export function isRewindError(state: RewindState, event: DaemonEventUnion): boolean {
  if (event.type !== "error" || state.phase === "closed") return false;
  if (event.in_reply_to == null || !VERBS.has(event.in_reply_to)) return false;
  return event.session_id == null || event.session_id === state.sessionId;
}

/** Fold one daemon event into the dialog. */
export function reduceRewind(state: RewindState, event: DaemonEventUnion): RewindAction {
  if (isRewindError(state, event) && event.type === "error") {
    if (state.phase === "loading" || state.phase === "restoring") {
      state.phase = "error";
      state.error = event.message;
    }
    return null;
  }
  if (event.type === "files_restore_preview") {
    if (state.phase !== "loading" || !sameTurn(state, event)) return null;
    state.preview = event;
    // Taking back a restore that put a repository back takes that back too.
    const had = state.undo?.gitState ?? [];
    state.gitTicked = (event.git_state ?? []).map((g) => g.folder ?? "").filter((f) => had.includes(f));
    state.phase = "ready";
    return null;
  }
  if (event.type === "files_restored") {
    if (state.phase !== "restoring" || !sameTurn(state, event)) return null;
    state.result = event;
    state.phase = "done";
    return state.resend !== null ? "fork" : null;
  }
  return null;
}

function sameTurn(
  state: RewindState,
  event: { session_id: string; turn_id: string; undoes?: number | null },
): boolean {
  if ((event.undoes ?? null) !== (state.undo?.seq ?? null)) return false;
  return event.session_id === state.sessionId && event.turn_id === state.turnId;
}

/** The files a restore leaves as they are unless ticked. One that can't come back has no tick. */
function tickable(preview: FilesRestorePreview): RestoreFileEntry[] {
  return preview.files.filter((f) => f.hand_edited && f.lost == null);
}

/** How many files Restore would change, with the ticks as they are. */
export function restoreCount(state: RewindState): number {
  const files = state.preview?.files ?? [];
  const ticked = new Set(state.ticked);
  return files.filter((f) => f.lost == null && (!f.hand_edited || ticked.has(f.path))).length;
}

/** What the Restore button says it does. */
export function restoreLabel(state: RewindState): string {
  const n = restoreCount(state);
  const what = n === 0 && state.gitTicked.length > 0 ? "the git state" : files(n);
  return `Restore ${what}${state.resend !== null ? " and resend" : ""}`;
}

function files(n: number): string {
  return n === 1 ? "1 file" : `${n} files`;
}

/** One line for a finished restore. */
export function restoredSummary(result: FilesRestored): string {
  const parts: string[] = [];
  if (result.restored.length > 0) parts.push(`Put back ${files(result.restored.length)}`);
  if (result.removed.length > 0) parts.push(`removed ${files(result.removed.length)}`);
  if ((result.git_state ?? []).length > 0) parts.push(`${parts.length > 0 ? "put" : "Put"} back the git state`);
  let line = parts.length === 0 ? "Nothing was changed" : parts.join(", ");
  line += ".";
  if (result.left_alone.length > 0) {
    // The undo store also knows what other chats changed (TD-5585).
    const whose = result.undo_point == null ? " you changed by hand" : " that others changed";
    line += ` Left ${files(result.left_alone.length)}${whose} untouched.`;
  }
  if ((result.not_done ?? []).length > 0) line += ` ${notDone(result.not_done ?? [])}`;
  if (result.lfs_pointers.length > 0) {
    line += ` ${files(result.lfs_pointers.length)} came back as a git-lfs pointer; run git lfs checkout.`;
  }
  return line;
}
