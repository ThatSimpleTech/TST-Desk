// @vitest-environment jsdom
//
// TD-5427: the host takes a window that never signals as blank and relaunches
// the app, so the root layout must send the ready signal after its first drawn
// frame, once.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";

const mocks = vi.hoisted(() => ({
	invoked: [] as string[],
	tauri: true,
}));

vi.mock("@tauri-apps/api/core", () => ({
	invoke: async (command: string) => {
		mocks.invoked.push(command);
	},
}));
vi.mock("./open-file", () => ({ isTauri: () => mocks.tauri }));
// The layout's other work has its own tests; only its mount matters here.
vi.mock("#lib/connection-status.svelte.js", () => ({ connect: () => {}, disconnect: () => {} }));
vi.mock("#lib/machines.svelte.js", () => ({ startMachines: () => () => {} }));
vi.mock("#lib/safe-start.svelte.js", () => ({ beginSafeStart: () => {} }));
vi.mock("#lib/backgrounds/store.svelte.js", () => ({ background: { id: "off" }, startBackground: () => () => {} }));
vi.mock("#lib/components/backgrounds/BackgroundHost.svelte", () => ({ default: () => {} }));

import Layout from "../routes/+layout.svelte";
import { resetPaintSignal, signalPainted } from "./paint-signal";

let frames: FrameRequestCallback[] = [];

/** Run the callbacks queued for one frame. */
async function drawFrame(): Promise<void> {
	for (const callback of frames.splice(0)) callback(0);
	await vi.dynamicImportSettled();
}

function mountLayout(): () => void {
	const target = document.createElement("div");
	const app = mount(Layout, { target, props: { children: (() => {}) as never } });
	flushSync();
	return () => void unmount(app);
}

beforeEach(() => {
	resetPaintSignal();
	frames = [];
	mocks.invoked.length = 0;
	mocks.tauri = true;
	vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => frames.push(callback));
});

afterEach(() => vi.unstubAllGlobals());

describe("the ready signal", () => {
	it("is sent once after the root layout mounts and a frame is drawn", async () => {
		const off = mountLayout();
		expect(mocks.invoked).toEqual([]);
		await drawFrame();
		expect(mocks.invoked, "the first callback runs before its frame is drawn").toEqual([]);
		await drawFrame();
		await vi.waitFor(() => expect(mocks.invoked).toEqual(["ui_painted"]));

		off();
		const offAgain = mountLayout();
		await drawFrame();
		await drawFrame();
		expect(mocks.invoked).toEqual(["ui_painted"]);
		offAgain();
	});

	it("is not sent from a browser attach", async () => {
		mocks.tauri = false;
		signalPainted();
		await drawFrame();
		await drawFrame();
		expect(frames).toEqual([]);
		expect(mocks.invoked).toEqual([]);
	});
});
