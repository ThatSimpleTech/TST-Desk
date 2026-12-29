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
import DoctorPane from "./components/DoctorPane.svelte";
import PairDeviceDialog from "./components/PairDeviceDialog.svelte";
import { closeDoctor, runDoctor } from "./doctor.svelte.js";
import { closePairDialog, openPairDialog } from "./pair-device.svelte.js";
import { closeSettings, openSettings, resetSettings } from "./settings.svelte.js";
import { closePalette, openPalette } from "./palette-store.svelte.js";
import { closeDecisions, openDecisions } from "./decisions.svelte.js";
import { autofocus, closeTopModal, focusables, modal } from "./modal";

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
	closeDoctor();
	closePairDialog();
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
	{ name: "Doctor", component: DoctorPane, open: runDoctor, close: closeDoctor },
	{ name: "Pair a phone", component: PairDeviceDialog, open: openPairDialog, close: closePairDialog },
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

	// Review of TD-5405.
	it("gives focus back to the opener inside the modal underneath", async () => {
		apps.push(mount(SettingsPane, { target: host }));
		openSettings("appearance");
		await settle();
		const settingsDialog = document.querySelector<HTMLElement>('[aria-label="Settings"]')!;
		const inside = focusables(settingsDialog)[0];
		inside.focus();
		const inner = document.createElement("div");
		inner.innerHTML = "<button>Inner</button>";
		document.body.appendChild(inner);
		const action = modal(inner);
		await settle();
		expect(inner.contains(document.activeElement)).toBe(true);
		expect(host.inert).toBe(true);
		action.destroy();
		inner.remove();
		expect(document.activeElement).toBe(inside);
		expect(host.inert).toBe(false);
		expect(page.inert).toBe(true);
	});

	it("keeps the page inert when the older of two overlapping modals closes first", async () => {
		apps.push(mount(SettingsPane, { target: host }));
		openSettings("appearance");
		await settle();
		const later = document.createElement("div");
		later.innerHTML = "<button>Later</button>";
		document.body.prepend(later); // mounted earlier in the DOM, opened later
		const action = modal(later);
		await settle();
		closeSettings();
		await settle();
		expect(page.inert).toBe(true);
		expect(later.inert).toBeFalsy();
		expect(later.contains(document.activeElement)).toBe(true);
		action.destroy();
		later.remove();
		expect(page.inert).toBe(false);
	});

	it("leaves an approval notice and the toasts live, and restores only what it made inert", async () => {
		const notice = document.createElement("p");
		notice.setAttribute("data-modal-live", "");
		const already = document.createElement("aside");
		already.inert = true;
		document.body.append(notice, already);
		apps.push(mount(SettingsPane, { target: host }));
		openSettings("appearance");
		await settle();
		expect(notice.inert).toBeFalsy();
		expect(page.inert).toBe(true);
		closeSettings();
		await settle();
		expect(already.inert).toBe(true);
	});
});

describe("round 2 review of TD-5405", () => {
	it("Escape closes the modal on top, whatever order the shell knows them in", async () => {
		apps.push(mount(SettingsPane, { target: host }), mount(DecisionsPane, { target: host }));
		openSettings("appearance");
		await settle();
		openDecisions(); // over Settings, as from the palette
		await settle();
		expect(closeTopModal()).toBe(true);
		await settle();
		expect(document.querySelector('[aria-label="Decisions"]')).toBeNull();
		expect(document.querySelector('[aria-label="Settings"]')).not.toBeNull();
	});

	it("closing a modal underneath leaves focus where it is in the one on top", async () => {
		apps.push(mount(SettingsPane, { target: host }), mount(DecisionsPane, { target: host }));
		openSettings("appearance");
		await settle();
		openDecisions();
		await settle();
		const top = document.querySelector<HTMLElement>('[aria-label="Decisions"]')!;
		const here = focusables(top).at(-1)!;
		here.focus();
		closeSettings();
		await settle();
		expect(document.activeElement).toBe(here);
	});
});

describe("round 3 review of TD-5405", () => {
	it("closes Pair a phone, not Settings under it, when the shell closes the top modal", async () => {
		apps.push(mount(SettingsPane, { target: host }));
		openSettings("appearance");
		await settle();
		// Settings renders it on the computer only; here it opens over Settings.
		apps.push(mount(PairDeviceDialog, { target: host }));
		openPairDialog();
		await settle();
		expect(document.querySelector('[aria-label="Pair a phone"]')).not.toBeNull();
		expect(closeTopModal()).toBe(true);
		await settle();
		expect(document.querySelector('[aria-label="Pair a phone"]')).toBeNull();
		expect(document.querySelector('[aria-label="Settings"]')).not.toBeNull();
	});

	it("closes Settings opened over the palette before the palette", async () => {
		apps.push(mount(CommandPalette, { target: host }), mount(SettingsPane, { target: host }));
		openPalette();
		await settle();
		openSettings("appearance");
		await settle();
		expect(closeTopModal()).toBe(true);
		await settle();
		expect(document.querySelector('[aria-label="Settings"]')).toBeNull();
		expect(document.querySelector('[aria-label="Command palette"]')).not.toBeNull();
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

describe("what Tab goes round in", () => {
	it("counts a fold's heading, and leaves out what a closed fold or a locked group holds", () => {
		host.innerHTML = `
			<button id="a">A</button>
			<details><summary id="b">More</summary><button id="inside">Inside</button>
				<details open><summary id="deep">Deep</summary><button id="deeper">Deeper</button></details></details>
			<fieldset disabled><button id="locked">Locked</button></fieldset>
			<details open><summary id="c">Open</summary><button id="d">D</button></details>
			<details><summary id="last">Setup guide</summary><a href="#x" id="hidden">x</a></details>`;
		expect(focusables(host).map((el) => el.id)).toEqual(["a", "b", "c", "d", "last"]);
	});

	// On a narrow window Settings has a select in place of its list of pages. The
	// list's first button was given the focus and could not take it: Tab never
	// came into the dialog (TD-5567).
	describe("where the first control is not drawn", () => {
		let box: HTMLElement;
		let open: { destroy(): void };
		const tab = (shiftKey = false): string => {
			document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true }));
			return document.activeElement!.id;
		};

		beforeEach(async () => {
			host.innerHTML = '<div id="box" role="dialog"><nav><button id="unseen">Model</button></nav><button id="a">Close</button><button id="b">Save</button></div>';
			box = host.querySelector("#box")!;
			const nav = box.querySelector("nav")!;
			for (const el of box.querySelectorAll<HTMLElement>("*")) el.checkVisibility = () => !nav.contains(el);
			open = modal(box);
			await settle();
		});
		afterEach(() => open.destroy());

		it("the dialog itself takes the focus, without a ring", () => {
			expect(focusables(box).map((el) => el.id)).toEqual(["a", "b"]);
			expect(document.activeElement).toBe(box);
			expect(box.style.outline).toContain("none");
		});

		it("Tab goes to the first that is drawn, and round", () => {
			expect(tab()).toBe("a");
			document.getElementById("b")!.focus();
			expect(tab()).toBe("a");
			expect(tab(true)).toBe("b");
		});

		it("Shift+Tab goes to the last, and closing gives the focus back", async () => {
			expect(tab(true)).toBe("b");
			open.destroy();
			await settle();
			expect(document.activeElement).toBe(opener);
		});
	});


	describe("a row of a list that goes with the focus in it (W-FO1)", () => {
		let node: HTMLElement;
		let close: { destroy(): void };
		const row = (name: string): HTMLElement => node.querySelector<HTMLElement>(`#${name}`)!;
		const remove = (name: string): HTMLButtonElement => row(name).querySelector<HTMLButtonElement>("button:last-child")!;

		beforeEach(async () => {
			node = document.createElement("div");
			node.innerHTML =
				'<button>Close</button><h2>Saved rules</h2><div id="list"><ul>' +
				["a", "b", "c"].map((n) => `<li id="${n}"><button>Test</button><button>Remove ${n}</button></li>`).join("<!---->") +
				'</ul></div><h2>Memory</h2><button id="memory">On</button>';
			host.appendChild(node);
			close = modal(node);
			await settle();
		});

		afterEach(() => close.destroy());

		it("gives it to the next row, then to the one before, then to the heading over the list", async () => {
			remove("b").focus();
			row("b").remove();
			await settle();
			expect(document.activeElement).toBe(remove("c"));
			row("c").remove();
			await settle();
			expect(document.activeElement).toBe(remove("a"));
			// The last one takes the list along.
			node.querySelector("#list")!.innerHTML = "<p>No saved rules.</p>";
			await settle();
			expect(document.activeElement?.textContent).toBe("Saved rules");
		});

		it("takes it from nobody: another control, and what is no row", async () => {
			remove("b").focus();
			remove("a").focus();
			row("b").remove();
			await settle();
			expect(document.activeElement).toBe(remove("a"));
			row("memory").focus();
			row("memory").remove();
			await settle();
			expect(document.activeElement).toBe(document.body);
		});

		it("Tab from a control that can no longer hold it goes on from there", () => {
			const button = remove("b");
			button.focus();
			button.blur();
			button.disabled = true;
			const tab = (shiftKey: boolean): void => void document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true }));
			tab(false);
			expect(document.activeElement).toBe(row("c").querySelector("button"));
			(document.activeElement as HTMLElement).blur();
			tab(true);
			expect(document.activeElement).toBe(row("b").querySelector("button"));
		});
	});

	it("Decisions opens on the filter that is on (W-EY8)", async () => {
		openDecisions();
		apps.push(mount(DecisionsPane, { target: host }));
		await settle();
		await settle();
		expect(document.activeElement?.getAttribute("aria-pressed")).toBe("true");
		expect(document.activeElement?.textContent?.trim()).toBe("All");
	});

	it("reaches a fold that is the last thing in the dialog, both ways", () => {
		host.innerHTML = '<div id="box"><button id="a">A</button><details><summary id="last">Setup guide</summary><button>x</button></details></div>';
		const box = host.querySelector<HTMLElement>("#box")!;
		const open = modal(box);
		const tab = (shiftKey: boolean) => {
			const event = new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true });
			document.activeElement!.dispatchEvent(event);
			return event.defaultPrevented;
		};
		host.querySelector<HTMLElement>("#a")!.focus();
		// Not taken over: the browser itself goes on to the fold.
		expect(tab(false)).toBe(false);
		expect(tab(true)).toBe(true);
		expect(document.activeElement?.id).toBe("last");
		expect(tab(false)).toBe(true);
		expect(document.activeElement?.id).toBe("a");
		open.destroy();
	});
});
