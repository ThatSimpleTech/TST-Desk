// The new_session in flight (TD-1701, TD-5015), or the open_workspace of a
// folder (TD-5547), which the daemon answers with a chat of its own as well.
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
//
// Another place asked for before the first one answered takes over (TD-5605):
// a folder picked by mistake and the right one after it. The engine answers a
// connection in the order it was asked and its answer names no folder, so every
// ask stays here until its own answer came; only the last one's chat opens.

import { machineOf } from "./bridged-id";
import { giveBackNewChatBox } from "./new-chat-box.svelte.js";
import type { Error as ErrorEvent } from "./protocol";

/** How long a new_session may go unanswered before New works again. Above the
 *  hub's 10 s queue for a lane that is still connecting, after which it
 *  answers machine_unreachable. */
export const NEW_SESSION_REPLY_MS = 15_000;

interface Ask {
  anchor: string | null;
  folder: string | null;
  timer: ReturnType<typeof setTimeout>;
}

/** What has no answer yet, in the order it went out. */
let asks: Ask[] = [];
/** The one whose chat opens here. */
let current: Ask | null = null;
let known = new Set<string>();
let carried: CarriedMessage | null = null;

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
  if (current !== null && current.anchor !== null) carried = message;
}

/** The message for the chat that just opened, once. */
export function takeCarried(): CarriedMessage | null {
  const message = carried;
  carried = null;
  return message;
}

/** The anchor of the new_session in flight, or null. */
export function pendingNewAnchor(): string | null {
  return current?.anchor ?? null;
}

/** The folder being opened, or null (TD-5547). */
export function pendingFolder(): string | null {
  return current?.folder ?? null;
}

/** Whether a chat is on its way, however it was asked for. */
export function newChatPending(): boolean {
  return current !== null;
}

/** The computer the chat asked for is on. A folder is opened on this one. */
function machineOfAsk(ask: Ask): string | null {
  return ask.anchor === null ? null : machineOf(ask.anchor);
}

/** What *sessionId* answers, once: the ask whose chat opens, "passed" for one
 *  that another took over from, or null. A chat can be the answer when it is on
 *  the anchor's own computer (TD-5015), and not one that was there before: one at
 *  work reports its state too, and a carried message must not go to it. */
export function takeAnswer(sessionId: string): { anchor: string | null; folder: string | null } | "passed" | null {
  if (known.has(sessionId)) return null;
  const ask = asks.find((one) => machineOfAsk(one) === machineOf(sessionId));
  if (ask === undefined) return null;
  known.add(sessionId);
  remove(ask);
  if (ask !== current) return "passed";
  current = null;
  return ask;
}

/** Every write goes through here, so the release timer always matches.
 *  *there* are the sessions that exist already. Null forgets every ask. */
export function setPendingNew(next: string | null, there: Iterable<string> = []): void {
  if (next !== null) return add(next, null, there);
  asks.forEach(remove);
  known = new Set();
  current = null;
  letGo();
}

/** The same for an open_workspace of *path*. One for the folder that opens
 *  already, a second press, gets a chat of its own from the engine; the first
 *  one's still is the one that opens. */
export function setPendingFolder(path: string, there: Iterable<string>): void {
  const first = current;
  add(null, path, there);
  if (first?.folder === path) current = first;
}

function add(anchor: string | null, folder: string | null, there: Iterable<string>): void {
  const ask: Ask = { anchor, folder, timer: setTimeout(() => drop(ask), NEW_SESSION_REPLY_MS) };
  for (const id of there) known.add(id);
  asks.push(ask);
  current = ask;
  carried = null;
}

function remove(ask: Ask): void {
  clearTimeout(ask.timer);
  asks = asks.filter((one) => one !== ask);
}

/** *ask* has no chat to wait for any more. */
function drop(ask: Ask): void {
  remove(ask);
  if (ask !== current) return;
  current = null;
  letGo();
}

/** Whatever the new chat did not take goes back (TD-5527). */
function letGo(): void {
  carried = null;
  giveBackNewChatBox();
}

/** Forget the ask that *event* refuses, if it refuses one. */
export function takeRefusal(event: ErrorEvent): boolean {
  const ask = asks.find((one) => refuses(event, one));
  if (ask !== undefined) drop(ask);
  return ask !== undefined;
}

/** True for an error that answers *ask*: for a new_session one naming the
 *  anchor (the hub's machine_unreachable), one that says so (TD-5527), and
 *  from an older engine one the anchor's computer sent without a session, or
 *  this daemon's own unknown-anchor refusal. A folder's refusal says so too;
 *  an older engine's does not, and there the timer above ends the wait. */
function refuses(event: ErrorEvent, { anchor, folder }: Ask): boolean {
  if (folder !== null) return event.in_reply_to === "open_workspace" && !event.machine;
  if (anchor === null) return false;
  if (event.session_id === anchor) return true;
  const mch = machineOf(anchor);
  if (event.session_id || (event.machine ?? null) !== mch) return false;
  return mch !== null || event.in_reply_to === "new_session" || event.code === "session_not_found";
}
