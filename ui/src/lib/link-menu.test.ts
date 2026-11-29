// @vitest-environment jsdom
//
// TD-5409 (PKGUI-01, the UI inspection of 2026-11-28): the engine's own menu
// was live on links in a reply. "Download Linked File" made the app fetch a
// model-chosen URL and write it to disk with no notice; "Open Link" did
// nothing. A right-click on a link now gets the app's menu: Open in browser
// and Copy link.

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";

const opened = vi.hoisted(() => [] as string[]);
vi.mock("./external-link", () => ({ openExternal: async (url: string) => void opened.push(url) }));

import Markdown from "./components/chat/Markdown.svelte";
import { deepQuery } from "./shadow-query.test-util";

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	opened.length = 0;
	document.body.replaceChildren();
});

async function rightClickLink(): Promise<MouseEvent> {
	app = mount(Markdown, { target: document.body, props: { text: "Get [the file](https://example.com/dl/test.bin)." } });
	await tick();
	await tick();
	const link = deepQuery(document.body, "a[href]") as HTMLAnchorElement;
	const event = new MouseEvent("contextmenu", { bubbles: true, cancelable: true, composed: true, clientX: 40, clientY: 50 });
	link.dispatchEvent(event);
	flushSync();
	await tick();
	return event;
}

function items(): string[] {
	return [...document.querySelectorAll('[role="menu"] [role="menuitem"]')].map((b) => b.textContent?.trim() ?? "");
}

describe("a link's menu", () => {
	it("replaces the engine's menu with Open in browser and Copy link", async () => {
		const event = await rightClickLink();
		expect(event.defaultPrevented).toBe(true);
		expect(items()).toEqual(["Open in browser", "Copy link"]);
	});

	it("opens the link in the browser, not in the app", async () => {
		await rightClickLink();
		(document.querySelectorAll('[role="menuitem"]')[0] as HTMLButtonElement).click();
		flushSync();
		await tick();
		expect(opened).toEqual(["https://example.com/dl/test.bin"]);
		expect(document.querySelector('[role="menu"]')).toBeNull();
	});

	it("copies the link", async () => {
		const writeText = vi.fn(async () => undefined);
		Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
		await rightClickLink();
		(document.querySelectorAll('[role="menuitem"]')[1] as HTMLButtonElement).click();
		expect(writeText).toHaveBeenCalledWith("https://example.com/dl/test.bin");
	});

	it("closes on Escape, and the key stops there", async () => {
		await rightClickLink();
		const esc = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
		document.body.dispatchEvent(esc);
		flushSync();
		expect(esc.defaultPrevented).toBe(true);
		expect(document.querySelector('[role="menu"]')).toBeNull();
	});

	it("leaves the menu of text that is not a link alone", async () => {
		app = mount(Markdown, { target: document.body, props: { text: "plain words" } });
		await tick();
		const p = deepQuery(document.body, "p") as HTMLElement;
		const event = new MouseEvent("contextmenu", { bubbles: true, cancelable: true, composed: true });
		p.dispatchEvent(event);
		expect(event.defaultPrevented).toBe(false);
	});
});
