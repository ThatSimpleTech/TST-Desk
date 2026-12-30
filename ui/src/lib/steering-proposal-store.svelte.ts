// Reactive steering-proposal store (TD-5140).
//
// Same bind-and-clear contract as the memory and approval cards (TD-1014):
// a switch drops what the previous session left, and the bind's attach
// replay rebuilds every proposal still open. Unlike memory, a decision is
// an event in the log (`steering_decision`), so a card leaves when the
// daemon says it was decided, not when the click is sent: a stale file
// swaps the card for a fresh diff (`replaces`), and a refusal stays on the
// card as a notice. A restart closes open proposals in the log (`expired`),
// so a replay does not bring them back; a card the daemon still says it
// does not hold keeps the daemon's words and only offers Dismiss.

import {
  acceptMessage,
  editMessage,
  proposalFromEvent,
  rejectMessage,
  STEERING_VERBS,
  type PendingSteeringProposal,
} from "./steering-proposal";
import { answersBack, answersFor, answersSent, forgetAnswers } from "./card-answers";
import { onDaemonEvent, sendToDaemon } from "./connection-status.svelte.js";
import { claimInline } from "./inline-errors";

export const pending = $state<PendingSteeringProposal[]>([]);

/** The session the cards belong to. Null = unbound. */
let boundSessionId: string | null = null;
/** Proposals the log closed (decided or replaced); a replay must not revive them. */
const closed = new Set<string>();
/** The card the last decision was sent from. A refusal names its card
 *  (`proposal_id`, TD-5158); this is the guess for an older daemon's. */
let lastSent: string | null = null;
/** Answered here, and the daemon has neither decided nor refused yet. The second
 *  click of a double click is for the same card and says nothing new. */
const answered = new Set<string>();

const NOT_SENT =
  "Not sent: the daemon is not connected, or this session runs on another computer.";

onDaemonEvent((event) => {
  if (event.type === "steering_proposal") {
    if (event.session_id !== boundSessionId) return;
    if (event.replaces) close(event.replaces);
    if (closed.has(event.proposal_id) || indexOf(event.proposal_id) !== -1) return;
    const card = proposalFromEvent(event);
    if (card !== null) pending.push(card);
    return;
  }
  if (event.type === "steering_decision") {
    if (event.session_id !== boundSessionId) return;
    close(event.proposal_id);
    return;
  }
  // A new connection has caught up: an answer the old one lost can go out again.
  if (event.type === "replay_done") {
    if (event.session_id !== boundSessionId) return;
    answered.clear();
    answersFor(boundSessionId, "steering", pending.filter((p) => p.open).map((p) => p.proposalId));
    return;
  }
  if (event.type === "error" && STEERING_VERBS.has(event.in_reply_to ?? "")) {
    if (event.session_id != null && event.session_id !== boundSessionId) return;
    if (event.proposal_id == null) answered.clear();
    else answered.delete(event.proposal_id);
    const target = event.proposal_id ?? lastSent;
    if (target === lastSent) lastSent = null;
    if (target === null) return;
    if (event.code === "no_steering_proposal") {
      forgetAnswers(boundSessionId, [cardOf(target)]);
      // Say so on the card: closing it silently reads as "written".
      const card = pending.find((p) => p.proposalId === target);
      if (card !== undefined) {
        card.open = false;
        card.notice = event.message;
        claimInline(event);
      }
      return;
    }
    // A stale file already swapped the card for a fresh one.
    if (event.code !== "steering_proposal_stale") {
      answersBack(boundSessionId, [cardOf(target)]);
      setNotice(target, event.message);
      if (indexOf(target) !== -1) claimInline(event);
    }
  }
});

/** Point the cards at a session, or at nothing (TD-1014). Same session: no-op. */
export function bindSteeringProposal(sessionId: string | null): void {
  if (sessionId === boundSessionId) return;
  boundSessionId = sessionId;
  closed.clear();
  answered.clear();
  lastSent = null;
  pending.splice(0, pending.length);
}

function indexOf(proposalId: string): number {
  return pending.findIndex((p) => p.proposalId === proposalId);
}

function close(proposalId: string): void {
  closed.add(proposalId);
  answered.delete(proposalId);
  const idx = indexOf(proposalId);
  if (idx !== -1) pending.splice(idx, 1);
  forgetAnswers(boundSessionId, [cardOf(proposalId)]);
}

const cardOf = (proposalId: string): string => `steering:${proposalId}`;

function setNotice(proposalId: string, notice: string | null): void {
  const card = pending.find((p) => p.proposalId === proposalId);
  if (card !== undefined) card.notice = notice;
}

function send(proposal: PendingSteeringProposal, msg: Parameters<typeof sendToDaemon>[0]): void {
  const card = pending.find((p) => p.proposalId === proposal.proposalId);
  if (card === undefined || !card.open || answered.has(proposal.proposalId)) return;
  setNotice(proposal.proposalId, null);
  if (sendToDaemon(msg)) {
    lastSent = proposal.proposalId;
    answered.add(proposal.proposalId);
    answersSent(proposal.sessionId, [cardOf(proposal.proposalId)]);
  } else {
    setNotice(proposal.proposalId, NOT_SENT);
  }
}

/** Accept: the daemon writes the proposed text. The card leaves on the decision. */
export function accept(proposal: PendingSteeringProposal): void {
  send(proposal, acceptMessage(proposal));
}

/** Edit, then Save: the daemon writes the user's own text. */
export function saveEdit(proposal: PendingSteeringProposal, content: string): void {
  send(proposal, editMessage(proposal, content));
}

/** Reject: writes nothing; the daemon logs the decision. */
export function reject(proposal: PendingSteeringProposal): void {
  send(proposal, rejectMessage(proposal));
}

/** Dismiss a card the daemon no longer holds. Sends nothing. */
export function dismiss(proposal: PendingSteeringProposal): void {
  close(proposal.proposalId);
}
