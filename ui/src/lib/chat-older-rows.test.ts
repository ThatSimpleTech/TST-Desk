// @vitest-environment jsdom
//
// The buttons on a row that leaves something out (TD-5597): older messages, and
// the rest of a long one. The store is the real one, over a socket that only
// writes down what is sent.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, HistoryMessage } from "./protocol";

const sent = vi.hoisted(() => [] as ClientMessageUnion[]);
vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<object>()),
	sendToDaemon: (msg: ClientMessageUnion) => {
		sent.push(msg);
		return true;
	},
}));

import MessageBubble from "./components/chat/MessageBubble.svelte";
import { chat, selectSession, teardownChat } from "./chat-store.svelte.js";
import { applyHistory, applyHistoryPart } from "./chat-history";

let target: HTMLElement;
let row: ReturnType<typeof mount> | null = null;
let next = 0;
const id = (): string => `m${next++}`;

function show(message: Partial<HistoryMessage>, older: string | null = null): void {
	selectSession("s1", "idle");
	applyHistory(
		chat,
		{
			type: "conversation_history",
			session_id: "s1",
			seq: 1,
			user_turns: 1,
			truncated: older !== null,
			older,
			messages: [{ role: "user", text: "", tools: [], user_index: 0, folded_turns: 0, ...message }],
		},
		id,
	);
	// The list hands a row its message; the first one is the one under test.
	row = mount(MessageBubble as Component<{ message: unknown }>, { target, props: { get message() { return chat.messages[0]; } } });
	flushSync();
}

function whole(part: string, text: string): void {
	const answer = { type: "history_part", session_id: "s1", seq: 1, part, truncated: false, older: null } as const;
	applyHistoryPart(chat, { ...answer, messages: [{ role: "user", text, tools: [], user_index: 0, folded_turns: 0 }] }, id);
	flushSync();
}

const more = () => target.querySelector<HTMLButtonElement>('[data-part~="chat-more"]');

beforeEach(() => {
	sent.length = 0;
	target = document.createElement("div");
	document.body.appendChild(target);
});

afterEach(() => {
	if (row !== null) unmount(row);
	row = null;
	teardownChat();
	target.remove();
});

describe("a row that leaves something out", () => {
	it("offers the older messages, once", () => {
		show({ text: "old" }, "s7");
		expect(target.textContent).toContain("Older messages in this chat are not shown.");
		expect(more()?.textContent?.trim()).toBe("Show older messages");
		more()?.click();
		flushSync();
		expect(sent.at(-1)).toEqual({ type: "load_history", session_id: "s1", part: "s7" });
		expect(more()?.disabled).toBe(true);
		expect(more()?.textContent?.trim()).toBe("Loading");
	});

	it("offers the rest of a long message, and no button once it is whole", () => {
		show({ text: "start ...", whole: "w1" });
		expect(more()?.textContent?.trim()).toBe("Show the whole message");
		more()?.click();
		whole("w1", "start to end");
		expect(target.textContent).toContain("start to end");
		expect(more()).toBeNull();
	});

	it("offers the whole of a reply and of a summary", () => {
		show({ role: "assistant", text: "reply ...", whole: "w2" });
		expect(more()?.textContent?.trim()).toBe("Show the whole message");
		if (row !== null) unmount(row);
		teardownChat();
		show({ role: "summary", text: "sum ...", whole: "w3", user_index: null, folded_turns: 2 });
		target.querySelector<HTMLButtonElement>('[aria-expanded="false"]')?.click();
		flushSync();
		expect(more()?.textContent?.trim()).toBe("Show the whole summary");
	});

	it("opens the edit box with the whole text", () => {
		show({ text: "start ...", whole: "w1" });
		target.querySelector<HTMLButtonElement>('[aria-label="Edit message"]')?.click();
		flushSync();
		expect(target.querySelector("textarea")).toBeNull();
		expect(sent.at(-1)).toMatchObject({ type: "load_history", part: "w1" });
	});
});

export type { DaemonEventUnion };
