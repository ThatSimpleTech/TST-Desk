// @vitest-environment jsdom
//
// ERRORS-05 (TD-5536): an action taken while the engine is away says that it
// was not done. A budget typed then used to vanish without a word.

import { afterEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import { sendToDaemon } from "./connection-status.svelte.js";
import { clearNotifications, toasts } from "./notifications.svelte.js";
import {
	bindClient,
	ingestEvent,
	openWorkspace,
	resetSession,
	session,
	setEffort,
	setFast,
	setUltracode,
} from "./session-status.svelte.js";
import { ProtocolClient } from "./client";
import SettingsBudget from "./components/SettingsBudget.svelte";

const NOT_DONE = "isn't connected to its background service, so that was not done";

afterEach(() => {
	clearNotifications();
	bindClient(null);
	resetSession();
	document.body.replaceChildren();
});

describe("an action while the engine is away", () => {
	it("a budget saved then says that it was not saved, once and beside its field", () => {
		session.sessionId = "s1";
		const component = mount(SettingsBudget, { target: document.body });
		flushSync();
		const box = document.querySelector("input")!;
		box.value = "7";
		box.dispatchEvent(new Event("input", { bubbles: true }));
		flushSync();
		box.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
		flushSync();
		expect(document.body.textContent).toContain("Not saved: TST Desk is not connected.");
		expect(toasts).toHaveLength(0);
		// Still there to save again, not read as saved.
		expect(box.value).toBe("7");
		unmount(component);
	});

	it("says it once for several actions, not once each", () => {
		expect(sendToDaemon({ type: "set_cu_kill", killed: true })).toBe(false);
		expect(sendToDaemon({ type: "stop_turn", session_id: "s1" })).toBe(false);
		expect(toasts.map((t) => t.body)).toEqual([expect.stringContaining(NOT_DONE)]);
	});

	it("says nothing for what the window asks by itself, or what is told where it was done", () => {
		sendToDaemon({ type: "get_setup_state" });
		sendToDaemon({ type: "list_sessions" });
		sendToDaemon({ type: "answer_question", session_id: "s1", tool_call_id: "t1", answers: [] });
		expect(toasts).toHaveLength(0);
	});

	it("leaves the chat's switches as they are", () => {
		const unsent: string[] = [];
		const away = new ProtocolClient(
			{ getDaemonInfo: async () => null, socketFactory: () => { throw new Error("away"); } },
			{ onUnsent: (msg) => unsent.push(msg.type) },
		);
		bindClient(away);
		session.sessionId = "s1";
		const before = { effort: session.effort, ultracode: session.ultracode, fastNote: session.fastNote, path: session.workspacePath };
		setEffort(before.effort === "low" ? "high" : "low");
		setUltracode(!before.ultracode);
		setFast(true);
		openWorkspace("/tmp/elsewhere");
		// The chat's own next event must not be read as that folder opening.
		ingestEvent({ type: "session_state", session_id: "s1", seq: 1, state: "idle" });
		expect({ effort: session.effort, ultracode: session.ultracode, fastNote: session.fastNote, path: session.workspacePath }).toEqual(before);
		expect(unsent).toEqual(["set_effort", "set_ultracode", "set_fast", "open_workspace"]);
	});
});
