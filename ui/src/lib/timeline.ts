// Activity-timeline store (TD-1005).
//
// Pure, DOM-free transformation of daemon events into a chronological list
// of timeline entries. Kept free of runes and Tauri imports so it unit-tests
// under vitest's node environment (like splitpane.ts). Reactivity comes from
// storage injection: timeline-store.svelte.ts constructs the Timeline over a
// `$state` array, so every write below flows through the reactive proxy —
// appends invalidate the list, and in-place shell-buffer writes invalidate
// the entry. Tests just pass a plain array (or nothing).
//
// Responsibilities:
//   - one entry per meaningful event, in seq order (AC #1)
//   - every entry carries the full payload for an expandable view (AC #2)
//   - shell_output chunks merge into the parent tool_call's live buffer (AC #4)
//   - each entry maps to a `kind` that drives distinct styling (AC #6)
//   - one bound session's activity and no other's (TD-1009)
//
// Assistant text (assistant_delta) is deliberately not a timeline entry: it is
// the chat conversation, not an activity record. The AC enumerates exactly the
// activity kinds shown here.

import type { ApprovalResult, ContextCompacted, DaemonEventUnion, AfterWriteRun, ModelFallback, SessionState, TurnComplete, UserTurn } from "./protocol";
import { ASK_HELD, CUT, HELD_BACK, MASKED_NOTE, NOT_BEGUN, NOT_RUN } from "./chat-message";
import { formatTokens } from "./context-gauge";
import { wasForApp } from "./app-ask";

/** Presentation category driving visually distinct treatment (AC #6).
 *  `turn` is the group header the other kinds sit under: one per user
 *  message, closed by the daemon's turn_complete. */
export type EntryKind =
  | "turn"
  | "tool_call"
  | "tool_result"
  | "decision"
  | "approval"
  | "tier_switch"
  | "compaction"
  | "trim"
  | "steering_reload"
  | "error"
  | "retry"
  | "fallback"
  | "verify"
  | "restore";

export interface TimelineEntry {
  /** Stable identity across re-renders: `${kind}:${seq}` (session-scoped). */
  id: string;
  kind: EntryKind;
  /** Monotonic event seq — the chronological order (AC #1). */
  seq: number;
  /** tool_call_id for entries tied to a tool call (streaming merge + diff). */
  toolCallId?: string;
  /** Short collapsed-row label. */
  title: string;
  /** One-line collapsed-row preview. */
  preview: string;
  /** Full payload for the expanded view (AC #2). */
  details: Record<string, unknown>;
  /** Live stdout buffer for shell-tool entries (AC #4). */
  stdout?: string;
  /** Live stderr buffer for shell-tool entries (AC #4). */
  stderr?: string;
  /** Latest progress a long tool reported (TD-5105), e.g. "3 of 10 · rendering". */
  progress?: string;
  /** TD-5423: the delegate, workflow task or checker child's run that made
   *  this call, card or decision, and the id of the `delegate`/`workflow`
   *  call that started it (for display: call ids repeat). */
  workerId?: string;
  parentCallId?: string;
  /** TD-5423: the entry of the call that started this entry's run, as the
   *  daemon's `worker_run_started` named it: the row it nests under
   *  (timeline-view.ts). Absent: the run's start is not in this window. */
  runParent?: string;
}

/** The two worker fields of an event the daemon relayed from a child, when set. */
function workerOf(event: { worker_id?: string | null; parent_call_id?: string | null }): Pick<TimelineEntry, "workerId" | "parentCallId"> {
  return {
    ...(event.worker_id ? { workerId: event.worker_id } : {}),
    ...(event.parent_call_id ? { parentCallId: event.parent_call_id } : {}),
  };
}

function truncate(s: string, max = 140): string {
  if (s.length <= max) return s;
  return s.slice(0, max - 1) + "…";
}

/** One line for a tool's reported progress: "3 of 10 · rendering", "40%", "12". */
export function formatProgress(event: { progress: number; total?: number | null; message?: string | null }): string {
  const { progress, total, message } = event;
  // Nothing is counted: the undo waits for its first copy (TD-5585).
  if (progress === 0 && total == null && message) return truncate(message, 80);
  let amount: string;
  if (typeof total === "number" && total > 0) {
    amount = total === 100 || total === 1 ? `${Math.round((progress / total) * 100)}%` : `${progress} of ${total}`;
  } else {
    amount = String(progress);
  }
  return message ? `${amount} · ${truncate(message, 80)}` : amount;
}

/** Seconds for a hook's time: "0.42 s", "12 s". */
function hookSeconds(ms: number): string {
  const s = ms / 1000;
  return s < 10 ? `${s.toFixed(2)} s` : `${Math.round(s)} s`;
}

/** SHELL-03: an error envelope goes straight to the socket and has no
 *  seq, so two of them were both `error:undefined`, a duplicate key that
 *  threw on render, took the toast with it and froze the timeline. Such
 *  an event gets a local number, kept per event object so a re-render
 *  gives it the same id. */
const localIds = new WeakMap<object, number>();
let nextLocalId = 0;

function entryId(kind: string, event: { seq?: number | null }): string {
  if (typeof event.seq === "number") return `${kind}:${event.seq}`;
  let id = localIds.get(event);
  if (id === undefined) {
    id = ++nextLocalId;
    localIds.set(event, id);
  }
  return `${kind}:local-${id}`;
}

const HOOK_OUTCOME: Record<AfterWriteRun["status"], string> = {
  passed: "ok",
  failed: "failed",
  timed_out: "timed out",
  error: "could not start",
};

/** One line per after-write hook (TD-5135): "ruff format · 0.12 s · ok, changed the file". */
export function formatHookRuns(hooks: readonly AfterWriteRun[]): string {
  return hooks
    .map((h) => {
      let outcome = HOOK_OUTCOME[h.status] ?? h.status;
      if (h.status === "failed" && typeof h.exit_code === "number") outcome += ` (exit ${h.exit_code})`;
      if (h.changed) outcome += ", changed the file";
      return `${h.name} · ${hookSeconds(h.duration_ms)} · ${outcome}`;
    })
    .join("\n");
}

/** The collapsed row's note for a write's hooks: "after write 0.43 s" or
 *  "after write failed · 0.43 s" — the time the hooks added to the step. */
export function hookSummary(hooks: readonly AfterWriteRun[]): string {
  const total = hooks.reduce((sum, h) => sum + (h.duration_ms || 0), 0);
  const bad = hooks.some((h) => h.status !== "passed");
  return `after write${bad ? " failed ·" : ""} ${hookSeconds(total)}`;
}

/** What an account with nothing left is out of, by the error code. */
const SPENT: Partial<Record<string, string>> = {
  insufficient_credits: "credit",
  quota_exhausted: "quota or credit",
};

/** "qwen on 127.0.0.1:8080 failed (connection_error); backup 1, gpt on
 *  api.example.com, takes over." (TD-5120) A model whose account is spent
 *  did not fail: the line says what to top up. For how long is not said: the
 *  next backup or the other tier can take over in the same turn. */
export function fallbackPreview(event: ModelFallback): string {
  const on = (model: string, host: string) => (host ? `${model} on ${host}` : model);
  const from = on(event.from_model, event.from_host);
  const spent = SPENT[event.reason];
  return (
    `${spent ? `The account for ${from} is out of ${spent}` : `${from} failed (${event.reason})`}; ` +
    `backup ${event.fallback}, ${on(event.to_model, event.to_host)}, takes over.`
  );
}

/** The same words for the chat itself when an empty account moved the turn:
 *  that is for the person to top up. Null for any other reason. */
export function accountEmptyLine(event: ModelFallback): string | null {
  return SPENT[event.reason] ? fallbackPreview(event) : null;
}

/** Collapse an arguments object into a scannable one-liner. */
export function summarizeArguments(args: Record<string, unknown>): string {
  const parts = Object.entries(args);
  if (parts.length === 0) return "(no arguments)";
  return parts.map(([k, v]) => `${k}=${truncate(JSON.stringify(v))}`).join(" ");
}

/** Compaction rows name who asked for it (TD-5109). A trigger this build
 *  does not know reads as the budget's, so a newer daemon still gets a title. */
const COMPACTION_TITLES: Record<"auto" | "manual" | "from_here", string> = {
  auto: "Context compacted",
  manual: "Context compacted on request",
  from_here: "Summarized from a message",
};

function compactionTitle(trigger: string): string {
  return Object.prototype.hasOwnProperty.call(COMPACTION_TITLES, trigger)
    ? COMPACTION_TITLES[trigger as keyof typeof COMPACTION_TITLES]
    : COMPACTION_TITLES.auto;
}

/** What each kind of trim says it did. */
const TRIM_PREVIEWS: Record<"inflight_trim" | "clear_stale", string> = {
  inflight_trim: "Trimmed tool output",
  clear_stale: "Cleared earlier tool results",
};

/** The in-turn trim (TD-5150) arrives as context_compacted but folds no
 *  turn away: it shortened this turn's tool results, so it gets its own
 *  quieter row and says how many results and how many tokens it freed.
 *  The title is the two numbers and nothing else: the "Trim" label says
 *  what happened, and a 200px activity pane (the phone) has room for the
 *  label and the start of the title only, so the numbers go first.
 *  Clearing earlier turns' results (TD-5115) folds no turn away either,
 *  so it is the same row; only the preview says which it was. */
/** The host refused the request as too big and the loop shrank it before
 *  sending it again (TD-5456). The same quiet row as a trim: the title says
 *  what went (images, their size, or only the window it budgets for), the
 *  preview why. */
function sizeRefusalEntry(event: ContextCompacted): TimelineEntry {
  const images = event.dropped_messages;
  const shrunk = event.images_shrunk ?? 0;
  const smaller =
    shrunk > 0
      ? `${shrunk} ${shrunk === 1 ? "image" : "images"} made smaller · sent again`
      : "Shortened to fit · sent again";
  return {
    id: `trim:${event.seq}`,
    kind: "trim",
    seq: event.seq,
    title:
      images > 0
        ? `${images} older ${images === 1 ? "image" : "images"} removed · sent again`
        : smaller,
    preview: "The model refused the request as too big",
    details: {
      images_removed: images,
      images_shrunk: shrunk,
      tokens_before: event.tokens_before,
      tokens_after: event.tokens_after,
      kept_messages: event.kept_messages,
      trigger: "size_refusal",
    },
  };
}

/** A long turn passed its fold point (TD-5460): its older steps became one
 *  note with the task list, and the latest steps stayed word for word. It
 *  can happen several times in one long turn, so it is the same quiet row
 *  as a trim, numbers first: the messages folded away and the tokens freed. */
function foldEntry(event: ContextCompacted): TimelineEntry {
  const folded = event.dropped_messages;
  const freed = Math.max(0, event.tokens_before - event.tokens_after);
  return {
    id: `trim:${event.seq}`,
    kind: "trim",
    seq: event.seq,
    title: `${folded} ${folded === 1 ? "message" : "messages"} folded · ${formatTokens(freed)} tokens freed`,
    preview: `Folded this turn's older steps · ${event.tokens_before} → ${event.tokens_after} tokens`,
    details: {
      folded_messages: folded,
      tokens_before: event.tokens_before,
      tokens_after: event.tokens_after,
      kept_messages: event.kept_messages,
      trigger: "fold",
    },
  };
}

function trimEntry(event: ContextCompacted, trigger: keyof typeof TRIM_PREVIEWS): TimelineEntry {
  const results = event.dropped_messages;
  const freed = Math.max(0, event.tokens_before - event.tokens_after);
  return {
    id: `trim:${event.seq}`,
    kind: "trim",
    seq: event.seq,
    title: `${results} ${results === 1 ? "result" : "results"} · ${formatTokens(freed)} tokens freed`,
    preview: `${TRIM_PREVIEWS[trigger]} · ${event.tokens_before} → ${event.tokens_after} tokens`,
    details: {
      trimmed_results: results,
      tokens_freed: freed,
      tokens_before: event.tokens_before,
      tokens_after: event.tokens_after,
      kept_messages: event.kept_messages,
      trigger,
    },
  };
}

/** Why the daemon took a half-written reply back (TD-5159, TD-5175, TD-5183,
 *  TD-5233, TD-5461). */
function retractTitle(reason: string): string {
  if (reason === "stream_interrupted") return "Reply cut off";
  if (reason === "reply_guarded") return "Reply guard cut the reply";
  if (reason === "output_cap_thinking") return "Thinking used the output limit";
  if (reason === "output_cap_tool_call") return "Tool call ran past the output limit";
  if (reason === "restart") return "Reply cut off by a restart";
  if (SPENT[reason]) return "Account ran out of credit";
  return "Provider went quiet";
}

/** What the daemon does next. A reply that spent the output limit thinking
 *  wrote no answer to withdraw; its retry gets a larger limit (TD-5233), as
 *  does one cut inside a tool call (TD-5461). An empty account is not asked
 *  again: its reply is withdrawn for the backup's. */
function retractPreview(reason: string): string {
  if (reason === "output_cap_thinking" || reason === "output_cap_tool_call") {
    return "Asking again with a larger output limit.";
  }
  if (SPENT[reason]) return "The partial reply was withdrawn; asking the backup.";
  return "The partial reply was withdrawn; asking again.";
}

/** Map one daemon event to a timeline entry, or null when it isn't shown. */
export function eventToEntry(event: DaemonEventUnion): TimelineEntry | null {
  switch (event.type) {
    case "tool_call":
      return {
        id: `tool_call:${event.seq}`,
        kind: "tool_call",
        seq: event.seq,
        toolCallId: event.tool_call_id,
        title: event.name,
        preview: summarizeArguments(event.arguments),
        details: {
          name: event.name,
          arguments: event.arguments,
          decision_class: event.decision_class ?? null,
        },
        ...workerOf(event),
      };
    case "tool_result":
      return {
        id: `tool_result:${event.seq}`,
        kind: "tool_result",
        seq: event.seq,
        toolCallId: event.tool_call_id,
        title:
          event.error_code === "approval_denied"
            ? "Denied"
            : event.error_code === ASK_HELD
              ? "Asked at the end"
              : event.waits_for === "goal"
                ? "Waiting for the goal first"
                : event.error_code === HELD_BACK
                  ? "Not run yet"
                  : event.error_code === NOT_RUN || event.error_code === NOT_BEGUN
                    ? "Not run"
                    : event.error_code === CUT
                      ? "Cut off by a restart"
                      : event.status === "success"
                        ? "Result"
                        : "Error",
        preview: truncate(event.output),
        details: {
          status: event.status,
          error_code: event.error_code ?? null,
          output: event.output,
          truncated: event.truncated,
          ...(event.masked ? { hidden: MASKED_NOTE } : {}),
          // fs_write/fs_edit results carry a diff for syntax highlighting (AC #3)
          diff: event.diff ?? null,
          // A delegate's worker steps (TD-5117); absent for every other tool.
          ...(event.transcript !== undefined && event.transcript.length > 0
            ? { transcript: event.transcript }
            : {}),
          // The formatter/linter hooks a write ran, with their times (TD-5135).
          ...(event.hooks !== undefined && event.hooks.length > 0
            ? { after_write: formatHookRuns(event.hooks) }
            : {}),
        },
        ...(event.hooks !== undefined && event.hooks.length > 0
          ? { progress: hookSummary(event.hooks) }
          : {}),
        ...workerOf(event),
      };
    case "approval_request":
      return {
        id: `approval:${event.seq}`,
        kind: "approval",
        seq: event.seq,
        toolCallId: event.tool_call_id,
        title: event.summary,
        preview: `${event.tool_name} · Class ${event.decision_class}`,
        details: {
          tool_name: event.tool_name,
          arguments: event.arguments,
          decision_class: event.decision_class,
          reason: event.reason,
          // Flipped to "approved"/"denied" by its answer, or by the call's result.
          status: "pending",
        },
        // A child's card (TD-5268) goes with its run, as its calls do.
        ...workerOf(event),
      };
    case "decision_logged":
      return {
        id: `decision:${event.seq}`,
        kind: "decision",
        seq: event.seq,
        title: `Class ${event.decision_class}`,
        preview: event.what,
        details: {
          decision_class: event.decision_class,
          what: event.what,
          // The rule that fired (AC #5)
          why: event.why,
          commit: event.commit,
        },
        ...workerOf(event),
      };
    case "verify_result":
      return {
        id: `verify:${event.seq}`,
        kind: "verify",
        seq: event.seq,
        // TD-5520: a review with no readable answer is not a verdict.
        title: event.pending
          ? "Verify pending"
          : event.verdict === "error"
            ? "Not reviewed"
            : `Verify ${event.verdict}`,
        preview: event.summary,
        details: {
          verdict: event.verdict,
          summary: event.summary,
          cost: event.cost,
          pending: event.pending ?? false,
        },
      };
    case "tier_switched":
      return {
        id: `tier_switch:${event.seq}`,
        kind: "tier_switch",
        seq: event.seq,
        title: `${event.previous ?? "default"} → ${event.tier}`,
        preview: `Routing switched to ${event.tier}`,
        details: { tier: event.tier, previous: event.previous ?? null },
      };
    case "model_fallback":
      // TD-5120: the tier's endpoint was down; the turn went to a backup.
      // The title leads with where it went, for a narrow activity pane.
      return {
        id: `fallback:${event.seq}`,
        kind: "fallback",
        seq: event.seq,
        title: `${event.tier} → ${event.to_model}`,
        preview: fallbackPreview(event),
        details: {
          tier: event.tier,
          from_model: event.from_model,
          from_host: event.from_host,
          to_model: event.to_model,
          to_host: event.to_host,
          fallback: event.fallback,
          reason: event.reason,
        },
      };
    case "context_compacted": {
      // TD-5109: say who asked, and what the summary was told to keep.
      const trigger = event.trigger ?? "auto";
      if (trigger === "inflight_trim" || trigger === "clear_stale") return trimEntry(event, trigger);
      if (trigger === "size_refusal") return sizeRefusalEntry(event);
      if (trigger === "fold") return foldEntry(event);
      const guidance = event.guidance ?? null;
      const tokens = `${event.tokens_before} → ${event.tokens_after} tokens (${event.dropped_messages} dropped)`;
      // TD-5519: the summary model failed, so the agent works on with less.
      const failed = event.fallback ?? null;
      const counts = failed !== null ? `${truncate(failed, 80)} · ${tokens}` : tokens;
      return {
        id: `compaction:${event.seq}`,
        kind: "compaction",
        seq: event.seq,
        title: failed !== null ? "Summary failed, messages shortened" : compactionTitle(trigger),
        preview: guidance !== null ? `${counts} · keeping: ${truncate(guidance, 80)}` : counts,
        details: {
          dropped_messages: event.dropped_messages,
          kept_messages: event.kept_messages,
          tokens_before: event.tokens_before,
          tokens_after: event.tokens_after,
          trigger,
          guidance,
          ...(failed !== null ? { summary_error: failed } : {}),
        },
      };
    }
    case "files_restored": {
      // TD-5125: "Restore files to here" put files back, from any window.
      const changed = event.restored.length + event.removed.length;
      const left = event.left_alone.length;
      return {
        id: `restore:${event.seq}`,
        kind: "restore",
        seq: event.seq,
        title: event.undoes == null ? "Files restored" : "Restore undone",
        preview:
          `${changed} file(s) back to before ${event.undoes == null ? "an earlier message" : "the restore"}` +
          (left > 0 ? ` · ${left} changed by ${event.undo_point == null ? "hand" : "others"} left alone` : ""),
        details: {
          turn_id: event.turn_id,
          restored: event.restored,
          removed: event.removed,
          left_alone: event.left_alone,
          lfs_pointers: event.lfs_pointers,
          ...(event.undo_point == null ? {} : { undo_point: event.undo_point }),
          ...(event.undoes == null ? {} : { undoes: event.undoes }),
          ...((event.git_state ?? []).length > 0 ? { git_state: event.git_state } : {}),
          ...((event.not_done ?? []).length > 0 ? { not_done: event.not_done } : {}),
          ...(event.root ? { root: event.root } : {}),
        },
      };
    }
    case "steering_reloaded":
      return {
        id: `steering_reload:${event.seq}`,
        kind: "steering_reload",
        seq: event.seq,
        title: "Steering reloaded",
        preview: `${event.source_count} source(s), hash ${event.prefix_hash}`,
        details: {
          prefix_hash: event.prefix_hash,
          prefix_tokens: event.prefix_tokens,
          steering_tokens: event.steering_tokens,
          source_count: event.source_count,
        },
      };
    case "rule_activated":
      return {
        id: `rule_activated:${event.seq}`,
        kind: "steering_reload",
        seq: event.seq,
        title: "Rule activated",
        preview: event.rule_path,
        details: {
          rule_path: event.rule_path,
          session_id: event.session_id,
        },
      };
    case "assistant_retract":
      // An answer that was only a line for the app: nobody saw it.
      if (wasForApp(event.reason)) return null;
      // TD-5159: the window took a half-written reply back; this says why.
      return {
        id: `retract:${event.seq}`,
        kind: "retry",
        seq: event.seq,
        title: retractTitle(event.reason),
        preview: retractPreview(event.reason),
        details: { reason: event.reason, response_id: event.response_id },
      };
    case "turn_resumed":
      return {
        id: `resumed:${event.seq}`,
        kind: "retry",
        seq: event.seq,
        title: "TST Desk restarted",
        preview: "The agent goes on.",
        details: { turn_id: event.turn_id },
      };
    case "error":
      return {
        id: entryId("error", event),
        kind: "error",
        seq: event.seq,
        title: event.code,
        preview: event.message,
        details: { code: event.code, message: event.message, session_id: event.session_id ?? null },
      };
    default:
      // assistant_delta, cost_update, boundary_update, checkpoint_notice,
      // ready, instruction_stack, session_list — not activity entries.
      // shell_output and tool_progress merge into their parent tool_call,
      // not shown alone.
      // user_turn, turn_complete and session_state are turn boundaries the
      // Timeline folds itself (see `turnEntry`), since numbering a turn
      // needs the count so far.
      return null;
  }
}

/** Collapse a user message to one scannable line for a turn header. */
function oneLine(text: string, max = 120): string {
  return truncate(text.replace(/\s+/g, " ").trim(), max);
}

/** The header row that opens a turn: the user's message, numbered by the
 *  timeline as it goes. `status` and the measurements start empty and are
 *  filled by the daemon's turn_complete — the UI never times or prices a
 *  turn itself (AGENTS §6). */
export function turnEntry(event: UserTurn, number: number): TimelineEntry {
  return {
    id: `turn:${event.seq}`,
    kind: "turn",
    seq: event.seq,
    title: `Turn ${number}`,
    preview: oneLine(event.content),
    details: {
      turn_id: event.turn_id,
      number,
      // TD-5132: the diff comments this message carried, for the Files pane.
      line_comments: event.line_comments ?? null,
      // running → complete | failed (turn_complete), or cancelled |
      // interrupted when the session stops with the turn still open.
      status: "running",
      duration: null,
      cost: null,
      tokens: null,
      tier: null,
      error_code: null,
    },
  };
}

/**
 * The session an event belongs to, or null when it names none.
 *
 * A daemon error is written straight to the socket rather than through a
 * session's event log (core/tstd/protocol.py `build_error`), so it may carry
 * no session at all — and an event that names no session is not this
 * session's activity. Those surface through TD-1008's notification lane,
 * which is where a daemon-level failure belongs.
 */
function eventSessionId(event: DaemonEventUnion): string | null {
  if (!("session_id" in event)) return null;
  return event.session_id ?? null;
}

/** The states after which a turn's calls wait no more (the audit writer's). */
const TURN_ENDS: ReadonlySet<SessionState["state"]> = new Set(["complete", "failed", "cancelled", "interrupted"]);

/** What an approval's entry says for each answer. */
const ANSWERED: Record<ApprovalResult, "approved" | "denied" | "cancelled"> = {
  approved: "approved",
  always_allowed: "approved",
  skip_all: "approved",
  denied: "denied",
  timed_out: "denied",
  stopped: "cancelled",
};

/** Accumulates a session's events into an ordered list of timeline entries. */
export class Timeline {
  private _entries: TimelineEntry[];
  /** The session whose activity this timeline shows; null when unbound. */
  private _sessionId: string | null = null;
  /** Highest log position already folded in — see `push`. */
  private _lastSeq = 0;
  /** Turns opened so far; the next header takes the next number. */
  private _turns = 0;
  /** TD-5423: per worker run, the entry of the call that started it, fixed
   *  when its `worker_run_started` came; null when that call was not here. */
  private _runs = new Map<string, string | null>();
  /** TD-5423: each call id waiting for its result, as the audit writer keeps
   *  it: the entry of the latest call under it, and whether another call
   *  with that id was still waiting when it came (two in one reply). */
  private _waiting = new Map<string, { entry: string; shared: boolean }>();
  /** TD-5540: where each call's latest approval card sits in `_entries`, which
   *  only grows or is emptied whole. Every result asks for one and nearly none
   *  has one, so a search froze the window on a chat of thousands of steps. */
  private _approvalAt = new Map<string, number>();

  /** Storage is injected so the caller can supply a reactive (`$state`) array. */
  constructor(storage: TimelineEntry[] = []) {
    this._entries = storage;
  }

  /** The bound session, or null. */
  get sessionId(): string | null {
    return this._sessionId;
  }

  /**
   * Show a different session's activity (TD-1009).
   *
   * The daemon's event log is the record, so a switch drops what the previous
   * session left here and lets the bind's attach replay rebuild the new one.
   * The window keeps no second copy of a history it would then have to hold
   * in step — the pane is a view of the log, not a store of it.
   *
   * Re-binding the session already shown is a no-op, deliberately: an attach
   * that replays only the gap (a reconnect, TD-1716's resume) would otherwise
   * empty the pane with nothing coming back to refill it.
   */
  bind(sessionId: string | null): void {
    if (sessionId === this._sessionId) return;
    this._sessionId = sessionId;
    this.clear();
  }

  /** The chronological entries, in arrival (seq) order. */
  get entries(): readonly TimelineEntry[] {
    return this._entries;
  }

  get length(): number {
    return this._entries.length;
  }

  /**
   * Push a validated daemon event into the timeline.
   *
   * One connection carries every session the window follows, so an event
   * belonging to another one is not this pane's activity and is dropped
   * (TD-1009). Within the session, `seq` is the log position: an attach
   * replays from a requested seq, so an event at or below what we already
   * folded is that replay handing back an entry already on screen, not a
   * second occurrence of it. Dropping it here means no re-attach can double
   * count, whatever the client's own duplicate detection did or did not do.
   *
   * A daemon error carries no seq — it bypasses the event log — so there is
   * nothing to compare it against and nothing that can replay it.
   */
  push(event: DaemonEventUnion): void {
    if (this._sessionId === null || eventSessionId(event) !== this._sessionId) return;
    const seq: unknown = event.seq;
    if (typeof seq === "number") {
      if (seq <= this._lastSeq) return;
      this._lastSeq = seq;
    }
    if (event.type === "shell_output") {
      this._mergeShellOutput(event);
      return;
    }
    if (event.type === "tool_progress") {
      const target = this._findToolCall(event.tool_call_id);
      if (target !== null) target.progress = formatProgress(event);
      return;
    }
    // Turn boundaries: the user's message opens a group, turn_complete
    // closes it with the daemon's own duration and cost, and a session that
    // stops with a turn still open settles that turn as stopped.
    if (event.type === "user_turn") {
      this._turns += 1;
      this._entries.push(turnEntry(event, this._turns));
      return;
    }
    if (event.type === "turn_retried") {
      // TD-5530: the failed turn runs again, so its header is open again.
      const turn = this._findTurn();
      if (turn !== null) {
        turn.details.status = "running";
        turn.details.error_code = null;
      }
      return;
    }
    if (event.type === "turn_resumed") {
      // TD-5587: the stop settled the header; the turn runs on.
      const turn = this._findTurn();
      if (turn !== null) turn.details.status = "running";
    }
    if (event.type === "approval_request") {
      const before = this._askedBefore(event.tool_call_id);
      if (before !== null) {
        before.details.status = "pending";
        return;
      }
    }
    if (event.type === "approval_answered") {
      const approval = this._findApproval(event.tool_call_id);
      if (approval !== null) approval.details.status = ANSWERED[event.outcome];
      return;
    }
    if (event.type === "turn_complete") {
      this._closeTurn(event);
      return;
    }
    if (event.type === "session_state") {
      // A turn that ended leaves nothing waiting: its id reused next turn
      // (`call_0`) shares it with no one, as the audit writer has it.
      if (TURN_ENDS.has(event.state)) this._waiting.clear();
      this._settleTurn(event.state);
      return;
    }
    if (event.type === "worker_run_started") {
      this._startRun(event.worker_id, event.parent_call_id);
      return;
    }
    const entry = eventToEntry(event);
    if (entry !== null) {
      const parent = entry.workerId === undefined ? undefined : this._runs.get(entry.workerId);
      if (parent) entry.runParent = parent;
      this._entries.push(entry);
      if (entry.kind === "approval" && entry.toolCallId !== undefined) {
        this._approvalAt.set(entry.toolCallId, this._entries.length - 1);
      }
      if (event.type === "tool_call") {
        const shared = this._waiting.has(event.tool_call_id);
        this._waiting.set(event.tool_call_id, { entry: entry.id, shared });
      }
    }
    if (event.type === "tool_result") this._waiting.delete(event.tool_call_id);
    // A tool_result resolves the pending approval for its tool call: reflect
    // the choice on the approval entry so resolved cards show what was chosen
    // (TD-1007 AC #6).
    if (event.type === "tool_result") {
      const approval = this._findApproval(event.tool_call_id);
      if (approval !== null) {
        // A worker stopped while its card was still open is answered
        // "approval_stopped" (TD-5423): nobody approved it. One stopped after
        // the person approved it is "cancelled", and stays approved here, as
        // the audit records it.
        approval.details.status =
          event.error_code === "approval_denied"
            ? "denied"
            : event.error_code === "approval_stopped"
              ? "cancelled"
              : "approved";
        this._approvalAt.delete(event.tool_call_id);
      }
    }
  }

  /** Push a batch in one pass (e.g. a replayed attach window). */
  pushAll(events: Iterable<DaemonEventUnion>): void {
    for (const event of events) this.push(event);
  }

  /** Drop all entries and the log position they were folded from. Mutates in
   *  place — reassigning would detach injected reactive storage. */
  clear(): void {
    this._entries.length = 0;
    this._lastSeq = 0;
    this._turns = 0;
    this._runs.clear();
    this._waiting.clear();
    this._approvalAt.clear();
  }

  /** TD-5423: link a run to the call being dispatched when it started: the
   *  one waiting under that id. Fixed for the whole run; a later call reusing
   *  the id never takes it. None waiting, or two sharing the id (review round
   *  4): the run stands alone, as the audit leaves it on no call's row, rather
   *  than under a guess. */
  private _startRun(workerId: string, parentCallId: string): void {
    if (this._runs.has(workerId)) return;
    const waiting = this._waiting.get(parentCallId);
    this._runs.set(workerId, waiting === undefined || waiting.shared ? null : waiting.entry);
  }

  /** Fill the open turn's header with what the daemon measured. A
   *  turn_complete with no header above it (an attach window that opened
   *  mid-turn) has nothing to annotate and is dropped. */
  private _closeTurn(event: TurnComplete): void {
    const turn = this._findTurn();
    if (turn === null) return;
    turn.details.status = event.failed ? "failed" : "complete";
    turn.details.duration = event.duration;
    turn.details.cost = event.cost;
    turn.details.tokens = event.tokens;
    turn.details.tier = event.tier;
    turn.details.error_code = event.error_code;
  }

  /** A session that stops mid-turn leaves the header saying "running"
   *  forever unless the stop is written onto it. Only a still-running turn
   *  is touched: once turn_complete has spoken, the state event is old news. */
  private _settleTurn(state: SessionState["state"]): void {
    if (state !== "cancelled" && state !== "interrupted" && state !== "failed") return;
    const turn = this._findTurn();
    if (turn === null || turn.details.status !== "running") return;
    turn.details.status = state;
  }

  /** Most recent turn header, if any. */
  private _findTurn(): TimelineEntry | null {
    for (let i = this._entries.length - 1; i >= 0; i--) {
      if (this._entries[i].kind === "turn") return this._entries[i];
    }
    return null;
  }

  /** Append a shell_output chunk to the live buffer of its tool_call entry. */
  private _mergeShellOutput(event: Extract<DaemonEventUnion, { type: "shell_output" }>): void {
    const target = this._findToolCall(event.tool_call_id);
    // An orphan chunk (no tool_call yet seen) carries no displayable parent;
    // drop it rather than fabricate an entry out of order.
    if (target === null) return;
    if (event.stream === "stdout") {
      target.stdout = (target.stdout ?? "") + event.chunk;
    } else {
      target.stderr = (target.stderr ?? "") + event.chunk;
    }
  }

  /** Most recent entry carrying the given tool_call_id, if any. */
  private _findToolCall(toolCallId: string): TimelineEntry | null {
    for (let i = this._entries.length - 1; i >= 0; i--) {
      if (this._entries[i].toolCallId === toolCallId) return this._entries[i];
    }
    return null;
  }

  /** Most recent approval entry for the given tool_call_id, if any. */
  /** The entry of a card that is open again after a restart (TD-5587): one for
   *  one question, also when it was answered and the call had not begun. */
  private _askedBefore(toolCallId: string): TimelineEntry | null {
    const approval = this._findApproval(toolCallId);
    // A later turn can use the id for a call of its own.
    const turn = this._findTurn();
    return approval !== null && turn !== null && (approval.seq ?? 0) > (turn.seq ?? 0) ? approval : null;
  }

  private _findApproval(toolCallId: string): TimelineEntry | null {
    const at = this._approvalAt.get(toolCallId);
    return at === undefined ? null : this._entries[at];
  }
}
