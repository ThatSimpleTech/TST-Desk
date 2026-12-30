// Notification store (TD-1008).
//
// Owns two reactive lists: transient toasts (auto-expire after
// TOAST_TIMEOUT_MS) and persistent banners (dismissible; only explicit
// dismissal or a state change clears them). The connection sink feeds every
// validated daemon event through `notifyEvent`, which maps failures to
// tailored copy via error-copy.ts — toasts for transient trouble, banners
// for anything blocking until the user acts.
//
// Dedupe is by `key`: a repeated cause (e.g. the same cap pause after each
// denied resume) updates the existing notice instead of stacking. Banner
// dismissal only clears the UI; the next occurrence re-raises it.
//
// `copyDiagnostics` builds the redacted, pasteable report (AC): connection
// and session state, cost totals, the live notification list, and a short
// recent-event summary — never message content, tool arguments, or
// filesystem paths. Free-text fields that originate daemon-side (session
// reason, notification bodies) go through redact() here as the belt to
// TD-1405's suspenders: the UI never trusts that wire text arrived clean.

import pkg from "../../package.json";
import {
	agentBrowserNotice,
	checkpointNoticeCopy,
	daemonErrorCopy,
	machineErrorCopy,
	sessionStateCopy,
	turnFailureCopy,
	type NoticeSpec,
	storeRecoveredNotice,
	eventUnreadableNotice,
	configBrokenNotice,
	configPutBackNotice,
	unknownConfigKeysNotice,
	newerDataNotice,
	failClosedNotice,
} from "./error-copy";
import { hub } from "./hub.svelte.js";
import { claimedInline } from "./inline-errors";
import { managedBrokenNotice } from "./managed";
import { phoneChangeNotice, phoneLapseNotice } from "./phone-permissions";
import type { DaemonEventUnion } from "./protocol";
import { staysInChat } from "./undo-rows";
import { redact } from "./redact";
import { session } from "./session-status.svelte.js";

/** Milliseconds a toast lives before auto-dismissal. Exported for tests. */
export const TOAST_TIMEOUT_MS = 6000;

export interface Notice extends NoticeSpec {
	/** Monotonic id for component keys and dismissal. */
	id: number;
	/** Dedupe key: the same cause replaces an existing notice. */
	key: string;
}

export const toasts: Notice[] = $state([]);
export const banners: Notice[] = $state([]);

let nextId = 1;
const toastTimers = new Map<number, ReturnType<typeof setTimeout>>();

/** Recent events, kept for the diagnostics report. Types + seqs only. */
const MAX_RECENT_EVENTS = 25;
const recentEvents: { type: string; seq: number | null }[] = [];

/**
 * Raise a notice. An existing notice with the same key is replaced (and a
 * toast's timer restarts), so a repeating failure never stacks duplicates.
 */
export function notify(key: string, spec: NoticeSpec): Notice {
	const list = spec.severity === "banner" ? banners : toasts;
	const existing = list.findIndex((n) => n.key === key);
	if (existing >= 0) {
		const prior = list[existing];
		list[existing] = { ...spec, id: prior.id, key };
		if (spec.severity === "toast") startToastTimer(prior.id);
		return list[existing];
	}
	const notice: Notice = { ...spec, id: nextId++, key };
	list.push(notice);
	if (spec.severity === "toast") startToastTimer(notice.id);
	return notice;
}

/** Remove a notice by id from whichever list holds it. */
export function dismiss(id: number): void {
	const timer = toastTimers.get(id);
	if (timer !== undefined) {
		clearTimeout(timer);
		toastTimers.delete(id);
	}
	for (const list of [toasts, banners]) {
		const i = list.findIndex((n) => n.id === id);
		if (i >= 0) {
			list.splice(i, 1);
			return;
		}
	}
}

/** Drop every notice (connection teardown, tests). */
/** Take *key*'s notice away: what it said is now said where it happened. */
export function dismissKey(key: string): void {
	for (const n of [...toasts, ...banners]) if (n.key === key) dismiss(n.id);
}

export function clearNotifications(): void {
	for (const timer of toastTimers.values()) clearTimeout(timer);
	toastTimers.clear();
	toasts.length = 0;
	banners.length = 0;
}

function startToastTimer(id: number): void {
	const prior = toastTimers.get(id);
	if (prior !== undefined) clearTimeout(prior);
	toastTimers.set(
		id,
		setTimeout(() => {
			toastTimers.delete(id);
			dismiss(id);
		}, TOAST_TIMEOUT_MS),
	);
}

/**
 * Reduce one daemon event into notices. Purely event-driven — invalid or
 * irrelevant events are ignored, and a user-initiated result (a cancelled
 * turn) never raises anything.
 */
/** Chats this window has already told about unreadable history (ERR2B-05). */
const unreadableTold = new Set<string>();
/** Whether this window has named config.yaml's unknown keys yet (UPGRADE-02). */
let unknownKeysTold = false;
let putBackTold = false;

export function notifyEvent(event: DaemonEventUnion): void {
	recentEvents.push({ type: event.type, seq: "seq" in event ? event.seq : null });
	if (recentEvents.length > MAX_RECENT_EVENTS) recentEvents.shift();

	switch (event.type) {
		case "turn_complete":
			if (!event.failed) {
				// TD-5233: a turn that answered means "ran out of room to answer"
				// no longer holds. This also keeps a replayed history (a chat
				// switch, a launch) from leaving it up after a later turn answered.
				for (const n of [...banners]) if (n.key === "turn:output_cap_thinking") dismiss(n.id);
				break;
			}
			// TD-5530: the chat shows a card with the reason and its fix. A second
			// message about it would only name the way through Settings.
			if (!event.failure) {
				const engine = event.session_id === session.sessionId ? session.engine : null;
				const spec = turnFailureCopy(event.error_code, engine);
				if (spec !== null) notify(`turn:${event.error_code}`, spec);
			}
			break;
		case "session_state": {
			const spec = sessionStateCopy(event.state, event.reason ?? null);
			if (event.state === "paused" && spec !== null) {
				notify(`paused:${spec.title}`, spec);
			} else if (event.state === "failed") {
				notify("failed", spec ?? { severity: "banner", title: "Session failed", body: "The session ended unexpectedly." });
			} else if (event.state === "interrupted" && spec !== null) {
				notify("interrupted", spec);
			} else if (event.state === "running") {
				// Resume clears the blockers — reaching running again is the fix.
				for (const n of [...banners]) {
					if (n.key.startsWith("paused:") || n.key.startsWith("turn:")) dismiss(n.id);
				}
			}
			break;
		}
		// TD-705 / TD-2104: checkpointing or memory versioning degraded for
		// this workspace. The daemon sends each code once per session; before
		// this case the event passed the client gate and died at the sink, so
		// a user with a non-git workspace was never told undo was off.
		case "checkpoint_notice":
			// TD-5585: what holds for the whole chat is a line in it instead.
			if (staysInChat(event)) break;
			notify(`checkpoint:${event.code}`, checkpointNoticeCopy(event.code, event.message));
			break;
		case "agent_browser_first_use":
			notify("agent-browser", agentBrowserNotice(event.name));
			break;
		case "event_unreadable":
			// ERR2B-05: once per chat in this window, however many lines were
			// unreadable and however often the chat is replayed.
			if (!unreadableTold.has(event.session_id)) {
				unreadableTold.add(event.session_id);
				notify(`unreadable:${event.session_id}`, eventUnreadableNotice(event.kind));
			}
			break;
		case "setup_state": {
			// SETMODEL-04: config.yaml did not load at start. Standing until it does.
			const shown = banners.find((n) => n.key === "config:broken");
			if (event.config_error) {
				notify("config:broken", configBrokenNotice(event.config_running_on ?? "defaults"));
			} else if (shown) {
				dismiss(shown.id);
			}
			// TD-5542: said once per window; nothing is asked of the person.
			if (!putBackTold && event.config_put_back) {
				putBackTold = true;
				notify("config:put_back", configPutBackNotice());
			}
			// UPGRADE-02: once per window, so a typo in config.yaml is never silent.
			if (!unknownKeysTold && event.config_unknown_keys && event.config_unknown_keys.length > 0) {
				unknownKeysTold = true;
				notify("config:unknown_keys", unknownConfigKeysNotice(event.config_unknown_keys));
			}
			// UPGRADE-02: standing for as long as this version runs on the folder.
			if (event.data_written_by) notify("data:newer", newerDataNotice(event.data_written_by));
			// TD-5399: each section a newer version's setting closed, standing;
			// one no longer closed goes.
			const closed = event.config_fail_closed ?? [];
			for (const [n, effect] of closed.entries()) notify(`config:closed:${n}`, failClosedNotice(effect));
			for (const old of banners.filter((b) => b.key.startsWith("config:closed:"))) {
				if (Number(old.key.slice("config:closed:".length)) >= closed.length) dismiss(old.id);
			}
			// TD-5419: a policy file that cannot be read stands until it can;
			// an ignored one is Doctor's to explain, so it raises nothing.
			const policy = managedBrokenNotice(event.managed);
			const policyShown = banners.find((n) => n.key === "policy:broken");
			if (policy !== null) notify("policy:broken", policy);
			else if (policyShown) dismiss(policyShown.id);
			break;
		}
		case "store_recovered":
			// ERR2B-04: once per store and file, kept until dismissed.
			notify(`store:${event.store}:${event.kept_as}`, storeRecoveredNotice(event));
			break;
		case "phone_change":
			// TD-5279: a paired phone changed this computer. One banner per
			// change, kept until dismissed: nobody may be watching when it lands.
			notify(`phone:${event.device_name}:${event.summary}`, phoneChangeNotice(event));
			break;
		case "phone_permission_lapsed":
			// TD-5302: a timed grant ran out. Phones lost it at that moment.
			notify(`phone-lapse:${event.capability}:${event.expired_at}`, phoneLapseNotice(event));
			break;
		case "error":
			// A form already showed it, in words for that flow (TD-5015).
			if (claimedInline(event)) break;
			// TD-5015: another computer's error (tagged `machine`, its message
			// already "On <name>: …") gets a plain toast. The code-specific
			// copy below names this computer's keychain, sessions and wizard.
			if (event.machine) {
				notify(`machine:${event.machine}:${event.code}`, machineErrorCopy(event.message));
				break;
			}
			notify(`daemon:${event.code}`, daemonErrorCopy(event.code, event.message));
			break;
	}
}

// ── Diagnostics ──────────────────────────────────────────────────────────

/**
 * Connection slice of the diagnostics report, passed in by the caller
 * (components read it live from connection-status). Keeps this module
 * one-directional: stores get fed, they never reach back into the
 * connection layer.
 */
export interface ConnectionSnapshot {
	ws: string;
	daemonState: string;
	daemonRestart: number;
}

/**
 * Redacted diagnostics snapshot: states, versions, cost totals, live
 * notifications, recent event types+seqs. Deliberately excludes workspace
 * paths, message content, and tool arguments; the wire-derived text it does
 * include (session reason, notification bodies) passes through redact() so
 * the report stays safe to paste anywhere (TD-1008).
 */
export function buildDiagnostics(conn: ConnectionSnapshot): string {
	const lines = [
		"## tst-desk diagnostics",
		`app: ui ${pkg.version}, protocol ${hub.protocol ?? "unknown"}`,
		`connection: ws ${conn.ws}, daemon ${conn.daemonState}${conn.daemonRestart > 0 ? ` (restarted ${conn.daemonRestart}x)` : ""}`,
		`session: ${session.state}${session.reason ? ` (${redact(session.reason)})` : ""}, tier ${session.tier}${session.tierOverride ? ` [pinned: ${session.tierOverride}]` : ""}`,
		`cost: turn $${session.cost.turn.toFixed(4)}, session $${session.cost.session.toFixed(4)}, total $${session.cost.total.toFixed(4)}`,
	];
	for (const n of [...banners, ...toasts]) {
		lines.push(`notification [${n.severity}] ${n.title}${n.code === undefined ? "" : ` (${redact(n.code)})`}: ${redact(n.body)}`);
	}
	if (recentEvents.length > 0) {
		lines.push(`recent events (${recentEvents.length}): ${recentEvents.map((e) => (e.seq !== null ? `${e.type}#${e.seq}` : e.type)).join(", ")}`);
	}
	return lines.join("\n");
}

/**
 * Write the diagnostics report to the clipboard. Returns false when the
 * clipboard is unavailable so the caller can fall back to showing the text.
 */
export async function copyDiagnostics(
	conn: ConnectionSnapshot,
	clip?: { writeText(text: string): Promise<void> },
): Promise<boolean> {
	const target = clip ?? (typeof navigator !== "undefined" ? navigator.clipboard : undefined);
	if (target === undefined) return false;
	try {
		await target.writeText(buildDiagnostics(conn));
		return true;
	} catch {
		return false;
	}
}
