// Session-scoped state store (TD-1006).
//
// Reduces the daemon event stream into the fields the title bar shows:
// session id + workspace path, state indicator, live cost with a per-tier
// breakdown, the current tier + slugs, the boundary ("wall"), and how full
// the context window is (TD-5109).
//
// v0.1 is single-workspace per window: the first session_state event we see
// adopts that session unless this webview is bound with ?bind_session= (TD-4703).
// Multi-session routing uses window-scoped binds and the rail's open-in-window.
//
// Pure TypeScript — no Tauri imports — so vitest can drive the reducer.

import { DEFAULT_ATTACHMENT_LIMITS } from "./attachments";
import { isBridged } from "./bridged-id";
import type { ProtocolClient } from "./client";
import type { ContextReading } from "./context-gauge";
import { folderOpening } from "./folder-opening";
import { persistLastWorkspace } from "./last-workspace";
import { DEFAULT_EFFORT, LEGACY_ULTRACODE } from "./effort";
import type {
  AttachmentLimits,
  BoundaryUpdate,
  ConfigTrust,
  FolderTrust,
  FolderTrustLocalFile,
  FullRead,
  DaemonEventUnion,
  ChatPermissions,
  EffortLevel,
  VisionSource,
} from "./protocol";
import { windowBindSessionId } from "./window-bind";
import { trustMessage } from "./workspace-trust";

export type SessionIndicator =
  | "none"
  | "idle"
  | "running"
  | "awaiting_approval"
  | "paused"
  | "complete"
  | "failed"
  | "cancelled"
  | "interrupted";

export const session = $state({
  sessionId: null as string | null,
  /** Path we opened (client-side knowledge; events don't echo it). */
  workspacePath: null as string | null,
  state: "none" as SessionIndicator,
  reason: null as string | null,
  cost: {
    turn: 0,
    session: 0,
    total: 0,
    classifier: 0,
    byTier: {} as Record<string, number>,
    /** Calls whose cost is unknown, and their models (TD-5458). */
    unpriced: 0,
    unpricedModels: [] as string[],
    /** Why the provider read the chat again at full price (TD-5588). */
    fullReads: [] as FullRead[],
  },
  boundary: null as Pick<
    BoundaryUpdate,
    "writable_paths" | "allowed_commands" | "network" | "spend_usd" | "wall_clock_hours" | "max_iterations" | "source"
  > | null,
  /** True when this workspace's file sets a spend budget. The built-in
   *  pause is not a budget the user assigned. */
  spendConfigured: false,
  /** Whether the workspace's loosening config is in force (TD-5113).
   *  Null when there is nothing to ask. Pending and declined mean the
   *  session runs on the packaged defaults. */
  configTrust: null as ConfigTrust | null,
  /** SECUX2-01: the project's own files waiting on the folder's trust. */
  folderTrust: null as FolderTrust | null,
  // TD-5401: the card's own text, for this computer's window only. Held in
  // memory here and never saved; the logged card above is redacted.
  folderTrustLocal: null as Record<string, FolderTrustLocalFile> | null,
  /** Attachment caps for the composer (TD-1709). Held separately from
   *  `boundary` because it is never null: the composer has to judge a
   *  dropped file before any session is bound, and the shipped defaults are
   *  what the daemon would apply anyway. A daemon too old to send them
   *  leaves these in place rather than blanking the gate. */
  attachmentLimits: { ...DEFAULT_ATTACHMENT_LIMITS } as AttachmentLimits,
  tier: "brain" as "brain" | "worker" | "validator",
  tierOverride: null as "brain" | "worker" | "validator" | null,
  modelSlugs: {} as Record<string, string>,
  /** Loop this session started with. Null until a session_state names it. */
  engine: null as "native" | "grok" | null,
  /** Preset this session opened with (TD-1720). Empty until tier_state. */
  preset: "" as string,
  /** TD-5235: a model picked while a turn runs; it applies when the turn
   *  completes. Null when nothing is waiting. */
  pendingPreset: null as string | null,
  /** Tier → hostname:port the daemon will call (TD-1720). */
  hosts: {} as Record<string, string>,
  /** Tiers on a backup endpoint this turn → its 1-based position (TD-5120).
   *  `modelSlugs` and `hosts` already name the backup. */
  fallbacks: {} as Record<string, number>,
  /** Plan mode (TD-4603). False until a tier_state says otherwise. */
  planMode: false,
  /** Whether this chat asks before it acts (TD-5586). A chat that never said asks. */
  permissions: "ask" as ChatPermissions,
  /** Reasoning effort the session sends (the model picker). */
  effort: DEFAULT_EFFORT as EffortLevel,
  /** Fast mode (TD-5176): on, offered by this model, and its status line. */
  fast: false,
  fastAvailable: false,
  fastNote: "",
  /** Ultracode (TD-5195): the workflow switch, and whether this daemon has it. */
  ultracode: false,
  ultracodeAvailable: false,
  /** Active tier accepts image attachments (TD-4705). False until tier_state. */
  vision: false,
  /** What decided `vision` (TD-5435): the composer's refusal names config only when it was. */
  visionSource: "none" as VisionSource,
  /** A turn is owed (TD-1721). The daemon refuses a preset switch then. */
  turnActive: false,
  /** Last context_usage (TD-5109). Null until the loop has measured one. */
  context: null as ContextReading | null,
});

let client: ProtocolClient | null = null;
/** The path of an open_workspace we've sent but not yet seen answered. */
let pendingPath: string | null = null;

/** Hand the store the live client. Called by connection-status. */
export function bindClient(c: ProtocolClient | null): void {
  client = c;
}

/** Clear everything (called when the connection is torn down). */
export function resetSession(): void {
  session.sessionId = null;
  session.workspacePath = null;
  session.state = "none";
  session.reason = null;
  session.cost = { turn: 0, session: 0, total: 0, classifier: 0, byTier: {}, unpriced: 0, unpricedModels: [], fullReads: [] };
  session.boundary = null;
  session.spendConfigured = false;
  session.configTrust = null;
  session.folderTrust = null;
  session.folderTrustLocal = null;
  session.attachmentLimits = { ...DEFAULT_ATTACHMENT_LIMITS };
  session.tier = "brain";
  session.tierOverride = null;
  session.modelSlugs = {};
  session.engine = null;
  session.preset = "";
  session.hosts = {};
  session.fallbacks = {};
  session.planMode = false;
  session.permissions = "ask";
  session.effort = DEFAULT_EFFORT;
  session.fast = false;
  session.fastAvailable = false;
  session.fastNote = "";
  session.ultracode = false;
  session.ultracodeAvailable = false;
  session.pendingPreset = null;
  session.vision = false;
  session.visionSource = "none";
  session.turnActive = false;
  session.context = null;
  pendingPath = null;
}

/** Reduce one validated daemon event into the store. */
export function ingestEvent(event: DaemonEventUnion): void {
  if (event.type === "session_state") {
    const bind = windowBindSessionId();
    if (bind !== null && event.session_id !== bind) return;
    // Adopt the first session we hear of. The open_workspace reply is a
    // session_state event, so a plain open lands here. Another computer's
    // session is only ever followed on purpose (a click or a bind, TD-5015).
    if (session.sessionId === null && (bind !== null || !isBridged(event.session_id))) {
      session.sessionId = event.session_id;
      if (pendingPath !== null) {
        session.workspacePath = pendingPath;
        pendingPath = null;
      }
      // Follow the session: replay starts at the client's last seen seq,
      // so nothing from open (boundary/tier) is lost.
      client?.attach(event.session_id);
    }
    if (event.session_id !== session.sessionId) return;
    session.state = event.state;
    session.reason = event.reason ?? null;
    if (event.engine === "native" || event.engine === "grok") {
      session.engine = event.engine;
    }
    return;
  }

  // Remaining cases are session-scoped: ignore anything not ours.
  if (!("session_id" in event) || event.session_id !== session.sessionId) return;

  switch (event.type) {
    case "boundary_update":
      session.boundary = {
        writable_paths: event.writable_paths,
        allowed_commands: event.allowed_commands,
        network: event.network,
        spend_usd: event.spend_usd,
        wall_clock_hours: event.wall_clock_hours,
        max_iterations: event.max_iterations,
        source: event.source,
      };
      // TD-1709: an older daemon omits these; keeping the last known caps
      // beats standing the composer's early refusal down to nothing.
      if (event.attachments !== undefined) session.attachmentLimits = event.attachments;
      session.spendConfigured = event.spend_configured === true;
      session.configTrust = event.config_trust ?? null;
      session.folderTrust = event.folder_trust ?? null;
      if (session.folderTrust === null) session.folderTrustLocal = null;
      break;
    case "folder_trust_local":
      // Only for the chat this window shows; never written anywhere.
      session.folderTrustLocal = Object.fromEntries(event.files.map((f) => [f.path, f]));
      break;
    case "tier_state":
      session.tier = event.tier;
      session.tierOverride = event.override ?? null;
      session.modelSlugs = event.model_slugs;
      session.preset = event.preset ?? "";
      session.pendingPreset = event.pending_preset ?? null;
      session.hosts = event.hosts ?? {};
      session.fallbacks = event.fallbacks ?? {};
      session.planMode = event.plan ?? false;
      session.effort = event.effort ?? DEFAULT_EFFORT;
      session.fast = event.fast ?? false;
      session.fastAvailable = event.fast_available ?? false;
      session.fastNote = event.fast_note ?? "";
      session.ultracode = event.ultracode ?? false;
      session.ultracodeAvailable = event.ultracode_available ?? false;
      // An older peer (TD-5195) still reports the old sixth level: Max, switch on.
      if ((event.effort as string | undefined) === LEGACY_ULTRACODE) {
        session.effort = "max";
        session.ultracode = true;
      }
      session.vision = event.vision ?? false;
      session.visionSource = event.vision_source ?? "none";
      break;
    case "chat_permissions":
      session.permissions = event.permissions;
      break;
    case "user_turn":
    case "turn_retried":
    case "turn_resumed":
      session.turnActive = true;
      break;
    case "turn_complete":
      session.turnActive = false;
      break;
    case "context_usage":
      session.context = {
        tier: event.tier,
        used_tokens: event.used_tokens,
        context_window: event.context_window,
        compact_at: event.compact_at,
        model: event.model ?? null,
        fallback: event.fallback ?? 0,
      };
      break;
    case "cost_update":
      session.cost = {
        turn: event.turn_cost,
        session: event.session_cost,
        total: event.total_cost,
        classifier: event.classifier_cost,
        byTier: { ...event.cost_by_tier },
        unpriced: event.unpriced_calls ?? 0,
        unpricedModels: [...(event.unpriced_models ?? [])],
        fullReads: event.full_reads ?? [],
      };
      break;
  }
}

/** Ask the daemon to open a workspace (the title bar's picker action). */
export function openWorkspace(path: string): void {
  if (client?.openWorkspace(path) === false) return;
  pendingPath = path;
  void persistLastWorkspace(path);
  folderOpening(path);
}

/** Trust or decline the followed session's workspace config (TD-5113).
 *  Only this computer decides: a session on another computer is refused
 *  here, as the daemon would. False when nothing was sent. */
/** SECUX2-01: trust, or not, this chat's project's own instructions. */
export function decideFolderTrust(trust: boolean): boolean {
  if (session.sessionId === null || session.folderTrust === null || isBridged(session.sessionId)) return false;
  // Trust covers the text the card showed, file by file (review of TD-5380).
  const shown: Record<string, string> = {};
  for (const file of session.folderTrust.files) if (file.sha256) shown[file.path] = file.sha256;
  return client?.send({ type: "decide_folder_trust", session_id: session.sessionId, trust, shown }) ?? false;
}

export function decideWorkspaceTrust(accept: boolean): boolean {
  const trust = session.configTrust;
  if (session.sessionId === null || trust === null || isBridged(session.sessionId)) return false;
  return client?.send(trustMessage(session.sessionId, trust, accept)) ?? false;
}

/** Re-target this store at another live session (TD-1701 rail selection).
 *
 *  The rail knows the session's id, workspace, and last-reported state from
 *  `session_list`; the attach replay then repopulates everything the log
 *  carries (boundary, tier, cost, final state) — so session-derived fields
 *  reset here instead of showing the previous session's numbers under the
 *  new id. Attaching itself stays with the chat store, which owns the
 *  attach/detach pairing. No-op when the store already follows this id.
 */
export function focusSession(
  sessionId: string,
  state: SessionIndicator,
  workspacePath?: string,
): void {
  if (session.sessionId === sessionId) return;
  session.sessionId = sessionId;
  if (workspacePath !== undefined) {
    session.workspacePath = workspacePath;
    // The last workspace reopens here, so it is only ever a local path.
    if (!isBridged(sessionId)) void persistLastWorkspace(workspacePath);
  }
  session.state = state;
  session.reason = null;
  session.cost = { turn: 0, session: 0, total: 0, classifier: 0, byTier: {}, unpriced: 0, unpricedModels: [], fullReads: [] };
  session.boundary = null;
  session.spendConfigured = false;
  session.configTrust = null;
  session.folderTrust = null;
  session.folderTrustLocal = null;
  session.attachmentLimits = { ...DEFAULT_ATTACHMENT_LIMITS };
  session.tier = "brain";
  session.tierOverride = null;
  session.modelSlugs = {};
  session.engine = null;
  session.preset = "";
  session.hosts = {};
  session.fallbacks = {};
  session.planMode = false;
  session.permissions = "ask";
  session.effort = DEFAULT_EFFORT;
  session.fast = false;
  session.fastAvailable = false;
  session.fastNote = "";
  session.ultracode = false;
  session.ultracodeAvailable = false;
  session.pendingPreset = null;
  session.vision = false;
  session.visionSource = "none";
  session.turnActive = false;
  session.context = null;
  pendingPath = null;
}

/** Follow a session that moved to another project (TD-1715).
 *
 *  Only the workspace changes — same session, same conversation — so this is
 *  deliberately not `focusSession`, which resets the session-derived fields.
 *  Ignored unless the store is actually following that session. */
export function retargetWorkspace(sessionId: string, workspacePath: string): void {
  if (session.sessionId !== sessionId) return;
  session.workspacePath = workspacePath;
  if (!isBridged(sessionId)) void persistLastWorkspace(workspacePath);
}

/** The followed session's workspace when it is on this computer, else null
 *  (TD-5015). Everything that reads this computer's disk for "the
 *  workspace" (charter, commands, pins, instructions, memory files) binds
 *  through here, never through whether the path happens to exist here. */
export function localWorkspacePath(): string | null {
  if (isBridged(session.sessionId)) return null;
  return session.workspacePath;
}

/** True when the followed session lives on another computer. */
export function followingRemoteSession(): boolean {
  return isBridged(session.sessionId);
}

/** Pin a tier on the active session (a chip click). */
export function setTier(tier: "brain" | "worker" | "validator"): void {
  if (session.sessionId === null) return;
  client?.setTier(session.sessionId, tier);
}

/** Turn plan mode on or off. The composer reflects the next tier_state. */
export function setPlan(on: boolean): void {
  if (session.sessionId === null) return;
  client?.setPlan(session.sessionId, on);
}

/** Set whether this chat asks (TD-5586). True when it was sent; `chat_permissions` confirms. */
export function sendPermissions(permissions: ChatPermissions): boolean {
  if (session.sessionId === null) return false;
  return client?.setPermissions(session.sessionId, permissions) ?? false;
}

// The three below show a pick at once, but only one that was sent: with the
// engine away, the chat goes on as it was (ERRORS-05).

/** Pick the reasoning effort. The chip follows at once; tier_state confirms. */
export function setEffort(effort: EffortLevel): void {
  if (session.sessionId === null) return;
  if (client?.setEffort(session.sessionId, effort) === false) return;
  session.effort = effort;
}

/** Turn Fast on or off. The switch may move hardware: tier_state confirms, with a note. */
export function setFast(on: boolean): void {
  if (session.sessionId === null) return;
  if (client?.setFast(session.sessionId, on) === false) return;
  session.fastNote = on ? "Turning fast on…" : "Turning fast off…";
}

/** Turn Ultracode on or off. The row and chip follow at once; tier_state confirms. */
export function setUltracode(on: boolean): void {
  if (session.sessionId === null) return;
  if (client?.setUltracode(session.sessionId, on) === false) return;
  session.ultracode = on;
}

/** Retarget this session at a catalog preset. The composer follows tier_state. */
export function setSessionPreset(name: string): void {
  if (session.sessionId === null) return;
  client?.setSessionPreset(session.sessionId, name);
}

/** TD-5235: the picker's click. This chat moves to `name`, and unless
 *  `onlyThisChat`, new chats use it too. A chat on another computer keeps
 *  the older verb, which its hub forwards; that computer's default is its own. */
export function switchModel(name: string, opts: { onlyThisChat: boolean }): void {
  const sessionId = session.sessionId;
  if (sessionId === null) return;
  if (isBridged(sessionId)) {
    client?.setSessionPreset(sessionId, name);
    return;
  }
  client?.send({
    type: "switch_preset",
    name,
    session_id: sessionId,
    make_default: !opts.onlyThisChat,
  });
}

/** TD-5235: make `name` the model new chats use, leaving every open chat alone. */
export function useForNewChats(name: string): void {
  client?.send({ type: "switch_preset", name, make_default: true });
}

/** Display name for the workspace row: basename of the path. */
export function workspaceName(path: string): string {
  const parts = path.split(/[\\/]/).filter((p) => p.length > 0);
  return parts[parts.length - 1] ?? path;
}
