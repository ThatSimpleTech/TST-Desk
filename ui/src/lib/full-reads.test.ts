// @vitest-environment jsdom
/** The cost popover says why text was paid in full though the chat had sent it before (TD-5588). */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion, FullRead } from "./protocol";
import CostMeter from "./components/CostMeter.svelte";
import { fullReadsLine } from "./full-reads";
import { ingestEvent, resetSession, session } from "./session-status.svelte.js";

const PAUSE: FullRead = { reason: "pause", times: 2, tokens: 600_000, extra_cost: 0.176 };
const TOOLS: FullRead = { reason: "tools", times: 1, tokens: 120_000, extra_cost: 0.035 };

function costUpdate(extra: Record<string, unknown> = {}): DaemonEventUnion {
  return {
    type: "cost_update",
    session_id: "s1",
    turn_cost: 0,
    session_cost: 1.2,
    total_cost: 1.2,
    classifier_cost: 0,
    cost_by_tier: { brain: 1.2 },
    seq: 2,
    ...extra,
  } as DaemonEventUnion;
}

describe("the line", () => {
  it("names how often, how much and why", () => {
    expect(fullReadsLine([PAUSE, TOOLS])).toBe(
      "Read again at full price 3 times, $0.21 more: pause over 5 minutes (2), the tools changed (1).",
    );
  });

  it("names tokens where the model has no prices", () => {
    expect(fullReadsLine([{ ...TOOLS, extra_cost: 0 }])).toBe(
      "Read again in full once, 120,000 tokens: the tools changed (1).",
    );
  });

  it("never says $0.00 for money that was spent", () => {
    expect(fullReadsLine([{ ...TOOLS, extra_cost: 0.004 }])).toContain("once, $0.0040 more:");
  });

  it("has words for a reason that only a newer engine knows", () => {
    const newer = { ...PAUSE, reason: "moon" } as unknown as FullRead;
    expect(fullReadsLine([newer])).toContain(": another reason (2).");
  });

  it("is empty when nothing was read again", () => {
    expect(fullReadsLine([])).toBe("");
  });
});

describe("the popover", () => {
  let target: HTMLElement;
  let app: ReturnType<typeof mount> | null = null;

  beforeEach(() => {
    resetSession();
    ingestEvent({ type: "session_state", session_id: "s1", state: "running", seq: 1 } as DaemonEventUnion);
    target = document.createElement("div");
    document.body.appendChild(target);
  });

  afterEach(() => {
    if (app !== null) unmount(app);
    app = null;
    target.remove();
  });

  function note(): string | undefined {
    app ??= mount(CostMeter, { target });
    flushSync();
    return target.querySelector('[data-part="cost-read-again"]')?.textContent ?? undefined;
  }

  it("shows the reasons, and follows the next update", () => {
    ingestEvent(costUpdate({ full_reads: [TOOLS] }));
    expect(note()).toContain("the tools changed (1)");
    ingestEvent(costUpdate({ full_reads: [PAUSE, TOOLS], seq: 3 }));
    expect(note()).toContain("pause over 5 minutes (2), the tools changed (1)");
  });

  it("shows nothing when nothing was read again, or the engine is older", () => {
    ingestEvent(costUpdate({ full_reads: [] }));
    expect(note()).toBeUndefined();
    ingestEvent(costUpdate({ seq: 3 }));
    expect(note()).toBeUndefined();
  });

  it("forgets them with the chat", () => {
    ingestEvent(costUpdate({ full_reads: [PAUSE] }));
    resetSession();
    expect(session.cost.fullReads).toEqual([]);
  });
});
