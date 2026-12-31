// Mount surface for e2e/open-at-latest.spec.ts (TD-5511): a conversation in
// the real message list, in a browser that lays it out. jsdom has no layout,
// so what the list does while its rows are measured only shows here.

import { mount, unmount } from "svelte";
import { fromStore, writable } from "svelte/store";
import "../../../app.css";
import MessageList from "./MessageList.svelte";
import type { ChatMessage } from "../../chat-store";

export interface ListReading {
	/** How far above the bottom each frame that could be seen was, in px. */
	seen: number[];
	/** Where it ended up. */
	fromBottom: number;
	jumpButton: boolean;
	/** The first and last message drawn, counted from 1. */
	firstRow: string;
	lastRow: string;
}

const pane = document.getElementById("pane") as HTMLElement;
let app: ReturnType<typeof mount> | null = null;

/** Replies of very different lengths, so no guessed row height is right, or
 *  all of one line. */
function conversation(turns: number, short: boolean): ChatMessage[] {
	return Array.from({ length: turns * 2 }, (_, i) => ({
		id: `m${i}`,
		role: i % 2 === 0 ? "user" : "assistant",
		text:
			i % 2 === 0
				? `ask ${i}`
				: `reply ${i}` +
					(short ? "" : "\n\nA line of the reply, long enough to wrap in a narrow pane.".repeat(1 + ((i * 7) % 40))),
		complete: true,
		at: 0,
	})) as ChatMessage[];
}

const scroller = () => pane.querySelector(".scroll") as HTMLElement;
const fromBottom = (el: HTMLElement) => Math.round(el.scrollHeight - el.clientHeight - el.scrollTop);

async function open(turns: number, short = false): Promise<ListReading> {
	if (app !== null) void unmount(app);
	app = mount(MessageList, { target: pane, props: { messages: conversation(turns, short) } });
	const seen: number[] = [];
	for (let frame = 0; frame < 60; frame++) {
		await new Promise(requestAnimationFrame);
		const sizer = pane.querySelector(".sizer");
		if (sizer !== null && getComputedStyle(sizer).opacity !== "0") seen.push(fromBottom(scroller()));
	}
	return { seen, ...reading() };
}

function reading(): Omit<ListReading, "seen"> {
	const rows = [...pane.querySelectorAll(".sizer > .row")].map((row) => row.getAttribute("aria-posinset") ?? "");
	return {
		fromBottom: fromBottom(scroller()),
		jumpButton: pane.querySelector(".jump") !== null,
		firstRow: rows[0] ?? "",
		lastRow: rows.at(-1) ?? "",
	};
}

/** Opened while nobody can see the window, which then draws no frames: what
 *  stands in the pane a second later. */
async function openUnseen(turns: number, short = false): Promise<Omit<ListReading, "seen">> {
	const real = window.requestAnimationFrame;
	window.requestAnimationFrame = () => 0;
	try {
		if (app !== null) void unmount(app);
		app = mount(MessageList, { target: pane, props: { messages: conversation(turns, short) } });
		await new Promise((resolve) => setTimeout(resolve, 1_000));
		return reading();
	} finally {
		window.requestAnimationFrame = real;
	}
}

/** The reader is at the top of a long chat, and so many older messages come in
 *  front (TD-5597). How far below the top of the pane the message that was the
 *  first one stands afterwards, in px; null when it is not drawn. */
async function loadOlder(count: number): Promise<number | null> {
	if (app !== null) void unmount(app);
	const shown = conversation(20, false);
	const rows = writable<ChatMessage[]>([
		{ id: "cut", role: "notice", notice: "truncated", text: "", complete: true, at: null },
		...shown,
	]);
	const list = fromStore(rows);
	app = mount(MessageList, {
		target: pane,
		props: {
			get messages() {
				return list.current;
			},
		},
	});
	const frames = async (n: number): Promise<void> => {
		for (let frame = 0; frame < n; frame++) await new Promise(requestAnimationFrame);
	};
	await frames(60);
	scroller().scrollTop = 0;
	await frames(20);
	rows.set([...conversation(count / 2, false).map((row) => ({ ...row, id: `older-${row.id}` })), ...shown]);
	await frames(60);
	const row = pane.querySelector(`.sizer > .row[aria-posinset="${count + 1}"]`);
	return row === null ? null : Math.round(row.getBoundingClientRect().top - scroller().getBoundingClientRect().top);
}

declare global {
	interface Window {
		__listHarness?: { open: typeof open; openUnseen: typeof openUnseen; loadOlder: typeof loadOlder };
	}
}

window.__listHarness = { open, openUnseen, loadOlder };
