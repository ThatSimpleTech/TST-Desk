// Approval-model tests (TD-1007).

import { describe, it, expect } from "vitest";
import {
  alwaysAllowLabel,
  alwaysAllowMessage,
  approvalFromEvent,
  isAlwaysAllowable,
  isDangerous,
  ruleArgsText,
  approveMessage,
  denyMessage,
} from "./approval";
import type { ApprovalRequest, PolicyRuleSummary } from "./protocol";

function request(overrides: Partial<ApprovalRequest> = {}): ApprovalRequest {
  return {
    type: "approval_request",
    session_id: "s1",
    tool_call_id: "tc-1",
    tool_name: "fs_write",
    arguments: { path: "src/app.py" },
    decision_class: "B",
    summary: "Write src/app.py",
    reason: "decision class B requires approval",
    seq: 8,
    ...overrides,
  };
}

const proposed: PolicyRuleSummary = {
  tool: "fs_write",
  args: "{path: src/app.py}",
  effect: "auto",
};

describe("approvalFromEvent", () => {
  it("maps every field the card renders", () => {
    const a = approvalFromEvent(request());
    expect(a).toEqual({
      sessionId: "s1",
      toolCallId: "tc-1",
      toolName: "fs_write",
      arguments: { path: "src/app.py" },
      decisionClass: "B",
      summary: "Write src/app.py",
      reason: "decision class B requires approval",
      proposedAlwaysAllow: null,
      // TD-5586: no offer for a whole tool.
      proposedAllowTool: null,
      // TD-5471: no site offer.
      alwaysAllowText: null,
      // TD-5268: no child is asking.
      worker: null,
      workerId: null,
      // TD-5294: not a shell call.
      sandbox: null,
      // TD-5327: the daemon sent no preview.
      diff: null,
    });
  });

  it("carries what a shell call would run in (TD-5294)", () => {
    const sandbox = {
      level: "partial" as const,
      backend: "bwrap",
      gaps: ["pins: nested namespaces"],
      line: "Runs in the closed-off space (bwrap, partial: pins not enforced)",
    };
    expect(approvalFromEvent(request({ tool_name: "shell", sandbox })).sandbox).toEqual(sandbox);
  });

  it("carries the daemon's proposed always-allow rule when present", () => {
    const a = approvalFromEvent(request({ proposed_always_allow: proposed }));
    expect(a.proposedAlwaysAllow).toEqual(proposed);
  });
});

describe("isDangerous", () => {
  it("treats class C as dangerous and A/B as not", () => {
    expect(isDangerous(approvalFromEvent(request({ decision_class: "C" })))).toBe(true);
    expect(isDangerous(approvalFromEvent(request({ decision_class: "B" })))).toBe(false);
    expect(isDangerous(approvalFromEvent(request({ decision_class: "A" })))).toBe(false);
  });
});

describe("approveMessage / denyMessage", () => {
  const a = approvalFromEvent(request());

  it("builds an approve client message", () => {
    expect(approveMessage(a)).toEqual({
      type: "approve",
      session_id: "s1",
      tool_call_id: "tc-1",
    });
  });

  it("builds a deny message with an optional note", () => {
    expect(denyMessage(a, "not safe")).toEqual({
      type: "deny",
      session_id: "s1",
      tool_call_id: "tc-1",
      reason: "not safe",
    });
  });

  it("drops an empty or whitespace note to null", () => {
    expect(denyMessage(a)).toEqual({ type: "deny", session_id: "s1", tool_call_id: "tc-1", reason: null });
    expect(denyMessage(a, "   ").reason).toBeNull();
    expect(denyMessage(a, "").reason).toBeNull();
  });
});

describe("always allow (TD-803 proposal surfaced on the card)", () => {
  it("is offered only when the daemon proposes a rule and the class allows it", () => {
    expect(isAlwaysAllowable(approvalFromEvent(request({ proposed_always_allow: proposed })))).toBe(true);
    // No proposal -> no button.
    expect(isAlwaysAllowable(approvalFromEvent(request()))).toBe(false);
    // Class C is the wall: never always-allowable even if a rule leaked through.
    expect(isAlwaysAllowable(approvalFromEvent(request({ decision_class: "C", proposed_always_allow: proposed })))).toBe(false);
  });

  it("builds the always_allow client message", () => {
    expect(alwaysAllowMessage(approvalFromEvent(request({ proposed_always_allow: proposed })))).toEqual({
      type: "always_allow",
      session_id: "s1",
      tool_call_id: "tc-1",
    });
  });

  it("renders a readable rule label for the button tooltip", () => {
    expect(alwaysAllowLabel(approvalFromEvent(request({ proposed_always_allow: proposed })))).toBe(
      "fs_write({path: src/app.py}) → auto",
    );
    expect(alwaysAllowLabel(approvalFromEvent(request()))).toBe("");
  });

  it("shows an escaped rule as the path it was saved for (TD-5149)", () => {
    const escaped: PolicyRuleSummary = {
      tool: "fs_read",
      args: "app/[[]id]/page.tsx",
      effect: "auto",
      exact: "app/[id]/page.tsx",
    };
    expect(alwaysAllowLabel(approvalFromEvent(request({ proposed_always_allow: escaped })))).toBe(
      "fs_read(exactly app/[id]/page.tsx) → auto",
    );
  });
});

describe("ruleArgsText (TD-5149)", () => {
  it("reads an exact rule back and marks it so it can't pass for a glob", () => {
    expect(ruleArgsText({ tool: "fs_read", args: "[*].env[*]", effect: "auto", exact: "*.env*" })).toBe(
      "exactly *.env*",
    );
  });

  it("shows a glob as written", () => {
    expect(ruleArgsText({ tool: "fs_read", args: "*.env*", effect: "never", exact: null })).toBe("*.env*");
    // An older daemon sends no `exact`: the raw pattern, as before.
    expect(ruleArgsText({ tool: "fs_*", args: "src/**", effect: "ask" })).toBe("src/**");
  });
});
