// SHELL-03: error envelopes have no seq. Two of them must not share a key.
import { describe, expect, it } from "vitest";

import type { DaemonEventUnion } from "./protocol";
import { eventToEntry } from "./timeline";

function daemonError(message: string): DaemonEventUnion {
	return { type: "error", code: "terminal_failed", message } as unknown as DaemonEventUnion;
}

describe("seq-less timeline entries", () => {
	it("give two errors different ids", () => {
		const first = eventToEntry(daemonError("first"));
		const second = eventToEntry(daemonError("second"));
		expect(first?.id).toBeDefined();
		expect(first?.id).not.toBe(second?.id);
		expect(first?.id).not.toContain("undefined");
	});

	it("keep one error's id across re-renders", () => {
		const event = daemonError("same");
		expect(eventToEntry(event)?.id).toBe(eventToEntry(event)?.id);
	});

	it("still key a logged event by its seq", () => {
		const event = { ...daemonError("logged"), seq: 42 } as DaemonEventUnion;
		expect(eventToEntry(event)?.id).toBe("error:42");
	});
});
