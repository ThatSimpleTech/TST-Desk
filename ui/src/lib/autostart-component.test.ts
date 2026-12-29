// @vitest-environment jsdom
//
// TD-5603: the question about starting with the computer is asked once, the
// switch in the settings follows, and an update says what it waits for.

import { flushSync, mount, unmount, type Component } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const host = vi.hoisted(() => ({
	asked: [] as string[],
	refuse: "",
	state: { available: true, asked: false, enabled: false },
	tell: new Map<string, (event: { payload: unknown }) => void>(),
}));

vi.mock("./open-file", async (orig) => ({ ...(await orig<object>()), isTauri: () => true }));
vi.mock("@tauri-apps/api/core", () => ({
	invoke: async (name: string, args?: { enabled?: boolean; now?: boolean }) => {
		const value = args?.enabled ?? args?.now;
		host.asked.push(value === undefined ? name : `${name} ${value}`);
		if (name === "set_autostart") {
			if (host.refuse !== "") throw host.refuse;
			host.state = { ...host.state, asked: true, enabled: args!.enabled! };
		}
		if (name.includes("autostart")) return host.state;
		if (name === "restart_to_update" || name === "update_later") {
			return { ...ready, waiting: name === "restart_to_update" };
		}
		return null;
	},
}));
vi.mock("@tauri-apps/api/event", () => ({
	listen: async (name: string, handler: (event: { payload: unknown }) => void) => {
		host.tell.set(name, handler);
		return () => host.tell.delete(name);
	},
}));

import { autostart, startAutostart } from "./autostart.svelte";
import AutostartQuestion from "./components/AutostartQuestion.svelte";
import SettingsAbout from "./components/SettingsAbout.svelte";
import StartAndStop from "./components/StartAndStop.svelte";
import { chat } from "./chat-store.svelte.js";
import { onboarding } from "./onboarding.svelte.js";
import { update } from "./update.svelte";
import type { UpdateStatus } from "./update-status";
import UpdateBanner from "./UpdateBanner.svelte";

const ready: UpdateStatus = {
	phase: "ready",
	current: "0.1.0",
	latest: "0.2.0",
	release_url: null,
	detail: "Restart to install it.",
	automatic: true,
	can_apply: true,
	can_open_installer: false,
	announce: true,
	waiting: false,
};

let apps: ReturnType<typeof mount>[] = [];
let off = (): void => {};

function show(component: Component): void {
	apps.push(mount(component, { target: document.body }));
	flushSync();
}

const said = (): string => document.body.textContent!.replace(/\s+/g, " ").trim();

/** *clicks*: so often in a row, as the browser counts a double click. */
async function press(name: string, clicks = 1): Promise<void> {
	const button = [...document.querySelectorAll("button")].find((b) => b.textContent === name);
	if (button === undefined) throw new Error(`no button "${name}" in: ${said()}`);
	button.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: clicks }));
	await vi.waitFor(() => Promise.resolve());
	await new Promise((done) => setTimeout(done, 0));
	flushSync();
}

beforeEach(() => {
	host.asked = [];
	host.refuse = "";
	host.state = { available: true, asked: false, enabled: false };
	autostart.state = null;
	autostart.refused = "";
	onboarding.presets = ["mine"];
	onboarding.hasModel = true;
	onboarding.open = false;
	update.status = null;
	update.dismissed = false;
	chat.messages = [];
});

afterEach(() => {
	for (const app of apps) void unmount(app);
	apps = [];
	off();
	document.body.innerHTML = "";
});

describe("start with the computer", () => {
	it("is asked once, after the setup, and in every window until it is answered", async () => {
		onboarding.open = true;
		off = await startAutostart();
		show(AutostartQuestion);
		expect(said()).toBe("");
		onboarding.open = false;
		flushSync();
		expect(said()).toContain("Start TST Desk with the computer?");
		await press("No");
		expect(host.asked).toContain("set_autostart false");
		expect(said()).toBe("");

		// Answered in another window.
		autostart.state = { available: true, asked: false, enabled: false };
		flushSync();
		expect(said()).not.toBe("");
		host.tell.get("autostart-state")!({ payload: host.state });
		flushSync();
		expect(said()).toBe("");
	});

	it("is not asked where it can't be done, nor before there is a model", async () => {
		host.state.available = false;
		off = await startAutostart();
		show(AutostartQuestion);
		expect(said()).toBe("");
		autostart.state = { available: true, asked: false, enabled: false };
		onboarding.hasModel = false;
		flushSync();
		expect(said()).toBe("");
	});

	it("has a switch in the settings, and says why it was refused", async () => {
		off = await startAutostart();
		show(StartAndStop);
		const box = document.querySelector('[role="switch"]')!;
		expect(box.getAttribute("aria-checked")).toBe("false");
		await press("Off");
		expect(host.asked).toContain("set_autostart true");
		expect(box.getAttribute("aria-checked")).toBe("true");
		host.refuse = "The file could not be written.";
		await press("On");
		expect(said()).toContain("The file could not be written.");
		await press("Stop everything and quit");
		expect(host.asked.at(-1)).toBe("stop_everything");
	});
});

describe("an update that waits", () => {
	it("names the step of the open chat, restarts at once or not at all", async () => {
		update.status = ready;
		show(UpdateBanner);
		expect(said()).toContain("Restart to install it.");
		await press("Restart to update");
		expect(said()).toContain("Restarts after this step.");
		const tool = { toolCallId: "1", name: "shell", arguments: { command: "npm test" } };
		chat.messages = [
			{ id: "m", role: "assistant", text: "", complete: false, at: null, tools: [tool] },
		];
		flushSync();
		expect(said()).toContain("Restarts after this step: npm test ");
		await press("Restart now");
		expect(host.asked).toEqual(["restart_to_update false", "restart_to_update true"]);
		await press("Later");
		expect(host.asked.at(-1)).toBe("update_later");
		expect(said()).toBe("");
	});

	for (const [where, component] of [
		["the card", UpdateBanner],
		["the settings", SettingsAbout],
	] as [string, Component][]) {
		it(`is not cut short by a double click in ${where}`, async () => {
			update.status = ready;
			show(component);
			await press("Restart to update", 1);
			await press("Restart now", 2);
			expect(host.asked).toEqual(["restart_to_update false"]);
			// A press of its own, and the keyboard's, which counts none.
			await press("Restart now", 1);
			await press("Restart now", 0);
			expect(host.asked.slice(1)).toEqual(["restart_to_update true", "restart_to_update true"]);
		});
	}
});
