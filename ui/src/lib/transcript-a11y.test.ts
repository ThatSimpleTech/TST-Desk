// @vitest-environment jsdom
//
// TD-5411 (A11Y-05, the UI inspection of 2026-11-28): the transcript was an
// undifferentiated run of paragraphs and buttons, a "#" in a reply became an
// h1 in the window's outline, and a screen reader heard only the rotating
// working verb, never that a reply had arrived.

import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount } from "svelte";
import MessageListHarness from "./components/chat/MessageList.harness.svelte";
import { createAnnouncer, STALLED, type TurnSnapshot } from "./reply-announce";
import { renderMarkdown } from "./markdown";
import { deepText } from "./shadow-query.test-util";

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	vi.restoreAllMocks();
	if (app !== null) unmount(app);
	app = null;
	document.body.replaceChildren();
});

describe("the transcript's structure", () => {
	it("is a feed of articles, each named by who wrote it, with its place in the list", async () => {
		// jsdom has no layout: give every element a size so the virtualizer renders rows.
		vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(600);
		vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(800);
		vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
			{ x: 0, y: 0, top: 0, left: 0, bottom: 600, right: 800, width: 800, height: 600, toJSON: () => ({}) } as DOMRect,
		);
		let api: { seed: (n: number) => void } | null = null;
		app = mount(MessageListHarness, {
			target: document.body,
			props: { onready: (next: { seed: (n: number) => void }) => (api = next) },
		});
		await tick();
		api!.seed(4);
		await tick();
		const feed = document.querySelector('[role="feed"]');
		expect(feed?.getAttribute("aria-label")).toBe("Messages");
		const rows = [...document.querySelectorAll('[role="article"]')];
		expect(rows.length).toBeGreaterThan(0);
		for (const row of rows) {
			const at = Number(row.getAttribute("aria-posinset"));
			expect(row.getAttribute("aria-setsize")).toBe("4");
			expect(row.getAttribute("aria-label")).toBe(at % 2 === 1 ? "You" : "Agent");
			expect(deepText(row)).toContain(`message ${at}`);
		}
	});

	it("keeps a reply's headings below the app's", () => {
		const html = renderMarkdown("# Plan\n\n## Steps\n\n###### Fine print");
		const box = document.createElement("div");
		box.innerHTML = html;
		const levels = [...box.querySelectorAll("h1, h2, h6")].map((h) => `${h.tagName}:${h.getAttribute("aria-level")}`);
		expect(levels).toEqual(["H1:3", "H2:4", "H6:6"]);
	});

	it("does not let a reply set aria-level itself", () => {
		const box = document.createElement("div");
		box.innerHTML = renderMarkdown('<p aria-level="1">text</p>');
		expect(box.querySelector("[aria-level]")).toBeNull();
	});
});

describe("what a screen reader is told about a turn", () => {
	const base: TurnSnapshot = { sessionId: "s1", live: false, stalled: false, error: null };

	function run(steps: Partial<TurnSnapshot>[]): string[] {
		const announce = createAnnouncer();
		return steps.map((step) => announce({ ...base, ...step }));
	}

	it("says Reply ready once, when a turn ends, and nothing while it runs", () => {
		expect(run([{}, { live: true }, { live: true }, { live: false }, {}])).toEqual([
			"",
			"",
			"",
			"Reply ready",
			"Reply ready",
		]);
	});

	it("clears for the next turn, and says what went wrong", () => {
		expect(run([{}, { live: true }, { live: false, error: "interrupted_by_restart" }, { live: true }])).toEqual([
			"",
			"",
			"Cut off by a restart",
			"",
		]);
		expect(run([{}, { live: true }, { live: false, error: "provider_error" }])[2]).toBe(
			"The turn ended with an error",
		);
	});

	it("says a stalled wait once", () => {
		expect(run([{}, { live: true }, { live: true, stalled: true }])[2]).toBe(STALLED);
	});

	it("says nothing on opening another chat, even one whose last turn finished", () => {
		expect(run([{ live: true }, { sessionId: "s2" }])).toEqual(["", ""]);
	});
});
