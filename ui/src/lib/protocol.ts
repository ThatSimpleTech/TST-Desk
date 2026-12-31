// Written by core/scripts/generate_protocol.py from core/tstd/protocol.py (TD-5566).
// Do not edit it here: change the Python side, then run the script.
//
// `?` is a field that may be missing: an older peer does not know it, or the
// sender left it out. What a missing one means is in its comment.

// ── Base types ─────────────────────────────────────────────────────

/** Any JSON value. */
export type JsonValue =
  | null
  | boolean
  | number
  | string
  | JsonValue[]
  | { [key: string]: JsonValue };

/** Base class for client→daemon messages. */
export interface ClientMessage {
  type: string;
}

/** Base class for daemon→client events. Carries a session-scoped seq.
 *
 *  `ts` (TD-5457) is when the session's event log took the event, in Unix seconds. It
 *  travels with the event to disk and in every replay, so a window shows when a message
 *  happened rather than when it was opened. `null` for events logged before it existed, and
 *  for events that never go through a session's log. */
export interface DaemonEvent {
  type: string;
  /** Monotonic per-session event sequence */
  seq: number;
  /** When the session's event log took it, Unix seconds (TD-5457). Kept on disk and in
   *  every replay; null or absent for an event logged before the daemon stamped them. */
  ts?: number | null;
}

// ── Client → Daemon ────────────────────────────────────────────────

/** Opening handshake: token + protocol version.
 *
 *  `features` (TD-5015) is what the client opts into. `"machines"` makes a loopback or
 *  phone connection a *viewer*: its session lists carry other computers' rows and it gets
 *  `machine_list`. `"bridge"` is what a hub sends when it dials another computer; it makes
 *  the connection a machine peer. `"history"` (TD-5201) asks attach to send
 *  `conversation_history` after `log_trimmed`: a window rebuilds chats from it, a text
 *  stream has no use for it. Unknown names are ignored, so an old daemon ignores the whole
 *  field. */
export interface Hello extends ClientMessage {
  type: "hello";
  token: string;
  /** Validated by validate_hello() */
  version: number;
  /** Opt-ins (TD-5015, max 8). `"machines"` makes this connection a viewer: its
   *  session_list also carries other computers' rows and it gets `machine_list`.
   *  `"history"` (TD-5201) asks attach for `conversation_history` after `log_trimmed`.
   *  `"alerts"` (TD-5599), from a paired phone: this connection carries its alerts and
   *  nothing else. With `"alerts_begin"` as well: they were switched off meanwhile, so the
   *  endings from before are not sent. An older daemon ignores the field. */
  features?: string[];
}

/** Redeem a pairing code as the first frame, instead of hello (TD-5014).
 *
 *  Remote peers only. Success is an out-of-band `pair_ok` carrying the device's own key,
 *  then close 1000; the phone then reconnects with `hello`. `code` is normalized by the
 *  daemon, never logged. `device_name` is cleaned on the daemon side (empty is "Unnamed
 *  device"). `replaces` is the phone's current device key when it has one: once the new key
 *  is out, the device that key verifies as is removed and its connections closed. A legacy
 *  remote-token there retires nothing. Never logged. */
export interface Pair extends ClientMessage {
  type: "pair";
  code: string;
  device_name: string;
  /** Validated like hello's version */
  version: number;
  /** This phone's current device key when it is re-pairing, so the daemon drops the entry
   *  it replaces. Never a legacy remote-token. */
  replaces?: string | null;
  /** TD-5015: another computer pairing as a hub sends "machine". It grants nothing: a
   *  machine-kind device gets fewer verbs than a phone. Phones leave it out. */
  kind?: "phone" | "machine";
}

/** Open a workspace directory for a new session. */
export interface OpenWorkspace extends ClientMessage {
  type: "open_workspace";
  path: string;
  preset?: string | null;
  worktree?: boolean | null;
}

/** One text file riding along with a `user_message` (TD-1709).
 *
 *  `content_b64` carries the file's *bytes*, not a decode the client made first, so the
 *  daemon answers "is this text?" itself — see `attachments.py` for why that distinction is
 *  the whole gate. Nothing else is declared: a client-stated size or mime type would be a
 *  fact the daemon has to re-derive anyway, and two sources for one fact is how they start
 *  disagreeing. */
export interface Attachment {
  name: string;
  content_b64: string;
}

/** One `tst run --allow` or `--deny` rule (TD-5118).
 *
 *  The same `tool` and `args` globs as a `policy.rules` entry in `.tst/config.yaml`; the
 *  list it sits in gives the effect. */
export interface RunRule {
  tool: string;
  args: string;
}

export type OnAsk = "prompt" | "deny_and_continue";

/** Permissions for the one turn a `user_message` starts (TD-5118).
 *
 *  `allow` rules are `auto` and `deny` rules `never`, beside the workspace's own rules for
 *  that turn only: deny first as ever, so a workspace `ask` or `never` still wins over an
 *  allow, and a Class C call never runs without asking whatever the rules say. `on_ask`
 *  `deny_and_continue` answers every approval the turn would ask for with a refusal the
 *  model reads, so nothing waits for a person. `prompt` (the default) asks as any turn
 *  does.
 *
 *  The window never sends these; it only sees them echoed on a `user_turn`. */
export interface RunPermissions {
  allow: RunRule[];
  deny: RunRule[];
  on_ask: OnAsk;
  skip_all?: boolean;
}

/** A user message to the current session.
 *
 *  `attachments` is additive with a default (TD-1709): a client that never sends one
 *  behaves exactly as it did. The daemon decodes and vets them against the workspace's
 *  `attachments` caps before the message is enqueued, and refuses the whole message if any
 *  one fails.
 *
 *  `steer` (TD-5112) asks for the message to join the turn that is running when it arrives,
 *  at that turn's next tool-batch boundary: the window's Send now mid-turn sets it. Without
 *  it, or with no turn running, the message waits for a turn of its own, as before.
 *  Additive: a client that never sends it never steers.
 *
 *  `run_permissions` (TD-5118, `tst run`) hold for the turn this message starts and no
 *  other. Additive. A message carrying them always starts its own turn, so it may not also
 *  `steer`.
 *
 *  `only_if_idle` (TD-5160) refuses the message with `session_busy` when the session
 *  already owes a turn, checked in the same step that queues it, so two `tst run
 *  --continue` started together cannot both get in. Additive: a client that never sends it
 *  queues as before.
 *
 *  `wait_for_server` false (`tst run`) ends the turn this message starts with the server's
 *  error when its model server is down and the normal tries are spent. Without it the turn
 *  waits for the server. Additive.
 *
 *  `message_id` (TD-5508) is the sender's own id for the message, a new UUID per message.
 *  Once the message is saved the daemon answers `user_message_accepted` with it, and the
 *  `user_turn` it becomes has it as `turn_id`. The same id again is not a new message: it
 *  is only confirmed again, also after a restart. Additive: a client that sends no id gets
 *  no answer, as before. Only a UUID, since a restore writes the turn's id into a commit
 *  message.
 *
 *  `timezone` (TD-5534) is the IANA zone of the device the message was typed on. The model
 *  is told the day and the time there, and a job it proposes without a zone is in that one.
 *  Additive: without it, or with a name this engine does not know, the engine's own
 *  computer decides. */
export interface UserMessage extends ClientMessage {
  type: "user_message";
  session_id: string;
  content: string;
  /** TD-1709: additive — a client that never sends one behaves as it did. The daemon vets
   *  these against the workspace caps and refuses the whole message if any one fails. */
  attachments?: Attachment[];
  /** Send now mid-turn (TD-5112): join the running turn at its next tool-batch boundary.
   *  Omitted, or with no turn running, the message waits for a turn of its own. Additive:
   *  older daemons ignore it. */
  steer?: boolean;
  run_permissions?: RunPermissions | null;
  /** TD-5160: refuse with `session_busy` instead of queueing when the session already owes
   *  a turn (`tst run` sets it; the window does not). */
  only_if_idle?: boolean;
  /** False: end the turn with the server's error instead of waiting for a model server that
   *  is down (`tst run` sets it; the window does not). */
  wait_for_server?: boolean;
  /** TD-5508: this message's id, a lower-case UUID the window makes. The daemon answers
   *  `user_message_accepted` once the message is saved, and only confirms again when the
   *  same id comes back. Older daemons ignore it and answer nothing. */
  message_id?: string | null;
  /** TD-5534: this device's IANA time zone. The model is told the day and time the message
   *  was sent there. Omitted, the daemon's own is used. */
  timezone?: string | null;
}

/** Measure a staged PDF, DOCX or XLSX before it is sent (TD-5131).
 *
 *  The composer cannot read a document itself, so it asks the daemon that will receive the
 *  message: the text comes out on that machine, against that session's caps, and the answer
 *  is `attachment_extracted` on this connection. Nothing is stored or sent to the model;
 *  the same file on a `user_message` is extracted again, because the client is not trusted
 *  to carry an answer back. `request_id` is the composer's own, echoed. */
export interface ExtractAttachment extends ClientMessage {
  type: "extract_attachment";
  session_id: string;
  /** The composer's own id, echoed on the answer. */
  request_id: string;
  attachment: Attachment;
}

/** Send a message a restart left held (TD-5155).
 *
 *  `queued_id` names a row of the session's `queued_messages`. The message joins the loop's
 *  queue as if just sent: it starts a turn when the loop is free, so a drain hold refuses
 *  it like `user_message`. */
export interface SendQueued extends ClientMessage {
  type: "send_queued";
  session_id: string;
  queued_id: string;
}

/** Drop a message a restart left, held or following, unsent (TD-5155). */
export interface RemoveQueued extends ClientMessage {
  type: "remove_queued";
  session_id: string;
  queued_id: string;
}

/** Word a rule of the chat anew (TD-5597).
 *
 *  `text` is the rule as the window shows it. What the person writes is kept as it is, on
 *  one line; an empty text is refused, `remove_rule` takes one off. */
export interface EditRule extends ClientMessage {
  type: "edit_rule";
  session_id: string;
  text: string;
  new_text: string;
}

/** Remove a rule of the chat (TD-5597). */
export interface RemoveRule extends ClientMessage {
  type: "remove_rule";
  session_id: string;
  text: string;
}

/** Ask for older messages of a chat, or for the whole of one (TD-5597). */
export interface LoadHistory extends ClientMessage {
  type: "load_history";
  session_id: string;
  part: string;
}

/** One file a user message carried, as its chip shows it (CHAT-02). */
export interface TurnAttachment {
  name: string;
  size: number;
  document?: "pdf" | "docx" | "xlsx" | null;
}

/** Where one diff comment points, and what it says (TD-5132).
 *
 *  `path` is the absolute path the diff's `+++ b/` header named. `start_line` and
 *  `end_line` count lines of the file after that write, from 1, both inclusive. `id` is the
 *  window's own, so it can match the comment it sent to the `user_turn` that carried it. */
export interface LineCommentAnchor {
  id: string;
  path: string;
  start_line: number;
  end_line: number;
  body: string;
  /** Seq of the `tool_result` whose diff the comment was made on, so the window can carry
   *  the range through writes made before the comment's turn starts (a comment sent
   *  mid-turn). Echoed as sent; `null` from a client that does not say. */
  base_seq?: number | null;
}

/** One comment as the window sends it (TD-5132).
 *
 *  `lines` are the commented lines as the diff showed them, one per line of the range. The
 *  daemon compares them with the file: when they still match, the model gets the lines
 *  around them from the file; when the file has changed since, it gets these, marked as
 *  such. */
export interface LineComment extends LineCommentAnchor {
  lines: string[];
}

/** Send the diff view's comments to the agent as one message (TD-5132).
 *
 *  The daemon checks every path is inside the session's workspace, reads the code around
 *  each comment, and queues one user turn whose text the model reads. That turn's
 *  `user_turn` carries the comments, so the window can mark each resolved once a later
 *  write touches its lines. Refused like `user_message` (`session_not_running`,
 *  `message_not_saved`, `daemon_draining`), and with `line_comment_outside_workspace` for a
 *  path outside the wall; every refusal names `in_reply_to`. Refused whole, never in part.
 *  Not forwarded for another computer's session. */
export interface SubmitLineComments extends ClientMessage {
  type: "submit_line_comments";
  session_id: string;
  comments: LineComment[];
}

/** Replace a past user turn and fork the conversation from there (TD-1708).
 *
 *  `user_index` is 0-based among user turns. Refused while a turn is in flight. The daemon
 *  answers with `conversation_reset`. */
export interface ForkFrom extends ClientMessage {
  type: "fork_from";
  session_id: string;
  user_index: number;
  content: string;
}

/** Run the last turn again after it failed (TD-5530).
 *
 *  The message, its files and the work done before the failure are still in the
 *  conversation, so nothing is sent again: the turn goes on from where it stopped, on the
 *  model and key in use now. Refused while a turn is in flight, and when the last turn did
 *  not fail. The daemon answers with `turn_retried`. */
export interface RetryTurn extends ClientMessage {
  type: "retry_turn";
  session_id: string;
}

/** End the wait the running turn is in (TD-5602).
 *
 *  The agent waits with `wait_for` for a background command or a time. The person may tell
 *  it to go on without; the command runs on. The daemon answers with the `turn_wait` that
 *  ends it. */
export interface EndWait extends ClientMessage {
  type: "end_wait";
  session_id: string;
}

/** Compact the conversation now (TD-5109).
 *
 *  Without `user_index`: everything before the last user turn becomes a summary (`/compact`
 *  and the gauge's button). With it ("Summarize from here"): that user turn and everything
 *  after it become a summary, and earlier turns stay verbatim. `user_index` counts user
 *  turns from 0, as `fork_from` does. `guidance` heads the summary and decides what it
 *  keeps. Refused while a turn is in flight. */
export interface CompactContext extends ClientMessage {
  type: "compact_context";
  session_id: string;
  guidance?: string;
  user_index?: number | null;
}

/** Switch to another sibling at a forked user turn (TD-1708). */
export interface SetBranch extends ClientMessage {
  type: "set_branch";
  session_id: string;
  user_index: number;
  sibling_index: number;
}

/** Ask what "Restore files to here" would undo for one user turn (TD-5125).
 *
 *  `turn_id` is that turn's `user_turn` id. `undoes` asks for taking a restore back
 *  instead: the `seq` of its `files_restored`, whose `turn_id` this is (TD-5585). Answered
 *  on this connection with `files_restore_preview`. Writes nothing. Refused mid-turn. */
export interface PreviewRestoreFiles extends ClientMessage {
  type: "preview_restore_files";
  session_id: string;
  turn_id: string;
  undoes?: number | null;
}

/** Restore the files a `files_restore_preview` showed (TD-5125).
 *
 *  `plan_id` is the preview's. When the session branch or one of the files changed since,
 *  nothing is written and the answer is `restore_stale`. `include_hand_edited` names the
 *  hand-edited files the person ticked; every other hand-edited file is left alone.
 *  `git_state` names the folders whose git state goes back too, "" for the project's own
 *  (TD-5585). Refused mid-turn. Logged as `files_restored`. */
export interface RestoreFiles extends ClientMessage {
  type: "restore_files";
  session_id: string;
  turn_id: string;
  plan_id: string;
  include_hand_edited?: string[];
  git_state?: string[];
  undoes?: number | null;
}

/** Open a file that is the result of a job of this chat (TD-5601).
 *
 *  `path` stands in the `result` of a `turn_complete` or a `todo_loop` of the chat's log;
 *  no other is accepted. `send` is for a window that is not on this computer: the file is
 *  copied like one the agent sends, and its bytes come by `read_artifact_chunk`. */
export interface OpenResult extends ClientMessage {
  type: "open_result";
  session_id: string;
  path: string;
  send?: boolean;
}

/** Ask for the files a turn changed, before and after it (TD-5601). */
export interface ShowTurnChanges extends ClientMessage {
  type: "show_turn_changes";
  session_id: string;
  turn_id: string;
}

/** Where a window's Approve or Deny came from (TD-5421): the card, or the OS notification's
 *  button. Recorded in the audit log; absent means the card. */
export type ApprovalVia = "card" | "os_notification";

/** Approve a pending tool call.
 *
 *  `via` (TD-5421): the window says `os_notification` for the OS notification's Approve
 *  button, so the audit log can tell it from a click on the card. Believed only from this
 *  computer's window; absent means the card. An older daemon ignores it. */
export interface Approve extends ClientMessage {
  type: "approve";
  session_id: string;
  tool_call_id: string;
  via?: ApprovalVia | null;
}

/** The phone has shown these alerts (TD-5599).
 *
 *  A line that is dead reports no error, so only this says that an alert arrived. What is
 *  never named here comes again with the next `alerts`. */
export interface AlertSeen extends ClientMessage {
  type: "alert_seen";
  ids: string[];
}

/** Deny a pending tool call. `via` as for `Approve`. */
export interface Deny extends ClientMessage {
  type: "deny";
  session_id: string;
  tool_call_id: string;
  reason?: string | null;
  via?: ApprovalVia | null;
}

/** Always-allow a pending tool call (TD-803).
 *
 *  Writes the narrowest policy rule for the call, then resolves the pending approval as
 *  approved. Rejected with `class_c_not_always_allowable` when the call is a class-C
 *  decision, and with `not_always_allowable` when it is a shell command chained from
 *  several commands or one policy cannot split with confidence (TD-5101): one rule cannot
 *  cover it, so the approval stays pending. While the workspace config is not trusted
 *  (TD-5113) nothing is saved: the call is approved once and the reply is
 *  `workspace_config_untrusted`. */
export interface AlwaysAllow extends ClientMessage {
  type: "always_allow";
  session_id: string;
  tool_call_id: string;
}

/** Always allow an outside tool, whatever it is given (TD-5586).
 *
 *  Writes `<tool>: ** → auto` for the pending call's tool, then approves the call. Only for
 *  a tool from an MCP server or a plugin, and never for a class-C call. The person's `ask`
 *  and `never` rules still win. */
export interface AlwaysAllowTool extends ClientMessage {
  type: "always_allow_tool";
  session_id: string;
  tool_call_id: string;
}

/** The answer to one `ask_user` question (TD-5121).
 *
 *  `selected` holds the option labels picked (at most one unless the question allows
 *  several); `text` is the person's own words, which may stand alone or go with a pick. */
export interface QuestionAnswer {
  selected: string[];
  text: string;
}

/** Answer the questions an `ask_user` call parked (TD-5121).
 *
 *  One answer per question, in order. `declined` skips them all: the model hears the person
 *  chose not to answer and carries on. A bad answer is refused with `bad_answer` and the
 *  questions stay parked. */
export interface AnswerQuestion extends ClientMessage {
  type: "answer_question";
  session_id: string;
  tool_call_id: string;
  answers: QuestionAnswer[];
  declined?: boolean;
}

/** Approve, edit or reject the plan an `exit_plan_mode` call parked (TD-5123).
 *
 *  `approve` ends plan mode and pins the plan; with `plan` set, the person's edited text
 *  replaces the model's (that is how a plan is edited). `reject` keeps plan mode on and
 *  hands `feedback` to the model. With no review waiting the reply is `no_pending_plan`. */
export interface ReviewPlan extends ClientMessage {
  type: "review_plan";
  session_id: string;
  tool_call_id: string;
  decision: "approve" | "reject";
  plan?: string | null;
  feedback?: string;
}

/** List the workspace's saved policy rules (TD-803 settings). */
export interface ListPolicyRules extends ClientMessage {
  type: "list_policy_rules";
  session_id: string;
}

/** Remove a saved policy rule by `(tool, args)` (TD-803 settings). */
export interface RevokePolicyRule extends ClientMessage {
  type: "revoke_policy_rule";
  session_id: string;
  tool: string;
  args: string;
}

/** Turn skip-all approvals on or off (TD-804).
 *
 *  Machine-wide, no session. The daemon answers with a refreshed `setup_state` so the
 *  toggle is honest after restart. On releases every parked call, Class C included; a
 *  `never` rule still refuses. From a paired phone, turning it on is the phone permission
 *  `approval_switches` (`phone_permission_off` without it, TD-5283); turning it off is open
 *  to a phone. */
export interface SetSkipAllApprovals extends ClientMessage {
  type: "set_skip_all_approvals";
  enabled: boolean;
}

/** Pin or unpin a workspace on the Projects list (TD-2806). */
export interface SetWorkspacePin extends ClientMessage {
  type: "set_workspace_pin";
  path: string;
  pinned: boolean;
}

/** Turn global memory on or off (TD-2603).
 *
 *  Machine-wide, no session. Files stay at `~/.tstdesk/memory/`. The daemon answers with
 *  `setup_state`. Default off. */
export interface SetLoadGlobalMemory extends ClientMessage {
  type: "set_load_global_memory";
  enabled: boolean;
}

/** Judgment-seam feature toggles (TD-708/709/710/711, dev build).
 *
 *  Machine-wide, no session. Persists the `judgments:` block of the user config; the daemon
 *  answers with `setup_state`. All features default off, and every judgment fails closed —
 *  an unavailable or low-confidence answer is the unjudged behavior, never a block. Running
 *  sessions keep the wiring they started with; the toggles take effect on the next session. */
export interface SetJudgments extends ClientMessage {
  type: "set_judgments";
  verification: boolean;
  semantic_breaker: boolean;
  candidate_selection: boolean;
  confidence_threshold: number;
  max_state_chars: number;
  /** TD-708: the connector. `typesafe` needs its keychain key; the daemon falls back to
   *  `worker` when no key is stored. */
  backend: "worker" | "typesafe";
  /** Which stored credential feeds the TypeSafe connector. `null` keeps the current
   *  binding. */
  typesafe_credential?: string | null;
}

/** Turn coworker mode on or off (TD-2905).
 *
 *  Machine-wide, no session. Persists `{user_data_dir}/coworker.yaml`. The daemon answers
 *  with `setup_state`. Default on. */
export interface SetCoworker extends ClientMessage {
  type: "set_coworker";
  enabled: boolean;
}

/** Keep the computer awake while an agent works on battery too (TD-5598).
 *
 *  Machine-wide, no session. Writes `power.stay_awake` in config.yaml. The daemon answers
 *  with `setup_state`. Default off: on mains power only. */
export interface SetAwakeOnBattery extends ClientMessage {
  type: "set_awake_on_battery";
  enabled: boolean;
}

/** Turn the closed-off space for commands on or off, or save its websites (TD-5592).
 *
 *  Machine-wide, no session. On writes `sandbox.default`, `auto_allow` and `network` in
 *  config.yaml, and the app's list of websites when there is none yet; off writes `default`
 *  only. The daemon answers with `setup_state`. Only the computer itself may send it. */
export interface SetClosedSpace extends ClientMessage {
  type: "set_closed_space";
  enabled?: boolean | null;
  /** The whole list: names as in `pypi.org`, or `name:port`. */
  websites?: string[] | null;
}

/** Turn hold-to-talk dictation on or off (TD-4701).
 *
 *  Machine-wide, no session. Writes `speech.enabled` in config.yaml, which the microphone
 *  reads (TD-5538). The daemon answers with `setup_state`. Default off. No always-on mic. */
export interface SetVoice extends ClientMessage {
  type: "set_voice";
  enabled: boolean;
}

/** Computer-use glow / agent cursor / real-display overlay (TD-3402).
 *
 *  Machine-wide, no session. Persists `{user_data_dir}/cu-indicators.yaml`. The daemon
 *  answers with `setup_state`. All three default on. */
export interface SetCuIndicators extends ClientMessage {
  type: "set_cu_indicators";
  glow: boolean;
  agent_cursor: boolean;
  show_on_real_display: boolean;
}

/** Trust, or not, the project's own instructions for this chat's folder (SECUX2-01).
 *
 *  Answered by a fresh `boundary_update` on every chat in that folder. */
export interface DecideFolderTrust extends ClientMessage {
  type: "decide_folder_trust";
  session_id: string;
  trust: boolean;
  /** The card's files and the hash of the text it showed for each. Only a file still
   *  holding that text is trusted (review of TD-5380). Absent (an older window): what is on
   *  disk now. */
  shown?: Record<string, string> | null;
}

/** Forget a folder's trust; its instructions stop loading (SECUX2-01).
 *
 *  Answered with `setup_state`. */
export interface RevokeFolderTrust extends ClientMessage {
  type: "revoke_folder_trust";
  folder: string;
}

/** Put config.yaml's last working copy back (SETMODEL-04).
 *
 *  Only while config.yaml does not load. The broken file is kept as
 *  `config.yaml.damaged-<stamp>`. Answered with `setup_state`. */
export interface RestoreLastGoodConfig extends ClientMessage {
  type: "restore_last_good_config";
}

/** Background vs full-control computer use, denylist, master switch (TD-4830).
 *
 *  Machine-wide, no session. Persists `~/.tst-cu-mcp/config.yaml` so the MCP server
 *  re-reads it on the next tool call. Acked with `setup_state`. */
export interface SetCuPolicy extends ClientMessage {
  type: "set_cu_policy";
  enabled: boolean;
  mode: "background" | "full_control";
  unhide_on_finish: boolean;
  denied_apps: string[];
}

/** Turn Tailscale remote attach on or off (TD-3603).
 *
 *  Machine-wide, no session. Persists `{user_data_dir}/remote-attach.yaml`. On sets
 *  `remote.bind` to the last-known Tailscale target (default `tailscale0`) and starts the
 *  extra listener. Off clears the bind and drops that listener; loopback stays. The daemon
 *  answers with `setup_state`. Default off. Never carries a token. */
export interface SetRemoteAttach extends ClientMessage {
  type: "set_remote_attach";
  enabled: boolean;
}

/** Replace the phone token and drop remote clients (TD-5005).
 *
 *  Machine-wide, no session. A no-op when remote attach is off. The daemon answers with
 *  `setup_state`. The new token is never sent on the wire: it is read from
 *  `{user_data_dir}/remote-token`. */
export interface RotateRemoteToken extends ClientMessage {
  type: "rotate_remote_token";
}

/** Show a pairing code for a new phone (TD-5014). Loopback only.
 *
 *  Machine-wide, no session. Turns remote attach on first when it is off, and back off when
 *  that still binds no Tailscale address. Answered with `pairing_code`, or an error (never
 *  with a `session_id`): `pairing_unavailable` when no Tailscale address can be bound or
 *  the paired devices file cannot be read, `pairing_limit` when full. A new start replaces
 *  the code. */
export interface StartPairing extends ClientMessage {
  type: "start_pairing";
}

/** Drop the active pairing code (TD-5014). Loopback only; acked with `setup_state`. */
export interface CancelPairing extends ClientMessage {
  type: "cancel_pairing";
}

/** Forget one paired device and close its connections (TD-5014).
 *
 *  Loopback, or a phone naming the device it authenticated as ("Forget this computer"); any
 *  other id from a remote peer is `loopback_only`. Acked with `setup_state` before the
 *  connections close, or the error `remove_failed` when the file cannot be written (the
 *  connections close anyway). An unknown id changes nothing. */
export interface RemoveRemoteDevice extends ClientMessage {
  type: "remove_remote_device";
  device_id: string;
  /** Also remove the MCP servers this device added or changed (TD-5279). Honoured from the
   *  computer only; a phone forgetting itself leaves them. */
  remove_added?: boolean;
}

/** Switch one phone permission on or off (TD-5279). Loopback only.
 *
 *  Machine-wide, no session. A phone permission lets a paired phone send verbs that are
 *  otherwise refused from one with `phone_permission_off` (`mcp_servers`: add, change and
 *  remove MCP servers and their values). `expires_in_seconds` makes the grant run out on
 *  its own; absent, it lasts until switched off. Persists
 *  `{user_data_dir}/phone-permissions.yaml`; acked with `setup_state`. An unknown
 *  capability or an expiry over seven days is `bad_request`. No phone, legacy-token client
 *  or other computer may send it.
 *
 *  A phone can never send it. */
export interface SetPhonePermission extends ClientMessage {
  type: "set_phone_permission";
  capability: string;
  enabled: boolean;
  expires_in_seconds?: number | null;
}

/** Give one paired device full trust, or take it away (TD-5441). Loopback only.
 *
 *  A device with full trust is treated like this computer's window: no phone permission
 *  needed, the acts no phone permission opens (TD-5301) open, and the computer's own verbs
 *  too (Configuration, the audit log, folder trust, drain...). The four messages that give
 *  access (`peer_policy.GRANTING_VERBS`: this one, `set_phone_permission`, `add_machine`,
 *  `start_pairing`) are refused from every device, but a device with full trust can run
 *  anything here, so it can do whatever the window can, giving access included. Each device
 *  is given it on its own. Persists `{user_data_dir}/device-trust.yaml`; acked with
 *  `setup_state`. An unknown device, or another computer, is `bad_request`; a file that
 *  cannot be written or a newer version's file is `device_trust_failed`. In a newer
 *  version's read-only folder a grant is refused by the read-only gate (`data_read_only`),
 *  and a revoke applies until the next start and is preceded by the warning
 *  `device_trust_not_saved`. */
export interface SetDeviceTrust extends ClientMessage {
  type: "set_device_trust";
  device_id: string;
  full_trust: boolean;
}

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

/** Pair another computer so its sessions show here (TD-5015). Loopback only.
 *
 *  Either `link` (a `tstdesk://pair` link) or `host`, `port` and `code`. When both are
 *  there the link counts; a blank one is no link. The host must be a Tailscale address or a
 *  `*.ts.net` name. Runs in the background; the answer is a pushed `machine_list` or an
 *  error: `pair_failed`, `pair_locked`, `machine_unreachable`, `not_tailscale`,
 *  `machine_limit`, `machine_busy` or `keychain_locked`. The code is never logged or
 *  echoed. */
export type AddMachine = AddMachineByLink | AddMachineByCode;

/** Forget a paired computer (TD-5015). Loopback only. Answered with `machine_list`.
 *
 *  Best effort, the hub first removes itself from that computer's paired devices.
 *  `machine_not_found` for an unknown id. */
export interface RemoveMachine extends ClientMessage {
  type: "remove_machine";
  machine: string;
}

/** The paired computers as `machine_list` (TD-5015). Loopback or a viewer. */
export interface ListMachines extends ClientMessage {
  type: "list_machines";
}

/** Try a paired computer again now, resetting the backoff (TD-5015). Loopback only. */
export interface ReconnectMachine extends ClientMessage {
  type: "reconnect_machine";
  machine: string;
}

/** Resume a session paused at a declared cap (TD-707).
 *
 *  The user raises the cap (editing `.tst/config.yaml`) and resumes; the daemon reloads the
 *  boundary and the loop re-checks caps before its next model call. */
export interface Resume extends ClientMessage {
  type: "resume";
  session_id: string;
}

/** Cancel a running session. */
export interface Cancel extends ClientMessage {
  type: "cancel";
  session_id: string;
}

/** Stop the in-flight turn and leave the session open (TD-5003).
 *
 *  The composer stop control sends this. `cancel` still ends the session. A session with
 *  nothing in flight ignores it. With `good_enough` the person takes the first version as
 *  it is (TD-5601): the same stop, whose end shows the result. */
export interface StopTurn extends ClientMessage {
  type: "stop_turn";
  session_id: string;
  good_enough?: boolean;
}

/** Confirm a pending interactive verify (TD-4204 ask mode). */
export interface RunVerify extends ClientMessage {
  type: "run_verify";
  session_id: string;
}

/** Skip a pending interactive verify (TD-4204 ask mode). */
export interface DenyVerify extends ClientMessage {
  type: "deny_verify";
  session_id: string;
}

/** Attach to a session, replaying events from `from_seq`. */
export interface Attach extends ClientMessage {
  type: "attach";
  session_id: string;
  from_seq: number;
}

/** Detach from a session, stopping the live stream. */
export interface Detach extends ClientMessage {
  type: "detach";
  session_id: string;
}

/** Override the active model tier for a session. */
export interface SetTier extends ClientMessage {
  type: "set_tier";
  session_id: string;
  tier: "brain" | "worker" | "validator";
}

/** Reasoning effort, as sent on the wire (`xhigh` is the picker's "Extra"). Ultracode is a
 *  switch of its own (TD-5195), not a level; an older peer's effort "ultracode" means Max
 *  with the switch on. */
export type EffortLevel = "low" | "medium" | "high" | "xhigh" | "max";

/** Pick the reasoning effort for a session (the model picker).
 *
 *  Sent on the wire as `reasoning_effort` for tiers that opt in. Persists on the session
 *  row. Acked with `tier_state`, whose `effort` the composer chip follows.
 *
 *  `ultracode` also sets the Ultracode switch; null leaves it alone. A current client sends
 *  `set_ultracode` instead. An older client's effort `"ultracode"` (TD-5195) arrives as Max
 *  with the switch on. */
export interface SetEffort extends ClientMessage {
  type: "set_effort";
  session_id: string;
  effort: EffortLevel;
  /** Also set the Ultracode switch; null or omitted leaves it alone. This window sends
   *  set_ultracode instead and never sets it. */
  ultracode?: boolean | null;
}

/** Turn the model's Fast mode on or off (TD-5176). Acked with `tier_state`.
 *
 *  Only a preset with a `fast` block offers it. A local model's switch can take minutes to
 *  move hardware; `tier_state.fast_note` says so. */
export interface SetFast extends ClientMessage {
  type: "set_fast";
  session_id: string;
  on: boolean;
}

/** Turn the session's Ultracode switch on or off (TD-5195). Acked with `tier_state`.
 *
 *  Works with any effort. While it is on, the agent may run a workflow of workers side by
 *  side (the `workflow` tool). Persists with the session's effort. The turn note follows
 *  from the next turn; the `workflow` tool follows the switch at once. */
export interface SetUltracode extends ClientMessage {
  type: "set_ultracode";
  session_id: string;
  on: boolean;
}

/** Turn plan mode (brain lock) on or off (TD-4603).
 *
 *  While on, every completion is `brain` and `set_tier` to worker or validator is refused.
 *  Not a plan document. */
export interface SetPlan extends ClientMessage {
  type: "set_plan";
  session_id: string;
  on: boolean;
}

/** Whether a chat asks before it acts (TD-5586): `ask` asks as the policy says, `free` does
 *  not, and `at_end` asks about everything once, when the turn has ended (TD-5593). */
export type ChatPermissions = "ask" | "at_end" | "free";

/** Choose whether one chat asks before it acts (TD-5586). */
export interface SetPermissions extends ClientMessage {
  type: "set_permissions";
  session_id: string;
  permissions: ChatPermissions;
}

/** Answer what a chat held for the end, all at once (TD-5593). */
export interface AnswerHeldAsks extends ClientMessage {
  type: "answer_held_asks";
  session_id: string;
  allow?: string[];
  deny?: string[];
  answers?: Record<string, QuestionAnswer[]>;
}

/** Retarget this session at a catalog preset (TD-1721).
 *
 *  Settings' `set_preset` stays the machine-wide default for new sessions. This verb writes
 *  the preset *name* onto the session record — not a forked config tree — and is refused
 *  while a turn is running. Acked with `session_list`; the title bar follows the
 *  `tier_state` the session log also emits. */
export interface SetSessionPreset extends ClientMessage {
  type: "set_session_preset";
  session_id: string;
  name: string;
}

/** Ask for one catalog entry's roles, to edit it (TD-5241).
 *
 *  `setup_state` describes the active entry's roles. Settings → Model can edit any entry,
 *  so it asks for the one it is showing. Read-only. Answered with `preset_roles`. */
export interface GetPresetRoles extends ClientMessage {
  type: "get_preset_roles";
  name: string;
}

/** Ask whether each model on the picker can run right now (TD-5240).
 *
 *  Sent when the person opens the picker. The daemon looks for each bound key in the
 *  keychain (presence only), asks each server on this computer whether it is there, and
 *  looks for the Grok CLI for a Grok entry. No key is sent anywhere and no provider is
 *  contacted. Answered with `preset_readiness`. */
export interface CheckPresets extends ClientMessage {
  type: "check_presets";
}

/** One switch: this chat, the model new chats use, or both (TD-5235).
 *
 *  `session_id` names the chat to switch; `make_default` also (or only) makes `name` the
 *  model new chats use. Everything is checked before anything changes, so "both" never
 *  half-applies. For the chat:
 *
 *  - idle: switched now, with the entry's context settings and any effort it names
 *  (TD-5234);
 *
 *  - a turn running: kept as pending and applied when that turn completes, so the next turn
 *  runs on it. `tier_state.pending_preset` says so. A later switch replaces it; one back to
 *  the chat's own model cancels;
 *
 *  - no live loop (restored with no conversation): the name is recorded.
 *
 *  A chat keeps its engine (TD-5239), so an entry on another engine is refused with
 *  `engine_mismatch`; `new_session` with `preset` starts a chat on it instead. Acked with
 *  `setup_state` when the default changed, else `session_list`. */
export interface SwitchPreset extends ClientMessage {
  type: "switch_preset";
  name: string;
  session_id?: string | null;
  make_default?: boolean;
}

/** Request the current instruction stack for a session. */
export interface GetInstructionStack extends ClientMessage {
  type: "get_instruction_stack";
  session_id: string;
}

/** Request the session's active hooks and their last results (TD-5134). */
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

/** Write the charter as the human (TD-4002). Never a tool.
 *
 *  `charter` is a mapping, not a second schema: the daemon renders YAML and runs
 *  `tstd.autonomy.charter.parse_charter` so unknown keys and missing fields fail with the
 *  field name. Does not commit. */
export interface SaveCharter extends ClientMessage {
  type: "save_charter";
  workspace_path: string;
  charter: Record<string, unknown>;
  notes?: string;
}

/** Sign the charter and start an autonomous run (TD-4003). Human path.
 *
 *  Optional `charter` is the same loose mapping `save_charter` takes: write, then commit,
 *  then refuse unless the charter gate and the container are both live. Does not open an
 *  interactive session. */
export interface StartAutonomy extends ClientMessage {
  type: "start_autonomy";
  workspace_path: string;
  charter?: Record<string, unknown> | null;
  notes?: string;
}

/** List a workspace's context pins (TD-2804). Human path. */
export interface ListPins extends ClientMessage {
  type: "list_pins";
  workspace_path: string;
}

/** Pin a workspace file or folder (TD-2804). Human path. */
export interface AddPin extends ClientMessage {
  type: "add_pin";
  workspace_path: string;
  path: string;
}

/** Unpin a path without deleting the file (TD-2804). */
export interface RemovePin extends ClientMessage {
  type: "remove_pin";
  workspace_path: string;
  path: string;
}

/** Accept a distill proposal as-is (TD-2401). Write is TD-2402. */
export interface MemoryAccept extends ClientMessage {
  type: "memory_accept";
  session_id: string;
  proposal_id: string;
}

/** One edited file in a `memory_edit` (empty content is a delete). */
export interface MemoryFileEdit {
  path: string;
  content: string;
}

/** Accept a distill proposal with edited bytes (TD-2401 / TD-2403). */
export interface MemoryEdit extends ClientMessage {
  type: "memory_edit";
  session_id: string;
  proposal_id: string;
  files: MemoryFileEdit[];
}

/** Reject a distill proposal. Writes nothing (TD-2401). */
export interface MemoryReject extends ClientMessage {
  type: "memory_reject";
  session_id: string;
  proposal_id: string;
}

/** Write a parked steering proposal as proposed (TD-5140).
 *
 *  The daemon writes the file, never `fs_write`. Loopback only. */
export interface SteeringAccept extends ClientMessage {
  type: "steering_accept";
  session_id: string;
  proposal_id: string;
}

/** Write a parked steering proposal with the user's edited text (TD-5140). */
export interface SteeringEdit extends ClientMessage {
  type: "steering_edit";
  session_id: string;
  proposal_id: string;
  content: string;
}

/** Reject a steering proposal. Writes nothing; logged (TD-5140). */
export interface SteeringReject extends ClientMessage {
  type: "steering_reject";
  session_id: string;
  proposal_id: string;
}

/** Run distill for one session (TD-2302). Not a kill. */
export interface EndSession extends ClientMessage {
  type: "end_session";
  session_id: string;
}

/** Ask the daemon to shut down cleanly (sent by the supervising host). */
export interface Shutdown extends ClientMessage {
  type: "shutdown";
  /** TD-5603: end all work first, as Stop does in each chat, so that none of it goes on
   *  after the next start. Without it, open turns go on then. */
  stop_work?: boolean;
}

/** Let open turns finish ahead of a restart (TD-5023). Loopback only.
 *
 *  New turns on this computer's sessions are refused with `daemon_draining` while the
 *  daemon waits up to `timeout_s` for the open ones, and for `hold_s` after, so the restart
 *  that follows cuts nothing. The hold ends by itself. `timeout_s=0, hold_s=0` releases a
 *  hold at once. Answered with `drain_result`.
 *
 *  With `between_steps` a turn needn't end first (TD-5603): it waits at its next step,
 *  listed as `paused`, and goes on after the restart or when the hold ends. Messages are
 *  taken meanwhile, and their turns begin then.
 *
 *  Sent by `tst drain` and, before an update, by the app; not by the window. */
export interface Drain extends ClientMessage {
  type: "drain";
  between_steps?: boolean;
  /** 0..600, default 30. */
  timeout_s?: number;
  /** 0..600, default 120. */
  hold_s?: number;
}

/** Request the current session list (id, workspace, state, timestamps). */
export interface ListSessions extends ClientMessage {
  type: "list_sessions";
}

/** Search what this computer's sessions said (TD-5129). The rail's search box.
 *
 *  Answered with `session_search_results` from the local full-text index; nothing leaves
 *  the computer. */
export interface SearchSessions extends ClientMessage {
  type: "search_sessions";
  /** Up to 500 characters. */
  query: string;
  /** 1..200, default 50. */
  limit?: number;
}

/** Create a fresh session in an existing session's workspace (TD-1701).
 *
 *  The sidebar's New action anchors on the attached session rather than a path: the
 *  registry is the source of truth for which workspace a session belongs to, so the client
 *  never carries a path it may have lost across a restart. The daemon wires the new session
 *  exactly like `open_workspace` and replies with its first event (`session_state`). */
export interface NewSession extends ClientMessage {
  type: "new_session";
  session_id: string;
  /** TD-5235: the catalog entry the new chat opens on, with that entry's engine. null is
   *  the model new chats use, as before. */
  preset?: string | null;
}

/** File a session away, or restore it (TD-1715).
 *
 *  Archiving is a filing action, never a kill: an archived session keeps its loop, its
 *  event log, and any turn already in flight. The daemon answers with a refreshed
 *  `session_list`. */
export interface ArchiveSession extends ClientMessage {
  type: "archive_session";
  session_id: string;
  archived: boolean;
}

/** Star or unstar a session on this machine (TD-3003).
 *
 *  Stars live in the user data dir, not the workspace. Allowed mid-turn: metadata only. The
 *  daemon answers with a refreshed `session_list`. */
export interface SetSessionStar extends ClientMessage {
  type: "set_session_star";
  session_id: string;
  starred: boolean;
}

/** Destroy a session and its event log (TD-1715).
 *
 *  Irreversible, so the client confirms first. Refused while a turn is in flight — the
 *  answer the user is waiting on would vanish mid-sentence. The append-only audit log is
 *  untouched: it is the forensic record (§2.2), not the session's history. Answered with
 *  `session_list`.
 *
 *  The refusal is `session_busy`. */
export interface DeleteSession extends ClientMessage {
  type: "delete_session";
  session_id: string;
}

/** Reassign a session to another workspace (TD-1715 move to project).
 *
 *  The session, its id, and its event log all survive — only the working context moves, so
 *  the agent's cwd and boundary root change on the next turn. The daemon validates the
 *  target and re-resolves the boundary and policy from it. Refused while a turn is in
 *  flight, because the running turn is already executing against the old root. Answered
 *  with `session_list`.
 *
 *  The refusal is `session_busy`. */
export interface MoveSession extends ClientMessage {
  type: "move_session";
  session_id: string;
  workspace_path: string;
}

/** Rename a session, or restore its auto-title (TD-3002).
 *
 *  Metadata only: allowed while a turn is in flight. An empty or whitespace-only title
 *  restores the first-message auto-title (or leaves the row untitled, so the rail says "New
 *  chat"). The daemon answers with a refreshed `session_list`. */
export interface RenameSession extends ClientMessage {
  type: "rename_session";
  session_id: string;
  title: string;
}

/** Close a session's git worktree (TD-5126).
 *
 *  `action` is what happens to a worktree with changes: `keep` leaves its folder and branch
 *  on disk, `merge` commits its changes on the branch checked out there, merges that branch
 *  into the main checkout and copies the results git ignores there, `remove` deletes both.
 *  An unchanged worktree is removed whatever `action` says, and with no `action` a changed
 *  one is refused with `worktree_has_changes`, whose message names what it holds, a line
 *  each (TD-5532), so the window can ask. Either way the session then works in the main
 *  checkout. Refused mid-turn. Answered with `session_list`.
 *
 *  `files` goes with `merge`: of the refusal's `files`, those to commit (TD-5581). The
 *  others stay in the worktree's folder, which is then kept. null, as older windows send,
 *  commits all of them.
 *
 *  `skip_check` goes with `merge` too: the repository's own check before a commit is not
 *  run (TD-5608). It is the person's button beside a refusal that carries `check_lacks`;
 *  nothing in the daemon sets it. */
export interface CloseWorktree extends ClientMessage {
  type: "close_worktree";
  session_id: string;
  action?: "keep" | "merge" | "remove" | null;
  files?: string[] | null;
  skip_check?: boolean;
}

/** Request the onboarding setup state (TD-1101 first-run wizard).
 *
 *  The daemon answers with a `setup_state` event: whether an API key is stored, the
 *  declared presets, and the active one. */
export interface GetSetupState extends ClientMessage {
  type: "get_setup_state";
}

/** Store an API key in the OS keychain (TD-1101, TD-1717, TD-1722).
 *
 *  The key never appears in any event, log, or audit record — the ack is a refreshed
 *  `setup_state` event whose `has_api_key` flips true. `credential` is the catalog id
 *  (default `openrouter`). `name` creates or updates the display name; omitted keeps the
 *  existing name or titles the id. `base_url` is the OpenAI-compatible host this key talks
 *  to (TD-1722). Omitted leaves or inherits; empty clears so the preset URL stays in
 *  charge. */
export interface SetApiKey extends ClientMessage {
  type: "set_api_key";
  api_key: string;
  /** TD-1717: catalog id (default openrouter) and optional display name. */
  credential?: string | null;
  name?: string | null;
  /** TD-1722: OpenAI-compatible host this key talks to. Omitted leaves or inherits; empty
   *  clears so the preset URL stays in charge. */
  base_url?: string | null;
}

/** Probe a key with one cheap live call (TD-1101, TD-1106, TD-1717).
 *
 *  With `api_key` set, the key currently typed in the wizard is checked directly —
 *  validation never depends on keychain state. Without it, the stored key is probed.
 *  `credential` selects which stored key when more than one exists. The daemon answers with
 *  `api_key_validated`; the key itself never appears in any event, log, or audit record. */
export interface ValidateApiKey extends ClientMessage {
  type: "validate_api_key";
  /** TD-1106: when present, the typed key is checked directly instead of the stored one —
   *  validation never depends on keychain state. */
  api_key?: string | null;
  /** TD-1717: which named key to probe when more than one is stored. */
  credential?: string | null;
}

/** Remove an API key from the OS keychain (TD-1102, TD-1717).
 *
 *  `provider` is the credential id (kept for the existing wire). The catalog row stays so
 *  the name can be re-keyed. The daemon answers with a refreshed `setup_state`, same ack
 *  pattern as `set_api_key`.
 *
 *  `has_api_key` flips false there. */
export interface DeleteApiKey extends ClientMessage {
  type: "delete_api_key";
  provider?: string;
}

/** List the models an OpenAI-compatible server offers (TD-5172).
 *
 *  The "Add a model" walkthrough's model step: `GET {base_url}/models` with `api_key`
 *  (typed, not stored yet) or the stored `credential` as the bearer token. User-initiated,
 *  to the URL the user typed. The key never appears in the reply. Answered with
 *  `endpoint_models`.
 *
 *  A typed key is sent only to `base_url` and never stored by this call. */
export interface ListEndpointModels extends ClientMessage {
  type: "list_endpoint_models";
  base_url: string;
  api_key?: string | null;
  credential?: string | null;
}

/** Ask the configured loopback servers for their models (TD-5180).
 *
 *  "Find models on this computer" in the walkthrough's URL step. Sent only when the user
 *  clicks it; each `local_servers` entry from the config is asked for `/models` with no
 *  key. Answered with `local_servers`. */
export interface ScanLocalServers extends ClientMessage {
  type: "scan_local_servers";
}

/** Add a single-model entry to the picker and make it active (TD-5172).
 *
 *  Writes one preset with `slug` on all three tiers, `label` and `description` to the
 *  user's `config.yaml`. `api_key`, when set, is stored in the OS keychain under a new
 *  named key (never in the file); `credential` reuses a stored one instead. Neither on a
 *  loopback `base_url` means no key. Acked with `setup_state`. */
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
  /** TD-5526: the server's prices for reading and storing cached input, as its list gives
   *  them. Additive. */
  cache_read_price?: number | null;
  cache_write_price?: number | null;
}

/** Send one short test message to a preset's model (TD-5172).
 *
 *  `preset` omitted is the active one. Answered with `model_tested`. */
export interface TestModel extends ClientMessage {
  type: "test_model";
  preset?: string | null;
}

/** Pick the active model preset (TD-1101); applied to new sessions. */
export interface SetPreset extends ClientMessage {
  type: "set_preset";
  name: string;
}

/** Copy one catalog entry as a new one (TD-5237).
 *
 *  Settings' "Duplicate". The copy gets `label` and a key the daemon derives from it; every
 *  role is written out in full, so it shares nothing with `source`. The active entry does
 *  not change. Narrow: a name and a label cannot carry a secret. Acked with `setup_state`. */
export interface DuplicatePreset extends ClientMessage {
  type: "duplicate_preset";
  source: string;
  label: string;
}

/** Give one catalog entry a new label (TD-5237).
 *
 *  Settings' "Rename". The entry's key is its permanent id (sessions and scheduled jobs
 *  store it) and never changes. `description` omitted keeps the stored one; empty removes
 *  it. Acked with `setup_state`. */
export interface SetPresetLabel extends ClientMessage {
  type: "set_preset_label";
  name: string;
  label: string;
  description?: string | null;
}

/** Put the Grok CLI on the model list (TD-5258).
 *
 *  Settings → Engine, "Add Grok to your models". Writes one catalog entry that is `engine:
 *  grok` and names no model or key (TD-5239). Refused when the Grok CLI is not found on
 *  this computer, or an entry already names the Grok engine. The model new chats use does
 *  not change. Acked with `setup_state`. */
export interface AddGrokPreset extends ClientMessage {
  type: "add_grok_preset";
  label?: string;
}

/** Remove one catalog entry (TD-5237).
 *
 *  Refused while `computer_use.local_worker_preset` names it or another entry reuses part
 *  of it. Removing the active entry makes the first one left active. A chat already on it
 *  keeps the model it opened with until it is switched. No key is deleted. Acked with
 *  `setup_state`.
 *
 *  This computer's window only. */
export interface DeletePreset extends ClientMessage {
  type: "delete_preset";
  name: string;
}

/** Pick the agent engine for new sessions (native TST loop or Grok ACP). */
export interface SetEngine extends ClientMessage {
  type: "set_engine";
  kind: "native" | "grok";
}

/** Switch the live Grok ACP session mode (plan / default / yolo). */
export interface SetGrokMode extends ClientMessage {
  type: "set_grok_mode";
  session_id: string;
  mode: string;
}

/** Send a Grok slash command as the next prompt (`/{name} {argument}`). */
export interface RunGrokCommand extends ClientMessage {
  type: "run_grok_command";
  session_id: string;
  name: string;
  argument?: string;
}

/** Ask for TUI sessions stored under `~/.grok/sessions`. */
export interface ListGrokSessions extends ClientMessage {
  type: "list_grok_sessions";
}

/** Open the real Grok TUI on this session's Grok id (`grok --resume`). */
export interface OpenInTerminal extends ClientMessage {
  type: "open_in_terminal";
  session_id: string;
}

/** Tell Grok to approve the current plan and start implementing. */
export interface ApproveGrokPlan extends ClientMessage {
  type: "approve_grok_plan";
  session_id: string;
  comment?: string;
}

/** Ask for MCP / skills / plugins discovered in `~/.grok` (no secrets). */
export interface ListGrokExtensions extends ClientMessage {
  type: "list_grok_extensions";
}

/** Set or clear this workspace's session spend budget.
 *
 *  `spend_usd` omitted or null removes `caps.spend_usd` from `.tst/config.yaml`: the chat
 *  has no spend limit and the title bar shows no budget. A number pauses the chat there and
 *  is what the title bar prints. Acked with `boundary_update`. */
export interface SetSpendCap extends ClientMessage {
  type: "set_spend_cap";
  session_id: string;
  spend_usd: number | null;
}

/** Trust or decline the session's workspace config (TD-5113).
 *
 *  `sha256` is the hash the trust card showed (`boundary_update` `config_trust.sha256`). A
 *  file that changed since is refused with `workspace_config_changed` and re-announced, so
 *  a decision only ever covers the bytes the user read. The decision applies to every live
 *  session on that workspace and is acked with their `boundary_update`. Only this
 *  computer's own window may send it. */
export interface TrustWorkspaceConfig extends ClientMessage {
  type: "trust_workspace_config";
  session_id: string;
  sha256: string;
  trust: boolean;
}

/** Name the model one tier of one preset uses (TD-1703).
 *
 *  Deliberately narrow rather than a general `update_config`: §2.2 forbids a secret
 *  reaching a config file, and a message that carries only a tier name and a slug cannot
 *  smuggle one in by construction. Widening this later is easy; narrowing a shipped message
 *  is not.
 *
 *  Persisted to the user's `config.yaml` — never the packaged copy, which an upgrade
 *  overwrites — and acked with `setup_state`, same as `set_preset`. Applied to new
 *  sessions. */
export interface SetTierSlug extends ClientMessage {
  type: "set_tier_slug";
  preset: string;
  tier: string;
  slug: string;
}

/** Give one role its own entry where it shares one through a YAML anchor.
 *
 *  SETMODEL-02, as the audit of 0.5.8 found it: the window could neither show that a role
 *  shared its entry nor split it. The split changes no value the file means; it only stops
 *  the next edit spreading. Acked with `setup_state`. */
export interface SplitSharedRole extends ClientMessage {
  type: "split_shared_role";
  preset: string;
  tier: string;
}

/** A team's "Brain opens every message" switch (JOURNEY1-10).
 *
 *  Narrow like `set_tier_slug`: one entry name and a boolean. Written to
 *  `presets.<preset>.brain_every_message` through the config editor's checked write; acked
 *  with `setup_state`. Applies from a chat's next message. */
export interface SetBrainEveryMessage extends ClientMessage {
  type: "set_brain_every_message";
  preset: string;
  on: boolean;
}

/** Create or rename a named API key without touching the secret (TD-1717).
 *
 *  `credential` omitted slugifies `name` into a new id. Present, it renames that catalog
 *  row. `base_url` sets the host that key talks to (TD-1722): omitted leaves an existing
 *  host, empty clears it so the preset URL stays in charge. Acked with `setup_state`. */
export interface SetCredential extends ClientMessage {
  type: "set_credential";
  name: string;
  credential?: string | null;
  /** TD-1722: host this key talks to. Omitted leaves an existing host; empty clears it so
   *  the preset URL stays in charge. */
  base_url?: string | null;
}

/** Remove a named key: catalog row, secret, and tier bindings (TD-1717). */
export interface DeleteCredential extends ClientMessage {
  type: "delete_credential";
  credential: string;
}

/** Bind a named key to one tier of one preset (TD-1717).
 *
 *  Empty `credential` unbinds. Narrow like `set_tier_slug`: this cannot smuggle a secret
 *  into `config.yaml`. Acked with `setup_state`. */
export interface SetTierCredential extends ClientMessage {
  type: "set_tier_credential";
  preset: string;
  tier: string;
  credential: string;
}

/** Re-read prices and limits from each tier's host (TD-5185).
 *
 *  Settings' Refresh. `GET /models` at the host each tier (and each backup) already calls,
 *  with the key it already sends, then the matched card's prices, context window and output
 *  cap are written to the user's `config.yaml`. `tier` null means every tier of `preset`.
 *  Sent only on a click. Acked with `setup_state`, whose `tier_cards` carries the outcome. */
export interface RefreshModelCards extends ClientMessage {
  type: "refresh_model_cards";
  preset: string;
  tier?: string | null;
}

/** Set the context window one tier of one preset is given (TD-5189).
 *
 *  Settings' window field. Narrow like `set_tier_slug`: a tier name and a number cannot
 *  carry a secret. The window must leave room for the tier's `max_output_tokens`
 *  reservation; the daemon refuses one that does not. Written surgically to the user's
 *  `config.yaml` (backups keep their own) and acked with `setup_state`. Applied to new
 *  sessions. */
export interface SetTierContextWindow extends ClientMessage {
  type: "set_tier_context_window";
  preset: string;
  tier: string;
  context_window: number;
}

/** A role's "Prompt caching" switch in Settings (TD-5526).
 *
 *  Narrow like `set_tier_context_window`: two names and a boolean. Written to
 *  `presets.<preset>.<tier>.prompt_cache`; acked with `setup_state`. Applied to new
 *  sessions. */
export interface SetPromptCache extends ClientMessage {
  type: "set_prompt_cache";
  preset: string;
  tier: string;
  on: boolean;
}

/** Create or replace one listed MCP server (TD-4403).
 *
 *  Command is argv tokens only. There is no `env` or `headers` field — a value typed here
 *  would land in `config.yaml`. Extra keys are forbidden so they cannot sneak in later;
 *  `set_mcp_secret` puts a value in the keychain instead (TD-5110), and the server's
 *  existing `env` / `headers` are kept. Acked with `setup_state`. Live sessions keep their
 *  previous tool set until a new session; hot-attach is out of scope. */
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

/** Store one env var or header of a listed MCP server in the keychain (TD-5110).
 *
 *  `target` is `env` for a stdio server and `header` for an http one. The value goes to the
 *  keychain item `tst-mcp.<server_id>.<entry>` and `config.yaml` gets only
 *  `keychain:<entry>`; a name that already names an entry keeps it. The value never appears
 *  in any event, log or audit record. Acked with `setup_state`. */
export interface SetMcpSecret extends ClientMessage {
  type: "set_mcp_secret";
  server_id: string;
  target: "env" | "header";
  name: string;
  value: string;
}

/** Remove one env var or header from a listed MCP server (TD-5110).
 *
 *  Drops the name from `config.yaml` and, when it named a keychain entry, deletes that
 *  item. Acked with `setup_state`. */
export interface DeleteMcpSecret extends ClientMessage {
  type: "delete_mcp_secret";
  server_id: string;
  target: "env" | "header";
  name: string;
}

/** Read MCP servers out of pasted JSON and say what importing would do (TD-5253).
 *
 *  `text` is the block from a server's README (`mcpServers`, VS Code's `servers`, or one
 *  bare entry; `//` comments and trailing commas are allowed). Nothing is saved or started.
 *  Answered with `mcp_import_preview`, which never carries a value. From a paired phone
 *  this needs the `mcp_servers` phone permission. */
export interface PreviewMcpImport extends ClientMessage {
  type: "preview_mcp_import";
  text: string;
}

/** What the person decided for one previewed server (TD-5253). */
export interface McpImportChoice {
  source_name: string;
  id: string;
  /** Required true for a server on another machine. Off by default. */
  allow_remote?: boolean;
  /** Values the preview asked for, by name. Stored in the keychain. */
  inputs?: Record<string, string>;
}

/** Save the chosen servers from the same pasted JSON (TD-5253).
 *
 *  The daemon parses `text` again and checks every choice itself. Each token goes to the
 *  keychain and `config.yaml` gets `keychain:<entry>`; a server is saved whole or not at
 *  all. An id already listed, an off-box server without `allow_remote`, a missing value or
 *  a refused server is `bad_request` and nothing is written. Acked with `setup_state`. Same
 *  phone permission as `set_mcp_server`. */
export interface ImportMcpServers extends ClientMessage {
  type: "import_mcp_servers";
  text: string;
  servers: McpImportChoice[];
}

/** Ask the daemon to run the doctor checks (TD-1104 diagnostics).
 *
 *  The daemon answers with a single `diagnostics_report` once every check completes —
 *  including the one-token provider probe, so the reply can take a second or two. */
export interface RunDiagnostics extends ClientMessage {
  type: "run_diagnostics";
}

/** Ask what a backup of a newer version's data folder would take (TD-5399).
 *
 *  Answered by `data_backup_plan`. Works in read-only mode. */
export interface PlanDataBackup extends ClientMessage {
  type: "plan_data_backup";
}

/** Copy the whole data folder, verify it, then carry on with this version (TD-5399).
 *
 *  Answered by `data_backup_done`. Works in read-only mode: it is the way out. */
export interface ContinueWithBackup extends ClientMessage {
  type: "continue_with_backup";
}

/** Ask how much of the disk undo takes for all projects (TD-5585).
 *
 *  Answered by `undo_size`. */
export interface GetUndoSize extends ClientMessage {
  type: "get_undo_size";
}

/** Before the window opens `localhost:<port>` for a chat (TD-5592).
 *
 *  With commands in a closed-off space, their servers listen in there. The answer is
 *  `server_reached`. Only the computer itself may send it: the port is one of its own. */
export interface ReachServer extends ClientMessage {
  type: "reach_server";
  session_id: string;
  port: number;
}

/** Forget everything that undo keeps, for all projects (TD-5585).
 *
 *  Answered by `undo_size` with `freed_bytes`. */
export interface FreeUpUndo extends ClientMessage {
  type: "free_up_undo";
}

/** Ask for the audit store's usage rollups (TD-1706).
 *
 *  The daemon answers with one `usage_report` carrying every bucket — session, day, and
 *  week — split by tier. Connection-scoped, like `get_setup_state`: the audit database
 *  spans every session, so scoping the question to one of them would answer a different
 *  one. */
export interface GetUsage extends ClientMessage {
  type: "get_usage";
}

/** Write the audit store's model-call records to a file (TD-1706).
 *
 *  Carries the format and nothing else. The destination is the daemon's own exports
 *  directory, deliberately not a client-supplied path: this message would otherwise be a
 *  general "write a file anywhere" verb reachable from the socket, which is a wider hole
 *  than the feature needs. The chosen path comes back on `usage_exported`. */
export interface ExportUsage extends ClientMessage {
  type: "export_usage";
  format: "jsonl" | "csv";
}

/** TD-5421: the Audit view. Every row kind in one flat shape; what only one kind has is in
 *  `detail`. TD-5423 adds `worker_id` and `parent_call_id`. */
export type AuditKind =
  | "tool_call"
  | "approval"
  | "decision"
  | "judgment"
  | "hook_run"
  | "network_egress"
  | "model_call";

/** What to show. Every field is optional; set fields all have to match.
 *
 *  A field a kind does not have (a model call has no tool) leaves that kind out when it is
 *  set. `approver` matches part of the approver's device kind or name (a tool call by its
 *  approval, or an approval row); `allowed_by` part of the allow list entry that let a tool
 *  call run; `since` is inclusive and `until` exclusive, both in Unix seconds. */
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

/** One page of the audit log for the Audit view (TD-5421).
 *
 *  Read-only and loopback-only: this computer's window and `tst` ask; a phone or a paired
 *  computer is refused (`peer_policy.LOOPBACK_VERBS`). `cursor` is the `next_cursor` of the
 *  page before, null for the first. The answer is `audit_rows`. */
export interface GetAuditRows extends ClientMessage {
  type: "get_audit_rows";
  filters?: AuditFilters;
  /** The previous page's `next_cursor`; absent for the first page. */
  cursor?: string | null;
  page_size?: number;
}

/** List the browser's saved logins: site, address, username (TD-5472).
 *
 *  Loopback-only, like the import that fills it. Answered with `browser_logins`. Never a
 *  password: those stay in the keychain.
 *
 *  Refused in read-only mode, like the other three. */
export interface BrowserLoginsList extends ClientMessage {
  type: "browser_logins_list";
}

/** Import a password manager's CSV export into the keychain (TD-5472).
 *
 *  *path* is a file on this computer, picked in the window. Each login is its own keychain
 *  item; nothing of it is logged. Answered with `browser_logins` carrying `imported`,
 *  `skipped` and `import_path`. */
export interface BrowserLoginsImport extends ClientMessage {
  type: "browser_logins_import";
  path: string;
}

/** Forget one saved login: its keychain item and its index row (TD-5472).
 *
 *  Answered with `browser_logins`. */
export interface BrowserLoginRemove extends ClientMessage {
  type: "browser_login_remove";
  site: string;
  username: string;
}

/** Delete an export file this daemon imported: it holds passwords in plain text (TD-5472).
 *
 *  Only a path a `browser_logins_import` read since the daemon started. Answered with
 *  `browser_import_file_deleted`. */
export interface BrowserImportFileDelete extends ClientMessage {
  type: "browser_import_file_delete";
  path: string;
}

/** Write the filtered audit rows, headed by the chain check, to a file (TD-5421).
 *
 *  As `export_usage`: the daemon's own exports folder, never a path the client names.
 *  Loopback-only, like `get_audit_rows`. The answer is `audit_exported`; `tst audit export`
 *  copies the file from there. */
export interface ExportAudit extends ClientMessage {
  type: "export_audit";
  format: "jsonl" | "csv";
  filters?: AuditFilters;
}

/** Ask what a support bundle will hold before it is saved (TD-5425).
 *
 *  Loopback-only, like `export_audit`. The daemon builds every entry now and keeps them;
 *  the answer is `support_bundle_plan`. */
export interface PlanSupportBundle extends ClientMessage {
  type: "plan_support_bundle";
}

/** Save the support bundle a `support_bundle_plan` showed (TD-5425).
 *
 *  `plan_id` names that plan: the zip holds exactly what it listed. As `export_audit`:
 *  written to the daemon's own exports folder, never a path the client names.
 *  Loopback-only. The answer is `support_bundle_saved`. */
export interface SaveSupportBundle extends ClientMessage {
  type: "save_support_bundle";
  plan_id: string;
}

/** List artifacts persisted with a session (TD-3201).
 *
 *  The daemon answers with `artifact_list`. Bytes stay off the wire. */
export interface ListArtifacts extends ClientMessage {
  type: "list_artifacts";
  session_id: string;
}

/** Open one artifact by id (TD-3201).
 *
 *  The daemon answers with `artifact` (metadata and path). An unknown id is a typed error.
 *  Huge bytes are not dumped on the socket. */
export interface OpenArtifact extends ClientMessage {
  type: "open_artifact";
  session_id: string;
  artifact_id: string;
}

/** Read part of a file the agent sent (TD-5143). Answered with `artifact_chunk`.
 *
 *  Only `kind == "sent_file"` artifacts, by id. No path is accepted, so this cannot become
 *  a "read anything" verb. `length` is capped at `CHUNK_MAX` so one reply fits a websockets
 *  frame on every hop.
 *
 *  `artifact_id` is 32 lowercase hex characters; `length` is 1 to 524288. */
export interface ReadArtifactChunk extends ClientMessage {
  type: "read_artifact_chunk";
  session_id: string;
  artifact_id: string;
  offset: number;
  length?: number;
}

/** Ask the last computer-use surface what is at a CSS-pixel point.
 *
 *  Browser DOM (TD-3403) or desktop AX / UIA / AT-SPI (TD-3406). Observe only — never
 *  actuates. The reply is connection-scoped `design_hit`, not a session-log event. */
export interface DesignHitTest extends ClientMessage {
  type: "design_hit_test";
  session_id: string;
  x: number;
  y: number;
}

/** Re-probe computer-use OS permissions / integrity (TD-3302, TD-3303).
 *
 *  Connection-scoped. The daemon answers with `cu_permissions`. The probe never raises a
 *  TCC prompt and never waits on a Windows grant dialog (there is none) — a hang is a
 *  defect. */
export interface CheckCuPermissions extends ClientMessage {
  type: "check_cu_permissions";
}

/** Reset this app's macOS TCC grants and re-request them (TD-4823).
 *
 *  Connection-scoped. The host runs `tccutil reset` for Screen Recording and Accessibility,
 *  forgets its prompt stamps, raises both prompts again, and the daemon answers with a
 *  fresh `cu_permissions`. A user action from the window only — never exposed as a tool.
 *  Off macOS (no host socket) this is just a re-probe. */
export interface ResetCuPermissions extends ClientMessage {
  type: "reset_cu_permissions";
}

/** Engage or clear the process-wide computer-use kill-switch (TD-3404).
 *
 *  Connection-scoped: the flag is shared across every session on this daemon, so the
 *  message carries no `session_id`. Capture (screenshot) still runs. Acked with
 *  `cu_kill_state`. */
export interface SetCuKill extends ClientMessage {
  type: "set_cu_kill";
  killed: boolean;
}

/** List persisted scheduled jobs (TD-3805).
 *
 *  Connection-scoped: jobs live in the user data dir, not a session. The daemon answers
 *  with `job_list`. Does not run anything. */
export interface ListJobs extends ClientMessage {
  type: "list_jobs";
}

/** Ask for the Code feed (TD-5440).
 *
 *  Connection-scoped: the feed is a folder other tools write, not a session. The daemon
 *  answers with this computer's `code_feed`; a viewer then also gets one `code_feed` per
 *  paired computer the hub has a copy of. Reads only; never writes the folder. */
export interface GetCodeFeed extends ClientMessage {
  type: "get_code_feed";
  /** TD-5442: the feed version (`rev`) the client already holds. The reply is then only
   *  what changed since it (`base` set), or the whole feed when that version is no longer
   *  known. A daemon that predates versions ignores it and sends the whole feed. */
  since?: string | null;
}

/** Create or replace a scheduled job (TD-3805, TD-3810).
 *
 *  Draft fields, not a natural-language parse. An existing `id` updates that job and keeps
 *  its run receipt. On that update, an omitted cadence or next run keeps the stored value,
 *  and an empty string clears it so the job can switch between recurring and one-shot.
 *  Pause is this verb with `paused` set. Firing a job is `run_job` or the scheduler tick,
 *  never this verb. Acked with `job_list`. */
export interface SaveJob extends ClientMessage {
  type: "save_job";
  id?: string | null;
  /** TD-5263: this save answers the agent's proposal on a card. The daemon checks the
   *  proposal is open on that session, then marks the job as agent-proposed itself; a
   *  client cannot assert that. Both or neither. */
  proposal_id?: string | null;
  proposal_session_id?: string | null;
  /** TD-5263: an agent-proposed job runs under skip-all only when the person ticks this on
   *  that job. null keeps the stored value. */
  allow_skip_all?: boolean | null;
  /** TD-5586: whether this job's runs ask before they act, as `set_permissions` is for a
   *  chat. On an edit, null keeps the stored choice; null on create means `ask`. `free`
   *  from a paired phone also needs `approval_switches`. Without it, a phone that changes
   *  the instruction or the workspace of a job that works freely puts that job back to
   *  `ask`. */
  permissions?: ChatPermissions | null;
  workspace?: string | null;
  instruction?: string | null;
  /** On an update, null keeps the stored value and "" clears it (TD-3810). */
  cadence?: string | null;
  /** On an update, omitted keeps the stored value and `""` clears it. */
  next_run?: string | null;
  deliver_to?: "window" | "slack" | "ntfy" | "email" | null;
  paused?: boolean;
  /** IANA name ("America/Chicago") a cron cadence is read in. Omitted on an edit keeps the
   *  job's current zone; null on create means UTC. The pane sends one on edit only for a
   *  legacy job whose cadence text changed. */
  timezone?: string | null;
  /** Catalog preset name and engine kind (TD-3812). null on create uses whatever the window
   *  is using. On an edit, null keeps the stored pin and "" clears it back to that. The
   *  name only — never a slug, URL, or key. `engine` is `native` or `grok`; "" clears and
   *  is not a kind, so the field stays a string until the job normalizes it. */
  preset?: string | null;
  /** `native` or `grok`. Same omit / `""` rules as `preset`. `""` clears; it is not a kind. */
  engine?: "" | "native" | "grok" | null;
  /** How late a slot may be and still run (TD-3813). A phrase the scheduler already
   *  understands ("2 hours", "30 minutes", "every 2 hours") or a positive number of
   *  seconds. The job stores seconds. On an edit, null keeps the stored grace and "" clears
   *  it back to always running a late slot once. Omitted on create means that too. */
  grace?: string | number | null;
  /** Extra tries after a transient scheduled failure (TD-3814). 0-3. On an edit, null keeps
   *  the stored count. Omitted on create means never retry. Run now ignores this. 0 clears
   *  a count the way "" clears grace. */
  retries?: number | null;
  /** Gap between those tries. A phrase ("10 minutes") or seconds. On an edit, null keeps
   *  the stored delay and "" means the 10-minute default when retries is at least 1.
   *  Omitted on create with retries set is that default. Ignored when retries is 0. */
  retry_delay?: string | number | null;
  /** How long this job's turn may run (TD-3819). A phrase ("20 minutes") or a number of
   *  seconds, stored as seconds, from 1 to 60 minutes. On an edit, null keeps the stored
   *  limit and "" clears it so the job uses scheduler.max_run_seconds. Omitted on create
   *  means that too. */
  max_run?: string | number | null;
  /** Another job's id to start once after this one ends ok (TD-3817). On an edit, null
   *  keeps the stored id and "" clears it. Omitted on create means no follow-on. A cycle is
   *  refused at save. The child's own schedule is not moved when it is started this way. */
  then?: string | null;
  /** Absolute path of a local .ics file (TD-3818). On an edit, null keeps the stored path
   *  and "" clears it. Omitted on create means no calendar. The file must exist when the
   *  path is set or changed. Pause omits it. */
  skip_calendar?: string | null;
  /** Case-insensitive substring, or several joined by "|". Blank matches every event. On an
   *  edit, null keeps the stored list and "" clears it back to every event. Omitted on
   *  create means every event. */
  skip_match?: string | null;
  /** One address when `deliver_to` is email (TD-3820). On an edit, null keeps the stored
   *  address and "" clears it. Omitted on create with another channel means none. Pause
   *  omits it. */
  email_to?: string | null;
}

/** Remove a scheduled job by id (TD-3805).
 *
 *  Also removes that job's run history (TD-3811) and clears `then` on any job that pointed
 *  at this id (TD-3817). Acked with `job_list`. Unknown id is a typed error. Does not run
 *  anything. `restore_job` undoes it until the daemon stops. */
export interface DeleteJob extends ClientMessage {
  type: "delete_job";
  job_id: string;
}

/** Bring a deleted job back, with its place, links and history (TD-5533).
 *
 *  Acked with `job_list`. An id that is not in its `restorable` is `job_not_found`. */
export interface RestoreJob extends ClientMessage {
  type: "restore_job";
  job_id: string;
}

/** Turn natural language into a job draft (TD-3803).
 *
 *  Does not persist. The daemon answers with `job_draft` for the user to edit before
 *  `save_job`. The parse is the worker-shaped schema (deterministic); it is not a model
 *  call and not a save. */
export interface ParseJob extends ClientMessage {
  type: "parse_job";
  text: string;
}

/** Fire one scheduled job now (TD-3809).
 *
 *  Connection-scoped. The daemon starts the turn as its own task and answers at once with
 *  `job_list` (`running` set on that row). A second `job_list` is pushed when the turn
 *  finishes. Does not move `next_run` and does not change `paused`, including on a job that
 *  is already paused. Unknown id is `job_not_found`; a job already in flight is
 *  `job_running`. */
export interface RunJob extends ClientMessage {
  type: "run_job";
  job_id: string;
}

/** End the turn a scheduled job is running, clock or Run now (TD-5533).
 *
 *  `stop_turn` for the run's own chat, which stays open. The run ends `failed` and is not
 *  retried. Acked with `job_list`. A job that is not running is left as it is, so a click
 *  that lands late does nothing. */
export interface StopJob extends ClientMessage {
  type: "stop_job";
  job_id: string;
}

/** List one job's run history (TD-3811).
 *
 *  Connection-scoped. The daemon answers with `job_runs`, newest first. Unknown id is
 *  `job_not_found`. Does not run the job. History is not part of `job_list`: that push
 *  already happens on every fire, and a capped log does not belong on every pause. */
export interface ListJobRuns extends ClientMessage {
  type: "list_job_runs";
  job_id: string;
}

/** List built-in and user job templates (TD-3816).
 *
 *  Connection-scoped. The daemon answers with `job_templates`. Does not create a job or a
 *  template file. */
export interface ListJobTemplates extends ClientMessage {
  type: "list_job_templates";
}

/** Stop one background worker of a session (TD-5299). Its siblings run on.
 *
 *  An id that is not running is `worker_not_found`. */
export interface WorkerStop extends ClientMessage {
  type: "worker_stop";
  session_id: string;
  worker_id: string;
}

/** Dismiss the agent's schedule proposal; nothing is scheduled (TD-5263).
 *
 *  Answered on the session's log with `schedule_proposal_decision`. An id that is not open
 *  is `proposal_not_found`. */
export interface DismissScheduleProposal extends ClientMessage {
  type: "dismiss_schedule_proposal";
  session_id: string;
  proposal_id: string;
}

/** Store the current job form as a new template (TD-3816).
 *
 *  Create only. The daemon assigns the id, so a client cannot overwrite a built-in. An
 *  empty instruction is allowed: the weekday digest ships that way. Acked with
 *  `job_templates`. Does not create a job. `name` is not `min_length` here — an empty or
 *  secret-shaped name is refused by the template check, whose message does not echo the
 *  text. */
export interface SaveJobTemplate extends ClientMessage {
  type: "save_job_template";
  name: string;
  instruction?: string;
  cadence?: string | null;
  next_run?: string | null;
  deliver_to?: "window" | "slack" | "ntfy" | "email" | null;
  grace?: string | number | null;
  retries?: number | null;
  retry_delay?: string | number | null;
  /** Same phrases as a job. Omitted means the config limit (TD-3819). */
  max_run?: string | number | null;
  preset?: string | null;
  engine?: "" | "native" | "grok" | null;
  workspace?: string | null;
  /** One address when `deliver_to` is email (TD-3820). Omitted means none. */
  email_to?: string | null;
}

/** Remove a user job template (TD-3816).
 *
 *  Built-ins answer `template_builtin` and are not removed. Unknown id is
 *  `template_not_found`. Acked with `job_templates`. */
export interface DeleteJobTemplate extends ClientMessage {
  type: "delete_job_template";
  template_id: string;
}

/** Read one chat into a job draft (TD-3816).
 *
 *  Connection-scoped. The daemon answers with `session_job_source`. `session_list` has no
 *  engine and no full first message, so this is the read. It does not create a job. Unknown
 *  id is `session_not_found`. */
export interface GetSessionJobSource extends ClientMessage {
  type: "get_session_job_source";
  session_id: string;
}

/** Hold-to-talk audio for speech-to-text (TD-4701).
 *
 *  Used when Settings has dictation on. The daemon POSTs to `voice.base_url` or
 *  `speech.base_url` and answers with `transcript`. `audio_b64` is the recording's bytes.
 *  There is no cloud default; OS dictation never reaches this verb. */
export interface Transcribe extends ClientMessage {
  type: "transcribe";
  audio_b64: string;
  mime?: string;
}

/** Download the read-aloud voice to this computer (TD-5509).
 *
 *  Machine-wide, no session. Answered with `read_aloud_state`, which is then sent to every
 *  window and phone as the download goes on. */
export interface InstallReadAloud extends ClientMessage {
  type: "install_read_aloud";
}

/** Speak one sentence (TD-5509). Answered with `read_aloud_audio`.
 *
 *  `id` is the window's own and comes back with the audio. Sentences are spoken in the
 *  order they were asked for. */
export interface ReadAloudRequest extends ClientMessage {
  type: "read_aloud";
  /** This window's own; it comes back with the audio. */
  id: string;
  text: string;
}

/** Forget the sentences this window asked for and has not got (TD-5509). No reply. */
export interface StopReadAloud extends ClientMessage {
  type: "stop_read_aloud";
}

/** Save email settings (TD-3820, TD-4854). Acked with `setup_state`.
 *
 *  `password` is written to the keychain and never stored on `setup_state`. null or ""
 *  leaves the stored password alone. `google_client_secret` is the same for the desktop
 *  client secret. */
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
  /** Desktop client secret (TD-4854). Written to the keychain. null or "" leaves the stored
   *  secret alone. Never echoed on setup_state. */
  google_client_secret?: string | null;
}

/** Send one short test to `to` (TD-3820). Acked with `email_test_result`. */
export interface TestEmail extends ClientMessage {
  type: "test_email";
  to?: string;
}

/** Settings → Configuration (TD-5203): every config.yaml key, as a schema and values.
 *
 *  Answered with `config_editor`. Only the computer itself may ask: the file names this
 *  computer's commands, hosts and listener (peer_policy). */
export interface GetConfigEditor extends ClientMessage {
  type: "get_config_editor";
}

/** Write one config.yaml value (TD-5203).
 *
 *  `path` names the key by mapping keys and list positions; a position one past a list's
 *  end appends to it. The whole would-be file is loaded as the daemon loads it before an
 *  atomic write that keeps every other byte. Acked with `config_editor`; refused with
 *  `config_value_rejected` and the file untouched. `version` is the `config_editor` version
 *  the edit was made against: a path through a list position is refused once the file has
 *  changed since. Only the computer itself may send it. */
export interface SetConfigValue extends ClientMessage {
  type: "set_config_value";
  path: (string | number)[];
  value: JsonValue;
  /** The config_editor version the edit was made against. */
  version?: string;
}

/** Put one config.yaml key back to its default (TD-5203).
 *
 *  A key at a fixed place goes back to what TST Desk ships (the value in the packaged
 *  config.yaml, else the built-in one). A key inside a list item or map entry loses its
 *  line and takes the built-in default; a path that ends at a list item or map entry
 *  removes it. Acked and refused like `set_config_value`. */
export interface ResetConfigValue extends ClientMessage {
  type: "reset_config_value";
  path: (string | number)[];
  version?: string;
}

/** Start GitHub device flow (TD-4852). Acked with `github_status`.
 *
 *  The device code stays in the daemon. The reply carries the user code and the
 *  verification URL only. */
export interface GithubConnect extends ClientMessage {
  type: "github_connect";
}

/** Delete the GitHub keychain item (TD-4852). Acked with `github_status`. */
export interface GithubDisconnect extends ClientMessage {
  type: "github_disconnect";
}

/** Start Microsoft sign-in (TD-4853). Acked with `microsoft_status`.
 *
 *  The daemon opens the browser and listens on 127.0.0.1. The code, the verifier, and the
 *  tokens stay in the daemon. */
export interface MicrosoftConnect extends ClientMessage {
  type: "microsoft_connect";
}

/** Delete the Microsoft keychain item (TD-4853). Acked with `microsoft_status`. */
export interface MicrosoftDisconnect extends ClientMessage {
  type: "microsoft_disconnect";
}

/** Start Google sign-in (TD-4854). Acked with `google_status`.
 *
 *  The daemon opens the browser and listens on 127.0.0.1. The code, the verifier, the
 *  client secret, and the tokens stay in the daemon. */
export interface GoogleConnect extends ClientMessage {
  type: "google_connect";
}

/** Delete the Google token keychain item (TD-4854). Acked with `google_status`.
 *
 *  The desktop client secret is a different item and is left in place. */
export interface GoogleDisconnect extends ClientMessage {
  type: "google_disconnect";
}

export type ClientMessageUnion =
  | Hello
  | BrowserLoginsList
  | BrowserLoginsImport
  | BrowserLoginRemove
  | BrowserImportFileDelete
  | Pair
  | OpenWorkspace
  | UserMessage
  | SendQueued
  | RemoveQueued
  | EditRule
  | RemoveRule
  | LoadHistory
  | SubmitLineComments
  | Approve
  | AlertSeen
  | Deny
  | AlwaysAllow
  | AlwaysAllowTool
  | AnswerQuestion
  | ReviewPlan
  | ListPolicyRules
  | RevokePolicyRule
  | ForkFrom
  | RetryTurn
  | EndWait
  | CompactContext
  | SetBranch
  | PreviewRestoreFiles
  | OpenResult
  | ShowTurnChanges
  | RestoreFiles
  | ExtractAttachment
  | SetSkipAllApprovals
  | SetLoadGlobalMemory
  | SetCoworker
  | SetAwakeOnBattery
  | SetClosedSpace
  | SetVoice
  | SetCuIndicators
  | SetCuPolicy
  | RestoreLastGoodConfig
  | DecideFolderTrust
  | RevokeFolderTrust
  | SetJudgments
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
  | SetPermissions
  | AnswerHeldAsks
  | SetSessionPreset
  | SwitchPreset
  | CheckPresets
  | GetPresetRoles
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
  | ValidateApiKey
  | ListEndpointModels
  | ScanLocalServers
  | AddModel
  | TestModel
  | SetPreset
  | DuplicatePreset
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
  | GetUndoSize
  | ReachServer
  | FreeUpUndo
  | ExportUsage
  | GetAuditRows
  | ExportAudit
  | PlanSupportBundle
  | SaveSupportBundle
  | DeleteApiKey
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
  | ParseJob
  | RunJob
  | StopJob
  | RestoreJob
  | ListJobRuns
  | ListJobTemplates
  | SaveJobTemplate
  | DismissScheduleProposal
  | WorkerStop
  | DeleteJobTemplate
  | GetSessionJobSource
  | Transcribe
  | InstallReadAloud
  | ReadAloudRequest
  | StopReadAloud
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
  | GoogleDisconnect;

// ── Daemon → Client ────────────────────────────────────────────────

/** Out-of-band handshake reply to `hello`. Not a sequenced daemon event.
 *
 *  `build_hello_ack` writes it. It is in neither union. */
export interface HelloAck {
  type: "hello_ack";
  version: number;
  /** TD-5015: this daemon's identity (`mid_<16hex>`, not a secret) and its computer's name,
   *  sent only after auth. Absent from an older daemon. */
  machine_id?: string | null;
  desktop_name?: string | null;
  /** TD-5508: this daemon confirms a `user_message` that carries an id and drops a second
   *  copy. Absent from an older daemon. */
  message_ids?: boolean;
  /** TD-5530: this daemon takes `retry_turn`. Absent from an older daemon. */
  retry_turn?: boolean;
  /** TD-5599: this daemon sends a paired phone its alerts, on a connection that asks for
   *  them. False on one that asked and is no paired phone. Absent from an older daemon. */
  alerts?: boolean;
  /** TD-5603: this daemon's own version, for an app that finds one already at work. Absent
   *  from an older daemon. */
  engine_version?: string | null;
}

/** Out-of-band reply to `pair` (TD-5014), like `hello_ack`.
 *
 *  Not a sequenced event and in neither union. `token` is this device's own key; it goes
 *  straight to the attach store and is never shown or logged. `build_pair_ok` writes it. */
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

/** An `error` sent straight to one client, such as a refused message or handshake.
 *
 *  It never goes through a session's log, so it has no `seq` and no `ts`, and that is how a
 *  reader tells it from the event of the same `type`. Its other fields are those of
 *  `Error`, which says what each one means. The window reads both as `Error`, and does
 *  without the `seq`. `build_error` writes it. */
export interface ErrorReply {
  type: "error";
  session_id?: string | null;
  code: string;
  message: string;
  machine?: string | null;
  in_reply_to?: string | null;
  tool_call_id?: string | null;
  proposal_id?: string | null;
  comment_ids?: string[] | null;
  message_id?: string | null;
  fields?: Record<string, string> | null;
  files?: string[] | null;
  check_lacks?: boolean | null;
}

/** Session state transition. */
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
  /** Agent engine this session is running. Additive; older clients ignore it. null on a log
   *  event written before the field existed — the UI must not invent native/grok from that
   *  silence. New events always stamp the loop the session actually started with. */
  engine?: "native" | "grok" | null;
  /** With `paused`: the app paused the turn because it was stuck, so the next message goes
   *  on with it. False for a pause at a cap. Additive. */
  stuck?: boolean;
}

/** The conversation forked or a sibling was selected (TD-1708).
 *
 *  The viewer drops every row after the `user_index`-th user message, replaces that user
 *  message with `content`, and treats later events as the active sibling. `seq` is stamped
 *  by the session log. */
export interface ConversationReset extends DaemonEvent {
  type: "conversation_reset";
  session_id: string;
  user_index: number;
  sibling_index: number;
  sibling_count: number;
  content: string;
  /** User turns the conversation holds after a sibling is selected, in the window's
   *  numbering (TD-5129: the session index numbers turns from it). null for an edit, whose
   *  `user_turn` follows and is turn `user_index + 1`. */
  user_turns?: number | null;
}

/** One file "Restore files to here" would change (TD-5125).
 *
 *  `change` is what restoring does: `modify` the content, `delete` a file the agent made,
 *  or `recreate` one it deleted. A `hand_edited` file was changed by something other than
 *  the agent after the agent did; it is left alone unless the person ticks it.
 *
 *  From the undo store (TD-5585) each entry also says who changed it. `by`: `this` chat,
 *  one of its background programs that is `running`, an `other_chat` (`chats` names those
 *  that may have had a part, by session id), somebody by `hand`, or `unsure`. All but the
 *  first two come with `hand_edited`. `by_command`: a command or an outside tool may have
 *  had a part in it, not only a file tool. `keeps_others`: only the agent's part is taken
 *  out, what others changed in the file stays. `lost`: it can't come back, and why.
 *  `name_only`: the file holds keys, so `diff` leaves it out. */
export interface RestoreFileEntry {
  path: string;
  change: "modify" | "delete" | "recreate";
  hand_edited: boolean;
  kind?: "file" | "link" | "folder";
  by?: "this" | "running" | "other_chat" | "hand" | "unsure" | null;
  by_command?: boolean;
  chats?: string[];
  keeps_others?: boolean;
  lost?: string | null;
  name_only?: boolean;
}

/** A file or folder that a restore can't or didn't bring back, and why (TD-5585).
 *
 *  `path` is "." for the whole project. `why` is one of a few words, or what the system
 *  said. */
export interface RestoreLeftOut {
  path: string;
  why: string;
}

/** A repository of the project that is not as it was at the turn (TD-5585).
 *
 *  `folder` is "" for the project's own. A branch is null when there was no commit on it,
 *  or none was checked out. `commits` go when the repository is put back, `commits_back`
 *  come back; both 0 when only something else differs (what is staged, a tag, a stash), or
 *  when git can't tell. */
export interface RestoreGitState {
  folder?: string;
  by?: "this" | "running" | "other_chat" | "hand" | "unsure";
  branch?: string | null;
  branch_now?: string | null;
  commits?: number;
  commits_back?: number;
}

/** What "Restore files to here" would undo (TD-5125). This connection only.
 *
 *  `files` is every file the agent changed since the turn, with paths relative to the
 *  repository; `diff` shows each from how it was then to how it is now (the changes a
 *  restore takes away), cut at a size limit when `diff_truncated`. `covers` says whether
 *  every change of the project's files is known or only the agent's own file edits, and
 *  `not_covered` what is missing even so (TD-5585). No files and no `git_state` means
 *  nothing to restore. */
export interface FilesRestorePreview extends DaemonEvent {
  type: "files_restore_preview";
  session_id: string;
  turn_id: string;
  plan_id: string;
  files: RestoreFileEntry[];
  diff: string;
  diff_truncated: boolean;
  covers?: "file_edits" | "project";
  not_covered?: RestoreLeftOut[];
  git_state?: RestoreGitState[];
  undoes?: number | null;
}

/** One artifact on `artifact_list` (TD-3201). Path, not bytes.
 *
 *  `kind == "sent_file"` (TD-5143) is a copy the agent sent with `send_file`: it always
 *  carries `name`, `size`, `sha256` and `tool_call_id`, and its `path` is the folder
 *  `artifacts/<id>`, which clients never open. The bytes come from `read_artifact_chunk`.
 *
 *  A daemon from before TD-5143 omits `kind`. */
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

/** Answer to `open_result` (TD-5601). This connection only.
 *
 *  `full_path` is for a window on this computer, which opens it with `open_path`. `file` is
 *  the copy for any other. `whole` is false when the copy is a page with pictures, styles
 *  or scripts of its own beside it: they stay on the computer. */
export interface ResultFile extends DaemonEvent {
  type: "result_file";
  session_id: string;
  path: string;
  full_path: string | null;
  file: ArtifactEntry | null;
  whole: boolean;
}

/** One file that a turn changed (TD-5601).
 *
 *  `by`: `this` chat, or one of its background programs that is `running`. In
 *  `turn_changes` also a file that this chat did not change for certain: an `other_chat`,
 *  somebody by `hand`, or `unsure`. `also`: somebody else changed the file meanwhile as
 *  well. `unseen` says why `diff` does not have it: it holds `keys`, is no `text`, is too
 *  `big`, or how it was is `gone`. */
export interface ChangedFile {
  /** Relative to the project's folder. */
  path: string;
  change: "added" | "changed" | "removed";
  by?: "this" | "running" | "other_chat" | "hand" | "unsure";
  also?: boolean;
  unseen?: "keys" | "text" | "big" | "gone" | null;
}

/** The files that a turn changed, before and after it (TD-5601). This connection only. */
export interface TurnChanges extends DaemonEvent {
  type: "turn_changes";
  session_id: string;
  turn_id: string;
  files: ChangedFile[];
  diff: string;
  diff_truncated: boolean;
}

/** Answer to `extract_attachment` (TD-5131). This connection only.
 *
 *  On success: `kind` (`pdf` | `docx` | `xlsx`), `units` (pages or sheets; 0 for DOCX),
 *  `text_bytes` (what the caps measure) and `tokens` (an estimate at the daemon's
 *  chars-per-token). On a refusal `error_code` and `message` say why, in the copy the same
 *  file would earn on send, and the counts stay 0. A file that is not a document is
 *  `attachment_not_document`. */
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

/** Files were put back as they were before a user turn (TD-5125).
 *
 *  `restored` were written, `removed` were deleted, `left_alone` are the hand-edited files
 *  nobody ticked, and `lfs_pointers` were written as a git-lfs pointer because the object
 *  is not stored locally. All are named from `root`, the folder of the repository; an
 *  engine from before TD-5582 leaves it out. `undo_point` is where the undo store keeps the
 *  files as they were just before (TD-5585): with it this can be taken back. */
export interface FilesRestored extends DaemonEvent {
  type: "files_restored";
  session_id: string;
  turn_id: string;
  restored: string[];
  removed: string[];
  left_alone: string[];
  lfs_pointers: string[];
  root?: string;
  not_done?: RestoreLeftOut[];
  git_state?: string[];
  undo_point?: number | null;
  undoes?: number | null;
}

/** Where a message sent mid-turn joined the running turn (TD-5112).
 *
 *  `turn_id` is the running turn's own `user_turn` id. `step` counts the model calls that
 *  turn had made (0: it still waited for its model server, or does so again after a
 *  restart), and `after_tool_call_ids` is the tool batch whose results the model read just
 *  before this message. */
export interface SteerPoint {
  turn_id: string;
  step: number;
  after_tool_call_ids: string[];
}

/** A user message the loop has accepted (needed for honest replay).
 *
 *  The client echoes locally on send. This event exists so a restarted daemon can replay
 *  the user's side of the transcript without inventing it. `turn_id` lets a live echo and
 *  the replayed event be the same row rather than a duplicate.
 *
 *  `steer` is set when the message was sent while a turn ran and the loop handed it to that
 *  turn at a tool-batch boundary (TD-5112): no new turn starts, and the model reads it
 *  before its next step. Additive; `null` for a message that starts a turn.
 *
 *  `run_permissions` (TD-5118) are the `tst run` rules this turn runs under, as the daemon
 *  took them, so the run can tell they were applied and a replay shows why a call ran or
 *  was refused without asking. Additive; `null` for a turn with none.
 *
 *  `line_comments` (TD-5132) are the diff comments this message carried, as the daemon took
 *  them, so the window can mark each one resolved when a later write touches its lines.
 *  Additive; `null` for any other turn. */
export interface UserTurn extends DaemonEvent {
  type: "user_turn";
  session_id: string;
  turn_id: string;
  content: string;
  /** Set when the message steered a running turn instead of starting one (TD-5112).
   *  Additive: older daemons omit it, and null starts a turn. */
  steer?: SteerPoint | null;
  /** The `tst run` rules this turn runs under (TD-5118). Additive: older daemons omit it,
   *  and null is a turn without them. */
  run_permissions?: RunPermissions | null;
  /** The diff comments this message carried (TD-5132), so the window can mark each resolved
   *  once a later write touches its lines. Additive. */
  line_comments?: LineCommentAnchor[] | null;
  /** CHAT-02: `content` folds a text file's body in for the model. The window shows `typed`
   *  and a chip per `attachments` instead, and matches its own echo on `typed`. Additive;
   *  null when there were no files or the daemon predates it. */
  typed?: string | null;
  attachments?: TurnAttachment[] | null;
  /** Additive (TD-5581): `[REDACTED]` in this row hides a value on the screen that the
   *  model did read. Set by the log's scrub; null when it hid nothing. */
  masked?: boolean | null;
  /** Additive (TD-5602): no person wrote it. The app started the turn, because a background
   *  command ended; `content` says it in one sentence. */
  from_app?: boolean;
}

/** The message with this id is saved on disk (TD-5508).
 *
 *  Answers a `user_message` that carried a `message_id`, to that connection only, once its
 *  queue file is written: from here a restart keeps it. Never logged. The `user_turn`
 *  cannot do this job alone, as it comes when the turn starts, which for a queued message
 *  is a whole turn later. A lost answer costs nothing: the window sends the message again
 *  and gets another, and a replay's `user_turn` or `queued_messages` with the id confirms
 *  it as well.
 *
 *  The `user_turn` it becomes carries the same id as its `turn_id`. */
export interface UserMessageAccepted extends DaemonEvent {
  type: "user_message_accepted";
  session_id: string;
  message_id: string;
}

/** One message a restart left held (TD-5155).
 *
 *  `content` is the text the `user_turn` will show. `images_dropped` counts attached images
 *  that were not kept: the message goes out without them. They are kept, unless their file
 *  is gone, an older version wrote the queue, or the chat is on the Grok engine. */
export interface QueuedMessageEntry {
  queued_id: string;
  content: string;
  images_dropped: number;
}

/** The session's held messages, in order, whole each time (TD-5155).
 *
 *  A message the daemon accepted but no turn had started when it stopped comes back here
 *  instead of being sent: the person picks `send_queued` or `remove_queued`. In `following`
 *  are those that begin by themselves. Logged when the list changes and after a restart
 *  that left any, so the latest one in a replay is the list. */
export interface QueuedMessages extends DaemonEvent {
  type: "queued_messages";
  session_id: string;
  messages: QueuedMessageEntry[];
  following?: QueuedMessageEntry[];
}

/** A streamed chunk of assistant output.
 *
 *  `response_id` (TD-5159, additive) names the model response the text belongs to, so an
 *  `assistant_retract` can withdraw exactly that response. Lines the daemon writes itself
 *  (a failure, a progress note) and older daemons leave it `null`; such text is never
 *  withdrawn. */
export interface AssistantDelta extends DaemonEvent {
  type: "assistant_delta";
  session_id: string;
  delta: string;
  /** The model response this text belongs to (TD-5159), so an `assistant_retract` can
   *  withdraw exactly it. Absent or null on text the daemon writes itself (a failure, a
   *  progress note) and from older daemons; such text is never withdrawn. */
  response_id?: string | null;
}

/** Which tier and model write the response `response_id` (JOURNEY1-10).
 *
 *  Sent once per model response, before its text. The window labels each reply with it and
 *  marks the point where a chat moves from one tier to another, so the person can see who
 *  is answering.
 *
 *  `continues` (additive): the response before it was cut at the output cap in plain text,
 *  and this one goes on from where it stopped (TD-5502).
 *
 *  `clean` (additive, TD-5607): the response's text is for the person alone, without the
 *  lines the app asked for. `corrects` (additive): sent once more for the same response,
 *  before its first text, when that text takes the place of the report above it. */
export interface AssistantModel extends DaemonEvent {
  type: "assistant_model";
  session_id: string;
  response_id: string;
  tier: "brain" | "worker" | "validator";
  model: string;
  /** The response before it was cut at the output cap, and this one goes on from where it
   *  stopped. Absent from older daemons. */
  continues?: boolean;
  /** Its text holds nothing that is for the app (TD-5607). Absent from older daemons, whose
   *  replies may hold such lines. */
  clean?: boolean;
  /** Its text takes the place of the report above it (TD-5607). */
  corrects?: boolean;
}

/** A streamed chunk of a reasoning model's thinking (TD-1901).
 *
 *  Deliberately not an `assistant_delta` with a flag. The transcript has to be able to tell
 *  thinking from answer long after the stream ended — to fold one and not the other, and to
 *  keep reasoning out of what is replayed to the provider — and a flag on a shared type
 *  makes that a runtime check every consumer has to remember to perform.
 *
 *  It has the same shape as `assistant_delta`, and only that one's content is the answer. */
export interface AssistantReasoning extends DaemonEvent {
  type: "assistant_reasoning";
  session_id: string;
  delta: string;
  /** The model response this thinking belongs to (TD-5159), as on `AssistantDelta`. */
  response_id?: string | null;
  /** What the agent wrote in its reply for the app (TD-5607): how the goal stands, whether
   *  a step does its part. Absent on thinking. */
  for_app?: boolean;
}

/** Withdraw one model response's shown text and thinking (TD-5159).
 *
 *  The provider went quiet partway through the reply (`reason` is the error code,
 *  `stream_stalled`), and the loop asks again. The same goes for a reply the endpoint cut
 *  off (`stream_interrupted`, TD-5183), one the reply guard cut (`reply_guarded`, TD-5175),
 *  and one that spent the whole output cap thinking and is asked again with a larger cap
 *  (`output_cap_thinking`, TD-5233), or stopped there inside a tool call
 *  (`output_cap_tool_call`, TD-5461), and for one that TST Desk's own restart cut off
 *  (`restart`, TD-5587). One goes and is not asked again: an answer that is only a line for
 *  the app, so the reply before it stands. That is "Not asked for" to its question about
 *  older open work (`not_asked_for`, after `todo_loop` `older_asked`), "Goal: met" to one
 *  about the goal (`goal_met`) and "Nothing to do now" (`nothing_to_do`, after
 *  `promise_asked`), and an answer that repeats the reply before it or the app's own words,
 *  that is only "Goal: needs the user, ..." once more, or that broke off (`nothing_new`).
 *  Every `assistant_delta` and `assistant_reasoning` carrying this `response_id` is no
 *  longer part of the reply: a client removes it, and the retry streams under a new id.
 *  Nothing else on the row goes: tool calls that already ran, and text from earlier
 *  responses in the turn, stay. The partial text never entered the model's conversation. A
 *  client that does not know this event drops it and keeps showing the withdrawn text above
 *  the retry. */
export interface AssistantRetract extends DaemonEvent {
  type: "assistant_retract";
  session_id: string;
  response_id: string;
  reason: string;
}

/** A tool call about to be executed. */
export interface ToolCall extends DaemonEvent {
  type: "tool_call";
  session_id: string;
  tool_call_id: string;
  name: string;
  arguments: Record<string, unknown>;
  decision_class?: "A" | "B" | "C" | null;
  /** TD-5423: set when a delegate, workflow task or checker child made the call:
   *  `worker_id` names that child's run, `parent_call_id` the `delegate` or `workflow` call
   *  that started it. The child's events are relayed onto the parent's log; a window nests
   *  them under the call its `worker_run_started` named, never by matching this id. */
  worker_id?: string | null;
  /** TD-5423: the `delegate` or `workflow` call that started that child. */
  parent_call_id?: string | null;
}

/** A `delegate` or `workflow` call started a child's run (TD-5423).
 *
 *  Logged on the parent's log once per run, at spawn, while that call is the one being
 *  dispatched: a foreground `delegate`, a `workflow` task or checker, or a background
 *  `delegate` (whose run may wait for a slot after its call returned). So the call it names
 *  is the latest earlier `tool_call` with `parent_call_id`: call ids repeat across replies
 *  (`call_0`), and this is what says which one started the run. Every event of the run
 *  carries the same `worker_id`; the audit writer records the run on that call's own
 *  `tool_calls` row (`spawned_runs`). */
export interface WorkerRunStarted extends DaemonEvent {
  type: "worker_run_started";
  session_id: string;
  worker_id: string;
  parent_call_id: string;
}

/** One step of a delegated worker's run, for display only (TD-5117).
 *
 *  The worker's transcript rides on the `delegate` call's `tool_result` so the window can
 *  show it. The parent model never sees it: its tool message is the capped summary in
 *  `output`. `text` is cut to a few thousand characters per step, and `truncated` says so. */
export interface WorkerStep {
  kind: "task" | "reply" | "tool_call" | "tool_result" | "note";
  text: string;
  tool?: string | null;
  status?: "success" | "error" | null;
  /** The step's text was cut to a few thousand characters. */
  truncated?: boolean;
}

/** One after-write hook, a formatter or a linter, that ran on a write's files (TD-5135).
 *
 *  `status` is `passed` (exit 0), `failed` (another exit code), `timed_out` (killed at its
 *  `timeout_seconds`) or `error` (it could not start). `changed` says it rewrote a file, as
 *  a formatter does. The output goes to the model in the call's `output`; this is the step
 *  timeline's record of it. */
export interface AfterWriteRun {
  name: string;
  status: "passed" | "failed" | "timed_out" | "error";
  exit_code?: number | null;
  duration_ms: number;
  /** The hook rewrote a file, as a formatter does. */
  changed?: boolean;
}

/** The result of a tool call. */
export interface ToolResult extends DaemonEvent {
  type: "tool_result";
  session_id: string;
  tool_call_id: string;
  status: "success" | "error";
  output: string;
  truncated: boolean;
  /** Machine-readable code for `error` status ("approval_denied", "policy_denied",
   *  "boundary_refusal", …). Carried so the UI can distinguish "denied by user" from a
   *  generic handler error (TD-1007). */
  error_code?: string | null;
  /** Unified diff of what a write changed (TD-604), for display. */
  diff?: string | null;
  /** The read-only shell list entries that let the call run without asking (TD-5103). Empty
   *  when anything else decided: a policy rule, an approval, or another class default. The
   *  audit row keeps them. */
  allowed_by?: string[];
  /** A `delegate` call's worker transcript (TD-5117), for display. Empty for every other
   *  tool. */
  transcript?: WorkerStep[];
  /** The after-write hooks that ran on an fs_write or fs_edit's files (TD-5135), with how
   *  long each took. Empty for every other call. */
  hooks?: AfterWriteRun[];
  /** TD-5423: a worker's call, as on its `tool_call`. */
  worker_id?: string | null;
  parent_call_id?: string | null;
  /** TD-5536: the call was held back, not broken: it runs once the agent has written its
   *  goal. `null` for every other result, and in older logs. */
  waits_for?: "goal" | null;
  /** Additive (TD-5581): `[REDACTED]` in `output` hides a value on the screen that the
   *  model did read. Set by the log's scrub; null when it hid nothing. */
  masked?: boolean | null;
  /** Additive (TD-5590): how the check that the call was ended, from a tool that knows: 0
   *  when it passed. `null` for every other tool, `shell` too: its exit code stands in
   *  `output`. */
  check_code?: number | null;
}

/** A streamed chunk of a shell command's stdout or stderr (TD-605).
 *
 *  Emitted by the shell handler as output arrives, so the timeline shows command output
 *  live rather than one block at the end. */
export interface ShellOutput extends DaemonEvent {
  type: "shell_output";
  session_id: string;
  tool_call_id: string;
  stream: "stdout" | "stderr";
  chunk: string;
}

/** Progress a long tool reported while it runs (TD-5105).
 *
 *  MCP servers send `notifications/progress` against the call's token. `total` is absent
 *  when the server does not know it. Events are thinned to two a second per call. */
export interface ToolProgress extends DaemonEvent {
  type: "tool_progress";
  session_id: string;
  tool_call_id: string;
  progress: number;
  total?: number | null;
  message?: string | null;
}

/** A saved policy rule, surfaced to clients (TD-803).
 *
 *  `(tool, args)` is the identity used for individual revocation in settings. `exact`
 *  (TD-5149) is the one text `args` matches when it has no wildcard, with Always allow's
 *  escapes read back (`app/[[]id]/page.tsx` → `app/[id]/page.tsx`), so the window can show
 *  the path a rule is for; `null` for a glob. */
export interface PolicyRuleSummary {
  tool: string;
  args: string;
  effect: "auto" | "ask" | "never";
  /** The one text `args` matches when it has no wildcard, with Always allow's escapes read
   *  back (`app/[[]id]/page.tsx` → `app/[id]/page.tsx`). Null for a glob; absent from an
   *  older daemon (TD-5149). */
  exact?: string | null;
}

/** Which child is asking, on a child's approval card (TD-5268).
 *
 *  A `delegate` or `workflow` child's call parks on its parent's session, and the card used
 *  to read as if the session's own agent had asked. `id` is the child's run (its
 *  `worker_id` since TD-5423, the prefix of its tool-call ids); `parent_call_id` is the
 *  `delegate` or `workflow` call that started it. `tier` is the tier's name, never a model
 *  slug. */
export interface ApprovalWorker {
  id: string;
  parent_call_id: string;
  via: "delegate" | "workflow";
  kind: "worker" | "research" | "check";
  agent?: string | null;
  /** A workflow task's number, from 1. null for a `delegate` child. */
  index?: number | null;
  label?: string;
  task?: string;
  tier?: string;
  /** Set when the child works in a worktree of its own: the paths on the card are in that
   *  copy, not in the session's folder. */
  worktree_branch?: string | null;
}

/** What a shell command on an approval card would run in (TD-5294).
 *
 *  `level` `none` with `outside` true: the closed-off space is off for this workspace or
 *  the command is excluded, so it runs on the computer. `level` `none` without it: the
 *  closed-off space applies but cannot run here, so the command is refused. `line` is the
 *  card's own sentence. */
export interface ApprovalSandbox {
  level: "full" | "partial" | "none";
  backend: string;
  outside?: boolean;
  gaps?: string[];
  line: string;
}

/** A request for user approval of a tool call (TD-802).
 *
 *  `summary` is the human-readable action ("Run `npm test`"); `reason` is why approval is
 *  required ("decision class B requires approval", "policy rule `shell: rm *` → ask").
 *
 *  `proposed_always_allow` (TD-803) is the rule that "always allow in this workspace" would
 *  write, or `null` when the call is a class-C decision that can never be always-allowed,
 *  or when the workspace config is not trusted and no rule could be saved into it
 *  (TD-5113), or when an `ask` or `never` rule with the same `(tool, args)` is saved and
 *  Always allow would replace it (TD-5149). The client shows it before the user commits to
 *  saving it. */
export interface ApprovalRequest extends DaemonEvent {
  type: "approval_request";
  session_id: string;
  tool_call_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  /** APPROVE-03: for fs_write and fs_edit, the unified diff the call would write, computed
   *  before it is parked. null when it cannot be known. */
  diff?: string | null;
  decision_class: "A" | "B" | "C";
  summary: string;
  reason: string;
  proposed_always_allow?: PolicyRuleSummary | null;
  /** TD-5471: the card's own Always allow offer, when it is not a workspace rule: "Always
   *  allow on <site>" for a signed-in site, which Always allow adds to the browser's global
   *  site list. Set: the card offers it, and `always_allow` takes it. null: the workspace
   *  rule above. */
  always_allow_label?: string | null;
  /** TD-5586: the rule `always_allow_tool` would write: this outside tool (MCP or plugin)
   *  with any input. null: one of the app's own tools, a class-C call, a worker's card, or
   *  a rule that would not let this call run. Additive. */
  proposed_allow_tool?: PolicyRuleSummary | null;
  /** TD-5294: for a shell call, what it would run in. null: not a shell call, or an
   *  autonomy run (its own container). */
  sandbox?: ApprovalSandbox | null;
  /** TD-5268: the child that is asking. null: the session's own agent. Additive; an older
   *  viewer reads the same thing in `summary`. */
  worker?: ApprovalWorker | null;
  /** TD-5423: the child's run and the call that started it, as on its relayed `tool_call`:
   *  a window puts the card with that run. */
  worker_id?: string | null;
  parent_call_id?: string | null;
}

/** approved / denied: Approve or Deny. always_allowed: Always allow saved a rule and let
 *  the call run. skip_all: the "skip all approvals" switch released it. stopped: Stop
 *  answered it, or the worker asking was stopped at it (TD-5423). timed_out:
 *  approval_timeout_seconds. */
export type ApprovalResult =
  | "approved"
  | "denied"
  | "always_allowed"
  | "skip_all"
  | "stopped"
  | "timed_out";

/** A parked approval has its answer, before the call runs (TD-5611).
 *
 *  Beside `question_answered` and `plan_reviewed`, which say it for theirs. Without it a
 *  window that didn't give the answer kept the card until the command had ended. */
export interface ApprovalAnswered extends DaemonEvent {
  type: "approval_answered";
  session_id: string;
  tool_call_id: string;
  outcome: ApprovalResult;
}

/** One choice on an `ask_user` question (TD-5121). */
export interface QuestionOption {
  label: string;
  description: string;
}

/** One `ask_user` question: 2-4 options, plus the person's own words. */
export interface Question {
  question: string;
  header: string;
  options: QuestionOption[];
  multi_select: boolean;
}

/** An `ask_user` call parked its turn on one to four questions (TD-5121).
 *
 *  The turn waits like an approval (the session is `awaiting_approval`) until
 *  `answer_question` answers or declines, Stop, cancel, or the approval timeout. The
 *  `tool_result` for the same `tool_call_id` clears the card. */
export interface QuestionRequest extends DaemonEvent {
  type: "question_request";
  session_id: string;
  tool_call_id: string;
  questions: Question[];
}

export type QuestionOutcomeKind = "answered" | "declined" | "stopped" | "timed_out" | "cancelled";

/** How a parked `ask_user` call ended, with the answers (TD-5121).
 *
 *  Logged before the call's `tool_result`; the audit database records the questions and
 *  this answer in `questions`. `answers` is empty unless `outcome` is `answered`. */
export interface QuestionAnswered extends DaemonEvent {
  type: "question_answered";
  session_id: string;
  tool_call_id: string;
  outcome: QuestionOutcomeKind;
  answers: QuestionAnswer[];
}

/** An `exit_plan_mode` call parked its turn on a plan (TD-5123).
 *
 *  The turn waits like an approval (the session is `awaiting_approval`) until `review_plan`
 *  approves or rejects it, Stop, cancel, or the approval timeout. The window and the phone
 *  show the plan with Approve, Edit and Reject; the call's `tool_result` clears the card. */
export interface PlanReview extends DaemonEvent {
  type: "plan_review";
  session_id: string;
  tool_call_id: string;
  plan: string;
}

export type PlanOutcomeKind = "approved" | "rejected" | "stopped" | "timed_out" | "cancelled";

/** How a parked plan review ended (TD-5123).
 *
 *  Logged before the call's `tool_result`. `plan` is the plan as approved (the person's
 *  edit when `edited`), empty otherwise; `feedback` is what the person said with their
 *  decision. */
export interface PlanReviewed extends DaemonEvent {
  type: "plan_reviewed";
  session_id: string;
  tool_call_id: string;
  outcome: PlanOutcomeKind;
  plan: string;
  edited: boolean;
  feedback: string;
}

/** The plan the person approved, pinned to the session (TD-5123).
 *
 *  The newest one is the pinned plan. The Plan pane shows it, and every compaction carries
 *  it into its summary. Logged again when the log window rotates the last one out, and on
 *  attach if it is missing.
 *
 *  `open`: whether the plan still has to be carried out. Logged as False once the agent has
 *  compared its work with the goal and found it met. null is from an older version, which
 *  kept no such mark, and counts as closed: its plan may have been finished long ago. */
export interface PlanPinned extends DaemonEvent {
  type: "plan_pinned";
  session_id: string;
  plan: string;
  /** The job still has this plan to carry out. Null or absent: an older version logged it,
   *  and it counts as closed. */
  open?: boolean | null;
}

/** A decision appended to the autonomy ledger. */
export interface DecisionLogged extends DaemonEvent {
  type: "decision_logged";
  session_id: string;
  decision_class: "A" | "B" | "C";
  what: string;
  why: string;
  /** The revertable commit SHA; `null` for an uncommitted Class B entry (Class A always
   *  names one — TD-704 AC 3). */
  commit?: string | null;
  /** TD-5423: a worker's decision, as on its `tool_call`. */
  worker_id?: string | null;
  parent_call_id?: string | null;
}

/** A one-time checkpoint degradation notice (TD-705).
 *
 *  Emitted at most once per code per session — e.g. the workspace is not a git repository,
 *  or has pre-existing uncommitted changes. */
export interface CheckpointNotice extends DaemonEvent {
  type: "checkpoint_notice";
  session_id: string;
  code: string;
  message: string;
}

/** A line of a chat's saved log could not be read; it stands in its place (ERR2B-05).
 *
 *  Written only on load, at the seq the unreadable line held, so a replay has no hole: a
 *  window read the hole as a lost frame and re-attached for ever. `kind` is the event's
 *  type when the line still names one (a newer build's event), else empty. Session-scoped,
 *  in the log. */
export interface EventUnreadable extends DaemonEvent {
  type: "event_unreadable";
  session_id: string;
  /** The event's type when the line still names one (a newer build's event), else "". */
  kind: string;
}

/** A chat goes on with what was left of its files (TD-5574).
 *
 *  Logged when the chat is first used after the loss, so the chat itself says from where on
 *  the model may know less, or the window show less, than was there. */
export interface ChatRecovered extends DaemonEvent {
  type: "chat_recovered";
  session_id: string;
  /** Which of the two was damaged or gone. */
  lost: "conversation" | "log";
  /** The damaged file's new name in the chat's folder; empty when it was gone. */
  kept_as: string;
  /** Some of the messages from before an edit may be missing: the log lost its beginning in
   *  an older version, and nobody can number what came before the edit. */
  gaps?: boolean;
}

/** A store file could not be read at start and was kept aside (ERR2B-04).
 *
 *  Sent to each of this computer's windows when it connects, for as long as the daemon
 *  runs. `store` says what the file held; `kept_as` is the damaged file's new name beside
 *  it, never written again, and empty for a chat list that was gone (TD-5568);
 *  `from_backup` the rows read back from the last good copy; `rebuilt` the chats rebuilt
 *  from their own folders. Only the chat list and the jobs have either; a small file
 *  (TD-5569) starts anew. */
export interface StoreRecovered extends DaemonEvent {
  type: "store_recovered";
  store:
    | "sessions"
    | "jobs"
    | "audit"
    | "stars"
    | "pins"
    | "trust"
    | "project_pins"
    | "queue"
    | "chat_files"
    | "grok"
    | "templates"
    | "phone_key"
    | "setting"
    | "phones"
    | "computers"
    | "conversation"
    | "earlier";
  kept_as: string;
  from_backup: number;
  rebuilt: number;
  /** ERR2B-06: the audit log could not be opened at all (a read-only data folder); this
   *  run's audit records are kept in memory only. */
  memory_only?: boolean;
}

/** An after-write review started running (TD-5158).
 *
 *  It runs after `turn_complete` and holds the loop until its `verify_result`; Stop ends it
 *  (TD-5151). The window offers Stop in that span. Not shown in the timeline. */
export interface VerifyStarted extends DaemonEvent {
  type: "verify_started";
  session_id: string;
}

/** Interactive validator review of a write turn (TD-4204).
 *
 *  Timeline activity, not a chat bubble. `pending` is ask-mode only: the validator has not
 *  run until the human confirms. */
export interface VerifyResult extends DaemonEvent {
  type: "verify_result";
  session_id: string;
  verdict: "pass" | "fail" | "error";
  summary: string;
  cost: number;
  pending?: boolean;
}

/** Why a provider read again what a chat had sent before (TD-5588). "model": another model
 *  went on with the chat; "level": the thinking level changed; "tools", "instructions": the
 *  tools or the system prompt; "summary": older steps were summed up; "picture", "result",
 *  "message": an older one changed; "pause": over five minutes since the last answer;
 *  "forgotten": nothing of that, the provider did not have it any more. */
export type FullReadReason =
  | "model"
  | "level"
  | "tools"
  | "instructions"
  | "summary"
  | "picture"
  | "result"
  | "message"
  | "pause"
  | "forgotten";

/** What a chat paid in full again for one reason (TD-5588). */
export interface FullRead {
  reason: FullReadReason;
  times: number;
  /** Tokens that had been sent before and were read anew, over all those times. */
  tokens: number;
  /** Dollars more than if the provider had remembered them, at the model's prices. 0 when
   *  it has none. */
  extra_cost: number;
}

/** Accrued cost for the session. */
export interface CostUpdate extends DaemonEvent {
  type: "cost_update";
  session_id: string;
  /** Spend on the current turn so far, across every provider call it has made — a turn
   *  using a tool emits several of these, each carrying the running total, and the last
   *  agrees with turn_complete.cost (TD-1806). */
  turn_cost: number;
  session_cost: number;
  total_cost: number;
  /** Decision-classifier worker calls (TD-703), tracked separately from main-loop cost. */
  classifier_cost: number;
  /** Per-tier session spend (TD-1006) — keys are tier names that spent. Powers the title
   *  bar's hover breakdown. Classifier calls go to classifier_cost, not here. */
  cost_by_tier: Record<string, number>;
  /** TD-5458: calls whose cost is unknown (a remote model with no prices whose host
   *  reported no cost), and those models. The costs above count them as 0, so the window
   *  says the figure is a floor, not the spend, and that a spend cap cannot see them. Older
   *  daemons omit it, meaning 0. */
  unpriced_calls?: number;
  /** The models those calls went to, sorted (TD-5458). */
  unpriced_models?: string[];
  /** Why the provider read again, at full price, what this chat had sent before (TD-5588):
   *  one line for each reason, the dearest first. Empty when it never happened or the
   *  provider says nothing of its memory. Older daemons omit it. */
  full_reads?: FullRead[];
}

/** What a chat may do without asking, as the person chose it (TD-5586). */
export interface ChatPermissionsChanged extends DaemonEvent {
  type: "chat_permissions";
  session_id: string;
  permissions: ChatPermissions;
}

/** One thing a chat with "Ask me once, at the end" held for the end (TD-5593).
 *
 *  `kind`: `call` is a tool call that would have asked, `import` a file from outside the
 *  project that its instructions name, `question` an `ask_user` call with its `questions`,
 *  `plan` a finished `plan`. `arguments`, `diff`, `sandbox` and `worker` are as on
 *  `approval_request`. `id` is the app's own and new each time, so that no answer is ever
 *  one to something else; `tool_call_id` names the call. `place`: the site or the window
 *  that a click or a key was meant for, and a yes counts for. `ahead`: the agent asks for a
 *  later step, which runs after a yes only when the steps before it are done. `parts`: the
 *  commands of a `shell` line that ask, when there are several; the answer is for all of
 *  them, `arguments` has them below each other, and `summary` names the first. */
export interface HeldAsk {
  id: string;
  tool_call_id?: string;
  place?: string;
  kind: "call" | "import" | "question" | "plan";
  tool_name: string;
  summary: string;
  reason: string;
  decision_class: "A" | "B" | "C";
  arguments: Record<string, unknown>;
  diff?: string | null;
  sandbox?: ApprovalSandbox | null;
  worker?: ApprovalWorker | null;
  questions: Question[];
  plan: string;
  ahead?: boolean;
  parts?: string[];
}

/** What the person is asked at the end, once (TD-5593). */
export interface AsksWaiting extends DaemonEvent {
  type: "asks_waiting";
  session_id: string;
  asks: HeldAsk[];
}

export type TierName = "brain" | "worker" | "validator";

/** TD-5435: what decided whether a tier takes images. "none": its server's list named the
 *  model and said nothing; "unlisted": its server was asked and its list does not name the
 *  model; "unreachable": asking failed; "unchecked": its server has not been asked yet. */
export type VisionSource =
  | "config"
  | "host"
  | "name"
  | "none"
  | "unlisted"
  | "unreachable"
  | "unchecked";

/** Active model tier and configured slugs (TD-1006, TD-1720).
 *
 *  Emitted when a session opens, when a `set_tier` override lands, and whenever the router
 *  changes tier between turns (lead-turns handoff, failure escalation). `tier` is what
 *  handles the next turn; `override` is the pinned override when the user picked one.
 *  `preset` and `hosts` are the identity the title bar paints; `hosts` is hostname:port
 *  from the URL the client will call, not a guess from the slug (TD-1718). `plan` is the
 *  brain lock (TD-4603). Additive — no PROTOCOL_VERSION bump. */
export interface TierState extends DaemonEvent {
  type: "tier_state";
  session_id: string;
  tier: TierName;
  override: TierName | null;
  /** tier name → configured model slug, "brain"/"worker"/"validator". */
  model_slugs: Record<string, string>;
  /** Preset this session opened with. Omitted by older daemons. */
  preset?: string;
  /** TD-5235: a switch asked for while a turn was running. It applies when that turn
   *  completes. null when nothing is waiting. Additive. */
  pending_preset?: string | null;
  /** tier name → hostname:port the provider client will call. Older daemons omit it. */
  hosts?: Record<string, string>;
  /** Plan mode (TD-4603): when true, every completion is brain until cleared. Default false
   *  so older fixtures and emitters stay valid. Older daemons omit it: treat as off. */
  plan?: boolean;
  /** Active tier accepts image attachments (TD-4705): its `vision` line, or, with none,
   *  what its model was found to take (TD-5435). Default false. Older daemons omit it:
   *  treat as off. */
  vision?: boolean;
  /** TD-5435: what decided `vision` (see `VisionSource`): the tier's own line (`config`),
   *  its server's model list (`host`), its name in `vision_models` (`name`), or nothing:
   *  the list named it without a word (`none`), does not name it (`unlisted`), could not be
   *  read (`unreachable`), or its server has not been asked yet (`unchecked`). The composer
   *  words its refusal by it, and leaves an unchecked one to the daemon, which asks.
   *  Additive. */
  vision_source?: VisionSource;
  /** Tiers this turn moved to a backup endpoint (TD-5120): tier name → 1-based position in
   *  its `fallbacks` list. `model_slugs` and `hosts` already name the backup for those
   *  tiers. Empty when every tier is on its own model; the next turn starts there again.
   *  Older daemons omit it: treat as none. */
  fallbacks?: Record<string, number>;
  /** Reasoning effort the session sends (the model picker). Additive. Older daemons omit
   *  it: treat as `medium`. */
  effort?: EffortLevel;
  /** Fast mode (TD-5176): on, offered by this preset, and one line of status ("Switching to
   *  fast, about 2 min", "Fast ended after 20 min idle"). Additive. Older daemons omit it:
   *  treat as off. */
  fast?: boolean;
  /** This model has a Fast mode. Omitted by older daemons — treat as no. */
  fast_available?: boolean;
  /** One line of Fast status ("Switching to fast", "Fast ended (idle 20 min)"). */
  fast_note?: string;
  /** Ultracode (TD-5195): the workflow switch, and whether this daemon has it (an older one
   *  omits both, so a newer window hides the row). Additive. Older daemons omit it: treat
   *  as off. */
  ultracode?: boolean;
  /** This daemon has the Ultracode switch. Omitted by older daemons — hide the row. */
  ultracode_available?: boolean;
}

/** One setting a workspace config loosens, for the trust card (TD-5113). */
export interface LoosenedSetting {
  key: string;
  value: string;
  default: string;
}

/** Whether the workspace's `.tst/config.yaml` is in force (TD-5113).
 *
 *  `pending`: it loosens something and the user has not decided on this hash; `declined`:
 *  they kept the defaults. Both run on packaged defaults. `trusted`: it applies. */
export interface ConfigTrust {
  state: "pending" | "trusted" | "declined";
  sha256: string;
  loosened: LoosenedSetting[];
  /** STATES1-08: the repository's `worktree.setup` command, which trusting runs at once in
   *  this chat's worktree and again in every new chat in the project. null: the file names
   *  none. */
  setup_command?: string | null;
}

/** One project file the folder trust card names (SECUX2-01).
 *
 *  `text` is the file as the agent would read it, up to a cap (`truncated` says the rest
 *  was left off), so the card shows what is being trusted rather than a path. `changed`
 *  marks a file trusted before whose content has changed since. Additive. */
export interface FolderTrustFile {
  kind: "instructions" | "rules" | "skills" | "workers" | "memory" | "commands";
  path: string;
  /** The file's text as the agent would read it, up to a cap (audit of 0.5.8). Additive:
   *  older daemons send paths only. */
  text?: string;
  truncated?: boolean;
  /** Trusted before, and new or changed since. */
  changed?: boolean;
  /** Hash of the file's bytes; sent back with Trust. Empty when the file is too long to
   *  show in full, and then Trust does not cover it. */
  sha256?: string;
}

/** One card file's own text, for this computer's window (TD-5401). */
export interface FolderTrustLocalFile {
  path: string;
  text: string;
  /** (start, end) in `text` of each value shown here that the log redactor would mask:
   *  marked "shown only on this computer". `end` is one past the last character. */
  marks?: number[][];
  /** The hash of the bytes this text was made from: the window shows it only when it
   *  matches the card's `sha256`, the bytes Trust covers. */
  sha256?: string;
}

/** Whether this project's own instructions load (SECUX2-01).
 *
 *  `pending`: there are files the person has not trusted (all of them, or only kinds new
 *  since they trusted the folder); `declined`: they chose not to load them. `files` is what
 *  the card asks about. */
export interface FolderTrust {
  folder: string;
  state: "pending" | "declined";
  files: FolderTrustFile[];
  /** Files past the card's limit, not listed and so not trusted by this card. */
  more?: number;
  /** Kinds already trusted here, which keep loading while new ones wait. */
  trusted_kinds?: string[];
}

/** One folder whose own instructions load, for Settings (SECUX2-01). */
export interface TrustedFolder {
  folder: string;
  kinds: string[];
}

/** Caps on what one message may carry (`.tst/config.yaml` `attachments`).
 *
 *  Also ridden out on `boundary_update` so the composer refuses against the workspace's
 *  real numbers rather than a hardcoded guess (§6: the UI never derives truth it wasn't
 *  given). */
export interface AttachmentLimits {
  max_file_bytes: number;
  max_total_bytes: number;
  max_count: number;
}

/** The workspace boundary, emitted when a session opens (TD-706).
 *
 *  The UI shows the wall (TD-1006); the daemon resolves it from `.tst/config.yaml` or
 *  defaults. */
export interface BoundaryUpdate extends DaemonEvent {
  type: "boundary_update";
  session_id: string;
  writable_paths: string[];
  allowed_commands: string[];
  network: string | string[];
  spend_usd: number | null;
  wall_clock_hours: number | null;
  max_iterations: number | null;
  /** Config file path, "defaults", or "defaults — invalid config (…)". A path may be
   *  followed by why its approval rules are not in force (TD-5506). */
  source: string;
  /** True when this workspace's file sets caps.spend_usd, or a charter supplies the cap.
   *  False means the built-in pause, which the title bar does not present as the user's
   *  budget. Omitted by older daemons. */
  spend_configured?: boolean;
  /** Attachment caps (TD-1709), so the composer refuses oversize files against this
   *  workspace's real numbers instead of a hardcoded guess. Additive with a default: a
   *  client that ignores it behaves as it did. An older daemon does not send it. */
  attachments?: AttachmentLimits;
  /** TD-5113: set when the workspace config loosens anything, so the window can ask before
   *  it applies. null when there is nothing to ask. Older daemons omit it. */
  config_trust?: ConfigTrust | null;
  /** SECUX2-01: set while the project has instructions, rules, skills or workers that do
   *  not load because the folder is not trusted for them. */
  folder_trust?: FolderTrust | null;
}

/** One thing a finished turn leaves for the person to look at (TD-5521).
 *
 *  `blocked` and `open` are items of the task list, `check` a check that still fails, and
 *  `goal` the goal the agent never wrote (TD-5524): each of the four makes it `needs_you`.
 *  `unsettled` alone makes it `unchecked`: a check that has not passed on the work as it
 *  is, because it failed and only another one passed after it, or gave no result (a pipe
 *  hid its exit code, or it was stopped). Once the review rounds are used up, a test,
 *  build, lint or type check that failed makes it `needs_you` by itself. `left` makes it
 *  `unchecked` at best: a step that is open only because a later list of the agent's left
 *  it out, or one from before the message that the message seems to name, when the agent
 *  has neither done it nor said that the goal is met, or the approved plan with no step on
 *  the list, or a file that a change which came back unrun was to write, when the turn made
 *  none. So does `unclear`: the job ended without a clear answer to whether its goal is
 *  met, and `text` is what the reply named as not done, or `reason` why no answer came.
 *  `short` is a step that stayed done though by the agent's own answer it fell short.
 *  `dropped` is a step the agent took off the job in this turn. Neither changes the ending
 *  by being named. `ask` is what the chat held for the end (`asks_waiting`): the first of
 *  it, and how many more. It makes any turn `needs_you` that did not fail and was not
 *  stopped. `changed` names the files that changed after the last check that passed, when
 *  nothing else says why the job is `unchecked`. `unclear` and the approved plan may also
 *  come with a turn that has none. `reason` is the item's note, or what it asks the person
 *  for or waits for (TD-5607), or how the check or the step fell short. */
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
    | "dropped"
    | "ask";
  text: string;
  reason?: string | null;
}

/** What the card at the end of a turn says in its title (TD-5607): "Needs you", "Not
 *  finished", "Waiting", "Done, not checked" and "Done". */
export type CardState = "needs_you" | "not_finished" | "waiting" | "unchecked" | "done";

/** The card that ends a turn, made by the engine alone (TD-5607).
 *
 *  Every place that tells the person how a turn ended shows this, and none has words of its
 *  own: `state` is the title and `line` the one plain sentence below it, null when the
 *  title says all. `needs_you` asks them something and `waiting` says what comes without
 *  them, both in the agent's words. `more` counts what else is asked of them. `wakes`: the
 *  app goes on by itself once that has come (TD-5602), and rings then, not now. A `waiting`
 *  without it has a button for them to say that it has. */
export interface TurnCard {
  state: CardState;
  line: string | null;
  /** How many more things there are of the kind ("2 more things"). */
  more: number;
  wakes?: boolean;
}

/** What went wrong at the model's provider, for the window's card (TD-5530).
 *
 *  `detail` is the sentence for it and `raw` the provider's own reply, cut short, when it
 *  had one. `credential` is the stored key the call uses, empty when it sends none, so the
 *  window can take a new one. The model never reads any of this.
 *
 *  `credential` and `host` are empty for a chat on another computer. */
export interface TurnFailure {
  detail: string;
  raw: string;
  model: string;
  host: string;
  credential: string;
}

/** How a job ended (TD-5521). `checked`: its last check passed and ran after the last edit.
 *  `unchecked`: nothing says so. `needs_you`: something is left for the person, listed in
 *  `needs`. */
export type TurnOutcome = "checked" | "unchecked" | "needs_you";

/** Summary of a completed turn.
 *
 *  `tokens`, `cost` and `duration` cover the whole turn — every provider call it made, tool
 *  round-trips included — not just the call that produced the final response (TD-1806).
 *
 *  `failed` marks a turn that ended on a provider/keychain error rather than a model
 *  response; `error_code` carries the typed cause (e.g. `auth_failed`, `rate_limited`,
 *  `missing_api_key`) so clients can show tailored copy (TD-1008). A reply with no answer
 *  fails the turn too: `output_cap_thinking` when it spent the whole output cap thinking,
 *  after one retry with a larger cap where there was room (TD-5233), and `empty_completion`
 *  when it ended without writing anything and did not stop at the cap.
 *
 *  `outcome` says how a job ended (TD-5521), and `needs` what it leaves for the person:
 *  what `needs_you` waits for, or the failed checks that make it `unchecked`. `before` is
 *  what an earlier job left and what says nothing of this one: checks, steps, an approved
 *  plan, an end that was not clear. A check and a step are named there once. None of it
 *  changes the outcome, and it may come with a turn that has none. `outcome` is `null` for
 *  a turn that was no job (a question answered), one that failed on an error or was
 *  stopped, plan mode and older daemons; charter runs and Grok turns that change files send
 *  outcomes and cards too (TD-5604).
 *
 *  `card` is the title and the sentence the person is shown for all of that (TD-5607),
 *  `null` when there is nothing to say.
 *
 *  `not_loaded` names the project files the turn started without, because the folder's
 *  trust card was unanswered or declined (TD-5529): "AGENTS.md and 2 more". `null` when it
 *  had them all.
 *
 *  `not_run` says what the turn left unrun because no goal was written (TD-5524): "Not run:
 *  npm run deploy". `null` when nothing was left so.
 *
 *  `failure` says more about a call to a model that failed (TD-5530). Before it existed the
 *  same sentence was logged as an `assistant_delta` starting "I encountered an error: ".
 *
 *  `result` is what a person opens to see what the job made (TD-5601): paths as on
 *  `todo_loop`, the first one first. `changed` names the files this chat's calls changed
 *  since the message, commands included, the first fifty; `changed_count` counts them all,
 *  and is `null` when nobody can tell: the undo is off, or a look at the folder takes too
 *  long. `turn_id` is the message's, for `show_turn_changes`. All four come only with a
 *  card. */
export interface TurnComplete extends DaemonEvent {
  type: "turn_complete";
  session_id: string;
  tokens: number;
  cost: number;
  tier: "brain" | "worker" | "validator";
  duration: number;
  /** TD-1008: a failed turn (provider/keychain error) is machine-visible so notifications
   *  can key tailored copy off the typed cause. */
  failed: boolean;
  error_code: string | null;
  /** Null for a turn that was no job, and absent from an older daemon. */
  outcome?: TurnOutcome | null;
  needs?: TurnNeed[];
  /** What an earlier job left and what says nothing of this one: checks, steps, a plan, an
   *  unclear end. It may come with a turn that has no outcome. */
  before?: TurnNeed[];
  /** What the person is shown of the ending (TD-5607). Null for a turn without a card, and
   *  absent from an older engine. */
  card?: TurnCard | null;
  /** The project files this turn started without (TD-5529): "AGENTS.md and 2 more". */
  not_loaded?: string | null;
  /** What never ran because no goal was written (TD-5524): "Not run: npm run deploy". */
  not_run?: string | null;
  /** TD-5530: what went wrong, when a model call failed. Absent on any other end, and from
   *  a daemon before it, which wrote the sentence as a reply. */
  failure?: TurnFailure | null;
  /** How many things the chat held for the end and the person has yet to answer (TD-5593);
   *  the newest `asks_waiting` has them. 0 from a daemon before it. */
  asks_waiting?: number;
  /** The files that hold the job's result, the one to open first at the front (TD-5601). */
  result?: string[];
  /** The files the turn changed, by path: the first fifty of `changed_count`. */
  changed?: ChangedFile[];
  /** Null when nobody can tell how many, and from an older daemon. */
  changed_count?: number | null;
  /** The message that this ends, on a turn with a `result` or a `changed_count`. */
  turn_id?: string | null;
  /** The undo's point at the end of the turn; for the daemon alone. */
  undo_point?: number | null;
}

/** The failed last turn runs again (TD-5530, `retry_turn`).
 *
 *  It starts a turn as `user_turn` does, without a new message: `turn_id` is the
 *  `user_turn` it runs again. A `turn_complete` ends it. */
export interface TurnRetried extends DaemonEvent {
  type: "turn_retried";
  session_id: string;
  turn_id: string;
}

/** An open turn goes on after TST Desk was restarted (TD-5587).
 *
 *  `turn_id` is the `user_turn` it goes on with. Nothing ended: the turn's own
 *  `turn_complete` is still to come. */
export interface TurnResumed extends DaemonEvent {
  type: "turn_resumed";
  session_id: string;
  turn_id: string;
}

/** A turn that waits for its model server and goes on by itself.
 *
 *  `failure` is the server's last failure in a sentence. `since` is when the wait began,
 *  `next_try` when the server is asked again, and `tries` how often it failed the turn, or
 *  a helper the turn waits for, since it last gave a whole reply. 1 comes once per outage:
 *  that one is the alert. */
export interface ProviderWait {
  /** The server's last failure, in a sentence. */
  failure: string;
  /** When the wait began (ISO 8601). */
  since: string;
  /** When the server is asked again (ISO 8601). */
  next_try: string;
  /** How often it failed the turn, or a helper it waits for, since it last gave a whole
   *  reply. 1 comes once per outage: that one is the alert. */
  tries: number;
}

/** A call to the model failed and is tried again after a wait (TD-5530).
 *
 *  `attempt` is the try that comes next, 2 for the first repeat, and `of` how many there
 *  are in all (`provider_retry.max_retries` plus the first). `code` is the failure's error
 *  code.
 *
 *  `waiting` is set once those tries are spent and the turn waits for the server: `attempt`
 *  and `of` are then both the number of the next try. Additive: null is the short wait
 *  inside one call, and an older engine. */
export interface ProviderRetry extends DaemonEvent {
  type: "provider_retry";
  session_id: string;
  attempt: number;
  of: number;
  code: string;
  /** Those tries are spent and the turn waits for the server; `attempt` and `of` are then
   *  both the number of the next try. Null/absent: the short wait inside one call, and an
   *  older engine. */
  waiting?: ProviderWait | null;
}

/** Emitted when older conversation turns are compacted to stay inside the tier's context
 *  window (TD-405). Never silent: the timeline shows exactly what compaction did.
 *
 *  `trigger: "inflight_trim"` (TD-5150) is not compaction: the loop shortened the middles
 *  of this turn's tool results (TD-5010) and no message left the conversation.
 *  `dropped_messages` then counts the tool results trimmed, and `kept_messages` is every
 *  message. The window shows it as a quieter "Trimmed tool output" row.
 *
 *  `trigger: "clear_stale"` (TD-5115) is not compaction either: tool results from earlier
 *  turns were replaced with a one-line placeholder before any turn had to be compacted.
 *  `dropped_messages` counts the results cleared and `kept_messages` is every message. The
 *  window shows it as the same quiet row, "Cleared earlier tool results". `trigger:
 *  "size_refusal"` (TD-5456): the model's host refused the request as too big, so the loop
 *  shrank it before sending it again. `dropped_messages` counts the images removed and
 *  `images_shrunk` those made smaller (TD-5556; both 0 when only the window was lowered),
 *  `kept_messages` is every message, and the tokens are the text estimate before and after.
 *  `trigger: "fold"` (TD-5460): a long turn passed its fold point, so its older steps
 *  became one note with the task list and the latest steps stayed word for word.
 *  `dropped_messages` counts the messages folded away and `kept_messages` is every message
 *  left. */
export interface ContextCompacted extends DaemonEvent {
  type: "context_compacted";
  session_id: string;
  dropped_messages: number;
  kept_messages: number;
  tokens_before: number;
  tokens_after: number;
  /** What asked for it (TD-5109): the budget (`auto`), `/compact` or the gauge (`manual`),
   *  or "Summarize from here" (`from_here`). Older daemons omit it, meaning `auto`.
   *  `inflight_trim` is not compaction: the loop trimmed this turn's tool results, no
   *  message left, and `dropped_messages` counts the results trimmed (TD-5150).
   *  `clear_stale` is not compaction either: tool results from earlier turns became
   *  one-line placeholders, no message left, and `dropped_messages` counts the results
   *  cleared (TD-5115). `size_refusal`: the model's host refused the request as too big, so
   *  the loop shrank it and sent it again; `dropped_messages` counts the images removed and
   *  `images_shrunk` those made smaller, both 0 when only the window was lowered (TD-5456,
   *  TD-5556). `fold`: a long turn passed its fold point, so its older steps became one
   *  note with the task list; `dropped_messages` counts the messages folded away (TD-5460). */
  trigger?:
    | "auto"
    | "manual"
    | "from_here"
    | "inflight_trim"
    | "clear_stale"
    | "size_refusal"
    | "fold";
  guidance?: string | null;
  /** Why no new summary was written (TD-5519): the summary model failed, so the last good
   *  summary stayed whole and the newest folded messages went under it, shortened. null
   *  when the summary was written, or when the person chose the plain extract. An older
   *  daemon leaves it out. */
  fallback?: string | null;
  /** Images made smaller and still sent (TD-5556), with `size_refusal`. An older daemon
   *  leaves it out. */
  images_shrunk?: number;
}

/** The prompt the next model call sends, against the tier's window (TD-5109). `used_tokens`
 *  is the daemon's calibrated estimate (TD-5013), tool definitions included. `compact_at`
 *  is where compaction triggers. `tier` is the role (brain, worker, validator), as
 *  `TierState` names it. Sent before each model call and after a compaction. */
export interface ContextUsage extends DaemonEvent {
  type: "context_usage";
  session_id: string;
  tier: string;
  used_tokens: number;
  context_window: number;
  compact_at: number;
  /** The model the figures are for (TD-5120, additive). On a backup endpoint the window and
   *  the estimate are the backup's, and `fallback` is its 1-based position in the tier's
   *  list; 0 is the tier's own model. `null` from an older daemon. */
  model?: string | null;
  /** 1-based position of the backup endpoint in use, 0 (or absent) for the tier's own model
   *  (TD-5120). */
  fallback?: number;
}

/** A task list item's state (TD-5122). `blocked`: the model can't do it, and `note` says
 *  why (TD-5459). `dropped`: the job goes without it, and `note` says why. */
export type TaskStatus = "pending" | "in_progress" | "done" | "blocked" | "dropped";

/** One item on the native loop's task list (TD-5122).
 *
 *  `check` names the real check for the item (TD-5459): the tests, the launch, the
 *  screenshots or the run that shows it works. `note` says what was done or found; for a
 *  `blocked` or `dropped` item it is the reason. Both are `null` from a model or an older
 *  daemon that sent neither. `by_app` marks an item the app added from the comparison with
 *  the goal, and `kept_open` one that the app opened again after the model had ticked it
 *  off, or kept when a later list left it out; both until the model sends the item in a
 *  list of its own. Of a `blocked` item `ask` says what the person must decide, give or do,
 *  and `waits_for` what else it waits for, each as a sentence to them (TD-5607). */
export interface TaskListItem {
  content: string;
  status: TaskStatus;
  /** The real check for the item (TD-5459). Absent or null from an older daemon. */
  check?: string | null;
  /** What was done or found; the reason for a blocked (TD-5459) or a dropped item. */
  note?: string | null;
  /** The app added the item, not the model. Absent from an older daemon. */
  by_app?: boolean;
  /** The app opened the item again after the model had ticked it off, or kept it when a
   *  later list left it out. Absent from an older daemon. */
  kept_open?: boolean;
  /** What the person must decide, give or do for a blocked item (TD-5607), as a sentence to
   *  them. Absent or null from an older daemon. */
  ask?: string | null;
  /** What else a blocked item waits for, as a sentence to the person. Absent or null from
   *  an older daemon. */
  waits_for?: string | null;
}

/** The goal the model wrote for its work (TD-5466), heading its task list.
 *
 *  `request` is the user's request in the model's words, `quality` what top quality means
 *  for this task, and `check` how it will be checked. When the model writes none, `request`
 *  is the user's own words (TD-5524). */
export interface WorkGoal {
  /** The user's request, in the agent's words, or in the user's own when the app wrote it
   *  (TD-5524). */
  request: string;
  /** What top quality means for this task. */
  quality: string;
  /** How the work will be checked. */
  check: string;
}

/** A rule that holds no longer (TD-5597), so that an older message does not make one of it
 *  again.
 *
 *  `now` is how the user worded it anew in the Plan pane, and null when it was taken back.
 *  `by_agent`: the agent lifted it, on the user's word in the chat. */
export interface LiftedRule {
  text: string;
  /** The number of the chat's last event before that: words written later count. */
  at?: number;
  now?: string | null;
  by_agent?: boolean;
}

/** The session's whole task list, after a `task_list` call (TD-5122).
 *
 *  The native loop's counterpart of `grok_plan`. Each event carries the full list, so the
 *  newest one is the truth; an empty list clears it. `goal` is the goal that heads it
 *  (TD-5466), `null` before one is written and from an older daemon. One the app wrote
 *  (TD-5524) can come with an empty list. `rules` stand beside both: they hold for the
 *  chat, not for one job (TD-5597). */
export interface TaskList extends DaemonEvent {
  type: "task_list";
  session_id: string;
  items: TaskListItem[];
  /** TD-5466. Absent or null before a goal is written, and from an older daemon. */
  goal?: WorkGoal | null;
  /** TD-5597: what the user said once and holds for the whole chat, in their words. Absent
   *  or null when there is none, and from an older daemon. */
  rules?: string[] | null;
  /** Those that hold no longer. Absent or null when there are none. */
  lifted?: LiftedRule[] | null;
}

/** What the todo loop did (TD-5459): asked for a list, sent the model back to an open item,
 *  started or finished a review round, asked the setup's stronger model about a stuck job,
 *  or paused (no longer, TD-5580). `older_asked`: it asked whether the message wants the
 *  work still open from before. `compared`: the end of a turn without a list is compared
 *  with the request. `promise_asked`: it asked about words that stood for work: a promise,
 *  or a call that never ran. The chat shows none of the three, nor the line that answers
 *  them (app-ask.ts). */
export type TodoLoopKind =
  | "list_asked"
  | "sent_back"
  | "review_started"
  | "review_clean"
  | "review_failed"
  | "review_unchecked"
  | "review_limit"
  | "older_asked"
  | "compared"
  | "promise_asked"
  | "advice_asked"
  | "advice_given"
  | "advice_failed"
  | "paused"
  | "goal_set"
  | "goal_changed";

/** The todo loop acted on the model's task list (TD-5459).
 *
 *  `list_asked`: work began with no list, so the model was asked for one. `sent_back`: the
 *  model ended the turn with items open and was sent back to `next_item`, or it was asked
 *  by name about those that the app keeps open, or that were blocked before the user wrote.
 *  `review_started`: every item was done or blocked, so review round `round` began.
 *  `review_clean`: that round changed nothing and its last check passed, so the turn ends.
 *  `review_failed` (TD-5520): it changed nothing and `check` failed, with nothing passed
 *  after it. `review_unchecked`: no check gave a clear result in it, or `check` has not
 *  passed, though another did. Each end names the items left `blocked_items`.
 *  `review_limit` (TD-5485): round `round` was the last `loop.review_rounds` allows, so the
 *  turn ends although it changed the work, or although `open_items` are left and the model
 *  stopped twice (TD-5521). `paused`, only in chats from before TD-5580: the model ended
 *  twice in a row with items open and nothing done in between, and the turn waited for the
 *  user. `older_asked`: the turn only answered, and the model was asked whether the message
 *  wants the `open_items` still open from before it, or the approved plan; a client shows
 *  neither that nor the "Not asked for" that answers it, which an `assistant_retract`
 *  withdraws. `compared`: the turn worked without a list of its own, so no review round
 *  comes, and its end is compared with the request by one question; no client shows a row
 *  for it. `promise_asked`: the turn had words for work, and the model was asked about
 *  that. It changed nothing and only said what comes next, or a call of it had come back
 *  unrun for want of a goal; no client shows a row for that either. `advice_asked`: the
 *  last review round comes and the job is still not right (a check fails, an item is
 *  blocked, something is missing for the second time), the model gives up earlier while a
 *  check fails, or it ended twice with items open, so the app asked the stronger `model`,
 *  once a turn; `advice_given` holds its `advice`, which goes to the working model with the
 *  next round or the open item, and `advice_failed` says it gave none. `goal_set` and
 *  `goal_changed` (TD-5466): the model wrote its goal, or changed it, and `goal` is the new
 *  one, so a goal never drifts out of the user's sight. `by_app` (TD-5524, additive) on a
 *  `goal_set`: the model wrote none, so the app did, from the user's own message.
 *
 *  `round_limit` (TD-5522) is how many review rounds this turn may run, so a window can say
 *  "round 1 of up to 5"; 0 when nothing counts them. `about`, on `older_asked`, marks the
 *  work that question named: the same is not asked about twice. `asks_goal` (additive): a
 *  note of this turn asked for the line that says how the goal stands, so from here on that
 *  line is for the app.
 *
 *  `result` (TD-5601, additive), only on the first `review_started`, which is round 2 when
 *  round 1 went after what was missing (`sent_back`): the files that hold the job's first
 *  version, so a person can open it while it is still being checked. A job says so once,
 *  also when a later message or a restart goes on with it: whoever sends an alert for it
 *  needs no memory of its own. */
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
  /** On `goal_set`: the agent wrote no goal, so the app wrote it from the user's own
   *  message (TD-5524). */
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
  /** On the first `review_started`, once a job: the files of its first version, as the
   *  project has them (TD-5601). Empty when there is none, and from an older daemon. */
  result?: string[];
}

export type GoalAnswer = "closer" | "not_closer" | "not_sure" | "needs_user" | "unanswered";

/** The model answered whether its work brought the project closer to its goal (TD-5466).
 *
 *  `scope`: `step` after a step that changed the work, `item` after it marked an item done,
 *  `goal` for the whole work before the turn ends: `closer` says that the goal is met,
 *  `not_closer` that `reason` is missing and on the list now, `needs_user` that `reason`
 *  cannot be done without the user, and `not_sure` that the reply called the goal met and
 *  named `reason` as not done. `answer` is `closer` (for an item: it does its own part of
 *  the goal), `not_closer`, `not_sure`, or `unanswered` when the model did not answer after
 *  being asked again. `reason` is the model's why. `left`, for a goal: what the chat's jobs
 *  have left missing without a clear end, "" when none said what, null when nothing is. An
 *  item that is not `closer` is reopened, unless `kept`: no change was seen since it was
 *  last reopened, so it stays done and the comparison with the goal settles it. A
 *  `not_closer` step is undone from the chat's undo (TD-5478, TD-5585), unless `kept` (the
 *  model said why it stays): `undone` lists the files put back, and `undo_note` says why
 *  nothing was undone, or what was not. A `not_sure` step waits for its check, unless
 *  `kept`: no change was seen since the last not sure, so it is left as it is. An item that
 *  falls short is reopened; `kept`, it stays done, since nothing changed after it was
 *  reopened last (TD-5521). `waits`, with `needs_user`: `reason` comes without the user. */
export interface GoalCheck extends DaemonEvent {
  type: "goal_check";
  session_id: string;
  scope: "step" | "item" | "goal";
  answer: GoalAnswer;
  reason: string | null;
  item: string | null;
  /** On a goal: what the chat's jobs left missing without a clear end. Absent from an older
   *  daemon. */
  left?: string | null;
  /** With `needs_user`: `reason` is not theirs to give, it comes by itself (TD-5607).
   *  Absent from an older engine. */
  waits?: boolean;
  kept: boolean;
  undone: string[];
  undo_note: string | null;
}

/** A background shell job's state (TD-5137). `lost`: the daemon restarted while it ran. */
export type ShellJobStatus = "running" | "exited" | "stopped" | "lost";

/** One background shell job, as the window lists it (TD-5137).
 *
 *  `status` is `running`, `exited` (the command finished by itself; `exit_code` says how),
 *  `stopped` (`shell_stop`, or the session ended and the daemon killed it) or `lost` (the
 *  daemon restarted while it ran, so nothing reads it any more). `started_at` and
 *  `ended_at` are Unix seconds. */
export interface ShellJobInfo {
  job_id: string;
  command: string;
  status: ShellJobStatus;
  exit_code: number | null;
  /** Unix seconds. */
  started_at: number;
  ended_at: number | null;
  /** Additive (TD-5602): the turn is over, and the chat goes on once this ends. */
  awaited?: boolean;
}

/** The session's background shell jobs, after any of them changed (TD-5137).
 *
 *  Each event carries the whole list, so the newest one is the truth. The daemon owns the
 *  jobs; the window only lists them. */
export interface ShellJobs extends DaemonEvent {
  type: "shell_jobs";
  session_id: string;
  jobs: ShellJobInfo[];
}

/** What a turn waits for (TD-5602): a background command, a file, a time, or the first of
 *  them. */
export interface TurnWaitsFor {
  /** The background command, as `shell_jobs` lists it; null without one. */
  job_id: string | null;
  command: string | null;
  /** The file's path in the project, or the whole one outside of it; null without one. */
  file: string | null;
  /** Unix seconds; null without a time. */
  until: number | null;
  /** What the agent says it waits for. */
  why: string;
}

/** What woke the agent. `stop`: the turn was stopped while it waited. */
export type TurnWokenBy = "job" | "file" | "time" | "message" | "go_on" | "stop";

/** The running turn waits for something, or something woke the agent (TD-5602). */
export interface TurnWait extends DaemonEvent {
  type: "turn_wait";
  session_id: string;
  waiting: TurnWaitsFor | null;
  woken_by: TurnWokenBy | null;
}

export type WorkerState =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "done"
  | "failed"
  | "stopped"
  | "interrupted";

/** One background `delegate` worker, as the window lists it (TD-5299).
 *
 *  A worker belongs to the turn that started it: the turn does not end while one is alive.
 *  `interrupted` is set only when a daemon restart ended it. `started_at` and `ended_at`
 *  are Unix seconds. */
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

/** The session's background workers, after any of them changed (TD-5299).
 *
 *  Each event carries the whole list, so the newest one is the truth. */
export interface WorkerJobs extends DaemonEvent {
  type: "worker_jobs";
  session_id: string;
  workers: WorkerJobInfo[];
}

/** A background worker settled: its summary and its steps, for the window.
 *
 *  The parent model is given the summary as a note; the steps never reach it, as with a
 *  foreground `delegate` (TD-5299). */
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

export type WorktreeSetup = "none" | "running" | "ok" | "failed" | "skipped";

/** The git worktree a session works in (TD-5126).
 *
 *  `main_dirty` counts the main checkout's uncommitted paths when the worktree was made:
 *  the worktree does not have them. `setup` is the state of the workspace's
 *  `worktree.setup` command; `setup_note` carries its output's tail or why it was skipped. */
export interface SessionWorktreeInfo {
  branch: string;
  /** Where the agent works: the worktree's copy of the folder. */
  path: string;
  /** Uncommitted paths the main checkout had when the worktree was made. */
  main_dirty: number;
  setup: WorktreeSetup;
  setup_note: string;
}

/** A session's worktree changed (TD-5126): made, set up, or closed.
 *
 *  `worktree` is the state now; null means the session works in the folder it was opened
 *  on. `note` says what happened in a sentence: the setup's result, a merge, or why no
 *  worktree could be made. */
export interface WorktreeState extends DaemonEvent {
  type: "worktree_state";
  session_id: string;
  worktree: SessionWorktreeInfo | null;
  note: string;
}

/** One item of a done-check, after it ran (TD-5124). */
export interface StopCheckItem {
  /** The check as configured (`$ ...` or a statement), or the goal. */
  item: string;
  source: "workspace" | "goal";
  via: "shell" | "worker";
  passed: boolean;
  /** False when the check could not be judged: the person declined the command, a policy
   *  refused it, or the worker gave no verdict. */
  decided?: boolean;
  /** The command output's start and tail, or the worker's reply; capped. */
  detail?: string;
}

export type StopCheckOutcome = "passed" | "retry" | "failed" | "unchecked";

/** The done-check ran because the model ended an interactive turn (TD-5124).
 *
 *  `outcome`: `passed` (the turn ends), `retry` (the failure went back to the model as a
 *  user message and the turn goes on), `failed` (still failing after `max_retries` tries,
 *  so the turn ends with `turn_complete.error_code` `stop_check_failed`) or `unchecked` (no
 *  item failed but one could not be judged, so the turn ends and nothing went back; a
 *  failed item outranks it). `attempt` counts the checks run this turn, from 1. The window
 *  shows it on the assistant's reply. */
export interface StopCheck extends DaemonEvent {
  type: "stop_check";
  session_id: string;
  outcome: StopCheckOutcome;
  attempt: number;
  max_retries: number;
  items: StopCheckItem[];
}

export type HookEventName = "session_start" | "user_prompt" | "before_tool" | "after_tool" | "stop";

export type HookResult = "ok" | "context" | "block" | "ask" | "error" | "timeout";

/** One hook ran (TD-5134). Each run also lands in the audit DB.
 *
 *  `result`: `ok` (nothing to say), `context` (text added for the model), `block` (exit 2
 *  or `{"decision": "block"}`: the prompt, the tool call, or the stop was refused with
 *  `reason`), `ask` (`before_tool` only: a call that would have run must be approved),
 *  `error` (another exit code, unreadable output, or it would not start) or `timeout`
 *  (killed after `timeout_seconds`). An error or a timeout changes nothing: hooks only ever
 *  tighten. `hook_id` is `<source>:<event>:<index>`. `output` is the start of what the
 *  command printed. */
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

/** One active hook on the inspector, with its last run in this session. */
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

/** Response to `get_hooks`: the session's active hooks (TD-5134).
 *
 *  `workspace_state` is the workspace config's trust state (`none`, `pending`, `trusted`,
 *  `declined`); a workspace's hooks are listed only while its config applies.
 *  `workspace_error` says why a workspace `hooks` block was set aside. */
export interface HooksState extends DaemonEvent {
  type: "hooks_state";
  session_id: string;
  hooks: HookInfo[];
  workspace_state?: string;
  workspace_error?: string | null;
}

/** The session's goal after `/goal` changed it, or a done-check met it (TD-5124).
 *
 *  `goal` is `null` once cleared. `change` says why: `set` by `/goal <statement>`,
 *  `cleared` by `/goal clear`, `met` when a done-check passed with the goal in it. The
 *  newest one is the goal; a restart restores it from the log. */
export interface SessionGoal extends DaemonEvent {
  type: "session_goal";
  session_id: string;
  goal: string | null;
  change: "set" | "cleared" | "met";
}

/** Emitted when steering files are re-resolved after a detected change.
 *
 *  Two token figures, because they answer different questions and one cannot stand in for
 *  the other: `prefix_tokens` is the size of the whole cache prefix (base prompt +
 *  workspace root + steering), which is what the provider re-bills when the hash moves,
 *  while `steering_tokens` is the size of the steering block alone — what the user's own
 *  files cost. Reporting only the prefix figure under a "steering reloaded" heading
 *  overstates steering by the fixed cost of the machinery around it (TD-1810 block [1b] and
 *  the base prompt). */
export interface SteeringReloaded extends DaemonEvent {
  type: "steering_reloaded";
  session_id: string;
  prefix_hash: string;
  /** The whole cache prefix (base prompt + workspace root + steering), which is what gets
   *  re-billed when the hash moves — not the cost of the user's steering files. That is
   *  steering_tokens (TD-1810). */
  prefix_tokens: number;
  steering_tokens: number;
  source_count: number;
}

/** A path-scoped rule entered the prompt because the session touched a matching file
 *  (TD-503).
 *
 *  Emitted once per rule per session, at the first assembly where the rule's `appliesTo`
 *  globs match a touched path. The timeline shows the injection so context changes are
 *  never silent. */
export interface RuleActivated extends DaemonEvent {
  type: "rule_activated";
  session_id: string;
  rule_path: string;
}

/** One file in a `steering_written` event. */
export interface SteeringFileWritten {
  /** Relative to `workspace_path`. */
  path: string;
  kind: "skill" | "worker" | "memory" | "command";
  /** Made now; False for one that was changed. */
  new?: boolean;
}

/** The agent wrote files that steer later chats in this project (TD-5579). */
export interface SteeringWritten extends DaemonEvent {
  type: "steering_written";
  session_id: string;
  /** The folder the files are in: the chat's, which may be a worktree. */
  workspace_path: string;
  files: SteeringFileWritten[];
  more?: number;
}

/** A tier's endpoint failed and the turn moved to a backup (TD-5120).
 *
 *  Sent once the retry budget for `from_model` on `from_host` is spent and the failure is
 *  one a backup can help with (`reason` is its error code: a refused connection, a 5xx, a
 *  rate limit, a timeout or a stalled stream). An account with nothing left to pay with is
 *  not asked again: the turn moves at once, and `reason` is `insufficient_credits` or
 *  `quota_exhausted`. The same request goes to `to_model` on `to_host`, which is `fallback`
 *  (1-based) in the tier's `fallbacks` list. Hosts are hostname:port, as on `TierState`.
 *  Text the failed call had shown was withdrawn first with an `assistant_retract`. Every
 *  later call in the turn stays on the backup; the next turn starts on the tier's own
 *  model. */
export interface ModelFallback extends DaemonEvent {
  type: "model_fallback";
  session_id: string;
  tier: TierName;
  from_model: string;
  from_host: string;
  to_model: string;
  to_host: string;
  fallback: number;
  reason: string;
}

/** Emitted when a session's active tier is overridden via `set_tier`.
 *
 *  The timeline shows this as an explicit entry so a manual routing change is visible
 *  alongside the automatic tier decisions (TD-1005). `previous` records the tier before the
 *  override so the entry reads as a transition. */
export interface TierSwitched extends DaemonEvent {
  type: "tier_switched";
  session_id: string;
  tier: "brain" | "worker" | "validator";
  previous?: "brain" | "worker" | "validator" | null;
}

/** One resolved `@path` import, flattened with its nesting depth.
 *
 *  `depth` 1 is a direct import of the source carrying it; deeper values nest under the
 *  preceding entry one level up (TD-1201 renders the tree from this). `issue` is set when
 *  resolution failed (missing file, cycle, depth exceeded) so the panel can flag it in
 *  place. */
export interface ImportedFile {
  path: string;
  depth: number;
  issue?: string | null;
}

/** One resolved steering source in the instruction stack. */
export interface InstructionStackEntry {
  path: string;
  precedence: string;
  active: boolean;
  tokens: number;
  token_method: string;
  warnings: string[];
  subtree?: string | null;
  is_fallback: boolean;
  /** Path of the `CLAUDE.md` this source shadows (it is an AGENTS.md at the same location),
   *  when applicable (TD-1201). */
  shadowed_path?: string | null;
  /** `appliesTo` globs from rule-file frontmatter — what a path-scoped rule matched against
   *  (TD-1201). */
  applies_to?: string[] | null;
  imports?: ImportedFile[];
}

/** One file on the project home's Instructions column (TD-2802). */
export interface InstructionFileEntry {
  path: string;
  name: string;
  kind: "agents" | "claude" | "rule";
}

/** One file in a `memory_proposal` (TD-2401). */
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

/** What became of a `memory_proposal` (TD-5574, TD-5581).
 *
 *  A proposal in the log with no decision after it is still open, also after a restart. A
 *  log from before this event has none. */
export interface MemoryProposalDecision extends DaemonEvent {
  type: "memory_proposal_decision";
  session_id: string;
  proposal_id: string;
  decision: "saved" | "edited" | "dismissed" | "expired";
}

/** One file in a `steering_proposal` or `steering_decision` (TD-5140).
 *
 *  `path` is workspace-relative. `before` is null when the file does not exist yet
 *  (`create`). */
export interface SteeringFileDiff {
  action: "create" | "replace";
  path: string;
  diff: string;
  before?: string | null;
  after?: string | null;
}

/** A scheduled job before a change that the agent proposes (TD-5602). */
export interface JobAsItIs {
  instruction: string;
  cadence?: string | null;
  next_run?: string | null;
  timezone?: string | null;
}

/** The agent proposed a scheduled job; nothing is scheduled yet (TD-5263).
 *
 *  The card shows `instruction` whole, when it would run and the `workspace`, which is the
 *  proposing session's project and never the model's choice. Only the person's Save creates
 *  the job, by sending `save_job` with this `proposal_id`. `next_runs` are the next few
 *  times it would run, UTC. */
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
  job_id?: string | null;
  stop?: boolean;
  paused?: boolean;
  asks_again?: boolean;
  was?: JobAsItIs | null;
}

/** How a schedule proposal ended (TD-5263).
 *
 *  `saved` carries the job's id. `dismissed` scheduled nothing. `expired` is the daemon's:
 *  a restart dropped the open proposal. */
export interface ScheduleProposalDecision extends DaemonEvent {
  type: "schedule_proposal_decision";
  session_id: string;
  proposal_id: string;
  decision: "saved" | "dismissed" | "expired";
  job_id?: string | null;
}

/** The agent proposed a steering edit; nothing is written yet (TD-5140).
 *
 *  Shaped like `memory_proposal`. `replaces` names a stale proposal this fresh diff
 *  supersedes (the file changed before Accept). `autonomy` marks one an unattended run
 *  parked for its summary. */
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
 *
 *  `accepted` wrote the proposed text, `edited` wrote the user's own text (the diff is what
 *  was written), `rejected` wrote nothing. `expired` is the daemon's, not the user's: a
 *  restart dropped the open proposal, so it was closed when the session was restored and
 *  nothing was written. */
export interface SteeringDecision extends DaemonEvent {
  type: "steering_decision";
  session_id: string;
  proposal_id: string;
  decision: "accepted" | "edited" | "rejected" | "expired";
  files: SteeringFileDiff[];
}

/** One `.tst/memory/` file the Memory pane lists (TD-2601). */
export interface MemoryFileEntry {
  path: string;
  name: string;
  content: string;
}

/** Reply to `list_memory`. Connection-scoped. */
export interface MemoryFiles extends DaemonEvent {
  type: "memory_files";
  workspace_path: string;
  files: MemoryFileEntry[];
}

/** 'deny' or an explicit allowlist of hosts */
export type CharterNetwork = "deny" | string[];

/** The workspace wall (spec §12.4 `boundary`).
 *
 *  Unknown keys are refused: a typo like `writable_path` must fail loudly rather than
 *  silently fall back to the loosest default — the same rule the charter's top level
 *  applies (TD-4001). */
export interface CharterBoundary {
  /** Glob patterns (workspace-relative) the agent may write to */
  writable_paths: string[];
  /** Command allowlist for the shell tool (TD-605) */
  allowed_commands: string[];
  network: CharterNetwork;
}

/** Declared caps (spec §12.4 `caps`); enforced by TD-707.
 *
 *  Unknown keys are refused, like `BoundarySection`: a misspelled cap would otherwise
 *  silently revert to its default.
 *
 *  `shell_memory_mb` (TD-5116) is the one cap that does not pause the run: it bounds each
 *  shell command's memory, and a command over it is killed. `null` is half of RAM, worked
 *  out on the machine that runs the command, so a file written on a big box does not pin
 *  its number. */
export interface CharterCaps {
  /** US dollars. Null is no limit. */
  spend_usd: number | null;
  /** Null is no limit. */
  wall_clock_hours: number | null;
  /** Null is no limit. */
  max_iterations: number | null;
  /** MiB one shell command may use (TD-5116). Unset or null: the workspace's
   *  `caps.shell_memory_mb`, else half of the machine's RAM. */
  shell_memory_mb?: number | null;
}

/** Spec §12.4 charter shape (TD-4001).
 *
 *  Attributes: objective: What the run is for; non-empty. definition_of_done: At least one
 *  done condition — a run with no definition of done can never stop. source_of_truth: Where
 *  the run's facts come from; may be empty. boundary: The declared wall; required. Reuses
 *  `BoundarySection` from `.tst/config.yaml`. A signed charter states its wall explicitly —
 *  defaulting to the loosest wall on omission would let an omitted section silently widen
 *  what the human wrote in config. The charter narrows the workspace wall, never widens it;
 *  enforcement of that lands with the runner (TD-4003). caps: Spend/wall-clock/iteration
 *  limits; required, same rule. stop_conditions: Additional reasons to stop early; may be
 *  empty.
 *
 *  Unknown keys are refused at every level (`extra="forbid"`, and the shared sections
 *  forbid them too): a typo like `definiton_of_done` fails loudly with the misspelled name
 *  rather than silently dropping a constraint. */
export interface CharterFields {
  objective: string;
  definition_of_done: string[];
  source_of_truth: string[];
  boundary: CharterBoundary;
  caps: CharterCaps;
  stop_conditions: string[];
}

/** Reply to `get_charter` / `save_charter` (TD-4002). Connection-scoped.
 *
 *  `charter` reuses `tstd.autonomy.charter.Charter` — one schema. Absent file: `present` is
 *  false and `charter` is null. */
export interface CharterDocument extends DaemonEvent {
  type: "charter";
  workspace_path: string;
  present: boolean;
  charter?: CharterFields | null;
  notes?: string;
}

/** Reply to `start_autonomy` (TD-4003). Connection-scoped.
 *
 *  `ready` is true only when the charter is signed and the container is live. When ready,
 *  `session_id` is the daemon-owned unattended run (TD-4101). Interactive sessions are not
 *  this event. Seq stays connection-scoped (fixed at 1); `session_id` is the run to attach. */
export interface AutonomyStart extends DaemonEvent {
  type: "autonomy_start";
  workspace_path: string;
  ready: boolean;
  signed: boolean;
  error?: string | null;
  session_id?: string | null;
}

/** Wake-up card for an unattended run that stopped (TD-4303).
 *
 *  Session-scoped: persisted on the event log so a closed window still sees it on attach.
 *  Interactive sessions never emit this type. */
export interface AutonomySummary extends DaemonEvent {
  type: "autonomy_summary";
  session_id: string;
  reason: string;
  branch: string;
  ledger_path: string;
  changed: string[];
  refusals: string[];
  ledger_excerpt: string;
  /** TD-5140: steering edits the run proposed, waiting for the user's decision on the card.
   *  A run never accepts one by itself. */
  steering_proposals?: string[];
  /** The steps of the run's list that wait for the person, each with its reason (TD-5593). */
  waiting?: string[];
}

/** One pinned path on the Context column (TD-2804). */
export interface ContextPinEntry {
  path: string;
  name: string;
  kind: "file" | "dir";
  lines: number;
}

/** Reply to `list_pins` / `add_pin` / `remove_pin`. */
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

/** Reply to `list_instructions` / `create_rule`. Connection-scoped. */
export interface InstructionFiles extends DaemonEvent {
  type: "instruction_files";
  workspace_path: string;
  files: InstructionFileEntry[];
  /** Path just created by create_rule, when this is that reply. */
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

/** Reply to `list_commands`. Connection-scoped. */
export interface CommandList extends DaemonEvent {
  type: "command_list";
  workspace_path: string;
  commands: CommandEntry[];
}

/** One memory file the inspector names (TD-2604). */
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
  /** Frontmatter keys the skill carried that TST Desk did not act on; the skill loaded
   *  anyway (TD-5107). Additive, defaults empty. */
  ignored_keys?: string[];
  /** `disable-model-invocation`: kept out of the model's catalog, and only the user's
   *  `/name` loads it (TD-5107). */
  user_only?: boolean;
}

/** Response to `get_instruction_stack`: the resolved stack with counts. */
export interface InstructionStack extends DaemonEvent {
  type: "instruction_stack";
  session_id: string;
  sources: InstructionStackEntry[];
  total_tokens: number;
  token_method: string;
  /** Cached prompt tokens the provider reported on the most recent main-loop call
   *  (TD-1201's "is the block currently cached"). `null` means no figure to report — either
   *  no turn has run yet, or the provider sent none. Never 0 on a missing field: an engine
   *  that says nothing about reuse has not reported a miss (TD-1811). */
  last_cached_tokens?: number | null;
  /** All prompt tokens of that same call, which `last_cached_tokens` is a part of
   *  (TD-5582). `null` before the first call and from older daemons. */
  last_prompt_tokens?: number | null;
  /** Whether a main-loop call has come back at all. Tells the two `null` cases apart, so
   *  the viewer can say "no turn yet" and "this provider does not report cache reuse"
   *  instead of guessing between them (TD-1811). Additive with a safe default — no
   *  PROTOCOL_VERSION bump. */
  cache_observed?: boolean;
  /** Last brain-turn memory selection (TD-2604). Empty + placeholder means none loaded —
   *  the prompt still carries MEMORY_PLACEHOLDER. */
  memory?: MemoryStackEntry[];
  memory_dropped?: MemoryStackEntry[];
  memory_placeholder?: boolean;
  /** Discovered skills, separate from steering sources (TD-4502). */
  skills?: SkillStackEntry[];
}

export type SessionAttention = "waiting" | "failed" | "cut_off" | "needs_you";

export type SessionEnding = "failed" | "cut_off" | "needs_you" | "stopped";

/** One entry in a `session_list` response. */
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
  /** Filed away by the user (TD-1715). The list stays complete — one list keeps the rail,
   *  the recents menu, and the chat pane's auto-bind reading the same event — and this flag
   *  is what "hidden from the default list" is rendered from. Additive with a default, so a
   *  client that ignores it behaves exactly as it did. */
  archived: boolean;
  /** Pinned to the top of the rail (TD-3003). Machine-wide; not the workspace. Additive
   *  with a default, so a client that ignores it still sorts newest-first. */
  starred: boolean;
  /** The paired computer this row lives on (TD-5015), as its `mch_` id; null is the
   *  answering daemon's own. Set by the hub, never trusted from upstream. Only viewers ever
   *  see a non-null value. Its `id` is then bridged: `<raw>:<machine>`. */
  machine?: string | null;
  /** Auto-title from the first non-empty user message (TD-3001). null until then — the rail
   *  says "New chat". Additive. */
  title?: string | null;
  /** Catalog preset this session opened with, or last switched to (TD-1721). Empty on a
   *  store written before the field. Additive. */
  preset?: string;
  /** A turn is in flight (TD-1720), or an unattended run is between two of its turns
   *  (TD-5603). Distinct from `state: running`, which is loop liveness and spans the
   *  session's whole life (TD-1714). Additive with a default — a client that ignores it
   *  still reads the list it always did. */
  busy?: boolean;
  /** The git worktree this session works in (TD-5126); `workspace_path` stays the folder it
   *  was opened on. Additive: null in that folder. */
  worktree?: SessionWorktreeInfo | null;
  /** Why the chat belongs on top of the list (TD-5523). `waiting`: it cannot go on without
   *  the person (an approval, a question, a plan, a pause). `failed` / `cut_off` /
   *  `needs_you` (the turn's own ending, TD-5521): how its last turn ended, until the chat
   *  is opened or runs again. Additive: null is nothing to tell. */
  attention?: SessionAttention | null;
  /** How its last turn ended when that was not well, also once the chat was opened
   *  (TD-5522), until it runs again. Additive: null is no such ending. */
  ended?: SessionEnding | null;
  /** The title of the card its last turn ended with (TD-5607), until it runs again: the
   *  row's word, in place of what `attention` and `ended` say of `needs_you`. Null when it
   *  had none, and absent from an older engine. */
  card?: CardState | null;
  /** Its turn waits for the model server and goes on by itself when that answers
   *  (`provider_retry.waiting`): `busy`, with nothing for the person to do. Additive: False
   *  in an older engine's list. */
  waiting_for_server?: boolean;
}

/** Response to `list_sessions`: the current session list.
 *
 *  Connection-scoped, so its seq is fixed at 1 rather than riding the session log. */
export interface SessionList extends DaemonEvent {
  type: "session_list";
  sessions: SessionSummary[];
}

/** The best message of one session for a `search_sessions` query (TD-5129). */
export interface SessionSearchHit {
  session_id: string;
  /** 1-based user turn the message belongs to. */
  turn: number;
  role: "user" | "assistant";
  /** A few words around the match, from the redacted session text. */
  snippet: string;
}

/** Reply to `search_sessions` (TD-5129): one hit per session, best first.
 *
 *  `query` echoes the request so a window that typed on can drop a stale reply. `available`
 *  is false when the index could not be opened; the rail then filters on titles alone. */
export interface SessionSearchResults extends DaemonEvent {
  type: "session_search_results";
  query: string;
  hits: SessionSearchHit[];
  available: boolean;
}

/** Response to `list_policy_rules` / `revoke_policy_rule` (TD-803).
 *
 *  Carries the workspace's saved policy rules so the settings surface can list and revoke
 *  them individually. */
export interface PolicyRules extends DaemonEvent {
  type: "policy_rules";
  rules: PolicyRuleSummary[];
}

/** TD-5185: the outcome of the last model-card refresh (null: none this run). */
export type CardStatus =
  | "ok"
  | "not_listed"
  | "no_pricing"
  | "fetch_failed"
  | "no_slug"
  | "write_failed";

/** A tier's stored prices and limits, and its last card refresh (TD-5185).
 *
 *  The numbers are what `config.yaml` holds now, read for display only: the window never
 *  computes a price. `card` is the outcome of the last refresh in this daemon's run, null
 *  when there was none. `detail` says why a refresh left the values alone or, after a
 *  background refresh (TD-5197), what it changed.
 *
 *  Prices are dollars per million tokens. */
export interface TierCard {
  input_price: number;
  output_price: number;
  cache_read_price: number;
  context_window: number;
  max_output_tokens: number;
  card?: CardStatus | null;
  detail?: string | null;
  /** SETMODEL-02: the other entries this role shares through a YAML anchor ("preset.role",
   *  or "preset" for a whole model). Additive. */
  shared_with?: string[];
  /** TD-5435: whether this role takes images now, and what decided it, so Settings can say
   *  what an unset `vision` comes to. Additive. */
  vision?: boolean;
  vision_source?: VisionSource;
  /** TD-5526: what storing a cached token costs. null: the same as input. Additive. */
  cache_write_price?: number | null;
  /** TD-5526: whether this role's chats ask the server to keep them, for a model that
   *  caches only when asked to. null: nothing to switch. Additive. */
  prompt_cache?: boolean | null;
}

/** One named API key as the UI may see it (TD-1717). Never the secret.
 *
 *  `base_url` is the host this key talks to (TD-1718). Additive; an older client ignores
 *  it. `null` means the tier URL stays in charge. */
export interface CredentialSummary {
  id: string;
  name: string;
  stored: boolean;
  /** Host this key talks to (TD-1718). Null keeps the tier URL. */
  base_url?: string | null;
}

/** An advertised tool the client left out, and why (TD-5104). */
export interface McpExcludedToolSummary {
  name: string;
  reason: string;
}

/** One env var or header of a listed MCP server (TD-5110). Never its value.
 *
 *  `source` is `keychain` for a `keychain:<entry>` reference, with `stored` a presence
 *  probe of that item, or `literal` for a value written in `config.yaml` (not shown here;
 *  `stored` is false). */
export interface McpValueSummary {
  name: string;
  source: "literal" | "keychain";
  entry: string;
  stored: boolean;
}

/** One listed MCP server as shown in settings (TD-4403). Never a secret. */
export interface McpServerSummary {
  id: string;
  transport: "stdio" | "http";
  command: string[];
  url: string;
  enabled: boolean;
  /** Tools left out at the last load, with reasons (TD-5104). Empty until the server loads. */
  excluded_tools?: McpExcludedToolSummary[];
  /** TD-5110: env vars (stdio) and headers (http), names only. Additive; an older client
   *  ignores them. */
  env?: McpValueSummary[];
  headers?: McpValueSummary[];
  /** The phone this server was last added or changed from, and when (TD-5279). Empty for
   *  one only the computer has touched. */
  origin_device?: string;
  origin_at?: string;
}

/** One paired device as the UI may see it (TD-5014). Never a key or hash.
 *
 *  Times are `YYYY-MM-DDTHH:MM:SSZ`. `last_seen` is null until the device first connects,
 *  and is written at most once a minute. */
export interface RemoteDeviceSummary {
  id: string;
  name: string;
  paired_at: string;
  last_seen: string | null;
  connected: boolean;
  /** TD-5015: "machine" is another computer's hub. A file entry written before the field
   *  reads as a phone. Missing means a phone. */
  kind?: "phone" | "machine";
  /** MCP servers this device added or changed that are still listed (TD-5279): what
   *  removing it would leave behind. */
  mcp_servers_added?: string[];
  /** Whether the computer gave this device full trust (TD-5441), and when. */
  full_trust?: boolean;
  full_trust_since?: string | null;
}

/** One phone permission as `setup_state` shows it (TD-5279).
 *
 *  `enabled` is whether a phone may use it right now: a grant whose `expires_at` has passed
 *  reads as off. */
export interface PhonePermissionState {
  enabled: boolean;
  expires_at?: string | null;
}

/** Email settings on `setup_state`. Never a password or a token.
 *
 *  `password_stored` only says that there is one. */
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

export type GithubPhase = "off" | "idle" | "pending" | "connected" | "expired" | "denied" | "error";

/** GitHub sign-in as Settings may show it. Never a token or device code. */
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

export type GooglePhase = "off" | "idle" | "pending" | "connected" | "denied" | "error" | "expired";

/** Google sign-in as Settings may show it. Never a token, secret, or auth code.
 *
 *  `client_secret_stored` is a presence probe for the desktop client secret. */
export interface GoogleConnectorState {
  enabled?: boolean;
  connected?: boolean;
  phase?: GooglePhase;
  account?: string | null;
  message?: string;
  /** Presence probe for the desktop client secret. */
  client_secret_stored?: boolean;
}

/** A managed policy's allow-lists (TD-5419). null: not restricted. */
export interface ManagedAllow {
  mcp_servers?: string[] | null;
  model_hosts?: string[] | null;
  workspace_roots?: string[] | null;
}

/** The machine policy file as the daemon read it (TD-5419, SETREST-36).
 *
 *  `state`: `active` (read and applied), `ignored` (this user could change it, or root does
 *  not own it: `reason` says which), `broken` (it could not be read: `reason` and `line`;
 *  TD Desk runs at its most restrictive and `closed` says what that does). `locked_keys`
 *  are the pinned config keys (`policy.skip_all` included), `overridden` the ones whose
 *  value in config.yaml the policy replaced. `automatic_updates` and `channel_pin` are its
 *  `updates:` section as the updater reads it. */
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
  /** Remote attach cannot be turned on: pinned off, or the file is broken. A pin to an
   *  address leaves the switch to the person. */
  remote_attach_off?: boolean;
  /** MCP servers in config.yaml the allow-list refuses (they never start). */
  blocked_mcp_servers?: string[];
  /** Services model_hosts turned off at load (embeddings, TypeSafe), a sentence each. */
  refused?: string[];
  /** The model the policy pins as the default, if any. */
  active_preset?: string | null;
}

/** Whether this computer can read a reply aloud (TD-5509).
 *
 *  `absent` offers the download; `detail` then says why the last one failed, if it did.
 *  `unavailable` says why there is nothing to offer. */
export interface ReadAloudInfo {
  /** absent: the download can be offered. unavailable: detail says why not. */
  status: "absent" | "downloading" | "ready" | "unavailable";
  total_bytes?: number;
  received_bytes?: number;
  detail?: string;
}

/** Where an alert can go (TD-5507). */
export type AlertChannel = "slack" | "ntfy" | "discord" | "telegram" | "email";

/** Response to `get_setup_state`; also the ack for `set_api_key` and `set_preset`
 *  (TD-1101).
 *
 *  Connection-scoped (like `session_list`), so its seq is fixed at 1. `has_api_key` is the
 *  first-run signal: no key stored means the wizard shows — unless `key_required` is False,
 *  which says the active preset runs entirely on loopback endpoints and will never send a
 *  key (TD-1801). Defaulting to True keeps a client that ignores the field behaving as it
 *  did before, so this is an additive field and not a version bump.
 *
 *  The key is probed in the keychain, never on disk. */
export interface SetupState extends DaemonEvent {
  type: "setup_state";
  /** The Settings form this answers, as on `error`, or null: the same event is pushed when
   *  something else changed (TD-5537). An engine from before TD-5537 leaves it out. */
  in_reply_to?: string | null;
  has_api_key: boolean;
  /** The key store is locked, so whether it holds a key cannot be known: `has_api_key` is
   *  False then, and the key may well be there (TD-5582). Additive, default False. */
  key_store_locked?: boolean;
  key_required: boolean;
  presets: string[];
  active_preset: string;
  /** The active preset's slug per tier, for the settings screen's model section (TD-1703).
   *  `null` where a loopback tier leaves its model to discovery (TD-1805) — the UI shows
   *  that as discovered, not as blank. Additive with a default, like `key_required`: an
   *  older client that ignores it behaves exactly as it did. A save then cannot pin a model
   *  the user left floating. */
  tier_slugs?: Record<string, string | null>;
  /** Model picker: the display name per preset that sets a `label`, and the presets that
   *  sit under "More models". Additive; an older client shows every preset by key on the
   *  main list. */
  preset_labels?: Record<string, string>;
  more_presets?: string[];
  /** TD-5172: the one-line subtitle per preset that sets a `description`, the presets
   *  listed under "Teams" (tiers on different models), and whether any model is set up.
   *  `has_model` False is a first run: the wizard opens on "Add a model". Additive; an
   *  older client ignores them. */
  preset_descriptions?: Record<string, string>;
  team_presets?: string[];
  /** TD-5239: the engine of each preset that names one. A preset left out runs on `engine`.
   *  Additive; an older client shows no mark. */
  preset_engines?: Record<string, "native" | "grok">;
  /** TD-5236: the picker section of every preset (its own `group`, else Grok, Local or API
   *  as the daemon reads the entry), the order the built-in sections come in, and each
   *  preset's quick-switch slot, 1 to 9, for those that have one. Additive; an older client
   *  shows one list. */
  preset_groups?: Record<string, string>;
  picker_groups?: string[];
  preset_slots?: Record<string, number>;
  has_model?: boolean;
  /** TD-804: skip-all approvals. Additive, default off — an older client that ignores the
   *  field keeps asking, which is the safe read. */
  skip_all_approvals?: boolean;
  /** TD-5586: this daemon takes `set_permissions`, so a window can show the choice beside
   *  the message box and on a scheduled job. Older daemons omit it. */
  chat_permissions?: boolean;
  /** TD-2603: load `~/.tstdesk/memory/` after workspace memory. Additive, default off — off
   *  means that directory is never read. */
  load_global_memory?: boolean;
  /** TD-2905: keep running when the window closes. Additive, default on — a missing file
   *  and an older client that ignores the field stay on. */
  coworker_enabled?: boolean;
  /** TD-5598: the computer stays awake on battery too while an agent works. Additive; null
   *  from an engine that never keeps it awake. */
  awake_on_battery?: boolean | null;
  /** TD-5592: commands run in a closed-off space. Additive; null from an engine without it. */
  closed_space?: boolean | null;
  /** The websites commands reach from there; before it was ever on, what they will be. */
  closed_space_websites?: string[];
  /** Why it can't be turned on here, as a sentence; empty when it can. */
  closed_space_missing?: string;
  /** TD-3402: Screen-pane glow / agent cursor. Additive, default on. */
  cu_glow?: boolean;
  cu_agent_cursor?: boolean;
  /** TD-3402: sidecar glow on the real display. Additive, default on now that the ring
   *  exists. Hidden for the duration of every screenshot. */
  cu_show_on_real_display?: boolean;
  /** TD-2806: workspaces pinned on this machine. Not a workspace file. */
  pinned_workspaces?: string[];
  /** TD-3603: Settings "Allow remote attach". Additive, default off. `remote_bind` is the
   *  bound Tailscale address, never a token. */
  remote_attach_enabled?: boolean;
  remote_bind?: string | null;
  /** TD-5005: the listener port while remote attach is bound, else null. */
  remote_port?: number | null;
  /** TD-5014: paired devices. Additive; kept while remote attach is off. Never a token or
   *  its hash. */
  remote_devices?: RemoteDeviceSummary[];
  /** TD-1717: named keys. Additive; an older client ignores them. `stored` is a keychain
   *  probe, never the secret. `tier_credentials` is the configured binding (null =
   *  unbound). `tier_loopback` lets the model picker offer "no key" only on loopback tiers.
   *  `credentials[].base_url` is the key's host (TD-1718). */
  credentials?: CredentialSummary[];
  tier_credentials?: Record<string, string | null>;
  tier_loopback?: Record<string, boolean>;
  /** TD-5185: the active preset's stored prices and limits per tier, and the last
   *  model-card refresh. Additive; an older client ignores it. */
  tier_cards?: Record<string, TierCard>;
  /** JOURNEY1-10: the entry's "Brain opens every message" switch. */
  brain_every_message?: boolean;
  /** Agent engine for new sessions. Additive; older clients ignore it. grok_available is a
   *  PATH probe, never a credential. */
  engine?: "native" | "grok";
  grok_available?: boolean;
  grok_binary?: string | null;
  /** TD-4701: the dictation switch. Additive, default off. The same bit as `speech_enabled`
   *  below (TD-5538). voice_has_endpoint is whether config.yaml names a transcription URL,
   *  never the URL itself. */
  voice_enabled?: boolean;
  /** Whether config.yaml names a transcription URL, never the URL. */
  voice_has_endpoint?: boolean;
  /** TD-5509: the speaker button. Additive; null from an older daemon. */
  read_aloud?: ReadAloudInfo | null;
  /** TD-4830: computer-use policy. Additive; older clients ignore them. */
  cu_enabled?: boolean;
  cu_mode?: "background" | "full_control";
  cu_unhide_on_finish?: boolean;
  cu_denied_apps?: string[];
  /** SECUX2-01: folders whose own instructions load, for Settings' Revoke. */
  trusted_folders?: TrustedFolder[];
  /** UPGRADE-02: config.yaml keys this version does not know, ignored at load (a newer
   *  version's setting, or a typo). Dotted paths. */
  config_unknown_keys?: string[];
  /** TD-5399: a newer version's unknown safety setting closed a section; one sentence each,
   *  naming the key and the effect. */
  config_fail_closed?: string[];
  /** UPGRADE-02: a newer version wrote this data folder (its version), so this one runs
   *  read-only and changes nothing in it. null: not so. */
  data_written_by?: string | null;
  /** TD-5419: the machine policy file, when there is one. null: none. */
  managed?: ManagedState | null;
  /** CU-20: why the policy file could not be trusted (it reads as Off), or null. */
  cu_policy_damaged?: string | null;
  /** SETMODEL-04: config.yaml did not load at start. The loader's message, and what the
   *  daemon runs on instead ("last_good" or "defaults"). */
  config_error?: string | null;
  /** What the daemon runs on meanwhile. */
  config_running_on?: "last_good" | "defaults" | null;
  /** TD-5542: config.yaml was missing at start, and its last working copy was put back. */
  config_put_back?: boolean;
  /** TD-708/709/710/711 (dev): judgment-seam toggles. Additive; the defaults match the
   *  shipped config (everything off), so an older client that ignores them reads the
   *  product as unchanged. */
  judgments_verification?: boolean;
  judgments_semantic_breaker?: boolean;
  judgments_candidate_selection?: boolean;
  judgments_confidence_threshold?: number;
  judgments_max_state_chars?: number;
  /** The configured connector, its keychain credential id, and whether that key is actually
   *  stored — a presence probe, never the secret. */
  judgments_backend?: "worker" | "typesafe";
  judgments_typesafe_credential?: string;
  judgments_typesafe_key_stored?: boolean;
  /** TD-4403: listed MCP servers. Additive, default empty. Never a secret; env and headers
   *  are names only (TD-5110). An older client ignores it. */
  mcp_servers?: McpServerSummary[];
  /** TD-5279: what a paired phone may change, by capability. Every known capability is
   *  listed, on or off. A phone reads it too, so its pages can say why a control is
   *  unavailable. Additive, default empty. */
  phone_permissions?: Record<string, PhonePermissionState>;
  /** UPGRADE-02: phone-permissions.yaml was saved by a newer TST Desk, so every permission
   *  reads as off and none can be changed here. */
  phone_permissions_newer?: boolean;
  /** TD-5441: device-trust.yaml was saved by a newer TST Desk, so no device holds full
   *  trust here and none can be given it. */
  device_trust_newer?: boolean;
  /** TD-5441: whether the paired device reading this holds full trust, so its pages open
   *  what it may now change. Set for a remote peer's own reply only; the computer's window
   *  is no device and reads False. Absent from a frame sent to every phone at once. */
  this_device_full_trust?: boolean;
  /** TD-4701: hold-to-talk. Additive, default off. `speech_ready` is enabled plus a
   *  configured base_url — the URL itself never leaves the daemon. An older client ignores
   *  both fields. */
  speech_enabled?: boolean;
  speech_ready?: boolean;
  /** TD-3820: SMTP settings. Additive. `password_stored` is a presence probe — the password
   *  itself never leaves the keychain. */
  email?: EmailNotifyState;
  /** TD-4852: GitHub connector. Additive. No token, no device code. */
  github?: GithubConnectorState;
  /** TD-4853: Microsoft sign-in for email. Additive. No token, no auth code. */
  microsoft?: MicrosoftConnectorState;
  /** TD-4854: Google sign-in for email. Additive. No token, no secret, no auth code. */
  google?: GoogleConnectorState;
  /** TD-5507: the channels an alert would leave on now. Additive: an engine that omits it
   *  said nothing, which is not the same as an empty list. */
  alert_channels?: AlertChannel[];
}

/** Reply to `start_pairing` (TD-5014). Connection-scoped; loopback only.
 *
 *  `code` is 8 Crockford base32 characters, `display_code` the same as `ABCD-2345`. `link`
 *  is `tstdesk://pair?h=&p=&c=&n=` and `qr_svg` a standalone black-on-white `<svg>` of that
 *  link. `expires_at` is `YYYY-MM-DDTHH:MM:SSZ`, 10 minutes after the start.
 *
 *  Seq is fixed at 1. The code lives in the daemon's memory and the pairing dialog only,
 *  and `qr_svg` is shown as an image, never as markup. */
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

/** One env var or header in an import preview (TD-5253). Never its value. */
export interface McpImportValue {
  name: string;
  target: "env" | "header";
  /** `keychain`: stored as a secret. `literal`: written to config.yaml (short, and not
   *  named like a secret). `needs_input`: type it. */
  disposition: "keychain" | "literal" | "needs_input";
  reason?: string;
}

/** One server an import preview found (TD-5253). */
export interface McpImportServer {
  source_name: string;
  id: string;
  transport: "stdio" | "http";
  command: string[];
  url: string;
  /** On another machine: importing needs the person's explicit tick. */
  off_box: boolean;
  /** An id already listed; give it another before importing. */
  exists: boolean;
  values: McpImportValue[];
  /** Keys of the snippet that are left out, such as `envFile` or `cwd`. */
  not_imported: string[];
  notes: string[];
  /** Why this server cannot be imported; empty when it can. */
  refused: string;
}

/** Reply to `preview_mcp_import` (TD-5253). Connection-scoped, seq 1.
 *
 *  `error` is set, and `servers` empty, when the text could not be read; it gives a
 *  position, never the text. */
export interface McpImportPreview extends DaemonEvent {
  type: "mcp_import_preview";
  servers: McpImportServer[];
  error: string;
}

/** A phone redeemed the code (TD-5014). Broadcast to loopback clients only.
 *
 *  Seq is fixed at 1. */
export interface PairingCompleted extends DaemonEvent {
  type: "pairing_completed";
  device: RemoteDeviceSummary;
}

/** A paired phone used a phone permission (TD-5279).
 *
 *  Broadcast to loopback clients only, each time: the person at the computer is told what a
 *  phone changed and which phone. `summary` is one sentence without the device's name.
 *  Connection-scoped, seq 1. */
export interface PhoneChange extends DaemonEvent {
  type: "phone_change";
  device_name: string;
  capability: string;
  summary: string;
}

/** A timed phone permission ran out (TD-5302).
 *
 *  Broadcast to loopback clients only, once per grant, when the daemon's expiry timer
 *  fires. The policy already refuses at the expiry instant; this tells the person at the
 *  computer that it happened. `label` is the permission's name as Settings shows it.
 *  Connection-scoped, seq 1. */
export interface PhonePermissionLapsed extends DaemonEvent {
  type: "phone_permission_lapsed";
  capability: string;
  label: string;
  expired_at: string;
}

/** A paired computer's link, as the hub reports it (TD-5015). */
export type MachineStatus =
  | "connected"
  | "connecting"
  | "unreachable"
  | "refused"
  | "locked"
  | "outdated";

/** One paired computer as a viewer may see it (TD-5015). Never a key or a code.
 *
 *  `id` is this hub's handle (`mch_` + 12 hex), the suffix of every bridged session id.
 *  `host` and `port` are null for phones. `same_computer` is a self-pair (the other end has
 *  this daemon's own `machine_id`). `detail` says why a computer is not connected. */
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

/** The paired computers (TD-5015). Connection-scoped.
 *
 *  The reply to the four machine verbs, and pushed to viewers when one changes. Never sent
 *  to a machine peer or a non-viewer remote peer. */
export interface MachineList extends DaemonEvent {
  type: "machine_list";
  machines: MachineSummary[];
}

/** The phone's alerts, by what happened: somebody has to answer or look, the work ended in
 *  an error, it ended, or a first version can be looked at (once per job). */
export type AlertKind = "needs_you" | "failed" | "ended" | "first_version";

/** One alert as a phone shows it (TD-5599). */
export interface AlertCard {
  /** A phone shows each one once, and names it in `alert_seen`. Fresh for each alert but a
   *  question's: that keeps its own when the engine starts anew and asks it again. */
  id: string;
  kind: AlertKind;
  title: string;
  /** One sentence, or for an approval the call itself. Empty when the title says all. */
  text: string;
  session_id: string;
  /** What the chat is called, for the small line beside the app's name. null: it has no
   *  name yet. */
  chat_name?: string | null;
  /** The parked call it waits for (an approval, a question or a plan). null: it waits for
   *  nobody, as an ending. */
  tool_call_id?: string | null;
  /** Whether Approve may stand on the alert: only where its text shows the whole call, and
   *  never for a class C one. */
  can_approve: boolean;
  can_deny: boolean;
  /** It tells of what still is so: a parked call, a pause, a wait for the model server.
   *  Each `alerts` names it, seen or not, so one that is missing there is over. */
  open?: boolean;
}

/** All open alerts, when a phone's alert connection begins (TD-5599). */
export interface Alerts extends DaemonEvent {
  type: "alerts";
  alerts: AlertCard[];
}

/** One new alert for a phone (TD-5599). The fields are `AlertCard`'s. */
export interface Alert extends DaemonEvent {
  type: "alert";
  id: string;
  kind: AlertKind;
  title: string;
  text: string;
  session_id: string;
  chat_name?: string | null;
  tool_call_id?: string | null;
  can_approve: boolean;
  can_deny: boolean;
  open?: boolean;
}

/** An alert waits for nobody any more (TD-5599). */
export interface AlertOver extends DaemonEvent {
  type: "alert_over";
  id: string;
  how: "approved" | "denied" | "over";
  text: string;
}

/** The answer to `drain` (TD-5023). Connection-scoped.
 *
 *  `drained` is true when no turn on this computer is still open. `running`, `paused` and
 *  `awaiting_approval` are session ids and nothing else. Only `running` turns are still
 *  working; a turn paused for the person (a cap, TD-5155) or parked on an approval is
 *  waiting on the user, so it is listed, not waited on. `hold_until` is when new turns are
 *  taken again (ISO 8601 UTC), or null when no hold is up.
 *
 *  Seq is fixed at 1. Absent from the window's `DaemonEventUnion`: only the connection that
 *  sent `drain` gets one, and the window never sends it. */
export interface DrainResult extends DaemonEvent {
  type: "drain_result";
  drained: boolean;
  running: string[];
  /** Turns paused for the person (a cap): waiting on the user, not working (TD-5155). */
  paused: string[];
  awaiting_approval: string[];
  hold_until: string | null;
}

/** One slash command advertised by the Grok ACP agent. */
export interface GrokCommand {
  name: string;
  description?: string;
}

/** Slash commands the live Grok session advertised. */
export interface GrokCommands extends DaemonEvent {
  type: "grok_commands";
  session_id: string;
  commands: GrokCommand[];
}

export interface GrokPlanEntry {
  content: string;
  status?: string;
}

/** Plan mode document / entries from ACP `plan` updates. */
export interface GrokPlan extends DaemonEvent {
  type: "grok_plan";
  session_id: string;
  markdown?: string;
  entries?: GrokPlanEntry[];
}

/** Current Grok ACP session mode and the advertised set. */
export interface GrokMode extends DaemonEvent {
  type: "grok_mode";
  session_id: string;
  mode: string;
  modes?: string[];
  /** Model the Grok CLI is using for this session. Additive; older clients ignore it. null
   *  until ACP or Grok's config names one — never a guessed slug. Older daemons omit it. */
  model?: string | null;
}

/** A media file or loopback URL the Grok engine wants shown. */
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

/** TUI sessions on disk under `~/.grok/sessions`. */
export interface GrokSessionList extends DaemonEvent {
  type: "grok_session_list";
  sessions: GrokSessionEntry[];
}

export interface GrokExtension {
  kind: "mcp" | "skill" | "plugin";
  name: string;
  detail?: string;
}

/** Read-only catalog of Grok CLI extensions. Never secrets. */
export interface GrokExtensions extends DaemonEvent {
  type: "grok_extensions";
  items: GrokExtension[];
}

/** Response to `validate_api_key` (TD-1101).
 *
 *  `detail` carries the actionable failure text on failure (already redacted at the
 *  provider boundary); on success it says which keychain account was checked, never the
 *  key.
 *
 *  `credential` echoes the request's `credential` (TD-5200), so Settings shows the verdict
 *  on the row of the key that was tested and never on another. null when the request named
 *  no key, as the first-run check of a typed key does.
 *
 *  The check is a one-token live probe. */
export interface ApiKeyValidated extends DaemonEvent {
  type: "api_key_validated";
  ok: boolean;
  detail: string;
  /** TD-5200: the request's credential, echoed so Settings shows the verdict on that key's
   *  row. Null when the request named none (first-run check). */
  credential?: string | null;
}

/** One row of a server's `/v1/models` (TD-5172).
 *
 *  `context_window` and the per-million prices are filled only when the server reports them
 *  (`context_length`/`max_model_len`, `pricing`). `cache_read_price` and
 *  `max_output_tokens` likewise (TD-5185), from `pricing.input_cache_read` and
 *  `top_provider.max_completion_tokens`.
 *
 *  `served_window` is the window the server was started with, as opposed to the model's
 *  ceiling (TD-5189): vLLM's `max_model_len`, llama.cpp's `meta.n_ctx`, or a LiteLLM
 *  gateway's `model_info.max_input_tokens`. When set, `context_window` equals it.
 *
 *  `vision` is whether the server says the model reads images (TD-5435), `null` when it
 *  does not say. Additive.
 *
 *  `cache_write_price` is from `pricing.input_cache_write` (TD-5526). Additive. */
export interface EndpointModel {
  id: string;
  context_window?: number | null;
  /** TD-5189: the window the server was started with, when it says so. */
  served_window?: number | null;
  input_price?: number | null;
  output_price?: number | null;
  /** TD-5185: pricing.input_cache_read and top_provider.max_completion_tokens. */
  cache_read_price?: number | null;
  /** TD-5526: pricing.input_cache_write. */
  cache_write_price?: number | null;
  max_output_tokens?: number | null;
  /** TD-5435: whether the server says the model reads images; null when it does not say. */
  vision?: boolean | null;
}

/** Reply to `list_endpoint_models` (TD-5172).
 *
 *  `error` is set on failure, in plain text for the user. The key never appears. */
export interface EndpointModels extends DaemonEvent {
  type: "endpoint_models";
  base_url: string;
  models: EndpointModel[];
  error?: string | null;
}

/** A server on this computer that answered with a model list (TD-5180). */
export interface LocalServer {
  name: string;
  base_url: string;
  models: EndpointModel[];
}

/** Reply to `scan_local_servers` (TD-5180).
 *
 *  `servers` holds the ones that answered with at least one model, in config order;
 *  `checked` is every URL asked, so "nothing found" can say where it looked. An empty
 *  `checked` means the config lists none. */
export interface LocalServers extends DaemonEvent {
  type: "local_servers";
  servers: LocalServer[];
  checked: string[];
}

/** One step that gives the model a larger window (TD-5518). */
export interface WindowFix {
  text: string;
  command: string;
}

/** What Ollama says the tested model holds (TD-5518).
 *
 *  `tokens` is the window a chat gets. `note` says what the app changed to get there.
 *  `warning` is empty when the window is large enough; otherwise it says so, and `fixes`
 *  holds what the person can do. */
export interface TestedWindow {
  tokens: number;
  note: string;
  warning: string;
  fixes: WindowFix[];
}

/** Reply to `test_model` (TD-5172): the model's answer, or why it failed. */
export interface ModelTested extends DaemonEvent {
  type: "model_tested";
  preset: string;
  ok: boolean;
  reply: string;
  detail: string;
  /** TD-5516: settings the model's server refused, so requests go without them. */
  left_out?: string[];
  /** TD-5518: null when the server does not say what it holds. */
  window?: TestedWindow | null;
}

/** Reply to `get_preset_roles` (TD-5241): one entry's roles.
 *
 *  The same four maps `setup_state` carries for the active entry, for entry `preset`: each
 *  role's model, its bound key, whether it is served on this computer, and its stored
 *  numbers. All empty for an entry with no roles (the Grok engine, TD-5239). Never a key's
 *  value. */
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

/** Whether one catalog entry can run right now (TD-5240). */
export interface PresetReady {
  preset: string;
  /** `no_grok`: on the Grok engine and the CLI is not found. `no_key`: a role's key is not
   *  in the keychain. `server_down`: a role is served on this computer and nothing answers
   *  there. */
  status: "ready" | "no_key" | "server_down" | "no_grok";
  /** One sentence for the picker's row. Empty when ready. Never a key, and of a URL only
   *  the host and port. */
  detail?: string;
}

/** Reply to `check_presets` (TD-5240): one row per catalog entry. */
export interface PresetReadiness extends DaemonEvent {
  type: "preset_readiness";
  rows: PresetReady[];
}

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

/** What one value is, and what may be done to it.
 *
 *  `kind` picks the control. `map` and `list` hold `entries` and `items`; `object` names
 *  its model in `ref`; `union` lists its `variants`. `secrets` is a name → value map whose
 *  values never leave the daemon: the event carries where each lives instead. `default` is
 *  the built-in value when `has_default`; a key at a fixed place in the file gets its reset
 *  value from the event's `defaults` instead. */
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
  /** The keys of the map at this path are the choices (a preset, a key). */
  choices_from: string[];
  items: ConfigNode | null;
  entries: ConfigNode | null;
  variants: ConfigNode[];
  /** For `map` and `list`: whether entries are added or removed here. */
  addable: boolean;
  removable: boolean;
  add_note: string;
  remove_note: string;
}

/** One key of a model, in the model's own order. */
export interface ConfigField {
  name: string;
  required: boolean;
  node: ConfigNode;
}

/** A config model: its fields, and what a new entry's form asks for. */
export interface ConfigModelDef {
  name: string;
  fields: ConfigField[];
  /** Fields the add form shows for a new entry of this model. */
  add_fields: string[];
  /** True when `{}` is a valid instance, so a new one needs no form. */
  empty_ok: boolean;
}

/** One step of a key path: a mapping key, or a list position. */
export type ConfigPathPart = string | number;

/** The edit a `config_editor` event acknowledges. */
export interface ConfigEdit {
  action: "set" | "reset";
  path: ConfigPathPart[];
}

/** Settings → Configuration's view of config.yaml (TD-5203).
 *
 *  `defs` describes every config model; `root` is the top one. `values` is the effective
 *  config as the daemon would load the file now, with every `secrets` map's values replaced
 *  by where each lives (`keychain` or `config`), never the value. `set_paths` lists every
 *  key path the file itself sets, and `locked_paths` every one it writes through a YAML
 *  anchor, alias or merge: those, and every key under them, are edited in the file by hand.
 *  `defaults` holds the reset value of each key at a fixed place, by JSON-encoded path.
 *  `version` identifies the file's bytes; `edit` names the edit this event acknowledges.
 *  `loaded_changes`: the file had been changed outside the app, and the daemon runs on
 *  those changes since this event (TD-5536).
 *
 *  `defs` and `defaults` come on the reply to `get_config_editor` only: an edit's ack
 *  leaves both empty, and the window keeps what it has. */
export interface ConfigEditor extends DaemonEvent {
  type: "config_editor";
  root: string;
  defs: Record<string, ConfigModelDef>;
  values: Record<string, JsonValue>;
  /** Every key path the file itself sets. */
  set_paths: (string | number)[][];
  /** Paths written through a YAML anchor, alias or merge. They, and every key under them,
   *  are edited in the file by hand. */
  locked_paths: (string | number)[][];
  /** TD-5419: keys the machine policy pins (each with everything under it), shown disabled
   *  with `managed_note`; an edit of one is refused. */
  managed_paths?: (string | number)[][];
  managed_note?: string;
  /** Reset value of each key at a fixed place, by JSON.stringify(path). */
  defaults: Record<string, JsonValue>;
  version: string;
  file: string;
  edit: ConfigEdit | null;
  /** The file had been changed outside the app; those changes are in use since this event
   *  (TD-5536). */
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

/** A Settings → Configuration edit that was not written (TD-5203).
 *
 *  The file is untouched. `message` says why in words for the field it names; it never
 *  echoes the value that was sent. */
export interface ConfigValueRejected extends DaemonEvent {
  type: "config_value_rejected";
  action: "set" | "reset";
  path: (string | number)[];
  code: ConfigRejectCode;
  message: string;
}

/** One doctor check (TD-1104).
 *
 *  `skip` means the check did not apply (no key to validate, no workspace open) — it is not
 *  a failure and should not alarm. `fix` is the concrete remedy; present exactly when
 *  status is `fail`. `warn` (TD-5279) is a setting that works as chosen and is worth
 *  knowing about, such as a phone permission left on. */
export interface DiagnosticCheck {
  name: string;
  status: "ok" | "fail" | "skip" | "warn";
  detail: string;
  fix?: string | null;
}

/** Doctor results (TD-1104), answering `run_diagnostics`.
 *
 *  Connection-scoped like `setup_state`: the report describes the machine, not a session. */
export interface DiagnosticsReport extends DaemonEvent {
  type: "diagnostics_report";
  checks: DiagnosticCheck[];
}

/** One bucket's spend on one tier (TD-1706).
 *
 *  `key` is a session id, an ISO day, or the ISO day the week opened on, depending on
 *  `bucket`. Classifier spend (TD-703) stays on its own field here exactly as it does in
 *  the store — folding it into `cost` would make the view disagree with the title-bar
 *  meter. */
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

/** The folder trust card's own text, for this computer's window only (TD-5401).
 *
 *  Sent straight to a loopback window's connection, never logged, saved, or sent to a phone
 *  or another computer. The card's `boundary_update` copy carries the log redactor's text
 *  everywhere else.
 *
 *  The window keeps it in memory only. */
export interface FolderTrustLocal extends DaemonEvent {
  type: "folder_trust_local";
  session_id: string;
  files: FolderTrustLocalFile[];
}

/** A stretch of an attach's replay in one message (TD-5578).
 *
 *  A chat's log holds thousands of events, nearly all of them pieces of answers. One frame
 *  for each took the engine half a second, in which every other chat waited. Sent straight
 *  to an attaching connection whose hello asked for `"replay_events"`, never logged; anyone
 *  else gets the events one by one.
 *
 *  `first_seq` is the first number the message stands for and `seq` the last. There is no
 *  hole in between: where the log has one, a new message begins, so the client sees it as
 *  it always did. */
export interface ReplayEvents extends DaemonEvent {
  type: "replay_events";
  session_id: string;
  first_seq: number;
  /** Session events (any of them), in the order of the log. */
  events: Record<string, unknown>[];
}

/** An attach's replay is over: what follows on this connection is live (TD-5411).
 *
 *  Sent straight to the attaching connection after the replayed events, never logged. `seq`
 *  is the last one replayed. The window tells a screen reader that a reply is ready only
 *  for a turn that ends after it, so opening an old chat says nothing.
 *
 *  `message_ids` (TD-5508): the daemon that runs this chat knows a message it already has
 *  by its `message_id`, so a window may now send again what this replay did not confirm. On
 *  this event because the chat may be on another computer, whose version is its own. False
 *  (absent) from an older daemon, which would run a second copy as a new message. */
export interface ReplayDone extends DaemonEvent {
  type: "replay_done";
  session_id: string;
  /** TD-5508: the daemon that owns this chat knows message ids. It can be another
   *  computer's, older than the one this window talks to. */
  message_ids?: boolean;
}

/** Where the backup would go, its size, and the free space there (TD-5399). */
export interface DataBackupPlan extends DaemonEvent {
  type: "data_backup_plan";
  target: string;
  files: number;
  size_bytes: number;
  free_bytes: number;
  enough_space: boolean;
  written_by: string;
}

/** The backup's result; on success, restart to carry on (TD-5399). */
export interface DataBackupDone extends DaemonEvent {
  type: "data_backup_done";
  ok: boolean;
  target: string;
  files: number;
  size_bytes: number;
  error?: string;
}

/** What undo takes on the disk, and what was just freed (TD-5585). This connection only. */
export interface UndoSize extends DaemonEvent {
  type: "undo_size";
  size_bytes: number;
  freed_bytes?: number | null;
}

/** The port of this computer for a server in the chat's space. This connection only. */
export interface ServerReached extends DaemonEvent {
  type: "server_reached";
  session_id: string;
  port: number;
  at?: number | null;
}

/** Response to `get_usage` (TD-1706): every bucket, split by tier.
 *
 *  Connection-scoped like `diagnostics_report`, so its seq is fixed at 1 — the audit
 *  database is a fact about the machine, not about any one session's event log. All three
 *  buckets ride one message because the view switches between them locally and a round trip
 *  per tab would show stale numbers next to fresh ones. */
export interface UsageReport extends DaemonEvent {
  type: "usage_report";
  rows: UsageRollup[];
}

/** Response to `export_usage` (TD-1706): where the file landed.
 *
 *  `rows` is the model-call record count written, so the client can say "42 calls" rather
 *  than claim success over an empty file. */
export interface UsageExported extends DaemonEvent {
  type: "usage_exported";
  format: "jsonl" | "csv";
  path: string;
  rows: number;
}

/** A detail value: what an audit column can hold. */
export type DetailValue = string | number | null;

/** One audit record, of any kind, and the file it was read from. */
export interface AuditRow {
  /** `audit.db`, a kept `audit.db.tampered-*`, `audit.db.damaged-*` or `audit.db.newer-*`,
   *  the kept writes, or this run's in-memory log. */
  source: string;
  kind: AuditKind;
  /** The row's id in its source file. */
  id: number;
  ts: number;
  session_id: string;
  tool: string | null;
  decision_class: "A" | "B" | "C" | null;
  /** What happened: a tool call's status, an approval's outcome, a judgment's label, a
   *  hook's result, an egress verdict. */
  decision: string | null;
  /** What let a tool call run without asking (the shell allow list entries). */
  allowed_by: string | null;
  /** A tool call's approval (the newest in its file), or an approval row's own: approved,
   *  denied, always_allowed, skip_all, stopped, timed_out. */
  approval_outcome: string | null;
  /** The approver's device kind: window, os_notification, cli, phone, paired_computer,
   *  remote_token, tst_desk, telegram. */
  approver_kind: string | null;
  /** The device's display name or id, where the kind does not say it all. */
  approver: string | null;
  /** When the approval was decided, Unix seconds. */
  approval_ts: number | null;
  tool_call_id: string | null;
  /** A delegate, workflow task or checker child's run, on its tool calls, decisions and
   *  model calls (TD-5423); null for the session's own. */
  worker_id?: string | null;
  /** The `delegate` or `workflow` call that started that child. */
  parent_call_id?: string | null;
  /** On a `delegate` or `workflow` call's own row: the runs it started, their `worker_id`
   *  values separated by spaces (TD-5423). */
  spawned_runs?: string | null;
  summary: string;
  detail: Record<string, DetailValue>;
}

export type ChainStatus = "ok" | "broken" | "unsigned" | "unchecked";

/** What the hash chain check (TD-5420) found, for the view and an export's header.
 *
 *  `broken`: a row was changed, or a log was set aside; `first_bad` names the first bad
 *  row. `unsigned`: rows carry no signature. `unchecked`: rows could not be checked (their
 *  key is not here, the file was locked, this run keeps its log in memory, or rows came
 *  from a file no check covers: `unchecked_sources`). `detail` is Doctor's own wording. */
export interface AuditChainCheck {
  status: ChainStatus;
  detail: string;
  first_bad: string | null;
  rows_checked: number;
  unsigned: number;
  unchecked: number;
  /** Kept files (set aside) whose rows are read with audit.db's. */
  set_aside: string[];
  /** The files the rows came from that this check covered (audit.db). */
  checked_sources: string[];
  /** The files the rows came from that no check covers: a kept file, the writes kept in
   *  memory, audit.db read from disk by a run in memory. With any, `status` is never `ok`. */
  unchecked_sources: string[];
  /** When the check ran, ISO-8601 UTC. */
  checked_at: string;
}

/** Response to `get_audit_rows` (TD-5421): one page, newest first.
 *
 *  `chain` is the hash chain check, on the first page only (`cursor` null). `next_cursor`
 *  is null on the last page. `sources` names the files read: audit.db, any kept (set-aside)
 *  file, the kept writes. `cursor` echoes the request's, so a late page is not taken for a
 *  new first page. Connection-scoped: seq is fixed at 1. */
export interface AuditRows extends DaemonEvent {
  type: "audit_rows";
  rows: AuditRow[];
  next_cursor: string | null;
  /** The request's cursor, echoed: null for a first page. */
  cursor: string | null;
  chain: AuditChainCheck | null;
  sources: string[];
}

/** One saved login as the window lists it. Never a password (TD-5472). */
export interface BrowserLoginRow {
  site: string;
  url: string;
  username: string;
}

/** The saved logins, answering the three login messages (TD-5472).
 *
 *  After an import, `imported` and `skipped` count its rows and `import_path` names the
 *  file, so the window can offer to delete it.
 *
 *  `error` says why an import or a removal failed. */
export interface BrowserLogins extends DaemonEvent {
  type: "browser_logins";
  logins: BrowserLoginRow[];
  imported?: number | null;
  skipped?: number | null;
  import_path?: string | null;
  error?: string | null;
}

/** Answer to `browser_import_file_delete` (TD-5472). */
export interface BrowserImportFileDeleted extends DaemonEvent {
  type: "browser_import_file_deleted";
  path: string;
  ok: boolean;
  error?: string | null;
}

/** Response to `export_audit` (TD-5421): where the file landed and its chain check. */
export interface AuditExported extends DaemonEvent {
  type: "audit_exported";
  format: "jsonl" | "csv";
  path: string;
  rows: number;
  chain: AuditChainCheck;
}

/** One file of a support bundle: its name in the zip, what it is, and its size (TD-5425). */
export interface SupportBundleEntry {
  name: string;
  what: string;
  size_bytes: number;
}

/** Response to `plan_support_bundle` (TD-5425): what the zip will hold. */
export interface SupportBundlePlan extends DaemonEvent {
  type: "support_bundle_plan";
  plan_id: string;
  entries: SupportBundleEntry[];
}

/** Response to `save_support_bundle` (TD-5425): where the zip landed and its size. */
export interface SupportBundleSaved extends DaemonEvent {
  type: "support_bundle_saved";
  path: string;
  size_bytes: number;
}

/** Attach asked for a seq the on-disk window has dropped (TD-2901).
 *
 *  Connection-scoped: sent on the attach socket only, never written to the session log, so
 *  it does not consume a seq. `seq` is fixed at 1 like `usage_report`. The client jumps its
 *  cursor to `earliest_seq - 1` so replay from the kept window is not a false gap. */
export interface LogTrimmed extends DaemonEvent {
  type: "log_trimmed";
  session_id: string;
  requested_from_seq: number;
  earliest_seq: number;
}

/** One tool call on a restored assistant message (TD-5201).
 *
 *  The call only, never what it returned: a result can hold any text a tool read, and the
 *  exact-text secrets that scrubbed it when it was logged may be unknown to a later
 *  process. The replayed window still carries the results of its own calls. */
export interface HistoryTool {
  tool_call_id: string;
  name: string;
  arguments: Record<string, unknown>;
}

/** One message from before the replayed window, as the conversation keeps it (TD-5201).
 *
 *  `user` and `assistant` are the chat's own messages. `summary` is a compaction summary
 *  standing for `folded_turns` earlier user turns, whose own messages are gone.
 *  `user_index` numbers a user message the way the window numbers user turns, from the
 *  start of the session, so Edit and Retry on it fork the right turn. */
export interface HistoryMessage {
  role: "user" | "assistant" | "summary";
  text: string;
  tools: HistoryTool[];
  user_index: number | null;
  folded_turns: number;
  /** Additive (TD-5605): as on `user_turn`, for a message of the person. null when nothing
   *  is hidden in it, or the daemon predates it. */
  masked?: boolean | null;
  /** Additive (TD-5607): this reply takes the place of the one above it, as `corrects` on
   *  `assistant_model` says of a streamed one. */
  corrects?: boolean;
  /** Additive (TD-5597): `text` is cut, and `load_history` with this gives all of it. null
   *  when it is whole, or the daemon predates it. */
  whole?: string | null;
  /** Additive (TD-5602): as on `user_turn`. The app began this turn, not the person. */
  from_app?: boolean;
}

/** The conversation from before the replayed window (TD-5201).
 *
 *  The log keeps its newest events only, and a long reply streams one event per chunk, so
 *  an older chat's window can hold none of its questions. Attach then sends this after
 *  `log_trimmed`, to a client whose hello asked for `"history"`: the messages of the
 *  session's saved conversation that come before the window's first event.
 *  Connection-scoped like `log_trimmed`: never logged, `seq` fixed at 1.
 *
 *  `user_turns` is how many user turns come before the window's first replayed one, so the
 *  window numbers its own from there. null, with no messages, when the two could not be
 *  lined up: the window then numbers no turn, and offers nothing that forks one by its
 *  number. `truncated` says older messages were left out to keep the message small. */
export interface ConversationHistory extends DaemonEvent {
  type: "conversation_history";
  session_id: string;
  messages: HistoryMessage[];
  user_turns: number | null;
  truncated: boolean;
  /** TD-5597: asks for what was left out. null when there is nothing to ask for (an older
   *  version threw it away), and from an older daemon. */
  older?: string | null;
}

/** More of the conversation from before the replayed window (TD-5597).
 *
 *  A window that has a row for every message of `conversation_history` puts these in front
 *  of the first; for the key of a cut text it puts the one message in that row's place.
 *  `seq` is fixed at 1. */
export interface HistoryPart extends DaemonEvent {
  type: "history_part";
  session_id: string;
  part: string;
  messages: HistoryMessage[];
  truncated?: boolean;
  older?: string | null;
}

/** An artifact was recorded for this session (TD-3201).
 *
 *  Session-scoped: it rides the event log so attach can replay the notice. `list_artifacts`
 *  is the source of truth after a trim. The optional fields are the `sent_file` ones on
 *  `ArtifactEntry`. */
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

/** Response to `list_artifacts` (TD-3201). Connection-scoped. */
export interface ArtifactList extends DaemonEvent {
  type: "artifact_list";
  session_id: string;
  artifacts: ArtifactEntry[];
}

/** Response to `open_artifact` (TD-3201): metadata and path.
 *
 *  Connection-scoped. Bytes stay on disk; the client opens the path. The optional fields
 *  are the `sent_file` ones on `ArtifactEntry`. */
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

/** Bytes for `read_artifact_chunk` (TD-5143). Connection-scoped, never logged.
 *
 *  `data_b64` is exempt from the wire scrub; `error_code` set means empty data. `offset ==
 *  size` answers `eof` with no data.
 *
 *  Seq is fixed at 1. */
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

/** Application-level liveness frame (TD-1716). No session, no seq.
 *
 *  Deliberately not a `DaemonEvent`: `seq` is the per-session event log's contract and a
 *  ping belongs to no session's log — it is emitted on a timer, replays nothing, and must
 *  never advance a client's sequence bookkeeping. It is nonetheless a daemon→client frame,
 *  so it parses through `parse_daemon_event` like every other one.
 *
 *  Transport ping/pong cannot do this job: the OS network stack answers those while a
 *  suspended webview's JavaScript is frozen, so a pong proves the machine is alive, not the
 *  client. Only a frame the client's own event loop must process proves that.
 *
 *  Out-of-band like `hello_ack`, and for the same reason: it is a fact about the
 *  connection. So it is absent from the window's `DaemonEventUnion` and never reaches a
 *  store. The transport consumes it. */
export interface Ping {
  type: "ping";
}

/** A typed error, usually in response to a bad message.
 *
 *  This is the event of a session's log. Most errors go straight to one client instead,
 *  without a `seq`: `ErrorReply`. */
export interface Error extends DaemonEvent {
  type: "error";
  session_id?: string | null;
  code: string;
  message: string;
  /** TD-5015: the paired computer an error came from, or is about. A store that consumes
   *  unscoped errors ignores one that carries this. When another computer sent the error
   *  with no session id, `message` starts with "On <name>: ". */
  machine?: string | null;
  /** TD-5144: the client message type this error answers, when the sender knows it (a hub
   *  refusing a forwarded verb). Lets a download claim only its own refusals. Absent from
   *  older daemons. */
  in_reply_to?: string | null;
  /** TD-5599: the call that the refused answer was for, with `no_pending_approval` and with
   *  `session_not_found` when that was an answer to a call. A phone tells by it that a
   *  press came too late. Absent from older daemons. */
  tool_call_id?: string | null;
  /** TD-5158: the steering proposal a refused accept, edit or reject named, so the window
   *  shows the refusal on that card even after the user has acted on another one. Absent
   *  from older daemons. */
  proposal_id?: string | null;
  /** TD-5132: the line comments a refused `submit_line_comments` carried, so the window
   *  hands back only those, not comments an earlier send already queued. Absent from older
   *  daemons. */
  comment_ids?: string[] | null;
  /** TD-5508: the `message_id` of the user_message this error refuses, so the window gives
   *  back that one and not the newest it sent. Absent when the message had no id, and from
   *  older daemons. */
  message_id?: string | null;
  /** TD-5537: why each field of a refused form was refused, by the form's field name, so
   *  the window can say it beside the field. Absent when no field is to blame, and from
   *  older daemons. */
  fields?: Record<string, string> | null;
  /** TD-5581: with `worktree_has_changes`, the files that are in no commit, which Merge
   *  back would commit. TD-5601: on a refused `open_result`, the result it asked for.
   *  Absent from older daemons. */
  files?: string[] | null;
  /** TD-5608: with `worktree_failed`, whether the repository's own check refused the merge
   *  and seems to need something the worktree's copy does not have. The window then offers
   *  to merge without it. Absent otherwise. */
  check_lacks?: boolean | null;
}

/** A computer-use screenshot written to the session dir (TD-1710, TD-3401).
 *
 *  Path, not bytes. Browser and desktop share this event. The PNG lives under
 *  `sessions/<id>/` — the same wall as artifacts. A text data-URL sidecar lets the Screen
 *  pane preview through the existing host reader. */
export interface ScreenFrame extends DaemonEvent {
  type: "screen_frame";
  session_id: string;
  path: string;
  mime: string;
  width?: number | null;
  height?: number | null;
  tool_call_id?: string | null;
}

/** Current computer-use kill-switch (TD-3404).
 *
 *  Connection-scoped with `seq` fixed at 1: the flag is process-wide, not a fact in any
 *  session's event log. Replaying it from a session log would desync every other viewer.
 *  Capture stops too when `killed` is true (CU-07). `killed=true` also clears Screen-pane
 *  glow and cursor (TD-3402). */
export interface CuKillState extends DaemonEvent {
  type: "cu_kill_state";
  killed: boolean;
  /** CU-05: Stop held in TST Desk, but the machine-wide stop-file could not be written, so
   *  other agents on this computer may not have stopped. null when the file is in place (or
   *  the switch is off). */
  file_error?: string | null;
  /** Why it is stopped, when the stop-file holds a known takeover line: "paused" (the
   *  person used the mouse or keyboard while an agent drove the screen) or "stopped" (they
   *  pressed Escape twice). null is a plain stop. Never the file's own text. */
  reason?: "paused" | "stopped" | null;
}

/** Computer-use episode open/close (TD-3407).
 *
 *  `active=true` on the first `desktop_*` / `browser_*` tool of a turn. `active=false` on
 *  turn end, cancel, or kill-switch. The real-display ring and Screen-pane glow follow this
 *  tag, not an actuation linger. */
export interface CuSession extends DaemonEvent {
  type: "cu_session";
  session_id: string;
  active: boolean;
}

/** Bring the local window forward after a computer-use turn (TD-4832).
 *
 *  Emitted live when a `cu_session` closes and no other session still has an open episode —
 *  never between tool calls, and never written to a session log, so attach replay cannot
 *  re-trigger it. Connection-scoped, with seq fixed at 1; a remote (browser) viewer
 *  receives it and no-ops, because only the Tauri host can raise the window. Window
 *  activation failures are swallowed client-side: they must not fail the turn. */
export interface FocusWindow extends DaemonEvent {
  type: "focus_window";
  reason?: string;
}

/** Computed box of a Design-mode hit, in frame CSS pixels. */
export interface DesignHitBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** Reply to `design_hit_test` (TD-3403 / TD-3406). Connection-scoped.
 *
 *  Not written to the session log — a pick is user inspection, not an agent turn. `seq` is
 *  fixed at 1 so it cannot rewind attach. */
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

/** The person's own Chrome, Edge, Chromium or Brave, as the agent uses it (TD-5591). */
export interface AgentBrowser {
  /** "Google Chrome", and "159.0.8154.112"; both empty when none was found. */
  name?: string;
  version?: string;
  /** Why it can't be used, or "". */
  why?: string;
}

/** The agent's own browser was used on this computer for the first time (TD-5591).
 *
 *  Connection-scoped, with seq fixed at 1, and never written to a session log: a chat that
 *  is shown again doesn't say it again. */
export interface AgentBrowserFirstUse extends DaemonEvent {
  type: "agent_browser_first_use";
  /** "Google Chrome". */
  name: string;
}

/** Computer-use OS permission / integrity report (TD-3302, TD-3303).
 *
 *  Connection-scoped (seq is fixed at 1). `first_run` is true when this is the first
 *  desktop CU attempt for this platform on this machine.
 *
 *  macOS carries granted/denied for Screen Recording and Accessibility plus System Settings
 *  deep links. Windows has no grant dialog — the same event names the two silent failure
 *  modes (UIPI, secure desktop) with empty settings URLs. Linux X11 is the same kind of
 *  honesty (no TCC analog); Wayland and missing XTEST are named limits, not a grant dialog
 *  (TD-2001). */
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
  /** TD-4823: the host's own diagnosis. Defaults keep Windows / Linux / mock payloads
   *  unchanged. `stale_*` means System Settings shows TST Desk ON but the row belongs to an
   *  older build; only a reset repairs it. `fix_*` is the host's per-service repair copy. */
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
  /** TD-5591: the Chrome in which the agent looks at pages. Left out when another browser
   *  was chosen, or by an older engine. */
  agent_browser?: AgentBrowser | null;
}

/** One persisted job on `job_list` (TD-3805).
 *
 *  The `last_*` fields are the run receipt (TD-3807). Without them the rail can say when a
 *  job will next fire but not whether it has ever worked, which is the question a user
 *  actually has. */
export interface JobEntry {
  id: string;
  workspace: string;
  instruction: string;
  cadence: string | null;
  next_run: string | null;
  deliver_to: "window" | "slack" | "ntfy" | "email";
  paused: boolean;
  /** IANA zone the cadence is evaluated in. Absent or null is legacy UTC. */
  timezone?: string | null;
  /** Catalog preset name. null means the run uses the window's current preset and engine. */
  preset?: string | null;
  /** Engine kind. Absent or null means use the window's current engine. */
  engine?: "native" | "grok" | null;
  /** Seconds a slot may be late and still run. null fires a missed slot once, however old
   *  it is (TD-3813). The phrase is not on this event. */
  grace?: number | null;
  /** Extra tries after the first scheduled fire, and the gap in seconds (TD-3814).
   *  `retry_delay` is null when retries is 0. `attempt` is how many tries this slot has
   *  already used. Above 0 the row is waiting on a retry, and a window notification waits
   *  for the slot to finish. */
  retries?: number;
  /** Seconds between those tries. Absent or null when retries is 0. */
  retry_delay?: number | null;
  /** Tries already used for the slot in progress. Above 0, a retry is waiting and the
   *  window does not notify until the slot finishes. */
  attempt?: number;
  /** Seconds this job's turn may run. null uses scheduler.max_run_seconds (TD-3819). The
   *  phrase is not on this event. */
  max_run?: number | null;
  /** Another job's id, started once after this one ends ok (TD-3817). null means this job
   *  stands alone. The child's schedule is separate. */
  then?: string | null;
  /** Local .ics that can block a regular slot, and the match list (TD-3818). null means the
   *  slot is not blocked by a calendar. */
  skip_calendar?: string | null;
  /** Substrings joined by `|`. Null or blank matches every event. */
  skip_match?: string | null;
  /** The last fire's receipt (TD-3807). Null until the job has run once. `missed` is a slot
   *  skipped for lateness, not a failed turn (TD-3813). `waiting` is a run parked on an
   *  approval card (TD-3815). `skipped` is a regular slot blocked by a local calendar
   *  (TD-3818). */
  last_run: string | null;
  /** `waiting` is a run parked on an approval card (TD-3815). It is not a failure and it is
   *  not retried. The same receipt becomes `ok` or `failed` when that session finishes.
   *  `skipped` is a regular slot blocked by a local calendar (TD-3818). It is not `missed`
   *  (that one was late) and nothing is delivered. */
  last_status: "ok" | "failed" | "missed" | "waiting" | "skipped" | null;
  /** How the job of an `ok` run ended (TD-5521), as on `turn_complete`. null when the turn
   *  was no job, and on every other status. */
  last_outcome?: TurnOutcome | null;
  /** The title of the card that run ended with (TD-5607): what the row shows. Null without
   *  one, and absent from an older engine. */
  last_card?: CardState | null;
  last_summary: string | null;
  last_session_id: string | null;
  /** One address when `deliver_to` is email (TD-3820). */
  email_to?: string | null;
  /** Mail outcome of the last fire. Null unless that fire was email. Separate from
   *  `last_status`. */
  last_delivery?: "ok" | "failed" | null;
  last_delivery_error?: string | null;
  /** TD-5263: `agent` is a job the person saved from the agent's proposal card. It ignores
   *  skip-all unless `allow_skip_all`. */
  origin?: "user" | "agent";
  /** TD-5263: such a job ignores skip-all unless this is set. */
  allow_skip_all?: boolean;
  /** TD-5586: whether this job's runs ask before they act. Older daemons omit it: ask. */
  permissions?: ChatPermissions;
  /** True while a turn for this job is in flight (TD-3809). Not persisted. It mirrors the
   *  daemon's in-flight set, so a restart cannot show a turn that is no longer happening. */
  running: boolean;
  /** `stop_job` was asked for and the turn has not ended yet (TD-5533). */
  stopping?: boolean;
}

/** Response to every verb that lists or changes a scheduled job (TD-3805).
 *
 *  Also pushed when a run starts and ends. Connection-scoped. Seq is fixed at 1 so it
 *  cannot rewind attach. */
export interface JobList extends DaemonEvent {
  type: "job_list";
  jobs: JobEntry[];
  /** ARTSCHED-32: rows of jobs.json this build cannot read. They are kept in the file as
   *  they are; the list says so instead of hiding them. */
  unreadable?: number;
  /** Ids of deleted jobs `restore_job` can still bring back (TD-5533). */
  restorable?: string[];
  /** The job whose `save_job` this list answers, or null. The same list is sent when a run
   *  starts or ends, and that says nothing of a save (TD-5537). An engine from before
   *  TD-5537 leaves it out. */
  saved?: string | null;
}

/** One fire on `job_runs` (TD-3811).
 *
 *  `scheduled_for` is the slot that fired, or null for Run now and for a chained fire.
 *  `summary` is already redacted and capped the same way as `JobEntry.last_summary`.
 *  `missed` is a slot skipped for lateness, not a turn that failed (TD-3813). `waiting` is
 *  a run parked on an approval card; the same line is updated when that turn finishes
 *  (TD-3815). `skipped` is a regular slot blocked by a local calendar (TD-3818). Its
 *  summary is `calendar`, not the event title. */
export interface JobRunEntry {
  started_at: string;
  scheduled_for: string | null;
  /** `chained` is a fire started because another job ended ok (TD-3817). `scheduled_for` is
   *  null, the same as Run now: this was not a slot. */
  trigger: "schedule" | "manual" | "chained";
  /** `missed` is a slot skipped for lateness (TD-3813). `waiting` is a run parked on an
   *  approval card (TD-3815). `skipped` is a regular slot blocked by a local calendar
   *  (TD-3818). Its summary is `calendar`, not the event title. */
  status: "ok" | "failed" | "missed" | "waiting" | "skipped";
  /** As `JobEntry.last_outcome` (TD-5521). */
  outcome?: TurnOutcome | null;
  /** As `JobEntry.last_card` (TD-5607). */
  card?: CardState | null;
  summary: string | null;
  session_id: string | null;
  /** 1-based try and the budget (retries + 1) when the job retries (TD-3814). Null on a job
   *  that does not retry, and on Run now. */
  attempt?: number | null;
  /** Budget for the slot, `retries + 1`. Null alongside `attempt`. */
  attempts?: number | null;
  /** Names the job whose ok run started a chained fire (TD-3817). Null on a scheduled slot
   *  and on Run now. */
  note?: string | null;
  /** Mail outcome for this fire (TD-3820). Null unless the channel is email. */
  delivery?: "ok" | "failed" | null;
  delivery_error?: string | null;
}

/** Response to `list_job_runs` (TD-3811).
 *
 *  Connection-scoped. Seq is fixed at 1 so it cannot rewind attach. `runs` is newest first. */
export interface JobRuns extends DaemonEvent {
  type: "job_runs";
  job_id: string;
  runs: JobRunEntry[];
}

/** Response to `parse_job` (TD-3803). Connection-scoped. Not saved. */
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

/** One template on `job_templates` (TD-3816).
 *
 *  `cadence` is the phrase, not cron. `next_run` is an ISO instant or the rule `tomorrow at
 *  H:MM`. `builtin` rows are not in the file. */
export interface JobTemplateEntry {
  id: string;
  name: string;
  builtin: boolean;
  instruction: string;
  cadence: string | null;
  next_run: string | null;
  deliver_to: "window" | "slack" | "ntfy" | "email";
  grace: number | null;
  retries: number;
  retry_delay: number | null;
  /** Seconds, or null to use scheduler.max_run_seconds (TD-3819). */
  max_run?: number | null;
  preset: string | null;
  engine: "native" | "grok" | null;
  workspace: string | null;
  email_to?: string | null;
}

/** Response to list / save / delete template (TD-3816).
 *
 *  Connection-scoped. Seq is fixed at 1 so it cannot rewind attach. */
export interface JobTemplates extends DaemonEvent {
  type: "job_templates";
  templates: JobTemplateEntry[];
  /** UPGRADE-02: the user's templates were saved by a newer TST Desk. They are not listed
   *  and cannot be changed here; the pane says why. */
  saved_by_newer?: boolean;
}

/** Response to `get_session_job_source` (TD-3816).
 *
 *  Connection-scoped. Seq is fixed at 1. `instruction` is the earliest remaining user
 *  message, and may be empty. This event does not save a job. */
export interface SessionJobSource extends DaemonEvent {
  type: "session_job_source";
  session_id: string;
  workspace: string;
  preset: string | null;
  engine: "native" | "grok" | null;
  instruction: string;
}

/** Reply to `transcribe` (TD-4701). Connection-scoped.
 *
 *  `detail` is a short error code on failure (never a URL). `text` is the transcript on
 *  success. Seq is fixed at 1 so it cannot rewind attach. */
export interface Transcript extends DaemonEvent {
  type: "transcript";
  ok?: boolean;
  text?: string;
  detail?: string;
  error?: string | null;
}

/** The read-aloud voice's download, as it goes (TD-5509). Seq is fixed at 1.
 *
 *  Sent to every window and phone. */
export interface ReadAloudState extends DaemonEvent {
  type: "read_aloud_state";
  read_aloud: ReadAloudInfo;
}

/** Reply to `read_aloud` (TD-5509). Connection-scoped.
 *
 *  `audio_b64` is a mono 16-bit WAV, empty when the text had nothing to say. `detail` is
 *  for the person, on failure. Seq is fixed at 1. */
export interface ReadAloudAudio extends DaemonEvent {
  type: "read_aloud_audio";
  id: string;
  ok?: boolean;
  audio_b64?: string;
  detail?: string;
}

/** Reply to `test_email` (TD-3820). Connection-scoped.
 *
 *  `error_class` is the SMTP exception name. `message` is the public text, already stripped
 *  of the password and the message body. */
export interface EmailTestResult extends DaemonEvent {
  type: "email_test_result";
  ok?: boolean;
  error_class?: string;
  message?: string;
}

/** GitHub connector snapshot (TD-4852). Connection-scoped.
 *
 *  Seq is fixed at 1 so it cannot rewind a session attach. The same shape rides on
 *  `setup_state.github` for a window that opens later.
 *
 *  No token and no device code. */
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

/** Microsoft connector snapshot (TD-4853). Connection-scoped.
 *
 *  Seq is fixed at 1 so it cannot rewind a session attach. The same shape rides on
 *  `setup_state.microsoft`. `account` is the mailbox, not a token.
 *
 *  No token and no authorization code. */
export interface MicrosoftStatus extends DaemonEvent {
  type: "microsoft_status";
  enabled?: boolean;
  connected?: boolean;
  phase?: MicrosoftPhase;
  account?: string | null;
  message?: string;
}

/** Google connector snapshot (TD-4854). Connection-scoped.
 *
 *  Seq is fixed at 1 so it cannot rewind a session attach. The same shape rides on
 *  `setup_state.google`. `account` is the mailbox. `client_secret_stored` is a presence
 *  probe. The secret, the tokens, and the authorization code are not included. */
export interface GoogleStatus extends DaemonEvent {
  type: "google_status";
  enabled?: boolean;
  connected?: boolean;
  phase?: GooglePhase;
  account?: string | null;
  message?: string;
  client_secret_stored?: boolean;
}

export type CodeFeedState = "running" | "waiting" | "blocked" | "paused" | "done";

/** One project card from `cards/<id>.json` in the feed folder (TD-5440).
 *
 *  Text fields are what the writing tool put there; empty means it said nothing. `updated`
 *  is an ISO-8601 UTC instant ending in `Z`. */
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
  /** TD-5442: the feed version this card last changed at (the counter in its `rev`). */
  rev?: number | null;
}

export type CodeFeedEventKind = "milestone" | "report" | "needs_you" | "window" | "note";

/** One line of `events.jsonl`: a milestone under a card (TD-5440). */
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

/** The Code feed: project cards and recent events (TD-5440).
 *
 *  Connection-scoped; seq is fixed at 1. The reply to `get_code_feed`, and pushed to
 *  viewers when the folder changes. `events` are the newest `CODE_FEED_EVENTS` lines,
 *  newest first. `problems` lists what could not be read instead of hiding it. `machine` is
 *  null for this computer, else the `mch_` id of the paired computer the hub copied it
 *  from, named by `machine_name`. `unsupported` says that computer's TST Desk has no Code
 *  feed. `available` is false when the folder does not exist yet.
 *
 *  Versions (TD-5442): `rev` names this feed (`<epoch>.<n>`, a new epoch each time the
 *  daemon starts); `events_rev` and each card's `rev` are the counter at which the
 *  milestone list and that card last changed. With `base` set the frame is only what
 *  changed since the feed `base`: `cards` holds the new and changed cards, `card_ids` every
 *  card's id in order (a card not named is gone), and `events` the new events, newest
 *  first, to put before the ones held, keeping the first `events_total`; with
 *  `events_total` null, `events` is the whole list. The other fields are whole. Only a
 *  client that asked for these with the hello feature `code_feed_delta` gets one pushed; a
 *  client holding a different version than `base` asks `get_code_feed` again. */
export interface CodeFeed extends DaemonEvent {
  type: "code_feed";
  /** Where the feed's files are. Only this computer's own window is told: it is empty for a
   *  phone or another computer. */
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
  /** On a delta: keep the first `events_total` of (new events + held events); null:
   *  `events` is whole. */
  events_total?: number | null;
}

export type DaemonEventUnion =
  | BrowserLogins
  | BrowserImportFileDeleted
  | SessionState
  | ConversationReset
  | FilesRestorePreview
  | ResultFile
  | TurnChanges
  | FilesRestored
  | AttachmentExtracted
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
  | ApprovalAnswered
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
  | TurnResumed
  | ProviderRetry
  | TierState
  | ChatPermissionsChanged
  | AsksWaiting
  | ContextCompacted
  | ContextUsage
  | TaskList
  | TodoLoop
  | GoalCheck
  | ShellJobs
  | TurnWait
  | WorktreeState
  | StopCheck
  | HookRun
  | HooksState
  | SessionGoal
  | SteeringReloaded
  | RuleActivated
  | SteeringWritten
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
  | MemoryProposalDecision
  | SteeringProposal
  | ScheduleProposal
  | ScheduleProposalDecision
  | WorkerJobs
  | WorkerResult
  | WorkerRunStarted
  | SteeringDecision
  | SessionList
  | PolicyRules
  | SetupState
  | PairingCode
  | PairingCompleted
  | PhoneChange
  | StoreRecovered
  | EventUnreadable
  | ChatRecovered
  | PhonePermissionLapsed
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
  | ReplayEvents
  | ReplayDone
  | UserMessageAccepted
  | DataBackupPlan
  | DataBackupDone
  | UndoSize
  | ServerReached
  | UsageExported
  | AuditRows
  | AuditExported
  | SupportBundlePlan
  | SupportBundleSaved
  | LogTrimmed
  | ConversationHistory
  | HistoryPart
  | ArtifactReady
  | ArtifactList
  | Artifact
  | ArtifactChunk
  | Error
  | ScreenFrame
  | CuKillState
  | CuSession
  | FocusWindow
  | AgentBrowserFirstUse
  | DesignHit
  | CuPermissions
  | JobList
  | CodeFeed
  | JobRuns
  | JobDraftReply
  | JobTemplates
  | SessionJobSource
  | ReadAloudState
  | ReadAloudAudio
  | EmailTestResult
  | GithubStatus
  | MicrosoftStatus
  | GoogleStatus
  | GrokCommands
  | GrokPlan
  | GrokMode
  | GrokPreview
  | GrokSessionList
  | GrokExtensions
  | Transcript;
