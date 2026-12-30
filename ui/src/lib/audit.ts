// Audit view helpers (TD-5421): labels and local-day conversions. Pure, so
// the store and the components share them and tests need no DOM.

import type { AuditChainCheck, AuditKind, AuditRow } from "./protocol";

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
	telegram: "Telegram",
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

/** An Audit view row and, for a delegate or workflow call, its workers' rows (TD-5423),
 *  each with the rows of any run it started in turn. */
export interface AuditGroup {
	row: AuditRow;
	workers: AuditGroup[];
}

/** The runs a `delegate` or `workflow` call's own row says it started. */
function spawnedRuns(row: AuditRow): string[] {
	return (row.spawned_runs ?? "").split(" ").filter((id) => id !== "");
}

/** Whether following `parentOf` up from `row` comes back to it (an edited file). */
function loops(row: AuditRow, parentOf: ReadonlyMap<AuditRow, AuditRow>): boolean {
	const seen = new Set<AuditRow>([row]);
	for (let up = parentOf.get(row); up !== undefined; up = parentOf.get(up)) {
		if (seen.has(up)) return true;
		seen.add(up);
	}
	return false;
}

/**
 * The rows as the view lists them: a child's tool calls, decisions and model
 * calls (TD-5423) under the call whose own row names its run in
 * `spawned_runs`, in the order they came; every other row where it was. The
 * daemon wrote that link when the run started, so nothing is guessed from
 * call ids, which repeat (`call_0`), or from times. Runs are told apart by
 * session and file as well as `worker_id`. A run whose call's row is not on
 * the page (filtered out, on a later page, or not written yet) stays where it
 * was, never under another call.
 */
export function nestAuditRows(rows: readonly AuditRow[]): AuditGroup[] {
	const runKey = (row: AuditRow, run: string): string =>
		`${row.source}\u0000${row.session_id}\u0000${run}`;
	const starter = new Map<string, AuditRow>();
	for (const row of rows) {
		if (row.kind !== "tool_call") continue;
		for (const run of spawnedRuns(row)) starter.set(runKey(row, run), row);
	}
	const parentOf = new Map<AuditRow, AuditRow>();
	for (const row of rows) {
		if (!row.worker_id) continue;
		const parent = starter.get(runKey(row, row.worker_id));
		if (parent !== undefined) parentOf.set(row, parent);
	}
	for (const row of rows) if (loops(row, parentOf)) parentOf.delete(row);
	const groups = new Map<AuditRow, AuditGroup>(rows.map((row) => [row, { row, workers: [] }]));
	const top: AuditGroup[] = [];
	for (const row of rows) {
		const group = groups.get(row) as AuditGroup;
		const parent = parentOf.get(row);
		if (parent === undefined) top.push(group);
		else groups.get(parent)?.workers.push(group);
	}
	return top;
}
