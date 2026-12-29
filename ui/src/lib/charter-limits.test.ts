// @vitest-environment jsdom
//
// A CHARTER.md may say null for a limit, and the run then has none. "Sign and
// start" is where a person agrees to that, so it says "no limit" in words; it
// showed "$", " hours" and nothing (TD-5566).

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { CharterCaps, ClientMessageUnion, DaemonEventUnion } from "./protocol";

const connection = vi.hoisted(() => ({
	handlers: new Set<(event: DaemonEventUnion) => void>(),
	sent: [] as ClientMessageUnion[],
}));
vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<typeof import("./connection-status.svelte.js")>()),
	onEvent: (handler: (event: DaemonEventUnion) => void) => {
		connection.handlers.add(handler);
		return () => connection.handlers.delete(handler);
	},
	sendToDaemon: (message: ClientMessageUnion) => (connection.sent.push(message), true),
}));

import CharterColumn from "./components/CharterColumn.svelte";
import { beginStart, resetCharter, saveCharter } from "./charter.svelte.js";

let target: HTMLElement;
let component: ReturnType<typeof mount>;

beforeEach(() => {
	resetCharter();
	target = document.createElement("div");
	document.body.appendChild(target);
	component = mount(CharterColumn, { target, props: { workspacePath: "/ws" } });
	flushSync();
	connection.sent.length = 0;
});

afterEach(() => {
	void unmount(component);
	target.remove();
	resetCharter();
});

/** The charter arrives, and Start is pressed. */
function open(caps: CharterCaps): void {
	const event: DaemonEventUnion = {
		type: "charter",
		seq: 1,
		workspace_path: "/ws",
		present: true,
		charter: {
			objective: "Ship the importer.",
			definition_of_done: ["tests pass"],
			source_of_truth: [],
			boundary: { writable_paths: ["src/**"], allowed_commands: ["pytest"], network: "deny" },
			caps,
			stop_conditions: [],
		},
	};
	for (const handler of connection.handlers) handler(event);
	beginStart();
	flushSync();
}

/** What "Sign and start" says beside *name*. */
function said(name: string): string | null | undefined {
	const terms = [...target.querySelectorAll('[aria-label="Sign and start"] dt')];
	return terms.find((term) => term.textContent === name)?.nextElementSibling?.textContent;
}

describe("the limits in Sign and start", () => {
	it("says no limit for each one the charter sets to null", () => {
		open({ spend_usd: null, wall_clock_hours: null, max_iterations: null });
		expect([said("Spend cap"), said("Wall clock"), said("Max iterations")]).toEqual([
			"no limit",
			"no limit",
			"no limit",
		]);
	});

	it("shows the ones that are set, 0 too", () => {
		open({ spend_usd: 0, wall_clock_hours: 4, max_iterations: 80 });
		expect([said("Spend cap"), said("Wall clock"), said("Max iterations")]).toEqual([
			"$0",
			"4 hours",
			"80",
		]);
	});

	it("saves null as null", () => {
		open({ spend_usd: null, wall_clock_hours: 4, max_iterations: null });
		saveCharter();
		const saved = connection.sent.find((message) => message.type === "save_charter");
		expect(saved?.charter.caps).toEqual({
			spend_usd: null,
			wall_clock_hours: 4,
			max_iterations: null,
		});
	});
});

describe("the network switch", () => {
	it("says beside deny what it covers, and that the desktop is not in it (TD-5579)", () => {
		open({ spend_usd: 5, wall_clock_hours: 4, max_iterations: 80 });
		const note = () => target.querySelector('[data-part~="charter-network-note"]')?.textContent;
		expect(note()).toMatch(/commands, GitHub, the browser and the web tools/);
		expect(note()).toMatch(/not cover controlling the desktop/);
		target.querySelectorAll<HTMLInputElement>('[name="charter-network"]')[1]!.click();
		flushSync();
		expect(note()).toBeUndefined();
	});
});
