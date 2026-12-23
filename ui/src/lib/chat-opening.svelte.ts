// Which chats are being opened (TD-5511): attached, with their saved events
// still on the way. Its own module, so the pane can ask without knowing the
// connection.

import { SvelteMap } from "svelte/reactivity";

/** `late`: nothing of the chat has come for a while. The pane stops saying
 *  that it opens, but knows no more of the chat than before. */
export type ChatOpening = "opening" | "late";

const chats = new SvelteMap<string, ChatOpening>();

/** Null once the stores have the chat, or the window let it go. */
export function setChatOpening(sessionId: string, state: ChatOpening | null): void {
  if (state === null) chats.delete(sessionId);
  else chats.set(sessionId, state);
}

/** Whether the pane says that this chat is opening. */
export function isChatOpening(sessionId: string | null): boolean {
  return sessionId !== null && chats.get(sessionId) === "opening";
}

let replaying = false;

/** Hand on an event of a held replay. */
export function asReplay(deliver: () => void): void {
  replaying = true;
  try {
    deliver();
  } finally {
    replaying = false;
  }
}

/** Whether the event being handed on is from a chat's past. All of a replay
 *  goes through without a pause, so a microtask from here is after it. */
export function isReplaying(): boolean {
  return replaying;
}

/** Whether the stores have yet to hear anything of this chat. */
export function isChatUnheard(sessionId: string | null): boolean {
  return sessionId !== null && chats.has(sessionId);
}
