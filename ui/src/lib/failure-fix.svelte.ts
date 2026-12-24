// The buttons on a failed turn's card (TD-5530).
//
// Each one leads to the message being answered without another press: a new
// key is stored, a model is picked or the first one is added, and then the
// waiting message goes out by itself. "Waiting" means the chat still ends on
// that failed turn: once anything else happened there, nothing is sent.

import { untrack } from "svelte";
import { openFailure } from "./chat-failure";
import { chat, retryLastUserMessage } from "./chat-store.svelte.js";
import { onDaemonEvent, sendToDaemon } from "./connection-status.svelte.js";
import { claimInline } from "./inline-errors";
import { openModelPicker } from "./model-picker-open.svelte.js";
import { onboarding, openAddModel } from "./onboarding.svelte.js";
import { carryToNew, pendingNewAnchor } from "./pending-new-session";
import type { DaemonEventUnion, Error as ErrorEvent } from "./protocol";
import { session, switchModel } from "./session-status.svelte.js";
import { settings } from "./settings.svelte.js";

/** `key`: the key is being stored. `picking`: the picker is open.
 *  `switching`: the picked model is on its way. `adding`: the "Add a model"
 *  steps are open. */
type FixStep = "key" | "picking" | "switching" | "adding";

export const fix = $state({
	/** The chat being fixed, or null when no fix is under way. */
	sessionId: null as string | null,
	step: null as FixStep | null,
	/** Why the key was not stored, shown on the card. */
	error: "",
});

/** The model the chat, and new chats, had when the fix began. */
let before = { chat: "", active: "" };

function begin(step: FixStep): void {
	fix.sessionId = chat.sessionId;
	fix.step = step;
	fix.error = "";
	before = { chat: session.preset, active: settings.activePreset ?? "" };
}

function end(error = ""): void {
	fix.sessionId = null;
	fix.step = null;
	fix.error = error;
}

/** Ask for the answer again. A computer without `retry_turn` gets the
 *  message once more instead. */
export function tryAgain(): void {
	const failure = openFailure(chat.messages);
	end();
	if (failure === null || chat.sessionId === null) return;
	if (failure.again) sendToDaemon({ type: "retry_turn", session_id: chat.sessionId });
	else retryLastUserMessage();
}

/** Store *apiKey* under the name the failed call used, then try again. */
export function saveKey(apiKey: string, credential: string): void {
	const key = apiKey.trim();
	if (key === "") return;
	begin("key");
	const sent = sendToDaemon({
		type: "set_api_key",
		api_key: key,
		...(credential !== "" ? { credential } : {}),
	});
	if (!sent) end("Not saved: TST Desk is reconnecting. Try again in a moment.");
}

export function useAnotherModel(): void {
	begin("picking");
	openModelPicker(picked);
}

function picked(any: boolean): void {
	if (fix.step !== "picking") return;
	// "Add a model" in the picker opened its steps instead.
	if (onboarding.open) fix.step = "adding";
	else if (!any) end();
	else if (pendingNewAnchor() !== null && pendingNewAnchor() === fix.sessionId) {
		// The model runs on another engine, which needs a chat of its own.
		const message = chat.messages.findLast((m) => m.role === "user");
		if (message !== undefined) {
			carryToNew({ text: message.text, send: message.attachments === undefined });
		}
		end();
	} else fix.step = "switching";
}

export function addFirstModel(): void {
	openAddModel();
	begin("adding");
}

function onEvent(event: DaemonEventUnion): void {
	if (fix.step === null) return;
	if (fix.sessionId !== chat.sessionId || openFailure(chat.messages) === null) {
		end();
		return;
	}
	if (event.type === "setup_state") {
		if (fix.step === "key") tryAgain();
		else if (fix.step === "adding" && event.active_preset && event.active_preset !== before.active) {
			// The new model is for new chats; this one moves to it too.
			fix.step = "switching";
			switchModel(event.active_preset, { onlyThisChat: true });
		}
	} else if (event.type === "tier_state" && event.session_id === fix.sessionId) {
		if (fix.step === "switching" && event.preset !== before.chat) tryAgain();
	} else if (event.type === "error" && !event.machine) onError(event);
}

function onError(event: ErrorEvent): void {
	if (event.in_reply_to && event.in_reply_to !== "set_api_key" && event.in_reply_to !== "switch_preset") return;
	if (event.session_id && event.session_id !== fix.sessionId) return;
	if (fix.step === "key") {
		claimInline(event);
		end(event.message);
	} else if (fix.step === "switching") end();
}

let started = false;

/** Follow the fix under way. Returns the stop. */
export function startFailureFix(): () => void {
	if (started) return () => {};
	started = true;
	const off = onDaemonEvent(onEvent);
	// The "Add a model" steps closed without one: nothing to wait for.
	const stopWatching = $effect.root(() => {
		$effect(() => {
			if (onboarding.open) return;
			untrack(() => {
				if (fix.step === "adding") end();
			});
		});
	});
	return () => {
		started = false;
		off();
		stopWatching();
		end();
	};
}
