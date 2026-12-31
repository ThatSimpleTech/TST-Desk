// @vitest-environment jsdom
//
// The phone's bars in the look's colours (TD-5567): what the page answers the
// Android app, and when it says that something changed. That the parts really
// have these grounds in each look is for a browser to say, not for jsdom.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { barColours, startPhoneBars } from "./phone-bars";
import { stampLook } from "./looks";

interface Scope {
	TstDeskBars?: { changed?: () => void };
	__tstDeskBars?: () => unknown;
}
const scope = window as unknown as Scope;
const root = document.documentElement;
let stop = (): void => {};
let darkListeners: Set<() => void>;

/** A window: the frame's ground, then the parts as given. */
function draw(parts: string, frame = "transparent"): void {
	document.body.innerHTML = `<main style="background: ${frame}">${parts}</main>`;
}
const frames = (): Promise<void> => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));

beforeEach(() => {
	darkListeners = new Set();
	vi.stubGlobal("matchMedia", () => ({
		matches: false,
		addEventListener: (_: string, run: () => void) => darkListeners.add(run),
		removeEventListener: (_: string, run: () => void) => darkListeners.delete(run),
	}));
	root.style.background = "#ffffff";
	stampLook("modern");
});

afterEach(() => {
	stop();
	stop = () => {};
	delete scope.TstDeskBars;
	delete scope.__tstDeskBars;
	vi.unstubAllGlobals();
	document.body.replaceChildren();
	for (const name of ["style", "data-look", "data-theme"]) root.removeAttribute(name);
});

describe("what the page answers", () => {
	it("is the ground of the header, of the line at the foot, and its own", () => {
		draw(
			`<header data-part="header" style="background: #1f3f6e"></header>
			 <div data-part="composer" style="background: #ffffff"></div>
			 <div data-part="foot" style="background: #d4d0c7"></div>`,
		);
		expect(barColours()).toEqual({ top: "#1f3f6e", foot: "#d4d0c7", page: "#ffffff" });
	});

	it("takes the message box where a look has no line at the foot", () => {
		draw(
			`<header data-part="header" style="background: #cf8f35"></header>
			 <div data-part="composer-slot"><div data-part="composer" style="background: #0f0b05"></div></div>`,
		);
		expect(barColours()).toMatchObject({ top: "#cf8f35", foot: "#0f0b05" });
	});

	it("takes its own ground at the foot of a page that has neither", () => {
		draw('<header data-part="header" style="background: #1f3f6e"></header>');
		expect(barColours()).toEqual({ top: "#1f3f6e", foot: "#ffffff", page: "#ffffff" });
	});

	it("looks behind a part that has no solid ground of its own", () => {
		draw(
			`<header data-part="header" style="background: rgb(0 0 0 / 0.5)"></header>
			 <div data-part="foot"></div>`,
			"#efefef",
		);
		expect(barColours()).toMatchObject({ top: "#efefef", foot: "#efefef" });
	});

	it("is plain in Classic, whatever is drawn", () => {
		stampLook("classic");
		expect(barColours()).toBe("plain");
	});

	it("is nothing while the window has not drawn its header", () => {
		draw("");
		expect(barColours()).toBeNull();
	});
});

describe("telling the Android app", () => {
	const header = '<header data-part="header" style="background: #111111"></header>';

	it("does nothing where there is no such app, or an older one", () => {
		for (const bars of [undefined, {}]) {
			scope.TstDeskBars = bars;
			startPhoneBars()();
			expect(scope.__tstDeskBars).toBeUndefined();
			expect(darkListeners.size).toBe(0);
		}
	});

	it("speaks at the start and after a change of look, of theme and of the system's theme", async () => {
		const changed = vi.fn();
		scope.TstDeskBars = { changed };
		draw(header);
		stop = startPhoneBars();
		await frames();
		expect(changed).toHaveBeenCalledTimes(1);
		expect(changed).toHaveBeenCalledWith();
		expect(scope.__tstDeskBars?.()).toMatchObject({ top: "#111111" });

		stampLook("classic");
		await frames();
		expect(changed).toHaveBeenCalledTimes(2);
		expect(scope.__tstDeskBars?.()).toBe("plain");

		root.setAttribute("data-theme", "dark");
		await frames();
		expect(changed).toHaveBeenCalledTimes(3);

		for (const run of darkListeners) run();
		await frames();
		expect(changed).toHaveBeenCalledTimes(4);
	});

	it("is silent once stopped", async () => {
		const changed = vi.fn();
		scope.TstDeskBars = { changed };
		draw(header);
		const off = startPhoneBars();
		await frames();
		off();
		stampLook("retro");
		await frames();
		expect(changed).toHaveBeenCalledTimes(1);
		expect(scope.__tstDeskBars).toBeUndefined();
		expect(darkListeners.size).toBe(0);
	});
});
