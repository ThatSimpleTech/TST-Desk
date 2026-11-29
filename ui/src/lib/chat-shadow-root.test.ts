// @vitest-environment jsdom
//
// CHAT-01, the audit of 0.5.10: chat HTML sat in the app's own document, so
// a reply's markup was reachable by the app's selectors and inside reach of
// its styles. Each message now renders in its own shadow root.

import { afterEach, describe, expect, it } from "vitest";
import { mount, tick, unmount } from "svelte";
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
		// jsdom has no constructable stylesheets, so the styles ride as <style>.
		expect(kinds.filter((k) => k !== "style")).toEqual(["div"]);
		expect(root!.querySelector(".markdown strong")?.textContent).toBe("hello");
	});

});
