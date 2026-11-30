// @vitest-environment jsdom
//
// TD-5423: the Audit view lists a child's tool calls, decisions and model
// calls under the delegate or workflow call that started them, shut by
// default with a count, the run and the call named in the row's detail.

import { afterEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import AuditRowItem from "./components/AuditRowItem.svelte";
import { nestAuditRows } from "./audit";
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
	row(id, ts, { worker_id: run, parent_call_id: parent, tool_call_id: `${parent}/x${id}`, ...extra });

// Newest first, as the daemon pages them. Two turns both used call_0 for a
// delegate; each run goes under its own.
const ROWS: AuditRow[] = [
	row(9, 900, { tool: "fs_list" }),
	row(8, 800, { tool: "delegate", tool_call_id: "call_0" }),
	child(7, 790, "run-b", "call_0"),
	child(6, 780, "run-b", "call_0", { kind: "model_call", tool: null, tool_call_id: null }),
	row(5, 500, { tool: "delegate", tool_call_id: "call_0" }),
	child(4, 490, "run-a", "call_0"),
	child(3, 480, "run-a", "call_0", { kind: "decision", tool: null, tool_call_id: null }),
	child(2, 100, "run-z", "call_gone"),
];

describe("nestAuditRows (TD-5423)", () => {
	it("puts each run under its delegate call, nearest in time, and keeps the rest in place", () => {
		const groups = nestAuditRows(ROWS);
		expect(groups.map((g) => g.row.id)).toEqual([9, 8, 5, 2]);
		expect(groups[1].workers.map((r) => r.id)).toEqual([7, 6]);
		expect(groups[2].workers.map((r) => r.id)).toEqual([4, 3]);
		// Its call is not loaded (a later page): it stays a row of its own.
		expect(groups[3].workers).toEqual([]);
	});

	it("puts a background worker's rows under a call that ended before them", () => {
		const groups = nestAuditRows([
			child(3, 300, "run-c", "call_bg"),
			row(1, 100, { tool: "delegate", tool_call_id: "call_bg" }),
		]);
		expect(groups.map((g) => g.row.id)).toEqual([1]);
		expect(groups[0].workers.map((r) => r.id)).toEqual([3]);
	});

	it("never nests a run under a call of another tool with the same id", () => {
		// A background worker from a delegate call_0, then the parent's own
		// fs_read, also call_0, that ended in the middle of the run.
		const groups = nestAuditRows([
			child(5, 500, "run-bg", "call_0"),
			row(4, 300, { tool: "fs_read", tool_call_id: "call_0" }),
			child(3, 200, "run-bg", "call_0"),
			row(1, 100, { tool: "delegate", tool_call_id: "call_0" }),
		]);
		expect(groups.map((g) => g.row.id)).toEqual([4, 1]);
		expect(groups[0].workers).toEqual([]);
		expect(groups[1].workers.map((r) => r.id)).toEqual([5, 3]);
	});

	it("keeps a run on its own when its id's only call is not a delegate or workflow", () => {
		const groups = nestAuditRows([
			child(2, 200, "run-bg", "call_0"),
			row(1, 100, { tool: "fs_read", tool_call_id: "call_0" }),
		]);
		expect(groups.map((g) => g.row.id)).toEqual([2, 1]);
		expect(groups.every((g) => g.workers.length === 0)).toBe(true);
	});

	it("nests a workflow's tasks and checkers under the workflow call", () => {
		const groups = nestAuditRows([
			child(3, 300, "run-check", "call_wf"),
			child(2, 200, "run-task", "call_wf"),
			row(1, 400, { tool: "workflow", tool_call_id: "call_wf" }),
		]);
		expect(groups.map((g) => g.row.id)).toEqual([1]);
		expect(groups[0].workers.map((r) => r.id)).toEqual([3, 2]);
	});

	it("keeps a whole run under the delegate it began under, though a later one shares the id", () => {
		// Review round 2: background delegate A (call_0) starts run A; the
		// next reply's background delegate B is call_0 too, and run A's
		// later rows come after B started. Nearest in time moved run A to B.
		const groups = nestAuditRows([
			child(8, 600, "run-a", "call_0"),
			child(7, 450, "run-b", "call_0"),
			child(6, 400, "run-a", "call_0"),
			child(5, 350, "run-b", "call_0", { kind: "model_call", tool: null, tool_call_id: null }),
			row(4, 300, { tool: "delegate", tool_call_id: "call_0" }),
			child(3, 200, "run-a", "call_0"),
			row(1, 100, { tool: "delegate", tool_call_id: "call_0" }),
		]);
		expect(groups.map((g) => g.row.id)).toEqual([4, 1]);
		expect(groups[0].workers.map((r) => r.id)).toEqual([7, 5]);
		expect(groups[1].workers.map((r) => r.id)).toEqual([8, 6, 3]);
	});

	it("keeps a background run whole beside a later delegate that waited on its own run", () => {
		// Delegate B (call_0) waited on its child, so its row is written
		// last; run A began under the earlier background delegate A.
		const groups = nestAuditRows([
			row(9, 700, { tool: "delegate", tool_call_id: "call_0" }),
			child(8, 600, "run-a", "call_0"),
			child(7, 450, "run-b", "call_0"),
			child(6, 350, "run-b", "call_0"),
			child(3, 200, "run-a", "call_0"),
			row(1, 100, { tool: "delegate", tool_call_id: "call_0" }),
		]);
		expect(groups.map((g) => g.row.id)).toEqual([9, 1]);
		expect(groups[0].workers.map((r) => r.id)).toEqual([7, 6]);
		expect(groups[1].workers.map((r) => r.id)).toEqual([8, 3]);
	});

	it("never nests across sessions or files", () => {
		const groups = nestAuditRows([
			child(2, 90, "run-d", "call_0", { session_id: "s2" }),
			row(1, 100, { tool: "delegate", tool_call_id: "call_0" }),
		]);
		expect(groups.map((g) => g.row.id)).toEqual([2, 1]);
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
