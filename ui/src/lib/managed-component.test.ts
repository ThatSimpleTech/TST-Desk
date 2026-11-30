// @vitest-environment jsdom
//
// TD-5419: "Every locked control in Settings shows 'Managed by your
// organisation' and the file's path." A pinned key's control is held and
// names the file; one the policy does not pin is left alone.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, ConfigNode, DaemonEventUnion, ManagedState } from "./protocol";

const mocks = vi.hoisted(() => ({
	sent: [] as ClientMessageUnion[],
	handlers: [] as ((e: DaemonEventUnion) => void)[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (h: (e: DaemonEventUnion) => void) => (mocks.handlers.push(h), () => undefined),
	onConnectionState: () => () => undefined,
	sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg), true),
}));

import ConfigField from "./components/config/ConfigField.svelte";
import PolicyRuleList from "./components/PolicyRuleList.svelte";
import SettingsJudgments from "./components/SettingsJudgments.svelte";
import { configEditor, resetConfigEditor, startConfigEditor } from "./config-editor.svelte.js";
import { settings } from "./settings.svelte.js";

const PATH = "/etc/tst-desk/policy.yaml";
const NOTE = `Managed by your organisation (${PATH}).`;

function policy(over: Partial<ManagedState> = {}): ManagedState {
	return { path: PATH, state: "active", locked_keys: [], ...over };
}

function node(over: Partial<ConfigNode>): ConfigNode {
	return {
		kind: "str", ref: null, nullable: false, title: "", description: "", unit: "",
		default: null, has_default: false, editable: true, resettable: true, multiline: false,
		note: "", minimum: null, maximum: null, exclusive_minimum: null, exclusive_maximum: null,
		min_length: null, max_length: null, choices: [], choices_from: [], items: null,
		entries: null, variants: [], addable: true, removable: true, add_note: "", remove_note: "",
		...over,
	};
}

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;
let stop: () => void = () => undefined;

function emit(event: Record<string, unknown>): void {
	for (const handler of mocks.handlers) handler(event as unknown as DaemonEventUnion);
	flushSync();
}

function notes(): string[] {
	return [...target.querySelectorAll("[data-managed-note]")].map((el) => el.textContent ?? "");
}

beforeEach(() => {
	mocks.sent = [];
	mocks.handlers = [];
	resetConfigEditor();
	stop = startConfigEditor();
	settings.managed = null;
	target = document.createElement("div");
	document.body.appendChild(target);
});

afterEach(() => {
	if (component !== null) unmount(component);
	component = null;
	stop();
	settings.managed = null;
	target.remove();
});

describe("Settings → Configuration", () => {
	function view(managedPaths: string[][]): void {
		emit({
			type: "config_editor", seq: 1, root: "ModelConfig", defs: {},
			values: { sandbox: { default: "on", network: false }, session: { default_ultracode: false } },
			set_paths: [], locked_paths: [], managed_paths: managedPaths, managed_note: NOTE,
			defaults: {}, version: "v1", file: "config.yaml", edit: null,
		});
	}

	it("holds a key under a pinned section and names the file", () => {
		view([["sandbox"]]);
		component = mount(ConfigField, {
			target,
			props: { node: node({ kind: "bool" }), path: ["sandbox", "network"], name: "network" },
		});
		flushSync();
		const toggle = target.querySelector('button[role="switch"]') as HTMLButtonElement;
		expect(toggle.disabled).toBe(true);
		expect(notes()).toEqual([NOTE]);
		toggle.click();
		expect(mocks.sent).toEqual([]);
	});

	it("leaves a key the policy does not pin editable, with no note", () => {
		view([["sandbox"]]);
		component = mount(ConfigField, {
			target,
			props: { node: node({ kind: "bool" }), path: ["session", "default_ultracode"], name: "default_ultracode" },
		});
		flushSync();
		expect((target.querySelector('button[role="switch"]') as HTMLButtonElement).disabled).toBe(false);
		expect(notes()).toEqual([]);
	});

	it("shows the daemon's words when it refuses an edit of a pinned key", () => {
		view([]);
		component = mount(ConfigField, {
			target,
			props: { node: node({ kind: "bool" }), path: ["session", "default_ultracode"], name: "default_ultracode" },
		});
		flushSync();
		(target.querySelector('button[role="switch"]') as HTMLButtonElement).click();
		flushSync();
		emit({
			type: "config_value_rejected", seq: 1, action: "set", path: ["session", "default_ultracode"],
			code: "managed", message: NOTE,
		});
		expect(target.querySelector(".cfg-status")?.textContent).toContain(NOTE);
		// The view is asked for again, so the pinned keys it shows are current.
		expect(mocks.sent.at(-1)).toEqual({ type: "get_config_editor" });
		expect(configEditor.saves['["session","default_ultracode"]']?.state).toBe("error");
	});
});

describe("Skip all approvals", () => {
	it("is held, both ways, with the note when the policy pins it", () => {
		settings.managed = policy({ locked_keys: ["policy.skip_all"] });
		component = mount(PolicyRuleList, { target, props: { sessionId: null } });
		flushSync();
		const toggle = target.querySelector('button[role="switch"]') as HTMLButtonElement;
		expect(toggle.disabled).toBe(true);
		expect(notes()).toEqual([NOTE]);
	});

	it("is held with the line when the policy file cannot be read", () => {
		// The daemon sends what a broken file holds closed as locked keys.
		settings.managed = policy({
			state: "broken",
			line: 4,
			locked_keys: ["remote", "sandbox", "shell", "policy.skip_all"],
		});
		component = mount(PolicyRuleList, { target, props: { sessionId: null } });
		flushSync();
		expect((target.querySelector('button[role="switch"]') as HTMLButtonElement).disabled).toBe(true);
		expect(notes()[0]).toContain(`(${PATH}, line 4) could not be read`);
	});

	it("stays a plain switch under a policy that does not pin it", () => {
		settings.managed = policy({ locked_keys: ["engine.kind"] });
		component = mount(PolicyRuleList, { target, props: { sessionId: null } });
		flushSync();
		expect((target.querySelector('button[role="switch"]') as HTMLButtonElement).disabled).toBe(false);
		expect(notes()).toEqual([]);
	});
});

describe("Judgments", () => {
	it("holds every control when one judgments key is pinned", () => {
		settings.managed = policy({ locked_keys: ["judgments.verification"] });
		component = mount(SettingsJudgments, { target });
		flushSync();
		const controls = [...target.querySelectorAll("button, input, select")];
		expect(controls.length).toBeGreaterThan(0);
		expect(controls.every((el) => el.matches(":disabled"))).toBe(true);
		expect(notes()).toEqual([NOTE]);
	});
});
