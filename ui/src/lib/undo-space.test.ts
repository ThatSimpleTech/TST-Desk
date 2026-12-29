// @vitest-environment jsdom
//
// Settings → About → "Undo" (TD-5585): what undo takes on the disk is asked
// from the engine and shown; "Free up" says what goes with it before it is sent.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	sent: [] as ClientMessageUnion[],
	connected: true,
	state: null as ((s: string) => void) | null,
}));

vi.mock("./connection-status.svelte.js", () => ({
	onConnectionState: (handler: (s: string) => void) => {
		mocks.state = handler;
		return () => {
			mocks.state = null;
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		if (mocks.connected) mocks.sent.push(msg);
		return mocks.connected;
	},
}));

import SettingsAbout from "./components/SettingsAbout.svelte";
import UndoSpacePanel from "./components/UndoSpacePanel.svelte";
import { look, setLook } from "./looks/store.svelte.js";
import { COMPUTER_ONLY, reduceUndoSpace } from "./undo-space.svelte";

const GB = 1024 ** 3;
let app: ReturnType<typeof mount>;

beforeEach(() => {
	mocks.sent.length = 0;
	mocks.connected = true;
	app = mount(UndoSpacePanel, { target: document.body });
	flushSync();
});

afterEach(() => {
	unmount(app);
	document.body.innerHTML = "";
});

function event(e: object): void {
	reduceUndoSpace(e as DaemonEventUnion);
	flushSync();
}

const text = (): string => (document.body.textContent ?? "").replace(/\s+/g, " ");

function button(label: string): HTMLButtonElement {
	const found = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === label);
	if (found === undefined) throw new Error(`no button ${label}`);
	return found;
}

function click(label: string): void {
	button(label).click();
	flushSync();
}

describe("Settings → About → Undo", () => {
	it("says what undo takes, and asks again when the connection comes back", () => {
		expect(mocks.sent).toEqual([{ type: "get_undo_size" }]);
		expect(button("Free up…").disabled).toBe(true);
		event({ type: "undo_size", seq: 1, size_bytes: 1.2 * GB, freed_bytes: null });
		expect(text()).toContain("For all projects together this takes 1.2 GB.");
		mocks.state?.("connected");
		expect(mocks.sent).toHaveLength(2);
	});

	it("frees it only after saying what goes with it", () => {
		event({ type: "undo_size", seq: 1, size_bytes: 1.2 * GB, freed_bytes: null });
		click("Free up…");
		expect(text()).toContain("What changed until now can't be put back after this");
		click("Cancel");
		click("Free up…");
		expect(mocks.sent).toHaveLength(1);
		click("Free up 1.2 GB");
		expect(mocks.sent.at(-1)).toEqual({ type: "free_up_undo" });
		expect(button("Freeing up…").disabled).toBe(true);
		event({ type: "undo_size", seq: 1, size_bytes: 0, freed_bytes: 1.2 * GB });
		expect(text()).toContain("Freed 1.2 GB.");
		expect(button("Free up…").disabled).toBe(true);
	});

	it("says so when it can't", () => {
		event({ type: "error", seq: 1, code: "loopback_only", message: "x", in_reply_to: "get_undo_size" });
		expect(text()).toContain(COMPUTER_ONLY);
		event({ type: "undo_size", seq: 1, size_bytes: GB, freed_bytes: null });
		click("Free up…");
		click("Free up 1.0 GB");
		mocks.state?.("disconnected");
		flushSync();
		expect(text()).toContain("No connection to the daemon.");
		expect(button("Free up…").disabled).toBe(false);
	});

	it("has a frame of its own in Retro, where a second title would lie on its button", () => {
		const before = look.current;
		setLook("retro");
		const about = mount(SettingsAbout, { target: document.body });
		flushSync();
		try {
			const frames = [...document.querySelectorAll('[data-part~="group-frame"]')];
			const titles = frames.map((f) => [...f.querySelectorAll('[data-part~="group-title"]')].map((t) => t.textContent));
			expect(titles).toContainEqual(["Undo"]);
			expect(titles).toContainEqual(["Support bundle"]);
		} finally {
			unmount(about);
			setLook(before);
		}
	});
});
