// Settings → About → "Save a support bundle…" (TD-5425).
//
// The daemon builds the bundle first and answers with what it holds; the
// window shows that list, and only the person's Save writes the zip (the
// same one, named by its plan id) to the daemon's exports folder. Both
// verbs are loopback-only: a window attached from elsewhere is told to use
// the computer itself.

import { onConnectionState, sendToDaemon } from "./connection-status.svelte.js";
import type { DaemonEventUnion, SupportBundlePlan, SupportBundleSaved } from "./protocol";

export const COMPUTER_ONLY = "A support bundle can be saved only on the computer itself.";
export const NOT_CURRENT = "This bundle list is no longer current, so it can't be saved. Show it again.";
export const CONNECTION_DROPPED = "The connection to the daemon dropped. Try again.";

export const supportBundle = $state<{
	planning: boolean;
	plan: SupportBundlePlan | null;
	saving: boolean;
	saved: SupportBundleSaved | null;
	error: string | null;
}>({ planning: false, plan: null, saving: false, saved: null, error: null });

/** True when *event* is a refusal that this panel now shows. */
export function reduceSupportBundle(event: DaemonEventUnion): boolean {
	if (event.type === "support_bundle_plan") {
		if (!supportBundle.planning) return false;
		supportBundle.planning = false;
		supportBundle.plan = event;
		return false;
	}
	if (event.type === "support_bundle_saved") {
		supportBundle.saving = false;
		supportBundle.plan = null;
		supportBundle.saved = event;
		return false;
	}
	if (event.type !== "error" || event.machine) return false;
	if (event.in_reply_to !== "plan_support_bundle" && event.in_reply_to !== "save_support_bundle") return false;
	supportBundle.planning = false;
	supportBundle.saving = false;
	if (event.code === "support_bundle_not_planned") {
		// The daemon holds another list now, or none (a newer list, a restart): this one cannot be saved.
		supportBundle.plan = null;
		supportBundle.error = NOT_CURRENT;
	} else supportBundle.error = event.code === "loopback_only" ? COMPUTER_ONLY : event.message;
	return true;
}

/** A request lost with the connection is never answered: nothing may stay waiting on it. */
export function supportBundleConnection(state: string): void {
	if (state === "connected") return;
	if (!supportBundle.planning && !supportBundle.saving) return;
	supportBundle.planning = false;
	supportBundle.saving = false;
	supportBundle.error = CONNECTION_DROPPED;
}

let started = false;

/** Follow the connection once, for as long as the window runs. Unsubscribe for tests. */
export function startSupportBundle(): () => void {
	if (started) return () => {};
	started = true;
	const off = onConnectionState(supportBundleConnection);
	return () => {
		started = false;
		off();
	};
}

/** Ask what the bundle will hold: Doctor runs, then the list comes back. */
export function planSupportBundle(): void {
	if (supportBundle.planning || supportBundle.saving) return;
	supportBundle.plan = null;
	supportBundle.saved = null;
	supportBundle.error = null;
	supportBundle.planning = sendToDaemon({ type: "plan_support_bundle" });
	if (!supportBundle.planning) supportBundle.error = "No connection to the daemon.";
}

/** The person read the list: save exactly that bundle. */
export function saveSupportBundle(): void {
	const plan = supportBundle.plan;
	if (plan === null || supportBundle.saving) return;
	supportBundle.error = null;
	supportBundle.saving = sendToDaemon({ type: "save_support_bundle", plan_id: plan.plan_id });
	if (!supportBundle.saving) supportBundle.error = "No connection to the daemon.";
}

/** Put the list away without saving. */
export function cancelSupportBundle(): void {
	if (supportBundle.saving) return;
	supportBundle.plan = null;
}

export function resetSupportBundle(): void {
	supportBundle.planning = false;
	supportBundle.plan = null;
	supportBundle.saving = false;
	supportBundle.saved = null;
	supportBundle.error = null;
}
