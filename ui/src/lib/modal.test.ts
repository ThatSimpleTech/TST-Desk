// @vitest-environment jsdom
//
// TD-5405 (A11Y-02, the UI inspection of 2026-11-28): no modal took focus,
// trapped it, made the page behind inert, or gave it back on close. In the
// report, 0 of 40 Tab stops landed inside Settings, and closing left focus
// on the body.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	sendToDaemon: () => true,
}));

import SettingsPane from "./components/SettingsPane.svelte";
import CommandPalette from "./components/CommandPalette.svelte";
import DecisionsPane from "./components/DecisionsPane.svelte";
import { closeSettings, openSettings, resetSettings } from "./settings.svelte.js";
import { closePalette, openPalette } from "./palette-store.svelte.js";
import { closeDecisions, openDecisions } from "./decisions.svelte.js";
import { autofocus, focusables, modal } from "./modal";

let apps: ReturnType<typeof mount>[] = [];
let page: HTMLElement;
let opener: HTMLButtonElement;
let host: HTMLElement;

beforeEach(() => {
	// jsdom has no layout; the palette scrolls its highlight into view.
	Element.prototype.scrollIntoView ??= function () {};
	// The page behind: a rail button that opens the overlay, and a composer.
	page = document.createElement("main");
	page.innerHTML = '<button id="opener">Account</button><div class="composer"><textarea></textarea></div>';
	document.body.appendChild(page);
	host = document.createElement("div");
	document.body.appendChild(host);
	opener = page.querySelector("#opener")!;
	opener.focus();
});

afterEach(() => {
	for (const app of apps) unmount(app);
	apps = [];
	resetSettings();
	closePalette();
	closeDecisions();
	document.body.replaceChildren();
});

async function settle(): Promise<void> {
	flushSync();
	await tick();
	await Promise.resolve();
}

function tab(shift = false): void {
	const event = new KeyboardEvent("keydown", { key: "Tab", shiftKey: shift, bubbles: true, cancelable: true });
	(document.activeElement ?? document.body).dispatchEvent(event);
}

const overlays = [
	{ name: "Settings", component: SettingsPane, open: () => openSettings("appearance"), close: closeSettings },
	{ name: "Command palette", component: CommandPalette, open: openPalette, close: closePalette },
	{ name: "Decisions", component: DecisionsPane, open: openDecisions, close: closeDecisions },
];

describe("every modal", () => {
	for (const o of overlays) {
		it(`${o.name}: takes focus, makes the page inert, keeps Tab inside, and gives focus back`, async () => {
			apps.push(mount(o.component, { target: host }));
			o.open();
			await settle();
			const dialog = document.querySelector<HTMLElement>(`[role="dialog"][aria-label="${o.name}"]`)!;
			expect(dialog).not.toBeNull();
			expect(dialog.contains(document.activeElement)).toBe(true);
			expect(page.inert).toBe(true);
			// Tab from the last stop wraps to the first; Shift+Tab from the first to the last.
			const items = focusables(dialog);
			items.at(-1)!.focus();
			tab();
			expect(document.activeElement).toBe(items[0]);
			tab(true);
			expect(document.activeElement).toBe(items.at(-1));
			o.close();
			await settle();
			expect(page.inert).toBe(false);
			expect(document.activeElement).toBe(opener);
		});
	}

	it("focuses the palette's field first", async () => {
		apps.push(mount(CommandPalette, { target: host }));
		openPalette();
		await settle();
		expect(document.activeElement?.tagName).toBe("INPUT");
	});

	it("gives focus to the composer when the opener is gone", async () => {
		apps.push(mount(SettingsPane, { target: host }));
		openSettings("appearance");
		await settle();
		opener.remove();
		closeSettings();
		await settle();
		expect(document.activeElement).toBe(page.querySelector(".composer textarea"));
	});

	it("restores only what it made inert, and the modal under a nested one keeps focus", async () => {
		const already = document.createElement("aside");
		already.inert = true;
		document.body.appendChild(already);
		apps.push(mount(SettingsPane, { target: host }));
		openSettings("appearance");
		await settle();
		const settingsDialog = document.querySelector<HTMLElement>('[aria-label="Settings"]')!;
		const inner = document.createElement("div");
		inner.innerHTML = "<button>Inner</button>";
		document.body.appendChild(inner);
		const action = modal(inner);
		await settle();
		expect(host.inert).toBe(true);
		action.destroy();
		inner.remove();
		expect(host.inert).toBe(false);
		closeSettings();
		await settle();
		expect(already.inert).toBe(true);
		expect(settingsDialog.isConnected).toBe(false);
	});
});

describe("an inline confirm", () => {
	it("takes focus on its safe button, and gives it back on close", async () => {
		const button = document.createElement("button");
		host.appendChild(button);
		const action = autofocus(button);
		await settle();
		expect(document.activeElement).toBe(button);
		button.remove();
		action.destroy();
		await settle();
		expect(document.activeElement).toBe(opener);
	});
});
