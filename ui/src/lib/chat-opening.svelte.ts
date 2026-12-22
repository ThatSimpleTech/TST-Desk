// Which chats are being opened (TD-5511): attached, with their saved events
// still on the way. Its own module, so the pane can ask without knowing the
// connection.

import { SvelteSet } from "svelte/reactivity";

const opening = new SvelteSet<string>();

export function setChatOpening(sessionId: string, on: boolean): void {
  if (on) opening.add(sessionId);
  else opening.delete(sessionId);
}

export function isChatOpening(sessionId: string | null): boolean {
  return sessionId !== null && opening.has(sessionId);
}
