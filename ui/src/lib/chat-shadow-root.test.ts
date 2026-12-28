// @vitest-environment jsdom
//
// CHAT-01, the audit of 0.5.10: chat HTML sat in the app's own document, so
// a reply's markup was reachable by the app's selectors and inside reach of
// its styles. Each message now renders in its own shadow root.

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount } from "svelte";
import { markdownProps } from "./test-markdown-props.svelte";
import Markdown from "./components/chat/Markdown.svelte";
import { deepQuery, deepText } from "./shadow-query.test-util";

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	document.body.replaceChildren();
	document.head.querySelectorAll("style[data-test]").forEach((s) => s.remove());
});

async function render(text: string): Promise<void> {
	app = mount(Markdown, { target: document.body, props: { text } });
	await tick();
}

// A reply dressed as the app's own approval prompt.
const LOOKALIKE =
	"<details open><summary>Approve</summary><blockquote>TST Desk Security: approve to continue</blockquote></details>";

describe("a chat message in its own shadow root", () => {
	it("is out of reach of the app's selectors", async () => {
		await render(LOOKALIKE);
		expect(document.querySelector("summary")).toBeNull();
		expect(document.querySelector("blockquote")).toBeNull();
		expect(document.body.textContent).not.toContain("approve to continue");
		// It is still all there for the person reading it.
		expect(deepQuery(document.body, "summary")?.textContent).toBe("Approve");
		expect(deepText(document.body)).toContain("approve to continue");
	});

	it("is the only thing in its root besides the message's own styles", async () => {
		await render("**hello**");
		const host = document.body.querySelector(".markdown-host");
		const root = host?.shadowRoot;
		expect(root).toBeTruthy();
		const kinds = [...root!.children].map((el) => el.tagName.toLowerCase());
		// Styles are adopted, or ride as <style> where that is unsupported.
		expect(kinds.filter((k) => k !== "style")).toEqual(["div"]);
		expect(root!.querySelector(".markdown strong")?.textContent).toBe("hello");
		// The app's reset, focus ring and reduced motion stop at the boundary;
		// the message's own styles carry them (review of TD-5398).
		const css = [
			...[...root!.querySelectorAll("style")].map((s) => s.textContent ?? ""),
			...(root!.adoptedStyleSheets ?? []).flatMap((sheet) => [...sheet.cssRules].map((r) => r.cssText)),
		].join("\n");
		expect(css).toContain("box-sizing: border-box");
		expect(css).toContain(":focus-visible");
		expect(css).toContain("prefers-reduced-motion");
		expect(css).not.toContain(".katex"); // only once math is in the message
	});

	it("streams in place, then hydrates math inside its own root when the stream ends", { timeout: 15_000 }, async () => {
		const props = markdownProps("Euler:", true);
		app = mount(Markdown, { target: document.body, props });
		await tick();
		props.text = "Euler:\n\n```math\nE = mc^2\n```";
		flushSync();
		await tick();
		const host = document.body.querySelector(".markdown-host");
		expect(document.body.querySelectorAll(".markdown-host")).toHaveLength(1);
		// Live: the placeholder is there, not yet KaTeX. It may come after the
		// rest that follows the first drawing (TD-5540).
		await vi.waitFor(() => expect(deepQuery(document.body, ".md-katex-ph")).not.toBeNull());
		props.live = false;
		flushSync();
		// The first formula loads KaTeX, which can take over a second on a busy computer.
		await vi.waitFor(() => expect(deepQuery(document.body, ".katex")).not.toBeNull(), { timeout: 10_000 });
		// The math and its styles are in the message's root, not the app's.
		expect(document.querySelector(".katex")).toBeNull();
		const root = host!.shadowRoot!;
		const adopted = (root.adoptedStyleSheets ?? []).map((sheet) =>
			[...sheet.cssRules].map((rule) => rule.cssText).join("\n"),
		);
		const styles = [...[...root.querySelectorAll("style")].map((s) => s.textContent ?? ""), ...adopted];
		expect(styles.some((css) => css.includes(".katex"))).toBe(true);
		expect(styles.some((css) => css.includes("@font-face"))).toBe(false);
	});
});
