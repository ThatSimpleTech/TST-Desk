// Messages a restart left held (TD-5155).
//
// A message the daemon accepted is the daemon's to keep (TD-5019): one it
// had queued when it stopped comes back in `queued_messages`, not as a turn.
// These rows are the daemon's, not the pane's (chat-queue.ts holds the
// pane's own): the pane shows the latest list whole, and Send or Remove asks
// the daemon, which answers with the next list. Nothing here sends by itself.
//
// The same list names what follows the turn that goes on after a restart
// (TD-5587): sent, and it begins by itself. It stands with the pane's queue
// until its turn begins, and Remove takes it out.

import type { ChatMessage } from "./chat-message";
import { dropSent, takeSentText } from "./draft-store";
import type { QueuedMessageEntry, QueuedMessages } from "./protocol";

export interface HeldMessage {
  id: string;
  text: string;
  /** Attached images the daemon did not keep through the restart. */
  imagesDropped: number;
  /** Send or Remove went out and the daemon's next list has not come back. */
  pending: boolean;
}

/** What a restart left in the chat: `held` waits for the person's Send,
 *  `following` begins by itself. */
export interface LeftByRestart {
  held: HeldMessage[];
  following: HeldMessage[];
}

/** What a row says that begins by itself: at the end of the turn, or at its
 *  next step if it was sent into it. */
export const FOLLOWS = "Sent, waiting for its turn";

/** The note under a row that lost its images, or null. */
export function droppedNote(imagesDropped: number): string | null {
  if (imagesDropped <= 0) return null;
  return imagesDropped === 1
    ? "1 attached image was not kept and will not be sent"
    : `${imagesDropped} attached images were not kept and will not be sent`;
}

/** Take the daemon's list. Every list is the daemon's answer, so no row
 *  stays pending past it: one it still names (a Send lost in a restart, say)
 *  can be clicked again. A send of ours that the daemon held loses its local
 *  echo from the transcript, since the held row is where it now is; the
 *  echo is the text as typed, which an attachment's file block follows in
 *  the daemon's copy. Only a row new to this list can be such a send: one
 *  already held was held before the send, so a fresh send with the same
 *  text keeps its echo when a later list names that row again (TD-5158).
 *  A daemon that knows message ids names the row by the id it was sent with,
 *  and then nothing is left to the text (TD-5508).
 *  Returns the texts of those sends, so a Send now row still waiting for
 *  its turn (TD-5112) can leave the queue strip too. */
export function applyHeldList(
  state: LeftByRestart & { messages: ChatMessage[] },
  sending: string[],
  event: QueuedMessages,
): string[] {
  const before = new Set([...state.held, ...state.following].map((row) => row.id));
  const began = new Set(state.messages.map((row) => row.turnId));
  const following = (event.following ?? []).filter((entry) => !began.has(entry.queued_id));
  const row = (entry: QueuedMessageEntry): HeldMessage => ({
    id: entry.queued_id,
    text: entry.content,
    imagesDropped: entry.images_dropped,
    pending: false,
  });
  state.held = event.messages.map(row);
  state.following = following.map(row);
  const taken: string[] = [];
  for (const entry of [...event.messages, ...following]) {
    const own = state.messages.findIndex((row) => row.sentId === entry.queued_id && row.turnId === undefined);
    if (own >= 0) {
      const [row] = state.messages.splice(own, 1);
      dropSent(sending, row.text);
      taken.push(row.text);
      continue;
    }
    if (before.has(entry.queued_id)) continue;
    const sent = takeSentText(sending, entry.content);
    if (sent === null) continue;
    taken.push(sent);
    for (let i = state.messages.length - 1; i >= 0; i--) {
      const row = state.messages[i];
      // A restored row is the engine's own, whatever its words.
      if (row.role === "user" && row.turnId === undefined && row.restored !== true && row.text === sent) {
        state.messages.splice(i, 1);
        break;
      }
    }
  }
  return taken;
}

/** The turn of this message began: it is in the transcript from here on. */
export function hasBegun(state: LeftByRestart, turnId: string): void {
  if (state.following.some((row) => row.id === turnId))
    state.following = state.following.filter((row) => row.id !== turnId);
}

/** A refused Send or Remove leaves its row as it was, ready to try again. */
export function clearHeldPending(state: LeftByRestart): void {
  for (const row of [...state.held, ...state.following]) row.pending = false;
}
