// @vitest-environment jsdom
//
// TD-5611: a notice in plain words, with the engine's code small at its end, and
// away at a tap wherever it is touched.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import { buildDiagnostics, clearNotifications, notify, notifyEvent, toasts } from "./notifications.svelte.js";
import type { DaemonEventUnion } from "./protocol";
import ToastStack from "./ToastStack.svelte";

let app: ReturnType<typeof mount>;

const part = (name: string): HTMLElement | null => document.querySelector<HTMLElement>(`[data-part~="${name}"]`);
const words = (el: Element | null): string => (el?.textContent ?? "").replace(/\s+/g, " ").trim();

beforeEach(() => {
	vi.stubGlobal("ResizeObserver", class {
		observe(): void {}
		unobserve(): void {}
		disconnect(): void {}
	});
	clearNotifications();
	app = mount(ToastStack, { target: document.body });
	flushSync();
});

afterEach(() => {
	unmount(app);
	clearNotifications();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
	document.body.replaceChildren();
});

function refuse(code: string, message: string): void {
	notifyEvent({ type: "error", seq: 1, code, message } as DaemonEventUnion);
	flushSync();
}

describe("a refusal that nothing on the page has said", () => {
	it("says so in plain words, then the engine's sentence, then its code", () => {
		refuse("folder_is_gone", "The folder is not there any more.");
		expect(words(part("toast-title"))).toBe("That didn't work");
		expect(words(part("toast-body"))).toBe("The folder is not there any more. folder_is_gone");
		expect(words(part("toast-code"))).toBe("folder_is_gone");
		expect(words(part("toast"))).not.toContain("Daemon");
	});

	it("names the code in the report for support", () => {
		refuse("folder_is_gone", "The folder is not there any more.");
		expect(buildDiagnostics({ ws: "connected", daemonState: "ready", daemonRestart: 0 })).toContain("That didn't work (folder_is_gone): The folder is not there any more.");
	});

	it("has no code where the words are written for it", () => {
		refuse("internal_error", "It hit an error.");
		expect(words(part("toast-title"))).toBe("That didn't work");
		expect(part("toast-code")).toBeNull();
	});
});

describe("a tap", () => {
	beforeEach(() => {
		notify("one", { severity: "toast", title: "One", body: "The first." });
		notify("two", { severity: "toast", title: "Two", body: "The second." });
		flushSync();
	});

	it.each(["toast", "toast-title", "toast-body", "toast-dot", "toast-close"])("on its %s puts that notice away", (name) => {
		part(name)!.click();
		flushSync();
		expect(toasts.map((each) => each.title)).toEqual(["Two"]);
	});

	it("leaves it when the mouse has marked some of its words", () => {
		const marked = vi.spyOn(window, "getSelection");
		marked.mockReturnValue({ isCollapsed: false, containsNode: (node: Node) => part("toast")!.contains(node) } as unknown as Selection);
		part("toast-body")!.click();
		flushSync();
		expect(toasts).toHaveLength(2);
		marked.mockReturnValue({ isCollapsed: true, containsNode: () => true } as unknown as Selection);
		part("toast-body")!.click();
		flushSync();
		expect(toasts).toHaveLength(1);
	});
});
