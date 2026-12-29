// Tests for the rail's information architecture (TD-1712).
//
// The grouping rules are pure, so they are asserted here rather than through a
// rendered rail. The one that matters most is negative: a surface whose epic
// hasn't landed must never look clickable. That is exactly the kind of rule
// that reads fine in review and regresses silently, so it is pinned from two
// directions — the registry invariant here, the refusing dispatcher in
// sessions.test.ts.

import { describe, it, expect } from "vitest";
import { ICONS } from "./icons";
import {
	RAIL_FUNCTIONS,
	railFunctions,
	railSections,
	historyBadge,
	entryHint,
	accountRow,
	rowActions,
	archivedToggle,
	starredToggle,
	emptyRowsCopy,
	groupRowsByRecency,
	groupRowsForRail,
	RECENT_LIMIT,
	DELETE_CONFIRM,
	MOVE_HINT,
	attentionCount,
	attentionHint,
	needsAttention,
	railOrder,
	sessionIdAtSlot,
	stepSessionId,
} from "./rail";

// ── Recency groups ────────────────────────────────────────────────────────
//
// Built in local time on purpose: the rail's "Today" is the user's today,
// and the boundary that matters is local midnight, not UTC's.

describe("groupRowsByRecency", () => {
	const now = new Date(2026, 7, 14, 12, 0, 0).getTime(); // Aug 14, noon, local
	const at = (y: number, m: number, d: number, h = 9) => new Date(y, m, d, h).toISOString();
	const row = (id: string, updatedAt: string, starred = false) => ({ id, updatedAt, starred });

	it("buckets by local calendar day and keeps the incoming order inside a bucket", () => {
		const groups = groupRowsByRecency(
			[
				row("t1", at(2026, 7, 14, 11)),
				row("t2", at(2026, 7, 14, 0)),
				row("y1", at(2026, 7, 13, 23)),
				row("w1", at(2026, 7, 10)),
				row("e1", at(2026, 7, 1)),
			],
			now,
		);
		expect(groups.map((g) => g.id)).toEqual(["today", "yesterday", "week", "earlier"]);
		expect(groups[0].rows.map((r) => r.id)).toEqual(["t1", "t2"]);
		expect(groups[1].rows.map((r) => r.id)).toEqual(["y1"]);
	});

	it("labels the groups for the heading", () => {
		const labels = groupRowsByRecency(
			[row("a", at(2026, 7, 14)), row("b", at(2026, 7, 13)), row("c", at(2026, 7, 9)), row("d", at(2026, 6, 1))],
			now,
		).map((g) => g.label);
		expect(labels).toEqual(["Today", "Yesterday", "This week", "Earlier"]);
	});

	it("omits empty groups, so one day's sessions get one heading", () => {
		const groups = groupRowsByRecency([row("a", at(2026, 7, 14)), row("b", at(2026, 7, 14))], now);
		expect(groups.map((g) => g.id)).toEqual(["today"]);
	});

	it("holds starred rows in their own group at the top, whatever their date", () => {
		const groups = groupRowsByRecency(
			[row("s", at(2026, 6, 1), true), row("a", at(2026, 7, 14))],
			now,
		);
		expect(groups.map((g) => g.id)).toEqual(["starred", "today"]);
	});

	it("puts an unparseable timestamp under Earlier rather than dropping the row", () => {
		const groups = groupRowsByRecency([row("x", "not-a-date")], now);
		expect(groups.map((g) => g.id)).toEqual(["earlier"]);
		expect(groups[0].rows).toHaveLength(1);
	});

	it("treats a timestamp ahead of the clock as today", () => {
		const groups = groupRowsByRecency([row("f", at(2026, 7, 14, 18))], now);
		expect(groups.map((g) => g.id)).toEqual(["today"]);
	});

	it("returns nothing for no rows", () => {
		expect(groupRowsByRecency([], now)).toEqual([]);
	});
});

describe("rail sections", () => {
	it("groups function entries above session history", () => {
		const [first, second] = railSections(0);
		expect(first.id).toBe("functions");
		expect(second.id).toBe("history");
		expect(railSections(0)).toHaveLength(2);
	});

	it("puts Home, Projects, Artifacts, Scheduled and Code in the function group, in rail order", () => {
		const [functions] = railSections(3);
		expect(functions.entries.map((e) => e.id)).toEqual([
			"home",
			"projects",
			"artifacts",
			"scheduled",
			"code",
		]);
		expect(functions.entries.map((e) => e.label)).toEqual([
			"Home",
			"Projects",
			"Artifacts",
			"Scheduled",
			"Code",
		]);
	});

	it("heads the history section and leaves the function group unheaded", () => {
		const [functions, history] = railSections(1);
		expect(functions.heading).toBe(false);
		expect(history.heading).toBe(true);
		expect(history.label).toBe("History");
	});

	it("leaves the rows to the store — the history section carries no entries", () => {
		expect(railSections(5)[1].entries).toEqual([]);
	});

	it("badges the history count and shows nothing at zero", () => {
		expect(railSections(0)[1].badge).toBeNull();
		expect(railSections(1)[1].badge).toBe("1");
		expect(railSections(12)[1].badge).toBe("12");
	});

	it("only the history section badges", () => {
		expect(railSections(9)[0].badge).toBeNull();
	});
});

describe("historyBadge", () => {
	it("saturates rather than widening the rail", () => {
		expect(historyBadge(99)).toBe("99");
		expect(historyBadge(100)).toBe("99+");
		expect(historyBadge(4000)).toBe("99+");
	});

	it("treats a negative count as nothing to badge", () => {
		expect(historyBadge(-1)).toBeNull();
	});
});

// ── Never a dead click (AC 3) ─────────────────────────────────────────────

const entry = (id: string) => RAIL_FUNCTIONS.find((e) => e.id === id);

describe("surfaces that can't be clicked", () => {
	it("marks Scheduled ready so the rail can open it (TD-3805)", () => {
		expect(entry("scheduled")?.state).toBe("ready");
	});

	it("does not put Memory on the rail (TD-2601)", () => {
		const ids = railFunctions("home").map((e) => e.id);
		expect(ids).not.toContain("memory");
		expect(ids).toEqual(["home", "projects", "artifacts", "scheduled", "code"]);
		expect(railFunctions("home").every((e) => e.state !== "planned")).toBe(true);
	});

	it("marks Home current rather than a destination — the pane is already it", () => {
		expect(entry("home")?.state).toBe("current");
	});

	it("gives every planned entry a milestone note, and no other entry one", () => {
		for (const e of RAIL_FUNCTIONS) {
			if (e.state === "planned") expect(e.note).not.toBeNull();
			else expect(e.note).toBeNull();
		}
	});

	it("hints why each row can't be clicked, instead of looking broken", () => {
		const scheduled = entry("scheduled");
		const home = entry("home");
		expect(scheduled && entryHint(scheduled)).toBe("Scheduled");
		expect(home && entryHint(home)).toBe("Home — you are here");
	});

	it("hints a ready entry with its plain label", () => {
		const projects = entry("projects");
		expect(projects && entryHint(projects)).toBe("Projects");
		const artifacts = entry("artifacts");
		expect(artifacts?.state).toBe("ready");
		expect(artifacts && entryHint(artifacts)).toBe("Artifacts");
	});

	it("swaps current and ready when the window is on Projects (TD-2801)", () => {
		const entries = railFunctions("projects");
		expect(entries.find((e) => e.id === "projects")?.state).toBe("current");
		expect(entries.find((e) => e.id === "home")?.state).toBe("ready");
		expect(entries.find((e) => e.id === "artifacts")?.state).toBe("ready");
		expect(entries.find((e) => e.id === "scheduled")?.state).toBe("ready");
		expect(entryHint(entries.find((e) => e.id === "projects")!)).toBe("Projects — you are here");
		expect(entryHint(entries.find((e) => e.id === "home")!)).toBe("Home");
	});

	it("marks Artifacts current when that surface is showing (TD-3202)", () => {
		const entries = railFunctions("artifacts");
		expect(entries.find((e) => e.id === "artifacts")?.state).toBe("current");
		expect(entries.find((e) => e.id === "home")?.state).toBe("ready");
		expect(entries.find((e) => e.id === "projects")?.state).toBe("ready");
		expect(entries.find((e) => e.id === "scheduled")?.state).toBe("ready");
		expect(entryHint(entries.find((e) => e.id === "artifacts")!)).toBe(
			"Artifacts — you are here",
		);
	});

	it("marks Scheduled current when that surface is showing (TD-3805)", () => {
		const entries = railFunctions("scheduled");
		expect(entries.find((e) => e.id === "scheduled")?.state).toBe("current");
		expect(entries.find((e) => e.id === "home")?.state).toBe("ready");
		expect(entries.find((e) => e.id === "projects")?.state).toBe("ready");
		expect(entries.find((e) => e.id === "artifacts")?.state).toBe("ready");
		expect(entryHint(entries.find((e) => e.id === "scheduled")!)).toBe(
			"Scheduled — you are here",
		);
	});

	it("marks Code current when that surface is showing (TD-5440)", () => {
		const entries = railFunctions("code");
		expect(entries.find((e) => e.id === "code")?.state).toBe("current");
		expect(entries.find((e) => e.id === "home")?.state).toBe("ready");
		expect(entries.find((e) => e.id === "scheduled")?.state).toBe("ready");
		expect(entryHint(entries.find((e) => e.id === "code")!)).toBe("Code — you are here");
		expect(entry("code")?.state).toBe("ready");
	});

	it("names an icon the shared map actually has", () => {
		for (const e of RAIL_FUNCTIONS) expect(ICONS).toHaveProperty(e.icon);
	});
});

// ── Account anchor (AC 2) ─────────────────────────────────────────────────

describe("accountRow", () => {
	it("takes its label and initial from the daemon's active preset", () => {
		expect(accountRow("tst-default", true)).toEqual({
			initial: "T",
			label: "tst-default",
			note: "Key stored",
		});
	});

	it("says so when no preset is set, and leaves the avatar to the glyph", () => {
		const row = accountRow(null, false);
		expect(row.initial).toBeNull();
		expect(row.label).toBe("No provider");
	});

	it("reports key presence, never a key", () => {
		expect(accountRow("budget", false).note).toBe("No key");
		expect(accountRow("budget", true).note).toBe("Key stored");
		expect(accountRow("budget", false, { keyStoreLocked: true }).note).toBe("Key store locked");
		expect(accountRow("local", false, { keyStoreLocked: true, keyRequired: false }).note).toBe("No key needed");
	});

	it("skips punctuation when picking the initial", () => {
		expect(accountRow("-local", true).initial).toBe("L");
		expect(accountRow("...", true).initial).toBeNull();
	});

	it("shows the active model's label, not its key (TD-5172)", () => {
		const row = accountRow("my-model", true, { labels: { "my-model": "My model" } });
		expect(row).toEqual({ initial: "M", label: "My model", note: "Key stored" });
	});

	it("a model on this computer needs no key", () => {
		expect(accountRow("local", false, { keyRequired: false }).note).toBe("No key needed");
	});

	it("before any model is set up, says so", () => {
		expect(accountRow("", false, { hasModel: false })).toEqual({
			initial: null,
			label: "No model yet",
			note: "Add a model",
		});
	});
});
// ── Row lifecycle affordances (TD-1715) ──────────────────────────────────
//
// The grammar of the row menu, pinned here for the same reason the surface
// registry is: it is pure, and the rules that matter are about what is *not*
// offered.

describe("rowActions", () => {
	it("offers archive, move and delete on a live row", () => {
		const live = rowActions(false);
		expect(live.map((a) => a.id)).toEqual([
			"star",
			"rename",
			"schedule",
			"archive",
			"move",
			"open-window",
			"delete",
		]);
		expect(live.find((a) => a.id === "schedule")).toMatchObject({
			label: "Schedule this chat",
			danger: false,
			icon: "clock",
		});
	});

	it("swaps archive for unarchive on a filed row, never both", () => {
		const ids = rowActions(true).map((a) => a.id);
		expect(ids).toEqual([
			"star",
			"rename",
			"schedule",
			"unarchive",
			"move",
			"open-window",
			"delete",
		]);
		expect(ids).not.toContain("archive");
	});

	it("swaps star for unstar on a starred row, never both", () => {
		expect(rowActions(false, true).map((a) => a.id)).toEqual([
			"unstar",
			"rename",
			"schedule",
			"archive",
			"move",
			"open-window",
			"delete",
		]);
		expect(rowActions(false, false).map((a) => a.id)).not.toContain("unstar");
	});

	it("marks only delete destructive", () => {
		for (const archived of [false, true]) {
			const danger = rowActions(archived).filter((a) => a.danger).map((a) => a.id);
			expect(danger).toEqual(["delete"]);
		}
	});

	it("names an icon the shared map actually has", () => {
		for (const archived of [false, true]) {
			for (const a of rowActions(archived)) expect(ICONS).toHaveProperty(a.icon);
		}
	});

	it("gives every action hover copy that says what it costs", () => {
		for (const archived of [false, true]) {
			for (const a of rowActions(archived)) expect(a.hint.length).toBeGreaterThan(0);
		}
	});
});

describe("lifecycle copy", () => {
	// The backlog is explicit that Move must say the working context moves — a
	// session silently running against the wrong root is the failure this copy
	// exists to prevent.
	it("says plainly that moving changes the agent's working context", () => {
		expect(MOVE_HINT).toMatch(/working directory/i);
		expect(MOVE_HINT).toMatch(/boundary root/i);
		expect(MOVE_HINT).toMatch(/next turn/i);
	});

	it("delete's confirm names what is destroyed and offers archive instead", () => {
		expect(DELETE_CONFIRM).toMatch(/event log/i);
		expect(DELETE_CONFIRM).toMatch(/archive/i);
	});

	it("move's hint is the same sentence wherever Move is offered", () => {
		const move = rowActions(false).find((a) => a.id === "move");
		expect(move?.hint).toBe(MOVE_HINT);
	});
});

describe("archived shelf", () => {
	it("renames the history heading rather than adding a second section", () => {
		expect(railSections(2, false)[1].label).toBe("History");
		expect(railSections(2, true)[1].label).toBe("Archived");
		expect(railSections(2, true)).toHaveLength(2);
	});

	it("badges the archived shelf with its own count", () => {
		expect(railSections(0, true)[1].badge).toBeNull();
		expect(railSections(7, true)[1].badge).toBe("7");
	});

	it("labels the toggle with where the click goes, not where you are", () => {
		expect(archivedToggle(false).label).toBe("Archived");
		expect(archivedToggle(true).label).toBe("Sessions");
	});

	it("labels the starred filter with where the click goes", () => {
		expect(starredToggle(false).label).toBe("Starred");
		expect(starredToggle(true).label).toBe("All");
	});
});

describe("emptyRowsCopy", () => {
	it("tells an empty shelf apart from an empty filter", () => {
		expect(emptyRowsCopy(false, false, false)).toBe("No sessions yet");
		expect(emptyRowsCopy(true, false, false)).toBe("No archived sessions");
		expect(emptyRowsCopy(false, true, true)).toBe("No matching sessions");
		expect(emptyRowsCopy(true, true, true)).toBe("No matching sessions");
		expect(emptyRowsCopy(false, false, false, true)).toBe("No starred sessions");
	});

	it("does not claim a filter hid rows when the shelf itself is empty", () => {
		expect(emptyRowsCopy(true, true, false)).toBe("No archived sessions");
	});
});

// ── Attention and keyboard order (navigation round, 2026-09) ─────────────

describe("attention", () => {
	it("counts sessions parked on an approval, archived ones aside", () => {
		expect(attentionCount([])).toBe(0);
		expect(attentionCount([{ state: "running" }, { state: "idle" }])).toBe(0);
		expect(
			attentionCount([
				{ state: "awaiting_approval" },
				{ state: "running" },
				{ state: "awaiting_approval", archived: true },
				{ state: "awaiting_approval", archived: false },
			]),
		).toBe(2);
	});

	it("names the one state that needs the user", () => {
		expect(needsAttention("awaiting_approval")).toBe(true);
		expect(needsAttention("running")).toBe(false);
		expect(needsAttention("failed")).toBe(false);
	});

	it("reads as a sentence in the singular and the plural", () => {
		expect(attentionHint(1)).toBe("1 chat is waiting for you. Open it");
		expect(attentionHint(3)).toBe("3 chats are waiting for you. Open the first one");
	});
});

describe("keyboard order", () => {
	const groups = [
		{ rows: [{ sessionId: "s1" }] },
		{ rows: [{ sessionId: "t1" }, { sessionId: "t2" }] },
		{ rows: [{ sessionId: "e1" }] },
	];
	const order = railOrder(groups);

	it("flattens the groups in drawn order", () => {
		expect(order).toEqual(["s1", "t1", "t2", "e1"]);
		expect(railOrder([])).toEqual([]);
	});

	it("steps to the neighbour and stops at the ends", () => {
		expect(stepSessionId(order, "t1", 1)).toBe("t2");
		expect(stepSessionId(order, "t1", -1)).toBe("s1");
		expect(stepSessionId(order, "e1", 1)).toBeNull();
		expect(stepSessionId(order, "s1", -1)).toBeNull();
	});

	it("enters the list from the near end when nothing attached is shown", () => {
		expect(stepSessionId(order, null, 1)).toBe("s1");
		expect(stepSessionId(order, null, -1)).toBe("e1");
		expect(stepSessionId(order, "not-shown", 1)).toBe("s1");
		expect(stepSessionId([], null, 1)).toBeNull();
	});

	it("names a slot from the top, and nothing past the end", () => {
		expect(sessionIdAtSlot(order, 1)).toBe("s1");
		expect(sessionIdAtSlot(order, 4)).toBe("e1");
		expect(sessionIdAtSlot(order, 5)).toBeNull();
		expect(sessionIdAtSlot(order, 0)).toBeNull();
		expect(sessionIdAtSlot(order, 1.5)).toBeNull();
	});
});

describe("groupRowsForRail (Recent + Show all)", () => {
	const make = (n: number, starred = false) => ({
		sessionId: `s${n}`,
		updatedAt: `2026-12-0${Math.max(1, 9 - n)}T12:00:00Z`,
		starred,
	});

	it("shows Starred and only the latest Recent chats by default", () => {
		const rows = [make(0, true), ...Array.from({ length: 8 }, (_, i) => make(i + 1))];
		const res = groupRowsForRail(rows);
		expect(res.groups.map((g) => g.label)).toEqual(["Starred", "Recent"]);
		expect(res.groups[0].rows).toHaveLength(1);
		expect(res.groups[1].rows).toHaveLength(RECENT_LIMIT);
		expect(res.hiddenCount).toBe(8 - RECENT_LIMIT);
		expect(res.canCollapse).toBe(true);
	});

	it("keeps an older active session visible in Recent", () => {
		const rows = Array.from({ length: 8 }, (_, i) => make(i + 1));
		const res = groupRowsForRail(rows, { activeId: "s8" });
		expect(res.groups).toHaveLength(1);
		expect(res.groups[0].label).toBe("Recent");
		expect(res.groups[0].rows.map((r) => r.sessionId)).toContain("s8");
		expect(res.hiddenCount).toBe(8 - RECENT_LIMIT - 1);
	});

	it("expands into full recency groups when showAll or filtering is set", () => {
		const rows = Array.from({ length: 8 }, (_, i) => make(i + 1));
		const all = groupRowsForRail(rows, { showAll: true, nowMs: Date.parse("2026-12-09T18:00:00Z") });
		expect(all.hiddenCount).toBe(0);
		expect(all.canCollapse).toBe(true);
		expect(all.groups.reduce((n, g) => n + g.rows.length, 0)).toBe(8);

		const filtered = groupRowsForRail(rows, { filtering: true });
		expect(filtered.hiddenCount).toBe(0);
		expect(filtered.canCollapse).toBe(false);
	});
});
