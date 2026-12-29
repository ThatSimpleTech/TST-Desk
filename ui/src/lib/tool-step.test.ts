// TD-5522: what a step says it works on, in the chat's folds and in the
// status line.
import { describe, expect, it } from "vitest";
import { stepWords, TARGET_CHARS, toolTarget } from "./tool-step";

describe("a step names what it works on", () => {
	const cases: [string, Record<string, unknown>, string, string][] = [
		["fs_read", { path: "src/app.py" }, "src/app.py", "Reading src/app.py"],
		["fs_write", { path: "notes.txt", content: "x" }, "notes.txt", "Writing notes.txt"],
		["fs_edit", { path: "notes.txt" }, "notes.txt", "Editing notes.txt"],
		["fs_list", { path: "docs" }, "docs", "Listing docs"],
		["fs_grep", { pattern: "parse_date" }, "parse_date", "Searching the files for “parse_date”"],
		["shell", { command: "npm  test\n" }, "npm test", "Running npm test"],
		["web_fetch", { url: "https://example.com/a/b?q=1" }, "example.com", "Reading example.com"],
		["web_search", { query: "tide tables" }, "tide tables", "Searching the web for “tide tables”"],
		["workflow", { tasks: [1, 2] }, "2 tasks", "Helpers are working on 2 tasks"],
		["delegate", { agent: "reviewer", task: "x" }, "reviewer", "A helper is working: reviewer"],
		["task_list", { tasks: [] }, "", "Updating the to-do list"],
		["browser_read", {}, "", "Using the browser"],
		["browser_check", { steps: [{ wait: 5 }] }, "", "Checking a page"],
		["browser_check", { open: "site/shop.html" }, "site/shop.html", "Checking site/shop.html"],
		["desktop_click", {}, "", "Using the computer"],
		["my_server_tool", { path: "x" }, "", "Using my_server_tool"],
	];
	it.each(cases)("%s", (name, args, target, words) => {
		expect(toolTarget(name, args)).toBe(target);
		expect(stepWords(name, args)).toBe(words);
	});

	it("names a checked page's pictures by their sizes (TD-5591)", () => {
		const args = { open: "http://localhost:3000/cart?a=1", sizes: ["1280x720", "390x844"] };
		expect(stepWords("browser_check", args)).toBe("Checking localhost:3000 at 1280x720, 390x844");
		expect(stepWords("browser_check", { sizes: ["390x844"] })).toBe("Checking a page");
		expect(stepWords("browser_check", { open: "a.html", sizes: 7 })).toBe("Checking a.html");
	});

	it("says less, never something wrong, when the arguments are missing or odd", () => {
		expect(toolTarget("shell", undefined)).toBe("");
		expect(stepWords("shell", { command: 7 })).toBe("Running a command");
		expect(stepWords("fs_read", { _raw: "{" })).toBe("Reading a file");
		expect(toolTarget("web_fetch", { url: "not a url" })).toBe("not a url");
	});

	it("shows the first 60 characters of a command, and the end of a long path", () => {
		expect(toolTarget("shell", { command: "a".repeat(80) })).toBe(`${"a".repeat(TARGET_CHARS)}…`);
		const deep = toolTarget("fs_read", { path: `${"d/".repeat(50)}app.py` });
		expect(deep.startsWith("…")).toBe(true);
		expect(deep.endsWith("/app.py")).toBe(true);
	});
});
