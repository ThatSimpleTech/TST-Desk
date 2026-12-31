// @vitest-environment jsdom
//
// TD-5122: the native loop's task list in the window. The store keeps the
// newest `task_list` per session; the Plan pane shows the focused one, and
// the strip above the composer (the phone's view) shows it while anything
// is left to do. The socket is mocked so events arrive as the daemon's.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion, TaskListItem } from "./protocol";
import fixtures from "./protocol-fixtures.json";

const mocks = vi.hoisted(() => ({
	handlers: [] as ((e: DaemonEventUnion) => void)[],
}));

vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
	// The Plan pane reads how the chat's last job ended (TD-5607).
	...(await importOriginal<typeof import("./connection-status.svelte.js")>()),
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.push(handler);
		return () => {
			mocks.handlers = mocks.handlers.filter((h) => h !== handler);
		};
	},
	sendToDaemon: () => true,
}));

import PlanPane from "./components/PlanPane.svelte";
import TaskStrip from "./components/chat/TaskStrip.svelte";
import { narrowMediaQuery } from "./layout-mode";
import { setLook } from "./looks/store.svelte.js";
import { resetRightPane, rightPane } from "./right-pane.svelte.js";
import { ingestEvent, resetSession } from "./session-status.svelte.js";
import { currentTask, progressCount, progressLabel, showTaskStrip, statusLabel } from "./task-list";
import type { WorkStatus } from "./work-status";
import { deepQuery, deepText } from "./shadow-query.test-util";
import {
	pinnedPlanFor,
	resetTaskLists,
	startTaskLists,
	taskListFor,
	taskLists,
} from "./task-list-store.svelte.js";

const PLAN: TaskListItem[] = [
	{ content: "Read the failing test", status: "done" },
	{ content: "Fix the date parser", status: "in_progress" },
	{ content: "Run the suite", status: "pending" },
];

function emit(event: DaemonEventUnion): void {
	for (const handler of mocks.handlers) handler(event);
	flushSync();
}

function taskList(sessionId: string, items: TaskListItem[], seq = 5): DaemonEventUnion {
	return { type: "task_list", session_id: sessionId, items, seq } as DaemonEventUnion;
}

function focus(sessionId: string): void {
	ingestEvent({ type: "session_state", session_id: sessionId, state: "idle", seq: 1 } as DaemonEventUnion);
}

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;
let stop: () => void = () => {};

beforeEach(() => {
	resetSession();
	resetRightPane();
	resetTaskLists();
	stop = startTaskLists();
	target = document.createElement("div");
	document.body.appendChild(target);
});

afterEach(() => {
	if (component !== null) unmount(component);
	component = null;
	stop();
	target.remove();
});

describe("helpers", () => {
	it("say how far along the list is", () => {
		expect(progressLabel(PLAN)).toBe("1 of 3 done");
		expect(progressLabel(PLAN.map((t) => ({ ...t, status: "done" as const })))).toBe("All 3 done");
		expect(progressCount(PLAN)).toBe("1 of 3");
	});

	it("count what is blocked and what was dropped apart", () => {
		const step = (status: TaskListItem["status"]): TaskListItem => ({ content: status, status });
		const three = [step("done"), step("done"), step("done")];
		expect(progressLabel([...three, step("blocked"), step("dropped")])).toBe(
			"3 of 5 done, 1 blocked, 1 dropped",
		);
		expect(progressLabel([...three, step("dropped")])).toBe("3 of 4 done, 1 dropped");
	});

	it("name the item in progress, else the next pending one", () => {
		expect(currentTask(PLAN)?.content).toBe("Fix the date parser");
		expect(currentTask([PLAN[0], PLAN[2]])?.content).toBe("Run the suite");
		expect(currentTask([PLAN[0]])).toBeNull();
	});

	it("label each status in words", () => {
		expect(PLAN.map((t) => statusLabel(t.status))).toEqual(["Done", "In progress", "Pending"]);
	});

	it("has no strip for a list of done and dropped steps", () => {
		expect(statusLabel("dropped")).toBe("Dropped");
		expect(showTaskStrip([PLAN[0], { content: "Rename it", status: "dropped" }])).toBe(false);
	});

	it("hide the strip once nothing is left", () => {
		expect(showTaskStrip(PLAN)).toBe(true);
		expect(showTaskStrip([PLAN[0]])).toBe(false);
		expect(showTaskStrip([])).toBe(false);
	});
});

describe("store", () => {
	it("keeps the newest list per session", () => {
		focus("s1");
		emit(taskList("s1", PLAN));
		emit(taskList("s2", [PLAN[2]]));
		expect(taskListFor("s1")).toEqual(PLAN);
		expect(taskListFor("s2")).toEqual([PLAN[2]]);

		emit(taskList("s1", []));
		expect(taskListFor("s1")).toEqual([]);
		expect(taskListFor(null)).toEqual([]);
	});

	it("reads the daemon's fixture", () => {
		emit(fixtures.task_list as DaemonEventUnion);
		expect(taskLists.bySession["sess-1"]?.map((t) => t.status)).toEqual([
			"done",
			"in_progress",
			"pending",
			"blocked",
		]);
	});

	it("opens the Plan pane when the focused chat starts a list, not on each update", () => {
		focus("s1");
		emit(taskList("s2", PLAN));
		expect(rightPane.tab).toBe("activity");

		emit(taskList("s1", PLAN));
		expect(rightPane.tab).toBe("plan");

		rightPane.tab = "files";
		emit(taskList("s1", PLAN.map((t) => ({ ...t, status: "done" as const }))));
		expect(rightPane.tab).toBe("files");
	});

	it("leaves the chat on a phone's screen when a list starts (TD-5528)", () => {
		vi.stubGlobal("matchMedia", (media: string) => ({ matches: media === narrowMediaQuery() }));
		focus("s1");
		emit(taskList("s1", PLAN));
		expect(rightPane.open).toBe(false);
		expect(rightPane.tab).toBe("activity");
		expect(taskListFor("s1")).toEqual(PLAN);
		vi.unstubAllGlobals();
	});
});

describe("Plan pane", () => {
	it("shows the focused chat's native list with its progress", () => {
		focus("s1");
		emit(taskList("s1", PLAN));
		component = mount(PlanPane, { target });
		flushSync();

		const pane = target.querySelector('section[aria-label="Task list"]');
		expect(pane?.textContent).toContain("Tasks · 1 of 3 done");
		const rows = [...target.querySelectorAll("li")].map((li) => li.textContent?.replace(/\s+/g, " ").trim());
		expect(rows).toEqual([
			"✓ Read the failing test Done",
			"▸ Fix the date parser In progress",
			"○ Run the suite Pending",
		]);
		// Grok's approval is for Grok's plan; a task list has nothing to approve.
		expect(target.querySelector("button")).toBeNull();
	});

	it("heads the list with the agent's goal (TD-5466)", () => {
		focus("s1");
		emit({
			type: "task_list",
			session_id: "s1",
			items: PLAN,
			goal: { request: "Old dates parse", quality: "All date tests pass", check: "pytest" },
			seq: 6,
		} as DaemonEventUnion);
		component = mount(PlanPane, { target });
		flushSync();

		const goal = target.querySelector('dl[aria-label="Goal"]');
		expect(goal?.textContent?.replace(/\s+/g, " ").trim()).toBe(
			"Goal Old dates parse Top quality All date tests pass Checked by pytest",
		);
		emit(taskList("s1", PLAN, 7));
		flushSync();
		expect(target.querySelector('dl[aria-label="Goal"]')).toBeNull();
	});

	it("shows a dropped step as dropped, with the reason", () => {
		focus("s1");
		emit(
			taskList("s1", [
				{ content: "Fix the date parser", status: "done" },
				{ content: "Rename the module", status: "dropped", note: "No caller uses the old name" },
			]),
		);
		component = mount(PlanPane, { target });
		flushSync();
		expect(target.textContent).toContain("1 of 2 done, 1 dropped");
		const rows = [...target.querySelectorAll("li")].map((li) => li.textContent?.replace(/\s+/g, " ").trim());
		expect(rows[1]).toBe("– Rename the module Dropped: No caller uses the old name Dropped");
	});

	it("follows each update and keeps another chat's list out", () => {
		focus("s1");
		emit(taskList("s2", PLAN));
		component = mount(PlanPane, { target });
		flushSync();
		expect(target.querySelector('section[aria-label="Task list"]')).toBeNull();

		emit(taskList("s1", [{ content: "Write the test", status: "in_progress" }]));
		expect(target.textContent).toContain("Write the test");
		expect(target.textContent).toContain("0 of 1 done");
	});
});

describe("pinned plan (TD-5123)", () => {
	function pinned(sessionId: string, plan: string): DaemonEventUnion {
		return { type: "plan_pinned", session_id: sessionId, plan, seq: 9 } as DaemonEventUnion;
	}

	it("keeps the newest approved plan per session", () => {
		emit(fixtures.plan_pinned as DaemonEventUnion);
		expect(pinnedPlanFor("sess-1")).toBe("1. Add greet().");
		emit(pinned("sess-1", "1. Add greet() and a test."));
		expect(pinnedPlanFor("sess-1")).toBe("1. Add greet() and a test.");
		expect(pinnedPlanFor("s2")).toBe("");
	});

	it("shows above the task list in the Plan pane, with nothing to approve", () => {
		focus("s1");
		emit(pinned("s1", "## Plan\n1. Add `greet()`."));
		emit(taskList("s1", PLAN));
		emit(pinned("s2", "another chat's plan"));
		component = mount(PlanPane, { target });
		flushSync();

		const sections = [...target.querySelectorAll("section")].map((s) => s.getAttribute("aria-label"));
		expect(sections).toEqual(["Approved plan", "Task list"]);
		const plan = target.querySelector('section[aria-label="Approved plan"]');
		expect(deepText(plan)).toContain("Approved plan · pinned");
		expect(plan ? deepQuery(plan, "h2")?.textContent : undefined).toBe("Plan");
		expect(deepText(plan)).toContain("greet()");
		expect(deepText(target)).not.toContain("another chat's plan");
		expect(target.querySelector("button")).toBeNull();
	});
});

describe("task strip", () => {
	function render(items: TaskListItem[], status: WorkStatus | null = null): void {
		component = mount(TaskStrip, { target, props: { items, status } });
		flushSync();
	}

	it("is one line with the progress and the item in progress until opened", () => {
		render(PLAN);
		const head = target.querySelector<HTMLButtonElement>('button[aria-label="Task list"]');
		expect(head).not.toBeNull();
		expect(head?.getAttribute("aria-expanded")).toBe("false");
		expect(head?.textContent).toContain("Tasks · 1 of 3 done");
		expect(head?.textContent).toContain("Fix the date parser");
		expect(target.querySelectorAll("li")).toHaveLength(0);

		head?.click();
		flushSync();
		expect(head?.getAttribute("aria-expanded")).toBe("true");
		expect(target.querySelectorAll("li")).toHaveLength(3);
		const describedBy = head?.getAttribute("aria-describedby") ?? "";
		expect(document.getElementById(describedBy)?.textContent).toContain("1 of 3 done");
	});

	it("Modern has a short count at the end of the line, and a reader hears what it always heard", () => {
		setLook("classic");
		render(PLAN);
		expect(target.querySelector('[data-part~="tasks-count"]')).toBeNull();
		const classic = heard();
		unmount(component!);

		setLook("modern");
		render([...PLAN, { content: "Ask Sam", status: "blocked" }, { content: "Rename it", status: "dropped" }]);
		const count = target.querySelector('[data-part~="tasks-count"]');
		expect(count?.textContent).toBe("1 of 5");
		expect(count?.getAttribute("aria-hidden")).toBe("true");
		// What the button is described with: the long count and the task.
		expect(heard()).toBe("Tasks · 1 of 5 done, 1 blocked, 1 dropped Fix the date parser");
		expect(classic).toBe("Tasks · 1 of 3 done Fix the date parser");

		// Open, the long count is on the screen: the short one would say it twice.
		target.querySelector<HTMLButtonElement>('button[aria-label="Task list"]')!.click();
		flushSync();
		expect(target.querySelector('[data-part~="tasks-count"]')).toBeNull();
		expect(target.querySelector('[data-part~="tasks-progress"]')?.textContent).toBe("Tasks · 1 of 5 done, 1 blocked, 1 dropped");
	});

	it("in Modern the long count is the second line where no task is left to name, and there is no short one", () => {
		setLook("modern");
		const status: WorkStatus = { state: "working", label: "Working", step: "Thinking", line: "Working · Thinking", tone: "info", live: true };
		render([{ content: "Fix the date parser", status: "done" }, { content: "Ask Sam", status: "blocked" }], status);
		expect(target.querySelector('[data-part~="tasks-count"]')).toBeNull();
		expect(target.querySelector('[data-part~="tasks-current"]')).toBeNull();
		expect(target.querySelector('[data-part~="tasks-progress"]')?.textContent).toBe("Tasks · 1 of 2 done, 1 blocked");
	});

	/** The words the strip's button is described with, without what is hidden from a reader. */
	function heard(): string {
		const id = target.querySelector('button[aria-label="Task list"]')?.getAttribute("aria-describedby") ?? "";
		const words = document.getElementById(id)!.cloneNode(true) as HTMLElement;
		for (const hidden of words.querySelectorAll('[aria-hidden="true"]')) hidden.remove();
		return (words.textContent ?? "").replace(/\s+/g, " ").trim();
	}

	it("renders nothing without an unfinished list", () => {
		render([]);
		expect(target.querySelector("section")).toBeNull();
		unmount(component!);
		render(PLAN.map((t) => ({ ...t, status: "done" as const })));
		expect(target.querySelector("section")).toBeNull();
	});
});
