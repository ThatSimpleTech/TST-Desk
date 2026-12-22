// @vitest-environment jsdom
// TD-5508: a quick-entry message outlives the overlay until the engine
// confirms it, stored where the main window finds it.

import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ClientMessageUnion, DaemonEventUnion, UserMessage } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	connect: async () => {},
	onDaemonEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {};
	},
	attachToSession: () => {},
	ws: { state: "connected" },
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));
vi.mock("./last-workspace", () => ({
	readLastWorkspace: async () => "/workspace",
	hideQuickEntryOverlay: async () => {},
}));

import { hub } from "./hub.svelte.js";
import { createMessageOutbox } from "./message-outbox";
import { bootQuickEntry, quickEntry, resetQuickEntryStore, sendQuickEntry } from "./quick-entry.svelte.js";

const row = {
	session_id: "s1",
	workspace_path: "/workspace",
	state: "idle",
	created_at: "2026-10-20T10:00:00Z",
	updated_at: "2026-10-20T10:00:00Z",
	event_count: 0,
	archived: false,
	starred: false,
};

/** What the main window reads from the storage the two share. */
const kept = () => createMessageOutbox().list();

async function send(text: string): Promise<UserMessage> {
	await bootQuickEntry();
	mocks.handler?.({ type: "session_list", sessions: [row] } as unknown as DaemonEventUnion);
	quickEntry.draft = text;
	expect(sendQuickEntry()).toBe(true);
	return mocks.sent.find((m) => m.type === "user_message") as UserMessage;
}

describe("a quick-entry message", () => {
	beforeEach(() => {
		mocks.sent.length = 0;
		localStorage.clear();
		resetQuickEntryStore();
		hub.messageIds = true;
	});

	it("is kept with the id it went out with until the engine confirms it", async () => {
		const sent = await send("buy milk");
		expect(kept()).toMatchObject([{ id: sent.message_id, sessionId: "s1", text: "buy milk", mode: "turn" }]);
		mocks.handler?.({
			type: "user_message_accepted",
			session_id: "s1",
			message_id: sent.message_id,
		} as DaemonEventUnion);
		expect(kept()).toEqual([]);
	});

	it("is left for its chat with the reason when it is refused", async () => {
		const sent = await send("buy milk");
		mocks.handler?.({
			type: "error",
			code: "daemon_draining",
			message: "Restarting.",
			message_id: sent.message_id,
		} as unknown as DaemonEventUnion);
		expect(kept()).toMatchObject([{ text: "buy milk", refused: { message: "Restarting." } }]);
	});

	it("is not kept for an engine that confirms nothing", async () => {
		hub.messageIds = false;
		await send("buy milk");
		expect(kept()).toEqual([]);
	});
});
