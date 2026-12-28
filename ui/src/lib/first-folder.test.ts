// @vitest-environment jsdom
//
// Without a folder there is nothing to start (TD-5567): the home and the empty
// Projects page of Modern and Retro say what to do and have the button that
// does it. A phone has no choice of a folder, so it says where one is. Classic
// keeps its words.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	sendToDaemon: () => true,
	ws: { state: "connected" },
}));
const opened = vi.hoisted(() => [] as string[]);
vi.mock("./session-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	openWorkspace: (path: string) => void opened.push(path),
}));

import ChatPane from "./components/chat/ChatPane.svelte";
import ProjectPane from "./components/ProjectPane.svelte";
import type { LookId } from "./looks/looks";
import { setLook } from "./looks/store.svelte.js";
import { firstFolderCopy } from "./projects";
import { sessions, setPickForNewSession, type SessionRow } from "./sessions.svelte.js";

let app: ReturnType<typeof mount> | null = null;

function show(pane: Component, look: LookId, desktop = true): string {
	if (desktop) vi.stubGlobal("__TAURI_INTERNALS__", {});
	setLook(look);
	app = mount(pane, { target: document.body });
	flushSync();
	return document.body.textContent ?? "";
}

const button = (): HTMLButtonElement | null => document.querySelector('[data-part~="open-folder"]');

beforeEach(() => {
	vi.stubGlobal("ResizeObserver", class {
		observe(): void {}
		unobserve(): void {}
		disconnect(): void {}
	});
	sessions.rows = [];
	sessions.listed = true;
	opened.length = 0;
});

afterEach(() => {
	if (app !== null) unmount(app);
	app = null;
	setPickForNewSession(null);
	setLook("classic");
	sessions.listed = false;
	vi.unstubAllGlobals();
	document.body.replaceChildren();
});

const PANES = [
	["home", ChatPane],
	["projects", ProjectPane],
] as const;

describe.each<LookId>(["modern", "retro"])("without a folder, %s", (look) => {
	it.each(PANES)("%s says what to do, and its button opens the folder that is chosen", async (at, pane) => {
		expect(show(pane as Component, look)).toContain(firstFolderCopy(at, true));
		setPickForNewSession(async () => "/home/sam/projects/shop");
		button()!.click();
		await vi.waitFor(() => expect(opened).toEqual(["/home/sam/projects/shop"]));
	});

	it.each(PANES)("%s opens nothing when the choice is left without one", async (_at, pane) => {
		show(pane as Component, look);
		const pick = vi.fn(async () => null);
		setPickForNewSession(pick);
		button()!.click();
		await vi.waitFor(() => expect(pick).toHaveBeenCalled());
		expect(opened).toEqual([]);
	});

	it.each(PANES)("%s on a phone names the computer and has no button", (at, pane) => {
		const words = show(pane as Component, look, false);
		expect(words).toContain(firstFolderCopy(at, false));
		expect(firstFolderCopy(at, false)).toContain("on your computer");
		expect(button()).toBeNull();
	});

	it("the home says nothing of it before the list of chats has come", () => {
		sessions.listed = false;
		expect(show(ChatPane as Component, look)).toContain("Start a new session to begin.");
		expect(button()).toBeNull();
	});

	it("with a chat to start from, the home points at a new session", () => {
		sessions.rows = [{ sessionId: "s1", workspacePath: "/w", updatedAt: "2026-12-01T00:00:00Z" } as SessionRow];
		expect(show(ChatPane as Component, look)).toContain("Start a new session to begin.");
		expect(button()).toBeNull();
	});
});

describe("Classic", () => {
	it("keeps its words and has no button", () => {
		expect(show(ChatPane as Component, "classic")).toContain("Start a new session to begin.");
		expect(button()).toBeNull();
		unmount(app!);
		expect(show(ProjectPane as Component, "classic")).toContain("Open a folder from the title bar to start a project.");
		expect(button()).toBeNull();
	});
});
