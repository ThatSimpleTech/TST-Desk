// @vitest-environment jsdom
//
// TD-5586: "Always allow this tool" on the card of a tool from an MCP server or
// a plugin: its own request, offered only where the engine takes it, beside the
// offer for this one call and never together with it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => ({ sent: [] as Array<Record<string, unknown>>, desktop: true }));

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	onDaemonEvent: () => () => {},
	sendToDaemon: (msg: Record<string, unknown>) => {
		connection.sent.push(msg);
		return true;
	},
}));
vi.mock("./open-file", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	isTauri: () => connection.desktop,
}));

import ApprovalCard from "./components/ApprovalCard.svelte";
import { ARM_MS } from "./approval-arming";
import { ALLOW_TOOL_OFFER, approvalFromEvent } from "./approval";
import { pending } from "./approval-store.svelte.js";
import type { ApprovalRequest } from "./protocol";
import { resetSettings, settings } from "./settings.svelte.js";

const TOOL = "mcp__notes__search";
// The store takes one decision per call, so each test has a call of its own.
let call = "";
let calls = 0;

function request(over: Partial<ApprovalRequest> = {}): ApprovalRequest {
	return {
		type: "approval_request",
		session_id: "s1",
		tool_call_id: call,
		tool_name: TOOL,
		arguments: { query: "milk" },
		decision_class: "B",
		summary: "Search notes",
		reason: "decision class B requires approval",
		proposed_always_allow: { tool: TOOL, args: "{query: milk}", effect: "auto" },
		proposed_allow_tool: { tool: TOOL, args: "**", effect: "auto" },
		seq: 1,
		...over,
	};
}

let app: ReturnType<typeof mount> | null = null;

function show(event: ApprovalRequest = request()): void {
	const approval = approvalFromEvent(event);
	pending.push(approval);
	app = mount(ApprovalCard, { target: document.body, props: { approval } });
	flushSync();
}

function offers(): HTMLLabelElement[] {
	return [...document.querySelectorAll<HTMLLabelElement>('[data-part~="approval-remember"]')];
}

function tick(offer: HTMLLabelElement): void {
	offer.querySelector("input")!.click();
	flushSync();
}

function approve(): void {
	const button = document.querySelector<HTMLButtonElement>(".btn--approve")!;
	vi.advanceTimersByTime(ARM_MS);
	flushSync();
	button.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
	// A spot of its own: a second press where a card just left is held back.
	button.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 1, clientX: calls * 100 }));
	flushSync();
}

beforeEach(() => {
	vi.useFakeTimers();
	call = `tc-${++calls}`;
	connection.sent.length = 0;
	connection.desktop = true;
	pending.splice(0, pending.length);
	resetSettings();
});

afterEach(() => {
	if (app) unmount(app);
	app = null;
	document.body.innerHTML = "";
	resetSettings();
	vi.useRealTimers();
});

describe("Always allow this tool", () => {
	it("stands beside the offer for this call, each saying which it is", () => {
		show();
		expect(offers().map((el) => el.textContent?.trim())).toEqual([
			"Always allow this exact call",
			ALLOW_TOOL_OFFER,
		]);
	});

	it("sends its own request", () => {
		show();
		tick(offers()[1]);
		expect(document.querySelector(".btn--approve")!.textContent).toContain("Always allow");
		approve();
		expect(connection.sent).toEqual([
			{ type: "always_allow_tool", session_id: "s1", tool_call_id: call },
		]);
	});

	it("lets one of the two hold, the last one ticked", () => {
		show();
		tick(offers()[1]);
		tick(offers()[0]);
		expect(offers().map((el) => el.querySelector("input")!.checked)).toEqual([true, false]);
		approve();
		expect(connection.sent).toEqual([{ type: "always_allow", session_id: "s1", tool_call_id: call }]);
	});

	it("approves this one call when the tick is taken back", () => {
		show();
		tick(offers()[1]);
		tick(offers()[1]);
		approve();
		expect(connection.sent.map((msg) => msg.type)).toEqual(["approve"]);
	});

	it("is not offered for the app's own tools, and their card reads as before", () => {
		show(request({ tool_name: "fs_write", proposed_allow_tool: null }));
		expect(offers().map((el) => el.textContent?.trim())).toEqual(["Always allow in workspace"]);
	});

	it("is not offered on a class C card", () => {
		show(request({ decision_class: "C" }));
		expect(offers()).toEqual([]);
	});

	it("is not offered on a phone the computer did not let", () => {
		connection.desktop = false;
		show();
		expect(offers().map((el) => el.textContent?.trim())).toEqual(["Always allow in workspace"]);
	});

	it("is offered on a phone the computer trusts in full", () => {
		connection.desktop = false;
		settings.thisDeviceFullTrust = true;
		show();
		expect(offers()).toHaveLength(2);
	});

	it("is not offered for a chat on another computer", () => {
		show(request({ session_id: "s1:mch_0123456789ab" }));
		expect(offers().some((el) => el.textContent?.trim() === ALLOW_TOOL_OFFER)).toBe(false);
	});
});
