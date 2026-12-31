// @vitest-environment jsdom
//
// TD-5540: a reply being written is drawn from its changed end, not whole for
// every piece. What is on screen must still be exactly what drawing the whole
// text gives, wherever the pieces happen to be cut.

import { flushSync, mount, unmount } from "svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import Markdown from "./components/chat/Markdown.svelte";
import { renderMarkdown } from "./markdown";
import { LiveMarkdown } from "./markdown-live";
import { hydrateMermaid } from "./markdown-mermaid";
import { markdownProps } from "./test-markdown-props.svelte";

// Diagrams need a real browser to draw; that they are handed over is enough.
vi.mock("./markdown-mermaid", () => ({ hydrateMermaid: vi.fn(async () => undefined) }));

const REPLY = `# Plan for *today*

A first paragraph with \`code\`, a [link](https://example.com/a_b), **bold** and
a second line.
Title made late
---

1. one
2. two
   - nested with [a reference][ref]
   - nested \`too\`

   still in two

3. three

* loose

* list

\`\`\`python
def total(rows):
    # not a heading

    return sum(r["amount"] for r in rows)
\`\`\`

| step | cost |
|:-----|-----:|
| read | \\(x^2\\) |
| write | **9 ms** |

$$
\\int_0^1 x\\,dx = \\frac{1}{2}
$$

> quoted
> - with a list
>
> \`\`\`js
> const a = 1;
> \`\`\`

    indented code

\`\`\`mermaid
flowchart LR
  A --> B
\`\`\`

~~~
a fence with \`\`\` inside
~~~

Use Vec<T> and Promise<string>, then <https://example.com/auto>.

- [ ] open
- [x] done

***

[ref]: https://example.com/late "Late"

The end with ![a picture](https://example.com/p.png) and 2 < 3 & 4 > 3.
`;

// Raw HTML can stay open past its own block, so blocks cannot be drawn alone.
const HTML = `Before it.

<details><summary>More</summary>

Inside with **bold**.

- a list

</details>

Text with <b>an open tag

and the next paragraph</b> closed, <br> broken, <u>under</u>.

<div align="center">

middle

After <a href="https://example.com/x">an anchor</a> and <textarea>loose.

<!-- a comment

still a comment -->

End <script>alert(1)</script> of it.
`;

// Closing tags with nothing to close, as the first thing after a paragraph.
const STRAY = "**b\n\n</a>\n< and\n\n</p>\n\n</details>\n\nThe end.";

let open: Record<string, unknown> | null = null;
afterEach(() => {
	if (open !== null) void unmount(open);
	open = null;
	document.body.replaceChildren();
	vi.useRealTimers();
	vi.restoreAllMocks();
});

/** What the whole of *text* looks like, as the page holds it. */
function whole(text: string): string {
	const el = document.createElement("div");
	el.innerHTML = renderMarkdown(text);
	return el.innerHTML;
}

/** Draw *text* in pieces and compare each drawing with one of the whole. */
function compare(text: string, cuts: Iterable<number>): void {
	const el = document.createElement("div");
	const live = new LiveMarkdown(el);
	for (const at of cuts) {
		live.draw(text.slice(0, at));
		expect(el.innerHTML, `after ${at} characters`).toBe(whole(text.slice(0, at)));
	}
	live.finish(text);
	expect(el.innerHTML).toBe(whole(text));
}

/** Cuts a model could make: pieces of 1 to 24 characters, the same each run. */
function* pieces(length: number, seed: number): Generator<number> {
	let at = 0;
	for (let n = seed; at < length; at += 1 + (n % 24)) {
		n = (n * 1103515245 + 12345) % 2147483648;
		if (at > 0) yield at;
	}
}

function* everyCut(length: number): Generator<number> {
	for (let at = 1; at <= length; at++) yield at;
}

describe("a reply drawn from its changed end (TD-5540)", { timeout: 60_000 }, () => {
	it("looks like the whole text drawn at once after every character", () => {
		compare(REPLY, everyCut(REPLY.length));
	});

	it("does so for raw HTML, which can stay open past its block", () => {
		compare(HTML, everyCut(HTML.length));
		compare(STRAY, everyCut(STRAY.length));
		compare(REPLY + HTML, pieces(REPLY.length + HTML.length, 3));
	});

	it("does so for pieces of any size and for Windows line ends", () => {
		for (let seed = 1; seed <= 3; seed++) compare(HTML + REPLY, pieces(HTML.length + REPLY.length, seed));
		const windows = REPLY.replaceAll("\n", "\r\n");
		compare(windows, pieces(windows.length, 5));
	});

	it("does so when text is taken back, as an asked-again reply does", () => {
		const el = document.createElement("div");
		const live = new LiveMarkdown(el);
		for (const text of [REPLY, REPLY.slice(0, 200), "", HTML, "Before it.", "Another.\n\nReply.", REPLY]) {
			live.draw(text);
			expect(el.innerHTML).toBe(whole(text));
		}
	});

	it("leaves the finished blocks alone while the end grows", () => {
		const el = document.createElement("div");
		const live = new LiveMarkdown(el);
		live.draw(REPLY);
		const before = [...el.children];
		expect(before.length).toBeGreaterThan(12);
		live.draw(REPLY + "And one more sentence.");
		const after = [...el.children];
		expect(after.slice(0, before.length - 1).every((node, i) => node === before[i])).toBe(true);
		expect(after.at(-1)?.textContent).toContain("And one more sentence.");
	});
});

describe("the rest between drawings (TD-5540)", () => {
	/** A message whose every drawing takes *cost* ms. */
	function slow(cost: number): { live: LiveMarkdown; el: HTMLElement; draws: () => number } {
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
		const el = document.createElement("div");
		const live = new LiveMarkdown(el);
		const draw = live.draw.bind(live);
		const spy = vi.spyOn(live, "draw").mockImplementation((text) => {
			draw(text);
			vi.advanceTimersByTime(cost);
		});
		return { live, el, draws: () => spy.mock.calls.length };
	}

	it("draws the pieces of a slow block together, at most a quarter of the time", () => {
		const { live, el, draws } = slow(50);
		const start = performance.now();
		let text = "";
		for (let i = 0; i < 400; i++) {
			live.write((text += `word${i} `));
			vi.advanceTimersByTime(10);
		}
		expect(draws()).toBeGreaterThan(15);
		expect(draws() * 50).toBeLessThanOrEqual((performance.now() - start) / 4 + 50);
		vi.advanceTimersByTime(200);
		expect(el.textContent).toContain("word399");
	});

	it("draws the end at once, and nothing after it", () => {
		const { live, el, draws } = slow(50);
		live.write("One");
		live.write("One two");
		expect(el.textContent).toBe("One\n");
		live.finish("One two three.");
		expect(el.textContent).toBe("One two three.\n");
		vi.advanceTimersByTime(1000);
		expect(draws()).toBe(1);
	});

	it("draws nothing once the message left the screen", () => {
		const { live, draws } = slow(50);
		live.write("One");
		live.write("One two");
		live.stop();
		vi.advanceTimersByTime(1000);
		expect(draws()).toBe(1);
	});
});

describe("a message in the chat (TD-5540)", () => {
	function message(text: string): { props: { text: string; live: boolean }; root: HTMLElement } {
		const props = markdownProps(text, true);
		open = mount(Markdown, { target: document.body, props });
		flushSync();
		const root = document.querySelector(".markdown-host")!.shadowRoot!.querySelector<HTMLElement>(".markdown")!;
		return { props, root };
	}

	it("keeps the drawing when the reply ends, so nothing jumps", () => {
		const { props, root } = message(REPLY.split("$$")[0]);
		const heading = root.querySelector("h1");
		expect(heading).not.toBeNull();
		props.live = false;
		flushSync();
		expect(root.querySelector("h1")).toBe(heading);
		// The marks on short table cells come after the drawing (message-tables.ts).
		expect(root.innerHTML.replaceAll(' data-short=""', "")).toBe(whole(props.text));
		props.text = "Edited.";
		flushSync();
		expect(root.innerHTML).toBe(whole("Edited."));
	});

	it("draws math and diagrams once the reply ends", async () => {
		const { props, root } = message(REPLY);
		expect(root.querySelector(".md-katex-ph")).not.toBeNull();
		vi.mocked(hydrateMermaid).mockClear();
		props.live = false;
		flushSync();
		await vi.waitFor(() => {
			expect(root.querySelector(".md-katex-ph")).toBeNull();
			expect(root.querySelector(".katex")).not.toBeNull();
			expect(hydrateMermaid).toHaveBeenCalledWith(root);
		});
	});
});
