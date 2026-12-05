// @vitest-environment jsdom
//
// TD-5428: a turn that ends on a reply announcing a next step is marked on
// that reply, with Continue. The chat pane is mounted for real; only the
// socket is faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
  handlers: new Set<(event: DaemonEventUnion) => void>(),
  sent: [] as Record<string, unknown>[],
}));

vi.mock("./connection-status.svelte.js", async (importOriginal) => {
  const real = await importOriginal<typeof import("./connection-status.svelte.js")>();
  return {
    ...real,
    onDaemonEvent: (handler: (event: DaemonEventUnion) => void) => {
      mocks.handlers.add(handler);
      return () => mocks.handlers.delete(handler);
    },
    sendToDaemon: (msg: ClientMessageUnion) => (mocks.sent.push(msg as unknown as Record<string, unknown>), true),
    attachToSession: () => {},
    detachFromSession: () => {},
  };
});

// jsdom has no layout, so the virtualizer would render no row at all.
vi.mock("@tanstack/svelte-virtual", async () => {
  const { readable } = await import("svelte/store");
  return {
    createVirtualizer: () => {
      let count = 0;
      let notify: (() => void) | null = null;
      const api = {
        setOptions: (options: { count: number }) => {
          count = options.count;
          notify?.();
        },
        getVirtualItems: () => Array.from({ length: count }, (_, index) => ({ index, key: index, start: 0 })),
        getTotalSize: () => 0,
        measureElement: () => {},
        scrollToIndex: () => {},
      };
      return readable(api, (set) => {
        notify = () => set({ ...api });
        return () => (notify = null);
      });
    },
  };
});

import ChatPane from "./components/chat/ChatPane.svelte";
import { ws } from "./connection-status.svelte.js";

const MARKER = "Stopped after saying it would continue";

let app: ReturnType<typeof mount> | null = null;
let seq = 1;

function emit(event: Record<string, unknown>): void {
  seq += 1;
  const full = { session_id: "s1", seq, ...event } as DaemonEventUnion;
  for (const handler of [...mocks.handlers]) handler(full);
  flushSync();
}

function markers(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>(".stopped-short")];
}

function continueButtons(): HTMLButtonElement[] {
  return markers().flatMap((m) => [...m.querySelectorAll("button")]);
}

function turn(turnId: string, reply: string, marked?: boolean): void {
  emit({ type: "user_turn", turn_id: turnId, content: `ask ${turnId}` });
  emit({ type: "assistant_delta", delta: reply, response_id: `r-${turnId}` });
  emit({ type: "turn_complete", duration: 66, failed: false, error_code: null, stopped_after_continue: marked });
}

beforeEach(() => {
  mocks.handlers.clear();
  mocks.sent.length = 0;
  const data = new Map<string, string>();
  const storage: Storage = {
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => void data.set(key, value),
    removeItem: (key) => void data.delete(key),
    clear: () => data.clear(),
    key: (index) => [...data.keys()][index] ?? null,
    get length() {
      return data.size;
    },
  };
  Object.defineProperty(window, "localStorage", { configurable: true, value: storage });
  if (typeof globalThis.ResizeObserver === "undefined") {
    globalThis.ResizeObserver = class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    } as unknown as typeof ResizeObserver;
  }
  ws.state = "connected";
  app = mount(ChatPane, { target: document.body });
  flushSync();
  emit({
    type: "session_list",
    sessions: [
      {
        session_id: "s1",
        workspace_path: "/workspace",
        state: "idle",
        created_at: "2026-11-04T10:00:00Z",
        updated_at: "2026-11-04T10:00:00Z",
        event_count: 0,
        archived: false,
        starred: false,
      },
    ],
  });
});

afterEach(() => {
  if (app !== null) {
    unmount(app);
    app = null;
  }
  ws.state = "disconnected";
  document.body.innerHTML = "";
});

describe("a reply that stopped after saying it would continue", () => {
  it("carries the marker, on that reply only", () => {
    turn("t1", "Three actions are open.");
    turn("t2", "Next I'll group them by owner.", true);
    expect(markers()).toHaveLength(1);
    // Rows: ask t1, its reply, ask t2, its reply.
    expect(markers()[0].closest("[data-index]")?.getAttribute("data-index")).toBe("3");
    expect(markers()[0].textContent).toContain(MARKER);
  });

  it("has no marker when the daemon does not say so", () => {
    turn("t1", "Next I'll group them by owner.");
    turn("t2", "Done.", false);
    expect(markers()).toHaveLength(0);
    expect(document.body.textContent).not.toContain(MARKER);
  });

  it("offers Continue, which sends an ordinary message once", () => {
    turn("t1", "Next I'll group them by owner.", true);
    const [button] = continueButtons();
    expect(button.textContent?.trim()).toBe("Continue");
    expect(button.disabled).toBe(false);
    mocks.sent.length = 0;
    button.click();
    flushSync();
    expect(mocks.sent.filter((m) => m.type === "user_message").map((m) => m.content)).toEqual(["Continue"]);
    // Its own message is now the last row: the marker stays, the button goes.
    expect(markers()).toHaveLength(1);
    expect(continueButtons()).toHaveLength(0);
  });

  it("waits, disabled, while nothing can be sent", () => {
    turn("t1", "Next I'll group them by owner.", true);
    ws.state = "reconnecting";
    flushSync();
    expect(continueButtons()[0].disabled).toBe(true);
  });

  it("keeps an older reply's marker without its button", () => {
    turn("t1", "Next I'll group them by owner.", true);
    turn("t2", "Grouped.");
    expect(markers()).toHaveLength(1);
    expect(continueButtons()).toHaveLength(0);
  });

  it("keeps Continue when a notice comes after the marked reply", () => {
    emit({ type: "assistant_model", response_id: "r-a", tier: "brain", model: "big" });
    turn("t1", "Next I'll group them by owner.", true);
    // A hand-over to another tier is a notice row, no one's message.
    emit({ type: "assistant_model", response_id: "r-b", tier: "worker", model: "small" });
    expect(document.querySelectorAll('[role="note"]')).toHaveLength(1);
    expect(markers()).toHaveLength(1);
    const [button] = continueButtons();
    expect(button.textContent?.trim()).toBe("Continue");
    expect(button.disabled).toBe(false);
  });

  it("loses Continue once anyone says something after the marked reply", () => {
    turn("t1", "Next I'll group them by owner.", true);
    emit({ type: "user_turn", turn_id: "t2", content: "wait" });
    expect(markers()).toHaveLength(1);
    expect(continueButtons()).toHaveLength(0);
  });

  it("marks no earlier reply when the turn wrote none", () => {
    turn("t1", "Three actions are open.");
    emit({ type: "user_turn", turn_id: "t2", content: "more" });
    emit({ type: "turn_complete", duration: 1, stopped_after_continue: true });
    expect(markers()).toHaveLength(0);
  });
});
