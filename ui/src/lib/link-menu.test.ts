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
import { resolveShortcut } from "./shortcuts";
import { closeLinkMenu, placeMenu } from "./link-menu.svelte";

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	closeLinkMenu(false);
	flushSync();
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

	// Review of TD-5409.
	it("takes Escape before the shell, so a running turn is not cancelled", async () => {
		await rightClickLink();
		let atWindow: string | null | undefined;
		const shell = (e: KeyboardEvent): void => {
			atWindow = resolveShortcut(
				{ key: e.key, metaKey: false, ctrlKey: false, defaultPrevented: e.defaultPrevented },
				{ workspaceMenuOpen: false, paletteOpen: false, modalOpen: false, turnLive: true, composerFocused: true },
			);
		};
		window.addEventListener("keydown", shell);
		document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
		window.removeEventListener("keydown", shell);
		expect(atWindow).toBeNull();
	});

	it("gives focus back to the link when it closes", async () => {
		await rightClickLink();
		expect(document.activeElement?.getAttribute("role")).toBe("menuitem");
		document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
		flushSync();
		const link = deepQuery(document.body, "a[href]") as HTMLAnchorElement;
		const root = link.getRootNode() as ShadowRoot;
		expect(root.activeElement).toBe(link);
	});

	it("is one menu in the window, wherever it was opened", async () => {
		await rightClickLink();
		const second = document.createElement("div");
		document.body.appendChild(second);
		const other = mount(Markdown, { target: second, props: { text: "[two](https://example.org/)" } });
		await tick();
		await tick();
		const link = [...second.querySelector(".markdown-host")!.shadowRoot!.querySelectorAll("a[href]")][0];
		link.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, composed: true, clientX: 5, clientY: 5 }));
		flushSync();
		await tick();
		expect(document.querySelectorAll('[role="menu"]')).toHaveLength(1);
		unmount(other);
	});

	it("does not scroll back to the link when a scroll closes it", async () => {
		await rightClickLink();
		const link = deepQuery(document.body, "a[href]") as HTMLAnchorElement;
		const focus = vi.spyOn(link, "focus");
		document.dispatchEvent(new Event("scroll"));
		flushSync();
		expect(document.querySelector('[role="menu"]')).toBeNull();
		expect(focus).toHaveBeenCalledWith({ preventScroll: true });
	});

	// A message's row is moved into place with a transform, which a fixed box
	// inside it is placed by.
	it("is placed in the window, not in the message, and goes with the message", async () => {
		await rightClickLink();
		const menu = document.querySelector<HTMLElement>('[role="menu"]')!;
		expect(menu.parentElement).toBe(document.body);
		expect([menu.style.left, menu.style.top]).toEqual(["40px", "50px"]);
		await unmount(app!);
		app = null;
		expect(document.querySelector('[role="menu"]')).toBeNull();
	});

	it("takes the focus without scrolling the chat, which would close it", async () => {
		const focus = vi.spyOn(HTMLElement.prototype, "focus");
		await rightClickLink();
		expect(focus).toHaveBeenLastCalledWith({ preventScroll: true });
		focus.mockRestore();
	});

	it("stays on screen near an edge", () => {
		const view = { width: 800, height: 600 };
		expect(placeMenu(790, 590, { width: 160, height: 80 }, view)).toEqual({ left: 632, top: 512 });
		expect(placeMenu(-5, 3, { width: 160, height: 80 }, view)).toEqual({ left: 8, top: 8 });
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
