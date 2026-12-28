// @vitest-environment jsdom
//
// TD-5406 (A11Y-03, the UI inspection of 2026-11-28): Escape pressed to
// close the context gauge's or the cost meter's popover, or to clear the
// session filter, fell through to the window and cancelled the running
// turn. Each layer now takes its own Escape (preventDefault, which the
// window's resolver respects) and closes; the turn is left alone.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";
import type { DaemonEventUnion } from "./protocol";

vi.mock("./chat-store.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	requestCompact: () => true,
}));
vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	sendToDaemon: () => true,
}));

import ContextGauge from "./components/ContextGauge.svelte";
import CostMeter from "./components/CostMeter.svelte";
import SessionRail from "./components/SessionRail.svelte";
import { ingestEvent, resetSession } from "./session-status.svelte.js";
import { sessions, setFilter } from "./sessions.svelte.js";
import { resolveShortcut } from "./shortcuts";

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;

beforeEach(() => {
	resetSession();
	ingestEvent({ type: "session_state", session_id: "s1", state: "running", seq: 1 } as DaemonEventUnion);
	ingestEvent({
		type: "context_usage",
		session_id: "s1",
		tier: "brain",
		used_tokens: 4900,
		context_window: 32768,
		compact_at: 24576,
		seq: 2,
	} as DaemonEventUnion);
	target = document.createElement("div");
	document.body.appendChild(target);
});

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	target.remove();
	setFilter("");
});

function escape(el: Element): KeyboardEvent {
	const event = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
	el.dispatchEvent(event);
	return event;
}

/** What the window does with that Escape during a live turn, focus not in the composer or in it. */
function windowAction(event: KeyboardEvent): string | null {
	return resolveShortcut(
		{ key: event.key, metaKey: false, ctrlKey: false, defaultPrevented: event.defaultPrevented },
		{ workspaceMenuOpen: false, paletteOpen: false, modalOpen: false, turnLive: true, composerFocused: true },
	);
}

describe("Escape closes the layer it was pressed in", () => {
	for (const [name, component, wrap, trigger] of [
		["context gauge", ContextGauge, ".gauge", "button.label"],
		["cost meter", CostMeter, ".meter", "button.cost"],
	] as const) {
		it(`closes the ${name}'s popover and leaves the turn running`, () => {
			app = mount(component as Component, { target });
			flushSync();
			const root = target.querySelector(wrap)!;
			const button = target.querySelector(trigger) as HTMLElement;
			button.focus();
			const event = escape(button);
			flushSync();
			expect(event.defaultPrevented).toBe(true);
			expect(root.className).toContain(`${wrap.slice(1)}--dismissed`);
			expect(windowAction(event)).toBeNull();
			// It opens again once focus has moved away and back.
			root.dispatchEvent(new FocusEvent("focusout", { bubbles: true, relatedTarget: document.body }));
			flushSync();
			expect(root.className).not.toContain("--dismissed");
		});
	}

	for (const [name, component, wrap] of [
		["context gauge", ContextGauge, ".gauge"],
		["cost meter", CostMeter, ".meter"],
	] as const) {
		it(`closes the ${name}'s popover open from hover alone, before the shell acts`, () => {
			// The shell's window listener is there first, as AppShell's is (re-review).
			let atWindow: string | null | undefined;
			const shell = (e: KeyboardEvent): void => {
				atWindow = windowAction(e);
			};
			window.addEventListener("keydown", shell);
			app = mount(component as Component, { target });
			flushSync();
			const root = target.querySelector(wrap)!;
			// jsdom has no pointer: say the pointer is over it.
			const matches = Element.prototype.matches;
			const spy = vi
				.spyOn(Element.prototype, "matches")
				.mockImplementation(function (this: Element, selector: string) {
					return selector === ":hover" ? this === root : matches.call(this, selector);
				});
			try {
				const event = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
				document.body.dispatchEvent(event);
				flushSync();
				expect(root.className).toContain(`${wrap.slice(1)}--dismissed`);
				expect(atWindow).toBeNull();
			} finally {
				spy.mockRestore();
				window.removeEventListener("keydown", shell);
			}
		});
	}

	it("ignores Escape once the gauge has gone, without throwing", () => {
		app = mount(ContextGauge, { target });
		flushSync();
		resetSession();
		flushSync();
		expect(target.querySelector(".gauge")).toBeNull();
		// A listener's throw is reported on window, not to the dispatcher.
		const errors: unknown[] = [];
		const record = (e: ErrorEvent): void => {
			errors.push(e.error);
			e.preventDefault();
		};
		window.addEventListener("error", record);
		const event = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
		document.body.dispatchEvent(event);
		window.removeEventListener("error", record);
		expect(errors).toEqual([]);
		expect(event.defaultPrevented).toBe(false);
	});

	it("clears the session filter first, and goes no further", () => {
		app = mount(SessionRail, { target });
		flushSync();
		const input = target.querySelector('input[aria-label="Filter sessions"]') as HTMLInputElement;
		setFilter("budget");
		flushSync();
		const first = escape(input);
		expect(first.defaultPrevented).toBe(true);
		expect(sessions.filter).toBe("");
		expect(windowAction(first)).toBeNull();
		// With nothing to clear, Escape is the window's again.
		const second = escape(input);
		expect(second.defaultPrevented).toBe(false);
	});
});

// TD-5417 (INTERACT-01 b, review): every layer handles its own Escape before
// the shell, so a held Escape closed them one by one. Its repeats are
// swallowed before any of them.
describe("a held Escape", () => {
	it("reaches no layer after the first press", async () => {
		const { swallowEscapeRepeats } = await import("./shortcuts");
		const off = swallowEscapeRepeats();
		const seen: boolean[] = [];
		const layer = document.createElement("div");
		document.body.appendChild(layer);
		layer.addEventListener("keydown", (e) => seen.push((e as KeyboardEvent).repeat));
		for (const repeat of [false, true, true]) {
			layer.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", repeat, bubbles: true, cancelable: true }));
		}
		layer.dispatchEvent(new KeyboardEvent("keydown", { key: "a", repeat: true, bubbles: true }));
		off();
		layer.remove();
		expect(seen).toEqual([false, true]);
	});
});
