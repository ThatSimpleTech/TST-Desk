// The new_session in flight (TD-1701, TD-5015).
//
// While an anchor id sits here, the first session_state of a session the list
// did not have when New was sent is the daemon's new_session reply, and the
// rail store focuses it on sight. A chat another window opens in the same
// moment could still be taken for it.
//
// The reply can also never come: the hub refuses a computer that isn't
// reachable, the socket drops, or the daemon answers with an error that names
// nothing. Each of those must release the anchor, or every later New is
// refused until a reload. Split from sessions.svelte.ts to keep that file the
// list and the filter.

import { machineOf } from "./bridged-id";
import { giveBackNewChatBox } from "./new-chat-box.svelte.js";
import type { Error as ErrorEvent } from "./protocol";

/** How long a new_session may go unanswered before New works again. Above the
 *  hub's 10 s queue for a lane that is still connecting, after which it
 *  answers machine_unreachable. */
export const NEW_SESSION_REPLY_MS = 15_000;

let anchor: string | null = null;
let known: ReadonlySet<string> = new Set();
let carried: CarriedMessage | null = null;
let timer: ReturnType<typeof setTimeout> | null = null;

/** A message that goes with the person into the new chat (TD-5530): the one a
 *  failed turn left unanswered, when the model picked for it needs a chat of
 *  its own. `send` is false when it had files, which only its chat still has:
 *  then the words wait in the message box. */
export interface CarriedMessage {
  text: string;
  send: boolean;
}

/** Take *message* into the chat the pending new_session opens. */
export function carryToNew(message: CarriedMessage): void {
  if (anchor !== null) carried = message;
}

/** The message for the chat that just opened, once. */
export function takeCarried(): CarriedMessage | null {
  const message = carried;
  carried = null;
  return message;
}

/** The anchor of the new_session in flight, or null. */
export function pendingNewAnchor(): string | null {
  return anchor;
}

/** Whether *sessionId* can be the chat being opened: on the anchor's own
 *  computer (TD-5015), and not one that was there before. A chat at work
 *  reports its state too, and a carried message must not go to it. */
export function answersPendingNew(sessionId: string): boolean {
  return anchor !== null && !known.has(sessionId) && machineOf(sessionId) === machineOf(anchor);
}

/** Every write goes through here, so the release timer always matches.
 *  *there* are the sessions that exist already. */
export function setPendingNew(next: string | null, there: Iterable<string> = []): void {
  if (timer !== null) clearTimeout(timer);
  timer = null;
  anchor = next;
  known = new Set(there);
  carried = null;
  // Whatever the new chat did not take (TD-5527).
  giveBackNewChatBox();
  if (next === null) return;
  timer = setTimeout(() => setPendingNew(null), NEW_SESSION_REPLY_MS);
}

/** True for an error that answers the pending new_session: one naming the
 *  anchor (the hub's machine_unreachable), one that says so (TD-5527), and
 *  from an older engine one the anchor's computer sent without a session, or
 *  this daemon's own unknown-anchor refusal. */
export function failsPendingNew(event: ErrorEvent): boolean {
  if (anchor === null) return false;
  if (event.session_id === anchor) return true;
  const mch = machineOf(anchor);
  if (event.session_id || (event.machine ?? null) !== mch) return false;
  return mch !== null || event.in_reply_to === "new_session" || event.code === "session_not_found";
}
