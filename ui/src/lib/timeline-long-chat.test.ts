// TD-5540: opening a chat of thousands of steps looked through every entry
// for each result's approval card, which nearly no step has, and froze the
// window for seconds.

import { describe, expect, it } from "vitest";
import type { DaemonEventUnion } from "./protocol";
import { Timeline, type TimelineEntry } from "./timeline";

let seq = 0;
const call = (id: string) =>
	({ type: "tool_call", session_id: "s1", tool_call_id: id, name: "fs_read", arguments: {}, decision_class: "A", seq: ++seq }) as unknown as DaemonEventUnion;
const ask = (id: string) =>
	({ type: "approval_request", session_id: "s1", tool_call_id: id, tool: "shell", summary: "run it", arguments: {}, decision_class: "B", seq: ++seq }) as unknown as DaemonEventUnion;
const result = (id: string, error_code: string | null = null) =>
	({ type: "tool_result", session_id: "s1", tool_call_id: id, status: error_code === null ? "success" : "error", output: "", error_code, seq: ++seq }) as unknown as DaemonEventUnion;

/** The entries, counting how often one is read. */
function counted(): { storage: TimelineEntry[]; reads: () => number } {
	let reads = 0;
	const storage = new Proxy([] as TimelineEntry[], {
		get(target, key, receiver) {
			if (typeof key === "string" && /^\d+$/.test(key)) reads += 1;
			return Reflect.get(target, key, receiver);
		},
	});
	return { storage, reads: () => reads };
}

describe("a chat of thousands of steps (TD-5540)", () => {
	it("folds 5,000 steps without reading back through them", () => {
		const { storage, reads } = counted();
		const timeline = new Timeline(storage);
		timeline.bind("s1");
		for (let i = 0; i < 5000; i++) timeline.pushAll([call(`c${i}`), result(`c${i}`)]);
		expect(timeline.length).toBe(10_000);
		expect(reads()).toBeLessThan(10_000);
	});

	it("settles the latest card when a call id is used again", () => {
		const timeline = new Timeline();
		timeline.bind("s1");
		timeline.pushAll([call("call_0"), ask("call_0"), result("call_0", "approval_denied")]);
		timeline.pushAll([call("call_0"), ask("call_0"), result("call_0")]);
		const cards = timeline.entries.filter((e) => e.kind === "approval");
		expect(cards.map((c) => c.details.status)).toEqual(["denied", "approved"]);
	});

	it("forgets the cards of a chat it no longer shows", () => {
		const timeline = new Timeline();
		timeline.bind("s1");
		timeline.pushAll([call("a"), ask("a")]);
		timeline.clear();
		timeline.pushAll([call("b"), result("a")]);
		expect(timeline.entries.map((e) => e.kind)).toEqual(["tool_call", "tool_result"]);
		expect(timeline.entries[0].details.status).toBeUndefined();
	});
});
