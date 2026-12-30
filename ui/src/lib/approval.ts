// Approval-card model (TD-1007).
//
// Pure, DOM-free transformation of an `approval_request` event into the
// shape the card renders, plus the client messages the card sends back.
// Kept free of runes and Tauri imports so it unit-tests under vitest's node
// environment (like timeline.ts). The runes layer lives in approval-store.svelte.ts.

import type {
  AlwaysAllow,
  AlwaysAllowTool,
  ApprovalRequest,
  ApprovalSandbox,
  ApprovalWorker,
  Approve,
  Deny,
  PolicyRuleSummary,
} from './protocol';

/** A pending approval, reduced from the daemon event to what the card shows. */
export interface PendingApproval {
  sessionId: string;
  toolCallId: string;
  toolName: string;
  arguments: Record<string, unknown>;
  decisionClass: 'A' | 'B' | 'C';
  summary: string;
  reason: string;
  /** Rule the daemon proposes to auto-approve this call forever (TD-803), or null. */
  proposedAlwaysAllow: PolicyRuleSummary | null;
  /** TD-5586: the rule that allows this outside tool whatever it is given, or null. */
  proposedAllowTool: PolicyRuleSummary | null;
  /** TD-5471: the daemon's words for an Always-allow offer that is not a
   *  workspace rule ("Always allow on <site>"), or null. */
  alwaysAllowText: string | null;
  /** TD-5268: the child that is asking, or null for the session's own agent. */
  worker: ApprovalWorker | null;
  /** TD-5423: the child's run, from the daemon; null for the session's own
   *  agent and for an older daemon's card. */
  workerId: string | null;
  /** TD-5294: what a shell call would run in, or null. */
  sandbox: ApprovalSandbox | null;
  /** APPROVE-03: the diff a write would make, from the daemon, or null. */
  diff: string | null;
  /** Bumped when an existing card's shown call changes under the same toolCallId (TD-5593). */
  revision?: number;
}

/** What a card shows of a call: used to detect when a re-asked call under the
 *  same toolCallId changed and to scope kept answers to that exact call. */
export function approvalShown(approval: PendingApproval): unknown[] {
  return [
    approval.toolName,
    approval.summary,
    approval.arguments,
    approval.diff ?? null,
    approval.reason,
    approval.decisionClass,
    approval.proposedAlwaysAllow,
    approval.proposedAllowTool,
    approval.alwaysAllowText,
    approval.sandbox,
    approval.worker ?? null,
    approval.workerId ?? null,
  ];
}

/** "New file, N lines" or "Changes N lines", for a write card's diff (APPROVE-03). */
export function diffHeadline(diff: string): string {
  const lines = diff.split("\n");
  const added = lines.filter((l) => l.startsWith("+") && !l.startsWith("+++")).length;
  const removed = lines.filter((l) => l.startsWith("-") && !l.startsWith("---")).length;
  const plural = (n: number): string => `${n} ${n === 1 ? "line" : "lines"}`;
  if (lines.some((l) => l.startsWith("@@ -0,0 "))) return `New file, ${plural(added)}`;
  return added + removed === 0 ? "No change" : `Changes ${plural(added + removed)}`;
}

// The body of a card leads with the one argument that says what will happen, the
// command for a shell call, and folds the rest under it. A wall of JSON made
// every approval look like the same one.
const LEAD_KEYS = ["command", "cmd", "content", "path", "url", "query", "pattern"] as const;

/** What a card shows of a call. */
export interface CallParts {
  /** APPROVE-03: the would-be diff for a write, from the daemon. */
  diff: string | null;
  lead: { key: string; value: string } | null;
  /** The other arguments, as text. */
  rest: string | null;
}

export function callParts(call: { arguments: unknown; diff?: string | null }): CallParts {
  const given = call.arguments;
  const args =
    typeof given === "object" && given !== null && !Array.isArray(given)
      ? (given as Record<string, unknown>)
      : {};
  const diff = call.diff ?? (typeof args.diff === "string" ? args.diff : null);
  const key = LEAD_KEYS.find((name) => typeof args[name] === "string" && (args[name] as string).trim() !== "");
  const rest = Object.entries(args).filter(([name]) => name !== "diff" && name !== key);
  return {
    diff,
    lead: key === undefined ? null : { key, value: args[key] as string },
    rest: rest.length === 0 ? null : JSON.stringify(Object.fromEntries(rest), null, 2),
  };
}

/** Map an approval_request event to the card's pending-approval shape. */
export function approvalFromEvent(event: ApprovalRequest): PendingApproval {
  return {
    sessionId: event.session_id,
    toolCallId: event.tool_call_id,
    toolName: event.tool_name,
    arguments: event.arguments,
    decisionClass: event.decision_class,
    summary: event.summary,
    reason: event.reason,
    proposedAlwaysAllow: event.proposed_always_allow ?? null,
    proposedAllowTool: event.proposed_allow_tool ?? null,
    alwaysAllowText: event.always_allow_label?.trim() || null,
    worker: event.worker ?? null,
    workerId: event.worker_id ?? null,
    sandbox: event.sandbox ?? null,
    diff: event.diff ?? null,
  };
}

/** The line under a child's card title: which child, doing what, and where
 *  its files are. "" for the session's own agent (TD-5268). */
export function workerLine({ worker }: { worker?: ApprovalWorker | null }): string {
  if (!worker) return "";
  const who =
    worker.kind === "check"
      ? "A check"
      : worker.agent
        ? `The worker "${worker.agent}"`
        : worker.kind === "research"
          ? "A research worker"
          : "A worker";
  const what = worker.label ? `, on: ${worker.label}` : "";
  const where = worker.worktree_branch
    ? `. It works in a copy of its own (${worker.worktree_branch}), so the paths here are in that copy`
    : "";
  return `${who} is asking${what}${where}.`;
}

/** Whether a finished call takes this card with it: the call itself. Since
 *  TD-5423 a child's every call is answered on the session's log, so a card
 *  that names its run goes with its own result alone: call ids repeat, and a
 *  later `call_0` must not take a background worker's open card. An older
 *  daemon's child card (no run) also goes with the delegate or workflow call
 *  that started the child (TD-5268), whose own calls reported no result. */
export function settledBy(approval: PendingApproval, toolCallId: string): boolean {
  if (approval.toolCallId === toolCallId) return true;
  return approval.workerId === null && approval.worker?.parent_call_id === toolCallId;
}

/**
 * Class-C calls are the dangerous ones (the wall — policy can never run
 * them automatically); class B merely requires approval. Class A never
 * reaches a card at all.
 */
export function isDangerous(approval: PendingApproval): boolean {
  return approval.decisionClass === 'C';
}

/** The client message that approves the call. */
export function approveMessage(approval: PendingApproval): Approve {
  return {
    type: 'approve',
    session_id: approval.sessionId,
    tool_call_id: approval.toolCallId,
  };
}

/** The client message that denies the call, with an optional note for the model. */
export function denyMessage(approval: PendingApproval, reason?: string): Deny {
  return {
    type: 'deny',
    session_id: approval.sessionId,
    tool_call_id: approval.toolCallId,
    reason: reason?.trim() ? reason : null,
  };
}

/**
 * Whether the card may offer Always allow. The daemon only attaches
 * `proposed_always_allow` when a rule can be generated — which it refuses
 * for class-C calls (the wall) — or its own offer for a signed-in site
 * (TD-5471). Guarding on the class too keeps the intent explicit and the
 * button absent for anything dangerous (AC #2/#4).
 */
export function isAlwaysAllowable(approval: PendingApproval): boolean {
  return (
    approval.decisionClass !== 'C' &&
    (approval.proposedAlwaysAllow !== null || approval.alwaysAllowText !== null)
  );
}

/** Whether the card may offer the whole tool (TD-5586): the daemon proposes it
 *  only for a tool of an MCP server or a plugin, and never for class C. */
export function isToolAllowable(approval: PendingApproval): boolean {
  return approval.decisionClass !== 'C' && approval.proposedAllowTool !== null;
}

/** The offer for the whole tool. Beside it the other one says that it is for this call. */
export const ALLOW_TOOL_OFFER = 'Always allow this tool, whatever the input';

/** The Always-allow offer as the card words it: the daemon's own words when
 *  it sent them (a site is not a workspace rule), else the workspace rule. */
export function alwaysAllowOffer(approval: PendingApproval, besideTool = false): string {
  if (approval.alwaysAllowText !== null) return approval.alwaysAllowText;
  return besideTool ? 'Always allow this exact call' : 'Always allow in workspace';
}

/** The client message that records an always-allow rule and resolves the call. */
export function alwaysAllowMessage(approval: PendingApproval): AlwaysAllow {
  return {
    type: 'always_allow',
    session_id: approval.sessionId,
    tool_call_id: approval.toolCallId,
  };
}

/** The client message that allows the whole tool from now on and resolves the call. */
export function allowToolMessage(approval: PendingApproval): AlwaysAllowTool {
  return {
    type: 'always_allow_tool',
    session_id: approval.sessionId,
    tool_call_id: approval.toolCallId,
  };
}

/** Human-readable description of the proposed rule, for the button's tooltip. */
export function alwaysAllowLabel(approval: PendingApproval): string {
  const rule = approval.proposedAlwaysAllow;
  if (!rule) return approval.alwaysAllowText ?? '';
  return `${rule.tool}(${ruleArgsText(rule)}) → ${rule.effect}`;
}

/**
 * A rule's args as a person reads them (TD-5149). Always allow saves the
 * exact path or command with `*`, `?` and `[` escaped (`app/[[]id]/page.tsx`);
 * the daemon sends the text that matches as `exact`, and "exactly" keeps it
 * from reading as a glob. A glob shows as written.
 */
export function ruleArgsText(rule: PolicyRuleSummary): string {
  return rule.exact != null ? `exactly ${rule.exact}` : rule.args;
}
