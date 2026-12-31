// @vitest-environment jsdom
//
// The background stays behind the start screen (TD-5531): with a chat on
// screen the window draws nothing, schedules no frame and lights no ripple,
// unless "Also behind chats" is on. The real chat pane with the window's
// background beside it, as the layout mounts them; only the connection is
// faked, and animation frames go to a queue.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion } from "../protocol";

const handlers = vi.hoisted(() => new Set<(event: DaemonEventUnion) => void>());

vi.mock("../connection-status.svelte.js", async (importOriginal) => ({
	...(await importOriginal<typeof import("../connection-status.svelte.js")>()),
	onDaemonEvent: (handler: (event: DaemonEventUnion) => void) => {
		handlers.add(handler);
		return () => handlers.delete(handler);
	},
	sendToDaemon: () => true,
	attachToSession: () => {},
	detachFromSession: () => {},
}));

import BackgroundHost from "../components/backgrounds/BackgroundHost.svelte";
import ChatPane from "../components/chat/ChatPane.svelte";
import { setChatOpening } from "../chat-opening.svelte.js";
import { selectSession } from "../chat-store.svelte.js";
import { BEHIND_CHATS_KEY } from "./prefs";
import { background, loadBackground, setBackground, setBackgroundBehindChats } from "./store.svelte.js";
import { setLook } from "../looks/store.svelte.js";

let layout: ReturnType<typeof mount>;
let pane: ReturnType<typeof mount> | null;
let frames: Map<number, FrameRequestCallback>;

const greeting = () => document.querySelector(".greeting");
/** The layers a background is made of, the veil included. */
const layers = () => document.querySelectorAll(".orbit, .ambient, .ripples, .veil").length;

function say(sessionId: string, seq: number): void {
	const event = { type: "user_turn", session_id: sessionId, turn_id: `t${seq}`, content: "How far is it?", seq };
	for (const handler of [...handlers]) handler(event as DaemonEventUnion);
	flushSync();
}

function open(sessionId: string): void {
	selectSession(sessionId, "idle");
	flushSync();
}

/** Nothing drawn, and once what is waiting has run no frame follows, not
 *  even after a click. */
function expectPlain(): void {
	window.dispatchEvent(new MouseEvent("pointerdown", { clientX: 10, clientY: 10 }));
	for (let n = 0; n < 5; n++) {
		const due = [...frames.values()];
		frames.clear();
		for (const run of due) run(performance.now());
		flushSync();
	}
	expect(layers()).toBe(0);
	expect(frames.size).toBe(0);
}

beforeEach(() => {
	frames = new Map();
	let id = 0;
	vi.spyOn(window, "requestAnimationFrame").mockImplementation((run) => {
		frames.set(++id, run);
		return id;
	});
	vi.spyOn(window, "cancelAnimationFrame").mockImplementation((frame) => void frames.delete(frame));
	vi.spyOn(document, "hasFocus").mockReturnValue(true);
	// Takes every call, and gives a gradient or an image where one is asked for.
	const any = (w = 0, h = 0) => ({ addColorStop: () => {}, data: new Uint8ClampedArray(w * h * 4) });
	vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
		() => new Proxy({}, { get: (_, name) => (name === "createImageData" ? any : () => any()), set: () => true }) as never,
	);
	vi.stubGlobal(
		"ResizeObserver",
		class {
			observe(): void {}
			unobserve(): void {}
			disconnect(): void {}
		},
	);
	localStorage.clear();
	// Classic, whose background is the halo; Modern and Retro start without one.
	setLook("classic");
	loadBackground();
	layout = mount(BackgroundHost, { target: document.body, props: { layer: "window" } });
	pane = mount(ChatPane, { target: document.body });
	open("empty");
});

afterEach(() => {
	if (pane !== null) void unmount(pane);
	void unmount(layout);
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
	document.body.replaceChildren();
	localStorage.clear();
});

describe("the background and the chat", () => {
	it("moves behind the start screen and is gone once a message is on screen", () => {
		expect(greeting()).not.toBeNull();
		expect(layers()).toBeGreaterThan(0);
		expect(frames.size).toBeGreaterThan(0);
		say("empty", 1);
		expect(greeting()).toBeNull();
		expectPlain();
	});

	it("goes for every background, veil and all", () => {
		setBackground("galaxy");
		flushSync();
		expect(document.querySelector(".veil")).not.toBeNull();
		say("empty", 1);
		expectPlain();
		expect(document.querySelector(".veil")).toBeNull();
	});

	it("comes back with the next empty chat, and when the chat gives way to another screen", () => {
		say("empty", 1);
		open("another");
		expect(greeting()).not.toBeNull();
		expect(layers()).toBeGreaterThan(0);
		say("another", 1);
		expectPlain();
		void unmount(pane!);
		pane = null;
		flushSync();
		expect(layers()).toBeGreaterThan(0);
	});

	it("does not flash up while the next chat is on its way", () => {
		say("empty", 1);
		setChatOpening("late-one", "opening");
		open("late-one");
		expect(document.querySelector(".opening")).not.toBeNull();
		expectPlain();
		setChatOpening("late-one", null);
		say("late-one", 1);
		expectPlain();
	});

	it("stays behind chats when asked to, and leaves when that is taken back", () => {
		setBackgroundBehindChats(true);
		say("empty", 1);
		expect(layers()).toBeGreaterThan(0);
		expect(frames.size).toBeGreaterThan(0);
		setBackgroundBehindChats(false);
		flushSync();
		expectPlain();
	});

	it("keeps that choice on this device, off to begin with", () => {
		expect(background.behindChats).toBe(false);
		setBackgroundBehindChats(true);
		expect(localStorage.getItem(BEHIND_CHATS_KEY)).toBe("on");
		background.behindChats = false;
		loadBackground();
		expect(background.behindChats).toBe(true);
	});
});
