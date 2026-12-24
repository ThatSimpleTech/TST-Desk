import { beforeEach, describe, expect, it } from "vitest";

import {
  hasReasoning,
  isExpanded,
  isThinkingLive,
  isToolExpanded,
  isToolLive,
  resetDisclosures,
  thoughtLabel,
  toggle,
  toggleTool,
  toolLabel,
  type ReasoningState,
} from "./reasoning-disclosure.svelte.js";

function thinking(id = "m1"): ReasoningState {
  return { id, reasoning: "Let me think" };
}

function thought(id = "m1", ms = 63_000): ReasoningState {
  return { id, reasoning: "Let me think", reasoningMs: ms };
}

beforeEach(() => {
  resetDisclosures();
});

describe("hasReasoning", () => {
  it("is false for a message from a model that does not reason", () => {
    expect(hasReasoning({ id: "m1" })).toBe(false);
  });

  it("is false for an empty string, so no empty block ever renders", () => {
    expect(hasReasoning({ id: "m1", reasoning: "" })).toBe(false);
  });

  it("is true once any thinking has arrived", () => {
    expect(hasReasoning(thinking())).toBe(true);
  });
});

describe("default fold state", () => {
  it("is open while the thinking is the live thing", () => {
    expect(isThinkingLive(thinking())).toBe(true);
    expect(isExpanded(thinking())).toBe(true);
  });

  it("closes on its own once the answer has started", () => {
    expect(isThinkingLive(thought())).toBe(false);
    expect(isExpanded(thought())).toBe(false);
  });
});

describe("explicit toggles", () => {
  it("open a finished thought and keep it open", () => {
    const message = thought();
    expect(toggle(message)).toBe(true);
    expect(isExpanded(message)).toBe(true);
  });

  it("survive the transition from live to finished", () => {
    // The reader opened a live thought to read it. The first content token
    // must not shut it under them.
    const live = thinking("m7");
    toggle(live); // collapse it while live
    expect(isExpanded(live)).toBe(false);
    const finished: ReasoningState = { ...live, reasoningMs: 1000 };
    expect(isExpanded(finished)).toBe(false);
  });

  it("are per message, not global", () => {
    toggle(thought("m1"));
    expect(isExpanded(thought("m1"))).toBe(true);
    expect(isExpanded(thought("m2"))).toBe(false);
  });

  it("survive the row being destroyed and rebuilt", () => {
    // MessageList windows its rows: scrolling away destroys the component.
    // State lives in the module precisely so this holds.
    toggle(thought("m3"));
    const rebuilt = thought("m3");
    expect(isExpanded(rebuilt)).toBe(true);
  });
});

describe("resetDisclosures", () => {
  it("clears toggles so a recycled message id starts fresh", () => {
    toggle(thought("m1"));
    expect(isExpanded(thought("m1"))).toBe(true);
    resetDisclosures();
    expect(isExpanded(thought("m1"))).toBe(false);
  });
});

describe("thoughtLabel", () => {
  it("reports no duration while thinking is still streaming", () => {
    expect(thoughtLabel(thinking())).toBe("Thinking");
  });

  it("reports seconds under a minute", () => {
    expect(thoughtLabel(thought("m1", 8_000))).toBe("Thought for 8s");
  });

  it("reports minutes and seconds over one", () => {
    expect(thoughtLabel(thought("m1", 63_000))).toBe("Thought for 1m 3s");
  });

  it("never reports zero — a sub-second thought still took time", () => {
    expect(thoughtLabel(thought("m1", 120))).toBe("Thought for 1s");
  });
});

describe("tool folds (TD-1902)", () => {
  const live = { toolCallId: "tc-1", name: "fs_read" };
  const done = { toolCallId: "tc-1", name: "fs_read", status: "success" as const };
  const failed = { toolCallId: "tc-1", name: "fs_read", status: "error" as const };

  it("is open while the call has no result", () => {
    expect(isToolLive(live, false)).toBe(true);
    expect(isToolExpanded("m1", live, false)).toBe(true);
  });

  it("closes on its own once the result arrives", () => {
    expect(isToolLive(done, false)).toBe(false);
    expect(isToolExpanded("m1", done, false)).toBe(false);
  });

  it("keeps an explicit toggle after the result lands", () => {
    toggleTool("m1", live, false);
    expect(isToolExpanded("m1", live, false)).toBe(false);
    expect(isToolExpanded("m1", done, false)).toBe(false);
  });

  it("is per block, not per message", () => {
    toggleTool("m1", done, false);
    expect(isToolExpanded("m1", done, false)).toBe(true);
    expect(isToolExpanded("m1", { toolCallId: "tc-2", name: "fs_write", status: "success" }, false)).toBe(
      false,
    );
  });

  it("survives the row being destroyed and rebuilt", () => {
    toggleTool("m1", done, false);
    expect(isToolExpanded("m1", done, false)).toBe(true);
  });

  it("is never live on a finished row, even with no result", () => {
    // A restart that cuts the call seals the turn without a tool_result.
    expect(isToolLive(live, true)).toBe(false);
    expect(isToolExpanded("m1", live, true)).toBe(false);
  });

  it("opens a cut call on the first toggle", () => {
    expect(toggleTool("m1", live, true)).toBe(true);
    expect(isToolExpanded("m1", live, true)).toBe(true);
  });

  it("labels a failure distinctly", () => {
    expect(toolLabel(live)).toBe("fs_read");
    expect(toolLabel(done)).toBe("fs_read");
    expect(toolLabel(failed)).toBe("fs_read failed");
  });

  it("names a worker call's job: tasks for workflow, agent or task for delegate (TD-5195)", () => {
    const fold = (name: string, args: Record<string, unknown>, status?: "error") => ({
      toolCallId: "tc-9",
      name,
      arguments: args,
      status,
    });
    expect(toolLabel(fold("workflow", { tasks: [{ task: "a" }, { task: "b" }, { task: "c" }] }))).toBe(
      "workflow · 3 tasks",
    );
    expect(toolLabel(fold("workflow", { tasks: [{ task: "a" }] }))).toBe("workflow · 1 task");
    expect(toolLabel(fold("workflow", {}))).toBe("workflow");
    expect(toolLabel(fold("delegate", { task: "Fix the tests", agent: "reviewer" }))).toBe("delegate · reviewer");
    expect(toolLabel(fold("delegate", { task: "Fix   the\nflaky tests" }))).toBe("delegate · Fix the flaky tests");
    expect(toolLabel(fold("delegate", { task: "x".repeat(50) }))).toBe(`delegate · ${"x".repeat(40)}…`);
    expect(toolLabel(fold("delegate", { task: "Fix the tests" }, "error"))).toBe("delegate failed · Fix the tests");
    // TD-5522: a step says which file or command.
    expect(toolLabel(fold("fs_read", { path: "a.txt" }))).toBe("fs_read · a.txt");
  });

  it("a call held back until the goal is written says so, not that it failed (TD-5536)", () => {
    const held = {
      toolCallId: "tc-9",
      name: "delegate",
      arguments: { task: "Fix the tests" },
      status: "error" as const,
      errorCode: "goal_gate",
      waitsFor: "goal" as "goal" | null,
    };
    expect(toolLabel(held)).toBe("delegate waiting for the goal first · Fix the tests");
    // The same gate also holds calls for a question or a check.
    expect(toolLabel({ ...held, waitsFor: null })).toBe("delegate not run yet · Fix the tests");
    expect(toolLabel({ ...held, waitsFor: null, errorCode: "delegate_failed" })).toBe(
      "delegate failed · Fix the tests",
    );
  });
});
