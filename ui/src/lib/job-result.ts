// What stands below the card at a job's end (TD-5601): the file that holds the
// result, with Open, and how many files changed.
//
// Pure helpers. The engine chose the file; here is what a person reads of it,
// and what a press does where this window stands. On the computer that has the
// file it opens there. A phone, a browser or the window of another computer
// gets a copy first, by the store that also fetches what the agent sends.

import type { ChangedFile, ResultFile, TurnChanges, TurnComplete } from "./protocol";
import { reveal } from "./reveal";
import {
  ANDROID_OLD_TEXT,
  actionLabel,
  desktopOpenable,
  fileActions,
  fileKind,
  statusLine,
  type FileAction,
  type Platform,
  type SentFileRef,
  type StatusView,
} from "./sent-files";

/** What a turn left, as its ending has it. */
export interface LeftBehind {
  /** The file that holds the result: the first of those the engine names. */
  result: string | null;
  /** How many files changed; 0 also when nobody can tell. */
  changed: number;
  files: ChangedFile[];
  /** The message, for the request behind "4 files changed". */
  turnId: string | null;
}

/** What *event* names, or null when there is nothing to show. */
export function leftBehind(
  event: Pick<TurnComplete, "result" | "changed" | "changed_count" | "turn_id">,
): LeftBehind | null {
  const result = event.result?.[0] ?? null;
  const changed = event.turn_id ? (event.changed_count ?? 0) : 0;
  if (result === null && changed === 0) return null;
  return { result, changed, files: event.changed ?? [], turnId: event.turn_id ?? null };
}

/** A path on one line, with every sign that hides or turns text made visible. */
export function shownPath(path: string): string {
  return reveal(path).replace(/\s+/g, " ");
}

export function resultName(path: string): string {
  return shownPath(path.slice(path.lastIndexOf("/") + 1));
}

export function filesChanged(count: number): string {
  return count === 1 ? "1 file changed" : `${count} files changed`;
}

// ── Open ───────────────────────────────────────────────────────────────

/** Where the window stands: `here` is the computer that has the file. */
export interface Place {
  platform: Platform;
  here: boolean;
}

/** A press asks the engine first (`ask`), shows the file's folder, or runs one
 *  of the download's own actions. */
export type ResultPress = "ask" | "folder" | FileAction;

export interface ResultButton {
  label: string;
  press: ResultPress;
}

export interface ResultRow {
  button: ResultButton | null;
  /** What stands below: how the copy is coming, or why there is no button. */
  note: string | null;
}

/** The press that asks. A browser only saves a file, and so does another computer's window
 *  one that it doesn't open. */
function ask(name: string, place: Place): ResultButton {
  const opens = place.here || place.platform === "android" || (place.platform === "desktop" && desktopOpenable(name));
  return { label: opens ? "Open" : "Download", press: "ask" };
}

const NOT_HERE = "This is a program for the computer. Open it there.";
/** Phases in which the copy is on its way, or stopped on it. */
const SHOWS: ReadonlySet<StatusView["phase"]> = new Set(["queued", "downloading", "paused", "verifying", "saved"]);

/** What a person sees beside and below the name of *path*. *copy* is what came
 *  of an earlier press in a window that needs one. */
export function resultRow(
  path: string,
  place: Place,
  copy: { file: SentFileRef; view: StatusView & { reveal?: boolean } } | null,
): ResultRow {
  const name = path.slice(path.lastIndexOf("/") + 1);
  const program = !desktopOpenable(name) && ["program", "apk"].includes(fileKind(name, ""));
  if (place.here && program) return { button: { label: actionLabel("reveal"), press: "folder" }, note: null };
  const open = ask(name, place);
  if (place.here) return { button: open, note: null };
  if (place.platform === "android-old") return { button: null, note: ANDROID_OLD_TEXT };
  // A phone runs no script and no program of a computer, whatever its text says.
  if (place.platform === "android" && fileKind(name, "") === "program") return { button: null, note: NOT_HERE };
  if (copy === null) return { button: open, note: null };
  const { file, view } = copy;
  const note = SHOWS.has(view.phase) ? statusLine(file, view, place.platform) : view.note;
  const { primary } = fileActions(place.platform, fileKind(file.name, file.mime), view.phase, {
    openable: desktopOpenable(file.name),
    reveal: view.reveal === true,
  });
  if (primary === "cancel" || primary === "resume" || primary === "reveal") {
    return { button: { label: actionLabel(primary), press: primary }, note };
  }
  // Anything else asks again: the file may be another one by now.
  const waits = view.phase === "verifying" || view.phase === "checking";
  return { button: waits ? null : open, note };
}

/** What a copy that has come is for. */
export function afterCopy(file: SentFileRef, platform: Platform): FileAction {
  if (platform === "android") return fileKind(file.name, file.mime) === "apk" ? "download-install" : "download-open";
  return platform === "desktop" && desktopOpenable(file.name) ? "download-open" : "download";
}

/** A page whose pictures, styles or scripts lie beside it, on the computer. */
export function partNote(answer: Pick<ResultFile, "whole">): string | null {
  return answer.whole ? null : "On the computer it opens with its pictures and styles.";
}

// ── "4 files changed" ──────────────────────────────────────────────────

const CHANGE: Record<ChangedFile["change"], string> = { added: "New", changed: "Changed", removed: "Deleted" };

const UNSEEN: Record<NonNullable<ChangedFile["unseen"]>, string> = {
  keys: "It may hold keys, so only its name is shown.",
  text: "It is not text, so it can't be shown here.",
  big: "It is too big to show here.",
  gone: "TST Desk no longer has a copy of how it was.",
};

/** What the list says of one file. */
export function changeNote(file: ChangedFile): string {
  const parts = [`${CHANGE[file.change] ?? file.change}.`];
  if (file.also) parts.push("Somebody else changed it too.");
  if (file.by === "running") parts.push("A program this chat started still runs and may change it again.");
  if (file.unseen) parts.push(UNSEEN[file.unseen] ?? "");
  return parts.join(" ").trim();
}

export interface ChangeGroup {
  id: "own" | "other_chat" | "hand" | "unsure";
  title: string | null;
  files: ChangedFile[];
}

const TITLES: Record<ChangeGroup["id"], string | null> = {
  own: null,
  other_chat: "Another chat changed these",
  hand: "Changed by hand",
  unsure: "Not certain who changed these",
};

/** The files by whose change they are, this chat's first. */
export function changeGroups(files: TurnChanges["files"]): ChangeGroup[] {
  const of = (file: ChangedFile): ChangeGroup["id"] =>
    file.by === undefined || file.by === "this" || file.by === "running" ? "own" : file.by;
  return (["own", "other_chat", "hand", "unsure"] as const)
    .map((id) => ({ id, title: TITLES[id], files: files.filter((file) => of(file) === id) }))
    .filter((group) => group.files.length > 0);
}
