// Approval-store behavior tests (TD-1007).
//
// The store is a thin runes layer over approval.ts: it rides the connection
// fan-out and sends decisions back. These tests mock the connection module,
// drive the store with protocol-shaped events the way the daemon stream
// does, and assert what lands on the wire — including the replay shapes a
// reattach produces (TD-1003's from_seq contract).

import { describe, it, expect, beforeEach, vi } from "vitest";
import type { ApprovalAnswered, ApprovalRequest, DaemonEventUnion, MachineSummary, ToolResult } from "./protocol";

// Captures the handler the store registers and every message it sends.
const connection = vi.hoisted(() => {
  const handlers = new Set<(event: unknown) => void>();
  return {
    handlers,
    send: vi.fn((_msg: unknown) => true),
  };
});

vi.mock("./connection-status.svelte.js", () => ({
  onDaemonEvent: (handler: (event: unknown) => void) => {
    connection.handlers.add(handler);
    return () => {
      connection.handlers.delete(handler);
    };
  },
  sendToDaemon: connection.send,
}));

import { alwaysAllow, approve, bindApprovals, canDecide, deny, pending } from "./approval-store.svelte.js";
import { machines, resetMachines } from "./machines.svelte.js";

function request(toolCallId: string, overrides: Partial<ApprovalRequest> = {}): ApprovalRequest {
  return {
    type: "approval_request",
    session_id: "s1",
    tool_call_id: toolCallId,
    tool_name: "fs_write",
    arguments: { path: "src/app.py" },
    decision_class: "B",
    summary: "Write src/app.py",
    reason: "decision class B requires approval",
    seq: 8,
    ...overrides,
  };
}

function result(toolCallId: string, errorCode: string | null = null): ToolResult {
  return {
    type: "tool_result",
    session_id: "s1",
    tool_call_id: toolCallId,
    status: errorCode !== null ? "error" : "success",
    output: "",
    truncated: false,
    error_code: errorCode,
    seq: 9,
  };
}

function answered(toolCallId: string, sessionId = "s1"): ApprovalAnswered {
  return { type: "approval_answered", session_id: sessionId, tool_call_id: toolCallId, outcome: "approved", seq: 9 };
}

function emit(event: ApprovalRequest | ToolResult | DaemonEventUnion): void {
  for (const handler of connection.handlers) handler(event);
}

beforeEach(() => {
  bindApprovals(null);
  resetMachines();
  pending.splice(0, pending.length);
  connection.send.mockClear();
  connection.send.mockReturnValue(true);
  bindApprovals("s1");
});

describe("event stream", () => {
  it("adds a pending card on approval_request", () => {
    emit(request("tc-1"));
    expect(pending).toHaveLength(1);
    expect(pending[0].toolCallId).toBe("tc-1");
    expect(pending[0].summary).toBe("Write src/app.py");
    expect(pending[0].decisionClass).toBe("B");
  });

  it("tracks multiple concurrent approvals independently", () => {
    emit(request("tc-1"));
    emit(request("tc-2"));
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-1", "tc-2"]);
  });

  it("removes the card when its tool_result arrives, approved or denied", () => {
    emit(request("tc-1"));
    emit(request("tc-2"));
    emit(result("tc-1"));
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-2"]);
    emit(result("tc-2", "approval_denied"));
    expect(pending).toHaveLength(0);
  });

  it.each(["approved", "denied", "always_allowed", "skip_all", "stopped", "timed_out"] as const)(
    "a card goes at its answer (%s), while the command still runs",
    (outcome) => {
      emit(request("tc-1"));
      emit(request("tc-2"));
      emit(answered("tc-1", "another"));
      expect(pending).toHaveLength(2);
      emit({ ...answered("tc-1"), outcome });
      expect(pending.map((p) => p.toolCallId)).toEqual(["tc-2"]);
      emit(result("tc-1"));
      expect(pending.map((p) => p.toolCallId)).toEqual(["tc-2"]);
    },
  );

  it("asks again after a restart, also when the first answer came before it", () => {
    emit(request("tc-1"));
    approve(pending[0]!);
    emit(answered("tc-1"));
    emit({ type: "turn_resumed", session_id: "s1", turn_id: "t1", seq: 10 } as DaemonEventUnion);
    emit(request("tc-1", { seq: 11 }));
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-1"]);
  });

  it("ignores a tool_result for a call that is not pending", () => {
    emit(request("tc-1"));
    emit(result("tc-other"));
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-1"]);
  });

  it("nets out a resolved approval replayed on reattach", () => {
    // A from_seq replay delivers the request and its resolving result in
    // order; the card must not linger after the pair.
    emit(request("tc-1"));
    emit(result("tc-1"));
    expect(pending).toHaveLength(0);
  });

  it("re-surfaces a still-pending approval replayed on reattach", () => {
    // The daemon logs approval_request so a client attaching after the fact
    // (or a UI that reloaded mid-decision) sees the request without a
    // resolving result — the card must come back.
    emit(request("tc-1"));
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-1"]);
  });

  it("does not duplicate a replayed request for the same tool call", () => {
    emit(request("tc-1"));
    emit(request("tc-1"));
    expect(pending).toHaveLength(1);
  });

  it("shows what the call would do now and bumps revision when it is asked again after a restart (TD-5593, W3C-1)", () => {
    emit(request("tc-1", { diff: "-old\n+new" }));
    emit(request("tc-2"));
    expect(pending[0].revision).toBeUndefined();
    emit(request("tc-1", { diff: "-old\n+new" }));
    expect(pending[0].revision).toBeUndefined();
    emit(request("tc-1", { diff: "-mine\n+new" }));
    expect(pending.map((p) => [p.toolCallId, p.diff, p.revision])).toEqual([
      ["tc-1", "-mine\n+new", 1],
      ["tc-2", null, undefined],
    ]);
  });

  it("shows the new card when the yes was for the old one (TD-5593)", () => {
    emit(request("tc-1", { diff: "-old\n+new" }));
    approve(pending[0]);
    emit(request("tc-1", { diff: "-mine\n+new" }));
    expect(pending).toHaveLength(0);
    const refused = { type: "error", code: "no_pending_approval", message: "", session_id: "s1" };
    emit({ ...refused, tool_call_id: "tc-other" } as DaemonEventUnion);
    expect(pending).toHaveLength(0);
    emit(request("tc-3"));
    approve(pending[0]);
    emit(request("tc-3", { diff: "-mine\n+new" }));
    emit({ ...refused, tool_call_id: "tc-3" } as DaemonEventUnion);
    expect(pending.map((p) => p.diff)).toEqual(["-mine\n+new"]);
  });

  it("ignores an approval for a session that is not bound", () => {
    emit(request("tc-other", { session_id: "s-other" }));
    expect(pending).toHaveLength(0);
  });

  it("clears unclosed approvals on turn_complete and non-shutdown cancel, keeping daemon-shutdown ones (W3C-2)", () => {
    emit(request("external-import:/outside/secret.md", { tool_name: "external_import", decision_class: "C" }));
    emit({ type: "session_state", session_id: "s1", state: "cancelled", reason: "daemon shutdown", seq: 9 } as DaemonEventUnion);
    expect(pending.map((p) => p.toolCallId)).toEqual(["external-import:/outside/secret.md"]);

    emit({ type: "turn_complete", session_id: "s1", tokens: 0, cost: 0, tier: "brain", duration: 1, error_code: "stopped", seq: 10 } as DaemonEventUnion);
    expect(pending).toEqual([]);

    emit(request("tc-cancel"));
    emit({ type: "session_state", session_id: "s1", state: "cancelled", reason: "cancelled by user", seq: 11 } as DaemonEventUnion);
    expect(pending).toEqual([]);

    emit(request("tc-other-chat"));
    emit({ type: "turn_complete", session_id: "s2", tokens: 0, cost: 0, tier: "brain", duration: 1, seq: 12 } as DaemonEventUnion);
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-other-chat"]);
  });
});

describe("session bind (TD-1014)", () => {
  it("binding another session drops leftover cards", () => {
    emit(request("tc-1"));
    bindApprovals("s2");
    expect(pending).toHaveLength(0);
    emit(request("tc-2", { session_id: "s2" }));
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-2"]);
  });

  it("re-binding the session already shown keeps the cards", () => {
    emit(request("tc-1"));
    bindApprovals("s1");
    expect(pending).toHaveLength(1);
  });

  it("binding null unbinds and empties", () => {
    emit(request("tc-1"));
    bindApprovals(null);
    emit(request("tc-2"));
    expect(pending).toHaveLength(0);
  });

  it("a resolved replay after bind does not leave a ghost card", () => {
    emit(request("tc-old"));
    bindApprovals("s2");
    bindApprovals("s1");
    emit(request("tc-old"));
    emit(result("tc-old"));
    expect(pending).toHaveLength(0);
  });
});

describe("decision actions", () => {
  it("approve sends the approve client message and drops the card", () => {
    emit(request("tc-1"));
    approve(pending[0]!);
    expect(connection.send).toHaveBeenCalledWith({
      type: "approve",
      session_id: "s1",
      tool_call_id: "tc-1",
    });
    expect(pending).toHaveLength(0);
  });

  it("a second approve is not sent after the card has left", () => {
    emit(request("tc-1"));
    const card = pending[0]!;
    approve(card);
    connection.send.mockClear();
    approve(card);
    expect(connection.send).not.toHaveBeenCalled();
  });

  it("keeps the card when the socket refuses the send", () => {
    connection.send.mockReturnValue(false);
    emit(request("tc-1"));
    approve(pending[0]!);
    expect(pending).toHaveLength(1);
  });

  it("deny sends the note back to the model, null when blank", () => {
    emit(request("tc-1"));
    deny(pending[0]!, "not safe");
    expect(connection.send).toHaveBeenCalledWith({
      type: "deny",
      session_id: "s1",
      tool_call_id: "tc-1",
      reason: "not safe",
    });
    expect(pending).toHaveLength(0);

    emit(request("tc-2"));
    connection.send.mockClear();
    deny(pending[0]!, "   ");
    expect(connection.send).toHaveBeenCalledWith({
      type: "deny",
      session_id: "s1",
      tool_call_id: "tc-2",
      reason: null,
    });
  });

  it("always allow sends the always_allow client message", () => {
    emit(request("tc-1"));
    alwaysAllow(pending[0]!);
    expect(connection.send).toHaveBeenCalledWith({
      type: "always_allow",
      session_id: "s1",
      tool_call_id: "tc-1",
    });
    expect(pending).toHaveLength(0);
  });
});

describe("approvals for another computer's session (TD-5015)", () => {
  const MCH = "mch_0123456789ab";
  const REMOTE = `r1:${MCH}`;

  function machineStatus(status: MachineSummary["status"]): void {
    machines.list = [
      {
        id: MCH,
        name: "tower",
        host: null,
        port: null,
        status,
        last_seen: null,
        paired_at: "2026-10-14T12:00:00Z",
        same_computer: false,
        detail: null,
      },
    ];
  }

  function unreachable(sessionId: string): DaemonEventUnion {
    return {
      type: "error",
      seq: 1,
      session_id: sessionId,
      machine: MCH,
      code: "machine_unreachable",
      message: "tower isn't reachable.",
    };
  }

  beforeEach(() => {
    bindApprovals(REMOTE);
    machineStatus("connected");
  });

  it("sends nothing and keeps the card while that computer is not connected", () => {
    emit(request("tc-1", { session_id: REMOTE }));
    machineStatus("unreachable");
    expect(canDecide(pending[0]!)).toBe(false);
    approve(pending[0]!);
    deny(pending[0]!);
    alwaysAllow(pending[0]!);
    expect(connection.send).not.toHaveBeenCalled();
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-1"]);
  });

  it("brings the card back when the hub could not deliver the decision", () => {
    emit(request("tc-1", { session_id: REMOTE }));
    approve(pending[0]!);
    expect(pending).toHaveLength(0);
    emit(unreachable("other:" + MCH));
    expect(pending).toHaveLength(0);
    emit(unreachable(REMOTE));
    expect(pending.map((p) => p.toolCallId)).toEqual(["tc-1"]);
  });

  it.each([answered("tc-1", REMOTE), { ...result("tc-1"), session_id: REMOTE }])("forgets a delivered decision once its $type lands", (event) => {
    emit(request("tc-1", { session_id: REMOTE }));
    approve(pending[0]!);
    emit(event);
    emit(unreachable(REMOTE));
    expect(pending).toHaveLength(0);
  });

  it("never holds this computer's own approvals back", () => {
    bindApprovals("s1");
    machineStatus("unreachable");
    emit(request("tc-1"));
    expect(canDecide(pending[0]!)).toBe(true);
    approve(pending[0]!);
    expect(connection.send).toHaveBeenCalledTimes(1);
  });
});
