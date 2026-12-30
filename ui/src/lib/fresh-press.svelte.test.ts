// @vitest-environment jsdom
//
// TD-5611: a button that becomes another one in its place, while the finger is on
// its way. Send and Stop, Cancel and Restore, the buttons of a queued message.

import { afterEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import type { QueuedMessage } from "./chat-queue";
import Composer from "./components/chat/Composer.svelte";
import QueuedMessages from "./components/chat/QueuedMessages.svelte";
import RestoreFilesDialog from "./components/RestoreFilesDialog.svelte";
import fixtures from "./protocol-fixtures.json";
import type { FilesRestorePreview } from "./protocol";
import { rewind } from "./rewind-store.svelte.js";

let app: ReturnType<typeof mount> | null = null;

const button = (label: string): HTMLButtonElement => {
	const found = [...document.querySelectorAll<HTMLButtonElement>("button")].find(
		(b) => b.getAttribute("aria-label") === label || (b.textContent ?? "").trim().startsWith(label),
	);
	expect(found, label).toBeDefined();
	return found!;
};

/** A finger that goes down now and comes up on *target*, *after* ms from now. */
function tap(target: HTMLElement, after: number): void {
	for (const type of ["pointerdown", "click"]) {
		const event = new MouseEvent(type, { bubbles: true, cancelable: true, detail: 1 });
		Object.defineProperty(event, "timeStamp", { value: performance.now() + after });
		target.dispatchEvent(event);
	}
	flushSync();
}

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	rewind.phase = "closed";
	document.body.replaceChildren();
});

describe("Send and Stop, in one place", () => {
	function open(running: boolean): { props: { running: boolean }; sent: string[]; stopped: ReturnType<typeof vi.fn> } {
		const sent: string[] = [];
		const stopped = vi.fn();
		const props = $state({ running, limits: DEFAULT_ATTACHMENT_LIMITS, onsubmit: (text: string) => void sent.push(text), oncancel: stopped });
		app = mount(Composer, { target: document.body, props });
		flushSync();
		return { props, sent, stopped };
	}

	function type(text: string): void {
		const box = document.querySelector<HTMLTextAreaElement>(".composer textarea")!;
		box.value = text;
		box.dispatchEvent(new Event("input", { bubbles: true }));
		flushSync();
	}

	it("a press for Stop as the turn ends doesn't send what is half written", () => {
		const { props, sent } = open(true);
		type("And then I want");
		props.running = false;
		flushSync();
		tap(button("Send message"), 150);
		expect(sent).toEqual([]);
		tap(button("Send message"), 700);
		expect(sent).toEqual(["And then I want"]);
	});

	it("a press for Send as a turn begins doesn't stop it", () => {
		const { props, stopped } = open(false);
		type("Go on");
		props.running = true;
		flushSync();
		tap(button("Stop this turn"), 150);
		expect(stopped).not.toHaveBeenCalled();
		tap(button("Stop this turn"), 700);
		expect(stopped).toHaveBeenCalledOnce();
	});
});

describe("Cancel and Restore, in one place", () => {
	it("a press for Cancel as the preview comes restores nothing", () => {
		rewind.turnId = "turn-1";
		rewind.phase = "loading";
		app = mount(RestoreFilesDialog, { target: document.body });
		flushSync();
		button("Cancel");
		rewind.preview = fixtures.files_restore_preview as FilesRestorePreview;
		rewind.phase = "ready";
		flushSync();
		const restore = document.querySelector<HTMLButtonElement>('[data-part="restore-foot"] [data-part~="button-primary"], .foot .btn--primary, .btn--primary')!;
		const heard = vi.fn();
		restore.addEventListener("click", heard);
		tap(restore, 150);
		expect(heard).not.toHaveBeenCalled();
		tap(restore, 700);
		expect(heard).toHaveBeenCalledOnce();
	});

	it("Cancel itself counts at once: it does the same in both", () => {
		rewind.turnId = "turn-1";
		rewind.preview = fixtures.files_restore_preview as FilesRestorePreview;
		rewind.phase = "ready";
		app = mount(RestoreFilesDialog, { target: document.body });
		flushSync();
		tap(button("Cancel"), 100);
		expect(rewind.phase).toBe("closed");
	});
});

describe("the buttons of a queued message", () => {
	it("a press for the first as it is sent doesn't take the next one out", () => {
		const rows = ["one", "two"].map((text) => ({ id: text, text }) as QueuedMessage);
		const removed: string[] = [];
		const props = $state({ queued: rows, onsendnow: () => {}, onedit: () => {}, onremove: (id: string) => void removed.push(id) });
		app = mount(QueuedMessages, { target: document.body, props });
		flushSync();
		props.queued = rows.slice(1);
		flushSync();
		tap(button("Remove from queue"), 150);
		expect(removed).toEqual([]);
		tap(button("Remove from queue"), 700);
		expect(removed).toEqual(["two"]);
	});
});
