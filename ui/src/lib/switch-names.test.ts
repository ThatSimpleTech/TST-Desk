// @vitest-environment jsdom
//
// TD-5412 (A11Y-06, the UI inspection of 2026-11-28): 15 of 17 settings
// switches were named only "On" or "Off", "Dangerously skip permissions"
// among them. Each is named by its visible title now, and the On/Off text
// stays out of the name.

import { afterEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount } from "svelte";
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<object>()),
	onEvent: (_h: (e: DaemonEventUnion) => void) => () => undefined,
	onConnectionState: () => () => {},
	sendToDaemon: (_m: ClientMessageUnion) => true,
}));

import SettingsPane from "./components/SettingsPane.svelte";
import SettingsMcp from "./components/SettingsMcp.svelte";
import { openSettings, resetSettings, settings, type SettingsSection } from "./settings.svelte.js";

/** The accessible name of an element, for the two ways this app names one. */
function nameOf(el: Element): string {
	const label = el.getAttribute("aria-label");
	const by = el.getAttribute("aria-labelledby");
	if (by) {
		return by
			.split(/\s+/)
			.map((id) => document.getElementById(id)?.textContent ?? "")
			.join(" ")
			.replace(/\s+/g, " ")
			.trim();
	}
	return (label ?? el.textContent ?? "").trim();
}

let app: ReturnType<typeof mount> | null = null;

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	resetSettings();
	document.body.replaceChildren();
});

describe("settings switches", () => {
	const sections: SettingsSection[] = ["appearance", "devices", "computer", "policy", "email", "about"];

	for (const section of sections) {
		it(`${section}: every switch is named by its title`, async () => {
			openSettings(section);
			app = mount(SettingsPane, { target: document.body });
			await tick();
			const switches = [...document.querySelectorAll('[role="switch"]')];
			expect(switches.length, `no switch rendered in ${section}`).toBeGreaterThan(0);
			for (const el of switches) {
				const name = nameOf(el);
				expect(name, el.outerHTML).not.toMatch(/^(On|Off)?$/);
				expect(name).not.toMatch(/\b(On|Off)$/);
				// A description, where there is one, points at text that exists.
				for (const id of (el.getAttribute("aria-describedby") ?? "").split(/\s+/).filter(Boolean)) {
					expect(document.getElementById(id)?.textContent?.trim(), id).toBeTruthy();
				}
			}
		});
	}

	it("names an MCP server's switch by the server's id", async () => {
		settings.mcpServers = [
			{ id: "gh", transport: "stdio", command: ["npx", "gh-mcp"], url: "", enabled: true },
			{ id: "local", transport: "http", command: [], url: "http://127.0.0.1:9/mcp", enabled: false },
		];
		app = mount(SettingsMcp, { target: document.body });
		await tick();
		const names = [...document.querySelectorAll('[role="switch"]')].map(nameOf);
		expect(names).toEqual(["gh", "local"]);
	});

	it("names skip-all by its title and describes it by its warning", async () => {
		openSettings("policy");
		app = mount(SettingsPane, { target: document.body });
		await tick();
		const skip = [...document.querySelectorAll('[role="switch"]')].find(
			(el) => nameOf(el) === "Dangerously skip permissions",
		);
		expect(skip).toBeDefined();
		const help = document.getElementById(skip!.getAttribute("aria-describedby") ?? "");
		expect(help?.textContent).toContain("Run tool calls without asking, for all chats on this computer.");
	});
});

// A switch the walk above never opens (a section's empty state, a per-server
// row) still has to carry a name in its source.
describe("switch markup", () => {
	const root = resolve(process.cwd(), "src");
	const files: string[] = [];
	const walk = (dir: string): void => {
		for (const entry of readdirSync(dir, { withFileTypes: true })) {
			const path = resolve(dir, entry.name);
			if (entry.isDirectory()) walk(path);
			else if (entry.name.endsWith(".svelte")) files.push(path);
		}
	};
	walk(root);

	it("finds the app's switches", () => {
		const count = files.reduce((n, f) => n + (readFileSync(f, "utf-8").match(/role="switch"/g)?.length ?? 0), 0);
		expect(count).toBeGreaterThanOrEqual(20);
	});

	for (const file of files) {
		const text = readFileSync(file, "utf-8");
		if (!text.includes('role="switch"')) continue;
		it(`${file.slice(root.length + 1)}: every switch carries aria-labelledby or aria-label`, () => {
			// The attributes around each role="switch", up to the tag's close
			// (an arrow function's `=>` in onclick is not one).
			const lines = text.split("\n");
			lines.forEach((line, at) => {
				if (!line.includes('role="switch"')) return;
				// The tag's own lines: from its opening `<button`/`<input` to the
				// line that closes it, so a neighbour's name cannot count.
				let start = at;
				while (start > 0 && !/<(button|input)\b/.test(lines[start])) start--;
				let end = at;
				while (end < lines.length - 1 && !/(^\s*\/?>|\/>|\}>|"\s*>)/.test(lines[end])) end++;
				const tag = lines.slice(start, end + 1).join("\n");
				expect(tag, `${file}:${at + 1}`).toMatch(/aria-(labelledby|label)=/);
			});
		});
	}
});
