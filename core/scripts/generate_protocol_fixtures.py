"""Generate JSON fixtures for all protocol message types.

Used by the TypeScript cross-language test to verify type definitions match.
Writes a JSON file with a sample of every message type: the ones below,
whose values a test reads, and one made from the types for each message
that has none (TD-5566).
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

# Add core to path, and scripts: the tests load this file by its path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from protocol_copies.samples import missing_samples
from protocol_copies.source import Wire, read_wire
from pydantic import BaseModel

from tstd.app_goal import APP_CHECK, APP_QUALITY
from tstd.audit_wire import AuditChainCheck, AuditFilters, AuditRow
from tstd.config_editor_wire import ConfigEdit, ConfigField, ConfigModelDef, ConfigNode
from tstd.peer_policy import FORWARDED_VERBS
from tstd.protocol import (
    CHUNK_MAX,
    AddGrokPreset,
    AddMachine,
    AddModel,
    AddPin,
    AfterWriteRun,
    AgentBrowser,
    AgentBrowserFirstUse,
    Alert,
    AlertCard,
    AlertOver,
    Alerts,
    AlertSeen,
    AlwaysAllow,
    AlwaysAllowTool,
    AnswerHeldAsks,
    AnswerQuestion,
    ApiKeyValidated,
    ApprovalAnswered,
    ApprovalRequest,
    Approve,
    ApproveGrokPlan,
    ArchiveSession,
    Artifact,
    ArtifactChunk,
    ArtifactEntry,
    ArtifactList,
    ArtifactReady,
    AsksWaiting,
    AssistantDelta,
    AssistantReasoning,
    AssistantRetract,
    Attach,
    Attachment,
    AttachmentExtracted,
    AuditExported,
    AuditRows,
    AutonomyStart,
    AutonomySummary,
    BoundaryUpdate,
    BrowserImportFileDelete,
    BrowserImportFileDeleted,
    BrowserLoginRemove,
    BrowserLoginRow,
    BrowserLogins,
    BrowserLoginsImport,
    BrowserLoginsList,
    Cancel,
    CancelPairing,
    ChangedFile,
    CharterDocument,
    ChatPermissionsChanged,
    ChatRecovered,
    CheckCuPermissions,
    CheckpointNotice,
    CheckPresets,
    CloseWorktree,
    CodeFeed,
    CodeFeedCard,
    CodeFeedEntry,
    CodeFeedProblem,
    CommandEntry,
    CommandList,
    ConfigEditor,
    ConfigTrust,
    ConfigValueRejected,
    ContextCompacted,
    ContextPinEntry,
    ContextPins,
    ContextUsage,
    ConversationHistory,
    ConversationReset,
    CostUpdate,
    CreateRule,
    CredentialSummary,
    CuKillState,
    CuPermissions,
    CuSession,
    DecisionLogged,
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
    EmailTestResult,
    EndpointModel,
    EndpointModels,
    EndSession,
    Error,
    EventUnreadable,
    ExportAudit,
    ExportUsage,
    ExtractAttachment,
    FilesRestored,
    FilesRestorePreview,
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
    GithubDisconnect,
    GithubStatus,
    GoalCheck,
    GoogleConnect,
    GoogleDisconnect,
    GoogleStatus,
    GrokCommand,
    GrokCommands,
    GrokExtension,
    GrokExtensions,
    GrokMode,
    GrokPlan,
    GrokPlanEntry,
    GrokPreview,
    GrokSessionEntry,
    GrokSessionList,
    HeldAsk,
    Hello,
    HistoryMessage,
    HistoryPart,
    HistoryTool,
    HookInfo,
    HookRun,
    HooksState,
    ImportMcpServers,
    InstallReadAloud,
    InstructionFileEntry,
    InstructionFiles,
    InstructionStack,
    JobDraftReply,
    JobEntry,
    JobList,
    JobRunEntry,
    JobRuns,
    JobTemplateEntry,
    JobTemplates,
    LiftedRule,
    LineComment,
    LineCommentAnchor,
    ListArtifacts,
    ListCommands,
    ListEndpointModels,
    ListGrokExtensions,
    ListGrokSessions,
    ListInstructions,
    ListJobRuns,
    ListJobs,
    ListJobTemplates,
    ListMachines,
    ListMemory,
    ListPins,
    ListPolicyRules,
    ListSessions,
    LoadHistory,
    LocalServer,
    LocalServers,
    LogTrimmed,
    LoosenedSetting,
    MachineList,
    MachineSummary,
    McpImportChoice,
    McpImportPreview,
    McpImportServer,
    McpImportValue,
    McpServerSummary,
    McpValueSummary,
    MemoryAccept,
    MemoryEdit,
    MemoryFileDiff,
    MemoryFileEdit,
    MemoryFileEntry,
    MemoryFiles,
    MemoryProposal,
    MemoryProposalDecision,
    MemoryReject,
    MicrosoftConnect,
    MicrosoftDisconnect,
    MicrosoftStatus,
    ModelFallback,
    ModelTested,
    MoveSession,
    OpenArtifact,
    OpenInTerminal,
    OpenResult,
    OpenWorkspace,
    Pair,
    PairingCode,
    PairingCompleted,
    ParseJob,
    PhoneChange,
    PhonePermissionLapsed,
    Ping,
    PlanPinned,
    PlanReview,
    PlanReviewed,
    PolicyRules,
    PolicyRuleSummary,
    PresetReadiness,
    PresetReady,
    PresetRoles,
    PreviewMcpImport,
    PreviewRestoreFiles,
    ProviderRetry,
    ProviderWait,
    Question,
    QuestionAnswer,
    QuestionAnswered,
    QuestionOption,
    QuestionRequest,
    QueuedMessageEntry,
    QueuedMessages,
    ReachServer,
    ReadAloudAudio,
    ReadAloudInfo,
    ReadAloudRequest,
    ReadAloudState,
    ReadArtifactChunk,
    ReconnectMachine,
    RemoteDeviceSummary,
    RemoveMachine,
    RemovePin,
    RemoveQueued,
    RemoveRemoteDevice,
    RemoveRule,
    RenameSession,
    ReplayDone,
    ReplayEvents,
    ResetConfigValue,
    RestoreFileEntry,
    RestoreFiles,
    RestoreGitState,
    RestoreJob,
    RestoreLeftOut,
    ResultFile,
    Resume,
    RetryTurn,
    ReviewPlan,
    RevokePolicyRule,
    RuleActivated,
    RunDiagnostics,
    RunGrokCommand,
    RunJob,
    RunPermissions,
    RunRule,
    RunVerify,
    SaveCharter,
    SaveJob,
    SaveJobTemplate,
    SaveMemory,
    ScanLocalServers,
    ScheduleProposal,
    ScheduleProposalDecision,
    ScreenFrame,
    SearchSessions,
    SendQueued,
    ServerReached,
    SessionGoal,
    SessionJobSource,
    SessionList,
    SessionSearchHit,
    SessionSearchResults,
    SessionState,
    SessionSummary,
    SessionWorktreeInfo,
    SetApiKey,
    SetAwakeOnBattery,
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
    SetRemoteAttach,
    SetSessionPreset,
    SetSessionStar,
    SetSkipAllApprovals,
    SetTier,
    SetTierContextWindow,
    SetTierCredential,
    SetUltracode,
    SetupState,
    SetVoice,
    SetWorkspacePin,
    ShellJobInfo,
    ShellJobs,
    ShellOutput,
    ShowTurnChanges,
    Shutdown,
    SkillStackEntry,
    StartAutonomy,
    StartPairing,
    SteeringAccept,
    SteeringDecision,
    SteeringEdit,
    SteeringFileDiff,
    SteeringProposal,
    SteeringReject,
    SteeringReloaded,
    SteerPoint,
    StopCheck,
    StopCheckItem,
    StopJob,
    StopReadAloud,
    StopTurn,
    StoreRecovered,
    SubmitLineComments,
    SwitchPreset,
    TaskList,
    TaskListItem,
    TestedWindow,
    TestEmail,
    TestModel,
    TierState,
    TierSwitched,
    TodoLoop,
    ToolCall,
    ToolProgress,
    ToolResult,
    Transcribe,
    Transcript,
    TrustWorkspaceConfig,
    TurnCard,
    TurnChanges,
    TurnComplete,
    TurnFailure,
    TurnNeed,
    TurnResumed,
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
    VerifyStarted,
    WindowFix,
    WorkerJobInfo,
    WorkerJobs,
    WorkerResult,
    WorkerRunStarted,
    WorkerStep,
    WorkerStop,
    WorkGoal,
    WorktreeState,
    build_hello_ack,
    build_pair_ok,
)

# TD-5143: one sent file shared by the samples, so a UI test can pull the
# whole file from ``artifact_chunk`` and verify it against ``artifact_ready``.
# Its bytes are "hi" (``data_b64`` "aGk=").
_SENT_ID = "0" * 32
_SENT_SHA256 = hashlib.sha256(b"hi").hexdigest()

_STEERING_DIFF = SteeringFileDiff(
    action="replace",
    path="AGENTS.md",
    diff=(
        "--- a/AGENTS.md\n"
        "+++ b/AGENTS.md\n"
        "@@ -1,3 +1,4 @@\n"
        " # Project\n"
        " \n"
        " - Use uv.\n"
        "+- Run ruff first.\n"
    ),
    before="# Project\n\n- Use uv.\n",
    after="# Project\n\n- Use uv.\n- Run ruff first.\n",
)

FIXTURES = {
    # Client messages
    "hello": Hello(token="test-token-abc", version=1, features=["machines"]),
    "open_workspace": OpenWorkspace(path="/home/user/project"),
    "user_message": UserMessage(session_id="sess-1", content="hello world"),
    # TD-5508: the window's own id, which the daemon confirms once saved.
    "user_message_id": UserMessage(
        session_id="sess-1",
        content="hello world",
        message_id="3f2b8c1e-6a4d-4f7b-9c2e-1d5a7b9e0f13",
    ),
    # TD-5155: the person's choice on a message a restart left held.
    "send_queued": SendQueued(session_id="sess-1", queued_id="q-1"),
    "remove_queued": RemoveQueued(session_id="sess-1", queued_id="q-1"),
    "edit_rule": EditRule(
        session_id="sess-1",
        text="never touch the css folder",
        new_text="never touch the css folder, but for print.css",
    ),
    "remove_rule": RemoveRule(session_id="sess-1", text="never touch the css folder"),
    # TD-5132: the diff view's line comments, sent as one message.
    "submit_line_comments": SubmitLineComments(
        session_id="sess-1",
        comments=[
            LineComment(
                id="c-1",
                path="/home/user/project/src/app.py",
                start_line=4,
                end_line=5,
                body="Use a constant here",
                lines=["x = 3", "y = 3"],
                base_seq=7,
            )
        ],
    ),
    "fork_from": ForkFrom(session_id="sess-1", user_index=0, content="hello again"),
    "retry_turn": RetryTurn(session_id="sess-1"),
    "set_branch": SetBranch(session_id="sess-1", user_index=0, sibling_index=1),
    # TD-5125: "Restore files to here" and the preview it shows first.
    # TD-5131: the composer's chip count for a staged document.
    "extract_attachment": ExtractAttachment(
        session_id="sess-1",
        request_id="att-1",
        attachment=Attachment(name="report.pdf", content_b64="JVBERi0xLjQK"),
    ),
    "preview_restore_files": PreviewRestoreFiles(session_id="sess-1", turn_id="turn-1"),
    "restore_files": RestoreFiles(
        session_id="sess-1",
        turn_id="turn-1",
        plan_id="0123456789abcdef0123",
        include_hand_edited=["notes.md"],
    ),
    # TD-5585: the project's own git state too, and the undo of a restore.
    "restore_files_git": RestoreFiles(
        session_id="sess-1",
        turn_id="turn-1",
        plan_id="0123456789abcdef0123",
        git_state=[""],
        undoes=9,
    ),
    "preview_restore_files_undo": PreviewRestoreFiles(
        session_id="sess-1", turn_id="turn-1", undoes=9
    ),
    # TD-5601: the end of a job shows its result.
    "open_result": OpenResult(session_id="sess-1", path="out/cards.pdf"),
    "open_result_send": OpenResult(session_id="sess-1", path="out/cards.pdf", send=True),
    "show_turn_changes": ShowTurnChanges(session_id="sess-1", turn_id="turn-1"),
    "stop_turn_good_enough": StopTurn(session_id="sess-1", good_enough=True),
    "get_undo_size": GetUndoSize(),
    "reach_server": ReachServer(session_id="sess-1", port=5173),
    "free_up_undo": FreeUpUndo(),
    # TD-1709: additive field on an existing message, so the plain fixture
    # above is also the proof that a client sending none behaves as it did.
    # base64 is the payload because the daemon, not the client, decides
    # whether the bytes are text.
    "user_message_attachments": UserMessage(
        session_id="sess-1",
        content="what does this do?",
        attachments=[
            Attachment(name="notes.md", content_b64="IyBUaXRsZQo="),
            Attachment(name="empty.txt"),
        ],
    ),
    # TD-5112: Send now mid-turn asks to join the running turn.
    "user_message_steer": UserMessage(
        session_id="sess-1", content="Also run the linter", steer=True
    ),
    "approve": Approve(session_id="sess-1", tool_call_id="tc-1"),
    "alert_seen": AlertSeen(ids=["al_0123456789abcdef"]),
    "deny": Deny(session_id="sess-1", tool_call_id="tc-1", reason="not safe"),
    "deny_no_reason": Deny(session_id="sess-1", tool_call_id="tc-1"),
    # TD-5421: the OS notification's buttons say so, for the audit log.
    "approve_from_notification": Approve(
        session_id="sess-1", tool_call_id="tc-1", via="os_notification"
    ),
    "always_allow": AlwaysAllow(session_id="sess-1", tool_call_id="tc-1"),
    # TD-5586: a chat's own choice, and one yes for a whole outside tool.
    "always_allow_tool": AlwaysAllowTool(session_id="sess-1", tool_call_id="tc-4"),
    "set_permissions": SetPermissions(session_id="sess-1", permissions="free"),
    "answer_held_asks": AnswerHeldAsks(
        session_id="sess-1",
        allow=["tc-1"],
        deny=["tc-2"],
        answers={"tc-q": [QuestionAnswer(selected=["Postgres"])]},
    ),
    "answer_question": AnswerQuestion(
        session_id="sess-1",
        tool_call_id="tc-q",
        answers=[
            QuestionAnswer(selected=["Postgres"]),
            QuestionAnswer(selected=["Auth", "Billing"], text="and audit logs"),
        ],
    ),
    "answer_question_declined": AnswerQuestion(
        session_id="sess-1", tool_call_id="tc-q", declined=True
    ),
    # TD-5123: approve the plan as edited, or reject it with feedback.
    "review_plan": ReviewPlan(
        session_id="sess-1",
        tool_call_id="tc-p",
        decision="approve",
        plan="1. Add greet().",
        feedback="keep it small",
    ),
    "review_plan_reject": ReviewPlan(
        session_id="sess-1", tool_call_id="tc-p", decision="reject", feedback="use the logger"
    ),
    "list_policy_rules": ListPolicyRules(session_id="sess-1"),
    "revoke_policy_rule": RevokePolicyRule(session_id="sess-1", tool="shell", args="rm *"),
    # TD-5113: the hash the trust card showed. A placeholder, not a real file's.
    "trust_workspace_config": TrustWorkspaceConfig(
        session_id="sess-1", sha256="0" * 64, trust=True
    ),
    "set_skip_all_approvals": SetSkipAllApprovals(enabled=True),
    "set_load_global_memory": SetLoadGlobalMemory(enabled=True),
    "set_coworker": SetCoworker(enabled=True),
    "set_awake_on_battery": SetAwakeOnBattery(enabled=True),
    "set_closed_space": SetClosedSpace(enabled=True, websites=["pypi.org", "registry.npmjs.org"]),
    "set_voice": SetVoice(enabled=True),
    "transcribe": Transcribe(audio_b64="AAAA", mime="audio/webm"),
    "install_read_aloud": InstallReadAloud(),
    "read_aloud": ReadAloudRequest(id="1-0", text="The build is done."),
    "stop_read_aloud": StopReadAloud(),
    "set_email_notify": SetEmailNotify(
        enabled=True,
        method="smtp",
        host="smtp.example.com",
        port=587,
        security="starttls",
        username="desk",
        from_address="desk@example.com",
        password=None,
    ),
    "test_email": TestEmail(to="owner@example.com"),
    # TD-5203: Settings → Configuration.
    "get_config_editor": GetConfigEditor(),
    "set_config_value": SetConfigValue(
        path=["workflow", "max_parallel"], value=4, version="0123456789abcdef"
    ),
    "set_config_value_item": SetConfigValue(
        path=["hooks", "after_write", 0],
        value={"command": ["ruff", "format"], "match": ["*.py"]},
        version="0123456789abcdef",
    ),
    "reset_config_value": ResetConfigValue(path=["search", "max_results"]),
    "github_connect": GithubConnect(),
    "github_disconnect": GithubDisconnect(),
    "microsoft_connect": MicrosoftConnect(),
    "microsoft_disconnect": MicrosoftDisconnect(),
    "google_connect": GoogleConnect(),
    "google_disconnect": GoogleDisconnect(),
    "set_cu_indicators": SetCuIndicators(glow=True, agent_cursor=True, show_on_real_display=False),
    "set_cu_policy": SetCuPolicy(
        enabled=True,
        mode="background",
        unhide_on_finish=True,
        denied_apps=["1Password"],
    ),
    "set_judgments": SetJudgments(
        verification=True,
        semantic_breaker=True,
        candidate_selection=False,
        confidence_threshold=0.6,
        max_state_chars=2000,
        backend="typesafe",
    ),
    "set_workspace_pin": SetWorkspacePin(path="/home/user/project", pinned=True),
    "resume": Resume(session_id="sess-1"),
    "cancel": Cancel(session_id="sess-1"),
    "run_verify": RunVerify(session_id="sess-1"),
    "deny_verify": DenyVerify(session_id="sess-1"),
    "attach": Attach(session_id="sess-1", from_seq=5),
    "detach": Detach(session_id="sess-1"),
    "set_tier": SetTier(session_id="sess-1", tier="brain"),
    "set_effort": SetEffort(session_id="sess-1", effort="max"),
    # TD-5195: the Ultracode switch, beside Fast.
    "set_ultracode": SetUltracode(session_id="sess-1", on=True),
    "set_plan": SetPlan(session_id="sess-1", on=True),
    "set_session_preset": SetSessionPreset(session_id="sess-1", name="budget"),
    "get_instruction_stack": GetInstructionStack(session_id="sess-1"),
    "get_hooks": GetHooks(session_id="sess-1"),
    "list_instructions": ListInstructions(workspace_path="/home/user/project"),
    "list_commands": ListCommands(workspace_path="/home/user/project"),
    "list_memory": ListMemory(workspace_path="/home/user/project"),
    "save_memory": SaveMemory(
        workspace_path="/home/user/project",
        path="MEMORY.md",
        content="durable: ruff\n",
    ),
    "create_rule": CreateRule(workspace_path="/home/user/project", name="api"),
    "get_charter": GetCharter(workspace_path="/home/user/project"),
    "save_charter": SaveCharter(
        workspace_path="/home/user/project",
        charter={
            "objective": "Ship the CSV importer end to end.",
            "definition_of_done": ["cargo test passes"],
            "source_of_truth": ["docs/spec.md"],
            "boundary": {
                "writable_paths": ["src/**", "tests/**"],
                "allowed_commands": ["cargo"],
                "network": "deny",
            },
            "caps": {
                "spend_usd": 25.0,
                "wall_clock_hours": 8.0,
                "max_iterations": 200,
            },
            "stop_conditions": ["any Class C decision"],
        },
        notes="Human context.",
    ),
    "start_autonomy": StartAutonomy(
        workspace_path="/home/user/project",
        charter={
            "objective": "Ship the CSV importer end to end.",
            "definition_of_done": ["cargo test passes"],
            "source_of_truth": ["docs/spec.md"],
            "boundary": {
                "writable_paths": ["src/**", "tests/**"],
                "allowed_commands": ["cargo"],
                "network": "deny",
            },
            "caps": {
                "spend_usd": 25.0,
                "wall_clock_hours": 8.0,
                "max_iterations": 200,
            },
            "stop_conditions": ["any Class C decision"],
        },
        notes="Human context.",
    ),
    "list_pins": ListPins(workspace_path="/home/user/project"),
    "search_sessions": SearchSessions(query="date parser", limit=50),
    "add_pin": AddPin(workspace_path="/home/user/project", path="src/app.ts"),
    "remove_pin": RemovePin(workspace_path="/home/user/project", path="src/app.ts"),
    "memory_accept": MemoryAccept(session_id="sess-1", proposal_id="mp-1"),
    "memory_edit": MemoryEdit(
        session_id="sess-1",
        proposal_id="mp-1",
        files=[MemoryFileEdit(path=".tst/memory/MEMORY.md", content="durable: ruff\n")],
    ),
    "memory_reject": MemoryReject(session_id="sess-1", proposal_id="mp-1"),
    # TD-5140: the user's decision on an agent-proposed steering edit.
    "steering_accept": SteeringAccept(session_id="sess-1", proposal_id="sp-1"),
    "steering_edit": SteeringEdit(
        session_id="sess-1", proposal_id="sp-1", content="# Project\n\n- Run ruff first.\n"
    ),
    "steering_reject": SteeringReject(session_id="sess-1", proposal_id="sp-1"),
    "end_session": EndSession(session_id="sess-1"),
    "shutdown": Shutdown(),
    # Before a deploy restart (TD-5023); 0/0 releases the hold.
    "drain": Drain(timeout_s=120, hold_s=120),
    "drain_release": Drain(timeout_s=0, hold_s=0),
    "list_sessions": ListSessions(),
    # Session lifecycle (TD-1715): archive/restore, delete, move to project.
    "archive_session": ArchiveSession(session_id="sess-1"),
    "unarchive_session": ArchiveSession(session_id="sess-1", archived=False),
    "set_session_star": SetSessionStar(session_id="sess-1"),
    "unstar_session": SetSessionStar(session_id="sess-1", starred=False),
    "delete_session": DeleteSession(session_id="sess-1"),
    "move_session": MoveSession(session_id="sess-1", workspace_path="/home/user/other"),
    "rename_session": RenameSession(session_id="sess-1", title="My name"),
    "rename_session_restore": RenameSession(session_id="sess-1", title=""),
    # TD-5126: no action asks the daemon; an unchanged worktree just goes.
    "close_worktree": CloseWorktree(session_id="sess-1"),
    "close_worktree_merge": CloseWorktree(session_id="sess-1", action="merge"),
    "close_worktree_unchecked": CloseWorktree(
        session_id="sess-1", action="merge", files=["src/app.ts"], skip_check=True
    ),
    # Onboarding (TD-1101 first-run wizard)
    "get_setup_state": GetSetupState(),
    "set_api_key": SetApiKey(api_key="sk-or-test-key"),
    "delete_api_key": DeleteApiKey(),
    "validate_api_key": ValidateApiKey(),
    # "Add a model" walkthrough (TD-5172)
    "list_endpoint_models": ListEndpointModels(
        base_url="https://api.example.com/v1", api_key="sk-test-key"
    ),
    # "Find models on this computer" (TD-5180)
    "scan_local_servers": ScanLocalServers(),
    "add_model": AddModel(
        label="My model",
        description="General coding and chat",
        base_url="https://api.example.com/v1",
        slug="vendor/model-a",
        credential="openrouter",
        context_window=128000,
    ),
    "test_model": TestModel(),
    "set_preset": SetPreset(name="tst-default"),
    # TD-5237: copy, relabel and remove a catalog entry
    "duplicate_preset": DuplicatePreset(source="tst-default", label="My copy"),
    "set_preset_label": SetPresetLabel(
        name="tst-default", label="House model", description="General coding and chat"
    ),
    "delete_preset": DeletePreset(name="budget"),
    "check_presets": CheckPresets(),
    # TD-5241: the roles of the entry Settings → Model is editing
    "get_preset_roles": GetPresetRoles(name="budget"),
    # TD-5235: this chat, the model new chats use, or both
    "switch_preset": SwitchPreset(name="budget", session_id="sess-1", make_default=True),
    # TD-5258: put the Grok CLI on the model list
    "add_grok_preset": AddGrokPreset(),
    "set_engine": SetEngine(kind="grok"),
    "set_grok_mode": SetGrokMode(session_id="sess-1", mode="plan"),
    "run_grok_command": RunGrokCommand(session_id="sess-1", name="compact", argument="keep tests"),
    "list_grok_sessions": ListGrokSessions(),
    "open_in_terminal": OpenInTerminal(session_id="sess-1"),
    "approve_grok_plan": ApproveGrokPlan(session_id="sess-1", comment="go"),
    "list_grok_extensions": ListGrokExtensions(),
    "set_credential": SetCredential(name="Local"),
    "delete_credential": DeleteCredential(credential="local"),
    "set_tier_credential": SetTierCredential(preset="local", tier="brain", credential="local"),
    "set_mcp_server": SetMcpServer(
        id="example",
        transport="stdio",
        command=["python", "-m", "some_mcp"],
        enabled=True,
    ),
    "delete_mcp_server": DeleteMcpServer(id="example"),
    # TD-5110: the value is a placeholder, never a real token.
    "set_mcp_secret": SetMcpSecret(
        server_id="example", target="env", name="GITHUB_TOKEN", value="placeholder-value"
    ),
    "delete_mcp_secret": DeleteMcpSecret(server_id="example", target="env", name="GITHUB_TOKEN"),
    # Diagnostics (TD-1104 doctor)
    "run_diagnostics": RunDiagnostics(),
    # Usage and cost (TD-1706)
    "get_usage": GetUsage(),
    "export_usage": ExportUsage(format="csv"),
    # TD-5421: the Audit view's pages and export, loopback-only.
    "get_audit_rows": GetAuditRows(
        filters=AuditFilters(
            kinds=["tool_call", "approval"],
            decision_class="C",
            approver="phone",
            allowed_by="git",
            since=1_786_000_000.0,
        ),
        cursor='[1786000000.5,"audit.db","tool_call",7]',
        page_size=50,
    ),
    "export_audit": ExportAudit(format="csv", filters=AuditFilters(session_id="sess-1")),
    # Artifacts (TD-3201): list/open on the wire; record is a daemon API.
    "list_artifacts": ListArtifacts(session_id="sess-1"),
    "open_artifact": OpenArtifact(session_id="sess-1", artifact_id="art-1"),
    # TD-5143: bytes of a sent file, by id; never a path.
    "read_artifact_chunk": ReadArtifactChunk(
        session_id="sess-1", artifact_id=_SENT_ID, offset=0, length=CHUNK_MAX
    ),
    "design_hit_test": DesignHitTest(session_id="sess-1", x=12.0, y=34.0),
    "check_cu_permissions": CheckCuPermissions(),
    "set_cu_kill": SetCuKill(killed=True),
    "set_remote_attach": SetRemoteAttach(enabled=True),
    # Phone pairing (TD-5014). `pair` is a first frame like `hello`.
    "pair": Pair(code="ABCD2345", device_name="Pixel", version=1),
    # A hub pairing with another computer (TD-5015).
    "pair_machine": Pair(code="ABCD2345", device_name="desk", version=1, kind="machine"),
    "start_pairing": StartPairing(),
    "cancel_pairing": CancelPairing(),
    "remove_remote_device": RemoveRemoteDevice(device_id="dev_0123456789ab"),
    # Pasted MCP JSON (TD-5253). The text here holds no token.
    "preview_mcp_import": PreviewMcpImport(text='{"mcpServers": {"files": {"command": "uvx"}}}'),
    "import_mcp_servers": ImportMcpServers(
        text='{"mcpServers": {"files": {"command": "uvx"}}}',
        servers=[McpImportChoice(source_name="files", id="files")],
    ),
    "dismiss_schedule_proposal": DismissScheduleProposal(
        session_id="sess-1", proposal_id="sp_0123456789ab"
    ),
    "worker_stop": WorkerStop(session_id="sess-1", worker_id="w-1"),
    # What a paired phone may change (TD-5279): on for an hour.
    "set_phone_permission": SetPhonePermission(
        capability="mcp_servers", enabled=True, expires_in_seconds=3600
    ),
    # Full trust for one paired device (TD-5441). Loopback only.
    "set_device_trust": SetDeviceTrust(device_id="dev_0123456789ab", full_trust=True),
    # Other computers (TD-5015). Loopback only; the code is a placeholder.
    "add_machine": AddMachine(link="tstdesk://pair?h=100.64.1.5&p=39079&c=ABCD2345&n=tower"),
    "add_machine_address": AddMachine(host="100.64.1.5", port=39079, code="ABCD-2345"),
    "remove_machine": RemoveMachine(machine="mch_0123456789ab"),
    "list_machines": ListMachines(),
    "reconnect_machine": ReconnectMachine(machine="mch_0123456789ab"),
    # Daemon events
    "session_state": SessionState(session_id="sess-1", state="running", engine="native", seq=2),
    "conversation_reset": ConversationReset(
        session_id="sess-1",
        user_index=0,
        sibling_index=1,
        sibling_count=2,
        content="hello again",
        seq=2,
    ),
    "attachment_extracted": AttachmentExtracted(
        session_id="sess-1",
        request_id="att-1",
        name="report.pdf",
        kind="pdf",
        units=3,
        text_bytes=5120,
        tokens=1280,
    ),
    "attachment_extracted_refused": AttachmentExtracted(
        session_id="sess-1",
        request_id="att-2",
        name="scan.pdf",
        error_code="attachment_no_text",
        message="scan.pdf has no text to read.",
    ),
    "files_restore_preview": FilesRestorePreview(
        session_id="sess-1",
        turn_id="turn-1",
        plan_id="0123456789abcdef0123",
        files=[
            RestoreFileEntry(path="src/app.py", change="modify"),
            RestoreFileEntry(path="src/new.py", change="delete"),
            RestoreFileEntry(path="notes.md", change="modify", hand_edited=True),
            RestoreFileEntry(path="old.txt", change="recreate"),
        ],
        diff=(
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n"
        ),
        diff_truncated=False,
    ),
    "result_file": ResultFile(
        session_id="sess-1", path="out/cards.pdf", full_path="/home/dev/recipes/out/cards.pdf"
    ),
    "result_file_copy": ResultFile(
        session_id="sess-1",
        path="site/index.html",
        file=ArtifactEntry(
            artifact_id="0123456789abcdef0123456789abcdef",
            title="index.html",
            mime="text/html",
            path="artifacts/0123456789abcdef0123456789abcdef",
            kind="sent_file",
            name="index.html",
            size=2048,
            sha256="a" * 64,
            tool_call_id="",
        ),
        whole=False,
    ),
    "turn_changes": TurnChanges(
        session_id="sess-1",
        turn_id="turn-1",
        files=[
            ChangedFile(path="cards.html", change="added"),
            ChangedFile(path="notes.md", change="changed", also=True),
            ChangedFile(path="out/cards.pdf", change="added", unseen="text"),
            ChangedFile(path=".env", change="changed", by="hand", unseen="keys"),
        ],
        diff=(
            "diff --git a/cards.html b/cards.html\n"
            "--- /dev/null\n+++ b/cards.html\n@@ -0,0 +1 @@\n+<h1>Pancakes</h1>\n"
        ),
    ),
    "files_restore_preview_empty": FilesRestorePreview(
        session_id="sess-1", turn_id="turn-2", plan_id="none"
    ),
    # TD-5585: from the undo store, which also knows commands and other chats.
    "files_restore_preview_project": FilesRestorePreview(
        session_id="sess-1",
        turn_id="turn-1",
        plan_id="fedcba98765432100123",
        covers="project",
        files=[
            RestoreFileEntry(path="src/app.py", change="modify", by="this"),
            RestoreFileEntry(path="out/a.txt", change="delete", by="this", by_command=True),
            RestoreFileEntry(
                path="docs/intro.md", change="modify", by="this", by_command=True, keeps_others=True
            ),
            RestoreFileEntry(
                path="shared.txt",
                change="modify",
                hand_edited=True,
                by="other_chat",
                by_command=True,
                chats=["sess-2"],
            ),
            RestoreFileEntry(path="notes.md", change="modify", hand_edited=True, by="hand"),
            RestoreFileEntry(
                path=".env", change="modify", hand_edited=True, by="unsure", name_only=True
            ),
            RestoreFileEntry(
                path="film.mp4",
                change="modify",
                hand_edited=True,
                by="this",
                by_command=True,
                lost="lost",
            ),
        ],
        diff=(
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n"
        ),
        not_covered=[
            RestoreLeftOut(path="node_modules", why="tool"),
            RestoreLeftOut(path="secret.txt", why="read"),
        ],
        git_state=[RestoreGitState(branch="main", branch_now="feature", commits=2)],
    ),
    "files_restored_undo": FilesRestored(
        session_id="sess-1",
        turn_id="turn-1",
        restored=["src/app.py", "docs/intro.md"],
        removed=["out/a.txt"],
        left_alone=["shared.txt", "notes.md", ".env"],
        root="/home/me/project",
        not_done=[RestoreLeftOut(path="table.xlsx", why="in_use")],
        git_state=[""],
        undo_point=41,
        seq=9,
    ),
    "server_reached": ServerReached(session_id="sess-1", port=5173, at=40123),
    "undo_size": UndoSize(size_bytes=1_288_490_189),
    "undo_size_freed": UndoSize(size_bytes=0, freed_bytes=1_288_490_189),
    "files_restored": FilesRestored(
        session_id="sess-1",
        turn_id="turn-1",
        restored=["src/app.py", "old.txt"],
        removed=["src/new.py"],
        left_alone=["notes.md"],
        lfs_pointers=[],
        root="/home/me/project",
        seq=9,
    ),
    "session_state_paused": SessionState(
        session_id="sess-1",
        state="paused",
        reason="spend cap exceeded: $0.0205 >= $0.01",
        seq=2,
    ),
    "user_turn": UserTurn(
        session_id="sess-1",
        turn_id="turn-1",
        content="Fix the tests",
        seq=3,
    ),
    # TD-5112: a message sent mid-turn, handed to that turn after a batch.
    "user_turn_steer": UserTurn(
        session_id="sess-1",
        turn_id="turn-2",
        content="Also run the linter",
        steer=SteerPoint(turn_id="turn-1", step=2, after_tool_call_ids=["tc-1", "tc-2"]),
        seq=9,
    ),
    # TD-5132: a turn that carried the diff view's line comments.
    "user_turn_line_comments": UserTurn(
        session_id="sess-1",
        turn_id="turn-4",
        content="Review comments on your changes (1 comment).",
        line_comments=[
            LineCommentAnchor(
                id="c-1",
                path="/home/user/project/src/app.py",
                start_line=4,
                end_line=5,
                body="Use a constant here",
                base_seq=7,
            )
        ],
        seq=12,
    ),
    # TD-5118: a tst run turn echoes the permissions it runs under.
    "user_turn_run_permissions": UserTurn(
        session_id="sess-1",
        turn_id="turn-3",
        content="Run the tests",
        run_permissions=RunPermissions(
            allow=[RunRule(tool="shell", args="npm test*")],
            deny=[RunRule(tool="fs_write")],
            on_ask="deny_and_continue",
        ),
        seq=12,
    ),
    "user_message_accepted": UserMessageAccepted(
        session_id="sess-1", message_id="3f2b8c1e-6a4d-4f7b-9c2e-1d5a7b9e0f13"
    ),
    "replay_done": ReplayDone(session_id="sess-1", seq=12, message_ids=True),
    # TD-5578: the second event is the pieces 11 and 12 of one answer.
    "replay_events": ReplayEvents(
        session_id="sess-1",
        first_seq=10,
        seq=12,
        events=[
            UserTurn(session_id="sess-1", turn_id="turn-3", content="Hi", seq=10).model_dump(
                mode="json"
            ),
            AssistantDelta(session_id="sess-1", delta="Hello there.", seq=12).model_dump(
                mode="json"
            ),
        ],
    ),
    # TD-5155: messages a restart left held, whole each time.
    "queued_messages": QueuedMessages(
        session_id="sess-1",
        messages=[
            QueuedMessageEntry(queued_id="q-1", content="Also check b.txt"),
            QueuedMessageEntry(
                queued_id="q-2",
                content="Look at this\n\n[Images attached: shot.png (2048 bytes)]",
                images_dropped=1,
            ),
        ],
        seq=4,
    ),
    "assistant_delta": AssistantDelta(session_id="sess-1", delta="Hello ", seq=3),
    "assistant_reasoning": AssistantReasoning(session_id="sess-1", delta="Let me think", seq=3),
    # TD-5159: a model response's text carries its id, and a stall withdraws it.
    "assistant_delta_response": AssistantDelta(
        session_id="sess-1", delta="The fix is ", response_id="resp-1", seq=3
    ),
    "assistant_retract": AssistantRetract(
        session_id="sess-1", response_id="resp-1", reason="stream_stalled", seq=4
    ),
    # An answer that is only a line for the app goes, and the reply before it stands.
    "assistant_retract_goal_met": AssistantRetract(
        session_id="sess-1", response_id="resp-2", reason="goal_met", seq=5
    ),
    "tool_call": ToolCall(
        session_id="sess-1",
        tool_call_id="tc-1",
        name="fs_read",
        arguments={"path": "test.txt"},
        seq=4,
        decision_class="B",
    ),
    "tool_result": ToolResult(
        session_id="sess-1",
        tool_call_id="tc-1",
        status="success",
        output="file content",
        seq=5,
    ),
    "tool_result_truncated": ToolResult(
        session_id="sess-1",
        tool_call_id="tc-1",
        status="error",
        output="too long",
        seq=6,
        truncated=True,
    ),
    "tool_result_diff": ToolResult(
        session_id="sess-1",
        tool_call_id="tc-1",
        status="success",
        output="wrote 12 bytes; overwrote test.txt",
        seq=7,
        diff="--- a/test.txt\n+++ b/test.txt\n@@ -1 +1 @@\n-old line\n+new line",
    ),
    "tool_result_read_only": ToolResult(
        session_id="sess-1",
        tool_call_id="tc-1",
        status="success",
        output="exit 0",
        seq=8,
        allowed_by=["git log", "head"],
    ),
    "tool_result_delegate": ToolResult(
        session_id="sess-1",
        tool_call_id="tc-9",
        status="success",
        output="animals.md names one animal pair.",
        seq=9,
        transcript=[
            WorkerStep(kind="task", text="Which pair is in animals.md?"),
            WorkerStep(kind="tool_call", text='{"path": "animals.md"}', tool="fs_read"),
            WorkerStep(
                kind="tool_result",
                text="pair: zebra-quokka-7731",
                tool="fs_read",
                status="success",
            ),
            WorkerStep(kind="reply", text="animals.md names one animal pair."),
        ],
    ),
    "tool_result_after_write": ToolResult(
        session_id="sess-1",
        tool_call_id="tc-1",
        status="success",
        output="wrote 9 bytes; created a.py\n\n[after-write hook `ruff check` failed: exit 1]",
        seq=10,
        hooks=[
            AfterWriteRun(
                name="ruff format", status="passed", exit_code=0, duration_ms=120, changed=True
            ),
            AfterWriteRun(name="ruff check", status="failed", exit_code=1, duration_ms=310),
        ],
    ),
    "tool_result_denied": ToolResult(
        session_id="sess-1",
        tool_call_id="tc-1",
        status="error",
        output="Denied by user: not safe",
        seq=20,
        error_code="approval_denied",
    ),
    "question_request": QuestionRequest(
        session_id="sess-1",
        tool_call_id="tc-q",
        questions=[
            Question(
                question="Which database?",
                header="Database",
                options=[
                    QuestionOption(label="Postgres", description="Already in docker-compose"),
                    QuestionOption(label="SQLite"),
                ],
            ),
            Question(
                question="Which features first?",
                options=[
                    QuestionOption(label="Auth"),
                    QuestionOption(label="Billing"),
                    QuestionOption(label="Search"),
                ],
                multi_select=True,
            ),
        ],
        seq=7,
    ),
    "question_answered": QuestionAnswered(
        session_id="sess-1",
        tool_call_id="tc-q",
        outcome="answered",
        answers=[
            QuestionAnswer(selected=["Postgres"]),
            QuestionAnswer(selected=["Auth", "Billing"], text="and audit logs"),
        ],
        seq=8,
    ),
    "question_answered_declined": QuestionAnswered(
        session_id="sess-1", tool_call_id="tc-q", outcome="declined", seq=8
    ),
    # TD-5123: read-only plan mode ends with a plan the person reviews.
    "plan_review": PlanReview(
        session_id="sess-1",
        tool_call_id="tc-p",
        plan="## Plan\n1. Add greet() to src/app.py.\n2. Test it.",
        seq=9,
    ),
    "plan_reviewed": PlanReviewed(
        session_id="sess-1",
        tool_call_id="tc-p",
        outcome="approved",
        plan="1. Add greet().",
        edited=True,
        feedback="keep it small",
        seq=11,
    ),
    "plan_reviewed_rejected": PlanReviewed(
        session_id="sess-1",
        tool_call_id="tc-p",
        outcome="rejected",
        feedback="use the logger",
        seq=11,
    ),
    "plan_pinned": PlanPinned(session_id="sess-1", plan="1. Add greet().", seq=10),
    "plan_pinned_open": PlanPinned(session_id="sess-1", plan="1. Add greet().", open=True, seq=10),
    "approval_request": ApprovalRequest(
        session_id="sess-1",
        tool_call_id="tc-1",
        tool_name="fs_write",
        arguments={"path": "test.txt"},
        decision_class="C",
        summary="Write to test.txt",
        reason="decision class C requires approval",
        seq=8,
    ),
    "approval_request_always_allow": ApprovalRequest(
        session_id="sess-1",
        tool_call_id="tc-2",
        tool_name="shell",
        arguments={"command": "npm test"},
        decision_class="B",
        summary="Run `npm test`",
        reason="decision class B requires approval",
        proposed_always_allow=PolicyRuleSummary(
            tool="shell", args="npm test", effect="auto", exact="npm test"
        ),
        seq=9,
    ),
    # TD-5586: an outside tool's card offers the whole tool beside this one call.
    "approval_request_allow_tool": ApprovalRequest(
        session_id="sess-1",
        tool_call_id="tc-4",
        tool_name="mcp__notes__add",
        arguments={"title": "Monday"},
        decision_class="B",
        summary="Call mcp__notes__add",
        reason="decision class B requires approval",
        proposed_always_allow=PolicyRuleSummary(
            tool="mcp__notes__add", args='{"title": "Monday"}', effect="auto"
        ),
        proposed_allow_tool=PolicyRuleSummary(tool="mcp__notes__add", args="**", effect="auto"),
        seq=10,
    ),
    # TD-5611: the answer, before the call runs.
    "approval_answered": ApprovalAnswered(
        session_id="sess-1", tool_call_id="tc-2", outcome="approved", seq=10
    ),
    "asks_waiting": AsksWaiting(
        session_id="sess-1",
        asks=[
            HeldAsk(
                id="tc-1",
                kind="call",
                tool_name="shell",
                summary="Run `npm publish`",
                reason="decision class C requires approval",
                decision_class="C",
                arguments={"command": "npm publish"},
            ),
            HeldAsk(
                id="tc-q",
                kind="question",
                tool_name="ask_user",
                summary="Which database?",
                questions=[
                    Question(
                        question="Which database?",
                        options=[QuestionOption(label="Postgres"), QuestionOption(label="SQLite")],
                    )
                ],
            ),
        ],
        seq=12,
    ),
    "asks_answered": AsksWaiting(session_id="sess-1", asks=[], seq=13),
    "chat_permissions": ChatPermissionsChanged(session_id="sess-1", permissions="free", seq=11),
    # TD-5471: a signed-in site's card offers its own Always allow.
    "approval_request_site": ApprovalRequest(
        session_id="sess-1",
        tool_call_id="tc-3",
        tool_name="browser_click",
        arguments={"x": 10, "y": 20},
        decision_class="B",
        summary="Call browser_click",
        reason="The model wants to act on google.com, where you are signed in.",
        always_allow_label="Always allow on google.com",
        seq=10,
    ),
    # TD-5472: saved browser logins, for Settings. Never a password.
    "browser_logins_list": BrowserLoginsList(),
    "browser_logins_import": BrowserLoginsImport(path="/Users/me/Downloads/Passwords.csv"),
    "browser_login_remove": BrowserLoginRemove(site="google.com", username="me@example.com"),
    "browser_import_file_delete": BrowserImportFileDelete(path="/Users/me/Downloads/Passwords.csv"),
    "browser_logins": BrowserLogins(
        logins=[
            BrowserLoginRow(
                site="google.com", url="https://accounts.google.com/", username="me@example.com"
            )
        ],
        imported=1,
        skipped=0,
        import_path="/Users/me/Downloads/Passwords.csv",
    ),
    "browser_import_file_deleted": BrowserImportFileDeleted(
        path="/Users/me/Downloads/Passwords.csv", ok=True
    ),
    "decision_logged": DecisionLogged(
        session_id="sess-1",
        decision_class="A",
        what="Formatted file",
        why="Ruff format",
        commit="abc123",
        seq=9,
    ),
    "checkpoint_notice": CheckpointNotice(
        session_id="sess-1",
        code="dirty_baseline",
        message="This workspace has uncommitted changes.",
        seq=10,
    ),
    "verify_started": VerifyStarted(session_id="sess-1", seq=10),
    "verify_result": VerifyResult(
        session_id="sess-1",
        verdict="pass",
        summary="Diff matches the tests.",
        cost=0.002,
        pending=False,
        seq=10,
    ),
    "cost_update": CostUpdate(
        session_id="sess-1",
        turn_cost=0.05,
        session_cost=0.50,
        total_cost=1.20,
        classifier_cost=0.01,
        cost_by_tier={"brain": 0.40, "worker": 0.10},
        seq=11,
    ),
    "boundary_update": BoundaryUpdate(
        session_id="sess-1",
        writable_paths=["src/**", "tests/**"],
        allowed_commands=["cargo", "git"],
        network="deny",
        spend_usd=25.0,
        wall_clock_hours=8.0,
        max_iterations=200,
        source="defaults",
        seq=12,
    ),
    # TD-5113: a repo config that loosens settings, not yet trusted.
    "boundary_update_config_trust": BoundaryUpdate(
        session_id="sess-1",
        writable_paths=["**"],
        allowed_commands=[],
        network="deny",
        spend_usd=25.0,
        wall_clock_hours=8.0,
        max_iterations=200,
        source="defaults — workspace config not trusted yet",
        config_trust=ConfigTrust(
            state="pending",
            sha256="0" * 64,
            loosened=[
                LoosenedSetting(
                    key="policy.rules", value="shell: npm * → auto", default="ask (class B and C)"
                ),
                LoosenedSetting(key="boundary.network", value="registry.npmjs.org", default="deny"),
            ],
        ),
        seq=12,
    ),
    "turn_complete": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="worker",
        duration=2.5,
        seq=12,
    ),
    "turn_complete_failed": TurnComplete(
        session_id="sess-1",
        tokens=0,
        cost=0.0,
        tier="brain",
        duration=0.4,
        failed=True,
        error_code="auth_failed",
        failure=TurnFailure(
            detail="Authentication failed.",
            raw='{"error":{"message":"invalid key"}}',
            model="test-brain-slug",
            host="mock.local",
            credential="mock",
        ),
        seq=13,
    ),
    "turn_complete_needs_you": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="needs_you",
        needs=[
            TurnNeed(kind="blocked", text="Deploy the page", reason="No login for the host"),
            TurnNeed(kind="check", text="npm test", reason="exited with code 1"),
        ],
        card=TurnCard(state="needs_you", line="Which login is for the host?", more=1),
        seq=14,
    ),
    "turn_complete_unchecked": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="unchecked",
        needs=[TurnNeed(kind="unsettled", text="npm test", reason="exited with code 1")],
        card=TurnCard(state="not_finished", line="A test still fails, so it may not work."),
        seq=14,
    ),
    "turn_complete_dropped": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="checked",
        needs=[
            TurnNeed(
                kind="dropped",
                text="Rename the parser module",
                reason="No caller uses the old name",
            )
        ],
        card=TurnCard(state="done", line="One part was left out."),
        seq=14,
    ),
    "turn_complete_left_open": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="unchecked",
        needs=[
            TurnNeed(kind="unclear", text="The agent did not say whether the goal is met"),
            TurnNeed(kind="left", text="The approved plan", reason="1. Write page.html."),
        ],
        card=TurnCard(state="not_finished", line='Some of it is left. Write "continue" to go on.'),
        seq=14,
    ),
    "turn_complete_short": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="unchecked",
        needs=[
            TurnNeed(
                kind="short",
                text="Write the footer",
                reason="Fell short: the phone number is missing",
            )
        ],
        card=TurnCard(state="not_finished", line='Some of it is left. Write "continue" to go on.'),
        seq=14,
    ),
    "turn_complete_changed": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="unchecked",
        needs=[TurnNeed(kind="changed", text="CHANGELOG.md")],
        card=TurnCard(state="unchecked", line="CHANGELOG.md was changed after the last test."),
        seq=14,
    ),
    "turn_complete_from_before": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="checked",
        before=[
            TurnNeed(kind="unsettled", text="npm test", reason="exited with code 1"),
            TurnNeed(kind="blocked", text="Deploy the page", reason="No login for the host"),
        ],
        card=TurnCard(state="done", line="An older test still fails."),
        seq=14,
    ),
    "turn_complete_not_run": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        not_run="Not run: npm run deploy",
        seq=14,
    ),
    "turn_complete_result": TurnComplete(
        session_id="sess-1",
        tokens=1500,
        cost=0.03,
        tier="brain",
        duration=2.5,
        outcome="checked",
        card=TurnCard(state="done"),
        result=["out/cards.pdf"],
        changed=[
            ChangedFile(path="cards.html", change="added"),
            ChangedFile(path="out/cards.pdf", change="added"),
        ],
        changed_count=2,
        turn_id="turn-1",
        undo_point=7,
        seq=14,
    ),
    "turn_retried": TurnRetried(session_id="sess-1", turn_id="turn-1", seq=14),
    "turn_resumed": TurnResumed(session_id="sess-1", turn_id="turn-1", seq=14),
    "provider_retry": ProviderRetry(
        session_id="sess-1", attempt=2, of=4, code="connection_error", seq=15
    ),
    "provider_retry_waiting": ProviderRetry(
        session_id="sess-1",
        attempt=4,
        of=4,
        code="connection_error",
        waiting=ProviderWait(
            failure="The model server isn't answering (503: busy).",
            since=datetime(2026, 8, 13, 9, 30, tzinfo=UTC),
            next_try=datetime(2026, 8, 13, 9, 34, tzinfo=UTC),
            tries=3,
        ),
        seq=16,
    ),
    "tier_state": TierState(
        session_id="sess-1",
        tier="brain",
        override=None,
        model_slugs={
            "brain": "test-brain-slug",
            "worker": "test-worker-slug",
            "validator": "test-validator-slug",
        },
        preset="test",
        hosts={
            "brain": "mock.local",
            "worker": "mock.local",
            "validator": "mock.local",
        },
        vision=False,
        seq=18,
    ),
    "tier_state_override": TierState(
        session_id="sess-1",
        tier="validator",
        override="validator",
        model_slugs={
            "brain": "test-brain-slug",
            "worker": "test-worker-slug",
            "validator": "test-validator-slug",
        },
        preset="test",
        hosts={
            "brain": "mock.local",
            "worker": "mock.local",
            "validator": "mock.local",
        },
        seq=19,
    ),
    "tier_state_plan": TierState(
        session_id="sess-1",
        tier="brain",
        override=None,
        model_slugs={
            "brain": "test-brain-slug",
            "worker": "test-worker-slug",
            "validator": "test-validator-slug",
        },
        preset="test",
        hosts={
            "brain": "mock.local",
            "worker": "mock.local",
            "validator": "mock.local",
        },
        plan=True,
        seq=20,
    ),
    # TD-5195: Ultracode on, on a daemon that has the switch.
    "tier_state_ultracode": TierState(
        session_id="sess-1",
        tier="brain",
        override=None,
        model_slugs={
            "brain": "test-brain-slug",
            "worker": "test-worker-slug",
            "validator": "test-validator-slug",
        },
        preset="test",
        hosts={
            "brain": "mock.local",
            "worker": "mock.local",
            "validator": "mock.local",
        },
        effort="high",
        ultracode=True,
        ultracode_available=True,
        seq=23,
    ),
    # TD-1716 liveness frame: no session, no seq — deliberately unlike
    # every other daemon→client frame, which is the point of the fixture.
    "ping": Ping(),
    "error": Error(code="test", message="fail", seq=13),
    "error_with_session": Error(session_id="sess-1", code="test", message="fail", seq=14),
    # TD-5508: a refused send names itself.
    "error_message_id": Error(
        session_id="sess-1",
        code="daemon_draining",
        message="fail",
        in_reply_to="user_message",
        message_id="3f2b8c1e-6a4d-4f7b-9c2e-1d5a7b9e0f13",
        seq=1,
    ),
    "shell_output": ShellOutput(
        session_id="sess-1",
        tool_call_id="tc-1",
        stream="stdout",
        chunk="hello\n",
        seq=15,
    ),
    "tool_progress": ToolProgress(
        session_id="sess-1",
        tool_call_id="tc-1",
        progress=3,
        total=10,
        message="rendering frames",
        seq=16,
    ),
    "steering_reloaded": SteeringReloaded(
        session_id="sess-1",
        prefix_hash="abc123",
        prefix_tokens=100,
        steering_tokens=60,
        source_count=3,
        seq=16,
    ),
    "rule_activated": RuleActivated(
        session_id="sess-1",
        rule_path=".tst/rules/api-rules.md",
        seq=16,
    ),
    "instruction_stack": InstructionStack(
        session_id="sess-1",
        sources=[
            {
                "path": "CLAUDE.md",
                "precedence": "project",
                "tokens": 500,
                "token_method": "cl100k_base",
            }
        ],
        total_tokens=500,
        token_method="cl100k_base",
        seq=17,
        skills=[
            SkillStackEntry(
                name="review",
                description="Review a PR",
                source="workspace",
                loaded=False,
                tokens=40,
            ),
            # TD-5107: loaded although its frontmatter asked for things
            # TST Desk does not do; user-only from disable-model-invocation.
            SkillStackEntry(
                name="deploy",
                description="Deploy to staging",
                source="claude_workspace",
                loaded=False,
                tokens=120,
                ignored_keys=["context", "model"],
                user_only=True,
            ),
        ],
    ),
    "charter": CharterDocument(
        workspace_path="/home/user/project",
        present=True,
        charter={
            "objective": "Ship the CSV importer end to end.",
            "definition_of_done": ["cargo test passes"],
            "source_of_truth": ["docs/spec.md"],
            "boundary": {
                "writable_paths": ["src/**", "tests/**"],
                "allowed_commands": ["cargo"],
                "network": "deny",
            },
            "caps": {
                "spend_usd": 25.0,
                "wall_clock_hours": 8.0,
                "max_iterations": 200,
            },
            "stop_conditions": ["any Class C decision"],
        },
        notes="Human context.",
    ),
    "autonomy_start": AutonomyStart(
        workspace_path="/home/user/project",
        ready=True,
        signed=True,
        error=None,
        session_id="sess-autonomy",
    ),
    "autonomy_summary": AutonomySummary(
        session_id="sess-1",
        reason="definition of done met",
        branch="tst/auto/ship-the-csv-importer",
        ledger_path=".tst/autonomy/DECISIONS.md",
        changed=["src/importer.py"],
        refusals=[],
        steering_proposals=["AGENTS.md (replace)"],
        ledger_excerpt=(
            "## 2026-08-26T12:00:00Z · Class A · commit abc123\n**Chose:** format\n**Why:** ruff"
        ),
        seq=12,
    ),
    "memory_files": MemoryFiles(
        workspace_path="/home/user/project",
        files=[
            MemoryFileEntry(
                path="/home/user/project/.tst/memory/MEMORY.md",
                name="MEMORY.md",
                content="durable: ruff\n",
            )
        ],
    ),
    "instruction_files": InstructionFiles(
        workspace_path="/home/user/project",
        files=[
            InstructionFileEntry(
                path="/home/user/project/AGENTS.md", name="AGENTS.md", kind="agents"
            ),
            InstructionFileEntry(
                path="/home/user/project/.tst/rules/api.md", name="api.md", kind="rule"
            ),
        ],
        created=None,
    ),
    "command_list": CommandList(
        workspace_path="/home/user/project",
        commands=[
            CommandEntry(
                name="review",
                description="Review the current diff",
                source="workspace",
                body="Please review the staged changes.\n",
            )
        ],
    ),
    "session_search_results": SessionSearchResults(
        seq=1,
        query="date parser",
        hits=[
            SessionSearchHit(
                session_id="11111111-2222-3333-4444-555555555555",
                turn=3,
                role="assistant",
                snippet="…the date parser now reads ISO weeks…",
            )
        ],
    ),
    "context_pins": ContextPins(
        workspace_path="/home/user/project",
        pins=[
            ContextPinEntry(path="src/app.ts", name="app.ts", kind="file", lines=12),
        ],
    ),
    "context_compacted": ContextCompacted(
        session_id="sess-1",
        dropped_messages=12,
        kept_messages=8,
        tokens_before=12000,
        tokens_after=4000,
        seq=18,
    ),
    "context_compacted_manual": ContextCompacted(
        session_id="sess-1",
        dropped_messages=6,
        kept_messages=4,
        tokens_before=30000,
        tokens_after=9000,
        trigger="manual",
        guidance="keep the parser work",
        seq=18,
    ),
    # The summary model failed (TD-5519): the last good summary stayed.
    "context_compacted_fallback": ContextCompacted(
        session_id="sess-1",
        dropped_messages=12,
        kept_messages=8,
        tokens_before=23412,
        tokens_after=17595,
        fallback="no summary after 120 seconds",
        seq=18,
    ),
    # The in-turn tool-result trim (TD-5150): dropped_messages counts the
    # results trimmed, and every message stays.
    "context_compacted_inflight_trim": ContextCompacted(
        session_id="sess-1",
        dropped_messages=3,
        kept_messages=14,
        tokens_before=30500,
        tokens_after=29300,
        trigger="inflight_trim",
        seq=18,
    ),
    # Clearing earlier turns' tool results (TD-5115): dropped_messages
    # counts the results cleared, and every message stays.
    "context_compacted_clear_stale": ContextCompacted(
        session_id="sess-1",
        dropped_messages=5,
        kept_messages=34,
        tokens_before=23123,
        tokens_after=13153,
        trigger="clear_stale",
        seq=18,
    ),
    # A "too big" refusal (TD-5456): dropped_messages counts the images
    # removed before the request was sent again.
    "context_compacted_size_refusal": ContextCompacted(
        session_id="sess-1",
        dropped_messages=26,
        kept_messages=82,
        tokens_before=119268,
        tokens_after=119012,
        trigger="size_refusal",
        seq=18,
    ),
    # A long turn folded its older steps into one note (TD-5460):
    # dropped_messages counts the messages folded away.
    "context_compacted_fold": ContextCompacted(
        session_id="sess-1",
        dropped_messages=212,
        kept_messages=41,
        tokens_before=203517,
        tokens_after=61884,
        trigger="fold",
        seq=18,
    ),
    "context_usage": ContextUsage(
        session_id="sess-1",
        tier="brain",
        used_tokens=12345,
        context_window=65536,
        compact_at=49152,
        seq=18,
    ),
    "task_list": TaskList(
        session_id="sess-1",
        items=[
            TaskListItem(
                content="Read the failing test",
                status="done",
                note="Fails on dates before 1970",
            ),
            TaskListItem(
                content="Fix the date parser",
                status="in_progress",
                check="pytest tests/test_dates.py",
            ),
            TaskListItem(content="Run the suite", status="pending"),
            TaskListItem(
                content="Update the changelog",
                status="blocked",
                note="The changelog is generated at release",
                ask="Should the changelog name this fix?",
            ),
        ],
        goal=WorkGoal(
            request="Dates before 1970 parse correctly",
            quality="Every date test passes and no other test breaks",
            check="pytest tests/test_dates.py, then the full suite",
        ),
        seq=19,
    ),
    # A dropped step says why, and an item the app added is marked as its own.
    "task_list_rules": TaskList(
        session_id="sess-1",
        rules=["keep it in Spanish", "never touch the css folder, but for print.css"],
        lifted=[
            LiftedRule(
                text="never touch the css folder",
                at=12,
                now="never touch the css folder, but for print.css",
            ),
            LiftedRule(text="no tabs", at=40, by_agent=True),
        ],
        seq=1,
    ),
    "task_list_dropped": TaskList(
        session_id="sess-1",
        items=[
            TaskListItem(content="Fix the date parser", status="done"),
            TaskListItem(
                content="Rename the parser module",
                status="dropped",
                note="No caller uses the old name",
            ),
            TaskListItem(content="Cover dates after 2038", status="pending", by_app=True),
        ],
        seq=19,
    ),
    "todo_loop": TodoLoop(
        session_id="sess-1",
        kind="sent_back",
        round=0,
        open_items=2,
        next_item="Fix the date parser",
        seq=19,
    ),
    "todo_loop_advice": TodoLoop(
        session_id="sess-1",
        kind="advice_given",
        round=2,
        model="planner-large",
        advice="The parser reads the year twice. Drop the second read, then run the tests.",
        seq=19,
    ),
    "todo_loop_older_asked": TodoLoop(
        session_id="sess-1", kind="older_asked", open_items=2, seq=19
    ),
    "todo_loop_compared": TodoLoop(session_id="sess-1", kind="compared", seq=19),
    "todo_loop_goal_changed": TodoLoop(
        session_id="sess-1",
        kind="goal_changed",
        goal=WorkGoal(
            request="Dates before 1970 and after 2038 parse correctly",
            quality="Every date test passes and no other test breaks",
            check="pytest tests/test_dates.py, then the full suite",
        ),
        seq=19,
    ),
    "todo_loop_goal_by_app": TodoLoop(
        session_id="sess-1",
        kind="goal_set",
        goal=WorkGoal(
            request="Fix the dates before 1970",
            quality=APP_QUALITY,
            check=APP_CHECK,
        ),
        by_app=True,
        seq=19,
    ),
    "goal_check": GoalCheck(
        session_id="sess-1",
        scope="step",
        answer="not_closer",
        reason="the new regex rejects valid dates",
        item="Fix the date parser",
        undone=["src/dates.py"],
        seq=19,
    ),
    "goal_check_goal": GoalCheck(
        session_id="sess-1",
        scope="goal",
        answer="needs_user",
        reason="the login for the release server",
        seq=19,
    ),
    "goal_check_waits": GoalCheck(
        session_id="sess-1",
        scope="goal",
        answer="needs_user",
        reason="the bank's list, which comes on Friday",
        waits=True,
        seq=19,
    ),
    "shell_jobs": ShellJobs(
        session_id="sess-1",
        jobs=[
            ShellJobInfo(
                job_id="job-1", command="npm run dev", status="running", started_at=1760000000.0
            ),
            ShellJobInfo(
                job_id="job-2",
                command="npm test -- --watch",
                status="exited",
                exit_code=1,
                started_at=1760000010.0,
                ended_at=1760000070.0,
            ),
        ],
        seq=19,
    ),
    "stop_check": StopCheck(
        session_id="sess-1",
        outcome="retry",
        attempt=1,
        max_retries=3,
        items=[
            StopCheckItem(
                item="$ uv run pytest -q",
                source="workspace",
                via="shell",
                passed=False,
                detail="exit code: 1\n── stdout ──\nFAILED tests/test_dates.py::test_leap_day",
            ),
            StopCheckItem(
                item="The parser handles leap days",
                source="goal",
                via="worker",
                passed=True,
                detail="GREEN",
            ),
        ],
        seq=20,
    ),
    "hook_run": HookRun(
        session_id="sess-1",
        hook_id="user:before_tool:0",
        source="user",
        event="before_tool",
        command="~/bin/no-force-push.sh",
        result="block",
        exit_code=2,
        reason="no force pushes",
        output="no force pushes",
        duration_ms=41,
        tool_name="shell",
        tool_call_id="call-1",
        seq=21,
    ),
    "hooks_state": HooksState(
        session_id="sess-1",
        hooks=[
            HookInfo(
                id="user:before_tool:0",
                source="user",
                event="before_tool",
                command="~/bin/no-force-push.sh",
                name="no force push",
                timeout_seconds=10,
                tools=["shell"],
                last=HookRun(
                    session_id="sess-1",
                    hook_id="user:before_tool:0",
                    source="user",
                    event="before_tool",
                    command="~/bin/no-force-push.sh",
                    result="block",
                    exit_code=2,
                    reason="no force pushes",
                    output="no force pushes",
                    duration_ms=41,
                    tool_name="shell",
                    tool_call_id="call-1",
                    seq=21,
                ),
            ),
        ],
        workspace_state="pending",
        seq=1,
    ),
    "session_goal": SessionGoal(
        session_id="sess-1",
        goal="The parser handles leap days",
        change="set",
        seq=21,
    ),
    "tier_switched": TierSwitched(
        session_id="sess-1",
        tier="worker",
        previous="brain",
        seq=19,
    ),
    # TD-5120: the brain's endpoint was down; the turn moved to its first
    # backup, and the gauge and title bar name the backup.
    "model_fallback": ModelFallback(
        session_id="sess-1",
        tier="brain",
        from_model="test-brain-slug",
        from_host="127.0.0.1:8080",
        to_model="test-backup-slug",
        to_host="backup.local",
        fallback=1,
        reason="connection_error",
        seq=20,
    ),
    "context_usage_fallback": ContextUsage(
        session_id="sess-1",
        tier="brain",
        used_tokens=12345,
        context_window=32768,
        compact_at=19660,
        model="test-backup-slug",
        fallback=1,
        seq=21,
    ),
    "tier_state_fallback": TierState(
        session_id="sess-1",
        tier="brain",
        model_slugs={
            "brain": "test-backup-slug",
            "worker": "test-worker-slug",
            "validator": "test-validator-slug",
        },
        preset="test",
        hosts={
            "brain": "backup.local",
            "worker": "mock.local",
            "validator": "mock.local",
        },
        fallbacks={"brain": 1},
        seq=22,
    ),
    # TD-5126: a session working in its own git worktree.
    "session_list_worktree": SessionList(
        sessions=[
            {
                "session_id": "sess-1",
                "workspace_path": "/home/user/project",
                "state": "running",
                "created_at": "2026-10-20T10:00:00Z",
                "updated_at": "2026-10-20T10:00:00Z",
                "event_count": 3,
                "worktree": SessionWorktreeInfo(
                    branch="tst/wt/sess-1ab",
                    path="/home/user/.local/share/tst-desk/worktrees/project-sess-1ab",
                    main_dirty=2,
                    setup="running",
                ),
            },
        ]
    ),
    "session_list_waiting": SessionList(
        sessions=[
            SessionSummary(
                session_id="sess-1",
                workspace_path="/home/user/project",
                state="running",
                created_at="2026-08-13T09:00:00Z",
                updated_at="2026-08-13T09:30:00Z",
                event_count=5,
                busy=True,
                waiting_for_server=True,
            ),
        ]
    ),
    "worktree_state": WorktreeState(
        session_id="sess-1",
        worktree=SessionWorktreeInfo(
            branch="tst/wt/sess-1ab",
            path="/home/user/.local/share/tst-desk/worktrees/project-sess-1ab",
            setup="failed",
            setup_note="Setup exited with 1: npm ci",
        ),
        note="Setup exited with 1: npm ci",
        seq=20,
    ),
    "worktree_state_closed": WorktreeState(
        session_id="sess-1",
        note="Merged tst/wt/sess-1ab into the main checkout.",
        seq=21,
    ),
    "session_list": SessionList(
        sessions=[
            {
                "session_id": "sess-1",
                "workspace_path": "/home/user/project",
                "state": "interrupted",
                "created_at": "2026-08-13T10:00:00Z",
                "updated_at": "2026-08-13T10:00:00Z",
                "event_count": 0,
                "title": "hello world",
                "preset": "tst-default",
                "busy": False,
            },
            # TD-1715: the list stays complete and marks what is filed away.
            {
                "session_id": "sess-2",
                "workspace_path": "/home/user/project",
                "state": "complete",
                "created_at": "2026-08-13T09:00:00Z",
                "updated_at": "2026-08-13T09:30:00Z",
                "event_count": 12,
                "archived": True,
                "starred": True,
                "busy": False,
            },
        ]
    ),
    "policy_rules": PolicyRules(
        rules=[
            PolicyRuleSummary(tool="shell", args="npm test", effect="auto", exact="npm test"),
            PolicyRuleSummary(tool="fs_*", args="src/**", effect="ask"),
            # TD-5149: Always allow escapes glob characters; `exact` reads them back.
            PolicyRuleSummary(
                tool="fs_write",
                args="app/[[]id]/page.tsx",
                effect="auto",
                exact="app/[id]/page.tsx",
            ),
        ]
    ),
    # Onboarding (TD-1101): connection-scoped, seq=1 like session_list/policy_rules.
    "setup_state": SetupState(
        has_api_key=False,
        presets=["budget", "local", "tst-default"],
        active_preset="tst-default",
        preset_labels={"tst-default": "Default", "budget": "Budget"},
        preset_descriptions={"tst-default": "General coding and chat"},
        team_presets=["budget"],
        has_model=True,
        skip_all_approvals=False,
        coworker_enabled=True,
        awake_on_battery=False,
        closed_space=False,
        closed_space_websites=["pypi.org", "registry.npmjs.org"],
        closed_space_missing="This works on Linux only so far.",
        cu_glow=True,
        cu_agent_cursor=True,
        cu_show_on_real_display=False,
        remote_attach_enabled=False,
        remote_bind=None,
        alert_channels=["ntfy", "email"],
        # TD-5441: one paired phone with full trust.
        remote_devices=[
            RemoteDeviceSummary(
                id="dev_0123456789ab",
                name="Pixel",
                paired_at="2026-10-14T10:41:00Z",
                full_trust=True,
                full_trust_since="2026-12-02T09:00:00Z",
            )
        ],
        device_trust_newer=False,
        this_device_full_trust=False,
        credentials=[
            CredentialSummary(
                id="openrouter",
                name="OpenRouter",
                stored=False,
                base_url=None,
            ),
        ],
        tier_credentials={"brain": "openrouter", "worker": None, "validator": None},
        tier_loopback={"brain": False, "worker": True, "validator": True},
        mcp_servers=[
            McpServerSummary(
                id="example",
                transport="stdio",
                command=["python", "-m", "some_mcp"],
                url="",
                enabled=True,
                env=[
                    McpValueSummary(
                        name="GITHUB_TOKEN", source="keychain", entry="github_token", stored=True
                    ),
                    McpValueSummary(name="LOG_LEVEL", source="literal"),
                ],
            )
        ],
        speech_enabled=False,
        speech_ready=False,
    ),
    # Phone pairing (TD-5014): connection-scoped, seq=1. Made-up code and host.
    "pairing_code": PairingCode(
        code="ABCD2345",
        display_code="ABCD-2345",
        host="100.64.1.5",
        port=48123,
        desktop_name="desk",
        link="tstdesk://pair?h=100.64.1.5&p=48123&c=ABCD2345&n=desk",
        qr_svg='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 29 29"></svg>',
        expires_at="2026-10-14T10:50:00Z",
    ),
    "pairing_completed": PairingCompleted(
        device=RemoteDeviceSummary(
            id="dev_0123456789ab", name="Pixel", paired_at="2026-10-14T10:41:00Z"
        )
    ),
    "mcp_import_preview": McpImportPreview(
        servers=[
            McpImportServer(
                source_name="GitHub",
                id="github",
                command=["npx", "-y", "server-github"],
                values=[McpImportValue(name="GITHUB_TOKEN", target="env", disposition="keychain")],
            )
        ]
    ),
    "schedule_proposal": ScheduleProposal(
        session_id="sess-1",
        seq=7,
        proposal_id="sp_0123456789ab",
        tool_call_id="call_1",
        workspace="/work/proj",
        instruction="Run the dependency check and list what is out of date.",
        cadence="0 8 * * 1-5",
        timezone="Europe/London",
        next_runs=["2026-11-23T08:00:00Z"],
    ),
    "schedule_proposal_decision": ScheduleProposalDecision(
        session_id="sess-1", seq=8, proposal_id="sp_0123456789ab", decision="saved", job_id="job-1"
    ),
    # A background worker running and one settled (TD-5299).
    "worker_jobs": WorkerJobs(
        session_id="sess-1",
        seq=9,
        workers=[
            WorkerJobInfo(
                worker_id="w-1",
                label="fix the date parser",
                kind="worker",
                task="Fix the date parser and run its tests.",
                state="running",
                calls=3,
                cost_usd=0.0123,
                started_at=1795400000.0,
                branch="tst/child-1",
                worktree_path="/work/.worktrees/child-1",
                last_step="pytest tests/test_dates.py",
            )
        ],
    ),
    "worker_result": WorkerResult(
        session_id="sess-1",
        seq=10,
        worker_id="w-1",
        state="done",
        summary="Fixed the parser; 12 tests pass.",
        transcript=[WorkerStep(kind="reply", text="Fixed the parser; 12 tests pass.")],
        branch="tst/child-1",
    ),
    "worker_run_started": WorkerRunStarted(
        session_id="sess-1", seq=10, worker_id="run-0123456789ab", parent_call_id="call_0"
    ),
    "event_unreadable": EventUnreadable(session_id="s1", seq=10, kind="a_newer_event"),
    "chat_recovered": ChatRecovered(
        session_id="s1",
        seq=10,
        lost="conversation",
        kept_as="conversation.json.damaged-20261228T040000Z",
    ),
    "store_recovered": StoreRecovered(
        store="sessions", kept_as="sessions.json.damaged-20261128T040000Z", from_backup=3, rebuilt=1
    ),
    "phone_change": PhoneChange(
        device_name="Pixel",
        capability="mcp_servers",
        summary="added MCP server 'files': npx files-server",
    ),
    "phone_permission_lapsed": PhonePermissionLapsed(
        capability="models_and_keys",
        label="Adding models and keys",
        expired_at="2026-11-20T19:00:00Z",
    ),
    # One connected computer and one self-pair that is unreachable (TD-5015).
    "machine_list": MachineList(
        machines=[
            MachineSummary(
                id="mch_0123456789ab",
                name="TOWER",
                host="100.64.1.5",
                port=39079,
                status="connected",
                last_seen="2026-10-14T10:42:00Z",
                paired_at="2026-10-14T10:41:00Z",
            ),
            MachineSummary(
                id="mch_ba9876543210",
                name="desk",
                host="100.64.1.9",
                port=39079,
                status="unreachable",
                paired_at="2026-10-14T10:41:00Z",
                same_computer=True,
                detail="Can't reach desk. Trying again in 30 s.",
            ),
        ]
    ),
    # What waits for the person, as a paired phone gets it when its alert
    # connection begins: a call that Approve may stand on, and an ending (TD-5599).
    "alerts": Alerts(
        alerts=[
            AlertCard(
                id="al_0123456789abcdef",
                kind="needs_you",
                title="Approve?",
                text="npm publish",
                session_id="s1",
                tool_call_id="tc-1",
                can_approve=True,
                can_deny=True,
            ),
            AlertCard(
                id="al_1123456789abcdef", kind="ended", title="Done and checked", session_id="s2"
            ),
        ]
    ),
    "alert": Alert(
        id="al_2123456789abcdef",
        kind="needs_you",
        title="Has a question",
        text="Which branch?",
        session_id="s1",
        tool_call_id="tc-2",
    ),
    "alert_over": AlertOver(id="al_0123456789abcdef", how="denied", text="Denied on the computer."),
    # A drain that timed out with one turn still working and one parked on
    # an approval; the hold runs on (TD-5023).
    "drain_result": DrainResult(
        drained=False,
        running=["s1"],
        paused=["s3"],
        awaiting_approval=["s2"],
        hold_until="2026-10-14T10:47:00+00:00",
    ),
    # A Settings row's test names its key (TD-5200); the first-run check of a
    # typed key names none.
    "api_key_validated": ApiKeyValidated(
        ok=True, detail="Key accepted by provider.", credential="openrouter"
    ),
    "api_key_validated_first_run": ApiKeyValidated(
        ok=False, detail="The key was rejected.", credential=None
    ),
    "endpoint_models": EndpointModels(
        base_url="https://api.example.com/v1",
        models=[
            EndpointModel(
                id="vendor/model-a", context_window=128000, input_price=3.0, output_price=15.0
            ),
            EndpointModel(id="vendor/model-b"),
        ],
    ),
    "endpoint_models_error": EndpointModels(
        base_url="https://api.example.com/v1",
        error="The server refused the key. Check it and try again.",
    ),
    "model_tested": ModelTested(
        preset="tst-default",
        ok=True,
        reply="I am working.",
        left_out=["temperature"],
        window=TestedWindow(
            tokens=4096,
            warning="Ollama is giving this model 4k of memory; TST Desk needs about 32k.",
            fixes=[WindowFix(text="Stop it and start it with:", command="ollama serve")],
        ),
    ),
    "preset_roles": PresetRoles(
        preset="budget",
        tier_slugs={"brain": "vendor/model-a", "worker": None},
        tier_credentials={"brain": "openrouter", "worker": None},
        tier_loopback={"brain": False, "worker": True},
    ),
    # TD-5240: whether each model on the picker can run right now
    "preset_readiness": PresetReadiness(
        rows=[
            PresetReady(preset="tst-default", status="ready"),
            PresetReady(
                preset="local",
                status="server_down",
                detail="Nothing is answering at 127.0.0.1:11434. Start the model server.",
            ),
        ]
    ),
    # TD-5203: a two-model slice of the editor's schema, and an edit's ack.
    "config_editor": ConfigEditor(
        root="ModelConfig",
        defs={
            "ModelConfig": ConfigModelDef(
                name="ModelConfig",
                fields=[
                    ConfigField(
                        name="workflow",
                        node=ConfigNode(
                            kind="object",
                            ref="WorkflowConfig",
                            title="Workflow",
                            description="Limits for the workflow tool.",
                            has_default=True,
                            default={"max_parallel": 3, "max_tasks": 8},
                        ),
                    ),
                    ConfigField(
                        name="mcp_env",
                        node=ConfigNode(
                            kind="secrets",
                            editable=False,
                            description="Extra environment for a stdio server.",
                            note="Values are set in Settings → MCP servers.",
                        ),
                    ),
                ],
            ),
            "WorkflowConfig": ConfigModelDef(
                name="WorkflowConfig",
                empty_ok=True,
                fields=[
                    ConfigField(
                        name="max_parallel",
                        node=ConfigNode(
                            kind="int",
                            description="Workers running at once.",
                            minimum=1,
                            maximum=16,
                            default=3,
                            has_default=True,
                        ),
                    )
                ],
            ),
        },
        values={"workflow": {"max_parallel": 4}, "mcp_env": {"TOKEN": "keychain"}},
        set_paths=[["workflow"], ["workflow", "max_parallel"]],
        locked_paths=[["presets", "team", "worker"]],
        defaults={'["workflow","max_parallel"]': 3},
        version="0123456789abcdef",
        file="/home/user/.local/share/tst-desk/config.yaml",
        edit=ConfigEdit(action="set", path=["workflow", "max_parallel"]),
    ),
    "config_value_rejected": ConfigValueRejected(
        action="set",
        path=["workflow", "max_parallel"],
        code="invalid",
        message="workflow.max_parallel: Input should be less than or equal to 16",
    ),
    "local_servers": LocalServers(
        servers=[
            LocalServer(
                name="Ollama",
                base_url="http://127.0.0.1:11434/v1",
                models=[EndpointModel(id="llama3.2:3b"), EndpointModel(id="qwen3:8b")],
            )
        ],
        checked=["http://127.0.0.1:11434/v1", "http://127.0.0.1:1234/v1"],
    ),
    "local_servers_none": LocalServers(checked=["http://127.0.0.1:11434/v1"]),
    # Diagnostics (TD-1104): connection-scoped like setup_state. Mixed rows so
    # consumers see every status — the fail row carries the concrete fix.
    "diagnostics_report": DiagnosticsReport(
        checks=[
            DiagnosticCheck(name="daemon", status="ok", detail="responding (v0.1.0, up 3.2s)"),
            DiagnosticCheck(
                name="api_key",
                status="fail",
                detail="no API key stored in the keychain",
                fix="Open the wizard (gear in the title bar) and store one.",
            ),
            DiagnosticCheck(name="provider", status="skip", detail="not checked — no API key"),
            DiagnosticCheck(name="git", status="ok", detail="git version 2.50.0 (/usr/bin/git)"),
            DiagnosticCheck(name="workspace", status="ok", detail="project is writable"),
            DiagnosticCheck(name="steering", status="ok", detail="3 steering source(s) parsed"),
            DiagnosticCheck(
                name="skills",
                status="ok",
                detail="2 skill(s) found; frontmatter keys ignored: deploy (context, model)",
            ),
        ]
    ),
    # Usage and cost (TD-1706): one row per bucket kind, each split by tier,
    # so a consumer sees all three key shapes — session id, day, week start.
    "usage_report": UsageReport(
        rows=[
            UsageRollup(
                bucket="session",
                key="sess-1",
                tier="brain",
                prompt_tokens=12000,
                cached_prompt_tokens=8000,
                completion_tokens=3000,
                cost=0.117,
                classifier_cost=0.0025,
            ),
            UsageRollup(
                bucket="day",
                key="2026-08-17",
                tier="worker",
                prompt_tokens=4000,
                cached_prompt_tokens=0,
                completion_tokens=900,
                cost=0.0136,
            ),
            UsageRollup(
                bucket="week",
                key="2026-08-17",
                tier="validator",
                prompt_tokens=2500,
                cached_prompt_tokens=500,
                completion_tokens=200,
                cost=0.0031,
            ),
        ]
    ),
    "memory_proposal_decision": MemoryProposalDecision(
        session_id="sess-1",
        proposal_id="prop-1",
        decision="saved",
        seq=9,
    ),
    "memory_proposal": MemoryProposal(
        session_id="sess-1",
        proposal_id="mp-1",
        files=[
            MemoryFileDiff(
                action="replace",
                path=".tst/memory/MEMORY.md",
                diff=(
                    "--- a/.tst/memory/MEMORY.md\n"
                    "+++ b/.tst/memory/MEMORY.md\n"
                    "@@ -1 +1 @@\n"
                    "-old\n"
                    "+durable: ruff\n"
                ),
                before="old\n",
                after="durable: ruff\n",
            )
        ],
        seq=21,
    ),
    # TD-5140: an agent-proposed steering edit, and the user's decision.
    "steering_proposal": SteeringProposal(
        session_id="sess-1",
        proposal_id="sp-1",
        files=[_STEERING_DIFF],
        tool_call_id="call-1",
        seq=22,
    ),
    "steering_proposal_fresh": SteeringProposal(
        session_id="sess-1",
        proposal_id="sp-2",
        files=[_STEERING_DIFF],
        tool_call_id="call-1",
        replaces="sp-1",
        autonomy=True,
        seq=24,
    ),
    "steering_decision": SteeringDecision(
        session_id="sess-1",
        proposal_id="sp-2",
        decision="accepted",
        files=[_STEERING_DIFF],
        seq=25,
    ),
    "audit_rows": AuditRows(
        rows=[
            AuditRow(
                source="audit.db",
                kind="tool_call",
                id=7,
                ts=1_786_000_000.5,
                session_id="sess-1",
                tool="shell",
                decision_class="A",
                decision="success",
                allowed_by=None,
                approval_outcome="approved",
                approver_kind="phone",
                approver="Pixel 9",
                approval_ts=1_786_000_000.25,
                tool_call_id="call-1",
                summary="shell (success)",
                detail={"arguments": '{"cmd": "git log"}', "result_hash": None},
            ),
            AuditRow(
                source="audit.db",
                kind="approval",
                id=3,
                ts=1_786_000_000.25,
                session_id="sess-1",
                decision="approved",
                approval_outcome="approved",
                approver_kind="phone",
                approver="Pixel 9",
                approval_ts=1_786_000_000.25,
                tool_call_id="call-1",
                summary="approved from phone Pixel 9",
                detail={"reason": None},
            ),
        ],
        next_cursor='[1786000000.5,"audit.db","tool_call",7]',
        chain=AuditChainCheck(
            status="ok",
            detail="Audit log intact: 12 rows checked; integrity key in the OS keychain",
            rows_checked=12,
            checked_sources=["audit.db"],
            checked_at="2026-08-17T12:00:00+00:00",
        ),
        sources=["audit.db"],
    ),
    "audit_exported": AuditExported(
        format="jsonl",
        path="/home/user/.local/share/tst-desk/exports/audit-20260817T120000000000Z-0a1b2c3d.jsonl",
        rows=12,
        chain=AuditChainCheck(
            status="broken",
            detail="The audit log was changed: tool_calls row 3: was changed after it was written",
            first_bad="tool_calls row 3: was changed after it was written",
            rows_checked=2,
            checked_sources=["audit.db"],
            unchecked_sources=["audit.db.tampered-20260801T090000Z"],
            checked_at="2026-08-17T12:00:00+00:00",
        ),
    ),
    "usage_exported": UsageExported(
        format="csv",
        path="/home/user/.local/share/tst-desk/exports/usage-20260817T120000Z.csv",
        rows=42,
    ),
    # TD-2901: connection-scoped notice when attach asked for a rotated seq.
    "log_trimmed": LogTrimmed(
        session_id="sess-1",
        requested_from_seq=1,
        earliest_seq=8,
    ),
    # TD-5201: what the saved conversation has from before that window.
    "conversation_history": ConversationHistory(
        session_id="sess-1",
        messages=[
            HistoryMessage(
                role="summary",
                text="Earlier turns, summarized.",
                folded_turns=2,
                whole="w0f1e2d3c4b5a6978",
            ),
            HistoryMessage(role="user", text="Read the notes", user_index=2),
            HistoryMessage(
                role="assistant",
                text="Reading them.",
                tools=[
                    HistoryTool(
                        tool_call_id="call-1",
                        name="read_file",
                        arguments={"path": "notes.md"},
                    )
                ],
            ),
        ],
        user_turns=3,
        truncated=True,
        older="z1",
    ),
    # TD-5597: what the frame above had no room for.
    "load_history": LoadHistory(session_id="sess-1", part="z1"),
    "history_part": HistoryPart(
        session_id="sess-1",
        part="z1",
        messages=[HistoryMessage(role="user", text="Make some notes")],
        truncated=True,
        older="s901",
    ),
    # TD-5201: the same when the two could not be lined up: no rows, no number.
    "conversation_history_unaligned": ConversationHistory(session_id="sess-1", user_turns=None),
    # TD-3201: session-scoped notice; list/open replies stay off the log.
    # TD-5143: the notice is a sent file, the kind with every optional field.
    "artifact_ready": ArtifactReady(
        session_id="sess-1",
        artifact_id=_SENT_ID,
        title="app-release.apk",
        mime="application/vnd.android.package-archive",
        path=f"artifacts/{_SENT_ID}",
        kind="sent_file",
        name="app-release.apk",
        size=2,
        sha256=_SENT_SHA256,
        caption="0.1.9 release build",
        tool_call_id="call_abc",
        seq=22,
    ),
    # One TD-3201 artifact and the TD-5143 sent file, so both shapes ride.
    "artifact_list": ArtifactList(
        session_id="sess-1",
        artifacts=[
            ArtifactEntry(
                artifact_id="art-1",
                title="Notes",
                mime="text/markdown",
                path="notes.md",
            ),
            ArtifactEntry(
                artifact_id=_SENT_ID,
                title="app-release.apk",
                mime="application/vnd.android.package-archive",
                path=f"artifacts/{_SENT_ID}",
                kind="sent_file",
                name="app-release.apk",
                size=2,
                sha256=_SENT_SHA256,
                caption="0.1.9 release build",
                tool_call_id="call_abc",
            ),
        ],
    ),
    "artifact": Artifact(
        session_id="sess-1",
        artifact_id="art-1",
        title="Notes",
        mime="text/markdown",
        path="notes.md",
    ),
    # TD-5143: the whole sent file in one chunk; connection-scoped, seq 1.
    "artifact_chunk": ArtifactChunk(
        session_id="sess-1",
        artifact_id=_SENT_ID,
        offset=0,
        size=2,
        sha256=_SENT_SHA256,
        data_b64="aGk=",
        eof=True,
    ),
    "screen_frame": ScreenFrame(
        session_id="sess-1",
        path="screens/aa.png",
        mime="image/png",
        width=1,
        height=1,
        tool_call_id="c1",
        seq=23,
    ),
    # TD-3404: process-wide kill-switch. Connection-scoped; no session_id.
    "cu_kill_state": CuKillState(killed=True, reason="paused"),
    # TD-3407: episode open/close. Session-scoped; it lives in the session log.
    "cu_session": CuSession(session_id="sess-1", active=True, seq=24),
    "focus_window": FocusWindow(reason="cu_session_closed"),
    "agent_browser_first_use": AgentBrowserFirstUse(name="Google Chrome"),
    "design_hit": DesignHit(
        session_id="sess-1",
        x=12.0,
        y=34.0,
        xpath="//*[@data-mock-point='12,34']",
        role="button",
        attributes={"id": "mock-target"},
        box=DesignHitBox(x=0.0, y=24.0, width=80.0, height=24.0),
        styles={"display": "inline-block"},
    ),
    "cu_permissions": CuPermissions(
        granted=False,
        screen_recording=False,
        accessibility=True,
        screen_recording_url=(
            "x-apple.systemsettings:com.apple.preferences.privacy-security.ScreenCapture"
        ),
        accessibility_url=(
            "x-apple.systemsettings:com.apple.preferences.privacy-security.accessibility"
        ),
        first_run=True,
        session_type="",
        wayland="",
        wayland_applies=False,
        xtest="",
        xtest_applies=False,
        no_display="",
        no_display_applies=False,
        agent_browser=AgentBrowser(name="Google Chrome", version="159.0.8154.112"),
    ),
    "list_jobs": ListJobs(),
    "get_code_feed": GetCodeFeed(),
    "save_job": SaveJob(
        workspace="/home/user/project",
        instruction="summarize the inbox",
        cadence="every 1 hour",
        deliver_to="window",
        # TD-3812: a real pin, not nulls — an all-null sample would not
        # prove the TypeScript side accepts the values.
        preset="vllm",
        engine="native",
        # TD-3813: a phrase, not null — the job stores the seconds.
        grace="2 hours",
        # TD-3814: a count and a phrase, not nulls.
        retries=2,
        retry_delay="10 minutes",
        # TD-3819: a phrase, not null — the job stores the seconds.
        max_run="20 minutes",
        # TD-3817: a real follow-on id, not null.
        then="job-2",
        # TD-3818: a real local calendar, not nulls.
        skip_calendar="/home/user/holidays.ics",
        skip_match="holiday|PTO|OOO",
        # TD-5586: a real choice, not null, which would leave a job's own alone.
        permissions="free",
    ),
    "delete_job": DeleteJob(job_id="job-1"),
    "parse_job": ParseJob(text="every 2 hours in /ws/proj summarize the inbox deliver to slack"),
    "run_job": RunJob(job_id="job-1"),
    "stop_job": StopJob(job_id="job-1"),
    "restore_job": RestoreJob(job_id="job-0"),
    "list_job_runs": ListJobRuns(job_id="job-1"),
    "list_job_templates": ListJobTemplates(),
    "save_job_template": SaveJobTemplate(
        name="Inbox digest",
        instruction="summarize the inbox",
        cadence="weekdays at 7:45",
        deliver_to="window",
        grace="2 hours",
        retries=1,
        retry_delay="10 minutes",
        max_run="20 minutes",
        preset="vllm",
        engine="native",
        workspace="/home/user/project",
    ),
    "delete_job_template": DeleteJobTemplate(template_id="tmpl-1"),
    "get_session_job_source": GetSessionJobSource(session_id="sess-1"),
    "code_feed": CodeFeed(
        folder="/home/user/.local/share/tst-desk/code-feed",
        available=True,
        cards=[
            CodeFeedCard(
                id="api-speed",
                title="API speed",
                order=10,
                state="running",
                owner="Build agent",
                where="Live at 6.8 requests per second.",
                now="A test run until 1:06 PM.",
                next="Turn the faster setting on.",
                needs_you="Pick the release day.",
                updated="2026-12-02T13:40:00Z",
            )
        ],
        events=[
            CodeFeedEntry(
                ts="2026-12-02T13:04:42Z",
                card="api-speed",
                kind="milestone",
                text="The faster setting passed every check.",
                source="speed-lab",
            )
        ],
        problems=[
            CodeFeedProblem(file="cards/old.json", reason="format: isn't one of the allowed values")
        ],
        read_at="2026-12-02T13:41:00Z",
        machine="mch_0123456789abcdef",
        machine_name="Workstation",
        unsupported=False,
    ),
    "job_list": JobList(
        jobs=[
            JobEntry(
                id="job-1",
                workspace="/home/user/project",
                instruction="summarize the inbox",
                cadence="every 1 hour",
                deliver_to="window",
                paused=False,
                preset="vllm",
                engine="native",
                grace=7200,
                retries=2,
                retry_delay=600,
                attempt=0,
                max_run=1200,
                then="job-2",
                skip_calendar="/home/user/holidays.ics",
                skip_match="holiday|PTO|OOO",
                # TD-3807: a real receipt, not nulls — an all-null sample
                # would not prove the TypeScript side accepts the values.
                last_run="2026-08-21T15:00:00+00:00",
                last_status="ok",
                last_summary="3 threads need a reply",
                last_session_id="sess-1",
                running=False,
                stopping=False,
            )
        ],
        restorable=["job-0"],
    ),
    "job_runs": JobRuns(
        job_id="job-1",
        runs=[
            JobRunEntry(
                started_at="2026-08-21T15:00:00+00:00",
                scheduled_for="2026-08-21T12:00:00+00:00",
                trigger="schedule",
                status="ok",
                summary="3 threads need a reply",
                session_id="sess-1",
                attempt=2,
                attempts=3,
            ),
            JobRunEntry(
                started_at="2026-08-21T22:45:00+00:00",
                scheduled_for="2026-08-21T12:45:00+00:00",
                trigger="schedule",
                status="missed",
                summary="Skipped the 7:45 AM run — 10 h late",
                session_id=None,
            ),
            JobRunEntry(
                started_at="2026-08-21T23:00:00+00:00",
                scheduled_for="2026-08-21T19:00:00+00:00",
                trigger="schedule",
                status="waiting",
                summary="Run `echo hi`",
                session_id="sess-park",
            ),
            JobRunEntry(
                started_at="2026-08-21T23:30:00+00:00",
                scheduled_for=None,
                trigger="chained",
                status="ok",
                summary="draft ready",
                session_id="sess-chain",
                note="after job-1",
            ),
            JobRunEntry(
                started_at="2026-12-25T15:00:00+00:00",
                scheduled_for="2026-12-25T13:00:00+00:00",
                trigger="schedule",
                status="skipped",
                summary="calendar",
                session_id=None,
            ),
        ],
    ),
    "job_templates": JobTemplates(
        templates=[
            JobTemplateEntry(
                id="weekday-morning-digest",
                name="Weekday morning digest",
                builtin=True,
                instruction="",
                cadence="weekdays at 7:45",
                next_run=None,
                deliver_to="window",
                grace=7200,
                retries=1,
                retry_delay=600,
                max_run=None,
                preset=None,
                engine=None,
                workspace=None,
            ),
            JobTemplateEntry(
                id="tmpl-1",
                name="Inbox digest",
                builtin=False,
                instruction="summarize the inbox",
                cadence=None,
                next_run="tomorrow at 9:00",
                deliver_to="window",
                grace=None,
                retries=0,
                retry_delay=None,
                max_run=1200,
                preset="vllm",
                engine="native",
                workspace="/home/user/project",
            ),
        ]
    ),
    "session_job_source": SessionJobSource(
        session_id="sess-1",
        workspace="/home/user/project",
        preset="vllm",
        engine="grok",
        instruction="summarize the inbox",
    ),
    "job_draft": JobDraftReply(
        ok=True,
        workspace="/ws/proj",
        instruction="summarize the inbox",
        cadence="every 2 hours",
        deliver_to="slack",
        paused=False,
    ),
    "grok_commands": GrokCommands(
        session_id="sess-1",
        commands=[GrokCommand(name="compact", description="Compress history")],
        seq=2,
    ),
    "grok_plan": GrokPlan(
        session_id="sess-1",
        markdown="# Plan\n\nDo the thing.",
        entries=[GrokPlanEntry(content="Step one", status="pending")],
        seq=3,
    ),
    "grok_mode": GrokMode(
        session_id="sess-1",
        mode="plan",
        modes=["default", "plan", "yolo"],
        model="grok-4.6",
        seq=4,
    ),
    "grok_preview": GrokPreview(
        session_id="sess-1",
        kind="image",
        path="/tmp/out.png",
        title="out.png",
        seq=5,
    ),
    "grok_session_list": GrokSessionList(
        sessions=[GrokSessionEntry(id="abc", title="Fix login", cwd="/tmp/proj", updated_at="1")]
    ),
    "transcript": Transcript(ok=True, text="hello from the mic", detail=""),
    "read_aloud_state": ReadAloudState(
        read_aloud=ReadAloudInfo(
            status="downloading", total_bytes=130_738_574, received_bytes=65_369_287
        )
    ),
    "read_aloud_audio": ReadAloudAudio(id="1-0", ok=True, audio_b64="UklGRg=="),
    "email_test_result": EmailTestResult(
        ok=False, error_class="SMTPException", message="auth failed"
    ),
    "github_status": GithubStatus(
        enabled=True,
        connected=False,
        phase="pending",
        user_code="ABCD-1234",
        verification_uri="https://example.test/login/device",
        login=None,
        message="",
    ),
    "microsoft_status": MicrosoftStatus(
        enabled=True,
        connected=True,
        phase="connected",
        account="owner@example.com",
        message="",
    ),
    "google_status": GoogleStatus(
        enabled=True,
        connected=True,
        phase="connected",
        account="owner@example.com",
        message="",
        client_secret_stored=True,
    ),
    "grok_extensions": GrokExtensions(
        items=[GrokExtension(kind="skill", name="review", detail="user")]
    ),
    "set_tier_context_window": SetTierContextWindow(
        preset="local", tier="brain", context_window=32_768
    ),
}


def made_samples(wire: Wire) -> dict[str, BaseModel]:
    """A sample of each message that has none in ``FIXTURES``, by its type."""
    have = {getattr(sample, "type", None) for sample in FIXTURES.values()}
    return missing_samples(wire, {name for name in have if name})


def write_samples(wire: Wire) -> str:
    """The text of ``ui/src/lib/protocol-fixtures.json``."""
    fixtures = {}
    for name, msg in FIXTURES.items():
        fixtures[name] = json.loads(msg.model_dump_json())
    # hello_ack is built as a plain dict, not a Pydantic model. machine_id
    # and desktop_name say which computer answered (TD-5015).
    fixtures["hello_ack"] = json.loads(
        build_hello_ack(machine_id="mid_0123456789abcdef", desktop_name="desk")
    )
    # pair_ok too (TD-5014). The key is a placeholder, never a real one.
    fixtures["pair_ok"] = json.loads(
        build_pair_ok("dev_0123456789ab", "Pixel", "0" * 64, "desk", "mid_0123456789abcdef")
    )
    # Not a message: the verbs a hub forwards for bridged ids (TD-5015). A
    # UI test pins its own list against this one.
    fixtures["forwarded_verbs"] = sorted(FORWARDED_VERBS)
    for name, sample in made_samples(wire).items():
        if name in fixtures:
            raise ValueError(f"{name} is already the name of another sample")
        fixtures[name] = json.loads(sample.model_dump_json())
    return json.dumps(fixtures, indent=2)


def main() -> None:
    output_path = (
        Path(__file__).resolve().parent.parent.parent
        / "ui"
        / "src"
        / "lib"
        / "protocol-fixtures.json"
    )
    text = write_samples(read_wire())
    output_path.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {len(json.loads(text))} fixtures to {output_path}")


if __name__ == "__main__":
    main()
