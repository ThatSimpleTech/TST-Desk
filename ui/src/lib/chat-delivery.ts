// Getting each message to the engine once (TD-5508).
//
// The outbox (message-outbox.ts) keeps what was sent and not confirmed. This
// module decides what happens to it when the socket comes back, a chat is
// opened, or the engine answers:
//
// - An engine that knows message ids gets the same message again with the
//   same id. If it had saved the first one it only confirms, so it does not
//   matter on which side of the save the socket or the engine died.
// - An older engine would run a second copy, so nothing is sent to it again.
//   A message whose turn never began goes back to the composer instead, and
//   the note says the engine could not confirm it.
//
// A chat on this computer is served at the handshake, open or not. One on a
// paired computer waits for its own replay_done, which is the only word on
// whether that computer's engine knows ids.

import { toWireAttachments, type NewAttachment } from "./attachments";
import { isBridged } from "./bridged-id";
import { numberUnconfirmed, unconfirmed } from "./chat-history";
import type { ChatMessage } from "./chat-message";
import type { MessageQueue, SendMode } from "./chat-queue";
import type { ChatState } from "./chat-store";
import { dropSent, noteSent, prependDraft } from "./draft-store";
import type { FirstTokenWait } from "./first-token-wait";
import type { MessageOutbox, OutboxMessage } from "./message-outbox";
import type { SetPlan, UserMessage } from "./protocol";
import { viewerTimeZone } from "./scheduled";
import { isTerminal } from "./session-binding";
import { noteSentFiles, takeSentFiles, type SentFiles } from "./sent-files-held";

/** An older engine's user_turn is matched by text. One logged this long
 *  before the send is an earlier message with the same words; the slack is
 *  for two computers whose clocks differ. */
const CLOCK_SLACK_MS = 60_000;

export const NOT_CONFIRMED =
  "The connection dropped before TST Desk's engine confirmed this message, and this version of the engine can't say whether it arrived. Check the chat before you send it again.";
export const STOPPED_UNSENT = "You pressed Stop before this message was delivered, so it was not sent.";
export const FILES_NOT_KEPT = "Its files were not kept. Attach them again before you send it.";

/** The status line for a message the engine has not confirmed, in place of
 *  Working: nothing is working on it. */
export function undeliveredLine(connected: boolean): string {
  return connected
    ? "Not delivered yet. TST Desk's engine is not answering."
    : "Not delivered yet. Waiting to reconnect.";
}

export function toWire(message: OutboxMessage, files: readonly NewAttachment[]): UserMessage {
  const wire: UserMessage = {
    type: "user_message",
    session_id: message.sessionId,
    content: message.text,
    message_id: message.id,
  };
  // Omitted rather than sent empty when there are none (TD-1709), and
  // `steer` is the same: only a steer carries it.
  if (files.length > 0) wire.attachments = toWireAttachments(files);
  if (message.mode === "steer") wire.steer = true;
  const timezone = viewerTimeZone();
  if (timezone !== undefined) wire.timezone = timezone;
  return wire;
}

export interface DeliveryDeps {
  state: ChatState;
  outbox: MessageOutbox;
  wait: Pick<FirstTokenWait, "begin" | "end">;
  queue: () => Pick<MessageQueue, "settle" | "restoreSent">;
  sending: string[];
  sendingFiles: SentFiles[];
  allocateId: () => string;
  turnLive: () => boolean;
  /** The first send. */
  send: (message: UserMessage) => boolean;
  /** Again, possibly for a chat that is not open. */
  resend: (message: UserMessage | SetPlan) => boolean;
  /** The engine this window talks to said it knows message ids. */
  engineKnowsIds: () => boolean;
}

export type TurnAsTold = Pick<ChatMessage, "text" | "at" | "attachments">;

export interface Delivery {
  /** Send one message and keep it until it is confirmed. False when it did
   *  not go out: nothing is kept then. `plan` is a task given with `/plan`:
   *  the switch went out just before it, and does again if it has to. */
  send(text: string, mode: SendMode, files: readonly NewAttachment[], plan?: boolean): boolean;
  /** The pane shows another chat now. */
  bound(): void;
  /** The socket handshook. */
  reconnected(): void;
  /** A held replay is about to be handed on, or was (TD-5511). */
  heldReplay(stage: "start" | "end"): void;
  /** The bound chat's replay is over. */
  caughtUp(ownerKnowsIds: boolean): void;
  /** The engine that owns the bound chat knows ids, as its last replay said. */
  knowsIds(): boolean;
  /** The engine has the message with this id. */
  confirmed(id: string): void;
  /** The engine kept this message over a restart and lists it: that is where
   *  it shows now. */
  heldThere(id: string): void;
  /** A turn of the bound chat began. `at` is the engine's time, if known.
   *  Returns the unconfirmed message that its words belong to, if any. */
  turnBegan(turnId: string, text: string, at: number | null): OutboxMessage | undefined;
  /** That turn's row shows a message of ours, by its words alone. `told` is
   *  the turn as the engine tells it: right after all if this engine turns
   *  out to know ids, for then ours is another one (TD-5511). */
  takenByWords(turnId: string, told: TurnAsTold): void;
  /** The engine refused this id. False when the message belongs to a chat
   *  that is not open: it is kept for that chat. True: the caller gives it
   *  back, and it is the newest of `sending`. */
  refusedHere(id: string, code: string, message: string): boolean;
  /** An older engine refused a send of the bound chat, told by its text. */
  refusedText(text: string): void;
  /** Stop was pressed. */
  stopped(): void;
  /** Another window changed what is stored: a message was confirmed there, or
   *  refused there for the chat this one shows. */
  changedElsewhere(): void;
}

export function createDelivery(deps: DeliveryDeps): Delivery {
  const { state, outbox, wait, sending, sendingFiles } = deps;

  let ownerKnows = false;
  // To send again, by message id, and the chats being served right now.
  const owed = new Set<string>();
  const serving = new Set<string>();
  // Rows sent while the chat was still opening (TD-5511), out of the pane
  // while its replay is handed on: that starts with an empty pane, and these
  // come after all of it.
  let aside: ChatMessage[] = [];
  // By turn id, until the replay says whether this engine knows ids.
  const taken = new Map<string, TurnAsTold>();

  /** The engine knows ids: the turns that took a row by its words are others'
   *  after all, and ours go behind the conversation with the rest. */
  function untake(): void {
    for (const [turnId, told] of taken) {
      const row = state.messages.find((m) => m.turnId === turnId);
      if (row === undefined) continue;
      if (row.sentId !== undefined) {
        aside.push({ ...row, id: deps.allocateId(), turnId: undefined, userIndex: undefined });
        noteSent(sending, row.text);
        noteSentFiles(sendingFiles, row.text, outbox.filesNow(row.sentId) ?? []);
      }
      Object.assign(row, told, { sentId: undefined });
    }
  }

  /** Our message shows elsewhere now: a turn that took its row by its words
   *  is not to bring it back. */
  function letGo(id: string): void {
    for (const row of state.messages) {
      if (row.sentId === id && row.turnId !== undefined && row.turnId !== id) row.sentId = undefined;
    }
  }

  /** Behind the conversation again, but not between a reply still being
   *  written and the rest of it, which only ever joins the last row. One
   *  whose turn the replay already had is there. An engine without ids says
   *  so by the text (`turnBegan`). */
  function putBack(knows: boolean): void {
    const lastUser = state.messages.filter((row) => row.role === "user").pop();
    const rows = aside.filter(({ sentId: id, text }) => {
      if (id === undefined || state.messages.some((row) => row.turnId === id)) return false;
      const owed = outbox.get(id) !== undefined;
      // Its turn began so long ago that the log no longer has the start. The
      // older part of the chat has it then, as the last question, with no id.
      if (!owed && lastUser?.restored === true && lastUser.text === text) return false;
      return knows || (owed && !outbox.isStarted(id));
    });
    aside = [];
    if (rows.length === 0) return;
    const last = state.messages[state.messages.length - 1];
    const writing = last !== undefined && last.role === "assistant" && !last.complete;
    state.messages.splice(state.messages.length - (writing ? 1 : 0), 0, ...rows);
    numberUnconfirmed(state);
    // The replay's own turns ended the wait for this one. In a chat that has
    // stopped, no turn is coming.
    const ended = state.turnState !== null && isTerminal(state.turnState);
    if (!deps.turnLive() && !ended) wait.begin();
  }

  function refresh(): void {
    state.undelivered = state.sessionId !== null && outbox.waiting(state.sessionId);
  }

  function echo(message: OutboxMessage): void {
    state.messages.push({
      id: deps.allocateId(),
      role: "user",
      text: message.text,
      complete: true,
      at: message.at,
      attachments: message.files.length === 0 ? undefined : [...message.files],
      siblingIndex: 0,
      siblingCount: 1,
      sentId: message.id,
    });
    numberUnconfirmed(state);
  }

  /** Put an unconfirmed message this pane does not show back where it was:
   *  its bubble, or the strip for one that joins a running turn. */
  function show(message: OutboxMessage): void {
    const steer = message.mode === "steer";
    const shown = steer
      ? state.queued.some((row) => row.waiting === true && row.text === message.text)
      : state.messages.some((row) => row.sentId === message.id);
    if (shown) return;
    const files = outbox.filesNow(message.id);
    if (steer) {
      // Its row could go back to being an ordinary one, to send or edit, so
      // it is not shown until its files are here (`again`).
      if (files === null) return;
      deps.queue().restoreSent(message.text, files);
    } else {
      echo(message);
    }
    noteSent(sending, message.text);
    noteSentFiles(sendingFiles, message.text, files ?? []);
    if (message.mode === "turn" && !deps.turnLive()) wait.begin();
  }

  function put(message: OutboxMessage, files: readonly NewAttachment[]): void {
    // The engine that lost the task lost the switch too, and without it the
    // task would run with writes on.
    if (message.plan === true) deps.resend({ type: "set_plan", session_id: message.sessionId, on: true });
    if (!deps.resend(toWire(message, files))) return;
    outbox.markSent(message.id);
    if (message.sessionId !== state.sessionId) return;
    if (files.length > 0) {
      takeSentFiles(sendingFiles, message.text);
      noteSentFiles(sendingFiles, message.text, files);
    }
    // Its turn can start only now, so the clock starts again too.
    if (message.mode === "turn" && !deps.turnLive()) {
      wait.end();
      wait.begin();
    }
  }

  /** Send these again. Runs through at once unless a page reload left files
   *  to read back first. A chat's messages go out in the order they were
   *  written, whoever asks and however often: the handshake and the end of
   *  the replay can both ask while one is still being read. */
  function again(messages: readonly OutboxMessage[]): void {
    for (const { id } of messages) owed.add(id);
    for (const sessionId of new Set(messages.map((m) => m.sessionId))) void sendOwed(sessionId);
  }

  async function sendOwed(sessionId: string): Promise<void> {
    if (serving.has(sessionId)) return;
    serving.add(sessionId);
    for (;;) {
      const message = outbox
        .list(sessionId)
        .find((m) => owed.has(m.id) && m.refused === undefined && m.stopped !== true);
      if (message === undefined) break;
      let files = outbox.filesNow(message.id);
      if (files === null) {
        files = await outbox.loadFiles(message.id);
        // Confirmed meanwhile, by this window or another.
        if (outbox.get(message.id) === undefined) continue;
        const here = message.sessionId === state.sessionId && state.caughtUp;
        if (files === null) {
          // Never sent without them: that would be another message.
          owed.delete(message.id);
          outbox.refuse(message.id, "attachments_not_kept", "This message was not delivered.");
          if (here) await giveBack(message.id);
          continue;
        }
        if (here) show(message);
      }
      owed.delete(message.id);
      put(message, files);
    }
    serving.delete(sessionId);
    refresh();
  }

  function hide(message: OutboxMessage): void {
    if (message.mode === "steer") deps.queue().settle(message.text);
    const index = state.messages.findIndex((row) => row.sentId === message.id);
    if (index >= 0) state.messages.splice(index, 1);
    dropSent(sending, message.text);
    takeSentFiles(sendingFiles, message.text);
  }

  /** Text and files go back to the composer with the reason under it. Left
   *  in the outbox when the pane moved on before the files were read. */
  async function giveBack(id: string): Promise<void> {
    const message = outbox.get(id);
    if (message?.refused === undefined) return;
    const files = outbox.filesNow(id) ?? (await outbox.loadFiles(id));
    if (message.sessionId !== state.sessionId || outbox.get(id) === undefined) return;
    hide(message);
    prependDraft(state, message.text);
    const reason = files === null ? `${message.refused.message} ${FILES_NOT_KEPT}` : message.refused.message;
    state.refusedSend = {
      // A burst gives back several before the composer has taken the first.
      files: [...(files ?? []), ...(state.refusedSend?.files ?? [])],
      code: message.refused.code,
      message: reason,
    };
    outbox.done(id);
    if (!deps.turnLive()) wait.end();
    refresh();
  }

  return {
    send(text, mode, files, plan = false) {
      if (state.sessionId === null) return false;
      // Kept first: a page that dies here still has it.
      const message = outbox.add(state.sessionId, text, mode, files, plan);
      if (!deps.send(toWire(message, files))) {
        outbox.done(message.id);
        return false;
      }
      noteSent(sending, text);
      noteSentFiles(sendingFiles, text, files);
      // A steer has no bubble yet: its user_turn places it (TD-5112).
      if (mode !== "steer") echo(message);
      refresh();
      return true;
    },

    bound() {
      ownerKnows = false;
      aside = [];
      taken.clear();
      // Read now, so the replay can match its turns against them.
      if (state.sessionId !== null) outbox.list(state.sessionId);
      refresh();
    },

    reconnected() {
      outbox.connected();
      if (!deps.engineKnowsIds()) return;
      const due = outbox
        .list()
        .filter((m) => !isBridged(m.sessionId) && m.refused === undefined && m.stopped !== true);
      again(due);
    },

    heldReplay(stage) {
      if (stage === "end") {
        // Only a replay without its end leaves any: `caughtUp` has the rest.
        putBack(deps.engineKnowsIds() && !isBridged(state.sessionId));
        return;
      }
      aside = state.messages.filter(unconfirmed);
      if (aside.length > 0) state.messages = state.messages.filter((row) => !unconfirmed(row));
    },

    caughtUp(ownerKnowsIds) {
      const sid = state.sessionId;
      if (sid === null) return;
      const knows = ownerKnowsIds && deps.engineKnowsIds();
      ownerKnows = knows;
      if (knows) untake();
      taken.clear();
      putBack(knows);
      const due: OutboxMessage[] = [];
      const back: string[] = [];
      for (const message of outbox.list(sid)) {
        // The link to a paired computer can drop with this socket up, and
        // its replay then comes again: "sent here" says nothing there.
        const here = outbox.sentHere(message.id) && !(knows && isBridged(sid));
        if (message.refused !== undefined) {
          back.push(message.id);
        } else if (knows && message.stopped === true && !here) {
          outbox.refuse(message.id, "stopped", STOPPED_UNSENT);
          back.push(message.id);
        } else if (knows) {
          show(message);
          if (!here) due.push(message);
        } else if (outbox.isStarted(message.id)) {
          outbox.done(message.id);
        } else if (here) {
          show(message);
        } else if (message.mode !== "turn" || message.text === "") {
          // Waiting behind a turn, or files alone: an older engine gives no
          // sign to tell a lost one by, so it is treated as arrived.
          outbox.done(message.id);
        } else {
          outbox.refuse(message.id, "not_confirmed", NOT_CONFIRMED);
          back.push(message.id);
        }
      }
      // Newest first: each goes in front of the last.
      for (const id of back.reverse()) void giveBack(id);
      again(due);
      refresh();
    },

    knowsIds: () => ownerKnows,

    confirmed(id) {
      outbox.done(id);
      refresh();
    },

    heldThere(id) {
      aside = aside.filter((row) => row.sentId !== id);
      letGo(id);
      outbox.done(id);
      refresh();
    },

    turnBegan(turnId, text, at) {
      let match: OutboxMessage | undefined;
      if (outbox.get(turnId) !== undefined) {
        outbox.done(turnId);
      } else if (state.sessionId !== null && outbox.waiting(state.sessionId)) {
        match = outbox
          .list(state.sessionId)
          .find(
            (m) =>
              m.text !== "" &&
              !outbox.isStarted(m.id) &&
              (text === m.text || text.startsWith(`${m.text}\n\n`)) &&
              (at === null || at >= m.at - CLOCK_SLACK_MS),
          );
        // An older engine has no other way to say it arrived. Until the
        // replay is over there is no telling which engine this is, and from
        // one that knows ids this is another window's message with the same
        // words, so it is only marked: ours is still owed.
        if (match !== undefined && state.caughtUp && !ownerKnows) outbox.done(match.id);
        else if (match !== undefined) outbox.markStarted(match.id);
      }
      refresh();
      return match;
    },

    takenByWords(turnId, told) {
      if (!state.caughtUp) taken.set(turnId, told);
    },

    refusedHere(id, code, message) {
      const refused = outbox.get(id);
      if (refused !== undefined && refused.sessionId !== state.sessionId) {
        outbox.refuse(id, code, message);
        return false;
      }
      const text = refused?.text ?? state.messages.find((row) => row.sentId === id)?.text;
      if (text === undefined) return false;
      letGo(id);
      dropSent(sending, text);
      noteSent(sending, text);
      // An earlier turn with the same words, replayed meanwhile, may have
      // taken its files for its own.
      const files = outbox.filesNow(id);
      if (files !== null && files.length > 0) {
        takeSentFiles(sendingFiles, text);
        noteSentFiles(sendingFiles, text, files);
      }
      outbox.done(id);
      refresh();
      return true;
    },

    refusedText(text) {
      if (state.sessionId === null) return;
      const newest = outbox.list(state.sessionId).filter((m) => m.text === text).pop();
      if (newest !== undefined) outbox.done(newest.id);
      refresh();
    },

    stopped() {
      if (state.sessionId === null) return;
      for (const message of outbox.list(state.sessionId)) {
        if (message.mode === "turn" && !outbox.isStarted(message.id)) outbox.stop(message.id);
      }
    },

    changedElsewhere() {
      // Before the replay is through there is no telling; `caughtUp` looks.
      if (state.sessionId === null || !state.caughtUp) return;
      const refused = outbox.list(state.sessionId).filter((m) => m.refused !== undefined);
      for (const message of refused.reverse()) void giveBack(message.id);
      refresh();
    },
  };
}
