// Rail information architecture (TD-1712).
//
// The rail's *layout grammar*, kept apart from the rail's data: which
// function surfaces sit above the session history, which of them their epic
// has actually landed, how the history section badges its count, and what the
// bottom-left account row reads. Pure and rune-free so every rule here is
// unit-testable without rendering a component.
//
// The registry is the single place that answers "can this row be clicked, and
// if not, why not?". Only a `ready` surface activates; the other two render
// non-interactive, and `activateRailFunction` (sessions.svelte.ts) refuses
// them at the store as well. Never a dead click, from either direction.

import type { IconName } from "./icons";

/** The function surfaces the rail offers above session history. */
export type RailSurface = "home" | "projects" | "artifacts" | "scheduled" | "code";

/** Why a row is, or isn't, a place to go.
 *
 * Three states, not a landed/unlanded boolean, because the two reasons a row
 * can't be clicked are different claims and must not read alike: `current` is
 * the surface the window already shows, `planned` is a surface whose epic
 * hasn't landed. Only `ready` navigates. */
export type RailEntryState = "current" | "ready" | "planned";

export interface RailEntry {
	id: RailSurface;
	label: string;
	icon: IconName;
	state: RailEntryState;
	/** Milestone a `planned` surface arrives in. Null for the other states. */
	note: string | null;
}

/** The function entries for a given current surface, in rail order.
 *
 * Home, Projects, Artifacts, Scheduled, and Code trade `current` / `ready`
 * so the rail is honest about which pane the window is showing (TD-2801 /
 * TD-3202 / TD-3805 / TD-5440). Memory is the project-home column, not a fifth
 * function row (TD-2601).
 */
export function railFunctions(current: RailSurface = "home"): RailEntry[] {
	return [
		{
			id: "home",
			label: "Home",
			icon: "home",
			state: current === "home" ? "current" : "ready",
			note: null,
		},
		{
			id: "projects",
			label: "Projects",
			icon: "folder",
			state: current === "projects" ? "current" : "ready",
			note: null,
		},
		{
			id: "artifacts",
			label: "Artifacts",
			icon: "box",
			state: current === "artifacts" ? "current" : "ready",
			note: null,
		},
		{
			id: "scheduled",
			label: "Scheduled",
			icon: "clock",
			state: current === "scheduled" ? "current" : "ready",
			note: null,
		},
		{
			id: "code",
			label: "Code",
			icon: "code",
			state: current === "code" ? "current" : "ready",
			note: null,
		},
	];
}

/** Snapshot of the home-surface registry. Prefer `railFunctions(current)`
 *  when the window's surface can move. */
export const RAIL_FUNCTIONS: readonly RailEntry[] = railFunctions("home");

export type RailSectionId = "functions" | "history";

export interface RailSection {
	id: RailSectionId;
	/** The group's accessible name; rendered visibly only when `heading`. */
	label: string;
	/** True when the group carries a visible heading. The function group reads
	 *  as chrome and carries none, matching the reference rail. */
	heading: boolean;
	/** Count badge beside the heading; null when there is nothing to badge. */
	badge: string | null;
	/** Function entries, in rail order. Empty for history — its rows come from
	 *  the store's `visibleRows()`, so the filter keeps one code path. */
	entries: readonly RailEntry[];
}

/** History's count badge: the number of rows on show, null when none.
 *
 * The count is what the section actually lists (post-filter), so the badge can
 * never disagree with the rows under it. Three digits would widen the rail, so
 * it saturates. */
export function historyBadge(count: number): string | null {
	if (count <= 0) return null;
	return count > 99 ? "99+" : String(count);
}

/** The rail top to bottom: function entries grouped above, session history
 *  sectioned below. `historyCount` is the number of rows the rail will list.
 *
 *  `archivedView` swaps the history section to the archived shelf rather than
 *  adding a second section: archived sessions are the same rows filed
 *  elsewhere, and two live lists in a 260px column would compete for the same
 *  scroll. The heading is the only thing that tells you which you are in, so
 *  it has to change (TD-1715). */
export function railSections(
	historyCount: number,
	archivedView = false,
	current: RailSurface = "home",
): RailSection[] {
	return [
		{
			id: "functions",
			label: "Surfaces",
			heading: false,
			badge: null,
			entries: railFunctions(current),
		},
		{
			id: "history",
			label: archivedView ? "Archived" : "History",
			heading: true,
			badge: historyBadge(historyCount),
			entries: [],
		},
	];
}

// ── Recency groups ────────────────────────────────────────────────────
//
// The history list reads by when, not by what: rows fall under Today,
// Yesterday, This week and Earlier, with starred rows held in their own
// group at the top (they are already sorted first). Pure so the day
// boundaries — the part that is easy to get wrong across midnight — are
// asserted without rendering the rail.

export type RailGroupId = "starred" | "recent" | "today" | "yesterday" | "week" | "earlier";

export interface RailRowGroup<T> {
	id: RailGroupId;
	label: string;
	rows: T[];
}

export const RECENT_LIMIT = 5;

const GROUP_LABELS: Record<RailGroupId, string> = {
	starred: "Starred",
	recent: "Recent",
	today: "Today",
	yesterday: "Yesterday",
	week: "This week",
	earlier: "Earlier",
};

const GROUP_ORDER: readonly RailGroupId[] = ["starred", "today", "yesterday", "week", "earlier"];

/** Bucket rows by the local calendar day of their `updatedAt`, keeping the
 *  incoming order inside each bucket. Empty buckets are omitted, so a list
 *  of only today's sessions renders one heading, not five. */
export function groupRowsByRecency<T extends { updatedAt: string; starred: boolean }>(
	rows: readonly T[],
	nowMs: number = Date.now(),
): RailRowGroup<T>[] {
	const startOfToday = new Date(nowMs);
	startOfToday.setHours(0, 0, 0, 0);
	// Walk back by calendar days, not by 24h multiples: across a DST change
	// a day is 23 or 25 hours long, and "yesterday" must still start at
	// midnight.
	const dayStart = (daysAgo: number): number => {
		const d = new Date(startOfToday);
		d.setDate(d.getDate() - daysAgo);
		return d.getTime();
	};
	const today = startOfToday.getTime();
	const yesterday = dayStart(1);
	const weekStart = dayStart(6);
	const buckets = new Map<RailGroupId, T[]>();
	for (const row of rows) {
		let id: RailGroupId;
		if (row.starred) {
			id = "starred";
		} else {
			const then = Date.parse(row.updatedAt);
			if (Number.isNaN(then)) id = "earlier";
			else if (then >= today) id = "today";
			else if (then >= yesterday) id = "yesterday";
			else if (then >= weekStart) id = "week";
			else id = "earlier";
		}
		const bucket = buckets.get(id);
		if (bucket === undefined) buckets.set(id, [row]);
		else bucket.push(row);
	}
	return GROUP_ORDER.filter((id) => buckets.has(id)).map((id) => ({
		id,
		label: GROUP_LABELS[id],
		rows: buckets.get(id) ?? [],
	}));
}

export interface RailDisplay<T> {
	groups: RailRowGroup<T>[];
	/** Number of older non-starred sessions hidden behind "Show all". */
	hiddenCount: number;
	/** True when there are enough non-starred sessions that Show all / Show fewer applies. */
	canCollapse: boolean;
}

/** Group sessions for the left rail: by default show Starred + a compact
 *  "Recent" section with only the latest few chats, and hide older chats
 *  behind a "Show all" toggle. Search, Archived, Starred-only, and expanded
 *  mode show every matching row grouped by recency. */
export function groupRowsForRail<
	T extends { sessionId: string; updatedAt: string; starred: boolean },
>(
	rows: readonly T[],
	options: {
		showAll?: boolean;
		activeId?: string | null;
		filtering?: boolean;
		archivedView?: boolean;
		starredOnly?: boolean;
		limit?: number;
		nowMs?: number;
	} = {},
): RailDisplay<T> {
	const limit = options.limit ?? RECENT_LIMIT;
	const starred = rows.filter((r) => r.starred);
	const nonStarred = rows.filter((r) => !r.starred);
	const canCollapse =
		!options.filtering &&
		!options.archivedView &&
		!options.starredOnly &&
		nonStarred.length > limit;

	if (options.showAll || options.filtering || options.archivedView || options.starredOnly) {
		return {
			groups: groupRowsByRecency(rows, options.nowMs),
			hiddenCount: 0,
			canCollapse,
		};
	}

	const groups: RailRowGroup<T>[] = [];
	if (starred.length > 0) {
		groups.push({ id: "starred", label: GROUP_LABELS.starred, rows: starred });
	}
	if (nonStarred.length > 0) {
		const recent = nonStarred.slice(0, limit);
		if (
			options.activeId &&
			!recent.some((r) => r.sessionId === options.activeId)
		) {
			const active = nonStarred.find((r) => r.sessionId === options.activeId);
			if (active !== undefined) recent.push(active);
		}
		groups.push({ id: "recent", label: GROUP_LABELS.recent, rows: recent });
		return {
			groups,
			hiddenCount: Math.max(0, nonStarred.length - recent.length),
			canCollapse,
		};
	}
	return { groups, hiddenCount: 0, canCollapse: false };
}

// ── Row lifecycle actions (TD-1715) ────────────────────────────────────

export type RailRowActionId =
	| "star"
	| "unstar"
	| "rename"
	| "schedule"
	| "archive"
	| "unarchive"
	| "move"
	| "open-window"
	| "close-worktree"
	| "delete";

export interface RailRowAction {
	id: RailRowActionId;
	label: string;
	icon: IconName;
	/** Irreversible: rendered in the danger tone and confirmed before firing. */
	danger: boolean;
	/** Hover/assistive text — says what the action costs, not what it is. */
	hint: string;
}

/** Copy for Move, stated wherever Move is offered.
 *
 *  The backlog is explicit that this must say so plainly: reassigning the
 *  workspace moves the agent's working context, not just a label in a list. */
export const MOVE_HINT =
	"Reassign this session to another project. The agent's working directory " +
	"and boundary root change on the next turn; the conversation moves with it.";

/** Copy for Delete's confirm step.
 *
 *  Names exactly what is destroyed and what is not, because "delete" in a
 *  session list could plausibly mean either. */
export const DELETE_CONFIRM =
	"Delete this session and its event log? The conversation can't be " +
	"recovered. Archive instead to hide it and keep it.";

/** Added to Delete's confirm for a session in a worktree (TD-5126). */
export const DELETE_WORKTREE_NOTE =
	"Its worktree is removed if unchanged; one with changes stays on disk on its branch.";

/** The actions a row offers, given whether it is filed away.
 *
 *  Archive and Unarchive are one slot, never both: a row is in exactly one of
 *  the two shelves, so offering the other is offering a no-op. Whether Delete
 *  and Move can actually run is the daemon's call — it alone knows if a turn
 *  is in flight — so they are always offered and the refusal comes back typed
 *  (§6: the UI never derives truth it wasn't given).
 *
 *  A row on another computer (`remote`, TD-5015) drops Move and Schedule:
 *  both name this computer's projects and scheduler, and the hub never
 *  forwards them. Open in terminal is never a row action; its other entry
 *  points gate on the same id. */
export function rowActions(
	archived: boolean,
	starred = false,
	remote = false,
	worktree = false,
): RailRowAction[] {
	const all = allRowActions(archived, starred);
	// TD-5126: only a row working in its own worktree can close one, and
	// only on this computer (a merge writes this computer's checkout). Its
	// worktree belongs to its folder, so it moves only once that is closed.
	let shown = all;
	if (worktree) {
		shown = all.filter((a) => a.id !== "move");
		if (!remote) shown.splice(shown.findIndex((a) => a.id === "delete"), 0, CLOSE_WORKTREE_ACTION);
	}
	return remote ? shown.filter((a) => a.id !== "move" && a.id !== "schedule") : shown;
}

/** The row action that closes a session's worktree (TD-5126). */
export const CLOSE_WORKTREE_ACTION: RailRowAction = {
	id: "close-worktree",
	label: "Close worktree…",
	icon: "branch",
	danger: false,
	hint:
		"Leave this session's git worktree. Unchanged, it is removed; with changes, " +
		"you choose to keep it, merge it back, or remove it. The chat then works in the main checkout.",
};

/** Copy for the close step's three choices (TD-5126). */
export const CLOSE_WORKTREE_HINTS = {
	keep: "Leave the worktree folder and its branch on disk.",
	merge: "Commit its changes on the branch and merge the branch into the main checkout.",
	remove: "Delete the worktree and its branch, changes included.",
} as const;

function allRowActions(archived: boolean, starred: boolean): RailRowAction[] {
	return [
		starred
			? {
					id: "unstar",
					label: "Unstar",
					icon: "star",
					danger: false,
					hint: "Remove this session from the top of the list.",
				}
			: {
					id: "star",
					label: "Star",
					icon: "star",
					danger: false,
					hint: "Keep this session at the top of the list.",
				},
		{
			id: "rename",
			label: "Rename",
			icon: "pencil",
			danger: false,
			hint: "Change the name in the list. Empty restores the automatic title.",
		},
		{
			id: "schedule",
			label: "Schedule this chat",
			icon: "clock",
			danger: false,
			hint:
				"Open Scheduled with this chat's workspace, model, and first message. " +
				"Nothing is saved until you create the job.",
		},
		archived
			? {
					id: "unarchive",
					label: "Unarchive",
					icon: "archive",
					danger: false,
					hint: "Restore this session to the session list.",
				}
			: {
					id: "archive",
					label: "Archive",
					icon: "archive",
					danger: false,
					hint: "Hide this session from the list. Keeps everything, cancels nothing.",
				},
		{ id: "move", label: "Move to project", icon: "folder", danger: false, hint: MOVE_HINT },
		{
			id: "open-window",
			label: "Open in new window",
			icon: "layers",
			danger: false,
			hint: "Open this session in a separate window. One daemon serves both.",
		},
		{
			id: "delete",
			label: "Delete",
			icon: "trash",
			danger: true,
			hint: "Delete this session and its event log. Can't be undone.",
		},
	];
}

/** The shelf toggle's label and assistive text: it names where the click
 *  goes, never where you already are. */
export function archivedToggle(archivedView: boolean): { label: string; hint: string } {
	return archivedView
		? { label: "Sessions", hint: "Back to the session list" }
		: { label: "Archived", hint: "Show archived sessions" };
}

export function starredToggle(starredOnly: boolean): { label: string; hint: string } {
	return starredOnly
		? { label: "All", hint: "Show every session on this shelf" }
		: { label: "Starred", hint: "Show starred sessions only" };
}

/** Empty-state copy per shelf and filter — four different situations that
 *  must not share one sentence. */
export function emptyRowsCopy(
	archivedView: boolean,
	filtered: boolean,
	anyRows: boolean,
	starredOnly = false,
): string {
	if (filtered && anyRows) return "No matching sessions";
	if (starredOnly) return "No starred sessions";
	if (archivedView) return "No archived sessions";
	return "No sessions yet";
}

/** Hover/assistive text for a function entry: each non-clickable row says why
 *  it isn't, rather than looking like it failed. */
export function entryHint(entry: RailEntry): string {
	if (entry.state === "current") return `${entry.label} — you are here`;
	if (entry.state === "planned") return `${entry.label} — arrives in ${entry.note}`;
	return entry.label;
}

export interface AccountRow {
	/** Uppercase initial for the avatar slot; null when there's no label to
	 *  take one from, and the row falls back to the person glyph. */
	initial: string | null;
	label: string;
	/** Key *presence* from the daemon's setup_state — never the key (§2.2). */
	note: string;
}

/** The bottom-left account row: who the app is running as.
 *
 * TST Desk has no accounts (§2) — the identity is the active model preset
 * and whether a key is stored, both of them daemon truth from `setup_state`.
 * TD-5172: the row shows the preset's configured `label` (what the picker
 * calls it), falling back to the raw key verbatim when none is set;
 * capitalizing a key would invent a name the config never used. */
export function accountRow(
	activePreset: string | null,
	hasApiKey: boolean,
	options: {
		labels?: Readonly<Record<string, string>>;
		keyRequired?: boolean;
		hasModel?: boolean;
	} = {},
): AccountRow {
	const { labels = {}, keyRequired = true, hasModel = true } = options;
	if (!hasModel || activePreset === "") {
		return { initial: null, label: "No model yet", note: "Add a model" };
	}
	const label = activePreset === null ? "No provider" : (labels[activePreset] ?? activePreset);
	const first = activePreset === null ? null : (label.match(/[a-z0-9]/i)?.[0] ?? null);
	return {
		initial: first === null ? null : first.toUpperCase(),
		label,
		note: hasApiKey ? "Key stored" : keyRequired ? "No key" : "No key needed",
	};
}

// ── Attention (navigation round, 2026-09) ─────────────────────────────────
//
// One session state needs the user rather than the daemon: parked on an
// approval. The rail counts those across the workspace so a wait in a
// session you are not looking at is visible from any other, and from the
// collapsed strip. Archived rows are left out — a filed session's wait is
// not on the shelf you are working from.

export const ATTENTION_STATE = "awaiting_approval";

export function needsAttention(state: string): boolean {
	return state === ATTENTION_STATE;
}

export function attentionCount(rows: readonly { state: string; archived?: boolean }[]): number {
	let n = 0;
	for (const row of rows) {
		if (row.archived !== true && needsAttention(row.state)) n += 1;
	}
	return n;
}

/** Hover copy for the count: how many, and what they wait on. */
export function attentionHint(count: number): string {
	return count === 1
		? "1 session is waiting for your approval"
		: `${count} sessions are waiting for your approval`;
}

// ── Keyboard order (navigation round, 2026-09) ────────────────────────────
//
// ⌘⌥↑ / ⌘⌥↓ and ⌘1…⌘9 walk the rail in the order it is drawn: starred
// first, then newest to oldest (groupRowsByRecency), on whatever shelf and
// filter the rail is showing. Pure over the grouped rows so the shell owns
// no rail geometry.

/** The rail's rows flattened into the order the eye reads them. */
export function railOrder<T extends { sessionId: string }>(
	groups: readonly { rows: readonly T[] }[],
): string[] {
	return groups.flatMap((g) => g.rows.map((r) => r.sessionId));
}

/** The id one step from `currentId`, stopping at the ends. From nowhere —
 *  no attached session, or one the rail is not showing — the first row
 *  going down and the last going up. Null when there is nowhere to go. */
export function stepSessionId(
	order: readonly string[],
	currentId: string | null,
	delta: -1 | 1,
): string | null {
	if (order.length === 0) return null;
	const at = currentId === null ? -1 : order.indexOf(currentId);
	if (at < 0) return delta > 0 ? order[0] : order[order.length - 1];
	const next = at + delta;
	if (next < 0 || next >= order.length) return null;
	return order[next];
}

/** The id in 1-based `slot`, or null past the end of the list. */
export function sessionIdAtSlot(order: readonly string[], slot: number): string | null {
	if (!Number.isInteger(slot) || slot < 1 || slot > order.length) return null;
	return order[slot - 1];
}
