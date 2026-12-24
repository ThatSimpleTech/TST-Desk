// A turn whose model call failed (TD-5530).
//
// The engine used to write the failure into the reply as "I encountered an
// error: …", which read as the agent's own words. Now `turn_complete` carries
// it, and it is noted on the turn's last row for the card under it. A log (or
// another computer) from before still has the line in the reply's text: it is
// taken off the row and shown on the same card.

import { isBridged } from "./bridged-id";
import type { ChatMessage, FailedTurn } from "./chat-message";
import { hub } from "./hub.svelte.js";
import type { TurnComplete } from "./protocol";

/** How the line began that an engine before TD-5530 wrote as a reply
 *  (`OLD_FAILURE_LINE` in core/tstd/turn_retry.py). */
const OLD_FAILURE_LINE = "I encountered an error: ";

/** Ends of a turn that wrote no such line: there, the words are the agent's. */
const NO_CALL_FAILED: ReadonlySet<string> = new Set(["stop_check_failed", "loop_crashed"]);

interface FailureState {
  sessionId: string | null;
  messages: ChatMessage[];
}

/** Note a failed turn on its last row, so the card shows under it. */
export function noteFailure(state: FailureState, event: TurnComplete): void {
  const row = lastRow(state.messages, ofTheTurn);
  if (row === undefined || !event.failed) return;
  const code = event.error_code ?? "";
  if (event.failure) {
    row.failure = { ...event.failure, code, again: hub.retryTurn };
    return;
  }
  if (NO_CALL_FAILED.has(code)) return;
  const detail = takeOldLine(row);
  if (detail === null) return;
  const again = hub.retryTurn && !isBridged(state.sessionId);
  row.failure = { detail, raw: "", model: "", host: "", credential: "", code, again };
  // Nothing else was said: the row was only ever the error.
  if (row.text === "" && row.reasoning === undefined && (row.parts?.length ?? 0) === 0) {
    const at = state.messages.indexOf(row);
    const before = state.messages[at - 1];
    if (before === undefined) return;
    before.failure = row.failure;
    state.messages.splice(at, 1);
  }
}

/** The turn runs again: its card goes. */
export function clearFailure(messages: ChatMessage[]): void {
  const row = lastRow(messages, (m) => m.failure !== undefined);
  if (row !== undefined) delete row.failure;
}

/** The failed turn the chat ends on, or null: only that one can be fixed. */
export function openFailure(messages: readonly ChatMessage[]): FailedTurn | null {
  return lastRow(messages, ofTheTurn)?.failure ?? null;
}

/** A row the turn wrote. "Now on Worker" is one: a model that fails right
 *  after the hand-over has no other. The other notices are the window's own. */
function ofTheTurn(message: ChatMessage): boolean {
  return message.role !== "notice" || message.notice === "handover";
}

function lastRow(
  messages: readonly ChatMessage[],
  is: (message: ChatMessage) => boolean,
): ChatMessage | undefined {
  for (let i = messages.length - 1; i >= 0; i--) if (is(messages[i])) return messages[i];
  return undefined;
}

/** Cut an old failure line off the end of the row, and return its words. */
function takeOldLine(row: ChatMessage): string | null {
  if (row.role !== "assistant") return null;
  const at = row.text.lastIndexOf(OLD_FAILURE_LINE);
  if (at < 0) return null;
  const line = row.text.slice(at);
  row.text = row.text.slice(0, at);
  const last = row.parts?.[row.parts.length - 1];
  if (last?.kind === "text" && last.text.endsWith(line)) {
    last.text = last.text.slice(0, last.text.length - line.length);
    if (last.text === "") row.parts?.pop();
  }
  return line.slice(OLD_FAILURE_LINE.length).trim();
}
