// The native loop's task list (TD-5122): pure helpers the Plan pane and
// the chat's task strip share. The daemon sends the whole list each time;
// nothing here infers an item it was not given.

import type { TaskListItem, TaskStatus } from "./protocol";

const STATUS_LABELS: Record<TaskStatus, string> = {
	pending: "Pending",
	in_progress: "In progress",
	done: "Done",
	blocked: "Blocked",
};

export function statusLabel(status: TaskStatus): string {
	return STATUS_LABELS[status] ?? status;
}

/** "2 of 5 done", "All 3 done", or "4 of 5 done, 1 blocked" (TD-5459). */
export function progressLabel(items: readonly TaskListItem[]): string {
	const done = items.filter((item) => item.status === "done").length;
	const blocked = items.filter((item) => item.status === "blocked").length;
	if (done === items.length) return `All ${done} done`;
	const text = `${done} of ${items.length} done`;
	return blocked > 0 ? `${text}, ${blocked} blocked` : text;
}

/** The item the strip names: the one in progress, else the next pending. */
export function currentTask(items: readonly TaskListItem[]): TaskListItem | null {
	return (
		items.find((item) => item.status === "in_progress") ??
		items.find((item) => item.status === "pending") ??
		null
	);
}

/** The chat strip shows while something is left to do, and while a turn
 *  works on the list: the review of a finished one included (TD-5522). At
 *  rest a finished list stays in the Plan pane only, so it does not sit
 *  above the composer. */
export function showTaskStrip(items: readonly TaskListItem[], live = false): boolean {
	if (live && items.length > 0) return true;
	return items.some((item) => item.status === "pending" || item.status === "in_progress");
}
