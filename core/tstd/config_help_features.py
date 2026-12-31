"""Editor help for the feature sections of config.yaml (TD-5203).

The model plane (presets, tiers, keys) is in :mod:`tstd.config_help`, which
merges this table into its own. Values are a description, or a
(description, unit) pair when the docs give a unit.
"""

from __future__ import annotations

S = "seconds"
TOKENS = "tokens"
CHARS = "characters"
BYTES = "bytes"
PERCENT = "percent"

_TIMEOUT = ("How long one request may run.", S)
_ON_OFF_CHANNEL = "Send on this channel. Its destination URL is stored in the keychain."
_HOST_CHANNEL = "The only hostname a send may reach. Empty turns the channel off."

FEATURE_HELP: dict[str, str | tuple[str, str]] = {
    "SearchConfig.base_url": "The first search endpoint, sent the query as ?q=. Empty skips it.",
    "SearchConfig.fallback_base_urls": "Endpoints tried in order after base_url fails. Empty "
    "turns fallback off.",
    "SearchConfig.timeout_seconds": ("How long a search or fetch request may run.", S),
    "SearchConfig.max_results": "Hits returned when a search does not say how many (1 to 20).",
    "SearchConfig.fetch_max_bytes": ("Largest page body web_fetch reads.", BYTES),
    "SearchConfig.fetch_page_chars": ("Page text in one web_fetch window.", CHARS),
    "SearchConfig.fetch_cache_seconds": (
        "How long a fetched page stays in memory, never on disk. 0 turns the cache off.",
        S,
    ),
    "EmbeddingsConfig.enabled": (
        "Turns memory ranking on. Each turn then sends your message and the memory notes "
        "to base_url; off sends nothing."
    ),
    "EmbeddingsConfig.base_url": "Embeddings endpoint, including /v1. Empty turns embeddings off.",
    "EmbeddingsConfig.model": "Embeddings model name. Empty turns embeddings off.",
    "EmbeddingsConfig.timeout_seconds": (
        "How long a request may run before heading-match ranking takes over.",
        S,
    ),
    "EmbeddingsConfig.top_k": "Most topic files kept after MEMORY.md.",
    "EmbeddingsConfig.token_budget": ("Cap on loaded memory.", TOKENS),
    "EmbeddingsConfig.command": "Command that starts the embeddings server. Empty only "
    "attaches to one already running.",
    "ProjectContextConfig.token_budget": (
        "Cap on pinned project files on the brain prompt; the last pin in goes first.",
        TOKENS,
    ),
    "SteeringConfig.claude_global_fallback": "Also read ~/.claude/CLAUDE.md and "
    "~/.claude/skills/ when ~/.tstdesk/AGENTS.md is absent.",
    "SessionConfig.log_max_events": (
        "Most events kept in a session's log; past it the oldest tenth goes.",
        "events",
    ),
    "SessionConfig.send_file_max_bytes": (
        "Largest file send_file may copy into the chat (at most 2 GiB).",
        BYTES,
    ),
    "SessionConfig.artifact_max_bytes": (
        "Most text one artifact shown by show_artifact may hold (at most 2 MiB).",
        BYTES,
    ),
    "SessionConfig.artifact_max_count": (
        "How many artifacts one session keeps in the Artifacts pane.",
        "artifacts",
    ),
    "SessionConfig.send_file_session_max_bytes": (
        "Total of sent files one session may hold.",
        BYTES,
    ),
    "SessionConfig.default_effort": "Reasoning effort a new session starts with until the "
    "picker sets one.",
    "SessionConfig.default_ultracode": "Whether a new session starts with Ultracode on.",
    "ClearToolResultsConfig.enabled": "Clear old tool results before compacting whole turns. "
    "Off goes back to compaction alone.",
    "ClearToolResultsConfig.keep_recent_tool_results": "Newest tool results that are never "
    "cleared.",
    "ClearToolResultsConfig.clear_at_least_tokens": (
        "Skip a clear that would free less than this.",
        TOKENS,
    ),
    "ClearToolResultsConfig.exclude_tools": "Tools whose results are never cleared.",
    "CompactionConfig.summary": "Who writes the summary: the worker model, or a short "
    "extractive summary with no model call.",
    "CompactionConfig.summary_prompt": "Replaces the built-in summary prompt. Empty uses the "
    "built-in one.",
    "CompactionConfig.summary_max_tokens": ("The worker's output cap for one summary.", TOKENS),
    "CompactionConfig.summary_timeout_seconds": (
        "How long the worker may take over one summary before compaction falls back.",
        S,
    ),
    "CompactionConfig.background_percent": (
        "From this share of the compaction budget the summary is written ahead: during the "
        "turn, or after it when one model on your own server does both. 0 is off.",
        PERCENT,
    ),
    "CompactionConfig.reinject_files": "Recent files read again after a compaction. 0 brings "
    "none back.",
    "CompactionConfig.reinject_tokens": ("Most those files may take.", TOKENS),
    "CompactionConfig.fold_at_tokens": (
        "A turn that runs long folds its older steps into one note, with its task list, once "
        "its prompt passes this. A model with a smaller window folds at half its compaction "
        "budget. 0 turns folding off.",
        TOKENS,
    ),
    "ModelConcurrencyConfig.loopback_default": "Calls at once for a server on this computer. "
    "Empty is no limit. A single GPU usually wants 1 or 2.",
    "ModelConcurrencyConfig.remote_default": "Calls at once for any other server. Empty is "
    "no limit.",
    "ModelConcurrencyConfig.endpoints": "Servers with a number of their own, by URL.",
    "EndpointLimit.url": "The server, by URL. Only its scheme, host and port matter.",
    "EndpointLimit.max_concurrent": "Calls that server answers at once.",
    "DelegateConfig.max_iterations": "Model calls one delegated child may make before it "
    "stops with what it has. The session's caps still bound the total.",
    "ConsultConfig.tiers": "Tiers offered the consult tool. None turns it off.",
    "ConsultConfig.max_per_turn": "Consults one turn may make, delegate children included.",
    "WorkflowConfig.max_parallel": "Workers running at once. Size it to what the worker's "
    "server can serve together.",
    "WorkflowConfig.max_tasks": "Most tasks one workflow call may hold.",
    "ModelRefreshConfig.auto": "Refresh in the background. Off leaves it to Settings → Model.",
    "ModelRefreshConfig.every_hours": ("Time between background passes after the first.", "hours"),
    "ShellConfig.read_only": "The read-only list.",
    "ShellConfig.sanitize_env": "Off by default so interactive shells keep user developer "
    "environment variables (daemon internal secrets are still stripped). Turn on to strip all "
    "secret-shaped variables.",
    "ShellReadOnlyConfig.enabled": "Off: every shell command asks again.",
    "ShellReadOnlyConfig.commands": "Read-only entries (program or 'program subcommand') "
    "allowed to auto-run without asking.",
    "ProviderRetryConfig.max_retries": "Retries after the first attempt. After them a turn "
    "waits for the model server and goes on when it answers. 0 turns both off.",
    "ProviderRetryConfig.initial_delay": (
        "Wait before the first retry; each later wait doubles.",
        S,
    ),
    "ProviderRetryConfig.max_delay": ("Ceiling on any single wait.", S),
    "SchedulerConfig.max_run_seconds": (
        "How long one turn may run when its job sets no limit (at most an hour).",
        S,
    ),
    "WorktreeConfig.enabled": "Give each session in a git repository its own worktree and branch.",
    "WorktreeConfig.folder": "Where worktrees go: an absolute path, or one starting with ~. "
    "Empty is worktrees/ in the data folder.",
    "WorktreeConfig.setup_timeout_s": ("How long a workspace's worktree.setup may run.", S),
    "CodeFeedConfig.folder": "The Code feed folder (cards/ and events.jsonl): an absolute path, "
    "or one starting with ~. Empty is code-feed/ in the data folder. TST Desk only reads it.",
    "ComputerUseConfig.command": "Command for the computer-use sidecar. Empty is mock-only: "
    "no real pointer.",
    "ComputerUseConfig.backend": "Which desktop server runs the desktop tools: tst-cu-mcp, or "
    "deskdive to compare an outside one. With deskdive, an empty command runs deskdive mcp. "
    "Restart to apply.",
    "ComputerUseConfig.skip_unchanged_frames": "When the screen has not changed since the "
    "model's last screenshot, send a short note instead of the same image again. The model can "
    "still ask for the image. Off, every screenshot has one.",
    "ComputerUseConfig.browser": "Which browser the model drives: panel is TST Desk's own in "
    "the side panel on macOS, and the Chrome of this computer on Linux and Windows; playwright "
    "is headless Chromium, if installed; mock is for tests.",
    "ComputerUseConfig.browser_program": "Full path of the Chrome, Edge, Chromium or Brave the "
    "agent uses. Empty finds one in the usual places. Restart to apply.",
    "ComputerUseConfig.browser_asks": "Ask before each browser action (open, click, type, "
    "scroll). Off, they run without asking.",
    "ComputerUseConfig.grounding": "Local vision model for click targeting.",
    "ComputerUseConfig.stop_shortcut": "System-wide key combo that stops computer use on the "
    "whole machine, even with TST Desk in the background. It only stops; resume in TST Desk. "
    "Empty turns it off. Takes effect at the next launch.",
    "ComputerUseConfig.local_worker_preset": "Model whose worker tier serves a session after "
    "it uses a desktop or browser tool. Empty never switches.",
    "ComputerUseConfig.max_prompt_images": "How many images a request may keep; the oldest "
    "go first. 0 strips them all.",
    "GroundingConfig.base_url": "Loopback OpenAI-compatible endpoint, including /v1. Empty "
    "turns grounding off.",
    "GroundingConfig.slug": "Model id. Not set: read from /v1/models.",
    "GroundingConfig.timeout_seconds": (
        "How long a locate request may run before the intended point is used.",
        S,
    ),
    "ComputerUseConfig.accessibility": "Desktop tools that read and act on a window's "
    "controls instead of its pixels. Restart to apply.",
    "AccessibilityConfig.enabled": "Offer desktop_windows, desktop_snapshot, desktop_act and "
    "desktop_launch to the model.",
    "AccessibilityConfig.binary": "Path to the agent-desktop binary. Empty looks beside the "
    "app, then on PATH.",
    "AccessibilityConfig.sha256": "The binary's SHA-256. Empty accepts only the pinned 1.0.2 "
    "release. A binary that does not match never runs.",
    "AccessibilityConfig.timeout_seconds": ("How long one agent-desktop command may run.", S),
    "AccessibilityConfig.max_snapshot_chars": (
        "Largest snapshot text. A larger window comes back as a shallow outline.",
        CHARS,
    ),
    "JudgmentsConfig.verification": "Check that a desktop or browser action had its intended "
    "effect.",
    "JudgmentsConfig.semantic_breaker": "Tell an unattended run that keeps acting to no "
    "end to try another way. It goes on.",
    "JudgmentsConfig.candidate_selection": "Add browser_pick: click a page element picked by "
    "description.",
    "JudgmentsConfig.confidence_threshold": "Below this confidence a judgment counts as "
    "unavailable (0 to 1).",
    "JudgmentsConfig.max_state_chars": ("Per-field cap on the state text a judgment sends.", CHARS),
    "JudgmentsConfig.backend": "Where judgments run: the worker tier, or the hosted TypeSafe API.",
    "JudgmentsConfig.typesafe_base_url": "The TypeSafe API URL. Empty falls back to the worker.",
    "JudgmentsConfig.typesafe_model": "The TypeSafe model alias.",
    "JudgmentsConfig.typesafe_credential": "The named key the TypeSafe backend sends.",
    "RemoteConfig.bind": "Tailscale interface or address for the phone listener, used when "
    "Allow remote attach turns on. Never 0.0.0.0.",
    "RemoteConfig.port": "Listener port while remote attach is on: 0, or 1024 to 65535. 0 "
    "reuses the last port. Applies at the next start.",
    "NotifyConfig.slack": "Slack incoming webhook.",
    "NotifyConfig.ntfy": "ntfy topic. Sent without Google, so an alert can come up to 15 "
    "minutes later in the ntfy app from Google's store.",
    "NotifyConfig.discord": "Discord incoming webhook.",
    "NotifyConfig.telegram": "Telegram bot message, with Approve, Deny and Open. On Android, "
    "Telegram's own alerts come through Google. TST Desk's phone app doesn't use it.",
    "NotifyConfig.email": "Email for scheduled job reports.",
    "SlackNotifyConfig.enabled": _ON_OFF_CHANNEL,
    "SlackNotifyConfig.host": _HOST_CHANNEL,
    "SlackNotifyConfig.timeout_seconds": _TIMEOUT,
    "NtfyNotifyConfig.enabled": _ON_OFF_CHANNEL,
    "NtfyNotifyConfig.host": _HOST_CHANNEL,
    "NtfyNotifyConfig.timeout_seconds": _TIMEOUT,
    "DiscordNotifyConfig.enabled": _ON_OFF_CHANNEL,
    "DiscordNotifyConfig.host": _HOST_CHANNEL,
    "DiscordNotifyConfig.timeout_seconds": _TIMEOUT,
    "TelegramNotifyConfig.enabled": _ON_OFF_CHANNEL,
    "TelegramNotifyConfig.host": _HOST_CHANNEL,
    "TelegramNotifyConfig.timeout_seconds": _TIMEOUT,
    "EmailNotifyConfig.enabled": "Send a job's report by email.",
    "EmailNotifyConfig.method": "smtp, or send through Microsoft Graph or Gmail after signing "
    "in on the Email page.",
    "EmailNotifyConfig.host": "SMTP hostname, the only host a send may reach.",
    "EmailNotifyConfig.port": "SMTP port: 587 with starttls, 465 with tls.",
    "EmailNotifyConfig.security": "starttls upgrades the connection; tls is implicit TLS.",
    "EmailNotifyConfig.username": "SMTP sign-in name. The password is in the keychain.",
    "EmailNotifyConfig.from_address": "The From address.",
    "EmailNotifyConfig.timeout_seconds": ("How long one send may run.", S),
    "ConnectorsConfig.github": "GitHub App sign-in on this device.",
    "ConnectorsConfig.microsoft": "Microsoft sign-in for job email.",
    "ConnectorsConfig.google": "Google sign-in for job email.",
    "GithubConnectorConfig.client_id": "Public GitHub App client id. Empty turns the connector "
    "off.",
    "GithubConnectorConfig.api_host": "REST API hostname.",
    "GithubConnectorConfig.web_host": "Device sign-in hostname.",
    "GithubConnectorConfig.timeout_seconds": ("How long one GitHub call may run.", S),
    "MicrosoftConnectorConfig.client_id": "Public client id of the app registration. Empty "
    "turns it off.",
    "MicrosoftConnectorConfig.tenant": "common, organizations, consumers, a tenant id or a domain.",
    "MicrosoftConnectorConfig.login_host": "Sign-in hostname.",
    "MicrosoftConnectorConfig.graph_host": "Graph API hostname.",
    "MicrosoftConnectorConfig.timeout_seconds": ("How long one call may run.", S),
    "MicrosoftConnectorConfig.sign_in_timeout_seconds": (
        "How long sign-in waits for the browser to come back.",
        S,
    ),
    "GoogleConnectorConfig.client_id": "OAuth client id. Empty turns it off. The client "
    "secret is in the keychain.",
    "GoogleConnectorConfig.auth_host": "Sign-in hostname.",
    "GoogleConnectorConfig.token_host": "Token hostname.",
    "GoogleConnectorConfig.userinfo_host": "Account info hostname.",
    "GoogleConnectorConfig.gmail_host": "Gmail API hostname.",
    "GoogleConnectorConfig.timeout_seconds": ("How long one call may run.", S),
    "GoogleConnectorConfig.sign_in_timeout_seconds": (
        "How long sign-in waits for the browser to come back.",
        S,
    ),
    "SpeechConfig.enabled": "Show the hold-to-talk control. The dictation switch sets this.",
    "SpeechConfig.base_url": "OpenAI-compatible transcriptions root, including /v1. Empty "
    "uses voice.base_url.",
    "SpeechConfig.model": "The transcriptions model. Empty lets the server choose.",
    "SpeechConfig.timeout_seconds": ("How long a transcription may run.", S),
    "SpeechConfig.credential": "Named key sent as a bearer token. Empty sends none.",
    "AutonomyConfig.runtime": "Rootless container runtime for autonomous runs: a command on "
    "PATH or an absolute path.",
    "AutonomyConfig.image": "Container image those runs use. Pull it first: runs never pull.",
    "AutonomyConfig.check_every": "Autonomous turns between validator drift checks.",
    "AutonomyConfig.verify": "After a write turn: review it, ask first, or never.",
    "AutonomyConfig.verify_max_prompt_tokens": (
        "Cap on that review's prompt. Not set: 60% of the validator's window.",
        TOKENS,
    ),
    "EngineConfig.kind": "native is the built-in three-tier loop; grok runs the installed "
    "Grok Build CLI.",
    "EngineConfig.binary": "Path to the grok program. Empty: PATH, then ~/.grok/bin/grok.",
    "VoiceConfig.base_url": "OpenAI-compatible /v1 root for dictation, used when "
    "speech.base_url is empty.",
    "VoiceConfig.credential": "Named key to send; needed when base_url is off this computer.",
    "VoiceConfig.timeout_seconds": ("How long a transcription may run.", S),
    "ReadAloudConfig.model_url": "Folder the Kokoro voice model is downloaded from. Empty turns "
    "the download off.",
    "ReadAloudConfig.packages_url": "Folder the libraries that run it are downloaded from.",
    "PowerConfig.stay_awake": "mains: the computer stays awake while an agent works, or a server "
    "it left running, and it is plugged in. always: on battery too. A closed lid and Sleep in "
    "the menu still count.",
    "McpConfig.servers": "Your MCP servers, by id.",
    "McpConfig.tool_search": "When MCP tool schemas stay out of requests until tool_search "
    "loads them.",
    "McpServerConfig.transport": "stdio runs command; http talks to url.",
    "McpServerConfig.command": "Program and arguments of a stdio server.",
    "McpServerConfig.url": "An http server's endpoint. Off this computer it needs "
    "allow_remote and https.",
    "McpServerConfig.enabled": "Off skips the server.",
    "McpServerConfig.timeout_seconds": ("Longest silence in a tool call. Not set: 30.", S),
    "McpServerConfig.startup_timeout_seconds": ("Time for each handshake step. Not set: 8.", S),
    "McpServerConfig.max_call_seconds": ("Hard cap on one tool call. Not set: 600.", S),
    "McpServerConfig.env": "This stdio server's own environment values.",
    "McpServerConfig.inherit_env": "Your environment variables this stdio server needs, by "
    "name. Others are not passed, except PATH, HOME and the like.",
    "McpServerConfig.headers": "Extra headers on every request to an http server.",
    "McpServerConfig.read_only_tools": "This server's tools that only read; plan mode lets "
    "only these run.",
    "McpServerConfig.allow_remote": "Let an http url be off this computer, over https only.",
    "McpServerConfig.use_proxy": "Send this server through network.proxy. Off keeps it direct.",
    "NetworkConfig.ca_file": "A PEM file of certificates to trust as well as this computer's "
    "own store: your organisation's root, say.",
    "NetworkConfig.proxy": "A proxy for requests that leave this computer: an http or "
    "https address with its host and port, and no password. A model on this computer "
    "never uses it.",
    "AuditConfig.forward": "off forwards nothing; jsonl appends each audit row, redacted, "
    "with its row hash, to audit.jsonl in the data folder (owner-only, rotated by size); "
    "oslog writes it to this computer's own log. Nothing is sent over the network.",
    "McpToolSearchConfig.mode": "auto holds schemas back past threshold_percent of a tier's "
    "window; always holds them back; off sends them all.",
    "McpToolSearchConfig.threshold_percent": (
        "Share of a tier's context window MCP tool definitions may take under auto.",
        PERCENT,
    ),
    "HooksConfig.session_start": "Commands run when a session's loop starts.",
    "HooksConfig.user_prompt": "Commands run on each message you send, before the model sees "
    "it. One can block it.",
    "HooksConfig.before_tool": "Commands run before a tool call that would run or ask. One "
    "can block it.",
    "HooksConfig.after_tool": "Commands run after a tool call succeeds; what they print goes "
    "back with the result.",
    "HooksConfig.stop": "Commands run when the model ends a turn. One can send it back to work.",
    "HooksConfig.after_write": "Formatters or linters run on the files each write changed.",
    "HookEntry.command": "A shell command, run in the session's folder with the event as "
    "JSON on stdin.",
    "HookEntry.timeout_seconds": ("How long it may run.", S),
    "HookEntry.tools": "before_tool and after_tool only: tool-name globs it runs for. Empty "
    "is every tool.",
    "HookEntry.name": "A label for the inspector.",
    "AfterWriteHook.name": "Label in the timeline. Empty is the program's name.",
    "AfterWriteHook.command": "Program and arguments, run without a shell. An item {files} "
    "becomes the changed files.",
    "AfterWriteHook.match": "Which changed files it runs on: globs on the file name, or on "
    "the path when they contain /.",
    "AfterWriteHook.timeout_seconds": ("How long it may run.", S),
    "LspConfig.servers": "Language servers, first match wins. Empty starts none.",
    "LspConfig.idle_seconds": ("Shut down a server unused this long.", S),
    "LspConfig.max_diagnostics": "Most problems listed per file in one write's result.",
    "LspServerConfig.name": "Label in the note to the model. Empty is the program's name.",
    "LspServerConfig.command": "Program and arguments, speaking LSP over stdio, never a socket.",
    "LspServerConfig.match": "Which files it handles: globs on the file name, or on the path "
    "when they contain /.",
    "LspServerConfig.language_id": "LSP language id sent when a file opens, such as python.",
    "LspServerConfig.init_options": "Sent as the server's initializationOptions.",
    "LspServerConfig.start_timeout_seconds": ("How long the initialize handshake may take.", S),
    "LspServerConfig.request_timeout_seconds": ("How long one lookup may take.", S),
    "LspServerConfig.diagnostics_wait_seconds": (
        "After a write, how long to wait for diagnostics. 0 turns that off.",
        S,
    ),
}
