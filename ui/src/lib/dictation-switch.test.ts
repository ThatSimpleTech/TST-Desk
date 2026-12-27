// @vitest-environment jsdom
//
// TD-5538: the dictation switch in Settings puts the microphone in the message
// box, and says what is missing when there is no server to turn speech into
// text. Settings and the microphone are the real components.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion, SetupState } from "./protocol";

const mocks = vi.hoisted(() => ({
	handlers: new Set<(e: DaemonEventUnion) => void>(),
	sent: [] as ClientMessageUnion[],
	connected: true,
}));

vi.mock("./connection-status.svelte.js", async (original) => ({
	...(await original<Record<string, unknown>>()),
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handlers.add(handler);
		return () => mocks.handlers.delete(handler);
	},
	sendToDaemon: (msg: ClientMessageUnion) => {
		if (mocks.connected) mocks.sent.push(msg);
		return mocks.connected;
	},
}));

import DictationButton from "./components/chat/DictationButton.svelte";
import SettingsPane from "./components/SettingsPane.svelte";
import { configEditor } from "./config-editor.svelte.js";
import { claimedInline } from "./inline-errors";
import { openSettings, resetSettings, settings, startSettings } from "./settings.svelte.js";

let apps: ReturnType<typeof mount>[] = [];
let stop: () => void = () => {};

function push(event: DaemonEventUnion): DaemonEventUnion {
	for (const handler of mocks.handlers) handler(event);
	flushSync();
	return event;
}

function state(on: boolean, server: boolean): void {
	push({
		type: "setup_state",
		presets: [],
		voice_enabled: on,
		voice_has_endpoint: server,
		speech_enabled: on,
		speech_ready: on && server,
	} as unknown as SetupState as DaemonEventUnion);
}

const toggle = (): HTMLButtonElement => {
	const title = [...document.querySelectorAll("p")].find((p) => p.textContent === "Hold-to-talk dictation");
	return document.querySelector<HTMLButtonElement>(`[role=switch][aria-labelledby="${title?.id}"]`)!;
};
const help = (): string =>
	toggle()
		.getAttribute("aria-describedby")!
		.split(" ")
		.map((id) => document.getElementById(id)?.textContent?.replace(/\s+/g, " ").trim())
		.join(" ");
const microphone = (): HTMLButtonElement | null => document.querySelector("button.mic");

beforeEach(() => {
	Element.prototype.scrollIntoView ??= function () {};
	mocks.connected = true;
	mocks.sent = [];
	resetSettings();
	stop = startSettings();
	apps = [
		mount(SettingsPane, { target: document.body }),
		mount(DictationButton, { target: document.body, props: { ontranscript: () => {} } }),
	];
	openSettings("appearance");
	flushSync();
});

afterEach(() => {
	for (const app of apps) void unmount(app);
	stop();
	resetSettings();
	configEditor.query = "";
	document.body.replaceChildren();
});

describe("the dictation switch", () => {
	it("puts the microphone in the message box, and takes it away", () => {
		state(false, true);
		expect(microphone()).toBeNull();
		toggle().click();
		expect(mocks.sent.at(-1)).toEqual({ type: "set_voice", enabled: true });
		state(true, true);
		expect(toggle().getAttribute("aria-checked")).toBe("true");
		expect(microphone()?.getAttribute("aria-label")).toBe("Hold to talk");
		expect(help()).toContain("Hold the mic button");
		toggle().click();
		state(false, true);
		expect(microphone()).toBeNull();
	});

	it("says what is needed first, before and after it is switched on", () => {
		for (const on of [false, true]) {
			state(on, false);
			expect(help()).toContain("needs a server that turns speech into text");
			expect(help()).toContain("speech.base_url");
		}
		expect(microphone()).not.toBeNull();
		const open = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Set the server");
		open!.click();
		flushSync();
		expect(settings.section).toBe("config");
		expect(configEditor.query).toBe("speech");
	});

	it("says beside itself why it could not be changed", () => {
		state(false, true);
		toggle().click();
		const refused = push({
			type: "error",
			seq: 0,
			code: "managed_by_policy",
			message: "Dictation stays off: your organisation does not allow the server.",
			in_reply_to: "set_voice",
		} as DaemonEventUnion);
		expect(claimedInline(refused as never)).toBe(true);
		expect(help()).toContain("Dictation stays off: your organisation");
		expect(toggle().getAttribute("aria-checked")).toBe("false");
		toggle().click();
		state(true, true);
		expect(help()).not.toContain("stays off");
	});
});
