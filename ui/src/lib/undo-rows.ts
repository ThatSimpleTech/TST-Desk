// What the undo says in the chat itself (TD-5585): a finished restore with
// its own Undo, and that commands can't be undone here.

import type { ChatMessage } from "./chat-message";
import type { CheckpointNotice, FilesRestored } from "./protocol";
import { restoredSummary } from "./rewind";

/** Said once in a chat and true for all of it, so the chat keeps it: a toast is gone after seconds. */
const LASTING: ReadonlySet<string> = new Set(["undo_off", "undo_slow"]);

/** Whether the chat keeps this notice as a line of its own, and no toast says it. */
export function staysInChat(event: Pick<CheckpointNotice, "code">): boolean {
  return LASTING.has(event.code);
}

/** The line of a finished restore. With `undo` it can be taken back from there. */
export function restoredRow(event: FilesRestored, id: string, at: number | null): ChatMessage {
  const what = event.undoes == null ? "Files restored to an earlier message." : "The restore was undone.";
  return {
    id,
    role: "notice",
    notice: "restored",
    text: `${what} ${restoredSummary(event)}`,
    complete: true,
    at,
    ...(event.undo_point == null
      ? {}
      : { undo: { turnId: event.turn_id, seq: event.seq, gitState: event.git_state ?? [] } }),
  };
}

/** Add the line, and take the button from the restore that it took back. */
export function addRestored(messages: ChatMessage[], event: FilesRestored, id: string, at: number | null): void {
  const undone = messages.find((row) => row.undo !== undefined && row.undo.seq === event.undoes);
  if (undone !== undefined) undone.undo = undefined;
  messages.push(restoredRow(event, id, at));
}
