// @vitest-environment jsdom
//
// TD-5423: the Audit view lists a child's tool calls, decisions and model
// calls under the delegate or workflow call whose own row names their run
// (`spawned_runs`), shut by default with a count, the run and the call named
// in the row's detail.

import { afterEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import AuditRowItem from "./components/AuditRowItem.svelte";
import { nestAuditRows, type AuditGroup } from "./audit";
import type { AuditRow } from "./protocol";

function row(id: number, ts: number, extra: Partial<AuditRow> = {}): AuditRow {
	return {
		source: "audit.db",
		kind: "tool_call",
		id,
		ts,
		session_id: "s1",
		tool: "fs_read",
		decision_class: "A",
		decision: "success",
		allowed_by: null,
		approval_outcome: null,
		approver_kind: null,
		approver: null,
		approval_ts: null,
		tool_call_id: `c${id}`,
		summary: "fs_read (success)",
		detail: {},
		...extra,
	};
}

const child = (id: number, ts: number, run: string, parent: string, extra: Partial<AuditRow> = {}) =>
	row(id, ts, { worker_id: run, parent_call_id: parent, tool_call_id: `${run}/x${id}`, ...extra });

/** A delegate or workflow call's own row, naming the runs it started (round 3). */
const starter = (id: number, ts: number, callId: string, runs: string[], tool = "delegate") =>
	row(id, ts, { tool, tool_call_id: callId, spawned_runs: runs.join(" ") });

const ids = (groups: AuditGroup[]) => groups.map((g) => g.row.id);

// Newest first, as the daemon pages them. Two turns both used call_0 for a
// delegate; each run goes under the call whose row names it.
const ROWS: AuditRow[] = [
	row(9, 900, { tool: "fs_list" }),
	starter(8, 800, "call_0", ["run-b"]),
	child(7, 790, "run-b", "call_0"),
	child(6, 780, "run-b", "call_0", { kind: "model_call", tool: null, tool_call_id: null }),
	starter(5, 500, "call_0", ["run-a"]),
	child(4, 490, "run-a", "call_0"),
	child(3, 480, "run-a", "call_0", { kind: "decision", tool: null, tool_call_id: null }),
	child(2, 100, "run-z", "call_gone"),
];

describe("nestAuditRows (TD-5423)", () => {
	it("puts each run under the call whose row names it, and keeps the rest in place", () => {
		const groups = nestAuditRows(ROWS);
		expect(ids(groups)).toEqual([9, 8, 5, 2]);
		expect(ids(groups[1].workers)).toEqual([7, 6]);
		expect(ids(groups[2].workers)).toEqual([4, 3]);
		// Its call is not loaded (a later page): it stays a row of its own.
		expect(groups[3].workers).toEqual([]);
	});

	it("never swaps two background runs whose delegates were both call_0", () => {
		// Review round 3: each delegate ended before either run's first row.
		// Guessing from time put run A under B and run B under A.
		const groups = nestAuditRows([
			child(6, 310, "run-b", "call_0"),
			child(5, 300, "run-a", "call_0"),
			child(4, 210, "run-b", "call_0"),
			child(3, 200, "run-a", "call_0"),
			starter(2, 110, "call_0", ["run-b"]),
			starter(1, 100, "call_0", ["run-a"]),
		]);
		expect(ids(groups)).toEqual([2, 1]);
		expect(ids(groups[0].workers)).toEqual([6, 4]);
		expect(ids(groups[1].workers)).toEqual([5, 3]);
	});

	it("keeps a run whose call's row is filtered out on its own, not under another call_0", () => {
		// Review round 3: delegate A's row is not on this page; delegate B,
		// also call_0, is. Run A stays where it is.
		const groups = nestAuditRows([
			child(5, 300, "run-a", "call_0"),
			starter(4, 110, "call_0", ["run-b"]),
			child(3, 200, "run-a", "call_0"),
		]);
		expect(ids(groups)).toEqual([5, 4, 3]);
		expect(groups.every((g) => g.workers.length === 0)).toBe(true);
	});

	it("keeps a run on its own when no row names it, whatever shares its call's id", () => {
		const groups = nestAuditRows([
			child(3, 200, "run-bg", "call_0"),
			row(2, 150, { tool: "fs_read", tool_call_id: "call_0" }),
			row(1, 100, { tool: "delegate", tool_call_id: "call_0" }),
		]);
		expect(ids(groups)).toEqual([3, 2, 1]);
		expect(groups.every((g) => g.workers.length === 0)).toBe(true);
	});

	it("nests a workflow's tasks and checkers under the workflow call", () => {
		const groups = nestAuditRows([
			starter(4, 400, "call_wf", ["run-task", "run-check"], "workflow"),
			child(3, 300, "run-check", "call_wf"),
			child(2, 200, "run-task", "call_wf"),
		]);
		expect(ids(groups)).toEqual([4]);
		expect(ids(groups[0].workers)).toEqual([3, 2]);
	});

	it("nests a worker's own delegate's run under that worker's call", () => {
		const groups = nestAuditRows([
			starter(5, 500, "call_0", ["run-a"]),
			child(4, 400, "run-a", "call_0", { tool: "delegate", spawned_runs: "run-n" }),
			child(3, 300, "run-n", "run-a/x4"),
			child(2, 200, "run-a", "call_0"),
		]);
		expect(ids(groups)).toEqual([5]);
		expect(ids(groups[0].workers)).toEqual([4, 2]);
		expect(ids(groups[0].workers[0].workers)).toEqual([3]);
	});

	it("never nests across sessions or files", () => {
		const groups = nestAuditRows([
			child(3, 90, "run-d", "call_0", { session_id: "s2" }),
			child(2, 95, "run-d", "call_0", { source: "audit.db.damaged-20260101T000000Z" }),
			starter(1, 100, "call_0", ["run-d"]),
		]);
		expect(ids(groups)).toEqual([3, 2, 1]);
	});

	it("never drops the rows of an edited file whose runs name each other", () => {
		const groups = nestAuditRows([
			child(2, 200, "run-b", "call_0", { spawned_runs: "run-a" }),
			child(1, 100, "run-a", "call_0", { spawned_runs: "run-b" }),
		]);
		const all = (g: AuditGroup[]): number[] => g.flatMap((x) => [x.row.id, ...all(x.workers)]);
		expect(all(groups).sort()).toEqual([1, 2]);
	});
});

describe("AuditRowItem with workers (TD-5423)", () => {
	let component: ReturnType<typeof mount> | null = null;

	afterEach(() => {
		if (component !== null) unmount(component);
		component = null;
		document.body.innerHTML = "";
	});

	it("is shut by default, says how many, and opens them indented", () => {
		const [group] = nestAuditRows(ROWS.slice(1, 4));
		component = mount(AuditRowItem, { target: document.body, props: group });
		flushSync();
		const toggle = document.querySelector<HTMLButtonElement>(".workers-toggle");
		expect(toggle?.textContent).toBe("Show 2 worker rows");
		expect(document.querySelector(".workers")).toBeNull();
		toggle?.click();
		flushSync();
		const nested = document.querySelectorAll(".workers > li");
		expect(nested).toHaveLength(2);
		// A worker row names its run and the call that started it.
		nested[0].querySelector<HTMLButtonElement>(".line")?.click();
		flushSync();
		const detail = nested[0].querySelector(".detail")?.textContent ?? "";
		expect(detail).toContain("run-b");
		expect(detail).toContain("call_0");
	});
});
