// One transcript row and its parts (TD-1004, TD-1902).
//
// Split out of chat-store.ts so the store stays the wiring (TD-5019 grew it
// past the file budget). Every importer still reaches these through
// chat-store, which re-exports them.

import type { AttachmentChip } from "./attachments";
import type { ResponseMark } from "./chat-retract";
import type { LeftBehind } from "./job-result";
import type { SentFileRef } from "./sent-files";
import type {
  GoalCheck,
  StopCheck,
  StopCheckItem,
  TodoLoopKind,
  TurnCard,
  TurnFailure,
  TurnNeed,
  WorkGoal,
  WorkerStep,
} from "./protocol";

/** What a "notice" row tells the reader about messages it cannot show
 *  (TD-5201): gone from the log with nothing saved, left out to keep the
 *  history small, or folded into a compaction summary. */
export type NoticeKind = "trimmed" | "truncated" | "summarized" | "handover" | "gap" | "recovered" | "shortened" | "restored";

/** The tier and model that wrote a reply (JOURNEY1-10), from `assistant_model`. */
export interface ReplyAuthor {
  tier: "brain" | "worker" | "validator";
  model: string;
  /** It goes on from where the response before it was cut (TD-5502). */
  continues?: boolean;
  /** The engine took out what the agent wrote for the app (TD-5607). */
  clean?: boolean;
}

export interface ChatMessage {
  id: string;
  /** "notice" is no one's message: a line about messages the pane cannot
   *  show (TD-5201). Everything keyed on "user" or "assistant" passes it by. */
  role: "user" | "assistant" | "notice";
  text: string;
  /** On a notice row: which one. */
  notice?: NoticeKind;
  /** On a "restored" notice: the restore that can be taken back from here (TD-5585). */
  undo?: { turnId: string; seq: number; gitState: string[] };
  /** On an assistant row: who wrote its text, as the daemon said. */
  author?: ReplyAuthor;
  /** On a "summarized" notice: the user turns the summary stands for. */
  foldedTurns?: number;
  /** What `load_history` is asked with for what this row leaves out (TD-5597):
   *  on a "truncated" notice the messages before it, on any other its whole text. */
  part?: string;
  /** That was asked for, and the answer has yet to come. */
  loading?: boolean;
  /** Rebuilt from the saved conversation, not replayed from the log
   *  (TD-5201): no thinking, no file cards, and never a send's echo. */
  restored?: boolean;
  /** A reasoning model's thinking for this message (TD-1901), kept apart
   *  from `text` because it is not the answer: TD-1902 folds it behind a
   *  disclosure, and nothing may ever concatenate the two. Absent for
   *  models that do not reason. */
  reasoning?: string;
  /** Epoch ms of the first reasoning delta, so the disclosure can label
   *  itself with a duration. Cleared to a final elapsed by `reasoningMs`
   *  once content starts. */
  reasoningStartedAt?: number;
  /** How long reasoning ran, once the answer began. Undefined while it is
   *  still streaming — that is what distinguishes live from finished. */
  reasoningMs?: number;
  complete: boolean;
  /** Epoch ms the message happened: the send echo's own clock, or the
   *  daemon's time on the event that started the row (TD-5457). Null when
   *  no time is known (history from before the replayed window, or events
   *  logged before the daemon stamped them): the row then shows no time
   *  rather than when the chat was opened. Display-only (TD-1606). */
  at: number | null;
  /** Files sent with a user row, rendered as chips (TD-1709). Names and
   *  sizes only: the bytes are gone the moment they are on the wire, and
   *  keeping them would hold the whole session's attachments in memory for
   *  a transcript that only ever shows the label. */
  attachments?: AttachmentChip[];
  /** Tool calls that ran during this assistant turn (TD-1902). Folded
   *  like reasoning so a tool-heavy turn does not grow the transcript
   *  without bound. Absent when the turn used no tools. Flat mirror of the
   *  tool entries in `parts` — same object references, so a result update
   *  lands in both. Kept for lookup and tests; rendering follows `parts`. */
  tools?: ToolBlock[];
  /** Ordered content of an assistant row: text segments and tool calls in
   *  arrival order, so a tool that ran after the last text renders after it
   *  instead of above the whole answer. Text deltas append to the trailing
   *  text part, or open a new one after a tool. `text` stays the
   *  concatenation of the text parts for copy and tests. Absent on user
   *  rows and on assistant rows that never streamed content or tools. */
  parts?: ChatPart[];
  /** 0-based index among user turns (TD-1708). Only on user rows. */
  userIndex?: number;
  siblingIndex?: number;
  siblingCount?: number;
  /** Daemon-issued id for this user turn. Stamps a local echo so replay
   *  of `user_turn` does not duplicate the row. */
  turnId?: string;
  /** The app began this turn, for a background command that ended (TD-5602): the text is
   *  the app's, and the row a quiet line. It is numbered like the person's own. */
  fromApp?: boolean;
  /** [REDACTED] in a user row's text hides a value the model did read (TD-5581). */
  masked?: boolean;
  /** The `message_id` this window sent the row with (TD-5508). The daemon's
   *  `user_turn` for it carries the same id as its `turn_id`. */
  sentId?: string;
  /** Where in `text` the report begins that takes the place of the one above it
   *  (TD-5607): copying and reading aloud begin there. */
  standsFrom?: number;
  /** Where the latest model response began on this assistant row, so an
   *  `assistant_retract` can take it back off (TD-5159, chat-retract.ts). */
  responseMark?: ResponseMark;
  /** The turn ended here because a model call failed (TD-5530): the card
   *  under this row says why and offers the fix. Nobody said it. */
  failure?: FailedTurn;
}

/** Said beside a [REDACTED] that only the screen shows (TD-5581). */
export const MASKED_NOTE =
  "[REDACTED] hides a key or a password on this screen only. The model did read it.";

/** A failed turn as its card needs it (TD-5530), from `turn_complete`. */
export interface FailedTurn extends TurnFailure {
  code: string;
  /** The engine can run the turn again. False where it, or the computer the
   *  chat is on, has no `retry_turn`: there the message is sent again. */
  again: boolean;
}

/** One ordered entry on an assistant row: a text segment, a tool call, a
 *  done-check (TD-5124), a todo or goal note, or one step's thinking
 *  (TD-5470).
 *  Text splits only at tool boundaries — one part holds everything said
 *  before the tool, the next everything after — so markdown within a
 *  segment renders intact. Thinking splits the same way, so each step's
 *  thinking sits right before what that step did, and the live step's is
 *  the last thing on the row. `moved` says that the account behind the model
 *  is empty and which backup answers from there, or that a new report stands
 *  below (TD-5607); a `goal` is `clean` when the engine took the answer it
 *  repeats out of the text; `steers` that a file the
 *  agent wrote loads in later chats (TD-5579). */
export type ChatPart =
  | { kind: "text"; text: string }
  | { kind: "reasoning"; thinking: ThinkingPart }
  | { kind: "tool"; tool: ToolBlock }
  | { kind: "check"; check: CheckBlock }
  | { kind: "todo"; todo: TodoNote }
  | { kind: "goal"; goal: GoalNote; clean?: boolean }
  | { kind: "moved"; line: string }
  | { kind: "resumed" }
  | { kind: "steers"; written: WrittenSteering }
  | { kind: "ending"; ending: TurnEnding }
  | { kind: "not_loaded"; files: string };

/** The files of a `steering_written` event: their paths in `folder`, and how
 *  many more there are. */
export interface WrittenSteering {
  sessionId: string;
  folder: string;
  files: string[];
  more: number;
}

/** One step's thinking on an assistant row (TD-5470). `startedAt` is the
 *  epoch ms of its first delta; `ms` is how long it ran, set once the step
 *  moved on (its text, a tool call or a note) or the row was sealed.
 *  Undefined `ms` means it is still the live thing. */
export interface ThinkingPart {
  text: string;
  startedAt?: number;
  ms?: number;
  /** Nothing but what the agent wrote for the app (TD-5607): no time was measured. */
  forApp?: boolean;
}

/** What stands above a report that takes the place of the one before it (TD-5607). */
export const CORRECTED = "This replaces the reply above:";

/** The text of a reply that still stands: what copying and reading aloud take. */
export function standingText(message: Pick<ChatMessage, "text" | "standsFrom">): string {
  return message.standsFrom === undefined ? message.text : message.text.slice(message.standsFrom).trimStart();
}

/** What the todo loop did at this point in the reply (TD-5459), from a
 *  `todo_loop` event, which replays on attach. One line, never a bubble. */
export interface TodoNote {
  kind: TodoLoopKind;
  round: number;
  openItems: number;
  nextItem: string | null;
  /** The new goal on `goal_set` / `goal_changed` (TD-5466). */
  goal: WorkGoal | null;
  /** The app wrote the goal, from the person's own message (TD-5524). */
  byApp?: boolean;
  /** The items a review left blocked (TD-5520). */
  blocked?: string[];
  /** The check that still fails on `review_failed` (TD-5520). */
  check?: string;
  /** The stronger model the app asked about a stuck job. */
  model?: string;
  /** What it answered, on `advice_given`. */
  advice?: string;
  /** The file to look at while the first round checks it (TD-5601). */
  result?: string;
}

/** How the job on this reply ended (TD-5521), from its `turn_complete`,
 *  which replays on attach. */
export interface TurnEnding {
  /** What the person is shown (TD-5607). None: the turn was no job, and only the
   *  Plan pane has something about it. */
  card: TurnCard | null;
  needs: TurnNeed[];
  /** Checks an earlier job left, which did not decide the outcome. */
  before: TurnNeed[];
  /** What never ran for want of a goal, in the engine's words (TD-5579). */
  notRun: string | null;
  /** The result and the files that changed, below the card (TD-5601). */
  left?: LeftBehind;
}

/** The agent's answer about a step or an item against its goal (TD-5466),
 *  from a `goal_check` event. One line on the reply. */
export interface GoalNote {
  scope: GoalCheck["scope"];
  answer: GoalCheck["answer"];
  reason: string | null;
  item: string | null;
  kept: boolean;
  /** It waits for something that comes without the person (TD-5607). */
  waits?: boolean;
  undone: string[];
  undoNote: string | null;
}

/** A done-check on the reply it judged (TD-5124): from a `stop_check`
 *  event, which replays on attach, so the result comes back with the
 *  transcript. A retry's feedback to the model is never a chat bubble. */
export interface CheckBlock {
  outcome: StopCheck["outcome"];
  attempt: number;
  maxRetries: number;
  items: StopCheckItem[];
}

/** The error code of a call the work loop held back: before the goal is
 *  written, or before a question or a check is answered (GATE_CODE in
 *  core/tstd/goal_steps.py). Nothing broke, so it is not shown as a failure. */
export const HELD_BACK = "goal_gate";
/** The error code of a call that never ran because Stop came first (TURN_STOPPED in
 *  core/tstd/tools/results.py, TD-5574). Nothing broke here either. */
export const NOT_RUN = "turn_stopped";
/** The person is asked about this call when the turn has ended (TD-5593). */
export const ASK_HELD = "ask_held";
/** The error code of a call that never ran because TST Desk stopped first
 *  (NOT_BEGUN_CODE in core/tstd/turn_seal.py, TD-5587). */
export const NOT_BEGUN = "not_begun";
/** The error code of a call that was running when TST Desk stopped (CUT_CODE there). */
export const CUT = "cut_by_restart";

/** One tool call on an assistant row (TD-1902). `status` is unset while
 *  the call is still running — that is what keeps the disclosure open. */
export interface ToolBlock {
  toolCallId: string;
  name: string;
  arguments: Record<string, unknown>;
  decisionClass?: "A" | "B" | "C" | null;
  status?: "success" | "error";
  output?: string;
  errorCode?: string | null;
  /** What a call that was held back waits for, when the engine said (TD-5536). */
  waitsFor?: "goal" | null;
  /** Files a `send_file` call put in the chat (TD-5144), in arrival order.
   *  Filled from the session's `artifact_ready` events, which replay on
   *  attach, so the cards come back with the transcript. */
  files?: SentFileRef[];
  /** A `delegate` call's worker transcript (TD-5117), from its result. */
  transcript?: WorkerStep[];
  /** [REDACTED] in `output` hides a value the model did read (TD-5581). */
  masked?: boolean;
}
