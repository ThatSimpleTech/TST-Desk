// Tests for the Audit view store (TD-5421).
//
// The store reaches the daemon only through connection-status's
// sendToDaemon/onEvent, so the tests mock that seam and drive the same
// audit_rows / audit_exported / error frames the daemon sends.

import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AuditChainCheck, AuditRow, ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
	sendOk: true,
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			mocks.handler = null;
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return mocks.sendOk;
	},
}));

import {
	audit,
	clearAuditFilters,
	exportAudit,
	loadAudit,
	loadMoreAudit,
	resetAudit,
	setAuditFilters,
	startAudit,
	wireFilters,
} from "./audit.svelte.js";
import { dayEnd, dayStart } from "./audit";

const CHAIN: AuditChainCheck = {
	status: "ok",
	detail: "Audit log intact: 3 rows checked",
	first_bad: null,
	rows_checked: 3,
	unsigned: 0,
	unchecked: 0,
	set_aside: [],
	checked_at: "2026-11-30T09:00:00+00:00",
};

function row(id: number, extra: Partial<AuditRow> = {}): AuditRow {
	return {
		source: "audit.db",
		kind: "tool_call",
		id,
		ts: 1_786_000_000 + id,
		session_id: "s1",
		tool: "shell",
		decision_class: "A",
		decision: "success",
		approver: null,
		tool_call_id: `c${id}`,
		summary: "shell (success)",
		detail: {},
		...extra,
	};
}

function deliver(event: unknown): void {
	if (!mocks.handler) throw new Error("store not started");
	mocks.handler(event as DaemonEventUnion);
}

function page(rows: AuditRow[], cursor: string | null, next: string | null, chain: AuditChainCheck | null = null): void {
	deliver({ type: "audit_rows", seq: 1, rows, cursor, next_cursor: next, chain, sources: ["audit.db"] });
}

let stop: () => void = () => {};

beforeEach(() => {
	stop();
	resetAudit();
	mocks.sent = [];
	mocks.sendOk = true;
	stop = startAudit();
});

describe("audit store", () => {
	it("asks for the first page and shows it with the chain check", () => {
		loadAudit();
		expect(mocks.sent).toEqual([
			expect.objectContaining({ type: "get_audit_rows", cursor: null, page_size: 100 }),
		]);
		expect(audit.status).toBe("loading");
		page([row(2), row(1)], null, "c-1", CHAIN);
		expect(audit.status).toBe("ready");
		expect(audit.rows.map((r) => r.id)).toEqual([2, 1]);
		expect(audit.chain?.status).toBe("ok");
		expect(audit.nextCursor).toBe("c-1");
	});

	it("load more appends the next page and keeps the first page's check", () => {
		loadAudit();
		page([row(3)], null, "c-1", CHAIN);
		loadMoreAudit();
		expect(mocks.sent.at(-1)).toEqual(expect.objectContaining({ cursor: "c-1" }));
		page([row(2)], "c-1", null);
		expect(audit.rows.map((r) => r.id)).toEqual([3, 2]);
		expect(audit.chain?.status).toBe("ok");
		expect(audit.nextCursor).toBeNull();
		loadMoreAudit();
		expect(mocks.sent).toHaveLength(2);
	});

	it("a page for filters that changed meanwhile is dropped and the new view asked", () => {
		loadAudit();
		setAuditFilters({ tool: "  write_file " });
		expect(mocks.sent).toHaveLength(1);
		page([row(9)], null, null, CHAIN);
		expect(audit.rows).toEqual([]);
		expect(mocks.sent).toHaveLength(2);
		const second = mocks.sent[1];
		expect(second.type === "get_audit_rows" && second.filters?.tool).toBe("write_file");
	});

	it("a page nobody asked for is ignored", () => {
		page([row(1)], null, null, CHAIN);
		expect(audit.rows).toEqual([]);
	});

	it("a refusal for a window that is not this computer reads as computer only", () => {
		loadAudit();
		deliver({ type: "error", code: "loopback_only", message: "Only the computer itself can do that.", in_reply_to: "get_audit_rows" });
		expect(audit.status).toBe("computer_only");
		expect(audit.error).toBeNull();
	});

	it("a file the daemon cannot read is shown as the error", () => {
		loadAudit();
		deliver({ type: "error", code: "audit_unreadable", message: "audit.db.tampered-1 could not be read", in_reply_to: "get_audit_rows" });
		expect(audit.status).toBe("error");
		expect(audit.error).toContain("audit.db.tampered-1");
	});

	it("exports with the current filters and shows where the file went", () => {
		setAuditFilters({ decision_class: "C", approver: "" });
		exportAudit("csv");
		const msg = mocks.sent.at(-1);
		expect(msg).toEqual(expect.objectContaining({ type: "export_audit", format: "csv" }));
		expect(msg?.type === "export_audit" && msg.filters?.decision_class).toBe("C");
		expect(msg?.type === "export_audit" && msg.filters?.approver).toBeNull();
		exportAudit("csv");
		expect(mocks.sent.filter((m) => m.type === "export_audit")).toHaveLength(1);
		deliver({ type: "audit_exported", seq: 1, format: "csv", path: "/d/exports/audit.csv", rows: 4, chain: { ...CHAIN, status: "broken" } });
		expect(audit.exporting).toBe(false);
		expect(audit.lastExport?.chain.status).toBe("broken");
	});

	it("a failed export clears the in-flight flag; another error does not", () => {
		exportAudit("jsonl");
		deliver({ type: "error", code: "x", message: "elsewhere", in_reply_to: "get_usage" });
		expect(audit.exporting).toBe(true);
		deliver({ type: "error", code: "export_failed", message: "disk full", in_reply_to: "export_audit" });
		expect(audit.exporting).toBe(false);
		expect(audit.error).toBe("disk full");
	});

	it("no connection is said, not waited on", () => {
		mocks.sendOk = false;
		loadAudit();
		expect(audit.status).toBe("error");
		expect(audit.pending).toBeUndefined();
	});

	it("clear resets every filter", () => {
		setAuditFilters({ tool: "shell", since: 5 });
		page([], null, null, CHAIN);
		clearAuditFilters();
		expect(wireFilters(audit.filters)).toEqual(wireFilters({}));
	});
});

describe("audit dates", () => {
	it("a day runs from local midnight to the next", () => {
		const start = dayStart("2026-11-30");
		const end = dayEnd("2026-11-30");
		expect(start).toBe(new Date(2026, 10, 30).getTime() / 1000);
		expect(end).toBe(new Date(2026, 11, 1).getTime() / 1000);
		expect(dayStart("")).toBeNull();
		expect(dayEnd("not a day")).toBeNull();
	});
});
