// The native loop's task list (TD-5122): pure helpers the Plan pane and
// the chat's task strip share. The daemon sends the whole list each time;
// nothing here infers an item it was not given.

import type { TaskListItem, TaskStatus } from "./protocol";

const STATUS_LABELS: Record<TaskStatus, string> = {
	pending: "Pending",
	in_progress: "In progress",
	done: "Done",
	blocked: "Blocked",
	dropped: "Dropped",
};

export function statusLabel(status: TaskStatus): string {
	return STATUS_LABELS[status] ?? status;
}

/** The step's word on the list (TD-5607): a blocked one says who it waits for,
 *  and nothing is "in progress" once the job has *ended*. */
export function itemWord(item: TaskListItem, ended = false): string {
	if (item.ask) return "Needs you";
	if (item.waits_for) return "Waiting";
	if (ended && (item.status === "in_progress" || item.status === "pending")) return "Not done";
	return statusLabel(item.status);
}

/** "2 of 5 done", "All 3 done", or "1 of 5 done, 2 need you, 1 blocked, 1 dropped"
 *  (TD-5459, TD-5607). */
export function progressLabel(items: readonly TaskListItem[]): string {
	const count = (status: TaskStatus): number =>
		items.filter((item) => item.status === status).length;
	const done = count("done");
	if (done === items.length) return `All ${done} done`;
	const asks = items.filter((item) => item.ask).length;
	const waits = items.filter((item) => !item.ask && item.waits_for).length;
	const blocked = count("blocked") - asks - waits;
	const dropped = count("dropped");
	return [
		`${done} of ${items.length} done`,
		...(asks > 0 ? [`${asks} ${asks === 1 ? "needs" : "need"} you`] : []),
		...(waits > 0 ? [`${waits} waiting`] : []),
		...(blocked > 0 ? [`${blocked} blocked`] : []),
		...(dropped > 0 ? [`${dropped} dropped`] : []),
	].join(", ");
}

/** "4 of 24": how far along, where the line has no room for more. What is
 *  blocked or dropped stands in `progressLabel`. */
export function progressCount(items: readonly TaskListItem[]): string {
	return `${items.filter((item) => item.status === "done").length} of ${items.length}`;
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
 *  above the composer, nor does any list once the job has *ended* (TD-5607):
 *  the reply above says what is left. */
export function showTaskStrip(items: readonly TaskListItem[], live = false, ended = false): boolean {
	if (live && items.length > 0) return true;
	return !ended && items.some((item) => item.status === "pending" || item.status === "in_progress");
}
