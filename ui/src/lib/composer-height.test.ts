// @vitest-environment jsdom
//
// The message box is as high as its text. A look has letters of its own, so
// after a change of look a draft that is already there is measured again, not
// only at the next key (TD-5567).

import { afterEach, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import Composer from "./components/chat/Composer.svelte";
import { setLook } from "./looks/store.svelte.js";

let app: ReturnType<typeof mount> | null = null;

afterEach(async () => {
	if (app !== null) await unmount(app);
	app = null;
	setLook("classic");
	document.body.replaceChildren();
});

it("takes the height the draft has in the new look", () => {
	setLook("classic");
	app = mount(Composer, {
		target: document.body,
		props: { limits: { ...DEFAULT_ATTACHMENT_LIMITS }, value: "Three lines\nof a\ndraft", onsubmit: () => {} },
	});
	flushSync();
	const box = document.querySelector("textarea")!;
	let text = 60;
	Object.defineProperty(box, "scrollHeight", { configurable: true, get: () => text });
	setLook("modern");
	flushSync();
	expect(box.style.height).toBe("60px");
	text = 84;
	setLook("retro");
	flushSync();
	expect(box.style.height).toBe("84px");
});

it("keeps its height while the chat is hidden, and takes the new one when it is back", () => {
	let report = (): void => {};
	vi.stubGlobal(
		"ResizeObserver",
		class {
			constructor(told: () => void) {
				report = told;
			}
			observe(): void {}
			disconnect(): void {}
		},
	);
	setLook("classic");
	app = mount(Composer, {
		target: document.body,
		props: { limits: { ...DEFAULT_ATTACHMENT_LIMITS }, value: "Three lines\nof a\ndraft", onsubmit: () => {} },
	});
	flushSync();
	const box = document.querySelector("textarea")!;
	let [text, width] = [60, 300];
	Object.defineProperty(box, "scrollHeight", { configurable: true, get: () => text });
	Object.defineProperty(box, "offsetWidth", { configurable: true, get: () => width });
	report();
	flushSync();
	expect(box.style.height).toBe("60px");
	// On a phone Settings, opened from the list, takes the chat off the page.
	[text, width] = [0, 0];
	report();
	setLook("modern");
	flushSync();
	expect(box.style.height).not.toBe("0px");
	[text, width] = [84, 300];
	report();
	flushSync();
	expect(box.style.height).toBe("84px");
	vi.unstubAllGlobals();
});
