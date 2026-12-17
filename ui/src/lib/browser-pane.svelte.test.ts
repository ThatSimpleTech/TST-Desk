// @vitest-environment jsdom
//
// TD-5471: the Browser pane as mounted. The native page draws above all HTML,
// so the pane shows it over its body only while the body is on screen and
// nothing is drawn over it, and parks it otherwise. Layout and hit testing
// are faked (jsdom has neither); the decisions and the host calls are real.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const tauri = vi.hoisted(() => ({
	handlers: new Map<string, (event: { payload: unknown }) => void>(),
	calls: [] as Array<[string, Record<string, unknown> | undefined]>,
	label: "main",
}));

vi.mock("@tauri-apps/api/core", () => ({
	invoke: async (cmd: string, args?: Record<string, unknown>) => {
		tauri.calls.push([cmd, args]);
		return cmd === "browser_tabs" ? [] : undefined;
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

import BrowserPane from "./components/BrowserPane.svelte";
import { applyTabEvent, resetBrowserPanel, startBrowserPanel } from "./browser-panel.svelte.js";
import { resetRightPane, rightPane } from "./right-pane.svelte.js";

const A = "4b0c2f4e-8d1a-4c7e-9f3a-2a1b0c9d8e7f";
const B = "9e8d7c6b-5a49-4382-a1b0-c9d8e7f6a5b4";
const RECT = { left: 600.4, top: 100.6, width: 400, height: 600 };
const PLACED = { x: 600, y: 101, width: 400, height: 600 };

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;
let frames: FrameRequestCallback[] = [];
let cover: Element | null = null;
let stopPanel: () => void = () => {};

function tab(id: string, url = "https://example.com/", over: { stopped?: boolean; downloads?: string[] } = {}): void {
	applyTabEvent({
		tab: id,
		url,
		title: "Example",
		loading: false,
		window: null,
		stopped: over.stopped ?? false,
		downloads: over.downloads ?? [],
		closed: false,
		opened_by: null,
	});
}

function page(): HTMLElement {
	return target.querySelector<HTMLElement>(".page")!;
}

/** Let observers fire, run the frame they asked for, and let the host calls go out. */
async function tick(): Promise<void> {
	flushSync();
	await Promise.resolve();
	const due = frames;
	frames = [];
	for (const frame of due) frame(0);
	for (let i = 0; i < 10; i++) await Promise.resolve();
	await new Promise((resolve) => setTimeout(resolve, 0));
}

function hostCalls(): Array<[string, Record<string, unknown> | undefined]> {
	return tauri.calls.filter(([cmd]) => cmd === "browser_place" || cmd === "browser_park");
}

function placeCall(id: string) {
	return ["browser_place", { tab: id, ...PLACED }];
}

const props = $state({ sessionId: A as string | null });

async function show(): Promise<void> {
	app = mount(BrowserPane, { target, props });
	page().getBoundingClientRect = () => ({ ...RECT, x: RECT.left, y: RECT.top, right: 1000.4, bottom: 700.6, toJSON: () => ({}) });
	await tick();
}

beforeEach(() => {
	(window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
	tauri.calls.length = 0;
	tauri.handlers.clear();
	resetBrowserPanel();
	resetRightPane();
	rightPane.tab = "browser";
	rightPane.open = true;
	props.sessionId = A;
	frames = [];
	cover = null;
	vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => frames.push(callback));
	vi.stubGlobal("cancelAnimationFrame", () => {});
	vi.stubGlobal(
		"ResizeObserver",
		class {
			observe(): void {}
			disconnect(): void {}
		},
	);
	document.elementsFromPoint = () => (cover === null ? [page(), document.body] : [cover, page(), document.body]);
	target = document.createElement("div");
	document.body.append(target);
});

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	stopPanel();
	stopPanel = () => {};
	target.remove();
	document.body.innerHTML = "";
	vi.unstubAllGlobals();
	delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe("placing the page", () => {
	it("places the chat's tab over the body's rounded rectangle", async () => {
		tab(A);
		await show();
		expect(hostCalls()).toEqual([placeCall(A)]);
	});

	it("sends nothing while the chat has no tab, and shows the empty state", async () => {
		await show();
		expect(hostCalls()).toEqual([]);
		expect(target.textContent).toContain("The model's browser shows here");
	});

	it("does not call again for an unchanged rectangle", async () => {
		tab(A);
		await show();
		window.dispatchEvent(new Event("resize"));
		await tick();
		expect(hostCalls()).toHaveLength(1);
	});

	it("parks while a menu covers the body, ignores a toast, and places again once clear", async () => {
		tab(A);
		await show();
		const toast = document.createElement("div");
		toast.setAttribute("data-browser-ignore", "");
		document.body.append(toast);
		cover = toast;
		await tick();
		expect(hostCalls()).toHaveLength(1);

		const menu = document.createElement("div");
		document.body.append(menu);
		cover = menu;
		await tick();
		expect(hostCalls().at(-1)).toEqual(["browser_park", { tab: A }]);

		menu.remove();
		cover = null;
		await tick();
		expect(hostCalls().at(-1)).toEqual(placeCall(A));
	});

	it("parks when the right pane closes", async () => {
		tab(A);
		await show();
		rightPane.open = false;
		await tick();
		expect(hostCalls().at(-1)).toEqual(["browser_park", { tab: A }]);
	});

	it("parks the old chat's tab on a chat switch, then places the new one", async () => {
		tab(A);
		tab(B);
		await show();
		props.sessionId = B;
		await tick();
		expect(hostCalls()).toEqual([placeCall(A), ["browser_park", { tab: A }], placeCall(B)]);
	});

	it("parks on unmount", async () => {
		tab(A);
		await show();
		unmount(app!);
		app = null;
		await tick();
		expect(hostCalls().at(-1)).toEqual(["browser_park", { tab: A }]);
	});

	it("places again when the host says the page is in another window, not when it is here", async () => {
		stopPanel = startBrowserPanel({ currentTab: () => A, openPane: () => {} });
		await tick();
		tab(A);
		await show();
		tauri.handlers.get("browser-tab")!({ payload: { tab: A, url: "https://example.com/", window: "main" } });
		await tick();
		expect(hostCalls()).toHaveLength(1);
		tauri.handlers.get("browser-tab")!({ payload: { tab: A, url: "https://example.com/", window: null } });
		await tick();
		expect(hostCalls()).toEqual([placeCall(A), placeCall(A)]);
	});

	it("places again after the window regains focus", async () => {
		tab(A);
		await show();
		window.dispatchEvent(new Event("focus"));
		await tick();
		document.dispatchEvent(new Event("visibilitychange"));
		await tick();
		expect(hostCalls()).toEqual([placeCall(A), placeCall(A), placeCall(A)]);
	});
});

describe("the address field", () => {
	function field(): HTMLInputElement {
		return target.querySelector<HTMLInputElement>('input[aria-label="Address"]')!;
	}

	function type(text: string): void {
		field().value = text;
		field().dispatchEvent(new Event("input", { bubbles: true }));
		flushSync();
	}

	function press(key: string): KeyboardEvent {
		const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
		field().dispatchEvent(event);
		flushSync();
		return event;
	}

	it("shows the page's address", async () => {
		tab(A, "https://example.com/start");
		await show();
		expect(field().value).toBe("https://example.com/start");
	});

	it("opens what was typed on Enter", async () => {
		await show();
		type("example.org");
		press("Enter");
		await tick();
		expect(tauri.calls).toContainEqual(["browser_open", { tab: A, url: "https://example.org" }]);
	});

	it("puts the page's address back on Escape, and keeps the key from the layers behind", async () => {
		tab(A, "https://example.com/start");
		await show();
		type("half typ");
		const escape = press("Escape");
		expect(field().value).toBe("https://example.com/start");
		expect(escape.defaultPrevented).toBe(true);
		expect(tauri.calls.some(([cmd]) => cmd === "browser_open")).toBe(false);
	});

	it("labels the toolbar buttons", async () => {
		tab(A);
		await show();
		const names = [...target.querySelectorAll("button")].map(
			(b) => b.getAttribute("aria-label") ?? b.textContent?.trim(),
		);
		expect(names).toEqual(["Back", "Forward", "Reload", "Stop"]);
	});

	it("is off for a chat on another computer", async () => {
		props.sessionId = `${A}:mch_0123456789ab`;
		await show();
		expect(field().disabled).toBe(true);
		expect(target.textContent).toContain("This chat runs on another computer");
	});
});

describe("Stop and Resume", () => {
	function stopButton(): HTMLButtonElement {
		return target.querySelector<HTMLButtonElement>("button.stop")!;
	}

	function stopCalls(): Array<[string, Record<string, unknown> | undefined]> {
		return tauri.calls.filter(([cmd]) => cmd === "browser_stop");
	}

	it("sits in the toolbar, clear of the page", async () => {
		tab(A);
		await show();
		expect(stopButton().closest('[role="toolbar"]')).not.toBeNull();
		expect(page().contains(stopButton())).toBe(false);
	});

	it("Stop asks the host to stop this chat's tab, and waits for the host to say it did", async () => {
		tab(A);
		await show();
		stopButton().click();
		await tick();
		expect(stopCalls()).toEqual([["browser_stop", { tab: A, stopped: true }]]);
		expect(stopButton().textContent?.trim()).toBe("Stop");
		expect(target.textContent).not.toContain("until you press Resume");
	});

	it("while stopped, says the model can't use the browser and offers Resume", async () => {
		tab(A, "https://example.com/", { stopped: true });
		await show();
		expect(stopButton().textContent?.trim()).toBe("Resume");
		expect(target.querySelector(".stopped")?.textContent).toContain(
			"The model can't use the browser in this chat until you press Resume.",
		);
		stopButton().click();
		await tick();
		expect(stopCalls()).toEqual([["browser_stop", { tab: A, stopped: false }]]);
	});

	it("follows the host's events", async () => {
		tab(A);
		await show();
		tab(A, "https://example.com/", { stopped: true });
		flushSync();
		expect(stopButton().textContent?.trim()).toBe("Resume");
		tab(A);
		flushSync();
		expect(stopButton().textContent?.trim()).toBe("Stop");
		expect(target.querySelector(".stopped")).toBeNull();
	});

	it("leaves the person's own browsing working while stopped", async () => {
		tab(A, "https://example.com/", { stopped: true });
		await show();
		const back = target.querySelector<HTMLButtonElement>('button[aria-label="Back"]')!;
		expect(back.disabled).toBe(false);
		expect(target.querySelector<HTMLInputElement>('input[aria-label="Address"]')!.disabled).toBe(false);
	});

	it("is off while the chat has no tab", async () => {
		await show();
		expect(stopButton().disabled).toBe(true);
	});
});

describe("downloads", () => {
	it("lists the files the tab saved, by name", async () => {
		tab(A, "https://example.com/", { downloads: ["/Users/me/Downloads/report.pdf", "/Users/me/Downloads/data.csv"] });
		await show();
		expect(target.querySelector(".downloads")?.textContent?.trim()).toBe("Downloaded: report.pdf, data.csv");
	});

	it("shows no line before anything is downloaded", async () => {
		tab(A);
		await show();
		expect(target.querySelector(".downloads")).toBeNull();
	});
});

describe("outside the app", () => {
	it("says the browser works in the TST Desk app and calls nothing", async () => {
		delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
		tab(A);
		app = mount(BrowserPane, { target, props });
		await tick();
		expect(target.textContent).toContain("The browser works in the TST Desk app.");
		expect(tauri.calls).toEqual([]);
	});
});
