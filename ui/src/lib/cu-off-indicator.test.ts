// @vitest-environment jsdom
//
// CU-01: with "Enable computer use" Off, the title bar said "Stop computer use" as if
// computer use were live. It now says it is off, and offers nothing to stop.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const sent = vi.hoisted(() => [] as ClientMessageUnion[]);

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (_handler: (e: DaemonEventUnion) => void) => () => {},
	sendToDaemon: (msg: ClientMessageUnion) => {
		sent.push(msg);
		return true;
	},
}));

import CuKillSwitch from "./components/CuKillSwitch.svelte";
import { resetCuKill } from "./cu-kill.svelte.js";
import { settings } from "./settings.svelte.js";

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;

function shown(): HTMLButtonElement {
	const el = target.querySelector("button");
	if (!el) throw new Error("no title-bar button");
	return el;
}

beforeEach(() => {
	resetCuKill();
	sent.length = 0;
	target = document.createElement("div");
	document.body.appendChild(target);
});

afterEach(() => {
	if (app) unmount(app);
	app = null;
	target.remove();
	settings.cuEnabled = true;
	settings.cuPolicyDamaged = null;
});

describe("the computer-use control in the title bar", () => {
	it("stays hidden when computer use is off", () => {
		settings.cuEnabled = false;
		app = mount(CuKillSwitch, { target });
		flushSync();
		expect(target.querySelector("button")).toBeNull();
		expect(sent).toEqual([]);
	});

	it("stays hidden when the policy is damaged (read as off)", () => {
		settings.cuPolicyDamaged = "could not parse config.yaml";
		app = mount(CuKillSwitch, { target });
		flushSync();
		expect(target.querySelector("button")).toBeNull();
	});

	it("is the usual Stop while computer use is on", () => {
		settings.cuEnabled = true;
		app = mount(CuKillSwitch, { target });
		flushSync();
		expect(shown().textContent?.trim()).toBe("Stop computer use");
		expect(shown().disabled).toBe(false);
	});
});
