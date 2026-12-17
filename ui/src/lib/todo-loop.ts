// The todo loop's steps on the reply they belong to (TD-5459). The daemon
// sends a `todo_loop` event each time it asks for a list, sends the model
// back to an open item, starts or ends a review round, or pauses the turn.

import type { TodoNote } from "./chat-message";
import type { TodoLoop } from "./protocol";

export function todoFromEvent(event: TodoLoop): TodoNote {
  return {
    kind: event.kind,
    round: event.round ?? 0,
    openItems: event.open_items ?? 0,
    nextItem: event.next_item ?? null,
  };
}

function items(n: number): string {
  return `${n} ${n === 1 ? "item" : "items"}`;
}

/** The note's one line. */
export function todoLabel(note: TodoNote): string {
  switch (note.kind) {
    case "list_asked":
      return "Asked the agent to write its todo list before going on";
    case "sent_back":
      return note.nextItem
        ? `Sent back to work: ${items(note.openItems)} still open, next “${note.nextItem}”`
        : `Sent back to work: ${items(note.openItems)} still open`;
    case "review_started":
      return `Review round ${note.round}: re-running each item's check`;
    case "review_clean":
      return `Review round ${note.round} found nothing to fix`;
    case "paused":
      return `Paused: the agent stopped twice with ${items(note.openItems)} open`;
  }
}
