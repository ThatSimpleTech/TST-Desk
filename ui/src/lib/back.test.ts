// @vitest-environment jsdom
//
// TD-5535: Android's Back closes what is open, one layer per press, and says
// so; the phone app leaves only when nothing was open. It never answers a
// card and never stops a turn.

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { goBack, installBack, isBackPress, type BackStep } from "./back";
import { modal } from "./modal";

const SHELL = readFileSync(
	resolve(dirname(fileURLToPath(import.meta.url)), "components/AppShell.svelte"),
	"utf-8",
);

function step(open: boolean): BackStep & { isOpen: boolean } {
	const layer = {
		isOpen: open,
		open: () => layer.isOpen,
		close: () => {
			layer.isOpen = false;
		},
	};
	return layer;
}

function add(html: string): HTMLElement {
	document.body.insertAdjacentHTML("beforeend", html);
	return document.body.lastElementChild as HTMLElement;
}

afterEach(() => {
	document.body.replaceChildren();
});

describe("goBack", () => {
	it("says no from the bare chat, so the app is left the way Android does it", () => {
		expect(goBack([])).toBe(false);
		expect(goBack([step(false)])).toBe(false);
	});

	it("closes one layer per press: the dialog on top, the one under it, then the pane", () => {
		const pane = step(true);
		const closed: string[] = [];
		for (const name of ["settings", "pair"]) {
			const node = add('<div aria-modal="true"><button>Close</button></div>');
			const held = modal(node, {
				onclose: () => {
					closed.push(name);
					held.destroy();
					node.remove();
				},
			});
		}
		expect(goBack([pane])).toBe(true);
		expect(closed).toEqual(["pair"]);
		expect(goBack([pane])).toBe(true);
		expect(closed).toEqual(["pair", "settings"]);
		expect(pane.isOpen).toBe(true);
		expect(goBack([pane])).toBe(true);
		expect(pane.isOpen).toBe(false);
		expect(goBack([pane])).toBe(false);
	});

	it("closes an open menu the way Escape does, before the pane", () => {
		const pane = step(true);
		let menuOpen = true;
		const onKey = (event: KeyboardEvent): void => {
			if (event.key !== "Escape" || !menuOpen) return;
			event.preventDefault();
			menuOpen = false;
		};
		document.addEventListener("keydown", onKey);
		expect(goBack([pane])).toBe(true);
		expect(menuOpen).toBe(false);
		expect(pane.isOpen).toBe(true);
		document.removeEventListener("keydown", onKey);
	});

	it("does not answer the card or stop the turn that has the focus", () => {
		const onCard = vi.fn();
		const card = add('<article tabindex="-1"><button>Deny</button></article>');
		card.addEventListener("keydown", onCard, true);
		(card.firstElementChild as HTMLElement).focus();
		const seen: boolean[] = [];
		const onWindow = (event: KeyboardEvent): void => {
			seen.push(isBackPress(event));
		};
		window.addEventListener("keydown", onWindow);
		expect(goBack([])).toBe(false);
		window.removeEventListener("keydown", onWindow);
		expect(onCard).not.toHaveBeenCalled();
		expect(seen).toEqual([true]);
		expect(isBackPress(new KeyboardEvent("keydown", { key: "Escape" }))).toBe(false);
		// The shell asks before it calls the composer focused.
		expect(SHELL).toMatch(/composerFocused:\s*!isBackPress\(event\) &&/);
	});

	it("closes nothing under a dialog that cannot be closed", () => {
		const pane = step(true);
		add('<div role="dialog" aria-modal="true"></div>');
		expect(goBack([pane])).toBe(false);
		expect(pane.isOpen).toBe(true);
	});
});

describe("installBack", () => {
	it("gives the phone app one function that answers true or false, and takes it away", () => {
		const scope: { __tstDeskOnBack?: () => boolean } = {};
		const pane = step(true);
		const off = installBack([pane], scope);
		expect(scope.__tstDeskOnBack?.()).toBe(true);
		expect(scope.__tstDeskOnBack?.()).toBe(false);
		off();
		expect(scope.__tstDeskOnBack).toBeUndefined();
	});
});
