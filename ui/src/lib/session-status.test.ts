// Tests for the session state store (TD-1006).
//
// The store is protocol-shaped, so these tests drive it with the same
// events the daemon emits: session_state adoption, tier_state following,
// cost accumulation with the per-tier breakdown, boundary updates, and
// the picker/set-tier actions it sends back.

import { describe, it, expect, beforeEach, vi } from "vitest";
import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import type { ProtocolClient } from "./client";

// The last workspace is a host file; record what the store would write.
const lastWorkspace = vi.hoisted(() => ({ persisted: [] as string[] }));
vi.mock("./last-workspace", () => ({
  persistLastWorkspace: (path: string) => {
    lastWorkspace.persisted.push(path);
    return Promise.resolve();
  },
}));

import {
  session,
  bindClient,
  decideWorkspaceTrust,
  focusSession,
  followingRemoteSession,
  ingestEvent,
  localWorkspacePath,
  openWorkspace,
  resetSession,
  retargetWorkspace,
  setPlan,
  setSessionPreset,
  setTier,
  setUltracode,
  workspaceName,
} from "./session-status.svelte.js";
import type { DaemonEventUnion } from "./protocol";

let sent: string[];
let attached: string[];

// Minimal ProtocolClient stand-in — records what the store asks it to send.
const fakeClient = {
  openWorkspace: (path: string) => sent.push(`open:${path}`),
  setTier: (id: string, tier: string) => sent.push(`tier:${id}:${tier}`),
  setPlan: (id: string, on: boolean) => sent.push(`plan:${id}:${on}`),
  setSessionPreset: (id: string, name: string) => sent.push(`preset:${id}:${name}`),
  setUltracode: (id: string, on: boolean) => sent.push(`ultracode:${id}:${on}`),
  attach: (id: string) => attached.push(id),
} as unknown as ProtocolClient;

function sessionState(sessionId: string, state = "running"): DaemonEventUnion {
  return {
    type: "session_state",
    session_id: sessionId,
    state: state as "running",
    seq: 1,
  } as DaemonEventUnion;
}

beforeEach(() => {
  resetSession();
  sent = [];
  attached = [];
  bindClient(fakeClient);
});

describe("session adoption", () => {
  it("adopts the first session_state and auto-attaches", () => {
    openWorkspace("/Users/me/project");
    ingestEvent(sessionState("s1"));

    expect(session.sessionId).toBe("s1");
    // The workspace name comes from the path we asked to open — events
    // don't echo it.
    expect(session.workspacePath).toBe("/Users/me/project");
    expect(session.state).toBe("running");
    expect(attached).toEqual(["s1"]);
  });

  it("ignores events from other sessions after adoption", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(sessionState("s2", "failed"));

    expect(session.sessionId).toBe("s1");
    expect(session.state).toBe("running");
  });

  it("opens nothing without a client", () => {
    bindClient(null);
    openWorkspace("/x");
    expect(sent).toEqual([]);
  });
});

describe("sessions on another computer (TD-5015)", () => {
  const REMOTE = "s9:mch_0123456789ab";

  beforeEach(() => {
    lastWorkspace.persisted.length = 0;
  });

  it("never adopts another computer's session as the first one heard of", () => {
    ingestEvent(sessionState(REMOTE));
    expect(session.sessionId).toBeNull();
    expect(attached).toEqual([]);
    ingestEvent(sessionState("s1"));
    expect(session.sessionId).toBe("s1");
  });

  it("follows a remote session it was pointed at, without touching the last workspace", () => {
    focusSession(REMOTE, "idle", "/remote/proj");
    expect(session.sessionId).toBe(REMOTE);
    expect(session.workspacePath).toBe("/remote/proj");
    expect(followingRemoteSession()).toBe(true);
    expect(localWorkspacePath()).toBeNull();
    retargetWorkspace(REMOTE, "/remote/other");
    expect(session.workspacePath).toBe("/remote/other");
    expect(lastWorkspace.persisted).toEqual([]);
  });

  it("still remembers this computer's own workspace", () => {
    focusSession("s1", "idle", "/own/proj");
    retargetWorkspace("s1", "/own/next");
    expect(lastWorkspace.persisted).toEqual(["/own/proj", "/own/next"]);
    expect(followingRemoteSession()).toBe(false);
    expect(localWorkspacePath()).toBe("/own/next");
  });
});

describe("engine", () => {
  it("stamps the session's engine from session_state", () => {
    ingestEvent({
      type: "session_state",
      session_id: "s1",
      state: "running",
      engine: "grok",
      seq: 1,
    } as DaemonEventUnion);
    expect(session.engine).toBe("grok");
  });

  it("does not invent an engine when the daemon omitted it", () => {
    ingestEvent(sessionState("s1"));
    expect(session.engine).toBeNull();
  });
});

describe("tier state", () => {
  it("follows tier_state and sends set_tier", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "worker",
      override: null,
      model_slugs: { brain: "b-slug", worker: "w-slug", validator: "v-slug" },
      preset: "vllm",
      hosts: { brain: "openrouter.ai", worker: "127.0.0.1:8002", validator: "openrouter.ai" },
      seq: 2,
    } as DaemonEventUnion);

    expect(session.tier).toBe("worker");
    expect(session.tierOverride).toBeNull();
    expect(session.modelSlugs.worker).toBe("w-slug");
    expect(session.preset).toBe("vllm");
    expect(session.hosts.worker).toBe("127.0.0.1:8002");

    setTier("validator");
    expect(sent).toEqual(["tier:s1:validator"]);

    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "validator",
      override: "validator",
      model_slugs: { brain: "b-slug", worker: "w-slug", validator: "v-slug" },
      seq: 3,
    } as DaemonEventUnion);
    expect(session.tier).toBe("validator");
    expect(session.tierOverride).toBe("validator");
  });

  it("takes image support and what decided it from tier_state (TD-5435)", () => {
    ingestEvent(sessionState("s1"));
    expect(session.vision).toBe(false);
    expect(session.visionSource).toBe("none");
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      vision: true,
      vision_source: "host",
      seq: 2,
    } as DaemonEventUnion);
    expect(session.vision).toBe(true);
    expect(session.visionSource).toBe("host");
    // An older daemon sends neither: off, decided by nothing.
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      seq: 3,
    } as DaemonEventUnion);
    expect(session.vision).toBe(false);
    expect(session.visionSource).toBe("none");
  });

  it("follows a tier's backup from tier_state and context_usage (TD-5120)", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "backup-slug", worker: "w-slug", validator: "v-slug" },
      hosts: { brain: "backup.local" },
      fallbacks: { brain: 1 },
      seq: 2,
    } as DaemonEventUnion);
    expect(session.fallbacks).toEqual({ brain: 1 });
    expect(session.modelSlugs.brain).toBe("backup-slug");

    ingestEvent({
      type: "context_usage",
      session_id: "s1",
      tier: "brain",
      used_tokens: 1000,
      context_window: 32768,
      compact_at: 20000,
      model: "backup-slug",
      fallback: 1,
      seq: 3,
    } as DaemonEventUnion);
    expect(session.context).toMatchObject({ model: "backup-slug", fallback: 1, context_window: 32768 });

    // The next turn is back on the tier's own model; an older daemon sends
    // neither field, which reads as no backup.
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      seq: 4,
    } as DaemonEventUnion);
    expect(session.fallbacks).toEqual({});
    ingestEvent({
      type: "context_usage",
      session_id: "s1",
      tier: "brain",
      used_tokens: 1000,
      context_window: 65536,
      compact_at: 40000,
      seq: 5,
    } as DaemonEventUnion);
    expect(session.context).toMatchObject({ model: null, fallback: 0 });

    resetSession();
    expect(session.fallbacks).toEqual({});
  });

  it("follows plan from tier_state and sends set_plan", () => {
    ingestEvent(sessionState("s1"));
    expect(session.planMode).toBe(false);

    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      plan: true,
      seq: 2,
    } as DaemonEventUnion);

    expect(session.planMode).toBe(true);
    expect(session.tier).toBe("brain");

    setPlan(false);
    expect(sent).toEqual(["plan:s1:false"]);
    // The store does not guess — plan stays on until the daemon acks.
    expect(session.planMode).toBe(true);

    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      plan: false,
      seq: 3,
    } as DaemonEventUnion);
    expect(session.planMode).toBe(false);
  });

  it("sends set_session_preset without guessing the next preset", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      preset: "tst-default",
      seq: 2,
    } as DaemonEventUnion);

    setSessionPreset("budget");
    expect(sent).toEqual(["preset:s1:budget"]);
    expect(session.preset).toBe("tst-default");
  });

  it("marks a turn active from user_turn and clears it on turn_complete", () => {
    ingestEvent(sessionState("s1"));
    expect(session.turnActive).toBe(false);
    ingestEvent({
      type: "user_turn",
      session_id: "s1",
      turn_id: "t1",
      content: "hi",
      seq: 2,
    } as DaemonEventUnion);
    expect(session.turnActive).toBe(true);
    ingestEvent({
      type: "turn_complete",
      session_id: "s1",
      tokens: 0,
      cost: 0,
      tier: "brain",
      duration: 0,
      failed: false,
      error_code: null,
      seq: 3,
    } as DaemonEventUnion);
    expect(session.turnActive).toBe(false);
  });

  it("does not locally change tier when a chip is clicked during plan", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug", worker: "w-slug" },
      plan: true,
      seq: 2,
    } as DaemonEventUnion);

    setTier("worker");
    expect(sent).toEqual(["tier:s1:worker"]);
    expect(session.tier).toBe("brain");
    expect(session.planMode).toBe(true);
  });

  it("treats an omitted plan field as off", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "worker",
      override: null,
      model_slugs: { worker: "w-slug" },
      seq: 2,
    } as DaemonEventUnion);
    expect(session.planMode).toBe(false);
  });

  it("keeps hosts empty when an older daemon omits them", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      seq: 2,
    } as DaemonEventUnion);
    expect(session.preset).toBe("");
    expect(session.hosts).toEqual({});
  });
});

describe("ultracode switch (TD-5195)", () => {
  function tierState(extra: Record<string, unknown>, seq = 2): DaemonEventUnion {
    return {
      type: "tier_state",
      session_id: "s1",
      tier: "brain",
      override: null,
      model_slugs: { brain: "b-slug" },
      seq,
      ...extra,
    } as DaemonEventUnion;
  }

  it("follows tier_state, and an older daemon's omission reads as off and unavailable", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(tierState({ effort: "high", ultracode: true, ultracode_available: true }));
    expect(session.effort).toBe("high");
    expect(session.ultracode).toBe(true);
    expect(session.ultracodeAvailable).toBe(true);
    ingestEvent(tierState({}, 3));
    expect(session.ultracode).toBe(false);
    expect(session.ultracodeAvailable).toBe(false);
  });

  it("reads an older peer's effort ultracode as Max with the switch on", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(tierState({ effort: "ultracode" }));
    expect(session.effort).toBe("max");
    expect(session.ultracode).toBe(true);
  });

  it("sets the switch at once and sends set_ultracode", () => {
    ingestEvent(sessionState("s1"));
    setUltracode(true);
    expect(session.ultracode).toBe(true);
    expect(sent).toEqual(["ultracode:s1:true"]);
  });

  it("sends nothing without a session", () => {
    setUltracode(true);
    expect(sent).toEqual([]);
    expect(session.ultracode).toBe(false);
  });

  it("clears on reset and on focusing another session", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(tierState({ ultracode: true, ultracode_available: true }));
    focusSession("s2", "running", "/tmp/other");
    expect(session.ultracode).toBe(false);
    expect(session.ultracodeAvailable).toBe(false);
    ingestEvent(tierState({ session_id: "s2", ultracode: true, ultracode_available: true }));
    resetSession();
    expect(session.ultracode).toBe(false);
    expect(session.ultracodeAvailable).toBe(false);
  });
});

describe("cost meter", () => {
  it("tracks live cost with a per-tier breakdown", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "cost_update",
      session_id: "s1",
      turn_cost: 0.02,
      session_cost: 0.02,
      total_cost: 0.02,
      classifier_cost: 0,
      cost_by_tier: { brain: 0.02 },
      seq: 2,
    } as DaemonEventUnion);
    ingestEvent({
      type: "cost_update",
      session_id: "s1",
      turn_cost: 0.02,
      session_cost: 0.0305,
      total_cost: 0.0305,
      classifier_cost: 0.0005,
      cost_by_tier: { brain: 0.0305 },
      seq: 3,
    } as DaemonEventUnion);

    expect(session.cost.session).toBeCloseTo(0.0305);
    expect(session.cost.byTier.brain).toBeCloseTo(0.0305);
    expect(session.cost.classifier).toBeCloseTo(0.0005);
  });
});

describe("boundary (wall)", () => {
  it("stores the boundary from boundary_update", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent({
      type: "boundary_update",
      session_id: "s1",
      writable_paths: ["**"],
      allowed_commands: ["git"],
      network: "deny",
      spend_usd: 25,
      wall_clock_hours: 8,
      max_iterations: 200,
      source: "defaults",
      seq: 2,
    } as DaemonEventUnion);

    expect(session.boundary?.spend_usd).toBe(25);
    expect(session.boundary?.allowed_commands).toEqual(["git"]);
  });
});

describe("workspaceName", () => {
  it("takes the basename across separators", () => {
    expect(workspaceName("/Users/me/project")).toBe("project");
    expect(workspaceName("C:\\work\\repo")).toBe("repo");
    expect(workspaceName("/")).toBe("/");
  });
});

// ── Attachment caps (TD-1709) ─────────────────────────────────────────

describe("attachment limits", () => {
  it("starts on the shipped defaults so the composer can judge a drop", () => {
    resetSession();
    expect(session.attachmentLimits).toEqual(DEFAULT_ATTACHMENT_LIMITS);
  });

  it("takes the workspace's caps off boundary_update", () => {
    resetSession();
    ingestEvent({ type: "session_state", session_id: "s1", state: "idle", seq: 1 });
    ingestEvent({
      type: "boundary_update",
      session_id: "s1",
      seq: 2,
      writable_paths: ["**"],
      allowed_commands: [],
      network: "deny",
      spend_usd: 25,
      wall_clock_hours: 8,
      max_iterations: 200,
      source: "defaults",
      attachments: { max_file_bytes: 1024, max_total_bytes: 2048, max_count: 2 },
    });
    expect(session.attachmentLimits).toEqual({
      max_file_bytes: 1024,
      max_total_bytes: 2048,
      max_count: 2,
    });
  });

  it("keeps the last known caps when a daemon omits them", () => {
    // An older daemon sends no `attachments`; standing the composer's early
    // refusal down to nothing would be worse than a slightly stale number.
    resetSession();
    ingestEvent({ type: "session_state", session_id: "s1", state: "idle", seq: 1 });
    ingestEvent({
      type: "boundary_update",
      session_id: "s1",
      seq: 2,
      writable_paths: ["**"],
      allowed_commands: [],
      network: "deny",
      spend_usd: 25,
      wall_clock_hours: 8,
      max_iterations: 200,
      source: "defaults",
    });
    expect(session.attachmentLimits).toEqual(DEFAULT_ATTACHMENT_LIMITS);
  });
});

describe("context gauge (TD-5109)", () => {
  const usage = (sessionId: string, used: number): DaemonEventUnion =>
    ({
      type: "context_usage",
      session_id: sessionId,
      tier: "brain",
      used_tokens: used,
      context_window: 65536,
      compact_at: 49152,
      seq: 4,
    }) as DaemonEventUnion;

  it("is empty until the loop has measured a request", () => {
    ingestEvent(sessionState("s1"));
    expect(session.context).toBeNull();
  });

  it("keeps the latest context_usage for its own session", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(usage("s1", 1000));
    ingestEvent(usage("s1", 2000));
    ingestEvent(usage("other", 9999));
    expect(session.context).toEqual({
      tier: "brain",
      used_tokens: 2000,
      context_window: 65536,
      compact_at: 49152,
      // An event with no model or backup reads as the tier's own (TD-5120).
      model: null,
      fallback: 0,
    });
  });

  it("clears when the window follows another session", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(usage("s1", 1000));
    focusSession("s2", "idle");
    expect(session.context).toBeNull();
  });
});

// ── Workspace config trust (TD-5113) ──────────────────────────────────

describe("workspace config trust", () => {
  const SHA = "a".repeat(64);
  const wall = (sessionId: string, configTrust: unknown): DaemonEventUnion =>
    ({
      type: "boundary_update",
      session_id: sessionId,
      seq: 2,
      writable_paths: ["**"],
      allowed_commands: [],
      network: "deny",
      spend_usd: 25,
      wall_clock_hours: 8,
      max_iterations: 200,
      source: "defaults — workspace config not trusted yet",
      config_trust: configTrust,
    }) as DaemonEventUnion;
  const pending = {
    state: "pending",
    sha256: SHA,
    loosened: [{ key: "policy.rules", value: "shell: touch * → auto", default: "ask (class B and C)" }],
  };

  it("keeps the trust state the daemon announces with the wall", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(wall("s1", pending));
    expect(session.configTrust?.state).toBe("pending");
    expect(session.configTrust?.loosened[0]?.key).toBe("policy.rules");
    ingestEvent(wall("s1", null));
    expect(session.configTrust).toBeNull();
  });

  it("answers with the hash it was shown", () => {
    const messages: unknown[] = [];
    bindClient({
      ...fakeClient,
      send: (m: unknown) => (messages.push(m), true),
    } as unknown as ProtocolClient);
    ingestEvent(sessionState("s1"));
    ingestEvent(wall("s1", pending));
    expect(decideWorkspaceTrust(true)).toBe(true);
    expect(messages).toEqual([
      { type: "trust_workspace_config", session_id: "s1", sha256: SHA, trust: true },
    ]);
  });

  it("sends nothing with nothing to decide, or for another computer's session", () => {
    const messages: unknown[] = [];
    bindClient({
      ...fakeClient,
      send: (m: unknown) => (messages.push(m), true),
    } as unknown as ProtocolClient);
    ingestEvent(sessionState("s1"));
    expect(decideWorkspaceTrust(true)).toBe(false);
    focusSession("abc:mch_0123456789ab", "idle");
    ingestEvent(wall("abc:mch_0123456789ab", pending));
    expect(decideWorkspaceTrust(true)).toBe(false);
    expect(messages).toEqual([]);
  });

  it("clears when the window follows another session", () => {
    ingestEvent(sessionState("s1"));
    ingestEvent(wall("s1", pending));
    focusSession("s2", "idle");
    expect(session.configTrust).toBeNull();
  });
});
