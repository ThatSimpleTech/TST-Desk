// Schedule-proposal card model (TD-5263).
//
// Pure, DOM-free mapping of a `schedule_proposal` event into what the card
// shows, plus the save and dismiss messages it sends. The agent cannot
// schedule anything: only the person's Save, sent from this window, makes
// the daemon create the job, and the daemon (not this message) marks it as
// agent-proposed and aims it at the proposing session's project. A change to a
// job there is, or its pause, goes the same way (TD-5602).

import type { DismissScheduleProposal, SaveJob, ScheduleProposal } from "./protocol";
import { formatLocal, humanizeCadence } from "./scheduled";

/** The verbs whose errors belong to a schedule card. */
export const SCHEDULE_VERBS: ReadonlySet<string> = new Set([
  "save_job",
  "dismiss_schedule_proposal",
]);

/** When a job runs: its cadence, or the one time. */
interface When {
  cadence: string | null;
  nextRun: string | null;
  timezone: string | null;
}

/** What a proposal does to a job there is. */
export interface JobChange {
  /** It only pauses the job. */
  stop: boolean;
  /** The job is paused after it. */
  paused: boolean;
  /** The job is set to work without asking, and would go back to asking. */
  asksAgain: boolean;
  /** The job as it is. */
  was: When & { instruction: string };
}

export interface PendingScheduleProposal extends When {
  sessionId: string;
  proposalId: string;
  workspace: string;
  /** Shown whole, never summarized. */
  instruction: string;
  nextRuns: string[];
  /** Null for a new job. */
  change: JobChange | null;
  notice: string | null;
  /** False once the daemon says it no longer holds the proposal. */
  open: boolean;
}

/** What the person may change before saving. */
export interface ScheduleEdit {
  instruction: string;
  cadence: string;
}

function changeOf(event: ScheduleProposal): JobChange | null {
  if (!event.job_id || !event.was) return null;
  return {
    stop: event.stop ?? false,
    paused: event.paused ?? false,
    asksAgain: event.asks_again ?? false,
    was: {
      instruction: event.was.instruction,
      cadence: event.was.cadence ?? null,
      nextRun: event.was.next_run ?? null,
      timezone: event.was.timezone ?? null,
    },
  };
}

export function proposalFromEvent(event: ScheduleProposal): PendingScheduleProposal | null {
  const change = changeOf(event);
  // A pause sends the text in `was` alone.
  const instruction = change?.stop ? change.was.instruction : event.instruction;
  if (instruction.trim() === "" || event.workspace === "") return null;
  return {
    sessionId: event.session_id,
    proposalId: event.proposal_id,
    workspace: event.workspace,
    instruction,
    cadence: event.cadence ?? null,
    nextRun: event.next_run ?? null,
    timezone: event.timezone ?? null,
    nextRuns: event.next_runs ?? [],
    change,
    notice: null,
    open: true,
  };
}

/** When it runs, in words: the cadence, or the one time for a one-off. */
export function whenCopy(p: When, timeZone?: string): string {
  if (p.cadence !== null) {
    const words = humanizeCadence(p.cadence, p.timezone);
    return p.timezone ? `${words} (${p.timezone})` : words;
  }
  return p.nextRun === null ? "Not set" : `Once, ${formatLocal(p.nextRun, timeZone)}`;
}

/** What the agent proposes, as the card's title. */
export function titleCopy(p: PendingScheduleProposal): string {
  if (p.change === null) return "The agent proposes a scheduled job";
  if (p.change.stop) return "The agent proposes to pause a scheduled job";
  return "The agent proposes a change to a scheduled job";
}

/** What else becomes of the job, in a sentence each. */
export function changeNotes(p: PendingScheduleProposal): string[] {
  if (p.change === null) return [];
  if (p.change.stop) return ["It stays in Scheduled, where you can resume it."];
  const notes: string[] = [];
  if (p.change.paused) notes.push("The job is paused and stays paused.");
  if (p.change.asksAgain) {
    notes.push("It is set to work without asking. With this other text it goes back to asking.");
  }
  return notes;
}

/** The next few runs in the viewer's own zone. */
export function nextRunsCopy(p: PendingScheduleProposal, timeZone?: string): string[] {
  return p.nextRuns.map((iso) => formatLocal(iso, timeZone));
}

/** Save as proposed, or with the person's edit. Delivered to this window. *followsSwitch*:
 *  the job asks nothing while approvals are off for all chats, as the person ticked it or
 *  not; left out where the card has no such tick. */
export function saveMessage(
  p: PendingScheduleProposal,
  edit?: ScheduleEdit,
  followsSwitch?: boolean,
): SaveJob {
  const cadence = edit === undefined ? p.cadence : edit.cadence.trim() || null;
  return {
    type: "save_job",
    proposal_id: p.proposalId,
    proposal_session_id: p.sessionId,
    workspace: p.workspace,
    instruction: edit === undefined ? p.instruction : edit.instruction,
    cadence,
    next_run: cadence === null ? p.nextRun : null,
    timezone: p.timezone,
    deliver_to: "window",
    ...(followsSwitch === undefined ? {} : { allow_skip_all: followsSwitch }),
  };
}

export function dismissMessage(p: PendingScheduleProposal): DismissScheduleProposal {
  return { type: "dismiss_schedule_proposal", session_id: p.sessionId, proposal_id: p.proposalId };
}
