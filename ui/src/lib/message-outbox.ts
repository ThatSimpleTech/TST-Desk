// Messages sent and not confirmed yet (TD-5504).
//
// A socket takes a frame whether or not the engine behind it is alive, so
// "sent" says nothing about "received": a message handed to an engine that
// had frozen was gone when it was killed, and the chat sat on Working. Each
// message now has an id the window makes, and stays here until the engine
// names that id back: `user_message_accepted`, the `user_turn` it became, or
// its row in the list of messages a restart left held. Until then a reconnect
// sends it again with the same id (chat-delivery.ts), and the engine drops a
// copy of one it already saved.
//
// The text is in localStorage and the files in IndexedDB (outbox-files.ts),
// both only while unconfirmed, so a page reload loses neither. Windows share
// that storage: each may send a stored message, and the first to hear it was
// saved takes it out for all of them. Every storage access is guarded; with
// none, the messages this window sent are still kept in memory.

import { toChips, type AttachmentChip, type NewAttachment } from "./attachments";
import type { SendMode } from "./chat-queue";
import { createFileShelf, type FileShelf } from "./outbox-files";

export const OUTBOX_KEY_PREFIX = "tst.outbox.v1.";

/** What is stored of one unconfirmed message. */
export interface OutboxMessage {
  /** The `message_id` it goes out with, every time. */
  id: string;
  sessionId: string;
  text: string;
  mode: SendMode;
  /** Epoch ms it was first sent. */
  at: number;
  /** Its files' names and sizes, for the bubble. */
  files: AttachmentChip[];
  /** Refused while its chat was not on screen: it goes back to that chat's
   *  composer when it is opened, and is not sent again. */
  refused?: { code: string; message: string };
  /** Given with `/plan`: plan mode is turned on again before it. */
  plan?: boolean;
  /** The person pressed Stop before it was confirmed: not sent again. */
  stopped?: boolean;
}

/** What only this window knows of it. */
interface Entry {
  message: OutboxMessage;
  /** Null when read from storage: the files are still on the shelf. */
  bytes: NewAttachment[] | null;
  /** The connection it last went out on; 0 for one read from storage. */
  connection: number;
  /** Its key was written, so a missing key means another window settled it. */
  stored: boolean;
  /** A turn with this text began; the only sign an older engine gives. */
  started: boolean;
}

export interface MessageOutbox {
  add(
    sessionId: string,
    text: string,
    mode: SendMode,
    files: readonly NewAttachment[],
    plan?: boolean,
  ): OutboxMessage;
  get(id: string): OutboxMessage | undefined;
  /** What is unconfirmed, oldest first, with what storage holds: all of it,
   *  or one chat's. */
  list(sessionId?: string): OutboxMessage[];
  /** Whether this window holds an unconfirmed message for the chat, without
   *  reading storage. One an older engine started does not count. */
  waiting(sessionId: string): boolean;
  /** The files when they are in memory, else null: ask `loadFiles`. */
  filesNow(id: string): NewAttachment[] | null;
  /** The files from the shelf. Null when they were not kept. */
  loadFiles(id: string): Promise<NewAttachment[] | null>;
  /** The engine has it, or it went back to the composer: forget it. */
  done(id: string): void;
  refuse(id: string, code: string, message: string): void;
  stop(id: string): void;
  /** A socket handshook: what went out before it may not have arrived. */
  connected(): void;
  markSent(id: string): void;
  /** It went out on the socket that is up now. */
  sentHere(id: string): boolean;
  markStarted(id: string): void;
  isStarted(id: string): boolean;
}

/** A lower-case UUID. `randomUUID` needs a secure context, and a browser on
 *  the tailnet over plain http is not one; `getRandomValues` works there. */
export function newMessageId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

function browserStorage(): Storage | null {
  return typeof localStorage === "undefined" ? null : localStorage;
}

const MODES: readonly string[] = ["turn", "steer", "behind"] satisfies SendMode[];

function parse(raw: string | null): OutboxMessage | null {
  let value: unknown;
  try {
    value = raw === null ? null : JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof value !== "object" || value === null) return null;
  const { id, sessionId, text, mode, at, files } = value as Record<string, unknown>;
  const sound =
    typeof id === "string" &&
    typeof sessionId === "string" &&
    typeof text === "string" &&
    typeof mode === "string" &&
    MODES.includes(mode) &&
    typeof at === "number" &&
    Array.isArray(files);
  return sound ? (value as OutboxMessage) : null;
}

export function createMessageOutbox(
  storage: () => Storage | null = browserStorage,
  shelf: FileShelf = createFileShelf(),
): MessageOutbox {
  const entries = new Map<string, Entry>();
  let connection = 1;

  function save(entry: Entry): void {
    try {
      const store = storage();
      if (store === null) return;
      store.setItem(OUTBOX_KEY_PREFIX + entry.message.id, JSON.stringify(entry.message));
      entry.stored = true;
    } catch {
      // Storage off or full: kept in memory, so it survives a reconnect but
      // not a reload.
    }
  }

  /** Bring memory level with storage: take in what another window or an
   *  earlier page left, and let go of what another window settled. */
  function sync(): void {
    const seen = new Set<string>();
    try {
      const store = storage();
      if (store === null) return;
      for (let i = 0; i < store.length; i++) {
        const key = store.key(i);
        if (key === null || !key.startsWith(OUTBOX_KEY_PREFIX)) continue;
        const message = parse(store.getItem(key));
        if (message === null) continue;
        seen.add(message.id);
        const entry = entries.get(message.id);
        if (entry === undefined) {
          entries.set(message.id, { message, bytes: null, connection: 0, stored: true, started: false });
        } else {
          entry.message = message;
        }
      }
    } catch {
      return;
    }
    for (const [id, entry] of entries) if (entry.stored && !seen.has(id)) entries.delete(id);
  }

  function change(id: string, more: Partial<OutboxMessage>): void {
    const entry = entries.get(id);
    if (entry === undefined) return;
    entry.message = { ...entry.message, ...more };
    save(entry);
  }

  return {
    add(sessionId, text, mode, files, plan = false) {
      const message: OutboxMessage = {
        id: newMessageId(),
        sessionId,
        text,
        mode,
        at: Date.now(),
        files: toChips(files),
        ...(plan ? { plan } : {}),
      };
      const entry: Entry = { message, bytes: [...files], connection, stored: false, started: false };
      entries.set(message.id, entry);
      save(entry);
      if (files.length > 0) shelf.put(message.id, files);
      return message;
    },

    get: (id) => entries.get(id)?.message,

    list(sessionId) {
      sync();
      return [...entries.values()]
        .map((entry) => entry.message)
        .filter((message) => sessionId === undefined || message.sessionId === sessionId)
        .sort((a, b) => a.at - b.at);
    },

    waiting(sessionId) {
      for (const { message, started } of entries.values()) {
        if (message.sessionId === sessionId && !started && message.refused === undefined) return true;
      }
      return false;
    },

    filesNow(id) {
      const entry = entries.get(id);
      if (entry === undefined) return null;
      return entry.message.files.length === 0 ? [] : entry.bytes;
    },

    async loadFiles(id) {
      const files = await shelf.get(id);
      const entry = entries.get(id);
      if (entry !== undefined && files !== null) entry.bytes = files;
      return files;
    },

    done(id) {
      const had = entries.get(id);
      entries.delete(id);
      try {
        storage()?.removeItem(OUTBOX_KEY_PREFIX + id);
      } catch {
        // Nothing was written then either.
      }
      if (had !== undefined && had.message.files.length > 0) shelf.drop(id);
    },

    refuse: (id, code, message) => change(id, { refused: { code, message } }),
    stop: (id) => change(id, { stopped: true }),

    connected() {
      connection += 1;
    },

    markSent(id) {
      const entry = entries.get(id);
      if (entry !== undefined) entry.connection = connection;
    },

    sentHere: (id) => entries.get(id)?.connection === connection,

    markStarted(id) {
      const entry = entries.get(id);
      if (entry !== undefined) entry.started = true;
    },

    isStarted: (id) => entries.get(id)?.started === true,
  };
}

/** The person deleted a chat for good: what is still unconfirmed in it goes
 *  too, files included. The chat's own store sees that at its next look. */
export function forgetChat(sessionId: string, outbox: MessageOutbox = createMessageOutbox()): void {
  for (const message of outbox.list(sessionId)) outbox.done(message.id);
}
