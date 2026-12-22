// Mount surface for e2e/open-at-latest.spec.ts (TD-5511): a conversation in
// the real message list, in a browser that lays it out. jsdom has no layout,
// so what the list does while its rows are measured only shows here.

import { mount, unmount } from "svelte";
import "../../../app.css";
import MessageList from "./MessageList.svelte";
import type { ChatMessage } from "../../chat-store";

export interface ListReading {
	/** How far above the bottom each frame that could be seen was, in px. */
	seen: number[];
	/** Where it ended up. */
	fromBottom: number;
	jumpButton: boolean;
	lastRow: string;
}

const pane = document.getElementById("pane") as HTMLElement;
let app: ReturnType<typeof mount> | null = null;

/** Replies of very different lengths, so no guessed row height is right. */
function conversation(turns: number): ChatMessage[] {
	return Array.from({ length: turns * 2 }, (_, i) => ({
		id: `m${i}`,
		role: i % 2 === 0 ? "user" : "assistant",
		text:
			i % 2 === 0
				? `ask ${i}`
				: `reply ${i}\n\n` + "A line of the reply, long enough to wrap in a narrow pane.\n\n".repeat(1 + ((i * 7) % 40)),
		complete: true,
		at: 0,
	})) as ChatMessage[];
}

const scroller = () => pane.querySelector(".scroll") as HTMLElement;
const fromBottom = (el: HTMLElement) => Math.round(el.scrollHeight - el.clientHeight - el.scrollTop);

async function open(turns: number): Promise<ListReading> {
	if (app !== null) void unmount(app);
	app = mount(MessageList, { target: pane, props: { messages: conversation(turns) } });
	const seen: number[] = [];
	for (let frame = 0; frame < 60; frame++) {
		await new Promise(requestAnimationFrame);
		const sizer = pane.querySelector(".sizer");
		if (sizer !== null && getComputedStyle(sizer).opacity !== "0") seen.push(fromBottom(scroller()));
	}
	return {
		seen,
		fromBottom: fromBottom(scroller()),
		jumpButton: pane.querySelector(".jump") !== null,
		lastRow: [...pane.querySelectorAll(".sizer > .row")].at(-1)?.getAttribute("aria-posinset") ?? "",
	};
}

declare global {
	interface Window {
		__listHarness?: { open: typeof open };
	}
}

window.__listHarness = { open };
