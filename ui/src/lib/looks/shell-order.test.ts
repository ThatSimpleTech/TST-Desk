// @vitest-environment jsdom
//
// Tab and a screen reader go through the window in the order of its elements,
// so that order is the one on the screen (TD-5567). Modern shows the folder
// and the facts at the foot, after the chat and the cards that ask something;
// Classic and Retro in the header, as ever. Same with the list's button on a
// phone: Modern has it first, the others beside the tools.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("../connection-status.svelte.js", async (original) => ({
	...(await original<Record<string, unknown>>()),
	startConnection: () => () => {},
	sendToDaemon: () => true,
	ws: { state: "connected" },
}));

// The desktop app's events: nobody sends any here.
vi.mock("@tauri-apps/api/event", () => ({ listen: async () => () => {}, emit: async () => {} }));

import AppShell from "../components/AppShell.svelte";
import { narrowMediaQuery } from "../layout-mode";
import type { LookId } from "./looks";
import { setLook } from "./store.svelte.js";

let app: ReturnType<typeof mount> | null = null;

function open(look: LookId, phone = false): HTMLElement {
	vi.stubGlobal("matchMedia", (media: string) => ({
		media,
		matches: phone && media === narrowMediaQuery(),
		addEventListener: () => {},
		removeEventListener: () => {},
	}));
	setLook(look);
	const target = document.createElement("div");
	document.body.append(target);
	app = mount(AppShell, { target });
	flushSync();
	return target;
}

/** The named parts of *target*, in the order of its elements. */
function order(target: HTMLElement, names: string[]): string[] {
	return [...target.querySelectorAll<HTMLElement>("[data-part]")]
		.flatMap((element) => (element.dataset.part ?? "").split(" "))
		.filter((part) => names.includes(part));
}

beforeEach(() => {
	Element.prototype.scrollIntoView ??= () => {};
	vi.stubGlobal("ResizeObserver", class {
		observe(): void {}
		unobserve(): void {}
		disconnect(): void {}
	});
});

afterEach(() => {
	if (app !== null) void unmount(app);
	app = null;
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

const WINDOW = ["header", "workspace-button", "facts", "header-search", "rail", "composer", "foot"];

describe("the order of the window", () => {
	it("Modern: the folder and the facts come last, after the chat", () => {
		expect(order(open("modern"), WINDOW)).toEqual([
			"header", "header-search", "rail", "composer", "foot", "workspace-button", "facts",
		]);
	});

	it.each(["classic", "retro"] as const)("%s: they stay in the header, and there is no foot line", (look) => {
		expect(order(open(look), WINDOW)).toEqual([
			"header", "facts", "workspace-button", "header-search", "rail", "composer",
		]);
	});

	const HEADER = ["header-title", "header-sessions", "header-chat", "header-search", "header-decisions", "header-doctor", "header-more-button", "header-side"];

	it("on a phone the list's button is first in Modern, and Decisions and Doctor are behind More", () => {
		expect(order(open("modern", true), HEADER)).toEqual([
			"header-title", "header-sessions", "header-search", "header-more-button", "header-side",
		]);
	});

	it("on a computer Modern shows both, and no More", () => {
		expect(order(open("modern"), HEADER)).toEqual([
			"header-title", "header-search", "header-decisions", "header-doctor", "header-side",
		]);
	});

	it.each(["classic", "retro"] as const)("and beside the pane's button in %s", (look) => {
		expect(order(open(look, true), HEADER)).toEqual([
			"header-title", "header-search", "header-decisions", "header-doctor", "header-sessions", "header-side",
		]);
	});
});
