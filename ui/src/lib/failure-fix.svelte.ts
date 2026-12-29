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
import { carryToNew, newChatPending, pendingNewAnchor } from "./pending-new-session";
import type { DaemonEventUnion, Error as ErrorEvent } from "./protocol";
import { newSession } from "./sessions.svelte.js";
import { session, switchModel, useForNewChats } from "./session-status.svelte.js";
import { setEngine, settings } from "./settings.svelte.js";

/** `key`: the key is being stored. `picking`: the picker is open.
 *  `switching`: the picked model is on its way. `adding`: the "Add a model"
 *  steps are open. `engine`: the built-in engine is being set for new chats. */
type FixStep = "key" | "picking" | "switching" | "adding" | "engine";

export const fix = $state({
	/** The chat being fixed, or the one `error` is about; else null. */
	sessionId: null as string | null,
	step: null as FixStep | null,
	/** Why the last button did not lead to an answer, shown on the card. */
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
	fix.sessionId = error === "" ? null : chat.sessionId;
	fix.step = null;
	fix.error = error;
}

/** Ask for the answer again. A computer without `retry_turn`, and Grok, which
 *  keeps its own copy of the chat, get the message once more instead. */
export function tryAgain(): void {
	const failure = openFailure(chat.messages);
	end();
	if (failure === null || chat.sessionId === null) return;
	if (failure.again && session.engine !== "grok") sendToDaemon({ type: "retry_turn", session_id: chat.sessionId });
	else if (!retryLastUserMessage() && waiting()?.attachments !== undefined) end(FILES_NOT_KEPT);
}

const FILES_NOT_KEPT =
	"This message had files with it, and the window does not keep them. Write it again and attach the files.";
const STILL_OPENING = "Another new chat is still opening. Try this again once it is there.";

/** The message the failed turn was to answer. */
function waiting(): (typeof chat.messages)[number] | undefined {
	return chat.messages.findLast((m) => m.role === "user");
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
	if (!sent) end(); // the window has said so (unsent.ts)
}

/** The Grok program is gone (TD-5536): new chats start on the built-in engine
 *  again, and the message goes to one, because a chat keeps its engine. */
export function useBuiltInEngine(): void {
	begin("engine");
	if (settings.engine !== "grok") openOnBuiltIn();
	else if (!setEngine("native")) end();
}

function openOnBuiltIn(): void {
	const own = (name: string): boolean => settings.presetEngines[name] !== "grok";
	const active = settings.activePreset;
	const model = active !== null && own(active) ? active : settings.presets.find(own);
	if (model === undefined) {
		addFirstModel();
		return;
	}
	// New chats would go on meeting the missing program otherwise.
	if (model !== active) useForNewChats(model);
	sendInNewChat(model);
}

function sendInNewChat(model: string): void {
	const opening = newChatPending();
	if (newSession(model)) carryMessage();
	// The other ways it fails have words of their own in the window.
	end(opening ? STILL_OPENING : "");
}

/** The waiting message goes along to the chat being opened. */
function carryMessage(): void {
	const message = waiting();
	if (message === undefined) return;
	carryToNew({ text: message.text, send: message.attachments === undefined });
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
		carryMessage();
		end();
	} else fix.step = "switching";
}

export function addFirstModel(): void {
	openAddModel();
	begin("adding");
}

/** This engine names the message an answer belongs to (TD-5537). */
let names = false;

function onEvent(event: DaemonEventUnion): void {
	if (event.type === "setup_state") names = event.in_reply_to !== undefined;
	if (fix.step === null) {
		// Why the last fix failed says nothing about the next message.
		if (event.type === "user_turn" && event.session_id === fix.sessionId) end();
		return;
	}
	if (fix.sessionId !== chat.sessionId || openFailure(chat.messages) === null) {
		end();
		return;
	}
	if (event.type === "setup_state") {
		// Pushed for another change too: only the key's own answer says it is stored.
		if (fix.step === "key") {
			if (!names || event.in_reply_to === "set_api_key") tryAgain();
		} else if (fix.step === "engine") {
			if (event.engine === "native") openOnBuiltIn();
		} else if (fix.step === "adding" && event.active_preset && event.active_preset !== before.active) {
			// The new model is for new chats; this one moves to it too, unless it
			// runs on Grok, which a chat keeps.
			if (session.engine === "grok") sendInNewChat(event.active_preset);
			else {
				fix.step = "switching";
				switchModel(event.active_preset, { onlyThisChat: true });
			}
		}
	} else if (event.type === "tier_state" && event.session_id === fix.sessionId) {
		if (fix.step === "switching" && event.preset !== before.chat) tryAgain();
	} else if (event.type === "error" && !event.machine) onError(event);
}

/** What the steps above send: an error that answers anything else is not theirs. */
const FIX_VERBS: ReadonlySet<string> = new Set(["set_api_key", "set_engine", "switch_preset"]);

function onError(event: ErrorEvent): void {
	if (event.in_reply_to ? !FIX_VERBS.has(event.in_reply_to) : names) return;
	if (event.session_id && event.session_id !== fix.sessionId) return;
	if (fix.step === "key" || fix.step === "engine") {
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
		names = false;
		off();
		stopWatching();
		end();
	};
}
