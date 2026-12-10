// @vitest-environment jsdom
//
// Resizable left rail with snap-to-icons collapse:
// - Dragging the divider resizes the rail smoothly and persists the width.
// - Dragging below COLLAPSE_THRESHOLD_PX collapses into the 48px icon strip
//   while remembering the previous expanded width.
// - The divider stays mounted in icon mode so dragging right expands it again.
// - Keyboard ArrowLeft at min width collapses to icons; ArrowRight expands.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<Record<string, unknown>>()),
	onEvent: () => () => {},
	onConnectionState: () => () => {},
	sendToDaemon: () => true,
}));

import SessionRail from "./components/SessionRail.svelte";
import {
	COLLAPSED_RAIL_PX,
	COLLAPSE_THRESHOLD_PX,
	DEFAULT_RAIL_PX,
	MIN_RAIL_PX,
	RAIL_STORAGE_KEY,
} from "./rail-width";
import { COLLAPSED_STORAGE_KEY, resetSessions, sessions } from "./sessions.svelte.js";

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;

function separator(): HTMLElement {
	const el = target.querySelector<HTMLElement>('[role="separator"][aria-label="Session rail width"]');
	if (!el) throw new Error("resize separator not found");
	return el;
}

function rail(): HTMLElement {
	const el = target.querySelector<HTMLElement>("aside.rail");
	if (!el) throw new Error("rail not found");
	return el;
}

function pointer(type: string, clientX: number): Event {
	const ev = new Event(type, { bubbles: true, cancelable: true }) as PointerEvent;
	Object.defineProperty(ev, "clientX", { value: clientX });
	Object.defineProperty(ev, "pointerId", { value: 1 });
	return ev;
}

beforeEach(() => {
	window.localStorage.clear();
	Object.defineProperty(window, "innerWidth", { value: 1400, configurable: true });
	resetSessions();
	target = document.createElement("div");
	document.body.appendChild(target);
	component = mount(SessionRail, { target });
	flushSync();
});

afterEach(() => {
	if (component !== null) unmount(component);
	component = null;
	target.remove();
	resetSessions();
});

describe("SessionRail resize and icon-only collapse", () => {
	it("drags wider and persists the new width", () => {
		const sep = separator();
		sep.dispatchEvent(pointer("pointerdown", DEFAULT_RAIL_PX));
		window.dispatchEvent(pointer("pointermove", 340));
		flushSync();
		expect(sessions.collapsed).toBe(false);
		expect(rail().style.flexBasis).toBe("340px");
		window.dispatchEvent(pointer("pointerup", 340));
		flushSync();
		expect(window.localStorage.getItem(RAIL_STORAGE_KEY)).toBe("340");
		expect(window.localStorage.getItem(COLLAPSED_STORAGE_KEY)).toBe("0");
	});

	it("collapses to icons when dragged below threshold and restores width when expanded", () => {
		const sep = separator();
		sep.dispatchEvent(pointer("pointerdown", DEFAULT_RAIL_PX));
		window.dispatchEvent(pointer("pointermove", COLLAPSE_THRESHOLD_PX - 20));
		flushSync();
		expect(sessions.collapsed).toBe(true);
		expect(rail().classList.contains("collapsed")).toBe(true);
		expect(sep.getAttribute("aria-valuenow")).toBe(String(COLLAPSED_RAIL_PX));
		// Icon-only controls are shown while the resize handle remains reachable.
		expect(target.querySelector('button[aria-label="Show sessions"]')).not.toBeNull();
		expect(target.querySelector('[role="separator"][aria-label="Session rail width"]')).not.toBeNull();

		window.dispatchEvent(pointer("pointerup", COLLAPSE_THRESHOLD_PX - 20));
		flushSync();
		expect(window.localStorage.getItem(COLLAPSED_STORAGE_KEY)).toBe("1");

		// Clicking Show sessions restores the comfortable pre-drag width, not MIN_RAIL_PX.
		target.querySelector<HTMLButtonElement>('button[aria-label="Show sessions"]')?.click();
		flushSync();
		expect(sessions.collapsed).toBe(false);
		expect(rail().style.flexBasis).toBe(`${DEFAULT_RAIL_PX}px`);
	});

	it("expands back out when dragged right from the collapsed icon strip", () => {
		const sep = separator();
		// Double-click collapses into icons.
		sep.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
		flushSync();
		expect(sessions.collapsed).toBe(true);

		// Drag right past the collapse threshold from icon mode.
		separator().dispatchEvent(pointer("pointerdown", COLLAPSED_RAIL_PX));
		window.dispatchEvent(pointer("pointermove", 280));
		flushSync();
		expect(sessions.collapsed).toBe(false);
		expect(rail().style.flexBasis).toBe("280px");
		window.dispatchEvent(pointer("pointerup", 280));
		flushSync();
		expect(window.localStorage.getItem(COLLAPSED_STORAGE_KEY)).toBe("0");
		expect(window.localStorage.getItem(RAIL_STORAGE_KEY)).toBe("280");
	});

	it("collapses on ArrowLeft at minimum width and expands on ArrowRight", () => {
		const sep = separator();
		// Shrink to MIN_RAIL_PX via drag first.
		sep.dispatchEvent(pointer("pointerdown", DEFAULT_RAIL_PX));
		window.dispatchEvent(pointer("pointermove", MIN_RAIL_PX));
		window.dispatchEvent(pointer("pointerup", MIN_RAIL_PX));
		flushSync();
		expect(rail().style.flexBasis).toBe(`${MIN_RAIL_PX}px`);

		// One more ArrowLeft collapses to icons.
		sep.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
		flushSync();
		expect(sessions.collapsed).toBe(true);
		expect(window.localStorage.getItem(COLLAPSED_STORAGE_KEY)).toBe("1");

		// ArrowRight expands back out.
		separator().dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
		flushSync();
		expect(sessions.collapsed).toBe(false);
		expect(window.localStorage.getItem(COLLAPSED_STORAGE_KEY)).toBe("0");
	});
});
