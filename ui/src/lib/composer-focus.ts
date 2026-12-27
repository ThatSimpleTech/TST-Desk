// The cursor goes to the message box when a chat is opened (TD-5527), so
// what is typed next goes there: after New chat it stayed on the button.

import { tick } from "svelte";
import { narrowMediaQuery } from "./layout-mode";

/** Put the cursor in the message box, once the opened chat has been drawn.
 *
 *  Not on a phone, where focus raises the keyboard over the chat. The wait
 *  also lets a closing palette or dialog give focus back first. */
export function focusComposer(): void {
  if (typeof document === "undefined") return;
  if (window.matchMedia?.(narrowMediaQuery()).matches) return;
  void tick().then(() => document.querySelector<HTMLElement>(".composer textarea")?.focus());
}

/** The same for a chat the window opened by itself (at launch, or the first
 *  one of a folder): only when nothing else has the cursor. */
export function focusComposerIfFree(): void {
  if (typeof document === "undefined") return;
  if (document.activeElement === null || document.activeElement === document.body) focusComposer();
}
