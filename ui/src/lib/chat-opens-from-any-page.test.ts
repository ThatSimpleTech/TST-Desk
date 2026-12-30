// @vitest-environment jsdom
//
// TD-5611: a tap on a chat shows it, from every page of the window, also when it
// is the open one; and the list of chats, pulled out over a narrow window, goes.

import { afterEach, beforeEach, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import { chat } from "./chat-store.svelte.js";
import SessionRail from "./components/SessionRail.svelte";
import { projects, showProjects } from "./projects.svelte.js";
import { selectRow, sessions, type SessionRow } from "./sessions.svelte.js";

const row = (sessionId: string): SessionRow => ({
	sessionId,
	title: sessionId,
	workspacePath: "/w",
	state: "complete",
	updatedAt: "2026-12-01T00:00:00Z",
	archived: false,
	starred: false,
	preset: "",
	busy: false,
	machine: null,
	worktree: null,
});

beforeEach(() => {
	sessions.rows = [row("one"), row("two")];
});

afterEach(() => {
	sessions.rows = [];
	document.body.replaceChildren();
});

it.each(["projects", "artifacts", "scheduled", "code"] as const)("from %s", (page) => {
	for (const id of ["one", "two", "two"]) {
		projects.surface = page;
		selectRow(id);
		expect(chat.sessionId).toBe(id);
		expect(projects.surface).toBe("home");
	}
});

it("by a press on its row, with the list folded to a strip as well", () => {
	const app = mount(SessionRail, { target: document.body });
	flushSync();
	sessions.collapsed = true;
	sessions.rows = [row("one"), row("two")];
	flushSync();
	showProjects();
	const mini = document.querySelector<HTMLButtonElement>('[data-part~="rail-mini"]')!;
	mini.click();
	expect(projects.surface).toBe("home");
	void unmount(app);
	sessions.collapsed = false;
});

it("leaves the page alone for a chat it doesn't know", () => {
	showProjects();
	selectRow("gone");
	expect(projects.surface).toBe("projects");
});

it("and puts the list away that is pulled out over a narrow window, for the open chat too", () => {
	selectRow("one");
	projects.listOut = true;
	selectRow("one");
	expect(projects.listOut).toBe(false);
});
