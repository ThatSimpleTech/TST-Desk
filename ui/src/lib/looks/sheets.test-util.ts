// Tests read the token sheets the way the browser lays them over each other
// (TD-5567): tokens.css, then the look's own files in the order app.css
// imports them. The first of them has a light block and two dark ones; a later
// one may have. `palette("retro", "dark")` is what a window in that look and
// theme computes.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { LOOK_IDS, type LookId } from "./looks";

export type Theme = "light" | "dark";
export type Tokens = Record<string, string>;

function sheet(path: string): string {
	return readFileSync(resolve(process.cwd(), path), "utf-8");
}

/** The declarations of the rule opened by `selector`, as token → value. */
export function tokensIn(css: string, selector: string): Tokens {
	const at = css.indexOf(selector);
	if (at < 0) throw new Error(`no rule for ${selector}`);
	const open = css.indexOf("{", at);
	const body = css.slice(open + 1, css.indexOf("}", open)).replace(/\/\*[\s\S]*?\*\//g, "");
	const out: Tokens = {};
	for (const m of body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) out[m[1]] = m[2].replace(/\s+/g, " ").trim();
	return out;
}

/** The three blocks of tokens: what holds in both themes, dark because the
 *  system is, dark because the person chose it. */
export interface Sheet {
	css: string;
	light: Tokens;
	media: Tokens;
	forced: Tokens;
}

/** One sheet out of the files that make it, a later file over an earlier. What
 *  a phone changes is indented in its `@media` and not meant here, so a block
 *  has to start its line; the dark one by the system is always in one. */
function read(paths: string[], root: string): Sheet {
	const files = paths.map((path) => `\n${sheet(path)}`);
	const block = (selector: string): Tokens => {
		const has = files.filter((css) => css.includes(selector));
		if (has.length === 0) throw new Error(`no rule for ${selector}`);
		return Object.assign({}, ...has.map((css) => tokensIn(css, selector)));
	};
	return {
		css: files.join("\n"),
		light: block(`\n${root} {`),
		media: block(`${root}:not([data-theme="light"]) {`),
		forced: block(`\n${root}[data-theme="dark"] {`),
	};
}

export const BASE = read(["src/lib/tokens.css"], ":root");

/** The looks with files of their own. Classic is the base. */
export const OWN_LOOKS = LOOK_IDS.filter((id) => id !== "classic");

/** A look's own files, as app.css imports them: retro.css, then
 *  retro-pages.css. */
export function sheetFiles(id: LookId): string[] {
	const imports = [...sheet("src/app.css").matchAll(/^@import '\.\/(lib\/looks\/([a-z]+)(?:-[a-z]+)*\.css)' [^;]+;/gm)];
	return imports.filter((m) => m[2] === id).map((m) => `src/${m[1]}`);
}

export const LOOK_SHEETS = Object.fromEntries(
	OWN_LOOKS.map((id) => [id, read(sheetFiles(id), `:root[data-look="${id}"]`)]),
) as Record<LookId, Sheet>;

export function palette(look: LookId, theme: Theme): Tokens {
	const own = look === "classic" ? null : LOOK_SHEETS[look];
	return {
		...BASE.light,
		...(theme === "dark" ? BASE.forced : {}),
		...own?.light,
		...(theme === "dark" ? own?.forced : {}),
	};
}

/** Every look in every theme, by the name a failing test should show. */
export const PALETTES: { look: LookId; theme: Theme; name: string; tokens: Tokens }[] = LOOK_IDS.flatMap((look) =>
	(["light", "dark"] as const).map((theme) => ({
		look,
		theme,
		name: `${look} ${theme}`,
		tokens: palette(look, theme),
	})),
);

/** A token's value with every `var(--…)` in it followed to the end. */
export function valueOf(tokens: Tokens, name: string): string {
	const value = tokens[name];
	if (value === undefined) throw new Error(`no token ${name}`);
	return value.replace(/var\((--[\w-]+)\)/g, (_, inner: string) => valueOf(tokens, inner));
}

/** Relative luminance of a #rrggbb colour (WCAG 2.x). */
function luminance(hex: string): number {
	if (!/^#[0-9a-f]{6}$/i.test(hex)) throw new Error(`not #rrggbb: ${hex}`);
	const n = parseInt(hex.slice(1), 16);
	const [r, g, b] = [16, 8, 0].map((shift) => {
		const c = ((n >> shift) & 255) / 255;
		return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
	});
	return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a: string, b: string): number {
	const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
	return (hi + 0.05) / (lo + 0.05);
}
