// A server that the agent started runs in the chat's closed-off space (TD-5592), and the
// engine gives it a port of this computer: its own number when that is free here. Before
// the window opens an address of this computer for a chat, it asks which one that is.

import { sendToDaemon } from "./connection-status.svelte.js";
import { claimInline } from "./inline-errors";
import { isTauri } from "./open-file";
import type { DaemonEventUnion } from "./protocol";

/** An engine that doesn't answer must not keep the page from opening. */
const WAIT_MS = 2000;
const HERE = /^(?:localhost|(?:[a-z0-9-]+\.)+localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1?\])$/i;

let waiting: { chat: string; port: number; answer: (at: number | null) => void }[] = [];

export function reduceSpaceServers(event: DaemonEventUnion): void {
	if (event.type === "server_reached") {
		const mine = waiting.filter((w) => w.chat === event.session_id && w.port === event.port);
		waiting = waiting.filter((w) => !mine.includes(w));
		for (const w of mine) w.answer(event.at ?? null);
	} else if (event.type === "error" && event.in_reply_to === "reach_server") {
		claimInline(event);
		const all = waiting;
		waiting = [];
		for (const w of all) w.answer(null);
	}
}

/** *url* as this computer reaches it: another port only for a server in *chat*'s space. */
export async function reachable(chat: string | null, url: string): Promise<string> {
	if (chat === null || !isTauri()) return url;
	let parts: URL;
	try {
		parts = new URL(url);
	} catch {
		return url;
	}
	if (!/^https?:$/.test(parts.protocol) || !HERE.test(parts.hostname)) return url;
	const port = parts.port === "" ? (parts.protocol === "https:" ? 443 : 80) : Number(parts.port);
	const at = await new Promise<number | null>((resolve) => {
		const timer = setTimeout(() => answer(null), WAIT_MS);
		const entry = { chat, port, answer };
		function answer(said: number | null): void {
			clearTimeout(timer);
			waiting = waiting.filter((w) => w !== entry);
			resolve(said);
		}
		waiting.push(entry);
		if (!sendToDaemon({ type: "reach_server", session_id: chat, port })) answer(null);
	});
	if (at === null || at === port) return url;
	parts.port = String(at);
	return parts.href;
}
