// @vitest-environment jsdom
//
// TD-5611: a refusal that stands in its own place, in plain words, isn't said a
// second time by a notice with the engine's code for it. When the place isn't on
// the screen any more, the notice is the only one to say it, and stays.

import { flushSync, mount, unmount } from "svelte";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import GrokOnPicker from "./components/GrokOnPicker.svelte";
import ModelCatalog from "./components/ModelCatalog.svelte";
import { audit, loadAudit, startAudit } from "./audit.svelte.js";
import { artifacts, startArtifacts } from "./artifacts.svelte.js";
import { browserLogins } from "./browser-logins.svelte.js";
import { charter, loadCharter, startCharter } from "./charter.svelte.js";
import { chat } from "./chat-store.svelte.js";
import { codeFeed, startCodeFeed } from "./code-feed.svelte.js";
import { connectRemote, disconnect } from "./connection-status.svelte.js";
import { contextPins, loadContextPins, startContextPins } from "./context-pins.svelte.js";
import { dataBackup } from "./data-backup.svelte.js";
import { bindHeldAsks, held } from "./held-asks-store.svelte.js";
import { instructions, loadInstructions, startInstructions } from "./instructions.svelte.js";
import { mcpImport, startMcpImport } from "./mcp-import.svelte.js";
import type { LeftBehind } from "./job-result";
import { askForResult, changes, closeChanges, openingKey, openings, showChanges, startJobResults } from "./job-result-store.svelte.js";
import { keyTests, resetKeyTests, testKey } from "./key-tests.svelte.js";
import { loadMemoryFiles, memoryFiles, startMemoryFiles } from "./memory-files.svelte.js";
import { toasts } from "./notifications.svelte.js";
import { pairDialog } from "./pair-device.svelte.js";
import { approvePlan, bindPlanReviews, pending as plans } from "./plan-review-store.svelte.js";
import { resetProjects, selectProject, showArtifacts, showCode, showProjects } from "./projects.svelte.js";
import fixtures from "./protocol-fixtures.json";
import { bindQuestions, decline, pending as questions } from "./question-store.svelte.js";
import { bindReviewComments, review } from "./review-comments.svelte.js";
import { setRightPaneOpen, showRightPane } from "./right-pane.svelte.js";
import { bindScheduleProposal, pending as schedules, save } from "./schedule-proposal-store.svelte.js";
import { closeSettings, openSettings, resetSettings, setSection, settings, startSettings } from "./settings.svelte.js";
import { accept, bindSteeringProposal, pending as rules } from "./steering-proposal-store.svelte.js";
import { supportBundle } from "./support-bundle.svelte.js";
import { undoSpace, watchUndoSpace } from "./undo-space.svelte.js";
import { startUsage, usage } from "./usage.svelte.js";

class FakeSocket {
	static last: FakeSocket;
	onopen: (() => void) | null = null;
	onmessage: ((ev: { data: unknown }) => void) | null = null;
	onclose: (() => void) | null = null;
	onerror: (() => void) | null = null;
	readyState = 1;
	constructor() {
		FakeSocket.last = this;
	}
	send(): void {}
	close(): void {
		this.onclose?.();
	}
}

const CHAT = "aaaa1111-chat";
const PLACE = "/work/app";
/** The number of the chat's last event: it takes them only in order. */
let seq = 0;
const serve = (event: object): void =>
	FakeSocket.last.onmessage?.({ data: JSON.stringify({ ...event, seq: "session_id" in event ? ++seq : 1 }) });
const refuse = (in_reply_to: string, code: string, more: object = {}): void =>
	serve({ type: "error", code, message: "Said by the engine.", in_reply_to, ...more });
const ours = <T extends object>(event: T): T => ({ ...event, session_id: CHAT });

let stops: (() => void)[] = [];

beforeEach(async () => {
	vi.stubGlobal("WebSocket", FakeSocket);
	connectRemote("ws://127.0.0.1:1/", "token");
	await vi.waitFor(() => expect(FakeSocket.last?.onopen).toBeTruthy());
	FakeSocket.last.onopen?.();
	serve({ type: "hello_ack", version: 1, message_ids: true });
	stops = [startSettings(), startAudit(), startMcpImport(), startUsage(), startArtifacts(), startCodeFeed(), startCharter(), startInstructions(), startContextPins(), startMemoryFiles(), startJobResults()];
	toasts.splice(0);
	seq = 0;
});

afterEach(() => {
	for (const stop of stops) stop();
	for (const bind of [bindHeldAsks, bindQuestions, bindPlanReviews, bindSteeringProposal, bindScheduleProposal, bindReviewComments]) bind(null);
	closeSettings();
	resetSettings();
	resetKeyTests();
	closeChanges();
	chat.sessionId = null;
	for (const key of Object.keys(openings)) delete openings[key];
	resetProjects();
	setRightPaneOpen(false);
	pairDialog.open = false;
	disconnect();
	localStorage.clear();
	vi.unstubAllGlobals();
});

const project = (): void => {
	showProjects();
	selectProject(PLACE);
};

/** What puts the place on the screen, the refusal, and what the place then says. */
const PLACES: Record<string, { open: () => void; refused: () => void; said: () => string | null | boolean; leave?: () => void }> = {
	"Settings, About, Undo": {
		open: () => {
			openSettings("about");
			stops.push(watchUndoSpace());
		},
		refused: () => refuse("get_undo_size", "loopback_only"),
		said: () => undoSpace.error,
		leave: closeSettings,
	},
	"Settings, About, a support bundle": {
		open: () => openSettings("about"),
		refused: () => refuse("plan_support_bundle", "loopback_only"),
		said: () => supportBundle.error,
		leave: closeSettings,
	},
	"Settings, About, a backup": {
		open: () => openSettings("about"),
		refused: () => refuse("continue_with_backup", "backup_failed"),
		said: () => dataBackup.error,
		leave: closeSettings,
	},
	"Settings, Browser": {
		open: () => openSettings("browser"),
		refused: () => refuse("browser_logins_import", "import_failed"),
		said: () => browserLogins.error,
		leave: () => setSection("model"),
	},
	"Settings, Audit log": {
		open: () => {
			openSettings("audit");
			loadAudit();
		},
		refused: () => refuse("get_audit_rows", "loopback_only"),
		said: () => audit.status === "computer_only",
		leave: closeSettings,
	},
	"Settings, Audit log, an export": {
		open: () => {
			openSettings("audit");
			audit.exporting = true;
		},
		refused: () => refuse("export_audit", "export_failed"),
		said: () => audit.error,
		leave: closeSettings,
	},
	"Settings, MCP servers, an import": {
		open: () => openSettings("mcp"),
		refused: () => refuse("preview_mcp_import", "bad_request"),
		said: () => mcpImport.error,
		leave: closeSettings,
	},
	"Pair a phone": {
		open: () => {
			pairDialog.open = true;
			pairDialog.waiting = true;
		},
		refused: () => refuse("start_pairing", "pairing_unavailable"),
		said: () => pairDialog.error,
		leave: () => (pairDialog.open = false),
	},
	"the usage panel": {
		open: () => {
			showRightPane("usage");
			usage.loading = true;
		},
		refused: () => refuse("get_usage", "usage_unreadable"),
		said: () => usage.error,
		leave: () => setRightPaneOpen(false),
	},
	"an artifact": {
		open: () => {
			showArtifacts();
			artifacts.sessionId = CHAT;
			artifacts.loading = true;
		},
		refused: () => refuse("open_artifact", "artifact_not_found", { session_id: CHAT }),
		said: () => artifacts.error,
		leave: resetProjects,
	},
	"the page of all code": {
		open: showCode,
		refused: () => refuse("get_code_feed", "unknown_message"),
		said: () => codeFeed.outdated,
		leave: resetProjects,
	},
	"a project's charter": {
		open: () => {
			project();
			loadCharter(PLACE);
		},
		refused: () => refuse("save_charter", "invalid_charter"),
		said: () => charter.error,
		leave: resetProjects,
	},
	"a project's rules": {
		open: () => {
			project();
			loadInstructions(PLACE);
		},
		refused: () => refuse("create_rule", "invalid_rule_name"),
		said: () => instructions.error,
		leave: resetProjects,
	},
	"a project's pins": {
		open: () => {
			project();
			loadContextPins(PLACE);
		},
		refused: () => refuse("add_pin", "outside_workspace"),
		said: () => contextPins.error,
		leave: resetProjects,
	},
	"a project's memory": {
		open: () => {
			project();
			loadMemoryFiles(PLACE);
			memoryFiles.editing = true;
		},
		refused: () => refuse("save_memory", "memory_cap"),
		said: () => memoryFiles.error,
		leave: resetProjects,
	},
	"the held list": {
		open: () => {
			bindHeldAsks(CHAT);
			serve(ours(fixtures.asks_waiting));
			held.sent = true;
		},
		refused: () => refuse("answer_held_asks", "no_held_ask", { session_id: CHAT }),
		said: () => held.notice,
	},
	"a question's card": {
		open: () => {
			bindQuestions(CHAT);
			serve(ours(fixtures.question_request));
			decline(questions[0]);
		},
		refused: () => refuse("answer_question", "bad_answer", { session_id: CHAT }),
		said: () => questions[0].notice,
	},
	"a plan's card": {
		open: () => {
			bindPlanReviews(CHAT);
			serve(ours(fixtures.plan_review));
			approvePlan(plans[0], null, "");
		},
		refused: () => refuse("review_plan", "bad_review", { session_id: CHAT }),
		said: () => plans[0].notice,
	},
	"a card with a new rule": {
		open: () => {
			bindSteeringProposal(CHAT);
			serve(ours(fixtures.steering_proposal));
			accept(rules[0]);
		},
		refused: () => refuse("steering_accept", "steering_protected", { session_id: CHAT, proposal_id: rules[0].proposalId }),
		said: () => rules[0].notice,
	},
	"a card with a new schedule": {
		open: () => {
			bindScheduleProposal(CHAT);
			serve(ours(fixtures.schedule_proposal));
			save(schedules[0]);
		},
		refused: () => refuse("accept_schedule_proposal", "job_invalid"),
		said: () => schedules[0].notice,
	},
	"comments on a file": {
		open: () => {
			showRightPane("files");
			bindReviewComments(CHAT);
			review.waiting.push({ id: "c1", path: "a.py", start: 1, end: 1, lines: ["x"], body: "why?" } as never);
		},
		refused: () => refuse("submit_line_comments", "too_many_comments", { session_id: CHAT }),
		said: () => review.notice,
		leave: () => setRightPaneOpen(false),
	},
	"the result of a job": {
		open: () => {
			chat.sessionId = CHAT;
			askForResult("cards.pdf");
		},
		refused: () => refuse("open_result", "file_missing", { session_id: CHAT, files: ["cards.pdf"] }),
		said: () => openings[openingKey(CHAT, "cards.pdf")].note,
		leave: showProjects,
	},
	"the files that a turn changed": {
		open: () => {
			chat.sessionId = CHAT;
			showChanges({ turnId: "turn-1", changed: 2, files: [] } as unknown as LeftBehind);
		},
		refused: () => refuse("show_turn_changes", "restore_gone", { session_id: CHAT }),
		said: () => changes.error,
		leave: closeChanges,
	},
};

it.each(Object.entries(PLACES))("%s says it, and no notice says it again", (_name, place) => {
	place.open();
	toasts.splice(0);
	place.refused();
	expect(place.said()).toBeTruthy();
	expect(toasts.map((t) => t.title)).toEqual([]);
});

it.each(Object.entries(PLACES).filter(([, place]) => place.leave))("%s leaves it to a notice once it isn't on the screen", (_name, place) => {
	place.open();
	place.leave!();
	toasts.splice(0);
	place.refused();
	expect(toasts).toHaveLength(1);
});

it.each(["no_pending_approval", "no_pending_question", "no_pending_plan"])("%s is said in words, not by its code and ids", (code) => {
	refuse("approve", code, { message: "No pending approval 'toolu_01' in session 'aaaa'" });
	expect(toasts).toHaveLength(1);
	expect(`${toasts[0].title} ${toasts[0].body}`).not.toMatch(/toolu|Daemon|_/);
});

it("reach_server refusal falls back silently without a global toast", () => {
	refuse("reach_server", "loopback_only");
	expect(toasts).toEqual([]);
});

it("validate_api_key refusal shows inline on the key row without a duplicate toast", () => {
	serve({
		type: "setup_state",
		api_key_stored: true,
		active_preset: "p1",
		presets: ["p1"],
		credentials: [{ id: "cred_1", name: "OpenAI", stored: true }],
	});
	testKey("cred_1");
	toasts.splice(0);
	refuse("validate_api_key", "rate_limited");
	expect(keyTests.cred_1).toEqual({ state: "failed", detail: "Said by the engine." });
	expect(toasts).toEqual([]);
});

it("ModelCatalog refusal shows inline without a duplicate toast, and leaves errors alone once unmounted", () => {
	settings.presets = ["p1"];
	settings.presetLabels = { p1: "My Model" };
	const target = document.createElement("div");
	document.body.appendChild(target);
	const mounted = mount(ModelCatalog, { target });
	try {
		flushSync();
		const dup = [...target.querySelectorAll("button")].find((b) => b.textContent?.includes("Duplicate"))!;
		dup.click();
		flushSync();
		toasts.splice(0);
		refuse("duplicate_preset", "config_write_failed");
		flushSync();
		expect(target.querySelector('[role="alert"]')?.textContent).toContain("Said by the engine.");
		expect(toasts).toEqual([]);
	} finally {
		unmount(mounted);
		target.remove();
	}
	toasts.splice(0);
	refuse("duplicate_preset", "config_write_failed");
	expect(toasts).toHaveLength(1);
});

it("GrokOnPicker refusal shows inline without a duplicate toast, and leaves errors alone once unmounted", () => {
	settings.presets = ["p1"];
	settings.presetEngines = { p1: "native" };
	settings.grokAvailable = true;
	const target = document.createElement("div");
	document.body.appendChild(target);
	const mounted = mount(GrokOnPicker, { target });
	try {
		flushSync();
		const add = [...target.querySelectorAll("button")].find((b) => b.textContent?.includes("Add Grok"))!;
		add.click();
		flushSync();
		toasts.splice(0);
		refuse("add_grok_preset", "grok_unavailable");
		flushSync();
		expect(target.querySelector('[role="alert"]')?.textContent).toContain("Said by the engine.");
		expect(toasts).toEqual([]);
	} finally {
		unmount(mounted);
		target.remove();
	}
	toasts.splice(0);
	refuse("add_grok_preset", "grok_unavailable");
	expect(toasts).toHaveLength(1);
});
