// The files of an unconfirmed message, kept through a page reload (TD-5504).
//
// Up to 12 MB a message, more than localStorage takes, so they go to
// IndexedDB under the message's id and leave it when the message is
// confirmed. A message whose files cannot be read back is never sent without
// them: chat-delivery.ts gives its text back and says so.

import type { NewAttachment } from "./attachments";

export interface FileShelf {
  put(id: string, files: readonly NewAttachment[]): void;
  /** Null when nothing is there, or it can't be read. */
  get(id: string): Promise<NewAttachment[] | null>;
  drop(id: string): void;
}

const DB_NAME = "tst-outbox";
const STORE = "files";

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function settled<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export function createFileShelf(): FileShelf {
  let db: Promise<IDBDatabase> | null = null;
  // One at a time, so a drop right after a put finds what the put wrote.
  let last: Promise<unknown> = Promise.resolve();

  /** Run one step on the store. Null where there is no IndexedDB, or it
   *  refuses: the files are then only in this window's memory. */
  function step<T>(mode: IDBTransactionMode, act: (store: IDBObjectStore) => IDBRequest<T>): Promise<T | null> {
    const run = last.then(async () => {
      if (typeof indexedDB === "undefined") return null;
      try {
        db ??= openDb();
        return await settled(act((await db).transaction(STORE, mode).objectStore(STORE)));
      } catch {
        db = null;
        return null;
      }
    });
    last = run;
    return run;
  }

  return {
    put(id, files) {
      // A plain copy: a file staged in the composer is a reactive proxy,
      // which IndexedDB cannot clone.
      const plain = files.map(({ name, size, content_b64, document }) => ({ name, size, content_b64, document }));
      void step("readwrite", (store) => store.put(plain, id));
    },
    async get(id) {
      const found = await step("readonly", (store) => store.get(id) as IDBRequest<NewAttachment[] | undefined>);
      return found ?? null;
    },
    drop(id) {
      void step("readwrite", (store) => store.delete(id));
    },
  };
}
