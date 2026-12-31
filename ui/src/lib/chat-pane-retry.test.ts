// @vitest-environment jsdom
//
// The chat pane's Working line while the daemon asks again for a reply it
// withdrew, mounted for real (TD-5159, TD-5233). A reply that spent the
// output limit thinking is retried with a larger limit, and the line says
// that instead of calling it interrupted. Only the socket is faked.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { ClientMessageUnion, DaemonEventUnion } from "./protocol";

const mocks = vi.hoisted(() => ({
  handlers: new Set<(event: DaemonEventUnion) => void>(),
  sent: [] as Record<string, unknown>[],
}));
const sentMessages = mocks.sent;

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

import ChatPane from "./components/chat/ChatPane.svelte";
import { ws } from "./connection-status.svelte.js";
import type { LookId } from "./looks/looks";
import { setLook } from "./looks/store.svelte.js";

let app: ReturnType<typeof mount> | null = null;
let seq = 1;

function emit(event: Record<string, unknown>): void {
  seq += 1;
  const full = { session_id: "s1", seq, ...event } as DaemonEventUnion;
  for (const handler of [...mocks.handlers]) handler(full);
  flushSync();
}

function status(): string {
  return document.querySelector(".turn-status")?.textContent ?? "";
}

function startTurn(): void {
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
  emit({ type: "user_turn", turn_id: "t1", content: "plan the migration" });
}

beforeEach(() => {
  mocks.handlers.clear();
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
});

afterEach(() => {
  if (app !== null) {
    unmount(app);
    app = null;
  }
  ws.state = "disconnected";
});

describe("the Working line while a withdrawn reply is asked again", () => {
  it("says the model ran out of room to think when thinking used the output limit", () => {
    startTurn();
    emit({ type: "assistant_reasoning", delta: "Weighing every option at length", response_id: "r1" });
    emit({ type: "assistant_retract", response_id: "r1", reason: "output_cap_thinking" });

    expect(status()).toContain("Out of room to think. Asking again with a larger limit…");
    expect(status()).not.toContain("Reply interrupted");

    // The retry's first thinking token ends the wait; the line goes with it.
    emit({ type: "assistant_reasoning", delta: "Shorter.", response_id: "r2" });
    expect(status()).not.toContain("Out of room to think");
  });

  it("still says the reply was interrupted when the provider went quiet", () => {
    startTurn();
    emit({ type: "assistant_delta", delta: "The first step is", response_id: "r1" });
    emit({ type: "assistant_retract", response_id: "r1", reason: "stream_stalled" });

    expect(status()).toContain("Reply interrupted. Asking again…");
    expect(status()).not.toContain("Out of room to think");
  });
});

// TD-5417 (A11Y-03's Fix): an accidental Escape in the message box, or Stop,
// lost the turn with no way back but retyping.
describe("a stopped turn", () => {
  it("says so and offers Continue, which sends an ordinary message", () => {
    startTurn();
    emit({ type: "session_state", state: "running" });
    emit({ type: "turn_complete", duration: 2, error_code: "stopped", failed: false });
    expect(status()).toContain("Turn stopped");
    const button = [...document.querySelectorAll<HTMLButtonElement>(".turn-status button")].find(
      (b) => b.textContent?.trim() === "Continue",
    );
    expect(button).toBeDefined();
    sentMessages.length = 0;
    button!.click();
    flushSync();
    expect(sentMessages.some((m) => m.type === "user_message" && m.content === "Continue")).toBe(true);
  });
});

// TD-5411 (A11Y-05): a screen reader heard the rotating working verb and was
// never told a reply had arrived.
describe("what the chat tells a screen reader", () => {
  function announced(): string {
    return document.querySelector('.sr-only[role="status"]')?.textContent ?? "<none>";
  }

  it("does not announce the working line, and says Reply ready when the turn ends", () => {
    startTurn();
    emit({ type: "replay_done" });
    emit({ type: "session_state", state: "running" });
    expect(document.querySelector(".turn-status")?.getAttribute("aria-live")).toBeNull();
    expect(announced()).toBe("");
    emit({ type: "assistant_delta", delta: "Step one.", response_id: "r1" });
    expect(announced()).toBe("");
    emit({ type: "turn_complete", duration: 3 });
    expect(announced()).toBe("Reply ready");
  });

  it("says nothing for a turn the attach replays", () => {
    startTurn();
    emit({ type: "session_state", state: "running" });
    emit({ type: "turn_complete", duration: 3 });
    emit({ type: "replay_done" });
    expect(announced()).toBe("");
  });
});

// TD-5567: Modern and Retro keep the line to one line and end it in dots, so
// its title says all of it. Classic lets it wrap and has no title there.
describe("a line that may be longer than the window", () => {
  const line = (part: string): HTMLElement | null => document.querySelector(`[data-part~="${part}"]`);

  afterEach(() => setLook("classic"));

  it.each<LookId>(["modern", "retro"])("says all of it in its title in %s", (look) => {
    setLook(look);
    startTurn();
    emit({ type: "assistant_delta", delta: "The first step is", response_id: "r1" });
    emit({ type: "assistant_retract", response_id: "r1", reason: "stream_stalled" });
    expect(line("chat-status-working")?.title).toBe("Reply interrupted. Asking again…");
    expect(line("chat-status-working")?.textContent).toBe("Reply interrupted. Asking again…");
  });

  it("has no title in Classic", () => {
    setLook("classic");
    startTurn();
    emit({ type: "assistant_delta", delta: "The first step is", response_id: "r1" });
    emit({ type: "assistant_retract", response_id: "r1", reason: "stream_stalled" });
    expect(line("chat-status-working")?.hasAttribute("title")).toBe(false);
  });

  it.each<[LookId, boolean]>([["modern", true], ["retro", true], ["classic", false]])("no answer for a while, in %s", (look, titled) => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date", "performance"] });
    try {
      setLook(look);
      startTurn();
      vi.advanceTimersByTime(30_000);
      flushSync();
      const words = "No response yet — the model may be slow or unreachable.";
      expect(line("chat-status-stalled")?.textContent).toBe(words);
      expect(line("chat-status-stalled")?.getAttribute("title") ?? null).toBe(titled ? words : null);
    } finally {
      vi.useRealTimers();
    }
  });
});
