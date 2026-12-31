// "Open" and "4 files changed" at a job's end (TD-5601): the reactive store.
//
// Thin wiring over job-result.ts. A press asks the engine, which opens nothing
// but what an ending of the chat named; the answer opens the file here, or
// fetches a copy through the store that also fetches what the agent sends. A
// refusal the row asked for stands on the row and is claimed, so no toast
// repeats it while the row's chat is in view (TD-5611).

import { isBridged } from "./bridged-id";
import { chat } from "./chat-store.svelte.js";
import { onConnectionState, onDaemonEvent, sendToDaemon } from "./connection-status.svelte.js";
import { downloadPlatform, runAction } from "./downloads.svelte.js";
import { claimInline } from "./inline-errors";
import { afterCopy, partNote, type LeftBehind, type Place } from "./job-result";
import { openSessionPath } from "./open-file";
import { projects } from "./projects.svelte.js";
import type { ChangedFile, DaemonEventUnion, ResultFile, TurnChanges } from "./protocol";
import { sentFileFromEvent, type SentFileRef } from "./sent-files";

const NOT_SENT = "Not connected to TST Desk. Try again when it reconnects.";

/** One result's row. Plain data, so the row can render it as is. */
export interface Opening {
  asking: boolean;
  /** The folder was asked for, not the file. */
  folder: boolean;
  /** Why it did not open, or what the copy is missing. */
  note: string | null;
  file: SentFileRef | null;
}

export const openings: Record<string, Opening> = $state({});

/** The dialog behind "4 files changed". */
export interface ChangesView {
  open: boolean;
  sessionId: string;
  turnId: string;
  count: number;
  /** The names the ending has already, until the engine answers. */
  files: ChangedFile[];
  diff: string;
  cut: boolean;
  loading: boolean;
  error: string | null;
}

export const changes: ChangesView = $state({
  open: false,
  sessionId: "",
  turnId: "",
  count: 0,
  files: [],
  diff: "",
  cut: false,
  loading: false,
  error: null,
});

export function openingKey(sessionId: string, path: string): string {
  return `${sessionId}|${path}`;
}

/** Whether this window is on the computer that has the chat's files. */
export function placeOf(sessionId: string): Place {
  const platform = downloadPlatform();
  return { platform, here: platform === "desktop" && !isBridged(sessionId) };
}

let started = false;

/** Follow daemon events for the window's life. Returns the unsubscribe. */
export function startJobResults(): () => void {
  if (started) return () => {};
  started = true;
  const offs = [
    onDaemonEvent(handle),
    onConnectionState((state) => {
      if (state !== "connected") lost();
    }),
  ];
  return () => {
    started = false;
    for (const off of offs) off();
  };
}

/** Ask for the result *path* of the open chat, or for the folder it lies in. */
export function askForResult(path: string, folder = false): void {
  const sessionId = chat.sessionId;
  if (sessionId === null) return;
  const key = openingKey(sessionId, path);
  if (openings[key]?.asking) return;
  const send = !placeOf(sessionId).here;
  const sent = sendToDaemon({ type: "open_result", session_id: sessionId, path, ...(send && { send }) });
  openings[key] = { asking: sent, folder, note: sent ? null : NOT_SENT, file: openings[key]?.file ?? null };
}

/** Show the files that the turn changed. */
export function showChanges(left: LeftBehind): void {
  const sessionId = chat.sessionId;
  if (sessionId === null || left.turnId === null) return;
  const sent = sendToDaemon({ type: "show_turn_changes", session_id: sessionId, turn_id: left.turnId });
  Object.assign(changes, {
    open: true,
    sessionId,
    turnId: left.turnId,
    count: left.changed,
    files: left.files,
    diff: "",
    cut: false,
    loading: sent,
    error: sent ? null : NOT_SENT,
  } satisfies ChangesView);
}

export function closeChanges(): void {
  changes.open = false;
}

function handle(event: DaemonEventUnion): void {
  if (event.type === "result_file") opened(event);
  else if (event.type === "turn_changes") shown(event);
  else if (event.type === "error") refused(event);
}

function opened(event: ResultFile): void {
  const row = openings[openingKey(event.session_id, event.path)];
  if (!row?.asking) return;
  row.asking = false;
  if (event.full_path !== null) {
    const slash = event.full_path.replaceAll("\\", "/").lastIndexOf("/");
    const place = row.folder ? event.full_path.slice(0, Math.max(slash, 1)) : event.full_path;
    void openSessionPath(event.session_id, place);
    return;
  }
  const file = event.file === null ? null : sentFileFromEvent(event.file, event.session_id);
  if (file === null) return;
  row.file = file;
  row.note = partNote(event);
  void runAction(file, afterCopy(file, downloadPlatform()));
}

function shown(event: TurnChanges): void {
  if (!changes.open || event.session_id !== changes.sessionId || event.turn_id !== changes.turnId) return;
  Object.assign(changes, { files: event.files, diff: event.diff, cut: event.diff_truncated, loading: false });
}

function refused(event: Extract<DaemonEventUnion, { type: "error" }>): void {
  const sessionId = event.session_id ?? "";
  if (event.in_reply_to === "show_turn_changes" && changes.loading && sessionId === changes.sessionId) {
    if (changes.open) claimInline(event);
    Object.assign(changes, { loading: false, error: event.message });
    return;
  }
  if (event.in_reply_to !== "open_result") return;
  // A hub that can't reach the chat's computer names no file: then it is the one asked for.
  const named = openings[openingKey(sessionId, event.files?.[0] ?? "")];
  const row =
    named ?? Object.entries(openings).find(([key, one]) => one.asking && key.startsWith(`${sessionId}|`))?.[1];
  if (!row?.asking) return;
  if (projects.surface === "home" && sessionId === chat.sessionId) claimInline(event);
  row.asking = false;
  row.file = null;
  row.note = event.message;
}

/** No answer comes any more to what went out on the old connection. */
function lost(): void {
  for (const row of Object.values(openings)) {
    if (!row.asking) continue;
    row.asking = false;
    row.note = NOT_SENT;
  }
  if (changes.loading) Object.assign(changes, { loading: false, error: NOT_SENT });
}
