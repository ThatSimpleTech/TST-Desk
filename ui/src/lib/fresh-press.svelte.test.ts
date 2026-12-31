// @vitest-environment jsdom
//
// TD-5611: a button that becomes another one in its place, while the finger is on
// its way. Send and Stop, Cancel and Restore, the buttons of a queued message.

import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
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

function fire(type: string, target: HTMLElement): void {
	const event = new MouseEvent(type, { bubbles: true, cancelable: true, detail: 1 });
	Object.defineProperty(event, "timeStamp", { value: performance.now() });
	target.dispatchEvent(event);
	flushSync();
}

/** A finger that goes down and comes up on *target* now. */
function tap(target: HTMLElement): void {
	fire("pointerdown", target);
	fire("click", target);
}

const pass = (ms: number): void => {
	vi.advanceTimersByTime(ms);
	flushSync();
};

beforeEach(() => {
	vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
	vi.advanceTimersByTime(10_000);
});

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	rewind.phase = "closed";
	document.body.replaceChildren();
	vi.restoreAllMocks();
	vi.useRealTimers();
});

describe("Send and Stop, in one place", () => {
	let sent: string[];
	let files: number;
	let stopped: Mock<() => void>;
	let turn: (runs: boolean) => void;

	function open(running: boolean): void {
		sent = [];
		files = 0;
		stopped = vi.fn<() => void>();
		const onsubmit = (text: string, attached: readonly unknown[]): void => {
			sent.push(text);
			files += attached.length;
		};
		const props = $state({ running, limits: DEFAULT_ATTACHMENT_LIMITS, onsubmit, oncancel: stopped });
		turn = (runs) => {
			props.running = runs;
			flushSync();
		};
		app = mount(Composer, { target: document.body, props });
		flushSync();
	}

	const box = (): HTMLTextAreaElement => document.querySelector<HTMLTextAreaElement>(".composer textarea")!;

	function type(text: string): void {
		box().value = text;
		box().dispatchEvent(new Event("input", { bubbles: true }));
		flushSync();
	}

	function paste(what: { text?: string; file?: File }): void {
		const event = new Event("paste", { bubbles: true, cancelable: true });
		const files = what.file === undefined ? [] : [what.file];
		const items = files.map((file) => ({ kind: "file", type: file.type, getAsFile: () => file }));
		Object.defineProperty(event, "clipboardData", { value: { files, items, types: [], getData: () => what.text ?? "" } });
		box().dispatchEvent(event);
		// The browser puts a pasted text in itself.
		if (what.text !== undefined && !event.defaultPrevented) type(box().value + what.text);
		flushSync();
	}

	it("what was typed or pasted goes out with a press at once", () => {
		open(false);
		type("Typed");
		tap(button("Send message"));
		expect(sent).toEqual(["Typed"]);
		pass(700);
		paste({ text: "Pasted" });
		tap(button("Send message"));
		expect(sent).toEqual(["Typed", "Pasted"]);
	});

	it("so does a file that was just attached", async () => {
		open(false);
		paste({ file: new File(["one"], "notes.txt", { type: "text/plain" }) });
		await vi.waitFor(() => {
			flushSync();
			expect(document.body.textContent).toContain("notes.txt");
		});
		tap(button("Send message"));
		pass(0);
		await vi.waitFor(() => expect(files).toBe(1));
	});

	it("a press just after the turn ended sends nothing, and what is half written stays", () => {
		open(true);
		type("And then I want");
		turn(false);
		pass(100);
		tap(button("Send message"));
		pass(5000);
		expect(sent).toEqual([]);
		expect(box().value).toBe("And then I want");
		tap(button("Send message"));
		expect(sent).toEqual(["And then I want"]);
	});

	it("that lasts for half a second", () => {
		open(true);
		type("And then");
		turn(false);
		pass(499);
		tap(button("Send message"));
		expect(sent).toEqual([]);
		pass(501);
		tap(button("Send message"));
		expect(sent).toEqual(["And then"]);
		pass(10);
		turn(true);
		pass(10);
		type("One more");
		turn(false);
		pass(500);
		tap(button("Send message"));
		expect(sent).toEqual(["And then", "One more"]);
	});

	it("what is typed, pasted or attached meanwhile neither ends that nor begins it anew", async () => {
		open(true);
		turn(false);
		pass(300);
		paste({ text: "And then" });
		paste({ file: new File(["one"], "notes.txt", { type: "text/plain" }) });
		await vi.waitFor(() => {
			flushSync();
			expect(document.body.textContent).toContain("notes.txt");
		});
		tap(button("Send message"));
		pass(150);
		expect([sent, files]).toEqual([[], 0]);
		type("And then this");
		pass(400);
		tap(button("Send message"));
		await vi.waitFor(() => expect(sent).toEqual(["And then this"]));
		expect(files).toBe(1);
	});

	it("Enter in the box sends at once, also just after the turn ended", () => {
		open(true);
		type("And then");
		turn(false);
		pass(10);
		box().dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
		flushSync();
		expect(sent).toEqual(["And then"]);
	});

	it("a finger that came down on Stop doesn't send what is half written", () => {
		open(true);
		type("And then I want");
		fire("pointerdown", button("Stop this turn"));
		turn(false);
		fire("click", button("Send message"));
		pass(5000);
		expect(sent).toEqual([]);
	});

	it("nor does the second press of a double press on Stop, or the third", () => {
		open(true);
		type("And then I want");
		tap(button("Stop this turn"));
		expect(stopped).toHaveBeenCalledOnce();
		turn(false);
		for (let press = 2; press <= 4; press++) {
			pass(180);
			tap(button("Send message"));
		}
		pass(5000);
		expect(sent).toEqual([]);
	});

	it("a double press on Send doesn't stop the turn it began", () => {
		open(false);
		type("Go on");
		tap(button("Send message"));
		expect(sent).toEqual(["Go on"]);
		pass(30);
		turn(true);
		pass(150);
		tap(button("Stop this turn"));
		pass(5000);
		expect(stopped).not.toHaveBeenCalled();
		tap(button("Stop this turn"));
		expect(stopped).toHaveBeenCalledOnce();
	});

	it("a press just after a turn began doesn't stop it, and a later one does", () => {
		open(false);
		turn(true);
		pass(150);
		tap(button("Stop this turn"));
		pass(5000);
		expect(stopped).not.toHaveBeenCalled();
		tap(button("Stop this turn"));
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
		pass(150);
		tap(restore);
		pass(5000);
		expect(heard).not.toHaveBeenCalled();
		tap(restore);
		expect(heard).toHaveBeenCalledOnce();
	});

	it("Cancel itself counts at once: it does the same in both", () => {
		rewind.turnId = "turn-1";
		rewind.preview = fixtures.files_restore_preview as FilesRestorePreview;
		rewind.phase = "ready";
		app = mount(RestoreFilesDialog, { target: document.body });
		flushSync();
		tap(button("Cancel"));
		expect(rewind.phase).toBe("closed");
	});
});

describe("the buttons of a queued message", () => {
	/** *up*: the next row moves up to where the first one was. */
	function first(up: boolean): string[] {
		const rows = ["one", "two"].map((text) => ({ id: text, text }) as QueuedMessage);
		const removed: string[] = [];
		const props = $state({ queued: rows, onsendnow: () => {}, onedit: () => {}, onremove: (id: string) => void removed.push(id) });
		vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
			const all = [...document.querySelectorAll('[data-part~="queue-row"]')];
			const at = all.findIndex((row) => row.contains(this));
			return new DOMRect(300, 40 * (up ? at : at - all.length) + 600, 24, 24);
		});
		app = mount(QueuedMessages, { target: document.body, props });
		flushSync();
		pass(5000);
		props.queued = rows.slice(1);
		flushSync();
		pass(150);
		tap(button("Remove from queue"));
		return removed;
	}

	it("a press for the first as it is sent doesn't take out the one that moved up", () => {
		const removed = first(true);
		pass(5000);
		expect(removed).toEqual([]);
		tap(button("Remove from queue"));
		expect(removed).toEqual(["two"]);
	});

	it("a row that stays where it was takes every press", () => {
		expect(first(false)).toEqual(["two"]);
	});

	/** After a restart: what follows the turn stands above the queue (TD-5587). */
	it.each([
		["the next one that follows", ["a", "b"], []],
		["the first of the queue", ["a"], ["one"]],
	])("a press for a row that follows the turn, as its turn begins, doesn't take out %s", (_what, follows, waits) => {
		const following = follows.map((id) => ({ id, text: id, imagesDropped: 0, pending: false }));
		const queued = waits.map((id) => ({ id, text: id }) as QueuedMessage);
		const removed: string[] = [];
		const out = (id: string): void => void removed.push(id);
		const props = $state({ queued, following, onsendnow: () => {}, onedit: () => {}, onremove: out, ontakeout: out });
		vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
			const at = [...document.querySelectorAll('[data-part~="queue-row"]')].findIndex((row) => row.contains(this));
			return new DOMRect(300, 40 * at + 600, 24, 24);
		});
		app = mount(QueuedMessages, { target: document.body, props });
		flushSync();
		pass(5000);
		props.following = following.slice(1);
		flushSync();
		pass(150);
		tap(button("Remove from queue"));
		expect(removed).toEqual([]);
		pass(5000);
		tap(button("Remove from queue"));
		expect(removed).toEqual([...follows, ...waits].slice(1));
	});
});
