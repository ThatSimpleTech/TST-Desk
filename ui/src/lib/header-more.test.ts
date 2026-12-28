// @vitest-environment jsdom
//
// "More" in Modern's header on a phone (TD-5567) is a menu for a keyboard, a
// screen reader and Android's Back, and what it opens gives the focus back to
// it.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import { goBack } from "./back";
import HeaderMore from "./components/HeaderMore.svelte";

let app: ReturnType<typeof mount> | null = null;
const decisions = vi.fn();
const doctor = vi.fn();

const button = (): HTMLButtonElement => document.querySelector<HTMLButtonElement>('[aria-haspopup="menu"]')!;
const menu = (): HTMLElement | null => document.querySelector<HTMLElement>('[role="menu"]');
const at = (): string => document.activeElement?.textContent?.trim() || (document.activeElement?.getAttribute("aria-label") ?? "");

async function settle(): Promise<void> {
	flushSync();
	await tick();
	await Promise.resolve();
}

async function open(): Promise<void> {
	button().click();
	await settle();
}

function press(key: string): KeyboardEvent {
	const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
	document.activeElement!.dispatchEvent(event);
	return event;
}

beforeEach(() => {
	decisions.mockReset();
	doctor.mockReset();
	app = mount(HeaderMore, {
		target: document.body,
		props: { entries: [{ label: "Decisions", icon: "scroll", run: decisions }, { label: "Doctor", icon: "stethoscope", run: doctor }] },
	});
	flushSync();
});

afterEach(() => {
	if (app !== null) void unmount(app);
	app = null;
	document.body.replaceChildren();
});

describe("More", () => {
	it("is one button with a name, and says whether its menu is open", async () => {
		expect(button().getAttribute("aria-label")).toBe("More");
		expect(button().getAttribute("aria-expanded")).toBe("false");
		expect(menu()).toBeNull();
		await open();
		expect(button().getAttribute("aria-expanded")).toBe("true");
		expect([...menu()!.querySelectorAll('[role="menuitem"]')].map((el) => el.textContent?.trim())).toEqual(["Decisions", "Doctor"]);
		expect(at()).toBe("Decisions");
	});

	it("the arrows, Home and End go through it, round the ends", async () => {
		button().focus();
		press("ArrowUp");
		await settle();
		expect(at()).toBe("Doctor");
		press("ArrowDown");
		expect(at()).toBe("Decisions");
		press("ArrowUp");
		expect(at()).toBe("Doctor");
		press("Home");
		expect(at()).toBe("Decisions");
		press("End");
		expect(at()).toBe("Doctor");
	});

	it("Escape closes it and goes no further, so a turn is not stopped", async () => {
		const shell = vi.fn();
		window.addEventListener("keydown", shell);
		await open();
		const event = press("Escape");
		flushSync();
		window.removeEventListener("keydown", shell);
		expect(event.defaultPrevented).toBe(true);
		expect(shell).not.toHaveBeenCalled();
		expect(menu()).toBeNull();
		expect(at()).toBe("More");
	});

	it("Android's Back closes it, and nothing under it", async () => {
		const under = { open: () => true, close: vi.fn() };
		await open();
		expect(goBack([under])).toBe(true);
		flushSync();
		expect(menu()).toBeNull();
		expect(under.close).not.toHaveBeenCalled();
	});

	it("Tab and a tap outside close it", async () => {
		await open();
		expect(press("Tab").defaultPrevented).toBe(false);
		flushSync();
		expect(menu()).toBeNull();
		await open();
		document.body.dispatchEvent(new Event("pointerdown", { bubbles: true }));
		flushSync();
		expect(menu()).toBeNull();
	});

	it("a click without a finger and a focus that goes elsewhere close it, and leave the focus there", async () => {
		const search = document.createElement("button");
		document.body.append(search);
		await open();
		search.click();
		flushSync();
		expect(menu()).toBeNull();
		await open();
		search.focus();
		flushSync();
		expect(menu()).toBeNull();
		expect(document.activeElement).toBe(search);
	});

	it("Escape and Back close it when nothing has the focus", async () => {
		const shell = vi.fn();
		window.addEventListener("keydown", shell);
		await open();
		(document.activeElement as HTMLElement).blur();
		press("Escape");
		flushSync();
		expect(menu()).toBeNull();
		await open();
		(document.activeElement as HTMLElement).blur();
		expect(goBack([])).toBe(true);
		flushSync();
		window.removeEventListener("keydown", shell);
		expect(menu()).toBeNull();
		expect(shell).not.toHaveBeenCalled();
	});

	it("a choice runs once, with the menu closed and the focus on the button it returns to", async () => {
		doctor.mockImplementation(() => expect(at()).toBe("More"));
		await open();
		menu()!.querySelectorAll<HTMLElement>('[role="menuitem"]')[1].click();
		flushSync();
		expect(doctor).toHaveBeenCalledTimes(1);
		expect(decisions).not.toHaveBeenCalled();
		expect(menu()).toBeNull();
	});
});
