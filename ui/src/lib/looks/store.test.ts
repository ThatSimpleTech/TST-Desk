// @vitest-environment jsdom
//
// The window's look while it runs (TD-5567): picking one stamps <html> and
// stores it, a pick in another window follows, and each look has its own
// background, with what a device stored before there were looks left to
// Classic.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
	BACKGROUND_KEY,
	LAST_ON_KEY,
	MOTION_KEY,
	RIPPLES_KEY,
	STRENGTH_KEY,
	keyFor,
} from "../backgrounds/prefs";
import {
	background,
	loadBackground,
	setBackground,
	setBackgroundMotion,
	setBackgroundRipples,
	toggleBackground,
} from "../backgrounds/store.svelte.js";
import { LOOK_KEY } from "./looks";
import { loadLook, look, onLookChange, setLook, startLook } from "./store.svelte.js";

const stamped = (): string | null => document.documentElement.getAttribute("data-look");

/** Another window of the app stored *value*; the browser tells this one. */
function storedElsewhere(key: string | null, value: string | null): void {
	if (key !== null && value !== null) localStorage.setItem(key, value);
	window.dispatchEvent(new StorageEvent("storage", { key, newValue: value }));
}

let stop: () => void = () => {};

beforeEach(() => {
	localStorage.clear();
	loadLook();
	loadBackground();
});

afterEach(() => {
	stop();
	stop = () => {};
	vi.restoreAllMocks();
});

describe("picking a look", () => {
	it("starts in Modern and says so on <html>", () => {
		expect(look.current).toBe("modern");
		expect(stamped()).toBe("modern");
	});

	it("wears it at once and keeps it for this device", () => {
		setLook("retro");
		expect(look.current).toBe("retro");
		expect(stamped()).toBe("retro");
		expect(localStorage.getItem(LOOK_KEY)).toBe("retro");
	});

	it("still changes this window when storage refuses", () => {
		vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
			throw new Error("QuotaExceededError");
		});
		setLook("classic");
		expect(look.current).toBe("classic");
		expect(stamped()).toBe("classic");
	});

	it("tells its followers once per change, not when nothing changed", () => {
		const run = vi.fn();
		const off = onLookChange(run);
		setLook("retro");
		setLook("retro");
		expect(run).toHaveBeenCalledTimes(1);
		off();
		setLook("classic");
		expect(run).toHaveBeenCalledTimes(1);
	});
});

describe("other windows of the app", () => {
	it("are followed, and a cleared storage goes back to Modern", () => {
		stop = startLook();
		storedElsewhere(LOOK_KEY, "classic");
		expect(look.current).toBe("classic");
		expect(stamped()).toBe("classic");
		storedElsewhere("tst-desk:theme", "dark");
		expect(look.current).toBe("classic");
		localStorage.clear();
		storedElsewhere(null, null);
		expect(look.current).toBe("modern");
	});

	it("are left alone once the window stops", () => {
		startLook()();
		storedElsewhere(LOOK_KEY, "retro");
		expect(look.current).toBe("modern");
	});
});

describe("a background per look", () => {
	it("starts Modern and Retro without one, and Classic with the halo", () => {
		expect(background).toMatchObject({ id: "off", ripples: false, motion: true, strength: "subtle" });
		setLook("retro");
		expect(background).toMatchObject({ id: "off", ripples: false });
		setLook("classic");
		expect(background).toMatchObject({ id: "classic", ripples: true, motion: true });
	});

	it("leaves what a device stored before there were looks to Classic", () => {
		localStorage.setItem(BACKGROUND_KEY, "galaxy");
		localStorage.setItem(MOTION_KEY, "off");
		localStorage.setItem(RIPPLES_KEY, "on");
		localStorage.setItem(STRENGTH_KEY, "vivid");
		localStorage.setItem(LAST_ON_KEY, "galaxy");
		loadBackground();
		expect(background).toMatchObject({ id: "off", motion: true, ripples: false, strength: "subtle" });
		setLook("classic");
		expect(background).toMatchObject({ id: "galaxy", motion: false, ripples: true, strength: "vivid" });
	});

	it("keeps each look's own choice, and Classic's under the old keys", () => {
		setBackground("aurora");
		setBackgroundRipples(true);
		setLook("classic");
		setBackground("fireflies");
		setBackgroundMotion(false);
		setLook("retro");
		expect(background).toMatchObject({ id: "off", motion: true, ripples: false });
		setLook("modern");
		expect(background).toMatchObject({ id: "aurora", motion: true, ripples: true });
		expect(localStorage.getItem(keyFor(BACKGROUND_KEY, "modern"))).toBe("aurora");
		expect(localStorage.getItem(BACKGROUND_KEY)).toBe("fireflies");
		expect(localStorage.getItem(keyFor(BACKGROUND_KEY, "retro"))).toBeNull();
	});

	it("turns the look's own last background back on from the palette", () => {
		setBackground("galaxy");
		toggleBackground();
		expect(background.id).toBe("off");
		setLook("retro");
		toggleBackground();
		expect(background.id).toBe("classic");
		setLook("modern");
		toggleBackground();
		expect(background.id).toBe("galaxy");
	});

	it("changes with a look picked in another window", () => {
		localStorage.setItem(BACKGROUND_KEY, "constellations");
		stop = startLook();
		storedElsewhere(LOOK_KEY, "classic");
		expect(background.id).toBe("constellations");
	});
});
