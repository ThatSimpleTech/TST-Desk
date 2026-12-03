import { describe, expect, it } from "vitest";
import { redact, SK_KEY_SOURCE, skKeySpans } from "./redact";

// TD-5449: the sk- rule is found in one pass, with exactly the old regex's matches.
const OLD = new RegExp(SK_KEY_SOURCE, "g");

function oldSpans(text: string): [number, number][] {
	return [...text.matchAll(OLD)].map((m) => [m.index ?? 0, (m.index ?? 0) + m[0].length]);
}

const PIECES = [
	"sk-", "sk-", "x", "a", "Ask-", "task-", "-", "_", "--", "proj", "Tool", "API", "v2", "api03",
	"2026", "abcdefghijklmnopqrstuvwxyzabc", "AbCdEf", "Q7xZ", "0123456789", "ZZZZZ", " ", ".",
	"\n", "é", "k", "s", "ABCDE12345", "word", "Word", "aB",
];

function rng(seed: number): () => number {
	let state = seed;
	return () => {
		state = (state * 1103515245 + 12345) % 2147483648;
		return state / 2147483648;
	};
}

describe("sk- keys", () => {
	it("finds exactly what the old regex found", () => {
		const next = rng(5449);
		for (let i = 0; i < 20000; i++) {
			const n = 1 + Math.floor(next() * 40);
			let text = "";
			for (let k = 0; k < n; k++) text += PIECES[Math.floor(next() * PIECES.length)];
			expect(skKeySpans(text), text).toEqual(oldSpans(text));
		}
	});

	it("keeps words and catches keys, as before", () => {
		expect(redact("docs/tst-desk-gap-audit-2026-10-14.md")).toBe("docs/tst-desk-gap-audit-2026-10-14.md");
		expect(redact("task-tool-availability-check")).toBe("task-tool-availability-check");
		expect(redact("key sk-" + "abcdefghij1234567890abcd")).toBe("key [REDACTED]");
		expect(redact("\u001b[31msk-" + "Q7xZp9LmN2vB8kR4tY6w")).toBe("\u001b[31m[REDACTED]");
		expect(redact("xsk-foo-Ask-" + "abcdefghijklmnopq")).toBe("xsk-foo-A[REDACTED]");
	});

	it("reads a long run of xsk- once", () => {
		const text = "xsk-".repeat(100000);
		const started = performance.now();
		expect(redact(text)).toBe(text);
		expect(performance.now() - started).toBeLessThan(2000);
	});
});
