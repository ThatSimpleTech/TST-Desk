// @vitest-environment jsdom
//
// Settings, Computer use names the browser in which the agent looks at pages (TD-5591).

import { flushSync, mount, unmount } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentBrowser, ClientMessageUnion } from "./protocol";

const sent = vi.hoisted(() => [] as ClientMessageUnion[]);

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<object>()),
	sendToDaemon: (msg: ClientMessageUnion) => {
		sent.push(msg);
		return true;
	},
}));

import CuPolicyPane from "./components/CuPolicyPane.svelte";
import { cuPermissions, resetCuPermissions } from "./cu-permissions.svelte.js";

let pane: ReturnType<typeof mount>;

beforeEach(() => {
	sent.length = 0;
	resetCuPermissions();
	pane = mount(CuPolicyPane, { target: document.body });
	flushSync();
});

afterEach(() => unmount(pane));

function told(browser: Partial<AgentBrowser>): string {
	cuPermissions.agentBrowser = { name: "", version: "", why: "", ...browser };
	flushSync();
	const title = [...document.querySelectorAll(".title")].find(
		(el) => el.textContent === "Browser for the agent",
	);
	return title?.closest(".grant")?.textContent?.replace(/\s+/g, " ").trim() ?? "";
}

describe("the agent's browser in Settings", () => {
	it("is asked for when the page opens, and has no line until it is known", () => {
		expect(sent).toEqual([{ type: "check_cu_permissions" }]);
		expect(document.body.textContent).not.toContain("Browser for the agent");
	});

	it("names it with its main version", () => {
		expect(told({ name: "Google Chrome", version: "159.0.8154.112" })).toBe(
			"Browser for the agent Checks the pages the agent builds, out of sight and with an empty profile. Google Chrome 159",
		);
		expect(told({ name: "Microsoft Edge" })).toMatch(/ Microsoft Edge$/);
	});

	it("says why there is none, or why it can't be used", () => {
		expect(told({ why: "No Chrome was found." })).toBe(
			"Browser for the agent No Chrome was found. None found",
		);
		expect(told({ name: "Chromium", why: "Chromium can't be used here." })).toBe(
			"Browser for the agent Chromium can't be used here. Chromium",
		);
		expect(document.querySelector(".status--ok")).toBeNull();
	});
});
