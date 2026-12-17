// @vitest-environment jsdom
//
// TD-5471: the window's side of TST Desk's own browser. The store mirrors the
// host's tabs (`browser_tabs()`, then the `browser-tab` event), the address
// bar turns what the person typed into an address, and the model's first
// page in this window's chat brings the panel up on Browser.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const tauri = vi.hoisted(() => ({
	handlers: new Map<string, (event: { payload: unknown }) => void>(),
	calls: [] as Array<[string, Record<string, unknown> | undefined]>,
	replies: new Map<string, () => unknown>(),
	label: "main",
}));

vi.mock("@tauri-apps/api/core", () => ({
	invoke: async (cmd: string, args?: Record<string, unknown>) => {
		tauri.calls.push([cmd, args]);
		const reply = tauri.replies.get(cmd);
		return reply === undefined ? undefined : reply();
	},
}));
vi.mock("@tauri-apps/api/event", () => ({
	listen: async (name: string, handler: (event: { payload: unknown }) => void) => {
		tauri.handlers.set(name, handler);
		return () => tauri.handlers.delete(name);
	},
}));
vi.mock("@tauri-apps/api/window", () => ({
	getCurrentWindow: () => ({ label: tauri.label }),
}));

import {
	applyTabEvent,
	browserPanel,
	goTab,
	normalizeAddress,
	onTabEvent,
	openAddress,
	placeTab,
	resetBrowserPanel,
	setTabStopped,
	shouldAutoOpen,
	startBrowserPanel,
	tabIdFor,
	type BrowserTabEvent,
} from "./browser-panel.svelte.js";

const CHAT = "4b0c2f4e-8d1a-4c7e-9f3a-2a1b0c9d8e7f";
const OTHER = "9e8d7c6b-5a49-4382-a1b0-c9d8e7f6a5b4";

function event(over: Partial<BrowserTabEvent> = {}): BrowserTabEvent {
	return {
		tab: CHAT,
		url: "https://example.com/",
		title: "Example",
		loading: false,
		window: null,
		stopped: false,
		downloads: [],
		closed: false,
		opened_by: null,
		...over,
	};
}

async function settle(): Promise<void> {
	for (let i = 0; i < 10; i++) await Promise.resolve();
	await new Promise((resolve) => setTimeout(resolve, 0));
}

function emit(payload: unknown): void {
	const handler = tauri.handlers.get("browser-tab");
	expect(handler).toBeDefined();
	handler!({ payload });
}

beforeEach(() => {
	(window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
	tauri.handlers.clear();
	tauri.calls.length = 0;
	tauri.replies.clear();
	tauri.label = "main";
	resetBrowserPanel();
});

afterEach(() => {
	delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe("normalizeAddress", () => {
	const SEARCH = "https://duckduckgo.com/?q=";
	it.each([
		["example.com", "https://example.com"],
		["  example.com/path?q=1#top  ", "https://example.com/path?q=1#top"],
		["sub.example.co.uk:8443/x", "https://sub.example.co.uk:8443/x"],
		["bücher.de", "https://bücher.de"],
		["192.168.1.20:8080", "https://192.168.1.20:8080"],
		["localhost:8791", "http://localhost:8791"],
		["localhost", "http://localhost"],
		["localhost:5173/app", "http://localhost:5173/app"],
		["127.0.0.1", "http://127.0.0.1"],
		["127.0.0.1:8000/docs", "http://127.0.0.1:8000/docs"],
		["http://example.com", "http://example.com"],
		["HTTPS://Example.com/A", "HTTPS://Example.com/A"],
		["https://localhost:8791", "https://localhost:8791"],
		["weather in atlanta", `${SEARCH}weather%20in%20atlanta`],
		["example.com/a b", `${SEARCH}example.com%2Fa%20b`],
		["svelte", `${SEARCH}svelte`],
		["3.14", `${SEARCH}3.14`],
		["javascript:alert(1)", `${SEARCH}javascript%3Aalert(1)`],
		["file:///etc/hosts", "file:///etc/hosts"],
		["/Users/me/site/index.html", "file:///Users/me/site/index.html"],
		["/Users/me/My Site/a.html", "file:///Users/me/My%20Site/a.html"],
		["about:blank", "about:blank"],
		["ftp://example.com", `${SEARCH}ftp%3A%2F%2Fexample.com`],
		["c++ & rust?", `${SEARCH}c%2B%2B%20%26%20rust%3F`],
	])("%s → %s", (typed, sent) => {
		expect(normalizeAddress(typed)).toBe(sent);
	});

	it("sends nothing for an empty field", () => {
		expect(normalizeAddress("")).toBeNull();
		expect(normalizeAddress("   ")).toBeNull();
	});
});

describe("tabIdFor", () => {
	it("is the chat's own session id", () => {
		expect(tabIdFor(CHAT)).toBe(CHAT);
	});

	it("is none with no chat, or for a chat on another computer", () => {
		expect(tabIdFor(null)).toBeNull();
		expect(tabIdFor(`${CHAT}:mch_0123456789ab`)).toBeNull();
	});
});

describe("shouldAutoOpen", () => {
	it("opens for the model's first page in this window's chat", () => {
		expect(shouldAutoOpen(event({ opened_by: "model" }), CHAT)).toBe(true);
	});

	it.each([
		["the person opened it", event({ opened_by: "person" }), CHAT],
		["a later update to the tab", event({ opened_by: null }), CHAT],
		["another chat's tab", event({ opened_by: "model", tab: OTHER }), CHAT],
		["no chat showing", event({ opened_by: "model" }), null],
		["the tab closed", event({ opened_by: "model", closed: true }), CHAT],
	])("does not open when %s", (_why, ev, current) => {
		expect(shouldAutoOpen(ev, current)).toBe(false);
	});
});

describe("applyTabEvent", () => {
	it("adds a tab, then updates it in place", () => {
		applyTabEvent(event({ loading: true, title: "" }));
		expect(browserPanel.tabs[CHAT]).toMatchObject({ loading: true, title: "" });
		applyTabEvent(event({ url: "https://example.com/next", title: "Next", window: "main" }));
		expect(browserPanel.tabs[CHAT]).toEqual({
			tab: CHAT,
			url: "https://example.com/next",
			title: "Next",
			loading: false,
			window: "main",
			stopped: false,
			downloads: [],
		});
	});

	it("removes a closed tab", () => {
		applyTabEvent(event());
		applyTabEvent(event({ tab: OTHER }));
		applyTabEvent(event({ closed: true }));
		expect(Object.keys(browserPanel.tabs)).toEqual([OTHER]);
	});
});

describe("startBrowserPanel", () => {
	function start(current: string | null = CHAT) {
		const opened: string[] = [];
		const stop = startBrowserPanel({ currentTab: () => current, openPane: () => opened.push("browser") });
		return { opened, stop };
	}

	it("does nothing outside the app", async () => {
		delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
		start();
		await settle();
		expect(tauri.handlers.size).toBe(0);
		expect(tauri.calls).toEqual([]);
	});

	it("loads the host's tabs, then follows its events", async () => {
		tauri.replies.set("browser_tabs", () => [{ tab: OTHER, url: "https://a.test/", title: "A", loading: false, window: null }]);
		start();
		await settle();
		expect(browserPanel.available).toBe(true);
		expect(browserPanel.windowLabel).toBe("main");
		expect(Object.keys(browserPanel.tabs)).toEqual([OTHER]);
		emit(event({ opened_by: "person" }));
		expect(browserPanel.tabs[CHAT]?.title).toBe("Example");
		emit(event({ tab: OTHER, closed: true }));
		expect(browserPanel.tabs[OTHER]).toBeUndefined();
	});

	it("opens Browser for the model's first page in this window's chat only", async () => {
		const { opened } = start(CHAT);
		await settle();
		emit(event({ tab: OTHER, opened_by: "model" }));
		emit(event({ opened_by: "person" }));
		emit(event({ opened_by: null }));
		expect(opened).toEqual([]);
		emit(event({ opened_by: "model" }));
		expect(opened).toEqual(["browser"]);
	});

	it("tells listeners about every event, with the window it is shown in", async () => {
		const seen: Array<string | null> = [];
		onTabEvent((ev) => seen.push(ev.window));
		start();
		await settle();
		emit(event({ window: "other" }));
		emit(event({ window: null }));
		expect(seen).toEqual(["other", null]);
	});

	it("carries the host's stopped flag and downloads, and ignores what is not a path", async () => {
		start();
		await settle();
		emit({ ...event(), stopped: true, downloads: ["/Users/me/Downloads/a.pdf", 7, null] });
		expect(browserPanel.tabs[CHAT]).toMatchObject({ stopped: true, downloads: ["/Users/me/Downloads/a.pdf"] });
		emit({ ...event(), stopped: "yes", downloads: "a.pdf" });
		expect(browserPanel.tabs[CHAT]).toMatchObject({ stopped: false, downloads: [] });
	});

	it("ignores a payload with no tab", async () => {
		start();
		await settle();
		emit({ url: "https://example.com/" });
		emit(null);
		expect(browserPanel.tabs).toEqual({});
	});

	it("keeps an event that arrived while the list was on its way", async () => {
		let answer: (tabs: unknown) => void = () => {};
		tauri.replies.set("browser_tabs", () => new Promise((resolve) => (answer = resolve)));
		start();
		await settle();
		emit(event({ tab: OTHER, closed: true }));
		emit(event({ title: "Newer" }));
		answer([
			{ tab: OTHER, url: "https://a.test/", title: "Stale", loading: false, window: null },
			{ tab: CHAT, url: "https://example.com/", title: "Stale", loading: false, window: null },
		]);
		await settle();
		expect(browserPanel.tabs[OTHER]).toBeUndefined();
		expect(browserPanel.tabs[CHAT]?.title).toBe("Newer");
	});

	it("parks a tab still shown in this window from before the page loaded", async () => {
		tauri.replies.set("browser_tabs", () => [
			{ tab: CHAT, url: "https://a.test/", title: "A", loading: false, window: "main" },
			{ tab: OTHER, url: "https://b.test/", title: "B", loading: false, window: "second" },
		]);
		start();
		await settle();
		const parks = tauri.calls.filter(([cmd]) => cmd === "browser_park");
		expect(parks).toEqual([["browser_park", { tab: CHAT }]]);
	});

	it("leaves a tab this page has already placed", async () => {
		tauri.replies.set("browser_tabs", () => [
			{ tab: CHAT, url: "https://a.test/", title: "A", loading: false, window: "main" },
		]);
		await placeTab(CHAT, { x: 1, y: 2, width: 3, height: 4 });
		start();
		await settle();
		expect(tauri.calls.filter(([cmd]) => cmd === "browser_park")).toEqual([]);
	});

	it("marks the browser unavailable when the host does not answer", async () => {
		tauri.replies.set("browser_tabs", () => Promise.reject("unsupported"));
		start();
		await settle();
		expect(browserPanel.available).toBe(false);
	});

	it("stops listening when stopped", async () => {
		const { stop } = start();
		await settle();
		stop();
		expect(tauri.handlers.has("browser-tab")).toBe(false);
	});
});

describe("the address bar and buttons", () => {
	it("opens the normalized address in the chat's tab", async () => {
		expect(await openAddress(CHAT, "example.com")).toBe(true);
		expect(tauri.calls).toEqual([["browser_open", { tab: CHAT, url: "https://example.com" }]]);
	});

	it("sends nothing for an empty field", async () => {
		expect(await openAddress(CHAT, "  ")).toBe(false);
		expect(tauri.calls).toEqual([]);
	});

	it("says so, in plain English, when the host refuses the address", async () => {
		tauri.replies.set("browser_open", () => Promise.reject("bad_request"));
		expect(await openAddress(CHAT, "https://example.com")).toBe(false);
		expect(browserPanel.notice).toEqual({ tab: CHAT, text: "That is not an address the browser can open." });
		expect(await openAddress(CHAT, "example.org")).toBe(false);
		tauri.replies.delete("browser_open");
		await openAddress(CHAT, "example.org");
		expect(browserPanel.notice).toBeNull();
	});

	it("sends back, forward and reload", async () => {
		await goTab(CHAT, "back");
		await goTab(CHAT, "forward");
		await goTab(CHAT, "reload");
		expect(tauri.calls).toEqual([
			["browser_go", { tab: CHAT, action: "back" }],
			["browser_go", { tab: CHAT, action: "forward" }],
			["browser_go", { tab: CHAT, action: "reload" }],
		]);
	});

	it("sends the person's Stop and Resume for the chat's tab", async () => {
		await setTabStopped(CHAT, true);
		await setTabStopped(CHAT, false);
		expect(tauri.calls).toEqual([
			["browser_stop", { tab: CHAT, stopped: true }],
			["browser_stop", { tab: CHAT, stopped: false }],
		]);
	});

	it("drops a tab the host says is not open", async () => {
		applyTabEvent(event());
		tauri.replies.set("browser_go", () => Promise.reject("no_tab"));
		expect(await goTab(CHAT, "reload")).toBe(false);
		expect(browserPanel.tabs[CHAT]).toBeUndefined();
		expect(browserPanel.notice).toBeNull();
	});
});
