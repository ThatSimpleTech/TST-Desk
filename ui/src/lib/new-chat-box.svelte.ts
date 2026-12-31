// The message box while a new chat opens (TD-5527).
//
// New chat asks the engine for one, and so does opening a folder (TD-5547);
// the answer opens it. Until then the pane still shows the chat before it, so
// what was typed, or sent with Enter, went to that chat. Those words are for
// the new one: they wait here, and go back to the box in view when no chat
// could be opened. The composer keeps the files staged meanwhile the same way.

import { tick } from "svelte";
import type { NewAttachment } from "./attachments";
import { addToDraft, chat } from "./chat-store.svelte.js";
import { appendWords } from "./draft-store";

/** The new chat's box, where a box is named by its chat: it has none yet. */
export const NEW_CHAT = "new chat";

/** A message Enter sent before its chat was there. `send` answers false when
 *  the chat that opened cannot take it: its text then goes into the box. */
interface WaitingSend {
  text: string;
  files: readonly NewAttachment[];
  send: () => boolean | void;
}

const box = $state({
  /** The chat in view when New chat was asked for, while the new one opens. */
  over: null as string | null,
  text: "",
});
let sends: WaitingSend[] = [];

/** What is typed from here on is for the chat being opened. */
export function openNewChatBox(): void {
  box.over = chat.sessionId;
}

/** Whether the message box in view is the new chat's. */
export function isNewChatBox(): boolean {
  return box.over !== null && box.over === chat.sessionId;
}

/** Whether a new chat is on its way, whichever chat is in view. */
export function newChatOpens(): boolean {
  return box.over !== null;
}

export function boxText(): string {
  return isNewChatBox() ? box.text : chat.draft;
}

export function setBoxText(text: string): void {
  if (isNewChatBox()) box.text = text;
  else chat.draft = text;
}

/** Put words that came late into the box they were meant for (TD-5552): a
 *  chat's own, in view or not, or the one of the chat being opened. */
export function addWordsTo(id: string, words: string): void {
  if (id === NEW_CHAT) box.text = appendWords(box.text, words);
  else addToDraft(id, words);
}

/** Send *message* once its chat is there. */
export function sendOnceOpen(message: WaitingSend): void {
  sends.push(message);
}

/** Take what waited, once. The caller has the chat it is for. */
export function takeNewChatBox(): { text: string; sends: WaitingSend[] } {
  const taken = { text: box.text, sends };
  box.over = null;
  box.text = "";
  sends = [];
  return taken;
}

/** Another place was asked for before this chat came (TD-5605). What was typed for
 *  it, and what Enter sent, stands in the box again: the person sees where it goes
 *  now, and none of it goes to a place they have left. */
export function keepForNextChat(): void {
  const unsent = sends;
  sends = [];
  box.text = joined([...unsent.map((message) => message.text), box.text]);
  // The files, once the message box has taken up this chat's own.
  void tick().then(() => giveBackFiles(unsent));
}

const joined = (parts: string[]): string => parts.filter((part) => part.trim() !== "").join("\n\n");

function giveBackFiles(unsent: readonly WaitingSend[]): void {
  const files = unsent.flatMap((message) => message.files);
  if (files.length > 0) chat.refusedSend = { files, code: "", message: "" };
}

/** No chat came: everything goes back to the box in view, after its own words. */
export function giveBackNewChatBox(): void {
  const { text, sends: unsent } = takeNewChatBox();
  const words = joined([...unsent.map((message) => message.text), text]);
  if (words !== "") chat.draft = joined([chat.draft, words]);
  giveBackFiles(unsent);
}
