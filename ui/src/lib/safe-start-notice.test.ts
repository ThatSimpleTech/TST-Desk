// @vitest-environment jsdom
//
// CHAT-01, from the packaged check of 0.5.10: after a safe start, opening a
// chat with ⌘1 left the notice up, because only a later session list ended
// safe start. Any open chat ends it now.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	onEvent: () => () => {},
	onDaemonEvent: () => () => {},
	sendToDaemon: () => true,
}));

import SafeStartNotice from "./components/SafeStartNotice.svelte";
import { chat } from "./chat-store.svelte.js";
import { safeStart } from "./safe-start.svelte.js";

let target: HTMLElement;
let app: ReturnType<typeof mount>;

beforeEach(() => {
	chat.sessionId = null;
	safeStart.active = true;
	target = document.createElement("div");
	document.body.appendChild(target);
	app = mount(SafeStartNotice, { target });
	flushSync();
});

afterEach(() => {
	unmount(app);
	target.remove();
	chat.sessionId = null;
	safeStart.active = false;
});

describe("the safe-start notice", () => {
	it("shows on New chat and goes as soon as any chat is open", () => {
		expect(target.textContent).toContain("Safe start");
		chat.sessionId = "picked-with-cmd-1";
		flushSync();
		expect(target.textContent).not.toContain("Safe start");
		expect(safeStart.active).toBe(false);
	});
});
