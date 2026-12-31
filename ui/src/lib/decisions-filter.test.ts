// @vitest-environment jsdom
//
// The Decisions filter tells a screen reader which button is on (TD-5567):
// the fill that says so to the eye is not read out.

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	sendToDaemon: () => true,
}));

import DecisionsPane from "./components/DecisionsPane.svelte";
import { closeDecisions, openDecisions, resetDecisions } from "./decisions.svelte.js";

let app: ReturnType<typeof mount>;

const filters = (): HTMLButtonElement[] => [
	...document.querySelectorAll<HTMLButtonElement>('[role="group"][aria-label="Filter by class"] button'),
];
const pressed = (): string[] =>
	filters()
		.filter((button) => button.getAttribute("aria-pressed") === "true")
		.map((button) => button.textContent!.trim());

beforeEach(() => {
	resetDecisions();
	app = mount(DecisionsPane, { target: document.body });
	openDecisions();
	flushSync();
});

afterEach(async () => {
	closeDecisions();
	await unmount(app);
	document.body.innerHTML = "";
});

it("says which filter is on, and only that one, before and after a press", () => {
	expect(pressed()).toEqual(["All"]);
	filters().find((button) => button.textContent!.trim() === "B")!.click();
	flushSync();
	expect(pressed()).toEqual(["B"]);
	expect(filters().every((button) => button.hasAttribute("aria-pressed"))).toBe(true);
});
