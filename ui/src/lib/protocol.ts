// TST Desk protocol types — hand-mirrored from core/tstd/protocol.py
// Field naming: snake_case matches the wire format (see DECISIONS.md §TD-204-1)

// ── Base ──────────────────────────────────────────────────────────────

export interface ClientMessage {
  type: string;
}

export interface DaemonEvent {
  type: string;
  seq: number;
  /** When the session's event log took it, Unix seconds (TD-5457). Kept on
   *  disk and in every replay; null or absent for an event logged before
   *  the daemon stamped them. */
  ts?: number | null;
}

// ── Client → Daemon ───────────────────────────────────────────────────

export interface Hello extends ClientMessage {
  type: "hello";
  token: string;
  version: number;
  /** Opt-ins (TD-5015, max 8). `"machines"` makes this connection a viewer:
   *  its session_list also carries other computers' rows and it gets
   *  `machine_list`. `"history"` (TD-5201) asks attach for
   *  `conversation_history` after `log_trimmed`. An older daemon ignores
   *  the field. */
  features?: string[];
}

/** First frame on a remote connection instead of hello (TD-5014): redeem a
 *  pairing code for this device's own key. The daemon answers `pair_ok` or a
 *  typed handshake error, then closes. */
export interface Pair extends ClientMessage {
  type: "pair";
  code: string;
  device_name: string;
  version: number;
  /** This phone's current device key when it is re-pairing, so the daemon
   *  drops the entry it replaces. Never a legacy remote-token. */
  replaces?: string | null;
  /** TD-5015: a hub pairing another computer sends "machine". Phones omit
   *  it (the daemon's default is "phone"). */
  kind?: "phone" | "machine";
}

export interface OpenWorkspace extends ClientMessage {
  type: "open_workspace";
  path: string;
  preset?: string | null;
  worktree?: boolean | null;
}

/** One text file riding along with a user_message (TD-1709).
 *
 *  `content_b64` carries the file's bytes, not a decode the client made first:
 *  the daemon answers "is this text?" itself, because a UI-only gate is no
 *  gate. Nothing else is declared — a client-stated size or mime type is a
 *  fact the daemon has to re-derive anyway. */
export interface Attachment {
  name: string;
  content_b64: string;
}

/** Attachment caps, from `.tst/config.yaml` via `boundary_update` (TD-1709).
 *  The composer refuses against these rather than a hardcoded guess. */
export interface AttachmentLimits {
  max_file_bytes: number;
  max_total_bytes: number;
  max_count: number;
}

export interface UserMessage extends ClientMessage {
  type: "user_message";
  session_id: string;
  content: string;
  // TD-1709: additive — a client that never sends one behaves as it did.
  // The daemon vets these against the workspace caps and refuses the whole
  // message if any one fails.
  attachments?: Attachment[];
  /** Send now mid-turn (TD-5112): join the running turn at its next
   *  tool-batch boundary. Omitted, or with no turn running, the message
   *  waits for a turn of its own. Additive: older daemons ignore it. */
  steer?: boolean;
  /** TD-5160: refuse with `session_busy` instead of queueing when the
   *  session already owes a turn (`tst run` sets it; the window does not). */
  only_if_idle?: boolean;
  /** False: end the turn with the server's error instead of waiting for a
   *  model server that is down (`tst run` sets it; the window does not). */
  wait_for_server?: boolean;
  /** TD-5508: this message's id, a lower-case UUID the window makes. The
   *  daemon answers `user_message_accepted` once the message is saved, and
   *  only confirms again when the same id comes back. Older daemons ignore
   *  it and answer nothing. */
  message_id?: string | null;
  /** TD-5534: this device's IANA time zone. The model is told the day and
   *  time the message was sent there. Omitted, the daemon's own is used. */
  timezone?: string | null;
}

/** Send a message a restart left held (TD-5155). `queued_id` names a row of
 *  the session's latest `queued_messages`. It starts a turn, so a drain hold
 *  refuses it like `user_message`. */
export interface SendQueued extends ClientMessage {
  type: "send_queued";
  session_id: string;
  queued_id: string;
}

/** Drop a message a restart left held, unsent (TD-5155). */
export interface RemoveQueued extends ClientMessage {
  type: "remove_queued";
  session_id: string;
  queued_id: string;
}

/** Where one diff comment points, and what it says (TD-5132). `path` is the
 *  absolute path of the diff's `+++ b/` header; `start_line`..`end_line`
 *  (from 1, inclusive) count lines of the file after that write. `id` is the
 *  window's own, echoed on the `user_turn` that carried it. */
/** One file a user message carried, as its chip shows it (CHAT-02). */
export interface TurnAttachment {
  name: string;
  size: number;
  document?: "pdf" | "docx" | "xlsx" | null;
}

export interface LineCommentAnchor {
  id: string;
  path: string;
  start_line: number;
  end_line: number;
  body: string;
  /** Seq of the `tool_result` whose diff the comment was made on, so the
   *  range is carried through writes made before the comment's turn. */
  base_seq?: number | null;
}

/** One comment as the window sends it: `lines` are the commented lines as
 *  the diff showed them, one per line of the range (TD-5132). */
export interface LineComment extends LineCommentAnchor {
  lines: string[];
}

/** Send the diff view's comments to the agent as one message (TD-5132).
 *  Refused whole, never in part; every refusal names `in_reply_to`. */
export interface SubmitLineComments extends ClientMessage {
  type: "submit_line_comments";
  session_id: string;
  comments: LineComment[];
}

/** Replace a past user turn and fork from there (TD-1708). */
/** TD-5530: run the failed last turn again, on the conversation as it is. */
export interface RetryTurn extends ClientMessage {
  type: "retry_turn";
  session_id: string;
}

export interface ForkFrom extends ClientMessage {
  type: "fork_from";
  session_id: string;
  user_index: number;
  content: string;
}

/**
 * Compact the conversation now (TD-5109). Without `user_index`, everything
 * before the latest user turn is summarized; with it, that turn and all
 * after it. `guidance` says what the summary should keep in view.
 */
export interface CompactContext extends ClientMessage {
  type: "compact_context";
  session_id: string;
  guidance?: string;
  user_index?: number;
}

/** Switch to another sibling at a forked user turn (TD-1708). */
export interface SetBranch extends ClientMessage {
  type: "set_branch";
  session_id: string;
  user_index: number;
  sibling_index: number;
}

/** What "Restore files to here" would undo for one user turn (TD-5125).
 *  `turn_id` is the turn's `user_turn` id. Answered on this connection with
 *  `files_restore_preview`; writes nothing. */
export interface PreviewRestoreFiles extends ClientMessage {
  type: "preview_restore_files";
  session_id: string;
  turn_id: string;
}

/** Measure a staged PDF, DOCX or XLSX for its chip (TD-5131). The daemon
 *  that owns the session extracts the text against that session's caps and
 *  answers on this connection with `attachment_extracted`. Stores nothing. */
export interface ExtractAttachment extends ClientMessage {
  type: "extract_attachment";
  session_id: string;
  /** The composer's own id, echoed on the answer. */
  request_id: string;
  attachment: Attachment;
}

/** Restore what a preview showed (TD-5125). `plan_id` is the preview's; a
 *  file or the branch changed since is `restore_stale`. Hand-edited files
 *  not named in `include_hand_edited` are left alone. */
export interface RestoreFiles extends ClientMessage {
  type: "restore_files";
  session_id: string;
  turn_id: string;
  plan_id: string;
  include_hand_edited?: string[];
}

/** Where a window's Approve or Deny came from (TD-5421): the card, or the OS
 *  notification's button. Recorded in the audit log; absent means the card. */
export type ApprovalVia = "card" | "os_notification";

export interface Approve extends ClientMessage {
  type: "approve";
  session_id: string;
  tool_call_id: string;
  via?: ApprovalVia | null;
}

export interface Deny extends ClientMessage {
  type: "deny";
  session_id: string;
  tool_call_id: string;
  reason?: string | null;
  via?: ApprovalVia | null;
}

export interface AlwaysAllow extends ClientMessage {
  type: "always_allow";
  session_id: string;
  tool_call_id: string;
}

/** One answer to an `ask_user` question (TD-5121): option labels picked
 *  (at most one unless the question is `multi_select`) and/or the
 *  person's own words. */
export interface QuestionAnswer {
  selected: string[];
  text: string;
}

/** Answer the questions an `ask_user` call parked, one answer per question
 *  in order, or decline them all (TD-5121). */
export interface AnswerQuestion extends ClientMessage {
  type: "answer_question";
  session_id: string;
  tool_call_id: string;
  answers: QuestionAnswer[];
  declined?: boolean;
}

/** Review the plan an `exit_plan_mode` call parked (TD-5123). `approve`
 *  ends plan mode and pins the plan; `plan`, when sent, is the person's
 *  edit and replaces the model's. `reject` keeps plan mode on. */
export interface ReviewPlan extends ClientMessage {
  type: "review_plan";
  session_id: string;
  tool_call_id: string;
  decision: "approve" | "reject";
  plan?: string | null;
  feedback?: string;
}

export interface ListPolicyRules extends ClientMessage {
  type: "list_policy_rules";
  session_id: string;
}

export interface RevokePolicyRule extends ClientMessage {
  type: "revoke_policy_rule";
  session_id: string;
  tool: string;
  args: string;
}

/** Turn skip-all approvals on or off (TD-804). Machine-wide, no session. */
export interface SetSkipAllApprovals extends ClientMessage {
  type: "set_skip_all_approvals";
  enabled: boolean;
}

/** Turn global memory on or off (TD-2603). Machine-wide, no session. */
export interface SetLoadGlobalMemory extends ClientMessage {
  type: "set_load_global_memory";
  enabled: boolean;
}

/** Turn coworker mode on or off (TD-2905). Machine-wide, no session. */
export interface SetCoworker extends ClientMessage {
  type: "set_coworker";
  enabled: boolean;
}

/** Computer-use glow / cursor / real-display overlay (TD-3402). */
export interface SetCuIndicators extends ClientMessage {
  type: "set_cu_indicators";
  glow: boolean;
  agent_cursor: boolean;
  show_on_real_display: boolean;
}

/** SECUX2-01: trust (or not) this chat's project's own instructions. */
export interface DecideFolderTrust extends ClientMessage {
  type: "decide_folder_trust";
  session_id: string;
  trust: boolean;
  /** The card's files and the hash of the text shown for each (review of
   *  TD-5380): only a file still holding that text is trusted. */
  shown?: Record<string, string>;
}

/** SECUX2-01: forget a folder's trust. Answered with setup_state. */
export interface RevokeFolderTrust extends ClientMessage {
  type: "revoke_folder_trust";
  folder: string;
}

/** SETMODEL-04: put config.yaml's last working copy back. Answered with setup_state. */
export interface RestoreLastGoodConfig extends ClientMessage {
  type: "restore_last_good_config";
}

/** Background vs full-control computer use, denylist, master switch (TD-4830). */
export interface SetCuPolicy extends ClientMessage {
  type: "set_cu_policy";
  enabled: boolean;
  mode: "background" | "full_control";
  unhide_on_finish: boolean;
  denied_apps: string[];
}

/** Judgment-seam feature toggles (TD-708/709/710/711 dev). Machine-wide. */
export interface SetJudgments extends ClientMessage {
  type: "set_judgments";
  verification: boolean;
  semantic_breaker: boolean;
  candidate_selection: boolean;
  confidence_threshold: number;
  max_state_chars: number;
  backend: "worker" | "typesafe";
  /** Which stored credential feeds the TypeSafe connector. Null keeps it. */
  typesafe_credential?: string | null;
}

/** Turn Tailscale remote attach on or off (TD-3603). Machine-wide, no session. */
export interface SetRemoteAttach extends ClientMessage {
  type: "set_remote_attach";
  enabled: boolean;
}

/** New phone token (TD-5005). Drops remote clients; the token never crosses the wire. */
export interface RotateRemoteToken extends ClientMessage {
  type: "rotate_remote_token";
}

/** Show a pairing code for a new phone (TD-5014). Loopback only; replies pairing_code. */
export interface StartPairing extends ClientMessage {
  type: "start_pairing";
}

/** Drop the active pairing code (TD-5014). Loopback only; replies setup_state. */
export interface CancelPairing extends ClientMessage {
  type: "cancel_pairing";
}

/** Forget one paired device and close only its connections (TD-5014). From
 *  loopback, any device; from a remote peer, only the device it signed in as. */
export interface RemoveRemoteDevice extends ClientMessage {
  type: "remove_remote_device";
  device_id: string;
  /** TD-5279: also remove the MCP servers this device added or changed. Computer only. */
  remove_added?: boolean;
}

/** Read MCP servers out of pasted JSON (TD-5253). Saves nothing. */
export interface PreviewMcpImport extends ClientMessage {
  type: "preview_mcp_import";
  text: string;
}

export interface McpImportChoice {
  source_name: string;
  id: string;
  allow_remote?: boolean;
  /** Values the preview asked for, by name. They go to the keychain. */
  inputs?: Record<string, string>;
}

/** Save the chosen servers from the same pasted JSON (TD-5253). */
export interface ImportMcpServers extends ClientMessage {
  type: "import_mcp_servers";
  text: string;
  servers: McpImportChoice[];
}

/** Stop one background worker (TD-5299). Its siblings run on. */
export interface WorkerStop extends ClientMessage {
  type: "worker_stop";
  session_id: string;
  worker_id: string;
}

/** Dismiss the agent's schedule proposal (TD-5263). Nothing is scheduled. */
export interface DismissScheduleProposal extends ClientMessage {
  type: "dismiss_schedule_proposal";
  session_id: string;
  proposal_id: string;
}

/** Switch what a paired phone may change (TD-5279). Loopback only; a phone
 *  can never send it. No `expires_in_seconds` means until switched off. */
export interface SetPhonePermission extends ClientMessage {
  type: "set_phone_permission";
  capability: string;
  enabled: boolean;
  expires_in_seconds?: number | null;
}

/** Give one paired device full trust, or take it away (TD-5441). Loopback
 *  only: no phone or computer can send it, one with full trust included.
 *  Acked with `setup_state`; `bad_request` for an unknown device or another
 *  computer, `device_trust_failed` when the file cannot be written. */
export interface SetDeviceTrust extends ClientMessage {
  type: "set_device_trust";
  device_id: string;
  full_trust: boolean;
}

/** Pair another computer (TD-5015). Loopback only; runs as a task, answered
 *  by a pushed `machine_list` or an `error` (pair_failed, pair_locked,
 *  machine_unreachable, not_tailscale, machine_limit, machine_busy,
 *  keychain_locked). The code is never echoed back. */
export interface AddMachineByLink extends ClientMessage {
  type: "add_machine";
  link: string;
}

export interface AddMachineByCode extends ClientMessage {
  type: "add_machine";
  host: string;
  port: number;
  code: string;
}

export type AddMachine = AddMachineByLink | AddMachineByCode;

/** Forget a paired computer (TD-5015). Loopback only; replies machine_list. */
export interface RemoveMachine extends ClientMessage {
  type: "remove_machine";
  machine: string;
}

/** The paired computers (TD-5015). Loopback and viewers; replies machine_list. */
export interface ListMachines extends ClientMessage {
  type: "list_machines";
}

/** Dial a computer now, resetting its backoff (TD-5015). Loopback only. */
export interface ReconnectMachine extends ClientMessage {
  type: "reconnect_machine";
  machine: string;
}

/** Pin or unpin a workspace on the Projects list (TD-2806). */
export interface SetWorkspacePin extends ClientMessage {
  type: "set_workspace_pin";
  path: string;
  pinned: boolean;
}

export interface Resume extends ClientMessage {
  type: "resume";
  session_id: string;
}

export interface Cancel extends ClientMessage {
  type: "cancel";
  session_id: string;
}

/** Stop the in-flight turn. The session stays open (TD-5003). */
export interface StopTurn extends ClientMessage {
  type: "stop_turn";
  session_id: string;
}

export interface RunVerify extends ClientMessage {
  type: "run_verify";
  session_id: string;
}

export interface DenyVerify extends ClientMessage {
  type: "deny_verify";
  session_id: string;
}

export interface Attach extends ClientMessage {
  type: "attach";
  session_id: string;
  from_seq: number;
}

export interface Detach extends ClientMessage {
  type: "detach";
  session_id: string;
}

export interface SetTier extends ClientMessage {
  type: "set_tier";
  session_id: string;
  tier: "brain" | "worker" | "validator";
}

/** Reasoning effort, as sent on the wire (`xhigh` is the picker's "Extra").
 *  Ultracode is a switch of its own (TD-5195), not a level; an older peer's
 *  effort "ultracode" means Max with the switch on. */
export type EffortLevel = "low" | "medium" | "high" | "xhigh" | "max";

/** Pick the session's reasoning effort. Acked with tier_state. */
export interface SetEffort extends ClientMessage {
  type: "set_effort";
  session_id: string;
  effort: EffortLevel;
  /** Also set the Ultracode switch; null or omitted leaves it alone. This
   *  window sends set_ultracode instead and never sets it. */
  ultracode?: boolean | null;
}

/** Turn the model's Fast mode on or off (TD-5176). Acked with tier_state. */
export interface SetFast extends ClientMessage {
  type: "set_fast";
  session_id: string;
  on: boolean;
}

/** Turn the session's Ultracode switch on or off (TD-5195). Works with any
 *  effort; applies from the next turn. Acked with tier_state. */
export interface SetUltracode extends ClientMessage {
  type: "set_ultracode";
  session_id: string;
  on: boolean;
}

/** Turn plan mode (brain lock) on or off (TD-4603). */
export interface SetPlan extends ClientMessage {
  type: "set_plan";
  session_id: string;
  on: boolean;
}

/** Retarget this session at a catalog preset (TD-1721). Refused mid-turn.
 *  Does not write Settings. Acked with session_list. */
export interface SetSessionPreset extends ClientMessage {
  type: "set_session_preset";
  session_id: string;
  name: string;
}

export interface GetInstructionStack extends ClientMessage {
  type: "get_instruction_stack";
  session_id: string;
}

/** Ask for the session's active hooks and their last runs (TD-5134). */
export interface GetHooks extends ClientMessage {
  type: "get_hooks";
  session_id: string;
}

/** List a workspace's Instructions files (TD-2802). Human path. */
export interface ListInstructions extends ClientMessage {
  type: "list_instructions";
  workspace_path: string;
}

/** List a workspace's slash commands (TD-4501). Human path. */
export interface ListCommands extends ClientMessage {
  type: "list_commands";
  workspace_path: string;
}

/** List a workspace's Memory files (TD-2601). Human path. */
export interface ListMemory extends ClientMessage {
  type: "list_memory";
  workspace_path: string;
}

/** Save an edit from the Memory pane (TD-2602). Human path, never a tool. */
export interface SaveMemory extends ClientMessage {
  type: "save_memory";
  workspace_path: string;
  path: string;
  content: string;
}

/** Create a `.tst/rules/` file (TD-2802). Human path, never a tool. */
export interface CreateRule extends ClientMessage {
  type: "create_rule";
  workspace_path: string;
  name: string;
}

/** Load a workspace's signed charter (TD-4002). Human path. */
export interface GetCharter extends ClientMessage {
  type: "get_charter";
  workspace_path: string;
}

/** Spec §12.4 charter fields. Same names as `tstd.autonomy.charter.Charter`. */
export type CharterNetwork = "deny" | string[];

export interface CharterBoundary {
  writable_paths: string[];
  allowed_commands: string[];
  network: CharterNetwork;
}

export interface CharterCaps {
  spend_usd: number;
  wall_clock_hours: number;
  max_iterations: number;
  /** MiB one shell command may use (TD-5116). Unset or null: the workspace's
   *  `caps.shell_memory_mb`, else half of the machine's RAM. */
  shell_memory_mb?: number | null;
}

export interface CharterFields {
  objective: string;
  definition_of_done: string[];
  source_of_truth: string[];
  boundary: CharterBoundary;
  caps: CharterCaps;
  stop_conditions: string[];
}

/** Write the charter as the human (TD-4002). Never a tool. Does not commit. */
export interface SaveCharter extends ClientMessage {
  type: "save_charter";
  workspace_path: string;
  charter: Record<string, unknown>;
  notes?: string;
}

/** Sign the charter and start an autonomous run (TD-4003). Human path. */
export interface StartAutonomy extends ClientMessage {
  type: "start_autonomy";
  workspace_path: string;
  charter?: Record<string, unknown> | null;
  notes?: string;
}

export interface ListPins extends ClientMessage {
  type: "list_pins";
  workspace_path: string;
}

export interface AddPin extends ClientMessage {
  type: "add_pin";
  workspace_path: string;
  path: string;
}

export interface RemovePin extends ClientMessage {
  type: "remove_pin";
  workspace_path: string;
  path: string;
}

/** Accept a distill proposal as proposed (TD-2401). */
export interface MemoryAccept extends ClientMessage {
  type: "memory_accept";
  session_id: string;
  proposal_id: string;
}

export interface MemoryFileEdit {
  path: string;
  content: string;
}

/** Accept a distill proposal with edited bytes (TD-2401). */
export interface MemoryEdit extends ClientMessage {
  type: "memory_edit";
  session_id: string;
  proposal_id: string;
  files: MemoryFileEdit[];
}

/** Reject a distill proposal. Writes nothing. */
export interface MemoryReject extends ClientMessage {
  type: "memory_reject";
  session_id: string;
  proposal_id: string;
}

/** Write an agent-proposed steering edit as proposed (TD-5140). Loopback only. */
export interface SteeringAccept extends ClientMessage {
  type: "steering_accept";
  session_id: string;
  proposal_id: string;
}

/** Write an agent-proposed steering edit with the user's own text (TD-5140). */
export interface SteeringEdit extends ClientMessage {
  type: "steering_edit";
  session_id: string;
  proposal_id: string;
  content: string;
}

/** Reject an agent-proposed steering edit. Writes nothing; logged (TD-5140). */
export interface SteeringReject extends ClientMessage {
  type: "steering_reject";
  session_id: string;
  proposal_id: string;
}

/** Run distill for this session (TD-2302). Not a kill. */
export interface EndSession extends ClientMessage {
  type: "end_session";
  session_id: string;
}

export interface Shutdown extends ClientMessage {
  type: "shutdown";
}

/** Let open turns finish ahead of a restart (TD-5023). Loopback only; sent by
 *  `tst drain`, not the window. New local turns get `daemon_draining` while
 *  the daemon waits up to `timeout_s` for open ones, then for `hold_s` more.
 *  0/0 releases the hold. Answered with `drain_result`. */
export interface Drain extends ClientMessage {
  type: "drain";
  /** 0..600, default 30. */
  timeout_s?: number;
  /** 0..600, default 120. */
  hold_s?: number;
}

export interface ListSessions extends ClientMessage {
  type: "list_sessions";
}

/** Search what this computer's sessions said (TD-5129). Answer:
 *  session_search_results, from the daemon's local full-text index. */
export interface SearchSessions extends ClientMessage {
  type: "search_sessions";
  /** Up to 500 characters. */
  query: string;
  /** 1..200, default 50. */
  limit?: number;
}

/** Create a fresh session in an existing session's workspace (TD-1701).
 *  `session_id` is the anchor — the daemon replies with the new session's
 *  first event (session_state), exactly like open_workspace. */
export interface NewSession extends ClientMessage {
  type: "new_session";
  session_id: string;
  /** TD-5235: the catalog entry the new chat opens on, with its engine.
   *  Omitted: the model new chats use. */
  preset?: string | null;
}

/** File a session away, or restore it (TD-1715). Filing, never killing: an
 *  archived session keeps its loop, its log, and any turn in flight. The
 *  daemon answers with a refreshed session_list. */
export interface ArchiveSession extends ClientMessage {
  type: "archive_session";
  session_id: string;
  archived: boolean;
}

/** Star or unstar a session on this machine (TD-3003). Metadata only;
 *  allowed mid-turn. The daemon answers with a refreshed session_list. */
export interface SetSessionStar extends ClientMessage {
  type: "set_session_star";
  session_id: string;
  starred: boolean;
}

/** Destroy a session and its event log (TD-1715) — irreversible, so the rail
 *  confirms first. Refused with `session_busy` while a turn is in flight. */
export interface DeleteSession extends ClientMessage {
  type: "delete_session";
  session_id: string;
}

/** Move to project (TD-1715): reassign the session's workspace. The session
 *  and its event log survive; the agent's cwd and boundary root change on the
 *  next turn. Refused with `session_busy` while a turn is in flight. */
export interface MoveSession extends ClientMessage {
  type: "move_session";
  session_id: string;
  workspace_path: string;
}

/** Rename a session, or restore its auto-title (TD-3002). Empty or
 *  whitespace-only title means restore. Metadata only; allowed mid-turn.
 *  The daemon answers with a refreshed session_list. */
export interface RenameSession extends ClientMessage {
  type: "rename_session";
  session_id: string;
  title: string;
}

/** Close a session's git worktree (TD-5126). No `action` asks: an unchanged
 *  worktree is removed, a changed one is refused with `worktree_has_changes`
 *  so the row can offer keep, merge back or remove. Answered with
 *  session_list; the session then works in its folder. */
export interface CloseWorktree extends ClientMessage {
  type: "close_worktree";
  session_id: string;
  action?: "keep" | "merge" | "remove" | null;
}

// ── Onboarding (TD-1101 first-run wizard) ────────────────────────────

export interface GetSetupState extends ClientMessage {
  type: "get_setup_state";
}

export interface SetApiKey extends ClientMessage {
  type: "set_api_key";
  api_key: string;
  // TD-1717: catalog id (default openrouter) and optional display name.
  credential?: string | null;
  name?: string | null;
  // TD-1722: OpenAI-compatible host this key talks to. Omitted leaves
  // or inherits; empty clears so the preset URL stays in charge.
  base_url?: string | null;
}

// TD-1102: key removable from settings. Acked with a fresh setup_state
// (has_api_key flips false), same pattern as set_api_key.
// `provider` is the credential id (kept for the existing wire).
export interface DeleteApiKey extends ClientMessage {
  type: "delete_api_key";
  provider?: string;
}

// TD-5172 "Add a model": list what an OpenAI-compatible server offers.
// `api_key` is the key the user typed (sent only to `base_url`, never
// stored by this call); `credential` names a stored key instead.
export interface ListEndpointModels extends ClientMessage {
  type: "list_endpoint_models";
  base_url: string;
  api_key?: string | null;
  credential?: string | null;
}

// TD-5180 "Find models on this computer": ask the loopback servers listed
// in config `local_servers` for their /models. Sent only on a click.
export interface ScanLocalServers extends ClientMessage {
  type: "scan_local_servers";
}

// TD-5172: write a single-model preset (all three roles on one model),
// store a typed key in the keychain, and make it active. Acked with
// setup_state.
export interface AddModel extends ClientMessage {
  type: "add_model";
  label: string;
  description?: string;
  base_url: string;
  slug: string;
  api_key?: string | null;
  credential?: string | null;
  context_window?: number | null;
  input_price?: number | null;
  output_price?: number | null;
  // TD-5526: the server's prices for reading and storing cached input.
  cache_read_price?: number | null;
  cache_write_price?: number | null;
}

// TD-5172: one short test message to a preset's model (default: active).
export interface TestModel extends ClientMessage {
  type: "test_model";
  preset?: string | null;
}

export interface ValidateApiKey extends ClientMessage {
  type: "validate_api_key";
  // TD-1106: when present, the typed key is checked directly instead of
  // the stored one — validation never depends on keychain state.
  api_key?: string | null;
  // TD-1717: which named key to probe when more than one is stored.
  credential?: string | null;
}

// TD-1717: create or rename a catalog row without touching the secret.
export interface SetCredential extends ClientMessage {
  type: "set_credential";
  name: string;
  credential?: string | null;
  // TD-1722: host this key talks to. Omitted leaves an existing host;
  // empty clears it so the preset URL stays in charge.
  base_url?: string | null;
}

export interface DeleteCredential extends ClientMessage {
  type: "delete_credential";
  credential: string;
}

export interface SetTierCredential extends ClientMessage {
  type: "set_tier_credential";
  preset: string;
  tier: string;
  credential: string;
}

/** Create or replace one listed MCP server (TD-4403). Command is argv
 *  tokens only — there is no env or headers field; the daemon keeps the
 *  server's existing ones (TD-5110). Acked with setup_state. */
export interface SetMcpServer extends ClientMessage {
  type: "set_mcp_server";
  id: string;
  transport: "stdio" | "http";
  command?: string[];
  url?: string;
  enabled?: boolean;
}

/** Remove one listed MCP server (TD-4403). Unknown id is a typed error. */
export interface DeleteMcpServer extends ClientMessage {
  type: "delete_mcp_server";
  id: string;
}

/** Store one env var (stdio) or header (http) of a listed MCP server in the
 *  keychain (TD-5110). config.yaml gets only `keychain:<entry>`; the value
 *  never comes back in any event. Acked with setup_state. */
export interface SetMcpSecret extends ClientMessage {
  type: "set_mcp_secret";
  server_id: string;
  target: "env" | "header";
  name: string;
  value: string;
}

/** Remove one env var or header from a listed MCP server, and its keychain
 *  item (TD-5110). Acked with setup_state. */
export interface DeleteMcpSecret extends ClientMessage {
  type: "delete_mcp_secret";
  server_id: string;
  target: "env" | "header";
  name: string;
}

// TD-1703: name the model one tier of one preset uses. Deliberately narrow
// rather than a general config write — a message carrying only a tier and a
// slug cannot smuggle a secret into config.yaml. Acked with a fresh
// setup_state, same pattern as set_preset.
/** Set or clear this workspace's spend budget. Null clears. Acked with boundary_update. */
export interface SetSpendCap extends ClientMessage {
  type: "set_spend_cap";
  session_id: string;
  spend_usd: number | null;
}

/** Trust or decline the workspace's loosening `.tst/config.yaml` (TD-5113).
 *  `sha256` is the hash the card showed; a changed file is refused with
 *  `workspace_config_changed`. Acked with `boundary_update`. Loopback only. */
export interface TrustWorkspaceConfig extends ClientMessage {
  type: "trust_workspace_config";
  session_id: string;
  sha256: string;
  trust: boolean;
}

/** SETMODEL-02: give one role its own entry where it shares one. */
export interface SplitSharedRole extends ClientMessage {
  type: "split_shared_role";
  preset: string;
  tier: string;
}

export interface SetTierSlug extends ClientMessage {
  type: "set_tier_slug";
  preset: string;
  tier: string;
  slug: string;
}

/** TD-5189: set one tier's context window by hand. Acked with setup_state. */
export interface SetTierContextWindow extends ClientMessage {
  type: "set_tier_context_window";
  preset: string;
  tier: string;
  context_window: number;
}

/** TD-5526: turn prompt caching for one tier on or off. Acked with setup_state. */
export interface SetPromptCache extends ClientMessage {
  type: "set_prompt_cache";
  preset: string;
  tier: string;
  on: boolean;
}

/** TD-5185: re-read prices and limits from each tier's host and write them
 *  to config.yaml. `tier` omitted means every tier. Acked with setup_state. */
export interface RefreshModelCards extends ClientMessage {
  type: "refresh_model_cards";
  preset: string;
  tier?: string | null;
}

export interface SetPreset extends ClientMessage {
  type: "set_preset";
  name: string;
}

// TD-5237: copy a catalog entry under a new label. The daemon derives the
// new entry's key and writes every role out in full. Acked with setup_state.
export interface DuplicatePreset extends ClientMessage {
  type: "duplicate_preset";
  source: string;
  label: string;
}

// TD-5237: a new label for an entry. Its key never changes. `description`
// omitted keeps the stored one; empty removes it. Acked with setup_state.
export interface SetPresetLabel extends ClientMessage {
  type: "set_preset_label";
  name: string;
  label: string;
  description?: string | null;
}

// TD-5235: one switch. `session_id` switches that chat (now, or when its
// running turn completes); `make_default` also makes it the model new chats
// use. Checked whole before anything changes. Acked with setup_state when
// the default changed, else session_list.
export interface SwitchPreset extends ClientMessage {
  type: "switch_preset";
  name: string;
  session_id?: string | null;
  make_default?: boolean;
}

// TD-5241: ask for one model's roles, to edit it in Settings → Model.
// Read-only. Answered with preset_roles.
export interface GetPresetRoles extends ClientMessage {
  type: "get_preset_roles";
  name: string;
}

// TD-5240: ask whether each model on the picker can run right now. Sent
// when the picker opens. Answered with preset_readiness.
export interface CheckPresets extends ClientMessage {
  type: "check_presets";
}

// TD-5258: put the Grok CLI on the model list as an entry that is
// `engine: grok` and names no model or key. Refused when the CLI is not
// found or an entry already names the Grok engine. Acked with setup_state.
export interface AddGrokPreset extends ClientMessage {
  type: "add_grok_preset";
  label?: string;
}

// TD-5237: remove a catalog entry. This computer's window only. A chat
// already on it keeps its model until switched. Acked with setup_state.
export interface DeletePreset extends ClientMessage {
  type: "delete_preset";
  name: string;
}

/** Pick native TST loop or Grok Build ACP for new sessions. */
export interface SetEngine extends ClientMessage {
  type: "set_engine";
  kind: "native" | "grok";
}

/** Turn hold-to-talk dictation on or off (TD-4701). Acked with setup_state. */
export interface SetVoice extends ClientMessage {
  type: "set_voice";
  enabled: boolean;
}

/** Send a hold-to-talk clip when a transcription endpoint is configured. */
export interface Transcribe extends ClientMessage {
  type: "transcribe";
  audio_b64: string;
  mime?: string;
}

/** Download the read-aloud voice (TD-5509). Answered with read_aloud_state. */
export interface InstallReadAloud extends ClientMessage {
  type: "install_read_aloud";
}

/** Speak one sentence (TD-5509). Answered with read_aloud_audio, in the order asked. */
export interface ReadAloudRequest extends ClientMessage {
  type: "read_aloud";
  /** This window's own; it comes back with the audio. */
  id: string;
  text: string;
}

/** Forget the sentences asked for and not yet answered (TD-5509). No reply. */
export interface StopReadAloud extends ClientMessage {
  type: "stop_read_aloud";
}

/** Save email settings (TD-3820, TD-4854). Acked with setup_state. Secrets are keychain-only. */
export interface SetEmailNotify extends ClientMessage {
  type: "set_email_notify";
  enabled?: boolean;
  /** smtp, microsoft, or google (TD-4853, TD-4854). Omitted means smtp. */
  method?: "smtp" | "microsoft" | "google";
  host?: string;
  port?: number;
  security?: "starttls" | "tls";
  username?: string;
  from_address?: string;
  /** Written to the keychain. Null or "" leaves the stored password alone. */
  password?: string | null;
  /** Desktop client secret. Null or "" leaves the stored secret alone. Never echoed. */
  google_client_secret?: string | null;
}

/** Send one short test (TD-3820). Acked with email_test_result. */
export interface TestEmail extends ClientMessage {
  type: "test_email";
  to?: string;
}

// ── Settings → Configuration (TD-5203) ────────────────────────────────

export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };

/** One step of a config.yaml key path: a mapping key, or a list position. */
export type ConfigPathPart = string | number;

export type ConfigKind =
  | "bool"
  | "int"
  | "float"
  | "str"
  | "enum"
  | "list"
  | "map"
  | "object"
  | "json"
  | "union"
  | "secrets";

/** What one config value is (config_editor_wire.ConfigNode). */
export interface ConfigNode {
  kind: ConfigKind;
  /** object: the model it holds, a key of ConfigEditor.defs. */
  ref: string | null;
  nullable: boolean;
  title: string;
  description: string;
  unit: string;
  default: JsonValue;
  has_default: boolean;
  /** False: shown, never written here; `note` says where it is edited. */
  editable: boolean;
  resettable: boolean;
  multiline: boolean;
  note: string;
  minimum: number | null;
  maximum: number | null;
  exclusive_minimum: number | null;
  exclusive_maximum: number | null;
  min_length: number | null;
  max_length: number | null;
  choices: JsonValue[];
  /** The keys of the map at this path are the choices (a model, a key). */
  choices_from: string[];
  items: ConfigNode | null;
  entries: ConfigNode | null;
  variants: ConfigNode[];
  addable: boolean;
  removable: boolean;
  add_note: string;
  remove_note: string;
}

export interface ConfigField {
  name: string;
  required: boolean;
  node: ConfigNode;
}

export interface ConfigModelDef {
  name: string;
  fields: ConfigField[];
  /** What the add form asks for when this model is a new entry. */
  add_fields: string[];
  /** `{}` is a valid instance, so a new one needs no form. */
  empty_ok: boolean;
}

export interface ConfigEdit {
  action: "set" | "reset";
  path: ConfigPathPart[];
}

/** Every config.yaml key, as schema and values. Loopback only. */
export interface GetConfigEditor extends ClientMessage {
  type: "get_config_editor";
}

/** Write one value. Acked with config_editor, refused with config_value_rejected. */
export interface SetConfigValue extends ClientMessage {
  type: "set_config_value";
  path: ConfigPathPart[];
  value: JsonValue;
  /** The config_editor version the edit was made against. */
  version?: string;
}

/** Put one key back to its default, or remove a list item or map entry. */
export interface ResetConfigValue extends ClientMessage {
  type: "reset_config_value";
  path: ConfigPathPart[];
  version?: string;
}

/** Start GitHub device flow (TD-4852). Acked with github_status. */
export interface GithubConnect extends ClientMessage {
  type: "github_connect";
}

/** Delete the GitHub keychain item (TD-4852). Acked with github_status. */
export interface GithubDisconnect extends ClientMessage {
  type: "github_disconnect";
}

/** Start Microsoft sign-in (TD-4853). Acked with microsoft_status. */
export interface MicrosoftConnect extends ClientMessage {
  type: "microsoft_connect";
}

/** Delete the Microsoft keychain item (TD-4853). Acked with microsoft_status. */
export interface MicrosoftDisconnect extends ClientMessage {
  type: "microsoft_disconnect";
}

/** Start Google sign-in (TD-4854). Acked with google_status. */
export interface GoogleConnect extends ClientMessage {
  type: "google_connect";
}

/** Delete the Google token keychain item (TD-4854). Acked with google_status. */
export interface GoogleDisconnect extends ClientMessage {
  type: "google_disconnect";
}

export interface SetGrokMode extends ClientMessage {
  type: "set_grok_mode";
  session_id: string;
  mode: string;
}

export interface RunGrokCommand extends ClientMessage {
  type: "run_grok_command";
  session_id: string;
  name: string;
  argument?: string;
}

export interface ListGrokSessions extends ClientMessage {
  type: "list_grok_sessions";
}

export interface OpenInTerminal extends ClientMessage {
  type: "open_in_terminal";
  session_id: string;
}

export interface ApproveGrokPlan extends ClientMessage {
  type: "approve_grok_plan";
  session_id: string;
  comment?: string;
}

export interface ListGrokExtensions extends ClientMessage {
  type: "list_grok_extensions";
}

// ── Diagnostics (TD-1104 doctor) ─────────────────────────────────────

export interface RunDiagnostics extends ClientMessage {
  type: "run_diagnostics";
}

// TD-1706: ask for the audit store's usage rollups. Connection-scoped —
// the audit database spans every session, so it carries no session id.
/** TD-5399: what a backup of a newer version's data would take. */
export interface PlanDataBackup extends ClientMessage {
  type: "plan_data_backup";
}

/** TD-5399: copy the data folder whole, verify it, then carry on with this version. */
export interface ContinueWithBackup extends ClientMessage {
  type: "continue_with_backup";
}

export interface GetUsage extends ClientMessage {
  type: "get_usage";
}

// TD-1706: write the model-call records to a file. Format only — the
// destination is the daemon's own exports directory, deliberately not a
// client-supplied path, so this cannot become a "write anywhere" verb.
export interface ExportUsage extends ClientMessage {
  type: "export_usage";
  format: "jsonl" | "csv";
}

// TD-5421: the Audit view. Every row kind in one flat shape; what only one
// kind has is in `detail`. TD-5423 adds `worker_id` and `parent_call_id`.
export type AuditKind =
  | "tool_call"
  | "approval"
  | "decision"
  | "judgment"
  | "hook_run"
  | "network_egress"
  | "model_call";

/** What to show; set fields all have to match. `since` is inclusive and
 *  `until` exclusive, in Unix seconds. `approver` matches part of the
 *  approver's device kind or name; `allowed_by` part of the allow list entry. */
export interface AuditFilters {
  kinds?: AuditKind[];
  session_id?: string | null;
  tool?: string | null;
  decision_class?: "A" | "B" | "C" | null;
  decision?: string | null;
  approver?: string | null;
  allowed_by?: string | null;
  since?: number | null;
  until?: number | null;
}

export interface AuditRow {
  /** audit.db, a kept (set-aside) file, the kept writes, or this run's in-memory log. */
  source: string;
  kind: AuditKind;
  id: number;
  ts: number;
  session_id: string;
  tool: string | null;
  decision_class: "A" | "B" | "C" | null;
  decision: string | null;
  /** The shell allow list entries that let a tool call run without asking. */
  allowed_by: string | null;
  /** A tool call's approval, or an approval row's own (TD-5421). */
  approval_outcome: string | null;
  /** window, os_notification, cli, phone, paired_computer, remote_token, tst_desk. */
  approver_kind: string | null;
  /** The device's display name or id, where the kind does not say it all. */
  approver: string | null;
  approval_ts: number | null;
  tool_call_id: string | null;
  /** TD-5423: a delegate, workflow task or checker child's run, on its tool
   *  calls, decisions and model calls; null for the session's own rows. */
  worker_id?: string | null;
  /** TD-5423: the `delegate` or `workflow` call that started that child. */
  parent_call_id?: string | null;
  /** TD-5423: on a `delegate` or `workflow` call's own row, the runs it
   *  started, their `worker_id` values separated by spaces. */
  spawned_runs?: string | null;
  summary: string;
  detail: Record<string, string | number | null>;
}

/** TD-5420's hash chain check, in Doctor's words. */
export interface AuditChainCheck {
  status: "ok" | "broken" | "unsigned" | "unchecked";
  detail: string;
  first_bad: string | null;
  rows_checked: number;
  unsigned: number;
  unchecked: number;
  set_aside: string[];
  /** The files the rows came from that this check covered (audit.db). */
  checked_sources: string[];
  /** The files the rows came from that no check covers (a kept file, writes
   *  kept in memory, audit.db read by a run in memory): never "ok" with any. */
  unchecked_sources: string[];
  checked_at: string;
}

/** One page of the audit log (TD-5421). Loopback-only: a phone is refused. */
export interface GetAuditRows extends ClientMessage {
  type: "get_audit_rows";
  filters?: AuditFilters;
  /** The previous page's `next_cursor`; absent for the first page. */
  cursor?: string | null;
  page_size?: number;
}

/** Write the filtered rows, headed by the chain check, to the daemon's exports folder. */
export interface ExportAudit extends ClientMessage {
  type: "export_audit";
  format: "jsonl" | "csv";
  filters?: AuditFilters;
}

/** TD-5425: ask what a support bundle will hold; loopback-only. */
export interface PlanSupportBundle extends ClientMessage {
  type: "plan_support_bundle";
}

/** TD-5425: save the bundle that plan showed, to the daemon's exports folder; loopback-only. */
export interface SaveSupportBundle extends ClientMessage {
  type: "save_support_bundle";
  plan_id: string;
}

/** List artifacts persisted with a session (TD-3201). */
export interface ListArtifacts extends ClientMessage {
  type: "list_artifacts";
  session_id: string;
}

/** Open one artifact by id (TD-3201). Unknown id is a typed error. */
export interface OpenArtifact extends ClientMessage {
  type: "open_artifact";
  session_id: string;
  artifact_id: string;
}

/** Read part of a file the agent sent (TD-5143), by id only. Answered with
 *  artifact_chunk. artifact_id is 32 lowercase hex; length is 1..524288. */
export interface ReadArtifactChunk extends ClientMessage {
  type: "read_artifact_chunk";
  session_id: string;
  artifact_id: string;
  offset: number;
  length?: number;
}

/** Ask the session browser what is at a CSS-pixel point (TD-3403). */
export interface DesignHitTest extends ClientMessage {
  type: "design_hit_test";
  session_id: string;
  x: number;
  y: number;
}

/** Re-probe computer-use OS permissions / integrity (TD-3302, TD-3303). Connection-scoped. */
export interface CheckCuPermissions extends ClientMessage {
  type: "check_cu_permissions";
}

/** Reset this app's macOS TCC grants and re-request them (TD-4823). Connection-scoped; window only. */
export interface ResetCuPermissions extends ClientMessage {
  type: "reset_cu_permissions";
}

/** Engage or clear the process-wide computer-use kill-switch (TD-3404). */
export interface SetCuKill extends ClientMessage {
  type: "set_cu_kill";
  killed: boolean;
}

/** List persisted scheduled jobs (TD-3805). Connection-scoped. */
export interface ListJobs extends ClientMessage {
  type: "list_jobs";
}

/** Ask for the Code feed (TD-5440). Answered with `code_feed`; a viewer
 *  also gets one `code_feed` per paired computer the hub has a copy of. */
export interface GetCodeFeed extends ClientMessage {
  type: "get_code_feed";
  /** TD-5442: the feed `rev` already held; the reply is then only what changed. */
  since?: string | null;
}

/** Create or replace a scheduled job from draft fields (TD-3805, TD-3810).
 *
 *  An existing `id` updates that job and keeps its run receipt. On that
 *  update, an omitted cadence or next run keeps the stored value, and `""`
 *  clears it. Pause is this verb. */
export interface SaveJob extends ClientMessage {
  type: "save_job";
  id?: string | null;
  /** TD-5263: this save answers the agent's proposal card. Both or neither;
   *  the daemon checks it is open and marks the job agent-proposed itself. */
  proposal_id?: string | null;
  proposal_session_id?: string | null;
  /** TD-5263: an agent-proposed job runs under skip-all only when ticked. Omitted keeps it. */
  allow_skip_all?: boolean | null;
  workspace?: string | null;
  instruction?: string | null;
  /** On an update, omitted keeps the stored value and `""` clears it. */
  cadence?: string | null;
  /** On an update, omitted keeps the stored value and `""` clears it. */
  next_run?: string | null;
  deliver_to?: "window" | "slack" | "ntfy" | "email" | null;
  /** One address when deliver_to is email (TD-3820). On an edit, omitted keeps it and "" clears it. */
  email_to?: string | null;
  paused?: boolean;
  /** IANA zone the cadence is evaluated in, e.g. `America/Chicago`.
   *  Omitted on an edit keeps the job's zone. Absent or null on create is legacy UTC. */
  timezone?: string | null;
  /** Catalog preset name (TD-3812). On create, omitted uses the window's current
   *  preset. On an edit, omitted keeps the stored pin and `""` clears it.
   *  The name only — never a slug, URL, or key. */
  preset?: string | null;
  /** `native` or `grok`. Same omit / `""` rules as `preset`. `""` clears; it is not a kind. */
  engine?: "" | "native" | "grok" | null;
  /** How late a slot may be and still run (TD-3813). A phrase ("2 hours",
   *  "30 minutes") or a number of seconds. On an edit, omitted keeps the
   *  stored grace and `""` clears it. Omitted on create means always run. */
  grace?: string | number | null;
  /** Extra tries after a transient scheduled failure (TD-3814). 0–3.
   *  On an edit, omitted keeps the stored count. Omitted on create means
   *  never retry. `0` clears. Run now ignores this. */
  retries?: number | null;
  /** Gap between those tries. A phrase ("10 minutes") or seconds. On an
   *  edit, omitted keeps the stored delay and `""` means the 10-minute
   *  default when `retries` is at least 1. Ignored when retries is 0. */
  retry_delay?: string | number | null;
  /** How long this job's turn may run (TD-3819). A phrase ("20 minutes")
   *  or seconds, stored as seconds, from 1 to 60 minutes. On an edit,
   *  omitted keeps the stored limit and `""` clears it so the job uses
   *  `scheduler.max_run_seconds`. Omitted on create means that too. */
  max_run?: string | number | null;
  /** Another job's id, started once after this one ends ok (TD-3817).
   *  On an edit, omitted keeps the stored id and `""` clears it. Omitted
   *  on create means no follow-on. A cycle is refused at save. */
  then?: string | null;
  /** Absolute path of a local .ics file (TD-3818). On an edit, omitted
   *  keeps the stored path and `""` clears it. Omitted on create means
   *  no calendar. The file must exist when the path is set or changed. */
  skip_calendar?: string | null;
  /** Case-insensitive substring, or several joined by `|`. Blank matches
   *  every event. On an edit, omitted keeps the stored list and `""`
   *  clears it. Omitted on create means every event. */
  skip_match?: string | null;
}

/** Remove a scheduled job by id (TD-3805). Also clears `then` on jobs that pointed at it (TD-3817). */
export interface DeleteJob extends ClientMessage {
  type: "delete_job";
  job_id: string;
}

/** Bring a deleted job back (TD-5533). Only an id in `JobList.restorable`. */
export interface RestoreJob extends ClientMessage {
  type: "restore_job";
  job_id: string;
}

/** Turn natural language into a job draft (TD-3803). Does not persist. */
export interface ParseJob extends ClientMessage {
  type: "parse_job";
  text: string;
}

/** Fire one scheduled job now (TD-3809). Connection-scoped.
 *
 *  Answered at once with `job_list` (`running` set); another `job_list` is
 *  pushed when the turn finishes. Does not move `next_run` or `paused`. */
export interface RunJob extends ClientMessage {
  type: "run_job";
  job_id: string;
}

/** End the turn a scheduled job is running (TD-5533). Its chat stays open.
 *  A job that is not running is left as it is. */
export interface StopJob extends ClientMessage {
  type: "stop_job";
  job_id: string;
}

/** List one job's run history (TD-3811). Connection-scoped. Newest first. */
export interface ListJobRuns extends ClientMessage {
  type: "list_job_runs";
  job_id: string;
}

/** List built-in and user job templates (TD-3816). Connection-scoped. */
export interface ListJobTemplates extends ClientMessage {
  type: "list_job_templates";
}

/** Store the current job form as a new template (TD-3816). Does not create a job. */
export interface SaveJobTemplate extends ClientMessage {
  type: "save_job_template";
  name: string;
  instruction?: string;
  cadence?: string | null;
  next_run?: string | null;
  deliver_to?: "window" | "slack" | "ntfy" | "email" | null;
  /** One address when deliver_to is email (TD-3820). Omitted on a non-email template. */
  email_to?: string | null;
  grace?: string | number | null;
  retries?: number | null;
  retry_delay?: string | number | null;
  /** Same phrases as a job. Omitted means the configured limit (TD-3819). */
  max_run?: string | number | null;
  preset?: string | null;
  engine?: "" | "native" | "grok" | null;
  workspace?: string | null;
}

/** Remove a user job template (TD-3816). Built-ins cannot be deleted. */
export interface DeleteJobTemplate extends ClientMessage {
  type: "delete_job_template";
  template_id: string;
}

/** Read one chat into a job draft (TD-3816). Does not create a job. */
export interface GetSessionJobSource extends ClientMessage {
  type: "get_session_job_source";
  session_id: string;
}

/** TD-5472: the saved browser logins, for Settings. Computer only (loopback),
 *  refused in read-only mode, like the three below. Answered by `browser_logins`. */
export interface BrowserLoginsList extends ClientMessage {
  type: "browser_logins_list";
}

/** TD-5472: import a password export (CSV) from this path. The daemon reads
 *  it and keeps each login in the keychain; the window never sees a password. */
export interface BrowserLoginsImport extends ClientMessage {
  type: "browser_logins_import";
  path: string;
}

/** TD-5472: forget one saved login. Answered by `browser_logins`. */
export interface BrowserLoginRemove extends ClientMessage {
  type: "browser_login_remove";
  site: string;
  username: string;
}

/** TD-5472: delete the export file just imported, which holds passwords in
 *  plain text. Answered by `browser_import_file_deleted`. */
export interface BrowserImportFileDelete extends ClientMessage {
  type: "browser_import_file_delete";
  path: string;
}

export type ClientMessageUnion =
  | Hello
  | Pair
  | OpenWorkspace
  | UserMessage
  | SendQueued
  | RemoveQueued
  | SubmitLineComments
  | ForkFrom
  | RetryTurn
  | CompactContext
  | SetBranch
  | PreviewRestoreFiles
  | ExtractAttachment
  | RestoreFiles
  | Approve
  | Deny
  | AlwaysAllow
  | AnswerQuestion
  | ReviewPlan
  | ListPolicyRules
  | RevokePolicyRule
  | SetSkipAllApprovals
  | SetLoadGlobalMemory
  | SetJudgments
  | SetCoworker
  | SetVoice
  | Transcribe
  | InstallReadAloud
  | ReadAloudRequest
  | StopReadAloud
  | SetCuIndicators
  | SetCuPolicy
  | RestoreLastGoodConfig
  | DecideFolderTrust
  | RevokeFolderTrust
  | SetWorkspacePin
  | Resume
  | Cancel
  | StopTurn
  | RunVerify
  | DenyVerify
  | Attach
  | Detach
  | SetTier
  | SetEffort
  | SetFast
  | SetUltracode
  | SetPlan
  | SetSessionPreset
  | GetInstructionStack
  | GetHooks
  | ListInstructions
  | ListCommands
  | ListMemory
  | SaveMemory
  | CreateRule
  | GetCharter
  | SaveCharter
  | StartAutonomy
  | ListPins
  | SearchSessions
  | AddPin
  | RemovePin
  | MemoryAccept
  | MemoryEdit
  | MemoryReject
  | SteeringAccept
  | SteeringEdit
  | SteeringReject
  | EndSession
  | Shutdown
  | Drain
  | ListSessions
  | NewSession
  | ArchiveSession
  | SetSessionStar
  | DeleteSession
  | MoveSession
  | RenameSession
  | CloseWorktree
  | GetSetupState
  | SetApiKey
  | DeleteApiKey
  | ValidateApiKey
  | ListEndpointModels
  | ScanLocalServers
  | AddModel
  | TestModel
  | SetPreset
  | DuplicatePreset
  | SwitchPreset
  | CheckPresets
  | GetPresetRoles
  | AddGrokPreset
  | SetPresetLabel
  | DeletePreset
  | SetEngine
  | SetGrokMode
  | RunGrokCommand
  | ListGrokSessions
  | OpenInTerminal
  | ApproveGrokPlan
  | ListGrokExtensions
  | SetSpendCap
  | TrustWorkspaceConfig
  | SetTierSlug
  | SplitSharedRole
  | SetBrainEveryMessage
  | RefreshModelCards
  | SetTierContextWindow
  | SetPromptCache
  | SetCredential
  | DeleteCredential
  | SetTierCredential
  | SetMcpServer
  | DeleteMcpServer
  | SetMcpSecret
  | DeleteMcpSecret
  | RunDiagnostics
  | GetUsage
  | PlanDataBackup
  | ContinueWithBackup
  | ExportUsage
  | GetAuditRows
  | ExportAudit
  | PlanSupportBundle
  | SaveSupportBundle
  | ListArtifacts
  | OpenArtifact
  | ReadArtifactChunk
  | DesignHitTest
  | CheckCuPermissions
  | ResetCuPermissions
  | SetCuKill
  | SetRemoteAttach
  | RotateRemoteToken
  | StartPairing
  | CancelPairing
  | RemoveRemoteDevice
  | SetPhonePermission
  | SetDeviceTrust
  | DismissScheduleProposal
  | WorkerStop
  | PreviewMcpImport
  | ImportMcpServers
  | AddMachine
  | RemoveMachine
  | ListMachines
  | ReconnectMachine
  | ListJobs
  | GetCodeFeed
  | SaveJob
  | DeleteJob
  | RestoreJob
  | ParseJob
  | RunJob
  | StopJob
  | ListJobRuns
  | ListJobTemplates
  | SaveJobTemplate
  | DeleteJobTemplate
  | GetSessionJobSource
  | Transcribe
  | SetEmailNotify
  | TestEmail
  | GetConfigEditor
  | SetConfigValue
  | ResetConfigValue
  | GithubConnect
  | GithubDisconnect
  | MicrosoftConnect
  | MicrosoftDisconnect
  | GoogleConnect
  | GoogleDisconnect
  | BrowserLoginsList
  | BrowserLoginsImport
  | BrowserLoginRemove
  | BrowserImportFileDelete;

// ── Daemon → Client ───────────────────────────────────────────────────

/** Out-of-band handshake reply to `hello`. Not a sequenced daemon event. */
export interface HelloAck {
  type: "hello_ack";
  version: number;
  /** TD-5015: this daemon's identity (`mid_<16hex>`, not a secret) and its
   *  computer's name, sent only after auth. Absent from an older daemon. */
  machine_id?: string | null;
  desktop_name?: string | null;
  /** TD-5508: this daemon confirms a `user_message` that carries an id and
   *  drops a second copy. Absent from an older daemon. */
  message_ids?: boolean;
  /** TD-5530: this daemon takes `retry_turn`. Absent from an older daemon. */
  retry_turn?: boolean;
}

/** Out-of-band reply to `pair` (TD-5014), like `hello_ack`: not a sequenced
 *  event, never in `DaemonEventUnion`. `token` is this device's own key; it
 *  goes straight to the attach store and is never shown or logged. */
export interface PairOk {
  type: "pair_ok";
  version: number;
  device_id: string;
  device_name: string;
  token: string;
  desktop_name: string;
  /** TD-5015: the paired daemon's identity. Absent from an older daemon. */
  machine_id?: string | null;
}

/** Application-level liveness frame (TD-1716): no session, no seq.
 *
 *  Out-of-band like `hello_ack`, and for the same reason — it is a fact about
 *  the connection, not an event in any session's log — so it is absent from
 *  `DaemonEventUnion` and never reaches a store. The transport consumes it:
 *  the proof it carries is that this page's JavaScript ran at all. */
export interface Ping {
  type: "ping";
}

export interface Ready extends DaemonEvent {
  type: "ready";
  version: string;
  protocol_version: number;
}

export interface SessionState extends DaemonEvent {
  type: "session_state";
  session_id: string;
  state:
    | "idle"
    | "running"
    | "awaiting_approval"
    | "paused"
    | "complete"
    | "failed"
    | "cancelled"
    | "interrupted";
  reason?: string | null;
  /** Loop this session started with. Additive; older daemons omit it. */
  engine?: "native" | "grok" | null;
  /** With `paused`: the turn was stuck, so the next message goes on with it.
   *  False for a pause at a cap. Additive; older daemons omit it. */
  stuck?: boolean;
}

/** The conversation forked or a sibling was selected (TD-1708). */
export interface ConversationReset extends DaemonEvent {
  type: "conversation_reset";
  session_id: string;
  user_index: number;
  sibling_index: number;
  sibling_count: number;
  content: string;
  /** Turns the conversation holds after a sibling is selected (TD-5129);
   *  null for an edit, whose user_turn follows. */
  user_turns?: number | null;
}

/** One file a restore would change (TD-5125): `modify` its content, `delete`
 *  a file the agent made, or `recreate` one it deleted. A `hand_edited` file
 *  changed after the agent's write and is left alone unless ticked. */
export interface RestoreFileEntry {
  path: string;
  change: "modify" | "delete" | "recreate";
  hand_edited: boolean;
}

/** Answer to `preview_restore_files` (TD-5125), this connection only. `diff`
 *  runs from each file as it was before the turn to how it is now. No files
 *  means nothing to restore. */
export interface FilesRestorePreview extends DaemonEvent {
  type: "files_restore_preview";
  session_id: string;
  turn_id: string;
  plan_id: string;
  files: RestoreFileEntry[];
  diff: string;
  diff_truncated: boolean;
}

/** Answer to `extract_attachment` (TD-5131), this connection only. On a
 *  refusal `error_code` and `message` are set and the counts are 0. */
export interface AttachmentExtracted extends DaemonEvent {
  type: "attachment_extracted";
  session_id: string;
  request_id: string;
  name: string;
  kind: "pdf" | "docx" | "xlsx" | null;
  /** Pages for a PDF, sheets for an XLSX, 0 for a DOCX. */
  units: number;
  /** UTF-8 size of the extracted text: what the caps measure. */
  text_bytes: number;
  tokens: number;
  error_code: string | null;
  message: string;
}

/** Files were put back as they were before a user turn (TD-5125). */
export interface FilesRestored extends DaemonEvent {
  type: "files_restored";
  session_id: string;
  turn_id: string;
  restored: string[];
  removed: string[];
  left_alone: string[];
  lfs_pointers: string[];
}

/** Where a message sent mid-turn joined the running turn (TD-5112).
 *  `turn_id` is the running turn's own user_turn id, `step` the model calls
 *  it had made, `after_tool_call_ids` the batch the model read just before. */
export interface SteerPoint {
  turn_id: string;
  step: number;
  after_tool_call_ids: string[];
}

/** One `tst run --allow` or `--deny` rule (TD-5118): the globs of a
 *  `policy.rules` entry. */
export interface RunRule {
  tool: string;
  args: string;
}

/** The `tst run` permissions a turn ran under (TD-5118). The window never
 *  sends these; it only sees them echoed on a `user_turn`. */
export interface RunPermissions {
  allow: RunRule[];
  deny: RunRule[];
  on_ask: "prompt" | "deny_and_continue";
  skip_all?: boolean;
}

export interface UserTurn extends DaemonEvent {
  type: "user_turn";
  session_id: string;
  turn_id: string;
  content: string;
  /** Set when the message steered a running turn instead of starting one
   *  (TD-5112). Additive: older daemons omit it, and null starts a turn. */
  steer?: SteerPoint | null;
  /** The `tst run` rules this turn runs under (TD-5118). Additive: older
   *  daemons omit it, and null is a turn without them. */
  run_permissions?: RunPermissions | null;
  /** The diff comments this message carried (TD-5132), so the window can
   *  mark each resolved once a later write touches its lines. Additive. */
  line_comments?: LineCommentAnchor[] | null;
  /** CHAT-02: `content` folds a text file's body in for the model. The
   *  window shows `typed` with a chip per `attachments` instead. Additive:
   *  null when there were no files, or from an older daemon. */
  typed?: string | null;
  attachments?: TurnAttachment[] | null;
}

/** One message a restart left held (TD-5155). `content` is what its user
 *  turn will show; `images_dropped` counts attached images the daemon did
 *  not keep, so it goes out without them. */
/** The user_message with this id is saved (TD-5508). Answered to the window
 *  that sent it, again for each copy. Its turn may start much later: the
 *  `user_turn` then carries the same id as its `turn_id`. Never logged. */
export interface UserMessageAccepted extends DaemonEvent {
  type: "user_message_accepted";
  session_id: string;
  message_id: string;
}

export interface QueuedMessageEntry {
  queued_id: string;
  content: string;
  images_dropped: number;
}

/** The session's held messages, whole each time (TD-5155). A message the
 *  daemon accepted and no turn had started when it stopped comes back here
 *  instead of being sent; the latest one in a replay is the list. */
export interface QueuedMessages extends DaemonEvent {
  type: "queued_messages";
  session_id: string;
  messages: QueuedMessageEntry[];
}

/** Which tier and model write a response, before its text (JOURNEY1-10). */
/** A team's "Brain opens every message" switch (JOURNEY1-10). Acked with setup_state. */
export interface SetBrainEveryMessage extends ClientMessage {
  type: "set_brain_every_message";
  preset: string;
  on: boolean;
}

export interface AssistantModel extends DaemonEvent {
  type: "assistant_model";
  session_id: string;
  response_id: string;
  tier: "brain" | "worker" | "validator";
  model: string;
  /** The response before it was cut at the output cap, and this one goes on
   *  from where it stopped. Absent from older daemons. */
  continues?: boolean;
}

export interface AssistantDelta extends DaemonEvent {
  type: "assistant_delta";
  session_id: string;
  delta: string;
  /** The model response this text belongs to (TD-5159), so an
   *  `assistant_retract` can withdraw exactly it. Absent or null on text the
   *  daemon writes itself (a failure, a progress note) and from older
   *  daemons; such text is never withdrawn. */
  response_id?: string | null;
}

/** A chunk of a reasoning model's thinking (TD-1901). Same shape as
 *  AssistantDelta, deliberately a different type: the transcript folds one
 *  and shows the other, and only content is the answer. */
export interface AssistantReasoning extends DaemonEvent {
  type: "assistant_reasoning";
  session_id: string;
  delta: string;
  /** As on AssistantDelta (TD-5159). */
  response_id?: string | null;
}

/** Withdraw one model response's text and thinking (TD-5159). The provider
 *  went quiet partway through it (`reason`: `stream_stalled`) and the daemon
 *  asks again under a new id. Tool calls already run, and earlier responses
 *  in the turn, stay. Four reasons are not asked again, since the answer said
 *  nothing to the person and the reply before it stands: `not_asked_for` (the
 *  question about older open work), `goal_met` (one about the goal),
 *  `nothing_to_do` (`promise_asked`) and `nothing_new` (it repeats the reply
 *  before it or the app's own words, or it broke off). */
export interface AssistantRetract extends DaemonEvent {
  type: "assistant_retract";
  session_id: string;
  response_id: string;
  reason: string;
}

export interface ToolCall extends DaemonEvent {
  type: "tool_call";
  session_id: string;
  tool_call_id: string;
  name: string;
  arguments: Record<string, unknown>;
  decision_class?: "A" | "B" | "C";
  /** TD-5423: the delegate, workflow task or checker child's run that made
   *  the call, relayed onto the parent's log; absent for the session's own. */
  worker_id?: string | null;
  /** TD-5423: the `delegate` or `workflow` call that started that child. */
  parent_call_id?: string | null;
}

/** One step of a delegated worker's run, for display only (TD-5117). The
 *  parent model gets the capped summary in `output`, never these. */
export interface WorkerStep {
  kind: "task" | "reply" | "tool_call" | "tool_result" | "note";
  text: string;
  tool?: string | null;
  status?: "success" | "error" | null;
  /** The step's text was cut to a few thousand characters. */
  truncated?: boolean;
}

/** One after-write hook that ran on an fs_write or fs_edit's files
 *  (TD-5135): a formatter or linter, how it ended and how long it took. */
export interface AfterWriteRun {
  name: string;
  status: "passed" | "failed" | "timed_out" | "error";
  exit_code?: number | null;
  duration_ms: number;
  /** The hook rewrote a file, as a formatter does. */
  changed?: boolean;
}

export interface ToolResult extends DaemonEvent {
  type: "tool_result";
  session_id: string;
  tool_call_id: string;
  status: "success" | "error";
  output: string;
  truncated: boolean;
  error_code?: string | null;
  diff?: string | null;
  /** Read-only shell list entries that let the call run without asking (TD-5103). */
  allowed_by?: string[];
  /** A `delegate` call's worker transcript (TD-5117); empty for other tools. */
  transcript?: WorkerStep[];
  /** After-write hooks that ran on the write's files (TD-5135); empty otherwise. */
  hooks?: AfterWriteRun[];
  /** TD-5423: a worker's call, as on its `tool_call`. */
  worker_id?: string | null;
  parent_call_id?: string | null;
  /** TD-5536: held back, not broken: it runs once the agent has written its goal. */
  waits_for?: "goal" | null;
}

export interface ShellOutput extends DaemonEvent {
  type: "shell_output";
  session_id: string;
  tool_call_id: string;
  stream: "stdout" | "stderr";
  chunk: string;
}

/** Progress a long tool reported while it runs (TD-5105). Thinned to two a second per call. */
export interface ToolProgress extends DaemonEvent {
  type: "tool_progress";
  session_id: string;
  tool_call_id: string;
  progress: number;
  total?: number | null;
  message?: string | null;
}

export interface PolicyRuleSummary {
  tool: string;
  args: string;
  effect: "auto" | "ask" | "never";
  /** The one text `args` matches when it has no wildcard, with Always
   *  allow's escapes read back (`app/[[]id]/page.tsx` → `app/[id]/page.tsx`).
   *  Null for a glob; absent from an older daemon (TD-5149). */
  exact?: string | null;
}

/** TD-5268: which child is asking, on a child's approval card. */
export interface ApprovalWorker {
  id: string;
  parent_call_id: string;
  via: "delegate" | "workflow";
  kind: "worker" | "research" | "check";
  agent?: string | null;
  /** A workflow task's number, from 1. */
  index?: number | null;
  label?: string;
  task?: string;
  tier?: string;
  /** Set when the child works in a worktree of its own. */
  worktree_branch?: string | null;
}

export interface ApprovalRequest extends DaemonEvent {
  type: "approval_request";
  session_id: string;
  tool_call_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  /** APPROVE-03: for fs_write and fs_edit, the diff the call would write. */
  diff?: string | null;
  decision_class: "A" | "B" | "C";
  summary: string;
  reason: string;
  proposed_always_allow?: PolicyRuleSummary | null;
  /** TD-5471: the Always-allow offer's own words when it is not a workspace
   *  rule, "Always allow on <site>" for a signed-in site. Set: the card offers
   *  it, and `always_allow` takes it; absent: the workspace rule above. */
  always_allow_label?: string | null;
  /** TD-5268: the child that is asking; absent for the session's own agent. */
  worker?: ApprovalWorker | null;
  /** TD-5423: the child's run and the call that started it, as on its
   *  relayed `tool_call`: the card goes with that run. */
  worker_id?: string | null;
  parent_call_id?: string | null;
  /** TD-5294: what a shell call would run in. Absent: not a shell call. */
  sandbox?: ApprovalSandbox | null;
}

/** TD-5294: `outside` is true when the command runs on the computer, not in the sandbox. */
export interface ApprovalSandbox {
  level: "full" | "partial" | "none";
  backend: string;
  outside?: boolean;
  gaps?: string[];
  line: string;
}

export interface QuestionOption {
  label: string;
  description: string;
}

export interface Question {
  question: string;
  header: string;
  options: QuestionOption[];
  multi_select: boolean;
}

/** An `ask_user` call parked its turn on one to four questions (TD-5121).
 *  The call's `tool_result` clears the card. */
export interface QuestionRequest extends DaemonEvent {
  type: "question_request";
  session_id: string;
  tool_call_id: string;
  questions: Question[];
}

/** How a parked `ask_user` call ended, with the answers (TD-5121). */
export interface QuestionAnswered extends DaemonEvent {
  type: "question_answered";
  session_id: string;
  tool_call_id: string;
  outcome: "answered" | "declined" | "stopped" | "timed_out" | "cancelled";
  answers: QuestionAnswer[];
}

/** An `exit_plan_mode` call parked its turn on the model's plan
 *  (TD-5123). The call's `tool_result` clears the card. */
export interface PlanReview extends DaemonEvent {
  type: "plan_review";
  session_id: string;
  tool_call_id: string;
  plan: string;
}

/** How a parked plan review ended (TD-5123). `plan` is the approved text,
 *  the person's edit when `edited`; empty unless approved. */
export interface PlanReviewed extends DaemonEvent {
  type: "plan_reviewed";
  session_id: string;
  tool_call_id: string;
  outcome: "approved" | "rejected" | "stopped" | "timed_out" | "cancelled";
  plan: string;
  edited: boolean;
  feedback: string;
}

/** The plan the person approved, pinned to the session (TD-5123). The
 *  newest one is the pinned plan the Plan pane shows. */
export interface PlanPinned extends DaemonEvent {
  type: "plan_pinned";
  session_id: string;
  plan: string;
  /** The job still has this plan to carry out. Null or absent: an older
   *  version logged it, and it counts as closed. */
  open?: boolean | null;
}

export interface DecisionLogged extends DaemonEvent {
  type: "decision_logged";
  session_id: string;
  decision_class: "A" | "B" | "C";
  what: string;
  why: string;
  commit?: string | null;
  /** TD-5423: a worker's decision, as on its `tool_call`. */
  worker_id?: string | null;
  parent_call_id?: string | null;
}

export interface CheckpointNotice extends DaemonEvent {
  type: "checkpoint_notice";
  session_id: string;
  code: string;
  message: string;
}

/** TD-5158: an after-write review started running; it holds the loop and
 *  Stop reaches it until its `verify_result`. */
export interface VerifyStarted extends DaemonEvent {
  type: "verify_started";
  session_id: string;
}

export interface VerifyResult extends DaemonEvent {
  type: "verify_result";
  session_id: string;
  verdict: "pass" | "fail" | "error";
  summary: string;
  cost: number;
  pending?: boolean;
}

export interface CostUpdate extends DaemonEvent {
  type: "cost_update";
  session_id: string;
  turn_cost: number;
  session_cost: number;
  total_cost: number;
  classifier_cost: number;
  /** Session spend per tier (tiers with spend only) — TD-1006. */
  cost_by_tier: Record<string, number>;
  /** Calls whose cost is unknown: a remote model with no prices whose host
   *  reported no cost (TD-5458). The costs above count them as 0, so the
   *  figure is a floor; a spend cap cannot see them. Absent from older
   *  daemons, meaning 0. */
  unpriced_calls?: number;
  /** The models those calls went to, sorted (TD-5458). */
  unpriced_models?: string[];
}

/** Active tier + configured slugs (TD-1006, TD-1720). */
export interface TierState extends DaemonEvent {
  type: "tier_state";
  session_id: string;
  tier: "brain" | "worker" | "validator";
  override: "brain" | "worker" | "validator" | null;
  model_slugs: Record<string, string>;
  /** Preset this session opened with. Omitted by older daemons. */
  preset?: string;
  /** TD-5235: a switch waiting for the running turn to complete. */
  pending_preset?: string | null;
  /** Tier → hostname:port the client will call. Omitted by older daemons. */
  hosts?: Record<string, string>;
  /** Plan mode (brain lock). Omitted by older daemons — treat as off. */
  plan?: boolean;
  /** Active tier accepts images (TD-4705): its `vision` line, or with none what
   *  its model was found to take (TD-5435). Omitted by older daemons — treat as off. */
  vision?: boolean;
  /** TD-5435: what decided `vision` (see `VisionSource`): the tier's own line
   *  ("config"), its server's model list ("host"), its name in `vision_models`
   *  ("name"), or nothing: the list named it without a word ("none"), does not
   *  name it ("unlisted"), could not be read ("unreachable"), or its server has
   *  not been asked yet ("unchecked"). Omitted by older daemons. */
  vision_source?: VisionSource;
  /** Tiers this turn moved to a backup endpoint (TD-5120): tier → 1-based
   *  position in its `fallbacks`. `model_slugs` and `hosts` already name the
   *  backup. Omitted by older daemons — treat as none. */
  fallbacks?: Record<string, number>;
  /** Reasoning effort the session sends. Omitted by older daemons — treat as medium. */
  effort?: EffortLevel;
  /** Fast mode on (TD-5176). Omitted by older daemons — treat as off. */
  fast?: boolean;
  /** This model has a Fast mode. Omitted by older daemons — treat as no. */
  fast_available?: boolean;
  /** One line of Fast status ("Switching to fast", "Fast ended (idle 20 min)"). */
  fast_note?: string;
  /** Ultracode on (TD-5195). Omitted by older daemons — treat as off. */
  ultracode?: boolean;
  /** This daemon has the Ultracode switch. Omitted by older daemons — hide the row. */
  ultracode_available?: boolean;
}

/** One setting a workspace config loosens (TD-5113). */
export interface LoosenedSetting {
  key: string;
  value: string;
  default: string;
}

/** Whether the workspace's config is in force (TD-5113). Pending and
 *  declined run on the packaged defaults. */
export interface ConfigTrust {
  state: "pending" | "trusted" | "declined";
  sha256: string;
  loosened: LoosenedSetting[];
  /** STATES1-08: the repo's worktree.setup, which trusting runs now and in every new chat. */
  setup_command?: string | null;
}

/** One project file the folder trust card names (SECUX2-01). */
export interface FolderTrustFile {
  kind: "instructions" | "rules" | "skills" | "workers" | "memory" | "commands";
  path: string;
  /** The file's text as the agent would read it, up to a cap (audit of 0.5.8).
   *  Additive: older daemons send paths only. */
  text?: string;
  truncated?: boolean;
  /** Trusted before, and new or changed since. */
  changed?: boolean;
  /** Hash of the file's bytes, sent back with Trust; empty when the file was
   *  too long to show in full (Trust does not cover it then). */
  sha256?: string;
}

/** Whether a project's own instructions load (SECUX2-01). */
/** TD-5401: one card file's own text, for this computer's window only. */
export interface FolderTrustLocalFile {
  path: string;
  text: string;
  /** [start, end) in text of values the log redactor would mask. */
  marks?: number[][];
  /** Hash of the bytes this text came from; used only if it matches the card's. */
  sha256?: string;
}

/** An attach's replay is over; what follows is live (TD-5411). Never logged. */
export interface ReplayDone extends DaemonEvent {
  type: "replay_done";
  session_id: string;
  /** TD-5508: the daemon that owns this chat knows message ids. It can be
   *  another computer's, older than the one this window talks to. */
  message_ids?: boolean;
}

/** TD-5401: the folder trust card's own text; this computer only, kept in memory. */
export interface FolderTrustLocal extends DaemonEvent {
  type: "folder_trust_local";
  session_id: string;
  files: FolderTrustLocalFile[];
}

export interface FolderTrust {
  folder: string;
  state: "pending" | "declined";
  files: FolderTrustFile[];
  trusted_kinds?: string[];
  /** Files past the card's limit: not listed, so not trusted by it. */
  more?: number;
}

/** A folder whose own instructions load, for Settings (SECUX2-01). */
export interface TrustedFolder {
  folder: string;
  kinds: string[];
}

export interface BoundaryUpdate extends DaemonEvent {
  type: "boundary_update";
  session_id: string;
  writable_paths: string[];
  allowed_commands: string[];
  network: string | string[];
  spend_usd: number | null;
  wall_clock_hours: number | null;
  max_iterations: number | null;
  source: string;
  /** True when this workspace set caps.spend_usd. Omitted means unset. */
  spend_configured?: boolean;
  // TD-1709: the workspace's attachment caps, so the composer refuses early
  // against real numbers. Optional because an older daemon does not send it.
  attachments?: AttachmentLimits;
  /** TD-5113: set when the workspace config loosens anything. Omitted or
   *  null when there is nothing to ask (and by older daemons). */
  config_trust?: ConfigTrust | null;
  /** SECUX2-01: the project's own files that wait on the folder's trust, or null. */
  folder_trust?: FolderTrust | null;
}

/** How a job ended (TD-5521). `checked`: its last check passed and ran
 *  after the last edit. `unchecked`: nothing says so. `needs_you`: something
 *  is left for the person, listed in `needs`. */
export type TurnOutcome = "checked" | "unchecked" | "needs_you";

/** One thing a job leaves for the person (TD-5521): an item the agent marked
 *  blocked, one it never finished, a check that still fails, or the goal it
 *  never wrote (TD-5524). `unsettled` alone makes the job "unchecked": a check
 *  that has not passed on the work as it is, because it failed and only another
 *  one passed after it, or gave no result. Once the review rounds are used up, a
 *  test, build, lint or type check that failed makes it "needs_you" by itself.
 *  `left` makes it "unchecked" at best: a step that is open only because a later
 *  list left it out, one from before the message that the message seems to name, when
 *  the agent has neither done it nor said that the goal is met, the approved
 *  plan with no step on the list, or a file that a change which came back unrun was
 *  to write, when the turn made none. So does `unclear`: nothing clear was said about
 *  the goal, and `text` is what the reply named as not done, or `reason` why no answer
 *  came. `short`: a step that
 *  stayed done though by the agent's own answer it fell short. `dropped`: a step the
 *  agent took off the job in this turn. Neither changes the ending by being named.
 *  `changed` names the files that changed after the last check that passed, when
 *  nothing else says why the job is "unchecked". `unclear` and the approved plan may
 *  also come with a turn that has none. */
export interface TurnNeed {
  kind:
    | "goal"
    | "blocked"
    | "open"
    | "check"
    | "unsettled"
    | "changed"
    | "short"
    | "left"
    | "unclear"
    | "dropped";
  text: string;
  reason?: string | null;
}

export interface TurnComplete extends DaemonEvent {
  type: "turn_complete";
  session_id: string;
  tokens: number;
  cost: number;
  tier: "brain" | "worker" | "validator";
  duration: number;
  // TD-1008: a failed turn (provider/keychain error) is machine-visible so
  // notifications can key tailored copy off the typed cause.
  failed: boolean;
  error_code: string | null;
  /** Null for a turn that was no job, and absent from an older daemon. */
  outcome?: TurnOutcome | null;
  needs?: TurnNeed[];
  /** What an earlier job left and what says nothing of this one: checks, steps, a
   *  plan, an unclear end. It may come with a turn that has no outcome. */
  before?: TurnNeed[];
  /** What never ran because no goal was written (TD-5524): "Not run: npm run deploy". */
  not_run?: string | null;
  /** The project files this turn started without (TD-5529): "AGENTS.md and 2 more". */
  not_loaded?: string | null;
  // TD-5530: what went wrong, when a model call failed. Absent on any other
  // end, and from a daemon before it, which wrote the sentence as a reply.
  failure?: TurnFailure | null;
}

/** Why a model call failed (TD-5530). `detail` is the engine's sentence and
 *  `raw` the start of the provider's own reply. `credential` is the stored
 *  key the call used, "" when it used none; it and `host` are "" for a chat
 *  on another computer. */
export interface TurnFailure {
  detail: string;
  raw: string;
  model: string;
  host: string;
  credential: string;
}

/** TD-5530: the failed last turn runs again (`retry_turn`). `turn_id` is the
 *  `user_turn` it runs again; a `turn_complete` ends it. */
export interface TurnRetried extends DaemonEvent {
  type: "turn_retried";
  session_id: string;
  turn_id: string | null;
}

/** TD-5530: a model call failed and is tried again after a wait. `attempt` is
 *  the try that comes next, `of` how many there are in all. */
export interface ProviderRetry extends DaemonEvent {
  type: "provider_retry";
  session_id: string;
  attempt: number;
  of: number;
  code: string;
  /** Those tries are spent and the turn waits for the server; `attempt` and
   *  `of` are then both the number of the next try. Null/absent: the short
   *  wait inside one call, and an older engine. */
  waiting?: ProviderWait | null;
}

/** A turn that waits for its model server and goes on by itself. */
export interface ProviderWait {
  /** The server's last failure, in a sentence. */
  failure: string;
  /** When the wait began (ISO 8601). */
  since: string;
  /** When the server is asked again (ISO 8601). */
  next_try: string;
  /** How often it failed the turn, or a helper it waits for, since it last
   *  gave a whole reply. 1 comes once per outage: that one is the alert. */
  tries: number;
}

export interface SteeringReloaded extends DaemonEvent {
  type: "steering_reloaded";
  session_id: string;
  prefix_hash: string;
  // The whole cache prefix (base prompt + workspace root + steering), which
  // is what gets re-billed when the hash moves — not the cost of the user's
  // steering files. That is steering_tokens (TD-1810).
  prefix_tokens: number;
  steering_tokens: number;
  source_count: number;
}

export interface RuleActivated extends DaemonEvent {
  type: "rule_activated";
  session_id: string;
  rule_path: string;
}

export interface ImportedFile {
  path: string;
  depth: number;
  issue?: string | null;
}

export interface InstructionStackEntry {
  path: string;
  precedence: string;
  active: boolean;
  tokens: number;
  token_method: string;
  warnings: string[];
  subtree?: string | null;
  is_fallback: boolean;
  shadowed_path?: string | null;
  applies_to?: string[] | null;
  imports?: ImportedFile[];
}

export interface InstructionFileEntry {
  path: string;
  name: string;
  kind: "agents" | "claude" | "rule";
}

export interface ContextPinEntry {
  path: string;
  name: string;
  kind: "file" | "dir";
  lines: number;
}

export interface ContextPins extends DaemonEvent {
  type: "context_pins";
  workspace_path: string;
  pins: ContextPinEntry[];
  instruction_tokens?: number;
  memory_tokens?: number;
  pin_tokens?: number;
  capacity_cap?: number;
  dropped?: string[];
}

export interface InstructionFiles extends DaemonEvent {
  type: "instruction_files";
  workspace_path: string;
  files: InstructionFileEntry[];
  created?: string | null;
}

/** One slash command the composer can insert (TD-4501). */
export interface CommandEntry {
  name: string;
  description: string;
  source: "workspace" | "user" | "claude_workspace" | "claude_user";
  body: string;
  too_large?: boolean;
}

/** Reply to list_commands. Connection-scoped. */
export interface CommandList extends DaemonEvent {
  type: "command_list";
  workspace_path: string;
  commands: CommandEntry[];
}

export interface MemoryFileEntry {
  path: string;
  name: string;
  content: string;
}

export interface MemoryFiles extends DaemonEvent {
  type: "memory_files";
  workspace_path: string;
  files: MemoryFileEntry[];
}

/** Reply to get_charter / save_charter (TD-4002). Connection-scoped. */
export interface CharterDocument extends DaemonEvent {
  type: "charter";
  workspace_path: string;
  present: boolean;
  charter?: CharterFields | null;
  notes?: string;
}

/** Reply to start_autonomy (TD-4003 / TD-4101). Connection-scoped. */
export interface AutonomyStart extends DaemonEvent {
  type: "autonomy_start";
  workspace_path: string;
  ready: boolean;
  signed: boolean;
  error?: string | null;
  session_id?: string | null;
}

/** Wake-up card for an unattended run that stopped (TD-4303). Session-scoped. */
export interface AutonomySummary extends DaemonEvent {
  type: "autonomy_summary";
  session_id: string;
  reason: string;
  branch: string;
  ledger_path: string;
  changed: string[];
  refusals: string[];
  ledger_excerpt: string;
  /** TD-5140: steering edits the run proposed, waiting for the user. */
  steering_proposals?: string[];
}

export interface MemoryFileDiff {
  action: "create" | "replace" | "delete";
  path: string;
  diff: string;
  before?: string | null;
  after?: string | null;
}

/** Distill produced diffs the user must accept, edit, or reject (TD-2401). */
export interface MemoryProposal extends DaemonEvent {
  type: "memory_proposal";
  session_id: string;
  proposal_id: string;
  files: MemoryFileDiff[];
}

/** One file in a steering proposal or decision (TD-5140). Path is workspace-relative. */
export interface SteeringFileDiff {
  action: "create" | "replace";
  path: string;
  diff: string;
  before?: string | null;
  after?: string | null;
}

/** The agent proposed a steering edit; nothing is written until the user decides (TD-5140). */
export interface SteeringProposal extends DaemonEvent {
  type: "steering_proposal";
  session_id: string;
  proposal_id: string;
  files: SteeringFileDiff[];
  tool_call_id?: string;
  /** A stale proposal this fresh diff supersedes. */
  replaces?: string | null;
  /** Parked by an unattended run for its summary. */
  autonomy?: boolean;
}

/** The user's decision on a steering proposal, with its diff (TD-5140).
 *  `expired` is the daemon's: a restart dropped the open proposal and it was
 *  closed when the session was restored, writing nothing. */
export interface SteeringDecision extends DaemonEvent {
  type: "steering_decision";
  session_id: string;
  proposal_id: string;
  decision: "accepted" | "edited" | "rejected" | "expired";
  files: SteeringFileDiff[];
}

export interface MemoryStackEntry {
  path: string;
  tokens: number;
  reason: "always-index" | "heading" | "embedding";
}

/** One discovered skill on the instruction stack (TD-4502). */
export interface SkillStackEntry {
  name: string;
  description: string;
  source: "workspace" | "user" | "claude_workspace" | "claude_user";
  loaded: boolean;
  tokens: number;
  // Frontmatter keys the skill carried that TST Desk did not act on; the
  // skill loaded anyway (TD-5107). Absent from an older daemon.
  ignored_keys?: string[];
  // `disable-model-invocation`: not in the model's catalog; only the
  // user's `/name` loads it (TD-5107).
  user_only?: boolean;
}

export interface InstructionStack extends DaemonEvent {
  type: "instruction_stack";
  session_id: string;
  sources: InstructionStackEntry[];
  total_tokens: number;
  token_method: string;
  // Cached prompt tokens the provider reported on the last main-loop call.
  // null when no figure was reported — never 0 on a missing field.
  last_cached_tokens?: number | null;
  // Whether a main-loop call has come back at all: tells "no turn yet"
  // apart from "the provider reports no cache figure" (TD-1811).
  cache_observed?: boolean;
  memory?: MemoryStackEntry[];
  memory_dropped?: MemoryStackEntry[];
  memory_placeholder?: boolean;
  skills?: SkillStackEntry[];
}

/** The git worktree a session works in (TD-5126). */
export interface SessionWorktreeInfo {
  branch: string;
  /** Where the agent works: the worktree's copy of the folder. */
  path: string;
  /** Uncommitted paths the main checkout had when the worktree was made. */
  main_dirty: number;
  setup: "none" | "running" | "ok" | "failed" | "skipped";
  setup_note: string;
}

export interface SessionSummary {
  session_id: string;
  workspace_path: string;
  state:
    | "idle"
    | "running"
    | "awaiting_approval"
    | "paused"
    | "complete"
    | "failed"
    | "cancelled"
    | "interrupted";
  created_at: string;
  updated_at: string;
  event_count: number;
  /** Filed away by the user (TD-1715). The list stays complete — the rail,
   *  the recents menu, and the pane's auto-bind all read one event — and this
   *  is the flag "hidden from the default list" is rendered from. */
  archived: boolean;
  /** Pinned to the top of the rail (TD-3003). Machine-wide. */
  starred: boolean;
  /** Auto-title from the first non-empty user message (TD-3001). Null
   *  until then — the rail says "New chat". Additive. */
  title?: string | null;
  /** Catalog preset this session opened with, or last switched to (TD-1721). */
  preset?: string;
  /** A turn is in flight (TD-1720). Distinct from `state: "running"`,
   *  which is loop liveness (TD-1714). Additive. */
  busy?: boolean;
  /** TD-5015: the paired computer this row lives on (`mch_<12hex>`), or
   *  null/absent for the answering daemon's own. Its id is then bridged:
   *  `<raw>:<machine>`. */
  machine?: string | null;
  /** TD-5126: the git worktree this session works in; `workspace_path`
   *  stays the folder it was opened on. Null/absent in that folder. */
  worktree?: SessionWorktreeInfo | null;
  /** TD-5523: why the chat belongs on top of the list. `waiting`: it cannot
   *  go on without the person. `failed` / `cut_off` / `needs_you` (the turn's
   *  own ending, TD-5521): how its last turn ended, until the chat is opened or
   *  runs again. Null/absent: nothing to tell. */
  attention?: SessionAttention | null;
  /** TD-5522: how its last turn ended when that was not well, also once the
   *  chat was opened, until it runs again. Absent from an older daemon. */
  ended?: SessionEnding | null;
  /** Its turn waits for the model server and goes on by itself. Absent from
   *  an older daemon. */
  waiting_for_server?: boolean;
}

export type SessionAttention = "waiting" | "failed" | "cut_off" | "needs_you";
export type SessionEnding = "failed" | "cut_off" | "needs_you" | "stopped";

export interface SessionList extends DaemonEvent {
  type: "session_list";
  seq: number;
  sessions: SessionSummary[];
}

/** The best message of one session for a search (TD-5129). */
export interface SessionSearchHit {
  session_id: string;
  /** 1-based user turn the message belongs to. */
  turn: number;
  role: "user" | "assistant";
  /** A few words around the match, from the redacted session text. */
  snippet: string;
}

/** Reply to search_sessions (TD-5129): one hit per session, best first.
 *  `query` echoes the request; `available` is false when the index is off. */
export interface SessionSearchResults extends DaemonEvent {
  type: "session_search_results";
  seq: number;
  query: string;
  hits: SessionSearchHit[];
  available: boolean;
}

export interface PolicyRules extends DaemonEvent {
  type: "policy_rules";
  seq: number;
  rules: PolicyRuleSummary[];
}

// TD-1101 first-run wizard: the daemon's reply to get_setup_state
// (and the ack for set_api_key / set_preset / set_skip_all_approvals).
// has_api_key is the
// first-run signal — probed from the keychain, never from disk.
// key_required (TD-1801) is false when the active preset runs entirely
// on loopback endpoints, which send no key at all.
/** TD-5419: a managed policy's allow-lists. null: not restricted. */
export interface ManagedAllow {
  mcp_servers?: string[] | null;
  model_hosts?: string[] | null;
  workspace_roots?: string[] | null;
}

/** TD-5419: the machine policy file as the daemon read it (SETREST-36). */
export interface ManagedState {
  path: string;
  state: "active" | "ignored" | "broken";
  reason?: string;
  line?: number | null;
  locked_keys?: string[];
  overridden?: string[];
  allow?: ManagedAllow;
  automatic_updates?: boolean | null;
  channel_pin?: string | null;
  closed?: string[];
  // Remote attach cannot be turned on: pinned off, or the file is broken.
  remote_attach_off?: boolean;
  // MCP servers in config.yaml the allow-list refuses (they never start).
  blocked_mcp_servers?: string[];
  // Services model_hosts turned off at load, a sentence each.
  refused?: string[];
  // The model the policy pins as the default, if any.
  active_preset?: string | null;
}

export interface SetupState extends DaemonEvent {
  type: "setup_state";
  seq: number;
  /** The Settings form this answers, null when something else changed and the
   *  event was pushed; left out by an engine from before TD-5537. */
  in_reply_to?: string | null;
  has_api_key: boolean;
  key_required: boolean;
  presets: string[];
  active_preset: string;
  // TD-1703: the active preset's slug per tier, as the config file has it.
  // null where a loopback tier leaves its model to discovery (TD-1805) — the
  // settings screen shows that as discovered, never as an empty field, so a
  // save cannot pin a model the user left floating. Optional because an
  // older daemon does not send it.
  tier_slugs?: Record<string, string | null>;
  // Model picker: display names for presets that set a `label`, and the
  // presets under "More models". Omitted by older daemons.
  preset_labels?: Record<string, string>;
  more_presets?: string[];
  // TD-5172: one-line subtitle per preset that sets a `description`, the
  // presets under "Teams" (`picker: team`), and whether any model is set up
  // (false on a fresh install: the UI starts "Add a model").
  preset_descriptions?: Record<string, string>;
  team_presets?: string[];
  /** TD-5239: the engine of each preset that names one. */
  preset_engines?: Record<string, "native" | "grok">;
  /** TD-5236: every preset's picker section, the order the built-in
   *  sections come in, and each preset's quick-switch slot (1 to 9). */
  preset_groups?: Record<string, string>;
  picker_groups?: string[];
  preset_slots?: Record<string, number>;
  has_model?: boolean;
  // TD-804: skip-all approvals. Additive, default off.
  skip_all_approvals?: boolean;
  // TD-2603: load ~/.tstdesk/memory/ after workspace memory. Additive, default off.
  load_global_memory?: boolean;
  // TD-2905: keep running when the window closes. Additive, default on.
  coworker_enabled?: boolean;
  // TD-3402: Screen-pane glow / agent cursor. Additive, default on.
  cu_glow?: boolean;
  cu_agent_cursor?: boolean;
  // TD-3402: host overlay on the real display. Additive, default off.
  cu_show_on_real_display?: boolean;
  pinned_workspaces?: string[];
  // TD-3603: Allow remote attach. Additive, default off.
  // remote_bind is the bound Tailscale address, never a token.
  remote_attach_enabled?: boolean;
  remote_bind?: string | null;
  // TD-5005: listener port while remote attach is bound.
  remote_port?: number | null;
  // TD-1717: named keys. Additive; an older daemon does not send them.
  credentials?: CredentialSummary[];
  tier_credentials?: Record<string, string | null>;
  tier_loopback?: Record<string, boolean>;
  tier_cards?: Record<string, TierCard>;
  /** JOURNEY1-10: the entry's "Brain opens every message" switch. */
  brain_every_message?: boolean;
  /** Agent engine for new sessions. Additive; older daemons omit it. */
  engine?: "native" | "grok";
  grok_available?: boolean;
  grok_binary?: string | null;
  /** The dictation switch: the same bit as `speech_enabled` (TD-5538). Additive, default off. */
  voice_enabled?: boolean;
  /** Whether config.yaml names a transcription URL, never the URL. */
  voice_has_endpoint?: boolean;
  /** TD-5509: the speaker button. Additive; an older daemon omits it. */
  read_aloud?: ReadAloudInfo | null;
  /** TD-4830: computer-use policy. Additive; older daemons omit them. */
  cu_enabled?: boolean;
  cu_mode?: "background" | "full_control";
  cu_unhide_on_finish?: boolean;
  cu_denied_apps?: string[];
  /** SECUX2-01: folders whose own instructions load. */
  trusted_folders?: TrustedFolder[];
  /** UPGRADE-02: config.yaml keys this version ignores (a newer version's, or a typo). */
  config_unknown_keys?: string[];
  /** A newer version's unknown safety setting closed a section (TD-5399):
   *  one sentence each, naming the key and the effect. */
  config_fail_closed?: string[];
  /** UPGRADE-02: a newer version wrote this data folder (its version); this one is read-only. */
  data_written_by?: string | null;
  // TD-5419: the machine policy file, when there is one.
  managed?: ManagedState | null;
  /** CU-20: why the policy file could not be trusted (it reads as Off). */
  cu_policy_damaged?: string | null;

  /** SETMODEL-04: config.yaml did not load at start; the loader's message. */
  config_error?: string | null;
  /** What the daemon runs on meanwhile. */
  config_running_on?: "last_good" | "defaults" | null;
  /** TD-708 dev: judgment-seam toggles. Additive; defaults all off. */
  judgments_verification?: boolean;
  judgments_semantic_breaker?: boolean;
  judgments_candidate_selection?: boolean;
  judgments_confidence_threshold?: number;
  judgments_max_state_chars?: number;
  /** The connector, its keychain credential id, and key presence. */
  judgments_backend?: "worker" | "typesafe";
  judgments_typesafe_credential?: string;
  judgments_typesafe_key_stored?: boolean;
  // TD-4403: listed MCP servers. Additive, default empty. Never a secret.
  mcp_servers?: McpServerSummary[];
  // TD-5279: what a paired phone may change, by capability. Additive.
  phone_permissions?: Record<string, PhonePermissionState>;
  /** UPGRADE-02: the permissions file was saved by a newer TST Desk. */
  phone_permissions_newer?: boolean;
  /** TD-5441: device-trust.yaml was saved by a newer TST Desk; no device holds full trust. */
  device_trust_newer?: boolean;
  /** TD-5441: the paired device reading this holds full trust. Absent from a
   *  frame sent to every phone at once; the computer's window reads false. */
  this_device_full_trust?: boolean;
  // TD-4701: hold-to-talk. Additive, default off. The URL never arrives.
  speech_enabled?: boolean;
  speech_ready?: boolean;
  // TD-5014: paired phones. Additive, default empty. Never a token or hash.
  remote_devices?: RemoteDeviceSummary[];
  /** SMTP settings (TD-3820). Additive. Never includes the password. */
  email?: EmailNotifyState;
  /** GitHub connector (TD-4852). Additive. Never a token or device code. */
  github?: GithubConnectorState;
  /** Microsoft sign-in (TD-4853). Additive. Never a token or auth code. */
  microsoft?: MicrosoftConnectorState;
  /** Google sign-in (TD-4854). Additive. Never a token, secret, or auth code. */
  google?: GoogleConnectorState;
  /** The channels an alert would leave on now (TD-5507). Additive: absent is an
   *  engine that did not say, empty is one that says none is on. */
  alert_channels?: AlertChannel[];
}

export type GithubPhase = "off" | "idle" | "pending" | "connected" | "expired" | "denied" | "error";

/** GitHub sign-in as Settings may show it. */
export interface GithubConnectorState {
  enabled?: boolean;
  connected?: boolean;
  phase?: GithubPhase;
  user_code?: string;
  verification_uri?: string;
  login?: string | null;
  message?: string;
}

export type MicrosoftPhase =
  | "off"
  | "idle"
  | "pending"
  | "connected"
  | "denied"
  | "error"
  | "expired";

/** Microsoft sign-in as Settings may show it. Never a token or auth code. */
export interface MicrosoftConnectorState {
  enabled?: boolean;
  connected?: boolean;
  phase?: MicrosoftPhase;
  account?: string | null;
  message?: string;
}

export type GooglePhase =
  | "off"
  | "idle"
  | "pending"
  | "connected"
  | "denied"
  | "error"
  | "expired";

/** Google sign-in as Settings may show it. Never a token, secret, or auth code. */
export interface GoogleConnectorState {
  enabled?: boolean;
  connected?: boolean;
  phase?: GooglePhase;
  account?: string | null;
  message?: string;
  /** Presence probe for the desktop client secret. */
  client_secret_stored?: boolean;
}

/** Where an alert can go (TD-5507). */
export type AlertChannel = "slack" | "ntfy" | "discord" | "telegram" | "email";

/** Mail form on setup_state. password_stored is presence only. */
export interface EmailNotifyState {
  enabled?: boolean;
  method?: "smtp" | "microsoft" | "google";
  host?: string;
  port?: number;
  security?: "starttls" | "tls";
  username?: string;
  from_address?: string;
  password_stored?: boolean;
}

/** One paired device (TD-5014). */
export interface RemoteDeviceSummary {
  id: string;
  name: string;
  paired_at: string;
  last_seen: string | null;
  connected: boolean;
  /** TD-5015: a phone or another computer's hub. Missing = phone. */
  kind?: "phone" | "machine";
  /** TD-5279: MCP servers this device added or changed that are still listed. */
  mcp_servers_added?: string[];
  /** TD-5441: the computer gave this device full trust, and when. */
  full_trust?: boolean;
  full_trust_since?: string | null;
}

/** One phone permission (TD-5279). `enabled` is "may a phone use it right now". */
export interface PhonePermissionState {
  enabled: boolean;
  expires_at?: string | null;
}

/** A paired computer's link, as the hub reports it (TD-5015). */
export type MachineStatus = "connected" | "connecting" | "unreachable" | "refused" | "locked" | "outdated";

/** One computer this daemon paired (TD-5015). Never a key or a code. Phones
 *  get `host`/`port` null. */
export interface MachineSummary {
  id: string;
  name: string;
  host: string | null;
  port: number | null;
  status: MachineStatus;
  last_seen: string | null;
  paired_at: string;
  /** The link reaches this daemon itself (machine_id equality): a self-pair. */
  same_computer: boolean;
  detail: string | null;
}

/** Reply to the machine verbs, also pushed to viewers on change (TD-5015). */
export interface MachineList extends DaemonEvent {
  type: "machine_list";
  machines: MachineSummary[];
}

/** Reply to drain (TD-5023). Connection-scoped, seq=1. Session ids only.
 *  `hold_until` is ISO 8601 UTC, or null when no hold is up. Not in
 *  DaemonEventUnion: only the connection that sent drain gets one, and the
 *  window never sends drain. */
export interface DrainResult extends DaemonEvent {
  type: "drain_result";
  drained: boolean;
  running: string[];
  /** Turns paused for the person (progress guard, cap): waiting on the
   *  user, not working (TD-5155). */
  paused: string[];
  awaiting_approval: string[];
  hold_until: string | null;
}

/** Reply to start_pairing (TD-5014). Connection-scoped, seq=1. The code lives
 *  in the daemon's memory and the pairing dialog only; `qr_svg` is made by the
 *  daemon and shown as an image, never as markup. */
export interface PairingCode extends DaemonEvent {
  type: "pairing_code";
  code: string;
  display_code: string;
  host: string;
  port: number;
  desktop_name: string;
  link: string;
  qr_svg: string;
  expires_at: string;
}

/** A phone redeemed the code (TD-5014). Sent to every loopback window, seq=1. */
export interface PairingCompleted extends DaemonEvent {
  type: "pairing_completed";
  device: RemoteDeviceSummary;
}

/** One env var or header in an import preview (TD-5253). Never its value. */
export interface McpImportValue {
  name: string;
  target: "env" | "header";
  disposition: "keychain" | "literal" | "needs_input";
  reason?: string;
}

export interface McpImportServer {
  source_name: string;
  id: string;
  transport: "stdio" | "http";
  command: string[];
  url: string;
  off_box: boolean;
  exists: boolean;
  values: McpImportValue[];
  not_imported: string[];
  notes: string[];
  /** Why this server cannot be imported; empty when it can. */
  refused: string;
}

/** Reply to preview_mcp_import (TD-5253). `error` set: the text was not readable. */
export interface McpImportPreview extends DaemonEvent {
  type: "mcp_import_preview";
  servers: McpImportServer[];
  error: string;
}

/** The agent proposed a scheduled job (TD-5263). Nothing is scheduled until
 *  the person saves it; `workspace` is the session's project, not the model's choice. */
export interface ScheduleProposal extends DaemonEvent {
  type: "schedule_proposal";
  session_id: string;
  proposal_id: string;
  tool_call_id?: string;
  workspace: string;
  instruction: string;
  cadence?: string | null;
  next_run?: string | null;
  timezone?: string | null;
  next_runs?: string[];
}

export interface ScheduleProposalDecision extends DaemonEvent {
  type: "schedule_proposal_decision";
  session_id: string;
  proposal_id: string;
  decision: "saved" | "dismissed" | "expired";
  job_id?: string | null;
}

/** A store file could not be read at start and was kept aside (ERR2B-04). */
/** A saved log line that could not be read, standing at its seq (ERR2B-05). */
export interface EventUnreadable extends DaemonEvent {
  type: "event_unreadable";
  session_id: string;
  /** The event's type when the line still names one (a newer build's event), else "". */
  kind: string;
}

export interface StoreRecovered extends DaemonEvent {
  type: "store_recovered";
  store: "sessions" | "jobs" | "audit";
  kept_as: string;
  from_backup: number;
  rebuilt: number;
  /** ERR2B-06: the audit log could not be opened; this run keeps it in memory only. */
  memory_only?: boolean;
}

/** A paired phone used a phone permission (TD-5279). Loopback windows only. */
export interface PhoneChange extends DaemonEvent {
  type: "phone_change";
  device_name: string;
  capability: string;
  summary: string;
}

/** A timed phone permission ran out (TD-5302). Loopback windows only. */
export interface PhonePermissionLapsed extends DaemonEvent {
  type: "phone_permission_lapsed";
  capability: string;
  label: string;
  expired_at: string;
}

export interface McpServerSummary {
  id: string;
  transport: "stdio" | "http";
  command: string[];
  url: string;
  enabled: boolean;
  /** TD-5104: tools left out at the last load, with reasons. Additive. */
  excluded_tools?: { name: string; reason: string }[];
  /** TD-5110: env vars (stdio) and headers (http), names only. Additive. */
  env?: McpValueSummary[];
  headers?: McpValueSummary[];
  /** TD-5279: the phone this server was last added or changed from, and when. */
  origin_device?: string;
  origin_at?: string;
}

/** One env var or header of an MCP server (TD-5110). Never its value.
 *  `stored` is the keychain item's presence; false for a literal. */
export interface McpValueSummary {
  name: string;
  source: "literal" | "keychain";
  entry: string;
  stored: boolean;
}

// TD-5185: a tier's stored prices (dollars per million) and limits, and the
// outcome of the last model-card refresh (null = none this run). Display only.
export type CardStatus =
  | "ok"
  | "not_listed"
  | "no_pricing"
  | "fetch_failed"
  | "no_slug"
  | "write_failed";

/** TD-5435: what decided whether a tier takes images. "none": its server's list
 *  named the model and said nothing; "unlisted": its server was asked and its list
 *  does not name the model; "unreachable": asking failed; "unchecked": its server
 *  has not been asked yet. */
export type VisionSource =
  | "config"
  | "host"
  | "name"
  | "none"
  | "unlisted"
  | "unreachable"
  | "unchecked";

export interface TierCard {
  input_price: number;
  output_price: number;
  cache_read_price: number;
  context_window: number;
  max_output_tokens: number;
  card?: CardStatus | null;
  detail?: string | null;
  /** SETMODEL-02: the other entries this role shares through a YAML anchor
   *  ("preset.role", or "preset" for a whole model). Additive. */
  shared_with?: string[];
  /** TD-5435: whether this role takes images now, and what decided it. Additive. */
  vision?: boolean;
  vision_source?: VisionSource;
  /** TD-5526: what storing a cached token costs; null when it is the input price. Additive. */
  cache_write_price?: number | null;
  /** TD-5526: whether this role asks for prompt caching; null when its model
   *  needs no asking or has none. Additive. */
  prompt_cache?: boolean | null;
}

export interface CredentialSummary {
  id: string;
  name: string;
  stored: boolean;
  /** Host this key talks to (TD-1718). Null keeps the tier URL. */
  base_url?: string | null;
}

// TD-5172: one row of a server's /models list.
export interface EndpointModel {
  id: string;
  context_window?: number | null;
  // TD-5189: the window the server was started with, when it says so.
  served_window?: number | null;
  input_price?: number | null;
  output_price?: number | null;
  // TD-5185: pricing.input_cache_read and top_provider.max_completion_tokens.
  cache_read_price?: number | null;
  // TD-5526: pricing.input_cache_write.
  cache_write_price?: number | null;
  max_output_tokens?: number | null;
  // TD-5435: whether the server says the model reads images; null when it does not say.
  vision?: boolean | null;
}

// TD-5172: reply to list_endpoint_models. `error` is plain text for the
// user; the key never appears.
export interface EndpointModels extends DaemonEvent {
  type: "endpoint_models";
  seq: number;
  base_url: string;
  models: EndpointModel[];
  error?: string | null;
}

// TD-5180: a server on this computer that answered with a model list.
export interface LocalServer {
  name: string;
  base_url: string;
  models: EndpointModel[];
}

// TD-5180: reply to scan_local_servers. `servers` are the ones that listed
// models, in config order; `checked` is every URL asked (empty: none listed).
export interface LocalServers extends DaemonEvent {
  type: "local_servers";
  seq: number;
  servers: LocalServer[];
  checked: string[];
}

// TD-5172: reply to test_model.
/** TD-5241: reply to get_preset_roles. The four maps setup_state carries
 *  for the active model, for model `preset`. */
export interface PresetRoles extends DaemonEvent {
  type: "preset_roles";
  preset: string;
  tier_slugs?: Record<string, string | null>;
  tier_credentials?: Record<string, string | null>;
  tier_loopback?: Record<string, boolean>;
  tier_cards?: Record<string, TierCard>;
  /** JOURNEY1-10: the entry's "Brain opens every message" switch. */
  brain_every_message?: boolean;
}

/** TD-5240: whether one model can run right now. `detail` is one sentence
 *  for the picker's row, empty when ready. */
export interface PresetReady {
  preset: string;
  status: "ready" | "no_key" | "server_down" | "no_grok";
  detail?: string;
}

/** TD-5240: reply to check_presets, one row per model. */
export interface PresetReadiness extends DaemonEvent {
  type: "preset_readiness";
  rows: PresetReady[];
}

/** TD-5518: one step that gives the model a larger window. */
export interface WindowFix {
  text: string;
  command: string;
}

/** TD-5518: what Ollama says the tested model holds. `note` is what the
 *  engine changed to get there; `warning` is empty when it is enough. */
export interface TestedWindow {
  tokens: number;
  note: string;
  warning: string;
  fixes: WindowFix[];
}

export interface ModelTested extends DaemonEvent {
  type: "model_tested";
  seq: number;
  preset: string;
  ok: boolean;
  reply: string;
  detail: string;
  /** TD-5516: settings the model's server refused, so requests go without them. */
  left_out?: string[];
  /** TD-5518: null when the server does not say what it holds. */
  window?: TestedWindow | null;
}

/**
 * TD-5203: config.yaml as Settings → Configuration shows it. `defs` and
 * `defaults` come on the reply to get_config_editor only; an edit's ack
 * leaves both empty and the window keeps what it has. A `secrets` map's
 * values are where each lives ("keychain" or "config"), never the value.
 */
export interface ConfigEditor extends DaemonEvent {
  type: "config_editor";
  seq: number;
  root: string;
  defs: Record<string, ConfigModelDef>;
  values: Record<string, JsonValue>;
  /** Every key path the file itself sets. */
  set_paths: ConfigPathPart[][];
  /**
   * Paths written through a YAML anchor, alias or merge. They, and every key
   * under them, are edited in the file by hand.
   */
  locked_paths: ConfigPathPart[][];
  // TD-5419: keys the machine policy pins, shown disabled with managed_note.
  managed_paths?: ConfigPathPart[][];
  managed_note?: string;
  /** Reset value of each key at a fixed place, by JSON.stringify(path). */
  defaults: Record<string, JsonValue>;
  version: string;
  file: string;
  edit: ConfigEdit | null;
  /** The file had been changed outside the app; those changes are in use since this event (TD-5536). */
  loaded_changes?: boolean;
}

export type ConfigRejectCode =
  | "invalid"
  | "not_editable"
  | "secret"
  | "stale"
  | "not_found"
  | "write_failed"
  | "managed";

/** TD-5203: an edit that was not written; the file is untouched. */
export interface ConfigValueRejected extends DaemonEvent {
  type: "config_value_rejected";
  seq: number;
  action: "set" | "reset";
  path: ConfigPathPart[];
  code: ConfigRejectCode;
  message: string;
}

// TD-1101: reply to validate_api_key — a one-token live probe of the
// stored key. `detail` is actionable text; the key never appears.
export interface ApiKeyValidated extends DaemonEvent {
  type: "api_key_validated";
  seq: number;
  ok: boolean;
  detail: string;
  // TD-5200: the request's credential, echoed so Settings shows the verdict
  // on that key's row. Null when the request named none (first-run check).
  credential?: string | null;
}

// TD-1104 doctor: one row per check. `skip` means not applicable (no key
// to validate, no workspace open) — not a failure. `fix` is the concrete
// remedy, present exactly when status is "fail". `warn` (TD-5279) is a
// setting that works as chosen and is worth knowing about.
export interface DiagnosticCheck {
  name: string;
  status: "ok" | "fail" | "skip" | "warn";
  detail: string;
  fix?: string | null;
}

export interface DiagnosticsReport extends DaemonEvent {
  type: "diagnostics_report";
  seq: number;
  checks: DiagnosticCheck[];
}

// TD-1706 usage view: one bucket's spend on one tier. `key` is a session
// id, an ISO day, or the ISO day the week opened on, per `bucket`.
// classifier_cost stays on its own field exactly as it does in the audit
// store — folding it into cost would make this disagree with the meter.
export interface UsageRollup {
  bucket: "session" | "day" | "week";
  key: string;
  tier: string;
  prompt_tokens: number;
  cached_prompt_tokens: number;
  completion_tokens: number;
  cost: number;
  classifier_cost: number;
}

/** TD-5399: where the backup would go, its size, and the free space there. */
export interface DataBackupPlan extends DaemonEvent {
  type: "data_backup_plan";
  target: string;
  files: number;
  size_bytes: number;
  free_bytes: number;
  enough_space: boolean;
  written_by: string;
}

/** TD-5399: the backup's result; on success, restart to carry on. */
export interface DataBackupDone extends DaemonEvent {
  type: "data_backup_done";
  ok: boolean;
  target: string;
  files: number;
  size_bytes: number;
  error?: string;
}

export interface UsageReport extends DaemonEvent {
  type: "usage_report";
  seq: number;
  rows: UsageRollup[];
}

// TD-1706: where the export landed. `rows` is the model-call record count
// written, so the client can say "42 calls" rather than claim success
// over an empty file.
export interface UsageExported extends DaemonEvent {
  type: "usage_exported";
  seq: number;
  format: "jsonl" | "csv";
  path: string;
  rows: number;
}

/** One page, newest first; `chain` on the first page only (TD-5421). */
export interface AuditRows extends DaemonEvent {
  type: "audit_rows";
  seq: number;
  rows: AuditRow[];
  next_cursor: string | null;
  /** The request's cursor, echoed: null for a first page. */
  cursor: string | null;
  chain: AuditChainCheck | null;
  sources: string[];
}

/** Where the audit export landed, and the chain check in its header (TD-5421). */
export interface AuditExported extends DaemonEvent {
  type: "audit_exported";
  seq: number;
  format: "jsonl" | "csv";
  path: string;
  rows: number;
  chain: AuditChainCheck;
}

/** TD-5425: one file of a support bundle. */
export interface SupportBundleEntry {
  name: string;
  what: string;
  size_bytes: number;
}

/** TD-5425: what the support bundle will hold, before it is saved. */
export interface SupportBundlePlan extends DaemonEvent {
  type: "support_bundle_plan";
  seq: number;
  plan_id: string;
  entries: SupportBundleEntry[];
}

/** TD-5425: where the support bundle landed, and its size. */
export interface SupportBundleSaved extends DaemonEvent {
  type: "support_bundle_saved";
  seq: number;
  path: string;
  size_bytes: number;
}

/** Attach asked for a seq the on-disk window dropped (TD-2901).
 *  Connection-scoped: seq is fixed at 1 and does not belong to the
 *  session log. The client jumps lastSeq to earliest_seq-1 so replay
 *  from the kept window is not a false gap. */
export interface LogTrimmed extends DaemonEvent {
  type: "log_trimmed";
  session_id: string;
  requested_from_seq: number;
  earliest_seq: number;
}

/** One tool call on a restored assistant message (TD-5201): the call only,
 *  never what it returned. The replayed window carries its own results. */
export interface HistoryTool {
  tool_call_id: string;
  name: string;
  arguments: Record<string, unknown>;
}

/** One message from before the replayed window, as the saved conversation
 *  keeps it (TD-5201). A "summary" stands for `folded_turns` earlier user
 *  turns whose own messages are gone. `user_index` numbers a user message
 *  from the start of the session, as the window numbers its user turns. */
export interface HistoryMessage {
  role: "user" | "assistant" | "summary";
  text: string;
  tools: HistoryTool[];
  user_index: number | null;
  folded_turns: number;
}

/** The conversation from before the replayed window (TD-5201), sent after
 *  `log_trimmed` to a hello that asked for `"history"`. Connection-scoped:
 *  seq fixed at 1, never in the session log. `user_turns` is how many user
 *  turns come before the window's first replayed one; null, with no
 *  messages, when the two could not be lined up, so no turn gets a number.
 *  `truncated` says older messages were left out. */
export interface ConversationHistory extends DaemonEvent {
  type: "conversation_history";
  session_id: string;
  messages: HistoryMessage[];
  user_turns: number | null;
  truncated: boolean;
}

/** One artifact on artifact_list (TD-3201). Path, not bytes.
 *  kind "sent_file" (TD-5143) is a copy the agent sent: it always carries
 *  name, size, sha256 and tool_call_id, and its path is the folder
 *  artifacts/<id>, never opened. A daemon before TD-5143 omits kind. */
export interface ArtifactEntry {
  artifact_id: string;
  title: string;
  mime: string;
  path: string;
  kind?: "artifact" | "sent_file";
  name?: string | null;
  size?: number | null;
  sha256?: string | null;
  caption?: string | null;
  tool_call_id?: string | null;
}

/** An artifact was recorded for this session (TD-3201). The optional
 *  fields are the sent_file ones on ArtifactEntry (TD-5143). */
export interface ArtifactReady extends DaemonEvent {
  type: "artifact_ready";
  session_id: string;
  artifact_id: string;
  title: string;
  mime: string;
  path: string;
  kind?: "artifact" | "sent_file";
  name?: string | null;
  size?: number | null;
  sha256?: string | null;
  caption?: string | null;
  tool_call_id?: string | null;
}

/** Response to list_artifacts (TD-3201). Connection-scoped. */
export interface ArtifactList extends DaemonEvent {
  type: "artifact_list";
  session_id: string;
  artifacts: ArtifactEntry[];
}

/** Response to open_artifact (TD-3201): metadata and path, not bytes.
 *  The optional fields are the sent_file ones on ArtifactEntry (TD-5143). */
export interface Artifact extends DaemonEvent {
  type: "artifact";
  session_id: string;
  artifact_id: string;
  title: string;
  mime: string;
  path: string;
  kind?: "artifact" | "sent_file";
  name?: string | null;
  size?: number | null;
  sha256?: string | null;
  caption?: string | null;
  tool_call_id?: string | null;
}

/** Bytes for read_artifact_chunk (TD-5143). Connection-scoped: seq is fixed
 *  at 1 and never logged. error_code set means empty data; offset == size
 *  answers eof with no data. */
export interface ArtifactChunk extends DaemonEvent {
  type: "artifact_chunk";
  session_id: string;
  artifact_id: string;
  offset: number;
  size: number;
  sha256: string;
  data_b64: string;
  eof: boolean;
  error_code: string | null;
}

export interface Error extends DaemonEvent {
  type: "error";
  session_id?: string | null;
  code: string;
  message: string;
  /** TD-5015: set when another computer sent this error with no session id;
   *  `message` then starts "On <name>: ". Local-only stores ignore these. */
  machine?: string | null;
  /** TD-5144: the client message type this error answers, when the sender
   *  knows it (a hub refusing a forwarded verb). Absent from older daemons. */
  in_reply_to?: string | null;
  /** TD-5158: the steering proposal a refused accept, edit or reject named.
   *  Absent from older daemons. */
  proposal_id?: string | null;
  /** TD-5132: the line comments a refused `submit_line_comments` carried.
   *  Absent from older daemons. */
  comment_ids?: string[] | null;
  /** TD-5508: the `message_id` of the user_message this refuses. Absent when
   *  it had none, and from older daemons. */
  message_id?: string | null;
  /** TD-5537: why each field of a refused form was refused, by the form's
   *  field name. Absent when no field is to blame, and from older daemons. */
  fields?: Record<string, string> | null;
}

/** A browser screenshot written to the session dir (TD-1710). Path, not bytes. */
export interface ScreenFrame extends DaemonEvent {
  type: "screen_frame";
  session_id: string;
  path: string;
  mime: string;
  width?: number | null;
  height?: number | null;
  tool_call_id?: string | null;
}

/** Process-wide computer-use kill-switch (TD-3404). Connection-scoped, seq=1.
 *  `killed=true` also clears Screen-pane glow and cursor (TD-3402). */
export interface CuKillState extends DaemonEvent {
  type: "cu_kill_state";
  killed: boolean;
  /** CU-05: Stop held here, but the machine-wide stop-file could not be written. */
  file_error?: string | null;
  /** Why, when the stop-file holds a known takeover line: "paused" (the person
   *  used the mouse or keyboard) or "stopped" (Escape twice). Null: a plain stop. */
  reason?: "paused" | "stopped" | null;
}

/** Computer-use episode open/close (TD-3407). Glow follows this tag. */
export interface CuSession extends DaemonEvent {
  type: "cu_session";
  session_id: string;
  active: boolean;
}

/** Bring the window forward after a local CU episode ends (TD-4832).
 *  Live-only (never logged, so replay cannot re-trigger it); the host
 *  no-ops outside Tauri. Connection-scoped; seq is 1. */
export interface FocusWindow extends DaemonEvent {
  type: "focus_window";
  reason?: string;
}

/** Reply to design_hit_test (TD-3403 / TD-3406). Connection-scoped; seq is 1. */
export interface DesignHitBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface DesignHit extends DaemonEvent {
  type: "design_hit";
  session_id: string;
  x: number;
  y: number;
  xpath?: string | null;
  role?: string | null;
  attributes: Record<string, string>;
  box?: DesignHitBox | null;
  styles: Record<string, string>;
}

/** Computer-use OS permission / integrity report (TD-3302, TD-3303). Connection-scoped. */
export interface CuPermissions extends DaemonEvent {
  type: "cu_permissions";
  granted: boolean;
  screen_recording: boolean;
  accessibility: boolean;
  screen_recording_url: string;
  accessibility_url: string;
  first_run: boolean;
  platform: "macos" | "windows" | "linux";
  no_gate: string;
  uipi: string;
  secure_desktop: string;
  elevated: boolean;
  uipi_applies: boolean;
  secure_desktop_applies: boolean;
  session_type: string;
  wayland: string;
  wayland_applies: boolean;
  xtest: string;
  xtest_applies: boolean;
  no_display: string;
  no_display_applies: boolean;
  // TD-4823: the host's own diagnosis; optional so older daemons still parse.
  actuation_path?: "host" | "daemon" | "mock" | "none" | "";
  signing?: "identity" | "adhoc" | "unsigned" | "";
  bundle_path?: string;
  stale_screen_recording?: boolean;
  stale_accessibility?: boolean;
  unbundled_dev_binary?: boolean;
  fix_screen_recording?: string;
  fix_accessibility?: string;
  reset_supported?: boolean;
  reset_error?: string;
}

export interface ContextCompacted extends DaemonEvent {
  type: "context_compacted";
  session_id: string;
  dropped_messages: number;
  kept_messages: number;
  tokens_before: number;
  tokens_after: number;
  /** What asked for it (TD-5109); older daemons omit it, meaning "auto".
   *  `inflight_trim` is not compaction: the loop trimmed this turn's tool
   *  results, no message left, and `dropped_messages` counts the results
   *  trimmed (TD-5150). `clear_stale` is not compaction either: tool
   *  results from earlier turns became one-line placeholders, no message
   *  left, and `dropped_messages` counts the results cleared (TD-5115).
   *  `size_refusal`: the model's host refused the request as too big, so
   *  the loop shrank it and sent it again; `dropped_messages` counts the
   *  images removed and `images_shrunk` those made smaller, both 0 when
   *  only the window was lowered (TD-5456, TD-5556).
   *  `fold`: a long turn passed its fold point, so its older steps became
   *  one note with the task list; `dropped_messages` counts the messages
   *  folded away (TD-5460). */
  trigger?:
    | "auto"
    | "manual"
    | "from_here"
    | "inflight_trim"
    | "clear_stale"
    | "size_refusal"
    | "fold";
  guidance?: string | null;
  /** Why no new summary was written (TD-5519): the summary model failed, so
   *  the last good summary stayed whole, with the newest messages under it,
   *  shortened. Null, or left out by an older daemon, when it was written. */
  fallback?: string | null;
  /** Images made smaller and still sent, with `size_refusal` (TD-5556).
   *  An older daemon leaves it out. */
  images_shrunk?: number;
}

/**
 * How full the context window is for the next model call (TD-5109).
 * `tier` is the role; `compact_at` is where auto-compaction triggers.
 */
export interface ContextUsage extends DaemonEvent {
  type: "context_usage";
  session_id: string;
  tier: string;
  used_tokens: number;
  context_window: number;
  compact_at: number;
  /** The model the figures are for (TD-5120). Null or absent from an older
   *  daemon. */
  model?: string | null;
  /** 1-based position of the backup endpoint in use, 0 (or absent) for the
   *  tier's own model (TD-5120). */
  fallback?: number;
}

/** A task list item's state (TD-5122). `blocked`: the model can't do it, and
 *  `note` says why (TD-5459). `dropped`: the job goes without it, and `note`
 *  says why. */
export type TaskStatus = "pending" | "in_progress" | "done" | "blocked" | "dropped";

export interface TaskListItem {
  content: string;
  status: TaskStatus;
  /** The real check for the item (TD-5459). Absent or null from an older daemon. */
  check?: string | null;
  /** What was done or found; the reason for a blocked (TD-5459) or a dropped
   *  item. */
  note?: string | null;
  /** The app added the item, not the model. Absent from an older daemon. */
  by_app?: boolean;
  /** The app opened the item again after the model had ticked it off, or kept it
   *  when a later list left it out. Absent from an older daemon. */
  kept_open?: boolean;
}

/** The session's whole task list after the native loop's `task_list` tool
 *  changed it (TD-5122). The newest one is the list; empty clears it. */
/** The goal the agent wrote for its work, heading its list (TD-5466). */
export interface WorkGoal {
  /** The user's request, in the agent's words, or in the user's own when the
   *  app wrote it (TD-5524). */
  request: string;
  /** What top quality means for this task. */
  quality: string;
  /** How the work will be checked. */
  check: string;
}

export interface TaskList extends DaemonEvent {
  type: "task_list";
  session_id: string;
  items: TaskListItem[];
  /** TD-5466. Absent or null before a goal is written, and from an older daemon. */
  goal?: WorkGoal | null;
}

/** What the todo loop did (TD-5459): asked for a list, sent the model back
 *  to an open item, started or finished a review round, asked the setup's
 *  stronger model about a stuck job, or paused. `older_asked`: it asked whether
 *  the message wants the work still open from before. `compared`: the end of a
 *  turn without a list is compared with the request. `promise_asked`: it asked
 *  about words that stood for work: a promise, or a call that never ran. The chat
 *  shows none of the three, nor the line that answers them (app-ask.ts). */
export type TodoLoopKind =
  | "list_asked"
  | "sent_back"
  | "review_started"
  | "review_clean"
  | "review_failed"
  | "review_unchecked"
  | "review_limit"
  | "advice_asked"
  | "advice_given"
  | "advice_failed"
  | "older_asked"
  | "compared"
  | "promise_asked"
  | "paused"
  | "goal_set"
  | "goal_changed";

/** The todo loop acted on the model's task list (TD-5459). */
export interface TodoLoop extends DaemonEvent {
  type: "todo_loop";
  session_id: string;
  kind: TodoLoopKind;
  round: number;
  /** How many review rounds the turn may run (TD-5522); 0 when uncounted. */
  round_limit?: number;
  open_items: number;
  next_item: string | null;
  /** The new goal, on `goal_set` and `goal_changed` (TD-5466). */
  goal?: WorkGoal | null;
  /** On `goal_set`: the agent wrote no goal, so the app wrote it from the
   *  user's own message (TD-5524). */
  by_app?: boolean;
  /** The items left blocked, on the events that end a review (TD-5520). */
  blocked_items?: string[];
  /** The check that still fails, on `review_failed`, or that has not passed, on
   *  `review_unchecked` (TD-5520). */
  check?: string | null;
  /** On `older_asked`: a mark of the work it named, for the daemon alone. */
  about?: string | null;
  /** A note of this turn asked for the goal line. Absent from an older daemon. */
  asks_goal?: boolean;
  /** The stronger model, on the three advice kinds. */
  model?: string | null;
  /** What it answered, on `advice_given`. */
  advice?: string | null;
}

/** The agent's answer to whether its work brought the project closer to its
 *  goal (TD-5466). `scope`: `step` after a step that changed the work, `item`
 *  after it marked items done. A `not_closer` step is undone (`undone`)
 *  unless `kept`; a `not_sure` one waits for its check, unless `kept`: no change
 *  was seen since the last not sure. `goal` is the comparison before the turn ends: `closer` says
 *  the goal is met, `not_closer` that `reason` is missing and is on the list
 *  now, `needs_user` that only the person can give `reason`. An item that is
 *  not `closer` is reopened, or `kept` as done when no change was seen since it
 *  was last reopened (TD-5521). */
export interface GoalCheck extends DaemonEvent {
  type: "goal_check";
  session_id: string;
  scope: "step" | "item" | "goal";
  answer: "closer" | "not_closer" | "not_sure" | "needs_user" | "unanswered";
  reason: string | null;
  item: string | null;
  /** On a goal: what the chat's jobs left missing without a clear end. Absent from an
   *  older daemon. */
  left?: string | null;
  kept: boolean;
  undone: string[];
  undo_note: string | null;
}

/** A background shell job's state (TD-5137). `lost`: the daemon restarted
 *  while it ran. */
export type ShellJobStatus = "running" | "exited" | "stopped" | "lost";

export interface ShellJobInfo {
  job_id: string;
  command: string;
  status: ShellJobStatus;
  exit_code: number | null;
  /** Unix seconds. */
  started_at: number;
  ended_at: number | null;
}

/** The session's background shell jobs after any of them changed
 *  (TD-5137). The newest one is the list; the daemon owns the jobs. */
export interface ShellJobs extends DaemonEvent {
  type: "shell_jobs";
  session_id: string;
  jobs: ShellJobInfo[];
}

export type WorkerState =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "done"
  | "failed"
  | "stopped"
  | "interrupted";

/** One background `delegate` worker (TD-5299). It belongs to the turn that started it. */
export interface WorkerJobInfo {
  worker_id: string;
  label: string;
  kind: string;
  agent?: string | null;
  task: string;
  state: WorkerState;
  stopped?: string | null;
  calls: number;
  cost_usd: number;
  started_at: number;
  ended_at?: number | null;
  branch?: string | null;
  worktree_path?: string | null;
  last_step: string;
}

/** The session's background workers after one changed. The newest event is the list. */
export interface WorkerJobs extends DaemonEvent {
  type: "worker_jobs";
  session_id: string;
  workers: WorkerJobInfo[];
}

/** A background worker settled: its summary and steps, for the window only. */
export interface WorkerResult extends DaemonEvent {
  type: "worker_result";
  session_id: string;
  worker_id: string;
  state: WorkerState;
  summary: string;
  transcript: WorkerStep[];
  branch?: string | null;
  stopped?: string | null;
}

/** TD-5423: a `delegate` or `workflow` call started a child's run. Logged
 *  once per run, at spawn, while that call is being dispatched, so the call
 *  it names is the latest earlier `tool_call` with `parent_call_id`. Every
 *  event of the run carries the same `worker_id`. */
export interface WorkerRunStarted extends DaemonEvent {
  type: "worker_run_started";
  session_id: string;
  worker_id: string;
  parent_call_id: string;
}

/** A session's worktree changed: made, set up, or closed (TD-5126). */
export interface WorktreeState extends DaemonEvent {
  type: "worktree_state";
  session_id: string;
  worktree: SessionWorktreeInfo | null;
  note: string;
}

/** One item of a done-check after it ran (TD-5124). */
export interface StopCheckItem {
  /** The check as configured (`$ ...` or a statement), or the goal. */
  item: string;
  source: "workspace" | "goal";
  via: "shell" | "worker";
  passed: boolean;
  /** False when it could not be judged (a declined command, no verdict). */
  decided?: boolean;
  /** The command output's start and tail, or the worker's reply. */
  detail?: string;
}

/** The done-check ran because the model ended an interactive turn
 *  (TD-5124). `retry`: the failure went back to the model and the turn goes
 *  on. `failed`: still failing after `max_retries` tries, so the turn ends
 *  with `stop_check_failed`. `unchecked`: no item failed, but one could not be judged. */
export interface StopCheck extends DaemonEvent {
  type: "stop_check";
  session_id: string;
  outcome: "passed" | "retry" | "failed" | "unchecked";
  attempt: number;
  max_retries: number;
  items: StopCheckItem[];
}

export type HookEventName = "session_start" | "user_prompt" | "before_tool" | "after_tool" | "stop";
export type HookResult = "ok" | "context" | "block" | "ask" | "error" | "timeout";

/** One hook ran (TD-5134). `block` refused the prompt, call or stop with
 *  `reason`; `ask` made a call that would have run wait for approval;
 *  `error` and `timeout` changed nothing. Hooks only ever tighten. */
export interface HookRun extends DaemonEvent {
  type: "hook_run";
  session_id: string;
  /** `<source>:<event>:<index>`. */
  hook_id: string;
  source: "user" | "workspace";
  event: HookEventName;
  command: string;
  result: HookResult;
  exit_code?: number | null;
  reason?: string;
  context?: string;
  output?: string;
  duration_ms: number;
  tool_name?: string | null;
  tool_call_id?: string | null;
}

/** One active hook on the inspector, with its last run this session. */
export interface HookInfo {
  id: string;
  source: "user" | "workspace";
  event: HookEventName;
  command: string;
  name?: string | null;
  timeout_seconds: number;
  tools?: string[];
  last?: HookRun | null;
}

/** Response to `get_hooks` (TD-5134). A workspace's hooks are listed only
 *  while its config applies; `workspace_state` is its trust state. */
export interface HooksState extends DaemonEvent {
  type: "hooks_state";
  session_id: string;
  hooks: HookInfo[];
  workspace_state?: string;
  workspace_error?: string | null;
}

/** The session's goal after `/goal` set or cleared it, or a done-check met
 *  it (TD-5124). `goal` is null once cleared. The newest one is the goal. */
export interface SessionGoal extends DaemonEvent {
  type: "session_goal";
  session_id: string;
  goal: string | null;
  change: "set" | "cleared" | "met";
}

export interface TierSwitched extends DaemonEvent {
  type: "tier_switched";
  session_id: string;
  tier: "brain" | "worker" | "validator";
  previous?: "brain" | "worker" | "validator" | null;
}

/** A tier's endpoint failed after its retry budget and the turn moved to the
 *  next backup in its `fallbacks` (TD-5120). `reason` is the error code; an
 *  account out of credit (`insufficient_credits`, `quota_exhausted`) moves it
 *  at once.
 *  Hosts are hostname:port. Later calls in the turn stay on the backup. */
export interface ModelFallback extends DaemonEvent {
  type: "model_fallback";
  session_id: string;
  tier: "brain" | "worker" | "validator";
  from_model: string;
  from_host: string;
  to_model: string;
  to_host: string;
  fallback: number;
  reason: string;
}

/** One persisted job on job_list (TD-3805). */
export interface JobEntry {
  id: string;
  workspace: string;
  instruction: string;
  cadence: string | null;
  next_run: string | null;
  deliver_to: "window" | "slack" | "ntfy" | "email";
  /** One address when deliver_to is email (TD-3820). */
  email_to?: string | null;
  paused: boolean;
  /** IANA zone the cadence is evaluated in. Absent or null is legacy UTC. */
  timezone?: string | null;
  /** Catalog preset name. Absent or null means use the window's current preset. */
  preset?: string | null;
  /** Engine kind. Absent or null means use the window's current engine. */
  engine?: "native" | "grok" | null;
  /** Seconds a slot may be late and still run. Absent or null means always run (TD-3813). */
  grace?: number | null;
  /** Extra tries after the first scheduled fire (TD-3814). Absent or 0 means never retry. */
  retries?: number | null;
  /** Seconds between those tries. Absent or null when retries is 0. */
  retry_delay?: number | null;
  /** Tries already used for the slot in progress. Above 0, a retry is waiting
   *  and the window does not notify until the slot finishes. */
  attempt?: number | null;
  /** Seconds this job's turn may run. Absent or null uses `scheduler.max_run_seconds` (TD-3819). */
  max_run?: number | null;
  /** Another job's id, started once after this one ends ok (TD-3817). Null means none. */
  then?: string | null;
  /** Local .ics that can block a regular slot (TD-3818). Null means none. */
  skip_calendar?: string | null;
  /** Substrings joined by `|`. Null or blank matches every event. */
  skip_match?: string | null;
  /** The last fire's receipt (TD-3807). Null until the job has run once.
   *  `missed` is a slot skipped for lateness, not a failed turn (TD-3813).
   *  `waiting` is a run parked on an approval card (TD-3815).
   *  `skipped` is a regular slot blocked by a local calendar (TD-3818). */
  last_run: string | null;
  last_status: "ok" | "failed" | "missed" | "waiting" | "skipped" | null;
  /** How the job of an `ok` run ended (TD-5521). Null when its turn was no job. */
  last_outcome?: TurnOutcome | null;
  last_summary: string | null;
  last_session_id: string | null;
  /** TD-5263: `agent` is a job saved from the agent's proposal card. */
  origin?: "user" | "agent";
  /** TD-5263: such a job ignores skip-all unless this is set. */
  allow_skip_all?: boolean;
  /** Mail outcome of the last fire. Null unless that fire was email (TD-3820). */
  last_delivery?: "ok" | "failed" | null;
  last_delivery_error?: string | null;
  /** True while a turn for this job is in flight (TD-3809). Not stored. */
  running: boolean;
  /** `stop_job` was asked for and the turn has not ended yet (TD-5533). */
  stopping?: boolean;
}

/** Response to every verb that lists or changes a job (TD-3805), and pushed when a run
 *  starts and ends. Connection-scoped. */
export interface JobList extends DaemonEvent {
  type: "job_list";
  jobs: JobEntry[];
  /** ARTSCHED-32: rows of jobs.json this build cannot read; kept in the file as they are. */
  unreadable?: number;
  /** Ids of deleted jobs `restore_job` can still bring back (TD-5533). */
  restorable?: string[];
  /** The job whose `save_job` this list answers, null for any other list; left
   *  out by an engine from before TD-5537. */
  saved?: string | null;
}

/** One fire on job_runs (TD-3811). `scheduled_for` is null for Run now and for a chained fire. */
export interface JobRunEntry {
  started_at: string;
  scheduled_for: string | null;
  /** `chained` is a fire started because another job ended ok (TD-3817). */
  trigger: "schedule" | "manual" | "chained";
  /** `missed` is a slot skipped for lateness (TD-3813).
   *  `waiting` is a run parked on an approval card (TD-3815).
   *  `skipped` is a regular slot blocked by a local calendar (TD-3818).
   *  Its summary is `calendar`, not the event title. */
  status: "ok" | "failed" | "missed" | "waiting" | "skipped";
  /** As `JobEntry.last_outcome` (TD-5521). */
  outcome?: TurnOutcome | null;
  summary: string | null;
  session_id: string | null;
  /** 1-based try when the job retries (TD-3814). Null on Run now and when retries is 0. */
  attempt?: number | null;
  /** Budget for the slot, `retries + 1`. Null alongside `attempt`. */
  attempts?: number | null;
  /** Names the parent of a chained fire (TD-3817). Null on a slot and on Run now. */
  note?: string | null;
  /** Mail outcome for this fire (TD-3820). Null unless the channel is email. */
  delivery?: "ok" | "failed" | null;
  delivery_error?: string | null;
}

/** Response to list_job_runs (TD-3811). Connection-scoped. Newest first. */
export interface JobRuns extends DaemonEvent {
  type: "job_runs";
  job_id: string;
  runs: JobRunEntry[];
}

export interface GrokCommand {
  name: string;
  description?: string;
}

export interface GrokCommands extends DaemonEvent {
  type: "grok_commands";
  session_id: string;
  commands: GrokCommand[];
}

export interface GrokPlanEntry {
  content: string;
  status?: string;
}

export interface GrokPlan extends DaemonEvent {
  type: "grok_plan";
  session_id: string;
  markdown?: string;
  entries?: GrokPlanEntry[];
}

export interface GrokMode extends DaemonEvent {
  type: "grok_mode";
  session_id: string;
  mode: string;
  modes?: string[];
  /** Model the Grok CLI is using. Additive; older daemons omit it. */
  model?: string | null;
}

export interface GrokPreview extends DaemonEvent {
  type: "grok_preview";
  session_id: string;
  kind: "image" | "video" | "html" | "pdf" | "url";
  path?: string | null;
  url?: string | null;
  title?: string;
}

export interface GrokSessionEntry {
  id: string;
  title: string;
  cwd?: string;
  updated_at?: string;
}

export interface GrokSessionList extends DaemonEvent {
  type: "grok_session_list";
  sessions: GrokSessionEntry[];
}

export interface GrokExtension {
  kind: "mcp" | "skill" | "plugin";
  name: string;
  detail?: string;
}

export interface GrokExtensions extends DaemonEvent {
  type: "grok_extensions";
  items: GrokExtension[];
}

/** Response to parse_job (TD-3803). Connection-scoped. Not saved. */
export interface JobDraftReply extends DaemonEvent {
  type: "job_draft";
  ok: boolean;
  detail?: string;
  workspace?: string | null;
  instruction?: string | null;
  cadence?: string | null;
  next_run?: string | null;
  deliver_to?: "window" | "slack" | "ntfy" | "email" | null;
  email_to?: string | null;
  paused?: boolean;
}

/** One template on job_templates (TD-3816). Cadence is the phrase, not cron. */
export interface JobTemplateEntry {
  id: string;
  name: string;
  builtin: boolean;
  instruction: string;
  cadence: string | null;
  next_run: string | null;
  deliver_to: "window" | "slack" | "ntfy" | "email";
  email_to?: string | null;
  grace: number | null;
  retries: number;
  retry_delay: number | null;
  /** Seconds, or null to use `scheduler.max_run_seconds` (TD-3819). */
  max_run?: number | null;
  preset: string | null;
  engine: "native" | "grok" | null;
  workspace: string | null;
}

/** Response to list / save / delete template (TD-3816). Connection-scoped. */
export interface JobTemplates extends DaemonEvent {
  type: "job_templates";
  templates: JobTemplateEntry[];
  /** UPGRADE-02: the user's templates were saved by a newer TST Desk. */
  saved_by_newer?: boolean;
}

/** Response to get_session_job_source (TD-3816). Connection-scoped. Not saved. */
export interface SessionJobSource extends DaemonEvent {
  type: "session_job_source";
  session_id: string;
  workspace: string;
  preset: string | null;
  engine: "native" | "grok" | null;
  instruction: string;
}

/** Reply to transcribe (TD-4701). Connection-scoped. detail is a code, never a URL. */
export interface Transcript extends DaemonEvent {
  type: "transcript";
  ok?: boolean;
  text?: string;
  detail?: string;
  error?: string | null;
}

/** Whether this computer can read a reply aloud (TD-5509). */
export interface ReadAloudInfo {
  /** absent: the download can be offered. unavailable: detail says why not. */
  status: "absent" | "downloading" | "ready" | "unavailable";
  total_bytes?: number;
  received_bytes?: number;
  detail?: string;
}

/** The voice's download as it goes, to every window and phone (TD-5509). */
export interface ReadAloudState extends DaemonEvent {
  type: "read_aloud_state";
  read_aloud: ReadAloudInfo;
}

/** Reply to read_aloud (TD-5509). Connection-scoped. A mono 16-bit WAV; empty = nothing to say. */
export interface ReadAloudAudio extends DaemonEvent {
  type: "read_aloud_audio";
  id: string;
  ok?: boolean;
  audio_b64?: string;
  detail?: string;
}

/** Reply to test_email (TD-3820). Connection-scoped. message never includes the password. */
export interface EmailTestResult extends DaemonEvent {
  type: "email_test_result";
  ok?: boolean;
  error_class?: string;
  message?: string;
}

/** GitHub connector snapshot (TD-4852). Connection-scoped. No token, no device code. */
export interface GithubStatus extends DaemonEvent {
  type: "github_status";
  enabled?: boolean;
  connected?: boolean;
  phase?: GithubPhase;
  user_code?: string;
  verification_uri?: string;
  login?: string | null;
  message?: string;
}

/** Microsoft connector snapshot (TD-4853). Connection-scoped. No token, no auth code. */
export interface MicrosoftStatus extends DaemonEvent {
  type: "microsoft_status";
  enabled?: boolean;
  connected?: boolean;
  phase?: MicrosoftPhase;
  account?: string | null;
  message?: string;
}

/** Google connector snapshot (TD-4854). Connection-scoped. No token, no secret, no auth code. */
export type CodeFeedState = "running" | "waiting" | "blocked" | "paused" | "done";
export type CodeFeedEventKind = "milestone" | "report" | "needs_you" | "window" | "note";

/** One project card from `cards/<id>.json` (TD-5440). `updated` is UTC ending in Z. */
export interface CodeFeedCard {
  id: string;
  title: string;
  order?: number;
  state?: CodeFeedState | null;
  owner?: string;
  where?: string;
  now?: string;
  next?: string;
  needs_you?: string;
  updated?: string | null;
  /** TD-5442: the feed version this card last changed at. */
  rev?: number | null;
}

/** One line of `events.jsonl` (TD-5440). */
export interface CodeFeedEntry {
  ts: string;
  card: string;
  kind?: CodeFeedEventKind;
  text: string;
  source?: string;
}

/** A feed file, or lines of one, that could not be read (TD-5440). */
export interface CodeFeedProblem {
  file: string;
  reason: string;
}

/** The Code feed (TD-5440). Seq fixed at 1. `events` are newest first.
 *  `machine` is null for this computer, else the paired computer the hub
 *  copied it from; `unsupported` says that computer has no Code feed. */
export interface CodeFeed extends DaemonEvent {
  type: "code_feed";
  folder?: string;
  available?: boolean;
  cards?: CodeFeedCard[];
  events?: CodeFeedEntry[];
  problems?: CodeFeedProblem[];
  read_at?: string | null;
  machine?: string | null;
  machine_name?: string | null;
  unsupported?: boolean;
  /** TD-5442: this feed's version (`<epoch>.<n>`). */
  rev?: string | null;
  events_rev?: number | null;
  /** TD-5442: set on a delta: only what changed since the feed `base`. */
  base?: string | null;
  /** On a delta: every card's id in order; a card not named is gone. */
  card_ids?: string[] | null;
  /** On a delta: keep the first `events_total` of (new events + held events); null: `events` is whole. */
  events_total?: number | null;
}

export interface GoogleStatus extends DaemonEvent {
  type: "google_status";
  enabled?: boolean;
  connected?: boolean;
  phase?: GooglePhase;
  account?: string | null;
  message?: string;
  client_secret_stored?: boolean;
}

/** One saved browser login as Settings lists it (TD-5472). It has no
 *  password field: none ever reaches the window. */
export interface BrowserLoginRow {
  site: string;
  url: string;
  username: string;
}

/** TD-5472: the saved logins, answering `browser_logins_list`,
 *  `browser_logins_import` and `browser_login_remove`. After an import it
 *  also says how many rows were imported and skipped, and which file was
 *  read; `error` says why an import or remove failed. */
export interface BrowserLogins extends DaemonEvent {
  type: "browser_logins";
  logins: BrowserLoginRow[];
  imported?: number | null;
  skipped?: number | null;
  import_path?: string | null;
  error?: string | null;
}

/** TD-5472: whether the imported export file was deleted. */
export interface BrowserImportFileDeleted extends DaemonEvent {
  type: "browser_import_file_deleted";
  path: string;
  ok: boolean;
  error?: string | null;
}

export type DaemonEventUnion =
  | Ready
  | SessionState
  | ConversationReset
  | FilesRestorePreview
  | AttachmentExtracted
  | FilesRestored
  | UserTurn
  | QueuedMessages
  | AssistantDelta
  | AssistantModel
  | AssistantReasoning
  | AssistantRetract
  | ToolCall
  | ToolResult
  | ShellOutput
  | ToolProgress
  | ApprovalRequest
  | QuestionRequest
  | QuestionAnswered
  | PlanReview
  | PlanReviewed
  | PlanPinned
  | DecisionLogged
  | CheckpointNotice
  | VerifyStarted
  | VerifyResult
  | CostUpdate
  | BoundaryUpdate
  | TurnComplete
  | TurnRetried
  | ProviderRetry
  | TierState
  | ContextCompacted
  | ContextUsage
  | TaskList
  | TodoLoop
  | GoalCheck
  | ShellJobs
  | WorktreeState
  | StopCheck
  | HookRun
  | HooksState
  | SessionGoal
  | SteeringReloaded
  | RuleActivated
  | TierSwitched
  | ModelFallback
  | InstructionStack
  | InstructionFiles
  | CommandList
  | ContextPins
  | SessionSearchResults
  | MemoryFiles
  | CharterDocument
  | AutonomyStart
  | AutonomySummary
  | MemoryProposal
  | SteeringProposal
  | SteeringDecision
  | SessionList
  | PolicyRules
  | SetupState
  | PairingCode
  | PairingCompleted
  | PhoneChange
  | StoreRecovered
  | EventUnreadable
  | PhonePermissionLapsed
  | ScheduleProposal
  | ScheduleProposalDecision
  | WorkerJobs
  | WorkerResult
  | WorkerRunStarted
  | McpImportPreview
  | MachineList
  | ApiKeyValidated
  | EndpointModels
  | LocalServers
  | ModelTested
  | PresetReadiness
  | PresetRoles
  | ConfigEditor
  | ConfigValueRejected
  | DiagnosticsReport
  | UsageReport
  | FolderTrustLocal
  | ReplayDone
  | UserMessageAccepted
  | DataBackupPlan
  | DataBackupDone
  | UsageExported
  | AuditRows
  | AuditExported
  | SupportBundlePlan
  | SupportBundleSaved
  | LogTrimmed
  | ConversationHistory
  | ArtifactReady
  | ArtifactList
  | Artifact
  | ArtifactChunk
  | Error
  | ScreenFrame
  | CuKillState
  | CuSession
  | FocusWindow
  | DesignHit
  | CuPermissions
  | JobList
  | CodeFeed
  | JobRuns
  | JobDraftReply
  | JobTemplates
  | SessionJobSource
  | GrokCommands
  | GrokPlan
  | GrokMode
  | GrokPreview
  | GrokSessionList
  | GrokExtensions
  | Transcript
  | ReadAloudState
  | ReadAloudAudio
  | EmailTestResult
  | GithubStatus
  | MicrosoftStatus
  | GoogleStatus
  | BrowserLogins
  | BrowserImportFileDeleted;
