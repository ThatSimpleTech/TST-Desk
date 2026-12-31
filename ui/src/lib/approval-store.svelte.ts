// Reactive approval-card store (TD-1007, TD-1014, TD-3702).
//
// The runes layer over the approval model. Subscribes to the daemon event
// stream: an `approval_request` adds a card, and the `approval_answered` of
// whoever answered it removes it (TD-5611), or the call's `tool_result` (the
// timeline records the choice separately).
// `approve`/`deny` send the client messages through the connection.
// A browser attach uses this same store — there is no second remote list.
//
// Cards are scoped to the bound session the same way the timeline and the
// decisions pane are (TD-1009 / TD-1203). A leftover card from a previous
// session, or a replayed request whose call the daemon already resolved,
// is what produced `no_pending_approval` on Approve.
//
// TD-5015: the hub never queues a decision for another computer. Unless the
// lane there is open it answers `machine_unreachable` at once, so a card for
// a bridged session is decided only while its computer is connected, and one
// already sent comes back if the hub reports it never got there.

import {
  allowToolMessage,
  alwaysAllowMessage,
  approvalFromEvent,
  approvalShown,
  approveMessage,
  denyMessage,
  settledBy,
  type PendingApproval,
} from './approval';
import { isBridged } from './bridged-id';
import { answersBack, answersFor, answersSent, forgetAnswers, markOf } from './card-answers';
import { onDaemonEvent, sendToDaemon } from './connection-status.svelte.js';
import { sessionMachineUp } from './machines.svelte.js';
import type { ApprovalRequest, ClientMessageUnion } from './protocol';

export const pending = $state<PendingApproval[]>([]);

/** The session the footer is showing cards for. Null = unbound, show none. */
let boundSessionId: string | null = null;

/** Cards for another computer's session that left on a send and await the
 *  event that proves the decision arrived, by tool call id. */
const sentRemote = new Map<string, PendingApproval>();

/** Calls decided here that have no result yet. After a restart the turn asks
 *  for a card's call again, and takes the decision that came before it did
 *  (TD-5587): the card doesn't come back for it. What was asked again is kept:
 *  when it shows something else by then, the decision doesn't count (TD-5593). */
const decided = new Map<string, ApprovalRequest | null>();

// The array is mutated (never reassigned) so `pending` can stay an exported
// `$state` binding: Svelte 5 deep-proxies the array, so push/splice invalidate
// through it (mirrors timeline-store.svelte.ts / chat-store.svelte.ts).
onDaemonEvent((event) => {
  if (event.type === 'approval_request') {
    if (boundSessionId === null || event.session_id !== boundSessionId) return;
    // Asked again after a restart: the file may have changed since (TD-5593).
    const next = approvalFromEvent(event);
    const shown = pending.findIndex((p) => p.toolCallId === event.tool_call_id);
    if (shown !== -1) {
      const prev = pending[shown];
      if (markOf(approvalShown(prev)) !== markOf(approvalShown(next))) {
        forget(event.tool_call_id);
        pending[shown] = { ...next, revision: (prev.revision ?? 0) + 1 };
      }
    } else if (decided.has(event.tool_call_id)) {
      decided.set(event.tool_call_id, event);
    } else {
      pending.push(next);
    }
  } else if (event.type === 'turn_resumed') {
    // A decision from before this restart may have been lost with it.
    if (event.session_id === boundSessionId) decided.clear();
  } else if (event.type === 'error' && event.code === 'no_pending_approval') {
    const again = decided.get(event.tool_call_id ?? '');
    for (const toolCallId of decided.keys()) forget(toolCallId);
    decided.clear();
    if (again && again.session_id === boundSessionId) {
      pending.push({ ...approvalFromEvent(again), revision: 1 });
    }
  } else if (event.type === 'approval_answered') {
    // Here, in another window, or on a phone: the call runs from now on.
    if (event.session_id === boundSessionId) over(event.tool_call_id);
  } else if (event.type === 'tool_result') {
    if (boundSessionId === null || event.session_id !== boundSessionId) return;
    over(event.tool_call_id);
    decided.delete(event.tool_call_id);
    // TD-5268: a child's cards go when the call that started the child returns.
    for (const card of pending.filter((p) => settledBy(p, event.tool_call_id))) {
      forget(card.toolCallId);
      dismiss(card.toolCallId);
    }
  } else if (event.type === 'turn_complete') {
    // A turn that ended has no live approvals left (workers stop before turn_complete).
    if (event.session_id === boundSessionId) clearAll();
  } else if (
    event.type === 'session_state' &&
    (event.state === 'failed' ||
      event.state === 'complete' ||
      (event.state === 'cancelled' &&
        event.reason !== 'daemon shutdown' &&
        event.reason !== 'task cancelled'))
  ) {
    // A cancelled or finished session drops pending cards; daemon shutdown keeps them
    // visible so a resumed turn can pick up where it left off (TD-5587).
    if (event.session_id === boundSessionId) clearAll();
  } else if (event.type === 'error' && event.code === 'machine_unreachable') {
    if (boundSessionId === null || event.session_id !== boundSessionId) return;
    restoreUndelivered();
  } else if (event.type === 'replay_done' && event.session_id === boundSessionId) {
    answersFor(boundSessionId, 'approval', [...pending.map((p) => p.toolCallId), ...decided.keys()]);
  }
});

/** Put back every card whose decision the hub could not deliver. */
function restoreUndelivered(): void {
  answersBack(boundSessionId, [...sentRemote.keys()].map(cardOf));
  for (const approval of sentRemote.values()) {
    if (!isPending(approval.toolCallId)) pending.push(approval);
    decided.delete(approval.toolCallId);
  }
  sentRemote.clear();
}

/** Point the footer at a session, or at nothing (TD-1014).
 *
 * Same contract as the timeline and the decisions pane: a switch drops
 * what the previous session left, and the bind's attach replay rebuilds
 * anything still pending. Re-binding the session already shown is a
 * no-op so a reconnect that replays only the gap does not empty the
 * footer with nothing coming back to refill it.
 */
export function bindApprovals(sessionId: string | null): void {
  if (sessionId === boundSessionId) return;
  boundSessionId = sessionId;
  pending.splice(0, pending.length);
  sentRemote.clear();
  decided.clear();
}

const cardOf = (toolCallId: string): string => `approval:${toolCallId}`;

/** What was typed and ticked on it is of no more use (TD-5611). */
function forget(toolCallId: string): void {
  forgetAnswers(boundSessionId, [cardOf(toolCallId)]);
}

/** Nobody is asked for this call any more. */
function over(toolCallId: string): void {
  sentRemote.delete(toolCallId);
  if (decided.has(toolCallId) || isPending(toolCallId)) forget(toolCallId);
  dismiss(toolCallId);
}

/** Drop every pending card and kept answer once the turn or session is over (W3C-2). */
function clearAll(): void {
  const ids = new Set<string>([
    ...pending.map((p) => p.toolCallId),
    ...decided.keys(),
    ...sentRemote.keys(),
  ]);
  for (const toolCallId of ids) forget(toolCallId);
  pending.splice(0, pending.length);
  sentRemote.clear();
  decided.clear();
}

function dismiss(toolCallId: string): void {
  const idx = pending.findIndex((p) => p.toolCallId === toolCallId);
  if (idx !== -1) pending.splice(idx, 1);
}

function isPending(toolCallId: string): boolean {
  return pending.some((p) => p.toolCallId === toolCallId);
}

/** False while the card's session is on a computer that isn't connected:
 *  the hub would refuse the decision rather than queue it. */
export function canDecide(approval: PendingApproval): boolean {
  return sessionMachineUp(approval.sessionId);
}

/** Send one decision. The card leaves when the send lands, not when
 *  `tool_result` arrives — a second click on a parked card was
 *  `no_pending_approval`. */
function decide(approval: PendingApproval, msg: ClientMessageUnion): void {
  if (!isPending(approval.toolCallId) || !canDecide(approval)) return;
  if (!sendToDaemon(msg)) return;
  if (isBridged(approval.sessionId)) sentRemote.set(approval.toolCallId, approval);
  decided.set(approval.toolCallId, null);
  answersSent(approval.sessionId, [cardOf(approval.toolCallId)]);
  dismiss(approval.toolCallId);
}

/** Approve the pending call. */
export function approve(approval: PendingApproval): void {
  decide(approval, approveMessage(approval));
}

/** Deny the pending call, optionally passing a note back to the model. */
export function deny(approval: PendingApproval, note?: string): void {
  decide(approval, denyMessage(approval, note));
}

/** Always allow this call in the workspace, then resolve it as approved. */
export function alwaysAllow(approval: PendingApproval): void {
  decide(approval, alwaysAllowMessage(approval));
}

/** Allow the whole outside tool in the workspace, then resolve this call as approved (TD-5586). */
export function alwaysAllowTool(approval: PendingApproval): void {
  decide(approval, allowToolMessage(approval));
}
