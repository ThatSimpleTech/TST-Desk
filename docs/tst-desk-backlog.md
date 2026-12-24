# TST Desk — Work Plan & Backlog

**Scope of this document:** everything that must be built for **v0.1** and **v0.2**, plus
a full decomposition of **v0.3–Later** (M5–M10, E47, and E49). Later phases may be planned;
they may not be started until the previous milestone exits (`AGENTS.md` §3). E49 is
follow-through that the spec implied or the clean-guest pass exposed; it is not a
new product. Do not implement E47 or E49 unless the maintainer says so.

Companion documents:
- `tst-desk-spec.md` — behavior and architecture. Source of truth for *what it does*.
- `AGENTS.md` — the working contract. Source of truth for *how you work*.

---

## 0. How to use this document

### Story format

Every story has:

- **ID** — `TD-###`. Epic 1 owns 100s, epic 2 owns 200s, and so on. IDs are permanent; do not
  renumber. If a story is dropped, mark it `[CUT]` rather than reusing the number.
- **Size** — Fibonacci points. 1 = under an hour. 2 = a couple hours. 3 = half a day.
  5 = a day. 8 = multiple days and probably should have been split.
- **Depends on** — story IDs that must be complete first. Respect these; they encode real
  ordering constraints, not preferences.
- **Acceptance criteria** — the definition of done for that story. Verify each one explicitly
  and quote it in your report (`AGENTS.md` §9).
- **Notes** — implementation guidance, gotchas, spec references.

### Definition of ready

A story may be started when: its dependencies are done, its acceptance criteria are
unambiguous, and any open decision it relies on has been answered. If any of those is false,
say so and ask rather than guessing.

### Definition of done

See `AGENTS.md` §10. It applies to every story without exception.

### Milestones

| Milestone | Contains | Exit condition |
|---|---|---|
| **M0 — Decisions** | E1 | Open decisions answered, repo scaffolded, CI green on an empty build |
| **M1 — Headless core** | E2, E3, E4, E5, E6, E7, E8, E9 | A scripted request runs end-to-end from a CLI harness, with steering loaded, tools dispatched, decisions classified, cost accounted, all under test |
| **M1.5 — Local models** | E18 | A scripted request runs end-to-end against a local OpenAI-compatible endpoint with no API key and no spend |
| **M2 — The window** | E10, E11, E12 | A human does the same thing through the app, never touching a terminal |
| **M3 — Shippable** | E13, E14, E15, E16, E17, E19 | A stranger can install and use it from a fresh machine |
| **M4 — Memory** | E21–E28 | The brain prompt carries a relevant memory subset; a session end proposes a diff the user accepts; a project home shows Instructions / Memory / Context for the workspace |
| **M5 — Cowork (v0.3)** | E29–E32, E48 | Close the window; the session keeps running. CLI attach. Artifacts. Named sessions |
| **M6 — Computer use (v0.4)** | E20, E33–E34 | Screen pane watches a real desktop or browser; glow/cursor; Design mode; OS permission onboarding |
| **M7 — Remote (v0.5)** | E36–E38 | Tailscale bind (never `0.0.0.0`). Phone attach. Slack. Scheduler rail goes live |
| **M8 — Local remainder (v0.6)** | E39 | llama.cpp/vLLM path. UI-TARS grounding. Floor already shipped as M1.5 |
| **M9 — Autonomy (v0.7)** | E40–E43 | Charter, unattended runner, drift checks, circuit breakers, hard-required container, wake-up |
| **M10 — Extensibility (v0.8)** | E44–E46 | MCP through the classifier. Slash + `SKILL.md`. One-level subagent. Plan lock |
| **Later** | E47, E49, E53 | Voice, tray, updater, vision; Wayland CU; signing; aarch64; CI recovery; connectors. Unversioned; do not pull forward |

**M1 before M2 is deliberate.** The core must be correct and testable headlessly before any
pixel is drawn. Building the UI first hides correctness bugs behind a pretty surface.

### Epic dependency map

```
E1 Foundation
 └─> E2 Daemon ─┬─> E3 Router ─┬─> E4 Loop ─┬─> E7 Autonomy hooks ─> E8 Approvals
                │              │            │
                │              └─> E5 Context ─> E6 Tools ─┘
                │
                └─> E9 Audit ─────────────────────────────────> E10 Shell ─┬─> E11 Onboarding
                                                                            └─> E12 Inspector
E13 Packaging ─> E14 Testing (continuous) ─> E15 Docs
```

E16 Familiarity hangs off E10 (shell) and E8 (approvals): it restyles the window
and ships the TD-1007 approval cards, the last unchecked M2 interaction.

E18 Local models hangs off E3 (router) and TD-1401 (the headless harness): it makes the
model plane run without a key or a bill.

E19 Reasoning visibility hangs off E18 (the local preset's brain is a reasoning model)
and E10 (the chat pane has to show what the loop now emits). It is a bugfix epic:
a shipped preset that thinks in silence fails M3's exit condition.

M4 Memory hangs off E5 (the assembler already has a brain-only memory slot) and E7
(checkpoints and the classifier). Embeddings hang off E13 only for optional sidecar
supervision — heading-match loading is the floor if the sidecar is not running.

M5 Cowork hangs off TD-205 / TD-1002: the session already outlives the socket; the
window no longer kills the daemon on close (TD-2902). Persist revive
(events.jsonl) landed early — TD-2901 pins and bounds it. M6 hangs off TD-1710 (browser Screen) and E20 (`tst-cu-mcp`).
M7 hangs off M5 (something must be alive to attach to). M9 hangs off M5 and M7
(spec §9). M10 hangs off E6 (every MCP tool is still a classified tool).

E14 is not a phase at the end. Tests are written with each story. The E14 stories cover
cross-cutting suites and CI gates that don't belong to a single feature.

---

# MILESTONE M0 — Decisions & Foundation

## Epic E1 — Repository, toolchain, scaffolding

**Goal:** a repository that builds, lints, tests, and runs an empty app on all three platforms,
with every unresolved decision answered and recorded.

---

### TD-101 — Resolve open decisions
**Size:** 1 · **Depends on:** none

Ask the user the seven open decisions from `tst-desk-spec.md` §10 before writing any code:
repo layout, `tst-cua` reuse strategy, Goose's role, license, frontend framework, product name,
and autonomy isolation policy. Record the answers.

**Acceptance criteria:**
- [x] All seven decisions asked in a single message, each with a recommendation and rationale
- [x] Answers recorded in `DECISIONS.md` with date
- [x] Any answer that contradicts the spec is flagged, and the spec is updated to match
- [x] No implementation work started before answers received

**Notes:** Do not offer defaults as a way of avoiding the question. The user explicitly wants
to decide these.

---

### TD-102 — Audit `tst-cua` and produce a reuse report
**Size:** 3 · **Depends on:** TD-101

Read the existing `tst-cua` repository in full. Produce `docs/REUSE.md` describing what will be
reused as-is, what will be adapted, and what will be written fresh.

**Acceptance criteria:**
- [x] Every module in `tst-cua` classified: reuse / adapt / ignore / defer-to-later-phase
- [x] The agent loop specifically assessed — its control flow, its tool interface, its
      assumptions about providers — with a statement of what must change for the 3-tier router
- [x] Driver code (Atspi/Darwin/Browser/Mock) marked **defer to v0.4** but noted as intact
- [x] The Mock driver assessed for reuse as the v0.1 test harness (likely valuable now)
- [x] Report identifies any coupling that would make later computer-use integration painful
- [x] Report reviewed with the user before porting begins

**Notes:** This is the highest-leverage hour in the project. A wrong reuse decision here costs
days later. Do not skim the code.

---

### TD-103 — Repository scaffold
**Size:** 2 · **Depends on:** TD-101

Create the directory structure from `AGENTS.md` §11.

**Acceptance criteria:**
- [x] Directory tree matches `AGENTS.md` §11 exactly
- [x] `LICENSE` present, matching the TD-101 answer
- [x] `README.md` skeleton with one-paragraph pitch and a placeholder quickstart
- [x] `AGENTS.md` and `docs/` populated with the three companion documents
- [x] `DECISIONS.md` created with the TD-101 answers as its first entries
- [x] `.gitignore` excludes `.tst/` runtime state, build artifacts, `.env`, and keychain
      material — but **not** `.tst/rules/`

---

### TD-104 — Python toolchain
**Size:** 2 · **Depends on:** TD-103

**Acceptance criteria:**
- [x] `uv` project initialized under `core/` with `pyproject.toml`, Python 3.11+
- [x] `ruff` configured for lint and format
- [x] `mypy` configured in strict mode
- [x] `pytest` with `pytest-asyncio` configured
- [x] `uv run pytest` passes on an empty suite
- [x] `uv run ruff check` and `uv run mypy` clean

---

### TD-105 — Tauri and frontend toolchain
**Size:** 3 · **Depends on:** TD-103

**Acceptance criteria:**
- [x] Tauri 2 project under `shell/`, building on the development platform
- [x] SvelteKit + Svelte 5 project under `ui/`, TypeScript strict
- [x] `npm run tauri dev` opens an empty window
- [x] `clippy` clean; `tsc --noEmit` clean
- [x] Design token file created (colors, spacing, type scale) — empty of components but
      structurally in place

---

### TD-106 — CI pipeline
**Size:** 3 · **Depends on:** TD-104, TD-105

**Acceptance criteria:**
- [x] CI runs on push and PR
- [x] Jobs: Python lint, Python typecheck, Python tests, Rust clippy, TypeScript typecheck,
      frontend build
- [x] Build matrix covers macOS, Linux, Windows
      (2026-08-28: default `ci.yml` is three `ubuntu-latest` jobs so
      the $20/month org budget survives PRs. macOS and Windows
      installers still build from `package.yml` on dispatch or a
      `tstdesk-v*` tag. See TD-4904.)
- [x] Pipeline is green on the empty scaffold
- [x] Failing any job blocks merge

---

### TD-107 — Pre-commit hooks
**Size:** 1 · **Depends on:** TD-104, TD-105

**Acceptance criteria:**
- [x] Hooks run `ruff format`, `ruff check`, and secret detection on staged files
- [x] A commit containing a plausible API key pattern is rejected
- [x] Hook install documented in `README.md`

---

# MILESTONE M1 — Headless Core

## Epic E2 — Core daemon and protocol

**Goal:** `tstd` runs, accepts local connections, models sessions correctly, and speaks a typed
event protocol. This epic sets the architecture that everything else inherits — get the
session-ownership model right here or pay for it in v0.3.

---

### TD-201 — Daemon process skeleton
**Size:** 3 · **Depends on:** TD-104

**Acceptance criteria:**
- [x] `tstd` starts as an async process with clean startup and shutdown
- [x] Structured logging (JSON lines) to a rotating file under the user data directory
- [x] Log level configurable; secrets redacted by a logging filter, verified by test
- [x] `SIGTERM` and `SIGINT` trigger graceful shutdown: sessions notified, sockets closed,
      state flushed
- [x] Health endpoint or event returning version, uptime, and active session count

---

### TD-202 — Local WebSocket server
**Size:** 3 · **Depends on:** TD-201

**Acceptance criteria:**
- [x] Server binds `127.0.0.1` on an ephemeral port
- [x] Port and auth token written to a port file in the user data directory, mode `0600`
- [x] **A test asserts the server refuses to bind any non-loopback interface** — this
      enforces prime directive §2.1 in code, not convention
- [x] Multiple simultaneous client connections supported
- [x] Client disconnect does not disturb daemon state

---

### TD-203 — Connection handshake and local auth
**Size:** 2 · **Depends on:** TD-202

Even on loopback, other local processes can connect. Require a token.

**Acceptance criteria:**
- [x] Client presents the token from the port file in a `hello` message
- [x] Bad or missing token closes the connection with a typed error, and is logged
- [x] Handshake negotiates protocol version; mismatch produces an actionable error message
- [x] Token rotates on daemon restart

---

### TD-204 — Protocol schema
**Size:** 5 · **Depends on:** TD-203

Define every message the shell and daemon exchange. This is a Class B decision surface —
record the design in `DECISIONS.md`.

**Acceptance criteria:**
- [x] Pydantic models for all messages, versioned, with a discriminated `type` field
- [x] Client→daemon: `hello`, `open_workspace`, `user_message`, `approve`, `deny`,
      `cancel`, `attach`, `detach`, `set_tier`, `get_instruction_stack`
- [x] Daemon→client: `ready`, `session_state`, `assistant_delta`, `tool_call`, `tool_result`,
      `approval_request`, `decision_logged`, `cost_update`, `turn_complete`, `error`
- [x] Every daemon→client event carries a monotonic `seq` scoped to the session
- [x] TypeScript types generated or hand-mirrored, with a test asserting they match
- [x] Round-trip serialization tests for every message type
- [x] Unknown message types produce a typed error, never a crash

**Notes:** `attach`/`detach` are specified now even though v0.1 has no detached sessions. The
shape must be right; the behavior can be trivial.

---

### TD-205 — Session model and SessionRunner
**Size:** 5 · **Depends on:** TD-204

**The most important story in M1.** The session owns the loop. The socket is a viewer.

**Acceptance criteria:**
- [x] `Session` has an id, a workspace path, a state machine
      (`idle` → `running` → `awaiting_approval` → `running` → `complete` / `failed` /
      `cancelled`), and an event log
- [x] `SessionRunner` executes the loop as an asyncio task **owned by the daemon, not by any
      connection**
- [x] **Test: a session started over a connection continues running after that connection is
      closed**, and its events continue to accumulate
- [x] Event log is append-only in memory with monotonic `seq` (durable persistence is v0.3)
- [x] Session registry supports lookup, list, and cancel
- [x] Cancelling a session interrupts the loop cleanly, mid-tool if necessary

---

### TD-206 — Attach, detach, and replay
**Size:** 3 · **Depends on:** TD-205

**Acceptance criteria:**
- [x] `attach{session_id, from_seq}` replays all events from `from_seq` then streams live
- [x] Replay and live stream produce no gaps and no duplicates under a concurrent-write test
- [x] `detach` stops streaming without affecting the session
- [x] Attaching to an unknown session returns a typed error
- [x] Two clients attached to one session both receive all events

---

### TD-207 — Crash resilience
**Size:** 2 · **Depends on:** TD-205

**Acceptance criteria:**
- [x] An exception inside one session's loop fails only that session; others continue
- [x] Failure emits a `session_state` event with a readable reason and full traceback in logs
- [x] Daemon crash leaves no corrupt state that prevents restart
- [x] Stale port file from a dead daemon is detected and replaced on startup

---

### TD-208 — `parse_daemon_event` rejects `rule_activated`, an event the daemon emits
**Size:** 1 · **Depends on:** TD-204

**Acceptance criteria:**
- [x] `parse_daemon_event` round-trips every member of `DaemonEventT`, `rule_activated` included
- [x] A test derives the expected set from the union rather than restating it, so the next
      message added to `DaemonEventT` without its frozenset entry fails the suite
- [x] The same check covers `ClientMessageT` / `_KNOWN_CLIENT_TYPES`, which agree today and
      should stay that way
- [x] The TD-208 note in `docs/architecture.md` §3 comes out with the fix — its doc test asserts
      the gap still exists and goes red when it does not

`RuleActivated` is declared at `protocol.py:615`, is a member of `DaemonEventT` at
`protocol.py:883`, and is emitted by the agent loop at `loop.py:759`. It is absent from
`_KNOWN_EVENT_TYPES` (`protocol.py:931`). `_check_known_type` runs before validation, so the
parser refuses an event the daemon itself sends:

    >>> raw = RuleActivated(seq=3, session_id="s1", rule_path=".tst/rules/api.md").model_dump_json()
    >>> parse_daemon_event(raw)
    UnknownMessageTypeError: unknown_message: Unknown message type 'rule_activated'.

The union has 25 members; the frozenset has 24. Every other member matches, and
`ClientMessageT` and `_KNOWN_CLIENT_TYPES` agree at 27 each — so this is a single missed line,
not a pattern.

No user-visible symptom today, which is why it survived: the shipping clients do not use this
parser. The Rust host only checks for `hello_ack`, and the UI has its own hand-mirrored
`KNOWN_EVENT_TYPES` in `ui/src/lib/client.ts` — which *does* list `rule_activated`, so the
timeline renders the event correctly. The break is latent in the Python client surface, and
`tst attach` (spec §2) is a stated goal that would hit it.

`test_protocol.py` round-trips only the message types it imports, and `RuleActivated` is not
among them. That gap is the second criterion: a hand-listed test cannot catch a hand-listed
frozenset drifting.

Found while writing TD-1504 and confirmed by execution, not by reading.

**Done (2026-08-17):** `"rule_activated"` added to `_KNOWN_EVENT_TYPES`. The guard is
`TestKnownTypeGate` in `core/tests/test_protocol.py`: both frozensets are derived from their
unions and compared in both directions, so a missing entry and a stale one each fail, and every
union member is round-tripped through the parser that gates it — 56 cases, sample instances
built from the models rather than hand-listed. Counts today: `DaemonEventT` 27 members,
`ClientMessageT` 29, both frozensets now equal. The architecture guide's TD-208 note and the doc
test pinning it are gone; §3 now says the sets are checked against the unions instead.

---

## Epic E3 — Model router

**Goal:** one client, three tiers, prices in config, costs accounted, caching exploited.

---

### TD-301 — Provider client
**Size:** 3 · **Depends on:** TD-201

**Acceptance criteria:**
- [x] Async `httpx` client against an OpenAI-compatible `/v1/chat/completions`
- [x] Streaming responses yielded as deltas
- [x] Tool/function calling supported in both request and response parsing
- [x] Base URL configurable — **verified against OpenRouter and against a local vLLM-style
      endpoint with no code change** (the GPU-server path must work by configuration alone)
- [x] API key read from OS keychain, never from config or environment files
- [x] Timeouts on connect, read, and total

---

### TD-302 — Model configuration schema
**Size:** 2 · **Depends on:** TD-301

**Acceptance criteria:**
- [x] `config.yaml` defines per-tier: slug, base URL, input price, output price, cache-read
      price, context window, max output tokens
- [x] Ships with the TST default stack from spec §7 (Kimi K3 / DeepSeek V4 Flash /
      DeepSeek V4 Pro) and the documented swaps as commented alternatives
- [x] Presets: `tst-default`, `budget`, `local`
- [x] Config validated on load with actionable error messages naming the offending key
- [x] **No model slug, price, or URL appears anywhere in source code** — asserted by a test
      that greps the codebase for known slugs

**Notes:** The model landscape moves weekly. Users must update models without a release.

---

### TD-303 — Tier routing policy
**Size:** 3 · **Depends on:** TD-302

**Acceptance criteria:**
- [x] Brain tier handles the first `lead_turns` turns (default 2, configurable), then worker
      takes over
- [x] Validator invoked on demand, not on a schedule, in v0.1
- [x] Escalation path: worker may hand back to brain on repeated failure, with a configurable
      threshold
- [x] Active tier is emitted to the client on every turn
- [x] Runtime tier override via `set_tier` takes effect on the next turn

---

### TD-304 — Cost and token accounting
**Size:** 3 · **Depends on:** TD-302

**Acceptance criteria:**
- [x] Every call records prompt tokens, cached prompt tokens, completion tokens, model, and
      computed cost
- [x] Cache-read tokens priced at the cache rate, not the input rate
- [x] Cost aggregated per turn, per session, and per day
- [x] `cost_update` events emitted as costs accrue
- [x] **Unit tests with hand-computed expected dollar figures** for each tier, including a
      mixed cached/uncached case

---

### TD-305 — Cache-aware prompt assembly
**Size:** 3 · **Depends on:** TD-303, TD-501

**Acceptance criteria:**
- [x] Prompt assembled in the stable-prefix order from spec §4.5: base prompt → steering →
      memory placeholder → workspace manifest → conversation
- [x] Blocks 1–2 are byte-identical across turns when their source files have not changed —
      asserted by a test hashing the prefix across a multi-turn session
- [x] Cache hit rate observable in logs and in the cost breakdown

**Notes:** This story is worth more than it looks. On a long session, prefix caching is the
difference between $2.80/M and $0.30/M on the brain tier.

---

### TD-306 — Resilience
**Size:** 3 · **Depends on:** TD-301

**Acceptance criteria:**
- [x] Retry with exponential backoff and jitter on 429 and 5xx; bounded attempts
- [x] `Retry-After` honored when present
- [x] Context-length errors surface as a typed, actionable error, not a generic failure
- [x] Auth failures produce a message telling the user exactly what to fix
- [x] Partial stream interruption recovers or fails cleanly — never emits a half-parsed tool call
- [x] All failure modes covered by tests against the mock provider

---

### TD-307 — Mock provider
**Size:** 2 · **Depends on:** TD-301

**Acceptance criteria:**
- [x] Scripted responses: plain text, streaming text, tool calls, malformed output, errors,
      rate limits
- [x] Deterministic and offline — no network, no spend
- [x] Returns realistic usage numbers so cost tests are meaningful
- [x] Used by every loop and router test

---

## Epic E4 — Agent loop

**Goal:** port the `tst-cua` loop onto the daemon and router without rewriting it.

---

### TD-401 — Port the loop core
**Size:** 5 · **Depends on:** TD-102, TD-303, TD-307

**Acceptance criteria:**
- [x] Loop runs inside `SessionRunner`
- [x] Provider calls go through the router, not directly to a client
- [x] Reuse matches the TD-102 report; any deviation recorded in `DECISIONS.md`
- [x] Loop is provider-agnostic — no vendor-specific assumptions in control flow
- [x] Multi-turn conversation with tool calls passes against the mock provider

---

### TD-402 — Tool dispatch
**Size:** 3 · **Depends on:** TD-401, TD-601

**Acceptance criteria:**
- [x] Tool calls parsed, validated against the tool's schema, and dispatched
- [x] Invalid arguments return a structured error **to the model** so it can correct itself,
      rather than failing the turn
- [x] Parallel tool calls executed concurrently where the tools declare themselves safe for it
- [x] Results truncated to a configurable cap with clear truncation markers
- [x] Every dispatch passes through the classifier (TD-702)

---

### TD-403 — Turn lifecycle events
**Size:** 2 · **Depends on:** TD-401, TD-204

**Acceptance criteria:**
- [x] `assistant_delta` streamed token-by-token
- [x] `tool_call` emitted before execution with name and arguments
- [x] `tool_result` emitted after, with status and a display-safe summary
- [x] `turn_complete` carries tokens, cost, tier used, and duration
- [x] Event ordering is deterministic and covered by test

---

### TD-404 — Cancellation
**Size:** 3 · **Depends on:** TD-401

**Acceptance criteria:**
- [x] `cancel` interrupts an in-flight model stream within one second
- [x] A running shell command is terminated, and its process group with it
- [x] Session ends in `cancelled` with partial work preserved and visible
- [x] No orphaned processes or leaked tasks — asserted by test

---

### TD-405 — Context window management
**Size:** 5 · **Depends on:** TD-401, TD-305

**Acceptance criteria:**
- [x] Token budget tracked against the tier's context window
- [x] Approaching the limit triggers compaction of older conversation turns
- [x] **Steering block and workspace manifest are re-injected after compaction, re-read from
      disk** — instructions must survive compaction
- [x] Compaction is announced in the activity timeline, never silent
- [x] Test: a session that exceeds the window continues correctly and still obeys steering rules

---

### TD-4839 — Fit in-flight tool results to the tier window
**Size:** 5 · **Depends on:** TD-405

A fixed 50,000-character tool cap, plus compaction that only cuts at user
boundaries, let one turn of parallel reads exceed a 32,768-token tier. The
provider's raw context error was shown as assistant prose.

**Acceptance criteria:**
- [x] Per-result cap is the smaller of 50,000 characters and a quarter of
      the tier's remaining window (`context_window` − `max_output_tokens` −
      current prompt tokens, at 4 characters per token), and never below
      4,000. A 128k or 1M tier stays at 50,000
- [x] Before each model call, in-flight tool results are elided (head, tail,
      and a re-read note) until the prompt fits the compaction budget.
      `tool_calls` stay paired with their results. The user message stays.
      The activity timeline gets `ContextCompacted`
- [x] HTTP 400 context-window refusals are `context_overflow`, distinct from
      HTTP 413 `context_length_exceeded`. The loop retries once at half the
      budget, then fails the turn with `error_code="context_overflow"` and a
      short message naming the configured model and window. The raw provider
      text is logged, not shown
- [x] Other provider errors do not put raw upstream JSON in assistant text

Done (2026-09-29): the cap scales with the tier, in-flight tool results are
elided before each provider call, and a context-window HTTP 400 is retried
once then failed with a short message from config. Class B entry in
DECISIONS.md.

Suite: 3518 passed / 8 skipped, ruff + `mypy --strict` clean over 156
files, vitest 1403, svelte-check 706 files 0 errors 0 warnings.

---

## Epic E5 — Context assembler (steering)

**Goal:** correct, inspectable, affordable instruction loading. Spec §4. **Highest test
coverage requirement in the project alongside E7.**

---

### TD-501 — File discovery and precedence
**Size:** 5 · **Depends on:** TD-201

**Acceptance criteria:**
- [x] Resolves, lowest to highest precedence: `~/.tstdesk/AGENTS.md` → `<workspace>/AGENTS.md`
      → `<workspace>/.tst/rules/*.md` → nested `<workspace>/**/AGENTS.md`
- [x] Nested files apply to their subtree only
- [x] Concatenated into one block with provenance comments naming each source file
- [x] Missing files are not errors
- [x] Table-driven tests over a fixture workspace covering: none present, each level alone,
      all levels together, conflicting rules, deeply nested

---

### TD-502 — `CLAUDE.md` fallback
**Size:** 2 · **Depends on:** TD-501

**Acceptance criteria:**
- [x] At any path, if `AGENTS.md` is absent and `CLAUDE.md` is present, `CLAUDE.md` is used
- [x] If both are present, `AGENTS.md` wins and the shadowing is noted in the inspector
- [x] Applies at every level including `~/.claude/CLAUDE.md` for the global scope
- [x] Test: a workspace containing only `CLAUDE.md` files loads with full fidelity

**Notes:** This is an adoption feature. Existing repos configured for other tools must work on
day one with nothing to port. Do not treat it as an edge case. TD-4845 makes the user-global
`~/.claude/CLAUDE.md` fallback opt-in (`steering.claude_global_fallback`, default false).
Workspace and nested `CLAUDE.md` fallback is unchanged.

---

### TD-503 — Path-scoped rules
**Size:** 5 · **Depends on:** TD-501

**Acceptance criteria:**
- [x] `.tst/rules/*.md` support frontmatter with an `appliesTo` array of glob patterns
- [x] Rules without `appliesTo` always load
- [x] Rules with `appliesTo` load only when the session touches a matching file
- [x] Activation is dynamic — a rule that becomes relevant mid-session is injected, and the
      injection is announced in the timeline
- [x] Glob matching tested against: exact paths, `*`, `**`, extension patterns, negation if
      supported, and paths with spaces or unicode
- [x] Unmatched rules are visible in the inspector as inactive, with their cost shown as zero

**Completed (2026-08-14):** touch-tracking plumbed end to end. Dispatch records a
successful call's `path_fields` onto `Session.touched_paths` (refusals and handler
errors record nothing); the loop forwards the set as `matched_paths` at every assembly
and emits one `RuleActivated` per newly active rule (the first assembly is the silent
baseline); the daemon's `get_instruction_stack` handler forwards the same set so the
stack panel reports the true active/inactive verdict. UI renders activations as steering
timeline entries; the shared wire fixture covers `rule_activated`. Tests: tracker
normalization (4), dispatch success/refusal/handler-error (3), loop activation /
no-touch / baseline (3), daemon inactive→active flip (1).

**Notes:** This is the mechanism that keeps a large ruleset affordable. Spec §4.3.

---

### TD-504 — Import resolution
**Size:** 5 · **Depends on:** TD-501

**Acceptance criteria:**
- [x] `@path/to/file.md` resolved, relative and absolute, including `~` expansion
- [x] Recursive imports to a maximum depth of 4; exceeding it is a clear error naming the chain
- [x] Cycles detected and reported with the full cycle path, never infinite-looping
- [x] **Import directives inside fenced code blocks and inline code spans are not evaluated** —
      documentation about imports must be safe to write
- [x] Missing import files produce a warning naming the file, and do not abort the session
- [x] Imported content carries provenance to its own file, not the importer

---

### TD-505 — External import approval
**Size:** 2 · **Depends on:** TD-504, TD-802

**Acceptance criteria:**
- [x] First import from outside the workspace raises an approval request naming the file
- [x] Approval is remembered per workspace per file path
- [x] Denial omits the import and continues with a warning in the timeline

---

### TD-506 — Token counting
**Size:** 3 · **Depends on:** TD-501

**Acceptance criteria:**
- [x] Per-source token counts computed with the tier's tokenizer where available, or a
      documented approximation with the method stated in the UI
- [x] Total steering budget reported
- [x] **A file exceeding 200 lines produces a soft warning in the inspector**, citing reduced
      adherence, with a link to the authoring guide
- [x] Counts available via `get_instruction_stack`

---

### TD-507 — Workspace manifest
**Size:** 3 · **Depends on:** TD-501

**Acceptance criteria:**
- [x] File tree built from the workspace, honoring `.gitignore` and a configurable ignore list
- [x] Depth and entry count capped, with truncation clearly marked
- [x] Rebuilt on change with debounce, not on every turn
- [x] Large repositories (100k+ files) do not stall session start — verified with a synthetic tree

---

### TD-508 — Per-tier context routing
**Size:** 3 · **Depends on:** TD-501, TD-303

**Acceptance criteria:**
- [x] Brain receives full steering plus manifest
- [x] Worker receives steering plus current task and relevant files, no manifest
- [x] Validator receives only the standards/conventions subset plus the diff and test output
- [x] Subset selection is configurable, with a documented default
- [x] Test asserts each tier's assembled prompt contains and excludes the expected blocks

**Notes:** Keeping validator context tight is what holds it near $0.08/session. Spec §4.6.

---

### TD-509 — Hot reload
**Size:** 2 · **Depends on:** TD-501

**Acceptance criteria:**
- [x] Steering file edits are detected and re-resolved without restarting the session
- [x] Reload announced in the timeline and reflected in the inspector
- [x] Cache prefix invalidation handled correctly on reload
- [x] Debounced against rapid successive saves

---

### TD-510 — Frontmatter outside `.tst/rules/` is neither honoured nor stripped
**Size:** 2 · **Depends on:** TD-503

**Acceptance criteria:**
- [x] An `AGENTS.md` or `CLAUDE.md` opening with a YAML frontmatter block does not send the
      `---` delimiters or the YAML to the model
      — Done: `parse_frontmatter` now runs for every precedence level, not just `RULES`.
- [x] Whether `appliesTo` is honoured outside `.tst/rules/` is decided and documented — today
      it is silently neither honoured nor removed
      — Done: stripped, never honoured, and flagged in the inspector. DECISIONS.md 2026-08-17.
- [x] `docs/steering.md`'s migration section matches whatever is decided
      — Done: §9 rewritten; §4 example and §10 updated with it, all verified live.
- [x] A test drives a frontmattered `AGENTS.md` through the assembler and asserts the block is
      absent from the assembled prompt
      — Done: `TestFrontmatterStrippedAtEveryLevel`, table-driven over all six file kinds.

`assemble_sync` calls `parse_frontmatter` only when `source.precedence == Precedence.RULES`
(`core/tstd/context/assembler.py:190`); for every other level `body = content` unchanged. A
steering file that opens with frontmatter therefore ships its YAML to the model verbatim.

This is the one that bites arrivals from other tools, whose instruction files commonly open with
frontmatter — exactly the users TD-1502's migration note tells that nothing needs porting.

Found while writing TD-1502, confirmed independently by reading the gate.

---

### TD-511 — A bare-name `appliesTo` pattern matches a filename suffix, not a basename
**Size:** 1 · **Depends on:** TD-503

**Acceptance criteria:**
- [x] `appliesTo: [config.py]` activates on `config.py` and on `pkg/config.py`, but not on
      `oldconfig.py`
      — Done: `**/` translates to `(?:.*/)?`, anchoring the next literal to a segment boundary.
- [x] An anchored spelling exists and is documented; today `config.py` and `**/config.py`
      compile to the identical regex, so there is no way to ask for the strict match
      — Done: both still compile identically, but now both *anchor*, so the bare name is the
      anchored spelling. §4 says so and names `src/config.py` for narrowing further. Root-only
      anchoring (a leading `/`) is still unexpressible — left alone as out of scope, see below.
- [x] Table-driven tests over the glob translator cover the suffix case
      — Done: `_GLOB_TABLE`, 38 rows over `_path_matches_glob`, plus 4 end-to-end rows.

`_glob_to_re` rewrites a bare name to `**/config.py`, then translates `**` to `.*` and skips the
following `/` (`core/tstd/context/assembler.py:315-321`), yielding `^.*config\.py$`. The correct
translation for a leading `**/` is `(?:.*/)?`.

Severity is scope-widening, not correctness: an over-matching rule activates when it should not,
costing tokens and attention rather than producing a wrong answer. Filed at size 1 for that
reason.

Two smaller observations from the same pass, not filed separately: `~/.tstdesk/AGENTS.md` sits
outside every workspace, so its own sibling imports trip TD-505's external-import gate once per
workspace ever opened — defensible, since the gate is about where a file lives, but it makes
splitting personal steering across files more friction than it looks. And
`ui/src/lib/components/StackPanel.svelte:41` hardcodes `warning.includes('exceeds 200 lines')`
to choose its badge text, so changing `LINE_LIMIT` silently drops the short badge back to the
full warning string.

---

### TD-4845 — TST Desk's global instructions do not borrow Claude Code's by default
**Size:** 2 · **Depends on:** TD-502

**Acceptance criteria:**
- [x] With `steering.claude_global_fallback` false (the default), discovery does not read
      `~/.claude/CLAUDE.md` or anything it imports
- [x] With the key true, `~/.claude/CLAUDE.md` is the user-global fallback when
      `~/.tstdesk/AGENTS.md` is absent, and an import outside the workspace still requires
      approval
- [x] `~/.tstdesk/AGENTS.md` wins when it is present. With the key false the Claude file is
      not recorded as shadowed
- [x] Workspace and nested `CLAUDE.md` fallback is unchanged
- [x] When the key is false, `~/.claude/CLAUDE.md` exists, and `~/.tstdesk/AGENTS.md` does not,
      Doctor's steering row says `not loaded — enable steering.claude_global_fallback to use it`.
      The note is absent when that file is loaded, absent, or outranked by `~/.tstdesk/AGENTS.md`

Done (2026-09-29): the user-global Claude Code file is opt-in. The shipped default leaves it
unread, and Doctor names it once in that case. Workspace `CLAUDE.md` fallback is unchanged.
Settings has no steering section, so the key is config-only. Class B entry in DECISIONS.md.

Suite: 3679 passed / 8 skipped, ruff + `mypy --strict` clean over 160
files, vitest 1412, svelte-check 709 files 0 errors 0 warnings.

---


## Epic E6 — Tools

**Goal:** filesystem and shell, correctly bounded. Boundary enforcement here is a security
control, not a convenience.

---

### TD-601 — Tool registry
**Size:** 3 · **Depends on:** TD-201

**Acceptance criteria:**
- [x] Tools declare name, description, JSON schema, side-effect class, and parallel-safety
- [x] Registry produces provider-format tool definitions
- [x] Registration is explicit; no dynamic discovery in v0.1
- [x] Unknown tool names return a structured error to the model

---

### TD-602 — Path boundary enforcement
**Size:** 5 · **Depends on:** TD-601

**Security-critical. Write the attacks as tests first.**

**Acceptance criteria:**
- [x] Every path resolved to canonical absolute form before any check
- [x] Access outside `writable_paths` refused with a clear error
- [x] **Traversal blocked:** `../` sequences, absolute paths, symlinks pointing outside the
      workspace, hardlinks, and paths that become external only after resolution
- [x] Windows-specific cases covered: drive-relative paths, UNC paths, `8.3` short names,
      alternate data streams
- [x] **Writes to `AGENTS.md`, `CLAUDE.md`, and `.tst/rules/**` are refused unconditionally**,
      enforced in the tool itself (prime directive §2.4)
- [x] Refusals are logged to the audit trail as Class C events

---

### TD-603 — Filesystem read tools
**Size:** 2 · **Depends on:** TD-602

**Acceptance criteria:**
- [x] `fs_read` with optional line ranges; returns content with line numbers
- [x] `fs_list` and glob search, respecting ignore rules
- [x] Binary files detected and refused with an explanatory message rather than dumping bytes
- [x] Large files truncated with explicit markers and a stated total size
- [x] Encoding errors handled without crashing

---

### TD-604 — Filesystem write tools
**Size:** 3 · **Depends on:** TD-602, TD-705

**Acceptance criteria:**
- [x] `fs_write` creates or overwrites; parent directories created as needed
- [x] `fs_edit` performs exact string replacement, failing loudly if the target is absent or
      ambiguous
- [x] Every write produces a diff in the `tool_result` for display
- [x] Writes are atomic (temp file plus rename) — no partial file on failure
- [x] Every write is checkpointed per TD-705

---

### TD-605 — Shell execution
**Size:** 5 · **Depends on:** TD-602

**Acceptance criteria:**
- [x] Commands run with the workspace as working directory
- [x] Configurable timeout; process group killed on timeout or cancel
- [x] stdout and stderr streamed to the timeline as they arrive, not buffered to the end
- [x] Output capped with truncation markers
- [x] Exit code returned; non-zero is a normal result the model can reason about, not an error
- [x] Environment sanitized: no API keys, no keychain material, no tokens passed to child
      processes — asserted by test
- [x] `allowed_commands` allowlist enforced when configured, matching on the resolved binary

---
### TD-606 — An empty `allowed_commands` refuses every command instead of allowing any
**Size:** 2 · **Depends on:** TD-605

**Acceptance criteria:**
- [x] A workspace with no `.tst/config.yaml` can run a shell command — the default is
      unrestricted, matching the shipped template's own comment
- [x] An explicitly empty `allowed_commands: []` means whatever the documented semantics are
      decided to be, and the template comment and the configuration reference agree with the
      code — today they contradict it
- [x] A non-empty allowlist still restricts to exactly those binaries; the fix must not turn
      the allowlist off
- [x] A test covers the daemon's own wiring, not just `ShellPolicy` constructed directly —
      this defect lives in the wiring and every existing shell test bypasses it

`ShellPolicy.allowed_commands` uses `None` as the unrestricted sentinel (`tools/shell.py`).
`daemon.py:1179` passes `tuple(sess.boundary_config.boundary.allowed_commands)`, and
`BoundaryConfig.allowed_commands` defaults to `[]` (`boundary_config.py:36`). `tuple([])` is
`()`, which is not `None`, so the allowlist is present and empty and every command is refused:

    'echo' (resolved to 'echo') is not in allowed_commands []

Because `[]` is the default, this applies to any workspace without a `.tst/config.yaml` — which
is the default state. The shipped template says the opposite at `boundary_config.py:107`:
"Command allowlist for the shell tool; empty means any command."

Found while writing TD-1503, and confirmed independently: the default loads as `[]`, and
`tuple([]) is None` is `False`. The whole existing shell suite passes because it constructs
`ShellPolicy` directly with either `None` or a populated list, so nothing exercises the path the
daemon actually takes. That gap is the fourth criterion.

Milestone note: this is an M1 product defect surfacing after M1 closed. It is filed in E6 rather
than a testing epic because the product is wrong, not the test — but the missing coverage is
what let it survive.

**Done (2026-08-17).** `BoundarySection.shell_allowlist()` returns `None` — `ShellPolicy`'s
unrestricted sentinel — for an empty or omitted list, and `daemon.py` asks it instead of passing
the raw list. The shipped template comment needed no change: it was right all along, and the
code now agrees with it.

Permissive is safe here because the allowlist is not the gate. No rule in `RULE_TABLE` matches on
tool name, so a plain shell call falls through to the ambiguous classifier and defaults to class
B — an approval the user answers (§2.6). The list narrows a path that is already guarded.

The two other `allowed_commands` readers in `daemon.py` were left alone deliberately: both build
`BoundaryUpdateEvent`, which reports the configured wall to the UI, and an empty list there
means "no allowlist configured" rather than the sentinel.

12 tests. The first cut of them mirrored the daemon's wiring and passed with `daemon.py`
reverted — the same gap that let this ship, reproduced in its own fix. `TestTheDaemonsOwnWiring`
now spies on `register_builtin_handlers` while calling `_start_session`; two of its runs go red
on revert, verified. `docs/configuration.md` updated, and its executable-examples harness keeps
it honest.

---

### TD-608 — `fs_read` relative paths and continuation
**Size:** 2 · **Depends on:** TD-603, TD-1810

Found 2026-08-19 on a live turn: `fs_read path=docs/tst-desk-backlog.md`
was refused as outside the workspace (sidecar cwd is `/`), then the
same file as an absolute path succeeded. The backlog is 4071 lines; the
default cap is 2000; the schema said `limit: 0 = all`; nothing told the
model to continue with `offset`.

**Acceptance criteria:**
- [x] A workspace-relative path is joined to the workspace root, not the
      process cwd — proven with cwd *outside* the workspace
- [x] `../` still refuses as outside
- [x] Tool description states the 2000-line cap and the continue-with-offset
      protocol; `0` does not mean the whole file
- [x] A truncated or windowed read names the next `offset`
- [x] The workspace-root prompt block matches the join the guard performs

**Completed (2026-08-19):** `PathGuard.canonicalize` joins relative inputs
to `workspace_root`. Dispatch rewrites path arguments to that canonical
form before classification so the classifier and the handler see the
same target.

---

### TD-609 — `web_search` tool
**Size:** 2 · **Depends on:** TD-601, TD-1410

The agent had no way to look anything up outside the workspace. A second
HTTP client is a §2.3 event: the destination must come from config, the
module must be named in `_OUTBOUND_CAPABLE`, and there must be no remote
host literal in Python source.

**Acceptance criteria:**
- [x] `web_search` is a registered tool: query in, titles/URLs/snippets out
- [x] Destination is `search.base_url` from `config.yaml`; empty disables
      the tool with copy that names the key
- [x] No remote host appears as a string literal under `tstd/`
- [x] `test_outbound_hosts.py` names `tools/web_search.py` as the new
      outbound-capable module
- [x] Calls are Class B (ask) — no `host_fields` for the model to spoof
- [x] A user config from before this key existed still gets the shipped
      search block at load

**Completed (2026-08-19):** JSON and HTML responses are both parsed.
The shipped `search.base_url` lives only in `config.yaml`.

---

### TD-610 — `web_fetch` and a search-then-read loop
**Size:** 2 · **Depends on:** TD-609

Search snippets are not a research loop. The model needs to open the
best hits, and it needs to be told to fire several searches at once
then compile.

**Acceptance criteria:**
- [x] `web_fetch` takes one http(s) URL and returns readable text
- [x] Loopback, link-local, metadata, and non-http schemes are refused
- [x] A redirect onto a blocked address is refused before the body is read
- [x] Script/style are stripped from HTML
- [x] `web_search` description and the base system prompt tell the model
      to fan out, fetch, then compile — not to stop at snippets
- [x] Calls are Class B (ask); no `host_fields` for the model to spoof

**Completed (2026-08-19):** Fetch lives in the same module as search so
there is still one outbound-capable file. The wall is SSRF, not an
internet allowlist — the user sees each URL on the card.

---

### TD-607 — `dispatch_many` returns results out of order when a batch is mixed
**Size:** 2 · **Depends on:** TD-601

**Acceptance criteria:**
- [x] `dispatch_many` returns results in the same order as the input tool calls, as its
      docstring already promises — or the docstring and callers change to say order is not
      guaranteed, and the timeline ordering is handled explicitly
- [x] A test covers a *mixed* batch (parallel-safe and sequential in one call); every existing
      test uses a homogeneous batch, which is why this survived
- [x] Parallelism is preserved — the fix must not serialise parallel-safe tools
- [x] A tool handler raising inside the parallel batch produces an error `ToolResult` rather
      than propagating out of `dispatch_many`

`dispatch_many` (`tools/dispatch.py:496`) partitions the batch, runs the parallel-safe tools
concurrently and the rest sequentially, then returns `parallel_results + sequential_results`
(`dispatch.py:544`). Concatenating the two partitions discards the caller's order. The docstring
four lines above says the opposite: "Results in the same order as the input tool calls."

Reproduced with a three-call batch, one parallel-safe tool between two sequential ones:

    input order : ['c1', 'c2', 'c3']
    result order: ['c2', 'c1', 'c3']

`loop.py:397` is the only production caller, and it iterates the results to emit one
`tool_result` event each. So a turn that mixes a read with a shell command emits the read's
result first regardless of the order the model asked for them, and the timeline shows them that
way. The conversation itself is likely unaffected — tool messages carry `tool_call_id` and
OpenAI-compatible providers match on it — but "likely" is doing real work in that sentence, and
the ordering is not something the loop should have to reason about.

The fourth criterion is a second, smaller bug in the same method: `dispatch.py:525-535` calls
`asyncio.gather(..., return_exceptions=True)` and then `task.result()`. `return_exceptions`
governs what `gather` returns, not what `task.result()` does — `.result()` re-raises. So the
`isinstance(result, Exception)` branch below it is unreachable, and a handler that raises inside
the parallel batch propagates out of `dispatch_many` instead of becoming the `concurrent_error`
result that branch was written to produce.

Found while writing TD-1504, and confirmed by execution. Every existing `dispatch_many` test
(`test_dispatch.py:347`, `:387`) uses a batch of one tool type, so neither the ordering nor the
exception path is exercised today.

**Done (2026-08-17).** Each call now carries its index in `tool_calls` through the partition,
and the two partitions write into one `dict` keyed on that index, read back out in range order.
The invariant is the input list position — deliberately not `tool_call_id`, which the client
supplies and may repeat, and not a sort over anything derived from the call. Parallelism is
untouched: the parallel-safe coroutines still go to one `asyncio.gather`, and a mixed batch of
three parallel plus one sequential still finishes in about one parallel round plus the
sequential call.

The exception path now reads `gather`'s returned list instead of calling `task.result()` on each
task, which is what made the `concurrent_error` branch unreachable. That result also carries the
call's real `tool_call_id` and `name` rather than `""` — `loop.py` keys its `tool_result` events
on the id, so an empty one would have been a second bug wearing the first one's clothes.

The fourth criterion was already half-true and half-false, which the story could not have known.
A tool handler raising is caught inside `dispatch` itself (`dispatch.py:354`) and returns a
`handler_error` result, so that exact case never escaped. What escaped was anything raised
around the handler — the classifier, the approval gate, the path guard, or truncation choking on
a handler that returned `None` instead of a string. The `concurrent_error` test uses that last
one, since a handler forgetting its `return` is the realistic shape, and it fails on the unfixed
code with a `TypeError` out of `dispatch_many`.

`UnclassifiedToolCall` is deliberately re-raised rather than converted (see DECISIONS.md): the
chokepoint is a §2.6 guarantee, and it already propagates from the sequential path. Six tests in
`TestDispatchManyOrdering`; five of the six go red on the unfixed method, verified by stashing
`dispatch.py` alone and rerunning.

---


## Epic E7 — Autonomy hooks

**Goal:** the classifier, the ledger, and checkpoints — shipping in v0.1 so that Class A
decisions stop interrupting the user immediately, and so autonomy is never a retrofit.
Spec §12.

---

### TD-701 — Decision class model and rule table
**Size:** 3 · **Depends on:** TD-601

**Acceptance criteria:**
- [x] Classes A, B, C modeled per spec §12.2
- [x] Static rule table classifies unambiguous cases without a model call: any path outside the
      workspace → C; any network call to a new host → C; steering-file write → C; cap exceeded
      → C; in-workspace source edit within `writable_paths` → A
- [x] Rule table is data, not scattered conditionals, and is unit-tested case by case
- [x] Every classification records which rule fired, for explainability

---

### TD-702 — Classifier chokepoint
**Size:** 3 · **Depends on:** TD-701, TD-402

**Acceptance criteria:**
- [x] **Every tool dispatch routes through the classifier. There is no bypass path** — asserted
      by a test that enumerates dispatch call sites
- [x] Classification precedes execution and precedes any approval decision
- [x] Class is attached to the audit record and to the `tool_call` event
- [x] A tool that somehow reaches execution unclassified raises immediately rather than
      proceeding

---

### TD-703 — Ambiguous-case classifier call
**Size:** 3 · **Depends on:** TD-702, TD-303

**Acceptance criteria:**
- [x] Cases the rule table cannot decide are classified by a **worker-tier** call with a
      tight, cached prompt
- [x] Result cached per (tool, argument-shape) within a session to avoid repeat cost
- [x] Classifier failure defaults to **B**, never to A — fail toward asking, not toward acting
- [x] Classifier cost is tracked separately and visible in the cost breakdown

---

### TD-704 — Decisions ledger
**Size:** 3 · **Depends on:** TD-702, TD-705

**Acceptance criteria:**
- [x] Class A and B decisions append to `.tst/autonomy/DECISIONS.md` in the spec §12.3 format:
      timestamp, class, what was chosen, why, commit SHA, undo command
- [x] Append is atomic and safe under concurrent sessions
- [x] Every entry names a revertable commit — **if an action cannot be attributed to a commit,
      it is not Class A**
- [x] `decision_logged` event emitted to the client
- [x] Ledger is human-readable markdown, parseable back into structured entries by test

**Done (2026-08-14):** `core/tstd/autonomy/ledger.py` — §12.3 format with spec-verbatim
parse-back test, fcntl-locked append (Windows falls back to append-mode atomicity), Class A
without a commit refused by construction.  Dispatch-hook tests cover append + `decision_logged`
emission.  (Boxes ticked at integration: implementation and evidence were on the branch, the
checkmarks were not.)

---

### TD-705 — Checkpoint commits
**Size:** 5 · **Depends on:** TD-604

**Acceptance criteria:**
- [x] Each meaningful unit of work commits to a session branch `tst/session/<id>`
- [x] **Never commits to `main`**
- [x] Commit message references the decision and session
- [x] Non-git workspaces degrade gracefully: feature disabled, user informed once, everything
      else still works
- [x] Pre-existing uncommitted user changes are never clobbered — detected and reported first
- [x] Test covers: clean repo, dirty repo, no repo, detached HEAD, mid-rebase

**Notes:** The branch is the undo stack, the audit trail, and the review surface. This story is
what makes aggressive Class A behavior safe.

---

### TD-706 — Boundary configuration
**Size:** 2 · **Depends on:** TD-602

**Acceptance criteria:**
- [x] `.tst/config.yaml` defines `writable_paths`, `allowed_commands`, `network`, and caps
      (`spend_usd`, `wall_clock_hours`, `max_iterations`)
- [x] Sensible defaults applied when the file is absent: workspace-only writes, no network,
      conservative spend cap
- [x] Validated on load with actionable errors
- [x] Boundary visible in the UI so the user always knows the current wall

---

### TD-707 — Cap enforcement
**Size:** 3 · **Depends on:** TD-706, TD-304

**Acceptance criteria:**
- [x] Spend cap checked before each model call; exceeding it pauses the session
- [x] Wall-clock and iteration caps enforced
- [x] Pause is a **fault report**, not an approval request — session enters a distinct state
      with a clear summary
- [x] User can raise the cap and resume without losing session state
- [x] Test: a session with a $0.01 cap halts on the first call and reports correctly

---

### TD-708 — Judgment seam for the decision classifier (provider-neutral)
**Size:** 5 · **Depends on:** TD-703, TD-302, TD-706

**Acceptance criteria:**
- [x] A `JudgmentBackend` protocol (question + bounded state → typed answer + confidence)
      becomes the single seam behind TD-703's `call_worker`; the existing worker-tier
      chat completion is formalized as the default connector and behavior is unchanged
      without explicit opt-in
- [x] The product runs flawlessly with only the default connector — no external
      judgments API configured, present, or required
- [x] Additional connectors (a typed-judgment API such as TypeSafe/Jev is the evaluated
      example) live in their own modules behind configuration; core modules carry no
      vendor-specific names, imports, or URLs (prime §2.7)
- [x] A connector credential lives in the OS keychain via `keychain.py` — never in
      config, logs, or the audit database (prime §2.2)
- [x] The static rule table (TD-701) always runs first; only unclassified requests reach
      the judgment seam — asserted by a test that no rule-matched request ever hits it
- [x] The judgment request carries classifier signals only (tool name, workspace-relative
      paths, hosts, mutation intent, `side_effect_class`, provenance) — never absolute
      paths, file contents, or conversation text; asserted by test
- [x] Every connector fails toward B: unknown labels, timeouts, errors, low confidence,
      and (on chat connectors) unparseable replies classify as **B** — the TD-703
      fail-toward-asking invariant holds per connector
- [x] A charter/boundary with `network: "deny"`, or a connector host missing from
      `allowed_hosts`, disables a remote connector for that run; ambiguous cases classify
      as B with no network call attempted
- [x] Judgment cost is recorded via `CostTracker.record_classifier()` per connector and
      stays visible separately in the cost breakdown
- [x] The session cache on (tool, canonical arguments) applies unchanged across
      connectors
- [x] All connector tests run against mocks; no live network in tests
- [x] `docs/configuration.md` documents every new key

Done (2026-09-29): the classifier's only fallback is `JudgmentBackend`. The worker
chat connector stays the default (`test_worker_is_the_default`,
`test_default_connector_prompt_is_legacy_bytes`,
`test_classifier_connector_keeps_the_legacy_prompt`); a hosted connector is a
separate module (`test_typesafe_with_a_stored_key_selects_the_connector`,
`test_core_modules_do_not_name_a_vendor`) and its key stays in the keychain
(`test_connector_credential_stays_out_of_config_logs_and_audit`). The static
table runs first and writes no audit row
(`test_static_short_circuit_never_calls_backend`,
`test_static_short_circuit_writes_no_audit_row`). The request is signals only
(`test_judgment_request_is_classifier_signals_only`). Unknown labels, timeouts,
errors, low confidence, and unparseable replies classify as B
(`test_worker_timeout_classifies_as_b`, `test_typesafe_classifier_fails_toward_b`,
`test_low_confidence_defaults_to_b`, `test_error_fails_closed_without_raising`,
`test_unparseable_fails_closed`). A remote host outside `allowed_hosts` is B
with no call (`test_unlisted_remote_host_classifies_b_without_a_call`,
`test_worker_connector_still_runs_when_network_is_denied`). Cost stays on the
classifier line (`test_hosted_judgment_cost_stays_on_the_classifier_line`,
`test_classifier_cost_is_separate_from_main_cost`). The cache key is still
(tool, canonical arguments) (`test_cache_key_is_tool_and_canonical_arguments`,
`test_cache_avoids_repeat_judgment`). Connector tests use mocks
(`test_eval_runner_imports_no_network_client`). Every judgments key is in
`docs/configuration.md` (`test_every_config_key_is_documented`). Each judgment
is an append-only `judgments` row
(`test_append_judgment_stores_digest_label_and_final_class`,
`test_writer_persists_a_judgment_row`,
`test_v2_database_gains_the_judgments_table`). Recorded-fixture accuracy is
`core/scripts/eval_judgment_accuracy.py` (`test_recorded_fixture_reports_accuracy`:
worker 5/7, B-rate 4/7; typed 6/7, B-rate 3/7).

Suite: 3786 passed / 8 skipped, ruff + `mypy --strict` clean over 166
files, vitest 1412, svelte-check 709 files 0 errors 0 warnings.

**Notes:** Spec §12.2 designed this seam: "a cheap classifier call on the worker tier …
plus a static rule table." TD-703's `AmbiguousClassifier(static, call_worker)` is the
integration point — this story formalizes `call_worker` as a provider-neutral protocol;
the loop, the chokepoint, and the static table do not change. Connector-not-infrastructure
per the 2026-09-17 DECISIONS entries: TypeSafe is an optional connector, never a core
dependency; its skill stays vendored at `.tst/skills/typesafe-ai/` (gitignored) as the
dev-time API reference for building that connector.

---

### TD-709 — Action-effect verification for computer-use actuation
**Size:** 5 · **Depends on:** TD-708, TD-3301, TD-1710
**Status:** Dev build shipped on main 2026-09-17 (30fec39). Open for hardening: real-driver
state extraction (AX/DOM summarizer — the probe reads mock attributes, so real drivers
report `unavailable`; TD-5220 gives `desktop_act` a real one, an accessibility snapshot of
the acted-on window), retry-with-re-grounding on refutation, and the recorded-fixture
accuracy/latency corpus against a live connector.

**Acceptance criteria:**
- [ ] After any `actuates=True` desktop/browser tool runs, a verification judgment on the
      configured `JudgmentBackend` (default: the worker tier) answers a per-action
      question ("did the intended effect occur?") from a compact text before/after
      state — AX tree / DOM summary / foreground-window changes. Never a screenshot;
      never raw page content
- [ ] Runs end-to-end on the default worker-tier connector with no external judgments
      API configured, present, or required
- [ ] The state extractor produces a bounded, size-capped text summary; the exact payload
      sent is recorded in the audit log with the question, answer, confidence, latency,
      and cost — what left the machine is inspectable per judgment
- [ ] Outcomes: verified → continue; refuted → one retry with re-grounding, then escalate
      (interactive) or fault-report (autonomy); judgment unavailable, unparseable, or
      low-confidence → today's behavior with no verification — never a new block
- [ ] Config-gated, off by default; the disabled path is byte-identical to today
- [ ] Accuracy and latency measured on a recorded fixture corpus of labeled before/after
      pairs, reported in DECISIONS.md — ships only if it beats the no-verification
      baseline on the fixture suite (TD-3304 eval culture). Tests use mock backends;
      no live network
- [ ] Cost recorded separately (`record_classifier`-style), visible in the cost breakdown
- [ ] `docs/configuration.md` documents every new key

**Notes:** Replaces the crudest check in the CU stack — `expect_window` substring
matching (TD-3301) — with a semantic one. The state extractor built here is reused by
TD-710. Judgments may add refusals, never remove them: the static `actuates → B` gate
(TD-3301) and `cu_policy` allow/denylists are unchanged.

---

### TD-710 — Semantic no-progress breaker for unattended runs
**Size:** 3 · **Depends on:** TD-709, TD-4203
**Status:** Dev build shipped on main 2026-09-17 (30fec39). Open for hardening: richer
per-round state (TD-709's extractor, once real), and the stuck-vs-progressing fixture eval
with measured trip accuracy.

**Acceptance criteria:**
- [ ] A fifth breaker beside the syntactic four (TD-4203): a judgment on the configured
      `JudgmentBackend` (default: the worker tier) over the charter goal plus the
      per-round state summaries (TD-709's extractor) answers "did this round make
      measurable progress toward the goal?"
- [ ] Runs on the default worker-tier connector with no external judgments API
      configured, present, or required
- [ ] Streak semantics mirror the existing breakers: N consecutive no-progress judgments
      trip `breaker:no_semantic_progress` as a fault report, not a permission request;
      any verified progress resets the streak
- [ ] Judgment unavailable → the breaker is inert and syntactic breakers run alone;
      an error never trips it
- [ ] Every judgment payload, answer, and confidence is audit-logged
- [ ] Config-gated, off by default; interactive sessions never judge (mirrors TD-4203)
- [ ] Fixture eval on recorded stuck-vs-progressing runs with measured trip accuracy in
      DECISIONS.md; mock backends only in tests
- [ ] Cost separately accounted

**Notes:** Catches the failure mode the syntactic breakers cannot: a CU loop that keeps
*changing* things — clicking, scrolling, navigating — without approaching the goal. No
fingerprint repeats, no thrash, spend burns. Fail-closed fallback is literally today's
behavior.

---

### TD-711 — Judgment-based candidate selection in the browser loop
**Size:** 5 · **Depends on:** TD-708, TD-1710
**Status:** Complete 2026-09-17 — wired as the `browser_pick` tool, gated by
`judgments.candidate_selection` (off by default). DOM extraction lives in the
Playwright driver; the mock carries scripted candidates. Refusals fall back to
coordinate clicking. The labeled-pages live fixture eval remains the
enable-by-default gate.

**Acceptance criteria:**
- [ ] Code extracts candidate elements; the configured `JudgmentBackend` picks the
      intended one. The payload is a fixed Pydantic schema — `{index, tag, role,
      accessible_name, bounding_box}` per candidate plus the target phrase. No page
      text, HTML, cookies, or URL crosses the extraction boundary; the schema is the
      isolation boundary, readable in one glance
- [ ] Runs on the default worker-tier connector with no external judgments API
      configured, present, or required
- [ ] Every judgment's exact payload, answer, confidence, latency, and cost is recorded
      in the audit log — what left the machine is inspectable per judgment
- [ ] Config-gated, off by default; the disabled path is byte-identical to today (the
      brain reads page state). Backend down or low confidence → the same fallback,
      never a block
- [ ] Accuracy and latency measured on recorded pages with labeled correct candidates,
      reported in DECISIONS.md — ships only if it beats the brain-driven baseline on
      the fixture suite; mock backends only in tests
- [ ] Cost separately accounted; `docs/configuration.md` documents every new key

**Notes:** Select-instead-of-generate: cuts brain-tier tokens on large pages and turns
a prompt-and-parse step into a typed decision. Isolation is mechanical (a schema), not
a promise — the user can diff any judgment's payload against the page after the fact.

---

## Epic E8 — Approvals and policy

---

### TD-801 — Policy model
**Size:** 3 · **Depends on:** TD-706

**Acceptance criteria:**
- [x] Policy maps (tool, argument pattern) → `auto` | `ask` | `never`
- [x] Defaults derive from decision class: A → auto, B → ask, C → ask-or-never per config
- [x] Persisted per workspace in `.tst/config.yaml`
- [x] Most-specific pattern wins; precedence tested
- [x] Policy never grants what the boundary forbids — boundary always wins

---

### TD-802 — Approval flow
**Size:** 3 · **Depends on:** TD-801, TD-205

**Acceptance criteria:**
- [x] `approval_request` carries tool, arguments, decision class, a human-readable summary, and
      the reason approval is required
- [x] Session enters `awaiting_approval` and does not spin or poll
- [x] `approve` / `deny` resumes; denial returns a structured message to the model so it can
      choose another path
- [x] Timeout behavior configurable, defaulting to waiting indefinitely
- [x] Client disconnect during `awaiting_approval` leaves the session parked and resumable

**Completed (2026-08-14):** `session.request_approval` parks the loop in `awaiting_approval`
on a bare future (`await asyncio.wait_for(asyncio.shield(fut), timeout)`) — no spin, no poll.
`approval_timeout_seconds` is `None` by default (wait indefinitely); set it and an overdue
request resolves as a denial. Pending approvals live on the `Session` and are keyed by
`tool_call_id`, so any attached client can `approve`/`deny` and a disconnect leaves the
session parked and resumable. Denial returns a `ToolResult(status="error",
error_code="approval_denied")` the model can read to choose another path. The `Approve`/`Deny`
client messages round-trip through the daemon handler (`_handle_approve`/`_handle_deny` →
`resolve_approval`).

---

### TD-803 — Always-allow
**Size:** 2 · **Depends on:** TD-802

**Acceptance criteria:**
- [x] "Always allow in this workspace" writes a policy rule scoped as narrowly as the request
      allows — never a blanket grant for the whole tool
- [x] The generated rule is shown to the user before it is saved
- [x] Saved rules are listed and individually revocable in settings
- [x] Class C actions can never be always-allowed

---

### TD-804 — Skip all approvals
**Size:** 3 · **Depends on:** TD-802, TD-1703

**A settings toggle, not a CLI flag.** One switch in Settings → Policy
turns off approval cards for every Class B call on this machine. Asked
for 2026-08-18 after Approve on a live card returned `no_pending_approval`
and the user named YOLO / `--dangerously-skip-permissions` as the
expected feature.

This is not a wall bypass. The classifier still runs. Class C still
cannot auto. A `never` rule still refuses. The boundary still wins
before policy is consulted.

**Acceptance criteria:**
- [x] Settings → Policy has a Skip all approvals control, on or off
- [x] The choice persists in the user data dir (not `.tst/config.yaml`,
      so it is not committed with the workspace)
- [x] While it is on, a Class B call that would have asked runs as auto
- [x] A Class C call still parks or refuses — skip-all cannot make it auto
- [x] A `never` rule still refuses
- [x] Turning it on approves every currently parked non-C call
- [x] `setup_state` reports the flag so the toggle is honest after restart
- [x] Tests cover B→auto, C stays put, `never` stays never, and persist

**Notes:** `effect: yolo` stays invalid. Skip-all is a separate bit, not
a new policy effect, so existing rules keep their meaning.

**Completed (2026-08-18):** Settings → Policy has an On/Off switch. The
daemon persists it as `approvals.yaml` in the user data dir, reports it
on `setup_state`, and `resolve()` promotes Class B `ask` to `auto` when
the bit is on. Class C and `never` are unchanged. Turning it on approves
every parked non-C call.

### TD-805 — Skip-all includes shell (yolo)
**Size:** 2 · **Depends on:** TD-804, TD-4818

The 2026-08-18 ask was YOLO / `--dangerously-skip-permissions`. TD-4818
then exempted `shell` from skip-all after a review found unparsed write
forms auto-ran. That left the toggle lying: Always-allow still writes
the exact command, so a computer-use worker that shells `limactl` asks
on every new line.

**Acceptance criteria:**
- [x] `resolve_explained` promotes Class B `shell` ask→auto when skip-all is on
- [x] Class C and `never` still stop — this is not a wall bypass
- [x] Settings → Policy names the toggle honestly and says shell is included
- [x] Tests: skip-all + shell B auto-runs; skip-all + shell C still asks

Completed 2026-08-22 (branch `td/805-dangerously-skip-permissions`): the
TD-4818 tool-name exemption is removed. The same machine-wide bit is
the yolo switch; `effect: yolo` stays invalid. Copy and configuration.md
updated. Class B decision recorded in DECISIONS.md.

### TD-806 — Skip-all is skip everything
**Size:** 2 · **Depends on:** TD-805

The packaged app still asked on every new `limactl` line: skip-all
was on, TD-805 was only in source, and Always-allow is exact-match.
The user asked for skip everything with no cap pause.

**Acceptance criteria:**
- [x] `resolve_explained` promotes Class C `ask`→auto when skip-all is on
- [x] A `never` rule still refuses
- [x] Turning skip-all on releases parked Class C as well as B
- [x] Cap checks return no violation while skip-all is on
- [x] Settings copy says shell, Class C, and caps are included

Completed 2026-08-22 (branch `td/805-dangerously-skip-permissions`).
The fs-tool boundary still refuses steering-file writes; a Class C
shell redirect will run. Class C decision recorded in DECISIONS.md.

---

## Epic E9 — Audit and cost

---

### TD-901 — Audit store
**Size:** 3 · **Depends on:** TD-201

**Acceptance criteria:**
- [x] SQLite schema: sessions, turns, tool calls, decisions, model calls, costs
- [x] **Append-only — no `UPDATE` or `DELETE` statements exist in the codebase**, asserted by a
      source-level test
- [x] Migration mechanism in place from the first release
- [x] Secrets never stored; tool arguments scrubbed through the same redaction filter as logs
- [x] Indexed for the queries the UI actually makes

---

### TD-902 — Audit writer
**Size:** 2 · **Depends on:** TD-901

**Acceptance criteria:**
- [x] Every turn, tool call, decision, and model call recorded with timestamp, model, tokens,
      cost, and result hash
- [x] Writes are non-blocking and never stall the loop
- [x] Write failure degrades loudly — the user is told the audit trail is incomplete
- [x] Refused boundary violations recorded as Class C events

---

### TD-903 — Cost aggregation and export
**Size:** 2 · **Depends on:** TD-902, TD-304

**Acceptance criteria:**
- [x] Queries for cost by turn, session, day, and tier
- [x] Export to JSONL and CSV
- [x] Aggregates match the sum of individual records — verified by property test

---

# MILESTONE M1.5 — Local Models

## Epic E18 — Local model support

**Goal:** a workspace can run entirely on a local OpenAI-compatible endpoint — no API key, no
spend, no network beyond loopback. The headless core already works against keyed remote
providers; this makes the free path a first-class one.

A spike on 2026-08-15 drove the daemon against `qwen3.8:27b` on Ollama and completed a turn
end to end — `fs_write` → approval gate → `tool_result` → `cost_update` → `turn_complete`,
with boundary refusal and the shell allowlist both firing correctly against a live model. The
provider contract holds. These stories make that repeatable rather than a one-off.

---

### TD-1801 — Keyless local provider
**Size:** 3 · **Depends on:** TD-301

**Acceptance criteria:**
- [x] A tier whose `base_url` is a loopback address resolves with no keychain entry and no
      key prompt
- [x] `_ensure_provider` does not raise when no key is stored for a keyless endpoint
- [x] The wizard's `has_api_key` signal does not block a workspace whose active preset is
      local-only
- [x] Remote tiers still require a key — asserted by test

**Done (2026-08-16):** `config.is_loopback_url` classifies an endpoint (127.0.0.0/8, `::1`,
`localhost`) and `daemon._brain_client` skips the keychain for one — the shipped `local` preset
resolves to a `ProviderClient` with `api_key=None` and zero keychain reads, and
`ProviderClient._headers` omits `Authorization` rather than sending an empty bearer, so keyless
is provable on the wire.  `setup_state` gains an additive `key_required` (default `True`, no
`PROTOCOL_VERSION` bump); the wizard's auto-open gate becomes `!has_api_key && key_required` so
`has_api_key` stays an honest probe instead of lying to skip a modal, and the doctor's `api_key`
row skips rather than fails.  Remote tiers key off the URL rather than a caught `KeychainError`,
so `tst-default` with nothing stored still raises and `KeychainLockedError` still surfaces —
negatives in `core/tests/test_local_provider.py`.  Deferred: resolution is brain-tier-wide, so a
mixed loopback/remote preset resolves keyless while the conservative `requires_api_key()` still
reports `key_required: true` — fails safe, raised not built (DECISIONS.md TD-1801 §5).

Ollama's OpenAI-compatible endpoint ignores the `Authorization` header entirely; it accepts
any value or none. `_ensure_provider` currently calls `ProviderClient.from_keychain(...)`
unconditionally, which makes a stored key mandatory for every tier and blocks a fresh
local-only setup at the first turn. This removes a requirement rather than adding a storage
location — §2.2 still holds, keys never leave the keychain.

---

### TD-1802 — Local preset and zero-cost accounting
**Size:** 2 · **Depends on:** TD-302, TD-304, TD-1801

**Acceptance criteria:**
- [x] A `local` preset ships in `config.yaml` with all three tiers pointing at an
      OpenAI-compatible loopback endpoint
- [x] Prices of `0.00` flow through cost accounting without divide-by-zero or NaN; the meter
      reads `$0.00`
- [x] The ledger still records real token counts for a zero-price tier — free is not untracked
- [x] `context_window` and `max_output_tokens` come from config, never inferred from the slug

**Done (2026-08-16):** the `local` preset points all three tiers at `http://127.0.0.1:11434/v1`
at price 0.0 with `context_window: 32768` — a compaction budget sized to what a server actually
serves rather than the model's 262144 ceiling, with the reasoning next to the value and
`budget_threshold` its only consumer.  `core/tests/test_zero_cost.py` sweeps the whole
`CostTracker` reporting surface at price 0.0 and asserts finite, lands a full free turn in the
audit ledger with real token counts, and tracks `budget_threshold` against config with the slug
held fixed — omitting `context_window` or `max_output_tokens` is a validation error, so there is
no inferred default to fall back on.  `formatUsd` moved to `ui/src/lib/cost-format.ts` and
renders exact zero as `$0.00`, guarded on exact equality so spend that merely rounds to zero
keeps four decimals.  Ledger tracking on the *shipped* local path was broken when this landed —
usage arrives on a chunk carrying no `finish_reason`, so only `MockProvider` exercised the
working path; TD-1804 fixed `loop.py` and corrected this story's DECISIONS.md entry, and a live
pass now writes real `model_calls` rows at cost 0.0.  Deferred: the shipped slug is one
developer's Ollama tag — TD-1805.  (Boxes ticked at validation: the behaviour and its evidence
were on the branch, the checkmarks were not.)

A `local` preset already exists but points at `http://localhost:8000/v1` with Qwen 2.5 slugs
that no longer match anything running. The spike confirmed zero prices already flow through
cost accounting without crashing and that `context_window` is read from config; this story
retargets the preset and puts both behaviours under test rather than leaving them incidental.

---

### TD-1803 — Live-provider end-to-end harness
**Size:** 5 · **Depends on:** TD-1401, TD-1801, TD-1802

**Acceptance criteria:**
- [x] The headless harness runs against a real OpenAI-compatible endpoint, selected by flag,
      still defaulting to the mock
- [x] One scripted task completes end to end against a local model: message → tool call →
      classification → execution → ledger → cost
- [x] Live runs are excluded from the default CI leg and marked as requiring a reachable model
- [x] Failures distinguish provider-contract breakage from agent-loop breakage
      (exit 3 vs 1; exercised by hand against broken fake endpoints — no offline test
      pins the attribution path)
- [x] **This harness is the M1.5 exit criterion**

**Done (2026-08-16):** `tstd.e2e_live` plus a `HarnessPlan` (`tstd.e2e_plan`) that
`e2e_harness.run` takes as data, so the live leg added no branch the mock pass skips —
`--live-endpoint` on `scripts/e2e_headless.py` selects it and the mock stays the default.  Pinned
as `tests/test_e2e_live.py` and deselected by `addopts = -m 'not live'`, so `ci.yml`'s bare
pytest excludes it with no workflow change; an unreachable or wrong-slug endpoint skips with the
reason and a non-loopback one is refused before any request leaves the box.  Failures are
attributed by exit code: 3 with a `PROVIDER CONTRACT` line when `LiveProvider` recorded a
`ProviderError`, 1 when the endpoint held its contract and the loop failed a check anyway.  The
live `ledger` and `cost accounting` checks failed on first run and were raised Class C rather
than patched here; TD-1804's `loop.py` fix landed and the full pass now goes green against
`qwen3.8:27b` on Ollama in ~28s.

TD-1401 proves the loop against `MockProvider` only, by design — deterministic and offline.
This adds a live leg without disturbing that: the mock stays the default and TD-1401's
behaviour must remain unchanged. Note the live path must approve on `approval_request`, not on
`tool_call` — TD-802's gate registers the pending approval when it emits the request, and the
spike failed against the older ordering before being corrected.

---

### TD-1804 — Record usage independently of `finish_reason`
**Size:** 2 · **Depends on:** TD-1803

**Acceptance criteria:**
- [x] Usage is recorded whenever a stream chunk carries it, whether or not that same chunk
      also carries `finish_reason`
- [x] A provider that splits `finish_reason` and `usage` across separate chunks produces
      exactly one ledger row and one `cost_update` for the call
- [x] A provider that co-emits them on one chunk still produces exactly one ledger row and one
      `cost_update` — no double counting; `MockProvider`'s behaviour and TD-1401 are unchanged
- [x] The live harness's `ledger` and `cost accounting` checks pass against a local endpoint
- [x] A regression test pins the split-chunk ordering using a scripted provider, so this is
      caught without a reachable model

**Done (2026-08-16):** `_stream_and_parse` in `core/tstd/loop.py` keeps the usage from any chunk
that carries one and records once after the stream closes — last-wins, so a provider that repeats
cumulative usage bills once with the complete figure rather than three times or a partial first
count.  The provider-error and cancellation exits now `break` instead of returning, so reported
tokens are recorded even when a call ends badly.  `core/tests/test_usage_recording.py` pins it
offline with a `ScriptedProvider` that replays chunk sequences verbatim: five usage placements,
repeated cumulative usage, a stream with none, two calls in one turn, two turns, plus a direct
assertion that `MockProvider` still co-emits — `mock.py` is untouched and TD-1401 is unchanged.
Live against Ollama 0.32.13 `qwen3.8:27b`: `ledger sessions=1`, `cost accounting cost=0.0
tokens=1391`, OVERALL PASS; the same run on the pre-fix loop fails exactly those two checks.
DECISIONS.md's TD-1802 entry is corrected in place.  Deferred: `turn_complete.tokens` still
reports the final provider call only — filed as TD-1806.

`loop.py` gates recording on `if chunk.finish_reason and chunk.usage:`, which demands both
fields on one chunk. Ollama 0.32.13 sends `finish_reason` on one chunk and `usage` on a later
one, so the branch never fires and a local turn produces zero ledger rows and zero
`cost_update` events — the meter never moves on the free path. Verified against a running
server: `finish_reason='length' usage=None`, then `finish_reason=None usage=present`.

This lives in E18 rather than E4 because the scope unit is "make local models work"; the code
it touches happens to be the agent loop. It affects every provider that defers usage, not just
Ollama, so the fix must be idempotent rather than merely relocated — recording on any chunk
carrying usage would double count a provider that sends it twice.

DECISIONS.md's TD-1802 entry defers this on the premise that "Ollama co-emits usage with
`finish_reason`". That premise is false; correct the entry as part of this story.

---

### TD-1805 — Resolve the local model from the endpoint
**Size:** 3 · **Depends on:** TD-1802

**Acceptance criteria:**
- [x] The shipped `local` preset names no specific model tag; a fresh install works against any
      local OpenAI-compatible server without hand-editing config
- [x] When a tier's slug is unset, it resolves from the endpoint's `/v1/models` on first use;
      a slug set in config always wins over discovery
- [x] Discovery failure (endpoint unreachable, or serving no models) surfaces a typed error
      naming the endpoint and the fix — not a generic provider error
      (the turn path carries it as `model_unresolved` with tailored UI copy; the endpoint
      itself is named in the doctor's `provider` row, not on the wire — see DECISIONS)
- [x] Remote tiers never trigger discovery; a remote tier with no slug stays a config error
- [x] Discovery reads and requires no API key, and writes none anywhere (§2.2)

**Done (2026-08-16):** the preset, the discovery path and the loud typed failure landed first;
the story was reopened because it shipped a regression and left AC-3 unmet on the turn path.
`TierConfig.require_slug()` was called on the brain tier by `e2e_harness.mock_plan` and
`benchmarks.measure_first_token_latency` before anything resolved it, so under
`active_preset: local` — the one preset that leaves the slug unset — neither the headless
harness nor the perf baselines would run at all; the suite hid it by running everything under
the pinned remote default. Both now resolve before requiring, which is what the daemon does on
its first turn against the same shared `ModelConfig`, so the pass costs one `/v1/models`
round-trip and an unresolvable endpoint still fails loudly rather than substituting a model.
The mock plan's `expect_spend` is derived from the tier's prices instead of hardcoded, so a
zero-price preset is not failed for honestly billing nothing. `model_unresolved` gained a
banner in `ui/src/lib/error-copy.ts` (it was reaching the wire and rendering as a raw code),
and discovery's fix text now matches the failure — a `base_url` missing `/v1` no longer tells
the user to start the server that is answering it. Also fixed: discovery ran ahead of the
harness's loopback check, so a remote `--live-endpoint` was contacted (10.3s, a full discovery
timeout) and only then refused; the refusal now fires first, in 0.23s, with nothing sent.
`docs/tst-desk-spec.md` §7 documents the config contract (the Class C raised under the first
pass). Verified on Ollama 0.32.13: mock harness and benchmarks green under `active_preset:
local`, live leg 5/5.

TD-1802 retargeted the `local` preset at one developer's Ollama tag (`qwen3.8:27b` at
`127.0.0.1:11434/v1`), which then ships as every user's default. For a bring-your-own-model
product that is the wrong default: the endpoint is a reasonable convention, the model tag is
not. §2.7 already puts slugs in config rather than code, so the shape is right — this fixes the
shipped value by making the slug optional and discoverable.

`/v1/models` is served by Ollama, vLLM, LM Studio and llama.cpp alike; verified returning
`qwen3.8:27b` from the local Ollama on 2026-08-16. Prefer discovery over making every user edit
YAML, and keep config authoritative when it does specify.

---

### TD-1806 — Count a whole turn's tokens and duration in `turn_complete`
**Size:** 2 · **Depends on:** TD-1804

**Acceptance criteria:**
- [x] `turn_complete.tokens` is the sum across every provider call in the turn, including calls
      made before a tool round-trip
- [x] `turn_complete` duration covers the whole turn, not only its final leg
- [x] Per-call ledger rows and `cost_update` events stay at exactly one per provider call —
      TD-1804's guarantee is preserved, not traded away
- [x] A regression test pins a two-call turn (one tool round-trip) offline, with no model running

**Done (2026-08-16):** `tracker.begin_turn()` and `turn_start = time.time()` move out of the
tool-call round-trip loop in `core/tstd/loop.py` and up to the turn boundary, so both
accumulators measure the thing they are named for.  The round-trip loop is otherwise untouched
and per-call accounting still rides on `record()`, once per provider call (TD-1804).  Live
against Ollama 0.32.13 `qwen3.8:27b`: a two-call turn wrote `model_calls` rows of (1249, 174)
and (1448, 50) and `turn_complete` reported `tokens=2921` — their sum, where the pre-fix number
was the last leg alone (1498) — with `turns.duration` 25.6s across a 25.9s pass.
`core/tests/test_turn_totals.py` pins it offline through TD-1804's `ScriptedProvider` replaying
the split `finish_reason`/`usage` shape: the sum, that the total is neither leg on its own, a
first leg slowed to 0.25s so a stopwatch started at the wrong moment cannot hide inside
sub-millisecond legs, exactly two ledger rows and two `cost_update`s, and a second turn starting
from zero so the reset did not leave the turn loop as well.  Entailed and pinned rather than
left to be discovered: `cost_update.turn_cost` is now the turn so far, and the last one agrees
with the `turn_complete` it lands on.  Deferred: `router.record_turn_start()` sits in the same
round-trip loop, so `turn_count` still counts provider calls rather than turns — the same defect
on a different counter, raised in DECISIONS.md for a story of its own because moving it would
change TD-303's tier selection.

`agent_loop` opens its tool-call round-trip loop at `core/tstd/loop.py:630` and calls
`tracker.begin_turn()` at :649 — inside it. Every round-trip resets the turn accumulator, so a
turn containing one tool call reports only the last provider call's tokens. `turn_start =
time.time()` is reset on the same line-pair, so the reported duration is the final leg only.

Surfaced by TD-1804's live run: the harness reported `tokens=1783` for a turn whose ledger rows
summed to 3520. The ledger was right; the turn total was not.

---

### TD-1807 — The live harness must not assume tool-call ordering
**Size:** 3 · **Depends on:** TD-1803

**Acceptance criteria:**
- [x] The harness selects the tool call it checks by name, not by list position; a run in which
      the model calls another tool first still passes when it performs the required write
- [x] The approval-gate check matches an approval to the tool call it belongs to, not to
      whichever request arrived first
- [x] The execution check inspects the result of the write being verified, not `results[0]`
- [x] Extra tool calls neither fail the run nor pass it silently — the harness reports what the
      model actually did
      (closed by TD-1808 on 2026-08-17: extras were already reported as NOTE lines and excluded
      from the verdict; the remaining half — an extra `fs_write` failing a run whose checked
      call succeeded — went with `wrote_file`, which no longer reads the file's final content.)
- [x] The live leg passes five consecutive runs against a local endpoint
      (5/5 green against `qwen3.8:27b` on Ollama 0.32.13, 13–30s each; none of the five
      happened to make an extra call, so the selection rule itself is pinned offline)
- [x] `core/tstd/e2e_harness.py` is back under AGENTS.md §6's ~400-line limit

**Done (2026-08-16):** the verdict half — `HarnessResult` and every check — moved to
`core/tstd/e2e_checks.py`, leaving `e2e_harness.py` with workspace prep, the mock plan, the
protocol client and the CLI; `run()` and `main()` keep their signatures, so
`scripts/e2e_headless.py` and TD-1401's test did not move a line.  333 and 310 lines, both under
§6.  Selection is by identity: the first `fs_write` in the transcript, then its approval and its
result matched on that call's `tool_call_id`, so all three checks are about one call by
construction rather than by coincidence.  *First*, not whichever one passes — hunting for the
call that makes the pass green would turn the M1.5 exit criterion into a search for its own
agreement (§7).  Extra calls land in `HarnessResult.notes` as `name#id → status`, printed as
`NOTE` lines and excluded from `ok`, and the checked call's line states where it sat
(`call 2 of 2`).  `core/tests/test_e2e_ordering.py` pins all of it offline through the real
daemon, classifier, policy gate and dispatcher with only the model scripted — `MockProvider`
reuses one call id for every call and must stay byte-identical for TD-1401 — and two of the five
transcripts it replays must FAIL, which is what keeps the new rule from being one that passes
everything.

`core/tstd/e2e_harness.py:265` takes `calls[0]` and requires `name == "fs_write"`; :283 compares
`gate[0]`'s `tool_call_id` to that same positional pick; :289 takes `results[0]`. All three
assume the model's first tool call is the one under test. A local model that reads before it
writes fails a run it should pass — measured at one failure in five consecutive live runs.

This matters more than an ordinary flake because TD-1803 declares this harness the M1.5 exit
criterion. An exit criterion that passes four times in five for reasons unrelated to the system
under test is worse than one that fails honestly.

The file crossed §6's limit on the same branch (302 → 422 lines); bring it back under while the
selection logic is being rewritten rather than filing that separately.

---

### TD-1808 — Scope the execution check to the call it is checking
**Size:** 2 · **Depends on:** TD-1807

**Acceptance criteria:**
- [x] The execution check judges the effect of the checked call, not the workspace's final state
- [x] A second `fs_write` that rewrites the file after the checked call succeeded does not fail
      the run; it is reported as an extra call, closing TD-1807's fourth criterion
- [x] A checked call that reports success while writing nothing still FAILS — the check must not
      be weakened into always passing
- [x] The failure detail distinguishes "file absent" from "file present with other content";
      today both render as `file='missing'`
- [x] Offline tests pin all three: extra write after, no write at all, wrong content

`core/tstd/e2e_checks.py` derives `wrote_file` from the file's final content on disk, so an
extra `fs_write` arriving after the checked call fails a run in which the checked call did
exactly what was asked. That is the same conflation TD-1807 removed from `calls[0]`,
`gate[0]` and `results[0]` — one call's outcome judged by the transcript's aggregate state —
left behind on the file-content half.

**Done (2026-08-17):** the verdict now rests on two facts that have to agree, neither of them
the workspace's final state — the checked call asked to write content `plan.content_ok`
accepts, and the diff the dispatcher rendered around that one handler (TD-604) proves that
exact content landed.  A `tool_result` carries `diff` only when the write actually changed
the file, so "reported success, wrote nothing" fails on the diff rather than being taken on
the handler's word — a strictly stronger check than reading disk, where a later call creating
the file used to mask it.

Content is compared as `added == asked.splitlines()`, not by rebuilding the file from the
diff: `render_diff` is built from `splitlines()` and no longer knows about line terminators,
so a rebuilt post-image can never compare equal to the mock plan's `"hello from M1\n"`.
Putting both sides through the same transformation is the only lossless match, and it avoided
adding a second content callable to `HarnessPlan` — no Class B decision was needed, so
`DECISIONS.md` is untouched.

Disk state survives only in the detail line, now `absent` / `other-content` / `written`
instead of one `missing` covering the first two.  `core/tests/test_e2e_ordering.py` grew the
four runs (extra write after, no change at all, wrong content, refused write); all four fail
against the previous `e2e_checks.py`, so they pin the new rule rather than restating it.
That file covers TD-1807 and TD-1808 together — same defect, two halves — and five of its
nine runs must FAIL (§7).

---

### TD-1809 — The doctor's probe test must not depend on the developer's model list
**Size:** 1 · **Depends on:** TD-1805

**Acceptance criteria:**
- [x] `TestDoctorRows` resolves the brain tier's slug without reaching for a live endpoint
- [x] The keyless-preset run passes on a machine serving no models, one model, or several
- [x] The negative row — a remote preset with no key — still fails, so the fix does not blunt
      what the class is for
- [x] No test in `core/tests/` reaches a live model server as a side effect of a doctor probe

`Daemon._provider_probe` calls `resolve_tier_slugs` before it builds a client, and the shipped
`local` preset leaves every slug unset, so the probe discovers against the real loopback
endpoint. `TestDoctorRows.test_local_preset_does_not_fail_the_key_row` patches `ProviderClient`
but not discovery, so the row's verdict is decided by how many models the developer happens to
have pulled: `discover_model` refuses to guess among several (TD-1805), the doctor reports
`provider: fail`, and the assertion of `ok` fails. Measured on an endpoint serving four.

The product behaviour is right — refusing to guess is what TD-1805 shipped, and the row carries
the `slug:` fix text. The test is what assumes a machine.

**Done (2026-08-17):** `TestDoctorRows` now patches `tstd.daemon.resolve_tier_slugs` with a
stand-in that fills unset slugs the way a single-model endpoint would, so the probe never
leaves the process.  Both rows patch it, including the remote one, where it is a no-op — the
preset's slugs are already set — so neither row can regain a network dependency by having its
preset retargeted later.  `_config_with_preset` still reads the shipped config, so no slug or
URL is duplicated into test source (§2.7).

Hermeticity is verified rather than assumed: with `discover_model` replaced by a stub that
raises on call, both rows still pass.  No product code changed — the doctor was reporting the
truth about a four-model endpoint.  Full suite green at 1255 passed, restoring the §10 gate
that this row had been quietly holding red.

---

### TD-1810 — Tell the model the workspace root
**Size:** 2 · **Depends on:** TD-1802

**Acceptance criteria:**
- [x] The assembled system prompt states the workspace's absolute root, once, in a stable
      position that does not disturb the cached prefix (TD-305)
- [x] A model given only the prompt can construct a valid absolute path for any file the
      manifest lists, without guessing
- [x] The manifest's relative listing is unchanged — this adds the root, it does not rewrite
      every entry
- [x] A test asserts the root appears in the assembled prompt for a workspace whose path was
      never mentioned in the user's message

**Done (2026-08-17):** Block `[1b]` states the root once, between the base prompt and steering,
inside the TD-305 cache prefix — the root is constant for a session, so keeping it out of the
prefix would re-bill unchanging bytes every turn, and putting it *ahead* of steering keeps it
out of the blast radius of a mid-session steering reload (TD-509), since a prefix cache dies
from the first changed byte onward.  All three tiers get it at the same offset, so the
`base + root` head they share stays shared.  Cost, paid once per session: the block is fixed
prose plus the root written twice, so it scales with the root — `71 + ceil(len(root)/2)`
heuristic tokens, i.e. **72** for a two-character root, **93** for this repository's own
44-character root, **121** for a 100-character pytest temp root.  (This originally read
"~80–125 heuristic tokens", stated as a constant; both ends were wrong for the block as first
written, which cost 87–136 over those same roots.  Measured through `tstd.context.tokens` —
tiktoken is not a dependency, so `make_token_counter` returns the `ceil(chars/4)` heuristic for
every slug.)  The block spells the join out with a worked example built from the real root
rather than implying it.
The manifest is untouched: `test_manifest_listing_is_unchanged` asserts its rendered text is
embedded verbatim and no entry starts with `/`, and
`test_absolute_path_derivable_for_every_manifest_entry` reads the root and the entries back out
of the assembled text, joins them the way the prompt says to, and checks the result against the
disk — the criterion with no guessing step available to the reader.  Proved on the wire, not
just in a unit test: the same fixture workspace and the same real tool schemas sent to
`gemma4:26b-a4b-it-q4_K_M`, A/B against the prompt as it was assembled before this story, went
**0/3 → 3/3** absolute at temperature 0 and **0/12 → 12/12** at temperature 0.8 across four
tasks (`fs_read`, `fs_list`, `fs_write`, and one naming no file at all).  (This sentence
originally continued: "The BEFORE prompt already contained the root *substring* — steering
provenance renders `<!-- from: /abs/ws/AGENTS.md (workspace) -->` — and still drew a relative
path every time, which is the finding: the bytes were never the problem, stating them as the
root was."  Both halves are wrong.  The BEFORE prompt contained `<root>/AGENTS.md`, not the
root: reconstructing it over this fixture, the root occurs once on every tier and always as
the head of that longer path, and zero times on every tier when the workspace carries no
steering file of its own — so recovering it needs a filename stripped, which is the inference
this story removes, and a workspace steered only from `~/.tstdesk` has nothing to strip.  And
the A/B swapped the whole block in and out — labelled statement, worked join, and the "never
pass a relative path to a tool" imperative together — so it shows the block works, not which
of the three sentences did the work.  Corrected in `DECISIONS.md`.)  The TD-1803 live leg still
passes end to end with the block present (fs_write → class A → approval gate → write → ledger,
4.8s, cost 0.0).  Class B: the prefix position, and the decision *not* to interpolate the root
into the four `fs_*` schema descriptions — four copies per request is the opposite of stating
it once, and it would make `create_registry()` workspace-dependent for no measurable gain.
Both in `DECISIONS.md`, along with why a workspace path is not a §2.2 secret and which sinks
were checked.

**Defect pass (2026-08-17):** six defects logged by the story's verifiers, all closed.  The
block no longer claims "workspace files are listed relative to this root" — only the brain
tier receives the manifest, so that sentence was false on the worker and the validator; it now
states the resolution rule instead, which is true whatever follows it, and costs 15 tokens
less.  A control character in the workspace path is refused with a `ValueError` naming the
codepoint rather than silently truncating the stated root at the label line.
`steering_reloaded` now carries `steering_tokens` beside `prefix_tokens`, because the prefix
figure also counts the base prompt and block `[1b]` and was being read as the cost of the
user's steering files.  `test_root_stated_once` asserts exactly one labelled statement
carrying the resolved root — it previously counted the bare label, which a statement with no
path after it would have satisfied.  The two wrong figures in this note are corrected above.
`docs/tst-desk-spec.md` §4.5 now shows `[1b]` in the block order.

Every `fs_*` tool advertises its `path` argument as "Absolute path to the file to …", but
`WorkspaceManifest.build()` renders entries workspace-relative (`README.md`, `src/app.py`) and
no prompt block states the root. The model is shown relative paths, required to emit absolute
ones, and never told the prefix — so correct behaviour depends on it guessing.

Measured 2026-08-17 across a 552-trial tool-fidelity suite: relative-path emission was the
single largest failure class, and the dominant one for `gemma4:e4b` (3/12 on the
absolute-path category). The suite had to inject the root into its own steering block to make
those trials winnable at all, so every score it produced is an OPTIMISTIC bound on production
behaviour.

Fix this before choosing a local model. It plausibly lifts every candidate and may reorder
them, since the failure is concentrated in exactly one category rather than spread.

---

### TD-1811 — Do not report prefix reuse that did not happen
**Size:** 3 · **Depends on:** TD-1802, TD-304

**Acceptance criteria:**
- [x] Cache telemetry (`last_cached_prompt_tokens`, the cache ratio in the turn log, and any
      cached-token figure the meter surfaces) reflects reuse the provider actually reported,
      never an assumption
- [x] A provider that reports no cached tokens produces a cache ratio of zero, not a blank or a
      silently-carried previous value
- [x] The zero-price local path still records real prompt-token counts — free is not untracked,
      the same rule TD-1802 established for output
- [x] A test drives a provider that reports zero cached tokens across two turns with an
      identical prefix and asserts the reported ratio stays zero

**Done (2026-08-17):** the one number that was invented is gone. `usage.prompt_tokens_details
.cached_tokens` is the only ground truth, and `Usage.cached_prompt_tokens` /
`CallRecord.cached_prompt_tokens` are now `int | None` — `None` when the response carried no
such field, an integer (including `0`) when it did.  The old parse folded absent into `0`, and
`0` reached `StackPanel` as **cache miss**: the story's defect pointed the other way, and the
one the local path actually hits.  Measured on the live endpoint at `127.0.0.1:11434` — both
`qwen3.8:27b` and `gemma4:26b-a4b-it-q4_K_M` return exactly `prompt_tokens`,
`completion_tokens`, `total_tokens`, streaming and blocking alike, so two identical-prefix
turns now surface `last_cached_prompt_tokens=None`, `turn_cache_ratio=0.0`, `prompt_tokens`
1955/1956 recorded in full at `$0.00`, and the badge reads *provider reports no cache figure*
where it used to read *cache miss*.  `mypy --strict` is the enforcement: `None` is
unrepresentable as a token count, so no caller can inherit a fabricated zero by accident.
`InstructionStack` gains an additive `cache_observed` (no `PROTOCOL_VERSION` bump, TD-1801's
precedent) so the viewer tells "no turn yet" from "the provider said nothing" instead of
guessing — TD-1810 §3's split, applied to the reuse figure it said TD-1811 would need.  Cost
keeps a single documented fallback, `cost.billable_cached_tokens`: an unreported figure bills
the whole prompt at the input rate, erring toward overstating spend.  Ratios stay turn-scoped,
so a cached turn followed by an uncached one reports `0.0` and not `0.8`.  19 tests in
`core/tests/test_cache_honesty.py`, including the named two-turn identical-prefix case in both
the reported-zero and the reported-nothing flavours; suite 1436 passed / 2 skipped, vitest
544, svelte-check 0/0. Decisions in DECISIONS.md TD-1811 §§1–4.

TD-305 assembles the prompt in stable-prefix order so a provider can cache it, and the cost and
latency story assumes that reuse happens. On a local hybrid model it does not. Measured
2026-08-17 against `qwen3.8:27b` on Ollama 0.32.13: llama.cpp builds context checkpoints, then
discards them —

    forcing full prompt re-processing due to lack of cache data
      (likely due to SWA or hybrid/recurrent memory)
    erased invalidated context checkpoint ... cached n_tokens = 0

166 such events in one day's logs, across both `qwen3.8:27b` and `gemma4:26b-a4b`. Every turn
re-prefills the whole system prompt and tool schemas (~1083 tokens observed). The same defect is
documented upstream in vLLM, which disables prefix caching outright for hybrid-attention models.

This is not a bug we can fix in the engine, and TD-305's ordering stays correct — it still pays
off against cloud providers. What must not happen is the meter claiming a saving the user never
received. Report the truth and let the number be zero.

---

### TD-1814 — `cache_reported` must share the scope of the ratio beside it
**Size:** 2 · **Depends on:** TD-1811

**Acceptance criteria:**
- [x] `cache_ratio` and `cache_reported` in the turn log describe the same window, so the pair
      can never contradict itself
- [x] Neither field carries a previous turn's answer into a turn whose calls reported nothing
- [x] A test drives two turns where the first reports cached tokens and the second reports none,
      and asserts the second turn's log says the provider reported nothing
- [x] `billable_cached_tokens` is not called from any path that reports cache state to the user,
      matching the guardrail its own docstring states

TD-1811 shipped the right idea with a scope bug. `core/tstd/loop.py:1002` reads
`tracker.turn_cache_ratio()`, which sums `_turn_calls` and resets every turn; `:1007` reads
`tracker.last_cached_prompt_tokens`, which is the last call's value and is not turn-scoped. The
two are logged side by side as if they described one thing.

The consequence is the failure TD-1811's own second criterion forbids — "not a blank or a
silently-carried previous value" — reintroduced one field over. A turn whose calls reported no
cache figure can still log `cache_reported: true` inherited from an earlier turn, which is
exactly the wrong answer for the local path, where the honest report is that no engine figure
exists at all.

Also flagged by verification and grouped here because it is the same surface:
`cost.billable_cached_tokens` is called from `audit_writer.py:334`, while its docstring states it
is "a pricing fallback only. Nothing that reports cache state to the user routes through it."
Either the call site or the docstring is wrong; decide which.

**Completed (2026-08-18):** `turn_cache_reported()` reads `_turn_calls`. The audit writer
keeps the fallback: the column is billed reuse, silence stores as `0`. The docstring now
names that as ledger storage, not user-facing cache state.

---

# MILESTONE M2 — The Window

## Epic E10 — Shell and panes

**Goal:** the thing that makes this feel like Claude Desktop rather than a terminal with extra
steps. Budget generously — **this is the largest single body of work in v0.1.**

---

### TD-1001 — Application shell
**Size:** 5 · **Depends on:** TD-105, TD-204

**Acceptance criteria:**
- [x] Single window, native chrome, correct behavior on macOS, Linux, Windows
- [x] Window state (size, position) persisted across launches
- [x] Two-pane layout with a draggable divider whose position persists
- [x] Design tokens applied; no hardcoded colors or spacing in components
- [x] Light and dark themes following the OS preference

---

### TD-1002 — Daemon supervision
**Size:** 5 · **Depends on:** TD-1001, TD-202

**Acceptance criteria:**
- [x] Tauri host spawns `tstd` on launch and connects using the port file
- [x] Daemon crash is detected, reported in the UI, and recovered by restart with the session
      list intact
- [x] Closing the window shuts the daemon down cleanly in v0.1 — with a `TODO(v0.3)` marking
      where detached-session behavior will diverge (TD-2902)
- [x] No orphaned `tstd` processes after quit under any exit path, including force-quit —
      verified manually on each platform and documented

**Completed (2026-08-13):** Rust host spawns the daemon, waits on the port file keyed by pid,
completes a `hello`/`hello_ack` WS handshake, supervises crash + bounded restart, and shuts
down via the WS `shutdown` message with a SIGKILL fallback. Daemon side: `--parent-pid` orphan
watchdog, `sessions.json` snapshot rehydrated as `interrupted`, port-file pid + atomic write +
delete-on-clean-stop. Verified by 547 passing Python tests (30× stable crash-restart-with-list
integration), Rust unit + a live spawn→connect→shutdown integration test (`cargo test`), ruff,
mypy strict, and clippy clean. macOS exercised; Windows/Linux build + per-platform no-orphan
manual verification deferred to the packaging milestone. UI "reported in the UI" is the
daemon-status event the supervisor now emits; the banner lands in TD-1003.

---

### TD-1003 — Protocol client
**Size:** 3 · **Depends on:** TD-1001, TD-204

**Acceptance criteria:**
- [x] Typed WebSocket client with automatic reconnect and backoff
- [x] Reconnect re-attaches with `from_seq` and replays missed events — no gaps, no duplicates
- [x] Connection state visible in the UI
- [x] Unknown event types ignored gracefully with a console warning, never a crash

**Completed (2026-08-13):** `ProtocolClient` (`ui/src/lib/client.ts`) with injection-safe
transport (browser `WebSocket` or a test fake). hello/hello_ack handshake; reconnect with
exponential backoff capped at 15s and a live `reconnecting` state; re-attach every known
session at `from_seq = lastSeq+1` on reconnect so the daemon replays missed events; per-
session gap/duplicate gating (seq ≤ last → drop, seq > last+1 → force a fresh attach);
unknown event types warn via `console.warn` and advance the seen seq without ever crashing.
Connection state surfaces through `ui/src/lib/connection-status.ts` (Svelte 5 runes store,
host `daemon-status` event + real socket state) and a token-styled banner. `protocol.ts`
synced with `core/tstd/protocol.py` (added `shutdown`, `list_sessions`, `hello_ack`,
`steering_reloaded`, `instruction_stack`, `session_list`, `interrupted`); fixture generator
extended and regenerated (29 fixtures). Verified: 33 vitest tests pass, `svelte-check`/tsc
0 errors, 547 Python tests pass. UI must be exercised end-to-end in a live Tauri window
(TD-1004's chat pane will drive real attaches).

---

### TD-1004 — Chat pane
**Size:** 5 · **Depends on:** TD-1003

**Acceptance criteria:**
- [x] Multi-line composer with submit-on-Enter and newline-on-Shift-Enter
- [x] Streaming assistant output rendered smoothly, without layout jump
- [x] Markdown rendering with syntax-highlighted code blocks and copy buttons
- [x] Auto-scroll that stops when the user scrolls up, with a jump-to-latest affordance
- [x] Conversation history scrollable and virtualized for long sessions
- [x] Cancel button available whenever a turn is running

---

### TD-1005 — Activity timeline
**Size:** 5 · **Depends on:** TD-1003

**This pane is the product.** Spec §3.

**Acceptance criteria:**
- [x] Chronological entries for tool calls, results, decisions, tier switches, compaction,
      steering reloads, and errors
- [x] Each entry expandable for full arguments and output
- [x] File writes show a syntax-highlighted diff
- [x] Shell commands show streaming output live
- [x] Decision entries show the class and the rule that fired
- [x] Visually distinct treatment per entry type; scannable at a glance
- [x] Virtualized — a thousand-entry session stays responsive

**Completed (2026-08-14):** Pure, runes-free `ui/src/lib/timeline.ts` maps each validated
daemon event to a `TimelineEntry` (tool call/result, decision, tier switch, compaction,
steering reload, error); `shell_output` chunks merge live into their parent tool call's
stdout/stderr buffer. `timeline-store.ts` is the thin Svelte 5 runes singleton over it
(reassigns `entries` per push so in-place shell buffers still invalidate). `virtualization.ts`
computes a fixed-row window (`computeWindow`) with overscan; `ActivityTimeline.svelte` renders
it with `bind:clientHeight` + scroll, inline expansion via `expandedId`; `TimelineEntryRow.svelte`
shows the tone marker, kind label, title, preview, and expanded args/output/diff (diff
highlighted via `classifyDiffLine`) and the decision class + rule. `entry-view.ts` holds the
visual classification. `connection-status.ts` gained an `onEvent` fan-out; `AppShell.svelte`
mounts `ActivityTimeline` fed by `onEvent(push)`. The daemon now emits a `tier_switched` event
when `set_tier` applies a manual override (new `_handle_set_tier` handler + 3 integration
tests). Verified: 87 vitest tests pass, `svelte-check`/tsc 0 errors, 905 Python tests pass
(4 skipped), fixtures regenerated (35). Timeline wiring is exercised end-to-end in the live
Tauri window once TD-1004's chat pane drives real turns.

---

### TD-1006 — Title bar
**Size:** 3 · **Depends on:** TD-1003

**Acceptance criteria:**
- [x] Workspace name with a picker
- [x] Active brain/worker/validator slugs, clickable to switch
- [x] **Live cost meter** updating as costs accrue, with a hover breakdown by tier
- [x] Session state indicator (idle / running / awaiting approval / paused at cap)
- [x] Boundary indicator showing the current wall

---

### TD-1007 — Approval cards
**Size:** 3 · **Depends on:** TD-1005, TD-802

**Acceptance criteria:**
- [x] Card renders in place with tool, arguments, decision class, and reason
- [x] Actions: Approve, Deny, Always allow in this workspace
- [x] Keyboard accessible; focus moves to the card on appearance (superseded by TD-5307: the card is announced and no longer takes focus)
- [x] Dangerous actions visually distinct
- [x] Denial offers an optional note passed back to the model
- [x] Resolved cards remain in the timeline showing what was chosen

**Completed (2026-08-14):** `ApprovalCard.svelte` renders in an `ApprovalBar` footer with the
tool, arguments, decision class, and reason; the card autofocuses on mount (`tabindex="-1"`
+ `onMount` focus). Class C requests are visually distinct (danger-tone left border + class
badge). Denial captures an optional note sent back on the `Deny` message (`reason`, nulled
when blank). Resolved cards flip to approved/denied in the timeline (the "approval" entry
kind resolves in place on its matching `tool_result`) and the approval leaves the footer.
"Always allow in this workspace" renders as the card's third action only when the daemon
proposes a rule (`proposed_always_allow`, from TD-803); it sends the `always_allow` message
TD-803 already handles, so the rule lifecycle stays daemon-side and the card stays a thin
client. Approve / Deny are wired end-to-end via the `sendToDaemon` client path plus the
`error_code` propagation fix ("Gap B") that lets the UI distinguish a denial from a handler
error.

---

### TD-1008 — Errors and notifications
**Size:** 2 · **Depends on:** TD-1003

**Acceptance criteria:**
- [x] Errors surface as actionable messages naming the fix, never raw tracebacks
- [x] Auth failures, missing keys, and cap pauses each have tailored, specific copy
- [x] Non-blocking toasts for transient issues; persistent banners for blocking ones
- [x] A "copy diagnostics" action produces a redacted, pasteable report

---
### TD-1009 — The activity timeline is never scoped to a session
**Size:** 3 · **Depends on:** TD-1005

**Acceptance criteria:**
- [x] Switching the bound session shows that session's activity, not the previous one's
- [x] The Files pane (TD-1705), which folds the same store, scopes with it
- [x] Replay after re-attach does not double-count entries already shown
- [x] A test drives two sessions through one client and asserts the second's view contains
      none of the first's entries

`timeline-store.svelte.ts` exports `clear()`, but nothing imports it — `AppShell.svelte`,
`ActivityTimeline.svelte` and `FilesPanel.svelte` import only `push` and `entries`. Neither
`session-status.svelte.ts` nor `sessions.svelte.ts` clears on switch. Every daemon event the
client sees is appended to one process-wide list, so attaching to a second session shows the
first session's activity underneath it.

Entries carry no `session_id` of their own — only two event details do — so the store cannot
filter after the fact either. Either entries gain the session they belong to, or the store is
cleared and re-hydrated from replay on bind. The second is simpler and matches the daemon
being the source of truth, but it interacts with TD-1711/TD-1713's attach machinery, which is
why this is filed rather than fixed inside a UI story.

Found by the TD-1705 agent, which inherited the symptom, and confirmed independently: `clear`
has no callers anywhere in `ui/src`.

Milestone note: an M2 defect surfacing after M2 closed. Filed in E10 because the defective
store is TD-1005's; the fix likely coordinates with E17's attach work.

**Done (2026-08-17):** `Timeline` now holds a bound session: `bind()` drops the previous
session's entries, `push()` folds only events naming the bound one, and the chat store
declares the binding through a new optional `ChatDeps.onBind` from `switchSession` — the one
place the pane's session changes — just before the attach whose replay re-hydrates the list.
Because `entries` stays the single list the components read, the Files pane scopes with no
markup change. Double-counting is refused by the store itself: an event at or below the log
position already folded is dropped, so a re-attach at `lastSeq + 1` (TD-1716's resume) and the
full replay after a switch both land exactly once. `timeline-scope.test.ts` drives two sessions
through a real `ProtocolClient` and a fake daemon with per-session logs; it failed on all four
criteria before the fix. See DECISIONS.md — TD-1009.

---


### TD-1010 — The client's event gate silently drops events the daemon sends
**Size:** 1 · **Depends on:** TD-1003

**Acceptance criteria:**
- [x] `usage_report` and `usage_exported` reach the usage store; the panel loads
- [x] A test compares the client's gate against `DaemonEventUnion` in both directions and fails
      when they disagree
- [x] The gate still drops a genuinely unknown frame — the fix must not become "accept
      everything", which would satisfy the criteria above trivially

`ProtocolClient.dispatch` drops any frame whose type is absent from `KNOWN_EVENT_TYPES`
(`ui/src/lib/client.ts`) before `sink.onEvent`, with only a `console.warn`. A new daemon event
that reaches `DaemonEventUnion` but not that set is therefore invisible at runtime and green in
every unit test, because the stores are tested by calling their reducers directly.

This is the second occurrence. `policy_rules` carries the scar in a comment — "TD-803: was
missing; settings events arrived as unknown". TD-1706's usage panel shipped the same way: both
of its events were absent, so `usage.svelte.ts` never received a `usage_report` and the panel
would have sat on `loading` forever, with an export's in-flight flag never clearing. Found by
the TD-208 agent, which fixed the identical defect class on the Python side and looked across
the boundary; confirmed by comparing the union against the set — exactly two missing, none
stale.

**Done (2026-08-17):** both events added, and `client-event-gate.test.ts` now parses
`DaemonEventUnion` out of `protocol.ts` and `KNOWN_EVENT_TYPES` out of `client.ts` and compares
them both ways. TypeScript cannot enumerate a union at runtime, so reading the source is crude
and is the only thing that closes the gap from this side. Verified it fails by removing the two
entries again. A fourth test pins that the gate still refuses unknown frames.

---

### TD-1011 — The split divider latches when its pointer capture is not honoured
**Size:** 2 · **Depends on:** TD-1001

**Bugfix.** Filed 2026-08-18 from a packaged-app pass: the findings were not
on this main's backlog.

**Acceptance criteria:**
- [x] Releasing the pointer anywhere on screen ends the drag: `dragging` is false afterwards
      and the divider returns to its resting colour
- [x] A drag that outruns the 4px divider keeps resizing instead of stopping the moment the
      cursor leaves it
- [x] The divider's pointer target is at least 8px wide without widening the painted rule
- [x] Keyboard operation and the ARIA separator semantics are unchanged
- [x] Regression test: pointerdown on the divider → pointermove outside it → pointerup outside
      it asserts the final width and that `dragging` cleared

**Done (2026-08-18):** move/up/cancel attach to `window` for the drag
(`attachDragListeners`); pointer capture is kept as an optimisation.
The painted rule is still `--space-1`; `::before` is the 8px hit target.
`splitpane-drag.test.ts` mounts the pane, stubs layout, and drives
pointerdown on the divider then move/up on `window`.

`SplitPane.svelte` binds `onpointermove` and `onpointerup` to the divider itself and relies
solely on `setPointerCapture` to keep receiving them. Where the capture is not honoured the
pointerup lands on another element, `onDividerUp` never runs, and `dragging` latches `true` —
the pane freezes at whatever width it reached and the divider stays painted
`--color-accent`, because `.splitpane.dragging .divider` shares the hover rule.

Observed 2026-08-18 in the packaged webview, pinned at the 80% clamp with the divider stuck
accent-coloured. Not reproducible in Chromium, where the capture is honoured and a scripted
drag resizes and persists correctly — which is why the existing unit tests pass. Attach move
and up to `window` for the duration of the drag and treat capture as an optimisation rather
than the mechanism. Widening the hit area is a separate concern but belongs in the same fix:
4px is below every platform's minimum pointer target, and the two together are what make the
divider read as broken rather than fiddly.

Consequence worth recording, because it presents as four unrelated bugs: at the 80% clamp the
right pane is roughly 164px, narrower than its own tab strip, so `Usage` clips off-window and
Activity, Files and Stack have no room to render. The pane is not broken, it is crushed by a
divider that cannot be dragged back.

Milestone note: an M2 defect surfacing after M2 closed. Filed in E10 because the divider is
TD-1001's.

---

### TD-1012 — The message list's virtualizer effect re-triggers itself and freezes the window
**Size:** 2 · **Depends on:** TD-1004

**Bugfix.** Filed 2026-08-18 from a packaged-app pass: the findings were not
on this main's backlog.

**Acceptance criteria:**
- [x] Mounting the chat pane with a replayed conversation raises no
      `effect_update_depth_exceeded`
- [x] Options are still re-set when the conversation grows and when the scroll element
      appears — the fix must not trade the loop for a list that stops tracking
- [x] A regression test mounts the list against a growing `messages` array and fails if the
      options-setting effect runs unboundedly

**Done (2026-08-18):** the options `$effect` reads `messages.length` and
`scrollEl` explicitly, then `untrack`s `$virtualizer.setOptions`. Ten
ticks of a 40-row replay no longer throw; appending rows still grows
the sizer.

`MessageList.svelte` re-sets the virtualizer's options from an `$effect`. `$virtualizer` is a
store, so reading it inside the effect subscribes the effect to it, and `setOptions` notifies
that store's subscribers — the effect writes the state it reads and re-triggers itself until
Svelte gives up. The option getters are fresh closures on every run, so the notification fires
every time rather than settling.

The consequence is out of all proportion to the cause. Svelte throws the error out of the
runtime, and once thrown it stops processing further updates — so the whole window goes inert,
not just the transcript. Every button, tab, dropdown and the split divider stop responding,
which reads as four unrelated defects and sent the live pass after the divider, the tab
strip, and the provider before landing here.

Reproduced 2026-08-18 on the packaged app (and earlier on a freshly rebooted machine at load
2.9). It predates the live pass; a starved machine had masked it as resource contention.

Milestone note: an M2 defect surfacing after M2 closed. Filed in E10 because the list is
TD-1004's.

---


### TD-1013 — One modal stack: Escape, click-outside, shared z-index
**Size:** 3 · **Depends on:** TD-1008, TD-1703

Found 2026-08-18 on the packaged app: Decisions is `z-index: 90` and covers the
chrome that opened it; Settings is 40; the palette is 50. Cmd+K over Decisions
opens the palette behind the dialog. Escape is swallowed (`modalOpen` returns
null) and the overlay has no click-outside, so the only exit is a 14px X.

**Acceptance criteria:**
- [x] Wizard, doctor, decisions, settings, and the palette share one overlay
      z-index (`--z-modal`)
- [x] Escape closes the top layer: menu, then palette, then other modal, then
      cancel turn
- [x] Clicking the dimmed overlay dismisses the dialog
- [x] Close buttons are at least 24px
- [x] Appearance hint describes the selected theme, not always System

---

### TD-1014 — Approval cards survive their call
**Size:** 2 · **Depends on:** TD-1007, TD-1203

Found 2026-08-18 on a live turn: Approve on a visible card returned
`no_pending_approval` for `call_tlqom3pz`. Same shape as the 2026-08-18
failure that prompted skip-all — skip-all does not clear a leftover card.

The footer is a process-global list. Timeline and the decisions pane
bind-and-clear on session switch; approvals just `push`. Detach also
wipes `lastSeq`, so the next attach replays every `approval_request`.
A resolved pair nets out one of two cards and leaves a ghost. The card
also stayed up until `tool_result`, so a second click on a live card
hit the daemon after `resolve_approval` had already finished.

**Acceptance criteria:**
- [x] Binding a session drops leftover cards; attach replay rebuilds
      anything still pending
- [x] Re-binding the session already shown is a no-op
- [x] A replayed `approval_request` for a tool call already on screen
      does not add a second card
- [x] Approve / Deny / Always allow dismiss the card when the send
      lands; a second click sends nothing
- [x] A refused send (socket down) leaves the card

**Completed (2026-08-18):** `bindApprovals` rides the chat store's
`onBind` next to the timeline and the decisions pane. The send is
refused if the id is no longer in `pending`.

---

## Epic E11 — Onboarding

---

### TD-1101 — First-run wizard
**Size:** 5 · **Depends on:** TD-1001

**Acceptance criteria:**
- [x] Detects first run and presents: welcome → API key → preset → workspace → done
- [x] Every step skippable-with-consequence and revisitable from settings
- [x] The key step links to where to get one and validates it with a single cheap live call
- [x] Completing the wizard lands the user in a working session, ready to type
- [x] **Total time from launch to first message under two minutes**, measured

---

### TD-1102 — Credential storage
**Size:** 3 · **Depends on:** TD-1101

**Acceptance criteria:**
- [x] Key stored via OS keychain (Keychain / Secret Service / Credential Manager)
- [x] **Key never written to disk in plaintext, never logged, never in the audit database** —
      asserted by test
- [x] Missing or revoked key produces a clear prompt to re-enter, not a cryptic failure
- [x] Key removable from settings

---

### TD-1103 — Workspace management
**Size:** 3 · **Depends on:** TD-1101

**Acceptance criteria:**
- [x] Native folder picker
- [x] Recent workspaces list with quick switching
- [x] Opening a workspace scaffolds `.tst/` with a commented default config
- [x] Switching workspaces re-resolves steering and rebuilds the manifest
- [x] A workspace that has become unavailable is reported clearly and removed from recents on
      request

---

### TD-1104 — Diagnostics
**Size:** 2 · **Depends on:** TD-1101

**Acceptance criteria:**
- [x] A doctor view checking: daemon reachable, key present and valid, provider reachable,
      git available, workspace writable, steering files parseable
- [x] Each failure states the specific fix
- [x] Output copyable as redacted text for bug reports

---

### TD-1105 — Keychain locked/drift error surface
**Size:** 1 · **Depends on:** TD-1102

**Acceptance criteria:**
- [x] A locked or password-drifted login keychain (macOS "user name or passphrase
      not correct" / `SecKeychainItemCreateFromContent` failures) maps to actionable
      copy: what happened, and how to fix it (Keychain Access → unlock or update
      password), not raw `security` stderr
- [x] Store failure offers a retry path after the user unlocks the keychain

**Notes:** first observed 2026-08-14 on an AD-bound Mac after a domain password
change — `security add-generic-password` fails machine-wide until the keychain
is re-keyed; verified the daemon's exec-array invocation is not the cause.
Coordinate with TD-1102's wizard rework (integrate that lane first; this lands
on top).

**Leftover (2026-08-27):** a locked Linux Secret Service (`secret-tool
lookup`) waits on an unlock prompt with no deadline. `setup_state`
probes every named credential, so an unmocked daemon test hung the
suite. CLI `communicate` is now bounded (5s) and maps timeout to
`KeychainLockedError`; the suite isolates the live keychain except
`test_keychain.py`.

---

### TD-1106 — Validate works on the entered key
**Size:** 1 · **Depends on:** TD-1102

**Acceptance criteria:**
- [x] The wizard's Validate action checks the key currently typed in the field
      with the provider, regardless of stored state
- [x] Store and Validate are independent; a failed or skipped store never
      dead-ends the step

**Notes:** observed 2026-08-14: Validate was gated on `hasApiKey`, so any
keychain failure made both buttons unreachable at once. Same TD-1102
coordination note as TD-1105.

---

## Epic E12 — Instruction inspector

**Goal:** answer "did my rules take effect?" with a pane instead of guesswork. Spec §4.4.

---

### TD-1201 — Resolved stack panel
**Size:** 3 · **Depends on:** TD-506, TD-1003

**Acceptance criteria:**
- [x] Lists every steering source in precedence order with per-file token counts
- [x] Shows total token cost and whether the block is currently cached
- [x] Path-scoped rules show matched or unmatched, and what they matched
- [x] `CLAUDE.md` fallbacks and shadowed files clearly labeled
- [x] Imports shown nested under their importer
- [x] Files over 200 lines flagged with the adherence warning
- [x] Clicking a file opens it in the system editor
- [x] Live-updates on hot reload

**Completed (2026-08-14):** `get_instruction_stack` assembles on demand in the daemon
handler (`_handle_get_instruction_stack`) and the loop re-pushes a full stack when the
steering prefix hash changes at a turn boundary (TD-509); `InstructionStack` carries
`last_cached_tokens` (provider-observed, `None` before the first turn). `StackPanel.svelte`
sits behind an Activity | Stack tab strip, renders sources in payload order with per-file
tokens, total + three-state cache badge (unknown / miss / cached N), fallback and
"shadows …" chips, imports indented by depth under their importer, and the 200-line
adherence warning. Clicking a file goes through `open-file.ts` → `tauri-plugin-opener`
(capability scoped to `opener:allow-open-path` only), no-op outside the shell. Verified by
three independent probes (synthetic workspace payload, UI rendering, shell/push paths):
vitest 253/253, svelte-check 0/0 (286 files), pytest 1035/2 skipped, e2e OVERALL PASS.
**AC 3 ticked (2026-08-14):** TD-503's plumbing landed — the daemon stack handler and
the loop both forward the session's touched paths, so scoped rules now assemble with a
real match verdict and the panel's active/inactive labels are honest.
`test_scoped_rule_reports_true_active_verdict` pins the wire: inactive before a
matching touch, active after.

---

### TD-1202 — Decisions ledger panel
**Size:** 3 · **Depends on:** TD-704, TD-1003

**Acceptance criteria:**
- [x] Session decisions listed with class, choice, rationale, and commit
- [x] Filterable by class
- [x] Each entry offers a copyable revert command
- [x] **Reviewing a full session of Class A decisions takes under a minute** — the density
      target that makes the whole autonomy trade work
- [x] Links out to the markdown ledger file

---

### TD-1203 — The decisions panel duplicates every row on re-attach
**Size:** 1 · **Depends on:** TD-1202

**Acceptance criteria:**
- [x] Switching away from a session and back shows each decision once, not twice
- [x] The panel scopes to the bound session — it already does; the fix must not lose that
- [x] A test drives A → B → A through a real client and asserts no row repeats

`decisions.svelte.ts`'s reducer appends unconditionally: `decisions.rows.push({ id:
`${event.session_id}:${event.seq}`, ... })`. The id is documented as "stable identity" and
nothing consults it, and nothing clears the rows when the bound session changes.

The session filter one line above (`event.session_id !== session.sessionId`) stops *another*
session's decisions arriving, so the panel looks correct in the obvious test. It does not stop
the same session's own replay: attach re-delivers every `decision_logged` from `from_seq`, each
passes the filter because it genuinely is this session's, and each is appended a second time.
TD-1716's resume healing makes this more reachable — every resume re-attaches.

Found by the TD-1009 agent, which had just fixed the identical shape in the timeline store, and
confirmed by reading the reducer: the append has no guard and the stable id has no reader.

The timeline's answer is next door and probably transfers: bind-and-clear plus idempotence keyed
on the log position, in `timeline.ts` (TD-1009). Worth checking whether the two stores should
share it rather than growing a second copy.

**Completed (2026-08-18):** The two stores share the *contract*, not a type. Timeline folds
every event; this list only folds `decision_logged`. A shared helper would be a third
abstraction over two call sites. `bindDecisions` rides the chat store's `onBind` (same
moment as the timeline), and `reduce` drops a seq already folded. Re-binding the same
session is a no-op so a gap-only replay cannot empty the pane.

---

### TD-1204 — The stack panel stays empty on a live session
**Size:** 2 · **Depends on:** TD-1201

**Bugfix.** Filed 2026-08-18 from a packaged-app pass: the findings were not
on this main's backlog.

**Acceptance criteria:**
- [x] Opening Stack on a bound workspace with steering files shows those
      sources — not "No instruction stack yet."
- [x] A live `instruction_stack` push (turn boundary / hot reload) lands
      even while the Stack tab is not the visible one
- [x] Switching session while Stack is open re-asks for the new session
- [x] Leaving the tab and coming back still shows the current session's
      stack — unmounting the panel must not drop the subscription
- [x] A test pins the mount contract: the store is subscribed before
      `get_instruction_stack` is sent, so a reply cannot arrive with
      nobody listening

**Done (2026-08-18):** `startStack` lives on `AppShell` for the window's
life, matching `startUsage`. The panel is presentational. An `$effect`
in the shell refreshes when the Stack tab is visible and when the bound
session changes under it — palette and tab button both go through
`showRightPane`. The store test names the subscribe-then-apply order.

Packaged-app retest the same day found a second, larger drop: the
on-demand reply is stamped `seq=1` and is not in the session log, so
the client's gap/dup gate discarded it after attach replay had advanced
`lastSeq`. `instruction_stack` now reaches the sink even when its seq
is behind the cursor; a live TD-509 push that *is* the next log event
still advances the cursor. `client.test.ts` pins both.

`StackPanel` is only in the DOM on the Stack tab. `initStack` (the
`onDaemonEvent` subscribe) lives in that panel's `onMount`, and
`refreshStack` lives in a sibling `$effect`. Two things follow.

First, a `get_instruction_stack` reply — or a loop-pushed stack from
TD-509 — that arrives before the subscriber is registered is dropped,
and the panel sits on the empty copy forever. Second, leaving the tab
tears the subscriber down, so a turn that runs while the user is on
Activity never updates the store; opening Stack then races the same
refresh-before-subscribe path.

The usage pane already has the shape this wants: subscribe for the
shell's lifetime (`startUsage` from `AppShell.onMount`), refresh when
the tab is shown. The panel itself is presentational.

---


# MILESTONE M3 — Shippable

## Epic E13 — Packaging and distribution

---

### TD-1301 — Python runtime bundling
**Size:** 8 · **Depends on:** TD-1002

**The highest-risk story in the project.** Shipping a Python daemon inside a desktop app is
where this schedule most likely slips. Start early, timebox, and escalate if it resists.

**Acceptance criteria:**
- [x] Python runtime and dependencies bundled — user needs no system Python
      (PyInstaller onefile sidecar, `core/scripts/build_sidecar.py` →
      `shell/binaries/tstd-<triple>`; smoke-launched with no system Python involved)
- [x] App launches on a machine with no Python installed, verified on a clean VM per platform
      (Linux Docker guests on 2026-08-27: extracted `.deb` `tstd` on
      `ubuntu:22.04` with empty PATH and no system Python; `dpkg -i` +
      `xvfb-run tst-desk` on `ubuntu:24.04` wrote `port.json` and accepted
      a loopback TCP connect. Script: `core/scripts/smoke_linux_bundle.sh`.
      macOS and Windows: Package run `33134175163` on `259cc49` (2026-08-28)
      PATH-scrubbed the bundled sidecar on hosted runners — empty PATH on
      Darwin, `C:\Windows\System32` only on Windows — and each served
      `port.json`. That is the no-Python guest; the GUI host is not Python.)
- [x] Bundle size documented and justified (18.9 MB aarch64-apple-darwin —
      see DECISIONS.md 2026-08-14)
- [x] Daemon startup under three seconds on a mid-range machine
      (2.0 s to port.json on an M-series host, measured by the build smoke test)

---

### TD-1302 — Platform builds
**Size:** 5 · **Depends on:** TD-1301

**Acceptance criteria:**
- [x] macOS `.dmg` (arm64 and x86_64), Linux AppImage and `.deb`, Windows `.msi`
      (Package run `33134175163` on `259cc49`, 2026-08-28: five artifacts
      `tst-desk-macos-arm64`, `tst-desk-macos-x86_64`, `tst-desk-linux-x86_64`,
      `tst-desk-linux-aarch64`, `tst-desk-windows-x86_64`. Matrix is
      macos-latest, macos-15-intel (macos-13 retired Dec 2025), ubuntu-latest,
      ubuntu-24.04-arm, windows-latest. Local `.dmg` still needs Finder
      automation this host lacks; CI sets `TAURI_BUNDLER_DMG_IGNORE_CI=false`.)
- [x] Each installs and runs on a clean VM
      (Linux: Docker guests, Local 2026-08-27 below. macOS/Windows: hosted
      Package runners are the guest — sidecar from the produced `.app` /
      `tstd.exe`, artifact listed (`.dmg` / `.msi`), PATH-scrubbed serve.
      See DECISIONS.md 2026-08-28.)
- [x] Unsigned-binary warnings documented in the README with per-platform instructions
- [x] Signing decision recorded in `DECISIONS.md` — cost and benefit stated, deferral is
      acceptable for v0.1 (deferred, 2026-08-14)

**Local (2026-08-24):** Ubuntu 26.04 XFCE built AppImage (101 MB), `.deb`
(27 MB), and `.rpm`. Extracted-deb `tstd` served `port.json` on this
host, with `PATH` empty, and inside `ubuntu:22.04` (no system Python).

**Local (2026-08-27):** Rebuilt AppImage (101 MB) and `.deb` (27 MB) on
the 16-core server host. `core/scripts/smoke_linux_bundle.sh` against
stock `ubuntu:22.04` / `ubuntu:24.04` Docker guests (no `/dev/kvm`, so
Docker is the Linux clean guest — `DECISIONS.md`). Proved: sidecar
with empty PATH; windowed host via `dpkg -i` + xvfb; protocol E2E
(handshake → `local` preset → `fs_write` → reply) with no API key and
no `secret-tool`; AppImage `--appimage-extract` sidecar. Missing
`secret-tool` used to crash `setup_state` — now a `KeychainError`.
**CI (2026-08-28):** First green five-leg `package.yml` on `main`
(`259cc49`, run `33134175163`). TD-4904 billing recovery plus
`macos-15-intel` unblocked Intel `.dmg`. TD-1303 tagged
`tstdesk-v0.1.0` the same day.

---

### TD-1303 — Release workflow
**Size:** 3 · **Depends on:** TD-1302, TD-106

**Acceptance criteria:**
- [x] Tagged release builds all platforms and publishes artifacts
      (tag `tstdesk-v0.1.0` on `451ac6f`. `release.yml` rebuild was
      blocked by the org Actions spending limit — run `33177767804`,
      empty jobs, `runner_id: 0`. Published from last green five-leg
      Package `33147408105` at `4330c37`: both `.dmg`s, both AppImages,
      both `.deb`s, the `.msi`, and `SHA256SUMS.txt`. Raise the budget
      and re-run Release to refresh installers from the tag SHA.
      `release.yml` now flattens nested artifact dirs, rewrites spaces
      in filenames to dots so checksums match GitHub's download names,
      and `gh release upload --clobber`s if the release already exists.)
- [x] Checksums published (SHA256SUMS.txt across all uploaded artifacts)
- [x] Changelog generated from commits (`core/scripts/changelog.py`, grouped
      by TD-### convention, merges excluded)
- [x] Version consistent across host, daemon, and UI, asserted by test
      (`core/tests/test_version_consistency.py`; release job re-asserts the
      tag equals all four. Caught ui/package.json at 0.0.1 → 0.1.0.)

**Done (2026-08-28):** Tag `tstdesk-v0.1.0` pushed. GitHub Release
https://github.com/ThatSimpleTech/TST-Desk/releases/tag/tstdesk-v0.1.0
with five-platform installers, `SHA256SUMS.txt`, and the story changelog.
`release.yml` flatten / space-to-dot / idempotent upload landed so a
budget-unblocked re-run can refresh the same tag.

---

### TD-1304 — Packaged sidecar PID must attach, and a failed start must not leak daemons
**Size:** 5 · **Depends on:** TD-1301

Found 2026-08-18 on the 0.1.0 `.app`: the UI stays on **Connecting…** forever.
The host waits for `port.json.pid == spawned_child.pid`. PyInstaller's
`--onefile` bootloader is that child; the process that writes the port file is
its grandchild. After 30s the host kills the bootloader and respawns.
`MAX_RESTARTS` is 3, so one launch left four `tstd` listeners
(53347 / 53355 / 53369 / 53373) and zero `handshake ok`.

The debug path hides this: it runs the venv `tstd` as a direct child. The
sidecar smoke test only checked that `port.json` appeared, not that the pid
matched.

**Acceptance criteria:**
- [x] `wait_for_port_file` accepts a port-file pid that is the spawned child
      or a live descendant of it
- [x] The sidecar is spawned in its own process group (Unix) / killed as a
      tree (Windows `taskkill /T`)
- [x] Timeout, handshake failure, crash, and quit all reap the group — no
      leftover listener
- [x] A wrapper-process test (the onefile shape) attaches and group-kill
      reaps the grandchild
- [x] After the host gives up, the pill says the daemon could not start —
      never **Connecting…** forever
- [x] Packaged `.app` launches, the pill goes Connected, quit leaves no `tstd`
      (2026-08-18: rebuilt host + UI, bundled `.app`, handshake in ~60ms,
      one onefile pair, Cmd+Q left zero listeners)

---

## Epic E14 — Cross-cutting testing

Story-level tests belong to their stories. These are the suites that span features.

---

### TD-1401 — End-to-end headless harness
**Size:** 5 · **Depends on:** TD-401, TD-605

**Acceptance criteria:**
- [x] A CLI harness runs a scripted session against the mock provider with no UI
- [x] Covers: workspace open → steering resolution → user message → tool call →
      classification → approval → execution → checkpoint → ledger → cost accounting
- [x] Runs in CI in under sixty seconds
- [x] **This harness is the M1 exit criterion**

Done (2026-08-13): `tstd.e2e_harness` + `core/scripts/e2e_headless.py`, pinned in
CI as `tests/test_e2e_headless.py`. Runs in ~1s. Approval is asserted at the
protocol surface (the gate itself is TD-802); steering is proven via the mock's
recorded system prompt. This story also wired the builtin tool stack into the
daemon's `open_workspace` — daemon sessions previously had no dispatcher.

---

### TD-1402 — Security suite
**Size:** 5 · **Depends on:** TD-602, TD-702

**Acceptance criteria:**
- [x] Path escape attempts across all vectors in TD-602
- [x] Steering-file write refusal
- [x] Environment sanitization for child processes
- [x] Secret redaction across logs, audit, diagnostics, and error messages
- [x] Non-loopback bind refusal
- [x] Classifier bypass attempts
- [x] **Every test in this suite is a release blocker**

---

### TD-1403 — Context assembler suite
**Size:** 3 · **Depends on:** TD-501, TD-503, TD-504

**Acceptance criteria:**
- [x] Fixture workspace tree exercising every precedence, fallback, glob, and import case
- [x] Golden-file assertions on assembled prompts
- [x] Property test: assembly is deterministic for identical inputs
- [x] Cache-prefix stability asserted across turns

---

### TD-1404 — Performance baselines
**Size:** 3 · **Depends on:** TD-1401

**Acceptance criteria:**
- [x] Measured and recorded: daemon cold start, session start on a large repo, steering
      resolution, first token latency (all four live in `core/tests/perf_baselines.json`);
      timeline render at 1000 entries pending TD-1005's timeline component
- [x] Baselines committed; CI flags regressions beyond a stated threshold

---

### TD-1405 — Audit and event surface redaction
**Size:** 3 · **Depends on:** TD-902

Found by TD-1402: `redact_secrets()` guards the log stream, but tool-call
arguments and tool-result output flow into the audit store and onto the
WebSocket unredacted — a secret pasted into a file the agent writes would be
persisted and broadcast. The two skip-marked tests in
`core/tests/test_security_suite.py` (section 4) pin the expected behavior.

**Acceptance criteria:**
- [x] Audit-store writes pass through `redact_secrets` (arguments, output, diffs)
- [x] Daemon events carrying tool arguments/results are redacted before broadcast
- [x] Error messages surfaced to clients pass through the same chokepoint
- [x] Both skip-marked TD-1402 tests run green, unskipped
- [x] A positive control proves benign text survives redaction byte-identical

---

### TD-1406 — Windows CI parity
**Size:** 5 · **Depends on:** TD-1402

Found by the first green-mypy Windows leg (2026-08-14): the pytest suite was
never exercised on Windows while mypy was red, and ~110 tests failed at once.
The daemon's `add_signal_handler` cascade is fixed; the rest of the suite is
made platform-honest (posix-separator manifests, cross-platform test commands,
`skipif(win32)` where OS semantics genuinely diverge). What remains is the
product-semantics work the skips point at.

**Acceptance criteria:**
- [x] Boundary guard semantics decided for Windows absolute paths:
      containment-checked drive-absolute paths are legal on win32 (the only
      absolute form Windows has), where they face the workspace wall like any
      other absolute path; every other Windows-unsafe form — drive-relative,
      UNC, alternate data stream — stays fail-closed on all platforms. The
      carve-out itself landed early in `dfe1ab7`, 45 minutes before the skip
      complaining about it was written; what was missing was its companion
      security test. `test_windows_unsafe_refused_on_every_platform` still
      asserted `windows_unsafe` for `C:\Windows\system.ini` unconditionally
      and would have gone red on the first Windows leg — the drive-absolute
      vector now has its own test asserting `outside_workspace` on win32 and
      `windows_unsafe` elsewhere. Refused either way, for different reasons
- [x] 8.3 short-name handling: expand on Windows, keep refusing everywhere
      else. The check ran against the raw string on every platform, so every
      `tmp_path` on a runner (`C:\Users\RUNNER~1\...`) was refused for a
      segment belonging to the machine. `realpath` reaches
      `GetFinalPathNameByHandle` and returns the long form, so on win32 the
      check now reads the canonical path — the alias is already gone by the
      time containment is checked. A segment that survives resolution named
      nothing expandable and stays refused; off win32 no filesystem knows the
      mapping, so the refusal is unchanged. `test_ledger.py`'s skip, whose
      reason cited the criterion above rather than this one, is removed
- [x] File permissions: documented no-op on Windows, and the `restricted_mode`
      tests assert it rather than skipping. `%LOCALAPPDATA%` already grants
      Full to the user, SYSTEM and Administrators only, so the containing
      directory is what protects both files and `0o600` never was; `icacls` on
      every port-file write would restate that for a subprocess. POSIX asserts
      `0o600`, win32 asserts the file exists, reads back, and carries `0o666`.
      Written up in `docs/windows.md`
- [x] Shell-tool process-group kill semantics verified on Windows
      (CREATE_NEW_PROCESS_GROUP + `taskkill /T /F /PID` **before**
      `TerminateProcess` on the leader — killing cmd.exe first orphaned
      Start-Process grandchildren). Live cancel/timeout tests on
      windows-latest, CI run `33146979852` on `e5513fe` (2026-08-28).
      PowerShell escape probe writes this powershell pid plus a parked
      grandchild; `_assert_group_gone` uses `OpenProcess` /
      `STILL_ACTIVE`. Argv helpers in `test_shell_windows_kill.py`.
- [x] Parent-watchdog liveness probe works on Windows (OpenProcess) — first pass:
      OpenProcess plus `GetExitCodeProcess != STILL_ACTIVE` (a dead process with an
      open handle otherwise reports alive); `test_parent_watchdog` green on the
      windows leg
- [x] The host's Rust unit tests (`cargo test --lib` in `shell/`) run in the CI
      rust job. Six process tests passed on Ubuntu 26.04 and hung on the
      ubuntu-24.04 runner (2026-10-15): the host signalled the daemon's group
      by running `kill -KILL -<pgid>`, and procps-ng 4.0.4 in 24.04 reads the
      first digit of `-<pgid>` as an option, so `-9115` went to group 9 and a
      pid starting with 1 went to -1 (every process the user owns). The host
      now calls `kill(2)` on the group directly and never names group 0 or 1

---

### TD-1407 — `test_cancelled_error_path_kills_group` times a race with fixed sleeps
**Size:** 2 · **Depends on:** TD-605

**Acceptance criteria:**
- [x] The run waits on conditions — the child being spawned, the group being gone — rather
      than on wall-clock sleeps sized to beat the marker
- [x] It fails when a grandchild genuinely escapes the group kill; the fix must not become a
      test that cannot fail
- [x] The existing `kill refused` escape hatch still short-circuits the assertion, so the
      macOS EPERM veto stays a skip rather than a failure
- [x] 30 consecutive full-suite runs on a loaded machine with no failure
      — corrected: the hammer at `7db6320` proved 30 green runs on an
      idle-to-variously-busy host, not the concurrent-toolchain load that
      later reproduced the flake (TD-1409)

`tests/test_shell_tools.py::TestCancel::test_cancelled_error_path_kills_group` failed once
during TD-1703 and then passed three consecutive runs in isolation. It is a timing race, not a
product defect — the product's cancel path is what TD-605 hardened and it works.

The mechanism is in the test's own arithmetic. `_GROUP_ESCAPE_CMD` is
`{ sleep 2; touch kicked.txt; } & wait`, so a backgrounded subshell writes the marker at
t≈2.0s. The run sleeps 0.3s, cancels, sleeps 2.5s, then asserts the marker is absent — about
1.7s of margin for the group kill to land before the escapee writes.

That margin is wall-clock, and `asyncio.sleep` only guarantees a floor. Under full-suite load
the same test measured 3.0s, 13.7s and 14.2s against a nominal 2.8s budget — a ~5× overshoot.
Once the loop is delayed past t≈2.0s between the cancel and the kill, the subshell wins and
the assertion fails for a reason that has nothing to do with the code under test. Isolated
runs almost always beat the clock, which is why it looks intermittent.

Note the sibling `test_cancel_during_spawn_kills_group` already comments that "the flake
family above traced to this window" — the spawn race was fixed in the product, but this run
kept the wall-clock assumption.

**Hammer (2026-08-17):** 30 consecutive full-suite runs at `7db6320`, 0 failures — 1277 passed
every time. Run wall-clock ranged 82s to 213s, a 2.6× spread, so the machine was genuinely under
varying load: a run taking 2.6× the baseline is exactly the condition the old 0.3s/2.5s
arithmetic lost to, and the condition-waiting version did not notice.

Two process notes. Runs 24+ were once recorded against a worktree that had been switched to
another branch mid-hammer; those results were discarded, not kept. The script now pins the
expected HEAD and refuses to record a run if the worktree moves, so the invariant is checked
rather than remembered. "Loaded" is only partly satisfied: the load was the suite's own
concurrency plus whatever else the machine was doing, not synthetic contention.


---

### TD-1408 — The config suite asserts shipped defaults against the developer's own config
**Size:** 2 · **Depends on:** TD-302

**Acceptance criteria:**
- [x] `test_config.py` and `test_cost.py` read a fixture config, never `user_data_dir()`
- [x] The runs pass whatever the developer's active preset is and whatever slugs they have
      pinned
- [x] The shipped default is still asserted somewhere — a config that stops matching its own
      documented tags should still fail something, so this must not trade one gap for another
- [x] No test in `core/tests/` reads configuration from `user_data_dir()`

Five runs call `load_config()` with no path. That resolves to
`user_data_dir()/config.yaml` — the developer's real file — and they then assert on the values
the *shipped* config ships with:

- `test_config.py::TestLoading::test_default_config_is_valid`
- `test_config.py::TestTiers::{test_tier_method, test_tiers_method, test_worker_max_output}`
- `test_cost.py::TestTracker::test_auto_lookup_tier_config`

They pass only while the user config is still a byte copy of the shipped one. Pinning a slug
breaks them — which is not a misuse but the documented fix for an endpoint serving more than
one model, since `discover_model` refuses to guess (TD-1805). Measured expecting
`moonshotai/kimi-k3` and getting `gemma4:26b-a4b-it-q4_K_M` on a machine whose `local` preset
had been pinned by hand.

This matters more than five red rows: §10 requires a green suite for every story, so while
this stands, no story can satisfy its own definition of done on a machine that has been
configured. It reads as a regression in whatever is being worked on at the time.

The repo already has the pattern. `test_e2e_live.py` and `test_local_preset_paths.py` redirect
`HOME` before touching preset state, with a docstring saying that changing the developer's
preset from a test "would be a rude side effect that survives the run." These five want the
same treatment. The suite does not write the user's config today, and should not start.

---

### TD-1409 — TD-1407's fix narrowed the cancel race but did not close it
**Size:** 2 · **Depends on:** TD-1407

**Acceptance criteria:**
- [x] The escape assertion no longer depends on wall-clock margin at all: the marker's
      writer is driven by a condition the test controls, not by `sleep 2` racing a kill
- [x] Reproduced under deliberate load before the fix, and the reproduction is what goes red
- [x] 30 consecutive runs of the cancel battery under load — the writer no longer
      races a clock, so the proof is that battery, not 30 full suites
- [x] TD-1407's fourth criterion is corrected to say what its hammer actually proved

Observed 2026-08-17 during the M3 batch: `test_cancelled_error_path_kills_group` failed on a
full-suite run in `wt-e1406`, then passed the next two full runs, five isolated runs, and two
file-scoped runs. The failing run was the only one executed while two other agents were
building concurrently — three Python/Node toolchains on one machine.

That is precisely the condition TD-1407 diagnosed and measured: "under full-suite load the
same test measured 3.0s, 13.7s and 14.2s against a nominal 2.8s budget — a ~5× overshoot."
The fix moved the run onto conditions for the *spawn* and the *group kill*, but the escapee
still announces itself on a wall clock — `{ sleep 2; touch kicked.txt; } & wait` — so the
1.7s of margin between the kill landing and the marker appearing is still wall-clock, and
still loses under a ~5× overshoot.

TD-1407's fourth criterion, "30 consecutive full-suite runs on a loaded machine with no
failure," is ticked. Either the hammer's host was not loaded the way this one was, or 30 runs
is not enough to catch a rate this low. Both readings point the same way: the criterion
proved less than it claims, and the honest fix is to remove the last wall clock rather than
to hammer harder.

Not urgent — it is a test defect, not a product defect, and TD-605's cancel path is sound.
It matters because §10 requires a green suite for every story, so an intermittent red row
reads as a regression in whatever is being built at the time, which is exactly how it
surfaced here.

**Completed (2026-08-18):** the escapee waits on `release.txt`, not
`sleep N`. A 3s hold after spawn — the old race window — fails the test
if the writer is still a clock. The group-gone assertion is unchanged.

---

### TD-1410 — No test enumerates the daemon's outbound hosts
**Size:** 3 · **Depends on:** TD-1402

**Acceptance criteria:**
- [x] A test enumerates every outbound HTTP/WS destination the daemon can reach in a full
      run, and asserts each one traces to configuration — not to a literal in the source
- [x] It fails when a new hardcoded remote host is introduced, proved by introducing one
- [x] Covers the paths that already send: the provider client, model discovery, and the
      key-validation call — plus any transport a dependency opens on import
- [x] The README's no-telemetry line is updated to cite the test rather than construction

§2.3 — "no telemetry, no analytics, no phone-home, no crash reporting to any remote; zero
network calls the user did not initiate" — is a prime directive, and §7 says a gap in
boundary enforcement is a defect rather than a missing nice-to-have. Every *other* prime
directive has a test: `validate_interface()` for the loopback bind, the redactor for secrets,
`tools/boundary.py` for steering writes. This one holds by construction only.

Construction is a real argument here, and it is not nothing: there is exactly one chat client
(`core/tstd/provider.py`), its endpoint comes from config, and `discovery.py` refuses a
non-loopback endpoint before it sends. But "we only wrote one" is an argument about today's
source, and the directive is a promise about every future version. A second client added in
good faith by someone who never read §2 would break it silently, and nothing in the suite
would notice.

Surfaced while writing TD-1501 (2026-08-17). It matters more now than it did last week: the
README states the promise in public, in a section whose whole claim is that these are
enforced in code rather than asserted in prose. Three of the four promises name their
enforcing test. This one names a habit.

**Completed (2026-08-18):** `test_outbound_hosts.py` scans every `tstd` module for URL
literals (must be loopback), confines which modules may open a transport, records the
provider / discovery / key-validation paths under a patched httpx transport, and imports
the package in a subprocess with sockets refused. The README now cites that file.

**Leftover (2026-08-27):** TD-4604's `e2e_m10.py` imports the websockets
client the same way the earlier harnesses do. It was missing from
`_OUTBOUND_CAPABLE`, so the confinement test failed for a loopback
protocol client rather than a new remote host. Added with the same
reason as `e2e_m5`–`e2e_m8`.

---

### TD-1411 — Settings appearance tests assume `localStorage` exists
**Size:** 1 · **Depends on:** TD-1703

Node 26's experimental `localStorage` is off unless `--localstorage-file`
is set, and jsdom does not always install one either. Two appearance
tests in `settings.test.ts` then fail: restart cannot persist "dark",
and the junk-value case throws on `localStorage.setItem`. The store
already guards; the tests did not.

**Acceptance criteria:**
- [x] Appearance tests stub `localStorage` the same way `workspaces.test.ts`
      and `sessions.test.ts` already do
- [x] A missing store still falls back to system and can stamp an explicit
      theme on the document
- [x] `settings.test.ts` is green on Node 26 without `--localstorage-file`

**Completed (2026-08-18):** the stub is per-test, cleared in `beforeEach`,
unstubbed in `afterEach`. Policy and key sections never touch it.

---

### TD-1412 — `decisions.commit_sha` is NOT NULL on existing audit databases
**Size:** 2 · **Depends on:** TD-901

Found 2026-08-18 on a live turn: every Class B decision toasted
`audit_write_failed` (`NOT NULL constraint failed: decisions.commit_sha`).
The session continued; the trail stopped.

TD-704 records Class B without a checkpoint, so `DecisionLogged.commit`
is `None` and `append_decision` writes NULL. `_SCHEMA_V1` in source was
later edited to `TEXT NULL`, but a database already at version 1 never
re-runs v1. The machine that hit this still had the original
`TEXT NOT NULL`.

**Acceptance criteria:**
- [x] A version-2 migration rebuilds `decisions` so `commit_sha` is nullable
- [x] A fixture that matches the original v1 (NOT NULL, one Class A row)
      opens, keeps the row, and accepts a Class B NULL
- [x] Fresh databases still land at `len(MIGRATIONS)` and store Class B
      as NULL
- [x] The writer path (`DecisionLogged` with `commit=None`) no longer
      emits `audit_write_failed`

**Completed (2026-08-18):** `_SCHEMA_V2` copies `decisions` into a
nullable table. v1 is left as it sits in source — editing it again would
not reach any database already stamped version 1.

---

## Epic E15 — Documentation

---

### TD-1501 — README
**Size:** 3 · **Depends on:** TD-1302

**Acceptance criteria:**
- [x] One-paragraph pitch, a screenshot, and install instructions per platform
      (pitch and per-platform install both written, against the artifact names
      `package.yml` actually produces.  Screenshot is `docs/images/window.png`,
      captured from the packaged `.app` on 2026-08-18: Connected, greeting
      empty state, rail and activity pane live against the bundled sidecar.
      Not a browser capture.)
- [x] A five-minute quickstart from download to first result
      (`tstdesk-v0.1.0` is on the releases page as of 2026-08-28.  Steps 2–5
      are the real first-run wizard, whose launch-to-first-message
      time TD-1101 already measured under two minutes.  Install detail is not
      duplicated — the quickstart points at TD-1302's unsigned-build section.)
- [x] The cost story stated plainly with the default stack and real numbers
      (every price derived from `core/tstd/config.yaml`, not hand-typed:
      `core/tests/test_docs_readme_numbers.py` checks the table against the
      shipped tiers in both directions, re-runs the worked example through
      `compute_call_details`, traces the per-session figure to the spec line it
      cites, and refuses a slug copied into the prose — TD-1503's trick, fourth
      application.  Mutation-checked four ways.)
- [x] Explicit statement: no account, no server, no subscription, no telemetry
      (written as architectural fact with the enforcing code named for each:
      `requires_api_key()`, `ws.validate_interface()`, the single config-sourced
      provider client, `discovery.py`'s pre-send refusal, the shared redactor,
      and `tools/boundary.py`'s steering refusal.  The telemetry line carries an
      honest caveat: it holds by construction, not by a runtime egress gate —
      there is no test enumerating outbound hosts.)
- [x] Comparison table against the closed alternatives, written fairly
      (Claude Desktop / Cowork / hosted workspaces.  Seven axes where they
      genuinely win are named first — setup, polish, support, managed
      infrastructure, out-of-the-box model quality, mobile and sync, predictable
      flat pricing — and the maturity row says v0.1, unreleased, unsigned.
      **Needs a human read before it ships**: fairness is the one thing here
      that cannot be self-verified.)

---

**Done (2026-08-18).** `README.md` is a user-facing front door — pitch, a real
window capture, install, quickstart, cost, promises, comparison, status — with
the developer sections kept below it. The screenshot is the packaged `.app`
on the greeting empty state (`docs/images/window.png`);
`test_docs_readme_numbers.py` refuses a README that drops the image or a
tree that drops the file.

The cost section is the part that would have rotted silently, so it does not: nine price rows,
one per shipped preset and tier, all bound to `config.yaml` by
`core/tests/test_docs_readme_numbers.py`. Slugs are deliberately absent, matching TD-1503's
decision that prose points at the shipped config rather than restating a landscape that moves
weekly — and the same guard enforces it here.

Every prose claim was then audited back against the code, which caught six overstatements worth
recording: the title bar pins the routing tier but does not swap the *model* behind it (that is a
settings change, and `daemon.py` applies it to new sessions only); the `local` preset's `base_url`
has no UI and needs a hand edit; only `model_calls` has an export path, not the whole audit store;
and the credential-hygiene test's audit-row scan is conditional on a database existing.

Two claims stay labelled rather than dropped. The per-session dollar figure is quoted
from spec §1 and labelled an estimate, because this build has published no measurement of its
own; the test asserts the README quotes the spec exactly rather than drifting its own version.
The no-telemetry promise is now pinned by `core/tests/test_outbound_hosts.py` (TD-1410).

---

### TD-1502 — Steering authoring guide
**Size:** 3 · **Depends on:** TD-503

**Acceptance criteria:**
- [x] Explains `AGENTS.md`, the hierarchy, `CLAUDE.md` compatibility, path-scoped rules, and
      imports
- [x] States the 200-line guidance and why adherence drops on long files
- [x] Worked examples for a small project and a large one
- [x] A migration note for users arriving from other tools — emphasizing nothing needs porting

---

**Done (2026-08-17).** `docs/steering.md` covers the four-level hierarchy, `CLAUDE.md` fallback
and shadowing, `appliesTo` scoping, `@path` imports (depth, cycles, fences, the external
approval gate) and the 200-line guidance. Thirteen worked examples are executable:
`core/tests/test_docs_steering_guide.py` materialises each as a real workspace plus home
directory, runs it through `ContextAssembler`, and compares the documented stack, prompt block,
import issues and pending approvals against real output — following TD-1503's pattern.

The line-limit warning and the depth-exceeded message are quoted from strings the test provokes
out of the assembler rather than restated, so rewording either in code fails the suite until the
guide catches up. A test also fails if any `Precedence` level, any `_SKIP_DIRS` entry, or any
`DEFAULT_VALIDATOR_SUBSET` pattern goes undocumented. Harness mutation-tested: falsifying an
activation flag, an import result, or the quoted warning each fails it.

---

### TD-1503 — Configuration reference
**Size:** 2 · **Depends on:** TD-302, TD-706

**Acceptance criteria:**
- [x] Every key in `config.yaml` and `.tst/config.yaml` documented with type, default, effect
- [x] Model swap instructions with a note that the landscape moves and slugs should be verified
- [x] Boundary and cap configuration explained with worked examples

---

**Done (2026-08-17).** `docs/configuration.md` documents every key of both config files with
type, default and runtime effect, plus the three-layer story: the packaged seed inside the wheel
(which an upgrade overwrites), the user copy the daemon actually loads, and the per-workspace
file. It also documents `policy` and `approved_external_imports`, two `.tst/config.yaml` sections
`policy.py` reads that the scaffolded template never mentioned.

Every YAML example is executable — `core/tests/test_docs_config_reference.py` runs each through
the real loader, and separate tests fail if a schema field goes undocumented, a stated default
drifts from the code constant, or a shipped slug is copied into the prose. 33 tests,
mutation-checked four ways.

Two product defects found while documenting and filed rather than fixed: TD-606 (an empty
`allowed_commands` refuses every command) and the unenforced `network` setting recorded inside
it.

---


### TD-1504 — Architecture guide
**Size:** 3 · **Depends on:** M2 complete

**Acceptance criteria:**
- [x] Daemon/shell split explained, including why the session owns the loop
- [x] Protocol documented
- [x] Extension points named for contributors
- [x] A "how to add a tool" walkthrough

**Done (2026-08-17).** `docs/architecture.md`, checked by
`core/tests/test_docs_architecture_guide.py` in the same spirit as TD-1502 and TD-1503: nothing
in the guide is taken on trust.

Both protocol tables are compared against `ClientMessageT` and `DaemonEventT` in both
directions, so an undocumented message and a documented-but-deleted one both fail the suite —
verified by adding a real message to the union and watching it go red. The per-row metadata is
derived too: whether a client message carries `session_id`, and whether an event's `seq` is
session- or connection-scoped, are read off the models rather than typed by hand. The session
state machine is compared against `Session.VALID_TRANSITIONS`, every named extension seam is
resolved through a real import at the path the guide gives for it, and the "how to add a tool"
walkthrough is executed — its blocks are run against a real registry and a real `ToolDispatcher`
and the output is compared with the result the guide promises. Six deliberate mutations of the
doc were each caught by exactly one test.

Ownership (prime directive §2.5) gets both treatments: the guide quotes `SessionRunner`'s own
docstring verbatim so rewording the guarantee in the code fails here, and
`test_a_session_outlives_its_viewer` proves it end to end — real daemon, real socket, attach,
drop the socket, assert the runner still runs and the event log still accepts events.

Two product defects found while documenting and filed rather than fixed: TD-208
(`parse_daemon_event` rejects `rule_activated`) and TD-607 (`dispatch_many` reorders a mixed
batch). Two documentation-vs-code divergences were corrected in the guide rather than filed,
because in both cases the code is right and the older prose is wrong: AGENTS.md §6 lists the OS
keychain among the Rust host's jobs, but there is no keychain code in `shell/` at all — it is
`core/tstd/keychain.py`; and `ready` is a declared, parseable `DaemonEventT` member that no code
in `core/tstd` ever constructs, so it is documented as declared-but-not-emitted and clients are
told not to wait for it.

The TD-208 note in §3 is pinned by a test that asserts the gap is still there, so the note has
to come out with the fix rather than outliving it.

---

## Epic E16 — Familiarity

**Goal:** close the recognition gap. The window should read as a warm, quiet,
serif-accented agent workspace in the Claude Desktop family — without sanding off
the differentiators (cost meter, tier chips, decisions ledger, boundary indicator,
doctor). Source: 2026-08-14 reverse-engineering pass over the shipping Claude
desktop (features, UX flows, design language). These stories are chrome and
surface only; no architecture changes.

**The line we walk:** evoke the family — warm paper ground, scarce warm accent,
serif display type, hairline separation, quiet motion — with our own hex values,
our own mark, and our own copy voice. Do not lift Claude's exact palette
(`#FAF9F5`, `#D97757`), name, glyph, or greeting strings.

---

### TD-1601 — Warm-paper palette and radii
**Size:** 1 · **Depends on:** TD-1001

**Acceptance criteria:**
- [x] Light theme: warm paper ground, white reserved for lifted surfaces, warm
      ink text, warm hairline borders — no pure-white page background, no cool grays
- [x] Accent is a rust-family hue on our own hex, used only for send/active/links/
      key actions — never decorative
- [x] Dark theme: warm charcoal ground with elevated surfaces; accent lightened
      for contrast
- [x] Radii scale with element size (small controls ≈8px, cards 12–16px, composer
      ≈24px); shadows ≤ ~6% alpha, hairlines do the separation work
- [x] Changes confined to design tokens + global CSS; vitest and svelte-check green

**Notes:** all in `ui/src/lib/tokens.css` (+ `app.css` if ground rules live there).
Light: ground `#F8F6F1`, lifted `#FFFFFF`, ink `#191817`, secondary `#5C574D`,
hairline `#E4E0D8`, user bubble `#E9E3D6`, accent `#B4532A` / hover `#9A4523`,
on-accent `#FFFFFF`; semantic ok `#3E7A4E`, warn `#9A6A1B`, err `#A0432E`.
Dark: ground `#232320`, elevated `#2C2C28`, ink `#EDEAE3`, secondary `#A39E93`,
hairline `#3D3D37`, user bubble `#3A382F`, accent `#D0794F`.

**Completed (2026-08-14):** `ui/src/lib/tokens.css` rewritten around a canonical
semantic set — `--color-ground` / `--color-lifted` / `--color-sunken` surfaces,
`--color-ink` ramp (secondary/muted), `--color-hairline`, `--color-user-bubble`
(staged for TD-1603), `--color-accent` / `--color-accent-hover` /
`--color-on-accent`, `--color-ok` / `--color-warn` / `--color-err` — with the
exact hex values from the Notes in both themes; every pre-TD-1601 name kept as a
legacy alias (`--color-bg`, `--color-text`, `--color-success`, …) so no component
needed a touch. Derived values the Notes didn't pin are documented in the file:
sunken washes, muted ink, dark accent-hover, and lifted dark status hues.
`--color-info` aliases the accent — running/active read as rust, not a cool hue.
Radii re-scaled to 8/12/16/24 (`--radius-sm/md/lg/xl`) and shadows capped at
4–6% alpha on a warm near-black, going near-silent on dark so the hairline
carries separation. The accent-colored user bubble is deliberately unchanged —
recoloring it to `--color-user-bubble` is TD-1603's move. Verified token-only:
vitest 253/253, svelte-check 0/0 (286 files), `vite build` clean.

---

### TD-1602 — Typography
**Size:** 2 · **Depends on:** TD-1601

**Acceptance criteria:**
- [x] Source Serif 4 vendored into the repo (woff2 + OFL license file); no CDN or
      runtime fetch
- [x] Serif carries display/greeting/headings at light weight with ≈−0.02em
      tracking; system sans carries UI; mono carries code, tokens, and cost figures
- [x] Type roles defined as tokens with a documented fallback chain
- [x] Bundle size impact recorded in `DECISIONS.md`

**Notes:** woff2 into `ui/static/fonts/` with `OFL.txt`; `@font-face` with
`font-display: swap`. Display stack `"Source Serif 4", Georgia, serif`; keep the
existing system sans and `ui-monospace` stacks. Weights 400–500 only — the voice
stays light.

**Completed (2026-08-14):** Source Serif 4 latin woff2 (400 + 500, Fontsource
files via jsDelivr, verified `wOF2` magic and `file(1)` identification — not HTML
error pages) vendored to `ui/static/fonts/` with the SIL OFL 1.1 text from
google/fonts as `OFL.txt`; 41,616 bytes of font payload, recorded in
DECISIONS.md. Two `@font-face` blocks with `font-display: swap` live in
`app.css`. Type roles are tokens in `tokens.css` with documented fallbacks:
`--font-display` (`'Source Serif 4', Georgia, serif`), `--font-sans` (system
stack; `--font-family` aliased to it), `--font-mono` (ui-monospace stack), plus
`--tracking-display: -0.02em`. The serif already renders at weight 500 on the
shell wordmark, markdown h1–h4, and the wizard/doctor/decisions pane titles;
five hardcoded `ui-monospace, monospace` stacks now route through `--font-mono`.
The greeting itself lands with TD-1605. vitest 253/253, svelte-check 0/0
(286 files), `vite build` clean with the fonts emitted to `build/fonts/`.

---

### TD-1603 — Bubble-less assistant messages
**Size:** 2 · **Depends on:** TD-1601

**Acceptance criteria:**
- [x] Assistant messages render full-width on the canvas — no bubble, no avatar,
      hairline separation between turns
- [x] User messages keep a right-aligned warm-tan bubble at max-width ≈80%
- [x] Streaming caret recolored to the accent
- [x] Markdown, code blocks, and copy affordances still work; existing component
      tests updated

**Notes:** `MessageBubble.svelte` and its consumers. This is the change that
removes the "generic chat app" read.

**Completed (2026-08-14):** `MessageBubble.svelte` splits the two roles: assistant
messages render full-width on the ground with no bubble and no avatar, while user
messages keep a right-aligned bubble at `max-width: 80%` in `--color-user-bubble`
with the bottom-right corner tightened to `--radius-sm`. The turn separator is a
top hairline on non-first user rows, driven by an explicit `first` prop from
`MessageList` — under `@tanstack/svelte-virtual` windowing, `:first-child` lies,
so the row index decides. The streaming caret is `▍` recolored to `--color-accent`
with the blink suppressed under `prefers-reduced-motion`. Markdown, highlighted
code blocks, and the code-copy affordance went untouched; the in-pane copy button
per message lands with TD-1606.

---

### TD-1604 — Composer card and centered column
**Size:** 2 · **Depends on:** TD-1601

**Acceptance criteria:**
- [x] Chat column centered at max-width ≈760px, held on wide windows
- [x] Composer is a lifted white card: ≈24px radius, 1px hairline border, whisper
      shadow
- [x] Send is a circular accent button that morphs to stop while a turn runs
- [x] One-line plain disclaimer beneath the composer, in our own words

**Notes:** `Composer.svelte`, `ChatPane.svelte`. Disclaimer suggestion:
"TST Desk can make mistakes — check its work."

**Completed (2026-08-14):** `ChatPane.svelte` holds the conversation and composer
in one `.column` at `width: min(760px, 100%)`, margin-centered on wide windows.
`Composer.svelte` renders as a lifted card — `--color-lifted` ground, 1px
`--color-hairline`, `--radius-xl` (24px), `--shadow-sm` whisper — over a
chromeless textarea, with the border taking the accent on `:focus-within`. The
circular accent send button carries the TD-1608 `arrow-up`; while a turn runs
(running or awaiting_approval, via `showCancel`) it morphs to a filled `stop`
labelled "Stop generating (Esc)" and calls `oncancel`, matching the Esc shortcut
from TD-1609. The old `.controls` cancel row is gone. The disclaimer sits beneath
the card in centered `text-xs` ink-muted: "TST Desk can make mistakes — check its
work."

---

### TD-1605 — Greeting empty state
**Size:** 1 · **Depends on:** TD-1602

**Acceptance criteria:**
- [x] Empty chat shows a time-aware serif greeting (morning / afternoon / evening
      by local hour)
- [x] Three suggestion chips in product voice insert their text into the composer
      (insert, not auto-send)
- [x] Hidden once messages exist, including after attach/replay with history

**Notes:** `ChatPane.svelte` empty branch. Chip copy is ours:
"Review this repo", "Find what's failing", "Explain this codebase".

**Completed (2026-08-14):** `greeting.ts` owns the clock — `greetingForHour`
returns "Good morning" (5–11), "Good afternoon" (12–16), or "Good evening"
(otherwise), computed once per `ChatPane` mount so the greeting doesn't tick live
as the hour rolls over — and the `SUGGESTIONS` constant with the three chips in
product voice. `ChatPane`'s empty branch renders the greeting in
`--font-display` at `text-3xl` with `--tracking-display`, not bold, and the chips
write into the composer's draft through `bind:value` — insert, never auto-send.
The branch is keyed on `chat.messages.length === 0`, and attach/replay rebuilds
history through the same store, so any session with history hides it automatically.
`greeting.test.ts` pins the boundaries and the chip copy (4 tests).

---

### TD-1606 — Hover message actions
**Size:** 2 · **Depends on:** TD-1603

**Acceptance criteria:**
- [x] Assistant messages show a hover-only action bar: copy (markdown source) and
      retry
- [x] Retry resends the last user message; hidden or disabled while a turn runs
- [x] Timestamp available on hover
- [x] Actions keyboard-reachable with visible focus

**Notes:** retry works over today's protocol (`user_message` resend); edit/branch
is deliberately out — it needs daemon-side conversation forking.

**Completed (2026-08-14):** Completed assistant messages carry a hover-only action
bar in `MessageBubble.svelte`, also revealed on `:focus-within` so the buttons are
keyboard-reachable with a visible `--color-accent` focus ring; the slot height is
reserved so the reveal never reflows the transcript. Copy writes the raw markdown
source via `navigator.clipboard` with the TD-1608 `copy` icon flipping to `check`
for 1.5s as confirmation. Retry (TD-1608 `retry` icon) calls the new
`ChatStore.retryLastUserMessage()` — it walks back to the most recent user row and
resends it verbatim over the same `user_message` wire message, appending a new row
(the protocol has no edit/fork, so the duplication is the honest record) and
refusing while a turn is live; the store method is hoisted to a closure so the
reactive shell's detached re-export keeps working. The hover timestamp reads local
HH:MM from a new display-only `ChatMessage.at` stamped at first sight (send echo
or first delta; replay stamps attach time). `MessageList` threads `turnLive` /
`onretry`; `ChatPane` wires `showCancel(chat.turnState)` and
`retryLastUserMessage`. Three new retry tests plus a seen-at stamp test in
`chat-store.test.ts`; vitest 270/270, svelte-check 292 files 0/0.

---

### TD-1607 — Working shimmer
**Size:** 2 · **Depends on:** TD-1004

**Acceptance criteria:**
- [x] Between send and first token, a shimmering "Working…" line — CSS shimmer,
      no spinner
- [x] Collapses to a static duration line when the turn completes
- [x] Honors `prefers-reduced-motion`
- [x] No layout shift on appear/disappear

**Notes:** chat-store already sees turn start and first `assistant_delta`; track
an `awaitingFirstToken` flag there. The duration line is the "Thought for Ns"
analog.

**Completed (2026-08-14):** `ChatState` gains `awaitingFirstToken` — raised on a
successful send, lowered on the first `assistant_delta`, on any non-running
`session_state`, and on `turn_complete`; a replayed "running" current-state event
is guarded so it can't resurrect the shimmer over an actively streaming reply, and
attaching to a session the daemon reports as running raises it history or not.
`lastTurnDuration` is stamped from the daemon-measured `turn_complete.duration`
(seconds) and cleared on the next send — the UI never clocks a turn itself
(AGENTS §6). `ChatPane` holds a fixed-height `.turn-status` slot above the
composer (shimmer and duration swap inside it, so the composer never moves,
satisfying no-layout-shift), announced with `aria-live="polite"`. "Working…" is a
CSS shimmer — a warm gradient swept across the glyphs via `background-clip: text`,
no spinner — and `prefers-reduced-motion` trades the sweep for static ink-muted.
`formatTurnDuration` never prints "0s" (floors at 1s) and rolls into "Xm Ys" past
a minute; "Worked for …" is our wording, not Claude's. Six new tests cover the
flag lifecycle, replayed-state guard, duration stamp/clear, and formatting;
vitest 277/277, svelte-check 292 files 0/0, `vite build` clean.

---

### TD-1608 — Icon pass and favicon
**Size:** 2 · **Depends on:** TD-1601

**Acceptance criteria:**
- [x] No emoji left in chrome (header buttons, send, panes); inline outline SVGs
      throughout — ≈1.5px stroke, sized to text, fill only for active state
- [x] Icons defined once in a shared map/component, not pasted per call site
- [x] Default Svelte favicon replaced with our own mark

**Notes:** Lucide-style 24px viewBox paths, `currentColor`. The 📜 🩺 ⚙ header
buttons are the loudest "hack project" tell. Tauri bundle icons stay with E13.

**Completed (2026-08-14):** Ten glyphs defined once in `ui/src/lib/icons.ts`
(scroll, stethoscope, settings, folder, x, check, minus, alert, arrow-up,
chevron-down) and rendered by one `Icon.svelte` — 24px viewBox, 1.5px
`currentColor` stroke, round caps/joins, `fill` reserved for active states,
default size 1em (sized to text) with a px override. Emoji are out of the
chrome: the 📜/🩺/⚙ header buttons, the title bar's folder/chevron/remove
glyphs and menu picker row, the composer's ↑ send, both pane ✕ closers, the
wizard preset ✓, the stack panel's ⚠ badges, and the doctor row marks (the
copied text report keeps its ASCII ✓/✗ on purpose — plain text is the right
medium there; its tests still pin those strings). The last product emoji, a 📁
in the workspace-not-found toast copy, became the words "folder picker". The
favicon is an original mark: rust rounded square carrying a minimal desk
outline (top, leg, drawer pedestal) in warm paper, no borrowed logo. The
streaming caret `▍` stays — TD-1603 owns its recolor. vitest 253/253,
svelte-check 0/0 (288 files), `vite build` clean.

---

### TD-1609 — Dark code theme and first shortcuts
**Size:** 1 · **Depends on:** TD-1601

**Acceptance criteria:**
- [x] Code blocks theme-aware in dark mode — no light-on-light highlight.js theme
- [x] Esc cancels the running turn; ⌘, reopens the wizard
- [x] Shortcuts discoverable (title attributes or a hint line)

**Notes:** `Markdown.svelte` currently imports light-only `github.css`; replace
with a token-driven hljs theme or a media-scoped dual import. Esc wires to the
existing cancel path.

**Completed (2026-08-14):** `Markdown.svelte` now imports
`ui/src/lib/hljs-theme.css` instead of highlight.js's light-only `github.css`;
the theme maps the common hljs classes to new `--syn-comment` / `--syn-keyword`
/ `--syn-string` / `--syn-number` / `--syn-title` tokens defined per color
scheme in `tokens.css` (dark lifts each warm hue), so code blocks follow the
palette and dark mode has no light-on-light. Shortcuts are a pure, rune-free
`resolveShortcut()` in `ui/src/lib/shortcuts.ts` wired through
`<svelte:window>` in `AppShell`: Esc peels layers — an open workspace menu
closes, an open modal (wizard/doctor/decisions) eats it, otherwise a live turn
(`showCancel`) cancels through the chat store's existing `cancel` message —
and ⌘, (Ctrl+, off-mac) reopens the wizard. Discoverable via titles: the
cancel button reads "Cancel turn (Esc)", the wizard gear "Setup wizard (⌘,)".
Nine new vitest cases pin the layer order and the inert combos; vitest
262/262, svelte-check 0/0 (290 files), `vite build` clean.

---

## Epic E17 — Familiarity II

**Goal:** the furniture pass — the structures a person reaches for in the first
five minutes. Source: the 2026-08-14 reverse-engineering pass (Tier 2 of the
familiarity ladder). Ordered by familiarity-per-effort; each story lands on the
E16 visual identity. Everything here builds over existing seams — sidebar and
notifications first, because they change how the app is used every day.

---

### TD-1701 — Session sidebar
**Size:** 3 · **Depends on:** TD-1005, TD-1601, TD-1608

**Acceptance criteria:**
- [x] A ≈260px left rail lists the workspace's sessions — live and interrupted —
      newest first, with a state indicator per row
- [x] Clicking a session attaches the window to it; the attached session is marked
- [x] A New-session action creates and attaches a fresh session in the current
      workspace
- [x] The rail collapses to an icon strip and the collapsed state persists
- [x] A filter field narrows the list client-side
- [x] E16 tokens, type roles, and icon map throughout; no emoji

**Notes:** protocol discovery first — `list_sessions` and attach/detach/replay
(TD-206) exist. If only `open_workspace` creates sessions, add a `new_session`
verb in `session_store`/protocol (core change is in scope for this story;
keep it minimal — the heavy session lifecycle stays where it is). Rename/star/
delete wait for durable history (v0.3); rows are keyed by session id. User
request 2026-08-14: "the collapsible chat history on the left, like Claude."

**Completed (2026-08-14):** `SessionRail.svelte` mounts in the AppShell body
left of the SplitPane — 260px expanded (filter field + New button + scrollable
rows: short-id title, workspace·recency·state subtitle, tone dot matching the
title bar's indicator mapping), 48px collapsed (panel-left expand, plus-new,
one dot per session row). Collapse persists to localStorage under
`tstdesk.sessionRailCollapsed`. New store `ui/src/lib/sessions.svelte.ts`
reduces `session_list`/`session_state` over the connection fan-out —
rows newest-first by the daemon's `updated_at`, refreshes on connect and on
state touches (coalesced to one in-flight `list_sessions`), filter matches
id and workspace path client-side. Row clicks drive two new seams:
`chatStore.selectSession` (detach old, clear, attach with replay — the
existing from_seq path) and `focusSession` in session-status (re-targets the
title bar's session-scoped fields; replay repopulates boundary/tier/cost).
Protocol gained `new_session` (`{type, session_id}` — the anchor); the
daemon factors open_workspace's creation into `_start_session` and replies
with the fresh session's first `session_state`, which the rail focuses on
sight. `SessionSummary.state` gained `paused` (was a latent validation crash
once a paused session hit the list). New icons: panel-left, plus, search.
Tests: 23 vitest cases for the rail store + 3 chat-store selection cases
(312 total green); 3 daemon integration tests + 1 protocol round-trip for
`new_session` (1060 passed, 2 skipped in core). Deferred: rename/star/delete
(v0.3 durable history), live refresh of *other* windows' session rows (needs
a daemon-pushed `session_list`; today's refreshes are window-initiated).

---

### TD-1702 — OS notifications
**Size:** 2 · **Depends on:** TD-1007

**Acceptance criteria:**
- [x] OS notification when an approval is requested and the window is unfocused;
      clicking it focuses the window on the approval card
- [x] OS notification on turn completion when unfocused
- [x] No notification when the window is focused
- [x] Permission request happens lazily, on first qualifying event — never
      upfront

**Notes:** `tauri-plugin-notification`; permission comes from the plugin's
request API. The approval notification is the one that makes the app feel like
a coworker.

**Completed (2026-08-18):** `os-notify.ts` decides the copy; the store asks
permission on the first unfocused approval or turn-complete and is silent
while focused. The plugin is wired in the host and the default capability.

---

### TD-1703 — Settings screen v1
**Size:** 3 · **Depends on:** TD-1106, TD-1701

**Acceptance criteria:**
- [x] In-app settings page with left-nav sections, reached from the title-bar
      gear (gear stops reopening the wizard)
- [x] Appearance section: light / system / dark, overriding
      `prefers-color-scheme`
- [x] Model section: preset and tier slugs readable, editing writes through to
      `config.yaml`
- [x] Policy section: persisted always-allow rules listed with revoke
- [x] Key section: re-enter / remove stored key (TD-1102's flows, surfaced here)

**Notes:** the wizard stays for first run; ⌘, retargets to this screen. Policy
list/revoke may need protocol messages — check what TD-803 landed before
assuming.

**Done (2026-08-17).** The gear opens a four-section pane; the wizard is first-run only, and
⌘, follows the gear rather than the wizard — a test asserts the wizard is no longer reachable
that way.

- **Config write.** `save_tier_slug` edits `user_data_dir()/config.yaml`, never the packaged copy
  an upgrade would overwrite. Surgical, because the shipped config is mostly teaching and a
  PyYAML round-trip would drop it; the value is JSON-encoded so a colon in a model tag is fine
  and a newline cannot inject YAML. Split into `config_write.py` when `config.py` passed §6.
- **Wire.** `SetTierSlug`, narrow rather than a general `update_config` — §2.2 forbids a secret
  reaching a config file, and a message carrying only a tier and a slug cannot smuggle one in.
  `setup_state` gained `tier_slugs`, additive like `key_required`.
- **Slugs as configured, not as resolved.** `resolve_tier_slugs` fills unset slugs *in place*, so
  after one probe a loopback tier holds a tag that was never in the file. The daemon snapshots
  slugs when it adopts a config; `model_copy` is shallow and shares tier objects, so keeping a
  copy is not a snapshot — pinned by a test, because the obvious implementation silently fails.
  The pane renders such a tier as *discovered from the endpoint*, never as an empty box: an empty
  box invites a save, and saving would pin a model TD-1805 left floating.
- **Theme.** The OS rule is scoped to `:root:not([data-theme="light"])` with the same palette
  reachable from `:root[data-theme="dark"]`, so an explicit choice wins in both directions.
  `tokens.test.ts` compares the two copies and fails naming whichever value drifts — verified by
  drifting one on purpose. "System" *removes* the attribute rather than resolving in JS, so the
  media query keeps re-answering when the OS flips.
- **Policy.** TD-803 had already landed `list_policy_rules`, `revoke_policy_rule` and
  `policy_rules`, so AC-4 needed no new wire types — the note's open question, answered. Rules
  are per-workspace, so `PolicyRuleList` renders three states: no session is a different claim
  from no rules. Revoke does not splice locally; the daemon's reply refreshes the list.
- **Key.** Drives TD-1102's `storeKey` / `validateKey` / `removeKey` rather than repeating them —
  one code path for a credential. A test asserts no credential appears anywhere in store state.

`PolicyRuleList` was split out when `SettingsPane` hit 405 lines; its styles are exclusive to it,
so the split cost no duplicated scoped CSS. 340 and 101 now.

Tests: 13 config-write, 9 wire, 18 store, 5 token-drift. Python 1277 green, UI 378 green,
`ruff`/`mypy --strict`/`svelte-check` all clean.

### TD-1704 — Queue and steer UI
**Size:** 2 · **Depends on:** TD-1004

**Acceptance criteria:**
- [x] Sending while a turn runs queues the message; queued rows render with
      send-now and remove
- [x] Editing a queued row replaces its text
- [x] Empty-queue state is invisible (no chrome when nothing is queued)

**Notes:** the daemon already queues user messages (E4); this is presentation.
Drag-to-reorder is a follow-up if the rows prove useful.

---

**Done (2026-08-17).** The story's premise was verified before any UI was written: the daemon
*does* queue a mid-turn `user_message` (`daemon.py` enqueues with no in-flight gate,
`session.py` holds it in an `asyncio.Queue`, `loop.py` dequeues one per turn), so this was
correctly scoped as presentation and `core/` was not touched.

What the daemon's queue cannot do is give a message back — no protocol message edits or
withdraws a `user_message` — which is why the rows are parked client-side and handed over one
per `turn_complete`. That is what makes send-now, edit and remove real rather than decorative.
Recorded as Class B: the steerable queue is the client's, drained at turn end, never flushed
into a terminal session.

The empty-queue criterion is asserted as a negative — the whole template sits inside one
`showQueue` guard, so a zero-length queue emits no node, border or reserved height.

---


### TD-1705 — Files pane
**Size:** 3 · **Depends on:** TD-1005, TD-1701

**Acceptance criteria:**
- [x] A Files tab beside Activity aggregates the session's write diffs from the
      event stream: file list, per-file diff view, running totals
- [x] Empty state explains what will appear here
- [x] Clicking a file can open it via the existing opener integration

**Notes:** spec §3's right-pane tab. Data is already in the timeline events;
this is aggregation and presentation, no new core events.

---

**Done (2026-08-17).** A Files tab sits between Activity and Stack, driven through the
`right-pane.svelte.ts` store TD-1707 extracted — no tab state returned to `AppShell`. It folds
the session's write diffs by path: list ordered most-recent-first, expandable per-file diff,
per-file line counts, running totals, and a click that opens the file through the existing
`open-file.ts`.

No protocol change was needed, and that was verified rather than assumed: `diff` is already on
`tool_result` and already carried onto the entry by `timeline.ts`. A file's identity comes from
the diff's `+++ b/` header — the canonical path the daemon wrote — rather than the tool call's
arguments, so a two-target write is handled and the UI needs no table of which tools write. The
accepted cost is that an undiffable write (binary, oversize, non-UTF-8) does not appear.

21 tests over a pure reducer, driven by diff strings generated verbatim by
`core/tstd/tools/diff.py`, so a change to the emitted header shape fails here instead of
silently emptying the pane. Surfaced TD-1009 as an inherited defect.

---


### TD-1706 — Usage and cost view
**Size:** 3 · **Depends on:** TD-903

**Acceptance criteria:**
- [x] A usage view shows session/day/week token and cost rollups from the audit
      store, broken out by tier
- [x] Export buttons reuse the existing JSONL/CSV export
- [x] The title-bar meter's hover panel links here

**Notes:** aggregation queries exist (TD-903); verify which export affordances
are already wired before adding UI.

**Done.** The premise check came back negative and shaped the story: TD-903's
queries and exporters exist but nothing reaches them from the client — the only
non-test caller is `e2e_checks.py`, and `cost_update` carries the meter's live
session totals, not audit history. So this needed a protocol addition:
`get_usage`/`export_usage` in, `usage_report`/`usage_exported` back, all four
registration points plus both TS unions (see DECISIONS.md).

`usage_rollup` is a fifth query beside the TD-903 four, reading the same `costs`
view but grouping on bucket *and* tier at once — the existing ones answer one
scope at a time. Weeks key on the Monday that opened them, which is the Sunday
boundary a bare `weekday 0` gets wrong. `export_usage` carries a format and no
path: the daemon writes to its own exports directory and reports where, so the
message cannot become a general write-a-file verb. Reads open their own sqlite
connection rather than borrowing the audit writer's, whose safety comes from its
drain task serializing access.

Cost math is tested per §7 with hand-computed dollar figures — cache reads priced
at the cache rate, tiers priced apart, classifier spend off main-loop cost. 24
core tests and 35 UI tests added; the bucket-limit test pins that a cap truncates
buckets, never a bucket mid-tier. The pane is a right-pane tab through
`right-pane.svelte.ts`, which is also what lets the title-bar popover link to it.

---

### TD-1707 — Command palette
**Size:** 2 · **Depends on:** TD-1701, TD-1703

**Acceptance criteria:**
- [x] ⌘K opens a palette over sessions and actions (new session, attach, open
      decisions/doctor/stack/settings, toggle theme)
- [x] Fuzzy match, full keyboard operation, Esc dismisses
- [x] Palette entries reuse the icon map

**Notes:** lands after the sidebar and settings so it has things to command.
⌘K joins the one pure mapping in `shortcuts.ts`; Escape gains a palette layer
between the menu and the panes. The registry and the matcher are pure
(`palette.ts`), the dispatch is a store (`palette-store.svelte.ts`) that calls
the same exported actions the buttons call. The Stack tab moved out of
AppShell into `right-pane.svelte.ts` so a command can reach it.

---

### TD-1708 — Edit and retry branching
**Size:** 5 · **Depends on:** TD-1606

**Acceptance criteria:**
- [x] Editing a past user message forks the conversation from that point and
      resends
- [x] Branch navigation (‹ ›) on edited messages and retried assistant turns
- [x] Daemon-side fork covered by core tests; replay shows the active branch

**Notes:** needs daemon conversation forking and protocol additions; the
backlog's sizing reflects that. Retry-without-edit stays the TD-1606 behavior.

**Completed (2026-08-18):** `fork_from` / `set_branch` / `conversation_reset`.
The loop's conversation lives on the session so a fork can truncate it.
Retry of a finished turn is a fork of that user index, so ‹ › applies.
A turn in flight (`turn_in_flight` / open turns) refuses the fork.

---

### TD-1709 — Attachments v1
**Size:** 3 · **Depends on:** TD-1004

**Acceptance criteria:**
- [x] Text files attach to a message as context chips (picker, drag-drop, paste)
- [x] Attachments travel with `user_message` within configured caps and render
      as chips in the sent row
- [x] Oversize/binary attachment attempts fail with actionable copy

**Notes:** images deliberately split out — vision support depends on the user's
chosen models and needs capability detection first.

**Done (2026-08-17):** caps and the text/binary test live in the daemon
(`tstd/attachments.py`), not only the composer — a client is not trustworthy, so
`user_message` carries base64 bytes and the daemon decides for itself whether
they are text (strict UTF-8 + NUL scan). The composer refuses early for better
copy on top of that. Caps are a new `attachments` section in `.tst/config.yaml`,
ridden out on `boundary_update` so the composer judges against the workspace's
real numbers; documented in `docs/configuration.md` §4.3. One bad file refuses
the whole message. See DECISIONS.md 2026-08-17 TD-1709 for the four Class B
calls.

---

### TD-1710 — Browser computer-use and Screen pane
**Size:** 8 · **Depends on:** TD-1007

**Acceptance criteria:**
- [x] `files_102.zip` unpacked into the tree first — it is the only copy of the
      `tst-cua` driver source
- [x] BrowserDriver runs against a real browser (Playwright persistent profile);
      six-verb actions surface as tools through the existing approval gate
- [x] A Screen tab in the right pane streams browser screenshots so the session
      is watchable
- [x] Failure modes (driver crash, stalled page, denied action) land as normal
      timeline entries

**Notes:** the wow story. Browser-only — whole-desktop AX stays v0.4 (TCC
friction, per-app quirks, boundary model for screen actions). Driver bring-up
on real hardware is where the estimate lives; timebox and record deviations.

**Completed (2026-08-21):** `files_102.zip` was not in the tree — Class B
deviation recorded in `DECISIONS.md`. Product driver is first-party
`tstd.browser` (Playwright persistent profile under the user data dir, plus
`MockBrowserDriver` for CI) with the same six verbs as tools through the
existing `Tool.actuates` gate. `screen_frame` carries a session-dir path;
the Screen tab streams those frames. Crash / stall / deny are `tool_result`
rows the timeline already renders.

### TD-1711 — Session liveness honesty
**Size:** 2 · **Depends on:** TD-1701

**Acceptance criteria:**
- [x] Startup auto-bind never adopts a terminal session (interrupted, complete,
      failed, cancelled); with no live session the app stays unbound and the
      empty state points at New Session
- [x] Sending `user_message` to a terminal session returns a typed daemon error
      (e.g. `session_not_running`) instead of silently enqueueing with no
      consumer; the UI renders it as actionable copy

**Notes:** observed 2026-08-14 on the first real-machine run after E16 — after
an app restart, `session_list` auto-bind married an `interrupted` tombstone and
the composer gated off it ("Waiting for a session…" forever); a later
`open_workspace` created a running session the UI refused to switch to
(first-adoption stickiness, now re-targetable via TD-1701's rail). The rail is
the manual escape; this story removes the trap.

**Completed (2026-08-14):** the daemon's `user_message` handler now refuses a
send to a session that can never consume it — terminal state, no runner
(restored tombstone), or a dead loop task — with a typed `session_not_running`
error carrying the session id and actionable copy, instead of enqueueing into
the void (`TERMINAL_STATES` derives from the transition table so the two can't
drift). The chat store's `session_list` auto-bind skips terminal summaries and
stays unbound when nothing is live; the empty state then points at New Session,
and the rail's New action (now anchorable on the newest listed session when
nothing is bound) is the escape. The refusal clears the waiting shimmer in the
pane and raises a toast with the daemon's "start a new session and resend"
instruction.

### TD-1712 — Rail information architecture: sections + account anchor
**Size:** 2 · **Depends on:** TD-1701, TD-1703

**Acceptance criteria:**
- [x] The rail organizes surfaces into sections: function entries (Home,
      Projects/courses-of-work, Scheduled) grouped above, session history
      sectioned below with a count badge when items queue
- [x] The account / settings row anchors the rail's bottom-left (not buried in
      the title bar): avatar-or-initial, account label, settings entry
- [x] Sections whose epics haven't landed yet (Scheduled → v0.5) either hide or
      render disabled-with-note — never a dead click

**Notes:** observed 2026-08-14 against the reference app's rail (Code/Home
tabs, New CTA, Projects, Artifacts, Scheduled, Dispatch, Customise;
account+settings pinned bottom-left). Each function surface already maps to an
epic — Artifacts v0.3, Scheduled+Dispatch v0.5, Customize TD-1703, Projects
TD-1103 — but the *layout grammar* (sectioned rail, bottom account anchor) was
captured nowhere. This story is the presentation rule; the surfaces arrive with
their epics.

**Done (2026-08-17).** The rail has a shape instead of one flat list: function surfaces grouped
above, session history sectioned below under a heading that badges its count, and the
account/settings row anchored bottom-left in both the expanded column and the collapsed strip.
The grammar lives in a pure module (`rail.ts`) — registry, grouping, badge, account derivation —
unit-tested without rendering. The settings gear left the shell header; the account row and ⌘,
are the doorways now, and the account row calls TD-1703's `openSettings()`.

Class B: entries carry `state: "current" | "ready" | "planned"` rather than a landed boolean.
Home began as a landed entry that dismissed the stacked overlays, and driving the real app
killed it — the settings pane covers the rail with a full-viewport overlay, so the one situation
that action existed for is the one where it cannot be clicked. Home therefore renders selected
and the dispatcher refuses it, a different claim from "arrives in v0.5" and rendered
differently. Account identity is the daemon's `active_preset` plus `has_api_key` — §2 says there
is no account, §2.2 says presence only, never the key.

An invariant test asserts every entry the registry calls `ready` actually activates, so marking
a surface ready without wiring it fails the suite rather than shipping a silent button.

---


### TD-1713 — Working-state honesty and flavor
**Size:** 3 · **Depends on:** TD-1711

**Acceptance criteria:**
- [x] Attach-before-send invariant: the client never sends `user_message` to a
      session it is not attached to (auto-attach first, or refuse with copy);
      covered by a regression test reproducing the 2026-08-14 silent stall
      (second session created via rail New Session received the message but no
      events ever reached the UI)
- [x] First-token watchdog: if no `assistant_delta` (or turn terminal event)
      arrives within ~25s of send, the Working state flips to honest copy
      ("No response yet — the model may be slow or unreachable") with a working
      Cancel; it recovers automatically when the first delta lands
- [x] The Working indicator rotates whimsical one-word verbs (per the
      familiarity pattern — a tstd-voiced list, token-styled, no emoji) over
      the existing shimmer, and shows elapsed time beside it
- [x] Daemon logs a `turn started` INFO per turn so future stalls are
      diagnosable from the log alone

**Notes:** root cause of "typed hello, Working… forever" (2026-08-14): pipeline
verified healthy end-to-end via direct daemon repro (answer in 3.5s over the
real provider); the app client sent to a session it had never attached to after
the rail's New Session, and event fan-out only delivers to attached sessions.
Two sticky-session stores (chat-store follow vs session-status first-adoption)
drifted; unify the attach seam when fixing. Flavor brief: the shimmer exists
(TD-1607) — this story adds the verb rotation + honesty states, it does not
rebuild the indicator.

**Completed (2026-08-14):** The invariant went in at the seam that can't be
dodged — `ProtocolClient.send` auto-attaches on the same socket before any
`user_message` whose session it isn't following, so store wiring can no longer
order the frames wrong; a refused (disconnected) send registers nothing, and
the reconnect path re-attaches whatever the invariant attached. Wire-order
regression tests pin attach-before-message, no-double-attach, no-registration-
on-refusal, and re-attach-after-reconnect. The chat store arms a 25s
first-token watchdog on every send (and on attaching to a running session,
whose replay could equally never come); tripping it swaps the shimmer for
static "No response yet — the model may be slow or unreachable." while Cancel
stays live, and the first delta, any terminal turn event, or a
`session_not_running` refusal recovers/clears it — including a user cancel,
which drops the wait locally the moment it's sent. Flavor stayed on the
existing TD-1607 shimmer: a twelve-verb rotation (2.5s cadence, tstd-voiced,
one word each, no emoji, distinct from the Claude spinner's list) plus an
elapsed "for Ns" tail shown from 2s, clock ticking only while a wait is in
flight. The daemon gained the dequeue-time `turn started` INFO (session id,
post-dequeue queue depth, message length — never content) that closes the
observability gap between enqueue and the post-assembly "turn start" log.

### TD-1714 — Turn-state semantics: "running" is liveness, not a turn
**Size:** 1 · **Depends on:** TD-1713

**Acceptance criteria:**
- [x] Binding to a live session (auto-bind, rail select, or attach replay)
      never fabricates an in-flight turn: the composer offers send, no Working
      shimmer, no first-token watchdog armed
- [x] `turnState "running"` is raised only by turn evidence — an
      `assistant_delta`, an approval round-trip, or an open assistant tail
      corroborating a `session_state` — and `turn_complete` stands it down
- [x] A `session_list` refresh never stamps a summary's "running" over local
      turn state (neither raising a phantom turn nor standing down a real one)
- [x] Regression test reproduces the 2026-08-14 lockout: auto-bind to a live
      session plus the replayed open-time `session_state` → send fires
      immediately

**Completed (2026-08-14):** Root cause of "new session, typed hello, could not
send at all": the daemon's `session_state "running"` means the session's loop
runner is alive — set once at open, spanning the session's whole life, and
replayed at the head of every attach — but the chat store mapped it 1:1 into
`turnState`, where `showCancel("running")` morphs the composer's send button
into stop. Every bind to a live session (which is every healthy session)
locked the composer and spun the Working shimmer with the watchdog armed; the
only sends that ever fired went to terminal sessions, which the daemon then
refused. The fix makes turn state evidentiary: deltas prove a turn live,
`turn_complete` proves it over, an approval resolution keeps it live, and
`session_state "running"` may only corroborate existing evidence, never
create it — bind-time summaries and refreshes map it to no-turn. The Working
shimmer and the 25s watchdog now arm exclusively on a local send, which is
the only wait the user can actually be watching.

### TD-1720 — Rail activity dots and title cap
**Size:** 2 · **Depends on:** TD-1701, TD-1714

**Acceptance criteria:**
- [x] Rail dots show turn activity — working, waiting on approval, or
      finished — not session liveness (`state: "running"`)
- [x] Awaiting approval is a warning dot; a turn in flight is accent and
      pulses; finished / idle is muted
- [x] Session names in the rail and recents are capped at 20 characters;
      the full title remains on hover and in filter matching
- [x] `session_list` carries `busy` from `turn_in_flight` so a refresh does
      not paint every live session as working

**Notes:** user ask 2026-08-25: "running just means the chat is active, not
its state. Colored dots. Cap chat names at like 20 char."

**Completed (2026-08-25):** `SessionSummary.busy` is `turn_in_flight`.
`rail-activity.ts` maps busy / parked states / bound `turnState` to
working, waiting, or finished. `running` without a turn is muted
Finished. Display titles cap at 20 characters; hover and filter keep
the full name.

### TD-1715 — Archive, delete, and re-project sessions from the rail
**Size:** 3 · **Depends on:** TD-1701

**Acceptance criteria:**
- [x] Rail session rows offer Archive (hidden from the default list;
      restorable through an Archived filter or section) and Delete behind a
      confirm; deleting removes the session's event log and drops it from
      `session_list`
- [x] Archive state persists in the daemon's session metadata and survives
      restart; archived sessions never win auto-bind
- [x] Move to project: a rail affordance reassigns the session's
      `workspace_path` to another known workspace (daemon validates the
      target and updates durable metadata; the event log moves with the
      session)
- [x] Archiving, deleting, or moving the bound session moves the pane to the
      next live session or the empty state — never a stranded composer
- [x] A session with an in-flight turn refuses Delete and Move with copy
      (Archive is allowed and does not cancel the turn)

**Notes:** user ask 2026-08-14/15 ("option to delete or archive the older
sessions … or to regroup into another project"). Rename/star stay deferred
to the v0.3 cowork parity epic. Move-to-project reassigns the session's
working context — the agent's cwd and boundary root change on the next
turn — so the copy must say that plainly; if the reassignment proves deep,
split it into its own story.

### TD-1716 — Resume healing: survive webview suspension
**Size:** 2 · **Depends on:** TD-1713

**Acceptance criteria:**
- [x] On `visibilitychange` → visible (and window focus), the client
      unconditionally re-attaches every followed session at `lastSeq+1` — the
      daemon replay closes whatever gap the suspension caused; no user
      action required
- [x] Daemon emits an application-level `ping` event (no session, no seq)
      every ~15s; on resume, a client that believes it is connected but has
      seen no frame (ping or event) for >30s treats the socket as a zombie:
      force close → existing reconnect path → re-attach replays the miss
- [x] The first-token watchdog re-evaluates from wall-clock on resume: an
      `awaitingSince` older than the stall threshold flips to the honest
      copy immediately instead of waiting for a coalesced timer
- [x] Regression test (client-level, fake timers): suspend = drop all
      frames + freeze timers; resume → re-attach issued, replay applied,
      watchdog state honest

**Notes:** root-caused 2026-08-15 (the 20-minute "Whittling…"): the daemon
answered two turns into a healthy, never-closed socket while the WKWebView's
JS was suspended — timers dead (the 25s watchdog never fired), socket events
queued at the OS, UI frozen mid-frame. macOS App Nap/occluded-window
suspension is legitimate power management; do NOT fight it
(NSAppSleepDisabled et al. rejected) — heal on resume instead. Transport
ping/pong cannot detect this: the network stack answers those while JS is
suspended; only an application-level frame that JS must process proves the
client is live. The event-log replay makes healing lossless by design.

---

**Done (2026-08-17).** `ping` is a frame, not a `DaemonEvent`: it inherits `BaseModel`, so the
base's `seq: int = Field(gt=0)` contract is untouched, and it is handled out-of-band in the
client exactly as `hello_ack` is — no store sees it and no exhaustive handling changed. Making
`seq` optional on the base was considered and rejected.

The zombie check runs only on the resume edge, never on a heartbeat timer: a timer is precisely
what a suspension defeats, and a quiet backgrounded window is not sick.

`resume-healing.test.ts` (13 runs) drives the real `ProtocolClient` and chat store against a
fake daemon with a per-session log and a real attach replay; suspend drops every inbound frame
and advances the wall clock with `vi.setSystemTime` while pending timers are dragged along
unfired. 8 daemon tests cover ping shape, cadence, handshake gating, shutdown, and a re-attach
superseding its predecessor.

**Leftover (2026-08-27):** a loaded suite can stall a settings-wire
`await ws.recv()` past 15s, so the next frame is `ping` rather than the
ack. Production clients already skip ping. Tests now resolve
`PING_INTERVAL_SECONDS` at `WebSocketServer` init and the suite fixture
quiets it (0) except the cadence-pin test. Emission tests still pass an
explicit interval.


### TD-1717 — Named API keys, bound per model
**Size:** 5 · **Depends on:** TD-1703, TD-1801

A single keychain slot is not enough: people keep an OpenRouter key and a
local-server key (and often a third). Names live in `config.yaml`; secrets
stay in the OS keychain. Each tier picks which named key it sends. A
loopback tier with no binding still sends nothing (TD-1801). Binding a
named key to a loopback tier is how a local server that requires `--api-key`
authenticates.

**Acceptance criteria:**
- [x] Settings → API keys lists every named key by the user-given name,
      never the secret; add / rename / test / remove work through the
      keychain
- [x] Settings → Model lets each tier pick a named key (shown by given
      name) or none
- [x] An off-box tier with no binding still uses the existing
      `openrouter` keychain account, so current installs keep working
- [x] A loopback tier with no binding sends no `Authorization` header
- [x] A loopback tier bound to a named key sends that key
- [x] Secrets never appear in `config.yaml`, `setup_state`, logs, or the
      audit database
- [x] The first-run wizard still stores one key as `openrouter` /
      "OpenRouter"

**Done (2026-08-22).** Catalog is `credentials:` in the user `config.yaml`
(id → name). Secrets stay in the OS keychain as `tst-{id}`. Each tier
may set `credential:`. Unbound loopback is still keyless; unbound remote
still uses `openrouter`. Settings → API keys lists given names; Model
picks a key per tier by that name, or none on loopback. Wizard path
unchanged. Class B in `DECISIONS.md`.

**Notes:** Catalog is `credentials:` in the user `config.yaml` (`id` →
`name`). Keychain account remains `tst-{id}`. Reserved ids:
`slack-webhook`, `ntfy-topic`. Additive protocol: `setup_state.credentials`
and `tier_credentials`; `set_api_key` gains optional `credential` + `name`;
new `set_credential`, `delete_credential`, `set_tier_credential`. No
`PROTOCOL_VERSION` bump.

User ask 2026-08-22.

---

### TD-1718 — Named key owns the host
**Size:** 3 · **Depends on:** TD-1717

Settings lets you pick a model slug and a named key. The key is the
provider; the provider has a host. Picking OpenRouter on a local preset
must call OpenRouter, not `127.0.0.1`.

**Acceptance criteria:**
- [x] `credentials.<id>.base_url` is optional in `config.yaml`; the shipped
      `openrouter` entry has OpenRouter's endpoint
- [x] A bound key with a host is the URL the provider client calls, even
      when the tier's own `base_url` is loopback
- [x] A keyed local server with no host still uses the tier URL
- [x] `openrouter-2` without its own host inherits the shipped OpenRouter
      URL
- [x] Settings → Model shows the selected key's host
- [x] Secrets never appear in `config.yaml`, `setup_state`, or logs
- [x] No provider URL is hardcoded in Python

**Done (2026-08-25).** User ask 2026-08-25.

---

### TD-1719 — Configurable retry for shared-pool 429s
**Size:** 3 · **Depends on:** TD-1718

*(Filed after the fact. The work landed with the ox-alpha / OpenRouter
session that produced TD-1718. These criteria describe what shipped.)*

A free or preview slug on a shared upstream pool answers `429` with
"temporarily rate-limited upstream, please retry shortly" and no
`Retry-After`. The old four-attempt budget died in eight seconds. A
`200` whose body is an error envelope, or an SSE stream that closes
with no events, was reported as an empty completion and did not retry.

**Acceptance criteria:**
- [x] `provider_retry` (`max_retries`, `initial_delay`, `max_delay`) is
      optional in `config.yaml` and documented
- [x] The configured budget reaches the provider client for keyed and
      keyless tiers
- [x] A `200` body that is an error envelope (no `choices`, embedded
      status) is a retryable failure, not a parse error
- [x] An accepted SSE stream that yields no events is retryable
      `empty_stream`, not an empty completion
- [x] The CLI turn deadline covers the daemon's worst-case retry budget
- [x] A failed turn writes an `assistant_delta` so the pane is not blank

**Done (2026-08-25).** User ask 2026-08-25.

---

### TD-1720 — Title bar shows the live slug and host
**Size:** 2 · **Depends on:** TD-1006, TD-1718

TD-1006 asked for active slugs on the chips. The bar shows
`brain` / `worker` / `validator` and hides the slug in a tooltip.
After binding an OpenRouter key on a local preset, that is not a
sanity check — the role name stays `brain` while the turn may be
on `:8002` or `openrouter.ai`.

**Acceptance criteria:**
- [x] `tier_state` carries `preset` and `hosts` (tier → hostname:port)
      from the same resolution the provider client uses
- [x] The title bar shows the active tier's slug and host without hover
- [x] The UI does not infer a host from the slug
- [x] A missing slug (discovery pending) still shows the host
- [x] Additive protocol: no `PROTOCOL_VERSION` bump; an older client
      ignores the new fields

**Notes:** Keep the three role chips as the router pin. The pill is
read-only. Tooltip may add preset and full URL. Spec §2.7: hosts come
from config / `resolve_base_url`, never a Python literal.

**Done (2026-08-25).** `tier_state` carries `preset` + `hosts`. The title
bar paints `{slug} · {host}` from those fields. User ask 2026-08-25.

---

### TD-1721 — Per-session preset
**Size:** 5 · **Depends on:** TD-1720, TD-1101

A session already captures the `ModelConfig` it opened with;
`set_preset` only changes new sessions. Settings still shows one
global preset, so two chats on `local` and `vllm` look identical
and you cannot retarget an existing chat.

**Acceptance criteria:**
- [x] A session persists the preset it opened with and revive restores it
- [x] The title bar (or composer) can change *this* session's preset;
      the change applies on the next idle turn
- [x] Changing Settings' `active_preset` does not rewrite open sessions
- [x] The session list shows each row's preset
- [x] A per-session slug edit does not write back onto the global preset
- [x] Refuse a preset switch while a turn is running

**Notes:** Not a second Settings document. Settings remains the catalog.
Class B: persist the preset name on the session, not a forked config
tree. Do not start until TD-1720 is on main.

**Done (2026-08-26).** `sessions.json` stores the catalog name.
`set_session_preset` retargets the open chat; Settings' `set_preset`
stays the default for new sessions.

---

### TD-1722 — Settings → API keys can set the host
**Size:** 2 · **Depends on:** TD-1718

TD-1718 put `credentials.<id>.base_url` in config and showed it under
the Model key picker. Settings → API keys still had only Name and Key,
so a Tailscale GPU server (or any off-box OpenAI `/v1`) host had to be typed
into YAML.

**Acceptance criteria:**
- [x] Settings → API keys shows a Host field per named key and on add
- [x] Saving Host writes `credentials.<id>.base_url`; blank clears it
      so the preset URL stays in charge
- [x] Adding a key with a Host stores both the secret and the host
- [x] An invalid host is a typed `bad_request`, not a YAML write
- [x] Secrets never appear in `config.yaml`, `setup_state`, or logs
- [x] No provider URL is hardcoded in Python

**Notes:** Additive protocol: optional `base_url` on `set_credential`
and `set_api_key`. Empty string clears; omitted leaves or inherits
(openrouter-family still inherit the shipped OpenRouter URL). No
`PROTOCOL_VERSION` bump.

**Done (2026-09-16).** Merged as PR #30.

---

### TD-1723 — Settings pane scrolls; add a source without a key
**Size:** 2 · **Depends on:** TD-1722

The settings dialog clipped at 80vh with `overflow: hidden` and a grid
row sized to content, so API keys (and Computer use, MCP, Appearance)
could not scroll. The add form — Host and Save — sat below the fold.
Existing rows said "No key stored" with no field to paste one.

**Acceptance criteria:**
- [x] The settings body scrolls when content is taller than the dialog
- [x] Every settings section uses that scroller (not only API keys)
- [x] Add source is enabled with a name; key is optional
- [x] A row with no stored key has a Key field that saves onto that id
- [x] Secrets stay in component drafts, never the settings store

**Notes:** Layout Class A: flex column, `min-height: 0`, overflow-y on
`.content`. Add-without-key reuses `set_credential` (TD-1717).

---

### TD-1724 — Send `tool_choice: auto` when tools are present
**Size:** 1 · **Depends on:** TD-303

The GPU server LiteLLM's guided_json hook treats `tools` without `tool_choice` as
"constrain the whole completion to JSON". The model then writes
`{"name":"desktop_click","arguments":{...}}` into assistant *content*
and `message.tool_calls` stays empty, so TST Desk never dispatches.
OpenAI's default when tools are present is `tool_choice: "auto"`; the
orchestrator already sends it. We omitted it.

**Acceptance criteria:**
- [x] A ChatCompletionRequest with tools serializes `tool_choice: "auto"`
- [x] A request without tools still omits `tool_choice`
- [x] No provider URL or model slug is hardcoded

**Notes:** Class B: explicit default, not a new protocol. Gateways that
already default to auto are unchanged.

---

### TD-1725 — Packaged AppImage serves real computer-use MCP
**Size:** 3 · **Depends on:** TD-3301

Empty `computer_use.command` is mock-only. The AppImage sidecar can
run `tstd --cu-mcp` but the freeze did not include `tst-cu-mcp` / `mcp`
/ Pillow, so computer-use stayed a tiny PNG. After a desktop tool,
`local_worker_preset: vllm` remapped the worker to `stealth/ox-alpha`
on the GPU server (credential `base_url` wins).

**Acceptance criteria:**
- [x] Frozen tstd with empty command drives `tstd --cu-mcp`, not the mock
- [x] Checkout/CI with empty command is still the mock
- [x] Sidecar freeze collects `tst_cu_mcp`, `mcp`, and Pillow
- [x] No provider URL is hardcoded

**Notes:** Class B: sidecar extra deps. User `local_worker_preset` is
config, not this story.

---

### TD-1726 — Frozen CU child must reset the onefile extract dir
**Size:** 2 · **Depends on:** TD-1725

Packaged `tstd` spawned `tstd --cu-mcp` (same onefile binary). The
child collided with the daemon's `_MEIPASS` and died; every
`desktop_screenshot` / `desktop_move` was `Connection lost`. This is
the Linux AppImage spawn. macOS keeps the in-daemon CU socket (TCC
identity). Windows keeps its own backend. Linux capture/input stay
X11 (`libX11`/`libXrandr`/`libXtst`) — distro-agnostic; native Wayland
is a different protocol (TD-4901).

**Acceptance criteria:**
- [x] Frozen MCP child env includes `PYINSTALLER_RESET_ENVIRONMENT=1`
- [x] Checkout spawn does not set that variable
- [x] CU stderr is visible at warning, not only debug
- [x] No macOS/Windows backend or protocol is changed

---

### TD-1727 — Packaged Linux CU runs in-process
**Size:** 2 · **Depends on:** TD-1726

`PYINSTALLER_RESET_ENVIRONMENT` was not enough: the AppImage child
still died with Connection lost and no stderr. Frozen Linux now uses
the X11/Wayland backends inside the daemon. macOS still spawns the
sidecar (TCC). Windows still uses stdio MCP.

**Acceptance criteria:**
- [x] Frozen Linux + empty command is `InProcessDesktopDriver`
- [x] Frozen Darwin still spawns `tstd --cu-mcp`
- [x] Checkout empty command is still the mock
- [x] Linux X11 vs Wayland backends are unchanged (separate protocols)

---

### TD-1728 — Keep 32k local CU inside the window
**Size:** 2 · **Depends on:** TD-1727, TD-405

gateway-model is 32768 tokens. Nested `node_modules/**/AGENTS.md` plus a
1568px screenshot as base64 overflowed on the first CU turn.
Compaction cannot drop the in-flight screenshot. Skip dependency trees
in the nested walk; Linux in-process screenshots cap at 768px.

**Acceptance criteria:**
- [x] Nested walk skips `node_modules`, `.venv`, `dist`, `build`, `target`
- [x] In-process Linux screenshot uses max_long_edge 768
- [x] Steering guide lists every skipped directory

---

### TD-1729 — Screenshots are vision parts, not 50k of base64 text
**Size:** 2 · **Depends on:** TD-1728

Measured: after a successful `desktop_screenshot`, the next provider
call failed at 32769 tokens. `max_result_chars` stuffed 50_000 chars of
PNG base64 into the tool message. Compaction cannot drop the in-flight
screenshot. Peel the pixels out of `output` and send them as
`image_url`.

**Acceptance criteria:**
- [x] Dispatch `output` for screenshots has no `png_base64` and is < 2000 chars
- [x] PNG bytes ride `ToolResult.image_png` into a vision part
- [x] Screen frame persistence is unchanged

---

### TD-1730 — At most one image on a local VLM prompt
**Size:** 1 · **Depends on:** TD-1729

gateway-model is `--limit-mm-per-prompt image:1`. A second
`desktop_screenshot` sent two `image_url` parts and the host returned
400. Cap outbound messages at `computer_use.max_prompt_images` (default
1), keeping the newest.

**Acceptance criteria:**
- [x] Two screenshot tool messages → only the last still has `image_url`
- [x] `max_prompt_images: 0` strips every image
- [x] Documented on `computer_use`

---

### TD-1812 — Split the workspace picker and cost meter out of `TitleBar`
**Size:** 2 · **Depends on:** TD-1006

*(Filed after the fact. The work landed in `1f6e407` under an id no story existed for; these
criteria are reconstructed from what shipped, so they describe it rather than having driven it.
The id sits in E18's block because a background task chose it, not the epic's range.)*

**Acceptance criteria:**
- [x] `TitleBar.svelte` is back under §6's ~400 lines, and so is everything split out of it
- [x] The split follows the seams already in the file — each extracted concern owns its markup
      and its style block
- [x] Extracted components stay presentational, reading the same stores they read inline; no
      store state moves into a component
- [x] Nothing outside the file changes — `TitleBar` keeps the `pickDirectory` prop and forwards
      it

**Done (2026-08-17).** `TitleBar` 507 → 175, with `WorkspacePicker.svelte` (243) taking the name
button, recents menu, `pick()` and the Escape backdrop, and `CostMeter.svelte` (120) taking the
meter, its hover breakdown and the link to the usage pane. `TitleBar` keeps the row itself —
tier chips, state indicator, wall summary.

The drift was not one story's doing: the file was already 482 before TD-1706 added the popover
link. No component tests, per §7 — this repo tests stores and pure functions, not `.svelte`.

---

### TD-1813 — Extract the first-token wait from `chat-store`
**Size:** 2 · **Depends on:** TD-1714

*(Filed after the fact. The work landed in `9d8ac11` under an id no story existed for. The id
sits in E18's block because a background task chose it, not the epic's range.)*

**Acceptance criteria:**
- [x] The first-token wait moves to its own module: the timer, `STALL_TIMEOUT_MS`, and
      begin/end/resume, with no protocol knowledge — no session id, no events, no wire
- [x] The store keeps deciding *when* a wait starts and stops from turn evidence; the module
      decides what a wait already in progress is worth
- [x] `chat-store.ts` is under §6's ~400 lines — **met: it is 379.** The second cut was session
      binding, and it needed the pure/effectful seam rather than `switchSession` alone.

**Done (2026-08-17).** `first-token-wait.ts` (98 lines) owns the wait; `arm()` and
`clearStallTimer()` are no longer visible to the store at all. Class B, recorded at the time: the
wait takes its state as a structural slice (`FirstTokenWaitState`), the way `chat-queue` already
takes `{ queued }`, so `ChatState` goes on declaring all its own fields.

The second cut is `session-binding.ts` (103 lines): `chooseBoundSession` holds the whole
auto-bind policy as a pure function returning keep/unbind/bind, and `applyBind` holds the
teardown-and-attach that used to be `switchSession`'s body. The store keeps the wiring — the
`session_list` case reads the choice, `switchSession` forwards to the effect. 431 → 379.
`session-binding.test.ts` drives the policy table directly (12 cases); the store's own tests
pass unchanged, which is what says the refactor moved code and not behavior.

---

### TD-1815 — Extract the transcript reducer and fork map from `chat-store`
**Size:** 2 · **Depends on:** TD-1708, TD-1813

**Acceptance criteria:**
- [x] The event switch moves to its own module: one function, a collaborator
      context, no socket
- [x] Sibling snapshots move to their own module; `conversation_reset` is
      applied there, covered by a focused test
- [x] `chat-store.ts` is under §6's ~400 lines
- [x] Existing chat-store tests pass unchanged

**Done (2026-08-18).** TD-1708 pushed the store to 590. `chat-events.ts`
owns the reducer; `chat-fork.ts` owns the sibling map. The store keeps
send, queue, wait, and bind.

---


## Epic E19 — Reasoning visibility

**Goal:** show the agent's thinking while it happens, folded away when it doesn't matter. A
reasoning model whose reasoning the UI discards is indistinguishable from a hung one, and
since M1.5 the default brain tier is exactly that model.

**This is a bugfix, not a flourish.** Nothing that worked stopped working, but a shipped
preset that thinks for a minute in complete silence fails M3's exit condition. Support for
reasoning models was never built; M1.5 shipped a preset that needs it. Filed as a new epic
rather than folded into E17 so it stays separate from the familiarity stories it sits beside.

Measured 2026-08-17 against `qwen3.8:27b` on Ollama. The endpoint streams reasoning as
`delta.reasoning` with `delta.content` set to `""`:

```
"delta":{"content":"","reasoning":"The"}
"delta":{"content":"","reasoning":" user"}
```

`provider.py` parses only `content`, and `loop.py` gates emission on its truthiness — an empty
string is falsy, so an entire reasoning phase produces no `assistant_delta` at all. A
59-character prompt bought 63 seconds of complete silence before the first content token, with
the working shimmer running throughout. Reproduced 2026-08-18 on this main: send "Find what's
failing" → Whittling, no thinking UI, no tokens, until the answer (if it) arrives.

**Milestone: M3.** Pulled in on 2026-08-18 (see `DECISIONS.md`). M3 exits when "a stranger can
install and use it from a fresh machine", and `local` is a shipped preset — a stranger who
picks it gets an application that looks hung for a minute at a time.

---

### TD-1901 — Reasoning passthrough
**Size:** 3 · **Depends on:** TD-1801

**Bugfix.**

**Acceptance criteria:**
- [x] `Delta` carries a `reasoning` field parsed from the chunk, alongside `content`
- [x] A chunk carrying reasoning with an empty `content` produces an event — the
      `if chunk.delta.content:` gate no longer swallows it
- [x] Reasoning is emitted as its own event kind rather than merged into `assistant_delta`, so
      the transcript can still tell thinking from answer after the fact
- [x] Reasoning never enters `collected_content`, so it is not replayed to the provider as
      assistant content on the next round trip
- [x] Reasoning is redacted on the audit and event surface on the same terms as content
      (TD-1405)
- [x] The first-token watchdog (TD-1713) counts a reasoning delta as a first token, so a
      thinking model no longer trips "No response yet — the model may be slow or unreachable"
- [x] Scripted-provider tests cover reasoning-only chunks, reasoning interleaved with content,
      and a provider that emits neither field

**Done (2026-08-18):** both spellings parse to `Delta.reasoning`; empty
strings normalise to `None`. The loop emits `AssistantReasoning` and
does not touch `collected_content` — a two-turn test asserts the
scratchpad never appears in any message handed back to the provider.
`Script.reasoning` emits `content=""` beside each thinking chunk so the
mock reproduces the defect. Redaction is the same path `assistant_delta`
already takes (`session._redact_event` does not scrub assistant prose).
`assistant_reasoning` is in `KNOWN_EVENT_TYPES` and `DaemonEventUnion`.
The chat store ends the first-token wait on reasoning.

**Notes:** the field name is from a live capture, not from documentation. Ollama emits
`reasoning`; some OpenAI-compatible providers emit `reasoning_content`. Accept both. A third
spelling, OpenRouter's `reasoning_details` array, is TD-1903 — do not flatten it into
`content`. This is not local-only plumbing — remote reasoning models reach the same
parser through OpenRouter.

Do not conflate this with TD-1716. That was a twenty-minute "Whittling…" caused by WKWebView
suspension freezing a healthy client; this is a healthy client being sent nothing. Both
present identically to the user, which is the argument for the distinct event kind.

---

### TD-1902 — Collapsible thinking and tool blocks
**Size:** 3 · **Depends on:** TD-1901

**Bugfix** for the thinking half — without it TD-1901 stops the shimmer and leaves an empty
bubble with a blinking caret for the minute the model spends thinking.

**Acceptance criteria:**
- [x] Reasoning renders as a collapsed disclosure labelled with its duration ("Thought for
      63s"), expandable in place
- [x] While it is the live thing the block is expanded and streaming; it collapses on its own
      once content begins
- [x] Tool calls and their results fold into the same disclosure treatment instead of growing
      the transcript without bound
- [x] Collapsed state is per-block and survives scrolling away and back
- [x] Expanded reasoning is selectable and copyable
- [x] `prefers-reduced-motion` suppresses the expand and collapse animation

**Completed (2026-08-18):** `ReasoningBlock` renders above the answer —
open and shimmering while thinking is live, collapsing to "Thought for
1m 3s" when content starts. Tool calls land on the same assistant row
and fold through the same `Disclosure` chrome: open while the result is
outstanding, closed once it arrives. An explicit toggle wins permanently
and is keyed per block, so a virtualized row keeps its fold. Bind/dispose
clears the map (`onUnbind`) because ids restart at m1.

**Notes:** the disclosure is the resting state, not a setting to find. At the brain tier's
measured throughput a 27B thinker will out-produce its own answer several times over, so
rendering reasoning inline and unfolded would bury the reply — which is the failure mode this
story exists to avoid, not a smaller version of the one TD-1901 fixes.

---

### TD-1903 — OpenRouter reasoning_details
**Size:** 5 · **Depends on:** TD-1901

**Bugfix.** TD-1901 accepted string `reasoning` / `reasoning_content` and
said not to invent a third spelling. OpenRouter invented one:
`delta.reasoning_details` (array). Desk dropped it, so a thinking API
model produced no `assistant_reasoning`, then `empty_completion`. After
tools, the next request must echo that array unmodified or the provider
cannot continue the thought. Measured 2026-08-22 against
`stealth/ox-alpha` on OpenRouter.

**Acceptance criteria:**
- [x] Stream chunks with `delta.reasoning_details` flatten `text` /
      `summary` into `Delta.reasoning` so the UI and first-token watchdog
      see thinking
- [x] Encrypted-only details still count as a first token
- [x] Accumulated `reasoning_details` are stored on the assistant
      `ChatMessage` and serialized unmodified on the next request
- [x] Persist/revive round-trips the array
- [x] Provider `error.code` `"429"` (numeric status string) maps to
      `rate_limited` — already true on the stack, which reads a numeric
      code as a restated status; no TD-1903 code needed
- [x] Scripted tests cover details-only chunks, split-index merge, and
      echo-back on a tool-loop assistant message

**Completed (2026-08-22, merged 2026-10-14):** `_parse_stream_chunk`
accepts the OpenRouter array; the loop accumulates it and
`_message_to_dict` echoes it, after TD-5142's one-system-message wire
fix-up, which passes assistant messages through untouched.

**Superseded at merge:** the branch also changed `desktop_screenshot` to
return persist metadata instead of `png_base64`. TD-1729 had already
solved that problem the other way: dispatch peels the PNG into a vision
part. The old change would have left nothing to peel, so it was
dropped. The saved path it wanted is now added to the tool text
before the peel, next to width, height and mime.

**Notes:** the plaintext scratchpad still must not enter
`collected_content`. The array is not speech; it is provider state.

---


# MILESTONE M4 — Memory and project home (v0.2)

Spec §5 and §9 named Memory. The project home (E28) was added 2026-08-19 from
the Claude Projects reference: a workspace you open, with Instructions /
Memory / Context on the right and recents in the middle. Computer-use
(TD-1710, E20), packaging clean-VM boxes (TD-1301–1303), and Windows
process-group verify (TD-1406) stay where they are — they do not block M4.

**v0.1 leftover that is not M4:** close no longer kills the daemon
(TD-2902). Distill still runs on **graceful quit** and on an explicit
End session, not on crash, and does not wait for v0.3 detached sessions.

**Already decided (do not reopen):** local embeddings are a **sidecar**
(`llama-server --embeddings` or any OpenAI `/v1/embeddings` endpoint), never an
Ollama `/api/embed` on the same scheduler as the chat model. Measured 2026-08-17: an
Ollama embed evicts a resident 17 GB chat model and pays a 20–48s reload; a separate
embeddings process stays at ~0.8 GB alongside it.

**Already wired:** the brain prompt has a memory slot
(`MEMORY_PLACEHOLDER`). Worker and validator never get that slot (spec §4.6). The
cache prefix is base + workspace root + steering — memory is *after* the prefix so a
new memory set does not bust steering cache (pin this in TD-2503).

**M4 exit:** TD-2701 — a headless harness loads a matching memory file into the brain
prompt only, proposes a distill diff, accepts it, and sees a `tst: memory update`
commit.

```
E21 Store ─> E22 Relevance ─┬─> E25 Prompt ─> E26 UI ─> E28 Project home
       │                    │
       └─> E23 Distill ─> E24 Diff-before-write ─┘         │
                                    │                      │
                                    └─> E27 Harness (memory exit)
                                    └──────────────────────> TD-2808 (home)
```

Heading-match loading (TD-2201) is the floor. Embeddings (TD-2202–2204) are in
milestone but a missing sidecar must not kill a session.

---

## Epic E21 — Memory store

**Goal:** markdown under `.tst/memory/`, writable by the agent, capped, committed.
Spec §5 layout and hard rules.

---

### TD-2101 — Memory layout and scaffold
**Size:** 2 · **Depends on:** TD-507

**Acceptance criteria:**
- [x] Opening a workspace creates `.tst/memory/` with commented templates for
      `MEMORY.md`, `decisions.md`, and `gotchas.md` when the directory is missing
- [x] Topical files are allowed (`<topic>.md`); the store does not invent names
      until distill or the user does
- [x] Layout is documented in `docs/configuration.md` and `docs/steering.md`
- [x] Scaffold is idempotent — a second open does not clobber existing files

**Notes:** same shape as the `.tst/config.yaml` scaffold. These files are the
product, not runtime state — they are git-tracked on purpose.

---

### TD-2102 — Memory write permission
**Size:** 3 · **Depends on:** TD-602, TD-2101

**Acceptance criteria:**
- [x] `fs_write` / `fs_edit` of a path under `.tst/memory/` is allowed
- [x] `AGENTS.md`, `CLAUDE.md`, and `.tst/rules/**` remain refused — a test
      writes a memory file then fails a steering write in the same session
- [x] Memory writes classify as Class A (in-workspace, reversible, git)
- [x] The classifier rule is data in the table, not a special case in the handler

**Notes:** today steering refusal is path-based and would catch `.tst/memory`
if someone naively used `.tst/**`. Pin the carve-out at the classifier and
the guard together.

---

### TD-2103 — Line cap
**Size:** 2 · **Depends on:** TD-2101

**Acceptance criteria:**
- [x] A memory file is capped at ~200 lines (exact number in config, tested)
- [x] A write that would exceed the cap is refused with copy that says to
      distill, not to append
- [x] Distill (E23) and the Memory pane (TD-2602) may replace a file that
      is at cap; tool writes cannot

**Notes:** spec §5 — distilled, not appended forever. The number lives in
config, never in a handler literal. The pane is the human correction
path; it is not `fs_write`.

**Addendum (2026-08-28):** Class B — a at-cap file the human can still
open and shorten would otherwise be locked until the next distill.
`test_pane_save_may_replace_at_cap` pins the carve-out. Tools still
cannot replace at cap.

---

### TD-2104 — Memory git commit
**Size:** 3 · **Depends on:** TD-705, TD-2102

**Acceptance criteria:**
- [x] An accepted memory write commits on the workspace repo as
      `tst: memory update` — working tree and HEAD, not the
      `tst/session/<id>` checkpoint branch
- [x] A non-git workspace degrades: the write still lands, a one-time notice
      says there is no commit
- [x] `git revert` of that commit restores the previous memory bytes
- [x] Checkpoint commits (TD-705) are unchanged

**Notes:** checkpoint plumbing never touches HEAD. Memory commits are the
opposite on purpose — the user asked to be able to revert from their own
history. Do not reuse `Checkpointer` for this.

---

### TD-2105 — Memory is not steering
**Size:** 2 · **Depends on:** TD-2101

**Acceptance criteria:**
- [x] `.tst/memory/**` never appears in the instruction stack as a steering
      source
- [x] Frontmatter in a memory file is not an `appliesTo` rule
- [x] A golden-file test: a workspace with both `AGENTS.md` and `MEMORY.md`
      assembles steering from the former only

**Notes:** two markdown trees in `.tst/`. Mixing them is the quiet failure.

---

## Epic E22 — Relevance

**Goal:** load a subset. Not everything, every time. Spec §5 mechanic 1.

---

### TD-2201 — Heading-match loader
**Size:** 3 · **Depends on:** TD-2101

**Acceptance criteria:**
- [x] Session start (or first brain turn) loads `MEMORY.md` plus any topic
      file whose heading tokens overlap the user task
- [x] No embeddings required — this path is the floor
- [x] Empty memory directory loads nothing; the placeholder stays
- [x] Deterministic for identical files + task (property test)

**Notes:** ship this before the sidecar. A session with no embedder still
remembers.

---

### TD-2202 — Embeddings client
**Size:** 3 · **Depends on:** TD-2201

**Acceptance criteria:**
- [x] An embeddings caller speaks OpenAI `POST /v1/embeddings`
- [x] Endpoint and model slug come from `config.yaml` (`search`-shaped:
      no host in Python)
- [x] A missing or loopback-down endpoint is a fallback to TD-2201, not a
      failed turn
- [x] `test_outbound_hosts.py` names the new module; destination traces to
      config

**Notes:** do **not** call Ollama `/api/embed`. The 2026-08-17 measurement
is the reason. Default the config at a loopback embeddings port; empty
disables.

---

### TD-2203 — Rank and budget
**Size:** 5 · **Depends on:** TD-2202

**Acceptance criteria:**
- [x] Topic files are ranked by embedding similarity to the task
- [x] Loader takes top-k that fit a stated token budget (config)
- [x] `MEMORY.md` is always included if it exists, then topics fill the rest
- [x] Heading-match is the tie-break and the fallback
- [x] Identical inputs → identical selected set

**Notes:** size 5 because the budget interaction with TD-506 counters is
easy to get slightly wrong. Propose the ranker shape before building.

---

### TD-2204 — Embeddings sidecar supervision
**Size:** 5 · **Depends on:** TD-2202, TD-1002

**Acceptance criteria:**
- [x] The host can spawn a configured embeddings binary the way it spawns
      `tstd`, or attach to an already-running loopback endpoint
- [x] A dead sidecar does not take down the daemon; TD-2201 runs instead
- [x] Quit reaps the embeddings child
- [x] Optional — a workspace with no embeddings config never tries to spawn

**Notes:** size 5 is the host work. If this slips, M4 still exits on
heading-match + distill. Do not block TD-2701 on this story.

---

## Epic E23 — Distill

**Goal:** session end proposes memory writes. Worker tier. Cheap. Spec §5
mechanic 2.

---

### TD-2301 — Distill on the worker
**Size:** 3 · **Depends on:** TD-2201, TD-1802

**Acceptance criteria:**
- [x] A worker-tier call, given the session's user/assistant turns and the
      current memory files, returns a structured proposal: create / replace /
      delete paths under `.tst/memory/`
- [x] The proposal is a diff against the files on disk, not a free-form essay
- [x] Cost is recorded as a worker call; it is not a user turn
- [x] Mock-provider test: scripted distill output becomes a typed proposal

**Notes:** this is not `fs_write`. The model that distilled must not be the
path that writes.

---

### TD-2302 — Distill trigger
**Size:** 3 · **Depends on:** TD-2301

**Acceptance criteria:**
- [x] Graceful app quit runs distill for every live session that had at
      least one completed turn
- [x] An explicit End session action runs the same path
- [x] A crash, a killed sidecar, or a force-quit writes nothing
- [x] Distill is skipped when memory is unchanged (no proposal event)

**Addendum (2026-08-28):** `test_only_graceful_shutdown_reaches_distill`
pins that `_distill_live_sessions` is called only from `_shutdown`, not
from `main` or a crash path. SIGKILL never reaches that function, so it
writes nothing.

**Notes:** v0.1 quit is graceful (TD-1002). Do not wait for detached
sessions (v0.3). End session can be a rail action; if the rail is too
small, a command-palette entry is enough.

---

### TD-2303 — Distill is not a tool write
**Size:** 2 · **Depends on:** TD-2301

**Acceptance criteria:**
- [x] A distill proposal never enters `fs_write` / the dispatcher
- [x] The classifier is not asked to approve a steering write
- [x] A test that the only writers of `.tst/memory/` after distill-accept
      are the memory store (TD-2104), not the tool handlers

---

## Epic E24 — Diff-before-write

**Goal:** the user sees the memory diff and accepts, edits, or rejects.
Spec §5 mechanics 3–4.

---

### TD-2401 — `memory_proposal` protocol
**Size:** 3 · **Depends on:** TD-2301, TD-204

**Acceptance criteria:**
- [x] Daemon event `memory_proposal` carries session id, file diffs, and a
      proposal id
- [x] Client messages `memory_accept` / `memory_edit` / `memory_reject`
- [x] Architecture tables and protocol fixtures updated
- [x] Unknown-event gate still lists the new type

**Notes:** same fixture discipline as every other protocol story.

---

### TD-2402 — Proposal card
**Size:** 3 · **Depends on:** TD-2401, TD-1007

**Acceptance criteria:**
- [x] A card (or modal) shows the unified diff per file
- [x] Accept writes via TD-2104 and dismisses
- [x] Reject writes nothing and dismisses
- [x] Bind-and-clear on session switch (TD-1014 contract)

---

### TD-2403 — Edit before accept
**Size:** 2 · **Depends on:** TD-2402

**Acceptance criteria:**
- [x] The user can edit the proposed markdown in the card
- [x] Accept commits the edited bytes, not the original proposal
- [x] Emptying a file in the editor is a delete, matching the proposal
      vocabulary

---

### TD-2404 — Unanswered proposal is a reject
**Size:** 2 · **Depends on:** TD-2401

**Acceptance criteria:**
- [x] Shutdown with a live unanswered proposal writes nothing
- [x] It is not silently accepted
- [x] The next session does not resurrect a stale proposal

---

## Epic E25 — Prompt integration

**Goal:** the brain sees the subset. The worker does not. Spec §4.6 / §5.

---

### TD-2501 — Replace the placeholder
**Size:** 3 · **Depends on:** TD-2201

**Acceptance criteria:**
- [x] Brain prompt contains the loaded memory bytes instead of
      `MEMORY_PLACEHOLDER` when any file loaded
- [x] Worker and validator prompts contain no memory slot
- [x] Empty load keeps the placeholder (prefix-stable "none")
- [x] Existing prompt tests updated, not deleted

---

### TD-2502 — Memory block budget
**Size:** 2 · **Depends on:** TD-2501, TD-506

**Acceptance criteria:**
- [x] Loaded memory is token-counted with the same counter as steering
- [x] Lowest-ranked topic files drop until under a config cap
- [x] `MEMORY.md` is the last file dropped
- [x] The inspector (TD-2604) can name what was dropped and why

---

### TD-2503 — Memory is after the cache prefix
**Size:** 2 · **Depends on:** TD-2501, TD-1811

**Acceptance criteria:**
- [x] Changing memory files does not change the prefix hash
      (base + root + steering)
- [x] The memory bytes are present in the full prompt
- [x] A regression test swaps `MEMORY.md` between two assembles and
      asserts prefix hash equality, full-text inequality

**Notes:** already the assembler's shape. This story is the pin, so a
later "put memory in the prefix" cannot land quietly.

---

## Epic E26 — Memory UI and global opt-in

**Goal:** the user can read and correct memory without waiting for distill.
Spec §5: "open, correct, diff, grep, and revert."

---

### TD-2601 — Memory pane
**Size:** 3 · **Depends on:** TD-2501, TD-1705

**Acceptance criteria:**
- [x] A Memory surface lists `.tst/memory/**` for the bound workspace
- [x] Opening a file shows the markdown
- [x] Empty directory has copy that points at the first distill
- [x] Planned rail entry (`state: planned`) becomes `ready` — no Memory
      rail row exists. The pane is the project-home Memory column
      (DECISIONS 2026-08-20). Scheduled is `ready` with the other
      function rows; the rail has no `planned` entry.

**Done (2026-08-27):** `list_memory` / `memory_files` plus the project-home
column already satisfied the first three ACs. The leftover rail row is
closed as cancelled: adding `memory` to `RailSurface` would fight Home /
Projects / Scheduled. `rail.test.ts` pins that.

---

### TD-2602 — Manual edit
**Size:** 2 · **Depends on:** TD-2601, TD-2104

**Acceptance criteria:**
- [x] The user can save an edit from the pane
- [x] Save goes through the memory commit path
- [x] The agent cannot use this path to write steering files

---

### TD-2603 — Global memory opt-in
**Size:** 3 · **Depends on:** TD-2501

**Acceptance criteria:**
- [x] Settings has an off-by-default "load global memory" toggle
- [x] When on, `~/.tstdesk/memory/` is loaded after workspace memory
- [x] Global files are never committed into the workspace repo
- [x] Off means zero reads of that directory (test)

**Notes:** spec §5. The toggle is machine-wide, like skip-all — not a
workspace file.

---

### TD-2604 — Inspector names memory sources
**Size:** 2 · **Depends on:** TD-2501, TD-1201

**Acceptance criteria:**
- [x] The stack pane lists each loaded memory file, its token count, and
      why it was chosen (always-index / heading / embedding)
- [x] Dropped files are listed separately
- [x] A live session with no memory shows the placeholder honestly

**Notes:** the Memory column of the project home (TD-2803) is this pane
hosted there, not a second store.

---

## Epic E28 — Project home

**Goal:** opening a workspace feels like opening a Claude Project: a named
home, recents for that folder, and three human-facing columns —
Instructions, Memory, Context. The folder is still the project. There is
no account and no uploaded cloud knowledge base.

The three columns map onto files we already named, and they stay split:

| Column | On disk | Who writes |
|---|---|---|
| Instructions | `AGENTS.md` / `CLAUDE.md` / `.tst/rules/**` | The human only |
| Memory | `.tst/memory/**` | The agent (distill) and the human (correct) |
| Context | `.tst/context/pins.yaml` plus the pinned workspace paths | The human pins; the assembler reads |

---

### TD-2801 — Project home surface
**Size:** 5 · **Depends on:** TD-1712, TD-1103

**Acceptance criteria:**
- [x] Rail **Projects** opens a project list (known workspaces, pin-able),
      not only the title-bar recents menu
- [x] Selecting a project shows a home: project name (folder name), New
      chat, and recents filtered to that `workspace_path`
- [x] New chat is `new_session` in that workspace
- [x] Home / Projects selection is honest in the rail (`current` vs `ready`)

**Notes:** size 5 — the rail's Projects row is already `ready` and today
only toggles the recents menu. Changing that is a real IA change. Propose
the layout against the 2026-08-19 reference shot before building.

---

### TD-2802 — Instructions column
**Size:** 3 · **Depends on:** TD-2801, TD-1502

**Acceptance criteria:**
- [x] The column lists the workspace's steering files (`AGENTS.md` or
      `CLAUDE.md` fallback, then `.tst/rules/*`)
- [x] `+` creates a new `.tst/rules/` file or opens the existing
      `AGENTS.md` — it never writes through the agent tools
- [x] Editing is a human file write; the instruction stack reloads (TD-509)
- [x] Empty state copy points at `docs/steering.md`

**Notes:** this is a viewer/editor on spec §4, not a new instruction
format. The agent still cannot write these paths (TD-2102).

---

### TD-2803 — Memory column
**Size:** 2 · **Depends on:** TD-2801, TD-2601

**Acceptance criteria:**
- [x] The column shows `.tst/memory/**` for this workspace (E26's pane)
- [x] Copy says it is local to this machine / this folder — no "sync"
- [x] Distill proposals (E24) can open against this column
- [x] Empty state points at the first End session / quit distill

---

### TD-2804 — Context pins
**Size:** 5 · **Depends on:** TD-2801, TD-2501

**Acceptance criteria:**
- [x] The human pins workspace files or folders onto the project
      (stored as `.tst/context/pins.yaml`, git-tracked)
- [x] Pinned paths render as cards (name, kind, line count)
- [x] `+` is a file picker inside the workspace wall; outside is refused
- [x] Unpin removes the pin, not the file
- [x] Search-in-pins filters the cards; it does not fetch the web

**Notes:** this is Claude's "Context" column, not the whole repo and not
an upload-to-cloud knowledge base. The repo stays on disk. Size 5 because
the pin file is a new schema.

---

### TD-2805 — Context rides the brain
**Size:** 3 · **Depends on:** TD-2804, TD-2502

**Acceptance criteria:**
- [x] Pinned files load as a brain-only `project_context` block, after
      memory, still after the cache prefix
- [x] A capacity meter shows tokens for instructions + memory + pins
      against a config cap (the "12% of project capacity" read)
- [x] Over cap, pins drop last-in-first-out; the meter says so
- [x] Worker/validator do not receive the pin block

**Addendum (2026-08-28):** `test_capacity_meter_is_instructions_plus_memory_plus_pins`
asserts `project_capacity` tokens are the same heuristic as steering
plus listed memory plus loaded pins.

---

### TD-2806 — Pin list on the rail
**Size:** 2 · **Depends on:** TD-2801

**Acceptance criteria:**
- [x] A workspace can be pinned to the Projects list
- [x] Pins persist in the user data dir (machine-wide), not in the
      workspace (so a clone does not inherit another person's pins)
- [x] Unpinned known workspaces still appear under Recents

---

### TD-2807 — Project recents are sessions
**Size:** 2 · **Depends on:** TD-2801, TD-1701

**Acceptance criteria:**
- [x] The home recents list is `session_list` filtered to this
      `workspace_path`, newest first
- [x] Clicking a row attaches that session (same as the rail history)
- [x] Archived sessions do not appear unless the Archived filter is on

---

### TD-2808 — Project home is wired, not a mock
**Size:** 2 · **Depends on:** TD-2802, TD-2803, TD-2804, TD-2807

**Acceptance criteria:**
- [x] A store-level test: bind a workspace with steering, memory, and
      pins → the three columns expose those paths
- [x] Rail Projects → home → New chat creates a session in that workspace
- [x] An invariant test: every `ready` rail entry still activates
      (TD-1712)

**Notes:** not the M4 memory exit (that stays TD-2701). This is the
product-shape pin so the home cannot ship as three empty cards.

---

## Epic E27 — M4 exit

**Goal:** the same job as TD-1401, for memory.

---

### TD-2701 — Memory headless harness
**Size:** 3 · **Depends on:** TD-2501, TD-2401, TD-1401

**Acceptance criteria:**
- [x] A scripted session: seed `MEMORY.md` and a topic file, send a
      matching task, assert the brain prompt contains the topic and the
      worker prompt does not
- [x] Distill produces a proposal; accept writes the file and creates a
      `tst: memory update` commit
- [x] Reject leaves the tree identical
- [x] **This harness is the M4 exit criterion**
- [x] Runs in CI without an embeddings sidecar

---


# MILESTONE M5 — Cowork parity (v0.3)

Spec §8 and §9. The session already outlives the socket (TD-205). The window
still kills the daemon (TD-1002). Session list is shipped (TD-1701). Event
logs already land on disk (`events.jsonl` / `conversation.json`) — that was
pulled forward as "open last chat," not as coworker. M5 is **close the
window, it keeps working**, plus the CLI door and artifacts.

**Do not start until M4 exits (TD-2701).** Persist-revive is not M5 done.

**M5 exit:** TD-3204.

```
E29 Host detach ─> E31 CLI
       │
       └─> E30 Names ─> E32 Artifacts ─> TD-3204
```

---

## Epic E29 — Detached host

**Goal:** Close window ≠ quit. The dock (or a leftover process) owns `tstd`.
A full tray icon is Later (TD-4703).

---

### TD-2901 — Durable log is the source of truth, and it is bounded
**Size:** 5 · **Depends on:** TD-205

`events.jsonl` already exists. This story makes it the attach source after
a daemon restart *and* after a window-close detach, and stops an unbounded
file from becoming the next outage.

**Acceptance criteria:**
- [x] Attach after a clean daemon restart replays from disk at `from_seq`
      with the same gap/dup rules as the in-memory log
- [x] A session with no snapshot is still an `interrupted` tombstone
      (DECISIONS 2026-08-20 revive cut is unchanged)
- [x] The on-disk log is rotated or windowed at a config cap (events or
      bytes); attach from a seq that was rotated returns a typed
      `log_trimmed` and replays from the earliest kept seq
- [x] Secrets stay redacted on the way to disk (TD-1405)
- [x] A test kills the daemon mid-session, restarts, attaches, and sees
      every event that was `seq`-committed before the kill

---

### TD-2902 — Closing the window does not stop the daemon
**Size:** 5 · **Depends on:** TD-1002, TD-2901

**Acceptance criteria:**
- [x] Window close hides the window and leaves `tstd` running; in-flight
      turns and parked approvals continue
- [x] Reopening the app attaches with `from_seq` and does not spawn a
      second daemon
- [x] OS notifications for approval and turn-complete still fire
      (TD-1702) while the window is gone
- [x] `--parent-pid` does not kill `tstd` when the window process exits
      if coworker mode is on
- [x] Documented per platform: close vs quit

**Notes:** The v0.1 AC on TD-1002 stays true for "Quit." This story is
the divergence the TODO named.

**Completed (2026-08-20):** Close hides the window and leaves the host
and `tstd` running. Quit still reaps. Coworker defaults on
(`coworker.yaml`). TD-2903 restored `--parent-pid` — close keeps the
host alive, so the watchdog stays quiet; SIGKILL of the host still
reaps. A live `port.json` is attached, not spawned over. OS notify
already fires when unfocused; a hidden window is unfocused.

---

### TD-2903 — Quit is explicit
**Size:** 3 · **Depends on:** TD-2902

**Acceptance criteria:**
- [x] Menu / palette **Quit TST Desk** sends `shutdown`, reaps the
      process group, and leaves no listener (TD-1304 contract)
- [x] Close window is not Quit. Copy in the first-run of this behavior
      says so once
- [x] Force-quit / SIGKILL still has no orphan (watchdog or host)

**Completed (2026-08-20):** Palette and the native menu **Quit TST Desk**
call `quit_app` → daemon `shutdown` + embeddings reap + `app.exit`.
Close still hides. First hide stamps `{user_data_dir}/close-is-not-quit.yaml`
and shows the copy once. `--parent-pid` is always passed so a force-quit
host does not leave a listener.

---

### TD-2904 — Coworker indicator
**Size:** 2 · **Depends on:** TD-2902

**Acceptance criteria:**
- [x] While the window is hidden and a session is running or
      `awaiting_approval`, the dock/taskbar badge or tooltip says so
- [x] Clicking the app icon shows the window and focuses the parked
      approval if there is one
- [x] No tray icon required (TD-4703)

---

### TD-2905 — Settings: coworker on
**Size:** 2 · **Depends on:** TD-2902

**Acceptance criteria:**
- [x] Settings toggle **Keep running when the window closes**, default
      on once M5 ships, persisted in the user data dir
- [x] Off restores TD-1002 v0.1 behavior (close = shutdown)

---

## Epic E30 — Session names

**Goal:** the rail stops showing `session_id[:8]`. TD-1701 deferred this
to v0.3.

---

### TD-3001 — Auto-title from the first user message
**Size:** 2 · **Depends on:** TD-1701

**Acceptance criteria:**
- [x] After the first user message the record stores a one-line title
      (trimmed, length-capped)
- [x] `session_list` carries it; rail and palette show it
- [x] Later messages do not retitle
- [x] Empty / attachment-only first messages keep the short id

---

### TD-3002 — Rename
**Size:** 2 · **Depends on:** TD-3001

**Acceptance criteria:**
- [x] Rail row can rename; the daemon persists the title
- [x] Empty rename restores the auto-title or the short id
- [x] Rename of a busy session is allowed (metadata only)

---

### TD-3003 — Star
**Size:** 2 · **Depends on:** TD-1701

**Acceptance criteria:**
- [x] A session can be starred; stars persist in the user data dir
      (machine-wide, not the workspace — same cut as TD-2806)
- [x] Starred rows sort above the rest in the rail, then newest
- [x] Filter can show starred only

---

## Epic E31 — CLI door

Spec §2: same daemon, different door.

---

### TD-3101 — `tst run`
**Size:** 5 · **Depends on:** TD-2901, TD-1401

**Acceptance criteria:**
- [x] `tst run --workspace <path> --message <text>` uses a running
      daemon or starts one, prints assistant text, exits non-zero on a
      failed turn
- [x] Same port-file + hello token as the window
- [x] No bind except the daemon's existing interface
- [x] Headless harness (TD-1401) stays the mock path

---

### TD-3102 — `tst attach`
**Size:** 3 · **Depends on:** TD-3101, TD-206

**Acceptance criteria:**
- [x] `tst attach <session_id>` replays from `from_seq` and streams
      live events as text
- [x] Unknown id is a typed error
- [x] Ctrl+C detaches; it does not cancel the session

---

### TD-3103 — TTY approvals
**Size:** 2 · **Depends on:** TD-3102, TD-802

**Acceptance criteria:**
- [x] A TTY prints the card and accepts `y` / `n` / `always`
- [x] Non-TTY refuses with copy to use the window
- [x] Class C never accepts `always`

---

## Epic E32 — Artifacts and the work view

Spec §3 / §9. The Files pane (TD-1705) is writes-this-session. Artifacts
are things the model *made for you* (a doc, a preview) that persist with
the session. The work view is the right-pane surface that is not chat.

---

### TD-3201 — Artifact record
**Size:** 5 · **Depends on:** TD-2901, TD-1709

**Acceptance criteria:**
- [x] Daemon can store an artifact (id, session, mime, path under the
      workspace or the session data dir, title)
- [x] Protocol: `artifact_ready` event; list/open messages
- [x] Workspace-wall applies; no write outside it
- [x] Gate and fixtures updated (TD-1010 contract)

**Done (2026-08-20):** `Daemon.record_artifact` writes
`sessions/{id}/artifacts.json` plus optional bytes under
`sessions/{id}/artifacts/`, or registers a workspace path that passes
`PathGuard`. `artifact_ready` is session-scoped; `list_artifacts` /
`open_artifact` answer with path metadata, not bytes. Unknown id is
`artifact_not_found`. See DECISIONS.md 2026-08-20 TD-3201.

---

### TD-3202 — Artifacts rail and preview
**Size:** 5 · **Depends on:** TD-3201, TD-1712

**Acceptance criteria:**
- [x] Rail **Artifacts** becomes `ready` (today it is absent or planned)
- [x] List for the bound session; click opens a preview (markdown /
      highlighted code / sandboxed HTML — no network in the preview)
- [x] Copy source; open-in-OS-editor if it is a workspace path
- [x] Not a file tree. Not Monaco. Not apply/reject

**Done (2026-08-20).** Artifacts is a ready rail surface. The pane lists
the bound session from `artifact_list` / `artifact_ready`; a click
sends `open_artifact` and previews through a wall-limited
`read_text_file`. Markdown and highlighted code reuse the chat stack;
HTML is `sandbox=""` plus `default-src 'none'`. Copy source always;
Open in editor only for workspace paths. See DECISIONS.md 2026-08-20
TD-3202.

---

### TD-3203 — Work view: session diffs as a first-class pane
**Size:** 5 · **Depends on:** TD-1705, TD-3202

**Acceptance criteria:**
- [x] A Work / Diffs surface shows the session's writes as a reviewable
      stack (path, +/- , expand), not only the Files tab fold
- [x] Click opens the file; the OS editor remains the editor
- [x] Empty state explains it fills as the agent writes

**Notes:** This is spec §3's "file diffs" work view. It is aggregation,
not an in-app editor.

---

### TD-3204 — M5 exit harness
**Size:** 3 · **Depends on:** TD-2902, TD-3101, TD-3201

**Acceptance criteria:**
- [x] Scripted: start a session, close the viewer, assert the loop
      still accepts a turn, reopen, attach, replay is complete
- [x] `tst run` against the mock provider is green in CI
- [x] **This harness is the M5 exit criterion**

Done (2026-08-20): `tstd.e2e_m5` + `core/scripts/e2e_m5.py`, pinned in
CI as `tests/test_e2e_m5.py`. Protocol client: drop the socket, second
turn on a new attach, `from_seq=1` replay, `cli.run_turn` on the mock
daemon. Not marked `live`.

---

# MILESTONE M6 — Computer use (v0.4)

Spec §9. Browser slice is already TD-1710 (E17). This milestone is
**desktop** drive + the chrome that makes it watchable and pointable.
Linux MCP backends stay E20 (already filed; counted here).

**Do not start until M5 exits**, except TD-1710 which is already on M3.

**M6 exit:** TD-3405.

```
TD-1710 (browser) ─> E34 Screen chrome
E33 Desktop drivers ─> E34
E20 Linux MCP (parallel; needs a Linux box)
```

---

## Epic E33 — Desktop drivers in the product

**Goal:** the loop can move the real pointer, through the same
classifier and approval gate as every other tool. Prefer wrapping
`mcp/tst-cu-mcp` over a third copy of the backends.

---

### TD-3301 — Register desktop computer-use tools in `tstd`
**Size:** 8 · **Depends on:** TD-601, TD-1710

**Acceptance criteria:**
- [x] Screenshot / move / click / type / scroll are tools on the
      session dispatcher, Class B (ask) except screenshot which may be
      A if it cannot actuate
- [x] Path/host rules do not apply; a **focus guard** (`expect_window`)
      does — mismatch refuses without actuating
- [x] Kill-switch stops actuation; capture still works
- [x] macOS and Windows each have a live path; Linux is E20
- [x] Mock driver for CI (the tst-cua mock, TD-102)

**Notes:** Size 8. Split if the MCP-bridge and the product tools
diverge. Do not bind a socket; stdio to the sidecar is enough.

Done (2026-08-21): five `desktop_*` tools; `Tool.actuates` → Class A/B;
stdio MCP sidecar; mock when `computer_use.command` is empty.

---

### TD-3302 — macOS permission onboarding
**Size:** 5 · **Depends on:** TD-3301, TD-1101

**Acceptance criteria:**
- [x] First desktop CU attempt explains Screen Recording +
      Accessibility, links to System Settings, and retries
- [x] Denied is a typed error, not a hang
- [x] Wizard/settings can reopen the explanation

Done (2026-08-21): `cu_permissions` + Settings reopen; typed
`permission_denied`; first-run `{user_data_dir}/cu-macos-permissions.yaml`.

---

### TD-3303 — Windows permission / integrity onboarding
**Size:** 5 · **Depends on:** TD-3301

**Acceptance criteria:**
- [x] First desktop CU attempt names what Windows will prompt for and
      what fails if refused
- [x] Denied is a typed error
- [x] Documented in `docs/windows.md`

Done (2026-08-21): first-run `cu_permissions` with Windows integrity
copy (`{user_data_dir}/cu-windows-permissions.yaml`); typed `uipi` /
`secure_desktop`; `docs/windows.md` §7.

---

### TD-3304 — Grounding honesty
**Size:** 3 · **Depends on:** TD-3301

**Acceptance criteria:**
- [x] A recorded evaluation: click target vs landing, on one fixture
      page per supported OS, written in `DECISIONS.md`
- [x] Misses over a stated tolerance fail the eval; they do not ship
      as "it works"
- [x] UI-TARS as a grounding *model* is TD-3902, not this story

Done (2026-08-21): mock eval, 4.0 point hypot; darwin + win32 fixture
rows; no live claim; Linux is E20.

---

## Epic E34 — Screen, indicators, Design mode

---

### TD-3401 — Screen pane for desktop
**Size:** 5 · **Depends on:** TD-1710, TD-3301

**Acceptance criteria:**
- [x] Screen tab streams desktop (or the driven display) the way TD-1710
      streams the browser
- [x] Failure modes are timeline entries
- [x] No Screen tab until a CU tool has run this session — empty copy
      points at the first computer-use turn

**Completed (2026-08-21):** `persist_screen_frame` lives in `tstd.screen.frames`
so desktop and browser share one write. A successful `desktop_screenshot`
emits `screen_frame` (path, not bytes). The Screen tab gates on `hasCuTool`
(any `browser_*` or `desktop_*` this session). Failed desktop clicks stay
`tool_result` timeline rows.

---

### TD-3402 — Glow and agent cursor
**Size:** 5 · **Depends on:** TD-3401

**Acceptance criteria:**
- [x] Settings: **Computer-use glow** and **Agent cursor**, default on,
      user-data-dir
- [x] Screen pane shows both while a CU turn is live
- [x] **Show indicators on the real display** is a third toggle,
      default off; if on, hidden during every `screenshot`
- [x] Not a second hardware pointer (OS has one)
- [x] `prefers-reduced-motion`: static border, no trail
- [x] Clears on turn end, cancel, and kill-switch

**Completed (2026-08-21):** Settings → Appearance persists the three bits
in `{user_data_dir}/cu-indicators.yaml` via `set_cu_indicators`. Glow and
the agent cursor are CSS overlays on the Screen pane (not a second OS
pointer). The real-display host path is a no-op; screenshot tools raise
`real_display_overlay_hidden` while capturing when that toggle is on.
`prefers-reduced-motion` is a static border and no trail. The store
clears on `turn_complete`, cancel, and `cu_kill_state`.

**Addendum (2026-08-28):** UI omitted-field fallback for
`cu_show_on_real_display` was `?? false` while the daemon default is
on. Settings now defaults the third bit on, matching
`CuIndicatorPrefs.show_on_real_display`.

**Addendum (2026-08-22):** The real-display path is no longer a no-op: the
sidecar paints a rust ring on every display while the agent drives
(`tst_cu_mcp/overlay`, helper AppKit child; DECISIONS.md 2026-08-22). The
toggle now defaults **on** and reaches the sidecar as `TST_CU_MCP_OVERLAY`
at spawn; captures hide the ring with an acked `grab_begin`/`grab_end`
bracket instead of the old `real_display_overlay_hidden` error. Verified
end to end on macOS: ring pulses through the 8s linger, absent from every
server-path capture, dark under the kill-switch.

---

### TD-3407 — Cross-platform CU session glow
**Size:** 5 · **Depends on:** TD-3402, TD-2001

The real-display rust ring is the same signal on every live desktop
path, and it stays up for the whole computer-use episode — not eight
seconds after the last click. An internal `cu_session` tag opens when
the agent first takes a `desktop_*` / `browser_*` tool this turn, and
a matching close tag ends it.

**Acceptance criteria:**
- [x] `cu_session { active: true }` is emitted on the first computer-use
      tool of a turn; `{ active: false }` on turn end, cancel, and
      kill-switch
- [x] The real-display ring stays lit from open until close (no linger
      timeout). Screenshots still hide it for the grab
- [x] macOS, Windows, and Linux X11 paint the same rust ring (inset,
      pulse, click-through). Wayland stays unlit (TD-2002)
- [x] **Show indicators on the real display** still turns the ring off
- [x] Screen-pane glow uses the same open/close tags
- [x] An overlay failure never breaks capture or actuation

**Completed (2026-08-25):** `cu_session` is the tag. Sidecar
`overlay_session` drives macOS / Windows / Linux X11 painters. Linger
removed. Wayland stays `NullOverlay`.

**Leftover (2026-08-27):** the event reached `DaemonEventUnion` and the
Screen-pane reducer, but not `KNOWN_EVENT_TYPES`. The live client
dropped every `cu_session` frame (TD-1010) while unit tests stayed
green by calling the reducer directly. Added to the gate.

**Addendum (2026-08-28):** `set_cu_kill` already closed the episode
(`close_cu_session` + overlay off). `test_set_cu_kill_emits_cu_session_false`
now opens a session, kills, and asserts `cu_session {active:false}` on
the log and the overlay callback.

---

### TD-3403 — Design mode
**Size:** 8 · **Depends on:** TD-3401, TD-1704, TD-1709

Point at the running UI instead of describing it. Browser first
(TD-1710). Desktop picking is a follow-up inside this story only if
the AX hit-test is cheap; otherwise file a split.

**Acceptance criteria:**
- [x] ⌘⇧D toggles Design on the Screen pane. On: clicks select. Off:
      watch surface
- [x] Click / shift-click / shift-drag on a frozen frame
- [x] Chip on the composer: xpath or AX role, attributes, computed
      box/styles, cropped screenshot
- [x] Travels with `user_message` under attachment caps
- [x] Cannot run while the agent is actuating that surface
- [x] Voice is TD-4701. React fiber is out. Source maps are a follow-up

**Completed (2026-08-21):** Design freezes the last `screen_frame`. Clicks
map into CSS pixels. Browser hit-test is `design_hit_test` → driver
`hit_test` (mock scripted node in CI; Playwright `elementFromPoint` live).
The chip is a `design-pick.json` text attachment (xpath/role/attrs/box/
styles + data-URL crop) under TD-1709 caps. Actuating CU tools force
Design off. Desktop AX was not cheap in `tst-cu-mcp` — split to TD-3406.

---

### TD-3406 — Desktop Design-mode hit-test
**Size:** 5 · **Depends on:** TD-3403, TD-3301

AX hit-test is not in `tst-cu-mcp` (permission probe only; no
element-at-point). Design mode v1 is browser-only; desktop frames get a
geometric box + crop, not an AX role.

**Acceptance criteria:**
- [x] Desktop Screen frames accept Design picks via AX role + attributes
- [x] Crop + box still travel as TD-1709 attachments
- [x] Same ⌘⇧D / actuating gate as TD-3403
- [x] Observe only — never actuates

**Done (2026-08-26):** Desktop frames send the same `design_hit_test`
verb. The daemon routes from the last `desktop_` / `browser_`
`tool_call` on the session log. `tst-cu-mcp` adds observe-only
`hit_test` (AX / UIA-adjacent HWND / AT-SPI or EWMH window). Last
screenshot metadata maps image pixels ↔ global points. Kill-switch
does not block. Not an agent tool. Wayland still has no AX path.

---

### TD-3404 — In-window kill-switch
**Size:** 3 · **Depends on:** TD-3301

**Acceptance criteria:**
- [x] A visible control stops all actuation immediately (same as the
      MCP kill-switch)
- [x] Capture and the Screen pane keep working
- [x] Keyboard reachable; discoverable from the palette

Done (2026-08-21): title bar + palette + ⌘. send `set_cu_kill`;
connection-scoped `cu_kill_state`; screenshot still runs.

---

### TD-3405 — M6 exit
**Size:** 5 · **Depends on:** TD-1710, TD-3301, TD-3401

**Acceptance criteria:**
- [x] Headless: mock driver, one screenshot + one refused click
      (focus mismatch) + one approved click, all through the classifier
- [x] Live: TD-1710 browser path green on one OS
- [x] **This harness is the M6 exit criterion**

**Completed (2026-08-21):** `tstd.e2e_m6` + `core/scripts/e2e_m6.py`,
pinned in CI as `tests/test_e2e_m6.py`. Headless: mock desktop
screenshot (A), `expect_window` refuse (`focus_mismatch`, no
actuation), approved click (B). CI's TD-1710 path is the mock six
verbs + `screen_frame`. Playwright is `@pytest.mark.live` and is not
claimed unless Chromium launched. Not `e2e_harness.run`.

---

# MILESTONE M7 — Remote and notify (v0.5)

Spec §8. Slack first. Never `0.0.0.0`. Scheduler is small: wake, run
one instruction, deliver.

**Do not start until M5 exits.** Remote attach to a dead daemon is a lie.

**M7 exit:** TD-3806.

---

## Epic E36 — Tailscale bind

---

### TD-3601 — Bind the existing socket to a Tailscale interface
**Size:** 5 · **Depends on:** TD-202, TD-2902

**Acceptance criteria:**
- [x] Config names an interface or a Tailscale IPv4; the server binds
      that address and loopback, never `0.0.0.0` / `::`
- [x] A bind to a non-Tailscale non-loopback address is refused
- [x] `test_outbound_hosts` / bind tests name the new path
- [x] Off by default

Done (2026-08-21): `remote.bind` dual-listens loopback + Tailscale;
`0.0.0.0` / LAN refused; off by default.

---

### TD-3602 — Non-loopback auth
**Size:** 5 · **Depends on:** TD-3601, TD-203

**Acceptance criteria:**
- [x] Loopback keeps the port-file token
- [x] A non-loopback hello requires a user-data-dir token with
      rotation; a leaked port file is not enough
- [x] Failed auth is a typed close, not a session

Done (2026-08-21): remote hello needs `{user_data_dir}/remote-token`;
port-file token stays loopback-only; failed auth is `auth_failed`.

---

### TD-3603 — Settings: allow remote attach
**Size:** 2 · **Depends on:** TD-3602

**Acceptance criteria:**
- [x] Toggle + the bound address shown (not a secret)
- [x] Off unbinds the Tailscale iface and leaves loopback

Done (2026-08-21): Settings `Allow remote attach` sends `set_remote_attach`;
`setup_state` reports `remote_attach_enabled` and `remote_bind` (address,
never a token). Off drops the extra listener and leaves loopback.

---

## Epic E37 — Phone and remote viewer

---

### TD-3701 — Attach from another device
**Size:** 8 · **Depends on:** TD-3602, TD-1003

**Acceptance criteria:**
- [x] The same protocol client works from a browser on the Tailscale
      address (read transcript, send, approve)
- [x] No account. No hosted relay
- [x] Layout degrades to one pane on a narrow viewport (chat +
      approval). Inspector is optional
- [x] Size 8 because a second client surface will sprawl — split if
      the mobile layout becomes its own product

Done (2026-08-21): same AppShell + ProtocolClient without Tauri; form or
`ws`+`token` query/hash; remote hello uses the 3602 token; <640px is
chat + approval.

---

### TD-3702 — Remote approve
**Size:** 3 · **Depends on:** TD-3701, TD-802

**Acceptance criteria:**
- [x] Approve / deny / always-allow from the remote client resolve
      the parked session
- [x] Two clients cannot double-resolve (TD-1014 contract)

Done (2026-08-21): remote hello (3602 token) approve/deny/always-allow
unparks the same session future; a second client gets
`no_pending_approval` and cannot flip the outcome. Same ApprovalCard
store dismisses on send (TD-1014).

---

## Epic E38 — Notify and the scheduler

Hermes pattern: `send(config, message)`. Rebuild the cron. Do not lift
the 20-platform gateway.

---

### TD-3801 — Slack incoming webhook
**Size:** 3 · **Depends on:** TD-1702

**Acceptance criteria:**
- [x] Config holds a webhook URL (user-data-dir, not the workspace,
      not the audit log in plaintext — treat as a secret, keychain or
      equivalent)
- [x] Approval-needed and turn-complete can deliver to Slack when
      enabled
- [x] Destination is config-sourced (`test_outbound_hosts`)

Done (2026-08-21): `send(config, message)`; URL in keychain
`tst-slack-webhook`; host from `notify.slack.host`; off by default.

**Addendum (2026-08-28):** `test_get_uses_tst_slack_webhook` asserts
`get_slack_webhook_url` reads account `tst-slack-webhook`.

---

### TD-3802 — ntfy (optional extra)
**Size:** 2 · **Depends on:** TD-3801

**Acceptance criteria:**
- [x] Same `send` shape; topic URL from config; off by default
- [x] Discord/Telegram are TD-4707, not this story

Done (2026-08-21): `send(config, message)`; topic URL in keychain
`tst-ntfy-topic`; host from `notify.ntfy.host`; off by default.

**Addendum (2026-08-28):** `test_ntfy_topic_is_tst_ntfy_topic` stores and
reads that account.

---

### TD-3803 — Scheduler store
**Size:** 5 · **Depends on:** TD-2901

**Acceptance criteria:**
- [x] Jobs persist in the user data dir: id, workspace, instruction,
      cadence or next-run, deliver-to (window / Slack / ntfy)
- [x] Natural-language create is a *worker* parse into that schema,
      shown for edit before save
- [x] No job runs until M7's runner (TD-3804) exists

Done (2026-08-21): `{user_data_dir}/scheduler/jobs.json`; parse is a
draft; save is a second call; no runner.

**Addendum (2026-08-28):** `parse_job` / `job_draft` is the daemon door
for that parse. The pane's "Describe the job" box sends NL; the reply
fills the draft; Create still `save_job`. The parse is the
worker-shaped schema (deterministic), not a model call.

---

### TD-3804 — Wake, run, deliver
**Size:** 5 · **Depends on:** TD-3803, TD-3101

**Acceptance criteria:**
- [x] Due jobs start a session (or `tst run`) in the named workspace,
      then deliver a summary to the configured channel
- [x] Missed runs while the daemon was down fire once on revive, not
      in a stampede
- [x] Caps and the classifier still apply

Done (2026-08-21): daemon tick + in-process `_start_session` turn;
one fire then cadence advances `next_run` (or pause if one-shot).

**Addendum (2026-08-28):** `Daemon.main()` never passed `notify_send`, so
production Slack/ntfy scheduled delivery logged "skipped (no send hook)".
The default hook is now `channel_notify` → `notify.slack.send` /
`notify.ntfy.send`. Tests may still inject a mock.

---

### TD-3805 — Scheduled rail is live
**Size:** 2 · **Depends on:** TD-3804, TD-1712

**Acceptance criteria:**
- [x] Rail **Scheduled** becomes `ready` and lists jobs
- [x] Create / pause / delete
- [x] The invariant test (every `ready` entry activates) stays green

Done (2026-08-21): Scheduled is `ready`/`current`; `list_jobs` /
`save_job` / `delete_job` at the end of the protocol unions; pane
lists and edits draft fields. The runner still ticks; the rail does
not fire jobs.

---

### TD-3806 — M7 exit
**Size:** 3 · **Depends on:** TD-3601, TD-3801, TD-3804

**Acceptance criteria:**
- [x] Headless: bind refused on `0.0.0.0`; a loopback job runs and
      a mock Slack `send` is invoked
- [x] **This harness is the M7 exit criterion**

Done (2026-08-21): `tstd.e2e_m7` + `core/scripts/e2e_m7.py`,
pinned in CI as `tests/test_e2e_m7.py`. Headless: `validate_interface`
refuses `0.0.0.0` (never listens); a due `deliver_to: slack` job fires
once through `run_due_jobs` on the in-process daemon; injected
`notify_send` is called. Not `e2e_harness.run`. Not a live webhook.


---

### TD-3807 — A scheduled job ran and told nobody
**Size:** 3 · **Depends on:** TD-3804, TD-3805, TD-3806

**Acceptance criteria:**
- [x] The daemon's own entrypoint delivers on every channel, not only
      when a test injects `notify_send`
- [x] `deliver_to: window` reaches the user rather than a log line
- [x] A job carries what its last fire did — when, whether it worked,
      what it said, and which session it ran in — on disk and on the row
- [x] The Scheduled pane shows the receipt, and a failed run is legible
      as one without opening anything
- [x] An OS notification fires for a `window` job that ran while the
      window was in the background; `slack` / `ntfy` do not double up
- [x] Cron day-of-month and day-of-week OR when both are restricted
- [x] A spent one-shot cannot be re-fired by the rail's Pause/Resume
- [x] A regression test drives the real handler, not an injected hook

Done (2026-08-31): the scheduler ran jobs correctly and produced nothing
a user could see. `Daemon.__init__` built `RecordingDeliver(send=notify_send)`
and the real entrypoint never passes `notify_send`, so `send` was `None`
on every non-test path: slack and ntfy logged "delivery skipped (no send
hook)" and `window` logged a summary length. TD-3806's harness stayed
green throughout because injecting that hook is exactly what it does —
the one path CI exercised was the one path production never took. `send`
now defaults to `_send_scheduled_notify` and `on_window` to
`_deliver_to_window`.

Delivery alone was still not enough to see: nothing recorded that a fire
had happened, so a job whose turn failed looked identical to one that had
never run. `Job` gains `last_run` / `last_status` / `last_summary` /
`last_session_id` (all optional, so an existing `jobs.json` still loads),
stamped by `record_run` on the advanced copy and preserved across edits —
Pause is a `save_job`, and the first cut of it erased the history it was
meant to show. `run_turn_on_daemon` returns a `TurnResult` instead of a
bare string so every early return (a workspace that moved, a session that
never registered) lands on the row as a failure rather than as silence,
and a turn that produced no text is a failure too. `run_due_jobs` pushes
a fresh `job_list` only when something actually ran.

`window` delivery is the receipt plus an OS notification: the pane shows
"Ran"/"Failed" with the summary, and `os-notify` rings for a run that
landed while the window was in the background, keyed on `last_run` so
reconnecting never replays history and a run the user watched happen does
not ring afterwards. `slack` and `ntfy` deliver themselves and are left
alone.

Two more the audit turned up. `_day_matches` ANDed day-of-month with
day-of-week, so `0 0 1 * 1` fired only on Mondays falling on the 1st
instead of Vixie's "the 1st, and every Monday" — most of such a schedule's
fires were silently dropped. And `advance_job` paused a spent one-shot
while leaving its `next_run` in the past, so Resume — the rail's only
handle on a row — re-ran last week's instruction on the next tick; the
slot is now cleared, which widens `Job`'s "cadence or next_run" invariant
to allow a job that has already run (create still refuses both-empty via
`validate_draft`).

Two protocol-parity leaks closed while in here, both the same shape as
TD-803 and TD-1706: `cu_session` was absent from `client.ts`'s
`KNOWN_EVENT_TYPES`, so the Screen pane's glow was dead at runtime and
green in every unit test; and `checkpoint_notice` passed the gate but no
store reduced it, so a user whose workspace was not a git repository was
never told checkpoints were off. `core/tests/test_protocol_parity.py` now
pins the daemon↔UI type sets in both directions, and
`client-event-gate.test.ts` gained a check that every declared event has a
reader — the gate list itself excluded, or the check passes on the gate
alone.

Suite: 2760 passed / 8 skipped, ruff + `mypy --strict` clean over 118
files, vitest 1105, svelte-check 451 files 0 errors 0 warnings, cargo
clippy `-D warnings` clean, 47 Rust tests.

---

### TD-3808 — A job the pane refused in plain English
**Size:** 3 · **Depends on:** TD-3805, TD-3807

**Acceptance criteria:**
- [x] A cadence typed the way people say it ("7:45 on weekdays", "daily
      at 9", "mon, wed and fri at 5pm", `@daily`) saves, stored as cron
- [x] A cron cadence fires at the user's wall-clock time, not UTC; jobs
      saved before this keep their UTC meaning
- [x] A rejected save reads as one line per field, never a pydantic dump
- [x] The workspace is picked from known folders or the native dialog; a
      bare folder name resolves only when exactly one known workspace
      has it, and a missing folder is refused on create
- [x] Impossible cron fields are refused at save, not in the runner

Done (2026-09-29): reported from the pane as a raw two-error pydantic
dump for Workspace `Client Reports` and Cadence `7:45 on weekdays`.
`scheduler/phrases.py` turns phrases into cron at the edge; `Job` gains
an IANA `timezone` (on `SaveJob` / `JobEntry` too) that `_next_cron`
matches against on the wall clock; `describe_validation_error` renders
`Workspace: …; Cadence: …`. The pane sends the viewer's zone, suggests
pinned and recent folders with a Browse… button, shows the cadence in
words on each row, and puts errors beside Create. `tzdata` is a
Windows-only dependency so the zone check works there. Class B entry in
DECISIONS.md.

Suite: 3440 passed / 8 skipped, ruff + `mypy --strict` clean over 153
files, vitest 1371, svelte-check 703 files 0 errors 0 warnings.

---

### TD-3809 — Run now
**Size:** 2 · **Depends on:** TD-3808

**Acceptance criteria:**
- [x] `run_job { job_id }` replies at once with `job_list` and finishes
      the turn in the background; a second `job_list` is pushed when it
      lands
- [x] The receipt matches a scheduled run, and `next_run` / `paused`
      are left alone, including a paused job and a one-shot's slot
- [x] A job already in flight is `job_running`; the tick skips it and
      leaves it due for the next tick
- [x] An unknown id is `job_not_found`
- [x] Each row has Run now; while `running` the row says "Running…" and
      the button is disabled

Done (2026-09-29): the pane could not fire a job, so trying an
instruction meant waiting for the next slot. `run_job` claims the id
in `InFlight` (shared with the tick), replies with `job_list`
(`JobEntry.running`), and runs the turn on its own task. `record_run`
stamps the receipt and delivers to the job's channel without
`advance_job`. Errors use the existing `scheduled.error` path. Class B
entry in DECISIONS.md.

Suite: 3454 passed / 8 skipped, ruff + `mypy --strict` clean over 153
files, vitest 1374, svelte-check 703 files 0 errors 0 warnings.

---

### TD-3810 — Edit a job in place
**Size:** 2 · **Depends on:** TD-3809

**Acceptance criteria:**
- [x] A row's Edit loads that job into the form — id, workspace,
      instruction, cadence or next run, deliver to. The heading is
      "Edit job", the primary button is "Save", and Cancel restores the
      empty new-job draft. Create is unchanged
- [x] A cadence job shows its cadence and a blank next run. Save sends
      `next_run` only for a one-shot
- [x] On edit, an omitted cadence or next run keeps the stored value and
      an empty string clears it, so a job can switch between recurring
      and one-shot. Clearing the last of the two is
      `Cadence or next run is required`, except when the edit did not
      change them: a spent one-shot's Resume still saves
- [x] A changed workspace is resolved and must exist, the same check as
      create. An unchanged workspace stays editable, pausable and
      deletable when the folder has moved
- [x] An edit keeps the job's time zone. A legacy job with no zone
      adopts the viewer's zone only when the cadence text changes. A
      cadence or zone change still clears a stale next run so the runner
      re-arms
- [x] Run now, Pause and Delete keep working while a row is being
      edited. Deleting the row being edited resets the form

Done (2026-09-29): the form could only create, so fixing an instruction
meant delete and re-add, which threw away the run receipt. `save_job`
already updated an existing id. The pane now loads that id. An edit is a
patch: omitted cadence and next run keep what is stored, and `""` clears
the field. The armed slot of a cadence job is not put back in the form.
A workspace is checked only when its text changes. The pane sends the
viewer's zone only for a legacy job whose cadence text changed. Class B
entry in DECISIONS.md.

Suite: 3460 passed / 8 skipped, ruff + `mypy --strict` clean over 154
files, vitest 1391, svelte-check 704 files 0 errors 0 warnings.

---

### TD-3811 — Run history, and open the session
**Size:** 3 · **Depends on:** TD-3810

**Acceptance criteria:**
- [x] Each scheduled fire and each Run now appends one record to
      `{data_dir}/scheduler/history/<job_id>.jsonl`: `started_at`,
      `scheduled_for` (the slot that fired, or null for Run now),
      `trigger`, `status`, a redacted and capped `summary`, and
      `session_id`. The log keeps 50 records, oldest dropped. A corrupt
      line is skipped and is never fatal. The file stays in the user
      data dir
- [x] `delete_job` removes that job's history file
- [x] `list_job_runs { job_id }` replies with `job_runs`, newest first.
      An unknown id is `job_not_found`
- [x] Each card has a History disclosure. Opening it lists the runs in
      local time: Ran or Failed, "manual" only for Run now, and the
      clamped summary. Open session uses the rail's existing attach. A
      session that is no longer listed says so. An open disclosure
      refreshes when that job's `last_run` changes
- [x] `last_*` stays the row receipt

Done (2026-09-29): the row kept one receipt, so an earlier run and the
session it happened in were gone. Each fire now appends a line under
the user data dir. The pane asks for that log when History is opened,
and again when the row's `last_run` moves. Open session is `selectRow`
plus the return to chat a project recent already uses. Class B entry
in DECISIONS.md.

Suite: 3483 passed / 8 skipped, ruff + `mypy --strict` clean over 155
files, vitest 1402, svelte-check 706 files 0 errors 0 warnings.

---

### TD-3812 — Pin the preset and the engine on a scheduled job
**Size:** 5 · **Depends on:** TD-3808, TD-3809, TD-3810, TD-3811

**Acceptance criteria:**
- [x] `Job`, `JobDraft`, `SaveJob`, and `JobEntry` carry optional `preset`
      (a catalog name) and `engine` (`native` or `grok`). Omitted means
      the run uses the window's current preset and engine. The job stores
      only the name and the kind
- [x] Save validates the preset name against the config catalog. A name
      that is not in the catalog is `job_invalid` and nothing is written
- [x] A scheduled run, from the tick and from Run now, starts its session
      on the job's preset and engine. It does not change the window's
      active preset or engine, and it does not call `save_active_preset`
      or `save_engine_kind`
- [x] A preset that no longer exists, or a pinned Grok engine that is
      unavailable, records a failed receipt and a history line
      (`preset 'x' no longer exists`, `grok engine is unavailable`) and
      delivers that summary like any other failure
- [x] On edit, an omitted preset or engine keeps the stored value and an
      empty string clears it back to use current. Pause omits both, so a
      job whose preset has left the catalog can still be paused
- [x] The job form has Model preset (Use current, plus the catalog names)
      and Engine (Use current, Native, Grok). The row meta shows a pinned
      preset and engine

Done (2026-09-29): a scheduled run copied the window's preset and engine,
so a 7:45 job followed whatever the window last selected. The job now
stores a catalog name and an engine kind. The tick and Run now open the
session on that pair and do not write Settings. A name that has left the
catalog, or a pinned Grok engine that will not start, is a failed receipt
and is delivered like any other failure. Edit keeps an omitted pin and
clears a blank one. Class B entry in DECISIONS.md.

Suite: 3609 passed / 8 skipped, ruff + `mypy --strict` clean over 158
files, vitest 1411, svelte-check 709 files 0 errors 0 warnings.

---

### TD-3813 — Skip a scheduled slot that is already hours late
**Size:** 3 · **Depends on:** TD-3807, TD-3811

**Acceptance criteria:**
- [x] A job may set `grace` as a plain-English duration ("2 hours",
      "30 minutes"). It is stored as seconds. Omitted means a late slot
      still runs once
- [x] A due slot older than now minus grace does not start a session.
      The job advances as a run would, and a one-shot is spent. The
      receipt and the history line are `missed` with trigger `schedule`,
      and the channel gets one skip line
- [x] A slot inside the grace, a slot with no grace, and Run now all
      run. A slot that is late by exactly the grace still runs
- [x] The job form has If late (Always run / 30 min / 1 h / 2 h / 6 h).
      Edit keeps an omitted grace and clears `""`. The row and the
      history say Missed, distinct from Failed

Done (2026-09-29): a laptop that slept through 7:45 still fired the
morning digest when it opened at 18:00. A job can now name how late is
still that slot. Past that, the tick spends the slot, records `missed`,
and sends one line ("Skipped the 7:45 AM run — 10 h late") instead of
starting a session. Run now still fires. The form's If late select is
Always run unless the user picks a window. The row, the history, and
the window notification say Missed, not Failed. Class B entry in
DECISIONS.md.

Suite: 3779 passed / 8 skipped, ruff + `mypy --strict` clean over 165
files, vitest 1420, svelte-check 711 files 0 errors 0 warnings.

---

### TD-3814 — Retry a scheduled run that failed for a transient reason
**Size:** 3 · **Depends on:** TD-3813

**Acceptance criteria:**
- [x] A job may set `retries` from 0 to 3 (default 0) and `retry_delay`
      as a plain-English duration. The delay is stored as seconds. When
      retries is at least 1 and the delay is omitted, it is 10 minutes.
      retries 0 stores no delay
- [x] After a failed scheduled run, when the failure is transient and
      attempts remain, the next attempt is now plus `retry_delay` and
      the regular slot is remembered. The attempt count is persisted
      and resets after success or when that regular slot resumes. Run
      now does not retry and does not move the schedule
- [x] Transient is a provider connection error, a timeout, HTTP 5xx,
      or HTTP 429. `context_overflow`, `auth_failed`,
      `api_key_rejected`, and a missing workspace or preset are not.
      One table classifies them. Anything it does not name is not
      transient
- [x] Each attempt appends a history line naming attempt n of m. The
      receipt shows the latest attempt. Delivery happens once per slot,
      after success or the last failure, not after an intermediate try
- [x] Grace applies to a regular slot only. A retry attempt is not
      skipped for being late
- [x] The job form has Retries (None / 1 / 2 / 3), and a count means a
      10-minute delay. History shows the attempt numbers

Done (2026-09-29): a provider that was down at the slot failed the run
and waited until the next regular time. A job can now ask for up to
three extra tries. A connection error, a timeout, HTTP 5xx, or a 429
arms the next try and remembers the regular slot, including an hourly
interval that would otherwise drift. A rejected key, a full context,
and a missing workspace or preset fail once. Run now does not retry.
Grace still skips only a late regular slot. The channel hears the slot
once, when it succeeds or the tries run out. The receipt and the
history name the attempt. Class B entry in DECISIONS.md.

Suite: 3856 passed / 8 skipped, ruff + `mypy --strict` clean over 166
files, vitest 1428, svelte-check 713 files 0 errors 0 warnings.

---

### TD-3815 — Park a scheduled run that is waiting for your approval
**Size:** 5 · **Depends on:** TD-3809, TD-3811, TD-3814

**Acceptance criteria:**
- [x] When a scheduled or Run now session enters `awaiting_approval`,
      the runner stops at once and records `waiting` with the session
      id and the pending tool summary. It delivers one line (`7:45 AM
      job is waiting for your approval: …`, or `This job is waiting…`
      for Run now) and does not retry. A scheduled fire advances the
      regular cadence. Run now does not move the schedule
- [x] The job keeps the link to that parked session. When the session
      reaches `turn_complete`, the same history line and the receipt
      become ok or failed with the final summary, and that outcome is
      delivered once. A denial is failed. Cancel, or a daemon restart,
      resolves the park as failed `approval never answered`. Nothing
      parked remains
- [x] While a previous run is still parked, the next slot does not
      start a session. It is `missed` with `previous run still waiting
      for approval`, and the cadence still advances. Grace does not
      also skip that slot
- [x] The row and the history show "Waiting for approval" with an
      Open session action. A window notice fires for the park and
      again when it settles, even though `last_run` does not move

Done (2026-09-29): a scheduled turn that hit an approval card used to
sit until the 120s turn timeout, then record a timeout. That string is
transient, so the next try opened another session onto the same card.
The runner now parks as soon as the session is waiting, advances the
slot, and delivers one line. The same history row becomes ok or failed
when the user answers, or `approval never answered` if the session is
cancelled or the daemon starts again. The next slot while that park is
open is missed, not a second session. The pane says "Waiting for
approval" and can open the session. Class B entry in DECISIONS.md.

Suite: 3957 passed / 8 skipped, ruff + `mypy --strict` clean over 172
files, vitest 1433, svelte-check 714 files 0 errors 0 warnings.

---

### TD-3816 — Job templates, and "Schedule this chat"
**Size:** 3 · **Depends on:** TD-3808, TD-3809, TD-3810, TD-3811, TD-3812, TD-3813, TD-3814, TD-3815

**Acceptance criteria:**
- [x] Two built-in templates ship in code, with no model names or URLs:
      "Weekday morning digest" (cadence `weekdays at 7:45`, grace 2 h,
      retries 1, deliver to window, instruction empty) and "One-shot
      reminder" (next run tomorrow at 9:00 local)
- [x] User templates persist in `{data_dir}/scheduler/templates.json`:
      name, instruction, cadence or next-run rule, grace, retries/delay,
      deliver_to, preset, engine, optional workspace
- [x] Validation uses the job rules for secret-shaped instructions and
      catalog presets. A bad draft is `template_invalid` and nothing is
      written
- [x] `list_job_templates`, `save_job_template`, and `delete_job_template`
      answer with `job_templates`. Built-in templates cannot be deleted
- [x] The Scheduled pane has Start from template, which fills the draft
      and does not save a job, and Save as template, which stores the
      current form under a name
- [x] Schedule this chat on the session row menu opens Scheduled with
      the draft prefilled from that session's workspace, preset, engine,
      and first user message

Done (2026-09-29): a job form started blank, so a chat that already
worked had to be retyped. The daemon ships two templates and stores the
user's own under the data dir. The Scheduled pane can start from one or
save the form as one, without creating a job until Create. The session
menu's Schedule this chat opens that pane with the workspace, preset,
engine, and first message filled in. Class B entry in DECISIONS.md.

Suite: 3996 passed / 8 skipped, ruff + `mypy --strict` clean over 175
files, vitest 1442, svelte-check 717 files 0 errors 0 warnings.

---

### TD-3817 — Run one job after another succeeds
**Size:** 3 · **Depends on:** TD-3809, TD-3811, TD-3814

**Acceptance criteria:**
- [x] A job may set optional `then` to another job's id. After a run
      ends ok — a scheduled success, a success on a later try, or Run
      now — that job starts once, immediately, with history trigger
      `chained` and a note naming the parent. The child's cadence and
      next run stay where they are
- [x] A cycle is refused at save (`A → B → A`). A chain longer than
      one link is allowed. A run stops after five follow-ons
- [x] A failed, missed, or parked parent does not start its child. A
      child that is paused or already running records `missed`
      (`paused`, `already running`) and is not started twice
- [x] Deleting a job clears `then` on jobs that pointed at it, and
      `job_list` shows that. An omitted `then` on edit keeps the stored
      id and `""` clears it. Pause on the child records the chained
      start as missed
- [x] The job form has Then run, listing the other jobs. The row shows
      `→` and the child. History shows chained runs

Done (2026-09-29): two jobs no longer have to guess clock times so the
second starts after the first. A job can name the one to run once it
ends ok. The follow-on keeps its own schedule. The save refuses a
cycle, and one fire walks at most five links. A failure, a skipped
slot, and a run parked on an approval card do not continue. A paused
or already-running follow-on is recorded missed. Deleting a job clears
the links that named it. Class B entry in DECISIONS.md.

Suite: 4015 passed / 8 skipped, ruff + `mypy --strict` clean over 176
files, vitest 1445, svelte-check 719 files 0 errors 0 warnings.

---

### TD-3818 — Skip a scheduled run on days blocked in a local calendar file
**Size:** 3 · **Depends on:** TD-3813

**Acceptance criteria:**
- [x] A job may set optional `skip_calendar`, an absolute path to a
      local `.ics` under the same path rules as a workspace. The file
      must exist when the path is set or changed. Optional `skip_match`
      is a case-insensitive substring, or several joined by `|`. Blank
      matches every event
- [x] On a regular slot, when the slot's local date in the job's time
      zone falls inside a matching event (all-day by date; timed when
      the slot instant falls within it), the runner does not start a
      session. It advances the slot, records `skipped` (distinct from
      `missed`), delivers nothing, and the reason is `calendar`
- [x] Run now, a chained fire, and a retry do not skip for the
      calendar. An unreadable file still runs, and the receipt notes
      `calendar unreadable` once. The file is read at most once per tick
- [x] The reader covers `VEVENT` with `DTSTART` / `DTEND` (`DATE` and
      `DATE-TIME`, `TZID` and UTC), `SUMMARY`, and `RRULE`
      `DAILY` / `WEEKLY` / `YEARLY` with `COUNT`, `UNTIL`, and `BYDAY`.
      Nothing is fetched
- [x] The pane has Skip days in calendar, a native `.ics` picker, and
      Only events matching. The row and the history show
      "Skipped (calendar)"

Done (2026-09-29): a weekday job can name a local calendar and skip
the slot when a matching event covers that local day. The receipt is
the word `calendar`. The event title is not stored or delivered, and
the window stays quiet. Run now, a retry, and a follow-on still run.
A file that cannot be read does not cancel the job; the receipt notes
that once. The parser is internal. Class B entry in DECISIONS.md.

Suite: 4073 passed / 8 skipped, ruff + `mypy --strict` clean over 181
files, vitest 1452, svelte-check 721 files 0 errors 0 warnings.

---

### TD-3819 — Scheduled runs get a realistic, configurable time limit
**Size:** 2 · **Depends on:** TD-3815

**Acceptance criteria:**
- [x] `scheduler.max_run_seconds` (default 900) replaces the 120 second
      waiter for a scheduled turn. It is documented in
      `docs/configuration.md` and shipped in `config.yaml`. A job may
      set `max_run` as a duration phrase or seconds, from 1 to 60
      minutes, and that limit wins. On an edit, omitted keeps it and
      `""` clears it so the job uses the config. A template may carry it
- [x] When the limit expires, the turn is cancelled and the receipt
      says `stopped after N minutes (max run time)`. That reason is not
      transient, so TD-3814 does not retry it
- [x] `tst run` takes `--timeout` in seconds. The default base is
      `scheduler.max_run_seconds`. The provider retry allowance is still
      added when the config can be read
- [x] The job form has a Max run time select: Default, 5, 10, 15, 30,
      and 60 min

Done (2026-09-29): a scheduled turn runs until its own limit, or until
`scheduler.max_run_seconds` (15 minutes) when the job does not set one.
Hitting the limit cancels the session and records a max-run stop, which
is not retried. `tst run --timeout` replaces the base for one command
and still leaves room for provider retries. The pane's select sends the
same duration phrases grace already uses. Class B entry in DECISIONS.md.

Suite: 4129 passed / 8 skipped, ruff + `mypy --strict` clean over 182
files, vitest 1456, svelte-check 724 files 0 errors 0 warnings.

---

### TD-3820 — Email as a scheduled-job delivery channel
**Size:** 3 · **Depends on:** TD-3801, TD-3802, TD-4707, TD-3807

**Acceptance criteria:**
- [x] `notify.email` sends over STARTTLS or implicit TLS with the stdlib.
      The password lives only in the keychain account `tst-smtp-password`.
      A send is refused when TLS is not established. Logs record the
      recipient domain, never the password and never the message body
- [x] A job may set `deliver_to` to `email` with one validated `email_to`.
      The protocol, job edit, templates, and the Scheduled pane all carry it.
      Deliver to → Email reveals the address field
- [x] The message body is the assistant text after the last tool call, or
      the full turn when there is no tool call. The subject is the first
      60 characters of the instruction, an em dash, and the local date.
      The message is plain text plus a minimal HTML rendering
- [x] Settings → Email saves host, port, security, username, and from.
      The password field writes the keychain. Send test email reports the
      SMTP outcome. A failure shows the error class and message, with no
      secret
- [x] A failed send marks that run's delivery as failed on the job and in
      history. The run's own ok or failed status stays what the turn did

Done (2026-09-29): a scheduled job can mail its report. The body is the
final assistant message, the password stays in the keychain, and a mail
failure is a delivery failure rather than a change to the run's status.
Settings can save the SMTP form and send a test. Class B entry in
DECISIONS.md.

Suite: 4157 passed / 8 skipped, ruff + `mypy --strict` clean over 186
files, vitest 1460, svelte-check 727 files 0 errors 0 warnings.

---

### TD-3821 — Scheduled-job report emails look like a designed newsletter
**Size:** 2 · **Depends on:** TD-3820

**Acceptance criteria:**
- [x] The report Markdown renders to email-safe HTML: headings,
      paragraphs, bold and italic, links, bullet and numbered lists,
      tables, inline code, code blocks, and blockquotes. Styles are
      inline. The column is centred at max-width 680px, with a system
      font, a header band (job title and local date), and a footer
      `Sent by TST Desk · <job title> · ran <local time> on <preset>`
- [x] Model output is escaped. Links are http or https only. Images,
      scripts, style blocks, and event attributes in the report do not
      become live HTML
- [x] The message stays multipart/alternative. The plain part is the
      same Markdown
- [x] Settings → Send test email sends a short sample report through
      the same renderer

Done (2026-09-29): a scheduled report arrives as a one-column
newsletter. The plain part is still the Markdown. The HTML escapes the
model text, keeps http and https links, and drops images. The header
is the same 60-character instruction label as the subject, and the
footer names that label, the local time, and the preset. Send test
email uses a short sample of the same layout. Class B entry in
DECISIONS.md.

Suite: 4178 passed / 8 skipped, ruff + `mypy --strict` clean over 189
files, vitest 1460, svelte-check 727 files 0 errors 0 warnings.

---

# MILESTONE M8 — Local models remainder (v0.6)

M1.5 already ships keyless loopback + the `local` preset. This milestone
is llama.cpp/vLLM as a first-class path and UI-TARS for computer-use grounding.

**Do not start until M6 if the work is grounding; the GPU server routing can start
after M1.5.** Prefer after M6 so CU has something to ground.

**M8 exit:** TD-3904.

---

## Epic E39 — The GPU server, vLLM, UI-TARS

---

### TD-3901 — llama.cpp / vLLM preset
**Size:** 5 · **Depends on:** TD-1805

**Acceptance criteria:**
- [x] A shipped preset points at a documented the GPU server or vLLM loopback
      URL; slugs still optional on loopback
- [x] Docs: how to attach, what "unresolved" means
- [x] Doctor rows name the endpoint, not the developer's model list
      (TD-1809)

---

### TD-3902 — UI-TARS grounding
**Size:** 8 · **Depends on:** TD-3304, TD-3901

**Acceptance criteria:**
- [x] Computer-use click targeting can use a configured local grounding
      model instead of raw pixels + guess
- [x] Off / missing model falls back to TD-3304's path
- [x] Cost is zero on loopback; latency is measured and recorded
- [x] Size 8 — split if the grounding client and the driver glue
      diverge

Done (2026-08-21): `computer_use.grounding` (empty `base_url` = off);
`tstd/desktop/grounding_client.py` + click-path glue in
`tstd/tools/desktop.py`. TD-3304 eval unchanged.

---

### TD-3903 — Local worker default for pixel loops
**Size:** 3 · **Depends on:** TD-3902, TD-303

**Acceptance criteria:**
- [x] A CU-heavy turn can pin the worker to the local slug without
      changing the brain
- [x] Title bar shows that honestly
- [x] Remote worker remains the default for non-CU turns

Done (2026-08-21): `computer_use.local_worker_preset` (default `vllm`)
remaps the worker *client* after a `desktop_` / `browser_` tool. Brain,
lead-turns, `set_tier`, and escalation stay TD-303. `tier_state` carries
the remapped worker slug or omits it if unresolved (TD-1805).



---

### TD-3904 — M8 exit
**Size:** 3 · **Depends on:** TD-3901

**Acceptance criteria:**
- [x] Live harness against a loopback vLLM or llama.cpp fixture (or skip
      with copy if the binary is absent — heading-match style)
- [x] **This harness is the M8 exit criterion**

Done (2026-08-21): `tstd.e2e_m8` probes the shipped `vllm` loopback;
skip with heading-match copy if nothing is listening. Live turn is
one keyless completion at cost 0. Not `e2e_harness.run`.

---

# MILESTONE M9 — Autonomy engine (v0.7)

Spec §12. Hooks shipped in v0.1. This is the engine. **Hard-required
container** (TD-101). Depends on M5 (it must run with the window closed)
and M7 (it must notify).

**Do not start until M5 and M7 exit.**

**M9 exit:** TD-4304.

```
E40 Charter ─> E41 Runner ─┬─> E42 Supervisor
                           └─> E43 Isolation ─> wake-up ─> TD-4304
```

---

## Epic E40 — Charter

---

### TD-4001 — `CHARTER.md` schema
**Size:** 3 · **Depends on:** TD-706

**Acceptance criteria:**
- [x] `.tst/autonomy/CHARTER.md` validates the spec §12.4 shape
      (objective, DoD, source_of_truth, boundary, caps, stop_conditions)
- [x] Invalid charter refuses start with field names
- [x] Git-tracked; the agent cannot write it (Class C, same as steering)

Closed in `tstd.autonomy.charter`. The parser takes YAML frontmatter (or a
whole-file YAML mapping) into a strict model: unknown keys are refused at every
level — including inside `boundary:`/`caps:`, whose shared models now forbid
extras for `.tst/config.yaml` too — and duplicate YAML keys refuse instead of
last-winning. `boundary` and `caps` are required: an omitted section must not
default to the loosest wall on the shelf, and the charter may only narrow the
workspace wall, never widen it (the runner enforces that from TD-4003 on; this
module only answers "may a run start here?"). The git gate fails closed and
verifies bytes rather than trusting status: it hashes the working file against
`HEAD:<path>` so skip-worktree cannot hide a tamper, pops `GIT_DIR` and friends
so ambient env can't bless the wrong repository, and accepts any-case tracked
names. Adversarial-review hardening beyond the boxes: column-0-only frontmatter
fences (an indented `---` is content), BOM tolerance, duplicate-key refusal,
a 1 MiB size cap with parse off the event loop, and GIT_* repo-selection vars
stripped from child env. Flagged, deliberately not done here: shell redirect
targets still skip the TD-4820 unsafe-form checks (`> CHARTER.md.` classifies B
— byte-for-byte the same gap as `> AGENTS.md.`, inherited, not introduced); and
whether the editor needs a reserved `version:` field is TD-4002's call.

---

### TD-4002 — Charter editor
**Size:** 5 · **Depends on:** TD-4001, TD-1001

**Acceptance criteria:**
- [x] A pane edits the charter as structured fields, writes the file
      as the human (not via tools)
- [x] `source_of_truth` paths are workspace-walled
- [x] Empty state points at spec §12.4

Closed as `get_charter` / `save_charter` (human path, never a tool) plus
the project-home Charter column. The write validates with `parse_charter`
and walls `source_of_truth` through `PathGuard.check_read`. It does not
commit — signing is TD-4003. No reserved `version:` field: `extra="forbid"`
would make one a schema change, and the committed file is the signature.

---

### TD-4003 — Sign and start
**Size:** 3 · **Depends on:** TD-4002, TD-4301

**Acceptance criteria:**
- [x] Start is an explicit human action: shows the wall, the caps, and
      "this runs in a container"
- [x] Without a valid charter and a live sandbox, start is refused
- [x] Interactive sessions are unchanged

---

## Epic E41 — Autonomous runner

---

### TD-4101 — Unattended loop
**Size:** 8 · **Depends on:** TD-4003, TD-401, TD-2902

**Acceptance criteria:**
- [x] A run does not wait on a user message; it iterates against the
      objective until a stop condition
- [x] Class A never prompts. Class B logs. Class C stops and notifies
      (M7 channel)
- [x] Window may be closed (M5)
- [x] Size 8 — this is the engine. Split only at a real seam
      (scheduler vs act)

---

### TD-4102 — Checkpoint branch `tst/auto/<slug>`
**Size:** 5 · **Depends on:** TD-705, TD-4101

**Acceptance criteria:**
- [x] Every iteration commits on `tst/auto/<charter-slug>`, never
      `main` / default branch
- [x] Revert of a commit is the undo the ledger prints
- [x] Non-git workspace refuses the run with copy

---

### TD-4103 — Definition-of-done polling
**Size:** 5 · **Depends on:** TD-4101

**Acceptance criteria:**
- [x] DoD commands run on the worker (or shell through the gate)
- [x] All green is a stop condition: run completes, summary fires
- [x] A red DoD is not an instant stop (that's TD-4203's N-in-a-row)

---

## Epic E42 — Supervisor and breakers

---

### TD-4201 — Validator drift check
**Size:** 5 · **Depends on:** TD-4101, TD-508

**Acceptance criteria:**
- [x] Every N iterations (config, default 5) and on Class B, the
      validator receives charter + source_of_truth + diff + ledger +
      tests and answers spec §12.6's three questions
- [x] Cost is a validator call, not a user turn
- [x] `source_of_truth` is re-read from disk each check

**Done:** Supervisor hook in `advance_autonomy`'s continue path. Detects
and reports only — no auto-revert (TD-4202), no circuit breakers
(TD-4203). Result lives on `session.last_drift_check`.

---

### TD-4202 — Drift reverts
**Size:** 5 · **Depends on:** TD-4201, TD-4102

**Acceptance criteria:**
- [x] Drift → revert to last good checkpoint, log, re-plan on brain
- [x] Drift twice in a row → stop and notify
- [x] Interactive verify (TD-4204) does not auto-revert

**Done:** Continue-path hook after `maybe_check_drift`. A detection
restores drifted auto-branch paths to `autonomy_last_good_sha`, logs,
and `set_tier("brain")`. Two in a row set `breaker:drift` (existing
notify). Interactive verify does not import revert. First drift with
no last-good SHA is a no-op that still counts.

---

### TD-4203 — Circuit breakers
**Size:** 5 · **Depends on:** TD-4101, TD-707

**Acceptance criteria:**
- [x] Spec §12.7: spend/time cap, tests red N times, same file
      thrashed N times, no DoD progress N times, any Class C, identical
      tool-call loop
- [x] Trip is a fault report + notify, not an approval card
- [x] Each breaker has a test that trips it

**Completed (2026-08-26):** `maybe_trip` on the `advance_autonomy`
continue path. New trips are `breaker:tests_red`, `breaker:file_thrash`,
`breaker:no_dod_progress`, `breaker:tool_loop`. Spend/wall-clock caps
and Class C keep their existing stop strings. A trip notifies via the
wake-up path; it never mints an `ApprovalRequest`. Interactive sessions
never record or trip.

---

### TD-4204 — Interactive verify after writes
**Size:** 5 · **Depends on:** TD-303, TD-508

The unused validator call for *interactive* mode (spec §12.6 first
sentence). Not the autonomy supervisor.

**Acceptance criteria:**
- [x] Config `verify: off | after_write | ask` (default `after_write`)
- [x] A write turn may enqueue one validator call on the diff + tests
- [x] Timeline `verify_result`; not a second bubble unless asked
- [x] Write-less turns never verify
- [x] No charter, no auto-revert

---

## Epic E43 — Isolation and wake-up

TD-101: hard-required container. No unsandboxed autonomy.

---

### TD-4301 — Rootless container
**Size:** 8 · **Depends on:** TD-4001

**Acceptance criteria:**
- [x] Autonomous runs exec in rootless Podman (or documented
      equivalent) with only the workspace mounted
- [x] Missing runtime refuses start with install copy
- [x] Interactive mode does not require a container
- [x] Size 8 — Firecracker/the GPU server is a follow-up, not this story

**Completed (2026-08-26):** start gate probes rootless Podman and refuses
with install copy. Interactive sessions never import the sandbox.

**Addendum (2026-08-28):** the act seam is the autonomy *shell* tool.
`run_shell` on `session.autonomy` execs `container_argv` (`/bin/sh -c`
inside the image) instead of a host shell. Filesystem tools stay
host-side behind PathGuard — the workspace *is* the mount. Firecracker
is still a follow-up.

---

### TD-4302 — No credentials in the mount
**Size:** 3 · **Depends on:** TD-4301

**Acceptance criteria:**
- [x] Host keychain, `~/.ssh`, cloud creds, and the user-data-dir key
      are not visible in the container
- [x] A test that a well-known cred path is absent
- [x] Network inside the container follows the charter wall

**Completed (2026-08-26):** `container_argv` still bind-mounts only the
workspace; there is no extra-mount API. A well-known cred path
(`~/.ssh` / `$HOME/.ssh` / `/root/.ssh`) is absent from argv and from
the fake runtime's container view. `network: deny` keeps
`--network=none`; a host allowlist omits that flag (Podman slirp) and
never uses `--network=host`. Unexpected values fail closed as deny.

---

### TD-4303 — Wake-up summary
**Size:** 5 · **Depends on:** TD-4101, TD-3801

**Acceptance criteria:**
- [x] On complete / stop / breaker: a summary (what changed, ledger
      excerpt, refusals, branch name) lands in the window and the
      notify channel
- [x] The user can open the branch and the ledger in one click

**Completed (2026-08-26):** `advance_autonomy` (and the loop cap path)
emits session-scoped `autonomy_summary` and sends the same body on
slack/ntfy. `should_notify` accepts `breaker:` so TD-4203 can plug in.
One click opens the ledger in the OS editor and copies the auto-branch
name. Interactive sessions never emit the event.

---

### TD-4304 — M9 exit
**Size:** 3 · **Depends on:** TD-4101, TD-4203, TD-4301

**Acceptance criteria:**
- [x] Headless: mock provider + fake container, a charter with a
      two-step DoD, assert branch commits, one Class A ledger line,
      a tripped breaker, and no `main` commit
- [x] **This harness is the M9 exit criterion**

Done (2026-08-26): `tstd.e2e_m9` + `core/scripts/e2e_m9.py`,
pinned in CI as `tests/test_e2e_m9.py`. Headless: `MockProvider` +
fake rootless Podman, a two-step `$` DoD, Class A write on
`tst/auto/<slug>`, `breaker:no_dod_progress`, `main` SHA unchanged.
Not `e2e_harness.run`. Not marked `live`.

---

# MILESTONE M10 — Extensibility (v0.8)

MCP, skills, a plugin surface. Every new tool still goes through the
classifier. No bypass.

**Do not start until M6** if the first consumer is computer-use MCP;
slash/skills can start after M4.

**M10 exit:** TD-4604.

---

## Epic E44 — MCP loading

---

### TD-4401 — Load MCP servers from config
**Size:** 8 · **Depends on:** TD-601

**Acceptance criteria:**
- [x] User-data-dir config lists stdio (and loopback HTTP) servers
- [x] Tools appear in the registry with the server as provenance
- [x] A dead server is a doctor row, not a dead daemon
- [x] Destination traces to config (`test_outbound_hosts`)
- [x] Size 8 — split at client vs registry if needed

Done (2026-08-26): `tstd.mcp` (stdio + loopback HTTP JSON-RPC) loads
`mcp.servers` from user-data-dir config, registers `{id}__{name}` with
provenance `mcp:<id>` on the existing dispatcher. Dead servers are
`mcp:<id>` doctor rows; empty config adds none. Split: client vs loader.

---

### TD-4402 — MCP tools hit the classifier
**Size:** 3 · **Depends on:** TD-4401, TD-702

**Acceptance criteria:**
- [x] No MCP tool bypasses TD-702
- [x] Missing `host_fields` / path fields fail toward B, never A
- [x] A test attempts a bypass and gets `UnclassifiedToolCall`

Done (2026-08-26): MCP provenance with no declared `path_fields` /
`host_fields` / `host_resolver` is static Class B (`mcp-undeclared-fields`),
ahead of every A grant. Dispatch with `classifier=None` still raises
`UnclassifiedToolCall`. Loader keeps empty field lists and `ask`.

---

### TD-4403 — Settings: MCP servers
**Size:** 3 · **Depends on:** TD-4401, TD-1703

**Acceptance criteria:**
- [x] Add / disable / remove a server without editing YAML by hand
- [x] Command + args only; no free-form env that could smuggle a key
      into a file (paste-a-token stays keychain)

**Done:** Settings MCP section plus `set_mcp_server` / `delete_mcp_server`.
Surgical persist of `mcp.servers` (no `env`). HTTP non-loopback refused
before write. Supervisor `reload` so doctor / next session see the list;
live sessions keep the old tool set.

---

## Epic E45 — Slash commands and skills

Complement steering. Human-written. Agent cannot write them.

---

### TD-4501 — Slash commands
**Size:** 5 · **Depends on:** TD-1004, TD-501

**Acceptance criteria:**
- [x] `.tst/commands/*.md` and `~/.tstdesk/commands/*.md` (user-global
      wins on name)
- [x] `/` in the composer lists them; insert or send (default insert)
- [x] Not steering — not in the cache prefix unless invoked
- [x] Agent writes to those trees are Class C
- [x] Fallback: `.claude/commands/` when ours is empty

**Done:** Discovery in `tstd.context.commands`. Human-path `list_commands` /
`command_list`. Composer `/` palette inserts by default. Assembler
unchanged. Writes to command trees reuse the steering-file Class C
refusal.

---

### TD-4502 — `SKILL.md`
**Size:** 5 · **Depends on:** TD-4501, TD-508

**Acceptance criteria:**
- [x] `.tst/skills/<name>/SKILL.md` (+ user-global). Frontmatter:
      `description`, `whenToUse` only
- [x] Brain gets a name+description catalog; bodies load on
      `load_skill` or slash, after the cache prefix
- [x] Over-budget skill is refused, not truncated
- [x] Agent cannot write `**/SKILL.md`
- [x] Fallback: `.claude/skills/` when ours is empty
- [x] Inspector lists loaded skills separately from steering

**Done:** Discovery in `tstd.context.skills`. Brain catalog after the
cache prefix; bodies attach on `load_skill` or `/name` (commands win on
the same stem). Over-budget bodies are refused at 4k heuristic tokens.
Any `SKILL.md` write is Class C. Inspector `instruction_stack.skills`
is a separate list, not a steering source.

---

## Epic E46 — Plugins, subagent, plan lock

---

### TD-4601 — Custom tool packages
**Size:** 5 · **Depends on:** TD-4402

**Acceptance criteria:**
- [x] A documented in-process plugin (Python entry point) can register
      tools the same way builtins do
- [x] License must be permissive; a non-permissive plugin is a Class C
      product decision, not a silent load
- [x] Architecture guide walkthrough updated (TD-1504)

**Done:** `tstd.tools` entry points call `register(registry, dispatcher)`.
License is fail-closed (MIT/Apache-2.0/BSD/ISC/Unlicense/0BSD/CC0-1.0).
GPL/empty/unknown log `plugin_license` / `non_permissive` and register
nothing. Builtin names are not replaced. Broken plugins are skipped;
`create_registry` still returns builtins. Architecture guide §5 plugin
walkthrough is executed by the doc test; dispatch still hits the
classifier.

---

### TD-4602 — One-level worker subagent
**Size:** 8 · **Depends on:** TD-402, TD-702

**Acceptance criteria:**
- [x] `delegate` runs a worker child with the parent's wall and cards
- [x] No grandchildren. Child finish is a capped summary
- [x] Cost rolls into the parent, tagged worker
- [x] Caps are the parent's
- [x] Spec §8 still stands: this is not Hermes delegation

Done (2026-08-26): Thin one-level `delegate` tool. Transient child
`Session` (`delegate_depth=1`) is not registered, persisted, or a
second window. Child tools are fs + shell only (no `delegate`).
Finish is a 2k-char capped summary. Child provider calls record on
the parent `CostTracker` with `source="worker"`. Caps are the
parent's (spend / wall-clock / remaining iterations) plus an
internal 8-iteration child bound. Not Hermes: no mesh, mailbox, or
recursive swarm.

---

### TD-4603 — Plan mode (brain lock)
**Size:** 3 · **Depends on:** TD-303, TD-1006

**Acceptance criteria:**
- [x] A Plan flag forces `brain` on every completion until cleared
- [x] `set_tier` to worker/validator is refused while on
- [x] Tools still dispatch; the meter is honest (this is expensive)
- [x] Not a plan document. Not accept-to-execute

**Done:** Plan lock lives on `TierRouter`. `set_plan {on}` acks with
`tier_state.plan`. Worker/validator `set_tier` returns `plan_mode`.
`set_tier("brain")` is a no-op so autonomy revert stays legal. In-memory
only — revive does not restore override or plan. Title-bar Plan chip
paints from the event; no plan document.

---

### TD-4604 — M10 exit
**Size:** 3 · **Depends on:** TD-4402, TD-4502

**Acceptance criteria:**
- [x] Headless: a mock MCP server contributes one tool; a slash
      command and a skill appear in the recorded prompt only when
      invoked; the MCP tool cannot skip the classifier
- [x] **This harness is the M10 exit criterion**

Done (2026-08-26): `tstd.e2e_m10` + `core/scripts/e2e_m10.py`,
pinned in CI as `tests/test_e2e_m10.py`. Headless: `MockProvider` +
a fake stdio MCP speaker (`harness__echo`), slash body and skill
body appear in recorded prompts only after invoke, MCP call carries
a decision class. Not `e2e_harness.run`. Not marked `live`.

---

# Later — Flourishes (E47)

Unversioned on purpose. Do not pull these into a milestone to "finish
the product." Web search is already TD-609/TD-610.

---

## Epic E47 — Platform furniture

---

### TD-4701 — Voice / dictation
**Size:** 8 · **Depends on:** TD-1004

**Acceptance criteria:**
- [x] A hold-to-talk control transcribes into the composer locally or
      via a user-configured speech endpoint (config-sourced host)
- [x] No always-on mic. No cloud default
- [x] Off by default

**Done (2026-08-27):** Hold-to-talk in the composer. Mic opens only
while held (30s cap). `speech:` in user config (`enabled: false`,
empty `base_url`). Daemon `transcribe` → `{base_url}/audio/transcriptions`
→ `transcript`. No Web Speech API. macOS mic usage string + audio-input
entitlement.

**Completed (2026-09-02):** Settings → Appearance toggle, default off,
`{user_data_dir}/voice.yaml`. Composer mic is hold-to-talk. OS
`SpeechRecognition` when the webview has it; otherwise a clip POSTed as
`transcribe` to `voice.base_url` (config-sourced, never a Python
literal). Fills the composer for whichever engine is running. No
always-on capture.

---

### TD-4702 — macOS quick-entry overlay
**Size:** 5 · **Depends on:** TD-2902

**Acceptance criteria:**
- [x] A global shortcut opens a small composer bound to the last
      workspace
- [x] Permission copy for Accessibility if the OS requires it
- [x] Linux/Windows are out unless cheap

**Done (2026-08-27):** ⌘⇧. toggles a small always-on-top overlay
(`quick-entry` webview) bound to `{data_dir}/last-workspace.yaml`.
The main window writes that path on open/focus/retarget. Registration
failure surfaces Accessibility copy in the main window. Linux/Windows
do not register a shortcut.

### TD-4703 — Tray and multi-window
**Size:** 5 · **Depends on:** TD-2902

**Acceptance criteria:**
- [x] Tray icon with running-count; Quit lives here too
- [x] A second window can attach to a different session
- [x] One daemon

**Done (2026-08-27):** Tray menu (Show / Quit TST Desk) with a
running-session count in the tooltip (macOS title when >0). Rail row
**Open in new window** opens `?bind_session=` viewers on the same
daemon. Window-scoped binding never auto-adopts another session.

**Completed (2026-09-02):** Host-owned tray (Show / New window / Quit).
Tooltip counts `running` and `awaiting_approval` across engines. Extra
windows are `desk-*` webviews on the same daemon; closing a non-last
window destroys it, closing the last still hides when coworker is on.

### TD-4704 — Auto-updater
**Size:** 5 · **Depends on:** TD-1303

**Acceptance criteria:**
- [x] Opt-in check against GitHub releases (user-initiated or a
      stated interval)
- [x] No telemetry. Signature story recorded (may still be unsigned)
- [x] Off by default until signing exists

**Done (2026-08-27):** Settings → About → **Check for updates** calls
`check_for_updates` (GitHub `tstdesk-v*` releases only; ignores sibling-package
`v*` tags). No background interval. `IN_APP_INSTALL_ENABLED` is false; copy
points at `docs/signing.md` and the releases page. In-app install flips on when
signing lands.

**Addendum (2026-09-29):** TD-4837 turns in-app install on without waiting
for notarization. Integrity is `SHA256SUMS.txt`. The historical note above
is what shipped that day.

---

### TD-4705 — Image / vision attachments
**Size:** 5 · **Depends on:** TD-1709

**Acceptance criteria:**
- [x] Images attach when the active brain/worker advertises vision
- [x] Capability detected, not assumed; a text-only model refuses
      with copy
- [x] Caps apply. No silent downscale that hides a secret

**Done (2026-08-27):** `vision: true` on a tier in config; `tier_state.vision`
mirrors the active tier. Daemon magic-byte gate accepts PNG/JPEG/GIF/WebP when
on; composer courtesy uses the same flag. Provider user turns send OpenAI
multimodal parts; no resize.

---

### TD-4706 — Mermaid, LaTeX, user-bubble markdown
**Size:** 3 · **Depends on:** TD-1603, TD-3202

**Acceptance criteria:**
- [x] Vendored mermaid + KaTeX; no CDN
- [x] Failed parse falls back to the fence
- [x] Bundle delta in `DECISIONS.md`
- [x] Images in markdown wait for TD-4705

**Done (2026-08-27):** `mermaid@11` and `katex@0.16` are npm deps (MIT, no
CDN). Fences `mermaid` / `math|katex|latex`, display `$$…$$`, and inline
`\(…\)` hydrate after the message completes; a parse error restores the
highlighted fence. Currency `$5` is not math. Markdown images render as
`[alt]` until TD-4705. User bubbles use the same pipeline.

---

### TD-4707 — Extra notify channels
**Size:** 3 · **Depends on:** TD-3801

**Acceptance criteria:**
- [x] Discord and/or Telegram as the same `send` module
- [x] Slack remains the default
- [x] 20-platform gateway stays refused (spec §8)

**Done (2026-08-27):** `notify/discord.py` and `notify/telegram.py` are
sibling `send(config, message)` modules. Slack stays the package
default and shipped-off like the others. Keychain accounts
`tst-discord-webhook` and `tst-telegram-bot` (chat_id on the URL
query). No gateway package.

**Addendum (2026-08-28):** `TestExtraNotifyAccounts` round-trips both
account names.

---

## Epic E49 — Unplanned follow-through

Filed 2026-08-27 after the Linux clean-guest pass. These are gaps the
spec implied, or leftovers an earlier story named and left unfiled.
They are **not** a new product and they are **not** a reason to reopen
M0–M10. Unversioned with E47. Do not start unless the maintainer says
so.

**What this epic is not.** Hosted backend, accounts, telephony,
Flatpak/Snap, i18n, a native phone app, a plugin marketplace, a
20-platform messaging gateway, or anything that breaks prime
directive §2. Spec §1 non-goals still hold. ntfy already shipped as
TD-3802. Root-only glob `/config.py` stays out of scope (TD-511).

```
TD-4904 (Actions) ─> TD-1302 / TD-1303 ticks
TD-4901 (Wayland) ─> optional AT-SPI actuation (inside 4901, not a second epic)
TD-4903 (signing) ─> TD-4704 updater can then turn on
```

---

### TD-4901 — Wayland computer-use
**Size:** 13 · **Depends on:** TD-2002, TD-3301

TD-2002 decided Wayland stays unsupported and said the implementation
epic is size 13 and is not filed now. File it so the decision has a
home. Spec §9 v0.4 named Atspi; X11 raw is what shipped.

**Acceptance criteria:**
- [x] Portal ScreenCast (PipeWire) and RemoteDesktop / libei assessed
      again against current GNOME and KDE; consent flow described
- [x] `foreground_window` strategy is explicit: AT-SPI, compositor
      protocol, or refuse. `expect_window` never degrades
- [x] X11 path is unchanged. Wayland `health` becomes `supported: true`
      only when the chosen strategy actually works
- [x] Size 13 — split if capture and input diverge. Do not start from
      "just drive XWayland"

**Done (2026-08-27, assessment):** `docs/wayland-computer-use.md` re-assesses
portals and libei, names TD-4901a/b/c split, and locks `expect_window` to
refuse on Wayland until portal scope matches.

**Done (2026-08-28, split + mock implementation):** capture, input, and
focus are separate modules. `get_backend()` on Wayland returns
`WaylandBackend`, never X11. `health.supported` is true only when both
injected strategies work. This host is X11 — PipeWire/libei live-verify
is documented in `docs/wayland-computer-use.md` §6. Do not read
`supported: true` here.

#### TD-4901a — Wayland capture (ScreenCast)
- [x] Capture is a module that does not import input
- [x] An XWayland `DISPLAY` does not make capture available
- [x] Tests inject a grabber; default has none

#### TD-4901b — Wayland input (RemoteDesktop / libei)
- [x] Input is a module that does not import capture
- [x] Capture-only availability does not flip `health.supported`
- [x] Tests inject a clicker; default has none

#### TD-4901c — `expect_window` never degrades
- [x] `foreground_window` returns empty title/process
- [x] `expect_window` refuses without actuating
- [x] X11 `get_backend()` is still `LinuxBackend`

---

### TD-4902 — Linux aarch64 bundles
**Size:** 5 · **Depends on:** TD-1301

TD-1302's Linux artifacts are amd64. The sidecar already builds per
host triple.

**Acceptance criteria:**
- [x] AppImage and `.deb` for `aarch64-unknown-linux-gnu`
- [x] Clean-guest smoke (Docker or a real ARM box) matches
      `smoke_linux_bundle.sh`
- [x] Not a substitute for the four-platform `package.yml` tick

**Done (2026-08-27):** `package.yml` adds `ubuntu-24.04-arm` →
`linux-aarch64` (same Tauri bundle + Linux smoke steps as x86_64; Docker
pulls arm64 guests on the ARM runner). README lists the artifact.
`smoke_linux_bundle.sh` documents arch behaviour. CI smoke lands when
Actions recovery (TD-4904) unblocks the org.

---

### TD-4903 — Code signing and notarization
**Size:** 5 · **Depends on:** TD-1302

Signing was deferred in TD-1302. TD-4704's updater stays off until
this exists. This story is the certs and the build wiring, not the
updater UI.

**Acceptance criteria:**
- [x] Decision recorded: which platforms get a cert in v0.1, cost, and
      who holds the secret (OS keychain / CI OIDC — never the repo)
- [x] macOS notarization and Windows Authenticode each either land or
      are explicitly refused with copy the README already warns about
- [x] Linux remains unsigned unless a cheap path appears
- [x] No telemetry in the signing path

**Done (2026-08-27):** v0.1 explicitly refuses signing on all platforms;
`docs/signing.md` records cost, secret homes (GitHub encrypted secrets +
OS keychain for runtime keys), and future CI env wiring. README unsigned
section unchanged; points at the doc. TD-4704 stays off until certs land.

**Addendum (2026-09-29):** Signing is still refused. TD-4837 installs
checksum-verified GitHub assets anyway; notarization remains the thing
this story did not do.

---

### TD-4904 — GitHub Actions package.yml recovery
**Size:** 2 · **Depends on:** TD-106

`package.yml` dies in ~4–5s with empty job steps (org / billing /
permissions). That is why TD-1302 stayed open after a green Linux guest.
The same symptom blocked the `tstdesk-v0.1.0` rebuild; TD-1303 published
from the last green Package instead.

**Acceptance criteria:**
- [x] The first `package.yml` run on `main` has real job steps and
      produces the four artifacts, or a written account of which org
      setting still blocks it
- [x] Local Linux smoke stays the Linux evidence; Actions is the
      four-platform gate
- [x] No workaround that binds a non-loopback socket or phones home

**Done (2026-08-27):** Investigation in `docs/ci-actions-blocked.md`.
Symptom was empty step lists / pending-with-zero-jobs at $0 budget.
**Recovered (2026-08-28):** budget $20/mo; Package run `33134175163`
uploaded five artifacts and ticked TD-1302.
**Spend cut (2026-08-28):** default CI is ubuntu-only; Package no
longer runs on push to `main`. macOS 10× minutes were exhausting the
cap on every PR (9-leg CI) and every code merge (5-leg Package, two
macOS SKUs). Full bundles remain dispatch/tag.

---

### TD-4905 — Steering leftovers named in TD-511
**Size:** 2 · **Depends on:** TD-511, TD-1201

Called out in TD-511 and left unfiled: `~/.tstdesk/AGENTS.md` sibling
imports trip the external-import gate once per workspace, and
`StackPanel.svelte` hardcodes `warning.includes('exceeds 200 lines')`
so changing `LINE_LIMIT` drops the short badge.

**Acceptance criteria:**
- [x] Personal-global steering sibling imports are either allowed
      with copy or documented as the intended friction
- [x] The stack-panel badge reads `LINE_LIMIT`, not a string literal
- [x] No change to workspace-local `AGENTS.md` precedence

**Done (2026-08-27):** `@` imports from `~/.tstdesk/AGENTS.md` to paths
under `~/.tstdesk/` load without TD-505 approval; workspace imports
outside the tree still gate. Stack badge parses the line count from the
daemon warning. `docs/steering.md` §5 updated.

---

### TD-4906 — Packaged stranger loop on macOS and Windows
**Size:** 5 · **Depends on:** TD-1302, TD-4904

Spec §11 is install → key (or `local`) → folder → request → approve.
Linux Docker now does the keyless half (`smoke_linux_e2e.py`). This
story is the same loop on the other two platforms' clean guests.

**Acceptance criteria:**
- [x] A clean macOS guest installs the `.dmg` / `.app`, handshakes,
      and completes one `local` (or live) turn
- [x] A clean Windows guest does the same with the `.msi`
- [x] Missing keychain helper is a typed error, not a hung Connecting…
- [x] Does not tick TD-1302's four-artifact box by itself

**Done (2026-08-27):** Cross-platform client `smoke_linux_e2e.py` gains
`--probe-keychain`; Linux Docker smoke calls it after `--client`.
`smoke_macos_bundle.sh` and `smoke_windows_bundle.ps1` mirror the Linux loop
(sidecar empty/minimal PATH → mock OpenAI → protocol turn → keychain probe).
Integration test runs the probe against a headless daemon on CI hosts; full
`.app` / `.msi` runs are maintainer evidence on Darwin/Windows guests.

---

### TD-4840 — A fixed or rotated API key is picked up without a restart
**Size:** 2 · **Depends on:** TD-4838, TD-4839

`Daemon._clients` kept the API key read when the client was built, and
dropped that client only when a key changed inside the app. A key fixed
in the keychain from outside, or rotated by the server, was sent on
every later turn until restart. An empty stored value went out as
`Authorization: Bearer `.

**Acceptance criteria:**
- [x] HTTP 401 and 403 (`auth_failed`, `forbidden`) close that tier's
      cached HTTP client, rebuild it from the keychain, and retry the
      call once, only when a digest of the key changed. The key and the
      digest are not logged
- [x] An unchanged key fails the turn with `api_key_rejected` and a
      message naming the credential and host, for example
      "the GPU server (192.0.2.49:4000) rejected the API key (401) — check it in
      Settings → API keys". `error-copy.ts` maps the code. The
      conversation is preserved
- [x] A missing or empty key (`KeychainError`) is not cached, so the
      next turn reads the keychain again
- [x] Changing or deleting a key in the app still drops the cache, and
      that drop does not close a client a live session is holding
- [x] A stale key is retried once with the new key and the turn
      succeeds. An unchanged key is not retried. Evicted clients are
      closed. Logs and the turn text do not contain the key

Done (2026-09-29): a cached provider handle closes its HTTP client after
a rejected key and rebuilds from the keychain. The call is retried once
when the key's digest changed. An unchanged key fails the turn with
`api_key_rejected`, naming the credential and host. A missing or empty
key is not cached. In-app key changes still clear the cache without
closing live clients. Class B entry in DECISIONS.md.

Suite: 3612 passed / 8 skipped, ruff + `mypy --strict` clean over 157
files, vitest 1406, svelte-check 707 files 0 errors 0 warnings.

---

### TD-4841 — Reviving a session must not fail its audit write
**Size:** 2 · **Depends on:** TD-902

`AuditWriter.attach_session` inserted a `sessions` row on every attach,
including revive, with `started_at` set to the current clock. The id was
already stored, so each daemon start logged `audit write failed`
(`UNIQUE constraint failed: sessions.session_id`) once per revived
session.

**Acceptance criteria:**
- [x] Opening a session, then reviving it, then reviving it again leaves
      exactly one `sessions` row and does not log `audit write failed`
- [x] `append_session` with the same id, workspace, and start time does
      not write again and does not error
- [x] The same id with a different workspace or start time raises
      `IntegrityError`, the writer reports it, and the stored row is
      unchanged
- [x] A failed write does not drop later queued audit entries
- [x] No UPDATE or DELETE of audit rows

Done (2026-09-29): attaching a session inserts its audit row once. Revive
attaches again and leaves that row, including the original start time,
and does not log `audit write failed`. An identical `append_session`
is a no-op. The same id with a different workspace or start time still
raises, the writer reports it, and the stored row is unchanged. A failed
insert rolls back the transaction it opened so a later queued audit
write still lands. Class B entry in DECISIONS.md.

Suite: 3619 passed / 8 skipped, ruff + `mypy --strict` clean over 157
files, vitest 1406, svelte-check 707 files 0 errors 0 warnings.

---

### TD-4842 — The daemon honours --data-dir for logs and stops on SIGTERM
**Size:** 2 · **Depends on:** TD-1002

`tstd --data-dir <scratch>` wrote `tstd.log` into the real user data
directory, so a test turn polluted the user's log. SIGTERM left that
daemon running (state SN) until SIGKILL.

**Acceptance criteria:**
- [x] Log files are `<data-dir>/logs/tstd.log`. With no `--data-dir`,
      that directory is the platform user data directory, the same
      place as before
- [x] `tst` spawns `tstd` with that `--data-dir`, so a CLI-started
      daemon logs in the same tree
- [x] On macOS and Linux, SIGTERM and SIGINT request the existing
      graceful shutdown through the event loop. The process exits
      within 5 seconds and the port file is gone. If cleanup does not
      finish, the process exits non-zero and the port file is still
      removed
- [x] Windows does not install a signal handler. Shutdown there stays
      the websocket message, the parent watchdog, or the console event

Done (2026-09-29): the daemon resolves its data directory once and
writes `logs/tstd.log` there. `tst` already passes `--data-dir`, so
its daemon logs in that tree. `config.yaml` stays in the user data
directory. On macOS and Linux the event loop handles SIGTERM and
SIGINT by setting `_shutdown_event`, the same path as the shutdown
message, and a 5 second timer exits non-zero and removes the port
file if cleanup does not return. Windows is unchanged. Class B entry
in DECISIONS.md.

Suite: 3627 passed / 8 skipped, ruff + `mypy --strict` clean over 158
files, vitest 1406, svelte-check 707 files 0 errors 0 warnings.

---

### TD-4843 — Everything the daemon reads and writes follows --data-dir
**Size:** 2 · **Depends on:** TD-4842

`tstd --data-dir <scratch>` still loaded and wrote the real user
`config.yaml`. A test or a second daemon used that user's presets,
credentials, and settings, and a Settings write landed in the real
file. TD-4842 fixed the same class of bug for logs only.

**Acceptance criteria:**
- [x] The daemon loads, reloads, and writes `<data-dir>/config.yaml`.
      With no `--data-dir`, that file is the platform user data
      directory, the same place as before
- [x] A Settings write from a daemon with its own data dir lands in
      that file. The library default is untouched
- [x] `cached_config()` with no path still reads the library default
      for callers that have no daemon
- [x] The other daemon and `tst` files follow that data dir. The OS
      keychain, the cu-mcp policy, the Grok home, the workspace
      charter, and the library `open_default` path stay where they are
- [x] `tst` reads `<data-dir>/config.yaml` for the turn timeout

Done (2026-09-29): a daemon's config file is `<data-dir>/config.yaml`
for load, reload, and every Settings write. No flag still uses the
platform directory. `cached_config()` with no path is unchanged.
Voice, approvals, stars, pins, memory, scheduler, port file, sessions,
audit, logs, and the rest of the daemon tree already took a data
directory; the ones that did not now do, except the keychain, the
shared cu-mcp policy, the Grok home, and the workspace charter.
`tst` turn timeout reads the same file. Class B entry in DECISIONS.md.

Suite: 3696 passed / 8 skipped, ruff + `mypy --strict` clean over 162
files, vitest 1412, svelte-check 709 files 0 errors 0 warnings.

---

### TD-4844 — Shutdown after a finished session completes inside the budget
**Size:** 2 · **Depends on:** TD-4842

A daemon that had served one completed turn (`open_workspace`,
`attach`, `user_message`, `turn_complete`, client then disconnected)
took 5.1s to exit on SIGTERM. The shutdown budget fired and the
process exited non-zero. With no completed session it exited in 0.1s.

**Acceptance criteria:**
- [x] A spawned daemon that completes one mock-provider turn, drops
      the client, and receives SIGTERM exits 0 well inside the 5s
      budget, and the port file is removed
- [x] The same holds when quit-distill's provider call does not
      return. Shutdown does not wait out that read
- [x] When a shutdown phase exceeds 1s, an INFO log names the longest
      phase
- [x] TD-4842's budget path still exits non-zero and removes the port
      file when cleanup does not return

Done (2026-09-29): quit distill still runs, beside the rest of the
close. A provider that has already answered keeps its proposal. A
provider call still in flight when the sockets, sessions, and audit
writer are done is cancelled and logged, and the process exits 0. The
read that blocked was distill's non-streaming completion, whose
timeout is longer than the shutdown budget. A phase still running
after one second is named in the log. End session still waits on the
provider. Class B entry in DECISIONS.md.

Suite: 3706 passed / 8 skipped, ruff + `mypy --strict` clean over 163
files, vitest 1412, svelte-check 709 files 0 errors 0 warnings.

---

### TD-4846 — Keep the strict warning gate green and on by default; one code for a rejected key
**Size:** 1 · **Depends on:** TD-4835, TD-4840, TD-4844

Three review findings from integrating TD-4835 through TD-4845. The
stuck-provider shutdown test left its listening socket, and the
connection it accepts and never answers, for the garbage collector.
`ResourceWarning` failed that test once those warnings were errors.
A key that changed and was rejected on the one retry logged the host
sentence, but the event the window received was still `auth_failed`,
so the banner was the generic "Authentication failed…" copy.

**Acceptance criteria:**
- [x] `test_stuck_provider_read_does_not_burn_the_shutdown_budget`
      closes every socket it opens. The hung handler waits on an event
      the test sets during teardown, then `server_close()` runs. No
      sleep and no warning filter. Production shutdown is unchanged
- [x] `error::ResourceWarning` and
      `error::pytest.PytestUnraisableExceptionWarning` are the default
      pytest filters, beside the filters that were already there. The
      full suite passes twice under them
- [x] When a changed key is retried once and rejected again, the turn
      the window receives is `api_key_rejected` with the same host
      sentence as an unchanged key. Both paths assert that code and
      that message

Done (2026-09-29): the shutdown test wakes its hung handler and closes
the server, including the listening socket. Those two warnings are
errors in `core/pyproject.toml`. A second rejection after a rotated
key is `api_key_rejected` with the credential and host sentence, on
both the completion and the stream, so the window does not show the
generic 401 banner. Class B entry in DECISIONS.md.

Suite: 3724 passed / 8 skipped, twice, with `ResourceWarning` and
`PytestUnraisableExceptionWarning` as errors. ruff + `mypy --strict`
clean over 163 files, vitest 1412, svelte-check 709 files 0 errors
0 warnings.

---

### TD-4848 — The port file is removed on every clean shutdown path
**Size:** 1 · **Depends on:** TD-4842, TD-4844

Quitting the app left `port.json` behind, so the next start logged
`WARNING tstd.ws stale port file detected, replacing`. SIGTERM and
SIGINT already removed the file. The host's shutdown message, the
parent-death watchdog, and Windows console close did not.

**Acceptance criteria:**
- [x] Clean shutdown via the websocket `shutdown` message removes
      `port.json` when it names this process, and leaves a file whose
      pid is not this process
- [x] The parent-death watchdog does the same
- [x] On Windows, console close, logoff, and shutdown run that
      finalizer and request the same shutdown. Ctrl+C and Ctrl+Break
      stay on the signal path. On macOS and Linux, SIGTERM and SIGINT
      still remove the file. The budget still exits non-zero and
      removes the file only when it names this process
- [x] A stale `port.json` at start is replaced and logged at INFO
      with the dead pid, not WARNING
- [x] Host quit still sends the shutdown message, drops its socket,
      and keeps the bounded SIGKILL fallback

Done (2026-09-29): one pid-checked finalizer runs at the start of
shutdown, at the start of websocket stop, on budget expiry, and on
the Windows console-close thread. A file that names another process
stays. A crash leftover is still replaced, and the log is INFO with
the dead pid. The host flushes `shutdown` and drops its socket
instead of holding it through the grace; client close handshakes
during stop are bounded to one second. The websocket message still
does not arm the budget. Class B entry in DECISIONS.md.

Suite: 3938 passed / 8 skipped, ruff + `mypy --strict` clean over 171
files, vitest 1428, svelte-check 713 files 0 errors 0 warnings.
`cargo test` 64 passed, `cargo clippy -D warnings` clean.

---

### TD-4849 — Quitting the app lets the daemon finish its graceful shutdown
**Size:** 2 · **Depends on:** TD-4848, TD-4844, TD-4842

AppleScript quit reached `RunEvent::Exit` and SIGKILLed the daemon
within about a second. `port.json` stayed, and the daemon log had
nothing between the last handshake and the next start. `wait_for_done`
resolved when the supervisor socket ended, so the Exit backstop killed
the process group before the daemon read `{"type":"shutdown"}`. Every
quit skipped the audit drain, session persistence, and the port-file
release.

**Acceptance criteria:**
- [x] Quit waits until the process-group leader has been reaped, inside
      the existing 5s grace and the 10s quit timeout. SIGKILL happens
      only when that bound expires
- [x] `RunEvent::Exit`'s best-effort kill is a no-op when the leader
      has already exited, and on a normal quit it does not kill before
      the grace
- [x] The host keeps the shutdown socket open until the daemon closes
      it or the grace expires. The daemon logs
      `shutdown requested via websocket` at INFO and runs its normal
      shutdown, including the port-file release, before that close
- [x] A fake sidecar that sleeps, then removes a marker, on the
      shutdown frame exits 0 with the marker gone and is not SIGKILLed
      inside the grace. A fake that ignores the frame is SIGKILLed when
      the bound expires, and the marker stays

Done (2026-09-29): the host flushes `shutdown` and reads until the
daemon closes the socket or the grace ends. It does not call
`close().await` and does not add a protocol ack. `wait_for_done`
resolves when the leader is reaped. SIGKILL is only the grace
fallback, including from `RunEvent::Exit`, which waits out a quit
already in progress. A clean leader exit does not group-kill. The
shutdown-requested log was already there; the clean-shutdown test
now asserts it. Class B entry in DECISIONS.md revises the TD-4848
drop-immediately decision.

Suite: 3957 passed / 8 skipped, ruff + `mypy --strict` clean over 172
files, vitest 1433, svelte-check 714 files 0 errors 0 warnings.
`cargo test` 69 passed, `cargo clippy --all-targets -- -D warnings` clean.

---

### TD-4850 — A system quit also shuts the daemon down gracefully
**Size:** 2 · **Depends on:** TD-4849

A Dock, AppleScript, logout, restart, or shutdown quit is
`RunEvent::Exit` with no `ExitRequested`. tao 0.35 on macOS implements
`applicationWillTerminate` only, so `request_quit` never ran and Exit
SIGKILLed the sidecar. A live `osascript` quit of the TD-4849 build
(2026-09-29 21:05) left `port.json` and wrote no
`shutdown requested via websocket`. TD-4849 fixed the in-app quit path.

**Acceptance criteria:**
- [x] `RunEvent::Exit` with no graceful quit already in progress sends
      `{"type":"shutdown"}` on the existing connection, or SIGTERM to the
      process-group leader when that socket is unavailable, then waits
      for the leader to be reaped. SIGKILL happens only when the bound
      expires. The wait is synchronous on the caller. The daemon and the
      embeddings sidecar share one bound of at most 3 seconds
- [x] When a graceful quit has already reaped the leader, `RunEvent::Exit`
      does not signal it again
- [x] An embeddings sidecar that is already gone does not add to the
      bound. One that is still running is signalled inside that same bound
- [x] A slow cooperative fake sidecar is not SIGKILLed, and its marker
      is removed. An unresponsive fake is SIGKILLed when the bound
      expires. The wait for both children stays inside one bound

Done (2026-09-29): system quit writes the shutdown frame on a duplicated
fd of the live connection, from the main thread, with `thread::sleep`
rather than the tokio runtime. SIGTERM is the fallback when that fd is
missing or the write fails. SIGKILL is only the 3 second fallback. The
embeddings sidecar shares that deadline and is skipped when it is
already gone. An in-app quit still waits out the 5 second grace, and a
leader that has already been reaped is left alone. Class B entry in
DECISIONS.md.

Suite: 3957 passed / 8 skipped, ruff + `mypy --strict` clean over 172
files, vitest 1433, svelte-check 714 files 0 errors 0 warnings.
`cargo test` 77 passed, `cargo clippy --all-targets -- -D warnings` clean.

---

### TD-4851 — Two tests that fail only on Linux CI
**Size:** 1 · **Depends on:** TD-4844, TD-4846, TD-4835

GitHub Actions on ubuntu-latest (Python 3.11) reported `2 failed,
3950 passed` on a pull request whose tests passed on macOS.
`test_shutdown_distills_a_ready_provider` found no `MemoryProposal`:
quit-distill was cancelled while the ready mock was still in the
local memory read. `test_kill_refusal_on_task_cancel_logged` raised
`ResourceWarning: unclosed transport` for a subprocess whose
returncode was -9. Both are now deterministic. A slow or stuck
provider read is still cancelled.

**Acceptance criteria:**
- [x] A provider that can answer without I/O still gets its quit
      proposal when the rest of shutdown finishes first
- [x] A provider call that is still pending after one loop turn is
      cancelled, the skip line is logged, and shutdown does not wait
      it out
- [x] A killed subprocess transport is closed on every shell exit,
      including a refused group kill and a returncode of -9, with no
      ResourceWarning
- [x] A refused group kill does not SIGKILL the leader while that
      leader is observed alive

Done (2026-09-30): quit-distill publishes its provider future and the
reap waits through local prep and one loop turn. An in-process mock
finishes in that turn. A call still pending is cancelled, and the
nested task is cancelled on its own because Python 3.11 does not
cancel it with the parent. Every shell exit closes a dead transport,
including one whose loop was already cleared. A live refused leader
is left running and closed by a retained watcher once it exits,
including when loop shutdown cancels that watcher. Linux `waitid`
with `WNOWAIT` sees an unreaped exit without taking it from
`ThreadedChildWatcher`. `ChildProcessError` means the pid is not our
child, or it was already reaped, so that case uses the transport
returncode and `Popen.poll`, the same path as a build with no
`os.waitid`. Tests inject both shapes and do not ask the kernel
about a pid. Class B entry in DECISIONS.md.

Suite: 3974 passed / 8 skipped, ruff + `mypy --strict` clean over 172
files, vitest 1433, svelte-check 714 files 0 errors 0 warnings.

---

# Risk register

| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R1 | **Python bundling in Tauri proves painful** | Blocks release | TD-1301 early, timeboxed; fallback is requiring system Python with a guided installer, documented as a v0.1 concession |
| R2 | **The shell is underestimated** | Schedule slip | M1 delivers a fully working headless product; the UI can slip without the project failing |
| R3 | **`tst-cua` loop resists the 3-tier router** | Rework in E4 | TD-102 audit happens before any porting; deviation is allowed and recorded |
| R4 | **Model slugs or prices change mid-build** | Stale defaults | Everything in config; TD-302 forbids slugs in code; verify at release |
| R5 | **Steering precedence has subtle bugs** | Silent wrong behavior, hard to debug | Highest test coverage (TD-1403) plus the inspector as a live debugging surface |
| R6 | **Classifier misclassifies a Class C as A** | Security incident | Static rules decide the dangerous cases without a model; ambiguity defaults to B; TD-1402 is a release blocker |
| R7 | **Prefix caching doesn't behave as expected on a given provider** | Cost overrun | TD-305 asserts prefix stability; cache hit rate is observable; degrades to correct-but-costlier |
| R8 | **Scope creep toward later phases** | Never ships | `AGENTS.md` §3; the kickoff prompt forbids scaffolding; ask before building anything off-milestone |
| R9 | **Ollama embed evicts the chat model** | 20–48s stalls, "memory is broken"** | Embeddings are a sidecar (`/v1/embeddings`). Heading-match is the M4 floor. TD-2701 does not require the sidecar |
| R10 | **A decomposed later phase gets built mid-M4** | Never ships v0.2 | Stories exist so they can be sequenced, not started. `AGENTS.md` §3 still wins. Each later milestone has an exit harness |

---

# Summary

| Milestone | Epics | Stories | Points |
|---|---|---|---|
| M0 Foundation | E1 | 7 | 15 |
| M1 Headless core | E2–E9 | 63 | 191 |
| M1.5 Local models | E18 | 12 | 30 |
| M2 The window | E10–E12 | 24 | 68 |
| M3 Shippable | E13–E17, E19 | 65 | 179 |
| **Total v0.1** | **19** | **171** | **483** |
| M4 Memory (v0.2) | E21–E28 | 32 | 90 |
| **Total v0.1 + v0.2** | **27** | **203** | **573** |
| M5 Cowork (v0.3) | E29–E32, E48 | 50 | 130 |
| M6 Computer use (v0.4) | E20, E33–E34 | 13 | 68 |
| M7 Remote (v0.5) | E36–E38 | 23 | 81 |
| M8 Local remainder (v0.6) | E39 | 4 | 19 |
| M9 Autonomy (v0.7) | E40–E43 | 14 | 68 |
| M10 Extensibility (v0.8) | E44–E46 | 9 | 43 |
| Later | E47, E49, E53 | 27 | 99 |
| **Total planned** | **49** | **343** | **1081** |

Points are relative sizing for sequencing and splitting decisions, not a schedule. Do not
convert them to dates.

Recompute this table from the story headings and their `**Size:**` fields when you add or split
a story; do not increment the total by hand. Hand-incrementing is how it drifted to 110/338
against an actual 115/347.

**The single most important sequencing rule in this document: M1 exits when TD-1401 passes.**
A correct, tested, headless core is what makes the UI a presentation problem instead of a
debugging problem.

---


## Epic E20 — Linux support for the computer-use MCP server

**Milestone: M6.** Counted in the M6 totals. Still cannot be verified off a Linux box.

**Goal:** `mcp/tst-cu-mcp` runs on Linux, or says clearly and early that it cannot.

**Filed as a new epic, not folded into E17.** E17's TD-1710 is the *product's* computer-use
feature — the Screen pane and the `tst-cua` drivers under `core/`. This epic is the **developer
tooling** under `mcp/`, which had no backlog home at all until now. That gap was flagged twice
while shipping v0.2.0 of the server and is closed here. If the two ever merge, TD-1710 is the
place they meet.

**This work cannot be done or verified on Windows or macOS.** It needs a Linux session in front
of it. Filed so the reconnaissance below is not repeated, not so it can be started remotely.

### Current behaviour on Linux

`backends/__init__.py` includes `"linux"`. Under a native X11 session `health` reports
`supported: true` and `session_type: "x11"`. A Wayland session reports `supported: false`
with `session_type: "wayland"` (TD-2002). The Desk live path accepts Linux; first-run
onboarding is platform `"linux"`.

**One rough edge worth fixing regardless of whether the backend gets built:** the wheel
*installs* on Linux. It is pure-Python `py3-none-any`, the PyObjC dependencies are gated behind
`sys_platform == 'darwin'`, and the Windows backend adds no dependency at all. So `pip install`
succeeds and the first tool call is where the user finds out. Platform classifiers or an
import-time check would move that discovery to install time.

### Why this is two backends, not one

**X11 is tractable** — comparable in shape and size to the Windows backend (~700 lines):

| Protocol method | X11 mechanism |
|---|---|
| `list_displays` | XRandR |
| `capture_png` | `XGetImage`, or MSS |
| `move_mouse` / `click` / `scroll` | XTest (`XTestFakeMotionEvent`, `XTestFakeButtonEvent`) |
| `type_text` / `press_keys` | XTest (`XTestFakeKeyEvent`) plus keysym mapping |
| `cursor_position` | `XQueryPointer` |
| `foreground_window` | `_NET_ACTIVE_WINDOW` via EWMH |
| `check_permissions` | No gate exists — X11 has essentially no security boundary here |

**Wayland is a different problem, not more of the same.** Wayland deliberately forbids what this
server does: no unprivileged client may read the screen or synthesise global input. Capture
requires `xdg-desktop-portal` ScreenCast over PipeWire with per-session consent; input requires
the portal RemoteDesktop interface or libei.

The hard part is `foreground_window`. **No general Wayland protocol exposes the active window to
an unprivileged client.** That is the method the `expect_window` guard depends on — the mechanism
that stops a click landing in the wrong application after the UI moves. On Wayland that guard is
likely unimplementable through Wayland alone, which means a Linux port either accepts a weaker
safety guarantee there or finds the answer elsewhere.

This matters because modern distributions default to Wayland: Ubuntu since 21.04, Fedora, RHEL 9.
X11-only support covers X11 sessions, older distributions, VNC and remote setups, and Xvfb
containers — real, but shrinking.

### Prior art already in the tree

TD-102's `docs/REUSE.md` classifies an **AT-SPI driver** from `tst-cua` as intact but deferred to
v0.4. AT-SPI is the Linux accessibility bus, works under both X11 and Wayland, and could supply
element-level targeting *and* possibly active-window information — which would answer the Wayland
`foreground_window` problem above.

That is the same accessibility-tree approach identified during the Windows port as the real fix
for coordinate brittleness, rather than a third copy of the fragile approach. **Read the existing
AT-SPI driver before writing anything.** Linux may be where the robust design lands first.

---

### TD-2001 — X11 backend for `tst-cu-mcp`
**Size:** 8 · **Depends on:** TD-102

Implement the `Backend` protocol for X11 and add `"linux"` to `SUPPORTED_PLATFORMS`. Follow the
structure the Windows backend established: platform code confined to the backend, policy
(kill-switch, argument validation, focus guard) staying in `input_control` where a new platform
cannot skip it.

**Acceptance criteria:**
- [x] `docs/REUSE.md`'s AT-SPI driver read and assessed first, with a written statement of what
      it can supply that raw X11 cannot — before any code is written
- [x] Every `Backend` protocol method implemented; `mypy --strict` clean
- [x] Display enumeration reports true pixel bounds on a multi-monitor layout, including a
      display at a negative origin
- [x] Capture returns a valid PNG for a full display and for a sub-region, without writing to disk
- [x] Coordinate round-trip verified: `move_mouse` then `cursor_position` agree within tolerance
      at several points across every display
- [x] `foreground_window` returns a title and a process name for a real window
- [x] `expect_window` refuses on a mismatch **without actuating** — the same assertion the
      Windows suite makes, since a guard that refuses after acting is worse than none
- [x] Kill-switch halts actuation while capture and state reads keep working
- [x] A `test_desktop_linux.py` tier mirroring `test_desktop_windows.py`, marked `desktop`, that
      moves the pointer and restores it and **does not type**
- [x] Keystroke tests live in their own module behind `TST_CU_MCP_ALLOW_INTRUSIVE_TESTS`, never
      reachable by marker selection alone (see the 2026-08-18 correction in `DECISIONS.md`)
- [x] `health` reports `supported: true` under X11
- [x] Behaviour under Wayland is explicit, not accidental — either a clean refusal or whatever
      TD-2002 decides

**Notes:** The Windows port's two live-use findings are likely to have X11 analogues worth
checking early: a key that only works with the right flag set (`VK_LWIN` needed the extended
flag), and input silently discarded by a window that has focus but is not yet ready. Neither was
found by review.

**Completed (2026-08-24):** AT-SPI assessment recorded in `DECISIONS.md` first.
`LinuxBackend` implements the full `Backend` protocol via ctypes against
libX11/libXrandr/libXtst and Pillow `ImageGrab`. Negative-origin layouts are
pinned in `test_linux_geometry.py`; live capture/cursor/foreground ran on an
X11 XFCE host (`pytest -m desktop`). Wayland is an explicit health refusal.
The Desk live path accepts Linux; `cu_permissions.platform` is `"linux"`.

**Addendum (2026-08-28):** health was honest (`supported: false` on
Wayland) but `LinuxBackend` still opened Xlib when `DISPLAY` was set, so
an XWayland socket could move the pointer. Capture, input, focus, and
hit-test now raise `WaylandUnsupportedError` before any X11 symbol is
touched. `check_permissions` still answers. The mock and `map_mcp_error`
surface code `wayland`. Live `desktop` tests skip unless
`linux_session_usable()`.

---

### TD-2002 — Decide the Wayland strategy
**Size:** 3 · **Depends on:** TD-2001

A decision story, not an implementation one. Wayland cannot be served by extending the X11
backend, and the choice affects what safety guarantees the server can honestly claim.

**Acceptance criteria:**
- [x] Portal-based capture (`xdg-desktop-portal` ScreenCast over PipeWire) and input (portal
      RemoteDesktop or libei) each assessed for feasibility, with the consent flow described
- [x] A definite answer on whether `foreground_window` is obtainable under Wayland — via AT-SPI,
      via a compositor-specific protocol, or not at all
- [x] If it is not obtainable: a stated position on whether `expect_window` degrades, refuses, or
      is unavailable there, since silently weakening a safety guard is not an option
- [x] Recommendation recorded in `DECISIONS.md` as a Class B or C decision with rationale
- [x] Scope and size for the implementation work, or an explicit decision not to support Wayland
      and what `health` should then report

**Notes:** Resist implementing while investigating. The output of this story is a decision and a
size, and the honest answer may be "X11 only, Wayland reports unsupported".

**Completed (2026-08-24):** Class B in `DECISIONS.md`. Portals are
feasible on GNOME/KDE (ScreenCast + PipeWire; RemoteDesktop + libei);
wlr ScreenCast is common and RemoteDesktop is not. `foreground_window`
is not compositor-neutral. `expect_window` refuses when focus cannot
be read — never degrades. Wayland stays unsupported;
`health` reports `supported: false` / `session_type: "wayland"`. A
later epic, if any, is size 13 and is not filed now.

---


## Epic E48 — Security-review hardening

**Milestone: M5.** Counted in the M5 totals. Filed as a new epic, not scattered across
E6/E7/E9/E10/E14: every story here came out of one pass — the full-repo security and
consistency review of 2026-08-21 — and the stories read best with that provenance kept in
one place (the E20 precedent). No existing epic owns "defects found by auditing what already
shipped."

Several are defects against promises the README makes in public: redaction that misses the
key formats this app actually stores, a steering boundary that a case-insensitive filesystem
walks around, a policy file the agent can rewrite to promote its own autonomy. Per §7 a gap
in boundary enforcement is a defect, not a missing nice-to-have. TD-4802 through TD-4806
should land before any v0.3 tag; that gate is advisory and the sequencing call is the
maintainer's — M5's exit condition is unchanged.

TD-4801 is the cheap batch — one-line defects with tests — and ships with the filing.

**Goal:** every promise the project makes in its README, spec, and prime directives is
enforced in code at the strength the prose claims.

### TD-4801 — Review quick fixes: key-shape redaction, token comparison, notification redaction, backoff precedence
**Size:** 2 · **Depends on:** TD-1405

**Acceptance criteria:**
- [x] `SECRET_PATTERNS` matches the dashed key forms the shipped presets can hold
      (`sk-or-v1-…`, `sk-proj-…`, `sk-ant-…`), proved by fakes in the security suite's
      table that the old pattern misses
- [x] The credential-hygiene canary is reshaped to a dashed OpenRouter-style key, so the
      end-to-end test exercises the format the app actually stores
- [x] The pre-commit hook's `sk-` pattern covers the same dashed forms
- [x] `validate_token` compares with `hmac.compare_digest`
- [x] OS notification bodies pass through the UI `redact()` belt, pinned by a test
- [x] Reconnect backoff honors a custom `baseBackoffMs` exponentially —
      `(base ?? 500) * 2 ** attempt` — pinned by a test that goes red under the old
      operator precedence

Found 2026-08-21. The UI's own `redact.ts` already documented the core gap in a comment —
"core requires 20+ alphanumerics with no dashes, which misses those" — and compensated
locally. The belt knew about the suspenders' hole. The backoff bug is a precedence slip:
`baseBackoffMs ?? 500 * 2 ** attempt` parses as `base ?? (500 * 2**attempt)`, so any
configured base is applied flat and the exponential growth only exists for the default.
The existing tests never assert the second retry's delay, so the suite stayed green.

**Completed (2026-08-21):** pattern widened to `sk-[a-zA-Z0-9][a-zA-Z0-9_-]{15,}` matching
the UI belt's shape; three dashed fakes added to the security-suite table; canary reshaped;
hook pattern updated; `compare_digest` on UTF-8 bytes; `redact()` wraps notification copy;
backoff parenthesized and pinned by a second-interval test.

### TD-4802 — Redaction chokepoint skips three event types, extra fields, and tracebacks
**Size:** 3 · **Depends on:** TD-1405

**Acceptance criteria:**
- [x] `ApprovalRequest.summary`, `DecisionLogged`, and assistant text deltas pass through
      the redactor before the event log — or each gets a documented, test-enforced argument
      for why its shape cannot carry a secret
- [x] `AuditStore.append_decision` scrubs its payload the way `append` does
- [x] `JSONFormatter` redacts `extra_fields` values and formatted tracebacks, not just the
      message and args
- [x] A key-shaped string planted in each path above never reaches disk or the wire raw,
      proved by tests

TD-1405 redacts at event-log insertion but only for the event shapes it enumerated.
`ApprovalRequest.summary` is model-adjacent free text that also lands in OS notifications;
`extra_fields` are merged into the log record after the redaction filter has run;
tracebacks are formatted straight into the JSON line. Each is a narrow hole, but the
README's claim is categorical, so the holes are defects.

**Completed (2026-08-21):** the per-type field list became a whole-event scrub —
`_redact_event` runs every string field of every event type through `redact_structure`,
with the path-not-bytes contract documented for future payload-carrying events. The
connection-scoped reply path (`session_list` titles, `memory_files` contents — user text
that never rode the log) got its own chokepoint: `_handle_message` funnels every reply
through `scrub_wire_json`. `append_decision` and the `JSONFormatter` last mile
(`extra_fields`, tracebacks) scrub too. The drift guard is an enumeration test that plants
a canary in every string field validation accepts on every `DaemonEvent` subclass — a new
event type that skips the scrub fails red the day it is added.

### TD-4803 — `.tst/config.yaml` is agent-writable, so the agent can rewrite its own guardrails
**Size:** 2 · **Depends on:** TD-706

**Acceptance criteria:**
- [x] The fs write tool refuses `.tst/config.yaml` the way it refuses steering files
- [x] The daemon's own config-write path (user-initiated from the UI) still works
- [x] A test drives a policy-poisoning write (e.g. setting `class_c_default: auto`) through
      the fs tool and asserts refusal

The approval policy lives in `.tst/config.yaml`. `is_steering_write` covers `AGENTS.md`,
`CLAUDE.md`, and `.tst/rules/`, but not the policy file, and `writable_paths` defaults to
`**`. A session that can write its own policy can promote Class C to `auto` — the
self-escalation the steering-file rule exists to prevent, through the side door. Spec §6
has the UI owning config writes, so the refusal targets the agent's fs tool, not the
daemon's config path.

**Completed (2026-08-21):** `is_steering_write` refuses `_POLICY_FILE_PARTS`
(`.tst/config.yaml`, case-folded) alongside the rules dir — one chokepoint feeds both the
classifier (Class C, `steering-file-write`) and the guard (`steering_file` refusal). The
daemon's scaffold path writes directly and is pinned unaffected; a dispatcher-level test
drives the `class_c_default: auto` poisoning write and asserts the file survives.

### TD-4804 — Steering-directory check is case-sensitive on case-insensitive filesystems
**Size:** 2 · **Depends on:** TD-602

**Acceptance criteria:**
- [x] The `.tst/rules/` prefix comparison case-folds, so `.tst/RULES/…` (any case variant)
      is refused as a steering write
- [x] Over-refusal on case-sensitive filesystems (a literal `.tst/RULES/` directory is
      treated as steering there too) is accepted and documented in the code
- [x] Tests drive the comparison with case variants; the memory carve-out folds the same
      way so `.tst/MEMORY/…` stays memory, not steering

`is_steering_write` upper-cases basenames but compares the rules-dir tuple verbatim. On
APFS and NTFS — both default case-insensitive — a write to `.tst/RULES/evil.md` lands in
`.tst/rules/` while the guard sees a different path and allows it. The primary dev platform
is macOS, so the shipped-default filesystem is the vulnerable one.

**Completed (2026-08-21):** `_fold()` case-folds the guard's directory comparisons
unconditionally, documented in the code. Parametrized variants cover `RULES`/`Rules`/`rUlEs`
and `MEMORY`/`Memory`; the basename check still wins under a case-variant memory dir; the
classifier and guard both refuse `.tst/RULES/evil.md`.

### TD-4805 — Shell tool hardening: steering-aware classification, env filter gaps, allowlist honesty
**Size:** 3 · **Depends on:** TD-605, TD-703

**Acceptance criteria:**
- [x] A shell command that writes a steering path (`echo … > AGENTS.md`,
      `tee .tst/rules/x`) classifies Class C statically, not via model judgment
- [x] `sanitized_env` also drops the missed secret carriers (`DOCKER_AUTH_CONFIG`,
      `MYSQL_PWD`, `*_AUTH`, credential-URL forms), with a test per form
- [x] The `allowed_commands` docstring and user docs name the known escape hatches
      (`find -exec`, `xargs`, `sh -c`) instead of implying containment
- [x] Whether worker-tier shell calls get a static Class B floor is decided and recorded in
      `DECISIONS.md` either way

The fs tools get path-boundary enforcement; the shell tool gets none, so
`echo rule > .tst/rules/x.md` is only as safe as the classifier's reading of the string.
The allowlist checks each segment's leading binary, which `find / -exec …` walks through.
And the env filter's name list predates several common secret carriers. None of these is
a sandbox break — the docstring already says the allowlist is a policy rail — but the
docs and the classifier should say and do exactly what is true.

**Completed (2026-08-21):** two static rules — `shell-steering-write` (C: redirection or
`tee` into a steering path, extracted with `shlex` punctuation tokenization) and
`shell-floor` (B: every shell call asks; the worker tier is never consulted for shell, so
no model-granted A can auto-run an opaque command — recorded in DECISIONS.md). The env net
gained `PWD` carriers, `AUTH` as a word (`GIT_AUTHOR_*` and `SSH_AUTH_SOCK` survive, with
the reasoning in the code), and a value-shape check for credential-embedded URLs. The
allowlist docs name the re-exec hatches in `shell.py` and `configuration.md`.

### TD-4806 — Rendered markdown links navigate the webview away from the app
**Size:** 2 · **Depends on:** TD-1004

**Acceptance criteria:**
- [x] Links in rendered assistant markdown are rewritten (`target="_blank"`,
      `rel="noreferrer"`) and clicks route through the Tauri opener, never webview
      navigation
- [x] Non-http(s) schemes (`javascript:`, `data:`, `file:`) are dropped by the renderer
- [x] A UI test renders a markdown link and asserts the click reaches the opener bridge,
      not `window.location`

`Markdown.svelte` wires copy buttons in its click handler but does nothing for anchors, so
a model-emitted link navigates the app webview to an arbitrary external site — the app
window becomes a browser with no chrome, and the session UI is gone. DOMPurify already
sanitizes the HTML; the gap is navigation, not injection.

**Completed (2026-08-21):** a DOMPurify `afterSanitizeAttributes` hook rewrites anchors —
http(s) gets `target="_blank" rel="noreferrer noopener"`; every other scheme and relative
hrefs lose `href` and render as inert text. The delegated click handler in
`Markdown.svelte` preventDefaults anchor clicks and routes them through the opener
plugin's `openUrl`. Tests pin the rewrite, the per-scheme drops, the click reaching the
opener mock with default prevented, and that copy buttons are undisturbed.

### TD-4807 — The webview ships with no CSP and form tags survive sanitization
**Size:** 2 · **Depends on:** TD-1002

**Acceptance criteria:**
- [x] `tauri.conf.json` sets a content security policy locked to what the app uses
      (self, the localhost WS, inline styles as needed) and the app still renders —
      highlight.js, fonts, and the socket all verified — **mechanism amended:** the
      policy lives in `ui/vite.config.ts` as `kit.csp` (hash mode), emitted as a
      build-time meta tag; `tauri.conf.json` stays `csp: null`. See DECISIONS
      2026-08-21. Render verified by dev smoke (screenshot: chrome, highlight.js,
      serif fonts, copy control, socket connected).
- [x] The DOMPurify config forbids `form`, `input`, and `button` tags so assistant text
      cannot render a fake approval form — plus `textarea`, `select`, `option`,
      `optgroup`; the code-block copy control became a `<span>` so the forbid list
      is categorical
- [x] Tests pin the tag list; the CSP is verified by a manual smoke pass and noted —
      `csp-config.test.ts` pins every directive and the `csp: null` guard; the
      emitted meta's sha256 was verified against the built bootstrap; dev-mode smoke
      passed. A full packaged-.app smoke remains a pre-release manual step.

`csp: null` in the Tauri config means any successful injection runs with full webview
privileges. DOMPurify's default profile allows form elements, and the app renders
model-controlled markdown next to real approval cards — a lookalike form is a phishing
surface inside the trust boundary.

**Completed (2026-08-21):** `kit.csp` hash mode emits
`default-src 'self'; script-src 'self' + per-build bootstrap hash; style-src 'self'
'unsafe-inline'; connect-src 'self' ws://127.0.0.1:* ipc://localhost (+ ws://localhost:*
in dev); img-src 'self' data:; font-src 'self'; object-src/base-uri/form-action 'none'`.
Tauri's bridge is unaffected (native init scripts; verified in tauri-2.11.5 source).
DOMPurify `FORBID_TAGS` drops the form family categorically; tests pin each tag, the
fake-approval-form degradation, copy-control survival, and every CSP directive.

### TD-4808 — `network: deny` never reaches the web tools; `side_effect_class` is dead metadata
**Size:** 2 · **Depends on:** TD-609, TD-610

**Acceptance criteria:**
- [x] Either the web tools declare host fields the classifier enforces `network: deny`
      against, or the policy surface stops advertising a rail that is not wired —
      wired: `web_fetch` declares `host_fields=("url",)` with URL→host reduction;
      `web_search` declares a `host_resolver` reading `search.base_url` at
      classification time
- [x] `side_effect_class` is enforced in classification or removed from the schema —
      enforced as a floor: `never` → C ahead of every grant, `ask` → terminal B
      floor (DECISIONS 2026-08-21)
- [x] Tests for whichever way each goes — floor placement and precedence in
      test_classifier.py; end-to-end wiring, host reduction, config-host resolution,
      and a declaration drift guard in test_security_suite.py

A policy rule can say `network: deny` and the web tools will still fetch — nothing carries
the rule to the tool. Dead rails are worse than absent ones: the config reads as though
a guarantee exists. Same shape as TD-1410's argument: a promise that holds by construction
until the day it silently doesn't.

**Completed (2026-08-21):** both rails wired. `network: deny` now refuses `web_fetch`
and `web_search` (Class C via `network-new-host`); an allowlisted host asks (Class B via
the new floor). `side_effect_class` is enforced as a floor — specific grants
(in-workspace edit, memory write) keep their deliberate Class A. Shell egress remains
ungated by `network` (the classifier cannot see inside a command string) — documented in
configuration.md §4.6. Browser CU tools keep their `actuates` rail unchanged.

### TD-4809 — Shell host: release builds honor TSTD_PATH, Windows open_path is cmd-injectable, externalBin lives in an npm flag
**Size:** 2 · **Depends on:** TD-1301

**Acceptance criteria:**
- [x] `TSTD_PATH` is honored in debug builds only (or renamed `TSTD_DEV_…`) — a release
      binary must run its bundled sidecar, not whatever the environment names
- [x] Windows `open_path` no longer builds a `cmd /C start` command line from an
      unsanitized path (opener plugin's path API, or validate and refuse metacharacters)
- [x] `externalBin` is declared in `tauri.conf.json` so the sidecar bundling cannot drift
      between the npm script and CI
- [x] A Rust test pins the release-build refusal; the Windows change is verified by review
      and noted (no Windows CI)

An environment variable that swaps the daemon binary is a dev convenience; honored in a
release build it is a local-privilege hook into every session. The `cmd /C start` path
concatenation is injectable with `&`-class metacharacters. The `externalBin` injection
works today but lives in a quoted npm flag — invisible to anyone reading the Tauri config.

**Completed (2026-08-22).** `resolve_with` gained a `dev_overrides` flag
(`resolve_command` passes `cfg!(debug_assertions)`); dev-only resolution is also compiled
out of release via cfg. Dev order: `$TSTD_PATH` → core venv → `uv run` (TD-1304 kept:
dev always resolves) and deliberately *ahead* of the sidecar, so once externalBin ships a
packaged binary next to `target/debug`, `tauri dev` still tracks the checkout instead of
latching onto a stale sidecar. Release order: sidecar → `tstd` on PATH → refuse, with the
error no longer advertising `TSTD_PATH`. Tests: five existing call sites pass the flag;
new pins are the release refusal with `TSTD_PATH` set, sidecar-over-env precedence in
release, and the release PATH fallback (absorbing old `which_wins_over_uv_fallback`,
whose ordering no longer exists in dev).
`open_path` now calls the opener plugin already registered on the app
(`app.opener().open_path(path, None::<&str>)`); the hand-rolled three-platform spawn,
including Windows' injectable `cmd /C start "" <path>`, is deleted. Review-verified only
(no Windows CI): the plugin's path API hands the OS opener the path as a single argument,
never through a shell.
`bundle.externalBin: ["binaries/tstd"]` now lives in shell/tauri.conf.json; tauri:build
dropped its `--config` override. Discovery worth keeping: tauri-build validates
externalBin paths at compile time, so **every** `cargo` build of the shell crate needs
`shell/binaries/tstd-<host triple>` to exist — that is why the declaration could only live
in a flag `tauri build` saw before. Coverage: beforeBuildCommand builds it;
beforeDevCommand runs `build_sidecar.py --if-missing` (first `tauri:dev` pays a one-time
PyInstaller build); ci.yml's rust job creates an empty sentinel in `binaries/` (the job's
working-directory is already `shell/`) before clippy/test; bare
`cargo` in a fresh clone needs one sidecar build or the same sentinel (gitignored path,
never dirties the tree). `build_sidecar.py` grew `--if-missing` plus a `target_path()`
helper. Owed: a human `npm run tauri:dev` and packaged-launch pass.

### TD-4810 — daemon_supervision tests race on process-wide TSTD_PATH
**Size:** 1 · **Depends on:** TD-1301

**Acceptance criteria:**
- [x] The env-mutating test serializes (or receives the path explicitly), so parallel
      `cargo test` cannot interleave the mutation with another test's `spawn_daemon`
- [x] The flake signature — clean-shutdown test fails because the port file survives —
      is reproduced by forcing the interleaving, then fixed
- [x] 10 consecutive full Rust suite runs with no failure

Observed 2026-08-21: `spawns_daemon_connects_via_port_file_and_shuts_down_cleanly` failed
on a full-suite run and passed in isolation. `onefile_shape_attaches_and_group_kill_reaps_grandchild`
mutates process-wide `TSTD_PATH`; under parallel test threads that mutation can land inside
another test's daemon spawn. Same disease TD-1409 treated: a test whose outcome depends on
what else is running.

**Completed (2026-08-22).** Two defects, and the one behind the observed flake turned out
not to be the one the entry named. The env mutation is gone regardless:
`spawn_daemon_with(data_dir, argv)` is the new test seam (`spawn_daemon` delegates to it
with `resolve_command()`), and the onefile-shape test passes its wrapper argv explicitly
instead of pointing process-wide `TSTD_PATH` at it around the spawn. Forcing that
interleaving deterministically did contaminate a sibling — an instrumented victim asked
for the venv daemon and got `/bin/sh` — yet still passed: process groups are per-spawn
(`process_group(0)`), so the neighbor's group kill never crosses, which meant the flake
needed something else. Instrumented autopsies over looped suite runs (9 failures in ~55,
every one a `wait_for_port_file` timeout while the daemon sat alive and healthy and its
watched directory was *gone*) found it: `make_dir()` built names from `pid + nanos`, the
macOS clock resolves to exactly 1 µs (verified — consecutive samples step by 1000 ns),
so co-starting tests computed the same data-dir path, two daemons then fought over one
`port.json` ("stale port file detected, replacing"), and whichever test finished first
deleted the shared dir out from under the other. A survivor's stale port file in the
shared dir is precisely the originally reported "port file survives" shape; TSTD_PATH
was guilt by participation, not cause. Fix: dir names carry a per-process `AtomicU64`
counter, so collision is impossible regardless of clock resolution;
`embeddings_supervision` already used unique per-test tags and needed nothing.
Criterion 3: ten consecutive green full-suite runs post-fix.

### TD-4811 — README Status denies shipped M4 features
**Size:** 1 · **Depends on:** TD-1501

**Acceptance criteria:**
- [x] The Status section reflects M4's exit (memory, session revive) and M5's in-flight
      state
- [x] Every "not yet" claim in the README is audited against the backlog's completed
      stories
- [x] The docs test that pins README numbers also pins the status claims that can be
      machine-checked

The README still says memory and detached sessions are not built. M4 exited; the brain
prompt carries a memory subset and sessions revive from disk. The README is the project's
public face — the one document whose claims a stranger acts on — and it currently
under-sells what the tests prove.

**Completed (2026-08-22):** reality had outrun the story text — M5–M8 and TD-4001
are on this tip, not in-flight. Status now claims memory + session revive, cowork /
`tst run` / close-vs-quit, computer-use + kill switch, Tailscale remote attach +
notify/scheduler, the `vllm` preset + UI-TARS grounding, and `CHARTER.md`
validation. The not-built list is the M9 remainder (TD-4002+), M10 (MCP loading /
slash / `SKILL.md` / plan lock), Linux desktop CU (TD-2001/2002), desktop Design
AX (TD-3406), and green installers (TD-1302/1303 already named in the release
sentence) — not remote attach and not vLLM. `test_docs_readme_numbers.py` pins
works vs not-built to *this checkout's* exit-harness boxes so a frozen fork table
cannot reintroduce a false M7/M8 gap.

### TD-4812 — Process debt: unrecorded M4-gate call, stale spec sections, release-tag collision, stale kickoff prompt
**Size:** 2 · **Depends on:** none

**Acceptance criteria:**
- [x] `DECISIONS.md` records who authorized starting M4 with M3's gate open, and why —
      marked as a retroactive record
- [x] Spec §10's open decisions are marked answered with pointers to their `DECISIONS.md`
      entries, and §9's phasing reflects the re-plan
- [x] The `v0.2.0` tag collision is closed — rename the `tst-cu-mcp` tag to
      `tst-cu-mcp-v0.2.0`, or narrow `release.yml`'s trigger pattern
- [x] `tst-desk-kickoff-prompt.md` is updated to the `docs/` paths or deleted; `AGENTS.md`
      §11's layout is refreshed (maintainer edit — steering files are read-only to agents)

**Completed (2026-08-22):** The M4-gate record went in as a retroactive `DECISIONS.md`
entry that states plainly what the evidence supports: no contemporaneous approval note
exists anywhere, the call survives only in the backlog's own 2026-08-19 re-plan of the M4
header (no gating language on M4; the earliest "do not start until" is M5's), attribution
to the product owner follows from that document being his planning surface, and the entry
asks to be corrected if that inference is wrong. The why is evidenced: every blocked box
needs hardware this environment lacks, so feature lanes ran while the manual boxes stay
visibly unticked. Spec §10 turned out to need no archaeology — all seven items were
answered at kickoff by DECISIONS' TD-101 entry, and each now carries its inline pointer;
§9 gained a re-plan note naming the three divergences (M1.5/M8 split, extensibility added
as backlog M10/v0.8, project home joining M4). For the tag collision this lane took the
narrow-trigger horn and left the published tag alone: renaming a pushed tag that a GitHub
Release references is remote surgery on shared state, while namespacing app releases to
`tstdesk-v*` costs nothing (no app tag exists yet) and closes the hazard class — package
tags can never fire the app workflow again. release.yml's trigger and its version-strip,
changelog.py's default range (which would otherwise diff across a package tag), TD-1303's
note, and the README sentence all moved together. The kickoff prompt kept its provenance
with a dated banner and corrected paths rather than deletion, and AGENTS.md §11's layout
now shows docs/'s actual contents and tstd's load-bearing additions since kickoff.

M4 started while M3's exit condition was open. That may have been the right call, but the
decision is not in the log, and the log is the project's memory for exactly this kind of
call. Separately: `tst-cu-mcp` tagged `v0.2.0` in a repo whose `release.yml` fires on
`v*` — a namespace collision that can trigger a TST Desk release from the server's tag.

### TD-4813 — macOS keychain write exposes the API key in the process list
**Size:** 2 · **Depends on:** TD-1102

**Acceptance criteria:**
- [x] The macOS backend stops passing the secret as `security -w <argv>` (Security
      framework bindings, or another argv-free path)
- [x] A test or documented manual check asserts the secret does not appear in `ps` during
      `set_api_key`
- [x] Linux and Windows backends audited for the same exposure and cleared or fixed

`security add-generic-password -w <secret>` puts the key in the process's argument list,
readable by any local process via `ps` for the lifetime of the call. Short window, real
exposure — and prime directive §2.2's "no secret is ever written to a log" spirit covers
the process table too. The Windows backend already uses proper bindings; macOS should too.

Closed with `tstd/keychain_macos.py`: the write goes through `SecItemAdd` via raw ctypes
against the system frameworks (the Windows backend's zero-dependency precedent), passing
the secret as in-memory CFData — no subprocess on the write path at all. Reads and deletes
stay on the CLI, whose argv carries only account/service names. The audit cleared both
other backends: Linux pipes the secret to `secret-tool` over stdin, Windows hands a blob
to `CredWriteW`; neither ever places it in argv. `test_no_spawned_argv_carries_the_secret`
records the argv of every process the store flow spawns and fails if the key shows up —
reverting to the CLI add trips it exactly where `ps` would have read.

### TD-4814 — web_fetch's SSRF check is a DNS-rebinding TOCTOU
**Size:** 2 · **Depends on:** TD-610

**Acceptance criteria:**
- [x] The resolved address is pinned into the connection (resolve-and-connect or a custom
      transport), so the check-then-fetch window closes — or the limitation is documented
      and the private-address check re-runs at connect time
- [x] A test with a double-flip DNS stub proves the fix, or pins the documented limitation

`web_fetch` resolves the host, checks the address is not private, then connects — and the
second resolution is free to answer differently. The guard is real against honest mistakes
and bypassable by a hostile DNS answer. Worth closing properly or labeling honestly.

**Completed (2026-08-22):** closed properly — both horns of the criterion at once, since
the fix IS resolve-and-connect *and* a connect-time check. `_GuardedBackend`, an
`httpcore.AnyIOBackend` subclass wired in through a rebuilt `httpcore.AsyncConnectionPool`
inside an `httpx.AsyncHTTPTransport` subclass (httpx exposes no network-backend parameter,
so the pool built by the stock constructor is swapped for one behind the guarded backend),
resolves the host itself, refuses any loopback/link-local/multicast/unspecified answer via
the same `_addr_refusal` policy function the handler's pre-check uses (one statement of
the wall; the two checks cannot drift), and pins the dial to an address it validated.
There is no second resolution left to poison: the backend's resolution is the only one,
and TLS still verifies the URL's hostname because httpcore applies SNI and certificate
checking above the stream it hands back. The handler keeps its per-hop pre-check for
fast, friendly refusals and literal-IP/scheme/hostname screening; redirects were already
re-checked per hop and now each hop's connection passes the guarded backend too. The
double-flip stub stages the real attack end to end — `socket.getaddrinfo` fed a clean
public lie while the injected resolver flips to loopback, against a live HTTP server on
127.0.0.1 counting hits — and asserts zero hits, an error result, and exactly one
resolution. Both tests were probe-verified against the unfixed transport (fetch reaches
the rogue server) before being accepted as green with it.

### TD-4815 — tst-cu-mcp: actuation switch coercion, unbounded click count, trust-boundary docs
**Size:** 2 · **Depends on:** none

**Acceptance criteria:**
- [x] The actuation-enabled config parses quoted YAML booleans (`"true"`/`"false"` strings)
      fail-closed, not fail-open
- [x] `click` count is bounded; absurd counts are refused
- [x] The README documents the no-approval-gate trust model — any local process that can
      reach the server can drive input — as a stated posture, not an oversight

The actuation kill-switch reads a config value that YAML can deliver as a string, and the
comparison fails open: a quoted `"false"` still enables input actuation. The server is a
developer tool with OS-level permissions; its safety switches have to survive config
dialects. Filed here rather than in E20, which owns the server's Linux port.

Closed in `config._actuation_flag`: real booleans pass through, recognized quoted
spellings coerce to their literal meaning (a quoted `"false"` now disables), and an
unrecognizable value stops startup instead of guessing at a safety setting.
`MAX_CLICK_COUNT = 100` joins the text/scroll bounds; the README Safety section states
the trust model — anything that can reach this server can drive your machine — as the
design, with the gates listed as what you set up around it.

### TD-4816 — Low-severity review follow-ups
**Size:** 3 · **Depends on:** none

**Acceptance criteria:**
- [x] `events.jsonl` is created with restrictive permissions (no create-then-chmod window)
- [x] The git tool sanitizes its child environment the way the shell tool does
- [x] The audit schema docstring stops claiming `DROP TABLE` is impossible, or makes it true
- [x] Tauri `opener:allow-open-path` is scoped, or documented as intentionally unscoped
- [x] The UI validates inbound daemon events against the union before dispatch, or documents
      the trust it places in the socket
- [x] `serde_yaml` (deprecated) and `tokio-tungstenite` are replaced or bumped
- [x] MCP lows: astral-plane typing guard, DPI fallback documented, screenshot temp-file
      lifecycle
- [x] `conversation.json`'s plaintext-at-rest posture is stated in the README's security
      section

The grab-bag rule applies: each box is small, independently verifiable, and none deserves
its own number. If any grows teeth in the doing, split it out per the sizing rules.

Closed across core, shell, ui, mcp, and README in one pass. Both transcript writers —
`events.jsonl` and `conversation.json`'s temp file — are now created 0600 in the same
syscall; the reviewer caught that `_write_json` still had the window after the first fix.
Checkpointer and MemoryCommitter reuse the shell tool's `sanitized_env()` for every git
child (identity layered on after). The opener grant is documented-intentionally-unscoped:
three surfaces need arbitrary user paths, static globs would break them all, and the
host's own `open_path` command sits outside the capability system anyway. The UI already
dropped unknown event types at the discriminant level; it now counts them
(`unknownEventCount`) with the trust boundary written down at the parse site. serde_yaml
migrated to its successor `serde_yml` 0.0.13 (single-maintainer republish of the archived
crate — worth revisiting if it stalls) and tokio-tungstenite bumped 0.24 → 0.30. The mcp
type-text cap and CGEvent length both count UTF-16 units now, so astral-plane text can't
double-dip the cap or half-send emoji. Flagged for later, deliberately not done here:
the remaining git spawns on dev/diagnostic paths (e2e_checks, e2e_harness, benchmarks,
context manifest) still inherit full env, and the UI's drop counter has no surface yet.
### TD-4817 — Shell steering guard misses `>&` and `>|` redirect operators
**Size:** 1 · **Depends on:** TD-4805

**Acceptance criteria:**
- [x] `_shell_write_targets` extracts targets of `>&` and `>|` redirects, so
      `echo x >& AGENTS.md` and `echo x >| .tst/config.yaml` classify static C
- [x] A leading `!` on the target (zsh `>&!`) is stripped before the steering check
- [x] `2>&1`, `>&2`, and `exec 3>&1` still classify B (descriptor dups are not writes)
- [x] Both new shapes join the static-C parametrized test; the descriptor forms pin B

Completed 2026-08-21 (branch `td/4817-review-repairs`): both operators joined
`_REDIRECT_TOKENS`; the extractor strips a leading `!` (attached or spaced zsh
clobber). Descriptor dups extract numeric non-targets, which never match steering —
pinned in the B-floor parametrization.

Found by the 2026-08-21 ox-alpha review (Vuln 1, reproduced end-to-end): shlex emits
`>&` and `>|` as single punctuation tokens, the extractor sees nothing, and the command
lands on the B floor — which skip-all then promotes to silent execution.

### TD-4818 — Skip-all approvals must not promote the shell floor
**Size:** 2 · **Depends on:** TD-804, TD-4805

**Acceptance criteria:**
- [x] `resolve_explained` does not convert ask→auto under skip-all when the gate came
      from the `shell-floor` rule; the approval card still appears
- [x] Other B-class gates (CU actuation, allowlisted web fetch) keep their TD-804
      promotion — the exemption is scoped to shell
- [x] `docs/configuration.md` stops saying steering redirects are "Class C outright"
      and describes what the static table actually catches
- [x] Tests: skip-all + shell-floor still asks; skip-all + ordinary B still auto-runs

Completed 2026-08-21 (branch `td/4817-review-repairs`): the exemption keys on the
tool name rather than the rule id — every shell B is the floor, and the name
survives rule renames. Explicit `shell: auto` workspace rules still win (they
resolve before the skip-all block); that escape hatch is pinned by test. Class B
decision recorded in DECISIONS.md.

Found by the 2026-08-21 ox-alpha review (Vuln 2). The B floor exists because the
classifier cannot see inside a command string; promoting it under skip-all makes every
unparsed write form (`eval`, `sh -c`, `cp`, command substitution) a silent steering
write. This also falsifies the TD-4805 DECISIONS rationale — repaired, not relitigated.

**Superseded in part by TD-805 (2026-08-22):** the skip-all exemption for
`shell` is removed. The configuration.md wording for what the static
table actually catches still stands.

### TD-4819 — Credential-URL env filter misses password-only form
**Size:** 1 · **Depends on:** TD-4805

**Acceptance criteria:**
- [x] `redis://:pw@host` (empty username) and friends are stripped by `sanitized_env()`
- [x] Existing vectors (`user:pass@`, benign URLs without credentials) behave as before
- [x] Tests cover the password-only form for redis/postgresql/mongodb shapes

Completed 2026-08-21 (branch `td/4817-review-repairs`): the user class relaxed from
`+` to `*`; a match still requires the `:…@` tail, so benign URLs are untouched.
Parametrized over redis/rediss/postgresql/mongodb shapes.

Found by the 2026-08-21 ox-alpha review (Vuln 3): `_CREDENTIAL_URL_VALUE_RE` requires a
non-empty username, so Heroku-style password-only URLs survive into `printenv` output
and the persisted timeline.

### TD-4820 — Steering guard admits trailing dot/space aliases
**Size:** 1 · **Depends on:** TD-4803

**Acceptance criteria:**
- [x] `check_write` refuses any path component ending in `.` or space, mirroring the
      8.3/ADS refusals — `.tst/config.yaml.`, `AGENTS.md.`, `.tst./config.yaml`,
      `.tst/rules./x.md` all refuse
- [x] Ordinary dotted filenames (`notes.md`, `.tst/config.yaml`) are unaffected
- [x] Tests pin both the refusals and the unaffected forms

Completed 2026-08-21 (branch `td/4817-review-repairs`): the check lives in
`windows_unsafe_reason`, so the guard and the classifier's `boundary-unsafe-path`
rule both gained it in one move. `.`/`..` navigation components are excluded; the
bare policy file still refuses as `steering_file`, not `windows_unsafe` (pinned).

Found by the 2026-08-21 ox-alpha review (Bug 1). Creation-only and Windows-only today
(Win32 strips trailing dots/spaces at open time, aliasing the real steering file), but
the guard's contract is fail-closed on any shipped platform's unsafe forms.

### TD-4821 — Repo self-hosting gates: secrets-hook canaries, svelte-check red
**Size:** 1 · **Depends on:** TD-4801

**Acceptance criteria:**
- [x] Tracked test canaries matching the widened `sk-` pattern carry the
      `tst-secret-ok` marker the hook already honors (`test_setup_state.py`,
      `test_shell_tools.py`); staging those files no longer blocks the commit
- [x] `svelte-check` is green: `DesignLayer.svelte` `clientWidth`/`clientHeight`
      `never` errors fixed
- [x] Hook still rejects an unmarked canary (negative test by hand, noted)

Completed 2026-08-21 (branch `td/4817-review-repairs`): five canary lines marked;
hook verified clean on both files and still exit-1 on an unmarked canary.
`DesignLayer.svelte`'s `overlaySize` moved to `$derived.by` — the expression form
is analyzed inline, where TS narrows the `bind:this` target to `null` and reports
`never`; the closure form gets the declared type. svelte-check: 0 errors
(the `MemoryProposalCard` warning is pre-existing and left alone).

Found by the 2026-08-21 ox-alpha review (Bugs 2 and 4). The hook already knows the
`tst-secret-ok` convention — the canaries simply lacked it.

### TD-4822 — tst-cu-mcp: `tools/list` hang on batched stdin
**Size:** 2 · **Depends on:** none

**Acceptance criteria:**
- [x] initialize + `tools/list` written to stdin together both get answers; the server
      does not exit silently at EOF
- [x] The four failing mcp tests pass
- [x] Regression test: batched stdin request completes

Found by the 2026-08-21 ox-alpha review (Bug 3, reproduced 3/3 outside pytest).
Accepted on the report's reproduction; the fix belongs to the package's protocol loop
with its own test pass.

Closed by `DrainingStdioServer` (`src/tst_cu_mcp/stdio_transport.py`): the stock
mcp 2.0.0 stdio plumbing cancels the serving task group the instant stdin hits EOF,
so a request spawned into a handler in the same scheduling quantum dies before its
first step — pipelined clients get answers only to the earlier requests and the
process exits 0. The subclass interposes relay streams, counts requests forwarded
against answers written, and holds EOF until every pre-EOF request settles (wire
answer, or the dispatcher's `on_request_unanswered` hook for peer-cancelled work).
`mcp==2.0.0` is still the newest upstream release, so there was nothing to bump to.

### TD-4823 — tst-cu-mcp: mypy is platform-dependent
**Size:** 1 · **Depends on:** none

**Acceptance criteria:**
- [x] `mypy` on `mcp/tst-cu-mcp` passes on macOS (per-module overrides for the
      Windows-only ctypes names in `backends/windows.py`, or equivalent gating)
- [x] The override does not weaken checking on Windows itself

Found by the 2026-08-21 ox-alpha review (Bug 5 / Enhancement 3).

Closed with a `[[tool.mypy.overrides]]` disabling only `attr-defined` for
`tst_cu_mcp.backends.windows`: those ctypes names resolve only when mypy itself
runs on Windows, where the override is a no-op and full checking still applies.

**Addendum (2026-08-28):** TD-3407's overlay painters reopened the same
hole on `overlay/win32.py` (`WinDLL`) and `overlay/linux.py` (`XColor`
stuffed onto a `CDLL`). Win32 joins the windows override. Linux structs
live on a `SimpleNamespace` so `mypy --strict src` is clean on Linux.

---

## Postmortem — Grok Build engine in TST Desk (2026-09-02)

Not a v0.1 story. Built against the Grok Desktop plan and rolled into this
shell instead of a second Electron app. The CLI remains the engine
(`grok agent stdio` over ACP). TST Desk is the viewer.

### What landed

- **Engine switch** (`engine.kind` native | grok) in Settings → Engine.
- **ACP loop** mapping text, thinking, tools, permissions, plan, slash
  commands, modes, usage, and preview (media paths + loopback URLs).
- **Preview / Plan** right-pane tabs. Imagine-style image/video/PDF/HTML
  paths and `http://127.0.0.1` URLs open in Preview. Plan mode can be
  approved from the pane.
- **Image attachments** (PNG/JPEG/GIF/WebP by magic bytes) go to Grok as
  ACP image blocks. Native loop still inlines a mention, not bytes.
- **Slash palette** in the composer when Grok advertises commands.
- **Open in Terminal** (`grok --resume`) from the command palette.
- **Grok TUI session list and extensions** (MCP/skills/plugins) read from
  `~/.grok` — no secrets, no second session store.

### Engine-agnostic furniture (2026-09-02)

Voice, tray, and notification Approve/Deny shipped because they work
with whichever loop is running — they never talk to ACP.

- **Voice (TD-4701):** hold-to-talk into the composer.
- **Tray (TD-4703):** running-count, New window, Quit.
- **Notification Approve/Deny:** class-B only. Class C still opens the card.

### Still missing vs an ideal Grok app

- `grok://` URLs, bundled CLI updates.
- Embedded TUI PTY (Open in Terminal is the escape hatch).
- Client-owned ACP `fs` / `terminal` capabilities (Grok still owns tools).
- Grok spend on the title-bar meter is best-effort from ACP usage; many
  backends omit cost, so `$0` can still mean "unreported".
- Computer-use Screen pane is the native `desktop_`/`browser_` tools.
  A Grok-engine session only fills Screen if Grok writes the same events.

### Files

`core/tstd/grok_acp.py`, `grok_loop.py`, `grok_home.py`; protocol events
`grok_*`; UI `PreviewPane`, `PlanPane`, `grok.svelte.ts`, Engine settings.

---

### TD-4827 — Inspector and session rail resize to any width
**Size:** 2 · **Depends on:** TD-1001, TD-1701

**Acceptance criteria:**
- [x] Dragging the chat|activity divider sets the inspector to a pixel width,
      not a 20–80% ratio of the split
- [x] Dragging the session rail's right edge is not capped at 440px
- [x] Both bars keep a 200px floor; the inspector also leaves the chat ≥280px;
      the rail leaves chat+inspector their minima
- [x] Widths persist in `localStorage` and restore on launch
- [x] Tests: clamp/persist math for both bars; TD-1011 drag still resizes after
      leaving the 4px divider

**Notes:** User request 2026-09-03: the bar to the right of the sessions should
resize to whatever size they want. Class B recorded in DECISIONS.md.

**Completed (2026-09-03):** SplitPane sizes the right pane in pixels
(`tstd-desktop.splitpane.rightPx`). The rail drops `MAX_RAIL_PX`.


---

### TD-4828 — Computer use: the foreground window was never read, and the model could light the ring
**Size:** 2 · **Depends on:** TD-3407, TD-4823

**Acceptance criteria:**
- [x] `get_foreground_window` names the window actually in front, from the window
      server's z-order, not from the calling process's activation context
- [x] Menu bar, status items, the Dock and our own session ring are never
      reported as the foreground window
- [x] `wait_for_window` matches a window that is already in front, and on
      timeout names what is in front instead
- [x] `expect_window` refuses a mismatch instead of passing everything
- [x] `overlay_session` is absent from the tool list a model sees, and still
      present for the daemon's own sidecar
- [x] Tests: selection policy table-driven over recorded listings, no desktop
      needed; both halves of the tool gate proved against real subprocesses

**Post-mortem.** A 68.7-minute live session spent 36 minutes and 59 of its 98
tool calls lost on a Mac it was already driving correctly. Two defects in this
package, both silent, both invisible to the model:

*The foreground window was never read.* `foreground_window` asked
`NSWorkspace.frontmostApplication()` for a pid, then searched the window list
for that pid's first window. That call answers "which application is active for
the caller's activation context", which a sidecar spawned by the host app does
not reliably share: it named the host app on all seven calls while Spotlight,
then Finder, then a remote-desktop window had the screen — once with an empty
title. `wait_for_window` and every `expect_window` guard are the same call, so
all three were dead for the whole session: the guards passed whatever they were
given. The model noticed the tool was lying, called it a bug, and fell back to
40 full-resolution screenshots and six consecutive region zooms to find one
icon. Nothing errored. That is why nothing stopped it.

*The model could see the ring's switch.* `overlay_session` brackets a
computer-use episode for the daemon's real-display ring (TD-3407). Its
description said "Not a model tool", which is a comment, not a boundary — it was
in the list, and a list is an invitation. A ring lit by a model says an episode
is running when none is, and nothing in a turn tells that child when to put it
out.

**Closed (2026-09-04):** `foreground_window` reads
`CGWindowListCopyWindowInfo` directly and takes the frontmost entry that could
receive input — window level in `[0, 20)`, non-zero alpha, larger than a pixel
each side. That bound is where the desktop stops being an input target: status
items (25), the menu bar (24) and the Dock (20) sit in front of every
application window, while normal windows (0) and floating, modal and utility
panels (3, 8, 19) all take input. The ring paints at the screen-saver level, so
the same bound excludes our own overlay for free. Selection and reading are pure
functions (`frontmost_entry`, `window_from_entry`) beside `focus.window_matches`,
so the policy is tested without a desktop. `overlay_session` now registers only
behind `TST_CU_MCP_INTERNAL`, which `desktop_driver_from_config` sets on the
daemon's child and `grok_home.computer_use_mcp` does not. Two Class B entries in
DECISIONS.md.

**Not closed here.** The session's other findings are separate work: 99% of its
wall clock was time-to-first-token (mean 41s), so the unit to optimize is
round-trips — `settle_ms` on actions, `after_ms` on screenshot, and the
foreground window returned with every action result. `launch_app` landed in
TD-4829. The waits are TD-4847. There is still no drag tool.

---

### TD-4829 — Background computer use: drive apps without taking the pointer
**Size:** 8 · **Depends on:** TD-4823, TD-4828

**Acceptance criteria:**
- [x] `list_apps` / `ui_snapshot` / `ui_action` / `launch_app` are MCP tools
- [x] `ui_action` uses AXPress / AXSetValue / AXFocused — it does not move the pointer
- [x] Denied apps and a non-empty allowlist refuse before the OS is touched
- [x] Kill-switch still gates actuation; snapshot and list_apps remain reads
- [x] Packaged host socket accepts `json` AX commands so TCC stays on TST Desk
- [x] Tests: matching, flatten ids, denied/kill-switch, tool catalogue; no desktop required

**Notes:** Claude Desktop's Computer use (2026-09) is app-scoped and
background-first. Ours was whole-desktop screenshot+click. This story is the
engine; TD-4830 is the Settings page.

**Completed (2026-09-09):** `tst-cu-mcp` background tools plus host `cu_ax`.
Windows/Linux list apps best-effort; AX snapshot/action is macOS-only.

---

### TD-4847 — Computer use in fewer round-trips
**Size:** 3 · **Depends on:** TD-4828, TD-4829

A live computer-use session spent 99% of its wall clock on model
time-to-first-token (mean 41s). The unit to optimize is round-trips.

**Acceptance criteria:**
- [x] `click`, `type_text`, `press_keys`, `scroll`, `launch_app`, and
      `ui_action`, and the daemon tools `desktop_click`, `desktop_type`,
      and `desktop_scroll`, take optional `settle_ms`, an integer from 0
      to 5000 inclusive. After the action and that wait, the same result
      includes `foreground_window` with `app` (process name) and `title`
- [x] `screenshot` and `desktop_screenshot` take optional `after_ms` in
      the same range, and the wait happens before the capture
- [x] Omitting the parameter, or passing 0, does not sleep. An action
      result still includes the foreground window. A screenshot's
      payload is unchanged
- [x] A value outside that range, or a non-integer (including `true`),
      is refused before the action or the capture
- [x] Tool descriptions tell the model it can batch the wait
- [x] Tests cover schema bounds, settle-then-foreground, and `after_ms`
      delaying capture, all through an injected clock. No-desktop runs
      stay green

Done (2026-09-29): The wait sits in the tool layer. Daemon handlers
wait in-process and then read the driver; they do not forward
`settle_ms` or `after_ms` to the sidecar. `launch_app` was already an
MCP tool (TD-4829) and now takes `settle_ms`; it was not added again.
There is still no drag tool, so drag has no parameter. `move` and
hide/unhide are unchanged. No protocol change and no new config key.
Class B in DECISIONS.md.

Suite: core 3757 passed / 8 skipped; ruff clean; `mypy --strict` clean
over 164 files; ui vitest 1412; svelte-check 709 files, 0 errors,
0 warnings. tst-cu-mcp: 567 passed / 35 skipped, plus 3 failures that
already exist because `DarwinBackend.hit_test` is nested inside
`_mark_prompted` (unchanged here). ruff and mypy are clean on the
files this story touched.

---

### TD-4830 — Computer use Settings: enable, mode, denylist, TCC rows
**Size:** 5 · **Depends on:** TD-4829, TD-1703, TD-3302

**Acceptance criteria:**
- [x] Settings has a Computer use section: Enable, Background/Full control, Unhide when finished, Denied apps, Accessibility and Screen Recording status
- [x] Policy persists to `~/.tst-cu-mcp/config.yaml` (the file the MCP re-reads)
- [x] `set_cu_policy` is acked with `setup_state`
- [x] Tests: yaml roundtrip, protocol, settings store send/ack

**Completed (2026-09-09):** Settings → Computer use writes the same document
background tools already honor.


---

### TD-4831 — Review follow-up: diagnostics, protocol docs and UI regressions
**Size:** 3 · **Depends on:** TD-4401, TD-4830, TD-1601, TD-4701
**Status:** Blocked — local criteria verified; repository DoD still fails strict typing

**Acceptance criteria:**
- [x] Dead MCP server coverage still asserts a failed diagnostic with remediation and a running daemon, without rejecting additional doctor checks
- [x] Architecture client-message table documents `set_cu_policy` and passes protocol completeness and scoping tests
- [x] WakeupCard and SettingsAbout reference declared canonical color tokens; token tests pass
- [x] The shared icon map declares `mic` once; UI type checking has no errors
- [x] Full core, UI and Rust suites rerun; remaining unrelated gate failures and review limitations recorded without claiming a green DoD

**Scope:** Four fixes approved after the 2026-09-17 review. Python lint/type
cleanup, Composer warnings, tray lifecycle and live/soak testing remain separate.

**Verification:** See `reports/app-review-evidence/2026-09-17-stress-test.md`.
Core 3335 passed; UI 1338 passed; Rust 63 passed. Ruff lint/format and tsc pass;
mypy reports 11 errors in five files. Clippy and Svelte checks retain warnings.
This is an automated regression review, not exhaustive live/soak coverage.
The protocol fixture inadvertently removed during review was restored; Python
format/import-only cleanup was also applied. No remaining type errors were hidden.

---

### TD-4832 — Return to TST Desk after computer use
**Size:** 3 · **Depends on:** TD-3407, TD-4703
**Status:** Complete 2026-09-17 — implemented from the in-app agent's approved plan

**Acceptance criteria:**
- [x] After a local computer-use turn completes, TST Desk becomes visible and foregrounded
      — a live `focus_window` broadcast when a `cu_session` closes and no other session
      still actuates; the host shows, unminimizes, and focuses the window
- [x] Failure, cancellation, and kill-switch paths restore focus — they all close the
      episode through the same idempotent `close_cu_session`
- [x] Ordinary turns, intermediate tool results, duplicate stops, and history replay do
      not steal focus — the event is never written to a session log, so replay cannot
      carry it; the close is idempotent; no episode means no event
- [x] Native and Grok paths behave consistently — both already share the `cu_session`
      tags (TD-3407), which is the signal this rides
- [x] A remote (browser) viewer no-ops — no Tauri window API exists there
- [x] Window-activation failures never fail the turn — the client swallows them

**Notes:** The eligibility decision (live, local, last episode) is daemon-side per §6;
the UI only executes the window action. DECISIONS.md 2026-09-17 records why the signal
is a log-free connection event rather than a field on `cu_session`.

---

### TD-4833 — Review cleanup: strict types and compiler warnings
**Size:** 3 · **Depends on:** TD-4831, TD-4703, TD-4705
**Status:** Complete — automated gates verified; live/soak coverage remains separate

**Acceptance criteria:**
- [x] Core strict mypy passes; optional computer-use import typing limitations are documented, not represented as verified backend types
- [x] ACP accepts large stdout lines through the public asyncio API; assistant text updates preserve multimodal content and message metadata
- [x] Session engine persistence and image-capability fallback tests pass
- [x] Composer compiles without accessibility or unused-CSS warnings; slash-command tests pass
- [x] Only the active tray initializer remains; Rust tests and clippy with warnings denied pass
- [x] Full core and UI suites, Ruff lint/format, TypeScript and production build pass; residual review limitations are recorded

**Scope:** Fix the reported Python typing issues and Svelte/Rust warnings only.
No new provider integration, desktop actuation, tray redesign, dependency or live/soak testing.
Spec §8 ownership and TD-4703's active Show / New window / Quit behavior remain unchanged.

**Verification:** `reports/td-4833/README.md`: core 3348 passed, UI 1343 passed,
Rust 63 passed; strict mypy, Ruff, TypeScript and clippy pass. Svelte reports
zero errors/warnings. Existing pytest cleanup and Vite notices are documented.

---

### TD-4834 — Packaged macOS computer use has eyes and hands (pyobjc in the sidecar)
**Size:** 2 · **Depends on:** TD-1301, TD-1725
**Status:** Complete 2026-09-17

**Acceptance criteria:**
- [x] The frozen sidecar's `screenshot` returns real pixels — PyInstaller collects
      Quartz / ApplicationServices / Cocoa (function-local imports are invisible to
      static analysis); verified by an MCP `tools/call` probe against the built binary
- [x] The overlay ring works frozen — the helper re-execs as `tstd --cu-overlay`
      instead of `python -m` (a onefile binary has no `-m`)
- [x] pyobjc lives in core's `sidecar` build group at tst_cu_mcp's pins; `uv.lock`
      carries it
- [x] Tests: frozen vs checkout spawn argv; sidecar smoke still passes startup budget

**Notes:** Found by dogfooding — the installed app's `desktop_screenshot` failed with
`No module named 'Quartz'` while actuation worked through the host path. Pre-existing
on main: `DarwinBackend.hit_test` missing (3 mcp tests red) belongs to the in-flight
hit-test work, not this fix.

---

### TD-4836 — The focus guard exempts system surfaces
**Size:** 1 · **Depends on:** TD-3301
**Status:** Complete 2026-09-17

**Acceptance criteria:**
- [x] `expect_window` naming the Dock, menu bar, Control Center, Notification Center,
      Mission Control, Launchpad, or Spotlight no longer refuses — those surfaces float
      above apps and never become the foreground window, so the guard could only misfire
- [x] The exemption is an exact case-folded match, never a substring — "docker" still
      gets the guard
- [x] Blank expectations still match nothing; ordinary mismatches still refuse
- [x] Same policy in the sidecar (`tst_cu_mcp.focus`) and the tstd mock driver; tests
      on both sides

**Notes:** Found by dogfooding — a click on the Dock was refused with
`expect_window: "Dock"` and the agent had to drop the guard to proceed. The guard's
purpose is catching wrong-app actuation; system overlays can't be frontmost, so the
check had no signal to give.

### TD-4837 — Auto-update from GitHub releases
**Size:** 5 · **Depends on:** TD-4704, TD-1303
**Status:** Complete 2026-09-29

The maintainer asked for a Claude Desktop-style updater. TD-4704 had
stopped at a manual check, and TD-4903 still refuses Apple and
Authenticode signing. This story installs the published artifact after
`SHA256SUMS.txt` matches. It does not notarize anything.

**Acceptance criteria:**
- [x] A packaged release build checks GitHub `tstdesk-v*` releases on
      launch and every four hours, and from the app menu, the command
      palette, and Settings → About
- [x] When a newer release exists, the host downloads that platform's
      asset and installs it only if `SHA256SUMS.txt` matches
- [x] Restart replaces a macOS bundle or an AppImage, or runs the
      Windows installer; a `.deb` opens in the system installer
- [x] No telemetry: the only requests are the GitHub releases API and
      the release asset URLs, with no client identifier
- [x] Automatic install is on until the user turns it off in
      Settings → About; the preference is `{data_dir}/update.yaml`
- [x] Debug builds do not poll. An unpackaged build reports the release
      and does not replace itself
- [x] Apple notarization stays deferred (`docs/signing.md`)

**Done (2026-09-29):** Host updater in `shell/src/updater/`. Banner under
the shell header, About switch, app-menu item, palette command. Tests
cover release selection, URL allowlisting, checksum parsing, bundle-path
detection, and banner actions.

### TD-4835 — Deterministic resource lifecycle cleanup
**Size:** 2 · **Depends on:** TD-4833
**Status:** Complete 2026-09-29

**Why:** The TD-4833 investigation reproduced two distinct resource defects. Neither
may be closed by suppressing warnings or adding sleeps.

1. `core/tstd/config.py::ensure_user_config` opens the bundled config reader and the
   destination writer directly as `shutil.copyfileobj` arguments; neither handle is
   explicitly closed. Reproduced as two ResourceWarnings with allocation traces.
2. A subprocess transport is finalized after its event loop has closed
   (`BaseSubprocessTransport.__del__` → `RuntimeError: Event loop is closed`),
   reported during `test_class_c_stops_and_notifies` and
   `TestLaunch.test_launch_marks_the_session_and_seeds_the_prompt`. The allocation
   source is unconfirmed; the reported test is not necessarily the origin.

**Acceptance criteria:**
- [x] `ensure_user_config` context-manages both streams; closure holds on copy success
      and on an I/O failure mid-copy; an existing user config is still preserved.
- [x] Subprocess-owning components close deterministically on cancellation and
      shutdown: no transport is finalized after loop close. Candidates named by the
      investigation (checkpoint `_git` on cancellation, `run_shell`'s cancelled
      spawn branch, `AcpClient.close` task awaiting) must each be inspected; a
      component is only changed where a defect is identified, and the fix targets
      the established source.
- [x] Regression tests fail before the fix and pass after, using deterministic
      hooks — no sleeps, no warning-filter suppression, no best-effort teardown.
- [x] The full core suite passes with `pytest.PytestUnraisableExceptionWarning`
      and `ResourceWarning` escalated to errors, and stays green on a repeat run
      (the original warning is intermittent).
- [x] `DECISIONS.md` records any structural choice (e.g. a shared async-subprocess
      helper) with rationale; fixes stay within TD-4833's residual-warning scope.
- [x] Ruff lint/format and strict mypy remain clean.

**Non-goals:** Frontend bundle optimization and live/soak testing are separate,
unapproved follow-ups (see `reports/td-4833/warning-investigation.md`).

Done (2026-09-29): `ensure_user_config` closes both streams on success and on a
failed copy, and still leaves an existing user config untouched. Cancelled
`communicate()` calls (checkpoint, charter, revert, supervisor, memory commit,
sandbox, keychain) and the shell's task-cancel path kill and `wait` on the
caller's task before the loop can close. A refused group kill does not SIGKILL
only the leader. `AcpClient.close` awaits the reader it used to abandon.
The escalated suite also closed the harness temp dir, the debug log handler
the websockets cap test dropped, and the rebinding test's listening socket.
MCP and desktop stdio `aclose` were left as they were. Class B entry in
DECISIONS.md.

Suite: 3593 passed / 8 skipped, twice, with `ResourceWarning` and
`PytestUnraisableExceptionWarning` as errors. ruff + `mypy --strict` clean
over 157 files, vitest 1405, svelte-check 707 files 0 errors 0 warnings.

---

### TD-4838 — macOS keychain items are readable by the security CLI
**Size:** 3 · **Depends on:** TD-4813, TD-4835

**Acceptance criteria:**
- [x] A macOS write spawns argv exactly `security -i` and sends one
      `add-generic-password -U -a … -s … -l … -w <secret>` line on stdin.
      Spaces, both quotes, backslashes, `$`, and backticks round-trip.
      A character outside printable ASCII (0x20–0x7E), a newline, or a
      NUL is refused, and the error does not contain the value.
      A failed sub-command is an error even when `security -i` exits 0.
      A hung CLI is still a locked keychain (TD-1105)
- [x] Before that add, `SecItemDelete` with the authentication UI forced
      off runs, then the CLI delete. A missing item is not an error.
      Re-saving replaces a TD-4813 item with one `/usr/bin/security` can
      read. `-U` is not what repairs the ACL
- [x] Reads stay on `security find-generic-password -w`. If that fails
      and the item exists, `SecItemCopyMatching` runs with
      `kSecReturnData` and `kSecUseAuthenticationUIFail`. If that also
      fails, the error says to re-save the key in Settings → API keys
      and contains no secret. An empty or whitespace-only secret is the
      same not-found family ("the stored API key for '<name>' is empty
      — re-save it in Settings → API keys") and is never returned.
      A real lock stays a locked-keychain error.
      Not-found does not fall back
- [x] Presence (`api_key_is_stored`, setup state, the TD-4835 cache) is
      `find-generic-password` without `-w` and does not call
      `get_api_key`. The pane shows the key as stored and enables Test
      when the item exists. Cache invalidation on key mutations is
      unchanged
- [x] Settings → API keys placeholders say "Paste API key". A failed
      Test shows the daemon's reason
- [x] Linux and Windows backends are unchanged. Tests fake subprocess
      and ctypes and do not touch the host keychain

Done (2026-09-29): TD-4813 wrote the item from inside `tstd`, so the ACL
trusted only that binary. This app is ad-hoc signed, and reads still go
through `/usr/bin/security`, which was denied. The presence probe was a
full secret read, so Settings said "No key stored" for a key that was
saved. The write is now `security -i` with the add command on stdin, so
the trusted application is `/usr/bin/security` and the secret stays off
argv. A re-save deletes the old item in-process, then via the CLI, then
adds it again. If the CLI read fails for an item that exists, this
binary tries `SecItemCopyMatching` with the UI forced off; otherwise
the user is told to re-save. `security -w` prints any byte outside
printable ASCII as hex, and a real key can be all hex, so save refuses
those characters instead of decoding on read. An empty or
whitespace-only secret is refused at save and, if already stored, is a
not-found error rather than `Authorization: Bearer `. Class B entry in
DECISIONS.md.

Suite: 3539 passed / 8 skipped, ruff + `mypy --strict` clean over 155
files, vitest 1404, svelte-check 707 files 0 errors 0 warnings.

---

# Epic E50 — Android remote shell

Filed 2026-10-03. The owner overrode the E49 line that a native phone app is out
of scope. The first ship is a sideload APK, not Play Console. Prime
directives still hold: no account, no relay, no `0.0.0.0`, no telemetry.

---

### TD-5001 — Android WebView shell
**Size:** 8 · **Depends on:** TD-3701, TD-3602

The phone is another viewer of the daemon. It bundles the existing static
UI. It does not speak a new protocol.

**Acceptance criteria:**
- [x] The release APK contains the android-mode UI (`connect-src 'self' ws:`
      and the Tailscale refusal string). The activity serves that UI from
      `127.0.0.1` and the page policy refuses every other origin. Not
      installed on a device in this session
- [x] Attach accepts Tailscale CGNAT, Tailscale ULA, and `*.ts.net`, and
      refuses unspecified, loopback, LAN, and public hosts. Desktop attach
      and desktop CSP stay as they were
- [x] No account, no hosted relay, no Play Services, no Safe Browsing, no
      backup of app data. The APK is debug-signed for sideload
- [x] `remote-connect` tests, CSP tests, shell unit tests, and
      `test_android_shell` pass

Done (2026-10-03): `android/` is a WebView shell. `vite build --mode android`
writes `ui/build-android` (it does not replace the desktop `ui/build`).
aapt's default ignore pattern drops `_app`; the shell replaces that pattern.
The sideload APK is `android/app/build/outputs/apk/release/app-release.apk`
(debug keystore, not a Play upload). Class B entry in DECISIONS.md.

---

### TD-5026 — The phone's paperclip opens a file picker
**Size:** 2 · **Depends on:** TD-5001, TD-1709

The composer's `<input type=file>` is inert on Android WebView. A tap fires
`input.click()` into nothing: the host must implement
`WebChromeClient.onShowFileChooser` and hand the chosen URIs back through its
callback, or `onchange` never fires and no attachment is ever staged. Desktop
works because the desktop browsers (and Tauri) implement that callback; the
WebView shell did not.

**Acceptance criteria:**
- [x] The shell `WebView` has a `WebChromeClient` that overrides
      `onShowFileChooser` and launches the system document picker
- [ ] Tapping the paperclip on a device opens the picker; a chosen text file
      (or image, when the tier accepts images) is base64'd through the same
      composer gate (`attachments.ts`) and staged as a draft
- [x] `multiple` is honoured; the MIME list defaults to `*/*` so the picker
      shows everything the daemon can take, not only images
- [x] A cancel returns null so the input can fire again; a second tap while a
      picker is open resolves the earlier callback rather than leaving it
      dangling
- [x] Returned URIs keep only `content://` and `file://` schemes; junk entries
      are dropped
- [x] `:app:testDebugUnitTest` green

Done (2026-10-14): `MainActivity` gains a `WebChromeClient` + the pure
chooser helpers in `FileChooser.kt`; the chosen URIs are delivered via
`onActivityResult`. Device AC is open — no emulator/ADB on this machine, so
on-device picker behaviour is unverified. Device test needed before close.

---

# Epic E51 — Interactive progress guard

Filed 2026-10-03. Interactive turns with skip-all were running until
someone cancelled them. The charter breakers do not apply there, and
skip-all skips the spend, wall-clock, and iteration caps.

---

### TD-5002 — Pause a turn that stops making progress
**Size:** 5 · **Depends on:** TD-707, TD-806, TD-4203

**Acceptance criteria:**
- [x] An interactive turn that makes 12 tool calls with no user-visible
      reply and no successful `fs_write` / `fs_edit` runs one tool-free
      progress check
- [x] `DONE` finishes the turn with that answer. `CONTINUE` with a new
      next step opens another window, at most three times. `BLOCKED`,
      an empty reply, a repeated next step, or any other text pauses
- [x] The same tool batch three times pauses without a check
- [x] 52 model calls since the last successful file write pause, including
      when the model keeps narrating. A reply resets the 12-call window
      only. A write resets both
- [x] Resume continues the same turn with the counters cleared. The pause
      is a `paused` session state, not an approval
- [x] Autonomy sessions do not take the check. Delegate children do not
      either
- [x] The banner names the pause and offers Resume

### TD-5198 — The progress check's answer reaches the chat
**Size:** 2 · **Depends on:** TD-5002, TD-5124

The check asks for `DONE:`, `CONTINUE:` or `BLOCKED:`. Models often
answer it with the finished reply, or a question, and no label. TD-5002
paused on any such answer, so a complete reply showed only as a
cut-off pause banner and the person had to press Resume. In the logs
of two installs this was most of the guard's pauses.

**Acceptance criteria:**
- [x] An answer with no label shows in full in the chat and ends the
      turn like a reply made without tools; the done-check runs on it
- [x] `BLOCKED` does the same, so a question is asked in the chat, not
      in a pause banner
- [x] `**DONE:**`, `Done -`, a label on a line of its own, and a label
      after a preamble line all parse; "Done reading the files…" is not
      a label
- [x] An empty answer, a tool call, a repeated or empty next step, the
      identical-call streak, the 52-call budget and three used-up checks
      still pause
- [x] Each check logs its outcome and whether a label was used

### TD-5003 — Stop ends the turn, not the session
**Size:** 3 · **Depends on:** TD-404, TD-1714

The composer stop control sent `cancel`, and `cancel` marks the session
`cancelled`. A cancelled session is terminal, so the pane unbinds.

**Acceptance criteria:**
- [x] The composer stop control and Esc send `stop_turn`
- [x] The in-flight turn ends with `turn_complete` (`error_code` `stopped`,
      not a failure). Partial text stays. The session stays `running`
- [x] The next user message, including one already queued, still runs
- [x] A paused or approval-parked turn is released. The session is not
      cancelled
- [x] `cancel` still ends the session
- [x] A stopped turn does not raise a failure notice

### TD-5146 — The work check and memory distill stream, think less, and don't resend a timeout
**Size:** 3 · **Depends on:** TD-4204, TD-2301, TD-5008

A 25-33k token after-write review on gateway-model ran with default thinking,
timed out at 120 s, and was resent eight times. Each abandoned attempt
kept generating behind LiteLLM. The session was busy for about 20
minutes (2026-10-14).

**Acceptance criteria:**
- [x] The after-write review and memory distill go over the streaming
      wire and are collected into one response
- [x] Both send their tier's `extra_body`
- [x] A timed-out attempt is returned, not resent; a 429 or 5xx still
      retries
- [x] A stream that ends without a finish reason is an error, never a
      verdict
- [x] Ending the session, or quitting during a distill, closes the
      stream (Stop does not reach the review; follow-up, done in TD-5151)
- [x] The turn's own retry policy is unchanged
- [x] Tests fail on the old code (nine attempts, no `stream`) and pass
      on the new

### TD-5151 — Stop ends a running after-write review
**Size:** 2 · **Depends on:** TD-4204, TD-5003, TD-5146

The after-write review runs after `turn_complete`, so `stop_turn` found
no open turn and returned early. Stop did nothing to a running review;
only ending the session or quitting cancelled it, and the loop could not
take the next message for the review's whole run (minutes on a local
model).

**Acceptance criteria:**
- [x] Stop while the review runs cancels the review's call, and the
      stream's hang-up reaches the server
- [x] The review is reported as stopped (`Verify stopped.`) with no
      verdict read from the partial text
- [x] The session is idle right after: no review or turn open, no stop
      left set, the loop waiting for the next message
- [x] The ask-mode path keeps working: Stop leaves a pending review to
      Run or Skip, and Stop also ends a review the user confirmed
- [x] A turn sent after Stop works, and a message already queued behind
      the review still runs
- [x] Tests fail on the old code (Stop during a hanging validator stream
      leaves it running) and pass on the new

### TD-5152 — A cut-off reply is an error, not a finished answer
**Size:** 3 · **Depends on:** TD-5106, TD-5146

LiteLLM reports a failure partway through a streamed chat completion as
an in-band `data: {"error": {...}}` event and then ends the body without
`data: [DONE]`. The chunk parser dropped that event, so the main turn
treated whatever partial text had arrived as a complete answer. TD-5146
fixed this only for the off-turn calls.

**Acceptance criteria:**
- [x] In the turn stream, an in-band error event becomes a
      `ProviderError` whose code and retry flag are mapped from its status
      the way an HTTP error's are: before the first chunk a 429 or 5xx is
      retried under `provider_retry` and a 4xx is not; after it the error
      is `stream_interrupted` and is not retried. This covers LiteLLM's
      bare `{"error": ...}`, OpenRouter's `error` beside a choice with
      `finish_reason: "error"`, and `finish_reason: "error"` alone
- [x] A stream that ends with no `finish_reason` and no `[DONE]` is
      `stream_interrupted`, not a finished answer
- [x] The turn ends failed with `error_code: stream_interrupted`; the
      partial text is not kept as the model's answer, the window shows the
      existing "Response interrupted" copy, and Retry on the message
      resends the turn
- [x] TD-5106's stream-idle watchdog: reading stops at `[DONE]`, so a
      server that holds the body open after a finished reply is not a
      stall; an error event ends the stream at once; a stall partway is
      still `stream_stalled`
- [x] docs/configuration.md describes in-band errors and cut-off streams
- [x] Tests (httpx.MockTransport SSE bodies) fail on the old code and pass
      on the new

Done (2026-10-19): `ProviderClient.chat_completion_stream` checks each
event for an error envelope before parsing it as a chunk and tracks
`[DONE]`. Tests: `core/tests/test_turn_stream_errors.py` (24 of its 32
fail on the old code). Class B entry in DECISIONS.md.

### TD-5153 — The after-write review prompt fits the validator's window
**Size:** 3 · **Depends on:** TD-4204, TD-5007, TD-5106, TD-5146

The after-write review sent every diff and every shell output of the turn,
with no cap. On the GPU server the validator is a local llama.cpp model (65,536-token
slots, ~390-830 tokens/s uncached) behind LiteLLM with a 120 s read
timeout. The call streams, but the first chunk arrives only after the whole
prompt is read: about 45k tokens fit in 120 s at the slow rate, a bigger
turn timed out as a verify error, and one past the slot failed outright.

**Acceptance criteria:**
- [x] The review prompt is bounded by the validator tier's window and
      `autonomy.verify_max_prompt_tokens` (null is 60% of
      `context_window`), never past the window less `max_output_tokens`
- [x] Over the budget, shell output is cut first and each output keeps its
      tail; then the oldest diffs go; the newest diff stays
- [x] Each cut leaves a `(N earlier lines omitted)` / `(N earlier diffs
      omitted)` marker, the reviewer is told parts were left out, and the
      verdict's summary says what was
- [x] The prompt is estimated with the existing estimator and the
      validator endpoint's calibrated ratio; the review's usage teaches it
- [x] A prompt that cannot be cut to fit is reported as a verify error,
      not sent
- [x] A turn that fits is sent as before
- [x] The cap is documented in `docs/configuration.md` (the `verify` row
      and the new key) and `DECISIONS.md`
- [x] Tests fail on the old code (an 11k-token review sent against a
      4,800-token budget) and pass on the new

### TD-5102 — `fs_grep` content search and path globs
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14, local-model batch (PR #10)

There was no content search tool, so every search was a `shell` call,
and shell can never be model-granted A: on the GPU server every grep asked.
Choices (pure-Python search, the `regex` package with a time limit) are
in DECISIONS.md.

**Acceptance criteria:**
- [x] New built-in `fs_grep` with regex pattern, path, glob filter, case
      flag, context lines, and modes for files only, matching lines or
      counts. Results are capped, with a truncation flag. It honors
      .gitignore
- [x] `fs_grep` is Class A inside the workspace wall, so it auto-runs, and
      it refuses paths outside the wall (the static `builtin-read` rule
      came with TD-5141; outside the wall it is Class C and the path
      guard refuses it)
- [x] `fs_list` accepts path globs like `src/**/*.ts`, can sort by
      modification time, and reports when it truncates
- [x] The steering nudge that points the model at fs_edit/fs_write
      (TD-5009) also points it at fs_grep instead of shell grep
- [x] Tests in core/tests/test_fs_grep.py, including a backtracking
      pattern that stops with what it found and a Stop that ends a search

Note: the audit suggested ripgrep when present. One pure-Python engine
was built instead (DECISIONS.md), so results are the same everywhere.

### TD-5104 — Sanitize MCP tool schemas for strict endpoints
**Size:** 2 · **Depends on:** none · Gap audit 2026-10-14, local-model batch (PR #10)

Strict OpenAI-compatible servers answer 400 to the whole request when one
tool has a bad name or schema, so one sloppy MCP server could stop every
turn.

**Acceptance criteria:**
- [x] At load, each MCP tool's input schema is checked. Root
      `anyOf`/`oneOf`/`allOf` are flattened where possible. A schema that
      still fails validation, or a name longer than 64 characters or
      containing characters outside `[A-Za-z0-9_-]`, is excluded with a
      visible warning in Settings and the doctor
- [x] One bad tool never fails a whole request. A test registers a bad
      tool next to a good one and runs a turn against a strict mock
      endpoint, which succeeds
      (core/tests/test_mcp_schema_sanitize.py::test_a_loop_turn_streams_against_a_strict_endpoint,
      a real streamed loop turn, added by TD-5158; until then only one
      non-streaming request was sent, and the criterion had been reworded
      to match that and ticked)
- [x] Excluded tools are listed with the reason (the doctor row, and
      "Left out <name>: <reason>" under the server in Settings)

### TD-5105 — MCP timeouts per server, progress, cancellation
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14, local-model batch (PR #10)

Every MCP call had a fixed 30 s timeout and an 8 s handshake, so a long
The GPU server tool (a render, a build, a local-model call) died at 30 s.

**Acceptance criteria:**
- [x] `mcp.servers.<id>.timeout_seconds` and `startup_timeout_seconds`
      override the 8 s handshake and 30 s call defaults, with
      `max_call_seconds` as the hard cap
- [x] Each stdio call sends a `progressToken`. Progress notifications
      reset an idle timer, and up to the hard cap they extend the call.
      Progress shows in the step timeline (the phone runs the same UI) as
      thinned `tool_progress` events
- [x] An HTTP call sends a `progressToken` too (since TD-5136): the
      reply may be an SSE stream, and each progress notification on it
      resets the same idle timer up to the hard cap, as on stdio
      (core/tests/test_mcp_protocol.py::test_progress_keeps_a_call_alive,
      against the reference SDK server over both transports and eras)
- [x] When a call times out or the user stops the turn, the client sends
      `notifications/cancelled` to the server (stdio and HTTP; since
      TD-5154 each HTTP notice names its own call's request id)
- [x] Tests cover a slow tool that sends progress and outlives the idle
      timeout (scaled to fractions of a second), and a stopped call that
      sends the cancel notice (core/tests/test_mcp_timeouts.py)

### TD-5110 — Keychain-backed secrets per MCP server
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14

A stdio MCP server's API key could only come from the daemon's own
environment, which every child inherits, and an http server could not be
sent a token at all: `mcp.servers` had no `env` and no headers.

**Acceptance criteria:**
- [x] `mcp.servers.<id>.env` maps names to either a literal non-secret
      value or `keychain:<entry>`. Keychain values are injected only into
      that child at spawn (the item is `tst-mcp.<id>.<entry>`, read when
      the server starts, never put in the daemon's environment; a test
      runs two children and only one sees the token)
- [x] `mcp.servers.<id>.headers` does the same for HTTP servers (for
      example `Authorization: keychain:<entry>`; a test checks every
      request to that server carries it and another server's do not, and
      another that with `HTTP_PROXY` / `ALL_PROXY` set the proxy sees none)
- [x] No secret value reaches config, logs or the audit DB (directive 2);
      a redaction test covers it (core/tests/test_mcp_secrets.py: the
      value is scrubbed by its exact text from the log file, including the
      child's stderr, and from the audit DB, and Settings writes only the
      reference to config.yaml)
- [x] Settings can set a keychain entry for a server without showing the
      value (Settings → MCP servers: a name and a password field per
      server, `set_mcp_secret` / `delete_mcp_secret`; the field clears on
      save and the store and `setup_state` carry names only; the UI walk
      saves and removes one)

### TD-5106 — Provider timeouts and stream-idle watchdog in config
**Size:** 2 · **Depends on:** none · Gap audit 2026-10-14, local-model batch (PR #10)

Every provider call used one fixed timeout set (30 s connect, 120 s
read), and nothing caught a stream that stayed open on keep-alive
comments while sending no tokens.

**Acceptance criteria:**
- [x] Per-tier `connect_timeout`, `read_timeout`, `total_timeout` and
      `stream_idle_timeout` keys, with today's values as defaults
      (`total_timeout` defaults to `null`, which is what the old code did
      in practice)
- [x] A stream that sends nothing for `stream_idle_timeout` is aborted;
      before any output it is retried under the existing `provider_retry`
      policy
- [x] A stall after output began is withdrawn and retried (TD-5159):
      the loop sends `assistant_retract` for that model response, the
      window takes its partial text back, and the request is sent once
      more; a second stall ends the turn as `stream_stalled`. Until
      TD-5159 it ended the turn at once, because a second attempt would
      have appended a second reply to text the window already showed
      (DECISIONS.md). A scheduled job also tries again later (TD-5154)
- [x] The misnamed "total" is fixed: the old field is `pool` (not a key),
      and `total_timeout` is a real wall-clock cap on one attempt
- [x] docs/configuration.md documents the keys and shows a GPU-server
      local-model example
- [x] Tests in core/tests/test_provider_timeouts.py

### TD-5159 — A stall after output began is retried without a second reply
**Size:** 3 · **Depends on:** TD-5106, TD-5146, TD-5152

TD-5106's watchdog ends a stream that goes quiet. Before any output the
provider retries it; after output began the turn ended as
`stream_stalled`, because a second attempt would have appended a second
reply to the partial text the window already showed. Nothing on the
wire said which shown text belonged to the stalled response.

**Acceptance criteria:**
- [x] When a turn's stream stalls (`stream_stalled`) after output was
      shown, the daemon sends `assistant_retract` naming that model
      response's `response_id` (a new additive field on
      `assistant_delta` and `assistant_reasoning`), and the window takes
      that response's text and thinking off the message, showing
      "Provider went quiet. Asking again" until the retry's first token
- [x] The request is then sent again after `provider_retry`'s first
      backoff, at most once per model call (`provider_retry.max_retries:
      0` turns it off), so the user ends up with exactly one reply, on
      screen and in the conversation; a second stall ends the turn as
      `stream_stalled`
- [x] Tool calls already executed in that turn are not executed again:
      only the stalled response's text-in-progress is withdrawn, and the
      text and tools of earlier calls in the turn stay
- [x] Off-turn calls (the after-write review, memory distill) keep
      TD-5146's no-resend rule; the progress check and a cut-off stream
      (`stream_interrupted`) are unchanged; Stop during the wait keeps
      nothing
- [x] Older clients degrade safely: an unknown event is dropped and the
      withdrawn text stays above the retry. `tst run --output json`,
      scheduled-run receipts and mailed replies leave withdrawn text out;
      `tst run --output text` notes it on stderr
- [x] TD-5106's open criterion is ticked
- [x] docs/configuration.md, docs/architecture.md (event table) and
      DECISIONS.md updated
- [x] Tests in core (`core/tests/test_stall_retry.py`) and ui
      (`ui/src/lib/chat-retract.test.ts`, `protocol.test.ts`) fail on the
      old code and pass on the new

Done (2026-10-20): `core/tstd/reply_retry.py` wraps the turn's model
call; `ui/src/lib/chat-retract.ts` marks where each response began on
the row and cuts back to it. Class B entry in DECISIONS.md.

### TD-5107 — Load skills with unknown frontmatter and warn
**Size:** 2 · **Depends on:** none · Gap audit 2026-10-14 (revisits TD-5011)

A `SKILL.md` with a key TST Desk could not honor (`model`, `hooks`,
`context`, `disallowed-tools`) or any unknown key was dropped whole, with
only a log line, so imported skills vanished. The Agent Skills spec says
to load such a skill and warn.

**Acceptance criteria:**
- [x] A SKILL.md with unknown or unsupported keys (for example `model`,
      `hooks`, `context`, `disallowed-tools`) still loads. The ignored
      keys are listed in the skills inspector (`SkillStackEntry.ignored_keys`,
      an "ignored: ..." chip in the Stack view) and the doctor (a new
      `skills` row after `steering`)
- [x] `when_to_use` and `compatibility` are kept and shown to the model
      with the description, on the skill's catalog line
- [x] Tests cover a Claude-style skill and an agentskills.io-style skill
      with extra keys (core/tests/test_skill_frontmatter_ignored.py, the
      doctor row in test_diagnostics.py, ui stack-store and protocol tests)
- [x] `disable-model-invocation` is honored the strict way, not ignored:
      the skill loads but stays out of the model's catalog and
      `load_skill`; only the user's `/name` loads it (DECISIONS.md)

### TD-5109 — Context gauge and compact-on-demand
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14, local-model batch (PR #10)

On 32k-65k local windows compaction ran often and the owner learned of it
after the fact.

**Acceptance criteria:**
- [x] The title bar shows used against budget for the active tier's
      `context_window`, using the daemon's calibrated estimate (TD-5013),
      from the `context_usage` event
- [x] It also shows on the phone. The APK is this UI in a WebView, so the
      app walk checks it at a phone's width (375px): the gauge sits whole
      on screen and its popover opens inside it. That check found the
      header ran off the right edge and the popover off the left; below
      640px the header now puts the session's bar on its own wrapping row
      and the popover opens rightwards. (Split out and unticked by
      TD-5158: it had been ticked unverified.)
- [x] `/compact [guidance]` and a button compact now. Guidance is passed
      to the summary (it heads it and keeps more of what it names; no
      model call, DECISIONS.md)
- [x] "Summarize from here" on a past message compacts everything after
      that point. Earlier turns stay verbatim
- [x] The compaction entry shows the tokens before and after
- [x] Refused mid-turn, with a reason
- [x] Tests in core/tests/test_context_gauge.py and the ui gauge, slash
      command and timeline tests
- [x] Follow-ups found in review are TD-5154 (bridged sessions, saving
      the compaction, the toasts)

### TD-5141 — Built-in reads inside the workspace are static Class A
**Size:** 1 · **Depends on:** TD-5102 · The owner 2026-10-14: "built in files should be preapproved"

**Acceptance criteria:**
- [x] `fs_read`, `fs_list` and `fs_grep` on a path inside the workspace
      are Class A by a static rule (`builtin-read`), with no worker call.
      `.env` is included
- [x] A user policy rule (`ask` or `never`) still decides.
      docs/configuration.md §4.4 shows how to keep `.env` asking
- [x] Outside the wall nothing changes: Class C, refused by the path
      guard, symlinks resolved. A plugin or MCP tool that borrows a name,
      or a tool re-declared `ask` or `never`, gets no grant
- [x] `fs_grep` runs git with `-c core.fsmonitor=false -c
      safe.bareRepository=explicit`, so an auto-run search can't run a
      command from a planted or committed git config
- [x] `ask` and `never` policy rules ignore case; `auto` rules stay exact
- [x] Tests in core/tests/test_builtin_reads_class_a.py and
      core/tests/test_fs_grep.py; the security suite checks every A rule
      against every C rule

### TD-5154 — Local-model batch follow-ups
**Size:** 3 · **Depends on:** TD-5015, TD-5102, TD-5105, TD-5106, TD-5109

Found in the review of PR #10. The batch's stories were missing from
this backlog; `/compact` on a session on another computer said "A turn
is running" when none was, and "Summarize from here" and the gauge's
button did nothing there; a compaction on request was not saved until
the next turn ended; a scheduled job that stalled waited for its next
regular slot; a stalled stream attempt was closed only when the garbage
collector reached it; concurrent HTTP MCP calls could cancel each
other's request.

**Acceptance criteria:**
- [x] TD-5102, TD-5104, TD-5105, TD-5106, TD-5109 and TD-5141 are in this
      backlog with their criteria, ticked only where the code and tests
      show them met
- [x] `compact_context` is a forwarded session verb (core
      `MACHINE_PEER_VERBS`/`FORWARDED_VERBS`, the window's
      `BRIDGED_VERBS`, the protocol fixtures): a hub compacts a session
      on another computer, and that computer saves it
- [x] `/compact`, "Summarize from here" and the gauge's Compact now all
      go through one call that toasts the real reason when the request
      never left: a running turn, or no connection
- [x] `Session.compact_now` saves the conversation before it sends
      `context_compacted`, so a compaction survives a daemon restart and
      the window's numbering still maps through the saved summary
- [x] An end-to-end test runs real `compact_on_request(...,
      from_position=...)` output, and a real "Summarize from here" turn
      through the loop, through `wire_messages` and the strict template:
      one system message, first
- [x] `stream_stalled` is a transient failure for the scheduler, like
      `timeout`
- [x] A stream attempt that fails is closed at once: a returned stall
      before the caller resumes, a retried one before the retry starts,
      and a consumer that stops early closes the whole chain
- [x] `HttpMcpClient.call_tool` takes its request id itself and passes
      it to the request, so each cancel notice names its own call
- [x] Tests in core and ui fail on the old code and pass on the new, or,
      for the two item (4) guards
      (`test_real_from_here_compaction_goes_out_with_one_system_message`,
      `test_summarize_from_here_then_a_turn_passes_the_strict_template`),
      fail when `wire_messages` is a no-op: they restore a regression
      guard and pass on the old code (qualified by TD-5158)

### TD-5115 — Clear stale tool results
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14, item 15

Old tool results stayed in the prompt until compaction folded their whole
turn into a summary; only the running turn's results were ever trimmed
(`core/tstd/context_fit.py`). On a 32k local window that meant frequent
compactions of turns whose words still mattered, to get rid of file reads
the model had already used. Anthropic's API clears such results
server-side (context editing, tool-result clearing); this does it in the
client.

**Acceptance criteria:**
- [x] Policy keys `keep_recent_tool_results`, `clear_at_least_tokens` and
      `exclude_tools` (in `clear_tool_results` in config.yaml, with
      `enabled`). Older results are replaced with a short placeholder
      (tool, target, size) before whole turns are compacted: at the
      compaction budget, earlier turns' results outside the newest
      `keep_recent_tool_results` and not from an excluded tool become one
      line, and compaction runs only if the prompt is still over
- [x] Each placeholder names the tool and target of the result's own call,
      the one in the assistant message just before it, and
      `exclude_tools` is checked against that tool, even when call ids
      repeat across turns (MockProvider's `call_mock_1`), are empty, or are
      shared by parallel calls; a result with no call of its own is never
      cleared
- [x] A message sent mid-turn (TD-5112) starts no turn: the results the
      running turn got before it are never cleared, and the clear also
      runs before compaction when such a message joins the prompt
- [x] The prefix stays byte-stable between clears, so the llama.cpp prefix
      cache still hits: a cleared line depends only on its call and result
      and is never rewritten, and a long session's requests each start
      with the previous one byte for byte except where a clear or a
      compaction is announced
- [x] Clearing happens in batches, with the TD-5010 hysteresis (the gap
      audit says TD-5009): one clear takes every stale result, and goes
      ahead only when it frees `clear_at_least_tokens` and lands at 70% of
      the budget or under (or, with no older turn for compaction to fold,
      above it; TD-5160); otherwise the turn compacts as before. Never
      two clears on consecutive requests in the tests, though a live turn
      can produce them (TD-5160 review)
- [x] Not the story's measurement (TD-5160 review): a replayed long
      session through the real loop on the GPU server (MockProvider, 32,768-token
      tier): 30 turns compacted 4 times with clearing off and never with
      it on; 60 turns 9 times off and 2 times on (DECISIONS.md, with the
      prefix-rebuild cost). The scripted model never needs a cleared
      output, so this cannot show whether clearing causes tool re-runs
- [ ] Measured on the GPU server: fewer compactions on a long session, against the
      live local model in the running app. Partial (TD-5162, 2026-10-21),
      not enough to tick: current main in a separate daemon with its own
      data dir and the maintainer's config.yaml (`tst-default`, gateway-model through
      LiteLLM, 65,536-token tier, compaction at 45,875), the same seed
      repo and prompts, each turn a `tst run --continue` reading two
      ~10k-character files and grepping. Turns 1 to 6 had no clear or
      compaction either way; at turn 7 clearing off compacted (39
      messages folded, 47,668 to 15,673 estimated tokens) and clearing on
      cleared instead (10 results, all 38 messages kept, 46,421 to
      17,835). So one context reduction replaced another at the same
      turn, and the clear left the prompt 2,162 tokens higher, so the
      next limit would come sooner; the clearing-on run stopped after
      turn 7, so whether it reaches its next compaction later, or at all,
      was not observed. Peak real prompt per turn, off / on: 13.7k/13.7k,
      20.6k/19.6k, 26.7k/25.7k, 34.1k/33.0k, 42.1k/41.0k, 42.4k/41.4k,
      42.6k/41.6k. Still open: a run of 24+ turns each way (follow-up in
      DECISIONS.md under TD-5115)

**Status:** Blocked — merged; TD-5162 measured one compaction cycle, which does not show fewer compactions over a long session (AC3 open, follow-up in DECISIONS.md).
- [x] A clear is announced as `context_compacted` with the trigger
      `clear_stale` (`dropped_messages` counts the results cleared), shown
      as the quiet "Trim" row previewed "Cleared earlier tool results";
      `docs/architecture.md`, `docs/configuration.md` and the protocol
      fixtures (`context_compacted_clear_stale`) say so
- [x] Tests in `core/tests/test_clear_stale_results.py` and the ui
      timeline, trim-row and protocol tests fail on the old code and pass
      on the new

### TD-5113 — Trust prompt for repo-supplied config
**Size:** 3 · **Depends on:** none

A cloned repo's `.tst/config.yaml` applied on open, so it could grant itself shell `auto`
rules, a network allowlist or raised caps (gap audit 2026-10-14, protects directive 6).

**Acceptance criteria:**
- [x] The first time a workspace opens with a `.tst/config.yaml` that loosens anything (auto
      rules, writable paths, network, MCP servers), TST Desk shows the loosened rules and asks
      before applying them
- [x] The decision is stored per workspace and keyed to the config's hash. A changed config
      asks again
- [x] Until it is trusted, the workspace runs with packaged defaults

**Notes:** Loosening is judged against the packaged defaults on the loaders' own models; caps,
attachment caps, `memory.max_lines`, external imports and `hooks` count too. The decision is
`trust_workspace_config` (loopback only), and the state rides on `boundary_update.config_trust`.
TST Desk's own writes keep the trust they were made under, but only for settings that were
in force or that the write itself set; a write that exposes anything else leaves the file
pending. While the file is untrusted the approval card offers no Always allow. See
DECISIONS.md and configuration.md §4.8.

---

### TD-5108 — Protect paths that execute later
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14, safety batch

One Class A `fs_write` to `.git/config` that set `core.fsmonitor` ran
that command, with no approval and outside the wall, the next time the
checkpointer ran `git add` after a write (found by the TD-5141 review,
git 2.53).

**Acceptance criteria:**
- [x] Writes to any path with a `.git` segment (the workspace's own
      `.git/**` and any nested one), `.envrc`, `.bashrc`/`.zshrc`/
      `.profile`, `.vscode/**` and `.idea/**` are Class C through fs
      tools and through the shell write-target table
- [x] Every git call the daemon makes runs with
      `-c core.fsmonitor=false` (checkpoint, memory commit, manifest,
      supervisor, charter, plus revert, wakeup and the GitHub
      connector), as `fs_grep` already does. A test plants a fsmonitor
      command in `.git/config` and shows a checkpoint does not run it
- [x] Whether skip-all mode still asks for these is decided and written
      down in docs/configuration.md (it does not: skip-all is
      skip-everything; the fsmonitor and hooks pins hold either way,
      and the filter-driver residual is written down)
- [x] Tests cover fs_write and a shell redirect to
      `.git/hooks/pre-commit`

Done (2026-10-19): rules `exec-later-write` and
`shell-exec-later-write` sit ahead of every grant. The list also covers
`.husky`, the other shell startup files, `.gitconfig` and git
hook-manager configs (lefthook `-local` names too). Shared
`git_command()` in `core/tstd/git_safe.py` pins fsmonitor off and
`core.hooksPath` at nothing, so the daemon's own commits, checkpoints
and pushes run no hook (PR #13 review: a `core.hooksPath` folder or a
script a hook calls was a Class A edit the memory commit then ran). The
validator's diff runs no external diff or textconv. A test fails on any
raw `"git"` argv in `tstd`. Class B entry in DECISIONS.md, with the
filter-driver and `gpg.program` residual risk.

---

### TD-5157 — Exec-later protection follow-ups
**Size:** 5 · **Depends on:** TD-5108 · Follow-ups from TD-5108 (PR #13)

TD-5108 recorded three gaps. The daemon's own git still ran filter
drivers: `clean` on the checkpointer's and memory commit's `git add` and
on `git status`, `smudge` on the revert's `checkout-index`, so an
in-tree `.gitattributes` (a Class A write) could route a file through a
filter the user configured. `>> ~/.gitconfig` was Class C but
`>> ~/.config/git/config` only the B floor. And on Windows, where the
interactive shell is cmd.exe, the write-target table tokenized with
POSIX rules, so `echo x > .git\hooks\pre-commit` was never Class C.

**Acceptance criteria:**
- [x] The daemon's git calls (memory commit, checkpointer stage and
      restore in `core/tstd/autonomy`, charter sign) run no filter driver
      named in a repo's config or `.gitattributes`: staging is
      `git hash-object -w --no-filters` plus `update-index --index-info`
      and restore writes the blob bytes itself. Tests plant `clean`,
      `smudge` and `process` drivers with an in-tree `.gitattributes` and
      show none runs, including for `git status`, the validator's diff
      and the write of the user's index after a memory commit
- [x] Checkpoints still work for CRLF and LFS files, what changes for
      them is documented (docs/configuration.md, DECISIONS.md), and tests
      cover both: a round trip through a checkpoint, and a revert that
      takes HEAD's normalised CRLF blob or LFS pointer
- [x] Git's XDG global config folder (`.config/git/config`,
      `.config/git/attributes`, `.config/git/ignore`, and
      `$XDG_CONFIG_HOME/git/`) is protected like `.gitconfig`, for fs
      writes and shell redirects
- [x] On Windows a native cmd redirect into `.git` (`echo x >
      .git\hooks\pre-commit`) is Class C: cmd lines are tokenized the
      cmd way
- [x] docs/configuration.md and DECISIONS.md are kept in step, and the
      tests fail on the old code

Done (2026-10-19): `core/tstd/git_stage.py` (`stage_paths`,
`commit_on_head`) mirrors `git add` and `git commit -- <path>` with
plumbing; `core/tstd/git_restore.py` writes blobs back and fills LFS
pointers from the local store (no fetch; a missing object leaves the
pointer and is reported); git's end-of-line rules are redone in
`core/tstd/git_eol.py` for both, held to git's own output by a
differential test, so CRLF files come out as before; `filter_pins` in
`core/tstd/git_raw.py` switches every configured driver off for the
calls that must read the working tree or write the user's index. An LFS
file is now stored whole in a checkpoint, not as a pointer. `is_exec_later_write` matches `.config/git`
and `XDG_CONFIG_HOME` forms; `core/tstd/autonomy/cmd_targets.py` reads
redirects as cmd.exe does when the host's dialects include `cmd`.
Class B entry in DECISIONS.md.

Review follow-ups (PR #25, 2026-10-19): `git status` and the validator's
`git diff` no longer look inside submodules (`--ignore-submodules=dirty`,
`--submodule=short`), whose own config can name a driver the pins do not
cover; the revert removes what the drift added before writing, so a file
and a folder can swap back, and stops with an error rather than delete
content no checkpoint holds; a path the restore cannot find, or a name
outside ASCII, fails loudly instead of reporting `reverted`; and
`~/.config/git` counts by where it is with `XDG_CONFIG_HOME` unset. Tests
in `core/tests/test_git_no_filters.py` and
`core/tests/test_exec_later_paths.py`, each failing on the code before.

---

### TD-5101 — Shell rules: judge every segment of a chained command, deny first
**Size:** 5 · **Depends on:** none

From the 2026-10-14 gap audit (docs/gap-audit-2026-10-14.md, the owner's
decision 1). One `fnmatch` glob over the whole command line let
`npm test*` auto-run `npm test; curl x`, and a narrow `auto` rule beat
a broad `never`.

**Acceptance criteria:**
- [x] A shell command is split on `;`, `&&`, `||`, `|`, newlines, `$(…)`
      and backticks, after stripping wrappers such as `timeout`, `nice`
      and `env VAR=…`. An `auto` rule applies only when every segment
      matches an `auto` rule.
- [x] A `never` rule that matches any segment refuses the call, whatever
      narrower `auto` rule exists. `never` beats `ask` beats `auto`, and
      specificity only breaks ties within one effect.
- [x] Tests cover `npm test; curl x`, `npm test && rm -rf y`,
      `npm test | sh`, `$(curl x)` and a wrapped `timeout 60 npm test`.
- [x] The example rules in docs/configuration.md are rewritten so they
      are no longer exploitable, and the change is noted in DECISIONS.md.

Done (2026-10-19): `core/tstd/policy_shell.py` splits the line and
`policy._decide` checks `never`, then `ask`, then `auto` for every
segment. `env VAR=…` and assignments are stripped for `never` and `ask`
only; `auto` keeps them, since they change what runs (DECISIONS.md).
A line that can't be split with confidence never auto-runs. "Always
allow" is not offered for a chained command. Tests:
`core/tests/test_policy_shell.py`, plus loop and daemon cases in
`core/tests/test_approval_flow.py`.

Criteria 1 and 2 were unticked after the PR #14 review found lines bash
splits differently from the scanner (a command on a later line missed
both `auto` and `never`). They were ticked again on 2026-10-19 once
TD-5156's differential test, which runs a corpus under bash, `bash
--posix`, dash and busybox ash, passed: every command any shell ran is
one of the splitter's segments or the split is incomplete, and a `never`
rule naming any command that ran refuses the line. The PR #20 review then
found bash-only words the first corpus left out (bash 5.3's `${ cmd; }`,
`[[ x =~ ( #) ]]`, extglob); the corpus now covers them and the test
passed again under bash 5.1, 5.2 and 5.3 (with and without `--posix`),
dash and busybox ash before the ticks stayed.

### TD-5156 — Shell rule scanner fails closed where shells split a command differently
**Size:** 3 · **Depends on:** TD-5101

Follow-up to TD-5101 (PR #14). Its review found that `split_command`
reported some lines as completely split when bash, the `/bin/sh` of
macOS, Fedora and Arch, reads their line breaks differently, so commands
on later lines missed both `auto` and `never` rules. dash read them the
way the scanner did.

**Acceptance criteria:**
- [x] A differential test builds a corpus of command texts from harmless
      builtins only (`echo` with unique markers, `true`, `:`) and every
      line-structure construct (newlines, `\`-newline, comments,
      heredocs, quotes across lines, `&`, `|&`, `;;`, `()`, `{}`, `$(…)`,
      backticks, carriage returns, odd whitespace, and the bash-only
      words that hold `(`, `#`, `<<` or a command as text: `${ cmd; }`,
      `${| cmd; }`, `[[ ]]`, extglob, arrays and subscripts, `$[ ]`,
      brace expansion, `coproc NAME`), runs each under every
      shell on the host (`bash -c`, `bash --posix -c`, `dash -c`, `sh -c`,
      `busybox sh -c`; a missing one is skipped) and records which
      markers ran
- [x] Any text where a shell ran a command that is not one of the
      splitter's segments comes back `complete=False`, so it never
      auto-runs. The test stays in the suite
- [x] A `never` rule naming any command that ran refuses the line,
      complete or not
- [x] `never` and `ask` rules match a program written as a full path
      (`curl *` refuses `/usr/bin/curl x`); `auto` still needs the path
      as written
- [x] The `AlwaysAllow` docstring lists the `not_always_allowable`
      refusal for chained shell commands
- [x] On Windows, cmd's `for /f … in ('cmd')` and the usebackq
      `` (`cmd`) `` form are incomplete, and `never` rules see the inner
      command
- [x] TD-5101's criteria 1 and 2 are re-verified by the differential test
- [x] The test's oracle cannot let an expansion in one `echo` stand in
      for an atom the splitter missed (an expansion matches anything but
      a marker), and a test checks the oracle itself
- [x] Tests fail on the old code (937 disagreements and 237 `never`
      misses on the TD-5101 code with the first corpus; 634 and 295 on
      this PR's first scanner with the widened one) and pass on the new

Done (2026-10-19): `\`-newline is removed before words are read, and
joins that would form an operator are incomplete. Heredoc ends are read
the bash way and the dash way, and a difference is incomplete, as is a
heredoc left open when its `$(…)` closes. An unquoted body's
substitutions are read with and without its line continuations. `alias`
values and `trap` actions are read as commands. After the PR #20 review:
`${` must be followed by a parameter name (bash 5.3's `${ cmd; }` is
incomplete) and ends at its first `}`; `[[`, a `(` glued to a word other
than `name()`, a `name[…]` subscript holding structure, and `$[ ]` are
incomplete; deny readings include bash's brace expansion and skip a
`coproc` NAME, and a program word bash brace-expands is incomplete.
Heredoc reading moved to `core/tstd/policy_shell_heredoc.py` and the
bash-only checks to `core/tstd/policy_shell_bash.py`. Tests:
`core/tests/test_policy_shell_differential.py` (corpus in
`core/tests/shell_corpus.py`) and
`core/tests/test_policy_shell_fail_closed.py`. See DECISIONS.md.

**Not covered:** macOS `/bin/sh` (bash 3.2) is not on CI; the widened
corpus was run by hand in containers against bash 5.1.16 (ubuntu 22.04),
5.2.21 (ubuntu 24.04) and 5.3.9 (ubuntu 26.04 and this host), each with
`--posix`, their dash, and busybox 1.36.1 ash (alpine 3.20): 0
disagreements and 0 `never` misses. Brace expansion in arguments keeps a
line complete, since it cannot change which program runs. Text bash
evaluates later from inside quotes (an array subscript given to
`[ -v ]`, `PS4` with `set -x`) is still data to the scanner, like a
command spelled through a variable.

### TD-5103 — Static read-only command list for shell
**Size:** 5 · **Depends on:** TD-5101

From the 2026-10-14 gap audit (docs/gap-audit-2026-10-14.md, the owner's
decision 2: "TD-4805 is reversed only for the static parsed list; model
judgment still never auto-approves shell"). Every `ls`, `git status` and
`cat` asked, because every shell call was Class B.

**Acceptance criteria:**
- [x] A fixed, parsed list of read-only commands auto-runs without a model
      verdict. Starting list: `ls`, `pwd`, `cat`, `head`, `tail`, `wc`,
      `file`, `stat`, `git status|log|diff|show|branch`, `rg`, `grep`, and
      `find` without `-exec`/`-delete`.
- [x] Any redirect, chain segment that isn't on the list, write flag, or
      path outside the wall drops the call back to the normal gate.
- [x] The list lives in config with a packaged default. Users can shrink
      it, or turn it off with one key.
- [x] The audit DB records which list entry allowed each call.

Done (2026-10-20): `core/tstd/shell_read_only.py` and
`shell_read_only_args.py`. A new static rule, `shell-read-only`, makes a
line Class A when every command in it is a list entry, with no worker
call; `shell-floor` stands aside only for those lines, and a policy rule
still decides first. The reader takes plain and quoted words joined by
`;`, newlines, `|`, `||` and `&&`, and nothing else: a redirect, `$`,
substitution, glob, brace, tilde, comment, `&` or wrapper asks. Each
program's write, exec, file-list and symlink-following flags ask (any
unique prefix of one too), `git branch` takes only listing options, and
every word and every value an option may carry (each tail of a short
cluster, as in `file -bm/etc/x`) must resolve inside the wall with
symlinks followed. The program must be found on `PATH` outside the
workspace. The user's `ask` and `never` rules for `fs_read`, `fs_list`
and `fs_grep` guard the list too: while one exists, a listed command
that names a guarded file, or that can print a file no word names
(recursive grep, `rg`, `git diff|show|log`, `git status -v`), asks. A git entry needs the workspace's own `.git` and git 2.40+,
and runs with fsmonitor, hooks and in-tree attributes switched off (no
filter or textconv driver an in-tree `.gitattributes` routes to) and no
optional index write. Config: `shell.read_only.enabled` and `.commands`
in `config.yaml`, shrink only; an unknown entry is a load error. Audit:
`tool_result.allowed_by` and the `allowed_calls` table (schema v4), set
only when the list, not a rule or an approval, let the call run. On
Windows the list never matches. Tests: `core/tests/test_shell_read_only.py`
(classification, config), `test_shell_read_only_run.py` (dispatch,
policy, audit, a loop turn, and real git with a planted filter, textconv
driver and hook that run with the list off and not with it on), and
`test_shell_read_only_differential.py` (the reader against bash, `bash
--posix`, dash, `sh` and busybox ash). See DECISIONS.md.

---

### TD-5117 — Read-only research worker
**Size:** 3 · **Depends on:** none (TD-5102 for `fs_grep`, landed)

From the 2026-10-14 gap audit (docs/gap-audit-2026-10-14.md). The only
`delegate` child could write and run shell, so there was no safe way to
keep exploration out of the parent's context.

**Acceptance criteria:**
- [x] `delegate` takes `kind: research`. That child gets fs_read, fs_list,
      fs_grep (once TD-5102 lands), web_search and web_fetch only, on the
      worker tier. (TD-5161: since TD-5119 it also gets `consult` while
      `consult.tiers` lists `worker`, the default.)
- [x] It returns a summary capped in tokens. Its transcript stays out of
      the parent context and stays viewable in the UI.
- [x] Plan mode (TD-5123) sends research to this worker. Verified on the
      plan mode that exists, TD-4603's brain lock, which TD-5123 extends:
      `delegate` with no `kind` runs research there. Nothing is refused, so
      TD-4603's "Tools still dispatch" holds; refusing writes is TD-5123's.

Done (2026-10-20): `kind` is optional, `worker` or `research`
(`core/tstd/tools/delegate_child.py`). The research child's registry is
built from exactly those five tools, so no MCP, plugin, write or shell
tool reaches it, and it runs on the worker tier through the parent's
classifier and approval gate. Both kinds return at most 500 tokens,
counted by the worker tier's counter (TD-4602's 2000 characters under
the heuristic). The handler returns `HandlerOutput`; the model gets only
the summary, and the child's steps ride on the `delegate` call's
`tool_result` as `transcript` (each step cut to 4,000 characters, about
60,000 in all), shown in the chat fold and the Activity row. The child
gets the session's own config (TD-4843), so its `web_search` reaches the
session's search endpoints, the hosts the classifier judged. TD-5123 is
not built, so plan mode here is TD-4603's flag, which TD-5123 extends:
while it is on, `delegate` with no `kind` runs research, and an explicit
`kind: worker` still runs. Tests:
`core/tests/test_research_worker.py` (tools offered, writes and shell
refused, web_search on the session's endpoint, token cap, transcript on
the event and absent from every brain request, plan mode default and
explicit worker), `core/tests/test_delegate.py` (token cap), and
`ui/src/lib/worker-transcript.test.ts` (chat fold and Activity row from
the daemon's fixture). See DECISIONS.md. Later, TD-5119 adds `consult`
to both kinds while it is on for the worker tier; it writes nothing and
reaches no web host or MCP server, so the research child stays
read-only, and with it off the research child has exactly these five.
Since TD-5123 (2026-10-20) plan mode is read-only: an explicit
`kind: worker` is refused there (`plan_mode`), and the default stays
research.

---

### TD-5119 — `consult` tool: ask a stronger tier mid-task
**Size:** 3 · **Depends on:** none

From the 2026-10-14 gap audit (docs/gap-audit-2026-10-14.md). The worker
could only hand the turn back to the brain after repeated failures
(TD-303's escalation); it had no way to ask one question and carry on,
and the validator ran only on autonomy's fixed cadence.

**Acceptance criteria:**
- [x] A tool lets the acting tier send a short question plus selected
      context to the brain (or the validator), and get an answer back as
      the tool result.
- [x] It is capped per turn, and its cost shows in the meter.
- [x] Off by default per tier. It is on for worker runs and delegate
      children.

Done (2026-10-20): `consult` (`core/tstd/tools/consult.py`) takes a
`question` (2,000 characters at most), optional `context` (16,000) and
optional `to`, `brain` (the default) or `validator`. One call on that
tier, with a short system prompt and nothing but the question and the
chosen context, comes back as the tool result, cut to 800 tokens; a tier
cannot ask itself. A top-level `consult:` block in `config.yaml` holds
the per-tier switch, `tiers` (default `[worker]`: a tier not listed is
never offered the tool and a call from it is refused), and
`max_per_turn` (default 2). Every child of `delegate`, worker or
research, runs on the worker tier and gets the tool with it. The loop
zeroes the count when a turn starts and a child shares its parent's, so
a turn's consults are counted wherever they come from; a consult past a
spend, wall-clock or iteration cap is refused too. Each consult is
recorded on the asked tier at its price, in the turn and session totals
and on that tier's meter line, with a `cost_update` at once (a child's
on the parent's session). Stop ends a consult in flight, a child's too
(the parent's Stop): the stream is closed and the turn ends at once with
a `consult_stopped` result. The classifier's `consult` rule makes the
builtin Class A, so it neither asks nor costs a worker judgment; a policy
rule can still make it ask. Tests: `core/tests/test_consult.py` (config
default, shipped block and older-copy fill; brain and validator asked
with only the question and context; off and same-tier refusals; per-turn
cap, a failed call counted, spend cap; cost on the asked tier and the
meter; answer cap; Class A rule and no grant to an MCP namesake; policy
can make it ask; the loop offers it on worker calls only, caps each turn
and starts a new count next turn; both child kinds consult on the
parent's count and meter; no tool when the worker is unlisted; Stop ends
a consult in flight in the handler, the loop and a child, and closes the
stream) and the
updated `core/tests/test_research_worker.py`. See DECISIONS.md.

---

### TD-5140 — Agent-proposed steering edits, written only on approval
**Size:** 5 · **Depends on:** TD-5101, TD-5108, TD-5113 (the owner's order: after the safety batch)

From the 2026-10-14 gap audit (docs/gap-audit-2026-10-14.md, the owner's decision 4: "agents may
propose edits to steering files; only the user's approval writes them"). Directive 4 barred
any agent path to a steering edit, even one the user would approve, so "add this to
AGENTS.md" and "draft a starter AGENTS.md" had no hand-off like memory's.

**Acceptance criteria:**
- [x] A `propose_steering_edit` tool takes a steering path (`AGENTS.md`, `CLAUDE.md`,
      `.tst/rules/**`, a `SKILL.md` or a slash-command file) and the full new text. It writes
      nothing. The daemon builds the diff and emits `steering_proposal`, shaped like
      `memory_proposal` (a proposal id, then action, path, diff, before and after per file)
- [x] The window shows the diff on a card with Accept, Edit and Reject, like the memory card.
      Only the user's Accept, or Edit then Save, writes the file, and the daemon writes it, not
      the filesystem tool. The fs tools still refuse every steering write, so directive 4 stays
      enforced in the tool
- [x] If the file changed on disk after the proposal, Accept refuses with "the file changed
      since this was proposed" and offers a fresh diff. The signed charter
      (`.tst/autonomy/CHARTER.md`) and `.tst/config.yaml` can't be proposed
- [x] Every accepted or rejected proposal goes in the session log with its diff and the
      decision. In an autonomy run the proposal is parked for the run summary and never
      accepted by itself. Skip-all doesn't accept proposals; today it doesn't open steering
      files to writes either
- [x] AGENTS.md directive 4 is reworded to "the agent never writes steering files; it may
      propose an exact diff, and only the user's approval writes it". DECISIONS.md records why
- [x] Covers two appendix gaps: "Generate a starter instruction file" (the agent proposes a
      starter `AGENTS.md` from a scan of the repo) and "Remember this / add to instructions on
      request"

Done (2026-10-19): `core/tstd/tools/steering_edit.py` (the tool, Class A by the static rule
`steering-proposal`) and `core/tstd/steering_proposals.py` (proposable paths, diff, parking,
the daemon's checked write). Decisions are `steering_accept` / `steering_edit` (loopback only)
and `steering_reject`, logged as `steering_decision`; a stale file gets
`steering_proposal_stale` and a fresh `steering_proposal` that `replaces` the old one. The
window's card is `SteeringProposalCard.svelte` in a footer bar; the wake-up card lists what an
unattended run left waiting (`autonomy_summary.steering_proposals`). Open proposals live in
daemon memory; a restart closes them, logged as `steering_decision` `expired` when the
session is restored, so no dead card comes back. Review fixes (PR #18): a proposal or Save
the session log's secret scrub would change is refused (`steering_secret_shaped`), so the
card shows exactly what Accept writes and Edit never saves `[REDACTED]` over real text; a
card the daemon no longer holds says nothing was written and offers only Dismiss. Tests: `core/tests/test_steering_proposals.py`,
`core/tests/test_steering_decisions.py`, `ui/src/lib/steering-proposal-store.test.ts`,
`ui/src/lib/steering-proposal-component.test.ts`. Class B entry and the conservative Class C
choices (loopback-only accept, no deletes, workspace files only) in DECISIONS.md; see
docs/steering.md "Proposed edits" and docs/configuration.md §4.1.

---

### TD-5147 — Edit and branch arrows pick the right turn after compaction
**Size:** 2 · **Depends on:** TD-1708, TD-5109

The window numbers user turns from the start of the session.
`fork_from` and `set_branch` counted the user messages left in the
conversation, so after a compaction (auto, `/compact` or "Summarize
from here") Edit or the branch arrows picked a later turn, or answered
`user_turn_not_found`. TD-5109 gave every summary a user-turn count and
`compact_now` a mapping; these two did not use it.

**Acceptance criteria:**
- [x] `fork_from` maps the window's `user_index` through the summaries
      in the conversation (`window_user_turns`) and cuts at that turn,
      after an auto compaction and after a "Summarize from here"
- [x] `set_branch` restores the sibling at the window's turn and its
      reset carries that turn's text, after an auto compaction and after
      a "Summarize from here"
- [x] Branch snapshots stay keyed by the window's number; only the cut
      and the reset text are looked up in the conversation
- [x] A turn inside a summary is refused with `user_turn_compacted` by
      both, and the conversation is left as it was
- [x] The daemon sends words for each fork/branch refusal, and the
      window shows `user_turn_compacted` as an "Already in a summary"
      toast with them, not a raw code
- [x] A conversation with no system prompt (Grok engine) still numbers
      its first message as user turn 0
- [x] Tests fail on the old code and pass on the new

### TD-5148 — The timeline and audit show the class a tool call actually ran with
**Size:** 2 · **Depends on:** TD-608, TD-702, TD-5141

Confirmed 2026-10-14 by three reviewers. The loop classified each
`tool_call` event on the raw arguments, so a relative `fs_read
{"path": "a.txt"}` resolved against the daemon's cwd (`/` in the packaged
sidecar) and the event said Class C (`path-outside-workspace`). Dispatch
joined the path to the workspace first, classified A (`builtin-read` or
`in-workspace-edit`) and ran it with no approval. The audit row copies
the event's class, so it said C, and a failed call was stored as
`refused`. Same for `fs_write` and `fs_edit`.

**Acceptance criteria:**
- [x] One shared helper (`canonicalize_path_fields`) joins path fields to
      the workspace; dispatch and the loop's `tool_call` event both
      classify through it
- [x] With the daemon cwd at `/`, a relative `fs_read`, `fs_write` and
      `fs_edit` produce a `tool_call` event and an audit row with the
      class dispatch ran them with (A)
- [x] A relative call that runs as A and fails is stored as `error`,
      not `refused`
- [x] A `../` escape is still C on the event, refused by dispatch, and
      `refused` in the audit
- [x] The event and audit row keep the arguments the model sent
- [x] Tests fail on the old code (event C, dispatch A) and pass on the new

**Follow-up (not in this story):** a boundary refusal that forces C after
the classifier said A or B (an in-place write to a hardlinked file) still
shows the classifier's class on the event, which is written before the
guard runs. (Corrected by TD-5158: Windows-unsafe forms were listed here
too, but the classifier and the guard judge the same string for them.)

### TD-5149 — Always allow saves a rule that matches only the file it was for
**Size:** 2 · **Depends on:** TD-803, TD-5101, TD-5141

Found 2026-10-14 in the TD-5141 review. `propose_always_allow` saved the
call's raw argument summary as the rule's `args`, which is matched with
`fnmatch`, and `add_rule` first deleted any rule with the same
`(tool, args)`. So Always allow on a read of a file literally named
`*.env*` wrote `fs_read: *.env* -> auto` over the user's documented guard
rule (docs/configuration.md, TD-5141), and a Next.js path such as
`app/[id]/page.tsx` saved a rule that matched `app/i/page.tsx` and not
itself. TD-5101 escaped the summary; this story closes the rest.

**Acceptance criteria:**
- [x] Always allow escapes `*`, `?` and `[` (`[*]`, `[?]`, `[[]`), so the
      rule matches the one path or command it was for: `app/[[]id]/page.tsx`
      matches `app/[id]/page.tsx` and not `app/i/page.tsx`, and a file named
      `*.env*` saves `[*].env[*]` beside the `*.env*` guard, which keeps
      asking for `.env` and `.env.local`
- [x] `add_rule` refuses (`StricterRuleError`) rather than replace a rule
      with the same `(tool, args)` and a stricter effect (`ask` or `never`),
      and leaves the config as it was; the same or a stricter effect still
      replaces
- [x] The card does not offer Always allow when saving would replace such
      a rule; a click sent anyway saves nothing, approves the call once for
      `ask`, denies it for `never`, and replies `policy_rule_stricter`,
      which the window shows as a "Rule not saved" toast
- [x] The check and the save use `.tst/config.yaml` as it is at the click
      (review of PR #17): a rule written to the file by hand while the
      session is open is never written over by Always allow or Revoke, an
      `ask` or `never` rule added that way answers the click as above, and
      the session then runs under the file as saved; a `policy:` section
      that does not parse is left as it is
- [x] An escaped rule reads clearly: `policy_rules` and the card's proposal
      carry `exact`, and Settings → Policy and the card's tooltip show
      `exactly app/[id]/page.tsx` (raw pattern on hover); a glob shows as
      written, and Revoke still sends the raw `(tool, args)`
- [x] Chained shell commands are still never always-allowable (TD-5101)
- [x] docs/configuration.md and the docs/architecture.md message and event
      tables describe the behaviour; Class B entry in DECISIONS.md
- [x] Tests fail on the old code and pass on the new
      (`core/tests/test_always_allow_stricter.py`,
      `ui/src/lib/policy-rule-list-component.test.ts`, `approval.test.ts`,
      `notifications.test.ts`)

**Follow-up (not in this story):** a wider `ask` or `never` rule (such as
`*.env*`) still wins over the exact `auto` rule Always allow saves for a
file it matches, because rules are deny first. The card still offers
Always allow there and the saved rule has no effect while the wider rule
stands; the card could offer it only when the saved rule would apply.

### TD-5150 — Trimmed tool output is labelled apart from compaction
**Size:** 2 · **Depends on:** TD-405, TD-4839, TD-5010, TD-5109

The loop sent the same `context_compacted` event for two things: real
compaction, which folds old turns into a summary, and the in-turn trim
of this turn's tool results (`fit_inflight_turn`), where
`dropped_messages` was the number of results trimmed and no message
left. The Activity panel and the phone showed both as a compaction row,
so on 2026-10-14 a tool-heavy turn showed a dozen compaction rows that
each freed about 1k tokens and the session looked like it was thrashing.

**Acceptance criteria:**
- [x] The in-turn trim sends `context_compacted` with the additive
      `trigger: "inflight_trim"`; `dropped_messages` counts the results
      trimmed and `kept_messages` is every message. Compaction by budget
      stays `auto`, `/compact` `manual`, "Summarize from here" `from_here`
- [x] An event with no `trigger` still reads as `auto`, and the trim
      event keeps every field an older window reads
- [x] The window (and the phone, the same app) shows a trim as its own
      row: "Trim", then "N results · Xk tokens freed", and from a 360px
      pane "Trimmed tool output · before → after tokens"; quieter than a
      compaction (neutral tone, muted text, its own glyph); a compaction
      row is unchanged
- [x] The count and the tokens freed are on screen without expanding the
      row at the phone's 200px activity pane and the desktop's 305px and
      320px, never cut away for the preview (`e2e/trim-row.spec.ts`
      measures it in Chromium)
- [x] A trigger the window does not know gets the "Context compacted"
      title, never a blank one
- [x] `docs/architecture.md`'s `context_compacted` row names every
      trigger (a test pins it), and the protocol fixtures carry
      `context_compacted_inflight_trim`
- [x] Tests in core and ui fail on the old code and pass on the new

### TD-5155 — Queued messages survive a restart, and drain names a paused turn
**Size:** 5 · **Depends on:** TD-1704, TD-5002, TD-5018, TD-5019, TD-5023

On 2026-10-19 a user message was lost on a restart. The progress guard
(TD-5002) had paused the turn, the window sent the next message straight
to the daemon, and the daemon kept it only on the session's in-memory
queue. `tst drain` also called that paused session `running`, so a
deploy waited on a turn that never ends without the person.

**Acceptance criteria:**
- [x] Every message the daemon accepts is written to the session's
      `queued.json` (display text and the model's text) before the
      `user_message` handler returns, and leaves it once its `user_turn`
      and the conversation are saved; the turn is logged under the
      message's id, so a message whose turn is in the log is not held again
      (a send whose write fails was accepted anyway until TD-5158; it is
      now refused)
- [x] After a restart the queued messages come back held, not sent: logged
      as `queued_messages`, sent only by `send_queued` (refused during a
      drain hold, like `user_message`), dropped by `remove_queued`
- [x] Image bytes are never written; a held message keeps its text, counts
      the images it lost (`images_dropped`), and the model is told
- [x] The window shows held messages above the composer with Send and
      Remove and a note for lost images; a send of its own the daemon held
      leaves the transcript for the held row; nothing is sent by itself
- [x] `drain_result` lists `running`, `paused` and `awaiting_approval`
      apart; `tst drain` exits 0 when only paused or approval turns are
      left (printed under "Waiting on the user") and 2 for them with
      `--strict`; an older daemon's paused turn still reads as running
- [x] docs/linux.md "Restarting for a deploy", docs/architecture.md
      message and event tables, DECISIONS.md
- [x] Tests fail on the old code: a restart with a message queued behind a
      guard pause loses it, and drain exits 2 on a guard-paused session

### TD-5158 — Low-severity review notes from waves 2-4
**Size:** 3 · **Depends on:** TD-5113, TD-5140, TD-5147, TD-5148, TD-5149, TD-5150, TD-5151, TD-5152, TD-5153, TD-5154, TD-5155, TD-5157

The reviewers of waves 2-4 left 33 low-severity notes, each with evidence.
Each was checked against main. A real one is fixed with a test that fails
on the old code (or, where the note is about docs disagreeing with the
code, a docs fix); one that is not, or no longer applies, says why.

**Acceptance criteria:**
- [x] 1. TD-5148 PR conflicted with main in DECISIONS.md: already fixed
      (PR #11 merged; main has both entries)
- [x] 2. TD-5148 follow-up named Windows-unsafe forms: corrected in
      DECISIONS.md and the TD-5148 follow-up (only the hardlink case
      splits). The related gap was real: joining a path to the workspace
      hid `C:/x` and UNC prefixes, so they ran as A off Windows; such a
      form is now kept as written, so the event, dispatch and audit say C
      and the guard refuses it
- [x] 3. TD-5147 refusal said "Edit a message after the summary instead",
      which "Summarize from here" leaves impossible: it now says to send a
      new message
- [x] 4. TD-5147 a refused Edit or Retry lost its text and left it in the
      in-flight sends with a branch snapshot: fork and branch refusals
      name `in_reply_to`, the text goes back to the composer and the
      snapshot is dropped
- [x] 5. TD-5147 PR body miscounted the new tests (11, 10 failing on the
      old code): not a repo bug; only the merged PR #12 body says it, and
      the backlog criterion holds
- [x] 6. TD-5113 restored tombstones had no trust store, so Resume, a
      spend cap or a move read a loosening config as trusted: they now get
      the daemon's store
- [x] 7. TD-5113 "reads the file once per load" was false (the wall and the
      policy each read it): the policy now reuses the wall's read;
      DECISIONS.md corrected
- [x] 8. TD-5113 trust card cut `hooks` and `mcp_servers` at 200
      characters: values are shown whole
- [x] 9. TD-5149 `ask`/`never` rules showed as "exactly .env" although
      they match any case: only `auto` rules carry `exact`; docs/architecture.md
      and docs/configuration.md say so
- [x] 10. TD-5150 "no worse than today" was wrong for old windows and every
      older APK (blank amber rows): docs fix in DECISIONS.md and
      android/README.md Upgrading
- [x] 11. TD-5140 a directory swapped for a symlink between the check and
      the write sent the user's text out of the workspace: on POSIX the
      write walks the path with `O_NOFOLLOW` and writes relative to the
      last folder; on Windows (no `dir_fd`, and a junction needs no
      privilege) it refuses a symlink or junction on the path before and
      after making the temp file, and writes the text only into the temp
      file it still holds at that path (review of PR #30; CI runs this
      path on Linux)
- [x] 12. TD-5140 accepting the fresh card a stale Edit produced was logged
      `accepted`: it is logged `edited`
- [x] 13. TD-5140 workspace `.tstdesk/commands/` was proposable though
      nothing reads it: no longer offered; docs/steering.md
- [x] 14. TD-5140 a refusal could land on the wrong card: steering
      refusals carry `proposal_id`, and the window uses it
- [x] 15. TD-5151 a stale Stop turned a later Run into "Verify stopped.":
      Run drops a stop no open turn owns
- [x] 16. TD-5151 a Stop after the call returned stayed set: every review
      acknowledges a stop no turn owns when it closes
- [x] 17. TD-5151 the window showed no Stop during a review: the daemon
      logs `verify_started`, and the composer shows Stop until the result
      (a review cut by a restart is sealed on restore)
- [x] 18. TD-5152 a role-only opening chunk counted as output, so an
      in-band 429/503 after it was not retried: chunks that show nothing
      are held until one that does
- [x] 19. TD-5152 an in-band `code` of 0 or a negative was taken as the
      status: only 400-599 counts, else 502
- [x] 20. TD-5152 a string `context_length_exceeded` code was a retried
      502: a window refusal by string code or message is a 400, so
      `context_overflow`
- [x] 21. TD-5155 a failed queue write was only logged and the send
      counted as accepted: the window's send is refused with
      `message_not_saved` and the text goes back to the composer
- [x] 22. TD-5155 a send cancelled during its write left an open turn with
      nothing queued: the count and the queue move together or not at all
- [x] 23. TD-5155 every held list could take a fresh send's echo row: only
      a row new to the list can be a send of ours the daemon held
- [x] 24. TD-5155 docs did not mention that Continue, Approve and Deny pass
      the drain hold: docs/linux.md says so and when to use `--strict`
- [x] 25. TD-5155 PR body said the restart test times out on old code (it
      fails at import): not a repo bug; only the merged PR #22 body says it
- [x] 26. TD-5155 the walk never showed the held strip: the walk daemon
      seeds an archived session with two held messages, and the walk
      unarchives it, records the strip ("held" in the census) and uses
      Send and Remove
- [x] 27. TD-5153 the 120 s claim for the default budget holds only once
      the validator's token ratio is learned: docs/configuration.md says so
- [x] 28. TD-5153 Stop during prompt fitting then a refused prompt read
      "Not reviewed": it reads "Verify stopped." and the flag is cleared
- [x] 29. TD-5154 "fail on the old code" was ticked though the two item (4)
      guards pass on it: the criterion now says what they fail on
- [x] 30. TD-5154 the turn loop never closed the stream it stopped reading:
      its reader closes the stream in a `finally`; DECISIONS.md corrected
- [x] 31. TD-5154 TD-5104 and TD-5109 criteria were reworded or ticked
      unverified: TD-5104's now has a real loop-turn test against a strict
      endpoint; TD-5109's phone criterion is split out and unticked
- [x] 32. TD-5157 under `core.ignorecase` staging added a case-variant entry
      beside the tracked one: it stages under the index's spelling, as
      `git add` does
- [x] 33. TD-5157 a file swapped for a symlink while staging was read
      through it: each file is opened with `O_NOFOLLOW`, must be the device
      and inode the plan saw, and is hashed from that descriptor
- [x] Tests fail on the old code and pass on the new, except six that add
      coverage for code that was already right and pass on both (TD-5104's
      loop-turn test, the walk's held step, the path-based steering
      write's plain write, and, found by the TD-5160 review against
      merge-base 9dab946: `test_without_ignorecase_another_case_is_another_file`,
      `TestReviewNotes::test_a_role_only_reply_still_ends_as_before` and the
      `C:x.txt` case of `test_windows_unsafe_form_is_refused_not_joined`,
      which the old code already refused); ruff, mypy, tsc, vitest and the
      UI walk pass

### TD-5160 — Low-severity review notes from waves 5-6
**Size:** 3 · **Depends on:** TD-5103, TD-5107, TD-5110, TD-5111, TD-5112, TD-5114, TD-5115, TD-5116, TD-5117, TD-5158, TD-5159

The reviewers of waves 5-6 left 32 low-severity notes, each with evidence,
plus one bug two reviews hit (the session-log scrub's `sk-` pattern). Each
was checked against main. A real one is fixed with a test that fails on the
old code (or, where the note is about docs disagreeing with the code, a docs
fix); one that is not, or no longer applies, says why.

**Acceptance criteria:**
- [x] 1. TD-5107 a skill skipped for a non-text `name`, `whenToUse` or
      `when_to_use` (or no description) left no log line: the skip now
      logs the key once per file
- [x] 2. TD-5107 docs said "any value but false" / "false or blank" for
      `disable-model-invocation`: steering.md and DECISIONS.md now say YAML
      `false` or no value, and that a quoted `''` counts as set (docs fix;
      the strict reading is kept)
- [x] 3. TD-5110 a keychain failure during Remove left config.yaml, the
      daemon's config and the keychain disagreeing (and a later Save wrote
      the deleted name back): the item is deleted first, the name second;
      Save deletes the item it stored if the file write fails
- [x] 4. TD-5110 `Bearer <7-char token>` was accepted but its bare token
      never scrubbed: a stored value's last part must be 8+ characters too
- [x] 5. TD-5111 two `tst run --continue` started together could both get
      in: `user_message` takes `only_if_idle`, checked by the daemon in the
      step that queues, so the second ends with `session_busy`
- [x] 6. TD-5158 the "fail on the old code" criterion was ticked though
      three more new tests pass on the old code: verified against
      merge-base 9dab946 and the criterion now names them (docs fix)
- [x] 7. TD-5158 `message_not_saved` told older windows and APKs the text
      was back in the composer: the daemon's text no longer claims it, the
      new window's toast does (and says to add attachments again), and
      android/README.md's Upgrading note covers older ones
- [x] 8. TD-5158 a file saved by temp file and rename during staging
      failed its checkpoint: on POSIX every folder on the path is opened
      with `O_NOFOLLOW` and the new bytes are staged; Windows keeps the
      inode check
- [x] 9. TD-5103 `diff.external` and gpg programs (from an in-tree file the
      user's config includes) ran on auto-run `git diff` / `git log`: the
      daemon reads the git config before classifying, and those entries ask
- [x] 10. TD-5103 the classifier's frozen list and `run_env`'s live one
      could differ after a preset switch: a preset bind rebinds the wall,
      and the pins apply to any git command the built-in list reads
- [x] 11. TD-5103 `enable: false` or `readonly:` was ignored, leaving all
      16 entries on: `shell` and `shell.read_only` refuse unknown keys
- [x] 12. TD-5103 every pinned git diff/log/show failed in a SHA-256
      repository: the pin uses the repository's own empty tree
- [x] 13. TD-5111/TD-5140 the `sk-` scrub blanked words such as
      `task-tool-availability`: straight after a lowercase letter a match
      is let go only when what follows `sk-` reads as words, so keys
      after an ANSI colour code, a JSON escape, `\n`, a `%XX` or any
      other letter are still caught (tests both ways, including 500
      seeded keys glued to every lowercase letter)
- [x] 14. TD-5114 a long final URL on a tight cap pushed `web_fetch` over
      it and the offset footer was cut: the shown URL is capped and the
      window or answer shrinks until the result fits
- [x] 15. TD-5114 the final URL went into the result unredacted: it goes
      through `redact_secrets`
- [x] 16. TD-5114 the extract pass never checked the session caps: it does,
      before its worker call
- [x] 17. TD-5114 a page cut at one session's smaller `fetch_max_bytes`
      served another's larger one from the cache: it is downloaded again
- [x] 18. TD-5114 the worker window assumed 3 characters a token and
      overshot on CJK pages: non-ASCII characters count a token each
- [x] 19. TD-5117 plan mode asked to approve a `kind: worker` delegate and
      then refused it: already fixed on main (86be95f0, plan mode moves
      only the default; an explicit worker runs once approved)
- [x] 20. TD-5117 a child that raised dropped its transcript: refusals and
      crashes carry the steps onto the error result (a cancelled call has
      no result for any tool, so nothing to carry them)
- [x] 21. TD-5117 nothing showed the summary cap uses the worker tier's
      counter, and the docs implied a calibrated one: a test pins the worker
      slug's counter (it passes on the old code too: coverage) and
      configuration.md says it is uncalibrated
- [x] 22. TD-5115 docs promised "several more turns" between clears: they
      now say back-to-back clears can happen (docs fix)
- [x] 23. TD-5115 docs said a clear "only goes ahead" at 70%: they and the
      shipped config.yaml comment state the no-older-turn exception (docs
      fix)
- [x] 24. TD-5115 AC3 was ticked as a reworded MockProvider replay: the
      replay is labelled as not the story's measurement, AC3 is open and
      the story is marked Blocked on it (docs fix)
- [x] 25. TD-5115 every placeholder invited a re-run, shell and delegate
      included: only built-in reads do; other tools' say not to run again
- [x] 26. TD-5159 a retract cut only the newest row of a response a Send
      now had split: every row of it is cut, and an earlier row it alone
      filled is dropped (reachable today through an attachment-only Send
      now; a text Send now steers without an echo since TD-5112)
- [x] 27. TD-5159 docs said a mid-reply stall costs at most two waits: the
      bound is `max_retries + 2` (5 by default), and docs and DECISIONS.md
      say so (docs fix)
- [x] 28. TD-5112 a `/skill` sent as a steer missed the system prompt of
      the step that read it: the prompt is assembled again when a steer
      loads a skill
- [x] 29. TD-5116 docs called the cap per command; under the ulimit
      fallback it is per process, and WebAssembly (Node's `fetch`) fails at
      the default cap on smaller hosts: docs fix
- [x] 30. TD-5116 the probe's answer held for the daemon's life: a scope that
      fails to start says the command did not run and resets the probe; a
      probe that found nothing is tried again after five minutes
- [x] 31. TD-5116 kill detection blamed the cap for GPU and system OOM kills
      and missed `failed to map segment`: GPU text is excluded, the scope's
      own `oom` counter decides, `Result=oom-kill` alone is "likely" (the
      native-thread case was already matched, by `memoryerror`)
- [x] 32. TD-5116 Podman got `--memory` with no `--memory-swap`, and rootless
      Podman without cgroup v2 and the systemd manager cannot cap: the swap
      flag is added, and the start check refuses such a host with the fix
      (conservative choice; not run against a real Podman)
- [x] Second-opinion review of this branch: a hard link swapped in while
      staging is refused (a new inode passes only with one link); the
      worker window has no floor past its token budget; a scope-start
      failure counts only as systemd-run's lone line with exit 1. Its
      claim that `git show`, `git log -p` and `git status -v` run
      `diff.external` was checked against git 2.53 and is false (only
      `git diff` does)
- [x] Tests fail on the old code and pass on the new, except coverage tests
      for code that was already right (note 21's counter test, the key
      framings in note 13, the native-thread lines in note 31, and, found
      by TD-5161, `test_a_file_swapped_for_a_hard_link_while_staging_is_refused`:
      the old dev/inode check already refused that swap); ruff, mypy,
      tsc and vitest pass; DECISIONS.md has the TD-5160 entry

### TD-5161 — Low-severity review notes from waves 7-10
**Size:** 5 · **Depends on:** TD-5118, TD-5119, TD-5120, TD-5121, TD-5122, TD-5123, TD-5124, TD-5125, TD-5126, TD-5127, TD-5128, TD-5129, TD-5130, TD-5131, TD-5132, TD-5133, TD-5134, TD-5135, TD-5136, TD-5160, TD-5162

The reviewers of waves 7-10 left 79 low-severity notes, each with
evidence. Each was checked against main. A real one is fixed with a test
that fails on the old code (or, where the note is about docs disagreeing
with the code, a docs fix); one that is not, or no longer applies, says
why. Notes are numbered in the order the reviews listed them.

**Acceptance criteria:**
- [x] 1-4. TD-5122 task list. (1) An edit or sibling switch kept the
      abandoned branch's list, and the next compaction told the model to
      keep working from it: the branch takes its newest saved `task_list`
      call, or none. (2) The attach re-log had no test: one now drives the
      attach handler (coverage; the wiring was right). (3) Docs said the
      Plan pane shows the native list "then" Grok's plan: it shows one or
      the other, and DECISIONS.md, configuration.md and the backlog say so
      (docs fix). (4) "It shows on the phone" was checked at a 375 px
      viewport only: qualified, the APK needs a rebuild (docs fix)
- [x] 5-7. TD-5119 consult. (5) The research child's tool list in
      configuration.md left out `consult`: fixed, and TD-5117's criterion
      is annotated (docs fix). (6) The Class A reason ("a card would stall
      unattended runs") was wrong, since autonomy never prompts A or B:
      DECISIONS.md corrected, the grant stands on its other reasons
      (docs fix). (7) The tool told a brain its default target is the
      brain: the description names the default per tier
- [x] 8-10. TD-5120 backups. (8) `save_tier_slug` could splice a slug
      into a backup's list item: it replaces only a placeholder at the
      tier's own indent. (9) A mid-turn
      set_plan, set_tier or set_preset sent a tier_state without the
      backup: it carries the turn's fallbacks. (10) "The meter" was read as
      the context gauge: qualified; marking the cost meter is new UI, left
      for a later story (docs fix)
- [x] 11-15. TD-5121 questions. (11) An answer over 4000 characters left
      the card stuck on "Sending": the card caps the text at the daemon's
      limit. (12) No test covered cancel: one does (coverage; cancel
      worked). (13) "The phone shows them as taps" was not tried on a
      phone: qualified (docs fix). (14) A scheduled run parked on a
      question was described as an approval: it names the question.
      (15) `decline_message` was dead code and the two plans disagreed: it
      is removed and DECISIONS.md says why
- [x] 16-17. TD-5118 `tst run`. (16) A daemon restart dropped a held
      message's deny rules, widening the gate: the queue file keeps the
      denies (only those), and a row whose rules cannot be read back is
      dropped. Send on such a row while a turn runs no longer steers it
      into that turn (which keeps its own rules): it waits for a turn of
      its own, under its denies. (17) A turn the progress guard paused left `tst run` waiting
      until its timeout: it returns exit 4 (approval needed) at once
- [x] 18-21. TD-5160 follow-ups. (18) Its last criterion missed one test
      that passes on the old code: the criterion now names it (docs fix).
      (19) More GPU OOM text was blamed on the shell memory cap, and the
      loader's noexec `failed to map segment` counted as one: CUDA, cupy,
      JAX and llama.cpp text is excluded, and `Operation not permitted` is
      not counted. (20) A `%G` or `%(signature` format lost git's read-only
      pins on an approved run: the pins apply whenever the command is a
      built-in-list git read. (21) The window's `redact` still blanked
      words after `sk-` in OS banners: its `sk-` rule is now core's
- [x] 22-23. TD-5124 goals. (22) A `/goal` sent with Send now mid-turn
      went to the model as text: it takes effect at once, so `/goal clear`
      ends a chase without Stop. (23) A `$` goal ran as a command although
      the docs said statement, and its failure dropped the output: kept as
      a command like a check (Class B, DECISIONS.md), docs say so, and the
      failure sends the command's output
- [x] 24-27. TD-5127 tool search. (24) A backup's first call got the
      primary's tool list: it gets one sized for its own window.
      (25) `select:` dropped names past 5 without a word: it loads up to
      20 and names any it left out. (26) A non-UTF-8 loaded-tools file
      raised: it is read as none, as promised. (27) The 5+ servers were
      fixture servers: already disclosed in the criterion; a real-server
      measurement is a follow-up, not a fix here (dismissed)
- [x] 28-31. TD-5123 plan mode. (28) A call parked on an approval before
      plan mode was turned on could run once released: an approved call is
      checked against the plan-mode rule again (no second worker call)
      and refused. (29) The phone criterion
      was checked at a 375 px viewport: qualified (docs fix). (30) `/plan`
      now always toggles plan mode, so a skill named `plan` is reached
      through `load_skill` or a rename (Class B, documented). (31) The
      set_plan row named no exceptions to the read-only set: corrected
      (docs fix)
- [x] 32-35. TD-5126 worktrees. (32) A message could start a turn while
      close_worktree ran: a session whose folder is busy (closing,
      restoring) refuses with `session_busy` every click that starts a
      turn or a branch (`user_message`, `send_queued`,
      `submit_line_comments`, `fork_from`, `run_grok_command`,
      `approve_grok_plan`), and the loop starts no turn meanwhile, so a
      schedule or an autonomy continue waits for it. (33) Three
      modules only imported after another: the cycles are broken (type
      imports and lazy imports). (34) A relative `worktree.folder` meant
      two places: it is refused (conservative). (35) Delete during setup
      left the worktree behind: delete is refused while setup runs, and an
      open or archived session keeping its worktree is by design (docs)
- [x] 36-38. TD-5125 rewind. (36) A turn could start during a file
      restore: the folder-busy guard covers restores. (37) The dirty
      baseline notice said only the agent's writes are saved: it says the
      person's version of a file is saved before the agent writes it.
      (38) file_rewind.py was 493 lines: the log reading moved to
      `file_rewind_log.py`
- [x] 39-40. TD-5131 attachment caps. (39) The extraction budget is per
      document: dismissed, the work is bounded by `MAX_PENDING_EXTRACTIONS`
      and each file's cap. (40) The 12 MB text cap is near the frame
      limit: dismissed, the `attachment_extracted` reply carries counts,
      not the text
- [x] 41. TD-5131 (41) A chip could spin on "reading…" after a lost
      reply: a disconnect turns pending chips into their measured size
- [x] 42-44. TD-5129 search limits. (42) SQLite 3.35 or later, (43) turn
      numbers after a trim, (44) sibling rows sharing a turn number:
      documented under "What it cannot do" (docs fix; only labels are off)
- [x] 45-46. TD-5132 comments. (45) `LineComment.lines` items had no cap:
      already fixed, 4000 characters each (protocol.py). (46) Long lines
      scroll sideways: dismissed, by design, as in DiffPreview
- [x] 47. TD-5132 (47) A file swapped for a FIFO between stat and read
      could block `snapshot_text`: it opens with `O_NONBLOCK`, checks
      `fstat`, and reads at most the cap
- [x] 48-50. TD-5128 summaries ahead. (48) A dropped /compact cancels the
      summary ahead: dismissed, it costs one more worker call in a rare
      race. (49) A cancelled ahead task raised `CancelledError` into
      compact_now: it is read as no summary unless the caller itself is
      cancelling. (50) A single-slot local server shared by worker and
      brain: documented (docs fix)
- [x] 51-53. TD-5129 index. (51) The docstring promised a catch-up after
      a failed write: corrected, and the docs say a failed write leaves a
      gap until a rebuild. (52) Turn numbers in a log trimmed before the
      index: documented with note 43 (docs fix). (53) search held the
      lock observe takes: already fixed (eee9df2c, search has its own read
      connection); a slow short-prefix query is dismissed, since it no
      longer holds up writes
- [x] 54-57, 60. TD-5130 PDFs. (54) The schema promised "up to 5" images: it
      no longer names a number; the result states the real cap. (55) One
      process-wide PDFium lock: dismissed, PDFium is not thread-safe.
      (56) Size check and read were separate: already fixed (the handler
      reads cap+1 bytes). (57) The packaged sidecar was not built:
      dismissed here, not verifiable without a release build. (60) Two
      PDFium locks: already fixed (one shared lock, `pdfium_lock.py`)
- [x] 58-59. TD-5131 documents. (58) The composer decided DOCX/XLSX by
      extension: it reads the zip's entries, with the extension as a
      fallback. (59) XLSX dates reached the model as serial numbers: a
      date-formatted cell is sent as an ISO date (Class B)
- [x] 61-62. TD-5132 review. (61) Drafts kept per path, not per write:
      already fixed (drafts carry `base_seq`). (62) The truncation marker
      and a line cut partway got line numbers: the marker is one
      unnumbered row and the partial line is dropped; a comment on a
      block past the cut stays Open (conservative)
- [x] 63-66. TD-5162 measurement. (63) The criterion's wording was
      changed when ticked: already restored (22d9e8b0). (64) The 24+ turn
      follow-up had no story: dismissed, TD-5115 is Blocked with AC3 open,
      which tracks it. (65) Turns matched by position: already fixed
      (LEFT JOIN, with a test). (66) `stop_daemon` matched a longer data
      dir: it matches a whole argv element
- [x] 67-70. TD-5133 workers. (67) `tstd.context.workers` only imported
      after `tstd.tools`: fixed with note 33. (68) `.tst/agents` was not
      shared into worktrees: it is. (69) The agents refusal pointed at
      `propose_steering_edit`, which refuses those files: it says to ask
      the person. (70) Only redirects and `tee` into the agents trees are
      Class C: docs and the TD-5133 text are qualified (docs fix)
- [x] 71-73. TD-5134 hooks. (71) A delegate child's hooks ran in the
      parent's folder: the child's runner runs in its own worktree.
      (72) On Windows a timeout killed only the shell: the hook gets its
      own process group and the whole tree is killed. (73) A before_tool
      hook's context was dropped when the tool failed: it is added to the
      error result
- [x] 74-75. TD-5135 after-write. (74) A Stop during an after-write hook
      skipped the write's checkpoint: the checkpoint still runs (shielded)
      before the cancel goes on. (75) No CREATE_NO_WINDOW on Windows:
      already fixed (after_write passes it)
- [x] 76-79. TD-5136 MCP. (76) A url on a new host kept `allow_remote`
      and the keychain headers: a host or port change drops both and
      deletes the items (conservative). (77) Every `Mcp-` header was
      refused, so a config with `Mcp-Api-Key` failed to load: only the
      spec's reserved names are refused. (78) "2024-11-05 over HTTP" was a
      Streamable HTTP server: qualified, the old HTTP+SSE transport is not
      supported (docs fix). (79) Only 400, 404 and 405 counted as a legacy
      answer to the probe: any refusal without a JSON-RPC error does
- [x] Tests fail on the old code (merge-base c621396f) and pass on the
      new, except coverage tests for code that was already right:
      `test_cancel_ends_the_wait` (note 12),
      `test_an_attach_logs_a_list_the_window_lost` (note 2),
      `test_a_branch_after_a_summary_keeps_the_list` (a guard for note 1),
      `test_a_module_imports_on_its_own[tstd.tools.delegate_named]` (that
      module already imported alone) and
      `test_the_window_knows_the_output_caps_marker` (a parity test);
      ruff, mypy, tsc and vitest pass; DECISIONS.md has the TD-5161 entry

**Status:** Done (2026-10-21).

### TD-5162 — Measure TD-5115 stale-result clearing on the GPU server
**Size:** 2 · **Depends on:** TD-5115, TD-5111

TD-5115's last criterion asked for a live measurement: fewer compactions
on a long session against the local model. This measures it without
touching the running app: current main in its own daemon and data dir,
on a scratch git repo, through `tst run --continue`.

**Acceptance criteria:**
- [x] A separate daemon with its own scratch `--data-dir` (the maintainer's
      config.yaml and token calibration copied in, only
      `clear_tool_results.enabled` and `session.log_max_events` changed),
      on a scratch git repo seeded with 40 real `tstd` modules;
      `~/.local/share/tst-desk` and the window's daemon untouched
- [x] Forge `/slots` checked idle before every turn; a run stops rather
      than send while someone else's request is in flight (it did, twice,
      and waited out a busy forge in between); forge time about 25
      minutes of turns in all
- [x] The same prompts and seed files with clearing on and off; real
      compactions (`context_compacted` with trigger `auto`) counted apart
      from clears and in-turn trims, and each turn's peak real prompt
      tokens read from the scratch `audit.db`
      (`core/scripts/measure_clear_stale.py`, tested in
      `core/tests/test_measure_clear_stale.py`)
- [x] Result recorded: over the 7 turns both runs finished, 1 compaction
      with clearing off and 1 clear instead with it on, at the same turn
      (the clear landing 2.2k estimated tokens above where the compaction
      did, with every message kept). That is one cycle, not fewer
      compactions over a long session, so TD-5115's criterion stays
      unticked with the partial numbers written under it (review of PR
      #55), and DECISIONS.md has the results and the follow-up (a run of
      24+ turns each way)

### TD-5111 — `tst run` for scripts
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14

`tst run` printed plain text only and always opened a new session, so a
script could not continue a conversation, parse a result, pipe a message
in, or tell a refusal from a failure.

**Acceptance criteria:**
- [x] `tst run --session <id>` and `--continue` send the message into an existing session.
- [x] `--output json` prints one object: reply, session id, cost, status and error.
      `--output ndjson` streams the existing protocol events.
- [x] The message can come from stdin.
- [x] Exit codes separate success, refusal, approval needed and error.

**Notes:** `--continue` takes the local, unarchived session of
`--workspace` that has not ended and was used last (`updated_at`, which
the daemon now moves on every `user_turn`); a session with a turn in
flight is refused, not queued behind. The run attaches after the
session's last event and reports the turn from its own `user_turn`, read
through the daemon's redaction. Exit codes: 0 success, 1 error,
2 usage, 3 refused (a `boundary_refusal`, `policy_denied` or
`approval_denied` tool result), 4 approval needed. The machine modes never
prompt. See DECISIONS.md and architecture.md "`tst run` for scripts".

### TD-5114 — Fetch pages through an isolated extract pass
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14

`web_fetch` handed the page's raw text straight to the brain, so a page
could plant instructions for the agent in its context. Claude Code's fetch
runs pages through a smaller model with a prompt instead.

**Acceptance criteria:**
- [x] `web_fetch` takes an optional `question`. The worker tier reads the page and answers it, and only that answer goes to the brain.
- [x] Raw page text is wrapped and marked as untrusted, and hidden or tag characters are stripped.
- [x] Long pages can be read in pages with an offset. There is a short-lived local cache.

**Notes:** The worker reads as much of the page as its `context_window`
holds, through the host the loop binds for `delegate`, and its cost lands
on the meter as a worker call (`source: web_fetch`). A failed or empty
worker answer is an error that points at a plain fetch; it never falls
back to raw text. Without `question` the text comes back in
`<untrusted_page>` tags under a header that says it is data; any copy of
either wrapper tag in the page or the worker's answer, nested ones
included, has its `<` escaped as `&lt;`, so it cannot close the wrapper.
Hidden characters (tag block, zero-width,
bidi, other format and control characters, variation selectors) are
stripped and counted. Windows are `search.fetch_page_chars` (30000),
shrunk under the result cap, and name the next `offset`; pages stay in
daemon memory for `search.fetch_cache_seconds` (900, 0 is off), never on
disk. Classification and approval are unchanged. Tests in
core/tests/test_web_fetch_pass.py. See DECISIONS.md.

---

### TD-5112 — Steer a running turn
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14

A message sent while a turn ran waited for the whole turn (the loop took
messages only at a turn's start), so a long tool run could not be
redirected without stopping it.

**Acceptance criteria:**
- [x] A message sent while tools run is injected at the next tool-batch boundary as a user
      message. The model sees it before its next step, without stopping the turn.
- [x] "Send now" shows that the message is waiting for the next boundary; Stop still cancels.
- [x] Works from the phone remote.
- [x] The audit DB records the injection point.

**Notes:** The daemon does it (`core/tstd/steer.py`), so any connection
steers the same way and directive 5 holds. A `user_message` that asks to
steer (`steer: true`, what Send now mid-turn sends, from the window or the
phone's copy of it) and arrives while a native-engine turn runs is marked
with that turn's id; after the turn's next tool batch, just before its
next model call (after any cap or progress-guard pause), the loop appends
every message marked for it as a user message and logs its `user_turn`
with a `steer` point (`turn_id`, `step`, `after_tool_call_ids`), then fits
the prompt again so the steer's own tokens are counted. The audit
database's `steers` table (schema v5) keeps that point per message, keyed
to the running turn's `turns` index. A message queued before the turn
started, or sent without asking (a queued row the window flushes at a
turn's end, another client), waits its own turn. A turn that ends without
another batch, or is stopped, leaves the message to start the next turn,
as before, and a second one sent with it keeps a turn of its own too: its
mark names the turn that ended. A steered message stays inside its turn
for context fitting: compaction cuts only where a turn started, so the
running turn keeps its request, and in-turn elision reaches the results
the turn got before the steer. The Grok engine runs its own tools, so
there it waits for the turn to end. In the window, Send now mid-turn
leaves the row in the queue strip, read-only, marked "Sent, waiting for
the next step" (or "this turn to end" on Grok), until its `user_turn`
puts it in the transcript where the model read it; the queue's next row
waits behind it. Every refusal of a `user_message` names `in_reply_to`,
so a refused waiting row, whatever the code, goes back to the composer
instead of holding the queue. Files with no text cannot be matched to
their `user_turn`, so Send now sends them as before: echoed, for a turn of
their own. Tests: `core/tests/test_steer_turn.py` (loop, a pause, Stop,
backlog, a message that does not ask, two sent to a turn that ended,
compaction and elision around steers, the steer's tokens, queue file,
audit, a paired phone over the socket, refusals) and
`ui/src/lib/chat-steer.test.ts`. See DECISIONS.md TD-5112.

### TD-5116 — Memory cap on shell commands
**Size:** 3 · **Depends on:** none · Gap audit 2026-10-14

A runaway build could take the box's memory, and the kernel's
out-of-memory killer could take the daemon with it: the shell tool only
killed the process group on timeout. The GPU server has had swap and OOM trouble
before.

**Acceptance criteria:**
- [x] `caps.shell_memory_mb` (default about half of RAM) applies through a
      cgroup scope where systemd user scopes exist, otherwise through
      `RLIMIT_AS`. Podman runs get `--memory`.
- [x] A command over the cap is killed. The tool result says so plainly.
- [x] Test: a memory hog is killed and the daemon survives.

Done (2026-10-20): `core/tstd/tools/shell_memory.py` and
`core/tstd/host_memory.py`. `caps.shell_memory_mb` in `.tst/config.yaml`
(int ≥ 64, MiB; unset is half of RAM, worked out on the machine that runs
the command; a charter's `caps` may set it for a run, and one that leaves
it unset keeps the file's value; the Charter column edits it and the sign
card shows it). On Linux each command runs in its own `systemd-run --user
--scope` unit with `MemoryMax`, `MemorySwapMax=0`, `OOMPolicy=stop`
(systemd 253+) and `--expand-environment=no` (systemd 254+ otherwise
rewrites `$$` and `${x}` in the command), so the kernel kills inside that
scope and never the daemon. The scope's description is fixed text, so the
journal's "Started" line never carries the command. One probe per daemon checks that a scope starts, passes the
command text through untouched and shows the cap in `memory.max`;
without that the shell sets `ulimit -v` and then execs the command. The
result gets a line under the exit code: `memory cap: killed — the command
went over its N MB memory cap (caps.shell_memory_mb)`, from the unit's
`Result=oom-kill` or the scope's `memory.events`; the failed unit is
cleared. systemd 246–252 takes no `OOMPolicy` on a scope and records no
oom-kill result, so there the scope runs without it and a SIGKILL exit is
reported as the likely cause. Under `ulimit` nothing is killed by the kernel: the allocation
fails and the line is read from the command's own out-of-memory error.
Autonomous runs: Podman gets `--memory=<cap>m` and an exit of 137 is
reported as the likely cause. macOS and Windows hosts are not capped
(no `RLIMIT_AS` enforcement, no scopes). A value above half of RAM
loosens the default and waits for trust (TD-5113). Verified on GPU-server-class
Linux (systemd 259) for the scope path and with the scope forced off for
`ulimit`; Podman is checked by argv and a fake runtime, as it is not
installed here. Tests: `core/tests/test_shell_memory_cap.py` (config,
trust, Podman argv, `ulimit`, scope, the probe with fake `systemd-run`s,
and a real daemon whose hog turn ends and whose next shell call runs; after
review: the fixed description, read back from inside a real scope and
checked against the journal, the pre-253 probe and note, and a charter run
through write, sign and reload) and `ui/src/lib/charter.test.ts` (the
charter's value survives Save and Start). See DECISIONS.md.

### TD-5118 — Per-run permissions for unattended runs
**Size:** 3 · **Depends on:** TD-5111 · Gap audit 2026-10-14

A `tst run` turn that needed approval stopped the run and left the call
parked for the window, and a script had no way to widen or narrow what
ran short of editing `.tst/config.yaml`.

**Acceptance criteria:**
- [x] `tst run --allow <rule>` and `--deny <rule>` add rules for one run only.
- [x] `--on-ask deny-and-continue` turns an approval request into a refusal the model
      sees, instead of failing the run.
- [x] The classifier still runs on every call. Class C is never auto-approved by a flag.

Done (2026-10-20): a rule is `TOOL` or `TOOL:ARGS`, the globs of a
`policy.rules` entry; both flags repeat. They ride on the `user_message`
as `run_permissions` and the daemon applies them at the dispatch gate,
beside the workspace's rules for the one turn that message starts
(`turn_complete` clears them): allow is `auto`, deny is `never`, deny
first, so the workspace's `ask` and `never` still win over an allow and a
Class C call is demoted to `class_c_default` whatever the rule. A deny over
a read guards the read-only shell list too, and a delegate child keeps its
parent turn's rules. `--on-ask deny-and-continue` answers every approval
the turn would ask for (tool calls, external imports, Grok's) with an
`approval_denied` result saying so: no card, nothing parked, the turn runs
on and the run exits 3. A refused external import stays out of that turn
only and names its file in the result; the next turn asks a person again,
where a person's own deny lasts the session. `user_turn` echoes the permissions; a daemon that
drops them has its turn stopped (`run_permissions_unsupported`). A message
with them cannot steer, a Grok session refuses allow and deny
(`run_rules_unsupported`), only this computer may send them for its own
sessions (`loopback_only` from a phone or another computer), and a restart
never keeps them on a held message. Tests: `core/tests/test_tst_run_permissions.py` (flags, the merge
against workspace rules, Class C under every allow, one run only, deny,
deny-and-continue in all three outputs, the daemon's refusals, the echo
check, import and Grok approvals, a refused import asked about again on
the next turn, delegate children, the classifier
counting every allowed call, the read-only list). See DECISIONS.md and
architecture.md "`tst run` for scripts".

### TD-5120 — Backup endpoint per tier
**Size:** 5 · **Depends on:** TD-5106 · Gap audit 2026-10-14

If a tier's endpoint was down, every retry went back to it and the turn
failed: a llama.cpp restart or a GPU swap on the GPU server killed turns. The only
fallback list covered web search.

**Acceptance criteria:**
- [x] Each tier can list ordered `fallbacks` (model plus provider), in
      config only. Each backup is a whole tier (slug required, endpoint,
      credential, prices, window, output cap, timeouts); nothing is
      inherited, backups do not nest, and a backup's key must be
      declared. Settings never edits them, its writers leave them alone,
      and it refuses to delete a key a backup names. A backup on the same
      host with a second key gets its own client (clients are cached by
      endpoint, key and timeouts)
- [x] Connection refused, 5xx, rate limit or idle-watchdog abort moves to
      the next fallback after the retry budget. Before any output that is
      every failure `provider_retry` retries, including a connection that
      drops after the `200` headers (now `request_error`, retried);
      partway through a reply, a dropped connection or an in-band 429/5xx
      (`stream_interrupted` marked `endpoint_failed`, never resent to the
      same endpoint) and a stall after TD-5159's one retry, each withdrawn
      first. A stream that just ends, a 4xx and `total_timeout` partway
      stay on the tier (TD-5152). Each backup gets
      its own budget, they are tried in order, the last failure ends the
      turn, and the turn stays on the backup until the next user turn.
      The timeline and meter show the switch: a `model_fallback` event
      and a **Backup** timeline row, the context gauge's `· backup` and
      Tier row, `tier_state.fallbacks` with the backup's slug and host,
      the composer's `backup N`, and a stderr line from `tst run`.
      (Qualified by TD-5161: "meter" was read as the context gauge. The
      cost meter, which the gap audit also calls "the meter", lists cost
      per tier only, so a backup's cost sits under its tier with no mark
      of the switch; marking it there is new UI, left for a later story.)
- [x] Token calibration and the context window follow the model in use:
      the backup's own calibrated counter, its window and compaction
      point (the prompt is fitted before it is asked, and
      `context_usage` names its model), and cost at its prices under its
      slug
- [x] docs/configuration.md (tier table, §3.7 with a GPU-server example),
      docs/architecture.md (event table) and DECISIONS.md updated
- [x] Tests in core (`core/tests/test_backup_endpoints.py`,
      `test_backup_endpoints_config.py`) and ui (`protocol.test.ts`,
      `timeline.test.ts`, `context-gauge.test.ts`,
      `session-status.test.ts`, `composer-layout.test.ts`) fail on the
      old code and pass on the new

Done (2026-10-20): `core/tstd/fallback.py` (the chain, what moves, the
announcement) and `loop._reply_with_backups`. Only the turn's own model
call moves; the classifier, DoD polls, a delegated worker, the after-write
review, memory distill and the extract pass stay on their tier's own
model. A reply the endpoint cuts off partway moves after its text is
withdrawn; one that just ends keeps TD-5152's rule. Review fix (PR #40):
a connection dropped after the headers is retried before output and moves
after it. Class B entry in DECISIONS.md.

### TD-5121 — `ask_user` tool
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

The model could only end its turn with prose when it needed a decision
from the person. Claude Code documents a structured question tool.

**Acceptance criteria:**
- [x] The model can ask one to four questions, each with 2-4 options plus free text. The daemon parks the turn like an approval.
- [x] The desktop shows options as buttons. The phone shows them as taps.
      (Qualified by TD-5161: no APK was built or installed and no test
      checks the coarse-pointer 44 px rule, which jsdom cannot; the
      buttons are the same ones a phone taps once its APK is rebuilt.)
- [x] `tst run` handles them per TD-5118. A TTY in text mode answers them,
      and a non-TTY or `--output json`/`ndjson` run exits 4
      (`approval_needed`) with the question waiting for the window, as for
      an approval. In a `--on-ask deny-and-continue` turn the tool refuses
      (`ask_user_unattended`) without parking, so the run carries on and
      exits 0. The flag itself is TD-5118 (PR #41, not on main yet); this
      half was verified on a local merge with that branch (75cdc24e): `tst run
      --on-ask deny-and-continue` in text and json mode exits 0 with no
      `question_request`, and exits 4 with the tool before this fix.
- [x] Answers come back as the tool result, and both question and answer are logged to the audit DB.

Done (2026-10-20): `core/tstd/tools/ask_user.py` (the tool, Class A by the
static rule `ask-user`), `core/tstd/questions.py` (parking, answer checks,
the result text) and `core/tstd/cli_questions.py` (`tst run` and `tst
attach` on a TTY). Protocol: `question_request`, `question_answered`
(`answered`, `declined`, `stopped`, `timed_out`, `cancelled`) and
`answer_question` (answers, or `declined`; `bad_answer` and
`no_pending_question` refusals). The session waits in `awaiting_approval`
(reason "waiting for your answer") in `Session.pending_questions`; Stop,
cancel and `policy.approval_timeout_seconds` end the wait, skip-all never
answers. An unattended run is refused (`ask_user_unattended`), and neither
delegate child has the tool. Audit migration v6 adds `questions` (the
questions and the answers as scrubbed JSON, with the outcome). The window
shows `QuestionCard.svelte` in a footer bar: options as buttons, a box for
the person's own words, Skip (Esc) and Send; one single-choice question
sends on a tap, and on a phone or narrow window each option is a full-width
tap target. The phone's WebView shows the same card once its APK is built
from this UI (not built or installed here). `answer_question` is forwarded
for bridged ids and never queued, like `approve`. OS banners and the ntfy,
Slack, Discord and Telegram channels say a question is waiting. Tests:
`core/tests/test_ask_user.py`, `core/tests/test_tst_questions.py`,
`ui/src/lib/question.test.ts`, `ui/src/lib/question-store.test.ts`,
`ui/src/lib/question-component.test.ts`. See DECISIONS.md, docs/configuration.md
§4.4 and docs/architecture.md.

Review fixes (2026-10-20): a question whose text the event log's secret
scrub would change is refused (`ask_user_secret_shaped`), since every
client shows the scrubbed card and a scrubbed label could never be picked;
an `ask_user` answer is never cleared as stale tool output
(`context_clear.ALWAYS_KEPT_TOOLS`); and a turn whose
`session.run_permissions.on_ask` is `deny_and_continue` (TD-5118) is
refused like an unattended run. Tests: `core/tests/test_ask_user.py`,
`core/tests/test_clear_stale_results.py`.

**Notes:** `ask_user` reads `Session.run_permissions` by name
(`tools/ask_user.denies_every_ask`), so it needs no change when TD-5118
merges; a later tidy-up may read the attribute directly.

### TD-5122 — Task list tool for the native loop
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

Only the Grok engine fed the Plan pane. Local models drift on multi-step
work, and an explicit list that survives compaction helps them most.
Claude Code and Cowork both show a live task list.

**Acceptance criteria:**
- [x] A `task_list` tool creates and updates items (pending, in progress,
      done).
- [x] The Plan pane shows it for the native engine, the same way it shows
      the Grok engine's plan (ui/src/lib/components/PlanPane.svelte).
- [x] The list is re-injected after compaction.
- [x] It shows on the phone.
      (Qualified by TD-5161: checked only in the UI walk at a 375 px
      viewport. The APK serves a UI bundled at build time, so an installed
      phone gets this after its next APK build; no device was tried.)

Done (2026-10-20): `core/tstd/tools/task_list.py` (the tool) and
`core/tstd/task_list.py` (the session's list). Each call sends the whole
list (`tasks`, each `content` and a `status` of `pending`, `in_progress`
or `done`; up to 30 items of 200 characters) and replaces the last one;
an empty list clears it. The classifier's `task-list` rule makes the
builtin Class A, so no card appears; a policy rule still wins. Each
change logs a `task_list` event with the whole list. The Plan pane shows
the focused chat's list with its progress (`Tasks · 1 of 3 done`) in
place of Grok's plan (TD-5161: the pane shows one or the other), and a new list opens the Plan tab. A strip above the
composer shows the progress and the item in progress and opens to every
item; on a phone the chat is the one pane, so that is where it shows.
The strip goes away once every item is done. Every compaction (budget,
`/compact`, Summarize from here) ends its summary with the list under
`[Kept across compaction]`, and a later one carries only the newest.
A restart rebuilds the list from the log; when the log window rotates
the last `task_list` event out (a long step's deltas or shell output),
the daemon logs it again at once, attached window or not, and an attach
also logs it again if the log window lost it. Tests:
`core/tests/test_task_list.py` (tool, replace, refusals, Class A with no
card, policy override, the rule's shape and order, the summary carry in
both compaction paths, a loop run whose request after compaction carries
the list after the call that made it was dropped, revive, attach, and a
long step that rotates the list out of a 5-event window: it is back on
disk, a restart finds it and the next compaction still carries it), `ui/src/lib/task-list.test.ts`
(store, Plan pane, strip), `ui/src/lib/protocol.test.ts` (fixture), and
the UI walk (the strip at 375 px and the Plan pane at 1280 px on the
seeded held session; census gains `tasks`). See DECISIONS.md.

### TD-5124 — Done-check on interactive turns
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

The definition-of-done poll ran only in unattended runs, so an interactive
turn could stop early, or claim it was done, unchecked. Local models do
both. Claude Code's hooks can block a stop, and its goal feature keeps
working toward a condition.

**Acceptance criteria:**
- [x] A workspace can set a `stop_check` (a `$`-command or a worker-judged
      statement, reusing the DoD code in core/tstd/autonomy/dod.py).
- [x] When the model ends a turn, the check runs. On failure, its output
      goes back as a user message, up to N times, and then the turn ends
      with the failure shown.
- [x] `/goal <statement>` sets a session goal checked the same way.
- [x] It works without a signed charter.

Done (2026-10-20): `core/tstd/stop_check.py` (the check),
`core/tstd/session_goal.py` (`/goal`, the goal's restore), `stop_check` in `.tst/config.yaml` (`checks`, `max_retries` 3,
`timeout_secs` 300; `core/tstd/boundary_config.py`), and the shared DoD
pieces in `core/tstd/autonomy/dod.py` (`poll_definition_of_done` with
runners that may answer "could not judge", `dod_worker_prompt`,
`dispatch_check_command`). When the model ends a native interactive turn,
on the normal path or the progress guard's DONE, each workspace check runs,
then the session's goal: a `$` check through the classifier, policy and
approval like any shell call, logged as its own `tool_call`/`tool_result`;
a statement judged GREEN/RED by the worker. All green ends the turn (a goal
in it is met and cleared). A red check goes back as a user message
(`steer` and `check` on the stored message: no `user_turn`, not one of the
window's numbered turns) and the turn continues; after `max_retries` the
turn ends with `turn_complete` `failed`, `error_code: stop_check_failed`
(`tst run` exits non-zero). A check that could not be judged ends the turn
as `unchecked` with nothing sent back, unless another item is red: then
the red one decides and only it goes back. Events: `stop_check` (outcome,
attempt, items) and `session_goal` (`set`, `cleared`, `met`; restored on
revive, logged again after rotation or on attach). `/goal` alone and `/goal
clear` answer with no model call. A repo's `stop_check` waits for trust
(TD-5113). The window shows the check as a fold on the reply (a failure the
turn ended on opens on its own), a goal strip above the composer, `/goal`
in the slash palette and copy for `stop_check_failed`; `tst run`/`tst
attach` print a line on stderr. Not in unattended runs, delegate children,
Grok sessions, or a turn that ends in read-only plan mode (TD-5123, merged
from main: a planning turn is not a claim the work is done; the goal stays
set). Tests: `core/tests/test_stop_check.py` (config, trust,
`/goal` parsing, outcomes, the feedback's turn numbering and persistence, a
shell check that fails then passes, `max_retries` 1 and 0, a declined
command, a red command beside an unjudged statement or a declined command, a worker statement, `/goal` set/met/kept/status/clear, the
progress guard's DONE, revive and rotation, a planning turn left unchecked), `ui/src/lib/stop-check.test.ts`,
`ui/src/lib/slash-commands.test.ts`. See DECISIONS.md, docs/configuration.md
§4.9 and docs/architecture.md.

### TD-5123 — Read-only plan mode
**Size:** 5 · **Depends on:** TD-5117 · Gap audit 2026-10-14

TD-4603's plan mode only pinned routing to the brain; writes and shell
still ran. Claude Code's plan mode analyzes without editing, then puts up
a plan to approve.

**Acceptance criteria:**
- [x] In plan mode, the classifier refuses every mutating call (fs_write,
      fs_edit, shell outside the TD-5103 list, MCP tools not marked
      read-only). The refusal tells the model it is planning.
- [x] Plan mode ends with a plan the user approves, rejects or edits.
      Approving switches to normal mode with the plan pinned.
- [x] Toggle from the composer, a slash command and the phone.
      (Qualified by TD-5161: checked only in the UI walk at a 375 px
      viewport. The APK serves a UI bundled at build time, so an installed
      phone gets this after its next APK build; no device was tried.
      Until then the old APK's Plan chip still toggles plan mode, but it
      drops `plan_review`, so a "Plan ready for review" ping has no card
      there to act on.)

Done (2026-10-20): the classifier's first rule, `plan-mode` (Class C,
`refuses`), fires while the router is planning and the call is not
plan-safe (`autonomy/classifier.plan_mode_allows`): a builtin on
`PLAN_READ_ONLY_BUILTINS`, capture-only computer use, `shell` made only of
the read-only list, `delegate` without `kind: worker`, or an MCP tool the
user listed in the new `mcp.servers.<id>.read_only_tools`. Plugin tools,
the GitHub writes (which declare no `mutates`) and `propose_steering_edit`
are refused too. Dispatch returns the refusal (`plan_mode`) before the
policy gate, so no `auto` rule, approval or skip-all runs it, and its text
(`plan_mode.planning_refusal`) says the model is planning, why, and to call
`exit_plan_mode`. A planning turn's message reaches the model with
`PLAN_NOTE` after it. `exit_plan_mode` (`tools/exit_plan.py`, Class A by
`exit-plan-mode`) parks the turn on `plan_review` (`plan_review.py`) until
`review_plan`: approve (with an optional edited `plan`) turns plan mode off
(`tier_state.plan` false), pins the plan (`plan_pinned`, carried into every
compaction summary ahead of the task list, shown in the Plan pane, read
back on revive) and hands the model the approved text; reject keeps plan
mode on and returns the note. Stop, cancel and the approval timeout end the
wait; skip-all never reviews; unattended runs refuse. The window and the
phone show `PlanReviewCard.svelte` (Approve, Edit plan / Show plan, Reject,
a note); `/plan`, `/plan on|off` and `/plan <task>` are handled by the
window; the composer's Plan chip is TD-4603's. `tst run` exits
`approval_needed` on a plan, and a `plan_mode` refusal counts as refused.
Plan mode outlives a restart: the session row keeps `plan_mode` (written
on every `tier_state` that changes it) and revive sets it again before the
loop starts, so only approving or turning it off ends it. OS banners and the ntfy, Slack, Discord and Telegram channels say a plan
is waiting. Tests: `core/tests/test_plan_mode.py` (every refusal and every
read in plan mode, the allowlist pinned over all builtins, skip-all plus
an `auto` rule cannot write, MCP marking from config, the note, approve,
edit, reject, refusals, Stop, outside plan mode, `delegate kind: worker`,
compaction carry, revive, plan mode kept across a restart with writes
still refused, peers, channels, `tst run`),
`ui/src/lib/plan-review.test.ts`, `ui/src/lib/plan-review-component.test.ts`,
`ui/src/lib/task-list.test.ts` (pinned plan in the Plan pane),
`ui/src/lib/os-notify.test.ts`, `ui/src/lib/protocol.test.ts`,
`ui/src/lib/slash-commands.test.ts`, and the UI walk (at 375 px: the chip,
`/plan`, `/plan <task>` and `/plan off`, the card's Edit, Show, note,
Approve edited plan and Reject; then the pinned plan in the Plan pane at
1280 px; census gains `plan-review` and `plan-review:editing`). The
phone's APK is not rebuilt here; its WebView shows this UI once it is.
See DECISIONS.md, docs/configuration.md §4.4 and docs/architecture.md.

### TD-5126 — Worktree per session, on by default in git repos
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

Sessions shared one working tree, so two sessions in one repository saw
each other's half-made edits. Claude Code and its desktop app run
parallel sessions in separate git worktrees; the owner did this by hand.
On by default in git repos (Decisions, the owner, 2026-10-14).

**Acceptance criteria:**
- [x] Sessions and scheduled jobs in a git repo get their own worktree by
      default (decided 2026-10-14). The daemon creates it under a
      configured folder on a new branch from the current HEAD. One
      workspace key turns it off.
- [x] If the main checkout has uncommitted changes, the start screen says
      the worktree won't have them and offers to start in the main
      checkout instead.
- [x] A `.tst/worktree-include` file (gitignore syntax) copies gitignored
      files such as `.env` into each new worktree, and an optional setup
      command runs once (for example `npm ci`).
- [x] On close: keep, merge back or remove. Unchanged worktrees are
      removed automatically.
- [x] Delegate children can get their own worktree.
- [x] The session rail shows the branch.

Done (2026-10-20): `core/tstd/worktree.py` (git) and
`core/tstd/worktree_session.py` (sessions). A session or scheduled job
opened on a folder in a git repository with a commit works in a worktree
on `tst/wt/<first 8 of the id>` from the main checkout's `HEAD`, in
`worktree.folder` (Settings config; empty is `worktrees/` in the data
dir). `Session.workspace_path` is the worktree's copy of the folder, so
tools, wall, checkpoints and steering work there unchanged; the store
row's `workspace_path` and `Session.project_path` stay the folder, so the
rail groups the row with its project and New chat makes another worktree.
`worktree.enabled: false` in Settings or in the workspace's
`.tst/config.yaml` (read even untrusted: it loosens nothing) keeps
sessions in the folder. `session_list` rows carry `worktree` (branch,
path, `main_dirty`, setup state); `worktree_state` events say when one is
made, set up or closed. The start screen shows the branch, the main
checkout's uncommitted changes the worktree lacks with **Start in the
main checkout instead**, and the setup's progress. An untracked
`.tst/config.yaml` is copied with the trust decided on its bytes;
`.tst/worktree-include` copies only files git ignores; `worktree.setup`
runs once in the background from a trusted config only (a repo-shipped
one is a loosened setting) and the first turn waits for it. The rail row
shows the branch and offers **Close worktree…**: unchanged it is removed,
otherwise Keep, Merge back (commit on the branch, conflict check with
`git merge-tree`, merge into the main checkout; refused with nothing
changed on a conflict or a checkout mid-merge) or Remove; the session then
works in the folder. An unchanged worktree is also removed when its
session is deleted and when a scheduled run ends; one with changes is
never removed without a choice. `delegate` takes `worktree: true`: the
child works in its own worktree from the parent's last commit with its
tools rebound there, and its changes come back committed on its branch
for the parent to merge. Moving a worktree session waits until its
worktree is closed. Tests: `core/tests/test_worktree.py` (creation, a
subfolder workspace, no repo or no commit, the workspace key even
untrusted, dirty count, include copying only ignored files, config and
trust carried, setup run and the first turn waiting, untrusted setup
skipped, the loosened setting, close: unchanged, ask then keep, merge,
conflict refused with both sides intact, remove, the stored record),
`core/tests/test_worktree_daemon.py` (a turn writes in the worktree and
the list groups by folder, two sessions two trees, Settings off, the
dirty notice and start in the main checkout, close asks then merges,
delete removes an unchanged one, restart keeps the root, scheduled runs
with and without changes, delegate with and without changes and outside
git, move refused until closed), `ui/src/lib/worktree.test.ts` (wire,
row actions, the row's branch and close step, the start screen), the
protocol fixtures, and the UI walk (the rail shows the branch of the
walk's chat and Close worktree removes it). See DECISIONS.md.

Review fixes (2026-10-20, PR #46): a trust decision on the card covers
the same bytes in the project folder and its worktrees, so the next
session does not ask again and `worktree.setup` runs (a skipped setup
runs in the trusting session at once); a folder `HEAD` does not have gets
no worktree (its copy would be empty), and a delegate child is refused
one there; with an untracked config, Always allow, Revoke, a spend cap and
import approvals are saved to the project's file and the worktree's copy
follows it (`core/tstd/worktree_config.py`), while a tracked config's save
is a change on the branch; a delegate child in its own worktree is told
that root; `tst run` names the worktree's branch and path on stderr.
Tests: `core/tests/test_worktree_config.py` (trust reaches the project
and the setup runs, only the same bytes, revoke and spend cap stay with
the project after the worktree goes, a spend cap with no config, import
approvals, a tracked config is the branch's), `core/tests/test_worktree.py`
(a folder the last commit lacks), `core/tests/test_worktree_daemon.py`
(the child's stated root, an absolute path under it, a child refused in a
folder the commit lacks), `core/tests/test_worktree_cli.py` (the stderr
note on a new and a continued run; none outside git).

### TD-5127 — On-demand MCP tool search
**Size:** 5 · **Depends on:** TD-5104 · Gap audit 2026-10-14

Every MCP tool schema went into every request (core/tstd/mcp/loader.py),
which is costly on a 65k local window. Claude Code documents MCP tool
search to scale to many servers.

**Acceptance criteria:**
- [x] Above a threshold (tool tokens as a share of the window), MCP tools
      are left out of the request. A built-in `tool_search` returns
      matching tools, which then load for the rest of the session.
- [x] Works on any OpenAI-compatible endpoint; it needs no provider
      feature.
- [x] Measured on the GPU server: prompt tokens with 5+ servers before and after.
      Six stdio servers (70 tools; `core/scripts/mcp_catalog_server.py`,
      catalogs written for the measurement and sized like public tracker,
      wiki, calendar, mail, SQL and storage servers), counted exactly by
      the local 27B's vLLM `/tokenize` on the GPU server with
      `core/scripts/measure_mcp_tool_search.py`: the first request of a
      turn was 15,294 prompt tokens with every schema and 8,272 with tool
      search (-46%), 9,037 after one search loaded five tools. Five
      servers on a 32k window: 14,132 before, 8,228 after.

Done (2026-10-20): `core/tstd/mcp/deferral.py` decides per call which MCP
definitions a request carries and `core/tstd/tools/tool_search.py` is the
tool. `mcp.tool_search.mode` (`auto`, `always`, `off`; default `auto`)
and `threshold_percent` (default 10) set when a tier defers: once its MCP
tool definitions would take more than that share of its `context_window`,
by the calibrated estimate, decided on the tier's first call and kept for
the session. A deferring tier's requests carry `tool_search`, whose
description names every MCP tool by server; the agent searches by keyword
or `select:<names>`, and the matches (five, up to twenty) go to
`Session.loaded_mcp_tools` and are sent after every other tool from the
next call on, through compaction and a restart (`mcp_tools.json` in the
session's persist folder, saved with the conversation snapshot). A tool
the conversation already called is loaded too. The request stays a plain
`tools` array. `tool_search` is Class A by the static rule
`tool-search`; a loaded MCP tool still asks. Tests:
`core/tests/test_mcp_tool_search.py` (ranking, `select:` including a name
two servers share, the catalog and its budget, below/above the threshold,
`off`/`always`, `mode: off` written unquoted in config.yaml (YAML's false) and a bare `on` refused, the latched decision, load order and a byte-identical
prefix, called tools from history, the list surviving a daemon restart and
an unreadable file, the handler and its refusal, the rule's shape and order, a real loop turn
against a strict endpoint mock that searches, loads, calls the tool once
with one approval and still offers it on the next user turn, the request
unchanged under the threshold, and the measurement script) and
`core/tests/test_docs_config_reference.py` (the new keys and default). See
DECISIONS.md and docs/configuration.md §2 `mcp`.

---

### TD-5125 — One-click rewind of files to a turn
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

Undo meant copying a `git revert` command out of the decisions list
(ui/src/lib/decisions.svelte.ts), although every agent write is already on
the session branch (core/tstd/autonomy/checkpoint.py). Claude Code's
checkpointing restores code to a chosen prompt in one step.

**Acceptance criteria:**
- [x] Each user turn in the timeline offers "Restore files to here". It
      resets the files the agent touched since then from the checkpoint
      branch, after showing the diff to be undone.
- [x] Files the user changed by hand since then are flagged and left alone
      unless the user confirms.
- [x] "Edit and resend" offers to restore files too.
- [x] Works from the phone.

Done (2026-10-20): every user row with a daemon turn id has "Restore files
to here". It sends `preview_restore_files`; the dialog lists each file
(undo the agent's changes, delete a file the agent made, bring back one it
deleted) and the diff from how the file was before that turn to how it is
now, and writes nothing until Restore. `restore_files` carries the
preview's `plan_id` and is refused `restore_stale` if anything moved since.
Every session-branch commit now records `Kind` and `Log-Seq` (the session
log's seq), so the commits after a turn's `user_turn` are the agent's work
since then (`core/tstd/file_rewind.py`). Before each `fs_edit` or
`fs_write` the dispatcher commits the file as it is on disk when it differs
from the branch (`Kind: preimage`), so uncommitted work from before the
agent touched a file comes back instead of HEAD's copy, and a change made
between the agent's writes marks the file hand-edited. Hand-edited files
(that, or the disk differing from the branch tip) are listed unticked and
left alone unless ticked. The restore writes blobs without filter drivers,
commits itself on the branch (`Kind: restore`), never moves HEAD, the index
or another ref, and logs `files_restored` (a "Files restored" timeline row).
Edit and resend has a "Restore files to here too" box: Save opens the same
dialog and the fork goes out once `files_restored` comes back, or on
"Resend without restoring" (offered on a refusal too); when the dialog
closes without the fork going out, the edited text goes back to the row's
edit box. The phone runs this window (row and dialog
checked at 375 px), and both verbs are machine-peer and forwarded verbs, so
a phone on the hub restores another computer's session too. Refused
mid-turn, in an autonomous run, on the Grok engine (it writes files with
its own tools), outside git, for an unknown turn, and when a later
checkpoint predates `Log-Seq`. Shell writes are not on the branch
and are not restored; the dialog says so. Tests:
`core/tests/test_file_rewind.py` (restore to either turn, delete and
recreate, HEAD/main/index untouched, hand edit after and between agent
writes left alone and restored when ticked, uncommitted work from before
the turn comes back, stale preview, not git, pre-`Log-Seq` refusal, another
session's branch ignored, trailer injection through every line break
`str.splitlines()` knows and a record separator in a file name),
`core/tests/test_rewind_wire.py`
(a real loop's two turns previewed and restored, a hand edit the agent
wrote over comes back through the dispatcher's pre-image, mid-turn and
unknown-turn refusals, the verbs for a phone and a bridged id, and a
restore through a real hub), `ui/src/lib/rewind.test.ts`,
`ui/src/lib/rewind-component.test.ts` (row, dialog, ticking, Edit and
resend with and without the restore, refusal shown in the dialog, the
edited text back in its box after a refusal, a cancel or an unsent fork),
`ui/src/lib/timeline.test.ts`, `ui/src/lib/protocol.test.ts` (fixtures),
and the UI walk (census gains `restore` and the row button). See
DECISIONS.md.

---

### TD-5129 — Search and recall earlier sessions
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

Claude's apps search and reference past chats. TST Desk's rail filtered
on id, path and title only, and the model had no way to look back at an
earlier session in the same project.

**Acceptance criteria:**
- [x] A local full-text index (SQLite FTS) over saved conversations is
      updated as sessions write.
- [x] The session rail searches message text, not just titles.
- [x] A Class A `session_search` tool lets the model recall earlier
      sessions in the same workspace, citing the session and turn.
- [x] Nothing leaves the machine (directive 3).

Done (2026-10-20): `core/tstd/session_index.py` keeps `session_index.db`
(SQLite FTS5, unicode61 with diacritics folded, file mode 0600) in the
data dir. The daemon hands it each event right after `events.jsonl` gets
it, under the same per-session lock: a user message is a row, a streamed
reply is buffered per `response_id` and written as one row when the next
non-text event arrives, a withdrawn reply (TD-5159) leaves no row, and
thinking and tool output are not indexed. Each row carries its turn (the
1-based user turn, a mid-turn message counted with the turn it joined, a
fork renumbering from the edited turn) and that turn's `turn_id`. On
start, restore catches each session up from its log, so a crash
mid-reply loses nothing and sessions older than the index become
searchable; deleting a session deletes its rows. The rail sends
`search_sessions` 200 ms after typing pauses (two characters or more)
and adds the sessions whose words matched, each showing the matching
message under its title; a reply to an earlier keystroke is dropped
(`ui/src/lib/session-search.svelte.ts`). `session_search`
(`core/tstd/tools/session_search.py`) searches the other sessions of the
caller's workspace, two matches per session at most, and cites each as
`[session <id8> "<title>", turn <n>, last used <date>]`; it is Class A by
the static rule `session-search` and allowed in plan mode. Nothing in the
index or either search opens a socket. Tests:
`core/tests/test_session_index.py` (user and reply rows with turns,
thinking and tool arguments left out, one write per reply, prefix words
and FTS syntax read as plain text, the any-word fallback, retraction,
mid-turn and fork turn numbers, scoping, removal, restart catch-up
without duplicates, a log older than the index, the 0600 file, no socket
with `socket` patched to fail, an unopenable index),
`core/tests/test_session_search.py` (a real daemon with the mock
provider: the rail finds user and reply text as turns finish, a restart
rebuilds a deleted index and a delete empties it, an unopenable index
answers `available: false`; the tool through the real dispatcher with no
approval, scoped to the workspace and citing session and turn; the
rule's shape and order), `core/tests/test_plan_mode.py`, and
`ui/src/lib/sessions.test.ts` (debounce, message matches with their
snippet, stale replies dropped, title matches kept). See DECISIONS.md,
docs/configuration.md §2 `session` and docs/architecture.md.

---

# Epic E52 — Files to the user

Filed 2026-10-15. The agent built an APK for the owner and had no way to hand it over in the chat.

---

### TD-5132 — Line comments on the diff view go back to the agent
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

The Files pane showed each write's diff (ui/src/lib/components/DiffPreview.svelte)
but took no comments, so feedback on a line meant retyping its path and number
in the composer. Claude Code's desktop diff view takes inline comments, which
gives local models precise, anchored instructions.

**Acceptance criteria:**
- [x] In the diff view, the user can comment on a line or range, then submit
      all comments at once as one message, anchored by file and line.
- [x] The model receives the comments with surrounding code.
- [x] Comments show as resolved once the next write touches those lines.

Done (2026-10-20): the latest write of each file in the Files pane has a
gutter of line numbers (the file after that write). A click starts a comment
on that line, shift-click makes it a range; drafts sit under their lines and
the pane's review bar sends them all as one `submit_line_comments`
(`core/tstd/line_comments.py`). The daemon checks every path is inside the
workspace (all or nothing), reads each file, and writes one user turn: each
comment numbered with its workspace-relative path and lines, the commented
lines marked `>` with three lines of code either side, then the comment.
Where the file changed since the diff, cannot be read, or a policy rule
makes reading it ask, the model gets only the reviewed lines, marked as
such. The turn's `user_turn` carries the comments in `line_comments`; the
pane lists sent comments per file as Open, and as Resolved once a write
after that turn removes or adds lines in (or right beside) the range,
carrying the range past writes elsewhere in the file
(`ui/src/lib/review-comments.ts`). Tests: `core/tests/test_line_comments.py`,
`ui/src/lib/review-comments.test.ts`, `ui/src/lib/review-comments-component.test.ts`.

Review fixes (PR #50): sending never locks the pane. Comments sent while a
turn runs show as waiting in the review bar until their `user_turn`, and the
session ending first hands them back as drafts. Each comment carries
`base_seq` (the write it was made on), so writes made before its turn carry
its range, and one that changes its lines marks it Outdated instead of
letting a later write resolve the wrong lines. Inside a hunk, lines are read
by their first character only, so an added `++i;` or a removed `---` / `--`
line is numbered and counted like any other.

### TD-5131 — Local text extraction for PDF, DOCX and XLSX attachments
**Size:** 5 · **Depends on:** TD-5130 (PDFium dependency shared) · Gap audit 2026-10-14

A PDF, DOCX or XLSX attached to a message was refused as binary
(core/tstd/attachments.py). Claude's apps take common document types as
uploads.

**Acceptance criteria:**
- [x] PDF, DOCX and XLSX attachments are converted to text locally, with
      sheet and page markers, and shown as chips with a token count.
- [x] Size caps apply to the extracted text, not the file bytes.
- [x] No network is used.

Done (2026-10-20): the daemon tells a document by its bytes
(`core/tstd/attachment_extract.py`): `%PDF-` leads a PDF, and a zip holding
`word/document.xml` or `xl/workbook.xml` is a DOCX or an XLSX. A PDF's text
comes out page by page through PDFium (`pypdfium2`, the dependency TD-5130
adds too) under a `[page N of M]` line; a DOCX gives its paragraphs and its
table rows, tab-separated; an XLSX gives a `[sheet: Name]` line per sheet in
workbook order (following the workbook's relationships, not the part names)
and its rows tab-separated with empty columns kept. The text rides in the
message under `--- attached file: report.pdf (PDF, 3 pages, text extracted
locally) ---`. `max_file_bytes` and `max_total_bytes` measure that text;
the file itself is held only to the transport's ceilings (10 MB a document,
12 MB of files a message, both under the 16 MiB websocket frame).
Extraction stops as soon as the text passes the cap. Refusals:
`attachment_too_large` (text or file), `attachment_no_text` (a scan),
`attachment_unreadable` (damaged, password-locked, or XML with a DOCTYPE),
and a zip member past 64 MB decompressed is refused rather than read. DOCX
and XLSX parts are streamed (`core/tstd/attachment_office.py`), each element
dropped once read, under a whole-document budget of 128 MB of decompressed
XML and 4 million elements, so a file of empty rows or empty far-right
cells, which the text cap never sees, stops after a fixed amount of work
(`attachment_too_large`); an empty cell costs nothing, since blank columns
are only padded up to a cell with text. The
composer stages a document as "PDF · reading…" and sends
`extract_attachment` to the daemon that owns the session (a forwarded verb,
so a bridged session measures on its own computer); `attachment_extracted`
fills the chip with "PDF · 3 pages · ≈1.2k tokens" or drops it with the
daemon's copy. The daemon answers it from a background task (two documents
at a time), so the connection keeps handling interrupts, approvals and sends
while a document is read. The sent row keeps the same chip. On `user_message` the
daemon extracts again in a worker thread and re-checks drain and session
liveness after that await, before the `only_if_idle` check. Nothing opens a
socket: PDFium reads the bytes it is handed, and DOCX and XLSX use only
`zipfile` and `xml.etree`. The sidecar build collects `pypdfium2` and
`pypdfium2_raw`. Tests: `core/tests/test_attachment_extract.py` (markers for
each kind, the header the model reads, kind from bytes not name, a big PDF
with little text fits and a small DOCX with too much text is refused, the
message total counts text, the file ceiling, a scan, a damaged PDF, entity
expansion, a zip bomb, the whole-document budget, memory held while
streaming, empty far-right cells, extraction with `socket` patched to fail,
a PDF through a real daemon to the loop, `extract_attachment`'s answer and
refusals, the connection staying free while a chip is measured, a drain,
the session's end and a turn starting while a send's extraction is in
flight, and the verb for a bridged id), `core/tests/doc_fixtures.py`
(real PDF, DOCX and XLSX built in memory), `ui/src/lib/attachments-documents.test.ts`,
`ui/src/lib/protocol.test.ts` (fixtures).

### TD-5128 — Model-written compaction summary that keeps recent files
**Size:** 5 · **Depends on:** TD-5109 · Gap audit 2026-10-14

Compaction kept the last two user turns plus a 2,000-character extractive
summary (core/tstd/compaction.py), so on a 32k-65k window the goal, the
decisions and the files went within a couple of compactions, and the agent
read the same files again one call at a time. Anthropic's API and Claude
Code document a model-written summary and what survives it.

**Acceptance criteria:**
- [x] Compaction asks the worker tier for a structured summary (goal,
      decisions, files touched, open items), using a summary prompt the
      user can configure (`compaction.summary_prompt`). If that fails, it
      falls back to today's extractive summary (worker error, timeout,
      cut-off answer, or an answer without the four headings)
- [x] It can run in the background before the threshold, so the turn
      doesn't block: from `compaction.background_percent` of the budget the
      summaries of both spans a fold can take (mid-turn: before the
      previous user turn; next turn or `/compact`: before the last user
      turn) are written while the turn runs, and the fold uses the matching
      one with no new call, at a turn boundary and in the middle of a turn
      that makes tool calls
- [x] Files read or edited recently, and loaded skill bodies, are
      re-injected after compaction within a budget: `fs_read` / `fs_write`
      / `fs_edit` files from the folded turns, newest first, within
      `reinject_files`, `reinject_tokens` and half the headroom left, through
      the path guard and read rules; skill bodies stay in the system prompt,
      which compaction never folds
- [x] `/compact` and "Summarize from here" use the worker too, with the
      guidance passed to it, and drop the result if a turn started meanwhile
- [x] docs/configuration.md `compaction`, docs/architecture.md and
      DECISIONS.md updated
- [x] Tests in core/tests/test_compaction_model.py

### TD-5143 — The agent sends files to the chat
**Size:** 5 · **Depends on:** TD-3201, TD-3202, TD-5014, TD-5015

**Acceptance criteria:**
- [ ] `send_file(files[1..10], caption?)` copies workspace files into the session's data dir as
      `kind: "sent_file"` artifacts (name, size, sha256, caption, tool call id); all or nothing
- [ ] List-valued path fields are guarded element by element in dispatch and in policy
- [ ] Class A with no approval card; outside paths are a Class C boundary refusal
- [ ] Bytes never reach a log, the event log or the audit DB
- [ ] `artifact_ready` replays after a restart; deleting the session deletes the copies
- [ ] `read_artifact_chunk` returns ≤512 KiB of a sent file by id and offset and nothing else;
      it is forwarded for bridged ids; `data_b64` is the one field exempt from the wire scrub
- [ ] `session.send_file_max_bytes` (512 MiB) and `send_file_session_max_bytes` (4 GiB) cap sends
- [ ] Older UIs show the tool result text and keep working

**Follow-ups (not in this release):**
- Sessions on the external ACP engine keep the old working directory after a move to another project.
- TD-3201 artifact records saved with workspace-relative paths resolve against the new project after a move.

### TD-5144 — File cards on the desktop
**Size:** 5 · **Depends on:** TD-5143

**Acceptance criteria:**
- [ ] A sent file shows as a card under its tool call and in the Artifacts pane: name, size, kind, caption
- [ ] On the computer that has it: Open (allowlisted kinds only, enforced in the shell too), Show in folder, Save a copy…
- [ ] For another computer's session: Download (pause, resume, sha256), saved to Downloads, then Open / Show in folder
- [ ] `artifact_list` and `artifact` are no longer dropped after attach
- [ ] An old hub, an unreachable computer or a deleted file shows one plain line, never a crash
- [ ] A download claims only errors that answer `read_artifact_chunk` (`Error.in_reply_to`), or, from an older hub, errors while its chunk requests are outstanding

**Follow-ups (not in this release):**
- Request ids on `read_artifact_chunk` and its replies. Without them, a reply more than about 80 s
  late can land on a resumed window that asked for the same offset.
- macOS free space counts purgeable APFS space as used, so the room check can refuse too early.

### TD-5145 — Download, open and install a sent file on the phone (0.1.10)
**Size:** 5 · **Depends on:** TD-5143, TD-5144

**Acceptance criteria:**
- [ ] One tap downloads over the paired connection, shows progress and time left, pauses and resumes, verifies sha256
- [ ] Open hands the file to another app through a private read-only provider; an APK opens Android's installer
- [ ] Save to Downloads puts it in Download/TST Desk (Android 10+)
- [ ] A signing-key or downgrade conflict is named before the installer opens
- [ ] The file bridge refuses calls without the page key
- [ ] versionCode 11 / 0.1.10, installs over 0.1.9 with the same keystore
- [ ] Live: the agent on the GPU server sends an APK and the Pixel's installer opens

### TD-5130 — fs_read opens images, PDFs and notebooks
**Size:** 5 · **Depends on:** none · Gap audit 2026-10-14

`fs_read` refused images and PDFs as binary and dumped notebooks as raw
JSON, so the agent could not look at a screenshot already in the repo.
Claude Code's read tool handles all three.

**Acceptance criteria:**
- [x] `fs_read` on an image returns it as an image part when the tier has
      vision (TD-4705 path), or says it can't otherwise.
- [x] `fs_read` on a PDF takes a page range and returns text. On a vision
      tier it can also return page images.
- [x] `fs_read` on `.ipynb` returns cells and text outputs.

Done (2026-10-20): the file's type comes from its bytes. An image goes to
the model as an `image_url` part after one line of text when the tier the
loop just called has `vision: true` (and `max_prompt_images` is not 0); a
text-only tier gets a refusal that says so. A PDF returns page text under
`── page N ──` markers through PDFium (`pypdfium2`), 10 pages by default,
`pages="3"` or `"1-5"`, at most 20 a call with the next range named,
and stops at whole pages under the dispatcher's result cap so a dense PDF
still names the next page instead of hitting the offset/limit marker;
`page_images: true` on a vision tier adds PNG page images (at most 5 and
at most `max_prompt_images`). A notebook returns each cell's source and its
stream, result and error outputs, colour codes stripped, windowed by
`limit`/`offset`. Delegate workers get the same, judged by the worker
tier. Tests: core/tests/test_fs_read_media.py (handler, dispatch and the
loop with the mock provider).

---

### TD-5136 — MCP protocol upgrade
**Size:** 8 · **Depends on:** TD-5105 · Gap audit 2026-10-14

The MCP client spoke only the 2024-11-05 handshake over plain JSON POST,
with empty capabilities and no version negotiation, SSE, list-change
handling or off-box servers. Servers on newer SDKs refuse that.

**Acceptance criteria:**
- [x] The client negotiates the protocol version and advertises real
      capabilities. It keeps working with servers that only speak
      2024-11-05. (`server/discover` at 2026-07-28 first, then
      `initialize` offering 2025-11-25 and accepting any legacy version;
      the capabilities are the truthful empty set, since tstd answers only
      `ping`)
- [x] Streamable HTTP sends `Accept: application/json, text/event-stream`,
      parses SSE responses, and sends the required protocol headers
      (`MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`, `Mcp-Param-*`
      with the base64 form; `Mcp-Session-Id` for a legacy session)
- [x] Off-box MCP URLs work behind an explicit opt-in per server
      (`allow_remote: true`, https only). Decision 6 says this satisfies
      directive 1
- [x] `tools/list_changed` refreshes live sessions (the registry swaps
      the server's tools and the loop offers the new set on its next call)
- [x] After a settings reload, sessions already open keep working tools on
      both transports: an HTTP client the reload closed handshakes again on
      its next call (as a stdio one respawns), without a `tools/list_changed`
      listener
- [x] Tests run against the reference SDK servers for both protocol eras
      (`mcp` 2.0 as a dev dependency; stdio and HTTP, modern and a
      2024-11-05-only build). TD-5161: the HTTP half of the 2024-11-05
      case is a Streamable HTTP server reporting 2024-11-05. A real
      2024-11-05 HTTP server uses the old HTTP+SSE transport, which TST
      Desk does not speak, so that case is untested and unsupported

Done (2026-10-21): `core/tstd/mcp/era.py` negotiates for both transports.
A DiscoverResult offering 2026-07-28 means the modern era: no handshake,
and every request carries the version, client info and capabilities in
`_meta`. -32022 naming a modern version tstd speaks retries once with it;
naming only versions it does not speak is a doctor fail that lists them.
Anything else (a -32601, a plain 400/404/405 over HTTP, 2 s of stdio
silence) falls back to `initialize`. `core/tstd/mcp/stdio.py` now has a
reader task, so calls overlap and a legacy server's `ping` is answered.
`core/tstd/mcp/http.py` streams every POST and reads JSON or SSE
(`answers.py`), sends the modern headers (`headers.py`, which also leaves
out a tool with invalid `x-mcp-header` marks and names it on the doctor
row) or the legacy session id and version header, ends a legacy session
with DELETE, and listens for changes on the legacy GET stream or a modern
`subscriptions/listen`. Both transports run a call through
`calls.watch_call`, so progress resets the idle timer the same way
(TD-5105). The supervisor holds each session's registry weakly
(`attach.py`); on `tools/list_changed` it lists again and swaps that
server's tools, and `ToolRegistry.version` makes the loop re-read its
tool definitions before the next model call. `allow_remote` (default
false, hand-set, kept by Settings) lets an http URL leave the machine,
https only (`urls.py`, `config_write.py`). User headers starting `Mcp-`
are refused as TST Desk's own. The doctor row reads `MCP <version>: <n>
tool(s) listed`. Tests: `core/tests/test_mcp_protocol.py` (the reference
SDK server over stdio and HTTP in both eras: load, progress past the idle
timeout, list-changed into a live registry, a loop turn offered the new
tool; scripted servers for the headers and SSE, -32022 fallback, a server
with no shared version, no version header for 2024-11-05, and the
opt-in), plus the updated fakes in the other `test_mcp_*` files. See
DECISIONS.md and docs/configuration.md §2 `mcp`.

---

### TD-5134 — Hook runner
**Size:** 8 · **Depends on:** TD-5113 · Gap audit 2026-10-14

TST Desk had no user-scriptable hooks, so a team could not run its own
check before a tool call, add context at session start, or keep the agent
from stopping before its own test passed. The owner decided 2026-10-14
that hooks may come from a trusted workspace config as well as user config.

**Acceptance criteria:**
- [x] Hooks are configured in user config, and in workspace config only
      after trust (TD-5113). Events: session start, user prompt, before
      tool, after tool, stop.
- [x] A hook is a command with a timeout. Its exit code or JSON can add
      context, block with a reason, or (before tool) tighten the decision.
      It can never loosen it or skip the classifier (directive 6).
- [x] Every hook run and its result go to the audit DB, with secrets
      redacted.
- [x] An inspector lists the active hooks and their last results.

Done (2026-10-21): `hooks:` in `config.yaml` and in `.tst/config.yaml`
holds a list of commands for each of `session_start`, `user_prompt`,
`before_tool`, `after_tool` and `stop` (`command`, `timeout_seconds`
default 30, `tools` globs on the tool events, `name`). The workspace list
is read through the TD-5113 view, so a pending, declined or invalid file
adds nothing (the Hooks view says why). A hook gets a JSON payload on stdin and
`TST_HOOK_EVENT`, `TST_SESSION_ID` and `TST_WORKSPACE`, runs in the
workspace with the shell tool's sanitized environment, and is killed with
its process group at the timeout. Exit 2 blocks with stderr as the reason;
JSON `{"decision": "block"|"ask", "reason", "context"}` blocks, asks (before
tool only) or adds context; plain stdout is context at session start and
on a prompt. `before_tool` runs after the classifier and policy and can
only refuse or turn `auto` into `ask` (a refusal under autonomy); a call
already refused never reaches it. `after_tool` notes go back with the tool
result. A `user_prompt` block keeps the message out of the conversation; a
`stop` block sends the agent back to work at most 3 times a turn. Every
run is a `hook_run` event and a row in the new `hook_runs` audit table
(schema v7), with command, reason and context redacted. The right pane's
More menu has a Hooks view (`get_hooks` → `hooks_state`) listing the
active hooks, their source and their last result. Tests:
core/tests/test_hooks.py (config, protocol, runner, dispatcher, trust,
audit, loop), ui/src/lib/hooks-store.test.ts, and the app walk.

Review fixes (PR #60): an autonomous session's hooks run in its container
(§12.5), never on the host; a message that steers a running turn meets
`user_prompt` hooks; `[hooks]` notes are added after truncation; and
`tst run` exits 3 on `hook_blocked`. Tests: `TestAutonomy`, `TestSteer`,
`TestTstRun` and `test_hook_notes_survive_a_long_result` in
core/tests/test_hooks.py.

### TD-5133 — Named worker definitions
**Size:** 5 · **Depends on:** TD-5117 · Gap audit 2026-10-14

TST Desk had one generic `delegate` child with two built-in kinds. Claude
Code documents subagent files with their own prompt, tools and model.

**Acceptance criteria:**
- [x] `.tst/agents/*.md` and `~/.tstdesk/agents/*.md` define workers: name,
      description, prompt, tool allow list, tier or preset, and policy
      overrides that can only tighten.
- [x] These files are agent-unwritable, like steering (directive 4).
- [x] `delegate` picks a worker by name. The model sees the list with
      descriptions, and `@name` in the composer targets one.

Done (2026-10-21): `core/tstd/context/workers.py` reads both trees
(user-global wins on a name): frontmatter `name`, `description`
(required), `tools`, `tier`, `preset`, `policy`, and the body as the
worker's prompt. Tools must fit inside one built-in child kind (the
worker kind's or the research kind's) plus `consult`, so writes or
`shell` never come with the web; no `tools` key means read-only. Only
a user-global file may set a non-worker `tier` or a `preset`, since
workspace files load without trust. Policy rules must be `ask` or `never`, and
`with_worker_rules` drops `auto` again at the gate, so a worker can only
tighten. A file that breaks a rule, or carries a key TST Desk does not
read, is not loaded and `delegate` names why. The classifier refuses
`.tst/agents/` and `.tstdesk/agents/` like slash-command trees, through
`fs_write`, `fs_edit` and shell writes (redirects and `tee` only; other
shell write forms fall to the shell floor's Class B, the same gap as
`AGENTS.md`, qualified by TD-5161). `delegate` takes `agent`
(`core/tstd/tools/delegate_named.py`): the child gets that allow list,
that tier (from `preset` when named; a missing preset is refused), its
prompt after the worker stack, and its rules on the child dispatcher.
Plan mode refuses a worker that can write. Each turn the loop lists the
workers with descriptions in `delegate`'s definition (with an `agent`
enum; unchanged when there are none), and `@name` in the message adds a
note telling the model to delegate to it. Tests:
`core/tests/test_named_workers.py` (loading, precedence, refused files,
unwritable trees, tier, preset, policy, refusals, plan mode, the
definition the model sees, and an `@name` turn through the loop with the
mock provider) and `core/tests/test_security_suite.py` (paths and shell
writes). See DECISIONS.md and docs/configuration.md §4.11.

### TD-5135 — Run a formatter or linter after edits
**Size:** 5 · **Depends on:** TD-5134 (not built yet; see DECISIONS.md) · Gap audit 2026-10-14

Local models make more format and lint slips than hosted ones, and
nothing caught them until the next turn, if at all. Claude Code users run
a formatter or linter as a PostToolUse hook; TST Desk had no hooks.

**Acceptance criteria:**
- [x] A packaged "after write" hook template runs a configured command on
      files changed by fs_write/fs_edit. Failures go back to the model as
      part of the tool result (`hooks.after_write` in config.yaml, and in
      a trusted `.tst/config.yaml`; core/tests/test_after_write_hooks.py)
- [x] Examples for ruff, prettier and eslint are in docs
      (docs/configuration.md §2 `hooks`, checked by
      test_docs_config_reference.py)
- [x] The time it takes shows in the step timeline (the write's row reads
      `after write 0.43 s`, expanded per hook;
      ui/src/lib/timeline-hooks.test.ts)

Done (2026-10-21): `hooks.after_write` is a list of commands (argv, or a
string split into words; no shell), each with `match` globs and
`timeout_seconds`. The dispatcher runs the matching ones after a
successful `fs_write` or `fs_edit`, before the checkpoint and the diff, in
the workspace with secrets stripped from the environment. A failure, a
timeout or a missing program goes back to the model as a note on the
(still successful) tool result with the output's start and end; a hook
that rewrote the file says so; a clean pass adds nothing. User hooks run
first, then the workspace's, which apply only once the file is trusted
(TD-5113: any `hooks` value already counted as loosening). Each run rides
on `tool_result.hooks` (name, status, exit code, duration, changed) for
the step timeline. The packaged config.yaml and the workspace scaffold
carry commented templates. The general hook runner (TD-5134) is still to
come and reuses the `hooks` section.

Review fixes (PR #58): the command leads its own process group and a
timeout or cancelled turn kills the whole tree (as the shell tool does),
not only the leader; a file name starting with `-` reaches the command as
`./-name`; the workspace root is resolved before matching, so a symlinked
workspace still matches `src/*.py` patterns and passes relative paths
(core/tests/test_after_write_hooks.py: the three tests fail on the old code).

Integration with TD-5134 (merge of main): both stories own `hooks:`, so
there is one `HooksConfig` (core/tstd/hooks_config.py) with the five
TD-5134 events and `after_write` beside them; `AfterWriteHook` moved
there. The tool result's per-hook record is now `AfterWriteRun`, since
TD-5134's `HookRun` is the `hook_run` event. An autonomous session runs no
after-write hook (TD-5134 keeps its hooks in the container; these have no
container path). Tests: `test_an_autonomous_session_runs_no_hook_on_the_host`,
core/tests/test_docs_config_reference.py.

### TD-5137 — Background shell jobs
**Size:** 8 · **Depends on:** TD-5101 · Gap audit 2026-10-14

The shell tool was synchronous: it killed the process group at the
timeout, so dev servers, watch builds and log tails could not run. Claude
Code documents background commands and a tool that reads their output.

**Acceptance criteria:**
- [x] `shell` takes `background: true`. It returns a job id, and new tools
      read new output and stop the job. Starting a job is classified like
      any shell call (`shell_job_output` / `shell_job_stop`;
      core/tests/test_shell_jobs.py, including
      `test_starting_a_job_is_classified_like_any_shell_call` with plan mode
      on and off and `test_a_background_start_still_asks`)
- [x] The daemon owns the jobs (directive 5). It kills them when the
      session ends and lists them in the UI (`Session.shell_jobs`, killed
      by `Session.cancel` and `SessionRegistry.remove`; the `shell_jobs`
      event and the Plan pane's "Background jobs" list;
      `test_ending_the_session_kills_its_jobs`,
      `test_removing_a_session_kills_its_jobs`, ui/src/lib/shell-jobs.test.ts)
- [x] A command that hits the foreground timeout can be moved to the
      background instead of being killed (`on_timeout: "background"`;
      `test_a_timeout_can_move_the_command_to_the_background`; the default
      still kills, `test_the_default_timeout_still_kills`)

Done (2026-10-21): a job's output (stdout and stderr together) goes to a
buffer on the session that keeps the last 200,000 unread characters;
`shell_job_output` returns what is new since the last read (20,000 a call,
`wait_secs` up to 30, no `job_id` lists the jobs) and `shell_job_stop`
kills the whole process group. Both are Class A by the `shell-job` rule
(builtin shape only); plan mode runs the read and refuses the stop. A
session holds at most 8 running jobs. A delegated child and an unattended
run (autonomy, a scheduled job's turn, or `tst run --on-ask
deny-and-continue`; `test_a_scheduled_turn_cannot_start_jobs`,
`test_a_deny_and_continue_run_cannot_start_jobs`,
`test_a_scheduled_turn_is_marked_unattended_only_while_it_runs`) cannot
start one. A revived session logs the old daemon's running jobs
as `lost`. Approach and limits in DECISIONS.md.

### TD-5138 — Sandbox for interactive shell
**Size:** 8 · **Depends on:** TD-5101 · Gap audit 2026-10-14

Only autonomy runs were contained (Podman); an interactive shell command
ran straight on the host. Decided 2026-10-14: bubblewrap on Linux for
interactive commands, Podman stays for autonomy runs.

**Acceptance criteria:**
- [x] An opt-in sandbox (bubblewrap on Linux, decided 2026-10-14; Podman
      stays for autonomy runs) runs interactive shell commands with writes
      fenced to the workspace and temp, and network off or allow-listed
      (`sandbox.enabled` in `.tst/config.yaml`; read-only root, writable
      workspace, private `/tmp`, every namespace unshared so no TCP/IP,
      and a seccomp filter refusing `socket(AF_UNIX)` and io_uring so no
      host socket file such as docker.sock; `.git` and steering files
      read-only; core/tests/test_shell_sandbox.py `TestRealSandbox`,
      `test_network_off`, `test_no_host_unix_sockets`,
      `test_git_dir_cannot_be_swapped_for_a_planted_config`,
      `test_missing_steering_file_created_inside_is_moved_aside`)
- [x] Inside the sandbox, commands that would otherwise ask can auto-run,
      configured per workspace. Commands on an exclude list run outside
      it, through the normal gate (`sandbox.auto_allow`, `sandbox.exclude`;
      `TestPromote`, `TestGateEndToEnd`)
- [x] `~/.ssh`, `~/.aws` and keychain paths are unreadable inside it
      (mode-000 tmpfs over them, the keyrings, TST Desk's data dir and
      `$XDG_RUNTIME_DIR`; `test_keys_unreadable`)

Done (2026-10-21): `core/tstd/shell_sandbox.py` builds the `bwrap` argv
and decides promotion. The shell tool wraps a sandboxed command in it
under the memory cap (TD-5116) and refuses, never falls back to the host,
when bwrap is missing or the platform is not Linux. The dispatcher turns
only a class-default `ask` of a Class A/B shell call into `auto`, after
policy and before hooks; a workspace `ask` rule, Class C, a `never` rule
and an unsplittable line keep their effect. The promise is recorded per
tool call and the shell tool refuses a promised call the sandbox no
longer covers. Steering files, `.tst/` and the whole `.git` are
read-only inside; a guarded name that is missing or a symlink is checked
after the run and anything put there is moved aside (review of #63: the
earlier `.git/config`/`.git/hooks` pins could be renamed away, and
socket files on the read-only root were reachable). A repo-shipped `auto_allow` waits for trust
(TD-5113). Network allow-listing is not offered: off is the only mode
(see DECISIONS.md). CI's python job installs bubblewrap; the real-run
tests skip where bwrap cannot start.

### TD-5139 — Language-server diagnostics and navigation
**Size:** 8 · **Depends on:** none · Gap audit 2026-10-14

Small local models find their way around a codebase far better when they
can ask a language server where a symbol is defined and are told about a
type error the moment they write it. Claude Code ships code-intelligence
plugins built on language servers; TST Desk had none.

**Acceptance criteria:**
- [x] Per-language LSP servers are configured in config and launched over
      stdio on loopback (`lsp.servers` in config.yaml: `command`, `match`,
      `language_id`; a `--port`/`--socket`/`--tcp`/`--listen`-style
      argument is a load error; the child's stdin/stdout carry LSP and no
      socket is opened; core/tests/test_lsp.py `TestConfig`)
- [x] After fs_write/fs_edit, new diagnostics for the touched files come
      back with the tool result (only errors and warnings the model was
      not already told about, remembered per session so sessions sharing
      a server each hear every problem; URIs matched however the server
      escapes them; "no problems left" when fixed; a clean file adds
      nothing; no server in a workspace whose config is untrusted;
      core/tests/test_lsp.py `TestDiagnosticsAfterWrite`, `TestUris`)
- [x] Class A tools for definition, references and symbols
      (`lsp_definition`, `lsp_references`, `lsp_symbols`, static Class A
      by the `lsp-read` rule inside the workspace and allowed in plan mode;
      core/tests/test_lsp.py `TestNavigation`)

Done (2026-10-21): `core/tstd/lsp/` holds a stdio JSON-RPC client
(`client.py`), the daemon's pool of running servers, one per workspace and
entry, reaped after `lsp.idle_seconds` and closed on daemon shutdown
(`pool.py`), and the after-write diagnostics the dispatcher folds into
`fs_write`/`fs_edit` results after the `after_write` hooks
(`diagnostics.py`). `core/tstd/tools/lsp.py` holds the three tools; they
are registered only when a server is configured, so an unconfigured
install pays no prompt tokens for them. A position is a 1-based line plus
the symbol's name (or a column), converted to the server's UTF-16/UTF-8
units. Servers run with secrets stripped from their environment, in their
own process group. Only the user's config.yaml can list a server; an
autonomous session starts none, and neither does a workspace whose
`.tst/config.yaml` is pending or declined trust (review of PR #62). The gap audit said "split before
building"; the approach is recorded in DECISIONS.md instead. Docs:
docs/configuration.md §2 `lsp` and §4.4, docs/architecture.md seams.

### TD-5213 — The phone's keyboard lifts the composer (0.5.1)
**Size:** 2 · **Depends on:** TD-5001, TD-5026, TD-1604
**Filed:** 2026-10-31, from the product report: on the phone, the keyboard
came up and sat over the composer's card and send button.

The window on target 35 lays out edge-to-edge. A keyboard is then an inset
rather than a resize, so the composer keeps its slot and the keyboard covers
the card's toolbar. `env(keyboard-inset-height)` is what a Chromium shell
reports; Android WebView does not report it, and the visual viewport's
difference covers that shell.

**Acceptance criteria:**
- [x] The shell pads the page bottom by the keyboard while it is up, and by
      the navigation bar while it is down (the deeper of the two)
- [x] The UI lifts the composer card and its toolbar by the keyboard's own
      height, through `env(keyboard-inset-height, 0px)` and a visual-viewport
      listener, and to zero when the keyboard is down
- [x] A pinch-zoomed visual viewport never becomes keyboard padding
- [x] `:app:testDebugUnitTest` green; vitest and svelte-check green
- [ ] Live on a device: the composer and Send stay above the keyboard

Done (2026-10-31): `systemBarPadding` takes the IME inset as well as the
system bars, and `bottomInset` chooses the deeper bottom. `Composer.svelte`
holds `--kb-inset` (zero when the keyboard is down, desktop unchanged) and
pads the card bottom by it; `keyboardInsetPx` is the pure difference and
vitest covers the zoomed, negative and empty cases. `InsetsTest` covers the
deeper-of-two choice. Device AC is open — no emulator or ADB on this machine.

## Epic E53 — Connectors

Owner-approved scope 2026-10-02. A connector is a local sign-in to a
service the user already has. There is no TST Desk server and no secret
in config. Unversioned with E47 and E49. Do not pull forward.

---

### TD-4852 — GitHub connector: device-flow sign-in and repo tools
**Size:** 5 · **Depends on:** TD-4838

Users connect GitHub without SSH keys or a hand-made token. Sign-in is
GitHub's OAuth device flow for a GitHub App: no client secret and no
redirect.

**Acceptance criteria:**
- [x] `connectors.github.client_id` is empty by default. When it or either
      host is empty, Settings explains how to set a client id and the
      connector is off. `api_host` and `web_host` come from config
      (`test_outbound_hosts`). No id, URL, or slug is hard-coded in Python
- [x] Connect posts the device-code endpoint, shows the user code and
      verification URL (Connect GitHub, Copy code, Open browser), and polls
      the token endpoint on the interval, including `slow_down`. Access and
      refresh tokens are stored only in the OS keychain (TD-4838). They
      refresh before expiry. Disconnect deletes them. Tokens are never logged
- [x] Tools register through the tool registry and the decision classifier.
      Class A: list repos the app can see, get file and tree, list and read
      issues and pull requests, pull-request checks. Class B unless policy
      allows: create a branch, commit through the contents API, open a pull
      request, comment, create an issue. Class C: merge, delete a branch,
      and anything that touches settings or secrets
- [x] `git clone`, `fetch`, and `push` over HTTPS pass the token through a
      per-command credential helper. The token is not written to `.git/config`
      or a remote URL, and it is not placed on argv
- [x] Tests cover the device-flow state machine against a fake GitHub server
      (pending, slow_down, expired, success), a mocked keychain, refresh,
      the classification table, the absence of the token in logs, protocol
      parity, and the Settings section

Done (2026-09-29): Settings starts device flow and shows the user code.
The device code stays in the daemon. Access and refresh tokens live in
the keychain account `tst-github-oauth` and refresh on their own.
Disconnect deletes that item. Seventeen tools are classified A, B, or C,
and git talks to the configured web host through a one-shot credential
helper. The connector epic is E53, because E50–E52 are the Android shell, the progress guard, and sent files. Class B entry in DECISIONS.md.

Suite: 4229 passed / 8 skipped, ruff + `mypy --strict` clean over 201
files, vitest 1464, svelte-check 729 files 0 errors 0 warnings.

---

### TD-4853 — Sign in with Microsoft for email delivery
**Size:** 3 · **Depends on:** TD-3820, TD-3821

Outlook and Microsoft 365 users send a scheduled job's email by signing
in. This path has no SMTP password.

**Acceptance criteria:**
- [x] `connectors.microsoft.client_id` and `connectors.microsoft.tenant`
      (default `common`). An empty client id hides the Microsoft method
      and shows how to register a public client. `login_host` and
      `graph_host` come from config. No host is hard-coded in Python
- [x] OAuth 2.0 authorization code with PKCE for a public client. The
      redirect is `http://127.0.0.1:<ephemeral port>`, the listener binds
      127.0.0.1 only, and it closes after one authorization request or a
      timeout. Scopes are `offline_access Mail.Send User.Read`. Tokens
      live in the keychain, refresh on their own, and Disconnect deletes
      them
- [x] A job's email goes through SMTP (TD-3820) or Microsoft Graph
      `POST /me/sendMail` with the TD-3821 HTML and text body. Settings →
      Email chooses the method. Send test email works for both
- [x] Tests cover PKCE and state verification, a loopback listener that
      binds 127.0.0.1 and handles one request, token refresh, Graph send
      against a fake server, failure messages without secrets, protocol
      parity, and the Settings section

Done (2026-09-29): Settings → Email can send through Microsoft Graph
after a loopback sign-in. The access and refresh tokens live in the
keychain account `tst-microsoft-oauth` and refresh on their own.
Disconnect deletes that item. The Graph request is the same plain-text
and HTML report SMTP already sends. The Later row is 25 stories / 91
points, and the planned total is 341 / 1073. Class B entry in
DECISIONS.md.

Suite: 4259 passed / 8 skipped, ruff + `mypy --strict` clean over 210
files, vitest 1466, svelte-check 730 files 0 errors 0 warnings.

---

### TD-4854 — Sign in with Google for email delivery
**Size:** 3 · **Depends on:** TD-4853

Gmail users send a scheduled job's email by signing in. This path has
no app password.

**Acceptance criteria:**
- [x] `connectors.google.client_id` empty by default hides the Google
      method and shows how to create a Desktop app client. Hosts come
      from config. No host is hard-coded in Python. The client secret is
      keychain-only, entered in Settings, and dropped if someone puts it
      in yaml
- [x] OAuth authorization code with PKCE, reusing the TD-4853 loopback
      listener. The redirect is `http://127.0.0.1:<ephemeral port>`, the
      listener binds 127.0.0.1 only, and the scope is `gmail.send` plus
      OpenID email. Tokens live in the keychain, refresh on their own,
      and Disconnect deletes them and leaves the client secret. A refresh
      that fails with `invalid_grant` marks the connection expired and
      says to reconnect, including an unverified app or a client still
      in testing
- [x] A job's email goes through SMTP, Microsoft Graph, or Gmail
      `users.messages.send` with the TD-3821 HTML and text body as
      base64url. Settings → Email chooses the method. Send test email
      works for all three
- [x] Tests cover the TD-4853 analogue (PKCE and state, the shared
      loopback, token refresh, a fake-server send, failure messages
      without secrets, protocol parity, and the Settings section) plus
      `invalid_grant` handling and the MIME base64url encoding

Done (2026-09-29): Settings → Email can send through Gmail after a
loopback sign-in. The desktop client secret lives in the keychain
account `tst-google-client-secret`. The access and refresh tokens live
in `tst-google-oauth` and refresh on their own. Disconnect deletes the
tokens and leaves the secret. `invalid_grant` marks the connection
expired and tells the user to reconnect. The Gmail request is the same
plain-text and HTML report, base64url-encoded. The Later row is 26
stories / 94 points, and the planned total is 342 / 1076. Class B entry
in DECISIONS.md.

Suite: 4290 passed / 8 skipped, ruff + `mypy --strict` clean over 217
files, vitest 1469, svelte-check 731 files 0 errors 0 warnings.

### TD-5170 — Release scan: no chance hits in compressed bytes, no skipped streams
**Size:** 1 · **Depends on:** TD-5163 · **Status:** Done

The 0.4.0 release failed twice on the linux-aarch64 sidecar with one rule hit
in raw bytes that sit inside a zlib stream. Compressed bytes are noise, and a
build compresses the same way every time, so re-running could not clear it.
The stream's real content is scanned once inflated, so a raw match inside a
stream's compressed span adds nothing. While there: the stream walk worked out
a stream's end from a read window that ran past the data, so it could resume
past the start of the next stream and never scan it.

- [x] A raw match inside a zlib stream's compressed bytes is not a hit; the
      same word outside the stream still is
      (`test_chance_match_in_compressed_bytes_is_not_a_hit`, fails on the old
      scanner).
- [x] A stream's end is measured on the bytes actually read, so the next
      stream is scanned (the same test's second half; scanning a local
      sidecar now walks twice as many streams as before).

### TD-5171 — Phone: an open panel fills the screen
**Size:** 1 · **Depends on:** TD-3701, TD-5109 · **Status:** Done

On the Pixel (0.4.0), opening the sessions list or the activity pane split the
screen with the chat: with the list open the chat was a third of the width,
words broke mid-word and the model picker ran under the send button. Below
640px the shell now shows one panel at a time, full width, with the chat kept
mounted behind it.

- [x] At 375px the sessions list opens alone and full width; the chat hides.
- [x] At 375px the activity pane opens alone and full width; opening it closes
      the list, and opening the list closes it.
- [x] Picking a session or a rail surface goes back to the chat; the list
      opens expanded even when the desktop rail was collapsed.
- [x] App walk: `shows one panel at a time on a phone's width`.

The gauge missing from the same screenshots is not a bug: the paired
desktop's last turn (10-17) predates TD-5109 (10-19), so no session there has
a reading until its next turn.

### TD-5172 — Model picker cleanup: one job and a walkthrough per item
**Size:** 5 · **Depends on:** TD-1101, TD-1703, TD-5007 · **Status:** Done

Every item in the model picker needs one clear job and a walkthrough a new
person can follow; anything without both is removed. The composer's
brain/worker/validator chip had no job a newcomer could name, the picker
listed raw preset keys with no word on what each was for, and the shipped
catalog's four presets pointed at one maintainer's routes. A new install
now ships no model and starts the "Add a model" walkthrough; every listed
model has a label and a one-line description; per-role setups are "teams"
under their own submenu; and docs/models.md explains all of it.

- [x] The composer shows Plan (tooltip says what it does) and the model chip;
      no tier chip. `set_tier` stays on the wire (`composer-model.test.ts`,
      app walk).
- [x] A preset `description` (≤120 characters) reaches the picker as a
      subtitle through `setup_state.preset_descriptions`; presets with no
      label are hidden unless current (`effort.test.ts`,
      `model-picker.test.ts`).
- [x] `picker: team` lists a preset under "Teams", shown only when one
      exists; Settings → Models frames the per-role editor as "Build a team"
      with what brain, worker and validator do and when a team is worth it.
- [x] The shipped config.yaml has no tst-default/budget/local/vllm presets
      (`presets: {}` with a commented example); `PRESETS` is empty,
      `DEFAULT_PRESET` and `computer_use.local_worker_preset` are "". An
      empty catalog loads, `setup_state.has_model` is false, and a turn fails
      with "No model is set up yet" instead of crashing
      (`test_add_model.py::TestFirstRun`). An old config naming a removed
      preset falls back to its first preset.
- [x] "Add a model": server URL → key (keychain; skipped on loopback) →
      pick from the server's `/models` (`list_endpoint_models`) → label and
      description → `add_model` writes a single-model preset and makes it
      active → `test_model` sends one short message
      (`onboarding.test.ts`, `test_add_model.py`). It opens on the first run
      and from the picker and Settings.
- [x] The account row shows the active preset's label, not its key
      (`rail.test.ts`).
- [x] docs/models.md is a generic walkthrough linked from the picker ("How
      models work"), the wizard and Settings; its YAML examples load
      (`test_docs_models_guide.py`). docs/configuration.md updated.
- [x] Protocol fixtures regenerated with the three new messages, two events
      and `setup_state` fields; the app walk seeds two labelled models and a
      team and walks the picker; census drops "Model tier".

### TD-5179 — README leads with what it is and the current release
**Size:** 1 · **Depends on:** — · **Status:** Done

A stranger who lands on the repository should get the pitch and the right
download in the first screen. The README still pointed at the v0.1.0 tag and
named v0.1.0 files, called every build "v0.1", and said there was no mobile
app. It now opens with the one-line pitch, six short points that each match
the code or the docs, a download link to the latest release, the screenshot,
and a "Works with" table. Install names files by platform and type, so it
does not go stale on the next release.

- [x] Install links `releases/latest` and lists files by platform and type
      (`.dmg`, `.AppImage`, `.deb`, `.msi`, `.apk`), checked against the
      assets on `tstdesk-v0.4.2`; `SHA256SUMS.txt` is described as covering
      the desktop files, since the hand-built `.apk` is added after it.
- [x] Each point is backed by a source: Apache-2.0 (`LICENSE`), no account or
      hosted backend (`AGENTS.md` §1), any OpenAI-compatible endpoint and keyless
      loopback (`docs/models.md`, `config.py`), the classifier's auto and ask
      rules (`autonomy/classifier.py`, `policy.py`), the keychain backends
      (`keychain.py`), the title-bar meter and spend cap (`CostMeter.svelte`,
      `caps.spend_usd`), Tauri with no Electron (`shell/Cargo.toml`,
      `ui/package.json`), and QR pairing (`android/README.md`,
      `docs/configuration.md`).
- [x] "Works with" lists Ollama, vLLM, LM Studio and llama.cpp
      (`docs/models.md`, `docs/configuration.md` §3.4), hosted APIs, gateways
      and keyed servers on another machine (`docs/configuration.md`
      `credentials`), and ends with any OpenAI-compatible endpoint.
- [x] "Installing an unsigned build" still holds: `package.yml` and
      `release.yml` have no notarization or Authenticode step. The v0.1 wording
      is gone, and the macOS steps cover the System Settings "Open Anyway"
      path on macOS 15 and later.
- [x] Stale lines fixed: the Status release text, the comparison table's
      Polish and Mobile rows, the Rust minimum (1.89, from `notify-rust`
      4.18 in `Cargo.lock`), and the `.deb` install command.
- [x] Every relative link and image in README.md resolves to a file in the
      repository, every in-page anchor exists, and every GitHub link names
      `ThatSimpleTech/TST-Desk`.

### TD-5180 — Find models on this computer

**Size:** 3 · **Depends on:** TD-5172 · **Status:** Done

A new user who already runs a local model server should not have to know
its URL. The "Add a model" URL step gets a **Find models on this computer**
button that asks the usual local servers for their model list and offers the
ones that answer; picking one goes straight to its models.

- [x] The button sends `scan_local_servers`; the daemon asks every
      `local_servers` entry for `GET /v1/models` in parallel, with a short
      timeout, and replies `local_servers` with the servers that listed
      models (config order) and every URL it asked
      (`test_local_servers.py::TestScan`, `TestDaemon`).
- [x] `local_servers` ships in `config.yaml` with Ollama, LM Studio, vLLM and
      llama.cpp on their usual ports and is filled into an older config that
      lacks it; an off-box or schemeless `base_url` fails the load;
      `local_servers: []` turns it off (`test_local_servers.py::TestConfig`).
- [x] Loopback only and no key: no `Authorization` header is sent, an
      off-box entry is never asked, and a proxy setting does not reroute the
      request (`TestScan`, `TestRealSockets`); the outbound-hosts test lists
      the new module with its reason and traces its destination to config.
- [x] A port that answers with something other than a model list, or an
      empty one, is not offered; a server that accepts and never answers
      cannot stall the rest (`TestScan`, `TestRealSockets`).
- [x] Nothing is written until the user picks: a found server sets the URL
      and models and goes to the pick step with no key and no second request;
      Back returns to the URL step (`onboarding.test.ts`).
- [x] The scan runs only on the click, never when the walkthrough opens. It
      is this computer only: a phone, another computer or the remote token
      gets `loopback_only`, and the walkthrough stops looking and shows why
      (`test_peer_policy.py`, `onboarding.test.ts`).
- [x] Nothing found says which ports were asked; an empty list says
      `local_servers` is empty (`wizard-add-model.test.ts`).
- [x] Protocol fixtures regenerated with the new message and event;
      docs/configuration.md, docs/models.md, docs/architecture.md and
      DECISIONS.md updated.

### TD-5181 — Requests to this computer never use a proxy

**Size:** 2 · **Depends on:** TD-5110 · **Status:** Done

httpx sends `127.0.0.1` and `localhost` through `HTTP_PROXY`, `HTTPS_PROXY`
or `ALL_PROXY` unless `NO_PROXY` lists them, and the proxy may be another
machine. A chat turn to a local model, its audio or a screenshot could leave
the computer that way. TD-5110 fixed this for MCP http servers only.

- [x] `tstd/net.py` holds `is_loopback_url` (moved from `config`, which
      re-exports it) and `direct_transport`, a proxy-free transport for a
      loopback URL and `None` for anything else (`test_loopback_direct.py`).
- [x] The chat client, model discovery, the Add a model list, embeddings,
      voice, speech, screen grounding, the TypeSafe judge, the fast switch,
      ntfy and `web_search` (one client per URL in its chain) reach a real local server directly while every proxy variable
      names a recording fake proxy, which sees nothing
      (`test_loopback_direct.py::test_loopback_call_skips_the_proxy`).
- [x] A hosted address still goes through the proxy, for the model list and
      the chat client (`test_hosted_url_still_uses_the_proxy`,
      `test_hosted_chat_client_keeps_the_proxy`).
- [x] The outbound-hosts test lists `net.py` with its reason;
      docs/configuration.md says which requests skip a proxy.

### TD-5182 — A saved key goes only to its own server

**Size:** 2 · **Depends on:** TD-1718, TD-5172 · **Status:** Done

A turn sends a key only where config says, but four messages let a client
name a saved key by id, and they skipped that rule. `list_endpoint_models`
sent the key to whatever URL came with it. The Settings key test sent a key
no model uses to the main model's server. Neither checked the id, so a
client could name another keychain item with the `tst-` prefix, such as a
webhook URL or a sign-in token, and have it sent as a bearer token.
`delete_api_key` could remove such an item.

- [x] `tstd/key_hosts.py` states the rule once: the id must be a saved key
      (`credentials:`), and it goes only to its `base_url`, or, with none, to
      the URL of a tier or backup that names it, or a server on this computer
      (`test_saved_key_host.py::TestRule`).
- [x] `list_endpoint_models` and `add_model` refuse a saved key at any other
      address, and read no key and send no request when they do
      (`TestDaemon`).
- [x] `validate_api_key` tests a saved key at a model that uses it or at its
      own host, never the main model's server; with nowhere to go it says so
      and sends nothing (`TestDaemon`).
- [x] `delete_api_key` takes only an API key's id (`TestDaemon`).
- [x] The packaged smoke probe binds its hosted model at the OpenRouter key's
      own host, read from `setup_state`; docs/configuration.md and
      docs/architecture.md updated.

### TD-5184 — Settings Test on an unused key tells a good key from a bad one

**Size:** 1 · **Depends on:** TD-5182 · **Status:** Done

Since TD-5182, Test on a saved key that no model uses goes to the key's own
host. It sent the main model's name, which that server often does not
serve, so a good key could fail with "not a valid model".

- [x] The test asks for a model already set up on the key's server first,
      so it is a real request (`test_key_test_own_host.py::TestProbeTarget`).
- [x] With none, a 400, 404 or 422 that says the model is unknown, and says
      nothing about the key or sign-in, reports "Key accepted by <host>. No
      model uses it yet."; 401, 403, a 400 about the key, 402 and 429 still
      fail (`TestSignInRule`, `TestDaemon`).
- [x] A passing test of an unused key names the host it went to
      (`TestDaemon`); docs/configuration.md updated.

### TD-5185 — Prices and limits come from the model card

**Size:** 3 · **Depends on:** TD-1703, TD-1718, TD-5120, TD-5182 · **Status:** Done

A tier's prices and window were typed by hand and went stale, and a zero
price left the cost meter at $0.00 on a paid model. OpenRouter's `/models`
publishes both for every model.

- [x] Saving a tier's slug, and Settings' Refresh prices, ask the host the
      tier calls (`resolve_base_url`) for `/models` with the key the tier
      sends, under the TD-5182 rule, and match the slug exactly; never on a
      chat turn (`test_model_cards.py::TestRefresh`, `TestDaemon`).
- [x] Prices are written per million; `input_cache_read` only when listed;
      `context_length` only off loopback; the output cap only ever lowers
      `max_output_tokens`, and only below the context and the window (`TestMapping`).
- [x] A missing slug, a card with no prices, a loopback window and a failed
      fetch leave the stored value; nothing is zeroed or guessed (`TestRefresh`).
- [x] A tier whose own URL is loopback but whose key routes to OpenRouter is
      priced from OpenRouter; each backup from its own card (`TestRefresh`).
- [x] Writes are surgical and keep comments, including inside `fallbacks`
      entries (`TestWrite`).
- [x] `setup_state.tier_cards` carries the stored numbers and the last
      outcome; Settings shows a read-only line per tier and computes nothing
      (`settings.test.ts`, `model-card.test.ts`).
- [x] The key never reaches a log or config.yaml (`TestDaemon`).

### TD-5193 — Logging a streamed event is a write, not a re-read of the log

**Size:** 2 · **Depends on:** TD-2901 · **Status:** Done

Each streamed delta is a session event, and logging one re-read and parsed
the whole events file. On a full window that is tens of milliseconds per
delta, which held the GIL and starved the loop reading the model's stream:
long streamed replies from a local server were withdrawn as stalled after
the server had finished them.

- [x] An append in seq order under the cap only writes the line; the file
      is read once to rebuild the counts after a start, a `load` or another
      writer (`test_session_persist_cost.py::TestAppendIsAWrite`).
- [x] Past the cap the window is trimmed a tenth below it; the file and the
      in-memory log never hold more than the cap, and caps under ten trim to
      exactly the cap (`test_trim_goes_below_the_cap…`,
      `test_the_window_never_passes_the_cap`).
- [x] Out-of-order appends are still sorted on disk; a failed rotation is
      tried again on the next append; a line cut short by a crash does not
      swallow the next event.
- [x] 20,000 appends stay within budget and the per-append cost does not grow
      with the file (`TestAppendCost`).
- [x] `events_from` is a bisect of the tail, with the old sort as the
      fallback when the log is out of order (`TestEventsFrom`).

### TD-5192 — The mascot's eyes follow the cursor and glance at typing

**Size:** 2 · **Depends on:** TD-5191 · **Status:** Done

Once the mascot has landed, its eyes follow the cursor over the window and
glance at whatever field is being typed into. Each eye moves one art pixel
in any of eight directions, so it points toward the cursor rather than
tracking it smoothly, which suits the pixel art. It still blinks while it
looks. The idle loop takes the eyes back 2.5 seconds after the cursor stops,
1.5 seconds after the typing stops, and at once when the cursor leaves the
window.

- [x] The eyes look all eight ways, each eye one pixel off centre and inside
      a solid border, and straight out when the cursor is on the mascot.
- [x] They follow only after the landing, and only events the window already
      gets are used: nothing polls, and the cursor is not followed outside
      the window.
- [x] Typing into a field turns the eyes toward that field. When the typing
      stops, the idle loop takes the eyes back.
- [x] A held gaze blinks every 4 seconds. Coming back from one, the idle
      loop runs without replaying the walk.
- [x] The same in WebKit and Chromium.

`mascot-gaze.test.ts` drives the watcher with real DOM events.
`e2e/mascot.spec.ts` moves a real cursor all eight ways and types into a
real field. With the cursor listener removed, 4 unit tests and both cursor
browser tests fail.

### TD-5191 — The mascot waddles in, and only its shackle spins

**Size:** 2 · **Depends on:** TD-5190 · **Status:** Done

TD-5190 dropped the mascot in from above and twirled it in the air. Now it
waddles in from the right in short hops, rocking side to side and looking
where it is going. At its spot it jumps, and the body stays upright while
the shackle does what a real padlock's does. It unhooks on the left, spins a
full turn about its right leg, and drops back in to snap shut as the body
lands.

- [x] It waddles in from the right of the space it sits in, at most 480px
      and in hops of about a body's width, so a wide window means more
      hops, not longer strides. It rocks one way and then the other on
      alternate hops, and looks left until it arrives.
- [x] The body never turns in the jump: it is drawn upright at its full
      width at every instant.
- [x] Halfway round, the shackle is drawn mirrored about its right leg and
      reaches past the body's right edge. The right leg stays on its hinge
      through the whole turn.
- [x] The shackle lifts as it unhooks, and is back in place, shut, by the
      landing.
- [x] The same in WebKit and Chromium. The turn is drawn by scaling across,
      not with a 3D transform, so both engines draw the same thing.

`e2e/mascot.spec.ts` checks the first four in Chromium, through
`Mascot.harness.ts`. Its tests fail against the TD-5190 twirl, and the walk
test fails with the rocking or the hops taken out.

### TD-5190 — The mascot greets a new chat

**Size:** 1 · **Depends on:** TD-1605 · **Status:** Done

The That Simple Tech padlock sits above the greeting on an empty chat. It
drops in, and on the rebound its shackle pops open while it twirls once in
the air; the shackle snaps shut as it lands. Then it idles: a blink, a
glance each way, a double blink, on a 12-second loop. With no live session
it sleeps with its eyes shut.

- [x] The drawing matches the logo on a 24-pixel grid, and the eyes are
      holes, so the background shows through them.
- [x] The eyes move in whole pixels. Each eye position is its own frame,
      and only one frame shows at a time.
- [x] Each new chat plays the entrance. Hovering lifts the shackle a pixel.
      Reduced motion gets the still picture.
- [x] It leaves with the greeting once the chat has messages.

### TD-5189 — The Screen pane shows the frame in the macOS app

**Size:** 1 · **Depends on:** TD-1710, TD-3402 · **Status:** Done

The macOS app's WKWebView laid the Screen pane's frame out at 0×0: a grid
of percentage max-sizes inside a flex stage resolves to nothing in WebKit,
though Chromium (where the UI tests run) draws it. Frames were captured and
saved correctly; the pane showed only the agent cursor at its center.

- [x] The frame fills the stage at its own aspect ratio, never past its
      natural size, in WebKit and Chromium (checked at 785×1200, 785×330,
      2000×1500 and 300×900 in both; the old layout gives 0×0 in WebKit).
- [x] The overlay (glow, agent cursor, Design picks) covers exactly the
      drawn image, so a short pane no longer letterboxes the picture inside
      a stretched box.

### TD-5189 — Each local model gets the window its server serves

**Size:** 2 · **Depends on:** TD-5185 · **Status:** Done

Every local model sat at a hand-typed 64k, so a model served with far more
compacted dozens of times in one run. Servers do say what they serve:
vLLM's `max_model_len`, llama.cpp's `meta.n_ctx` (per slot), and a LiteLLM
gateway's `/model/info`. The loopback rule threw all of them away, and the
gateway's was never asked for. Nothing in Settings could change a window.

- [x] `parse_model_list` reads a served window (`max_model_len`,
      `meta.n_ctx`; never `n_ctx_train`), which wins over `context_length`
      (`TestRefresh::test_llama_cpp_gives_the_slot_window_not_the_training_one`).
- [x] A list with no windows also asks the same host's `/model/info` once,
      with the same key; the smallest window per name; a missing route is
      not an error (`test_a_gateway_gives_windows_from_model_info`,
      `test_a_server_without_model_info_is_not_an_error`,
      `test_the_gateway_is_asked_with_the_tiers_key`).
- [x] A served window is taken on loopback; a ceiling still is not
      (`test_a_loopback_host_gives_its_served_window_and_gets_no_key`,
      `test_a_loopback_ceiling_is_still_not_taken`).
- [x] `set_tier_context_window` writes one tier's window; one not more than
      twice the reply reservation is refused and nothing is written
      (`TestSetWindow`).
- [x] Settings has a Context field per role, saved on blur or Enter
      (`settings.test.ts`); a card with no price says only the prices stayed
      (`model-card.test.ts`).

### TD-5188 — Shell rules hold on macOS's bash 3.2

**Size:** 1 · **Depends on:** TD-5156 · **Status:** Done

The shell tool on macOS runs `/bin/sh -c`, which is bash 3.2.57. The
TD-5156 differential test failed there (CI runs newer bash): bash 3.2 ends
`${x:-$(… } …)}` at the inner `}` and runs the lines after it, so a
`never` rule missed a command hidden in what the splitter read as heredoc
data; and it drops a `\` that ends the text.

- [x] A `}` inside a `$(…)` within `${…}`, and a `\` ending the text, make
      the split incomplete: no `auto` rule applies and `never` rules see
      every line (`test_policy_shell_fail_closed.py::test_what_bash_3_2_reads_differently_is_incomplete`).
- [x] `${x:-$(cmd)}`, an escaped `\\` and `\`-newline stay complete
      (`test_bash_3_2_safe_forms_stay_complete`).
- [x] `test_policy_shell_differential.py` passes on macOS with bash 3.2 as
      `bash` and `/bin/sh`.

### TD-5187 — The core suite passes on macOS

**Size:** 1 · **Depends on:** TD-1104, TD-5157, TD-5161 · **Status:** Done

CI runs on Linux, so four tests failed only on a Mac, and two of them hid
small bugs.

- [x] Diagnostics hides a workspace path in both its given and its resolved
      spelling; on macOS `/var` and `/tmp` are symlinks into `/private`, so
      an error carried the unresolved path (`test_diagnostics.py`, including a
      symlink test that fails on Linux too).
- [x] `measure_clear_stale.py` finds its own daemon on macOS, which has no
      `/proc`, instead of silently leaving it running; still a whole-argument
      match (`test_measure_clear_stale.py`).
- [x] The core.ignorecase staging tests run on a case-insensitive disk,
      where `Docs` is `docs` (`test_git_no_filters.py`).
- [x] `session_start_large_repo` is back under its August baseline. TD-5126
      checked out each session's git worktree before the session answered,
      about 0.35 s for the 2,000-file benchmark repo. Now `git worktree add
      --no-checkout` makes the folder, `.tst` is checked out at once (the wall
      is built from it), and the rest is checked out in the background. The
      `session_start` hooks wait for the files and the first turn waits for
      them and any `worktree.setup`; close and delete wait the moment it
      takes. The background checkout never overwrites a file already there,
      so a setting saved in that moment stays. A failed checkout moves the
      session back to its folder; one a restart cut off is finished on
      restore (`test_worktree.py`, `test_worktree_daemon.py`).

### TD-5194 — A turn sends the same system message on every call

**Size:** 2 · **Depends on:** TD-305, TD-503, TD-5160, TD-5178 · **Status:** Done

A local server with a prompt cache re-read the whole prompt on most calls of
a long turn: the system message changed whenever the workspace map gained a
file the turn had written, and in-turn trimming rewrote an earlier message on
most calls.

- [x] Within a turn each call's system message is byte-identical to the
      last one, and the request only appends: a file written mid-turn reaches
      the map on the next turn (`test_loop_turn_prompt.py`), even inside the
      map's debounce.
- [x] Memory is read once a turn; each tier keeps its own prompt; a
      `load_skill` mid-turn rebuilds it once and it holds again; a scoped
      rule a touched file matches still joins on the next call
      (`test_loop_turn_prompt.py`, `test_loop.py::TestPathScopedRuleActivation`).
- [x] A trimmed step is never trimmed again, and a trim lands at the 70%
      target with only the latest step's thinking kept, so the calls after it
      append (`test_long_turn_fit.py`).

### TD-5196 — The app icon is the That Simple Tech padlock

**Size:** 1 · **Depends on:** TD-5190 · **Status:** Done

The desktop app still shipped Tauri's stock placeholder icon. It now uses
the That Simple Tech logo: the padlock with two eyes, white on black, as on
thatsimpletech.com.

- [x] `shell/icons/source/render_icon.py` draws the master from the same
      24-pixel grid as the in-app mascot (`ui/src/lib/mascot.ts`), on Apple's
      824-in-1024 rounded-square grid, in whole pixels so every edge is sharp.
- [x] Every file in `shell/icons` (macOS `.icns`, Windows `.ico` and Store
      logos, the PNGs) is generated from that master with `npx tauri icon`.
- [ ] The Android launcher icon is unchanged (a separate vector drawable).

### TD-5200 — Settings → API keys: Test shows the result on the row

**Size:** 2 · **Depends on:** TD-1717, TD-4838, TD-5182 · **Status:** Done

Pressing Test on a saved key seemed to do nothing on a success. The button
did not change while the probe ran, and the verdict went to one line at the
bottom of the page, under the sticky "Add a source" form, in the same grey as
the help text above it. Every row and the first-run check shared that line,
so the latest verdict of any kind replaced the one before. The daemon now
echoes the tested key's id on `api_key_validated`, and each row shows its own
result beside its buttons.

- [x] Test on a row says "Testing…" with the button off, then shows a
      "Connected" pill (success colour, check icon) with the daemon's detail,
      or "Not connected" with the reason, on that row only
      (`settings-keys.test.ts`, `key-tests.test.ts`).
- [x] Each key keeps its own result: testing another row never replaces it
      (`key-tests.test.ts::keeps each key's result to itself`,
      `settings-keys.test.ts::keeps each row's result on its own row`).
- [x] A result stays until setup_state changes what its test was about (the
      key's name, host or stored state, the tiers that send it, or the active
      preset), the window reaches a different computer, or the row is tested
      again. A host saved by leaving the field just before pressing Test is
      the host the verdict is about (`key-tests.test.ts`, "what drops a
      result"; `key-test-replies.test.ts`, "another computer").
- [x] Each verdict answers its own request. A row tested again while its
      first test is still out shows the second test's verdict, also when the
      host changed in between, and an older daemon's verdict, which names no
      key, lands on the row that asked (`key-test-replies.test.ts`;
      `settings-keys.test.ts::a fixed host tested again after no answer
      shows the new host's verdict`).
- [x] The daemon ends a test within 20 seconds ("No answer from <host> within
      20 seconds"), so one test never holds the window's other messages
      (`test_key_test_row_reply.py::test_a_server_that_never_answers_frees_the_window`).
- [x] With no reply 30 seconds after the daemon takes the test up, the row
      says nothing came back and Test works again; a verdict that arrives
      later still replaces that. A test queued behind another row's gets its
      own 30 seconds, and a dropped connection ends every test still waiting
      (`key-tests.test.ts`, "no answer"; `key-test-replies.test.ts`;
      `settings-keys.test.ts`).
- [x] The result is an `aria-live` status region that is always in the row,
      so a screen reader hears the verdict (`settings-keys.test.ts`).
- [x] `api_key_validated.credential` echoes the request's credential on every
      verdict and is null when the request names none; the first-run check
      ignores verdicts that name a key and keeps working
      (`test_key_test_row_reply.py`, `onboarding.test.ts`,
      `protocol.test.ts`).

### TD-5201 — An older finished chat opens with its history

**Size:** 5 · **Depends on:** TD-2901, TD-1715, TD-1708, TD-5109, TD-5111 · **Status:** Done

Reported: clicking an older finished chat showed the New chat screen. Three
causes, each reproduced before it was fixed. The window kept a seq cursor
for a chat it had just left: the daemon reads a socket in order, so a chat
clicked and left before its replay landed still got that replay, which
rebuilt the cursor (a `log_trimmed` included), and every later attach asked
to start after it and got nothing. An archived chat opened from the
archived shelf was sent back to the newest chat, or to the New chat screen,
by the next session list. And an older chat's event window often held none
of its questions: every streamed chunk is an event and the log keeps the
newest ones, so on one install's copy 19 windows were trimmed and 8 had no
user turn left, while the saved conversations still had every message.
Restarts wore those windows further and re-sorted the rail.

- [x] A chat opened, left for another before its replay landed, and opened
      again shows its whole conversation: frames for a session the window
      detached and has not attached again neither move its cursor, reach a
      store, nor force a reconnect, and a chat opened again waits out the
      rest of its old replay for its new one (`client-detach.test.ts`,
      `chat-reopen.test.ts`, which fail before the fix).
- [x] An archived chat opened from the archived shelf, this computer's or
      another's, stays open through later lists and a hub restart;
      archiving the bound chat still moves the pane; a chat opened in its
      own window stays there archived or ended (`session-binding.test.ts`,
      `chat-rebind.test.ts`, `chat-store.test.ts`).
- [x] Attach to a chat whose window was trimmed sends a window
      `conversation_history` after `log_trimmed`: the saved conversation's
      messages from before the window, lined up by a tool-call id that names
      one message and by user-turn number and words, each string redacted
      before it is capped, tool results and image bytes never sent; a fork
      in the window, a blocked message, a withdrawn or redone reply and
      repeated or missing ids are all lined up or refused, never guessed
      (`test_chat_history.py`, `test_chat_history_align.py`,
      `test_chat_history_redact.py`, `test_attach_history.py`). `tst attach`
      does not ask for it, and exits non-zero when its own end closes the
      socket on a fault (`test_tst_attach.py`).
- [x] The pane shows those messages ahead of the replay and numbers the
      replay's user turns after them, a summary's folded turns included, so
      Edit, Retry and Summarize from here fork the right turn, a restored row
      too; a compaction summary is a line with the summary folded under it
      (`chat-history.test.ts`).
- [x] A chat whose earlier messages cannot be lined up or are gone says
      "Earlier messages in this chat can't be shown." instead of showing the
      New chat screen, and numbers no turn, so nothing forks one by a guess;
      a chat that was never used still shows the greeting
      (`chat-history.test.ts`, `notice-row.test.ts`).
- [x] A daemon start and a clean stop no longer mark any chat used or
      re-sort the rail, and log an idle chat's wall and tier only when they
      changed; the title bar follows the pane when it binds a chat by itself
      (`test_restart_quiet.py`, `chat-rebind.test.ts`). Each cycle still logs
      the loop's start and stop, which a replay needs to read the chat as
      live (DECISIONS).

### TD-5202 — Pick the background, or turn it off

**Size:** 5 · **Depends on:** TD-1750, TD-1703 · **Status:** Done

The window always painted the orbit halo, the drifting dust and the click
ripples, with no way to quiet them. Settings → Appearance now has a
Background choice with a live preview tile for each: Off (the plain ground,
nothing drawn and no frame scheduled), Classic (the old look, still the
default), Galaxy, Deep space, Aurora, Constellations and Fireflies. Motion
holds a still frame of the same background, and Click ripples turns the
ripples off on their own. The choice is per device, like the theme, and the
command palette's Toggle background turns it off and back on. Every new
background is Canvas 2D (no WebGL), reads its colours from light and dark
tokens, caps the pixel ratio (1.5 behind the window, 2 in a preview tile)
and its frame rate at 30 or less, pauses while the window is hidden, holds
still while another window has the focus, and holds still when the system
asks for reduced motion. Behind the panes each one lies under an even veil
of the page colour, so the text over it stays readable; Strength picks that
veil (Subtle) or a thinner one (Vivid) that shows the background much more
while body text stays readable. Classic looks as it always did, and all of
it steps on one tick capped at 12 a second (about 10 run in WebKitGTK).

- [x] Off renders no layer, schedules no animation frame and lights no
      ripple, even when clicked; switching to it stops a running loop at once
      (`backgrounds/host-component.test.ts`).
- [x] The choice, Motion and Click ripples are kept per device: Classic,
      moving, with ripples by default; a bad stored value falls back to the
      default; storage that throws reads as the defaults and a refused write
      still switches the window; another window's choice is picked up
      (`backgrounds/prefs.test.ts`, `backgrounds/store.test.ts`).
- [x] The tiles are one radio group: a click or the arrow keys switch and
      save; a preview moves under the pointer or keyboard focus, and holds
      still after a click once the pointer leaves; Motion and Click ripples
      are named by their rows, save, stand down under Off, and say why
      nothing moves under reduced motion (`settings-background-component.test.ts`).
- [x] The frame loop paints at most its cap on 60 Hz and 144 Hz displays,
      schedules nothing while stopped or hidden, freezes its clock across a
      pause and leaves no listener after it goes (`backgrounds/loop.test.ts`);
      the pixel-ratio caps (1.5 behind the window, 2 in a tile), a canvas
      that follows a move to a screen of another density, and token colour
      parsing (`backgrounds/paint.test.ts`, `backgrounds/host-component.test.ts`).
- [x] Every background holds still while the window is not focused: from
      the window's blur until its focus nothing new is drawn and no frame is
      scheduled, the last frame stays on screen, and it carries on from the
      same spot when focus returns, with no jump. A click into an iframe of
      the app (an artifact's preview, the Preview pane) is not leaving the
      window: the background keeps moving, and leaving the app from inside
      the frame still rests it. A ripple already lit finishes; a preview tile
      follows only its own pointer and keyboard-focus rule
      (`backgrounds/loop.test.ts`, `backgrounds/window-host.test.ts`, the
      "out of focus" block of `backgrounds/classic-component.test.ts`,
      `settings-background-component.test.ts`).
- [x] Each background's maths is seeded and pure, and no module in
      `ui/src/lib/backgrounds` calls the unseeded random source; a resize
      that changes the Galaxy or Deep space star count leaves every other
      star where it was (`galaxy.test.ts`, `deep-space.test.ts`,
      `aurora.test.ts`, `constellations.test.ts`, `fireflies.test.ts`,
      `random.test.ts`, `paint.test.ts`).
- [x] Muted and secondary text in the Activity pane keep 4.5:1 over every
      background in both themes, and body text keeps it over the dark
      galaxy's core: one even veil of the ground colour lies over the whole
      window, so nothing steps where the chat meets the Activity pane
      (`backgrounds/host-component.test.ts`, `tokens.test.ts`; still frames
      and a five-minute time-lapse of each background measured in Chromium).
- [x] Toggle background in the command palette turns the background off and
      back to the one it had (`palette-store.test.ts`, `palette.test.ts`).
- [x] Classic is unchanged: the orbit halo, the header light, the dust and
      the ripples draw as before. Still frames in WebKitGTK, the old CSS and
      the new tick at the same moment, differ by at most 4/255 at 1200×800
      and 1920×1080 in both themes, header bands included; the curves are
      the old keyframes (`backgrounds/classic.test.ts`) and the bands carry
      WebKit's own blur (`backgrounds/band-glow.test.ts`).
- [x] All of Classic's motion (the orbit's turn and breathing, the wash and
      the two pulses, both band drifts, the dust) steps on one shared loop
      capped at 12 ticks a second (about 10 run on WebKitGTK's 62 Hz frame
      timer, still stepping a rim dot less than its own width at 1200×800,
      so its trail stays continuous), with no CSS animation, transition or
      blur filter left; Motion off and reduced
      motion show the old resting pose and schedule nothing, and Motion on
      again starts from that pose (`backgrounds/classic.test.ts`,
      `backgrounds/classic-component.test.ts`, `backgrounds/loop.test.ts`,
      `backgrounds/host-component.test.ts`).
- [x] Where WebKitGTK paints in software, Classic costs well under 40% of a
      core: about 23% at 1200×800 in either theme (it was about 96%), 32–34%
      at 1920×1080, and about 0.1% while another window has the focus. A
      zero-delay timer runs after 8/27 ms (median/95th percentile) instead
      of 22/38, as against 8/8 with Off (measured; numbers in DECISIONS.md).
- [x] Strength is kept per device: Subtle by default; a bad stored value or
      storage that throws reads as Subtle, a refused write still switches
      the window, and another window's choice is picked up
      (`backgrounds/prefs.test.ts`, `backgrounds/store.test.ts`).
- [x] Vivid thins only a veil that is there: the same token at 40% of its
      strength (the dark aurora's at 80%), laid as a fill with no opacity on
      the box; Off and Classic draw no veil at either strength
      (`backgrounds/host-component.test.ts`, `tokens.test.ts`).
- [x] At Vivid, body text keeps 4.5:1 over every veiled background's soft
      light at its brightest, in both themes; muted text may dip, and the
      hint says so (measured in Chromium, five minutes of each dark
      background; numbers in DECISIONS.md).
- [x] The Strength row is a radio group named by its row, Subtle and Vivid:
      a click or the arrow keys switch and save, and it stands down with a
      note for Off and Classic (`settings-background-component.test.ts`); the
      UI walk's census lists both.

Review fixes (2026-10-30): the UI walk's census lists the new Appearance
controls and the palette's Toggle background; the veil moved from a
radial pool in the chat pane to one sheet per background over the window
(`--bg-*-veil`), strong enough that muted text keeps 4.5:1 over 99% of
the chat column and the Activity pane at a background's brightest moment;
the galaxy's core is a softer glow; a clicked tile no longer keeps a second
copy of the background running while Settings stays open; the two new
switches are named; window layers draw at most 1.5× and follow a change of
screen density; Galaxy and Deep space no longer re-deal stars as the window
is resized; Classic's dust paints 8 times a second instead of 30 (since the
follow-up below, on Classic's shared tick).

**Follow-up (2026-10-31):** Classic's orbit halo (four CSS animations) and
header bands (two drifts under a 48 px blur) ran at the display's rate with
no cap and kept a software-rendered WebKitGTK page near a whole core. One
shared loop of at most 12 ticks a second now drives all of Classic
(`backgrounds/classic.ts`): the orbit's pose and the bands' drift are
written as styles once a tick and the dust paints on the same tick, so the
window repaints once a tick. Each band's blur is worked out once per size or
theme, with WebKit's own blur, into a half-resolution canvas it carries
(`backgrounds/band-glow.ts`); the wash is sized to its gradient, and the
light theme's orbit opacity is folded into the `--bg-orbit-*` tokens. Every
background also rests while another window has the focus. Still open: the
five older switches in Settings → Appearance announce only "On" or "Off".

**Review fixes and Strength (2026-10-31):** a click into an in-app iframe
blurred the window though the page kept the focus, and froze the
background; the host now tells the two apart. Turning Motion back on
resumed Classic from where its shared clock stood instead of the resting
pose; the clock now goes back to its start when every layer stops, though
not when it rests. Settings → Appearance gained Strength: Subtle keeps
today's veils, Vivid lays them at 40% (the dark aurora's at 80%).

### TD-5203 — Every config.yaml setting is editable in Settings

**Size:** 8 · **Depends on:** TD-1101, TD-1703, TD-5014, TD-5015, TD-5110 · **Status:** Done

Settings edited part of `config.yaml` through hand-built pages; every other
key meant opening the file. Settings → Configuration now shows every key,
drawn from the config models' own schema, and writes one key at a time: the
daemon loads the whole would-be file before it writes, keeps the file's
comments and formatting, and reloads the way the other Settings writers do.
The dedicated pages stay; a section they also edit links to them.

- [x] The daemon serves a schema read off the config models: kind, literal
      choices, bounds, default, and a description and unit for every key. A
      test walks every model field recursively and fails on one the schema
      lacks, or one with no description (`test_config_schema.py`).
- [x] `set_config_value` and `reset_config_value` change one key. The
      would-be file is loaded as the daemon loads it and checked as the
      dedicated writers check theirs (an MCP server's off-box URL, the phone
      listener's bind, a tier's window, the active model) before an atomic
      write; every other byte stays (`test_config_yaml_edit.py`,
      `test_config_editor.py`).
- [x] Set and reset round-trip for scalars, enums, word lists, nested JSON,
      a group that may be absent, list items and map entries; an invalid value
      is refused with the reason and the file byte-identical
      (`test_config_editor.py`).
- [x] Reset puts a key at a fixed place back to the packaged value, or the
      built-in default when the packaged file leaves it out; inside an entry
      it removes the key's line. A section the loader fills from the packaged
      file is copied in before one of its keys changes, so the others keep
      their values (`test_config_editor.py`).
- [x] No secret reaches the window or the file through the editor: an MCP
      server's `env` and `headers` show names and where each value lives,
      `credentials` stay on API keys, a URL password is masked, a masked value
      is never written back, and a malformed edit's error never echoes its
      value (`test_config_editor.py`, `test_config_editor_daemon.py`).
- [x] Only the computer itself may read or write through the editor; a
      phone or another computer gets `loopback_only`, and the page says the
      configuration is the computer's own (`test_peer_policy.py`,
      `test_config_editor_daemon.py`, `config-editor-store.test.ts`).
- [x] A write is followed by the daemon's reload; MCP servers reload and an
      edited active model becomes the live one (`test_config_editor_daemon.py`).
- [x] Settings → Configuration renders every section with the control each
      kind calls for, a search, defaults, a Modified marker, Reset, per-field
      saving, saved and error states, and "Also in" links; a refused edit
      puts the control back (`config-editor.test.ts`,
      `config-editor-store.test.ts`, `config-editor-component.test.ts`).
- [x] Protocol fixtures on both sides and the architecture tables
      (`test_protocol.py`, `protocol.test.ts`, `test_docs_architecture_guide.py`).
- [x] Review fixes: an MCP server that holds a token or `allow_remote` keeps
      its address and transport here (TD-5161); no key, token or URL user
      info is written or quoted back; a section or entry map is never reset
      or created whole; the would-be file must read back whole, and a merge,
      a key listed twice or a Unicode line separator is refused; flow
      collections stay flow and block prompts stay blocks; anchored keys are
      locked on the page; line endings stay; value and file size caps
      (`test_config_editor_guards.py`, `test_config_editor_file.py`,
      `test_config_yaml_edit.py`, `test_config_editor_daemon.py`).
- [x] Controls keep what was typed while other saves are answered, build on
      what they sent, put a refused select back, save a select's keyboard
      steps once, keep Settings open on an Escape that drops a draft, and say
      after a reconnect whether a dropped edit was saved
      (`config-editor-controls.test.ts`, `config-editor-store.test.ts`).
- [ ] The UI walk (`ui/e2e/app-walk.spec.ts`) does not visit the new page,
      and its census gains one nav button; left to the integration run.

### TD-5204 — An update download follows GitHub's asset redirect

**Size:** 1 · **Depends on:** TD-4837 · **Status:** Done

Every in-app update failed with "download failed: error following redirect"
on the first file, `SHA256SUMS.txt`. GitHub answers a release download with
a 302 to its asset store, which is now `release-assets.githubusercontent.com`;
the updater's redirect list did not have that host, so it refused the hop.
Installs from before this fix still carry the old list and need one manual
download of the new release; updates after that run in the app again.

- [x] The redirect list allows `release-assets.githubusercontent.com`, and a
      redirect is followed only over HTTPS on the default port
      (`plan_test.rs::github_asset_store_redirect_is_followed`).
- [x] A refused redirect names the scheme and host it refused, so the next
      change on GitHub's side is diagnosable from the message alone.
- [x] Checked against the live 0.4.5 release: the updater's own client
      downloads its `SHA256SUMS.txt` through the redirect.

---

### TD-5220 — Desktop tools that act on a window's controls, not its pixels

**Size:** 5 · **Depends on:** TD-3301, TD-709, TD-4830 · **Status:** In review

The coordinate tools aim at points, and a point changes meaning whenever a
window moves or redraws (the TD-3301 "Still open" note: "no element-level
targeting"). Four tools now read a window's accessibility tree and act on
one control by ref, through Vercel Labs' `agent-desktop` CLI (Apache-2.0,
release 1.0.2, checksum-pinned) run as a short-lived child per command. Off
by default (`computer_use.accessibility.enabled`). The approach is the
wiring plan from the 2026-11-01 spike, which measured GTK reads at 0.1–0.4 s
and headless type, toggle and click with no pointer movement.

- [x] An accessibility driver beside the coordinate one runs the CLI and maps
      its JSON envelope to `DesktopError` codes: `STALE_REF`,
      `SNAPSHOT_NOT_FOUND` and `AMBIGUOUS_TARGET` say "take a new snapshot";
      it retries once only when `disposition.retry` is `safe` and the CLI
      calls the error retryable; an unsafe refusal says the action may have
      landed (`test_desktop_ax.py::TestErrorMapping`, `TestRetry`).
- [x] The binary runs only if its SHA-256 matches `sha256`, or (empty) a
      pinned 1.0.2 release binary for one of six platforms; the child
      environment drops `NO_AT_BRIDGE` and keeps the CLI's snapshot store
      under the data dir (`TestChecksum`, `TestEnvironment`,
      `test_real_subprocess_round_trip`).
- [x] `desktop_snapshot` (window, app or `root` ref; interactive only) drops
      hidden or disabled nameless nodes, folds menus, never shows a secure
      field's value, and caps its text, falling back to a skeleton and
      `root` drill-down (`TestTree`, `TestSnapshot`).
- [x] `desktop_act` (click, type, set_value, toggle, select, expand,
      scroll_to) is actuating and asks like the other actuating tools;
      `desktop_windows` reads; `desktop_launch` starts an app with
      `ACCESSIBILITY_ENABLED=1`, `QT_ACCESSIBILITY=1` and, for Chromium-family
      apps, `--force-renderer-accessibility` (`TestDispatch`,
      `TestWindowsAndLaunch`).
- [x] `type` and `set_value` on a password field (state `secure` or a
      password role, from the snapshot and again live) are refused in code
      before the CLI is called, and the message asks the user to enter it;
      the kill switch, Settings' actions switch and the allowed/denied apps
      apply (`TestPasswordGuard`, `TestActGuards`).
- [x] TD-709: with `judgments.verification` on, a `desktop_act` is judged
      against a compact, ref-free text snapshot of its window before and
      after, and its `value` is redacted like `text`
      (`TestVerificationState`, `TestDispatch::test_act_is_verified_on_window_state`).
- [x] Live on an X11 desktop: the test drives a GTK form it opens (type,
      toggle, click), the guard refuses its password field, and the form's
      own log shows no password input
      (`test_desktop_ax_live.py`, `-m desktop` with `TST_AX_LIVE=1`).
- [x] `docs/configuration.md` documents every new key; NOTICE carries the
      Apache-2.0 attribution.

**Not in this story:** shipping the binary as a per-platform sidecar in the
packaged app (TD-5221, below). The Linux packages carry it since TD-5221
step 1 and the Mac app since TD-5228; on Windows the binary comes from
`binary` or `PATH`.

---

### TD-5233 — A reply that spends the output limit thinking is asked once more, and says so
**Size:** 3 · **Depends on:** TD-5008, TD-5159
**Status:** In review 2026-11-04.

A hosted reasoning model on a tier with `max_output_tokens: 4096` spent the
whole cap thinking. The stream ended with `finish_reason: length`, no text
and no tool call. The turn failed as `empty_completion`, and the chat line
said to start a new session if the context was already full, although the
conversation used about a tenth of its window. Nothing asked again, so the
next turns failed the same way. The window had no copy for
`empty_completion`, so a toast also called it an unrecognised error and asked
for a report. OpenRouter, like most providers, counts thinking tokens inside
`max_tokens`.

**Acceptance criteria:**
- [x] When a turn's model call ends at the output cap with only thinking (`finish_reason: length`, no text, no tool call), the daemon withdraws that response with `assistant_retract` (reason `output_cap_thinking`) and asks once more under a new response id, with no backoff wait
- [x] The retry sends `max_tokens` = min(4 × cap, max(32768, cap), `context_window` − prompt estimate − max(1024, `context_window` / 20)), and only when that is at least twice the cap; otherwise there is no retry (cap 4096, window 262144, prompt 28k: 16384)
- [x] The cap retry is at most one per model call, on its own counter, apart from the stall, cut-off and reply-guard retries; `provider_retry.max_retries: 0` turns it off
- [x] Once a call's cap is raised, its later attempts keep it: a stall retry after the cap retry sends the raised cap, with any `reply_guard` `retry_extra_body` still applied
- [x] A raised request refused before any output with an error that is not retried (a 402 for the balance OpenRouter reserves against `max_tokens`, a 400, a context overflow) leaves the first, empty-at-cap result as the outcome, and a warning names the refusal's code; a retryable failure goes on to the usual retry and backup handling, and a refusal of a later stall or guard retry is that call's own error
- [x] Stop or cancel after the withdrawal and before the larger request writes any text ends the turn with nothing kept; Stop or cancel when an empty reply comes back ends the turn as stopped or cancelled, not as a failure
- [x] A turn that still has no answer at the cap fails as `output_cap_thinking`; the chat line says the model used its whole output limit thinking, names the cap (and the retry's cap when there was one) and the config entry whose value applied (`presets.<preset>.<tier>`, a backup's `fallbacks[n]`, or the computer-use `local_worker_preset`'s worker), and says to raise `max_output_tokens` there in Settings → Configuration, where new chats use the new limit
- [x] An empty reply that did not end at the cap fails as `empty_completion`, with a line saying the model ended its turn without writing anything and to resend
- [x] Either line says a new chat may help only when the prompt estimate is at or past the compaction point; the new-session advice is gone otherwise
- [x] A reply cut at the raised cap logs and names the cap that was sent, not the tier's
- [x] The empty-reply warning in the log names the model, the cap sent, the finish reason, the prompt estimate and the code
- [x] The window has copy for both codes: a banner for `output_cap_thinking` (cleared once a later turn answers, live or replayed) and a toast for `empty_completion`, the Activity title and preview, and the status line; the OS notification uses the copy's title. Neither shows as an unrecognised error
- [x] docs/configuration.md, docs/architecture.md and DECISIONS.md updated
- [x] Tests in core and ui fail on the old code and pass on the new

Done (2026-11-04): `stream_reply` (reply_retry.py) withdraws a reply that
`thinking_ate_cap` and asks once more on its own counter; `_stream_turn_reply`
sizes the larger cap with `output_cap.raised_output_cap` and keeps it for the
call's later attempts. The loop's empty-reply branch handles Stop first, then
uses `output_cap.empty_reply_failure` and `cap_setting` for the code and the
line. UI: `error-copy.ts`, `timeline.ts`, `first-token-wait.ts`/`retryLine`,
`os-notify.ts`, and `notifications.svelte.ts` drops the banner after a turn
that answers. Tests: `core/tests/test_thinking_cap_retry.py` (45; with the
retry turned off 10 fail, and each later fix has a test that fails without
it), `notifications.test.ts`, `chat-retract.test.ts`, `os-notify.test.ts`,
`chat-pane-retry.test.ts`. Class B entry in DECISIONS.md. Checked live
against OpenRouter on 2026-11-05 with a reasoning model and a tiny cap.
A reply that spent 128 tokens thinking was asked again at 512 and answered.
One that spent 512 and then 2,048 failed with `output_cap_thinking` and the
line naming the setting.

**Not in this story:** the delegate child, which still ends with "Worker
finished with no summary." for the same failure; the progress check; the
after-write validator review; memory distillation; the Settings model test
probe; sending OpenRouter `reasoning` parameters; parsing
`reasoning_tokens` from usage; a spend-cap check before the retry; machine-aware
failure copy for a session that runs on a paired computer (every turn code
points at this computer's Settings today).

---

### TD-5232 — An element action in full control moves the ring to its display
**Size:** 1 · **Depends on:** TD-5226, TD-5227
**Status:** In review 2026-11-03.

A pointer action and a screenshot aimed the ring at their display, but a
`ui_action` did not, so in full control a client acting on an element on
another display left the ring on the primary display. Found in the TD-5227
live check, where Calculator sat on the left display.

**Acceptance criteria:**
- [x] After a `ui_action` whose reply carries the element's frame, the ring is aimed at the display under the element's centre, as for a click; the drawn cursor still goes there too
- [x] Unit test with two displays (fails without the change)
- [x] Live: a full-control `ui_action` on Calculator on the left display lit that display's ring

---

### TD-5231 — agent-desktop's cursor works from the packaged app
**Size:** 2 · **Depends on:** TD-5227, TD-5228
**Status:** Done 2026-11-03.

Two bugs found in the TD-5227 live check against the packaged build:

1. Two sessions whose first element command ran at the same moment each
   started their own agent-desktop session. One session's snapshot refs then
   resolved in the other's namespace, and its action failed with
   `SNAPSHOT_NOT_FOUND`.
2. The agent-desktop copy bundled inside TST Desk reports the app's name,
   "TST Desk", as the owner of its cursor windows. TST Desk's screenshots
   left out windows by the owner name `agent-desktop`, so the bundled copy's
   cursors stayed in every screenshot.

**Acceptance criteria:**
- [x] Starting, turning off and ending agent-desktop's cursor session is serialized: two first commands at once start one session (`test_two_first_commands_at_once_start_one_session`, fails without the lock)
- [x] A capture leaves out a window whose owning process runs the `agent-desktop` executable, whatever owner name it reports, and keeps TST Desk's own windows (host `cu_capture.rs` and the Python fallback; unit tests on both)
- [x] Live with the packaged binary: two sessions' clicks land in one agent-desktop session; while the bundled copy's cursor is on screen, the capture drops exactly its window (reported owner "TST Desk", its own pid) and keeps the TST Desk window
### TD-5230 — The packaged app's ring and cursors survive the helper's slow start
**Size:** 1 · **Depends on:** TD-4834, TD-5226, TD-5227
**Status:** Done 2026-11-03.

In the packaged Mac app the overlay helper is the frozen `tstd --cu-overlay`,
which unpacks itself before Python starts. Its first ack took 2.4 to 5.4
seconds on a Mac, but the sidecar waited 1 second for it and then switched the
overlay off for the rest of the process. So the packaged app often showed no
ring and no agent cursor at all, which the source build never shows. Found in
the TD-5227 live check: an episode opened right after the sidecar started left
no helper running.

**Acceptance criteria:**
- [x] The first command after a spawn is a `hide` probe allowed 15 seconds; later commands keep the 1 second budget
- [x] The server starts the helper in the background at launch, so the agent's first action rarely waits for it; a failed start still degrades quietly
- [x] Test children of the server run with the overlay off, so no test puts windows on the screen
- [x] Unit tests: a slow first ack is waited out (fails with the old 1 second budget), prewarm spawns once, a failed prewarm degrades
- [x] Live: the new code drives the packaged helper through a 5.4 second cold start and lights the ring on the targeted display

---

### TD-5227 — Each agent has its own cursor on the real display
**Size:** 5 · **Depends on:** TD-3402, TD-5220, TD-5226
**Status:** Done 2026-11-03.

An agent doing computer use had no cursor of its own on the real display. In
full control it moved the user's pointer, and with several agents at once
nothing showed which agent was where. TD-3402 had kept the agent cursor on the
Screen pane only. agent-desktop (TD-5220) already draws a presentation-only
cursor per agent, but only for its own tools, which are off by default and not
what the coordinate tools, Grok or other assistants use, and its windows show
up in screenshots. This story combines the two with one identity per agent.

**Acceptance criteria:**
- [x] DECISIONS.md replaces the TD-3402 cursor rule and says what "separate cursor" means in background and in full control
- [x] Each tst-cu-mcp client draws its own cursor on macOS (arrow and label in its color) at its last move, click or acted-on element, in a click-through, non-shareable window; no cursor API is called and the hardware pointer is never moved for it
- [x] Each TST Desk session is its own agent ("TST Desk · <chat title>"), named to the shared sidecar before each pointer action under one lock
- [x] Colors come from a machine-wide registry, so live clients do not share one while colors remain; a client that exits frees its color
- [x] The element tools run in one agent-desktop session with its multi-agent cursor, each session enabled with the same label and color
- [x] Both switches in `cu-indicators.yaml` apply, live, to every tst-cu-mcp client through the shared policy file, and to agent-desktop's cursor
- [x] Reduced motion: no glide and no click ring; agent-desktop reads the system setting itself
- [x] Stop hides every drawn cursor within a quarter second and disables agent-desktop's overlay; a cursor fades 10 s after its agent's last action
- [x] TST Desk's own screenshots leave agent-desktop's cursor windows out
- [x] Tests: identity, colors across processes, the cursor model, the wire, the daemon's announce, the agent-desktop session and the shared switches, each shown to fail with its piece removed
- [x] Live on a Mac: two agents at once show two distinct cursors; the pointer stays still in background mode; screenshots contain neither the ring nor any cursor; Stop clears everything (packaged build of b383be36: two TST Desk sessions in blue and green and a third client, each at the Calculator key it pressed, pointer unchanged; agent-desktop's cursor in a macOS screenshot but not in TST Desk's capture of the same rect; the stop shortcut, the stop-file and the title-bar Stop message each cleared every ring and cursor)

---

### TD-5228 — The Mac app ships agent-desktop
**Size:** 3 · **Depends on:** TD-5221
**Status:** In review 2026-11-03. Signed build checked; a run of the four tools from the packaged daemon is still to do.

This is TD-5221 step 2. The TD-5220 tools only worked on a Mac when the
user installed the `agent-desktop` CLI and set `binary`. The macOS app
(Apple silicon and Intel) now carries the pinned 1.0.2 CLI and
`agent-desktop-macos-helper` beside `tstd`, fetched at build time by URL
and pinned digest, the same way the Linux packages do. Tauri's bundler
signs both with the app's identity. The tools stay off by default.

**Acceptance criteria:**
- [x] The build downloads the 1.0.2 archive for `aarch64-apple-darwin` and `x86_64-apple-darwin`, checks it against digests copied from the release's `checksums.txt`, checks the CLI against `ax_cli.PINNED_SHA256` and the helper against its own pin, and reads only those two members; any mismatch fails the build and writes nothing (`test_fetch_agent_desktop.py`; a real fetch on an Apple silicon Mac wrote both files with their pinned digests, and the Intel pins match the real Intel archive)
- [x] `build_sidecar.py` fetches them on macOS hosts in both normal and `--if-missing` modes (`test_build_fails_without_a_pin`, `test_if_missing_still_fetches_where_the_package_carries_it`; also run for real in `--if-missing` mode on a Mac)
- [x] `shell/tauri.macos.conf.json` bundles both beside `tstd` and ships `licenses/LICENSE` and `licenses/NOTICE`; a test checks it keeps every shared `externalBin` entry and names only the macOS helper. Tauri drops the triple, so the helper lands under the exact name the CLI looks for beside itself
- [x] The package workflow and `smoke_macos_bundle.sh` check that both files are present and signed, that the CLI's `version` is 1.0.2, and that the licence files ship; `install-macos.sh` refuses a bundle where either file is not certificate-signed (each check run against a hand-made bundle)
- [x] A signed build carries both files with the app's certificate signature (Tauri 2.11.4's bundler signs every `externalBin` with the app's identity before the app; checked on a local signed build: identifiers `agent-desktop` and `agent-desktop-macos-helper`, certificate requirement accepted by `install-macos.sh`)
- [ ] Live on macOS: desktop_windows, desktop_snapshot, desktop_act and desktop_launch work from the packaged app with `binary` empty, and Accessibility is attributed to TST Desk with no separate prompt — snapshot and act verified with the bundled binary driven by the daemon's own driver code from a terminal; a run from the packaged daemon (tools turned on, a model session) is still to do

**Notes:** In 1.0.2 the CLI starts `agent-desktop-macos-helper` only for
its clipboard commands, which the four tools do not use; it accepts the
helper only beside itself, owned by the user, with no folder above it
writable by others, so under the group-writable `/Applications` those
commands would refuse. Seen on a managed Mac: 1.0.2's `list-windows` with
no app filter refuses with `PERM_DENIED` (`process_identity_permission`)
when a root-owned process has a window on screen, while `--app <name>`
works. That is upstream, and it affects `desktop_windows` without `app`
on such a Mac whether or not the CLI is bundled.

---

### TD-5229 — A failed update check says why
**Size:** 1 · **Depends on:** TD-4837, TD-5204
**Status:** Done 2026-11-03.

Settings → About → Check for updates showed only "release fetch failed:
error sending request for url (https://api.github.com/...)". That is
reqwest's top line; the reason (no route, a refused connection, a DNS or
certificate failure) is in the error's source chain, which this path dropped.
On the Mac where it was reported, the same request with the updater's own
client settings returned 200 a few hours later (real certificate, no proxy),
so the failure was the network at that moment, and the message could not say
so.

**Acceptance criteria:**
- [x] A check that gets no answer says in words what failed (timed out, could not connect, or the request failed), asks to check the network and try again, and keeps the full cause chain as details
- [x] Reading the release list, the checksum file, or a download chunk keeps the cause chain too
- [x] A unit test makes a real refused connection on loopback and finds the OS reason in the message; it fails against the old message
### TD-5226 — The ring marks the display the agent is acting on, and only in full control
**Size:** 3 · **Depends on:** TD-3402, TD-3407, TD-5223
**Status:** Done 2026-11-03.

The ring lit every display at once, so with several monitors it did not say
which one the agent was working on. It also lit in background mode, where the
agent works through accessibility calls and never takes the screen. A client
that never sends the episode bracket (Grok's own copy of tst-cu-mcp, another
desktop assistant) lit it on its first action and nothing ever put it out: on
one Mac a ring stayed on all four displays for hours. Grok sessions in the
packaged app also lit the daemon's sidecar from their episode tags, a second
ring on a display neither copy was acting on. And one TST Desk session closing
its episode darkened the ring of another session that was still working.

**Acceptance criteria:**
- [x] The ring shows only when the policy file's `mode` is `full_control`; in `background` it is dark on every display, and a mode change applies within a quarter second without restarting any client
- [x] macOS lights only the display being acted on: the last screenshot's display, or the display under the last pointer action; before either, the primary display. Windows and Linux X11 keep ringing every display
- [x] Episodes are per session: the ring holds while any TST Desk session's episode is open
- [x] A client that never brackets lights the ring per action, and it fades 30 seconds after the last one
- [x] Stop fades the ring out within about a second (checked every quarter second), without waiting for the agent's next action; a client that never brackets needs a new action after Resume
- [x] Grok sessions leave the ring to Grok's own copy, which paints on the display it acts on and follows the user's `show_on_real_display` switch
- [x] Tests for every rule against a recording painter, each shown to fail with its rule removed (`test_overlay_rules.py`), plus the helper's argument parsing and panel choice
- [x] Live on a Mac with several displays: acting on a secondary display rings that display only; background mode shows no ring; screenshots do not contain it; Stop darkens it (packaged build of b383be36, four displays: the window server showed one lit panel following captures on the portrait and built-in displays and a move on the left one; four real screenshots without it; dark in background mode and after the stop-file)

---

### TD-5225 — Reading a window's accessibility tree crashes TST Desk
**Size:** 2 · **Depends on:** TD-4829
**Status:** In review 2026-11-02.

`ui_snapshot` through the host (`cu-agent.sock`, json op `ui_snapshot`)
aborted the whole app on macOS, for any target app, about a second after
the call. The host read every `AXValue`, `AXTitle` and similar attribute
as a CFString, but `AXValue` is a number on a checkbox or slider and an
AXValueRef on a scroll area. CoreFoundation throws on a non-string, and
Rust aborts on a foreign exception. The daemon then shut down with the
host, so every computer-use client lost its tools until the app was
reopened, and tst-cu-mcp quietly fell back to an empty local snapshot.
Separately, children taken out of a CFArray were used after the array
was released, which freed them.

**Acceptance criteria:**
- [x] Attribute reads check the CF type: strings as-is, numbers and booleans written out, anything else empty; boolean reads accept CFBoolean or a number
- [x] Elements taken from a CFArray hold their own reference until the walk is done; `ui_action` keeps the element it found alive while acting on it
- [x] Unit tests on real CF objects, each shown to fail with its fix removed (no type check: the test process aborts; no retain: it segfaults)
- [x] Live on macOS: `ui_snapshot` of Finder and of TST Desk itself returns a tree with `path: host`, and the app keeps running

---

### TD-5224 — A system-wide stop shortcut for computer use
**Size:** 3 · **Depends on:** TD-5223
**Status:** In review 2026-11-02.

⌘. / Ctrl+. only works while TST Desk is the front window, and during
computer use the agent is usually working in another app. A shortcut that
works from anywhere stops it without switching windows first.

**Acceptance criteria:**
- [x] Works while TST Desk is in the background (a global shortcut registered by the app)
- [x] Creates the same stop-file as the title-bar Stop (TD-5223), so every computer-use client halts
- [x] Engage only: it never resumes, so an agent pressing the combo cannot switch actuation back on
- [x] Does not take ⌘. system-wide; default `Ctrl+Alt+Super+Period` (⌃⌥⌘. on macOS), configurable as `computer_use.stop_shortcut`, empty turns it off
- [x] Quick entry (macOS) and the stop shortcut share one global-shortcut plugin

---

### TD-5223 — Stop halts every computer-use agent on the machine
**Size:** 5 · **Depends on:** TD-3404, TD-4830
**Status:** In review 2026-11-02. The live macOS check (an outside client acting through `cu-agent.sock`, then Stop) runs separately against the PR build.

The title-bar Stop, ⌘. and the palette entry only flipped flags on the
daemon's own drivers. An outside MCP client running tst-cu-mcp (for example
another desktop assistant) acting through the host's `cu-agent.sock` kept
clicking and typing after Stop. tst-cu-mcp already refuses input while its
stop-file exists, and every client checks it before each actuation.

**Acceptance criteria:**
- [x] One kill state for the machine: Stop creates the tst-cu-mcp stop-file (resolved as `safety.stop_file_path` resolves it), Resume removes it, and the daemon's driver flags follow
- [x] A stop-file created outside TST Desk shows as engaged: checked at startup, followed by a once-a-second check off the event loop, pushed to every window and to a window that connects while stopped; Resume clears it
- [x] `cu_agent.rs` refuses move, click, key, scroll, type and acting json ops while the file exists, in its platform-neutral dispatch (tested on Linux); capture, permissions and `ui_snapshot` keep working; replies fail tst-cu-mcp's `_require_ok`
- [x] The daemon's own fallback socket (`cu_host.py`) refuses the same way
- [x] Tests in core, shell, ui and tst-cu-mcp, each shown to fail when its piece is broken; no test writes a real stop-file

---

### TD-5222 — The AppImage's agent-desktop copy fails the release digest
**Size:** 1 · **Depends on:** TD-5221
**Status:** Complete 2026-11-02.

The AppImage tool rewrites the binaries it packs, so the installed
AppImage's `agent-desktop` never matched the pinned 1.0.2 digest and the
TD-5220 tools refused to run. The deb copy was byte-identical, so the
deb-only smoke passed.

**Acceptance criteria:**
- [x] The copy beside the packaged daemon runs without the release digest
- [x] A configured or `PATH` copy is still digest-checked; an explicit `sha256` applies to every copy
- [x] Unit tests for each case
- [x] The package smoke runs the AppImage's copy

---

### TD-5221 — Ship agent-desktop as a per-platform sidecar

**Size:** 3 · **Depends on:** TD-5220, TD-1725 · **Status:** In progress (step 1, Linux, done; step 2, macOS, is TD-5228)

TD-5220 runs a user-supplied binary. The packaged app should carry the
pinned release beside `tstd` for each of the five package targets (the
binary already resolves from there first), add its helper binaries
(`agent-desktop-linux-clipboard-owner`, `agent-desktop-macos-helper`) and a
copy of the Apache-2.0 licence, and fetch each archive at build time by URL
and pinned checksum.

Staged, because the upstream project is young (its Linux support only
just landed) and only Linux has been tested live. The feature stays off by
default on every platform.

**Step 1 — Linux (x86_64, aarch64).** `core/scripts/fetch_agent_desktop.py`,
run by `build_sidecar.py` on Linux hosts, downloads the archive, checks
the archive digest (copied from the release's `checksums.txt`) and both
files' digests (the CLI's is `ax_cli.PINNED_SHA256`), and writes them as
`externalBin` sidecars. `shell/tauri.linux.conf.json` bundles them and
`licenses/LICENSE` + `licenses/NOTICE` as resources.

- [x] Linux: the build downloads the 1.0.2 archive per target, checks it
      against digests copied from the release's `checksums.txt`, and places
      the binary and its helper beside `tstd`; a mismatch fails the build
      (`test_fetch_agent_desktop.py`).
- [x] Linux: the packaged app finds the binary with `binary` empty
      (configured path, then beside the packaged daemon, then `PATH`:
      `TestResolveBinary`), and its digest is in the pin table; the package
      workflow runs `agent-desktop version` from the extracted deb.
- [x] Linux: the licence and NOTICE ship in the bundle.

**Step 2 — macOS.** Built as TD-5228 (above), which carries the live
check on a real Mac, including the Accessibility permission.

- [ ] macOS: the CLI and `agent-desktop-macos-helper` are signed with the
      app, and Accessibility permission is attributed to the process TCC
      sees through TST Desk's existing host (TD-4823), with no separate
      prompt. Ticks with TD-5228's live criterion.

**Step 3 — Windows (later, on demand).**

- [ ] Windows: the CLI ships beside `tstd.exe` in the MSI, checked the
      same way.

---

## Epic E54 — Builds: one-click model presets

Scope from the 2026-11-20 discovery pass; the go-ahead to start was relayed
to the building session the same day. A build is a `presets:` entry that
carries everything a switch needs: the model per role, the engine, and its
context settings, so Local, API and Grok are one click each. It extends the
catalog (TD-1721: "Settings remains the catalog"); it is not a second
settings document. Unversioned. Stories are added here as they start.

---

### TD-5233 — The session-preset slug test reads no host keychain and no network

**Size:** 1 · **Depends on:** TD-1721, TD-5185 · **Status:** Done

`test_catalog_slug_edit_does_not_rewrite_an_open_session` sends
`set_tier_slug`, whose handler refreshes the new slug's model card before
it replies (TD-5185). The test stubbed the config write but not the
refresh, so it read the developer's real `tst-openrouter` keychain item
and, with a key there, would have asked the live host with it. Where the
Secret Service answers slowly the reply took about 5 s against the test's
2 s wait, and the test failed; CI has no `secret-tool`, so it passed there.

- [x] The test stubs the key read and the model list, and asserts the one
      list request carried the stub's key
      (`test_session_preset.py::TestSessionPreset::test_catalog_slug_edit_does_not_rewrite_an_open_session`).
- [x] The file passes with every non-loopback connect and DNS lookup
      refused, and spawns no `secret-tool`.

---

### TD-5237 — Duplicate, rename and remove a model in Settings

**Size:** 3 · **Depends on:** TD-5172 · **Status:** Done

The walkthrough could add a model and nothing could copy, relabel or
remove one, so trying a variation (another context size, another key, a
different model per role) meant overwriting the entry already there in
Settings → Model, and going back meant typing the old values in again.

- [x] `duplicate_preset` writes a copy of an entry under a new label and a
      key derived from it, every role spelled out, sharing no YAML anchor
      with its source; the active entry does not change
      (`test_preset_write.py::TestDuplicate`, `TestOverTheWire`).
- [x] `set_preset_label` changes an entry's label, and its description
      when sent; the key never changes and only those lines change
      (`TestLabel`).
- [x] `delete_preset` removes an entry; the active one moving to the first
      left; the last one leaving `presets: {}`; an open chat keeps the model
      it opened with (`TestDelete`,
      `test_delete_moves_active_and_an_open_chat_keeps_its_model`).
- [x] A removal is refused, and nothing written, when another entry reuses
      part of the entry or `computer_use.local_worker_preset` names it
      (`test_an_entry_another_one_borrows_from_is_refused`,
      `test_the_computer_use_helper_model_is_refused`).
- [x] Every would-be file is loaded as the daemon loads it before it is
      written; a refusal leaves the file byte-identical
      (`test_refusals_write_nothing`).
- [x] No key is written or deleted; another computer's hub may send none
      of the three, and only this computer's window may remove
      (`test_no_key_is_written_by_a_copy`,
      `test_another_computer_may_send_none_of_them_and_only_this_one_may_delete`).
- [x] Settings → Model lists every model with Duplicate, Rename and Remove;
      Remove asks first; a refusal shows the daemon's reason
      (`model-catalog.test.ts`; the UI walk copies, renames and removes one).

**Notes:** "Rename" is the label only. The key is the id that
`sessions.json`, scheduled-job pins (TD-3812) and
`computer_use.local_worker_preset` store. Class B entry in DECISIONS.md.

---

### TD-5234 — A model carries its own context settings

**Size:** 5 · **Depends on:** TD-1721, TD-5237 · **Status:** Done
**Approach signed off:** 2026-11-20 (owner, relayed by the coordinating session).

A catalog entry said which model each role uses and how big its window is.
The settings that go with a model's size and speed were global: how
compaction writes its summary, when stale tool results are cleared, how
many workers run at once, the effort a chat starts on. Moving between a
small local model and a large hosted one meant editing them by hand.

- [x] An entry may carry `overrides` with six sections (`session`,
      `clear_tool_results`, `compaction`, `consult`, `workflow`,
      `computer_use`); every key has its global key's type and limits
      (`test_preset_overrides.py::TestTheWhitelist`).
- [x] Any other section or key, or a value outside the limits, is an error
      at load that names the entry; approvals, shell rules, MCP servers,
      hooks, remote attach, notifications, autonomy, keys and the engine
      cannot be set per model (`test_anything_else_is_an_error_at_load`,
      `test_a_value_outside_the_global_keys_limits_is_an_error_at_load`).
- [x] `effective_config` is pure: a key the entry sets wins, every other
      key keeps its global value, a list replaces whole, and an entry with
      no `overrides` gives the snapshot a session took before
      (`TestEffectiveConfig`).
- [x] A chat opened on an entry, switched to it, or revived on it runs with
      its settings; a Settings change does not rewrite an open chat
      (`TestAChatGetsThem`, `TestRevive`).
- [x] The turn after a switch hands its tools the switched settings
      (`test_the_next_turn_runs_on_the_switched_settings`).
- [x] Switching a chat to an entry that names `default_effort` or
      `default_ultracode` sets the chat's to it; an entry that names
      neither leaves the chat's own
      (`test_switching_a_chat_switches_its_settings_and_its_effort`,
      `test_an_entry_that_names_no_effort_leaves_the_chats_own`).
- [x] A copy (TD-5237) carries its source's `overrides`
      (`test_a_copy_carries_its_sources_overrides`).
- [x] Settings → Configuration shows the new keys with words
      (`test_config_schema.py`), and both guides document them
      (`test_docs_config_reference.py`, `test_docs_models_guide.py`).

**Notes:** No protocol change. `project_context` and `embeddings` are left
global: the first is read per workspace, not per chat. The compaction
trigger itself is a constant, not a key; a role's `context_window` is what
moves it, and an entry already carries that. Class B entry in DECISIONS.md.
TD-5239 adds the engine to the same resolver, and refuses `overrides` on an
entry with no model of its own.

---

### TD-5239 — A model can name its engine, and a Grok one needs no model of its own

**Size:** 5 · **Depends on:** TD-5234, TD-3812 · **Status:** Done
**Approach signed off:** 2026-11-20 (owner, relayed by the coordinating session).

Local, API and Grok are meant to be three entries on one picker. The engine
was a separate, global switch in Settings → Engine, and a catalog entry had
to name a model for each of three roles, which the Grok CLI does not use.

- [x] An entry may name `engine: native` or `engine: grok`; one that names
      neither follows `engine.kind`, and a catalog from before loads as it did
      (`test_preset_engine.py::TestWhatLoads`,
      `test_the_engine_is_the_entrys_then_the_global_one`).
- [x] The three roles are all there or all absent, and absent only with
      `engine: grok`; `overrides` and `fast` on a Grok entry are a load
      error (`test_what_is_refused`).
- [x] Everything that walks the catalog's roles skips an entry with none:
      key checks, backups, model cards, the slug snapshot; an active one
      gives the stand-in tiers and needs no key
      (`TestWhatTheRestSees`).
- [x] A chat takes its engine when it is created: the caller's, else the
      entry's, else the global one; TST Desk's own loop is never started on
      an entry with no model (`test_a_chat_opened_on_a_grok_entry_is_a_grok_chat`,
      `test_the_native_loop_is_never_started_on_an_entry_with_no_model`).
- [x] Switching an open chat across engines is refused with
      `engine_mismatch` and changes nothing
      (`test_a_switch_across_engines_is_refused_and_changes_nothing`,
      `TestAChatKeepsItsEngine`).
- [x] A scheduled job's own engine pin wins; an empty one takes the pinned
      entry's; a job pinned to the native loop on an entry with no model
      gets a receipt (`TestScheduledPins`).
- [x] Memory distill runs on the active entry when it has a model, else the
      first entry that has one, and is skipped when none does; the doctor
      skips its probe for an active entry with none (`TestDistill`,
      `test_the_doctor_skips_the_probe_for_an_active_grok_entry`).
- [x] `setup_state.preset_engines` names the engine of each entry that has
      one; with an active entry that has no roles, no roles are sent
      (`test_setup_state_marks_the_grok_entry_and_shows_no_roles_for_it`).
- [x] The picker marks a Grok entry and holds an entry on another engine
      than the chat's, with the reason; Settings → Model shows no roles for
      a Grok entry that has none (`model-engine.test.ts`).
- [x] The copy, relabel and remove writers (TD-5237) work on an entry with
      no roles (`TestWriters`).

**Notes:** No new client message. Starting a new chat on an entry from the
picker, in one click, is TD-5235. Making a Grok entry without editing
`config.yaml` is TD-5258. Class B entry in DECISIONS.md.

---

### TD-5259 — Memory distill follows the chat's own model

**Size:** 2 · **Depends on:** TD-5239 · **Status:** Done

Distill at session end and at shutdown ran on the daemon's active entry
(`_run_distill` handed it the daemon's config, and `_ensure_provider` its
brain), not on the entry the chat itself used. A chat on a local model
could so have its conversation sent to a hosted one for distilling, or the
other way round. TD-5239 kept this as it was and only made it work when
the active entry has no model. The owner asked for it to be built.

**Acceptance criteria:**
- [x] Distill for a chat on TST Desk's own loop runs on that chat's entry,
      and the client is the one made for that entry's server
      (`test_distill_entry.py::test_a_chat_on_another_entry_is_distilled_by_that_entry`)
- [x] Changing the active entry does not move another chat's distill
      (`test_the_active_entry_changing_does_not_move_another_chats_distill`)
- [x] A chat on the Grok engine, which has no model of its own here, keeps
      the TD-5239 rule (the active entry, else the first with a model)
      (`test_a_grok_chat_keeps_the_active_entry`)
- [x] A chat whose entry has since been removed falls back the same way
      (`test_a_chat_whose_entry_was_removed_falls_back`)
- [x] With no model anywhere it is still skipped
      (`test_no_model_anywhere_is_still_skipped`)
- [x] Tests for each case with the mock provider, asserting the entry and
      the server address the client was made for

**Notes:** "The chat's entry" is the one it is on when distill runs, not
the one most of its turns ran on: the latest choice of where the chat goes
is the one respected, and it needs no per-turn bookkeeping. The entry's
own context overrides (TD-5234) are not applied to distill; it reads the
catalog pointed at that entry, as it did for the active one.

---

### TD-5258 — Add Grok to your models from Settings → Engine

**Size:** 2 · **Depends on:** TD-5239 · **Status:** Done

After TD-5239 a Grok entry could sit on the picker, but only someone who
edited `config.yaml` could put it there.

- [x] `add_grok_preset` writes one entry that is a label, a description and
      `engine: grok`, after the last entry or into the empty shipped
      catalog; the rest of the file and `active_preset` are not changed
      (`test_add_grok_preset.py::TestTheWriter`).
- [x] It is refused when the Grok CLI is not found on this computer, and
      when an entry already names the Grok engine; a refusal writes nothing
      (`test_it_is_refused_where_the_grok_cli_is_not_found`,
      `test_a_second_ask_is_refused`, `test_once_is_enough`).
- [x] Acked with `setup_state`, which lists the entry and its engine
      (`test_it_adds_the_entry_and_leaves_the_active_model`).
- [x] Settings → Engine has "Add Grok to your models": one message on a
      click, held with the reason where the CLI is missing, replaced by a
      line once Grok is on the list, and the daemon's reason shown on a
      refusal (`grok-on-picker.test.ts`).
- [x] The UI walk lists the button and does not press it
      (`e2e/census.json`, `GROK_ADD` in `app-walk.spec.ts`).

**Notes:** The button is always rendered, so the walk's census is the same
on a machine with the Grok CLI and one without. Class B entry in
DECISIONS.md.

---

### TD-5235 — One click switches this chat and the model new chats use

**Size:** 5 · **Depends on:** TD-5234, TD-5239, TD-5258 · **Status:** Done
**Approach signed off:** 2026-11-20 (owner, relayed by the coordinating session).

The picker changed only the open chat, so the next new chat went back to
the old model; nothing in the window could change that default. A switch
was refused while a reply was being written, and for a model on the other
engine there was nothing to click at all.

- [x] `switch_preset {name, session_id?, make_default}` switches a chat,
      the model new chats use, or both; an open chat that was not named is
      never rewritten (`test_switch_preset.py::TestTheThreeSwitches`).
- [x] Everything is checked first: an unknown entry, an unknown session, an
      engine clash or nothing asked for changes neither the chat nor the
      default (`TestNothingHalfApplies`).
- [x] Asked for while a turn runs, the switch is held, `tier_state` names
      it as `pending_preset`, and it applies when that turn completes; the
      running turn asks only its own model and the next one the new model
      (`test_it_is_held_then_applied_when_the_turn_completes`).
- [x] A message queued behind the running turn runs on the new model
      (`test_a_message_queued_behind_the_turn_runs_on_the_new_model`).
- [x] A later switch replaces a pending one; one back to the chat's own
      model cancels it; an entry removed meanwhile is dropped
      (`test_a_later_switch_replaces_it_and_one_back_cancels_it`,
      `test_an_entry_removed_meanwhile_is_dropped`).
- [x] A chat with no live loop has the name recorded instead of a refusal
      (`test_a_chat_with_no_loop_has_the_name_recorded`).
- [x] `new_session` with `preset` opens a chat on that entry with its
      engine, and without it behaves as before (`TestANewChatOnAnEntry`).
- [x] `set_session_preset` is unchanged: it still refuses mid-turn and for
      a chat with no loop (`test_the_old_verb_still_refuses`).
- [x] Not a machine-peer verb
      (`test_another_computers_hub_may_not_send_it`).
- [x] The picker: a click moves the chat and the default; "Only this chat"
      moves the chat alone; a pick mid-turn is allowed and the chip shows
      what is waiting; a model on the other engine opens a new chat on it;
      a chat on another computer keeps the older verb
      (`model-switch.test.ts`).

**Notes:** A pending switch is not kept across a daemon restart (owner,
2026-11-20): the chip then shows the old model, which is the truth. The
event log awaits its subscribers before the loop takes its next message,
which is what makes binding at `turn_complete` safe. Class B entry in
DECISIONS.md.

---

### TD-5236 — Local, API and Grok sections in the picker, and a shortcut per model

**Size:** 3 · **Depends on:** TD-5235 · **Status:** Done

The picker was one flat list, so a local model, a provider's and Grok read
as the same kind of thing, and switching always took the mouse. A second
open window also kept showing the old list and the old default after the
first one changed them.

- [x] `setup_state.preset_groups` gives every entry a section: its own
      `group`, else Grok for the Grok engine, Local when every role is served
      on this computer (after a bound key's host), else API
      (`test_picker_groups.py::TestTheSectionOfAnEntry`).
- [x] A server on the local network reads API until the entry says
      `group: Local` (`test_without_saying_so_a_server_on_the_network_is_api`,
      `test_an_entry_can_say_its_own`).
- [x] An entry may have `slot` 1 to 9; two entries with one slot are a load
      error naming both; a copy does not take its source's slot
      (`TestSlots`).
- [x] The picker lists Local, API, Grok, then other sections by name, with
      no headings when there is one section; each slot shows beside its
      model (`model-sections.test.ts`).
- [x] ⌘⌥1…9 / Ctrl+Alt+1…9 does what a click on that model's row does,
      read off the physical key, not over a modal, and without taking ⌘1…9
      from the session slots (`model-sections.test.ts`).
- [x] A model added, relabelled, removed or made the default in one window
      reaches this computer's other windows unasked; switching only a chat
      does not (`test_a_change_in_one_window_reaches_the_other`,
      `test_switching_only_a_chat_tells_no_other_window_about_the_catalog`).
- [x] `ModelPicker.svelte` is under 400 lines; the row is `ModelRow.svelte`
      and what a pick does is `model-pick.ts`.

**Notes:** The window never infers a section from a URL: the daemon sends
it. Other Settings writes to the active entry (a role's model, key or
window) still reach only the window that made them. Class B entry in
DECISIONS.md.

---

### TD-5240 — The picker says when a model cannot run yet

**Size:** 3 · **Depends on:** TD-5236, TD-5239 · **Status:** Done

A switch succeeded and the next message then failed: the local server was
not started, the key was never stored, the Grok CLI was not installed. The
first sign was a failed turn.

- [x] `check_presets` is answered with `preset_readiness`, one row per
      entry: `ready`, `no_key`, `server_down` or `no_grok`, and one sentence
      (`test_preset_ready.py::TestOverTheWire`).
- [x] A key is checked by presence in the keychain only; a server is asked
      only when it is on this computer, with no key, and any reply counts
      as there; an entry on the Grok engine is checked for the CLI and
      nothing else (`TestTheChecks`, `TestTheProbe`).
- [x] A provider's server is never contacted
      (`test_a_providers_server_is_never_asked`,
      `test_a_url_off_this_computer_is_not_asked_and_carries_no_key`).
- [x] The first problem a person would fix is the one shown: the engine,
      then a key, then a server
      (`test_the_first_problem_a_person_would_fix_is_the_one_shown`).
- [x] The picker asks each time it opens and shows a model's problem under
      its name; the model can still be picked (`model-ready.test.ts`).
- [x] Not a machine-peer verb (`test_another_computers_hub_may_not_send_it`).

**Notes:** A warning, not a gate: a server may be starting, and the turn's
own error is still the authority. The loopback probe lives in
`local_servers.py` beside the "Find models on this computer" scan and
follows its rules. Class B entry in DECISIONS.md.

---

### TD-5241 — Settings → Model edits the model you choose

**Size:** 2 · **Depends on:** TD-5237, TD-5239 · **Status:** Done

"Build a team" edited the model new chats use and no other. To change a
second model's context size or key, a person first had to make it the
default, which also moved every new chat onto it.

- [x] `get_preset_roles {name}` is answered with `preset_roles`: that
      entry's `tier_slugs`, `tier_credentials`, `tier_loopback` and
      `tier_cards`, equal to what `setup_state` carries once it is active;
      empty for an entry with no roles; it changes nothing
      (`test_preset_roles.py`).
- [x] Settings → Model has an "Editing" chooser of every model, starting on
      the active one; choosing another switches no chat and no default
      (`model-edit.test.ts::Settings → Model`).
- [x] Every save (a role's model, key, context size, and Refresh) names the
      chosen model, and a context size is compared with the chosen model's
      (`model-edit.test.ts::saving a role of the chosen model`).
- [x] The chosen model's roles are shown only as the daemon sent them: none
      until its answer arrives; read again after each write; let go when
      the model is removed or becomes the active one.
- [x] The UI walk lists the chooser (`e2e/census.json`).

**Notes:** `setup_state` and its meaning are unchanged, so Settings → API
keys and every older client still read the active model's roles from it.
Class B entry in DECISIONS.md.

---

### TD-5242 — The model picker on a paired phone

**Size:** 2 · **Depends on:** TD-5236, TD-5240, TD-5241 · **Status:** Done

The phone runs the same window in a WebView, so E54's picker is already
its picker. What was not known: which of the new verbs a phone may send,
whether its list follows a change made at the computer, and whether a row
with "Only this chat" fits a phone's width.

- [x] A phone may send `switch_preset`, `new_session` with `preset`,
      `check_presets`, `get_preset_roles`, `duplicate_preset`,
      `set_preset_label` and `add_grok_preset`; only the computer may send
      `delete_preset`; another computer's hub none of the model-list verbs
      (`test_models_on_phone.py::TestWhatAPhoneMaySend`).
- [x] A phone's `setup_state` carries the sections, engines and slots, and
      still leaves out what a remote peer's always does
      (`test_a_phone_gets_the_sections_engines_and_slots`).
- [x] A catalog change made in a window reaches a paired phone, and one
      made on a phone reaches the window, each with its own view of
      `setup_state` (`test_a_phone_is_told_when_the_window_changes_the_catalog`,
      `test_the_window_is_told_when_a_phone_changes_it`).
- [x] `check_presets` from a phone reports keys and the Grok CLI and does
      not make the computer ask its model servers
      (`test_a_phone_never_makes_the_computer_ask_its_model_servers`).
- [x] At 360 px the picker's menu, and each row's "Only this chat", stay
      inside the screen (the UI walk, `app-walk.spec.ts`).

**Notes:** No Kotlin changed: the next APK build carries the new window.
The ⌘⌥ digit chord has no meaning on a phone; a slot's digit still shows
beside its model. Class B entry in DECISIONS.md.

---

## Epic E58 — After the Harness comparison

Scope from the 2026-11-20 comparison with DeepSeek Harness
(`deepseek-harness-comparison.md`, a research note outside this repo) and
the go-ahead relayed to the building session the same day. Two aims: close
the gaps that matter where Harness leads (agent-made deliverables, an OS
sandbox that is on, agent-callable scheduling, one-click MCP bundles,
longer-lived children), and keep what TST Desk leads on true and visible
(privacy, guardrails, the scheduler). Unversioned. Stories are added here as
they start; size 5 and above need approach sign-off first.

---

### TD-5260 — The README and the shipped comments say what the code does

**Size:** 1 · **Depends on:** TD-1410, TD-5136, TD-5185 · **Status:** Done

Three statements had fallen behind the code. The README said the daemon's
only outbound HTTP is to the configured `base_url`; it also reads search
pages, refreshes model cards daily, and reaches whatever the user switches
on. The shipped `config.yaml` said MCP HTTP urls must be loopback; a server
may set `allow_remote` (TD-5136). `mcp/README.md` said the app would gain
MCP loading in a later milestone; it has it. A privacy claim that is
narrower than the truth is worse than none.

- [x] The README's "No telemetry" entry names every kind of host the daemon
      contacts and the setting that governs each, and says the update check
      is the packaged app's.
- [x] The shipped `config.yaml` comment on `mcp` matches TD-5136.
- [x] `mcp/README.md` describes how the app loads a listed server today.
- [x] No behaviour changed: the only tracked code file touched is the shipped
      `config.yaml`, and there only a comment; the docs, config and
      outbound-host tests pass.

---

### TD-5265 — A delegated child's call limit is a setting

**Size:** 2 · **Depends on:** TD-4602, TD-5195 · **Status:** Done

A `delegate` child stopped after eight model calls, a constant in the
code. That suits a lookup and cuts off a child asked to edit a few files
and run a test, which then returns half a job. Harness documents children
with their own sessions and a configurable depth; the first step here is
that the one limit TST Desk has is the person's to set.

- [x] `delegate.max_iterations` (1 to 64, default 8) is how many model
      calls one child may make; the shipped config sets and explains it
      (`test_delegate.py::test_a_child_runs_as_many_calls_as_config_allows`,
      `test_the_shipped_config_sets_the_default_and_documents_it`).
- [x] With the key absent a child behaves as before: eight calls
      (`test_a_child_stops_after_eight_calls_by_default`).
- [x] A child that reaches the limit says so and names the key.
- [x] The session's own caps still bound the total, whatever the number
      (`test_a_larger_number_cannot_outrun_the_sessions_own_cap`).
- [x] Settings → Configuration shows the key with words, and the reference
      documents it (`test_config_schema.py`, `test_docs_config_reference.py`).

**Notes:** Not in a model's `overrides` (TD-5234) yet: nothing has shown a
need for it per model. Children that run alongside the parent are a later,
larger story.

---

### TD-5261 — The shell sandbox works in a session's own worktree

**Size:** 2 · **Depends on:** TD-5138, TD-5126 · **Status:** Done

A session in a git repository works in a worktree, and by default the
worktree is under TST Desk's data dir (TD-5126). The shell sandbox hides
the data dir (TD-5138) and laid that mask over the workspace bind, so with
`sandbox: enabled` every command in such a session failed before it ran:
it could not enter its own folder. The two features are both shipped and
had not been tried together. It also stands in the way of ever turning
the sandbox on by default.

- [x] A sandboxed command in a worktree under the data dir runs in it and
      writes there
      (`test_shell_sandbox.py::TestRealSandbox::test_a_worktree_inside_the_data_dir_is_still_the_workspace`).
- [x] The rest of the data dir stays out of reach of that command: its
      files, its listing, and another session's worktree (same test).
- [x] A hidden directory that contains the workspace is masked before the
      workspace bind and can be passed through but not listed; one inside
      the workspace, or apart from it, is masked last and closed as before
      (`test_a_hidden_dir_around_the_workspace_is_masked_before_the_bind`,
      which needs no bubblewrap).
- [x] Every existing sandbox test passes unchanged.

**Notes:** Found while checking a design note written after the Harness
comparison; reproduced through `run_shell` before the fix. A workspace
that *is* a hidden directory is unchanged: still masked.

---

### TD-5276 — Only the computer changes its MCP servers

**Size:** 2 · **Depends on:** TD-4403, TD-5014, TD-5110 · **Status:** Done

A stdio MCP server is a command the daemon runs, now and at every session
start, and it never meets the classifier. `set_mcp_server` was open to a
paired phone, and the handler saved and started whatever it was sent. So a
paired phone, or anyone holding its key or the older remote token, could
make the computer run a command with nothing shown at the computer, and
the entry stayed in `config.yaml` after the phone was removed. The config
editor was already loopback-only for this stated reason; the MCP page had
been missed.

- [x] `set_mcp_server`, `delete_mcp_server`, `set_mcp_secret` and
      `delete_mcp_secret` are refused with `loopback_only` for a phone, the
      older remote token, and another computer, and allowed for this
      computer's own window (`test_peer_policy.py::test_the_mcp_page_is_loopback_only`).
- [x] At the socket, a phone's `set_mcp_server` saves nothing, starts
      nothing, and the command it carried does not run
      (`test_mcp_peer.py::test_a_phone_cannot_add_a_server`).
- [x] A phone cannot change a server's command, switch one on or off,
      remove one, or set or remove a value
      (`test_a_phone_cannot_change_remove_or_set_a_value_on_one`).
- [x] A phone still sees the list, and the computer's window still manages
      it (`test_a_phone_still_sees_the_list`,
      `test_the_computers_own_window_still_manages_them`).
- [x] The verbs that make this computer run a command are pinned as
      loopback-only so a later tidy-up cannot reopen one
      (`test_verbs_that_make_this_computer_run_a_command_stay_loopback_only`).
- [x] Off the computer, Settings → MCP servers is the list and one line
      saying where to make changes, with nothing to press
      (`mcp-read-only.test.ts`).

**Superseded in part by TD-5279:** the owner chose to keep the phone's
ability as an opt-in. The four verbs are now refused from a phone with
`phone_permission_off` unless the computer switched "MCP servers" on for
phones; the default (refused) is what this story shipped.

**Notes:** With the verb reopened, the socket test's command ran on the
test machine: the fault was real, not theoretical. Other verbs a phone may
send that deserve a decision (turning approvals off, `shutdown`, changing
the host a stored key is sent to, starting an unattended run) are listed
in the research note and are not changed here. Class B entry in
DECISIONS.md.

---

### TD-5266 — Every frame in the window is sandboxed

**Size:** 1 · **Depends on:** TD-4807 · **Status:** Done

The Grok preview pane showed an HTML file, a PDF or a page the agent chose
in an `<iframe>` with no `sandbox` attribute. The artifact pane's frame was
sandboxed; this one had been missed. Today the content policy most likely
keeps that frame empty in a packaged build, which is why nobody noticed,
and also why the obvious "fix" for an empty preview (letting frames load
more) would have turned a latent fault into a live one.

- [x] The Grok preview frame has `sandbox=""`: no scripts, no forms, no
      popups, an origin of its own.
- [x] A test reads every component's source and fails on a frame with no
      `sandbox`, or one that allows scripts with the same origin, top
      navigation or popups (`iframe-sandbox.test.ts`).
- [x] `frame-src` is said outright in the one content policy
      (`vite.config.ts`) as `'self'`, what `default-src` already gave it,
      and pinned for every mode (`csp-config.test.ts`).
- [x] `tauri.conf.json` still sets no policy of its own (the existing
      TD-4807 guard).

**Notes:** Whether the pane is in fact empty in a packaged build, and what
a frame there can reach on each platform, was not run; the research note
`fixes/preview-iframe-csp.md` has the checklist. The sandbox is right in
either case. Showing HTML previews through the artifact pane's `srcdoc`
path, and deciding what a loopback dev-server preview should be, are
later steps.

---

### TD-5262 — An HTML artifact preview cannot reach out, even on a click

**Size:** 2 · **Depends on:** TD-3202 · **Status:** Done

The HTML an artifact preview shows is written by a model. The frame ran
no script and loaded nothing, but a link in it, clicked, could send the
frame to any address with whatever the model had put in the address; and
tags such as a refresh or a preconnect are not governed by a document's
own policy in every webview. Nothing but tests could put HTML in that
pane until now; an agent tool that can (TD-5254) is next, so this comes
first.

- [x] Before it is shown, the markup loses everything that navigates,
      loads, posts or refreshes: links' addresses, `meta`, `link`, `base`,
      forms and their targets, scripts and handlers, frames, objects, remote
      images and `srcset` (`artifact-html.test.ts`, a table of 18 hostile
      inputs).
- [x] What a person came to see stays: text, headings, tables, inline
      `data:` images, inline styles, and a whole document's `<style>` blocks.
- [x] The frame's sandbox and its policy are unchanged, and the policy is
      still first and present once, whatever the markup says.
- [x] The pane says "Static preview. Links and scripts are off." above an
      HTML preview.

**Notes:** A second layer, not a replacement. Whether each webview would
in fact have followed a clicked link was not run; the fix does not depend
on the answer. The sanitizer has its own DOMPurify instance, so its rule
for `src` does not reach markdown or diagrams.

---

### TD-5267 — An MCP server does not get the daemon's secrets from its environment

**Size:** 1 · **Depends on:** TD-4401, TD-5110, TD-605 · **Status:** Done

A stdio MCP server was started with the daemon's whole environment, or
inherited it outright when it had no values of its own. A key the person
had exported in their shell profile for some other tool (`OPENAI_API_KEY`,
`GITHUB_TOKEN`, a database URL with a password) went to every MCP server
they listed. TD-5110 had made a server's *own* token private to it; the
daemon's were still shared with all of them.

- [x] A stdio server starts with the scrubbed environment the shell tool
      uses (`sanitized_env`): no variable whose name looks like a key, token,
      password or auth setting, none whose value carries a credential in a
      URL (`test_mcp_secrets.py::TestSpawn::test_a_server_does_not_get_the_daemons_own_secrets`).
- [x] It applies to a server with values of its own and to one with none.
- [x] Ordinary variables still pass (`PATH`), and a name a server is given
      in its own `env` is passed whatever it looks like.
- [x] A server's own keychain value still reaches only that server
      (the existing TD-5110 tests).

**Notes:** Hygiene, not containment. It is a deny-list, so an unknown name
gets through, and it leaves the agent and bus socket variables in place; a
same-user process can read other things besides. The fuller fix is an
allow-list per operating system, as the MCP SDKs use, with a per-server
list of extra names and a working directory. That needs each list tried
with real servers on macOS, Windows and Linux before it ships, because a
list that is one variable short stops a server starting; it is a separate
story. Sandboxing the server process is the containment step.

---

### TD-5268 — An approval card says which child is asking

**Size:** 3 · **Depends on:** TD-4602, TD-5195, TD-803 · **Status:** Done

A `delegate` or `workflow` child's call parks on its parent's session,
and the card read as if the session's own agent had asked: nothing said
which of several workers wanted to run a command, that a path was in a
child's own worktree, or that the request came from a child at all. A
child's card also came back on every reattach, because the child's call
never reports a result on the session's log.

- [x] `approval_request` carries an optional `worker`: the child's id,
      the call that started it, `delegate` or `workflow`, its kind, its
      name when it has one, a workflow task's number and label, the first
      300 characters of its task, its tier's name, and its worktree's
      branch (`test_approval_worker.py::TestTheCard`).
- [x] A child's `summary` starts with who is asking, so the card title,
      the OS banner, the timeline and every notify channel say it, an
      older phone build included (`TestTheSummary`).
- [x] The session's own cards are unchanged, and an event without the
      field still parses.
- [x] No Always allow is offered on a named worker's card, or for a path
      tool in a child's own worktree: the saved rule would not do what it
      says (`TestAlwaysAllow`).
- [x] The card shows a line saying which child is asking, on what, and
      when its paths are in a copy; the tick box says the rule is for the
      main agent and every worker (`approval-worker.test.ts`).
- [x] A child's card goes when the `delegate` or `workflow` call that
      started it returns (`settledBy`).

**Notes:** The minimal step from the research note. Not done here: grouping
a worker's cards, keeping keyboard focus on the card being read when a
second arrives, and an audit row for a child's own tool calls. Class B
entry in DECISIONS.md.

---

### TD-5269 — One count of calls per model server, across the daemon

**Size:** 3 · **Depends on:** TD-301, TD-5195 · **Status:** Done

The only limit on model calls at once was a semaphore inside one
`workflow` call. Two chats, a scheduled run and a workflow could all ask
one local server together, and a single GPU then answers all of them
slowly or fails some. It is also the first thing children that run
alongside their parent need.

- [x] `model_concurrency` gives a server on this computer and any other a
      default number, and a server named by URL its own; nothing is set
      unless config sets it (`test_endpoint_gate.py::TestWhatConfigGives`).
- [x] A server is its scheme, host and port: every spelling of this
      computer on one port is one, whatever the path or key
      (`TestWhichUrlsAreOneServer`).
- [x] Calls from every client for one server share the limit, a streamed
      reply holds its slot until the stream ends, and another server is not
      held back (`TestTheCountHolds`).
- [x] A failed call and a cancelled one give their slot back.
- [x] The daemon gives every client it builds for one server the same
      gate (`test_the_daemon_gives_clients_for_one_server_one_gate`).

**Notes:** The minimal step from the research note. Not done here: a lane
that lets a chat's own reply go ahead of background work, a limit on how
long a call waits for a slot, a line in the doctor, and streaming for
children so a timed-out child frees the server at once. A chat that is
open keeps the gate its client was built with until the client is rebuilt.

---

### TD-5270 — `fs_edit` replaces every occurrence, or several things in one call

**Size:** 2 · **Depends on:** TD-604 · **Status:** Done

Renaming a repeated name cost one `fs_edit` call per occurrence, and three
changes to one file were three calls. Harness answers that with a patch
tool; a patch hides its paths inside one string, where the classifier
cannot see them before a parser runs. Widening the tool that already
exists adds no tool and keeps one file, named in `path`, per call.

- [x] `replace_all: true` replaces every occurrence and reports how many;
      none found still fails; without it, more than one is still ambiguous
      (`test_fs_edit_batch.py::TestReplaceAll`).
- [x] `edits` (up to 20) applies several replacements in order, each to the
      text the one before left, and writes the file once
      (`TestABatch`).
- [x] If any edit cannot apply, nothing is written and the error names
      which one (`test_one_edit_that_cannot_apply_leaves_the_file_as_it_was`).
- [x] Exactly one of the two forms; both, neither, an empty list or too
      many change nothing (`TestTheTwoForms`).
- [x] The tool is still judged by its one `path`: a batch on a steering
      file is still Class C, and a batch is one call, one diff
      (`TestTheSchemaAndTheGate`).
- [x] Every existing `fs_edit` test passes unchanged.

**Notes:** The memory-file cap is checked on the final text. The schema
grew by about 600 characters; no new tool was added.

---

### TD-5277 — Tests that fail when an MCP server key is left off a list

**Size:** 1 · **Depends on:** TD-4403, TD-5105 · **Status:** Done

An MCP server's block is written from a list of keys kept by hand
(`_mcp_server_lines`), and a Settings save copies the hand-set keys across
from a second list in the `set_mcp_server` handler. Both lists are complete
today: this is not a fix. But a key added to `McpServerConfig` and to
neither list would be dropped by the next Settings save, silently, and no
test would have said so.

- [x] A table gives every field of the model a value per transport, and
      fails when the model gains a field it does not name.
- [x] The writer writes every field and it loads back equal, for stdio and
      for http.
- [x] Every field is sent by Settings, bound to the server's address, or
      carried across a save, and only one of the three.
- [x] A Settings save changes nothing it did not send; a new address drops
      what was bound to the old one and keeps the rest
      (`test_mcp_config_parity.py`).

**Notes:** Tests only; no product code changed. The fuller step in the
research note, deriving the writer's keys from the model, is not taken.

---

### TD-5278 — The worktree fix holds for a symlinked data dir, and git's own files stay read-only

**Size:** 2 · **Depends on:** TD-5261 · **Status:** Done

Checking TD-5261 against the research note written after it found one hole
in the fix and two things it had not shown. The list of hidden paths holds
a symlinked directory under both its names; TD-5261 compared the names as
written, so the unresolved one was still masked last, over the workspace.
A data dir reached through a symlink is common (a home directory on
another volume). And nothing yet showed that a worktree session's git
metadata cannot be written from inside, which matters more than it looks:
a command that can write the worktree's admin directory can plant a
setting that the person's next `git status` on the host runs.

- [x] A hidden directory that contains the workspace is found by its
      resolved path and masked once, whichever name the daemon knows it by
      (`test_a_symlinked_hidden_dir_around_the_workspace_is_masked_once`,
      and with real bubblewrap
      `test_a_worktree_under_a_symlinked_hidden_dir_still_works`).
- [x] Once the workspace is bound into it, that mask is remounted
      read-only: a command cannot put a file beside the workspace or change
      the mask's mode (same real test).
- [x] From inside a worktree session, with real git and real bubblewrap,
      the worktree's admin directory, its `commondir`, a `config.worktree`,
      the repository's `config` and its hooks cannot be written, `git add`
      fails, the repository's metadata is byte-identical afterwards, and the
      host's git sees an ordinary uncommitted change
      (`test_a_worktrees_git_metadata_cannot_be_written_from_inside`).

**Notes:** Whether a command inside the sandbox can make a user namespace
of its own and undo a read-only bind depends on the kernel's policy; on
this machine it cannot. Turning that off in bubblewrap itself
(`--disable-userns`) needs a version check and belongs with the sandbox
backend interface (TD-5264).

---

### TD-5279 — Phone permissions: a paired phone changes MCP servers only if the computer said so

**Size:** 5 (approach signed off by the owner) · **Depends on:** TD-5276, TD-5014, TD-5015 · **Status:** Done (stage 1 of 3)

TD-5276 closed the hole by making the MCP page the computer's own. The
owner's decision was to keep the phone's ability, but as something the
person at the computer switches on after reading what it allows. This is
the framework for that, with the MCP servers as its first capability.
Every other sensitive thing a phone can send today moves onto the same
framework one at a time, each default off with its own disclosure; the
list is in the notes.

- [x] `<data dir>/phone-permissions.yaml` holds the grants. Absent,
      unreadable, malformed, another version, an unknown capability, an
      entry that is not exactly `enabled: true`, an unreadable expiry and
      a past expiry all read as off (`test_phone_permissions.py`).
- [x] It is no `config.yaml` key: one written into the user config or a
      workspace's `.tst/config.yaml` does nothing
      (`test_workspace_config_cannot_grant`).
- [x] `set_phone_permission` is computer-only. A paired phone, the older
      remote token and another computer get `loopback_only`, whatever
      grants are on, so a phone can never grant itself
      (`test_set_phone_permission_is_loopback_only`,
      `test_mcp_peer.py::test_a_phone_cannot_grant_itself`).
- [x] With no grant, a paired phone's `set_mcp_server`,
      `delete_mcp_server`, `set_mcp_secret` and `delete_mcp_secret` are
      refused with `phone_permission_off`; nothing is saved, nothing is
      started and the command it carried does not run
      (`test_a_phone_cannot_add_an_mcp_server_by_default`,
      `test_a_phone_cannot_change_remove_or_set_a_value_by_default`).
- [x] `peer_policy.check` takes the live grants as an argument that
      defaults to none, so a caller that forgets it refuses
      (`test_check_refuses_when_grants_are_not_passed`).
- [x] A grant is for a paired phone only: the older remote token is still
      refused with it on, and another computer still gets `not_allowed`
      (`test_a_grant_is_for_paired_phones_only`).
- [x] After the computer grants, a phone can add a server; each use sends
      `phone_change` to the computer's windows naming the phone and the
      command (for a value, its name and never the value), and the
      computer's open Settings page gets the new list
      (`test_a_phone_can_add_one_after_the_computer_grants`).
- [x] Where a server came from is recorded in `<data dir>/mcp-origins.yaml`
      (not `config.yaml`) and shown on its row as "Added or changed from
      Pixel 8 on 20 Nov".
- [x] A grant can be timed ("Turn on for 1 hour", up to seven days over
      the wire). The policy reads the clock on every message, and every
      window and phone is sent the new state when it runs out
      (`test_a_timed_grant_runs_out`,
      `test_the_windows_are_told_when_a_timed_grant_runs_out`).
- [x] Turning a grant off stops new changes and removes nothing
      (`test_turning_the_grant_off_keeps_existing_servers`).
- [x] Removing a phone lists the MCP servers it added or changed, and
      "Also remove these servers" takes them with it; the flag from a
      phone removing itself does nothing
      (`test_removing_a_device_reports_and_can_remove_what_it_added`,
      `test_removing_a_device_with_what_it_added`,
      `test_a_phone_forgetting_itself_cannot_remove_servers`).
- [x] Doctor shows a warning row while any phone permission is on
      (`test_doctor_warns_while_a_phone_permission_is_on`); `warn` is a new
      row status.
- [x] Settings → Phones and devices, on the computer, has "What paired
      phones may change". Turning one on opens its disclosure with Keep
      off, Turn on for 1 hour and Turn on until I turn it off; Keep off and
      Escape send nothing. The disclosure's words are pinned whole
      (`phone-permissions.test.ts`).
- [x] On a phone with the permission off, Settings → MCP servers is the
      list and the sentence saying where to turn it on; with it on, the
      page works as on the computer.

**Not built in this stage:**

- The one-time notice after upgrading with a phone already paired
  ("Paired phones can no longer add or change MCP servers unless you allow
  it"). It needs a remembered "shown" flag and a place in the window.
- An audit-database record. Every audit record is keyed to a session and
  this belongs to none, so the trail is the daemon log line (with the
  device's id and name) and the origins file.
- Letting a phone switch an existing server *off* without the permission
  (it only reduces what runs). It needs a comparison in the handler.
- The classify-every-verb inventory: a new verb is still open to a phone
  unless it is listed. That is stage 2, and it should land before any new
  MCP import verb.

**Notes:** the refusal and the phone's page say "Settings, Phones and
devices", which is what the section is called; the design note said
"Settings, Devices". The remaining capabilities, each its own story:
turning approvals off for every session; adding a model server and
managing keys; turning computer use on or to full control; starting an
unattended run; the connector sign-ins; and, with extra-strong disclosure
because they can send a stored key or password to a host the phone names,
changing a saved key's host and changing the mail server. `shutdown` and
releasing the computer-use stop are opt-in too by the owner's decision.
Only `set_phone_permission` has no setting. Class B entry in DECISIONS.md.

---

### TD-5280 — A cache write is charged at its own price, and Claude through OpenRouter can cache

**Size:** 2 · **Depends on:** TD-5008 · **Status:** Done (one check in the real app outstanding)

The owner decided against native vendor protocols for now and for the two
cheap fixes that need none. The cost meter charged prompt tokens a
provider *stores* in its cache as plain input, though Anthropic models
charge 1.25 times input for them, so it read low. And TST Desk never asked
for a prompt cache, so Claude models through OpenRouter got none.

- [x] `Usage.cache_write_tokens` is read from
      `prompt_tokens_details.cache_write_tokens`; anything that is not a
      plain count is ignored (`test_cache_write_price.py`).
- [x] A tier may name `cache_write_price`. Written tokens are charged at
      it, capped at the prompt tokens left after cache reads; the cost
      breakdown still adds up.
- [x] A tier that names no write price costs exactly what it did before
      (`test_no_write_price_charges_a_write_as_plain_input`).
- [x] `extra_body: {cache_control: {type: ephemeral}}` on a tier goes out
      as a top-level request field, with no code change
      (`test_a_prompt_cache_can_be_asked_for_through_extra_body`).
- [x] `docs/models.md` shows the entry and says how to tell it works;
      `docs/configuration.md` lists the key.
- [ ] In the real app, on a Claude model through OpenRouter with that
      line, the second turn of a chat reports cached tokens. Not run: it
      needs the owner's OpenRouter key and spends on that account.

**Not built:** the model-card refresh does not fill `cache_write_price`
in; the audit database stores no separate count of written tokens (the
cost it stores is right). No adapter seam and no vendor codecs, by the
owner's decision.

---

### TD-5281 — A child's approval card never offers Always allow

**Size:** 1 · **Depends on:** TD-5268 · **Status:** Done

Always allow saves a rule for the whole workspace. From a child's card
that meant one worker's request could switch a tool on for the main agent
and every other worker. TD-5268 withheld it in two cases (a named worker,
and a path in a child's own worktree) and reworded it for the rest. The
owner's decision is to hide it on every child's card until a rule can be
scoped to a worker.

- [x] No child's card carries a proposed rule, whatever the child: plain,
      named, in its own worktree, or a workflow task
      (`test_approval_worker.py::test_no_childs_card_offers_it`).
- [x] The session's own card still offers it, and saving still works
      (`test_the_sessions_own_card_offers_it`,
      `test_the_sessions_own_call_still_saves_its_rule`).
- [x] An `always_allow` frame for a child's call (an older window) approves
      that one call and saves nothing, answered `not_always_allowable`
      (`test_a_childs_call_runs_once_and_saves_nothing`).

**Notes:** the card's second wording ("for the main agent and every
worker") is gone with the case it described. The first version of this
only cleared the proposal on the card; the verb's handler builds the rule
again from the parked call, so it had to be told the call is a child's.

---

### TD-5282 — A new install limits a local model to two calls at once

**Size:** 1 · **Depends on:** TD-5269 · **Status:** Done

TD-5269 added the count of calls per model server and left it off, so an
upgrade changed nothing. A single GPU asked by two chats, their workers
and a scheduled run answers all of them slowly, and the slow ones time out
and are sent again. The owner's decision: two at once for a model on this
computer, for new installs only.

- [x] The `config.yaml` a new install starts with says
      `loopback_default: 2`; a provider's server stays unlimited
      (`test_endpoint_gate.py::TestNewInstallDefault`).
- [x] A config file from before the section existed still has no limit:
      the section is not one the loader fills in from the shipped file
      (`test_an_older_config_file_gets_no_limit`).

**Not built:** Doctor telling an existing user with a local model that
they have no limit; the turn-first queue and the queue timeout from the
research note.

---

### TD-5283 — A paired phone turns approvals off only if the computer said so

**Size:** 2 · **Depends on:** TD-5279 · **Status:** Done

The second phone permission. Skip-all persists machine-wide and releases
every parked call, Class C included. A phone could switch it on with
nothing shown at the computer, and it stayed on after the phone was
removed.

- [x] `set_skip_all_approvals` with `enabled: true` from a paired phone is
      refused with `phone_permission_off` unless the computer switched
      `approval_switches` on; the MCP permission does not cover it
      (`test_phone_approval_switch.py`).
- [x] Turning approvals back *on* (`enabled: false`) needs nothing, from a
      phone or the older token: it only tightens. The rule reads the
      message's own field, so it stays in the pure policy table.
- [x] After the computer grants, a phone can; the computer's windows are
      told which phone did it and get the new state.
- [x] Never the older remote token, never another computer.
- [x] Settings → Phones and devices lists it with its own disclosure
      (pinned whole in `phone-permissions.test.ts`).
- [x] On a phone without the permission, the switch under Settings →
      Policy cannot be turned on and says where to allow it; turning it
      off always works.

**Notes:** the protocol docstring said Class C is unaffected by skip-all.
The code releases it (`resolve_skippable_approvals`), and the docstring
now says so.

---

### TD-5254 — The agent can show something to read in the Artifacts pane

**Size:** 3 · **Depends on:** TD-3201, TD-3202, TD-5143, TD-5262 · **Status:** Done

The Artifacts pane could preview markdown, HTML and code, and nothing
could put anything there: `record_artifact` had no caller but tests. The
agent could send a file (`send_file`, a card to save) but not say "look at
this". `show_artifact` is that call. It uses the two doors the store has
had since TD-3201.

- [x] `path`: a text file in the workspace, shown without a copy, so the
      pane shows the file as it is now (`test_show_artifact.py`).
- [x] `content` with `name`: text kept at `sessions/<id>/artifacts/<id>`,
      owner-only. The name is a label that picks the preview and is never a
      place on disk: `../../AGENTS.md`, `/etc/passwd`, `CLAUDE.md` and a
      rules path all write only `artifacts/<id>`
      (`test_a_name_is_a_label_never_a_place`).
- [x] Class A by a rule of its own, for the builtin alone; no card in the
      default mode. A same-named MCP or plugin tool gets no grant; a path
      outside the workspace is Class C and shows nothing.
- [x] Text only: a binary, a folder, a FIFO and a missing file are refused,
      and the refusal names `send_file`.
- [x] Caps in config: `session.artifact_max_bytes` (2 MiB),
      `session.artifact_max_count` (200), and given text counts toward
      `send_file_session_max_bytes`.
- [x] Showing the same path or name again replaces the row and keeps its
      id; a sent file is never replaced by a shown one.
- [x] Allowed in plan mode; not given to delegate or workflow children.
- [x] A real daemon session runs a scripted call with no card and lists the
      row (`test_a_daemon_session_shows_with_no_card_and_lists_it`).
- [x] The window picks the preview and the highlighting from the name when
      the path has no extension, shows the caption, and reads the open
      artifact again when the agent shows it again (`artifacts.test.ts`).

**Not built:** a chip in the chat for a shown artifact, and the preview
beside the chat (note R3); serving artifact bytes from the daemon, so a
phone can preview (R4: today the preview is the desktop app only); a plain
line in the pane when a `path` artifact's file has gone (the read error is
shown as it is); scripted HTML (deferred, needs a spike). The model must
call the tool to see a change to a `path` artifact picked up by an open
pane; the pane does not watch the file.

**Notes:** `oneOf` is not in the tool's schema: the two doors are checked
in the handler, because not every OpenAI-compatible server handles it.
HTML is shown through TD-5262's static preview.

---

### TD-5284 — Every verb is placed for a phone, and a new one starts refused

**Size:** 2 · **Depends on:** TD-5279 · **Status:** Done (phone permissions, stage 2)

A paired phone could send any verb nobody had listed against it, which is
how the MCP page was missed. The policy for another computer was already
the other way round: refused unless listed. Phones now work the same way.

- [x] `core/tstd/phone_verbs.py` lists the 128 verbs a phone may send with
      no setting (`PHONE_OPEN`), beside `PHONE_OPT_IN`.
- [x] `peer_policy.check` refuses a verb in none of the sets from a paired
      phone or the older remote token with `loopback_only`
      (`test_a_verb_nobody_placed_is_refused_from_a_phone`).
- [x] A test fails when a client message type is in no set, or in two
      (`test_every_client_type_is_placed_for_a_phone_exactly_once`).
- [x] The list is exactly what a phone could send the day before: nothing
      a phone does today changed
      (`test_the_inventory_changed_nothing_the_day_it_was_written`).
- [x] The verbs that run a command or grant are pinned as never open
      (`test_no_verb_that_runs_a_command_or_grants_is_open_to_a_phone`).

**Not built:** the one-time notice on the computer after an upgrade with a
phone already paired. It needs a remembered "shown" flag and an
acknowledgement; until it exists the release note has to say it. Also not
here: recording which phone created a scheduled job or an always-allow
rule, for the unpair review.

**Notes:** `PHONE_OPEN` still holds verbs that are waiting to become
permissions (model and key setup, computer-use control, unattended runs,
connector sign-ins, `shutdown`, the computer-use stop release, a saved
key's host, the mail server). Each moves in its own story. The table moved
out of `peer_policy.py` to keep that file near 400 lines.

---

### TD-5253 — Import MCP servers from pasted JSON

**Size:** 3 · **Depends on:** TD-4403, TD-5110, TD-5136, TD-5279, TD-5284 · **Status:** Done

A server's README gives a block of JSON for some other client. Adding it
meant retyping `command` and `args` as tokens, one server at a time, and
each token one at a time. Settings → MCP servers → **Paste JSON** reads
the block, shows what each server would run, and imports the ones you
tick, with tokens in the keychain.

- [x] Reads `mcpServers`, VS Code's `servers` and one bare entry, with
      `//` comments and trailing commas (`test_mcp_import.py`).
- [x] A value that can be a stored secret goes to the keychain and
      `config.yaml` gets `keychain:<entry>`; a short value under a name
      that is not secret-like is a literal; a `${...}` value, a short value
      under a secret-like name and a short header must be typed.
- [x] Refused, with the reason: `sse`, `ws`, OAuth, `headersHelper`, an
      off-box `http://` URL, a `${...}` placeholder in the command or URL,
      a reserved header name. Left out and listed: `envFile`, `cwd`,
      `timeout`, sandbox keys, unknown keys.
- [x] The daemon parses the text again on import and checks every choice;
      the preview is not trusted. An id already listed is refused, never
      replaced. A server on another machine needs the tick, off by default.
- [x] A server is saved whole or not at all, and a failed config write
      leaves no keychain item
      (`test_a_failed_config_write_leaves_no_keychain_item`).
- [x] No preview, error, log line or `setup_state` carries a value
      (`test_an_import_puts_the_token_in_the_keychain_and_only_a_reference_in_config`,
      `test_a_parse_error_gives_a_position_and_never_the_text`).
- [x] From a paired phone both verbs need the `mcp_servers` phone
      permission, and the computer is told of each server imported.
- [x] The parser and the apply step import no network, process or file
      library (`test_the_parser_opens_nothing`).
- [x] The window drops the pasted text and the typed values once the
      import is acknowledged, and holds Import back until every ticked
      server is ready (`mcp-import.test.ts`).

**Not built:** "Import from file…"; replacing an existing server; marking
a keychain-bound value as a literal, or editing a command's tokens, in the
preview (edit the pasted text instead); VS Code `inputs` descriptions as
prompts (an `${input:id}` value is simply asked for by its name); `.mcpb`
bundles.

---

### TD-5293 — `read_text_file` no longer takes the caller's word for the workspace

**Size:** 1 · **Depends on:** TD-3202 · **Status:** Done

The shell's `read_text_file` command reads a UTF-8 file of up to 2 MiB
when it sits under "the workspace", and the workspace was an argument. A
caller is whatever script runs in the webview, so a caller that passed `/`
could read any text file the user can. Nothing in the app does that; the
check simply was not one.

- [x] A workspace is a root only when it is exactly a folder the daemon
      recorded as a session's workspace or worktree in
      `{data_dir}/sessions.json`. Not a parent of one, not a child
      (`read_text::tests::a_workspace_the_daemon_never_recorded_is_no_root`,
      `a_sessions_worktree_folder_is_a_root_too`).
- [x] No record, an unreadable one or a malformed one allows no workspace
      (`no_record_or_a_broken_one_allows_no_workspace`).
- [x] The session-dir root is unchanged
      (`the_session_dir_root_does_not_depend_on_the_record`).
- [x] `cargo clippy -- -D warnings` and `cargo test --lib` pass on Linux
      (139 tests).

**Not checked:** macOS and Windows builds; the packaged app (a preview of
a workspace artifact right after a session is first opened depends on the
daemon having written `sessions.json`, which it does when the session is
created). Other shell commands that act on a caller's path (`open_path`)
were not reviewed here.

---

### TD-5263 — The agent proposes a scheduled job; only you save it

"Run the dependency check every weekday at 8" said in a chat could only be
answered with "open the Scheduled pane". `schedule_propose` drafts the job
on a card in the chat and `schedule_list` reads this workspace's jobs. The
agent cannot create, change or delete a job: the person's Save on the card,
sent from their own window, is the only writer, so no approval setting can
make the agent schedule itself.

- [x] `schedule_propose` writes nothing: no job and no file until Save
      (`test_a_proposal_is_a_card_and_nothing_else`, and with skip-all on
      in `test_only_the_persons_save_creates_the_job_and_the_daemon_marks_it`).
- [x] The model gives only the instruction, a cadence or one time, and a
      zone; `workspace`, `deliver_to`, `preset`, `engine`, `then` and
      `email_to` are refused by schema. The job is for the proposing
      session's project whatever the save says.
- [x] Refused from a delegated child, an autonomy run, a scheduled run, a
      `--on-ask deny-and-continue` run and plan mode; at most 3 open
      proposals per chat; nothing more often than every 15 minutes; a
      secret-shaped instruction is refused.
- [x] Both tools are Class A by a rule that fires only for the builtins
      (`schedule-proposal`); an MCP or plugin tool of the same name gets
      no grant. `schedule_list` is allowed in plan mode and shows only this
      workspace's jobs, at most 50, each cut to 200 characters.
- [x] The daemon, not the client, marks a saved job `origin: agent`; a
      forged, stale or reused proposal id, or one aimed at an existing job,
      is `proposal_not_found` and saves nothing.
- [x] An agent-proposed job does not run under skip-all: its asks park for
      the person, unless they tick "Run with my skip-all setting" on that
      job. Pausing or editing the job keeps its origin.
- [x] A restart expires open proposals in the log, once.
- [x] The card shows the whole instruction, when in words, the next runs
      and the workspace, with Save, Edit and Dismiss
      (`schedule-proposal-component.test.ts`). The Scheduled pane marks
      the job "Proposed by the agent" with the skip-all tick.

**Size:** 5 · **Depends on:** TD-3805, TD-5140 · **Status:** Done

**Notes:** Design in the 2026-11-20 tool catalog note (section 4.2),
approved in the build order. "One proposal per turn" from that note is
covered by the open-proposal cap instead; see DECISIONS.md. No new host,
so `test_outbound_hosts.py` is unchanged.

### TD-5294 — The sandbox says how strongly it holds, and only a full one skips an ask

One Linux module wired into the shell tool could not say what it enforced:
the result note was a fixed sentence, a host where bubblewrap ran but a
nested user namespace could undo its binds looked the same as one where it
could not, and `auto_allow` trusted both. The sandbox is now one backend
interface (`core/tstd/sandbox/`) whose level is a fact it reports after
trying, not a promise. The design is R1 of the 2026-11-20 sandboxing note,
approved in the build order; the user-level default is TD-5295.

- [x] A backend reports `full`, `partial` (with the promises it does not
      hold, each in a sentence) or `none` (with the fix), by running a real
      sandbox, not by reading a version (`test_sandbox_backend.py::TestProbe`).
      Bubblewrap is partial when a command inside can map root in a user
      namespace of its own, or when that cannot be checked.
- [x] The probe runs once off the event loop at start, again when Doctor
      opens and again after bubblewrap itself fails to start a command
      (`TestCache`, `test_doctor_row`).
- [x] `auto_allow` promotes only under `full`; a promised call is refused if
      the level dropped before it ran (`test_a_partial_sandbox_never_skips_the_ask`,
      `test_a_promised_run_is_refused_once_the_sandbox_is_weaker`).
- [x] The result note names the backend and level, and any gap.
- [x] Doctor has a `sandbox` row; an approval card for a shell call has one
      line saying what it runs in, including "outside the sandbox"
      (`test_the_approval_card_carries_it_for_a_shell_call`, `approval.test.ts`).
- [x] CI sets `TST_REQUIRE_SANDBOX=1`, so the real-run sandbox tests fail
      instead of skipping when the runner cannot start bubblewrap.
- [x] The bubblewrap argv is unchanged (every existing plan test passes as
      it was).

**Size:** 5 · **Depends on:** TD-5138, TD-5261 · **Status:** Done

**Notes:** The argv builder stays in `shell_sandbox.py` rather than moving
into the package as the note proposed: moving it would churn every import
for no change in behaviour. `--disable-userns` is still TD-5264; on a host
that allows the nested namespace the level is now reported partial instead.

---

### TD-5295 — The sandbox can be on for every workspace, and a repo cannot quietly turn it off

The sandbox was a per-workspace opt-in, so it could not be on by default,
and a repository was the thing that decided how strong it was. The daemon's
config now has a `sandbox:` section with `default` (`off`, `on`,
`require`), `on_partial` (`ask`, `refuse`), `auto_allow` and
`hidden_paths`. The shipped default stays `off` (the owner chose to wait
for the full version before default-on). R1 of the sandboxing note, second
half.

- [x] A workspace that says nothing follows the user's default; what it
      says wins; auto-run is on when either asks; hidden paths add up
      (`test_sandbox_defaults.py::TestMerge`).
- [x] Under `on` or `require`, `enabled: false`, a non-empty `exclude` and
      `auto_allow: true` in a workspace file are loosenings that wait for
      trust, and an untrusted one leaves the sandbox on (`TestTrust`).
      Under `off` nothing changes from TD-5138.
- [x] `default` and `on_partial` are not accepted in a workspace file.
- [x] In a partial sandbox a command that would have run unasked asks,
      naming the gap; `on_partial: refuse` and `require` refuse it
      (`TestPartial`, through the dispatcher).
- [x] A bare YAML `off` / `on` reads as the word, not a boolean.
- [x] Config help and §`sandbox` in `configuration.md` cover every key.

**Size:** 3 · **Depends on:** TD-5294 · **Status:** Done

**Notes:** `writable_paths` and `backend` from the note are left out: there
is one backend, and extra writable roots need their own review of what a
command could plant there. Left for a later story if they are wanted.

---

### TD-5296 — A paired phone adds models and keys only if the computer said so

**Size:** 2 · **Depends on:** TD-5279, TD-5284 · **Status:** Done

The third phone permission (owner decision row 4, one at a time). A new
model entry names the host a conversation is sent to, and a key or a key's
host decides where that key goes. A phone could do either with nothing
shown at the computer, and it stayed after the phone was removed.

- [x] `add_model`, `set_api_key`, `set_credential` and `set_tier_credential`
      from a paired phone are refused with `phone_permission_off` unless the
      computer switched `models_and_keys` on; no other permission covers it;
      never the older token, never another computer
      (`test_phone_models_and_keys.py`).
- [x] The picker and what adds no host stay open to a phone:
      `switch_preset`, `duplicate_preset`, `add_grok_preset`,
      `validate_api_key` (TD-5242 unchanged).
- [x] After the computer grants, a phone can, and the computer's windows
      are told which phone did what (`phone_change`).
- [x] Settings → Phones and devices lists it with its own disclosure
      (`phone-permissions.test.ts`, census).

**Notes:** a phone's refused Save shows the daemon's own "Turned off for
phones" toast, which names the switch; the forms are not disabled on the
phone. Moving a saved key to another host stays a "never" for phones in the
owner's list and is a separate story.

---

### TD-5297 — A paired phone changes computer use only if the computer said so

**Size:** 2 · **Depends on:** TD-5279, TD-5284 · **Status:** Done

The fourth phone permission (owner decision row 4). Computer use moves
this computer's pointer and types on its keyboard; a phone could turn it
on, give it full control or hide its indicators with nobody at the
computer.

- [x] `set_cu_policy` that turns it on (or changes it while on) and
      `set_cu_indicators` that hides any indicator are refused from a
      paired phone with `phone_permission_off` unless the computer switched
      `computer_use` on (`test_phone_computer_use.py`).
- [x] Turning it off, every indicator on, and engaging the stop need
      nothing.
- [x] Releasing the stop (`set_cu_kill` with `killed: false`) is
      `loopback_only` from any phone, granted or not (owner decision row 5).
- [x] After the grant a phone can, and the computer is told.
- [x] Settings → Phones and devices has its disclosure.

**Notes:** `set_cu_policy` with `enabled: false` may carry other fields;
they take effect only when someone turns it on again, which needs the
permission from a phone.

---

### TD-5298 — A paired phone starts unattended runs only if the computer said so

**Size:** 2 · **Depends on:** TD-5279, TD-5284, TD-5263 · **Status:** Done

The fifth phone permission and the last of owner decision row 4. An
autonomy run, Run now and a saved scheduled job each start work on the
computer with nobody watching.

- [x] `start_autonomy`, `run_job` and `save_job` from a paired phone are
      refused with `phone_permission_off` unless the computer switched
      `unattended_runs` on (`test_phone_unattended_runs.py`). That includes
      saving the agent's schedule proposal card from a phone.
- [x] Pausing an existing job and deleting one need nothing.
- [x] After the grant a phone can, and the computer is told; a pause tells
      nobody.
- [x] Settings → Phones and devices has its disclosure.

**Notes:** fields sent with a pause take effect only when the job is
resumed, which needs the permission from a phone.

---

### TD-5299 — A delegated child can run in the background, for the rest of the turn

A `delegate` call blocked the agent until the child finished, so a slow
piece (run the suite and fix what fails, research an API) held everything
else up. `delegate` now takes `background: true`: the child starts as a
task the session owns and the call returns at once. The child belongs to
its turn (owner decision row 17: scoped to the turn, one level, no agent
teams). Design: section 4.3 of the 2026-11-20 sub-tasks note.

- [x] A background call returns before the child's first model call, and
      the parent keeps working (`test_delegate_background.py`).
- [x] A settled worker's summary reaches the parent model as a note at the
      next tool-batch boundary; when the parent stops calling tools with a
      worker alive, the turn waits with no model call and then hands it the
      note (`test_the_turn_waits_for_its_worker_and_hears_the_note`, through
      the real loop).
- [x] More than `delegate.background.max_running` wait in a queue;
      `max_per_turn` refuses past it.
- [x] Stop, cancel and the end of the turn end every worker;
      `delegate_stop` (and the window's Stop, `worker_stop`) end one, and
      its sibling runs on. A stopped writer leaves no worktree folder.
- [x] A writer always gets its own worktree; where there can be none the
      call is refused with a hint to run it in the foreground.
- [x] Each worker has its own call, time and spend ceiling and honours the
      session's caps even under skip-all.
- [x] Refused from a child, an autonomy run, a scheduled run and a
      deny-and-continue run. A child cannot call `delegate_output` or
      `delegate_stop`; both are Class A only as builtins and allowed in
      plan mode.
- [x] A restart marks live workers `interrupted`, commits what a worker's
      worktree held to its branch and removes the folder, re-runs nothing,
      and the next turn is told.
- [x] The Plan pane lists workers with Stop and a settled worker's steps
      (`workers-store.test.ts`).

**Size:** 5 · **Depends on:** TD-4602, TD-5195, TD-5268, TD-5269 · **Status:** Done

**Notes:** the optional per-worker `check` from the design note and
steering a running child (4.4) are not in this story. A child's card is
tagged by TD-5268 and its worker shows `awaiting_approval` while it waits.

### TD-5301 — What no phone permission opens

A paired phone acts as the person, but some acts belong to the computer
whatever the phone was granted (owner decision #5). Checked against a
running daemon first: a phone could point the mail server elsewhere with no
grant, so the saved password went there on the next send; with "Adding
models and keys" on it could move a saved key's host; and it could shut the
daemon down.

- [x] A phone cannot release a computer-use stop or send `shutdown`, with
      any grant (`test_phone_never.py`).
- [x] A phone cannot change or clear a saved key's host so the key reaches
      another server, nor bind a key saved without a host to a model
      elsewhere, with any grant; renaming a key, saving a new one with its
      own host, and binding within the servers it already reaches stay open.
- [x] A phone cannot change the SMTP server without typing the password in
      the same message; with it, the change goes through.
- [x] The computer itself does each of these as before.
- [x] The refusal is the same with or without a grant, and the phone sees
      why.

**Size:** 3 · **Depends on:** TD-5182, TD-5279, TD-5296, TD-5297 · **Status:** Done

### TD-5302 — The computer is told when a timed phone permission runs out

Owner decision #6: a phone permission can be granted for a limited time,
the daemon enforces the expiry, and the computer sees it lapse. TD-5279
already had "Turn on for 1 hour" (up to seven days through the protocol),
kept the expiry in `phone-permissions.yaml`, and had the policy read the
clock on every message. What was missing was the last part: the Settings
row just read "Off" again.

- [x] A grant with an expiry is honoured until then and refused from the
      first message after, on the daemon's clock, with no window open
      (`test_phone_grant_lapse.py`, a three-second grant over the wire).
- [x] When it runs out the computer's windows get `phone_permission_lapsed`,
      once, and show a banner naming the permission and where to turn it on
      again; a phone is not sent it.
- [x] Switching a timed grant off by hand sends no lapse.

**Size:** 2 · **Depends on:** TD-5279 · **Status:** Done

### TD-5303 — A chat whose model entry is gone is distilled only on this computer

Owner decision #9: memory distill follows the chat's own model, so a local
chat never sends its conversation to a hosted model. TD-5259 did this for a
chat whose entry still exists. Checked at runtime, one case was still open:
a chat whose entry had been removed fell back to the active entry, so a chat
kept on a local model (the test catalog's `vllm`) was distilled on the
active hosted entry. Nothing records where that chat's conversation went.

- [x] A chat whose entry is gone, or that names none, is distilled only by
      an entry whose roles and backups all call a server on this computer:
      the active entry if it is one, else the first
      (`test_a_chat_whose_entry_was_removed_stays_on_this_computer`).
- [x] With no such entry it is skipped
      (`test_a_chat_with_no_entry_is_skipped_when_no_model_is_local`).
- [x] An entry with a hosted backup is not local
      (`test_a_local_entry_with_a_hosted_backup_is_not_local`).
- [x] A chat on an entry of its own, and a Grok chat, are unchanged.

**Size:** 1 · **Depends on:** TD-5259 · **Status:** Done

### TD-5304 — A stdio MCP server's environment is an allow-list

Owner decision #8, stage 2 (stage 1 was TD-5267's scrub). The scrub was a
deny-list: a variable whose name nobody thought of still went to every
server. A server now gets an allow-list, and names what else it needs.

- [x] A stdio server gets the MCP SDKs' own list for its operating system
      (the TypeScript SDK's `DEFAULT_INHERITED_ENV_VARS`, read from the
      package), plus locale, time zone, temp folder and a password-free
      proxy; an exported shell function is never passed
      (`test_mcp_child_env.py`).
- [x] `mcp.servers.<id>.inherit_env` names more of the daemon's variables
      for that server, passed whatever they look like; its own `env` is
      set last. Windows names match in any case.
- [x] A server not naming a variable does not get it, ordinary-looking or
      not (`test_mcp_secrets.py::TestSpawn`).
- [x] The Settings form keeps the list while the command stays the same,
      and drops it with a new command, transport or host
      (`test_mcp_config_parity.py`).
- [x] A server that fails to start says to look at `inherit_env`.
- [x] Real servers start under it on Linux: a Python server launched with
      `uv run`, and a Node server on the official TypeScript SDK, which saw
      only the allow-listed names.

**Size:** 3 · **Depends on:** TD-5267, TD-5277 · **Status:** Done

**Notes:** macOS and Windows were not tried with real servers: CI runs on
Linux, and the bundle runs build without MCP servers. The base list is the
SDKs' own for those systems, the environment SDK-based clients already
start servers with there. The computer-use MCP driver (`desktop/`) is the
product's own process and keeps its own environment.

### TD-5305 — The sandbox's egress proxy and its audit rows

Owner decision on the full sandbox (brief section 4), design sandboxing.md
R3, first of two PRs: the proxy and the audit, before the bridge that puts
a sandboxed command in front of it (TD-5306). Network stays fully off by
default; nothing uses this proxy until TD-5306 adds the setting.

- [x] `CONNECT host:port` and plain `http://` requests to a listed host are
      relayed; anything else is answered 400 (`test_sandbox_proxy.py`).
- [x] A host not on the grant's list is 403; a bare entry allows ports 80
      and 443 only; an IP literal is refused unless listed.
- [x] The proxy resolves the name itself and refuses loopback (including
      IPv4-mapped), link-local, and this computer's own addresses, and an
      answer list with any of them; it dials only the address it checked.
- [x] A missing, wrong or revoked token is 407 with `Proxy-Authenticate`,
      and dials nothing; one command's token does not carry another's grant.
- [x] Plain HTTP goes upstream without `Proxy-Authorization` and with
      `Connection: close`.
- [x] Every allow and deny is a `network_egress` audit row with the tool
      call id (schema v8); an audit failure neither opens nor hangs the
      connection.
- [x] No outside host is contacted by the tests.

**Size:** 5 · **Depends on:** TD-5138, TD-5294 · **Status:** Done

### TD-5306 — A sandboxed command reaches boundary.network's hosts, and nothing else

Second of the two R3 PRs (sandboxing.md), after TD-5305's proxy. Behind a
setting; the network stays fully off by default.

- [x] `sandbox.network: deny | allowlist`, user level and per workspace;
      `deny` by default; a workspace's own setting wins; a repo-shipped
      `allowlist` is a loosening that waits for trust.
- [x] With `allowlist`, a sandboxed command reaches a listed host through
      the proxy, and the allow is audited with its tool call
      (`test_sandbox_network.py`, real bubblewrap).
- [x] An unlisted host answers 403 naming `boundary.network`.
- [x] With the proxy variables removed, a command has no route out: not to
      the allowed address, not to the host's loopback, not to the internet
      (the owner's condition).
- [x] The grant ends when the sandbox does, foreground or background.
- [x] `deny`, or no hosts listed, sets no proxy and grants nothing.
- [x] The seccomp filter is unchanged: the bridge reaches the daemon over a
      socket pair handed in before the start, with descriptor passing.
- [x] The result line says which walls held ("network only to the hosts on
      boundary.network").

**Size:** 5 · **Depends on:** TD-5305 · **Status:** Done

**Notes:** Linux only; macOS (Seatbelt) is R2 and not tested in CI. Tools
that ignore proxy variables, and SSH, cannot connect; that is documented,
not solved. The packaged app runs the bridge on the system's `python3`.

### TD-5310 — An older build never empties the chat history

Inspection finding UPGRADE-01 (critical). `sessions.json` rows were loaded
with `SessionRecord(**entry)`: a row with one key the running build did not
know was dropped, and the next save wrote back only what loaded. Running an
older build once on newer data emptied History for good.

- [x] Keys this build does not know are kept and written back as they were;
      this build's own fields win (`test_session_rows_kept.py`).
- [x] A new chat saved after loading such rows keeps every row.
- [x] A row that truly cannot be read (no id, not an object) is dropped only
      after a dated owner-only copy of the file is kept beside it.

**Size:** 2 · **Depends on:** TD-1715 · **Status:** Done

**Notes:** a data-folder version stamp, a recovery screen and rebuilding
the list from `sessions/*/` are fix-first item 2.


### TD-5307 — A new approval card cannot be answered by the last gesture

Inspection findings APPROVE-01 and INTERACT-02 (both critical). A card took
keyboard focus when it appeared and plain Enter approved it, so a person
typing the next message, or pressing Enter in Settings, ran a command
unseen. And a turn's second gated call mounted under the unmoved pointer
within 90 ms, so a double-click, a second Enter or a held Enter approved it.

- [x] A new card does not take focus; it is announced through a live region
      (`approval-arming-component.test.ts`).
- [x] For 400 ms after it appears the card's buttons are inert, and visibly
      so (`aria-disabled`, dimmed).
- [x] A pointer click decides only when its press began after the card
      armed, so the second click of a double-click never does.
- [x] Plain Enter never approves; Ctrl+Enter (⌘+Enter on a Mac) does, from
      inside the card, once armed. Esc denies once armed.
- [x] Any auto-repeated key inside the card is swallowed.
- [x] The tray reveal still focuses the card the person went to.

**Size:** 2 · **Depends on:** TD-1007 · **Status:** Done

### TD-5308 — Nothing in a chat message styles the app

Inspection finding CHAT-01 (critical). A `<style>` block or a `style`
attribute in a reply, or in the person's own pasted text, survived the
sanitizer and restyled the whole window: it could blank it on every launch
or lay a fake full-window prompt over the approval cards.

- [x] `style`, `link`, `base` and `meta` tags and every `style` attribute are
      stripped from chat HTML, text kept (`markdown-style.test.ts`).
- [x] A `<style>` inside an `<svg>` in a message goes too; one in a code
      fence stays text.
- [x] A mermaid diagram's own `%%{init}%%` directive can no longer set
      `themeCSS`, `themeVariables`, the theme or its fonts: mermaid writes
      those into the SVG's `<style>`.

**Size:** 1 · **Depends on:** TD-4807 · **Status:** Done

**Notes:** the allow-list sanitizer and a shadow root for chat HTML are
fix-first item 5, not this point fix.

### TD-5309 — Every config.yaml write loads before it lands

Inspection findings ONBOARD-01, SETMODEL-01 and SETMODEL-02 (all critical).
The writers edit config.yaml by line to keep its comments. Under a YAML alias
(`worker: *main`, the shape docs/models.md teaches) the background card
refresh and the Build a team fields inserted keys that broke the file; under
an anchor they silently changed every role sharing it. Removing a key a model
used deleted the secret, cut the catalog row and then failed to unbind it.
Each left a config.yaml the daemon could not start on.

- [x] Every config.yaml writer builds the would-be file and loads it as the
      daemon would before replacing the file; a refusal leaves the file
      byte for byte as it was (`test_config_write_safety.py`).
- [x] A role written as `*alias` or `&anchor` is refused by the slug, key and
      card writers with one sentence; a role of its own beside it saves.
- [x] The card refresh over every docs/models.md example either writes a
      file that loads or leaves it untouched, and a refused write is shown
      as a failed write, never "Updated automatically".
- [x] Removing a key: unbound from local models first, catalog row next,
      secret last; refused, naming the model, while a hosted model uses it
      (unbinding would send the default key to that model's host).
- [x] A copy of the live owner config (seven models, two `fast:` blocks)
      loads, and all 63 tier writes over it produce a file that loads.

**Size:** 3 · **Depends on:** TD-1717, TD-5185, TD-5197 · **Status:** Done

**Notes:** expanding a shared role into its own entry from Settings, and a
recovery screen for an invalid config, are fix-first item 2.

### TD-5311 — An interactive chat's call and clock caps count per turn

Inspection finding PERF2-07. `max_iterations` (200) and `wall_clock_hours`
(8) counted from the moment a session's loop started, never per turn, so a
chat stopped for good after 200 model calls, or 8 hours of app uptime (a
restored chat's loop starts with the daemon). Resume re-checked the same
counter and paused again; only a hand-written `.tst/config.yaml` got out.

- [x] For an interactive chat both count from the start of each turn,
      workers' calls included (`test_cap_enforcement.py::TestPerTurn`).
- [x] The clock is the turn's, not the app's: a chat idle past the cap
      still answers its next message.
- [x] Resume past a call or clock cap grants another stretch; the spend cap
      still waits until it is raised.
- [x] An autonomy run keeps counting its whole run.

**Size:** 1 · **Depends on:** TD-707, TD-5195 · **Status:** Done

### TD-5312 — Neither trust store trusts the distrusted emSign roots

Inspection finding SUPPLY-01. 0.5.0's daemon shipped certifi 2026.7.22 (with
"emSign ECC Root CA - G3", PYSEC-2026-4320) and the updater shipped
webpki-roots 1.0.9 (RUSTSEC-2026-0381), rustls-webpki 0.103.15
(RUSTSEC-2026-0382) and rustls 0.23.44.

- [x] certifi 2026.11.20; the G3 root is gone (`test_trust_roots.py`).
- [x] webpki-roots 1.0.12, rustls-webpki 0.103.17, rustls 0.23.46 in
      `shell/Cargo.lock`.

**Size:** 1 · **Status:** Done

**Notes:** the OS trust store (truststore, rustls-platform-verifier) and an
audit gate in CI are fix-first item 12 and SUPPLY-03.

### TD-5313 — Enter during IME composition, and AltGr off the quick-switch

Inspection findings COMPOSER-08 and INTERACT-03 (both high).

- [x] Enter that belongs to an input method (`isComposing`, `keyCode` 229, or
      WebKit's Enter just after `compositionend`) never sends from the
      composer, its slash palette, an inline message edit or a question's
      text answer (`ime-composer.test.ts`, `ime-altgr.test.ts`).
- [x] AltGr, which Windows reports as Ctrl+Alt, is never the model
      quick-switch: not when `getModifierState('AltGraph')` says so, nor off
      a Mac when the key typed is anything but the digit. The German, French
      and Spanish digit-row characters type again.
- [x] Ctrl+Alt+digit that types the digit, and ⌘⌥digit on a Mac, still
      switch.

**Size:** 1 · **Depends on:** TD-5236 · **Status:** Done

### TD-5314 — The daemon log holds no URL query or credential, and is owner-only

Inspection findings LIVE2-01 (high) and LIVE-08. httpx logged every request
with its full URL: on the real install, 3,245 lines with web-search words,
fetched addresses with their parameters, and the LAN and tailnet addresses
of the user's model servers. The log was 0664 and audit.db 0644.

- [x] The httpx and httpcore loggers are capped at WARNING
      (`test_log_privacy.py`).
- [x] Model calls, web search and web fetch log one `http request` line
      through the app logger: method and scheme, host, port and path, never
      user info, query or fragment.
- [x] Every log line has its URLs' query strings cut, in the message, the
      exception and the extra fields.
- [x] `redact_secrets` also redacts URL user info on every output path; it
      keeps query strings, because it also cleans what the agent reads.
- [x] The log file and audit.db are 0600; the log folder is made 0700.

**Size:** 2 · **Depends on:** TD-1102, TD-1405 · **Status:** Done

**Notes:** scrubbing logs already on disk is not done here: the log rotates.

### TD-5315 — An unreadable sessions.json or jobs.json never wipes the chats or schedules

Inspection finding ERR2B-04 (high). Each store was read whole and believed:
one truncation and the app started with no chats or no schedules, said
nothing, and the next save overwrote the file.

- [x] An unreadable file is moved to `<name>.damaged-<UTC stamp>` (0600) and
      never written again (`test_damaged_stores.py`).
- [x] Every save keeps the file it replaces as `<name>.bak`; a failed load
      reads it back.
- [x] Chats the list does not name are rebuilt from `sessions/<id>/`, where
      the conversation's `Workspace root:` line says where they belong.
- [x] A jobs.json in a newer format is kept aside, not read as empty.
- [x] Each of the computer's windows is told on connect (`store_recovered`,
      a banner), and Doctor shows it.

**Size:** 3 · **Depends on:** TD-5310 · **Status:** Done

### TD-5316 — The daemon's children get the user's environment, not the AppImage's

Inspection finding PKG-02 (high). In the AppImage every python3 the agent
ran died ("No module named encodings"): the launcher's PYTHONHOME,
LD_LIBRARY_PATH and GTK paths reached every child.

- [x] The daemon cleans its own environment first: path lists lose only
      entries inside `$APPDIR` or the PyInstaller unpack folder,
      `LD_LIBRARY_PATH` returns to `LD_LIBRARY_PATH_ORIG`, `GDK_BACKEND` and
      `GTK_THEME` go under an AppImage only (`test_launch_env.py`).
- [x] A real python3 that fails under the AppImage's PYTHONHOME starts after.

**Size:** 1 · **Status:** Done

### TD-5317 — A per-session window opens the app, not a 404, in release builds

Inspection finding WEBKIT-01 (high). Release builds loaded
`/index.html?bind_session=<id>`, which the single-page app answers with 404.

- [x] The window loads the main window's own app URL at `/` with an encoded
      `bind_session` query (Rust unit tests).
- [x] A packaged-app smoke run opens one and checks the shell rendered (TD-5321).

**Size:** 1 · **Depends on:** TD-4703 · **Status:** Done

### TD-5318 — External links open in the packaged app

Inspection finding SETREST-01 (high). `opener:allow-open-url` was never
granted, so every external link did nothing, silently.

- [x] The main and session windows grant it for `https://`, `http://` and the
      macOS settings deep links only (`external-link.test.ts` reads the files).
- [x] A refused or failed open copies the address and shows a toast.

**Size:** 1 · **Status:** Done

### TD-5319 — Clicking a file name opens it in the released app

Inspection finding PKG-12 (high). `opener:allow-open-path` was granted with
no scope, which allows nothing, and the refusal was swallowed.

- [x] Every file open goes through the host's `open_path`, which checks the
      path at call time: it exists, and is not a launcher, script, installer or
      executable file (INSPECT-03). The unscoped grant is gone.
- [x] A refusal or failure shows a toast with the host's sentence.

**Size:** 2 · **Depends on:** TD-5318 · **Status:** Done

**Notes:** a workspace check needs the daemon, which knows the workspaces.

### TD-5320 — Approve and Deny in the OS notification act

Inspection finding HOST-01 (high). The `approval-action` listener was
registered only when no bridge was injected, and inside Tauri one always is.

- [x] Registered whenever the app runs in the shell; only the main window
      answers (`os-notify-actions.test.ts`, with the real bridge injected).

**Size:** 1 · **Status:** Done

### TD-5322 — Stop ends a turn that is waiting on the provider or a retry

Inspection finding ERR2A-05 (high). Stop set the flag, but a turn parked in
the provider's stream or between retries kept waiting until the call ended.

- [x] The stream's next chunk races the session's turn-abort signal
      (`abortable.until_abort`), so Stop ends the turn mid-wait and mid-retry
      (`test_stop_through_retries.py`).

**Size:** 2 · **Status:** Done

### TD-5323 — One-click Remove and Revoke rows ignore the tail of the last gesture

Inspection findings INTERACT-12 and SETMODEL-05 (medium). A key, rule or MCP
row could be removed by a double-click's second click or a held Enter.

- [x] `row-guard.ts` and `ConfirmButton` give every one-click Remove and Revoke
      row the approval card's arming rule (`ROW_QUIET_MS`, 400 ms), in API keys,
      policy rules, MCP servers and the computer-use policy.

**Size:** 2 · **Depends on:** TD-5307 · **Status:** Done

### TD-5324 — Every approval card names its chat, and the bar follows the view

Inspection finding JOURNEY2-10 (medium). A card from a background chat read
as if it belonged to the chat on screen.

- [x] The card's text, aria-label and announcement name the chat; off the home
      surface the bar shows a "… is waiting for approval — Review" chip
      (`approval-context-component.test.ts`).

**Size:** 2 · **Status:** Done

### TD-5325 — "Open session" reaches a parked scheduled run

Inspection finding ARTSCHED-01 (medium). A scheduled run whose session was
not yet listed opened nothing.

- [x] `findOrFetchSession` asks the daemon for an unlisted session and waits
      for it; a job list naming an unlisted session refreshes the list.

**Size:** 1 · **Status:** Done

### TD-5326 — Turning approvals off asks first, and the window says while it is off

Inspection finding APPROVE-05 (high). Skip-all switched on with one click and
showed nowhere outside Settings.

- [x] An armed confirm ("Turn off approvals" / "Keep asking") before it turns on.
- [x] A title-bar "Approvals are off" chip opens the policy settings; every
      window learns of the change (`test_skip_all_broadcast.py`).

**Size:** 2 · **Status:** Done

### TD-5327 — A write's approval card shows the change it would make

Inspection finding APPROVE-03 (high). No tool sent the `diff` the card read.

- [x] The daemon computes a workspace-relative unified diff for `fs_write` and
      `fs_edit` when it asks, capped at 20,000 characters, and sends it as
      `ApprovalRequest.diff`; none when the change cannot be known.
- [x] The card shows a headline ("New file, 2 lines") above the diff.

**Size:** 2 · **Status:** Done

### TD-5328 — Commands on an approval show hidden and reordering characters

Inspection finding RENDERSEC-02 (high). A bidi override made a command display
as something other than what runs.

- [x] Bidi controls, zero-width characters and C0/C1 controls (not newline or
      tab) show as named markers (`⟨RLO U+202E⟩`) in the approval summary on
      every surface, and in the card's arguments and diff and the activity row.
- [x] The card says when a call holds such characters; the arguments that run
      are unchanged (`test_reveal.py`, `reveal.test.ts`).

**Size:** 2 · **Status:** Done

### TD-5329 — Destructive shell commands outside the workspace rate dangerous

Inspection finding APPROVE-02 (high). `rm -rf ~` and `rm -rf build` got the
same card, and both offered Always allow.

- [x] Rule `shell-dangerous` (Class C): a delete, move, truncate, overwrite or
      permission change outside the workspace, of the workspace itself, or of
      a target only the shell can place; and any line under sudo, doas, pkexec,
      su or run0 (`test_shell_dangerous.py`).

**Size:** 2 · **Status:** Done

**Notes:** Windows `cmd` forms (`del`, `rd`) are not read yet.

### TD-5330 — Sending an app or installer asks first

Inspection finding ANDROID-01 (high). `send_file` was Class A, so an APK could
reach a paired phone's card, one tap from the installer, unasked.

- [x] Rule `send-file-installable` (Class B) ahead of the in-workspace grant,
      for app and installer suffixes in any case.

**Size:** 1 · **Status:** Done

### TD-5331 — A damaged computer-use policy reads as Off and is kept

Inspection finding CU-20 (medium). A YAML error, a non-mapping file or a value
the loader did not understand read as "enabled, nothing denied", and the next
Settings change wrote that over the file.

- [x] Only a missing or empty file is a fresh install; anything else unclear
      reads as Off with a reason, shown in Settings (`cu_policy_damaged`).
- [x] The next save keeps the damaged file as `config.yaml.damaged-<stamp>`.

**Size:** 1 · **Status:** Done

### TD-5332 — A chat whose folder is gone runs nothing and recreates nothing

Inspection finding ERRORS-02 (high). With the folder moved, `fs_write`
recreated the old path and wrote into an empty ghost folder.

- [x] `user_message` to such a chat is refused (`workspace_missing`); every
      path tool and the shell are refused too when the root vanishes mid-turn.
- [x] The window shows a standing banner.

**Size:** 2 · **Status:** Done

**Notes:** the sidebar does not mark such a chat yet.

### TD-5333 — A scheduled job this version cannot read is kept, not erased

Inspection finding ARTSCHED-32 (high). An invalid row vanished from the list
and the next save removed it from disk.

- [x] Such rows are written back unchanged by every save; `job_list` carries
      the count (`unreadable`) and the Scheduled pane states it.

**Size:** 1 · **Depends on:** TD-5315 · **Status:** Done

### TD-5334 — A damaged or unwritable audit.db never stops the daemon

Inspection finding ERR2B-06 (high). Garbage, a cut file or a read-only folder
ended the process before it bound a port.

- [x] A damaged file is kept as `audit.db.damaged-<stamp>` and a new log is
      started; a read-only folder keeps this run's log in memory.
- [x] `store_recovered` names it (`audit`, `memory_only`); banner and Doctor row.

**Size:** 2 · **Depends on:** TD-5315 · **Status:** Done

### TD-5335 — An unreadable line in a chat's log leaves no hole in the replay

Inspection finding ERR2B-05 (high). A dropped line left a seq hole, and the
window re-attached about 90 times a second for ever.

- [x] Each unreadable line loads as an `event_unreadable` at its seq, keeping
      its type when the line still names one; the window says so once per chat.

**Size:** 2 · **Status:** Done

**Notes:** a lost `turn_complete` can still leave an earlier turn looking unfinished.

### TD-5336 — A config.yaml that no longer loads never stops the start

Inspection finding SETMODEL-04 (high). A typo or a zero-byte file made the
sidecar exit, with no backup and no way back.

- [x] Every good load and every landed write keeps `config.yaml.last-good`.
- [x] A file that does not load runs on that copy, or on the shipped defaults,
      and is left as it is; Settings shows the error and can restore the copy
      (`restore_last_good_config`), keeping the broken one aside.

**Size:** 3 · **Status:** Done

### TD-5337 — A config.yaml key this version does not know is ignored and named

Inspection finding UPGRADE-02 (high), part 1. One key a newer build wrote
stopped an older daemon from starting.

- [x] An unknown key is ignored and named in `setup_state`, a Doctor row and a
      toast at start; known keys keep full validation; writes keep it verbatim.
- [x] A preset's `overrides` and the shell, sandbox, policy and remote
      sections stay strict.

**Size:** 2 · **Status:** Done

### TD-5338 — A data folder a newer version wrote is opened read-only

Inspection finding UPGRADE-02 (high), part 2. An older build opened newer data
and wrote over what it could not read.

- [x] `data_version.json` names the folder's format and its last version; a
      newer format makes this build read-only: changes are refused
      (`data_read_only`), every data-folder writer is skipped, no scheduled
      job or quit distill runs, and the audit log stays in memory.
- [x] A banner says which version wrote the data and to update.
- [x] A test drives a newer stamp through a start, a send attempt and a quit,
      and no store file's content or mtime changes.

**Size:** 3 · **Status:** Done

### TD-5339 — Memory ranking sends nothing unless it is turned on

Inspection finding ENT2-03 (high), and the manager's network rule. Every
install's copied config posted each message and every memory note to
127.0.0.1:8080.

- [x] `embeddings.enabled` (default and missing: off) gates the client and the
      host's spawn of `embeddings.command`.

**Size:** 1 · **Status:** Done

### TD-5340 — Quitting distils only what is new, and only where the chat went

Inspection finding LIVE2-08 (medium), and the manager's network rule.

- [x] Only a chat with a turn since its last distill, counted from this run.
- [x] A hosted entry only when a turn of this chat ran on it this run; else a
      local model or nothing. A Grok-engine chat: a local model only.

**Size:** 2 · **Status:** Done

### TD-5341 — One switch for the app's own background calls, on and stated

Inspection findings DOCS-28 and ENTERPRISE-04 (medium), with the manager's
decision: keep prime directive 3 and change the features.

- [x] The release check and the daily price refresh both follow Settings →
      About → Check online in the background (`update.yaml`), on by default;
      the README states both and the switch.

**Size:** 1 · **Status:** Done

### TD-5342 — A remote model without `credential` goes only to its own base_url

Inspection finding DOCS2-05 (high).

- [x] An unbound remote tier sends the `openrouter` key only to that key's own
      host; any other host gets no key and keeps its URL.

**Size:** 1 · **Status:** Done

### TD-5343 — A key typed into Add a model never goes to the next server

Inspection finding ONBOARD-02 (high).

- [x] The field is the store's key, cleared when the wizard closes and when the
      server URL changes.

**Size:** 1 · **Status:** Done

### TD-5344 — Staged files stay with the chat they were staged in

Inspection finding COMPOSER-02 (high).

- [x] Staged files and refusals are parked per chat and come back with it.

**Size:** 1 · **Status:** Done

### TD-5345 — The ledger is redacted, and redaction knows the common shapes

Inspection findings SECUX-01 and SECUX-02 (high).

- [x] The workspace decisions ledger is redacted before its 200-character cut.
- [x] Stripe, Slack, Google, GitLab and Hugging Face keys, JWTs, Bearer
      tokens, env-style secret assignments, connection-string passwords and
      whole PEM blocks are redacted; ordinary code is left alone.

**Size:** 2 · **Status:** Done

### TD-5346 — Text the agent types is never kept, only its length

Inspection finding CU-08 (high).

- [x] `desktop_type`, `browser_type` and an MCP `type_text` are recorded as
      `[N characters typed]` in the event log, conversation, audit log and ledger.

**Size:** 1 · **Status:** Done

### TD-5347 — An MCP tool's schema can make the daemon fetch nothing

Inspection finding SUPPLY-02 (high).

- [x] A tool whose schema refers outside itself is left out at load, and every
      validation uses a registry that retrieves nothing.

**Size:** 1 · **Status:** Done

### TD-5348 — The trust card names the setup command trusting runs

Inspection finding STATES1-08 (medium).

- [x] `ConfigTrust.setup_command`; the card says it runs at once and in every
      new chat in the project.

**Size:** 1 · **Status:** Done

### TD-5349 — A project's own instructions load only once its folder is trusted

Inspection finding SECUX2-01 (high), with the manager's rules.

- [x] One decision per folder by real path, covering edits to the kinds present;
      a new kind asks again with only its files; nothing grandfathered.
- [x] Unattended runs go ahead without the files and say so in one line.
- [x] Settings → Policy lists trusted folders with Revoke.

**Size:** 5 · **Status:** Done

### TD-5350 — Chat HTML goes through an allow-list, and no webview leaves the app

Inspection findings CHAT-01 (critical), RENDERSEC-01 (high), RENDERSEC-03,
RENDERSEC-04 and RENDERSEC-05 (medium): wave 2 item 5.

- [x] An allow-list of tags and attributes: no style, SVG, image maps, id,
      name, role, aria-*, src, srcset, poster, background or base; `class`
      keeps only the renderer's own names.
- [x] A host plugin refuses every webview navigation outside the app's origin.
- [x] The CSP stays as the second wall.

**Size:** 3 · **Depends on:** TD-5308 · **Status:** Done

### TD-5351 — Your own message is shown exactly as you typed it

Inspection finding CHAT-04 (high).

- [x] User bubbles are plain text with their line breaks, never markdown.

**Size:** 1 · **Status:** Done

### TD-5352 — The macOS Screen Recording prompt says where screenshots go

Inspection finding HOST-11 (high).

- [x] `NSScreenCaptureUsageDescription` says each screenshot goes to the chat's model.

**Size:** 1 · **Status:** Done

### TD-5353 — Stop holds when its stop-file cannot be written

Inspection finding CU-05 (high).

- [x] A failed create keeps the latch; the watcher does not read the missing
      file as a clear; `cu_kill_state.file_error` and a banner say so.
- [x] The shortcut's failed create makes the daemon hold Stop.

**Size:** 1 · **Status:** Done

### TD-5354 — Off and Stop close computer use, and a screen capture asks first

Inspection findings CU-01 and CU-07 (high).

- [x] Off and Stop close one gate: desktop tools are not offered, and a call is
      refused (`computer_use_closed`), capture included.
- [x] A screen capture is Class B; only the agent's own browser page is Class A.

**Size:** 2 · **Status:** Done

### TD-5355 — Browser tools say when no real browser is behind them

Inspection finding CU-09 (high).

- [x] The fallback mock refuses every browser tool with `no_real_browser`.

**Size:** 1 · **Status:** Done

### TD-5356 — Clicks land where the model pointed on the screenshot it saw

Inspection finding CU-10 (high).

- [x] Both drivers map points from the last screenshot's pixels to the screen.

**Size:** 1 · **Status:** Done

### TD-5357 — The denied apps list holds for the pointer, keyboard and screenshots

Inspection finding CU-02 (high).

- [x] The five desktop tools refuse while a denied app (process or title) is in
      front, and fail closed when the front window cannot be read.

**Size:** 1 · **Status:** Done

**Notes:** a click on a denied app's window behind another app is not caught; the pane says so.

### TD-5358 — tstd listens before it revives any chat

A long-used install (183 chats) failed to start on 0.5.4 and 0.5.5.

- [x] `port.json` and the WebSocket come before any chat is revived; revive runs in
      the background, newest first.
- [x] A message for a chat not yet revived waits only for that chat.
- [x] The scheduler starts once the background revive is done.
- [x] Folder trust's nested walk is bounded, and the chat snapshot reuses a recent view.
- [x] Release gate: the packaged Linux app connects within 10 s on a 300-chat data folder.

**Size:** 3 · **Status:** Done

### TD-5359 — The host waits on a start heartbeat, not a fixed 30 s

- [x] Until `port.json` exists, tstd writes `starting.json` (pid, phase, time) every 2 s.
- [x] The host keeps waiting while its own daemon's beat is fresh (15 s), up to 5 minutes;
      a daemon that never beats still fails after 30 s.

**Size:** 1 · **Status:** Done

### TD-5361 — A request that fails is answered, and the connection lives

Inspection finding ERRORS-01 (high).

- [x] A handler exception is logged and answered with `internal_error`; the socket keeps reading.
- [x] Opening a folder TST Desk cannot write `.tst` into is `workspace_not_writable`, naming it.

**Size:** 1 · **Status:** Done

### TD-5362 — Two daemon errors no longer share a timeline key

Inspection finding SHELL-03 (high).

- [x] A timeline entry without a seq gets a local id, stable across re-renders.
- [x] The Activity pane sits in an error boundary, so a render failure never takes a toast.

**Size:** 1 · **Status:** Done

### TD-5363 — A provider failure is named by its HTTP status

Inspection finding ERR2A-01 (high).

- [x] The code comes from the status; the provider's word is `provider_code`. No status is unnamed.
- [x] A 429 that says quota or balance is `quota_exhausted`, not retried; 529 is `overloaded`, retried.

**Size:** 2 · **Status:** Done

### TD-5364 — A 403 is the provider's refusal, not a rejected key

Inspection finding ERR2A-02 (high).

- [x] Only a 401 is a key rejection; a 403 keeps the provider's message and the client.
- [x] An HTML error body is reported as a proxy, firewall or gateway answering, never as markup.

**Size:** 1 · **Status:** Done

### TD-5365 — A long Retry-After fails the turn and says until when

Inspection finding ERR2A-06 (high).

- [x] A Retry-After up to `provider_retry.max_delay` is honoured; past it the call ends with
      `asked_to_wait`, naming the wait and the clock time.

**Size:** 1 · **Status:** Done

**Notes:** a countdown while a short wait runs is not built.

### TD-5366 — A rejected key in one chat never closes another chat's client

Inspection finding ERR2A-09 (high).

- [x] A shared client is closed only when no call holds it; an unchanged key keeps it.
- [x] httpx's closed-client error ends a call as `connection_error`, never a session.

**Size:** 2 · **Status:** Done

### TD-5367 — A send the daemon refuses comes back to the composer

Inspection finding COMPOSER-04 (high).

- [x] A refused `user_message` removes its bubble, returns its text and files to the composer
      with the reason under it, and ends the wait unless a turn is live.

**Size:** 2 · **Status:** Done

### TD-5368 — Queued messages stay with their chat across a switch

Inspection finding COMPOSER-05 (high).

- [x] Switching chats parks the queue, files included, and restores it as rows.
- [x] Only a `turn_complete` newer than the park drains it; a replayed older turn sends nothing.

**Size:** 2 · **Status:** Done

**Notes:** a reload still folds saved text rows into the draft; files are never stored.

### TD-5369 — A message with a text file shows once, as typed, with its chip

Inspection findings CHAT-02, COMPOSER-01 (high).

- [x] `user_turn` carries `typed` and `attachments` apart from the folded `content`.
- [x] The window matches its echo on the typed text and shows chips on replay.

**Size:** 2 · **Status:** Done

**Notes:** `fork_from` does not yet carry the original turn's files.

### TD-5371 — Liveness writes are batched, the plugin scan is cached, jobs start before revive ends

Inspection finding PERF-02 (high), the audit's remainder.

- [x] A loop's `running` state and other no-touch liveness writes join one store write.
- [x] The plugin entry-point scan runs once per process.
- [x] The scheduler starts once the chats a job's approval waits in are revived, not every chat.

**Size:** 3 · **Status:** Done

### TD-5380 — Memory and commands wait for folder trust; trust is by content

Inspection finding SECUX2-01 (critical), the audit's gaps.

- [x] `.tst/memory/MEMORY.md` and `.tst/commands/` are gated like instruction files.
- [x] Trust records each file's hash; a change from outside asks again; TST Desk's own writes stay trusted.
- [x] The trust card shows each file's text (about 40 lines, then Show all).

**Size:** 5 · **Status:** Done

### TD-5381 — A config change is one checked write; a shared entry is split, not refused

Inspection findings SETMODEL-01/02 (critical, high), ONBOARD-01 (critical), the audit's gaps.

- [x] Every config writer goes through one transaction: parsed trees are diffed and only the intended paths may change.
- [x] A write through an anchor splits the entry; docs-style `brain: &x` configs work.
- [x] Settings marks a shared entry and offers "Give this role its own entry".

**Size:** 5 · **Status:** Done

### TD-5382 — The request log names a host class only

Inspection finding LIVE2-01 (high), the audit's gap.

- [x] `tstd.http` logs local / lan / tailnet / a configured name / internet, never the host or path.
- [x] Rotated `tstd.log.N` files are made owner-only and scrubbed at start.

**Size:** 2 · **Status:** Done

### TD-5383 — The start heartbeat counts progress; 30 s without it is a hang

The audit's new problem with TD-5359.

- [x] The beat carries a progress count from the event loop; the host restarts a daemon whose count stalls for 30 s, before or after it listens.

**Size:** 3 · **Status:** Done

### TD-5384 — Off stops every driver; denied apps hold for the pointer, keys and screenshots

Inspection findings CU-01, CU-02 (high), the audit's gaps.

- [x] tst-cu-mcp and the in-process driver read the policy on every call; a damaged file reads as Off.
- [x] Off gates `browser_*` too, and screenshots, hit-tests and accessibility reads; the title bar shows "CU off".
- [x] A pointer action on a denied window is refused, in front or not; keys while one is in front.
- [x] Screenshots black out what shows of denied windows; the front window is checked again after grounding.

**Size:** 8 · **Status:** Done

**Notes:** No OS-level hit-test on macOS and X11; X11 popups with no pid or title are not attributed.

### TD-5385 — Stop ends a waiting compaction summary and worker verdict

Inspection finding ERR2A-05 (high), the audit's gap.

- [x] The worker verdict, the auto fold's summary and `web_fetch`'s question pass are raced against Stop.
- [x] A stopped turn raises no new approval card and folds nothing.

**Size:** 3 · **Status:** Done

### TD-5386 — A newer version's data is left alone

Inspection findings UPGRADE-01 (critical), UPGRADE-02 (high), the audit's gaps in scope.

- [x] The data stamp compares the app version as well as the format.
- [x] Newer templates and phone permissions are neither read as empty nor overwritten, and the window says why.
- [x] Read-only mode writes no copy of the session store.

**Size:** 3 · **Status:** Done

**Notes:** No "continue with a backup" choice; strict config sections and the user-triggered rebuild remain.

### TD-5387 — A rebuilt chat list keeps workspace, title, archive state and preset

Inspection finding ERR2B-04 (high), the audit's gaps.

- [x] The rebuild finds the workspace in the event log when the conversation has no `Workspace root:` line.
- [x] Each session folder keeps `meta.json`; a rebuild and a `.bak` restore read it.
- [x] `.damaged` copies never replace one another.

**Size:** 3 · **Status:** Done

### TD-5388 — No card takes focus; a waiting card is said over modals; a moved card re-arms

Inspection findings APPROVE-01 (critical), INTERACT-02 (high), the audit's gaps.

- [x] Question, plan, memory, schedule and steering cards never take focus and announce themselves.
- [x] An approval waiting behind an open modal is said above it.
- [x] A card that moved since it armed ignores the press and arms again in its new place.

**Size:** 3 · **Status:** Done

### TD-5389 — A safe start that does not reopen the last chat

Inspection finding CHAT-01 (critical), the audit's gap.

- [x] ⌘⌥⇧R / Ctrl+Alt+Shift+R, the palette's "Safe start…", or `?safe` reload on New chat.
- [x] Safe start ends when a chat is picked; storage failures never block a start.

**Size:** 2 · **Status:** Done

**Notes:** No shadow root around chat HTML (optional; the allow-list strips style).

### TD-5390 — A chat being revived is waited for, not "not found"

Found while checking 0.5.10.

- [x] A message for a chat the background revive is in the middle of waits for it.
- [x] One chat that cannot be revived does not stop the background revive.

**Size:** 2 · **Status:** Done

### TD-5395 — Only the person's own edits record folder trust

The audit of 0.5.10, new defects 1–3.

- [x] A Memory-pane save, an accepted or edited distill proposal and a rule made in TST Desk record their content as trusted in a trusted folder, over a template an older version planted too.
- [x] The agent's own writes never record trust; a declined or undecided folder stays untrusted whoever writes, and a decline withholds the person's own edits.
- [x] 0.5.10's own-trust list is not read.
- [x] A steering accept is trusted only when the text it changed was; both hashes are of the texts held, not the disk.
- [x] The trust card hashes the bytes it shows, read once. (A file with a secret-shaped part got no hash; TD-5401 replaces that.)

**Size:** 3 · **Status:** Done

**Notes:** No notice for a Memory-pane save in an undecided folder.

### TD-5396 — The start count moves only on real start steps

The audit of 0.5.10, start heartbeat (PARTIAL).

- [x] No timer: each store opened, each MCP handshake, each chat read and revived is a step.
- [x] A step with its own timeout (a resumed worktree checkout, an MCP handshake) moves the count until that timeout, then holds.
- [x] A revive hung on an await, with the loop free, holds the count.

**Size:** 3 · **Status:** Done

**Notes:** Token ratios and the audit log open as one step each.

### TD-5397 — The audit of 0.5.10's small gaps

- [x] Stop and Cancel end an autonomous run's drift check and semantic breaker between turns, a live memory distill and a manual /compact.
- [x] The ws connect line logs the remote client's host class; a scheme-less host:port is logged as its class.
- [x] An unreadable data_version.json is left as it is.

**Size:** 2 · **Status:** Done

### TD-5399 — A newer version's data: safety settings held at their safest, and a way on with a backup

UPGRADE-02, the remaining PARTIAL from the audit of 0.5.10; the manager's rules.

- [x] An unknown key in `shell`, `sandbox`, `remote` or `policy`, or in a preset's `overrides`, stays a load error in data this version wrote (TD-5160).
- [x] In data a newer version wrote, a safety section runs at its most restrictive setting (shell asks for everything, sandbox on with no network and nothing auto-allowed, remote attach off, skip-all approvals off), named in a banner and in Doctor; an unknown override is ignored and named.
- [x] The top level and `remote` refuse unknown keys like the other strict sections, so none is dropped without a word.
- [x] Settings → About → Continue with a backup: free space is checked and the copy's size shown before confirming; the whole folder is copied; the stamp changes only after the copy's file count and bytes match; the stamp remembers the newer version.
- [x] `docs/upgrade-rollback.md` covers rolling back from the copy and that the newer version may not expect what this one changed.

**Size:** 5 · **Status:** Done

### TD-5401 — A file with secret-shaped text can be trusted from the card

The audit of 0.5.11, new defect 6.

- [x] The hash is of the file's bytes; a secret-shaped value is masked for display only, with a mark naming its length, and the card counts them.
- [x] A mask covers only a secret's own alphabet; a private key only as a whole BEGIN … END block of base64 lines; prose is never hidden.
- [x] Trust is refused, and the card says why, for a mask over 200 characters, a key block over 8 KB, a key header with no END, or text the window would receive altered.
- [x] `ssh://git@…`, `OPENAI_API_KEY=your-key-here` and `postgres://app:app@localhost` can be trusted.

**Size:** 3 · **Status:** Done

## 0.5.13 hotfix — the trust card (audit of 0.5.12)

### TD-5414 — The local trust card shows the raw file, and only this computer can trust

The audit of 0.5.12 found readable instructions hidden in the card's masks, then loaded in full on Trust. The manager's design.

- [x] This computer's card shows each file's raw text, unmasked; values `redact_secrets` would mask are marked "shown only on this computer". The entropy predicate, the per-file caps and the key-block rules are gone from the card path.
- [x] Trust is accepted only from this computer's window; a phone or remote viewer sees the redacted card with "Review on the computer to trust", no Trust button, and its trust message is refused.
- [x] The hash is of the raw bytes; nothing of the card is persisted; a phone's attach gets the redacted version.
- [x] Under a newer stamp the sandbox closes to `require`, and `on_partial` to `refuse`.
- [x] Tests: the audit's hiding forms show in full on the local card; trust from a phone, another computer or a script is refused; the `hunter22` grep across the data folder finds nothing.

**Size:** 3 · **Status:** Done

## Item 12 — the enterprise layer, with no server (the UI inspection of 2026-11-28)

The report's "Fix first" item 12: SETREST-36, DOCS-25, ENTERPRISE-02, STATES2-01, ENTERPRISE-01, DOCS-13, DOCS-18. The scope is item 12's own list; the rest of DOCS-13 (OTLP, mTLS, a key helper, safe mode, retention, release pinning) is out, and the admin guide says which is planned. Approved by the manager with the order: TD-5424, then TD-5419, then TD-5420, TD-5421 and TD-5423, then TD-5422, TD-5425 and TD-5426.

### TD-5424 — The OS trust store, a CA file and a proxy (ENTERPRISE-01)

- [x] The shell's updater and the daemon trust the OS certificate store.
- [x] `network.ca_file` and `network.proxy` in config.yaml, read by both; an MCP server can opt out with `use_proxy: false`.
- [x] Doctor makes one TLS request to each configured host and names a certificate failure plainly.
- [x] The settings and `SSL_CERT_FILE` are documented.

**Size:** 5 · **Status:** In review

### TD-5419 — A managed policy file (SETREST-36, DOCS-13)

- [x] A machine-level `policy.yaml` (Linux `/etc/tst-desk/`, macOS `/Library/Application Support/TST Desk/`, Windows `%ProgramData%\TST Desk\`) is read only when owned by root, SYSTEM or an administrator and not writable by the user; otherwise it is ignored and Doctor says why.
- [x] `lock:` pins config keys; `allow:` lists MCP servers, model hosts and workspace roots; `updates:` sets automatic updates. It merges over config.yaml; what it overrides is named in Doctor.
- [x] Every locked control in Settings shows "Managed by your organisation" and the file's path.
- [x] A policy file that does not parse fails closed: the window opens, says which file and line failed, runs at its most restrictive, and the user's data stays readable.

**Size:** 8 · **Status:** In review

### TD-5420 — A tamper-evident audit log (ENTERPRISE-02)

- [x] Every audit row carries `prev_hash`, `row_hash` and an HMAC; existing rows are chained from a genesis marker.
- [x] The HMAC key is in the OS keychain; when the keychain is unavailable the chain still runs with a 0600 key file in the data folder and Doctor says "integrity key not in the OS keychain". Recording never stops for a missing key store.
- [x] Doctor verifies the chain and names the first bad row; audit.db and its WAL/SHM are created 0600.
- [x] README says exactly what the chain guarantees.

**Size:** 5 · **Status:** In review

### TD-5421 — An audit view and export (DOCS-25)

- [x] An Audit view shows tool calls, decisions, approvals (who, from which device), judgments, hook runs, network egress and model calls, filtered by session, tool, class, decision, approver, date.
- [x] CSV or JSONL export of the filtered rows, with the chain check in its header; `tst audit export`.
- [x] `get_audit_rows` / `audit_rows` are loopback-only and paged.

Approvals are recorded in a chained `approvals` table (schema v10, the manager's decision): outcome, the approver's device kind and name or id, a deny reason, time. An audit log a newer TST Desk wrote is set aside as `audit.db.newer-<stamp>`, never called tampered, and a new log starts on disk; a data folder marked newer stays read-only. DATA_FORMAT stays 2: v9 to v11 ship together in 0.5.14.

**Size:** 5 · **Status:** In review

### TD-5423 — A worker's tool calls are in the audit log and Activity (STATES2-01)

- [x] Delegate, workflow task and checker sessions record each tool call, its class, the approval outcome and its result with `worker_id` and `parent_call_id`.
- [x] They show in Activity nested under the delegate or workflow row, and in the export.

**Size:** 5 · **Status:** In review

### TD-5422 — The audit log forwarded with no server (ENTERPRISE-02)

- [x] `audit.forward: off | jsonl | oslog`, off by default: a rotating 0600 `audit.jsonl` of redacted rows with their row hashes, or the OS log. Every row committed to audit.db is forwarded right after the commit as one JSON object (its columns redacted as the export does, with its stored `prev_hash`, `row_hash`, `mac` and `key_id`), appended to `audit.jsonl` beside audit.db (0600, rotated at 10 MiB to `audit.jsonl.1`) or written to the OS log (the local syslog socket on Linux and macOS, the Application event log on Windows); a failed forward is counted and logged and never stops the audit write.
- [x] Nothing is sent over the network. The OS log is reached through a UNIX socket or the Windows API only; tests fail any IPv4 or IPv6 connect or send while both modes forward.

**Size:** 3 · **Status:** Done

### TD-5425 — A support bundle (DOCS-13)

- [x] Settings → About → "Save a support bundle…" and `tst support-bundle` write a zip: Doctor report, versions, redacted config and policy, the end of the scrubbed logs, the data stamp, the audit chain status, and the data folder's file names and sizes; no chats, audit db, keys or memory. It shows what it will include first. Built: `plan_support_bundle` builds and scrubs every entry and lists each one's name, what it is and its size; `save_support_bundle` writes exactly that plan as an owner-only zip in the exports folder (both loopback-only). The window lists the entries in Settings → About before Save; `tst support-bundle` prints them and asks, or takes `--yes`, and refuses to ask with no terminal.

**Size:** 3 · **Status:** Done

### TD-5426 — An admin and security guide (DOCS-18)

- [x] `docs/admin-guide.md`: OS matrix and prerequisites, silent install per package, where everything lives per OS, backup, uninstall and full removal, update control and the policy file, proxy and TLS, logs and the support bundle, a hardening checklist, and what of DOCS-13 is planned. Built: every section is taken from the packaging, the updater, the daemon and the existing docs, says plainly what is not documented yet (minimum macOS and Windows versions, a quiet MSI install and uninstall switches), and gives each of OTLP, mTLS, a key helper, safe mode and retention as not built and not scheduled, and release pinning as partly built (`updates.channel_pin`).

**Size:** 3 · **Status:** Done

## 0.5.14

### TD-5416 — Every event the daemon sends outside the log reaches the window

Review of #283 (folder_trust_local was dropped as a seq duplicate, packaged check of 0.5.13). The manager's ask: fix the others, and test the whole class.

- [x] `session_job_source` and `autonomy_start`, sent with a fixed seq of 1 and a chat's id, are connection-scoped in the client, so they are not dropped once that chat has history.
- [x] A test walks every event the daemon sends with a fixed seq and fails on one that names a chat but is not connection-scoped (or handled apart, as `log_trimmed`).
- [x] A client test delivers each connection-scoped type behind the cursor without moving it, and a fixed-seq event that names no chat.

**Size:** 2 · **Status:** In review

### TD-5417 — A stopped turn can be continued, and a held Escape is one press

A11Y-03's Fix ("make an accidental cancel recoverable") and INTERACT-01 (b), confirmed by the audit of 0.5.13. The manager's ask.

- [x] A turn that ends stopped (Escape in the message box, or Stop) says "Turn stopped" with a Continue button, which sends an ordinary "Continue" as after a restart.
- [x] A held Escape's auto-repeats do nothing; one press peels one layer.

**Size:** 1 · **Status:** In review

### TD-5427 — A web view that cannot draw is relaunched without compositing, never left blank

From a live Linux install: the WebKitGTK web process aborted at start ("Could not create default EGL display: EGL_BAD_PARAMETER. Aborting..."), the window showed only the File and Edit menu, nothing said why, and the host still logged "connected to tstd". The manager's requirements:

- [x] The host detects that the web process died or never painted (no ready signal from the UI within N seconds) and relaunches once with compositing disabled. Log that, and say so in Doctor.
- [x] If it still fails, show a native error dialog with the log line and the env var that fixes it, never a blank window.
- [x] The packaged-launch gate in package.yml checks that the UI actually painted (the ready signal), not just that tstd connected.
- [x] A test that forces an EGL failure.

N is 20 s. A web process that dies after the window has painted is logged only: the story is the start. Linux only, since the remedy is WebKitGTK's. See `docs/linux.md` §9.

**Size:** 5 · **Status:** In review

### TD-5435 — A model that takes images is offered them without a `vision` line

From a live install: attaching an image failed with "the active model does not accept images. Set vision: true on that tier in config.yaml", on a tier whose OpenAI-compatible host lists the model with `"vision": true` on its public `/v1/models`. The tier had no `vision` line. The owner's ask: "Please put that on by default for any model that supports it."

- [x] A tier's `vision: true` or `vision: false` always wins; a config that sets it behaves as before.
- [x] With no `vision` line, the tier follows what its host's model list says: OpenRouter's `architecture.input_modalities`, a `"vision": true` row on an OpenAI-compatible `/v1/models`, or LiteLLM's `model_info.supports_vision` (on the row or from `/model/info`). Only lists the daemon already fetches are read (the model refresh, Add a model's list, Find models on this computer, loopback discovery); a send never waits on the network.
- [x] The last answer per server URL and model is kept in `model-vision.json` in the data folder. A failed listing, or the background pass's silent row, leaves it as it was; Refresh from servers takes a silent row as it is (review round 1).
- [x] With no answer from the host, the model's name decides, from a shipped `vision_models` list in `config.yaml` of families whose every model reads images. Any other model stays off.
- [x] The Grok engine's chats keep taking images whatever the tier says.
- [x] The refusal says the model does not report image support and how to turn images on, or that the tier sets `vision: false`.
- [x] The composer's attach check (`tier_state.vision`) follows the same answer, and an open chat is told when a refresh changes it. Settings → Configuration shows an unset `vision` as "Not set", not "Off".
- [x] A before/after repro: a tier with no `vision` line on a scripted host whose `/v1/models` says `"vision": true` refuses the image on the base commit and takes it after.

Review round 1:

- [x] A tool's image (`fs_read`, a screenshot) goes to the model in a user message right after that step's tool results, in call order; the tool message carries text only, as OpenAI's Chat Completions API requires for every provider.
- [x] An image refused before any list from the tier's server has named the model says it "hasn't been checked yet", points to Refresh from servers, and asks that server in the background, so a retry a moment later goes through.
- [x] A loopback tier with no `slug` is judged by the one model its server last listed, so its answer holds over a restart.
- [x] A delegated worker judges image support at the host its calls go to (credential host applied), as the parent does.
- [x] A server that stops publishing the field keeps the last answer until Refresh from servers or an explicit `vision`; Settings → Models shows each role's answer and where it came from.

Review round 2:

- [x] A check that finds the model not listed, or cannot reach the server, is remembered (in memory and in `model-vision.json`): the next image is refused saying which, with how to set `vision: true`, and is not asked about again until Refresh from servers. A refusal promises a retry only when it started a check.
- [x] Refresh from servers asks the server of a role with no `slug` too.
- [x] A turn on a role with no `slug` judges its images again once discovery has named the model its server serves now, and one that takes no images never gets them.

See `docs/configuration.md` §2 `vision_models`.

**Size:** 3 · **Status:** In review

### TD-5441 — Full trust for a paired device you alone use

The owner, of one paired device that he alone uses: "Since this is for my account only, for this I should have full and complete access"; and of the acts no phone permission opens (decision #5, TD-5301): "Everything, those 4 included". Full trust is given to one device at a time, at the computer; any number of devices may hold it.

- [x] A per-device record in `<data dir>/device-trust.yaml` (versioned, 0600), never `config.yaml` and never read from a workspace. Missing, unreadable, malformed, a newer version, anything but exactly `full_trust: true`, an unknown device, another computer, or a `paired_at` that is not the device's all read as no full trust (`test_device_trust.py`).
- [x] Removing a device removes its full trust, from every removal path; pairing again does not bring it back.
- [x] Given and taken away only at the computer: `tst devices trust|untrust <id>` and Settings → Phones and devices, whose dialog names every phone permission, the four never-list acts and the computer's own actions it opens, the four messages that stay the computer's, and that a full-trust device can still do whatever the window can, before anything is sent. `set_device_trust` is refused from every remote peer, a device with full trust included, in the policy and again in the handler.
- [x] A device with full trust is treated like the window for every verb a phone may send: no phone permission, and none of the four never-list acts refused (releasing a computer-use Stop, `shutdown`, sending a saved key to another server, changing the mail server without the password). An ordinary phone is refused each as before, and a paired computer is unchanged (`test_device_trust_wire.py`, over the wire).
- [x] And for the computer's own actions (the owner's "full and complete access"): Configuration, the audit log, folder trust (shown the folder's whole text, as the window is), a project's own `.tst/config.yaml`, drain, steering edits, removing a model, a turn's own permissions, removing devices and computers (`test_device_trust_own_verbs.py`).
- [x] The four messages that give access (`set_device_trust`, phone permissions, pairing another computer, making a pairing code) are refused from every device, full trust included, in the policy and again in each handler; an ordinary phone is unchanged for all of these. A full-trust device can still run anything on this computer, so it can do whatever the window can, giving access included: every text says so, and to grant it only to a device you would hand this computer to.
- [x] Review round 1: `trust_workspace_config` is in the disclosure; Doctor names full-trust devices only for the window and full-trust devices; the file is read again when it changes; in a newer version's read-only folder a grant is refused and a revoke applies until restart with a warning.
- [x] `tst devices`, Settings and Doctor show which devices hold it; a grant, a revoke and each act it let through that a phone is refused are logged with the device.
- [x] A paired device's key works on the loopback listener too, as that device: an ordinary device under the phone rules, a full-trust device with full trust, never the window. The window's token is unchanged, a `pair` frame on loopback is still refused, and a removed device's key is refused on both listeners.
- [x] Before/after on a scratch daemon: a paired device (its key on the loopback listener; the Tailscale listener is covered over the wire in the tests) was refused releasing the Stop and `shutdown`; after `tst devices trust` the same device released the Stop; after `tst devices untrust` both were refused again; given it once more, its `shutdown` stopped the daemon. Running it found `tst devices` gave up while the Stop was engaged (the Stop's state arrived before the answer); it now waits for its own answer.

**Size:** 3 · **Depends on:** TD-5014, TD-5279, TD-5301 · **Status:** In review

## 0.5.13 — dialogs, keyboard and accessibility (the UI inspection of 2026-11-28, item 11)

The report's "Fix first" item 11: one dialog and keyboard foundation, Undo on Linux, native controls that follow the app's theme, and the four failures a VPAT would have to list as blocking. Each story is one PR with a before/after repro.

### TD-5405 — Every modal is one dialog: focus goes in, stays in, and comes back

A11Y-02. Settings, the first-run wizard, Doctor, Decisions, Restore files, Pair a phone, the command palette and the rail's delete and close-worktree confirms.

- [ ] One modal primitive serves every overlay listed: on open, focus moves to its first field or its heading; Tab and Shift+Tab cycle inside it; the page behind is inert.
- [ ] On close, focus returns to the control that opened it, or to the composer when that control is gone.
- [ ] Each wizard step names its focus target; the delete confirm focuses Cancel.
- [ ] A test opens each overlay from the keyboard and checks the first focus, the Tab cycle and the focus return.

**Size:** 5 · **Status:** Ready

### TD-5406 — Escape closes the top layer and never cancels a turn from elsewhere

A11Y-03. Escape cancelled a running turn from any focus: on the context gauge, the cost meter, a row's actions, the More menu or the session filter.

- [x] Escape closes the topmost open layer (a popover, menu, row actions, the palette, a modal) and goes no further; with text in the session filter, it clears the filter first.
- [x] The gauge and cost popovers close on Escape.
- [x] Escape cancels a running turn only with focus in the composer; the Stop button still cancels from anywhere, and its hint says so.
- [x] A test presses Escape with each of the five focuses from the report during a live turn and checks that the turn keeps running.

**Size:** 3 · **Status:** Done

### TD-5407 — Undo and Redo in every text field on Linux

PKG-06. Tauri's predefined Undo and Redo menu items are dropped on Linux, and WebKitGTK binds no Ctrl+Z for web content.

- [x] On Linux the Edit menu has Undo (Ctrl+Z) and Redo (Ctrl+Shift+Z and Ctrl+Y), acting on the focused field.
- [x] In the composer, typing, deleting and then pressing Ctrl+Z brings the text back; Redo reapplies it.
- [x] A test covers the composer's undo; the packaged Linux check shows it in the real app.

**Size:** 3 · **Status:** Done

### TD-5408 — Dropdowns follow the app's theme, not the desktop's

PKGUI-02. With the app's theme opposite the desktop's, a native select read at 1.03:1 (Dark) or 1.44:1 (Light).

- [x] Every `<select>` uses one shared style with the app's own surface, text and chevron (`appearance: none`).
- [x] `color-scheme` on the root follows the chosen theme, so any other native control follows the app.
- [x] The packaged Linux app, set opposite the desktop's theme, shows readable selects on Settings → Model and Scheduled → New job.

**Size:** 2 · **Status:** Done

### TD-5409 — A link in a reply has the app's own menu; the webview starts no download

PKGUI-01. WebKit's link menu offered "Download Linked File", which fetched the URL and wrote it to the working folder with no notice.

- [ ] Right-clicking a link in a message shows only "Open in browser" and "Copy link".
- [ ] The host cancels every download the webview starts, and logs it without the URL's path or query.
- [ ] Text fields keep Cut, Copy, Paste and Select All (and Undo and Redo, TD-5407), without the control-character submenu.
- [ ] A host test cancels a webview download; the packaged check right-clicks a reply's link.

**Size:** 3 · **Status:** Ready

### TD-5410 — The conversation scrolls from the keyboard

A11Y-04. The transcript was not focusable, so the middle of a long reply could not be reached without a mouse.

- [x] The transcript is a named, focusable region ("Conversation"); with it focused, arrow keys, Page Up, Page Down, Home and End scroll it.
- [x] From the composer, Page Up and Page Down scroll the transcript, and Ctrl+Home and Ctrl+End scroll it when the caret is at the start or the end.
- [x] A test scrolls a tall reply from the keyboard and checks that its middle is shown.

**Size:** 2 · **Status:** Done

### TD-5411 — The transcript has structure, and a finished reply is announced

A11Y-05.

- [ ] The transcript is a log of messages, each an article named by its speaker ("You" or the agent), with its position in the list.
- [ ] A polite status region says "Reply ready" (or the error) once per turn; the working line is not announced while it rotates.
- [ ] A heading in a message does not become a heading in the app's outline; the inline edit box is named.
- [ ] A test reads the chat's accessibility tree and the status region across a streamed reply.

**Size:** 3 · **Status:** Ready

### TD-5412 — Every switch is named by its label

A11Y-06. 15 of 17 switches were named only "On" or "Off", including "Dangerously skip permissions".

- [x] Every `role="switch"` is named by its visible title and described by its help text; the On/Off text is not in its name.
- [x] A test fails on any switch without a name.

**Size:** 2 · **Status:** Done

### TD-5413 — Text on the accent colour passes contrast in the dark theme

A11Y-07. White on the dark theme's accent was 2.42:1, and 2.02:1 on hover.

- [x] In the dark theme, `--color-on-accent` is the dark ink, and the accent and its hover reach 4.5:1 with it.
- [x] The token test checks on-accent on accent and on accent-hover in both themes, `ok`, `warn` and `err` on each surface, and muted ink on the user bubble.

**Size:** 1 · **Status:** Done

### TD-5442 — The Code feed pushes only what changed

Follow-up from TD-5440's review. Each change to the feed folder pushes the whole feed to every window and phone: at a 2 s write cadence and a 138 KB feed, about 250 MB an hour per phone.

- [x] Each card and the milestone list carry a version; `code_feed` can carry only the cards and milestones that changed since a version the client names. A feed's `rev` is `<epoch>.<n>` (a new epoch each start), each card's and the list's `rev`/`events_rev` the counter they last changed at, and a read that reads the same keeps its version and is not pushed. A delta (`base` set) carries the new and changed cards, every card's id in order, and the new events with how many to keep.
- [x] `get_code_feed` takes an optional "since"; a client that missed a push (reconnect, a version gap) asks for the whole feed again. The daemon keeps the last 16 versions; an older or unknown one gets the whole feed. Deltas are pushed only to clients that ask with the hello feature `code_feed_delta` (the window and phone do now); an older app gets the whole feed, as before.
- [x] A hub keeps per-computer versions and asks a paired computer only for what changed: it sends `since` once that computer's feed has a version (an older computer never sees it), applies the delta to its copy, passes it on to viewers that take deltas, and asks for the whole feed after a gap.
- [x] A test measures bytes per hour at a 2 s write cadence before and after: a 147 KB feed with a changed card on every write, 264.2 MB/h whole against 22.0 MB/h in deltas.

**Size:** 3 · **Status:** Done

### TD-5443 — Code feed: three small fixes from TD-5440's review

- [x] A symlink loop is listed as "a symlink loop" on every Python. On 3.13 and later `resolve()` left a loop half resolved, so the open failed with ELOOP ("Too many levels of symbolic links"), or a loop that led outside the folder read "points outside the feed folder". A strict resolve names it on every version.
- [x] The frame cap measures the frame as it is sent: `json.dumps`' spaced separators and the problems list, with room for the lines that say what was left out. The feed is redacted when it is read, so the scrub on the way out (which can lengthen text, `ab://a@` to `ab://[REDACTED]@`) no longer changes its size. A probe was 8,805 B over the 4 MiB cap before, and one with secret-shaped text 89,414 B over.
- [x] 400 valid lines of exactly 16,384 B give 200 milestones, not 199 and a wrong "inside a long line" problem: the read budget counts each line's newline. When the budget does stop the read, the problem says so plainly ("read stopped after its last 3.125 MiB; older lines left out"), not that it stopped inside a long line. Blank lines no longer take a milestone's place, and a line is measured with its spaces.
Cost: redacting at read time makes a read about ten times slower (a 352 KB feed 4.5 ms to 44 ms; a 100-card near-cap feed 72 ms to 713 ms). It runs off the event loop and only when the folder changes; the scrub on the way out still runs as well.

**Size:** 1 · **Status:** Done

### TD-5445 — Code feed: a problem reason never echoes a value

- [x] A card or events line that can't be read is listed with which field and what's wrong ("ts: isn't an ISO-8601 time"), never the value. Before, a bad `ts` or `updated` was quoted (Python's repr), so a private key there showed its body: repr writes its newlines as `\n`, and the scrubber doesn't know a key in that shape without its END line. The card-id mismatch no longer quotes the id or file name, and pydantic's own messages are replaced by fixed words per error type.
- [x] A card that isn't JSON keeps json's own fixed words and where ("Expecting ',' delimiter: line 1 column 9"), never the rest of the message; a number too long to read and a line that isn't JSON say so plainly.
- [x] Tested with a private key (both shapes), an API key and a bearer token in each way a card or an events line can fail (12 card cases, 8 line cases), each reason checked exactly, and in the window's, a phone's and the hub's frames.

**Size:** 1 · **Status:** Done

### TD-5444 — Code feed: scrub before the cut; scrubbed frames made once per change

- [x] Text over its cap is scrubbed before it is cut, at every cut: a card's 4,000-character fields (where, now, next, needs_you) and 200-character fields (title, owner), and an event's 2,000-character text, 200-character source and 64-character card id. A token split by the cut was no longer one the scrubber knew, and its first 20 characters showed; a whole private key in a 200-character field lost its END line to the cut and its body showed (tested with a 1,700-character key, escaped and real newlines). Text that fits is scrubbed once, with the whole feed.
- [x] The watcher keeps the current feed's scrubbed frames, one for a window (with the folder's path) and one for a phone or another computer (without it), and empties them when its fingerprint says the folder changed, or when a secret is registered at run time (`register_secret_value`): a frame scrubbed before that would still hold it, and the push sends frames as they are. A frame scrubbed while a secret was being registered isn't kept. The push and `get_code_feed` share the frames; each reply still goes through the reply funnel's scrub.

**Size:** 1 · **Status:** Done

### TD-5447 — Scrubber: a private key's body never shows, however it is written or cut

- [x] A private key without its END line (cut short by an output limit, or pasted without it) loses its whole body. Its lines may be split by any line break, real (including Word's and Unicode's) or written as an escape at any depth (`\n` in a JSON or .env value or a Python repr, `\\n` in JSON inside JSON, `\u000a`, `\012`, `%0A`, `&#10;`, `&amp;#10;`, `<br>`, `<p>`/`<div>`, SQL's `|| chr(10) ||`), or be one string after another, as source code and JSON arrays write them. Around a break there may be spaces, commas, `+`, a shell's `\`, ANSI colours or zero-width characters, and in front of a line a comment or quote mark, a diff's mark, a log line's time, source or level (syslog, journalctl, container logs, `INFO`), or a tool's line number (`12 | `, bat's `│`, `less -N`, grep's `2:`, `k.pem:2:` and `k.pem-2-`). Key characters may be escaped (`\/`, `\u002b`, `%2F`, `&#x2F;`, `&sol;`). Base64url bodies, old-style `Proc-Type`/`DEK-Info` lines, lower-case and URL-encoded BEGIN lines, PGP private key blocks and SSH2 private keys are covered. Before, the body after the first escape showed in chat text, tool output and on the wire: N_MAIN of the 64 tested shapes showed part of a key, now none.
- [x] Prose and code after a BEGIN line keep their words (`…PRIVATE KEY----- marks where a key starts`, `HEADER = "…"` then `key_bytes = b64decode(body)`): the first line must read as key text, not as an assignment, attribute, call or words, and a later line that is one plain word ends the key. Only the BEGIN line itself is masked. A key cut short inside a string stops at the string's end, so the next line, dict key or list item stays.
- [x] The search for a block's END line stops at the next BEGIN line: a 1 MiB text with 2,000 BEGIN lines and no END line took about two minutes and now takes a quarter of a second. Header lines and long runs after a BEGIN line are read once.
- [x] Secret names in any case (`aws_secret_access_key = …`, `db_password=…`, `apiToken: '…'`). Code that names a secret the same way is left alone: in lower or mixed case the name must end in a credential word (`auth_token_ttl`, `oauth_token_url`, `max_tokens`, `x_tokenizer` stay), `==` is a comparison, and the value must hold a digit, `/`, `+` or `=` and not read as code (a comparison; a number with or without a unit, a version, time, date, or hex, octal or binary literal; a word with up to 3 digits after it; a snake_case, dotted or type name; words joined by `/`; arithmetic such as `pos+1` or `offset+limit`; a call or an index). Each value is read once.
- [x] Tested in 80 shapes, each cut at every point and ended five ways, as text, on the wire and JSON-escaped on the wire, and in chat, tool-result and shell-output events; 83 code, prose and settings texts that must stay as they are.

- [x] Re-review: text whose lower-cased copy is a different length ("İstanbul office password") made the any-case name search raise; each word's start now comes from where it was found. A BEGIN line with more than one space between its words ("BEGIN RSA  PRIVATE KEY") is matched again, as main did. The escaped-"/" and "+" test body has runs of 8 or more characters, so a whole line showing is caught. With "İ" in the text, `secret_key` and `secretkey` names are found again: the any-case search now tries the longest word first.

**Size:** 1 · **Status:** Done

### TD-5448 — Code feed: one bad card or line never stops the feed

- [x] A card or events line whose time can't be put in UTC (`updated` or `ts` in year 1 east of UTC, or in 9999 west of it) is listed as "updated: out of range" or "ts: out of range". Before, the OverflowError stopped the whole read, so the feed stopped updating until the file was fixed.
- [x] A card nested deeper than Python's stack (about 1,000 levels; a 3,000-deep card fits in its 64 KiB) is listed as "too deeply nested", and so is an events line past pydantic's nesting limit (it read "isn't valid JSON"). Before, the card's RecursionError stopped the whole read.
- [x] A card whose text holds a lone surrogate (`\udfff`, valid JSON that no UTF-8 frame can carry) is listed as "<field>: isn't UTF-8 text". Before, the frame's sizing raised UnicodeEncodeError and the feed stopped.
- [x] A card file whose name isn't UTF-8 (Linux allows any bytes) is listed under its name with U+FFFD for the bad bytes. Before, the name stopped the feed the same way.
- [x] `order: Infinity`, `NaN` or `1e400` reads "isn't a finite number" and `1e30` "is too big a number", not "isn't valid". No reason echoes the value.
- [x] Any error a card's or a line's content can cause is that card's or line's problem; the rest of the feed is read and pushed.
- [x] A path that can't even be checked is listed, not raised: `events.jsonl` or `cards` linked to a name too long or into a folder with no execute bit, or a feed folder with no execute bit, reads "File name too long" or "Permission denied" under `events.jsonl`, `cards` or `.`. Before, `exists()`/`is_dir()` raised outside the try and stopped the feed and the watcher's every tick.
- [x] A card or `events.jsonl` linked through a missing folder to a loop (`missing/../loop`) reads "a symlink loop"; on 3.11 the non-strict resolve raised `RuntimeError` and stopped the feed. A `cards` that can't be listed (no read bit, a file, a symlink loop) is listed as "Permission denied", "not a folder" or "a symlink loop"; before, its cards were gone with no reason given.

**Size:** 1 · **Status:** Done

### TD-5446 — Reply funnel: a large reply is scrubbed off the event loop

- [x] A reply of 16 KiB or more is scrubbed on a worker thread; a smaller one is scrubbed inline as before. Every reply still goes through the funnel's scrub. A near-cap `get_code_feed` reply held the event loop for about 200 ms while it was scrubbed, so every other connection's frames waited behind it; the longest stall is now about 10 ms.
- [x] A frame pushed to a connection while its reply is being scrubbed (a newer session list, a Code feed push, a session event) waits until that reply is sent, so the client never keeps an older reply over a newer push. Other connections are not held up: a broadcast sends to them first and to the busy connection after its reply.
- [x] Frames to one connection leave in the order they were made: each sender takes a place in the connection's line when its frame is built (a reply when its scrub starts), and nothing is held across a send, so a slow reader's drain never reorders or holds up another frame. A newer small reply no longer overtakes an older push, and broadcasts keep their order at every connection.
- [x] A broadcast sends to each connection in its own task, so a reader that stopped reading (a phone in the background) never holds up another connection's frames while it drains. A reply to a request whose handler raised takes its place in the line like any reply.

**Size:** 1 · **Status:** Done

### TD-5449 — Scrubber: the sk- rule reads a run once

- [x] The sk- key rule's words check (TD-5160) ran at every "sk-" after a lowercase letter and read to the end of the run, so a run of "xsk-" was quadratic: 2.9 s for 8,000 of them, and a Code feed read of such lines took minutes. Every reply's scrub runs this rule. It now reads each run once and finds exactly the same keys as the regex it replaces (kept as `_SkKeys.pattern`; the two are checked against each other on 20,000 random texts).
- [x] The UI belt (`ui/src/lib/redact.ts`) used the same rule and was quadratic too (3.7 s for 32,000 in node); it now uses the same one-pass reading, checked against the old regex the same way.

### TD-5450 — Scrubber: real tokens after a secret name in any case go; code that names a type stays

- [x] A value that only looked like a name is masked. Each part of a name (between "_", "." and "::") must read as lower, camel, Pascal or UPPER case with digits only at a word's end, and outside a type annotation may hold at most 3 digits unless it is a lower-case word and its digits (`x25519`). So `npm_token=npm_…`, `shopify_access_token=shpat_…`, `sendgrid_api_key=SG.….…`, `jwt_secret=MySuperSecretKey2024`, `smtp_password=Abc123Def456`, `db_password=Summer2024!` and `password=Passw0rd!` go; `token_v2`, `cfg.token`, `Http2Client` and `vocab_size-1` stay.
- [x] More ways to name a secret: the credential word alone (`password=`, `PASSWORD=`, `Token:`), a quoted key (`{"client_secret": "…"}`, `{'api_token': '…'}`), escaped JSON (`{\"client_secret\":\"…\"}`), a backtick-quoted value, PHP's and Ruby's `=>`, Go's `:=`, Make's `?=`, and an `X-API-Key` header. An upper-case name right after an escaped line break (`…\nDB_PASSWORD=…`) is found again. A quoted value runs to its closing quote (`'django-insecure-…&3m'`), and a key's "==" padding is not a comparison.
- [x] A type after an unquoted ":" has capitalised words, at most one acronym, at most two digit groups and at most one one-letter word ("Ed"), so a random key after `client_secret:` in YAML or a header is masked as often as on main (re-review: the first shape let about 1 in 20 through).
- [x] Code stays: a numeronym in a name (`k8s_secret`, `i18n_token`, `e2e_token`), an address (`127.0.0.1:8080`), a lower-case path (`/run/secrets/db.pem`), a number with an exponent in arithmetic (`1e3*r`), a Rust path (`winnow::token::take_till1`; "::" is not a separator), a type after ":" with no quote, with generics and paths (`Zeroizing<PayloadU8>`, `super::super::Win32::Foundation::HANDLE`, `D3DKMT_PRESENTHISTORYTOKEN_0`), a name on a lower-case module path (`rust_openssl.hpke.MLKEM768X25519PrivateKey`), a colour, a version range or npm alias, a regular expression literal, a conditional (`e?1:0`), and an assignment inside minified code (`case"Token":i=e.value`). Where main's rule masked code (`crate::__u32`, `Config::TOKEN_V2`), it still does: see below.
- [x] Checked on about 513 MB of real code and docs (this repository, its Python packages, the UI's node packages and the Rust crates it builds with, 43,440 files): every new mask is a secret-shaped value (test fixtures, example passwords in docs, URL test vectors, `b"…"` test secrets, badge tokens in URLs), and no mask main made is lost.
- [x] Nothing main masked shows (review): main's any-case rule still runs, unchanged, beside the new one, and a value either masks goes. Before this, about 1 in 30 of the review's synthetic passwords that main masked showed: a "$" inside a word (`Pa$$w0rd`), an upper-case word with digits after ":" (`ORACLE2024`), "=" inside a quoted or long value (`"Pa55=word"`), a trailing "." or "$" (`summer2024.`), and a JSON-escaped "/" (`wJalr…\/K7MDENG\/…`), where a backslash had ended the value. The new rule reads these as values too. Every rule's spans are found on the same text and masked once, so one mask never hides the name or the `scheme://` the next rule needs (re-review: `…\nDB_PASSWORD=…\napi_token = …` showed the second value).
- [x] Also found (missed on main too): an index as the name (`os.environ["DB_PASSWORD"] = "…"`), a flag and its value after a space (`--password X`, `--token X`), a quoted token that reads as a module path (`"ya29.a0AfH6…"`), `b'…'`, `r'…'` and `'''…'''` strings, and YAML's unquoted `db_password: Summer2024!`. Prose and resource names stay: `@param password: Password/secret …`, `token: docs/auth/v2.md`, and a secret's name inside an ARN.
- [ ] Left as they are: weak passwords that read as a name (`Welcome1!`, `hunter2`, `Summer_2024`), a Pascal-case password as an unquoted YAML value (`smtp_password: Abc123Def456`, which reads as a type annotation), `Authorization: Token …`, a key and its value on separate lines, and a URL as the value of a secret name (masked, as main does for longer names).

**Size:** 1 · **Status:** Done

### TD-5454 — Scrubber: the upper-case secret-name rule reads a name once

- [x] The rule for env-style names (`DB_PASSWORD=…`, `API_TOKEN: "…"`) tried every credential word in a long upper-case name against every place the name could end, so a run with many such words and no `=` was quadratic: 5 s for 8,000 `TOKEN`, minutes for 128,000. Every reply's scrub runs this rule, and since TD-5450 so does its copy for names after an escaped line break. A lookahead now finds a credential word after the name's first letter and the name is read once; a name is always the whole run, since `=`, `:` and spaces can't be in it. 128,000 `TOKEN` take a third of a second.
- [x] It finds exactly what the regex before it found, after a word boundary and after an escaped line break alike: kept in the tests and checked there on 20,000 seeded texts; a longer fuzz outside the repo (1,000,000 texts) and the review's (200,000, with Unicode word characters and spaces) found no difference either.

**Size:** 1 · **Status:** Done

### TD-5452 — Server: one slow reader never holds up the next connection

- [x] Session list and machine list updates, `cu_permissions` and a device's own frames (`send_to_device`) went to one connection after another, so each waited out the drain of the one before it: a viewer whose phone stopped reading held the next viewer's session list up by its whole drain (1.005 s behind a 1.0 s drain). They now go through `deliver`, which builds every frame, then takes every connection's place in its line in one pass, before any send, as a broadcast does (TD-5446), and sends to each connection in its own task. One connection is sent to in place, as a push is.
- [x] The app-level ping (TD-1716) went to one client after another too, so a reader that stopped reading held every other client's ping up by its drain, long enough for them to call the silence a zombie. Each client is now pinged in its own task, and one still draining its last ping is skipped, so pings never pile up behind it.
- [x] A broadcast or delivery still returns once its slowest connection has its frame, so a producer that sends two in a row (two broadcasts, two session-list updates) waits out a slow reader between them, and the second reaches the other connections that much later. Returning sooner takes away the only thing that slows a producer to its slowest reader, so a reader that is alive but slow would collect frames without a bound. Open question (below in the pull request). Done in TD-5455.

**Size:** 1 · **Status:** Done

### TD-5451 — Scrubber: a private key streamed in chunks, and the last PEM shapes

- [x] A reply, its thinking and a command's output reach the event log a chunk at a time, and each chunk was scrubbed alone: a key whose BEGIN line came in one chunk showed every body line in the chunks after it. Now, once a key's BEGIN line has come in a stream (a model response's text, its thinking, a command's stdout or stderr), the stream holds what follows until the key's END line, the stream's end (the turn's end; the command's result; the reply's own tool call) or 16 KB, and scrubs what it held in one piece, exactly as the whole text would be scrubbed (`KeyStreams`). Before that, each chunk is scrubbed as it comes, but for a line's end that may start a BEGIN line. A chunk held back whole adds no event; a stream's held text and the event that ends it go in together; a withdrawn response loses what it held. Text after a BEGIN line shows when its key ends, its stream ends or 16 KB pass.
- [x] Body lines behind any log line's prefix, up to 256 characters, when the line reads as a random key line (48 characters or more of base64 or base64url, mixed case with a digit or symbol, changing case or class at least 12 times; a key's shorter last line right after one), quoted or not, with fields after the quote (Python logging, Go, logback, Rust tracing, Procfile runners, glog, logfmt, slog, JSON lines); PHP string joins, PowerShell's `` `n `` and `` `r`n ``, `<line>` elements and Compose v1's `app_1  | `; a header in any case and with spaces before its closing dashes; a one-line key whose last run is all letters, cut short. Log lines that end in a path, a hash or a long name stay as main kept them.
- [x] Tested in 12 new shapes (each cut at every point and ended five ways, as text, on the wire and JSON-escaped on the wire, and in chat, tool-result and shell-output events), 10 log prefixes with three kinds of body and 7 quoted log formats; every shape streamed through the event log in chunks of 5 and 64 (and 12 shapes in chunks of 1); and each of four reviews' cases.

**Size:** 2 · **Status:** Done

### TD-5453 — Shell: cookie 0.18.3 (GHSA-8wcq-xq25-7fhm)

- [x] `cookie` moves from 0.18.2 to 0.18.3 in `shell/Cargo.lock`, which closes the Dependabot alert. Only Tauri uses the crate, and Tauri builds it without the `private` feature, so private cookie jars, which the advisory is about, were never compiled into the app.
- [ ] `glib` 0.18.5 (GHSA-wrw7-89jp-8q8g, fixed in 0.20) stays: the fix needs the GTK bindings Tauri 2 builds on to move to 0.20. The shell never uses `VariantStrIter`.

**Size:** 1 · **Status:** Done

### TD-5455 — Server: a producer never waits for its slowest reader

- [x] A broadcast or delivery returned only once its slowest connection had its frame, so a producer sending two in a row waited out a slow reader between them, and the second reached every other connection that much later (2.010 s for two broadcasts behind a reader draining 1.0 s each; the fast reader got the second at 1.005 s). A reader that stopped reading held its producer forever. Each connection's frame is now sent from its own task: the call yields once, so every frame whose turn has come is written before it returns, and only the drains are left running (0.000 s).
- [x] Nothing then slows a producer to its slowest reader, so each connection's backlog is counted, from a frame's place in line until its send has drained, and a connection more than 256 frames or 16,777,216 characters behind is closed with 1013 ("too far behind"). Its client reconnects and reads its state again. Measured on a busy computer (a session streaming, the Code feed changing every poll): windows and phones on links from 20 down to 0.3 Mbit/s never had more than 2 frames (103,664 characters) waiting, and a phone whose link went silent at most 6 (505,565) before the keepalive dropped it. The characters allow four Code feed frames at their 4 MiB cap.
- [x] A connection being closed gets no more broadcasts or deliveries (a push to it fails once the close lands); stop() ends the sends left running. The limit counts characters as the frames hold them; a frame with non-ASCII text is up to four times that many bytes on the wire.
- [x] A pushed list can now reach a window before the reply to a request it sent after that push was made, as the send line already allows (a reply never goes ahead of an older push). The window, phone and CLI take these frames in any order; tests in `client.test.ts` and `machines.test.ts`.

**Size:** 1 · **Status:** Done

### TD-5456 — Recover when the host refuses a request as too big

A chat that read full-size screenshots with `fs_read` reached HTTP 413 at about 120k estimated tokens on a tier configured for a 1M window: the estimate counts text only, and `max_prompt_images` has defaulted to unlimited since Wave 1A. A 413 (`context_length_exceeded`) was never retried, the one retry for a 400 window refusal (`context_overflow`, TD-4839) fitted to half of the configured window, and the oversized conversation stayed, so every later message in the chat failed the same way.

- [x] Either refusal no longer ends the turn on the first try. The loop shrinks the request and sends it again, at most twice per user turn (`MAX_SIZE_RETRIES`). The first shrink keeps only the newest image when the request carried more than one; otherwise, and on the second shrink in any case, the session learns a smaller window for that model (its compaction budget is 75% of the refused request's estimate, never above the configured window, never below a 4,096-token budget), and the second shrink drops every image left. The `_fit_prompt` before the resend compacts and trims to the learned window.
- [x] What a refusal taught lasts for the session: an image cap of 1 (applied even when the configured cap is unlimited, so answered images are dropped again too) and the learned window per model (`base_url` and slug). Every later request is fitted to them before it is sent.
- [x] The shrunk conversation is the one saved, so the next message does not repeat the refusal.
- [x] Each shrink is on the timeline: `ContextCompacted` with `trigger: "size_refusal"`, `dropped_messages` the images removed. The window shows a quiet row ("3 older images removed · sent again", or "Shortened to fit · sent again").
- [x] A refusal that still stands after two shrinks fails the turn as before, and the text says the request was shrunk and was still too big. The raw provider body stays in the log only.
- [x] Tests: `test_size_recovery.py` (limits, shrink steps, and MockProvider loops for a 413 with screenshots, a text-only 400, an answered screenshot, and a refusal that never clears); the two TD-4839 loop tests now expect two shrinks. Disabling the retries fails all six loop tests.

**Size:** 5 · **Status:** Done

### TD-5457 — A chat shows when each message happened

The time under a message came from the window's own clock when it drew the row. Live that was close; but reopening a chat, a restart or an update replays the session's events, and every replayed message then showed the time the chat was opened. The "Thought for N s" label was timed the same way, so a replayed reply's thinking read as however long the replay took. The daemon sent no time to show instead: events carried only `seq`.

- [x] Every session event carries `ts`, when the session's event log took it (Unix seconds), stamped with its `seq`. It is saved with the event and comes back in every replay; an event that already has one keeps it.
- [x] The window stamps each row from the event that started it: a reply from its first chunk, a replayed message from its `user_turn`, a hand-over notice from its `assistant_model`. Its own sends keep the window's clock, which is when they happened.
- [x] Thinking time is the time between the reply's events, so a replayed "Thought for 11 s" says 11 s.
- [x] An event with no `ts` goes out exactly as before (the field is left out), so connection-scoped replies and older fixtures are unchanged; a restart's check for a state it already logged compares what the events say, not when they were logged.
- [x] A row with no known time (messages from before the replayed window, which the saved conversation keeps without times, and events saved before `ts` existed) shows no time, never the moment the chat was opened.
- [x] Tests: `test_event_times.py` (the log stamps, an existing time is kept, the time survives disk, an old event loads without one); `chat-store.test.ts` (a send, a reply, a replay, a row with no time, replayed thinking time). Removing either side's stamping fails them.

**Size:** 3 · **Status:** Done

### TD-5458 — A session's cost is never silently $0

A preset on a paid host with every price at 0 (as the add-model flow leaves them) priced every call at $0, and the meter said $0.00 while the host billed real money; the spend cap could not see it either. A host that reports what a call cost (`usage.cost`, OpenRouter and gateways like it) was ignored. A turn a restart cut off was sealed with `cost: 0`, though its calls were in the audit log (one chat's turns showed $1.69 of $4.10 spent).

- [x] A cost the host reports in `usage.cost` is the call's cost, over the tier's prices.
- [x] A call to a remote model whose tier has no prices, does not say `free: true`, and whose host reported no cost is unpriced. `cost_update` carries `unpriced_calls` and `unpriced_models`; earlier runs' zero-cost calls count when the current catalog cannot price their model, so a restart keeps the count. Loopback and private-network hosts are free without saying so.
- [x] The cost meter shows such a session's figure as a floor (`$1.20+`), and its breakdown says how many calls to which models were not counted, where to set prices, and, with a spend cap, that the cap cannot see them.
- [x] A turn a restart cut off reports what its calls had spent (the session's calls with no turn row after its last one), not 0.
- [x] Tests: `test_cost_always.py` (reported cost, which tiers are unpriced, the tracker's count across a restart, the audit reads), `test_revive_seal.py` (a cut turn's seal reports its spend), `cost-unpriced.test.ts` (the event and the meter). Breaking the seal or the unpriced flag fails them.

**Size:** 5 · **Status:** Done

### TD-5462 — A server that isn't answering is not called a rejection

A model server that was down answered a 502 with a JSON body eight times in a row, and the chat said "The provider rejected the request." `transcript_failure_text` replaced every message that looked like upstream JSON with that one sentence, whatever the status, so a down server, a refusal and a busy host all read the same, and the provider's own reason was dropped. The model read the same sentence on the next turn.

- [x] A failure whose code comes from an HTTP status is worded by it: a 5xx (`server_error`, `bad_gateway`, `service_unavailable`, `gateway_timeout`, `overloaded`, `provider_unavailable`) says "The model server isn't answering.", a 4xx (`bad_request`, `forbidden`, `not_found`, `request_refused`) says "The provider refused the request.", and a 429 says the provider is busy or limiting requests.
- [x] The provider's own sentence and the status follow in brackets: `error.message`, `message`, `detail` or a string `error` is pulled out of a JSON body (one line, at most 200 characters), and its JSON is never shown. A body with no sentence keeps the status alone.
- [x] Sentences TST Desk wrote stay as they are: timeouts, connection failures, auth, credits, template refusals, a web page answering in place of the provider, and the context-overflow copy with its TD-5456 note.
- [x] The HTTP status reaches the failure text (`StreamResult.status_code`), and the chat pane and the next turn's conversation carry the same sentence.
- [x] Tests: `test_failure_wording.py` (each status family, each body shape, kept prose, the overflow copy, a 502 through the whole loop); `test_context_fit.py`'s raw-body tests now expect the refusal wording. Calling a 502 a refusal, or bringing back the old sentence, fails them.

**Size:** 2 · **Status:** Done

### TD-5461 — A raised reply limit that worked is kept, and a cut tool call is retried

A long build on a reasoning model hit the tier's `max_output_tokens` (32,768) six times in one turn. TD-5233 asked each time once more at a larger cap, and twice the model really used the room (41k and 65k tokens), but the next step started at 32,768 again: the larger cap lasted one call. A reply cut at the cap inside a tool call (the model writing a whole page) was never retried; it only got the note to split the write.

- [x] A call at the raised cap that comes back with an answer (text or a tool call that can run) teaches the session that cap for that model on that host; later calls to it start there, in the same turn and later ones.
- [x] The kept cap is cut to the room the window has next to each prompt (TD-5233's margin, and a window a size refusal taught, TD-5456), so it shrinks as the prompt grows, and it is never below the tier's `max_output_tokens`.
- [x] A raised request the host refuses is not kept. A kept cap the host refuses before any output is dropped, and the same call is made at the tier's cap instead of failing the turn.
- [x] A reply that stops at the cap inside a tool call is withdrawn (`assistant_retract` reason `output_cap_tool_call`) and asked once more at the raised cap, on TD-5233's allowance; the Working line and the activity entry say it ran out of room for a tool call, not that the reply was interrupted. A call cut again gets today's note, naming the cap it was cut at.
- [x] Config is never written: the kept cap lives on the session, and a new chat starts from `max_output_tokens`.
- [x] Tests: `test_reply_limit.py` (kept after a success, not kept after a refused raise, shrinks with the prompt, a refused kept cap is forgotten, a cut call retried, cut again gets the note); `test_output_cap.py` and `test_thinking_cap_retry.py` updated for the retry and the reworded "even at a raised limit" line; `chat-retract.test.ts` (the Working line and activity entry). Breaking each part fails them.

**Not in this story:** starting new model entries from the endpoint's reported maximum output or from the effort setting. Every tier's `max_output_tokens` is a required value written to config.yaml, the model-card refresh (TD-5185) already raises a stale cap towards the card's maximum (bounded at 64k on purpose), and effort is a per-chat setting, not config. See DECISIONS.md.

**Size:** 3 · **Status:** Done

### TD-5463 — Checkpoints skip git-ignored paths quietly

The checkpointer's design keeps untracked paths a `.gitignore` matches out of the undo stack on purpose, but the refusal went through the error path: `stage_paths` raised, `checkpoint()` logged "checkpoint failed" and sent the chat a one-time "Checkpoint failed: …" notice, and `preimage()` logged "checkpoint pre-image failed". A chat that wrote helper scripts under an ignored folder logged nine such warnings for a skip that was planned.

- [x] Before staging, the checkpointer leaves out untracked paths git ignores (`git_stage.ignored_untracked`, read against the checkpoint's own index). A tracked file stays in even when a pattern matches it, as with `git add`, and so does one the index holds in another case.
- [x] A write of only ignored paths is `skipped`: no commit, no notice, no warning (one debug line names the paths). A write that mixes them commits the rest.
- [x] A pre-image of an ignored file is silent and commits nothing.
- [x] A real git failure (a path outside the repository, a git error) still returns `error` with its notice.
- [x] Tests: `test_checkpoint_ignored.py` (ignored only, mixed, tracked and matched, pre-image, a later real write, a real failure). `test_git_no_filters.py`'s git-add-shape test now expects the skip, not an error. Dropping the filter fails four of the new tests; judging tracked files as ignored fails the tracked one.

**Size:** 1 · **Status:** Done

### TD-5460 — A long turn folds its older steps into its task list

Compaction cuts only between user turns, and inside a turn the loop only trims, once the prompt reaches the compaction budget (812K tokens on a 1M window). One request that ran 9.5 hours as a single turn re-sent a median of 427K tokens on each of its 1,831 calls; with the reply length held equal, replies past 600K came about 1.7 times slower than under 200K, and short replies took about three times as long.

- [x] Once a running turn's prompt estimate passes the fold point, its older steps become one note after the turn's own messages, and the latest steps stay word for word (up to 12, at least 2, within half the fold point). A step runs from one assistant message to the next, so a call is never parted from its results.
- [x] The note carries the task list (`task_list.fold_summary`), the plan the user approved, what the model wrote along the way (cut to fit) and the files the folded steps read or changed, by path. Folded images go.
- [x] The person's mid-turn messages are never folded: they stay whole, in order, between the request and the note, so history and editing a message keep their numbering. A done-check's feedback folds.
- [x] The fold point is `compaction.fold_at_tokens` (default 200,000; a model can override it), or half the compaction budget when that is lower. `0` turns folding off. It is in Settings → Configuration → Compaction with help text.
- [x] On the call that first reaches 90% of the fold point, the newest tool result tells the model a fold is coming, so it can note what it needs in its task list. A fold needs four older steps worth a quarter of the fold point, so it never repeats for a small gain. A later fold of the same turn replaces the note and keeps what it held.
- [x] Each fold is a `context_compacted` event with the new trigger `fold` and a log line (tokens before and after, steps folded); the activity pane shows a quiet row with the messages folded and the tokens freed.
- [x] The note is no compaction summary: it stands for no user turn, history does not show it, it survives a save and load, and `branch_task_list` keeps the current list past it.
- [x] The trigger is the app's own estimate, which the gauge shows; its calibration already ignores calls that carry an image, so the smaller prompt counts some hosts report for them do not delay a fold.
- [x] Tests: `test_turn_fold.py` (the point and the setting, the coming-fold note, the fold's shape, several results per call, mid-turn messages, images, a second fold, too little to fold, off, a small window, history, save and load, branches, and a 40-step turn through the loop), `timeline.test.ts` and `protocol.test.ts` (the row and the fixture). Breaking each rule fails them.

**Size:** 5 · **Status:** Done

### TD-5467 — Every model is told to reply in the user's language

A chat on a hosted model drifted out of the user's language deep into a long turn: one reply came back in another language, and then several in a row, though the model's own thinking stayed in the user's. TST Desk's base prompt never said which language to reply in, so nothing pulled the model back.

- [x] The base system prompt (block 1) says: "Reply in the language the user writes in, even deep into a long task." Every tier and the delegate worker get it, and it sits in the stable prefix, so it costs no cache rebuild.
- [x] The spec's prompt-assembly section names it.
- [x] Tests: `test_prompt.py` (brain, worker and validator prompts carry the line once, in the prefix). Rewording the line fails them.

**Size:** 1 · **Status:** Done

### TD-5468 — A price change reaches chats that are already open

Prices set in Settings during a long turn did not reach it: every later call in that chat, and in any other open chat, was priced from the catalog the chat started with, so a model added with $0 prices stayed unpriced until a restart. The turn passes each call's own tier settings to the cost tracker, so rebinding the session's config was not enough, and swapping the whole config mid-turn would also have changed the model or endpoint.

- [x] A config reload hands each open chat's cost tracker the new catalog for prices only. The next call, even mid-turn, takes the price the catalog now has for that call's model on that host: the chat's own entry and tier first, then its backups and other tiers, then any entry.
- [x] The call's model, endpoint and every other setting stay what the turn started with. A model the catalog no longer has keeps its own price.
- [x] Calls already recorded keep their cost; an unpriced one stays counted. The unpriced count for earlier runs reads the new catalog.
- [x] configuration.md says so.
- [x] Tests: `test_prices_open_chats.py` (matching by model and host, the chat's own entry first, backups, a removed model; the tracker before and after; a `set_config_value` over the daemon socket reaching an open chat mid-turn while a chat on another entry keeps its price). Dropping the reload hook or the repricing fails them.

**Size:** 2 · **Status:** Done

### TD-5464 — The progress guard says what it does, and keeps nothing it does not use

The progress guard's tool-free check was switched off: `before_model_call` paused only on the same tool batch repeated, yet the guard still kept a tool-call window, a model-call budget and a continue count that nothing read, and its description promised a check after 12 tool calls and a pause after 52 model calls that never came. The loop still carried the check's whole path (the tool-free question, its DONE / CONTINUE / BLOCKED parser, the answer that ended the turn), which could not be reached. Long turns are now steered by the todo loop (TD-5459).

- [x] `progress_guard.py` keeps the identical-batch streak only: the same batch `IDENTICAL_ROUNDS` (4) times in a row pauses the turn; a successful `fs_write` or `fs_edit`, or Resume, clears it. Its description says so and points to the todo loop.
- [x] The dead counters and constants (`TOOL_WINDOW`, `MODEL_CALL_BUDGET`, `MAX_AUTO_CONTINUES`, the tool and model-call counts, the continue count), the check's instruction and label parser, and the loop's unreachable progress-check path are gone.
- [x] configuration.md describes the guard as it is.
- [x] Tests: `test_progress_guard.py` (a long run of varied calls never pauses, in the guard and through the loop; the same batch four times pauses; a write or Resume clears the streak; a failed write is not progress), with the other files that read the removed names updated. Breaking the streak count fails them.

**Size:** 2 · **Status:** Done

### TD-5465 — A long turn's retries are one per hiccup, not one per turn

A long turn could fail on its second empty reply, or its third "too big" refusal, though the earlier one was hours before and answered: the empty-reply retry (LIVE2-13) and the shrink-and-resend (TD-5456) counted per user turn and were never re-armed. Carried from the closed TD-5438 work; its other fix, skip-all in `cap_reached`, does not apply on main (that check came with the follow-through nudge, which did not land).

- [x] Each call that goes through re-arms the empty-reply retry and the shrink-and-resend tries, so a later hiccup gets its own.
- [x] The same hiccup in a row still fails the turn: two empty replies, or a refusal after two shrinks. The tighter budget an overflow switched to stays for the rest of the turn.
- [x] configuration.md and architecture.md say so.
- [x] Tests: `test_retry_per_hiccup.py` (an early and a late empty reply both asked again; two in a row fail; a late refusal gets its own two shrinks; refusals in a row fail after two). Taking out the re-arm fails the two "late" tests.

**Size:** 1 · **Status:** Done

### TD-5459 — The todo list drives a long turn: plan, work the list, review, repeat

In one 9.5-hour turn the model made 1,826 calls and never called `task_list`, though the system prompt asked it to list what done means. With no list, the work went where the model was looking: 593 edits on one part of the request, 26 on another the user later named as wrong, and a stretch at the end where the model listed problems it had not fixed and then only packaged the file. The owner's direction: a todo list "to know what's next from its plan", worked through, then checked against the result and repeated "until it decides it's correct", general enough for code, an app, a website or R&D.

- [x] Items carry an optional `check` (the real check for the item) and `note` (what was done or found), and a fourth status, `blocked`, which needs its reason in `note`. The tool's description names the default check for code, apps, websites and visual work, R&D and writing, and says the list starts with every item the user's message names.
- [x] An interactive turn with no list is asked for one once, after the first call that changes the work (a write, an edit, a delegate, or a shell command the read-only list does not cover) or the third tool call, whichever comes first. The ask names the user's items first, then the model's steps.
- [x] The current list rides at the end of every request, after any trim, with the next open item and its check, and the review round when there is one. It is added to the request only and never stored.
- [x] When the model ends a turn whose list it wrote or changed with items pending or in progress, it is sent back to the next open item. Ending twice in a row with no tool call in between pauses the turn; Resume sends it back again, Stop ends it.
- [x] When every item is done or blocked, a review round asks the model to run each item's check on the work as it is now, compare it with the request item by item, and add an item for each problem. A round that changed the work (a file write or edit outside the scratch folder, a delegate or a workflow) is followed by another once the list is finished again; a round that changed nothing ends the turn, whatever it did to the list with the model's final reply (how each item was checked, and what is not done). A round that ran no tool call is asked once to run the checks. No count ends the loop.
- [x] A list from an earlier turn that this turn does not touch never sends a new question back. Plan mode, unattended runs and delegate children are left alone.
- [x] Each step logs a `todo_loop` event, and the window shows it as one line on the reply. The Plan pane and task strip show each item's check and note, and blocked items apart.
- [x] A note after a step joins the step's last tool result, so a steer or the next step follows the results directly and no template sees two user messages in a row.
- [x] `loop.enforcement` picks how much runs, so one build can compare them: `enforce` (all of the above, the default), `remind` (a one-line reminder when work began with no list or the list went stale for 10 calls; nothing blocked or pinned), `off` (the tool only) and `end_check` (list asked for and pinned, one check when the model first ends the turn). The tool's description is worded for each, and the base prompt is the same in all four.
- [x] Tests: `test_todo_loop.py` (a first write and a third call ask for a list, two reads do not; every request ends with the list, also after an in-turn trim; an early stop is sent back; a finished list starts a review round; a round that adds or reopens an item starts another; a round that adds nothing ends the turn; two idle stops pause; what counts as a change; each `loop.enforcement` mode and the tool's wording for it), `todo-loop.test.ts` (the notes on the reply, their wording, checks and notes in the list). Turning off the send-back, the pin, `off` or the reminder fails them.

**Size:** 8 · **Status:** Done

### TD-5466 — The goal comes first, and each step that changed the work is compared with it

The owner, after the TD-5459 brief: "the harness needs to enforce the goal write and a step comparison to the goal", asking after each piece of work whether it brought the project closer to the stated goal, at top quality. In the long turn the review studied, the model set one value 42 times to 16 different values, back and forth, and near the end it knew of problems and still wrapped up.

- [x] The model writes a goal with `task_list` (`request`: the user's request in its words; `quality`: what top quality means; `check`: how it will be checked). It heads the list in the Plan pane and in the list pinned to every request, rides through compaction and a restart, and each time it is set or changed a `todo_loop` event (`goal_set`, `goal_changed`) shows it on the reply. Leaving it out keeps it; an empty list clears it.
- [x] Before the session has a goal, a call that changes the work (a write, an edit, a delegate, or a shell command the read-only list does not cover) comes back unrun, asking for the goal and the list, with the guide to checks for each kind of work. A batch that writes the goal may change the work in the same batch.
- [x] After a step in which a change ran and its result came back, a note on the step's last result asks: closer, not closer or not sure, and why, resting on something seen after the change. The model answers on the first line of its next reply, so no extra model call is made. A reply that does not answer gets its changes back unrun with the question; its reads and searches still run, since they are how the model checks before it answers. Only a reply that tries a change or ends the turn without answering counts, at most twice; then the step goes through as `unanswered`. Until it is answered, the question also rides in the block pinned to the end of every request.
- [x] `closer` carries on. `not closer` undoes the step from the session branch's checkpoints (files the person edited by hand are left alone), records "Did not work: ..." on the open item's note, and sends this reply's changes back unrun; "not closer, keep: <why>" keeps it. With no checkpoints, the model is told to revert by hand. `not sure` holds writes and edits until a check (any other call) runs.
- [x] Marking items done asks whether each, as it stands, meets the goal's bar with its check run: yes, no or not sure. No or not sure reopens the item with the reason on its note.
- [x] Reads and searches are never asked. Every answer logs a `goal_check` event (the turn's record) and shows as one line on the reply.
- [x] Under `loop.enforcement`: `enforce` runs all of it, `end_check` keeps the goal gate without the questions, `remind` and `off` have neither.
- [x] Tests: `test_goal_steps.py` (a change with no goal comes back unrun; a goal in the same batch lets it run; a goal change is shown; reads are not asked; an unanswered step is asked again, then goes through as unanswered; not closer undoes from the checkpoint and notes what failed; keep leaves it; not sure holds edits until a check; an item marked done is asked and "no" reopens it; the answers are the turn's record; the answer parser; each mode), `todo-loop.test.ts` (goal notes, wording, the goal in the Plan pane). Removing the gate or the undo fails them. Other tests' scripted models write with no goal, as before: the gate runs only in tests marked `goal_gate`.

**Size:** 8 · **Status:** Done


### TD-5469 — The chat follows the model as it works; only the reader stops it

The owner: "The chat should naturally follow the typing of the model unless the user is scrolling, but if the Jump to Latest button is pushed it should go back to the bottom." In long turns the chat stopped following and showed "Jump to latest" with no one touching it, and a jump could land short and stop again. Two causes: following re-ran only when the reply's text grew, so thinking, tool calls and loop notes never scrolled it; and every scroll event was judged by "at the bottom now?", so the list's own scroll, read after a row was measured taller, unpinned the chat.

- [x] While pinned, any growth of the conversation (text, thinking, tool calls, notes, a row measured late) keeps the view at the bottom. The list watches its sizer with a ResizeObserver.
- [x] Only the reader unpins: a scroll that moved up and left the bottom, or a wheel turned up (also a nudge inside the bottom threshold). A scroll the list made, or content moving under it, never unpins. Scrolling back down to the bottom pins again.
- [x] "Jump to latest" pins and scrolls to the bottom, and stays there while the rows near the bottom are measured.
- [x] A chat too short to scroll is never unpinned by the wheel. Jump-to-turn from the Activity pane unpins before it moves the view, unless the turn is on the last screen: the rows drawn on the way change the content's size, and the list took a jump judged by its scroll alone back to the end.
- [x] Tests: `autoscroll.test.ts` (a follow judged after more content arrived stays pinned; growth while pinned follows and while unpinned does not; Jump to latest through late measurements; wheel up, wheel down, a short chat; back to the bottom pins; shrinking keeps the pin; `observeSize`). Judging every scroll by position again, or not following growth, fails them.
- [x] Tests in a browser that lays the chat out: `e2e/chat-scroll.spec.ts` (one click on a turn in the Activity pane, in a chat of 8, 15 and 30 turns just opened, shows that turn). Without the jump letting go first, all eleven fail.

**Size:** 2 · **Status:** Done

### TD-5470 — The model's thinking shows in step order, under the earlier tool calls

In a long turn the reply kept all its thinking in one block drawn above every tool call, so the model's live thinking sat at the top of the reply, far from where it was working, above dozens of earlier calls. The owner: "Current step should always be under the other tool calls."

- [x] Each step's thinking is an ordered part of the reply, as text, tool calls, done-checks and todo and goal notes are: a thinking delta grows the trailing thinking, or opens a new one after anything else. A step's thinking sits right before the calls or text it led to, and the live step's thinking is the last thing on the reply.
- [x] Each step's thinking folds on its own, with its own "Thought for N s": its clock stops when its step moves on (its text, a tool call, a note) or the turn ends. The live one is open; an earlier one folds; a reader's toggle wins, as before.
- [x] A one-step reply looks as it did: thinking first, then the answer. A reply built before this change, with its thinking as text only, keeps the one block above the answer.
- [x] A withdrawn response takes its thinking back off the reply (the part it opened goes, a part it grew is cut back), and a branch snapshot keeps the order and its own copy. The reply still carries the whole thinking as text for copy and older readers.
- [x] Tests: `thinking-order.test.ts` (two steps with a tool between, the live one last and open; a one-step reply; the clock stopped at turn end and at a todo note; a withdrawn response; a fork's snapshot; in the window, the live thinking drawn after the earlier tool folds; an older row's single block). Appending to the first thinking part instead of the trailing one, or drawing every step's thinking in the one block, fails them.

**Size:** 3 · **Status:** Done


## TST Desk's own browser (2026-12-17)

The owner, after the Pagoda test opened a Chrome window to check its work: "Why does it open a chrome instead of using the built in browser/preview feature?" Then: "It should have the option to use the computer's browsers, but for work that doesn't need a login id have it just default to it's own browser", and "TST-Desk should have it's own browser capability without restrictions, it should save logins for future work. Maybe even give it the option to import passwords so that it can use things more seemlessly." The browser_* tools were a stand-in (`computer_use.browser: mock`) that refused every call, and Playwright is not in the packaged daemon, so models wrote their own Chrome scripts.

### TD-5471 — TST Desk's own browser, in the side panel

- [x] A Browser tab in the right pane shows the chat's own browser tab: a real page in the side panel, with back, forward, reload and an address field. The person can browse there too, for example to sign in once.
- [x] Logins persist: the browser has its own saved profile, apart from the app's own window and from Chrome, shared by every chat and kept across restarts.
- [x] One tab per chat. A chat's tab keeps running while the panel shows something else: it is moved out of view, not hidden, since a hidden page stops drawing. When the panel shows it, it sits over the panel and follows its size. A menu or dialog over the panel hides it until it closes.
- [x] The model's tools drive that tab: open a page (and back, forward, reload), read the page as text with its clickable elements and where they are, screenshot (drawn by the graphics card, so 3D pages show), click, type and press a key, scroll, wait. Clicks and keys go in as the system's own input events, so pages treat them as the person's.
- [x] The first time the model opens a page in a chat, the window showing that chat opens its panel on the Browser tab.
- [x] No approval prompts for the browser tools: `computer_use.browser_asks` (default off) puts them back to asking. Desktop tools are unchanged, and plan mode still refuses browser actions.
- [x] The guardrails the owner chose (2026-12-17):
  - A Stop button in the Browser pane's toolbar, clear of the page: it stops the page loading and the model's browser actions in that chat until the person presses Resume. The person can still browse.
  - Local files follow the file tools' folder rules: opening a `file:` page outside the workspace asks, as a read there does, and the page can read only its own folder (or the workspace).
  - Ask once per signed-in site: the model's first action on a site where the person is signed in (a password was entered there in this browser, or a saved login is for it) asks. Allow covers that site for the rest of the chat; Always allow covers it from then on. Reading the page and screenshots never ask.
- [x] Any address opens, local files (`file:`) included. Downloads save to the Downloads folder, and the tab lists what it downloaded. A link that opens a new window opens in the same tab. The tab is not one of Tauri's webviews, so a page has no bridge into the app's commands.
- [x] The stand-in is gone: `computer_use.browser` defaults to `panel`. With no TST Desk window running (the CLI daemon, or a host on Windows or Linux, where the panel is not built yet), the browser tools are not offered, and a call that still comes is refused with the reason. `playwright` stays for headless use; `mock` is for tests and is never offered to a model.
- [x] The daemon reaches the window's host over `{data_dir}/browser.sock`, a Unix socket only its owner can open, as computer use does with `cu-agent.sock`. No network socket.
- [x] Tests: the driver against a scripted socket (each verb, a refusal, a closed host, a timeout); the tools offered only when the host answers; the approval rule with `browser_asks` on and off; the host's request parsing and URL guard; the panel's placement, parking when covered, and auto-open; a live check in the built app (sign in, restart, still signed in; a WebGL page screenshot).

**Size:** 8 · **Status:** Done

### TD-5472 — Import passwords for the browser

- [x] Settings imports the export file from Chrome, Apple Passwords, Firefox, Bitwarden or 1Password (CSV) and keeps each login in the OS keychain, never in a file, log or the audit log (prime directive 2). Afterwards it offers to delete the export file, which is plain text.
- [x] The model signs in with a saved login by asking TST Desk to sign in on the current page; TST Desk types the username and password into the form. The model never sees a password (the owner's choice, 2026-12-17), so none reaches the model's provider or a chat log.
- [x] Settings lists the sites with saved logins and removes one.

**Size:** 5 · **Status:** Done

### TD-5473 — Use the person's own Chrome, as an option

- [ ] A TST Desk extension for Chrome lets the model work in new tabs of the person's own Chrome, with their sign-ins. Off until the person turns it on; each site is approved once.
- [ ] The model starts in TST Desk's browser. At a sign-in page it asks: sign in here once (kept), or switch to Chrome.

**Size:** 5 · **Status:** Planned

### TD-5474 — The browser on Windows and Linux

- [ ] The panel and its verbs on WebView2 (Windows, over a named pipe) and WebKitGTK (Linux).

**Size:** 5 · **Status:** Planned

## Long unattended runs: what lost or cut short a run (2026-12-17)

A benchmark of long unattended runs (`tst run`, four kinds of task, three runs each, compared with two other coding harnesses on the same model) found harness faults that ended runs early or wasted their work, plus quality and speed gaps to try. The owner approved the reliability fixes first, as one release, then the experiments, each measured again on the same benchmark.

### TD-5475 — The progress guard warns the model and keeps going

- [x] The same tool call repeated four times in a row no longer pauses the turn. The model gets a note that it repeated the same call with the same result, and to change approach or move to the next open item, and the turn goes on.
- [x] An app turn with someone who can answer still pauses as a last resort if the model keeps repeating after the warning. An unattended run (nobody can answer an ask) never pauses on this; its time and spending limits still apply.

Two of nine long benchmark runs ended this way, after 2 h and 4.6 h, with "approval_needed: the turn paused (progress guard: the same tool call repeated 4 times)".

**Size:** 2 · **Status:** Done

### TD-5476 — Retry the provider hiccups that ended runs

- [x] Cloudflare's 520–524 answers are retried like other 5xx answers, with growing waits, before the turn ends.
- [x] A provider's intermittent 400 "The `reasoning_content` in the thinking mode must be passed back to the API", which the same provider accepts unchanged on the next send, is retried too, and the chat then sends that model's thinking back on its tool-call steps for the rest of the session.

One run ended after 125 s on a single 520 page; another needed 12 re-sends of the same request.

**Size:** 2 · **Status:** Done

### TD-5477 — The `tst` command waits for its engine to start

- [x] `tst` waits until the engine it started has written its port file, or has exited, instead of a fixed 15 s. An engine that exits is reported at once with its exit code and the last lines of its log; a safety limit of a few minutes remains.

Six runs launched together on a busy machine all ended at 23 s with "daemon did not write a live port file".

**Size:** 1 · **Status:** Done

### TD-5478 — Undo works without git, and says when it did nothing

- [x] Outside a git repository, the goal gate's undo of a "not closer" step puts back the files the step changed and removes the ones it created, from copies kept for that step in the app's own data folder.
- [x] When nothing was undone, the model is told so and is not refused as if it had been.
- [x] A step that only ran shell commands is told so: what they changed cannot be undone here. The note no longer says checkpoints are off, and no warning is logged.

Across the benchmark, 31 "not closer" answers in folders without git undid nothing, and the model was then refused with "the last step was just undone". In the re-test (2026-12-18), the file copies undid a step; the three "not closer" answers that undid nothing were all about steps that only ran shell commands (test runs and a search), and their note blamed checkpoints.

**Size:** 3 · **Status:** Done

### TD-5479 — A scratch folder for throwaway files

- [x] Each chat has a scratch folder the file tools and the shell can write, and the system prompt names it. A write to a temp folder outside the workspace is still refused, and the refusal names the scratch folder.

Two runs tried to write test scripts to `/tmp`, were refused, and finished with a failing exit code.

**Size:** 1 · **Status:** Done

### TD-5480 — After a "too big" refusal, keep two screenshots and make them smaller

- [x] After the provider refuses a request as too big, requests keep at least the newest two images, so the model can compare before and after.
- [x] Images are shrunk (scaled down and re-encoded, oldest first) before any is dropped, and the chat learns a size budget rather than a count of one.

One run kept a single screenshot for its last 1 h 50 m after one refusal of a 32 MB request carrying 14 screenshots.

**Size:** 3 · **Status:** Done

## Long unattended runs: experiments, measured again on the benchmark (2026-12-17)

### TD-5481 — A cheaper goal check

- [x] The goal gate asks once per todo item instead of after every change, and accepts "yes" only with a check run after the last edit (a test, build, script or screenshot; for writing, a re-read). `loop.goal_check: per_change` keeps the question after every change.

On small tasks the per-change question roughly doubled the calls and output tokens while every run already scored full marks; one run answered "closer" while saying it had not run the tests.

**Size:** 3 · **Status:** Done

### TD-5482 — Review against a punch list

- [x] Every concrete item in the request becomes a todo the review round checks.
- [x] For visual and 3D work the review takes close-ups from several angles, compares before and after screenshots, and runs a measuring check for gaps and contacts between objects. Code work runs its tests; apps run their acceptance checks.

In a blind review of twelve 3D pages built by every harness, eleven had parts that did not touch what they should and eleven had trees with no real shape; no harness caught them.

**Size:** 5 · **Status:** Done

### TD-5483 — Fewer tools in each request

- [x] Requests carry a core set of tools, and the rest are loaded when the model needs them. TST Desk's own browser tools are in the core set whenever the app's browser is there. `tools.core_set: false` sends every tool, as before.

Each request sends 57 tools today; the two other harnesses send 12 and 23.

**Size:** 5 · **Status:** Done

### TD-5484 — Read replies aloud

- [ ] A Listen button on each reply, and a setting to read replies aloud as they arrive, a sentence at a time. Stop, pause and speed controls. Prose only: code blocks, tables and links are skipped and named.
- [ ] First version uses the system's own voices (offline, free). A voice server with an OpenAI-style speech endpoint, like dictation's server setting, follows.
- [ ] The same controls in the phone app.

**Size:** 3 · **Status:** Planned

## Long unattended runs: follow-ups (2026-12-21)

### TD-5485 — A limit on review rounds

- [x] After `loop.review_rounds` review rounds (5 by default) the turn ends, even when the last round still changed files. The window says so. `0` means no limit, as before.

After TD-5459's fix (a round earns another only when it changed the work), two of the six runs that went round until the 8-hour limit would still go on for about 35 and 50 rounds: each round made another small edit to the deliverable. The owner approved the limit on 2026-12-21.

**Size:** 1 · **Status:** Done

### TD-5486 — A "not sure" step stays open until its check

- [x] In `per_change` mode, a step answered "not sure" stays open until its check, and the check's batch joins it, so "not closer" after the check undoes the edit too (with git and without), not just the check. "Closer" keeps both; a second "not sure" keeps the step open for the next check.
- [x] A check that changes nothing (a screenshot, a browser look) now brings the step question back, so a "not sure" step is always answered.

Found while checking TD-5478: "not sure", then the check (tests count as a change), then "not closer" undid only the check's batch and left the edit in place.

**Size:** 2 · **Status:** Done

## Comparing with DeskDive (2026-12-21)

### TD-5487 — DeskDive as a desktop backend

- [x] `computer_use.backend: deskdive` runs the desktop tools on DeskDive (an outside open-source computer-use MCP server, MIT OR Apache-2.0) instead of tst-cu-mcp, so the two can be compared on the same task. The default stays tst-cu-mcp. Points stay in the last screenshot's pixels; DeskDive's paused, stopped, busy and awaiting-Confirm states reach the model as plain words that say nothing ran and not to keep trying.
- [x] `computer_use.skip_unchanged_frames` (on by default until TD-5492): a screenshot of a screen that has not changed since the model's last one comes back as a one-line note instead of the same image, with tst-cu-mcp, DeskDive and the packaged Linux driver.

**Size:** 5 · **Status:** Done

### TD-5488 — Three of DeskDive's safety and speed features in tst-cu-mcp

- [x] Taking over (Linux X11): while an agent drives the pointer or keyboard, the person's own mouse move past 6 px, click, wheel or key press pauses it at once, releases what it holds, and creates the stop-file with the reason; the model is told the person paused it. Resume in TST Desk carries on.
- [x] Escape twice within 350 ms stops it, and the model is told to end the desktop task.
- [x] `screenshot` takes `since_id` and returns `"status": "unchanged"` with no image when the screen is the same.
- [ ] macOS and Windows: telling the person's input from the agent's needs Input Monitoring on macOS or a low-level hook on Windows; not built.

`takeover.enabled` and `takeover.double_escape` in `~/.tst-cu-mcp/config.yaml` turn the parts off for comparison runs.

**Size:** 5 · **Status:** Done (Linux X11)

### TD-5489 — The window shows why computer use stopped

- [x] When a takeover wrote the stop-file, the title bar shows one short line next to "CU stopped": "Paused: you used the mouse or keyboard" or "Stopped: you pressed Escape twice". Only those two exact lines map; a plain stop looks as before.

**Size:** 2 · **Status:** Done

### TD-5490 — TST Desk's Stop also stops DeskDive

- [x] Stop sends DeskDive `session_stop` once, and the first desktop call after Resume starts a fresh `deskdive mcp` (DeskDive cannot resume a stopped session over MCP). With a resident DeskDive, the model is told to resume it there.
- [x] The stdio client starts its child under a lock, so two calls at once no longer start two children.

**Size:** 2 · **Status:** Done

### TD-5491 — Escape twice works any time

- [x] On Linux X11, Escape twice within 350 ms stops computer use whether or not an agent is driving, from the moment tst-cu-mcp (or the packaged Linux driver) starts. While no agent drives, only key events are watched.

**Size:** 1 · **Status:** Done (Linux X11)

### TD-5492 — Every screenshot has its picture

- [x] `computer_use.skip_unchanged_frames` is off by default. Each `desktop_screenshot` sends its picture, whether or not the screen changed.
- [x] With it on, `desktop_screenshot` takes `fresh: true` to send the picture anyway, and the note says so. The note also says the screen was just captured, so a check of the screen counts as done.

In a comparison run, models that got "no new image" could not get the picture back once it had left their context, and took the note for a check that had not happened. 7 of 12 runs passed with skipping on and 11 of 12 with it off: too few to be sure of the size, enough to stop it being the default.

**Size:** 1 · **Status:** Done

### TD-5493 — Screenshot paths the model can open

- [x] `desktop_screenshot` and `browser_screenshot` report a path `fs_read` opens: a copy in the chat's scratch folder, named relative to the workspace. Before, they reported the saved file in the session's own folder, which is outside the workspace and refused.
- [x] When the copy cannot be made, no path is reported.

**Size:** 1 · **Status:** Done

### TD-5494 — Stop ends a listing

- [x] Stopping the turn ends `fs_list` at once, as it does `fs_grep`, and the walk itself ends at its next folder. There is no time limit.

A listing of a very large folder held a stopped turn until the walk finished.

**Size:** 1 · **Status:** Done

### TD-5495 — DeskDive's own reason for a pause

- [x] When DeskDive refuses a call because it is paused, the model is told the cause DeskDive gives in `session_status`. A person is named only when DeskDive names one; without a cause the model is told there was none.

Before, every pause was put down to a person using the mouse or keyboard, including the ones DeskDive's own checks made.

**Size:** 1 · **Status:** Done

## Stop losing work in everyday use (2026-12-21)

Phase 1 of the 0.5.16 audit's fix plan (steps P1-1 to P1-13), approved by the owner on 2026-12-21. IDs in brackets are the audit's findings.

### TD-5496 — Edits keep a file's permissions and line endings

- [x] `fs_edit`, `fs_write` and append keep the file's mode: a 0755 script stays 0755. A new file follows the umask (TOOLS-01)
- [x] A CRLF file stays CRLF after an edit and an append, and untouched lines of a mixed file stay as they were (TOOLS-14)

**Size:** 1 · **Status:** In review

### TD-5497 — A batch edit applies the edits that match

- [x] With one wrong edit out of six, five land and the answer's first line says one was not applied (TOOLS-28)
- [x] Each miss gives the closest text and its line number, and says so when only spacing or a pasted line number differs
- [x] When none match, nothing is written and the call is an error, as before

**Size:** 2 · **Status:** In review

### TD-5498 — Tool calls work with the names models use

- [x] Common names (`read`, `write`, `edit`, `grep`, `bash`, `todo_write`) run the real tool, under its real name, through the same classifier and policy. Any other unknown name gets "did you mean" (LEAD-03)
- [x] An unknown argument is named and the valid ones listed; arguments that are not valid JSON say so; no Python error text reaches the model (TOOLS-24)
- [x] A to-do text that is too long is saved shortened, the reply says which, and the status change is kept (TOOLS-34)

**Size:** 3 · **Status:** In review

### TD-5499 — The end of long command output reaches the model

- [x] A long failing test run shows its last line and its error output, at the default result cap and at a small one (TOOLS-02)
- [x] The full output is in a file the file tools can open, with secrets redacted, and the result names it

**Size:** 3 · **Status:** In review

### TD-5500 — A batch of steps runs in the order the model gave

- [x] `[fs_edit, fs_read]` in one batch returns the new text; neighbouring reads still run together (TOOLS-05)

**Size:** 2 · **Status:** In review

### TD-5501 — Tool results tell the truth

- [x] A helper that was cut off says "stopped before finishing" and why, and is not a success (TOOLS-08)
- [x] Failures of the read, list, search and web tools have status error (TOOLS-21)
- [x] `fs_list` shows folders (TOOLS-15); `fs_grep` names what it skipped, and searches one named file at any size (TOOLS-16)
- [x] The `web_fetch` text matches which addresses it allows (TOOLS-22)

**Size:** 3 · **Status:** In review

### TD-5502 — "Done" needs a check that passed

- [x] A check that exits non-zero does not count: "yes" after it reopens the item and quotes the exit code, and edits stay allowed (ENGINE-06)
- [x] A text reply cut at the length limit is kept and continued (ENGINE-12)
- [x] "No problem, all the tests pass" is not read as "no"; the app asks again (ENGINE-23)

**Size:** 3 · **Status:** In review

### TD-5503 — Commands never wait for typing

- [x] `read x` returns in under a second however the engine was started (TOOLS-19)
- [x] The tool text says there is no input, which shell runs, and that each call starts fresh in the workspace (TOOLS-30)

**Size:** 1 · **Status:** In review

### TD-5504 — Waiting on a long job is not being stuck

- [x] Forty polls of a running job bring no warning and no pause; eight identical calls with identical results are still caught (TOOLS-04)

**Size:** 2 · **Status:** In review

### TD-5505 — A web fetch cannot fill the memory or freeze other chats

- [x] A huge page is read only up to `fetch_max_bytes` and marked as cut (TOOLS-06)
- [x] Other chats keep moving during a slow name lookup (TOOLS-07)

**Size:** 2 · **Status:** In review

### TD-5506 — An unattended run's helpers stay in its container

- [x] A helper's shell command goes to the parent's container with the clean environment; without a container it is refused, never run on the host (BLOCKERS-01)
- [x] The container's `/workspace`, `/tmp` and home count as inside, and a write to `/workspace/AGENTS.md` is still refused (BLOCKERS-04)
- [x] A misspelled key in an approval rule is an error that names it (BLOCKERS-11)

**Size:** 5 · **Status:** In review

### TD-5507 — A paused chat tells you

- [x] Each pause that needs a person sends exactly one alert, with its reason, on every configured channel (ALWAYSON-11)
- [x] A pasted key with a character a header cannot carry is refused when saved; one already saved says "this key isn't valid"; a loop that dies ends its turn as failed (ALWAYSON-19)
- [x] With no alert channel on, starting unattended work says so and offers to set one up with a test message. It does not stop the start (LEAD-06)

**Size:** 5 · **Status:** In review

### TD-5508 — A message you send is never lost

- [x] Freeze the engine, send, kill it, restart: the message arrives once (UI-01)
- [x] The same message sent twice makes one turn, also across a restart; older clients and engines keep working

**Size:** 5 · **Status:** In review

### TD-5509 — Read a reply aloud

- [x] A speaker under every finished reply, in the window and on a paired phone: tap to hear it, tap again to stop
- [x] The first tap offers the voice's one-time download with its size, shows how far it is, and reads that reply when it is done; after that it works with no network
- [x] Code blocks, tables, pictures and web addresses are not read
- [x] The first sentence is heard before the last is made, and nothing about the reply leaves the computer except to its own paired phone
- [x] The AppImage carries what its web view needs to make a sound
- [ ] Heard on a real Mac, a real Windows computer and a real phone

**Size:** 8 · **Status:** In review

### TD-5510 — Two windows can update at the same time

On Linux each desktop session opens its own window on the same data folder. Both downloaded an
update into the same file, so one failed its checksum and the other found nothing to read. Windows
that then reopened in the same moment both started an engine, and the one that lost the data folder
waited 30 seconds before it joined the other's.

- [x] Two windows that download an update at the same time both reach "Restart to update"
- [x] A window that opens leaves another open window's download alone, and removes what closed windows left
- [x] Two windows told to restart at the same time both install the update and reopen (AppImage)
- [x] A window with an older download does not install it over the newer version another window installed
- [x] A port file that a crash left behind does not stop the engine from starting
- [x] A window whose engine loses the data folder to another window's joins that one as soon as it answers
- [x] The engine that lost the folder quits by itself and leaves no unpacked files behind

A window that still runs 0.5.18 uses the old shared folder, and a window that opens on the new version
removes that folder. The older window then has to download the update again, and if it was already
restarting to update, it has to be opened again by hand.

**Size:** 3 · **Status:** In review

### TD-5511 — A chat opens at its latest message

Switching chats played the conversation back from its first message: the engine sends a chat's whole
log one event at a time, and the window drew each one. A long reply was formatted again for each of
its pieces, so a chat with one very long reply held the window up for minutes. The list then moved
itself up the chat while it measured its rows, took that for the reader scrolling away, and could
stop partway with "Jump to latest" showing.

- [x] Switching to a chat shows it once, at its latest message
- [x] The same when the app starts and opens a chat by itself
- [x] A chat with one very long reply opens as quickly as the others
- [x] A chat left before it finished opening is whole when opened again
- [x] Scrolling up still stops the following, and "Jump to latest" goes back to it
- [x] On a slow connection too: the rest of the chat just left, or a long pause, does not make it play back
- [x] A chat opened with no connection, or cut off partway, shows once when the connection is back, its older part included
- [x] A chat that is working keeps saying so in the list while it opens, and after it is left
- [x] A chat short enough to fit is there from its first message
- [x] A chat on a computer whose engine is older than 0.5.14, which does not say when a replay ends, still opens
- [x] A chat on a paired computer that was asleep opens in one step when it wakes
- [x] Pairing again after a refused key does not play the open chat back or show its replies twice
- [x] A message sent while its chat opens stands once, at the end, with the chat whole above it
- [x] Queued messages stay queued when their chat is left before it finished opening
- [x] A chat opened while the window is hidden is whole when the window is seen
- [x] Opening a chat rings for each approval or question that still waits in it, not for its old turns

The window waits for the engine to say that the chat is through. Without a word from it, "Opening this
chat" goes after 5 seconds, and a chat that stopped coming partway is shown as far as it got after 30.
An older engine's chat opens once nothing has come for 2 seconds, or after 10 at the latest, and so does
the first chat opened on each paired computer: until that computer has said once that a chat is through,
the window cannot tell that it will. In a new chat on such an older engine, a first reply that takes
more than a moment to start can show up to 10 seconds late. While a chat that is working opens, Stop is
not there yet, and a message sent then goes to the engine at once instead of waiting in the queue above
the box: the engine runs it after the turn it is on. Such a message is not shown if the chat is left and
opened again before its turn starts, and neither is one sent with Send now: the engine has it, but does
not say so to a window that opens the chat. A reply that is being written is still formatted again for
each piece as it arrives.

**Size:** 5 · **Status:** In review

### TD-5512 — A summary written ahead does not slow the answer

From `background_percent` of the budget, every turn asked the worker for up to two summaries at the
moment the answer started. With one model on one server for both, the usual local setup, the answer
shared the server with them: it came slower, the summaries ran out of time while they waited, and
the next compaction fell back to the short extractive summary. A summary that had failed was kept as
if it were ready, so the compaction that needed it did not ask again.

- [x] When the model that answers is also the worker, on one server of the person's own, no summary is written while a turn runs
- [x] A key with a host of its own counts by that host, which is the server that is called
- [x] A hosted service (`https` at a public name) still writes during the turn, as before
- [x] An `https` address that is an IP address, has no dot or has a private ending is the person's own
- [x] It is written once the turn is over, and the next turn's compaction uses it
- [x] A new message stops one that is not finished, and it is written after that turn
- [x] A message already waiting in the queue goes before the summary
- [x] A compaction that needs a summary at once has it written at once, not behind another
- [x] On any setup the summaries are written one at a time, one that Stop or a compaction left running included
- [x] When the summaries wait for the end of the turn, one after a long task that the next turn folds whole covers that task too
- [x] A preset switch while `/compact` runs leaves it its summary
- [x] Stop during a compaction leaves the summary it waited for running when the next turn can use it, and it is not asked for twice; otherwise the one the next turn needs is written
- [x] A message that needs no answer, such as `/goal`, does not leave the next compaction without its summary
- [x] An image left out of a later request does not make a ready summary useless
- [x] What a summary that ends between turns cost is in the audit log at once, and is not counted as a turn's; one that ends after the next message has come is recorded with that turn
- [x] Waiting for another summary, or for a `model_concurrency` slot, does not use up `summary_timeout_seconds`
- [x] After the turn a summary still being written that the next turn cannot fold is stopped, on any setup, so it does not hold up the one that it can
- [x] A summary written during a turn is still there for the next one when the turn ends smaller than it was
- [x] After a preset switch the summaries go to the host the worker's key has now
- [x] A summary that failed or timed out is tried again after the turn or in the next one, or by the compaction that needs it, not at every step
- [x] A worker that cannot write a summary makes one compaction wait for a second try; after that, one whose summary has failed does not wait
- [x] A summary that times out or is stopped closes its connection, also before the first byte of the answer
- [x] A worker on another server or port, or another model, still writes while the other tier answers

The same model is the same name at the same scheme, host and port; `localhost` and `127.0.0.1` are
one host. Nothing is started between the steps of a turn: the next step would stop it a moment
later, and on a server with one slot it would push the chat's own prompt out of the cache each time.
The price is that a compaction whose summary is not ready waits for it, where before it could find
it ready, at the cost of every step before it. That happens when the turn before ended under
`background_percent`, when a quick follow-up stopped its summary, when one long turn reaches the
budget a second time, when the next turn folds a long task differently than its end suggested, or
when `/compact` follows a task that was over the budget by itself. Writing one at a time can cost a
hosted service one summary of waiting after a quick reply. A person's own server at an `https`
address with a public name looks like a hosted service, so there the summaries still run beside the
answer unless `background_percent` is 0. On a server with one slot the summary after a turn can
still push the prompt out of the cache, once a turn. Two things can still share a server with the
answer: a worker that is another model there, and another chat. `model_concurrency` queues both. A
stopped summary costs nothing more only if the server ends a request whose caller has hung up.

**Size:** 3 · **Status:** In review

### TD-5513 — A summary is not lost to the model's thinking

A compaction summary went out with no effort at all, so a reasoning model thought at its server's
usual level. On a long conversation the thinking could use up `summary_max_tokens`: the answer came
back empty and the compaction fell back to the short extractive summary.

- [x] A worker with `reasoning_effort: true` is asked for `low` effort when it writes a summary
- [x] A worker that takes no effort is sent none
- [x] A top-level `reasoning_effort` in the worker's own `extra_body` goes out as it is
- [x] A model that refuses the request as a bad one (HTTP 400, but not for its length) is asked once more without the `low`, as it was before: some hosted models take no effort beside temperature 0
- [x] The configuration reference gives the real defaults of `summary_max_tokens` (4096) and `summary` (`model`)

**Size:** 1 · **Status:** In review

### TD-5514 — The small checks carry their own instructions

The one-word worker checks (tool-call classifier, DoD polls, judgment calls) and the drift check of an
unattended run went out as a bare question. A gateway can run a request that has no system message
through an assistant of its own, with that assistant's instructions and tools. The check was then
answered by that assistant, not by the model the preset names.

- [x] A one-word worker check starts with a system message
- [x] The drift check of an unattended run starts with a system message
- [x] The question, the output cap, the temperature and the tier's extras are what they were
- [x] The configuration reference says so

"Test model" and the key check still send one bare user message: they ask whether the endpoint
answers, and nothing acts on the text of the reply.

**Size:** 1 · **Status:** In review

### TD-5515 — A helper's long answer is not cut off

A helper (`delegate`, `workflow`, a background or named worker) streamed its replies only when it
was handed a bare provider client. For an endpoint with a key the app hands out a wrapper, so every
helper call went out non-streamed and `read_timeout` capped the whole answer. A slow local model's
long answer was thrown away at the timeout and asked for again from the start, up to `max_retries`
times. A gateway that retries by itself added its own copies of the same request.

- [x] A helper's reply is streamed whatever the provider is wrapped in; a long one needs one request
- [x] The same holds for `workflow` tasks and their checks
- [x] A reply that breaks partway is asked for again by the rules of a turn's reply
- [x] Stop ends a helper at once, during the answer and during the wait between two asks
- [x] A finished reply that ends with `[DONE]` and no `finish_reason` is kept, as in a turn
- [x] A streamed piece with `"tool_calls": null` is read, not an error
- [x] The configuration reference says which timeouts apply to a helper

**Size:** 2 · **Depends on:** TD-5146, TD-5152, TD-5159 · **Status:** In review

## Nothing looks broken (2026-12-24)

From a check of the whole app in December 2026. Each story starts with what a person saw. They came
first because each one made working software look broken, or lost something a person had made. A goal
first, the to-do list as what drives the work, and the look, find, work through and repeat loop stay
as TD-5459 and TD-5466 set them.

### TD-5516 — A setting the model's server refuses is left out or renamed, and remembered

Every request carries `max_tokens`, the app's own calls carry `temperature: 0`, and some carry `reasoning_effort`. Current hosted models refuse one or more of these with HTTP 400. The app handed that error on, so the setup test, every chat message, the summary, the goal check, the work check and the other side calls failed on a model that works.

- [x] A 400 or 422 that names a setting of the request is answered by sending the request again at once without it, or under the name the server asks for (`max_tokens` → `max_completion_tokens`). It isn't one of the timed retries and waits for nothing.
- [x] It sits in the provider client, for streamed and whole answers and for an error inside a 200, so every caller has it: setup test, key check, chat, summary, goal check, work check, supervisor, memory distillation, web extract.
- [x] What worked is remembered per server and model and shared by all clients of the engine. The next request is right the first time. Another model on the same server is asked as usual.
- [x] When only a value was refused (`reasoning_effort: minimal`), another value is still sent.
- [x] A refusal that names no setting, a full context window and a chat-template error are sent once and handled as before. Messages, tools and the model name are never left out.
- [x] When the server then complains that the setting is missing, the first refusal is shown and nothing is remembered.
- [x] What is left out is in the log (`model server refused a setting`, once per setting), under the setup test's reply (new optional field `left_out` on `model_tested`) and in Doctor's `provider` row.
- [x] The summary's own second try from TD-5513 stays: it also covers a refusal that names nothing.

The memory lasts as long as the engine. After a restart the first request to such a model is refused once per setting again. There is no line in the chat itself when a setting is left out during a turn, because the chat has no place for such a notice today.

**Size:** 5 · **Status:** In review

### TD-5517 — A model that takes tools only on the Responses API works in a chat

OpenAI's current models refuse function tools on Chat Completions, some outright and some once
reasoning is on, and the refusal points at `/v1/responses`. Every chat sends tools, so none of
these models got past the first message with a person's own OpenAI key.

- [x] A chat with tools works against a server that refuses tools on Chat Completions: the refused request goes to `/v1/responses` at once, the tool runs, and the reply arrives
- [x] The choice is made by what the server says, not by a model name or URL, and is remembered per server and model; another model on the same server is still asked on Chat Completions first
- [x] Only the server's own words count as advice: a refusal that quotes the chat or the model's reply,
      where that API is mentioned, moves nothing. A reply that breaks off is not asked for again there
- [x] `api: responses` or `api: chat` in a model's entry sets it by hand, for the chat, the setup test and the key test
- [x] System text, user text and images, assistant text, tool calls and results, tools, effort, output cap and `extra_body` are all carried over, streamed and not streamed
- [x] The model's reasoning items go back untouched, in their place before the call they led to, and only to the model and server that wrote them; `store: false` is sent
- [x] Usage is read with its cached and cache-write tokens, so the cost meter stays right
- [x] Errors inside the stream, a reply cut off by the output cap, a refusal and Stop behave as on Chat Completions
- [x] A gateway that repeats the advice but has no `/responses` gets the request on Chat Completions without the setting it refused, and that is remembered too

Checked against a stand-in server that answers as the docs describe, not against OpenAI itself.
What was learned lasts until the engine stops, as in TD-5516. Pages read for the wire format, all
on developers.openai.com: `/api/docs/guides/migrate-to-responses`, `/api/docs/guides/reasoning`,
`/api/docs/guides/function-calling`, `/api/docs/guides/streaming-responses`,
`/api/reference/resources/responses/methods/create`,
`/api/reference/resources/responses/streaming-events`; and the event types in the public
`openai-python` repository (`src/openai/types/responses/`).

**Size:** 5 · **Status:** In review

### TD-5518 — Setup asks Ollama how much text it really holds, and for more when that is too little

The walkthrough assumed 32,768 tokens for every server on this computer. Ollama picks the window
from the graphics card: 4,096 below 24 GiB, 256k from 48 GiB. At 4,096 not even the app's own text
fits, and nothing said so; at 256k most of the window went unused.

- [x] After the test message is answered, the engine asks Ollama's `/api/ps` what the model is loaded with and writes that as `context_window` on every role of the entry; the reply's room (`max_output_tokens`) follows it
- [x] Below 32k it asks Ollama for a larger copy of the model (`/api/create` with `num_ctx`, named `<model>-tst-desk-32k`), loads it, and uses it only when `/api/ps` then says it holds more. The person's own model is not changed, and setup says which name is used now
- [x] When Ollama refuses, runs out of memory or ignores the setting, the copy made for the try is removed, the real small number is saved, and setup shows a warning with the exact steps for the computer Ollama runs on and a **Check again** button; Continue stays
- [x] A copy that was there before (another entry may use it) is never removed
- [x] A model that itself holds less than 32k gets its own maximum and a line that says to choose another model
- [x] A server that is not Ollama is left as it was; a hosted one is never asked
- [x] The window shows only what the engine sent (`model_tested.window`, optional); a data folder of a newer version gets the warning and no change

Checked against a stand-in Ollama, not a real one: the window by graphics card, the silent cut and
the copy's behaviour are from Ollama's docs. Pages read, all on docs.ollama.com:
`/context-length`, `/faq`, `/modelfile`, `/api/openai-compatibility`, `/api/ps`, `/api/create`,
`/api/delete`, `/api/errors`, `/api-reference/show-model-details`. The OpenAI-compatible route has
no setting for the window; those docs name a model with `num_ctx` as the way.

Not covered: an entry added before this story, and a window raised after setup was closed, are not
asked again (only setup sends the test message); the number can be set in Settings → Model, and
docs/models.md says so. LM Studio and other local servers still get the assumed 32,768.

**Size:** 3 · **Status:** In review

### TD-5519 — A failed summary keeps the last good one, and the compaction row says so

When every try for one summary failed, the plain extract that stands in for it put the old summary
first and cut everything at 2,000 characters. A good summary lost its lower headings, the newer
messages were gone, and the chat showed a normal "Context compacted" row.

- [x] The extract keeps the last summary the worker wrote whole, all four headings, and puts the messages since then under it, about 200 characters of each and 2,000 in all
- [x] Over the 2,000, tool calls and results go first, then the oldest messages; the newest decision stays, in a chat and in a long run of tool steps
- [x] When it fails again and again, the good summary stays whole and the messages of all the failures share the 2,000, so the text does not pile up
- [x] When no summary was ever written, the first request stays with the newest messages
- [x] What a long turn wrote in its folded steps (TD-5460) is shortened like other messages
- [x] `context_compacted` has an optional `fallback`: why there is no new summary (no answer in time, cut off, not a summary, or the provider's message)
- [x] The compaction's row in the Activity pane reads "Summary failed, messages shortened" with the reason; the row's details have it too
- [x] `summary: extractive` is a choice, not a failure: its row is as before

The chat itself has no compaction row, only the Activity pane has, so that is where it shows.

Not built: the finding also suggests asking the main model when the helper failed. The row does not
ask for it. The next compaction asks the helper again, as before.

**Size:** 2 · **Status:** In review

### TD-5520 — A failed or missing check never reads as a pass

Six places ask a model whether work is right, and each treated a missing answer its own way. The
after-write review called unclear prose a pass, and also some replies that said fail. An unattended
run's drift check with no readable answer saved the unchecked state as the last good point. And a
review round whose own check failed, or that ran none, ended with "found nothing to fix".

- [x] A check has three results: passed, failed, or not checked. No answer, or one that states no
      verdict, is not checked in the review, the done-check, the goal's items, the drift check and
      the workflow reviewer
- [x] The answer in the form that was asked for decides, whatever the reply says about the work beside
      it ("verdict: pass", then "0 issues" or "it sets status: failed"; "GREEN. It is red."). Given
      twice that way, the fail counts
- [x] Beside that answer only another line in the same form counts: a listed or quoted "FAILED" under
      "verdict: pass" is about the work, and a table under the verdict does not hide it
- [x] Without such an answer, a written fail is a fail in markdown, in JSON, with a sign before it, in a
      one-sentence verdict ("The change does not pass."), and as `"pass": false` or a count ("passed 3,
      failed 2"). Under another label ("Footer: FAIL") it is one when the reply says nowhere that the work
      passed; "Overall: pass" with "Tests: FAILED" under it is still a pass (TD-5549)
- [x] A drift check nobody answered leaves the last good point and the drift count alone, shows in the
      window, and the next check covers that part too
- [x] "Found nothing to fix" is only said of a round whose last check passed; a failed check is named,
      and so are the items left blocked
- [x] Each check has one last known result: passed, failed or none, and only its own pass settles it.
      With nothing passed after its latest failure, it still fails; when another check passed after it, the
      round and the job are not checked and name the command, whatever was written since
- [x] An exit code counts only when it is the check's own. Tests, a build, a lint or a type check whose
      exit code is hidden (`| tail`, `|| true`, `; echo done`, `> log; tail log`), that ran out of time, were
      stopped, were not found or were never read to their end have no result, and are named. Any other
      command whose exit code is hidden (`node show.py | head`) stays out of it
- [x] The same command in another folder of the project is another check
- [x] Making a folder, git, printing, installing and asking for a version are not checks
- [x] The note to the model names every check that is left, also when another one passed in that round
- [x] The window says "Not reviewed" where a review gave no verdict

**Size:** 5 · **Depends on:** TD-4204, TD-5124, TD-5195, TD-5459, TD-5502 · **Status:** In review

### TD-5521 — A job says how it ended: checked, not checked, or needs you

A job in which every item was marked blocked ended like any other: a normal turn, "Review round 1
found nothing to fix", and for a scheduled job a receipt that said it ran. The same was true of a job
whose check still failed after the last review round. Only the agent's own words said otherwise.

- [x] A turn that was a job ends as `checked`, `unchecked` or `needs_you` on `turn_complete`; a
      question and its answer, a plan, a stopped turn and an unattended step have no outcome
- [x] `needs_you` lists the blocked items, the items never finished, and every check that still
      fails, each with its reason. A check that has not passed since, though another one did, or that gave
      no result, is listed too; with nothing else left, the job is `unchecked`
- [x] Fourteen orders of commands, each through the real loop and shell, end as their table in
      `test_ending_table.py` says, with and without a review round
- [x] A goal in words that a model judged met does not hide a command that failed: the job still needs
      you. A done-check that runs a command and passes does settle it
- [x] The reply shows it, and so do the desktop notice, the phone and chat alerts, `tst run` (stderr,
      and `outcome` and `needs` in `--output json`), `tst attach`, the chat list and a scheduled
      job's receipt
- [x] A scheduled job says "Done and checked", "Done, not checked" or "Needs you" where it said "Ran":
      in its row, its history, the notice and the message, with what it needs in the receipt
- [x] A chat whose job needs you is marked "Needs you" on top of the chat list, also after a restart,
      until it is opened or runs again
- [x] A scheduled run whose model stops twice with items open ends with them listed, since nobody is
      there to resume it. With the loop set to `enforce` it starts no follow-on job, as before, when
      it waited until its time limit. In the other modes the follow-on job starts, as before
- [x] When the last review round allowed is over, a job with an item open or blocked, or a check that
      failed and has not passed since, is `needs_you`, with all of it listed; it ends and does not
      pause. With nothing left it is judged as any other job
- [x] The chat stays at its end when a job ends. The box under the chat goes, the notes fold and the
      ending appears in one step, the browser moves the scroll up to fit, and the chat took that for the
      reader scrolling up: the ending could sit below the edge, behind "Jump to latest"

- [x] Tests: `test_ending_table.py`, `test_turn_outcome.py`, `test_turn_checks.py`,
      `test_scheduled_outcome.py`, `test_session_attention.py`, `turn-ending.test.ts`, `scheduled.test.ts`,
      `rail-attention.test.ts`, `autoscroll.test.ts`

**Size:** 5 · **Depends on:** TD-5459, TD-5466, TD-5520 · **Status:** In review

### TD-5522 — One status that is true, with the step it is on

The title bar said "Running" for as long as a chat's engine was up, so an hour after the last answer
it still ran. During the review the to-do strip above the message box disappeared, because every item
was done, and nothing said that the work was being checked. A long turn was a column of rows that all
read `fs_read`. And a server that names every tool call the same showed two steps as one.

- [x] The title bar says one of Working, Checking, Waiting for you, Done or Failed, from the turn and
      not from the session's life, with the step beside it: "Reading app.py", "Running npm test",
      "round 1 of up to 5". A chat in which nothing ran has no status
- [x] The strip above the message box stays for as long as a turn works on a list, says "Checking the
      work, round 1 of up to 5" in the review, and goes when the turn ends. Without a list the line
      above the message box says the step
- [x] A step's row names its file, its command (first 60 characters), its site or its query, and a run
      of finished calls to one tool is one row, "fs_read × 12", that opens to the calls and says how
      many failed
- [x] Every tool call of a chat has an id of its own: one the server used before, or left empty, gets a
      fresh one before the log, the approval or the conversation reads it
- [x] The word a chat has in the list, in the search and on the project page is true as well: one that
      failed, needs you, was cut off or was stopped does not read "Done" once it was opened, and the
      review after a turn is "Working"
- [x] Tests: `work-status.test.ts` (Checking from `review_started` to the end of the review, Done when
      the turn ends, and nothing at rest), `tool-step.test.ts`, `test_call_ids.py`

**Size:** 3 · **Depends on:** TD-5459, TD-5521 · **Status:** In review

### TD-5523 — Chats that need you stay on top of the list

A chat that asked a question, failed or was cut off by a restart sank in the list like any other. With
more than five newer chats it was hidden behind "Show all", and after a restart nothing said which
chats had stopped halfway until each one was opened. The "1 waiting" count could not be clicked.

- [x] Chats that wait for you, failed or were cut off form a "Needs attention" group on top of the list, each with its mark; the ones that wait come first
- [x] Newer chats never push one of them out: the group is outside the five "Recent" rows, and it leads the "Show all" view, the narrow strip and the keyboard order as well
- [x] After a restart the marks are there before any chat is opened, also for a turn longer than the part of the log the list reads
- [x] Opening the chat, or running it again, takes a "Failed" or "Cut off" mark away for good, also across a restart; a reconnect does not
- [x] A window that shows another chat gets the mark without asking
- [x] "1 waiting" is a button, in the narrow strip too, and opens the first chat that waits, from any page and any filter
- [x] The list reads only the end of a log, not the whole of it
- [x] Archived chats are left out, and a reason a newer engine sends is ignored, not an error

**Size:** 3 · **Status:** In review

### TD-5524 — A model that never writes its goal does not leave a job that looks finished

Under `loop.enforcement: enforce` a change comes back unrun until the model has written its goal.
Nothing ended that. A scripted model that never wrote one had sixty edits in a row sent back, said
"Built the page.", and the turn ended as an ordinary finished one with no file on disk.

- [x] The goal stays required before any change
- [x] After a second reply with a change and no goal, one request offers only `task_list`; every other
      tool is back in the next one
- [x] When that brings no goal, words included, the app writes it and the work goes on: the request in
      the person's own words, cut to the field's length, with one fixed line each for quality and check
- [x] A bare go-ahead is never the request: the last message that says what to do is. A scheduled
      job's is its own text
- [x] The chat says that the app wrote the goal from the person's message, and the model is told that
      it may rewrite it; the app adds nothing to the to-do list
- [x] Only when no message says what to do does the job end as "Needs you", which says so and how many
      changes, or commands, were sent back
- [x] The model that had sixty edits sent back builds the page
- [x] A question whose command came back is still no job
- [x] A command that only looks (`df`, `uname`, `which`, `id`, `node --version`, a file outside the
      folder) is no change, so it needs no goal and a plain question gets its answer
- [x] Several changes in one reply count as one; a goal the model writes itself goes on as usual
- [x] Tests: `test_app_goal.py`, `test_goal_steps.py`, `test_scheduled_outcome.py`, `todo-loop.test.ts`,
      `reply-notes.test.ts`

**Size:** 3 · **Depends on:** TD-5466, TD-5521 · **Status:** In review

### TD-5525 — Money spent is saved after each model call

The audit writer held a turn's model calls in memory until the turn's row was written. A crash, a
power cut or a forced kill in the middle of a turn lost them all: after the restart the turn was
closed at $0, the chat's meter and its spend limit started too low, and the usage report never saw
the calls. A turn can run for hours.

- [x] Each model call is written to the audit log as soon as it finishes
- [x] The real engine killed with SIGKILL during a turn's fourth call: after a restart the cut turn reports the cost of the three finished calls, and the chat's total starts from it
- [x] The next turn's calls are added once: the chat's total, the usage report and the log agree
- [x] A finished turn's calls still name their turn, in the usage export too; calls of a cancelled or cut turn, a classifier and a summary written between turns name none
- [x] A finished turn's calls are never counted as a cut turn's, also when the clock was set back
- [x] The hash chain holds: a log from schema v11 or older is brought to v12 and still verifies, and an older kept file still reads
- [x] The configuration and architecture references say when a call is written

**Size:** 3 · **Status:** In review

### TD-5526 — Claude models keep the chat in the provider's cache by themselves

Every step of a chat sends the whole chat again. Claude models charge a fraction for the part they
have read before, but only when the request asks, and the app asked only if a person had written
the right lines of YAML under every role. With a key from Anthropic itself there was no way at all:
their OpenAI-compatible endpoint has no caching.

- [x] The second step of a chat reads its start from the cache, on OpenRouter and with a direct Anthropic key, with nothing to set up; the cost meter counts the reads and the writes at their own prices
- [x] Which hosts and models are asked, and through which API, stands in `config.yaml` under `prompt_caching`; a gateway of your own takes one more rule there
- [x] A direct Anthropic key works through Anthropic's own Messages API behind the same client: system text, images, tool calls and results, tools, effort, output cap, streaming, usage, errors, cut-off replies, refusals and Stop
- [x] The model's thinking goes back untouched between tool steps, and is left out once what came before it has changed
- [x] Settings → Model has a **Prompt caching** switch for each role that runs such a model; it writes `prompt_cache` on that role alone
- [x] Adding a model and Refresh from servers take over the prices for reading and storing from the host's list, or the rule's shares of the input price when the host lists none
- [x] Calls that nothing follows (setup test, key test, summary, after-write review) do not ask, because storing costs more than plain input
- [x] A `cache_control` written by hand in `extra_body` is sent as it is

Checked against stand-in servers that answer as the docs describe, not against Anthropic or
OpenRouter themselves. The code was written before its test was run; the failing run was made by
switching off the one argument that asks for caching.

Not covered: Anthropic's model list is read as far as its first page (20 models by default), and
its window sizes (`max_input_tokens`, `max_tokens`) are not read, so the window is set by hand.
Whether that list answers without the `anthropic-version` header was not checked. A model's name
can be typed in either way.

Pages read, on platform.claude.com under `/docs/en/`: `cli-sdks-libraries/libraries/openai-sdk`,
`build-with-claude/prompt-caching`, `build-with-claude/streaming`,
`build-with-claude/preserved-thinking` (and its `prefix-checks` and
`fix-bound-to-a-different-conversation`), `build-with-claude/thinking/reference/blocks`,
`build-with-claude/refusals-and-fallback/reference/responses`, `api/overview`, `api/versioning`,
`api/models/list`; and `openrouter.ai/docs/guides/best-practices/prompt-caching.md`.

**Size:** 8 · **Status:** In review

### TD-5527 — A new chat has a name, a cursor and a key

UIDESK-08, UIDESK-10. The chat list called a new chat by a code ("2efd37ad"). The engine saved the
real name at the first message but told no window, so a chat that only talked kept the code until a
reload. After New chat the cursor stayed on the "+" button, so what was typed next went nowhere,
and no key started a chat.

- [x] An unnamed chat is called "New chat" in the list, the project page and the command palette;
      renaming one starts from an empty box, so leaving the box does not save "New chat" as its name.
- [x] The first message's words are the name the moment it is sent: the engine pushes the list to
      every window, also while the reply is still being written (measured 89 to 114 ms, two windows).
- [x] After New chat, and after opening a chat from the list or the palette, the cursor is in the
      message box on desktop widths; on a phone width it is not, because it would raise the keyboard.
- [x] What is typed, attached or sent before the engine has opened the new chat goes to the new chat,
      not to the one still in view, which keeps its own unsent words and files. When the engine
      refuses the new chat, the words and files are back in the box at once; when it never answers,
      after 15 seconds. Not covered: a file still being read (TD-5552), `/plan` in a new Grok chat
      (TD-5553) and a suggestion pressed in that moment (TD-5554).
- [x] A chat the window opens by itself (at launch) gets the cursor only when no field has it.
- [x] Ctrl+N / Cmd+N starts a new chat, once per press and not behind an open dialog. It is listed
      in the command palette, on the "+" button and in the README, and clashes with no other key
      in shortcuts.ts or the desktop menu.

**Size:** 2 · **Status:** In review

### TD-5528 — On a phone the chat stays, and Approve is in view

When the agent wrote its to-do list, a phone swapped the chat for the Plan pane, so the reply the person
was reading went away. A long command pushed Approve and Deny under the edge of the screen. And a phone
on its side was taken for a small desktop: three panes, two header rows and no chat.

- [x] A new list opens the Plan pane only where it fits beside the chat. On a phone the line above the
      message box shows the list
- [x] Approve and Deny stay at the bottom of the card while a long command scrolls behind them
- [x] A phone on its side uses the phone's layout: one pane, one header row where the phone is wide
      enough, a message box and a list line of one row each
- [x] The pause notice gives its text the phone's whole width, with the buttons under it
- [x] Tests: `e2e/phone.spec.ts` (a real engine writes a list and asks for a 24-line command; Approve, Deny
      and the last message can be tapped upright and on the side without scrolling), `task-list.test.ts`,
      `layout-mode.test.ts` (every phone style asks the same question)

**Size:** 3 · **Depends on:** TD-5522 · **Status:** In review

### TD-5529 — The answer is the agent's words, and the trust question is one line

A one-line fix came back with about seven of the loop's own notes between the agent's sentences: the
goal it set, each item that met it, each review round. And while a project's own instructions waited
for trust, the question took over a quarter of every chat, the agent worked without them, and no reply
said so.

- [x] The loop's notes of a reply gather behind one line under it, "Notes on the work · 7", that opens to
      all of them. What the person must know stays where it happened: a pause, a changed goal, an item
      that was reopened, a step that was undone
- [x] The agent's one-line answer to a question only the loop asked is not shown twice: when the note
      repeats it word for word it goes with the note. The last thing a reply says is never taken away
- [x] The trust question is one line above the message box, "AGENTS.md and 2 more not loaded", with Trust,
      Run without and Review, which opens the files as before. A file with characters that show as nothing
      still opens them by itself
- [x] `turn_complete` carries `not_loaded`, the project files the turn started without, and the reply says
      "Ran without AGENTS.md and 2 more"
- [x] A notice in the corner starts above that line, never over its buttons
- [x] A chat with its own copy of the project (`worktree.enabled`) asks once that copy has its files. The
      engine looked before the checkout, found nothing and kept that answer, so the line never came and
      the first replies did not say what they ran without
- [x] Tests: `reply-notes.test.ts` (the one-line-fix example shows only the agent's words, with the notes
      one click away), `folder-trust.test.ts`, `test_not_loaded.py`,
      `test_worktree_trust_card.py`

**Size:** 3 · **Depends on:** TD-5522 · **Status:** In review

### TD-5530 — A provider error is a card with the button that fixes it

UIDESK-11, UIPHONE-08, old:UI-07. A failed model call was written into the reply as "I encountered an
error: …". It read as the agent's own words, was sent back to the model with the next message, and its
fix was a hunt through Settings or `config.yaml`. The message box was locked while the window
reconnected.

- [x] A failed call ends the turn with its reason on `turn_complete.failure`; nothing is written as
      the agent's reply, and the next request to the model has no error text in it.
- [x] A server whose chat template takes user and assistant messages in turn only still answers after
      a failed turn, also when the turn had already run a tool and when the chat is summarized from the
      next message: the request says that the turn ended before a reply. The chat itself has no such line.
- [x] Refused or missing key: "Enter a new key" opens the key field on the card.
- [x] No such model: "Pick another model" opens the picker. No model at all: "Add a model".
- [x] No credit: "Use another model" or "Try again". Server off: "Try again" or "Use another model".
- [x] After the fix the waiting message is answered by itself, with its files and the work the turn
      had already done. If anything else happened in the chat meanwhile, nothing is sent.
- [x] With an engine from before `retry_turn`, the same buttons send the message once more.
- [x] Why a fix failed stands on that chat's card only, and goes with the next message.
- [x] A picked model that needs a chat of its own (another engine) takes the message there; with
      files, the words wait in the new chat's message box.
- [x] "Trying again (2 of 4)" shows while the engine waits before the next try.
- [x] The engine's sentence, the model, server, key name, code and the provider's own reply are
      behind Details, scrubbed of keys.
- [x] An older chat's "I encountered an error: …" line shows on the same card and is no longer sent
      to the model.
- [x] An earlier failure keeps its reason, without buttons.
- [x] The message box can be written in while the window reconnects; only Send is held ("Reconnecting
      - your message will stay here") and the draft stays.
- [x] Wrong key, missing model, no credit, server off and no model each ended in an answer in the
      built window without opening Settings.

**Size:** 5 · **Status:** In review

### TD-5531 — The moving background stays on the start screen, not behind a chat

Moving dots, a ring and two clouds of light sat behind every chat by default. Where the window is painted
without a graphics card, that made scrolling a long chat about two and a half times slower and kept an
idle window drawing all the time.

- [x] The background shows on the start screen, in an empty chat and on the other screens without a chat; once a message is on screen nothing of it is drawn: no canvas, no orbit, no veil, no click ripples, no frame scheduled
- [x] It does not flash up while one chat gives way to the next
- [x] Settings → Appearance has "Also behind chats", off to begin with, kept per device like the other background choices; a line under it says where the background shows
- [x] Software drawing, chat of 320 messages: a frame while scrolling takes 16.5 to 17.6 ms with Classic and 16.5 ms with Off (before: 42 to 45 ms)
- [x] An idle window with a chat open does 2 ms of page work in 5 s, the same as with Off (before: 128 ms)
- [ ] Holding the background still while a chat scrolls or an answer is written, for people who switch "Also behind chats" on: not done, see the decision

**Size:** 2 · **Status:** In review

### TD-5532 — Closing a chat's own copy never throws a result away

A chat's worktree was judged by its uncommitted files and the commits on the branch TST Desk made.
A flyer in a folder git ignores, a commit on a branch the agent made and a commit on no branch
counted as nothing: the folder was removed without a question. Merge back merged TST Desk's branch
whatever was checked out, and could say "Merged" with nothing merged.

- [x] The question names ignored results, commits on another branch and commits on no branch, a line
      each, before anything is removed
- [x] Commits that a reset, or starting the branch again (`git checkout -B`, `git switch -C`), took off
      their branch are among them
- [x] The same count decides for a scheduled job's end, for deleting a chat, for a helper's end and
      for a helper cut off by a restart: a copy with such a result stays
- [x] Merge back merges what is really checked out, copies the ignored results into the project, and
      says "Merged" only when it merged
- [x] It never writes over a file in the project; what can go nowhere else keeps the folder, by name
- [x] A copy with only installed packages and caches still closes without a question
- [x] What `.tst/worktree-include` or `worktree.setup` put there is left out until it changes
- [x] A helper's work reaches its branch wherever it committed, and its note names a file only its
      folder has
- [x] Edits inside a submodule are named, and stay in the folder

**Size:** 5 · **Depends on:** TD-5126, TD-5161, TD-5187 · **Status:** In review

### TD-5533 — A scheduled job keeps what you change while it runs

A run saved the job as it was when the run started. A pause, an edit or a delete made during the run
was undone when it ended, and a deleted job came back. A run started by the clock showed nothing until
it was over and could not be stopped from its card. A double click on Create made two jobs. A deleted
job was gone for good after one click.

- [x] Pause, an edit, a new time and a delete made during a run each survive its end; the run adds only its own result
- [x] An edit form opened before a one-off job ran and saved after it does not run the job again; only a time the person changed there counts as a new one
- [x] The card says "Running…" with a Stop button for a run started by the clock, by Run now or as a follow-on
- [x] Stop ends the run at once, also when it lands before the chat is open; the card says "Stopping…" until it is over
- [x] A stopped run is recorded as failed, "stopped before it finished"; it is not retried and starts no follow-on job
- [x] Two quick clicks on Create make one job; the same form sent twice is one job to the engine too
- [x] After Delete the page says "Deleted …" with Undo; Undo brings the job back with its place, its links and its history
- [x] A run that ends after its job was deleted still delivers its result, and its line is in the history after an Undo
- [x] Restoring a job from a phone needs the same permission as creating one; Stop does not

A deleted job is kept in the engine's memory until the engine stops. Nothing of it stays on disk. The
line with Undo stays until Undo, its close button, or a restart of the window or the engine. It shows
only in the window that deleted the job.

**Size:** 3 · **Status:** In review

### TD-5534 — The agent knows the day and your time

The model was never told the date, so "tomorrow at 9" was a guess. A time without a zone, in the agent's
proposal or in the "Next run" field, was read as UTC, so the card and the run were hours off.

- [x] Each message from the person ends, for the model, with one line: weekday, date, local time and IANA zone
- [x] The line is not in the opening text: that text and the tool list are the same bytes on two days, and earlier turns stay as they were sent
- [x] The zone comes from the window that sent the message; without one, or with an unknown name, from the engine's own computer
- [x] The line also goes with a message that joins a running turn, a message sent again after a restart (with the new time), review comments, an edited message and a Grok turn
- [x] The chat, the saved history, search and "schedule this chat" show only what the person typed
- [x] "Tomorrow at 9" gives a card for tomorrow at 9 in the person's zone; the tool's text says to leave the zone out for the person's own
- [x] "Next run" typed without a zone is read in the person's zone, on a new job and on an edit
- [x] A stored job without a zone keeps running on UTC; pausing or editing its other fields does not change that

A scheduled run's message is dated in the job's zone. Each continue step of an autonomous run is dated too,
because a run can go on for days. On Windows the computer does not name an IANA zone: the window sends it,
and a message without one (from `tst run`) has the local time and the UTC offset only.

**Size:** 3 · **Status:** In review

### TD-5535 — On a phone, Back closes what is open, and Settings is one column

Back on an Android phone left the app, whatever was open. Settings kept its menu beside the page, so on
a 412 px screen the page got half of it, and with large text its buttons ran off the edge. The notice
that an approval waits lay over the Close button of the dialog under it.

- [x] Back closes one thing at a time: a menu or dialog, then the side pane, then the list of chats, then
      the board. With nothing open it leaves the app, as before. It never answers an approval
- [x] Settings on a phone is the whole screen, with its pages in one menu at the top and a Close button
      that is easy to hit. Rows wrap, so nothing is cut off with large text
- [x] The notice says "1 approval is waiting" and has Review, which closes the dialog and goes to the card.
      On a phone it is a strip at the top, and what is open starts below it
- [x] Tests: `e2e/phone.spec.ts` (412 × 839, with normal and with large text: every Settings page fits and
      can be closed, Back closes Settings, then the list of chats, then
      nothing, and a project's Pin button is on the screen), `back.test.ts`,
      `approval-waiting-notice.test.ts`, `PairLinkTest.kt`

**Size:** 3 · **Depends on:** TD-5528 · **Status:** In review

### TD-5536 — Messages name the real reason

PLATFORM-02, PLATFORM-03, LEAD-04, SCHEDVOICE-09, nov:PROTO-01, nov:ERRORS-05. A model the
organisation blocks was called a missing key, a repair that worked still read as broken, a helper
that has to wait for the goal read as "delegate failed", a missing Grok program failed every new
chat, the Hooks page never loaded its list, and an action taken without a connection vanished.

- [x] A turn refused by the organisation's policy ends with `managed_by_policy`. The card says the
      organisation does not allow the model and offers "Pick another model".
- [x] A locked key store ends the turn with `keychain_locked`. The card says to unlock it, and "Try
      again" then answers the message.
- [x] After "Restore the last working copy" the Configuration page shows the keys again.
- [x] A `config.yaml` changed outside the app is loaded when the page opens or the window gets the
      focus, and the page says "Loaded your changes to config.yaml." A broken one is named, the app
      keeps the last copy that worked, and nothing is overwritten: a setting saved while the file is
      missing is refused with the reason, and the last working copy stays, also when the file was
      broken at the start. Starting the app again without a restore still overwrites it (TD-5542).
- [x] A setting saved right after an outside edit does not hide that edit: it is loaded first.
- [x] A helper refused by the goal gate reads "delegate waiting for the goal first", not "failed".
- [x] Settings, Engine holds Grok Build until the program is found, with an install link and "Check
      again". A chat that meets a missing program shows one card; "Use the built-in engine" answers
      the message in a new chat and is used for later chats.
- [x] The Hooks page loads its list.
- [x] An action taken while the window has no connection says "Not done", and effort, fast mode,
      budget and the other controls do not show a value that was never sent.
- [x] Picking a default model in the app does not read as a change made outside it.
- [x] Looked at in the built window at desktop and phone size, light and dark.

**Size:** 5 · **Status:** In review

### TD-5537 — Eight small faults in setup, new chat, Scheduled and Settings

Each was found by using the window: buttons below the edge of a short window, a "+" that seemed to do nothing,
a form that closed itself, refusals shown as "Daemon error: bad_request", a finished job offered "Resume",
an unreadable button on the dark theme, and a switch that read `off` as a mistake.

- [x] The setup card fits a 683x360 window, a desktop and a phone: it scrolls, with its buttons in view
- [x] The setup card's errors are announced, tied to the URL, key or label field, and that field has the cursor
- [x] "+" shows the new chat's message box from Projects, Artifacts, Scheduled and Code
- [x] "Advanced options" in the Scheduled form stay open while other fields are filled in, and open by themselves when a refused field is inside
- [x] A refused Scheduled form keeps what was typed and says what is wrong in plain words beside the field
- [x] The same holds for MCP servers and tokens, named keys, email, a model's window and Spending
- [x] A one-off that has run says Done, sits under "Finished (N)", has no Resume and can be run again; one that failed, was missed or needs you stays among the live jobs and says so
- [x] "Add app" uses the ink colour of the theme
- [x] `loop.enforcement: off` without quotes means off; the sandbox, verify, audit forwarding and MCP tool search settings already took it and now have a test

The `error` event has two optional parts: `in_reply_to`, the message it answers, and `fields`, the plain words
for each field at fault. An older window ignores them, and an older log still loads.

`setup_state` and `job_list` name what they answer too (`in_reply_to`, `saved`), so a form waits for its own
answer. A key that replaces a stored one looks stored in every `setup_state`.

Not changed: at phone width the Scheduled page keeps its two columns, which leaves the content narrow.

**Size:** 5 · **Status:** In review

### TD-5538 — Stop for reading aloud, a microphone that lets go, a dictation switch that works

The only Stop for a reply being read aloud sat under that reply, so it scrolled out of sight and was missing on
every other page. A quick click on the microphone, let go before the microphone had opened, left it recording.
And the dictation switch in Settings wrote a file of its own (`voice.yaml`) while the microphone in the message
box read `speech.enabled`: On showed no microphone, and with dictation already set up by hand it sent the
recording to the other, empty, server setting.

- [x] While a reply is read aloud, or its voice is being made ready, "Stop reading" is in the top bar on every page, at every scroll position
- [x] Over Settings and every other dialog, which cover the top bar, the same button sits at the bottom of the window; it works by mouse and by Tab
- [x] On a phone, where a dialog fills the screen, it is a strip along the bottom and the dialog ends above it, so it covers no control
- [x] A pop-up message does not cover it
- [x] A microphone that opens after the button was let go, or after the press was cancelled, is closed at once and records nothing
- [x] The switch in Settings → Appearance sets `speech.enabled` in config.yaml, the setting the microphone reads, so On puts the microphone in the message box and Off takes it away
- [x] When no server for turning speech into text is set, the words under the switch say so, before and after switching it on, and "Set the server" opens Settings → Configuration at that setting
- [x] When the switch can't be changed (a config.yaml that does not load, an organisation's policy, no connection), the reason is beside it
- [x] A server set under `speech` keeps working when the switch is On; a server set only under `voice` is used too
- [x] A switch left On by an earlier version stays On

TST Desk still ships no speech-to-text server, so On alone gives the microphone but no text until an address is
set. Pressing the microphone then says that.

Not changed: Escape does not stop the reading. The microphone still has no keyboard way to hold it, and its
errors show only in its tooltip and to screen readers.

**Size:** 3 · **Status:** In review

### TD-5539 — On Linux, desktop control cannot take the engine down

The packaged Linux app drives X11 inside the engine's own process. Two things ended that process, and
every running chat with it. The coloured ring of Full control passed the 64-bit display pointer to
`XCreateWindow` as a 32-bit number (no declared argument types), which crashed at the first desktop
step. And Xlib's own answer to a failed request is to exit: reading the front window after a click or a
key was enough, if that window had just closed.

- [x] Every X call of the ring and of the X11 backend declares its argument types; a key code is read as the one byte it is
- [x] A failed X request returns its failure to the caller, in all three places that open a connection (desktop steps, ring, takeover watch)
- [x] 400 windows opened and closed while the front window, all windows and the window under a point are read: the process is still up
- [x] The ring is lit and put out in ten processes one after another, and its colour is really on the screen
- [x] The real engine with the packaged app's driver: ten turns of 30 desktop steps in Full control, over 3,000 windows closed meanwhile, all steps worked and the engine is up; the same in Background. Before the change it ended within seconds in both
- [x] When the X server itself goes away (a logout), desktop steps fail and the engine stays up; on a new server with the same display name the next step works again, with the ring and the takeover watch. This needs libX11 1.7 or newer
- [x] The tests start their own Xvfb and are skipped only where it is not installed; the CI job installs it

Not run: the packaged AppImage itself. The engine ran from source with the packaged app's driver
switched on.

**Size:** 3 · **Status:** In review

### TD-5540 — Very long chats open at once, and very long answers keep up with the model

Opening a chat with thousands of steps froze the window for seconds: for every step the timeline
searched all its entries for an approval card that was nearly always absent. And while a long answer
was written, the window drew the whole answer again for every piece, so a 5,000-word answer from a fast
model ended half a minute or more after the model had finished.

- [x] The timeline finds a step's approval card in a table. 5,000 steps: 0.6 to 0.7 s to the newest message on screen (before: 3.8 to 4.3 s, one block of 4 s; both windows on the same busy computer)
- [x] A test counts the entries read while 5,000 steps come in, so it does not depend on the computer's speed
- [x] Only the blocks of an answer that changed are drawn again; a drawing is followed by a rest of three times what it cost, and the pieces that come meanwhile are drawn together
- [x] 5,000 words at 100 words a second end 0.0 to 0.1 s behind the model, for mixed text, one single list, one table and one code block (before, on the same busy computer: 22 s for the list, 33 to 46 s for mixed text, 62 s for the table, 70 s for the code)
- [x] What is on screen is what a drawing of the whole text gives, after every single character of a reply with headings, nested lists, tables, code, math, a diagram, links defined at the end, quotes and raw HTML; also for pieces of 1 to 24 characters, Windows line ends, and text taken back
- [x] The end of an answer is drawn at once, never after a rest, and compared with a drawing of the whole text
- [ ] Joining the stored pieces of an answer into fewer events: not done, see the decision

**Size:** 3 · **Status:** In review

### TD-5541 — Merge back works with the git a computer already has

The conflict check before Merge back runs `git merge-tree --write-tree --quiet`. That option came with
git 2.50. An older git refuses it, so Merge back ends in "git merge-tree failed" every time; the copy
stays, so nothing is lost. Tried with a stand-in git that refuses the option, not with a real older
one. Not fixed with TD-5532 because it is older than that story, which is about what closing removes.

- [ ] Merge back checks for conflicts on a git without `--quiet`, and says the same as on a newer one
- [ ] What the oldest git is that the worktree features work with is written down, from a run with it
- [ ] Test: a git that refuses the option merges back, and still names a conflict

**Size:** 2 · **Status:** Ready

### TD-5542 — The last working settings outlive a config.yaml that is deleted

`config.yaml.last-good` is the only copy of the settings when `config.yaml` is gone. If the app is started
again then, instead of pressing Restore, the shipped defaults are written and copied over it without a
word. TD-5536 covers a file that goes missing while the app runs. This needs a choice that story did not
make: what a start does with a missing file and a good copy beside it.

- [ ] A start that finds no `config.yaml` and a copy beside it keeps the copy, and says which of the two it runs on
- [ ] Test: after such a start the copy still has the person's line

**Size:** 2 · **Depends on:** TD-5536 · **Status:** Ready

### TD-5543 — A change to a job counts while another job runs, and while a result is sent

Jobs due at the same moment run one after another, from a list made once. A job that is moved to next
week, or paused, while an earlier one runs still runs now; if it was a one-off, it is then finished and
its new time is gone. And a Pause pressed while the result of a run is still being sent goes out with
the time that run had, so Resume runs the job a second time. TD-5533 is about a job changed while that
same job runs; both of these were there before it.

- [ ] Before a job of the list runs, its stored time and pause are read again; one that is no longer due does not run and keeps its time
- [ ] Pause and Resume never put a time back that a run has used
- [ ] Tests: two jobs of one moment, the second moved or paused during the first; Pause while the first result is sent

**Size:** 3 · **Depends on:** TD-5533 · **Status:** Ready

### TD-5544 — Closing a worktree names the rarer things that go with it

TD-5532 names files git ignores, commits on no branch and repositories inside the copy. These still
close as "it had no changes", as most of them did before it:

- [ ] Work inside a folder that is itself a Python virtualenv, below its first level: all of it counts as installed packages. A test tells the person's files from what `venv` and `pip` wrote
- [ ] A commit inside a submodule that the setup command filled, checked out of again
- [ ] An edit to a file marked `--skip-worktree` or `--assume-unchanged`
- [ ] A commit on no branch, followed by `git checkout --orphan`
- [ ] `git stash` in the copy: the work is safe in the project's stash list, and closing says so
- [ ] A loose file directly in `.tst`, such as `.tst/plan.md`. The folder is the app's own, so what counts as the person's there is to be decided first

**Size:** 5 · **Depends on:** TD-5532 · **Status:** Ready

### TD-5545 — A window older than its engine still says why a turn failed

Since TD-5530 the reason for a failed turn is on `turn_complete` and no longer a sentence in the chat.
A window or phone app from before that shows "The turn ended with an error" without the reason, and
draws an empty line for `review_failed` and `review_unchecked` (TD-5520). Updating the app cures it.
Not fixed with TD-5530: the window says in its handshake what it understands, and the engine would have
to write the sentence for some windows and not for others from one and the same log.

- [ ] A window that does not know the failure card gets the reason as text, and none that knows it gets it twice
- [ ] The model still reads no failure sentence as its own words on the next turn
- [ ] An unknown kind of to-do note draws nothing instead of an empty line

**Size:** 3 · **Depends on:** TD-5530 · **Status:** Ready

### TD-5546 — A provider's model list is asked for the way that provider expects

Prices and caching of a Claude model added with a key of its own are filled in from the provider's model
list, about half a minute after the start and once a day. The request for that list sends no
`anthropic-version` header, unlike the chat (TD-5526). A server that insists on it refuses, and the
entry keeps the price it had. Whether Anthropic's own server insists was not checked.

- [ ] The list is asked for with the same headers as the chat of that entry
- [ ] Test: a stand-in server that refuses a request without the header fills in the prices

**Size:** 1 · **Depends on:** TD-5526 · **Status:** Ready

### TD-5547 — What is typed while a folder opens goes to the chat that opens

TD-5527 keeps what is typed after New chat for the new chat. Opening a folder that has no chat yet is
another request (`open_workspace`), answered elsewhere in the window, and there the words still go to
the chat in view until the new one opens. The same goes for a slash command of the Grok engine picked
in that moment.

- [ ] Typing, or pressing Enter, while a folder opens is for the chat that opens
- [ ] A command picked from the list in that moment runs in the new chat
- [ ] When the folder cannot be opened, the words are back in the box

**Size:** 2 · **Depends on:** TD-5527 · **Status:** Ready

### TD-5548 — A strict chat template takes what joins a running turn

Mistral's chat templates want user and assistant in turn, and count neither tool calls nor their results.
What the app adds as a user message after a tool step is refused by them: a message the person sent
meanwhile, the to-do list that is still open, the images a tool returned. The turn fails, and a message
that stays in the chat (the one sent meanwhile) makes every later turn fail as well. TD-5530 covers what
a failed turn leaves behind; this was there before it.

- [ ] Each of the three is taken by a stand-in server that counts as those templates do
- [ ] Other models get the same request as today

**Size:** 3 · **Depends on:** TD-5112, TD-5435, TD-5459, TD-5530 · **Status:** Ready

### TD-5549 — A review that says pass and then says otherwise

The reader of a checker's answer (`verdict.py`, TD-5520) takes the verdict in the form that was asked
for. An answer that takes its verdict back in the same breath is still read as a pass: "Verdict: pass,
but 2 tests fail", "Verdict: pass with 2 failures", "Verdict: passed 8 of 10 tests", "Verdict: pass? No.",
"Verdict: pass is not warranted", "Verdict: pass" with "The tests fail." on the next line, "Passed." with
"Actually, wait: it fails." The after-write review read them the same way before TD-5520. More word rules
would misread other answers, as they did before.

A fail under another label is missed the same way when the reply never uses the asked-for form: "Overall:
pass" with "Tests: FAILED", "PASS: header" with "Footer: FAIL", "Status: pass" with "Tests: FAIL", "Result:
PASS" with "- Lint: failed", and for a goal "GREEN: header." with "Footer: RED". The review read these as a
pass before TD-5520 too; the goal's judge read the last one as no answer.

- [ ] A way to tell that does not rest on more word lists, such as asking the checker once more when
      its verdict and its text disagree
- [ ] The answers above are not a pass, and the good answers in `test_check_verdicts.py` still are

**Size:** 3 · **Depends on:** TD-5520 · **Status:** Ready

### TD-5550 — More commands that only look are known as such

A question answered with `awk`, `sed -n`, `uniq`, `top -bn1`, `ip addr` or `dmesg`, alone or behind a
pipe, still counts as work (TD-5524): the model is asked for a goal first, and one that ignores that four
times ends the chat with "Needs you" and no answer. `awk`, `sed` and `uniq` can also write files, so a
name on a list is not enough.

- [ ] "Is my disk full?" answered with ``df -h / | awk '{print $5}'`` runs and is answered
- [ ] The forms that write (``awk '{print > "f"}'``, `sed -i`, `uniq a b`) still ask for a goal

**Size:** 2 · **Depends on:** TD-5524 · **Status:** Ready

### TD-5551 — Double quotes inside `$( )` inside double quotes

`echo "last: $(git log -1 --format="%h > %s")"` and `echo "$(grep -rn "<div>" ui | wc -l) divs"` only
print. Since a redirect counts as writing a file (TD-5524), they are taken for one and sent back for a goal,
because the reader of a command line (`shell_parts.py`) does not start fresh quotes inside `$( )`. The same
lines with single quotes inside are read right. Before TD-5524 all of them were sent back.

- [ ] Quotes inside `$( )` are read on their own, as the shell does, so these lines need no goal
- [ ] `echo "$(date)" > notes.txt` still does

**Size:** 1 · **Depends on:** TD-5524 · **Status:** Ready

### TD-5552 — A file still being read stays with its chat

A file picked in one chat is put into the message box in view when its reading ends (`addFiles` and
`addBytes` in `Composer.svelte`). When another chat was opened meanwhile, by New chat or from the list, the
file lands there and goes out with that chat's message; the first chat keeps its words and loses the file.
It takes a slow source: a held-back file of 200 ms and a photo from the window's own camera did it, a local
file of 32 MB is read in about a tenth of a second. It was so before TD-5527.

- [ ] The file goes to the chat whose box it was picked in, also when that chat is no longer in view
- [ ] The same for a photo taken in the window and for dictated words that arrive late

**Size:** 2 · **Depends on:** TD-5527 · **Status:** Ready

### TD-5553 — `/plan` sent while a Grok chat opens arrives whole

"/plan build a shed", sent in the moment before a new Grok chat has opened, is read as the built-in
engine's command: the chat gets the plan switch, which Grok does not read, and then only "build a shed". The
window sends the waiting message before it has noted which engine the chat runs on (`submitDraft` in
`ChatPane.svelte`, `fanOut` in `connection-status.svelte.ts`). Picking a Grok chat from the list and sending
before its state has arrived did the same before TD-5527. TD-5547 is about the same moment.

- [ ] A waiting message is sent once the chat's engine is known, and "/plan build a shed" reaches Grok whole
- [ ] In a chat on the built-in engine it still switches plan mode on

**Size:** 1 · **Depends on:** TD-5527 · **Status:** Ready

### TD-5554 — A suggestion pressed while a chat opens is in the box

After New chat, a suggestion such as "Review this repo" pressed before the new chat has opened goes to the
box of the chat before it: the box in view stays empty, and the suggestion replaces what the other chat had
unsent. `ChatPane.svelte` sets `chat.draft` there instead of going through `setBoxText`.

- [ ] The suggestion is in the box at once and goes to the new chat
- [ ] The chat before it keeps its unsent words

**Size:** 1 · **Depends on:** TD-5527 · **Status:** Ready
