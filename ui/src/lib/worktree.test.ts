// @vitest-environment jsdom
//
// TD-5126: a git worktree per session. The rail shows the branch and closes
// the worktree (keep, merge back or remove); a fresh chat's start screen says
// what the worktree lacks and offers the main checkout instead.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, tick, unmount } from "svelte";
import type {
	ClientMessageUnion,
	DaemonEventUnion,
	SessionList,
	SessionWorktreeInfo,
	WorktreeState,
} from "./protocol";
import fixtures from "./protocol-fixtures.json";

const mocks = vi.hoisted(() => ({
	handler: null as ((e: DaemonEventUnion) => void) | null,
	state: null as ((state: string) => void) | null,
	sent: [] as ClientMessageUnion[],
}));

vi.mock("./connection-status.svelte.js", () => ({
	onEvent: (handler: (e: DaemonEventUnion) => void) => {
		mocks.handler = handler;
		return () => {
			if (mocks.handler === handler) mocks.handler = null;
		};
	},
	onDaemonEvent: () => () => {},
	onConnectionState: (handler: (state: string) => void) => {
		mocks.state = handler;
		return () => {};
	},
	onResume: () => () => {},
	attachToSession: () => {},
	detachFromSession: () => {},
	ws: { state: "disconnected" },
	resendToDaemon: () => false,
	sendToDaemon: (msg: ClientMessageUnion) => {
		mocks.sent.push(msg);
		return true;
	},
}));

import RailSessionRow from "./components/RailSessionRow.svelte";
import WorktreeNotice from "./components/chat/WorktreeNotice.svelte";
import { CLOSE_WORKTREE_ACTION, rowActions } from "./rail";
import { closeRowMenus, resetSessions, sessions, startSessions } from "./sessions.svelte.js";
import { claimedInline } from "./inline-errors";
import { worktreeNotice } from "./worktree-notice";
import { setLook } from "./looks/store.svelte.js";

const WT: SessionWorktreeInfo = {
	branch: "tst/wt/1a2b3c4d",
	path: "/data/worktrees/project-1a2b3c4d",
	main_dirty: 0,
	setup: "none",
	setup_note: "",
};

let app: ReturnType<typeof mount> | null = null;
let stop: (() => void) | null = null;

function emit(event: DaemonEventUnion): void {
	mocks.handler?.(event);
}

function list(worktree: SessionWorktreeInfo | null): SessionList {
	return {
		type: "session_list",
		seq: 1,
		sessions: [
			{
				session_id: "sess-1",
				workspace_path: "/home/user/project",
				state: "idle",
				created_at: "2026-10-20T10:00:00Z",
				updated_at: "2026-10-20T10:00:00Z",
				event_count: 3,
				archived: false,
				starred: false,
				title: "Fix the parser",
				worktree,
			},
		],
	};
}

function button(name: string): HTMLButtonElement {
	const found = [...document.body.querySelectorAll("button")].find(
		(el) => el.textContent?.trim() === name,
	);
	if (!(found instanceof HTMLButtonElement)) throw new Error(`missing button ${name}`);
	return found;
}

function hasButton(name: string): boolean {
	return [...document.body.querySelectorAll("button")].some((el) => el.textContent?.trim() === name);
}

beforeEach(() => {
	mocks.sent.length = 0;
	resetSessions();
	stop = startSessions();
});

afterEach(async () => {
	if (app !== null) {
		await unmount(app);
		app = null;
	}
	stop?.();
	stop = null;
	document.body.replaceChildren();
	resetSessions();
});

describe("the wire", () => {
	it("carries the worktree on a session row and a worktree_state event", () => {
		const listed = fixtures.session_list_worktree as SessionList;
		emit(listed);
		const row = sessions.rows[0];
		expect(row.workspacePath).toBe("/home/user/project");
		expect(row.worktree?.branch).toBe("tst/wt/sess-1ab");
		expect(row.worktree?.main_dirty).toBe(2);

		const state = fixtures.worktree_state as WorktreeState;
		expect(state.worktree?.setup).toBe("failed");
		mocks.sent.length = 0;
		emit(state);
		// The list is the truth: a worktree change asks for it again.
		expect(mocks.sent).toEqual([{ type: "list_sessions" }]);
		expect((fixtures.worktree_state_closed as WorktreeState).worktree).toBeNull();
		expect(fixtures.close_worktree).toEqual({ type: "close_worktree", session_id: "sess-1", action: null, files: null, skip_check: false });
		expect(fixtures.close_worktree_merge.action).toBe("merge");
	});

	it("a row in its folder has no worktree", () => {
		emit(fixtures.session_list as SessionList);
		expect(sessions.rows.every((r) => r.worktree === null)).toBe(true);
	});
});

describe("row actions", () => {
	it("offers Close worktree before Delete, only on this computer's worktree rows", () => {
		const ids = rowActions(false, false, false, true).map((a) => a.id);
		expect(ids.indexOf("close-worktree")).toBe(ids.indexOf("delete") - 1);
		expect(rowActions(false).map((a) => a.id)).not.toContain("close-worktree");
		expect(rowActions(false, false, true, true).map((a) => a.id)).not.toContain("close-worktree");
		expect(CLOSE_WORKTREE_ACTION.danger).toBe(false);
		// Move waits until the worktree is closed.
		expect(ids).not.toContain("move");
		expect(rowActions(false).map((a) => a.id)).toContain("move");
	});
});

describe("the rail row", () => {
	async function mountRow(): Promise<void> {
		emit(list(WT));
		app = mount(RailSessionRow, {
			target: document.body,
			props: { row: sessions.rows[0], active: false, onselect: () => {} },
		});
		await tick();
	}

	it.each([["modern", 1], ["classic", 0]] as const)("in %s, brings what it opens into view %i times", async (id, times) => {
		const seen = vi.fn();
		const before = Element.prototype.scrollIntoView;
		Element.prototype.scrollIntoView = seen;
		setLook(id);
		try {
			await mountRow();
			expect(seen).not.toHaveBeenCalled();
			sessions.menuFor = sessions.rows[0].sessionId;
			await tick();
			expect(seen).toHaveBeenCalledTimes(times);
		} finally {
			Element.prototype.scrollIntoView = before;
			setLook("modern");
		}
	});

	it("shows the branch", async () => {
		await mountRow();
		expect(document.body.textContent).toContain("tst/wt/1a2b3c4d");
	});

	it("closes an unchanged worktree in one step", async () => {
		await mountRow();
		sessions.menuFor = "sess-1";
		await tick();
		button("Close worktree…").click();
		await tick();
		expect(mocks.sent.at(-1)).toEqual({ type: "close_worktree", session_id: "sess-1" });
		expect(document.body.textContent).toContain("Checking the worktree…");
		emit(list(null));
		await tick();
		expect(sessions.closeWorktreeFor).toBeNull();
	});

	it("asks keep, merge back or remove when the worktree has changes", async () => {
		await mountRow();
		sessions.menuFor = "sess-1";
		await tick();
		button("Close worktree…").click();
		await tick();
		emit({
			type: "error",
			seq: 1,
			session_id: "sess-1",
			code: "worktree_has_changes",
			message: "The worktree on tst/wt/1a2b3c4d has 2 changed files. Keep it, merge it back, or remove it.",
		});
		await tick();
		expect(document.body.textContent).toContain("2 changed files");
		expect(hasButton("Keep") && hasButton("Merge back") && hasButton("Remove")).toBe(true);

		button("Merge back").click();
		await tick();
		expect(mocks.sent.at(-1)).toEqual({ type: "close_worktree", session_id: "sess-1", action: "merge" });

		// A refused merge lands on the row, where the click was.
		emit({
			type: "error",
			seq: 1,
			session_id: "sess-1",
			code: "worktree_failed",
			message: "tst/wt/1a2b3c4d would conflict with the main checkout.",
		});
		await tick();
		expect(document.body.textContent).toContain("would conflict");

		button("Cancel").click();
		await tick();
		expect(sessions.closeWorktreeFor).toBeNull();
		expect(hasButton("Merge back")).toBe(false);
	});

	it("names what the worktree holds, a line each, before anything is chosen (TD-5532)", async () => {
		await mountRow();
		sessions.menuFor = "sess-1";
		await tick();
		button("Close worktree…").click();
		await tick();
		const message =
			"The worktree on tst/wt/1a2b3c4d has:\n" +
			"• 1 commit on the branch new-phone\n" +
			"• 1 file git ignores: build/flyer.pdf\n" +
			"Keep it, merge it back, or remove it.";
		emit({ type: "error", seq: 1, session_id: "sess-1", code: "worktree_has_changes", message });
		await tick();
		const dialog = document.querySelector('[role="alertdialog"]');
		expect(dialog?.querySelector(".holds")?.textContent).toBe(message);
		expect(document.activeElement?.textContent?.trim()).toBe("Keep");
	});

	it("lists what is in no commit, and merges back the ticked files only (TD-5581)", async () => {
		await mountRow();
		sessions.menuFor = "sess-1";
		await tick();
		button("Close worktree…").click();
		await tick();
		emit({
			type: "error",
			seq: 1,
			session_id: "sess-1",
			code: "worktree_has_changes",
			message: "The worktree on tst/wt/1a2b3c4d has 2 changed files. Keep it, merge it back, or remove it.",
			files: ["src/app.ts", "notes/keys.txt"],
		});
		await tick();
		const ticks = [...document.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
		expect(ticks.map((t) => [t.closest("label")?.textContent?.trim(), t.checked])).toEqual([
			["src/app.ts", true],
			["notes/keys.txt", true],
		]);
		expect(document.body.textContent).not.toContain("What you leave out stays");
		ticks[1].click();
		await tick();
		expect(document.body.textContent).toContain("What you leave out stays in the worktree’s folder");

		button("Merge back").click();
		await tick();
		expect(mocks.sent.at(-1)).toEqual({
			type: "close_worktree",
			session_id: "sess-1",
			action: "merge",
			files: ["src/app.ts"],
		});
		// The project's own checks may take a while: it says so, and asks once.
		expect(document.body.textContent).toContain("Merging back.");
		expect(button("Merge back").disabled && button("Remove").disabled).toBe(true);

		// A check that refuses is told with its words, and the ticks are still there.
		const said = "The repository's own check (pre-commit) refused the files:\nsrc/app.ts: trailing whitespace";
		emit({ type: "error", seq: 1, session_id: "sess-1", code: "worktree_failed", message: said });
		await tick();
		expect(document.querySelector(".refusal")?.textContent).toBe(said);
		expect(button("Merge back").disabled).toBe(false);
		expect(document.body.textContent).toContain("notes/keys.txt");
	});

	it("offers to merge without a check that lacks something in the worktree, and only then (TD-5608)", async () => {
		await mountRow();
		const refuse = (message: string, more = {}) =>
			emit({ type: "error", seq: 1, session_id: "sess-1", code: "worktree_failed", message, ...more } as DaemonEventUnion);
		sessions.closeWorktreeFor = "sess-1";
		emit({
			type: "error",
			seq: 1,
			session_id: "sess-1",
			code: "worktree_has_changes",
			message: "The worktree on tst/wt/1a2b3c4d has 2 changed files. Keep it, merge it back, or remove it.",
			files: ["src/app.ts", "notes/keys.txt"],
		} as DaemonEventUnion);
		await tick();
		expect(hasButton("Merge without the check")).toBe(false);
		document.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')[1].click();
		button("Merge back").click();
		// The files were looked at and refused: no way around it here.
		refuse("The repository's own check (pre-commit) refused the files:\nsrc/app.ts: a key in it");
		await tick();
		expect(hasButton("Merge without the check")).toBe(false);

		button("Merge back").click();
		const lacks = "The repository's own check (pre-commit) refused the files:\nsh: 1: eslint: not found\nIt seems to need something this copy does not have.";
		refuse(lacks, { check_lacks: true });
		await tick();
		expect(document.querySelector(".refusal")?.textContent).toBe(lacks);
		// Beside the refusal, and nothing presses it by itself.
		expect(document.querySelector(".refusal")?.nextElementSibling?.contains(button("Merge without the check"))).toBe(true);
		expect(document.activeElement).not.toBe(button("Merge without the check"));
		expect(mocks.sent.some((m) => "skip_check" in (m as object))).toBe(false);

		button("Merge without the check").click();
		await tick();
		expect(mocks.sent.at(-1)).toEqual({
			type: "close_worktree",
			session_id: "sess-1",
			action: "merge",
			files: ["src/app.ts"],
			skip_check: true,
		});
		// Pressed once, it is gone while the merge runs, and with another refusal.
		expect(hasButton("Merge without the check")).toBe(false);
		refuse("tst/wt/1a2b3c4d would conflict with the main checkout.");
		await tick();
		expect(hasButton("Merge without the check")).toBe(false);
	});

	it("says so when the connection goes before the answer comes, and can be asked again (TD-5605)", async () => {
		await mountRow();
		const has = { type: "error", seq: 1, session_id: "sess-1", code: "worktree_has_changes", message: "It has 2 changed files." } as DaemonEventUnion;
		const said = () => document.querySelector(".refusal")?.textContent ?? "";
		sessions.menuFor = "sess-1";
		await tick();
		button("Close worktree…").click();
		await tick();
		// Gone while the engine still looks: nothing goes on by itself.
		mocks.state?.("reconnecting");
		await tick();
		expect(document.body.textContent).not.toContain("Checking the worktree");
		expect(said()).toContain("The connection was lost before the answer came");
		// Gone during the merge: the buttons were grey until the menu was closed.
		emit(has);
		await tick();
		expect(said()).toBe("");
		button("Merge back").click();
		await tick();
		expect(button("Merge back").disabled).toBe(true);
		mocks.state?.("reconnecting");
		mocks.state?.("connected");
		emit(list(WT));
		await tick();
		expect(said()).toContain("The connection was lost before the answer came");
		expect(document.body.textContent).not.toContain("Merging back.");
		expect(button("Merge back").disabled).toBe(false);
		// The next list is the answer when the merge went through.
		emit(list(null));
		await tick();
		expect(sessions.closeWorktreeFor).toBeNull();
		expect(said()).toBe("");
	});

	it("leaves a step alone that waits for the person, not for an answer (TD-5605)", async () => {
		await mountRow();
		sessions.closeWorktreeFor = "sess-1";
		emit({ type: "error", seq: 1, session_id: "sess-1", code: "worktree_has_changes", message: "It has 2 changed files." } as DaemonEventUnion);
		mocks.state?.("reconnecting");
		await tick();
		expect(sessions.refusal).toBeNull();
		expect(button("Merge back").disabled).toBe(false);
	});

	const refused = (code: string) =>
		({ type: "error", seq: 1, session_id: "sess-1", code, message: "It has 1 changed file." }) as const;

	it("says the question once: beside the question, and not in a notice too (TD-5532)", async () => {
		await mountRow();
		const question = refused("worktree_has_changes");
		emit(question);
		expect(claimedInline(question)).toBe(true);
		const inDialog = refused("worktree_failed");
		emit(inDialog);
		expect(claimedInline(inDialog)).toBe(true);
	});

	it("leaves a refusal to the notices when no dialog is there to say it", async () => {
		await mountRow();
		const alone = refused("worktree_failed");
		emit(alone);
		expect(claimedInline(alone)).toBe(false);
	});
});

describe("the start screen", () => {
	it("words the worktree, the dirty checkout and the setup", () => {
		expect(worktreeNotice(WT)).toEqual({
			where: "Works in its own git worktree on tst/wt/1a2b3c4d.",
			dirty: null,
			setup: null,
			setupWarn: false,
		});
		const dirty = worktreeNotice({ ...WT, main_dirty: 1, setup: "running" });
		expect(dirty.dirty).toContain("1 uncommitted change.");
		expect(dirty.dirty).toContain("won't have it.");
		expect(dirty.setup).toContain("first message waits");
		const failed = worktreeNotice({ ...WT, setup: "failed", setup_note: "exit 1" });
		expect(failed.setup).toBe("Worktree setup failed. exit 1");
		expect(failed.setupWarn).toBe(true);
	});

	it("offers the main checkout instead when the checkout had changes", async () => {
		app = mount(WorktreeNotice, {
			target: document.body,
			props: { sessionId: "sess-1", worktree: { ...WT, main_dirty: 3 } },
		});
		await tick();
		expect(document.body.textContent).toContain("3 uncommitted changes");
		button("Use main checkout").click();
		expect(mocks.sent.at(-1)).toEqual({ type: "close_worktree", session_id: "sess-1", action: "remove" });
	});

	it("waits for the setup before it offers the main checkout", async () => {
		app = mount(WorktreeNotice, {
			target: document.body,
			props: { sessionId: "sess-1", worktree: { ...WT, main_dirty: 1, setup: "running" } },
		});
		await tick();
		expect(button("Use main checkout").disabled).toBe(true);
		expect(document.body.textContent).toContain("Setting up the worktree");
	});

	it("offers nothing to undo when the checkout was clean", async () => {
		app = mount(WorktreeNotice, {
			target: document.body,
			props: { sessionId: "sess-1", worktree: WT },
		});
		await tick();
		expect(hasButton("Use main checkout")).toBe(false);
		expect(document.body.textContent).toContain("tst/wt/1a2b3c4d");
		closeRowMenus();
	});
});
