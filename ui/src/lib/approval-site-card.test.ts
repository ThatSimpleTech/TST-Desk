// @vitest-environment jsdom
//
// TD-5471: the model's first action on a site where the person is signed in
// asks once. The daemon words the card: the reason, and an Always-allow offer
// that is not a workspace rule ("Always allow on <site>": sites are shared by
// every workspace). The card shows the daemon's words, never "in workspace".

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => ({ sent: [] as Array<Record<string, unknown>> }));

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	onDaemonEvent: () => () => {},
	sendToDaemon: (msg: Record<string, unknown>) => {
		connection.sent.push(msg);
		return true;
	},
}));

import ApprovalCard from "./components/ApprovalCard.svelte";
import { ARM_MS } from "./approval-arming";
import { pending } from "./approval-store.svelte.js";
import {
	alwaysAllowLabel,
	alwaysAllowOffer,
	approvalFromEvent,
	isAlwaysAllowable,
} from "./approval";
import type { ApprovalRequest } from "./protocol";

const REASON = "The model wants to act on google.com, where you are signed in.";

function siteRequest(over: Partial<ApprovalRequest> = {}): ApprovalRequest {
	return {
		type: "approval_request",
		session_id: "s1",
		tool_call_id: "tc-9",
		tool_name: "browser_click",
		arguments: { x: 412, y: 220 },
		decision_class: "B",
		summary: "Click at 412, 220 on mail.google.com",
		reason: REASON,
		proposed_always_allow: null,
		always_allow_label: "Always allow on google.com",
		seq: 1,
		...over,
	};
}

describe("a signed-in site's offer", () => {
	it("is offered from the daemon's words alone, with no workspace rule", () => {
		const approval = approvalFromEvent(siteRequest());
		expect(approval.alwaysAllowText).toBe("Always allow on google.com");
		expect(isAlwaysAllowable(approval)).toBe(true);
		expect(alwaysAllowOffer(approval)).toBe("Always allow on google.com");
		expect(alwaysAllowLabel(approval)).toBe("Always allow on google.com");
	});

	it("is never offered on a class C card", () => {
		expect(isAlwaysAllowable(approvalFromEvent(siteRequest({ decision_class: "C" })))).toBe(false);
	});

	it("is absent when the daemon sends no words, or only blanks", () => {
		expect(isAlwaysAllowable(approvalFromEvent(siteRequest({ always_allow_label: null })))).toBe(false);
		expect(approvalFromEvent(siteRequest({ always_allow_label: "  " })).alwaysAllowText).toBeNull();
	});

	it("leaves a workspace rule's card worded as before", () => {
		const approval = approvalFromEvent(
			siteRequest({
				tool_name: "fs_write",
				always_allow_label: undefined,
				proposed_always_allow: { tool: "fs_write", args: "src/*", effect: "auto" },
			}),
		);
		expect(alwaysAllowOffer(approval)).toBe("Always allow in workspace");
	});
});

describe("the card for a signed-in site", () => {
	let app: ReturnType<typeof mount> | null = null;

	beforeEach(() => {
		vi.useFakeTimers();
		connection.sent.length = 0;
		pending.splice(0, pending.length);
	});

	afterEach(() => {
		if (app) unmount(app);
		app = null;
		document.body.innerHTML = "";
		vi.useRealTimers();
	});

	function show(event: ApprovalRequest = siteRequest()): void {
		const approval = approvalFromEvent(event);
		// The store only sends a decision for a card it is holding.
		pending.push(approval);
		app = mount(ApprovalCard, { target: document.body, props: { approval } });
		flushSync();
	}

	it("shows the daemon's reason and its Always-allow offer, not the workspace one", () => {
		show();
		expect(document.querySelector(".reason")?.textContent).toBe(REASON);
		const remember = document.querySelector<HTMLLabelElement>(".remember")!;
		expect(remember.textContent?.trim()).toBe("Always allow on google.com");
		expect(remember.querySelector("input")?.getAttribute("aria-label")).toBe("Always allow on google.com");
		expect(document.body.textContent).not.toContain("in workspace");
	});

	it("sends always_allow when the offer is ticked and approved", () => {
		show();
		const box = document.querySelector<HTMLInputElement>(".remember input")!;
		box.click();
		flushSync();
		const approve = document.querySelector<HTMLButtonElement>(".btn--approve")!;
		expect(approve.textContent).toContain("Always allow");
		vi.advanceTimersByTime(ARM_MS);
		flushSync();
		approve.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
		approve.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 1 }));
		flushSync();
		expect(connection.sent).toEqual([{ type: "always_allow", session_id: "s1", tool_call_id: "tc-9" }]);
	});
});
