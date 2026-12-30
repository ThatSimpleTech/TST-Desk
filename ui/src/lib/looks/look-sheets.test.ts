// What the looks' own files keep to (TD-5567). tokens.test.ts asks every look
// for the same contrast and the same two dark lists; this file is about how a
// look is written: known names, every rule inside its own look, parts instead
// of a component's classes, and nothing that leaks a light value into the
// dark theme. And Classic is frozen: classic-tokens.json is tokens.css as it
// was on 2026-12-27 (commit 2284b40c), before there were looks.

import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync } from "node:fs";
import { resolve } from "node:path";
import type { LookId } from "./looks";
import { BASE, LOOK_SHEETS, OWN_LOOKS, contrast, palette, sheetFiles, valueOf, type Tokens } from "./sheets.test-util";

const read = (path: string): string => readFileSync(resolve(process.cwd(), path), "utf-8");
const bare = (css: string): string => css.replace(/\/\*[\s\S]*?\*\//g, "");

function svelteSources(dir = resolve(process.cwd(), "src")): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = `${dir}/${entry.name}`;
		if (entry.isDirectory()) return svelteSources(path);
		return entry.name.endsWith(".svelte") ? [readFileSync(path, "utf-8")] : [];
	});
}

/** Every word any component puts in a `data-part`. */
const PARTS = new Set(
	svelteSources().flatMap((source) =>
		[...source.matchAll(/\bdata-part=(?:"([^"]*)"|\{([^\n]*?)\}(?=[\s>]))|(?:part=")([^"]+)"|const part = \$derived\(([\s\S]*?)\);/g)].flatMap(
			(m) => (m[1] ?? m[2] ?? m[3] ?? m[4] ?? "").match(/[a-z][a-z0-9]*(?:-[a-z0-9]+)*/g) ?? [],
		),
	),
);

describe("Classic", () => {
	const frozen = JSON.parse(read("src/lib/looks/classic-tokens.json")) as { light: Tokens; dark: Tokens };

	it("has every token it had, with the value it had, in both themes", () => {
		const today = (from: Tokens, names: Tokens): Tokens =>
			Object.fromEntries(Object.keys(names).map((name) => [name, from[name]]));
		expect(Object.keys(frozen.light).length).toBeGreaterThan(100);
		expect(today(BASE.light, frozen.light)).toEqual(frozen.light);
		expect(today(BASE.forced, frozen.dark)).toEqual(frozen.dark);
		expect(today(BASE.media, frozen.dark)).toEqual(frozen.dark);
	});

	it.each(["light", "dark"] as const)("paints every role with what it was painted with before, %s", (theme) => {
		const tokens = palette("classic", theme);
		const value = (name: string): string => valueOf(tokens, name);
		const accent = [
			"focus", "field-focus", "control-hover", "primary", "selected", "active-mark", "active-ink",
			"link", "live", "live-ink", "ask", "ask-ink", "meter", "avatar",
		];
		for (const role of accent) expect(value(`--color-${role}`), role).toBe(value("--color-accent"));
		for (const role of ["primary-hover", "selected-hover", "link-hover"]) {
			expect(value(`--color-${role}`), role).toBe(value("--color-accent-hover"));
		}
		for (const role of ["on-primary", "on-selected", "on-avatar"]) {
			expect(value(`--color-${role}`), role).toBe(value("--color-on-accent"));
		}
		for (const fill of ["--header-bg", "--row-hover-bg", "--row-active-bg"]) {
			expect(value(fill), fill).toBe(value("--color-lifted"));
		}
		for (const fill of ["--md-code-bg", "--md-block-bg", "--md-head-bg"]) {
			expect(value(fill), fill).toBe(value("--color-sunken"));
		}
		expect(value("--focus-ring")).toBe(`2px solid ${value("--color-accent")}`);
	});

	it("keeps the sizes and shapes it had", () => {
		const tokens = palette("classic", "light");
		const shapes = {
			"--header-height": "48px", "--header-pad": "24px", "--tab-mark": "2px", "--row-pad": "4px 8px",
			"--row-mark": "2px", "--dot-size": "8px", "--chat-width": "760px", "--turn-gap": "8px", "--turn-pad": "20px",
			"--bubble-line": "none", "--md-block-pad": "16px", "--md-cell-pad": "4px 12px", "--label-case": "uppercase",
			"--label-tracking": "0.05em", "--weight-display": "500", "--weight-title": "400",
		};
		for (const [name, value] of Object.entries(shapes)) expect(valueOf(tokens, name), name).toBe(value);
		for (const name of ["--radius-pill", "--radius-round", "--radius-dot", "--radius-bar"]) {
			expect(valueOf(tokens, name), name).toBe(tokens["--radius-full"]);
		}
	});
});

describe("the files", () => {
	const inOrder = (id: LookId): string[] => sheetFiles(id).map((path) => path.replace("src/lib/looks/", ""));

	it("are read in the order the window lays them: the values and the window first, the pages after", () => {
		expect(inOrder("modern")).toEqual(["modern.css", "modern-chat.css", "modern-pane.css", "modern-pages.css"]);
		expect(inOrder("retro")).toEqual(["retro.css", "retro-pages.css"]);
	});

	it("are all in the window", () => {
		const present = readdirSync(resolve(process.cwd(), "src/lib/looks"), { withFileTypes: true })
			.map((entry) => entry.name)
			.filter((name) => name.endsWith(".css"));
		expect(present.sort()).toEqual([...OWN_LOOKS.flatMap(inOrder), "message.css"].sort());
	});
});

describe.each(OWN_LOOKS)("the sheets of %s", (id) => {
	const { css, light, forced } = LOOK_SHEETS[id];

	it("sets only tokens that tokens.css has, or its own", () => {
		const unknown = Object.keys({ ...light, ...forced }).filter(
			(name) => !(name in BASE.light) && !name.startsWith(`--${id}-`),
		);
		expect(unknown).toEqual([]);
	});

	it("leaves the pictures of the looks alone", () => {
		expect(Object.keys({ ...light, ...forced }).filter((name) => name.startsWith("--pic-"))).toEqual([]);
	});

	it("answers in the dark for every light value that has a dark one", () => {
		// The look's first block outranks tokens.css's dark ones, so a colour set
		// only there would be the light colour in both themes.
		const leaks = Object.keys(light).filter((name) => name in BASE.forced && !(name in forced));
		expect(leaks).toEqual([]);
	});

	it("keeps every rule inside its own look", () => {
		const strays = selectorsOf(css).filter((selector) => !selector.startsWith(`:root[data-look="${id}"]`));
		expect(strays).toEqual([]);
	});

	it("reaches elements by their part, never by a component's class", () => {
		expect(selectorsOf(css).filter((selector) => /\.[a-z]/i.test(selector.replace(/"[^"]*"/g, "")))).toEqual([]);
	});

	it("has a plain form before every word or sign it keeps from a screen reader", () => {
		// A web view that does not know `content: x / ""` drops the whole line.
		const alone = [...bare(css).matchAll(/([^;{}]*)[;{]\s*content:\s*([^;{}]+?)\s*\/\s*(?:''|"");/g)].filter(
			([, before, drawn]) => before.trim() !== `content: ${drawn}`,
		);
		expect(alone.map(([, , drawn]) => drawn)).toEqual([]);
	});

	it("names only parts some component has", () => {
		const named = [...bare(css).matchAll(/\[data-part~?="([^"]+)"\]/g)].map((m) => m[1]);
		expect(named.filter((part) => !PARTS.has(part))).toEqual([]);
	});
});

/** Every selector of *css*, one per comma, at-rules and keyframe steps left out. */
function selectorsOf(css: string): string[] {
	const plain = bare(css).replace(/@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, "");
	return [...plain.matchAll(/([^{};]+)\{/g)]
		.map((m) => m[1].trim())
		.filter((selector) => !selector.startsWith("@"))
		.flatMap((selector) => selector.split(/,(?![^(]*\))/).map((one) => one.trim()));
}

describe("Retro in the dark", () => {
	it("draws an empty box to tick with a line that can be seen: 3 to 1 on every ground it stands on", () => {
		const tokens = palette("retro", "dark");
		const line = valueOf(tokens, "--retro-box").match(/#[0-9a-f]{6}/i)?.[0] ?? "";
		for (const ground of ["--color-ground", "--color-lifted"]) {
			expect(contrast(line, valueOf(tokens, ground)), ground).toBeGreaterThanOrEqual(3);
		}
	});
});

describe("message.css", () => {
	it("starts every rule from the host's look, so Classic's messages stay as they are", () => {
		const strays = selectorsOf(read("src/lib/looks/message.css")).filter(
			(selector) => !/^:host\(\[data-look="(modern|retro)"\]\)/.test(selector),
		);
		expect(strays).toEqual([]);
	});
});

describe("the parts", () => {
	it("cover every screen a look has to draw", () => {
		const needed = [
			"header", "header-title", "header-search", "header-decisions", "header-doctor", "header-sessions", "header-side",
			"facts", "facts-status", "facts-dot", "context-gauge", "cost-meter",
			"rail", "rail-row", "rail-row-dot", "rail-row-title", "rail-row-sub", "rail-section-label", "rail-group-label",
			"rail-computer", "rail-fn", "rail-account", "rail-mini", "workspace-button",
			"chat", "chat-column", "chat-status", "chat-jump", "chat-suggestion", "message", "message-bubble", "message-body",
			"message-actions", "chat-fold", "chat-tool", "chat-thinking", "file-card", "tasks", "queue-row",
			"composer", "composer-card", "composer-attach", "composer-send", "dictation-button", "model-chip", "model-menu",
			"side", "side-tabs", "side-tab", "side-menu", "activity-entry", "activity-turn", "files", "work", "stack", "usage",
			"approval-card", "question-card", "plan-review-card", "trust-card", "memory-card", "schedule-card",
			"palette", "palette-entry", "settings", "settings-nav", "settings-nav-item", "settings-page-picker", "settings-row",
			"settings-tile", "config-section", "wizard", "connect", "toast", "banner", "update", "doctor", "decisions",
			"projects-pane", "artifacts-pane", "scheduled-pane", "code-page", "quick",
			"button", "button-primary", "button-danger", "button-quiet", "link-button", "icon-button", "row-button", "switch",
			"choice", "choices", "tile", "tab", "tabs", "menu", "menu-item", "option", "field", "field-bare", "field-label",
			"form-field", "checkbox", "chip", "badge", "dot", "card", "card-head", "card-title", "card-actions", "overlay",
			"dialog", "dialog-head", "dialog-title", "dialog-actions", "popover", "list", "row", "title", "section-label", "hint",
			"error", "success", "notice", "code", "fold", "fold-summary", "meter", "meter-fill", "actions", "bar", "kbd", "pairs",
		];
		expect(needed.filter((part) => !PARTS.has(part))).toEqual([]);
	});
});

describe.each(OWN_LOOKS)("a region that a screen reader listens to, in %s", (id) => {
	it("stays on the page while it is empty: taken off, the first message in it goes unread", () => {
		const rules = sheetFiles(id).map((file) => readFileSync(resolve(process.cwd(), file), "utf8").replace(/\/\*[\s\S]*?\*\//g, "")).join("\n");
		const undo = [...rules.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, selector]) => /scheduled-undo"\]/.test(selector));
		expect(undo.length).toBeGreaterThan(0);
		expect(undo.filter(([, , body]) => /display:\s*none|visibility:\s*hidden/.test(body))).toEqual([]);
	});
});

describe.each(OWN_LOOKS)("what the sheets of %s say", (id) => {
	const css = sheetFiles(id).map((file) => bare(read(file))).join("\n");
	const bodies = (selector: string): string[] =>
		[...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, of]) => of.trim() === selector).map(([, , body]) => body);

	it("has no value of its own that nothing reads", () => {
		const everywhere = [css, bare(read("src/lib/looks/message.css")), ...svelteSources()].join("\n");
		const own = new Set([...css.matchAll(new RegExp(`(--${id}-[a-z0-9-]+)\\s*:`, "g"))].map(([, name]) => name));
		expect(own.size).toBeGreaterThan(5);
		expect([...own].filter((name) => !everywhere.includes(`var(${name}`))).toEqual([]);
	});

	it("keeps the line over the message box to one line that ends in dots", () => {
		const [body, ...more] = bodies(`:root[data-look="${id}"] [data-part~="chat-status"] > *`);
		expect(more).toEqual([]);
		for (const rule of ["overflow: hidden", "text-overflow: ellipsis", "white-space: nowrap"]) expect(body).toContain(rule);
	});
});

describe("the title of a card in Retro", () => {
	it("goes on in a second line when it is long, and its bar grows with it (TD-5602)", () => {
		const css = bare(read("src/lib/looks/retro.css"));
		const names = [...svelteSources().join("\n").matchAll(/data-part="([a-z-]+-title) (?:card|dialog)-title title"/g)].map(([, name]) => name);
		expect(names).toContain("wait-title");
		const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, of]) =>
			names.some((name) => of.includes(`"${name}"`) || of.includes(`"${name.replace(/-title$/, "-head")}"`)),
		);
		expect(rules.length).toBeGreaterThan(2);
		for (const [, of, body] of rules) {
			for (const cut of ["white-space: nowrap", "text-overflow", " height: 26px"]) expect(body.replaceAll("\t", " "), of.trim()).not.toContain(cut);
		}
	});
});

describe("the title bar of Retro on a phone", () => {
	it("lets the words of the state give way: they end in dots, and never run under a button", () => {
		const css = bare(read("src/lib/looks/retro.css"));
		const [body] = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
			.filter(([, of]) => of.trim() === ':root[data-look="retro"] [data-part~="facts-status"] > :not([data-part])')
			.map(([, , rules]) => rules);
		expect(body).toContain("flex: 0 1 auto");
		expect(body).toContain("min-width: 0");
	});
});

describe("the composer controls on a phone in Modern", () => {
	it("lets model-controls wrap instead of hard-clipping the permission chip (W3C-6)", () => {
		const css = bare(read("src/lib/looks/modern-chat.css"));
		const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(
			([, of]) => of.trim() === ':root[data-look="modern"] [data-part~="model-controls"]',
		);
		for (const [, , body] of rules) {
			expect(body).not.toMatch(/flex-wrap:\s*nowrap/);
		}
	});
});
