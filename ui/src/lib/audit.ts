// Audit view helpers (TD-5421): labels and local-day conversions. Pure, so
// the store and the components share them and tests need no DOM.

import type { AuditChainCheck, AuditKind, AuditRow } from "./protocol";
import { startsWorkers } from "./worker-calls";

export const AUDIT_KIND_LABEL: Record<AuditKind, string> = {
	tool_call: "Tool call",
	approval: "Approval",
	decision: "Decision",
	judgment: "Judgment",
	hook_run: "Hook run",
	network_egress: "Network",
	model_call: "Model call",
};

export const AUDIT_KINDS = Object.keys(AUDIT_KIND_LABEL) as AuditKind[];

export const CHAIN_LABEL: Record<AuditChainCheck["status"], string> = {
	ok: "Chain intact",
	broken: "Chain broken",
	unsigned: "Rows unsigned",
	unchecked: "Not checked",
};

/** Each approver kind the daemon records (TD-5421), as the view names it. */
export const APPROVER_KIND_LABEL: Record<string, string> = {
	window: "Window",
	os_notification: "OS notification",
	cli: "CLI",
	phone: "Phone",
	paired_computer: "Paired computer",
	remote_token: "Remote token",
	tst_desk: "TST Desk",
};

/** Each recorded approval outcome, as the view names it. */
export const APPROVAL_OUTCOME_LABEL: Record<string, string> = {
	approved: "Approved",
	denied: "Denied",
	always_allowed: "Always allowed",
	skip_all: "Approvals skipped",
	stopped: "Stopped",
	timed_out: "Timed out",
};

/** Who decided: the device kind, then its name when the record has one. An
 *  unknown kind is shown as sent, never guessed. */
export function approverText(row: Pick<AuditRow, "approver_kind" | "approver">): string {
	if (row.approver_kind === null) return "";
	const kind = APPROVER_KIND_LABEL[row.approver_kind] ?? row.approver_kind;
	return row.approver ? `${kind} ${row.approver}` : kind;
}

/** A row's approval in one line ("Approved · Phone Pixel"); "" when it has none. */
export function approvalText(row: Pick<AuditRow, "approval_outcome" | "approver_kind" | "approver">): string {
	if (row.approval_outcome === null) return "";
	const outcome = APPROVAL_OUTCOME_LABEL[row.approval_outcome] ?? row.approval_outcome;
	const who = approverText(row);
	return who ? `${outcome} · ${who}` : outcome;
}

/**
 * Local midnight of a `YYYY-MM-DD` date input, in Unix seconds; null when empty or bad.
 * A year under 1000 is one still being typed (`0002` on the way to `2026`); `Date`
 * would read it as 1902, so it is not a date yet (review round 4).
 */
export function dayStart(value: string): number | null {
	const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
	if (!m || Number(m[1]) < 1000) return null;
	const when = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
	return Number.isNaN(when.getTime()) ? null : when.getTime() / 1000;
}

/** Local midnight after a `YYYY-MM-DD` date: the exclusive end of "to" that day. */
export function dayEnd(value: string): number | null {
	const start = dayStart(value);
	if (start === null) return null;
	const when = new Date(start * 1000);
	when.setDate(when.getDate() + 1);
	return when.getTime() / 1000;
}

function pad(n: number): string {
	return String(n).padStart(2, "0");
}

/** The local `YYYY-MM-DD` a Unix time falls on; "" for none. */
export function dayOf(ts: number | null | undefined): string {
	if (ts === null || ts === undefined) return "";
	const d = new Date(ts * 1000);
	if (Number.isNaN(d.getTime())) return "";
	return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** The last day an exclusive end (`dayEnd`) covers, for the "to" input; "" for none. */
export function lastDayOf(until: number | null | undefined): string {
	return until === null || until === undefined ? "" : dayOf(until - 1);
}

/** A Unix time as a local `YYYY-MM-DD HH:MM:SS`. */
export function formatAuditTime(ts: number): string {
	const d = new Date(ts * 1000);
	return (
		`${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
		`${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
	);
}

/** An Audit view row and, for a delegate or workflow call, its workers' rows (TD-5423). */
export interface AuditGroup {
	row: AuditRow;
	workers: AuditRow[];
}

function callKey(row: AuditRow, callId: string): string {
	return `${row.source}\u0000${row.session_id}\u0000${callId}`;
}

/** A worker run's rows, and the span they were written in. */
interface Run {
	rows: AuditRow[];
	first: number;
	last: number;
}

/**
 * The call a run goes under, from `calls` (oldest first, one id in one
 * session and file). A row's time is when its call ended, so a call ended
 * at or before the run's first row surely began before it: the latest such
 * call takes it (a background delegate returns as its worker starts). Else
 * a call ending at or after the run's last row, which a call waiting on its
 * child does: the earliest. A `delegate` call starts one run, so one already
 * `taken` is passed over; a `workflow` call starts one per task and checker.
 */
function parentCall(run: Run, calls: readonly AuditRow[], taken: ReadonlySet<AuditRow>): AuditRow | null {
	const free = calls.filter((c) => c.tool !== "delegate" || !taken.has(c));
	const before = free.filter((c) => c.ts <= run.first);
	if (before.length > 0) return before[before.length - 1];
	return free.find((c) => c.ts >= run.last) ?? null;
}

/**
 * The rows as the view lists them: a child's tool calls, decisions and model
 * calls (TD-5423) under the delegate or workflow call that started them, in
 * the order they came; every other row where it was. Call ids repeat across
 * turns (`call_0`), so the parent is chosen once per run (one `worker_id`),
 * runs taken in the order they began (see `parentCall`), and the whole run
 * goes with it: a run is never split, never moved under a call that began
 * after it, and never under another tool's call. A run with no such call
 * (its call is on a later page) stays where it was until it is loaded.
 */
export function nestAuditRows(rows: readonly AuditRow[]): AuditGroup[] {
	const calls = new Map<string, AuditRow[]>();
	for (const row of rows) {
		if (row.kind !== "tool_call" || row.worker_id || row.tool_call_id === null) continue;
		// Only a call that starts workers: an fs_read sharing the id never adopts a run.
		if (!startsWorkers(row.tool)) continue;
		const key = callKey(row, row.tool_call_id);
		calls.set(key, [...(calls.get(key) ?? []), row]);
	}
	const runs = new Map<string, AuditRow[]>();
	for (const row of rows) {
		if (!row.worker_id || !row.parent_call_id) continue;
		const key = `${callKey(row, row.parent_call_id)}\u0000${row.worker_id}`;
		runs.set(key, [...(runs.get(key) ?? []), row]);
	}
	const ordered: Run[] = [...runs.values()]
		.map((run) => {
			const times = run.map((r) => r.ts);
			return { rows: run, first: Math.min(...times), last: Math.max(...times) };
		})
		.sort((a, b) => a.first - b.first);
	const parentOf = new Map<AuditRow, AuditRow>();
	const taken = new Set<AuditRow>();
	for (const run of ordered) {
		const head = run.rows[0];
		const candidates = [...(calls.get(callKey(head, head.parent_call_id as string)) ?? [])];
		const parent = parentCall(run, candidates.sort((a, b) => a.ts - b.ts), taken);
		if (parent === null) continue;
		taken.add(parent);
		for (const row of run.rows) parentOf.set(row, parent);
	}
	const groups: AuditGroup[] = [];
	const byParent = new Map<AuditRow, AuditGroup>();
	for (const row of rows) {
		if (parentOf.has(row)) continue;
		const group = { row, workers: [] };
		groups.push(group);
		byParent.set(row, group);
	}
	for (const row of rows) {
		const parent = parentOf.get(row);
		if (parent !== undefined) byParent.get(parent)?.workers.push(row);
	}
	return groups;
}
