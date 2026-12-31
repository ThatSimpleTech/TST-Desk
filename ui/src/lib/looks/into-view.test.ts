// @vitest-environment jsdom
//
// A question that opens at the lower edge of a page comes into view, in Modern
// and in Retro (TD-5567). Classic leaves the page where it stands.

import { afterEach, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import ConfirmButton from "../components/ConfirmButton.svelte";
import type { LookId } from "./looks";
import { setLook } from "./store.svelte.js";

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	setLook("classic");
	vi.restoreAllMocks();
});

it.each<[LookId, number]>([["modern", 1], ["retro", 1], ["classic", 0]])("in %s it is brought into view %i times", (look, times) => {
	const seen = vi.fn();
	Element.prototype.scrollIntoView = seen;
	setLook(look);
	app = mount(ConfirmButton, { target: document.body, props: { label: "Remove", question: "Remove the key?", onconfirm: () => {} } });
	document.querySelector("button")!.click();
	flushSync();
	expect(document.body.textContent).toContain("Remove the key?");
	expect(seen).toHaveBeenCalledTimes(times);
	if (times > 0) {
		expect(seen).toHaveBeenCalledWith({ block: "nearest" });
		expect((seen.mock.contexts[0] as HTMLElement).dataset.part).toBe("confirm-ask");
	}
	// Another look later does not move the page again.
	setLook(look === "modern" ? "retro" : "modern");
	flushSync();
	expect(seen).toHaveBeenCalledTimes(times);
});
