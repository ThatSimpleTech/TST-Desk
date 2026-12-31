// @vitest-environment jsdom
//
// TD-5575: on a phone the list of chats is a panel over the chat. It goes when
// it is told to and when a chat was tapped, the open one too. What only the
// computer can do, to choose a folder, is not offered there. And a notice says
// how high it is, so that a look can end the chat above it.

import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount, type Component } from "svelte";

vi.mock("./connection-status.svelte.js", async (orig) => ({
	...(await orig<Record<string, unknown>>()),
	sendToDaemon: () => true,
	onEvent: () => () => {},
	onDaemonEvent: () => () => {},
}));
const dialog = vi.hoisted(() => ({ open: vi.fn(async () => "/home/sam/projects/shop") }));
vi.mock("@tauri-apps/plugin-dialog", () => dialog);

import ContextColumn from "./components/ContextColumn.svelte";
import ScheduledCalendarField from "./components/ScheduledCalendarField.svelte";
import ScheduledPane from "./components/ScheduledPane.svelte";
import SessionRail from "./components/SessionRail.svelte";
import WizardPane from "./components/WizardPane.svelte";
import ToastStack from "./ToastStack.svelte";
import WorkspacePicker from "./components/WorkspacePicker.svelte";
import { chat } from "./chat-store.svelte.js";
import { clearNotifications, notify, toasts } from "./notifications.svelte.js";
import { onboarding, resetOnboarding } from "./onboarding.svelte.js";
import { pickFolder } from "./pick-folder";
import { scheduled } from "./scheduled.svelte.js";
import { resetSessions, sessions, type SessionRow } from "./sessions.svelte.js";
import { workspaces } from "./workspaces.svelte.js";

let app: ReturnType<typeof mount> | null = null;

function show(what: Component<never>, props: Record<string, unknown> = {}): void {
	app = mount(what as Component, { target: document.body, props });
	flushSync();
}

const row = (id: string, title: string) =>
	({ sessionId: id, title, workspacePath: "/w", state: "idle", worktree: null, updatedAt: "2026-12-01T00:00:00Z", archived: false }) as unknown as SessionRow;
const named = (name: string): HTMLButtonElement => document.querySelector<HTMLButtonElement>(`[aria-label="${name}"]`)!;
const button = (words: string): HTMLButtonElement =>
	[...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent!.trim() === words)!;
const chatRow = (title: string): HTMLButtonElement =>
	[...document.querySelectorAll<HTMLButtonElement>('[data-part~="rail-row-open"]')].find((b) => b.textContent!.includes(title))!;

beforeEach(() => {
	sessions.rows = [row("s1", "Open one"), row("s2", "Other one")];
	sessions.listed = true;
	sessions.collapsed = false;
	chat.sessionId = "s1";
});

afterEach(() => {
	if (app !== null) void unmount(app);
	app = null;
	chat.sessionId = null;
	workspaces.menuOpen = false;
	scheduled.page = "list";
	resetOnboarding();
	resetSessions();
	clearNotifications();
	dialog.open.mockClear();
	vi.unstubAllGlobals();
	localStorage.clear();
	document.body.replaceChildren();
});

describe("the list of chats as a panel", () => {
	it("goes with Hide sessions, and is whole when it comes back", () => {
		const onclose = vi.fn();
		show(SessionRail as Component<never>, { onclose });
		named("Hide sessions").click();
		flushSync();
		expect(onclose).toHaveBeenCalledOnce();
		expect(sessions.collapsed).toBe(false);
	});

	it("goes when the open chat is tapped", () => {
		const onclose = vi.fn();
		show(SessionRail as Component<never>, { onclose });
		chatRow("Open one").click();
		expect(onclose).toHaveBeenCalledOnce();
	});

	it("is a strip of icons in a wide window, as before", () => {
		show(SessionRail as Component<never>);
		named("Hide sessions").click();
		flushSync();
		expect(sessions.collapsed).toBe(true);
	});
});

describe("to choose a folder", () => {
	const entry = (): Element | null => document.querySelector('[data-part~="workspace-open"]');

	it("is not offered on a phone, which says where it is done", () => {
		workspaces.menuOpen = true;
		show(WorkspacePicker as Component<never>);
		expect(entry()).toBeNull();
		expect(document.querySelector('[role="menu"]')!.textContent).toContain("Other folders are opened on the computer.");
	});

	it("is offered on the computer", () => {
		vi.stubGlobal("__TAURI_INTERNALS__", {});
		workspaces.menuOpen = true;
		show(WorkspacePicker as Component<never>);
		expect(entry()!.textContent).toContain("Open folder…");
	});

	it("asked for by + on a phone, says so and opens no dialog", async () => {
		expect(await pickFolder()).toBeNull();
		expect(dialog.open).not.toHaveBeenCalled();
		expect(toasts.map((toast) => toast.body)).toEqual(["Open a folder in TST Desk on your computer, and the work starts there."]);
	});

	it.each([
		["Browse… of a job's folder", async () => {
			scheduled.page = "form";
			show(ScheduledPane as Component<never>);
			document.querySelector<HTMLElement>('[data-part~="scheduled-row"] button')!.click();
		}, "A folder is picked on your computer", "Write its path here, or do this in TST Desk on your computer."],
		["Browse… of a job's calendar", async () => {
			show(ScheduledCalendarField as Component<never>);
			document.querySelector<HTMLElement>('[data-part~="scheduled-row"] button')!.click();
		}, "A file is picked on your computer", "Write its path here, or do this in TST Desk on your computer."],
		["Choose folder… of the first pages", async () => {
			onboarding.open = true;
			onboarding.step = "workspace";
			show(WizardPane as Component<never>);
			button("Choose folder…").click();
		}, "No folder is open yet", "Open a folder in TST Desk on your computer, and the work starts there."],
		["+ of a project's pins", async () => {
			show(ContextColumn as Component<never>, { workspacePath: "/home/sam/projects/shop" });
			named("Pin a file").click();
		}, "Pins are picked on your computer", "Pin a file or folder in TST Desk on your computer."],
	])("%s says it too on a phone (TD-5605)", async (_name, press, title, body) => {
		await press();
		await vi.waitFor(() => expect(toasts.map((toast) => [toast.title, toast.body])).toEqual([[title, body]]));
		expect(dialog.open).not.toHaveBeenCalled();
	});

	it("asked for by + on the computer, opens the dialog", async () => {
		vi.stubGlobal("__TAURI_INTERNALS__", {});
		expect(await pickFolder()).toBe("/home/sam/projects/shop");
		expect(toasts).toEqual([]);
	});
});

describe("a notice", () => {
	it("says how high it is while it stands, and takes its word back", () => {
		vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
		vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(85);
		const room = (): string => document.documentElement.style.getPropertyValue("--toasts-height");
		show(ToastStack as Component<never>);
		expect(room()).toBe("");
		notify("checkpoint", { severity: "toast", title: "Checkpoints skip your own changes", body: "Undo leaves them alone." });
		flushSync();
		expect(room()).toBe("85px");
		clearNotifications();
		flushSync();
		expect(room()).toBe("");
		vi.restoreAllMocks();
	});

	it("has a row of its own under the chat on a phone in Modern", () => {
		const sheet = readFileSync("src/lib/looks/modern-chat.css", "utf8");
		expect(sheet).toMatch(/\[data-part~="chat-list"\]:not\(:has\(\[data-part~="chat-jump"\]\)\) \{\s*margin-bottom: calc\(var\(--toasts-height,/);
	});
});
