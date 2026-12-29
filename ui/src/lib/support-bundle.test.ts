// @vitest-environment jsdom
//
// Settings → About → "Save a support bundle…" (TD-5425): the list of what
// the zip holds is shown before anything is saved; Save sends the plan that
// was shown; the saved path is shown and opens; a window that is not this
// computer is told to use the computer.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	sent: [] as ClientMessageUnion[],
	connected: true,
	opened: [] as string[],
	/** Every module that listens: Settings → About has more than one. */
	listeners: new Set<(s: string) => void>(),
	state: (s: string) => mocks.listeners.forEach((told) => told(s)),
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: () => () => {},
	onConnectionState: (handler: (s: string) => void) => {
		mocks.listeners.add(handler);
		return () => void mocks.listeners.delete(handler);
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		if (!mocks.connected) return false;
		mocks.sent.push(msg);
		return true;
	},
}));

vi.mock("./open-file", () => ({
	openInEditor: vi.fn(async (path: string) => {
		mocks.opened.push(path);
		return true;
	}),
}));

import SettingsAbout from "./components/SettingsAbout.svelte";
import SupportBundlePanel from "./components/SupportBundlePanel.svelte";
import {
	COMPUTER_ONLY,
	CONNECTION_DROPPED,
	NOT_CURRENT,
	reduceSupportBundle,
	resetSupportBundle,
	supportBundle,
} from "./support-bundle.svelte";

const PLAN = {
	type: "support_bundle_plan",
	seq: 1,
	plan_id: "plan-1",
	entries: [
		{ name: "doctor.json", what: "The Doctor report: every check and its result.", size_bytes: 2048 },
		{ name: "config.json", what: "Your settings (config.yaml), with secrets hidden.", size_bytes: 30_720 },
		{ name: "logs/tstd.log", what: "The end of tstd.log, scrubbed again.", size_bytes: 1_048_576 },
		{ name: "data_folder.json", what: "The data folder's file names and sizes.", size_bytes: 512 },
	],
};

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;

beforeEach(() => {
	resetSupportBundle();
	mocks.sent.length = 0;
	mocks.opened.length = 0;
	mocks.connected = true;
	target = document.createElement("div");
	document.body.append(target);
});

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	target.remove();
});

function event(e: object): void {
	reduceSupportBundle(e as DaemonEventUnion);
	flushSync();
}

function button(text: string): HTMLButtonElement | undefined {
	return [...target.querySelectorAll("button")].find((b) => b.textContent?.trim() === text);
}

function click(text: string): void {
	const found = button(text);
	if (found === undefined) throw new Error(`no button ${text}`);
	found.click();
	flushSync();
}

describe("Settings → About → Save a support bundle", () => {
	it("is on the About page", () => {
		app = mount(SettingsAbout, { target });
		flushSync();
		expect(target.querySelector('[aria-label="Support bundle"]')).not.toBeNull();
		expect(button("Save a support bundle…")).toBeDefined();
	});

	it("shows what the bundle will hold before anything is saved", () => {
		app = mount(SupportBundlePanel, { target });
		flushSync();
		expect(target.textContent).toContain("no chats, keys, or memory");
		click("Save a support bundle…");
		expect(mocks.sent).toEqual([{ type: "plan_support_bundle" }]);
		expect(button("Running Doctor…")?.disabled).toBe(true);
		expect(button("Save this bundle")).toBeUndefined();

		event(PLAN);
		const items = [...target.querySelectorAll("li")].map((li) => li.textContent ?? "");
		expect(items).toHaveLength(4);
		expect(items[0]).toContain("doctor.json");
		expect(items[0]).toContain("2.0 KB");
		expect(items[0]).toContain("The Doctor report");
		expect(items[2]).toContain("logs/tstd.log");
		expect(items[2]).toContain("1.0 MB");
		expect(target.textContent).toContain("these 4 files (1.0 MB before compression)");
		// Shown, not saved: nothing but the plan has gone to the daemon.
		expect(mocks.sent).toEqual([{ type: "plan_support_bundle" }]);
		expect(button("Save this bundle")).toBeDefined();
	});

	it("saves the plan that was shown, then shows the saved path", () => {
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		event(PLAN);
		click("Save this bundle");
		expect(mocks.sent.at(-1)).toEqual({ type: "save_support_bundle", plan_id: "plan-1" });
		expect(button("Saving…")?.disabled).toBe(true);

		const path = "/home/User/.local/share/tst-desk/exports/support-bundle-20261205T080000Z-ab12cd34.zip";
		event({ type: "support_bundle_saved", seq: 1, path, size_bytes: 40_960 });
		const status = target.querySelector('[role="status"]');
		expect(status?.textContent).toContain("Saved (40.0 KB) to");
		expect(status?.textContent).toContain(path);
		expect(target.querySelectorAll("li")).toHaveLength(0);
		button(path)?.click();
		expect(mocks.opened).toEqual([path]);
	});

	it("puts the list away on Cancel without saving", () => {
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		event(PLAN);
		click("Cancel");
		expect(target.querySelectorAll("li")).toHaveLength(0);
		expect(mocks.sent).toEqual([{ type: "plan_support_bundle" }]);
		expect(button("Save a support bundle…")).toBeDefined();
	});

	it("ignores a plan it did not ask for", () => {
		app = mount(SupportBundlePanel, { target });
		event(PLAN);
		expect(supportBundle.plan).toBeNull();
		expect(target.querySelectorAll("li")).toHaveLength(0);
	});

	it("tells a window that is not this computer to use the computer", () => {
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		event({
			type: "error",
			code: "loopback_only",
			message: "refused",
			in_reply_to: "plan_support_bundle",
		});
		expect(target.querySelector('[role="alert"]')?.textContent).toBe(COMPUTER_ONLY);
		expect(button("Save a support bundle…")?.disabled).toBe(false);
	});

	it("says why a save failed and keeps the list to try again", () => {
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		event(PLAN);
		click("Save this bundle");
		event({
			type: "error",
			code: "support_bundle_failed",
			message: "Could not write the support bundle: disk full",
			in_reply_to: "save_support_bundle",
		});
		expect(target.querySelector('[role="alert"]')?.textContent).toContain("disk full");
		expect(button("Save this bundle")?.disabled).toBe(false);
	});

	it("says so when there is no connection", () => {
		mocks.connected = false;
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		expect(target.querySelector('[role="alert"]')?.textContent).toBe("No connection to the daemon.");
		expect(button("Save a support bundle…")?.disabled).toBe(false);
	});

	it("asks for a fresh list when the one shown is no longer current", () => {
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		event(PLAN);
		click("Save this bundle");
		event({
			type: "error",
			code: "support_bundle_not_planned",
			message: "Ask what the support bundle will hold first, then save that one.",
			in_reply_to: "save_support_bundle",
		});
		expect(target.querySelectorAll("li")).toHaveLength(0);
		expect(button("Save this bundle")).toBeUndefined();
		expect(target.querySelector('[role="alert"]')?.textContent).toBe(
			"This bundle list is no longer current, so it can't be saved. Show it again.",
		);
		expect(NOT_CURRENT).toContain("no longer current");
		click("Save a support bundle…");
		expect(mocks.sent.at(-1)).toEqual({ type: "plan_support_bundle" });
	});

	it("stops waiting when the connection drops", () => {
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		expect(button("Running Doctor…")?.disabled).toBe(true);
		mocks.state("connected");
		flushSync();
		expect(button("Running Doctor…")).toBeDefined();
		mocks.state("reconnecting");
		flushSync();
		expect(button("Save a support bundle…")?.disabled).toBe(false);
		expect(target.querySelector('[role="alert"]')?.textContent).toBe(CONNECTION_DROPPED);
	});

	it("stops a save waiting when the connection drops", () => {
		app = mount(SupportBundlePanel, { target });
		click("Save a support bundle…");
		event(PLAN);
		click("Save this bundle");
		mocks.state("disconnected");
		flushSync();
		expect(button("Save this bundle")?.disabled).toBe(false);
		expect(supportBundle.saving).toBe(false);
	});
});
