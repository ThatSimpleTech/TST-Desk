// Audit view helpers (TD-5421): labels and local-day conversions. Pure, so
// the store and the components share them and tests need no DOM.

import type { AuditChainCheck, AuditKind } from "./protocol";

export const AUDIT_KIND_LABEL: Record<AuditKind, string> = {
	tool_call: "Tool call",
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

/** Local midnight of a `YYYY-MM-DD` date input, in Unix seconds; null when empty or bad. */
export function dayStart(value: string): number | null {
	const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
	if (!m) return null;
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
