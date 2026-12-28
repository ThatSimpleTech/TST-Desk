// @vitest-environment jsdom
//
// Only the sheets of the look that is on take part (TD-5567), and app.css
// lays each look in a block of its own so they can be told apart.

import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it } from "vitest";
import { useSheetsOf } from "./active-sheets";
import { LOOK_IDS, type LookId } from "./looks";
import { loadLook, setLook, startLook } from "./store.svelte.js";

const APP = `
:root { --a: 1; }
@media (min-width: 0) { :root[data-look="modern"] { --a: 2; } @media (max-width: 9px) { :root[data-look="modern"] main { top: 0; } } }
@media (min-height: 0) { @font-face { font-family: X; } :root[data-look="retro"] { --a: 3; } }
@media (max-width: 639px) { main { top: 0; } }
@media (forced-colors: active) { :root[data-look="classic"] main { top: 0; } }
`;

function page(): CSSMediaRule[] {
	const style = document.createElement("style");
	style.textContent = APP;
	document.head.append(style);
	return [...(style.sheet as CSSStyleSheet).cssRules].filter((r): r is CSSMediaRule => "media" in r);
}

const said = (blocks: CSSMediaRule[]): string[] => blocks.map((b) => b.media.mediaText);

let stop: () => void = () => {};

afterEach(() => {
	stop();
	stop = () => {};
	document.head.replaceChildren();
	localStorage.clear();
	loadLook();
});

describe("the sheets of the looks that are not on", () => {
	it.each<[LookId, string, string]>([
		["modern", "all", "not all"],
		["classic", "not all", "not all"],
		["retro", "not all", "all"],
	])("in %s", (id, modern, retro) => {
		const blocks = page();
		useSheetsOf(id);
		expect(said(blocks)).toEqual([modern, retro, "(max-width: 639px)", "(forced-colors: active)"]);
	});

	it("come back when their look is picked, and leave when the window starts", () => {
		const blocks = page();
		localStorage.setItem("tst-desk:look", "classic");
		loadLook();
		stop = startLook();
		expect(said(blocks).slice(0, 2)).toEqual(["not all", "not all"]);
		setLook("retro");
		expect(said(blocks).slice(0, 2)).toEqual(["not all", "all"]);
		setLook("modern");
		expect(said(blocks).slice(0, 2)).toEqual(["all", "not all"]);
	});
});

describe("app.css", () => {
	const imports = [...readFileSync("src/app.css", "utf8").matchAll(/^@import '\.\/lib\/looks\/([a-z]+)[a-z-]*\.css'([^;]*);/gm)];

	it("lays the sheets of a look in one block, and each look in another", () => {
		const blocks = new Map<string, Set<string>>();
		for (const [, look, condition] of imports) blocks.set(look, (blocks.get(look) ?? new Set()).add(condition.trim()));
		expect([...blocks.keys()].sort()).toEqual(LOOK_IDS.filter((id) => id !== "classic").sort());
		const conditions = [...blocks.values()].map((of) => [...of]);
		expect(conditions.every((of) => of.length === 1 && of[0] !== "")).toBe(true);
		expect(new Set(conditions.flat()).size).toBe(conditions.length);
	});
});
