// Error → user-facing copy (TD-1008).
//
// Pure mapping, no Svelte: every failure the daemon can surface carries a
// typed cause (turn_complete.error_code, a paused-session reason prefix, or
// an error event's code) and resolves here to tailored copy that names the
// fix. The notification store (notifications.svelte.ts) owns the state; this
// module only decides what a failure says and whether it is a transient
// toast or a blocking banner. Keeping it plain TS keeps the copy reviewable
// and unit-testable without a DOM.
//
// Copy rules:
//   - actionable: every body says what to do, never a raw traceback
//   - banner when the user must act before work continues (missing/invalid
//     key, permission, cap hit, session failed)
//   - toast when the failure is transient or the next action may succeed
//     (rate limit, provider 5xx). context_length_exceeded stays a toast:
//     the next message compacts. context_overflow is a banner — the loop
//     already retried once and this tier's window still does not fit.

import type { StoreRecovered } from "./protocol";

export type NoticeSeverity = "toast" | "banner";

export interface NoticeSpec {
	severity: NoticeSeverity;
	title: string;
	body: string;
	/** The engine's code for a failure that has no words of its own here, for
	 *  support: small, at the end (TD-5611). */
	code?: string;
}

// ── Checkpoint / memory degradation notices (TD-705, TD-2104) ────────────

/** Title per notice code. The body is the daemon's own message. */
const CHECKPOINT_NOTICE_TITLES: Record<string, string> = {
	no_git: "Checkpoints are off",
	undo_copying: "Keeping a copy first",
	dirty_baseline: "Checkpoints skip your own changes",
	rebase_in_progress: "Checkpoints paused",
	git_error: "Checkpoint failed",
	memory_no_git: "Memory edits are not versioned",
};

/**
 * Copy for a one-time checkpoint or memory degradation notice.
 *
 * The body is the daemon's message verbatim: it already names the
 * workspace condition and what it means for the session, it is the side
 * that knows which of the two rails raised it, and restating it here is
 * two copies of the same sentence drifting apart in two languages.
 *
 * A toast, not a banner: none of these stop work — checkpoints degrade,
 * the turn still runs. The daemon sends each code at most once per
 * session and the store keys them per code, so they neither stack nor
 * repeat. An unrecognised code still says something, because a code the
 * daemon added before this table did is exactly how a notice goes silent.
 */
export function checkpointNoticeCopy(code: string, message: string): NoticeSpec {
	return {
		severity: "toast",
		title: CHECKPOINT_NOTICE_TITLES[code] ?? "Checkpoint notice",
		body: message,
	};
}

/** The one line at the agent's first page in the person's own browser (TD-5591). It stays until
 *  it is dismissed: it is said once on this computer, and nobody may be watching. */
export function agentBrowserNotice(name: string): NoticeSpec {
	return {
		severity: "banner",
		title: "The agent uses a browser of yours",
		body: `It opens pages in ${name || "your browser"}, out of sight and with an empty profile, and acts there without asking. computer_use.browser_asks in config.yaml makes it ask.`,
	};
}

// ── Turn failures (turn_complete.failed + error_code) ────────────────────

const TURN_ERROR_COPY: Record<string, NoticeSpec> = {
	// TD-5507: the saved key has a character no HTTP header takes, so nothing
	// was sent. The chat's own line names the character's position.
	invalid_api_key: {
		severity: "banner",
		title: "This key isn't valid",
		body: "The saved API key has a character that can't be sent to a server. Copy the key again and save it in Settings → API keys.",
	},
	// TD-5507: the chat's loop raised. The failed session's own banner follows
	// and says why, so the window shows that one only (turnFailureCopy).
	loop_crashed: {
		severity: "banner",
		title: "Session failed",
		body: "The session ended unexpectedly. Copy diagnostics and report it if this repeats.",
	},
	missing_api_key: {
		severity: "banner",
		title: "No API key stored",
		body: "Add an API key in Settings → API keys, then resend.",
	},
	// TD-5536: neither of these two is a missing key, so adding one can't help.
	managed_by_policy: {
		severity: "banner",
		title: "Your organisation does not allow this model",
		body: "Pick another model, then resend.",
	},
	keychain_locked: {
		severity: "banner",
		title: "The key store is locked",
		body: "The key for this model can't be read until it is unlocked. Unlock it, then resend.",
	},
	grok_not_found: {
		severity: "banner",
		title: "Grok Build is not on this computer",
		body: "Install it, or choose the built-in engine in Settings → Engine, then resend.",
	},
	// TD-1805: a local tier may leave its model tag to the endpoint, so a
	// failure here is "no model server ready", never a bad key. A banner
	// because nothing works until the user acts. The endpoint itself isn't
	// on this event, so the copy points at diagnostics, which prints it.
	model_unresolved: {
		severity: "banner",
		title: "No local model available",
		body: "The local model server didn't return a model. Start it and resend, or pick another model. Check diagnostics in Settings → About for details.",
	},
	auth_failed: {
		severity: "banner",
		title: "API key rejected",
		body: "The provider rejected the stored key (401). Update it in Settings → API keys and check the server address there.",
	},
	// The daemon re-read the keychain and the key was unchanged (TD-4840).
	// The chat message names the credential and host; this banner is the
	// part that stays on screen until the user fixes the key.
	api_key_rejected: {
		severity: "banner",
		title: "API key rejected",
		body: "The provider rejected the stored API key. Update it in Settings → API keys, then resend.",
	},
	// A banner, not a toast: the key is valid and the request well-formed, but
	// nothing will succeed until the account is topped up, so this blocks work
	// exactly the way a missing key does.
	insufficient_credits: {
		severity: "banner",
		title: "Out of provider credits",
		body: "The provider refused the request for lack of credit. Top up your account and resend.",
	},
	forbidden: {
		severity: "banner",
		title: "Access denied",
		// ERR2A-02: a 403 is not a key rejection (that is 401). The provider's
		// own reason (region, model access, a proxy's page) is in the chat.
		body: "The provider refused access (403). Check the chat message for details.",
	},
	// ERR2A-06: a Retry-After longer than TST Desk waits out (max_delay).
	// The chat says how long and until when.
	asked_to_wait: {
		severity: "toast",
		title: "Provider asked to wait",
		body: "Rate-limited with a long wait. Try again later or switch models.",
	},
	rate_limited: {
		severity: "toast",
		title: "Rate limited",
		body: "The provider is throttling requests (429). Wait a moment and resend.",
	},
	context_length_exceeded: {
		severity: "toast",
		title: "Context window exceeded",
		body: "The request was too large. Send again to compact context, switch models, or start a new chat.",
	},
	// The loop already retried once and elided. Another send on this tier
	// hits the same window, so this blocks until the user changes tier or
	// starts a fresh session.
	context_overflow: {
		severity: "banner",
		title: "Context window exceeded",
		body: "This turn exceeds the model's context window. Switch to a larger-context model or start a new chat.",
	},
	server_error: { severity: "toast", title: "Provider error", body: "The provider returned an internal error (500). Resend in a moment." },
	// TD-5142. The model server could not turn this conversation into a
	// prompt; the same messages fail the same way, so resending is no fix.
	template_error: {
		severity: "banner",
		title: "Model can't read this conversation",
		body: "The model's chat template rejected this conversation, so resending won't help. Start a fresh session or switch models.",
	},
	bad_gateway: { severity: "toast", title: "Provider unreachable", body: "Bad gateway from the provider (502). Resend in a moment." },
	service_unavailable: {
		severity: "toast",
		title: "Provider unavailable",
		body: "The provider is overloaded (503). Resend in a moment.",
	},
	gateway_timeout: { severity: "toast", title: "Provider timed out", body: "The provider gateway timed out (504). Resend in a moment." },
	bad_request: { severity: "toast", title: "Request rejected", body: "The provider rejected the request (400). If this repeats, copy diagnostics and report it." },
	// ERR2A-01: codes now come from the HTTP status, so every provider
	// failure has copy; the provider's own reason is in the chat.
	quota_exhausted: {
		severity: "banner",
		title: "Out of quota",
		body: "Account quota or balance exhausted. Add credit with your provider or switch models.",
	},
	overloaded: {
		severity: "toast",
		title: "Provider overloaded",
		body: "The provider is overloaded right now (529). TST Desk retried; resend in a moment.",
	},
	provider_unavailable: {
		severity: "toast",
		title: "Provider error",
		body: "The provider failed to answer (5xx). Resend in a moment; if it repeats, try another model.",
	},
	request_refused: {
		severity: "toast",
		title: "Request refused",
		body: "The provider refused the request. Its reason is in the chat. If this repeats, copy diagnostics and report it.",
	},
	not_found: { severity: "toast", title: "Model not found", body: "The provider does not serve this model (404). Pick another model." },
	// Transport/parse failures — live codes emitted by provider.py exception
	// paths (verify against _STATUS_CODE_MAP alone and you'd miss these).
	timeout: {
		severity: "toast",
		title: "Provider timed out",
		body: "The provider didn't answer in time. Resend to retry.",
	},
	connection_error: {
		severity: "toast",
		title: "Can't reach the provider",
		body: "The provider couldn't be reached — check the network, VPN, or firewall, then resend.",
	},
	request_error: {
		severity: "toast",
		title: "Request failed",
		body: "The provider request failed in transit. Resend; if it repeats, copy diagnostics and report it.",
	},
	parse_error: {
		severity: "toast",
		title: "Unreadable provider response",
		body: "The provider's response couldn't be parsed. If this repeats, copy diagnostics and report it — it usually means a provider-side change.",
	},
	// Distinct from stream_interrupted: nothing arrived at all, so there is no
	// partial answer to explain away. Naming the provider matters — the turn
	// used to surface as "the model finished without a reply", which blames
	// the model for output the provider never sent.
	already_started: {
		severity: "toast",
		title: "Grok is already running",
		body: "This session already has a Grok agent. Send another message, or start a new session.",
	},
	agent_exited: {
		severity: "toast",
		title: "Grok stopped",
		body: "The Grok CLI closed. Send another message to start it again.",
	},
	empty_stream: {
		severity: "toast",
		title: "Provider sent nothing",
		body: "The provider closed the stream without sending output. Resend to retry.",
	},
	stream_interrupted: {
		severity: "toast",
		title: "Response interrupted",
		body: "The provider's stream dropped mid-turn. Resend to retry the turn.",
	},
	// TD-5018: TST Desk stopped mid-turn and the daemon closed the turn when
	// it next started. A toast: Continue sits under the conversation
	// (TD-5019), and nothing else is blocked.
	interrupted_by_restart: {
		severity: "toast",
		title: "Turn cut off by a restart",
		body: "TST Desk restarted mid-reply. Click Continue to pick up where it left off.",
	},
	// TD-5106: the stream went quiet for stream_idle_timeout (or read_timeout).
	// Before any output it was already retried under provider_retry. After
	// output began the reply was withdrawn and asked for once more (TD-5159),
	// unless provider_retry.max_retries is 0.
	// TD-5124: the done-check still failed after its tries. The reply shows
	// what failed; the goal, if any, is still set.
	stop_check_failed: {
		severity: "toast",
		title: "Done-check still failing",
		body: "The done-check still failed after retries. Send a message to continue, or adjust stop_check in .tst/config.yaml.",
	},
	stream_stalled: {
		severity: "toast",
		title: "Provider went quiet",
		body: "The provider stopped responding (stream_idle_timeout). Resend to retry, or raise stream_idle_timeout in Settings → Configuration.",
	},
	// TD-5581: judged at the send by the model its server had then; the turn's
	// card says why. Resending needs the picture again.
	attachment_no_vision: {
		severity: "toast",
		title: "This model can't see pictures",
		body: "The picture was not sent. Switch to a model that takes images and attach it again.",
	},
	// TD-5233: a reasoning model spent the tier's whole max_output_tokens
	// thinking and wrote no answer, even after the daemon's one retry with a
	// larger limit. Resending hits the same limit, so a banner. The context
	// window is not the cause, so neither entry sends the user to a new chat.
	output_cap_thinking: {
		severity: "banner",
		title: "Model ran out of room to answer",
		body: "The model spent its whole output limit (max_output_tokens) thinking. Raise max_output_tokens in Settings → Configuration for future chats.",
	},
	// The reply ended empty before any limit: the next try may well answer.
	empty_completion: {
		severity: "toast",
		title: "No answer",
		body: "The model ended its turn without writing anything. Resend to try again; if it keeps happening, try another model.",
	},
};

// ── The card a failed turn ends in (TD-5530) ─────────────────────────────

/** What a card's button does: type a key on the card, pick another model,
 *  add the first one, ask the same model again, or send the message to a chat
 *  on the built-in engine. */
export type FailureFix = "key" | "model" | "add" | "retry" | "engine";

export interface FailureCardSpec {
	title: string;
	body: string;
	/** In order; the first is the one that fixes it. */
	fixes: FailureFix[];
}

const KEY_FIXES: FailureFix[] = ["key", "model", "retry"];
const RETRY_FIXES: FailureFix[] = ["retry", "model"];

const BUSY_PROVIDER: FailureCardSpec = {
	title: "The provider had a problem",
	body: "Nothing was lost. Try again in a moment, or use another model.",
	fixes: RETRY_FIXES,
};

const TOO_SLOW: FailureCardSpec = {
	title: "The provider took too long to answer",
	body: "Nothing was lost. Try again, or use another model.",
	fixes: RETRY_FIXES,
};

const GROK_MISSING: FailureCardSpec = {
	title: "Grok Build is not on this computer",
	body: "Nothing was lost. The built-in engine can answer in a new chat, or install Grok Build and try again.",
	fixes: ["engine", "retry"],
};

/** Codes whose fix the card can name. The rest show the engine's sentence. */
const FAILURE_CARDS: Record<string, FailureCardSpec> = {
	auth_failed: {
		title: "The provider refused your key",
		body: "Nothing was lost. Enter a new key and your message is sent again.",
		fixes: KEY_FIXES,
	},
	missing_api_key: {
		title: "There is no key for this model yet",
		body: "Nothing was lost. Enter the key and your message is sent.",
		fixes: KEY_FIXES,
	},
	invalid_api_key: {
		title: "The saved key can't be used",
		body: "It has a character that can't be sent to a server. Copy the key again, enter it here, and your message is sent.",
		fixes: KEY_FIXES,
	},
	managed_by_policy: {
		title: "Your organisation does not allow this model",
		body: "Nothing was lost. Pick another model and your message is sent.",
		fixes: ["model"],
	},
	// The engine's sentence says how to unlock it.
	keychain_locked: { title: "The key store is locked", body: "", fixes: RETRY_FIXES },
	grok_not_found: GROK_MISSING,
	not_found: {
		title: "The provider doesn't have this model",
		body: "Nothing was lost. Pick another model and your message is sent again.",
		fixes: ["model", "retry"],
	},
	model_unresolved: {
		title: "The model server has no model ready",
		body: "Nothing was lost. Start the model server and try again, or use another model.",
		fixes: RETRY_FIXES,
	},
	insufficient_credits: {
		title: "There is no credit left with the provider",
		body: "Nothing was lost. Use another model, or add credit with the provider and try again.",
		fixes: ["model", "retry"],
	},
	quota_exhausted: {
		title: "Your quota with the provider is used up",
		body: "Nothing was lost. Use another model, or raise the quota with the provider and try again.",
		fixes: ["model", "retry"],
	},
	connection_error: {
		title: "The model server doesn't answer",
		body: "Nothing was lost. Check that it is on, then try again, or use another model.",
		fixes: RETRY_FIXES,
	},
	timeout: TOO_SLOW,
	gateway_timeout: TOO_SLOW,
	stream_stalled: TOO_SLOW,
	server_error: BUSY_PROVIDER,
	bad_gateway: BUSY_PROVIDER,
	service_unavailable: BUSY_PROVIDER,
	provider_unavailable: BUSY_PROVIDER,
	overloaded: BUSY_PROVIDER,
	rate_limited: {
		title: "Too many requests to the provider",
		body: "Nothing was lost. Wait a moment and try again, or use another model.",
		fixes: RETRY_FIXES,
	},
	forbidden: { title: "The provider refused access", body: "", fixes: ["model", "retry"] },
	// The picture is out of the message, so nothing here can send it again.
	attachment_no_vision: { title: "This model can't see pictures", body: "", fixes: [] },
	template_error: { title: "This model can't read this conversation", body: "", fixes: ["model"] },
	context_overflow: { title: "This turn is too long for the model", body: "", fixes: ["model"] },
	context_length_exceeded: { title: "The conversation is too long for the model", body: "", fixes: RETRY_FIXES },
	output_cap_thinking: { title: "The model ran out of room to answer", body: "", fixes: ["model", "retry"] },
};
FAILURE_CARDS.api_key_rejected = FAILURE_CARDS.auth_failed;

/**
 * What the card says for a failed turn, and the buttons it has.
 *
 * *detail* is the engine's own sentence: the text for a code without copy of
 * its own. *hasModel* is false on a computer with no model yet, where adding
 * one is the only fix. *elsewhere* names the computer a chat on another one
 * runs on: its keys and models are set up over there. *host* is the server the
 * call went to, when the engine said.
 */
export function failureCard(
	code: string,
	detail: string,
	{ hasModel, elsewhere, host = "" }: { hasModel: boolean; elsewhere: string | null; host?: string },
): FailureCardSpec {
	if (!hasModel && elsewhere === null && code !== "grok_not_found") {
		return {
			title: "There is no model yet",
			body: "Nothing was lost. Add a model and your message is sent.",
			fixes: ["add"],
		};
	}
	const known = FAILURE_CARDS[code];
	if (known === undefined) {
		return { title: TURN_ERROR_COPY[code]?.title ?? "The turn failed", body: detail, fixes: RETRY_FIXES };
	}
	if (elsewhere !== null && known.fixes[0] === "key") {
		return {
			title: known.title,
			body: `Nothing was lost. Enter the key on ${elsewhere}, then try again, or use another model.`,
			fixes: RETRY_FIXES,
		};
	}
	if (elsewhere !== null && known === GROK_MISSING) {
		return {
			title: `Grok Build is not on ${elsewhere}`,
			body: "Nothing was lost. Install it there and try again.",
			fixes: ["retry"],
		};
	}
	const title = code === "connection_error" && host !== "" ? `${host} doesn't answer` : known.title;
	return { ...known, title, body: known.body || detail };
}

/** A button's label. */
export function fixLabel(fix: FailureFix, code: string): string {
	if (fix === "key") return "Enter a new key";
	if (fix === "add") return "Add a model";
	if (fix === "retry") return "Try again";
	if (fix === "engine") return "Use the built-in engine";
	return code === "not_found" || code === "managed_by_policy" ? "Pick another model" : "Use another model";
}

/** The copy written for this code, or null when the table has none. */
export function namedTurnFailureCopy(errorCode: string): NoticeSpec | null {
	return TURN_ERROR_COPY[errorCode] ?? null;
}

/** Copy for a failed turn's typed error code, or null to stay silent.
 *  `cancelled` ends a session. `stopped` ends only the turn (TD-5003). */
export function turnFailureCopy(
	errorCode: string | null,
	engine: "native" | "grok" | null = null,
): NoticeSpec | null {
	if (errorCode === null || errorCode === "cancelled" || errorCode === "stopped") return null;
	if (errorCode === "loop_crashed") return null;
	if (errorCode === "interrupted_by_restart" && engine === "grok") {
		return {
			severity: "toast",
			title: "Turn cut off by a restart",
			body: "TST Desk restarted mid-reply. Grok can't go on by itself — click Continue to pick up where it left off.",
		};
	}
	const known = namedTurnFailureCopy(errorCode);
	if (known) return known;
	// Unknown codes still never surface as tracebacks, just as a named code.
	return {
		severity: "toast",
		title: "Turn failed",
		body: `The turn ended with an unrecognised error (${errorCode}). Copy diagnostics and report it.`,
	};
}

// ── Session states ───────────────────────────────────────────────────────

/** Copy for a session_state event, or null when the state needs no notice. */
export function sessionStateCopy(state: string, reason: string | null): NoticeSpec | null {
	if (state === "paused") {
		const why = reason ?? "paused";
		if (why.startsWith("spend cap exceeded")) {
			return {
				severity: "banner",
				title: "Spend cap reached",
				body: `${why}. Review spend, then resume — or raise spend_usd under caps: in .tst/config.yaml.`,
			};
		}
		if (why.startsWith("wall-clock cap exceeded")) {
			return {
				severity: "banner",
				title: "Wall-clock cap reached",
				body: `${why}. Resume to continue, or raise wall_clock_hours under caps: in .tst/config.yaml.`,
			};
		}
		if (why.startsWith("iteration cap exceeded")) {
			return {
				severity: "banner",
				title: "Iteration cap reached",
				body: `${why}. Resume to continue, or raise max_iterations under caps: in .tst/config.yaml.`,
			};
		}
		if (why.startsWith("progress guard:")) {
			return {
				severity: "banner",
				title: "Turn paused",
				body: "The chat is waiting for you. Resume to give it another stretch, write what it should do next, or cancel the session.",
			};
		}
		return { severity: "banner", title: "Session paused", body: why };
	}
	if (state === "interrupted") {
		// Daemon stopped mid-session; the loop is not resumable — the tombstone
		// banner must say so rather than go quiet.
		return {
			severity: "banner",
			title: "Session can’t be continued",
			body: "This session wasn't saved mid-turn and can't continue. Start a new session to keep working.",
		};
	}
	if (state === "failed") {
		return {
			severity: "banner",
			title: "Session failed",
			body: `${reason ?? "The session ended unexpectedly."} Copy diagnostics and report it if this repeats.`,
		};
	}
	return null;
}

// ── Daemon error events ──────────────────────────────────────────────────

/** Copy for an error another computer sent with no session (TD-5015). The
 *  hub already prefixed "On <name>: ", so the message is shown as is; a
 *  toast, because nothing on this computer is broken. */
export function machineErrorCopy(message: string): NoticeSpec {
	return { severity: "toast", title: "Another computer reported a problem", body: message };
}

/** Copy for a daemon `error` event: code + daemon-authored message (already human). */
export function daemonErrorCopy(code: string, message: string): NoticeSpec {
	if (code === "keychain_locked") {
		// TD-1105: locked or password-drifted login keychain. The daemon's
		// message already carries the unlock steps; the wizard keeps the
		// typed key, so Store again is the retry once it's unlocked.
		return {
			severity: "banner",
			title: "Keychain is locked",
			body: `${message} The key you typed is still in the wizard — click Store key again once it's unlocked.`,
		};
	}
	if (code === "phone_permission_off") {
		// TD-5279: a phone asked for something the computer has not switched
		// on for phones. The daemon's message names the switch and where it is.
		return { severity: "toast", title: "Turned off for phones", body: message };
	}
	if (code === "session_not_running") {
		// TD-1711: the send targeted a dead session (tombstone or terminal).
		// The daemon's message already names the fix (start a new session,
		// resend) — surface it verbatim rather than paraphrasing over it.
		return {
			severity: "toast",
			title: "That session has ended",
			body: message,
		};
	}
	if (code === "daemon_draining") {
		// TD-5023: a deploy asked the daemon to finish its turns before a
		// restart, and it holds new ones until then. The text is back in the
		// composer (TD-5019), so a toast: nothing is lost, only delayed.
		return {
			severity: "toast",
			title: "Message not sent",
			body: "TST Desk is restarting — send it again in a few seconds.",
		};
	}
	if (code === "message_not_saved") {
		// TD-5158: the daemon could not write the message to its queue file,
		// so it refused it rather than lose it to the next restart. The
		// daemon's message names the cause; only this window puts the text
		// back (attachments are not kept), so the window says so (TD-5160).
		return {
			severity: "toast",
			title: "Message not sent",
			body: `${message} The text is back in the composer; add any attachments again.`,
		};
	}
	if (code === "no_pending_approval" || code === "no_pending_question" || code === "no_pending_plan") {
		// TD-5611: two windows, or the phone beside one, and the other was
		// quicker. The daemon's message names its own ids.
		return {
			severity: "toast",
			title: "Already answered",
			body: "Another window or your phone was quicker, or the agent stopped waiting for it.",
		};
	}
	if (code === "queued_not_found") {
		// TD-5155: Send or Remove on a held message another window (or a
		// second click) already settled. Nothing is lost; the row goes with
		// the daemon's next list.
		return { severity: "toast", title: "Already sent or removed", body: message };
	}
	if (code === "session_busy") {
		// TD-1715: Delete or Move aimed at a session mid-turn. The daemon's
		// message already names the way out (wait, stop, or archive instead),
		// and the rail shows it under the row that asked — so this stays a
		// toast, not a banner: nothing is broken and no other work is blocked.
		return {
			severity: "toast",
			title: "That session is mid-turn",
			body: message,
		};
	}
	if (code === "nothing_to_compact") {
		// TD-5109: /compact or "Summarize from here" had nothing to do. The
		// daemon's message says why; nothing changed, so a toast is enough.
		return { severity: "toast", title: "Nothing compacted", body: message };
	}
	if (code === "user_turn_compacted") {
		// TD-5109 / TD-5147: "Summarize from here", Edit or a branch arrow on a
		// message a compaction already folded into a summary. The daemon's
		// message says which and what to do instead; nothing changed.
		return { severity: "toast", title: "Already in a summary", body: message };
	}
	if (code.startsWith("attachment_")) {
		// TD-1709: the daemon refused an attachment on arrival — the case a
		// composer-side check cannot cover. Its message already names the file,
		// the cap, and the config key, and ends by saying nothing was sent, so
		// it is surfaced verbatim rather than paraphrased over. A toast, not a
		// banner: the draft is still in the composer and nothing else is blocked.
		return { severity: "toast", title: "Attachment refused", body: message };
	}
	if (code === "workspace_missing") {
		// ERRORS-02: this chat's folder was moved or deleted, so its turn was
		// refused rather than run into a recreated, empty folder. A banner:
		// nothing in this chat can run until it points at a real folder.
		return { severity: "banner", title: "This chat's folder is gone", body: message };
	}
	if (code === "data_read_only") {
		// UPGRADE-02: a newer version's data folder. The daemon's sentence
		// names the version; the banner from setup_state is already up.
		return { severity: "toast", title: "Not saved: update TST Desk", body: message };
	}
	if (code === "workspace_not_found") {
		// TD-1103: the user tried to open a path that doesn't exist (usually
		// from the recents menu — the folder was moved or deleted). The fix
		// is picking the folder again, so the copy points at the picker.
		return {
			severity: "toast",
			title: "Workspace not found",
			body: `${message} If it moved, open the new location with the folder picker and remove the stale entry from the workspace menu.`,
		};
	}
	if (code === "workspace_not_writable") {
		// ERRORS-01: TST Desk keeps a .tst folder in every workspace.
		return {
			severity: "toast",
			title: "Can't open this folder",
			body: `${message} Choose a folder you can write to, or change this folder's permissions.`,
		};
	}
	if (code === "internal_error") {
		// ERRORS-01: one request failed inside the daemon; the connection
		// and every other chat carry on.
		return {
			severity: "toast",
			title: "That didn't work",
			body: `${message} Copy diagnostics and report it if this repeats.`,
		};
	}
	if (code === "managed_by_policy") {
		// TD-5419: Settings tried to change what the organisation's policy
		// file pins. The daemon's message names the file; nothing changed.
		return { severity: "toast", title: "Not saved", body: message };
	}
	if (code === "policy_rule_stricter") {
		// TD-5149: Always allow met the user's own ask or never rule for this
		// call. The message says whether the call ran once or was refused.
		return { severity: "toast", title: "Rule not saved", body: message };
	}
	return { severity: "toast", title: "That didn't work", body: message, code };
}

/** A store file the daemon could not read at start (ERR2B-04). A banner:
 *  the person needs to know their list may be short, and where the file is. */
/** ERR2B-05: part of a chat's saved history could not be read. Once per chat. */
export function eventUnreadableNotice(kind: string): NoticeSpec {
  const why = kind
    ? `It was written by a newer version of TST Desk ("${kind}").`
    : "The file was damaged, for example by a crash in the middle of a save.";
  return {
    severity: "toast",
    title: "Part of this chat's history could not be read",
    body: `${why} The rest of the chat is shown and keeps working.`,
  };
}

/** SETMODEL-04: config.yaml did not load at start; the app runs on a fallback. */
export function configBrokenNotice(runningOn: "last_good" | "defaults"): NoticeSpec {
  const on = runningOn === "last_good" ? "the last copy that worked" : "the shipped defaults";
  const restore = runningOn === "last_good" ? " and can put the last working copy back" : "";
  return {
    severity: "banner",
    title: "config.yaml could not be loaded",
    body: `TST Desk is running on ${on}. Settings, Configuration says what is wrong${restore}.`,
  };
}

/** TD-5542: config.yaml was gone at start, and is there again. */
export function configPutBackNotice(): NoticeSpec {
  return {
    severity: "banner",
    title: "config.yaml was missing",
    body: "TST Desk put the last copy that worked back, so your settings are as they were. To begin with the shipped settings instead, quit the app and delete both config.yaml and config.yaml.last-good.",
  };
}

/** UPGRADE-02: config.yaml keys this version ignores. One line, at start. */
export function unknownConfigKeysNotice(keys: string[]): NoticeSpec {
  const shown = keys.length > 3 ? `${keys.slice(0, 3).join(", ")} and ${keys.length - 3} more` : keys.join(", ");
  return {
    severity: "toast",
    title: "Some config.yaml settings are ignored",
    body: `Unknown settings: ${shown}. Check config.yaml for typos or update TST Desk.`,
  };
}

/** UPGRADE-02: this data folder was written by a newer version; read-only here. */
export function newerDataNotice(version: string): NoticeSpec {
  return {
    severity: "banner",
    title: "Your data was written by a newer TST Desk",
    body: `Data was written by ${version}. Update TST Desk to edit, or continue after a backup in Settings → About.`,
  };
}

export function failClosedNotice(effect: string): NoticeSpec {
  return {
    severity: "banner",
    title: "A setting from a newer TST Desk is held at its safest",
    body: effect,
  };
}

/** What a store file held, as the title says it. */
const STORES: Record<Exclude<StoreRecovered["store"], "audit" | "setting">, string> = {
  sessions: "Your chat list file",
  jobs: "Your scheduled jobs file",
  // TD-5569: small files, which start anew.
  stars: "The list of starred chats",
  pins: "The list of pinned folders",
  trust: "The list of trusted folders",
  project_pins: "The list of a project's pinned files",
  queue: "A chat's waiting messages",
  chat_files: "The list of a chat's files",
  grok: "A chat's link to its Grok conversation",
  templates: "Your job templates file",
  phone_key: "The key for phones",
  // TD-5574
  phones: "The list of paired phones",
  computers: "The list of paired computers",
  conversation: "What the agent knew of a chat",
  earlier: "The older messages of a chat",
};

/** TD-5574: what became of it, where that is neither rows read back nor nothing. */
const WHAT_NOW: Partial<Record<StoreRecovered["store"], string>> = {
  conversation: "It was made again from the record of the chat, and the chat goes on.",
  phones: "They have to be paired again.",
  computers: "They have to be paired again.",
};

export function storeRecoveredNotice(event: {
  store: StoreRecovered["store"];
  kept_as: string;
  from_backup: number;
  rebuilt: number;
  memory_only?: boolean;
}): NoticeSpec {
  if (event.store === "audit") {
    // ERR2B-06: the audit log is a record of the work, so the app starts
    // without it rather than not at all.
    if (event.memory_only) {
      return {
        severity: "banner",
        title: "The audit log could not be opened",
        body: "The data folder cannot be written, so this run keeps its audit records in memory only and they end when the app quits. Check the folder's permissions and free space.",
      };
    }
    return {
      severity: "banner",
      title: "The audit log was damaged",
      body: `It was kept as ${event.kept_as} in the data folder and a new audit log was started. Your chats, settings and schedules are not affected.`,
    };
  }
  const what = event.store === "setting" ? event.kept_as.split(".damaged-")[0] : STORES[event.store];
  const back: string[] = [];
  if (event.from_backup > 0) back.push(`${event.from_backup} from the last good copy`);
  if (event.rebuilt > 0) back.push(`${event.rebuilt} rebuilt from their folders`);
  const recovered =
    WHAT_NOW[event.store] ??
    (back.length > 0 ? `Recovered ${back.join(" and ")}.` : "Nothing could be recovered from it.");
  if (!event.kept_as) {
    // TD-5568: the file was gone, so there is nothing that was kept.
    return { severity: "banner", title: `${what} was missing`, body: recovered };
  }
  return {
    severity: "banner",
    title: `${what} could not be read`,
    // A project's file is named by its whole path; it is not in the data folder.
    body: `${recovered} The unreadable file was kept as ${event.kept_as}${event.store === "project_pins" ? "" : " in the data folder"} and will not be written over.`,
  };
}
