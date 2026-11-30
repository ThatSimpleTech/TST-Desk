// @vitest-environment jsdom
//
// Settings → Audit (TD-5421): opening it asks for the first page; the chain
// check sits at the top (a broken chain said plainly); the rows show newest
// first and open to their detail; Load more asks for the next page; a filter
// reloads from the first page; the export buttons send the filters; a window
// that is not this computer is told to use the computer.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { AuditChainCheck, AuditRow, ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	state: null as ((s: string) => void) | null,
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			mocks.handler = null;
		};
	},
	onConnectionState: (handler: (s: string) => void) => {
		mocks.state = handler;
		return () => {
			mocks.state = null;
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));

vi.mock("./open-file", () => ({ openInEditor: vi.fn(async () => true) }));

import SettingsAudit from "./components/SettingsAudit.svelte";
import { resetAudit, startAudit } from "./audit.svelte.js";

const BROKEN: AuditChainCheck = {
	status: "broken",
	detail: "The audit log was changed: tool_calls row 1: was changed after it was written",
	first_bad: "tool_calls row 1: was changed after it was written",
	rows_checked: 1,
	unsigned: 0,
	unchecked: 0,
	set_aside: [],
	checked_sources: ["audit.db"],
	unchecked_sources: [],
	checked_at: "2026-11-30T09:00:00+00:00",
};

function row(id: number): AuditRow {
	return {
		source: "audit.db",
		kind: "tool_call",
		id,
		ts: 1_786_000_000 + id,
		session_id: "s1",
		tool: "shell",
		decision_class: "B",
		decision: "success",
		allowed_by: "git log",
		approval_outcome: "approved",
		approver_kind: "phone",
		approver: "Pixel 9",
		approval_ts: 1_786_000_000,
		tool_call_id: `c${id}`,
		summary: `shell call ${id}`,
		detail: { arguments: '{"cmd": "git log"}', result_hash: null },
	};
}

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;
let stop: () => void = () => {};

function deliver(event: unknown): void {
	mocks.handler?.(event as DaemonEventUnion);
	flushSync();
}

function lastSent(): ClientMessageUnion {
	const msg = mocks.sent.at(-1);
	if (!msg) throw new Error("nothing sent");
	return msg;
}

/** The open row's detail as label → value. */
function detailPairs(): Record<string, string> {
	const out: Record<string, string> = {};
	for (const dt of target.querySelectorAll("dl dt")) {
		const dd = dt.nextElementSibling;
		out[(dt.textContent ?? "").trim()] = (dd?.textContent ?? "").trim();
	}
	return out;
}

function button(label: string): HTMLButtonElement {
	const found = [...target.querySelectorAll("button")].find((b) => b.textContent?.trim() === label);
	if (!found) throw new Error(`no button ${label}`);
	return found;
}

beforeEach(() => {
	resetAudit();
	mocks.sent = [];
	stop = startAudit();
	target = document.createElement("div");
	document.body.appendChild(target);
	component = mount(SettingsAudit, { target });
	flushSync();
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	stop();
	target.remove();
});

describe("Settings → Audit", () => {
	it("asks for the first page and shows a broken chain at the top", () => {
		expect(lastSent()).toEqual(expect.objectContaining({ type: "get_audit_rows", cursor: null }));
		deliver({ type: "audit_rows", seq: 1, rows: [row(2), row(1)], cursor: null, next_cursor: "n1", chain: BROKEN, sources: ["audit.db"] });
		const chain = target.querySelector("[aria-label='Chain check']");
		expect(chain?.textContent).toContain("Chain broken");
		expect(chain?.textContent).toContain("tool_calls row 1");
		const items = target.querySelectorAll("[aria-label='Audit rows'] li");
		expect([...items].map((li) => li.textContent)).toEqual([
			expect.stringContaining("shell call 2"),
			expect.stringContaining("shell call 1"),
		]);
	});

	it("a row opens to its detail, the approver and the file it came from", () => {
		deliver({ type: "audit_rows", seq: 1, rows: [row(1)], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		const line = target.querySelector<HTMLButtonElement>("[aria-label='Audit rows'] li button");
		line?.click();
		flushSync();
		const detail = target.querySelector("dl")?.textContent ?? "";
		expect(detail).toContain("git log");
		expect(detail).toContain("audit.db, row 1");
		expect(detail).not.toContain("result_hash");
	});

	it("a tool call shows its approval on its line and in its detail (TD-5421)", () => {
		deliver({ type: "audit_rows", seq: 1, rows: [row(1)], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		const line = target.querySelector<HTMLButtonElement>("[aria-label='Audit rows'] li button");
		expect(line?.textContent).toContain("Approved · Phone Pixel 9");
		line?.click();
		flushSync();
		const detail = detailPairs();
		expect(detail["Approval"]).toBe("Approved");
		expect(detail["Approver"]).toBe("Phone Pixel 9");
		expect(detail["Decided"]).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
		// The allow list entry keeps its own, accurately named field.
		expect(detail["Allowed by"]).toBe("git log");
	});

	it("an approval row names its kind and an unknown kind is shown as sent", () => {
		const approval = {
			...row(5),
			kind: "approval",
			tool: null,
			decision_class: null,
			decision: "denied",
			allowed_by: null,
			approval_outcome: "denied",
			approver_kind: "smart_watch",
			approver: null,
			summary: "denied from smart watch",
			detail: { reason: "not now" },
		};
		deliver({ type: "audit_rows", seq: 1, rows: [approval], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		const line = target.querySelector<HTMLButtonElement>("[aria-label='Audit rows'] li button");
		expect(line?.textContent).toContain("Approval");
		expect(line?.textContent).not.toContain("Denied ·");
		line?.click();
		flushSync();
		const detail = detailPairs();
		expect(detail["Approver"]).toBe("smart_watch");
		expect(detail["reason"]).toBe("not now");
	});

	it("the approver and allowed-by filters each send their own field", () => {
		deliver({ type: "audit_rows", seq: 1, rows: [], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		const input = (label: string): HTMLInputElement => {
			const found = [...target.querySelectorAll<HTMLInputElement>("label input")].find((i) =>
				i.closest("label")?.textContent?.trim().startsWith(label),
			);
			if (!found) throw new Error(`no ${label} filter`);
			return found;
		};
		const approver = input("Approver");
		approver.value = "phone";
		approver.dispatchEvent(new Event("change", { bubbles: true }));
		const first = lastSent();
		expect(first.type === "get_audit_rows" && first.filters?.approver).toBe("phone");
		expect(first.type === "get_audit_rows" && first.filters?.allowed_by).toBeNull();
		deliver({ type: "audit_rows", seq: 1, rows: [], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		const allowed = input("Allowed by");
		allowed.value = "git";
		allowed.dispatchEvent(new Event("change", { bubbles: true }));
		const second = lastSent();
		expect(second.type === "get_audit_rows" && second.filters?.allowed_by).toBe("git");
		expect(second.type === "get_audit_rows" && second.filters?.approver).toBe("phone");
	});

	it("Load more asks for the page after the last one", () => {
		deliver({ type: "audit_rows", seq: 1, rows: [row(2)], cursor: null, next_cursor: "n1", chain: BROKEN, sources: ["audit.db"] });
		button("Load more").click();
		expect(lastSent()).toEqual(expect.objectContaining({ type: "get_audit_rows", cursor: "n1" }));
		deliver({ type: "audit_rows", seq: 1, rows: [row(1)], cursor: "n1", next_cursor: null, chain: null, sources: ["audit.db"] });
		expect(target.querySelectorAll("[aria-label='Audit rows'] li")).toHaveLength(2);
		expect(() => button("Load more")).toThrow();
	});

	it("a filter reloads from the first page", () => {
		deliver({ type: "audit_rows", seq: 1, rows: [row(1)], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		const select = [...target.querySelectorAll<HTMLSelectElement>("select")].find((s) =>
			s.closest("label")?.textContent?.startsWith("Class"),
		);
		if (!select) throw new Error("no class filter");
		const before = mocks.sent.length;
		select.value = "C";
		// Svelte delegates change: it has to bubble.
		select.dispatchEvent(new Event("change", { bubbles: true }));
		expect(mocks.sent).toHaveLength(before + 1);
		const msg = lastSent();
		expect(msg.type === "get_audit_rows" && msg.cursor).toBeNull();
		expect(msg.type === "get_audit_rows" && msg.filters?.decision_class).toBe("C");
	});

	it("export sends the format and says where the file went", () => {
		button("CSV").click();
		expect(lastSent()).toEqual(expect.objectContaining({ type: "export_audit", format: "csv" }));
		deliver({ type: "audit_exported", seq: 1, format: "csv", path: "/d/exports/audit-1.csv", rows: 2, chain: BROKEN });
		const text = (target.textContent ?? "").replace(/\s+/g, " ");
		expect(text).toContain("2 rows written (chain broken) to /d/exports/audit-1.csv");
	});

	it("reopened, the date inputs show the dates still filtering, and Clear empties both", () => {
		const inputs = (): HTMLInputElement[] => [...target.querySelectorAll<HTMLInputElement>("input[type='date']")];
		const answer = (): void =>
			deliver({ type: "audit_rows", seq: 1, rows: [], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		answer();
		const [from, to] = inputs();
		from.value = "2026-11-02";
		from.dispatchEvent(new Event("change", { bubbles: true }));
		answer();
		to.value = "2026-11-05";
		to.dispatchEvent(new Event("change", { bubbles: true }));
		answer();
		const asked = lastSent();
		expect(asked.type === "get_audit_rows" && asked.filters?.since).toBeTypeOf("number");
		if (component) unmount(component);
		component = mount(SettingsAudit, { target });
		flushSync();
		expect(inputs().map((i) => i.value)).toEqual(["2026-11-02", "2026-11-05"]);
		const again = lastSent();
		expect(again.type === "get_audit_rows" && again.filters?.until).toBe(asked.type === "get_audit_rows" ? asked.filters?.until : -1);
		answer();
		button("Clear").click();
		flushSync();
		expect(inputs().map((i) => i.value)).toEqual(["", ""]);
		const cleared = lastSent();
		expect(cleared.type === "get_audit_rows" && cleared.filters?.since).toBeNull();
	});

	it("a year still being typed is left as typed and sends nothing (review round 4)", () => {
		deliver({ type: "audit_rows", seq: 1, rows: [], cursor: null, next_cursor: null, chain: BROKEN, sources: ["audit.db"] });
		const [from] = [...target.querySelectorAll<HTMLInputElement>("input[type='date']")];
		const sentBefore = mocks.sent.length;
		for (const partial of ["0002-11-15", "0020-11-15", "0202-11-15"]) {
			from.value = partial;
			from.dispatchEvent(new Event("change", { bubbles: true }));
			flushSync();
			expect(from.value).toBe(partial); // was rewritten to 1902-11-15, then emptied
		}
		expect(mocks.sent.length).toBe(sentBefore);
		from.value = "2026-11-15";
		from.dispatchEvent(new Event("change", { bubbles: true }));
		flushSync();
		const asked = lastSent();
		expect(asked.type === "get_audit_rows" && asked.filters?.since).toBeTypeOf("number");
	});

	it("a window that is not this computer is sent to the computer", () => {
		deliver({ type: "error", code: "loopback_only", message: "Only the computer itself can do that.", in_reply_to: "get_audit_rows" });
		expect(target.textContent).toContain("only on the computer itself");
		expect(target.querySelector("[aria-label='Audit filters']")).toBeNull();
	});
});
