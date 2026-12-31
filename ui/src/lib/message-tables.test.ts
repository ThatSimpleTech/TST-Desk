// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { markShortCells, SHORT_CELL } from "./message-tables";

describe("markShortCells", () => {
	it("marks a date and a number, not a sentence", () => {
		const message = document.createElement("div");
		message.innerHTML = `<table><thead><tr><th>Date</th><th>Note</th></tr></thead><tbody><tr><td>28 March 2026</td><td>${"a word ".repeat(9)}</td></tr></tbody></table>`;
		markShortCells(message);
		expect([...message.querySelectorAll("[data-short]")].map((cell) => cell.textContent)).toEqual(["Date", "Note", "28 March 2026"]);
	});

	it("counts the words, not the spaces round them", () => {
		const message = document.createElement("div");
		message.innerHTML = `<table><tbody><tr><td>  ${"x".repeat(SHORT_CELL)}  </td><td>${"x".repeat(SHORT_CELL + 1)}</td></tr></tbody></table>`;
		markShortCells(message);
		expect(message.querySelectorAll("[data-short]").length).toBe(1);
	});
});
