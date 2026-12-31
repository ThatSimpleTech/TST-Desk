// OS notifications when the window is unfocused (TD-1702).
//
// Permission is requested on the first qualifying event, never at startup.
// The bridge is injected so tests drive the same path the shell uses, and
// a browser / vitest run is a silent no-op.

import { isReplaying } from "./chat-opening.svelte.js";
import { onEvent, sendToDaemon } from "./connection-status.svelte.js";
import {
	type OsNotice,
	noticeActionMessage,
	noticeFor,
	runStamps,
	scheduledNotices,
	shouldNotify,
} from "./os-notify";
import type { DaemonEventUnion, JobEntry } from "./protocol";
import { nameOfMachine } from "./machines.svelte.js";

export interface OsNotifyBridge {
	isPermissionGranted(): Promise<boolean>;
	requestPermission(): Promise<string>;
	send(notice: {
		title: string;
		body: string;
		sessionId?: string;
		toolCallId?: string;
		actions?: OsNotice["actions"];
	}): Promise<void>;
}

let focused = true;
// Asked once; what rings meanwhile waits for the same answer.
let permission: Promise<boolean> | null = null;
let started = false;
let bridge: OsNotifyBridge | null = null;
// Last `last_run` seen per job. Null until the first `job_list`, which
// seeds it silently — otherwise connecting would ring once for every job
// that has ever fired.
let seenRuns: Map<string, string> | null = null;
// The calls that ask the person for something in a chat being opened, each with
// its latest request: some models number their calls from 0 again every turn.
const waiting = new Map<string, DaemonEventUnion>();

export function isWindowFocused(): boolean {
	return focused;
}

/** Tests and the window-focus listeners both set this. Default is focused. */
export function setWindowFocused(value: boolean): void {
	focused = value;
}

export function resetOsNotify(): void {
	focused = true;
	permission = null;
	started = false;
	bridge = null;
	seenRuns = null;
	waiting.clear();
}

export function startOsNotify(injected?: OsNotifyBridge): () => void {
	if (started) return () => {};
	started = true;
	bridge = injected ?? null;
	const offFocus = listenFocus();
	const off = onEvent((event) => {
		void handleOsEvent(event);
	});
	// HOST-01: the notification's buttons come back as the host's
	// approval-action event. These used to be registered only when no bridge
	// was injected, and inside Tauri one always is, so Approve and Deny in
	// the OS notification did nothing in every shipped build.
	const unlisten: Array<() => void> = [];
	let stopped = false;
	if (inShell()) {
		void listenNotificationClicks();
		void listenApprovalActions().then((u) => {
			if (u === null) return;
			if (stopped) u();
			else unlisten.push(u);
		});
	}
	return () => {
		started = false;
		stopped = true;
		off();
		offFocus();
		for (const u of unlisten.splice(0)) u();
	};
}

async function listenNotificationClicks(): Promise<void> {
	try {
		const mod = await import("@tauri-apps/plugin-notification");
		const onAction = (mod as { onAction?: (cb: () => void) => Promise<unknown> }).onAction;
		if (onAction === undefined) return;
		await onAction(() => {
			void import("@tauri-apps/api/window").then(({ getCurrentWindow }) =>
				getCurrentWindow().setFocus(),
			);
		});
	} catch {
		// Browser / tests / a plugin build without onAction.
	}
}

function listenFocus(): () => void {
	if (typeof window === "undefined") return () => {};
	const on = () => setWindowFocused(true);
	const off = () => setWindowFocused(false);
	window.addEventListener("focus", on);
	window.addEventListener("blur", off);
	return () => {
		window.removeEventListener("focus", on);
		window.removeEventListener("blur", off);
	};
}

/** The real OS bridge. Dynamic import so vitest never loads Tauri. */
export function createTauriOsNotifyBridge(): OsNotifyBridge {
	return {
		async isPermissionGranted() {
			const { isPermissionGranted } = await import("@tauri-apps/plugin-notification");
			return isPermissionGranted();
		},
		async requestPermission() {
			const { requestPermission } = await import("@tauri-apps/plugin-notification");
			return requestPermission();
		},
		async send(notice) {
			if (notice.actions && notice.sessionId && notice.toolCallId) {
				try {
					const { invoke } = await import("@tauri-apps/api/core");
					await invoke("approval_notice", {
						title: notice.title,
						body: notice.body,
						sessionId: notice.sessionId,
						toolCallId: notice.toolCallId,
						openOnly: notice.actions.every((action) => action.id !== "approve"),
					});
					return;
				} catch {
					// Fall through to a banner without buttons.
				}
			}
			const { sendNotification } = await import("@tauri-apps/plugin-notification");
			sendNotification({ title: notice.title, body: notice.body });
		},
	};
}

function inShell(): boolean {
	return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

/** The host's main window label (shell MAIN_WINDOW_LABEL). */
const MAIN_WINDOW = "main";

async function listenApprovalActions(): Promise<(() => void) | null> {
	try {
		const { listen } = await import("@tauri-apps/api/event");
		const { getCurrentWindow } = await import("@tauri-apps/api/window");
		// The event reaches every window; only the main one answers, so a
		// session window open beside it does not send the answer twice.
		if (getCurrentWindow().label !== MAIN_WINDOW) return null;
		return await listen<{
			session_id: string;
			tool_call_id: string;
			action: "approve" | "deny" | "show";
		}>("approval-action", (event) => {
			handleApprovalAction(event.payload);
		});
	} catch {
		// Browser / tests without the shell.
		return null;
	}
}

export function handleApprovalAction(payload: {
	session_id: string;
	tool_call_id: string;
	action: "approve" | "deny" | "show";
}): void {
	if (payload.action === "show") return;
	sendToDaemon(noticeActionMessage(payload.action, payload.session_id, payload.tool_call_id));
}

/** TD-5511: a chat that opens hands its whole past on at once, and only what
 *  still waits for an answer at the end of it is news. A call that asked for
 *  one waits until it is answered or runs, or its turn is over. A message that
 *  joined the turn ends nothing. */
function noteReplayed(event: DaemonEventUnion): void {
	switch (event.type) {
		case "approval_request":
		case "question_request":
		case "plan_review":
			waiting.set(event.tool_call_id, event);
			return;
		case "approval_answered":
		case "question_answered":
		case "plan_reviewed":
		case "shell_output":
		case "tool_progress":
		case "tool_result":
			waiting.delete(event.tool_call_id);
			return;
		case "user_turn":
			if (event.steer == null) waiting.clear();
			return;
		case "turn_complete":
			waiting.clear();
	}
}

export async function handleOsEvent(event: DaemonEventUnion): Promise<void> {
	// Tracking runs happens before every early return: drop a `job_list`
	// because the window was focused and the *next* one would look like a
	// fresh run and ring for something the user already watched happen.
	const notices = noticesFor(event);
	const replayed = isReplaying();
	if (replayed) noteReplayed(event);
	if (notices.length === 0 || !shouldNotify(focused) || bridge === null) return;
	if (replayed) {
		await Promise.resolve(); // to the end of the replay
		if (!("tool_call_id" in event) || waiting.get(event.tool_call_id ?? "") !== event) return;
	}
	if (!(await ensurePermission())) return;
	for (const notice of notices) {
		await bridge.send({
			title: notice.title,
			body: notice.body,
			sessionId: notice.sessionId,
			toolCallId: notice.toolCallId,
			actions: notice.actions,
		});
	}
}

/** Every notice this event is worth. A `job_list` may carry more than one. */
function noticesFor(event: DaemonEventUnion): OsNotice[] {
	if (event.type === "job_list") return trackScheduledRuns(event.jobs);
	const one = noticeFor(event, nameOfMachine);
	return one === null ? [] : [one];
}

function trackScheduledRuns(jobs: readonly JobEntry[]): OsNotice[] {
	const next = runStamps(jobs);
	if (seenRuns === null) {
		seenRuns = next;
		return [];
	}
	const notices = scheduledNotices(seenRuns, jobs);
	seenRuns = next;
	return notices;
}

function ensurePermission(): Promise<boolean> {
	permission ??= askPermission(bridge!).catch((error: unknown) => {
		permission = Promise.resolve(false);
		throw error;
	});
	return permission;
}

async function askPermission(host: OsNotifyBridge): Promise<boolean> {
	return (await host.isPermissionGranted()) || (await host.requestPermission()) === "granted";
}
