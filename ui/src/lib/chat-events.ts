// Apply one daemon event to the chat transcript (TD-1004).
//
// Split out of createChatStore so the store stays the wiring — send, bind,
// queue, wait — and this file is the reducer. It knows events and the
// message list; it does not own the socket.

import { endSafeStart, holdsAutoBind } from "./safe-start.svelte.js";
import type { BranchSnaps } from "./chat-fork";
import { applyHeldList, clearHeldPending, hasBegun } from "./chat-held";
import {
  applyHistory,
  applyHistoryPart,
  clearLoading,
  nextUserIndex,
  noteShortened,
  noteTrimmed,
  numberUnconfirmed,
  recoveredCopy,
  unconfirmed,
} from "./chat-history";
import { markResponse, withdrawResponse } from "./chat-retract";
import { clearFailure, noteFailure } from "./chat-failure";
import { CORRECTED } from "./chat-message";
import type { Delivery } from "./chat-delivery";
import type { ChatMessage, ChatPart, ChatState, ToolBlock } from "./chat-store";
import type { MessageQueue } from "./chat-queue";
import { toChips, type AttachmentChip } from "./attachments";
import { dropSent, prependDraft, refusedSend, returnToDraft, takeSentText } from "./draft-store";
import { forgetSentFiles, takeSentFiles, type SentFiles } from "./sent-files-held";
import type { FirstTokenWait } from "./first-token-wait";
import { machineOf } from "./bridged-id";
import type { DaemonEventUnion, SessionState, SessionSummary, TurnAttachment } from "./protocol";
import { asksTheAgent, isSilent, wasForApp, type AppAsk } from "./app-ask";
import { sentFileFromEvent, type SentFileRef } from "./sent-files";
import { checkFromEvent } from "./stop-check";
import { accountEmptyLine } from "./timeline";
import { goalFromEvent, todoFromEvent } from "./todo-loop";
import { endingFromEvent } from "./turn-ending";
import { chooseBoundSession, isTerminal } from "./session-binding";
import { windowBindSessionId } from "./window-bind";
import { runningCall } from "./work-status";
import { addRestored, staysInChat } from "./undo-rows";

/** The bridged session the pane holds while no list has named it yet, and
 *  the last list, so a hold released by a machine_list can be re-decided
 *  without waiting for another list (TD-5015). The store sets `sessionId`
 *  on each bind; the reducer releases it. */
export interface BindHold {
  sessionId: string | null;
  lastList: readonly SessionSummary[];
  /** The bound session's archived flag as a list last named it, or as its
   *  row was when the pane bound it (TD-5201). A list without it (a hub
   *  just back, with no remote rows yet) leaves the flag as it was. */
  boundArchived: boolean;
}

/** Collaborators the reducer may touch. The store keeps the rest. */
export interface ChatEventContext {
  state: ChatState;
  wait: Pick<FirstTokenWait, "begin" | "end" | "again" | "forServer" | "forAgent">;
  queue: Pick<MessageQueue, "flushHead" | "sendAll" | "settle" | "hasWaiting" | "release">;
  /** Messages the daemon has not confirmed (TD-5508, chat-delivery.ts). */
  delivery: Omit<Delivery, "send" | "bound" | "reconnected" | "stopped">;
  forks: BranchSnaps;
  allocateId: () => string;
  switchSession: (sessionId: string | null, turnState: SessionState["state"] | null) => void;
  /** The pane bound a listed session by itself (TD-5201, ChatDeps). */
  onAutoBind: (session: SessionSummary) => void;
  hold: BindHold;
  /** Texts sent and not yet started or refused (TD-5023, draft-store.ts). */
  sending: string[];
  /** Their files, so a refused send gives them back (COMPOSER-04). */
  sendingFiles: SentFiles[];
  /** COMPOSER-05: false for a turn's end or pause at or before the point this
   *  chat's queue was set aside: a replayed old one must not send a row. */
  drainsAt: (seq: number | null | undefined) => boolean;
  /** Write the bound session's waiting draft save now (TD-5019). */
  flushDraft: () => void;
  /** Sent files whose send_file call the pane has not seen yet, by
   *  tool_call_id (TD-5144). The store empties it on every bind. */
  earlyFiles: Map<string, SentFileRef[]>;
  /** The app's question about older open work, whose answer the chat never
   *  shows. The store clears it on every bind. */
  appAsk: AppAsk;
}

/** A row's author is whoever wrote its latest response (JOURNEY1-10). */
function authorFrom(state: ChatState, row: ChatMessage, responseId: string | null | undefined): void {
  if (!responseId) return;
  const author = state.authors[responseId];
  if (author !== undefined) row.author = author;
}

/** The reason of the session_state a stopping engine logs (session.py's SHUTDOWN_REASON). */
const ENGINE_STOPPED = "daemon shutdown";

/** The role's name as Settings shows it. */
export function tierLabel(tier: "brain" | "worker" | "validator"): string {
  return tier === "brain" ? "Brain" : tier === "worker" ? "Worker" : "Validator";
}

/** Re-decide the pane's session from a list and apply the choice. */
function rebindFrom(ctx: ChatEventContext, summaries: readonly SessionSummary[]): void {
  const { state, hold } = ctx;
  // A chat is open (the person picked one): safe start is over (CHAT-01).
  if (state.sessionId !== null) endSafeStart();
  const choice = chooseBoundSession(
    summaries,
    state.sessionId,
    windowBindSessionId(),
    hold.sessionId,
    hold.boundArchived,
  );
  if (choice.action === "bind") {
    // CHAT-01: a safe start opens on New chat; the person picks a chat.
    // A window opened for one chat still shows it.
    if (holdsAutoBind(state.sessionId) && windowBindSessionId() === null) return;
    ctx.switchSession(choice.sessionId, choice.turnState);
    const bound = summaries.find((s) => s.session_id === choice.sessionId);
    if (bound !== undefined) ctx.onAutoBind(bound);
  } else if (choice.action === "unbind") {
    ctx.switchSession(null, null);
  } else if (choice.turnState !== null) {
    // Staying put, and the refresh brought a turn state worth taking.
    // A null there is the one that must not be taken (TD-1714).
    state.turnState = choice.turnState;
  }
}

/** When the daemon logged *event* (TD-5457), in epoch ms; null for an
 *  event logged before it stamped them, so a replayed row shows no time
 *  rather than the moment the chat was opened. */
export function eventMs(event: { ts?: number | null }): number | null {
  return typeof event.ts === "number" ? Math.round(event.ts * 1000) : null;
}

/** The event's time for a duration (thinking), or now for an unstamped one. */
function clockOf(event: { ts?: number | null }): number {
  return eventMs(event) ?? Date.now();
}

function currentAssistant(ctx: ChatEventContext, at: number | null): ChatMessage {
  const last = ctx.state.messages[ctx.state.messages.length - 1];
  if (last !== undefined && last.role === "assistant" && !last.complete) {
    return last;
  }
  const row: ChatMessage = {
    id: ctx.allocateId(),
    role: "assistant",
    text: "",
    complete: false,
    at,
    parts: [],
  };
  ctx.state.messages.push(row);
  // Under Svelte 5's $state each path to an object is its own proxy, and a
  // write through one is seen neither through another nor through the raw
  // object (TD-5144). So: return the row as the list holds it, and the
  // helpers below write through the row and read back what it stored.
  return ctx.state.messages[ctx.state.messages.length - 1];
}

/** Append a thinking delta to the row's ordered parts (TD-5470): the
 *  trailing thinking grows, or a new one opens after anything else, so a
 *  step's thinking sits right before what that step does. */
function appendThinking(row: ChatMessage, delta: string, nowMs: number): void {
  row.parts ??= [];
  const parts = row.parts;
  const last = parts[parts.length - 1];
  if (last !== undefined && last.kind === "reasoning" && !last.thinking.forApp) {
    last.thinking.text += delta;
  } else {
    parts.push({ kind: "reasoning", thinking: { text: delta, startedAt: nowMs } });
  }
}

/** What the agent wrote for the app, which the engine took out of its text (TD-5607): it
 *  stands with the thinking of the same response, before its text, in a paragraph of its own. */
function appendForApp(row: ChatMessage, delta: string, nowMs: number): void {
  const mark = row.responseMark;
  const goesOn = mark?.forApp === true;
  const join = (said: string): string => (said === "" || goesOn ? said : `${said}\n\n`) + delta;
  row.reasoning = join(row.reasoning ?? "");
  row.reasoningStartedAt ??= nowMs;
  if (mark !== undefined) mark.forApp = true;
  row.parts ??= [];
  const parts = row.parts;
  const begins = mark?.parts ?? parts.length;
  const grown = mark !== undefined && mark.thinkTail !== null ? 1 : 0;
  const own = parts.find((part, i) => i >= begins - grown && part.kind === "reasoning");
  if (own?.kind === "reasoning") {
    own.thinking.text = join(own.thinking.text);
  } else {
    parts.splice(begins, 0, { kind: "reasoning", thinking: { text: delta, ms: 0, forApp: true } });
  }
}

/** Whether the last piece on *row* was for the app. What comes now is not. */
function afterForApp(row: ChatMessage): boolean {
  const was = row.responseMark?.forApp === true;
  if (was && row.responseMark !== undefined) row.responseMark.forApp = false;
  return was;
}

/** The step moved on (its text, a tool call, a note) or the row is sealed:
 *  the trailing thinking stops counting, so its fold says how long it ran. */
function closeThinking(row: ChatMessage, nowMs: number): void {
  const parts = row.parts;
  if (parts === undefined) return;
  const last = parts[parts.length - 1];
  if (last === undefined || last.kind !== "reasoning" || last.thinking.ms !== undefined) return;
  const started = last.thinking.startedAt;
  last.thinking.ms = started === undefined ? 0 : Math.max(0, nowMs - started);
}

/** Push a part that is not text or thinking, closing the thinking before it. */
function pushPart(row: ChatMessage, part: ChatPart, nowMs: number): void {
  closeThinking(row, nowMs);
  row.parts ??= [];
  row.parts.push(part);
}

/** Append a content delta to the row's text and to its ordered parts: the
 *  trailing text segment grows, or a new one opens after a tool. */
function appendText(row: ChatMessage, delta: string, nowMs: number = Date.now()): void {
  row.text += delta;
  closeThinking(row, nowMs);
  row.parts ??= [];
  const parts = row.parts;
  const last = parts[parts.length - 1];
  if (last !== undefined && last.kind === "text") {
    last.text += delta;
  } else {
    parts.push({ kind: "text", text: delta });
  }
}

/** The first words of another response of the model stand in a paragraph of
 *  their own. Set against the words before them, two answers read as one, and a
 *  second one after a table was taken for more of its cells, which are not drawn
 *  (TD-5582). Not when it goes on from where the one before was cut. */
function beginResponse(state: ChatState, row: ChatMessage, responseId: string | null | undefined): void {
  const mark = row.responseMark;
  if (!responseId || mark?.id !== responseId || mark.text !== row.text.length) return;
  if (!state.authors[responseId]?.continues) newParagraph(row);
}

function newParagraph(row: ChatMessage): void {
  if (row.text === "") return;
  const last = row.parts?.[row.parts.length - 1];
  if (last?.kind === "text") last.text += "\n\n";
  row.text += "\n\n";
}

/** Append a tool call to the row's flat list and to its ordered parts. The
 *  part holds the block the list stored, so both are one object and a later
 *  result or file is visible wherever the row is read from. */
function appendTool(row: ChatMessage, block: ToolBlock, nowMs: number = Date.now()): ToolBlock {
  row.tools ??= [];
  row.tools.push(block);
  const stored = row.tools[row.tools.length - 1];
  pushPart(row, { kind: "tool", tool: stored }, nowMs);
  return stored;
}

/** Every copy of a call's block on the newest row that has it: the flat
 *  list's and the ordered part's. They are one object when appendTool made
 *  them; a row a fork restored (chat-fork.ts) can hold two proxies of one
 *  block, so a write goes to each. */
function findToolCopies(state: ChatState, toolCallId: string): ToolBlock[] {
  for (let i = state.messages.length - 1; i >= 0; i--) {
    const { tools = [], parts = [] } = state.messages[i];
    const copies = tools.filter((t) => t.toolCallId === toolCallId);
    for (const p of parts) {
      if (p.kind !== "tool" || p.tool.toolCallId !== toolCallId) continue;
      if (!copies.includes(p.tool)) copies.push(p.tool);
    }
    if (copies.length > 0) return copies;
  }
  return [];
}

/** Add a sent file to a block once: replay on attach is idempotent. */
function addFile(block: ToolBlock, ref: SentFileRef): void {
  const files = block.files ?? [];
  if (files.some((f) => f.artifactId === ref.artifactId)) return;
  block.files = [...files, ref];
}

/** Files held for a call the pane has not seen yet, at most this many
 *  calls. A call trimmed from the log never comes, so the oldest go. */
const EARLY_FILE_CALLS = 32;

function holdEarlyFile(ctx: ChatEventContext, toolCallId: string, ref: SentFileRef): void {
  const early = ctx.earlyFiles;
  const held = early.get(toolCallId) ?? [];
  if (!held.some((f) => f.artifactId === ref.artifactId)) held.push(ref);
  early.delete(toolCallId);
  early.set(toolCallId, held);
  while (early.size > EARLY_FILE_CALLS) {
    const oldest = early.keys().next().value;
    if (oldest === undefined) break;
    early.delete(oldest);
  }
}

/** Show a reply's start that was held as a possible line for the app. */
function showHeld(ctx: ChatEventContext, event: { ts?: number | null }): void {
  const held = ctx.appAsk.rest();
  if (held === "") return;
  const row = currentAssistant(ctx, eventMs(event));
  newParagraph(row);
  appendText(row, held, clockOf(event));
}

function sealInFlightAssistant(state: ChatState, nowMs: number = Date.now()): void {
  const last = state.messages[state.messages.length - 1];
  if (last !== undefined && last.role === "assistant" && !last.complete) {
    last.complete = true;
    // A turn can end on reasoning alone — a cancel mid-thought, or a
    // model that thought and then only called a tool. Stamp the elapsed
    // here too, or that disclosure counts forever (TD-1901).
    if (last.reasoningStartedAt !== undefined && last.reasoningMs === undefined) {
      last.reasoningMs = nowMs - last.reasoningStartedAt;
    }
    closeThinking(last, nowMs);
  }
}

type Refusal = Extract<DaemonEventUnion, { type: "error" }>;

/** The text of the send this refuses. A daemon that names the message was
 *  heard already (`refusedHere`); from an older one it is the newest. */
function takeRefused(ctx: ChatEventContext, event: Refusal): string | null {
  const text = refusedSend(ctx.sending);
  if (text !== null && event.message_id == null) ctx.delivery.refusedText(text);
  return text;
}

/** A refusal of a user_message (TD-5112). Every one names `in_reply_to`; an
 *  attachment code says so too, for a computer on an older daemon. */
function refusesSend(event: Refusal): boolean {
  return event.in_reply_to === "user_message" || event.code.startsWith("attachment_");
}

/** Any other refused send (an attachment the active tier cannot take, a
 *  session gone): only a Send now row still waiting for its turn needs the
 *  window (TD-5112). Left waiting it would hold the queue behind it for good.
 *  It leaves the strip and its text goes back to the composer, like any
 *  refused send's. The newest send on its way is the refused one. When the
 *  refusal crossed turn_complete, no turn is live and the clock started for
 *  it stops; a turn that is live keeps its own. */
function giveBackWaiting(ctx: ChatEventContext, event: Refusal): boolean {
  const { state } = ctx;
  const newest = ctx.sending[ctx.sending.length - 1];
  if (newest === undefined || ctx.queue.settle(newest) === undefined) return false;
  takeRefused(ctx, event);
  prependDraft(state, newest);
  giveBackFiles(ctx, newest, null);
  if (state.turnState === null) ctx.wait.end();
  return true;
}

/** COMPOSER-04: a send from the composer the daemon refused (a file the
 *  chat's model cannot take, any cap). It looked sent: its bubble stayed,
 *  the draft and files were gone and the pane sat on Working. Now the
 *  bubble goes, the text and files go back to the composer with the
 *  reason under it, and the wait ends unless a turn is live. */
function giveBackSend(ctx: ChatEventContext, event: Refusal): void {
  const refused = takeRefused(ctx, event);
  if (refused === null) return;
  returnToDraft(ctx.state, refused);
  giveBackFiles(ctx, refused, event);
  // The turn it was waiting for never starts. One already running keeps
  // its own clock.
  if (!isLive(ctx.state)) ctx.wait.end();
}

/** A turn is running or parked (chat-store's showCancel, which this module
 *  can't import back). */
function isLive(state: ChatState): boolean {
  return state.turnState === "running" || state.turnState === "awaiting_approval";
}

function giveBackFiles(
  ctx: ChatEventContext,
  text: string,
  event: Refusal | null,
): void {
  const files = takeSentFiles(ctx.sendingFiles, text);
  if (files.length === 0 && event === null) return;
  ctx.state.refusedSend = {
    files,
    code: event?.code ?? "",
    message: event?.message ?? "",
  };
}

/** Chips for a user_turn from another window or a replay (CHAT-02). */
function turnChips(files: readonly TurnAttachment[] | null | undefined): AttachmentChip[] {
  return (files ?? []).map((f) =>
    f.document == null ? { name: f.name, size: f.size } : { name: f.name, size: f.size, document: f.document },
  );
}

export function applyChatEvent(ctx: ChatEventContext, event: DaemonEventUnion): void {
  const { state, wait } = ctx;
  switch (event.type) {
    case "user_turn": {
      if (event.session_id !== state.sessionId) return;
      // A turn starts only once the loop is free: no review is running.
      state.reviewRunning = false;
      hasBegun(state, event.turn_id);
      if (event.steer == null) {
        state.review = null;
        ctx.appAsk.clear();
      }
      // The daemon writes user_turn when the turn starts, and turn_complete
      // when it ends, so this is turn evidence (TD-1714) on the terms a delta
      // is. Without it a pane that attached before the first token (a phone
      // back from the background while the provider retried) read the
      // replay as "no turn": Finished, and a Send button (2026-10-22).
      if (state.turnState !== "awaiting_approval") state.turnState = "running";
      wait.begin();
      // The daemon took one of our sends: the composer it emptied is saved
      // now, not after the debounce (TD-5019).
      // CHAT-02: the text as typed, not the copy with a file's body in it.
      const shown = event.typed ?? event.content;
      const sentText = takeSentText(ctx.sending, shown);
      if (sentText !== null) {
        forgetSentFiles(ctx.sendingFiles, sentText);
        ctx.flushDraft();
      }
      // A Send now row waiting for this (TD-5112) leaves the queue strip; its
      // row lands below, where the model read it.
      const steered = sentText === null ? undefined : ctx.queue.settle(sentText);
      const meant = ctx.delivery.turnBegan(event.turn_id, shown, eventMs(event));
      const already = state.messages.find(
        (m) => m.role === "user" && m.turnId === event.turn_id,
      );
      if (already !== undefined) return;
      // Steered into the running turn: what the model said before it is
      // done, and the reply after it is a row of its own.
      if (event.steer != null) sealInFlightAssistant(state, clockOf(event));
      // A new turn, from this pane or another device: the cut one is no
      // longer the last, so its Continue goes (TD-5019).
      state.lastTurnError = null;
      state.lastTurnCard = null;
      // TD-5508: the row we sent with this id. What came while it was on its
      // way (the rest of an earlier turn) sits after it, so it moves to where
      // its turn begins.
      // An engine that names no ids has only the words to go by, and one that
      // never says when its replay ends has them for `turnBegan` to match.
      const byText = !ctx.delivery.knowsIds();
      const own = state.messages.findIndex(
        (m) =>
          unconfirmed(m) &&
          (m.sentId === event.turn_id ||
            (byText &&
              (m.sentId === meant?.id || (state.caughtUp && (m.text === shown || m.text === sentText))))),
      );
      const chips = steered === undefined ? turnChips(event.attachments) : toChips(steered.attachments);
      const told = { text: shown, at: eventMs(event), attachments: chips.length === 0 ? undefined : chips };
      if (own >= 0) {
        const [row] = state.messages.splice(own, 1);
        if (row.sentId !== event.turn_id) ctx.delivery.takenByWords(event.turn_id, told);
        row.turnId = event.turn_id;
        row.userIndex = nextUserIndex(state);
        state.messages.push(row);
        numberUnconfirmed(state);
        return;
      }
      const last = state.messages[state.messages.length - 1];
      if (
        last !== undefined &&
        last.role === "user" &&
        last.turnId === undefined &&
        last.restored !== true &&
        // Another window's message with the same words is not this row.
        !(last.sentId !== undefined && ctx.delivery.knowsIds()) &&
        (last.text === shown || (sentText !== null && last.text === sentText))
      ) {
        // A row an edit or a restore made has the engine's number already.
        if (unconfirmed(last)) {
          last.userIndex = nextUserIndex(state);
          ctx.delivery.takenByWords(event.turn_id, told);
        }
        last.turnId = event.turn_id;
        return;
      }
      const userIndex = nextUserIndex(state);
      // An engine from before 0.5.8 says neither what was typed nor which
      // files came with it, but has them, by name, in the words: ours reads
      // as it was sent. On a later one such a turn had no files.
      const files = meant?.files ?? [];
      const folded = files.length > 0 && files.every((f) => event.content.includes(f.name));
      const plain = byText && steered === undefined && event.typed == null && folded;
      if (plain) ctx.delivery.takenByWords(event.turn_id, told);
      state.messages.push({
        id: ctx.allocateId(),
        role: "user",
        ...told,
        // Our own steer reads as typed, with its chips, as an echo would.
        ...(steered !== undefined && { text: steered.text }),
        ...(plain && meant !== undefined && { text: meant.text, attachments: [...meant.files] }),
        complete: true,
        userIndex,
        siblingIndex: 0,
        siblingCount: 1,
        turnId: event.turn_id,
        ...(event.masked && shown.includes("[REDACTED]") && { masked: true }),
        ...(event.from_app && { fromApp: true }),
      });
      numberUnconfirmed(state);
      return;
    }
    case "queued_messages": {
      if (event.session_id !== state.sessionId) return;
      const held = applyHeldList(state, ctx.sending, event);
      for (const sent of held) ctx.queue.settle(sent);
      for (const row of [...state.held, ...state.following]) ctx.delivery.heldThere(row.id);
      // It waits for the person's Send now, so no turn is coming (TD-5508).
      if (held.length > 0 && state.following.length === 0 && !isLive(state)) wait.end();
      return;
    }
    case "user_message_accepted":
      // Of any chat: one that is not open can be owed a message too.
      ctx.delivery.confirmed(event.message_id);
      return;
    case "log_trimmed":
      // TD-5201: the replay starts past the chat's start. Never the New
      // chat screen for a chat that had messages.
      if (event.session_id === state.sessionId) noteTrimmed(state, ctx.allocateId, event.requested_from_seq);
      return;
    case "chat_recovered":
      if (event.session_id !== state.sessionId) return;
      state.messages.push({
        id: ctx.allocateId(),
        role: "notice",
        notice: "recovered",
        text: recoveredCopy(event),
        complete: true,
        at: eventMs(event),
      });
      return;
    case "conversation_history":
      if (event.session_id === state.sessionId) applyHistory(state, event, ctx.allocateId);
      return;
    case "history_part":
      if (event.session_id === state.sessionId) applyHistoryPart(state, event, ctx.allocateId);
      return;
    case "context_compacted":
      if (event.session_id !== state.sessionId) return;
      sealInFlightAssistant(state, clockOf(event));
      noteShortened(state, event, ctx.allocateId, eventMs(event));
      return;
    case "assistant_reasoning": {
      if (event.session_id !== state.sessionId) return;
      // Reasoning is a turn in flight on exactly the terms a content
      // delta is (TD-1714), and it is the only thing a reasoning model
      // sends for whole minutes — so it ends the first-token wait too.
      // Leaving that to content is what made a working local model
      // look hung and trip the 25s stall copy (TD-1901).
      state.turnState = "running";
      wait.end();
      if (event.for_app) {
        const row = currentAssistant(ctx, eventMs(event));
        markResponse(row, event.response_id);
        appendForApp(row, event.delta, clockOf(event));
        return;
      }
      const last = state.messages[state.messages.length - 1];
      if (last !== undefined && last.role === "assistant" && !last.complete) {
        const delta = afterForApp(last) ? `\n\n${event.delta}` : event.delta;
        markResponse(last, event.response_id);
        last.reasoning = (last.reasoning ?? "") + delta;
        last.reasoningStartedAt ??= clockOf(event);
        appendThinking(last, delta, clockOf(event));
      } else {
        state.messages.push({
          id: ctx.allocateId(),
          role: "assistant",
          text: "",
          complete: false,
          at: eventMs(event),
          parts: [],
        });
        // Marked while still empty, which is where its response began.
        const row = state.messages[state.messages.length - 1];
        markResponse(row, event.response_id);
        row.reasoning = event.delta;
        row.reasoningStartedAt = clockOf(event);
        appendThinking(row, event.delta, clockOf(event));
      }
      return;
    }
    case "assistant_model": {
      if (event.session_id !== state.sessionId) return;
      // JOURNEY1-10: who writes this response. A change of tier mid-chat is
      // the hand-over the person should see, in both routing modes.
      const author = {
        tier: event.tier,
        model: event.model,
        ...(event.continues ? { continues: true } : {}),
        ...(event.clean ? { clean: true } : {}),
      };
      state.authors[event.response_id] = author;
      if (event.corrects) {
        // TD-5607: said once more, right before the text that takes the place of the report.
        const row = currentAssistant(ctx, eventMs(event));
        markResponse(row, event.response_id);
        row.standsFrom = row.text.length;
        pushPart(row, { kind: "moved", line: CORRECTED }, clockOf(event));
        return;
      }
      if (state.lastTier !== null && state.lastTier !== event.tier) {
        // A hand-over mid-turn: the reply so far is the other tier's and
        // is done, or it would stay open under the notice (TD-5393 review).
        sealInFlightAssistant(state, clockOf(event));
        state.messages.push({
          id: ctx.allocateId(),
          role: "notice",
          notice: "handover",
          text: `Now on ${tierLabel(event.tier)} · ${event.model}`,
          complete: true,
          at: eventMs(event),
        });
      }
      state.lastTier = event.tier;
      return;
    }
    case "assistant_delta": {
      if (event.session_id !== state.sessionId) return;
      // A delta is proof a turn is in flight (TD-1714) — the only honest
      // source of "running" the wire gives us. Replayed deltas converge
      // back through the replayed turn_complete that follows them.
      state.turnState = "running";
      // First token recovers a stalled wait: the model was slow, not gone.
      wait.end();
      const shown = ctx.appAsk.pass(event.response_id, event.delta);
      if (shown === "") return;
      const last = state.messages[state.messages.length - 1];
      if (last !== undefined && last.role === "assistant" && !last.complete) {
        // Append in place: the message object keeps its identity so the
        // keyed list never re-mounts the row while streaming.
        afterForApp(last);
        markResponse(last, event.response_id);
        authorFrom(state, last, event.response_id);
        beginResponse(state, last, event.response_id);
        appendText(last, shown, clockOf(event));
        // The first content token seals the thinking phase: stamp the
        // elapsed once, so the disclosure can stop counting (TD-1902).
        if (last.reasoningStartedAt !== undefined && last.reasoningMs === undefined) {
          last.reasoningMs = clockOf(event) - last.reasoningStartedAt;
        }
      } else {
        state.messages.push({
          id: ctx.allocateId(),
          role: "assistant",
          text: "",
          complete: false,
          at: eventMs(event),
          parts: [],
        });
        // Marked while still empty, which is where its response began.
        const row = state.messages[state.messages.length - 1];
        markResponse(row, event.response_id);
        authorFrom(state, row, event.response_id);
        appendText(row, shown, clockOf(event));
      }
      return;
    }
    case "assistant_retract": {
      if (event.session_id !== state.sessionId) return;
      // The provider went quiet partway through this response (TD-5159), or
      // it spent the output limit thinking (TD-5233): its text and thinking
      // come off the row, and the daemon is asking again. Until the retry's
      // first token the Working line says so, in the reason's words.
      withdrawResponse(state.messages, event.response_id);
      ctx.appAsk.drop(event.response_id);
      state.turnState = "running";
      // A line that was only for the app goes for good: the reply before it stands.
      if (wasForApp(event.reason)) return;
      wait.begin(event.reason);
      return;
    }
    case "replay_done": {
      // The attach's replay is over; what follows is live (TD-5411).
      if (event.session_id !== state.sessionId) return;
      state.caughtUp = true;
      ctx.delivery.caughtUp(event.message_ids === true);
      return;
    }
    case "turn_complete": {
      if (event.session_id !== state.sessionId) return;
      showHeld(ctx, event);
      ctx.appAsk.clear();
      // A line on the reply, never a row of its own for a turn that said nothing.
      const reply = state.messages[state.messages.length - 1];
      if (event.not_loaded && reply?.role === "assistant" && !reply.complete) {
        pushPart(reply, { kind: "not_loaded", files: event.not_loaded }, clockOf(event));
      }
      const ending = endingFromEvent(event);
      if (ending !== null) {
        const row = currentAssistant(ctx, eventMs(event));
        pushPart(row, { kind: "ending", ending }, clockOf(event));
      }
      sealInFlightAssistant(state, clockOf(event));
      state.lastTurnCard = ending?.card ?? null;
      state.review = null;
      state.firstVersion = null;
      wait.end();
      // The turn is provably over; the session itself stays alive.
      state.turnState = null;
      // Daemon-measured seconds — the duration line reports what the wire
      // said; the client never clocks turns itself (AGENTS §6).
      state.lastTurnDuration = event.duration;
      state.lastTurnError = event.error_code ?? null;
      noteFailure(state, event);
      ctx.forks.saveActive(state);
      // The loop is free: the queue's head becomes the next turn (TD-1704).
      // Only here, never on a terminal session_state — the daemon refuses
      // sends to a dead session, so flushing into one would void the text.
      // Not after a turn a restart cut off either (TD-5018): the rows were
      // queued behind a reply that never came, and sending one would answer
      // for the user. They wait for Continue or a send of their own.
      if (event.error_code === "interrupted_by_restart") return;
      // Nor when the loop died (TD-5507): the chat's failed state is the next
      // event, and it takes no more messages.
      if (event.error_code === "loop_crashed") return;
      if (!ctx.drainsAt(event.seq)) return;
      ctx.queue.flushHead();
      // A Send now that no tool batch took (TD-5112) is the daemon's next
      // turn: its first-token clock starts now, as a send's does. Whether a
      // turn runs is still the daemon's to say (AGENTS §6), so a refusal
      // that crossed this event cannot leave the window holding one.
      if (ctx.queue.hasWaiting()) wait.begin();
      return;
    }
    case "turn_retried": {
      // TD-5530: the failed turn runs again on the conversation as it is, so
      // its card goes and nothing is added.
      if (event.session_id !== state.sessionId) return;
      clearFailure(state.messages);
      state.lastTurnError = null;
      state.turnState = "running";
      wait.begin();
      return;
    }
    case "turn_resumed": {
      // TD-5587: TST Desk stopped in the middle of this turn and goes on with it. The
      // reply it was writing is this turn's still, also when the stop closed the row.
      if (event.session_id !== state.sessionId) return;
      const reply = state.messages[state.messages.length - 1];
      if (reply?.role === "assistant") reply.complete = false;
      const row = currentAssistant(ctx, eventMs(event));
      if (row.parts?.[row.parts.length - 1]?.kind !== "resumed") {
        pushPart(row, { kind: "resumed" }, clockOf(event));
      }
      state.lastTurnError = null;
      state.turnState = "running";
      if (runningCall(state.messages) === undefined) wait.begin();
      return;
    }
    case "provider_retry": {
      if (event.session_id !== state.sessionId) return;
      if (event.waiting) {
        // The turn is alive for as long as it waits, also for a pane that
        // reads this from the log after a reload.
        if (state.turnState !== "awaiting_approval") state.turnState = "running";
        wait.forServer(event.waiting);
        return;
      }
      wait.again(event.attempt, event.of);
      return;
    }
    case "turn_wait": {
      if (event.session_id !== state.sessionId) return;
      // Null also when a turn that did not wait hears of a command that ended.
      if (event.waiting) {
        if (state.turnState !== "awaiting_approval") state.turnState = "running";
        wait.forAgent(event.waiting);
        if (ctx.drainsAt(event.seq)) ctx.queue.sendAll();
      } else if (state.agentWait !== null) wait.forAgent(null);
      return;
    }
    case "session_state": {
      if (event.session_id !== state.sessionId) return;
      if (event.state === "running") {
        // TD-1714: "running" reports the session loop is alive — emitted
        // once at open and replayed on every attach — not that a turn is
        // in flight. It may corroborate existing turn evidence (an
        // approval just resolved, deltas are streaming, our send awaits
        // its first token) but must never fabricate a turn or a wait by
        // itself, and it must never cut a wait our send started.
        const last = state.messages[state.messages.length - 1];
        const turnLive =
          state.awaitingFirstToken ||
          state.serverWait !== null ||
          state.agentWait !== null ||
          state.turnState === "awaiting_approval" ||
          (last !== undefined && last.role === "assistant" && !last.complete);
        state.turnState = turnLive ? "running" : null;
      } else if (state.serverWait !== null && event.reason === ENGINE_STOPPED) {
        // The turn goes on waiting when the engine is back, so the card stays
        // and what comes then is still this reply. One that cannot go on gets
        // its turn_complete. So does a Send now that waits: see below.
        return;
      } else {
        state.turnState = event.state;
        wait.end();
        // The engine pauses no stuck turn while a message waits there, so the
        // first one that waits here goes in too.
        if (event.stuck === true && ctx.drainsAt(event.seq)) ctx.queue.flushHead();
      }
      if (isTerminal(event.state)) {
        sealInFlightAssistant(state, clockOf(event));
        // A Send now still waiting (TD-5112) will never run now. One that the
        // engine had when it stopped will: its next start lists it, or tells
        // its turn, and an ordinary row here would be sent once more (TD-5587).
        if (event.reason !== ENGINE_STOPPED) {
          ctx.queue.release();
          state.following = [];
        }
      }
      return;
    }
    case "session_list": {
      const { hold } = ctx;
      // A helper's server answered: its words stay out of this chat, so the
      // list is what says it. Only from yes to no, so a list from before the
      // wait takes nothing away.
      const waits = (list: readonly SessionSummary[]) =>
        list.find((s) => s.session_id === state.sessionId)?.waiting_for_server;
      if (state.serverWait !== null && waits(hold.lastList) && waits(event.sessions) === false) {
        wait.end();
      }
      hold.lastList = event.sessions;
      if (hold.sessionId !== null && event.sessions.some((s) => s.session_id === hold.sessionId)) {
        hold.sessionId = null;
      }
      rebindFrom(ctx, event.sessions);
      const bound = event.sessions.find((s) => s.session_id === state.sessionId);
      if (bound !== undefined) hold.boundArchived = bound.archived;
      return;
    }
    case "machine_list": {
      // A held session whose computer was just removed will never be listed:
      // let go now, since the list that dropped its rows may already be in.
      const { hold } = ctx;
      const mch = machineOf(hold.sessionId);
      if (mch === null || event.machines.some((m) => m.id === mch)) return;
      hold.sessionId = null;
      rebindFrom(ctx, hold.lastList);
      return;
    }
    case "error": {
      // The daemon refused a send to a dead session (TD-1711), or held it
      // while it drains for a restart (TD-5023): the turn will never start,
      // so drop the waiting shimmer immediately — the toast (notifications,
      // TD-1008) carries the actionable copy.
      if (event.in_reply_to === "send_queued" || event.in_reply_to === "remove_queued") {
        // A held row's verb was refused (TD-5155): the row stays held, and
        // no composer text is involved. The toast says why.
        if (event.session_id != null && event.session_id !== state.sessionId) return;
        clearHeldPending(state);
        if (event.in_reply_to === "send_queued") wait.end();
        return;
      }
      if (event.in_reply_to === "load_history") {
        if (event.session_id === state.sessionId) clearLoading(state);
        return;
      }
      // A refused Try again (TD-5530) sent no message to give back; the
      // toast says why, and the card stays.
      if (event.in_reply_to === "retry_turn") return;
      if (event.in_reply_to === "fork_from") {
        // An Edit or Retry was refused (TD-5158): a summarized message, a
        // turn still running, a drain. The editor has closed, so the text
        // goes to the composer, and the snapshot the send took is dropped.
        if (event.session_id != null && event.session_id !== state.sessionId) return;
        wait.end();
        const fork = ctx.forks.takeRefusedFork();
        if (fork === null) return;
        dropSent(ctx.sending, fork.text);
        prependDraft(state, fork.text);
        return;
      }
      // TD-5508: the refusal names its message. One of a chat that is not
      // open is kept for that chat; two sends on their way are told apart.
      if (
        event.message_id != null &&
        !ctx.delivery.refusedHere(event.message_id, event.code, event.message)
      ) {
        return;
      }
      if (
        event.code !== "session_not_running" &&
        event.code !== "daemon_draining" &&
        event.code !== "message_not_saved"
      ) {
        if (refusesSend(event) && (event.session_id == null || event.session_id === state.sessionId)) {
          if (!giveBackWaiting(ctx, event)) giveBackSend(ctx, event);
        }
        return;
      }
      if (event.session_id != null && event.session_id !== state.sessionId) return;
      wait.end();
      const refused = takeRefused(ctx, event);
      // A refused Send now (TD-5112) leaves the strip, and its text goes back
      // to the composer like any refused send's. It has no echo row to keep
      // it visible, so a dead session gives it back too.
      const steer = refused !== null && ctx.queue.settle(refused) !== undefined;
      if (event.code === "session_not_running") {
        sealInFlightAssistant(state, clockOf(event));
        if (steer && refused !== null) prependDraft(state, refused);
        return;
      }
      // A drain holds new turns while running ones finish, so a reply may
      // still be streaming here: it is not sealed. The text goes back to
      // the composer to send again once the restart is done (TD-5019), or
      // once the data folder is writable again (TD-5158).
      if (refused !== null) returnToDraft(state, refused);
      return;
    }
    case "tool_call": {
      if (event.session_id !== state.sessionId) return;
      // A child's call relayed onto the log (TD-5423) is Activity's, nested
      // under its delegate row; the chat shows the delegate call alone.
      if (event.worker_id) return;
      // A tool call is a turn in flight, same as a delta (TD-1902).
      state.turnState = "running";
      wait.end();
      showHeld(ctx, event);
      const row = currentAssistant(ctx, eventMs(event));
      if (row.tools?.some((t) => t.toolCallId === event.tool_call_id)) return;
      const block = appendTool(
        row,
        {
          toolCallId: event.tool_call_id,
          name: event.name,
          arguments: event.arguments,
          decisionClass: event.decision_class,
        },
        clockOf(event),
      );
      // Files that reached the pane before their call land now.
      const early = ctx.earlyFiles.get(event.tool_call_id);
      if (early !== undefined) {
        ctx.earlyFiles.delete(event.tool_call_id);
        for (const ref of early) {
          if (ref.sessionId === state.sessionId) addFile(block, ref);
        }
      }
      return;
    }
    case "conversation_reset": {
      if (event.session_id !== state.sessionId) return;
      if (!ctx.forks.applyReset(state, event)) return;
      wait.end();
      return;
    }
    case "tool_result": {
      if (event.session_id !== state.sessionId) return;
      if (event.worker_id) return;
      const helped = state.serverWait !== null && runningCall(state.messages) !== undefined;
      for (const block of findToolCopies(state, event.tool_call_id)) {
        block.status = event.status;
        block.output = event.output;
        block.errorCode = event.error_code ?? null;
        block.waitsFor = event.waits_for ?? null;
        if (event.masked) block.masked = true;
        if (event.transcript !== undefined && event.transcript.length > 0) {
          block.transcript = event.transcript;
        }
      }
      // It was a helper that waited, and the last one is back.
      if (helped && runningCall(state.messages) === undefined) wait.end();
      return;
    }
    case "artifact_ready": {
      // A file the agent sent lands on the send_file call that sent it
      // (TD-5144). A TD-3201 artifact is the Artifacts pane's alone.
      if (event.session_id !== state.sessionId) return;
      const ref = sentFileFromEvent(event, state.sessionId);
      if (ref === null || !event.tool_call_id) return;
      const copies = findToolCopies(state, event.tool_call_id);
      // No call yet: hold the file for it. If the call was trimmed from the
      // log it never comes, and the Artifacts pane still lists the file.
      if (copies.length === 0) {
        holdEarlyFile(ctx, event.tool_call_id, ref);
        return;
      }
      for (const block of copies) addFile(block, ref);
      return;
    }
    case "stop_check": {
      // TD-5124: the done-check lands on the reply it judged. A retry's
      // feedback went to the model only; the next reply streams after it.
      if (event.session_id !== state.sessionId) return;
      const row = currentAssistant(ctx, eventMs(event));
      pushPart(row, { kind: "check", check: checkFromEvent(event) }, clockOf(event));
      return;
    }
    case "todo_loop": {
      // TD-5459: the todo loop's step lands on the reply it followed. Its
      // note to the model is never a chat bubble.
      if (event.session_id !== state.sessionId) return;
      if (asksTheAgent(event.kind)) ctx.appAsk.asked();
      if (isSilent(event.kind)) return;
      const row = currentAssistant(ctx, eventMs(event));
      pushPart(row, { kind: "todo", todo: todoFromEvent(event) }, clockOf(event));
      if (event.result?.length) state.firstVersion = row.id;
      if (event.kind === "review_started") {
        state.review = { round: event.round, limit: event.round_limit ?? 0 };
      } else if (event.kind.startsWith("review_")) {
        state.review = null;
      }
      return;
    }
    case "goal_check": {
      // TD-5466: the agent's answer about a step or an item, on the reply.
      if (event.session_id !== state.sessionId) return;
      const row = currentAssistant(ctx, eventMs(event));
      const clean = state.authors[row.responseMark?.id ?? ""]?.clean === true;
      pushPart(row, { kind: "goal", goal: goalFromEvent(event), ...(clean && { clean }) }, clockOf(event));
      return;
    }
    case "model_fallback": {
      // The account behind the model is empty: the chat says so where the
      // backup goes on. A move for any other reason stays on the timeline.
      const line = accountEmptyLine(event);
      if (line === null || event.session_id !== state.sessionId) return;
      const row = currentAssistant(ctx, eventMs(event));
      const said = row.parts?.some((part) => part.kind === "moved" && part.line === line);
      if (!said) pushPart(row, { kind: "moved", line }, clockOf(event));
      return;
    }
    case "steering_written": {
      // TD-5579: a skill or memory file the agent wrote loads in later chats.
      if (event.session_id !== state.sessionId) return;
      const written = {
        sessionId: event.session_id,
        folder: event.workspace_path,
        files: event.files.map((file) => file.path),
        more: event.more ?? 0,
      };
      pushPart(currentAssistant(ctx, eventMs(event)), { kind: "steers", written }, clockOf(event));
      return;
    }
    case "files_restored":
      if (event.session_id === state.sessionId) addRestored(state.messages, event, ctx.allocateId(), eventMs(event));
      return;
    case "checkpoint_notice":
      if (event.session_id === state.sessionId && staysInChat(event)) {
        pushPart(currentAssistant(ctx, eventMs(event)), { kind: "moved", line: event.message }, clockOf(event));
      }
      return;
    case "verify_started":
      // The review holds the loop after turn_complete; Stop reaches it
      // (TD-5151), so the composer offers Stop until its result (TD-5158).
      if (event.session_id === state.sessionId) state.reviewRunning = true;
      return;
    case "verify_result":
      // Timeline only (TD-4204). Never a second assistant bubble. A
      // pending one is an ask-mode card: nothing runs until Run.
      if (event.session_id === state.sessionId && event.pending !== true) {
        state.reviewRunning = false;
      }
      return;
    default:
      // Cost, approvals, and the rest stay the activity timeline's
      // domain (TD-1005/TD-1007).
      return;
  }
}
