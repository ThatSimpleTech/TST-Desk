// Chat pane session logic (TD-1004).
//
// Pure and rune-free so it is unit-testable in the node vitest environment;
// the reactive shell that components consume lives in chat-store.svelte.ts.
//
// The store follows one session at a time, chosen from the daemon's
// session_list — the UI never invents a session id (AGENTS §6). Which one it
// follows, and what changing it costs, live in session-binding.ts. Attaching
// replays the session's event log, so full conversation history rebuilds
// through the same reducer as live events: there is no separate history path.

import type { NewAttachment } from "./attachments";
import { isBridged } from "./bridged-id";
import { createDelivery } from "./chat-delivery";
import type { ChatMessage, ReplyAuthor } from "./chat-message";
import type { ReviewRound } from "./work-status";
import { applyChatEvent, type BindHold } from "./chat-events";
import { createBranchSnaps } from "./chat-fork";
import { clearHeldPending, type HeldMessage } from "./chat-held";
import { clearLoading } from "./chat-history";
import { createMessageQueue, type QueuedMessage, type SendMode } from "./chat-queue";
import { appendWords, createDraftStore, noteSent, type DraftStore } from "./draft-store";
import type { SentFiles } from "./sent-files-held";
import { createFirstTokenWait } from "./first-token-wait";
import { createAppAsk } from "./app-ask";
import { createMessageOutbox, type MessageOutbox } from "./message-outbox";
import { resetDisclosures } from "./reasoning-disclosure.svelte.js";
import { applyBind, isTerminal } from "./session-binding";
import type { SentFileRef } from "./sent-files";
import type {
  ClientMessageUnion,
  DaemonEventUnion,
  ProviderWait,
  TurnWaitsFor,
  SessionState,
  SessionSummary,
  SetPlan,
  TurnCard,
  UserMessage,
} from "./protocol";

export type { ChatMessage, ChatPart, ThinkingPart, ToolBlock } from "./chat-message";

export interface ChatState {
  sessionId: string | null;
  /** Who writes each response, by response id (JOURNEY1-10). */
  authors: Record<string, ReplyAuthor>;
  /** The tier of the last response: a change shows a hand-over line. */
  lastTier: ReplyAuthor["tier"] | null;
  turnState: SessionState["state"] | null;
  messages: ChatMessage[];
  /** Messages typed while a turn was live (TD-1704), drained one per turn
   *  end so the tail stays editable. See chat-queue.ts for why they wait
   *  here instead of going straight to the daemon's own queue. */
  queued: QueuedMessage[];
  /** Messages a restart left held (TD-5155): the daemon's latest
   *  `queued_messages` list. They wait for Send or Remove; see chat-held.ts. */
  held: HeldMessage[];
  /** What follows the turn that goes on after a restart, from the same list
   *  (TD-5587): each begins by itself, and Remove takes it out before. */
  following: HeldMessage[];
  /** Set between a user send and the first assistant_delta — the "Working…"
   *  shimmer's window (TD-1607). Only a local send arms it (TD-1714): the
   *  daemon's "running" means the session loop is alive, not that a turn is
   *  in flight, so binding must never fabricate a wait from it. */
  awaitingFirstToken: boolean;
  /** First-token watchdog tripped (TD-1713): 25s without a delta or a
   *  terminal turn event. The Working shimmer swaps to honest "no response
   *  yet" copy until the first delta recovers it. */
  turnStalled: boolean;
  /** Epoch ms when the current first-token wait began — the basis of the
   *  Working line's elapsed counter (TD-1713). Null when not waiting. */
  awaitingSince: number | null;
  /** The current first-token wait is for a reply the daemon withdrew after
   *  the provider went quiet, and is asking for again (TD-5159). */
  retryingReply: boolean;
  /** The withdrawn reply's `assistant_retract` reason while retrying, else
   *  null: the Working line words a retry by it (TD-5233). */
  retryReason: string | null;
  /** A failed model call is tried again after a wait (TD-5530). */
  tryingAgain: { attempt: number; of: number } | null;
  /** The turn waits for its model server and goes on by itself. */
  serverWait: ProviderWait | null;
  /** What the agent waits for before it goes on, for the pane's card (TD-5602). */
  agentWait: TurnWaitsFor | null;
  /** Seconds the last turn took, as measured by the daemon on turn_complete.
   *  The UI never times turns itself (AGENTS §6). Cleared on the next send. */
  lastTurnDuration: number | null;
  /** The last turn_complete's error_code, cleared with lastTurnDuration and
   *  when another turn starts. "interrupted_by_restart" is a turn the daemon
   *  sealed after a restart cut it off, and the pane offers Continue for it
   *  (TD-5019). */
  lastTurnError: string | null;
  /** The card of that turn's end (TD-5607), or null for a turn that has none.
   *  Cleared with lastTurnError. */
  lastTurnCard: TurnCard | null;
  /** The daemon's replay_done for this chat has come since it was bound: what
   *  arrives now is live, not the log replayed (TD-5411). */
  caughtUp: boolean;
  /** The composer's text. Here rather than in the pane so each session keeps
   *  its own and a send the daemon refuses can come back to it (TD-5019). */
  draft: string;
  /** COMPOSER-04: a send the daemon refused, given back to the composer:
   *  its files and the reason, shown under the composer. The composer takes
   *  it and sets this back to null. */
  refusedSend: RefusedSend | null;
  /** TD-5508: a message of this chat went out and the daemon has not said it
   *  has it. Nothing is working on it, so the pane must not say so. */
  undelivered: boolean;
  /** An after-write review is running (TD-5158): `verify_started` with no
   *  `verify_result` yet. It runs after turn_complete, so the turn state
   *  says idle, but it holds the loop and Stop ends it (TD-5151). */
  reviewRunning: boolean;
  /** The review round the turn is in (TD-5522), from the todo loop's own
   *  events: set when a round starts, null once the review or the turn ends. */
  review: ReviewRound | null;
  /** The reply with "A first version is ready" (TD-5601), until its turn ends. */
  firstVersion: string | null;
  /** User turns before the replay's first one, when the log no longer
   *  reaches the chat's start (TD-5201): the daemon numbers turns from the
   *  session's start, and Edit and Retry fork by that number. Null when the
   *  daemon could not line its history up: no row gets a number then. */
  userTurnBase: number | null;
}

export interface RefusedSend {
  files: NewAttachment[];
  code: string;
  message: string;
}

export interface ChatDeps {
  send(msg: ClientMessageUnion): boolean;
  /** Send an unconfirmed message again (TD-5508), without attaching its
   *  chat. Defaults to `send`. */
  resend?(msg: UserMessage | SetPlan): boolean;
  /** The daemon said it confirms message ids (TD-5508). Defaults to no. */
  engineKnowsIds?(): boolean;
  /** Messages sent and not confirmed (TD-5508). Defaults to this window's
   *  storage. */
  outbox?: MessageOutbox;
  attach(sessionId: string): void;
  detach(sessionId: string): void;
  /** The pane now shows this session, or nothing (TD-1009). Views that scope
   *  to one session rebuild here, from the replay `attach` then fetches.
   *  Optional: a pane with no activity lane alongside it is still a pane. */
  onBind?(sessionId: string | null): void;
  /** The pane bound this listed session by itself, not from a click
   *  (TD-5201): the newest live one, a window's own, or the next one after
   *  the bound chat was archived. What follows a click is the clicker's to
   *  focus; this is how the title bar and task strip follow the rest. */
  onAutoBind?(session: SessionSummary): void;
  /** Where drafts outlive the window (TD-5019). Defaults to localStorage. */
  drafts?: DraftStore;
}

export interface ChatStore {
  state: ChatState;
  applyEvent(event: DaemonEventUnion): void;
  /** A chat's held replay is about to be handed on, or was (TD-5511). */
  heldReplay(sessionId: string, stage: "start" | "end"): void;
  /** Send, or queue while a turn holds the loop. Attachments ride along
   *  either way; the daemon vets them and refuses the whole message if any
   *  one fails its caps or its text test (TD-1709). `plan` says the text
   *  was given with `/plan`, whose switch the caller sent first (TD-5508). */
  sendUserMessage(text: string, attachments?: readonly NewAttachment[], plan?: boolean): boolean;
  retryLastUserMessage(): boolean;
  /** Pick up a turn a restart cut off (TD-5019): an ordinary "Continue"
   *  message the user clicked, through the same path as any other send. */
  continueTurn(): boolean;
  /** What a chat waited for is finished, as the person said on its card
   *  (TD-5602): the engine reads it as "Continue", and the chat shows it. */
  sayFinished(): boolean;
  /** The draft or the queue changed: save them once typing settles. */
  keepDraft(): void;
  /** Words that came late, such as dictated ones, for the chat they were
   *  spoken in, in view or not (TD-5552). */
  addToDraft(sessionId: string, words: string): void;
  /** Replace a past user turn and fork from there (TD-1708). */
  forkFrom(userIndex: number, content: string): boolean;
  /** Switch to another sibling at a forked user turn (TD-1708). */
  setBranch(userIndex: number, siblingIndex: number): boolean;
  /** Compact now (TD-5109): everything before the latest user turn, or
   *  from `userIndex` on. Refused locally while a turn is live; the daemon
   *  refuses too and says why. */
  compactContext(guidance?: string, userIndex?: number): boolean;
  cancelTurn(): boolean;
  /** Take the first version as it is (TD-5601): a Stop whose end shows the result. */
  goodEnough(): boolean;
  /** Ask the model server again now rather than at the next try. */
  tryServerNow(): boolean;
  /** End the wait the agent is in; the command it waits for runs on (TD-5602). */
  goOnNow(): boolean;
  /** Attach the pane to a session chosen in the rail (TD-1701): detach the
   *  current one, clear the pane, attach — the replay rebuilds history
   *  through the same reducer as live events. No-op for the attached id. */
  selectSession(sessionId: string, turnState: SessionState["state"] | null): void;
  /** The window came back from suspension (TD-1716): re-decide the
   *  first-token wait from the wall clock instead of trusting a timer that
   *  was frozen through it. */
  resume(): void;
  /** The socket handshook again. The daemon may have restarted, and a
   *  restarted hub lists no other computer's rows until its links report,
   *  so a followed remote session is held until a list names it (TD-5015). */
  reconnected(): void;
  /** Another window changed the stored unconfirmed messages (TD-5508). */
  outboxChanged(): void;
  refreshSessions(): boolean;
  /** Hand one queued row to the daemon now, ahead of the rows before it
   *  (TD-1704) — the steer. It leaves the local queue either way. */
  sendQueuedNow(id: string): boolean;
  /** Replace a queued row's text in place, keeping its id and position. */
  editQueuedMessage(id: string, text: string): void;
  /** Drop a queued row without ever sending it. */
  removeQueuedMessage(id: string): void;
  /** Ask the daemon to send a held message (TD-5155). The row stays until
   *  the daemon's next list drops it. */
  sendHeldMessage(id: string): boolean;
  /** Ask the daemon to drop a held message unsent (TD-5155). */
  removeHeldMessage(id: string): boolean;
  /** Ask for what this row leaves out (TD-5597): the messages before it, or
   *  its whole text. `then` runs once it is there. */
  loadPart(id: string, then?: () => void): boolean;
  dispose(): void;
}

export function createChatState(): ChatState {
  return {
    sessionId: null,
    authors: {},
    lastTier: null,
    turnState: null,
    messages: [],
    queued: [],
    held: [],
    following: [],
    awaitingFirstToken: false,
    turnStalled: false,
    awaitingSince: null,
    retryingReply: false,
    retryReason: null,
    tryingAgain: null,
    serverWait: null,
    agentWait: null,
    lastTurnDuration: null,
    lastTurnError: null,
    lastTurnCard: null,
    caughtUp: false,
    draft: "",
    refusedSend: null,
    undelivered: false,
    reviewRunning: false,
    review: null,
    firstVersion: null,
    userTurnBase: 0,
  };
}

/** Enter submits, Shift+Enter newlines — the composer's only key rule. */
export function shouldSubmit(key: string, shiftKey: boolean): boolean {
  return key === "Enter" && !shiftKey;
}

/** A turn is live while running or parked awaiting approval (superset of the
 *  criterion's "running": awaiting_approval is still an in-flight turn). */
export function showCancel(turnState: SessionState["state"] | null): boolean {
  return turnState === "running" || turnState === "awaiting_approval";
}

/** The composer sends only when a session is bound and the socket is live,
 *  and, for another computer's session, while that computer is connected
 *  (TD-5015; `machineUp` is always true for this computer's own). */
export function canSend(sessionId: string | null, wsState: string, machineUp: boolean = true): boolean {
  return sessionId !== null && wsState === "connected" && machineUp;
}

/** Turn-duration line (TD-1607). The wording lives in `duration.ts` so the
 *  reasoning disclosure can share it without importing this module back
 *  (TD-1902); re-exported under the old name so existing callers are
 *  untouched. */
export { formatDuration as formatTurnDuration } from "./duration";

/** The wait owns the threshold (first-token-wait.ts); the store re-exports it
 *  so the Working line's threshold and the state it describes stay one import
 *  apart for everyone who reads them together. */
export { STALL_TIMEOUT_MS } from "./first-token-wait";

export function createChatStore(deps: ChatDeps, state: ChatState = createChatState()): ChatStore {
  let nextId = 0;

  // The "Working…" wait and its watchdog (TD-1713/TD-1716). The store says
  // when a wait starts and stops, from turn evidence; the wait itself decides
  // what one in progress is worth.
  const wait = createFirstTokenWait(state);
  const drafts = deps.drafts ?? createDraftStore();
  // Texts on their way to the daemon, until it starts or refuses each one.
  const sending: string[] = [];
  // The files of each send on its way, newest last (COMPOSER-04), so a
  // refused send gives them back. Bounded like `sending`.
  const sendingFiles: SentFiles[] = [];
  function allocateId(): string {
    nextId += 1;
    return `m${nextId}`;
  }
  // TD-5508: what the daemon has not confirmed, and sending it again.
  const delivery = createDelivery({
    state,
    outbox: deps.outbox ?? createMessageOutbox(),
    wait,
    queue: () => queue,
    sending,
    sendingFiles,
    allocateId,
    turnLive: () => showCancel(state.turnState),
    send: (message) => deps.send(message),
    resend: (message) => (deps.resend ?? deps.send)(message),
    engineKnowsIds: () => deps.engineKnowsIds?.() ?? false,
  });
  // COMPOSER-05: each chat's queued rows while another chat is on screen,
  // with the last seq this window saw for it. Only a turn_complete newer
  // than that drains them, so a replayed old turn never sends one.
  const parked = new Map<string, { rows: QueuedMessage[]; seq: number }>();
  let lastSeq = -1;
  let drainFloor = -1;
  // TD-5511: while a held replay is handed on, the end or the pause of a turn
  // in it says nothing of the queue; whether the turn is live after it does.
  let replaying = false;
  let freed = false;
  /** What waits for a part of the chat that was asked for, by its key (TD-5597). */
  const onLoaded = new Map<string, () => void>();

  /** Write the bound session's waiting draft save now, not after the debounce. */
  function flushDraft(): void {
    if (state.sessionId !== null) drafts.flush(state.sessionId);
  }

  // Closure-level so retryLastUserMessage can call it without `this` —
  // the reactive shell re-exports these methods detached.
  /** `mode` is the queue's (TD-1704, TD-5112). A `steer` asks the daemon to
   *  hand the message to the running turn at its next tool-batch boundary:
   *  the first-token clock is left alone and no echo row is added, because
   *  its user_turn places it in the transcript there, and the queue row shows
   *  it waiting until then. A `behind` send is echoed but leaves the clock
   *  alone too: a turn is already streaming. */
  function sendUserMessageToWire(
    text: string,
    mode: SendMode = "turn",
    attachments: readonly NewAttachment[] = [],
    plan = false,
  ): boolean {
    const content = text.trim();
    // TD-1709: attachments alone are a message. Empty-and-empty is not.
    if (state.sessionId === null || (content === "" && attachments.length === 0)) return false;
    if (!delivery.send(content, mode, attachments, plan)) return false;
    if (mode !== "turn") return true;
    // A fresh send restarts the wait and its watchdog even atop one already
    // in flight — the honest clock is from the latest send.
    wait.end();
    wait.begin();
    state.lastTurnDuration = null;
    state.lastTurnError = null;
    state.lastTurnCard = null;
    return true;
  }

  const queue = createMessageQueue(state, sendUserMessageToWire, () =>
    showCancel(state.turnState),
  );

  /** One verb on one held row. Marked pending until the daemon's next list,
   *  so a second click cannot ask twice. */
  function actOnHeld(type: "send_queued" | "remove_queued", id: string): boolean {
    const rows = type === "send_queued" ? state.held : [...state.held, ...state.following];
    const row = rows.find((r) => r.id === id);
    if (state.sessionId === null || row === undefined || row.pending) return false;
    const sent = deps.send({ type, session_id: state.sessionId, queued_id: id });
    if (!sent) return false;
    row.pending = true;
    if (type === "send_queued" && !showCancel(state.turnState)) {
      // It starts a turn now, like a send from the composer (TD-1714).
      wait.end();
      wait.begin();
      state.lastTurnDuration = null;
      state.lastTurnError = null;
      state.lastTurnCard = null;
    }
    return true;
  }

  function loadPart(id: string, then?: () => void): boolean {
    const row = state.messages.find((m) => m.id === id);
    if (state.sessionId === null || row?.part === undefined) return false;
    if (row.loading !== true) {
      if (!deps.send({ type: "load_history", session_id: state.sessionId, part: row.part })) return false;
      row.loading = true;
    }
    if (then !== undefined) onLoaded.set(row.part, then);
    return true;
  }

  /** Queue or send, depending on whether a turn owns the loop (TD-1704). */
  function sendUserMessage(
    text: string,
    attachments: readonly NewAttachment[] = [],
    plan = false,
  ): boolean {
    const content = text.trim();
    if (state.sessionId === null || (content === "" && attachments.length === 0)) return false;
    const live = showCancel(state.turnState);
    // Rows typed before it go first, unless the session is over and takes none.
    const over = state.turnState !== null && isTerminal(state.turnState);
    if (!live && (over || state.queued.length === 0)) return sendUserMessageToWire(content, "turn", attachments, plan);
    queue.add(content, attachments);
    // A turn that waits, for its model server or for what the agent waits for, may do
    // so for hours, and what the person writes meanwhile is what ends the wait. Not
    // sent, it stays queued.
    if (state.serverWait !== null || state.agentWait !== null) queue.sendAll();
    else if (!live) queue.flushHead();
    return true;
  }

  const forks = createBranchSnaps();
  const hold: BindHold = { sessionId: null, lastList: [], boundArchived: false };
  // Sent files that arrived before their call (chat-events.ts). They belong
  // to the bound session, so a bind lets them go with its rows.
  const earlyFiles = new Map<string, SentFileRef[]>();
  const appAsk = createAppAsk();

  function switchSession(sessionId: string | null, turnState: SessionState["state"] | null): void {
    const moving = state.sessionId !== sessionId;
    // Saved before the bind clears the queue, so the rows leave with it.
    if (moving) flushDraft();
    if (moving && state.sessionId !== null) {
      // A row already handed to the daemon (Send now) is the daemon's.
      const rows = state.queued.filter((row) => row.waiting !== true);
      // Left before its replay was through, it has shown nothing newer.
      if (rows.length > 0) parked.set(state.sessionId, { rows, seq: Math.max(lastSeq, drainFloor) });
    }
    applyBind(state, { queue, wait, deps, onUnbind: resetDisclosures }, sessionId, turnState);
    forks.clear();
    if (moving) {
      state.authors = {};
      state.lastTier = null;
      earlyFiles.clear();
      appAsk.clear();
      sending.length = 0;
      sendingFiles.length = 0;
      state.refusedSend = null;
      state.caughtUp = false;
      onLoaded.clear();
      lastSeq = -1;
      replaying = freed = false;
      const back = sessionId === null ? undefined : parked.get(sessionId);
      if (sessionId !== null) parked.delete(sessionId);
      state.draft = sessionId === null ? "" : drafts.restore(sessionId, back === undefined);
      state.queued = back?.rows ?? [];
      drainFloor = back?.seq ?? -1;
      delivery.bound();
    }
    // A session on another computer that the last list didn't name (a new
    // one made there just now) is held until a list does (TD-5015).
    const row = hold.lastList.find((s) => s.session_id === sessionId);
    hold.sessionId = isBridged(sessionId) && row === undefined ? sessionId : null;
    // A chat opened from the archived shelf was archived already (TD-5201).
    if (moving) hold.boundArchived = row?.archived === true;
  }

  // A plain function, not a method: the .svelte.ts wrapper exports the
  // store's methods detached, so `this` is undefined when Retry calls it.
  /** Stop this turn only. `cancel` still ends the session, and nothing in the
   *  composer sends it (TD-5003). */
  function stopTurn(how: { good_enough?: boolean } = {}): boolean {
    if (state.sessionId === null) return false;
    const sent = deps.send({ type: "stop_turn", session_id: state.sessionId, ...how });
    // The user said stop waiting: drop the local wait (and its watchdog)
    // immediately — the daemon's turn_complete remains the truth for the
    // turn itself and lands separately. A review's Stop goes too: its
    // "Verify stopped." result follows (TD-5158).
    if (sent) {
      wait.end();
      delivery.stopped();
      state.reviewRunning = false;
    }
    return sent;
  }

  function forkFrom(userIndex: number, content: string): boolean {
    if (state.sessionId === null) return false;
    const text = content.trim();
    if (text === "") return false;
    const saved = !forks.has(userIndex);
    if (saved) forks.save(userIndex, 0, state.messages);
    const sent = deps.send({
      type: "fork_from",
      session_id: state.sessionId,
      user_index: userIndex,
      content: text,
    });
    if (sent) {
      noteSent(sending, text);
      forks.noteFork({ userIndex, text, saved });
    }
    return sent;
  }

  /** It goes on with the chat's last turn, so before what was typed behind it. */
  function goOn(words: string): boolean {
    return showCancel(state.turnState) ? sendUserMessage(words) : sendUserMessageToWire(words);
  }

  /** Retry (TD-1606 / TD-1708): fork the last user turn in place so ‹ ›
   *  can reach the original. Refused while a turn is live. */
  function retryLastUserMessage(): boolean {
    if (showCancel(state.turnState)) return false;
    for (let i = state.messages.length - 1; i >= 0; i--) {
      const message = state.messages[i];
      // TD-1709: the row keeps chips, not bytes, so a retry cannot resend
      // the files. Refusing is the honest answer — a silent resend without
      // them would be a different message wearing the same label.
      if (message.role !== "user") continue;
      // The app began that turn, so there are no words of the person to send again (TD-5602).
      if (message.fromApp === true) return sendUserMessageToWire("Continue");
      if (message.attachments !== undefined) return false;
      // Of a message that was cut, the whole goes out again (TD-5597).
      if (message.part !== undefined) return loadPart(message.id, retryLastUserMessage);
      if (message.userIndex === undefined) return sendUserMessageToWire(message.text);
      return forkFrom(message.userIndex, message.text);
    }
    return false;
  }

  const eventCtx = {
    state,
    wait,
    queue,
    forks,
    allocateId,
    delivery,
    switchSession,
    onAutoBind: (session: SessionSummary) => deps.onAutoBind?.(session),
    hold,
    sending,
    sendingFiles,
    drainsAt: (seq: number | null | undefined) => {
      const newer = typeof seq !== "number" || seq > drainFloor;
      if (replaying) freed = newer;
      return newer && !replaying;
    },
    flushDraft,
    earlyFiles,
    appAsk,
  };

  return {
    state,

    applyEvent(event: DaemonEventUnion): void {
      if (event.type === "user_turn") freed = false;
      applyChatEvent(eventCtx, event);
      if (event.type === "history_part" && event.session_id === state.sessionId) {
        onLoaded.get(event.part)?.();
        onLoaded.delete(event.part);
      } else if (event.type === "error" && event.in_reply_to === "load_history" && event.session_id === state.sessionId) {
        onLoaded.clear();
      }
      const seq = "seq" in event ? event.seq : undefined;
      if (typeof seq === "number" && "session_id" in event && event.session_id === state.sessionId) {
        lastSeq = Math.max(lastSeq, seq);
      }
    },

    heldReplay(sessionId: string, stage: "start" | "end"): void {
      if (sessionId !== state.sessionId) return;
      replaying = stage === "start";
      delivery.heldReplay(stage);
      if (replaying) freed = false;
      else if (freed && !showCancel(state.turnState)) queue.flushHead();
    },

    sendUserMessage,

    retryLastUserMessage,

    continueTurn: () => goOn("Continue"),

    sayFinished: () => goOn("It's finished. Continue."),

    keepDraft(): void {
      if (state.sessionId !== null) drafts.schedule(state.sessionId, state.draft, state.queued);
    },

    addToDraft(sessionId: string, words: string): void {
      if (sessionId === state.sessionId) {
        state.draft = appendWords(state.draft, words);
        return;
      }
      // What a switch to it would bring back, saved again with the words.
      const rows = parked.get(sessionId)?.rows;
      drafts.schedule(sessionId, appendWords(drafts.restore(sessionId, rows === undefined), words), rows ?? []);
      drafts.flush(sessionId);
    },

    forkFrom,

    setBranch(userIndex: number, siblingIndex: number): boolean {
      if (state.sessionId === null) return false;
      return deps.send({
        type: "set_branch",
        session_id: state.sessionId,
        user_index: userIndex,
        sibling_index: siblingIndex,
      });
    },

    compactContext(guidance = "", userIndex?: number): boolean {
      if (state.sessionId === null || showCancel(state.turnState)) return false;
      const text = guidance.trim();
      return deps.send({
        type: "compact_context",
        session_id: state.sessionId,
        ...(text !== "" ? { guidance: text } : {}),
        ...(userIndex !== undefined ? { user_index: userIndex } : {}),
      });
    },

    cancelTurn: () => stopTurn(),
    goodEnough: () => stopTurn({ good_enough: true }),

    tryServerNow(): boolean {
      if (state.sessionId === null || state.serverWait === null) return false;
      return deps.send({ type: "retry_turn", session_id: state.sessionId });
    },

    goOnNow(): boolean {
      if (state.sessionId === null || state.agentWait === null) return false;
      return deps.send({ type: "end_wait", session_id: state.sessionId });
    },

    selectSession(sessionId: string, turnState: SessionState["state"] | null): void {
      switchSession(sessionId, turnState);
    },

    /** Resume healing, watchdog half (TD-1716) — the socket's half is the
     *  re-attach in connection-status. */
    resume: wait.resume,

    reconnected(): void {
      if (isBridged(state.sessionId)) hold.sessionId = state.sessionId;
      // A Send or Remove may have died with the old socket (TD-5155): the
      // rows can be clicked again, and the daemon refuses one it settled.
      clearHeldPending(state);
      clearLoading(state);
      onLoaded.clear();
      delivery.reconnected();
    },

    outboxChanged: delivery.changedElsewhere,

    refreshSessions(): boolean {
      return deps.send({ type: "list_sessions" });
    },

    sendQueuedNow: queue.sendNow,
    editQueuedMessage: queue.edit,
    removeQueuedMessage: queue.remove,

    sendHeldMessage: (id: string) => actOnHeld("send_queued", id),
    removeHeldMessage: (id: string) => actOnHeld("remove_queued", id),

    loadPart,

    dispose(): void {
      flushDraft();
      if (state.sessionId !== null) deps.detach(state.sessionId);
      deps.onBind?.(null);
      state.sessionId = null;
      hold.sessionId = null;
      state.turnState = null;
      state.messages = [];
      state.userTurnBase = 0;
      state.held = [];
      state.following = [];
      resetDisclosures();
      queue.clear();
      wait.end();
      state.review = null;
      state.firstVersion = null;
      state.lastTurnDuration = null;
      state.lastTurnError = null;
      state.lastTurnCard = null;
      state.draft = "";
      sending.length = 0;
      earlyFiles.clear();
      appAsk.clear();
    },
  };
}
