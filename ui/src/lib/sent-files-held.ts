// COMPOSER-04: the files of each send on its way, so a send the daemon
// refuses gives its files back to the composer instead of losing them.
// Kept beside the texts in draft-store's `sending`, and bounded the same way.

import type { NewAttachment } from "./attachments";

export interface SentFiles {
  text: string;
  files: NewAttachment[];
}

const MAX_HELD = 8;

/** A send went out. One with no files is noted too, so a refusal of it
 *  never takes another send's files. */
export function noteSentFiles(held: SentFiles[], text: string, files: readonly NewAttachment[]): void {
  held.push({ text, files: [...files] });
  if (held.length > MAX_HELD) held.shift();
}

/** The files of the newest send of *text*, removed from the list. */
export function takeSentFiles(held: SentFiles[], text: string): NewAttachment[] {
  for (let i = held.length - 1; i >= 0; i--) {
    if (held[i].text === text) return held.splice(i, 1)[0].files;
  }
  return [];
}

/** The daemon started a turn with *text*: its files went with it. */
export function forgetSentFiles(held: SentFiles[], text: string): void {
  takeSentFiles(held, text);
}
