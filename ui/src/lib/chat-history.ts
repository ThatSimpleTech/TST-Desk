// An older chat's earlier messages (TD-5201).
//
// The pane rebuilds from the session's event log, which keeps its newest
// events only: every streamed chunk is one, so an older chat's log can hold
// none of its questions. Attach then says so with `log_trimmed`, and sends
// what the saved conversation still has as `conversation_history`. These
// put that in front of the replay, or say plainly that it cannot be shown,
// instead of showing a chat with a history as the New chat screen.

import { CORRECTED } from "./chat-message";
import type { ChatMessage, NoticeKind, ToolBlock } from "./chat-message";
import type { ChatState } from "./chat-store";
import type { ChatRecovered, ContextCompacted, ConversationHistory, HistoryMessage, HistoryPart } from "./protocol";

function noticeRow(id: string, notice: NoticeKind, text = "", foldedTurns?: number): ChatMessage {
  return { id, role: "notice", notice, text, complete: true, at: null, foldedTurns };
}

/** The window about to replay does not reach back to the chat's start. In an
 *  empty pane, say so; a history that arrives next takes the line's place.
 *  A message sent before any of it came (TD-5511) does not count.
 *  In a pane that went on from event `from`, what comes next does not follow
 *  what it shows (TD-5574): say so there, and number no turn from here on. */
export function noteTrimmed(state: ChatState, allocateId: () => string, from = 1): void {
  let at = state.messages.length - 1;
  while (at >= 0 && unconfirmed(state.messages[at])) at -= 1;
  if (at < 0) {
    state.messages.unshift(noticeRow(allocateId(), "trimmed"));
    return;
  }
  const last = state.messages[at];
  // After any other row, a notice too: "Now on another model" hid the hole (TD-5605).
  if (from <= 1 || last.notice === "gap" || last.notice === "trimmed") return;
  if (last.role === "assistant") last.complete = true;
  state.messages.splice(at + 1, 0, noticeRow(allocateId(), "gap"));
  state.userTurnBase = null;
}

/** Rows from the saved conversation, ahead of the replay. Only into a pane
 *  holding nothing but that line: a duplicate attach sends a second copy,
 *  and the first one already stands there. A history the daemon could not
 *  line up leaves the line, and numbers no turn from here on: Edit and
 *  Retry fork by the number, and a guessed one forks the wrong turn. */
export function applyHistory(
  state: ChatState,
  event: ConversationHistory,
  allocateId: () => string,
): void {
  if (state.messages.some((m) => m.role !== "notice" && !unconfirmed(m))) return;
  const sent = state.messages.filter(unconfirmed);
  state.userTurnBase = event.user_turns;
  // What the engine kept of the older messages (TD-5574) shows without numbers, too.
  if (event.user_turns === null && event.messages.length === 0) {
    noteTrimmed(state, allocateId);
    return;
  }
  state.messages = [...historyRows(event, event.truncated, allocateId), ...sent];
  numberUnconfirmed(state);
}

function historyRows(
  event: Pick<ConversationHistory | HistoryPart, "messages" | "older">,
  truncated: boolean,
  allocateId: () => string,
): ChatMessage[] {
  const rows = event.messages.map((message) => historyRow(message, allocateId()));
  if (truncated) rows.unshift({ ...noticeRow(allocateId(), "truncated"), part: event.older ?? undefined });
  return rows;
}

/** What a row left out came (TD-5597): older messages take the place of the line
 *  that offered them, with a line of their own while there are more; a message that
 *  was cut gets its whole text. */
export function applyHistoryPart(
  state: ChatState,
  event: HistoryPart,
  allocateId: () => string,
): void {
  const at = state.messages.findIndex((m) => m.part === event.part);
  if (at < 0) return;
  const row = state.messages[at];
  if (row.notice === "truncated") {
    state.messages.splice(at, 1, ...historyRows(event, event.truncated ?? false, allocateId));
    return;
  }
  delete row.part;
  delete row.loading;
  const whole = event.messages[0]?.text;
  if (whole === undefined) return;
  row.text = whole;
  const said = row.parts?.find((part) => part.kind === "text");
  if (said !== undefined) said.text = whole;
  if (event.messages[0].masked && whole.includes("[REDACTED]")) row.masked = true;
}

/** Nothing came for what the rows asked for: they can be asked again. */
export function clearLoading(state: ChatState): void {
  for (const row of state.messages) delete row.loading;
}

/** The agent works from less than the chat shows from here on (TD-5597). Null for
 *  what only shortens a turn's own steps: a trim, a fold, a refused size. */
function shortenedCopy(event: ContextCompacted): string | null {
  const trigger = event.trigger ?? "auto";
  if (trigger !== "auto" && trigger !== "manual" && trigger !== "from_here") return null;
  const what = event.fallback ? "a shortened copy" : "a summary";
  return `The agent now works from ${what} of what is above. The full chat is still here.`;
}

/** One line in the chat where that happened. It stands before a message that waits
 *  for its answer: that one the agent still has word for word. */
export function noteShortened(
  state: ChatState,
  event: ContextCompacted,
  allocateId: () => string,
  at: number | null,
): void {
  const text = shortenedCopy(event);
  if (text === null) return;
  const rows = state.messages;
  let place = rows.length;
  while (place > 0 && rows[place - 1].role === "user") place -= 1;
  const before = rows[place - 1];
  if (before?.notice === "shortened") {
    before.text = text;
    return;
  }
  rows.splice(place, 0, { ...noticeRow(allocateId(), "shortened", text), at });
}

// Rows from the saved conversation carry no time: it keeps none, and the
// moment the chat was opened is not when they were said (TD-5457).
function historyRow(message: HistoryMessage, id: string): ChatMessage {
  if (message.role === "summary") {
    const row = noticeRow(id, "summarized", message.text, message.folded_turns);
    return { ...row, part: message.whole ?? undefined };
  }
  if (message.role === "user") {
    return {
      id,
      role: "user",
      text: message.text,
      complete: true,
      at: null,
      restored: true,
      userIndex: message.user_index ?? undefined,
      siblingIndex: 0,
      siblingCount: 1,
      part: message.whole ?? undefined,
      ...(message.masked && message.text.includes("[REDACTED]") && { masked: true }),
      ...(message.from_app && { fromApp: true }),
    };
  }
  // The daemon says what each call was, not what it returned or whether it
  // failed: the block carries no status, and a finished row never shimmers.
  // A result the replay still holds fills it in.
  const tools: ToolBlock[] = message.tools.map((tool) => ({
    toolCallId: tool.tool_call_id,
    name: tool.name,
    arguments: tool.arguments,
  }));
  return {
    id,
    role: "assistant",
    text: message.text,
    complete: true,
    at: null,
    restored: true,
    part: message.whole ?? undefined,
    tools: tools.length > 0 ? tools : undefined,
    // It takes the place of the reply above it (TD-5607).
    parts: [
      ...(message.corrects ? [{ kind: "moved" as const, line: CORRECTED }] : []),
      ...(message.text === "" ? [] : [{ kind: "text" as const, text: message.text }]),
      ...tools.map((tool) => ({ kind: "tool" as const, tool })),
    ],
  };
}

/** The number the next user row takes (TD-1708): one past the last numbered
 *  user row and the turns any summary after it stands for (Summarize from
 *  here folds turns in place), or, with none yet, the turns the history said
 *  come before the window. None while the numbering is unknown. */
export function nextUserIndex(state: ChatState): number | undefined {
  if (state.userTurnBase === null) return undefined;
  let folded = 0;
  for (let i = state.messages.length - 1; i >= 0; i--) {
    const row = state.messages[i];
    if (row.role === "user" && row.userIndex !== undefined && !unconfirmed(row)) {
      return row.userIndex + 1 + folded;
    }
    if (row.notice === "summarized") folded += row.foldedTurns ?? 0;
  }
  return state.userTurnBase;
}

/** Sent from here and not in the engine's record yet (TD-5508). */
export function unconfirmed(row: ChatMessage): boolean {
  return row.sentId !== undefined && row.turnId === undefined;
}

/** The engine numbers a message when its turn begins, and another window's
 *  can begin first. So these rows stand after every numbered one, and move
 *  up when one lands: Edit, Retry and Restore go by the number. */
export function numberUnconfirmed(state: ChatState): void {
  let next = nextUserIndex(state);
  if (next === undefined) return;
  for (const row of state.messages) if (unconfirmed(row)) row.userIndex = next++;
}

/** One of the chat's two files was damaged, and the chat goes on (TD-5574). */
export function recoveredCopy(event: Pick<ChatRecovered, "lost" | "kept_as"> & Partial<Pick<ChatRecovered, "gaps">>): string {
  if (event.lost === "log") {
    return "The record of this chat was damaged. Its messages are shown from the agent's memory, without the steps between.";
  }
  const kept = event.kept_as ? ` The damaged file was kept as ${event.kept_as}.` : "";
  const gaps = event.gaps ? " Messages from before an edit may be missing from it, too." : "";
  return `What the agent knew of this chat could not be read, so it was made again from the record of the chat. Results of older steps may be shortened, and pictures are gone from it.${gaps}${kept}`;
}

/** What a notice row says. The summary's own text sits behind its fold. */
export function noticeCopy(
  row: Pick<ChatMessage, "notice" | "foldedTurns"> & { text?: string },
): string {
  if (row.notice === "summarized") {
    const turns = row.foldedTurns ?? 0;
    return `${turns} earlier ${turns === 1 ? "turn was" : "turns were"} summarized to save room.`;
  }
  if (
    row.notice === "handover" ||
    row.notice === "recovered" ||
    row.notice === "shortened" ||
    row.notice === "restored"
  ) {
    return row.text ?? "";
  }
  if (row.notice === "truncated") return "Older messages in this chat are not shown.";
  if (row.notice === "gap") return "Some messages may be missing here. Open the chat again to see what is kept.";
  return "Earlier messages in this chat can't be shown.";
}
