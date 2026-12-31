// @vitest-environment jsdom
//
// Settings → Appearance (TD-5567): the look on top as three picture tiles,
// worked like the background's (a click or the arrow keys pick, Tab leaves the
// group), then the theme under its own small title, then the background, which
// shows the choice of the look being worn.

import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import SettingsPane from "./components/SettingsPane.svelte";
import { BACKGROUND_KEY } from "./backgrounds/prefs";
import { loadBackground } from "./backgrounds/store.svelte.js";
import { LOOK_KEY, LOOKS } from "./looks/looks";
import { loadLook, look } from "./looks/store.svelte.js";
import { settings } from "./settings.svelte.js";

let pane: ReturnType<typeof mount>;

const page = (): HTMLElement => document.querySelector<HTMLElement>("[data-page='appearance']") as HTMLElement;

function group(name: string): HTMLElement {
	const found = [...page().querySelectorAll<HTMLElement>("[role='radiogroup']")].find((g) => {
		const label = g.getAttribute("aria-label") ?? document.getElementById(g.getAttribute("aria-labelledby") ?? "")?.textContent;
		return label === name;
	});
	if (!found) throw new Error(`no group ${name}`);
	return found;
}

const tiles = (): HTMLButtonElement[] => [...group("Look").querySelectorAll<HTMLButtonElement>("[role='radio']")];

function tile(name: string): HTMLButtonElement {
	const found = tiles().find((t) => t.getAttribute("aria-label") === name);
	if (!found) throw new Error(`no tile ${name}`);
	return found;
}

const chosen = (name: string): string[] =>
	[...group(name).querySelectorAll("[aria-checked='true']")].map((t) => t.getAttribute("aria-label") ?? t.textContent ?? "");

function press(key: string): void {
	document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
	flushSync();
}

beforeEach(() => {
	localStorage.clear();
	loadLook();
	loadBackground();
	settings.open = true;
	settings.section = "appearance";
	pane = mount(SettingsPane, { target: document.body });
	flushSync();
});

afterEach(() => {
	void unmount(pane);
	settings.open = false;
	document.body.replaceChildren();
});

describe("the look tiles", () => {
	it("are Modern, Classic and Retro, each with a picture, Modern chosen on a fresh device", () => {
		expect(tiles().map((t) => t.getAttribute("aria-label"))).toEqual(["Modern", "Classic", "Retro"]);
		for (const t of tiles()) expect(t.querySelector("svg")).not.toBeNull();
		expect(chosen("Look")).toEqual(["Modern"]);
	});

	it("switch and save on a click, and say in one line what the look is", () => {
		tile("Retro").click();
		flushSync();
		expect(look.current).toBe("retro");
		expect(localStorage.getItem(LOOK_KEY)).toBe("retro");
		expect(chosen("Look")).toEqual(["Retro"]);
		const line = document.getElementById(group("Look").getAttribute("aria-describedby") ?? "");
		expect(line?.textContent).toBe(LOOKS.find((l) => l.id === "retro")?.blurb);
	});

	it("move with the arrow keys, wrapping, and are one stop for Tab", () => {
		tile("Modern").focus();
		press("ArrowRight");
		expect(chosen("Look")).toEqual(["Classic"]);
		expect(document.activeElement).toBe(tile("Classic"));
		press("ArrowLeft");
		press("ArrowLeft");
		expect(chosen("Look")).toEqual(["Retro"]);
		expect(tiles().filter((t) => t.tabIndex === 0)).toEqual([tile("Retro")]);
	});
});

describe("the page", () => {
	it("goes look, theme, background, each under its own title", () => {
		const order = ["Look", "Theme", "Background"].map(group);
		expect(order[0].compareDocumentPosition(order[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		expect(order[1].compareDocumentPosition(order[2]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		const titles = [...page().querySelectorAll("p")].map((p) => p.textContent?.trim());
		for (const title of ["Look", "Theme", "Background"]) expect(titles).toContain(title);
	});

	it("shows the background of the look being worn", () => {
		localStorage.setItem(BACKGROUND_KEY, "galaxy");
		expect(chosen("Background")).toEqual(["Off"]);
		tile("Classic").click();
		flushSync();
		expect(chosen("Background")).toEqual(["Galaxy"]);
	});
});

// The looks find these by their part, not by their place or their name.
describe("what the looks set apart in Settings", () => {
	const part = (name: string): HTMLElement[] => [...document.querySelectorAll<HTMLElement>(`[data-part~="${name}"]`)];

	it("marks the first page of every group in the menu after the first", () => {
		expect(part("settings-nav-item").length).toBeGreaterThan(10);
		expect(part("settings-nav-group").map((item) => item.textContent)).toEqual([
			"Phones and devices", "Engine", "Audit", "MCP servers", "Configuration",
		]);
	});
});
