// CHAT-01 (audit): a safe start opens on New chat instead of the last chat.
//
// A reply that broke the window came back on every launch, because the
// newest chat is bound again at start. The command palette (Ctrl/⌘+K works
// over a broken window) restarts without it.

import { afterEach, describe, expect, it } from "vitest";
import { createChatState, createChatStore, type ChatDeps } from "./chat-store";
import { ACTION_ENTRIES } from "./palette";
import type { DaemonEventUnion } from "./protocol";
import { beginSafeStart, restartSafely, safeStart } from "./safe-start.svelte.js";

class MemoryStorage {
  private items = new Map<string, string>();
  getItem(key: string): string | null {
    return this.items.get(key) ?? null;
  }
  setItem(key: string, value: string): void {
    this.items.set(key, value);
  }
  removeItem(key: string): void {
    this.items.delete(key);
  }
}

const storage = new MemoryStorage();
(globalThis as { localStorage?: unknown }).localStorage = storage;

afterEach(() => {
  safeStart.active = false;
  storage.removeItem("tst-desk.safe-start");
});

function list(ids: string[]): DaemonEventUnion {
  return {
    type: "session_list",
    seq: 1,
    sessions: ids.map((id, n) => ({
      session_id: id,
      workspace_path: `/work/${id}`,
      state: "idle",
      created_at: `2026-11-28T1${n}:00:00Z`,
      updated_at: `2026-11-28T1${n}:00:00Z`,
      event_count: 0,
      archived: false,
      starred: false,
    })),
  };
}

function chat() {
  const deps: ChatDeps = {
    send: () => true,
    attach: () => {},
    detach: () => {},
    drafts: { restore: () => "", schedule: () => {}, flush: () => {} },
  };
  const state = createChatState();
  return { store: createChatStore(deps, state), state };
}

describe("a safe start", () => {
  it("is asked for once from the palette and used up by the next start", () => {
    let reloaded = 0;
    restartSafely(() => reloaded++);
    expect(reloaded).toBe(1);
    expect(beginSafeStart("")).toBe(true);
    expect(beginSafeStart("")).toBe(false);
  });

  it("can be asked for in the address", () => {
    expect(beginSafeStart("?safe")).toBe(true);
  });

  it("does not bind the newest chat, and a picked chat opens", () => {
    beginSafeStart("?safe");
    const { store, state } = chat();
    store.applyEvent(list(["old", "broken"]));
    expect(state.sessionId).toBeNull();
    store.selectSession("old", "idle");
    store.applyEvent(list(["old", "broken"]));
    expect(state.sessionId).toBe("old");
  });

  it("an ordinary start still opens the newest chat", () => {
    beginSafeStart("");
    const { store, state } = chat();
    store.applyEvent(list(["old", "newest"]));
    expect(state.sessionId).toBe("newest");
  });

  it("ends once a chat is picked, so the notice goes", () => {
    beginSafeStart("?safe");
    const { store } = chat();
    store.applyEvent(list(["old", "broken"]));
    store.selectSession("old", "idle");
    store.applyEvent(list(["old", "broken"]));
    expect(safeStart.active).toBe(false);
  });

  it("falls back to the address when the flag cannot be kept", () => {
    const blocked = storage.setItem;
    storage.setItem = () => {
      throw new Error("QuotaExceededError");
    };
    let plain = 0;
    let safe = 0;
    restartSafely(
      () => plain++,
      () => safe++,
    );
    storage.setItem = blocked;
    expect([plain, safe]).toEqual([0, 1]);
  });

  it("a broken storage never stops the window starting", () => {
    const broken = storage.getItem;
    storage.getItem = () => {
      throw new Error("SecurityError");
    };
    try {
      expect(() => beginSafeStart("")).not.toThrow();
    } finally {
      storage.getItem = broken;
    }
  });

  it("the palette finds it first for 'safe', ahead of a chat that spells it", async () => {
    const { rankEntries } = await import("./palette");
    const chat = {
      id: "session:s",
      title: "Sales and finance export",
      subtitle: "",
      icon: "scroll",
      keywords: "",
      command: { kind: "attach", sessionId: "s" },
    } as (typeof ACTION_ENTRIES)[number];
    const ranked = rankEntries([chat, ...ACTION_ENTRIES], "safe");
    expect(ranked[0]?.command.kind).toBe("safe-restart");
  });

  it("is in the command palette", () => {
    const entry = ACTION_ENTRIES.find((e) => e.command.kind === "safe-restart");
    expect(entry?.title).toBe("Safe start: restart without reopening the last chat");
  });
});
