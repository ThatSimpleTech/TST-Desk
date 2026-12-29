// @vitest-environment jsdom
//
// "You asked for" in the Plan pane (TD-5597): what the user said once and holds
// for the whole chat, whole, each with Edit and Remove. The socket is mocked so
// events arrive as the daemon's.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, LiftedRule, TaskListItem } from "./protocol";
import fixtures from "./protocol-fixtures.json";

const mocks = vi.hoisted(() => ({
	handlers: [] as ((e: DaemonEventUnion) => void)[],
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<typeof import("./connection-status.svelte.js")>()),
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.push(handler);
		return () => {
			mocks.handlers = mocks.handlers.filter((h) => h !== handler);
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));

import PlanPane from "./components/PlanPane.svelte";
import { focusSession, resetSession } from "./session-status.svelte.js";
import { resetTaskLists, startTaskLists } from "./task-list-store.svelte.js";

const LONG = `never touch ${"the old css folder, not even its comments, ".repeat(40)}please`;

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;
let stop: () => void = () => {};

function emit(event: DaemonEventUnion): void {
	for (const handler of mocks.handlers) handler(event);
	flushSync();
}

function rules(list: string[], lifted: LiftedRule[] = [], items: TaskListItem[] = [], id = "s1"): void {
	emit({ type: "task_list", session_id: id, items, seq: 5, rules: list, lifted } as DaemonEventUnion);
}

function focus(sessionId: string): void {
	focusSession(sessionId, "idle", "/work");
	flushSync();
}

const one = <T extends Element = HTMLElement>(selector: string): T | null => target.querySelector<T>(selector);
const all = <T extends Element = HTMLElement>(selector: string): T[] => [...target.querySelectorAll<T>(selector)];
const shown = (): string[] =>
	all('[data-part~="plan-rule-text"]').map((el) => el.textContent ?? "");
const click = (label: string): void => {
	const button = all<HTMLButtonElement>("button").find(
		(el) => el.getAttribute("aria-label") === label || el.textContent?.trim() === label,
	);
	expect(button, label).toBeDefined();
	button?.click();
	flushSync();
};
const field = () => one<HTMLTextAreaElement>("textarea");
function type(text: string): void {
	const box = field();
	if (box === null) throw new Error("no edit box");
	box.value = text;
	box.dispatchEvent(new Event("input", { bubbles: true }));
	flushSync();
}
function press(key: string): void {
	field()?.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
	flushSync();
}

beforeEach(() => {
	resetSession();
	resetTaskLists();
	mocks.sent.length = 0;
	stop = startTaskLists();
	target = document.createElement("div");
	document.body.appendChild(target);
	component = mount(PlanPane, { target });
	focus("s1");
});

afterEach(() => {
	if (component !== null) unmount(component);
	component = null;
	stop();
	target.remove();
});

describe("You asked for", () => {
	it("shows each rule whole, also in a chat without a list", () => {
		expect(one('[aria-label="You asked for"]')).toBeNull();
		rules([LONG, "answer in Spanish"]);
		expect(shown()).toEqual([LONG, "answer in Spanish"]);
		expect(target.textContent).not.toContain("No active plan or tasks");
		rules([]);
		expect(one('[aria-label="You asked for"]')).toBeNull();
		expect(target.textContent).toContain("No active plan or tasks");
	});

	it("reads the daemon's fixture", () => {
		focus("sess-1");
		emit(fixtures.task_list_rules as DaemonEventUnion);
		expect(shown()).toEqual(fixtures.task_list_rules.rules);
	});

	it("shows the chat in view its own", () => {
		rules(["mine"]);
		rules(["theirs"], [], [], "s2");
		expect(shown()).toEqual(["mine"]);
		focus("s2");
		expect(shown()).toEqual(["theirs"]);
	});

	it("removes one, and shows it until the engine says it is gone", () => {
		rules(["never touch css", "answer in Spanish"]);
		click("Remove: never touch css");
		expect(mocks.sent).toEqual([{ type: "remove_rule", session_id: "s1", text: "never touch css" }]);
		expect(shown()).toHaveLength(2);
		rules(["answer in Spanish"], [{ text: "never touch css", at: 4 }]);
		expect(shown()).toEqual(["answer in Spanish"]);
		expect(target.textContent).not.toContain("never touch css");
	});

	it("rewords one, and keeps the words typed until the engine has them", () => {
		rules(["never touch css", "answer in Spanish"]);
		click("Edit: never touch css");
		expect(field()?.value).toBe("never touch css");
		type("  never touch\n css/old ");
		click("Save");
		expect(mocks.sent).toEqual([
			{ type: "edit_rule", session_id: "s1", text: "never touch css", new_text: "never touch css/old" },
		]);
		expect(field()).not.toBeNull();
		rules(["never touch css/old", "answer in Spanish"], [{ text: "never touch css", now: "never touch css/old" }]);
		expect(field()).toBeNull();
		expect(shown()).toEqual(["never touch css/old", "answer in Spanish"]);
	});

	it("takes Enter for Save and Escape for Cancel, and sends nothing for no change or no words", () => {
		rules(["never touch css"]);
		click("Edit: never touch css");
		press("Enter");
		expect(field()).toBeNull();
		click("Edit: never touch css");
		type("   ");
		press("Enter");
		expect(field()).not.toBeNull();
		press("Escape");
		expect(field()).toBeNull();
		expect(mocks.sent).toEqual([]);
		click("Edit: never touch css");
		type("only css/new");
		press("Enter");
		expect(mocks.sent).toHaveLength(1);
	});

	it("says what the agent took back, and not what the user removed or reworded", () => {
		rules(
			["answer in Spanish"],
			[{ text: "never touch css", by_agent: true }, { text: "no tests" }, { text: "in French", now: "answer in Spanish" }],
		);
		const back = all('[data-part~="plan-rule-back"]').map((el) => el.textContent);
		expect(back).toEqual(["Taken back by the agent: never touch css"]);
	});
});
