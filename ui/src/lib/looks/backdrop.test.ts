// @vitest-environment jsdom
//
// The frame says when a picked background is there to see (TD-5567), so a
// look whose sheets have a ground of their own can clear one for it. Off, and
// a background that rests while a chat is on screen, say nothing.

import { afterEach, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

// The layout's other work has its own tests.
vi.mock("#lib/connection-status.svelte.js", () => ({ connect: () => {}, disconnect: () => {} }));
vi.mock("#lib/machines.svelte.js", () => ({ startMachines: () => () => {} }));
vi.mock("#lib/safe-start.svelte.js", () => ({ beginSafeStart: () => {} }));
vi.mock("#lib/paint-signal.js", () => ({ signalPainted: () => {} }));
vi.mock("#lib/components/backgrounds/BackgroundHost.svelte", () => ({ default: () => {} }));

import Layout from "../../routes/+layout.svelte";
import { background, setBackground } from "../backgrounds/store.svelte.js";

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (app !== null) void unmount(app);
	app = null;
	document.body.replaceChildren();
	background.chatShown = false;
	background.behindChats = false;
	setBackground("off");
});

it("names the state only while there is a background to see", () => {
	app = mount(Layout, { target: document.body, props: { children: (() => {}) as never } });
	const state = (): string | null => {
		flushSync();
		return document.querySelector("main")!.getAttribute("data-state");
	};
	setBackground("off");
	expect(state()).toBeNull();
	setBackground("aurora");
	expect(state()).toBe("backdrop");
	background.chatShown = true;
	expect(state()).toBeNull();
	background.behindChats = true;
	expect(state()).toBe("backdrop");
	setBackground("off");
	expect(state()).toBeNull();
});
