// What the "Restore files to here" dialog says (TD-5585): whose change each
// file is, what can't come back and why, and what the undo doesn't know.
//
// The engine's words are few and fixed (undo_store.py, undo_view.py); a word
// this window doesn't know is shown as it came.

import type { FilesRestorePreview, RestoreFileEntry, RestoreGitState, RestoreLeftOut } from "./protocol";

/** Above this many files the dialog shows folders, each to be opened. */
export const FOLDERS_ABOVE = 200;

export type GroupId = "own" | "other_chat" | "hand" | "unsure" | "lost";

export interface RestoreGroup {
  id: GroupId;
  title: string;
  /** What Restore does with the group, or null when the rows say it. */
  note: string | null;
  /** The person ticks these one by one; `own` goes back by itself. */
  ticks: boolean;
  files: RestoreFileEntry[];
}

/** Of the chat's own kept points, or of its file edits in git (an older message). */
export function coversProject(preview: Pick<FilesRestorePreview, "covers">): boolean {
  return preview.covers === "project";
}

function groupOf(file: RestoreFileEntry): GroupId {
  if (file.lost != null) return "lost";
  if (!file.hand_edited) return "own";
  if (file.by === "other_chat" || file.by === "unsure") return file.by;
  return "hand";
}

const LEFT = "Left as they are unless ticked. Ticking one throws those changes away too.";

const TITLES: Record<GroupId, { title: string; note: string | null }> = {
  own: { title: "Changed while this chat worked", note: null },
  other_chat: { title: "Another chat changed these", note: LEFT },
  hand: { title: "Changed by hand", note: LEFT },
  unsure: { title: "Not certain who changed these", note: LEFT },
  lost: { title: "These can't be put back", note: null },
};

/** The preview's files by whose change they are. A group with no file is left out. */
export function restoreGroups(preview: Pick<FilesRestorePreview, "covers" | "files">): RestoreGroup[] {
  const ids: GroupId[] = ["own", "other_chat", "hand", "unsure", "lost"];
  return ids
    .map((id) => ({
      id,
      ...TITLES[id],
      ...(id === "own" && !coversProject(preview) ? { title: "Edited by the agent" } : {}),
      ticks: id !== "own" && id !== "lost",
      files: preview.files.filter((file) => groupOf(file) === id),
    }))
    .filter((group) => group.files.length > 0);
}

const LOST: Record<string, string> = {
  read: "it could not be read when it was kept",
  room: "there was no room to keep it",
  lost: "it was written over before its copy was done",
  gone: "what was kept of it is damaged or gone",
  tool: "a tool makes it again",
};

/** What restoring does to one file. *titleOf* names a chat by its id on its own computer. */
export function fileNote(file: RestoreFileEntry, titleOf: (id: string) => string | null): string {
  if (file.lost != null) return sentence(`Stays as it is: ${LOST[file.lost] ?? file.lost}`);
  const parts = [change(file)];
  if (file.keeps_others) parts.push("What others changed in it stays");
  if (file.by === "running") parts.push("A program this chat started still runs and may change it again");
  const names = (file.chats ?? []).map(titleOf).filter((name) => name !== null);
  if (names.length > 0) parts.push(`By ${names.map((name) => `“${name}”`).join(", ")}`);
  if (file.name_only) parts.push("It may hold keys, so only its name is shown");
  return parts.map(sentence).join(" ");
}

function change(file: RestoreFileEntry): string {
  const agents = file.by == null || (file.by === "this" && !file.by_command);
  const what = file.kind === "folder" ? "folder" : file.kind === "link" ? "link" : "file";
  if (file.change === "delete") return agents ? "Delete (the agent made it)" : `Delete (a new ${what})`;
  if (file.change === "recreate") return agents ? "Bring back (the agent deleted it)" : "Bring back (it was deleted)";
  if (file.kind === "folder") return "Give the folder its rights back";
  return agents ? "Undo the agent's changes" : "Undo the changes";
}

function sentence(text: string): string {
  return text.endsWith(".") ? text : `${text}.`;
}

/** The first few names, and how many more there are. */
export function someOf(names: readonly string[], shown = 6): string {
  const rest = names.length - shown;
  return rest > 0 ? `${names.slice(0, shown).join(", ")} and ${rest} more` : names.join(", ");
}

const NOT_COVERED: Record<string, (names: string) => string> = {
  tool: (names) => `Folders that a tool makes again stay as they are: ${names}.`,
  own: (names) => `TST Desk's own files stay as they are: ${names}.`,
  read: (names) => `These can't be read, so nothing is known of them: ${names}.`,
  room: (names) => `Git's history could not be kept for: ${names}.`,
  link: () => "The project's folder is a link now, so nothing is known of what lies behind it.",
  slow: () =>
    "This folder took too long to look through, so what some commands changed in it isn't known. The agent's own file edits are.",
};

/** One line for each reason why something is not in the list. */
export function notCovered(left: readonly RestoreLeftOut[]): string[] {
  const byWhy = new Map<string, string[]>();
  for (const { path, why } of left) byWhy.set(why, [...(byWhy.get(why) ?? []), path]);
  return [...byWhy].map(([why, paths]) => (NOT_COVERED[why] ?? ((names) => `Not known: ${names} (${why}).`))(someOf(paths)));
}

const NOT_DONE: Record<string, string> = {
  in_use: "another program has it open",
  changed: "it changed in the meantime",
  gone: "what was kept of it is damaged or gone",
  read: "its folder can't be read",
  room: "there is no room on the disk",
};

/** What was asked for and stayed as it was, with why. */
export function notDone(left: readonly RestoreLeftOut[]): string {
  const said = left.map(({ path, why }) => `${path} (${NOT_DONE[why] ?? why})`);
  return `Could not put back: ${someOf(said)}.`;
}

function commits(n: number): string {
  return n === 1 ? "1 commit" : `${n} commits`;
}

const GIT_BY: Record<NonNullable<RestoreGitState["by"]>, string> = {
  this: "",
  running: "",
  other_chat: " Another chat had a part in it.",
  hand: " Something else than this chat had a part in it.",
  unsure: " It is not certain who had a part in it.",
};

/** The tick for a repository whose own state differs, not only the files in it. */
export function gitLabel(state: RestoreGitState): string {
  const parts: string[] = [];
  if (state.branch !== state.branch_now) {
    parts.push(state.branch === null ? "no branch" : `branch ${state.branch}`);
  }
  if ((state.commits ?? 0) > 0) parts.push(`without ${commits(state.commits ?? 0)} made since`);
  if ((state.commits_back ?? 0) > 0) parts.push(`with ${commits(state.commits_back ?? 0)} that went away`);
  if (parts.length === 0) parts.push("what is staged, tags, stashes");
  const whose = state.folder ? `the git state of ${state.folder}` : "the project's git state";
  return `Also put back ${whose} (${parts.join(", ")}).${GIT_BY[state.by ?? "this"]}`;
}

export interface FolderOfFiles {
  /** "" for the files that lie in the project's own folder. */
  name: string;
  files: RestoreFileEntry[];
}

/** The files by the folder at the project's top that they lie in, largest first. */
export function byFolder(files: readonly RestoreFileEntry[]): FolderOfFiles[] {
  const found = new Map<string, RestoreFileEntry[]>();
  for (const file of files) {
    const slash = file.path.indexOf("/");
    const name = slash < 0 ? (file.kind === "folder" ? file.path : "") : file.path.slice(0, slash);
    const held = found.get(name);
    if (held === undefined) found.set(name, [file]);
    else held.push(file);
  }
  return [...found].map(([name, inside]) => ({ name, files: inside })).sort((a, b) => b.files.length - a.files.length);
}
