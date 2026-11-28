// @vitest-environment jsdom
//
// CU-01: with "Enable computer use" Off, the title bar said "Stop CU" as if
// computer use were live. It now says it is off, and offers nothing to stop.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (_handler: (e: DaemonEventUnion) => void) => () => {},
	sendToDaemon: (_msg: ClientMessageUnion) => true,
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
	it("says computer use is off and is not a live Stop", () => {
		settings.cuEnabled = false;
		app = mount(CuKillSwitch, { target });
		flushSync();
		expect(shown().textContent?.trim()).toBe("CU off");
		expect(shown().disabled).toBe(true);
		expect(shown().getAttribute("aria-label")).toBe("Computer use is off");
		expect(shown().title).toContain("Settings → Computer use");
	});

	it("reads a damaged policy as off, as the daemon does", () => {
		settings.cuPolicyDamaged = "could not parse config.yaml";
		app = mount(CuKillSwitch, { target });
		flushSync();
		expect(shown().textContent?.trim()).toBe("CU off");
	});

	it("is the usual Stop while computer use is on", () => {
		settings.cuEnabled = true;
		app = mount(CuKillSwitch, { target });
		flushSync();
		expect(shown().textContent?.trim()).toBe("Stop CU");
		expect(shown().disabled).toBe(false);
	});
});
