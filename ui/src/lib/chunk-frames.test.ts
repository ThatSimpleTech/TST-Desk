// PERF-01 / PERF2-08: streamed chunks reach the transcript at most once a frame.

import { describe, expect, it } from "vitest";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { createChunkFrames, frameDelay } from "./chunk-frames";
import type { DaemonEventUnion } from "./protocol";

function delta(seq: number, text: string, response = "r1"): DaemonEventUnion {
	return { type: "assistant_delta", session_id: "s1", delta: text, response_id: response, seq } as DaemonEventUnion;
}

/** A scheduler the test runs by hand: one "frame" per run(). */
function manualFrames() {
	const queued: (() => void)[] = [];
	return {
		schedule: (flush: () => void) => void queued.push(flush),
		run: () => {
			for (const flush of queued.splice(0)) flush();
		},
		pending: () => queued.length,
	};
}

describe("chunk frames", () => {
	it("joins every chunk that arrives in one frame into one update", () => {
		const applied: DaemonEventUnion[] = [];
		const frames = manualFrames();
		const chunks = createChunkFrames((e) => applied.push(e), frames.schedule, () => 0);
		for (let n = 0; n < 5541; n++) chunks.push(delta(n + 1, `w${n} `));
		expect(applied).toHaveLength(0);
		frames.run();
		expect(applied).toHaveLength(1);
		const only = applied[0] as Extract<DaemonEventUnion, { type: "assistant_delta" }>;
		expect(only.delta.startsWith("w0 w1 ")).toBe(true);
		expect(only.delta.endsWith("w5540 ")).toBe(true);
		expect(only.seq).toBe(5541);
	});

	it("applies what it holds before any other event, so order is kept", () => {
		const applied: string[] = [];
		const frames = manualFrames();
		const chunks = createChunkFrames((e) => applied.push(e.type), frames.schedule, () => 0);
		chunks.push(delta(1, "a"));
		chunks.push({ type: "tool_call", session_id: "s1", tool_call_id: "c", name: "read", arguments: {}, seq: 2 } as DaemonEventUnion);
		chunks.push(delta(3, "b"));
		frames.run();
		expect(applied).toEqual(["assistant_delta", "tool_call", "assistant_delta"]);
	});

	it("never joins two responses or reasoning with the answer", () => {
		const applied: DaemonEventUnion[] = [];
		const frames = manualFrames();
		const chunks = createChunkFrames((e) => applied.push(e), frames.schedule, () => 0);
		chunks.push({ type: "assistant_reasoning", session_id: "s1", delta: "think", seq: 1 } as DaemonEventUnion);
		chunks.push(delta(2, "a", "r1"));
		chunks.push(delta(3, "b", "r2"));
		frames.run();
		expect(applied.map((e) => e.type)).toEqual(["assistant_reasoning", "assistant_delta", "assistant_delta"]);
	});

	it("waits longer between renders as the reply grows, up to a cap", () => {
		expect(frameDelay(0)).toBe(0);
		expect(frameDelay(100_000)).toBe(50);
		expect(frameDelay(10_000_000)).toBe(250);
	});
});

describe("the chat store with frames", () => {
	function store() {
		const frames = manualFrames();
		const deps: ChatDeps = {
			send: () => true,
			attach: () => {},
			detach: () => {},
			drafts: { restore: () => "", schedule: () => {}, flush: () => {} },
			frames: frames.schedule,
		};
		const state = createChatState();
		const chat = createChatStore(deps, state);
		chat.applyEvent({
			type: "session_list",
			seq: 1,
			sessions: [
				{
					session_id: "s1",
					workspace_path: "/w",
					state: "idle",
					created_at: "2026-10-20T10:00:00Z",
					updated_at: "2026-10-20T10:00:00Z",
					event_count: 0,
					archived: false,
					starred: false,
				},
			],
		} as DaemonEventUnion);
		return { chat, state, frames };
	}

	it("shows a 5,541-chunk reply after one update, with all its text", () => {
		const { chat, state, frames } = store();
		for (let n = 0; n < 5541; n++) chat.applyEvent(delta(n + 2, `w${n} `));
		frames.run();
		const reply = state.messages.filter((m) => m.role === "assistant");
		expect(reply).toHaveLength(1);
		expect(reply[0].text.split(" ").filter(Boolean)).toHaveLength(5541);
	});

	it("puts streamed text in the transcript before a send is handled", () => {
		const { chat, state, frames } = store();
		chat.applyEvent(delta(2, "partial answer"));
		expect(frames.pending()).toBe(1);
		// Mid-turn the send is queued; the text held for the frame is in place first.
		chat.sendUserMessage("follow-up");
		expect(state.messages.map((m) => m.role)).toEqual(["assistant"]);
		expect(state.messages[0].text).toBe("partial answer");
		expect(state.queued.map((q) => q.text)).toEqual(["follow-up"]);
	});
});
