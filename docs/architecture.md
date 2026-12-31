# Architecture guide

How TST Desk is put together, why the pieces sit where they do, and where a contributor plugs
in. Written for someone who has cloned the repo and wants to change something without breaking
the invariants.

The spec (`docs/tst-desk-spec.md`) says what we are building. This says how it is built. Where
the two disagree, the spec wins and this file is the bug.

Every table and every code block below is checked against the code by
`core/tests/test_docs_architecture_guide.py`. The protocol tables are written from
`core/tstd/protocol.py` and compared against its discriminated unions, so adding a message
without documenting it fails the suite. The "how to add a tool" walkthrough (and the plugin `register()` walkthrough)
are registered and dispatched by that test, so a walkthrough that stopped working fails too.

---

## 1. Three processes, one product

TST Desk is not one program. It is a daemon with two clients that happen to ship in the same
installer.

```
┌───────────────────────────────────────────────────────────┐
│  Window  —  SvelteKit + Svelte 5  (ui/)                   │
│  Renders events. Sends messages. Owns no truth.           │
└─────────────────────────┬─────────────────────────────────┘
                          │  WebSocket, JSON frames, 127.0.0.1
┌─────────────────────────▼─────────────────────────────────┐
│  tstd  —  Python daemon  (core/tstd/)                     │
│  Sessions, agent loop, router, context, tools, audit.     │
│  Outlives the window. Outlives the host.                  │
└───────────────────────────────────────────────────────────┘
             ▲
             │  spawn / supervise / shut down  (no keychain — see below)
┌────────────┴──────────────────────────────────────────────┐
│  Host  —  Rust + Tauri 2  (shell/)                        │
│  Deliberately thin. No business logic.                    │
└───────────────────────────────────────────────────────────┘
```

**The daemon (`core/tstd/`)** holds every piece of state that matters: the session registry, each
session's append-only event log, the conversation, the boundary, the policy, the cost ledger, the
audit database. It binds a WebSocket server to loopback by default. A non-loopback bind is
refused by `validate_interface` in `core/tstd/ws.py` unless `remote.bind` names a Tailscale
address (never `0.0.0.0` / `::`) — prime directive §2.1, with the spec §8 opt-in.

The audit database (`core/tstd/audit.py`) is insert-only in code and tamper-evident on disk
(TD-5420). Each audit table is a hash chain in rowid order: `prev_hash`, `row_hash` (SHA-256 of
`prev_hash`, a newline and the canonical JSON of the rowid and the row's non-NULL columns,
`core/tstd/audit_hash.py`), `mac` (HMAC-SHA256 of `row_hash`) and `key_id`, written in the same
`BEGIN IMMEDIATE` transaction as the row by one chained insert (`core/tstd/audit_chain.py`).
`chain_genesis` holds, per table, a signed digest over the rows written before chaining; once
the first one is committed, `core/tstd/audit_marker.py` records outside the database that the folder's log was
chained (copied to the keychain whenever it can be used), so a genesis is never made again over
rows that exist, nor while that record cannot be read. The columns hashed are fixed in code
(`core/tstd/audit_schema.py`) and compared with `PRAGMA table_xinfo`: a table whose columns
changed is reported and its rows are not trusted. The whole structure must be what this build's
migrations make (`core/tstd/audit_structure.py`, checked by `core/tstd/audit_guard.py` at open,
whenever `PRAGMA schema_version` moves, after a failed insert, and by reading back each row): a
database that differs is set aside as `audit.db.tampered-<stamp>`, one SQLite cannot read (after
one reopen and retry for "malformed") as `audit.db.damaged-<stamp>`, one whose schema version this
build does not know as `audit.db.newer-<stamp>` (below), all noted in
`audit.tampered.json` (`core/tstd/audit_tamper.py`) under one process-wide lock, and a new one
takes the whole pending write. Spend (caps, today's totals, the usage report) is read from
`audit.db` and every kept file, read-only (`core/tstd/audit_spend.py`). A run
that cannot read the chain-begun record makes no genesis at all. The integrity key is in the OS
keychain under a per-folder account, or `audit.key` in the data folder when that cannot be used
(`core/tstd/audit_key.py`); it is looked up in the writer's thread, never on the event loop.
`AuditStore.verify_chain` (`core/tstd/audit_verify.py`) walks every chain and names the first bad
row, whatever is stored in it; Doctor runs it through the audit writer's queue, and says the file
was not checked when this run's log is in memory. It detects an edit, insertion, deletion or
renumbering of any row but the newest; it cannot see the newest rows removed, and anyone with
the database and the key can rewrite it.

**Approvals (TD-5421, schema v10 and v13).** Every pending approval (a tool call's card, an external
import, a Grok permission request) is decided in one place,
`Session._await_approval_resolution`, and each decision is one row of the chained, insert-only
`approvals` table: `session_id` (references `sessions`), `tool_call_id`, `tool_call` (the
`tool_calls` row it decided, or NULL), `outcome` (`approved`,
`denied`, `always_allowed`, `skip_all`, `stopped`, `timed_out`), `approver_kind` (`window`,
`os_notification`, `cli`, `phone`, `paired_computer`, `remote_token`, `tst_desk`, `telegram`), `approver`
(the device's display name, or its public id when its record is gone; NULL when the kind says it
all), `reason` (a deny reason, scrubbed), `ts`, and the chain columns. Whoever resolves the
approval says who (`core/tstd/approval_record.py`): a connection that authenticated with a
paired device is what that device's record says (`phone` or `paired_computer`, the kind the
registry held at the handshake, `WSServer.device_kind_of`), never a hello feature (`bridge` makes
no one a paired computer); without a device, a remote connection is the legacy `remote_token`,
the window is told by its `local_card` feature and any other loopback client is `cli`; and the
window adds `via: "os_notification"` to an Approve or Deny from the OS notification's buttons,
believed only from the window. A button under an alert in Telegram is `telegram` (TD-5599). A timeout is `tst_desk`. A background worker stopped at its
card (TD-5423) records it `stopped`: by `tst_desk` for `delegate_stop` or its turn's end, by the
connection for the window's Stop on that worker; a session cancel records none, as before. No token, key, pairing secret or address
is ever stored. The audit writer holds the decision of a tool call still waiting on its result
and writes it in the same op as that call's `tool_calls` row, its `tool_call` that row's id
(`Insert.refs`, as `allowed_calls`); a Grok permission whose call is already waiting under the same
id is held and linked the same way, and so is a delegate, workflow task or checker child's call
(TD-5423): it is relayed onto the parent's log before it runs, so its decision is held and written
with the worker's own `tool_calls` row. Any other decision (an external import, a
Grok permission asked before its call, an id two waiting calls share) is written at once naming none, and so is a held one when the turn ends without
the result or TST Desk quits. The Audit view joins a call to its approval by that id alone, never
by call id: models repeat `call_0` across turns. The table is made with its chain columns; a log chained at v9 gets its genesis
the first time the chain is used after the step, while the table is empty
(`Chain._late_genesis`), so it verifies as before. `SCHEMA_V9` alters only the eleven tables v9
knew (`audit_chain.V9_TABLES`), so it makes the same SQL however many tables later steps add.

**A call before its turn (TD-5525, schema v12).** The audit writer writes each model call when it
finishes, not with its turn's row: calls held in memory until the turn ended were gone after a
kill. The store never changes a row, and the turn's row number is not known yet, so `turns` and
`model_calls` each hold a `turn_key`, a random id the writer makes at a turn's first call and
drops when the turn ends. A set-aside in between leaves the two in different files, and neither
names the other's row number. Classifier calls and a summary written between turns have no key.
`turn_id` is only set in rows from before v12; `audit_queries` reads a call's turn from either.
Older files lack the column, which reads empty (`LATE_STEPS` in `core/tstd/audit_schema.py` lists
the columns each step added).

**A newer audit schema (TD-5421).** An `audit.db` whose `schema_migrations` names a version this
build does not know, in a folder not marked newer, is set aside as `audit.db.newer-<stamp>` (its
`-wal` and `-shm` with it, 0600, never deleted), noted with why "written by a newer TST Desk
(schema vN); this version cannot check it", and a new `audit.db` is started at once
(`GuardedStore._problem` returns a `StructureMismatch` of kind `newer`; at open, after a failed
write and for a file put at the path mid-run alike), so recording stays on disk. Spend and the
Audit view read it like every kept file. Doctor's audit row fails for it as for any set-aside,
saying a newer TST Desk wrote it, never that it was changed, and the view's and export's check is
`broken` and names it among the unchecked sources. A folder marked newer (`data_version.json`) is
not checked and records in memory as before; Doctor's in-memory row, the view's check and the
usage export's gate still fail while the note names a set-aside. A log at a known version whose
structure differs is still set aside as tampered.

**Forwarding with no server (TD-5422).** `audit.forward` in config.yaml (`off`, the default;
`jsonl`; `oslog`) sends every committed row on as well (`core/tstd/audit_forward.py`).
`ChainTx` collects each row it inserted, chain columns included (`audit_insert.Committed`), and
`Chain.transaction` hands them to the store's forward only after `COMMIT` returns, still under
the chain lock, so they leave in chain order and a rolled-back write forwards nothing. A row
goes out as one JSON object: its table, rowid, data columns passed through `redact_structure`
(as the export), `redacted`, and its stored `prev_hash`, `row_hash`, `mac` and `key_id`. `jsonl`
appends it to `audit.jsonl` beside `audit.db` (0600, rotated at 10 MiB to `audit.jsonl.1`);
`oslog` writes it to the local syslog UNIX socket on Linux and macOS, or the Application event
log through advapi32 on Windows (`core/tstd/audit_forward_os.py`): no address, UDP or TCP. A
forward that fails is counted and logged without row content; it never raises into the write.
The daemon makes one `AuditForward`, hands it to every store it opens (`set_forward`, kept
across a set-aside's new connection) and applies the key at start and on every config reload.

**The host (`shell/`)** manages the window and the daemon process lifecycle: it resolves the
`tstd` binary, attaches when `port.json` names a live listener, and otherwise spawns with
`--data-dir` and `--parent-pid`. It probes the handshake and supervises: a daemon that ends is
started again, three times quickly and then with a pause that grows to half an hour, for as long
as the app is open (TD-5583). A daemon that runs but answers nothing is not restarted; the window
says so and offers "Start the engine again" (`start_engine_again`). Closing the window hides it and
leaves `tstd` running; Quit shuts down the daemon this host started and reaps the process group, also
while it is still starting. A host that only attached closes its own connection and leaves the daemon
to its owner: it has no such button either, and its window says whose engine it is (`shared` in
`daemon-status`, TD-5605).

A daemon can outlive its host (TD-5603). The host starts it with `--outlive`; one that does not know
the option ends with exit status 2 and is started without it. When the host is gone, such a daemon
goes on while a chat is at work (`Session.at_work`), a job runs, or a window or `tst` on this computer
is connected, and until it has looked which chats go on after its start. Then it ends. A phone alone
doesn't keep it, nor does a background command. The next host finds it by `port.json`. Whose daemon it is, the lock
on `window.lock` says: the host that holds it looks after the daemon, restarts it and stops it on
Quit, and the system gives the lock back when that host dies. A daemon of another version, told by
`engine_version` in `hello_ack`, is replaced: `drain` with `between_steps` holds it between two steps,
then it gets `shutdown` and the new one starts. No chat gets on while it is held, so the host asks
for 3 s at a time and lets it go on for 15 s in between; only an update that the person asked for
holds it for as long as a step lasts. One that names no version is replaced once nothing
runs. A daemon that a living host has is left alone.

While turns are open, Quit offers three answers. "Keep working" hides the windows, or minimises them
where nothing shows a tray icon, and quits when nothing has been at work for three looks, 3 s apart:
no `busy` row, those that wait for their model server included. If the daemon can't be started any
more, it shows a window. "Stop everything and quit" sends `shutdown` with `stop_work`, also to a daemon
that is only starting; if none runs it starts one for it, which would else go on with the turns that
it finds on the disk at the next start. The question names the scheduled jobs.
"Restart to update" waits for the step that runs, or asks first with a daemon that can't stop between
two steps. A daemon that doesn't answer `list_sessions` within 3 s may be at work: Quit and the
update ask then as well (TD-5611). `--background` starts the host with its windows hidden, and `--keep-working` beside it goes
on with "Keep working" after an update. "Start with the computer" writes the
system's own login entry with `--background`. The host also exposes the
daemon's port and token to the webview through a Tauri command, so the window never reads the
port file itself. AGENTS.md §6
states the rule plainly: *"Keep it thin. … Business logic belongs in Python."* The host never
parses a protocol message beyond `hello_ack`, `drain_result` and, before Quit, the busy rows of one
`session_list` and the names in one `job_list`. When you find yourself wanting to add
a decision to the Rust side, that is the signal that it belongs in `tstd` instead.

One correction to the layout you may have read elsewhere: **the keychain is not in the host.**
AGENTS.md §6 lists it among the host's jobs, but there is no keychain code in `shell/` at all.
Secrets live in `core/tstd/keychain.py`, which shells out to `security` on macOS, `secret-tool`
on Linux, and the Windows credential store, all under the service name
`com.thatsimpletech.tstdesk`. Native folder picking is likewise driven from the UI through the
Tauri dialog plugin rather than from Rust. The host's native surface is narrow by design: window
state, dialog, opener, tray (TD-4703), and the release updater (TD-4837).
The updater asks GitHub for `tstdesk-v*` releases and, on a packaged app,
replaces that app only after `SHA256SUMS.txt` matches. It sends no
identifier. On macOS, a global shortcut (⌘⇧.) toggles
the quick-entry overlay (TD-4702); registration failure surfaces
Accessibility copy in the main window. The opener's `opener:allow-open-path` grant is intentionally left
without a path scope (`shell/capabilities/default.json`): the paths the UI opens are
daemon-assembled — stack files, diff headers, usage exports — and land under whichever workspace
the user picked this session or in the app data dir, while Tauri opener scopes are static
capability globs with no supported way to extend them at runtime, so a scope tight enough to
mean anything would break all three surfaces. Scoping that grant alone also reduces nothing:
the host's own `open_path` command (`shell/src/lib.rs`) performs the identical OS open outside
the capability system, so the residual risk — a compromised frontend asking the OS to open an
arbitrary path — rides that command regardless, and is bounded by provenance (daemon-derived
paths, never free text) rather than by a glob.

**TST Desk's own browser (TD-5471)** is the one place the host does more than manage windows,
because a page view has to live in a window. On macOS each chat gets a tab: a `WKWebView` the host
makes itself (`shell/src/browser/mac/`), outside Tauri's webviews, so a page has no IPC bridge into
the app and the app's windows stay single-webview windows for the code that looks them up. Tabs
share one saved profile (a WebKit data store by identifier), so logins last. The Browser pane
places the chat's tab over its body (`browser_place`, `browser_park`, `browser_open`,
`browser_go`, `browser_tabs`; the `browser-tab` event); a tab no pane shows waits in an invisible,
click-through 1×1 window, where it keeps drawing. The daemon drives tabs over
`{data_dir}/browser.sock`, an owner-only Unix socket like `cu-agent.sock`: one JSON request per
line (`status`, `open`, `go`, `eval`, `snapshot`, `click`, `keys`, `fill_login`, `close`), one
reply per line. The host only runs those verbs; what to read, waiting, scrolling, the tools, which
folder a local page may read (`open`'s `read_access`), which sites ask and their approval are the
daemon's (`core/tstd/browser/panel.py`). Clicks and keys are AppKit events sent to the view,
which pages treat as the person's own. Page scripts the host runs, and a watcher that reports the
hosts where a password is typed (`status`'s `password_hosts`, kept in
`browser-password-hosts.json`), live in WebKit's client script world, which the page cannot see.
`fill_login` types a saved login from the daemon's keychain into the page; the password goes to
the page only. The pane's Stop (`browser_stop`) makes the host refuse the daemon's requests for
that tab (`stopped`) until Resume. Downloads save to the Downloads folder and each tab lists
them. Windows and Linux do not serve the socket yet (TD-5474).

**The agent's Chrome (TD-5591)** is the daemon's alone: it starts the person's installed Chrome,
Edge, Chromium or Brave without a window and with a throw-away profile in
`{data_dir}/browser-run/`, and speaks Chrome's control protocol over two pipes, never a port
(`core/tstd/browser/chrome*.py`). On Windows and Linux it is the browser of all `browser_*` tools;
on macOS (`panel_and_chrome.py`) pages from the disk open in it and the web in the side panel, and
a chat's tools act on whichever it opened last. A page from the disk gets an address
`http://<name>.tst-desk.localhost/`, which no server answers: the daemon hands out the files of its
folder over the pipe, without hidden ones. `browser_check` (`core/tstd/tools/browser_check.py`) is
one look at a page; its result carries a check's exit code, so the todo loop reads it like a
command's (`core/tstd/page_checks.py`). The daemon closes the page at the turn's end, and a
worker's when the worker ends.

**The window (`ui/`)** is a renderer. AGENTS.md §6 again: *"The UI never derives truth it wasn't
given — if the daemon didn't send it, don't infer it."* Every number in the title bar, every
approval card, every timeline entry is a daemon event the UI was handed. The live-model
pill is `{slug} · {host}` from `tier_state` (TD-1720); the UI does not guess a host
from the slug.

### Why a separate process at all

Spec §2 calls this the single most important architectural decision, and it buys three features
with one mechanism:

1. **Coworker mode.** Close the window; the session keeps running.
2. **Remote attach.** Bind the same socket to a Tailscale interface later and a phone can watch
   a running session. No new subsystem — the same protocol through a different door.
3. **The CLI comes free.** Same daemon, different client.

All three are the same property stated three ways: *the session is not the connection*.

### How a client finds the daemon

The daemon writes `port.json` into its data directory (`write_port_file`, `core/tstd/ws.py`)
carrying the port, an auth token and the daemon's pid, and `outlive: true` when it goes on with its
work after its host is gone (`--outlive`, TD-5603). It is written to a
temporary name, chmod'd `0600`, and moved into place with `os.replace`, so a host polling for it
never sees a half-written file. The token is 64 hex characters and is regenerated on every
`start()`, so it rotates with each daemon restart.

The host reads it and checks the `pid` matches the child it just spawned — a daemon killed with
`SIGKILL` leaves the file behind, and connecting to a stale port is worse than waiting. There is
no discovery protocol and no broadcast; the file on disk is the rendezvous, and the filesystem's
own permissions are what keep the token private. (`core/tstd/discovery.py`, despite the name, is
not this — it discovers model slugs from a local OpenAI-compatible endpoint.)

**`tst run` (TD-3101)** is a second client of that same file. It checks the pid is live,
presents the token in `hello` at `PROTOCOL_VERSION`, and never binds a socket. If the file is
missing or the pid is dead it spawns `python -m tstd.daemon --data-dir <dir>` — not
`--parent-pid` — and leaves the daemon up. Every command that needs a daemon (`run`, `attach`,
`pair`, `devices`, `machines`, `audit`, `support-bundle`) then waits until the port file is live
or that daemon exits, not a fixed time (TD-5477). An exit fails at once with the exit code and
the last lines of the daemon's stderr, which goes to `logs/tstd.stderr.log` as the host's does.
A daemon that exits because another one owns the data dir (TD-5022) is not a failure while that
one holds the lock: runs started together on one data dir wait for the winner. A daemon that
neither opens its port nor exits within five minutes is given up on, with a message naming
`tstd.log` and `tstd.stderr.log`. A turn is `open_workspace` → `user_message` → print
`assistant_delta` text → exit 1 if `turn_complete.failed`, with the code and
`failure.detail` on stderr (TD-5530). An
`approval_request` on a TTY is the same card as attach (TD-3103); without a
TTY, `tst run` prints copy to use the window and exits rather than hanging
on stdin. The headless harness (TD-1401) stays the mock path; `tst run` is
not a second harness.

**`tst run` for scripts (TD-5111)** adds no protocol message. `--session <id>`
and `--continue` send `list_sessions`, pick the row (the named id, or the
local, unarchived session of `--workspace` that has not ended, newest by
`updated_at`, which the daemon moves when a turn starts), refuse it while
`busy`, then `attach` from `event_count + 1` so no earlier turn replays,
and send `user_message` with `only_if_idle: true`, so the daemon refuses it
with `session_busy` if another run got a turn in after that list (TD-5160).
The turn is the events from the `user_turn`
carrying that message to its `turn_complete`; a `[REDACTED]` in that
`user_turn` stands for the secret-shaped text the daemon scrubbed. The message comes
from `--message`, or from stdin for `--message -` or no `--message` (a
terminal is read only for `-`). `--output json` prints one object,
`{session_id, status, reply, cost, error, outcome, needs, before, card, not_run}`, where `reply` is the
turn's report as a scheduled job sends it (`core/tstd/turn_report.py`): the last
reply before the app's first end-of-turn note (`todo_loop` `review_started`,
`compared` or another with `asks_goal`) and, after an empty line, the last later
reply that says something else, without the line about the goal once the app had asked
for it, and without the answer to a step's question (`goal_check`). A reply that the app took for a
promise (`promise_asked`) stays in front of the two when no call came after it. `cost` is
`turn_complete.cost`, `error` is `null` or `{code, message}` (for a failed
model call the message is `turn_complete.failure.detail`, TD-5530), and `outcome`,
`needs`, `before` and `not_run` are how the job ended (TD-5521, TD-5524), as on
`turn_complete`. `card` is what a person reads of it (TD-5607): `{state, line, more}`, or `null` for a
turn that was no job. A turn that needs the person still exits 0 when nothing failed, and text mode
prints the card's title and sentence on stderr.
Text mode prints everything the agent says up to that note as it arrives, and the
rest of the report at the end;
`--output ndjson` prints each of the session's events as received, one per
line. Errors and refusals go to stderr in every mode, and so does a note when
the session works in a git worktree (TD-5126): its branch and path, from the
session's `worktree_state` event, or for `--session` and `--continue` from the
row's `worktree`. The run does not wait for a model server that is
down (`wait_for_server: false` on its `user_message`): after the normal tries
the turn fails with the server's error, and the command with it. Neither
machine mode prompts: an `approval_request` ends the run and the turn waits for the
window. Exit codes:

| Code | `status` | Meaning |
|---|---|---|
| 0 | `success` | The turn completed and no tool call was refused |
| 1 | `error` | The turn failed, the daemon refused the message, or the run timed out or lost the daemon |
| 2 | — | Usage error (argparse, or no message) |
| 3 | `refused` | The turn completed, but a gate refused a tool call: `boundary_refusal`, `policy_denied`, `approval_denied`, `plan_mode`, `ask_held` or `hook_blocked` (a `--deny` rule, a `--on-ask deny-and-continue` refusal, and a `before_tool` hook's block count here, and so does what a chat with "Ask me once, at the end" holds for its person), or a `user_prompt` hook blocked the message (`hook_blocked` on `turn_complete`) |
| 4 | `approval_needed` | A call is waiting for approval that this run could not give, or the turn paused for a person (a cap, TD-5161); the turn waits for the window |

**Per-run permissions (TD-5118).** `--allow RULE` and `--deny RULE` (each
repeatable; a rule is `TOOL` or `TOOL:ARGS`, the globs of a `policy.rules`
entry, split at the first colon) and `--on-ask prompt|deny-and-continue`
ride on the `user_message` as `run_permissions: {allow, deny, on_ask}`,
sent only when one is set. The daemon keeps them on the session for the
one turn that message starts: the loop sets them as it takes the message
and `turn_complete` clears them, and the queue file never keeps them, so a
held message a restart brings back runs under the workspace's rules. At
the dispatch gate allow rules are `auto` and deny rules `never`, beside
the workspace's (`with_run_rules`): deny first, so a workspace `ask` or
`never` still wins over an allow, and a Class C call is demoted to
`class_c_default` whatever the rule. The classifier has already run by
then, and the read guards of the read-only shell list read the same
merge. A delegate or workflow child's dispatcher reads its parent turn's permissions.
With `deny_and_continue` the session answers an approval (a tool call, an
external import, Grok's ACP request) before any `approval_request` is
logged: an `approval_denied` tool result saying the run answers every
approval with no, the turn goes on, and the run exits 3. A refused
external import (its result names the file) stays out of that turn only,
so the next turn asks about it again; an import a person denies stays
out, unasked, for the rest of the session (TD-505). The `user_turn`
echoes `run_permissions`; when it does not (a daemon older than the CLI),
the run sends `stop_turn` and exits 1 with `run_permissions_unsupported`.

**`tst attach` (TD-3102)** is the same door in follow mode. Same port file and
`hello`. It sends `attach{session_id, from_seq}` (default 1), prints assistant
text the way `tst run` does, and prints one-line text for `turn_complete` and
errors — not JSON dumps. On `approval_request` (TD-3103) a TTY prints a card
(tool, summary, class) and reads `y` / `n` / `always`; a non-TTY prints copy
to use the window and does not send `approve`. Class C never accepts `always`.
Ctrl+C sends `detach`, not `cancel`. An unknown id is the daemon's existing
`session_not_found` error.

**Browser attach (TD-3701).** The same Svelte `ProtocolClient` — not a second
app — works outside Tauri. A phone or laptop browser does not read `port.json`.
It connects to `ws://<tailscale-ip>:<port>` (the extra listener from TD-3601)
and presents `{user_data_dir}/remote-token` (TD-3602) in
`hello.token`. The UI takes that pair from a connect form, or from
`?ws=&token=` / `#ws=&token=` (hash preferred; the token is stripped from the
address bar after read). Loopback in a browser still uses the port-file token.
There is no account and no hosted relay. The daemon still does not bind
`0.0.0.0` / `::`; the form refuses those as connect targets too.

The window is still only a viewer. Read transcript, send, and approve are the
same client messages they are on the desktop. Settings shows the address and
port (TD-5005); the token is the contents of `remote-token`. Both stay the same
across restarts: the port is remembered beside the remote-attach switch and the
token file is kept at shutdown. Settings "New token" replaces it and drops every
remote client that used it; turning remote attach off deletes it.

**Pairing (TD-5014).** The token file is now the older way. The usual way is to pair: the
computer shows a code and a QR (Settings, or `tst pair`), and the phone scans the QR, opens
the link, or types the address and code. The code is 8 characters, lasts 10 minutes, works
once, and stops working after 5 wrong tries; it lives only in the daemon's memory. Redeeming
it gives that phone its own key, on the same port as everything else. The daemon keeps only a
sha256 of each key, in `{user_data_dir}/remote-devices.yaml`, so each device can be listed and
removed on its own (`tst devices`). Removing one closes only its connections. Turning remote
attach off stops the listener but keeps the paired devices, so they connect again when it is
turned back on. Pairing and removing are refused from a remote connection: only the computer
itself can add or remove a device, except that a phone may remove its own entry ("Forget this
computer"). A paired device connecting or dropping makes the daemon push a fresh `setup_state`
to the computer's own windows, so the device list is live.

**Android shell (TD-5001).** A sideload APK is that same UI in a WebView, not a second protocol and not a Play Store service. The page is served to the WebView from `127.0.0.1` inside the phone — an https page would refuse the daemon's cleartext `ws://` as mixed content — and the WebView refuses every other origin. The android UI build's attach parser accepts only a Tailscale address (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`, or `*.ts.net`). Desktop CSP stays `ws://127.0.0.1`. The APK is debug-signed for sideload. There is still no account and no relay. The shell keeps the attach target (address + token) sealed with an Android Keystore AES-GCM key and hands it to the page through a `TstDeskNative` bridge, so the phone reconnects on launch (TD-5005). A refused saved token is cleared and the form comes back with the address filled in. Settings on the phone has "Forget this computer". A plain browser tab still keeps the token in `sessionStorage` only.

**Alerts on the phone (TD-5599).** With "Alerts from this computer" on, the Android app holds a second WebSocket to the
daemon, from a process of its own and without the page. Its `hello` names the feature `alerts`; without `alerts: true`
in the `hello_ack` the app hangs up. On it the daemon sends `alerts`, `alert` and `alert_over`, and the app sends
`alert_seen`, `approve` and `deny`. The first `hello` after switching on also names `alerts_begin`: endings from before
then are not news. A press is sent only after the line has answered a ping, and a line that is given up is closed with
`SO_LINGER` 0, so a press never arrives later than the phone said. An `error` with `no_pending_approval` or
`session_not_found` ends a press that came too late. No push service is involved.
[android/README.md](../android/README.md) has the person's side.

On a viewport narrower than 640px the same `AppShell` hides the session rail
and the inspector so the phone is chat + approval. Either pane can be shown
again; they are not a separate product. On a wide viewport both sidebars are
pixel-width and user-draggable: the session rail from its right edge, the
inspector from the chat|activity divider. Each persists in `localStorage` and
is clamped only so the other columns keep a usable minimum.

---

## 2. Why the session owns the loop

This is prime directive §2.5: **the daemon owns sessions; the window is only a viewer. No code
path may make the WebSocket connection the owner of a running loop.**

It is easy to state and easy to violate by accident, because the obvious implementation of
"stream events to a client" is to run the loop inside the connection handler. So it is worth
being precise about where the ownership actually lives.

### The ownership chain

`SessionRunner` (`core/tstd/session.py`) holds the loop as a bare `asyncio.Task`, created by the
daemon at session start and parented by nothing else:

<!-- verify: docstring tstd.session:SessionRunner -->
```
The runner is created by the daemon and runs independently of any
client connection. The connection is only a viewer — closing it
does not affect the session (prime directive §2.5).
```

Three things follow from that, and each is load-bearing:

**The event log is the seam, not the socket.** A session's `SessionEventLog` is append-only and
stamps every event with a monotonic per-session `seq`. Clients subscribe to it; they do not feed
it. An attached client is a subscriber that replays from a `seq` and then follows. Detaching
unsubscribes. Nothing about that touches the loop.

A piece of the model's answer is one event, on the disk too. Two things join pieces (TD-5578). A
replay to a client that asked for `replay_events` joins them on the wire only
(`core/tstd/replay_frames.py`); the log keeps them. While more than ten answers come at once, the
pieces of one answer that follow each other closely go into the log as one event
(`core/tstd/piece_join.py`): within 3 ms for each answer that comes, at most a tenth of a second. An
event that comes meanwhile takes the waiting pieces in ahead of it.

**Approvals are parked on the session, not the connection.** `Session._pending_approvals` holds
an `asyncio.Future` per parked tool call. The comment in the code says why: *"owned by the
session — NOT by any websocket — so a client disconnect leaves them parked and resumable."* Close
the window mid-approval, reopen it, and the card is still there because the future never went
anywhere. An `ask_user` question (TD-5121) parks the same way, in `Session.pending_questions`:
the session waits in `awaiting_approval` until any client answers it, and Stop or cancel ends
the wait. Skip-all releases approvals but never answers a question.

**Disconnect cleanup is scoped to the stream.** When a connection drops,
`Daemon._on_connection_closed` calls `_cleanup_attach`, which removes the connection from
`_attached_clients` and cancels *that connection's streaming task*. It does not reach the runner.
The only things that stop a loop are `Session.cancel` (user asked) and daemon shutdown.
`stop_turn` ends the current turn, or a running after-write review (TD-5151), and leaves the loop
waiting for the next message.

**Each message tells the model when it was sent (TD-5534).** After the person's words comes one
line, such as `[Message sent Thursday, 2026-12-24 09:15, America/Chicago (UTC-06:00)]`. The zone
is the `timezone` the window sent, else the daemon's own computer's; where neither names one, the
line has the local time and the offset only. The line is part of the message and never of the
system prompt, and it is written once: the opening text keeps its bytes from one day to the next
and an earlier turn is never rewritten, so a provider's prompt cache still matches. A scheduled
run's message is dated in the job's zone, and each continue step of an autonomous run is dated
too. `user_turn`, the saved chat's rows and search have the person's words without it.

**The system message says how long one reply may be (TD-5557).** `reply_room_words` in
`output_cap.py` has the words, and the loop puts them behind the part of the system message that
chats in one workspace share, ahead of the chat's scratch folder. They name the
`max_output_tokens` of the model that is asked and nothing that changes from call to call, so the
message keeps its bytes. A turn that moves to a backup sends it the same message with the backup's
number. Only the loop adds them, and only for an agent that has `fs_write`: a delegated worker, the
after-write review and the Grok engine never get them.

**A message sent mid-turn steers that turn, on the daemon (TD-5112).** A `user_message` with
`steer: true` (the window's Send now while a turn runs) that arrives while a native-engine turn
runs is marked with that turn's id when it is queued. After the turn's next tool batch, just
before the next model call (after any cap or progress-guard pause), the loop takes every message
marked for that turn off the queue and appends each as a user message, so the model reads it
before its next step and the turn carries on, and fits the prompt again with it in. Its
`user_turn` carries a `steer` point, and the audit database keeps one `steers` row per message.
A turn that ends without another batch leaves the message to start the next turn, as before, and
so does Stop: a stopped turn makes no further model call. Any other message waiting then keeps a
turn of its own, as does one sent without `steer`, unless the turn gets stuck: then every message
that waits goes in instead of the pause, in the order they came. A steered message starts no turn for context
fitting either: compaction cuts only where a turn started, and in-turn elision reaches the
turn's results from before the steer. The Grok engine runs its own tools, so there a message
waits for the turn to end. Which connection sent it does not matter, so a phone steers the same
way.

**Compaction summaries come from the worker, written ahead (TD-5128).** The agent loop gives its
session a `CompactionSummarizer` (`core/tstd/compaction_model.py`) bound to the worker client and
the cost tracker. A compaction, by budget or on request, asks it for a structured summary of the
turns it folds (goal, decisions, files touched, open items), at `low` effort when the worker takes
one (TD-5513), and falls back to the extractive summary on any failure; the pure folding stays in
`compaction.py`, the summary text in `compaction_text.py`. Once a request passes
`compaction.background_percent` of the budget, the summarizer starts the next fold's summary as a
background task while the turn runs, keyed by the
turns it covers (tool result text aside, since clearing stale results rewrites it). The fold
that matches takes it without a new call; the task is cancelled when the loop ends. Where the loop
waits for the next message it calls `turn_over`, which stops what is still being written and the
next turn cannot fold. When the tier that answers is the worker's own model on one server of the
person's own, `prefetch` starts nothing and stops what is still being written, so `turn_over`
writes what the next turn can fold (TD-5512). The files
the folded turns read or changed are then read again within a budget
(`compaction_files.py`), through the session's path guard and read rules, and go under the
summary. `/compact` folds from a copy and drops its result if a turn started meanwhile.

**A long turn folds its own older steps (TD-5460).** Compaction cuts only where a turn started,
so a request that runs for hours as one turn re-sent every step it took on every call, until
the in-turn trim started at the compaction budget. `_fit_prompt` now runs
`turn_fold.fold_long_turn` after compaction and before that trim. Once the request's estimate
(the same calibrated estimate the gauge shows; the calibration learns from text-only calls)
passes the fold point, `compaction.fold_at_tokens` or half the compaction budget when that is
lower, the turn's older steps become one system note, headed
`[Earlier steps of this turn folded]`, right after the turn's own messages. The note carries the
goal and, where no request ends with it or a review is on, the task list
(`task_list.fold_summary`, TD-5589), the approved plan when this turn carries it out, what the model wrote along the way (each
reply cut to 400 characters, the newest 4,000 kept) and the files the folded steps read or
changed, by path. The latest steps stay word for word: up to 12, at least 2, within half the
fold point; a step runs from one assistant message to the next, so a call keeps its results.
The person's own mid-turn messages never fold: they move up, in order, between the request and
the note, because history and fork number the person's messages. A done-check's feedback folds.
A fold needs four older steps worth a quarter of the fold point, so it is never repeated for a
small gain. Once the in-turn trim had to cut in a turn, these measures are taken from the room the
steps really have (`turn_fold.steps_room`: the budget less everything around them, the pinned todo
list included) when that is less than the fold point, so on a small, nearly full window a fold
leaves room for the next result. The trim cuts the results the model has read first. Those of the
latest step, which it has not, are cut only if that is not enough, and then keep 4,500 characters
while the request stays within 90% of the window less the reply (TD-5576). On the call that first reaches 90% of the fold point the newest tool result gets a
note telling the model a fold is coming, so it can put what it needs into its task list first.
A later fold of the same turn replaces the note, keeping what the first one held. On the wire the
note joins the first system message (`wire_messages`, TD-5142), so the host reads the prompt once
more in full per fold, and every later call is shorter. The note is not a compaction summary:
it stands for no user turn, history does not show it, and `branch_task_list` keeps the current
list past it as it does past a summary. A call may hold only changes (TD-5589), so `follow_branch`
takes a branch's list from the newest `task_list` event of that branch; where the log has none,
`branch_task_list` plays the calls one after the other. Each fold is a `context_compacted` event with the
trigger `fold`.

**A tool's large picture is made smaller before it is sent (TD-5595).** A picture of 200 kB and more in a
tool's result joins the chat as a JPEG of the same width and height, if that is smaller
(`tools/pictures.py`), and stays as it is from then on. So thirty screenshots fit, and none has to be changed
later. One that is partly see-through, moves or cannot be read stays as it came. So does what the user attaches.

**Older images are made smaller in one step (TD-5556).** After a host refused a request as too big,
`_fit_prompt` keeps the images of every later request within the bytes that refusal taught
(`size_recovery.py`). A request over them has every older image made smaller at once
(`image_fit.fit_images`), not one after the other until it fits: a changed image makes the host read
the chat again from there on, and a request that just fits is over again with the next screenshot.
Older is all but the newest two and those the model has not answered yet: several can be read in one
step or attached to one message, and they are made smaller only when the others do not make enough room.
The room one step makes holds many new images, and until it is used up nothing sent before changes.
A later refusal takes a quarter off those bytes, not off the little a request carries after such a
step, so there is still room for new images. The work runs in a thread; Stop ends it between two images
with the messages as they were.

### The session state machine

Derived from `Session.VALID_TRANSITIONS`. States with no outgoing transitions are terminal —
`TERMINAL_STATES` is computed from this table rather than written out twice, so the two can never
drift.

<!-- verify: states -->

| State | Can move to |
|---|---|
| `idle` | `running` |
| `running` | `awaiting_approval`, `cancelled`, `complete`, `failed`, `paused` |
| `awaiting_approval` | `cancelled`, `failed`, `running` |
| `paused` | `cancelled`, `failed`, `running` |
| `complete` | *(terminal)* |
| `failed` | *(terminal)* |
| `cancelled` | *(terminal)* |
| `interrupted` | *(terminal)* |

`interrupted` is a tombstone for a session whose **model conversation was not
saved** and cannot be made again. The registry still knows the id and workspace.
Events that reached disk can be replayed so the window shows what we actually have.
The loop does not start, and a new message is refused — continuing without the
conversation would be inventing context.

When `conversation.json` is damaged or gone and the log has messages of the person,
the daemon makes the conversation again from them, the replies and `earlier.json`
(the messages of the part of the log that was let go), keeps the damaged file beside
it, and says so in the chat with `chat_recovered` (TD-5574). What the tools gave back
is not in it. A file that is there and cannot be read just now (too many open files, a
disk error) is left as it is (TD-5605): without `conversation.json` the chat is a
tombstone for this run, and without its log it isn't opened, and the next use reads it
again. A session that has both `events.jsonl` and
`conversation.json` is revived as `running` instead. When its last
`user_turn` has no `turn_complete`, a restart, an update or a crash cut the
turn, and it goes on (TD-5587).

`sessions/<id>/turn.json` says where the open turn stands (`turn_place.py`):
its `turn_id`, the `place` of the todo loop and of the steps, the cards that
are open (`asks`), what it has used, and the step it is at. It is written
before each model call, before a reply's calls run, and before each call that
must not run twice; each result is in the log and in `conversation.json` before
the next such call begins. At start the daemon revives a chat with such a turn by
itself and does the cut step from there:

- An answer of the model that was not saved is withdrawn from the chat
  (`assistant_retract`, reason `restart`) and asked for again.
- A call that has a result keeps it. One that was running is not run again: its
  result says that it may have partly run (`cut_by_restart`), and the calls behind
  it say that they never ran (`not_begun`), so that the agent looks first. Calls
  that change and send nothing run again (`runs_again` in `tools/registry.py`).
- An approval card, a question or a plan is asked again under its old id. The chat shows it
  before that, from the log: an answer that comes in between is kept until the turn asks.
- The log gets `turn_resumed`, which the chat shows as one line with Stop.

`cuts` counts the crashes at one step. After the second one the turn is paused, with
the alert that a pause has, and goes on when the person resumes it. A stop of TST Desk
itself is no crash, and neither is one while the turn only waited. `held`, `wait_for`
and `waiting` belong to a turn that waits.

What stands behind such a turn is kept beside it (TD-5587). `queued.json` has the messages
that waited, and `queued-<id>.json` the pictures of one: they follow when the turn is over,
unless it was stopped, is paused or had its second crash. When no turn was cut, those that
waited between two begin at the start, under the same conditions
(`queued_messages.waited_between_turns`). `run.json` is an unattended run: its
charter, how long it worked, its turns and its drift checks (`autonomy/kept.py`). The checks before
a run are made again at its return. A scheduled run stands in its job as `running`: the
chat, the slot and when it began (`scheduler/slot.py`); how long it worked is in
`turn.json`. At start the scheduler joins that chat's turn, before it looks what is due,
and writes the one receipt.
A run that waited for an approval is parked again with its card. An older version drops
`running`: the job is due again then, as before.

The file goes when the turn has ended, and first of all when the person stops the
turn. The cut turn is sealed instead when there is no such file (an older version, a
Grok chat), when it cannot be read or does not fit the conversation, when the folder
is gone, for a scheduled or an unattended run that is over, and for `tst run`: each unanswered tool
call gets a "Not finished" tool reply, and the log gets a failed `turn_complete` with
`error_code: interrupted_by_restart` (TD-5018). An older version seals such a turn and
leaves the file, which is void then: its turn has ended.

`sessions/<id>/asks.json` keeps what a chat with "Ask me once, at the end" holds for the
person (`held_asks.py`, TD-5593). It is a file of its own because it outlives the turn and
is there for a scheduled run too. Each entry has the call's fingerprint, its tool with all
of its arguments, and what the list shows of it. The fingerprint holds where the call lands,
too: the site or window in front, the folder, the MCP server (`asked_about.py`); beside it
stand the hashes of the files a write is for. When they differ as the call runs, it ends with
`file_changed` or `page_changed` and nothing of it was done. After an answer it holds which fingerprints
are allowed and refused, and the id of the message that brings the answer: a yes is taken
out before its call runs, and what is left of the answer goes when the turn that read that
message ends. The list in the event log (`asks_waiting`) is only for showing. When the file is
missing or cannot be read nothing waits and nothing is allowed, and the agent asks again.

A turn that was waiting for its model server (`server_wait.py`) waits on.
`sessions.json` keeps the wait in the chat's row (`server_wait`: the
failure's code, the tries, since when, the next try, and the `place`). If
it waited for a helper, the helper is gone: the agent reads that in the
call's result and is asked at once.

Between turns the row keeps the finished steps that fell short (`goal_steps`), so
the next message knows after a restart which steps were put back or left as done.
What a sealed turn did after the row was written is not known and counts as a change.

Note that `running` spans the session's whole life, not one turn. "Is a turn in flight" is a
separate question answered by `Session.turn_in_flight`, counted off `turn_complete` events —
which is why `delete_session` and `move_session` can refuse mid-turn while `session_state` still
reads `running`. "Is something at work" is `Session.at_work`: also an unattended run between two
of its turns, while it checks its goal and before it begins the next one by itself (TD-5603). The
list's `busy`, `drain` and the wait before a shutdown go by it, so that no window quits or updates
in the middle of such a run.

### What this rules out

If you are adding a feature and find yourself writing any of these, stop:

- Holding conversation state on the connection object.
- Cancelling a session because its last viewer went away.
- Deriving session state in the UI from what it happened to observe while attached.
- Making a reply depend on which client sent the request. Any attached client can approve,
  deny, cancel, or resume; the session does not care which one.

### A worktree per session (TD-5126)

A session or scheduled job opened on a folder in a git repository works in its own git
worktree, so two sessions in one repository never edit the same files. `_start_session`
asks `worktree_session.open_worktree` for one before the loop starts: a new branch
`tst/wt/<id>` from the main checkout's `HEAD`, in `worktree.folder` (the data dir's
`worktrees/` by default). `Session.workspace_path` is then the worktree's copy of the folder,
so every tool, the wall, the checkpointer and the prompt assembler work there unchanged.
The session answers before the worktree's files are there (TD-5187): `git worktree add
--no-checkout` makes the folder and branch, the project's `.tst` folder is checked out at
once so the wall is built from the right config, and `start_setup` checks out the rest in
the background without overwriting a file already there. `session_start` hooks wait for the
files (`Session.worktree_files`), the first turn waits for them and any setup
(`Session.worktree_ready`), and close and delete wait rather than refuse. A failed checkout
moves the session back to its folder; restore finishes one a restart cut off.
`Session.project_path` and the store row's `workspace_path` stay the folder the user opened:
the rail groups by it, `new_session` anchors on it, and Schedule this chat names it.

A folder `HEAD` does not have (new, untracked or ignored) gets no worktree: its copy would be
empty. The workspace config comes along when git does not track it, with the trust decided on
those bytes; `.tst/worktree-include` copies ignored files; a trusted `worktree.setup` runs once
in the background and the first turn waits for it. `worktree_config` keeps an untracked
config's copy following the project's file: TST Desk's own saves (Always allow, Revoke, a
spend cap, import approvals) go to the project's file and refresh the copy, and a trust
decision covers the same bytes in the project folder and every stored worktree. `close_worktree` keeps, merges back or
removes the worktree, then moves the session back to its folder the way `move_session` does.
An unchanged worktree is removed on close, on delete, and when a scheduled run ends. A
delegate child asked for `worktree: true` gets its own from the parent's last commit; its
changes come back committed on its branch for the parent to merge.

What counts as changed (TD-5532): uncommitted files; commits, wherever they are
(`worktree_commits`: what the copy has checked out against its starting commit, its own
branch, and the places its `HEAD` left, on a branch the agent made or on none); and results
git ignores (`worktree_results`). Ignored files are left out only when they are known to be no
result: TST Desk's own `.tst` files, what was there before the first turn and is unchanged
(recorded in the worktree's git directory as `tst-desk-given.json`), what the main checkout has
byte for byte, and what a package manager or tool installs or caches in a folder that is its
own by name (`node_modules`, `__pycache__`) or by a marker file (`pyvenv.cfg`). Anything else is
named, `dist` and `build` included. Files in a repository inside the copy (a submodule) are
judged the same way, since git reports no edit there. `worktree_close.merge_back` merges the commit that is
checked out, copies the ignored results into the main checkout without writing over a file
there, and keeps the folder when something could go nowhere. A helper's folder with the only
copy of a file stays, and its note says so.

`delegate` with `agent: <name>` runs a named worker (TD-5133) from `.tst/agents/*.md` or
`~/.tstdesk/agents/*.md` (`context/workers.py`; user-global wins on a name). It is the same
one-level child with the definition's tool allow list (a subset of one built-in kind's tools),
its tier (from its `preset` when it names one; only user-global files may change tier or preset), its prompt after the worker tier's stack, and its `ask`/`never` rules on the
child dispatcher's `worker_rules`, merged after the workspace and run rules
(`with_worker_rules`), so it can only tighten. The loop reads the trees at each turn start:
`delegate`'s definition lists the workers and their descriptions with an `agent` enum, and
`@name` in the user's message appends a note naming the worker. No wire message changes.

`workflow` (TD-5195) runs several of these children at once, while the session's Ultracode
switch is on (`set_ultracode`, `TierRouter.ultracode`). It is registered wherever `delegate`
is, at depth 0 only, so flipping the switch never changes the tool list or the system
message; its handler refuses while the switch is off. Each task is one delegate child
(`kind` worker or research, optional `agent`), at most `workflow.max_parallel` at a time and
`workflow.max_tasks` a call. With two or more tasks every writer runs with `worktree: true`,
opened and settled under one lock per repository. With `check` on (the default) each task
that finishes is handed to a research child on the validator tier, which checks the claims
against the files and the writer's branch and answers `confirmed`, `doubtful` or `wrong`; no verdict, or a check that did not finish,
is `not checked` (TD-5520).
Results come back in task order. Children share the parent's iteration count, Stop reaches
each one, their tool-call ids carry their run's `worker_id` (TD-5423) so their approvals
never collide, and every child (a plain `delegate`'s too) sends the session's effort when the
worker tier takes `reasoning_effort`. While the switch is on, the loop adds a short note to
each depth-0 turn's user message, never to the system message.

A child's tool calls are relayed onto the parent's event log (TD-5423,
`core/tstd/tools/delegate_relay.py`): each call's `tool_call` before it runs, classified as the
parent loop classifies its own (the dispatcher's gate decides again when it runs), its
`tool_result` the moment that call ends (`dispatch_many`'s `on_result`, not at the batch's end),
and each ledger `decision_logged` its calls made, all with `worker_id` and `parent_call_id`. A
call whose run ends first gets a result too: status `error`, `error_code` `cancelled` when the
run was cancelled or stopped (`delegate_stop`, a turn's end stopping a background worker, a
session cancel) while the call ran, with an output that starts "Not finished" and says it may
have partly run; `approval_stopped` when it was stopped while the call's approval card was still
open or still being opened (its event, the session's `awaiting_approval` or the worker's
"asking" being logged), with an output that starts "Not run", the card recorded `stopped` once
and the session no longer parked on it; or `worker_failed` when a crash escaped dispatch. So every relayed call has exactly one result and one
row. Each relayed event reaches every subscriber of the parent's log (persistence, then the audit
writer) or none: its add is shielded from the worker's cancel, which takes effect once it is
delivered, and the relay counts a call as owed or answered only then. The call's id is `<worker_id>/<the child model's own id>`: unique to the run, so two live
runs under one parent id (`call_0` again in a later reply) never share a card, a result pairing
or an approval link. The parent's log is the audit record, so the writer subscribed to it records
them in `tool_calls` and `decisions`, and its model calls in `model_calls`, with the two ids
(schema v11), except a classifier or judgment call made while classifying a child's call, which
the parent loop's classifier records as the session's own; an approval the call waited on is
written with the worker's own row.

Which call started a run is said once, exactly, never guessed from ids or times (call ids
repeat: `call_0` in successive replies). When a `delegate` or `workflow` call starts a run
(foreground, background, a workflow task or its checker) the daemon logs `worker_run_started`
on the parent's log, with the run's `worker_id` and the call's id, while that call is being
dispatched: the run is named first (`delegate_relay.announce_run`), so every event and row of it
comes after. A background worker is named and announced at spawn, inside its `delegate` call,
though it may wait for a slot after the call returned; its task waits for the announcement.
The audit writer adds the run to the `delegate` or `workflow` call waiting under that id and
writes it on that call's own `tool_calls` row (`spawned_runs`, the run ids separated by spaces,
schema v11); none waiting, or two sharing the id, and no row names it. The window draws a
run's rows under that call, shut by default with a count, in Activity (the `tool_call` waiting
under that id when `worker_run_started` came, fixed for the whole run; none waiting, or two
sharing the id, and the run stands alone, as in the audit) and in the Audit view (the
row whose `spawned_runs` names it, in the same session and file). A run whose start or whose
call's row is not there (a window opened after it, a row filtered out or on a later page) is
drawn on its own, never under another call. A worker's own `delegate` call, if one ever starts a
run, nests the same way a level deeper.

---

## 3. The wire protocol

One WebSocket, JSON frames, snake_case field names in both Python and TypeScript. Client→daemon
frames are `ClientMessage` subclasses; daemon→client frames are `DaemonEvent` subclasses. Both
sides discriminate on a `type` field, and `core/tstd/protocol.py` declares them as pydantic
discriminated unions (`ClientMessageT`, `DaemonEventT`) so parsing is total and typed.

### The handshake

1. Client connects to `ws://127.0.0.1:<port>` from the port file, or to the extra Tailscale
   listener when `remote.bind` is on.
2. Client sends `hello` with the token and its `PROTOCOL_VERSION`, within the handshake timeout.
   Missing the window is `handshake_timeout`.
3. Daemon validates the version first, then the token. Loopback hellos present the port-file
   token, or a paired device's own key (TD-5441). A device key is looked up first and makes
   the connection that device on either listener: remote to the policy, with that device's
   kind, never the window. A non-loopback hello (the extra listener, or a non-loopback peer)
   must present a paired device's key or the token in `{user_data_dir}/remote-token` — the
   port-file token is not enough, and the legacy token is not taken on loopback. The
   protocol field is still `hello.token`. An out-of-range version fails with
   `version_unsupported` and a message naming the versions on both sides; a bad token fails with
   `auth_failed` and does not open a session. Either way the daemon sends a typed `error` frame
   and closes with 1008.
4. Daemon replies `hello_ack` and the connection is live. From here the daemon also sends `ping`
   on a timer, to handshaken clients only.

`hello_ack` is a bare JSON object built by `build_hello_ack`, not a `DaemonEvent` — it precedes
the event stream rather than joining it. After the token checks out it also carries
`machine_id` (`mid_` + 16 hex, minted once into `{user_data_dir}/machine-id`; an identity, not
a secret) and `desktop_name`, so a hub can tell "the same computer at a new address" and "this
is me" (TD-5015). `hello.features` is what the client opts into: `"machines"` asks to be a
viewer, `"bridge"` says this is another computer's hub, and `"history"` asks attach for
`conversation_history` (TD-5201: the window asks, `tst attach` does not; a hub's lanes ask and the
hub passes it on only to a viewer that asked), and `"replay_done"` asks attach to mark the end of
its replay with `replay_done` (TD-5411, the window), and `"replay_events"` asks for that replay in `replay_events`, many events
to a frame (TD-5578, the window), and `"alerts"` makes a paired phone's connection one for its
alerts alone (TD-5599, below). Unknown names are ignored. `message_ids: true`
in the ack says this daemon confirms a `user_message` by its id and drops a copy (TD-5508),
`retry_turn: true` that it can run a failed turn again (TD-5530), and `alerts: true` that it sends
phones their alerts; it is false on a connection that asked for alerts and is no paired phone.

A phone that is not paired yet sends `pair` instead of `hello` as its first frame (TD-5014).
The daemon checks the one-time code, mints that device a key, answers with a bare `pair_ok`
(built by `build_pair_ok`, out of band like `hello_ack`) and closes with 1000. The phone then
reconnects and sends `hello` with that key in `hello.token`. On a remote connection the daemon
accepts the key of any paired device or the older `remote-token`. A phone pairing again sends
its current key as `replaces`, and the entry it verifies is removed once the new key is minted.
When `remote-devices.yaml` cannot be read, a device-key hello gets `devices_unavailable`, which
the phone treats as "retry", not as a refusal; only `auth_failed` means the key is gone.

### A phone's alerts

A paired phone keeps one more connection, for its alerts alone (TD-5599). It says `hello` with the
feature `alerts` and its own key, and gets `hello_ack`, an `alert_over` for each alert it had been
sent that is over and that it may not have read yet, and one `alerts` with everything that is open.
From then on it gets an `alert` for each new one and an `alert_over` when one is over, and nothing
else: no broadcast, no chat, no `ping`. The library's own ping comes every 240 seconds, and the
phone has as long to answer. The connection does not count as "Connected" in Settings, and the
engine does not take it for a person who is there.

`tstd/alerts.py` turns an event into an alert: `kind` (`needs_you`, `failed`, `ended`,
`first_version`), a title, one sentence, and whether Approve and Deny may stand on it. Approve may
only where the text shows all that the call does, by the rule of the window's own notices
(`os-notify.ts`; both are held to `core/tests/fixtures/alert_buttons.json`), and a class C call has
no buttons. `tstd/phone_alerts.py` keeps the alerts, in memory only:

- An approval, a question or a plan stays until it is over, however that came about: answered on
  any device, stopped, timed out, or its chat closed. `alert_over` says how. A phone answers with
  plain `approve` and `deny` on the same connection; the audit log names it as any other phone.
- So does a pause, and a wait for the model server, while the chat is in it. These three carry `open`
  and are in every `alerts`, seen or not: one the phone shows and the list does not name is over,
  also when a restart of the engine is why.
- Of each chat the newest ending stays until the phone has named it in `alert_seen`, because a dead
  line reports no error. One that needs the person ("Needs you", "Unattended run stopped") is over
  with the chat's next turn. An ending from before a restart of the engine is only in the chat.
- An `alert_over` is told again each time the phone connects, until it was sent on a line that still
  stood 20 minutes later.
- A phone's first alert connection gets what is open, not the endings from before it. That it has
  had one stands as `alerts: true` at the device in `remote-devices.yaml`. A phone whose alerts were
  switched off for a while asks for the same with the feature `alerts_begin` beside `alerts`, until
  it has its first list.
- `chat_name` is what the chats' list calls the chat, for the small line beside the app's name.

The same questions go to Telegram when it is set up (`tstd/telegram_alerts.py`), for people without
the phone app. `phone_alerts.py` tells it when one is asked and when it is over, and the rule for the
buttons is the one above.

- A button carries its verb, this data folder's own mark and the alert's id. The id is made from the
  chat, the call and the text, so a press belongs to exactly the call that was shown.
- Presses are fetched (`getUpdates`, held for 30 seconds each time) from the first message with
  buttons until the last one has lost them, and once more after that. Nothing listens otherwise.
- A press counts when it can't have waited more than 10 seconds for somebody to listen. Telegram
  doesn't say when a button was pressed, so after a restart, a lost connection or the computer's
  sleep the first look is only to sort out what had been lying there. Such a press is told as late,
  and pressing again counts.
- Which messages still have buttons is kept in `telegram-alerts.json`. After a restart a question
  that is still open keeps its message, and one that isn't loses its buttons.
- With two engines on one bot Telegram ends one of the two requests (409). Each asks again after a
  few seconds. A press for the other engine is left unconfirmed for up to 15 seconds, so that it
  gets there.
- Without a private chat, with a webhook on the bot, or with remote attach pinned off by policy, the
  alert is the channel's plain text.

### Sequence numbers and replay

Every `DaemonEvent` carries a `seq`. Session-scoped events take theirs from the session's event
log, which stamps them on insertion and is the only writer. Connection-scoped events — replies
about the daemon or the machine rather than about one session — fix `seq` at 1, because they
belong to no session's log and must never advance a client's bookkeeping.

Session-scoped events also carry `ts` (TD-5457): when the session's log took them, in Unix
seconds, stamped with the `seq` and kept on disk and in every replay. A window shows a message's
time from it, so a reopened chat says when each message happened, not when it was opened. Events
logged before `ts` existed, and connection-scoped events, have none; the window then shows no
time for that row rather than the moment it drew it.

`attach` replays from a given `seq` and then follows live, which is what makes reopening a window
lossless. If that `seq` is below the on-disk window (`session.log_max_events`), attach sends
`log_trimmed` and replays from the earliest kept seq. Every streamed chunk is an event, so an older
chat's window can hold none of its questions: after `log_trimmed`, attach also sends
`conversation_history` to a client whose hello asked for `"history"`: the messages of the session's
saved conversation that come before the window (TD-5201, `chat_history.py`,
`chat_history_rows.py`). The two line up by a tool-call id that names one message, and by user-turn
number from the session's start and the turn's words; when they cannot, the frame carries no
messages and no number, and the window numbers no turn. The frame holds the newest 400 messages of
the conversation and 1.5 million characters, 20,000 of each. `load_history` asks for what that
leaves out (TD-5597, `older_history.py`): the messages before it, as many as a frame holds, or one
message whole. Its key names a place by the turn's number and by what the message says, so that it
still means the same after the chat went on and a summary took the turn. The window also drops what still arrives for a session it detached from,
and, for one it attached again, what arrives before the new replay begins (its `log_trimmed` or its
first event), rather than resuming from those frames or reconnecting over them (TD-5201). `ping` is
the odd one out: it is a daemon→client frame with no `seq` at all, deliberately not a
`DaemonEvent`, because a liveness frame that advanced the sequence would corrupt replay.

### Unknown types

`parse_client_message` and `parse_daemon_event` check the incoming `type` against
`_KNOWN_CLIENT_TYPES` / `_KNOWN_EVENT_TYPES` before validating, so an unrecognised name gets
`unknown_message` with an actionable string rather than a pydantic dump. These frozensets are
hand-maintained alongside the unions, so a test derives both sets from the unions themselves and
fails on drift in either direction — a union member with no frozenset entry is rejected by the
parser meant to accept it, and a frozenset entry with no union member admits a type nothing can
validate.

### Other computers: the hub (TD-5015)

The local daemon is a one-hop **hub**. The window keeps its one loopback socket; the daemon
dials the computers it paired with and folds their sessions into the same list. Nothing else
changes shape: the CSP, the Rust shell and the Kotlin code are the same, and an old client sees
exactly what it saw before.

**Peer kinds** (`core/tstd/peer_policy.py`, pure):

| Kind | Who | What it gets |
|---|---|---|
| Viewer | `hello.features` has `"machines"`, and the connection is loopback or a phone-kind device key | Own rows plus every paired computer's rows; `machine_list`; may act on bridged ids (the hub forwards). |
| Machine peer | A device whose record says `kind: machine`, or any hello with `"bridge"` (the hub always sends it) | Deny by default: only `MACHINE_PEER_VERBS`, own sessions only, no broadcasts. A bridged id is `bridged_session`; any other verb is `not_allowed`. Never a viewer, so it never forwards. |
| Everyone else | The CLI, the legacy `remote-token`, an old client | Own rows only, no `machine_list`: unchanged. |

Every client verb is placed for a phone in `core/tstd/phone_verbs.py` (TD-5284): `PHONE_OPEN` is
what a phone may send with no setting, and a verb in none of the sets is refused from a phone
or the legacy token with `loopback_only`, so a new verb starts closed to phones until someone
places it (a test fails until then). Two lists stand against a phone. `LOOPBACK_VERBS` are the computer's own
and have no setting. `PHONE_OPT_IN` (TD-5279) maps a verb to a *phone permission*: the verb
is refused with `phone_permission_off` unless the person at the computer switched that
capability on with `set_phone_permission`, which is itself in `LOOPBACK_VERBS` so a phone
can never grant itself. The capabilities are `mcp_servers` (the four MCP server verbs and the two import verbs) and `approval_switches`
(`set_skip_all_approvals` with `enabled: true`; a message that only tightens needs none). A grant applies to paired phones only, never to the legacy `remote-token` and
never to a machine peer; it may carry an expiry; and it lives in
`{user_data_dir}/phone-permissions.yaml`, which no config file sets. `Hub.intercept` passes
the live grants to `peer_policy.check`, whose default is none.

Some acts no grant opens (owner decision #5, TD-5301). They are refused with `loopback_only`
from any phone or the legacy token, granted or not, and `Hub.intercept` asks before the
permission check so the answer is the same either way: releasing the computer-use stop;
`shutdown`; sending a saved key to a server it does not already go to (`set_credential`
changing or clearing an existing key's host, or `set_tier_credential` binding a key saved
without a host to a model on another server); and `set_email_notify` naming another SMTP
server without a typed password, since the saved one would go there. The first two are read
off the message (`phone_verbs.never_from_a_phone`); the rest are read against the live config
(`core/tstd/phone_never.py`). A phone can still save a new key with its own host, or move the
mail server by typing the password.

**Full trust (TD-5441).** The owner lifted decision #5, the phone permissions and the
computer-only rule for a device the person at the computer gives full trust ("full and
complete access", DECISIONS 2026-12-02). `Hub.intercept` asks `DeviceTrustStore.holds`
(`core/tstd/device_trust.py`) on every message, by the device id the connection authenticated
as; for a phone-kind device that holds it, `phone_never` is not asked and
`peer_policy.check(..., full_trust=True)` checks it as the window: no grant, no
`never_from_a_phone`, `LOOPBACK_VERBS` and the machine verbs open, a turn's own
`run_permissions` for its own sessions. The handlers follow: `_handle_pairing_verb` lets it
cancel a code and remove any device (with `remove_added`), `CheckPresets` asks this computer's
servers for it, and a folder's own text (`folder_trust_local`) is sent to it when it asked for
the card, so it may trust the folder. `GRANTING_VERBS` stay the computer's for every peer,
full trust included: `set_device_trust`, `set_phone_permission`, `add_machine` and
`start_pairing`. They are refused first in `check` (`loopback_only`, "This gives access…"),
and again in `set_device_trust`'s and `set_phone_permission`'s handlers, the hub's
`add_machine` and `start_pairing`'s handler. That stops only those messages: a full-trust
device can run anything on this computer (an MCP server, a hook, a shell command the agent
runs), and such a program can read `port.json` and do whatever the window can, giving access
included. So the four messages that give access are refused from every device, but a
full-trust device can do whatever the window can; it is for a device you would hand this
computer to. `DeviceTrustStore` stats the file on every check and reads it again when its size
or modification time changes, so a hand edit or a deletion applies to the next message. In a
newer version's read-only folder (UPGRADE-02) a grant is refused by the read-only gate (`data_read_only`) and a revoke
applies in memory until the next start, after a `device_trust_not_saved` warning. Doctor's
`device_full_trust` row names devices only for the window or a full-trust device; any other
remote peer gets no row, as its `setup_state` has no device list. Full trust means nothing for
the legacy token or a machine peer; every
other device is unchanged. The record is `{user_data_dir}/device-trust.yaml` (version 1,
0600): an entry per device id with `full_trust: true` and the `paired_at` of the device record
it was given to. It fails closed (a missing, unreadable, damaged or newer file, anything but
exactly `true`, an unknown device, a machine, a `paired_at` that does not match), and
`RemoteDeviceRegistry.remove` tells the store, so removing a device from anywhere removes its
entry. A grant and a revoke are logged with the device; so is each message full trust let
through that an ordinary phone would be refused (`full-trust device sent what a phone is
refused`, with the device id and verb). Doctor has a `device_full_trust` warning row while
any device holds it (named for the window and full-trust devices only).

`MACHINE_PEER_VERBS` is the session verbs a hub needs (list, attach, detach, send, stop, the
approval answers, verify, new and fork, branch, tier, plan, effort, Fast and Ultracode
(`set_effort`, `set_fast`, `set_ultracode`), preset, rename, star, archive,
delete, end, the instruction stack, the memory answers, `read_artifact_chunk` for a sent
file's bytes, `compact_context`, `preview_restore_files`, `restore_files` and
`extract_attachment`) plus the self
`remove_remote_device`.
Each was checked for a way to turn approvals off; the approval switches themselves
(`set_skip_all_approvals`, `set_grok_mode`, `approve_grok_plan`, `start_autonomy`) and every
key, credential, pairing, policy-rule, job, computer-use and machine-wide verb are not in it.
`FORWARDED_VERBS`, what a hub forwards for a bridged id, is the same list minus the self
removal; the protocol fixtures carry it as `forwarded_verbs`. A test walks
`_KNOWN_CLIENT_TYPES`, so a new verb starts refused for machine peers until it is classified.

**Ids.** A bridged session id is `<raw>:<mch>`, grammar
`^(?P<raw>[^:]+):(?P<mch>mch_[0-9a-f]{12})$` (`core/tstd/bridge_wire.py`). `mch` is this hub's
own handle for the computer (the `computers.yaml` id and the keychain account suffix), so
re-pairing the same `machine_id` at a new address keeps every bridged id. A uuid4 raw id never
matches. `seq` passes through untouched.

**Links and lanes** (`core/tstd/bridge.py`, `bridge_machine.py`, `bridge_link.py`,
`bridge_lane.py`):

- While at least one viewer is handshaken, each paired computer has a **control link**: one
  socket for presence, last seen and a cached `session_list`, refreshed on connect, on a viewer
  connecting, every 30 s, and 1 s after a row event on a lane. Links stop 60 s after the last
  viewer leaves. Backoff is 1, 2, 4 … capped at 30 s with jitter; 45 s of silence forces a
  reconnect; 60 s without a handshake is `unreachable`. `auth_failed` or a "device removed"
  close is `refused` and stops; `version_unsupported` is `outdated`; a locked keychain is
  `locked` and retries every 5 minutes or on `reconnect_machine`.
- A viewer's first verb for a bridged id opens a **lane**: that viewer's own 1:1 socket to that
  computer, so attach, replay and seq mean what the other computer says for one connection. It
  closes with its viewer, or after 5 idle minutes with nothing attached. After an upstream drop
  it re-attaches from the last forwarded seq + 1: no gap, no duplicate.
- Downstream frames are parsed with `parse_daemon_event`, every session-id field is rewritten
  (a schema-walk test covers every event model), and the frame goes through `scrub_wire_json`
  again.

**Invariants:**

- Nothing in the socket loop awaits the network. `list_sessions` answers from the cache,
  `add_machine` runs as a task, and `Bridge.forward` only enqueues: a verb waits up to 10 s
  (at most 64 frames) for its lane.
- Approvals are never queued: `approve`, `deny` and `always_allow` go on the open lane, else
  on the open control link, else get `machine_unreachable` at once.
- A lane never drops a frame that has a session id. Frames without one are dropped, except
  `session_list` (merged) and `error` (which gains `machine` and an "On <name>: " prefix).
- One hop. A machine peer is never a viewer, upstream rows that already use the bridged grammar
  are dropped, and any upstream `machine` field is replaced. A↔B pairs and self-pairing (every
  row shows twice, `same_computer: true`) cannot loop.
- Every `session_list` a viewer receives — the `list_sessions` reply and the five lifecycle
  replies — is merged at the chokepoint and includes unreachable computers' last-known rows, so
  a bound pane never loses its row. A merged list is pushed only when remote
  rows change or a chat of this computer gets or loses its `attention` mark (TD-5523).
- The daemon never dials. Only `bridge_link.py` and `machine_pairing.py` do, and only to
  hosts that pass the Tailscale rule (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`, `*.ts.net`),
  checked at pair time and before every dial.
- A remote peer's `setup_state` drops `remote_devices`, `remote_bind` and `remote_port`;
  `focus_window` is loopback only; the `job_list` push is viewers only.

### Client → daemon

Every message in `ClientMessageT`. "Session" says whether the message carries a `session_id`.
"Loopback only", "the computer itself" and "from a phone" below describe every remote peer but
a paired device the computer gave full trust (TD-5441), which is treated as the window for all
of them except `set_device_trust`, `set_phone_permission`, `add_machine` and `start_pairing`.

While the window has no connection to the daemon, only a chat's messages wait and are sent once
it is back (TD-5508). Any other action is not kept for later: the window says that it was not done
(`ui/src/lib/unsent.ts`, TD-5536), and what it shows stays as it was.

<!-- verify: client-messages -->

| Message | Session | Purpose |
|---|---|---|
| `hello` | — | Opening handshake: auth token plus protocol version. |
| `browser_logins_list` | — | List the browser's saved logins: site, address, username, never a password (TD-5472). Loopback only (`LOOPBACK_VERBS`, checked again by the daemon); a refusal is an `error` with `in_reply_to`. Acked with `browser_logins`. |
| `browser_logins_import` | — | Import a password manager's CSV export (Chrome, Apple Passwords, Firefox, Bitwarden, 1Password) at `path` on this computer: each login becomes its own keychain item, and `browser-logins.json` in the data dir indexes them without passwords (TD-5472). Rows without an address or password are skipped. Loopback only; refused in read-only mode. Acked with `browser_logins` carrying `imported`, `skipped` and `import_path`. |
| `browser_login_remove` | — | Forget one saved login (`site`, `username`): its keychain item and its index row (TD-5472). Loopback only. Acked with `browser_logins`. |
| `browser_import_file_delete` | — | Delete an export file a `browser_logins_import` read since the daemon started, since it holds passwords in plain text (TD-5472). Any other path is refused with `not_an_import`. Loopback only. Acked with `browser_import_file_deleted`. |
| `pair` | — | First frame from a phone redeeming a pairing code, instead of `hello`: code, device name, protocol version. Remote peers only (loopback gets `bad_request`). Optional `replaces`: the phone's current key, whose entry is retired. Success is a bare `pair_ok` with the device's own key, then close 1000; failure is `pair_failed` or `pair_locked`, then close 1008 (TD-5014). |
| `open_workspace` | — | Open a workspace directory as a new session. |
| `user_message` | yes | Queue a user turn for the session's loop. With `steer: true` (additive; the window's Send now mid-turn), sent while a native-engine turn runs, it joins that turn at its next tool-batch boundary instead (TD-5112). Sent into a turn the app paused because it was stuck (TST Desk crashed twice in the same step), it joins that turn with or without `steer`, and resumes it; one that waits already when such a pause is due goes in instead of it. The same holds with `steer` or without while the turn waits for its model server. What waited before goes in first, so messages are read in the order they came. A pause at a cap waits for `resume`. The message is written to the session's `queued.json` before the handler returns and leaves it once its `user_turn` is saved, so a restart before the turn starts loses nothing (TD-5155): the message follows the turn that was cut, when that goes on by itself (TD-5587), and comes back held otherwise. A message that cannot be written is refused with `message_not_saved` and not queued; a window from TD-5158 on puts its text back in the composer, and the daemon's text makes no such claim, since older windows and APKs do not (TD-5160). With `only_if_idle: true` (additive; `tst run` into an existing session sets it) a session that already owes a turn refuses it with `session_busy`, checked in the same step that queues it (TD-5160). With `wait_for_server: false` (additive; `tst run` sets it) the turn, its helpers included, waits for no model server that is down: it ends with the server's error once the normal tries are spent. Every refusal names `in_reply_to: user_message`, so the window can give back a Send now row still waiting for its turn (TD-5112). `message_id` (additive, a UUID the client makes, TD-5508) is answered with `user_message_accepted` once the message is saved, and becomes its `queued_id` and `turn_id`; the same id again is only confirmed, never queued twice, also after a restart (the session's `accepted_ids.txt`). A refusal names it too, and the id can then be sent again. `timezone` (additive, TD-5534) is the IANA zone of the device it was typed on: the model is told the day and time there, and a job it proposes without a zone is in it; omitted or unknown, the daemon's own computer decides. `run_permissions` (additive, `tst run`, TD-5118) are `{allow, deny, on_ask}` for the turn this message starts only; with `steer` the message is refused (`bad_request`), allow or deny rules for a Grok session are refused with `run_rules_unsupported`, and the field from a phone, another computer or for a bridged session is refused `loopback_only`. |
| `send_queued` | yes | Send a message a restart left held, named by its `queued_id` from `queued_messages` (TD-5155). It joins the loop's queue as if just sent, so a drain hold refuses it with `daemon_draining`; a session that can no longer run turns refuses it with `session_not_running`; an id that is no longer held is `queued_not_found`; while the session restores files or closes its worktree it is `session_busy` (TD-5161). A row that kept `tst run` deny rules never steers into a running turn: it waits for a turn of its own, so its denies hold (TD-5161). Each refusal names `in_reply_to`. |
| `remove_queued` | yes | Drop a message a restart left, unsent (TD-5155): a held one, or one that waits for its turn (TD-5587). An id that is neither, as its turn began, is `queued_not_found`. |
| `edit_rule` | yes | Word one of the rules under "You asked for" in the Plan pane anew (TD-5597): the rule `text` is `new_text` from here on. The answer is the `task_list` event with the rules as they are now. `rule_not_found` when the chat has no such rule any more. Allowed mid-turn: the next request to the model has it. Forwarded for bridged ids. |
| `remove_rule` | yes | Take one of the rules under "You asked for" off (TD-5597). Answered as `edit_rule`. The agent is told that it holds no longer, whatever an older message says. |
| `load_history` | yes | More of an old chat than `conversation_history` had room for (TD-5597): `part` is its `older`, or the `whole` of a message whose text is cut. Answered to this window with `history_part`, or `history_not_found` when the chat changed so that nobody can tell what the key meant. Reads that chat only. Forwarded for bridged ids. |
| `submit_line_comments` | yes | Send the Files pane's diff comments to the agent as one message (TD-5132). Each of `comments` (1 to 50) names a file by its absolute path, a range of lines in the file after its latest write (`start_line`..`end_line`, from 1, at most 200 lines), the person's `body`, its window-made `id`, the commented `lines` as the diff showed them, and optionally `base_seq`, the seq of the `tool_result` whose diff the comment was made on (echoed as sent). Every path must be inside the session's workspace, or the whole submission is refused with `line_comment_outside_workspace`. The daemon reads each file: where the commented lines still match, the model gets them with three lines of code either side from disk; where the file has changed or cannot be read, or a policy rule makes reading it ask, it gets only the reviewed lines, marked as such. Text over 200,000 characters is refused with `line_comments_too_large`. The message is queued like `user_message` (`session_not_running`, `message_not_saved`, `daemon_draining`, and `session_busy` while the session restores files or closes its worktree, TD-5161), every refusal names `in_reply_to`, and its `user_turn` carries the comments in `line_comments`. Not forwarded for another computer's session. |
| `approve` | yes | Approve a parked tool call. `via` (`card` or `os_notification`, optional) says where a window's answer came from, for the audit log's `approvals` row (TD-5421); believed only from this computer's window. |
| `alert_seen` | — | The alerts a phone has shown, by `id`. An ending is dropped once it is here; a question stays among the alerts until it is answered. Sent on the phone's alert connection (TD-5599). |
| `deny` | yes | Deny a parked tool call, with an optional reason and `via`, as for `approve`. |
| `always_allow` | yes | Approve and save the narrowest policy rule that would have allowed it, with glob characters made literal. Refused for class-C calls (`class_c_not_always_allowable`), and with `not_always_allowable` for a chained shell command or one policy cannot split with confidence (TD-5101). A delegate or workflow child's call is approved once and answered `not_always_allowable` too, with no rule saved: its card offers no Always allow (`proposed_always_allow` is null), because the rule is for the whole workspace (TD-5281). While the workspace config is not trusted (TD-5113) it approves the call once, saves nothing and replies `workspace_config_untrusted`. When an `ask` or `never` rule with the same tool and args is saved, it saves nothing, approves the call once (`ask`) or denies it (`never`), and replies `policy_rule_stricter` (TD-5149). |
| `always_allow_tool` | yes | Approve a parked call of an outside tool (MCP or plugin) and save a policy rule that covers that tool with any input, the one the card carried as `proposed_allow_tool` (TD-5586). A request of its own beside `always_allow`, which stays the narrowest rule: another computer may send that one, never this. Refused and left pending like it (`class_c_not_always_allowable`; `not_always_allowable` for one of the app's own tools), and answered like it when the config is not trusted or a saved `ask` or `never` rule is stricter. From a paired phone it is the phone permission `approval_switches`. |
| `answer_question` | yes | Answer the questions an `ask_user` call parked (TD-5121): one answer per question, in order, each the option labels picked (one unless the question is `multi_select`) and/or the person's own `text`; or `declined: true` to skip them all. A bad answer is refused with `bad_answer` and the questions stay parked; none waiting is `no_pending_question`. Like `approve`, any attached client may answer, a phone included; it is forwarded for bridged ids and, like an approval, never queued while a lane connects. Skip-all never answers one. |
| `review_plan` | yes | Review the plan an `exit_plan_mode` call parked (TD-5123): `decision` `approve` ends plan mode and pins the plan, with an optional `plan` (the person's edit, up to 12,000 characters) that replaces the model's; `reject` keeps plan mode on. Optional `feedback` goes to the model either way. An approval with an empty plan is `bad_plan`; none waiting is `no_pending_plan`. Like `approve`, any attached client may review, a phone included; it is forwarded for bridged ids and never queued while a lane connects. Skip-all never reviews one. |
| `list_policy_rules` | yes | List the workspace's saved policy rules. |
| `revoke_policy_rule` | yes | Remove one saved rule, identified by `(tool, args)`. |
| `fork_from` | yes | Replace a past user turn and fork a sibling from there. `user_index` counts user turns from the start of the session and is mapped through compaction summaries; a turn inside one is refused with `user_turn_compacted` (TD-5147). Refused mid-turn, and with `session_busy` while the session restores files or closes its worktree (TD-5161). Every refusal names `in_reply_to`, so the window can give the edited text back to the composer (TD-5158). |
| `retry_turn` | yes | Run the last turn again after it failed (TD-5530), on the conversation as it stands: the message, its files and the work done before the failure are still there, so nothing is sent again. The answer is `turn_retried`. While the turn waits for its model server it is "Try now": the next try is made at once, with no answer of its own. Refused with `nothing_to_retry` when the last turn did not fail, `turn_in_progress` mid-turn, `retry_unsupported` on a Grok session, and with the refusals of `user_message`. A failure line an older version stored as assistant text is taken off the conversation first. |
| `end_wait` | yes | "Go on now" (TD-5602): end the wait the turn is in (`turn_wait`) and let the agent go on without what it waited for. A background command goes on running. Refused with `nothing_waits` when the turn waits for nothing. |
| `compact_context` | yes | Compact now: everything before the latest user turn, or from a given user turn on, with optional guidance (TD-5109). Refused mid-turn. The compacted conversation is saved before `context_compacted` goes out, so it survives a restart. Forwarded for bridged ids (TD-5154). |
| `set_branch` | yes | Switch to another sibling at a forked user turn, numbered and refused like `fork_from` (`user_turn_compacted` once that turn is inside a summary, TD-5147). Refused mid-turn. Refusals name `in_reply_to` (TD-5158). |
| `preview_restore_files` | yes | What "Restore files to here" would undo for one user turn, named by its `user_turn` id (TD-5125). Answered on this connection with `files_restore_preview`; writes nothing. The undo store (TD-5585) knows what commands, outside tools and Grok did too; for a turn it doesn't have, the session branch knows the agent's own file edits (`covers` in the answer). `undoes` is the `seq` of a `files_restored` with an `undo_point`, to take that restore itself back. Refused mid-turn (`turn_in_progress`), for an unknown turn (`turn_not_found`), in an unattended run that isn't over (`rewind_autonomy`) and when what was kept is gone (`restore_gone`). Without the store: on the Grok engine (`rewind_grok`), outside a git repository (`rewind_unavailable`) and for a session whose checkpoints predate `Log-Seq` (`rewind_predates`). Every refusal names `in_reply_to`. Forwarded for bridged ids. |
| `open_result` | yes | Open a file that the end of a job or its first version named (TD-5601): `path` is one that a `result` of this chat holds, and anything else is refused (`not_a_result`). Answered on this connection with `result_file`, or an error that names `in_reply_to` and says why it can't be opened. `send` asks for a copy as a sent file, for a window on another device. Forwarded for bridged ids. |
| `show_turn_changes` | yes | Which files a turn changed, each before and after it (TD-5601). `turn_id` is the one on its `turn_complete`. Answered on this connection with `turn_changes`; writes nothing. Refused when the turn isn't in the log (`turn_not_found`) and when what was kept is gone (`restore_gone`). Forwarded for bridged ids. |
| `restore_files` | yes | Restore what a preview showed (TD-5125). `plan_id` is the preview's: a changed file or branch since is `restore_stale` and nothing is written. Hand-edited files are left alone unless named in `include_hand_edited`. `git_state` names the repositories of the preview's `git_state` whose whole `.git` goes back too (TD-5585); without it HEAD, the index and the refs never move. `undoes` as in the preview. From the session branch, files are written without filter drivers and the restore is committed on `tst/session/<id>`. Logs `files_restored`. Refused like the preview. Forwarded for bridged ids. |
| `extract_attachment` | yes | Measure a staged PDF, DOCX or XLSX for the composer's chip (TD-5131): `request_id` (the composer's own, echoed) and one `attachment` (`name`, `content_b64`). The text is extracted on the daemon that owns the session, against that session's `attachments` caps, and answered on this connection with `attachment_extracted` once read, from a background task, so the connection's later frames are not held up behind it. Stores nothing and starts no turn; the same file on `user_message` is extracted again. Forwarded for a bridged id. |
| `set_skip_all_approvals` | — | Turn skip-all (dangerously skip permissions) on or off. Machine-wide; every ask including shell and Class C runs as auto; caps do not pause; `never` still refuses. Acked with `setup_state`. Turning it **on** from a paired phone is the phone permission `approval_switches`: refused with `phone_permission_off` unless the computer switched it on, and when a phone does, the computer's windows get `phone_change`. Turning it off is open to a phone (TD-5283). |
| `set_load_global_memory` | — | Turn global memory on or off. Machine-wide; off never reads `~/.tstdesk/memory/`. Acked with `setup_state` (TD-2603). |
| `set_coworker` | — | Turn coworker mode on or off. Machine-wide; persists `{user_data_dir}/coworker.yaml`. Acked with `setup_state` (TD-2905). |
| `set_awake_on_battery` | — | Keep the computer awake while an agent works on battery too, or on mains power only (the default). Machine-wide; writes `power.stay_awake` in config.yaml. Acked with `setup_state` (TD-5598). |
| `set_closed_space` | — | Whether commands run in a closed-off space (Linux), and the websites they reach from there. Machine-wide; writes `sandbox` and `closed_space.websites` in config.yaml, and open chats follow. A field left out stays as it is. Acked with `setup_state`, refused where bubblewrap can't hold every wall. Loopback only (TD-5592). |
| `set_voice` | — | Turn hold-to-talk dictation on or off. Machine-wide; writes `speech.enabled` in config.yaml, the setting the microphone reads (TD-5538). Default off. Acked with `setup_state` (TD-4701). |
| `set_cu_indicators` | — | Computer-use glow, agent cursor, and real-display overlay. Machine-wide; persists `{user_data_dir}/cu-indicators.yaml`. Acked with `setup_state` (TD-3402). From a paired phone, anything but every indicator on is the phone permission `computer_use` (TD-5297). |
| `set_cu_policy` | — | Set machine-wide computer-use enable, background/full-control mode, unhide-on-finish and denied apps. Persists `~/.tst-cu-mcp/config.yaml`; the MCP server re-reads it on the next tool call. Acked with `setup_state` (TD-4830). From a paired phone, turning it on or any change while on is the phone permission `computer_use`; turning it off needs nothing (TD-5297). |
| `restore_last_good_config` | — | Only while config.yaml does not load, at start (SETMODEL-04) or after a later edit outside the app (TD-5536): put `config.yaml.last-good`, the copy every good load and every landed write keeps, back as config.yaml, keeping the broken file as `config.yaml.damaged-<stamp>`, then reload. Every window gets a `setup_state` with `config_error` cleared, and the asker a full `config_editor`; `no_last_good_config` when there is no copy. |
| `decide_folder_trust` | yes | Trust, or run without, the chat's project's own AGENTS.md or CLAUDE.md, `.tst/rules`, skills and workers (SECUX2-01). Trust is per folder by real path and covers edits to the kinds of file present; a new kind asks again. Loopback only. Every live chat in the folder re-sends `boundary_update`, whose `folder_trust` is the card. A turn that starts without the files names them in its `turn_complete`'s `not_loaded` (TD-5529). |
| `revoke_folder_trust` | — | Forget a folder's trust (Settings, Policy); its own files stop loading and its next chat asks again. Loopback only. Answered with `setup_state` (`trusted_folders`). |
| `set_judgments` | — | Judgment-seam toggles: actuation verification, semantic no-progress breaker, candidate selection, confidence threshold, state cap, and the connector (`worker` or `typesafe`). Machine-wide; persists the `judgments:` block of the user config. All default off; every judgment fails closed. Takes effect on the next session. Acked with `setup_state` (TD-708 dev). |
| `set_workspace_pin` | — | Pin or unpin a workspace on the Projects list. Machine-wide. Acked with `setup_state` (TD-2806). |
| `resume` | yes | Resume a paused session: at a declared cap, after the cap was raised, or one the app paused because the turn was stuck (a `user_message` resumes that one too). |
| `cancel` | yes | Cancel a running session. |
| `stop_turn` | yes | Stop the in-flight turn and leave the session open. Idle sessions ignore it. A running after-write review is not idle: Stop ends it and it reports `Verify stopped.` (TD-5151). The composer stop control sends this; `cancel` still ends the session (TD-5003). `good_enough` (TD-5601) is "Good enough, stop here" at a first version: the job ends there, and its `turn_complete` has a card with the result. |
| `run_verify` | yes | Confirm a pending interactive verify after a write (TD-4204 ask mode). |
| `deny_verify` | yes | Skip a pending interactive verify (TD-4204 ask mode). |
| `attach` | yes | Subscribe to a session, replaying from `from_seq`. |
| `detach` | yes | Unsubscribe from a session; the session is unaffected. |
| `set_tier` | yes | Pin the active model tier for the session. |
| `set_effort` | yes | Pick the session's reasoning effort (model picker): `low`, `medium`, `high`, `xhigh` (shown as Extra) or `max`. Sent as `reasoning_effort` on the turn's requests, and on its delegate and workflow children's, to any tier with `reasoning_effort: true`. Default `session.default_effort` (`medium`). Optional `ultracode` also sets the Ultracode switch; null leaves it alone. An older client's `ultracode` (it was a sixth level before TD-5195) is read as `max` with the switch on; its other levels leave the switch alone. Acked with `tier_state`; the session row's `effort` (`high`, or `high+ultracode` with the switch on) is read back on revive. |
| `set_fast` | yes | Turn the model's Fast mode on or off (TD-5176). Only a preset with a `fast` block offers it. A local model's `fast.hook_url` (loopback) is called with `{model, on, by}` and may refuse (409 with `error`); an API model's `fast.extra_body` rides on requests while it is on. Acked with `tier_state` (`fast`, `fast_available`, `fast_note`); not kept across a restart. |
| `set_ultracode` | yes | Turn the session's Ultracode switch on or off (TD-5195). Works with any effort. While it is on, the model may call the `workflow` tool and each turn's user message carries a note saying so. Allowed mid-turn: the note follows from the next turn, while the `workflow` tool follows the switch at once (turned off, the next call is refused). Acked with `tier_state` (`ultracode`). Kept across a restart in the session row's `effort` string (`max+ultracode`), not a key of its own. Default `session.default_ultracode` (`false`). |
| `set_plan` | yes | Turn plan mode on or off. Refused `set_tier` to worker/validator while on (TD-4603). Plan mode is read-only (TD-5123): the classifier refuses, with `error_code` `plan_mode`, every call that could change something (`fs_write`, `fs_edit`, `shell` outside the read-only list, MCP tools not in their server's `read_only_tools`, plugin tools, actuation, GitHub writes, `propose_steering_edit`, `delegate` with `kind: worker`, and any other builtin not on `PLAN_READ_ONLY_BUILTINS`, except a `shell` command on the read-only list, the screenshot tools and `delegate` without `kind: worker`, which `plan_mode_allows` lets through first; TD-5161), ahead of policy rules and skip-all, and again after an approval a call waited on; `delegate` with no `kind` runs the research worker (TD-5117). A `workflow` call with any `kind: worker` task is refused whole the same way; a call of only research tasks runs (TD-5195). The model ends it with `exit_plan_mode`. A restart keeps it: the session row's `plan_mode` is read back on revive. |
| `set_permissions` | yes | Choose whether this chat asks before it acts (TD-5586): `ask`, `at_end`, or `free` for this chat what skip-all is for every chat. `at_end` holds what would ask, refuses it for now and lists it when the turn has ended (`asks_waiting`, TD-5593); cards that are open already stay open. It is refused with `engine_mismatch` in a chat on the Grok engine, which can't go on without the answer. `free` releases the chat's waiting cards and holds until it is changed, over a restart too; `never` rules, the project's fence and typed limits hold as before. The choice is also the one the next new chat in the project starts with, kept in the app's own data and never in the project. Turning it to `free` is refused with `managed_by_policy` when the machine policy pins `policy.skip_all`, is the phone permission `approval_switches` from a paired phone, and is never open to another computer. Acked with `chat_permissions`. |
| `answer_held_asks` | yes | Answer what `asks_waiting` lists (TD-5593), by the `id` of each: `allow` a call, a file or the plan, `deny` it, or give `answers` to a question, one per question in order (a question under `deny` stays with what the agent assumed). What is not named goes on waiting. Each yes is for that very call, once, until the turn that reads it has ended. It sends a message that says what was answered: a turn starts with it, or the running one reads it. Refused with `no_held_ask`, `bad_answer`, `session_not_running` or `message_not_saved`, and then nothing changed. It is open to whoever may `approve`. |
| `set_session_preset` | yes | Retarget this session at a catalog preset. Refused mid-turn. Refused with `engine_mismatch` when the preset names another engine than the session's, or has no tiers and the session runs TST Desk's own loop: a session keeps the engine it started on (TD-5239). Does not write Settings. Acked with `session_list` (TD-1721). |
| `switch_preset` | yes | The picker's click (TD-5235): `session_id` switches that chat to preset `name`, `make_default` also (or only) makes it the preset new chats use. Everything is checked before anything changes. An idle chat switches now, and so does one whose turn waits for its model server (the turn goes on with the new model); a chat with a turn running keeps the switch as pending and takes it when that turn completes (`tier_state.pending_preset` names it; a later switch replaces it, one back to the chat's own preset cancels it; it is not kept across a daemon restart); a chat with no live loop has the name recorded. Refused with `engine_mismatch` like `set_session_preset`. Not a machine-peer verb. Acked with `setup_state` when the default changed, else `session_list`. |
| `check_presets` | — | Sent when the picker opens (TD-5240): ask whether each catalog preset can run right now. The daemon looks for each bound key in the keychain (presence only), asks each server on this computer whether anything answers at its `/models` (no key, loopback only), and looks for the Grok CLI for a preset on the Grok engine. No provider is contacted. From a remote peer (a paired phone) the servers on this computer are not asked either, and read as ready: asking them is for the person at the computer (TD-5242). Not a machine-peer verb. Answered with `preset_readiness`. |
| `get_preset_roles` | — | Settings → Model (TD-5241): ask for one catalog preset's roles, `name`, so the page can edit a preset that is not the active one. Read-only; it switches nothing. Not a machine-peer verb. Answered with `preset_roles`. |
| `get_instruction_stack` | yes | Ask for the resolved steering stack, token counts, and skills (TD-4502). |
| `get_hooks` | yes | Ask for the session's active hooks (user config, and the workspace's once trusted) with each one's last run (TD-5134). Answered with `hooks_state`. |
| `list_instructions` | — | List a workspace's Instructions files (`AGENTS.md` / `CLAUDE.md` fallback, then `.tst/rules/*`). Human path (TD-2802). |
| `list_commands` | — | List a workspace's slash commands (`.tst/commands/*` and `~/.tstdesk/commands/*`, with `.claude/commands/` fallback). Human path (TD-4501). |
| `list_memory` | — | List a workspace's Memory files (`.tst/memory/*.md`). Human path (TD-2601). |
| `save_memory` | — | Save an edit from the Memory pane through the memory commit path. Never a tool (TD-2602). |
| `create_rule` | — | Create a `.tst/rules/` file on the human path. Never a tool call (TD-2802). |
| `get_charter` | — | Load `.tst/autonomy/CHARTER.md` for the project home Charter column. Human path (TD-4002). |
| `save_charter` | — | Write the charter as structured fields, as the human. Never a tool. Does not commit (TD-4002). |
| `start_autonomy` | — | Sign the charter (commit), refuse unless the container is live, then launch the unattended run. Human path. Does not open an interactive chat session (TD-4003, TD-4101). From a paired phone this is the phone permission `unattended_runs` (TD-5298). |
| `list_pins` | — | List `.tst/context/pins.yaml` for the project home Context column (TD-2804). |
| `search_sessions` | — | Search what this computer's sessions said: `query` (up to 500 characters) and `limit` (1 to 200, default 50). Answered with `session_search_results` from the local full-text index, `session_index.db` in the data dir (TD-5129). Nothing leaves the computer. |
| `add_pin` | — | Pin a workspace file or folder. Outside the wall is refused. |
| `remove_pin` | — | Unpin a path. The file stays. |
| `memory_accept` | yes | Accept a distill proposal as proposed (TD-2401). |
| `memory_edit` | yes | Accept a distill proposal with edited file bytes (TD-2401). |
| `memory_reject` | yes | Reject a distill proposal. Writes nothing. |
| `steering_accept` | yes | Write an agent-proposed steering edit as proposed (TD-5140). The daemon writes it, never a tool, after checking the path is still a proposable steering file in the workspace and the file still holds what the diff was built against; a changed file is refused with `steering_proposal_stale` and a fresh `steering_proposal` replaces the card. A closed or unknown id is `no_steering_proposal`. Loopback only. |
| `steering_edit` | yes | Write an agent-proposed steering edit with the user's own `content` (Edit, then Save). Same checks as `steering_accept`; empty content is refused (`steering_edit_empty`), and so is content the session log's secret scrub would change (`steering_secret_shaped`), since the logged diff must show what was written. Loopback only (TD-5140). |
| `steering_reject` | yes | Reject an agent-proposed steering edit. Writes nothing; logged as a `steering_decision` (TD-5140). Not a machine-peer verb. |
| `end_session` | yes | Run distill for this session (TD-2302). Not a kill. |
| `shutdown` | — | Ask the daemon to shut down cleanly. Sent by the supervising host. `stop_work` stops every open turn first, as the person's Stop does (TD-5603). `loopback_only` from any phone, granted or not (TD-5301). |
| `drain` | — | Before a restart: wait up to `timeout_s` for open turns (not for one that waits for its model server: it goes on after the restart), then refuse every verb that starts a turn (`user_message`, `send_queued`, `submit_line_comments`, `fork_from`, `run_grok_command`, `approve_grok_plan`, `start_autonomy`, `run_job`) with `daemon_draining` (and `in_reply_to`, the refused verb) for `hold_s` more. Due jobs wait too; approve, deny, stop and resume still pass. `0`/`0` releases, and a release, a later drain or shutdown ends a drain's wait early. Loopback only (`loopback_only` for a phone or a paired computer). Answered with `drain_result`. Sent by `tst drain` (TD-5023). With `between_steps` (additive, TD-5603) open turns needn't end: each waits at its next step, as `paused`, and `user_message`, `send_queued`, `submit_line_comments`, `fork_from` and `retry_turn` are taken; their turns begin after the hold. With `running` empty nothing is lost by a restart. Sent by the app before an update. |
| `list_sessions` | — | Ask for the current session list. A viewer's list also carries every paired computer's cached rows, answered from the cache without dialing (TD-5015). |
| `new_session` | yes | Create a fresh session in an existing session's workspace: the folder it was opened on, never its worktree, so a git folder gets another worktree (TD-5126). An optional `preset` opens the new session on that catalog preset, with its engine, instead of the active one (TD-5235); it changes neither the active preset nor the anchor session. Every refusal names `in_reply_to` (TD-5527), so the window gives the message box back to the chat in view at once. |
| `archive_session` | yes | File a session away, or restore it. Never a kill. |
| `set_session_star` | yes | Star or unstar a session. Machine-wide. Acked with `session_list` (TD-3003). |
| `delete_session` | yes | Destroy a session and its event log. Refused mid-turn. Its worktree goes too when unchanged; one with changes, commits on any branch or none, or results git ignores stays on disk (TD-5126, TD-5532). |
| `move_session` | yes | Reassign a session to another workspace, keeping its id and log. |
| `rename_session` | yes | Set a session's display title, or restore the auto-title when empty. Metadata only. |
| `close_worktree` | yes | Close a session's git worktree (TD-5126). `action` is `keep` (folder and branch stay on disk), `merge` (commit its changes, merge the branch or commit checked out there into the main checkout and copy the results git ignores there; refused with nothing changed on a conflict or a mid-merge checkout) or `remove`. An unchanged worktree is removed whatever `action` says; with no `action`, one with changes is refused with `worktree_has_changes`, whose message names what it holds a line each (TD-5532), so the window can ask. The session then works in the folder it was opened on. Refused mid-turn (`session_busy`) and while setup runs (`worktree_busy`). A `worktree_failed` with `check_lacks` is a merge the repository's own check refused, seemingly for want of something the copy lacks; `skip_check` merges without that check (TD-5608). Acked with `session_list`. Not a machine-peer verb. |
| `get_setup_state` | — | Ask for the onboarding state: key presence, presets, active preset. |
| `set_api_key` | — | Store an API key in the OS keychain. Optional `base_url` is the host that key talks to (TD-1722). From a paired phone this is the phone permission `models_and_keys` (`phone_permission_off` without it, TD-5296). |
| `validate_api_key` | — | Probe a key with one cheap live call. A saved key is probed only at a model that uses it or at its own host (TD-5182). |
| `list_endpoint_models` | — | "Add a model": list a server's `/models`, with the typed key sent only to that URL (TD-5172). A saved `credential` must be a saved key, and is sent only to its own server (TD-5182). |
| `scan_local_servers` | — | "Find models on this computer": ask each loopback `local_servers` entry for `/models`, no key, on the user's click only (TD-5180). |
| `add_model` | — | "Add a model": store the key, write a single-model preset, make it active. Acked with `setup_state`. From a paired phone this is the phone permission `models_and_keys` (`phone_permission_off` without it, TD-5296). |
| `test_model` | — | Send one short test message to a preset's model (default: the active one). |
| `set_preset` | — | Choose the active model preset. |
| `duplicate_preset` | — | Settings → Model, "Duplicate": copy the `source` entry under a new `label`. The daemon derives the new key and writes every role out in full, so the copy shares no YAML anchor with the original. The active entry does not change. Acked with `setup_state` (TD-5237). |
| `add_grok_preset` | — | Settings → Engine, "Add Grok to your models": write one catalog entry that is `engine: grok` and names no model or key (TD-5239), labelled `label` (default `Grok`). Refused with `grok_unavailable` when the Grok CLI is not found on this computer, and when an entry already names the Grok engine. The active entry does not change. Acked with `setup_state` (TD-5258). |
| `set_preset_label` | — | Settings → Model, "Rename": a new `label` (and `description`, when sent) for one entry. The entry's key never changes. Acked with `setup_state` (TD-5237). |
| `delete_preset` | — | Settings → Model, "Remove": take one entry out of the catalog. This computer's window only. Refused while `computer_use.local_worker_preset` names it or another entry reuses part of it. Removing the active entry makes the first one left active; an open chat keeps the model it opened with. No key is deleted. Acked with `setup_state` (TD-5237). |
| `set_engine` | — | Choose the agent engine for new sessions (`native` or `grok`). Acked with `setup_state`. |
| `set_grok_mode` | yes | Switch the live Grok ACP session mode. |
| `run_grok_command` | yes | Enqueue `/{name} {argument}` as the next Grok prompt. Refused with `session_busy` while the session restores files or closes its worktree (TD-5161). |
| `list_grok_sessions` | — | List TUI sessions on disk under `~/.grok/sessions`. |
| `open_in_terminal` | yes | Open `grok --resume` in the user's terminal for this session's Grok id. |
| `approve_grok_plan` | yes | Tell Grok to approve the current plan and implement. Refused with `session_busy` while the session restores files or closes its worktree (TD-5161). |
| `list_grok_extensions` | — | List MCP / skills / plugins discovered in `~/.grok` (no secrets). |
| `set_spend_cap` | yes | Set or clear the workspace's session spend budget (`caps.spend_usd` in `.tst/config.yaml`). Null removes it: no spend limit. A number pauses the chat there. Acked with `boundary_update`. |
| `trust_workspace_config` | yes | Trust or decline the workspace's `.tst/config.yaml` when it loosens anything, naming the `sha256` the card showed (TD-5113). A file that changed since is refused with `workspace_config_changed` and re-announced. The decision is stored per workspace in the data dir and applies to every live session there; acked with their `boundary_update`. It also covers the same bytes in the session's project folder and its worktrees, and a trust runs a `worktree.setup` it was holding in that session (TD-5126). Only this computer's own window may send it (`loopback_only` otherwise). |
| `set_tier_slug` | — | Set the model slug for one tier of one preset, then refresh that tier's prices and limits from its model card (TD-5185). |
| `split_shared_role` | — | Give one tier of one preset its own entry in config.yaml where it shares one through a YAML anchor; nothing the file means changes. Acked with `setup_state` (SETMODEL-02). |
| `set_brain_every_message` | — | A team's "Brain opens every message" switch: `presets.<preset>.brain_every_message`, written through the config editor's checked write. Acked with `setup_state` (JOURNEY1-10). |
| `refresh_model_cards` | — | Settings' Refresh from servers: re-read each tier's (and backup's) model card from the server it calls, with the key it sends, and write the matched prices and limits to config.yaml (TD-5185). A served window (vLLM `max_model_len`, llama.cpp `meta.n_ctx`, LiteLLM `/model/info` `max_input_tokens`) is taken on loopback too (TD-5189). Acked with `setup_state`. |
| `set_tier_context_window` | — | Settings' Context field: write one tier's `context_window` (more than twice its `max_output_tokens`, else `bad_request`) to config.yaml (TD-5189). Acked with `setup_state`. |
| `set_prompt_cache` | — | Settings' Prompt caching switch: `presets.<preset>.<tier>.prompt_cache`, written through the config editor's checked write (TD-5526). Acked with `setup_state`. |
| `set_credential` | — | Create or rename a named API key without touching the secret (TD-1717). Optional `base_url` sets or clears the host that key talks to (TD-1722). From a paired phone this is the phone permission `models_and_keys` (`phone_permission_off` without it, TD-5296); changing or clearing an existing key's host so it would go to another server is `loopback_only` from a phone even with it (TD-5301). |
| `delete_credential` | — | Remove a named key, its secret, and tier bindings (TD-1717). |
| `set_tier_credential` | — | Bind a named API key to one tier of one preset (TD-1717). That key's `base_url` is the host the tier calls when set (TD-1718). From a paired phone this is the phone permission `models_and_keys` (`phone_permission_off` without it, TD-5296); binding a key saved without a host to a model on a server it does not already go to is `loopback_only` from a phone even with it (TD-5301). |
| `set_mcp_server` | — | Create or replace one listed MCP server (id, transport, command argv and/or url, enabled). No `env` or `headers` field; the server's existing ones are kept, unless the transport changes, which drops them and deletes their keychain items (TD-5110). A hand-set `allow_remote` is kept the same way, and dropped with a transport change (TD-5136). A url on another host or port drops the headers (deleting their items) and `allow_remote` too (TD-5161). Acked with `setup_state` (TD-4403). A stdio server is a command the computer runs from then on, so this and the three verbs below are a phone permission (TD-5279): a paired phone is refused with `phone_permission_off` unless the computer switched `mcp_servers` on with `set_phone_permission`, the legacy `remote-token` is always refused that way, and another computer gets `not_allowed`. A phone still sees the list in `setup_state`. When a phone does change a server, the computer's windows get `phone_change` and the server's `origin_device` / `origin_at` say which phone and when. |
| `delete_mcp_server` | — | Remove one listed MCP server by id, and delete the keychain items its `env` / `headers` named (TD-5110). Unknown id is a typed error. Acked with `setup_state` (TD-4403). |
| `set_mcp_secret` | — | Store one env var (stdio) or header (http) of a listed MCP server (`server_id`, `target`, `name`, `value`) in the keychain item `tst-mcp.<server_id>.<entry>`; `config.yaml` gets only `keychain:<entry>`. The value never appears in any event, log or audit record. Acked with `setup_state` (TD-5110). |
| `delete_mcp_secret` | — | Remove one env var or header from a listed MCP server, and the keychain item it named. Acked with `setup_state` (TD-5110). |
| `run_diagnostics` | — | Run the doctor checks. |
| `get_usage` | — | Ask for token and cost rollups by session, day and week (TD-1706), from `audit.db` and every audit.db set aside in the data folder (TD-5420); `usage_unreadable` when one of them cannot be read. |
| `plan_data_backup` | — | Ask what carrying on with a newer version's data folder would take (TD-5399): answered by `data_backup_plan`. Works in read-only mode. |
| `continue_with_backup` | — | Copy the whole data folder next to it, verify file count and bytes, then stamp it as this version's (TD-5399): answered by `data_backup_done`. Works in read-only mode; restart to carry on. |
| `get_undo_size` | — | Ask how much of the disk undo takes for all projects (TD-5585): answered by `undo_size`. |
| `reach_server` | yes | Ask for the port of this computer that leads to a server which a command started in the chat's closed-off space (TD-5592): answered by `server_reached`. Loopback only. |
| `free_up_undo` | — | Forget everything that undo keeps, for all projects (TD-5585): answered by `undo_size` with `freed_bytes`. "Restore files to here" then knows older messages' file edits only, from git. |
| `export_usage` | — | Write a usage export; the daemon chooses the path and reports it back, so the verb cannot write anywhere the client names (TD-1706). Each row is one model call; a `delegate`, `workflow` task or checker child's names its `worker_id` and `parent_call_id` (TD-5423), empty for the session's own, and for a classifier or judgment call made while classifying a child's call (recorded as the session's own). |
| `get_audit_rows` | — | One page of the audit log for Settings → Audit (TD-5421): `filters` (`kinds`, among them `approval`; `session_id`, `tool`, `decision_class`, `decision`; `approver`, part of an approver's device kind or name; `allowed_by`, part of the shell allow list entry that let a call run; `since` inclusive and `until` exclusive in Unix seconds), `cursor` (the last page's `next_cursor`, none for the first) and `page_size` (at most 200). Read-only, from `audit.db`, the writes kept in memory and every kept (set-aside) file, each row naming its file. Answered with `audit_rows`; `audit_unreadable` names a file that cannot be read; `bad_request` for a cursor the daemon did not make. Loopback-only (`peer_policy.LOOPBACK_VERBS`): a phone or another computer gets `loopback_only`. Works in read-only mode. |
| `export_audit` | — | Write every row the `filters` match, headed by the chain check, as `jsonl` or `csv` to the daemon's exports folder (0600), never a path the client names (TD-5421). A broken chain still exports, marked in the header. Answered with `audit_exported`; `export_failed` names a file that cannot be read. Loopback-only, like `get_audit_rows`; `tst audit export` uses it and copies the file out. |
| `plan_support_bundle` | — | Build a support bundle and say what it holds before anything is saved (TD-5425): the Doctor report, versions, config.yaml as Settings → Configuration shows it, the policy file, the end of each log, the data stamp, the audit chain check and the data folder's file names and sizes, each scrubbed; no chats, audit rows, keys or memory. Doctor names no device and not the open workspace; the logs' pydantic `input_value=` quotes are hidden; a chat's artifacts, the browser profile and each worktree are a file count and a size, no names (worktrees numbered `worktrees/1`, `worktrees/2`, … in sorted order). The daemon keeps the bundle it built. Answered with `support_bundle_plan`. Loopback-only; works in read-only mode. |
| `save_support_bundle` | — | Write the bundle `plan_id` names, exactly as planned, as a zip to the daemon's exports folder (0600), never a path the client names (TD-5425). Answered with `support_bundle_saved`; `support_bundle_not_planned` when that plan is not the one the daemon holds (none yet, or already saved). Loopback-only; `tst support-bundle` uses both verbs. |
| `delete_api_key` | — | Remove an API key from the OS keychain. Only an API key's id, never another keychain item (TD-5182). |
| `list_artifacts` | yes | List artifacts persisted with the session (TD-3201). Acked with `artifact_list`. |
| `open_artifact` | yes | Open one artifact by id. Acked with `artifact` (metadata and path, not bytes). Unknown id is a typed error. |
| `read_artifact_chunk` | yes | Read up to 512 KiB of a file the agent sent (TD-5143), by artifact id and byte offset. Answered with `artifact_chunk`. Only `send_file` artifacts can be read. Forwarded for bridged ids. |
| `design_hit_test` | yes | Ask the last computer-use surface (browser DOM or desktop AX) what is at a CSS-pixel point (TD-3403 / TD-3406). Observe only. Acked with `design_hit`. |
| `check_cu_permissions` | — | Re-probe computer-use OS permissions / integrity without raising a TCC prompt (TD-3302, TD-3303, TD-2001). Acked with `cu_permissions`. |
| `reset_cu_permissions` | — | Reset this app's macOS TCC grants (Screen Recording, Accessibility) with `tccutil reset`, forget the prompt stamps, and raise both prompts again (TD-4823). A window action only, never a tool; off macOS it is just a re-probe. Acked with `cu_permissions`. |
| `set_cu_kill` | — | Engage or clear the process-wide computer-use kill-switch. Capture stops too (CU-07). Acked with `cu_kill_state` (TD-3404). A phone may engage the stop; releasing it (`killed: false`) is `loopback_only` from any phone, granted or not (TD-5297). |
| `set_remote_attach` | — | Turn Tailscale remote attach on or off. Machine-wide; persists `{user_data_dir}/remote-attach.yaml`. On binds last-known / `tailscale0`; off drops the extra listener and deletes `remote-token`. Acked with `setup_state` (TD-3603). |
| `rotate_remote_token` | — | Replace `remote-token` and drop the remote clients that used it. Paired devices keep their own keys. Machine-wide; a no-op while remote attach is off. The token never crosses the wire. Acked with `setup_state` (TD-5005). |
| `start_pairing` | — | Show a one-time pairing code for a new phone. Turns remote attach on first when it is off. Loopback only. Acked with `pairing_code`, or the error `pairing_unavailable` when no Tailscale address can be bound (TD-5014). |
| `cancel_pairing` | — | Drop the active pairing code. Loopback only. Acked with `setup_state` (TD-5014). |
| `remove_remote_device` | — | Forget one paired device and close only its connections. Loopback, or a phone removing its own entry; any other id from a remote peer gets `loopback_only`. An unknown id changes nothing; a file that cannot be written gets `remove_failed`. Acked with `setup_state` (TD-5014). A hub removing itself from another computer uses the same self-removal (TD-5015). With `remove_added: true` from the computer, the MCP servers that device added or changed (its `mcp_servers_added`) are removed first; from a phone the flag does nothing (TD-5279). The device's full trust goes with it, and pairing it again starts without it (TD-5441). |
| `set_phone_permission` | — | Switch one phone permission on or off (`capability`, `enabled`, optional `expires_in_seconds` up to seven days). `mcp_servers` lets a paired phone send the four MCP server verbs. Persists `{user_data_dir}/phone-permissions.yaml`, which no config file or workspace can set; an absent or unreadable file means everything off. Loopback only: a phone, the legacy `remote-token` or another computer gets `loopback_only`, so a phone can never grant itself. An unknown capability or a longer expiry is `bad_request`; a file that cannot be written is `phone_permission_failed`. Acked with `setup_state`, which every other window and paired phone is sent too (TD-5279). |
| `set_device_trust` | — | Give one paired device full trust (`full_trust: true`) or take it away (TD-5441): it is then treated like the window, but for the messages that give access (`peer_policy.GRANTING_VERBS`: this one, `set_phone_permission`, `add_machine`, `start_pairing`), which are refused from every device; it can still run anything here, so it can do whatever the window can, giving access included. In a newer version's read-only folder a grant is `device_trust_failed`, and a revoke applies until the next start after a `device_trust_not_saved` warning. Loopback only: refused with `loopback_only` from every remote peer, a device with full trust included, in the policy and again in the handler. An unknown device or another computer is `bad_request`; a file that cannot be written, or a newer version's, is `device_trust_failed`. Acked with `setup_state`; that device's own connections are sent a fresh `setup_state` at once. Persists `{user_data_dir}/device-trust.yaml`. |
| `preview_mcp_import` | — | Read MCP servers out of pasted JSON (`text`: an `mcpServers` or `servers` block or one bare entry; `//` comments and trailing commas allowed) and say what importing would do. Saves and starts nothing. Answered with `mcp_import_preview`. A paired phone needs the `mcp_servers` phone permission (TD-5253). |
| `import_mcp_servers` | — | Save the chosen servers from the same `text`: `servers` is a list of `{source_name, id, allow_remote, inputs}`. The daemon parses the text again and checks every choice; each token goes to the keychain and `config.yaml` gets `keychain:<entry>`; a server is saved whole or not at all. An id already listed, an off-box server without `allow_remote`, a value still to be typed, or a refused server (`sse`, `ws`, OAuth, `headersHelper`, a `${...}` placeholder in the command or url) is `bad_request` and nothing is written. No error quotes a value. Acked with `setup_state`. Same phone permission (TD-5253). |
| `add_machine` | — | Pair another computer so its sessions show here: a `tstdesk://pair` `link`, or `host`, `port` and `code`. The host must be a Tailscale address or a `*.ts.net` name. Loopback only. Runs as a task; the answer is a pushed `machine_list`, or `pair_failed`, `pair_locked`, `machine_unreachable`, `not_tailscale`, `machine_limit`, `machine_busy` or `keychain_locked`. The code is never logged or echoed (TD-5015). |
| `remove_machine` | — | Forget a paired computer: first, best effort, remove this hub from that computer's paired devices, then drop its key and its `computers.yaml` entry. Loopback only. Acked with `machine_list`; an unknown id is `machine_not_found` (TD-5015). |
| `list_machines` | — | The paired computers. Loopback or a viewer. Acked with `machine_list` (TD-5015). |
| `reconnect_machine` | — | Try a paired computer again now, resetting its backoff (and a `refused` or `locked` stop). Loopback only. Acked with `machine_list` (TD-5015). |
| `list_jobs` | — | List persisted scheduled jobs. Acked with `job_list`. Does not run them (TD-3805). |
| `get_code_feed` | — | Ask for the Code feed. Answered with this computer's `code_feed`; a viewer then also gets each paired computer's copy. Reads only (TD-5440). |
| `save_job` | — | Create or replace a scheduled job from draft fields. A `next_run` without an offset is read in `timezone`, else in the stored job's zone, else in the daemon's own computer's, and a new job without a `timezone` gets the daemon's; a job already stored without one stays on UTC (TD-5534). With `proposal_id` and `proposal_session_id` it answers the agent's open proposal: the job is for that session's project whatever `workspace` says and is stored with `origin: agent`; a proposal that is not open, or an `id` of an existing job, is `proposal_not_found` and nothing is saved (TD-5263). Optional `allow_skip_all` is the person's tick that lets such a job run under skip-all; omitted keeps it, and for a new job of the agent's it means no. An edit never changes a job's origin, so pausing or editing an agent-proposed job does not make it the person's own. `job_list` rows carry `origin` and `allow_skip_all`. Optional `preset` (a catalog name) and `engine` (`native` or `grok`) pin that job's model; omitted uses the window's current choice. On an edit, omitted keeps the stored pin and `""` clears it (TD-3812). Optional `grace` is a duration phrase or a number of seconds (how late a slot may be and still run); the job stores seconds. On an edit, omitted keeps the stored grace and `""` clears it; omitted on create means a late slot still runs once (TD-3813). Optional `retries` (0 to 3) is extra tries after a transient scheduled failure, and `retry_delay` is a duration phrase or seconds (default 10 minutes when retries is at least 1). On an edit, omitted retries keeps the stored count, 0 clears it, omitted delay keeps the stored seconds, and `""` means the default; both are ignored by Run now (TD-3814). An existing `id` edits that job and keeps its run receipt; on that edit an omitted cadence or next run keeps the stored value and an empty string clears it (TD-3810). Pause is this verb with `paused` set. Optional `then` is another job's id, started once after this job ends ok; on an edit, omitted keeps it and `""` clears it, and a cycle is refused. The child's own schedule is not moved (TD-3817). Optional `max_run` is a duration phrase or seconds (1 to 60 minutes) for this job's turn; the job stores seconds. On an edit, omitted keeps it and `""` clears it so the job uses `scheduler.max_run_seconds`. Omitted on create means that too. Templates may carry it (TD-3819). Does not run the job. Acked with `job_list` (TD-3805). From a paired phone, every save but a pause of an existing job (`id` with `paused: true`) is the phone permission `unattended_runs` (TD-5298), and one with `permissions: free` or `allow_skip_all: true` is `approval_switches` too, also with a pause. An agent's job whose `instruction` or `workspace` a phone without `approval_switches` changes loses its `allow_skip_all` (TD-5586). With `proposal_id` of a proposal that changes a job, that change is saved, with the `instruction` and the `cadence` as the person edited them on the card (TD-5602). |
| `delete_job` | — | Remove a scheduled job by id and its run history, and clear `then` on any job that pointed at this id. Acked with `job_list`. Unknown id is a typed error (TD-3805, TD-3811, TD-3817). `restore_job` undoes it. |
| `parse_job` | — | Turn natural language into a job draft. Does not persist. Acked with `job_draft`. Save is a second call (TD-3803). |
| `run_job` | — | Fire one job now. Acked at once with `job_list` (`running` set); a second `job_list` is pushed when the turn finishes. Does not move `next_run` or `paused`, does not consult `grace`, and does not retry a transient failure (TD-3809, TD-3813, TD-3814). A turn that stops on an approval card records `waiting` and does not move the schedule; the same receipt is updated when that session finishes (TD-3815). Unknown id is `job_not_found`; a job already in flight is `job_running`. From a paired phone this is the phone permission `unattended_runs` (TD-5298). |
| `stop_job` | — | End the turn a job is running, whether the clock or `run_job` started it. The run's chat stays open. The run is recorded `failed` ("stopped before it finished"), is not retried and does not start `then`. Acked with `job_list` (`stopping` set until the turn has ended). A job that is not running is left as it is, with no error (TD-5533). |
| `restore_job` | — | Bring a deleted job back to its place in the list, with its run history and the `then` links that named it. The daemon keeps deleted jobs in memory until it stops; nothing of them stays on disk. Acked with `job_list`. An id that is not in `job_list`'s `restorable` is `job_not_found`. From a paired phone this is the phone permission `unattended_runs` (TD-5533). |
| `list_job_runs` | — | List one job's run history, newest first. Acked with `job_runs`. A slot skipped for lateness is `status` `missed` with `trigger` `schedule`. A run parked on an approval card is `status` `waiting`; that same line becomes `ok` or `failed` when the session finishes. A slot skipped because the previous run is still parked is `missed`. A retried slot sets `attempt` and `attempts` on each try; both are null for Run now and for a job that does not retry. A fire started because another job ended ok is `trigger` `chained`, with `scheduled_for` null and `note` naming the parent. Unknown id is `job_not_found`. Does not run the job (TD-3811, TD-3813, TD-3814, TD-3815, TD-3817). |
| `list_job_templates` | — | List built-in and user job templates. Acked with `job_templates`. Does not create a job or the template file (TD-3816). |
| `save_job_template` | — | Store the current job form as a new template. Create only; the daemon assigns the id. An empty instruction is allowed. A secret-shaped field or an unknown preset is `template_invalid`. Acked with `job_templates`. Does not create a job (TD-3816). |
| `dismiss_schedule_proposal` | yes | Dismiss the agent's schedule proposal (`proposal_id`); nothing is scheduled. Logged as `schedule_proposal_decision` (`dismissed`). An id that is not open is `proposal_not_found` (TD-5263). |
| `worker_stop` | yes | Stop one background `delegate` worker (`worker_id`) of the session; its siblings run on. One that is not running is `worker_not_found` (TD-5299). |
| `delete_job_template` | — | Remove a user template by id. A built-in is `template_builtin` and is not removed. Unknown id is `template_not_found`. Acked with `job_templates` (TD-3816). |
| `get_session_job_source` | yes | Read one chat into a job draft: workspace, preset, engine, and the earliest remaining user message. Acked with `session_job_source`. Unknown id is `session_not_found`. Does not create a job (TD-3816). |
| `transcribe` | — | Hold-to-talk audio. POSTs a clip to `speech.base_url`, or to `voice.base_url` when that is empty. Refused when dictation is off or no endpoint is configured. Acked with `transcript`. Not a tool (TD-4701). |
| `install_read_aloud` | — | Download the read-aloud voice to this computer (TD-5509). Machine-wide. Acked with `read_aloud_state`, which then goes to every window and phone as the download moves. |
| `read_aloud` | — | Speak one sentence (TD-5509): the window's own `id` and the `text`. Answered with `read_aloud_audio`, in the order asked. |
| `stop_read_aloud` | — | Forget the sentences this window asked for and has not been sent (TD-5509). No reply. |
| `set_email_notify` | — | Save email settings for scheduled-job email (TD-3820, TD-4853, TD-4854) and alerts (TD-5507). `method` is `smtp`, `microsoft`, or `google`. `password` is written to the keychain account `tst-smtp-password` and is not stored in config. `google_client_secret` is written to `tst-google-client-secret`. Empty or omitted leaves the stored secret alone. Acked with `setup_state`. From a phone, an SMTP `host` other than the saved one needs `password` typed with it, or it is `loopback_only` (TD-5301). |
| `test_email` | — | Send one short sample report to `to` using the saved method, SMTP, Microsoft Graph, or Gmail (TD-3820, TD-3821, TD-4853, TD-4854). The sample uses the same newsletter renderer as a scheduled report. Acked with `email_test_result`. |
| `get_config_editor` | — | Settings → Configuration (TD-5203): ask for every `config.yaml` key — the schema read off the config models, the effective values, which keys the file sets, and each fixed key's reset value. A file changed outside the app since the daemon last read it is loaded first (TD-5536): its own `active_preset` counts, the MCP servers it changed reconnect, every other window gets a `setup_state`, and the reply has `loaded_changes`. One that does not load, or is gone, is left alone and the running config stays: the answer is `config_invalid`, and every window gets a `setup_state` with `config_error`. Loopback only: a phone or another computer gets `loopback_only`. |
| `set_config_value` | — | Write one `config.yaml` value at `path` (mapping keys and list positions; one past a list's end appends). The whole would-be file is loaded as the daemon loads it, and checked like the dedicated Settings writers check theirs, before an atomic write that keeps every other byte. Acked with `config_editor`, refused with `config_value_rejected` and the file untouched. A path through a list position must carry the `version` it was made against. A `secrets` map (an MCP server's `env` and `headers`) and `credentials` are refused: their own pages keep tokens in the keychain. So is a value that looks like a key or token or holds URL user info, a new address or transport for an MCP server that holds a token or `allow_remote`, and a key written through a YAML anchor, alias or merge. `value` holds at most 64 KiB as JSON. Loopback only. |
| `reset_config_value` | — | Put one key back: a key at a fixed place to what the packaged `config.yaml` has (else its built-in default), a key inside a list item or map entry to its built-in default by removing its line. A path that ends at a list item or map entry removes it. Acked and refused like `set_config_value`. Loopback only. |
| `github_connect` | — | Start GitHub device-flow sign-in (TD-4852). Acked with `github_status`. The device code stays in the daemon; the reply carries the user code and verification URL only. |
| `github_disconnect` | — | Delete the GitHub keychain item (TD-4852). Acked with `github_status`. |
| `microsoft_connect` | — | Start Microsoft authorization-code sign-in for email (TD-4853). Acked with `microsoft_status`. The daemon opens the browser and listens on 127.0.0.1. The code and the tokens stay in the daemon. |
| `microsoft_disconnect` | — | Delete the Microsoft keychain item (TD-4853). Acked with `microsoft_status`. |
| `google_connect` | — | Start Google authorization-code sign-in for email (TD-4854). Acked with `google_status`. The daemon opens the browser and listens on 127.0.0.1. The code, the client secret, and the tokens stay in the daemon. |
| `google_disconnect` | — | Delete the Google token keychain item (TD-4854). Acked with `google_status`. The desktop client secret is left in place. |

### Daemon → client

Every member of `DaemonEventT`. "Seq" says where the sequence number comes from: `session` events
are stamped by a session's event log, `connection` events fix it at 1, and `ping` carries none.

<!-- verify: daemon-events -->

| Event | Seq | Purpose |
|---|---|---|
| `browser_logins` | connection | The saved logins (site, url, username; never a password), answering `browser_logins_list`, `browser_logins_import` and `browser_login_remove` (TD-5472). After an import, `imported`, `skipped` and `import_path`. Sent only to the connection that asked. |
| `browser_import_file_deleted` | connection | Answer to `browser_import_file_delete`: `path`, `ok`, and `error` when it could not be deleted (TD-5472). |
| `session_state` | session | A session state transition, with an optional reason. Additive `engine` (`native` \| `grok`) names the loop this session started with. Additive `stuck` with `paused`: the app paused the turn because it was stuck, so a `user_message` goes on with it; the window then sends the first message that waits in its own queue. |
| `conversation_reset` | session | The conversation forked or a sibling was selected. The viewer drops rows after that user turn and replaces it. |
| `files_restore_preview` | connection | Answer to `preview_restore_files` (TD-5125): `plan_id`, `files` (`path` relative to the repository, `change` `modify` \| `delete` \| `recreate`, `hand_edited`) and `diff`, each file from how it was before that turn to how it is now, cut at 200,000 characters when `diff_truncated`. Scrubbed for secrets like a logged event, and without files that hold keys (`.env`, ...). `covers` (TD-5585): `project` says that whatever changed the project's files is known, commands too, and `file_edits` that only the agent's own file edits are. For `project`, each file also has `by` (`this` \| `running` \| `other_chat` \| `hand` \| `unsure`), `by_command`, `chats`, `kind`, `keeps_others`, `lost` and `name_only`; `not_covered` lists what the undo doesn't know (`path`, `why`), and `git_state` the repositories that differ (`folder`, `by`, `branch`, `branch_now`, `commits`, `commits_back`). No files and no `git_state` means nothing to restore. |
| `result_file` | connection | Answer to `open_result` (TD-5601): `full_path` where the file lies on the daemon's computer, or, when `send` was asked for, `file`: the copy as `list_artifacts` has it, whose bytes `read_artifact_chunk` gives. `whole` is false for a page that needs other files beside it, which a copy does not have. |
| `turn_changes` | connection | Answer to `show_turn_changes` (TD-5601): `files` (`path`, `change` `added` \| `changed` \| `removed`, `by`, `also`, `unseen`), the ones this chat changed first, and `diff`, each file from how it was before the turn to how it was at its end, cut at 200,000 characters when `diff_truncated`. Scrubbed for secrets like a logged event, and without files that hold keys (`.env`, ...). |
| `files_restored` | session | Files were put back as they were before a user turn (TD-5125): `restored`, `removed`, `left_alone` (hand-edited files nobody ticked) and `lfs_pointers` (written as a pointer because the object is not stored locally), all named from `root`. From the undo store (TD-5585): `not_done` (`path`, `why`) was asked for and stayed, `git_state` names the repositories that went back, `undoes` is the `seq` of the restore that this one took back, and `undo_point` is set when `preview_restore_files` can take this one back by its `seq`. |
| `attachment_extracted` | connection | Answer to `extract_attachment` (TD-5131): `request_id`, `name`, `kind` (`pdf` \| `docx` \| `xlsx`), `units` (pages or sheets; 0 for DOCX), `text_bytes` (what the caps measure) and `tokens` (an estimate at 4 characters a token). A refusal sets `error_code` (`attachment_too_large`, `attachment_unreadable`, `attachment_no_text`, `attachment_not_document`, ...) and `message`, with the counts 0. |
| `user_turn` | session | A user message the loop accepted, so replay can show the user's side without inventing it. `turn_id` is the queued message's own id (TD-5155). `steer` is set when a message sent mid-turn joined the running turn at a tool-batch boundary, or while it waited for its model server, instead of starting one (TD-5112): `turn_id` (the running turn's), `step` (its model calls so far, 0 before the first) and `after_tool_call_ids` (the batch the model read just before it); the audit database records the same point in `steers`. Logging it moves the session's `updated_at`, so `session_list` orders by use (TD-5111). `run_permissions` echoes the `tst run` rules the turn runs under (TD-5118), `null` for a turn without them. `line_comments` (TD-5132) are the diff comments a `submit_line_comments` message carried (`id`, `path`, `start_line`, `end_line`, `body`, `base_seq`), so the window can mark each resolved once a later write touches its lines (writes between `base_seq` and the turn carry the range; one that touches it leaves it outdated); `null` for any other turn. |
| `queued_messages` | session | The messages a restart left held, in order, whole each time (TD-5155): `queued_id`, `content` (what the `user_turn` will show) and `images_dropped` (attached images that are not there any more). Nothing in it is sent until the person picks Send. `following` names in the same way those that wait for a turn that goes on after the restart, that were next when no turn was cut, or that came while TST Desk was about to restart: each begins by itself, and is no longer waiting once a `user_turn` has its id (TD-5587). `remove_queued` takes one out before that. Logged after a restart that left any and on every `send_queued` or `remove_queued`, and logged again when the log window trimmed the last one away, so the latest in a replay is the list. |
| `assistant_delta` | session | A streamed chunk of assistant output. Additive `response_id` names the model response it belongs to (TD-5159); text the daemon writes itself (a failure, a progress note) has none. |
| `assistant_model` | session | Which tier and model write the response `response_id`, sent before its text. The window labels each reply with it and shows a hand-over line when the tier changes (JOURNEY1-10). `continues` (additive) says that the response before it was cut at the output cap and this one goes on from it. `clean` (additive, TD-5607): the text of this response holds only what is for the person; what the agent wrote for the app comes as `assistant_reasoning` with `for_app`. `corrects` (additive, TD-5607) comes in a second event for the same response, before its first text: this report takes the place of the one above it, which stays. |
| `assistant_reasoning` | session | A streamed chunk of a reasoning model's thinking. Separate from `assistant_delta` because it is not part of the answer: the window folds it behind a disclosure, one per step in place among that reply's tool calls and text, so the live step's thinking sits under the earlier calls (TD-5470), and it is never replayed to the provider as assistant speech. OpenRouter `reasoning_details` flatten into this event for the UI; the raw array is echoed on the next assistant message after tools, not as speech. Carries the same `response_id` as the deltas (TD-5159). `for_app` (additive, TD-5607): the agent wrote this in its reply, as the answer to a question of the app's, so it is no part of what the person reads. |
| `assistant_retract` | session | Withdraw every `assistant_delta` and `assistant_reasoning` with this `response_id`, and the loop asks again under a new id. `reason` says why: the provider went quiet partway through that response (`stream_stalled`, TD-5159), the endpoint cut it off (`stream_interrupted`, TD-5183), the reply guard cut it (`reply_guarded`, TD-5175), or the response ended at the output cap with only thinking and is asked again with a larger `max_tokens` (`output_cap_thinking`, TD-5233), or ended there inside a tool call (`output_cap_tool_call`, TD-5461). With four reasons nothing is asked again: the response said nothing to the person, and the reply before it stands. `not_asked_for`: "Not asked for", the message does not want the older work (`todo_loop`, `older_asked`). `goal_met`: "Goal: met", the answer to a question about the goal. `nothing_to_do`: "Nothing to do now" (`todo_loop`, `promise_asked`). `nothing_new`: it said the same as the reply before it, or held only sentences of the app's own note; a goal line at its end is still read. Also for "Goal: needs the user, ..." alone once more, after the question whether the request is not the go-ahead already: the comparison (`goal_check`) and the ending say what it needs. Also for an answer to the app's question that broke off when the call failed. The turn can go on after a `goal_met`. Before a move to a backup it is the failed call's error code (TD-5120), or `insufficient_credits` or `quota_exhausted` when the account ran dry partway. Tool calls already run and earlier responses in the turn stay. An older client drops the event and keeps the withdrawn text above the retry. |
| `tool_call` | session | A tool call about to execute, with its decision class. The class is judged on the same workspace-joined paths dispatch uses, so a relative path shows the class the call runs with; `arguments` stay as the model sent them (TD-5148). `worker_id` and `parent_call_id` are set when a `delegate`, `workflow` task or checker child made the call (TD-5423): the child's run (`run-` and twelve hex digits, new for each run) and the `delegate` or `workflow` call that started it. A child's `tool_call_id` is `<worker_id>/<the child model's own id>`, unique to the run. The child's calls are relayed onto the parent's log, so the audit writer records them and a window nests them in Activity under the call `worker_run_started` named; the chat, the Files pane, its review comments' open/resolved status, `tst run`'s refusal count and the history before a window leave them out. Null for the session's own calls; an older client ignores both. |
| `tool_result` | session | The outcome of a tool call, with an error code and diff when applicable. `allowed_by` names the read-only shell list entries that let the call run without asking, and is empty when a policy rule, an approval or any other class default decided (TD-5103). `transcript` holds a `delegate` child's steps (task, replies, tool calls and results, notes), for display only: the model gets the capped summary in `output`. A `workflow` call's holds each worker's and checker's steps under a header (TD-5195). It is empty for every other tool (TD-5117). `waits_for` is `goal` when the call was refused only because the chat has no goal yet: the window says "waiting for the goal first", not "failed" (TD-5536). A child's relayed result carries its `worker_id` and `parent_call_id`, as on its `tool_call` (TD-5423), and is sent as soon as that call ends; a child call its run never finished has `status` `error` and `error_code` `cancelled` (the run was stopped or cancelled) or `worker_failed` (a crash escaped dispatch), its output starting "Not finished", or `approval_stopped` (stopped while its approval card was still open; output "Not run"). An approval entry reads cancelled only when its call ends `approval_stopped`; one the person approved stays approved when the run is stopped after. `hooks` lists the after-write hooks (a formatter or linter from `hooks.after_write`) that ran on an `fs_write` or `fs_edit`'s files: each `name`, `status` (`passed`, `failed`, `timed_out`, `error`), `exit_code`, `duration_ms` and whether it `changed` a file. The step timeline shows their time; a failure's output is already in `output`, for the model (TD-5135). |
| `shell_output` | session | A streamed chunk of a shell command's stdout or stderr. |
| `tool_progress` | session | Progress an MCP server reported for a running tool call: count, optional total and message (TD-5105). Thinned to two a second. |
| `approval_request` | session | A tool call parked for approval, with the summary, the reason, and the rule "always allow" would write (none for class C or a chained shell command, while the workspace config is not trusted, or when it would replace a saved `ask` or `never` rule for the same call, TD-5149). A shell call carries `sandbox`: the `level` (`full`, `partial` or `none`), `backend`, `gaps`, `outside` when it runs on the computer, and the card's `line` (TD-5294). A child's card carries `worker` (who is asking, TD-5268; its `id` is the run) and, as its relayed calls do, `worker_id` and `parent_call_id` (TD-5423): the window puts the card with that run, and takes it away with the card's own call's result. A browser action on a site where the person is signed in carries `always_allow_label` ("Always allow on <site>", TD-5471) instead of a rule: Always allow then adds the site to the global list in `browser-sites.json`. A call of an MCP or plugin tool also carries `proposed_allow_tool`, the rule for that tool with any input, which `always_allow_tool` saves (TD-5586). |
| `question_request` | session | An `ask_user` call parked its turn on one to four questions, each with 2-4 options (`label`, optional `description`), an optional `header` and `multi_select` (TD-5121). The session goes to `awaiting_approval` with reason "waiting for your answer" until `answer_question`, Stop, cancel, or `policy.approval_timeout_seconds`. The window and the phone show the options as buttons; the call's `tool_result` clears the card. Not emitted in an unattended run or a `tst run --on-ask deny-and-continue` turn (TD-5118): the tool refuses there with `ask_user_unattended`. Nor for a question whose text (question, header, label or description) the event log's secret scrub would change: that is refused with `ask_user_secret_shaped`, so every client shows the very labels the daemon checks answers against. |
| `approval_answered` | session | An answer to an `approval_request` was taken (TD-5611), whoever gave it and where: `outcome` is `approved`, `denied`, `always_allowed`, `skip_all`, `stopped` or `timed_out`. Logged at that moment, before the call runs: the card goes then, in every window, and an approved call shows as running. A card that was cut off with nobody answering has only the call's `tool_result`. An older daemon sends none, and there the result takes the card away as before. |
| `question_answered` | session | How a parked `ask_user` call ended (TD-5121): `outcome` is `answered` (with `answers`), `declined`, `stopped`, `timed_out` or `cancelled`. Logged before the call's `tool_result`; the audit database records the questions and the answer in `questions`. |
| `plan_review` | session | An `exit_plan_mode` call parked its turn on the model's plan, in Markdown (TD-5123). The session goes to `awaiting_approval` with reason "waiting for your plan review" until `review_plan`, Stop, cancel, or `policy.approval_timeout_seconds`. The window and the phone show the plan with Approve, Edit and Reject; the call's `tool_result` clears the card. Only in plan mode, never in an unattended run or a `tst run --on-ask deny-and-continue` turn (`exit_plan_unattended`), and not for a plan the secret scrub would change (`plan_secret_shaped`). `tst run` exits `approval_needed` on it in every mode. |
| `plan_reviewed` | session | How a parked plan review ended (TD-5123): `outcome` is `approved` (with the approved `plan`, `edited` when it is the person's edit), `rejected`, `stopped`, `timed_out` or `cancelled`, plus the person's `feedback`. On approval the `tier_state` with `plan: false` and the `plan_pinned` come first. Logged before the call's `tool_result`. |
| `plan_pinned` | session | The plan the person approved, pinned to the session (TD-5123). The newest one is the pinned plan: the Plan pane shows it, and every compaction carries it into its summary ahead of the task list. `open` says whether it still has to be carried out: `true` from the approval, `false` once a turn that carries it out has compared its work with the goal and found it met; without it (an older version's event) the plan counts as closed. The notes to the model quote an open plan only in the turns it belongs to: the one it was approved in, one told to go on, one tried again after a failure, and one that took it up when asked. Logged again as soon as the log window rotates the last one out, and on attach if it is missing; a restart reads it back. |
| `decision_logged` | session | A decision appended to the autonomy ledger. A child's carries its `worker_id` and `parent_call_id`, relayed onto the parent's log (TD-5423). |
| `checkpoint_notice` | session | A one-time notice that checkpointing is degraded. |
| `verify_started` | session | An after-write review started running (TD-5158). It runs after `turn_complete` and holds the loop until its `verify_result`, so the window shows Stop in that span (Stop ends it, TD-5151). Not in the timeline. A review a restart cut off gets a `verify_result` (`error`, "Not reviewed: TST Desk restarted during the review.") on restore. |
| `verify_result` | session | Interactive validator review of a write turn. Timeline only; not a chat bubble (TD-4204). `verdict` is `pass`, `fail` or `error`; `error` means not reviewed: no answer, or one that states no verdict (TD-5520). An unattended run's drift check that gave no readable answer is reported the same way. |
| `cost_update` | session | Accrued spend: this turn, this session, all time, by tier, and the classifier separately. A `consult` call (TD-5119) counts on the tier it asked, in the turn that made it; a delegate child's lands on its parent's session, and so does each `workflow` worker's and checker's (TD-5195). A host's own `usage.cost` wins over the tier's prices; `unpriced_calls` and `unpriced_models` count calls to a remote model with no prices whose host reported no cost, which the figures above count as 0, so the meter shows a floor (`$1.20+`) and says the spend cap cannot see them (TD-5458). `full_reads` says why the provider read again at full price what the chat had sent before (TD-5588). The calls that keep a provider's memory while a turn waits (`keep_prompt_warm`, TD-5596) count in this session's spend and not in the turn's. |
| `boundary_update` | session | The resolved workspace boundary and caps, and where they came from. Additive `config_trust` (TD-5113) is set when the workspace config loosens anything: `state` (`pending`, `trusted` or `declined`), its `sha256`, and each loosened setting with its default. Pending and declined run on packaged defaults. |
| `turn_complete` | session | A finished turn: tokens, cost, tier, duration, and any failure code. A turn a restart cut goes on (`turn_resumed`, TD-5587); one that cannot is sealed once at revive with `failed`, zeros and `error_code: interrupted_by_restart` (TD-5018). A turn whose loop raised ends once with `failed` and `error_code: loop_crashed`, before the `failed` state (TD-5507). A turn that was a job (it wrote a file, worked from a list, or was judged by a done-check) says how it ended in `outcome` (TD-5521): `checked` (its last check passed after the last edit, and none that failed is left), `unchecked` (no check says so), or `needs_you`, with `needs` listing the blocked and open items and the checks that still fail (nothing passed after them), or the goal the agent never wrote (TD-5524), each `{kind, text, reason}`. With `unchecked`, `needs` names each check that has not passed on the work as it is, because it failed and only another one passed after it, or gave no result: a pipe hid its exit code, it was stopped, or it was not found (`kind: unsettled`; beside a blocked or open item it is listed under `needs_you`, and once the review rounds are used up a test, build, lint or type check that failed makes it `needs_you` by itself). When files changed after the last check that passed and nothing else says why, one entry names them (`kind: changed`). A check the last ending named is listed again when this job goes on with it: the message says no job by itself or names the check, the job changes a file the earlier one changed, works on a step of its list, or runs the check. Otherwise it is in `before`, once, and changes no outcome. A step from before the message is read by the same rule: it is the job's own when "continue" or its list takes it up, `left` when the message seems to name it, it is still to do, and the agent, told of it, has not said that the goal is met, and otherwise in `before` (`open` or `blocked`), once, until a "continue". An older approved plan (`left`) and what an earlier job left without a clear end (`unclear`) are in `before` as well, until they are done. `before` may come with a turn that was no job. `not_run` is the line for calls that never ran because no goal was written ("Not run: npm run deploy", TD-5524), also on a turn that was no job, and null otherwise. `kind: short` names a step that stayed done though by the agent's own answer it fell short, with what fell short; it stands beside `unchecked` or `needs_you` and changes neither. `dropped`, a step the agent took off this job, with its reason, changes no outcome either, and comes with any or with none. Two more allow `unchecked` at best: `left`, a step that is open only because a later list left it out, or an approved plan with no step on the list, and `unclear`, when nothing clear was said about the goal, with what the reply named as not done in `text`, or with why no answer came in `reason` when a review of the finished list got none. A turn that was no job, a stopped one, plan mode and older daemons send no outcome; charter runs and Grok turns that change files send outcomes and cards too (TD-5604). A scheduled run whose model stops twice with items open ends this way instead of pausing. `card` (TD-5607) is what a person is shown of all this: one title (`state`), at most one plain sentence (`line`) and how many `more` things there are, `{state, line, more}`. A client shows it and makes nothing of its own from `outcome`, `needs` and `before`; it is null for a turn that has no card, and not there from an older engine. `failure` (TD-5530) says what went wrong when a model call failed: `detail` the sentence for it, `raw` the start of the provider's own reply, `model`, `host`, and `credential`, the stored key the call used. A key store that is locked ends the turn with `keychain_locked`, a model the managed policy does not allow with `managed_by_policy`, and only a key that is not there with `missing_api_key`; a turn on the Grok engine that could not start or was cut off has a `failure` too (TD-5536). None of it is assistant text and the model is never sent it; before TD-5530 the sentence was an `assistant_delta` starting "I encountered an error: " and part of the conversation. A machine peer gets `host` and `credential` empty. With a `card` come (TD-5601) `result`, up to three files that hold what the job made, the one to open first at the front; `changed_count`, how many files the turn changed, commands included, null when nobody can tell; `changed`, the first fifty of them (`path`, `change`); and `turn_id`, the message this ends, for `show_turn_changes`. A turn that "Good enough, stop here" ended has them too, beside `error_code` `stopped`. |
| `turn_retried` | session | The failed last turn runs again (TD-5530, `retry_turn`). It starts a turn as `user_turn` does, with no new message: `turn_id` is the `user_turn` it runs again, and a `turn_complete` ends it. |
| `turn_resumed` | session | TST Desk stopped in the middle of this turn and goes on with it (TD-5587): the same `turn_id`, no new message, and the turn is still open. What the chat showed of an answer that was lost is withdrawn before it (`assistant_retract`, reason `restart`), and a call that was cut has its `tool_result` (`cut_by_restart`: it may have partly run; `not_begun`: it never ran). A card, a question or a plan that was open is asked again under the same `tool_call_id`. A client shows one line with Stop. |
| `provider_retry` | session | A call to the model failed and is tried again after a wait (TD-5530): `attempt` is the try that comes next, `of` how many there are in all (`provider_retry.max_retries` plus the first), `code` the failure's error code. `waiting` is set once those tries are spent and the turn waits for its model server: `failure` (the sentence for it), `since` (when the outage began), `next_try` and `tries` (how often it failed the chat so far, this wait included: the turn and the helpers it waits for count together, so 1 comes once per outage, and that one sends the alert). `attempt` and `of` are then both the number of the next try. It is null for the short wait inside one call. The wait is over with the next model output, a `turn_complete`, or another `provider_retry`. The window shows it as a card in the failure card's place, "Waiting for the model server", with Try now (`retry_turn`) and Stop (`stop_turn`). |
| `tier_state` | session | The active tier, any pinned override, slugs, preset, hosts (TD-1720), plan-mode lock (TD-4603; read-only since TD-5123), the picked `effort`, Fast (`fast`, `fast_available`, `fast_note`; TD-5176) and Ultracode (`ultracode`, `ultracode_available`; TD-5195). An older daemon omits `ultracode_available`, so a window hides the switch; a logged or bridged `tier_state` with effort `ultracode` reads as `max` with `ultracode` on. Native-engine sessions only. Additive `fallbacks` maps a tier that moved to a backup endpoint this turn to the backup's 1-based position in its list; `model_slugs` and `hosts` then name the backup (TD-5120), also in one the daemon sends mid-turn for `set_plan`, `set_tier` or `set_preset` (TD-5161). |
| `chat_permissions` | session | Whether this chat asks before it acts (TD-5586). Sent when it changes, and when a chat is opened that does not ask: a chat with none of these asks. `permissions` is what the person chose for this chat; the computer-wide switch (`setup_state.skip_all_approvals`) and a managed lock stand above it. |
| `asks_waiting` | session | What a chat with "Ask me once, at the end" (`set_permissions` `at_end`) held for the end and the person has yet to answer (TD-5593): the whole list, sent before the `turn_complete` of a turn that changed it, when some of it is answered, and when a chat is opened that has one. An empty list means nothing waits. Each held call got a `tool_result` with `error_code` `ask_held` when it was made; nothing of it ran. Of a `shell` line one entry has only the commands that ask, as `parts` when there are several, and one with `ahead` is a later step that the agent asked for with `ask_ahead`. `answer_held_asks` answers it. |
| `context_compacted` | session | Older turns were compacted to fit the context window. Never silent. Additive `trigger` (`auto` \| `manual` \| `from_here`) and `guidance` say who asked and what to keep (TD-5109). The trigger `inflight_trim` is not compaction: the loop trimmed the middles of this turn's tool results and no message left, so `dropped_messages` counts the results trimmed. The window shows it as a quieter "Trim" row that leads with the results trimmed and the tokens freed (TD-5150). The trigger `clear_stale` is not compaction either: before any turn is compacted, tool results from earlier turns were replaced with a one-line placeholder naming the tool, its target and the size that went (`clear_tool_results` in config.yaml), and no message left, so `dropped_messages` counts the results cleared. The window shows it as the same quiet "Trim" row, previewed "Cleared earlier tool results" (TD-5115). The trigger `size_refusal` is the shrink after the model's host refused the request as too big (HTTP 413, or a 400 naming its window): every image but the newest two and those the model has not answered yet was made smaller in one step, when that was not enough those as well, and then the oldest left the prompt (never the newest two; TD-5480, TD-5556), and/or the session lowered the window it budgets for, and the request was sent again, at most twice in a row; a call that goes through gives a later refusal its own two tries (TD-5465). `dropped_messages` counts the images removed (0 when images were only made smaller or only the window was lowered), and additive `images_shrunk` those made smaller and still sent (TD-5556). The window shows the same quiet row, titled with the images removed, else with the images made smaller, and previewed "The model refused the request as too big" (TD-5456). The trigger `fold` is a long turn's older steps folded into one note with the task list, the latest steps kept word for word (`compaction.fold_at_tokens`); `dropped_messages` counts the messages folded away. The window shows the same quiet row, titled with the messages folded and the tokens freed and previewed "Folded this turn's older steps" (TD-5460). Additive `fallback`: why the summary model wrote no summary, so that the last good one stayed whole with the newest messages under it, shortened; the window titles the row "Summary failed, messages shortened". Null when the summary was written or when `compaction.summary` is `extractive` (TD-5519). Whether recent files came back under the summary does not change the event (TD-5128). |
| `context_usage` | session | The next request's estimated tokens against the tier's window and its compaction point, for the title-bar gauge. Sent before each model call and after a compaction (TD-5109). Additive `model` names the model the figures are for, and `fallback` its 1-based position in the tier's `fallbacks` (0 for the tier's own model): on a backup the window and the calibrated estimate are the backup's (TD-5120). |
| `task_list` | session | The session's whole task list after the native loop's `task_list` tool changed it: items, each with `content`, a `status` of `pending`, `in_progress`, `done`, `blocked` or `dropped`, an optional `check` (the real check for the item) and `note` (what was done or found; the reason for a blocked or dropped item) (TD-5122, TD-5459), `ask` or `waits_for` on a blocked one (a sentence to the person: what they must decide, give or do, or what else it waits for; TD-5607), and, until the model sends the item in a list of its own, `by_app` on one the app added from the comparison with the goal and `kept_open` on one the app opened again after the model had ticked it off, or kept when a later list left it out, headed by an optional `goal` (`request`, `quality`, `check`: the user's request in the model's words, or in the user's own when the app wrote the goal, TD-5524; what top quality means; how it will be checked; TD-5466). The newest one is the list; an empty list clears it. A list the model sends without a step that is still open keeps that step, and the call's result says so: a step leaves only as `done` or `dropped`. A goal the app wrote can come with an empty list. The Plan pane and the task strip above the composer (what the phone shows) read it. Logged again as soon as the log window rotates the last one out, and on attach if it is missing, so a restart and a late window always find it. Additive `rules`: what the user said once and holds for the whole chat, each in their own words and never shortened (TD-5597). The agent files them with `task_list` and every request ends with them; a new job keeps them. `lifted`: those that hold no longer, with `now` when the user worded one anew (`edit_rule`) and `by_agent` when the agent lifted it. Both absent when there are none. |
| `todo_loop` | session | The todo loop acted on the model's task list (TD-5459). `kind`: `list_asked` (work began with no list, so the model was asked for one), `sent_back` (the model ended the turn with `open_items` still pending or in progress and was sent back to `next_item`, or was asked by name about the steps the app keeps open, or that were blocked before the user wrote), `review_started` (every item was done or blocked, so review round `round` began), `review_clean` (that round changed nothing and its last check passed, so the turn ends), `review_failed` (it changed nothing and a check, named in `check`, failed with nothing passed after it), `review_unchecked` (no check gave a clear result in it: none ran to its end, its exit code was another command's, or the one named in `check` has not passed although another did), `review_limit` (round `round` was the last `loop.review_rounds` allows, and it changed the work or left `open_items`; a command line that ran in an earlier round is no change), each of these four naming the items left blocked in `blocked_items` (TD-5520), all five with how many rounds there can be in `round_limit` (TD-5522), `older_asked` (the turn only answered while `open_items` were still open from before its message, or an approved plan was, or a job had left something without a clear end, so the model was asked whether the message wants that work; `about` marks what the question named, and the same is not asked about twice, unless a message names a step of it; a client shows neither the question nor the "Not asked for" that answers it, which an `assistant_retract` withdraws), `compared` (the turn worked without a list of its own, so its end is compared with the request without a review round; a client shows no line for it), `promise_asked` (the turn changed nothing and its reply ends with what the agent will do next, so the model was asked once to do it now, if the message asks for it, or it ends in words while a call had come back unrun for want of a goal; a client shows neither the question nor the "Nothing to do now" that answers it), `advice_asked` (the job is still not right before its last review round, when the model gives up earlier while a check fails, or when it ended twice with items open, so the app asked the setup's stronger model, named in `model`, once a turn), `advice_given` (its answer is in `advice` and goes to the working model with the next round or the open item), `advice_failed` (it gave none), `paused` (only in chats from before TD-5580: the model ended twice with items open and no tool call in between, and the turn waited for Resume; it ends now, and its ending names the items), `goal_set` or `goal_changed` (the model wrote or changed the goal heading its list, carried in `goal`, so a goal never changes unseen; TD-5466). On `goal_set`, `by_app` is true when the model wrote none and the app wrote it from the user's own message (TD-5524). `asks_goal` is true once a note of the turn has asked for the line that says how the goal stands: a report and `tst run` leave that line out of the replies after it. `result` (TD-5601), only on the first `review_started` and once a job, names up to three files that hold the job's first version: "A first version is ready: index.html. It is still being checked." A path is as the project has it, a full one for a file outside the project; empty when the job made no file. The window shows each as one line on the reply. Not emitted for plan mode or delegate children. |
| `goal_check` | session | The model answered whether its work brought the project closer to its goal (TD-5466). `scope` is `step` (after a step that changed the work: a write, an edit, a delegate, or a shell command the read-only list does not cover), `item` (after it marked items done, named in `item`) or `goal` (the whole work, before the turn ends). `answer` is `closer` (for an item: it does its own part of the goal; for the goal: it is met), `not_closer`, `not_sure`, `needs_user` (only for the goal: the rest cannot be done without the person; with `waits` it comes without them, TD-5607), or `unanswered` (asked again twice with no answer). `reason` is the model's why; for the goal it is what is missing, or what a reply that called the goal met named as not done. `left`, for the goal, is what the chat's jobs have left missing without a clear end, until a question that named it is answered with "Goal: met". An item that is `not_closer` or `not_sure` is reopened, or, with `kept`, left as done because no change was seen since it was last reopened; one answer about several items logs one event for those reopened and one for those left. A `not_sure` step waits for its check, or, with `kept`, is left as it is because no change was seen since the last not sure. A `not_closer` step is undone unless `kept`: what its calls changed, commands too, goes back from the chat's undo (TD-5478, TD-5585). `undone` lists the files put back, `undo_note` says why nothing was, or what was not (a file that something else changed too, or what commands changed in a folder too large to look through). The window shows each as one line on the reply. Only under `loop.enforcement: enforce`. |
| `shell_jobs` | session | The session's background shell jobs after any of them changed (TD-5137): each with `job_id`, `command`, a `status` of `running`, `exited` (with `exit_code`), `stopped` (by `shell_stop`, or killed because the session ended) or `lost` (the daemon restarted while it ran), and `started_at` / `ended_at` in Unix seconds. The newest one is the list. The daemon owns the jobs; the Plan pane lists them. Logged when a job starts (`shell` with `background: true`, or a command that outlives its time), exits, or is stopped, and on revive when the old daemon's jobs are marked `lost`. |
| `turn_wait` | session | The running turn waits, or was woken (TD-5602). `waiting` is what it waits for: a background command (`job_id`, `command`), a `file`, a time (`until`, Unix seconds) or the first of them, and `why` in the agent's words; no model call runs meanwhile, and `end_wait` ends it early. `waiting` null says that the agent goes on, and `woken_by` what woke it: `job` (the command ended), `file` (it is there, or has changed), `time`, `message` (the person wrote), `go_on` (`end_wait`) or `stop`. Also logged with `job` when a turn that did not wait hears of a command that ended. The newest one is the truth; a `turn_complete` after it ends the wait too. |
| `worktree_state` | session | The session's git worktree changed: made, set up, or closed (TD-5126). `worktree` is the state now (`branch`, `path`, `main_dirty`, `setup`, `setup_note`), null once the session works in the folder it was opened on; `note` says what happened in a sentence (a setup failure, a merge, or why no worktree could be made). The window refreshes the session list on it. |
| `stop_check` | session | The done-check ran because the model ended an interactive turn (TD-5124): the workspace's `stop_check.checks` and the session's `/goal`, each item with its `source` (`workspace` or `goal`), `via` (`shell` or `worker`), `passed`, `decided` and a capped `detail`. `outcome` is `passed` (the turn ends), `retry` (the failure went back to the model as a user message and the turn goes on; `attempt` counts from 1), `failed` (still failing after `max_retries` tries: the turn ends with `turn_complete.error_code` `stop_check_failed`) or `unchecked` (no item failed but one could not be judged, such as a declined command, so the turn ends and nothing went back; when one item failed and another could not be judged, the failure decides and only it goes back). A `$` check's command also logs its own `tool_call` and `tool_result`. The window shows the check on the assistant's reply. Not emitted for unattended runs, which poll their charter's definition of done, delegate children, or a turn that ends while read-only plan mode (TD-5123) is on. |
| `hook_run` | session | One hook ran (TD-5134): `hook_id` (`<source>:<event>:<n>`), `source` (`user` or `workspace`), `event` (`session_start`, `user_prompt`, `before_tool`, `after_tool`, `stop`), `command`, `result` (`ok`, `context`, `block`, `ask`, `error`, `timeout`), `exit_code`, `reason`, `context`, the start of its `output`, `duration_ms`, and the `tool_name` and `tool_call_id` for a tool hook. The audit writer stores every one in `hook_runs`. |
| `hooks_state` | connection | Response to `get_hooks`: each active hook with its command, `timeout_seconds`, `tools` globs and `last` run, plus the workspace config's trust state and why a workspace `hooks` block was set aside. |
| `session_goal` | session | The session's goal after `/goal <statement>` set it (`change: set`), `/goal clear` cleared it (`cleared`) or a passing done-check met it (`met`); `goal` is `null` once cleared (TD-5124). The newest one is the goal: a restart restores it, and the daemon logs it again when the log window rotates it out or an attach finds it missing. |
| `steering_reloaded` | session | Steering files were re-resolved after a detected change. |
| `rule_activated` | session | A path-scoped rule entered the prompt because a matching file was touched. |
| `steering_written` | session | The agent wrote a skill, a helper's definition, a command or a memory file of the project, whichever tool it used (TD-5579). Such a file loads in later chats of the project, so the chat names it, with a way to open it. Nothing was held back or asked. At most 20 `files` are named; `more` counts the rest. |
| `tier_switched` | session | The active tier was overridden, naming the previous tier. |
| `model_fallback` | session | A tier's endpoint failed after its retry budget (`reason`: a refused or dropped connection, 5xx, rate limit, timeout or stalled stream; `stream_interrupted` for a reply the endpoint cut off partway by dropping or with an in-band 429 or 5xx), or its account is out of credit (`insufficient_credits` or `quota_exhausted`; no retry first), and the same request went to the next backup in the tier's `fallbacks`: `from_model`/`from_host` to `to_model`/`to_host`, `fallback` its 1-based position (TD-5120). Text the failed call showed was withdrawn first (`assistant_retract`). Later calls in the turn stay on the backup; the next turn starts on the tier's own model. For an account out of credit the chat shows the move as a line on the reply. |
| `instruction_stack` | session | The resolved steering stack: sources, tokens, imports, cache state, and skills (TD-4502), each with the frontmatter keys it ignored and whether only `/name` loads it (TD-5107). |
| `instruction_files` | connection | The workspace's Instructions column: root steering plus `.tst/rules/*` (TD-2802). |
| `command_list` | connection | The workspace's slash commands: name, description, source, body (TD-4501). |
| `context_pins` | connection | The workspace's Context column: pinned files and folders (TD-2804). |
| `session_search_results` | connection | Reply to `search_sessions` (TD-5129): at most one hit per session, best first, each with `session_id`, `turn` (the 1-based user turn), `role` (`user` or `assistant`) and a `snippet` around the match. `query` echoes the request so a window that typed on drops a stale reply. `available` is false when the index could not be opened; the rail then filters on titles alone. |
| `memory_files` | connection | The workspace's Memory column: `.tst/memory/*.md` with contents (TD-2601). |
| `charter` | connection | The workspace's Charter column: parsed §12.4 fields, or absent (TD-4002). |
| `autonomy_start` | connection | Reply to `start_autonomy`: signed, ready, optional `session_id` of the daemon-owned run, or the refusal (TD-4003, TD-4101). |
| `autonomy_summary` | session | Unattended-run wrap-up: stop reason, turns, spend, refusals (TD-4303), and `steering_proposals`, the steering edits the run proposed that wait for the user (TD-5140). |
| `memory_proposal` | session | Distill produced file diffs the user must accept, edit, or reject (TD-2401). |
| `memory_proposal_decision` | session | The proposal of that id is decided, so its card does not come back with the log (TD-5574, TD-5581): the user's `saved`, `edited` (saved with the user's changes) or `dismissed`, or the daemon's `expired`, for one that nothing can accept any more when the user decides it (nothing written). What was written is not in it. One without a decision is still open, also after a restart. An older chat's log has none. |
| `steering_proposal` | session | The agent proposed a steering edit with `propose_steering_edit`; nothing is written until the user decides (TD-5140). Shaped like `memory_proposal`: a proposal id, then action (`create` or `replace`), path, diff, before and after per file. `replaces` names a stale proposal this fresh diff supersedes; `autonomy` marks one an unattended run parked for its summary. Only emitted when the event's secret scrub leaves it unchanged, so the card shows exactly what Accept writes. |
| `schedule_proposal` | session | The agent proposed a scheduled job with `schedule_propose`; nothing is scheduled. Carries `proposal_id`, the whole `instruction`, `cadence` or `next_run`, `timezone`, `next_runs` (the next few times, UTC) and `workspace`, which is the proposing session's project and never the model's choice. Without a zone from the model, `timezone` is the one the person's last message was sent from (TD-5534). Only the person's Save creates the job, by sending `save_job` with `proposal_id` and `proposal_session_id`; the daemon then marks the job `origin: agent` itself, and such a job does not run under skip-all (TD-5263). With `job_id` it changes that job of the same project instead (TD-5602): the fields are the job as it would be, `was` is the job as it is, `paused` whether it would be paused, and `asks_again` that its `permissions` go from `free` back to `ask`, because the agent gives it other work. `stop` pauses it and changes nothing else; `instruction` is empty then, and `was` has it. Save is the same message, without an `id`. |
| `schedule_proposal_decision` | session | How a schedule proposal ended: `saved` (with `job_id`), `dismissed`, or `expired` when a restart dropped it (TD-5263). |
| `worker_jobs` | session | The session's background `delegate` workers after any changed (TD-5299): each with `worker_id` (`w-N`), `label`, `kind`, `agent`, `task` (cut to 300), a `state` of `queued`, `running`, `awaiting_approval`, `done`, `failed`, `stopped` (with why in `stopped`) or `interrupted` (a restart ended it), `calls`, `cost_usd`, `branch` and `worktree_path` when it has its own worktree, `last_step`, and `started_at` / `ended_at`. The newest one is the list; progress ticks are at most one a second per worker. A worker belongs to the turn that started it. |
| `worker_result` | session | A background worker settled (TD-5299): its `state`, `summary`, `branch`, `stopped`, and the `transcript` of its steps for the window. The parent model gets the summary as a note; the steps never reach it. |
| `worker_run_started` | session | A `delegate` or `workflow` call started a child's run (TD-5423): its `worker_id` and the starting call's `parent_call_id`. Logged once per run, at spawn, while that call is being dispatched (for a background worker too), before any event of the run; so the call is the one waiting under that id. Activity nests the run under it, and the audit writer records the run on that call's own row (`spawned_runs`); when two calls wait under the id (one reply naming two calls alike) neither does, and the run stands alone. |
| `steering_decision` | session | The decision on a steering proposal, with its diff (TD-5140): the user's `accepted`, `edited` (the diff is what was written) or `rejected`, or the daemon's `expired`, logged when it restores a session whose proposal a restart dropped (nothing written). |
| `session_list` | connection | The current session list. Each row carries the catalog `preset` (TD-1721). `busy` is a turn in flight, or an unattended run between two of its turns, while it checks its goal (TD-5603); `state: running` is loop liveness (TD-1714, TD-1720). Each row carries `machine`: null for this computer, else the `mch_` id of the paired computer it lives on, whose rows use bridged ids. Only viewers get other computers' rows (TD-5015). `worktree` is the git worktree the session works in (`branch`, `path`, `main_dirty`, `setup`, `setup_note`), null in the folder itself; `workspace_path` stays the folder it was opened on, so the rail groups the row with its project (TD-5126). `attention` is why the chat stands on top of the list (TD-5523): `waiting` while it is parked on an approval, a question, a plan or a pause, `failed`, `cut_off` or `needs_you` (that `outcome`, TD-5521) for how its last turn ended, null for nothing. Those three are kept in `sessions.json` until the chat is opened (an `attach` from the first event) or runs again, and after a restart a turn that never ended and does not go on (TD-5587) reads as `cut_off` from the tail of its log, before any chat is opened. `ended` is the same for a chat that was opened, and `stopped` for a turn the person stopped, until it runs again (TD-5522): the mark is gone, and the row's word stays true. `card` is the title of the card that turn ended with (TD-5607), and the word to show for a job. `waiting_for_server` is true while the turn waits for its model server and goes on by itself: the row says "Waiting for the model server", and it is no `attention`. When a mark or that wait comes or goes the windows get the list without asking. |
| `policy_rules` | connection | The workspace's saved policy rules. An `auto` rule with no wildcard carries `exact`, the one text its `args` matches (`app/[[]id]/page.tsx` → `app/[id]/page.tsx`; for `shell`, the command segment once wrappers such as `timeout 60` are stripped). `exact` is null for a glob, and for every `ask` and `never` rule, which also match in another case (TD-5149, TD-5158). |
| `setup_state` | connection | Onboarding state, and the ack for `set_api_key` / `set_preset` / `set_engine` / `set_tier_slug` / `refresh_model_cards` / `set_skip_all_approvals` / `set_load_global_memory` / `set_coworker` / `set_awake_on_battery` / `set_closed_space` / `set_voice` / `set_cu_indicators` / `set_workspace_pin` / `set_remote_attach` / `rotate_remote_token` / `cancel_pairing` / `remove_remote_device` / `set_mcp_server` / `delete_mcp_server` / `set_mcp_secret` / `delete_mcp_secret` / `set_phone_permission` / `set_judgments` / `set_email_notify`. `in_reply_to` names the Settings form it answers and is null when it was pushed because something else changed: a key that replaces a stored one looks stored either way (TD-5537). `remote_bind` is the bound Tailscale address, never a token. `remote_devices` lists paired devices (id, name, paired_at, last_seen, connected), never a key or its hash (TD-5014), and whether each holds full trust and since when (`full_trust`, `full_trust_since`, TD-5441); `device_trust_newer` says device-trust.yaml is a newer version's. `this_device_full_trust` is set in a paired device's own reply (and in the `setup_state` pushed to it when its trust changes) to whether it holds full trust; a frame sent to every phone at once leaves it out, and the window reads `false`. `tier_cards` is the active preset's stored prices and limits per tier with the last card refresh's outcome (TD-5185). Carries `engine`, `grok_available`, `grok_binary`, `voice_enabled`, and `voice_has_endpoint`. `mcp_servers` is the listed MCP servers (id, transport, command, url, enabled, and `env` / `headers` as name, source, entry and stored presence, TD-5110) — never a secret or a literal value. `speech_enabled` / `speech_ready` are hold-to-talk flags (TD-4701); the speech URL never appears. `judgments_*` echoes the judgment-seam toggles (TD-708 dev). A remote peer (a phone or another computer) gets it without `remote_devices`, `remote_bind` and `remote_port` (TD-5015). `phone_permissions` lists every phone permission as `{enabled, expires_at}`, with an expired grant reading as off; a phone gets it too, so its pages can say why a control is unavailable (TD-5279). `email` is the mail form (enabled, method, host, port, security, username, from_address, password_stored) for TD-3820, TD-4853, and TD-4854; the password never appears. `github` is the connector snapshot (enabled, connected, phase, user code, verification URL, login, message) for TD-4852; tokens and the device code never appear. `microsoft` is the sign-in snapshot (enabled, connected, phase, account, message) for TD-4853; tokens and the authorization code never appear. `google` is the sign-in snapshot (enabled, connected, phase, account, message, client_secret_stored) for TD-4854; the secret, the tokens, and the authorization code never appear. `alert_channels` names the channels an alert would leave on now (`slack`, `ntfy`, `discord`, `telegram`, `email`); empty means none, and an engine that leaves the field out has not said (TD-5507). |
| `pairing_code` | connection | Reply to `start_pairing`: the code (and `ABCD-2345` display form), host, port, desktop name, the `tstdesk://pair` link, a QR of it as standalone SVG, and when it expires (TD-5014). |
| `pairing_completed` | connection | A phone redeemed the code. Carries that device's summary (never its key). Sent to the computer's own loopback windows only (TD-5014). |
| `phone_change` | connection | A paired phone used a phone permission: `device_name`, `capability` and a one-sentence `summary` (for an MCP server the command or address; for a value its name, never the value). Sent to the computer's own loopback windows only, each time (TD-5279). |
| `store_recovered` | connection | `sessions.json`, `scheduler/jobs.json` or `audit.db` could not be read at start (ERR2B-04, ERR2B-06), or `sessions.json` was gone: `store` (`sessions`, `jobs` or `audit`), `kept_as` (the damaged file's new name beside it, never written again; empty for a `sessions.json` that was gone, TD-5568), `from_backup` (rows read back from `<name>.bak`, which every save keeps) `rebuilt` (chats rebuilt from their own `sessions/<id>/` folders) and `memory_only` (the audit log could not be opened at all, so this run keeps it in memory). A small file is told the same way (TD-5569): the `stars`, `pins`, folder `trust`, a `project_pins` file, a chat's `queue`, `chat_files` or `grok` conversation, the job `templates`, the `phone_key` or a `setting`. It starts anew, and `kept_as` is its path in the data folder, for `project_pins` the whole path. So are the paired `phones` and `computers`, a chat's `conversation` (made again from its log, see `chat_recovered`) and its `earlier` messages, those from before its log (TD-5574). Sent to each of the computer's own windows when it connects, for as long as the daemon runs, and to the open ones when a file is found damaged later; Doctor shows a `store:<name>` row too. |
| `event_unreadable` | session | A line of a chat's saved `events.jsonl` could not be read, or names an event this build does not know (ERR2B-05). Made on load at the seq that line held, so a replay has no hole; `kind` is the event's type when the line still names one, else empty. The window says so once per chat. |
| `chat_recovered` | session | One of a chat's two files could not be read, and the chat goes on with what the other one has (TD-5574). `lost` says which: `conversation` (what the model knows of the chat; made again from the log, so results of older steps may be shortened and pictures are gone) or `log` (what a window shows; it was empty, and what the conversation has comes as `conversation_history`). `kept_as` is the damaged file's new name in the chat's folder, empty when it was gone. `gaps` (TD-5605): messages from before an edit may be missing, too. Session-scoped, in the log, once per loss; the window shows it as a line of the chat. |
| `phone_permission_lapsed` | connection | A timed phone permission ran out: `capability`, `label` (its Settings name) and `expired_at`. Sent once per grant when the daemon's expiry timer fires, to the computer's own windows only, never a phone or another computer; a grant switched off by hand sends none. The policy already refuses at the expiry instant; this is how the computer is told (TD-5302). |
| `mcp_import_preview` | connection | Reply to `preview_mcp_import`: per server its proposed `id`, `transport`, `command` or `url`, `off_box`, `exists`, `refused` (why it cannot be imported), `not_imported` keys, `notes`, and per value its `name`, `target` and `disposition` (`keychain`, `literal`, `needs_input`). Never a value. `error` is set when the text could not be read, with a position and not the text (TD-5253). |
| `machine_list` | connection | The paired computers: id, name, host, port, `status` (`connected`, `connecting`, `unreachable`, `refused`, `locked`, `outdated`), last seen, paired at, `same_computer` for a self-pair, and a `detail` line. Never a key. The reply to the four machine verbs, and pushed to viewers when one changes; never sent to a machine peer (TD-5015). |
| `drain_result` | connection | Reply to `drain`, to that connection only: `drained` (no turn open at all), the session ids still `running`, `paused` for the person (a cap, TD-5155) or in `awaiting_approval` (ids only), and `hold_until` (null once released) (TD-5023). Only `running` turns can finish by themselves; `tst drain` exits 0 when none is left unless `--strict`. |
| `alerts` | connection | Everything that is open for a paired phone, on its alert connection only (TD-5599): the approvals, questions and plans that wait, the chats that are paused or wait for their model server, and each chat's newest ending that this phone has not named in `alert_seen`. Sent once, after `hello_ack` and any `alert_over` the phone may have missed; when the engine has just started, as soon as it has looked which chats go on. An alert with `open` that the phone shows and this list does not name is over. One without it is news, and the list ends none. |
| `alert` | connection | One new alert, on a paired phone's alert connection only (TD-5599): `kind` (`needs_you`, `failed`, `ended`, `first_version`), the title and one sentence, the chat and its name, the parked call it waits for, whether Approve and Deny may stand on it, and whether it tells of something that still is so (`open`). The phone answers with plain `approve` and `deny`, on the same connection. |
| `alert_over` | connection | An alert is over, on a paired phone's alert connection only (TD-5599): `how` is `approved`, `denied`, or `over` for one that nobody answered (stopped, timed out, the chat is gone) or that waits no longer. `text` says it in one sentence, for a phone whose own press came too late. |
| `api_key_validated` | connection | The result of a key probe. `credential` echoes the request's, so Settings → API keys shows the verdict on that key's row; null when the request named none (TD-5200). Sent within 20 s (`KEY_TEST_LIMIT_S`): a server that has not answered by then is reported as no answer. Replies come in request order, and the window ties each verdict to its request by that order, which also places an older daemon's unnamed verdict. Never carries the key. |
| `endpoint_models` | connection | A server's model list for "Add a model", or why it could not be read. Never carries the key. |
| `local_servers` | connection | The servers on this computer that answered `scan_local_servers` with models, in config order, and every URL asked. |
| `model_tested` | connection | The result of `test_model`: the reply, or what went wrong. `left_out` lists the settings the model's server refused, which are no longer sent to it. `window` is what Ollama says the model holds, what TST Desk changed to raise it, and, when it is too small, a warning with the steps that fix it; null for a server that does not say. |
| `preset_readiness` | connection | Reply to `check_presets` (TD-5240): one row per catalog preset with `status` (`ready`, `no_key`, `server_down` or `no_grok`) and one sentence of `detail` for the picker's row. The detail names a key by its display name and a server by host and port only. |
| `preset_roles` | connection | Reply to `get_preset_roles` (TD-5241): for preset `preset`, the four maps `setup_state` carries for the active one: `tier_slugs`, `tier_credentials`, `tier_loopback` and `tier_cards`. All empty for a preset with no tiers (TD-5239). Never a key's value. |
| `config_editor` | connection | Reply to `get_config_editor` and `restore_last_good_config`, and the ack of each config edit (TD-5203). `defs` (every config model and its fields: kind, bounds, choices, default, description, unit) and `defaults` (reset values by JSON-encoded path) come on those two replies only; an edit's ack leaves both empty. `loaded_changes`: changes made to the file outside the app were loaded for this answer (TD-5536). `values` is the effective config with each `secrets` map's values replaced by where they live (`keychain` or `config`), never the value, and a password in a URL masked. `set_paths` lists every key path the file sets, and `locked_paths` each one it writes through a YAML anchor, alias or merge (those, and the keys under them, are edited in the file by hand); `version` identifies its bytes; `edit` names the edit acknowledged. |
| `config_value_rejected` | connection | A config edit that was not written: `code` (`invalid`, `not_editable`, `secret`, `stale`, `not_found`, `write_failed`) and a message for the field at `path`, never echoing the value. The file is untouched (TD-5203). |
| `diagnostics_report` | connection | Doctor results: one row per check, with a fix when it failed. The `skills` row names each skill's ignored frontmatter keys (TD-5107). The `closed_space` row is the closed-off space's backend and level, probed afresh: `ok` full, `warn` partial with its gaps, `skip` when it cannot run here (TD-5294). The `audit` row is the audit log's chain check (TD-5420): `ok` intact with the key in the OS keychain, `warn` when the key is the data folder's `audit.key` ("integrity key not in the OS keychain") or writes are waiting to be retried, `fail` naming the first bad table and row, when rows are unsigned or could not be checked (their key is not here, or `audit.db` could not be read for the check, as when another program holds it locked: they cannot be vouched for), when writes were lost, or when an `audit.db` was set aside because its structure changed or SQLite could not read it (naming each kept file, until `audit.tampered.json` is deleted). |
| `usage_report` | connection | The rollups `get_usage` asked for, bucketed and broken out by tier (TD-1706). |
| `folder_trust_local` | connection | The folder trust card's own text, for this computer's window only (TD-5401): each file's raw text, unmasked (audit of 0.5.12), and `marks` where it has a value the log redactor would mask. Trust (`decide_folder_trust`) is accepted only from a window that asked for it with the `local_card` hello feature. Written straight to a loopback window's connection after the card's `boundary_update`; never logged, saved, or sent to a phone, another computer or a model. |
| `replay_events` | session | A stretch of an attach's replay in one message (TD-5578), to a hello with `"replay_events"`: `events` in the log's order, each as the log has it, except that pieces of one text that follow each other (an answer's, its thinking's, a command's output) are one event with the whole text, the first piece's `ts` and the last one's `seq`. So an event stands for every number after the one before it, and the message for all from `first_seq` to `seq`. Any other client gets each event by itself. |
| `replay_done` | session | An attach's replay is over and what follows is live (TD-5411); `seq` is the last event replayed. Written straight to an attaching connection that asked for it with the `replay_done` hello feature, never logged. The window announces "Reply ready" to a screen reader only for a turn that ends after it. `message_ids: true` says the daemon that owns the session knows message ids, which `hello_ack` can say only for the hub (TD-5508). |
| `user_message_accepted` | connection | The `user_message` with this `message_id` is saved, now or earlier (TD-5508). Written straight to the connection that sent it, never logged: the `user_turn` and `queued_messages` rows of a replay carry the same id, so a client that missed this one finds out there or by sending the message again. The window keeps each message it sends in browser storage until one of the three names its id, and sends it again with that id after a reconnect. A daemon that does not know ids sends none of this, so the window sends it nothing twice: a message whose turn never began goes back to the composer. |
| `data_backup_plan` | connection | Where the backup would go, its size, the free space there, and which version wrote the data (TD-5399). |
| `data_backup_done` | connection | The backup's result: `ok`, where it went, files and bytes copied, and why it failed (TD-5399). |
| `undo_size` | connection | What undo takes on the disk for all projects together, and with `freed_bytes` how much `free_up_undo` just gave back (TD-5585). |
| `server_reached` | connection | The port that leads to the server `reach_server` asked for (TD-5592). `at` is null when the chat has no server of that port in a closed-off space: then the port as it is. |
| `usage_exported` | connection | Where `export_usage` wrote, and how many rows (TD-1706). |
| `audit_rows` | connection | One page of `get_audit_rows`, newest first by (time, file, kind, id): `rows`, `next_cursor` (none on the last page), the request's `cursor` echoed, the files read (`sources`) and, on the first page only, `chain`: the hash chain check (`ok`, `broken` with `first_bad`, `unsigned`, `unchecked`) in Doctor's words, with `checked_sources` (audit.db) and `unchecked_sources` (every other file the rows came from; with any, never `ok`) (TD-5421). Each row: `source`, `kind` (`tool_call`, `approval`, `decision`, `judgment`, `hook_run`, `network_egress`, `model_call`), `id`, `ts`, `session_id`, `tool`, `decision_class`, `decision` (the outcome), `allowed_by` (the shell allow list entries that let a tool call run), `approval_outcome`, `approver_kind`, `approver` and `approval_ts` (a tool call's approval, the newest in its file written with that call and naming its row, or an approval row's own), `tool_call_id`, `summary` and `detail` (the table's other columns). Long text is cut at 2,000 characters, saying how much more there is; the export holds it whole. |
| `audit_exported` | connection | Where `export_audit` wrote, how many rows, and the chain check its header carries (TD-5421). |
| `support_bundle_plan` | connection | What `plan_support_bundle` built: `plan_id` and each entry's `name` in the zip, `what` it is, and `size_bytes` (TD-5425). |
| `support_bundle_saved` | connection | Where `save_support_bundle` wrote the zip, and its size (TD-5425). |
| `log_trimmed` | connection | Attach asked for a seq the on-disk window dropped. Replay continues from `earliest_seq` (TD-2901). |
| `conversation_history` | connection | After `log_trimmed`, to a hello with `"history"`: the saved conversation's messages from before the window (user, assistant with its tool calls but not their results, compaction summaries), each string redacted and then capped, image bytes never sent; `user_turns` numbers the window's turns from the session's start, `null` with no messages when the two could not be lined up (TD-5201). When `truncated`, additive `older` is what `load_history` gives the messages before these for, and a message with a cut text has such a key in `whole` (TD-5597). |
| `history_part` | connection | Answers `load_history` (TD-5597): the messages that come right before the ones the window has, as in `conversation_history`, or the one whose text was cut, whole. `part` is the key that was asked for. `older` asks for what comes before these, absent when there is nothing more; `truncated` says that the chat had more, also when an older version threw it away. Connection-scoped, never logged. |
| `artifact_ready` | session | An artifact was recorded for this session (TD-3201; `kind: "sent_file"` with name, size, sha256, caption and tool call id for a sent file, TD-5143). |
| `artifact_list` | connection | The artifacts `list_artifacts` asked for. |
| `artifact` | connection | Metadata and path for `open_artifact`. Bytes stay on disk. |
| `artifact_chunk` | connection | Bytes for `read_artifact_chunk` as base64, with the file's size and sha256, or a per-request `error_code`. Never logged; exempt from the wire scrub. |
| `ping` | — | Application-level liveness. Belongs to no session; advances nothing. |
| `error` | session | A typed error, usually in response to a bad message. One from another computer without a session id carries `machine` and a message starting "On <name>: " (TD-5015). A hub refusing a forwarded message sets `in_reply_to` to that message's type, so a download claims only its own refusals (TD-5144). A refused `steering_accept`, `steering_edit` or `steering_reject` also carries `proposal_id`, so the refusal lands on the card it is about (TD-5158). A refused `user_message` that carried a `message_id` gets it back (TD-5508). A refused form (a scheduled job or template, an API key, an MCP server or its value, the email settings, a model's name or window size, the budget) names itself in `in_reply_to` and, when a field is at fault, carries `fields`: `{field: reason}` in plain words, never the value typed (TD-5537). `session_not_found` and `no_pending_approval` carry the `session_id`, and the `tool_call_id` when an answer to a call was refused, so a phone knows which of its presses came too late (TD-5599). Sent straight to one client, as most are, it has no `seq`: `ErrorReply` in `protocol.schema.json` (TD-5566). |
| `screen_frame` | session | A computer-use screenshot (browser or desktop) was written to the session dir (TD-1710, TD-3401). Path, not bytes. |
| `cu_kill_state` | connection | Process-wide computer-use kill-switch. Seq is fixed at 1 and it is not written to a session log (TD-3404). `killed=true` clears Screen-pane glow and cursor (TD-3402). |
| `cu_session` | session | Computer-use episode open/close (TD-3407). `active=true` on the first `desktop_*` / `browser_*` tool of a turn; `false` on turn end, cancel, or kill-switch. The real-display ring and Screen-pane glow follow this tag. |
| `focus_window` | connection | A `cu_session` closed and no other session still actuates — bring the local window forward (TD-4832). Live-only: never written to a session log, so attach replay cannot re-trigger it. The host shows, unminimizes, and focuses the window; a browser viewer no-ops; activation failures never fail the turn. Sent to loopback connections only (TD-5015). |
| `agent_browser_first_use` | connection | The agent opened its first page in the person's own Chrome, Edge, Chromium or Brave (TD-5591). The window says so in one line, once on this computer. Live-only, sent to loopback connections. |
| `design_hit` | connection | Reply to `design_hit_test`: xpath, role, attributes, box, styles (TD-3403 / TD-3406). Not in the session log. |
| `cu_permissions` | connection | macOS Screen Recording / Accessibility plus System Settings deep links (TD-3302), Windows UIPI / secure-desktop integrity (TD-3303), or Linux X11 no-gate / Wayland session limits (TD-2001). |
| `job_list` | connection | The jobs `list_jobs` / `save_job` / `delete_job` / `run_job` asked for, and a push when a run starts and when it finishes. Each job may name a pinned `preset` and `engine`. `grace` is seconds or null. `retries` is extra tries, `retry_delay` is seconds or null, and `attempt` is tries already used this slot (above 0, a window notice waits). `last_status` may be `missed` or `waiting` (parked on an approval card). `last_outcome` says how the job of an `ok` run ended, as `outcome` on `turn_complete` does, and is null when its turn was no job (TD-5521). `last_card` is the title of the card that run ended with (TD-5607), and the word to show. `running` is true while a turn is in flight, and `stopping` is true from `stop_job` until that turn has ended. `restorable` lists the ids of deleted jobs `restore_job` can bring back (TD-5533). `saved` is the id of the job on the direct reply to its `save_job`, and null on any other list (TD-5537). `then` is the follow-on job's id, or null. `max_run` is seconds or null (null uses `scheduler.max_run_seconds`) (TD-3805, TD-3809, TD-3812, TD-3813, TD-3814, TD-3815, TD-3817, TD-3819). These pushes go to viewers only, never to a machine peer (TD-5015). |
| `code_feed` | connection | The Code feed: `cards` from `cards/*.json` and the newest 200 `events` from `events.jsonl` (newest first) in `code_feed.folder`, plus `problems` for files that could not be read. The reply to `get_code_feed`, and pushed to viewers within about 2 s of a change in the folder. On a hub, a paired computer's copy carries `machine` and `machine_name`, refreshed every 30 s; `unsupported` says that computer's TST Desk has no Code feed. Seq is fixed at 1 (TD-5440). |
| `job_runs` | connection | Reply to `list_job_runs`: that job's runs, newest first. `scheduled_for` is null for Run now. `status` may be `missed` for a slot skipped for lateness, or `waiting` for a run parked on an approval card (that line is updated in place when the turn finishes). `outcome` is as `last_outcome` on a job (TD-5521), and `card` as `last_card` (TD-5607). `attempt` and `attempts` are set when the job retries. `trigger` may be `chained`, and `note` names the parent job (TD-3811, TD-3813, TD-3814, TD-3815, TD-3817). |
| `job_draft` | connection | Reply to `parse_job`: draft fields or a typed refusal. Not saved (TD-3803). |
| `job_templates` | connection | Reply to `list_job_templates`, `save_job_template`, and `delete_job_template`. Built-ins first. `cadence` is the phrase, not cron. `next_run` may be an ISO instant or `tomorrow at H:MM`. `max_run` is seconds or null. Seq is fixed at 1 (TD-3816, TD-3819). |
| `session_job_source` | connection | Reply to `get_session_job_source`: workspace, preset, engine, and instruction for one chat. Seq is fixed at 1. Does not save a job (TD-3816). |
| `read_aloud_state` | connection | The read-aloud voice (TD-5509): `status` (`absent`, `downloading`, `ready`, `unavailable`), `total_bytes`, `received_bytes`, and `detail` when the last download failed or there is nothing to offer. `setup_state` carries the same object as `read_aloud`. Seq is fixed at 1. |
| `read_aloud_audio` | connection | Reply to `read_aloud`: the request's `id`, `ok`, `audio_b64` (a mono 16-bit WAV, empty when the text had nothing to say), and `detail` on failure (TD-5509). Seq is fixed at 1. |
| `email_test_result` | connection | Reply to `test_email`: `ok`, and on failure `error_class` plus `message`. The password and the message body are not included (TD-3820). |
| `github_status` | connection | GitHub connector snapshot (TD-4852). `phase` is `off`, `idle`, `pending`, `connected`, `expired`, `denied`, or `error`. `user_code` and `verification_uri` are shown in Settings while pending. Tokens and the device code are not included. Seq is fixed at 1. The same public fields ride on `setup_state.github`. |
| `microsoft_status` | connection | Microsoft connector snapshot (TD-4853). `phase` is `off`, `idle`, `pending`, `connected`, `denied`, `error`, or `expired`. `account` is the mailbox once signed in. Tokens and the authorization code are not included. Seq is fixed at 1. The same public fields ride on `setup_state.microsoft`. |
| `google_status` | connection | Google connector snapshot (TD-4854). `phase` is `off`, `idle`, `pending`, `connected`, `denied`, `error`, or `expired`. `account` is the mailbox once signed in. `client_secret_stored` is a presence probe. The secret, the tokens, and the authorization code are not included. Seq is fixed at 1. The same public fields ride on `setup_state.google`. |
| `grok_commands` | session | Slash commands the Grok ACP agent advertised. |
| `grok_plan` | session | Plan-mode markdown and entries from ACP `plan` updates. |
| `grok_mode` | session | Current Grok ACP mode, the advertised set, and optional `model` the CLI is using. |
| `grok_preview` | session | A workspace media file or loopback URL to show in Preview. |
| `grok_session_list` | connection | TUI sessions under `~/.grok/sessions`. |
| `grok_extensions` | connection | Read-only MCP / skills / plugins from `~/.grok`. Never secrets. |
| `transcript` | connection | Reply to `transcribe`: `ok`, `text` on success, `error` copy or a short `detail` code on failure. Never a URL (TD-4701). |

### Adding a message

A message is described once, in `core/tstd/protocol.py`. A script writes everything else that
repeats it (TD-5566). In this order:

1. Write the pydantic model in `core/tstd/protocol.py`, under "Client → Daemon" or
   "Daemon → Client". Its docstring says what the message is, and a `#:` comment above a field
   says what the field means. Both are copied to every reader of the wire. A plain `#` comment
   is a note about the engine and is not.
2. Name it in its union, `ClientMessageT` or `DaemonEventT`, and put its `type` in the frozenset
   beside it, `_KNOWN_CLIENT_TYPES` or `_KNOWN_EVENT_TYPES`. A test holds the two equal, and
   the script stops at a message that is in neither union.
3. For an event, put its `type` in `KNOWN_EVENT_TYPES` in `ui/src/lib/client.ts`, or the window
   drops it, and write the code that reads it. A UI test names an event that is missing there or
   that nothing in the window reads.
4. In `core/`, run `uv run python scripts/generate_protocol.py`, and commit what it writes:
   - `ui/src/lib/protocol.ts`, the window's types;
   - `ui/src/lib/protocol-fixtures.json`, a sample of every message, which the UI's round-trip
     test reads;
   - the two tables above;
   - `docs/protocol.schema.json`, the JSON Schema of every message, for a part in another
     language.
5. Only when a test needs certain values, or the model's own checks refuse the sample the script
   makes, write one by hand in `core/scripts/generate_protocol_fixtures.py` and run step 4 again.

Changing a message is steps 1 and 4. The copies are never edited by hand: CI and the suite run
the script with `--check`, which fails and names the copy that differs.

What the types alone cannot say is a tag in a `#:` comment: `@guide` above a class is its row in
the tables above (without one the row is the docstring), and `@always` names the fields with a
default that the window may still count on, where any other field with a default is optional to
it. `core/scripts/protocol_copies/__init__.py` lists all of them.

A session verb a paired computer may send (such as `set_ultracode`, TD-5195) also goes in
`MACHINE_PEER_VERBS` in `core/tstd/peer_policy.py` and `BRIDGED_VERBS` in
`ui/src/lib/bridged-id.ts`. A UI test holds `BRIDGED_VERBS` equal to the fixtures'
`forwarded_verbs`.

Prefer additive fields with defaults over a version bump: a client that ignores a new optional
field should keep behaving exactly as it did. That is why `SetupState.key_required`,
`SetupState.skip_all_approvals`, and `SessionSummary.archived` shipped without touching
`PROTOCOL_VERSION`.

---

## 4. Extension points

These are the seams that exist on purpose. Changing anything through one of them is a local
change; changing the same behaviour anywhere else usually is not.

<!-- verify: seams -->

| Seam | Where | What it is for |
|---|---|---|
| `create_registry` | `core/tstd/tools/registry.py` | Declares which tools exist and their schemas, approval class, parallel safety, and classifier metadata. Builtins are registered explicitly; `load_plugins` then loads the `tstd.tools` entry-point group (TD-4601). |
| `load_plugins` | `core/tstd/tools/plugins.py` | Discovers in-process plugin packages, refuses non-permissive licenses, and calls each `register(registry, dispatcher)`. A broken plugin is logged and skipped. Name collisions with builtins are skipped, not replaced. |
| `register_builtin_handlers` | `core/tstd/tools/handlers.py` | Binds each registered tool name to the async callable that executes it. Registry and handler are separate on purpose: a tool with no handler is a configuration error the model is told about, not a crash. |
| `RULE_TABLE` | `core/tstd/autonomy/classifier.py` | The static decision rules, in priority order, first match wins. Anything the table cannot decide falls to the worker-tier classifier and defaults to class B — fail toward asking, never toward acting. |
| `git_command` | `core/tstd/git_safe.py` | The argv every git call the daemon makes starts with: `core.fsmonitor` off, `core.hooksPath` at nothing so no hook runs, and bare repos only when named, set with `-c` so no repo config can override them (TD-5108). A new git call in the daemon goes through here; a test fails on a raw `"git"` argv. |
| `stage_paths` | `core/tstd/git_stage.py` | How the daemon puts files into an index: `hash-object --no-filters` and `update-index --index-info`, never `git add`, so no filter driver an in-tree `.gitattributes` names runs (TD-5157). Line endings follow git's own rules, redone in `core/tstd/git_eol.py`. The checkpointer stages with it, leaving untracked paths a `.gitignore` matches out of the snapshot without a notice (`ignored_untracked`; a write of only such paths is `skipped`, TD-5463), and the memory commit and charter sign commit with `commit_on_head` beside it. Revert writes blobs back with `restore_blobs` (`core/tstd/git_restore.py`), and so does "Restore files to here" (`core/tstd/file_rewind.py`, TD-5125; it reads the session branch with `core/tstd/file_rewind_log.py`, TD-5161), which also stages a file just before an agent write when the person changed it, so the branch keeps their copy. A git call that must read the working tree or write the user's index (`git status`, the validator's `git diff`) adds `filter_pins` from `core/tstd/git_raw.py`. |
| `sandbox_start_error` | `core/tstd/autonomy/sandbox.py` | Why an autonomous run may not start: missing / down / rootful runtime. Interactive sessions do not import this module (TD-4301). |
| `build_plan` | `core/tstd/shell_sandbox.py` | The bubblewrap argv an interactive shell command runs under when the workspace turns `sandbox.enabled` on: read-only root, writable workspace, the chat's own `/tmp`, no network, a seccomp filter refusing `socket(AF_UNIX)` and io_uring (no host sockets), steering files and git's settings and hooks read-only, keys and keyrings masked; `guard_snapshot`/`guard_restore` move aside anything a command put at a guarded name a bind could not pin. `promote` is the one place where the ask of a command in the closed-off space may become `auto`; the dispatcher records the promise and the shell tool refuses a promised call it cannot sandbox (TD-5138). |
| `EgressProxy` | `core/tstd/sandbox/proxy.py` | The one way out a command in the closed-off space gets with `sandbox.network: allowlist` (TD-5305; wired in by TD-5306): an HTTP proxy for `CONNECT` and plain `http://`, with no listener of its own (the daemon hands it one connection at a time). The connection itself carries the space's grant (TD-5592), so there is no key in the address. The host must be on the grant's list, from `closed_space.websites` and `boundary.network`: a bare name allows ports 80 and 443, `host:port` that port, and an IP literal only when listed. The proxy resolves the name itself, refuses an answer that is loopback, link-local, unspecified, multicast or this computer's own, and dials the address it checked. Plain HTTP goes upstream without the proxy headers and with `Connection: close`, so a second request cannot name another host. Each allow and deny is a row in the audit database's `network_egress` table (schema v8) with the tool call id, host, port, address dialled and reason; no traffic or URL path is kept. |
| `ClosedSpace` | `core/tstd/closed_space.py` | The closed-off space of one chat (TD-5592): opens the lasting box (`core/tstd/sandbox/chat_box.py`) with the chat's first command, puts every later one into it, opens a new one when its walls no longer fit, and leads a port of this computer to a server in it (`way_to`). The one door is `Session.space`; a helper without a folder of its own uses its parent's. |
| `Precedence` | `core/tstd/context/discover.py` | The steering hierarchy: `user global` < `workspace` < `rules` < `nested`. Adding a scope means adding a level here, and `docs/steering.md` documents each one. |
| `ToolDispatcher` | `core/tstd/tools/dispatch.py` | The single chokepoint every tool call passes through: schema validation, classifier, path guard, policy gate, handler, after-write hooks (TD-5135), language-server diagnostics on the written files (TD-5139), checkpoint, ledger. Prime directive §2.6 lives here, and reaching a handler unclassified raises rather than executing. |
| `UndoStore` | `core/tstd/undo_store.py` | How a project's files were at each message and around each call (TD-5585): `point` looks at the folder and keeps what is new, `changed` tells what differs between two points and by whose change, `put_back` writes it. Whose words a file holds, and what may not go with it, is worked out in `undo_steps.py`, `undo_words.py` and `undo_held.py`: a moved file holds those of everybody who wrote in it before. One index for each folder, one pack for each repository, in the data folder's `undo/`. Nothing else keeps copies of the project for an undo. |
| `ChatUndo` | `core/tstd/undo_calls.py` | The store as one chat uses it (`session.undo`): a point at each message, and one before and one after each call that `core/tstd/tools/covered.py` says can change files. The dispatcher, the background jobs and the Grok loop call it; a new tool that can change files is named there. |
| `owns_request` | `core/tstd/turn_owner.py` | Whether a turn works on a request of its own, with a goal, a list, review rounds and an outcome: a chat's does, an unattended run's and a helper's do not (TD-5604). `OWNS_REQUEST` says it for each kind of turn, and everything about those four asks here. Whether somebody is there to answer is another question, which `ask_user`, `exit_plan` and `turn_wait` ask themselves. |
| `TurnRules` | `core/tstd/turn_rules.py` | The steps that hold a turn to its request, by the moment at which they come: the turn begins, a reply has calls, its calls have run, a reply is words, it would end the turn, the turn is over (TD-5604). `agent_loop` calls them, and a helper's loop (`core/tstd/tools/delegate.py`) when the request is the helper's own. What each does is in `todo_loop.py`, `goal_steps.py`, `turn_end.py` and `stop_check.py`. |
| `LspPool` | `core/tstd/lsp/pool.py` | The daemon's running language servers (TD-5139), one per workspace and `lsp.servers` entry, each an `LspClient` (`core/tstd/lsp/client.py`) speaking LSP over the child's stdin and stdout, never a socket. The dispatcher's after-write diagnostics (`core/tstd/lsp/diagnostics.py`) and the `lsp_definition`, `lsp_references` and `lsp_symbols` tools (`core/tstd/tools/lsp.py`) ask it for a server; the daemon closes it on shutdown. |
| `Daemon` | `core/tstd/daemon.py` | `_attach_session_runtime` is where a session is wired: router, boundary, policy, tool stack, and the provider factory. Open and revive both call it. The provider is a closure, not an object, so a session can be opened and attached before any API key exists — the key is only needed when the loop makes its first model call. When `engine.kind` is `grok`, the loop factory is `grok_loop` instead of `agent_loop`. |
| `grok_loop` | `core/tstd/grok_loop.py` | ACP-backed loop. Spawns `grok agent stdio` and maps session updates onto the same event log native turns use. The CLI remains the engine; this is a viewer. |

Two seams that look like extension points and are not:

- **The event log.** Append-only, single writer, stamps its own `seq`. Do not add a second
  writer or an out-of-band path to clients; redaction (`_redact_event`) happens at insertion
  precisely because one pipeline feeds replay, broadcast, and the audit writer at once.
- **The boundary guard.** `PathGuard` is security code (AGENTS.md §7). A gap there is a defect,
  not a missing nice-to-have.

---

## 5. How to add a tool

A worked example: a `word_count` tool that counts words in a text file. Four edits, in the order
you would actually make them. Every block below is executed by the doc test — it registers this
tool on a real registry, dispatches it through a real `ToolDispatcher`, and compares the output
to the result shown at the end.

### Step 1 — declare the tool

In `_register_builtins` in `core/tstd/tools/registry.py`:

<!-- verify: tool-registration -->
```python
registry.register(
    Tool(
        name="word_count",
        description="Count the words in a UTF-8 text file.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute path to the file to count",
                },
            },
            "required": ["path"],
        },
        side_effect_class="auto",
        parallel_safe=True,
        path_fields=("path",),
    )
)
```

The fields that are easy to get wrong:

- `parameters` is JSON Schema and is enforced. Bad arguments come back to the model as an
  `invalid_arguments` result it can correct, rather than failing the turn.
- `path_fields` names the arguments holding file paths. This is what makes the path guard check
  them and what feeds the decision classifier. Omitting it does not make your tool unguarded —
  it makes it *invisible* to the guard, which is worse. Name every path argument.
- `mutates` is False here because counting words changes nothing. Set it True and the same
  `path_fields` become write targets: checked against `writable_paths`, snapshotted for a diff,
  and checkpointed to a revertable commit.
- `parallel_safe` is True because two counts cannot conflict. Anything that writes, or that
  shells out, is not parallel-safe. A reply's calls run in the order the model gave them:
  neighbouring parallel-safe calls run together, and every other call runs alone at its own
  place, so a read after an edit sees the edit (TD-5500).

### Step 2 — write the handler

In `core/tstd/tools/handlers.py`. Handlers are async and receive `session` and `tool_call_id`
plus the validated arguments, all as keyword arguments, and return a string. (A handler may
instead return a `HandlerOutput` from `core/tstd/tools/results.py`: its `text` is the result,
and its `transcript` goes on the `tool_result` event for the window and never to the model.
`delegate` uses it for its child's steps, TD-5117, and `workflow` for its workers' and
checkers', TD-5195. Its `images` go to the model as vision parts
after the text and never onto an event or into a log; `fs_read` uses them for an image file or
PDF page images when the session's `tool_vision` says the reading tier takes images, TD-5130.)

<!-- verify: tool-handler -->
```python
async def word_count(session: object, path: str, tool_call_id: str = "") -> str:
    """Count the words in a UTF-8 text file."""
    text = await asyncio.to_thread(Path(path).read_text, encoding="utf-8")
    return str(len(text.split()))
```

The blocking read goes through `asyncio.to_thread` because AGENTS.md §6 forbids blocking calls in
the event loop. This is not a style preference: a synchronous read of a large file stalls every
other session in the daemon.

Your handler does not validate the path. By the time it runs, the dispatcher has already
canonicalised it, resolved symlinks, and refused anything outside the boundary. Re-checking is
harmless; *relying on your own check instead* is how a bypass gets written.

### Step 3 — bind the handler

In `register_builtin_handlers` in `core/tstd/tools/handlers.py`:

<!-- verify: tool-wiring -->
```python
dispatcher.register_handler("word_count", word_count)
```

Registration fails loudly with a `KeyError` if the name is not in the registry, so a typo here
surfaces at startup rather than at the first call.

### Step 4 — call it

Given this file in the workspace:

<!-- verify: tool-fixture notes.md -->
```
the daemon owns sessions
the window is only a viewer
```

and this call from the model:

<!-- verify: tool-arguments -->
```json
{"path": "<workspace>/notes.md"}
```

the dispatcher returns:

<!-- verify: tool-result -->
```
10
```

### What happened between the call and the result

Worth reading once, because it is the same path for every tool:

1. **Resolve.** Unknown name → a structured error the model can correct from.
2. **Validate.** Arguments against the tool's JSON Schema.
3. **Classify.** `RULE_TABLE` first. A built-in read inside the workspace is Class A by
   `builtin-read` (TD-5141). A shell command is Class B by `shell-floor`, unless every command
   in it is on the fixed read-only list (`shell-read-only`, `core/tstd/shell_read_only.py`,
   TD-5103), which is Class A. The user's `ask` and `never` rules for the built-in reads
   guard that list too (`Boundary.read_guards`): a listed command that names a guarded file,
   or can print an unnamed one, stays Class B. A call no rule decides falls through to the worker-tier
   classifier. A call reaching a handler without a classifier attached raises
   `UnclassifiedToolCall` — the chokepoint refuses to execute unclassified actions rather
   than defaulting to permissive.
4. **Guard.** Every `path_fields` argument is canonicalised and checked. Reads are checked
   against the workspace wall; writes additionally against `writable_paths`, the steering-file
   ban, and hardlinks.
5. **Gate.** Policy resolves the class to `auto`, `ask`, or `never`. Rules come first, deny
   first: any matching `never` refuses, then any `ask` asks, and `auto` needs a rule for every
   path or shell command in the call (TD-5101, `core/tstd/policy_shell.py`). A line the shells
   split differently never auto-runs; a differential test holds the splitter to bash, dash and
   busybox ash (TD-5156). With no rule,
   class A is auto, class B asks, class C takes the workspace's `class_c_default`. `ask` with
   no approval handler attached raises — the approval gate is part of the chokepoint, not an
   optional add-on.
6. **Execute.** Your handler runs. An exception becomes a `handler_error` result, not a dead turn.
   A call that can change files (`core/tstd/tools/covered.py`) runs between two looks at the
   project, so that "Restore files to here" can put back whatever it did (TD-5585).
7. **Record.** Touched paths go on the session, so path-scoped steering rules can activate.
   Mutations get a diff and a checkpoint commit. Class A and B decisions append to the ledger.
   A call the read-only shell list let run carries the entries on its result, and the audit
   database keeps them in `allowed_calls`.

Steps 3 through 5 are why a new tool inherits the entire trust surface for free, and why
bypassing the dispatcher is never the right shortcut.

### How to add a plugin

A third-party package can register tools the same way builtins do, without editing
`registry.py`. It exposes a `register(registry, dispatcher)` callable on the `tstd.tools`
entry-point group. TST Desk loads those entry points from `create_registry`, checks the
distribution's license, and skips the whole plugin if the license is not permissive. That skip
is a Class C product decision (logged, not silent) — not a tool-call classification, and not
an absent plugin with no log line.

Plugins do not skip the classifier, PathGuard, or the policy gate. Every call still goes
through `ToolDispatcher.dispatch`. Declare `path_fields` (and `host_fields`) for every
argument that is a path or a host — omitting them does not make the tool unguarded; it makes
those arguments invisible to the guard, which is worse. Missing path/host metadata on a
non-MCP plugin is existing classifier behavior: `side_effect_class` is the floor (`ask` stays
at least B).

The license allowlist is MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC, Unlicense, 0BSD,
and CC0-1.0. SPDX expressions that are only those identifiers, combined with AND or OR, pass.
`GPL`, `AGPL`, `LGPL`, `Proprietary`, empty, and unknown do not load. Provenance is
`plugin:<distribution>`. A plugin that reuses a builtin name such as `fs_read` is skipped, not
renamed — same spirit as MCP `{id}__{name}`.

#### Step 1 — write `register()`

<!-- verify: plugin-register -->
```python
def register(registry: ToolRegistry, dispatcher: ToolDispatcher) -> None:
    async def shout(session: object, text: str, tool_call_id: str = "") -> str:
        del session, tool_call_id
        return text.upper()

    registry.register(
        Tool(
            name="shout",
            description="Uppercase a short string.",
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Text to shout",
                    },
                },
                "required": ["text"],
            },
            side_effect_class="auto",
            parallel_safe=True,
            provenance="plugin:example",
        )
    )
    dispatcher.register_handler("shout", shout)
```

#### Step 2 — declare the entry point

In the plugin package's `pyproject.toml`:

<!-- verify: plugin-entry-points -->
```toml
[project.entry-points."tstd.tools"]
shout = "example_plugin:register"
```

#### Step 3 — a call still hits the classifier

Given this call from the model:

<!-- verify: plugin-arguments -->
```json
{"text": "hello"}
```

the dispatcher returns:

<!-- verify: plugin-result -->
```
HELLO
```

and `decision_class` is set. An unclassified result would mean the plugin bypassed the
chokepoint; that is a defect, not a feature of plugins.

---

## 6. Where to look next

| You want to change | Read |
|---|---|
| What the product is and why | `docs/tst-desk-spec.md` |
| What is being built now | `docs/tst-desk-backlog.md` |
| How to work in this repo | `AGENTS.md` |
| Config keys and their defaults | `docs/configuration.md` |
| Steering files, imports, path-scoped rules | `docs/steering.md` |
| Why a past choice was made | `DECISIONS.md` |
