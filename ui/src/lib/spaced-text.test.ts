// @vitest-environment jsdom
//
// The empty lines of a thinking text are parts of their own (TD-5567), and the
// text is still the same to the letter: read, copied, and drawn by a look that
// says nothing about them.

import { afterEach, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import SpacedText from "./components/chat/SpacedText.svelte";

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (app !== null) void unmount(app);
	app = null;
	document.body.replaceChildren();
});

it.each([
	["one line", "Reading the meters.", 0],
	["lines of a list", "Rows:\n- one\n  - two\n- three", 0],
	["paragraphs", "First.\n\nSecond,\nstill second.\n\n\nThird.", 2],
	["an empty line with spaces in it", "First.\n  \t\nSecond.", 1],
	["ends", "\n\nFirst.\n\n", 2],
	["nothing", "", 0],
])("%s", (_what, text, gaps) => {
	app = mount(SpacedText, { target: document.body, props: { text } });
	flushSync();
	expect(document.body.textContent).toBe(text);
	const found = [...document.body.querySelectorAll('[data-part="chat-gap"]')];
	expect(found).toHaveLength(gaps);
	for (const gap of found) {
		expect(gap.textContent).toMatch(/^\s*\n$/);
		// The line break before it is outside: as a box the gap adds one itself.
		expect(gap.previousSibling?.textContent?.endsWith("\n")).toBe(true);
	}
});
