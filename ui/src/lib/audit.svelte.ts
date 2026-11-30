// Audit view store (TD-5421): Settings → Audit.
//
// Holds what the daemon sent: the rows read so far, the cursor for the
// next page, the hash chain check (first page only), and the last export.
// Filters live here too, so a reload asks for the same view. Nothing is
// computed from rows the window saw live: the audit log is the answer.
//
// Wiring mirrors the usage store: listens on the connection fan-out and
// sends only via sendToDaemon. get_audit_rows and export_audit are
// loopback-only; a window attached from elsewhere gets `loopback_only`,
// shown as "only on the computer itself".

import { onEvent, sendToDaemon } from "./connection-status.svelte.js";
import type {
	AuditChainCheck,
	AuditFilters,
	AuditRow,
	DaemonEventUnion,
} from "./protocol";

export const AUDIT_PAGE_SIZE = 100;

export type AuditStatus = "idle" | "loading" | "ready" | "computer_only" | "error";

/** What the last export produced, for the confirmation line. */
export interface AuditExportResult {
	format: "jsonl" | "csv";
	path: string;
	rows: number;
	chain: AuditChainCheck;
}

function emptyFilters(): AuditFilters {
	return {
		kinds: [],
		session_id: null,
		tool: null,
		decision_class: null,
		decision: null,
		approver: null,
		since: null,
		until: null,
	};
}

export const audit = $state({
	status: "idle" as AuditStatus,
	filters: emptyFilters(),
	rows: [] as AuditRow[],
	chain: null as AuditChainCheck | null,
	sources: [] as string[],
	nextCursor: null as string | null,
	/** The cursor of the page in flight; null while the first page loads. */
	pending: undefined as string | null | undefined,
	exporting: false,
	lastExport: null as AuditExportResult | null,
	error: null as string | null,
});

/** A reload asked while a page was in flight: that page is stale on arrival. */
let reloadQueued = false;
let started = false;

/** Register the reducer once. Returns the unsubscribe for tests. */
export function startAudit(): () => void {
	if (started) return () => {};
	started = true;
	const off = onEvent(reduce);
	return () => {
		started = false;
		off();
	};
}

/** Reset for tests. */
export function resetAudit(): void {
	audit.status = "idle";
	audit.filters = emptyFilters();
	audit.rows = [];
	audit.chain = null;
	audit.sources = [];
	audit.nextCursor = null;
	audit.pending = undefined;
	audit.exporting = false;
	audit.lastExport = null;
	audit.error = null;
	reloadQueued = false;
}

/** The filters as sent: empty text means "any". */
export function wireFilters(filters: AuditFilters): AuditFilters {
	const text = (v: string | null | undefined): string | null => {
		const t = (v ?? "").trim();
		return t === "" ? null : t;
	};
	return {
		kinds: [...(filters.kinds ?? [])],
		session_id: text(filters.session_id),
		tool: text(filters.tool),
		decision_class: filters.decision_class ?? null,
		decision: text(filters.decision),
		approver: text(filters.approver),
		since: filters.since ?? null,
		until: filters.until ?? null,
	};
}

function ask(cursor: string | null): void {
	audit.pending = cursor;
	audit.error = null;
	const sent = sendToDaemon({
		type: "get_audit_rows",
		filters: wireFilters(audit.filters),
		cursor,
		page_size: AUDIT_PAGE_SIZE,
	});
	if (!sent) {
		audit.pending = undefined;
		audit.status = "error";
		audit.error = "No connection to the daemon.";
	}
}

/** Load the first page for the current filters. */
export function loadAudit(): void {
	if (audit.pending !== undefined) {
		// The page in flight answers the old filters: ask again when it lands.
		reloadQueued = true;
		return;
	}
	audit.status = "loading";
	ask(null);
}

/** Ask for the next page; nothing when there is none or one is in flight. */
export function loadMoreAudit(): void {
	if (audit.pending !== undefined || audit.nextCursor === null) return;
	ask(audit.nextCursor);
}

/** Change filters and reload from the first page. */
export function setAuditFilters(next: Partial<AuditFilters>): void {
	audit.filters = { ...audit.filters, ...next };
	loadAudit();
}

export function clearAuditFilters(): void {
	audit.filters = emptyFilters();
	loadAudit();
}

/** Export every row the filters match, with the chain check in the header. */
export function exportAudit(format: "jsonl" | "csv"): void {
	if (audit.exporting) return;
	audit.exporting = true;
	audit.error = null;
	audit.lastExport = null;
	if (!sendToDaemon({ type: "export_audit", format, filters: wireFilters(audit.filters) })) {
		audit.exporting = false;
		audit.error = "No connection to the daemon.";
	}
}

function reduce(event: DaemonEventUnion): void {
	if (event.type === "audit_rows") {
		if (audit.pending === undefined || event.cursor !== audit.pending) return;
		audit.pending = undefined;
		if (reloadQueued) {
			reloadQueued = false;
			loadAudit();
			return;
		}
		audit.rows = event.cursor === null ? event.rows : [...audit.rows, ...event.rows];
		if (event.cursor === null) {
			audit.chain = event.chain;
			audit.sources = event.sources;
		}
		audit.nextCursor = event.next_cursor;
		audit.status = "ready";
		return;
	}
	if (event.type === "audit_exported") {
		audit.exporting = false;
		audit.lastExport = {
			format: event.format,
			path: event.path,
			rows: event.rows,
			chain: event.chain,
		};
		return;
	}
	if (event.type !== "error" || event.machine) return;
	if (event.in_reply_to === "get_audit_rows" && audit.pending !== undefined) {
		audit.pending = undefined;
		reloadQueued = false;
		audit.status = event.code === "loopback_only" ? "computer_only" : "error";
		audit.error = event.code === "loopback_only" ? null : event.message;
		return;
	}
	if (event.in_reply_to === "export_audit" && audit.exporting) {
		audit.exporting = false;
		audit.error = event.message;
	}
}
