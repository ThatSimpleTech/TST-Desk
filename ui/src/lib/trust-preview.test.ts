// SECUX2-01 (audit of 0.5.8): the trust card shows each file's text.
import { describe, expect, it } from "vitest";
import { PREVIEW_LINES, previewOf } from "./trust-preview";

describe("the trust card's file preview", () => {
	it("shows a short file whole", () => {
		expect(previewOf("one\ntwo\n", false)).toEqual({ shown: "one\ntwo", hidden: 0 });
	});

	it("shows the first 40 lines of a long file and counts the rest", () => {
		const text = Array.from({ length: 100 }, (_, i) => `line ${i}`).join("\n");
		const preview = previewOf(text, false);
		expect(preview.shown.split("\n")).toHaveLength(PREVIEW_LINES);
		expect(preview.hidden).toBe(60);
	});

	it("shows everything after Show all", () => {
		const text = Array.from({ length: 100 }, (_, i) => `line ${i}`).join("\n");
		expect(previewOf(text, true)).toEqual({ shown: text, hidden: 0 });
	});
});
