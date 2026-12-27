// @vitest-environment jsdom
//
// Which look a window starts in (TD-5567): Modern when nothing, nonsense or
// a storage that throws is all there is; the stored one otherwise. And that
// the look is on <html> before the first paint, in Modern and Retro with the
// stored theme: static/look.js is a plain script ahead of every stylesheet,
// and it decides exactly as the app does.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { startSettings } from "../settings.svelte.js";
import { DEFAULT_LOOK, LOOK_IDS, LOOK_KEY, LOOKS, isLookId, lookInfo, readLook, stampLook, writeLook } from "./looks";

const file = (path: string): string => readFileSync(resolve(process.cwd(), path), "utf-8");
const stamped = (): string | null => document.documentElement.getAttribute("data-look");

beforeEach(() => {
	vi.restoreAllMocks();
	localStorage.clear();
	document.documentElement.removeAttribute("data-look");
	document.documentElement.removeAttribute("data-theme");
});

function blockStorage(): void {
	vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
		throw new Error("SecurityError");
	});
	vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
		throw new Error("SecurityError");
	});
}

describe("the looks", () => {
	it("are Modern, Classic and Retro, each with a line that says what it is", () => {
		expect(LOOKS.map((look) => look.label)).toEqual(["Modern", "Classic", "Retro"]);
		expect(LOOKS.map((look) => look.id)).toEqual([...LOOK_IDS]);
		for (const look of LOOKS) expect(look.blurb.length).toBeGreaterThan(20);
		expect(lookInfo("retro").label).toBe("Retro");
	});

	it("start with Modern", () => {
		expect(DEFAULT_LOOK).toBe("modern");
		expect(readLook()).toBe("modern");
		expect(readLook(null)).toBe("modern");
	});

	it("know their own ids and nothing else", () => {
		expect(isLookId("classic")).toBe(true);
		for (const junk of ["Classic", "", "dark", null, undefined, 3]) expect(isLookId(junk)).toBe(false);
	});

	it("are read back as stored", () => {
		for (const id of LOOK_IDS) {
			expect(writeLook(id)).toBe(true);
			expect(readLook()).toBe(id);
		}
	});

	it("survive a storage that throws", () => {
		blockStorage();
		expect(readLook()).toBe("modern");
		expect(writeLook("retro")).toBe(false);
	});

	it("are stamped on <html>", () => {
		stampLook("retro");
		expect(stamped()).toBe("retro");
	});
});

describe("before the first paint", () => {
	const script = file("static/look.js");
	const run = (): void => void new Function(script)();

	it("look.js decides as the app does, for every look and for nonsense", () => {
		for (const stored of [null, ...LOOK_IDS, "Classic", "", "matrix", "null"]) {
			localStorage.clear();
			if (stored !== null) localStorage.setItem(LOOK_KEY, stored);
			document.documentElement.removeAttribute("data-look");
			run();
			expect(stamped(), String(stored)).toBe(readLook());
		}
	});

	it("look.js still stamps the default when storage throws", () => {
		blockStorage();
		run();
		expect(stamped()).toBe(DEFAULT_LOOK);
		expect(theme()).toBeNull();
	});

	const theme = (): string | null => document.documentElement.getAttribute("data-theme");
	/** What the app itself puts on <html> once it runs, for the same storage. */
	const appsTheme = (): string | null => {
		document.documentElement.removeAttribute("data-theme");
		startSettings()();
		return theme();
	};

	it.each(["modern", "retro", null, "nonsense"])("look.js stamps the stored theme as the app does, look %s", (stored) => {
		for (const picked of [null, "light", "dark", "system", "Dark", "", "null"]) {
			localStorage.clear();
			if (stored !== null) localStorage.setItem(LOOK_KEY, stored);
			if (picked !== null) localStorage.setItem("tst-desk:theme", picked);
			document.documentElement.removeAttribute("data-theme");
			run();
			const first = theme();
			expect(first, String(picked)).toBe(picked === "light" || picked === "dark" ? picked : null);
			expect(appsTheme(), String(picked)).toBe(first);
		}
	});

	it("look.js leaves the theme to the app in Classic, which starts as it always did", () => {
		for (const picked of ["light", "dark", "system"]) {
			localStorage.setItem(LOOK_KEY, "classic");
			localStorage.setItem("tst-desk:theme", picked);
			run();
			expect(stamped()).toBe("classic");
			expect(theme()).toBeNull();
		}
	});

	it("app.html loads it ahead of everything SvelteKit puts in the head, and lets it block", () => {
		const page = file("src/app.html");
		const tag = /<script[^>]*look\.js[^>]*><\/script>/.exec(page);
		expect(tag).not.toBeNull();
		expect(tag?.[0]).not.toMatch(/\b(async|defer|type="module")\b/);
		expect(page.indexOf(tag?.[0] ?? "")).toBeLessThan(page.indexOf("%sveltekit.head%"));
	});
});
