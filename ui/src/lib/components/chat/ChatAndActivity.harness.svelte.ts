// Mount surface for e2e/chat-scroll.spec.ts (TD-5469): the real message list
// beside the real Activity pane, in a browser that lays them out. jsdom has no
// layout, so a jump that lands and is taken back only shows here, and so does
// a reader pulled down again by a reply that is still being written.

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
let messages = $state<ChatMessage[]>([]);
let pen: ReturnType<typeof setInterval> | undefined;

const WORDS = "the job reads each file in turn and writes what it found into a short note ".repeat(4).split(" ");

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
	clearInterval(pen);
	for (const app of mounted) void unmount(app);
	messages = conversation(turns);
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

/** The last reply grows by *speed* characters a second, by the clock, until the
 *  next chat is opened. */
function write(speed: number): void {
	const reply = messages[messages.length - 1];
	reply.complete = false;
	const began = performance.now();
	let written = 0;
	let word = 0;
	pen = setInterval(() => {
		const due = ((performance.now() - began) / 1000) * speed;
		let more = "";
		while (written + more.length < due) more += (++word % 40 === 0 ? "\n\n" : " ") + WORDS[word % WORDS.length];
		written += more.length;
		if (more !== "") reply.text += more;
	}, 16);
}

/** The person sends a message, and its reply grows by *speed* characters a second. */
async function send(speed: number): Promise<void> {
	clearInterval(pen);
	const id = `sent-${messages.length}`;
	messages.push({ id, role: "user", text: `ask ${id}`, complete: true, at: 0 } as ChatMessage);
	await frames(3);
	messages.push({ id: `${id}-reply`, role: "assistant", text: "Well,", complete: false, at: 0 } as ChatMessage);
	write(speed);
}

/** The person sends a message, and the model thinks for *lines* lines first. */
async function think(lines: number): Promise<void> {
	clearInterval(pen);
	const id = `asked-${messages.length}`;
	const text = "A line of the thinking, long enough to wrap in a narrow pane.\n\n".repeat(lines);
	messages.push({ id, role: "user", text: `ask ${id}`, complete: true, at: 0 } as ChatMessage);
	messages.push({
		id: `${id}-reply`,
		role: "assistant",
		text: "",
		complete: false,
		at: 0,
		parts: [{ kind: "reasoning", thinking: { text, startedAt: 0 } }],
	} as ChatMessage);
	await frames(30);
}

/** The thinking is over and folds up; the answer grows by *speed* characters a second. */
function answer(speed: number): void {
	const reply = messages[messages.length - 1];
	const [part] = reply.parts!;
	if (part.kind === "reasoning") part.thinking.ms = 5000;
	reply.parts!.push({ kind: "text", text: "Well," });
	const text = reply.parts![1] as { text: string };
	let word = 0;
	pen = setInterval(() => (text.text += ` ${WORDS[++word % WORDS.length]}`), 6000 / speed);
}

/** The last reply failed, with an error longer than its box. */
async function fail(): Promise<void> {
	const raw = Array.from({ length: 60 }, (_, n) => `line ${n + 1} of the error`).join("\n");
	const failure = { code: "provider_unreachable", again: true, raw, detail: "", model: "", host: "", credential: "" };
	Object.assign(messages[messages.length - 1], { failure, text: "" });
	await frames(30);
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

const harness = { answer, fail, open, send, think, view, write };

declare global {
	interface Window {
		__chatHarness?: typeof harness;
	}
}

window.__chatHarness = harness;
