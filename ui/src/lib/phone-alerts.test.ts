// @vitest-environment jsdom
//
// TD-5599: the switch "Alerts from this computer" and the tapped alert. The
// phone app is played by an object that does what MainActivity.kt does: it is
// told that there is something to ask, then asks the page and answers.
// Settings is the real component; the list and the connection are played.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	handlers: new Set<(e: DaemonEventUnion) => void>(),
	sent: [] as { type: string }[],
	attached: [] as string[],
}));

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<Record<string, unknown>>()),
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.add(handler);
		return () => mocks.handlers.delete(handler);
	},
	sendToDaemon: (msg: { type: string }) => {
		mocks.sent.push(msg);
		return true;
	},
	attachToSession: (id: string) => mocks.attached.push(id),
}));

import { startAlertTaps } from "./alert-chat.svelte.js";
import SettingsPane from "./components/SettingsPane.svelte";
import { chat } from "./chat-store.svelte.js";
import { ws } from "./connection-status.svelte.js";
import { toasts } from "./notifications.svelte.js";
import type { PhoneAlerts } from "./phone-alerts";
import { projects, showScheduled } from "./projects.svelte.js";
import { sessions, startSessions } from "./sessions.svelte.js";
import { openSettings, resetSettings, settings } from "./settings.svelte.js";

interface Page {
	TstDeskAlerts?: { asked: () => void };
	__tstDeskAlerts?: () => string;
	__tstDeskOnAlerts?: (told: unknown) => void;
	__tstDeskOnOpenChat?: (id: unknown) => void;
}
const page = window as Window & Page;

/** The app: what it was asked for, and what it says about the alerts. */
class App {
	asked: string[] = [];
	now: PhoneAlerts = { on: false, notices: true, background: false, line: "" };
	/** The chat of a notice tapped while the page was away. */
	tapped: string | null = null;

	tell(change: Partial<PhoneAlerts> = {}): void {
		this.now = { ...this.now, ...change };
		page.__tstDeskOnAlerts?.({ ...this.now });
		flushSync();
	}

	install(): void {
		page.TstDeskAlerts = {
			asked: () => {
				const wish = page.__tstDeskAlerts?.() ?? "";
				if (wish !== "") this.asked.push(wish);
				if (wish === "on" || wish === "off") this.now.on = wish === "on";
				this.tell();
				if (this.tapped !== null && page.__tstDeskOnOpenChat !== undefined) {
					const id = this.tapped;
					this.tapped = null;
					page.__tstDeskOnOpenChat(id);
				}
			},
		};
	}
}

let app: App;
let mounted: ReturnType<typeof mount> | null = null;
let stops: (() => void)[] = [];

function push(event: unknown): void {
	for (const handler of mocks.handlers) handler(event as DaemonEventUnion);
}

function list(...ids: string[]): void {
	push({
		type: "session_list",
		sessions: ids.map((id) => ({
			session_id: id,
			workspace_path: "/work/shop",
			state: "idle",
			updated_at: "2026-12-29T03:00:00Z",
			archived: false,
			starred: false,
		})),
	});
}

function openDevices(): void {
	mounted = mount(SettingsPane, { target: document.body });
	openSettings("devices");
	flushSync();
}

const text = (): string => (document.body.textContent ?? "").replace(/\s+/g, " ");
const toggle = (): HTMLButtonElement | null => {
	const title = [...document.querySelectorAll("p")].find((p) => p.textContent === "Alerts from this computer");
	return title === undefined ? null : document.querySelector(`[role=switch][aria-labelledby="${title.id}"]`);
};
const press = (label: string): void => {
	[...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === label)!.click();
	flushSync();
};

beforeEach(() => {
	Element.prototype.scrollIntoView ??= function () {};
	mocks.sent = [];
	mocks.attached = [];
	sessions.rows = [];
	ws.state = "connected";
	resetSettings();
	app = new App();
	stops = [startSessions()];
});

afterEach(() => {
	if (mounted !== null) void unmount(mounted);
	mounted = null;
	for (const stop of stops) stop();
	toasts.splice(0);
	delete page.TstDeskAlerts;
	document.body.innerHTML = "";
});

describe("the switch in Settings", () => {
	it("is there only inside the phone app", () => {
		openDevices();
		expect(text()).toContain("Forget this computer");
		expect(toggle()).toBeNull();
	});

	it("is off at first, and says what it does", () => {
		app.install();
		openDevices();
		expect(toggle()!.getAttribute("aria-checked")).toBe("false");
		expect(text()).toContain("This phone rings when an agent needs you");
		expect(app.asked).toEqual([]);
	});

	it("turns on and off, each asked for once", () => {
		app.install();
		openDevices();
		toggle()!.click();
		flushSync();
		expect(toggle()!.getAttribute("aria-checked")).toBe("true");
		app.tell({ background: true, line: "Alerts are on." });
		expect(document.getElementById(toggle()!.getAttribute("aria-describedby")!)!.textContent).toContain("Alerts are on.");
		toggle()!.click();
		flushSync();
		expect(toggle()!.textContent).toBe("Off");
		expect(app.asked).toEqual(["on", "off"]);
	});

	it("tells a press once, however often the app asks", () => {
		app.install();
		openDevices();
		toggle()!.click();
		// Every frame in the page has `TstDeskAlerts`, and each call of it makes the app ask here.
		page.TstDeskAlerts!.asked();
		expect(page.__tstDeskAlerts!()).toBe("");
		expect(app.asked).toEqual(["on"]);
	});

	it("names Android's two answers, one at a time, with the way to change them", () => {
		app.install();
		openDevices();
		app.tell({ on: true, notices: false, background: false, line: "Android doesn't let TST Desk show alerts." });
		expect(text()).toContain("Android doesn't let TST Desk show alerts.");
		expect(text()).not.toContain("Alerts can come late");
		press("Allow notices");
		app.tell({ notices: true, line: "Alerts are on." });
		expect(text()).toContain("Alerts can come late while the phone sleeps.");
		press("Allow running in the background");
		app.tell({ background: true });
		expect(text()).not.toContain("Alerts can come late");
		expect(app.asked).toEqual(["notices", "background"]);
	});

	it("takes nothing strange and leaves nothing behind", () => {
		app.install();
		openDevices();
		for (const strange of [null, "on", 1, {}, { on: "yes", notices: true, background: true }]) page.__tstDeskOnAlerts!(strange);
		flushSync();
		expect(toggle()!.getAttribute("aria-checked")).toBe("false");
		void unmount(mounted!);
		mounted = null;
		flushSync();
		expect(page.__tstDeskAlerts).toBeUndefined();
		expect(page.__tstDeskOnAlerts).toBeUndefined();
	});
});

describe("a tapped alert", () => {
	it("opens its chat, over whatever is open", () => {
		app.install();
		list("s1", "s2");
		openDevices();
		showScheduled();
		stops.push(startAlertTaps());
		page.__tstDeskOnOpenChat!("s2");
		flushSync();
		expect(chat.sessionId).toBe("s2");
		expect(mocks.attached).toContain("s2");
		expect(projects.surface).toBe("home");
		expect(settings.open).toBe(false);
	});

	it("tapped before the page was there, it opens now", () => {
		app.install();
		app.tapped = "s1";
		list("s1", "s2");
		stops.push(startAlertTaps());
		expect(chat.sessionId).toBe("s1");
	});

	it("waits for the connection and the chat a job began at night", async () => {
		app.install();
		list("s1");
		ws.state = "reconnecting";
		mocks.sent = [];
		stops.push(startAlertTaps());
		page.__tstDeskOnOpenChat!("night");
		expect(mocks.sent).toEqual([]);
		expect(toasts).toHaveLength(0);
		ws.state = "connected";
		list("s1", "night");
		await Promise.resolve();
		expect(chat.sessionId).toBe("night");
	});

	it("asks for a fresh list, and says when the chat is gone", async () => {
		app.install();
		list("s1");
		mocks.sent = [];
		stops.push(startAlertTaps());
		page.__tstDeskOnOpenChat!("deleted");
		expect(mocks.sent.map((m) => m.type)).toEqual(["list_sessions"]);
		list("s1");
		await Promise.resolve();
		expect(toasts.map((t) => t.title)).toEqual(["That chat is gone"]);
		// Said once: the next list is not about it any more.
		toasts.splice(0);
		list("s1", "deleted");
		await Promise.resolve();
		expect(chat.sessionId).not.toBe("deleted");
		expect(toasts).toHaveLength(0);
	});

	it("needs an id", () => {
		app.install();
		stops.push(startAlertTaps());
		mocks.sent = [];
		for (const strange of [null, "", 7, {}]) page.__tstDeskOnOpenChat!(strange);
		expect(mocks.sent).toEqual([]);
	});
});
