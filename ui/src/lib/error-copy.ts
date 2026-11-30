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

export type NoticeSeverity = "toast" | "banner";

export interface NoticeSpec {
	severity: NoticeSeverity;
	title: string;
	body: string;
}

// ── Checkpoint / memory degradation notices (TD-705, TD-2104) ────────────

/** Title per notice code. The body is the daemon's own message. */
const CHECKPOINT_NOTICE_TITLES: Record<string, string> = {
	no_git: "Checkpoints are off",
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

// ── Turn failures (turn_complete.failed + error_code) ────────────────────

const TURN_ERROR_COPY: Record<string, NoticeSpec> = {
	missing_api_key: {
		severity: "banner",
		title: "No API key stored",
		body: "Store a key from the title-bar gear → Provider API key, then resend. The conversation is preserved.",
	},
	// TD-1805: a local tier may leave its model tag to the endpoint, so a
	// failure here is "no model server ready", never a bad key. A banner
	// because nothing works until the user acts. The endpoint itself isn't
	// on this event, so the copy points at diagnostics, which prints it.
	model_unresolved: {
		severity: "banner",
		title: "No local model available",
		body: "The local model server named in config.yaml didn't answer with a model to use. Start it (Ollama, vLLM, LM Studio, llama.cpp) and resend — or set slug: on the tier to name one. Run diagnostics from the title-bar gear to see the endpoint and the exact reason. The conversation is preserved.",
	},
	auth_failed: {
		severity: "banner",
		title: "API key rejected",
		body: "The provider rejected the stored key (401). Re-enter a valid key: title-bar gear → Provider API key. Check the base_url in config.yaml matches the key's provider, and resend.",
	},
	// The daemon re-read the keychain and the key was unchanged (TD-4840).
	// The chat message names the credential and host; this banner is the
	// part that stays on screen until the user fixes the key.
	api_key_rejected: {
		severity: "banner",
		title: "API key rejected",
		body: "The provider rejected the stored API key. Check it in Settings → API keys, then resend. The conversation is preserved.",
	},
	// A banner, not a toast: the key is valid and the request well-formed, but
	// nothing will succeed until the account is topped up, so this blocks work
	// exactly the way a missing key does.
	insufficient_credits: {
		severity: "banner",
		title: "Out of provider credits",
		body: "The provider refused the request for lack of credit (402). Top up your account with the provider that issued the key — for OpenRouter, https://openrouter.ai/settings/credits — then resend. The conversation is preserved.",
	},
	forbidden: {
		severity: "banner",
		title: "Access denied",
		// ERR2A-02: a 403 is not a key rejection (that is 401). The provider's
		// own reason (region, model access, a proxy's page) is in the chat.
		body: "The provider refused access (403). Its reason is in the chat: often a region the provider does not serve, a model this account cannot use, or a network proxy.",
	},
	// ERR2A-06: a Retry-After longer than TST Desk waits out (max_delay).
	// The chat says how long and until when.
	asked_to_wait: {
		severity: "toast",
		title: "Provider asked to wait",
		body: "The provider is limiting requests and asked for a longer wait than TST Desk sits through. The chat says until when: send again then, or switch this chat to another model.",
	},
	rate_limited: {
		severity: "toast",
		title: "Rate limited",
		body: "The provider is throttling requests (429). Wait a moment and resend.",
	},
	context_length_exceeded: {
		severity: "toast",
		title: "Context window exceeded",
		body: "The request was too large. The next message compacts context and may succeed; otherwise switch to a larger-context model in config.yaml or start a fresh session.",
	},
	// The loop already retried once and elided. Another send on this tier
	// hits the same window, so this blocks until the user changes tier or
	// starts a fresh session.
	context_overflow: {
		severity: "banner",
		title: "Context window exceeded",
		body: "This turn does not fit the model's context window in config.yaml. Switch the tier to a larger-context model, or start a fresh session.",
	},
	server_error: { severity: "toast", title: "Provider error", body: "The provider returned an internal error (500). Resend in a moment." },
	// TD-5142. The model server could not turn this conversation into a
	// prompt; the same messages fail the same way, so resending is no fix.
	template_error: {
		severity: "banner",
		title: "Model can't read this conversation",
		body: "The model server's chat template refused this conversation, so resending won't help. Start a fresh session, or switch the tier to another model in config.yaml.",
	},
	bad_gateway: { severity: "toast", title: "Provider unreachable", body: "Bad gateway from the provider (502). Resend in a moment." },
	service_unavailable: {
		severity: "toast",
		title: "Provider unavailable",
		body: "The provider is overloaded (503). Resend in a moment.",
	},
	gateway_timeout: { severity: "toast", title: "Provider timed out", body: "The provider gateway timed out (504). Resend in a moment." },
	bad_request: { severity: "toast", title: "Request rejected", body: "The provider rejected the request (400). If this repeats, report it with copy diagnostics." },
	// ERR2A-01: codes now come from the HTTP status, so every provider
	// failure has copy; the provider's own reason is in the chat.
	quota_exhausted: {
		severity: "banner",
		title: "Out of quota",
		body: "The provider says this account has used its quota or has no balance left (429). Waiting won't fix it: add credit or raise the limit with the provider, or switch this chat to another model.",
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
	not_found: { severity: "toast", title: "Model not found", body: "The provider does not serve this model (404). Check the tier model slugs in config.yaml." },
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
		body: "The provider accepted the request, then closed the stream without sending any output. Nothing was generated and nothing was charged. Resend to retry.",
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
		body: "TST Desk restarted before this reply finished. Click Continue to pick it up; the conversation is preserved.",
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
		body: "The agent stopped after the tries stop_check allows. The reply shows what failed. Send a message to keep going, or change stop_check in .tst/config.yaml.",
	},
	stream_stalled: {
		severity: "toast",
		title: "Provider went quiet",
		body: "The provider stopped sending for longer than the tier's stream_idle_timeout. Resend to retry. For a slow local model, raise stream_idle_timeout or read_timeout on the tier in config.yaml.",
	},
	// TD-5233: a reasoning model spent the tier's whole max_output_tokens
	// thinking and wrote no answer, even after the daemon's one retry with a
	// larger limit. Resending hits the same limit, so a banner. The context
	// window is not the cause, so neither entry sends the user to a new chat.
	output_cap_thinking: {
		severity: "banner",
		title: "Model ran out of room to answer",
		body: "The model used its whole output limit (max_output_tokens) thinking and never wrote an answer. TST Desk asks once more with a larger limit when there is room. Raise max_output_tokens for this model in Settings → Configuration; chats started after that use it.",
	},
	// The reply ended empty before any limit: the next try may well answer.
	empty_completion: {
		severity: "toast",
		title: "No answer",
		body: "The model ended its turn without writing anything. Resend to try again; if it keeps happening, try another model.",
	},
};

/** The copy written for this code, or null when the table has none. */
export function namedTurnFailureCopy(errorCode: string): NoticeSpec | null {
	return TURN_ERROR_COPY[errorCode] ?? null;
}

/** Copy for a failed turn's typed error code, or null to stay silent.
 *  `cancelled` ends a session. `stopped` ends only the turn (TD-5003). */
export function turnFailureCopy(errorCode: string | null): NoticeSpec | null {
	if (errorCode === null || errorCode === "cancelled" || errorCode === "stopped") return null;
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
				body: `${why} Resume to give it another stretch, or cancel the session.`,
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
			body: "This session has no saved model conversation, so it cannot continue honestly. If messages appear they are whatever was last written to disk. Start a new session to keep working.",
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
	return { severity: "toast", title: `Daemon error: ${code}`, body: message };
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
    body: `TST Desk started on ${on}. Settings, Configuration says what is wrong${restore}.`,
  };
}

/** UPGRADE-02: config.yaml keys this version ignores. One line, at start. */
export function unknownConfigKeysNotice(keys: string[]): NoticeSpec {
  const shown = keys.length > 3 ? `${keys.slice(0, 3).join(", ")} and ${keys.length - 3} more` : keys.join(", ");
  return {
    severity: "toast",
    title: "Some config.yaml settings are ignored",
    body: `This version does not know ${shown}. A newer version may use them; otherwise check for a typo. Doctor lists them.`,
  };
}

/** UPGRADE-02: this data folder was written by a newer version; read-only here. */
export function newerDataNotice(version: string): NoticeSpec {
  return {
    severity: "banner",
    title: "Your data was written by a newer TST Desk",
    body: `Data was written by ${version}. Update TST Desk to keep working; nothing will be changed until then. You can still read and copy your chats, or carry on with this version after a backup in Settings → About.`,
  };
}

export function failClosedNotice(effect: string): NoticeSpec {
  return {
    severity: "banner",
    title: "A setting from a newer TST Desk is held at its safest",
    body: effect,
  };
}

export function storeRecoveredNotice(event: {
  store: "sessions" | "jobs" | "audit";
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
  const what = event.store === "sessions" ? "chat list" : "scheduled jobs";
  const back: string[] = [];
  if (event.from_backup > 0) back.push(`${event.from_backup} from the last good copy`);
  if (event.rebuilt > 0) back.push(`${event.rebuilt} rebuilt from their folders`);
  const recovered = back.length > 0 ? `Recovered ${back.join(" and ")}.` : "Nothing could be recovered from it.";
  return {
    severity: "banner",
    title: `Your ${what} file could not be read`,
    body: `${recovered} The unreadable file was kept as ${event.kept_as} in the data folder and will not be written over.`,
  };
}
