// UPGRADE-02 (TD-5399): carry on with a data folder a newer TST Desk wrote,
// after a full backup. The daemon checks the room, copies, verifies the copy
// and only then stamps the folder; this store shows each step's answer.

import { sendToDaemon } from "./connection-status.svelte.js";
import type { DaemonEventUnion, DataBackupDone, DataBackupPlan } from "./protocol";

export const dataBackup = $state<{
	writtenBy: string | null;
	plan: DataBackupPlan | null;
	busy: boolean;
	result: DataBackupDone | null;
	error: string | null;
}>({ writtenBy: null, plan: null, busy: false, result: null, error: null });

/** True when *event* is a refusal that this panel now shows. */
export function reduceDataBackup(event: DaemonEventUnion): boolean {
	if (event.type === "setup_state") dataBackup.writtenBy = event.data_written_by ?? null;
	if (event.type === "data_backup_plan") dataBackup.plan = event;
	if (event.type === "data_backup_done") {
		dataBackup.result = event;
		dataBackup.busy = false;
	}
	if (
		event.type === "error" &&
		(event.in_reply_to === "plan_data_backup" || event.in_reply_to === "continue_with_backup")
	) {
		dataBackup.busy = false;
		dataBackup.error = event.message;
		return true;
	}
	return false;
}

/** Ask what the backup would take: where, how big, how much room. */
export function planBackup(): void {
	dataBackup.result = null;
	dataBackup.error = null;
	sendToDaemon({ type: "plan_data_backup" });
}

/** The person confirmed the size shown: copy, verify, then carry on. */
export function confirmBackup(): void {
	if (dataBackup.plan === null || !dataBackup.plan.enough_space) return;
	dataBackup.busy = sendToDaemon({ type: "continue_with_backup" });
}

export function resetDataBackup(): void {
	dataBackup.writtenBy = null;
	dataBackup.plan = null;
	dataBackup.busy = false;
	dataBackup.result = null;
	dataBackup.error = null;
}

/** Bytes as a person reads them. */
export function formatBytes(n: number): string {
	const units = ["bytes", "KB", "MB", "GB", "TB"];
	let value = n;
	let unit = 0;
	while (value >= 1024 && unit < units.length - 1) {
		value /= 1024;
		unit += 1;
	}
	return unit === 0 ? `${n} bytes` : `${value.toFixed(1)} ${units[unit]}`;
}
