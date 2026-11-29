// @vitest-environment jsdom
//
// TD-5407 (PKG-06, the UI inspection of 2026-11-28): on Linux, Ctrl+Z and
// Ctrl+Shift+Z did nothing in the composer, and the Edit menu had no Undo or
// Redo, so a deleted draft could not be brought back.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	sendToDaemon: () => true,
}));

import Composer from "./components/chat/Composer.svelte";
import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import { editCommandFor, runEditCommand, startFieldUndo } from "./field-undo";

/** Type into *el* as the engine would: beforeinput, the change, input. */
function type(el: HTMLTextAreaElement, text: string, at = Date.now()): void {
	vi.setSystemTime(at);
	for (const ch of text) {
		el.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "insertText", data: ch }));
		const pos = el.selectionStart;
		el.value = el.value.slice(0, pos) + ch + el.value.slice(el.selectionEnd);
		el.setSelectionRange(pos + 1, pos + 1);
		el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: ch }));
	}
}

function backspace(el: HTMLTextAreaElement, times: number): void {
	for (let i = 0; i < times; i++) {
		el.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "deleteContentBackward" }));
		const pos = el.selectionStart;
		el.value = el.value.slice(0, pos - 1) + el.value.slice(pos);
		el.setSelectionRange(pos - 1, pos - 1);
		el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "deleteContentBackward" }));
	}
}

function press(el: Element, init: KeyboardEventInit): KeyboardEvent {
	const event = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
	el.dispatchEvent(event);
	return event;
}

let app: ReturnType<typeof mount>;
let stop: () => void;
let textarea: HTMLTextAreaElement;
let ua: PropertyDescriptor | undefined;

beforeEach(async () => {
	vi.useFakeTimers({ toFake: ["Date"] });
	ua = Object.getOwnPropertyDescriptor(window.navigator, "userAgent");
	Object.defineProperty(window.navigator, "userAgent", {
		configurable: true,
		value: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/605.1.15 (KHTML, like Gecko)",
	});
	vi.spyOn(document, "hasFocus").mockReturnValue(true);
	const target = document.createElement("div");
	document.body.appendChild(target);
	app = mount(Composer, { target, props: { limits: DEFAULT_ATTACHMENT_LIMITS, onsubmit: () => {} } });
	flushSync();
	stop = await startFieldUndo();
	textarea = document.querySelector("textarea")!;
	textarea.focus();
});

afterEach(() => {
	stop();
	unmount(app);
	document.body.replaceChildren();
	if (ua) Object.defineProperty(window.navigator, "userAgent", ua);
	else delete (window.navigator as { userAgent?: string }).userAgent;
	vi.useRealTimers();
	vi.restoreAllMocks();
});

describe("undo in the composer on Linux", () => {
	it("brings back deleted words with Ctrl+Z, and Redo puts the deletion back", () => {
		const t0 = 1_000_000;
		type(textarea, "alpha beta gamma", t0);
		vi.setSystemTime(t0 + 5000);
		backspace(textarea, 5);
		expect(textarea.value).toBe("alpha beta ");
		expect(press(textarea, { key: "z", ctrlKey: true }).defaultPrevented).toBe(true);
		expect(textarea.value).toBe("alpha beta gamma");
		vi.setSystemTime(t0 + 6000);
		press(textarea, { key: "Z", ctrlKey: true, shiftKey: true });
		expect(textarea.value).toBe("alpha beta ");
		vi.setSystemTime(t0 + 7000);
		press(textarea, { key: "z", ctrlKey: true });
		vi.setSystemTime(t0 + 8000);
		press(textarea, { key: "y", ctrlKey: true });
		expect(textarea.value).toBe("alpha beta ");
	});

	it("undoes a run of typing a word at a time", () => {
		const t0 = 2_000_000;
		type(textarea, "one two", t0);
		vi.setSystemTime(t0 + 5000);
		press(textarea, { key: "z", ctrlKey: true });
		expect(textarea.value).toBe("one ");
		vi.setSystemTime(t0 + 6000);
		press(textarea, { key: "z", ctrlKey: true });
		expect(textarea.value).toBe("one");
	});

	it("keeps the bound draft in step with an undo", () => {
		const t0 = 3_000_000;
		const seen: string[] = [];
		textarea.addEventListener("input", () => seen.push(textarea.value));
		type(textarea, "draft", t0);
		vi.setSystemTime(t0 + 5000);
		press(textarea, { key: "z", ctrlKey: true });
		expect(seen.at(-1)).toBe("");
	});

	it("starts again when the app replaces the text, as after a send", () => {
		const t0 = 4_000_000;
		type(textarea, "sent", t0);
		textarea.value = "";
		vi.setSystemTime(t0 + 5000);
		press(textarea, { key: "z", ctrlKey: true });
		expect(textarea.value).toBe("");
	});

	it("runs the Edit menu's Undo, and one press reported by both menu and key undoes once", () => {
		const t0 = 5_000_000;
		type(textarea, "a b c", t0);
		expect(runEditCommand("undo", "menu", t0 + 5000)).toBe(true);
		expect(runEditCommand("undo", "key", t0 + 5050)).toBe(true);
		expect(textarea.value).toBe("a b ");
	});
});

describe("review of TD-5407", () => {
	it("counts every repeat of a held Ctrl+Z", () => {
		const t0 = 6_000_000;
		type(textarea, "a b c d", t0);
		for (let i = 0; i < 3; i++) runEditCommand("undo", "key", t0 + 5000 + i * 33);
		expect(textarea.value).toBe("a b ");
	});

	it("never brings another chat's draft into this one", () => {
		const t0 = 7_000_000;
		textarea.dataset.undoScope = "chat-a";
		type(textarea, "secret plan", t0);
		vi.setSystemTime(t0 + 5000);
		backspace(textarea, 11);
		// The composer switches to chat B, whose draft is also empty.
		textarea.dataset.undoScope = "chat-b";
		vi.setSystemTime(t0 + 6000);
		press(textarea, { key: "z", ctrlKey: true });
		expect(textarea.value).toBe("");
	});

	it("undoes in a number field without throwing", () => {
		const input = document.createElement("input");
		input.type = "number";
		document.body.appendChild(input);
		input.focus();
		input.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "insertText", data: "4" }));
		input.value = "4";
		input.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: "4" }));
		const seen: string[] = [];
		input.addEventListener("input", () => seen.push(input.value));
		expect(() => press(input, { key: "z", ctrlKey: true })).not.toThrow();
		expect(input.value).toBe("");
		expect(seen).toEqual([""]);
	});
});

describe("round 2 review of TD-5407", () => {
	it("counts every repeat when both the menu and the key report each one", () => {
		const t0 = 8_000_000;
		type(textarea, "a b c d", t0);
		for (let i = 0; i < 3; i++) {
			runEditCommand("undo", "menu", t0 + 5000 + i * 33);
			runEditCommand("undo", "key", t0 + 5001 + i * 33);
		}
		expect(textarea.value).toBe("a b ");
	});

	it("makes each IME composition its own step", () => {
		const t0 = 9_000_000;
		vi.setSystemTime(t0);
		for (const word of ["日本", "語"]) {
			for (let i = 1; i <= word.length; i++) {
				textarea.dispatchEvent(
					new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "insertCompositionText", data: word.slice(0, i) }),
				);
				textarea.value = (textarea.dataset.base ?? "") + word.slice(0, i);
				textarea.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertCompositionText" }));
			}
			textarea.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true, data: word }));
			textarea.dataset.base = textarea.value;
		}
		expect(textarea.value).toBe("日本語");
		press(textarea, { key: "z", ctrlKey: true });
		expect(textarea.value).toBe("日本");
	});

	it("folds WebKit's commit of a composition into its step", () => {
		const t0 = 9_500_000;
		vi.setSystemTime(t0);
		const step = (inputType: string, value: string): void => {
			textarea.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType, data: value }));
			textarea.value = value;
			textarea.dispatchEvent(new InputEvent("input", { bubbles: true, inputType }));
		};
		step("insertCompositionText", "か");
		step("insertCompositionText", "かな");
		step("deleteCompositionText", "");
		step("insertFromComposition", "仮名");
		textarea.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true, data: "仮名" }));
		press(textarea, { key: "z", ctrlKey: true });
		expect(textarea.value).toBe("");
	});
});

describe("keys", () => {
	const k = (key: string, mods: Partial<KeyboardEvent> = {}) =>
		editCommandFor({ key, ctrlKey: true, metaKey: false, altKey: false, shiftKey: false, ...mods });
	it("maps Ctrl+Z, Ctrl+Shift+Z and Ctrl+Y, and nothing else", () => {
		expect(k("z")).toBe("undo");
		expect(k("Z", { shiftKey: true })).toBe("redo");
		expect(k("y")).toBe("redo");
		expect(k("z", { altKey: true })).toBeNull();
		expect(k("x")).toBeNull();
		expect(editCommandFor({ key: "z", ctrlKey: false, metaKey: false, altKey: false, shiftKey: false })).toBeNull();
	});
});
