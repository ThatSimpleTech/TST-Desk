import { describe, expect, it } from "vitest";
import { speakable } from "./speakable";

const said = (markdown: string) => speakable(markdown).join(" ");

describe("speakable", () => {
	it("reads the words and leaves the markup", () => {
		expect(said("## Done\n\nThe **phone** app is _built_ with `gradle`.")).toBe(
			"Done. The phone app is built with gradle.",
		);
	});

	it("skips code blocks, tables, pictures and rules", () => {
		const markdown = [
			"Before.",
			"```ts\nconst secret = 1;\n```",
			"| a | b |\n| - | - |\n| cell | cell |",
			"![a chart](chart.png)",
			"---",
			"After.",
		].join("\n\n");
		expect(said(markdown)).toBe("Before. After.");
	});

	it("says a link's name and never an address", () => {
		expect(said("See [the guide](https://example.com/a?b=1) for more.")).toBe(
			"See the guide for more.",
		);
		expect(said("It is at https://example.com/a now.")).toBe("It is at now.");
	});

	it("ends each list item and heading, so they are not run together", () => {
		expect(said("# Next\n\n- Wash the car\n- Buy milk\n  - Two litres")).toBe(
			"Next. Wash the car. Buy milk. Two litres.",
		);
	});

	it("reads a checklist's words", () => {
		expect(said("- [x] Built it\n- [ ] Ship it")).toBe("Built it. Ship it.");
	});

	it("drops emoji", () => {
		expect(said("All green ✅ 🎉 today.")).toBe("All green today.");
	});

	it("says money the way people do", () => {
		expect(said("It costs $20 a month.")).toBe("It costs 20 dollars a month.");
		expect(said("From $4.50 to $1,200.00, or £1.")).toBe("From 4 dollars 50 to 1,200 dollars, or 1 pound.");
		expect(said("It took $0.05, not $3.02 or $0.0015.")).toBe(
			"It took 5 cents, not 3 dollars and 2 cents or 0.0015 dollars.",
		);
		expect(said("Sales hit $1.2 million, up from $800K.")).toBe(
			"Sales hit 1.2 million dollars, up from 800 thousand dollars.",
		);
	});

	it("says about and to for ~ and a range, and leaves dates and ids alone", () => {
		expect(said("It takes ~3 minutes, or 5-10 with ~$2 of tokens.")).toBe(
			"It takes about 3 minutes, or 5 to 10 with about 2 dollars of tokens.",
		);
		const plain = "On 2026-12-22 we won 3-2 with TD-5509 and version 1.2-3.4.5.";
		expect(said(plain)).toBe(plain);
	});

	it("keeps the first piece short and joins the short ones after it", () => {
		expect(speakable("All five checks passed. Yes. It is fast. I also ran the whole suite again.")).toEqual([
			"All five checks passed.",
			"Yes. It is fast. I also ran the whole suite again.",
		]);
	});

	it("does not end a sentence at a short form", () => {
		expect(speakable("I asked Dr. Smith about the results of it. Then I left the building for good.")).toEqual([
			"I asked Dr. Smith about the results of it.",
			"Then I left the building for good.",
		]);
	});

	it("cuts a very long sentence, and loses none of it", () => {
		const words = Array.from({ length: 120 }, (_, i) => `word${i}`).join(" ");
		const pieces = speakable(`${words}.`);
		expect(pieces.length).toBeGreaterThan(3);
		for (const piece of pieces) expect(piece.length).toBeLessThanOrEqual(220);
		expect(pieces.join(" ")).toBe(`${words}.`);
	});

	it("has nothing to say for a reply that is all code", () => {
		expect(speakable("```\nls -la\n```")).toEqual([]);
		expect(speakable("")).toEqual([]);
	});
});
