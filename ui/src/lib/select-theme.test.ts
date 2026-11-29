// TD-5408 (PKGUI-02, the UI inspection of 2026-11-28): the app's dropdowns
// kept the engine's native look, and WebKitGTK paints that with the
// desktop's GTK theme. With the app's theme opposite the desktop's, a select
// read at 1.03:1 (Dark) or 1.44:1 (Light). The app draws every select from
// its own tokens now, and a picked theme sets `color-scheme` to match.
//
// Static: jsdom has no native widgets. The packaged Linux check shows the
// real window.

import { describe, expect, it } from "vitest";
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

const APP = readFileSync(resolve(process.cwd(), "src/app.css"), "utf-8");

/** The declarations of the first top-level rule whose selector is exactly *selector*. */
function rule(selector: string): string {
	const re = new RegExp(`(^|\\n)${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\{([^}]*)\\}`);
	const m = re.exec(APP);
	if (!m) throw new Error(`no rule for ${selector}`);
	return m[2];
}

describe("dropdowns follow the app's theme", () => {
	it("draws every select itself, from the tokens", () => {
		const body = rule("select");
		expect(body).toMatch(/(^|\s)appearance:\s*none/);
		expect(body).toMatch(/-webkit-appearance:\s*none/);
		expect(body).toContain("color: var(--color-ink)");
		expect(body).toContain("background-color: var(--color-lifted)");
		// The chevron is drawn in the tokens' ink, so it changes with the theme.
		expect(body).toContain("var(--color-ink-secondary)");
		expect(body).toMatch(/background-image:[^;]*!important/);
	});

	it("gives the open list the app's surface and ink", () => {
		const body = rule("select option");
		expect(body).toContain("color: var(--color-ink)");
		expect(body).toContain("background-color: var(--color-lifted)");
	});

	it("sets color-scheme to a picked theme, and to the OS only for System", () => {
		expect(rule(":root")).toContain("color-scheme: light dark");
		expect(rule(':root[data-theme="dark"]')).toContain("color-scheme: dark");
		expect(rule(':root[data-theme="light"]')).toContain("color-scheme: light");
	});

	it("is not undone by a component", () => {
		const root = resolve(process.cwd(), "src");
		const offenders: string[] = [];
		const walk = (dir: string): void => {
			for (const entry of readdirSync(dir, { withFileTypes: true })) {
				const path = resolve(dir, entry.name);
				if (entry.isDirectory()) walk(path);
				else if (entry.name.endsWith(".svelte") && /appearance:\s*(auto|menulist)/.test(readFileSync(path, "utf-8"))) {
					offenders.push(path);
				}
			}
		};
		walk(root);
		expect(offenders).toEqual([]);
	});
});
