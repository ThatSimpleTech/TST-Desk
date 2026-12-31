// The cursor goes to the message box when a chat is opened (TD-5527), so
// what is typed next goes there: after New chat it stayed on the button.
//
// Where the focus goes on by itself, Enter and Escape that are still held down,
// or pressed a second time, were for the place it left. In the message box
// they would send what stands there, or stop the turn (TD-5605).

import { tick } from "svelte";
import { narrowMediaQuery } from "./layout-mode";

/** A desktop's time for a double press. */
export const DOUBLE_PRESS_MS = 500;

/** When the focus last went on by itself, or the last key held back since. */
let movedAt = -Infinity;

const MODIFIERS: ReadonlySet<string> = new Set(["Control", "Meta", "Shift", "Alt"]);

function onKey(event: KeyboardEvent): void {
  if (MODIFIERS.has(event.key)) return;
  const answers = event.key === "Enter" || event.key === "Escape";
  if (answers && (event.repeat || event.timeStamp - movedAt < DOUBLE_PRESS_MS)) {
    event.preventDefault();
    event.stopPropagation();
    movedAt = event.timeStamp;
  } else letKeys();
}

/** Another key, or words in the box: the person is there now. */
function letKeys(): void {
  document.removeEventListener("keydown", onKey, { capture: true });
  document.removeEventListener("input", letKeys, { capture: true });
}

/** Put the focus on what *find* gives, once the page has been drawn, and hold
 *  back the keys that were for the place before. After a press of the pointer
 *  no key is on its way. */
export function moveFocus(find: () => HTMLElement | null | undefined): void {
  const cause = window.event;
  const pointed = cause instanceof MouseEvent && cause.detail > 0;
  void tick().then(() => {
    const target = find();
    if (!target || target === document.activeElement) return;
    target.focus();
    if (pointed) return;
    movedAt = performance.now();
    document.addEventListener("keydown", onKey, { capture: true });
    document.addEventListener("input", letKeys, { capture: true });
  });
}

/** Put the cursor in the message box, once the opened chat has been drawn.
 *
 *  Not on a phone, where focus raises the keyboard over the chat. The wait
 *  also lets a closing palette or dialog give focus back first. */
export function focusComposer(): void {
  if (typeof document === "undefined") return;
  if (window.matchMedia?.(narrowMediaQuery()).matches) return;
  moveFocus(() => document.querySelector<HTMLElement>(".composer textarea"));
}

/** The same for a chat the window opened by itself (at launch, or the first
 *  one of a folder): only when nothing else has the cursor. */
export function focusComposerIfFree(): void {
  if (typeof document === "undefined") return;
  if (document.activeElement === null || document.activeElement === document.body) focusComposer();
}
