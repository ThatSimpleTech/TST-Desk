// @vitest-environment jsdom
//
// TD-5586: the choice whether a chat asks, under the message box. The control shows what
// the engine says of this chat, never what was clicked; it says why "Work
// freely" is closed before the click; and the line at first use is said once.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount } from "svelte";

const shell = vi.hoisted(() => ({ desktop: true }));
vi.mock("./open-file", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	isTauri: () => shell.desktop,
}));

import ChatPermissionChoice from "./components/chat/ChatPermissionChoice.svelte";
import WorkFreelyNote from "./components/chat/WorkFreelyNote.svelte";
import type { ProtocolClient } from "./client";
import { FREE_LINE } from "./chat-permissions";
import { closeFirstFree } from "./chat-permissions.svelte.js";
import { bindClient, ingestEvent, resetSession, session } from "./session-status.svelte.js";
import { resetSettings, settings } from "./settings.svelte.js";

const sent: unknown[] = [];
let apps: ReturnType<typeof mount>[] = [];

function says(permissions: "ask" | "at_end" | "free", sessionId = "s1"): void {
	ingestEvent({ type: "chat_permissions", session_id: sessionId, permissions, seq: 9 });
}

function chip(): HTMLButtonElement | null {
	return document.querySelector<HTMLButtonElement>('[data-part~="permission-chip"]');
}

function rows(): HTMLButtonElement[] {
	return [...document.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')];
}

function text(el: Element | null | undefined): string {
	return el?.textContent?.replace(/\s+/g, " ").trim() ?? "";
}

function note(): HTMLElement | null {
	return document.querySelector<HTMLElement>('[data-part~="composer-free"]');
}

async function pick(label: string): Promise<void> {
	chip()!.click();
	await tick();
	rows()
		.find((row) => text(row).startsWith(label))!
		.click();
	await tick();
}

beforeEach(() => {
	shell.desktop = true;
	sent.length = 0;
	localStorage.clear();
	resetSession();
	resetSettings();
	closeFirstFree();
	bindClient({
		setPermissions: (sessionId: string, permissions: string) =>
			sent.push({ type: "set_permissions", session_id: sessionId, permissions }) > 0,
	} as unknown as ProtocolClient);
	session.sessionId = "s1";
	settings.chatPermissions = true;
	apps = [
		mount(ChatPermissionChoice, { target: document.body }),
		mount(WorkFreelyNote, { target: document.body }),
	];
});

afterEach(async () => {
	for (const app of apps) await unmount(app);
	document.body.replaceChildren();
	bindClient(null);
	resetSession();
	resetSettings();
});

describe("the choice under the message box", () => {
	it("asks until the engine says otherwise, and shows three choices", async () => {
		await tick();
		expect(text(chip())).toBe("Ask me");
		chip()!.click();
		await tick();
		expect(rows().map((row) => text(row.querySelector('[data-part~="model-label"]')))).toEqual([
			"Ask me",
			"Ask me once, at the end",
			"Work freely",
		]);
		expect(rows().map((row) => row.getAttribute("aria-checked"))).toEqual(["true", "false", "false"]);
	});

	it("says which rules hold in a chat that works freely: never, not ask", async () => {
		await tick();
		chip()!.click();
		await tick();
		const free = rows().find((row) => text(row).includes("Work freely"))!;
		expect(text(free)).toContain('Runs without asking. "Never" rules and limits still hold');
	});

	it("sends the choice for this chat and follows the engine's answer, not the click", async () => {
		await tick();
		await pick("Work freely");
		expect(sent).toEqual([{ type: "set_permissions", session_id: "s1", permissions: "free" }]);
		expect(text(chip())).toBe("Ask me");
		says("free");
		await tick();
		expect(text(chip())).toBe("Work freely");
		expect(chip()!.dataset.state).toBe("free");
	});

	it("sends nothing for the choice that stands", async () => {
		await tick();
		await pick("Ask me");
		expect(sent).toEqual([]);
		expect(rows()).toEqual([]);
	});

	it("says nothing of another chat, and starts the next one at Ask me", async () => {
		says("free", "s2");
		await tick();
		expect(text(chip())).toBe("Ask me");
		says("free");
		await tick();
		resetSession();
		session.sessionId = "s2";
		await tick();
		expect(text(chip())).toBe("Ask me");
	});

	it("shows a choice this version does not know as the one that asks", async () => {
		const newer = "on_sundays" as unknown as "ask";
		ingestEvent({ type: "chat_permissions", session_id: "s1", permissions: newer, seq: 9 });
		await tick();
		expect(text(chip())).toBe("Ask me");
	});

	it("asks once, at the end (TD-5593)", async () => {
		await tick();
		await pick("Ask me once");
		expect(sent).toEqual([{ type: "set_permissions", session_id: "s1", permissions: "at_end" }]);
		says("at_end");
		await tick();
		expect(text(chip())).toBe("Ask me once, at the end");
		expect(chip()!.dataset.state).toBeUndefined();
		const spans = chip()!.querySelectorAll("span");
		expect(spans).toHaveLength(2);
		expect(text(spans[0])).toBe("Ask me once, at the end");
		expect(spans[1]?.getAttribute("data-part")).toBe("model-caret");
	});

	it("says why a Grok chat cannot ask at the end", async () => {
		session.engine = "grok";
		await tick();
		chip()!.click();
		await tick();
		const [, atEnd, free] = rows();
		expect([atEnd.disabled, free.disabled]).toEqual([true, false]);
		expect(text(atEnd)).toContain("Not with the Grok engine");
	});

	it("is not there with an engine that does not know it", async () => {
		settings.chatPermissions = false;
		await tick();
		expect(chip()).toBeNull();
	});

	it("closes on Escape, on a click outside, and keeps the key to itself", async () => {
		await tick();
		chip()!.click();
		await tick();
		const key = new KeyboardEvent("keydown", { key: "Escape", cancelable: true, bubbles: true });
		document.dispatchEvent(key);
		await tick();
		expect(rows()).toEqual([]);
		expect(key.defaultPrevented).toBe(true);
		chip()!.click();
		await tick();
		document.body.dispatchEvent(new Event("pointerdown", { bubbles: true, composed: true }));
		await tick();
		expect(rows()).toEqual([]);
	});
});

describe("what stands above it", () => {
	it("says that all chats work freely, and leads to the switch", async () => {
		settings.skipAllApprovals = true;
		await tick();
		expect(text(chip())).toBe("Work freely (all chats)");
		chip()!.click();
		await tick();
		expect(rows()).toEqual([]);
		document.querySelector<HTMLButtonElement>('[data-part~="permission-switch"]')!.click();
		await tick();
		expect(settings.open).toBe(true);
		expect(settings.section).toBe("policy");
		expect(sent).toEqual([]);
	});

	it("closes Work freely where the organization decides, and says so", async () => {
		settings.managed = {
			state: "active",
			path: "/etc/example/policy.yaml",
			locked_keys: ["policy.skip_all"],
		} as typeof settings.managed;
		await tick();
		chip()!.click();
		await tick();
		const [ask, atEnd, free] = rows();
		expect([ask.disabled, atEnd.disabled]).toEqual([false, false]);
		expect(free.disabled).toBe(true);
		expect(text(free)).toContain("Managed by your organisation (/etc/example/policy.yaml).");
	});

	it("closes Work freely on a phone without the permission, and leaves the two that ask", async () => {
		shell.desktop = false;
		says("free");
		await tick();
		await pick("Ask me");
		expect(sent).toEqual([{ type: "set_permissions", session_id: "s1", permissions: "ask" }]);
		says("ask");
		await tick();
		chip()!.click();
		await tick();
		const [, atEnd, free] = rows();
		expect(atEnd.disabled).toBe(false);
		expect(free.disabled).toBe(true);
		expect(text(free)).not.toContain("Runs without asking");
	});

	it("is open on a phone the computer trusts in full", async () => {
		shell.desktop = false;
		settings.thisDeviceFullTrust = true;
		await tick();
		await pick("Work freely");
		expect(sent).toHaveLength(1);
	});
});

describe("a chat on another computer", () => {
	const there = "s1:mch_0123456789ab";

	it("shows nothing while it asks: this window is not told what that engine can do", async () => {
		session.sessionId = there;
		await tick();
		expect(chip()).toBeNull();
	});

	it("says when it works freely, and that it is set there", async () => {
		session.sessionId = there;
		says("free", there);
		// This computer's own switch is not that chat's.
		settings.skipAllApprovals = true;
		await tick();
		expect(text(chip())).toBe("Work freely");
		expect(chip()!.disabled).toBe(true);
		expect(chip()!.title).toContain("Change it there.");
	});
});

describe("the line at first use", () => {
	it("is said once the engine says yes, and goes with its button", async () => {
		await tick();
		await pick("Work freely");
		expect(note()).toBeNull();
		says("free");
		await tick();
		expect(text(note())).toBe(`${FREE_LINE} OK`);
		note()!.querySelector("button")!.click();
		await tick();
		expect(note()).toBeNull();
	});

	it("is not said a second time", async () => {
		await tick();
		await pick("Work freely");
		says("free");
		await tick();
		await pick("Ask me");
		says("ask");
		await tick();
		expect(note()).toBeNull();
		await pick("Work freely");
		says("free");
		await tick();
		expect(note()).toBeNull();
	});

	it("is not said of a chat that was opened and worked freely before", async () => {
		says("free");
		await tick();
		expect(note()).toBeNull();
	});

	it("does not follow the person into another chat", async () => {
		await tick();
		await pick("Work freely");
		says("free");
		await tick();
		session.sessionId = "s2";
		await tick();
		expect(note()).toBeNull();
	});
});
