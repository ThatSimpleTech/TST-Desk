// Holding a chat's replay until it is all here (TD-5511).

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createReplayHold, FIRST_FRAME_MS, HOLD_MS, QUIET_MS, type ReplayHold } from "./replay-hold";
import type { DaemonEventUnion } from "./protocol";

const delta = (sessionId: string, seq: number): DaemonEventUnion => ({
  type: "assistant_delta",
  session_id: sessionId,
  delta: `${seq}`,
  seq,
});
const done = (sessionId: string): DaemonEventUnion => ({
  type: "replay_done",
  session_id: sessionId,
  seq: 1,
  message_ids: true,
});

let delivered: DaemonEventUnion[];
let holding: [string, boolean][];
let hold: ReplayHold;

beforeEach(() => {
  vi.useFakeTimers();
  delivered = [];
  holding = [];
  hold = createReplayHold({
    deliver: (event) => void delivered.push(event),
    onHolding: (id, on) => void holding.push([id, on]),
  });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("replay hold", () => {
  it("hands nothing on until the replay is through, then all of it in order", () => {
    hold.begin("a");
    const log = [delta("a", 1), delta("a", 2), delta("a", 3)];
    for (const event of log) expect(hold.take(event)).toBe(true);
    expect(delivered).toEqual([]);

    expect(hold.take(done("a"))).toBe(true);
    expect(delivered).toEqual([...log, done("a")]);
    // Opening ends after the last event, so nothing draws in between.
    expect(holding).toEqual([
      ["a", true],
      ["a", false],
    ]);
  });

  it("leaves everything else alone", () => {
    hold.begin("a");
    expect(hold.take(delta("b", 1))).toBe(false);
    expect(hold.take({ type: "session_list", seq: 1, sessions: [] })).toBe(false);
    hold.take(done("a"));
    // What comes after the replay is live.
    expect(hold.take(delta("a", 4))).toBe(false);
  });

  it("drops what it held when the window leaves the chat", () => {
    hold.begin("a");
    hold.take(delta("a", 1));
    hold.drop("a");
    vi.advanceTimersByTime(HOLD_MS * 2);
    expect(delivered).toEqual([]);
    expect(holding.at(-1)).toEqual(["a", false]);

    // Opened again, it starts from nothing.
    hold.begin("a");
    hold.take(delta("a", 1));
    hold.take(done("a"));
    expect(delivered).toEqual([delta("a", 1), done("a")]);
  });

  it("does not wait for an end that an older engine never sends", () => {
    hold.begin("a");
    hold.take(delta("a", 1));
    vi.advanceTimersByTime(QUIET_MS - 1);
    hold.take(delta("a", 2)); // still coming
    vi.advanceTimersByTime(QUIET_MS - 1);
    expect(delivered).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(delivered).toEqual([delta("a", 1), delta("a", 2)]);
    expect(hold.take(delta("a", 3))).toBe(false);
  });

  it("lets a chat through that never goes quiet", () => {
    hold.begin("a");
    let seq = 0;
    for (let t = 0; t < HOLD_MS; t += 500) {
      hold.take(delta("a", ++seq));
      vi.advanceTimersByTime(500);
    }
    expect(delivered).toHaveLength(seq);
  });

  it("stops opening a chat nothing comes for", () => {
    hold.begin("a");
    vi.advanceTimersByTime(FIRST_FRAME_MS);
    expect(holding.at(-1)).toEqual(["a", false]);
    expect(hold.take(delta("a", 1))).toBe(false);
  });

  it("loses one event, not the rest, when a store throws, and still reports it", () => {
    const reported: (() => void)[] = [];
    vi.stubGlobal("queueMicrotask", (fn: () => void) => void reported.push(fn));
    hold = createReplayHold({
      deliver: (event) => {
        if ("seq" in event && event.type === "assistant_delta" && event.seq === 2) throw new Error("store broke");
        delivered.push(event);
      },
      onHolding: () => {},
    });
    hold.begin("a");
    for (const seq of [1, 2, 3]) hold.take(delta("a", seq));
    hold.take(done("a"));
    vi.unstubAllGlobals();
    expect(delivered).toEqual([delta("a", 1), delta("a", 3), done("a")]);
    expect(reported).toHaveLength(1);
    expect(reported[0]).toThrow("store broke");
  });

  it("stops when a store leaves the chat partway", () => {
    hold = createReplayHold({
      deliver: (event) => {
        delivered.push(event);
        if (event.type === "assistant_delta" && event.seq === 1) hold.drop("a");
      },
      onHolding: () => {},
    });
    hold.begin("a");
    hold.take(delta("a", 1));
    hold.take(delta("a", 2));
    hold.take(done("a"));
    expect(delivered).toEqual([delta("a", 1)]);
  });

  it("clear lets go of every chat", () => {
    hold.begin("a");
    hold.begin("b");
    hold.take(delta("a", 1));
    hold.clear();
    vi.advanceTimersByTime(HOLD_MS);
    expect(delivered).toEqual([]);
    expect(holding.slice(-2)).toEqual([
      ["a", false],
      ["b", false],
    ]);
  });
});
