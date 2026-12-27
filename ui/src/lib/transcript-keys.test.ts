// @vitest-environment jsdom
//
// TD-5410 (A11Y-04, the UI inspection of 2026-11-28): the conversation could
// not be scrolled from the keyboard, so the middle of a reply taller than
// the window was unreachable without a mouse.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	sendToDaemon: () => true,
}));

import MessageListHarness from "./components/chat/MessageList.harness.svelte";
import Composer from "./components/chat/Composer.svelte";
import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import { composerKey, scrollTarget } from "./transcript-keys";
import { BOTTOM_THRESHOLD_PX } from "./autoscroll.svelte";

/** One arrow press, as the module sets it. */
const LINE_PX = Math.max(56, BOTTOM_THRESHOLD_PX + 8);

const HEIGHT = 4000;
const VIEW = 400;
const MAX = HEIGHT - VIEW;

let apps: ReturnType<typeof mount>[] = [];
let top = MAX;

/** jsdom has no layout: give the scroller a tall reply's geometry. */
function shape(el: HTMLElement): void {
	top = MAX;
	Object.defineProperty(el, "scrollHeight", { configurable: true, get: () => HEIGHT });
	Object.defineProperty(el, "clientHeight", { configurable: true, get: () => VIEW });
	Object.defineProperty(el, "scrollTop", {
		configurable: true,
		get: () => top,
		set: (v: number) => {
			top = v;
		},
	});
}

function key(el: Element, init: KeyboardEventInit): KeyboardEvent {
	const event = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
	el.dispatchEvent(event);
	return event;
}

let scroller: HTMLElement;
let textarea: HTMLTextAreaElement;

beforeEach(async () => {
	let api: { seed: (n: number) => void } | null = null;
	apps.push(
		mount(MessageListHarness, {
			target: document.body,
			props: { onready: (next: { seed: (n: number) => void }) => (api = next) },
		}),
	);
	await tick();
	api!.seed(40);
	await tick();
	const host = document.createElement("div");
	document.body.appendChild(host);
	apps.push(mount(Composer, { target: host, props: { limits: DEFAULT_ATTACHMENT_LIMITS, onsubmit: () => {} } }));
	flushSync();
	scroller = document.querySelector(".scroll") as HTMLElement;
	textarea = document.querySelector("textarea") as HTMLTextAreaElement;
	shape(scroller);
});

afterEach(() => {
	for (const app of apps) unmount(app);
	apps = [];
	document.body.replaceChildren();
});

describe("the conversation from the keyboard", () => {
	it("is a named region that takes focus", () => {
		expect(scroller.getAttribute("role")).toBe("region");
		expect(scroller.getAttribute("aria-label")).toBe("Conversation");
		expect(scroller.tabIndex).toBe(0);
	});

	it("scrolls on its own keys, so the middle of a tall reply comes into view", () => {
		scroller.focus();
		expect(key(scroller, { key: "PageUp" }).defaultPrevented).toBe(true);
		expect(top).toBe(MAX - 360);
		key(scroller, { key: "PageUp" });
		key(scroller, { key: "ArrowUp" });
		expect(top).toBe(MAX - 720 - LINE_PX);
		expect(top).toBeGreaterThan(0);
		key(scroller, { key: "Home" });
		expect(top).toBe(0);
		key(scroller, { key: " " });
		expect(top).toBe(360);
		key(scroller, { key: "End" });
		expect(top).toBe(MAX);
	});

	it("leaves the bottom on one Arrow Up, past the auto-scroll's pin", () => {
		scroller.dispatchEvent(new Event("scroll")); // pinned at the bottom
		flushSync();
		expect(document.querySelector(".jump")).toBeNull();
		key(scroller, { key: "ArrowUp" });
		expect(MAX - top).toBeGreaterThan(BOTTOM_THRESHOLD_PX);
		// Auto-scroll let go: the jump button shows and the stream stays put.
		flushSync();
		expect(document.querySelector(".jump")?.textContent).toContain("Jump to latest");
	});

	it("takes hold of the end again with End or Page Down, though nothing moves", () => {
		for (const name of ["End", "PageDown"]) {
			scroller.dispatchEvent(new WheelEvent("wheel", { deltaY: -1 }));
			flushSync();
			expect(document.querySelector(".jump")).not.toBeNull();
			key(scroller, { key: name });
			flushSync();
			expect(top).toBe(MAX);
			expect(document.querySelector(".jump")).toBeNull();
		}
	});

	it("leaves a key on a button inside a message to that button", () => {
		const inner = document.createElement("button");
		scroller.querySelector(".row")?.appendChild(inner);
		expect(key(inner, { key: "PageUp" }).defaultPrevented).toBe(false);
		expect(top).toBe(MAX);
	});

	it("scrolls from the composer with Page Up and Page Down", () => {
		textarea.focus();
		expect(key(textarea, { key: "PageUp" }).defaultPrevented).toBe(true);
		expect(top).toBe(MAX - 360);
		key(textarea, { key: "PageDown" });
		expect(top).toBe(MAX);
	});

	it("scrolls to the start with Ctrl+Home only when the caret is already at the start", () => {
		textarea.value = "a draft";
		textarea.setSelectionRange(3, 3);
		expect(key(textarea, { key: "Home", ctrlKey: true }).defaultPrevented).toBe(false);
		expect(top).toBe(MAX);
		textarea.setSelectionRange(0, 0);
		expect(key(textarea, { key: "Home", ctrlKey: true }).defaultPrevented).toBe(true);
		expect(top).toBe(0);
		textarea.setSelectionRange(7, 7);
		key(textarea, { key: "End", ctrlKey: true });
		expect(top).toBe(MAX);
	});

	it("Page Up holds though the reply has grown since the chat last looked", async () => {
		Object.defineProperty(scroller, "scrollHeight", { configurable: true, get: () => HEIGHT + 60 });
		scroller.focus();
		key(scroller, { key: "PageUp" });
		await tick();
		expect(top).toBe(MAX - Math.round(VIEW * 0.9));
		expect(document.querySelector(".jump")).not.toBeNull();
	});
});

describe("scroll arithmetic", () => {
	it("clamps to the scroller's range", () => {
		const el = { scrollTop: 10, scrollHeight: 1000, clientHeight: 500 };
		expect(scrollTarget("page-up", el)).toBe(0);
		expect(scrollTarget("bottom", el)).toBe(500);
		expect(scrollTarget("line-down", { ...el, scrollTop: 490 })).toBe(500);
	});

	it("forwards nothing for an ordinary key, a selection, or Shift", () => {
		const field = { selectionStart: 0, selectionEnd: 4, value: "text" };
		expect(composerKey({ key: "a", ctrlKey: false, metaKey: false, altKey: false, shiftKey: false }, field)).toBeNull();
		expect(composerKey({ key: "Home", ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, field)).toBeNull();
		expect(composerKey({ key: "PageUp", ctrlKey: false, metaKey: false, altKey: false, shiftKey: true }, field)).toBeNull();
	});
});
