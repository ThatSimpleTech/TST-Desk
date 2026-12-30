// @vitest-environment jsdom
//
// TD-5593: the list a chat with "Ask me once, at the end" leaves. Each thing can
// be allowed or refused, one press answers all of it, and nothing is allowed
// that was not on the screen.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const connection = vi.hoisted(() => {
	const handlers = new Set<(event: unknown) => void>();
	return { handlers, sent: [] as unknown[], up: true };
});

vi.mock("./connection-status.svelte.js", () => ({
	onDaemonEvent: (handler: (event: unknown) => void) => {
		connection.handlers.add(handler);
		return () => connection.handlers.delete(handler);
	},
	onEvent: () => () => {},
	sendToDaemon: (msg: unknown) => {
		if (!connection.up) return false;
		connection.sent.push(msg);
		return true;
	},
}));

import { forgetChatAnswers } from "./card-answers";
import HeldAsksBar from "./components/HeldAsksBar.svelte";
import { answerMessage, canGo, goLabel, newChoice, openLine, type Choice } from "./held-asks";
import { bindHeldAsks, held } from "./held-asks-store.svelte.js";
import { projects } from "./projects.svelte.js";
import type { HeldAsk } from "./protocol";
import fixtures from "./protocol-fixtures.json";
import { leftGroups } from "./turn-ending";

const [PUBLISH, DATABASE] = fixtures.asks_waiting.asks as unknown as HeldAsk[];
const WRITE: HeldAsk = { ...PUBLISH, id: "tc-2", tool_name: "fs_write", summary: "Write notes.md", decision_class: "B", arguments: { path: "notes.md", content: "One" }, diff: "@@ -0,0 +1 @@\n+One\n" };
const PLAN: HeldAsk = { ...PUBLISH, id: "tc-p", kind: "plan", tool_name: "exit_plan_mode", summary: "Review the plan", arguments: {}, reason: "", plan: "1. Make **one**" };

let target: HTMLElement;
let bar: ReturnType<typeof mount> | null = null;

function come(event: Record<string, unknown>): void {
	for (const handler of connection.handlers) handler({ session_id: "s1", seq: 1, ...event });
	flushSync();
}

const waits = (...asks: HeldAsk[]): void => come({ type: "asks_waiting", asks });
const buttons = (): HTMLButtonElement[] => [...target.querySelectorAll<HTMLButtonElement>("button")];
const words = (el: Element): string => (el.textContent ?? "").replace(/\s+/g, " ").trim();
const rows = (): Element[] => [...target.querySelectorAll('[data-part~="asks-row"]')];
const go = (): HTMLButtonElement => target.querySelector<HTMLButtonElement>('[data-part~="question-send"]')!;

function press(label: string, root: Element = target): void {
	const found = [...root.querySelectorAll<HTMLButtonElement>("button")].find((b) => words(b) === label);
	expect(found, label).toBeDefined();
	found!.click();
	flushSync();
}

beforeEach(() => {
	forgetChatAnswers("s1");
	connection.sent.length = 0;
	connection.up = true;
	projects.surface = "home";
	bindHeldAsks(null);
	bindHeldAsks("s1");
	target = document.createElement("div");
	document.body.appendChild(target);
	bar = mount(HeldAsksBar, { target });
	flushSync();
});

afterEach(() => {
	if (bar !== null) unmount(bar);
	bar = null;
	target.remove();
});

describe("the list at the end", () => {
	it("shows each command whole with its reason, and one press allows all of it", () => {
		waits(PUBLISH, WRITE);
		expect(rows().map((row) => words(row.querySelector("pre")!))).toEqual(["npm publish", "@@ -0,0 +1 @@ +One"]);
		expect(words(rows()[0])).toContain("dangerous");
		expect(words(rows()[0])).toContain(PUBLISH.reason);
		expect(words(go())).toBe("Allow 2 and go on");
		go().click();
		flushSync();
		expect(connection.sent).toEqual([
			{ type: "answer_held_asks", session_id: "s1", allow: ["tc-1", "tc-2"], deny: [], answers: {} },
		]);
	});

	it("says of a step that is asked ahead that it runs later, and of no other", () => {
		const later = "Runs later, when the steps before it are done.";
		waits(PUBLISH, { ...PUBLISH, id: "tc-3", ahead: true });
		expect(rows().map((row) => words(row).split(later).length - 1)).toEqual([0, 1]);
	});

	it("shows the commands of one line below each other, for one answer", () => {
		const parts = ["npm publish", "git push \\\n  origin main", "rm -rf dist"];
		waits({ ...PUBLISH, arguments: { command: parts.join("\n") }, parts }, WRITE);
		expect(rows()).toHaveLength(2);
		const names = rows().map((row) => words(row.querySelector('[data-part~="approval-title"]')!));
		expect(names).toEqual(["Run these commands · dangerous", WRITE.summary]);
		expect(rows()[0].querySelector('[role="group"]')!.getAttribute("aria-label")).toBe("Your answer to: Run these commands");
		expect([...rows()[0].querySelectorAll("pre")].map((box) => box.textContent)).toEqual(parts);
		expect(words(target.querySelector('[data-part~="card-title"]')!)).toBe("2 things wait for your answer");
		press("No", rows()[0]);
		press("Allow 1, refuse 1, go on");
		expect(connection.sent).toMatchObject([{ allow: ["tc-2"], deny: ["tc-1"] }]);
	});

	it("says on the button what a No changes", () => {
		waits(PUBLISH, WRITE);
		press("No", rows()[0]);
		expect(words(go())).toBe("Allow 1, refuse 1, go on");
		press("No", rows()[1]);
		expect(words(go())).toBe("Refuse 2 and go on");
		press("Allow", rows()[1]);
		press("Allow 1, refuse 1, go on");
		expect(connection.sent).toEqual([
			{ type: "answer_held_asks", session_id: "s1", allow: ["tc-2"], deny: ["tc-1"], answers: {} },
		]);
	});

	it("stays until the engine says what waits now, and is answered once", () => {
		waits(PUBLISH);
		press("Allow it and go on");
		expect(go().disabled).toBe(true);
		go().click();
		expect(connection.sent).toHaveLength(1);
		waits();
		expect(target.textContent?.trim()).toBe("");
	});

	it("keeps the answer when the engine does not take it, and says why", () => {
		waits(PUBLISH);
		press("No");
		press("Refuse it and go on");
		come({ type: "error", code: "message_not_saved", message: "Couldn't save your answer.", in_reply_to: "answer_held_asks" });
		expect(target.querySelector('[role="alert"]')?.textContent).toBe("Couldn't save your answer.");
		expect(go().disabled).toBe(false);
		expect(words(go())).toBe("Refuse it and go on");
	});

	it("says that it was not sent while the engine is away", () => {
		waits(PUBLISH);
		connection.up = false;
		press("Allow it and go on");
		expect(words(target.querySelector('[role="alert"]')!)).toContain("not connected");
		expect(held.sent).toBe(false);
	});

	it("keeps a No when more comes, and allows nothing of that by itself (TD-5611)", () => {
		waits(PUBLISH);
		press("No");
		waits(PUBLISH, WRITE);
		expect(words(go())).toBe("Refuse 1 and go on");
	});

	it("starts a list with nothing of the last one on it at Allow", () => {
		waits(PUBLISH);
		press("No");
		waits();
		waits(WRITE);
		expect(words(go())).toBe("Allow it and go on");
	});

	it("shows a hidden sign and a covered secret for what they are", () => {
		waits({ ...PUBLISH, arguments: { command: "echo \u202Eabc [redacted]" } });
		expect(words(rows()[0].querySelector("pre")!)).toContain("⟨RLO U+202E⟩");
		expect(words(rows()[0])).toContain("hidden or reordering characters");
	});

	it("says which helper asks and what the command would run in, as an approval card does", () => {
		const worker = { id: "w1", parent_call_id: "d1", via: "delegate", kind: "worker", label: "Ship it", worktree_branch: "tst/w1" } as const;
		const sandbox = { level: "none", backend: "bwrap", outside: true, line: "Runs on your computer, outside the closed-off space." } as const;
		waits({ ...PUBLISH, worker: { ...worker }, sandbox: { ...sandbox } });
		expect(words(rows()[0])).toContain("A worker is asking, on: Ship it. It works in a copy of its own (tst/w1)");
		expect(target.querySelector('[data-part="approval-sandbox"]')?.getAttribute("data-state")).toBe("weak");
		expect(words(rows()[0])).toContain("Runs on your computer, outside the closed-off space.");
	});

	it("is the chat's own, and stands beside the chat only", () => {
		waits(PUBLISH);
		projects.surface = "settings" as typeof projects.surface;
		flushSync();
		expect(buttons()).toEqual([]);
		projects.surface = "home";
		come({ type: "asks_waiting", session_id: "s2", asks: [] });
		expect(rows()).toHaveLength(1);
		bindHeldAsks("s2");
		flushSync();
		expect(rows()).toHaveLength(0);
	});
});

describe("a question and a plan on the list", () => {
	it("sends the picked answer, or leaves the question to the agent", () => {
		waits(DATABASE);
		expect(words(go())).toBe("Go on");
		press("Postgres");
		press("Go on");
		expect(connection.sent).toEqual([
			{ type: "answer_held_asks", session_id: "s1", allow: [], deny: [], answers: { "tc-q": [{ selected: ["Postgres"], text: "" }] } },
		]);
		const seen = new Map([[DATABASE.id, { ...newChoice(DATABASE), seen: true }]]);
		// The engine refuses an empty answer, and all that is sent with it (TD-5611).
		expect(answerMessage("s1", [DATABASE], seen)).toMatchObject({ allow: [], deny: ["tc-q"], answers: {} });
	});

	it("does not send half the answers of one call", () => {
		waits({ ...DATABASE, questions: [...DATABASE.questions, { ...DATABASE.questions[0], question: "And for the tests?" }] });
		press("SQLite", target.querySelectorAll("fieldset")[0]);
		expect(go().disabled).toBe(true);
		press("SQLite", target.querySelectorAll("fieldset")[1]);
		expect(go().disabled).toBe(false);
	});

	it("shows the plan and asks whether to approve it", async () => {
		waits(PLAN);
		const plan = target.querySelector('[data-part~="plan-review-plan"] > *')?.shadowRoot;
		await vi.waitFor(() => expect(plan?.querySelector("strong")?.textContent).toBe("one"));
		press("No");
		press("Approve");
		press("Allow it and go on");
		expect(connection.sent).toMatchObject([{ allow: ["tc-p"], deny: [] }]);
	});
});

it("counts what the button will do", () => {
	const set = (...allow: boolean[]): Map<string, Choice> =>
		new Map([PUBLISH, WRITE].map((ask, i) => [ask.id, { ...newChoice(ask), allow: allow[i], seen: true }]));
	expect(goLabel([PUBLISH, WRITE], set(true, true))).toBe("Allow 2 and go on");
	expect(goLabel([PUBLISH, WRITE, DATABASE], set(false, true))).toBe("Allow 1, refuse 1, go on");
	expect(goLabel([PUBLISH], set(false))).toBe("Refuse it and go on");
});

it("sends nothing of what was not in view, and says how much that is (TD-5611)", () => {
	const seen = new Map([[PUBLISH.id, { ...newChoice(PUBLISH), seen: true }], [WRITE.id, newChoice(WRITE)], [DATABASE.id, newChoice(DATABASE)]]);
	const list = [PUBLISH, WRITE, DATABASE];
	expect(goLabel(list, seen)).toBe("Allow 1 and go on");
	expect(answerMessage("s1", list, seen)).toMatchObject({ allow: ["tc-1"], deny: [], answers: {} });
	expect(openLine(list, seen)).toBe("2 things have no answer yet and stay on the list.");
	expect(canGo([WRITE], seen)).toBe(false);
});

it("names what waits on the Plan pane, behind the card that ends the turn", () => {
	const text = "Run `npm publish` and 1 more";
	const card = { state: "needs_you", line: "May the agent run npm publish?", more: 1 } as const;
	expect(leftGroups({ card, needs: [{ kind: "ask", text, reason: null }], before: [], notRun: null }, [])).toEqual([
		{ title: "Also left", rows: [{ label: "Waits for your answer", text, code: false, reason: null }] },
	]);
});
