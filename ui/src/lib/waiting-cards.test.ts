// @vitest-environment jsdom
//
// TD-5611: one answer of the model has several calls, and the first one asks.
// The strip and the update's banner name what the card on the screen asks about,
// not the call that came last; with several cards they say how many there are.

import { beforeEach, describe, expect, it } from "vitest";
import { pending as approvals } from "./approval-store.svelte.js";
import type { PendingApproval } from "./approval";
import { chat } from "./chat-store.svelte.js";
import { ws } from "./connection-status.svelte.js";
import { pending as plans } from "./plan-review-store.svelte.js";
import { pending as questions } from "./question-store.svelte.js";
import { runningStep } from "./running-step.svelte.js";
import { session } from "./session-status.svelte.js";
import { chatStatus } from "./work-status.svelte.js";

const PUBLISH = { id: "c1", name: "shell", arguments: { command: "npm publish --access public" } };
const NOTES = { id: "c2", name: "fs_write", arguments: { path: "../notes.md", content: "One" } };

function asks(call: typeof PUBLISH | typeof NOTES): void {
	approvals.push({
		sessionId: "s1",
		toolCallId: call.id,
		toolName: call.name,
		arguments: call.arguments,
		decisionClass: "B",
		summary: call.name,
		reason: "",
	} as unknown as PendingApproval);
}

beforeEach(() => {
	for (const list of [approvals, questions, plans]) list.splice(0, list.length);
	ws.state = "connected";
	chat.sessionId = session.sessionId = "s1";
	chat.turnState = "awaiting_approval";
	const tools = [PUBLISH, NOTES].map((call) => ({ toolCallId: call.id, name: call.name, arguments: call.arguments }));
	chat.messages = [{ id: "m", role: "assistant", text: "", complete: false, at: null, tools }];
});

describe("what the chat waits for", () => {
	it("is the call of the card, not the last call", () => {
		asks(PUBLISH);
		expect(chatStatus()?.line).toBe("Waiting for you · Your OK for: Running npm publish --access public");
		expect(runningStep()).toBe("npm publish --access public");
	});

	it("is a number when several cards wait", () => {
		asks(PUBLISH);
		asks(NOTES);
		expect(chatStatus()?.line).toBe("Waiting for you · 2 things need your OK");
		expect(runningStep()).toBe("2 things need your OK");
	});

	it("is the helper's call, which is not in this chat's own list", () => {
		asks({ id: "w1", name: "shell", arguments: { command: "rm -r build" } } as typeof PUBLISH);
		expect(chatStatus()?.step).toBe("Your OK for: Running rm -r build");
	});

	it("is a question, or a plan", () => {
		questions.push({ sessionId: "s1", toolCallId: "q", questions: [], sent: false, notice: null });
		expect(chatStatus()?.step).toBe("A question for you");
		expect(runningStep()).toBe("a question for you");
		questions[0].sent = true;
		plans.push({ sessionId: "s1", toolCallId: "p", plan: "1. One", sent: false, notice: null });
		expect(chatStatus()?.step).toBe("A plan to read");
		expect(runningStep()).toBe("a plan to read");
	});

	it("names no call when it can't tell which one", () => {
		expect(chatStatus()?.line).toBe("Waiting for you");
	});

	it("is the step it is on, when nothing asks", () => {
		chat.turnState = "running";
		expect(chatStatus()?.step).toBe("Writing ../notes.md");
		expect(runningStep()).toBe("../notes.md");
	});
});
