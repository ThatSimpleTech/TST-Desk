// @vitest-environment jsdom
//
// Why computer use is stopped. When the person takes over (their own mouse
// or keys while an agent drives the screen, or Escape twice), the daemon's
// `cu_kill_state` carries a reason code and the title bar shows one short
// line beside "Computer use stopped". A plain stop looks exactly as before.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, CuKillState, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			mocks.handler = null;
		};
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));

import CuKillSwitch from "./components/CuKillSwitch.svelte";
import { cuKill, resetCuKill, startCuKill, stopReasonText } from "./cu-kill.svelte.js";

const PAUSED = "Paused: you used the mouse or keyboard";
const STOPPED = "Stopped: you pressed Escape twice";

function state(killed: boolean, extra: Partial<CuKillState> = {}): void {
	mocks.handler?.({ type: "cu_kill_state", seq: 1, killed, ...extra });
	flushSync();
}

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;

beforeEach(() => {
	resetCuKill();
	mocks.sent.length = 0;
	startCuKill();
	target = document.createElement("div");
	document.body.appendChild(target);
	app = mount(CuKillSwitch, { target });
	flushSync();
});

afterEach(() => {
	if (app) unmount(app);
	app = null;
	target.remove();
});

function button(): HTMLButtonElement {
	const el = target.querySelector("button");
	if (!el) throw new Error("no kill button");
	return el;
}

function reasonLine(): string | null {
	return target.querySelector(".kill-reason")?.textContent ?? null;
}

describe("stop reason beside Computer use stopped", () => {
	it("says the person used the mouse or keyboard", () => {
		state(true, { reason: "paused" });
		expect(reasonLine()).toBe(PAUSED);
		expect(button().textContent).toContain("Computer use stopped");
		expect(button().getAttribute("aria-label")).toBe("Resume computer use");
	});

	it("says the person pressed Escape twice", () => {
		state(true, { reason: "stopped" });
		expect(reasonLine()).toBe(STOPPED);
	});

	it("a plain stop looks exactly as before", () => {
		state(true);
		const before = target.innerHTML;
		expect(reasonLine()).toBeNull();
		expect(button().textContent).toContain("Computer use stopped");
		state(true, { reason: null });
		expect(target.innerHTML).toBe(before);
	});

	it("an unknown code shows nothing, never the code itself", () => {
		state(true, { reason: "rm -rf" as unknown as "paused" });
		expect(cuKill.reason).toBeNull();
		expect(reasonLine()).toBeNull();
		expect(target.textContent).not.toContain("rm -rf");
	});

	it("resume clears it, and a later plain stop has no stale reason", () => {
		state(true, { reason: "paused" });
		button().click();
		expect(mocks.sent).toEqual([{ type: "set_cu_kill", killed: false }]);
		state(false);
		expect(reasonLine()).toBeNull();
		expect(button().textContent).toContain("Stop computer use");
		state(true);
		expect(reasonLine()).toBeNull();
	});

	it("a pause that becomes a stop updates the line", () => {
		state(true, { reason: "paused" });
		state(true, { reason: "stopped" });
		expect(reasonLine()).toBe(STOPPED);
	});

	it("maps only the two codes", () => {
		expect(stopReasonText("paused")).toBe(PAUSED);
		expect(stopReasonText("stopped")).toBe(STOPPED);
		expect(stopReasonText(null)).toBeNull();
	});
});
