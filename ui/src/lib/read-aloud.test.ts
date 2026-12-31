// @vitest-environment jsdom
//
// TD-5509: the speaker button under a reply, mounted for real: the one-time
// download it offers, the sentences it asks for, what is played and when, and
// everything that stops it. Only the socket and the sound output are faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, tick, unmount, type Component } from "svelte";

type Sent = Record<string, unknown>;
const socket = vi.hoisted(() => ({
	connected: true,
	sent: [] as Record<string, unknown>[],
	events: new Set<(event: unknown) => void>(),
	states: new Set<(state: string) => void>(),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => null) }));
vi.mock("./machines.svelte.js", () => ({ machineNameFor: () => null }));
vi.mock("./connection-status.svelte.js", async (importOriginal) => {
	const real = await importOriginal<typeof import("./connection-status.svelte.js")>();
	const onEvent = (handler: (event: unknown) => void) => {
		socket.events.add(handler);
		return () => socket.events.delete(handler);
	};
	return {
		...real,
		onEvent,
		onDaemonEvent: onEvent,
		onConnectionState: (handler: (state: string) => void) => {
			socket.states.add(handler);
			return () => socket.states.delete(handler);
		},
		onResume: () => () => {},
		sendToDaemon: (msg: Record<string, unknown>) => {
			if (!socket.connected) return false;
			socket.sent.push(msg);
			return true;
		},
		attachToSession: () => {},
		detachFromSession: () => {},
	};
});

class FakeSource {
	buffer: { duration: number } | null = null;
	onended: (() => void) | null = null;
	startedAt: number | null = null;
	stopped = false;
	connect(): void {}
	start(at: number): void {
		this.startedAt = at;
	}
	stop(): void {
		this.stopped = true;
	}
}

class FakeAudio {
	/** The store keeps one for the window's life, so the tests share it too. */
	static last: FakeAudio | null = null;
	currentTime = 10;
	state = "running";
	destination = {};
	calls: string[] = [];
	sources: FakeSource[] = [];
	heard: Float32Array[] = [];
	constructor() {
		FakeAudio.last = this;
	}
	refuses = false;
	resume(): Promise<void> {
		this.calls.push("resume");
		return this.refuses
			? Promise.reject(new DOMException("Failed to start the audio device", "InvalidStateError"))
			: Promise.resolve();
	}
	suspend(): Promise<void> {
		this.calls.push("suspend");
		return Promise.resolve();
	}
	close(): Promise<void> {
		this.calls.push("close");
		return Promise.resolve();
	}
	createBuffer(_channels: number, length: number, rate: number) {
		return {
			duration: length / rate,
			copyToChannel: (samples: Float32Array) => this.heard.push(samples),
		};
	}
	createBufferSource(): FakeSource {
		const source = new FakeSource();
		this.sources.push(source);
		return source;
	}
}

import { formatBytes } from "./attachments";
import { chat, initChat, selectSession, teardownChat } from "./chat-store.svelte.js";
import ApprovalWaitingNotice from "./components/ApprovalWaitingNotice.svelte";
import MessageBubble from "./components/chat/MessageBubble.svelte";
import { narrowMediaQuery } from "./layout-mode";
import ReadAloudStop from "./components/ReadAloudStop.svelte";
import SettingsPane from "./components/SettingsPane.svelte";
import { FACTS_BARS } from "./looks/facts-bars.test-util";
import { setLook } from "./looks/store.svelte.js";
import type { ChatMessage } from "./chat-message";
import type { ReadAloudInfo } from "./protocol";
import { focusables } from "./modal";
import { OUTPUT_MS, readAloud, startReadAloud, stopReadAloud } from "./read-aloud.svelte.js";
import { closeSettings, openSettings } from "./settings.svelte.js";

const SIZE = 130_738_574;
const SHOWN = formatBytes(SIZE);
const REPLY =
	"The first sentence is right here. This is the second sentence, and it is longer. " +
	"The third sentence follows the second one closely. The fourth sentence is the last but one of them. " +
	"The fifth sentence is where the whole reply ends.";

let stops: (() => void)[] = [];
let shown: ReturnType<typeof mount>[] = [];

function emit(event: Sent): void {
	for (const handler of socket.events) handler(event);
	flushSync();
}

function voice(status: ReadAloudInfo["status"], more: Partial<ReadAloudInfo> = {}): void {
	emit({ type: "read_aloud_state", seq: 1, read_aloud: { status, total_bytes: SIZE, ...more } });
}

/** One second of sound. */
function wav(seconds = 1): string {
	const bytes = new Uint8Array(44 + seconds * 24_000 * 2);
	new DataView(bytes.buffer).setInt16(44, 16_384, true);
	let text = "";
	for (const byte of bytes) text += String.fromCharCode(byte);
	return btoa(text);
}

function answer(id: unknown, more: Sent = {}): void {
	emit({ type: "read_aloud_audio", seq: 1, id, ok: true, audio_b64: wav(), ...more });
}

function show(id: string, text: string): HTMLElement {
	const target = document.createElement("div");
	document.body.append(target);
	const message = {
		id,
		role: "assistant",
		text,
		parts: [{ kind: "text", text }],
		tools: [],
		complete: true,
	} as unknown as ChatMessage;
	shown.push(mount(MessageBubble, { target, props: { message } }));
	flushSync();
	return target;
}

function speaker(target: HTMLElement): HTMLButtonElement {
	const found = target.querySelector<HTMLButtonElement>("button.speaker");
	if (found === null) throw new Error("no speaker button");
	return found;
}

function press(button: HTMLButtonElement | undefined): void {
	if (button === undefined) throw new Error("no such button");
	button.click();
	flushSync();
}

function byText(target: HTMLElement, text: string): HTMLButtonElement | undefined {
	return [...target.querySelectorAll("button")].find((b) => b.textContent?.trim() === text);
}

function output(): FakeAudio {
	if (FakeAudio.last === null) throw new Error("nothing was played");
	return FakeAudio.last;
}

const asked = () => socket.sent.filter((m) => m.type === "read_aloud");
const types = () =>
	socket.sent.map((m) => String(m.type)).filter((type) => type.includes("read_aloud"));

beforeEach(() => {
	vi.stubGlobal("AudioContext", FakeAudio);
	socket.connected = true;
	socket.sent.length = 0;
	Object.assign(FakeAudio.last ?? {}, { calls: [], sources: [], heard: [], refuses: false, state: "running" });
	initChat();
	selectSession("s1", "idle");
	stops = [startReadAloud()];
	flushSync();
});

afterEach(() => {
	for (const component of shown) void unmount(component);
	shown = [];
	stopReadAloud();
	for (const stop of stops) stop();
	Object.assign(readAloud, { voice: null, offeredFor: null, problem: null });
	teardownChat();
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

describe("the button", () => {
	it("is not there with a daemon too old to know the voice", () => {
		expect(show("m1", REPLY).querySelector("button.speaker")).toBeNull();
	});

	it("reads, then stops on the second tap", () => {
		voice("ready");
		const button = speaker(show("m1", REPLY));
		expect(button.title).toBe("Read aloud");
		press(button);
		expect(button.title).toContain("Click to stop");
		answer(asked()[0].id);
		expect(button.title).toBe("Stop reading");
		const { sources, calls } = output();
		press(button);
		expect(button.title).toBe("Read aloud");
		expect(sources[0].stopped).toBe(true);
		expect(types().at(-1)).toBe("stop_read_aloud");
		expect(calls.at(-1)).toBe("suspend");
	});

	it("moves to another reply when that one's is tapped", () => {
		voice("ready");
		const first = speaker(show("m1", REPLY));
		const second = speaker(show("m2", "Something else entirely is said here."));
		press(first);
		const stale = asked()[0].id;
		press(second);
		expect(first.title).toBe("Read aloud");
		expect(readAloud.messageId).toBe("m2");
		expect(asked().at(-1)?.text).toBe("Something else entirely is said here.");
		answer(stale);
		expect(readAloud.speaking).toBe(false);
	});
});

describe("the first time", () => {
	it("offers the download with its size, and reads the reply once it is here", () => {
		voice("absent");
		const target = show("m1", REPLY);
		press(speaker(target));
		expect(types()).toEqual([]);
		expect(target.textContent).toContain("never sent anywhere");
		press(byText(target, `Download ${SHOWN}`));
		expect(types()).toEqual(["install_read_aloud"]);
		voice("downloading", { received_bytes: SIZE / 2 });
		expect(target.textContent).toContain(`50% of ${SHOWN}`);
		voice("ready");
		expect(asked()[0].text).toBe("The first sentence is right here.");
		expect(target.querySelector(".note")).toBeNull();
	});

	it("downloads nothing on Not now", () => {
		voice("absent");
		const target = show("m1", REPLY);
		press(speaker(target));
		press(byText(target, "Not now"));
		expect(target.querySelector(".note")).toBeNull();
		voice("ready");
		expect(types()).toEqual([]);
	});

	it("says why a download failed and offers it again", () => {
		voice("absent");
		const target = show("m1", REPLY);
		press(speaker(target));
		voice("absent", { detail: "The download stopped." });
		expect(target.querySelector("[role=alert]")?.textContent).toBe("The download stopped.");
		press(byText(target, "Try again"));
		expect(types()).toEqual(["install_read_aloud"]);
	});

	it("says why when this computer cannot do it", () => {
		voice("unavailable", { detail: "There is no voice for this kind of computer." });
		const target = show("m1", REPLY);
		press(speaker(target));
		expect(target.textContent).toContain("There is no voice for this kind of computer.");
	});
});

describe("playing", () => {
	it("stays a few sentences ahead and plays them back to back", () => {
		voice("ready");
		press(speaker(show("m1", REPLY)));
		expect(asked()).toHaveLength(3);
		answer(asked()[0].id);
		answer(asked()[1].id);
		const { sources, heard } = output();
		expect(sources.map((s) => s.startedAt)).toEqual([10, 11]);
		expect(heard[0]).toHaveLength(24_000);
		expect(heard[0][0]).toBe(0.5);
		expect(asked()).toHaveLength(3);
		sources[0].onended?.();
		expect(asked()).toHaveLength(4);
	});

	it("ends by itself after the last sentence", () => {
		voice("ready");
		press(speaker(show("m1", REPLY)));
		for (let i = 0; i < asked().length; i++) {
			answer(asked()[i].id);
			output().sources[i].onended?.();
		}
		expect(asked().map((m) => m.text).join(" ")).toBe(REPLY);
		expect(readAloud.messageId).toBeNull();
		expect(readAloud.problem).toBeNull();
	});

	it("passes over a sentence with no sound in it", () => {
		voice("ready");
		press(speaker(show("m1", REPLY)));
		answer(asked()[0].id, { audio_b64: "" });
		expect(asked()).toHaveLength(4);
		expect(readAloud.messageId).toBe("m1");
	});

	it("says what went wrong, under the reply", () => {
		voice("ready");
		const target = show("m1", REPLY);
		press(speaker(target));
		answer(asked()[0].id, { ok: false, audio_b64: "", detail: "The voice stopped working." });
		expect(readAloud.messageId).toBeNull();
		expect(target.querySelector("[role=alert]")?.textContent).toContain("The voice stopped working.");
		press(byText(target, "OK"));
		expect(target.querySelector("[role=alert]")).toBeNull();
	});

	it("says so when the sound output will not start, not a silent Stop button", async () => {
		voice("ready");
		const target = show("m1", REPLY);
		press(speaker(target)); // the first tap makes the output
		press(speaker(target));
		output().refuses = true;
		press(speaker(target));
		await Promise.resolve();
		flushSync();
		expect(readAloud.messageId).toBeNull();
		expect(target.querySelector("[role=alert]")?.textContent).toContain("would not start");
	});

	it("says so when the sound output never answers, as where there is none", () => {
		voice("ready");
		const target = show("m1", REPLY);
		press(speaker(target)); // the first tap makes the output
		press(speaker(target));
		vi.useFakeTimers();
		try {
			const dead = output();
			dead.state = "interrupted";
			press(speaker(target));
			vi.advanceTimersByTime(OUTPUT_MS - 1);
			expect(readAloud.messageId).toBe("m1");
			vi.advanceTimersByTime(1);
			flushSync();
			expect(readAloud.messageId).toBeNull();
			expect(target.querySelector("[role=alert]")?.textContent).toContain("no sound output");
			expect(types().at(-1)).toBe("stop_read_aloud");
			expect(dead.calls.at(-1)).toBe("close");
			// The next tap looks for an output again. Stopped by hand before
			// the time is up, nothing is said later.
			press(byText(target, "OK"));
			press(speaker(target));
			expect(output()).not.toBe(dead);
			output().state = "suspended";
			press(speaker(target));
			vi.advanceTimersByTime(OUTPUT_MS);
			flushSync();
			expect(target.querySelector("[role=alert]")).toBeNull();
			// One that answers in time is read, however long that takes.
			press(speaker(target));
			output().state = "running";
			vi.advanceTimersByTime(OUTPUT_MS * 10);
			expect(readAloud.messageId).toBe("m1");
		} finally {
			vi.useRealTimers();
		}
	});

	it("says so when there is nothing to read", () => {
		voice("ready");
		const target = show("m1", "```\nls\n```");
		press(speaker(target));
		expect(asked()).toEqual([]);
		expect(target.querySelector("[role=alert]")?.textContent).toContain("nothing to read");
	});
});

describe("Stop beside the facts (TD-5538)", () => {
	const inBar = () => document.querySelector<HTMLButtonElement>("[data-part~='facts'] button.reading");
	const overDialog = () => document.querySelector<HTMLButtonElement>("button.reading[data-modal-live]");

	function add(component: Component<Record<string, never>>): void {
		const target = document.createElement("div");
		document.body.append(target);
		shown.push(mount(component, { target }));
		flushSync();
	}

	it.each(FACTS_BARS)("is there from the tap to the last word, waiting included, and stops it: %s", (_where, look, Bar) => {
		voice("ready");
		setLook(look);
		add(Bar);
		expect(inBar()).toBeNull();
		const button = speaker(show("m1", REPLY));
		press(button);
		expect(inBar()?.textContent?.trim()).toBe("Stop reading");
		answer(asked()[0].id);
		const { sources } = output();
		press(inBar() ?? undefined);
		expect(sources[0].stopped).toBe(true);
		expect(readAloud.messageId).toBeNull();
		expect(inBar()).toBeNull();
		expect(button.title).toBe("Read aloud");
	});

	it.each(FACTS_BARS)("is there over Settings, which covers %s, and works by keyboard", async (_where, look, Bar) => {
		voice("ready");
		setLook(look);
		add(Bar);
		add(ApprovalWaitingNotice);
		add(SettingsPane);
		shown.push(mount(ReadAloudStop, { target: document.body, props: { overDialog: true } }));
		press(speaker(show("m1", REPLY)));
		expect(overDialog()).toBeNull();
		openSettings("appearance");
		await tick();
		await Promise.resolve();
		flushSync();
		expect(overDialog()?.inert).toBeFalsy();
		const dialog = document.querySelector<HTMLElement>("[role=dialog]")!;
		// Shift+Tab from the dialog's first control reaches it, Tab goes back in.
		const tab = (shiftKey: boolean) =>
			(document.activeElement ?? document.body).dispatchEvent(
				new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true }),
			);
		focusables(dialog)[0].focus();
		tab(true);
		expect(document.activeElement).toBe(overDialog());
		tab(false);
		expect(dialog.contains(document.activeElement)).toBe(true);
		press(overDialog() ?? undefined);
		expect(readAloud.messageId).toBeNull();
		expect(overDialog()).toBeNull();
		closeSettings();
	});

	it("has a strip of its own on a phone, and the dialog ends above it", async () => {
		const room = () => document.documentElement.style.getPropertyValue("--stop-clear");
		vi.stubGlobal("matchMedia", (media: string) => ({ matches: media === narrowMediaQuery() }));
		const height = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(44);
		voice("ready");
		add(ApprovalWaitingNotice);
		add(SettingsPane);
		shown.push(mount(ReadAloudStop, { target: document.body, props: { overDialog: true } }));
		press(speaker(show("m1", REPLY)));
		expect(room()).toBe("0px");
		openSettings("appearance");
		await tick();
		await Promise.resolve();
		flushSync();
		expect(room()).toBe("44px");
		// Turned on its side, the strip is another height.
		height.mockReturnValue(30);
		window.dispatchEvent(new Event("resize"));
		flushSync();
		expect(room()).toBe("30px");
		press(overDialog() ?? undefined);
		expect(room()).toBe("0px");
		closeSettings();
		height.mockRestore();
		vi.unstubAllGlobals();
	});
});

describe("what stops it", () => {
	it("the connection dropping", () => {
		voice("ready");
		const target = show("m1", REPLY);
		press(speaker(target));
		for (const handler of socket.states) handler("reconnecting");
		flushSync();
		expect(readAloud.messageId).toBeNull();
		expect(target.textContent).toContain("connection to your computer dropped");
	});

	it("no connection to ask on", () => {
		voice("ready");
		const target = show("m1", REPLY);
		socket.connected = false;
		press(speaker(target));
		expect(readAloud.messageId).toBeNull();
		expect(target.textContent).toContain("Not connected");
	});

	it("opening another chat", () => {
		voice("ready");
		press(speaker(show("m1", REPLY)));
		selectSession("s2", "idle");
		flushSync();
		expect(chat.sessionId).toBe("s2");
		expect(readAloud.messageId).toBeNull();
	});
});
