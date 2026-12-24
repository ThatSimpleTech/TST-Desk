// @vitest-environment jsdom
//
// TD-5536: Settings → Configuration shows what the app really runs on. The
// page reads the file again when the window gets the focus, says when it
// loaded changes made outside the app, says what it goes on with when they
// do not load, and shows the keys again after a repair.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
	sent: [] as ClientMessageUnion[],
	handlers: [] as ((e: DaemonEventUnion) => void)[],
}));

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<Record<string, unknown>>()),
	onEvent: (h: (e: DaemonEventUnion) => void) => (mocks.handlers.push(h), () => undefined),
	onConnectionState: () => () => undefined,
	sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg), true),
}));

import SettingsConfig from "./components/SettingsConfig.svelte";
import { resetConfigEditor, startConfigEditor } from "./config-editor.svelte.js";
import { settings } from "./settings.svelte.js";

const LOADED = "Loaded your changes to config.yaml.";

let target: HTMLElement;
let component: ReturnType<typeof mount> | null = null;
let stop: () => void = () => undefined;

function open(): void {
	component = mount(SettingsConfig, { target });
	flushSync();
}

function close(): void {
	if (component !== null) unmount(component);
	component = null;
}

function emit(event: Record<string, unknown>): void {
	for (const handler of mocks.handlers) handler(event as unknown as DaemonEventUnion);
	flushSync();
}

function view(over: Record<string, unknown> = {}): void {
	emit({
		type: "config_editor", seq: 1, root: "ModelConfig",
		defs: { ModelConfig: { name: "ModelConfig", description: "", fields: [] } },
		values: {}, set_paths: [], locked_paths: [], defaults: {}, version: "v1",
		file: "/home/me/config.yaml", edit: null, ...over,
	});
}

const asked = () => mocks.sent.filter((m) => m.type === "get_config_editor").length;

beforeEach(() => {
	mocks.sent = [];
	mocks.handlers = [];
	resetConfigEditor();
	stop = startConfigEditor();
	settings.configError = null;
	settings.configRunningOn = null;
	target = document.createElement("div");
	document.body.appendChild(target);
});

afterEach(() => {
	close();
	stop();
	settings.configError = null;
	target.remove();
});

describe("a config.yaml changed outside the app (TD-5536)", () => {
	it("is read again when the window gets the focus, only while the page is open", () => {
		open();
		expect(asked()).toBe(1);
		view();
		window.dispatchEvent(new Event("focus"));
		expect(asked()).toBe(2);
		expect(target.textContent).toContain("Editing");
		close();
		window.dispatchEvent(new Event("focus"));
		expect(asked()).toBe(2);
	});

	it("says that it loaded the changes, until the page is opened again", () => {
		open();
		view();
		expect(target.textContent).not.toContain(LOADED);
		view({ loaded_changes: true });
		expect(target.querySelector('[role="status"]')?.textContent).toContain(LOADED);
		// The other pages show some of these keys from setup_state.
		expect(mocks.sent).toContainEqual({ type: "get_setup_state" });
		view();
		expect(target.textContent).toContain(LOADED);
		close();
		open();
		view();
		expect(target.textContent).not.toContain(LOADED);
	});

	it("says once what does not load and what the app goes on with", () => {
		open();
		view();
		settings.configError = "Invalid YAML at line 3";
		settings.configRunningOn = "last_good";
		emit({ type: "error", seq: 1, code: "config_invalid", message: "not valid YAML", in_reply_to: "get_config_editor" });
		const text = target.textContent ?? "";
		expect(text).toContain("config.yaml does not load: Invalid YAML at line 3");
		expect(text).toContain("last copy of config.yaml that worked");
		expect(text).not.toContain("when the app started");
		expect(text).not.toContain("not valid YAML");
	});

	it("does not say it loaded changes once a later one broke the file", () => {
		open();
		view({ loaded_changes: true });
		emit({ type: "error", seq: 1, code: "config_invalid", message: "not valid YAML", in_reply_to: "get_config_editor" });
		view(); // the restore's answer
		expect(target.textContent).toContain("Editing");
		expect(target.textContent).not.toContain(LOADED);
	});

	it("shows the keys again after the restore", () => {
		settings.configError = "Invalid YAML at line 3";
		settings.configRunningOn = "last_good";
		open();
		emit({ type: "error", seq: 1, code: "config_invalid", message: "not valid YAML", in_reply_to: "get_config_editor" });
		settings.configError = null;
		view();
		expect(target.textContent).toContain("Editing /home/me/config.yaml");
		expect(target.textContent).not.toContain("by hand");
	});
});
