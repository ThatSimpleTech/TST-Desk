"""TST Desk daemon — async process with graceful lifecycle.

The daemon owns sessions, the WebSocket server, and the event loop.
It is spawned by the Tauri host and communicates via a local WebSocket.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal, TypeVar, cast
from urllib.parse import urlsplit

import websockets.exceptions
from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticSerializationError

from . import (
    closed_space_setting,
    cu_gate,
    cu_stopfile,
    data_backup,
    display_notice,
    fast_switch,
    keychain_mcp,
    managed_guard,
    network_trust,
    server_wait,
    support_bundle,
)
from .abortable import TurnAborted, call_until_abort
from .alert_channels import channels_on, schedule_email_alert, send_email_alert
from .alerts import goes_on_unattended
from .approval_record import TST_DESK, Approver, Via, approver_of
from .artifacts import ArtifactError, ArtifactRecord, ArtifactStore, artifact_ready_for, to_entry
from .attachment_handlers import Extractions
from .attachments import (
    AttachmentError,
    build_provider_user_content,
    decode_attachments,
    render_user_content,
)
from .audit import AuditStore, audit_db_path
from .audit_chain import ChainBroken, ChainReport
from .audit_doctor import audit_doctor_row, audit_in_memory_row, audit_unreadable_row
from .audit_forward import AuditForward
from .audit_handlers import chain_status, export_audit, get_audit_rows
from .audit_open import MEMORY, open_audit_store
from .audit_queries import (
    UsageBucket,
    export_rows,
    session_spend,
    usage_rollup,
    write_csv,
    write_jsonl,
)
from .audit_spend import unreadable_files
from .audit_tamper import read_lost_at_quit, read_notes
from .audit_wire import AuditChainCheck
from .audit_writer import AuditWriter
from .autonomy.charter import Charter, CharterError
from .autonomy.charter_io import read_charter_document, write_charter_document
from .autonomy.kept import KeptRun, keep_run, run_over, turn_over
from .autonomy.runner import first_prompt, notify_autonomy_stop
from .autonomy.start import may_go_on, run_autonomy_start
from .autonomy.wakeup import tell_cannot_go_on
from .background_checks import background_checks_on
from .before_files import drop_before
from .boundary_config import (
    boundary_from_mapping,
    save_spend_cap,
    scaffold_workspace_config,
    workspace_config_path,
)
from .browser import (
    BrowserBackend,
    BrowserError,
    agents_chrome,
    browser_driver_from_config,
    close_session_tab,
    close_turn_tab,
    has_turn_tab,
    normalize_hit,
    session_driver,
)
from .browser.logins import LoginStore
from .browser.sites import SITES_FILE, SiteGrants
from .browser_login_handlers import LoginMessage, handle_login_message
from .card_write import save_tier_values
from .chat_history import restorable_history
from .chat_permissions import (
    ASK,
    NOT_FOR_GROK,
    keep_last_choice,
    keep_permissions_visible,
    last_choice,
    may_work_freely,
    read_permissions,
    works_freely,
)
from .chat_permissions import refusal as permissions_refusal
from .code_feed import FeedWatcher, resolve_folder, wire_frame
from .compaction import window_user_turns
from .config import (
    CONFIG_GONE,
    DEFAULT_CREDENTIAL_ID,
    PICKER_GROUPS,
    STRICT_SECTIONS,
    TIER_NAMES,
    ConfigError,
    CredentialConfig,
    JudgmentsConfig,
    McpServerConfig,
    ModelConfig,
    ModelDiscoveryError,
    TierConfig,
    allocate_credential_id,
    apply_credential_host,
    cached_config,
    config_text,
    config_yaml_path,
    credential_base_url,
    is_loopback_url,
    is_openrouter_family,
    is_private_or_loopback_url,
    load_config,
    resolve_base_url,
    resolve_credential_id,
)
from .config_bind import call_config_loader
from .config_editor import apply_edit, build_view, shipped_defaults
from .config_editor_checks import ConfigEditRefused, dotted
from .config_editor_wire import ConfigEdit
from .config_recovery import (
    ConfigTrouble,
    file_version,
    load_with_recovery,
    remember_good,
    restore_last_good,
    was_put_back,
)
from .config_schema import ROOT_MODEL, editor_defs
from .config_write import (
    delete_mcp_server_entry,
    remove_credential,
    save_active_preset,
    save_credential,
    save_engine_kind,
    save_judgments,
    save_mcp_server,
    save_model_preset,
    save_tier_credential,
    save_tier_slug,
    shared_with,
    split_role,
)
from .connectors.github_session import GithubCoordinator
from .connectors.google_session import GoogleCoordinator
from .connectors.microsoft_session import MicrosoftCoordinator
from .console_shutdown import (
    install_windows_console_shutdown,
    remove_windows_console_shutdown,
)
from .context.assembler import ContextAssembler
from .context.calibration import enable_calibration_persistence, process_calibration_store
from .context.commands import list_workspace_commands_async
from .context.discover import SteeringFileResolver, append_steering_notice
from .context.instructions import (
    InstructionNameError,
    create_rule_file,
    list_workspace_instructions,
)
from .context.memory_loader import list_workspace_memory
from .context.prompt import PromptAssembler
from .context.skills import list_workspace_skills_async, skills_doctor_detail
from .context.stack import build_instruction_stack
from .context_pins import PinOutsideError, add_pin, list_pin_cards, project_capacity, remove_pin
from .cost import PriorSpend
from .coworker import load_coworker, save_coworker
from .cu_agents import set_title_lookup
from .cu_indicators import (
    CuIndicatorPrefs,
    load_cu_indicators,
    save_cu_indicators,
    set_current_prefs,
)
from .cu_policy import CuPolicy, load_cu_policy, save_cu_policy, save_overlay_prefs
from .data_dir_lock import acquire_data_dir_lock
from .data_version import (
    DATA_FORMAT,
    READ_ONLY_MESSAGES,
    check_and_stamp,
    read_only,
    set_read_only,
    stamped_format,
)
from .data_writes import settle_data_writes, tracked, write_off_loop
from .desktop import (
    AccessibilityDriver,
    DesktopDriver,
    accessibility_driver_from_config,
    desktop_driver_from_config,
)
from .desktop.ax_cursor import AxCursor
from .desktop.grounding_client import GroundingClient
from .desktop.host_probe import host_permissions
from .desktop.permissions import (
    cu_permissions_from_report,
    driver_cu_platform,
    is_desktop_tool,
    load_shown,
    mark_shown,
    probe_report,
)
from .desktop.protocol import DesktopError
from .device_trust import DeviceTrustStore
from .device_trust_handler import handle_set_device_trust
from .dictation import (
    carry_over_old_switch,
    has_server,
    heard_by_voice_block,
    write_switch,
)
from .discovery import resolve_tier_slugs
from .drain_hold import DrainHold
from .earlier_messages import with_earlier
from .effort import effort_record, read_effort_record
from .endpoint_gate import EndpointGates
from .folder_trust import FolderTrustStore
from .folder_trust import bind as bind_folder_trust
from .folder_trust import bound as folder_trust_bound
from .folder_trust import real as real_path
from .form_refusal import all_reasons, field_reasons, sentence
from .goal_steps import restore_goal_steps
from .grok_acp import GrokEngineError, find_grok_binary
from .grok_home import (
    grok_configured_model,
    list_grok_extensions,
    list_grok_sessions,
    open_in_terminal,
)
from .grok_loop import grok_loop
from .held_asks import deliver
from .hub import NOT_HANDLED, Hub, frame_type, scrub_setup_state
from .in_time import in_time
from .kept_rules import change_rule
from .key_hosts import KeyProbe, is_key_id, key_got_past_sign_in, key_probe, key_refusal
from .keychain import (
    KeychainError,
    KeychainLockedError,
    KeychainValueError,
    api_key_is_stored,
    check_api_key,
    delete_api_key,
    get_api_key,
    store_api_key,
)
from .left_processes import end_left
from .line_comments import LineCommentError, build_comments_turn
from .local_servers import loopback_answers, scan_local_servers
from .local_time import local_zone, sent_now
from .local_worker import (
    effective_tier,
    last_cu_surface,
    session_is_cu_heavy,
    tier_state_event,
)
from .logging import (
    get_logger,
    log_directory,
    redact_structure,
    scrub_old_logs,
    setup_logging,
    user_data_dir,
)
from .loop import ProviderLike, agent_loop, brain_manifest_config
from .machine_pairing import DialPolicy
from .managed_messages import message_refusal
from .mcp.loader import McpSupervisor
from .mcp_import import McpImportError, parse_import
from .mcp_import_apply import Choice, apply_import
from .mcp_settings import (
    delete_mcp_secret,
    forget_server_secrets,
    set_mcp_secret,
    value_summaries,
)
from .mcp_values import url_host
from .memory_back import MemoryBack, share_heaps
from .memory_commit import MemoryCommitter
from .memory_pref import load_global_memory, save_global_memory
from .memory_store import (
    MemoryCapError,
    MemorySaveError,
    save_workspace_memory,
    scaffold_workspace_memory,
)
from .memory_trigger import (
    DistillEmit,
    NoteUnreadableError,
    apply_edits,
    apply_proposal,
    completed_turn_count,
    distill_if_due,
    notes_home,
    open_proposal,
)
from .model_cards import CardResult, changed_values, check_vision, refresh_cards, targets
from .model_setup import (
    TEST_MAX_TOKENS,
    TEST_PROMPT,
    default_context_window,
    default_max_output,
    list_endpoint_models,
    preset_name_for,
)
from .model_vision import (
    ImageSupport,
    enable_vision_persistence,
    image_support,
    judged_slug,
    process_vision_store,
    vision_key,
)
from .net_log import name_hosts as name_log_hosts
from .notify.discord import schedule as schedule_discord_notify
from .notify.ntfy import schedule as schedule_ntfy_notify
from .notify.slack import schedule as schedule_slack_notify
from .notify.telegram import schedule as schedule_telegram_notify
from .older_history import history_part, offered
from .ollama import OllamaServer, Settled, settle_window, tier_changes
from .own_files import leave_out_old_log
from .peer_policy import PeerView, outbound_event, service_hosts
from .phone_alerts import NOBODY_WAITS, PhoneAlerts
from .phone_never import never_refusal
from .phone_permissions import (
    APPROVAL_SWITCHES,
    COMPUTER_USE,
    MCP_SERVERS,
    MODELS_AND_KEYS,
    UNATTENDED_RUNS,
    utc_now,
)
from .phone_permissions import (
    LABELS as PHONE_LABELS,
)
from .phone_store import PhoneStore, server_saved_summary, value_summary
from .phone_verbs import is_pure_pause
from .plan_review import answer as answer_plan
from .plan_review import keep_pinned_plan_visible, restore_pinned_plan, restored_plan_mode
from .policy import (
    PolicyConfig,
    add_rule,
    adopt_policy,
    load_skip_all,
    own_approvals,
    policy_from_mapping,
    propose_allow_tool,
    propose_always_allow,
    put_back_approvals,
    remove_rule,
    rule_summary,
    save_policy,
    save_skip_all,
    stricter_rule,
)
from .port_file import release_port_file
from .preset_apply import (
    effective_config,
    engine_refusal,
    no_model_refusal,
    preset_overrides,
)
from .preset_ready import check_presets
from .preset_write import (
    add_grok_preset,
    delete_preset,
    duplicate_preset,
    save_preset_label,
)
from .prompt_caching import as_asked, cache_prices, caching, find_rule, list_api
from .protocol import (
    AddGrokPreset,
    AddModel,
    AddPin,
    AgentBrowser,
    AgentBrowserFirstUse,
    AlertSeen,
    AlwaysAllow,
    AlwaysAllowTool,
    AnswerHeldAsks,
    AnswerQuestion,
    ApiKeyValidated,
    Approve,
    ApproveGrokPlan,
    ArchiveSession,
    Artifact,
    ArtifactChunk,
    ArtifactList,
    Attach,
    AutonomyStart,
    BrowserImportFileDelete,
    BrowserLoginRemove,
    BrowserLoginsImport,
    BrowserLoginsList,
    Cancel,
    CancelPairing,
    CardState,
    CharterDocument,
    ChatPermissions,
    ChatPermissionsChanged,
    ChatRecovered,
    CheckCuPermissions,
    CheckPresets,
    ClientMessageT,
    CloseWorktree,
    CodeFeed,
    CommandEntry,
    CommandList,
    CompactContext,
    ConfigEditor,
    ConfigValueRejected,
    ContextPinEntry,
    ContextPins,
    ContinueWithBackup,
    CreateRule,
    CredentialSummary,
    CuKillState,
    CuPermissions,
    CuSession,
    DaemonEvent,
    DataBackupDone,
    DataBackupPlan,
    DecideFolderTrust,
    DeleteApiKey,
    DeleteCredential,
    DeleteJob,
    DeleteJobTemplate,
    DeleteMcpSecret,
    DeleteMcpServer,
    DeletePreset,
    DeleteSession,
    Deny,
    DenyVerify,
    DesignHit,
    DesignHitBox,
    DesignHitTest,
    Detach,
    DiagnosticCheck,
    DiagnosticsReport,
    DismissScheduleProposal,
    Drain,
    DrainResult,
    DuplicatePreset,
    EditRule,
    EmailNotifyState,
    EndpointModel,
    EndpointModels,
    EndSession,
    EndWait,
    ExportAudit,
    ExportUsage,
    ExtractAttachment,
    FocusWindow,
    ForkFrom,
    FreeUpUndo,
    GetAuditRows,
    GetCharter,
    GetCodeFeed,
    GetConfigEditor,
    GetHooks,
    GetInstructionStack,
    GetPresetRoles,
    GetSessionJobSource,
    GetSetupState,
    GetUndoSize,
    GetUsage,
    GithubConnect,
    GithubConnectorState,
    GithubDisconnect,
    GithubStatus,
    GoalCheck,
    GoogleConnect,
    GoogleConnectorState,
    GoogleDisconnect,
    GoogleStatus,
    GrokExtension,
    GrokExtensions,
    GrokMode,
    GrokSessionEntry,
    GrokSessionList,
    HandshakeError,
    ImportMcpServers,
    InstallReadAloud,
    InstructionFileEntry,
    InstructionFiles,
    JobDraftReply,
    JobEntry,
    JobList,
    JobRunEntry,
    JobRuns,
    JobTemplateEntry,
    JobTemplates,
    ListArtifacts,
    ListCommands,
    ListEndpointModels,
    ListGrokExtensions,
    ListGrokSessions,
    ListInstructions,
    ListJobRuns,
    ListJobs,
    ListJobTemplates,
    ListMemory,
    ListPins,
    ListPolicyRules,
    ListSessions,
    LoadHistory,
    LogTrimmed,
    McpExcludedToolSummary,
    McpImportPreview,
    McpImportServer,
    McpImportValue,
    McpServerSummary,
    MemoryAccept,
    MemoryEdit,
    MemoryFileEntry,
    MemoryFiles,
    MemoryProposal,
    MemoryProposalDecision,
    MemoryReject,
    MicrosoftConnect,
    MicrosoftConnectorState,
    MicrosoftDisconnect,
    MicrosoftStatus,
    ModelTested,
    MoveSession,
    NewSession,
    OpenArtifact,
    OpenInTerminal,
    OpenResult,
    OpenWorkspace,
    PairingCompleted,
    ParseJob,
    PhoneChange,
    PhonePermissionLapsed,
    PhonePermissionState,
    PlanDataBackup,
    PlanSupportBundle,
    PolicyRules,
    PresetReadiness,
    PresetRoles,
    PreviewMcpImport,
    PreviewRestoreFiles,
    ProviderRetry,
    ReachServer,
    ReadAloudAudio,
    ReadAloudInfo,
    ReadAloudRequest,
    ReadAloudState,
    ReadArtifactChunk,
    RefreshModelCards,
    RemoteDeviceSummary,
    RemovePin,
    RemoveQueued,
    RemoveRemoteDevice,
    RemoveRule,
    RenameSession,
    ReplayDone,
    ResetConfigValue,
    ResetCuPermissions,
    RestoreFiles,
    RestoreJob,
    RestoreLastGoodConfig,
    Resume,
    RetryTurn,
    ReviewPlan,
    RevokeFolderTrust,
    RevokePolicyRule,
    RotateRemoteToken,
    RunDiagnostics,
    RunGrokCommand,
    RunJob,
    RunVerify,
    SaveCharter,
    SaveJob,
    SaveJobTemplate,
    SaveMemory,
    SaveSupportBundle,
    ScanLocalServers,
    SearchSessions,
    SendQueued,
    ServerReached,
    SessionAttention,
    SessionEnding,
    SessionJobSource,
    SessionList,
    SessionSummary,
    SetApiKey,
    SetAwakeOnBattery,
    SetBrainEveryMessage,
    SetBranch,
    SetClosedSpace,
    SetConfigValue,
    SetCoworker,
    SetCredential,
    SetCuIndicators,
    SetCuKill,
    SetCuPolicy,
    SetDeviceTrust,
    SetEffort,
    SetEmailNotify,
    SetEngine,
    SetFast,
    SetGrokMode,
    SetJudgments,
    SetLoadGlobalMemory,
    SetMcpSecret,
    SetMcpServer,
    SetPermissions,
    SetPhonePermission,
    SetPlan,
    SetPreset,
    SetPresetLabel,
    SetPromptCache,
    SetRemoteAttach,
    SetSessionPreset,
    SetSessionStar,
    SetSkipAllApprovals,
    SetSpendCap,
    SetTier,
    SetTierContextWindow,
    SetTierCredential,
    SetTierSlug,
    SetUltracode,
    SetupState,
    SetVoice,
    SetWorkspacePin,
    ShowTurnChanges,
    Shutdown,
    SplitSharedRole,
    StartAutonomy,
    StartPairing,
    SteeringAccept,
    SteeringEdit,
    SteeringReject,
    StopJob,
    StopReadAloud,
    StopTurn,
    StoreRecovered,
    SubmitLineComments,
    SupportBundleEntry,
    SupportBundlePlan,
    SupportBundleSaved,
    SwitchPreset,
    TaskList,
    TestedWindow,
    TestEmail,
    TestModel,
    TierCard,
    TierState,
    Transcribe,
    Transcript,
    TrustedFolder,
    TrustWorkspaceConfig,
    TurnComplete,
    TurnRetried,
    UndoSize,
    UsageExported,
    UsageReport,
    UsageRollup,
    UserMessage,
    UserMessageAccepted,
    UserTurn,
    ValidateApiKey,
    VerifyResult,
    WorkerStop,
    build_error,
    parse_client_message,
    scrub_wire_json,
)
from .protocol import BoundaryUpdate as BoundaryUpdateMsg
from .protocol import (
    SessionState as SessionStateEvent,
)
from .protocol import (
    TierSwitched as TierSwitchedEvent,
)
from .protocol import (
    ToolCall as ToolCallEvent,
)
from .protocol import (
    ToolResult as ToolResultEvent,
)
from .provider import (
    INVALID_API_KEY,
    ChatCompletionRequest,
    ChatMessage,
    ProviderClient,
    ProviderError,
    RetryConfig,
    auth_failure_message,
    content_as_text,
)
from .provider_refresh import RefreshingProvider, _close_client
from .questions import answer as answer_question
from .queued_messages import (
    keep_held_visible,
    messages_from_rows,
    missing_lines,
    nobody_paused,
    not_in_the_log,
    queue_rows,
    restore_queue,
    waited_between_turns,
)
from .read_aloud import ReadAloud
from .refused_store import REFUSED_FILE
from .remote_attach import (
    bind_spec_when_enabled,
    load_remote_attach,
    load_remote_port,
    save_remote_attach,
    save_remote_port,
)
from .remote_auth import is_loopback_host
from .remote_devices import (
    MAX_DEVICES,
    PAIRING_FILE_UNAVAILABLE_MESSAGE,
    PairingCodes,
    RemoteDeviceRegistry,
    pairing_code_event,
)
from .replay_frames import replay_parts
from .request_adapt import RefusedSettings
from .rewind_handlers import preview_restore, restore_files
from .router import TierRouter
from .sandbox import Enforcement, egress, git_outside, space_folders
from .sandbox import current_status as sandbox_status
from .sandbox import reprobe as sandbox_reprobe
from .sandbox.proxy import EgressDecision
from .scheduler.calendar_path import CalendarPathError, require_calendar_file
from .scheduler.chain import require_chain
from .scheduler.chat_source import SessionScheduleSource, session_schedule_source
from .scheduler.cut import (
    forget_cut_runs,
    job_of_chat,
    join_cut_runs,
    run_chats,
    take_cut_runs,
    works_in,
)
from .scheduler.edit import apply_job_edit, back_to_asking, lost_leave
from .scheduler.history import JobRun, list_runs
from .scheduler.models import (
    DeliverTo,
    Job,
    JobDraft,
    JobValidationError,
    local_next_run,
    validate_draft,
)
from .scheduler.park import drop_parked, follow_parked, revive_parked
from .scheduler.pin import ScheduledPin, pinned_engine, require_known_preset
from .scheduler.proposals import JobChange
from .scheduler.proposals import expire_restored as expire_restored_schedule
from .scheduler.proposals import settle as settle_schedule
from .scheduler.runner import (
    InFlight,
    RecordingDeliver,
    TurnResult,
    begin_manual_run,
    channel_notify,
    run_due_jobs,
    run_manual_job,
    run_turn_on_daemon,
)
from .scheduler.runner import SendFn as NotifySendFn
from .scheduler.store import (
    delete_job,
    get_job,
    list_jobs,
    restorable_jobs,
    restore_job,
    save_job,
    unreadable_jobs,
)
from .scheduler.store import recovery as jobs_recovery
from .scheduler.templates import (
    TemplateDraft,
    TemplateError,
    TemplateView,
    delete_template,
    list_templates,
    save_template,
)
from .scheduler.templates import (
    saved_by_newer as templates_saved_by_newer,
)
from .scheduler.workspace import require_folder, resolve_workspace_name
from .sent_files import SentFiles, read_chunk
from .session import (
    TERMINAL_STATES,
    QueuedUserMessage,
    Session,
    SessionEventLog,
    SessionRegistry,
    SessionRunner,
)
from .session_goal import keep_goal_visible, restore_goal
from .session_index import SessionIndex
from .session_lifecycle import (
    BUSY_CODE,
    apply_workspace_config,
    archive_session,
    boundary_update_event,
    config_source,
    delete_session,
    finish_deletions,
    folder_trust_local,
    follow_sandbox_defaults,
    move_session,
    reload_session_boundary,
    reload_session_policy,
    rename_session,
)
from .session_persist import (
    AppendResult,
    LoadedSession,
    LogTail,
    LogUnreadError,
    RebuiltConversation,
    SessionPersist,
)
from .session_search_handler import search_sessions_reply
from .session_stars import load_session_stars, save_session_stars
from .session_store import SessionRecord, SessionStore
from .shown_artifacts import ShownArtifacts
from .shutdown_budget import (
    ShutdownBudget,
    install_posix_shutdown_signals,
    remove_posix_shutdown_signals,
)
from .shutdown_phases import ShutdownPhases
from .speech import transcribe as transcribe_speech
from .start_heartbeat import StartHeartbeat
from .stay_awake import StayAwake, is_asking, is_working
from .stay_awake import write_setting as write_stay_awake
from .steering_proposals import decide as decide_steering
from .steering_proposals import expire_restored as expire_restored_steering
from .store_recovery import (
    Recovery,
    drop_unfinished,
    keep_untold,
    kept_count,
    kept_files,
    load_untold,
)
from .tailscale_bind import InterfaceEnumerator, resolve_remote_bind
from .task_list import keep_task_list_visible, log_task_list, restore_task_list
from .telegram_alerts import ASKS, TelegramAlerts
from .tools import ToolDispatcher, create_registry, register_builtin_handlers
from .tools.session_search import SessionRecall
from .turn_attachments import turn_attachments
from .turn_place import (
    GOES_ON,
    TurnFile,
    asks_again,
    close_unasked_approvals,
    count_cut,
    count_time,
    cut_reply,
    fits,
    take_up,
)
from .turn_result import open_result, show_changes
from .turn_retry import last_turn
from .turn_seal import (
    INTERRUPTED_BY_RESTART,
    REVIEW_CUT_BY_RESTART,
    SHUTDOWN_REASON,
    TASK_CANCELLED,
    cut_calls,
    open_review,
    open_turn,
    repair_cut_conversation,
)
from .turn_wait import wake
from .undo_keeper import UndoKeeper
from .undo_store import close_all as close_undo_stores
from .voice import (
    MAX_AUDIO_BYTES,
    VoiceError,
    transcribe_audio,
)
from .worker_restore import calls_left_open, close_calls, restore_workers
from .worker_turn import inject_worker_notes
from .workspace_pins import load_workspace_pins, save_workspace_pins
from .workspace_trust import (
    TrustStore,
    UntrustedConfigError,
    read_view,
    same_workspace,
    trusted_imports,
)
from .worktree import CHECK_OUT_LIMIT, SessionWorktree, WorktreeError
from .worktree_config import config_home, refresh_config, same_config_folders
from .worktree_results import names_to_tick
from .worktree_session import (
    WorktreeCheckLacks,
    WorktreeHasChanges,
    bring_back,
    discard,
    finish_checkout,
    open_worktree,
    record_root,
    settle,
    start_setup,
    state_event,
    workspace_settings,
    worktree_folder,
)
from .worktree_session import close as close_worktree
from .worktree_session import info as worktree_info
from .ws import WebSocketServer

#: PERF-02: log events that add text to the search index.
_INDEXED_KINDS = frozenset(
    {"user_turn", "assistant_delta", "assistant_retract", "conversation_reset"}
)

# A chat in one of these cannot go on without the person (TD-5523).
_WAITS_FOR_PERSON = frozenset({"awaiting_approval", "paused"})
# What the person says to a card, a question or a plan.
_Allows = Approve | AlwaysAllow | AlwaysAllowTool
_CardAnswer = Approve | Deny | AlwaysAllow | AlwaysAllowTool | AnswerQuestion | ReviewPlan
# How an open turn goes on after a restart: its work, or its wait for the model server.
GoesOn = Literal["works", "waits"]
# Tools whose call lasts as long as the helpers it runs.
_RUNS_HELPERS = frozenset({"delegate", "workflow"})
# How long a pushed session list waits for more changes to join it.
_LIST_PUSH_SECONDS = 0.05
# After a deleted chat's words could not be taken out of the search file: how long
# until the next try, twice as long after each, and the longest (TD-5606).
_WORDS_AGAIN_S = 60.0
_WORDS_AGAIN_MAX_S = 3600.0
# Of a quit's 5 s, what closing the search file keeps for itself: taking those words
# out gives up so long before the end, and the next start does it (TD-5606).
_INDEX_CLOSE_S = 1.0
# A replay sent event by event lets the other chats have their turn after this
# many (TD-5578): some 5 ms of the engine's time.
_REPLAY_TURN = 100

log = get_logger("tstd.daemon")


def _code_feed_wire(feed: CodeFeed) -> str:
    """One code_feed frame, scrubbed (TD-5440). Blocking: run in a thread."""
    return wire_frame(feed)


_R = TypeVar("_R")

#: Seconds after start before the first background card refresh (TD-5197):
#: revived sessions and the first turns go first.
#: How often the daemon checks the computer-use stop-file (TD-5223).
CU_STOP_POLL_SECONDS = 1.0
#: In the data folder, empty: the person was told once that the agent uses their browser.
BROWSER_TOLD_FILE = "browser-told"

CARD_REFRESH_FIRST_DELAY = 30.0
#: How long a chat has had no new turn when its notes are proposed (TD-5581).
MEMORY_QUIET_SECONDS = 30 * 60.0
#: Seconds in an hour, a name so a test can shrink ``every_hours``.
CARD_REFRESH_HOUR = 3600.0
#: Seconds one key test may take (TD-5200). The daemon answers a window's
#: messages one at a time, so a probe left to the provider's own timeouts
#: (connect 30 s, read 120 s, retried three times) held every later message
#: from that window for minutes. Under the window's 30-second wait, so the
#: test ends with the daemon's verdict rather than the window giving up.
KEY_TEST_LIMIT_S = 20.0
#: What Settings calls each value an automatic refresh can change.
_CARD_FIELD_NAMES = {
    "slug": "model name",
    "input_price": "input price",
    "output_price": "output price",
    "cache_read_price": "cache price",
    "cache_write_price": "cache write price",
    "context_window": "context",
    "max_output_tokens": "reply limit",
}

# The doctor's api_key verdict when the active preset sends no key (TD-1801).
_KEYLESS_KEY_ROW = DiagnosticCheck(
    name="api_key",
    status="skip",
    detail="not needed — the active preset runs on a local endpoint",
)

# How many buckets of each kind the usage view is sent (TD-1706). Enough
# history to see a trend, bounded so a year-old audit database does not
# put thousands of rows on the socket for a panel showing a dozen.
_USAGE_LIMITS: dict[UsageBucket, int] = {"session": 25, "day": 30, "week": 12}

# Why a compaction on request was refused (TD-5109), in the window's words.
_COMPACT_REFUSALS: dict[str, str] = {
    "turn_in_progress": "A turn is running. Compact when it finishes, or stop it first.",
    "nothing_to_compact": "Nothing to compact yet. Only the latest turn is in the conversation.",
    "user_turn_compacted": "That message is already inside a summary. Summarize from a later one.",
    "user_turn_not_found": "That message is not in this conversation.",
    "compaction_in_progress": "A compaction is already running. It will finish on its own.",
    "compaction_failed": "Compaction failed. The conversation is unchanged; try again.",
    "compaction_stopped": "Compaction stopped. The conversation is unchanged.",
}

# Why an edit (``fork_from``) or a branch switch (``set_branch``) was refused
# (TD-5147). A message folded into a summary is gone from the model's
# context, so it can no longer be edited or switched to another version.
# The way out names something the user can always do: after "Summarize from
# here" the summary runs to the end, so there is no later message to edit
# (TD-5158).
_BRANCH_REFUSALS: dict[str, str] = {
    "turn_in_progress": "A turn is running. Edit or switch when it finishes, or stop it first.",
    "empty_content": "An edited message can't be empty.",
    "user_turn_compacted": (
        "That message was folded into a summary to free up context, so it can't be "
        "edited or switched any more. Send a new message to carry on from the summary."
    ),
    "user_turn_not_found": "That message is not in this conversation.",
    "branch_not_found": "That version of the message is no longer available.",
    "session_busy": (
        "This session is restoring files or closing its worktree. Edit or switch when that is done."
    ),
}

# Why the failed last turn was not run again (``retry_turn``, TD-5530).
_RETRY_REFUSALS: dict[str, str] = {
    "turn_in_progress": "This chat is already running a turn.",
    "retry_unsupported": (
        "Grok Build keeps its own copy of this chat and cannot run a message again. "
        "Send the message again."
    ),
    "nothing_to_retry": "The last message in this chat did not fail, so there is nothing to retry.",
}


def _window_says(window: Sequence[DaemonEvent], event: DaemonEvent) -> bool:
    """Whether the newest *window* event of *event*'s type says what *event* says.

    The window's copy was scrubbed when it was logged, so *event* is
    compared scrubbed too. When each was logged (``seq``, ``ts``, TD-5457)
    is not what it says.
    """
    for logged in reversed(window):
        if logged.type == event.type:
            fresh = redact_structure(event.model_dump(exclude={"seq", "ts"}))
            return bool(logged.model_dump(exclude={"seq", "ts"}) == fresh)
    return False


def _folder_busy_refusal(session: Session, msg_type: str, **extra: Any) -> str | None:
    """``session_busy`` while a restore or worktree close rewrites the folder (TD-5161).

    Every path that starts a turn from a person's click checks it, not
    only ``user_message``: a turn started then would write into the folder
    being restored, or one about to be deleted.
    """
    if session.folder_busy is None:
        return None
    return build_error(
        "session_busy",
        f"This session is {session.folder_busy}. Send it again when that is done.",
        session_id=session.id,
        in_reply_to=msg_type,
        **extra,
    )


async def _missing_folder_refusal(session: Session, msg_type: str) -> str | None:
    """``workspace_missing`` when the chat's folder was moved or deleted (ERRORS-02).

    A turn would recreate the old path and write into an empty ghost.
    """
    folder = session.workspace_path
    if not folder or await asyncio.to_thread(Path(folder).is_dir):
        return None
    return build_error(
        "workspace_missing",
        f"This chat's folder is gone: {folder}. "
        "If it moved, use Move in the chat's menu in the sidebar to point "
        "it at the new place. The message was not sent.",
        session_id=session.id,
        in_reply_to=msg_type,
    )


def _comment_ids(msg: object) -> list[str] | None:
    """The line comment ids a ``submit_line_comments`` carried, else None."""
    if isinstance(msg, SubmitLineComments):
        return [comment.id for comment in msg.comments]
    return None


def _refused_frame(raw: str) -> tuple[str | None, list[str] | None]:
    """Best effort: the type, and any line comment ids, of a frame that failed to parse."""
    try:
        frame = json.loads(raw)
    except (ValueError, RecursionError):
        return None, None
    if not isinstance(frame, dict) or not isinstance(frame.get("type"), str):
        return None, None
    kind: str = frame["type"]
    comments = frame.get("comments")
    if kind != "submit_line_comments" or not isinstance(comments, list):
        return kind, None
    ids = [c["id"] for c in comments if isinstance(c, dict) and isinstance(c.get("id"), str)]
    return kind, ids


def _name_refused(reply: str | None, message_id: str) -> str | None:
    """*reply* to a user_message, naming the message when it is a refusal (TD-5508).

    Here rather than at each refusal: every way a send is refused, the paired
    computer that is out of reach included, answers through one place.
    """
    if reply is None:
        return None
    frame = json.loads(reply)
    if frame.get("type") != "error":
        return reply
    return json.dumps({**frame, "message_id": message_id})


#: Messages about a chat that its row in the list answers (TD-5605).
_ROW_ONLY = (ArchiveSession, DeleteSession, RenameSession, SetSessionStar)

#: Forms whose text the window keeps until the engine has taken it (TD-5537),
#: the two other steps a failed turn's card waits for (TD-5530), a new chat or
#: a folder's, whose message box waits for it (TD-5527, TD-5547), and the two
#: whose window takes a ``setup_state`` only by its name (TD-5574, TD-5605).
_FORMS = frozenset(
    {
        "add_model",
        "import_mcp_servers",
        "new_session",
        "open_workspace",
        "save_job",
        "save_job_template",
        "set_api_key",
        "set_closed_space",
        "set_credential",
        "set_email_notify",
        "set_engine",
        "set_mcp_secret",
        "set_mcp_server",
        "set_spend_cap",
        "set_tier_context_window",
        "set_tier_slug",
        "set_voice",
        "switch_preset",
    }
)


#: Messages that write config.yaml. What was changed in the file outside the
#: app is loaded first, so the reload after the write does not pass it off as
#: known (TD-5536). The Configuration page does it itself, to say so.
_WRITES_CONFIG = frozenset(
    {
        "add_grok_preset",
        "add_model",
        "delete_credential",
        "delete_mcp_secret",
        "delete_mcp_server",
        "delete_preset",
        "duplicate_preset",
        "import_mcp_servers",
        "refresh_model_cards",
        "remove_remote_device",
        "set_api_key",
        "set_awake_on_battery",
        "set_closed_space",
        "set_brain_every_message",
        "set_credential",
        "set_email_notify",
        "set_engine",
        "set_judgments",
        "set_mcp_secret",
        "set_mcp_server",
        "set_preset",
        "set_preset_label",
        "set_prompt_cache",
        "set_tier_context_window",
        "set_tier_credential",
        "set_tier_slug",
        "set_voice",
        "split_shared_role",
        "switch_preset",
        "test_model",
    }
)


def _name_form(reply: str | None, kind: str) -> str | None:
    """*reply* to a form, naming the form it answers (TD-5537).

    One place, as in ``_name_refused``: every refusal, a policy's included,
    must reach the form that is waiting for it. A ``setup_state`` is named
    too: the same event is pushed when something else changes, and a key
    that replaces a stored one looks stored in every one of them.
    """
    if reply is None:
        return None
    frame = json.loads(reply)
    if frame.get("type") not in ("error", "setup_state") or frame.get("in_reply_to"):
        return reply
    return json.dumps({**frame, "in_reply_to": kind})


def _refused_value(error: ConfigError) -> str:
    """A refused setting, naming the field at fault when the error does."""
    return build_error("bad_request", str(error), fields=_at_fault(error))


def _at_fault(error: ConfigError) -> dict[str, str] | None:
    return {error.field: sentence(str(error))} if error.field else None


def _name_log_hosts(config: ModelConfig) -> None:
    """LIVE2-01: the request log names a configured key's host by the key's name."""
    hosts: dict[str, str] = {}
    for cred in config.credentials.values():
        host = urlsplit(cred.base_url).hostname if cred.base_url else None
        if host:
            hosts[host] = cred.name
    name_log_hosts(hosts)


def _snapshot_slugs(config: ModelConfig) -> dict[str, dict[str, str | None]]:
    """Every preset's slugs as configured, captured before discovery runs.

    ``resolve_tier_slugs`` fills unset slugs *in place* (TD-1805), so after
    one probe a loopback tier carries a tag that was never in the file. The
    settings screen must not show that as the configured value: the field
    would look set, and saving it would pin a model the user deliberately
    left for the endpoint to choose.

    Plain strings, taken at the moment a config is adopted. ``model_copy`` is
    shallow — a copied config shares its tier objects with the original, and
    so shares their mutations — so copying the config is not a snapshot and
    this cannot be derived from ``self.config`` later (TD-1703).
    """
    return {
        name: {tier: cfg.slug for tier, cfg in preset.tier_map().items()}
        for name, preset in config.presets.items()
    }


@dataclass
class DaemonState:
    """Mutable state tracked by the daemon."""

    started_at: float = field(default_factory=time.time)
    active_sessions: int = 0

    @property
    def uptime(self) -> float:
        return time.time() - self.started_at


# How often a drain looks at the open turns, and how long shutdown lets
# them finish before it cancels them (TD-5023).
DRAIN_POLL_SECONDS = 0.2
SHUTDOWN_SETTLE_SECONDS = 1.5

#: So long, once no turn works any more, a quit empties the databases' logs, for which it waits
#: for the disk. After it they stay as they are (``sqlite_close.py``, TD-5603).
QUIT_EMPTIES_LOGS_SECONDS = 0.5

DRAINING_MESSAGE = (
    "TST Desk is about to restart. Your message was not sent; send it again in a few seconds."
)
# Every message that starts a new turn on this computer. A drain hold
# refuses them all, since the restart would cut the turn. Approve, deny,
# stop and resume only let an open turn finish, so they still pass.
_TURN_STARTS = (
    UserMessage,
    SubmitLineComments,
    SendQueued,
    ForkFrom,
    RetryTurn,
    AnswerHeldAsks,
    RunGrokCommand,
    ApproveGrokPlan,
    StartAutonomy,
    RunJob,
)
#: Those of them that an update's hold takes (TD-5603): the chat has the message, and its
#: turn begins after the restart, or when none comes.
_TAKEN_BETWEEN_STEPS = (UserMessage, SubmitLineComments, SendQueued, ForkFrom, RetryTurn)


def _works(sess: Session) -> bool:
    """A quit now would cut a step of the chat's turn, or a copy being merged back (TD-5605)."""
    return sess.folder_busy is not None or sess.in_a_step


def _stops(sess: Session) -> bool:
    """:func:`_works`, or a turn that was stopped has yet to end, wherever it stood (TD-5603)."""
    return _works(sess) or sess.is_stopping


def _busy_now(sess: Session) -> bool:
    """:func:`_works`, or a model call beside the chat's turns that nothing makes again:
    a review, ``/compact``, the summary for the memory (TD-5603)."""
    return _works(sess) or sess.review_in_flight or sess.side_work_in_flight


def _parent_alive(pid: int) -> bool:
    """Return True if the process with the given PID is alive.

    Used by the orphan-prevention watchdog. Kept cross-platform even though
    this story exercises macOS only:
      - POSIX: ``os.kill(pid, 0)`` probes liveness without signalling.
      - Windows: a limited OpenProcess probe (best-effort).
    """
    if os.name == "nt":
        return _win_parent_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Exists but not ours — still alive.
        return True
    return True


def _win_parent_alive(pid: int) -> bool:
    """Probe a Windows process with a limited-query handle (best-effort).

    OpenProcess alone is not enough: a dead process's object persists while
    any handle to it is open, so the open succeeding does not mean the
    process lives.  GetExitCodeProcess distinguishes — anything other than
    STILL_ACTIVE (259) means the process has exited.
    """
    try:
        import ctypes

        # ``ctypes.windll`` exists only on Windows and is absent from mypy's
        # POSIX stubs; getattr keeps one spelling clean on every platform.
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return True  # unreachable — caller gates on os.name == "nt"
        process_query_limited = 0x1000
        still_active = 259
        handle = windll.kernel32.OpenProcess(process_query_limited, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True  # query failed — assume alive rather than orphan the session
            return exit_code.value == still_active
        finally:
            windll.kernel32.CloseHandle(handle)
    except Exception:
        # Degrade to "alive" so a watchdog bug never spuriously kills us.
        return True


_TLS_HOSTS = 6


def _tls_row(
    results: list[network_trust.TlsResult],
    problems: Sequence[str] = (),
    skipped: int = 0,
) -> DiagnosticCheck:
    """One Doctor row for the network settings and the hosts reached over TLS (TD-5424)."""
    more = f" ({skipped} more not checked)" if skipped else ""
    if problems:
        return DiagnosticCheck(
            name="tls",
            status="fail",
            detail="; ".join(problems),
            fix="Point network.ca_file in config.yaml at a PEM file of certificates.",
        )
    if not results:
        return DiagnosticCheck(name="tls", status="skip", detail="no hosted model set up")
    bad = [r for r in results if r.certificate]
    unreachable = [r for r in results if not r.ok and not r.certificate]
    if bad:
        return DiagnosticCheck(
            name="tls",
            status="fail",
            detail="; ".join(r.detail for r in bad) + more,
            fix="Add your organisation's root certificate to this computer's certificate store, "
            "or set network.ca_file in config.yaml to a PEM file that holds it.",
        )
    if unreachable:
        return DiagnosticCheck(
            name="tls",
            status="warn",
            detail="; ".join(r.detail for r in unreachable) + more,
            fix="If your network needs a proxy, set network.proxy in config.yaml.",
        )
    hosts = ", ".join(r.host for r in results)
    return DiagnosticCheck(
        name="tls", status="ok", detail=f"certificates trusted for {hosts}{more}"
    )


def _check_sandbox() -> DiagnosticCheck:
    """The shell sandbox's backend and level, probed afresh (TD-5294).

    Machine-level and off by default, so "cannot run here" is a skip that
    says why, not a failure; a workspace that turns it on is refused per
    command with the same reason.
    """
    status = sandbox_reprobe()
    if status.enforcement is Enforcement.FULL:
        return DiagnosticCheck(
            name="closed_space", status="ok", detail=f"{status.backend}: full, every promise held"
        )
    if status.enforcement is Enforcement.PARTIAL:
        return DiagnosticCheck(
            name="closed_space",
            status="warn",
            detail=f"{status.backend}: partial. {status.gap_text()}. "
            "Commands still run in it, but none runs without asking",
        )
    return DiagnosticCheck(
        name="closed_space", status="skip", detail=f"cannot run here: {status.unavailable}"
    )


def _check_git() -> DiagnosticCheck:
    """git reachable on PATH (TD-1104). Runs in a worker thread."""
    path = shutil.which("git")
    if path is None:
        fix = (
            "Install Xcode Command Line Tools (`xcode-select --install`)."
            if sys.platform == "darwin"
            else "Install git and make sure it is on PATH."
        )
        return DiagnosticCheck(name="git", status="fail", detail="git not found on PATH", fix=fix)
    try:
        proc = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=5, check=False
        )
        version = proc.stdout.strip() or "version unknown"
    except (OSError, subprocess.TimeoutExpired):
        version = "version probe failed"
    return DiagnosticCheck(name="git", status="ok", detail=f"{version} ({path})")


def _shipped_typesafe_base_url() -> str:
    """The TypeSafe API URL from the shipped default config (package data).

    §2.3: remote destinations live in config, never as source literals —
    and the shipped config.yaml is data.  Used to backfill configs written
    before the judgments section existed (TD-708).
    """
    import yaml

    from .config import default_config_yaml

    data = yaml.safe_load(default_config_yaml())
    judgments = data.get("judgments") if isinstance(data, dict) else None
    url = judgments.get("typesafe_base_url") if isinstance(judgments, dict) else None
    return url.strip() if isinstance(url, str) else ""


#: What Settings says when config.yaml was deleted while the daemon runs.

#: The connection whose message is being handled, or None outside a handler.
_ANSWERING: ContextVar[object | None] = ContextVar("tstd_answering", default=None)
#: A list the reply shares with the other windows, before and after its scrub:
#: with many chats the scrub is nearly all a list costs (TD-5569).
_SCRUBBED: ContextVar[tuple[str, str] | None] = ContextVar("tstd_scrubbed", default=None)
#: The settings the other windows need not be told after this message: they were
#: during it, or it changed nothing (TD-5574).
_SETUP_TOLD: ContextVar[SetupState | None] = ContextVar("tstd_setup_told", default=None)

#: A reply at least this long is scrubbed on a worker thread (TD-5446). A
#: reply under it holds the event loop for about 3 ms at most; a thread's
#: round trip costs about 50 microseconds.
SCRUB_OFF_LOOP_CHARS = 16 * 1024


#: The line under the label of the entry "Add Grok to your models" writes (TD-5258).
GROK_PRESET_DESCRIPTION = "The Grok CLI, with its own model"


def _probe_grok(configured: str) -> tuple[Path | None, bool]:
    """PATH / configured binary probe. Never a credential."""
    try:
        path = find_grok_binary(configured)
    except GrokEngineError:
        return None, False
    return path, True


def _check_grok(configured: str, engine_kind: str) -> DiagnosticCheck:
    """Grok CLI reachable when the grok engine is in play, else skip."""
    try:
        path = find_grok_binary(configured)
    except GrokEngineError as exc:
        if engine_kind != "grok":
            return DiagnosticCheck(
                name="grok_cli",
                status="skip",
                detail="not using the grok engine",
            )
        return DiagnosticCheck(
            name="grok_cli",
            status="fail",
            detail=exc.message,
            fix="Install Grok Build and run `grok login`.",
        )
    return DiagnosticCheck(name="grok_cli", status="ok", detail=str(path))


def _check_writable(workspace: Path) -> DiagnosticCheck:
    """The workspace accepts a file (TD-1104). Runs in a worker thread.

    Rows travel the wire and the UI's copy-to-clipboard report, so the
    detail names the workspace by its basename — never an absolute path.
    """
    try:
        with tempfile.NamedTemporaryFile(dir=workspace, prefix=".tstd-probe-", delete=True):
            pass
    except OSError as e:
        return DiagnosticCheck(
            name="workspace",
            status="fail",
            detail=f"{workspace.name} is not writable: {e.strerror or e}",
            fix="Fix the folder's permissions or open a different workspace.",
        )
    return DiagnosticCheck(name="workspace", status="ok", detail=f"{workspace.name} is writable")


def _relativize_paths(text: str, workspace: Path) -> str:
    """Keep absolute local paths out of diagnostics rows (TD-1104).

    Import issues embed resolved (symlink-normalized) absolute paths; rows
    travel the wire and end up in the copy-to-clipboard report, so
    workspace paths become relative and home paths become ``~/…`` — still
    enough to locate the file. The workspace prefix is replaced first (it
    usually sits under home, and the longer prefix must win).

    Both spellings of each prefix are replaced: the one the caller holds and
    the resolved one. On macOS ``/var`` and ``/tmp`` are symlinks into
    ``/private``, so an error raised with the given path never contains the
    resolved one (TD-5187).
    """
    for prefix, replacement in (
        *((root, "") for root in _spellings(workspace)),
        *((home, f"~{os.sep}") for home in _spellings(Path.home())),
    ):
        text = text.replace(f"{prefix}{os.sep}", replacement)
    return text


def _spellings(path: Path) -> list[str]:
    """*path* as given and resolved, longest first so it wins a shared prefix."""
    forms = {str(path), str(path.resolve())}
    return sorted(forms, key=len, reverse=True)


def _approved_import_allowlist(workspace: str | Path, trust: TrustStore) -> frozenset[Path]:
    """Durable external-import allowlist for read-only inspectors (TD-505).

    Denied imports are session-scoped by design, so inspectors forward only
    the persisted set — a denied path correctly reads as "would prompt on a
    new session".  A malformed config yields an empty allowlist rather than
    failing the inspection, and so does an untrusted one (TD-5113).
    """
    try:
        return trusted_imports(workspace, trust)
    except ConfigError:
        return frozenset()


def _session_model_config(session: Session, fallback: ModelConfig) -> ModelConfig:
    """The catalog snapshot this session is actually calling (TD-1721)."""
    return session.config if session.config is not None else fallback


def _active_tier(session: Session, config: ModelConfig) -> TierConfig | None:
    """The tier the session's next call goes to, credential host applied."""
    if session.router is None:
        return None
    return effective_tier(config, session.router.active_tier, cu_heavy=session_is_cu_heavy(session))


def _active_tier_vision(session: Session, config: ModelConfig) -> ImageSupport:
    """Whether the active tier accepts image attachments, and why (TD-4705, TD-5435)."""
    tier_cfg = _active_tier(session, config)
    if tier_cfg is None:
        return ImageSupport(False, "none")
    return image_support(config, tier_cfg)


def _turn_mark(event: TurnComplete) -> Literal["failed", "cut_off", "needs_you"] | None:
    """What a turn that ended leaves on its chat's row until somebody opens it (TD-5523)."""
    if event.failed:
        return "cut_off" if event.error_code == INTERRUPTED_BY_RESTART else "failed"
    if event.card is not None and event.card.wakes:
        return None  # it goes on by itself (TD-5602)
    # Whatever its card calls it (TD-5607): work that is done stays quiet, the rest wants a look.
    wants_a_look = event.card is not None and event.card.state not in ("unchecked", "done")
    return "needs_you" if wants_a_look or event.outcome == "needs_you" else None


def _turn_ending(event: TurnComplete) -> SessionEnding | None:
    """How the turn ended, for the row's word; None when it ended well (TD-5522)."""
    # Never ``failed``: the person ended it (TD-5574). With a card it was good enough (TD-5601).
    if event.error_code == "stopped" and event.card is None:
        return "stopped"
    return _turn_mark(event)


def _job_entry(job: Job, in_flight: InFlight) -> JobEntry:
    """Wire shape for a persisted job. ``running`` is the in-flight guard, not disk."""
    return JobEntry(
        id=job.id,
        workspace=job.workspace,
        instruction=job.instruction,
        cadence=job.cadence,
        next_run=job.next_run,
        deliver_to=job.deliver_to,
        paused=job.paused,
        timezone=job.timezone,
        preset=job.preset,
        engine=job.engine,
        grace=job.grace,
        retries=job.retries,
        retry_delay=job.retry_delay,
        attempt=job.attempt,
        max_run=job.max_run,
        then=job.then,
        skip_calendar=job.skip_calendar,
        skip_match=job.skip_match,
        last_run=job.last_run,
        last_status=job.last_status,
        last_outcome=job.last_outcome,
        last_card=job.last_card,
        last_summary=job.last_summary,
        last_session_id=job.last_session_id,
        email_to=job.email_to,
        last_delivery=job.last_delivery,
        last_delivery_error=job.last_delivery_error,
        origin=job.origin,
        allow_skip_all=job.allow_skip_all,
        permissions=job.permissions,
        running=in_flight.running(job.id),
        stopping=in_flight.stopping(job.id),
    )


def _job_runs_event(job_id: str, runs: list[JobRun]) -> str:
    """Wire shape for one job's history, newest first as ``list_runs`` returns it."""
    return JobRuns(
        job_id=job_id,
        runs=[
            JobRunEntry(
                started_at=run.started_at,
                scheduled_for=run.scheduled_for,
                trigger=run.trigger,
                status=run.status,
                outcome=run.outcome,
                card=run.card,
                summary=run.summary,
                session_id=run.session_id,
                attempt=run.attempt,
                attempts=run.attempts,
                note=run.note,
                delivery=run.delivery,
                delivery_error=run.delivery_error,
            )
            for run in runs
        ],
    ).model_dump_json()


def _job_templates_event(views: list[TemplateView], *, saved_by_newer: bool = False) -> str:
    """Wire shape for built-in and user templates. Built-ins are listed first."""
    return JobTemplates(
        saved_by_newer=saved_by_newer,
        templates=[
            JobTemplateEntry(
                id=view.id,
                name=view.name,
                builtin=view.builtin,
                instruction=view.instruction,
                cadence=view.cadence,
                next_run=view.next_run,
                deliver_to=view.deliver_to,
                grace=view.grace,
                retries=view.retries,
                retry_delay=view.retry_delay,
                max_run=view.max_run,
                preset=view.preset,
                engine=view.engine,
                workspace=view.workspace,
                email_to=view.email_to,
            )
            for view in views
        ],
    ).model_dump_json()


def _store_recovered(row: Recovery) -> StoreRecovered:
    return StoreRecovered(
        store=row.store,  # type: ignore[arg-type]
        kept_as=row.kept_as,
        from_backup=row.from_backup,
        rebuilt=row.rebuilt,
        memory_only=row.memory_only,
    )


def _recovery_detail(event: StoreRecovered) -> str:
    """The Doctor row for one store that could not be read at start."""
    if event.store == "audit":
        if event.memory_only:
            return (
                "audit.db could not be opened (the data folder cannot be written); "
                "this run keeps its audit records in memory only."
            )
        return f"audit.db was damaged and kept as {event.kept_as}; a new audit log was started."
    if event.store not in ("sessions", "jobs"):  # TD-5569: a small file, which has no backup
        what = re.split(r"\.(?:damaged|unread|corrupt)-", event.kept_as)[0]
        then = "it starts anew"
        if event.store == "conversation":  # TD-5574
            then = "it was made again from the chat's log"
        return f"{what} could not be read and was kept as {event.kept_as}; {then}."
    name = "sessions.json" if event.store == "sessions" else "jobs.json"
    found = f"could not be read and was kept as {event.kept_as}" if event.kept_as else "was missing"
    return (
        f"{name} {found}. Read back from the "
        f"backup: {event.from_backup}; rebuilt from their folders: {event.rebuilt}."
    )


# TD-5419: what still works on a chat in a folder outside the policy's
# workspace roots: reading it, and removing or renaming its record. Nothing
# that runs in the folder or changes what is in it.
_OUTSIDE_ROOTS_OK = READ_ONLY_MESSAGES | {"delete_session", "rename_session", "archive_session"}


class Daemon:
    """Async daemon process with clean startup and shutdown.

    Usage:
        daemon = Daemon()
        await daemon.run()
    """

    def __init__(
        self,
        data_dir: Path | None = None,
        provider: ProviderLike | None = None,
        parent_pid: int | None = None,
        outlive: bool = False,
        notify_send: NotifySendFn | None = None,
        scheduler_tick: float = 15.0,
        interfaces: InterfaceEnumerator | None = None,
        shutdown_budget: ShutdownBudget | None = None,
        dial_policy: DialPolicy | None = None,
        start_heartbeat: StartHeartbeat | None = None,
    ) -> None:
        # TD-5396: the start count moves only when a start step finishes
        # (each store opened, each MCP server started, each chat revived),
        # so a step stuck on an await reads as a stall to the host.
        self.start_heartbeat = start_heartbeat
        self.data_dir = data_dir or user_data_dir()
        # TD-5427: why the desktop host relaunched its window, if it did.
        self._display_notice = display_notice.take()
        # UPGRADE-02: first, before any store opens. A folder a newer version
        # wrote is read-only for this process: nothing in it changes.
        found = stamped_format(self.data_dir)
        # A start since a version before the audit hash chain (or with an
        # unreadable stamp): the kept audit files it left go into the note,
        # once; audit.earlier-noted records that (TD-5420, rounds 5 and 6).
        self._earlier_format = found is None or found < DATA_FORMAT
        set_read_only(check_and_stamp(self.data_dir, self._version()))
        self.state = DaemonState()
        self._shutdown_event = asyncio.Event()
        self._shutdown_budget = shutdown_budget if shutdown_budget is not None else ShutdownBudget()
        # Why this process is stopping, for the "shutting down" line, and
        # the path that asked when the reason is a drain. The first request
        # wins (TD-5021).
        self._shutdown_reason: str | None = None
        self._shutdown_trigger: str | None = None
        #: Who asked to end all work with the engine (``shutdown`` with ``stop_work``, TD-5603).
        self._ends_work: Approver | None = None
        #: Until when a quit empties the databases' logs (``sqlite_close.py``).
        self._logs_until: float | None = None
        # Refuses new local turns during a drain and for all of shutdown
        # (TD-5023).
        self._drain = DrainHold()
        self._tasks: list[asyncio.Task[Any]] = []
        self._words_clearing: asyncio.Task[None] | None = None
        self.session_registry = SessionRegistry()
        self._session_store = SessionStore(self.data_dir)
        self._undo = UndoKeeper(
            self.data_dir,
            self._session_store,
            lambda: any(s.at_work for s in self.session_registry.all_sessions()),
        )
        drop_unfinished(self.data_dir)
        self._start_step("opened the chat list")
        set_title_lookup(self._session_title)
        # The path is this daemon's file, never the no-arg library cache.
        # A zero-arg test double still injects; a real loader is not caught
        # and retried against the default path (TD-4843).
        self.config_path = config_yaml_path(self.data_dir)
        carry_over_old_switch(self.data_dir, self.config_path)
        # The file as the daemon last read it: a different one was changed
        # outside the app (TD-5536). Taken before the load, so a change in
        # between is noticed later instead of missed; a first start's load
        # writes the file, so there is nothing to take before it.
        seen = file_version(self.config_path)
        # SETMODEL-04: a config.yaml that does not load never stops the start.
        self.config, self.config_trouble = load_with_recovery(cached_config, self.config_path)
        self._config_seen = seen or file_version(self.config_path)
        # Changes made outside were loaded, and no Configuration page said so yet.
        self._outside_untold = False
        self._start_step("read config.yaml")
        _name_log_hosts(self.config)
        # TD-5424: the OS certificate store, network.ca_file, network.proxy.
        network_trust.apply(self.config.network.ca_file, self.config.network.proxy)
        # TD-5422: audit.forward, handed to the audit store when it opens.
        self._audit_forward = AuditForward(self.data_dir, self.config.audit.forward)
        self._session_persist = SessionPersist(
            self.data_dir,
            log_max_events=self.config.session.log_max_events,
        )
        # Persist is awaited outside SessionEventLog's seq lock, so two
        # overlapping to_thread appends can take the file lock as 2 then 1
        # (Windows CI). One asyncio lock per session keeps jsonl in seq
        # order.
        self._event_persist_locks: dict[str, asyncio.Lock] = {}
        # TD-5129: the full-text index the rail and session_search read,
        # fed from the same redacted events events.jsonl gets.
        self._session_index = SessionIndex(self.data_dir)
        self._start_step("opened the chat index")
        self._artifacts = ArtifactStore(
            self._session_persist,
            known_session=lambda sid: self.session_registry.get(sid) is not None,
        )
        self._slug_snapshot = _snapshot_slugs(self.config)
        # TD-5269: one count per model server, shared across sessions.
        self._gates = EndpointGates(self.config.model_concurrency)
        # TD-5516: the settings each model refused, for every client built here.
        self._refused_settings = RefusedSettings(self.data_dir / REFUSED_FILE)
        # TD-5185: last model-card refresh per (preset, tier), this run only.
        self._card_results: dict[tuple[str, str], CardResult] = {}
        # A background refresh and a Settings one never write at once (TD-5197).
        self._card_lock = asyncio.Lock()
        # TD-5435: hosts being asked about image support after a refused
        # image, so a second refusal does not ask again while one is out.
        self._vision_checks: set[tuple[str, str]] = set()
        self._provider = provider
        self._clients: dict[tuple[str, str, tuple[float | str | None, ...]], ProviderLike] = {}
        self._pending_memory: dict[str, DistillEmit] = {}
        self._notes_lock = asyncio.Lock()
        # TD-5581: per chat, the wait after its last turn for the summary of it.
        self._quiet_chats: dict[str, asyncio.TimerHandle] = {}
        # Built when the daemon starts serving — the audit database only
        # appears on disk once the daemon actually runs (TD-902).
        self._audit_writer: AuditWriter | None = None
        # TD-5399: the backup the person was shown, which continue copies.
        self._backup_plan: data_backup.BackupPlan | None = None
        # TD-5425: the support bundle the person was shown, which saving writes.
        self._support_plan: support_bundle.BundlePlan | None = None
        # The 0.5.4 start-up fix: chats revive after the port opens.
        self._restore_pending: dict[str, SessionRecord] = {}
        # PERF-02: (state, event_count) a revive would give each waiting chat,
        # from its log tail, for the list until it is first used; and whether
        # a turn of it was cut off (TD-5523) or goes on, and how.
        self._waiting_rows: dict[str, tuple[str, int, bool, GoesOn | None]] = {}
        # Chats whose row says that they wait for their model server.
        self._server_waits: set[str] = set()
        # Chats the windows' lists show at work (TD-5570).
        self._at_work: set[str] = set()
        # TD-5523: the session list on its way to every window, and whether a
        # row changed since it was built.
        self._list_push: asyncio.Task[None] | None = None
        self._closing_worktrees: set[str] = set()  # chats whose worktree is being closed
        self._lists_built = 0  # TD-5569: tells a verb whether its list is still the newest
        self._list_changed = False
        self._restore_locks: dict[str, asyncio.Lock] = {}
        self._restore_progress: tuple[int, int] = (0, 0)
        self._restore_done = asyncio.Event()
        self._restore_started = False
        # CU-05: why the last Stop could not write the stop-file, or None.
        self._cu_file_error: str | None = None

        # CU-01 / CU-07: Off and Stop close the desktop tools.
        cu_gate.bind(self._cu_closed_reason)
        # LIVE2-08: per chat, turns already distilled, and entries its turns ran on.
        self._distilled_turns: dict[str, int] = {}
        self._turn_entries: dict[str, set[str]] = {}

        # SECUX2-01: which folders' own instructions load. A chat's worktree
        # reads its project's decision.
        self.folder_trust = FolderTrustStore(self.data_dir)
        self.folder_trust.keep_damaged()
        self._start_step("opened folder trust")
        self.folder_trust.set_project_lookup(self._project_of_workspace)
        bind_folder_trust(self.folder_trust)
        self._audit_recovery: Recovery | None = None
        # TD-5569: how many of the kept small files the open windows know of.
        # Before the first one opens, there is none to tell; each is told all
        # when it opens.
        self._told_kept = kept_count()
        # TD-5574: what earlier runs found while no window was open, and which
        # recoveries (their store and kept file) a window of this run was told.
        self._untold = load_untold(self.data_dir)
        self._told_recoveries: set[tuple[str, str]] = set()
        self._untold_lock = asyncio.Lock()
        # TD-5569: how many reads of the settings' state have begun, and of the
        # finished ones the state of the one that began last.
        self._setup_reads = 0
        self._newest_setup: tuple[int, SetupState] | None = None
        # When set, a watchdog task shuts the daemon down if this host dies.
        self._parent_pid = parent_pid
        #: Work that is going on ends before the engine does, also without its app (TD-5603).
        self._outlives = outlive
        self._parent_poll_interval = 1.0
        # session_id -> set of attached connections
        self._attached_clients: dict[str, set[Any]] = {}
        # (connection, session_id) -> streaming task
        self._streaming_tasks: dict[tuple[int, str], asyncio.Task[None]] = {}
        # The last seq each connection was sent of each chat (TD-5578).
        self._sent_seq: dict[tuple[int, str], int] = {}
        # TD-5131: chip measurements, off the connection's message pump.
        self._extractions = Extractions()
        self._memory_back = MemoryBack()
        # TD-804: machine-wide skip-all.  Loaded from the user data dir so
        # a workspace file cannot carry it into someone else's clone.
        self._skip_all_saved = load_skip_all(self.data_dir)
        own_approvals(self.data_dir)
        # TD-5113: per-workspace trust in repo-supplied config. Same rule:
        # the decisions live here, never in the workspace.
        self.workspace_trust = TrustStore(self.data_dir, self.config.sandbox.default)
        self._start_step("opened workspace trust")
        self.load_global_memory = load_global_memory(self.data_dir)
        self.coworker_enabled = load_coworker(self.data_dir)
        self.awake = StayAwake(
            lambda: any(map(is_working, self.session_registry.all_sessions())),
            lambda: self.config.power.stay_awake == "always",
            lambda: (
                self.phone_alerts.listening
                and any(map(is_asking, self.session_registry.all_sessions()))
            ),
        )
        self.read_aloud = ReadAloud(
            self.data_dir, lambda: self.config.read_aloud, self._tell_read_aloud
        )
        self.remote_attach_enabled, self.remote_attach_last_bind = load_remote_attach(self.data_dir)
        self.cu_indicators = load_cu_indicators(self.data_dir)
        set_current_prefs(self.cu_indicators)
        self._mirror_overlay_prefs()
        self.cu_policy = load_cu_policy()
        self.workspace_pins = load_workspace_pins(self.data_dir)
        self.session_stars = load_session_stars(self.data_dir)
        bind = ""
        # TD-5399: a newer version's unknown remote setting keeps it off.
        # TD-5419: a managed policy can pin remote attach off, or to an address.
        if (
            self.remote_attach_enabled
            and not self.config.closed("remote")
            and not managed_guard.remote_off(self.config)
        ):
            spec = managed_guard.pinned_bind(self.config) or bind_spec_when_enabled(
                self.remote_attach_last_bind, self.config.remote.bind
            )
            self.config.remote.bind = spec
            try:
                if resolve_remote_bind(spec, interfaces) is not None:
                    bind = spec
            except ValueError:
                bind = ""
        else:
            self.config.remote.bind = ""
        # TD-5005: a pinned or remembered port keeps a saved phone working.
        # Loopback takes it even while remote attach is off, so turning it
        # on later puts Tailscale on the port the phones dial.
        remote_port = self.config.remote.port or load_remote_port(self.data_dir)
        # TD-5014: paired devices outlive remote attach being off; the
        # pairing code is memory only.
        self.remote_devices = RemoteDeviceRegistry(self.data_dir)
        self._start_step("opened paired devices")
        self.remote_devices.load()
        # TD-5441: full trust for a paired device, given at this computer.
        # Removing a device, from anywhere, takes its full trust with it.
        self.device_trust = DeviceTrustStore(self.data_dir, self.remote_devices)
        self.remote_devices.on_removed = self._device_removed
        self.pairing = PairingCodes()
        self.ws_server = WebSocketServer(
            self.data_dir,
            message_handler=self._handle_message,
            on_disconnect=self._on_connection_closed,
            bind=bind,
            interfaces=interfaces,
            port=remote_port,
            devices=self.remote_devices,
            pairing=self.pairing,
            on_paired=self._on_device_paired,
            on_device_presence=self._on_device_presence,
            on_handshake=self._on_handshake,
        )
        self.ws_server.outlive = outlive
        self.telegram_alerts = TelegramAlerts(
            lambda: self.config,
            self.data_dir,
            self._answer_in_telegram,
            self._chat_name,
            self._restore_done,
        )
        self.phone_alerts = PhoneAlerts(
            self.ws_server.deliver,
            self.remote_devices.begins_alerts,
            self._chat_name,
            looked=self._restore_done,
            elsewhere=self.telegram_alerts,
        )
        # TD-5015: paired computers. Only the bridge's links dial, only to
        # paired Tailscale hosts (dial_policy is the tests' seam).
        # TD-5279: what a paired phone may change. Off unless the person at
        # this computer switched it on; the hub asks on every message.
        self.phone_store = PhoneStore(self.data_dir)
        self._start_step("opened the phone store")
        self._phone_expiry_task: asyncio.Task[None] | None = None
        self.hub = Hub(
            self.data_dir,
            self.ws_server,
            self._handle_list_sessions,
            policy=dial_policy,
            phone_grants=self.phone_store.live,
            phone_never=lambda msg: never_refusal(msg, self.config),
            full_trust=self.device_trust.holds,
        )
        self._cu_server: Any = None
        # TD-5440: the Code feed folder, followed while the daemon runs.
        self._code_feed = FeedWatcher(
            lambda: resolve_folder(self.config.code_feed.folder, self.data_dir),
            self._push_code_feed,
        )
        # TD-4835: keychain presence cache — see _credential_is_stored.
        self._stored_probe_cache: dict[str, bool] = {}
        # The last look at the credentials found the key store locked (TD-5582).
        self._key_store_locked = False
        # Shared across sessions so the kill-switch is process-wide.
        # Empty computer_use.command is the mock; a command is stdio MCP.
        self.desktop_driver: DesktopDriver = desktop_driver_from_config(
            self.config, self.cu_indicators, person_away=self.ws_server.everyone_elsewhere
        )
        # Element-level desktop tools (TD-5220); None while the feature is
        # off. Built once, like the driver above: a change needs a restart.
        self.ax_driver: AccessibilityDriver | None = accessibility_driver_from_config(
            self.config, self.data_dir
        )
        if self.ax_driver is not None:
            # agent-desktop draws each session's cursor for these tools, in
            # the color the sidecar gave that session (TD-5227).
            self.ax_driver.attach_cursor(
                AxCursor(
                    wanted=self._agent_cursor_wanted, color_for=self.desktop_driver.agent_color
                )
            )
        # TD-5471, TD-5591: on macOS TST Desk's own browser, served by the
        # window host on {data_dir}/browser.sock, with the person's Chrome
        # beside it for pages from the disk; elsewhere that Chrome alone,
        # without a window. Each chat drives a tab of its own.
        self.browser_driver: BrowserBackend = browser_driver_from_config(self.config, self.data_dir)
        #: Whether BROWSER_TOLD_FILE needs no more looking at.
        self._browser_told = False
        # TD-5472: saved logins (passwords in the keychain only), and the
        # signed-in sites the person always allows (TD-5471).
        self.browser_logins = LoginStore(self.data_dir)
        self.browser_site_grants = SiteGrants(self.data_dir / SITES_FILE)
        # Export files imported since start: only these may be deleted for the person.
        self._browser_import_paths: set[str] = set()
        # User-listed MCP servers (TD-4401). Handshake is lazy; a dead
        # server is a doctor row, never a failed Daemon.run.
        self._mcp = McpSupervisor(self.config.mcp)
        self._mcp.start_step = self._start_within
        self._github: GithubCoordinator | None = None
        self._microsoft: MicrosoftCoordinator | None = None
        self._google: GoogleCoordinator | None = None
        self._notify_send = notify_send if notify_send is not None else self._channel_notify
        self._scheduler_tick = scheduler_tick
        # TD-3807: default the hook instead of leaving it None. The real
        # entrypoint never passed one, so slack and ntfy delivery logged
        # "skipped (no send hook)" and the user saw nothing on any channel.
        # Tests still inject their own. Window delivery records the receipt
        # on the job row (no unsolicited frame).
        self._scheduler_deliver = RecordingDeliver(
            send=self._notify_send,
            on_window=self._deliver_to_window,
        )
        # Process memory, not jobs.json. A crash has no turn left in flight,
        # and a stale true on disk would disable Run now until edited by hand.
        # A run the clock starts is news to every open window, so it is pushed.
        self._in_flight = InFlight(self._push_job_list)
        # TD-5223: mirrors the machine-wide stop-file. The file is the truth
        # (every tst-cu-mcp client reads it); this is what the drivers and
        # the windows were last told.
        self._cu_killed = False
        # Why, while stopped: a known takeover line in the file, else None.
        self._cu_reason: cu_stopfile.StopReason | None = None

    def set_computer_use_killed(self, killed: bool, *, write_file: bool = True) -> None:
        """Stop or resume computer use, capture included (CU-07).

        TD-5223: also creates or removes the tst-cu-mcp stop-file, so Stop
        halts every agent on the machine, not only this daemon's drivers.
        *write_file* is False when the change came from the file itself.
        """
        self._cu_killed = killed
        self.desktop_driver.set_killed(killed)
        if self.ax_driver is not None:
            self.ax_driver.set_killed(killed)
        if not killed:
            self._cu_file_error = None
            self._cu_reason = None
        if not write_file:
            return
        try:
            path = cu_stopfile.engage() if killed else cu_stopfile.clear()
        except OSError as exc:
            log.exception(
                "computer-use stop-file could not be %s", "created" if killed else "removed"
            )
            if killed:
                # CU-05: Stop fails closed. The latch stays engaged here, and
                # the watcher must not read the missing file as "cleared
                # outside TST Desk" and let it go a second later.
                self._cu_file_error = f"{exc.strerror or exc}"
            return
        self._cu_file_error = None
        log.info("computer-use stop-file %s: %s", "created" if killed else "removed", path)

    def _cu_closed_reason(self) -> str | None:
        """Why the daemon's own desktop and browser tools may not run now, or None."""
        if self._cu_killed:
            return "computer use is stopped (Stop computer use)"
        if not self.cu_policy.enabled:
            return "computer use is switched off in Settings"
        return None

    def _agent_cursor_wanted(self) -> bool:
        """Each agent's real-display cursor: both switches on and not stopped."""
        prefs = self.cu_indicators
        return prefs.agent_cursor and prefs.show_on_real_display and not self._cu_killed

    def _mirror_overlay_prefs(self) -> None:
        """Hand the display switches to every tst-cu-mcp client (TD-5227)."""
        prefs = self.cu_indicators
        try:
            save_overlay_prefs(enabled=prefs.show_on_real_display, cursor=prefs.agent_cursor)
        except OSError as exc:
            log.warning("computer-use display switches not shared: %s", exc)

    def _session_title(self, session_id: str) -> str | None:
        """A chat's title for its agent cursor label."""
        for record in self._session_store.records():
            if record.session_id == session_id:
                return record.title or record.auto_title
        return None

    def _cu_kill_frame(self) -> str:
        """The switch as it is now, which another window may just have turned."""
        killed = self._cu_killed
        return CuKillState(
            killed=killed,
            file_error=self._cu_file_error if killed else None,
            reason=self._cu_reason if killed else None,
        ).model_dump_json()

    async def _apply_cu_kill(self, killed: bool, *, write_file: bool) -> None:
        """Set the switch and close what an engaged switch closes."""
        self.set_computer_use_killed(killed, write_file=write_file)
        if killed:
            for sess in await self.session_registry.list_sessions():
                await sess.close_cu_session()
            await self.desktop_driver.set_overlay_session(False)
            if self.ax_driver is not None:
                await self.ax_driver.cursor_off()

    async def _cu_stop_watch(self, interval: float = CU_STOP_POLL_SECONDS) -> None:
        """Follow a stop-file created or removed outside TST Desk (TD-5223).

        One ``stat`` per *interval*, off the event loop. The file can live
        anywhere ``killswitch.stop_file`` points, and the platforms' change
        APIs differ, so a slow poll is the simple, portable choice.
        """
        while not self._shutdown_event.is_set():
            await asyncio.sleep(interval)
            try:
                engaged, reason = await asyncio.to_thread(cu_stopfile.stop_state)
            except OSError:
                continue
            if engaged == self._cu_killed:
                # Still stopped, but why changed: a pause became Escape twice,
                # or the line landed after the file did.
                if engaged and reason != self._cu_reason:
                    self._cu_reason = reason
                    await self.ws_server.broadcast(
                        CuKillState(killed=True, reason=reason).model_dump_json()
                    )
                continue
            # CU-05: the file is missing because writing it failed, not
            # because someone cleared it: Stop stays on.
            if self._cu_killed and not engaged and self._cu_file_error is not None:
                continue
            log.info(
                "computer-use stop-file %s outside TST Desk", "engaged" if engaged else "cleared"
            )
            await self._apply_cu_kill(engaged, write_file=False)
            self._cu_reason = reason
            await self.ws_server.broadcast(
                CuKillState(killed=engaged, reason=reason).model_dump_json()
            )

    async def _build_client(self, tier_cfg: TierConfig) -> ProviderClient:
        """Build a client for *tier_cfg*'s endpoint.

        A bound named key always wins, including on loopback (TD-1717).
        Unbound loopback stays keyless (TD-1801). Unbound remote uses
        the historical ``openrouter`` keychain account.
        """
        # TD-5424: a CA file removed since start is no longer passed on.
        await asyncio.to_thread(network_trust.recheck)
        retry_cfg = RetryConfig(
            max_retries=self.config.provider_retry.max_retries,
            initial_delay=self.config.provider_retry.initial_delay,
            max_delay=self.config.provider_retry.max_delay,
        )
        cred_id = resolve_credential_id(tier_cfg, self.config)
        base_url = resolve_base_url(self.config, tier_cfg)
        timeouts = tier_cfg.timeouts()
        if cred_id is None:
            client = ProviderClient(
                base_url=base_url, api_key=None, timeout=timeouts, retry_config=retry_cfg
            )
        else:
            client = await ProviderClient.from_keychain(
                base_url, provider_name=cred_id, timeout_config=timeouts, retry_config=retry_cfg
            )
            await self._key_store_opened()
        # TD-5269: every client for one server shares that server's count.
        self._gates.configure(self.config.model_concurrency)
        client.gate = self._gates.for_url(base_url)
        client.refused = self._refused_settings
        client.api = as_asked(self.config, tier_cfg).api
        return client

    async def _brain_client(self) -> ProviderClient:
        """Build a client for the active brain tier."""
        return await self._build_client(self.config.tier("brain"))

    def _credential_label(self, cred_id: str) -> str:
        """Display name for a failure message. Never the secret."""
        row = self.config.credentials.get(cred_id)
        if row is not None:
            return row.name
        if cred_id == DEFAULT_CREDENTIAL_ID:
            return "OpenRouter"
        return cred_id

    def _drop_provider_clients(self) -> None:
        """Drop cached provider handles after an in-app key mutation.

        The next ``_client_for`` rebuilds from the keychain. A live
        session still holds its handle; that handle re-reads the keychain
        on the next authentication failure (TD-4840).
        """
        self._clients.clear()

    async def _client_for(self, tier_cfg: TierConfig) -> ProviderLike:
        """The provider client for *tier_cfg*, cached by URL and key.

        An injected constructor provider (tests) is returned for every
        tier so a mock stays in front of the loop. Production caches one
        handle per ``(base_url, credential, timeouts)`` so two keys on one
        host do not share a client, a backup endpoint gets its own
        timeouts (TD-5120), and a remapped local worker (TD-3903) does
        not reuse the remote brain client. The handle, not the HTTP
        client, is what the session loop keeps. An authentication failure
        closes the HTTP client and rebuilds it from the keychain (TD-4840).
        A missing or empty key is not cached, so the next turn re-reads.
        """
        base_url = resolve_base_url(self.config, tier_cfg)
        # TD-5419: a host the machine policy does not allow is never called.
        if (refused := managed_guard.host_refusal(self.config.managed, base_url)) is not None:
            raise managed_guard.PolicyRefusal(refused)
        if self._provider is not None:
            return self._provider
        cred_id = resolve_credential_id(tier_cfg, self.config) or ""
        tier_cfg = as_asked(self.config, tier_cfg)
        # The client carries its timeouts, so a tier or backup (TD-5120)
        # with other timeouts on the same host and key gets its own.
        cache_key = (base_url, cred_id, tier_cfg.timeout_key())
        cached = self._clients.get(cache_key)
        if cached is not None:
            return cached
        try:
            client = await self._build_client(tier_cfg)
        except KeychainError:
            # Nothing was inserted. Pop anyway so a later edit cannot
            # leave a sentinel that skips the next keychain read.
            self._clients.pop(cache_key, None)
            raise
        if not cred_id:
            self._clients[cache_key] = client
            return client

        async def rebuild() -> ProviderClient:
            return await self._build_client(tier_cfg)

        handle = RefreshingProvider(
            client,
            credential_id=cred_id,
            credential_name=self._credential_label(cred_id),
            base_url=base_url,
            rebuild=rebuild,
        )
        self._clients[cache_key] = handle
        return handle

    async def _ensure_provider(self, config: ModelConfig | None = None) -> ProviderLike:
        """Create the shared provider client on first use.

        Distill and doctor stay on the active brain. Session turns pass
        the effective tier into ``get_provider`` so a CU-heavy worker
        can land on a different URL (TD-3903). *config* is the catalog
        pointed at another entry, for distill when the active one has no
        model of its own (TD-5239).
        """
        return await self._client_for((config or self.config).tier("brain"))

    async def _setup_state_event(self) -> SetupState:
        """The settings as they are now, never older than what a caller already got.

        A read waits for the key store and the connectors, so of two that run at
        once the older may finish last: two windows that changed a setting at the
        same moment could then end on the setting before (TD-5569). It gets what
        the newer one read, which holds its own change too. Nobody waits for
        another read. The caller sends it without yielding first.
        """
        self._setup_reads += 1
        begun = self._setup_reads
        state = await self._read_setup_state()
        if self._newest_setup is None or begun > self._newest_setup[0]:
            self._newest_setup = (begun, state)
        return self._newest_setup[1]

    def _newest_setup_frame(self) -> str:
        """The newest state read, for a caller that sent something since its own read (TD-5569)."""
        assert self._newest_setup is not None
        return scrub_wire_json(self._newest_setup[1].model_dump_json())

    async def _read_setup_state(self) -> SetupState:
        """Current onboarding state (TD-1101): key presence + preset choice.

        ``has_api_key`` is the wizard's first-run signal; presence is probed
        from the keychain, so it survives daemon restarts and never touches
        the key value itself.  ``key_required`` says whether the active preset
        will send a key at all, so a local-only workspace is never prompted
        for a key it will never send (TD-1801).
        """
        credentials = await self._credential_summaries()
        has_api_key = any(item.stored for item in credentials)
        # An empty catalog is a first run, not an error (TD-5172).
        # Nor is an active entry that is the Grok engine with no model of its
        # own (TD-5239): Settings shows no roles for it, not the stand-ins.
        active = self.config.presets.get(self.config.active_preset)
        tiers = self.config.tiers() if active is not None and active.has_tiers else {}
        grok_path, grok_ok = _probe_grok(self.config.engine.binary)
        engine_kind = self.config.engine.kind
        # What a new chat would run on: the active entry's engine, else the global one.
        new_chat_engine = self.config.preset_engine(self.config.active_preset)
        key_required = self.config.requires_api_key() and new_chat_engine != "grok"
        excluded_by_server = {row.server_id: row.excluded for row in self._mcp.doctor_rows()}
        return SetupState(
            seq=1,
            has_api_key=has_api_key,
            key_store_locked=self._key_store_locked and not has_api_key,
            key_required=key_required,
            presets=sorted(self.config.presets),
            active_preset=self.config.active_preset,
            tier_slugs=dict(self._slug_snapshot.get(self.config.active_preset, {})),
            preset_labels={
                name: p.label for name, p in sorted(self.config.presets.items()) if p.label
            },
            preset_descriptions={
                name: p.description
                for name, p in sorted(self.config.presets.items())
                if p.description
            },
            more_presets=sorted(
                name for name, p in self.config.presets.items() if p.picker == "more"
            ),
            team_presets=sorted(
                name for name, p in self.config.presets.items() if p.picker == "team"
            ),
            preset_engines={
                name: p.engine for name, p in sorted(self.config.presets.items()) if p.engine
            },
            preset_groups={name: self.config.preset_group(name) for name in self.config.presets},
            picker_groups=list(PICKER_GROUPS),
            preset_slots={
                name: p.slot for name, p in sorted(self.config.presets.items()) if p.slot
            },
            has_model=self.config.has_model(),
            skip_all_approvals=self.skip_all_approvals,
            chat_permissions=True,
            load_global_memory=self.load_global_memory,
            coworker_enabled=self.coworker_enabled,
            awake_on_battery=self.config.power.stay_awake == "always",
            closed_space=closed_space_setting.is_on(self.config),
            closed_space_websites=closed_space_setting.websites(self.config),
            closed_space_missing=closed_space_setting.why_not(
                await asyncio.to_thread(sandbox_status)
            ),
            cu_glow=self.cu_indicators.glow,
            cu_agent_cursor=self.cu_indicators.agent_cursor,
            cu_show_on_real_display=self.cu_indicators.show_on_real_display,
            pinned_workspaces=list(self.workspace_pins),
            remote_attach_enabled=self.remote_attach_enabled
            and not self.config.closed("remote")
            and not managed_guard.remote_off(self.config),
            remote_bind=self.ws_server.extra_host,
            remote_port=self.ws_server.port if self.ws_server.extra_host else None,
            remote_devices=[
                device.model_copy(
                    update={
                        "mcp_servers_added": self._servers_added_by(device.id),
                        "full_trust": self.device_trust.holds(device.id),
                        "full_trust_since": self.device_trust.since(device.id),
                    }
                )
                for device in self.remote_devices.summaries(self.ws_server.connected_device_ids())
            ],
            phone_permissions=self.phone_store.states(),
            phone_permissions_newer=self.phone_store.saved_by_newer(),
            device_trust_newer=self.device_trust.saved_by_newer(),
            credentials=credentials,
            tier_credentials={name: tiers[name].credential for name in tiers},
            tier_loopback={name: is_loopback_url(tiers[name].base_url) for name in tiers},
            tier_cards=self._tier_cards({str(name): tier for name, tier in tiers.items()}),
            brain_every_message=self._brain_every_message(self.config.active_preset),
            engine=engine_kind,
            grok_available=grok_ok,
            grok_binary=str(grok_path) if grok_path is not None else None,
            voice_enabled=self.config.speech.enabled,
            voice_has_endpoint=has_server(self.config),
            read_aloud=self.read_aloud.info(),
            cu_enabled=self.cu_policy.enabled,
            cu_mode=self.cu_policy.mode,
            cu_unhide_on_finish=self.cu_policy.unhide_on_finish,
            cu_denied_apps=list(self.cu_policy.denied_apps),
            trusted_folders=[
                TrustedFolder(folder=folder, kinds=kinds)
                for folder, kinds in self.folder_trust.trusted_folders()
            ],
            config_unknown_keys=self.config.unknown_keys,
            config_fail_closed=self.config.fail_closed,
            managed=managed_guard.managed_state(self.config),
            data_written_by=newer.written_by if (newer := read_only()) else None,
            cu_policy_damaged=self.cu_policy.damaged,
            config_error=self.config_trouble.error if self.config_trouble else None,
            config_running_on=self.config_trouble.running_on if self.config_trouble else None,
            config_put_back=was_put_back(self.config_path),
            judgments_verification=self.config.judgments.verification,
            judgments_semantic_breaker=self.config.judgments.semantic_breaker,
            judgments_candidate_selection=self.config.judgments.candidate_selection,
            judgments_confidence_threshold=self.config.judgments.confidence_threshold,
            judgments_max_state_chars=self.config.judgments.max_state_chars,
            judgments_backend=self.config.judgments.backend,
            judgments_typesafe_credential=self.config.judgments.typesafe_credential,
            judgments_typesafe_key_stored=await self._credential_is_stored(
                self.config.judgments.typesafe_credential
            ),
            mcp_servers=[
                McpServerSummary(
                    id=sid,
                    transport=spec.transport,
                    command=list(spec.command),
                    url=spec.url,
                    enabled=spec.enabled,
                    excluded_tools=[
                        McpExcludedToolSummary(name=item.name, reason=item.reason)
                        for item in excluded_by_server.get(sid, ())
                    ],
                    env=await value_summaries(sid, spec.env, self._mcp_secret_is_stored),
                    headers=await value_summaries(sid, spec.headers, self._mcp_secret_is_stored),
                    origin_device=origin.device_name if origin else "",
                    origin_at=origin.at if origin else "",
                )
                for sid, spec in sorted(self.config.mcp.servers.items())
                for origin in (self.phone_store.origin_of(sid),)
            ],
            speech_enabled=self.config.speech.enabled,
            speech_ready=self.config.speech.enabled and has_server(self.config),
            email=await self._email_notify_state(),
            github=await self._github_connector_state(),
            microsoft=await self._microsoft_connector_state(),
            google=await self._google_connector_state(),
            alert_channels=await channels_on(self.config),
        )

    def _github_coordinator(self) -> GithubCoordinator:
        if self._github is None:
            self._github = GithubCoordinator(lambda: self.config, self._broadcast_github_status)
        return self._github

    async def _broadcast_github_status(self, event: GithubStatus) -> None:
        await self.ws_server.broadcast(scrub_wire_json(event.model_dump_json()))

    async def _github_connector_state(self) -> GithubConnectorState:
        if self._github is not None:
            return await self._github.snapshot()
        from .connectors.github_session import state_from_config

        return await state_from_config(self.config)

    def _microsoft_coordinator(self) -> MicrosoftCoordinator:
        if self._microsoft is None:
            self._microsoft = MicrosoftCoordinator(
                lambda: self.config, self._broadcast_microsoft_status
            )
        return self._microsoft

    async def _broadcast_microsoft_status(self, event: MicrosoftStatus) -> None:
        await self.ws_server.broadcast(scrub_wire_json(event.model_dump_json()))

    async def _microsoft_connector_state(self) -> MicrosoftConnectorState:
        if self._microsoft is not None:
            return await self._microsoft.snapshot()
        from .connectors.microsoft_session import state_from_config as microsoft_state

        return await microsoft_state(self.config)

    def _google_coordinator(self) -> GoogleCoordinator:
        if self._google is None:
            self._google = GoogleCoordinator(lambda: self.config, self._broadcast_google_status)
        return self._google

    async def _broadcast_google_status(self, event: GoogleStatus) -> None:
        await self.ws_server.broadcast(scrub_wire_json(event.model_dump_json()))

    async def _google_connector_state(self) -> GoogleConnectorState:
        if self._google is not None:
            return await self._google.snapshot()
        from .connectors.google_session import state_from_config as google_state

        return await google_state(self.config)

    async def _email_notify_state(self) -> EmailNotifyState:
        """SMTP form values plus a presence probe. The password stays put."""
        from .keychain import KeychainError, smtp_password_is_stored

        email = self.config.notify.email
        try:
            stored = await smtp_password_is_stored()
        except (KeychainError, FileNotFoundError):
            stored = False
        return EmailNotifyState(
            enabled=email.enabled,
            method=email.method,
            host=email.host,
            port=email.port,
            security=email.security,
            username=email.username,
            from_address=email.from_address,
            password_stored=stored,
        )

    async def _credential_is_stored(self, credential_id: str) -> bool:
        # Presence is an attributes-only lookup (TD-4838). A full secret
        # read prompts when the item's ACL trusts only an older tstd
        # binary, so the pane reported "No key stored" for a key that was
        # saved. The result stays cached until a key mutation (TD-4835).
        cached = self._stored_probe_cache.get(credential_id)
        if cached is not None:
            return cached
        try:
            stored = await api_key_is_stored(credential_id)
        except KeychainLockedError:
            stored = False
            self._key_store_locked = True
        except (KeychainError, FileNotFoundError):
            stored = False
        self._stored_probe_cache[credential_id] = stored
        return stored

    def _invalidate_stored_probe(self) -> None:
        self._stored_probe_cache.clear()
        self._key_store_locked = False

    async def _key_store_opened(self) -> None:
        """The store answered: what was noted while it was locked holds no longer."""
        if self._key_store_locked:
            self._invalidate_stored_probe()
            await self._tell_windows_the_setup(exclude=None)

    async def _mcp_secret_is_stored(self, server_id: str, entry: str) -> bool:
        """Presence of one MCP value's item (TD-5110), cached like a credential's.

        The cache key is the account name; it has a ``.`` that no credential
        id has, so the two never collide.
        """
        account = f"{keychain_mcp.ACCOUNT_PREFIX}{server_id}.{entry}"
        cached = self._stored_probe_cache.get(account)
        if cached is not None:
            return cached
        try:
            stored = await keychain_mcp.mcp_secret_is_stored(server_id, entry)
        except (KeychainError, FileNotFoundError):
            stored = False
        self._stored_probe_cache[account] = stored
        return stored

    async def _credential_summaries(self) -> list[CredentialSummary]:
        """Catalog rows plus the implicit openrouter slot, never secrets."""
        items: list[tuple[str, str]] = [
            (cid, cfg.name) for cid, cfg in self.config.credentials.items()
        ]
        if DEFAULT_CREDENTIAL_ID not in self.config.credentials:
            items.insert(0, (DEFAULT_CREDENTIAL_ID, "OpenRouter"))
        return [
            CredentialSummary(
                id=cid,
                name=name,
                stored=await self._credential_is_stored(cid),
                base_url=credential_base_url(self.config, cid),
            )
            for cid, name in items
        ]

    def _reload_user_config(self, *, reconnect_mcp: bool = True, keep_preset: bool = True) -> None:
        """Re-read this daemon's config.yaml, keep the live preset, drop clients.

        ``reconnect_mcp=False``: the caller reloads MCP itself right after.
        ``keep_preset=False``: the file's own ``active_preset`` counts.
        """
        seen = file_version(self.config_path)
        loaded = call_config_loader(load_config, self.config_path)
        self._config_seen = seen or file_version(self.config_path)
        remember_good(self.config_path)
        network_before = self.config.network
        self.config_trouble = None  # the file loads again
        live = self.config.active_preset
        # A live preset the file no longer has (or none yet, TD-5172) falls
        # back to what the loader chose.
        keep = live if keep_preset and live in loaded.presets else loaded.active_preset
        # TD-5419: a pinned model wins over the live one at every reload.
        pinned_here, pinned_preset = loaded.managed.pinned("active_preset")
        if pinned_here and pinned_preset in loaded.presets:
            keep = pinned_preset
        self.config = loaded.model_copy(update={"active_preset": keep})
        _name_log_hosts(self.config)
        # TD-5424: the OS certificate store, network.ca_file, network.proxy.
        network_trust.apply(self.config.network.ca_file, self.config.network.proxy)
        self.awake.setting_changed()
        # TD-5422: rows committed from now on are forwarded as the file says.
        self._audit_forward.set_mode(self.config.audit.forward)
        if reconnect_mcp and self.config.network != network_before:
            # MCP clients and stdio children took the old settings when they
            # started: start them again (review of TD-5424). Provider
            # clients are dropped below and rebuilt on next use.
            self._reconnect_mcp()
        # TD-5295: the trust card judges a repo's sandbox against this.
        self.workspace_trust.sandbox_default = self.config.sandbox.default
        self._slug_snapshot = _snapshot_slugs(self.config)
        self._drop_provider_clients()
        self._reprice_open_sessions()
        self._open_sessions_follow_vision()
        self._open_sessions_follow_sandbox()

    def _write_config(self, write: Callable[[], object]) -> None:
        """Run a writer of config.yaml that no reload follows.

        The change is the app's own, so the next look at the file does not
        take it for one made outside (TD-5536). One that was made outside
        before it still counts.
        """
        known = file_version(self.config_path) == self._config_seen
        write()
        if known:
            self._config_seen = file_version(self.config_path)

    async def _load_outside_config_changes(self) -> None:
        """Run on config.yaml as it is now when it was changed outside the app (TD-5536).

        A file that does not load, or is gone, is left as it is and the
        running config stays, as at start; ``config_trouble`` says why.
        """
        now = await asyncio.to_thread(file_version, self.config_path)
        if now == self._config_seen:
            return
        mcp_before = self.config.mcp
        try:
            if not now:
                raise ConfigError(CONFIG_GONE)
            self._reload_user_config(keep_preset=False)
        except ConfigError as e:
            self._config_seen = now
            running_on = self.config_trouble.running_on if self.config_trouble else "last_good"
            self.config_trouble = ConfigTrouble(str(e), running_on)
            log.warning(
                "config.yaml was changed outside the app and does not load, so it is not used",
                extra={"extra_fields": {"error": str(e)}},
            )
            # The asking window too: the error it gets says nothing of what
            # the daemon runs on.
            await self._tell_windows_the_setup(exclude=None)
            return
        self._outside_untold = True
        log.info("config.yaml was changed outside the app; loaded")
        if self.config.mcp != mcp_before:
            self._invalidate_stored_probe()
            await self._mcp.reload(self.config.mcp)
        # The asking window asks for its own ``setup_state``, as after an edit.
        await self._tell_other_windows_the_catalog()

    def _open_sessions_follow_sandbox(self) -> None:
        """Open chats run their next command where the setting now says (TD-5592)."""
        websites = tuple(self.config.closed_space.websites or ())
        for sess in self.session_registry.all_sessions():
            if (sess.sandbox_defaults, sess.space_websites) != (self.config.sandbox, websites):
                follow_sandbox_defaults(sess, self.config.sandbox, websites)

    def _reprice_open_sessions(self) -> None:
        """Open chats price their next calls from the new catalog (TD-5468).

        Only prices: a chat keeps the model, endpoint and other settings it
        started with until the next preset switch or restart. A chat whose
        entry was deleted is priced from the live one where it names the
        same model.
        """
        for sess in self.session_registry.all_sessions():
            tracker = sess.cost_tracker
            if tracker is None:
                continue
            name = sess.preset if sess.preset in self.config.presets else self.config.active_preset
            tracker.bind_prices(effective_config(self.config, name))

    def _open_sessions_follow_vision(self) -> None:
        """Open chats take a new ``vision`` line of the model they are on (TD-5581).

        The refusal of a picture says to set it, and who did was refused again
        in the same chat. The model, its endpoint and all else stay (TD-5468).
        """
        for sess in self.session_registry.all_sessions():
            name = sess.config.active_preset if sess.config is not None else ""
            entry = self.config.presets.get(name)
            if sess.config is None or sess.router is None or entry is None or not entry.has_tiers:
                continue
            now = effective_config(self.config, name)
            sess.config.vision_models = now.vision_models
            for tier in TIER_NAMES:
                mine, new = sess.config.tier(tier), now.tier(tier)
                if mine.base_url == new.base_url and new.slug in (None, mine.slug):
                    mine.vision = new.vision
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop yet, so no chat's window to tell
        self._tasks.append(loop.create_task(self._announce_vision(), name="vision-setting"))

    def _reconnect_mcp(self) -> None:
        """Reload MCP servers in the background, if any were started."""
        if not self._mcp.started:
            return  # none started yet: they start with the new settings
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop yet: servers start with the new settings
        self._tasks.append(loop.create_task(self._mcp.reload(self.config.mcp), name="mcp-network"))

    async def _refresh_model_cards(
        self, preset: str, tier: str | None, *, auto: bool = False
    ) -> str | None:
        """Write each target's card values to config, then reload (TD-5185).

        Returns an error reply to send instead of ``setup_state``, or None.
        A miss is not an error: it is recorded for ``tier_cards`` and the
        stored value stays. *auto* is the background refresh (TD-5197): what
        it changed goes in the tier's ``detail``, for Settings to show.
        """
        async with self._card_lock:
            return await self._refresh_model_cards_locked(preset, tier, auto=auto)

    async def _refresh_model_cards_locked(
        self, preset: str, tier: str | None, *, auto: bool
    ) -> str | None:
        try:
            wanted = targets(self.config, preset, tier)
        except ConfigError as e:
            return build_error("bad_request", str(e))
        # TD-5419: no card is fetched from a host the machine policy refuses.
        wanted = [
            w
            for w in wanted
            if managed_guard.host_refusal(
                self.config.managed, resolve_base_url(self.config, w.config)
            )
            is None
        ]
        # TD-5435: the person's own Refresh also lets a host that stopped
        # saying replace an earlier image-support answer; the background one
        # keeps it.
        results = await refresh_cards(self.config, wanted, get_api_key, forget_silent=not auto)
        if not auto:
            # A role with no slug has no card, but Refresh still asks its
            # server which model it serves and whether that takes images.
            for target in wanted:
                if target.config.slug is None and target.fallback is None:
                    await check_vision(self.config, target.config, get_api_key, forget_silent=True)
        await self._announce_vision()
        # Before the writes: the reload after them would pass a change made
        # outside meanwhile off as known (TD-5536).
        await self._load_outside_config_changes()
        wrote = False
        for result in results:
            changes = changed_values(result.target.config, result.values)
            if changes:
                try:
                    save_tier_values(
                        result.target.preset,
                        result.target.tier,
                        changes,
                        fallback=result.target.fallback,
                        path=self.config_path,
                    )
                    wrote = True
                    if auto:
                        names = ", ".join(_CARD_FIELD_NAMES.get(k, k) for k in sorted(changes))
                        result.detail = f"Updated automatically: {names}."
                except (ConfigError, OSError) as e:
                    result.status = "write_failed"
                    result.detail = str(e)
            if result.target.fallback is None:
                self._card_results[(result.target.preset, result.target.tier)] = result
            log.info(
                "model card refreshed",
                extra={
                    "extra_fields": {
                        "target": result.target.label,
                        "status": result.status,
                        "changed": sorted(changes),
                        "auto": auto,
                    }
                },
            )
        if wrote:
            try:
                self._reload_user_config()
            except ConfigError as e:
                return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
        return None

    async def _learn_vision(self, listings: list[tuple[str, list[EndpointModel]]]) -> None:
        """Keep what model lists the user asked for say about image input (TD-5435)."""
        store = process_vision_store()
        for base_url, models in listings:
            store.learn(base_url, models)
        await store.save()
        await self._announce_vision()

    def _vision_check_for(self, session: Session) -> tuple[ModelConfig, TierConfig] | None:
        """The config and tier a background image-support check would ask, or None.

        None when the chat has no tier yet or the machine policy refuses
        its host (TD-5419): then no check can start, and the refusal must
        not promise one.
        """
        config = _session_model_config(session, self.config)
        tier_cfg = _active_tier(session, config)
        if tier_cfg is None:
            return None
        if managed_guard.host_refusal(self.config.managed, tier_cfg.base_url) is not None:
            return None
        return config, tier_cfg

    def _check_vision_soon(self, session: Session) -> None:
        """Ask the active tier's host about image support, without waiting (TD-5435).

        For an image refused while that host has never been asked about the
        model: the person attached it, so the host the chat calls is asked
        for its model list in the background, and a send a moment later
        follows the answer. One check per host and model at a time. What it
        finds, an answer or that the host could not say, is remembered, so
        a later refusal does not ask again.
        """
        target = self._vision_check_for(session)
        if target is None:
            return
        config, tier_cfg = target
        key = vision_key(tier_cfg.base_url, judged_slug(tier_cfg) or "")
        if key in self._vision_checks:
            return
        self._vision_checks.add(key)

        async def ask() -> None:
            try:
                error = await check_vision(config, tier_cfg, get_api_key)
                if error is not None:
                    log.info(
                        "image support check failed",
                        extra={"extra_fields": {"base_url": key[0], "error": error[:200]}},
                    )
                await self._announce_vision()
            except Exception:
                log.exception("image support check failed", extra={"extra_fields": {}})
            finally:
                self._vision_checks.discard(key)

        self._tasks.append(asyncio.get_running_loop().create_task(ask(), name="vision-check"))

    async def _announce_vision(self) -> None:
        """Tell each open native chat whose image support just changed (TD-5435).

        A host's answer can arrive between turns (a background refresh, Add
        a model's list); without this the composer would keep the old
        answer until the chat next reported its tier.
        """
        for sess in self.session_registry.all_sessions():
            if sess.engine == "grok" or sess.router is None:
                continue
            event = tier_state_event(sess, _session_model_config(sess, self.config))
            last = next(
                (e for e in reversed(sess.event_log.all_events) if isinstance(e, TierState)),
                None,
            )
            if last is not None and (last.vision, last.vision_source) != (
                event.vision,
                event.vision_source,
            ):
                await sess.event_log.add(event)

    async def _card_refresh_loop(self) -> None:
        """Refresh every preset's model cards in the background (TD-5197).

        Once a little after start, then every ``model_refresh.every_hours``,
        re-read each time so a config change applies without a restart. It
        runs in its own task: a turn never waits on it, and a host that is
        down only leaves that host's tiers as they were.
        """
        delay = CARD_REFRESH_FIRST_DELAY
        while not self._shutdown_event.is_set():
            try:
                await in_time(self._shutdown_event.wait(), timeout=delay)
                return
            except TimeoutError:
                pass
            # The one background-calls switch (Settings, About), read each
            # time so turning it off applies at once (ENTERPRISE-04).
            if self.config.model_refresh.auto and background_checks_on(self.data_dir):
                await self._auto_refresh_cards()
            delay = self.config.model_refresh.every_hours * CARD_REFRESH_HOUR

    async def _auto_refresh_cards(self) -> None:
        """One background pass over every preset; a failure is logged, never raised."""
        for preset in list(self.config.presets):
            try:
                error = await self._refresh_model_cards(preset, None, auto=True)
            except Exception:
                log.exception(
                    "background card refresh failed",
                    extra={"extra_fields": {"preset": preset}},
                )
                continue
            if error is not None:
                log.warning(
                    "background card refresh refused",
                    extra={"extra_fields": {"preset": preset, "reply": error[:200]}},
                )

    def _set_tier_context_window(self, preset: str, tier: str, window: int) -> str | None:
        """Write one tier's window by hand, then reload (TD-5189).

        Returns an error reply to send instead of ``setup_state``, or None.
        A window that leaves no room past the output reservation is refused:
        compaction would run on every turn.
        """
        try:
            target = targets(self.config, preset, tier)[0]
        except ConfigError as e:
            return build_error("bad_request", str(e))
        reserve = target.config.max_output_tokens
        if window <= reserve * 2:
            return _refused_value(
                ConfigError(
                    f"A {window}-token window leaves too little room: this role keeps "
                    f"{reserve} tokens for its reply. Use more than {reserve * 2}.",
                    "context_window",
                )
            )
        try:
            save_tier_values(preset, tier, {"context_window": window}, path=self.config_path)
        except (ConfigError, OSError) as e:
            return build_error("bad_request", str(e))
        try:
            self._reload_user_config()
        except ConfigError as e:
            return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
        # The stored number is now the user's; an older card outcome no
        # longer describes it.
        self._card_results.pop((preset, tier), None)
        log.info(
            "tier context window set",
            extra={"extra_fields": {"preset": preset, "tier": tier, "window": window}},
        )
        return None

    def _set_prompt_cache(self, preset: str, tier: str, on: bool) -> str | None:
        """Turn prompt caching for one role on or off, then reload (TD-5526).

        Returns an error reply to send instead of ``setup_state``, or None.
        """
        try:
            targets(self.config, preset, tier)
            apply_edit(self.config_path, "set", ["presets", preset, tier, "prompt_cache"], on)
            self._reload_user_config()
        except (ConfigEditRefused, ConfigError) as e:
            return build_error("bad_request", str(e))
        log.info(
            "prompt caching changed",
            extra={"extra_fields": {"preset": preset, "tier": tier, "on": on}},
        )
        return None

    def _tier_cards(
        self, tiers: dict[str, TierConfig], preset: str | None = None
    ) -> dict[str, TierCard]:
        """An entry's stored numbers and last refresh, per tier. Default: the active one."""
        owner = self.config.active_preset if preset is None else preset
        cards: dict[str, TierCard] = {}
        try:
            text = config_text(self.config_path)
        except ConfigError:
            text = ""
        for name, tier in tiers.items():
            last = self._card_results.get((owner, name))
            # TD-5435: what an unset vision comes to now, and why.
            support = image_support(self.config, apply_credential_host(self.config, tier))
            cards[name] = TierCard(
                input_price=tier.input_price,
                output_price=tier.output_price,
                cache_read_price=tier.cache_read_price,
                context_window=tier.context_window,
                max_output_tokens=tier.max_output_tokens,
                card=last.status if last is not None else None,
                detail=last.detail if last is not None else None,
                shared_with=shared_with(text, owner, name) if text else [],
                vision=support.on,
                vision_source=support.source,
                cache_write_price=tier.cache_write_price,
                prompt_cache=caching(self.config, tier),
            )
        return cards

    def _host_to_persist(
        self, cred_id: str, catalog_name: str, requested: str | None
    ) -> str | None:
        """Value for ``save_credential(..., base_url=)``.

        ``None`` leaves an existing host, and inherits the shipped OpenRouter
        URL for a new openrouter-family id. A string, including empty,
        replaces it (TD-1722).
        """
        if requested is not None:
            try:
                CredentialConfig(name=catalog_name, base_url=requested or None)
            except ValidationError as e:
                if "name" in (reasons := field_reasons(e)):
                    raise ConfigError(reasons["name"], "name") from e
                raise ConfigError(
                    "The host must be a web address, such as http://127.0.0.1:8000/v1.", "base_url"
                ) from e
            return requested.strip()
        if cred_id not in self.config.credentials and is_openrouter_family(cred_id):
            default = self.config.credentials.get(DEFAULT_CREDENTIAL_ID)
            if default is not None:
                return default.base_url
        return None

    async def _store_named_key(
        self,
        api_key: str,
        credential: str | None,
        name: str | None,
        base_url: str | None = None,
    ) -> str:
        """Store a secret and ensure its catalog row (TD-1717).

        Wizard path: both optional → ``openrouter`` / "OpenRouter".
        A new name with no id slugifies; a collision gets a numeric suffix.
        ``base_url`` is the host this key talks to (TD-1722).
        """
        existing = set(self.config.credentials)
        display = (name or "").strip()
        if credential:
            cred_id = credential.strip()
        elif display:
            cred_id = allocate_credential_id(display, existing)
        else:
            cred_id = DEFAULT_CREDENTIAL_ID
        if display:
            catalog_name = display
        elif cred_id in self.config.credentials:
            catalog_name = self.config.credentials[cred_id].name
        elif cred_id == DEFAULT_CREDENTIAL_ID:
            catalog_name = "OpenRouter"
        else:
            catalog_name = cred_id
        host = self._host_to_persist(cred_id, catalog_name, base_url)
        # Before the row: a refused key must not leave a name with no key.
        check_api_key(api_key)
        save_credential(cred_id, catalog_name, path=self.config_path, base_url=host)
        await store_api_key(api_key, cred_id)
        self._reload_user_config()
        return cred_id

    def _upsert_credential_name(
        self, credential: str | None, name: str, base_url: str | None = None
    ) -> str:
        """Create or rename a catalog row without touching the secret."""
        cleaned = name.strip()
        existing = set(self.config.credentials)
        cred_id = credential.strip() if credential else allocate_credential_id(cleaned, existing)
        host = self._host_to_persist(cred_id, cleaned, base_url)
        save_credential(cred_id, cleaned, path=self.config_path, base_url=host)
        self._reload_user_config()
        return cred_id

    async def _delete_named_credential(self, credential_id: str) -> None:
        """Unbind, then drop the catalog row, then the secret (ONBOARD-01).

        The other order deleted the secret, cut the row and then failed to
        unbind, because the file then named a key it no longer declared:
        the key was gone and config.yaml no longer loaded. Every config
        write is checked before it replaces the file, so a refusal here
        leaves the key and the file as they were.

        Only a model on this computer is unbound. A hosted model with no key
        would fall back to the default key and send that to its own host,
        so a key a hosted model uses is refused with the model named.
        """
        cred_id = credential_id.strip()
        backups = self.config.fallback_bindings(cred_id)
        if backups:
            # A backup is config only (TD-5120): nothing here can unbind it,
            # and deleting its key would leave a config that no longer loads.
            raise ConfigError(
                f"The key {cred_id!r} is used by {', '.join(backups)} in config.yaml. "
                "Remove it there first."
            )
        local: list[tuple[str, str]] = []
        hosted: list[str] = []
        for preset_name, preset in self.config.presets.items():
            for tier_name, tier in preset.tier_map().items():
                if tier.credential != cred_id:
                    continue
                if is_loopback_url(tier.base_url):
                    local.append((preset_name, tier_name))
                elif (label := preset.label or preset_name) not in hosted:
                    hosted.append(label)
        if hosted:
            raise ConfigError(
                f"{', '.join(hosted)} {'uses' if len(hosted) == 1 else 'use'} this key. "
                "Remove that model or give it another key first."
            )
        # ONBOARD-01: every unbind and the entry go in one write, or none do.
        # The daemon's copy is reloaded only once that write has landed.
        remove_credential(cred_id, local, self.config_path)
        self._reload_user_config()
        try:
            await delete_api_key(cred_id)
        except KeychainLockedError:
            raise
        except KeychainError as e:
            # A catalog-only row never stored a secret. Otherwise the config
            # no longer names the key, so a secret left behind is unused.
            log.warning(
                "key removed from config; keychain item not deleted",
                extra={"extra_fields": {"credential": cred_id, "error": str(e)}},
            )

    def _cu_permissions_session(self, event: DaemonEvent) -> str | None:
        """Session to notify about computer-use permissions, or None.

        First desktop tool call (once per platform) and every typed
        integrity refuse (``permission_denied``, ``uipi``,
        ``secure_desktop``).  The panel is connection-scoped — this
        does not persist.
        """
        plat = driver_cu_platform(self.desktop_driver)
        if (
            isinstance(event, ToolCallEvent)
            and is_desktop_tool(event.name)
            and not load_shown(self.data_dir, plat)
        ):
            return event.session_id
        if isinstance(event, ToolResultEvent) and event.error_code in DesktopError.REOPEN_CODES:
            return event.session_id
        return None

    async def _cu_permissions_event(self, *, first_run: bool, reset: bool = False) -> CuPermissions:
        """Probe the host first, then the driver. Stamp first-run when asked.

        On macOS the Tauri host (``cu-agent.sock``) is the process TCC
        attributes grants to, so its report — with stale-grant detection —
        wins over the driver's; the mock driver always says granted, which
        is what the pane used to show (TD-4823). ``reset`` runs ``tccutil
        reset`` in the host and re-prompts. Neither path prompts otherwise.
        """
        raw = await host_permissions(self.data_dir, reset=reset)
        if raw is None:
            raw = await probe_report(self.desktop_driver)
        if first_run:
            mark_shown(self.data_dir, driver_cu_platform(self.desktop_driver))
        event = cu_permissions_from_report(raw, first_run=first_run)
        if (chrome := agents_chrome(self.browser_driver)) is not None:
            found = await chrome.describe()
            shown = AgentBrowser(name=found.name, version=found.version, why=found.why)
            event = event.model_copy(update={"agent_browser": shown})
        if event.platform == "macos":
            log.info(
                "cu permissions probed path=%s signing=%s screen=%s ax=%s "
                "stale_screen=%s stale_ax=%s reset=%s",
                event.actuation_path or "driver",
                event.signing or "unknown",
                event.screen_recording,
                event.accessibility,
                event.stale_screen_recording,
                event.stale_accessibility,
                reset,
            )
        return event

    async def _emit_cu_permissions(self, session_id: str, *, first_run: bool) -> None:
        """Push ``cu_permissions`` to clients attached to *session_id*."""
        event = await self._cu_permissions_event(first_run=first_run)
        payload = event.model_dump_json()
        # Every attached client at once (TD-5452): one that stopped reading
        # never holds up the next.
        attached = list(self._attached_clients.get(session_id, set()))
        await self.ws_server.deliver((conn, payload) for conn in attached)

    async def _provider_probe(
        self,
        api_key: str | None = None,
        credential: str | None = None,
        *,
        probe: KeyProbe | None = None,
    ) -> ProviderError | None:
        """One-token live call against a tier (TD-1101, TD-1717).

        With *api_key* the probe authenticates with that key directly
        (TD-1106); otherwise the stored key is read from the keychain.
        *credential* picks which stored key and prefers a tier bound to
        it so the probe hits the host that key is meant for.
        Returns None on success, the ProviderError on failure.  Raises
        KeychainError only when the keychain is consulted and fails, and
        ModelDiscoveryError when a local tier names no model and the
        endpoint cannot supply one (TD-1805) — there is nothing to probe
        with until that is settled. *probe* is the saved key's target when
        the caller already chose it.
        """
        await resolve_tier_slugs(self.config)
        # TD-5424: a CA file changed since start is followed before a client.
        await asyncio.to_thread(network_trust.recheck)
        if credential and api_key is None:
            # TD-5182: a saved key is tested only where it is already sent.
            target = probe or key_probe(self.config, credential)
            if target.tier is None:
                return ProviderError(code="key_refused", message=target.refusal)
            tier_cfg = target.tier
        else:
            tier_cfg = self.config.tier("brain")
            if credential:
                for candidate in self.config.tiers().values():
                    if resolve_credential_id(candidate, self.config) == credential:
                        tier_cfg = candidate
                        break
            tier_cfg = apply_credential_host(self.config, tier_cfg)
        # TD-5419: the probe calls no host the machine policy does not allow.
        refused = managed_guard.host_refusal(self.config.managed, tier_cfg.base_url)
        if refused is not None:
            return ProviderError(code="managed_by_policy", message=refused)
        if api_key is not None:
            client = ProviderClient(
                base_url=tier_cfg.base_url, api_key=api_key, timeout=tier_cfg.timeouts()
            )
        elif credential:
            client = await ProviderClient.from_keychain(
                tier_cfg.base_url, provider_name=credential, timeout_config=tier_cfg.timeouts()
            )
            await self._key_store_opened()
        else:
            client = await self._build_client(tier_cfg)
        client.refused = self._refused_settings
        client.api = as_asked(self.config, tier_cfg).api
        # Diagnostic / key-validation probes fail fast rather than burning
        # turn-level exponential backoff against an unreachable endpoint.
        existing = getattr(client, "retry_config", None)
        if isinstance(existing, RetryConfig):
            client.retry_config = RetryConfig(
                max_retries=min(existing.max_retries, 1),
                initial_delay=min(existing.initial_delay, 0.5),
                max_delay=min(existing.max_delay, 2.0),
            )
        response = await client.chat_completion(
            ChatCompletionRequest(
                model=tier_cfg.require_slug(),
                messages=[ChatMessage(role="user", content="ok")],
                max_tokens=1,
                stream=False,
            )
        )
        return response if isinstance(response, ProviderError) else None

    async def _validate_api_key(
        self, api_key: str | None = None, credential: str | None = None
    ) -> ApiKeyValidated:
        """Probe a key with one cheap live call (TD-1101, TD-1106, TD-1717).

        With *api_key*, the key typed in the wizard is checked directly,
        independent of keychain state; otherwise the stored key is probed.
        A one-token completion against a matching tier: the cheapest
        request that still proves the key authenticates.  The key value
        never appears in the response.  Every verdict names *credential*
        (TD-5200), so the window shows it on that key's row, and comes
        within ``KEY_TEST_LIMIT_S``.
        """

        def verdict(ok: bool, detail: str) -> ApiKeyValidated:
            return ApiKeyValidated(seq=1, ok=ok, detail=detail, credential=credential)

        probe: KeyProbe | None = None
        try:
            async with asyncio.timeout(KEY_TEST_LIMIT_S):
                if credential and api_key is None:
                    await resolve_tier_slugs(self.config)
                    probe = key_probe(self.config, credential)
                err = await self._provider_probe(api_key, credential, probe=probe)
        except TimeoutError:
            target = probe.tier if probe is not None else None
            where = target.base_url.rstrip("/") if target is not None else "the provider"
            log.warning(
                "key test passed its time limit",
                extra={"extra_fields": {"credential": credential, "limit_s": KEY_TEST_LIMIT_S}},
            )
            return verdict(False, f"No answer from {where} within {KEY_TEST_LIMIT_S:g} seconds.")
        except KeychainLockedError as e:
            return verdict(False, str(e))
        except KeychainError as e:
            await self._key_store_opened()  # it could look, and there is no such key
            return verdict(False, str(e))
        except ModelDiscoveryError as e:
            return verdict(False, str(e))
        host = probe.host.rstrip("/") if probe is not None else ""
        if err is not None and probe is not None and probe.borrowed and key_got_past_sign_in(err):
            # TD-5184: the server took the key; it just lacks the borrowed model.
            return verdict(True, f"Key accepted by {host}. No model uses it yet.")
        if err is not None:
            detail = auth_failure_message() if err.code == "auth_failed" else err.message
            return verdict(False, detail)
        if host:
            return verdict(True, f"Key accepted by {host}.")
        return verdict(True, "Key accepted by the active preset's provider.")

    # ── Add a model (TD-5172) ─────────────────────────────────────────

    async def _list_endpoint_models(self, msg: ListEndpointModels) -> EndpointModels:
        """The walkthrough's model list, with the typed or a stored key."""
        api_key = msg.api_key.strip() if msg.api_key and msg.api_key.strip() else None
        credential = msg.credential.strip() if msg.credential else ""
        if api_key is None and credential:
            # TD-5182: a saved key goes only to its own server.
            refusal = key_refusal(self.config, credential, msg.base_url)
            if refusal is not None:
                return EndpointModels(base_url=msg.base_url, error=refusal)
            try:
                api_key = await get_api_key(credential)
            except (KeychainError, NotImplementedError) as e:
                return EndpointModels(base_url=msg.base_url, error=str(e))
        return await list_endpoint_models(
            msg.base_url, api_key, api=list_api(self.config, msg.base_url)
        )

    async def _handle_add_model(self, msg: AddModel) -> str:
        """Write a single-model preset, make it active, ack with setup_state."""
        base_url = msg.base_url.strip().rstrip("/")
        credential = msg.credential.strip() if msg.credential else None
        api_key = msg.api_key.strip() if msg.api_key and msg.api_key.strip() else None
        if api_key is None and credential:
            # TD-5182: a model bound to a saved key must be on that key's server.
            refusal = key_refusal(self.config, credential, base_url)
            if refusal is not None:
                return build_error("bad_request", refusal)
        try:
            name = preset_name_for(msg.label, set(self.config.presets))
            if api_key is not None:
                credential = await self._store_named_key(api_key, None, msg.label.strip(), base_url)
                self._invalidate_stored_probe()
            window = msg.context_window or default_context_window(base_url)
            input_price = msg.input_price or 0.0
            # TD-5526: the server's own cache prices, or what a rule knows of them.
            cached = cache_prices(find_rule(self.config, base_url, msg.slug), input_price)
            for price in ("cache_read_price", "cache_write_price"):
                if (listed := getattr(msg, price)) is not None:
                    cached[price] = listed
            save_model_preset(
                name,
                label=msg.label,
                description=msg.description,
                base_url=base_url,
                slug=msg.slug,
                credential=credential,
                context_window=window,
                max_output_tokens=default_max_output(window),
                input_price=input_price,
                output_price=msg.output_price or 0.0,
                cache_read_price=cached.get("cache_read_price"),
                cache_write_price=cached.get("cache_write_price"),
                path=self.config_path,
            )
            save_active_preset(name, self.config_path)
            self._reload_user_config()
        except KeychainLockedError as e:
            return build_error("keychain_locked", str(e))
        except (KeychainError, NotImplementedError) as e:
            return build_error("key_store_failed", f"Could not store the API key: {e}")
        except ConfigError as e:
            return build_error("bad_request", str(e))
        self.config = self.config.model_copy(update={"active_preset": name})
        self._slug_snapshot = _snapshot_slugs(self.config)
        log.info("model added", extra={"extra_fields": {"preset": name}})
        await self._tell_other_windows_the_catalog()
        await self._note_phone_change(
            MODELS_AND_KEYS, f"added the model '{msg.label}' ({msg.slug})."
        )
        return (await self._setup_state_event()).model_dump_json()

    async def _handle_catalog_edit(
        self, msg: DuplicatePreset | SetPresetLabel | DeletePreset | AddGrokPreset
    ) -> str:
        """Copy, relabel, remove or add-Grok for the catalog; ack with setup_state (TD-5237).

        The catalog changes for new chats and for the next switch. A chat
        that is open keeps the snapshot it holds, a removed entry's included
        (TD-1721), and no key is touched.
        """
        try:
            if isinstance(msg, DuplicatePreset):
                made = preset_name_for(msg.label, set(self.config.presets))
                duplicate_preset(msg.source, made, msg.label, self.config_path)
                fields = {"action": "duplicate", "preset": made, "source": msg.source}
            elif isinstance(msg, SetPresetLabel):
                save_preset_label(msg.name, msg.label, msg.description, self.config_path)
                fields = {"action": "label", "preset": msg.name}
            elif isinstance(msg, AddGrokPreset):
                # TD-5258: an entry for an engine that is not here would only
                # ever fail, so it is not offered until the CLI is found.
                _path, found = await asyncio.to_thread(_probe_grok, self.config.engine.binary)
                if not found:
                    return build_error(
                        "grok_unavailable",
                        "The Grok CLI was not found on this computer. Install Grok Build "
                        "and run `grok login`, or set engine.binary in config.yaml.",
                    )
                made = preset_name_for(msg.label, set(self.config.presets))
                add_grok_preset(made, msg.label, GROK_PRESET_DESCRIPTION, self.config_path)
                fields = {"action": "add_grok", "preset": made}
            else:
                delete_preset(msg.name, self.config_path)
                fields = {"action": "delete", "preset": msg.name}
            self._reload_user_config()
        except ConfigError as e:
            return build_error("bad_request", str(e))
        if isinstance(msg, DeletePreset):
            for key in [k for k in self._card_results if k[0] == msg.name]:
                del self._card_results[key]
        log.info("model catalog edited", extra={"extra_fields": fields})
        await self._tell_other_windows_the_catalog()
        return (await self._setup_state_event()).model_dump_json()

    async def _test_model(self, preset: str | None) -> ModelTested:
        """One short message to *preset*'s model, so the user sees it answer."""
        name = preset or self.config.active_preset
        if name not in self.config.presets:
            return ModelTested(preset=name, ok=False, detail="No model is set up yet.")
        brain = self.config.presets[name].brain
        if brain is None:
            # TD-5239: a Grok entry with no model of its own.
            return ModelTested(
                preset=name,
                ok=False,
                detail="This one runs on the Grok CLI, which brings its own model. "
                "There is no model here to test.",
            )
        tier_cfg = apply_credential_host(self.config, brain)
        try:
            client = await self._client_for(tier_cfg)
            response = await client.chat_completion(
                ChatCompletionRequest(
                    model=tier_cfg.require_slug(),
                    messages=[ChatMessage(role="user", content=TEST_PROMPT)],
                    max_tokens=TEST_MAX_TOKENS,
                    stream=False,
                )
            )
        except (KeychainError, ConfigError) as e:
            return ModelTested(preset=name, ok=False, detail=str(e))
        if isinstance(response, ProviderError):
            detail = auth_failure_message() if response.code == "auth_failed" else response.message
            return ModelTested(preset=name, ok=False, detail=detail)
        reply = content_as_text(response.message.content).strip()
        return ModelTested(
            preset=name,
            ok=True,
            reply=reply[:400],
            detail="The model answered." if reply else "The model answered with no text.",
            left_out=self._left_out(tier_cfg),
            window=await self._settle_ollama_window(name, tier_cfg),
        )

    async def _settle_ollama_window(self, preset: str, tier_cfg: TierConfig) -> TestedWindow | None:
        """Make *preset* use the window Ollama really gives its model (TD-5518).

        None for a server that is not Ollama. An injected provider (tests)
        has no server to ask, and a hosted one is not somebody's Ollama.
        """
        base_url = resolve_base_url(self.config, tier_cfg)
        if self._provider is not None or not is_private_or_loopback_url(base_url):
            return None
        slug = tier_cfg.require_slug()
        credential = resolve_credential_id(tier_cfg, self.config)
        try:
            api_key = await get_api_key(credential) if credential else None
        except (KeychainError, NotImplementedError):
            return None
        writable = read_only() is None
        server = OllamaServer(base_url, api_key, load_timeout=tier_cfg.read_timeout)
        settled = await settle_window(server, slug, may_change=writable)
        if settled is None:
            return None
        if writable:
            try:
                await self._use_window(preset, base_url, slug, settled)
            except (ConfigError, OSError) as e:
                return settled.window.model_copy(
                    update={"warning": f"TST Desk could not save the model's real window: {e}"}
                )
        return settled.window

    async def _use_window(self, preset: str, base_url: str, slug: str, settled: Settled) -> None:
        """Write *settled* to every role of *preset* that runs *slug* there."""
        changed = False
        async with self._card_lock:
            await self._load_outside_config_changes()
            entry = self.config.presets.get(preset)
            for tier, own in entry.tier_map().items() if entry is not None else ():
                server = resolve_base_url(self.config, apply_credential_host(self.config, own))
                values = tier_changes(own, settled)
                if own.slug != slug or server != base_url or not values:
                    continue
                save_tier_values(preset, tier, values, path=self.config_path)
                # An older card outcome no longer describes these numbers.
                self._card_results.pop((preset, tier), None)
                changed = True
            if changed:
                self._reload_user_config()
        if changed:
            log.info(
                "ollama window settled",
                extra={"extra_fields": {"preset": preset, "window": settled.window.tokens}},
            )
            # The answer to a test is not a setup_state, so the asker is told too.
            await self._tell_windows_the_setup(exclude=None)

    def _left_out(self, tier_cfg: TierConfig) -> list[str]:
        """The settings *tier_cfg*'s model refused, so they are not sent (TD-5516)."""
        base_url = resolve_base_url(self.config, tier_cfg)
        api = as_asked(self.config, tier_cfg).api
        return self._refused_settings.left_out(base_url, tier_cfg.slug or "", api)

    def _left_out_note(self) -> str:
        """A sentence for each model of the open entry that refused a setting."""
        notes = {
            tier_cfg.slug: f". {tier_cfg.slug} refuses, so it is not sent: {', '.join(names)}"
            for tier_cfg in self.config.tiers().values()
            if (names := self._left_out(tier_cfg))
        }
        return "".join(notes.values())

    # ── Diagnostics (TD-1104 doctor) ──────────────────────────────────

    def _current_workspace(self) -> Path | None:
        """Workspace of the most recently used session, if any."""
        records = self._session_store.records()
        if not records:
            return None
        return Path(max(records, key=lambda r: r.updated_at).workspace_path)

    async def _doctor_key_provider_rows(self) -> list[DiagnosticCheck]:
        """The ``api_key`` and ``provider`` rows from one live probe.

        Both AC rows share a single one-token call: an auth failure means
        the provider IS reachable (it answered) but the key is bad; a
        transport failure means we never got far enough to judge the key.
        """
        fix_key = "Re-enter a valid key: title-bar gear → Provider API key."
        active = self.config.presets.get(self.config.active_preset)
        if active is not None and not active.has_tiers:
            # TD-5239: the Grok CLI brings its own model and sign-in.
            why = "not checked: the active model runs on the Grok CLI"
            return [
                DiagnosticCheck(name="api_key", status="skip", detail=why),
                DiagnosticCheck(name="provider", status="skip", detail=why),
            ]
        try:
            err = await self._provider_probe()
        except KeychainError as e:
            return [
                DiagnosticCheck(name="api_key", status="fail", detail=str(e), fix=fix_key),
                DiagnosticCheck(
                    name="provider",
                    status="skip",
                    detail="not checked — no API key to send",
                ),
            ]
        except ModelDiscoveryError as e:
            # The endpoint is the subject here, not the key: we never got a
            # model to ask for, so no request was made and the key verdict
            # would be invented (TD-1805).
            return [
                DiagnosticCheck(
                    name="api_key",
                    status="skip",
                    detail="not checked — no model resolved to probe with",
                ),
                DiagnosticCheck(name="provider", status="fail", detail=str(e), fix=e.fix),
            ]

        base_url = resolve_base_url(self.config, self.config.tier("brain"))
        if err is None:
            reachable = f"reachable at {base_url}{self._left_out_note()}"
            return [
                DiagnosticCheck(name="api_key", status="ok", detail="accepted by the provider"),
                DiagnosticCheck(name="provider", status="ok", detail=reachable),
            ]
        if err.code in ("connection_error", "timeout"):
            return [
                DiagnosticCheck(
                    name="api_key",
                    status="skip",
                    detail="cannot validate — the provider is unreachable",
                ),
                DiagnosticCheck(
                    name="provider",
                    status="fail",
                    detail=f"unreachable at {base_url} ({err.code})",
                    fix="Check the network or VPN, and the provider base_url in config.yaml.",
                ),
            ]
        if err.code == "auth_failed":
            return [
                DiagnosticCheck(
                    name="api_key",
                    status="fail",
                    detail="provider rejected the stored key (401)",
                    fix=fix_key,
                ),
                DiagnosticCheck(name="provider", status="ok", detail=f"reachable at {base_url}"),
            ]
        if err.code == INVALID_API_KEY:
            # Nothing was sent, so this says nothing about the provider (TD-5507).
            return [
                DiagnosticCheck(name="api_key", status="fail", detail=err.message, fix=fix_key),
                DiagnosticCheck(
                    name="provider",
                    status="skip",
                    detail="not checked — the stored key cannot be sent",
                ),
            ]
        # Any other error still means the provider answered.
        return [
            DiagnosticCheck(name="api_key", status="ok", detail="accepted by the provider"),
            DiagnosticCheck(
                name="provider", status="ok", detail=f"answered at {base_url} ({err.code})"
            ),
        ]

    async def _check_tls(self) -> DiagnosticCheck:
        """One TLS request to each hosted model host (TD-5424).

        Only the models the person added (presets and their backups), not
        every ``base_url`` the config could name: a feature that is off is
        not contacted (review of TD-5424). Doctor runs only when asked.
        """
        urls: list[str] = []

        def walk(node: object) -> None:
            # Every tier and backup, at the host it really calls: a key's
            # own host replaces the tier's (review round 15).
            if isinstance(node, TierConfig):
                # A malformed URL is not probed (review round 16).
                with contextlib.suppress(ValueError):
                    urls.append(resolve_base_url(self.config, node))
            if isinstance(node, BaseModel):
                for name in type(node).model_fields:
                    walk(getattr(node, name))
            elif isinstance(node, dict):
                for value in node.values():
                    walk(value)
            elif isinstance(node, list | tuple):
                for item in node:
                    walk(item)

        walk(self.config.presets)
        # TD-5419: Doctor asks no host the machine policy refuses.
        policy = self.config.managed
        allowed = [u for u in urls if policy.host_allowed(u)]
        if urls and not allowed:
            return DiagnosticCheck(
                name="tls",
                status="skip",
                detail="No model host was checked: your organisation's policy allows none of them.",
            )
        hosts = network_trust.https_hosts(allowed)
        checked = hosts[:_TLS_HOSTS]
        results = list(await asyncio.gather(*(network_trust.probe(h) for h in checked)))
        return _tls_row(results, network_trust.problems(), len(hosts) - len(checked))

    async def _diagnostics_report(self, *, devices_named: bool = True) -> DiagnosticsReport:
        """Run the doctor checks (TD-1104) and return the report.

        Rows in display order: daemon → ``display`` (only after a relaunch,
        TD-5427) → key → provider → git → grok_cli → workspace → steering →
        skills → optional ``mcp:<id>`` (only when
        ``mcp.servers`` is non-empty).  Blocking filesystem calls ride
        worker threads; the live provider probe is the only slow row (one
        token, worst case the provider timeout).
        """
        # TD-5424: a CA file removed since start is named, not raised.
        await asyncio.to_thread(network_trust.recheck)
        checks: list[DiagnosticCheck] = [
            # The reply itself proves reachability; the row carries versions
            # so a pasted report is self-describing.
            DiagnosticCheck(
                name="daemon",
                status="ok",
                detail=f"responding (v{self._version()}, up {self.state.uptime:.1f}s)",
            )
        ]
        if self._display_notice:
            checks.append(display_notice.doctor_row(self._display_notice))

        # API key presence first — presence is free, validity needs the probe.
        needed: list[str] = []
        for tier in self.config.tiers().values():
            cid = resolve_credential_id(tier, self.config)
            if cid and cid not in needed:
                needed.append(cid)
        missing = [cid for cid in needed if not await self._credential_is_stored(cid)]
        key_required = bool(needed)
        key_present = key_required and not missing
        if key_present or not key_required:
            rows = await self._doctor_key_provider_rows()
            if not key_required:
                # The probe still ran, so the provider verdict is real; only
                # the key verdict is meaningless for a keyless endpoint.
                rows = [_KEYLESS_KEY_ROW if r.name == "api_key" else r for r in rows]
            checks.extend(rows)
        else:
            names = [
                self.config.credentials[cid].name if cid in self.config.credentials else cid
                for cid in missing
            ]
            labeled = ", ".join(names)
            checks.append(
                DiagnosticCheck(
                    name="api_key",
                    status="fail",
                    detail=f"no API key stored for {labeled}",
                    fix="Open Settings → API keys and store the missing key.",
                )
            )
            checks.append(
                DiagnosticCheck(
                    name="provider",
                    status="skip",
                    detail="not checked — no API key to send",
                )
            )

        # TD-5399: what a newer version's unknown safety setting closed.
        for n, effect in enumerate(self.config.fail_closed, start=1):
            checks.append(
                DiagnosticCheck(
                    name=f"newer-data-{n}",
                    status="warn",
                    detail=f"{effect} Update TST Desk to that version to lift it.",
                )
            )
        checks.append(managed_guard.doctor_row(self.config))
        checks.append(await asyncio.to_thread(_check_git))
        checks.append(await asyncio.to_thread(_check_sandbox))
        checks.append(await self._check_tls())
        checks.append(await self._check_audit_chain())
        checks.append(
            await asyncio.to_thread(_check_grok, self.config.engine.binary, self.config.engine.kind)
        )

        workspace = self._current_workspace()
        if workspace is None:
            checks.append(
                DiagnosticCheck(name="workspace", status="skip", detail="no workspace open yet")
            )
            checks.append(
                DiagnosticCheck(name="steering", status="skip", detail="no workspace open yet")
            )
            checks.append(
                DiagnosticCheck(name="skills", status="skip", detail="no workspace open yet")
            )
        else:
            checks.append(await asyncio.to_thread(_check_writable, workspace))
            checks.append(await self._check_steering(workspace))
            checks.append(await self._check_skills(workspace))

        if self.config.mcp.servers:
            try:
                await self._mcp.ensure_loaded()
            except Exception:
                log.exception("mcp doctor probe failed")
            for row in self._mcp.doctor_rows():
                checks.append(
                    DiagnosticCheck(
                        name=f"mcp:{row.server_id}",
                        status=row.status,
                        detail=row.detail,
                        fix=row.fix,
                    )
                )

        # UPGRADE-02: keys config.yaml holds that this version ignores.
        if self.config.unknown_keys:
            checks.append(
                DiagnosticCheck(
                    name="config:unknown_keys",
                    status="warn",
                    detail=(
                        "config.yaml has keys this version does not know, so they are "
                        f"ignored: {', '.join(self.config.unknown_keys)}. A newer version "
                        "may use them; otherwise check them for a typo."
                    ),
                )
            )

        # ERR2B-04: a store that could not be read stays visible here too.
        for event in self._store_recoveries():
            # Two of one kind (two switches, two chats' files) are two rows (TD-5569).
            name = f"store:{event.store}"
            if any(check.name == name for check in checks):
                name = f"{name}:{event.kept_as}"
            checks.append(DiagnosticCheck(name=name, status="warn", detail=_recovery_detail(event)))

        # TD-5279: a phone permission left on is worth seeing outside Settings.
        phone_row = self.phone_store.doctor_row()
        if phone_row is not None:
            checks.append(phone_row)
        # TD-5441: so is a device with full trust, named only where the device
        # list is shown (the window, or a device with full trust).
        trust_row = self.device_trust.doctor_row(named=devices_named)
        if trust_row is not None:
            checks.append(trust_row)

        return DiagnosticsReport(seq=1, checks=checks)

    # ── Usage and cost (TD-1706) ───────────────────────────────────────
    #
    # Reads open their own connection rather than borrowing the audit
    # writer's. The writer's single drain task is what makes one sqlite
    # connection safe to use from the thread pool; a query sharing it
    # would run beside a write on that same connection and lose the
    # guarantee. WAL (set in AuditStore) is what lets a second connection
    # read while the first writes, so a separate handle is the supported
    # way to ask, not a workaround.

    def _open_audit(self) -> AuditStore:
        # UPGRADE-02: a newer version's folder keeps the log in memory, so no
        # migration or write ever reaches its audit.db.
        if read_only() is not None:
            store = AuditStore(MEMORY)
        else:
            store, self._audit_recovery = open_audit_store(
                self.data_dir, earlier_version=self._earlier_format
            )
        store.set_forward(self._audit_forward)  # TD-5422
        return store

    async def _check_audit_chain(self) -> DiagnosticCheck:
        """Verify the audit hash chain (TD-5420), in the writer's turn when it runs."""
        if self._audit_in_memory():
            # Checking the in-memory log would say "intact" about a file it never read.
            # Its spend is still read from the files on disk: name any that cannot be.
            return audit_in_memory_row(
                await asyncio.to_thread(unreadable_files, self.data_dir, True),
                await asyncio.to_thread(read_lost_at_quit, self.data_dir),
                await asyncio.to_thread(read_notes, self.data_dir),
            )
        try:
            if self._audit_writer is not None:
                report = await self._audit_writer.verify_chain()
            else:

                def _verify() -> ChainReport:
                    store = self._audit_reader()
                    try:
                        return store.verify_chain()
                    finally:
                        store.close()

                report = await asyncio.to_thread(_verify)
        except (sqlite3.Error, OSError, RuntimeError) as e:
            return audit_unreadable_row(e)
        return audit_doctor_row(report)

    async def _handle_browser_login(self, msg: LoginMessage, connection: Any) -> str:
        """The saved-login messages (TD-5472): this computer's own window only."""
        if connection is not None and (
            self.ws_server.peer_is_remote(connection)
            or self.ws_server.peer_view(connection).machine
        ):
            return build_error(
                "loopback_only", "Only the computer itself can do that.", in_reply_to=msg.type
            )
        return await handle_login_message(msg, self.browser_logins, self._browser_import_paths)

    async def _always_allow_site(
        self, found: Session, tool_call_id: str, site: str, by: Approver
    ) -> str | None:
        """Always allow on a signed-in site (TD-5471): the global list and this chat."""
        found.browser_sites.add(site)
        try:
            await self.browser_site_grants.allow_always(site)
        except OSError as exc:
            found.resolve_approval(tool_call_id, True, by=by)
            return build_error(
                "site_save_failed",
                f"Approved for this chat. {SITES_FILE} could not be saved "
                f"({exc.strerror or type(exc).__name__}), so {site} will ask again in other chats.",
                session_id=found.id,
            )
        found.resolve_approval(tool_call_id, True, by=by, outcome="always_allowed")
        return None

    def _approver(self, connection: Any, via: Via | None = None) -> Approver:
        """Who a connection is, as the audit log records an approver (TD-5421).

        A paired device's kind from the record it authenticated with, and its
        display name from the registry (never a hello feature, its key, its
        token or its address); else loopback or the legacy remote token.
        """
        if connection is None:
            return TST_DESK
        device = self.ws_server.device_of(connection)
        kind = self.ws_server.device_kind_of(connection)
        name = self.ws_server.devices.name_of(device) if device is not None else None
        return approver_of(self.ws_server.peer_view(connection), device, kind, name, via)

    def _audit_in_memory(self) -> bool:
        return read_only() is not None or (
            self._audit_recovery is not None and self._audit_recovery.memory_only
        )

    def _audit_reader(self) -> AuditStore:
        # A run whose audit log is in memory has nothing on disk to read.
        if self._audit_in_memory():
            return AuditStore(MEMORY)
        return AuditStore(audit_db_path(self.data_dir))

    async def _prior_spend(self, session_id: str) -> PriorSpend:
        """What *session_id* spent before now (JOURNEY1-14). Raises if unreadable.

        Read from the writer's store and every audit.db of the folder: the
        files set aside (TD-5420, round 4) and, when this run's log is in
        memory (locked, unwritable, a newer version's folder, or a file the
        guard could not move), audit.db itself, read-only. If any of them
        cannot be read the spend is unknown, not $0: the chat pauses rather
        than get its budget back (TD-5403 review).
        """
        writer = self._audit_writer
        if writer is not None:
            return await writer.read_spend(session_id, self.data_dir)
        # No writer yet: the folder's files, read-only. Opening a store here
        # created audit.db in a thread nothing waits for, racing the writer's
        # own open; the loser saw a half-done migration and the whole log was
        # set aside as damaged (found while checking TD-5400). Only tests and
        # harnesses start a chat before the writer opens.
        return await asyncio.to_thread(session_spend, None, session_id, self.data_dir)

    async def _usage_report(self) -> UsageReport:
        """Every usage bucket, split by tier, from every audit.db of the folder.

        Raises ``sqlite3.Error`` when one cannot be read (TD-5420, round 4).
        """
        folder = self.data_dir

        def rows_of(store: AuditStore) -> list[UsageRollup]:
            return [
                UsageRollup(
                    bucket=row.bucket,
                    key=row.key,
                    tier=row.tier,
                    prompt_tokens=row.prompt_tokens,
                    cached_prompt_tokens=row.cached_prompt_tokens,
                    completion_tokens=row.completion_tokens,
                    cost=row.cost,
                    classifier_cost=row.classifier_cost,
                )
                for bucket, limit in _USAGE_LIMITS.items()
                for row in usage_rollup(store, bucket, limit, folder)
            ]

        writer = self._audit_writer
        if writer is not None:
            # In the writer's turn, from its own store: a memory-only run counts too.
            return UsageReport(seq=1, rows=await writer.read_store(rows_of))

        def _query() -> list[UsageRollup]:
            store = self._audit_reader()
            try:
                return rows_of(store)
            finally:
                store.close()

        return UsageReport(seq=1, rows=await asyncio.to_thread(_query))

    async def _read_audit(self, read: Callable[[AuditStore], _R]) -> _R:
        """``read`` on the writer's own store in its turn, or on a reader with no writer."""
        writer = self._audit_writer
        if writer is not None:
            return await writer.read_store(read)

        def _query() -> _R:
            store = self._audit_reader()
            try:
                return read(store)
            finally:
                store.close()

        return await asyncio.to_thread(_query)

    async def _usage_export(self, fmt: Literal["jsonl", "csv"]) -> str:
        """Write the TD-903 export to the daemon's exports directory.

        Its rows are read as the usage report's are (review round 10): from
        the writer's own store in its turn, so writes a lock kept count, and
        from every audit.db of the folder, so a memory-only run's export
        holds the files on disk too. The file is written outside that turn.
        """
        # To the microsecond, so that two of the same second are two files (TD-5606).
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        path = self.data_dir / "exports" / f"usage-{stamp}.{fmt}"
        folder, in_memory = self.data_dir, self._audit_in_memory()
        write = write_csv if fmt == "csv" else write_jsonl

        def _rows_of(store: AuditStore) -> list[dict[str, object]]:
            return export_rows(store, folder, in_memory)

        def _read() -> list[dict[str, object]]:
            store = self._audit_reader()
            try:
                return _rows_of(store)
            finally:
                store.close()

        async def _write() -> int:
            writer = self._audit_writer
            if writer is not None:
                found = await writer.read_store(_rows_of)
            else:
                found = await asyncio.to_thread(_read)
            return await asyncio.to_thread(write, found, path)

        try:
            rows = await _write()
        except OSError as e:
            # A half-written export must not be reported as a success.
            return build_error("export_failed", f"Could not write the usage export: {e}")
        except ChainBroken as e:
            # TD-5420: rows from a log that fails its check are not handed out.
            return build_error("export_failed", f"The usage export was not written: {e}")
        except sqlite3.Error as e:
            # A kept audit.db that cannot be read: a short export would
            # understate the spend, as a short report would (review round 5).
            return build_error("export_failed", f"The usage export was not written: {e}")
        log.info(
            "usage exported",
            extra={"extra_fields": {"format": fmt, "rows": rows}},
        )
        return UsageExported(seq=1, format=fmt, path=str(path), rows=rows).model_dump_json()

    async def _check_steering(self, workspace: Path) -> DiagnosticCheck:
        """Steering stack parses: resolution runs and imports land."""
        try:
            assembled = await ContextAssembler(
                resolver=SteeringFileResolver(
                    claude_global_fallback=self.config.steering.claude_global_fallback,
                )
            ).assemble(
                workspace,
                approved_imports=_approved_import_allowlist(workspace, self.workspace_trust),
            )
        except Exception as e:  # resolution is designed not to raise; report if it does
            return DiagnosticCheck(
                name="steering",
                status="fail",
                detail=_relativize_paths(f"steering resolution failed: {e}", workspace),
                fix="Fix the malformed steering file and re-run Doctor.",
            )
        issues = assembled.import_issues
        if issues:
            more = f" (+{len(issues) - 1} more)" if len(issues) > 1 else ""
            return DiagnosticCheck(
                name="steering",
                status="fail",
                detail=append_steering_notice(
                    _relativize_paths(f"{issues[0]}{more}", workspace),
                    assembled.notices,
                ),
                fix="Fix or remove the broken @import in the named file.",
            )
        return DiagnosticCheck(
            name="steering",
            status="ok",
            detail=append_steering_notice(
                f"{len(assembled.sources)} steering source(s) parsed",
                assembled.notices,
            ),
        )

    async def _check_skills(self, workspace: Path) -> DiagnosticCheck:
        """Skills found, and the frontmatter keys each one ignored (TD-5107).

        A skill with keys TST Desk does not act on still loads, so the row
        stays ok; it names those keys so the user sees what was dropped.
        """
        try:
            skills = await list_workspace_skills_async(
                workspace,
                claude_global_fallback=self.config.steering.claude_global_fallback,
            )
        except OSError as e:
            return DiagnosticCheck(
                name="skills",
                status="fail",
                detail=_relativize_paths(f"skill discovery failed: {e}", workspace),
                fix="Make the named skills folder readable and re-run Doctor.",
            )
        except Exception as e:  # discovery is designed not to raise; report if it does
            # One bad skill must cost this row, never the whole report: an
            # escaped error closes the window's connection with no report.
            return DiagnosticCheck(
                name="skills",
                status="fail",
                detail=_relativize_paths(f"skill discovery failed: {e}", workspace),
                fix="Fix or remove the skill file that discovery stopped on and re-run Doctor.",
            )
        return DiagnosticCheck(name="skills", status="ok", detail=skills_doctor_detail(skills))

    async def run(self) -> None:
        """Start the daemon and run until shutdown is requested."""
        log.info(
            "starting",
            extra={"extra_fields": {"version": self._version(), "data_dir": str(self.data_dir)}},
        )
        # Before restore. A signal during rehydrate has to arm the budget;
        # the port file is not written until serve, but a stuck restore
        # must still end. Windows console close releases the port file on
        # the handler thread — the process can die when that handler
        # returns — then asks for this same shutdown.
        install_posix_shutdown_signals(self._on_signal)
        install_windows_console_shutdown(self._on_signal, self.data_dir)

        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)

            # Learned token ratios outlive a restart (TD-5013). Before
            # revive, so a restored loop's first call is already scaled and
            # its workspace map sized from the brain's ratio. Never raises.
            # Off the loop, like the audit open below, so a slow disk never
            # blocks it; the start count moves when each step ends (TD-5396).
            await asyncio.to_thread(enable_calibration_persistence, self.data_dir)
            # TD-5435: so are hosts' answers on which models take images, so
            # a send right after a restart needs no listing to be offered them.
            await asyncio.to_thread(enable_vision_persistence, self.data_dir)
            self._start_step("read token ratios")

            # Audit writer before revive so restored loops can record calls.
            # A damaged or unwritable audit.db never stops the start (ERR2B-06).
            self._audit_writer = AuditWriter(await asyncio.to_thread(self._open_audit))
            self._start_step("opened the audit log")
            self._audit_writer.start()
            self._record_sandbox_egress()

            # Rehydrate sessions from the registry plus any persisted
            # transcript, in the background once the port is open (the 0.5.4
            # start-up fix): a long-used install took longer than the host's
            # wait to revive every chat before it listened. A chat that is
            # used first is revived first, alone.
            await self._finish_deletions()
            self._prepare_restore()

            # A signal during start already requested shutdown. Do not
            # bind a port just to tear it down.
            if not self._shutdown_event.is_set():
                # If the host told us its PID, watch it: if the host dies
                # (including by force-quit) we must not become an orphan.
                if self._parent_pid is not None:
                    self._tasks.append(asyncio.create_task(self._parent_watchdog(self._parent_pid)))

                with contextlib.suppress(asyncio.CancelledError):
                    await self._serve()
        finally:
            try:
                await self._shutdown()
            finally:
                self._shutdown_budget.finish()
                remove_posix_shutdown_signals()
                remove_windows_console_shutdown()
                cu_gate.unbind()
                if folder_trust_bound() is self.folder_trust:
                    bind_folder_trust(None)

        log.info(
            "stopped",
            extra={"extra_fields": {"uptime": f"{self.state.uptime:.1f}s"}},
        )

    def _shows_whole_card(self, connection: Any, peer: PeerView) -> bool:
        """Who is sent a folder's own text and may trust it.

        This computer's window, which asked for it; or any paired device
        (phone or machine) the computer gave full trust that asked for it
        (TD-5441). Never an untrusted remote peer or a client that did not ask.
        """
        if peer.local_card_asked and self.hub.holds_full_trust(connection):
            return True
        if peer.machine:
            return False
        return peer.local_card and not peer.remote and not peer.phone

    async def _send_local_card(self, connection: Any, peer: PeerView, session: Session) -> None:
        """The folder trust card's own text, to this computer's window only (TD-5401).

        Not through the event log or the wire scrub, by design: it is built
        here, written to the one connection and kept nowhere. A phone,
        another computer or a bridge gets only the logged, redacted copy.
        """
        # Only the window, which asked for it: not a phone, another computer,
        # a bridge, or a loopback CLI that may write what it gets to a file.
        # A device with full trust is the window here (TD-5441).
        if not self._shows_whole_card(connection, peer):
            return
        local = await asyncio.to_thread(folder_trust_local, session.id, session.workspace_path)
        if local is not None and local.files:
            await self.ws_server.push(connection, local.model_dump_json())

    @property
    def skip_all_approvals(self) -> bool:
        """Skip-all as saved, unless a newer version's policy key closed it (TD-5399),
        or the machine policy pins it (TD-5419)."""
        found, pinned = self.config.managed.pinned("policy.skip_all")
        saved = pinned if found and isinstance(pinned, bool) else self._skip_all_saved
        return saved and not self.config.policy_closed

    @skip_all_approvals.setter
    def skip_all_approvals(self, enabled: bool) -> None:
        self._skip_all_saved = enabled

    async def _plan_support_bundle(self) -> str:
        """Build the support bundle now and keep it; answer with what it holds (TD-5425)."""
        try:
            plan = await self._build_support_bundle()
        except OSError as e:
            return build_error(
                "support_bundle_failed",
                f"The support bundle could not be put together: {e}",
                in_reply_to="plan_support_bundle",
            )
        except Exception as e:
            # Not a generic internal error: the person is told what failed.
            log.exception("support bundle could not be built")
            return build_error(
                "support_bundle_failed",
                f"The support bundle could not be put together ({type(e).__name__}); "
                "the log has the details.",
                in_reply_to="plan_support_bundle",
            )
        # Saving writes exactly this: the entries the person saw.
        self._support_plan = plan
        return SupportBundlePlan(
            plan_id=plan.plan_id,
            entries=[
                SupportBundleEntry(name=e.name, what=e.what, size_bytes=len(e.data))
                for e in plan.entries
            ],
        ).model_dump_json()

    async def _build_support_bundle(self) -> support_bundle.BundlePlan:
        # TD-5425 review: no device named, and the workspace in plain words.
        report = await self._diagnostics_report(devices_named=False)
        chain: AuditChainCheck | Exception
        try:
            chain = await chain_status(self._read_audit, self.data_dir, self._audit_in_memory())
        except (sqlite3.Error, OSError, RuntimeError) as e:
            chain = e
        return await asyncio.to_thread(
            support_bundle.build,
            data_dir=self.data_dir,
            config_path=self.config_path,
            version=self._version(),
            report=report,
            workspace=self._current_workspace(),
            policy=self.config.managed,
            chain=chain,
        )

    async def _save_support_bundle(self, msg: SaveSupportBundle) -> str:
        """Write the bundle a plan showed, owner-only, to the exports folder (TD-5425)."""
        plan = self._support_plan
        if plan is None or plan.plan_id != msg.plan_id:
            return build_error(
                "support_bundle_not_planned",
                "Ask what the support bundle will hold first, then save that one.",
                in_reply_to=msg.type,
            )
        path = support_bundle.bundle_path(self.data_dir / "exports")
        try:
            size = await asyncio.to_thread(support_bundle.write_bundle, plan, path)
        except OSError as e:
            return build_error(
                "support_bundle_failed",
                f"Could not write the support bundle: {e}",
                in_reply_to=msg.type,
            )
        except Exception as e:
            log.exception("support bundle could not be written")
            return build_error(
                "support_bundle_failed",
                f"Could not write the support bundle ({type(e).__name__}); "
                "the log has the details.",
                in_reply_to=msg.type,
            )
        self._support_plan = None
        log.info(
            "support bundle saved",
            extra={"extra_fields": {"entries": len(plan.entries), "size_bytes": size}},
        )
        return SupportBundleSaved(path=str(path), size_bytes=size).model_dump_json()

    async def _handle_undo_space(self, msg: GetUndoSize | FreeUpUndo) -> str:
        """What undo takes on this computer's disk, or all of it freed up (TD-5585)."""
        freed = await self._undo.free_up() if isinstance(msg, FreeUpUndo) else None
        return UndoSize(size_bytes=await self._undo.size(), freed_bytes=freed).model_dump_json()

    async def _handle_data_backup(self, msg: PlanDataBackup | ContinueWithBackup) -> str:
        """Plan, or make, the backup that lets this version carry on (TD-5399)."""
        newer = read_only()
        if newer is None:
            kind = msg.type
            return build_error(
                "not_read_only",
                "This data folder is this version's already; there is nothing to carry on from.",
                in_reply_to=kind,
            )
        if isinstance(msg, PlanDataBackup):
            chosen = await asyncio.to_thread(data_backup.plan, self.data_dir, newer.written_by)
            # Continue copies exactly this: the target and files the person saw.
            self._backup_plan = chosen
            return DataBackupPlan(
                target=str(chosen.target),
                files=chosen.files,
                size_bytes=chosen.size_bytes,
                free_bytes=chosen.free_bytes,
                enough_space=chosen.enough_space,
                written_by=newer.written_by,
            ).model_dump_json()
        confirmed = self._backup_plan
        if confirmed is None:
            return build_error(
                "backup_not_planned",
                "Ask for the backup's size first, then confirm it.",
                in_reply_to=msg.type,
            )
        self._backup_plan = None
        carried = frozenset(
            k
            for k in self.config.unknown_keys
            if k.split(".", 1)[0] in STRICT_SECTIONS or ".overrides." in f".{k}."
        )
        done = await asyncio.to_thread(
            data_backup.continue_with_backup,
            self.data_dir,
            self._version(),
            newer.written_by,
            confirmed,
            carried,
        )
        return DataBackupDone(
            ok=done.ok,
            target=str(done.target),
            files=done.files,
            size_bytes=done.size_bytes,
            error=done.error,
        ).model_dump_json()

    def _record_sandbox_egress(self) -> None:
        """Every sandbox proxy allow and deny goes to this daemon's audit log (TD-5306)."""
        writer = self._audit_writer
        if writer is None:
            return

        async def record(decision: EgressDecision) -> None:
            writer.record_network_egress(decision)

        egress.set_recorder(record)

    async def _serve(self) -> None:
        """Main serving loop — start subsystems and wait for shutdown."""
        if self._audit_writer is None:
            self._audit_writer = AuditWriter(self._open_audit())
            self._audit_writer.start()
            self._record_sandbox_egress()
        if self._recoveries():
            await self._note_told(shown=False)
        # TD-5223: a stop-file left from before (or made by another tool)
        # stops this daemon too, and later changes to it are followed. Read
        # before the door opens (TD-5574): a window that came in between was
        # told nothing of it, and the watch below then saw no change to tell.
        engaged, reason = await asyncio.to_thread(cu_stopfile.stop_state)
        if engaged:
            self.set_computer_use_killed(True, write_file=False)
            self._cu_reason = reason
        await asyncio.to_thread(git_outside.load, self.data_dir / space_folders.FOLDER_NAME)
        old_spaces = None
        if read_only() is None:  # a newer version's folder is left as it is
            old_spaces = await asyncio.to_thread(space_folders.set_aside, self.data_dir)
        await self.ws_server.start()
        self._remember_remote_port()
        if self.start_heartbeat is not None:
            # Listening now; the beat goes on, from the event loop, until
            # every chat is revived (the audit of 0.5.8).
            self.start_heartbeat.advance("listening")
        self._restore_started = True
        self.telegram_alerts.start()
        self._tasks.append(asyncio.create_task(self._restore_in_background(), name="revive"))
        if sys.platform == "darwin":
            from .cu_host import start_cu_socket

            self._cu_server = await start_cu_socket(self.data_dir)
        # The expiry hook has to exist before a job can send. Otherwise a
        # dead Google grant is only visible the next time Settings opens.
        self._google_coordinator()
        self._tasks.append(asyncio.create_task(self._scheduler_loop()))
        self._tasks.append(
            asyncio.create_task(self._card_refresh_loop(), name="model-card-refresh")
        )
        self._tasks.append(asyncio.create_task(self._cu_stop_watch(), name="cu-stop-watch"))
        self._tasks.append(
            asyncio.create_task(self._code_feed.run(self._shutdown_event), name="code-feed")
        )
        self._tasks.append(
            asyncio.create_task(self._undo.expire_daily(self._shutdown_event), name="undo-expiry")
        )
        self._tasks.append(
            asyncio.create_task(self._clear_out_spaces(old_spaces), name="spaces-clear-out")
        )
        # TD-5294: probe the sandbox once off the loop, so the first shell
        # call and approval card read a cached answer.
        self._tasks.append(
            asyncio.create_task(asyncio.to_thread(sandbox_status), name="sandbox-probe")
        )
        self._arm_phone_permission_expiry()
        await self._shutdown_event.wait()

    async def _clear_out_spaces(self, gone: Path | None) -> None:
        """What the closed-off spaces of the last run left, and of projects without a chat."""
        if read_only() is not None:
            return
        chats = [Path(record.workspace_path) for record in self._session_store.records()]
        try:
            await asyncio.to_thread(space_folders.clear_out, self.data_dir, gone, chats)
        except OSError as e:
            log.warning(
                "old files of the closed-off spaces could not be deleted",
                extra={"extra_fields": {"error": str(e)}},
            )

    async def _shutdown(self) -> None:
        """Graceful shutdown: cancel tasks, close sockets, flush.

        No model is asked for anything here (TD-5581): a chat's memory
        summary is made while the app runs, once the chat has been quiet.

        The port file is released before the log line. ``emit`` takes
        the logging lock, and a callback that logs first never reaches
        later cleanup if that lock is stuck (see ``_on_signal``). The
        host also kills this process a few seconds after asking it to
        stop, which is shorter than a close handshake against a client
        that never answers.

        New local turns are refused from the first line, and a turn that
        is still working gets ``SHUTDOWN_SETTLE_SECONDS`` to finish
        before the loops are cancelled (TD-5023). The log line names why
        this process is stopping (TD-5021).
        """
        self._drain.close()
        release_port_file(self.data_dir)
        # An unnamed reason is an embedder setting the event itself, or
        # serve failing before anything asked.
        fields = {"reason": self._shutdown_reason or "other"}
        if self._shutdown_reason == "drain" and self._shutdown_trigger is not None:
            fields["trigger"] = self._shutdown_trigger
        log.info("shutting down", extra={"extra_fields": fields})
        busy = _works
        if self._ends_work is not None:
            await self._end_all_work(self._ends_work)
            busy = _stops
        await self._wait_for_open_turns(SHUTDOWN_SETTLE_SECONDS, busy=busy)
        phases = ShutdownPhases()
        # TD-5574: the turns' own rows first, before anything else takes of the 5 s.
        if self._audit_writer is not None:
            await phases.run("audit_turns", self._audit_writer.settle(held=False))
        try:
            await self._shutdown_subsystems(phases)
        finally:
            # TD-5603: arm the 0.5 s SQLite WAL budget once no turn works any more, after
            # runner.cancel (LAST_WORDS_SECONDS = 1.0 s) has finished (W3B-11).
            self._logs_until = time.monotonic() + QUIT_EMPTIES_LOGS_SECONDS
            # After every chat and summary that was under way: a model call has its row
            # when it is cut off, which went missing when the log was closed first (TD-5574).
            if self._audit_writer is not None:
                await phases.run("audit", self._audit_writer.close(self._logs_until))
                self._audit_writer = None
            self._audit_forward.close()
            await phases.run("provider", self._close_provider_clients())
            # No chat takes a point any more (``_shutdown_subsystems``).
            await phases.run(
                "undo_store",
                asyncio.to_thread(close_undo_stores, self.data_dir, until=self._logs_until),
            )
            # Last: every step above may still log an event or change a chat's
            # row, and no write into the data folder may land after run()
            # returns. A loop or task cancelled above may have left one in its
            # thread (see data_writes).
            await phases.run("data_writes", settle_data_writes())
            await phases.run("session_store", self._session_store.flush())
            await phases.run("approvals", self._keep_approvals())
            # TD-5129: write any reply text still buffered, then let go of the
            # file. After the last event write, so none opens it again; and
            # after the list, since a deleted chat's words may take a moment.
            await phases.run("session_index", asyncio.to_thread(self._close_session_index))
            phases.log_if_slow()
        log.info("shutdown complete")

    async def _end_all_work(self, by: Approver) -> None:
        """Stop every turn as the person's Stop does, so that none goes on after the next
        start (TD-5603): also those that this engine has not taken up yet."""
        self._in_flight.stop_all(by)
        if read_only() is None:
            await forget_cut_runs(self.data_dir, self._in_flight)
        await self._put_chats_away(by)
        # First what says that they go on, for all: the engine may be killed after 5 s.
        stood = [
            record
            for record in list(self._restore_pending.values())
            if read_only() is None and await self._forget_place(record)
        ]
        for lock in list(self._restore_locks.values()):
            async with lock:
                pass
        for record in stood:
            try:
                await self._ensure_restored(record.session_id)
            except Exception:  # it is sealed when the chat is next used
                log.exception(
                    "a stopped chat could not be opened",
                    extra={"extra_fields": {"session_id": record.session_id}},
                )
        await self._put_chats_away(by)

    async def _put_chats_away(self, by: Approver) -> None:
        chats = self.session_registry.all_sessions()
        ended = await asyncio.gather(*(sess.put_away(by) for sess in chats), return_exceptions=True)
        for sess, error in zip(chats, ended, strict=True):
            if isinstance(error, Exception):
                log.error(
                    "a chat could not be stopped",
                    extra={"extra_fields": {"session_id": sess.id, "error": str(error)}},
                )

    async def _forget_place(self, record: SessionRecord) -> bool:
        """Whether a start would go on with this chat. It does so no more."""
        sid = record.session_id
        store = self._session_persist
        rows = await asyncio.to_thread(store.load_queue, sid)
        came = any(row.pop("came_in_hold", False) for row in rows)
        came = came or (bool(rows) and await self._begins_from_queue(record, rows))
        stands = await asyncio.to_thread(store.load_turn, sid) is not None
        jobs = await asyncio.to_thread(store.load_jobs, sid)
        waits = isinstance(jobs, dict) and jobs.get("waits") is True  # for a command (TD-5602)
        run = await self._kept_run(record) is not None
        if not (came or stands or waits or run or record.server_wait is not None):
            return False
        try:
            await write_off_loop(store.save_turn, sid, None)
            await write_off_loop(store.save_run, sid, None)
            if isinstance(jobs, dict) and waits:
                # What a crash left of them is ended when the chat is opened, right after this.
                await write_off_loop(store.save_jobs, sid, {**jobs, "waits": False})
            if came:
                rows = [{**row, "held": True} for row in rows]
                await write_off_loop(store.save_queue, sid, rows)
            await self._session_store.set_server_wait(sid, None)
        except OSError as e:
            log.error(
                "a chat's place could not be removed",
                extra={"extra_fields": {"session_id": sid, "error": str(e)}},
            )
        return True

    async def _shutdown_subsystems(self, phases: ShutdownPhases) -> None:
        """Close sockets, sessions, and writers. Does not wait on the provider."""
        if self._github is not None:
            await phases.run("github", self._github.aclose())
        if self._microsoft is not None:
            await phases.run("microsoft", self._microsoft.aclose())
        if self._google is not None:
            await phases.run("google", self._google.aclose())
        if self._cu_server is not None:
            from .cu_host import stop_cu_socket

            await phases.run("cu_socket", stop_cu_socket(self.data_dir))
            self._cu_server = None

        # Stop the WebSocket server. The port file was released above,
        # before this await; stop releases it again only if it still
        # names this process.
        await phases.run("bridge", self.hub.stop())
        await phases.run("ws_stop", self.ws_server.stop())

        # Stop session loops
        sessions = await self.session_registry.list_sessions()
        # All at once: each writes the chat list as it ends, and those that wait for the
        # disk together share one write (TD-5603).
        runners = [(s.id, self.session_registry.get_runner(s.id)) for s in sessions]
        ends = [
            phases.run(f"cancel {session_id[:8]}", runner.cancel(reason=SHUTDOWN_REASON))
            for session_id, runner in runners
            if runner is not None
        ]
        for failed in await asyncio.gather(*ends, return_exceptions=True):
            if isinstance(failed, Exception):
                log.error("a chat could not be stopped", exc_info=failed)

        await self._extractions.stop()
        self._memory_back.stop()
        for wait in self._quiet_chats.values():
            wait.cancel()

        # Cancel streaming tasks
        for task in list(self._streaming_tasks.values()):
            if not task.done():
                task.cancel()
        await phases.run("stay_awake", self.awake.close())
        await phases.run("telegram_alerts", self.telegram_alerts.close())
        if self._streaming_tasks:
            await phases.run(
                "streaming",
                asyncio.gather(*self._streaming_tasks.values(), return_exceptions=True),
            )
            self._streaming_tasks.clear()

        # Cancel remaining daemon tasks (e.g. the parent watchdog)
        if self._list_push is not None:
            self._tasks.append(self._list_push)
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await phases.run(
                "tasks",
                asyncio.gather(*self._tasks, return_exceptions=True),
            )
            self._tasks.clear()

        # What the stopped chats still had to write, before the slower steps below.
        # ``_shutdown`` closes the log itself.
        if self._audit_writer is not None:
            await phases.run("audit_drain", self._audit_writer.settle(held=True))

        await phases.run("desktop", self.desktop_driver.aclose())
        if self.ax_driver is not None:
            await phases.run("accessibility", self.ax_driver.aclose())
        await phases.run("browser", self.browser_driver.aclose())
        await phases.run("mcp", self._mcp.aclose())
        await phases.run("read_aloud", self.read_aloud.aclose())
        # TD-5139: language servers are the daemon's children.
        from .lsp import default_pool

        await phases.run("lsp", default_pool().aclose())
        # TD-5585: a look at a project that is under way ends without its point.
        for session in sessions:
            if session.undo is not None:
                session.undo.close()

    def _clear_deleted_words(self) -> None:
        """Take the words of deleted chats out of the search file, beside the work (TD-5569)."""
        if self._words_clearing is not None:
            self._words_clearing.cancel()  # it waits to try again; now is sooner
        self._words_clearing = asyncio.create_task(self._clear_until_gone(), name="deleted-words")
        self._tasks.append(self._words_clearing)

    async def _clear_until_gone(self) -> None:
        """Try again while the file still notes such words (TD-5606): with the disk
        full, they stayed until the next deletion, quit or start."""
        pause = _WORDS_AGAIN_S
        while True:
            await asyncio.to_thread(self._session_index.clear_words)
            if not await asyncio.to_thread(self._session_index.words_left):
                return
            await asyncio.sleep(pause)
            pause = min(2 * pause, _WORDS_AGAIN_MAX_S)

    def _close_session_index(self) -> None:
        self._session_index.flush()
        left = self._shutdown_budget.left()
        within = None if left is None else left - _INDEX_CLOSE_S
        self._session_index.close(within, until=self._logs_until)

    async def _close_provider_clients(self) -> None:
        """Drop HTTP pools opened for this process. Never logs a secret."""
        clients = list(self._clients.values())
        self._clients.clear()
        if self._provider is not None and self._provider not in clients:
            clients.append(self._provider)
        for client in clients:
            await _close_client(client)

    def _on_signal(self) -> None:
        """Request the same shutdown the websocket message uses.

        Arm the budget before logging. ``emit`` takes the logging lock;
        a callback that logs first never sets the event if that lock is
        stuck, and the process stays up until something else kills it.
        """
        self._request_shutdown("signal")
        log.info("signal received")

    def _request_shutdown(self, reason: str) -> None:
        """Ask for shutdown and start the 5 s budget (TD-5021).

        Every trigger comes through here (the signal, the host going away,
        the websocket ``shutdown``), so none of them can hang for good.
        Logs nothing, for the reason ``_on_signal`` gives: the caller logs
        after. A request while a drain hold is up is the restart the drain
        was for, so its reason is ``drain``; *reason* is kept as the
        trigger, so the log still says which path it was.
        """
        if self._shutdown_reason is None:
            self._shutdown_reason = "drain" if self._drain.active else reason
            self._shutdown_trigger = reason
        self._shutdown_event.set()
        self._shutdown_budget.arm(self.data_dir)

    def _takes_now(self, msg: ClientMessageT) -> bool:
        """Whether *msg* is taken though a drain holds: its turn begins afterwards (TD-5603).

        Not what a restart would lose: the answer that a ``tst run`` waits for, and in a chat
        whose turns don't go on afterwards (Grok) anything but plain words.
        """
        if not self._drain.takes_messages or not isinstance(msg, _TAKEN_BETWEEN_STEPS):
            return False
        words = isinstance(msg, UserMessage) and not msg.attachments
        if isinstance(msg, UserMessage) and not msg.wait_for_server:
            return False
        found = self.session_registry.get(msg.session_id)
        return found is None or found.turns_go_on or words

    async def _open_local_turns(self) -> tuple[list[str], list[str], list[str]]:
        """``(running, paused, awaiting_approval)``: ids of this computer's open turns.

        The registry holds only local sessions; a bridged row lives in the
        hub. Only a running turn can finish by itself. A paused one (at
        a cap) and one parked on an approval wait on the person, so each is
        listed apart (TD-5155). So is one that waits for its model server,
        maybe for hours, or stands between two steps for the drain (TD-5603):
        a restart goes on with both.
        """
        running: list[str] = []
        paused: list[str] = []
        waiting: list[str] = []
        for sess in await self.session_registry.list_sessions():
            if _busy_now(sess):
                running.append(sess.id)
            elif sess.at_work:
                (waiting if sess.state == "awaiting_approval" else paused).append(sess.id)
        return running, paused, waiting

    async def _wait_for_open_turns(
        self,
        seconds: float,
        *,
        stop: Callable[[], bool] | None = None,
        busy: Callable[[Session], bool] = _works,
    ) -> None:
        """Poll until no local chat is *busy* any more, *seconds* pass, or *stop*.

        A turn parked on an approval, paused for the person or held between
        two steps is not waited on (``Session.in_a_step``).
        """
        deadline = time.monotonic() + seconds
        while stop is None or not stop():
            sessions = await self.session_registry.list_sessions()
            if not any(busy(sess) for sess in sessions):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(min(DRAIN_POLL_SECONDS, remaining))

    async def _drain_turns(self, msg: Drain) -> str:
        """Hold new local turns, let open ones finish, save, answer (TD-5023).

        With ``between_steps`` the open ones needn't finish: each waits at its
        next step, messages are taken, and a restart goes on from there (TD-5603).

        The hold covers the wait and then ``hold_s`` more: long enough to
        swap the build and restart the host, and it ends by itself. 0/0
        releases it and changes nothing else.

        Shutdown, a release or a later drain ends the wait early, and this
        drain then leaves the hold as it finds it. The server's close waits
        for this handler, so a drain still polling would hold shutdown
        until the budget killed the process; and a release must not come
        back when the turn it gave up on finishes.
        """
        release = msg.timeout_s == 0 and msg.hold_s == 0
        if release:
            self._drain.hold_for(0)
        else:
            between = msg.between_steps
            mine = self._drain.hold_for(msg.timeout_s + msg.hold_s, between_steps=between)

            def superseded() -> bool:
                return self._shutdown_event.is_set() or self._drain.generation != mine

            await self._wait_for_open_turns(msg.timeout_s, stop=superseded, busy=_busy_now)
            if not superseded():
                self._drain.hold_for(msg.hold_s, between_steps=between)
            for sess in await self.session_registry.list_sessions():
                if sess.state not in TERMINAL_STATES:
                    await sess.conversation_changed()
        running, paused, waiting = await self._open_local_turns()
        log.info(
            "drain released" if release else "drained",
            extra={
                "extra_fields": {
                    "timeout_s": msg.timeout_s,
                    "hold_s": msg.hold_s,
                    "running": len(running),
                    "paused": len(paused),
                    "awaiting_approval": len(waiting),
                }
            },
        )
        return DrainResult(
            drained=not running and not paused and not waiting,
            running=running,
            paused=paused,
            awaiting_approval=waiting,
            hold_until=self._drain.until,
        ).model_dump_json()

    async def _restore_sessions(self) -> None:
        """Rehydrate the registry. Revive only when a conversation snapshot exists.

        Events without a conversation are loaded for replay so the window
        can show what was saved — the session stays ``interrupted`` and
        will not accept a new message. That is the honest reading: we
        have a transcript, not a model context.

        Newest first, so the chats a person is likely to open are ready
        soonest; one already revived on demand is skipped.
        """
        if not self._restore_pending:
            self._prepare_restore()
        total = len(self._restore_pending)
        order = sorted(self._restore_pending.values(), key=lambda r: r.updated_at, reverse=True)
        for done, record in enumerate(order, start=1):
            if self._shutdown_event.is_set():
                return
            # One chat that cannot be revived must not stop the rest
            # (review of TD-5390): it is logged and skipped.
            try:
                await self._restore_one(record)
            except Exception:
                log.exception(
                    "chat revive failed",
                    extra={"extra_fields": {"session_id": record.session_id}},
                )
            self._restore_progress = (done, total)
            self._start_step(f"reviving {done}/{total}")

    async def _finish_deletions(self) -> None:
        """Chats whose deletion a hard stop cut off go before anything lists them (TD-5606)."""
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return
        for record in await finish_deletions(self._session_store, self._session_persist):
            worktree = SessionWorktree.from_record(record.worktree)
            if worktree is not None:
                self._tasks.append(asyncio.create_task(settle(worktree), name="worktree-settle"))
            self._tasks.append(
                asyncio.create_task(self._undo.chat_deleted(record), name="undo-of-deleted")
            )

    def _prepare_restore(self) -> None:
        """Every stored chat waits to be revived; nothing is read yet."""
        self._restore_pending = {r.session_id: r for r in self._session_store.records()}
        self._restore_progress = (0, len(self._restore_pending))

    def _start_step(self, phase: str) -> None:
        """A start step finished: the host's start count moves (TD-5396)."""
        beat = self.start_heartbeat
        if beat is not None and not beat.stopped:
            beat.advance(phase)

    def _start_within(
        self, phase: str, limit: float
    ) -> contextlib.AbstractAsyncContextManager[None]:
        """A start step bounded by its own timeout (see ``StartHeartbeat.within``)."""
        beat = self.start_heartbeat
        if beat is None or beat.stopped:
            return contextlib.nullcontext()
        return beat.within(phase, limit)

    async def _restore_in_background(self) -> None:
        """After the port opens: read each waiting chat's log tail, revive nothing.

        PERF-02 (the audit of 0.5.10): every chat was revived here, eagerly,
        about 16 s at 400 chats of disk and CPU at every start. A chat now
        revives when it is first used (``_ensure_restored`` on any message
        naming it, and the scheduler for a chat with a parked approval).
        From the tail alone, each waiting chat gets the list row a revive
        would give it (``_waiting_rows``), and a chat whose log holds text
        the search index has not seen is read and indexed.
        """
        caught = 0
        try:
            caught = await self._survey_waiting()
        finally:
            self._restore_done.set()
            if self.start_heartbeat is not None:
                self.start_heartbeat.stop()
            self._memory_back.soon()
        log.info(
            "waiting chats surveyed",
            extra={"extra_fields": {"chats": len(self._restore_pending), "caught_up": caught}},
        )
        await self._forget_unknown_chats()
        self._clear_deleted_words()

    async def _forget_unknown_chats(self) -> None:
        """Drop from the search file the chats that are gone everywhere else: a stop
        came in the middle of their deletion (TD-5569)."""
        for sid in await asyncio.to_thread(self._session_index.sessions):
            if self._session_store.get(sid) or self.session_registry.get(sid):
                continue
            if not await asyncio.to_thread(self._session_persist.dir_for(sid).is_dir):
                await write_off_loop(self._session_index.forget, sid)

    async def _survey_waiting(self) -> int:
        """Note each waiting chat's row, and index what search missed. Returns how many."""
        order = sorted(self._restore_pending.values(), key=lambda r: r.updated_at, reverse=True)
        caught = 0
        for done, record in enumerate(order, start=1):
            if self._shutdown_event.is_set():
                break
            sid = record.session_id
            try:
                tail = await asyncio.to_thread(self._session_persist.tail, sid)
                if sid in self._restore_pending:
                    row = await self._waiting_row(record, tail)
                    self._waiting_rows[sid] = row
                    if await self._waited_for_a_command(sid) or row[3] is not None:
                        # Nobody has to open it for its turn to go on.
                        await self._restore_one(record)
                if await self._index_behind(sid, tail):
                    loaded = await asyncio.to_thread(self._session_persist.load, sid)
                    # Re-checked after the read: a chat used meanwhile is
                    # indexed by its own revive and live log (review).
                    if sid in self._restore_pending and loaded is not None and loaded.events:
                        await write_off_loop(self._session_index.catch_up, sid, loaded.events)
                        caught += 1
            except Exception:
                # One chat that cannot be read must not stop the rest.
                log.exception(
                    "waiting chat survey failed", extra={"extra_fields": {"session_id": sid}}
                )
            self._start_step(f"checked {done}/{len(order)} chats")
        # The scheduler opens the chats of its runs at the same time. The start is over once
        # those are back, too: until then nothing seems to be at work (TD-5587).
        for opened in list(self._restore_locks.values()):
            async with opened:
                pass
        return caught

    async def _waited_for_a_command(self, session_id: str) -> bool:
        """End the commands that a crash left of a chat, whether or not anybody opens it
        again: one may hold a port. True when the chat was to go on after one (TD-5602)."""
        left = await asyncio.to_thread(self._session_persist.load_jobs, session_id)
        if not isinstance(left, dict) or read_only() is not None:
            return False
        await asyncio.to_thread(end_left, left)
        if left.get("waits") is True:
            return True
        await write_off_loop(self._session_persist.save_jobs, session_id, None)
        return False

    async def _waiting_row(
        self, record: SessionRecord, tail: LogTail | None
    ) -> tuple[str, int, bool, GoesOn | None]:
        """The state and event count a revive would give a chat, from its tail.

        Revive starts the loop of a chat with a saved conversation, so it
        lists as running; a chat without one stays at a terminal state, or is
        interrupted. A crash mid-turn reads the same: the turn is sealed when
        the chat is first used. Until then the third value says a turn was cut
        off (TD-5523). A chat without a conversation is never sealed, so its
        cut counts only while its stored state is still from before the
        restart: once it was opened, it was seen. A turn that goes on is not cut
        off: the fourth value says that it works, or waits for its model server.
        """
        has_conversation = await asyncio.to_thread(
            self._session_persist.has_conversation, record.session_id
        )
        if has_conversation:
            state = "running"
        elif record.state in TERMINAL_STATES:
            state = record.state
        else:
            state = "interrupted"
        cut_off = (has_conversation or record.state not in TERMINAL_STATES) and (
            await asyncio.to_thread(self._session_persist.turn_open, record.session_id, tail)
        )
        goes_on: GoesOn | None = None
        stood, gone = await self._stood(record) if has_conversation else (None, False)
        if cut_off and has_conversation and not gone and self._keeps_waiting(record):
            goes_on = "waits"
        elif stood is not None:
            # At its start the log may not have the message yet (``not_in_the_log``).
            goes_on = "works" if cut_off or stood.step["at"] == "start" else None
        if goes_on is None and has_conversation:
            rows = await asyncio.to_thread(self._session_persist.queued_rows, record.session_id)
            if await self._kept_run(record) is not None:
                goes_on = "works"  # an unattended run between two of its turns
            elif any(row.get("came_in_hold") is True for row in rows):
                goes_on = "works"  # its message came before the restart, and begins (TD-5603)
            elif not cut_off and rows and await self._begins_from_queue(record, rows):
                goes_on = "works"
        return state, tail.last_seq if tail is not None else 0, cut_off and not goes_on, goes_on

    async def _begins_from_queue(
        self,
        record: SessionRecord,
        rows: list[dict[str, Any]],
        events: list[DaemonEvent] | None = None,
    ) -> bool:
        """Whether a message that waited between two turns of this chat begins by itself
        (TD-5587). *events* are those before the restart: without them they are read."""
        if read_only() is not None:
            return False
        try:
            job = await asyncio.to_thread(job_of_chat, self.data_dir, record.session_id)
        except OSError:
            log.exception("the scheduled jobs could not be read")
            return False
        if job is not None:
            return False  # the scheduler settles that run, whose message this may be
        folder, _ = record_root(record.workspace_path, record.worktree)
        if not await asyncio.to_thread(Path(folder).is_dir):
            return False
        if events is None:
            loaded = await asyncio.to_thread(self._session_persist.load, record.session_id)
            if loaded is None or not (loaded.events and loaded.conversation is not None):
                return False
            events = loaded.events
        return waited_between_turns(rows, events, engine=record.engine)

    async def _index_behind(self, session_id: str, tail: LogTail | None) -> bool:
        """Whether the chat's log holds text the search index has not seen.

        The index records a seq only when an event adds text, so a log that
        ends in state events is not behind (review of TD-5400): only an event
        that would index, past the index's mark, counts.
        """
        seen = await asyncio.to_thread(self._session_index.indexed_seq, session_id)
        if seen is None:
            return False  # no index to catch up
        if tail is None:
            return True
        if not tail.whole and (not tail.events or tail.events[0][0] > seen + 1):
            return True  # the tail does not reach the index's mark
        return any(seq > seen and kind in _INDEXED_KINDS for seq, kind in tail.events)

    def _restore_waiting(self, session_id: str) -> bool:
        """True while *session_id* is still to be revived, or being revived now."""
        return session_id in self._restore_pending or session_id in self._restore_locks

    async def _ensure_restored(self, session_id: str) -> None:
        """Revive *session_id* now if it is still waiting: its first use waits for it alone.

        A chat the background revive is in the middle of is waited for: it
        is off the waiting list by then but not registered yet, and a window
        that attached in that gap was told the chat did not exist.
        """
        lock = self._restore_locks.get(session_id)
        if lock is not None and session_id not in self._restore_pending:
            async with lock:
                pass
        # Still waiting, or waiting again: its log could not be read (TD-5605).
        record = self._restore_pending.get(session_id)
        if record is not None:
            await self._restore_one(record)

    async def _restore_one(self, record: SessionRecord) -> None:
        lock = self._restore_locks.setdefault(record.session_id, asyncio.Lock())
        try:
            async with lock:
                if self._restore_pending.pop(record.session_id, None) is None:
                    return
                try:
                    await self._restore_record(record)
                except LogUnreadError:
                    # Nothing was made of it: the next use of the chat reads it again.
                    self._restore_pending[record.session_id] = record
                    raise
                self._memory_back.soon()
        finally:
            # A waiter still queued keeps its own reference and only waits;
            # nothing makes a second lock, since the chat is no longer pending.
            if not lock.locked():
                self._restore_locks.pop(record.session_id, None)

    async def _restore_record(self, record: SessionRecord) -> None:
        chosen = self._resolved_preset(record.preset)
        if record.preset != chosen:
            await self._session_store.set_preset(record.session_id, chosen, touch=False)
        loaded = await asyncio.to_thread(self._session_persist.load, record.session_id)
        self._start_step("read a chat")
        if loaded is not None and loaded.events:
            # TD-5129: index what the last process logged but never
            # indexed (a crash mid-reply, or a log older than the index).
            await write_off_loop(self._session_index.catch_up, record.session_id, loaded.events)
            self._start_step("indexed a chat")
        root, worktree = record_root(record.workspace_path, record.worktree)
        if worktree is not None and not worktree.filled:
            # TD-5187: a restart cut the checkout off. Finish it now; its git
            # calls have their own timeouts, so it may outlast the host's
            # stall window and still be working (TD-5396 review).
            async with self._start_within("checking out a worktree", CHECK_OUT_LIMIT):
                await finish_checkout(worktree)
            await self._session_store.set_worktree(record.session_id, worktree.to_record())
        elif worktree is not None:
            await bring_back(worktree)
        rebuilt = None
        if (
            loaded is not None
            and loaded.conversation is None
            and loaded.events
            and not loaded.unread
        ):
            # TD-5574: it could be read but never continued.
            rebuilt = await asyncio.to_thread(
                self._session_persist.rebuild_conversation, record.session_id, loaded.events
            )
            if rebuilt is not None:
                loaded = LoadedSession(events=loaded.events, conversation=rebuilt.messages)
        if loaded is not None and loaded.conversation is not None:
            await self._revive_session(record.session_id, root, loaded, rebuilt)
            return
        final_state = "interrupted"
        if record.state in {"complete", "failed", "cancelled"} and (
            loaded is None or loaded.conversation is None
        ):
            # Terminal with no snapshot stays terminal. Same as before.
            final_state = record.state
        sess = await self.session_registry.restore(record.session_id, root, final_state)
        sess.worktree = worktree
        sess.preset = chosen
        # A tombstone never gets a runtime, but Resume, a spend cap and
        # a move still reload its wall: gated too, or a loosening file
        # read as trusted (TD-5158).
        sess.trust_store = self.workspace_trust
        sess.sandbox_defaults = self.config.sandbox
        sess.space_websites = tuple(self.config.closed_space.websites or ())
        if loaded is not None and loaded.events:
            sess.event_log.replace(loaded.events)
            # TD-5140: a replay-only session holds no proposal either.
            await expire_restored_steering(sess, loaded.events)
            await expire_restored_schedule(sess, loaded.events)
            await self._seal_cut_review(sess, loaded.events)
        if final_state != record.state:
            await self._session_store.update_state(record.session_id, final_state, touch=False)
            if loaded is not None and open_turn(loaded.events):
                await self._mark(record.session_id, "cut_off")
                await self._keep_ending(record.session_id, "cut_off")
        log.info(
            "restored session",
            extra={
                "extra_fields": {
                    "session_id": record.session_id,
                    "state": final_state,
                    "revived": False,
                }
            },
        )

    async def _scheduler_loop(self) -> None:
        """Take up the runs the last process left (TD-5587), then fire due jobs.

        Once, before the tick, including when shutdown is already set. A later
        tick must not do it again: that would fail a park this process just opened.
        """
        from .scheduler.email_delivery import bind_email_sender, reset_email_sender

        # UPGRADE-02: a newer version's folder runs no scheduled jobs here.
        if read_only() is not None:
            return
        # PERF-02: the scheduler waited for every chat to be revived (34 s
        # at 400 chats). Only the chats of the runs that were open must be back;
        # each new run opens a chat of its own. So those chats are revived
        # first, alone, and the tick starts.
        if self._restore_started:
            try:
                chats = await asyncio.to_thread(run_chats, self.data_dir)
            except Exception:
                log.exception("scheduler could not list the chats of its runs")
                chats = []
            for session_id in chats:
                # One chat that cannot be revived must not stop every job.
                try:
                    await self._ensure_restored(session_id)
                except Exception:
                    log.exception(
                        "the chat of a job's run was not revived",
                        extra={"extra_fields": {"session_id": session_id}},
                    )

        token = bind_email_sender(self._send_job_email)
        try:
            try:
                if await revive_parked(
                    self.data_dir,
                    self._scheduler_deliver,
                    goes_on=partial(self._run_is_there, sent=True),
                    on_parked=self._arm_park_watch,
                ):
                    await self._push_job_list()
            except Exception:
                log.exception("scheduler park revive failed")
            cut: list[Job] = []
            try:
                cut = await take_cut_runs(self.data_dir, self._run_is_there, self._in_flight)
            except Exception:
                log.exception("scheduler could not take up the runs that were cut")
            async with asyncio.TaskGroup() as ticks:
                ticks.create_task(
                    join_cut_runs(
                        self.data_dir,
                        cut,
                        run_turn=self._scheduled_run_turn,
                        deliver=self._scheduler_deliver,
                        in_flight=self._in_flight,
                        on_parked=self._arm_park_watch,
                    )
                )
                while not self._shutdown_event.is_set():
                    # A job that waits for its model server holds up no tick.
                    if self._in_flight.line.empty:
                        ticks.create_task(self._scheduler_tick_once())
                    with contextlib.suppress(TimeoutError):
                        await in_time(
                            self._shutdown_event.wait(),
                            timeout=self._scheduler_tick,
                        )
        finally:
            reset_email_sender(token)

    async def _scheduler_tick_once(self) -> None:
        try:
            await self.run_due_jobs()
        except Exception:
            log.exception("scheduler tick failed")

    def _run_is_there(self, session_id: str, *, sent: bool = False) -> bool:
        """Whether the job's run in this chat goes on after the restart, or had ended in it
        before its receipt was written. Not one that was closed as the chat came back.
        *sent*: its message was, as with any run that has a card for the person."""
        session = self.session_registry.get(session_id)
        if not isinstance(session, Session) or session.state in TERMINAL_STATES:
            return False
        if session.turn_in_flight:
            return True
        events = session.event_log.all_events
        ends = [event for event in events if isinstance(event, TurnComplete)]
        if ends:
            return ends[-1].error_code != INTERRUPTED_BY_RESTART
        return not sent and not any(isinstance(event, UserTurn) for event in events)

    async def _channel_notify(self, channel: DeliverTo, summary: str) -> None:
        """Default scheduler delivery: Slack/ntfy ``send``, never a skip log."""
        await channel_notify(self.config, channel, summary)

    async def _send_job_email(self, job: Job, body: str, when: datetime) -> None:
        """SMTP for one scheduled report. Bound for the tick and for Run now."""
        from .notify.email import report_chrome, send

        chrome = report_chrome(
            job.instruction, when, job.timezone, job.preset, self.config.active_preset
        )
        await send(
            self.config,
            body,
            to=job.email_to or "",
            subject=chrome.subject,
            title=chrome.title,
            when=chrome.when,
            timezone_name=chrome.timezone_name,
            preset=chrome.preset,
        )

    async def run_due_jobs(self, now: datetime | None = None) -> list[str]:
        """Wake due jobs against this daemon. Tests call this directly.

        Nothing fires during a drain hold (TD-5023). A due job stays due,
        so the first tick after the hold runs it.
        """
        from .scheduler.email_delivery import bind_email_sender, reset_email_sender

        if self._drain.active:
            return []
        when = now if now is not None else datetime.now(UTC)
        token = bind_email_sender(self._send_job_email)
        try:
            return await run_due_jobs(
                self.data_dir,
                when,
                run_turn=self._scheduled_run_turn,
                deliver=self._scheduler_deliver,
                in_flight=self._in_flight,
                on_parked=self._arm_park_watch,
            )
        finally:
            reset_email_sender(token)

    def _arm_park_watch(self, job_id: str, session_id: str, started_at: str) -> None:
        """Follow a parked approval until the turn ends. Disk already has it."""
        task = asyncio.create_task(
            self._watch_park(job_id, session_id, started_at),
            name=f"park:{job_id}",
        )
        self._tasks.append(task)

    async def _watch_park(self, job_id: str, session_id: str, started_at: str) -> None:
        session = self.session_registry.get(session_id)
        try:
            if isinstance(session, Session):
                changed = await follow_parked(
                    self.data_dir,
                    job_id,
                    session,
                    started_at,
                    self._scheduler_deliver,
                )
            else:
                changed = await drop_parked(
                    self.data_dir,
                    job_id,
                    session_id,
                    started_at,
                    self._scheduler_deliver,
                )
        except asyncio.CancelledError:
            # Shutdown, not a user cancel. The row stays parked for revive.
            raise
        except Exception:
            log.exception(
                "parked approval watch failed",
                extra={"extra_fields": {"job_id": job_id}},
            )
            return
        if changed:
            await self._push_job_list()

    async def _push_code_feed(self, feed: CodeFeed) -> None:
        """Send a changed Code feed to every viewer (TD-5440). Never raises.

        A window on this computer gets the folder's path; a phone gets the
        feed without it (review 4). Serializing and scrubbing run off the
        loop: a large feed must not stall other clients (review 2). The
        watcher keeps both frames until the folder changes, so a
        get_code_feed after the push doesn't make them again (TD-5444);
        its reply still goes through the reply funnel's scrub.
        """
        try:
            targets = []
            for conn in self.ws_server.viewer_connections():
                peer = self.ws_server.peer_view(conn)
                targets.append((conn, (peer.remote, peer.feed_delta)))
            if not any(wants_delta for _conn, (_remote, wants_delta) in targets):
                # No viewer applies deltas: the whole feed to every viewer, as before.
                local = await self._code_feed.wire(feed, peer=False)
                remote = await self._code_feed.wire(feed, peer=True)
                await self.ws_server.broadcast(local, audience="viewers", remote_payload=remote)
                return
            # A viewer that applies deltas (hello feature code_feed_delta) gets only what
            # changed since the version last pushed; any other the whole feed (TD-5442).
            # A window gets the folder's path, a phone not.
            base = self._code_feed.push_base
            frames: dict[tuple[bool, bool], str] = {}
            for _conn, (remote_peer, wants_delta) in targets:
                if (remote_peer, wants_delta) not in frames:
                    delta = (
                        await self._code_feed.wire_delta(base, peer=remote_peer)
                        if wants_delta
                        else None
                    )
                    frames[(remote_peer, wants_delta)] = delta or await self._code_feed.wire(
                        feed, peer=remote_peer
                    )
            await self.ws_server.deliver((conn, frames[key]) for conn, key in targets)
        except Exception:
            log.exception("failed to push the code feed")

    async def _handle_get_code_feed(self, connection: Any, since: str | None = None) -> str:
        """This computer's feed; a viewer also gets each paired computer's copy.

        A phone or another computer gets it without the folder's path.
        """
        peer = self.ws_server.peer_view(connection) if connection is not None else None
        if peer is not None and peer.viewer:
            for payload in self.hub.bridge.cached_feeds():
                with contextlib.suppress(websockets.exceptions.ConnectionClosed):
                    await self.ws_server.push(connection, payload)
        # TD-5442: a client that names the version it holds gets only what changed since.
        return await self._code_feed.reply(
            since, peer=peer is not None and (peer.remote or peer.machine)
        )

    async def _push_job_list(self) -> None:
        """Broadcast the job list to every viewer (TD-5015). Never raises."""
        try:
            payload = await self._job_list_event()
            await self.ws_server.broadcast(payload, audience="viewers")
        except Exception:
            log.exception("failed to push scheduled job list")

    async def name_chat(self, session_id: str, words: str) -> None:
        """Name a chat that has no name yet after its first message."""
        if await self._session_store.maybe_set_title(session_id, words):
            # Every window's list shows the name at once (TD-5527).
            self._announce_list()

    def _announce_list(self) -> None:
        """Send every window the fresh session list: a row changed (TD-5523).

        A window hears only the chat it is attached to, so it cannot know that
        another one failed or stopped to ask. Changes that come together share
        one list.
        """
        self._list_changed = True
        if self._list_push is None or self._list_push.done():
            self._list_push = asyncio.create_task(self._push_list(), name="session-list")

    async def _changed_list(self) -> str:
        """The reply to a verb that changed the list; every other window gets it too (TD-5568).

        One list for both (TD-5569). The push yields: when another list was
        built meanwhile, this window may have it already, and gets a new one.
        """
        listing = await self._handle_list_sessions()
        built = self._lists_built
        _SCRUBBED.set(await self.hub.push_rows(exclude=_ANSWERING.get(), own=listing))
        return listing if built == self._lists_built else await self._handle_list_sessions()

    async def _push_list(self) -> None:
        while self._list_changed:
            await asyncio.sleep(_LIST_PUSH_SECONDS)
            self._list_changed = False
            await self.hub.push_rows()

    async def _mark(self, session_id: str, attention: SessionAttention | None) -> None:
        """Set or clear how the chat's last turn ended, and tell every window (TD-5523)."""
        if await self._session_store.set_attention(session_id, attention):
            self._announce_list()

    async def _keep_ending(
        self, session_id: str, ended: SessionEnding | None, card: CardState | None = None
    ) -> None:
        """Keep how the last turn ended, for after the mark is gone (TD-5522)."""
        if await self._session_store.set_ended(session_id, ended, card):
            self._announce_list()

    def _tell_work(self, sess: Session) -> None:
        """Tell every window when a chat's work begins or is over (TD-5570).

        Work that ends well leaves no mark, and a second message changes none,
        so neither told a window that looks at another chat.
        """
        if sess.at_work != (sess.id in self._at_work):
            self._at_work.symmetric_difference_update({sess.id})
            self._announce_list()

    async def _scheduled_run_turn(self, workspace: Path, message: str) -> TurnResult:
        """In-process ``tst run``: one session, one message, no nested daemon."""
        result = await run_turn_on_daemon(self, workspace, message, self._in_flight)
        if result.session_id is not None and not result.waiting:
            # TD-5126: a run that changed nothing leaves no worktree behind.
            await self._settle_worktree(result.session_id)
        return result

    async def _deliver_to_window(self, summary: str) -> None:
        """Window delivery: the run receipt is the delivery (TD-3807).

        There is no unsolicited "here is some text" frame in the protocol,
        and inventing one would put model output on screen with no session
        behind it. Instead the outcome is stamped on the job by the runner
        and pushed as a fresh ``job_list`` once the tick finishes, so the
        Scheduled pane shows what happened and which session it happened in.
        """
        log.info(
            "scheduled delivery to window",
            extra={"extra_fields": {"summary_len": len(summary)}},
        )

    async def _parent_watchdog(self, parent_pid: int) -> None:
        """Poll the host's liveness and shut down if it dies (TD-1002).

        The host can be force-killed in a way no destructor catches, so the
        daemon must notice on its own. ``--parent-pid`` is the contract that
        makes this testable without the real Tauri host. With ``--outlive``
        it goes on until nothing is left to do (TD-5603).
        """
        while not self._shutdown_event.is_set():
            if not _parent_alive(parent_pid) and not (self._outlives and await self._is_needed()):
                self._request_shutdown("host_gone")
                log.warning("parent process gone, shutting down to avoid orphan")
                return
            await asyncio.sleep(self._parent_poll_interval)

    async def _is_needed(self) -> bool:
        """Whether the engine stays without the app that started it (TD-5603).

        For a window or a command on this computer that is connected, for the chats that a
        start has yet to look at, and for any that is at work: also one that waits for the
        person or its model server. A phone that is connected keeps no engine: it starts none.
        """
        if self.ws_server.used_here() or not self._restore_done.is_set() or self._in_flight.busy:
            return True
        sessions = await self.session_registry.list_sessions()
        return any(sess.at_work or _busy_now(sess) for sess in sessions)

    async def _persist_event(self, session_id: str, event: DaemonEvent) -> AppendResult:
        """Append *event* to its chat's log and the search index, in seq order."""
        persist_lock = self._event_persist_locks.setdefault(session_id, asyncio.Lock())
        async with persist_lock:
            result = await asyncio.to_thread(self._session_persist.append_event, session_id, event)
            # Under the same lock, so the index sees seq order too.
            await asyncio.to_thread(self._session_index.observe, event)
        return result

    async def _keep_approvals(self) -> None:
        """A call may have written the file of the approval switches: only the person turns
        them, in a window (TD-5586)."""
        if read_only() is not None:
            return
        try:
            await asyncio.to_thread(put_back_approvals, self.data_dir)
        except OSError:
            log.exception("approvals.yaml could not be put back")

    async def _on_session_event(self, event: DaemonEvent, event_log: SessionEventLog) -> None:
        """Write the event to disk and refresh the registry row."""
        session_id = getattr(event, "session_id", None)
        live = self.session_registry.get(session_id) if isinstance(session_id, str) else None
        told: str | None = None
        to_summarize = False
        # Read before the write below too: a job's run is over for its runner as soon as
        # the turn is, and an ending that its report tells was mailed as well (TD-5605).
        charter = live is not None and live.autonomy
        unattended = charter or (live is not None and live.scheduled_run)
        quiet_round_open = live is not None and live.quiet_round_open
        if live is not None and isinstance(event, TurnComplete):
            # Before the write below: the turn counts as over already, and who
            # waited for it goes on during the write.
            # TD-5579: the job's own report says this ending there.
            told, live.reports_to = live.reports_to, None
            if not event.failed:
                # LIVE2-08: the entry this turn ran on has seen the conversation.
                # Noted later, a summary asked for during the write went to the
                # local entry, or to none (TD-5584).
                self._turn_entries.setdefault(live.id, set()).add(live.preset)
                to_summarize = not (live.scheduled_run or live.autonomy)
        if live is not None and isinstance(event, ProviderRetry):
            # Before the write below: a stop that comes during it would leave
            # a row that knows of no wait, and the turn would end as cut off.
            await self._keep_server_wait(live, event)
        if isinstance(session_id, str) and session_id:
            # Its own task, waited on through a shield: a loop cancelled while
            # this write is in its thread (the stop cancels every chat's loop)
            # must not let the lock go, or the stop return, before the thread
            # has finished writing into the data folder.
            result = await tracked(self._persist_event(session_id, event))
            event_log.saved(event)
            if result.trimmed:
                await event_log.drop_before(result.earliest_seq)
                await self._keep_task_list_on_disk(session_id, event_log)
        if isinstance(event, ToolResultEvent):
            await self._keep_approvals()
        if isinstance(event, UserTurn) and isinstance(session_id, str):
            # SECUX2-01 (review of TD-5380): a project file changed since the
            # chat opened was left out of this turn; bring the card back. Its
            # own `if`: the chain below has a UserTurn branch of its own.
            sess = self.session_registry.get(session_id)
            if sess is not None and folder_trust_bound() is not None:
                await self._emit_working_context(sess, config_source(sess), unless_logged=True)
        if (
            live is not None
            and isinstance(event, SessionStateEvent)
            and event.state in TERMINAL_STATES
            and event.reason not in (SHUTDOWN_REASON, TASK_CANCELLED)
        ):
            await run_over(live)
        if isinstance(event, SessionStateEvent):
            # ``running`` is liveness (TD-1714): a revive's loop logs it on
            # every start, as the stop logs its cancel. Stamped as use, each
            # restart re-sorted the rail by revive order (TD-5201).
            used = event.state != "running" and event.reason != SHUTDOWN_REASON
            row = self._session_store.get(event.session_id)
            waited = row is not None and row.state in _WAITS_FOR_PERSON
            await self._session_store.update_state(event.session_id, event.state, touch=used)
            # A chat that ends well leaves no mark either (TD-5569), and the list
            # that said its work is over (TD-5570) may be a moment older.
            complete = event.state == "complete"
            if complete or waited != (event.state in _WAITS_FOR_PERSON):
                self._announce_list()
        elif isinstance(event, TurnComplete) and isinstance(session_id, str):
            if to_summarize:
                self._distill_when_quiet(session_id)
            await self._apply_pending_preset(session_id)
            await self._mark(session_id, _turn_mark(event))
            card = event.card.state if event.card is not None else None
            await self._keep_ending(session_id, _turn_ending(event), card)
            self._memory_back.soon()
        elif isinstance(event, UserTurn | TurnRetried):
            # A turn is use: the rail's newest-first order, quick entry and
            # `tst run --continue` all read updated_at as "used last", and a
            # turn changes no state (TD-5111).
            await self._session_store.touch(event.session_id)
            await self._mark(event.session_id, None)
            await self._keep_ending(event.session_id, None)
        elif isinstance(event, TierState):
            # Every plan-mode change logs tier_state, so this is the one place
            # the row learns it; a restart reads it back (TD-5123).
            await self._session_store.set_plan_mode(event.session_id, event.plan)
            # The Ultracode switch rides in the same string (TD-5195).
            await self._session_store.set_effort(
                event.session_id, effort_record(event.effort, event.ultracode)
            )
        if isinstance(event, TurnComplete) and live is not None and live.turn_place is not None:
            # TD-5587: the turn's end is in the log by now, so nothing is left to take up.
            await turn_over(live, event)
            await live.turn_place.over()
        if live is not None:
            self._tell_work(live)
            if not self.awake.watching and (is_working(live) or is_asking(live)):
                self.awake.look()
        if live is not None and not isinstance(event, ProviderRetry):
            await self._keep_server_wait(live, event)
        if live is not None and isinstance(event, GoalCheck | TaskList | TurnComplete):
            await self._keep_goal_steps(live, event)
        if (
            live is not None
            and isinstance(event, ProviderRetry)
            and event.waiting is not None
            and live.pending_preset is not None
            and live.server_wait.waiting
        ):
            # Chosen while the call ran. Nothing runs now, so it need not
            # wait for the turn's end, and the turn goes on with it at once.
            await self._apply_pending_preset(live.id)
            live.try_server_now()
        announce = self._cu_permissions_session(event)
        if announce is not None:
            first_run = not load_shown(self.data_dir, driver_cu_platform(self.desktop_driver))
            self._tasks.append(
                asyncio.create_task(self._emit_cu_permissions(announce, first_run=first_run))
            )
        if live is not None:
            self.phone_alerts.heard(live, event, charter=charter)
        if not goes_on_unattended(event, charter=charter):
            task = schedule_slack_notify(self.config, event) if told != "slack" else None
            if task is not None:
                self._tasks.append(task)
            task = schedule_ntfy_notify(self.config, event) if told != "ntfy" else None
            if task is not None:
                self._tasks.append(task)
            task = schedule_discord_notify(self.config, event)
            if task is not None:
                self._tasks.append(task)
            # A question goes there with its buttons (TD-5599).
            asks = live is not None and isinstance(event, ASKS)
            task = schedule_telegram_notify(self.config, event) if not asks else None
            if task is not None:
                self._tasks.append(task)
        waiting = self.session_registry.get(session_id) if isinstance(session_id, str) else None
        task = schedule_email_alert(
            self.config,
            event,
            unattended=unattended,
            charter=charter,
            log=waiting.event_log.all_events
            if waiting is not None and isinstance(event, TurnComplete)
            else (),
            quiet_round_open=quiet_round_open,
        )
        if task is not None:
            self._tasks.append(task)
        if isinstance(event, ToolResultEvent) and not self._browser_told:
            await self._tell_browser_used()
        ended = isinstance(event, TurnComplete) or (
            isinstance(event, SessionStateEvent) and event.state in TERMINAL_STATES
        )
        if ended and session_id and has_turn_tab(self.browser_driver, session_id):
            # TD-5591: the page in the agent's Chrome goes with the turn. Nobody sees it
            # there, and an animated one would keep the computer busy.
            closing = close_turn_tab(self.browser_driver, session_id)
            self._tasks.append(asyncio.create_task(closing, name="browser-page-close"))
        # TD-4832: a closing CU episode may be the last actuation — bring
        # the window forward. Live-only: this hook is the event log's
        # subscription, and replay reads from persist storage instead.
        if isinstance(event, CuSession) and not event.active:
            await self._maybe_broadcast_cu_focus(event.session_id)

    async def _keep_server_wait(self, sess: Session, event: DaemonEvent) -> None:
        """Keep the chat's row right about a turn that waits for its model server.

        A restart goes on with the turn from the row. The stop cancels every
        chat first, which says nothing about the wait, so the row stays as it
        is then.
        """
        wait = None if isinstance(event, TurnComplete) else sess.server_down
        if (wait is not None) != (sess.id in self._server_waits):
            self._server_waits.symmetric_difference_update({sess.id})
            self._announce_list()
        over = isinstance(event, TurnComplete) or (
            isinstance(event, SessionStateEvent) and event.reason != SHUTDOWN_REASON
        )
        if sess.state != "running" and not over:
            return
        await self._session_store.set_server_wait(sess.id, wait.kept() if wait else None)

    async def _keep_goal_steps(self, sess: Session, event: DaemonEvent) -> None:
        """Keep on the chat's row which finished steps fell short, for the next message."""
        steps = sess.goal_steps
        if steps is None and not isinstance(event, TaskList):
            return  # the seal of a turn that an earlier run of the app left open
        kept = steps.kept() if steps is not None else None
        await self._session_store.set_goal_steps(sess.id, kept)

    async def _keep_task_list_on_disk(self, session_id: str, event_log: SessionEventLog) -> None:
        """Log the task list and pinned plan again when rotation drops them (TD-5122, TD-5123).

        The newest ``task_list`` event is the list's only copy on disk: a
        revive rebuilds the list from it, and the next compaction carries
        that list into the model's context. One long step (streamed
        deltas, shell output) can rotate it out with a window attached or
        not, so it goes back in as soon as it falls out. The re-logged
        event lands in the window and stops here.
        """
        session = self.session_registry.get(session_id)
        if session is None or session.event_log is not event_log:
            return
        await keep_task_list_visible(session)
        # TD-5124: the goal's newest event is its only copy on disk too.
        await keep_goal_visible(session)
        # TD-5123: the pinned plan's newest event is its only copy too.
        await keep_pinned_plan_visible(session)

    async def _tell_browser_used(self) -> None:
        """One line, once on this computer: the agent uses the person's own browser (TD-5591).

        It waits until a window of this computer is there to show it.
        """
        chrome = agents_chrome(self.browser_driver)
        if chrome is None or not chrome.is_running or read_only() is not None:
            return
        self._browser_told = True
        told = self.data_dir / BROWSER_TOLD_FILE
        try:
            if await asyncio.to_thread(told.exists):
                return
            line = AgentBrowserFirstUse(name=(await chrome.describe()).name)
            shown = await self.ws_server.broadcast(line.model_dump_json(), audience="loopback")
            if shown:
                await asyncio.to_thread(told.touch, 0o600)
            else:
                self._browser_told = False
        except Exception:
            log.exception("could not tell that the agent uses the browser")

    async def _maybe_broadcast_cu_focus(self, closed_session_id: str) -> None:
        """Broadcast ``focus_window`` when no session still actuates (TD-4832).

        Never raises: window focus is a courtesy, not turn machinery.
        """
        try:
            for sess in await self.session_registry.list_sessions():
                if sess.id != closed_session_id and sess.cu_session_active:
                    return
            await self.ws_server.broadcast(FocusWindow().model_dump_json(), audience="loopback")
        except Exception:
            log.exception("failed to broadcast focus_window after cu_session close")

    @staticmethod
    def _version() -> str:
        from . import __version__

        return __version__

    async def _handle_message(self, raw: str, _connection: Any) -> str | None:
        """Post-handshake entry point — and the reply redaction chokepoint.

        Every direct reply funnels through here and is scrubbed before it
        reaches the socket (TD-4802): connection-scoped replies bypass the
        session event log, where redaction happens at insertion (TD-1405).
        Broadcast and replay carry log events, already scrubbed at
        insertion, so they do not pass through here.
        """
        # The connection being answered, for a handler that tells the other
        # windows what this one's reply already says (TD-5236). A handler
        # runs in its connection's own task, so this is that task's value.
        token = _ANSWERING.set(_connection)
        shared = _SCRUBBED.set(None)
        setup = _SETUP_TOLD.set(None)
        try:
            reply = await self._dispatch_message(raw, _connection)
            scrubbed = _SCRUBBED.get()
        finally:
            _ANSWERING.reset(token)
            _SCRUBBED.reset(shared)
            _SETUP_TOLD.reset(setup)
        if self._told_kept != kept_count():
            # On its own: the reply in hand takes its place before anything newer (TD-5569).
            self._tasks.append(asyncio.create_task(self._tell_kept_files(), name="kept-files"))
        if reply is None:
            return None
        # TD-5015: a viewer's session_list carries every computer's rows;
        # a remote peer's setup_state drops this computer's devices.
        payload = self.hub.finish(reply, _connection)
        if scrubbed is not None and scrubbed[0] == payload:
            async with self.ws_server.replying(_connection):
                return scrubbed[1]
        return await self._scrub_reply(payload, _connection)

    async def _scrub_reply(self, payload: str, connection: Any) -> str:
        """The reply funnel's scrub (TD-4802), never skipped; a large reply's runs off the loop.

        A near-cap ``get_code_feed`` reply took about 200 ms to scrub, and every
        other connection's frames (an interrupt, an approval) waited behind it
        (TD-5446). The thread still shares the GIL, so the loop gets a turn
        between the scrub's steps. The reply keeps its place in *connection*'s
        send line (``WebSocketServer.replying``): it leaves after frames already
        waiting and ahead of any pushed during the scrub. The caller sends it
        without yielding first.
        """
        if connection is None:
            if len(payload) < SCRUB_OFF_LOOP_CHARS:
                return scrub_wire_json(payload)
            return await asyncio.to_thread(scrub_wire_json, payload)
        async with self.ws_server.replying(connection):
            if len(payload) < SCRUB_OFF_LOOP_CHARS:
                return scrub_wire_json(payload)
            return await asyncio.to_thread(scrub_wire_json, payload)

    async def _compact_in_background(
        self, session: Session, msg: CompactContext, connection: Any
    ) -> None:
        try:
            code = await session.compact_now(msg.guidance, msg.user_index)
        except Exception:
            log.exception(
                "manual compaction failed",
                extra={"extra_fields": {"session_id": msg.session_id}},
            )
            code = "compaction_failed"
        if code is None or connection is None:
            return
        reply = build_error(code, _COMPACT_REFUSALS.get(code, code), session_id=msg.session_id)
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await connection.send(
                await self._scrub_reply(self.hub.finish(reply, connection), connection)
            )

    async def _answer_result(
        self, session: Session, msg: OpenResult | ShowTurnChanges, connection: Any
    ) -> None:
        """Send what the card at a job's end asked for (TD-5601)."""
        if isinstance(msg, OpenResult):
            reply = await open_result(session, msg, self._artifacts, self.config.session)
        else:
            reply = await show_changes(session, msg)
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await connection.send(
                await self._scrub_reply(self.hub.finish(reply, connection), connection)
            )

    async def _answer_restore(
        self, session: Session, msg: PreviewRestoreFiles | RestoreFiles, connection: Any
    ) -> None:
        """Send what the restore dialog waits for; a finished restore is in the log."""
        if isinstance(msg, PreviewRestoreFiles):
            reply: str | None = await preview_restore(session, msg)
        else:
            reply = await restore_files(session, msg)
            # A list that was sent meanwhile calls the chat busy, and nothing else would send one.
            self._announce_list()
        if reply is None or connection is None:
            return
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await connection.send(
                await self._scrub_reply(self.hub.finish(reply, connection), connection)
            )

    async def _dispatch_message(self, raw: str, _connection: Any) -> str | None:
        """Handle a post-handshake message from a client.

        Routes messages to the session layer. Returns a response string
        or None to send nothing.
        """
        try:
            msg: ClientMessageT = parse_client_message(raw)
        except HandshakeError as e:
            # Name what was refused when the frame says, so a window waiting
            # on its message (line comments, TD-5132) is not left waiting.
            kind, comment_ids = _refused_frame(raw)
            return build_error(
                e.code, e.message, in_reply_to=kind, comment_ids=comment_ids, fields=e.fields
            )

        # A chat used before the background revive reached it is revived
        # now, alone; nothing else waits for the rest.
        sid = getattr(msg, "session_id", None)
        if isinstance(sid, str) and self._restore_waiting(sid):
            try:
                await self._ensure_restored(sid)
            except LogUnreadError as e:
                log.warning("a chat was not opened", extra={"extra_fields": {"error": str(e)}})
                # What only its row knows goes on without the log, above all deleting it.
                if not isinstance(msg, _ROW_ONLY):
                    refused = build_error(
                        "chat_not_read",
                        "This chat could not be read just now, and nothing in it was changed. "
                        "Open it again in a moment.",
                        session_id=sid,
                        in_reply_to=msg.type,
                        comment_ids=_comment_ids(msg),
                    )
                    sent = msg.message_id if isinstance(msg, UserMessage) else None
                    return refused if sent is None else _name_refused(refused, sent)

        # TD-5508: a copy of a message this session already took is only
        # confirmed again. Before every refusal below: they are for a new
        # message, and this one was accepted.
        if isinstance(msg, UserMessage) and msg.message_id is not None:
            target = self.session_registry.get(msg.session_id)
            if target is None:
                return _name_refused(await self._dispatch_parsed(msg, _connection), msg.message_id)
            async with target.accepted.arriving(msg.message_id):
                if msg.message_id in target.accepted:
                    return UserMessageAccepted(
                        session_id=msg.session_id, message_id=msg.message_id
                    ).model_dump_json()
                return _name_refused(await self._dispatch_parsed(msg, _connection), msg.message_id)
        reply = await self._dispatch_parsed(msg, _connection)
        if reply is not None and frame_type(reply) == "setup_state":
            reply = await self._share_the_setup(reply)
        return _name_form(reply, msg.type) if msg.type in _FORMS else reply

    async def _answer_in_telegram(
        self, session_id: str, tool_call_id: str, approved: bool
    ) -> str | None:
        """Approve or Deny under an alert in Telegram (TD-5599). None: it counts. Else why not."""
        msg = (Approve if approved else Deny)(session_id=session_id, tool_call_id=tool_call_id)
        by = Approver("telegram")
        found = self.session_registry.get(session_id)
        if found is not None and found.asks_again(tool_call_id):
            reply = await self._take_when_asked(found, msg, by)
        else:
            reply = await self._dispatch_parsed(msg, None, by=by)
        if reply is None:
            return None
        why = str(json.loads(reply)["message"])
        # What names the call is meant for a program.
        return NOBODY_WAITS if repr(tool_call_id) in why else why

    async def _take_when_asked(
        self, session: Session, msg: _CardAnswer, by: Approver
    ) -> str | None:
        """The person answered a card from before a restart, and the turn has yet to open it
        again (TD-5587): the answer counts as soon as it is there."""
        assert session.turn_place is not None
        await session.turn_place.asked_again(msg.tool_call_id)
        if isinstance(msg, _Allows) and session.card_shows_anew(msg.tool_call_id):
            # The yes was for what the old card showed (TD-5593).
            return build_error(
                "no_pending_approval",
                "What this call would do has changed since. Look at its new card.",
                session_id=msg.session_id,
                tool_call_id=msg.tool_call_id,
            )
        # Whoever sent it was let through already, and may have closed the window since.
        return await self._dispatch_parsed(msg, None, by=by)

    async def _answer_when_asked(
        self, session: Session, msg: _CardAnswer, by: Approver, connection: Any
    ) -> None:
        reply = await self._take_when_asked(session, msg, by)
        if reply is not None and connection is not None:
            with contextlib.suppress(websockets.exceptions.ConnectionClosed):
                await connection.send(
                    await self._scrub_reply(self.hub.finish(reply, connection), connection)
                )

    async def _dispatch_parsed(
        self, msg: ClientMessageT, _connection: Any, *, by: Approver | None = None
    ) -> str | None:
        """Route one parsed message whose session is revived (TD-5508 split it off).

        *by*: who answered a card, when that was settled before (:meth:`_answer_when_asked`).
        """
        sid = getattr(msg, "session_id", None)

        # UPGRADE-02: a newer version's data folder is read-only here. What
        # reads, quits or stops still works; anything that would change the
        # folder (or start a turn that would) is refused, before the hub.
        # TD-5441: taking a device's full trust away only narrows, so it runs
        # here too, in memory until the next start (the handler says so).
        revoke = isinstance(msg, SetDeviceTrust) and not msg.full_trust
        if (newer := read_only()) is not None and msg.type not in READ_ONLY_MESSAGES and not revoke:
            return build_error(
                "data_read_only",
                f"This data folder was written by TST Desk {newer.written_by}. Update TST "
                "Desk to keep working; nothing is changed until then.",
                session_id=getattr(msg, "session_id", None),
                in_reply_to=msg.type,
                comment_ids=_comment_ids(msg),
            )

        # TD-5419: a setting the machine policy pins, or a host or server it
        # does not allow, is refused here, before any handler writes it.
        if (reason := message_refusal(self.config, msg)) is not None:
            return build_error(
                "managed_by_policy",
                reason,
                session_id=getattr(msg, "session_id", None),
                in_reply_to=msg.type,
                comment_ids=_comment_ids(msg),
            )
        # A chat in a folder outside the policy's workspace roots stays
        # readable; nothing that changes it or runs a turn in it (a message,
        # an edit and resend, a plan approval...) gets past here.
        if isinstance(sid, str) and msg.type not in _OUTSIDE_ROOTS_OK:
            held = self.session_registry.get(sid)
            outside = (
                await managed_guard.folder_refusal(self.config.managed, held.workspace_path)
                if held is not None
                else None
            )
            if outside is None and held is not None and getattr(held, "engine", None) == "grok":
                # A Grok chat started before the policy, or revived: its host
                # cannot be checked against model_hosts (review round 2).
                outside = managed_guard.grok_refusal(self.config.managed)
            if outside is not None:
                return build_error(
                    "managed_by_policy",
                    outside,
                    session_id=sid,
                    in_reply_to=msg.type,
                    comment_ids=_comment_ids(msg),
                )

        # TD-5015: peer policy, machine verbs, bridged ids. Never awaits
        # the network.
        handled = await self.hub.intercept(msg, _connection)
        if handled is not NOT_HANDLED:
            return cast("str | None", handled)

        # TD-5023: after the hub, so a bridged id was already forwarded to
        # the computer that runs it. Approve, deny and stop still pass, so
        # open turns can finish.
        if isinstance(msg, _TURN_STARTS) and self._drain.active and not self._takes_now(msg):
            sid = getattr(msg, "session_id", None)
            return build_error(
                "daemon_draining",
                DRAINING_MESSAGE,
                session_id=sid,
                in_reply_to=msg.type,
                comment_ids=_comment_ids(msg),
            )

        if isinstance(msg, Drain):
            return await self._drain_turns(msg)

        if msg.type in _WRITES_CONFIG:
            await self._load_outside_config_changes()

        if isinstance(msg, OpenWorkspace):
            # Validate before creating anything (TD-1103): a nonexistent or
            # non-directory path must not silently "succeed".
            workspace_path = Path(msg.path)
            # Blocking stat off the event loop (ASYNC240 precedent: TD-1104
            # diagnostics use to_thread for the same reason).
            if not await asyncio.to_thread(workspace_path.is_dir):
                return build_error(
                    "workspace_not_found",
                    f"Workspace path is not a directory: {msg.path}",
                )
            # Plant the commented config template on first open (TD-1103) —
            # never overwrites an existing config.
            try:
                await asyncio.to_thread(scaffold_workspace_config, workspace_path)
            except OSError as e:
                # ERRORS-01: a read-only folder used to end the window's
                # connection with no message at all.
                return build_error(
                    "workspace_not_writable",
                    f"TST Desk cannot write its settings folder (.tst) in {msg.path}: "
                    f"{e.strerror or e}.",
                    in_reply_to="open_workspace",
                )
            if msg.preset is not None and msg.preset not in self.config.presets:
                return build_error(
                    "unknown_preset",
                    f"Unknown preset {msg.preset!r}; declared: "
                    f"{', '.join(sorted(self.config.presets))}",
                )
            return await self._start_session(
                msg.path,
                preset=msg.preset,
                worktree=msg.worktree,
                permissions=await self._new_chat_permissions(msg.path, _connection),
            )

        if isinstance(msg, NewSession):
            # Anchor on an existing session: its workspace becomes the new
            # session's workspace (TD-1701). The path comes from the
            # registry, not the client — no re-validation, no config
            # scaffold. Memory templates are planted in _start_session.
            anchor = self.session_registry.get(msg.session_id)
            if anchor is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            if msg.preset is not None and msg.preset not in self.config.presets:
                return build_error(
                    "unknown_preset",
                    f"Unknown preset {msg.preset!r}; declared: "
                    f"{', '.join(sorted(self.config.presets))}",
                )
            # The folder, not the anchor's worktree (TD-5126). TD-5235: on
            # the entry asked for, with its engine, when one is named.
            return await self._start_session(
                anchor.project_path,
                preset=msg.preset,
                permissions=await self._new_chat_permissions(anchor.project_path, _connection),
            )

        if isinstance(msg, UserMessage):
            # Before the checks: nothing may change between them and the send.
            sent = await asyncio.to_thread(sent_now, msg.timezone)
            # Every refusal names in_reply_to, so the window can tell a
            # refused send from any other error and give a Send now row
            # still waiting for its turn back (TD-5112).
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            # Liveness honesty (TD-1711): a terminal session — or any
            # session whose loop is gone (restored tombstone, cancelled
            # while idle) — can never consume the message. Enqueueing
            # anyway would void it silently (observed 2026-08-14); refuse
            # with an actionable error the UI can render.
            runner = self.session_registry.get_runner(msg.session_id)
            if found.state in TERMINAL_STATES or runner is None or not runner.is_running:
                return build_error(
                    "session_not_running",
                    f"This session is {found.state} and can no longer run turns; "
                    "the message was not delivered. Start a new session and resend it.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            if (gone := await _missing_folder_refusal(found, msg.type)) is not None:
                return gone
            # TD-5161: a restore or worktree close is rewriting the folder;
            # a turn started now would write into it (or into a folder
            # about to be deleted).
            if (busy := _folder_busy_refusal(found, msg.type)) is not None:
                return busy
            # TD-5118: Grok's own tools never meet TST Desk's policy gate, so
            # a rule could not be kept there. Refused rather than dropped:
            # a --deny that silently did nothing would be worse than none.
            run = msg.run_permissions
            if run is not None and (run.allow or run.deny) and found.engine == "grok":
                return build_error(
                    "run_rules_unsupported",
                    "This session runs on the Grok engine, whose tools TST Desk's "
                    "policy does not judge, so --allow and --deny cannot hold there. "
                    "Use --on-ask alone, or a native session.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            # Attachment caps and the text/binary test are enforced here
            # (TD-1709), not in the composer: the client is not trustworthy,
            # so a UI-only gate is no gate at all. A refusal drops the whole
            # message — the copy says so — rather than delivering a turn the
            # user believes carried files it did not.
            # TD-5435: memory only, never a request; a tier with no vision
            # line follows what its model was last found to take.
            support = _active_tier_vision(found, _session_model_config(found, self.config))
            # Not asked yet: a refused image starts a check, and only then
            # does the refusal say to send again in a moment.
            checking = (
                support.source == "unchecked"
                and found.engine != "grok"
                and self._vision_check_for(found) is not None
            )
            try:
                allow_images = found.engine == "grok" or support.on
                if msg.attachments:
                    # A PDF, DOCX or XLSX is turned into text here (TD-5131):
                    # PDFium and unzip block, so off the event loop.
                    decoded = await asyncio.to_thread(
                        decode_attachments,
                        msg.attachments,
                        found.boundary_config.attachments,
                        allow_images=allow_images,
                        vision_source="checking" if checking else support.source,
                    )
                else:
                    decoded = []
            except AttachmentError as e:
                log.info(
                    "attachment refused",
                    extra={
                        "extra_fields": {
                            "session_id": msg.session_id,
                            "code": e.code,
                            "attachment_count": len(msg.attachments),
                        }
                    },
                )
                if e.code == "attachment_no_vision" and checking:
                    # TD-5435: never asked yet; ask now, so a retry can go through.
                    self._check_vision_soon(found)
                return build_error(
                    e.code, e.message, session_id=msg.session_id, in_reply_to=msg.type
                )

            # Extraction awaited (TD-5131): a drain or the session's end
            # that began meanwhile still holds, as if it came first.
            if msg.attachments:
                if self._drain.active and not self._takes_now(msg):
                    return build_error(
                        "daemon_draining",
                        DRAINING_MESSAGE,
                        session_id=msg.session_id,
                        in_reply_to=msg.type,
                    )
                runner = self.session_registry.get_runner(msg.session_id)
                if found.state in TERMINAL_STATES or runner is None or not runner.is_running:
                    return build_error(
                        "session_not_running",
                        f"This session is {found.state} and can no longer run turns; "
                        "the message was not delivered. Start a new session and resend it.",
                        session_id=msg.session_id,
                        in_reply_to=msg.type,
                    )
            # Checked with no await before add_user_message counts the turn,
            # so of two sends that both saw the session idle only one gets
            # in (TD-5160: `tst run --continue` races its own list_sessions).
            if msg.only_if_idle and found.turn_in_flight:
                return build_error(
                    BUSY_CODE,
                    "This session is running a turn. Let it finish, or answer its "
                    "approval in the TST Desk window, then send again.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )

            found.pending_images = [
                (item.name, item.data, item.media_type)
                for item in decoded
                if item.data is not None and item.media_type is not None
            ]
            display = render_user_content(msg.content, decoded)
            provider = build_provider_user_content(msg.content, decoded)
            queued = QueuedUserMessage(
                display=display,
                provider=provider,
                id=msg.message_id or str(uuid.uuid4()),
                run_permissions=msg.run_permissions,
                wait_for_server=msg.wait_for_server,
                typed=msg.content if decoded else None,
                attachments=turn_attachments(decoded),
                sent=sent,
            )
            try:
                await found.add_user_message(queued, refuse_unsaved=True, steer=msg.steer)
            except OSError as e:
                # Accepted means saved (TD-5155): a send that cannot reach
                # the queue file is refused, and the window puts the text
                # back in the composer, instead of being lost to the next
                # restart without a word (TD-5158). The text claims nothing
                # about the composer: older windows and every installed APK
                # show it as is and do not give the text back (TD-5160).
                found.pending_images = []
                log.warning(
                    "user message not saved; refused",
                    extra={"extra_fields": {"session_id": msg.session_id, "error": str(e)}},
                )
                reason = e.strerror or type(e).__name__
                return build_error(
                    "message_not_saved",
                    f"Couldn't save the message to disk ({reason}), so it was not sent. "
                    "Check that TST Desk's data folder is writable, then send it again.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            if msg.message_id is not None:
                await found.accepted.add(msg.message_id)
            # Title from the user's text, not the rendered body — an
            # attachment-only message must stay untitled (TD-3001).
            await self.name_chat(msg.session_id, msg.content)
            if found.router is not None and found.router.fast:
                # The switch may have ended Fast on its own (idle, media); the toggle follows.
                self._tasks.append(asyncio.create_task(self._sync_fast(found)))
            log.info(
                "user message enqueued",
                extra={
                    "extra_fields": {
                        "session_id": msg.session_id,
                        "content_length": len(msg.content),
                        "attachment_count": len(decoded),
                        "attachment_bytes": sum(a.size for a in decoded),
                        # TD-5112: joins the running turn at its next step.
                        "steer": msg.steer and found.steering_turn is not None,
                    }
                },
            )
            if msg.message_id is None:
                return None
            return UserMessageAccepted(
                session_id=msg.session_id, message_id=msg.message_id
            ).model_dump_json()

        if isinstance(msg, SendQueued | RemoveQueued):
            return await self._held_message_action(msg)

        if isinstance(msg, EditRule | RemoveRule):
            return await self._change_rule(msg)

        if isinstance(msg, LoadHistory):
            return await self._load_history(msg, _connection)

        if isinstance(msg, SubmitLineComments):
            return await self._submit_line_comments(msg)

        if isinstance(msg, ForkFrom):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            # An edit is a send (TD-1711): an ended session would cut its
            # conversation for a turn that never comes, and leave its log and
            # its saved conversation disagreeing (TD-5201).
            if found.state in TERMINAL_STATES:
                return build_error(
                    "session_not_running",
                    f"This session is {found.state} and can no longer run turns, so the "
                    "message was not changed. Start a new session to carry on.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            if (busy := _folder_busy_refusal(found, msg.type)) is not None:
                return busy
            result = await found.fork_from(msg.user_index, msg.content)
            if isinstance(result, str):
                return build_error(
                    result,
                    _BRANCH_REFUSALS.get(result, result),
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            await found.event_log.add(result)
            return None

        if isinstance(msg, RetryTurn):
            return await self._handle_retry_turn(msg)

        if isinstance(msg, EndWait):
            found = self.session_registry.get(msg.session_id)
            if found is not None and found.end_wait():
                return None
            why = f"Session {msg.session_id!r} not found"
            if found is not None:
                why = "This chat waits for nothing now."
            return build_error(
                "session_not_found" if found is None else "nothing_waits",
                why,
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )

        if isinstance(msg, ExtractAttachment):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            # TD-5131: the composer's chip for a staged document. Answered
            # later on this connection: reading a big PDF must not hold up
            # the next frame (an interrupt, an approval) behind it.
            connection = _connection

            async def send(reply: str) -> None:
                with contextlib.suppress(websockets.exceptions.ConnectionClosed):
                    await connection.send(
                        await self._scrub_reply(self.hub.finish(reply, connection), connection)
                    )

            self._extractions.start(msg, found.boundary_config.attachments, send)
            return None

        if isinstance(msg, OpenResult | ShowTurnChanges):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            # A big file takes a while, as a restore does: see there.
            self._tasks.append(
                asyncio.create_task(
                    self._answer_result(found, msg, _connection),
                    name=f"result:{msg.session_id[:8]}",
                )
            )
            return None

        if isinstance(msg, PreviewRestoreFiles | RestoreFiles):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            # TD-5125: "Restore files to here", and the preview it shows first.
            # Many files take a while: a Stop in another chat, sent on this
            # connection, must not wait behind them (TD-5585).
            self._tasks.append(
                asyncio.create_task(
                    self._answer_restore(found, msg, _connection),
                    name=f"restore:{msg.session_id[:8]}",
                )
            )
            return None

        if isinstance(msg, CompactContext):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            code = found.compact_refusal(msg.user_index)
            if code is not None:
                return build_error(
                    code, _COMPACT_REFUSALS.get(code, code), session_id=msg.session_id
                )
            # The worker writes the summary, which can take up to its
            # timeout (TD-5128). Awaited here it would hold every later
            # message on this connection, a stop or an approval included,
            # so it runs beside it: the fold arrives as context_compacted,
            # a late refusal as an error frame.
            self._tasks.append(
                asyncio.create_task(
                    self._compact_in_background(found, msg, _connection),
                    name=f"compact:{msg.session_id[:8]}",
                )
            )
            return None

        if isinstance(msg, SetBranch):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            result = await found.set_branch(msg.user_index, msg.sibling_index)
            if isinstance(result, str):
                return build_error(
                    result,
                    _BRANCH_REFUSALS.get(result, result),
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            await found.event_log.add(result)
            return None

        if isinstance(msg, Cancel):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            await self.session_registry.cancel(msg.session_id)
            self.state.active_sessions = max(0, self.state.active_sessions - 1)
            # Return the cancellation event
            for event in reversed(found.event_log.all_events):
                if isinstance(event, SessionStateEvent) and event.state == "cancelled":
                    return event.model_dump_json()
            events = found.event_log.events_from(found.event_log.last_seq)
            if events:
                return events[0].model_dump_json()
            return None

        if isinstance(msg, StopTurn):
            # End the turn only. The runner stays, and the session stays
            # in the active count — the conversation is still open.
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            # Stop answers its open approval cards: recorded as this connection's.
            by = self._approver(_connection)
            await found.stop_turn(by=by, good_enough=msg.good_enough)
            return None

        if isinstance(msg, (RunVerify, DenyVerify)):
            # TD-4204 ask mode: the parked verify lives on the session,
            # not an approval card. Unknown session is the same miss as
            # cancel; a session with nothing pending is a silent no-op.
            from .autonomy.verify import confirm_pending_verify, deny_pending_verify

            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            if isinstance(msg, RunVerify):
                await confirm_pending_verify(found)
            else:
                await deny_pending_verify(found)
            return None

        if isinstance(msg, Resume):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            # Reload the workspace boundary so raised caps take effect;
            # the loop re-checks caps before its next model call and
            # re-pauses if the new caps are still exceeded. A charter
            # run keeps its charter's wall and caps.
            error = reload_session_boundary(found, found.workspace_path)
            if error is not None:
                log.warning(
                    "boundary config invalid on resume; keeping current caps",
                    extra={"extra_fields": {"session_id": msg.session_id, "error": str(error)}},
                )
            await found.resume()
            await found.event_log.add(boundary_update_event(found, "resume"))
            return None

        if isinstance(msg, SetPermissions):
            return await self._handle_set_permissions(msg, _connection)

        if isinstance(msg, AnswerHeldAsks):
            return await self._handle_answer_held_asks(msg, self._approver(_connection))

        if isinstance(msg, SetPlan):
            return await self._handle_set_plan(msg)

        if isinstance(msg, SetEffort):
            return await self._handle_set_effort(msg)
        if isinstance(msg, SetFast):
            return await self._handle_set_fast(msg)
        if isinstance(msg, SetUltracode):
            return await self._handle_set_ultracode(msg)

        if isinstance(msg, SetSessionPreset):
            return await self._handle_set_session_preset(msg)
        if isinstance(msg, SwitchPreset):
            return await self._handle_switch_preset(msg)
        if isinstance(msg, GetPresetRoles):
            # TD-5241: the roles of the entry Settings → Model is editing,
            # in the shape setup_state gives the active one.
            entry = self.config.presets.get(msg.name)
            if entry is None:
                return build_error(
                    "unknown_preset",
                    f"Unknown preset {msg.name!r}; declared: "
                    f"{', '.join(sorted(self.config.presets))}",
                )
            own = entry.tier_map()
            return PresetRoles(
                preset=msg.name,
                tier_slugs=dict(self._slug_snapshot.get(msg.name, {})),
                tier_credentials={name: tier.credential for name, tier in own.items()},
                tier_loopback={name: is_loopback_url(tier.base_url) for name, tier in own.items()},
                tier_cards=self._tier_cards(
                    {str(name): tier for name, tier in own.items()}, msg.name
                ),
                brain_every_message=entry.brain_every_message,
            ).model_dump_json()
        if isinstance(msg, CheckPresets):
            # TD-5240: keys by presence, this computer's servers by a keyless
            # ask, the Grok CLI by its path. Nothing leaves the machine.
            _grok_path, grok_found = await asyncio.to_thread(_probe_grok, self.config.engine.binary)
            # TD-5242: asking this computer's model servers is for the person
            # at it (TD-5180's rule for the port scan). A phone still learns
            # about keys and the Grok CLI; a server it cannot ask reads ready.
            # A device with full trust asks as the computer does (TD-5441).
            from_afar = self.ws_server.peer_view(_connection).remote
            from_afar = from_afar and not self.hub.holds_full_trust(_connection)

            async def _not_asked(_urls: list[str]) -> dict[str, bool]:
                return {}

            readiness = await check_presets(
                self.config,
                key_stored=self._credential_is_stored,
                answers=_not_asked if from_afar else loopback_answers,
                grok_found=grok_found,
            )
            return PresetReadiness(rows=readiness).model_dump_json()

        if isinstance(msg, TrustWorkspaceConfig):
            return await self._handle_trust_workspace_config(msg)

        if isinstance(msg, SetSpendCap):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            ws = found.workspace_path
            # TD-5126: a worktree's untracked config is the project's file.
            home = config_home(found)
            try:
                after = self.workspace_trust.write_through(
                    home, lambda: save_spend_cap(home, msg.spend_usd), owns=("caps.spend_usd",)
                )
            except UntrustedConfigError as e:
                return build_error("workspace_config_untrusted", str(e), session_id=found.id)
            except ConfigError as e:
                return build_error("bad_request", str(e), session_id=found.id, fields=_at_fault(e))
            await self._follow_project_config(found)
            if not after.applies:
                # The budget made a refused section valid and exposed
                # loosening the card never showed (TD-5113): the file now
                # waits on the card, so its sessions drop to the defaults.
                await self._reapply_workspace_configs(home, ws)
                return None
            error = reload_session_boundary(found, ws)
            if error is not None:
                return build_error("bad_request", str(error), session_id=found.id)
            await found.event_log.add(boundary_update_event(found, config_source(found)))
            return None

        if isinstance(msg, SetTier):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            if found.router is None:
                return build_error(
                    "session_not_live",
                    f"Session {msg.session_id!r} has no live agent loop "
                    "(restored after restart); its tier cannot be changed",
                )
            if found.router.plan_mode and msg.tier != "brain":
                return build_error(
                    "plan_mode",
                    "Plan mode is on; only the brain tier is allowed",
                    session_id=found.id,
                )
            try:
                previous = found.router.active_tier
                found.router.set_tier(msg.tier)
            except ValueError as e:
                return build_error("bad_request", str(e))
            # Timeline entry for the manual switch (TD-1005)...
            await found.event_log.add(
                TierSwitchedEvent(
                    session_id=found.id,
                    tier=msg.tier,
                    previous=previous,
                    seq=1,  # overwritten by event log
                )
            )
            # ...then acknowledge with the new state so the title bar snaps
            # over even before the next turn starts (TD-1006).
            await found.event_log.add(
                tier_state_event(found, _session_model_config(found, self.config))
            )
            log.info(
                "tier override set",
                extra={
                    "extra_fields": {
                        "session_id": found.id,
                        "tier": msg.tier,
                    }
                },
            )
            return None

        if isinstance(msg, AlertSeen):
            self.phone_alerts.seen(self.ws_server.device_of(_connection), msg.ids)
            return None
        if isinstance(msg, _CardAnswer) and by is None:
            by = self._approver(_connection, getattr(msg, "via", None))
            found = self.session_registry.get(msg.session_id)
            if found is not None and found.asks_again(msg.tool_call_id):
                # Beside this connection's other messages, a Stop among them.
                self._tasks.append(
                    asyncio.create_task(
                        self._answer_when_asked(found, msg, by, _connection),
                        name=f"answer:{msg.session_id[:8]}",
                    )
                )
                return None

        if isinstance(msg, (Approve, Deny)):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    tool_call_id=msg.tool_call_id,
                )
            # Resolution reaches the parked dispatcher via the
            # session-owned future; the session stays parked regardless
            # of which client (or none) is attached (TD-802).
            approved = isinstance(msg, Approve)
            detail = msg.reason if isinstance(msg, Deny) else None
            # TD-5421: who decided, from the connection it came on.
            assert by is not None
            if not found.resolve_approval(msg.tool_call_id, approved, detail, by=by):
                return build_error(
                    "no_pending_approval",
                    f"No pending approval {msg.tool_call_id!r} in session {msg.session_id!r}",
                    session_id=msg.session_id,
                    tool_call_id=msg.tool_call_id,
                )
            return None

        if isinstance(msg, AnswerQuestion):
            # TD-5121: like approve, any attached client may answer; the
            # session owns the parked question, not the connection.
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    tool_call_id=msg.tool_call_id,
                    in_reply_to=msg.type,
                )
            return answer_question(found, msg)

        if isinstance(msg, ReviewPlan):
            # TD-5123: like approve, any attached client may review; the
            # session owns the parked plan, not the connection.
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    tool_call_id=msg.tool_call_id,
                    in_reply_to=msg.type,
                )
            return answer_plan(found, msg)

        if isinstance(msg, AlwaysAllow | AlwaysAllowTool):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                    tool_call_id=msg.tool_call_id,
                )
            pending = found.get_pending_approval(msg.tool_call_id)
            if pending is None:
                return build_error(
                    "no_pending_approval",
                    f"No pending approval {msg.tool_call_id!r} in session {msg.session_id!r}",
                    session_id=msg.session_id,
                    tool_call_id=msg.tool_call_id,
                )
            assert by is not None
            # TD-5471: a signed-in site's card saves the site to the global
            # list, not a workspace rule; the chat allows it too.
            whole_tool = isinstance(msg, AlwaysAllowTool)
            site = found.browser_site_cards.get(msg.tool_call_id)
            if site is not None and not pending.from_worker and not whole_tool:
                return await self._always_allow_site(found, msg.tool_call_id, site, by)
            # External-import approvals (TD-505) have no tool; they are
            # class-C reads and can never be always-allowed (TD-803 c4).
            if pending.tool is None:
                return build_error(
                    "class_c_not_always_allowable",
                    "External imports can never be always-allowed",
                )
            # TD-5281: a child's card offers no Always allow, so this is an
            # older window or a hand-made frame. The person did say yes to
            # this call, so it runs once; no rule is saved for the workspace.
            if pending.from_worker:
                found.resolve_approval(msg.tool_call_id, True, by=by)
                return build_error(
                    "not_always_allowable",
                    "Approved once. A worker's request can't be always-allowed: the rule "
                    "would cover the whole workspace. Add one in Settings → Policy if you "
                    "want it.",
                    session_id=found.id,
                )
            # The narrowest rule, never a blanket grant; None when the
            # call is a class-C decision (TD-803 criterion 4), or a shell
            # command chained from several commands (TD-5101).
            # TD-5586: its own request when the person chose the whole tool.
            call = (
                pending.tool,
                pending.arguments,
                pending.decision_class,
                Path(found.workspace_path),
            )
            rule = (
                propose_allow_tool(found.policy, *call)
                if whole_tool
                else propose_always_allow(*call)
            )
            if rule is None and pending.decision_class.value == "C":
                return build_error(
                    "class_c_not_always_allowable",
                    "Steps that can do lasting harm can never be always-allowed",
                )
            if rule is None:
                return build_error(
                    "not_always_allowable",
                    "This tool can't be always-allowed as a whole: that is for the tools of "
                    "an MCP server or a plugin, and not when a rule of yours asks here."
                    if whole_tool
                    else "A chained shell command can't be always-allowed: "
                    "each command needs its own rule in .tst/config.yaml",
                )
            # TD-5113: never merge a rule into a config that is not in
            # force. The card offers no Always allow then; a click that
            # races a trust change still approves this one call (below), so
            # it is never left parked with no card to answer it.
            saved: PolicyConfig | None = None
            gate_error: str | None = None
            # TD-5126: a worktree's untracked config is the project's file.
            home = config_home(found)
            try:
                before = self.workspace_trust.before_write(home)
                # TD-5149: the file as it is now, not the copy the session
                # opened with. Nothing reloads that copy when the user edits
                # .tst/config.yaml by hand, and saving it would write over
                # every rule added since.
                saved = policy_from_mapping(before.path, before.effective)
            except UntrustedConfigError:
                gate_error = build_error(
                    "workspace_config_untrusted",
                    f"Approved once. {workspace_config_path(home)} loosens "
                    "settings you have not trusted, so the rule was not saved. Trust the "
                    "workspace config to save rules into it.",
                    session_id=found.id,
                )
            except ConfigError as e:
                gate_error = build_error(
                    "policy_save_failed", f"Approved once; failed to save policy: {e}"
                )
            # TD-5149: an ask or never rule for this same call is the user's
            # guard, and Always allow never replaces it, whether the session
            # loaded it or it was written to the file since. The card is gone
            # once the click lands, so the call is answered here: the ask
            # rule was asking for this yes, a never rule refuses. Checked
            # before the trust gate's answer, so a never rule refuses there
            # too.
            in_force = [*found.policy.rules, *(saved.rules if saved is not None else [])]
            stricter = stricter_rule(PolicyConfig(rules=in_force), rule)
            if stricter is not None:
                named = f"`{stricter.tool}: {stricter.args}` → {stricter.effect}"
                allowed = stricter.effect == "ask"
                found.resolve_approval(
                    msg.tool_call_id, allowed, None if allowed else f"policy rule {named}", by=by
                )
                return build_error(
                    "policy_rule_stricter",
                    f"{'Approved once' if allowed else 'Denied'}. The rule {named} in "
                    f"{workspace_config_path(home)} covers this call, so "
                    "Always allow did not replace it. Revoke that rule in Settings → Policy "
                    "if you want this call to run without asking.",
                    session_id=found.id,
                )
            if saved is None:
                found.resolve_approval(msg.tool_call_id, True, by=by)
                return gate_error
            saved = add_rule(saved, rule)
            try:
                save_policy(home, saved)
                after = self.workspace_trust.after_write(home, before, owns=("policy.rules",))
            except ConfigError as e:
                return build_error("policy_save_failed", f"Failed to save policy: {e}")
            await self._follow_project_config(found)
            # The session runs under what was just saved, rules added by
            # hand included, in the object the dispatcher already holds.
            adopt_policy(found.policy, saved)
            # Resolve the parked call as approved so the loop proceeds.
            found.resolve_approval(msg.tool_call_id, True, by=by, outcome="always_allowed")
            if whole_tool:
                await self._note_phone_change(
                    APPROVAL_SWITCHES, f"always allowed the tool {pending.tool.name} in a project."
                )
            if not after.applies:
                await self._reapply_workspace_configs(home, found.workspace_path)
            return None

        if isinstance(msg, ListPolicyRules):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            return PolicyRules(
                seq=1,
                rules=[rule_summary(r) for r in found.policy.rules],
            ).model_dump_json()

        if isinstance(msg, RevokePolicyRule):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            # TD-5126: a worktree's untracked config is the project's file,
            # so a revoke reaches every later session, not only this copy.
            home = config_home(found)
            try:
                before = self.workspace_trust.before_write(home)
                # TD-5149: revoke from the file as it is now, so rules added
                # by hand since the session opened are kept.
                saved = policy_from_mapping(before.path, before.effective)
            except UntrustedConfigError as e:
                return build_error("workspace_config_untrusted", str(e), session_id=found.id)
            except ConfigError as e:
                return build_error("policy_save_failed", f"Failed to save policy: {e}")
            if not remove_rule(saved, msg.tool, msg.args):
                if not any((r.tool, r.args) == (msg.tool, msg.args) for r in found.policy.rules):
                    return build_error(
                        "policy_rule_not_found",
                        f"No policy rule {msg.tool!r}: {msg.args!r} to revoke",
                    )
                # Already gone from the file (removed by hand): the session
                # catches up with it and there is nothing to write.
                adopt_policy(found.policy, saved)
                return PolicyRules(
                    seq=1,
                    rules=[rule_summary(r) for r in found.policy.rules],
                ).model_dump_json()
            try:
                save_policy(home, saved)
                after = self.workspace_trust.after_write(home, before, owns=("policy.rules",))
            except ConfigError as e:
                return build_error("policy_save_failed", f"Failed to save policy: {e}")
            await self._follow_project_config(found)
            adopt_policy(found.policy, saved)
            if not after.applies:
                await self._reapply_workspace_configs(home, found.workspace_path)
            return PolicyRules(
                seq=1,
                rules=[rule_summary(r) for r in found.policy.rules],
            ).model_dump_json()

        if isinstance(msg, SetSkipAllApprovals):
            self.skip_all_approvals = msg.enabled
            save_skip_all(self.data_dir, msg.enabled)
            if msg.enabled:
                by = self._approver(_connection)
                for session in await self.session_registry.list_sessions():
                    if not session.ignores_skip_all:
                        session.resolve_skippable_approvals(by)
                # TD-5283: from a phone this is a phone permission in use.
                await self._note_phone_change(
                    APPROVAL_SWITCHES,
                    "turned approval prompts off for every session on this computer.",
                )
            # APPROVE-05: every window and phone shows the switch as it is,
            # not only the one that flipped it.
            await self._tell_other_windows_the_catalog()
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetLoadGlobalMemory):
            self.load_global_memory = msg.enabled
            save_global_memory(self.data_dir, msg.enabled)
            for session in await self.session_registry.list_sessions():
                session.load_global_memory = msg.enabled
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetCoworker):
            self.coworker_enabled = msg.enabled
            save_coworker(self.data_dir, msg.enabled)
            await self._tell_other_windows_the_catalog()
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetAwakeOnBattery):
            return await self._handle_set_awake_on_battery(msg)

        if isinstance(msg, SetClosedSpace):
            return await self._handle_set_closed_space(msg)

        if isinstance(msg, SetVoice):
            return await self._handle_set_voice(msg)

        if isinstance(msg, Transcribe):
            if heard_by_voice_block(self.config):
                try:
                    import binascii

                    audio = base64.b64decode(msg.audio_b64, validate=True)
                except (binascii.Error, ValueError):
                    return build_error("bad_request", "The audio clip was not valid base64.")
                if len(audio) > MAX_AUDIO_BYTES:
                    return build_error(
                        "attachment_too_large",
                        f"That clip is {len(audio)} bytes; the limit is {MAX_AUDIO_BYTES}. "
                        "Hold a shorter phrase, or use OS dictation.",
                    )
                try:
                    text = await transcribe_audio(audio, msg.mime, self.config.voice)
                except VoiceError as exc:
                    return Transcript(
                        seq=1, text="", error=exc.message, ok=False, detail=exc.message
                    ).model_dump_json()
                return Transcript(seq=1, text=text, ok=True).model_dump_json()
            return (await transcribe_speech(self.config, msg.audio_b64, msg.mime)).model_dump_json()

        if isinstance(msg, InstallReadAloud):
            self.read_aloud.install()
            return ReadAloudState(read_aloud=self.read_aloud.info()).model_dump_json()

        if isinstance(msg, ReadAloudRequest):
            # Answered later, on its own: the next message on this connection,
            # a Stop among them, never waits for a sentence.
            request = msg.id

            async def heard(wav: bytes, problem: str) -> None:
                audio = ReadAloudAudio(
                    id=request,
                    ok=not problem,
                    audio_b64=base64.b64encode(wav).decode("ascii"),
                    detail=problem,
                )
                await self.ws_server.send_to(_connection, audio.model_dump_json())

            self.read_aloud.ask(_connection, msg.text, heard)
            return None

        if isinstance(msg, StopReadAloud):
            self.read_aloud.stop(_connection)
            return None

        if isinstance(msg, SetRemoteAttach):
            return await self._handle_set_remote_attach(msg)

        if isinstance(msg, SetPhonePermission):
            return await self._handle_set_phone_permission(msg, _connection)
        if isinstance(msg, SetDeviceTrust):
            answer = await handle_set_device_trust(
                msg,
                _connection,
                ws=self.ws_server,
                hub=self.hub,
                trust=self.device_trust,
                setup_state=self._setup_state_event,
                newest=self._newest_setup_frame,
            )
            if self._newest_setup is not None:  # told there, to the device it is about too
                _SETUP_TOLD.set(self._newest_setup[1])
            return answer
        if isinstance(msg, RotateRemoteToken):
            return await self._handle_rotate_remote_token()
        if isinstance(msg, StartPairing | CancelPairing | RemoveRemoteDevice):
            return await self._handle_pairing_verb(msg, _connection)

        if isinstance(msg, SetCuIndicators):
            self.cu_indicators = CuIndicatorPrefs(
                glow=msg.glow,
                agent_cursor=msg.agent_cursor,
                show_on_real_display=msg.show_on_real_display,
            )
            save_cu_indicators(self.data_dir, self.cu_indicators)
            set_current_prefs(self.cu_indicators)
            await asyncio.to_thread(self._mirror_overlay_prefs)
            if self.ax_driver is not None and not self._agent_cursor_wanted():
                await self.ax_driver.cursor_off()
            if not (msg.glow and msg.agent_cursor and msg.show_on_real_display):
                # TD-5297: from a phone this is a phone permission in use.
                await self._note_phone_change(
                    COMPUTER_USE, "changed what shows on screen while computer use runs."
                )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, DecideFolderTrust):
            return await self._handle_decide_folder_trust(msg)

        if isinstance(msg, RevokeFolderTrust):
            return await self._handle_revoke_folder_trust(msg)

        if isinstance(msg, RestoreLastGoodConfig):
            return await self._handle_restore_config()

        if isinstance(msg, SetCuPolicy):
            denied = tuple(item.strip() for item in msg.denied_apps if item.strip())
            self.cu_policy = CuPolicy(
                enabled=msg.enabled,
                mode=msg.mode,
                unhide_on_finish=msg.unhide_on_finish,
                denied_apps=denied,
                allowed_apps=self.cu_policy.allowed_apps,
            )
            save_cu_policy(self.cu_policy)
            if msg.enabled:
                await self._note_phone_change(
                    COMPUTER_USE, f"turned computer use on ({msg.mode.replace('_', ' ')})."
                )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetEmailNotify):
            return await self._handle_set_email_notify(msg)

        if isinstance(msg, GetConfigEditor | SetConfigValue | ResetConfigValue):
            return await self._handle_config_editor(msg)

        if isinstance(msg, TestEmail):
            return await self._handle_test_email(msg)

        if isinstance(msg, GithubConnect):
            return await self._github_coordinator().connect_json()

        if isinstance(msg, GithubDisconnect):
            return await self._github_coordinator().disconnect_json()

        if isinstance(msg, MicrosoftConnect):
            return await self._microsoft_coordinator().connect_json()

        if isinstance(msg, MicrosoftDisconnect):
            return await self._microsoft_coordinator().disconnect_json()

        if isinstance(msg, GoogleConnect):
            return await self._google_coordinator().connect_json()

        if isinstance(msg, GoogleDisconnect):
            return await self._google_coordinator().disconnect_json()

        if isinstance(msg, SetJudgments):
            # TD-708 (dev): persist the judgments block; running sessions
            # keep the wiring they started with, new sessions pick it up.
            credential = self.config.judgments.typesafe_credential
            if msg.typesafe_credential is not None:
                cleaned = msg.typesafe_credential.strip()
                known = set(self.config.credentials) | {DEFAULT_CREDENTIAL_ID}
                if cleaned not in known:
                    return build_error(
                        "bad_request",
                        f"Unknown credential {cleaned!r}; declared: {', '.join(sorted(known))}",
                    )
                credential = cleaned
            base_url = self.config.judgments.typesafe_base_url
            if msg.backend == "typesafe" and not base_url.strip():
                # Configs written before the shipped judgments section pin an
                # empty URL; backfill from the package default (data, §2.3).
                base_url = _shipped_typesafe_base_url()
            self.config.judgments = JudgmentsConfig(
                verification=msg.verification,
                semantic_breaker=msg.semantic_breaker,
                candidate_selection=msg.candidate_selection,
                confidence_threshold=msg.confidence_threshold,
                max_state_chars=msg.max_state_chars,
                backend=msg.backend,
                typesafe_base_url=base_url,
                typesafe_model=self.config.judgments.typesafe_model,
                typesafe_credential=credential,
            )
            # On the loop, with no await between its read and its write, like
            # every config.yaml writer: in a worker thread it could interleave
            # with a Settings → Configuration edit and drop it (TD-5203).
            self._write_config(lambda: save_judgments(self.config.judgments, self.config_path))
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetWorkspacePin):
            pins = [p for p in self.workspace_pins if p != msg.path]
            if msg.pinned:
                pins.append(msg.path)
            self.workspace_pins = pins
            save_workspace_pins(self.data_dir, pins)
            await self._tell_other_windows_the_catalog()
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, Attach):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            return await self._handle_attach(msg, found, _connection)

        if isinstance(msg, Detach):
            return await self._handle_detach(msg, _connection)

        if isinstance(msg, ListSessions):
            return await self._handle_list_sessions()

        # ── Session lifecycle (TD-1715) ──────────────────────────────
        # Each verb answers with the refreshed list, so one reply carries
        # both the acknowledgement and the rebinding the client needs when
        # the session it was following just left the default view.
        if isinstance(msg, ArchiveSession):
            refusal = await archive_session(self._session_store, msg.session_id, msg.archived)
            return refusal if refusal is not None else await self._changed_list()

        if isinstance(msg, SetSessionStar):
            if self._session_store.get(msg.session_id) is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            stars = [i for i in self.session_stars if i != msg.session_id]
            if msg.starred:
                stars.append(msg.session_id)
            self.session_stars = stars
            save_session_stars(self.data_dir, stars)
            return await self._changed_list()

        if isinstance(msg, CloseWorktree):
            if msg.action != "merge" or _connection is None:
                return await self._handle_close_worktree(msg)
            # The repository's own check may take minutes (TD-5581), and a stop
            # or an approval for another chat must not wait behind it.
            self._tasks.append(
                asyncio.create_task(
                    self._merge_in_background(msg, _connection),
                    name=f"merge:{msg.session_id[:8]}",
                )
            )
            return None

        if isinstance(msg, DeleteSession):
            record = self._session_store.get(msg.session_id)
            live = self.session_registry.get(msg.session_id)
            doomed = await self._checked_out(msg.session_id, "being deleted")
            if doomed is not None and doomed.busy:
                # TD-5161: deleting now would orphan the worktree and its
                # branch, with the setup still running for nobody.
                return build_error(
                    "worktree_busy",
                    "The worktree's setup is still running. Delete the session when it ends.",
                    session_id=msg.session_id,
                )
            refusal = await delete_session(
                self.session_registry,
                self._session_store,
                msg.session_id,
                self._release_session,
                persist=self._session_persist,
            )
            if refusal is None:
                self._restore_pending.pop(msg.session_id, None)
                await write_off_loop(self._session_index.forget, msg.session_id)
                self._clear_deleted_words()
                self.session_stars = [i for i in self.session_stars if i != msg.session_id]
                save_session_stars(self.data_dir, self.session_stars)
                # TD-5471: the chat's browser tab goes too, in the background
                # so a slow or absent app never holds up the delete.
                self._tasks.append(
                    asyncio.create_task(
                        close_session_tab(self.browser_driver, msg.session_id),
                        name="browser-tab-close",
                    )
                )
                # TD-5126: an unchanged worktree goes with its session; one
                # with changes stays on disk, on its branch.
                if doomed is not None:
                    await settle(doomed)
                # TD-5585: what undo keeps for a folder goes with its last chat.
                if record is not None:
                    undo = live.undo if live is not None else None
                    self._tasks.append(
                        asyncio.create_task(
                            self._undo.chat_deleted(record, undo), name="undo-of-deleted"
                        )
                    )
            return refusal if refusal is not None else await self._changed_list()

        if isinstance(msg, MoveSession):
            outside = await managed_guard.folder_refusal(self.config.managed, msg.workspace_path)
            if outside is not None:
                return build_error("managed_by_policy", outside, session_id=msg.session_id)
            if self._session_worktree(msg.session_id) is not None:
                # The worktree belongs to the folder it came from (TD-5126).
                return build_error(
                    "worktree_session",
                    "This session works in a git worktree. Close the worktree, then move it.",
                    session_id=msg.session_id,
                )
            refusal = await move_session(
                self.session_registry,
                self._session_store,
                msg.session_id,
                msg.workspace_path,
            )
            return refusal if refusal is not None else await self._changed_list()

        if isinstance(msg, RenameSession):
            refusal = await rename_session(self._session_store, msg.session_id, msg.title)
            return refusal if refusal is not None else await self._changed_list()

        if isinstance(msg, GetInstructionStack):
            return await self._handle_get_instruction_stack(msg)

        if isinstance(msg, ListInstructions):
            return await self._handle_list_instructions(msg)

        if isinstance(msg, GetHooks):
            return self._handle_get_hooks(msg)

        if isinstance(msg, ListCommands):
            return await self._handle_list_commands(msg)

        if isinstance(msg, ListMemory):
            return await self._handle_list_memory(msg)

        if isinstance(msg, SaveMemory):
            return await self._handle_save_memory(msg)

        if isinstance(msg, CreateRule):
            return await self._handle_create_rule(msg)

        if isinstance(msg, GetCharter):
            return await self._handle_get_charter(msg)

        if isinstance(msg, SaveCharter):
            return await self._handle_save_charter(msg)

        if isinstance(msg, StartAutonomy):
            return await self._handle_start_autonomy(msg)

        if isinstance(msg, ListPins):
            return await self._handle_list_pins(msg)

        if isinstance(msg, SearchSessions):
            return await search_sessions_reply(self._session_index, self._session_store, msg)

        if isinstance(msg, AddPin):
            return await self._handle_add_pin(msg)

        if isinstance(msg, RemovePin):
            return await self._handle_remove_pin(msg)

        if isinstance(msg, ListArtifacts):
            return await self._handle_list_artifacts(msg)

        if isinstance(msg, OpenArtifact):
            return await self._handle_open_artifact(msg)

        if isinstance(msg, ReadArtifactChunk):
            return await self._handle_read_artifact_chunk(msg)

        if isinstance(msg, DesignHitTest):
            return await self._handle_design_hit_test(msg)

        if isinstance(msg, ListJobs):
            return await self._handle_list_jobs()

        if isinstance(msg, GetCodeFeed):
            return await self._handle_get_code_feed(_connection, msg.since)

        if isinstance(msg, SaveJob):
            return await self._handle_save_job(msg)

        if isinstance(msg, WorkerStop):
            found = self.session_registry.get(msg.session_id)
            if found is None or not await found.workers.stop(
                msg.worker_id, "stopped from the window", by=self._approver(_connection)
            ):
                return build_error(
                    "worker_not_found",
                    "That worker is not running.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            return None

        if isinstance(msg, DismissScheduleProposal):
            found = self.session_registry.get(msg.session_id)
            if found is None or await settle_schedule(found, msg.proposal_id, "dismissed") is None:
                return build_error(
                    "proposal_not_found",
                    "That proposal is no longer open.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            return None

        if isinstance(msg, DeleteJob):
            return await self._handle_delete_job(msg)

        if isinstance(msg, ParseJob):
            return await self._handle_parse_job(msg)

        if isinstance(msg, RunJob):
            return await self._handle_run_job(msg)

        if isinstance(msg, StopJob):
            self._in_flight.stop(msg.job_id, by=self._approver(_connection))
            return await self._job_list_event()

        if isinstance(msg, RestoreJob):
            return await self._handle_restore_job(msg)

        if isinstance(msg, ListJobRuns):
            return await self._handle_list_job_runs(msg)

        if isinstance(msg, ListJobTemplates):
            return await self._handle_list_job_templates()

        if isinstance(msg, SaveJobTemplate):
            return await self._handle_save_job_template(msg)

        if isinstance(msg, DeleteJobTemplate):
            return await self._handle_delete_job_template(msg)

        if isinstance(msg, GetSessionJobSource):
            return await self._handle_get_session_job_source(msg)

        # ── Onboarding (TD-1101 first-run wizard) ────────────────────
        if isinstance(msg, GetSetupState):
            state = await self._setup_state_event()
            _SETUP_TOLD.set(state)  # asked, not changed
            return state.model_dump_json()

        if isinstance(msg, SetApiKey):
            try:
                cred_id = await self._store_named_key(
                    msg.api_key, msg.credential, msg.name, msg.base_url
                )
            except KeychainLockedError as e:
                # TD-1105: unlock guidance, not raw `security` stderr.
                return build_error("keychain_locked", str(e))
            except (KeychainError, NotImplementedError) as e:
                at_fault = {"api_key": str(e)} if isinstance(e, KeychainValueError) else None
                return build_error(
                    "key_store_failed", f"Could not store the API key: {e}", fields=at_fault
                )
            except ConfigError as e:
                return _refused_value(e)
            # Never log the key; the ack is a refreshed setup_state.
            self._invalidate_stored_probe()
            log.info(
                "api key stored in keychain",
                extra={"extra_fields": {"credential": cred_id}},
            )
            # TD-5296: from a phone this is a phone permission in use.
            await self._note_phone_change(MODELS_AND_KEYS, f"saved the API key '{cred_id}'.")
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, ValidateApiKey):
            return (await self._validate_api_key(msg.api_key, msg.credential)).model_dump_json()

        # ── Add a model (TD-5172) ────────────────────────────────────
        if isinstance(msg, ListEndpointModels):
            listed = await self._list_endpoint_models(msg)
            await self._learn_vision([(listed.base_url, listed.models)])
            return listed.model_dump_json()

        if isinstance(msg, ScanLocalServers):
            # TD-5419: only the local servers on hosts the policy allows.
            servers = [
                s
                for s in self.config.local_servers
                if managed_guard.host_refusal(self.config.managed, s.base_url) is None
            ]
            scanned = await scan_local_servers(servers)
            await self._learn_vision([(srv.base_url, srv.models) for srv in scanned.servers])
            return scanned.model_dump_json()

        if isinstance(msg, AddModel):
            return await self._handle_add_model(msg)

        if isinstance(msg, TestModel):
            return (await self._test_model(msg.preset)).model_dump_json()

        if isinstance(msg, DeleteApiKey):
            # TD-1102: key removable from settings. Same ack pattern as
            # set_api_key — the fresh setup_state flips has_api_key.
            # TD-5182: only an API key's id, never another keychain item.
            if not is_key_id(msg.provider.strip()):
                return build_error("bad_request", f"There is no saved key called {msg.provider!r}.")
            try:
                await delete_api_key(msg.provider)
            except KeychainLockedError as e:
                return build_error("keychain_locked", str(e))
            except (KeychainError, NotImplementedError) as e:
                return build_error("key_delete_failed", f"Could not remove the API key: {e}")
            self._drop_provider_clients()
            self._invalidate_stored_probe()
            log.info(
                "api key removed from keychain",
                extra={"extra_fields": {"credential": msg.provider}},
            )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetCredential):
            try:
                self._upsert_credential_name(msg.credential, msg.name, msg.base_url)
            except ConfigError as e:
                return _refused_value(e)
            self._invalidate_stored_probe()
            await self._note_phone_change(MODELS_AND_KEYS, f"changed the API key '{msg.name}'.")
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, DeleteCredential):
            try:
                await self._delete_named_credential(msg.credential)
            except KeychainLockedError as e:
                return build_error("keychain_locked", str(e))
            except (KeychainError, NotImplementedError) as e:
                return build_error("key_delete_failed", f"Could not remove the API key: {e}")
            except ConfigError as e:
                return build_error("bad_request", str(e))
            self._invalidate_stored_probe()
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetTierCredential):
            try:
                save_tier_credential(msg.preset, msg.tier, msg.credential or None, self.config_path)
            except ConfigError as e:
                return build_error("bad_request", str(e))
            try:
                self._reload_user_config()
            except ConfigError as e:
                return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
            log.info(
                "tier credential changed",
                extra={"extra_fields": {"preset": msg.preset, "tier": msg.tier}},
            )
            await self._note_phone_change(
                MODELS_AND_KEYS, f"changed which key the model '{msg.preset}' uses."
            )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetEngine):
            try:
                save_engine_kind(msg.kind, self.config_path)
            except ConfigError as e:
                return build_error("bad_request", str(e))
            try:
                self._reload_user_config()
            except ConfigError as e:
                return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
            log.info(
                "engine changed",
                extra={"extra_fields": {"engine": msg.kind}},
            )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetGrokMode):
            if msg.mode not in ("plan", "default") and self.config.policy_closed:
                # TD-5399: nothing runs unasked while a newer version's
                # policy setting stands.
                return build_error(
                    "closed_by_newer_data",
                    "Grok cannot run unasked while this data, written by a newer TST Desk, "
                    "keeps every tool asking.",
                    session_id=msg.session_id,
                )
            found = self.session_registry.get(msg.session_id)
            if found is None or found.grok_acp is None or not found.grok_session_id:
                return build_error(
                    "not_grok_session",
                    "This session is not running the Grok engine.",
                    session_id=msg.session_id,
                )
            try:
                await found.grok_acp.set_mode(found.grok_session_id, msg.mode)
            except GrokEngineError as e:
                return build_error(e.code, e.message, session_id=msg.session_id)
            event = GrokMode(session_id=found.id, mode=msg.mode, modes=[], seq=1)
            await found.event_log.add(event)
            return event.model_dump_json()

        if isinstance(msg, RunGrokCommand):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    "Session not found",
                    session_id=msg.session_id,
                )
            name = msg.name.strip().lstrip("/")
            argument = msg.argument.strip()
            text = f"/{name} {argument}".strip()
            if (busy := _folder_busy_refusal(found, msg.type)) is not None:
                return busy
            await found.add_user_message(text)
            return None

        if isinstance(msg, ApproveGrokPlan):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    "Session not found",
                    session_id=msg.session_id,
                )
            comment = msg.comment.strip()
            text = "Approve the plan and start implementing."
            if comment:
                text = f"{text} {comment}"
            if (busy := _folder_busy_refusal(found, msg.type)) is not None:
                return busy
            await found.add_user_message(text)
            return None

        if isinstance(msg, ListGrokSessions):
            rows = await asyncio.to_thread(list_grok_sessions)
            return GrokSessionList(
                seq=1,
                sessions=[
                    GrokSessionEntry(
                        id=row["id"],
                        title=row["title"],
                        cwd=row["cwd"],
                        updated_at=row["updated_at"],
                    )
                    for row in rows
                ],
            ).model_dump_json()

        if isinstance(msg, ListGrokExtensions):
            rows = await asyncio.to_thread(list_grok_extensions)
            return GrokExtensions(
                seq=1,
                items=[
                    GrokExtension(
                        kind=row["kind"],  # type: ignore[arg-type]
                        name=row["name"],
                        detail=row.get("detail", ""),
                    )
                    for row in rows
                ],
            ).model_dump_json()

        if isinstance(msg, OpenInTerminal):
            found = self.session_registry.get(msg.session_id)
            grok_id = found.grok_session_id if found is not None else None
            cwd = found.workspace_path if found is not None else ""
            if not grok_id:
                return build_error(
                    "not_grok_session",
                    "No Grok session id to resume in a terminal.",
                    session_id=msg.session_id,
                )
            try:
                await asyncio.to_thread(open_in_terminal, grok_id, cwd)
            except (OSError, ValueError) as e:
                return build_error("open_failed", str(e), session_id=msg.session_id)
            return None

        if isinstance(msg, SetPreset):
            if msg.name not in self.config.presets:
                return build_error(
                    "unknown_preset",
                    f"Unknown preset {msg.name!r}; declared: "
                    f"{', '.join(sorted(self.config.presets))}",
                )
            try:
                self._write_config(lambda: save_active_preset(msg.name, self.config_path))
            except ConfigError as e:
                return build_error("bad_request", str(e))
            # New sessions route on the new preset immediately; existing
            # sessions keep the tier slugs they opened with.  model_copy
            # keeps the process-wide cached instance untouched.
            self.config = self.config.model_copy(update={"active_preset": msg.name})
            self._slug_snapshot = _snapshot_slugs(self.config)
            log.info(
                "active preset changed",
                extra={"extra_fields": {"preset": msg.name}},
            )
            await self._tell_other_windows_the_catalog()
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, DuplicatePreset | SetPresetLabel | DeletePreset | AddGrokPreset):
            return await self._handle_catalog_edit(msg)

        if isinstance(msg, SplitSharedRole):
            # SETMODEL-02: the role gets its own entry; nothing it means changes.
            try:
                split_role(msg.preset, msg.tier, self.config_path)
                self._reload_user_config()
            except ConfigError as e:
                return build_error("bad_request", str(e), in_reply_to=msg.type)
            log.info(
                "shared role split",
                extra={"extra_fields": {"preset": msg.preset, "tier": msg.tier}},
            )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetBrainEveryMessage):
            if msg.preset not in self.config.presets:
                return build_error("unknown_preset", f"Unknown preset {msg.preset!r}")
            try:
                apply_edit(
                    self.config_path,
                    "set",
                    ["presets", msg.preset, "brain_every_message"],
                    msg.on,
                )
                self._reload_user_config()
            except (ConfigEditRefused, ConfigError) as e:
                return build_error("bad_request", str(e))
            log.info(
                "brain every message changed",
                extra={"extra_fields": {"preset": msg.preset, "on": msg.on}},
            )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetTierSlug):
            try:
                save_tier_slug(msg.preset, msg.tier, msg.slug, self.config_path)
            except ConfigError as e:
                return _refused_value(e)
            # Reload so the edit takes effect on new sessions without a
            # restart. Existing sessions keep the slug they opened with, the
            # same contract set_preset holds them to.
            try:
                self._reload_user_config()
            except ConfigError as e:
                # The write landed but the result will not load. Say so rather
                # than serving a stale config that disagrees with the file.
                return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
            log.info(
                "tier slug changed",
                extra={"extra_fields": {"preset": msg.preset, "tier": msg.tier}},
            )
            # TD-5185: a new slug's prices come from its card, after the
            # slug itself is safely written.
            refused = await self._refresh_model_cards(msg.preset, msg.tier)
            if refused is not None:
                return refused
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, RefreshModelCards):
            refused = await self._refresh_model_cards(msg.preset, msg.tier)
            if refused is not None:
                return refused
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetTierContextWindow):
            refused = self._set_tier_context_window(msg.preset, msg.tier, msg.context_window)
            if refused is not None:
                return refused
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetPromptCache):
            refused = self._set_prompt_cache(msg.preset, msg.tier, msg.on)
            if refused is not None:
                return refused
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetMcpServer):
            try:
                # Settings sends no timeouts; keep the ones already set (TD-5105).
                prior = self.config.mcp.servers.get(msg.id)
                # A new transport, or a url on another host (TD-5161), cannot
                # use the old opt-in or credentials: they were for that server.
                kept = (
                    prior is not None
                    and prior.transport == msg.transport
                    and url_host(prior.url) == url_host(msg.url)
                )
                spec = McpServerConfig(
                    transport=msg.transport,
                    command=msg.command,
                    url=msg.url,
                    enabled=msg.enabled,
                    timeout_seconds=prior.timeout_seconds if prior else None,
                    startup_timeout_seconds=prior.startup_timeout_seconds if prior else None,
                    max_call_seconds=prior.max_call_seconds if prior else None,
                    # Nor the plan-mode read-only list (TD-5123).
                    read_only_tools=list(prior.read_only_tools) if prior else [],
                    # Nor the proxy opt-out (TD-5424), hand-set too.
                    use_proxy=prior.use_proxy if prior else True,
                    # Nor the off-box opt-in (TD-5136), which is hand-set.
                    allow_remote=prior.allow_remote if prior and kept else False,
                    # Nor env or headers (TD-5110): only set_mcp_secret edits
                    # those. A new transport cannot use the old ones.
                    env=dict(prior.env) if prior and kept else {},
                    # The names a stdio server inherits (TD-5304) are hand-set
                    # like the opt-in, and only for the command they were for.
                    inherit_env=(
                        list(prior.inherit_env)
                        if prior and kept and prior.command == msg.command
                        else []
                    ),
                    headers=dict(prior.headers) if prior and kept else {},
                )
                save_mcp_server(msg.id, spec, self.config_path)
            except ConfigError as e:
                return _refused_value(e)
            except ValidationError as e:
                return build_error("bad_request", all_reasons(e), fields=field_reasons(e))
            if prior is not None and not kept:
                await forget_server_secrets(msg.id, prior)
                self._invalidate_stored_probe()
            try:
                self._reload_user_config(reconnect_mcp=False)
            except ConfigError as e:
                return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
            await self._mcp.reload(self.config.mcp)
            log.info("mcp server saved", extra={"extra_fields": {"server_id": msg.id}})
            await self._note_phone_change(
                MCP_SERVERS,
                server_saved_summary(msg.id, msg.command, msg.url, existed=prior is not None),
                server_id=msg.id,
            )
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, DeleteMcpServer):
            removed = self.config.mcp.servers.get(msg.id)
            try:
                delete_mcp_server_entry(msg.id, self.config_path)
            except ConfigError as e:
                return build_error("bad_request", str(e))
            if removed is not None:
                await forget_server_secrets(msg.id, removed)
                self._invalidate_stored_probe()
            try:
                self._reload_user_config(reconnect_mcp=False)
            except ConfigError as e:
                return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
            await self._mcp.reload(self.config.mcp)
            log.info("mcp server removed", extra={"extra_fields": {"server_id": msg.id}})
            # Whoever removed it, there is nothing left to attribute.
            self.phone_store.forget_origin(msg.id)
            await self._note_phone_change(MCP_SERVERS, f"removed MCP server '{msg.id}'.")
            return (await self._setup_state_event()).model_dump_json()

        if isinstance(msg, SetMcpSecret | DeleteMcpSecret):
            return await self._handle_mcp_secret(msg)

        if isinstance(msg, PreviewMcpImport):
            return self._preview_mcp_import(msg).model_dump_json()

        if isinstance(msg, ImportMcpServers):
            return await self._handle_import_mcp_servers(msg)

        # ── Diagnostics (TD-1104 doctor) ─────────────────────────────
        if isinstance(msg, RunDiagnostics):
            # TD-5441: the full-trust row names paired devices, which a remote
            # peer's setup_state leaves out; only the window and a device with
            # full trust get it.
            devices_named = (
                _connection is None
                or not self.ws_server.peer_is_remote(_connection)
                or self.hub.holds_full_trust(_connection)
            )
            report = await self._diagnostics_report(devices_named=devices_named)
            if self._recoveries():  # its rows name them, so somebody was told
                await self._note_told(shown=True)
            return report.model_dump_json()

        if isinstance(msg, ReachServer):
            found = self.session_registry.get(msg.session_id)
            at = await found.way_to(msg.port) if found is not None else None
            return ServerReached(session_id=msg.session_id, port=msg.port, at=at).model_dump_json()

        if isinstance(msg, GetUndoSize | FreeUpUndo):
            return await self._handle_undo_space(msg)

        # ── Carry on with a newer version's data (TD-5399) ─────────────
        if isinstance(msg, PlanDataBackup | ContinueWithBackup):
            return await self._handle_data_backup(msg)

        # ── Usage and cost (TD-1706) ─────────────────────────────────
        if isinstance(msg, GetUsage):
            try:
                return (await self._usage_report()).model_dump_json()
            except sqlite3.Error as e:
                # A kept audit.db that cannot be read: a short report would
                # understate the spend (TD-5420, round 4).
                return build_error("usage_unreadable", f"Usage could not be read: {e}")

        if isinstance(msg, ExportUsage):
            return await self._usage_export(msg.format)

        # ── The audit view and export (TD-5421); loopback-only in peer_policy ──
        if isinstance(
            msg,
            BrowserLoginsList | BrowserLoginsImport | BrowserLoginRemove | BrowserImportFileDelete,
        ):
            return await self._handle_browser_login(msg, _connection)

        if isinstance(msg, GetAuditRows):
            return await get_audit_rows(
                msg, self._read_audit, self.data_dir, self._audit_in_memory()
            )

        if isinstance(msg, ExportAudit):
            return await export_audit(msg, self._read_audit, self.data_dir, self._audit_in_memory())

        # ── A support bundle (TD-5425); loopback-only in peer_policy ──
        if isinstance(msg, PlanSupportBundle):
            return await self._plan_support_bundle()

        if isinstance(msg, SaveSupportBundle):
            return await self._save_support_bundle(msg)

        if isinstance(msg, CheckCuPermissions):
            return (await self._cu_permissions_event(first_run=False)).model_dump_json()

        if isinstance(msg, ResetCuPermissions):
            # Window action (TD-4823): the host resets its TCC rows and
            # re-prompts. Never reachable from a tool call.
            return (await self._cu_permissions_event(first_run=False, reset=True)).model_dump_json()

        if isinstance(msg, EndSession):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            if found.turn_in_flight:
                return build_error(
                    "session_busy",
                    "End session waits until the current turn finishes.",
                    session_id=msg.session_id,
                )
            await self._run_distill(found)
            return None

        if isinstance(msg, MemoryAccept | MemoryEdit | MemoryReject):
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            # After a restart it is only in the chat's log (TD-5581).
            parked = self._pending_memory.get(msg.session_id) or open_proposal(
                found.event_log.all_events
            )
            if parked is None or parked.proposal_id != msg.proposal_id:
                await self._expire_memory_proposal(found, msg.proposal_id)
                return build_error(
                    "no_memory_proposal",
                    "No live memory proposal to accept, edit, or reject.",
                    session_id=msg.session_id,
                )
            home = notes_home(found)
            if not isinstance(msg, MemoryReject):
                if not await asyncio.to_thread(Path(home).is_dir):
                    return build_error(
                        "workspace_not_found", f"Workspace path is not a directory: {home}"
                    )
                try:
                    # One at a time: two chats of a project write the same files.
                    async with self._notes_lock:
                        if isinstance(msg, MemoryEdit):
                            paths = await apply_edits(home, parked.proposal, msg.files, found)
                        else:
                            paths = await apply_proposal(home, parked.proposal, found)
                        await MemoryCommitter(Path(home)).commit(paths)
                except MemoryCapError as e:
                    return build_error("memory_cap", str(e), session_id=msg.session_id)
                except NoteUnreadableError as e:
                    return build_error("memory_unreadable", str(e), session_id=msg.session_id)
            self._pending_memory.pop(msg.session_id, None)
            decision: Literal["saved", "edited", "dismissed"] = "saved"
            if not isinstance(msg, MemoryAccept):
                decision = "edited" if isinstance(msg, MemoryEdit) else "dismissed"
            await found.event_log.add(
                MemoryProposalDecision(
                    session_id=msg.session_id,
                    proposal_id=msg.proposal_id,
                    decision=decision,
                    seq=1,
                )
            )
            return None if isinstance(msg, MemoryReject) else await self._memory_files_reply(home)

        if isinstance(msg, SteeringAccept | SteeringEdit | SteeringReject):
            # TD-5140: the only path that writes an agent-proposed steering
            # edit, and only from the user's own message.
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            return await decide_steering(found, msg)

        if isinstance(msg, Shutdown):
            if msg.stop_work:
                self._ends_work = self._approver(_connection)
            self._request_shutdown("websocket")
            log.info(
                "shutdown requested via websocket",
                extra={"extra_fields": {"stop_work": msg.stop_work}},
            )
            return None

        if isinstance(msg, SetCuKill):
            await self._apply_cu_kill(msg.killed, write_file=True)
            # TD-5223: report what is true, not what was asked. An outside
            # TST_CU_MCP_STOP in this process keeps the switch engaged.
            killed = msg.killed or cu_stopfile.env_stop_engaged()
            if killed != msg.killed:
                self.set_computer_use_killed(killed, write_file=False)
            if killed:
                self._cu_reason = await asyncio.to_thread(cu_stopfile.stop_reason)
            # Connection-scoped: the switch is process-wide, so this is
            # not written to any session log (TD-3404). Every other window and
            # phone shows it too (TD-5574); the watch sees no change to tell.
            await self.ws_server.broadcast(self._cu_kill_frame(), exclude=_connection)
            return self._cu_kill_frame()

        return None

    async def _revive_session(
        self,
        session_id: str,
        workspace_path: str,
        loaded: LoadedSession,
        rebuilt: RebuiltConversation | None = None,
    ) -> None:
        """Start a loop on a persisted conversation.

        Invents one thing only: the seal on a turn a restart cut in half
        (TD-5018). Its open tool calls get a reply that says they may have
        partly run, and the turn ends with a failed ``turn_complete``, so
        the window stops showing it as running and the next request is
        one a provider accepts. Once sealed the log has its
        ``turn_complete``, so a second restore finds nothing to seal.
        The same goes for a steering proposal still open in the log: the
        old process held it in memory, so it is closed as ``expired``
        (TD-5140) rather than replayed as a card nothing can act on.
        """
        sess = await self.session_registry.restore(session_id, workspace_path, "idle")
        record = self._session_store.get(session_id)
        if record is not None:
            sess.worktree = SessionWorktree.from_record(record.worktree)
        if record is not None and record.engine == "grok":
            sess.engine = "grok"
        elif record is not None and record.engine == "native":
            sess.engine = "native"
        else:
            sess.engine = self.config.engine.kind
        self._bind_session_preset(sess, record.preset if record is not None else "")
        if loaded.events:
            sess.event_log.replace(loaded.events)
        events = loaded.events
        cut = open_turn(events)
        rows = await asyncio.to_thread(self._session_persist.load_queue, session_id)
        goes_on = False
        stood: TurnFile | None = None
        # TD-5587: the unattended run that is not over in this chat, and why it can't go on.
        kept = await self._kept_run(record)
        no_run = await self._run_cannot_go_on(sess, kept) if kept is not None else None
        run_lost = no_run is not None
        # And the job whose run works in this chat, or waits in it.
        job = await self._job_of(record)
        # TD-5587: what the agent had read when TST Desk stopped, and the chat does not show.
        late: list[UserTurn] = []
        unlogged: list[QueuedUserMessage] = []
        if loaded.conversation is not None:
            conversation = loaded.conversation
            unlogged = not_in_the_log(rows, events, conversation) if rebuilt is None else []
            if rebuilt is None and (cut or unlogged):
                stood, gone = await self._stood(record)
                if gone or run_lost:
                    stood, run_lost = None, True
                if stood is not None:
                    step = int(stood.spent.get("step", 0))
                    late = missing_lines(
                        sess.id, unlogged, conversation, turn_id=stood.turn_id, step=step
                    )
                    events = [*events, *late]
                    stood = await self._goes_on(sess, record, stood, events, conversation)
            if stood is None and unlogged:
                # Nothing goes on with them: they wait for Send, as if it had never read them.
                events, late = loaded.events, []
                waiting = {m.id for m in unlogged}
                conversation = [m for m in conversation if m.turn_id not in waiting]
            cut = cut or stood is not None
            goes_on = stood is not None or (
                cut and not run_lost and await self._goes_on_waiting(sess, record, conversation)
            )
            # Also a call that a broken loop left open, in a turn that was sealed since
            # (TD-5605), and the calls of a cancelled turn, which is not cut (TD-5606).
            # The turn that goes on does its own open calls (TD-5587).
            sess.conversation[:] = (
                conversation if stood is not None else repair_cut_conversation(conversation)
            )
        if kept is not None and no_run is None and cut and not goes_on:
            no_run = "What it was doing could not be taken up again."
        run = kept if no_run is None else None
        if run is None:
            # Its next step, also of a run that "Stop everything" ended (TD-5603).
            rows = [row for row in rows if not row.get("autonomy_step")]
        #: The run had ended a turn, and the next one had not begun.
        between = run is not None and not cut
        if run is not None:
            self._be_unattended(sess, run.charter)
            run.put_back(sess, loaded.events)
        #: The job's run had its chat, and its message had not come up yet.
        works = job is not None and works_in(job, session_id)
        begins = works and not cut and not any(isinstance(e, UserTurn) for e in events)
        if job is not None and (goes_on or begins):
            sess.scheduled_run = works
            sess.reports_to = job.deliver_to
            sess.ignores_skip_all = job.origin == "agent" and not job.allow_skip_all
        # A chat that was talked in has a log: it is damaged or gone (TD-5574).
        no_log = not events and bool(window_user_turns(sess.conversation))
        if no_log:
            sess.event_log.begins_later()
        #: Nothing was cut and nothing is lost: what was next in the queue begins.
        next_one = (
            record is not None
            and not (cut or unlogged or no_log or rebuilt or kept)
            and await self._begins_from_queue(record, rows, events)
        )
        # TD-5586: chosen for this chat, so it holds over a restart.
        sess.permissions = read_permissions(record.permissions if record is not None else None)
        # TD-5123: plan mode is read-only, so a restart keeps it. Set before
        # the loop starts, so no turn and no tier_state sees it off.
        if restored_plan_mode(record.plan_mode if record is not None else None, loaded.events):
            sess.router = TierRouter()
            sess.router.set_plan(True)
        # The picker's effort is kept the same way (a row without one, or
        # a level this build no longer knows, takes the configured default).
        # The Ultracode switch rides in the same string (TD-5195), and a
        # row that falls back to the default effort takes the default
        # switch too.
        level, ultracode = read_effort_record(record.effort if record is not None else None)
        if sess.router is None:
            sess.router = TierRouter()
        # JOURNEY1-10: the chat's model-call count, so a restart does not
        # hand it back to brain.
        if record is not None and record.model_calls is not None:
            sess.router.restore_turn_count(record.model_calls)
        # A row with no stored effort starts where its model says (TD-5234).
        session_cfg = _session_model_config(sess, self.config).session
        sess.router.set_effort(level if level is not None else session_cfg.default_effort)
        sess.router.set_ultracode(ultracode if level is not None else session_cfg.default_ultracode)
        sess.loaded_mcp_tools[:] = await asyncio.to_thread(
            self._session_persist.load_loaded_tools, session_id
        )
        sess.asks.restore(await asyncio.to_thread(self._session_persist.load_asks, session_id))
        await self._attach_session_runtime(sess)
        if run is not None and between:
            # With the time that the log shows, before a line comes after the restart. The
            # turn that goes on is kept below.
            await keep_run(sess, between=run.between)
        events = [*loaded.events, *[await sess.event_log.add(line) for line in late]]
        if cut and not goes_on:
            await self._seal_cut_turn(sess)
        if rebuilt is not None:
            await sess.event_log.add(
                ChatRecovered(
                    session_id=session_id,
                    lost="conversation",
                    kept_as=rebuilt.kept_as,
                    gaps=rebuilt.gaps,
                    seq=1,
                )
            )
        elif no_log:
            await sess.event_log.add(ChatRecovered(session_id=session_id, lost="log", seq=1))
        # TD-5508: every message accepted before the stop is known by its id.
        # The queue and the log cover an id whose own line was not saved.
        sess.accepted.restore(
            await asyncio.to_thread(self._session_persist.load_accepted, session_id)
        )
        sess.accepted.restore(m.id for m in messages_from_rows(rows))
        sess.accepted.restore(e.turn_id for e in events if isinstance(e, UserTurn))
        # TD-5122: the task list is the newest one the log kept.
        restore_task_list(sess, loaded.events)
        # What its finished steps fell short in is in the chat's row.
        restore_goal_steps(
            sess, record.goal_steps if record is not None else None, cut=cut and not goes_on
        )
        # TD-5124: so is the goal.
        restore_goal(sess, loaded.events)
        # TD-5123: so is the pinned plan.
        restore_pinned_plan(sess, loaded.events)
        # TD-5140: open steering proposals lived in the old process's memory.
        await expire_restored_steering(sess, loaded.events)
        # TD-5263: and schedule proposals.
        await expire_restored_schedule(sess, loaded.events)
        # TD-5137: so did its background shell jobs.
        # What a crash left of them is ended now (TD-5602).
        waited = await sess.shell_jobs.restore(
            loaded.events, await asyncio.to_thread(self._session_persist.load_jobs, session_id)
        )
        # TD-5299: and its background workers.
        await restore_workers(sess, loaded.events)
        if stood is None:
            # Before the next message, which the first model call then answers knowing it. The
            # turn that goes on takes them in itself, behind its open calls (TD-5587).
            await inject_worker_notes(sess, sess.conversation)
        await self._seal_cut_review(sess, loaded.events)
        await self._emit_working_context(sess, config_source(sess), unless_logged=True)
        if stood is not None:
            # TD-5587: counted and on disk before anything of the step is done again, so a
            # start that crashes here too is known to the next one.
            place = sess.open_turn_place(stood.turn_id, stood)
            waited = sess.server_wait.code is not None
            count_cut(stood, events, sess.conversation, waited=waited)
            count_time(stood, loaded.events)
            await place.keep_now()
            await self._message_of_cut_turn(sess, stood, rows)
            if self._audit_writer is not None:
                self._audit_writer.goes_on(sess.id, events, place.audit_key)
            await take_up(sess, place)
            for asked in asks_again(sess, place):
                self.phone_alerts.still_asks(sess, asked)
        if lost := calls_left_open(events, sealed=cut and not goes_on):
            if self._audit_writer is not None:
                self._audit_writer.knows(sess.id, lost)
            await close_calls(sess, lost)
        if cut and not goes_on:
            await close_unasked_approvals(sess)
        # TD-5155: those that no turn had started yet follow the turn that goes on, or wait
        # for the person (TD-5587).
        waits = stood is not None and stood.waiting is not None
        follow = await restore_queue(
            sess,
            rows,
            events,
            goes_on=next_one
            or ((goes_on or between or begins) and not waits and nobody_paused(events)),
        )
        if goes_on:
            sess.run_last_turn(resumed=True)
        else:
            await drop_before(sess)
        sess.follow_turn(follow)
        if run is not None and between:
            if run.between and any(message.autonomy_step for message in follow):
                sess.autonomy_turns += 1  # counted, and not written down yet
            elif run.between:
                sess.run_goes_on()
            elif not follow:
                await self._first_prompt(sess, run.charter)
        if kept is not None and no_run is not None:
            await tell_cannot_go_on(sess, kept, no_run, self._notify_unattended_stop)
        if waited and not goes_on and run is None and self._ends_work is None:
            # TD-5602: the chat waited for a command, which the restart ended. A run that goes
            # on takes the news with its next step.
            await wake(sess)
        log.info(
            "revived session",
            extra={
                "extra_fields": {
                    "session_id": session_id,
                    "events": sess.event_log.last_seq,
                    "messages": len(sess.conversation),
                    "goes_on": goes_on or between,
                    "cut_at": stood.step["at"] if stood is not None else None,
                }
            },
        )

    def _keeps_waiting(self, record: SessionRecord) -> bool:
        """Whether *record*'s turn waited for its model server and may go on.

        Not once ``provider_retry`` was turned off, and not in a newer
        version's folder, where this build starts nothing.
        """
        return (
            record.server_wait is not None
            and server_wait.allowed(self.config.provider_retry)
            and read_only() is None
        )

    async def _stood(self, record: SessionRecord | None) -> tuple[TurnFile | None, bool]:
        """Where the chat's open turn stood when TST Desk stopped, if this build may go on
        with it: not in a newer version's folder. And whether who sent it is gone, a job or
        an unattended run: then nothing takes the turn up."""
        if record is None or record.engine == "grok" or read_only() is not None:
            return None, False
        row = await asyncio.to_thread(self._session_persist.load_turn, record.session_id)
        stood = TurnFile.read(row)
        if stood is None or stood.kind not in GOES_ON:
            return None, stood is not None
        sender: object = stood
        if stood.kind == "autonomy":
            sender = await self._kept_run(record)
        elif stood.kind == "scheduled":
            sender = await self._job_of(record)
        return (stood, False) if sender is not None else (None, True)

    async def _kept_run(self, record: SessionRecord | None) -> KeptRun | None:
        """The unattended run that was not over in this chat when TST Desk stopped, if this
        build may go on with it: not in a newer version's folder."""
        if record is None or record.engine == "grok" or read_only() is not None:
            return None
        return KeptRun.read(
            await asyncio.to_thread(self._session_persist.load_run, record.session_id)
        )

    async def _job_of(self, record: SessionRecord | None) -> Job | None:
        """The scheduled job whose run was open in this chat when TST Desk stopped, if this
        build may go on with it."""
        if record is None or record.engine == "grok" or read_only() is not None:
            return None
        try:
            return await asyncio.to_thread(job_of_chat, self.data_dir, record.session_id)
        except OSError:
            log.exception("the scheduled jobs could not be read")
            return None

    async def _run_cannot_go_on(self, sess: Session, kept: KeptRun) -> str | None:
        """Why *kept* ends with the restart, or None: what its start asked is asked again."""
        root = Path(sess.workspace_path)
        outside = await managed_guard.folder_refusal(self.config.managed, root)
        if outside is not None:
            return outside
        if not await asyncio.to_thread(root.is_dir):
            return f"{root} is not there any more."
        return await may_go_on(root, self.config)

    async def _goes_on(
        self,
        sess: Session,
        record: SessionRecord | None,
        stood: TurnFile,
        events: Sequence[DaemonEvent],
        conversation: Sequence[ChatMessage],
    ) -> TurnFile | None:
        """*stood*, when the cut turn goes on from it (turn_place.py). None seals it, as when
        its folder is gone."""
        if not fits(stood, events, conversation):
            return None
        if await _missing_folder_refusal(sess, "retry_turn") is not None:
            return None
        if (
            record is not None
            and record.server_wait is not None
            and self._keeps_waiting(record)
            and stood.step["at"] != "batch"
            and cut_reply(conversation, stood) is None
        ):
            # Its next try is due when it was, not now.
            with contextlib.suppress(KeyError, TypeError, ValueError):
                sess.server_wait.restore(record.server_wait)
        return stood

    async def _message_of_cut_turn(
        self, sess: Session, stood: TurnFile, rows: Sequence[dict[str, Any]]
    ) -> None:
        """The stop came between the message's line in the log and the saved conversation:
        the queue still has it as the model gets it."""
        if stood.step["at"] != "start" or len(sess.conversation) != stood.step["n"]:
            return
        if stood.step.get("again"):
            return  # tried again: it was there before
        queued = next((m for m in messages_from_rows(rows) if m.id == stood.turn_id), None)
        turn = last_turn(sess.event_log.all_events)
        said = queued.provider if queued else turn.content if turn is not None else ""
        sess.conversation.append(ChatMessage(role="user", content=said))
        await sess.conversation_changed()

    async def _goes_on_waiting(
        self, sess: Session, record: SessionRecord | None, conversation: Sequence[ChatMessage]
    ) -> bool:
        """Take over the wait a restart cut off (server_wait.py). False seals the turn.

        The turn stood between two model calls, so nothing of it is lost. If it
        waited for a helper, the agent reads in the call's result that the
        helper is gone. A command that ran beside such a helper is a real cut,
        as is a folder that is gone.
        """
        if record is None or record.server_wait is None or not self._keeps_waiting(record):
            return False
        cut = cut_calls(conversation)
        names = {call.function.name if call.function else "" for call in cut}
        if names - _RUNS_HELPERS:
            return False
        if await _missing_folder_refusal(sess, "retry_turn") is not None:
            return False
        try:
            sess.server_wait.restore(record.server_wait)
        except (KeyError, TypeError, ValueError):
            log.warning(
                "stored server wait is unreadable",
                extra={"extra_fields": {"session_id": sess.id}},
            )
            return False
        return True

    async def _seal_cut_turn(self, sess: Session) -> None:
        """End a turn the last daemon died in the middle of (TD-5018).

        Runs after the persist hooks are attached, so the seal and the
        repaired conversation both reach disk.
        """
        tier = sess.router.active_tier if sess.router is not None else "brain"
        began: float | None = None
        for event in sess.event_log.all_events:
            if isinstance(event, TurnRetried) or (
                isinstance(event, UserTurn) and event.steer is None
            ):
                began = event.ts or 0.0
            elif began is not None:
                began = min(began, event.ts or 0.0)  # the clock can be set back in a turn
        cost, tokens = await self._cut_turn_spend(sess.id, since=began or 0.0)
        await sess.event_log.add(
            TurnComplete(
                session_id=sess.id,
                tokens=tokens,
                cost=cost,
                tier=tier,
                duration=0,
                failed=self._ends_work is None,
                error_code=INTERRUPTED_BY_RESTART if self._ends_work is None else "stopped",
                seq=1,
            )
        )
        await sess.conversation_changed()
        # TD-5587: a place that this version could not use is void now.
        with contextlib.suppress(OSError):
            await write_off_loop(self._session_persist.save_turn, sess.id, None)
        log.info("sealed cut turn", extra={"extra_fields": {"session_id": sess.id}})

    async def _cut_turn_spend(self, session_id: str, *, since: float) -> tuple[float, int]:
        """What the cut turn spent before the restart (TD-5458); 0 when unreadable.

        The session's own meter reads every call either way (JOURNEY1-14);
        this only keeps the sealed turn from saying it cost nothing.
        """
        writer = self._audit_writer
        if writer is None:
            return 0.0, 0
        try:
            return await writer.read_cut_turn_spend(session_id, self.data_dir, since)
        except Exception:
            log.exception(
                "could not read the cut turn's spend",
                extra={"extra_fields": {"session_id": session_id}},
            )
            return 0.0, 0

    async def _seal_cut_review(self, sess: Session, events: Sequence[DaemonEvent]) -> None:
        """End a review the last daemon died during (TD-5158).

        Its ``verify_started`` would otherwise leave the window offering
        Stop for a review nothing runs.
        """
        if not open_review(events):
            return
        await sess.event_log.add(
            VerifyResult(
                session_id=sess.id, verdict="error", summary=REVIEW_CUT_BY_RESTART, cost=0, seq=1
            )
        )
        log.info("sealed cut review", extra={"extra_fields": {"session_id": sess.id}})

    async def _held_message_action(self, msg: SendQueued | RemoveQueued) -> str | None:
        """Send a message a restart left held, or drop any it left (TD-5155).

        Send passes the same liveness check as ``user_message``, and a
        drain hold already refused it before this. An id that is not held
        (sent or removed from another window) is ``queued_not_found``.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        if isinstance(msg, SendQueued):
            runner = self.session_registry.get_runner(msg.session_id)
            if found.state in TERMINAL_STATES or runner is None or not runner.is_running:
                return build_error(
                    "session_not_running",
                    f"This session is {found.state} and can no longer run turns; "
                    "the message was not sent. Start a new session and resend it.",
                    session_id=msg.session_id,
                    in_reply_to=msg.type,
                )
            if (busy := _folder_busy_refusal(found, msg.type)) is not None:
                return busy
            done = await found.send_held(msg.queued_id)
        else:
            done = await found.remove_held(msg.queued_id)
        if not done:
            return build_error(
                "queued_not_found",
                "That queued message is no longer waiting: it was sent or removed.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        log.info(
            "held message sent" if isinstance(msg, SendQueued) else "held message removed",
            extra={"extra_fields": {"session_id": msg.session_id}},
        )
        return None

    async def _load_history(self, msg: LoadHistory, connection: Any) -> str:
        """More of a chat than its first frame had room for (TD-5597)."""
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        # Off the loop, from a copy, as the first frame is made.
        earlier = await asyncio.to_thread(self._session_persist.load_earlier, found.id)
        answer = await asyncio.to_thread(
            history_part,
            found.id,
            list(found.conversation),
            earlier,
            found.event_log.all_events,
            msg.part,
        )
        if answer is None:
            return build_error(
                "history_not_found",
                "This chat changed since it was opened. Open it again to see its older messages.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        peer = self.ws_server.peer_view(connection)
        hosts = service_hosts(self.config.model_dump()) if peer.machine else frozenset()
        return outbound_event(answer, peer, hosts).model_dump_json()

    async def _change_rule(self, msg: EditRule | RemoveRule) -> str | None:
        """Word one of the chat's rules anew, or take it off (TD-5597).

        The ``task_list`` event that follows is the answer, for every window.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        new = msg.new_text if isinstance(msg, EditRule) else None
        if new is not None and not new.strip():
            return build_error(
                "bad_request",
                "A rule needs some text. Remove it if it no longer holds.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        if not change_rule(found, msg.text, new):
            return build_error(
                "rule_not_found",
                "That rule is no longer there: it was changed or removed.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        await log_task_list(found)
        return None

    async def _handle_retry_turn(self, msg: RetryTurn) -> str | None:
        """Run the failed last turn again (TD-5530). ``turn_retried`` is the answer.

        The same refusals as a new message, then the ones of
        :meth:`Session.retry_turn`.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        runner = self.session_registry.get_runner(msg.session_id)
        if found.state in TERMINAL_STATES or runner is None or not runner.is_running:
            return build_error(
                "session_not_running",
                f"This session is {found.state} and can no longer run turns. "
                "Start a new session and send the message there.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        if (gone := await _missing_folder_refusal(found, msg.type)) is not None:
            return gone
        if (busy := _folder_busy_refusal(found, msg.type)) is not None:
            return busy
        if (code := found.retry_turn()) is not None:
            return build_error(
                code, _RETRY_REFUSALS[code], session_id=msg.session_id, in_reply_to=msg.type
            )
        log.info(
            "failed turn runs again",
            extra={"extra_fields": {"session_id": msg.session_id}},
        )
        return None

    async def _submit_line_comments(self, msg: SubmitLineComments) -> str | None:
        """Queue the diff view's comments as one user turn (TD-5132).

        Refused as a whole, never in part, with ``in_reply_to`` on every
        refusal so the window can keep the comments to send again. The
        liveness and save checks are ``user_message``'s; a drain hold
        already refused it before this.
        """
        ids = _comment_ids(msg)
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
                in_reply_to=msg.type,
                comment_ids=ids,
            )

        def not_running() -> str | None:
            runner = self.session_registry.get_runner(msg.session_id)
            if found.state not in TERMINAL_STATES and runner is not None and runner.is_running:
                return None
            return build_error(
                "session_not_running",
                f"This session is {found.state} and can no longer run turns; "
                "the comments were not sent. Start a new session and send them again.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
                comment_ids=ids,
            )

        if (refused := not_running()) is not None:
            return refused
        try:
            # Reads the commented files: off the event loop.
            turn = await asyncio.to_thread(
                build_comments_turn, msg.comments, Path(found.workspace_path), found.policy
            )
        except LineCommentError as e:
            return build_error(
                e.code,
                e.message,
                session_id=msg.session_id,
                in_reply_to=msg.type,
                comment_ids=ids,
            )
        sent = await asyncio.to_thread(sent_now, found.person_zone)
        # The read can take a while on a slow disk: the session may have
        # ended meanwhile, and a message queued then would never be read.
        if (refused := not_running()) is not None:
            return refused
        if (busy := _folder_busy_refusal(found, msg.type, comment_ids=ids)) is not None:
            return busy
        try:
            await found.add_user_message(
                QueuedUserMessage(
                    display=turn.text,
                    provider=turn.text,
                    line_comments=turn.anchors,
                    sent=sent,
                ),
                refuse_unsaved=True,
            )
        except OSError as e:
            reason = e.strerror or type(e).__name__
            log.warning(
                "line comments not saved; refused",
                extra={"extra_fields": {"session_id": msg.session_id, "error": str(e)}},
            )
            return build_error(
                "message_not_saved",
                f"Couldn't save the comments to disk ({reason}), so they were not sent. "
                "Check that TST Desk's data folder is writable, then send them again.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
                comment_ids=ids,
            )
        log.info(
            "line comments enqueued",
            extra={
                "extra_fields": {
                    "session_id": msg.session_id,
                    "comment_count": len(turn.anchors),
                    "content_length": len(turn.text),
                }
            },
        )
        return None

    async def _expire_memory_proposal(self, session: Session, proposal_id: str) -> None:
        """Close a card in the log that cannot be decided any more (TD-5574).

        A newer one took its place, and the log brings its card back at every
        opening. Only one that is there and not closed yet is closed.
        """
        events = session.event_log.all_events
        shown = any(isinstance(e, MemoryProposal) and e.proposal_id == proposal_id for e in events)
        if shown and not any(
            isinstance(e, MemoryProposalDecision) and e.proposal_id == proposal_id for e in events
        ):
            await session.event_log.add(
                MemoryProposalDecision(
                    session_id=session.id, proposal_id=proposal_id, decision="expired", seq=1
                )
            )

    def _distill_when_quiet(self, session_id: str) -> None:
        """Summarize the chat once nothing has happened in it for a while (TD-5581)."""
        if (wait := self._quiet_chats.pop(session_id, None)) is not None:
            wait.cancel()

        def quiet() -> None:
            self._quiet_chats.pop(session_id, None)
            sess = self.session_registry.get(session_id)
            # UPGRADE-02: nothing is distilled into a newer version's folder.
            if sess is None or sess.state in TERMINAL_STATES or read_only() is not None:
                return
            self._tasks.append(
                asyncio.create_task(self._run_distill(sess), name=f"distill {session_id[:8]}")
            )

        loop = asyncio.get_running_loop()
        self._quiet_chats[session_id] = loop.call_later(MEMORY_QUIET_SECONDS, quiet)

    async def _run_distill(self, session: Session) -> None:
        """Park a proposal and emit ``memory_proposal`` when memory changed."""
        done = completed_turn_count(session)
        if session.turn_in_flight or done < 1:
            return
        # LIVE2-08: only a chat with a turn since its last distill, counted
        # from this run's start.
        distilled_before = self._distilled_turns.get(session.id, 0)
        if done <= distilled_before:
            return
        self._distilled_turns[session.id] = done
        native = self._distill_entry(session)
        if native is None:
            log.info(
                "distill skipped; no model to run it on",
                extra={"extra_fields": {"session_id": session.id}},
            )
            return
        config = self.config
        if native != config.active_preset:
            config = config.model_copy(update={"active_preset": native})
        try:
            provider = await self._ensure_provider(config)
            work = distill_if_due(session, provider, config)
            # Stop and Cancel end it at once (audit of 0.5.10, ERR2A-05).
            with session.side_work_open():
                emitted = await call_until_abort(work, session)
        except TurnAborted:
            # Not done: the next completed turn tries these turns again.
            self._distilled_turns[session.id] = distilled_before
            log.info("distill stopped", extra={"extra_fields": {"session_id": session.id}})
            return
        except Exception as exc:
            log.warning(
                "distill skipped; provider failed",
                extra={"extra_fields": {"session_id": session.id, "error": str(exc)}},
            )
            return
        if emitted is None:
            return
        self._pending_memory[session.id] = emitted
        await session.event_log.add(emitted.event)

    def _distill_entry(self, session: Session) -> str | None:
        """The catalog entry whose model distills *session*, or None.

        A chat on TST Desk's own loop is distilled by the entry it is on now
        (TD-5259): its conversation goes to the model server it was already
        going to, so a chat kept on a local model is not sent to a hosted
        one for this, nor the other way round. "Now" is the entry at the
        moment of distilling, not the one most turns ran on: the person's
        latest choice of where this chat goes is the one to respect.

        A chat on the Grok engine has no model of its own here: it keeps
        the TD-5239 rule, the active entry when it names a model, else the
        first that does. A chat whose entry has since been removed (or that
        never named one) is distilled only by a model on this computer
        (TD-5303): nothing says where its conversation went, and it may
        have been kept on a local model, so it is never sent to a hosted
        one for this. With no such model it is skipped.
        """
        if session.engine == "grok":
            # The manager's rule: never a hosted model unless this chat used
            # it. Grok's own model is not an entry here, so only a local one.
            return self.config.local_default()
        entry = self.config.presets.get(session.preset)
        # A hosted entry only when a turn of this chat ran on it this run; one
        # picked since the last turn has not seen the conversation.
        seen = session.preset in self._turn_entries.get(session.id, set())
        if (
            entry is not None
            and entry.has_tiers
            and (seen or self.config.entry_is_local(session.preset))
        ):
            return session.preset
        return self.config.local_default()

    async def _attach_session_runtime(self, sess: Session) -> None:
        """Boundary, tools, persist hooks, and a running loop for *sess*."""
        store = self._session_store

        async def _keep_count(count: int) -> None:
            await store.set_model_calls(sess.id, count)

        sess.router_count_hook = _keep_count
        sess.brain_every_message = lambda: self._brain_every_message(sess.preset)
        # JOURNEY1-14: the chat's earlier spend, for its loop's cost tracker.
        sess.prior_spend_loader = lambda: self._prior_spend(sess.id)
        # LIVE2-08: turns before this run were distilled (or offered) then.
        self._distilled_turns.setdefault(sess.id, completed_turn_count(sess))
        sess.load_global_memory = self.load_global_memory
        # TD-5126: a delegate child's worktree goes here too.
        sess.worktree_folder = (
            worktree_folder(self.config.worktree, self.data_dir)
            if self.config.worktree.enabled
            else None
        )
        sess.event_log.subscribe(self._on_session_event)  # type: ignore[arg-type]
        sess.approval_over = self.phone_alerts.approval_over
        sess.on_side_work = self.awake.look
        self._undo.attach(sess)

        saved_tools = list(sess.loaded_mcp_tools)

        async def _snap() -> None:
            await write_off_loop(
                self._session_persist.save_conversation,
                sess.id,
                list(sess.conversation),
            )
            # TD-5127: tools tool_search loaded outlive a restart, also
            # once compaction has folded away the calls that used them.
            if sess.loaded_mcp_tools != saved_tools:
                names = list(sess.loaded_mcp_tools)
                await write_off_loop(self._session_persist.save_loaded_tools, sess.id, names)
                saved_tools[:] = names

        sess._conversation_hook = _snap

        async def _save_queue(messages: list[QueuedUserMessage]) -> None:
            await write_off_loop(self._session_persist.save_queue, sess.id, queue_rows(messages))

        sess._queue_hook = _save_queue

        async def _keep_run(row: dict[str, Any] | None) -> None:
            await write_off_loop(self._session_persist.save_run, sess.id, row)

        sess.run_hook = _keep_run

        async def _keep_turn(row: dict[str, Any] | None) -> None:
            if row is not None:
                await keep_run(sess)
            await write_off_loop(self._session_persist.save_turn, sess.id, row)

        sess._turn_hook = _keep_turn
        sess.hold = self._drain

        async def _save_asks(row: dict[str, Any] | None) -> None:
            await write_off_loop(self._session_persist.save_asks, sess.id, row)

        sess.asks.save = _save_asks

        async def _keep_jobs(row: dict[str, Any] | None) -> None:
            await write_off_loop(self._session_persist.save_jobs, sess.id, row)

        sess.shell_jobs.keep = _keep_jobs

        async def _save_accepted(message_id: str) -> None:
            await write_off_loop(self._session_persist.append_accepted, sess.id, message_id)

        sess.accepted.save_hook = _save_accepted
        sess._overlay_session = self.desktop_driver.set_overlay_session
        router = sess.router
        if router is None:
            router = TierRouter()
            # The chat's own snapshot: its model may set what a chat starts on (TD-5234).
            starts_with = _session_model_config(sess, self.config).session
            router.set_effort(starts_with.default_effort)
            router.set_ultracode(starts_with.default_ultracode)
        sess.router = router

        # TD-5113: every config load below goes through the trust gate.
        sess.trust_store = self.workspace_trust
        sess.sandbox_defaults = self.config.sandbox
        sess.space_websites = tuple(self.config.closed_space.websites or ())
        await self._follow_project_config(sess)
        error = reload_session_boundary(sess, sess.workspace_path)
        if error is not None:
            log.warning(
                "workspace boundary config invalid; using defaults",
                extra={
                    "extra_fields": {"workspace_path": sess.workspace_path, "error": str(error)}
                },
            )

        policy_error = reload_session_policy(sess, sess.workspace_path, view=sess.config_view)
        if policy_error is not None:
            log.warning(
                "workspace policy config invalid; using defaults",
                extra={
                    "extra_fields": {
                        "workspace_path": sess.workspace_path,
                        "error": str(policy_error),
                    }
                },
            )

        async def get_provider(tier_cfg: TierConfig | None = None) -> ProviderLike:
            cfg = _session_model_config(sess, self.config)
            target = tier_cfg if tier_cfg is not None else cfg.tier("brain")
            return await self._client_for(target)

        bound_search = sess.config.search if sess.config is not None else self.config.search
        bound_lsp = sess.config.lsp if sess.config is not None else self.config.lsp
        tool_registry = create_registry(
            candidate_selection=self.config.judgments.candidate_selection,
            search=bound_search,
            lsp_enabled=bool(bound_lsp.servers),
            accessibility=self.ax_driver is not None,
        )
        tool_dispatcher = ToolDispatcher(tool_registry)
        # TD-5263: not for the run of a job the agent proposed.
        tool_dispatcher.skip_all_fn = lambda: self.skip_all_approvals and not sess.ignores_skip_all
        tool_dispatcher.works_freely_fn = lambda: works_freely(sess, self.config)
        tool_dispatcher.ask_everything_fn = lambda tool: (
            self.config.policy_closed
            or (tool in ("shell", "shell_job") and self.config.closed("shell"))
        )
        tool_dispatcher.autonomy_fn = lambda: sess.autonomy
        tool_dispatcher.on_refused = sess.note_refusal
        sess.on_rest = lambda: self._tell_work(sess)
        sess.persist_dir = self._session_persist.dir_for(sess.id)
        sent_files = SentFiles(self._artifacts, self.config.session)
        # send_file re-checks with the guard that judged its paths (TD-5143).
        sent_files.bind_guard(lambda: tool_dispatcher.path_guard)
        # TD-5254: show_artifact, with the same wall and the live caps.
        shown_artifacts = ShownArtifacts(self._artifacts, lambda: self.config.session)
        shown_artifacts.bind_guard(lambda: tool_dispatcher.path_guard)
        register_builtin_handlers(
            tool_dispatcher,
            # Read per call: a live move (TD-1715) reloads boundary_config.
            shell_allowlist=lambda: sess.boundary_config.boundary.shell_allowlist(),
            desktop_driver=self.desktop_driver,
            browser_driver=self.browser_driver,
            grounding_client=GroundingClient.from_config(self.config.computer_use.grounding),
            sent_files=sent_files,
            shown_artifacts=shown_artifacts,
            session_recall=SessionRecall(self._session_index, self._session_store.records),
            data_dir=self.data_dir,
            ax_driver=self.ax_driver,
            browser_logins=self.browser_logins,
            browser_site_grants=self.browser_site_grants,
            skip_unchanged_frames=self.config.computer_use.skip_unchanged_frames,
        )
        from .tools.plugins import bind_plugin_handlers

        bind_plugin_handlers(tool_registry, tool_dispatcher)
        try:
            await self._mcp.ensure_loaded()
            self._mcp.attach(tool_registry, tool_dispatcher)
        except Exception:
            log.exception("mcp tool attach failed; builtins still registered")

        sink = self._audit_writer
        if sess.engine == "grok":

            async def grok_factory(s: Session) -> None:
                await grok_loop(
                    s,
                    binary=self.config.engine.binary,
                    yolo=self.skip_all_approvals and not s.ignores_skip_all,
                    # TD-5586: read at each question, never as ``yolo``: that is
                    # Grok's own from its start, and "Ask me" could not take it back.
                    skip_all_fn=lambda: (
                        (self.skip_all_approvals and not s.ignores_skip_all)
                        or works_freely(s, self.config)
                    ),
                    cu_command=self.config.computer_use.command,
                    loop=self.config.loop,
                )

            loop_factory = grok_factory
        else:

            async def native_factory(s: Session) -> None:
                await agent_loop(
                    s,
                    router,
                    get_provider,
                    self.config,
                    tool_registry=tool_registry,
                    tool_dispatcher=tool_dispatcher,
                    audit_sink=sink,
                )

            loop_factory = native_factory
        runner = SessionRunner(
            sess,
            loop_factory=loop_factory,
        )
        await runner.start()
        if self._audit_writer is not None:
            self._audit_writer.attach_session(sess)
        await self.session_registry.register_runner(sess.id, runner)
        self.state.active_sessions += 1

    async def _emit_working_context(
        self, sess: Session, source: str, *, unless_logged: bool = False
    ) -> None:
        """Log the wall and slugs this loop is actually using.

        Open and revive both call this so the title bar is not left
        showing a previous life's boundary after a restart. A revive
        (``unless_logged``) skips each one the window's newest of its kind
        already says: logged on every start, they wore an idle chat's
        window down (TD-5201). The window, not the newest ever logged, is
        the test, because a replay is the only way either reaches a window.
        """
        events: list[DaemonEvent] = [boundary_update_event(sess, source)]
        if sess.engine == "grok":
            # Native slugs are not what will answer. Name the Grok model
            # the CLI is configured to use so an empty chat can show it
            # before the first ACP prompt.
            events.append(
                GrokMode(
                    session_id=sess.id,
                    mode="",
                    modes=[],
                    model=grok_configured_model(),
                    seq=1,
                )
            )
        else:
            assert sess.router is not None
            events.append(tier_state_event(sess, _session_model_config(sess, self.config)))
        # TD-5586: a chat with none of these asks, so one that asks says so only
        # when its log still says otherwise (cut between the save and the event).
        said = any(isinstance(e, ChatPermissionsChanged) for e in sess.event_log.all_events)
        if sess.permissions != ASK or said:
            events.append(
                ChatPermissionsChanged(session_id=sess.id, permissions=sess.permissions, seq=1)
            )
        window = sess.event_log.all_events if unless_logged else []
        for event in events:
            if not _window_says(window, event):
                await sess.event_log.add(event)

    async def _start_session(
        self,
        workspace_path: str,
        *,
        preset: str | None = None,
        engine: Literal["native", "grok"] | None = None,
        worktree: bool | None = None,
        permissions: ChatPermissions = ASK,
    ) -> str | None:
        """Create, wire, and start a session in ``workspace_path``.

        Shared by ``open_workspace`` and ``new_session`` (TD-1701): both grow
        a session with the same router/boundary/policy/tool wiring; only the
        path's provenance differs (client-supplied and validated vs anchored
        on an existing live session).  Returns the session's first event
        (``session_state``, running) as the wire reply, mirroring
        ``open_workspace``'s response.

        ``preset`` and ``engine`` name this session only (TD-3812). Omitted,
        the session uses the window's current choice. Neither is written to
        Settings. ``permissions`` is whether it asks before it acts (TD-5586).
        """
        # TD-5239: the entry names the engine unless the caller did. Checked
        # before the session exists, so a refusal leaves nothing behind.
        chosen = self._resolved_preset(self.config.active_preset if preset is None else preset)
        chosen_engine = self.config.preset_engine(chosen) if engine is None else engine
        # A caller's engine wins over the entry's (a scheduled pin, TD-3812),
        # except that TST Desk's own loop cannot run an entry with no model.
        refusal = no_model_refusal(self.config, chosen, chosen_engine)
        if refusal is not None:
            return build_error("engine_mismatch", refusal)
        # TD-5419: a folder outside the machine policy's workspace roots.
        outside = await managed_guard.folder_refusal(self.config.managed, workspace_path)
        if outside is not None:
            return build_error("managed_by_policy", outside)
        if chosen_engine == "grok" and (no_grok := managed_guard.grok_refusal(self.config.managed)):
            return build_error("managed_by_policy", no_grok)
        # Memory templates (TD-2101): plant .tst/memory/ on every session
        # start so an already-opened workspace still gets the files. Never
        # overwrites; config scaffold stays OpenWorkspace-only.
        sess = await self.session_registry.create(workspace_path)
        # TD-5126: in a git repository the session works in its own
        # worktree. ``workspace_path`` stays the folder on the record.
        opened = None
        use_worktree = self.config.worktree.enabled if worktree is None else worktree
        if use_worktree:
            opened = await open_worktree(
                workspace_path,
                sess.id[:8],
                folder=worktree_folder(self.config.worktree, self.data_dir),
                trust=self.workspace_trust,
            )
            if opened.worktree is not None:
                sess.worktree = opened.worktree
                sess.workspace_path = str(opened.worktree.root)
        await asyncio.to_thread(scaffold_workspace_memory, sess.workspace_path)
        await asyncio.to_thread(leave_out_old_log, workspace_path)
        # A scheduled pin names the loop for this session only. The window's
        # active preset and engine stay where Settings left them.
        sess.engine = chosen_engine
        self._bind_session_preset(sess, chosen)
        await self._session_store.upsert(
            sess.id,
            workspace_path,
            sess.state,
            engine=sess.engine,
            preset=sess.preset,
            worktree=sess.worktree.to_record() if sess.worktree is not None else None,
        )
        if permissions == "at_end" and sess.engine == "grok":
            permissions = ASK  # TD-5593: Grok can't go on without the answer
        if permissions != ASK:
            sess.permissions = permissions
            await self._session_store.set_permissions(sess.id, permissions)
        if opened is not None and opened.worktree is not None and opened.worktree.busy:
            # Before the loop starts, so its first wait sees the gate. The
            # checkout runs here too (TD-5187): the reply does not wait.
            self._tasks.append(
                start_setup(
                    sess,
                    opened.setup,
                    float(self.config.worktree.setup_timeout_s),
                    self._worktree_setup_done,
                    self._worktree_files_here,
                )
            )
        self._session_persist.prepare(sess.id)
        await self._attach_session_runtime(sess)
        source = config_source(sess)
        log.info(
            "session opened",
            extra={
                "extra_fields": {
                    "session_id": sess.id,
                    "workspace_path": workspace_path,
                }
            },
        )
        await self._emit_working_context(sess, source)
        # Not once its checkout has failed already: the chat says that then (TD-5187).
        if (
            opened is not None
            and sess.worktree is opened.worktree
            and (opened.worktree is not None or opened.note)
        ):
            await sess.event_log.add(state_event(sess, opened.note))

        await self.hub.push_rows(exclude=_ANSWERING.get())  # the other windows' lists (TD-5568)
        # Return the session_state event (seq=1, "running")
        events = sess.event_log.events_from(1)
        if events:
            return events[0].model_dump_json()
        return None

    def _resolved_preset(self, name: str) -> str:
        """A catalog name, or the live default when *name* is gone."""
        if name in self.config.presets:
            return name
        return self.config.active_preset

    def _brain_every_message(self, name: str) -> bool:
        entry = self.config.presets.get(name)
        return bool(entry is not None and entry.brain_every_message)

    def _bind_session_preset(self, sess: Session, name: str) -> str:
        """Point *sess* at a catalog snapshot. Does not write Settings.

        The new snapshot also carries the live ``shell.read_only`` list, so
        a running loop rebinds its wall to it (TD-5160): the classifier
        must not auto-run from a list the user has since shrunk.
        """
        chosen = self._resolved_preset(name)
        sess.preset = chosen
        # TD-5234: the entry's own context settings ride on the snapshot.
        sess.config = effective_config(self.config, chosen)
        # /compact between turns uses the new preset's worker too.
        if sess.compaction_summarizer is not None:
            sess.compaction_summarizer.rebind(sess.config.compaction, sess.config.tier("worker"))
        if sess.on_config_reloaded is not None:
            sess.on_config_reloaded()
        return chosen

    async def _handle_trust_workspace_config(self, msg: TrustWorkspaceConfig) -> str | None:
        """Trust or decline a workspace's loosening config (TD-5113).

        The decision covers the hash the card showed. Every live session on
        that workspace re-reads its config and re-announces its wall, which
        is the ack.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        workspace = found.workspace_path
        try:
            view = await asyncio.to_thread(read_view, workspace, self.workspace_trust)
        except ConfigError as e:
            return build_error("bad_request", str(e), session_id=found.id)
        if view.sha256 is None or not view.loosened:
            return build_error(
                "nothing_to_trust",
                "This workspace's config loosens nothing, so there is nothing to trust.",
                session_id=found.id,
            )
        if view.sha256 != msg.sha256:
            # The card no longer describes the file: show what is there now.
            await apply_workspace_config(found)
            return build_error(
                "workspace_config_changed",
                f"{view.path} changed since it was shown. Review it again.",
                session_id=found.id,
            )
        decision: Literal["trusted", "declined"] = "trusted" if msg.trust else "declined"
        self.workspace_trust.record(workspace, view.sha256, decision)
        # TD-5126: a worktree's config is the project's file or a checkout
        # of it. The decision covers these bytes wherever they sit, so the
        # next session, in the folder or a new worktree, does not ask again.
        twins = await asyncio.to_thread(
            same_config_folders,
            found.project_path,
            workspace,
            view.sha256,
            self._stored_worktrees(),
        )
        for folder in twins:
            self.workspace_trust.record(folder, view.sha256, decision)
        # One-touch workspace trust: trusting the config also trusts the folder.
        if decision == "trusted":
            await asyncio.to_thread(self.folder_trust.decide, found.workspace_path, True)
        log.info(
            "workspace config trust decided",
            extra={
                "extra_fields": {
                    "workspace_path": workspace,
                    "decision": decision,
                    "also": len(twins),
                }
            },
        )
        await self._reapply_workspace_configs(workspace, *twins)
        if decision == "trusted":
            await self._reannounce_folder(self.folder_trust.project_of(found.workspace_path))
            await self._run_held_setup(found)
        return None

    async def _reapply_workspace_configs(self, *workspaces: str) -> None:
        """:meth:`_reapply_workspace_config` once per distinct folder."""
        done: list[str] = []
        for workspace in workspaces:
            if not any(same_workspace(workspace, d) for d in done):
                done.append(workspace)
                await self._reapply_workspace_config(workspace)

    async def _reapply_workspace_config(self, workspace: str) -> None:
        """Every live session on *workspace* re-reads its config and re-announces its wall."""
        for sess in await self.session_registry.list_sessions():
            if sess.trust_store is None or sess.state in TERMINAL_STATES:
                continue
            if same_workspace(sess.workspace_path, workspace):
                await apply_workspace_config(sess)

    async def _handle_set_session_preset(self, msg: SetSessionPreset) -> str:
        """Retarget one session at a catalog preset (TD-1721)."""
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        if found.router is None:
            return build_error(
                "session_not_live",
                f"Session {msg.session_id!r} has no live agent loop "
                "(restored after restart); its preset cannot be changed",
            )
        if found.turn_in_flight:
            return build_error(
                "session_busy",
                "Cannot change preset while a turn is running",
                session_id=found.id,
            )
        if msg.name not in self.config.presets:
            return build_error(
                "unknown_preset",
                f"Unknown preset {msg.name!r}; declared: {', '.join(sorted(self.config.presets))}",
            )
        # TD-5239: a chat keeps the engine it started on.
        refusal = engine_refusal(self.config, msg.name, found.engine)
        if refusal is not None:
            return build_error("engine_mismatch", refusal, session_id=found.id)
        await self._apply_session_preset(found, msg.name)
        return await self._changed_list()

    async def _apply_session_preset(self, found: Session, name: str) -> None:
        """Point a live, idle-or-between-turns chat at entry *name* and say so.

        The one path a chat's model changes by: ``set_session_preset``,
        ``switch_preset``, and a pending switch when its turn completes.
        """
        assert found.router is not None
        self._bind_session_preset(found, name)
        # TD-5234: one click sets everything the model defines. An effort or
        # Ultracode default the entry itself names applies to this chat now;
        # one it leaves to the global setting does not touch the chat's own.
        chosen = preset_overrides(self.config, found.preset)
        starts_with = chosen.session if chosen is not None else None
        if starts_with is not None:
            if starts_with.default_effort is not None:
                found.router.set_effort(starts_with.default_effort)
            if starts_with.default_ultracode is not None:
                found.router.set_ultracode(starts_with.default_ultracode)
        await self._session_store.set_preset(found.id, found.preset)
        await found.event_log.add(
            tier_state_event(found, _session_model_config(found, self.config))
        )
        log.info(
            "session preset set",
            extra={"extra_fields": {"session_id": found.id, "preset": found.preset}},
        )

    async def _handle_switch_preset(self, msg: SwitchPreset) -> str:
        """This chat, the model new chats use, or both, in one step (TD-5235)."""
        if msg.session_id is None and not msg.make_default:
            return build_error(
                "bad_request", "Nothing to switch: name a session, make_default, or both"
            )
        if msg.name not in self.config.presets:
            return build_error(
                "unknown_preset",
                f"Unknown preset {msg.name!r}; declared: {', '.join(sorted(self.config.presets))}",
            )
        found: Session | None = None
        if msg.session_id is not None:
            found = self.session_registry.get(msg.session_id)
            if found is None:
                return build_error(
                    "session_not_found",
                    f"Session {msg.session_id!r} not found",
                    session_id=msg.session_id,
                )
            # A chat with no loop never runs, so no engine can clash with it.
            if found.router is not None:
                refusal = engine_refusal(self.config, msg.name, found.engine)
                if refusal is not None:
                    return build_error("engine_mismatch", refusal, session_id=found.id)
        # Everything is checked. The default goes first: it is the one step
        # that can still fail (a config that will not save), and then the
        # chat has not been touched either.
        if msg.make_default and msg.name != self.config.active_preset:
            try:
                self._write_config(lambda: save_active_preset(msg.name, self.config_path))
            except ConfigError as e:
                return build_error("bad_request", str(e))
            self.config = self.config.model_copy(update={"active_preset": msg.name})
            self._slug_snapshot = _snapshot_slugs(self.config)
            log.info("active preset changed", extra={"extra_fields": {"preset": msg.name}})
        if found is not None:
            await self._switch_chat(found, msg.name)
        if msg.make_default:
            await self._tell_other_windows_the_catalog()
            return (await self._setup_state_event()).model_dump_json()
        return await self._changed_list()

    async def _switch_chat(self, found: Session, name: str) -> None:
        """Switch one chat now, hold the switch for its turn's end, or record it."""
        if found.router is None:
            # Restored with no conversation: there is no loop to rebind.
            found.preset = name
            await self._session_store.set_preset(found.id, name)
            return
        if found.turn_in_flight and not found.server_wait.waiting:
            # Back to its own model cancels a switch that was waiting.
            found.pending_preset = None if name == found.preset else name
            await found.event_log.add(
                tier_state_event(found, _session_model_config(found, self.config))
            )
            log.info(
                "session preset pending",
                extra={"extra_fields": {"session_id": found.id, "preset": name}},
            )
            return
        found.pending_preset = None
        if name != found.preset:
            await self._apply_session_preset(found, name)
            # A turn that waits for its server goes on with the new model.
            found.try_server_now()

    async def _apply_pending_preset(self, session_id: str) -> None:
        """A turn completed: bind the switch that was waiting for it (TD-5235).

        The event log awaits its subscribers before the loop takes the next
        message, so the next turn, a queued one included, runs on the new
        entry. An entry removed meanwhile, or one whose engine no longer
        suits, is dropped, and the chip is told nothing is waiting.
        """
        found = self.session_registry.get(session_id)
        if found is None or found.pending_preset is None or found.router is None:
            return
        name, found.pending_preset = found.pending_preset, None
        gone = name not in self.config.presets
        if gone or engine_refusal(self.config, name, found.engine) is not None:
            log.info(
                "pending session preset dropped",
                extra={"extra_fields": {"session_id": found.id, "preset": name, "gone": gone}},
            )
            await found.event_log.add(
                tier_state_event(found, _session_model_config(found, self.config))
            )
            return
        await self._apply_session_preset(found, name)

    async def _handle_set_effort(self, msg: SetEffort) -> str | None:
        """Pick the session's reasoning effort and ack with ``tier_state``.

        Allowed mid-turn: the next request carries it, and the chip follows.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        if found.router is None:
            return build_error(
                "session_not_live",
                f"Session {msg.session_id!r} has no live agent loop "
                "(restored after restart); its effort cannot be changed",
            )
        found.router.set_effort(msg.effort)
        # Only an older client's "ultracode" level sets this (TD-5195);
        # every other set_effort leaves the switch where it was.
        if msg.ultracode is not None:
            found.router.set_ultracode(msg.ultracode)
        await found.event_log.add(
            tier_state_event(found, _session_model_config(found, self.config))
        )
        log.info(
            "effort set",
            extra={"extra_fields": {"session_id": found.id, "effort": msg.effort}},
        )
        return None

    async def _handle_set_ultracode(self, msg: SetUltracode) -> str | None:
        """Turn the session's Ultracode switch on or off and ack with ``tier_state`` (TD-5195).

        Allowed mid-turn: the turn's note follows from the next turn, while
        the ``workflow`` handler reads the switch on each call.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        if found.router is None:
            return build_error(
                "session_not_live",
                f"Session {msg.session_id!r} has no live agent loop "
                "(restored after restart); Ultracode cannot change",
            )
        found.router.set_ultracode(msg.on)
        await found.event_log.add(
            tier_state_event(found, _session_model_config(found, self.config))
        )
        log.info("ultracode set", extra={"extra_fields": {"session_id": found.id, "on": msg.on}})
        return None

    async def _handle_set_fast(self, msg: SetFast) -> str | None:
        """Turn the model's Fast mode on or off and ack with ``tier_state`` (TD-5176).

        A local model's switch moves hardware and may say no (another service
        on the machine is busy): the toggle stays where it was and the note
        says why. An API model's Fast is its request fields: nothing to call.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        if found.router is None:
            return build_error(
                "session_not_live",
                f"Session {msg.session_id!r} has no live agent loop; Fast cannot change",
            )
        config = _session_model_config(found, self.config)
        preset = config.presets.get(config.active_preset)
        cfg = preset.fast if preset is not None else None
        if cfg is None:
            return build_error("fast_unavailable", "This model has no Fast mode.")
        note = ""
        if cfg.hook_url is not None:
            try:
                await fast_switch.switch(cfg, msg.on)
            except fast_switch.FastSwitchError as exc:
                found.fast_note = str(exc)
                await found.event_log.add(tier_state_event(found, config))
                log.info(
                    "fast refused",
                    extra={"extra_fields": {"session_id": found.id, "error": str(exc)}},
                )
                return None
            note = (cfg.note or "Switching to fast") if msg.on else "Fast is off"
        found.router.set_fast(msg.on, cfg.extra_body)
        found.fast_note = note
        await found.event_log.add(tier_state_event(found, config))
        log.info("fast set", extra={"extra_fields": {"session_id": found.id, "on": msg.on}})
        return None

    async def _sync_fast(self, found: Session) -> None:
        """Turn the toggle off when the switch has already ended Fast."""
        config = _session_model_config(found, self.config)
        preset = config.presets.get(config.active_preset)
        cfg = preset.fast if preset is not None else None
        if cfg is None or cfg.hook_url is None or found.router is None or not found.router.fast:
            return
        state = await fast_switch.is_on(cfg)
        if state is None or state[0]:
            return
        found.router.set_fast(False)
        last = state[1]
        # The switch's last change reads "01:46:57 off: idle 20 min": keep the reason.
        why = last.rsplit(": ", 1)[-1].strip() if ": " in last else ""
        found.fast_note = f"Fast ended ({why})" if why else "Fast ended"
        await found.event_log.add(tier_state_event(found, config))

    async def _new_chat_permissions(self, project: str, connection: Any) -> ChatPermissions:
        """What a new chat starts with: the project's last choice (TD-5586).

        For a window or a phone's, whose person sees the choice under the
        message box. ``tst run`` and scripts say what they allow themselves,
        and a connection that may not send ``set_permissions`` does not get
        by a new chat what it may not ask for.
        """
        if connection is None or not self.ws_server.peer_view(connection).viewer:
            return ASK
        chosen = await asyncio.to_thread(last_choice, self.data_dir, project)
        if chosen == "free" and not may_work_freely(self.config):
            return ASK
        asked = SetPermissions(session_id="", permissions=chosen)
        return chosen if self.hub.may_send(asked, connection) else ASK

    async def _handle_set_permissions(self, msg: SetPermissions, connection: Any) -> str | None:
        """Set whether one chat asks before it acts; acked with ``chat_permissions`` (TD-5586).

        Saved before it is told: a crash between the two is mended when the
        chat is opened again (:meth:`_emit_working_context`).
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        refused = permissions_refusal(found, msg.permissions, self.config)
        if refused is not None:
            return refused
        found.permissions = msg.permissions
        # From here on what stands now, not what was asked: another window may
        # choose while this one's is being saved.
        await self._session_store.set_permissions(found.id, found.permissions)
        await write_off_loop(keep_last_choice, self.data_dir, found.project_path, found.permissions)
        if works_freely(found, self.config):
            found.resolve_skippable_approvals(self._approver(connection))
            await self._note_phone_change(
                APPROVAL_SWITCHES, "set a chat to work freely: it no longer asks before it acts."
            )
        await found.event_log.add(
            ChatPermissionsChanged(session_id=found.id, permissions=found.permissions, seq=1)
        )
        return None

    async def _handle_answer_held_asks(self, msg: AnswerHeldAsks, by: Approver) -> str | None:
        """The person's one answer to what a chat held for the end (TD-5593)."""
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        runner = self.session_registry.get_runner(msg.session_id)
        if found.state in TERMINAL_STATES or runner is None or not runner.is_running:
            return build_error(
                "session_not_running",
                f"This session is {found.state} and can no longer run turns; "
                "nothing was allowed. Start a new session and ask there.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        if (gone := await _missing_folder_refusal(found, msg.type)) is not None:
            return gone
        if (busy := _folder_busy_refusal(found, msg.type)) is not None:
            return busy
        answered = found.asks.answer(msg, by)
        if isinstance(answered, str):
            return answered
        try:
            await deliver(found, *answered, by)
        except OSError as e:
            return build_error(
                "message_not_saved",
                f"Couldn't save your answer to disk ({e.strerror or type(e).__name__}), so nothing "
                "was allowed. Check that TST Desk's data folder is writable, then answer again.",
                session_id=msg.session_id,
                in_reply_to=msg.type,
            )
        return None

    async def _handle_set_plan(self, msg: SetPlan) -> str | None:
        """Turn plan mode on or off and ack with ``tier_state`` (TD-4603).

        Since TD-5123 plan mode is also read-only: the classifier refuses
        every call that could change something until it is off again.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        if found.router is None:
            return build_error(
                "session_not_live",
                f"Session {msg.session_id!r} has no live agent loop "
                "(restored after restart); plan mode cannot be changed",
            )
        found.router.set_plan(msg.on)
        await found.event_log.add(
            tier_state_event(found, _session_model_config(found, self.config))
        )
        log.info(
            "plan mode set",
            extra={
                "extra_fields": {
                    "session_id": found.id,
                    "on": msg.on,
                }
            },
        )
        return None

    async def _handle_set_remote_attach(self, msg: SetRemoteAttach) -> str:
        """The Settings toggle; the other windows and the phones show it too."""
        refused = await self._switch_remote_attach(msg)
        if refused is not None:
            return refused
        await self._tell_other_windows_the_catalog()
        return (await self._setup_state_event()).model_dump_json()

    async def _switch_remote_attach(self, msg: SetRemoteAttach) -> str | None:
        """Persist the switch and rebind the extra listener only. An error frame when refused."""
        # TD-5419: checked here, not only at dispatch: pairing turns remote
        # attach on through this handler (review round 2).
        if msg.enabled and managed_guard.remote_off(self.config):
            return build_error(
                "managed_by_policy",
                managed_guard.note(self.config.managed) + " Remote attach stays off.",
                in_reply_to="set_remote_attach",
            )
        if msg.enabled and self.config.closed("remote"):
            closed = [e for e in self.config.fail_closed if e.startswith("Remote attach")]
            return build_error(
                "closed_by_newer_data",
                closed[0] if closed else "Remote attach is off for data a newer version wrote.",
                in_reply_to="set_remote_attach",
            )
        if msg.enabled:
            spec = managed_guard.pinned_bind(self.config) or bind_spec_when_enabled(
                self.remote_attach_last_bind, self.config.remote.bind
            )
            self.remote_attach_last_bind = spec
            self.config.remote.bind = spec
            try:
                await self.ws_server.apply_bind(spec)
                self._remember_remote_port()
            except (ValueError, OSError):
                # Flag stays on; the address appears once a Tailscale iface exists.
                log.warning(
                    "remote attach enabled but extra bind failed",
                    extra={"extra_fields": {"bind": spec}},
                )
        else:
            if self.config.remote.bind.strip():
                self.remote_attach_last_bind = self.config.remote.bind.strip()
            elif self.ws_server.extra_host:
                self.remote_attach_last_bind = self.ws_server.extra_host
            self.config.remote.bind = ""
            await self.ws_server.apply_bind("")
        self.remote_attach_enabled = msg.enabled
        save_remote_attach(self.data_dir, msg.enabled, self.remote_attach_last_bind)
        return None

    async def _handle_rotate_remote_token(self) -> str:
        """New phone token from Settings (TD-5005); answers with setup_state."""
        await self.ws_server.rotate_remote_token()
        return (await self._setup_state_event()).model_dump_json()

    async def _handle_pairing_verb(
        self, msg: StartPairing | CancelPairing | RemoveRemoteDevice, connection: Any
    ) -> str | None:
        """The TD-5014 verbs. The computer itself, except a phone forgetting itself.

        A device with full trust may cancel a code and remove devices as the
        computer does (TD-5441), but never mint a pairing code: that would
        hand out a new device's access.
        """
        as_window = self.hub.holds_full_trust(connection) and not isinstance(msg, StartPairing)
        if self.ws_server.peer_is_remote(connection) and not as_window:
            own = self.ws_server.device_of(connection)
            if isinstance(msg, RemoveRemoteDevice) and own is not None and msg.device_id == own:
                await self._remove_remote_device(own, connection)
                return None
            return build_error(
                "loopback_only", "Only the computer itself can pair or remove devices."
            )
        if isinstance(msg, StartPairing):
            return await self._handle_start_pairing()
        if isinstance(msg, RemoveRemoteDevice):
            if msg.remove_added:
                refused = await self._remove_servers_added_by(msg.device_id)
                if refused is not None:
                    return refused
            await self._remove_remote_device(msg.device_id, connection)
            return None
        self.pairing.cancel()
        return (await self._setup_state_event()).model_dump_json()

    async def _remove_remote_device(self, device_id: str, connection: Any) -> None:
        """Forget a device: reply on *connection*, then close the device's sockets.

        The reply goes first so a phone forgetting itself still hears it,
        and so it comes before the presence broadcast those closes send.
        A failed write still closes them: the person asked for it to go.
        """
        try:
            self.remote_devices.remove(device_id)
        except OSError as e:
            reply = build_error(
                "remove_failed", f"Couldn't update the paired devices file: {e.strerror or e}"
            )
        else:
            reply = (await self._setup_state_event()).model_dump_json()
        # Through the reply chokepoint: a remote peer removing itself must
        # not get this computer's device list and address (TD-5015).
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await connection.send(
                await self._scrub_reply(self.hub.finish(reply, connection), connection)
            )
        await self.ws_server.close_device(device_id)

    # ── phone permissions (TD-5279) ───────────────────────────────────

    async def _handle_set_phone_permission(self, msg: SetPhonePermission, connection: Any) -> str:
        """Switch what a paired phone may change. The peer policy let only loopback in.

        Checked again here: it hands out access, so no remote peer sends it,
        a device with full trust included (TD-5441).
        """
        peer = self.ws_server.peer_view(connection)
        if self.ws_server.peer_is_remote(connection) or peer.machine:
            return build_error(
                "loopback_only", "Only the computer itself can do that.", in_reply_to=msg.type
            )
        try:
            self.phone_store.set(msg.capability, msg.enabled, msg.expires_in_seconds)
        except ValueError as e:
            return build_error("bad_request", str(e), in_reply_to=msg.type)
        except OSError as e:
            return build_error(
                "phone_permission_failed",
                f"Couldn't save the phone permissions file: {e.strerror or e}",
                in_reply_to=msg.type,
            )
        log.info(
            "phone permission set",
            extra={
                "extra_fields": {
                    "capability": msg.capability,
                    "enabled": msg.enabled,
                    "expires_in_seconds": msg.expires_in_seconds,
                }
            },
        )
        self._arm_phone_permission_expiry()
        # A phone's pages follow the switch, and so do this computer's other windows.
        await self._tell_other_windows_the_catalog()
        return (await self._setup_state_event()).model_dump_json()

    def _arm_phone_permission_expiry(self) -> None:
        """Tell every window when the soonest timed grant runs out.

        The policy reads the clock on every message, so a grant stops
        working at its expiry with or without this; this only keeps what
        the windows show true.
        """
        if self._phone_expiry_task is not None:
            self._phone_expiry_task.cancel()
            self._phone_expiry_task = None
        until = self.phone_store.next_expiry()
        if until is None:
            return
        before = self.phone_store.states()

        async def _wait() -> None:
            # A task copies the context it was made in: without this the
            # window that granted would be left out as "already answered".
            _ANSWERING.set(None)
            await asyncio.sleep(max(0.0, (until - utc_now()).total_seconds()) + 0.5)
            self._phone_expiry_task = None
            await self._tell_phone_permissions_lapsed(before)
            await self._tell_other_windows_the_catalog()
            self._arm_phone_permission_expiry()

        self._phone_expiry_task = asyncio.create_task(_wait(), name="phone-permission-expiry")
        self._tasks.append(self._phone_expiry_task)

    async def _tell_phone_permissions_lapsed(self, before: dict[str, PhonePermissionState]) -> None:
        """TD-5302: each timed grant that was on and is off now, to the computer's windows.

        Only a lapse: a grant switched off by hand re-arms the timer first,
        so it is never in *before* when this runs.
        """
        live = self.phone_store.live()
        for capability, state in before.items():
            if not state.enabled or state.expires_at is None or capability in live:
                continue
            label = PHONE_LABELS.get(capability, capability)
            log.info(
                "phone permission expired",
                extra={"extra_fields": {"capability": capability, "expired_at": state.expires_at}},
            )
            event = PhonePermissionLapsed(
                capability=capability, label=label, expired_at=state.expires_at
            )
            await self.ws_server.broadcast(
                scrub_wire_json(event.model_dump_json()), loopback_only=True
            )

    def _servers_added_by(self, device_id: str) -> list[str]:
        """The MCP servers a device added or changed that are still listed."""
        return [
            sid
            for sid in self.phone_store.servers_from(device_id)
            if sid in self.config.mcp.servers
        ]

    def _phone_actor(self) -> tuple[str, str] | None:
        """``(device id, name)`` when the message being answered came from a paired phone."""
        connection: Any = _ANSWERING.get()
        if connection is None or not self.ws_server.peer_view(connection).phone:
            return None
        device_id = self.ws_server.device_of(connection)
        if device_id is None:
            return None
        for device in self.remote_devices.summaries():
            if device.id == device_id:
                return device_id, device.name
        return device_id, "A paired phone"

    async def _note_phone_change(
        self, capability: str, summary: str, *, server_id: str | None = None
    ) -> None:
        """A phone used a grant: record where it came from and tell the computer.

        Nothing happens for a change made at the computer. The audit
        database keys every record to a session and this belongs to none,
        so the trail is the daemon log, with the device named.
        """
        actor = self._phone_actor()
        if actor is None:
            return
        device_id, device_name = actor
        if server_id is not None:
            self.phone_store.record_origin(server_id, device_id, device_name)
        log.warning(
            "phone used a phone permission",
            extra={
                "extra_fields": {
                    "capability": capability,
                    "device_id": device_id,
                    "device_name": device_name,
                    "summary": summary,
                }
            },
        )
        event = PhoneChange(device_name=device_name, capability=capability, summary=summary)
        await self.ws_server.broadcast(scrub_wire_json(event.model_dump_json()), loopback_only=True)
        # The computer's open Settings page shows the change without a reopen.
        await self._tell_other_windows_the_catalog()

    async def _remove_servers_added_by(self, device_id: str) -> str | None:
        """The unpair review's "also remove these". An error frame when a removal fails."""
        for server_id in self._servers_added_by(device_id):
            removed = self.config.mcp.servers.get(server_id)
            try:
                delete_mcp_server_entry(server_id, self.config_path)
            except ConfigError as e:
                return build_error("bad_request", str(e), in_reply_to="remove_remote_device")
            if removed is not None:
                await forget_server_secrets(server_id, removed)
                self._invalidate_stored_probe()
            self.phone_store.forget_origin(server_id)
            log.info(
                "mcp server removed with its phone",
                extra={"extra_fields": {"server_id": server_id, "device_id": device_id}},
            )
        try:
            self._reload_user_config(reconnect_mcp=False)
        except ConfigError as e:
            return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
        await self._mcp.reload(self.config.mcp)
        return None

    async def _handle_start_pairing(self) -> str:
        """Mint a code; turn remote attach on first, as the toggle would.

        If turning it on still binds no Tailscale address, it goes back
        off: a refused pairing leaves the switch as the person had it.
        """
        if not self.remote_devices.available:
            self.remote_devices.load()
        if not self.remote_devices.available:
            return build_error("pairing_unavailable", PAIRING_FILE_UNAVAILABLE_MESSAGE)
        if self.remote_devices.is_full:
            return build_error(
                "pairing_limit",
                f"This computer already has {MAX_DEVICES} paired devices. "
                "Remove one before pairing another.",
            )
        turned_on = False
        if self.ws_server.extra_host is None:
            turned_on = not self.remote_attach_enabled
            refused = await self._switch_remote_attach(SetRemoteAttach(enabled=True))
            # TD-5419: a policy that keeps remote attach off is the reason,
            # not Tailscale (review round 3).
            why = json.loads(refused) if refused is not None else {}
            if why.get("code") == "managed_by_policy":
                return build_error("managed_by_policy", why.get("message", ""))
        host = self.ws_server.extra_host
        if host is None or is_loopback_host(host):
            if turned_on:
                await self._switch_remote_attach(SetRemoteAttach(enabled=False))
            return build_error(
                "pairing_unavailable",
                "Tailscale isn't running on this computer, so a phone can't reach it.",
            )
        if turned_on:  # the computer's other windows show the switch (TD-5568)
            await self._tell_windows_the_setup(exclude=_ANSWERING.get(), phones=False)
        code, expires_at = self.pairing.start()
        log.info("pairing started", extra={"extra_fields": {"host": host}})
        return pairing_code_event(code, expires_at, host, self.ws_server.port).model_dump_json()

    async def _on_device_paired(self, device: RemoteDeviceSummary) -> None:
        """Tell the computer's own windows (not other phones) a phone paired."""
        payload = scrub_wire_json(PairingCompleted(device=device).model_dump_json())
        await self.ws_server.broadcast(payload, loopback_only=True)

    async def _on_device_presence(self, _device_id: str) -> None:
        """A paired phone connected or dropped: refresh the computer's list.

        Loopback windows only, so Settings shows connected and last seen
        live; a phone has no business with the list.
        """
        state = await self._setup_state_event()
        await self.ws_server.broadcast(scrub_wire_json(state.model_dump_json()), loopback_only=True)

    async def _tell_read_aloud(self, state: ReadAloudInfo) -> None:
        """How the read-aloud download stands, to every window and phone (TD-5509)."""
        await self.ws_server.broadcast(ReadAloudState(read_aloud=state).model_dump_json())

    async def _tell_other_windows_the_catalog(self) -> None:
        """A model was added, changed, removed or made the default (TD-5236).

        ``setup_state`` is otherwise only the reply to whoever asked, so a
        second window kept showing the old list and the old default until
        it reopened Settings. A paired phone shows the same picker, so it
        is told too (TD-5242), with what a remote peer's ``setup_state``
        always leaves out left out. Not the connection being answered: its
        reply already says it. A pinned folder, coworker mode and remote
        attach are told the same way (TD-5568).
        """
        await self._tell_windows_the_setup(exclude=_ANSWERING.get())

    async def _share_the_setup(self, reply: str) -> str:
        """The answer to a change of a setting is news to every other window (TD-5574).

        About 25 switches told only the window that turned them. Asked here, where
        every answer passes, so a new switch cannot forget it.
        """
        if self._newest_setup is None or self._newest_setup[1] == _SETUP_TOLD.get():
            return reply
        await self._send_the_setup(self._newest_setup_frame(), exclude=_ANSWERING.get())
        # What came meanwhile is in the answer too: it is the last word this window gets.
        return self._newest_setup[1].model_dump_json()

    async def _tell_windows_the_setup(self, *, exclude: object | None, phones: bool = True) -> None:
        """Send ``setup_state`` to every window and, with *phones*, phone but *exclude*."""
        event = await self._setup_state_event()
        _SETUP_TOLD.set(event)
        await self._send_the_setup(
            scrub_wire_json(event.model_dump_json()), exclude=exclude, phones=phones
        )

    async def _send_the_setup(
        self, state: str, *, exclude: object | None, phones: bool = True
    ) -> None:
        await self.ws_server.broadcast(
            state,
            loopback_only=True,
            exclude=exclude,
            remote_payload=scrub_setup_state(state) if phones else None,
        )

    def _remember_remote_port(self) -> None:
        """Save the bound port so the next start reuses it (TD-5005).

        A random port replaces a remembered one only when this start tried
        the remembered one and found it busy. One it never tried is still
        the port every paired phone dials.
        """
        if self.ws_server.extra_host is None:
            return
        if not self.ws_server.preferred_port and load_remote_port(self.data_dir):
            return
        save_remote_port(self.data_dir, self.ws_server.port)

    async def _send_trimmed(
        self, connection: Any, peer: PeerView, session: Session, wanted: int, earliest: int
    ) -> None:
        """Tell a window that the log now begins at *earliest*, after the *wanted* event."""
        await self.ws_server.push(
            connection,
            LogTrimmed(
                session_id=session.id, requested_from_seq=wanted, earliest_seq=earliest
            ).model_dump_json(),
        )
        # TD-5201: and, for a window, what the saved conversation still
        # has of it. Built off the loop from copies: a long conversation
        # takes a while to walk and redact.
        if peer.history:
            window = session.event_log.all_events
            history = await asyncio.to_thread(
                restorable_history, session.id, list(session.conversation), window
            )
            # TD-5574: with the messages it no longer has.
            earlier = await asyncio.to_thread(self._session_persist.load_earlier, session.id)
            history = await asyncio.to_thread(with_earlier, history, earlier, window)
            history = await asyncio.to_thread(
                offered, history, list(session.conversation), earlier, window
            )
            hosts = service_hosts(self.config.model_dump()) if peer.machine else frozenset()
            await self.ws_server.push(
                connection, outbound_event(history, peer, hosts).model_dump_json()
            )

    async def _handle_attach(self, msg: Attach, session: Session, connection: Any) -> str | None:
        """Handle an attach: replay events from from_seq, then stream live."""
        session_id = session.id
        conn_key = (id(connection), session_id)

        # TD-5523: somebody opened the chat, so how its last turn ended is
        # seen. Opening replays from the first event; a client that picks up
        # after a broken connection asks for the rest only, and opened nothing.
        if msg.from_seq == 1:
            await self._mark(session_id, None)

        # A second attach on the same connection supersedes the first — the
        # resume path re-attaches unconditionally (TD-1716), so this is a
        # routine event, not an anomaly.  Cancel the old streamer before the
        # replay so two of them never interleave frames on one socket.
        superseded = self._streaming_tasks.pop(conn_key, None)
        if superseded is not None and not superseded.done():
            superseded.cancel()

        # TD-5155: held messages whose list the log window trimmed away
        # are logged again, so this replay shows them.
        await keep_held_visible(session)
        # TD-5122: so is the task list, which the Plan pane shows.
        await keep_task_list_visible(session)
        # TD-5124: and the session's goal.
        await keep_goal_visible(session)
        # TD-5123: and the pinned plan, which it shows too.
        await keep_pinned_plan_visible(session)
        # TD-5586: and that it works freely.
        await keep_permissions_visible(session)
        # TD-5593: and what waits for the person's answer.
        if not session.turn_in_flight:
            await session.asks.tell()
        # TD-5169: another computer gets the events without service hosts.
        peer = self.ws_server.peer_view(connection)
        hosts = service_hosts(self.config.model_dump()) if peer.machine else frozenset()
        # Replay from from_seq. A rotated prefix is a typed notice, then
        # the same gap/dup rules over whatever is still in the window.
        earliest = session.event_log.earliest_seq
        if msg.from_seq < earliest:
            await self._send_trimmed(connection, peer, session, msg.from_seq, earliest)
        replay_from = max(msg.from_seq, earliest)
        replayed = replay_from - 1
        # TD-5568: what the live stream goes on from is the last event sent
        # here, not the last one there is when it starts: the log goes on
        # while the replay is sent, and what came meanwhile reached no window.
        # A client that asks past the end gets what comes from now on.
        # What is not saved yet comes with the live stream (TD-5574).
        shown_seq = session.event_log.shown_seq
        followed = min(replayed, shown_seq)
        events = [e for e in session.event_log.events_from(replay_from) if e.seq <= shown_seq]
        if peer.replay_events:
            known = self._sent_seq.get(conn_key)
            shown = [outbound_event(event, peer, hosts) for event in events]
            for part, last in replay_parts(session_id, shown, known):
                await self.ws_server.push(connection, part)
                replayed = followed = self._sent_seq[conn_key] = last
                await asyncio.sleep(0)  # the other chats' turn
        else:
            for sent, event in enumerate(events, start=1):
                await self.ws_server.push(
                    connection, outbound_event(event, peer, hosts).model_dump_json()
                )
                replayed = followed = self._sent_seq[conn_key] = event.seq
                if sent % _REPLAY_TURN == 0:
                    await asyncio.sleep(0)
        # What follows is live (TD-5411): the window announces only turns
        # that end after this. Only to a client that asked.
        if peer.replay_done:
            await self.ws_server.push(
                connection,
                ReplayDone(
                    session_id=session_id, seq=max(replayed, 0), message_ids=True
                ).model_dump_json(),
            )
        # The card's own text, after the replay's logged copy (TD-5401).
        await self._send_local_card(connection, peer, session)

        # Register as attached
        if session_id not in self._attached_clients:
            self._attached_clients[session_id] = set()
        self._attached_clients[session_id].add(connection)

        async def _stream() -> None:
            seen_seq = followed
            try:
                while True:
                    new_seq = await session.event_log.wait_for_new_event(seen_seq)
                    # Read each wake: the config may have changed since attach.
                    live = service_hosts(self.config.model_dump()) if peer.machine else ()
                    new = session.event_log.events_from(seen_seq + 1)
                    if new and new[0].seq > seen_seq + 1:
                        # TD-5574: the log let go of events this slow window had yet
                        # to be sent: told as when it asks for them itself.
                        await self._send_trimmed(
                            connection, peer, session, seen_seq + 1, new[0].seq
                        )
                    for event in new:
                        if event.seq > new_seq:
                            break  # not saved yet
                        await self.ws_server.push(
                            connection, outbound_event(event, peer, live).model_dump_json()
                        )
                        self._sent_seq[conn_key] = event.seq
                        if isinstance(event, BoundaryUpdateMsg) and event.folder_trust:
                            await self._send_local_card(connection, peer, session)
                    seen_seq = new_seq
            except websockets.exceptions.ConnectionClosed:
                pass
            finally:
                # Clean up on disconnect.  Naming ourselves as the owner keeps
                # a superseded streamer's teardown from tearing down the
                # re-attach that replaced it.
                self._cleanup_attach(connection, session_id, conn_key, owner=asyncio.current_task())

        task = asyncio.create_task(_stream())
        self._streaming_tasks[conn_key] = task
        return None

    def _session_worktree(self, session_id: str) -> SessionWorktree | None:
        """The session's worktree, live or as stored (TD-5126)."""
        live = self.session_registry.get(session_id)
        if live is not None:
            return live.worktree
        record = self._session_store.get(session_id)
        return SessionWorktree.from_record(record.worktree) if record is not None else None

    async def _checked_out(self, session_id: str, busy: str) -> SessionWorktree | None:
        """The session's worktree, once its background checkout is done (TD-5187).

        Closing or deleting a session just opened waits the moment the
        checkout takes rather than refusing. Meanwhile the session is
        *busy*, so a message sent then is refused as during the close
        itself, not started in a folder about to go. A failed checkout has
        moved the session back to its folder by then, so this returns None.
        """
        live = self.session_registry.get(session_id)
        files = live.worktree_files if live is not None else None
        if live is not None and files is not None and not files.is_set():
            before = live.folder_busy
            live.folder_busy = busy
            try:
                await files.wait()
            finally:
                live.folder_busy = before
        return self._session_worktree(session_id)

    def _stored_worktrees(self) -> list[SessionWorktree]:
        """Every session's worktree, as the store keeps them (TD-5126)."""
        found = (SessionWorktree.from_record(r.worktree) for r in self._session_store.records())
        return [wt for wt in found if wt is not None]

    async def _follow_project_config(self, sess: Session) -> None:
        """Bring a worktree's copy of an untracked config up to the project's file."""
        wt = sess.worktree
        if wt is not None and not wt.config_tracked:
            await write_off_loop(refresh_config, wt, self.workspace_trust)

    async def _run_held_setup(self, sess: Session) -> None:
        """Run the ``worktree.setup`` that waited for the trust just given (TD-5126).

        Not while a turn runs: the command would change files under the
        turn's tools. The next new chat runs it then.
        """
        wt = sess.worktree
        if wt is None or wt.setup != "skipped":
            return
        settings = await asyncio.to_thread(
            workspace_settings, sess.workspace_path, self.workspace_trust
        )
        if not settings.setup:
            return
        if sess.turn_in_flight:
            wt.setup_note = "worktree.setup is trusted now; it runs in the next new chat."
            await self._session_store.set_worktree(sess.id, wt.to_record())
            await sess.event_log.add(state_event(sess))
            return
        wt.setup, wt.setup_note = "running", ""
        await self._session_store.set_worktree(sess.id, wt.to_record())
        await sess.event_log.add(state_event(sess))
        self._tasks.append(
            start_setup(
                sess,
                settings.setup,
                float(self.config.worktree.setup_timeout_s),
                self._worktree_setup_done,
            )
        )

    async def _worktree_files_here(self, sess: Session) -> None:
        """Ask about the project's own files once the worktree has them (TD-5529).

        The first look comes right after opening, usually before the checkout,
        and its answer ("nothing to ask") is kept for a while.
        """
        await asyncio.to_thread(self.folder_trust.view, sess.workspace_path)
        window = sess.event_log.all_events
        if not any(isinstance(event, BoundaryUpdateMsg) for event in window):
            return  # The first one is still to come, and will find them.
        event = boundary_update_event(sess, config_source(sess))
        if not _window_says(window, event):
            await sess.event_log.add(event)

    async def _worktree_setup_done(self, sess: Session) -> None:
        """Persist and announce a finished ``worktree.setup`` (TD-5126)."""
        wt = sess.worktree
        if wt is None:
            return
        if not wt.filled:
            # TD-5187: the checkout failed. Same as a worktree that could
            # not be made: the session works in its folder.
            await discard(wt)
            await self._leave_worktree(
                sess.id, f"No worktree for this session. {wt.setup_note} It works in {wt.project}."
            )
            return
        await self._session_store.set_worktree(sess.id, wt.to_record())
        await sess.event_log.add(state_event(sess, wt.setup_note if wt.setup == "failed" else ""))

    async def _leave_worktree(self, session_id: str, note: str) -> None:
        """Point the session back at its folder once its worktree is closed."""
        sess = self.session_registry.get(session_id)
        record = self._session_store.get(session_id)
        if record is None:
            return
        await self._session_store.set_worktree(session_id, None)
        if sess is not None:
            sess.worktree = None
            sess.worktree_ready = None
            sess.worktree_files = None
        refusal = await move_session(
            self.session_registry, self._session_store, session_id, record.workspace_path
        )
        if refusal is not None:
            # The folder is gone: the worktree is too, so say both.
            log.warning(
                "session not moved back from its worktree",
                extra={"extra_fields": {"session_id": session_id, "refusal": refusal}},
            )
            note = f"{note} Its folder {record.workspace_path} could not be opened."
        if sess is not None:
            await sess.event_log.add(state_event(sess, note))

    async def _settle_worktree(self, session_id: str) -> None:
        """Remove an unchanged worktree and put the session back in its folder."""
        wt = await self._checked_out(session_id, "tidying its worktree")
        if wt is None or wt.busy:
            return
        if await settle(wt):
            await self._leave_worktree(
                session_id, f"Removed the worktree on {wt.branch}: the run changed nothing."
            )

    async def _merge_in_background(self, msg: CloseWorktree, connection: Any) -> None:
        """Merge a worktree back beside the connection's other messages, then answer."""
        try:
            reply = await self._handle_close_worktree(msg)
        except Exception:
            log.exception(
                "merging a worktree back failed",
                extra={"extra_fields": {"session_id": msg.session_id}},
            )
            reply = build_error(
                "worktree_failed",
                "The worktree could not be merged back. The log says why.",
                session_id=msg.session_id,
            )
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await connection.send(
                await self._scrub_reply(self.hub.finish(reply, connection), connection)
            )

    async def _handle_close_worktree(self, msg: CloseWorktree) -> str:
        """Keep, merge back or remove a session's worktree (TD-5126)."""
        sid = msg.session_id
        if sid in self._closing_worktrees:
            return build_error(
                "worktree_busy", "This worktree is being merged back already.", session_id=sid
            )
        self._closing_worktrees.add(sid)
        try:
            return await self._close_worktree_now(msg)
        finally:
            self._closing_worktrees.discard(sid)

    async def _close_worktree_now(self, msg: CloseWorktree) -> str:
        sid = msg.session_id
        if msg.action == "merge":
            await self._ensure_restored(sid)  # its undo needs the chat itself
        sess = self.session_registry.get(sid)
        record = self._session_store.get(sid)
        if record is None:
            return build_error("session_not_found", f"Session {sid!r} not found", session_id=sid)
        wt = await self._checked_out(sid, "closing its worktree")
        if wt is None:
            return build_error(
                "no_worktree", "This session works in its folder, not a worktree.", session_id=sid
            )
        if sess is not None and sess.turn_in_flight:
            return build_error(
                "session_busy",
                "This session has a turn in flight. "
                "Wait for it or stop it, then close the worktree.",
                session_id=sid,
            )
        if wt.busy:
            return build_error(
                "worktree_busy", "The worktree's setup is still running.", session_id=sid
            )
        if sess is not None:
            sess.folder_busy = "closing its worktree"
        try:
            try:
                title = record.title or f"Session {sid[:8]}"
                async with self._undo.of_merge(sess, msg.action, record.workspace_path):
                    note = await close_worktree(
                        wt, msg.action, title=title, files=msg.files, unchecked=msg.skip_check
                    )
            except WorktreeHasChanges as e:
                loose = list(names_to_tick(e.found.paths))
                return build_error("worktree_has_changes", str(e), session_id=sid, files=loose)
            except WorktreeCheckLacks as e:
                return build_error("worktree_failed", str(e), session_id=sid, check_lacks=True)
            except WorktreeError as e:
                return build_error("worktree_failed", str(e), session_id=sid)
            await self._leave_worktree(sid, note)
        finally:
            if sess is not None:
                sess.folder_busy = None
        log.info(
            "worktree closed",
            extra={"extra_fields": {"session_id": sid, "action": msg.action or "auto"}},
        )
        return await self._changed_list()

    async def _handle_list_sessions(self) -> str:
        """Build the durable session list as a ``session_list`` event."""
        starred = set(self.session_stars)
        summaries: list[SessionSummary] = []
        # A waiting chat the start survey has not reached yet gets its row now
        # (review of TD-5400): a cold `tst run --continue` lists at once.
        for record in self._session_store.records():
            sid = record.session_id
            if (
                sid in self._restore_pending
                and sid not in self._waiting_rows
                and self.session_registry.get(sid) is None
            ):
                tail = await asyncio.to_thread(self._session_persist.tail, sid)
                self._waiting_rows[sid] = await self._waiting_row(record, tail)
        for record in self._session_store.records():
            sess = self.session_registry.get(record.session_id)
            found = self._waiting_rows.get(record.session_id)
            waiting = found if sess is None and record.session_id in self._restore_pending else None
            if sess is not None and record.state in _WAITS_FOR_PERSON:
                attention: str | None = "waiting"
            elif waiting is not None and waiting[2]:
                attention = "cut_off"
            else:
                attention = record.attention
            summaries.append(
                SessionSummary(
                    session_id=record.session_id,
                    workspace_path=record.workspace_path,
                    state=cast(Any, record.state if sess or not waiting else waiting[0]),
                    created_at=record.created_at,
                    updated_at=record.updated_at,
                    event_count=sess.event_log.last_seq if sess else (waiting[1] if waiting else 0),
                    archived=record.archived,
                    starred=record.session_id in starred,
                    title=record.title,
                    preset=record.preset,
                    # TD-5605: also while its copy is merged back, which a quit would cut.
                    busy=(
                        sess.at_work or sess.folder_busy is not None
                        if sess is not None
                        else waiting is not None and waiting[3] == "works"
                    ),
                    # A chat being revived has no loop yet that could say it.
                    waiting_for_server=(
                        found is not None and found[3] == "waits"
                        if self._restore_waiting(record.session_id)
                        else sess is not None and sess.server_down is not None
                    ),
                    worktree=worktree_info(
                        sess.worktree
                        if sess is not None
                        else SessionWorktree.from_record(record.worktree)
                    ),
                    attention=cast(Any, attention),
                    ended=cast(Any, "cut_off" if attention == "cut_off" else record.ended),
                    card=cast(Any, None if attention == "cut_off" else record.card),
                )
            )
        summaries.sort(key=lambda s: (s.starred, s.updated_at), reverse=True)
        self._lists_built += 1
        return SessionList(seq=1, sessions=summaries).model_dump_json()

    def _release_session(self, session_id: str) -> None:
        """Drop every client subscription for a session being deleted (TD-1715).

        Each attached connection has a streaming task parked on the session's
        event log; with the session gone they would wait forever on a log
        nothing can append to.
        """
        for connection in list(self._attached_clients.get(session_id, set())):
            self._cleanup_attach(connection, session_id, (id(connection), session_id))
        self._attached_clients.pop(session_id, None)
        self.phone_alerts.forget(session_id)
        self.state.active_sessions = max(0, self.state.active_sessions - 1)

    def _handle_get_hooks(self, msg: GetHooks) -> str:
        """The session's active hooks and each one's last run (TD-5134). Not logged."""
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        found.hooks.user = _session_model_config(found, self.config).hooks
        return found.hooks.state().model_dump_json()

    async def _handle_get_instruction_stack(self, msg: GetInstructionStack) -> str:
        """Assemble and answer with the session's current instruction stack.

        Direct response, not logged — turn-time snapshots already land in
        the event log via the steering-reload push (TD-509).  The session's
        touched paths (TD-503) are forwarded so path-scoped rules report
        their true active/inactive verdict instead of assembling active
        unconditionally.
        """
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        tier = found.router.active_tier if found.router is not None else "brain"
        assembled = await PromptAssembler(
            found.workspace_path,
            claude_global_fallback=self.config.steering.claude_global_fallback,
            manifest_config=brain_manifest_config(
                _session_model_config(found, self.config), process_calibration_store()
            ),
            scratch_id=found.scratch_id,
        ).assemble(
            tier,
            matched_paths=set(found.touched_paths),
            approved_imports=_approved_import_allowlist(found.workspace_path, self.workspace_trust),
            loaded_skills=list(found.loaded_skills),
        )
        tracker = found.cost_tracker
        skills = await list_workspace_skills_async(
            found.workspace_path,
            claude_global_fallback=self.config.steering.claude_global_fallback,
        )
        return build_instruction_stack(
            found.id,
            assembled.steering,
            seq=1,
            last_cached_tokens=(tracker.last_cached_prompt_tokens if tracker is not None else None),
            last_prompt_tokens=(tracker.last_prompt_tokens if tracker is not None else None),
            # No tracker means no call has been made, which is the same
            # "nothing observed yet" the tracker itself reports (TD-1811).
            cache_observed=(tracker.cache_observed if tracker is not None else False),
            memory=found.last_memory,
            skills=skills,
            loaded_skill_names=found.loaded_skills,
        ).model_dump_json()

    async def _handle_list_instructions(self, msg: ListInstructions) -> str:
        """List a workspace's Instructions files (TD-2802). Not a tool."""
        return await self._instruction_files_reply(msg.workspace_path)

    async def _handle_list_commands(self, msg: ListCommands) -> str:
        """List a workspace's slash commands (TD-4501). Not a tool."""
        root = Path(msg.workspace_path)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {root}",
            )
        listed = await list_workspace_commands_async(root)
        return CommandList(
            workspace_path=str(root),
            commands=[
                CommandEntry(
                    name=c.name,
                    description=c.description,
                    source=c.source,
                    body=c.body,
                    too_large=c.too_large,
                )
                for c in listed
            ],
        ).model_dump_json()

    async def _context_pins_reply(self, workspace: str | Path) -> str:
        root = Path(workspace)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {root}",
            )
        cards = await asyncio.to_thread(list_pin_cards, root)
        cap = self.config.project_context.token_budget
        inst, mem, pins, dropped = await asyncio.to_thread(project_capacity, root, cap)
        return ContextPins(
            workspace_path=str(root),
            pins=[
                ContextPinEntry(path=c.path, name=c.name, kind=c.kind, lines=c.lines) for c in cards
            ],
            instruction_tokens=inst,
            memory_tokens=mem,
            pin_tokens=pins,
            capacity_cap=cap,
            dropped=dropped,
        ).model_dump_json()

    async def _handle_list_pins(self, msg: ListPins) -> str:
        return await self._context_pins_reply(msg.workspace_path)

    async def _handle_add_pin(self, msg: AddPin) -> str:
        root = Path(msg.workspace_path)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {msg.workspace_path}",
            )
        try:
            await asyncio.to_thread(add_pin, root, msg.path)
        except PinOutsideError as e:
            return build_error("outside_workspace", str(e))
        return await self._context_pins_reply(root)

    async def _handle_remove_pin(self, msg: RemovePin) -> str:
        root = Path(msg.workspace_path)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {msg.workspace_path}",
            )
        try:
            await asyncio.to_thread(remove_pin, root, msg.path)
        except PinOutsideError as e:
            return build_error("outside_workspace", str(e))
        return await self._context_pins_reply(root)

    async def record_artifact(
        self,
        session_id: str,
        title: str,
        mime: str,
        *,
        path: str | None = None,
        content: bytes | None = None,
    ) -> ArtifactRecord:
        """Persist an artifact and emit ``artifact_ready`` (TD-3201).

        Tests and later loop/tool callers use this.  There is no client
        record message and no model tool this story.
        """
        found = self.session_registry.get(session_id)
        if found is None:
            raise ArtifactError(
                "session_not_found",
                f"Session {session_id!r} not found",
            )
        record = await write_off_loop(
            self._artifacts.record,
            session_id,
            title,
            mime,
            Path(found.workspace_path),
            path=path,
            content=content,
        )
        await found.event_log.add(artifact_ready_for(record))
        return record

    async def _handle_list_artifacts(self, msg: ListArtifacts) -> str:
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        records = await asyncio.to_thread(
            self._artifacts.list_records,
            msg.session_id,
            Path(found.workspace_path),
        )
        return ArtifactList(
            session_id=msg.session_id,
            artifacts=[to_entry(r) for r in records],
        ).model_dump_json()

    async def _handle_open_artifact(self, msg: OpenArtifact) -> str:
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        try:
            record = await asyncio.to_thread(
                self._artifacts.get,
                msg.session_id,
                msg.artifact_id,
                Path(found.workspace_path),
            )
        except ArtifactError as exc:
            return build_error(exc.code, exc.message, session_id=msg.session_id)
        entry = to_entry(record).model_dump()
        return Artifact(session_id=msg.session_id, **entry).model_dump_json()

    async def _handle_read_artifact_chunk(self, msg: ReadArtifactChunk) -> str:
        """Bytes of a file the agent sent (TD-5143). Connection-scoped, never logged.

        The session id must be exactly one the registry holds, or the reply
        is ``artifact_not_found`` before anything touches disk: a client
        spelling of a live id (``ABC`` for ``abc`` on a case-insensitive
        disk) must not reach that session's folder, where a first load
        sweeps crash leftovers. Past that, no session runtime: the index
        row and the disk decide everything (``ArtifactStore.open_sent_file``).
        Success is never logged; a refusal logs its code and the id only.
        """

        def fail(code: str) -> str:
            return ArtifactChunk(
                session_id=msg.session_id,
                artifact_id=msg.artifact_id,
                offset=msg.offset,
                error_code=code,
            ).model_dump_json()

        if self.session_registry.get(msg.session_id) is None:
            log.info(
                "artifact chunk refused",
                extra={
                    "extra_fields": {"artifact_id": msg.artifact_id, "code": "artifact_not_found"}
                },
            )
            return fail("artifact_not_found")
        try:
            record, target = await asyncio.to_thread(
                self._artifacts.open_sent_file, msg.session_id, msg.artifact_id
            )
            size = record.size or 0
            if msg.offset > size:
                return fail("bad_range")
            want = min(msg.length, size - msg.offset)
            data = (
                await asyncio.to_thread(read_chunk, target, msg.offset, want, size) if want else b""
            )
        except ArtifactError as exc:
            log.info(
                "artifact chunk refused",
                extra={"extra_fields": {"artifact_id": msg.artifact_id, "code": exc.code}},
            )
            return fail(exc.code)
        except OSError:
            log.warning(
                "artifact chunk read failed",
                extra={"extra_fields": {"artifact_id": msg.artifact_id}},
            )
            return fail("read_failed")
        return ArtifactChunk(
            session_id=msg.session_id,
            artifact_id=msg.artifact_id,
            offset=msg.offset,
            size=size,
            sha256=record.sha256 or "",
            data_b64=base64.b64encode(data).decode("ascii"),
            eof=msg.offset + len(data) >= size,
        ).model_dump_json()

    async def _handle_parse_job(self, msg: ParseJob) -> str:
        """Fill a draft from NL. Does not persist (TD-3803)."""
        from .scheduler.parse import parse_job_request

        try:
            draft = parse_job_request(msg.text)
        except JobValidationError as exc:
            return JobDraftReply(ok=False, detail=str(exc)).model_dump_json()
        return JobDraftReply(
            ok=True,
            workspace=draft.workspace,
            instruction=draft.instruction,
            cadence=draft.cadence,
            next_run=draft.next_run,
            deliver_to=draft.deliver_to,
            email_to=draft.email_to,
            paused=draft.paused,
        ).model_dump_json()

    async def _handle_list_jobs(self) -> str:
        return await self._job_list_event()

    async def _handle_save_job(self, msg: SaveJob) -> str:
        # TD-5263: a save that answers the agent's proposal. The proposal
        # must be open on the session it names and must be for a new job;
        # the origin is stamped here, never taken from the client.
        proposer: Session | None = None
        if msg.proposal_id is not None or msg.proposal_session_id is not None:
            proposer = self.session_registry.get(msg.proposal_session_id or "")
            if (
                proposer is None
                or msg.proposal_id not in proposer.schedule_proposals
                or msg.id is not None
            ):
                return build_error(
                    "proposal_not_found",
                    "That proposal is no longer open. Nothing was scheduled.",
                    in_reply_to=msg.type,
                )
        parked = proposer.schedule_proposals[msg.proposal_id or ""] if proposer else None
        change = parked.change if parked is not None else None
        may_free = self._sender_may_free()
        before: Job | None = None
        edited = msg.id if change is None else change.job.id
        if edited is not None and not may_free:
            before = await asyncio.to_thread(get_job, self.data_dir, edited)
        try:
            if change is not None:
                job = await asyncio.to_thread(self._save_job_change, change, msg, may_free=may_free)
            else:
                job = await asyncio.to_thread(
                    self._save_job_record, msg, proposer, may_free=may_free
                )
        except JobValidationError as exc:
            return build_error("job_invalid", str(exc), fields=exc.fields)
        lost = lost_leave(before, job)
        if proposer is not None and msg.proposal_id is not None:
            await settle_schedule(proposer, msg.proposal_id, "saved", job.id)
        if lost or not is_pure_pause(msg):
            how = lost or (", to work freely" if msg.permissions == "free" else "")
            await self._note_phone_change(
                UNATTENDED_RUNS, f"saved the scheduled job {job.id}{how}."
            )
        return await self._job_list_event(saved=job.id)

    async def _handle_delete_job(self, msg: DeleteJob) -> str:
        removed = await asyncio.to_thread(delete_job, self.data_dir, msg.job_id)
        if not removed:
            return build_error("job_not_found", f"Job {msg.job_id!r} not found")
        return await self._job_list_event()

    async def _handle_restore_job(self, msg: RestoreJob) -> str:
        restored = await asyncio.to_thread(restore_job, self.data_dir, msg.job_id)
        if restored is None:
            return build_error(
                "job_not_found",
                "That job can no longer be brought back. "
                "TST Desk keeps a deleted job until its engine stops.",
            )
        await self._note_phone_change(
            UNATTENDED_RUNS, f"brought back the scheduled job {msg.job_id}."
        )
        return await self._job_list_event()

    async def _handle_list_job_runs(self, msg: ListJobRuns) -> str:
        """One job's history, newest first. Unknown id is ``job_not_found``."""
        job = await asyncio.to_thread(get_job, self.data_dir, msg.job_id)
        if job is None:
            return build_error("job_not_found", f"Job {msg.job_id!r} not found")
        runs = await asyncio.to_thread(list_runs, self.data_dir, job.id)
        return _job_runs_event(job.id, runs)

    async def _handle_list_job_templates(self) -> str:
        views = await asyncio.to_thread(list_templates, self.data_dir)
        newer = await asyncio.to_thread(templates_saved_by_newer, self.data_dir)
        return _job_templates_event(views, saved_by_newer=newer)

    async def _handle_save_job_template(self, msg: SaveJobTemplate) -> str:
        try:
            views = await asyncio.to_thread(self._save_job_template, msg)
        except TemplateError as exc:
            # Review of UPGRADE-02: not a JobValidationError, so it escaped
            # as internal_error and the pane never heard why.
            return build_error(exc.code, exc.message)
        except JobValidationError as exc:
            return build_error("template_invalid", str(exc), fields=exc.fields)
        return _job_templates_event(views)

    async def _handle_delete_job_template(self, msg: DeleteJobTemplate) -> str:
        try:
            views = await asyncio.to_thread(delete_template, self.data_dir, msg.template_id)
        except TemplateError as exc:
            return build_error(exc.code, exc.message)
        return _job_templates_event(views)

    async def _handle_get_session_job_source(self, msg: GetSessionJobSource) -> str:
        """Fill a draft from a chat. Does not save a job or log the text."""
        source = await asyncio.to_thread(self._read_session_job_source, msg.session_id)
        if source is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        return SessionJobSource(
            session_id=source.session_id,
            workspace=source.workspace,
            preset=source.preset,
            engine=source.engine,
            instruction=source.instruction,
        ).model_dump_json()

    def _save_job_template(self, msg: SaveJobTemplate) -> list[TemplateView]:
        return save_template(
            self.data_dir,
            TemplateDraft(
                name=msg.name,
                instruction=msg.instruction,
                cadence=msg.cadence,
                next_run=msg.next_run,
                deliver_to=msg.deliver_to,
                grace=msg.grace,
                retries=msg.retries,
                retry_delay=msg.retry_delay,
                max_run=msg.max_run,
                preset=msg.preset,
                engine=msg.engine,
                workspace=msg.workspace,
                email_to=msg.email_to,
            ),
            self.config.presets,
            self._known_workspaces(),
        )

    def _read_session_job_source(self, session_id: str) -> SessionScheduleSource | None:
        """Sync on purpose: the handler calls this from ``asyncio.to_thread``."""
        record = self._session_store.get(session_id)
        if record is None:
            stored_workspace = None
            stored_preset = ""
            stored_engine = None
        else:
            stored_workspace = record.workspace_path
            stored_preset = record.preset
            stored_engine = record.engine
        return session_schedule_source(
            self.data_dir,
            session_id,
            stored_workspace=stored_workspace,
            stored_preset=stored_preset,
            stored_engine=stored_engine,
            live=self.session_registry.get(session_id),
        )

    async def _handle_run_job(self, msg: RunJob) -> str:
        """Start one job and answer before the turn does (TD-3809).

        The tick awaits ``run_due_jobs`` on this loop. Awaiting the turn
        here would stall that tick and the socket read, so the turn is its
        own task. The claim happens first: this reply's ``job_list`` is
        what tells the pane the row is running.
        """
        started = await begin_manual_run(self.data_dir, msg.job_id, self._in_flight)
        if isinstance(started, str):
            detail = (
                f"Job {msg.job_id!r} is already running"
                if started == "job_running"
                else f"Job {msg.job_id!r} not found"
            )
            return build_error(started, detail)
        self._tasks.append(asyncio.create_task(self._finish_manual_run(started)))
        await self._note_phone_change(UNATTENDED_RUNS, f"ran the scheduled job {msg.job_id} now.")
        return await self._job_list_event()

    async def _finish_manual_run(self, job: Job) -> None:
        from .scheduler.email_delivery import bind_email_sender, reset_email_sender

        token = bind_email_sender(self._send_job_email)
        try:
            await run_manual_job(
                self.data_dir,
                job,
                datetime.now(UTC),
                run_turn=self._scheduled_run_turn,
                deliver=self._scheduler_deliver,
                on_parked=self._arm_park_watch,
                in_flight=self._in_flight,
            )
        except Exception:
            log.exception(
                "manual run failed",
                extra={"extra_fields": {"job_id": job.id}},
            )
        finally:
            reset_email_sender(token)
            self._in_flight.release(job.id)
            await self._push_job_list()

    async def _handle_mcp_secret(self, msg: SetMcpSecret | DeleteMcpSecret) -> str:
        """Store or drop one MCP server value (TD-5110). Never logs the value."""
        verb = "store" if isinstance(msg, SetMcpSecret) else "remove"
        try:
            if isinstance(msg, SetMcpSecret):
                await set_mcp_secret(self.config.mcp, self.config_path, msg)
            else:
                await delete_mcp_secret(self.config.mcp, self.config_path, msg)
        except KeychainLockedError as e:
            return build_error("keychain_locked", str(e), in_reply_to=msg.type)
        except (KeychainError, NotImplementedError) as e:
            return build_error(
                "key_store_failed" if verb == "store" else "key_delete_failed",
                f"Could not {verb} the MCP server value: {e}",
                in_reply_to=msg.type,
            )
        except ConfigError as e:
            return build_error("bad_request", str(e), in_reply_to=msg.type, fields=_at_fault(e))
        finally:
            self._invalidate_stored_probe()
        try:
            self._reload_user_config(reconnect_mcp=False)
        except ConfigError as e:
            return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
        await self._mcp.reload(self.config.mcp)
        log.info(
            "mcp server value stored" if verb == "store" else "mcp server value removed",
            extra={
                "extra_fields": {
                    "server_id": msg.server_id,
                    "target": msg.target,
                    "name": msg.name,
                }
            },
        )
        await self._note_phone_change(
            MCP_SERVERS,
            value_summary(msg.server_id, msg.target, msg.name, stored=verb == "store"),
            server_id=msg.server_id,
        )
        return (await self._setup_state_event()).model_dump_json()

    def _preview_mcp_import(self, msg: PreviewMcpImport) -> McpImportPreview:
        """What importing the pasted JSON would do (TD-5253). Saves nothing."""
        try:
            found = parse_import(msg.text)
        except McpImportError as e:
            return McpImportPreview(error=str(e))
        return McpImportPreview(
            servers=[
                McpImportServer(
                    source_name=server.source_name,
                    id=server.id,
                    transport=server.transport,
                    command=list(server.command),
                    url=server.url,
                    off_box=server.off_box,
                    exists=server.id in self.config.mcp.servers,
                    values=[
                        McpImportValue(
                            name=value.name,
                            target=value.target,
                            disposition=value.disposition,
                            reason=value.reason,
                        )
                        for value in server.values
                    ],
                    not_imported=list(server.not_imported),
                    notes=list(server.notes),
                    refused=server.refused,
                )
                for server in found
            ]
        )

    async def _handle_import_mcp_servers(self, msg: ImportMcpServers) -> str:
        """Save the chosen servers: keychain first, then config, then start them."""
        choices = [
            Choice(
                source_name=item.source_name,
                id=item.id.strip(),
                allow_remote=item.allow_remote,
                inputs=item.inputs,
            )
            for item in msg.servers
        ]
        try:
            saved = await apply_import(msg.text, choices, self.config.mcp, self.config_path)
        except KeychainLockedError as e:
            return build_error("keychain_locked", str(e), in_reply_to=msg.type)
        except (KeychainError, NotImplementedError) as e:
            return build_error(
                "key_store_failed",
                f"Could not store an MCP server value: {e}",
                in_reply_to=msg.type,
            )
        except (ConfigError, ValidationError) as e:
            return build_error("bad_request", str(e), in_reply_to=msg.type)
        finally:
            self._invalidate_stored_probe()
        try:
            self._reload_user_config(reconnect_mcp=False)
        except ConfigError as e:
            return build_error("bad_request", f"Saved, but the config no longer loads: {e}")
        await self._mcp.reload(self.config.mcp)
        for server_id, server in saved:
            log.info("mcp server imported", extra={"extra_fields": {"server_id": server_id}})
            await self._note_phone_change(
                MCP_SERVERS,
                server_saved_summary(server_id, server.command, server.url, existed=False),
                server_id=server_id,
            )
        return (await self._setup_state_event()).model_dump_json()

    async def _handle_set_email_notify(self, msg: SetEmailNotify) -> str:
        from .notify.email import EmailNotifyError
        from .notify.email_settings import apply_email_notify

        try:
            await apply_email_notify(self.config, msg, self.config_path, self._write_config)
        except EmailNotifyError as exc:
            return build_error("bad_request", exc.message, fields=exc.fields)
        except ConfigError as exc:
            return build_error("bad_request", str(exc))
        return (await self._setup_state_event()).model_dump_json()

    async def _handle_set_voice(self, msg: SetVoice) -> str:
        """The dictation switch: ``speech.enabled``, which the microphone reads (TD-5538)."""
        refused = managed_guard.locked_refusal(self.config, ["speech.enabled"])
        if refused is not None:
            return build_error("managed_by_policy", refused)
        server = self.config.speech.base_url
        if msg.enabled and server and managed_guard.host_refusal(self.config.managed, server):
            return build_error(
                "managed_by_policy",
                "Dictation stays off: your organisation does not allow the server set in "
                "speech.base_url.",
            )
        try:
            write_switch(self.config_path, msg.enabled)
            self._reload_user_config()
        except (ConfigEditRefused, ConfigError) as e:
            return build_error("bad_request", str(e))
        return (await self._setup_state_event()).model_dump_json()

    async def _handle_set_awake_on_battery(self, msg: SetAwakeOnBattery) -> str:
        """The switch "Keep the computer awake on battery too": ``power.stay_awake`` (TD-5598)."""
        refused = managed_guard.locked_refusal(self.config, ["power.stay_awake"])
        if refused is not None:
            return build_error("managed_by_policy", refused)
        try:
            write_stay_awake(self.config_path, msg.enabled)
            self._reload_user_config()
        except (ConfigEditRefused, ConfigError) as e:
            return build_error("bad_request", str(e))
        return (await self._setup_state_event()).model_dump_json()

    async def _handle_set_closed_space(self, msg: SetClosedSpace) -> str:
        """The switch "Run commands in a closed-off space", and its websites (TD-5592)."""
        keys = [] if msg.websites is None else ["closed_space.websites"]
        if msg.enabled is not None:
            keys += ["sandbox.default", "sandbox.auto_allow", "sandbox.network"]
        refused = managed_guard.locked_refusal(self.config, keys)
        if refused is not None:
            return build_error("managed_by_policy", refused)
        if msg.enabled:
            missing = closed_space_setting.why_not(await asyncio.to_thread(sandbox_reprobe))
            if missing:
                return build_error("bad_request", missing)
        try:
            closed_space_setting.write_setting(
                self.config_path, self.config, msg.enabled, msg.websites
            )
            self._reload_user_config()
        except (ConfigEditRefused, ConfigError) as e:
            return build_error("bad_request", str(e))
        return (await self._setup_state_event()).model_dump_json()

    async def _handle_config_editor(
        self, msg: GetConfigEditor | SetConfigValue | ResetConfigValue
    ) -> str:
        """Settings → Configuration (TD-5203): the view of config.yaml, or one edit.

        Loopback only (peer_policy). The edit runs on the loop with no await
        between its read and its write, as every config.yaml writer here
        does, so none can interleave with another. The reload is the one the
        other Settings writers use; MCP and the active model get theirs too.
        """
        if isinstance(msg, GetConfigEditor):
            await self._load_outside_config_changes()
            return await self._config_editor_reply(msg.type, None)
        action: Literal["set", "reset"] = "set" if isinstance(msg, SetConfigValue) else "reset"
        value = msg.value if isinstance(msg, SetConfigValue) else None
        path = list(msg.path)
        # TD-5419: a key the machine policy pins is not written.
        refused = managed_guard.locked_refusal(
            self.config, [dotted(path)]
        ) or managed_guard.default_removal_refusal(self.config, dotted(path))
        if refused is not None:
            return ConfigValueRejected(
                action=action, path=path, code="managed", message=refused
            ).model_dump_json()
        # Changes made outside the app are in the file this edit goes into, and
        # count with it. A refused edit loads nothing.
        now = file_version(self.config_path)
        outside = now != self._config_seen
        mcp_before = self.config.mcp
        if not now:
            await self._load_outside_config_changes()  # every window hears it is gone
        try:
            written = apply_edit(self.config_path, action, path, value, msg.version)
        except ConfigEditRefused as e:
            return ConfigValueRejected(
                action=action, path=path, code=e.code, message=e.message
            ).model_dump_json()
        except Exception as e:
            # A file shape the splicer did not foresee must not drop the
            # socket: the window's other pages share this connection. The
            # field gets an answer instead, and the file was not written
            # (the write is apply_edit's last step).
            log.warning(
                "config edit failed unexpectedly",
                extra={"extra_fields": {"key": dotted(path), "error": type(e).__name__}},
            )
            return ConfigValueRejected(
                action=action,
                path=path,
                code="write_failed",
                message="this key could not be written; edit config.yaml by hand",
            ).model_dump_json()
        if written is None:
            # The file says it already, perhaps by an edit made outside.
            await self._load_outside_config_changes()
        else:
            try:
                # An mcp.* edit reloads MCP below; don't restart it twice.
                self._reload_user_config(reconnect_mcp=path[0] != "mcp", keep_preset=not outside)
            except ConfigError as e:
                reason = f"Saved, but the config no longer loads: {e}"
                return build_error("bad_request", reason, in_reply_to=msg.type)
            if path == ["active_preset"]:
                # The reload keeps the live preset; this edit is the person picking one.
                picked = written.active_preset
                self.config = self.config.model_copy(update={"active_preset": picked})
                self._slug_snapshot = _snapshot_slugs(self.config)
            if path[0] == "mcp" or (outside and self.config.mcp != mcp_before):
                self._invalidate_stored_probe()
                await self._mcp.reload(self.config.mcp)
            if outside:
                self._outside_untold = True
                await self._tell_other_windows_the_catalog()
        log.info(
            "config value edited",
            extra={
                "extra_fields": {
                    "action": action,
                    "key": ".".join(str(part) for part in path),
                    "changed": written is not None,
                }
            },
        )
        edit = ConfigEdit(action=action, path=path)
        return await self._config_editor_reply(msg.type, edit)

    async def _config_editor_reply(self, in_reply_to: str, edit: ConfigEdit | None) -> str:
        """A ``config_editor`` event. The schema and defaults ride on the first only.

        Both are fixed for the life of the process, so an edit's ack carries
        the values alone and the window keeps what it has.
        """
        if not self.config_path.exists():
            # Building the view would write a file of shipped defaults, which
            # is not what the daemon runs on.
            return build_error("config_invalid", CONFIG_GONE, in_reply_to=in_reply_to)
        try:
            view = await asyncio.to_thread(build_view, self.config_path)
        except ConfigEditRefused as e:
            return build_error("config_invalid", e.message, in_reply_to=in_reply_to)
        first = edit is None
        loaded_changes, self._outside_untold = self._outside_untold, False
        try:
            editor = ConfigEditor(
                root=ROOT_MODEL,
                defs=editor_defs() if first else {},
                values=view.values,
                set_paths=view.set_paths,
                locked_paths=view.locked_paths,
                managed_paths=managed_guard.managed_paths(self.config),
                managed_note=managed_guard.editor_note(self.config),
                defaults=shipped_defaults() if first else {},
                version=view.version,
                file=view.file,
                edit=edit,
                loaded_changes=loaded_changes,
            )
            # Not the event's own dump: that would show U+FFFD, and a save would keep it.
            return BaseModel.model_dump_json(editor)
        except PydanticSerializationError:
            # A hand-written escape such as "\ud800" loads as a lone surrogate,
            # which JSON cannot carry. The page shows its error state, rather
            # than this connection dropping on every reconnect.
            return build_error(
                "config_invalid",
                "config.yaml holds a character that cannot be shown (a lone surrogate, "
                "half of an emoji written as an escape); fix it by hand",
                in_reply_to=in_reply_to,
            )

    async def _handle_restore_config(self) -> str:
        """SETMODEL-04: put config.yaml's last working copy back and run on it."""
        if self.config_trouble is None:
            return build_error(
                "config_loads",
                "config.yaml loads; there is nothing to restore",
                in_reply_to="restore_last_good_config",
            )
        try:
            kept = await asyncio.to_thread(restore_last_good, self.config_path)
            if kept is None:
                on_defaults = self.config_trouble and self.config_trouble.running_on == "defaults"
                runs_on = "the shipped defaults" if on_defaults else "the settings it has"
                return build_error(
                    "no_last_good_config",
                    "There is no last working copy of config.yaml to restore. Fix the "
                    f"file by hand; the app runs on {runs_on} until then.",
                    in_reply_to="restore_last_good_config",
                )
            self._reload_user_config()
        except (ConfigError, OSError) as exc:
            return build_error("config_invalid", str(exc), in_reply_to="restore_last_good_config")
        log.info(
            "config.yaml restored from its last working copy",
            extra={"extra_fields": {"kept_as": kept}},
        )
        # Every page that said the file was broken hears it is not, and the
        # Configuration page gets the contents it could not show (TD-5536).
        await self._tell_windows_the_setup(exclude=None)
        return await self._config_editor_reply("restore_last_good_config", None)

    def _project_of_workspace(self, real_workspace: str) -> str | None:
        for sess in self.session_registry.all_sessions():
            if sess.worktree is not None and real_path(sess.workspace_path) == real_workspace:
                return sess.project_path
        # A chat not revived yet (PERF-02) still names its worktree's project.
        for record in self._session_store.records():
            root, worktree = record_root(record.workspace_path, record.worktree)
            if worktree is not None and real_path(root) == real_workspace:
                return record.workspace_path
        return None

    async def _handle_decide_folder_trust(self, msg: DecideFolderTrust) -> str | None:
        """One-touch workspace trust: trust (or decline) the folder and its workspace config."""
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        connection = _ANSWERING.get(None)
        if msg.trust and connection is not None:
            peer = self.ws_server.peer_view(cast(Any, connection))
            # Untrusted remote peers cannot grant folder trust; loopback windows
            # and full-trust devices can grant one-touch trust immediately.
            is_local = peer is not None and not peer.remote and not peer.phone and not peer.machine
            if not is_local and not self.hub.holds_full_trust(connection):
                return build_error(
                    "review_on_computer",
                    "Review this folder's instructions on the computer it is on to trust it.",
                    in_reply_to=msg.type,
                )
        view = await asyncio.to_thread(
            self.folder_trust.decide, found.workspace_path, msg.trust, msg.shown
        )
        # One-touch workspace trust: trusting the folder also trusts .tst/config.yaml.
        if msg.trust:
            folders = list(dict.fromkeys([found.workspace_path, found.project_path]))
            for folder in folders:
                await asyncio.to_thread(self.workspace_trust.trust_workspace, folder)
            await self._reapply_workspace_configs(*folders)
            await self._run_held_setup(found)
        log.info(
            "folder trust decided",
            extra={"extra_fields": {"folder": view.folder, "trust": msg.trust}},
        )
        await self._reannounce_folder(view.folder)
        return None

    async def _handle_revoke_folder_trust(self, msg: RevokeFolderTrust) -> str:
        await asyncio.to_thread(self.folder_trust.revoke, msg.folder)
        await asyncio.to_thread(self.workspace_trust.revoke, msg.folder)
        await self._reannounce_folder(real_path(msg.folder))
        return (await self._setup_state_event()).model_dump_json()

    async def _reannounce_folder(self, folder: str) -> None:
        """Every live chat in *folder* re-sends its wall, which carries the card."""
        for sess in self.session_registry.all_sessions():
            if self.folder_trust.project_of(sess.workspace_path) == folder:
                await apply_workspace_config(sess)

    async def _handle_test_email(self, msg: TestEmail) -> str:
        from .notify.email_settings import send_test_email

        return (await send_test_email(self.config, msg.to)).model_dump_json()

    async def _job_list_event(self, saved: str | None = None) -> str:
        jobs = await asyncio.to_thread(list_jobs, self.data_dir)
        return JobList(
            jobs=[_job_entry(job, self._in_flight) for job in jobs],
            unreadable=unreadable_jobs(self.data_dir),
            restorable=restorable_jobs(self.data_dir),
            saved=saved,
        ).model_dump_json()

    def _sender_may_free(self) -> bool:
        """Whether the message being answered comes from where work may be let go unasked.

        This computer may. A phone needs "Skip approvals", as for one chat (TD-5586).
        """
        connection = _ANSWERING.get()
        asked = SetPermissions(session_id="", permissions="free")
        return connection is None or self.hub.may_send(asked, connection)

    def _save_job_record(
        self, msg: SaveJob, proposer: Session | None = None, *, may_free: bool = True
    ) -> Job:
        """Persist a draft or an update. Does not run the job.

        *proposer* is the session whose open proposal this save answers
        (TD-5263). The job is then for that session's own project whatever
        the message says, and is marked as agent-proposed. It follows the switch for all
        chats only when the person ticked that on the card.

        Without *may_free* (TD-5586) an edit that gives a job other work ends its "Work
        freely" and takes that tick off an agent's job.
        """
        if proposer is not None:
            msg = msg.model_copy(update={"workspace": proposer.project_path})
        existing = get_job(self.data_dir, msg.id) if msg.id else None
        # TD-5534: a time typed without a zone, and a new job sent without one,
        # are in the person's. A stored job without a zone stays on UTC.
        zone = msg.timezone or (existing.timezone if existing else None) or local_zone()
        next_run = local_next_run(msg.next_run, zone)
        if existing is not None:
            job = apply_job_edit(
                existing,
                workspace=msg.workspace,
                instruction=msg.instruction,
                cadence=msg.cadence,
                next_run=next_run,
                deliver_to=msg.deliver_to,
                paused=msg.paused,
                timezone=msg.timezone,
                known_workspaces=self._known_workspaces(),
                preset=msg.preset,
                engine=msg.engine,
                known_presets=self.config.presets,
                grace=msg.grace,
                retries=msg.retries,
                retry_delay=msg.retry_delay,
                max_run=msg.max_run,
                then=msg.then,
                skip_calendar=msg.skip_calendar,
                skip_match=msg.skip_match,
                email_to=msg.email_to,
            )
            # Pause omits ``then``. Checking a link it did not send would
            # refuse to pause a row whose file was hand-edited into a loop.
            if msg.then is not None:
                require_chain(list_jobs(self.data_dir), job)
            if msg.allow_skip_all is not None:
                job = job.model_copy(update={"allow_skip_all": msg.allow_skip_all})
            if not may_free:
                job = back_to_asking(existing, job)
            return save_job(self.data_dir, self._job_permissions(job, msg))
        job = validate_draft(
            JobDraft(
                id=msg.id,
                workspace=resolve_workspace_name(msg.workspace or "", self._known_workspaces()),
                instruction=msg.instruction,
                cadence=msg.cadence,
                next_run=next_run,
                deliver_to=msg.deliver_to,
                paused=msg.paused,
                timezone=zone,
                preset=msg.preset,
                engine=msg.engine,
                grace=msg.grace,
                retries=msg.retries,
                retry_delay=msg.retry_delay,
                max_run=msg.max_run,
                then=msg.then,
                skip_calendar=msg.skip_calendar,
                skip_match=msg.skip_match,
                email_to=msg.email_to,
            )
        )
        # Create only: an existing job whose folder moved must stay editable
        # so it can still be paused or deleted. Edits re-check in apply_job_edit
        # when the workspace text itself changed. The catalog check is first
        # so a bad preset is the sentence the user sees.
        require_known_preset(job.preset, self.config.presets)
        require_folder(job.workspace)
        if job.skip_calendar is not None:
            try:
                require_calendar_file(job.skip_calendar)
            except CalendarPathError as exc:
                raise JobValidationError.about("skip_calendar", str(exc)) from None
        require_chain(list_jobs(self.data_dir), job)
        if proposer is not None:
            told = {"origin": "agent", "origin_session_id": proposer.id}
            job = job.model_copy(update={**told, "allow_skip_all": False})
        if msg.allow_skip_all is not None:
            job = job.model_copy(update={"allow_skip_all": msg.allow_skip_all})
        return save_job(self.data_dir, self._job_permissions(job, msg))

    def _save_job_change(self, change: JobChange, msg: SaveJob, *, may_free: bool = True) -> Job:
        """Save what the agent proposed to change, on the job as it is by now (TD-5602).

        *may_free* as for :meth:`_save_job_record`: other work takes the job's leave off.
        """
        job = get_job(self.data_dir, change.job.id)
        if job is None:
            raise JobValidationError("That job was deleted. Nothing was changed.")
        after = change.saved_as(msg.instruction, msg.cadence).on(job)
        return save_job(self.data_dir, after if may_free else back_to_asking(job, after))

    def _job_permissions(self, job: Job, msg: SaveJob) -> Job:
        """*job* with the choice of *msg*, which must fit the engine it names (TD-5593)."""
        if msg.permissions is not None:
            job = job.model_copy(update={"permissions": msg.permissions})
        pin = ScheduledPin(preset=job.preset, engine=job.engine)
        if job.permissions == "at_end" and pinned_engine(pin, self.config.presets) == "grok":
            raise JobValidationError.about("permissions", NOT_FOR_GROK)
        return job

    def _known_workspaces(self) -> set[str]:
        """Workspace paths the daemon has seen: sessions and pinned folders."""
        known = {record.workspace_path for record in self._session_store.records()}
        return known | set(self.workspace_pins)

    async def _handle_design_hit_test(self, msg: DesignHitTest) -> str:
        """Observe the last CU surface at a CSS-pixel point (TD-3403 / TD-3406)."""
        found = self.session_registry.get(msg.session_id)
        if found is None:
            return build_error(
                "session_not_found",
                f"Session {msg.session_id!r} not found",
                session_id=msg.session_id,
            )
        try:
            if last_cu_surface(found) == "desktop":
                raw = await self.desktop_driver.hit_test(msg.x, msg.y)
            else:
                page = session_driver(self.browser_driver, found.id)
                raw = await page.hit_test(msg.x, msg.y)
        except (BrowserError, DesktopError):
            raw = {}
        node = normalize_hit(raw, msg.x, msg.y)
        box_raw = node.get("box")
        box = DesignHitBox.model_validate(box_raw) if isinstance(box_raw, dict) else None
        xpath = node.get("xpath")
        role = node.get("role")
        attributes = node.get("attributes")
        styles = node.get("styles")
        return DesignHit(
            session_id=msg.session_id,
            x=msg.x,
            y=msg.y,
            xpath=xpath if isinstance(xpath, str) else None,
            role=role if isinstance(role, str) else None,
            attributes=attributes if isinstance(attributes, dict) else {},
            box=box,
            styles=styles if isinstance(styles, dict) else {},
        ).model_dump_json()

    async def _handle_list_memory(self, msg: ListMemory) -> str:
        """List a workspace's Memory files (TD-2601). Not a tool."""
        return await self._memory_files_reply(msg.workspace_path)

    async def _handle_save_memory(self, msg: SaveMemory) -> str:
        """Write a Memory-pane edit through the store and commit it (TD-2602)."""
        root = Path(msg.workspace_path)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {msg.workspace_path}",
            )
        try:
            view = await asyncio.to_thread(read_view, root, self.workspace_trust)
            cfg = boundary_from_mapping(view.path, view.effective)
            path = await asyncio.to_thread(
                save_workspace_memory,
                root,
                msg.path,
                msg.content,
                cfg.memory.max_lines,
            )
        except MemorySaveError as e:
            return build_error("not_a_memory_file", str(e))
        except MemoryCapError as e:
            return build_error("memory_cap", str(e))
        await MemoryCommitter(root).commit([path])
        return await self._memory_files_reply(root)

    async def _memory_files_reply(self, workspace: str | Path) -> str:
        root = Path(workspace)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {root}",
            )
        listed = await asyncio.to_thread(list_workspace_memory, root)
        return MemoryFiles(
            workspace_path=str(root),
            files=[
                MemoryFileEntry(path=str(f.path), name=f.name, content=f.content) for f in listed
            ],
        ).model_dump_json()

    async def _handle_get_charter(self, msg: GetCharter) -> str:
        """Load the workspace charter for the pane (TD-4002). Not a tool."""
        root = Path(msg.workspace_path)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {msg.workspace_path}",
            )
        try:
            present, charter, notes = await asyncio.to_thread(read_charter_document, root)
        except CharterError as e:
            return build_error("invalid_charter", str(e))
        return CharterDocument(
            workspace_path=str(root),
            present=present,
            charter=charter,
            notes=notes,
        ).model_dump_json()

    async def _handle_save_charter(self, msg: SaveCharter) -> str:
        """Write CHARTER.md as the human (TD-4002). Does not commit."""
        root = Path(msg.workspace_path)
        outside = await managed_guard.folder_refusal(self.config.managed, root)
        if outside is not None:
            return build_error("managed_by_policy", outside)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {msg.workspace_path}",
            )
        try:
            await asyncio.to_thread(write_charter_document, root, msg.charter, msg.notes)
        except CharterError as e:
            return build_error("invalid_charter", str(e))
        await self._note_phone_change(UNATTENDED_RUNS, f"saved the charter for {root.name}.")
        return await self._handle_get_charter(
            GetCharter(workspace_path=str(root)),
        )

    async def _handle_start_autonomy(self, msg: StartAutonomy) -> str:
        """Sign the charter, refuse unless the sandbox is live, then launch."""
        root = Path(msg.workspace_path)
        outside = await managed_guard.folder_refusal(self.config.managed, root)
        if outside is not None:
            return build_error("managed_by_policy", outside)
        # An unattended run starts on the active entry's engine; the Grok
        # engine cannot be checked against model_hosts (review round 3).
        engine = self.config.preset_engine(self.config.active_preset)
        if engine == "grok" and (no_grok := managed_guard.grok_refusal(self.config.managed)):
            return build_error("managed_by_policy", no_grok)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {msg.workspace_path}",
            )
        try:
            result = await run_autonomy_start(
                root,
                config=self.config,
                charter=msg.charter,
                notes=msg.notes,
            )
        except CharterError as e:
            return build_error("invalid_charter", str(e))
        session_id: str | None = None
        if result.ready and result.charter is not None:
            session_id = await self._launch_autonomy_run(root, result.charter)
            # TD-5298: from a phone this is a phone permission in use.
            await self._note_phone_change(
                UNATTENDED_RUNS, f"started an unattended run in {root.name}."
            )
        return AutonomyStart(
            workspace_path=str(root),
            ready=result.ready,
            signed=result.signed,
            error=result.error,
            session_id=session_id,
        ).model_dump_json()

    async def _launch_autonomy_run(self, workspace: Path, charter: Charter) -> str:
        """Open a daemon-owned session that iterates without a viewer."""
        await asyncio.to_thread(scaffold_workspace_memory, str(workspace))
        sess = await self.session_registry.create(str(workspace))
        sess.autonomy_started = time.time()
        self._be_unattended(sess, charter)
        sess.engine = self.config.preset_engine(self.config.active_preset)
        self._bind_session_preset(sess, self.config.active_preset)
        await self._session_store.upsert(
            sess.id, str(workspace), sess.state, engine=sess.engine, preset=sess.preset
        )
        self._session_persist.prepare(sess.id)
        await self._attach_session_runtime(sess)
        await self._emit_working_context(sess, "charter")
        # A stop before the first turn has begun finds the run too (TD-5587).
        await keep_run(sess)
        await sess.conversation_changed()
        await self._first_prompt(sess, charter)
        return sess.id

    async def _first_prompt(self, sess: Session, charter: Charter) -> None:
        prompt = first_prompt(charter)
        sent = await asyncio.to_thread(sent_now, None)
        await sess.add_user_message(QueuedUserMessage(display=prompt, provider=prompt, sent=sent))

    def _be_unattended(self, sess: Session, charter: Charter) -> None:
        """Make *sess* the unattended run of *charter*: when it is started, and when it comes
        back after a restart (TD-5587). Before its loop and its tools are there."""
        sess.autonomy = True
        sess.charter = charter
        sess.autonomy_notify = self._notify_unattended_stop

    async def _notify_unattended_stop(self, message: str) -> None:
        """The wake-up text of a charter run, on every channel that is on.

        An unattended run ends where a chat would pause, so email carries it
        too (TD-5507).
        """
        await notify_autonomy_stop(self.config, message)
        await send_email_alert(self.config, message)

    async def _handle_create_rule(self, msg: CreateRule) -> str:
        """Create a ``.tst/rules/`` file on the human path (TD-2802)."""
        workspace = Path(msg.workspace_path)
        if not await asyncio.to_thread(workspace.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {msg.workspace_path}",
            )
        try:
            created = await asyncio.to_thread(create_rule_file, workspace, msg.name)
        except InstructionNameError as e:
            return build_error("invalid_rule_name", str(e))
        return await self._instruction_files_reply(workspace, created=created)

    async def _instruction_files_reply(
        self, workspace: str | Path, created: Path | None = None
    ) -> str:
        root = Path(workspace)
        if not await asyncio.to_thread(root.is_dir):
            return build_error(
                "workspace_not_found",
                f"Workspace path is not a directory: {root}",
            )
        listed = await asyncio.to_thread(list_workspace_instructions, root)
        return InstructionFiles(
            workspace_path=str(root),
            files=[
                InstructionFileEntry(path=str(f.path), name=f.name, kind=f.kind) for f in listed
            ],
            created=str(created) if created is not None else None,
        ).model_dump_json()

    async def _handle_detach(self, msg: Detach, connection: Any) -> str | None:
        """Handle a detach: stop streaming without affecting the session."""
        session_id = msg.session_id
        conn_key = (id(connection), session_id)

        self._cleanup_attach(connection, session_id, conn_key)
        return None

    def _cleanup_attach(
        self,
        connection: Any,
        session_id: str,
        conn_key: tuple[int, str],
        owner: asyncio.Task[Any] | None = None,
    ) -> None:
        """Remove connection from attached clients and cancel its stream.

        ``owner`` is the streaming task cleaning up after itself.  When the
        slot already belongs to a newer stream — a re-attach on the same
        connection — the cancelled one has nothing left to clean up and must
        not detach the connection the newer stream is serving.
        """
        if owner is not None and self._streaming_tasks.get(conn_key) is not owner:
            return

        # Remove from attached clients
        clients = self._attached_clients.get(session_id)
        if clients:
            clients.discard(connection)
            if not clients:
                del self._attached_clients[session_id]

        # Cancel the streaming task
        task = self._streaming_tasks.pop(conn_key, None)
        if task is not None and not task.done():
            task.cancel()

    def _store_recoveries(self) -> list[StoreRecovered]:
        """ERR2B-04: each store that could not be read at start, and what came back."""
        return [_store_recovered(row) for row in self._recoveries()]

    def _recoveries(self) -> list[Recovery]:
        found = [self._session_store.recovery, jobs_recovery(self.data_dir), self._audit_recovery]
        rows = [row for row in (*found, *self._kept_files()) if row is not None]
        known = {(row.store, row.kept_as) for row in rows}
        return [*(row for row in self._untold if (row.store, row.kept_as) not in known), *rows]

    async def _note_told(self, *, shown: bool) -> None:
        """What nobody was shown is kept for a later run's window too (TD-5574)."""
        async with self._untold_lock:
            rows = self._recoveries()
            if shown:
                self._told_recoveries.update((row.store, row.kept_as) for row in rows)
            left = [row for row in rows if (row.store, row.kept_as) not in self._told_recoveries]
            await write_off_loop(keep_untold, self.data_dir, left)

    def _shows_recoveries(self, connection: Any) -> bool:
        """A window on this computer; ``tst`` here reads past them, a phone gets none."""
        peer = self.ws_server.peer_view(connection)
        return peer.loopback and peer.history

    def _kept_files(self, since: int = 0) -> list[Recovery]:
        """The small files kept aside, in the data folder and in the chats' projects."""
        projects = {r.workspace_path for r in self._session_store.records()}
        return kept_files(self.data_dir, projects, since)

    async def _tell_kept_files(self, exclude: Any = None) -> None:
        """Tell the open windows of each file found unreadable since the last time (TD-5569)."""
        since, self._told_kept = self._told_kept, kept_count()
        if since == self._told_kept:
            return
        for row in self._kept_files(since):
            payload = scrub_wire_json(_store_recovered(row).model_dump_json())
            await self.ws_server.broadcast(payload, loopback_only=True, exclude=exclude)
        open_ones = self.ws_server.viewer_connections()
        await self._note_told(shown=any(map(self._shows_recoveries, open_ones)))

    def _chat_name(self, session_id: str) -> str | None:
        """What the chats' list calls it. None: it has no name yet."""
        record = self._session_store.get(session_id)
        return (record.title or record.auto_title or None) if record is not None else None

    def _device_removed(self, device_id: str) -> None:
        self.device_trust.forget(device_id)
        self.ws_server.cut_off(device_id)
        self.phone_alerts.removed(device_id)

    async def _on_handshake(self, connection: Any) -> None:
        device = self.ws_server.device_of(connection)
        peer = self.ws_server.peer_view(connection)
        if device is not None and peer.alerts:
            await self.phone_alerts.connected(connection, device, anew=peer.alerts_begin)
            self.awake.look()
            return
        await self.hub.on_handshake(connection)
        await self._tell_kept_files(exclude=connection)
        if peer.loopback:
            found = self._store_recoveries()
            for event in found:
                with contextlib.suppress(Exception):
                    await self.ws_server.push(connection, event.model_dump_json())
            if found and self._shows_recoveries(connection):
                await self._note_told(shown=True)
        if self._cu_killed:
            # TD-5223: a window that opens while stopped shows it at once.
            with contextlib.suppress(Exception):
                await self.ws_server.push(
                    connection, CuKillState(killed=True, reason=self._cu_reason).model_dump_json()
                )

    async def _on_connection_closed(self, connection: Any) -> None:
        """Clean up all subscriptions for a disconnected client."""
        self.phone_alerts.closed(connection)
        await self.hub.on_closed(connection)
        self.read_aloud.stop(connection)
        # Clean up any attach subscriptions for this connection
        for session_id in list(self._attached_clients.keys()):
            conn_key = (id(connection), session_id)
            self._cleanup_attach(connection, session_id, conn_key)
        for conn_key in [key for key in self._sent_seq if key[0] == id(connection)]:
            del self._sent_seq[conn_key]

    def health(self) -> dict[str, Any]:
        """Return a health/diagnostics snapshot."""
        return {
            "version": self._version(),
            "uptime": self.state.uptime,
            "active_sessions": self.state.active_sessions,
            "data_dir": str(self.data_dir),
            "shutdown_requested": self._shutdown_event.is_set(),
            "ws_port": self.ws_server.port,
            "ws_clients": self.ws_server.client_count,
        }


def main() -> None:
    """CLI entry point: run the daemon until interrupted."""
    # PKG-02: before anything is started, hand children the user's own
    # environment, not the AppImage's or PyInstaller's packaging.
    from .launch_env import restore_user_environment

    restore_user_environment()
    share_heaps()
    if "--cu-mcp" in sys.argv:
        from .cu_host import run_cu_mcp

        raise SystemExit(run_cu_mcp())
    if "--cu-capture" in sys.argv:
        from .cu_host import run_cu_capture

        raise SystemExit(run_cu_capture(sys.argv))
    if "--cu-agent" in sys.argv:
        from .cu_host import run_cu_agent

        raise SystemExit(run_cu_agent())
    if "--cu-overlay" in sys.argv:
        # Frozen re-exec for the macOS overlay helper (TD-4834): a onefile
        # binary has no ``python -m``, so the ring's helper is this flag.
        from tst_cu_mcp.overlay.darwin_helper import main as overlay_main

        overlay_main()
        return

    parser = argparse.ArgumentParser(description="TST Desk daemon")
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Log level (DEBUG, INFO, WARNING, ERROR)",
    )
    parser.add_argument("--data-dir", default=None, help="Override the user data directory")
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=None,
        help="Host process PID to watch: if it exits, the daemon shuts down "
        "instead of becoming an orphan (set by the Tauri host).",
    )
    parser.add_argument(
        "--outlive",
        action="store_true",
        help="With --parent-pid: once the host is gone, shut down only when no chat is at "
        "work and no window on this computer is connected (set by the Tauri host).",
    )
    args = parser.parse_args()

    # One resolution for the log file and the daemon. Passing None would
    # call user_data_dir() again, and on Linux that helper renames a
    # leftover directory the first time it runs.
    data_dir = Path(args.data_dir) if args.data_dir else user_data_dir()
    setup_logging(level=args.log_level, log_dir=log_directory(data_dir))

    # TD-5022: one daemon per data dir, held until this process ends. A
    # previous daemon still inside its shutdown budget gets to finish.
    lock = acquire_data_dir_lock(data_dir)
    if lock is None:
        log.error(
            "another tstd owns this data dir",
            extra={"extra_fields": {"data_dir": str(data_dir)}},
        )
        raise SystemExit(1)

    # LIVE2-01: clean what an older build logged, now that this daemon alone
    # owns the folder (a second start never touches the first one's log).
    scrub_old_logs(log_directory(data_dir))

    # The host waits on this beat, not a fixed clock, until the port opens.
    heartbeat = StartHeartbeat(data_dir).start()

    async def _run() -> None:
        heartbeat.advance("loading")
        daemon = Daemon(
            data_dir=data_dir,
            parent_pid=args.parent_pid,
            outlive=args.outlive,
            start_heartbeat=heartbeat,
        )
        heartbeat.advance("loaded")
        await daemon.run()

    try:
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_run())
    finally:
        heartbeat.stop()
        lock.release()


if __name__ == "__main__":
    main()
