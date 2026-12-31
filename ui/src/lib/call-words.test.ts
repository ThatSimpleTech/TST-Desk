import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";
import { callWords } from "./call-words";

// The same cases as core/tests/test_call_words.py: one rule, in two languages (TD-5612).
const CASES = JSON.parse(
	readFileSync(resolve(process.cwd(), "../core/tests/fixtures/call_words.json"), "utf-8"),
) as { summary: string; words: string }[];

it.each(CASES)("says in plain words: $summary", ({ summary, words }) => {
	expect(callWords(summary)).toBe(words);
});
