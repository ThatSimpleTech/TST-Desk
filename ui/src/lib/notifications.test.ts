// Tests for the notification store and error copy (TD-1008).
//
// Toasts vs banners come straight from the copy table, so the suite drives
// the store with protocol-shaped events: failed turns, cap pauses, daemon
// errors — then checks severity routing, dedupe by cause, auto-expiry, and
// the redaction rules on the diagnostics report.

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import pkg from "../../package.json";
import { noteHandshake } from "./hub.svelte.js";
import type { DaemonEventUnion, HelloAck } from "./protocol";
import { checkpointNoticeCopy, sessionStateCopy, turnFailureCopy } from "./error-copy";
import { redact } from "./redact";
import {
  TOAST_TIMEOUT_MS,
  banners,
  buildDiagnostics,
  clearNotifications,
  copyDiagnostics,
  dismiss,
  notify,
  notifyEvent,
  toasts,
} from "./notifications.svelte.js";
import { ingestEvent, resetSession } from "./session-status.svelte.js";
import { claimInline } from "./inline-errors";

function turnComplete(errorCode: string | null): DaemonEventUnion {
  return {
    type: "turn_complete",
    session_id: "s1",
    tokens: 0,
    cost: 0,
    tier: "brain",
    duration: 0.1,
    failed: errorCode !== null,
    error_code: errorCode,
    seq: 9,
  } as DaemonEventUnion;
}

function sessionState(state: string, reason?: string): DaemonEventUnion {
  return {
    type: "session_state",
    session_id: "s1",
    state,
    reason,
    seq: 10,
  } as DaemonEventUnion;
}

// Synthetic credentials, joined at runtime: no real-looking literal ever
// sits in this file for a secret scanner (or a skimming human) to find.
const FAKE_SK = "sk-" + "abcdefghij1234567890abcd";
const FAKE_GHP = "ghp_" + "abcdefghijklmnopqrstuvwx";
const FAKE_AKIA = "AKIA" + "IOSFODNN7EXAMPLE";

beforeEach(() => {
  clearNotifications();
  resetSession();
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("error copy", () => {
  it("a model the organisation blocks and a locked key store name themselves (TD-5536)", () => {
    const blocked = turnFailureCopy("managed_by_policy");
    expect(blocked?.severity).toBe("banner");
    expect(blocked?.title).toBe("Your organisation does not allow this model");
    const locked = turnFailureCopy("keychain_locked");
    expect(locked?.title).toBe("The key store is locked");
    for (const spec of [blocked, locked]) expect(spec?.body).not.toContain("API key");
  });

  it("missing key and auth failure are banners naming the fix", () => {
    for (const code of ["missing_api_key", "auth_failed"] as const) {
      const spec = turnFailureCopy(code);
      expect(spec?.severity).toBe("banner");
      expect(spec?.body).toContain("Settings → API keys");
    }
  });

  it("an unchanged rejected key points at Settings → API keys", () => {
    // TD-4840. The daemon already re-read the keychain, so the banner
    // must not read as an unrecognised code, and it must not send the
    // user back through the first-run wizard.
    const spec = turnFailureCopy("api_key_rejected");
    expect(spec?.severity).toBe("banner");
    expect(spec?.title).toBe("API key rejected");
    expect(spec?.body).toContain("Settings → API keys");
    expect(spec?.body).not.toContain("api_key_rejected");
    expect(spec?.body).not.toContain("title-bar gear");
  });

  it("an unresolved local model is a banner naming the fix, not a raw code", () => {
    // TD-1805 shipped the error_code to the wire with no entry here, so the
    // user read "model_unresolved" off the fallback. Nothing works until they
    // act, so it is a banner; the endpoint is not on the event, so the copy
    // points at diagnostics, which prints it.
    const spec = turnFailureCopy("model_unresolved");
    expect(spec?.severity).toBe("banner");
    expect(spec?.title).not.toBe("Turn failed");
    expect(spec?.body).not.toContain("model_unresolved");
    expect(spec?.body).toContain("pick another model"); // TD-5530: the fix in the window
    expect(spec?.body).toMatch(/diagnostics/i);
  });

  it("running out of credits is a banner naming the top-up, not the fallback", () => {
    // A 402 blocks every turn until the user acts, so it earns a banner —
    // and it must not read as an unrecognised code, which is what the user
    // saw while the provider's numeric code shadowed the status map.
    const spec = turnFailureCopy("insufficient_credits");
    expect(spec?.severity).toBe("banner");
    expect(spec?.title).not.toBe("Turn failed");
    expect(spec?.body).not.toContain("insufficient_credits");
    expect(spec?.body).toMatch(/credit/i);
  });

  it("context overflow is a banner that names the window, not the provider body", () => {
    const spec = turnFailureCopy("context_overflow");
    expect(spec?.severity).toBe("banner");
    expect(spec?.title).toBe("Context window exceeded");
    expect(spec?.body).toMatch(/context window/i);
    expect(spec?.body).toMatch(/[Ss]witch/); // TD-5530: the fix in the window
    expect(spec?.body).not.toMatch(/ContextWindowExceeded|litellm|maximum context length/i);
  });

  it("a bare numeric code never reaches the copy table", () => {
    // Regression guard for the shadowing bug: the daemon classifies 429 as
    // rate_limited, so "429" arriving here at all means the mapping broke
    // upstream and the user gets "unrecognised error" for a plain throttle.
    expect(turnFailureCopy("rate_limited")?.title).toBe("Rate limited");
    expect(turnFailureCopy("429")?.title).toBe("Turn failed");
  });

  it("an empty stream blames the provider, not the model", () => {
    // The turn used to surface as "the model finished without a reply" for
    // output the provider never sent. The copy has to say who went quiet.
    const spec = turnFailureCopy("empty_stream");
    expect(spec?.severity).toBe("toast");
    expect(spec?.title).not.toBe("Turn failed");
    expect(spec?.body).toMatch(/provider/i);
    expect(spec?.body).not.toMatch(/\bthe model (finished|spent)\b/i);
  });

  it("transient provider failures are toasts", () => {
    for (const code of ["rate_limited", "server_error", "bad_gateway", "service_unavailable", "gateway_timeout"]) {
      expect(turnFailureCopy(code)?.severity).toBe("toast");
    }
  });

  it("a chat-template refusal is a banner that says resending won't help", () => {
    // TD-5142. The daemon does not retry it, so a "resend in a moment"
    // toast would send the user round the same failure.
    const spec = turnFailureCopy("template_error");
    expect(spec?.severity).toBe("banner");
    expect(spec?.body).toContain("won't help");
    expect(spec?.body).toContain("fresh session");
  });

  it("Grok ACP engine faults are named toasts, not unrecognised codes", () => {
    expect(turnFailureCopy("already_started")?.title).toBe("Grok is already running");
    expect(turnFailureCopy("agent_exited")?.title).toBe("Grok stopped");
    expect(turnFailureCopy("already_started")?.body).not.toContain("unrecognised");
  });

  it("a cancelled turn and a null code stay silent", () => {
    expect(turnFailureCopy("cancelled")).toBeNull();
    expect(turnFailureCopy("stopped")).toBeNull();
    expect(turnFailureCopy(null)).toBeNull();
  });

  it("unknown codes still produce actionable copy, never a traceback", () => {
    const spec = turnFailureCopy("weird_new_code");
    expect(spec?.severity).toBe("toast");
    expect(spec?.body).toContain("weird_new_code");
    expect(spec?.body.toLowerCase()).not.toContain("traceback");
  });

  it("cap pauses carry the daemon's reason and point at the config", () => {
    for (const prefix of ["spend", "wall-clock", "iteration"]) {
      const spec = sessionStateCopy("paused", `${prefix} cap exceeded: 1 >= 0.5`);
      expect(spec?.severity).toBe("banner");
      expect(spec?.body).toContain(`${prefix} cap exceeded`);
      expect(spec?.body).toContain("config.yaml");
    }
  });

  it("each cap pause names the field to raise", () => {
    expect(sessionStateCopy("paused", "spend cap exceeded: 1 >= 0.5")?.body).toContain("spend_usd");
    expect(sessionStateCopy("paused", "wall-clock cap exceeded: 1 >= 0.5")?.body).toContain("wall_clock_hours");
    expect(sessionStateCopy("paused", "iteration cap exceeded: 1 >= 0.5")?.body).toContain("max_iterations");
  });

  it("a progress-guard pause tells the user to resume", () => {
    const spec = sessionStateCopy("paused", "progress guard: 12 tool calls without a reply");
    expect(spec?.severity).toBe("banner");
    expect(spec?.title).toBe("Turn paused");
    expect(spec?.body).toContain("Resume");
    expect(spec?.body).not.toMatch(/progress|repeated|without a reply/);
  });

  it("transport and parse failures get tailored toasts, not the fallback", () => {
    for (const code of ["timeout", "connection_error", "request_error", "parse_error", "stream_interrupted", "stream_stalled"]) {
      const spec = turnFailureCopy(code);
      expect(spec?.severity).toBe("toast");
      expect(spec?.title).not.toBe("Turn failed");
    }
  });

  it("a failed session is a banner; normal states stay quiet", () => {
    expect(sessionStateCopy("failed", "boom")?.severity).toBe("banner");
    expect(sessionStateCopy("running", null)).toBeNull();
  });

  it("an interrupted session is a tombstone banner — it cannot resume", () => {
    const spec = sessionStateCopy("interrupted", null);
    expect(spec?.severity).toBe("banner");
    expect(spec?.title).toMatch(/can.?t be continued/i);
    expect(spec?.body).toMatch(/wasn't saved mid-turn/i);
    expect(spec?.body).toMatch(/new session/i);
  });
});

describe("notification routing", () => {
  it("a failed turn raises a banner for auth failures", () => {
    notifyEvent(turnComplete("auth_failed"));
    expect(banners).toHaveLength(1);
    expect(banners[0].title).toBe("API key rejected");
    expect(toasts).toHaveLength(0);
  });

  it("a transient turn failure raises a self-expiring toast", () => {
    notifyEvent(turnComplete("rate_limited"));
    expect(toasts).toHaveLength(1);
    expect(banners).toHaveLength(0);

    vi.advanceTimersByTime(TOAST_TIMEOUT_MS + 1);
    expect(toasts).toHaveLength(0);
  });

  it("repeats of the same cause update in place instead of stacking", () => {
    notifyEvent(turnComplete("rate_limited"));
    notifyEvent(turnComplete("rate_limited"));
    notifyEvent(turnComplete("rate_limited"));
    expect(toasts).toHaveLength(1);

    // A repeated toast restarts its timer rather than expiring early.
    vi.advanceTimersByTime(TOAST_TIMEOUT_MS - 100);
    expect(toasts).toHaveLength(1);
    vi.advanceTimersByTime(200);
    expect(toasts).toHaveLength(0);
  });

  it("a cap pause is a banner that resume clears", () => {
    notifyEvent(sessionState("paused", "spend cap exceeded: $1.02 >= $1.00"));
    expect(banners).toHaveLength(1);
    expect(banners[0].title).toBe("Spend cap reached");

    notifyEvent(sessionState("running"));
    expect(banners).toHaveLength(0);
  });

  it("resuming also clears turn-failure banners — work is flowing again", () => {
    notifyEvent(turnComplete("missing_api_key"));
    expect(banners).toHaveLength(1);
    notifyEvent(sessionState("running"));
    expect(banners).toHaveLength(0);
  });

  it("a user-initiated cancel raises nothing", () => {
    notifyEvent(turnComplete(null));
    expect(toasts).toHaveLength(0);
    expect(banners).toHaveLength(0);
  });

  it("daemon errors become toasts carrying the code", () => {
    notifyEvent({ type: "error", code: "bad_request", message: "unknown message type", seq: 3 } as DaemonEventUnion);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("That didn't work");
    expect(toasts[0].code).toBe("bad_request");
    expect(toasts[0].body).toBe("unknown message type");
  });

  it("a refused send to a dead session becomes an actionable toast (TD-1711)", () => {
    const message =
      "This session is cancelled and can no longer run turns; the message was not delivered. Start a new session and resend it.";
    notifyEvent({ type: "error", code: "session_not_running", message, session_id: "s1", seq: 3 } as DaemonEventUnion);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("That session has ended");
    expect(toasts[0].body).toBe(message);
  });

  it("a send refused while the daemon drains for a restart is a toast saying to resend (TD-5023)", () => {
    const message = "TST Desk is about to restart. Your message was not sent; send it again in a few seconds.";
    notifyEvent({ type: "error", code: "daemon_draining", message, session_id: "s1", seq: 3 } as DaemonEventUnion);
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].body).toBe("TST Desk is restarting — send it again in a few seconds.");
    expect(toasts[0].title).not.toContain("daemon_draining");
  });

  it("a saved key no header can carry says so and where to fix it (TD-5507)", () => {
    notifyEvent(turnComplete("invalid_api_key"));
    expect(banners).toHaveLength(1);
    expect(banners[0].title).toBe("This key isn't valid");
    expect(banners[0].body).toContain("Settings → API keys");
  });

  it("a chat whose loop died shows the failed session once, not twice (TD-5507)", () => {
    notifyEvent(turnComplete("loop_crashed"));
    expect(toasts).toHaveLength(0);
    expect(banners).toHaveLength(0);
    notifyEvent({ type: "session_state", session_id: "s1", state: "failed", seq: 9 } as DaemonEventUnion);
    expect(banners.map((banner) => banner.title)).toEqual(["Session failed"]);
  });

  it("a turn a restart cut off says so instead of 'unrecognised' (TD-5018)", () => {
    notifyEvent(turnComplete("interrupted_by_restart"));
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("Turn cut off by a restart");
    expect(toasts[0].body).not.toContain("unrecognised");
  });

  it("a cut Grok turn toast says plainly that Grok can't go on by itself (TD-5604)", () => {
    ingestEvent({ type: "session_state", session_id: "s1", state: "running", engine: "grok", seq: 1 } as DaemonEventUnion);
    notifyEvent(turnComplete("interrupted_by_restart"));
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("Turn cut off by a restart");
    expect(toasts[0].body.toLowerCase()).toContain("grok can't go on by itself");
  });

  it("a send the daemon could not save is a readable toast (TD-5158)", () => {
    const message = "Couldn't save the message to disk (Permission denied), so it was not sent.";
    notifyEvent({ type: "error", code: "message_not_saved", message, session_id: "s1", seq: 3 } as DaemonEventUnion);
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("Message not sent");
    // TD-5160: the composer claim is the window's, since only it does that.
    expect(toasts[0].body).toBe(
      `${message} The text is back in the composer; add any attachments again.`,
    );
  });

  it("an edit or branch switch on a summarized message is a readable toast (TD-5147)", () => {
    const message =
      "That message was folded into a summary to free up context, so it can't be edited or switched any more. Send a new message to carry on from the summary.";
    notifyEvent({ type: "error", code: "user_turn_compacted", message, session_id: "s1", seq: 3 } as DaemonEventUnion);
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("Already in a summary");
    expect(toasts[0].title).not.toContain("user_turn_compacted");
    expect(toasts[0].title).not.toBe("Nothing compacted");
    expect(toasts[0].body).toBe(message);
  });

  it("Always allow that would replace the user's own rule is a readable toast (TD-5149)", () => {
    const message =
      "Approved once. The rule `fs_read: src/app.py` → ask in /w/.tst/config.yaml covers this call, so Always allow did not replace it. Revoke that rule in Settings → Policy if you want this call to run without asking.";
    notifyEvent({ type: "error", code: "policy_rule_stricter", message, session_id: "s1", seq: 3 } as DaemonEventUnion);
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("Rule not saved");
    expect(toasts[0].body).toBe(message);
  });

  it("a refused Delete/Move becomes a toast, not a banner (TD-1715)", () => {
    // Nothing is broken and no other work is blocked — the session is simply
    // busy — so this must not raise a blocking banner.
    const message =
      "This session has a turn in flight, so it can't be deleted yet. Wait for the turn to finish or stop it first — archiving works either way and leaves the turn running.";
    notifyEvent({ type: "error", code: "session_busy", message, session_id: "s1", seq: 3 } as DaemonEventUnion);
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("That session is mid-turn");
    expect(toasts[0].body).toBe(message);
  });

  it("a locked keychain is a banner that names the retry path (TD-1105)", () => {
    notifyEvent({
      type: "error",
      code: "keychain_locked",
      message: "The login keychain is locked — open Keychain Access, unlock it, then retry.",
      seq: 4,
    } as DaemonEventUnion);
    expect(banners).toHaveLength(1);
    expect(banners[0].title).toBe("Keychain is locked");
    expect(banners[0].body).toContain("Keychain Access");
    expect(banners[0].body).toContain("Store key again");
  });

  it("an error a form already showed inline raises no notice (TD-5015)", () => {
    // Settings > Computers' Add form claims its errors: the keychain banner
    // above names the API-key wizard, which is not the flow the user is in.
    const event = { type: "error", code: "keychain_locked", message: "locked", seq: 4 } as DaemonEventUnion;
    claimInline(event);
    notifyEvent(event);
    expect(banners).toHaveLength(0);
    expect(toasts).toHaveLength(0);
  });

  it("an interrupted session raises the tombstone banner", () => {
    notifyEvent(sessionState("interrupted"));
    expect(banners).toHaveLength(1);
    expect(banners[0].title).toBe("Session can’t be continued");
  });

  it("dismiss removes a banner immediately", () => {
    notifyEvent(turnComplete("auth_failed"));
    const id = banners[0].id;
    dismiss(id);
    expect(banners).toHaveLength(0);
  });
});

describe("redact (diagnostics belt)", () => {
  it("covers the core secret patterns, dashed keys, and Bearer", () => {
    expect(redact(`key ${FAKE_SK} here`)).toBe("key [REDACTED] here");
    expect(redact(FAKE_GHP)).toBe("[REDACTED]");
    expect(redact(FAKE_AKIA)).toBe("[REDACTED]");
    expect(redact(`Authorization: Bearer ${FAKE_SK}`)).toBe("Authorization: [REDACTED]");
    // The core-mirrored pattern consumes the header's marker dashes too.
    expect(redact("-----BEGIN RSA PRIVATE KEY")).toBe("[REDACTED]");
    expect(redact("nothing secret")).toBe("nothing secret");
  });
});

describe("diagnostics", () => {
  it("names the UI version and lists live notifications", () => {
    notifyEvent(turnComplete("auth_failed"));
    const report = buildDiagnostics({ ws: "connected", daemonState: "connected", daemonRestart: 0 });
    expect(report).toContain(`ui ${pkg.version}`);
    expect(report).toContain("notification [banner] API key rejected");
  });

  it("wire text in the report passes through redact", () => {
    notifyEvent({
      type: "error",
      code: "bad_request",
      message: `rejected key ${FAKE_SK}`,
      seq: 3,
    } as DaemonEventUnion);
    const report = buildDiagnostics({ ws: "connected", daemonState: "connected", daemonRestart: 0 });
    expect(report).not.toContain(FAKE_SK);
    expect(report).toContain("[REDACTED]");
  });

  it("buildDiagnostics redacts paths and content but keeps state and events", () => {
    const running = sessionState("running");
    noteHandshake({ type: "hello_ack", version: 1 } as HelloAck);
    // The real sink feeds both reducers; drive the session store directly.
    ingestEvent(running);
    notifyEvent(running);
    notifyEvent(turnComplete("auth_failed"));
    const report = buildDiagnostics({ ws: "connected", daemonState: "connected", daemonRestart: 0 });

    expect(report).toContain("protocol 1");
    expect(report).toContain("ws connected");
    expect(report).toContain("session: running");
    expect(report).toContain("turn_complete#9");
    // The redaction contract: no absolute paths, no message bodies.
    expect(report).not.toContain("/Users");
    expect(report).not.toContain("Authentication failed");
  });

  it("copyDiagnostics writes the report through the clipboard", async () => {
    const written: string[] = [];
    const ok = await copyDiagnostics(
      { ws: "connected", daemonState: "connected", daemonRestart: 0 },
      { writeText: (text: string) => Promise.resolve(void written.push(text)) },
    );
    expect(ok).toBe(true);
    expect(written).toHaveLength(1);
    expect(written[0]).toContain("tst-desk diagnostics");
  });

  it("copyDiagnostics returns false when no clipboard exists", async () => {
    const ok = await copyDiagnostics({ ws: "disconnected", daemonState: "stopped", daemonRestart: 0 }, undefined);
    expect(ok).toBe(false);
  });

  it("a clipboard rejection degrades to false, not a throw", async () => {
    const failing = { writeText: () => Promise.reject(new Error("denied")) };
    const ok = await copyDiagnostics({ ws: "connected", daemonState: "connected", daemonRestart: 0 }, failing);
    expect(ok).toBe(false);
  });
});

describe("the agent's first page in the person's own browser (TD-5591)", () => {
  it("is told in one line that stays until it is dismissed", () => {
    const event = { type: "agent_browser_first_use", seq: 1, name: "Google Chrome" } as DaemonEventUnion;
    notifyEvent(event);
    notifyEvent(event);
    expect(toasts).toEqual([]);
    expect(banners).toHaveLength(1);
    expect(banners[0].body).toBe(
      "It opens pages in Google Chrome, out of sight and with an empty profile, and acts there without asking. computer_use.browser_asks in config.yaml makes it ask.",
    );
  });
});

// TD-705 / TD-2104. The daemon has always emitted these and the client gate
// has always let them through; nothing reduced them, so a user whose
// workspace is not a git repository was never told checkpoints were off.
describe("checkpoint notices", () => {
  function notice(code: string, message: string): DaemonEventUnion {
    return {
      type: "checkpoint_notice",
      session_id: "s1",
      seq: 1,
      code,
      message,
    } as DaemonEventUnion;
  }

  it("raises a toast naming the degradation", () => {
    notifyEvent(notice("no_git", "This workspace is not a git repository."));
    expect(banners).toEqual([]);
    expect(toasts).toHaveLength(1);
    expect(toasts[0].title).toBe("Checkpoints are off");
    expect(toasts[0].body).toBe("This workspace is not a git repository.");
  });

  it("keeps the daemon's wording rather than restating it", () => {
    // The daemon owns this copy; two versions of the same sentence in two
    // languages is how they drift.
    const message = "Checkpointing paused: a git rebase is in progress.";
    notifyEvent(notice("rebase_in_progress", message));
    expect(toasts[0].body).toBe(message);
  });

  it("shares the rail with memory notices", () => {
    notifyEvent(notice("memory_no_git", "Memory edits are not committed."));
    expect(toasts[0].title).toBe("Memory edits are not versioned");
  });

  it("still surfaces a code this table has never heard of", () => {
    // A code the daemon adds first must not vanish — that is the whole
    // failure mode this case exists to end.
    notifyEvent(notice("some_future_code", "Something degraded."));
    expect(toasts).toHaveLength(1);
    expect(toasts[0].body).toBe("Something degraded.");
  });

  it("keys per code, so two rails do not overwrite each other", () => {
    notifyEvent(notice("no_git", "no git here"));
    notifyEvent(notice("dirty_baseline", "you have uncommitted changes"));
    expect(toasts.map((t) => t.body)).toEqual(["no git here", "you have uncommitted changes"]);
  });

  it("leaves what holds for the whole chat to the chat (TD-5585)", () => {
    notifyEvent(notice("undo_slow", "This folder takes too long to look through."));
    notifyEvent(notice("undo_off", "Undo is off here."));
    expect(toasts).toEqual([]);
    notifyEvent(notice("undo_copying", "Keeping a copy of the project first."));
    expect(toasts.map((t) => t.title)).toEqual(["Keeping a copy first"]);
  });

  it("is a toast for every known code — none of them block work", () => {
    for (const code of [
      "no_git",
      "dirty_baseline",
      "rebase_in_progress",
      "git_error",
      "memory_no_git",
      "undo_copying",
    ]) {
      expect(checkpointNoticeCopy(code, "x").severity).toBe("toast");
      expect(checkpointNoticeCopy(code, "x").title).not.toBe("Checkpoint notice");
    }
  });

  it("redacts the body on the way into diagnostics", () => {
    const key = "sk-or-v1-" + "0".repeat(52); // tst-secret-ok
    notifyEvent(notice("git_error", `Checkpoint failed: ${key}`));
    const report = buildDiagnostics({ ws: "open", daemonState: "running", daemonRestart: 0 });
    expect(report).not.toContain(key);
    expect(report).toContain("[REDACTED]");
  });
});

describe("a turn that ended with no answer (TD-5233)", () => {
  // A reasoning model spent the tier's whole output limit thinking. The turn
  // used to end as "empty_completion" with no copy, so the user read
  // "unrecognised error ... report it" beside a chat line telling them to
  // start a new session at 28k of a 256k window.
  it("a reply that spent the output limit thinking is a banner naming the setting to raise", () => {
    const spec = turnFailureCopy("output_cap_thinking");
    expect(spec?.severity).toBe("banner");
    expect(spec?.title).toBe("Model ran out of room to answer");
    expect(spec?.body).toContain("max_output_tokens");
    expect(spec?.body).toContain("Settings → Configuration");
    expect(spec?.body).not.toContain("unrecognised");
  });

  it("an empty reply that did not hit the limit is a toast saying to resend", () => {
    const spec = turnFailureCopy("empty_completion");
    expect(spec?.severity).toBe("toast");
    expect(spec?.title).toBe("No answer");
    expect(spec?.body).toMatch(/resend/i);
    expect(spec?.body).not.toContain("unrecognised");
  });

  it("neither sends the user to a new session: the context window is not the cause", () => {
    for (const code of ["output_cap_thinking", "empty_completion"]) {
      const spec = turnFailureCopy(code);
      expect(`${spec?.title} ${spec?.body}`).not.toMatch(/new (session|chat)/i);
    }
  });

  it("raises one banner per cause, and a repeat updates it in place", () => {
    notifyEvent(turnComplete("output_cap_thinking"));
    notifyEvent(turnComplete("output_cap_thinking"));
    notifyEvent(turnComplete("output_cap_thinking"));
    expect(toasts).toHaveLength(0);
    expect(banners).toHaveLength(1);
    expect(banners[0].key).toBe("turn:output_cap_thinking");
    expect(banners[0].title).toBe("Model ran out of room to answer");
  });

  it("drops the out-of-room banner once a later turn answers, live or replayed", () => {
    notifyEvent(turnComplete("output_cap_thinking"));
    notifyEvent(turnComplete(null));
    expect(banners).toHaveLength(0);
    // A replay of the same history (chat switch, launch) ends the same way.
    notifyEvent(turnComplete("output_cap_thinking"));
    notifyEvent(turnComplete(null));
    expect(banners).toHaveLength(0);
  });

  it("keeps other turn banners when a later turn answers", () => {
    notifyEvent(turnComplete("insufficient_credits"));
    notifyEvent(turnComplete(null));
    expect(banners.map((b) => b.key)).toEqual(["turn:insufficient_credits"]);
  });
});
