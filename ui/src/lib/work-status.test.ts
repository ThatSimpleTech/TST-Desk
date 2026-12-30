// @vitest-environment jsdom
//
// TD-5522: one status that is true. The chat store takes the daemon's events
// and the title bar and the strip above the message box say what is going on:
// Checking from the start of a review round to its end, Done once the turn is
// over, and nothing about running while nothing runs.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { CardState, DaemonEventUnion, TaskListItem, TurnCard } from "./protocol";

vi.mock("./connection-status.svelte.js", async (importOriginal) => ({
	...(await importOriginal<typeof import("./connection-status.svelte.js")>()),
	onDaemonEvent: () => () => {},
	onConnectionState: () => () => {},
	onResume: () => () => {},
	sendToDaemon: () => true,
	attachToSession: () => {},
	detachFromSession: () => {},
	ws: { state: "connected" },
}));

import { chat } from "./chat-store.svelte.js";
import { createChatState, createChatStore, type ChatState } from "./chat-store";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import TaskStrip from "./components/chat/TaskStrip.svelte";
import { FACTS_BARS } from "./looks/facts-bars.test-util";
import { setLook } from "./looks/store.svelte.js";
import { ingestEvent, resetSession } from "./session-status.svelte.js";
import { workStatus } from "./work-status";

let seq = 0;
function ev(type: string, fields: Record<string, unknown> = {}): DaemonEventUnion {
	seq += 1;
	return { type, session_id: "s1", seq, ts: "2026-01-02T03:04:05Z", ...fields } as unknown as DaemonEventUnion;
}

const running = ev("session_state", { state: "running" });
const turn = () => ev("user_turn", { turn_id: "t1", content: "Fix it" });
const call = (id: string, name: string, args: Record<string, unknown>) =>
	ev("tool_call", { tool_call_id: id, name, arguments: args });
const result = (id: string, status = "success") => ev("tool_result", { tool_call_id: id, status, output: "ok" });
const loop = (kind: string, round = 0) =>
	ev("todo_loop", { kind, round, round_limit: 5, open_items: 0, next_item: null });
const end = (fields: Record<string, unknown> = {}) =>
	ev("turn_complete", { tokens: 1, cost: 0, tier: "brain", duration: 3, failed: false, ...fields });

function session(): { state: ChatState; apply: (...events: DaemonEventUnion[]) => void } {
	const state = createChatState();
	const store = createChatStore({ send: () => true, attach: () => {}, detach: () => {} }, state);
	state.sessionId = "s1";
	return { state, apply: (...events) => events.forEach((e) => store.applyEvent(e)) };
}

const card = (state: CardState): TurnCard => ({ state, line: null, more: 0 });

describe("the status of a chat", () => {
	it("says nothing while nothing has run, however alive the engine is", () => {
		const { state, apply } = session();
		apply(running);
		expect(workStatus(state)).toBeNull();
	});

	it("names the step it is on", () => {
		const { state, apply } = session();
		apply(running, turn());
		expect(workStatus(state)).toMatchObject({ label: "Working", step: "Thinking", live: true });
		apply(call("c1", "shell", { command: "npm test" }));
		expect(workStatus(state)?.line).toBe("Working · Running npm test");
		apply(result("c1"), ev("assistant_delta", { delta: "All green." }));
		expect(workStatus(state)?.step).toBe("Writing");
	});

	it("says Checking during the review and Done when the turn ends", () => {
		const { state, apply } = session();
		apply(running, turn(), call("c1", "fs_edit", { path: "a.py" }), result("c1"));
		expect(workStatus(state)?.label).toBe("Working");
		apply(loop("review_started", 1));
		expect(workStatus(state)).toMatchObject({ label: "Checking", step: "round 1 of up to 5" });
		// A repair inside the round is still the review's.
		apply(call("c2", "shell", { command: "pytest" }));
		expect(workStatus(state)?.line).toBe(
			"Checking the work, round 1 of up to 5 · Running pytest",
		);
		apply(result("c2"), loop("review_started", 2));
		expect(workStatus(state)?.step).toBe("round 2 of up to 5");
		apply(loop("review_clean", 2), end({ outcome: "checked", needs: [] }));
		expect(workStatus(state)).toMatchObject({
			label: "Done",
			line: "Done",
			live: false,
		});
	});

	it("does not carry a round into the next turn", () => {
		const { state, apply } = session();
		apply(running, turn(), loop("review_started", 1), end({ failed: true, error_code: "timeout" }));
		expect(workStatus(state)?.label).toBe("Failed");
		apply(ev("user_turn", { turn_id: "t2", content: "Again" }));
		expect(workStatus(state)?.label).toBe("Working");
	});

	it("keeps the round through a message sent into the running turn", () => {
		const { state, apply } = session();
		apply(running, turn(), loop("review_started", 1));
		apply(ev("user_turn", { turn_id: "t2", content: "Also the docs", steer: "t1" }));
		expect(workStatus(state)?.label).toBe("Checking");
	});

	it("says what it waits for", () => {
		const { state, apply } = session();
		apply(running, turn(), call("c1", "shell", { command: "rm old.txt" }));
		apply(ev("session_state", { state: "awaiting_approval" }));
		expect(workStatus(state)?.line).toBe("Waiting for you · Your OK for: Running rm old.txt");
		apply(running, result("c1"), call("c2", "ask_user", {}));
		apply(ev("session_state", { state: "awaiting_approval" }));
		expect(workStatus(state)?.step).toBe("A question for you");
		apply(ev("session_state", { state: "paused" }));
		expect(workStatus(state)?.line).toBe("Waiting for you · Paused");
	});

	it.each([
		["a plain answer", {}, "Done", "Done"],
		["a job not checked", { outcome: "unchecked", card: card("unchecked") }, "Done, not checked", "Done, not checked"],
		["a job that needs the person", { outcome: "needs_you", card: card("needs_you") }, "Needs you", "Needs you"],
		["a job that is not finished", { outcome: "needs_you", card: card("not_finished") }, "Not finished", "Not finished"],
		["a job that waits for something else", { outcome: "needs_you", card: card("waiting") }, "Waiting", "Waiting"],
		["a job of an older engine", { outcome: "needs_you" }, "Needs you", "Needs you"],
		[
			"a job whose own check fails",
			{ outcome: "needs_you", card: card("not_finished"), failed: true, error_code: "stop_check_failed" },
			"Not finished",
			"Not finished",
		],
		["a model error", { failed: true, error_code: "auth_failed" }, "Failed", "Failed"],
		["Stop", { error_code: "stopped" }, "Stopped", "Stopped"],
		["a first version that is enough", { error_code: "stopped", card: card("unchecked") }, "Done, not checked", "Done, not checked"],
		["a restart", { failed: true, error_code: "interrupted_by_restart" }, "Cut off", "Cut off"],
	])("at the end of %s", (_name, fields, label, line) => {
		const { state, apply } = session();
		apply(running, turn(), end(fields));
		expect(workStatus(state)).toMatchObject({ label, line, live: false });
		// The engine goes on living; the status does not go back to running.
		apply(running);
		expect(workStatus(state)?.label).toBe(label);
	});

	it.each([
		["needs_you", "warning"],
		["not_finished", "danger"],
		["waiting", "muted"],
		["unchecked", "success"],
		["done", "success"],
	] as const)("draws %s in its colour (TD-5607)", (state, tone) => {
		const { state: chat, apply } = session();
		apply(running, turn(), end({ outcome: "needs_you", card: card(state) }));
		expect(workStatus(chat)?.tone).toBe(tone);
	});

	it("says it checks while the review after the turn reads the changes", () => {
		const { state, apply } = session();
		apply(running, turn(), end(), ev("verify_started"));
		expect(workStatus(state)?.label).toBe("Checking");
		apply(ev("verify_result", { status: "ok", pending: false }));
		expect(workStatus(state)?.label).toBe("Done");
	});

	it("does not claim work on a message the engine does not have", () => {
		const { state } = session();
		state.awaitingFirstToken = true;
		state.undelivered = true;
		expect(workStatus(state)).toBeNull();
	});
});

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;
beforeEach(() => {
	resetSession();
	Object.assign(chat, createChatState());
	target = document.createElement("div");
	document.body.appendChild(target);
});
afterEach(() => {
	if (app !== null) void unmount(app);
	app = null;
	target.remove();
});

describe.each(FACTS_BARS)("in %s", (_where, look, Bar) => {
	it("is the turn's status, and nothing at rest in a new chat", () => {
		setLook(look);
		ingestEvent({ type: "session_state", session_id: "s1", state: "running", seq: 1 } as DaemonEventUnion);
		chat.sessionId = "s1";
		app = mount(Bar, { target, props: { pickDirectory: async () => null } });
		flushSync();
		expect(target.querySelector(".indicator")).toBeNull();
		expect(target.textContent).not.toContain("Running");
		chat.turnState = "running";
		chat.review = { round: 1, limit: 5 };
		flushSync();
		expect(target.querySelector(".indicator")?.textContent?.replace(/\s+/g, " ").trim()).toBe(
			"Checking round 1 of up to 5",
		);
		chat.turnState = null;
		chat.review = null;
		chat.lastTurnDuration = 4;
		flushSync();
		expect(target.querySelector(".indicator")?.textContent?.trim()).toBe("Done");
	});
});

describe("above the message box", () => {
	const items: TaskListItem[] = [{ content: "Fix the date", status: "done" }];
	it("stays through the review of a finished list and goes when the turn ends", () => {
		const { state, apply } = session();
		apply(running, turn(), loop("review_started", 1));
		app = mount(TaskStrip, { target, props: { items, status: workStatus(state) } });
		flushSync();
		expect(target.querySelector(".now")?.textContent).toBe(
			"Checking the work, round 1 of up to 5 · Thinking",
		);
		expect(target.querySelector(".progress")?.textContent).toBe("Tasks · All 1 done");
		void unmount(app);
		apply(loop("review_clean", 1), end({ outcome: "checked" }));
		app = mount(TaskStrip, { target, props: { items, status: workStatus(state) } });
		flushSync();
		expect(target.querySelector(".strip")).toBeNull();
	});
});

describe("a run of the same step", () => {
	it("folds into one row that opens to its calls", () => {
		const { state, apply } = session();
		apply(running, turn());
		for (let i = 1; i <= 12; i += 1) {
			apply(call(`r${i}`, "fs_read", { path: `f${i}.txt` }), result(`r${i}`, i === 3 ? "error" : "success"));
		}
		apply(call("w1", "shell", { command: "npm test" }));
		const message = state.messages.find((m) => m.role === "assistant");
		app = mount(MessageBubble, { target, props: { message: message! } });
		flushSync();
		const labels = () => [...target.querySelectorAll(".label")].map((el) => el.textContent);
		expect(labels()).toEqual(["fs_read × 12, 1 failed", "shell · npm test"]);
		target.querySelector<HTMLButtonElement>(".summary")!.click();
		flushSync();
		expect(labels()).toHaveLength(14);
		expect(labels()[1]).toBe("fs_read · f1.txt");
		expect(labels()[3]).toBe("fs_read failed · f3.txt");
	});
});
