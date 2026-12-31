// Withdraw a model response the daemon took back (TD-5159).
//
// The provider went quiet partway through a reply. The daemon withdraws that
// response with `assistant_retract` and asks again, so the window shows one
// reply, not the stalled half and then the whole. Every delta of a model
// response carries its `response_id`; the row notes where the latest response
// began, and a retract for that id cuts the row back to the note: its text,
// its thinking and the text parts it opened. Tool calls never arrive inside a
// response (their `tool_call` comes after it ends), so a tool that already ran
// stays on the row. A step's thinking is a part too (TD-5470): the part the
// response opened goes, and one it grew is cut back. Text with no id (a failure line, a progress note, an older
// daemon) never starts a response and is never withdrawn.

import type { ChatMessage } from "./chat-message";

/** The Working line while a withdrawn reply is asked again, by the
 *  retract's reason; the pane adds the ellipsis. A reply that spent the
 *  output limit thinking, or ran out of it inside a tool call, is retried
 *  with a larger one, and the line says so rather than calling it
 *  interrupted (TD-5233, TD-5461). One an empty account cut off is the
 *  backup's to write. */
export function retryLine(reason: string | null): string {
  if (reason === "output_cap_thinking") return "Out of room to think. Asking again with a larger limit";
  if (reason === "output_cap_tool_call") return "Out of room for a tool call. Asking again with a larger limit";
  if (reason === "insufficient_credits" || reason === "quota_exhausted") {
    return "The account is out of credit. Asking the backup";
  }
  return "Reply interrupted. Asking again";
}

/** Where one model response began on a row: the lengths it found. */
export interface ResponseMark {
  id: string;
  text: number;
  /** Length of `reasoning`, or null when the row had none. */
  reasoning: number | null;
  reasoningStartedAt: number | undefined;
  reasoningMs: number | undefined;
  parts: number;
  /** Length of the trailing text part when the row ended in text: the
   *  response's text appended to it rather than opening a new one. */
  tail: number | null;
  /** Length of the trailing thinking part when the row ended in thinking
   *  (TD-5470), and its duration then: the response's thinking grew it. */
  thinkTail: number | null;
  thinkMs: number | undefined;
  /** `standsFrom` then: the response may take the place of the report above it (TD-5607). */
  standsFrom: number | undefined;
  /** The last piece of the response was for the app: the next such piece goes on from it. */
  forApp?: boolean;
}

/** Note where the response `responseId` begins, at its first delta. */
export function markResponse(row: ChatMessage, responseId: string | null | undefined): void {
  if (responseId === null || responseId === undefined) return;
  if (row.responseMark?.id === responseId) return;
  const parts = row.parts ?? [];
  const last = parts[parts.length - 1];
  row.responseMark = {
    id: responseId,
    text: row.text.length,
    reasoning: row.reasoning === undefined ? null : row.reasoning.length,
    reasoningStartedAt: row.reasoningStartedAt,
    reasoningMs: row.reasoningMs,
    parts: parts.length,
    tail: last !== undefined && last.kind === "text" ? last.text.length : null,
    thinkTail: last !== undefined && last.kind === "reasoning" ? last.thinking.text.length : null,
    thinkMs: last !== undefined && last.kind === "reasoning" ? last.thinking.ms : undefined,
    standsFrom: row.standsFrom,
  };
}

/** Cut every row that holds `responseId` back to where it began. A Send
 *  now while the response streamed (TD-1704) puts a user row in the middle,
 *  so its later deltas open a second row: both are withdrawn (TD-5160).
 *  False when no row does: the deltas were never seen, or already gone. */
export function withdrawResponse(messages: ChatMessage[], responseId: string): boolean {
  let found = false;
  for (let i = messages.length - 1; i >= 0; i--) {
    const row = messages[i];
    if (row.role !== "assistant") continue;
    const mark = row.responseMark;
    if (mark === undefined || mark.id !== responseId) continue;
    cutBack(row, mark);
    found = true;
    // An earlier row the response alone filled would stay as an empty
    // bubble; the newest one is where the retry's text arrives.
    if (i < messages.length - 1 && isBlank(row)) messages.splice(i, 1);
  }
  return found;
}

function isBlank(row: ChatMessage): boolean {
  return (
    row.text === "" &&
    row.reasoning === undefined &&
    (row.parts === undefined || row.parts.length === 0) &&
    (row.tools === undefined || row.tools.length === 0)
  );
}

function cutBack(row: ChatMessage, mark: ResponseMark): void {
  row.text = row.text.slice(0, mark.text);
  if (mark.reasoning === null) {
    delete row.reasoning;
  } else if (row.reasoning !== undefined) {
    row.reasoning = row.reasoning.slice(0, mark.reasoning);
  }
  setOrDelete(row, "reasoningStartedAt", mark.reasoningStartedAt);
  setOrDelete(row, "reasoningMs", mark.reasoningMs);
  setOrDelete(row, "standsFrom", mark.standsFrom);
  const parts = row.parts;
  if (parts !== undefined) {
    parts.splice(mark.parts);
    const last = parts[parts.length - 1];
    if (mark.tail !== null && last !== undefined && last.kind === "text") {
      last.text = last.text.slice(0, mark.tail);
    }
    if (mark.thinkTail !== null && last !== undefined && last.kind === "reasoning") {
      last.thinking.text = last.thinking.text.slice(0, mark.thinkTail);
      if (mark.thinkMs === undefined) delete last.thinking.ms;
      else last.thinking.ms = mark.thinkMs;
    }
  }
  delete row.responseMark;
}

function setOrDelete(
  row: ChatMessage,
  key: "reasoningStartedAt" | "reasoningMs" | "standsFrom",
  value: number | undefined,
): void {
  if (value === undefined) delete row[key];
  else row[key] = value;
}
