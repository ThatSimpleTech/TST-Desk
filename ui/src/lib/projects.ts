// Pure helpers for the project list and project home (TD-2801 / TD-2807).
//
// The rail's Projects surface is a list of known workspaces and a home
// per folder: name, New chat, recents filtered to that path. Recents
// are session_list rows for this folder, newest first. Pin persistence
// is TD-2806; this module only names the list.

export interface ProjectSession {
	sessionId: string;
	workspacePath: string;
	archived: boolean;
	updatedAt: string;
}

/** Recents on a project home: this folder, newest first.
 *
 *  Archived rows stay off the default list. Pass ``archived: true``
 *  when the Archived filter is on (same bit as the rail).
 */
export function projectSessions<T extends ProjectSession>(
	rows: readonly T[],
	workspacePath: string,
	opts: { archived?: boolean } = {},
): T[] {
	const wantArchived = opts.archived === true;
	return rows
		.filter((r) => r.workspacePath === workspacePath && r.archived === wantArchived)
		.slice()
		.sort((a, b) => (a.updatedAt < b.updatedAt ? 1 : a.updatedAt > b.updatedAt ? -1 : 0));
}

/** Empty-state copy for the project list. */
export function projectListEmptyCopy(): string {
	return "Open a folder from the title bar to start a project.";
}

/** What there is to do without a folder (TD-5567, Modern and Retro): it names
 *  no place in the window, for the button stands under it. A phone cannot
 *  choose a folder, the computer it is paired with can. */
export function firstFolderCopy(at: "home" | "projects", onComputer: boolean): string {
	const open = onComputer ? "Open a folder" : "Open a folder in TST Desk on your computer";
	return at === "home" ? `${open}, and the work starts there.` : `${open}, and it becomes your first project.`;
}

/** Empty-state copy for a project home with no chats on this shelf. */
export function projectRecentsEmptyCopy(archived = false): string {
	return archived ? "No archived chats in this project." : "No chats in this project yet.";
}

export interface ProjectEntry {
	path: string;
	lastSeen?: string;
}

/** Pinned workspaces first. Paths not in recents still appear. */
export function pinnedProjects<T extends ProjectEntry>(
	entries: readonly T[],
	pinnedPaths: readonly string[],
): ProjectEntry[] {
	const byPath = new Map(entries.map((e) => [e.path, e]));
	return pinnedPaths.map((path) => byPath.get(path) ?? { path });
}

/** Known workspaces that are not pinned — Recents. */
export function unpinnedRecents<T extends ProjectEntry>(
	entries: readonly T[],
	pinnedPaths: readonly string[],
): T[] {
	const pinned = new Set(pinnedPaths);
	return entries.filter((e) => !pinned.has(e.path));
}
