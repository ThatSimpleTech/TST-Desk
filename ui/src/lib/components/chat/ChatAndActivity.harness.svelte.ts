// Mount surface for e2e/chat-scroll.spec.ts (TD-5469): the real message list
// beside the real Activity pane, in a browser that lays them out. jsdom has no
// layout, so a jump that lands and is taken back only shows here.

import { mount, unmount } from "svelte";
import "../../../app.css";
import type { ChatMessage } from "../../chat-store";
import { entries } from "../../timeline-store.svelte.js";
import ActivityTimeline from "../ActivityTimeline.svelte";
import MessageList from "./MessageList.svelte";

export interface ChatView {
	/** How far the chat stands above its end, in px. */
	fromEnd: number;
	/** The first and last message in view, counted from 1. */
	first: number;
	last: number;
	/** "Jump to latest" is offered. */
	letGo: boolean;
}

const chat = document.getElementById("chat") as HTMLElement;
const activity = document.getElementById("activity") as HTMLElement;
let mounted: ReturnType<typeof mount>[] = [];

/** Replies of very different lengths, so no guessed row height is right. */
function conversation(turns: number): ChatMessage[] {
	return Array.from({ length: turns * 2 }, (_, i) => ({
		id: `m${i}`,
		role: i % 2 === 0 ? "user" : "assistant",
		turnId: `turn-${Math.floor(i / 2) + 1}`,
		text:
			i % 2 === 0
				? `ask ${i / 2 + 1}`
				: "A line of the reply, long enough to wrap in a narrow pane.\n\n".repeat(1 + ((i * 7) % 12)),
		complete: true,
		at: 0,
	})) as ChatMessage[];
}

const frames = async (n: number) => {
	for (let i = 0; i < n; i++) await new Promise(requestAnimationFrame);
};

/** A chat of *turns* turns just opened, with its turns in the Activity pane. */
async function open(turns: number): Promise<ChatView> {
	for (const app of mounted) void unmount(app);
	const messages = $state(conversation(turns));
	entries.length = 0;
	for (let n = 1; n <= turns; n++) {
		const id = `turn:${n}`;
		entries.push({ id, kind: "turn", seq: n, title: `Turn ${n}`, preview: `ask ${n}`, details: { turn_id: `turn-${n}` } });
	}
	mounted = [
		mount(MessageList, { target: chat, props: { messages } }),
		mount(ActivityTimeline, { target: activity }),
	];
	await frames(60);
	return view();
}

function view(): ChatView {
	const el = chat.querySelector(".scroll") as HTMLElement;
	const box = el.getBoundingClientRect();
	const rows = [...el.querySelectorAll("[aria-posinset]")]
		.filter((row) => {
			const at = row.getBoundingClientRect();
			return at.bottom > box.top + 20 && at.top < box.bottom - 5;
		})
		.map((row) => Number(row.getAttribute("aria-posinset")));
	return {
		fromEnd: Math.round(el.scrollHeight - el.clientHeight - el.scrollTop),
		first: Math.min(...rows),
		last: Math.max(...rows),
		letGo: chat.querySelector(".jump") !== null,
	};
}

const harness = { open, view };

declare global {
	interface Window {
		__chatHarness?: typeof harness;
	}
}

window.__chatHarness = harness;
