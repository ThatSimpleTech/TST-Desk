// Task lists per session (TD-5122), from the daemon's `task_list` events,
// and the plan the person approved to end plan mode (TD-5123), from its
// `plan_pinned` events.
//
// Keyed by session so switching chats shows each one's own list, and a
// bridged session's list (another computer's, forwarded by the hub) shows
// like a local one: it is only display. The newest event is the list, and
// the newest `plan_pinned` is the pinned plan.

import { onEvent } from "./connection-status.svelte.js";
import { onePane } from "./layout-mode";
import type { DaemonEventUnion, TaskListItem, WorkGoal } from "./protocol";
import { showRightPane } from "./right-pane.svelte.js";
import { session } from "./session-status.svelte.js";

export const taskLists = $state({ bySession: {} as Record<string, TaskListItem[]> });
export const pinnedPlans = $state({ bySession: {} as Record<string, string> });
/** The goal heading each session's list (TD-5466), from its newest `task_list`. */
export const workGoals = $state({ bySession: {} as Record<string, WorkGoal | null> });

const NONE: readonly TaskListItem[] = [];

export function taskListFor(sessionId: string | null): readonly TaskListItem[] {
	if (sessionId === null) return NONE;
	return taskLists.bySession[sessionId] ?? NONE;
}

/** The goal heading this session's list, or null (TD-5466). */
export function workGoalFor(sessionId: string | null): WorkGoal | null {
	if (sessionId === null) return null;
	return workGoals.bySession[sessionId] ?? null;
}

/** The plan the person approved for this session, or "" (TD-5123). */
export function pinnedPlanFor(sessionId: string | null): string {
	if (sessionId === null) return "";
	return pinnedPlans.bySession[sessionId] ?? "";
}

let started = false;

export function startTaskLists(): () => void {
	if (started) return () => {};
	started = true;
	const off = onEvent(reduce);
	return () => {
		started = false;
		off();
	};
}

export function resetTaskLists(): void {
	started = false;
	taskLists.bySession = {};
	pinnedPlans.bySession = {};
	workGoals.bySession = {};
}

function reduce(event: DaemonEventUnion): void {
	if (event.type === "plan_pinned") {
		pinnedPlans.bySession[event.session_id] = event.plan;
		return;
	}
	if (event.type !== "task_list") return;
	const hadList = (taskLists.bySession[event.session_id] ?? NONE).length > 0;
	const items = event.items ?? [];
	taskLists.bySession[event.session_id] = items;
	workGoals.bySession[event.session_id] = event.goal ?? null;
	// A new list opens the Plan pane, as Grok's plan does. Later updates
	// leave the pane where the user put it. On a phone the pane would take the
	// chat's place, so the strip above the message box says it alone (TD-5528).
	if (!hadList && items.length > 0 && event.session_id === session.sessionId && !onePane()) {
		showRightPane("plan");
	}
}
