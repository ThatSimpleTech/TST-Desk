// Reactive schedule-proposal store (TD-5263).
//
// Same bind-and-clear contract as the steering cards (TD-5140): a switch
// drops the previous session's cards and the attach replay rebuilds the
// open ones. A card leaves when the daemon logs how it ended
// (`schedule_proposal_decision`: saved, dismissed, or expired after a
// restart), never on the click, so a refused save stays on the card.

import {
  dismissMessage,
  proposalFromEvent,
  saveMessage,
  SCHEDULE_VERBS,
  type PendingScheduleProposal,
  type ScheduleEdit,
} from "./schedule-proposal";
import { answersBack, answersFor, answersSent, forgetAnswers } from "./card-answers";
import { onDaemonEvent, sendToDaemon } from "./connection-status.svelte.js";
import { claimInline } from "./inline-errors";

export const pending = $state<PendingScheduleProposal[]>([]);

let boundSessionId: string | null = null;
const closed = new Set<string>();
/** The card the last Save or Dismiss came from; errors carry no proposal id. */
let lastSent: string | null = null;
/** Answered here, and the daemon has neither decided nor refused yet. The second
 *  click of a double click is for the same card and says nothing new. */
const answered = new Set<string>();

const NOT_SENT =
  "Not sent: the daemon is not connected, or this session runs on another computer.";

onDaemonEvent((event) => {
  if (event.type === "schedule_proposal") {
    if (event.session_id !== boundSessionId) return;
    if (closed.has(event.proposal_id) || indexOf(event.proposal_id) !== -1) return;
    const card = proposalFromEvent(event);
    if (card !== null) pending.push(card);
    return;
  }
  if (event.type === "schedule_proposal_decision") {
    if (event.session_id !== boundSessionId) return;
    close(event.proposal_id);
    if (lastSent === event.proposal_id) lastSent = null;
    return;
  }
  // A new connection has caught up: an answer the old one lost can go out again.
  if (event.type === "replay_done") {
    if (event.session_id !== boundSessionId) return;
    answered.clear();
    answersFor(boundSessionId, "schedule", pending.filter((p) => p.open).map((p) => p.proposalId));
    return;
  }
  if (event.type === "error" && lastSent !== null && !event.machine) {
    const ours = SCHEDULE_VERBS.has(event.in_reply_to ?? "") || event.code === "job_invalid";
    if (!ours) return;
    // It names no card, so each may be sent again.
    answersBack(boundSessionId, [...answered].map(cardOf));
    answered.clear();
    const card = pending.find((p) => p.proposalId === lastSent);
    lastSent = null;
    if (card === undefined) return;
    card.notice = event.message;
    claimInline(event);
    if (event.code === "proposal_not_found") {
      card.open = false;
      forgetAnswers(boundSessionId, [cardOf(card.proposalId)]);
    }
  }
});

/** Point the cards at a session, or at nothing. Same session: no-op. */
export function bindScheduleProposal(sessionId: string | null): void {
  if (sessionId === boundSessionId) return;
  boundSessionId = sessionId;
  closed.clear();
  answered.clear();
  lastSent = null;
  pending.splice(0, pending.length);
}

const cardOf = (proposalId: string): string => `schedule:${proposalId}`;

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

function send(proposal: PendingScheduleProposal, msg: Parameters<typeof sendToDaemon>[0]): void {
  const card = pending.find((p) => p.proposalId === proposal.proposalId);
  if (card === undefined || !card.open || answered.has(proposal.proposalId)) return;
  card.notice = null;
  if (!sendToDaemon(msg)) {
    card.notice = NOT_SENT;
    return;
  }
  lastSent = proposal.proposalId;
  answered.add(proposal.proposalId);
  answersSent(proposal.sessionId, [cardOf(proposal.proposalId)]);
}

/** Save: the daemon creates the job. The card leaves on the decision. *followsSwitch* is
 *  the tick of a card that has one. */
export function save(
  proposal: PendingScheduleProposal,
  edit?: ScheduleEdit,
  followsSwitch?: boolean,
): void {
  send(proposal, saveMessage(proposal, edit, followsSwitch));
}

/** Dismiss: nothing is scheduled; the daemon logs it. */
export function dismissProposal(proposal: PendingScheduleProposal): void {
  send(proposal, dismissMessage(proposal));
}

/** Close a card the daemon no longer holds. Sends nothing. */
export function forget(proposal: PendingScheduleProposal): void {
  close(proposal.proposalId);
}
