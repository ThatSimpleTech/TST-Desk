// @vitest-environment jsdom
/**
 * The cost meter never shows a silent $0.00 for spend it cannot count (TD-5458).
 * A remote model with no prices whose host reports no cost leaves calls
 * unpriced; the meter shows its figure as a floor and names the model.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushSync, mount, unmount } from "svelte";
import type { DaemonEventUnion } from "./protocol";
import CostMeter from "./components/CostMeter.svelte";
import { ingestEvent, resetSession, session } from "./session-status.svelte.js";

function sessionState(): DaemonEventUnion {
  return { type: "session_state", session_id: "s1", state: "running", seq: 1 } as DaemonEventUnion;
}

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

function boundary(spend: number): DaemonEventUnion {
  return {
    type: "boundary_update",
    session_id: "s1",
    writable_paths: ["**"],
    allowed_commands: [],
    network: "deny",
    spend_usd: spend,
    wall_clock_hours: 8,
    max_iterations: 200,
    source: "defaults",
    seq: 3,
  } as DaemonEventUnion;
}

let target: HTMLElement;
let app: ReturnType<typeof mount> | null = null;

beforeEach(() => {
  resetSession();
  target = document.createElement("div");
  document.body.appendChild(target);
});

afterEach(() => {
  if (app !== null) unmount(app);
  app = null;
  target.remove();
});

describe("unpriced calls (TD-5458)", () => {
  it("carries the unpriced count and models from cost_update", () => {
    ingestEvent(sessionState());
    ingestEvent(costUpdate({ unpriced_calls: 2, unpriced_models: ["remote-model"] }));
    expect(session.cost.unpriced).toBe(2);
    expect(session.cost.unpricedModels).toEqual(["remote-model"]);
  });

  it("reads an older daemon's update as fully priced", () => {
    ingestEvent(sessionState());
    ingestEvent(costUpdate());
    expect(session.cost.unpriced).toBe(0);
    expect(session.cost.unpricedModels).toEqual([]);
  });

  it("shows the figure as a floor and names the model, with the cap warning", () => {
    ingestEvent(sessionState());
    ingestEvent(boundary(25));
    ingestEvent(costUpdate({ unpriced_calls: 3, unpriced_models: ["remote-model"] }));
    app = mount(CostMeter, { target });
    flushSync();
    const button = target.querySelector("button.cost") as HTMLElement;
    expect(button.textContent?.trim()).toBe("$1.20+");
    expect(button.classList.contains("cost--unpriced")).toBe(true);
    const note = target.querySelector(".unpriced")!;
    expect(note.textContent).toContain("3 calls to remote-model not counted");
    expect(note.textContent).toContain("Set prices in Settings");
    expect(note.textContent).toContain("The spend cap cannot see them.");
  });

  it("shows a priced session as it always did", () => {
    ingestEvent(sessionState());
    ingestEvent(costUpdate());
    app = mount(CostMeter, { target });
    flushSync();
    const button = target.querySelector("button.cost") as HTMLElement;
    expect(button.textContent?.trim()).toBe("$1.20");
    expect(target.querySelector(".unpriced")).toBeNull();
  });
});
