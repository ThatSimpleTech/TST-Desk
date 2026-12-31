# Configuration reference

Everything TST Desk reads from disk, what each key does, and what happens when you leave it
out. Two YAML files matter: `config.yaml` chooses your models, `.tst/config.yaml` draws the
wall around a workspace. Memory is a third tree of markdown beside the wall, not a key in
either YAML file — see §5.

Every YAML example below is loaded through the real loaders by
`core/tests/test_docs_config_reference.py`. An example that stopped validating would fail the
suite rather than quietly mislead you.

---

## 1. The files, and which one to edit

| File | Who owns it | Edit it? |
|---|---|---|
| `tstd/config.yaml` inside the installed package | The release | **No.** It is packaged in the wheel and replaced wholesale on upgrade. |
| `config.yaml` in your user data directory | You | **Yes.** This is the one the daemon loads. |
| `.tst/config.yaml` in a workspace | You, per project | **Yes.** Git-tracked if you want the team to share it. |
| `.tst/memory/*.md` in a workspace | Distill writes; you correct | **Yes.** Git-tracked on purpose. Standing rules stay in `AGENTS.md`. |
| `.tst/scratch/<chat id>/` in a workspace | The agent, for throwaway files (test scripts, notes, downloads), and TST Desk, for its screenshots and for the full output of a command that printed more than a result holds (TD-5499) | **No need.** One folder per chat, named in its system prompt; the file tools and the shell (in the closed-off space too) may write it. The screenshots the agent takes are copied to `screens/` in it, so its file tools can open them. A `.gitignore` of `*` in `.tst/scratch/` keeps it out of git. Safe to delete; the next turn makes it again. |
| `.tst/autonomy/CHARTER.md` | You, from the Charter column | **Yes.** Human path only — the agent cannot write it. Spec §12.4. |
| `.tst/agents/*.md`, `~/.tstdesk/agents/*.md` | You | **Yes.** Named workers for `delegate` (§4.11). Human path only — the agent cannot write either tree. |
| `policy.yaml` in a machine folder (`/etc/tst-desk/`, `/Library/Application Support/TST Desk/`, `%ProgramData%\TST Desk\`) | Your organisation | **Only an administrator.** Pins keys of `config.yaml` and limits what may be used; see [managed-policy.md](managed-policy.md). |

The packaged file is a seed, not a setting. On first load, if your user copy is missing, it is
copied there verbatim — comments and all — and from then on nothing the daemon reads comes from
the packaged file. Two consequences worth knowing:

- Editing the packaged copy changes nothing, and your edit is lost at the next upgrade.
- Your copy is never overwritten, so presets or keys added in a later release do **not** appear
  in it. To see what shipped most recently, compare against the packaged file.

**Where your copy lives:**

| Platform | Path |
|---|---|
| macOS | `~/Library/Application Support/com.thatsimpletech.tstdesk/config.yaml` |
| Windows | `%APPDATA%\com.thatsimpletech.tstdesk\config.yaml` |
| Linux / BSD | `$XDG_DATA_HOME/tst-desk/config.yaml`, or `~/.local/share/tst-desk/config.yaml` |

The Linux leaf is `tst-desk`, not the Tauri identifier
`com.thatsimpletech.tstdesk`. The host and `tstd` / `tst run` share that
path. If only the reverse-DNS leftover exists, it is renamed once; if
both exist, `tst-desk` wins and the leftover is left alone.

There is no dedicated environment variable for this path. On Linux and
Windows it moves with the platform's own data-directory variable, as the table shows; on macOS
the path is fixed. `tstd --data-dir <dir>` and `tst --data-dir <dir>` read and write
`<dir>/config.yaml` along with the rest of that daemon's files. With no flag, this file
stays in the platform directory above. The OS keychain does not move.

**An unknown key is ignored in most sections and an error in the ones that guard something.**
Ignored means dropped, with the default applied and no warning, so check spelling against the
tables below when a setting seems to have no effect. It is an error naming the key in the
workspace file's `boundary`, `caps`, `policy` (each rule included, TD-5506), `worktree`,
`stop_check` and `hooks`, and in `config.yaml`'s `shell`, `sandbox` and `remote`: a misspelt
`args` in an approval rule would otherwise widen it to every call of the tool.

**Going back a version (UPGRADE-02).** `data_version.json` in the data folder names the
data format and the TST Desk version that last ran on it. A build that finds a newer
format, or a newer version, starts read-only: chats can be read and copied, a banner says
to update, and nothing in the folder is changed, not even a copy of an unreadable file.
Files a newer version saved are left as they are: job templates, phone permissions and
device full trust from a newer version are not overwritten (saving them is refused with that
reason, phone permissions read as all off and no device holds full trust until you update),
and fields or rows this version cannot show are carried through when it does save.

---

## 2. `config.yaml` — the model plane

### Editing in Settings → Configuration

Every key in this section can also be changed in **Settings → Configuration** (TD-5203),
without opening the file. The page is drawn from the same models the daemon loads, so it
lists every key with its type, bounds, default and a line on what it does, and its search
finds a key by name or by words. A change saves as you make it: a switch or a choice at
once, a box on Enter or when you leave it. The daemon builds the whole file as it would be,
loads it the way it loads `config.yaml`, makes the checks the other Settings pages make,
and only then writes it, in place, keeping every comment and the formatting of the keys you
did not touch. A value that does not load is refused with the reason under its field, and
the file stays as it was. New sessions use the change; a key that waits for the next start
says so.

**Reset** puts a key back to what TST Desk ships: the value in the packaged `config.yaml`,
or the built-in default for a key that file leaves out. Inside a list item or map entry (a
model's tier, a hook, a language server) Reset removes the key's line so the built-in
default applies, and **Clear** does the same for a key with no default, such as a model's
`label`. An entry goes with its own Remove. When you change a key of a section your file
does not have yet, the packaged section, comments included, is copied in first, so the
other keys in it keep the values they had.

Some keys are only shown there. An MCP server's `env` and `headers` show their names and
whether each value is in the keychain; Settings → MCP servers stores them. `credentials`
are edited in Settings → API keys, which keeps each key in the OS keychain. Models are added
with Settings → Model → Add a model, and MCP servers in Settings → MCP servers. The page
belongs to the computer itself: a paired phone or another computer cannot read or change
the configuration through it.

No secret goes into the file from this page. A value that looks like an API key or token,
or a URL with a user name or password in it, is refused, and a password in a URL the file
already has shows masked. Keep keys in Settings → API keys and MCP tokens in Settings → MCP
servers. For the same reason an MCP server that holds a token or the off-box opt-in
(`allow_remote`) keeps its address and transport here: moving it to another host, port or
transport is done in Settings → MCP servers, which drops what was for the old server and
asks again, or in the file by hand. `voice.credential`, `speech.credential` and
`judgments.typesafe_credential` must name a key Settings → API keys has.

Keys written with a YAML anchor or alias (`&name`, `*name`, as [models.md](models.md) shows
for a model's three tiers) or a merge (`<<:`) are shown, marked as edited in the file: a
change at one would change every place that shares it. A file the page cannot change in
place exactly (a key listed twice, a Unicode line separator in a comment) is left as it is,
with the reason under the field. Line endings stay as the file has them.

### Top-level keys

| Key | Type | Default | Effect |
|---|---|---|---|
| `presets` | mapping of name → preset | empty | The named models you can switch between. Any name is legal. None ship (TD-5172): the first run's "Add a model" walkthrough writes the first one, and [models.md](models.md) shows how to write more by hand. With none, the daemon starts and every turn fails with "No model is set up yet". |
| `active_preset` | string | the first preset | Which preset is in force. Omitted, empty, or naming a preset that is not declared falls back to the first declared preset (none when the catalog is empty), so a config written for presets a release removed still loads. |
| `credentials` | mapping of id → `{ name, base_url? }` | empty | Named API keys. The `name` is what Settings shows. Optional `base_url` is the host that key talks to (TD-1718). The secret is never here — it lives in the OS keychain as `tst-<id>`. Omitted in an older user copy is filled from the shipped file at load. |
| `local_servers` | list of `{ name, base_url }` | Ollama, LM Studio, vLLM and llama.cpp on their usual ports | Servers on this computer that **Find models on this computer** in the "Add a model" walkthrough asks for `/models`, only when the user clicks it (TD-5180). Each `base_url` must be loopback (`127.0.0.1`, `::1`, `localhost`); anything else fails the load. No key is sent, proxy settings are ignored, and nothing is written until the user picks a model. Add your own server's port, or set `[]` to turn the search off. Omitted in an older user copy is filled from the shipped file at load. |
| `search` | mapping | see below | Destination for the `web_search` tool. Omitted in an older user copy is filled from the shipped file at load. |
| `embeddings` | mapping | see below | Local embeddings sidecar for memory ranking, off unless `enabled: true`. Omitted in an older user copy is filled from the shipped file at load. Empty `base_url` disables the client. Empty `command` is attach-only — the host never spawns on `base_url` alone. |
| `computer_use` | mapping | see below | Desktop computer-use sidecar, and the browser the model drives. Omitted in an older user copy is filled from the shipped file at load. Empty `command` is mock-only — the daemon never spawns `mcp/tst-cu-mcp` (with `backend: deskdive` it runs `deskdive mcp`). Empty `grounding.base_url` leaves click targeting on the intended (x, y). |
| `session` | mapping | see below | On-disk session event-log window. Omitted in an older user copy is filled from the shipped file at load. Zero is invalid, not unbounded. |
| `clear_tool_results` | mapping | see below | Clear stale tool results before whole turns are compacted (TD-5115). Omitted in an older user copy is filled from the shipped file at load, which turns it on. |
| `compaction` | mapping | see below | How compaction writes its summary and what it brings back (TD-5128): a worker-written structured summary, written ahead in the background, and the recent files read again. Omitted in an older user copy is filled from the shipped file at load, which turns the worker summary on. A config with the block but no `summary` key is `model` too. |
| `consult` | mapping | see below | Which tiers get the `consult` tool, which asks the brain or the validator one question mid-task, and how many consults one turn may make (TD-5119). Omitted in an older user copy is filled from the shipped file at load: the worker only, two a turn. |
| `delegate` | mapping | see below | How many model calls one `delegate` child may make (TD-5265). Omitted in an older user copy defaults to 8, what it was before the key existed. |
| `tools` | mapping | see below | Which tools every request carries (TD-5483, §2 `tools`). Omitted in an older user copy means the default: the core set, the rest loaded on demand. |
| `model_concurrency` | mapping | no limits | How many calls one model server answers at once, across the whole daemon (TD-5269). Omitted in an older user copy means no limit, as before. A new install's `config.yaml` sets `loopback_default: 2` (TD-5282). |
| `workflow` | mapping | see below | Limits for the `workflow` tool, which runs workers side by side while a session's Ultracode switch is on (TD-5195). Omitted means the defaults: 3 at once, 8 a call. |
| `model_refresh` | mapping | see below | Refresh every model's prices, windows and slug spelling in the background (TD-5197), while Settings → About → Check online in the background is on. Omitted means on, every 24 hours. |
| `prompt_caching` | list of rules | the shipped list | Hosts and models that keep a prompt for the next request only when asked to (TD-5526, §2 `prompt_caching`): Claude models on OpenRouter and with a key from Anthropic. TST Desk asks by itself where a rule matches. Set `[]` to never ask. Omitted in an older user copy is filled from the shipped file at load. |
| `keep_prompt_warm` | list of rules | the shipped list | Models whose server is asked again for one word every few minutes while a turn waits long, so that it does not forget the chat (TD-5596, §2 `keep_prompt_warm`). The shipped list has one model, Kimi K3.2 Flash on OpenRouter. Set `[]` to never do it. Omitted in an older user copy is filled from the shipped file at load. |
| `vision_models` | list of name patterns | the shipped list | Model names that take images, for a tier with no `vision` line whose server has not said (TD-5435, §2 `vision_models`). Set `[]` to stop matching names. Omitted in an older user copy is filled from the shipped file at load. |
| `shell` | mapping | see below | The read-only shell list (TD-5103): commands that run without asking. Omitted in an older user copy means the whole built-in list, on. Config can shrink it or switch it off, never add to it. |
| `remote` | mapping | see below | Opt-in Tailscale bind. Omitted in an older user copy is filled from the shipped file at load. Empty `bind` is loopback only. |
| `notify` | mapping | see below | Outbound notification channels. Omitted in an older user copy is filled from the shipped file at load. Slack and ntfy are off until their `enabled` flag is true and a destination URL is stored in the OS keychain. |
| `autonomy` | mapping | see below | Rootless container for autonomous runs (TD-4301) and interactive verify after writes (TD-4204). Interactive sessions ignore `runtime` and `image`. Omitted in an older user copy is filled from the shipped file at load. A missing or rootful runtime refuses start with install copy. |
| `mcp` | mapping | empty servers | User-listed MCP servers (TD-4401). Omitted in an older user copy defaults to no servers. Empty `servers` adds no doctor rows. HTTP `url` must be loopback unless that server sets `allow_remote: true` and uses https (TD-5136); anything else is refused before dial. A server's token is `keychain:<entry>` in its `env` or `headers`, never the value (TD-5110). |
| `engine` | mapping | see below | Which agent loop new sessions use. `native` is the TST 3-tier OpenAI-compatible loop. `grok` spawns the installed Grok Build CLI over ACP. Omitted in an older user copy is filled from the shipped file at load. |
| `steering` | mapping | see below | User-global steering (TD-4845). Omitted in an older user copy is filled from the shipped file at load. |
| `worktree` | mapping | see below | A git worktree per session (TD-5126). On by default: a session or scheduled job in a git repository works in its own worktree. Omitted in an older user copy is the defaults, on. |
| `code_feed` | mapping | see below | Where the Code section reads project cards and milestones that your own tools write (TD-5440). Empty folder is `code-feed/` in the data dir. |
| `hooks` | mapping | no hooks | Commands TST Desk runs around the agent's work: at five points in a session (TD-5134, §2 `hooks`), and `after_write`, a formatter or linter run on the files each `fs_write` or `fs_edit` changed, its failures sent back to the model in that call's result (TD-5135, §2 `hooks.after_write`). Omitted in an older user copy is no hooks. |
| `lsp` | mapping | no servers | Language servers by file pattern (TD-5139, §2 `lsp`): new errors and warnings in a file the agent writes come back in that write's result, and the `lsp_definition`, `lsp_references` and `lsp_symbols` tools find definitions, uses and declarations. Each server is a child process over stdio, never a socket. Omitted in an older user copy is no servers. |

**Proxies (TD-5181).** Hosted endpoints use the proxy settings TST Desk
inherits: `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, `NO_PROXY`, and the
macOS or Windows system proxy. A request to a server on this computer
(`127.0.0.0/8`, `::1` or `localhost`) never uses a proxy, even when
`NO_PROXY` does not list it, so a prompt, a recording or a screenshot meant
for a local server cannot leave through one. That covers chat turns, model
discovery and the Add a model list, `embeddings`, `speech`, `voice`,
`computer_use.grounding`, the `judgments` TypeSafe backend, a preset's
`fast.hook_url`, a local search server (`search.base_url` and its
fallbacks) and a self-hosted ntfy. MCP http servers never use a proxy
(§2 `mcp`).

### `credentials`

Named API keys (TD-1717). Each entry is an id (the keychain account suffix) and a
`name` the Settings screen shows. Optional `base_url` is the host that key talks
to (TD-1718): selecting the key uses that host even when the active preset is
local. Omit it for a keyed local server so the tier URL stays in charge.
Settings → API keys has a Host field that writes this key (TD-1722); blank
keeps the preset URL. Add as
many as you need — OpenRouter, a keyed local server, a second remote. A tier's
`credential` field picks which one that model sends. The secret must be
printable ASCII (space through `~`) and cannot end in a space: an HTTP
header takes nothing else, and on macOS `security -w` prints anything else
as hex. Save refuses it and names the character's position, never the key
(TD-5507). Where a stored key is said, in a message, a reply or a command's
output, the chat shows `[REDACTED]`, whatever the key's shape (TD-5568). A key
already stored with such a character is not sent: the
turn fails with `invalid_api_key` and says the key isn't valid and which
character to look at. An empty or whitespace-only item is treated as
missing.

A saved key goes only to its own server (TD-5182): the `base_url` saved
with it, or, for a key saved without one, the model URL of a tier or a
backup (`fallbacks`) that names it, or a server on this computer. Where a message names a saved key
by id (the Add a model list, adding a model, testing a key in Settings,
removing one), the id must be one of these entries, never another keychain
item such as a webhook or a sign-in token, and the daemon refuses to send
the key anywhere else. Test on a key that no model uses goes to its
`base_url`; with no `base_url` there is nothing to test it against. It asks
for a model you already set up on that server, or else for the main model
(TD-5184). If the server answers that it does not serve that model, and
says nothing about the key, the key got past sign-in, and Test reports it
as accepted.

| Key | Type | Default | Effect |
|---|---|---|---|
| `name` | string, 1–40 chars | *required* | The local given name. Shown in Settings → Model. Never a secret. |
| `base_url` | string | none | OpenAI-compatible endpoint this key talks to. When set, a bound tier uses it instead of the preset `base_url`. The shipped `openrouter` entry points at OpenRouter. Settings → API keys Host writes this; empty removes it. |

Ids must be a lowercase slug `[a-z][a-z0-9-]{0,31}`. `slack-webhook`,
`ntfy-topic`, `discord-webhook`, `telegram-bot`, and `smtp-password` are
reserved for other keychain accounts.

<!-- verify: model -->
```yaml
presets:
  demo:
    brain:
      slug: demo/brain
      base_url: https://openrouter.ai/api/v1
      credential: openrouter
      input_price: 1
      output_price: 2
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    worker:
      slug: demo/worker
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    validator:
      slug: demo/validator
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
active_preset: demo
credentials:
  openrouter:
    name: OpenRouter
    base_url: https://openrouter.ai/api/v1
```

### `search`

The agent's `web_search` tool. The query is sent to `base_url` as `?q=...`,
then to each `fallback_base_urls` entry in order when the URLs before it fail
or return nothing parseable (a captcha page is a 200 with zero rows). The
first URL with rows wins. Hosts are configuration, never literals in Python
(the no-telemetry test enumerates those). An empty `base_url` disables the
primary only; all empty disables the tool with copy that names this key.

| Key | Type | Default | Effect |
|---|---|---|---|
| `base_url` | string | *shipped* | The first search endpoint. Empty string skips it. |
| `fallback_base_urls` | list of strings | *shipped* | Endpoints tried in order after `base_url` fails. Empty list disables fallback. Every host in the chain must be on the workspace `network` allowlist or the call stays Class C. |
| `timeout_seconds` | float > 0 | `15` | How long a search or fetch request may run. In a `web_fetch`, a name lookup gets no longer than this either, and one that is slow holds up nothing else (TD-5505). |
| `max_results` | int 1–20 | `8` | Default hit count when the tool call omits `max_results`. |
| `fetch_max_bytes` | int ≥ 1 | `200000` | Cap on a `web_fetch` body, counted unpacked. The download stops there, so a link to a huge file costs no more than this (TD-5505). It also stops once about twice this has been received, for a page whose packed stream unpacks to next to nothing. An HTML page may be read up to 2,000,000 bytes, or this cap if it is higher, because its text can come after large scripts; the cap then applies to the text. A page cut here says so at the end of its last window. The page cache is shared by every session, so a page another session cut at a smaller cap is downloaded again rather than read cut (TD-5160). |
| `fetch_page_chars` | int ≥ 1000 | `30000` | Characters of page text in one `web_fetch` window when no `question` is asked. A smaller result cap (a small model's window) shrinks it further; the result names the `offset` to read on from (TD-5114). |
| `fetch_cache_seconds` | int 0–86400 | `900` | How long a fetched page stays in the daemon's memory, so the next window or question does not download it again. Never written to disk; a restart empties it. `0` turns the cache off. |

`web_fetch` (TD-5114) treats a page as untrusted data. Hidden characters
(Unicode tag characters, zero-width and bidi controls, other format and
control characters, variation selectors) are stripped from the text and
counted. With a `question`, the session's **worker** tier reads the page
window (as much as its `context_window` holds, counting three ASCII
characters a token and a whole token for any other character, since
Chinese, Japanese or Korean text runs about one character a token) and
only its answer goes to the brain, marked as drawn from untrusted text; the
call costs a worker call and shows on the meter, and like any model call it
is refused once the session is over a cap (`caps.spend_usd` and the rest;
TD-5160). Without one, the brain gets a window of the
text inside `<untrusted_page>` tags under a header that says it is data.
The header names the page's final URL, redacted and cut to 300
characters, and the window or answer shrinks until the whole result fits
the result cap, so the `offset` to read on from is never cut off (TD-5160).
A copy of the wrapper tag written into the page (or the worker's answer)
has its `<` escaped as `&lt;`, so the page cannot end the wrapper early.
Each call is still a `web_fetch` the classifier and your policy judge,
cached or not.

`web_fetch` opens `localhost` and addresses on your own network when the
call names them, so the agent can look at a dev server. It refuses
link-local addresses (`169.254.x.x`), cloud metadata hosts, and any other
name or redirect that leads to this computer.

### `embeddings`

Memory ranking (TD-2202). Off unless `enabled` is `true` (ENT2-03): when
on, each turn sends your message and every memory note in the project to
`base_url`, so a filled `base_url` alone sends nothing. The client sends
OpenAI `POST /v1/embeddings`. The host is configuration, never a Python
literal. Empty `base_url` disables the client too; a down loopback endpoint falls back to
heading-match (TD-2201) and does not fail the turn. Do not point this at
Ollama `/api/embed`. The Tauri host spawns a sidecar only when `command`
is set (TD-2204). A filled `base_url` with no `command` is attach-only.

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | Turns memory ranking on. Nothing is sent and the host starts nothing while it is `false` or missing. |
| `base_url` | string | *shipped* | Embeddings endpoint, including the `/v1` suffix. Empty string disables. |
| `model` | string | *shipped* | Embeddings model slug. Empty disables even when `base_url` is set. |
| `timeout_seconds` | float > 0 | `2` | How long a probe may run before heading-match takes over. |
| `top_k` | int ≥ 1 | `4` | Maximum topic files kept after `MEMORY.md` when the sidecar answers. |
| `token_budget` | int ≥ 1 | `2000` | Cap on loaded memory tokens (TD-506 heuristic, file bytes). Lowest-ranked topics drop until under the cap; `MEMORY.md` is the last file dropped. |
| `command` | string or list | *empty* | Host-only argv for the embeddings binary. A string is split on whitespace; a list is used as-is (numbers become strings). Empty or omitted means attach-only — the host never tries to spawn. Sidecar death is logged and does not restart `tstd`. |

### `computer_use`

Desktop screenshot / move / click / type / scroll (TD-3301), plus
background app-scoped tools (`list_apps`, `ui_snapshot`, `ui_action`,
`launch_app`) that do not take the pointer (TD-4829). Empty `command`
is the in-process mock (CI, no display). A non-empty value is the argv
for `mcp/tst-cu-mcp` over stdio — the daemon owns the child and does
not bind a socket. `backend: deskdive` runs DeskDive there instead (see
[Comparing with DeskDive](#comparing-with-deskdive)). Linux X11 is a live path (TD-2001): first-run
onboarding is the same kind of honesty as Windows (no grant dialog). A
Wayland session is unsupported (TD-2002); `health` reports
`supported: false` and `session_type: "wayland"`.

**Stop** (title bar, ⌘. / Ctrl+. in the window, the palette, and the
system-wide `stop_shortcut`) creates the tst-cu-mcp stop-file
(`killswitch.stop_file` in that config, else `$TST_CU_MCP_STOP_FILE`, else
`~/.tst-cu-mcp/STOP`). Every computer-use client refuses input while it
exists, including ones TST Desk did not start, and the host's
`cu-agent.sock` refuses too. Capture keeps working. Resume removes it. A
stop-file created by another tool shows in TST Desk as stopped within a
second (TD-5223).

**Taking over** (Linux X11). While an agent drives the pointer or keyboard
(from an action until 30 s after the last one), the person's own mouse move
past 6 px, click, wheel or key press creates the same stop-file with the line
`paused: the person used the mouse or keyboard`. Escape twice within 350 ms
writes `stopped: the person pressed Escape twice` any time tst-cu-mcp runs,
not only while an agent drives: it watches key presses from the moment it
starts, so Escape twice in any app stops computer use until Resume. The model
is told the person paused or stopped it, and the title bar says why beside CU
stopped ("Paused: you used the mouse or keyboard" or "Stopped: you pressed
Escape twice"); any other file content is a plain stop and is never shown.
Resume carries on as usual. Two keys in
`~/.tst-cu-mcp/config.yaml` turn the parts off: `takeover.enabled` and
`takeover.double_escape` (both default `true`). Settings → Computer use keeps
them as they are when it saves.

Settings → Computer use (TD-4830) writes `~/.tst-cu-mcp/config.yaml`
(or `$TST_CU_MCP_CONFIG`): `actuation.enabled`, `mode` (`background` or
`full_control`), `scoping.denied_apps`, `scoping.unhide_on_finish`. The
MCP server and the packaged in-process driver read that file again on every
call, so turning computer use Off stops one that is already running; a file
that cannot be read or parsed counts as Off (CU-01). With computer use Off the
daemon does not offer, and refuses, every built-in `desktop_*` tool, and the
title bar shows "CU off". The `browser_*` tools act only in the agent's own
browser, not on your screen, so the switch and Stop leave them alone. The MCP server then also refuses
screenshots, `hit_test`, `list_apps` and `ui_snapshot`, so an engine that
talks to it directly reads nothing from the screen either. The real-display ring follows `mode`
whenever the file changes (TD-5226).

`scoping.denied_apps` covers the pointer, keyboard and screenshot (CU-02).
A click, scroll or pointer move is refused when the topmost window under
its point belongs to a denied app, in front or not; typing and key presses
are refused while a denied app is in front. Each check runs right before
the action, so a click is checked after its grounding call, not only before
it. A screenshot blacks out every visible
part of a denied app's windows, listed both before and after the grab.
A window counts with its frame (title bar and buttons), and a denied app's
menus, popovers and overlays count too; a translucent, click-through or
menu-level window never shields a denied window behind it. `hit_test` on a
denied window is refused. An entry matches a window's process name or
title, case-insensitively (a number is a pid). Where the desktop cannot list
windows (Wayland), those actions and screenshots are refused while the list
is not empty.

The browser (TD-1710, TD-5471): `browser` picks the browser the
`browser_*` tools drive.

- `panel`, the default, is TST Desk's own browser. **On macOS** it is shown on
  the Browser tab of the right-hand panel. Each chat has its own tab (a
  delegated worker gets its own too), and you can browse there as well, for
  example to sign in once. Logins are kept in the browser's own saved profile,
  apart from TST Desk's window and from Chrome, for every chat and across
  restarts. The daemon reaches it over `browser.sock` in the data dir, a Unix
  socket only your user can open, which the TST Desk app serves; nothing
  listens on the network. The tools are offered only while the app answers
  there (checked once a turn), and a call that still comes is refused with the
  reason. Deleting a chat closes its tab. Pages from the disk, and pages that
  `browser_check` looks at, open in the agent's Chrome instead (below), out of
  sight; the panel keeps the page it has.
- **On Windows and Linux** `panel` is the agent's Chrome alone: there is no
  live page in the side panel yet. The pictures the agent takes are in the
  Screen pane.
- `playwright` is a headless Chromium with a persistent profile under the
  user data dir, when Playwright is installed. Without it there is no real
  browser: the tools are not offered, and a call is refused with
  `no_real_browser` instead of reporting a page it never opened (CU-09).
  `browser_check` is not offered with it, and a page from the disk is opened
  as a `file:` address, so hidden files are not kept back there.
- `mock` is the in-process stand-in the tests drive, and it is never offered
  to a model. A `config.yaml` written before TD-5471 says `mock`, the old
  default, which never opened a page; it loads as `panel`, and the file is
  not changed.

**The agent's Chrome** (TD-5591) is the Google Chrome, Microsoft Edge,
Chromium or Brave that is already on the computer, started on its own beside
yours: without a window, with an empty profile that is thrown away, over a
pipe and not a port. Yours is not touched, and it is signed in nowhere.
Settings, Computer use, names it, or says why there is none: a browser from
Snap or Flatpak can't be used, nor one that a company's rule
(`RemoteDebuggingAllowed`) keeps from being driven. The first time the agent
uses it the window says so in one line. Nothing is downloaded for it.

- Each chat has one page there at a time, and a delegated worker one of its
  own. The page closes when the turn ends, with whatever runs in it.
- A page from the disk is served to that Chrome from its folder, under an
  address that only it knows, so modules, `fetch` and workers do what they do
  on a server. It can read that folder and what is below, and nothing else of
  the disk. Files and folders in it whose names begin with a dot (`.env`,
  `.git`) are kept back, and a note tells the agent which ones the page asked
  for. `node_modules/.pnpm` is one of them, so a page that loads pnpm's
  packages from the disk doesn't work; built files or a development server
  do. When the page itself lies in a hidden folder (`.output/public`), what is
  beside it is there.
- A page can reach the internet and servers on this computer, as in any
  browser.

`browser_check` looks at a page the agent has built. One call opens it (a
file, a folder with an `index.html`, or an address) at one or more window
sizes, goes through steps there (click, type, key, scroll, wait, run code,
expect, picture) and gives back what wasn't true, the page's own errors,
content that is wider than the window, and pictures. A page that didn't open
(an answer of 404 or 500 too), a step that couldn't be done and an `expect`
that isn't true are a failed check, like a command that ends with 1: the job
is not done until the same page passes. A look without an `expect` at a page
that stays blank because its script failed counts as no check. Without the agent's
Chrome the tool is not offered. In a run with the network off it opens a
file or folder of the project only, in a Chrome of its own that reaches
nothing else: no website and no server on this computer. An address is
refused there, as every other tool that can reach the network is.

The other tools: `browser_read` returns the page's URL, title and visible text (up
to 12,000 characters) and the clickable elements in view (up to 200), each
with its centre point for `browser_click`, and says when either is cut. It
also lists the files the chat's tab has downloaded (the newest 20, as full
paths): a link that downloads saves the file to your Downloads folder.
`browser_screenshot` saves an image of the page. `browser_navigate` opens any
address the model gives: `http(s)://`, `file://`, `about:` and `data:`; a
plain path such as `/Users/you/page.html` is opened as that file. Or it takes
`go`: `back`, `forward` or `reload`. In the agent's Chrome the tools also say when
the server answered 400 or higher, or when the page is blank because one of its
scripts failed (`no_page`); that counts as no check of the work. `browser_sign_in`
types a saved login into the page's sign-in form (below). `browser_type` types
`text` at the focus and then presses an optional `key` (`Enter`, `Tab`,
`Escape`, `Backspace`, `Delete`, the arrows, `Home`, `End`, `PageUp`,
`PageDown`, `Space`); the typed text is never logged, only its length.
`browser_click`, `browser_scroll` and `browser_wait` work as before.

`browser_asks` decides whether acting in the browser asks first. Off, the
default, opening pages, clicking, typing and scrolling run without an
approval card (Class A), as reading and screenshots always did. On, they ask
like desktop actions (Class B). Either way your `policy` rules still apply (an
`ask` or `never` rule on `browser_*` wins), plan mode still refuses browser
actions, and the desktop tools are unchanged. A chat reads the setting when it
opens or is switched to another model, as it does its other settings.

Four guardrails hold whatever `browser_asks` says (TD-5471, TD-5472):

- **Stop.** The Browser pane's Stop button stops the page loading and refuses
  the model's browser actions in that chat until you press Resume; you can
  still browse there yourself. The app enforces it, so it holds even while the
  daemon is busy.
- **Local files follow the file tools' folder rules.** Opening a `file:` page
  is a read of that file: inside the workspace it runs, outside it asks as
  `fs_read` does there (Class C, never always-allowed), and an unattended run
  refuses it. The page itself may read only the workspace (when it is inside
  it) or its own folder; `browser_check` gives it its own folder, or the
  wider one the agent names. What the page can read is judged by the same
  rules, and when it lies outside the workspace the question names the whole
  folder: "The page can read everything in the folder /home/ana/notes, except
  hidden files."
- **Ask once per signed-in site.** The model's first action (open, click,
  type, `browser_pick`, `browser_sign_in`) on a site where you are signed in
  asks, Class B. A site counts as signed in when a password was typed there in
  this browser, by you or the model, or a saved login is for it; the site is
  the registrable domain (`mail.google.com` is `google.com`). Allow covers that
  site for the rest of the chat and its workers. Always allow on the site
  covers it from then on, in every workspace, and is kept in
  `browser-sites.json` in the data dir (sites only). Reading, screenshots,
  scrolling and waiting never ask.
- **Saved logins stay out of the model's view.** Settings → Browser logins
  imports the CSV export of Chrome, Apple Passwords, Firefox, Bitwarden or
  1Password: each login becomes its own OS keychain item, and
  `browser-logins.json` in the data dir lists site, address and username,
  never a password. Afterwards Settings offers to delete the export file,
  which holds the passwords in plain text. `browser_sign_in` (optional
  `login`: a site or a username) has TST Desk type the username and password
  into the page; the model is told who was signed in, never the password,
  and no log, audit row or chat history holds it. `browser_read` says when a
  saved login exists for the page's site. A login named by another site than
  the page's asks about that site first.

| Key | Type | Default | Effect |
|---|---|---|---|
| `command` | string or list | *empty* | Argv for the computer-use MCP sidecar. A string is split with the shell; a list is used as-is. Empty or omitted is mock-only. With `backend: deskdive`, empty runs `deskdive mcp` from `PATH`. |
| `backend` | `tst-cu-mcp` or `deskdive` | `tst-cu-mcp` | Which desktop server runs the `desktop_*` tools: TST Desk's own, or DeskDive, an outside one, for comparing the two. See [Comparing with DeskDive](#comparing-with-deskdive). Read at start. |
| `skip_unchanged_frames` | bool | `false` | `true`: when a screenshot finds the screen the same as in the model's last one, the model gets a short note instead of the same image again. The note says the screen was just captured and is the same, and that `desktop_screenshot` with `fresh: true` sends the picture anyway. `false`: every screenshot has its picture. Works with both backends. A chat reads it when it opens. |
| `browser` | `panel`, `playwright` or `mock` | `panel` | Which browser the model drives: TST Desk's own (the side panel on macOS, and the agent's Chrome), headless Playwright, or the test stand-in, which is never offered. See above. |
| `browser_program` | string | *empty* | Full path of the Chrome, Edge, Chromium or Brave for the agent, when it lies in an odd place. Empty: the usual places are looked through. In this file only, not in Settings. Read at start. |
| `browser_asks` | bool | `false` | `true` puts the approval card back on browser actions (open, click, type, scroll, `browser_pick`). Off, they run without asking. |
| `grounding` | mapping | see below | Local vision model for click targeting (TD-3902). |
| `accessibility` | mapping | see below | Element-level desktop tools on the accessibility tree (TD-5220). Off by default. |
| `stop_shortcut` | string | `Ctrl+Alt+Super+Period` | System-wide shortcut that stops computer use on the whole machine, even while TST Desk is in the background (TD-5224): ⌃⌥⌘. on macOS, Ctrl+Alt+Super+. elsewhere. It creates the same stop-file as the title-bar Stop, so every computer-use client halts. It only engages: resume is a click in TST Desk, because an agent can press key combos. Modifiers `Ctrl`, `Alt`/`Option`, `Super`/`Cmd`, `Shift` joined with `+`, then one key (`Period`, `F12`, `KeyS`, …). Empty turns it off. Read at launch. Not available in a Wayland session. |
| `local_worker_preset` | string | *empty* | After this session has used a `desktop_` or `browser_` tool, the worker *client* uses that named preset's worker tier (loopback URL + optional slug). Brain stays on the active preset. Empty never remaps. The name is a preset key, not a model slug. Lead-turns, `set_tier`, and escalation are unchanged. |
| `max_prompt_images` | int ≥ -1 | `-1` | How many `image_url` parts a completion may keep; `-1` is unlimited. Oldest images (screenshots, and images `fs_read` returned) are dropped first. `1` matches gateway-model (`--limit-mm-per-prompt image:1`). A tool's picture of 200 kB and more joins the chat as a JPEG with the same number of pixels (quality 85), when that is smaller, so nothing that was sent has to change later (TD-5595). After a host refuses a request as too big, this cap stays as set: the session instead learns how many bytes of images that host took and fits later requests to it (TD-5456, TD-5480). When a request is over that, every image but the newest two and those the model has not answered yet is made smaller in one step (long side 1280 px, JPEG), so the requests after it send the earlier messages unchanged and the host's prompt cache holds until the room is used up (TD-5556). If that is not enough, those are made smaller as well, and only then are the oldest dropped, never the newest two. It also caps the page images one PDF read returns (at most 5), and `0` makes `fs_read` treat every tier as text-only (TD-5130). |

#### Comparing with DeskDive

`backend: deskdive` runs the desktop tools on
[DeskDive](https://github.com/lymvista/DeskDive) (MIT OR Apache-2.0), an
outside open-source computer-use MCP server, so the two can be compared on
the same task. TST Desk does not ship it: install DeskDive yourself. The
daemon starts `deskdive mcp` as its child over stdio, as it does tst-cu-mcp,
and nothing listens on a socket. A change takes effect when the daemon
restarts.

<!-- verify: model -->
```yaml
computer_use:
  backend: deskdive
```

When TST Desk cannot find `deskdive` on its `PATH` (an app started from the
Dock or Finder sees a short one), give the full path:

<!-- verify: model -->
```yaml
computer_use:
  backend: deskdive
  command: /usr/local/bin/deskdive mcp
```

Back to TST Desk's own server (the default; `command` empty uses the
bundled one, as before):

<!-- verify: model -->
```yaml
computer_use:
  backend: tst-cu-mcp
```

Turn on skipping unchanged screenshots, for example to compare runs with
and without it:

<!-- verify: model -->
```yaml
computer_use:
  skip_unchanged_frames: true
```

How the tools map onto DeskDive:

- A screenshot is DeskDive's capture, at most 1568 px on the long side like
  tst-cu-mcp's, turned from JPEG into PNG. `display` picks the monitor in
  the order DeskDive lists them; without it DeskDive captures its default,
  the whole desktop.
- Points are pixels of the last screenshot, as with tst-cu-mcp. A point
  before any screenshot is refused. DeskDive refuses a move, click or scroll
  when the screen changed after its last capture (a click opened a window),
  and the model is told to take a new screenshot. Typing and keys are not
  aimed at the screen, so then the driver takes a capture the model is not
  shown and sends them once more. Scrolling is up and down only, at `x`,
  `y` or where the pointer was last seen.
- Key names are the same as with tst-cu-mcp: `cmd` is Command on macOS and
  Ctrl elsewhere, and `delete` is the key that erases to the left.
- `expect_window` is checked against the window in front in a fresh DeskDive
  capture, right before the action.
- DeskDive keeps its own checks. When it holds an action until someone at
  that computer's screen presses Confirm, the model is told the action has
  not run and not to send it again; when everyone using TST Desk is on a
  phone or another computer, it is told nobody may be there to press it.
  When DeskDive is paused, stopped, taking a typed command or busy with
  another controller, nothing is done and the model is told why and to tell
  you. For a pause, the why is the cause DeskDive itself gives (someone used
  the mouse, a check of its own, a window that changed), or that it gave none.
- TST Desk's Stop, the Settings → Computer use switch and the denied-apps
  check on the app in front apply as usual. The checks that live inside
  tst-cu-mcp do not: a denied app's window behind the front one, and
  blacking out denied windows in screenshots.
- Stop (the button, the shortcut, or a stop-file made by anything) also
  stops DeskDive itself: TST Desk sends it `session_stop`, which ends what
  it was doing and lets go of any held keys or buttons. DeskDive does not
  read the stop-file, so this needs TST Desk running. While stopped, the
  model is told computer use is stopped, as with tst-cu-mcp. A stopped
  DeskDive cannot be resumed over MCP, so after Resume the next desktop tool
  starts a new `deskdive mcp`, and the model takes a new screenshot before
  it points at anything. If DeskDive runs in the background
  (`deskdive daemon start`), every `deskdive mcp` shares its session, which
  stays stopped after TST Desk's Resume: resume it in DeskDive too
  (`deskdive session resume`). Until then the model is told DeskDive is
  stopped.
- DeskDive draws its own overlay instead of the ring and cursors, asks for
  its own screen and input permissions, and has no hit test for Design mode.

#### `computer_use.grounding`

UI-TARS (or any OpenAI-compatible vision chat) on loopback. Empty
`base_url` is off: `desktop_click` uses the intended (x, y) — the
TD-3304 path. A down endpoint, a missing model, or an unreadable
reply also falls back to that point; the click does not fail because
grounding missed. Off-box URLs are a load error. Cost on loopback is
zero. Latency is recorded on the tool result.

The URL may be the same `vllm` loopback as the tiers (`:8000/v1`) or a
dedicated sidecar. Optional `slug` is discovered from `/v1/models`
when omitted, same as a loopback tier (TD-1805).

| Key | Type | Default | Effect |
|---|---|---|---|
| `base_url` | string | *empty* | OpenAI-compatible endpoint, including the `/v1` suffix. Empty disables. Must be loopback when set. |
| `slug` | string or omitted | *omitted* | Model id. Omitted discovers the single model the endpoint serves. Required only if the server lists several. |
| `timeout_seconds` | float > 0 | `8` | How long a locate request may run before the intended point is used. |

#### `computer_use.accessibility`

Four desktop tools that work on a window's accessibility tree instead of
its pixels (TD-5220): `desktop_windows` lists windows, `desktop_snapshot`
reads one window's controls as text with a ref per control,
`desktop_act` clicks, types, sets, toggles, selects, expands or scrolls
to one control by ref, and `desktop_launch` starts an app with its
accessibility switched on. Actions use the app's accessibility interface,
so the pointer does not move and focus does not change. They run on
Vercel Labs' [`agent-desktop`](https://github.com/vercel-labs/agent-desktop)
CLI (Apache-2.0), release 1.0.2, which TST Desk runs as a short-lived
child per command. Nothing listens on a socket.

The Linux packages (AppImage and deb, x86_64 and aarch64) and the macOS
app (Apple silicon and Intel) carry that binary and its helper
(`agent-desktop-linux-clipboard-owner` on Linux,
`agent-desktop-macos-helper` on macOS) beside the daemon, so there
`binary` can stay empty. On Windows nothing is bundled yet: install the
1.0.2 release yourself and set `binary`, or put it on `PATH`. The tools
stay off until `enabled` is on.

The coordinate tools stay. Browsers, canvases, remote desktops and TST
Desk's own window expose little or nothing to the accessibility tree.
Chromium on Linux takes no text entry this way, so keep the browser
tools for web pages.

Guards: `desktop_act` asks like the other actuating tools; it refuses
`type` and `set_value` on a password field (state `secure` or a password
role, checked from the snapshot and again live) and asks the user to
enter it themselves; the kill switch, the on-screen ring and Settings →
Computer use (actions on/off, allowed and denied apps) apply. A denied
app's windows are left out of `desktop_windows`. With
`judgments.verification` on, a `desktop_act` is judged against a compact
text snapshot of its window before and after (TD-709).

The CLI keeps recent snapshots, which hold screen text, in
`agent-desktop/` under the data dir (owner-only). Changes here take
effect when the daemon restarts.

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | Lists the four tools. Off, they are not offered to the model. |
| `binary` | string | *empty* | Path to the `agent-desktop` binary. Empty uses the copy beside the packaged daemon (bundled in the Linux packages and the macOS app), then `PATH`. |
| `sha256` | string | *empty* | The binary's SHA-256 (64 hex characters). Empty accepts only the pinned 1.0.2 release binaries, except the copy shipped inside the app package, which runs as is (the AppImage tool rewrites the binaries it packs, and the macOS app signs them with its own signature). A binary that does not match is never run. |
| `timeout_seconds` | float > 0 | `20` | How long one CLI command may run. |
| `max_snapshot_chars` | int ≥ 1000 | `12000` | Cap on one snapshot's text. A larger window comes back as a shallow skeleton, and `root=<ref>` opens one branch. |

<!-- verify: model -->
```yaml
computer_use:
  accessibility:
    enabled: true
    binary: /opt/agent-desktop/agent-desktop
```

On macOS the bundled CLI runs as part of TST Desk, so it uses TST Desk's
own Accessibility permission (System Settings → Privacy & Security →
Accessibility); it has no entry of its own.

On Linux the apps must be on the AT-SPI accessibility bus. A desktop
host that sets `NO_AT_BRIDGE=1` keeps apps off it; TST Desk removes that
variable for the CLI and for every app `desktop_launch` starts. An app
that was already running when the bus or its flags were off stays
unreadable until it is restarted.

### `judgments`

Provider-neutral judgment features (TD-708/709/710/711, dev build). A
*judgment* is a typed answer to a narrow question over bounded text
state, asked on the configured backend — the default connector is the
worker tier you already have, so nothing here requires an external
judgments API. Every flag defaults off, and off means the dispatch and
autonomy paths are byte-identical to the pre-seam product. Every
judgment fails closed: an unavailable, unparseable, or low-confidence
answer falls back to the unjudged behavior, never to a block.

| Key | Type | Default | Effect |
|---|---|---|---|
| `verification` | bool | `false` | After an actuating desktop/browser tool succeeds, judge whether it had its intended effect from a bounded text before/after state (TD-709). A refuted actuation is annotated on the tool result so the loop can re-check or retry. Never a screenshot; never raw page content. |
| `semantic_breaker` | bool | `false` | After each step of an unattended run, a model looks at whether the last steps lead anywhere (TD-710). After three in a row that don't, the agent is told to try another way; the run goes on, and nothing of it shows in the chat (TD-5593). Inert on any judgment failure. |
| `candidate_selection` | bool | `false` | Adds the `browser_pick` tool (TD-711): act-by-description — code extracts `{index, tag, role, accessible_name, bounding_box}` per candidate, the configured judgment backend picks one, and the click lands on its box. No page text, HTML, cookies, or URL crosses the boundary; no confident match refuses with fallback guidance. |
| `confidence_threshold` | float 0–1 | `0.6` | Minimum confidence to assert a judgment. Below it the feature treats the answer as unavailable. |
| `max_state_chars` | int | `2000` | Per-field cap on the state text sent to the backend. |
| `backend` | `worker` or `typesafe` | `worker` | The connector. `worker` uses the configured worker tier. `typesafe` uses the hosted typed-judgment API — opt-in, and it falls back to `worker` when its key is not stored. |
| `typesafe_base_url` | string | *empty in code; the shipped config sets `https://api.typesafe.ai`* | The TypeSafe API base URL. Empty means unconfigured — the `typesafe` backend falls back to `worker`. Destinations live here, never in source (§2.3). |
| `typesafe_model` | string | `jev-latest` | The TypeSafe model alias for judgments. |
| `typesafe_credential` | string | `typesafe` | The keychain credential id the TypeSafe connector reads: a lowercase slug, never another keychain item's name (a webhook, a sign-in token). The key itself lives only in the OS keychain (prime §2.2) — add it under Settings → API keys with that name. |

### `notify`

Outbound notification channels (TD-3801, TD-3802, TD-4707). Each channel is a
standalone `send(config, message)` — Slack is the default, ntfy / `discord`
/ `telegram` are extras, no 20-platform gateway (spec §8). Off by
default. Destination URLs are keychain secrets (`tst-slack-webhook`,
`tst-ntfy-topic`, `tst-discord-webhook`, `tst-telegram-bot`), never this
file, never the audit log. `host` is the only host a notifier may reach;
the keychain URL's host must match it or the send is dropped.

What each channel sends comes from one table, `tstd/alert_text.py`
(TD-5507): a chat that pauses until you lift it sends one alert that starts
with `Paused:`, on every channel that is on. It names a spend cap. Of a pause
for repeated calls it says only that the chat is waiting for you: no message
tells how the work gets on (TD-5599). An approval, a question, a plan to
review and a finished or failed turn send as before. A turn that starts to
wait for its model server sends one alert per outage (`Waiting for the model
server:`), whose end is the turn's own alert. A turn you stopped
yourself sends nothing. Nor does one that ends "Waiting" while a background
command will wake the chat: the turn that the command starts sends when it ends
(TD-5602). A chat whose loop crashed ends its turn with
`loop_crashed`, so it alerts as a failed turn. In an unattended run a round
that went well sends nothing, on any channel; a round that failed does, and
so does the run's end (TD-5599).

A paired phone needs none of these channels: with its alerts switched on it
gets them over its own connection to this computer, and nothing goes through
Google or any other server (TD-5599, "A phone's alerts" in
[architecture.md](architecture.md)).

A password that no pattern knows goes out of these messages, mails, the phone's alerts, the window's notices and the
card at the end by the name beside it: `--password x`, `API_KEY=x`, `KEY=x` and `"password": "x"` become `[REDACTED]`,
where the name has password, passwd, secret, token, API key or key in it. `NODE_ENV=production` and `$API_KEY` stay. The
chat, the approval card, the list of what waits and what the agent reads have it whole (TD-5612).

A channel counts as on when `enabled` is true, `host` is set and its secret
is stored (for email: what a send with that `method` needs). With none on,
the window says so beside a charter's Start, a scheduled job's Create and
Resume, and a job the agent proposes. The start is not held back.

| Key | Type | Default | Effect |
|---|---|---|---|
| `slack` | mapping | see below | Slack incoming webhook. Default channel. |
| `ntfy` | mapping | see below | ntfy topic POST. |
| `discord` | mapping | see below | Discord incoming webhook. |
| `telegram` | mapping | see below | Messages of a Telegram bot, with Approve, Deny and Open under one that asks. |
| `email` | mapping | see below | Report for a scheduled job (TD-3820), and alerts to your own mailbox (TD-5507). |

A scheduled job that delivers its report to Slack or ntfy sends that channel one message about how it ended, the
report; the alert about the same ending goes only to the other channels (TD-5579).

#### `notify.slack`

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | When false, no alert is POSTed. |
| `host` | string | *empty* | Allowed destination hostname. Empty disables even if `enabled` is true. |
| `timeout_seconds` | float > 0 | `5` | How long a webhook POST may run. Failures are logged and never fail the turn. |

#### `notify.ntfy`

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | When false, no alert is POSTed. |
| `host` | string | *empty* | Allowed destination hostname. Empty disables even if `enabled` is true. Typical public instance is ntfy.sh. |
| `timeout_seconds` | float > 0 | `5` | How long a topic POST may run. Failures are logged and never fail the turn. |

Each message is sent with `X-Firebase: no`, so ntfy.sh does not hand it on
through Google (TD-5599). The ntfy app from Google's store then fetches it by
itself, up to 15 minutes later.

#### `notify.discord`

Same keys as Slack. Store the webhook URL in the keychain as
`tst-discord-webhook`. Set `host` to that URL's hostname (commonly
`discord.com`).

#### `notify.telegram`

Same keys as Slack. Store `https://<host>/bot<token>/sendMessage?chat_id=<id>`
in the keychain as `tst-telegram-bot`. `chat_id` is a query parameter on
that secret URL, not a yaml field. Set `host` to that URL's hostname.

An alert that asks for something has buttons (TD-5599): Approve and Deny for a
command or another call, and Open under every one. They are there for people
without TST Desk's own phone app, on an iPhone for example.

- **Whoever holds that Telegram account can answer.** Telegram asks for no
  fingerprint and no code before a press counts, and every device that is
  signed in to the account shows the buttons. Only presses from the saved chat
  count, and only from its own account.
- Approve stands only under a message that shows all that the call does, as on
  the paired phone. A long command, one with a password in it, or a change to a
  file has Deny and Open. A question or a plan has Open alone, and is answered
  in TST Desk.
- Open sends the whole command, question or plan into the chat, without its
  passwords and keys, up to what one message holds. What a file is to hold
  isn't sent.
- A question loses its buttons as soon as it is answered, wherever that was, and
  the message says how it ended. A press that comes late does nothing, and the
  message says that too.
- The buttons need a private chat with the bot. In a group or a channel the
  alert is a plain message, as before.
- TST Desk asks Telegram for presses only while a message with buttons is open.
  It then takes everything that is sent to that bot, so give TST Desk a bot of
  its own. If another program receives the bot's messages through a webhook,
  alerts have no buttons. Two computers can share one bot: each takes the
  answers to its own questions.
- Messages go through Telegram's servers. On Android, Telegram's own alerts come
  through Google. TST Desk's phone app doesn't use it.
- The audit log names such an answer `telegram`. If the computer's policy
  switches remote attach off (`remote.bind: ""`), nothing can be answered from
  Telegram and the alerts have no buttons.

#### `notify.email`

SMTP for a job whose `deliver_to` is `email` (TD-3820). STARTTLS (port
587) or implicit TLS (port 465). A server that will not negotiate TLS
is refused before AUTH. The password is the keychain account
`tst-smtp-password`, never a yaml key. A `password` key in this file is
dropped. The log records the recipient domain only, never the password
and never the message body. `host` is the only host this channel may
reach.

The message is multipart (TD-3821). The plain part is the report
Markdown. The HTML part is that same Markdown in one centred column
(max-width 680px, inline styles only): a header with the job title and
the local date, the report, and a footer
`Sent by TST Desk · <title> · ran <local time> on <preset>`. The job has
no display name, so the title is the same 60-character instruction
label as the subject. A job with no preset names the active preset.
HTML in the report is escaped, links are http or https only, and images
are left out. Send test email uses a short sample of that layout.

With email enabled, alerts go to your own mailbox too (TD-5507):
`from_address`, or the signed-in Microsoft or Google mailbox when that is
blank. Every pause is mailed. An approval, a question or a plan to review is
mailed only from unattended work (a scheduled job or a charter run), and so
is a charter run's stop. A finished turn is never mailed, with three exceptions
(TD-5521), all chats that end as "Needs you". One has used up its review
rounds (`loop.review_rounds`); it paused there before. In another the last
review round changed no file, and its check failed, gave no result or never
ran. In the third the agent stopped twice with todo items open and did nothing
in between; that was a pause before, too.

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | When false, a job set to email does not send, and no alert is mailed. |
| `host` | string | *empty* | SMTP hostname. Empty refuses the send. |
| `port` | int 1–65535 | `587` | SMTP port. 587 with `starttls`, 465 with `tls`. |
| `security` | `starttls` or `tls` | `starttls` | `starttls` upgrades on port 587. `tls` is implicit TLS. |
| `username` | string | *empty* | SMTP AUTH username. Empty refuses the send. |
| `method` | `smtp`, `microsoft`, or `google` | `smtp` | `smtp` uses the fields below. `microsoft` sends the same report through Graph (TD-4853). `google` sends it through Gmail after Settings → Email signs in (TD-4854). |
| `from_address` | string | *empty* | One mailbox address in the From header, and where alerts go. Graph and Gmail use it when it is an address; otherwise the signed-in mailbox. |
| `timeout_seconds` | float > 0 | `30` | How long the SMTP conversation may run. |

### `connectors`

Outbound accounts. Each connector is off until its keys are set. There
is no hosted relay.

#### `connectors.github`

GitHub App device flow (TD-4852). No client secret and no callback URL.
`client_id` is the App's public client id. Empty means the connector is
off and Settings explains how to create the App. The access token and
the refresh token live in the OS keychain as `tst-github-oauth`, never
in this file and never in a log. Pydantic leaves the hosts empty; the
shipped `config.yaml` sets the public hosts `api.github.com` and
`github.com`. A missing host keeps the connector off, the same as a
missing client id. The agent is offered the GitHub tools once somebody is signed
in, from the next model call after the sign-in on (TD-5579).

| Key | Type | Default | Effect |
|---|---|---|---|
| `connectors` | mapping | `{}` | Named account connectors. |
| `github` | mapping | empty | The GitHub App connector. |
| `client_id` | string | *empty* | Public GitHub App client id. Empty turns the connector off. |
| `api_host` | string | *empty* | REST hostname. The shipped file sets `api.github.com`. |
| `web_host` | string | *empty* | Device-flow hostname. The shipped file sets `github.com`. |
| `timeout_seconds` | float > 0 | `20` | How long one GitHub HTTP call may run. |

#### `connectors.microsoft`

Microsoft sign-in for scheduled-job email (TD-4853). A public client:
authorization code with PKCE, no client secret. The daemon listens on
`127.0.0.1` and an ephemeral port, then closes after one redirect or
`sign_in_timeout_seconds`. Register that loopback redirect on the app
(mobile and desktop). Scopes are `offline_access`, `Mail.Send`, and
`User.Read`. Empty `client_id` hides the Microsoft method in Settings
and shows how to set one. Tokens live in the OS keychain as
`tst-microsoft-oauth`, never in this file and never in a log. Pydantic
leaves the hosts empty; the shipped `config.yaml` sets the public
hosts. A missing host keeps the connector off, the same as a missing
client id. `tenant` defaults to `common`.

| Key | Type | Default | Effect |
|---|---|---|---|
| `microsoft` | mapping | empty | The Microsoft mail connector. |
| `client_id` | string | *empty* | Public client id of the app registration. Empty turns the connector off. |
| `tenant` | string | `common` | Tenant path segment: `common`, `organizations`, `consumers`, a GUID, or a domain. |
| `login_host` | string | *empty* | Authorization hostname. The shipped file sets the public login host. |
| `graph_host` | string | *empty* | Graph hostname. The shipped file sets the public Graph host. |
| `timeout_seconds` | float > 0 | `20` | How long one token or Graph call may run. |
| `sign_in_timeout_seconds` | float > 0 | `300` | How long the loopback listener waits for the redirect. |

#### `connectors.google`

Google sign-in for scheduled-job email (TD-4854). An installed-app
(Desktop) OAuth client: authorization code with PKCE. Google does not
treat that client's secret as confidential. It still lives in the OS
keychain as `tst-google-client-secret`, entered in Settings, never in
this file. A `client_secret` key here is dropped. The daemon listens on
`127.0.0.1` and an ephemeral port, then closes after one redirect or
`sign_in_timeout_seconds`. The scope is
`https://www.googleapis.com/auth/gmail.send`, plus OpenID email so
Settings can name the account. Empty `client_id` hides the Google
method and shows how to create the Desktop client. Tokens live in the
keychain as `tst-google-oauth`. Pydantic leaves the hosts empty; the
shipped `config.yaml` sets the public hosts. A missing host keeps the
connector off, the same as a missing client id. A refresh that returns
`invalid_grant` (an unverified app, or a client still in testing) marks
the connection expired and tells the user to reconnect.

| Key | Type | Default | Effect |
|---|---|---|---|
| `google` | mapping | empty | The Google mail connector. |
| `client_id` | string | *empty* | OAuth client id. Empty turns the connector off. |
| `auth_host` | string | *empty* | Authorization hostname. The shipped file sets the public accounts host. |
| `token_host` | string | *empty* | Token hostname. The shipped file sets the public token host. |
| `userinfo_host` | string | *empty* | OpenID userinfo hostname. The shipped file sets the public userinfo host. |
| `gmail_host` | string | *empty* | Gmail API hostname. The shipped file sets the public Gmail host. |
| `timeout_seconds` | float > 0 | `20` | How long one token or Gmail call may run. |
| `sign_in_timeout_seconds` | float > 0 | `300` | How long the loopback listener waits for the redirect. |

### `speech`

Hold-to-talk dictation (TD-4701). Off by default. There is no cloud
speech URL and no Web Speech API path. The window records only while
the control is held, then the daemon POSTs to
`{base_url}/audio/transcriptions`. With `base_url` empty,
`voice.base_url` is used; with both empty, dictation has no server: the
microphone shows (when `enabled`) and Settings → Appearance says what is
needed. Optional
`credential` is a named keychain id used as a Bearer token; the secret
is never this file. Omit `credential` for a keyless loopback whisper
server.

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | When false, the hold-to-talk control is hidden. The "Hold-to-talk dictation" switch in Settings → Appearance writes this key. |
| `base_url` | string | *empty* | OpenAI-compatible transcriptions root, including `/v1`. Empty uses `voice.base_url`. No shipped cloud URL. |
| `model` | string | *empty* | Transcriptions `model` field. Empty omits it (local servers often have a default). |
| `timeout_seconds` | float > 0 | `30` | How long the POST may run. |
| `credential` | string | *empty* | Named keychain id sent as `Authorization: Bearer`: a lowercase slug, never another keychain item's name. Empty sends no key. |

<!-- verify: model -->
```yaml
presets:
  demo:
    brain:
      slug: demo/brain
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    worker:
      slug: demo/worker
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    validator:
      slug: demo/validator
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
active_preset: demo
speech:
  enabled: false
  base_url: http://127.0.0.1:8080/v1
  model: ""
  timeout_seconds: 30
  credential: ""
```

`project_context` is the pinned-file budget on the brain prompt (TD-2805).
Newest pins drop first when over `token_budget`.

### `read_aloud`

The speaker under a finished reply (TD-5509). The first tap offers to
download the voice and names its size; the download goes to `read-aloud/`
in the data folder. From then on the daemon makes the sound on this
computer, on its processor, and sends nothing out. A paired phone hears the
same voice over the connection it already has. The voice is Kokoro, in
American English; other languages are read with English sounds.

Every file is checked against a size and SHA-256 kept in the app, so these
two may point at your own copy but not at other files.

| Key | Type | Default | Effect |
|---|---|---|---|
| `model_url` | string | *shipped* | Folder the voice and its model are downloaded from. Empty turns the download off. |
| `packages_url` | string | *shipped* | Folder the two libraries that run it are downloaded from, laid out as on the Python package index. Empty turns the download off. |

With either one empty and no voice downloaded there is no speaker.

### `steering`

User-global steering (TD-4845). Discovery always reads `~/.tstdesk/AGENTS.md`
when that file exists. `~/.claude/CLAUDE.md` is Claude Code's global file.
It is not read, and nothing it imports is read, unless
`claude_global_fallback` is true. Workspace-root and nested `CLAUDE.md`
files are project files and are not gated by this key.

The same key gates `~/.claude/skills/` (TD-5011). Claude Code's user-global
skills are a catalog line each in every brain prompt (14 skills on the
owner's box came to about 900 estimated tokens), so they are opt-in. A
workspace's own `.claude/skills/` is not gated, and when the workspace is
the home folder, `~/.claude/skills/` is that workspace's own tree.

When the key is false, `~/.claude/CLAUDE.md` exists, and
`~/.tstdesk/AGENTS.md` does not, Doctor's steering row says the file was
not loaded and names this key. Turning the key on restores the previous
fallback, including the approval prompt for an import that leaves the
workspace.

| Key | Type | Default | Effect |
|---|---|---|---|
| `claude_global_fallback` | bool | `false` | When true, `~/.claude/CLAUDE.md` is the user-global file if `~/.tstdesk/AGENTS.md` is absent, and `~/.claude/skills/` joins the skill fallback. When false, neither is read. |

### `session`

The durable event log each session writes under the data dir (TD-2901).
Attach replays this file. The cap is an event count — a byte cap would
drop a different prefix than `from_seq`. Zero is a load error, not
"keep forever"; omit the section and the shipped default applies.

| Key | Type | Default | Effect |
|---|---|---|---|
| `log_max_events` | int ≥ 1 | `10000` | Maximum events kept in `events.jsonl`. Oldest drop first: past the cap the oldest tenth goes at once, so the window holds 90-100% of it. Attach from a rotated seq gets `log_trimmed` and replays from the earliest kept seq; a window gets the chat's earlier messages instead (`conversation_history`, TD-5201): from the saved conversation, and those that were summed up there from the chat's `earlier.json`, where they are kept in full (TD-5574). A restart adds two events to an idle chat (its loop's start and stop) and logs its wall and tier only when they changed. |
| `send_file_max_bytes` | int 1..2147483648 | `536870912` | Largest file `send_file` copies into the chat (512 MiB). Bigger is refused with `file_too_large`; nothing is copied. |
| `send_file_session_max_bytes` | int ≥ 1 | `4294967296` | Total of sent files one session may hold (4 GiB). Past it, `session_quota`. Text given to `show_artifact` counts toward it too (TD-5254). |
| `artifact_max_bytes` | int 1..2097152 | `2097152` | Most text one artifact shown by `show_artifact` may hold (2 MiB, which is the most the window's preview reads). Bigger is refused with `artifact_too_large` (TD-5254). |
| `artifact_max_count` | int 1..10000 | `200` | How many artifacts one session keeps in the Artifacts pane. Showing the same file or name again replaces the earlier one and is not counted twice. Past it, `artifact_limit`. |
| `default_effort` | `low` \| `medium` \| `high` \| `xhigh` \| `max` | `medium` | Reasoning effort a session starts with until the composer's model picker sets one. Sent as `reasoning_effort` to any tier with `reasoning_effort: true`. An older config's `ultracode` (a sixth level before TD-5195) still loads, as `max` with `default_ultracode: true` unless that key is set. |
| `default_ultracode` | bool | `false` | Whether a new session starts with Ultracode on (TD-5195): the picker's switch, beside Fast, that lets the agent run several workers at once with the `workflow` tool (§2 `workflow`). Works with any effort. Once the picker sets it, a session keeps its own, a restart included. |

**Search index (TD-5129).** Every user message and assistant reply the session
logs carry is also written to `session_index.db` in the data dir, a SQLite FTS5
full-text index (file mode 0600). The rail's search box and the model's
`session_search` tool read it. It holds the same redacted text as
`events.jsonl`, never thinking or tool output, and nothing in it leaves the
computer. Rows outlive `log_max_events`, so a trimmed event stays findable;
deleting a session takes its words out of the file, not only out of the
results (TD-5568). For that the file is written anew beside the work, as
`session_index.db.new`, so the words are gone a moment after the deletion, or
when the app has quit. A stop in between is made good at the next start, and so
is a quit with so many messages that it would take longer than the few seconds a
quit has, and a file of an earlier version that still holds words of deleted
sessions (TD-5569). When it cannot be written anew (a full disk), that is tried
again after a minute, then after ever longer pauses of up to an hour (TD-5606).
The daemon fills it as events are written and, on start, catches up from each
session's log, so sessions written before
the index existed become searchable on the first start. It has no keys: delete
the file to rebuild it from the logs that remain.

What it cannot do (TD-5161). It needs SQLite 3.35 or later (from 2021). On an
older system library the search box says search is unavailable
rather than degrading. A row's "turn N" counts the user messages the index has
seen: for a session indexed only after its log was trimmed (`log_max_events`),
it counts from the trim point, and after a sibling switch (`set_branch`) a
sibling's older rows can share a number with the new branch's. A result still
opens at the right message, since it links by the event's seq. A write SQLite
refuses (a full disk) leaves that one message out until the file is rebuilt.

### `clear_tool_results`

How old tool output leaves a full context window (TD-5115). Compaction
folds whole earlier turns into a short summary once the prompt passes the
tier's budget (80% of `context_window` minus `max_output_tokens`). Most of
what fills a small local window by then is old tool output, such as a file
read three turns ago that the model has already used. So at the same budget,
and before anything is compacted, the tool results of earlier turns are
cleared first: each becomes one line that names the tool, its target (the
`path`, `url`, `command` or `query` it was called with, cut to 80
characters) and the size that went, for example

```text
[Earlier tool result cleared to save context: fs_read "docs/spec.md", 12,000 chars. Run the tool again if you need it.]
```

The user's messages, the model's answers and the tool calls themselves stay
verbatim, so the conversation still reads the same. Only a built-in read
(`fs_read`, `fs_list`, `fs_grep`, `web_fetch`, `web_search`, `load_skill`)
invites the model to run it again for the output. Any other tool's line
(`shell`, `delegate`, a write, an MCP tool) ends "It already ran; do not run
it again only to see this output." instead, since with approvals off nothing
would stop a second run of a side effect (TD-5160).

- The tool results of the turn that is running are never cleared. When they
  overflow, their middles are trimmed instead (TD-5010). A message sent while
  a turn runs joins that turn (TD-5112), so the results it got before that
  message stay too. The check also runs when such a message joins the
  prompt, before anything is compacted.
- One clear takes every stale result at once, and goes ahead when it
  frees at least `clear_at_least_tokens` and brings the prompt down to 70%
  of the budget. Otherwise the turn compacts, as it did before; but when
  there is no older turn for compaction to fold, a clear that lands above
  70% still goes ahead (TD-5160). The gap usually leaves room for more
  turns before the next clear, but does not promise it: this turn's own
  results push earlier ones out of the newest `keep_recent_tool_results`,
  and the next request can clear those, so two clears can come back to
  back. A clear
  rewrites the prompt from the oldest result it clears, and a local server
  such as llama.cpp reads the prompt again from there; between clears
  nothing earlier changes, and a cleared line is never rewritten, so its
  prefix cache keeps hitting.
- An `ask_user` answer (TD-5121) is never cleared, whatever `exclude_tools`
  says: it is your own words, and its placeholder would tell the model to run
  the tool again, that is, to ask you the same thing again or guess.
- Each result is matched to its own call, the one in the model's message just
  before it, so the line and `exclude_tools` name the right tool even when a
  server repeats call ids from turn to turn or sends none. A result that
  cannot be matched to a call there is never cleared.
- Each clear shows in the Activity panel as a quiet "Trim" row, previewed
  "Cleared earlier tool results", with the results cleared and the tokens
  freed (`context_compacted` with the trigger `clear_stale`).

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `true` | `false` goes back to compaction alone. |
| `keep_recent_tool_results` | int ≥ 0 | `3` | The newest results that are never cleared, counted across the whole conversation, the running turn included. |
| `clear_at_least_tokens` | int ≥ 0 | `2000` | A clear that would free fewer estimated tokens than this does not happen. Rewriting the prompt costs a local server its cached prefix, so a clear has to buy room. |
| `exclude_tools` | list of tool names | `[]` | Tools whose results are never cleared, such as an MCP tool whose output the model must keep in view. Names are matched exactly; blanks and repeats are dropped. `ask_user` is always kept and need not be listed. |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
clear_tool_results:
  enabled: true
  keep_recent_tool_results: 5
  clear_at_least_tokens: 4000
  exclude_tools: [load_skill]
```

### `compaction`

What a compaction leaves in place of the turns it folds (TD-5128). When the
prompt passes the tier's budget (and clearing stale tool results was not
enough), the turns before the last two user turns become one summary
message; `/compact` and "Summarize from here" do the same on request
(TD-5109).

- **The summary.** With `summary: model` the worker tier writes it, as a
  structured summary under four headings: `## Goal`, `## Decisions`,
  `## Files touched` and `## Open items`. `summary_prompt` replaces the
  built-in prompt; the worker gets the folded turns (a prior summary whole;
  when they do not all fit its window, tool results and then answers are
  shortened, and your own messages stay) and,
  for `/compact guidance`, your guidance. The summary falls back to the
  short extractive one when the worker fails, takes longer than
  `summary_timeout_seconds`, is cut off at `summary_max_tokens`, or, with the
  built-in prompt, answers without the four headings in order. A custom
  prompt's answer only has to be non-empty. Compaction never fails because
  of the worker. `summary: extractive` never calls a model.
- **What you wrote.** Under the summary stands every message you wrote in the
  folded turns, word for word, however often the chat is shortened
  (TD-5597). They may fill a tenth of the model's window. Beyond that the
  longest are cut in the middle, which `[…]` marks, down to 60 characters
  each; when even that is too much, the oldest are only counted.
- **What still fails.** Commands that failed and have not passed since stay
  in the summary, and in the note of a long turn that folds, with the last
  three lines each one said (TD-5597).
- **What holds for the whole chat.** What you say once and mean for good,
  such as "never touch the css folder", the agent files with `task_list` as
  a rule. The app takes only words that you wrote, with the whole sentence
  they stand in; "touch the css folder" alone is refused. Each request ends with
  these rules, whole, so no summary can lose or reword them (TD-5597). They
  block nothing by themselves. The Plan pane shows them under "You asked
  for", with Edit and Remove. The agent takes one back when you say so in the
  chat, and the pane says that it did. For that it needs words of yours that are
  newer than the rule, an answer to a question among them; else the rule stays.
- **What you still see.** The chat stays readable: one line marks where the
  agent went on from a summary. A very long chat opens with its newest part;
  "Show older messages" brings the rest, part by part, and "Show the whole
  message" the rest of a message over 20,000 characters (TD-5597). The steps
  between your messages and the last answer of each turn are not kept once
  they have left the chat's log (`session.log_max_events`).
- **Chats on Grok Build.** Grok keeps and shortens its own conversation, so
  none of this holds there: no rules, and no section with your words.
- **When the summary fails.** The extractive one keeps the last summary the
  worker wrote whole, and puts the folded messages under it, about 200
  characters of each and 2,000 in all (TD-5519). Over that, tool calls and
  results go first, then the oldest messages, so the newest stay. When it
  fails again, the messages of both compactions share the 2,000. If no
  summary was ever written, your first message stays too. The compaction's
  row in the activity pane then reads "Summary failed, messages shortened"
  with the reason. The next compaction asks for a summary again, and gives
  the worker all of this to write it from.
  A worker with `reasoning_effort: true` is asked for `low` here, whatever the
  picker says: a model that thinks at length can spend all of
  `summary_max_tokens` on it and leave no summary. A top-level
  `reasoning_effort` in the worker's own `extra_body` goes out instead; that
  one also goes with the worker's other requests that set no level of their
  own. A model that refuses the request as a bad one (HTTP 400, but not for its
  length) is asked once more without the `low` (TD-5513). When the refusal names
  the setting, that is remembered for the model (§3.6).
- **In the background.** Once a request passes `background_percent` of the
  budget, the turns the next compaction can fold are summarized while the
  turn runs. There are two such spans: everything before the previous user
  turn (what a compaction in the middle of this turn folds, the usual case
  when tool results grow the prompt) and everything before the last user
  turn (what the next turn's compaction, or `/compact` with no guidance,
  folds). The first is normally the one already written during the turn
  before, so this costs about one worker call per turn. When a compaction
  folds one of those spans, the summary is ready and the turn does not wait
  for the worker. Clearing stale tool results does not count as a change.
  The spans are written one at a time. So after a quick reply just when the
  chat first passes `background_percent`, a hosted service can make the next
  compaction wait up to one summary longer than two at once would. When the
  turn ends, one still being written that the next turn cannot fold is
  stopped. One that failed is tried again after the turn or in the next one,
  or by the compaction that needs it. When that try fails too, each summary
  is asked for once, until the worker writes one again: a compaction that
  finds its summary failed falls back at once. One that is still being
  written, or was not started yet, is waited for all the same. `0` turns
  writing ahead off.
- **When one model does both.** If the model that answers is also the
  worker, on one server of your own (the `local` preset's shape), a summary
  written during the turn would slow the answer down. It is written after
  the turn instead, while the chat is idle, for what the next turn folds.
  The next turn's first request stops one that is not finished, and it is
  written after that turn. A message already waiting in the queue goes
  first. A compaction that finds no summary ready waits for one: when the
  turn before ended under `background_percent`, when a quick follow-up
  stopped its summary, when one long turn reaches the budget a second time,
  when the next turn folds a long task differently than its end suggested,
  or when `/compact` follows a task that was over the budget by itself. A
  worker on its own server or port, or another model, writes during the turn
  as long as the other tier answers. When it takes over the turn itself, its
  summaries wait for the end of the turn too. The server is the one that is
  called: a key with a host of its own (`credentials.<id>.base_url`) counts
  by that host. A hosted service answers calls side by side, so there the
  summaries are written during the turn as usual. Hosted means an `https`
  address with a public name. An IP address, a name without a dot, and a
  name ending in `.local`, `.lan`, `.internal`, `.home.arpa` or `.ts.net`
  count as your own. If your own server has a public name,
  `background_percent: 0` keeps summaries away from its answers, and each
  compaction then waits for its own. On a server with one slot, the summary
  after a turn can push the chat's prompt out of the cache, so the next
  answer reads it again; `background_percent: 0` avoids that. All this looks
  at one chat: to keep other chats' calls apart on the same server, use
  `model_concurrency` (TD-5512).
- **Recent files.** After a compaction, the files read (`fs_read`), written
  (`fs_write`) or edited (`fs_edit`) in the folded turns are read again from
  disk, newest first, and go under the summary, headed
  `[Recent files, read again after compaction]`. At most `reinject_files`
  files and `reinject_tokens` tokens, and never more than half the room left
  under the budget, so the files cannot bring the next request straight
  back to it; the last file that fits is cut, with a note. A file the kept
  turns read or changed too is left out (it is still in the prompt), and so
  is any file outside the workspace, any file an `ask` or `never` rule over
  the built-in reads matches (§4.4), and anything that is not UTF-8 text.
  A later compaction folds only the summary itself, never an old copy of
  the files.
- **Long turns fold (TD-5460).** Compaction never cuts inside the turn
  that is running, so one request that runs for hours would send every
  step it took on every call. Once the turn's prompt passes
  `fold_at_tokens` (default 200,000; a model whose compaction budget is
  smaller folds at half of it), its older steps fold into one note with
  the task list, the plan you approved, what the model wrote along the
  way, and the files those steps read or changed, by name. The latest
  steps stay word for word, and so does every message you sent during
  the turn. A little before the fold the model is told it is coming, so
  it can note what it needs in its task list. Each fold shows in the
  activity pane as "N messages folded". On a small window that a long
  chat has nearly filled, a turn folds earlier and keeps fewer steps, so
  the next result still fits (TD-5576). `0` turns folding off. It is in
  Settings → Configuration → Compaction, and a model can set its own in
  `overrides.compaction`.
- **Skills.** A skill loaded with `load_skill` or `/name` lives in the
  system prompt, which compaction never folds, so its body is in every
  request after a compaction too, within its own size cap.
- The worker's calls are priced as worker calls outside the turn (as the
  memory distill is) and show in the cost meter.

| Key | Type | Default | Effect |
|---|---|---|---|
| `summary` | `model` \| `extractive` | `model` | Who writes the summary: the worker, or the app itself with no model call. |
| `summary_prompt` | string | `""` | Replaces the built-in summary prompt. Empty uses the built-in one, whose four headings the answer must carry. |
| `summary_max_tokens` | int ≥ 64 | `4096` | The worker's output cap for one summary, thinking included. An answer cut off there falls back to the extractive summary. |
| `summary_timeout_seconds` | number > 0 | `120` | How long the worker may take over one summary before the compaction falls back. Time in the app's own line, behind another summary or for a `model_concurrency` slot, does not count; time in the server's queue does. |
| `background_percent` | int 0–99 | `75` | From this share of the compaction budget, the next compaction's summary is written in the background: during the turn, or after it when one model on your own server does both. `0` is off. |
| `reinject_files` | int ≥ 0 | `5` | How many recent files come back after a compaction. `0` brings none back. |
| `reinject_tokens` | int ≥ 0 | `6000` | The most estimated tokens those files may take, before the half-the-headroom cap. |
| `fold_at_tokens` | int ≥ 0 | `200000` | A turn that runs long folds its older steps into one note, with its task list, once its prompt passes this; a model with a smaller window folds at half its compaction budget. `0` turns folding off (TD-5460). |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
compaction:
  summary: model
  summary_prompt: "Summarize for a coding agent: the goal, what was decided, every file path touched, and what is left."
  background_percent: 60
  reinject_files: 3
  reinject_tokens: 4000
```

### `consult`

The `consult` tool (TD-5119) lets the tier doing the work ask a stronger
one for help without handing it the turn. The model sends one short
question (up to 2,000 characters) and the context it picks (up to 16,000
characters: the code, the error, the plan or the options), and gets the
answer back as the tool result, cut to 4,000 tokens. The adviser sees
nothing else: not the conversation, not the workspace, and it has no tools.

- `to` is `brain` (the default) or `validator`. A brain that has the tool
  asks the validator by default; no tier can ask itself.
- A tier not listed in `tiers` is never offered the tool, and a call from
  it is refused. The shipped list is the worker only, so worker turns and
  `delegate` children have it, both kinds, since every child runs on the
  worker tier. The brain and the validator do not, unless listed.
- `max_per_turn` counts every consult of one turn, a delegate child's
  included. Past it the call is refused and the model is told to decide
  with what it has. A consult is also refused once a spend, wall-clock or
  iteration cap (§4.2) is reached.
- Each consult is a call on the tier it asks, priced at that tier's rates,
  and lands on the cost meter on that tier's line, in the turn and session
  totals (`cost_update`), and in the audit trail's model calls for the turn.
- It writes nothing and reaches only the session's own model endpoints, so
  it runs without asking (Class A, the `consult` rule). A `policy` rule can
  still make it ask or refuse it (§4.4).
- Stop ends a consult in flight, a delegate child's too: the call is
  cancelled at once and the adviser stops generating. It still counts
  toward `max_per_turn`.
- The app makes one such call itself for a stuck job: when the last review
  round (`loop.review_rounds`) comes and a check still fails, an item is
  blocked, or the agent said a second time in one round that something is
  missing; when the agent ends a job earlier while a check still fails; or
  when it stopped twice with items open and did nothing in between. A check that only an
  earlier job left, and that has not run since, brings no such call unless
  your message goes on with that job, as "continue" does also when that check is
  all that is left. When the job counts such a check, the comparison at its end names
  it, and asks the agent to run it. The app asks the brain what to
  do differently and gives the answer to the model doing the work, which goes
  on with the next round or the open item. When no advice comes, the turn goes
  on or ends as it would have. The brain sees the request, the
  goal, the todo list, the checks that have not passed with the end of what
  they printed, the last reply and the turn's file changes: at most 16,000
  characters, with keys taken out. It happens at most once a turn, the same turn
  tried again after a failure included, only while
  a tier in `tiers` does the work and the brain is another model, never past a
  cap, and it does not count toward `max_per_turn`.

| Key | Type | Default | Effect |
|---|---|---|---|
| `tiers` | list of `brain`, `worker`, `validator` | `[worker]` | The tiers offered `consult`. `[]` turns it off everywhere, the app's own call for a stuck job included. Repeats are dropped. |
| `max_per_turn` | int 1..20 | `2` | Consults one turn may make, delegate children included. |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
consult:
  tiers: [worker, brain]
  max_per_turn: 3
```

### `delegate`

A `delegate` child is a worker the agent hands part of a task to; it
returns a summary (TD-4602).

| Key | Type | Default | Effect |
|---|---|---|---|
| `max_iterations` | int, 1 to 64 | `8` | Model calls one child may make. A child that reaches it stops and returns what it has, saying it used them all. Eight suits a lookup; raise it for children that edit several files and run a test. A child's calls count against the session's own `caps` (iterations, spend, time) together with its parent's and its siblings', so a larger number here cannot outrun them. |

**In the background (TD-5299).** `delegate` with `background: true` starts the child and
returns at once, so the agent keeps working. The child belongs to the turn that started it: the
turn does not end while one is alive. When one finishes, its summary reaches the agent as a note
before its next step; if the agent has nothing left to do, the turn waits for the child without
calling the model. Stop ends every child. A child that can write always gets its own git worktree
(a workspace with no commit refuses it and says to run it in the foreground). The Plan pane lists
each child with Stop; `delegate_output` and `delegate_stop` let the agent read and end one. A
background child always honours the session's caps, even with approvals skipped, and stops at its
own limits under `background`:

| Key | Type | Default | Effect |
|---|---|---|---|
| `background.max_running` | int, 1 to 8 | `2` | Children running at once in one chat. More wait in a queue and start when one finishes. |
| `background.max_per_turn` | int, 1 to 32 | `8` | Children one turn may start; past it the call is refused. |
| `background.max_iterations` | int, 1 to 64 | `24` | Model calls one background child may make. |
| `background.max_minutes` | int, 1 to 240 | `30` | Minutes one background child may run. |
| `background.max_usd` | number above 0 | `5.0` | Dollars one background child may spend. It also never gets more than its share (`max_running`) of what the session's spend cap has left when it starts. |

<!-- verify: model -->
```yaml
delegate:
  max_iterations: 8
  background:
    max_running: 2
    max_usd: 5.0
```

### `loop`

How a long turn is held to its plan (TD-5459, TD-5466, TD-5481). `enforcement` picks how much
the loop does and `goal_check` how often the work is compared with the goal, so one build can
compare the ways of running a turn.

| Key | Type | Default | Effect |
|---|---|---|---|
| `enforcement` | `enforce`, `remind`, `off` or `end_check` | `enforce` | `enforce`: the model writes a goal (the request in its words, what top quality means, how it will be checked) before any call that changes the work (a change without one comes back unrun; ignored twice, one request offers only `task_list`, and if that brings no goal the app writes it from the user's own message and the work goes on; in a chat the model may also answer in words, and the ending then says what did not run, TD-5524; in a chat that has had a goal, the first five replies of a turn that change something run without one, so a small follow-up needs no goal and no list; with `review: basic`, and under `end_check`, a chat is asked for a goal only once), and is asked whether the work meets it, as `goal_check` sets; a change with no todo list yet asks for one, starting with every item the user's message names (such a follow-up at the sixth reply with changes; a turn that changes nothing is not asked, TD-5594, but with `review: basic`, and under `end_check`, the third tool call asks, too); the list rides at the end of every request with the next open item; a turn that ends with items open is sent back to the next one (twice in a row with nothing done in between ends it as "Needs you", with the open items named; "continue" goes on with them); and when every item is done or blocked, review rounds check each item again until a round changes no file outside the scratch folder, or `review_rounds` rounds have run. Whether a round changed something is read from the files, at its start and at its end (TD-5594): what it put in and took out again is no change, and a page built of files in the scratch folder is one. Where nobody can look (the first look takes more than 3 seconds, the disk is full, the file lies outside the project), the round's own calls say it. With `review: punch_list` a job of one item gets no review round: once the item is done and a check passed on the files as they are, its end is compared with the goal, and that is all. When it changed a page, a picture or a document, the model must also have looked at it after the last change, or the review comes. `remind`: nothing is blocked or pinned; the next request carries a one-line reminder when work began with no list, or the list has not changed in 10 tool calls, and the model decides when it is done. `off`: the `task_list` tool is offered, nothing more; an unquoted `off` works too (YAML reads it, like `no` or `false`, as false, which counts as `off`). `end_check`: the goal is required before any change, the list is asked for and pinned, and the first time the model ends the turn it is asked once to check the work against the request. The tool's description is worded for the mode. |
| `goal_check` | `per_item` or `per_change` | `per_item` | Used only with `enforcement: enforce`. `per_item`: when the model marks a todo item done, it is asked once whether the item does its own part of the goal, to the goal's quality (what other items still have to do does not count against it), and which check it ran or what falls short (yes, no or not sure). Yes counts only when a check that passed ran after the last edit (a write, an edit, a delegate or a workflow). One case is left out (TD-5609): a step that did something the app cannot read (a script, `git push`, a tool of a connected service), edited nothing, ran no test, build or lint, used no browser or desktop tool, and was looked at afterwards is not made old by a report that another step writes: a new document (`.md`, `.rst`, `.adoc`, `.tex`, `.org`) in the project's own folder, where no other of its kind lies besides the likes of `README.md`. What counts as looked at is a file or a folder that was read, a page that was fetched, or a command that says it only asks (`git log`, `./mail --sent`), and not a second script. Any other edit since then, or a script that another step ran, makes it old. The report itself still needs its check. Where the app asks for a check, it names the step's own only when every word of it says that it tests, builds, lints or only looks; a script of the project's own (`./run_tests.sh`) only where the step edited something. A command passes when it exits 0; one that exits with another code leaves the item open with that code in its note, and edits still run so the model can fix what it found (TD-5502). A check sent to the background counts once `shell_job_output` shows it ended with 0. An exit code that the command prints last (`npm test; echo "exit=$?"`) is the check's own. After a pipe that is the code of its last command; the first one's, `${PIPESTATUS[0]}`, counts only with bash, since no other shell knows it, and the shell tool runs `/bin/sh`, which on many systems is not bash. A check is a shell command the read-only list does not cover (tests, a build, a script), a browser or desktop tool, or a look: reading, listing or searching with the file tools, or a command of the read-only list that exits 0. After edits to known files the look has to be at one of them or at a folder that holds one (a search that finds nothing, or whose filter leaves the file out, shows none); with no edit since the last check, or after a delegate or a workflow, any look counts. A look never makes up for a check that failed since the last edit, nor for a test or a build that still runs in the background, and it is no check for how the job ends (below). A yes with no such check counts as not sure. The answer is the first word of the reply with a comma, colon, dash, full stop or line end after it ("Yes, the tests pass"); "No problem" or "Yes the tests pass" is no answer, and the model is asked again, in both settings. No or not sure reopens the item with the reason in its note, once for each change; nothing is undone. When the model marks the same item done again (the same text, or the same words in another order) and no change was seen since it was reopened, it stays done, its note keeps what fell short, and the comparison with the goal at the end of the job names it; until that says the goal is met, this job, and a later one that goes on with the same list, ends at best as "Done, not checked". Marked done anew once something has changed, it is asked about again, and a yes settles it too; where only a check was missing, so does a test or a build that passes later. It is not asked about with the items that are marked done after it. A change is an edit after which the files are not as before, a delegate or workflow that took effect, or a check that ended differently than its own last run (the first check counts, and so does the first that fails after others passed). Files in the chat's scratch folder or in a temp folder outside the workspace are none, and a command that does not say which files it changes (`git checkout`, `tar`) counts each time. `per_change`: after each step that changed the work, the model answers whether it brought the project closer (closer, not closer or not sure); a step that is not closer is undone, what its commands changed too, unless the model says why it stays (a file that something else changed as well is left alone and named), and marking an item done is asked as well. In both, after a not sure, edits wait until a check runs or the model answers no: then it has said what is missing and may work on it. An edit in the same reply as that not sure still runs: it was written before a check was asked for, and in `per_change` it joins the step that waits. A look that finds nothing, or that a file is not there, lets edits run as well, and so does the item's own check when the app named it and it was run word for word, or, once an edit came back for want of an item's check, any look; none of these is a check for a yes. An item that stays done lets edits run too. In `per_change`, a step answered not sure stays open until its check or the next change, whose batch joins it: the answer after that is for both, and not closer undoes both. A look lets edits run and asks nothing again. Not sure once more, with no change seen since the last not sure (a change as above), leaves the step as it is, and the work goes on; the next question about a step comes with the next change. |
| `review` | `punch_list` or `basic` | `punch_list` | How the todo list is written and checked under `enforce` and `end_check` (TD-5482); `remind` and `off` read the same under either. `punch_list`: every concrete thing the request names is its own item with a check, down to a detail or a placement ("the sign hangs above the door"). Each review round (and `end_check`'s one check) starts with the whole, whatever kind of work it is (TD-5555, TD-5600): for visual work a fresh screenshot of the view a person opens on, at 1280x720 and on a large screen, for a website also at phone size, compared with the last one; an app or a website used from the first screen to the end; a report read as its reader does; code read as one change and called as it is really called. It adds a todo item for each change that would make the whole clearly better, surroundings included. After a small change to something that exists it only sees whether that fits the rest. What a person would see, run into or be misled by comes first, and a fault that nobody would ever see is named in the reply and not mended. It then re-reads the request and adds any missing item, and checks each item on the work as it is now, by the kind of work the model sees: for visual, UI or 3D work, fresh screenshots and close-ups of each named part from several angles, compared with earlier ones, and for 3D a script that reports the gaps and contacts between objects (what should rest on something touches it, what should not intersect does not); for code, the tests that cover each item; for an app, launching it and using each flow. Only a shell command the read-only list does not cover, or a browser or desktop tool, counts as a round's check, and a command only when it exits 0 (TD-5502): a round with none is asked once to run its checks or fix what the command found. Reading files alone is no check, and neither is a command that failed, was refused, ran out of time or is still running in the background; one sent to the background counts once `shell_job_output` shows it ended with 0. From the second such round on the model is told which files the job changed since the one before began, and finds them as they were in `.tst/scratch/<chat>/before/`, to compare and to copy back what was better (TD-5600). Files that git ignores, `.env` and the like, and files that you or another chat changed too are not among the copies; the folder goes when the turn ends. In a review the goal stays as it was: the model can add to how it is checked, and only a message of yours makes it another goal. `basic`: the wording from before this setting, and any tool call counts. Use it to compare the two. |
| `review_rounds` | integer, 0 or more | `5` | Used by `enforcement: enforce`. The most review rounds a turn gets: after that many, the turn ends even when the last round still changed files (TD-5485), and as "Needs you" when an item is still open or blocked, or a test, build, lint or type check that failed has not passed since (TD-5521). Some models keep making small edits round after round, and a round that changes the work otherwise earns another. The same command line run again in a later round is no change, nor is what the round put in and took out again. `0` means no limit. |

**How a job ends** under `enforcement: enforce` with `review: punch_list`. The reply that ends a job
says on its last line whether the goal is met, and each review round asks for that line in the reply
it asks for anyway. The line counts only once the app has asked for it in the same turn, and only at
the end of the reply: a report's own "Goal: not met, 40 of 50 sold" is part of the report. When nothing
is missing the app asks for only `Goal: met`: a reply that is only that line goes out of the chat again,
with the question, and the reply before it stands. So does a reply that says the same as the one before
it, or nothing but the app's own words: only its line about the goal counts, when the app had asked for it.

These lines are between the agent and the app (TD-5607). Once the app has asked, neither the line about the goal
nor the first line that answers a question about a step is in the chat, in a chat opened again, in a copied reply or
one read aloud, in the search, a notice, a mail, Telegram or the report of a scheduled job. The same goes for a reply
that begins with `Goal: met` or `Goal: not met`, alone on the first line and with the report below it. The app still reads only the end of
the reply, and any other line about a goal above the last one stays part of the report. A line behind a sentence or in
a code block is no answer, and neither is a bare "Goal: met" in a turn where the app has not asked (TD-5612). Both stand in the
reply's thinking and in the chat's log. So does what the agent says of its checks when it is asked at the end, says that the goal is met and
has changed nothing since: a reply no longer than the report goes, and of a longer one the lines that tell of the checks. When it needs
you, waits or is not finished, what stands above the line is shown. Out of every reply to the app, about a step as at the end, go the lines that say
nothing but how far the work is ("Step 2 of 2 is done and the goal is reached"), in a job of one step too. What it answers to you meanwhile is shown. When its report was wrong, or it changed something, it writes `New reply:` and the
corrected report below that line. So it does when the report does not name what it made up or assumed (TD-5600). The chat keeps the first one and shows the new one under "This replaces the
reply above:", and only the new one is sent on. What the agent did after its report is folded below it, under
"From the last check". What the agent says of its steps when the app has asked nothing is not taken out.

- `Goal: met`, also as "Goal met", "The goal is met", "Goal: achieved", "completed" or "done", and
  "Objetivo: cumplido": the turn may end, an approved plan it carried out is closed, and so are the items the app
  itself put on the list for this job. One it put there for an earlier job is for the agent to tick. The same line
  may say that nothing is missing, that the checks passed or that the work is done ("Goal: met. Done."), and so may
  the lines below it ("Not done: nothing"). It may also name the file the work was saved in ("Goal: met, the page is
  saved in `site/index.html`", TD-5557), and then the reply stays in the chat. The app looks for that file, from the
  project folder: when it is not there or is empty, the agent is told so and asked once, and when it says the same
  again the job ends at best as "Done, not checked" with that file named. With more than that
  on the line, or with a "Not done" part in the reply, the agent is asked once whether that was part of the request;
  when it says the same again, the job ends at best as "Done, not checked" and the plan stays open.
- `Goal: not met, <what>`, also "Goal: partially met, <what>": what is missing goes on the todo list and the agent carries on, within
  `review_rounds`. While steps from before your message are open, the first such answer goes on no list: the agent is
  told which steps those are, to do now what your message asks for, and to leave what it does not ask for. When it
  names only such a step again, it is told so once more: your message may ask for it after all. The time after that
  this job has all it needs, and it counts as met. Anything else goes on the list then.
- `Goal: needs the user, <what>`: the agent is told once that the request, and a plan you approved, is
  its go-ahead. When it says so again, the turn ends as "Needs you" with that on the list as blocked.
  When it names only a step from before your message, by that step's own words, and gives no reason or the one the
  step had, this job has all it needs: it counts as met. The step's words end at a dash, comma, colon or bracket, or at
  an "and" that only an explanation follows ("and I can't put it right"); the rest is the reason. Other
  words, or a reason that is new ("it still says permission denied"), are news: they reach you like any other need,
  and a step that waits for the same takes the new reason, so that it does not stand on the list twice. While
  steps from before are open, the question names them too, and says that what your message does not ask for does
  not count.
  When your message has a word of the step, small words like "the" or "your" aside, it may bring what the step waits
  for ("The photo is in the folder now", for "Photo of the shop"; "The key is in .env", for "API key for the map"). If the agent says that it still needs you for it, that is news too,
  and the job ends as "Needs you". After a message without such a word the step is named as from before, each time
  the agent says so.
  Each need on the line goes to the step it shares the most words with. A step takes one of them; a second need of the
  same step gets a place of its own on the list, and so does one whose step is finished. What only stands before a
  colon ("Review: prices", "Review: contact page") does not make two steps the same.
- `Goal: waiting, <what>`: nothing is left to do now, and what is missing comes without you, such as a letter. The
  job ends in the same way. The card "Waiting" says what for, or "Write to me when it is finished." when the agent
  named nothing. Nothing in the app wakes the agent for it, so the card has the button "It's finished, go on", which
  sends "It's finished. Continue." Only a background command that the chat waits for wakes it (`wait_for`).
- A blocked step has its reason in `note` and one sentence to you: `ask` says what you are to decide, give or do,
  `waits_for` what else it waits for. The card says that sentence.
- An item that stayed done though it fell short (see `goal_check`) is named in that question with its
  reason. `Goal: met` settles it; without that, the job's ending names it as "Left as done".
- No such line: the agent is asked for it twice (once in a turn without a list). Then the job ends at
  best as "Done, not checked", or, when the reply has a "Not done" part, as "Needs you" with that part
  on the list. "Not clear" under the ending says what was open, and the next "continue" is held to it.

A turn that changed something without a list, or whose changes came back unrun, is compared with your
message in the same way, once. The comparison names the steps the agent dropped in the turn, with its
reasons. No other wording in a reply is read as an answer. The chat shows no comparison, only a step that was taken
back, with its files.

When all a turn's changes came back unrun and none was made after that, `Goal: met` is answered once:
the change was never made. When nothing follows, the turn ends as "Done, not checked" and names under
"Left open" the files it was to write. What the files hold decides: a script that wrote one of them
counts, a command that left them as they were does not. "Continue" is held to it while they are missing.

A turn that changed nothing, however much it read, and whose reply ends by saying what the agent will do
next ("I'll build it now") is asked once, out of sight, to do it now if your message asks for that work.
If you asked only for an answer, an explanation or a plan, or said not to change anything, the reply stands,
also in the report of a scheduled job. "Moving on to the chart." and "Sigo con ..." are such a promise as well. Words
that name nobody who does it ("The chart is next.") count when the turn made a call or a step from before your message
is open. A question may well be answered that way: to a message that ends with a question mark, and with no call
made, they count only when the reply has a word of such a step.
Words after a command that came back because no goal was written get the same question, and a turn gets it
once, whichever came first. After that the words are the end, and "Not run: ..." names the command.
Words in quotes, in code or in a letter it wrote for you do not count, nor does a rule for the chat ("from
now on") or another day ("on Monday").

A question of the app's that gets no answer costs the turn nothing. When the replies to it are empty, the
model's server refuses the call, or a cap you set is reached, the question goes, and the turn ends as it
would have without it: with what is open named, and at best as "Done, not checked" when the work was not compared.
A review of the finished list that gets no answer is such a case: "Not clear" names why no answer came (no credit
left, the request was refused, the model sent nothing), and "continue" goes on from there.

A turn that failed and is tried again is the same turn: what it did before the failure is compared, and
counts for how the job ends.

**Steps from before your message** stay on the list and do not change how the new job ends: the
comparison tells the agent so. They are named under it once, as "Still open from before", and then no more until
a "continue". One that a later message names, and that is left undone, is named again, and so is one the agent says
again it needs you for. Sent again as it was, a
blocked one still waits. A step that your message seems to name, with all of its words, is pointed out in the
comparison. Whether you ask for it, or say to leave it, is for the agent to say: it does the step, or says
`Goal: met` and the step is named as from before like the others. Without either the job ends at best as "Done, not checked". Their goal is not the new job's either: the agent writes
one for your message, or the app does. "Continue", "yes, continue", "keep going",
"finish it" and the like, "It's finished. Continue." from the button of the card "Waiting", or "sigue" and "continúa con el trabajo" in Spanish, as the whole message, make them this turn's work, with an approved plan that
is still open and what a job left without a clear end. A message you type into a chat that paused over
repeated calls counts the same way: "continue" goes on with the open steps, any other is what the turn is about from there. After any
other message that the agent only answered, in fewer than three calls, it is asked, out of sight,
whether the message wants that work: if so, it takes the work up; if not, the turn ends there. That
question comes once for the same work, and again when something in it changed or when a message names one of the
steps. Between that, the list
in view says which step waits, and that an answer to it means going on. An approved plan, and what a
job left without a clear end, stay named under each turn's end until the plan is carried out, or until
the agent was asked about what was missing and says `Goal: met`. "Continue" with nothing open but
steps the last job dropped names those once, and the agent decides.

**A step leaves the list** as `done`, or as `dropped` when the job goes without it. One that cannot be
done from here is `blocked`. The last two say why. A step that is still open and left out when the
agent sends its list again stays on it. The end of the turn names what was dropped, and an approved
plan with no step on the list is named as "Left open" too.

**The card at the end** is a title and at most one plain sentence (TD-5607). The first of these that fits is shown:

| Title | When | The sentence |
|---|---|---|
| Needs you | a blocked step has an `ask`, the agent says that it needs you, or there is no goal | the agent's question; "2 more things" below it when there are more. What was held for the end comes first, as "May the agent run `npm publish`?", and then only what you can answer there counts (TD-5612) |
| Not finished | the goal is not met, a check fails, a file has two versions, a file was never written, or steps are open | what is missing in the agent's words, or one of the app's own, such as "A test still fails, so it may not work." |
| Waiting | what is missing comes without you (`waits_for`) | what it waits for, or "Write to me when it is finished." when the agent named nothing; with "It's finished, go on", unless a background command wakes the agent |
| Done, not checked | nothing shows that the result is right | why, such as "notes.md was changed after the last test." |
| Done | a check passed after the last change | none, or "One part was left out." or "An older test still fails." |

The sentence is the agent's whole one, also behind a dash or a "but". Several short ones are joined with semicolons as
long as they fit in about 160 characters. Else the first one ends with "…", and the Plan pane has them all. A job that
is done and showed you nothing is asked for its answer once, and when none comes the sentence is "The agent wrote no
answer." When you write while a job runs and it is stuck, the agent goes on with your message. If it only answers
that, the card still names the job's open steps and the test that fails (TD-5612).

A plain answer has no card. A turn that failed, was cut off or was stopped says so as before. The card names no
step and repeats neither the goal nor a reason of the app's own. All of that is one tap on the title away, in the
Plan pane: each step with its question and its reason, the checks that failed, the files changed since, and what is
left from an earlier job. The notice, the alerts, a mail, the row of a scheduled job, the list of chats, the line
above the message box, a screen reader and `tst run` say the same title and sentence.

**What the end of a turn leads to** depends on whose the steps are that are not done
(`core/tstd/turn_end.py` has the whole table). Nothing here waits for you: the turn ends, and
its card says it, and the Plan pane names what is open:

- Steps the agent put on its list, or took up: it is sent back to them, and the turn ends as
  "Needs you" when it ends again and did nothing in between.
- Steps that are open because of the app: it opened them again after the agent had ticked them off, or
  kept them when a later list left them out. After `Goal: met` with work done since, those of this job are done.
  Without work the agent is asked about them once, by name. When it says `Goal: met` again, the job ends
  at best as "Done, not checked" with them named as "Left open". "Continue" takes them up, and may end
  the same way. That lasts until the agent sends such a step in a list of its own.
- Blocked steps: the job ends as "Needs you". Once you have written since, the agent is asked about
  them once, by name: do them, mark what is done as done, or say what they still wait for. Those that
  still wait when it says `Goal: met` are named as from before.

<!-- verify: model -->
```yaml
loop:
  enforcement: enforce
  goal_check: per_item
  review: punch_list
  review_rounds: 5
```

### `tools`

Which tools go in every request to the model (TD-5483). TST Desk has about 57 builtin tools,
about 42,000 characters of definitions. Most turns use a few of them, and the rest still cost
prompt tokens on every call. With the core set on, a request carries only the core tools, the browser tools while
the agent has a browser, and `tool_search`; every other tool is named in `tool_search`'s description
with a one-line summary, and the agent loads the ones it needs. One setting picks the behaviour, so one build can compare
the two.

| Key | Type | Default | Effect |
|---|---|---|---|
| `core_set` | bool | `true` | `true`: every request carries `fs_read`, `fs_list`, `fs_grep`, `fs_write`, `fs_edit`, `shell`, `shell_job_output`, `shell_job_stop`, `wait_for`, `web_search`, `web_fetch`, `task_list`, `ask_user`, `send_file` and `tool_search`, and the `browser_*` tools whenever the agent has a browser (on macOS the app is running, on Windows and Linux a Chrome, Edge, Chromium or Brave is installed; `browser_check` wherever one is), so the agent uses it rather than writing a browser script of its own. With no browser (`tst run` with no window) they are left out, as before; if the browser comes mid-session, its tools go at the end of the list. Every other tool (the desktop tools, `delegate`, `workflow`, `consult`, the GitHub tools, `show_artifact`, `session_search`, the schedule and steering tools, language-server and plugin tools) is listed by name and first sentence in `tool_search`'s description; the agent loads one with `tool_search` (keywords, or `select:<name>`), or by calling it by name. A loaded tool goes at the end of the list and stays for the rest of the session, through compaction and a restart, so the earlier definitions never change and the provider's prompt cache holds. Plan mode loads `exit_plan_mode`, and the first skill the agent may use loads `load_skill`: before that neither is sent or named (TD-5595). Ultracode loads `workflow` and `delegate` with `delegate_output` and `delegate_stop`; a message that names a worker as `@name` loads `delegate` and its two job tools. Computer use still hides the desktop tools when it is off or stopped, loaded or not. `false`: every tool goes in every request, as before. A tier's `deferred_tools` (§2 "A tier") applies either way, the browser tools included. On a coding turn in `tst run` the request goes from 42 tools (about 35,200 characters, 8,800 tokens) to 14 (about 18,700 characters, 4,700 tokens); in the app with the browser there, from 50 tools (about 37,600 characters, 9,400 tokens) to 22 (about 21,100 characters, 5,300 tokens), and with computer use on as well, from 56 to 22. `browser_check` (TD-5591) came later: one tool more in each of these, with about 2,000 characters, 500 tokens. A model with a window of 32,768 tokens or less starts with `fs_read`, `fs_list`, `fs_grep`, `fs_write`, `fs_edit`, `shell`, `task_list`, `ask_user` and `tool_search`, whose description names the others, the browser's too, by what they are for; the tools for background commands load when one starts (TD-5595). |

<!-- verify: model -->
```yaml
tools:
  core_set: true
```

**Names from other tools (TD-5498).** Models learn other apps' tool names, so a call to `read`,
`write`, `edit`, `grep`, `glob`, `bash` or `todo_write` runs as `fs_read`, `fs_write`, `fs_edit`,
`fs_grep`, `fs_list`, `shell` or `task_list`, and `file_path`, `start_line`, `context_lines` or
`timeout` as `path`, `offset`, `context` or `timeout_secs`. On a tool that only reads, a
whole-number argument with a word added (`limit_by`) is read as that argument. The call gets its
real name before anything judges it, so your `policy` rules, the approval card, the goal gate, the
audit log and the transcript all show the tool that runs, and a rule for `fs_write` covers `write`.
A tool that really has that name, such as an MCP server's, always wins. Any other unknown tool or
argument is refused with the nearest real name and the arguments the tool takes, and arguments
that are not valid JSON are refused with where they broke. Nothing has run in either case.

### `model_concurrency`

One count per model server, shared by every chat, delegated worker,
workflow task and scheduled run in the daemon (TD-5269). Without it the
only limit was inside a single `workflow` call, so two chats and a
scheduled run could all ask one local server at once.

| Key | Type | Default | Effect |
|---|---|---|---|
| `loopback_default` | int 1 to 64, or null | `null` | Calls at once for a server on this computer. `null` is no limit. A single GPU usually wants 1 or 2. The `config.yaml` a new install starts with says `2`; a file from before this section existed has no such line and so no limit, and nothing adds one to it (TD-5282). |
| `remote_default` | int 1 to 64, or null | `null` | The same for any other server. |
| `endpoints` | list of `url` + `max_concurrent` | `[]` | A server named by URL gets its own number in place of the default for its kind. |

A server is its scheme, host and port: every spelling of this computer
(`localhost`, `127.0.0.1`, `::1`) on one port is one server, whatever the
path, model or key. A call waits for a free slot and holds it for one
request only, a streamed reply until the stream ends; the wait between
retries is spent without one. `workflow.max_parallel` still caps one
workflow call; this caps everything together.

<!-- verify: model -->
```yaml
model_concurrency:
  loopback_default: 1
  remote_default: null
  endpoints:
    - url: http://127.0.0.1:11434
      max_concurrent: 2
```

### `workflow`

The `workflow` tool (TD-5195) runs several workers at once on independent
pieces of one job. The model may call it only while the session's
Ultracode switch is on (the model picker's Ultracode row, or
`session.default_ultracode`); with the switch off the call is refused and
nothing else changes. The tool is in the model's list either way, so
flipping the switch never changes a request's tools or system message.

- Each task is one `delegate` child (§4.2): `kind` `worker` (the default)
  or `research`, an optional named worker (`agent`, §4.11) and an optional
  `label` for the results. Workers see neither the conversation nor each
  other, so each task must say everything it needs.
- With two or more tasks, every `worker` task gets its own worktree branch,
  so no two workers edit the same files. In a folder that is not a git
  repository with a commit, those tasks are refused and `research` tasks
  still run.
- With `check` on (the default), each task that finishes is checked by a
  separate read-only child on the validator tier, against the files and
  the writer's branch, before its result comes back: `confirmed`,
  `doubtful` or `wrong`, with up to five lines of reasons. A check with no
  verdict, or one that did not finish, is `not checked`. A failed task gets
  no check. The model gets every result, in task order, in one capped
  reply.
- Every worker and checker is a model call on its tier, priced at that
  tier's rates and held to the session's caps (§4.2). The call asks for
  approval like `delegate`. In plan mode a call with any `worker` task is
  refused whole; a call of only `research` tasks runs.

| Key | Type | Default | Effect |
|---|---|---|---|
| `max_parallel` | int 1..16 | `3` | Workers running at once. Size it to what the worker model's server can serve side by side. |
| `max_tasks` | int 1..32 | `8` | Tasks one call may hold; a call with more is refused. Tasks past `max_parallel` wait for a free slot. |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
workflow:
  max_parallel: 2
  max_tasks: 4
```

### `model_refresh`

What **Refresh from servers** does in Settings (§3, TD-5185) also runs by
itself (TD-5197): about 30 seconds after the daemon starts, then every
`every_hours`, for every model in the catalog. It follows the same rules as
the button, so it never guesses a model or writes a number the server does
not publish. It runs beside the chat, never on a turn: a turn never waits
for it, and a server that is down leaves that model's numbers as they were.
When it changes something, Settings says so under the role ("Updated
automatically: input price, output price.") and the log has a
`model card refreshed` line with `auto: true`.

It runs only while **Settings → About → Check online in the background** is
on (ENTERPRISE-04), the one switch for the app's own background calls, which
also covers the release check. That switch is `automatic` in the data
folder's `update.yaml`, read before every pass. `auto: false` here turns off
only this refresh.

| Key | Type | Default | Effect |
|---|---|---|---|
| `auto` | bool | `true` | `false` leaves refreshing to Settings. |
| `every_hours` | float 1..720 | `24` | Hours between background passes after the first. |

<!-- verify: model -->
```yaml
model_refresh:
  auto: true
  every_hours: 12
```

### `prompt_caching`

Every step of a chat sends the whole chat again. Most servers keep what they
have read and charge a fraction for it the next time, by themselves. Claude
models do so only when the request asks. Each rule names a host and the
models on it to ask for (TD-5526); the first that matches a tier counts:

| Key | Type | Default | Effect |
|---|---|---|---|
| `host` | string | *required* | The host name in the tier's address, such as `openrouter.ai`. |
| `models` | list of name patterns | *required* | The models, by name without the `provider/` prefix, ignoring case. `*` and `?` are wildcards. |
| `api` | `chat`, `responses`, `messages` or unset | unset | The API the caching belongs to. The model is asked through it. Unset is Chat Completions. |
| `cache_read_share` | float ≥ 0 or unset | unset | What reading a kept token costs, as a share of `input_price`. For a host whose model list has no prices. |
| `cache_write_share` | float ≥ 0 or unset | unset | The same for storing one. |

Where a rule matches, the steps of a chat and of its helpers go out with
`"cache_control": {"type": "ephemeral"}`, and the host then reads back
everything up to the last step. Storing costs a little more than plain input,
so calls that nothing follows (the setup test, a summary, the after-write
review) do not ask. A `cache_control` of your own in the tier's `extra_body`
is sent instead, for example with `ttl: 1h`.

Anthropic's Chat Completions endpoint has no caching, so the shipped rules for
`api.anthropic.com` ask those models through Anthropic's own Messages API
(§3.6). The shares fill in the two cache prices when a model is added and when
its card is refreshed, if the host lists none and the entry has none of its
own.

To turn it off for one model, use the **Prompt caching** switch in Settings →
Model, or `prompt_cache: false` on its tiers. A gateway of your own that
passes the marker on takes a rule here:

<!-- verify: model -->
```yaml
prompt_caching:
  - host: gateway.example.com
    models: [claude-*]
```

Your list replaces the shipped one, so repeat the shipped rules you still
need.

### `keep_prompt_warm`

A server that keeps a prompt forgets it after some five minutes. A build, an
approval or a question to you often takes longer, and then the next step reads
the whole chat again at the full price. For the models listed here TST Desk
sends the last request again every `seconds` while the turn waits, with room
for one word of answer (`max_tokens: 1`), and throws the answer away
(TD-5596):

| Key | Type | Default | Effect |
|---|---|---|---|
| `host` | string | *required* | The host name in the tier's address, such as `openrouter.ai`. |
| `models` | list of name patterns | *required* | The models, by name without the `provider/` prefix, ignoring case. `*` and `?` are wildcards. |
| `seconds` | float > 0 | `240` | How long after one call the next goes out. Shorter than what the server keeps a prompt for: most say 300 seconds. |

The calls count toward the chat's spend and its spend cap, not toward the cost
of the turn, and the audit log has each of them with the source `keep`.
Nothing of them shows in the chat. They go out while a command or another tool
runs, while an approval or a question waits for you, and while the turn waits
for its background workers; not between two of your messages, and not for the
steps of a helper.

They end by themselves:

- when the next one would bring them to what reading the chat once costs more.
  With the shipped model that is after 28 calls, some 110 minutes;
- when you press Stop, when the chat's spend cap is reached, when the computer
  slept, and when the call fails for a while (a rate limit, a server that is
  down);
- for that model until TST Desk starts again, when a call found less than half
  of the chat remembered, was answered with more than 50 tokens or was refused.

A tier is only kept when its `cache_read_price` is above zero and below its
`input_price`; `prompt_cache: false` turns it off for the tier. When every slot
of the server is taken (`model_concurrency`), the call waits for none.

The shipped list has the models it was measured with. With Kimi K3.2 Flash on
OpenRouter 98.6 % of a chat of 17,650 tokens were still remembered after 20
minutes, and nothing without the calls; one of them cost a 29th of reading the
chat anew. A server that does not start its five minutes anew when a prompt is
read gains nothing by it: there the first calls find nothing and end.

<!-- verify: model -->
```yaml
keep_prompt_warm:
  - host: openrouter.ai
    models: [kimi-k3.2-flash]
    seconds: 240
```

Your list replaces the shipped one here too.

### `vision_models`

A tier with no `vision` line takes images when its model does (TD-5435). The
answer comes from, in order:

1. **The model's server.** Its model list says whether the model reads images,
   in one of three forms: OpenRouter's `architecture.input_modalities`
   containing `image` (or its older `architecture.modality`, such as
   `text+image->text`), a `"vision": true` or `false` on an OpenAI-compatible
   `/v1/models` row, or LiteLLM's `model_info.supports_vision`, on the row or
   from the gateway's `/model/info`. The list is read when TST Desk asks for
   it anyway: the model refresh (Settings' **Refresh from servers**, and the
   background pass in `model_refresh` above), the Add a model list and
   **Find models on this computer**, and a loopback tier's model discovery
   (§3.4). **Refresh from servers** also asks the server of a role with no
   `slug`, which has no model card, for the model it serves. One more case
   asks: an image refused because the tier's server has never been asked
   about the model. The refusal says the model "hasn't been checked yet" and
   that its server is being asked now, and the list is fetched in the
   background, so sending again a moment later follows the answer. A message
   never waits on a request. When the list does not name the model (an
   OpenRouter `:nitro` variant, say), or asking fails (no `/models` route, a
   refused key, a server that is down), that is remembered too: the next
   image is refused saying so, with how to set `vision: true`, and nothing is
   asked again until **Refresh from servers** (or, for a role with a slug,
   the background pass) asks. A refusal promises a retry only when it has
   just started a check.

   The last answer for each server URL and model is kept in
   `model-vision.json` in the data folder, so it holds after a restart; a
   later list that says otherwise replaces it. A server that stops
   publishing the field (a row with no word on images) keeps the last answer
   until you press **Refresh from servers**, which takes the row as it is
   now, or set `vision` on the tier yourself. The background pass and the
   other lists keep it. A list that names exactly one model also records it
   as the model served at that URL, so a loopback tier with no `slug` (§3.4)
   is judged by that model from the first message after a restart, before
   its first turn has discovered the model again. If that turn finds the
   server now serves a model that does not take images, the image is taken
   out of the message before any request, and the turn ends saying why.
2. **Its name**, when no list has said: the name with any `provider/` prefix
   removed, in any capitals, matched against these patterns (`*` and `?` are
   wildcards, as in `deferred_tools`). The shipped list (see `config.yaml`)
   names only families whose every model reads images: OpenAI's GPT-4o,
   GPT-4.1, GPT-5, o1, o3 and o4-mini (not o1-mini or o3-mini); Anthropic's
   Claude 3, 3.5 Sonnet, 3.7 Sonnet and every Claude from 4 on (not 3.5
   Haiku); Google's Gemini 1.5, 2.0 Flash, 2.5 and 3 (not the speech models)
   and Gemma 3 from 4B up; xAI's Grok 4; Meta's Llama 4; and the open vision
   models: any name with `-vision` (Llama 3.2 Vision, Phi-3.5 Vision, Granite
   Vision, Grok 2 Vision), Qwen-VL, Pixtral, LLaVA, MiniCPM-V and Moondream.
3. **Otherwise off**, as every tier was before this key existed.

`vision: true` or `vision: false` on a tier always wins over both, so a
config that sets it behaves as it did. The chat's attach button and the
daemon's check follow the same answer, and so does `fs_read` (TD-5130).
Settings → Models shows each role's answer under its model card, and where
it came from: "Images: on. Its server lists the model as taking images;
vision is not set.", or "off until checked" while no list has named it.

<!-- verify: model -->
```yaml
vision_models:
  - my-vl-model
  - acme-*-vision
```

### `shell`

The shell commands that run without asking (TD-5103). Every other shell call
asks, as in §4.1. The list is fixed in the daemon: `shell.read_only` can drop
entries or switch the whole list off, and naming anything that is not built in
is a load error, so this file can never widen what auto-runs. So is a key it does
not know (TD-5160): a misspelt `enable: false` or `readonly:` would otherwise
leave every entry on without a word. Changes apply to
sessions opened after the daemon reads the file; restart the daemon after
editing it.

| Key | Type | Default | Effect |
|---|---|---|---|
| `read_only` | mapping | see below | The read-only command list. |
| `sanitize_env` | bool | `false` | When `false` (default), interactive shells keep user developer environment variables while stripping `TSTD_*`/`TST_DESK_*` daemon secrets. Set `true` to strip all secret-shaped environment variables from interactive shells. |

**How a command runs (TD-5503).** Each call starts a fresh shell in the session's workspace
folder, so `cd` and exported variables do not carry over to the next call. On Linux and macOS the
shell is `bash` where it is installed, also in the closed-off space, started as `bash -c` without your login
files; without bash it is `/bin/sh`, where `[[ ]]`, `source`, arrays and `set -o pipefail` do not
work (TD-5579). An unattended run's container has its image's `/bin/sh`; on Windows it is `cmd /c`. A command gets no input, however TST Desk was started: `read` and a "Proceed? [y/N]"
read end of file at once instead of waiting for the timeout. The tool's text tells the model all
of this.

**Long output (TD-5499).** When a command prints more than the result has room for (at most
50,000 characters, fewer on a small tier), the model gets the start and the end of each stream
instead of the start alone. Standard output and standard error each get half of the room, and
what one does not need goes to the other, so the exit code, the last lines of the output and the
last lines of standard error always show. The line where text was left out names a file with
everything the command printed:

```text
… [truncated: 156421 of 200184 characters are left out here; the full output is in /work/app/.tst/scratch/<chat id>/shell-stdout-1f0c9a2b.txt]
```

`fs_read` and `fs_grep` open that file like any workspace file; name it as `fs_grep`'s `path`,
since a search of a whole folder skips files over 2 MB. A line of more than 1,048,576 characters
is broken there, and one of more than 8,192 once a result has named the file. Tokens, keys and passwords in the file are masked
as they are in the logs. There is no limit on the file's size and nothing deletes it: it lasts as
long as the chat's scratch folder. An output that fits is not saved. If the file cannot be
written, the line says why.

#### `shell.read_only`

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `true` | The one key that turns the list off: `false` and every shell command asks again. |
| `commands` | list of entries | all 16 | Read-only entries (`program` or `program subcommand`) allowed to auto-run as Class A without asking. Built-in defaults include `ls`, `pwd`, `cat`, `head`, `tail`, `wc`, `file`, `stat`, `git status`, `git log`, `git diff`, `git show`, `git branch`, `rg`, `grep`, `find`; you may narrow or extend this list with additional safe commands. |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
shell:
  read_only:
    enabled: true
    commands: [ls, cat, head, git status, git diff, rg]
```

<!-- verify: model-invalid -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
shell:
  read_only:
    commands: [ls, "rm -rf /; bad"]
```

**What qualifies.** A command runs without asking only when every command in
the line is one of the entries above, joined by `;`, newlines, `|`, `||` or
`&&`, and all of these hold:

- Words are plain (letters, digits and `_ - . / : = , + @ %`; `~` and `^`
  inside a word, as in `HEAD~1`) or quoted, with no `$`, backtick or `\` inside
  double quotes. A redirect (`>`, `2>/dev/null`, `<`), `$VAR`, `$(…)`, a
  backtick, an unquoted glob (`*`, `?`, `[`), braces, a leading `~`, a
  comment, `&`, parentheses or a wrapper such as `timeout`, `env` or
  `FOO=1` asks. Quote a glob you mean for the program itself:
  `find . -name '*.py'`.
- No option that writes, runs another program, reads a list of file names,
  or follows symlinks during a walk: `find -exec`, `-execdir`, `-ok`,
  `-okdir`, `-delete`, `-fprint`, `-fprint0`, `-fprintf`, `-fls`, `-L`,
  `-follow`, `-files0-from`; `rg --pre`, `--pre-glob`, `-z`, `-L`,
  `--hostname-bin`; `grep -R` (and BSD grep's `-S`, `-O`); `ls -L`; `wc --files0-from`;
  `file -C`, `-f`, `-z`; `git --output`, `--ext-diff`, `--show-signature`.
  A long option abbreviated to a prefix of one of these (`--deref`) asks too.
- `git` takes no option before the subcommand except `--no-pager`, `-P` and
  `--no-optional-locks`, so `git -c …`, `git -C …` and `--git-dir` ask.
  `git branch` only lists: any other option, or a branch name without
  `--list`, `-a`, `-r`, `--contains`, `--merged` or `--points-at`, asks
  (`git branch -v name` would create `name`).
- Every word, and every value an option may carry, resolves inside the
  workspace after symlinks are followed. So `cat /etc/hosts`, `ls ..` and a
  symlink that leads out of the workspace ask. A pattern that starts with
  `/` (`rg /api`) asks for the same reason. A long option's value is the
  text after `=`. A short option's starts after whichever letter of the
  cluster takes one, which the list does not guess: in `file -bm/etc/x`
  both `m/etc/x` and `/etc/x` are checked, so it asks. A cluster longer than
  256 characters asks. A word that looks like an option is checked as a
  file too, because BSD tools (macOS) stop reading options at the first
  operand.
- The program is found on `PATH` outside the workspace, and `PATH` has no
  empty or relative entry.
- For a git entry: the workspace root holds its own `.git` (a workspace
  inside a bigger repository would list files outside the wall), git is
  2.40 or newer, `GIT_DIR` and `GIT_WORK_TREE` are unset, and neither
  `GIT_CONFIG_GLOBAL` nor `GIT_CONFIG_SYSTEM` names a file inside the
  workspace.
- Some git config names a program the pins below cannot switch off. As each
  git command is classified, the daemon reads the config that command will
  see (`git config`, includes followed, so an in-tree file your config
  includes counts) and the affected entries ask (TD-5160): `git diff` while
  `diff.external` is set (or `GIT_EXTERNAL_DIFF` is in the daemon's
  environment), and `git log` and `git show` while signature checks would run
  the gpg program (`log.showSignature` on, or `format.pretty` or a
  `pretty.<name>` holding `%G`). A `%G` format word (`--format=%G?`), or
  `%(signature` for `git branch`, asks as well. If that read fails, git
  entries ask.
- For `rg`: `RIPGREP_CONFIG_PATH` does not name a file inside the
  workspace, since one line of it can add `--pre`.

On Windows the list never matches, because commands run through `cmd /c`.

**What a listed git command runs with.** git reads its own config and
attributes, and both can name a command to run. A git command the list reads
runs with `core.fsmonitor=false`, `core.hooksPath` and `core.attributesFile`
pointed at nothing, and `safe.bareRepository=explicit` (added through
`GIT_CONFIG_COUNT`, after any you set), in-tree `.gitattributes` read from
the empty tree (`GIT_ATTR_SOURCE`), `GIT_OPTIONAL_LOCKS=0` so `git status`
does not rewrite the index, and `GIT_NO_LAZY_FETCH=1`. So no attribute file
the agent can write routes a file through a filter or textconv driver your
own config names, and a hook in the tree does not run. Only
`.git/info/attributes` still applies. This holds whoever approved the command,
and whether or not the list is on (TD-5160), so `git diff` from the shell
shows raw bytes where a textconv driver would have converted them; a form the
list never reads (`git -c … diff`) is not pinned. The empty tree is the one
for the repository's object format, so SHA-256 repositories work too
(TD-5160).

A user policy rule (§4.4) still decides first: an `ask` or `never` rule that
matches stops a listed command as before. The audit database records the
entries that let each call run in `allowed_calls` (one row per call, keyed by
its `tool_calls` row).

**Rules that guard a file guard it here too.** An `ask` or `never` rule for
`fs_read`, `fs_list` or `fs_grep` (or a glob such as `fs_*` that covers one)
is a guard: the TD-5141 recipe in §4.4 names `.env` that way. While you have
any guard, a listed command asks, as any shell call does, when:

- a word names a file a guard matches, compared as written, normalized, and
  workspace-relative with symlinks followed, ignoring case: `cat .env`,
  `grep KEY ./.env`, `head link-to-env`, `grep -f.env x a.txt`; or
- it can print a file that no word names: `grep -r` (and `--recursive`,
  `-d recurse`, `--directories`), `rg`, `git diff`, `git show`, `git log`,
  and `git status -v`. Whether one of those would reach a guarded file
  can't be known before it runs.

`ls`, `find`, `git status` and `git branch`, which print names rather than
contents, and reads of unguarded files stay on the list as long as no word
names a guarded file. A command that asks this way runs on your yes, and an unattended
run takes it without asking, as it takes every Class B call. To refuse it
outright, add a `shell` rule too, such as
`{ tool: shell, args: "*.env*", effect: never }`, which refuses any command
whose text mentions `.env`.

### `sandbox`

Commands in a closed-off space, for every workspace on this computer (TD-5295). Linux only for now
(bubblewrap); what it does and how strongly it holds are in §4.13. A workspace's own
`sandbox:` section in `.tst/config.yaml` sits over this one. It may always tighten (turn the
closed-off space on, hide more paths). With `default` `on` or `require`, a workspace file that turns the
closed-off space off, excludes a command or turns on auto-run waits for your trust (§4.8), because
otherwise a command that runs without asking would run on the host.

| Key | Type | Default | Effect |
|---|---|---|---|
| `default` | `off` \| `on` \| `require` | `off` | `off`: only in a workspace that says `enabled: true` do commands run in it. `on`: every interactive shell command does, unless the workspace (trusted) says otherwise. `require`: the same, and where the closed-off space only partly holds a command is refused. Off Linux, `on` and `require` refuse every command that would run in it, never run it on the host. |
| `on_partial` | `ask` \| `refuse` | `ask` | Where the closed-off space only partly holds (Doctor's `closed_space` row says which promise is missing): `ask` puts a command that would have run unasked on an approval card that names the gap; `refuse` refuses it. |
| `auto_allow` | bool | `false` | In a closed-off space that holds in full, a command that would otherwise ask runs without asking, for every workspace. Same limits as the workspace key (§4.13). |
| `hidden_paths` | list of paths | `[]` | Added to the built-in list of paths no command in the closed-off space may read, for every workspace. |
| `network` | `deny` \| `allowlist` | `deny` | What a command in the closed-off space may reach (TD-5306). `deny`: nothing; every namespace is unshared. `allowlist`: only the websites of `closed_space.websites` and the hosts on the workspace's `boundary.network`, through a proxy of its own. A bare host allows ports 80 and 443; `host:port` allows that port; an IP address only when listed. The command gets `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` (and lower case) pointing at `127.0.0.1:3128` inside the space, which nothing outside it can reach; a tool that ignores them has no route at all. The proxy refuses a name that resolves to this computer, a link-local address or one of its own addresses. Every connection, allowed or refused, is a row in the audit database's `network_egress` table with the tool call. A refused host answers 403, and the command's result names it. SSH (`git@…`) and tools that ignore proxy variables cannot connect. For every workspace that does not set its own. |

<!-- verify: model -->
```yaml
sandbox:
  default: "on"
  on_partial: ask
```

### `closed_space`

The websites that commands reach from the closed-off space (TD-5592). **Settings → Policy → "Run
commands in a closed-off space"** is the switch for the whole of it, off unless you turn it on.
It writes `sandbox.default: on`, `sandbox.auto_allow: true` and `sandbox.network: allowlist`, and
this list the first time; it leaves every other key of `sandbox` as it is. Off sets
`sandbox.default: off`. Linux with bubblewrap only: elsewhere the switch is grey and says why. It
can only be changed on the computer itself, not from a phone.

| Key | Type | Default | Effect |
|---|---|---|---|
| `websites` | list of names, or `null` | `null` | Websites that a command in the space may reach while `sandbox.network` is `allowlist`, for every workspace, on top of a workspace's own `boundary.network`. `null` or an empty list: none. The switch writes the app's own list here the first time: public package registries and GitHub's downloads. A name allows ports 80 and 443, `name:port` that port; subdomains are names of their own. **A listed website can also receive data**: a command there can send it whatever it can read, which is the project and any file of yours that is not hidden. |

<!-- verify: model -->
```yaml
closed_space:
  websites:
    - registry.npmjs.org
    - pypi.org
    - files.pythonhosted.org
```

### `provider_retry`

How stubbornly a retryable provider failure (429, 5xx, transport) is
retried before the turn is failed. Delays back off exponentially from
`initial_delay`, are capped per-wait at `max_delay`, and honour a
`Retry-After` header when the provider sends one.

Retried, before any of the reply has streamed: HTTP 408, 429, 500, 502, 503, 504 and 529,
Cloudflare's 520 to 524 pages (its own page for a server behind it that failed or did not
answer), a refused or dropped connection, and one 400: "The `reasoning_content` in the thinking
mode must be passed back to the API." A provider sends that one now and then and takes the same
request unchanged on the next send (TD-5476). Any other 400 is the request's fault and is sent
once. That 400 also turns on the tier's `echo_reasoning` for that model, for the rest of the
session (see there).

The default, `max_retries: 5`, spends six attempts in about half a minute (waits of 1, 2, 4, 8
and 16 seconds, each up to a quarter longer). A config file that still says `max_retries: 3`
spends four attempts in about eight seconds. That covers a
blip. It does not cover a gateway serving a shared upstream pool, which
answers `429` with "temporarily rate-limited upstream, please retry
shortly" and no `Retry-After` — free and preview model slugs do this
routinely, and the attempts are spent eight seconds into a wait that needed
a minute. `max_retries: 8` is roughly three minutes of patience. After them
the turn waits for its server ("When the model server stays away" below).

An account with nothing left to pay with is never retried: a 402, or a 400, 403 or 429 that
says the balance, credit or quota is spent. (A 429 about a quota by the minute is a rate limit
and is retried like one.) A tier with `fallbacks` moves to its next backup at
once (§3.7); without one the turn ends with a card that says so. The one exception is a request
that started at a reply limit raised earlier (TD-5461, TD-5502). It costs more than the usual
one, so it is asked once more at the tier's own limit, which the balance may still cover.

Two calls outside the turn never resend a timed-out attempt: the
after-write review (`autonomy.verify`) and memory distillation (TD-5146).
Each attempt has already waited a full read timeout, the session stays
busy while it waits, and a slow local model is not faster the second
time. A stall (`stream_idle_timeout`, or `read_timeout` mid-stream,
TD-5106) counts as a timeout here too. Other retryable failures (429,
5xx, a refused connection) are retried as above. Both calls stream, so
the read timeout is the longest gap between chunks rather than a cap on
the whole answer. The first gap is the whole prompt being read, so the
after-write review's prompt is capped by `autonomy.verify_max_prompt_tokens`
(TD-5153).

A gateway can also fail inside a `200` stream. LiteLLM reports an
upstream failure partway through a reply as an in-band
`data: {"error": {...}}` event and then ends the body without
`data: [DONE]`; OpenRouter sends the same `error` object beside a choice
whose `finish_reason` is `"error"`. Either shape, and a `finish_reason`
of `"error"` on its own, counts as the failure. Before anything has streamed (an opening chunk
that only names the role, with no text, reasoning or tool call, does not count), that event is
treated as the HTTP error its `code` names: a 429 or 5xx is retried as above, and a
400, 401 or 404 is not. A `code` that is not an HTTP error status (400 to 599), or no `code`,
counts as a 502. The exception is a window refusal named by a string code such as
`context_length_exceeded`, or only in its message: it counts as the 400 it is, so it becomes
`context_overflow` and gets the one retry with a tighter window instead of being resent
(TD-5158). So does an error whose code or message says that the account's balance, credit or
quota is spent: it counts as a 402, or a 429 for a quota, and is not resent. A quota
by the minute counts as a 429 too, but is resent (§3.7). Once part of the reply has streamed, it is
`stream_interrupted`. A 429 or 5xx there is the endpoint's failure, so
the turn withdraws what that response had shown and asks again, up to
twice, the way it does after a stall (TD-5183, below); a 400, 401 or 404
there ends the turn, since asking again would repeat it, and an account
that ran dry there moves the turn to a backup if there is one. A stream that
ends with neither a `finish_reason` nor `[DONE]`, or ends inside a tool
call, is `stream_interrupted` too and is asked again the same way. When
the last ask is cut off as well, that partial text is withdrawn too and
the turn waits for the server ("When the model server stays away"
below). The after-write review and memory distillation get the same
errors and never resend them.

A connection that drops inside a `200` stream splits the same way
(TD-5120). Before anything has streamed, it is retried like a refused
connection and, once `max_retries` is spent, ends as `request_error`: a
llama.cpp or vLLM server that restarts while it reads a long prompt has
shown nothing yet, so there is nothing to repeat. Once part of the reply
has streamed, it is `stream_interrupted`, and the turn withdraws the
partial reply and asks again, up to twice (TD-5183). A local server that
restarts mid-reply (to lend a GPU, say) is back within a minute or two,
and the second ask waits for it under `max_retries` like any request
before its first chunk; a tier with `fallbacks` moves to its backup only
after those asks fail too. Tool calls that already ran are not run again,
and a tool call the cut-off response was still streaming never ran.
`max_retries: 0` turns the second asks off. The after-write review and
memory distillation retry a drop before output only.

A stall partway through a turn's reply is different (TD-5159): the
provider went quiet, it did not report a failure. The daemon withdraws
what that model response had shown (its text and its thinking, with an
`assistant_retract` event; the window takes it off the message and says
"Provider went quiet. Asking again"), waits `initial_delay` (with
jitter), and sends the same request once more. That is one retry per
model call whatever `max_retries` says, because each one can wait a
whole `stream_idle_timeout`; `max_retries: 0` turns it off. The repeat is
a fresh request, so if it stalls before its first chunk it is retried
under `max_retries` like any request (TD-5160). Only the
model call that stalled is redone: tool calls that already ran in the
turn are not run again, and text from earlier calls in the turn stays.
A second stall after output began (`stream_stalled`) has the turn wait for the server, as
below. Stop during the wait ends the turn with nothing kept. The after-write review and
memory distillation still return a stall without resending it. A
window from before this change does not know the event and shows the
withdrawn text above the retried reply; `tst run --output text` has
already printed it, so it writes a note to stderr, and `--output json`,
scheduled-run receipts and mailed replies leave it out.

A delegated worker's reply (`delegate`, and every `workflow` task and its
check) is streamed too, so `read_timeout` and `stream_idle_timeout` limit
the silences in it, whichever is shorter, and neither caps the whole
answer (TD-5515). It is asked again by the same rules: up to twice after
a cut-off, once after a stall, not at all with `max_retries: 0`. None of
it was on screen, so nothing is withdrawn; the partial text is dropped.
When the last ask breaks as well, the worker waits for the server or hands
its failure back, below. Stop ends the worker during the wait too.

A reply that ends at the tier's `max_output_tokens` with only thinking
is withdrawn the same way and asked once more with a larger cap, with no
wait and on its own allowance of one per model call (TD-5233; see "A
reply that spends the whole cap thinking" under "A tier"). So is a reply
that stopped there inside a tool call (TD-5461).
`max_retries: 0` turns that retry off too.

**When the model server stays away.** Once those tries are spent, and those
of the tier's `fallbacks`, the turn does not end. It keeps its place and
waits for the server: 30 seconds, then twice as long each time, up to 5
minutes between tries, or longer when the provider names a time. The row of
the chat, the chat itself and one alert per outage say so. What is waited for:

- what moves a turn to a backup (§3.7): a refused or dropped connection, a
  429, a 500, 502, 503 or 504, a timeout, a stall;
- a reply that broke off or came back without a word;
- a local server without a `slug` that is not up yet, or that answers with a
  5xx while it loads its model.

A wrong key, an unknown model and a request the server refuses still end
the turn: waiting does not mend them. So does an empty balance, when every
model of the tier is out of credit. With one account empty and another
model's server down, the turn waits for the server.

A 500 can also be about the request. One whose text names the grammar, a
schema or the chat template keeps its short tries and then ends the turn with
that error. One that names the context size is treated like the 400 that does:
the request is made smaller and sent again, twice at most (TD-5456). Every
other 500 is waited out, also when the same one keeps coming back; the card
shows it, and Stop ends the turn.

Each of these later tries is one request, without the short tries above. A
try the server took and then failed (a cut or empty reply, a timeout, the
same 500 again) counts as a model call of the turn, so the caps you set
apply to it, and the pause at such a cap names the server. A refused
connection or a 429 does not count. The time spent
waiting is not work and does not count toward
`caps.wall_clock_hours`; an unattended run's hours do go on. The wait has no end of
its own.

It ends when the server answers, and at once when you press Try now, write
a message (it joins the turn) or pick another model. Stop ends the turn.
Meanwhile the window shows a card in the chat, "Waiting for the model
server", with Try now and Stop: what the server's last failure was, when it
is asked next, how many tries there were and, after an hour, since when the
turn waits. A message sent meanwhile goes out at once instead of waiting in
the queue.

A worker (`delegate`, `workflow`) that works beside the chat waits the same
way, up to its own time limit. One the turn waits for only waits when it
works with the chat's own model at the same address, and hands over what it
has when you write. When its model or its address is another one, it hands
its failure back after the short tries, so the chat can go on without it.
However many of them wait for
one server, one alert goes out per outage. A scheduled run still ends at
`scheduler.max_run_seconds` (or the job's own limit), with the server's
error, so a job with `retries` runs again after its `retry_delay`.

Due jobs work one at a time. While one waits for its model server the next
due jobs run, also those that come due meanwhile. The waiting one goes on when
none of them is at work, before those that have not begun, and its own time
limit goes on all the while. Of the jobs that are due together only the first
waits for a server that is down: a later job on the same server makes the
short tries above and ends with the server's error, and its own `retries`
apply. A job on another server waits for that one. **Run now** starts a job at
once, whatever else is running.

`tst run` does not wait. Somebody waits for the command, so after the short
tries its turn ends with the server's error, and the command with exit code 1.

An update or `tst drain` does not hold for a waiting turn, and after a
restart the turn goes on waiting by itself, as a turn in the middle of its
work goes on ("When TST Desk stops in the middle of a turn" below).

`max_retries: 0` turns this off too: the first failure ends the turn.

### When TST Desk stops in the middle of a turn

A turn that an update, a restart or a crash cut goes on by itself when TST Desk
is back (TD-5587). The chat says "TST Desk restarted. The agent goes on." with
**Stop** beside it. There is nothing to set.

- Work that was done is not done again. A command or a file change that ran at
  that moment is not repeated: the agent reads that it was cut, looks at what
  is there and decides.
- An approval card, a question or a plan that was open is there again.
- The steps, the review rounds, the cost and the calls and hours that count
  toward the turn's caps go on from where they were. The time that TST Desk was
  off does not count.
- A turn you stopped stays stopped.
- After a second crash at the same step the turn waits for you, with the alert
  that a pause sends. **Resume** goes on.
- Helpers and background commands do not outlive the restart. The agent reads
  that.
- A turn that waited with `wait_for` goes on waiting until the same time and for the same file. What happened to
  the file meanwhile counts.
- What waited in the queue follows when the turn is over, pictures too. Until
  then it is shown over the composer, and **Remove from queue** takes it out. A
  message that waited between two turns, or in a new chat, begins by itself too.
  After a Stop, a pause or a second crash the queue waits for **Send** or **Resume**.
- An unattended run goes on, with its calls and turns as they were. The hours its
  charter allows are hours at work: those in which TST Desk was off do not count. Its
  container is looked for again: without one the run ends and says so.
- A scheduled run goes on and has one receipt. Its time limit counts the time it
  worked. One that waits for your approval waits on, with its card. After a second
  crash the job waits for you, as with an open card.

These end instead, as they did before: a turn on the Grok engine, `tst run`, and
a chat whose folder is gone. **Continue** in the chat goes on, and what waited
behind them waits for **Send**. So does a message to Grok that had pictures: they
do not outlive the restart.

| Key | Type | Default | Effect |
|---|---|---|---|
| `max_retries` | int 0–20 | `3` | Retries after the initial attempt. `0` disables retrying; the first failure ends the turn, which waits for no server ("When the model server stays away"), and a reply that stalls partway is not asked for again (TD-5159), nor is a reply that spent the output cap thinking (TD-5233), and one cut there in plain text is not gone on from (TD-5502). |
| `initial_delay` | float > 0 | `1.0` | Base delay before the first retry, in seconds. Each subsequent wait doubles. |
| `max_delay` | float > 0 | `60.0` | Ceiling on any single wait, in seconds. Bounds the worst case when `max_retries` is high. |

### `scheduler`

Scheduled jobs run while TST Desk is open, with a window or without one: **Settings → Appearance → Start with the computer** starts it at login (TD-5603).

How long one scheduled turn may run before the daemon cancels it (TD-3819). The same number is the base wait for `tst run`. A job can set its own limit, from 1 to 60 minutes, on the Scheduled form. When the limit expires the turn is cancelled and the receipt says `stopped after N minutes (max run time)`. That reason is not retried, unless the run was waiting for its model server then: the receipt says so too, and the job's `retries` apply (`provider_retry`, "When the model server stays away").

Stop on a running job's card ends the turn by hand (TD-5533). The receipt says `stopped before it finished`; it is not retried and starts no follow-on job. A job changed or deleted while it runs keeps the change: the run adds only its own result.

The time a run is for is written down before the run begins (TD-5579). When that cannot be saved, as on a full disk, the job does not run and says why once; it runs when there is room again. When TST Desk is killed or cannot save before a run ends, the job goes on to its next time instead of running again, and its card says `cut off`. Quitting TST Desk during a run leaves the job due at the next start.

What a finished job sends, in the window, to Slack and by email, is its report, once: the agent's last reply before the app asks it to check or compare its work and, below it, its last later reply that says something else. A repeat is left out, and when one of the two holds the other, only the longer one is sent. What it says next to a tool call is not a reply, except next to the one that ticks off the last open step. The lines that say whether the goal is met, and the line that answers the app's question about a step (§2 `loop`), are left out; when the agent said nothing else, that answer is sent. What the done-check thought of the report isn't in it: the card says how the job ended, and the Plan pane why. Above the report stands the sentence of the card that the run ended with, and its title beside or above that (§2 `loop`, TD-5607). `tst run` gives the same report as the `reply` of `--output json`; its text output shows what the agent says as it comes, up to that point, and then the rest of the report.

`tst run --timeout SECONDS` replaces this base for one command. The provider retry allowance is still added when the config can be read, the same as before. When it runs out the command fails with `timeout` and the turn goes on in its chat, unless its model server is failing just then: such a turn is stopped, so that nothing is done after the command gave up. The command does not wait for a model server that is down ("When the model server stays away"). The wait is the same when `tst run --session` or `--continue` sends into an existing session (TD-5111); see architecture.md for its output modes and exit codes.

| Key | Type | Default | Effect |
|---|---|---|---|
| `max_run_seconds` | number > 0, at most 3600 | `900` | Seconds one turn may run when the job does not set its own limit. 900 is 15 minutes. The receipt rounds the budget up to whole minutes. |

### `worktree`

A git worktree per session (TD-5126). A session or scheduled job opened on a folder in a git
repository gets its own worktree, on a new branch `tst/wt/<first 8 of the session id>` from
the main checkout's `HEAD`, so two sessions in one repository never edit the same files. The
session works in the worktree's copy of the folder; the rail still groups it under the folder
and shows its branch. A folder outside git, or a repository with no commit yet, works as
before, and so does a folder the last commit does not have (new, untracked or ignored): a
worktree's copy of it would be empty. If git cannot make the worktree, the session works in
the folder; its `worktree_state` note says why, and `tst run` prints it.

- **Uncommitted changes stay behind.** The worktree starts from `HEAD`. When the main checkout
  has uncommitted changes, the new chat says so and offers **Start in the main checkout
  instead**. TST Desk's own untracked `.tst/` files (the memory templates, the copied config)
  are not counted.
- **What comes along.** `.tst/config.yaml` is copied when git does not track it, and a trust
  decision made on the same bytes carries over (§4.8). Ignored files that
  `.tst/worktree-include` names are copied: gitignore syntax, matched from the repository's
  top like `.git/info/exclude`, and only files git ignores (a `.env`, say). A workspace's
  `worktree.setup` command then runs once in the new worktree (§4.10).
- **Trust covers the bytes, wherever they sit.** Trusting or declining the config on the card
  in a worktree chat decides the project folder's file and every other worktree's copy too
  when they hold the same bytes, and the other way round, so the next chat does not ask
  again. A `worktree.setup` that was skipped for want of trust runs in that chat once you
  trust it, unless a turn is running (then the next new chat runs it).
- **Settings TST Desk saves.** When git does not track `.tst/config.yaml`, Always allow,
  Revoke, a spend cap and import approvals are saved to the project folder's file, as without
  worktrees, and the worktree's copy follows it: it is refreshed then, and when the session
  starts or is revived. A tracked config is the branch's own file: a save there is a change
  in the worktree, merged back or removed with the rest.
- **Filters.** The checkout runs with git filter drivers off, as every other git call the
  daemon makes (TD-5157). A file a filter would rewrite (git-lfs) is checked out as git
  stores it; `worktree.setup: "git lfs pull"` fetches the real files.
- **Closing.** A row's **Close worktree…** keeps it (its folder and branch stay on disk),
  merges it back (its changes are committed on the branch checked out there and that branch is
  merged into the main checkout; a merge that would conflict, or a main checkout in the middle
  of a merge or rebase, is refused and nothing changes) or removes it with its changes. The
  files that are in no commit are listed with a tick each: Merge back commits the ticked ones,
  and the folder is kept when you leave one out. The repository's own `pre-commit` hook runs
  first; when it refuses, its words are shown and nothing is merged. One made with husky where
  husky isn't installed in the worktree can't run: the merge goes on and says so. When the hook's
  words or its exit code 127 say that something is not there (`eslint: not found`, `Cannot find
  module`), as `node_modules` isn't in a new worktree, **Merge without the check** stands beside
  the refusal. It merges the ticked files without the hook, and says so (TD-5608). If the check is
  cut off, the files it had put aside are put back (TD-5605). An
  unchanged worktree is removed whichever you pick. The session then works in the main checkout. While
  it closes, a new message to the session is refused with a note to send it again (TD-5161).
- **What counts as a change (TD-5532).** Uncommitted files; commits, also on a branch the agent
  made or on no branch; and files git ignores, such as a flyer in `build/`. The question names
  them. Merging back copies the ignored files into the project; it never writes over a file
  there, and keeps the worktree's folder when something could not be copied. Installed
  packages and caches (`node_modules`, a virtualenv, `__pycache__`) are not counted, nor is
  what `.tst/worktree-include` or `worktree.setup` put there, unless it changed since. A
  folder like `dist` or `build` could be either, so it is named. Edits and commits inside a
  submodule are named too, and stay in the worktree's folder: merging back does not take them.
  So is a changed file that git was told to leave alone (`--skip-worktree`,
  `--assume-unchanged`), and whatever the app did not write itself in `.tst/`. What was put
  aside with `git stash` stays in the project's stash list, and closing says so.
- **TST Desk's own files stay out of commits.** The log of decisions
  (`.tst/autonomy/DECISIONS.md`), each chat's scratch folder and the copies of attached
  pictures are named in the repository's `.git/info/exclude` when one is written. Rules,
  skills, settings and memory notes are the project's and are not. To commit the log, use
  `git add -f`.
- **Removed on its own when unchanged:** when its session is deleted, and when a scheduled
  run ends. A worktree with changes is never removed without your choice: deleting its
  session leaves it on disk on its branch, and a scheduled run's stays with its session.
  A session whose `worktree.setup` is still running cannot be deleted until it ends
  (TD-5161). An open or archived session keeps its worktree, changed or not, until you
  close the worktree or delete the session: archiving files the chat away, it does not
  end its work.
- **`tst run` too.** It opens an ordinary session, so its changes land in that session's
  worktree, and it says so on stderr in every output mode: the branch and the worktree's
  path (`--output json` keeps its one object). Close it from the rail or `git merge` the
  branch, or set `worktree.enabled: false` for a scripted folder.
- **Delegated workers.** `delegate` with `worktree: true` gives the child its own worktree
  from the parent's last commit. The child is told that worktree as its root, the one its
  tools work in. Its changes come back committed on its branch, which the parent reviews and
  merges through the shell; the folder is removed. When only the folder has something, such as
  a file git ignores, it stays, and the child's report says where it is and how to remove it
  (TD-5532).

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `true` | Worktrees for sessions, scheduled jobs and delegated workers on this computer. A workspace can still turn them off for itself (§4.10). |
| `folder` | string | `""` | Where worktrees go, one folder each named `<repository>-<id>`. Empty is `worktrees/` in the data dir, outside every repository. `~` is expanded. A relative path is refused (TD-5161): it would mean one place to TST Desk and another to git. |
| `setup_timeout_s` | int 10–3600 | `600` | Seconds a workspace's `worktree.setup` may run before it is stopped and reported as failed. |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
worktree:
  enabled: true
  folder: "~/worktrees"
  setup_timeout_s: 900
```

### `code_feed`

The Code section (TD-5440) shows project cards and their recent milestones, written by your own
tools into a folder: one `cards/<id>.json` per project and an append-only `events.jsonl`. The
format is in [code-feed.md](code-feed.md). TST Desk only reads the folder. It checks it every
2 seconds and sends a change to every open window and paired phone; a paired computer's copy
reaches this computer's windows within 30 seconds (TD-5015 hub).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `folder` | string | `""` | The feed folder: an absolute path, or one starting with `~`. Empty is `code-feed/` in the data dir. A folder that does not exist yet shows the empty Code section. |

<!-- verify: model -->
```yaml
code_feed:
  folder: "~/status-feed"
```

Anything in the folder is shown to every viewer of this computer, paired phones and paired
computers included, so keep secrets out of it. Outgoing frames still pass the usual redaction.

### `hooks.after_write`

Run a formatter or linter after the agent writes a file (TD-5135). Local models make more format
and lint slips than hosted ones; a hook catches them in the same step, so fixing one does not cost
a turn. Each entry of `after_write` is one command:

| Key | Type | Default | Effect |
|---|---|---|---|
| `after_write` | list of hooks, up to 10 | `[]` | Commands run, in order, after every successful `fs_write` and `fs_edit`, on the files that call changed. Empty means none. |
| `name` | string, up to 60 characters | *empty* | The label in the step timeline and in the note to the model. Empty is the program's file name. |
| `command` | list of strings, or one string | *required* | The program and its arguments, run **without a shell** (no pipes, `&&` or globbing). One string is split into words the way a POSIX shell would; on Windows, give a list when a path holds backslashes. An item that is exactly `{files}` is replaced by the changed files, as paths from the workspace root (a name starting with `-` is passed as `./-name`, so it is never read as an option); with none, the files go on the end. |
| `match` | list of glob patterns | `["*"]` | Which changed files the hook runs on. A pattern without `/` matches the file name (`*.py`); one with `/` matches the path from the workspace root (`src/*.ts`). A write that matches no pattern skips the hook. |
| `timeout_seconds` | number, up to 600 | `30` | How long the command may run before it is stopped. Stopping it (or stopping the turn) kills the command's whole process tree, so a formatter `npx` started cannot keep writing after the diff is taken. |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
hooks:
  after_write:
    # ruff: format, then lint with safe fixes. Python files only.
    - name: ruff format
      command: "ruff format {files}"
      match: ["*.py"]
    - name: ruff check
      command: "ruff check --fix --quiet {files}"
      match: ["*.py"]
    # prettier: rewrite web and docs files in place.
    - name: prettier
      command: ["npx", "--no-install", "prettier", "--write", "{files}"]
      match: ["*.ts", "*.tsx", "*.js", "*.css", "*.md", "*.json"]
    # eslint: lint and fix; a rule it cannot fix fails the hook.
    - name: eslint
      command: "npx --no-install eslint --fix {files}"
      match: ["*.ts", "*.tsx", "*.js"]
      timeout_seconds: 60
```

What happens after each write:

- **The hook runs in the workspace, with secrets stripped from its environment**, as the shell tool
  and `worktree.setup` do. File paths are passed relative to the workspace root.
- **A failure goes back to the model in that call's result.** The write itself still succeeded, so
  the result is a success with a note after it: the hook's name, its exit code and time, and its
  output (the start and end, up to 2000 characters). A hook that runs past `timeout_seconds` is
  stopped and reported the same way, and so is a program that is not on `PATH`.
- **A hook that rewrites the file says so.** When a formatter changes the file, the note tells the
  model to read it again before its next `fs_edit`. The diff and the checkpoint are taken after the
  hooks, so both show the file as the formatter left it.
- **Stop during a hook still checkpoints the write.** The write has already landed, so its
  checkpoint commit is made before the turn stops, and rewind can still undo it (TD-5161).
- **A clean pass adds nothing** to the model's context.
- **The time shows in the step timeline.** The write's result row reads `after write 0.43 s` (or
  `after write failed · 0.43 s`), and expanding it lists each hook with its time and outcome. The
  `tool_result` event carries them in `hooks`.

The hook is your own command, not a tool call the model made, so it runs without an approval card.
It sees only files a classified and approved write already changed. A workspace can add its own
hooks in `.tst/config.yaml` (§4.12), after yours, once you trust that file. A Grok-engine session
has its own loop and runs no hooks, and an autonomous session and its helpers run no `after_write`
hook: their commands run only in the container, and these have no container path yet. `after_write` is not one of the five events below: it has its
own keys, its runs show on the write's `tool_result`, not as `hook_run` events, and **More →
Hooks** does not list it.

### `lsp`

Language servers for diagnostics and code navigation (TD-5139). A small local model that can ask
"where is this defined?" and is told about a type error the moment it writes one finds its way
around a codebase far better than one that greps. Each entry of `servers` is one server, picked for
the files its `match` names:

| Key | Type | Default | Effect |
|---|---|---|---|
| `servers` | list of servers, up to 10 | `[]` | The servers, first match wins. Empty starts nothing and leaves the three `lsp_*` tools out of every request. |
| `idle_seconds` | number | `600` | A server unused this long is shut down the next time any server is needed. The daemon stops them all when it stops. |
| `max_diagnostics` | integer, 1–200 | `20` | Most problems listed per file in one write's result; the rest are counted. |
| `name` | string, up to 60 characters | *empty* | The label in the note to the model. Empty is the program's file name. |
| `command` | list of strings, or one string | *required* | The program and its arguments, run **without a shell**, speaking LSP on its stdin and stdout (`pyright-langserver --stdio`). One string is split into words the way a POSIX shell would. An argument that makes the server listen instead (`--port`, `--socket`, `--tcp`, `--listen`, `--host`, `--pipe`, `--node-ipc`) is a load error: TST Desk only speaks stdio, so nothing listens on any address. |
| `match` | list of glob patterns | *required* | Which files the server handles. A pattern without `/` matches the file name (`*.py`); one with `/` the path from the workspace root (`src/*.ts`), as in `hooks.after_write`. |
| `language_id` | string | *required* | The LSP language id sent when a file is opened (`python`, `typescript`, `rust`, `go`). |
| `init_options` | mapping | `{}` | Sent as the server's `initializationOptions`, for servers that read settings there. |
| `start_timeout_seconds` | number, up to 300 | `30` | How long the `initialize` handshake may take. A server that does not start is reported once, in the next write's result, and not tried again until its entry changes or the daemon restarts. |
| `request_timeout_seconds` | number, up to 120 | `10` | How long one definition, references or symbols request may take. |
| `diagnostics_wait_seconds` | number, up to 60 | `3` | After a write, how long to wait for the server's diagnostics. `0` turns diagnostics after writes off for this server; the tools still work. |

<!-- verify: model -->
```yaml
presets:
  local:
    brain: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    worker: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
    validator: { base_url: "http://127.0.0.1:11434/v1", input_price: 0, output_price: 0, cache_read_price: 0, context_window: 32768, max_output_tokens: 4096 }
active_preset: local
lsp:
  servers:
    - name: pyright
      command: "pyright-langserver --stdio"
      match: ["*.py"]
      language_id: python
    - name: typescript
      command: ["npx", "--no-install", "typescript-language-server", "--stdio"]
      match: ["*.ts", "*.tsx", "*.js"]
      language_id: typescript
    - name: rust-analyzer
      command: rust-analyzer
      match: ["*.rs"]
      language_id: rust
      diagnostics_wait_seconds: 10
```

What it does:

- **After each `fs_write` and `fs_edit`**, a written file a server matches is sent to it (opened,
  or its whole new text, then saved), after any `after_write` hooks, so the server sees the file as
  the formatter left it. The errors and warnings it publishes within `diagnostics_wait_seconds`
  come back in that call's result as `path:line:col error: message (code)`. Only **new** problems
  are listed: one this session's model was already told about for that file is not repeated (matched on
  severity, code and message, since an edit above it moves its line), and the note counts the ones
  still there. When the last problem is fixed the note says so. A clean file adds nothing; hints and
  information are never sent.
- **The tools.** `lsp_definition` and `lsp_references` take a file, a 1-based `line` and the
  `symbol` on it (or a 1-based `column`); `lsp_symbols` lists what a file declares, or with `query`
  searches the whole workspace. Results are `path:line:col` from the workspace root with the line's
  text; a location outside the workspace (a library) shows its path only, never its text. A file no
  server matches is refused with `lsp_unavailable`, and the model is pointed at `fs_grep`.
- **They never ask.** Each tool reads one file inside the workspace and asks your own configured
  server, so it is Class A by a fixed rule (`lsp-read`), the same test as `fs_read`, and it runs in
  plan mode. A path outside the workspace is Class C as for any read. A policy rule naming the tool
  still wins.
- **One server per workspace and entry**, started the first time a session needs it, shared by the
  sessions in that workspace, in the workspace, with secrets stripped from its environment as the
  shell tool does. Stopping it kills its whole process tree. What was reported is remembered per session,
  so two sessions sharing a server each hear about every problem in their own results. A server
  may spell a file's URI differently from TST Desk (on Windows, `file:///c%3A/...`); both name the
  same file.
- **Not in an untrusted workspace.** Many servers run the repository's own code while they index
  (rust-analyzer builds `build.rs` and proc-macros, tsserver loads tsconfig plugins). While the
  workspace's `.tst/config.yaml` waits on your trust or was declined (TD-5113), or cannot be read,
  no server starts there: writes get no diagnostics and the tools refuse with `lsp_unavailable`.
  A workspace with no such file, or one that loosens nothing, is not gated, the same as a repo's
  `after_write` hooks.

Only this file can list a server: a workspace's `.tst/config.yaml` cannot, trusted or not, since its
command would start as soon as the agent wrote a file. An autonomous session and its helpers start no
server (their commands run only in the container, and a server has no container path yet), so they
get no diagnostics and the tools refuse. A Grok-engine session has its own loop and uses none of this.

### `network`

How the daemon and the desktop updater reach the network (TD-5424). Both
trust the operating system's certificate store (the macOS keychain, the
Windows certificate store, the system bundle on Linux) as well as their own
built-in list, so a TLS-inspecting proxy whose root your organisation has
installed works with no setting. These two keys are for when it has not, or
when a GUI-launched app does not see the proxy your shell uses.

| Key | Type | Default | Effect |
|---|---|---|---|
| `ca_file` | path | *none* | A PEM bundle trusted as well as the OS store: your organisation's root certificate, say. A leading `~` is your home folder (`~name` is not expanded). The daemon loads it first, then passes a bundle of the system's own roots (on Windows, the public roots TST Desk ships; Windows' own store is trusted anyway) and this file as `SSL_CERT_FILE` (kept in your cache folder: `SSL_CERT_FILE` replaces an OpenSSL client's roots, and this keeps them); a file that is missing or not PEM is not used, and Doctor says why. A file changed while TST Desk runs is checked again before the next connection. The updater adds each certificate; a file it cannot read, or that holds no PEM certificate, stops its check with a message naming the file. |
| `proxy` | URL | *none* | An `http://` or `https://` proxy for outbound requests: model providers, web search, hosted MCP servers and the updater. It may not hold a user name or password (no secret goes in config.yaml); a proxy that needs one is set in `HTTPS_PROXY`. An IPv6 address with a zone (`%`) is not supported. A loopback address (a model on this computer), a paired computer on the tailnet, and `web_fetch` (which pins each address it checks) never go through it; children that inherit it (MCP servers, hooks, the shell) get `NO_PROXY` with this computer's addresses added. Unset, the daemon takes `HTTPS_PROXY`/`HTTP_PROXY` or, on macOS and Windows, the system proxy; the updater takes `HTTPS_PROXY`/`HTTP_PROXY` only. A change from Settings applies it and reconnects running MCP servers; a hand edit takes effect at the next start, or sooner when a Settings change re-reads the file. |

Doctor makes one TLS request to each hosted model host (the host each model's
key really calls, up to six; it says how many it left out) and says which
certificate is not trusted, or which host could not be reached. Other services
are not contacted. The
`SSL_CERT_FILE` environment variable still works when the daemon is started
from a shell; `network.ca_file` is the way that also reaches the desktop app.

### `audit`

Where the audit log is forwarded besides `audit.db` (TD-5422), for an
organisation that collects logs with an agent already on the computer. There
is no server: TST Desk writes a file or this computer's own log, and nothing
is sent over the network.

<!-- verify: model -->
```yaml
audit:
  forward: jsonl   # off | jsonl | oslog
```

| Key | Type | Default | Effect |
|---|---|---|---|
| `forward` | `off`, `jsonl` or `oslog` | `off` | `off` forwards nothing: no file, no OS log entry. `jsonl` appends every row written to `audit.db` to `audit.jsonl` in the data folder, beside `audit.db`, one JSON object per line. The file is created owner-only (0600) and made 0600 again whenever it is opened (on Windows it takes the data folder's permissions; there is no 0600 there); it is never opened through a link, and a link, FIFO or anything else that is not a regular file at that name is never written (each row counts as a failed forward); a line a full disk cut short is ended with a newline before the next one; when a line would take it past 10 MiB it is renamed `audit.jsonl.1` (the one kept before is removed) and a new one is started. `oslog` writes each row as one entry in this computer's own log: the local syslog socket on Linux (`/dev/log`, read by the journal: `journalctl -t tst-desk-audit`) and macOS (`/var/run/syslog`, the system log), and the Application event log on Windows (source `TST Desk`; the source is not registered, so Event Viewer says the event's description was not found and shows the row after that). |

Each row is forwarded right after it is committed to `audit.db`, never before,
and only if it was: a write that fails forwards nothing. One forwarded row:

```json
{"table": "tool_calls", "rowid": 7, "row": {"session_id": "…", "name": "shell", "arguments": "…", "ts": 1764000000.0, "…": "…"}, "prev_hash": "…", "row_hash": "…", "mac": "…", "key_id": "…", "redacted": false}
```

`row` is the row's columns as stored, every text passed through the credential
redactor (as the audit export does), and `redacted` says whether that changed
any of them. `prev_hash`, `row_hash`, `mac` and `key_id` are the row's hash
chain columns as stored: `row_hash` is the one `audit.db` holds for that table
and row, each row's `prev_hash` is the `row_hash` of the row before it in the
same table, and when `redacted` is false, `row_hash` is SHA-256 of `prev_hash`,
a newline and the canonical JSON of `rowid` and `row` (NULL columns left out),
so a line can be checked on its own. On the syslog socket an entry is
`<14>tst-desk-audit[<pid>]: ` followed by the same JSON. An entry longer than
the OS log takes is cut or refused by it; `jsonl` carries every row whole. A
send to the OS log never waits: a row it refuses (too long, or its queue full
because nothing is reading it) fails on its own, and the other rows go on.
On macOS a local datagram is at most 2 KiB by default
(`net.local.dgram.maxdgram`), so the OS log there refuses most rows longer than
that, and each is counted as not forwarded; use `jsonl` to keep every row.

The OS log is read by more people than the data folder: on Linux the system
journal is readable by members of the `adm` and `systemd-journal` groups, and
on Windows the Application event log normally by any local user. `oslog`
therefore copies the audit's tool arguments, commands and paths (redacted)
to a place wider-read than `audit.db`.

A crash between the audit commit and the forward loses those rows from the
forward (never from `audit.db`); a reader sees it as a `prev_hash` that is not
the last `row_hash` it has for that table. When `audit.db` is set aside and a
new database is started, its row numbers start again from 1.

A forward that fails (a full disk, no log socket, a data folder written by a
newer TST Desk, which this version does not change) never stops or undoes the
audit write: the row stays in `audit.db`, the rows not forwarded are counted,
and the daemon's log gets a warning naming the mode and the error, never a
row's content (once while it keeps failing, and a line when it works again).
A change from Settings applies to the next row; a hand edit takes effect at
the next start, or sooner when a Settings change re-reads the file. A managed
policy can pin it (`lock: {audit.forward: jsonl}`).

### The audit log's integrity key (no setting)

Nothing in `config.yaml` turns the audit log's hash chain off or moves its key
(TD-5420). Every row of `audit.db` is chained (its hash covers its row number
and its non-NULL values) and signed with an HMAC key kept in the OS keychain
under an account of its own for each data folder,
`audit-integrity-key-<first 16 hex of SHA-256 of the folder's absolute path>`.
It is made the first time a row is written, and only when the keychain answers
that the account is empty: any other failure never replaces it (that run uses
`audit.key` if there is one, or records unsigned). The shared
`audit-integrity-key` of the first chained builds is still read, so their rows
verify. While the keychain holds the key, a row signed with any other key
fails, including a key in the data folder.

When the keychain cannot be used (none on this computer, locked, or slow to
answer) the key is `audit.key` in the data folder, created owner-only and never
replaced once it exists, and Doctor's `audit` row warns "integrity key not in
the OS keychain": anyone who can read the data folder, or a backup of it, then
has the key. An `audit.key` that cannot be read is left as it is; rows are
recorded unsigned and Doctor says the key file could not be read.

When the chain first begins in a data folder (once its first genesis is
saved), that is recorded in the keychain (`audit-chain-begun-<folder id>`), or, without one, in
`audit.chain-begun` (0600) in the data folder. Afterwards a table that has rows
never gets a new genesis: if its chain markers are gone, Doctor reports "the
chain was removed" and new rows still record. The file record is copied to the
keychain the first time TST Desk runs with a usable keychain. The file protects
only against someone who cannot write the data folder, so a log that has never
run with a usable keychain is only as safe as that folder. When the keychain is
locked or cannot be read, that run begins no chain at all (a log with no rows
still begins): Doctor fails with "Unlock the OS keychain and restart TST Desk",
and the first run that can read the keychain begins it over every row then
present, or reports it removed if the record is there. On a computer with no
keychain at all the file record alone decides. An `audit.key` that is not a
regular file (a FIFO, a folder, a symbolic link) counts as unreadable.

The database's structure must be exactly what this version's migrations make.
One that differs (a trigger, a name that is not UTF-8, a renamed or dropped
table or column, an added index, a `sqlite_sequence` at its ceiling, a row not
stored as written) is set aside as `audit.db.tampered-<stamp>`. One SQLite
cannot read (garbage renamed over it, or a write that is still "malformed"
after the connection is reopened, checked and the write tried once more) is set
aside as `audit.db.damaged-<stamp>`. Each keeps its `-wal` and `-shm` beside it
(0600, never deleted), and a new `audit.db` takes the whole write that was
being made (a tool call and its approvals in one transaction, so their ids agree).
All of it runs under one lock in the daemon. Every set-aside is noted, one
found when the daemon starts included; on the first start after upgrading from
a version before the chain (the folder's `data_version.json` format below 2,
or none, or unreadable), each `audit.db.damaged-*` that version left is noted
too, once: `audit.earlier-noted` (0600) in the data folder records that it was
done, so deleting the note is not undone by a later start. Doctor's
`audit` row then fails,
naming every kept file and what differed, until you delete
`audit.tampered.json` from the data folder; no kept file's name is ever
dropped from it, and repeated "could not be moved" entries are one entry with a
count and the last time. A file that cannot be moved leaves that run recording
in memory. A folder written by a newer TST Desk is not checked; an `audit.db`
alone whose schema version this build does not know is set aside as
`audit.db.newer-<stamp>` (below).

A model call is written as soon as it finishes (TD-5525), so a crash or a
forced kill in the middle of a turn loses no finished call's cost. The turn's
own row follows when the turn completes, and both hold the same `turn_key`;
calls no completed turn made (a turn that was stopped or cut short) keep a key no
turn row has. The usage export's `turn_id` is that turn's row number in the
same file, empty when there is none.

What recording promises: a missing or locked key store never stops it. When
neither the OS keychain nor `audit.key` can be used, rows are recorded unsigned
and Doctor's `audit` row says so. It does not promise to survive every lock,
crash or full disk. A write that meets a lock or busy error anywhere (a model
call, a turn, a tool call, a session starting or reattaching) is kept
whole, in memory only, and kept writes are retried, oldest first and each
whole, before the next write, a spend read and Doctor's check, while TST Desk
runs; Doctor says how many are waiting, the chat is told its write is kept
and retried (not that nothing is recorded), and at most 10,000 are kept. If
`audit.db` cannot even be read for Doctor's check (another program holds it
locked), Doctor's `audit` row fails saying the log could not be checked just
now, with how many wait, and the export refuses until it can be. When TST
Desk quits it tries them once more, waiting a fraction of a second on a lock so
quitting stays inside its five-second shutdown limit. Any it still cannot write
are lost: only their count and the time (no row data) go into
`audit.tampered.json` (0600), and after the next start Doctor's `audit` row
fails with "N audit writes could not be saved when TST Desk quit at <time>
(the audit file was locked or unwritable)" until you delete that file. The
usage export still works meanwhile: those writes are missing from it, and the
rows it holds are checked as always. If the data folder itself cannot be
written, that note cannot be saved either: the count goes only to a warning in
the daemon log, and the next Doctor does not show it. A write that fails for another reason (a full disk,
an I/O error), or one past the 10,000, is lost at once and fails Doctor's row
with the count for the rest of that run. A crash or forced kill loses kept
writes uncounted. A chat's spend counts the writes in the log and the writes
kept in memory, not lost ones: once a write is lost its cost is not counted
again, as on `main` when a write fails. An `audit.pending.jsonl` left in the
data folder by a development build is never read or replayed, and is left as
it is.

Spend and caps survive a set-aside. A chat's spend (what `caps.spend_usd` and
today's totals count) and the usage report are read from `audit.db` plus every
`audit.db.tampered-*`, `audit.db.damaged-*` and `audit.db.newer-*` in the data
folder, read-only, summed by chat; when a run records in memory, the `audit.db` left on disk is
read too. If any of them cannot be read (SQLite cannot read it, or a model call
in it holds a value no reader can use: text that is not text or not UTF-8, a
count or cost that is not a finite number, a time that is not a time), the
spend is unknown rather than $0:
each chat pauses when its loop starts, naming the file and the two ways out
(move it out of the data folder, or Resume to go on without the earlier spend),
Doctor's `audit` row fails naming each such file, and the usage report and the
export answer with an error, until that file is moved out of the data folder.
A kept file cannot say which chats it holds, so every chat pauses.

A budget counts the spend the log holds now. Editing or deleting a row other
than the newest in the current `audit.db` fails Doctor's audit row. Deleting
the newest rows (or the whole file), editing or removing a kept (set-aside)
file, or deleting `audit.tampered.json`, is not detected. Any of these can
lower the spend a budget counts, and none of them by itself pauses chats,
except an edit that leaves a kept file unreadable (a table or column its
spend is read from removed or renamed, or a value no reader can use): every
chat then pauses, as above.

Doctor checks the chain and names the first bad row. Its row fails for rows it
cannot vouch for: unsigned rows (since someone who changes a row could leave it
unsigned too) and rows whose key is not available (unlock the keychain and run
Doctor again; rows signed in another data folder or on another computer can
only be checked there). Where it found no change it says so first (TD-5605): a
run without the OS keychain (a server, a start over ssh) leaves unsigned rows,
or rows signed with `audit.key`, and then there is nothing to do. If TST Desk
never ran like that, treat them as changed. The usage export refuses whenever Doctor's row fails
for the rows themselves (writes lost at a quit, a full disk or past the 10,000
do not stop it: they are not in the file to check); otherwise it holds the model calls of `audit.db` and every kept file, each
row naming its file in a `source` column, so it adds up to the usage report.
An `audit.db` whose `schema_migrations` names a version this build does not
know (a newer TST Desk migrated it, for example before a downgrade and
"Continue with a backup", or someone wrote the row), in a folder not marked
newer, is set aside as `audit.db.newer-<stamp>` (with its `-wal` and `-shm`,
0600, never deleted) and noted as "written by a newer TST Desk (schema vN);
this version cannot check it", and a new `audit.db` is started at once, so
recording stays on disk across restarts. Its spend and rows are read like
every kept file. This version cannot vouch for its rows, so Doctor's audit row
fails for it as for any set-aside, saying a newer TST Desk wrote it (never that
it was changed); the fix is to update TST Desk to check it, then delete the
note. A log at a version this build knows whose structure differs is still set
aside as tampered. A data folder marked newer (`data_version.json`) is left
read-only and its log is not checked.
A run whose audit log is in memory says the file was not checked; its row
still fails while the note names a set-aside or a file on disk cannot be read,
so marking the folder newer does not turn a failure into a warning. Its export
holds the files on disk and this run's rows (source "this run (in memory)"),
and refuses only when that row fails for the rows themselves. An edit,
insertion, deletion or renumbering of any row but the newest in the current
`audit.db` is detected; removing the newest rows, or the file, is not, a kept
file's own rows are not checked, and anyone with the database and the key can
rewrite it. `audit.db`, `audit.db-wal` and `audit.db-shm` are
owner-only (0600).

### The Audit view and its export (no setting)

**Settings → Audit** (TD-5421) reads the audit log back: tool calls, approvals,
decisions (the agent's Class A/B/C log), classifier judgments, hook runs,
network egress and model calls, newest first, in one list. A tool call shows
its approval on its line (for example "Approved · Phone Pixel"): the outcome,
who decided it and from which device; its detail adds when. A row opens to
everything it holds and the file it was read from.

A `delegate`, `workflow` task or checker child's tool calls, decisions and
model calls (TD-5423) are recorded with `worker_id` (that child's run) and
`parent_call_id` (the `delegate` or `workflow` call that started it), with one
exception: a classifier or judgment model call that classifying a child's call
needs (for example a call missing a path) is recorded as the session's own,
with both empty; a child
call's `tool_call_id` is `<worker_id>/<its own id>`. A child call its run never
finished (the worker was stopped or cancelled, or crashed) still has a row:
`error`, its result starting "Not finished" (or "Not run" when it was stopped
while its approval card was still open). The `delegate` or `workflow` call's
own row names the runs it started (`spawned_runs`, the daemon's record made
when each run started), and the view lists each run's rows under exactly that
call, shut by default ("Show 2 worker rows"). Call ids repeat (`call_0` in
successive replies), so nothing is matched by id or time: a run whose call's
row is not shown (filtered out, on a later page, or not written yet) stays on
its own, never under another call. Rows from before schema v11 have none of
these.

Every pending approval that is decided is recorded, once, in the audit log's
`approvals` table: the outcome (`approved`, `denied`, `always_allowed`,
`skip_all` when the skip-all switch released it, `stopped` when Stop answered
it or the background worker asking was stopped at it, `timed_out` after `approval_timeout_seconds`), the approver's device kind
(`window`, `os_notification` for the OS notification's Approve or Deny, `cli`
for `tst run`, `tst attach` or any other client on this computer, `phone`,
`paired_computer` (each as its paired-device record says, never as the client
claims), `remote_token` for the legacy remote token, `telegram` for a button
under an alert in your Telegram chat (TD-5599), `tst_desk` when no person
decided, as on a timeout or a worker stopped by `delegate_stop` or its turn's
end; the window's Stop on a worker is that window), the device's name (a phone's or another
computer's as it was paired; its id if the pairing is gone), a deny reason, and
the time. It never holds a token, a key, a pairing secret or an address, and
the name and reason pass through the credential redactor. A question
(`ask_user`) and a plan review are not approvals and stay in their own records.
An approval a tool call waited on is written with that call's row, in one
transaction, and names it; a tool call shows only that approval, so a model
that repeats call ids (`call_0` every turn) never makes an approval show on a
call nobody asked about. A `delegate`, `workflow` task or checker child's call
(TD-5423) has a row of its own, so its approval names that row. An approval
with no call row written with it (an external import, a Grok permission asked
before its call is announced, two calls in one reply sharing an id, a call
whose turn ended first) is written at once and names none; a Grok permission whose call is already
waiting is linked to it like any other; every approval row shows on its own
too.

Filters: kind, session, tool (a judgment's connector counts as its tool),
class, decision (the outcome: a tool call's `success`, `error` or `refused`,
an approval's outcome, a judgment's label, a hook's result, an egress `allow`
or `deny`), approver (part of the approver's device kind or name: "phone",
"window", "OS notification", a device's name), allowed by (part of the shell
allow list entry that let a tool call run without asking) and a date range in
local days. A filter a kind
has no field for (a tool for a model call) leaves that kind out. Pages hold 100
rows; **Load more** asks for the next, by a cursor, so rows recorded meanwhile
never shift a page. The hash chain check (the same one Doctor runs) is shown at
the top: **Chain intact**, **Chain broken** (naming the first bad row),
**Rows unsigned**, or **Not checked** (rows whose key is not here or lay in the
data folder, a file another program held locked, or a run that keeps its log in memory).

Rows come from `audit.db`, the writes a lock kept in memory, and every
`audit.db.tampered-*`, `audit.db.damaged-*` and `audit.db.newer-*` kept in the
data folder, read only. If one of those cannot be read, the view and the export answer with an
error naming it rather than leave its rows out. Before any filter runs, each
table read in a file is checked: a table the file's schema version says it
has but which is gone, renamed or a view, a column that hides the real row
number, or a value no filter can match (a time that is not a time, a session
that is not text, a BLOB) makes that file an error, never a row a filter
quietly dropped. Only a kept file older than a table may lack it. A write a
lock kept in memory sorts where it will land in `audit.db`, so a page does
not show it twice when it lands between pages. Every text value is passed
through the credential redactor again on the way out.

**Export** (CSV or JSONL in the view; `tst audit export` from a shell) writes
every row the filters match, its text whole, to
`exports/audit-<time>-<random>.<format>` in the data folder, a new file each
time (never one already there), owner-only (0600). Every text in it, the
header's included, is passed through the credential redactor as it is
written. The file starts with the chain check:

- JSONL: the first line is `{"chain": {"status": …, "detail": …, "first_bad": …,
  "rows_checked": …, "unsigned": …, "unchecked": …, "set_aside": […],
  "checked_sources": […], "unchecked_sources": […], "checked_at": …}}`; every later line is one row (`ts` in ISO-8601 UTC, `kind`,
  `session_id`, `tool`, `decision_class`, `decision`, `allowed_by`,
  `approval_outcome`, `approver_kind`, `approver`, `approval_ts` (ISO-8601
  UTC), `tool_call_id`, `worker_id`, `parent_call_id` (TD-5423: a child's
  run and the call that started it, empty for the session's own rows),
  `spawned_runs` (on a `delegate` or `workflow` call's row, the runs it
  started, separated by spaces; empty otherwise),
  `summary`, `source`, `id`, `detail`).
- CSV: the first line names the check's columns (`chain_status`,
  `chain_detail`, …) and the second holds its values; the third is the rows'
  header and every later line a row, with `detail` as JSON. There is no `#`
  comment line: spreadsheets have no comment syntax and would show one as data
  anyway, while two plain rows read as a small table above the big one. A
  program skips the first two lines (pandas: `skiprows=2`). A cell that a
  spreadsheet would run as a formula (one starting with `=`, `+`, `-`, `@`, a
  tab or a carriage return) is written with a leading `'`.

Unlike the usage export, a log whose chain is broken still exports, with
`broken` and the first bad row in the header: those rows are the evidence.
Only `audit.db`, the log TST Desk records in, is chain-checked:
`checked_sources` names it, and `unchecked_sources` names every other file the
rows came from (a kept file, `kept audit writes`, `audit.db` read from disk by
a run in memory). With any of those the status is never `ok`, and the view's
check says the same. The status is `broken` for a changed row, a set-aside or
an unreadable kept file, before `unchecked`, `unsigned` and `ok`.

```bash
cd core
uv run tst audit export --format csv --since 2026-11-01 -o audit.csv
uv run tst audit export --session <session id> --class C          # JSONL to stdout
```

`--since` and `--until` take a date or a date and time (local unless an
offset is given; `--until` is exclusive), and `--session`, `--tool`,
`--class`, `--decision`, `--approver` (device kind or name) and `--allowed-by`
(allow list entry) match as in the view. The CLI talks to
the daemon on this computer, like `tst run`; the daemon writes the file and the
CLI copies it to `-o` (a regular file is owner-only, one already there made
0600 before it is written; a device or pipe such as `/dev/null` keeps its own
mode) or stdout, and says on stderr how
many rows and what the chain check found. The view and the export are this
computer's: a phone or another computer asking for either is refused
(`loopback_only`).

### `remote`

Opt-in bind on a Tailscale address (TD-3601). Empty is off: the daemon
listens on `127.0.0.1` only. Set `bind` to a Tailscale IPv4
(`100.64.0.0/10`), Tailscale IPv6 (`fd7a:115c:a1e0::/48`), or an
interface name (`tailscale0`). The server then listens on that address
**and** loopback, never `0.0.0.0` or `::`. A non-Tailscale LAN address
is refused. Live Tailscale is not required to ship or test; the daemon
reads local interface addresses, not `tailscale status`.

| Key | Type | Default | Effect |
|---|---|---|---|
| `bind` | string | *empty* | Interface name or Tailscale IP. Empty / omitted is loopback only. |
| `port` | int | `0` | Listener port while remote attach is on (TD-5005). `0` reuses the port the listener last used, else picks a random one. A pinned port that is busy at start falls back to a random one. Must be `0` or 1024–65535. |

If the saved address isn't there when the app starts, for example because
Tailscale is off, the app starts without remote attach and says so in the log
(TD-5568). Turn remote attach on again, or start the app again, once the
address is back.

**Pair a phone (TD-5014).** This is the usual way. On the computer, choose
pair in Settings or run `tst pair`. It shows the computer's name, its
Tailscale address and port, an 8-character code such as `ABCD-2345`, and a
QR code. On the phone, scan the QR, open the `tstdesk://pair` link, or type
the address and code. The code works once, lasts 10 minutes, and stops
working after 5 wrong tries; it is kept only in the daemon's memory and
never logged. If remote attach is off, pairing turns it on first.

Pairing gives that phone its own key. The phone saves it and connects on its
own from then on. The computer keeps only a sha256 of each key, never the key,
in `{user_data_dir}/remote-devices.yaml` (readable by you only). Up to 32
devices can be paired. `tst devices` lists them and `tst devices remove <id>`
(or Settings) forgets one and closes only its connections. Turning remote
attach off stops the listener but keeps the list, so paired phones connect
again when it is turned back on, on the same port. Only the computer itself
can pair or remove devices, with one exception: a phone's "Forget this
computer" removes that phone's own entry. Pairing the same phone again
replaces its old entry instead of adding a second one. Settings shows each
device's paired date, last seen, and whether it is connected right now. If
the file is damaged it is renamed to `remote-devices.yaml.corrupt-<time>` and
the list starts empty. If it only cannot be read (permissions, a disk error),
it is left alone: phones are told to keep retrying, not that their key is gone,
and pairing waits until it can be read again.

A pairing link opened from another app or a web page never pairs on its own:
the phone shows "Pair with … at …?" and which saved computer it would
replace. Only the in-app scanner and the typed code pair directly.

**Full trust for a device you alone use (TD-5441).** A paired phone acts as you, call by
call, but some changes need a phone permission switched on at the computer (Settings →
Phones and devices → "What paired phones may change"), and four acts no permission opens:
releasing a computer-use Stop, shutting TST Desk down, sending an API key already saved here
to another server, and changing the mail server without typing the mail password. Others are
the computer's own: Settings → Configuration, the audit log, folder trust, `tst drain` and the
rest. Full trust lifts all of that for one device, as the owner asked ("full and complete
access"): it is treated like this computer's own window, with no phone permission needed,
those four acts open to it, and the computer's own actions too, except those that give
access (below). Give it in Settings → Phones and devices → **Full trust…** on the device's
row, which first lists exactly what it allows, or in a terminal:

```text
tst devices                         # the list; a device with it says FULL TRUST since <time>
tst devices trust dev_0123456789ab  # give it (prints what it now allows)
tst devices untrust dev_0123456789ab
```

Each device is given it on its own, and any number may hold it. With it, a device may also
change any key in Settings → Configuration and put the last working `config.yaml` back, read
and export the audit log, trust a project folder's own instructions (it is shown their whole
text, as the window is) or stop trusting one, accept or edit the agent's steering edits,
`drain`, remove a model, look for model servers on this computer, decide what happens to a
newer version's data, set a turn's own allow and deny rules as `tst run` does, trust a
project's own `.tst/config.yaml` (which can loosen the agent's limits and runs its
`worktree.setup` command), remove paired devices and computers, reconnect a computer and
cancel a pairing code.

Four messages give access: giving or taking away full trust, switching phone permissions,
pairing another computer, and making a pairing code for a new device. They are refused from
every device, full trust included, with `loopback_only` ("This gives access…, so only the
computer itself can send it"), in the policy and again where each is handled. That is not a
wall around a device with full trust. It can run anything on this computer (add an MCP server
or a hook, or have the agent run a shell command), and such a program can read `port.json`
and do whatever the window does, giving access included. Grant full trust only to a device
you would hand this computer to.

Taking full trust away is one press, and the device is under the ordinary rules from its next
message. Another computer (a device of kind `machine`) cannot be given it. What the device
changes stays after full trust is taken away or the device is removed, as for any phone.

The record is `{user_data_dir}/device-trust.yaml` (readable by you only), never
`config.yaml` and never a workspace file:

```text
version: 1
devices:
  dev_0123456789ab:
    full_trust: true
    paired_at: "2026-12-01T10:00:00Z"   # the device record it was given to
    granted_at: "2026-12-02T09:00:00Z"
```

The daemon reads it again whenever its size or modification time changes, so deleting it, or
setting an entry's `full_trust` to anything but `true`, takes effect on the device's next
message, without a restart. Anything but this shape reads as no full trust: a missing, unreadable
or damaged file, another version, an entry whose `full_trust` is not exactly `true`, a device
that is not paired, another computer, or a `paired_at` that is not the device's. Removing a
device removes its entry, and pairing a phone again makes a new device record, which starts
without it. Giving and taking it away are logged with the device's id and name, each act full
trust let through that an ordinary phone is refused is logged with the device and the verb,
and Doctor shows a warning row while any device holds it, naming the devices on this computer's
window and on full-trust devices only; an ordinary phone gets no such row, as it gets no
device list.

**A device key on this computer (TD-5441).** A paired device's key also works on the
loopback listener (`ws://127.0.0.1:<port>`), so a client on this computer that holds a device
key, such as a local relay for a phone, does not need remote attach on. It is that device
there too, under that device's rules: an ordinary device gets the phone rules and its
permissions, a device with full trust what full trust gives, and never what the window's token
gives. Removing the device closes its connections and refuses its key on both listeners. The
window's token in `port.json` works as before. A first `pair` frame on loopback is refused as
it always was: pairing happens over the Tailscale listener only. If the paired devices file
cannot be read, a token on loopback that is not the window's is told `devices_unavailable`
(retry), as on the Tailscale listener.

**Pair another computer (TD-5015).** One computer can show another's
sessions in its own list, beside its own. On the computer whose sessions you
want to see, choose pair in Settings or run `tst pair`, as for a phone. On the
computer you sit at, open Settings → Computers → "Add a computer" and paste the
`tstdesk://pair` link (the Pair dialog has "Copy link", since a desk can't
scan), or type the address and code. In a terminal:

```text
tst machines                                   # list paired computers and their status
tst machines add 'tstdesk://pair?h=…&p=…&c=…'  # pair with a link
tst machines add 100.64.1.5:39079 ABCD-2345    # or host:port and the code it shows
tst machines remove mch_0123456789ab           # forget one
```

Only Tailscale addresses (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) and
`*.ts.net` names are accepted, checked when you pair and again before every
connection. The other computer must have remote attach on (pairing turns it
on there). This computer connects only while a TST Desk window or a paired
phone is open, and stops 60 seconds after the last one closes. A computer that
can't be reached keeps its last-known sessions in the list, greyed, and is
tried again on its own (or with "Try now"). Its sessions open again when it is
back. Up to 16 computers can be paired. Self-pairing is allowed and shows
every session twice, the copy marked "this computer".

Pairing gives this computer its own key for the other one, exactly like a
phone's, and the other computer lists it under Phones and devices. The key is
kept in the OS keychain (service `com.thatsimpletech.tstdesk`, account
`tst-machine.<mch>`), never in a file. `{user_data_dir}/computers.yaml`
(readable by you only, replaced whole on every write) holds only the index:
for each computer its `mch_` id, its `machine_id`, name, host, port, the
device id it was given there, and the paired and last-seen times. Do not edit
it by hand. Remove asks the other computer to forget this one first, then
deletes the key and the entry; when the other computer is offline, it still
lists this computer until it is removed there. A damaged file is renamed to
`computers.yaml.corrupt-<time>` and the list starts empty; one that cannot be
read is left alone.

What another computer may do here is limited: it can list, open, drive and
answer the approvals of this computer's sessions, but cannot change approval
settings, keys, pairing, jobs, policy rules or anything machine-wide, and it
never sees other computers this one paired (one hop).

**Attach with the token (the older way, TD-3701).** Open the same TST Desk UI
in a browser (the desktop window is Tauri; a phone is not). Connect with
`ws://<bind>:<port>` plus the token in `{user_data_dir}/remote-token`
— not the token in `port.json`. Example:
`ws://100.64.1.2:9xxx` and the file
`~/Library/Application Support/com.thatsimpletech.tstdesk/remote-token` on
macOS. A URL of the form `?ws=ws://…&token=…` (or the same pair in the hash)
fills the form. No account, no relay. Settings shows the address and port and
never the token; copy the token from `remote-token`. The address and token stay
the same across restarts (TD-5005). Settings → **New token** replaces the token
and disconnects every remote client that used it; paired phones keep their own
keys. Turning remote attach off deletes it.

**Android shell (TD-5001).** `android/` builds a sideload APK that loads this
same UI. The phone build accepts only a Tailscale address or a `*.ts.net`
name. Install and the token path are in `android/README.md`. The APK is not
a Play upload.

### `autonomy`

Rootless container isolation for autonomous runs (TD-4301, TD-4302,
spec §12.5). Interactive sessions do not require this. The start
button (TD-4003) refuses without a live container. `runtime` and `image`
live here, never in Python — same rule as model slugs. The named
runtime is Podman; another binary is accepted only if it speaks the
same `run` argv (`--userns=keep-id`, one bind mount of the workspace
at `/workspace`, `--network=none` when the charter wall is deny; a
host allowlist omits that flag so Podman slirp can work, and never
`--network=host`, and `--memory` and `--memory-swap` at the charter's
`caps.shell_memory_mb`, else this file's, else half of RAM, TD-5116,
TD-5160). The argv never bind-mounts `$HOME`, `~/.ssh`, cloud
creds, the OS keychain, or the user-data-dir; there is no extra-mount
API. Firecracker is a follow-up, not this key.

Each command has a container of its own, with a name (`tst-desk-...`).
While a command runs in the background, the later ones and those of the
run's helpers share its network (`--network=container:<name>`), so a test
reaches on `localhost` the server the agent started, and the outside
stays as shut as the charter has it. A command that is stopped, or that
runs out of its time, has its container removed (`rm --force`), because
ending `podman run` alone leaves it running (TD-5602).

A helper the run starts (`delegate`, and every `workflow` task and
checker) is under the same wall (TD-5506): its shell and its hooks run in
the same kind of container, with the same clean environment, network and
memory cap, and none of this computer's variables. It starts no
unattended loop of its own. With no working runtime its commands are
refused, never run on this computer. A helper in its own worktree gets
that folder as `/workspace`, so `git` in its shell cannot reach the main
checkout's `.git`; TST Desk itself commits what the helper changed.

Paths in these commands are judged as the container sees them.
`/workspace` is the workspace folder, so `/workspace/AGENTS.md` is the
protected steering file and `/workspace/../etc` is outside. The
container's home is the workspace folder too, and its own `/tmp` counts
as inside: it goes with the container.

`verify` is the unused validator call for *interactive* mode (spec §12.6
first sentence, TD-4204). It is not the autonomy supervisor. A write
turn may enqueue one validator review of the diff and tests. Write-less
turns never verify. There is no charter and no auto-revert.

| Key | Type | Default | Effect |
|---|---|---|---|
| `runtime` | string | `podman` | Argv0 probed on PATH, or an absolute path to an executable. Empty is a load error. |
| `image` | string | `docker.io/library/alpine:3.21` | Image the container execs. Empty is a load error. Pre-pull it; the argv passes `--pull=never` so a start check cannot phone a registry. |
| `check_every` | int ≥ 1 | `5` | Autonomy turns between validator drift checks (TD-4201, spec §12.6). The check reads what changed since the last one: every changed file, the first 200 lines of each new one (also of one a command made), the new ledger entries and the test results. It is held to the validator's budget as the review after a write is (`verify_max_prompt_tokens`): the oldest changes go first, the names of all changed files stay (TD-5579). When it finds drift and puts files back, the next step names them and the commit. Interactive sessions ignore this. |
| `verify` | `off` \| `after_write` \| `ask` | `after_write` | Interactive: after a filesystem write turn, call the validator once (`after_write`), ask first (`ask`), or never (`off`). Autonomy sessions ignore this. The call streams and sends the validator tier's `extra_body`, so ending the session or quitting also ends the server's work; a timed-out attempt is reported as a verify error, not resent (TD-5146). Stop ends a running review although it starts after the turn has ended: the call is cancelled, which hangs up the stream, the timeline shows `Verify stopped.` with no verdict, and the session is free for the next message. A message already queued behind the review still runs. Stop leaves an `ask` review that is waiting for confirmation alone (TD-5151). The review prompt is cut to fit `verify_max_prompt_tokens` first: shell output loses its head (each output keeps its tail), then the oldest diffs go, with `(N earlier lines omitted)` / `(N earlier diffs omitted)` markers where the cuts are, and the verdict's summary ends with what was left out. A prompt that still does not fit, or has no room for any of the diff, is not sent and is reported as a verify error (TD-5153). |
| `verify_max_prompt_tokens` | int ≥ 1024 \| null | `null` | Most estimated tokens the after-write review's prompt may take: the validator steering, the diffs, the shell output and the instructions together. `null` is 60% of the validator tier's `context_window` (about 39k tokens on a 65,536-token slot, which a local server reading ~390 tokens/s finishes inside the default 120 s `read_timeout`). Never more than `context_window` less `max_output_tokens`, whatever is set. Estimated with the token counter the turn uses, scaled by the ratio learned from the validator endpoint's usage (TD-5007); each review that finishes teaches that ratio too. The 120 s figure holds once that ratio is learned. Before then (a validator endpoint, `base_url` plus slug, that differs from the brain's and has no saved ratio) the flat 4 characters per token can undercount: on a model that reports about 1.6 times the estimate, a full 39k estimate is about 61k real tokens, roughly 156 s at 390 tokens/s, so the first big review there can time out, and a review that times out teaches nothing. Lower it when a slow local validator times out; the first chunk arrives only after the whole prompt is read (TD-5153, TD-5158). |

### `mcp`

User-listed MCP servers (TD-4401). The user names each server in
user-data-dir `config.yaml` — that listing is the load, not dynamic
discovery (TD-601). Interactive and autonomy sessions both load them.
A dead or refused server is a doctor row (`mcp:<id>` after `skills`),
not a dead daemon. Builtins stay registered. The computer-use sidecar
(`computer_use.command` → `mcp/tst-cu-mcp`) is a different product.
A packaged sidecar with empty `command` serves `tstd --cu-mcp` (TD-1725).

Tool names are prefixed `{server_id}__{remote_name}` so an MCP tool
named `fs_read` cannot replace the builtin. Registry provenance is
`mcp:<server_id>`. The approval floor is `ask` (TD-4402 classifies
path/host fields). Settings persist add / disable / remove through
`set_mcp_server` and `delete_mcp_server`; the write is surgical so
teaching comments survive. There is no `env` or `headers` field on those
messages: a rewrite keeps the server's existing ones, unless it changes
the transport or moves the url to another host or port (TD-5161), which
drops them (and a hand-set `allow_remote`) and deletes their keychain
items. Live sessions keep the tool set they attached with until a new session.

**Tokens per server (TD-5110).** A stdio server's `env` and an http
server's `headers` map names to values. A value is either a literal,
which is not a secret because it sits in this file, or
`keychain:<entry>`. A reference names the OS keychain item
`tst-mcp.<server id>.<entry>` (service `com.thatsimpletech.tstdesk`), so
a server can only reach its own items. The daemon reads each item when
it starts that server and gives it to that child's environment, on top
of the daemon's own, or to that server's requests. It never goes into
the daemon's environment, so no other child sees it. A missing or
unreadable item fails that server with a doctor row that names the item;
the server does not start without it. `env` on an http server, or
`headers` on a stdio one, fails the server the same way.
Requests to an http server never use a proxy: `HTTP_PROXY`,
`ALL_PROXY` and the macOS or Windows system proxy are ignored for them,
so a header goes only to the configured URL.

Settings → MCP servers stores a token without ever showing it. Under a
listed server, name it (an env var for stdio, a header such as
`Authorization` for http, whose value is the whole header, for example
`Bearer …`) and save. The value goes to the keychain under the name
lowercased (`GITHUB_TOKEN` → `github_token`) and this file gets only the
reference. Saving a name that already has an entry replaces the value
there. Remove drops the name from this file and deletes its item;
removing the server deletes all of its items. A stored value must be
one line of printable ASCII and at least 8 characters, and its last part
must be 8 or more too (the token in `Bearer <token>`, which is also
scrubbed on its own; TD-5160). Every value the
daemon reads or stores is scrubbed by its exact text from the log, the
audit DB and the events from then on, whatever its shape. Settings
lists each name with where it lives (keychain, stored or not, or this
file); it never shows a value, literal or not.

Strict OpenAI-compatible servers (vLLM, llama.cpp, LM Studio) reject the
whole request when one tool is malformed, so each listed tool is checked
at load (TD-5104). A root `anyOf` / `oneOf` / `allOf` is flattened into
one object schema where that is possible. A tool whose prefixed name is
over 64 characters or uses anything but letters, digits, `_` and `-`, or
whose input schema still fails JSON Schema validation, is left out. The
doctor row and the Settings row name each one with its reason; the
server's other tools still load.

Every tool call carries a progress token (TD-5105). Progress the server
reports resets the call's idle timer, so a render or a build can run past
`timeout_seconds` as long as it keeps reporting, up to
`max_call_seconds`. Progress shows on the tool's row in the step
timeline, on the desktop and the phone. A call that times out, or whose
turn the user stops, sends `notifications/cancelled` to the server so it
can stop its work too. This holds over `http` as well: the reply may be
an SSE stream, and each progress message on it resets the timer the same
way (TD-5136).

**Protocol versions (TD-5136).** TST Desk speaks both MCP eras. It first
sends `server/discover` at 2026-07-28. A server that answers with that
version is used without a handshake: every request carries the version,
TST Desk's name and its capabilities in `_meta`, and over http the
`MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers too, plus an
`Mcp-Param-*` header for each tool parameter the server marks with
`x-mcp-header` (a value that is not plain ASCII goes as
`=?base64?…?=`). A tool whose marks break the spec's rules is left out
and named on the doctor row. Any other answer, or silence for 2 seconds
on stdio, means an older server: TST Desk runs `initialize` offering
2025-11-25 and accepts 2024-11-05, 2025-03-26, 2025-06-18 or 2025-11-25,
sending the session id the server gives and, from 2025-06-18,
`MCP-Protocol-Version`. A server that names only versions TST Desk does
not speak fails with a doctor row that lists them. Over http TST Desk
speaks Streamable HTTP only: a 2024-11-05 server still on the older
HTTP+SSE transport (a `GET /sse` endpoint) is not supported (TD-5161). Every http request
sends `Accept: application/json, text/event-stream`. TST Desk declares no
client capabilities (no roots, sampling or elicitation) and answers only
`ping`, so a call that asks it for input fails. The doctor row reads
`MCP <version>: <n> tool(s) listed`.

When a server says `notifications/tools/list_changed` (on a newer server
TST Desk asks for it with `subscriptions/listen`; an older one sends it
on its stream), TST Desk lists the tools again and swaps that server's
tools in every open session: the next model call is offered the new set,
and a dropped tool is gone. It lists them once more when the server begins to tell of changes, since a tool that came
before that was announced to nobody. Saving MCP settings reloads the servers;
sessions already open keep the tools they had and stop following
changes until they are reopened.

**Off-box servers (TD-5136).** An http server off this machine needs
`allow_remote: true` on that server and an `https` URL. Its `headers`
(a keychain token, say) then go to that host, and only that host. There
is no Settings switch for it: it is set in this file by hand, and
Settings keeps it when it edits the server. Without both, the server
fails at load with a doctor row and nothing is sent.

**Tool search (TD-5127).** Every MCP tool's schema goes into every
request unless they get too big for the window. Once a tier's MCP tool
definitions would take more than `tool_search.threshold_percent` of that
tier's `context_window` (by the same token estimate the context meter
uses, TD-5007), that tier's requests leave them out and carry the builtin
`tool_search` instead. Its description names every MCP tool by server
(names only, about 4,000 characters at most; a server past that is
named with its tool count). The agent calls it with a few keywords, or
`select:<name>,<name>` for exact names, and the best matches (five unless
it asks for up to twenty; named picks load up to twenty, and the result
lists any it had to leave out, TD-5161) load: from the next model call on, their full
definitions are in the request, after every other tool, and they stay
for the rest of the session, through compaction and a restart (the
session's folder keeps the list in `mcp_tools.json`). A tool the
conversation has called is loaded too. A tool's own name that several
servers use, such as `select:search`, loads each of them under its full
name. Nothing here needs a provider feature: the request
is a plain `tools` array, so it works on any OpenAI-compatible endpoint.
`tool_search` is Class A (§4.4); loading a tool grants it nothing, and
each call to it is classified as before. Whether a tier defers is decided
on its first call and kept for the session, so the learned token ratio
cannot make the tool list come and go. A backup model (TD-5120) that
stands in for the tier is offered the tool list sized for its own
window, not the primary's (TD-5161). Measured on the GPU server with six servers
(70 tools, `core/scripts/measure_mcp_tool_search.py`) on the local 27B's
tokenizer: the first request of a turn was 15,294 prompt tokens with
every schema and 8,272 with tool search, and 9,037 after one search
loaded five tools.

| Key | Type | Default | Effect |
|---|---|---|---|
| `servers` | mapping of id → server | `{}` | Listed servers. Ids are lowercase slugs `[a-z][a-z0-9-]{0,31}`, same as credentials. Empty or omitted means none — no extra doctor rows. |
| `tool_search` | mapping | see below | When MCP tool schemas stay out of the request until `tool_search` loads them (TD-5127). |

#### `mcp.tool_search`

| Key | Type | Default | Effect |
|---|---|---|---|
| `mode` | `auto`, `always` or `off` | `auto` | `auto` leaves MCP tool schemas out of a tier's requests once they would take more than `threshold_percent` of its `context_window`. `always` leaves them out whatever their size. `off` sends every MCP schema on every call, as before TD-5127; `tool_search` is then offered only for the builtins that wait behind it (§2 `tools`, a tier's `deferred_tools`). An unquoted `off` works too (YAML reads it, like `no` or `false`, as false, which counts as `off`); an unquoted `on`, `yes` or `true` is refused, since it names neither `auto` nor `always`. |
| `threshold_percent` | number > 0, ≤ 100 | `10` | The share of a tier's `context_window` the MCP tool definitions may take before `auto` leaves them out. Read when the tier makes its first call of the session. |

#### `mcp.servers.<id>`

| Key | Type | Default | Effect |
|---|---|---|---|
| `transport` | `stdio` or `http` | *required* | How the daemon talks to the server. stdio spawns `command`. http POSTs JSON-RPC to `url`. |
| `command` | list of strings | `[]` | Argv for a stdio server. Required when `transport` is `stdio`. A string is a load error (not split). Empty skips the server with a doctor fail. |
| `url` | string | *empty* | `http(s)` endpoint for an http server. Required when `transport` is `http`. Must be loopback unless `allow_remote` is true, and then must be `https`; anything else is refused before any request. Empty skips the server with a doctor fail. |
| `allow_remote` | bool | `false` | http only. Lets `url` be off this machine, over `https` only (TD-5136). Set by hand; Settings keeps it when it edits the server. |
| `enabled` | bool | `true` | When false, the server is skipped (doctor `skip`). |
| `timeout_seconds` | number > 0 | `30` | Longest silence in a tool call: no result and no progress for this long ends the call and sends `notifications/cancelled`. The same over http (TD-5136). Settings keeps it when it toggles or edits the server. |
| `startup_timeout_seconds` | number > 0 | `8` | Time allowed for each step of the handshake (`server/discover` or `initialize`, then `tools/list`), whatever `timeout_seconds` says. Raise it for a server that loads a model before it answers. |
| `max_call_seconds` | number > 0 | `600` | Hard cap on one tool call, stdio or http, progress or not. Never below `timeout_seconds`. |
| `read_only_tools` | list of strings | `[]` | The server's tools, by the name the server gives them (not the `<id>__` name), that only read (TD-5123). Read-only plan mode lets these run and refuses every other tool of the server. Only this list counts: a server's own `readOnlyHint` is not trusted. Names are matched exactly, no globs. It changes nothing outside plan mode: a listed tool still asks like any MCP tool. Settings keeps it when it toggles or edits the server. |
| `env` | mapping of name → string | `{}` | stdio only. This server's own environment values, given to its child and no other process. Names are `[A-Za-z_][A-Za-z0-9_]*`. A value is a literal or `keychain:<entry>` (entry: lowercase letters, digits, `_` and `-`, at most 64). Numbers become strings; a YAML boolean is refused, so quote it. A value may not hold a line break or NUL. These are set last, over anything inherited. |
| `inherit_env` | list of names | `[]` | stdio only. Variables from the daemon's own environment that this server needs, by name (TD-5304). A stdio server gets an allow-list, not the daemon's environment: the list the MCP SDKs use (POSIX: `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM`, `USER`; Windows: `APPDATA`, `COMSPEC`, `HOMEDRIVE`, `HOMEPATH`, `LOCALAPPDATA`, `PATH`, `PATHEXT`, `PROCESSOR_ARCHITECTURE`, `PROGRAMDATA`, `PROGRAMFILES`, `PROGRAMFILES(X86)`, `PROGRAMW6432`, `SYSTEMDRIVE`, `SYSTEMROOT`, `TEMP`, `USERNAME`, `USERPROFILE`, `WINDIR`), plus `LANG`, `LANGUAGE`, every `LC_*`, `TMPDIR` and `TZ` (Windows: `TMP`, `TZ`), and `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` and `ALL_PROXY` in either case when the value carries no password. A value that is an exported shell function is never passed. Anything else, such as `NODE_OPTIONS`, `JAVA_HOME`, `PYTHONPATH` or a token exported in your shell profile, is passed only when named here, and then whatever it looks like. Names are `[A-Za-z_][A-Za-z0-9_]*`, or `PROGRAMFILES(X86)`; on Windows they match in any case. A server that fails to start says to look here. Config only; the Settings form keeps the list while the command stays the same. |
| `use_proxy` | bool | `true` | Whether this server goes through `network.proxy` (or the proxy the daemon was started with): a hosted http server's requests, or a stdio server's `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`/`ALL_PROXY` (TD-5424). `false` keeps it direct. A loopback http server is always direct. Config only; a Settings save keeps it. |
| `headers` | mapping of name → string | `{}` | http only. Extra headers on every request to this server, same value rules as `env`. Names are HTTP field names, one spelling each (case is ignored). `Accept`, `Connection`, `Content-Length`, `Content-Type`, `Host`, `Transfer-Encoding` and MCP's own `MCP-Protocol-Version`, `Mcp-Session-Id`, `Mcp-Method`, `Mcp-Name` and `Mcp-Param-*` are TST Desk's own and are refused. Another `Mcp-` name, such as a server's `Mcp-Api-Key`, is allowed (TD-5161). |

<!-- verify: model -->
```yaml
presets:
  demo:
    brain:
      slug: demo/brain
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    worker:
      slug: demo/worker
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    validator:
      slug: demo/validator
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
active_preset: demo
credentials:
  openrouter:
    name: OpenRouter
search:
  base_url: http://127.0.0.1:8888/search
  timeout_seconds: 15
  max_results: 8
  fetch_max_bytes: 200000
  fetch_page_chars: 30000
  fetch_cache_seconds: 900
embeddings:
  base_url: http://127.0.0.1:8080/v1
  model: nomic-embed-text
  timeout_seconds: 2
  top_k: 4
  token_budget: 2000
project_context:
  token_budget: 2000
steering:
  claude_global_fallback: false
session:
  log_max_events: 10000
  send_file_max_bytes: 536870912
  send_file_session_max_bytes: 4294967296
provider_retry:
  max_retries: 3
  initial_delay: 1.0
  max_delay: 60.0
scheduler:
  max_run_seconds: 900
computer_use:
  command: ""
  browser: panel
  grounding:
    base_url: ""
    timeout_seconds: 8
  local_worker_preset: vllm
  max_prompt_images: 1
remote:
  bind: ""
notify:
  slack:
    enabled: false
    host: ""
    timeout_seconds: 5
  ntfy:
    enabled: false
    host: ""
    timeout_seconds: 5
  discord:
    enabled: false
    host: ""
    timeout_seconds: 5
  telegram:
    enabled: false
    host: ""
    timeout_seconds: 5
  email:
    enabled: false
    host: ""
    port: 587
    security: starttls
    username: ""
    from_address: ""
    timeout_seconds: 30
autonomy:
  runtime: podman
  image: docker.io/library/alpine:3.21
  check_every: 5
  verify: after_write
  verify_max_prompt_tokens: null
mcp:
  servers:
    example:
      transport: stdio
      command: ["python", "-m", "some_mcp"]
      enabled: true
    render:
      transport: stdio
      command: ["python", "-m", "render_mcp"]
      timeout_seconds: 120
      startup_timeout_seconds: 30
      max_call_seconds: 1800
      env:
        RENDER_TOKEN: "keychain:render_token"
        RENDER_QUALITY: "draft"
    loop:
      transport: http
      url: http://127.0.0.1:9
      enabled: true
      headers:
        Authorization: "keychain:authorization"
  tool_search:
    mode: auto
    threshold_percent: 10
engine:
  kind: native
  binary: ""
voice:
  base_url: ""
  credential: ""
  timeout_seconds: 30
power:
  stay_awake: mains
```

### `hooks`

Commands TST Desk runs at five points in a session (TD-5134). The same block can go in a
workspace's `.tst/config.yaml` (§4.12), where it applies only once you trust that file. Your
hooks run first, then the workspace's.

| Key | Type | Default | Effect |
|---|---|---|---|
| `session_start` | list of hooks | `[]` | Runs when a session's loop starts (open, and again after a restart revives it). What it prints goes to the model with the next message. |
| `user_prompt` | list of hooks | `[]` | Runs on each message you send, before the model sees it, including one sent while a turn runs (it joins that turn). It can add context, or block the message: the window shows why and the model never sees it. In `tst run`, a blocked message exits 3 (refused). |
| `before_tool` | list of hooks | `[]` | Runs for a tool call after the decision classifier and your policy have decided, and only when they would let it run or ask. It can block the call (`hook_blocked`, which `tst run` counts as refused), or make a call that would run on its own wait for your approval. It cannot approve anything. In an unattended run nobody can approve, so its ask refuses the call. |
| `after_tool` | list of hooks | `[]` | Runs after a tool call succeeds. What it says goes back to the model with the result, after it, so a long result cut to `max_result_chars` still carries it. |
| `after_write` | list of hooks, up to 10 | `[]` | A formatter or linter on the files each write changed, with its own keys (`match`, a `command` list, no `tools`); see `hooks.after_write` above (TD-5135). |
| `stop` | list of hooks | `[]` | Runs when the model ends a turn, before the done-check (§4.9). A block sends its reason back to the model and the turn goes on, up to 3 times a turn. |

Each hook:

| Key | Type | Default | Effect |
|---|---|---|---|
| `command` | string | required | A shell command, run in the session's folder with secret-shaped variables removed from its environment, plus `TST_HOOK_EVENT`, `TST_SESSION_ID` and `TST_WORKSPACE`. It gets the event as JSON on stdin. In an unattended (autonomy) run it runs in that run's container, like its shell calls: the image's `/bin/sh` in `/workspace`, with only the workspace bound in, the charter's network and the memory cap, so a host path such as `~/bin/check.sh` is not there. If the container cannot start, the hook is recorded as an error and does not run on your computer. |
| `timeout_seconds` | number, up to 600 | `30` | How long it may run before it and what it started are killed. A timeout changes nothing. |
| `tools` | list of globs | `[]` | `before_tool` and `after_tool` only: the tool names it runs for (`shell`, `fs_*`). Empty is every tool. |
| `name` | string | none | A label for the inspector. |

What a hook says, by exit code:

- **0, nothing printed:** nothing to say.
- **0 and a JSON object:** `decision` is `block`, `ask` (`before_tool` only) or `allow`;
  `reason` says why; `context` is text for the model (a `before_tool` hook's context reaches it
  on the call's result, failed or not, TD-5161). `allow` is ignored: a hook can only
  tighten, never loosen.
- **0 and plain text:** context for the model on `session_start` and `user_prompt`; ignored on
  the others.
- **2:** block, with what it printed on stderr as the reason.
- **Anything else, a timeout, or a command that will not start:** recorded and otherwise
  ignored.

Every run is a `hook_run` event and a row in the audit database's `hook_runs` table, with
secrets redacted. **More → Hooks** lists the session's active hooks and each one's last result.

<!-- verify: model -->
```yaml
presets:
  demo:
    brain:
      slug: demo/brain
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    worker:
      slug: demo/worker
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
    validator:
      slug: demo/validator
      base_url: http://127.0.0.1:11434/v1
      input_price: 0
      output_price: 0
      cache_read_price: 0
      context_window: 8192
      max_output_tokens: 256
active_preset: demo
hooks:
  before_tool:
    - command: "~/bin/no-force-push.sh"
      tools: ["shell"]
      timeout_seconds: 10
      name: no force push
  user_prompt:
    - command: "date"
```

### `engine`

Which agent loop new sessions start. The window is always a viewer; this picks whose loop it is viewing.

| Key | Type | Default | Effect |
|---|---|---|---|
| `kind` | `native` or `grok` | `native` | `native` is the TST 3-tier OpenAI-compatible loop. `grok` spawns the installed Grok Build CLI over ACP (`grok agent stdio`). Auth for grok stays in `~/.grok/auth.json` — never this file. New sessions pick up a change; a running session keeps the engine it started with. Settings → Engine offers Grok once its program is on this computer. A chat whose Grok program is gone says so, with **Use the built-in engine**: it sets `native` here, or the model new chats use when that one runs on Grok, and sends that message in a new chat. |
| `binary` | string | empty | Path to the `grok` executable. Empty means PATH, then `~/.grok/bin/grok`. |

The Grok CLI itself is unchanged: `grok`, `grok -p`, `grok agent stdio`, SSH, and tmux keep working with or without TST Desk.

### `voice`

Hold-to-talk dictation (TD-4701). This block only names a transcription endpoint, used when `speech.base_url` is empty; `speech.enabled` turns dictation on or off, here and in Settings (TD-5538). Works with whichever engine the session is running — it fills the composer, it does not talk to the agent loop.

| Key | Type | Default | Effect |
|---|---|---|---|
| `base_url` | string | *empty* | OpenAI-compatible `/v1` root. `tstd` POSTs `{base_url}/audio/transcriptions`. Empty names none. The host is configuration, never Python. |
| `credential` | string | *empty* | Named key from the catalog: a lowercase slug, never another keychain item's name. Required when `base_url` is off-box; omit on loopback. |
| `timeout_seconds` | float > 0 | `30` | How long to wait for the transcription response. |

### `power`

Whether the computer stays awake while an agent works (TD-5598). A turn, a helper, a review
and a background command keep it awake, a server that the agent left running too, and also
while a turn waits for its model server. A turn that only waits for you does not, unless a
paired phone that shows alerts is connected and the computer is plugged in: asleep, it would
never hear your answer. Half a minute after the last work the computer may sleep
again. A closed lid, Sleep in the menu and the screen's own switching off are left alone.
macOS holds it with `caffeinate`, Windows with its own request, and Linux with each of
`gnome-session-inhibit`, `kde-inhibit` and `systemd-inhibit` that is installed.

| Key | Type | Default | Effect |
|---|---|---|---|
| `stay_awake` | `mains` or `always` | `mains` | `mains`: only while the computer is plugged in. `always`: on battery too. The "Keep the computer awake on battery too" switch in Settings → Appearance writes this key. |

### A preset

Every preset declares all three tiers. Omitting one is a load error naming it. The one
exception is a preset with `engine: grok` (TD-5239): the Grok CLI brings its own model, so
it may leave all three out. It is all three or none.

| Key | Type | Effect |
|---|---|---|
| `brain` | tier | Opens a chat: the router sends a chat's first two model calls here, then hands over to `worker` for good. Plan mode, and three consecutive worker failures, bring it back. The count is kept with the chat, so a restart does not reset it (JOURNEY1-10). With `brain_every_message`, the count starts again at each message you send. |
| `worker` | tier | Everything after the brain's first two calls: tool calls, edits, the rest of each answer, plain questions included, plus the tool-call classifier, compaction and summaries. |
| `validator` | tier | Reviewing diffs and tests. Interactive mode may call it once after a turn that wrote a file (`autonomy.verify`, TD-4204), not before the turn ends. Autonomy supervision is a later story. |
| `brain_every_message` | bool | A team's "Brain opens every message" switch: the brain's two calls count from each message you send instead of from the chat's start, so it answers plain questions and plans each task. Adds at least one Brain call per message. Default `false` (JOURNEY1-10). |
| `engine` | `native` \| `grok` | Which agent loop a chat on this preset uses (TD-5239): TST Desk's own three-tier loop, or the installed Grok CLI. Default: none, which means the `engine.kind` setting, as before. A chat takes its engine when it is created and keeps it: switching an open chat to a preset that names the other engine is refused with `engine_mismatch`, and so is a chat on TST Desk's own loop switching to a preset with no tiers. A scheduled job's own `engine` pin wins over the preset's; a job that pins none takes the preset's. With `grok`, `overrides` and `fast` are a load error: both act on TST Desk's own loop. While the active preset has no tiers, memory distill runs on the first preset that has them, and is skipped when none does. |
| `label` | string | The name the composer's model picker, its chip and the account row show for this preset. A preset with no label is left out of the picker (unless it is the current one). Default: none. |
| `description` | string, up to 120 characters | One line under the label in the picker: what this model is for. Default: none. |
| `picker` | `primary` \| `more` \| `team` | `primary` puts the preset on the picker's main list; `more` puts it under "More models"; `team` (a preset whose tiers use different models) puts it under "Teams", a submenu shown only when one exists. Default `primary`. |
| `group` | string, up to 20 characters | The section of the picker's main list this preset sits in (TD-5236). Default: none, and TST Desk then chooses: `Grok` for a preset on the Grok engine, `Local` when every tier is served on this computer (after a bound key's host is taken into account), else `API`. A server elsewhere on your network reads `API` until you write `group: Local`. Any other name makes a section of its own, listed after those three. With one section in all, the picker shows no headings. |
| `slot` | 1 to 9 | A quick-switch slot (TD-5236): ⌘⌥ and that digit on macOS, Ctrl+Alt and that digit elsewhere, does what a click on this preset's row in the picker does. Default: none. Two presets with the same slot are a load error naming both. A copy made with Duplicate does not take its source's slot. |
| `fast` | map | The model's Fast mode: the picker shows a Fast switch under Effort only for a preset with this block. `hook_url` is a loopback switch for a local model that gets faster by borrowing hardware: the daemon POSTs `{"model": hook_model, "on": true\|false, "by": "tst-desk"}` and reads the reply (409 with `error` = it will not switch now, and the switch stays off); at the start of each turn it GETs the same URL and turns the toggle off if the switch already ended Fast. `hook_model` names this model at that switch. `extra_body` is merged into every request while Fast is on, for an API model with a priority or fast tier. Either or both. `note` is one line the switch shows while it turns on, e.g. "Borrows all four GPUs; about 2 min to switch". `hook_url` must be loopback. Default: none. The Ultracode switch after Fast is not a preset key: every model has it (§2 `session` `default_ultracode`, §2 `workflow`). |
| `overrides` | map | Context settings for chats on this model, in place of the global ones of the same names (TD-5234). Six sections may appear, each with any of the keys listed: `session` (`default_effort`, `default_ultracode`), `clear_tool_results` (`enabled`, `keep_recent_tool_results`, `clear_at_least_tokens`, `exclude_tools`), `compaction` (`summary`, `summary_prompt`, `summary_max_tokens`, `summary_timeout_seconds`, `background_percent`, `reinject_files`, `reinject_tokens`, `fold_at_tokens`), `consult` (`tiers`, `max_per_turn`), `workflow` (`max_parallel`, `max_tasks`) and `computer_use` (`max_prompt_images`). Each key means what it means in its §2 section and has the same limits. A key the model sets wins; a key left out, or `null`, keeps the global value; a list replaces the global list whole. A chat takes these when it is opened on the model or switched to it, like the model itself, and keeps them until it is switched again. Switching a chat to a model that sets `session.default_effort` or `session.default_ultracode` sets that chat's effort or Ultracode switch to it; a model that leaves them out leaves the chat's own choice alone. Any other section or key is an error at load: approvals, shell rules, MCP servers, hooks, remote attach, notifications, autonomy and keys cannot be set per model. Default: none. |

Routing is turn-count and failure driven; it reads nothing from this file beyond the three tier
definitions and `brain_every_message`. Every reply in the chat names the role and model that
wrote it, and a line marks each hand-over from one role to another. The composer has no tier chip (TD-5172); a client can still pin a tier
for a session with the `set_tier` message.

### A tier

| Key | Type | Default | Effect |
|---|---|---|---|
| `slug` | string, non-empty | none | The model identifier sent as `model` on every request. Optional **only** when `base_url` is on loopback — see §3.4. `slug:` with no value means the same as leaving it out; `slug: ""` is an error. |
| `base_url` | string | *required* | The OpenAI-compatible endpoint when the bound credential has no host of its own. Requests go to `{base_url}/chat/completions`, or to `{base_url}/responses` or `{base_url}/messages` for a model that needs that API (`api`, below). A credential `base_url` wins (TD-1718). |
| `api` | `chat`, `responses`, `messages` or unset | unset | Which API the model is asked through (TD-5517). `chat` is Chat Completions, `responses` is OpenAI's Responses API, `messages` is Anthropic's Messages API (TD-5526). Unset takes the API of the `prompt_caching` rule that matches the model, if there is one (§2). Otherwise it starts on Chat Completions and moves to the Responses API when the server refuses a request and names it, as OpenAI does for tools on its current models; see §3.6. Set it to skip that first refusal, or to `chat` to never move. |
| `credential` | string | none | Named key from `credentials`. A bound id is sent even on loopback, and that key's host is used when set. Unbound loopback sends no key. Unbound remote sends the `openrouter` key only when its `base_url` is that key's own host; any other host gets no key and keeps its own URL (DOCS2-05). |
| `input_price` | float ≥ 0 | *required* | Dollars per **million** prompt tokens that were not served from cache. |
| `output_price` | float ≥ 0 | *required* | Dollars per **million** completion tokens. |
| `cache_read_price` | float ≥ 0 | *required* | Dollars per **million** prompt tokens served from cache. |
| `cache_write_price` | float ≥ 0 | unset | Dollars per **million** prompt tokens the provider stores in its cache on a call, when it charges more for those than `input_price` (1.25 times input on Anthropic models). Counted from the response's `prompt_tokens_details.cache_write_tokens`. Unset charges them at `input_price`, which is what the meter did before this key existed (TD-5280). The model-card refresh fills it in when the host's list has it, or a `prompt_caching` rule knows it and the entry has none (TD-5526). |
| `prompt_cache` | bool | `true` | Ask for prompt caching where a `prompt_caching` rule matches the model (TD-5526, §2). `false` stops asking; a model on Anthropic's own server is then asked through Chat Completions. Settings' **Prompt caching** switch writes it. `false` also stops the calls of `keep_prompt_warm` (§2). No effect on a model without a rule. |
| `context_window` | int > 0 | *required* | The compaction budget — see below. For a model added from Ollama, the walkthrough's test writes the window Ollama reports for it. |
| `max_output_tokens` | int > 0 | *required* | Sent as `max_tokens` on the tier's requests, and the answer reservation subtracted from `context_window` — see below. A turn's reply that spends all of it thinking, or stops inside a tool call, is asked once more with a larger cap, and a larger cap that worked is where the session's later calls to that model start; see "A reply that spends the whole cap thinking" below (TD-5233, TD-5461). |
| `vision` | bool or unset | unset | Whether PNG/JPEG/GIF/WebP attachments are accepted on user turns routed to this tier (TD-4705), and whether `fs_read` returns an image file, or PDF page images on request, as an image the model sees (TD-5130). `true` or `false` always wins. Unset follows the model (TD-5435): on when its server's model list says it takes images, otherwise when its name matches `vision_models`, otherwise off — see §2 `vision_models`. Set `true` for a model that reads images but neither says so; set `false` to keep images away from one that does. |
| `reasoning_effort` | bool | `false` | When `true`, the picker's effort level (`low`, `medium`, `high`, `xhigh`, `max`) goes out as `reasoning_effort` on this tier's turn requests, and on the requests of delegate and workflow children that run on it (TD-5195). A compaction summary sends `low` (TD-5513). Ultracode is never sent: it is a switch, not a level. Turn it on only for a gateway or provider that supports the field. |
| `free` | bool | `false` | This model costs nothing: your own server on a public address, or a free tier (TD-5458). A remote tier whose prices are all `0` and whose host reports no cost (`usage.cost`) has its calls counted as unpriced, and the cost meter shows its figure as a floor (`$1.20+`) naming the model, never a silent `$0.00`. `true` says `0` is the truth. Loopback and private-network hosts (LAN, Tailscale, `.local`) are taken as free without it. A cost the host reports always wins over the prices. |
| `extra_body` | map | none | Extra JSON fields added to every chat request the tier makes: the turn, a delegated worker, the after-write review and the drift check of an unattended run (validator tier), memory distillation (worker tier), and (on the worker tier) the tool-call classifier, DoD polls and judgment calls that run on the worker. They fill in only fields the request did not set itself. For provider-specific settings such as a llama.cpp server's `chat_template_kwargs` — see §3.6. It cannot set `model`, `messages`, `tools`, `tool_choice`, `stream`, `stream_options`, `max_tokens` or `max_completion_tokens`, and its values must be plain JSON; a load error names the problem. Sent as written: never put a key or token here. |
| `verdict_extra_body` | map | none | Merged over `extra_body` on the worker tier's one-word verdict calls only: the tool-call classifier, DoD polls and judgment calls that run on the worker. Nested maps merge and this map wins a clash. The turn, a delegated worker and memory distillation never send it. Same rules as `extra_body`; it does nothing on the brain and validator tiers. Use it to turn a reasoning model's thinking off for an 8-token answer — see §3.6. |
| `deferred_tools` | list of patterns | `[]` | Builtin tools this tier's model sees by name and first sentence only, inside `tool_search`'s description, the way MCP tools are deferred. fnmatch patterns such as `github_*`. The model loads one with `tool_search` (`select:<name>`) and it stays in the request for the rest of the session; a tool the conversation already called stays offered. For small or heavily quantized models that lose the tool-call format when the tool list is long: a 1-bit DeepSeek V4.1 breaks past about 18k characters of definitions, and the full builtin set is about 42k. `tool_search` and MCP tools never match. It adds to `tools.core_set` (§2 `tools`): with both, a core tool that matches a pattern waits too. |
| `echo_reasoning` | bool | `false` | Send the model's plaintext thinking back as `reasoning_content` on the assistant tool-call step it led to. For interleaved-thinking models served by llama.cpp or vLLM (DeepSeek V4.1, Qwen3): without it every step sees an empty think block and plans again from scratch. Skipped when the reply carried OpenRouter `reasoning_details`, which are echoed on their own. A host that refuses a request with "The `reasoning_content` in the thinking mode must be passed back to the API." turns it on for that model (endpoint and slug) for the rest of the session, and the refused call is sent once more (TD-5476); a refusal that a `provider_retry` resend got past counts too. It is logged once. While this is off, each step's thinking is held in memory for the running turn only, never sent or saved, and dropped when the turn ends; the refusal puts it on that turn's steps, so the resend carries all of it. What the session learned is not saved: a restarted session starts off again. |
| `reply_guard` | map | none | Watch each streamed reply and cut it at the first sign it has turned to junk: characters from a script nobody in the conversation writes (`junk`, `junk_ratio` default 0.06), one pattern repeated far past real text (`repetition`), tool-call markup in the visible text of a call that offered tools (`leaked_markup`), or thinking past `max_reasoning_chars` (0 = no cap). The partial reply is withdrawn like a stall and the request is sent again up to `retries` times (default 2); after a thinking-cap cut the retry merges `retry_extra_body` (e.g. `chat_template_kwargs: {enable_thinking: false}`). For small or heavily quantized local models. |
| `connect_timeout` | float > 0 | `30` | Seconds to open the connection to `base_url`. |
| `read_timeout` | float > 0 | `120` | Longest wait for any bytes from the server, the response headers included. A local model reading a long prompt sends nothing until its first token, so this is the knob for slow prefill — see §3.5. |
| `total_timeout` | float > 0 or `null` | `null` | Wall-clock cap on one attempt, streaming included. `null` means no cap. A stream cut by it after output began is not retried. Before TD-5106 the client had a field named "total" set to 180; it was only the wait for a free pooled connection and never bounded a request. That wait stays 180 s and is not a key. |
| `stream_idle_timeout` | float > 0 or `null` | `300` | Aborts a stream that sends no usable chunk for this long. SSE keep-alive comments (`: ping`) do not count, so a server that only pings is caught; `read_timeout` alone never catches it. A stall before any output is retried under `provider_retry`. A stall partway through a turn's reply withdraws the partial reply from the window and asks once more (TD-5159, see `provider_retry`), a fresh request whose own stalls before output are retried too; a second stall after output began ends the turn as `stream_stalled`. A delegated worker's reply is asked once more the same way (TD-5515). Reading stops at `data: [DONE]`, so a server that holds the body open after a finished reply is not a stall (TD-5152). A llama.cpp `prompt_progress` event (sent when `extra_body` asks for `return_progress: true`) counts as a sign of life and is never shown (TD-5183, §3.5). `null` turns the watchdog off. |
| `fallbacks` | list of tiers | `[]` | Backup endpoints, tried in order when this tier's own endpoint is down (a refused connection, a 5xx, a rate limit or a stall, once `provider_retry` is spent, TD-5120) and, at once, when its account is out of credit. Each entry is a whole tier with its own `slug` (required), `base_url`, `credential`, prices, `context_window`, `max_output_tokens` and timeouts; nothing is inherited. Config only — see §3.7. |

**Prices are per million tokens, and they are yours to keep accurate.** They drive the live
cost meter, the audit trail, and the spend cap. Nothing verifies them against your provider, so
a wrong number here buys you a wrong cap, not an error. A preset priced at zero (the `local`
and `vllm` presets) honestly reports a cost of zero.

**A price change reaches chats that are already open (TD-5468).** Unlike the other tier
settings, which an open chat keeps until it switches entries or the app restarts, a new price
(or `free`) applies to the next call in every open chat at once, a running turn included. Each
call is priced for the model and endpoint it went to, by the chat's own entry first, so two
entries that price the same model differently each keep their own. Calls already recorded keep
the cost they had, and a call recorded as unpriced stays counted that way.

**What was read again at full price (TD-5588).** A provider with a prompt cache charges
`cache_read_price` for the part of a request that it remembers from the one before, up to the
first thing that differs. When at least 10,000 tokens that the chat had sent before were not
remembered, the card under the cost names the reason, how often it came and what it cost more
than from the cache: another model went on, the thinking level, the tools, the instructions or
the file list changed, older steps were summed up, an older picture, result or message changed,
a pause of over 5 minutes, or none of these. A provider that does not report cached tokens gets
no line, and what helpers (`delegate`, `workflow`, `consult`) send is not looked at. After a
restart the sums go on; of the last request before it only the pause can be named.

**`context_window` is a compaction budget; `max_output_tokens` is also the output cap.**
`context_window` is never sent. `max_output_tokens` is sent as `max_tokens` on the turn and a
delegated worker's requests (TD-5008); the validator review, the supervisor
check and memory distillation already sent it. Together they set the point at which the
conversation is compacted: at 80% of `context_window - max_output_tokens`, the oldest messages
are replaced by an extractive summary, keeping the system message and the two most recent user
turns. No model call is spent doing it. The session stores the summary as a second system
message, but a request carries only one: the summary joins the first system message, and any
later system message goes ahead of the next user message. Strict local chat templates (Qwen
3.5 and later, Mistral) refuse a system message anywhere but first; others, such as Llama 3 and
Gemma 4, render it (TD-5142). If a server reports that its template raised an error on a
conversation (llama.cpp, or a server that names jinja2's exceptions), the turn fails once with
`template_error` and names the template's reason. It is not retried, because the same messages
fail the same way. So:

- `context_window` must be no larger than what the *server* actually serves. A local server
  usually caps context well below the model's architectural ceiling; setting the ceiling here
  means compaction never fires and the server silently truncates instead — and what it drops
  first is your steering block.
- `max_output_tokens` caps generation, and the provider counts a reasoning model's thinking
  inside that cap. Size it for the thinking plus the answer, or turn the thinking down with
  `extra_body` (§3.6). A reply cut off at the cap ends with `finish_reason: length`: cut text
  is kept, the cap is logged, and the model is told once to go on from there (TD-5502, below).
  A cut tool call is asked once more at a larger cap (TD-5461,
  below); one cut again is not run, and the model gets the call back with empty arguments and a
  note to send smaller pieces. Raising the cap also shrinks the
  compaction budget, so on a small window it is a trade. The tool-call classifier, DoD polls
  and judgment calls that run on the worker tier keep their own 8-token cap; on a reasoning
  model, turn their thinking off with `verdict_extra_body` (§3.6).

**The agent is told how long one reply may be (TD-5557).** The standing instructions of the agent
that runs the turn name its model's `max_output_tokens` and say what to do with longer work: save
it as a file in the project, in several calls if one would be too long, and say in the reply where
it is. A file saved there counts as handed in, also when you asked for "the complete file", and
work is not made smaller only to fit into a reply. What fits stays in the reply: answers,
commands, snippets, texts to read, a whole file you asked to see there. The number is the setting of the model that is asked, a backup's own one included,
and never a cap that a session raised (below), which shrinks as the chat grows: so the words are
the same in every call and a provider's prompt cache holds, until you change the model or the
setting. Delegated workers are not told, and a Grok-engine session has instructions of its own.

**A reply that spends the whole cap thinking (TD-5233).** When a turn's reply ends at the cap
with only thinking (`finish_reason: length`, no text and no tool call), the daemon withdraws it
(`assistant_retract`, reason `output_cap_thinking`) and sends the same request once more, with
no wait, at a larger `max_tokens`: four times the cap or 131072, whichever is larger, and no
more than the room left in `context_window` after the prompt and a margin of 5% of the window
(at least 1024 tokens). If that is less than twice the cap there is no retry. A cap of 4096 on
a 262144 window with a 28k prompt is asked again at 131072. Later
attempts of the same model call, such as a retry after a stall, keep the larger cap. If the
larger request is refused before any output with an error that is not retried (a 402 because
OpenRouter reserves `max_tokens` against your balance, a 400), the turn
ends as if there had been no retry and the log names the refusal. A larger request the account
has no credit for goes to the tier's next backup instead, when there is one (§3.7). If it is
refused as too large for the model (`context_overflow`), the turn shrinks the conversation and
asks again, at most twice, as it does for any request that does not fit (TD-5456). The window
the session works to from then on counts the reply room that was asked for along with the
conversation, so a short chat keeps most of its window. Stop before the larger request
has written anything keeps nothing; once it is writing, Stop keeps what it wrote, as any Stop
does. A reply that still has no answer fails the turn as `output_cap_thinking`, and the chat
names the entry whose `max_output_tokens` applied (for example `presets.mine.worker`, or
`presets.mine.brain.fallbacks[0]` for a backup) and says to raise it in Settings → Configuration. New chats use the new
limit; an open chat keeps the settings it started with. An empty reply that did not end at the
cap is asked once more. When that one is empty too, the agent is told once that its reply was
empty and to carry on or give its final reply; a third one in a row fails as `empty_completion`,
and resending is the fix. When the reply was to answer a question of the app's own, the second empty one ends the
turn without that answer (see "How a job ends"). A call that goes through re-arms both, so a long turn's hiccups hours
apart each get their own (TD-5465). Either line suggests a new chat only
when the conversation has reached the point where it would be compacted. There is one such
retry per model call, apart from the stall retry, and `provider_retry.max_retries: 0` turns it
off. A delegated worker, the after-write review and memory distillation do not retry this way.

**A reply cut in plain text goes on (TD-5502).** A reply that stopped at the cap with text and no
tool call is kept as it is, and the turn does not end there: the model gets a note that names the
limit and asks it to go on from where it stopped, so a next step it had announced still happens.
The note also says to save the whole as a file in the project when more is left than one reply holds
(TD-5557), except in plan mode and to a delegated worker.
That call asks for the larger cap above when the window has room for one, and is made at the
usual cap when it has not or the host refuses the larger one. There is one such call per cut-off
reply: when the reply that goes on is cut in plain text too, it ends the turn as the answer. The
same holds for a delegated worker, at its own cap, and both parts are its report; when the second
is cut too, the report comes back marked as stopped before finishing (TD-5501).
`provider_retry.max_retries: 0` turns it off.

**A raised cap that worked is kept; a cut tool call is retried (TD-5461).** A reply that stopped
at the cap inside a tool call gets the same one retry at the larger cap (`assistant_retract`
reason `output_cap_tool_call`); a call cut again gets the note above. When a call at the larger
cap comes back with an answer, the session keeps that cap for the model (one model on one host)
and later calls to it start there, in this turn and the next ones, so a model that needs the room
stops paying for a cut-off call at every step. The kept cap is cut to the room the window has
next to each prompt, so it shrinks as the conversation grows, and it never goes below the tier's
`max_output_tokens`. A larger request the host refuses is not kept, and a kept cap the host
refuses before any output is dropped and the same call is made at the tier's cap. Config is not
written: a new chat starts from `max_output_tokens` again.

**Seeing and steering compaction (TD-5109).** The title bar shows how full the window is, such
as `12k / 64k`, from the daemon's own estimate of the next request (measured as described
below). The bar turns amber in the last quarter before compaction and red once the next request
would compact. Hover it for the exact figures, the point where compaction triggers, and a
**Compact now** button. Three ways to compact without waiting for the budget:

- **Compact now**, or `/compact` alone in the composer: everything between the system message
  and the latest user turn becomes the summary. The latest turn stays word for word.
- `/compact keep the parser work` (any words after the command): the same, and the summary
  opens with those words. A message that mentions any of their longer words (four letters or
  more) keeps up to 600 characters instead of 200, and when the summary is over its cap, older
  messages that don't mention them are dropped first. This is plain text matching, not a model
  call, so it costs nothing and gives the same result every time. Guidance past 500 characters
  is cut.
- **Summarize from here**, beside **Edit** on a user message: that message and everything after
  it become the summary; everything before it stays word for word.

None of these runs while a turn is in progress. Stop the turn first, or wait for it. They change
what the model is sent, not the window: every message stays on screen. A message that is already
inside a summary can't be the start of another one; a message before or after that summary still
can, and that holds after the app restarts. Each summary opens with how many of your messages it
stands for, which is how a message is found again. The timeline records each compaction with
who asked for it, the token counts before and after, and the guidance. Grok sessions keep Grok's
own slash commands and don't show the gauge.

**The task list outlives compaction (TD-5122).** On the native engine the agent can keep a task
list with its `task_list` tool: the first call sends the whole list, every item `pending`,
`in_progress`, `done`, `blocked` or `dropped`. An item's text longer than fits (200
characters, 300 for its check, 500 for its note) is saved cut, and the reply names it, so the
status changes in the call are kept (TD-5498).

Later calls send only what is new (TD-5589): each item by its number `n` on the list at the end of
the request, with the fields that change, and `n: 0` for a new item. What a call does not name
stays as it is, and a finished step gives way only when a new one finds the list full (50 items).
The reply is one line, "Saved: 21 of 30 done. Next: 22. …". In the list at the end of a request an
open step has its check and its note, a finished one its number and its name; the notes of a review
bring the whole list. A call in which no item has a number is a whole list and replaces the last
one, except for the steps it leaves out unfinished; so a model that writes its list anew each time
works as before. Once a call of a turn had a number, all later ones of that turn are changes. With
`enforcement: remind` or `off`, and in a helper, no request ends with the list: there the tool asks
for the whole list each time and the reply has it.

Every compaction, by the budget or by any of
the three ways above, ends its summary with the list as it stands, under
`[Kept across compaction]`, so the plan stays in front of the model after the turns that made it
are summarized. A later compaction carries only the newest list. The Plan pane shows the list,
and a strip above the composer shows how far along it is and the item in progress; tap it to see
every item. On a phone the strip is where the list shows, since the chat is the one pane on
screen. The strip goes away once every item is done; the Plan pane keeps the finished list. The
list is saved with the session's events and comes back after a restart: when a long step pushes
its last copy out of the event log's window (`session.log_max_events`), the daemon logs it again
at once. Lowering `log_max_events` while a session is stopped can window an old list away; the
agent's next `task_list` call writes it again. Editing a message or switching to another version
of it (TD-5161) gives the branch its own list: the newest one that branch saved, or none if it
never made one. A branch that starts from a compaction summary keeps the list it had. A delegated
worker or research child has no task list.

**How the prompt is measured (TD-5007).** The estimate counts the message text, the tool-call
arguments, every tool definition the request sends (as the request serializes it — a few
thousand tokens on every call), and 4 tokens of chat-template overhead per message. It starts at
4 characters per token. Once an endpoint reports `usage.prompt_tokens` for a main turn call, the
ratio between that figure and the estimate is learned per `base_url` and slug (the first report
sets it, later ones move it by 30%, clamped to 0.5–3.0) and every later estimate for that
endpoint is scaled by it. A request of under 256 estimated tokens, one carrying an image, or a
response with no usage figure teaches nothing. The `turn start` log line carries the ratio in
use as `token_ratio`.

Learned ratios survive a restart (TD-5013). The daemon keeps them in `token-calibration.json`
in its data directory (the platform directory in §1, or `--data-dir`), loads the file at start
and rewrites it whenever a ratio moves, and at least once a day for an endpoint in use, so a
ratio that has settled is not dropped as stale. A loaded ratio keeps moving by 30% per report,
as if the daemon had never stopped. An entry not updated for 30 days, a ratio outside 0.5–3.0,
a malformed entry, or a file that cannot be read is ignored, with one log line, and that
endpoint starts at 4 characters per token again. The file is a cache, not a setting: delete it
while TST Desk is stopped to make every endpoint relearn (a running daemon rewrites it from
memory on the next report), and do not edit it. A save that fails (a read-only folder, a full
disk) is logged once and the ratio stays in memory; the turn is never affected.

The workspace map's share of the brain window (15%, see the steering guide) converts to
characters at the brain endpoint's learned ratio too: at a ratio of 1.17 that is about 3.4
characters per token instead of 4. It is taken once, for the brain of the session's own preset,
when its loop starts, so the map does not resize mid-session. A brain tier whose model is
discovered on the first turn (no `slug` on a local server) sizes that session's map at 4
characters per token.

A single tool result is capped at the smaller of 50,000 characters and a quarter of
(`context_window` − `max_output_tokens` − tokens already in the prompt), converted to characters
at the learned ratio (4 characters per token before the endpoint has reported usage), and never
below 4,000 characters. On a 32,768-token tier one result cannot fill the window by itself. At
128,000 tokens or larger the cap stays 50,000 unless the learned ratio is above about 2. If the
in-flight turn's tool results still exceed the compaction budget, their middles are replaced
with a note to re-read with offset and limit before the next model call, largest first, until
the prompt is down to 70% of the budget (TD-5010). The gap lets the turn's next few results
fit without rewriting the ones already sent, which would throw away a local server's prompt
cache. The turn's results always keep at least 30% of the budget, though. When everything
else in the prompt (the system prompt, the tools, the history compaction keeps, and the turn's
results at 1,000 characters each) already fills more than 40% of it, the target rises, up to
the budget itself, rather than cutting every result down to 1,000 characters. A provider that still reports a context overflow is retried once at half the budget,
elided the same way. If it overflows again, the turn fails with a short message that names the
configured window. The raw provider error stays in the log. Each trim shows on the timeline as a
quiet **Trim** row that leads with its numbers, **N results · Xk tokens freed**, not as a
compaction: no message is dropped, and only the middles of this turn's results are shortened. A
pane 360px or wider adds "Trimmed tool output" and the before and after token counts (TD-5150).

---

## 3. Swapping models

### 3.1 Verify the slug before you trust it

**The model landscape moves weekly.** Slugs are renamed, retired, and re-pointed; prices change
without notice. This document deliberately does not restate any of them, because a slug written
into prose is stale by the next release and there would then be two places to fix.

The shipped `tstd/config.yaml` is the current source for what we ship and what it costs. Before
putting a slug in your config, check it against the provider's own model list — OpenRouter's
`/api/v1/models`, or your endpoint's `/v1/models` — and copy the price from the same page. A
slug that does not exist fails at the first turn that needs it, not at load.

**Settings fills the numbers in for you (TD-5185).** Saving a tier's slug in Settings, or
pressing **Refresh from servers** there, asks the server that tier already calls for its model list,
with the key the tier already sends, and finds the slug. The slug may differ only in its capitals
(TD-5197): a tier saved as `Acme-Large` takes the card of a listed `acme-large`, and the server's
own spelling is written back into `slug`. A prefix or a near name never matches. The same refresh
also runs by itself at start and every day (`model_refresh`, §2). From that model's card it writes:

| Card field | Config key | Rule |
|---|---|---|
| `pricing.prompt` | `input_price` | dollars per token, written per million |
| `pricing.completion` | `output_price` | dollars per token, written per million |
| `pricing.input_cache_read` | `cache_read_price` | left alone when the card has none, unless a `prompt_caching` rule knows it and the entry has no price of its own |
| `pricing.input_cache_write` | `cache_write_price` | the same |
| `context_length` | `context_window` | the model's ceiling: only when the server is not on this computer |
| served window: vLLM `max_model_len`, llama.cpp `meta.n_ctx`, a LiteLLM gateway's `/model/info` `max_input_tokens` | `context_window` | what the server was started with: taken wherever the server runs, and wins over `context_length` (TD-5189) |
| `top_provider.max_completion_tokens` | `max_output_tokens` | a ceiling: only ever lowers the stored value, never raises it |

"The server" is where turns really go: a key saved with its own host (TD-1718) wins over the
tier's `base_url`, so a tier whose `base_url` is `127.0.0.1` but whose key is OpenRouter's is
priced from OpenRouter. Each backup under `fallbacks` is refreshed from its own slug at its own
server. Nothing is written when the slug is not listed, when the server lists no prices (Ollama
and local vLLM), or when the request fails: the stored value stays, and Settings says why under
the tier. Only the value on each line changes; comments stay. New chats use the new numbers;
open chats keep the ones they started with. Nothing is fetched on a chat turn.

**The context window is editable (TD-5189).** Each role in Settings has a **Context** field
holding its `context_window`. Type a number and leave the field (or press Enter) to save it;
new chats use it. A window must be more than twice the role's `max_output_tokens`, since that
much is kept back for the reply, and compaction starts at 60% of what is left. llama.cpp
reports its window per request slot (`-c` divided by `-np`), which is what a turn gets.

A LiteLLM gateway lists only ids on `/models`. When a list carries no windows, TST Desk also
asks the same server's `/model/info` once, with the same key, and reads each route's
`model_info.max_input_tokens`. Set that in the gateway's config for every route that fronts a
local engine, to the window the engine serves:

```text
model_list:
  - model_name: local-coder
    litellm_params: { model: hosted_vllm/coder, api_base: http://127.0.0.1:8002/v1 }
    model_info:
      max_input_tokens: 65536   # the engine's -c / -np
```

`max_output_tokens` goes out as every request's `max_tokens` and is held back from the
compaction budget, and OpenRouter refuses a request whose `max_tokens` your balance cannot
cover. A card's output limit is the model's ceiling (often hundreds of thousands of tokens), so
it is only used to bring a stored value down to what the model allows.

### 3.2 Swap one tier

Replace the tier's block — these keys sit under `brain:`, `worker:`, or `validator:` inside a
preset. Everything in the block moves together: a new model almost always means new prices and
a new context window, and leaving the old prices behind is how a cost meter starts lying.

<!-- verify: tier -->
```yaml
slug: your-provider/your-model     # verified at the provider, not copied from here
base_url: https://openrouter.ai/api/v1
input_price: 1.00                  # $ per million — your provider's real number
output_price: 3.00
cache_read_price: 0.10
context_window: 128000
max_output_tokens: 8192
```

The settings screen edits tier slugs for you and writes them back to this file, preserving its
comments. It does not edit prices; those are a hand edit.

### 3.3 Add your own preset

A preset is just a name you pick. This is a complete, valid `config.yaml` that declares one
preset of your own and nothing else:

<!-- verify: model -->
```yaml
presets:
  my-mix:
    brain:
      slug: your-provider/planning-model
      base_url: https://openrouter.ai/api/v1
      input_price: 2.00
      output_price: 8.00
      cache_read_price: 0.20
      context_window: 400000
      max_output_tokens: 8192
    worker:
      slug: your-provider/fast-model
      base_url: https://openrouter.ai/api/v1
      input_price: 0.10
      output_price: 0.20
      cache_read_price: 0.10
      context_window: 128000
      max_output_tokens: 16384
    validator:
      slug: your-provider/review-model
      base_url: https://openrouter.ai/api/v1
      input_price: 0.50
      output_price: 1.00
      cache_read_price: 0.50
      context_window: 128000
      max_output_tokens: 8192
active_preset: my-mix
```

In practice you add the `my-mix:` block alongside the shipped presets and change
`active_preset`. The first-run wizard is the only part of the UI that writes `active_preset`;
after onboarding, change it by hand here.

**When an edit takes effect.** The model config is read at daemon start and after every change
made in the app. A hand edit is read when Settings → Configuration is opened, or when you come
back to the window with that page open: it says "Loaded your changes to config.yaml.", and the
file's `active_preset` is the model new chats use. Otherwise quit and reopen the app to pick it
up. Sessions already open keep the tiers they started with — only new sessions route on the
change.

**When the file does not load.** The daemon keeps running on the last configuration that did,
leaves your file as it is, and says what is wrong with it in Settings, which offers to put the
last working copy (`config.yaml.last-good`) back. Your broken file is kept beside it as
`config.yaml.damaged-<stamp>`. A `config.yaml` that was deleted while the app runs is treated
the same way. When it is missing as the app starts, the last working copy is put back, and the
app says so. To begin with the shipped settings, quit and delete both files.

### 3.4 Local models, and when `slug` may be omitted

`slug` is optional on a loopback `base_url` (`127.0.0.0/8`, `::1`, or `localhost`) and only
there. The endpoint is a safe convention — Ollama, vLLM, LM Studio and llama.cpp all serve an
OpenAI-compatible API — but the model tag belongs to your machine, so no default would be right
for everyone.

<!-- verify: tier -->
```yaml
# slug omitted: resolved from the endpoint's /v1/models on the first turn that needs it
base_url: http://127.0.0.1:11434/v1
input_price: 0.0
output_price: 0.0
cache_read_price: 0.0
context_window: 32768
max_output_tokens: 4096
```

What that buys you, and what it costs you:

- Resolution happens on the **first turn that needs the tier** — not at startup. A model server
  that is not running yet fails that turn, the same way a missing key does. Start it and send
  the next message.
- **Exactly one served model** resolves. Zero or several is refused by name, listing every id it
  saw, because `/v1/models` lists embedding models beside chat models and guessing would bind
  the agent to one that cannot answer.
- Nothing is written back. Swap the model on the server and the next run picks it up.
- A `slug` you write always wins and suppresses the request entirely. That is the fix for a
  server hosting more than one model.
- No API key is read or sent for an unbound loopback endpoint. Bind a named key
  (`credential`) when the local server requires one. A preset whose tiers are all
  unbound loopback needs no key at all; one off-box tier and the workspace needs
  one again.

An **off-box** endpoint with no slug is a load error, because discovery would never run to fill
it in:

<!-- verify: tier-invalid -->
```yaml
base_url: https://openrouter.ai/api/v1
input_price: 1.00
output_price: 3.00
cache_read_price: 0.10
context_window: 128000
max_output_tokens: 8192
```

```
Invalid model configuration in .../config.yaml: presets.<preset>.<tier>: Value error,
slug is required for the off-box endpoint at openrouter.ai;
only a loopback endpoint discovers its model from /v1/models
```

### 3.5 Attaching vLLM or llama.cpp

The shipped `vllm` preset points every tier at `http://127.0.0.1:8000/v1` — vLLM's
OpenAI-compatible server default. The GPU server serves the same `/v1` shape, so attaching the GPU server is this
preset, not a different code path. Set it in the user `config.yaml` and restart the daemon
(or pick `vllm` from the first-run wizard / settings):

<!-- verify: model -->
```yaml
presets:
  vllm:
    brain:
      base_url: http://127.0.0.1:8000/v1
      input_price: 0.0
      output_price: 0.0
      cache_read_price: 0.0
      context_window: 32768
      max_output_tokens: 4096
    worker:
      base_url: http://127.0.0.1:8000/v1
      input_price: 0.0
      output_price: 0.0
      cache_read_price: 0.0
      context_window: 32768
      max_output_tokens: 4096
    validator:
      base_url: http://127.0.0.1:8000/v1
      input_price: 0.0
      output_price: 0.0
      cache_read_price: 0.0
      context_window: 32768
      max_output_tokens: 4096
active_preset: vllm
```

In a copy that already has the shipped presets, the only edit is `active_preset: vllm`. Start
the server so `GET http://127.0.0.1:8000/v1/models` answers (vLLM's default `vllm serve …`
listens on 8000; the GPU server's documented command does the same if it uses that port). If the process
listens elsewhere, change `base_url` in this file — never in Python.

`slug` is omitted on purpose, same as `local` (§3.4). What "unresolved" means on this
endpoint:

- **Down.** Nothing is listening at `127.0.0.1:8000`. The turn waits for it (`provider_retry`,
  "When the model server stays away"); with `max_retries: 0` it fails as `model_unresolved`.
  Diagnostics' `provider` row names `http://127.0.0.1:8000/v1`, not a model tag. Start the
  server, and the turn goes on by itself.
- **Zero models.** The server answered `/v1/models` with an empty list. Load a model, then
  resend.
- **Several models.** Discovery will not guess — `/v1/models` lists embedding models beside
  chat models. Set `slug:` on the tier to the one you want.

The doctor's `provider` row always names the endpoint (`reachable at …` or the discovery
failure's `fix`). It does not print the developer's model list.

**Timeouts for a slow local model (TD-5106).** The tier defaults suit a hosted API. A local
model on the GPU server can spend minutes reading a long prompt before its first token, and a server
that hangs mid-load may keep the socket open with keep-alive pings. Give each local tier room
to read and a ceiling on the whole reply:

<!-- verify: tier -->
```yaml
# slug omitted: resolved from the endpoint's /v1/models
base_url: http://127.0.0.1:8000/v1
input_price: 0.0
output_price: 0.0
cache_read_price: 0.0
context_window: 65536
max_output_tokens: 4096
connect_timeout: 10        # loopback: a refusal is instant, a hang is not
read_timeout: 600          # first token after a long prefill
stream_idle_timeout: 600   # silence mid-reply that still counts as alive
total_timeout: 3600        # no single reply runs past an hour
```

A stall before any output is retried under `provider_retry`, so with the default three retries
a dead server costs up to four waits of `read_timeout` (or `stream_idle_timeout` when the
server pings). Lower `provider_retry.max_retries` with long timeouts. A stall partway through
a reply is withdrawn and asked once more (TD-5159). That repeat is a fresh request, so a
stall before its first chunk is retried too: from the mid-reply stall on, one model call can
wait up to `max_retries` + 2 times (5 with the default three retries), on top of any stalls
before the first attempt's first chunk (TD-5160). The after-write review
and memory distillation never resend a stall (TD-5146), so they wait once. A scheduled job
whose turn ends as `stream_stalled` failed for a transient reason, like a timeout, so a job
with `retries` tries again after its `retry_delay` (TD-5154). The turn then waits for the server
and sends one request at a time ("When the model server stays away" in §2, `provider_retry`).

A llama.cpp server sends nothing while it reads the prompt, so on slow hardware a long cold
prompt can pass `stream_idle_timeout` (one GPU reads about 70 tokens a second; a 40k-token
session is ten minutes) and every retry reads it again from the start. Ask it for progress
reports and each batch it reads counts as a sign of life; the reports never reach the window
(TD-5183):

<!-- verify: tier -->
```yaml
base_url: http://127.0.0.1:8000/v1
input_price: 0.0
output_price: 0.0
cache_read_price: 0.0
context_window: 65536
max_output_tokens: 4096
extra_body:
  return_progress: true   # llama.cpp: a progress event per batch while it reads
```

Only a llama.cpp server knows this field; leave it out for any other provider. A gateway in
between has to pass the events through: check by watching a long prompt, or the daemon log for
`stream_stalled` before the first chunk.

To ground computer-use clicks on the same loopback server, set
`computer_use.grounding.base_url` to that `/v1` URL (or a dedicated
sidecar). Empty keeps the intended (x, y). A vision model that is
down or unnamed falls back the same way — it does not fail the click.

### 3.6 Provider-specific request fields (`extra_body`)

Some servers take settings the OpenAI shape has no field for. `extra_body` on a tier is added
to the JSON body of every chat request that tier makes (TD-5008). On the GPU server, a llama.cpp
reasoning model behind LiteLLM, this keeps the thinking short so the answer fits inside
`max_output_tokens`:

<!-- verify: tier -->
```yaml
base_url: http://127.0.0.1:8000/v1
input_price: 0.0
output_price: 0.0
cache_read_price: 0.0
context_window: 32768
max_output_tokens: 4096
extra_body:
  chat_template_kwargs:
    reasoning_effort: low
```

It reaches the turn and a delegated worker. On the worker tier it also
reaches the tool-call classifier, DoD polls and judgment calls that run on the worker, which
keep their own `max_tokens` of 8 and `temperature` of 0. The after-write review (validator
tier), the drift check of an unattended run (validator tier) and memory distillation (worker
tier) send it too. The values go to the server as written, so check the server's own documentation for the field names, and never put a key or a
token here. The settings screen keeps the block when it writes a slug, a credential or the
active preset.

`extra_body` only fills in fields a request left unset: where TST Desk sets a field itself, its
value wins. A `temperature` here applies to the turn, which sets none, but not to the
classifier, which asks for 0. The fields TST Desk owns on every request are a load error, so
a setting never applies to some requests and silently not to others:

<!-- verify: tier-invalid -->
```yaml
base_url: http://127.0.0.1:8000/v1
input_price: 0.0
output_price: 0.0
cache_read_price: 0.0
context_window: 32768
max_output_tokens: 4096
extra_body:
  max_tokens: 16384
```

```
Invalid model configuration in .../config.yaml: presets.<preset>.<tier>.extra_body: Value error,
extra_body cannot set max_tokens: TST Desk sends it itself. Use slug for the model and
max_output_tokens for the output cap
```

The reserved fields are `model`, `messages`, `tools`, `tool_choice`, `stream`,
`stream_options`, `max_tokens` and `max_completion_tokens` (the newer OpenAI name for the
output cap). Values must be plain JSON: strings, numbers, booleans, null, lists and maps. YAML
reads an unquoted `2026-10-09` as a date, so quote dates and times, or the config fails to
load with `extra_body must be plain JSON`.

**A setting the server refuses.** Some models do not take every setting of a request: one wants
`max_completion_tokens` in place of `max_tokens`, another takes no `temperature` or no
`reasoning_effort`. When a server answers HTTP 400 or 422 and names such a setting, TST Desk sends
the request again at once without it, or under the name the server asks for (TD-5516). That goes
for the fields TST Desk sends itself and for the ones in `extra_body`, on every call to the model.
When only the value was refused, another value is still sent. What it found is kept for that model
on that server, also over a restart, in `refused-settings.json` in the data folder (TD-5579). After 30
days it is left out, so a server that takes the setting by now is asked again, at the price of one
refused request. Delete the file while TST Desk is stopped to ask at once. A field left out this way
is named in the reply to **Test**, in Doctor's `provider` row and in the log (`model server refused a setting`). A refusal that names no setting is not sent again.

**A model that needs the Responses API.** OpenAI's current models take tools only on
`/v1/responses` and refuse them on Chat Completions with a message that says so. TST Desk then
sends the request there and uses that API for every later call to that model on that server
(TD-5517), kept the same way. `api: responses` in the model's entry goes there from the
first call. Requests carry `store: false`, so the provider is asked not to keep the conversation;
the model's sealed reasoning goes back to it between tool steps and is never shown. `extra_body`
applies there too, in that API's own words: `reasoning_effort` becomes `reasoning.effort`, and
`reasoning: {summary: auto}` asks for a readable summary of the thinking. A server that repeats
the advice but has no `/responses` gets the request on Chat Completions without the setting it
refused.

**Claude models with a key from Anthropic.** Anthropic's Chat Completions endpoint has no prompt
caching, so a `prompt_caching` rule (§2) sends these models to `/v1/messages`, their Messages API
(TD-5526). `api: chat` in the entry, or `prompt_cache: false`, keeps them on Chat Completions.
`extra_body` applies here too, in that API's own words: `reasoning_effort` becomes
`output_config.effort`, and `thinking: {type: adaptive, display: summarized}` asks for a readable
summary of the thinking. The sealed thinking goes back to the model between tool steps. It is only
valid after the exact instructions, tools and messages it was written for, so once any of those has
changed, by a summary for example, it is left out.

**Verdict calls (`verdict_extra_body`).** The tool-call classifier, DoD polls and judgment calls
that run on the worker ask for a one-word answer in 8 tokens (TD-5012). On a reasoning model
the 8 tokens end inside the thinking, so the reply is empty: the classifier falls back to
Class B and a prose DoD item never goes green. `verdict_extra_body` is merged over `extra_body`
on those calls only, so the thinking can be off there and stay on for the turn and a delegated
worker. On the GPU server, a llama.cpp Qwen model behind LiteLLM:

<!-- verify: tier -->
```yaml
base_url: http://127.0.0.1:8000/v1
input_price: 0.0
output_price: 0.0
cache_read_price: 0.0
context_window: 32768
max_output_tokens: 4096
extra_body:
  chat_template_kwargs:
    reasoning_effort: low
verdict_extra_body:
  chat_template_kwargs:
    enable_thinking: false
```

A verdict call then sends `chat_template_kwargs: {reasoning_effort: low, enable_thinking:
false}`; everything else sends `{reasoning_effort: low}`. Nested maps merge key by key, and
`verdict_extra_body` wins where both set the same key. With `reasoning_effort: low` alone,
the GPU server's verdicts came back empty with `finish_reason: length`; with `enable_thinking: false`
the classifier answered in 2 tokens. Check your own server's documentation for its switch.
The same reserved keys and the plain-JSON rule apply. When a verdict comes back empty at its
cap, the daemon logs one warning per endpoint and model that names `verdict_extra_body`. If
`verdict_extra_body` is already set, the warning says to check how the switch is spelled.

A verdict call and the drift check of an unattended run start with a short system message
(TD-5514), so a gateway that runs a request without one through an assistant of its own passes
them to the model.


### 3.7 Backup endpoints (`fallbacks`)

A tier can list backups to use when its own endpoint is down (TD-5120) or its account is out of
credit. Without them, a llama.cpp restart or a GPU swap stops the work: every retry goes back to the
server that just refused it, and then the turn waits until that server answers again. With them, the
same request goes to the next backup once the tier's own retries are spent, or at once when the
account is empty, and the turn carries on there.

On the GPU server, the brain runs on a local llama.cpp server. A second local server is the first backup,
and a hosted model is the last resort:

<!-- verify: tier -->
```yaml
slug: local-coder
base_url: http://127.0.0.1:8080/v1
input_price: 0.0
output_price: 0.0
cache_read_price: 0.0
context_window: 65536
max_output_tokens: 8192
read_timeout: 600
stream_idle_timeout: 600
fallbacks:
  - slug: local-coder-small
    base_url: http://127.0.0.1:8081/v1
    input_price: 0.0
    output_price: 0.0
    cache_read_price: 0.0
    context_window: 32768
    max_output_tokens: 4096
  - slug: your-vendor/your-backup-model
    base_url: https://openrouter.ai/api/v1
    credential: openrouter
    input_price: 0.5
    output_price: 2.0
    cache_read_price: 0.05
    context_window: 131072
    max_output_tokens: 8192
```

**Each backup is a whole tier.** It has the same keys as a tier (§2, "A tier"), minus
`fallbacks`, and nothing is copied from the tier it stands in for. A backup that does not state
its prices fails to load rather than being priced at the free local model it replaces, so the
cost meter and the spend cap stay right. Its `context_window` and `max_output_tokens` size
compaction while it answers, its timeouts and `extra_body` apply to its requests, and `vision`
says whether it takes images. Left out, that follows the backup's own model, as for a tier
(§2 `vision_models`); give it `vision: true` if its model takes images but neither its server
nor its name says so, and you want an image turn to survive the switch. Two more rules, both
load errors:

- A backup must name its model (`slug`), even on loopback. A backup is only asked when a server
  is failing, so it is never asked which model it serves (§3.4).
- A backup has no backups of its own. List them all on the tier, in the order to try them.

A backup bound to a `credential` needs that key in the keychain like any tier. If it is missing
when the turn reaches the backup, the turn fails with `missing_api_key`. Settings will not
delete a key a backup names; remove the backup from this file first. A backup may be the same
model on the same host with another key, such as a second account for when the first is rate
limited: each endpoint, key and set of timeouts gets its own connection.

A tier that discovers its model (no `slug` on a local server, §3.4) asks its own server on the
first turn after the daemon starts. If that server is down then, the turn waits for it before
any backup is asked (with `max_retries: 0` it fails as `model_unresolved`). Once discovered, the model is kept for the life
of the daemon, so a later restart of that server moves to the backups. Give the tier a `slug`
if its server may be down when the daemon starts.

**What moves a turn to a backup.** The tier's own endpoint gets the whole `provider_retry`
budget first, except for an empty account. Then:

- Before any output, every failure `provider_retry` retries: a refused connection or one that
  drops before the reply begins (a server restarting while it reads the prompt), a 429, a 500,
  502, 503 or 504 (in the HTTP status or in-band, TD-5152), a timeout, a stream that closed
  without a word, and a stall (`stream_idle_timeout`, TD-5106).
- Partway through a reply, the same failures of the endpoint: a dropped connection or a 429 or
  5xx reported in-band (both end the call as `stream_interrupted`), and a stall
  (`stream_stalled`) once the one withdraw-and-ask-again of TD-5159 has stalled too. A reply
  already shown is never resent to the endpoint that cut it off (TD-5152), so the backup is
  asked straight away. The partial text is withdrawn first (`assistant_retract`), so the window
  shows only the backup's reply.
- An account with nothing left to pay with: a 402 (`insufficient_credits`), a 429 that says the
  quota or balance is spent (`quota_exhausted`), and a 400 or 403 whose error code, type or
  message says that the balance, credit or quota is spent. A 400 or 403 about anything else is
  not one, also when it quotes such a sentence from the chat. A 429 that only advises on credit
  ("accounts with no credits get 5 a minute") is a rate limit, and so is one about a quota by the
  minute or second, or one that is back within minutes ("your quota resets in 12 seconds"): it is
  waited out. The backup is asked at once, with no retry on the empty account; only a request
  that started at a raised reply limit is first asked once more at the usual one. A balance that
  runs out partway through a reply counts too, and the partial text is withdrawn first. Only a backup
  on another account helps here: one that is paid from the same balance is refused as well, and
  the next one is asked. When every account is empty, or there is no backup, the turn ends with
  the card for it.

Nothing else moves. A rejected key (401), a bad request, an unknown model (404), a template
error or a context overflow would fail the same way anywhere, or needs you, so the turn fails as
before, before or partway through a reply. So does one that runs past `total_timeout`
(`timeout`): Retry on the message resends it (TD-5152). A reply whose stream just ends partway,
with no finish and no error (`stream_interrupted`), moves to no backup either: the turn waits
and asks the same model again (`provider_retry`, "When the model server stays away"). A reply that spends the whole output
cap thinking is not an endpoint failure either: it is asked again on the same endpoint with a
larger cap (TD-5233, "A tier" above). That larger request moves to a backup only by the rules
above.

Each backup gets its own `provider_retry` budget before the next one is asked. When the last
backup fails too, the turn waits (`provider_retry`, "When the model server stays away"), for the
model whose server is down when another's account is empty. Each
later try starts at the tier's own model and sends one request to each in turn.

**How long it stays.** Once a tier has moved, every later model call in the same turn goes
straight to that backup, so a dead endpoint costs its retries once per turn rather than once per
tool call, and an empty account costs one refused request. Your next message starts on the tier's own model again: a backup stands in, it never
becomes the new default, and it may cost money the tier's own model does not.

**What you see.** The timeline gets a **Backup** row naming the tier, both models and hosts, and
the error that caused the move; for an empty account it says that the account is out of credit,
and the same sentence stands in the chat where the backup goes on. The context gauge measures
against the backup's window, adds
`· backup` to its figure, and names the backup in its Tier row. The composer's tier menu shows
the backup's model with `backup 1` (its place in the list). `tst run --output text` writes one
line about it to stderr. All of these return to the tier's own model with the next turn.

**What follows the model.** The prompt is fitted to the backup's window before the backup is
asked, so a smaller backup compacts first, and the gauge is measured with the backup's own token
ratio. Token calibration (TD-5007) is kept per endpoint and slug, so what a backup reports
teaches the backup's ratio, never the tier's. Cost is recorded at the backup's prices under its
slug. The workspace map keeps the size it was given for the brain's own window when the session
started.

**What does not move.** Only the turn's own model call moves. The tool-call classifier, DoD
polls and judgment calls, a delegated worker (`delegate`), the after-write review, memory
distillation and the page extract pass stay on their tier's own model and fail as before when it
is down or its account is empty, so a safety verdict never comes from a model you did not pick for it.

---

## 4. `.tst/config.yaml` — the workspace wall

Lives at `<workspace>/.tst/config.yaml`. A freshly opened workspace gets a fully commented
template whose values are the defaults, so a scaffolded file changes nothing until you edit it.

**An absent file means the defaults, not an error.** So does an empty or comment-only one. The
file is read when a workspace opens and again when a paused session resumes, which is what lets
you raise a cap and continue without restarting.

Nine top-level sections live here, each read by a different part of the daemon: `boundary`,
`caps`, `attachments`, `policy`, `approved_external_imports`, `memory`, `stop_check`, `worktree`,
and `hooks`.

**A file that loosens anything waits for your trust (TD-5113).** This file usually arrives with
a clone, so one that loosens the packaged defaults (an `auto` rule, a network host, a raised
cap, an external import) is shown to you first and does not apply until you trust it. See §4.8.

### 4.1 `boundary` — where the agent may act

| Key | Type | Default | Effect |
|---|---|---|---|
| `writable_paths` | list of glob strings | `["**"]` | Workspace-relative globs the agent may **write** to. A write outside them is refused as `outside_writable_paths` and classified Class C. |
| `allowed_commands` | list of strings | `[]` | Allowlist for the shell tool, matched on the basename of the resolved binary. **Empty or omitted means any command** — the list narrows a path the classifier and approval gate already guard (TD-606). |
| `network` | `deny` or a list of hosts | `deny` | Hosts the agent may reach, matched as bare lowercase hostnames. Enforced against the web tools: `web_fetch` classifies its URL's host, `web_search` the configured `search.base_url` (TD-4808). Any other string is a load error. Does not gate shell egress in a chat — see §4.6. In an unattended run, `deny` covers its commands (the container has no network), the web tools, the GitHub tools and the agent's browser: a GitHub or browser call is refused, and the run goes on without it (TD-5579). Controlling the desktop is no network and is not covered. |

**Glob semantics for `writable_paths`.** Patterns are relative to the workspace root, and the
target is resolved (symlinks followed) before matching:

- A pattern with **no** `/` matches a **basename at any depth**: `*.py` matches
  `src/deep/thing.py`.
- A pattern with a `/` is matched segment by segment, and `**` spans **zero or more** segments.
  So `src/**` matches `src/main.rs`, `src/a/b/c.rs`, and `src` itself.
- `**` alone matches everything, which is the default.

**What `writable_paths` does not cover.** It governs writes by the filesystem tools only.
Reads are walled at the workspace edge instead — anything inside the workspace is readable
regardless of this list. And the shell tool declares no path arguments, so it is confined by its
working directory and `allowed_commands`, not by these globs. A command that writes outside
them is not stopped here.

Steering files (`AGENTS.md`, `CLAUDE.md`, `.tst/rules/**`) and the approval policy itself
(`.tst/config.yaml`) are refused for writing no matter what you put in this list. That is
enforced in the tool, not by configuration.

**Proposed steering edits (TD-5140).** The agent can still propose a change to a steering
file with `propose_steering_edit`: `AGENTS.md`, `CLAUDE.md`, a `.tst/rules/*.md` rule, a
`SKILL.md`, or a slash-command file (`.tst/commands/*.md`, `.claude/commands/*.md`) inside the
workspace. The tool writes nothing and is Class A (static rule `steering-proposal`), so it
never shows an approval card of its own; a `never` policy rule for it still refuses it. The
window shows the diff on a card with Accept, Edit and Reject. Only Accept, or Edit then Save,
writes the file, and the daemon writes it, never the filesystem tool. If the file changed
after the proposal, Accept is refused ("the file changed since this was proposed") and a
fresh diff replaces the card. The signed charter (`.tst/autonomy/CHARTER.md`) and
`.tst/config.yaml` can't be proposed, and neither can a path that runs code later (below).
Accept and Save are only taken from this computer's own window (`loopback_only` from a phone
or another computer); Reject works from a phone. Every accepted, edited or rejected proposal
goes in the session log as `steering_decision` with its diff. The card shows exactly what
Accept writes. The session log blanks secret-shaped strings (a long run of letters, digits,
`-` or `_` after `sk-`, `ghp_` and the like; an `sk-` straight after a lowercase letter
followed only by words, as in `task-tool-availability`, is left alone), so a proposal whose file name, current
file or new text holds one is refused
(`steering_secret_shaped`), and so is a Save of one; change that file by hand. Open proposals live in the daemon's memory, so a restart closes them: the daemon logs
each one as `steering_decision` `expired` when it restores the session, its card does not
come back, and the agent has to propose it again. A card the daemon no longer holds says
that nothing was written and offers only Dismiss.

**Text that steers later chats is named (TD-5579).** Project skills (`.tst/skills/`, `.claude/skills/`),
slash commands (`.tst/commands/`, `.claude/commands/`), named workers (`.tst/agents/`) and memory
(`.tst/memory/`) stay writable, and every later chat in the project reads them. When the agent has written
one, with a file tool or a command, the chat has a line that names it: "This text will steer later chats in this
project". A click opens the file. Nothing is asked or stopped. What a delegated worker writes in a worktree of
its own, and what the Grok CLI writes, isn't named.

**Paths that run code later ask first (TD-5108).** Some files run nothing when written, but
git, a login shell, direnv or an editor runs what they say the next time it starts. A write to
one of them is Class C, so it asks even though it is inside the workspace and inside this
list:

- any path with a `.git`, `.vscode`, `.idea` or `.husky` folder in it, at any depth — a nested
  `sub/.git/` with `HEAD` and `config` makes `sub` a repo, and a `.git` file is a pointer to one;
- `.envrc`, `.gitconfig`, and shell startup files (`.profile`, `.bashrc`, `.bash_profile`,
  `.bash_login`, `.bash_logout`, `.bash_aliases`, `.zshrc`, `.zshenv`, `.zprofile`, `.zlogin`,
  `.zlogout`), by name at any depth;
- git's global folder, `~/.config/git/` or `$XDG_CONFIG_HOME/git/` (TD-5157): its `config` is
  read like `~/.gitconfig` and can include other files, `attributes` can route any file through
  a filter, and `ignore` sits beside them. Any path with `.config/git` in it counts, and so does
  one written as `$XDG_CONFIG_HOME/git/…`, `${XDG_CONFIG_HOME:-…}/git/…` or
  `%XDG_CONFIG_HOME%\git\…`. So does anything that is in `~/.config/git/` or in the folder
  `XDG_CONFIG_HOME` names when it is set, judged by where it is, so a workspace that is
  `~/.config` itself (where the path reads `git/config`) is covered too. `~/.config/git/` counts
  even when `XDG_CONFIG_HOME` points elsewhere;
- git hook-manager configs: `.pre-commit-config.yaml`, and lefthook's `lefthook.yml` and
  `lefthook-local.yml` in any of `.yml`, `.yaml`, `.toml`, `.json`, dotted or not. Your own
  `git commit` runs what they name.

Names match ignoring case. This covers `fs_write` and `fs_edit`, and shell redirects and `tee`
into these paths (`echo … > .git/hooks/pre-commit`, `… >> ~/.bashrc`,
`… >> ~/.config/git/config`); for a redirect, both the path as written and the file it links to
count. On Windows, where a command runs through `cmd /c`, the line is
also read the way cmd reads it (TD-5157): `\` separates folders, `^` escapes the next character,
and `>`, `>>`, `1>` and `>&` redirect with or without a space, so `echo x > .git\hooks\pre-commit`
and `type nul > "%USERPROFILE%\.gitconfig"` ask too. The common ways to write a file are
read as well (TD-5579): `cp`, `mv`, `install`, `ln`, `sed -i`, `perl -i`, a small `python -c`,
also after a `cd`, on a second line, in `$( )` and in `bash -c '…'`. A form that is not read (cmd's
`copy`, `git checkout … -- FILE`, a script) asks through the shell floor below. Unlike a steering
file, you can approve the write. An `auto` policy rule cannot pre-approve it (§4.4), and
"Always allow" is not offered. Reads are unaffected. Skip-all runs these writes without asking,
like every other Class C ask (§4.4); an autonomous run is refused them and goes on.

Every git command the daemon runs itself (checkpoints, memory commits, the charter sign, the
workspace manifest, `fs_grep`, the autonomy gate and summary, revert, Restore files to here,
the GitHub connector) is
started with `-c core.fsmonitor=false -c core.hooksPath=/dev/null -c
safe.bareRepository=explicit` (`nul` on Windows). Command-line settings beat every config file,
so with or without skip-all the daemon never runs a repo's fsmonitor command or any hook: not
`.git/hooks`, not a `core.hooksPath` folder, not a workspace script a hook calls. Your own `git
commit` still runs your hooks; the daemon's memory and charter commits and the connector's push
skip them, including a secret scanner. The validator's diff runs no external diff or textconv.

The daemon's git runs no filter driver either (TD-5157). A driver's command lives in git config,
but an in-tree `.gitattributes`, an ordinary write, can point any file at a driver you
configured, such as `nbstripout` (which imports from the repo root) or git-lfs (which reads
`.lfsconfig`). So checkpoints, memory commits and the charter sign stage the bytes on disk
(`git hash-object --no-filters` into an index), never `git add` or `git commit`, and the drift
revert writes blob bytes itself instead of `git checkout-index`. Git's own end-of-line rules are
redone around that, so line endings come out as before. The calls that must read the
working tree or write your index (`git status` for the dirty-tree notice, the validator's
`git diff`, and updating your index after a memory or charter commit) set every configured
driver's `clean`, `smudge` and `process` to nothing for that call. Those switches cover the
drivers the workspace repo's config names, not ones only a submodule's own config names, so
`git status` and the validator's `git diff` do not look inside submodules: a submodule shows
only when its commit moved, as a `Subproject commit` line, never as an inline diff (which
would run the submodule's own external diff). What changes:

- **Line endings: unchanged.** The daemon applies git's own rules (`text`, `eol` and `crlf`
  attributes, `core.autocrlf`, `core.eol`, and git's "safer autocrlf" checks): a CRLF file is
  stored as LF in a checkpoint where `git add` would store it so, and a revert writes CRLF back
  where a checkout would. A test holds both directions to git's own output. The `ident` and
  `working-tree-encoding` attributes are not applied.
- **git-lfs.** A checkpoint stores an LFS file's content, not a pointer, so the branch holds the
  whole file. A revert that takes a pointer from HEAD fills it from the local store
  (`.git/lfs/objects`) when the object is there and its size and SHA-256 match; nothing is
  fetched. Otherwise it writes the pointer text, logs the path (`lfs_pointers`), and
  `git lfs checkout` fills it in.
- **A revert where a file and a folder swapped places** removes what the drifted checkpoints
  added first, then writes the good version, so either direction comes back. Unlike
  `git checkout-index -f`, it never removes content no checkpoint holds: a folder still in the
  way after that (say it holds a file you made) or a file where a folder must go stops the
  revert with an error and leaves both, and the auto-branch is not moved.
- **Memory and charter commits** are built with `commit-tree` and land on HEAD with a
  `commit: …` reflog line, as before. They are signed when `commit.gpgSign` is set. A memory
  commit whose note did not change is skipped, and one during a merge, cherry-pick or revert is
  refused, as `git commit -- <path>` refuses it.

Still not pinned: `gpg.program` when `commit.gpgSign` is set (memory and charter commits), and
`core.askPass` (the connector). They run only when a config file names them, and
`.git/config`, `.gitconfig` and `~/.config/git/` are Class C to write, so planting one asks.
Under skip-all it does not ask, and the daemon would then run the planted command. The
connector's `clone` checks out like your own `git clone`, with your filters. The filter
switch-off lists the drivers git config names just before each call, so a driver added in the
moment between needs a write to one of those Class C files. This is recorded in DECISIONS.md
(TD-5108, TD-5157) as residual risk.

**`allowed_commands` matching.** The command is split into top-level segments on pipes,
semicolons, and the like; each segment's leading binary — after skipping `VAR=value` prefixes —
is resolved with `which` and matched on the basename, so `git` and `/usr/bin/git` both match
`git`. On Windows, `cmd.exe` internals (`echo`, `dir`, `type`, …) have no file for `which` to
find; they are matched by name because the shell tool always runs through `cmd /c`. Path-shaped
tokens are never treated as internals. Only the leading binary of each segment is checked, so
`sh`, `sudo`, and `env` match as themselves: list them deliberately, because listing `sh`
allows anything `sh -c` can run. Listed binaries can also re-exec others — `find -exec`,
`xargs`, `make`, and any interpreter all walk through a basename match. Backticks are refused
outright, and a binary that cannot be resolved is refused fail-closed. This is a policy rail,
not a wall.

**Shell commands ask unless you skip them.** Every shell call is at least Class B: the
static classifier cannot see inside a command string, so shell never auto-runs on the
classifier's say-so (TD-4805). The one exception is the fixed read-only list in
§2 `shell` (TD-5103): `git status`, `cat a.txt | head` and the like are Class A from the
rule table, never from a model's judgment. Settings → Policy **Dangerously skip permissions**
promotes every ask to auto, including shell and Class C (TD-806) — that is skip
everything; turning it on accepts that unparsed write forms and Class C steering
writes will run. "Always allow this in this workspace" still writes a rule for the
exact command, not a blanket `shell: **`. A `never` rule still refuses.

**Dangerous commands are Class C (APPROVE-02, TD-5579).** The card shows such a command as dangerous and
doesn't offer "Always allow". An autonomous run is refused it, goes on with the rest, and names it at the
end (TD-5593). It is one that deletes, overwrites or
moves something outside the workspace, deletes the workspace itself, runs as root (`sudo`), works on
a disk, force-pushes (`git push --force`, `-f`, `+main`), deletes files git doesn't know
(`git clean -f`), installs a system package (`apt install`, `brew install`), or shows or copies a stored
key (`cat ~/.ssh/id_ed25519`). It counts in every spelling TST Desk can read: `~` and `$HOME`, git's own
options in front (`git -C dir push -f`), braces, quotes, a `cd` before it, and the places named above.
`pip install`, `npm ci` and `rm -rf build` in the project are ordinary commands. So is writing a file of its own
under `/tmp` with `>`; deleting, moving or copying over one there (`rm -rf /tmp/x`) counts as
dangerous. In an unattended run's container, the container's own packages, home and `/tmp` are not outside.

**File contents change through `fs_edit` and `fs_write`, not the shell.** Only those two
tools name the files they touch, so only their changes get a diff in the Files and Work panes,
a checkpoint commit, and an end to the count of repeated calls (§4.2). A file the shell writes
(`sed -i`, a `>` redirect, a heredoc, `tee`, `dd of=`, or a `python -c` / `node -e` write, also
inside `bash -c`) gets none of the three. The base prompt every tier gets says so, and so do
the three tools' descriptions (TD-5009). Deleting, moving or renaming files, formatters, code
generators and package managers stay in the shell. When a shell command's text looks like it
writes a workspace file, its result carries a one-line note, just under the exit code, that
points the next change to `fs_edit` and `fs_write` and says the write it saw need not be
redone. The note is read from the command text after the command has run, so it can appear on
a command that failed. It never blocks, delays or changes the command, and it is not a rule you
can set. Writes to `/dev`, `nul` or `$null`, `$TMPDIR` (also `${TMPDIR:-/tmp}`), a name set from
`mktemp`, a captured `.log`, git's own `.git/` files, or any path outside the workspace
(`/tmp/...`, `~/...`, `../...`) get no note. Input redirects (`< file`, `<<<`) are reads. In an
autonomous session the container's `/workspace` counts as the workspace.

A file that `fs_edit` or `fs_write` changes keeps its permission bits (a script stays
runnable) and its line endings (TD-5496). A new file's permissions follow the umask. The model
writes plain `\n`: in a CRLF file its lines are matched and written as CRLF, and in a file with
mixed endings the lines a call doesn't touch keep theirs. A call that writes `\r\n` out itself
gets exactly that, which is how it changes the endings on purpose. When `fs_write` had to
convert, its result says which endings the file kept.

When `fs_edit` gets several edits in one call and some don't match, the ones that do are
written (TD-5497). The result starts with `WARNING: 2 of 5 edits were NOT applied (edits 2, 4)`
and gives each one's reason: the closest text in the file with its line number, the lines an
ambiguous target is on, or that only indentation, trailing space or a pasted line number is in
the way. The file did change, so the call counts as a success: it gets its diff and checkpoint,
and it ends the count of repeated calls (§4.2). When no edit matches, the call fails
and nothing is written.

**Restore files to here** (TD-5125, TD-5585). Every message you sent offers it, in the window and
on the phone. It puts the project's files back as they were at that message, whoever changed them:
the agent's file tools, its commands and background programs, an outside tool, or Grok. It works
with and without git, and leaves the conversation as it is. First it shows each file, by whose
change it is, and the diff it takes away:

- What changed while this chat worked goes back. Where you typed into a file that the agent changed
  too, your words stay and only the agent's part goes (needs git on this computer; two changes on
  the same line can't be told apart, so such a file is left to you).
- A file that the agent moved, renamed, packed or deleted after you wrote in it comes back at its old
  place with your words, not as it was at the message. When your words can't come back there, the
  file that holds them now stays, unticked. The same goes for what another chat wrote, and for a
  file that you made yourself.
- What another chat or something else changed, or what nobody can tell, is named and unticked. It
  stays unless you tick it.
- A repository's own state (branch, commits, what is staged) is a tick of its own, off.
- A file that can't come back is named with the reason.

A restore can be undone, from the dialog, from its line in the chat and from the activity, and so
can that undo. It is refused while a turn runs, and for an unattended run until the run is over.
Edit and resend has a "Restore files to here too" box: the same dialog, then the edited message is
sent once the files are back. The agent learns with your next message, once, which files you put
back, up to 20 by name; the chat doesn't show that. There is no setting.

What it doesn't know, and says so in the dialog:

- Folders that a tool makes again (`node_modules`, `.venv`, a folder marked with `CACHEDIR.TAG`).
- TST Desk's own files in `.tst` (memory and the project's config).
- What a command did after a look through the folder that took over 3 seconds: a very large
  folder, or a computer that was busy just then. That holds until your next message, which tries
  again. After two such turns in a row it holds until TST Desk starts again. The agent's own file
  edits come back there too. The chat says so once.
- What was changed in place in a file of 16 MB or more before its copy was done.
- Anything in other folders or online. For a chat in its own worktree, that includes the commits:
  they lie in the project's repository.

It is kept in `undo/` in TST Desk's data folder, readable by you alone: small files packed, large
ones cloned or linked where the disk can. Files such as `.env` are kept as well, so that they can
come back; the dialog, and a phone, show only their name. What is older than 30 days goes by
itself, and so does all of a project with its last chat. Settings → About shows the size and has
"Free up". When a disk is full, commands go on and the chat says that undo is off.

A command in the closed-off space (§4.13) can't reach `undo/`. With the space off, a command runs as
you do: a program that it starts can read the folder and delete what is in it, and a chat that works
freely doesn't ask before such a command. What was deleted there can't be undone any more.

For a message from before this existed, or whose copies are gone, the agent's own file edits still
come back from the session's checkpoint branch `tst/session/<id>`, in a git repository: before each
`fs_edit` or `fs_write`, the daemon commits the file as it is on disk to that branch when that
differs from the branch (`checkpoint(user): before …`), and the restore itself is a commit there
(`restore: …`). HEAD, your index and every other branch are never written by it. The dialog says
that only file edits are known then.

### 4.2 `caps` — when the agent stops and asks

The defaults of the first three hold for a run you leave alone (an autonomy run whose charter does not
name them). An ordinary chat has none of the three: only a number you set here, or in Settings →
Budget, pauses it.

| Key | Type | Default | Effect |
|---|---|---|---|
| `spend_usd` | float ≥ 0 | `25.0` | Session spend, in dollars, that pauses the run. Session spend is everything the chat has spent, read back from the audit log when its loop starts, so quitting and restarting does not reset it (JOURNEY1-14). That includes every audit.db set aside in the data folder (`audit.db.tampered-*`, `audit.db.damaged-*`, `audit.db.newer-*`) and the file left on disk when a run records in memory, so a set-aside does not reset it either (TD-5420). If any of them cannot be read, the chat pauses and says so rather than starting from $0, and Resume goes on without it. Settings → Budget writes this for the open workspace. Until it is set, an ordinary chat has no spend limit and the title bar does not show a budget. |
| `wall_clock_hours` | float ≥ 0 | `8.0` | Hours one turn may run before it pauses; an autonomy run counts its whole run (TD-5311). They are hours at work: the time that TST Desk was off does not count, nor does the time that an update held the work (TD-5587). Resume grants another stretch. |
| `max_iterations` | int ≥ 1 | `200` | Model calls one turn may make, delegated workers' included, before it pauses; an autonomy run counts its whole run (TD-5311). Resume grants another stretch. |
| `shell_memory_mb` | int ≥ 64 \| null | `null` | Memory, in MiB, that one shell command may use: all its processes together in a systemd scope or container, but each process on its own under the `ulimit` fallback (TD-5160). `null` is half of the machine's RAM. A command over it is killed; it does not pause the run. See below. |

The first three are checked **before every model call**, in that order, and all three trigger at
or past the value rather than strictly past it. `spend_usd: 0` is legal and pauses before the first
call.
A cap that is reached when the work is done, by a question the app would still ask the agent,
does not pause: the turn ends without the question.

Hitting one of those three **pauses**; it does not kill the session. The session moves to `paused` with the
violation as its reason, the UI raises a card, and the run waits — indefinitely, on an event, not
a poll. Resuming re-reads this file and re-checks the caps, so resuming without raising the cap
pauses again immediately. That is the loop: raise the number here, then resume.

**`shell_memory_mb` caps each shell command's memory (TD-5116).** A runaway build used to be
able to take the machine's memory, and the kernel's out-of-memory killer could take the daemon
with it. Every command the shell tool runs now gets its own cap, applied the strongest way the
machine allows:

- **Linux with systemd user scopes.** The command runs in its own transient scope
  (`systemd-run --user --scope`, unit `tstd-shell-<id>.scope`) with `MemoryMax` at the cap,
  `MemorySwapMax=0` so it is killed at the cap rather than pushed into swap, and (systemd 253
  and later) `OOMPolicy=stop`. The kernel kills inside that scope only, never the daemon.
  Afterwards the daemon reads the unit's result, or the scope's `memory.events` when systemd has
  not caught up yet, and clears the failed unit. systemd 246–252 (Ubuntu 22.04, Debian 12,
  RHEL 9) refuses `OOMPolicy` on a scope and records no out-of-memory result for one, so there
  the scope runs without it and a SIGKILL exit (137) is reported as the likely cause. The
  scope's description is the fixed text `tstd shell command`, never the command: systemd logs a
  scope's description to the journal when it starts, and a command can carry a secret.
- **Other Linux.** The shell sets `ulimit -v` (`RLIMIT_AS`) to the cap and then runs the
  command, so the command and everything it starts inherit the limit and cannot raise it. This
  counts address space, not resident memory: an allocation past it fails and the command dies of
  its own out-of-memory error. It is also per process, not per command: each process the command
  starts gets the whole cap, so `make -j16` or a test runner with workers can use many times it
  (TD-5160). Runtimes that reserve large address ranges up front fail well below the cap here:
  sanitizers, JVMs, and anything that runs WebAssembly, which includes Node's built-in `fetch`
  (it fails with "Cannot allocate Wasm memory" under an 8 GiB `ulimit -v`, so on a machine with
  up to about 20 GB of RAM the default cap breaks plain `node` scripts that call `fetch`). Raise
  the cap if they do. A lower limit the daemon already runs under is kept.
- **Autonomous sessions.** Podman runs get `--memory=<cap>m` and `--memory-swap=<cap>m`, so the
  container cannot swap on top of the cap, as the scope's `MemorySwapMax=0` (TD-5160). Rootless
  Podman applies limits only on cgroup v2 with the systemd cgroup manager; elsewhere it ignores
  or refuses them, so the start button refuses an autonomous run there, naming the fix, rather
  than run it uncapped or fail at its first command. A charter's caps replace this
  file's for the run, except that a charter which leaves `shell_memory_mb` unset keeps this
  file's value (half of RAM when neither sets it). The Charter column has a **Shell memory (MB)**
  field for it (blank leaves it unset), and the sign card shows it or, when unset, where the
  run's cap comes from.
- **macOS and Windows hosts.** Not capped: macOS does not enforce `RLIMIT_AS`, and neither has
  systemd scopes. Autonomous runs there are still capped by Podman.

Which Linux method works is probed once, on the first shell command after the daemon starts: a
scope with the same settings must start, receive the command text unchanged (systemd 254+ is
told not to expand `$$` and `${x}` in it), and show the cap in its `memory.max`. It tries the
settings for systemd 254+, then 253, then 246–252, and uses the first that passes. A probe that
found no usable scope (one that timed out at startup, say) runs again after five minutes. A
working answer holds until a command's scope fails to start (the user bus went away): that
command did not run, its result says so (`memory cap: systemd-run reported that it could not
start this command's memory-capped scope …`, when systemd-run's lone error line is all of stderr
and the exit is 1), and the next command probes again, falling back to `ulimit` if systemd is
still unusable (TD-5160). Restart the daemon after changing
systemd or cgroup setup to pick it up at once.

When the cap stops a command, its result says so plainly, on a line under the exit code:
`memory cap: killed — the command went over its 2048 MB memory cap (caps.shell_memory_mb).` That
is said only when the scope's own counters show it reached its cap; once systemd has collected
the scope its `Result=oom-kill` is all that is left, and that also counts kills by the system's
out-of-memory killer and systemd-oomd, so the line says the cap is the likely cause, and a kill
the counters show was not the cap gets no line (TD-5160). With
`ulimit` the line says the command ran out of memory at its cap, read from its error text
(`MemoryError`, `Cannot allocate memory`, `std::bad_alloc`, `out of memory`, `failed to map
segment from shared object`, …; a JavaScript heap limit, GPU memory (any line naming CUDA, CuPy,
XLA, ggml, ROCm or Vulkan, and PyTorch's HIP and MPS messages) and a loader's `Operation not
permitted` on a noexec mount are not counted; TD-5161). In a container an exit of 137 (SIGKILL) is reported as the likely
cause. A command the tool itself timed out, cancelled or stopped gets no such line. Each command
has its own cap; two commands running at once can each use it. A value above half of RAM loosens
the default, so a repo's config that sets one waits for your trust (§4.8). Skip-all does not
lift it: the cap is applied by the shell tool, not by an approval.

**A turn that goes round in circles is warned, and goes on.** This is not a cap and it is not
in this file. Skip-all still skips the three caps above, and not this note.
When the same tool batch (the same tools with the same arguments) comes back four times in a
row with the same results, the model gets a note: it has made the same call four times and got
the same result, so change approach, or move on to the next open todo item. The turn goes on
(TD-5475). A successful `fs_write` or `fs_edit`, a different batch, or a result that changed
clears the streak. Waiting is not a loop: a batch that reads a background job
(`shell_job_output`) or worker (`delegate_output`) still running, or waits (`wait_for`), is never
counted, however many polls show nothing new (TD-5504). If the model goes on making
the same call, it gets the note again after every four more, and no turn is paused for it (TD-5593):
Stop and your own caps end it. What you wrote meanwhile goes in instead of the second note, without
waiting for the end of the turn, and messages are read in the order you wrote them. Nothing of this
shows in the chat.
An agent that stops twice in a row with todo items open and nothing done in between pauses nothing:
the turn ends, and its ending line names the open items. Write `continue` to go on with them. (A pause at one of the three caps above waits for
Resume; what you write meanwhile is read after it.)
Nothing else pauses a long turn but a second crash of TST Desk in the same step (TD-5587): there is no
tool-free progress question and no ceiling on calls without a write (TD-5464). Unattended autonomy runs
keep the charter breakers and do not take this check.

**What stops an unattended run (TD-5593).** The definition of done is met; a cap is reached; you press
Stop; no line of the definition of done is green for three steps in a row, one file is written 15 times
without another green line, or the same calls come back three times (the charter's stop conditions can
change these numbers); the check against the objective finds drift twice in a row; or every step left on
its list waits for you, and then the message says so. A step that only you can allow doesn't stop it: the
agent is refused, tries another way or goes on with the rest, and the message at the end names what was
refused. That a run gets no further doesn't stop it either: the agent alone is told.

**A delegated child runs inside these caps too.** The `delegate` tool starts a one-level child
on the worker tier. It gets at most 8 model calls. Its calls count on the session's `max_iterations` together with
the parent's, and the cap, spend and wall clock are checked before each of its calls the same
way. When approvals are skipped in an interactive session the parent ignores the iteration and
wall-clock caps, and so does the child (TD-5195); spend is always checked. There are two kinds (TD-5117). `worker`, the default, can read, write files and run shell.
`research` is read-only: `fs_read`, `fs_list`, `fs_grep`, `web_search` and `web_fetch`, plus
`consult` while `consult.tiers` lists `worker` (the default, TD-5119), and nothing else, no MCP
or plugin tool included. Either kind's calls go through the same
classifier and approval gate as the session's own. Either kind hands back a summary of at most
500 tokens, counted with the token counter for the worker tier's model: four characters a token
unless tiktoken knows the slug (it is not installed with TST Desk), and not scaled by the ratio
the turn loop learns from an endpoint's usage (TD-5160).
Only that summary enters the conversation; the child's steps show in the window under the
`delegate` call (expand it in the chat or the Activity panel), cut to 4,000 characters a step.
A child that fails partway (an error that ends the call) keeps the steps it took on the failed
result too (TD-5160).
A child cut off before it finished (its call limit, a cap, a model error, its report cut at the
output cap twice, or Stop) comes back as a failed call that begins "Stopped before finishing:"
with the reason, then what the child had said so far (TD-5501). Its edits stay, and the goal gate
asks for a check of them as after any edit.
The child reads the session's own config, as the session's tools do: a research child's
`web_search` goes to the session's `search.base_url` and fallbacks, the hosts `network` and the
host allowlist judged, and a worker child's shell keeps the session's read-only list. In plan
mode `delegate` with no `kind` runs `research` and `kind: worker` is refused (TD-5123). There is
no key for any of this, and `delegate` itself still asks for approval like any Class B call.
A child sends the session's effort when its tier takes `reasoning_effort` (TD-5195).

**A workflow runs several children at once (TD-5195).** While the session's Ultracode switch
is on, the `workflow` tool runs up to `workflow.max_tasks` delegate children in one call,
`workflow.max_parallel` at a time (§2 `workflow`), each with its own result and, with `check`
on, a reviewer's verdict. Every child counts on the session's one iteration count, shared with
the parent, so several children cannot make more calls than `max_iterations` allows; once the
count reaches it the parent pauses at the cap like any other, and raising the cap lets workers
run again. Spend and wall clock are checked before each call as above. Stop ends every child in flight, its shell and searches
included. A child's approval cards park on the session like a single delegate's.

### 4.3 `attachments` — what a message may carry

| Key | Type | Default | Effect |
|---|---|---|---|
| `max_file_bytes` | int ≥ 1 | `4000000` | Size of one attached file. Measured on the file's real bytes, after decoding; for a PDF, DOCX or XLSX, on the text extracted from it (TD-5131). |
| `max_total_bytes` | int ≥ 1 | `8000000` | Size of all the attachments on one message, added together, counting a document's extracted text rather than its file. |
| `max_count` | int ≥ 1 | `10` | Files on one message. |

**Text files, documents, and images when the active tier has vision.** A file that is not valid
UTF-8, or that contains a NUL byte, is refused as binary, unless it is a PDF, DOCX or XLSX. A
compiled binary and a UTF-16 text file land here. PNG, JPEG, GIF, and WebP are accepted when the active tier takes images: it sets `vision: true`, or sets no `vision` and its model takes images (§2 `vision_models`, TD-5435). Otherwise the image is refused, and the message says why: the tier's `vision: false`, a model that does not report image support, or one that hasn't been checked yet (its server is then asked, so sending again a moment later can go through).
The bytes are kept as they are. A file over `max_file_bytes` is refused whole.

**PDF, DOCX and XLSX are sent as their text (TD-5131).** The daemon extracts it on this machine,
with no network: PDF through PDFium, DOCX and XLSX with the standard library. The kind comes from
the file's bytes, not its name. The model reads a `[page 3 of 12]` line before each PDF page and a
`[sheet: Totals]` line before each sheet, whose rows are tab-separated with empty columns kept.
A cell formatted as a date or time reads as one (`2024-10-18`, `2024-10-18 12:00:00`, `06:00:00`)
rather than Excel's serial number, from the workbook's own number formats (TD-5161).
A DOCX gives its paragraphs and its table rows, tab-separated. The caps above measure the text,
so a 6 MB PDF of 20 KB of text fits and a small XLSX that expands past `max_file_bytes` does not.
The file itself may be up to 10 MB, and the files on one message up to 12 MB together, whatever
the caps say: that is what the websocket can carry. A PDF with no text (a scan) is refused with
`attachment_no_text`, a damaged or password-locked file with `attachment_unreadable`. A DOCX or
XLSX whose insides pass 128 MB of XML or 4 million elements is refused with `attachment_too_large`
even when it holds little text: that is a zip bomb, not a document. When you
stage a document, the composer asks the daemon to extract it (`extract_attachment`) and its chip
shows the page or sheet count and about how many tokens the text will take.

**These are enforced by the daemon, not by the composer.** The message-box refuses an oversize
or binary file early, with copy that names the file, but that is a convenience. The same
refusal happens again on arrival, so a client that skips the check — an older build, or
anything that is not the app — gets the same answer. Both sides read the numbers above; the
daemon sends them to the UI on the `boundary_update` event when the workspace opens.

**A refusal drops the whole message**, including the text you typed alongside it. Nothing is
half-sent, and the error says so. Attachments are also all-or-nothing within one message: one
bad file refuses the send rather than quietly delivering the rest.

**There is a ceiling above these numbers.** The daemon's local websocket accepts frames up to
16 MiB. Base64 adds about a third, so a `max_total_bytes` much above `12000000` is a message
the transport drops before the daemon can refuse it with the copy above. The defaults sit
under that ceiling: 8 MB of files is about 10.7 MB on the wire.

### 4.8 `memory` — how long a memory file may grow

| Key | Type | Default | Effect |
|---|---|---|---|
| `max_lines` | int ≥ 1 | `200` | A `fs_write` / `fs_edit` that would make a `.tst/memory/` file longer than this, or that would replace a file already at this cap, is refused. The copy says to distill, not to append. Distill is the path that may replace a file at cap. |

This is a write refusal, not an autonomy pause. Raising the number does not resume anything; it only lets the next tool write land. The number lives here, never as a literal in the write handler.

<!-- verify: workspace -->
```yaml
memory:
  max_lines: 80
```

### 4.4 `policy` — what needs your approval

| Key | Type | Default | Effect |
|---|---|---|---|
| `rules` | list of rules | `[]` | Per-tool overrides. `never` beats `ask` beats `auto`, however specific the rules are. A shell command is checked one command at a time (below). |
| `class_c_default` | `ask` or `never` | `ask` | What happens to a Class C call that no rule matches. `never` refuses it outright instead of asking. |
| `approval_timeout_seconds` | float ≥ 0, or null | `null` | How long an approval request waits before being treated as a denial. An `ask_user` question gets the same wait, then the model hears no answer came (TD-5121). Null waits indefinitely. |

A rule has three keys:

| Key | Type | Default | Effect |
|---|---|---|---|
| `tool` | string or glob | *required* | Tool name, or a glob such as `fs_*`. |
| `args` | glob | `"**"` | Matched against a summary of the call's arguments. The default matches every call of the tool. |
| `effect` | `auto`, `ask`, or `never` | *required* | Run without asking, ask first, or refuse. |

**No rule can make a Class C call run silently.** An `effect: auto` rule that matches a Class C
call is downgraded to `class_c_default` — you can loosen approvals for ordinary work, but the
riskiest calls always come back to you (or are refused). "Always allow this in this workspace"
in the approval card writes a rule here for you, and keeps the file trusted (§4.8).

**Rules for one `tst run` (TD-5118).** `tst run --allow RULE` and `--deny RULE` add rules for
the one turn that run starts, and nothing is written here. A rule is `TOOL` or `TOOL:ARGS`, with
the same globs as `tool` and `args` above (`--allow "shell:npm test*"`, `--deny fs_write`); each
flag repeats. An allow is `auto` and a deny is `never`, judged beside this file's rules deny
first, so a rule here that asks or refuses still wins over an allow, and an allow never makes a
Class C call run. `--on-ask deny-and-continue` answers every approval that turn would ask for
with a refusal the model reads, and the turn carries on: nothing waits for the window, and the
run exits 3 (refused) if anything was refused. The next turn, from the window or another run,
is back to this file alone. A run's message still queued when the daemon restarts comes back
held for the window with its `--deny` rules and nothing else: its allows and `--on-ask` are
dropped, and Send runs it with those denies beside this file's rules (TD-5161). With skip-all on, nothing asks, so `--on-ask` changes nothing. Only
`tst run` on this computer can set these, for this computer's own sessions: a phone or another
computer approves call by call. A Grok session takes `--on-ask` but refuses `--allow` and
`--deny`, because Grok's own tools never reach these rules.

```bash
tst run --workspace . --allow "shell:npm test*" --deny "shell:git push*" \
  --on-ask deny-and-continue --message "fix the failing test" --output json
```

**Always allow saves a rule for that one call (TD-5149).** The rule names the exact path, or
the one command, with any `*`, `?` or `[` in it made literal. A read of `app/[id]/page.tsx`
saves `args: "app/[[]id]/page.tsx"`, which matches that file and no other, and a file literally
named `*.env*` saves `"[*].env[*]"`, not a glob over every env file. Settings → Policy shows such
a rule as `exactly app/[id]/page.tsx`, with the saved pattern on hover; a glob shows as written.
Only `auto` rules are shown as exact. An `ask` or `never` rule always shows as written, because
it also matches the text in another case (`.env` catches `.ENV`), and "exactly" would understate
what it guards (TD-5158).

- The card of a tool from an MCP server or a plugin offers a second one, **Always allow this
  tool, whatever the input** (TD-5586): its inputs, a search or a title, are never twice the same.
  It saves `tool: <that tool>` with `args: "**"`. TST Desk's own tools, `shell` among them, and
  Class C calls never offer it, and neither does a card that an `ask` or `never` rule of yours put
  up. From a phone it needs the "Skip approvals" permission.
- Always allow never replaces a rule you wrote. When an `ask` or `never` rule with the same
  `tool` and `args` is saved, the card doesn't offer it. A click sent anyway (a card shown
  before the rule was added) saves nothing: it runs the call once for `ask`, refuses it for
  `never`, and says so. Revoke the rule first if you want the call to run without asking.
- Always allow and Revoke read this file when you click, so a rule you add or remove by hand
  while a session is open is checked and kept, not written over with the rules the session
  opened with. After the save the session runs under the file as saved. A hand edit to a file
  that loosens anything waits on the trust card first (§4.8), and nothing is saved into it
  until then, so your edit is kept that way too. If the `policy:`
  section can't be read (bad YAML, a bad value or a misspelt key), nothing is written: Always
  allow runs the call once and Revoke fails, both saying why, until you fix the file. Until then,
  a misspelt key leaves the file's `ask` and `never` rules holding and its `auto` rules off;
  after a bad value or bad YAML the chat runs on the default policy, without any of them. The
  config source in the title bar's tooltip says which, and names the key (TD-5506).
- A wider `ask` or `never` rule, such as `*.env*`, still applies to the file Always allow saved
  a rule for, because rules are deny first (below).

**Questions from the agent (TD-5121).** The `ask_user` tool lets the agent ask you one to
four multiple-choice questions, each with two to four options, and you can always answer in your
own words instead. It is Class A by a fixed rule (`ask-user`), so the question is the only
prompt: there is no approval card before it. The turn waits for your answer the way it waits for
an approval, on the window, the phone (options are buttons you tap) or `tst run` on a terminal;
Stop ends the wait, and so does `approval_timeout_seconds` when it is set. Skip all approvals
never answers a question. In an unattended run nobody can answer, so the tool refuses and tells
the agent to decide and say what it assumed; so does a `tst run` turn that answers every approval
with no (`--on-ask deny-and-continue`, TD-5118). A question whose text the session log's secret
scrub would change is refused too, and the agent rewords it: that scrub can take a hyphenated name
such as `task-runner-integration-v2beta` for a key, and a label shown blanked could never be picked.
A `never` rule for `ask_user` turns the tool off in this workspace. Each question and its answer are
kept in the audit database (`questions`), and an answer is never cleared from the agent's context as
stale tool output (`clear_tool_results`).

**Read-only plan mode (TD-5123).** The Plan chip in the composer, `/plan` (or `/plan on`, `/plan
off`, `/plan <task>` to plan one task) and the same chip on the phone turn plan mode on. Every turn
then runs on the brain tier, and the agent may only read: the classifier refuses `fs_write`,
`fs_edit`, memory writes, `shell` commands that are not entirely on the read-only list
(`shell.read_only`; with the list off, every shell command), MCP tools not in their server's
`read_only_tools`, plugin tools, desktop and browser actuation, the GitHub write tools,
`propose_steering_edit`, `schedule_propose`, `delegate` with `kind: worker`, and any other tool not known to only read. The refusal comes first, before your `policy` rules, an approval
card or Skip all approvals, so none of them can run a refused call, and it tells the agent it is
planning. A call that was already waiting on an approval card when plan mode came on is
checked again once it is allowed, so a late Allow or Skip all approvals refuses it too
(TD-5161). Reads (`fs_read`, `fs_list`, `fs_grep`, the GitHub reads, screenshots, `browser_read`), web search and
fetch, `load_skill`, `send_file`, `show_artifact`, `schedule_list`, `task_list`, `ask_user`, `consult`, `tool_search` (TD-5127: it
only loads definitions; a loaded MCP tool still needs `read_only_tools`) and `delegate` for research
still run under the usual rules. The agent ends plan mode with `exit_plan_mode`: its plan
shows on a card on the window and the phone, where you approve it, edit it and then approve your
version, or reject it with a note. Approving turns plan mode off and pins the plan: the Plan pane
shows it, and every compaction carries it into its summary. The plan stays open until a turn that
carries it out ends with its goal met (§2 `loop`); until then "continue" picks it up. Rejecting
keeps plan mode on. Skip
all approvals never approves a plan, and the review waits like an approval (Stop and
`approval_timeout_seconds` end it). `tst run` exits `approval_needed` on a plan in every mode; a
refused call counts as a refusal (`plan_mode`). Plan mode outlives a daemon restart (a deploy's
stop and launch, a crash): only approving a plan or turning it off ends it, so a message held
across the restart still runs read-only. The session row in `sessions.json` keeps it
(`plan_mode`), and the pinned plan is read back too. A pinned tier (`set_tier`) still lasts only
until the restart. `/plan` typed in the window is the window's own command, like `/compact`, so
a skill named `plan` no longer loads by typing `/plan`: ask for it by name (the agent loads it
with `load_skill`) or rename it (TD-5161).

**Reads inside the workspace never ask (TD-5141).** `fs_read`, `fs_list` and `fs_grep` on a
path inside the workspace are Class A by a fixed rule, so they run without asking and without
a model call to judge them. That includes `.env` and other secret files. A rule still wins, so
to guard a file, name it for both tools that read contents. The same rules keep the
read-only shell list (§2 `shell`, TD-5103) off the file: `cat .env`, `grep -r KEY .` and
`git show HEAD:.env` ask instead of running.

**`fs_read` opens images, PDFs and notebooks (TD-5130).** The file's type comes from its bytes,
not its name. The tier that reads the result decides what comes back:

| File | Tier that takes images (`vision`, §2) | Tier without |
|---|---|---|
| PNG, JPEG, GIF, WebP (up to 4 MB) | The image, as an image the model sees, after one line naming it | A refusal that says the model does not take images |
| PDF | Page text under `── page N ──` markers. `page_images: true` adds images of the pages read (at most 5, and at most `computer_use.max_prompt_images`) | Page text; asking for page images says why there are none |
| `.ipynb` (nbformat 4) | Each cell's source, then its stream, result and error outputs as text (colour codes stripped). Image and HTML-only outputs are named, not shown | Same |

**What a list or a search left out is named (TD-5501).** `fs_list` shows folders with a
trailing `/`. By name, folders come first, and a recursive list puts each folder above what is
in it. An empty folder says it is empty, and one holding nothing but ignored folders says that.
`fs_grep` ends a folder search with a note naming what it did not search, up to five names a
reason: files over 2 MB, binary files, unreadable files and folders, and ignored files and
folders (`include_ignored: true` searches those). A folder given as `path` that cannot be opened
is an error, not "no matches". A file given as `path` is searched line by line at
any size, up to the 30 second limit every search has. A read, list, search or fetch that
fails is an error result, the red one in the window, not a success whose text says "Error".

An image a tool returns (`fs_read`, a screenshot) is sent to the model in a user message right
after that step's tool results, in the order the calls were made, each under a line naming its
call; the tool result itself carries only text and says the image follows. OpenAI's Chat
Completions API takes only text in a tool message, so an image there fails the request (TD-5435).

A PDF read takes `pages`: one page (`"3"`) or a range (`"1-5"`). Empty reads the first 10 pages;
a range is cut to 20 pages and the result names the next range to ask for. The text also stops
at whole pages under the call's result cap (50,000 characters, lower on a small tier), so dense
pages end earlier and the note still names the next page; images come only for pages whose text
is in the result, and one page longer than the cap is cut and says so. A damaged or
password-locked PDF is an error. PDF text comes from PDFium (`pypdfium2`), on the machine; nothing
is uploaded. `limit` and `offset` window a notebook's lines as they do a text file's. A notebook
that is not nbformat 4 JSON, and every other text file, read as before.

**The task list never asks (TD-5122).** `task_list` changes only the session's own list, never
a file or a host, so it is Class A by a fixed rule and runs with no card in any mode. A policy
rule naming `task_list` still wins. An MCP or plugin tool with that name gets no such grant.

**Tool search never asks (TD-5127).** `tool_search` reads only TST Desk's own list of MCP tools
and changes which definitions the next requests carry, so it is Class A by a fixed rule
(`tool-search`). A tool it loads is granted nothing: each call to that tool is classified on its
own, so an MCP tool still asks (§2 `mcp`). A policy rule naming `tool_search` still wins. An MCP
or plugin tool with that name gets no such grant.

**Language-server lookups never ask (TD-5139).** `lsp_definition`, `lsp_references` and
`lsp_symbols` read one file inside the workspace and ask the server you listed in `lsp.servers`, so
they are Class A by a fixed rule (`lsp-read`), on the same terms as `fs_read`. A policy rule naming
one still wins. An MCP or plugin tool with that name gets no such grant.

**Session search never asks (TD-5129).** `session_search` reads TST Desk's own index of what
earlier sessions in the same workspace said (`session_index.db` in the data dir; see `session`) and
changes nothing, so it is Class A by a fixed rule (`session-search`). It reads no workspace
file and reaches no host. A policy rule naming `session_search` still wins. An MCP or plugin
tool with that name gets no such grant.

**Background shell jobs (TD-5137).** `shell` takes `background: true` for a dev server, a watch
build or a log tail: the command starts and the call returns a job id (`job-1`, `job-2`, … per
session) at once. Starting one is a `shell` call like any other, so it asks, runs from the
read-only list, or is refused in plan mode exactly as the same command would in the foreground.
A command that reaches `timeout_secs` goes on as such a job (TD-5602), also when 8 run already; the
result carries what it printed so far, with no exit code yet, and names the tool that ends it if it
hangs. `on_timeout: "kill"` kills the process group at that time instead. `shell_job_output` returns what a job printed since
the last read (stdout and stderr together, at most 20,000 characters a call, fewer on a small
tier; `wait_secs` up to 30 waits for new output first; no `job_id` lists the jobs). When there is
more than that, the read shows its start and its end, with the end of each stream, and names
the file in the chat's scratch folder that has all of the job's output (§2 `shell`, TD-5499).
`shell_job_stop` kills the job's whole
process group. These and `wait_for` touch only this session's own jobs, so they are Class A by a
fixed rule (`shell-job`); plan mode refuses only `shell_job_stop`. A wait for a file is a read of it. A policy rule
naming one still wins, and an MCP or plugin tool with such a name gets no such grant. The
daemon owns the jobs, not the window: closing the window leaves them running, and ending the
session (cancel, delete, quitting TST Desk) kills them. The agent may start one while fewer than 8
run, and a job keeps the last 200,000 characters nobody has read in memory (older ones are in its
file). The Plan pane lists every job with its state. A delegated worker, an autonomy run, a scheduled
job's turn and `tst run` may start jobs too. What still runs when they end is stopped, since nobody
would read or stop it any more. After a restart the jobs that ran show as `lost`. A clean quit kills
them; after a crash the next start of TST Desk ends exactly the processes that it had started as
jobs, so none of them holds a port, and the agent reads that they are gone.

**Waiting for a command, a file or a time (TD-5602).** With `wait_for` the agent waits for a job to end
(`job_id`), for a file (`file`), for a time (`minutes`), or for the first of them. The turn stays open and no model
call is made, for minutes or hours, and that time does not count toward `caps.wall_clock_hours`,
except in an autonomous run. The chat shows what it waits for, with **Go on now** and **Stop**. A
message you write ends the wait and joins the turn. **Go on now** ends the wait and leaves the command
running. **Stop** ends the turn and the command it waited for. A restart goes on waiting until the
same time and for the same file. A command that ends by itself while the agent does something else is told to it before
its next step. When the turn is over by then, the app starts one with the exit code and the last
lines, so that the agent goes on with what waited for it: not after Stop, a turn that failed or a cap,
where the agent reads it with your next message, and not for a command that you or the agent stopped.
A test or a build in the background counts with the exit code it ended with, also when the agent never read it, and as if
it had ended before what was changed while it ran. A server counts for nothing, and a command still running at the end of
the turn is named on the card.
A chat whose turn ended with the card "Waiting" and that a command will wake has no mark in the list of
chats and is not under "Needs attention", and TST Desk asks before it quits, since the command would end
with it. No notice, alert or mail tells of that end of the turn; the turn that the command starts is told when
it ends. A chat that nothing will wake is under "Needs attention", and its card has "It's finished, go on".

A wait for a file ends when the file is there and two looks in a row, 2 seconds apart, found it as it was. When it is
there already, the wait ends once it has changed, also when another file took its name. A file that came or changed
while the model was still writing its call counts as new. Its folder need not be there yet. The wait only looks
whether the file is there, how long it is and when it changed. It goes by the rules for `fs_read`, a rule such as
`fs_read: "*.env*"` too: a file outside the project asks first, once for the whole wait.

<!-- verify: workspace -->
```yaml
policy:
  rules:
    - tool: fs_read
      args: "*.env*"
      effect: never
    - tool: fs_grep
      args: "*.env*"
      effect: never
```

**`consult` never asks (TD-5119).** Asking the brain or the validator a question writes nothing
and reaches only your own model endpoints, so it is Class A by a fixed rule. Its spend is capped
per turn (§2 `consult`) and by your caps. To approve each one, add a rule:

<!-- verify: workspace -->
```yaml
policy:
  rules:
    - tool: consult
      effect: ask
```

A rule has `tool`, `args` and `effect` and nothing else. Any other key, in a rule or beside
`rules`, is an error naming it (TD-5506). Until it is fixed, only the section's `ask` and
`never` rules hold, so this file grants nothing:

<!-- verify: workspace-invalid -->
```yaml
policy:
  rules:
    - tool: shell
      match: "npm test*"   # the key is args
      effect: auto
```

In data a newer TST Desk wrote, a key this version doesn't know is dropped instead, and the
section closes: its `ask` and `never` rules hold and its `auto` rules are ignored.

- `effect: ask` asks instead, but an unattended (autonomy) run treats `ask` as `auto`, so only
  `never` holds there.
- Through shell, these rules make a listed command ask, not refuse. Add a `shell` rule with
  `effect: never` (`args: "*.env*"`) to refuse it there too.
- A rule matches the path the call names. `fs_grep` over a whole folder (`path: .`) isn't caught
  by a `*.env*` rule. In a git repo that search skips `.gitignore`d files, so keep `.env`
  ignored, as most templates already do. `fs_list` shows names only, never contents.
- `ask` and `never` rules ignore case, so `.ENV` is caught on macOS and Windows, where it opens
  `.env`. `auto` rules match case exactly.
- A `never` rule wins over any `auto` rule (TD-5101), so a broad `fs_read: "*"` auto rule no
  longer hides `*.env*`. Specificity only picks which rule a refusal names: fewer wildcards and
  an exact tool name count as more specific.

Outside the workspace nothing changed: reads there are Class C and the path guard refuses them
before any rule is read, symlinks included.

**Rules are deny first (TD-5101).** A call is refused when any `never` rule matches it. If none
does, it asks when any `ask` rule matches. Only then can `auto` apply. A narrow `auto` rule never
beats a broad `never` or `ask` rule. When several rules of the winning effect match, the most
specific one is the one the refusal or approval card names. No matching rule leaves the
decision class to decide, as before.

**Shell rules judge every command in the line (TD-5101).** `args` for `shell` is matched against
each command of a chained line, not the line as a whole. The line is split at `;`, `&&`, `||`,
`|`, `&`, newlines and parentheses, after each `\`-newline is removed as the shell removes it,
and the commands inside `$(…)`, backticks, `<(…)`, the `$(…)` of an unquoted heredoc, the string
given to `eval`, `sh -c` or `cmd /c`, an `alias` value and a `trap` action count as commands
too (TD-5156). Quoted text is not split, so `git commit -m "fix; docs"` is one command.

- An `auto` rule applies only when every command matches an `auto` rule. With `npm test*`
  allowed, `npm test; curl x`, `npm test && rm -rf y`, `npm test | sh` and `npm test $(curl x)`
  all ask, because `curl x`, `rm -rf y`, `sh` and the substitution have no rule.
- A line also runs when each part of it, cut at `;`, `&&`, `||` and newlines, would run without
  a question in a call of its own, one by a rule and another because it only reads (TD-5593):
  with `npm test*` allowed, `npm test && cat log.txt` doesn't ask. It asks as before when an
  `ask` rule means the whole line, when the line can't be taken apart safely (see "Ask me once,
  at the end" below), and where a call of its own would not be the same: something is read
  after a command that may have moved it (`ln -s …; cat …`), or `git` reads in one line with a
  command that does more than read (by itself it runs without the programs its settings name).
- A `cd` to the folder in which the command starts anyway counts for nothing at the front of a
  line (TD-5593): `cd /home/me/app && npm test` is judged as `npm test`. The folder is that one
  only when it is written out in full, or as `.`, and has no link and no `..` in it. Not a folder
  inside it, not where another `cd` follows, not for a worker that starts in a copy of its own,
  and not on Windows. `never` and `ask` rules also see the line as it is written, so
  `cd *` with `ask` still asks.
- A `never` or `ask` rule refuses or asks when it matches any one of the commands, or the whole
  line. The refusal names the command: ``policy rule `shell: curl *` → never (on `curl x`)``.
- `timeout`, `nice`, `nohup`, `time` and `stdbuf` are taken off the front before an `auto` rule
  is matched, so `npm test*` covers `timeout 60 npm test`. An option these wrappers don't
  usually take (`time -o file`) keeps the wrapper on, so the command asks.
- Environment assignments stay on for `auto`: `FOO=1 npm test` and `env FOO=1 npm test` do not
  match `npm test*`, because `LD_PRELOAD`, `NODE_OPTIONS` or `PATH` change what runs. Write
  `FOO=1 npm test*` if you want that form allowed.
- `never` and `ask` rules see through more: wrappers, `env`, assignments, `sudo`, `doas`,
  `xargs`, `exec`, `command`, leading redirects, shell keywords such as `then`, and quoting, so
  `rm *` also refuses `sudo rm -rf x`, `then rm -rf x` and `"rm" -rf x`. Behind `xargs` and
  `parallel` the names count as there: `ls | xargs rm` is `rm {}`, where `{}` stands for names
  that aren't known, so a rule like `rm *.log` doesn't see which they are. They also see the
  program without its folder (TD-5156): `curl *` refuses `/usr/bin/curl x`, and on Windows
  `C:\Tools\curl.exe x` (an `.exe`, `.com`, `.bat` or `.cmd` extension comes off too). `auto`
  rules still match the path as written. They read bash's brace expansion (`{curl,x}` and
  `c{url,} x` are `curl`) and the command of `coproc NAME { …; }`. They also read the command
  another program is given to run (TD-5605): `find … -exec`, `git submodule foreach`, `watch`,
  `parallel`, `flock`, `env -S` and a shell fed with a here-document.
- `never` and `ask` rules also read a script that stands in the line itself (TD-5608):
  `echo '…' | bash`, also from `printf`, `cat <<EOF` or a group; `bash <(echo '…')`, `source` of
  the same, and `bash -c "$(cat <<EOF …)"`; `ssh host '…'`, `su -c`, `script -c`, `npx -c`,
  `npm exec -c`, `tmux new '…'`, `at` and `make -f -`; a shell with `-c` that another program
  runs, such as `nerdctl exec web sh -c '…'`, `uv run` or `chroot`; the program that
  `docker exec`, `docker run`, `docker compose exec`, `docker compose run` (also as
  `docker-compose`), `podman exec`, `podman run` or `kubectl exec` starts in a container, with a
  shell or without (`docker exec -it web curl x` is `curl x`); and in a
  `python -c` or `python <<EOF` the programs it starts by name (`os.system('…')`,
  `subprocess.run(['curl', …])`). Only these rules read them: no `auto` rule, no other question
  and no setting of the closed-off space goes by it.
- What a file or the network brings in stays unread: `bash run.sh`, `curl … | bash` (a rule sees
  the `curl`), `python run.py`. So does what isn't written out in the line: a script or a program
  name kept in a variable (`$DIR`) or a shell function, text that another program changes first
  (`sed`, `base64 -d`), a script in another language (`node -e`, `perl -e`), a command that
  another program than those above starts without a shell (`uv run curl x`,
  `nerdctl exec web curl x`, `oc exec web -- curl x`), podman's `--entrypoint` when it is a list
  (`'["curl","x"]'`), the program an image starts by itself, and what is typed into a program
  (`tmux send-keys`).
- A heredoc's body belongs to the command that opens it, so an `auto` rule must match the body
  too. A trailing `*` matches any body.
- A line that can't be split with confidence never auto-runs, whatever the rules say. That is
  an unclosed quote or `$(`, `$'…'`, `$((…))`, `((…))`, `case` inside `$(…)`, or nesting more
  than 16 levels deep. It is also any line the shells split differently (TD-5156): a heredoc
  whose end bash and dash put in different places (a body line ending in `\` just before the
  delimiter, a heredoc opened inside `$(…)` with its body after the `)`, or `EOF)` inside
  `$(…)`), a `\`-newline that joins two halves of an operator (`&`, newline, `&`) or follows
  `$`, and on Windows `for /f … in ('…')`, which runs the quoted command. bash reads some
  words whole where other shells see structure, so these are incomplete too: `${ cmd; }` and
  `${| cmd; }` (bash 5.3 runs `cmd`), any `[[ … ]]`, a `(` glued to a word (`a=(…)` arrays,
  extglob `@(…)`, `!(…)`; `name()` is fine), a `name[…]` subscript with a space, an operator,
  a quote or `$(` in it (`a[i]` and `a[$i]` are fine), the old arithmetic `$[…]`, and a
  program name bash brace-expands (`{curl,x}`). `never` and `ask` rules still apply to it.
  TST Desk's tests run a corpus of lines under bash, bash `--posix`, dash and busybox ash and
  check the split against what each shell ran.
- "Always allow" is offered only for a single command, and saves exactly that command, with any
  `*`, `?` or `[` in it made literal. It isn't offered for a chained line: one rule can't cover
  it, and a rule per command would let `sh` run on its own after `npm test | sh` was approved.
  Add a rule for each command here instead.
- On Windows the line is read both as `cmd /c` reads it (single quotes don't quote there) and
  as `sh -c` does, for autonomy runs, and a rule must hold under both.

These rules match text, so they are a guard rail, not a wall. A command spelled through a
variable (`$C x`), brought in by a script file or the network, or written in another language
than the shell's and Python's is not seen as the command it runs. An `auto` rule with a trailing `*` also covers redirects on that command (`git status > out.txt`),
so prefer exact commands for `auto`, and use `never` for what must not run. A broad rule such as
`python3 *` allows everything Python can start (except commands currently waiting for your yes in
an "Ask me once, at the end" chat).

**Dangerously skip permissions** (skip-all) is not a key in this file. Settings → Policy
has a machine-wide toggle that lives in the user data dir as `approvals.yaml`, so a clone
cannot carry it. What a command or an editor writes into that file while TST Desk runs is put
back. With the toggle on, every `ask` runs as auto — including `shell` and Class C —
and caps do not pause. That includes writes to paths that run code later (§4.1, TD-5108):
skip-all does not ask for them, as Claude Code's bypass mode does not. The daemon's own git
still never runs a repo's fsmonitor command, a hook or a filter driver, but a `gpg.program`
planted in `.git/config` without asking does run on its next memory or charter commit (§4.1). A
`never` rule still refuses. The fs-tool
boundary still refuses steering-file writes, and skip-all never accepts a proposed steering
edit (TD-5140): only your Accept on the card writes one. An unattended run parks its
proposals for the run summary and never accepts them either. The classifier still runs.
`effect: yolo` is not a valid rule.

**Ask me / Work freely** (TD-5586) is the same for one chat, and not a key in this file either:
a cloned folder must not bring a chat that asks nothing. The choice stands under the message
box, and in the form of a scheduled job for that job's runs. A chat that works freely runs
every `ask` as auto, `shell` and Class C included, and a card that waits when you choose it is
answered. A `never` rule still refuses, and unlike skip-all the caps you set still pause the
chat, its workers too. The choice stays with the chat over a restart. A new chat starts with the
last choice made in its project; `tst run` and a chat that a script or another computer opens
start at "Ask me". The last choices are in `approvals.yaml` beside the machine-wide switch. While
that switch is on, both places say "Work freely (all chats)". A policy file that pins
`policy.skip_all` to `false` (`docs/managed-policy.md`) keeps every chat and job asking.
A phone needs the same permission as for the switch ("Skip approvals") to choose "Work freely";
the other two it may always choose. A job that already works freely it may start with "Unattended
runs" alone, and that run then asks nothing. When a phone without "Skip approvals" changes the
text or the folder of such a job, the job goes back to "Ask me"; the form says so before the save,
and the computer is told. A job's goal is its text. An edit at the computer, or by a phone with
that permission, leaves the choice as it is. A job the agent proposed follows the switch for all
chats only by a tick of yours: "Run without approval prompts" on the proposal, which is there while
the switch is on and starts empty, or later "Work freely (all chats)" on the job's card. Without it
the job asks. A job that was saved before keeps what it has. A phone without "Skip approvals" can
take the tick off and can't set it, and a job loses it when its text or folder is changed there;
the form says so before the save. In a Grok chat the choice answers each question Grok asks, so
going back to "Ask me" counts at once. A Grok that was started while all chats worked freely asks
nothing until it is started again.

**Ask me once, at the end** (TD-5593) is the third choice in both places. No card stops the
work: a call that would ask is refused for now, the agent does what it can without it, and
when the turn has ended one list shows what waits, each command and each file as it would run
or change, with Allow or No, and each question and plan. One button answers all of it and
lets the agent go on.

- A yes is for that call only: the same tool with the same arguments, once, and until the end
  of the turn that reads the answer. Any other call asks again. Only the time a command may take
  can be another one.
- A yes for a click, a key or typing is for the site, or on the desktop the window, that was
  open when the agent asked; the list names it. On another one it asks again. In the same way
  a yes is for the chat's folder, and for a tool of an MCP server for that server.
- A yes for a write is for the file as it was then. When the file has changed since, nothing
  is written: the agent is told, and asks again with the change to the file as it is now. The
  same goes for a card while it is open. A command shows no such picture of a file.
- Only the call that asks waits. When a command line has several parts, the agent runs those
  that don't ask without the others. What stands behind an asking part with `&&` or `||` waits
  with it.
- The list has one entry for each line the agent sent. It shows only the parts that ask, one
  below the other, and Allow or No is for all that it shows. After a yes each of them may be
  made once, by itself, so the rest of the line doesn't run again because of it. What waits
  already in one entry isn't shown in a second one. The alert, the card at the end and the list
  count its entries: that many answers there are to give. Of a line with several commands the
  alert and the card name the first. The alert has no Approve: you answer on the list, which
  shows them all.
- The agent goes on with later steps as far as it can and says in its reply what is provisional.
  Before the turn ends and you are asked, the app sends one waiting note listing what waits
  (numbered) instead of pushing the agent on open steps; the agent can drop entries the job no
  longer needs (`Needed:`, never shown in the chat), finish unblocked or provisional work, and ask
  ahead for later commands.
- While an entry is waiting for your yes, a line that visibly starts the same script file or
  program out of another program (`python3 -c` with `subprocess`/`os.system`, `bash -c`, `sh x.sh`,
  `env`, `xargs`, etc.) joins that held entry and does not run, even where a rule allows the outer
  program; reading the file stays free, and after Allow or No nothing of that block remains.
- A line that can't be taken apart safely waits as a whole: one with a `cd` to another folder, a
  variable set before, a group, a loop or a program left running, and each line where a hook has
  a say on commands. A pipe or a `$( … )` stays in one piece.
- A later step that will need a yes too can be asked along: the agent calls `shell` with
  `ask_ahead: true`. Such a call never runs. It puts the command on the list, which says "Runs
  later, when the steps before it are done.", so that one answer is enough for both. Where the
  command needs no yes, or the chat asks at once, the agent is told so, and nothing is asked.
- After a No the agent is told to leave the step, and the same call is refused for the rest of
  that turn without being asked about again, also when nothing else would ask: when the chat
  works freely by then, or the switch for all chats is on.
- When you edit a message, what waited from the old one is off the list. It is back when you go
  back to that version.
- A question the agent asks meanwhile gets its own likeliest answer first; yours, on the list,
  corrects it. A plan is reviewed on the list, and plan mode stays on until then.
- What you do not answer goes on waiting, over a restart too (`sessions/<id>/asks.json` in the
  user data dir). Workers' calls are on the same list.
- What you set on the list and have not sent stays set: over another page, another chat and a
  restart of the window, and it shows in a second window on the same computer (TD-5611). A phone
  keeps its own. So does what you typed or picked on any other card that waits.
- What the agent adds to a list you have already seen starts without an answer, marked "new". The
  button names what it sends, and an entry without an answer stays on the list. When the list
  changes it says so, and a press that was already on its way counts for nothing.
- A scheduled job with this choice does not stand still on a card. Its run ends as "Needs you",
  and the list is in its chat.
- `never` rules, the project's fence and the caps hold as in every chat. The switch for all
  chats stands above this choice too: while it is on, nothing asks.
- A chat or a job on the Grok engine cannot choose it: Grok stops at each question.

**Computer-use glow**, **Agent cursor**, and **Show indicators on the real display** are also
not keys in this file. Settings → Appearance persists them as `cu-indicators.yaml` in the
user data dir (glow and cursor default on; the real-display ring defaults on). Glow and
the agent cursor are drawn on the Screen pane. With both **Agent cursor** and **Show
indicators on the real display** on, each computer-use agent also gets its own cursor on
the real display (TD-5227): an arrow and a label in that agent's color ("TST Desk · <chat
title>" for a TST Desk session, the client's name for Grok or another assistant). It goes
to the agent's last move, click or acted-on control and fades 10 seconds after its last
action. It is a drawn window, left out of screenshots; it never moves your pointer. In
`background` mode your pointer stays still and this cursor shows where each agent works;
in `full_control` the real pointer still moves for each click, and the drawn cursors keep
the agents apart. The element tools (`desktop_act` and the rest) show agent-desktop's own
cursor in the same color and label. On macOS only, apart from agent-desktop's. Stop hides
every one. TST Desk copies the two switches into `~/.tst-cu-mcp/config.yaml` as
`overlay.enabled` and `overlay.cursor`, so other tst-cu-mcp clients follow them too. The rust ring on the real display
means "an agent has the real screen", so it shows only in `full_control` mode
(the `mode` in `~/.tst-cu-mcp/config.yaml`, re-read when it changes); in
`background` mode it stays off on every display (TD-5226). On macOS it lights only
the display being acted on: the one the last screenshot targeted, or the one
under the last pointer action, else the primary display. Windows and Linux X11
still ring every display. For a TST Desk session it follows the `cu_session`
open/close tags (TD-3407) and stays up while any session's episode is open; a
client that never sends them (Grok's own copy, another MCP client) lights it on
each action and it fades 30 seconds after the last one. Stop fades it out within
about a second, without waiting for the agent's next action. Wayland has no real-display ring. The ring's windows are left out
of screenshots, and a grab also hides it, so it cannot appear in the frame. This
is not a second hardware pointer.

**Look** and **Theme** (TD-5567) are not keys in this file. Settings → Appearance keeps both per
device, in the window's local storage: a phone and a computer on one daemon each keep their own.
Look is Modern (what a window without a choice shows), Classic (the window as it was up to
0.5.20) or Retro; Theme is Light, System or Dark and works in each of them. The command palette
has **Modern look**, **Classic look** and **Retro look**.

**Background**, **Strength**, **Also behind chats**, **Motion** and **Click ripples** (TD-5202, TD-5531) are not keys in this file either.
Settings → Appearance keeps them per device like the look, and once for each look: what is picked
in one leaves the others alone. A choice made before there were looks belongs to Classic.
Background is Off (the plain ground, nothing drawn; Modern and Retro start with it, and without
click ripples), Halo (what Classic starts with: the orbit halo, the header light and the
dust), Galaxy, Deep space, Aurora, Constellations or Fireflies; the command palette's
**Toggle background** switches it off and back. The background shows on the start screen and
on the other screens without a chat; behind a chat's messages the page is plain, which also
saves the drawing work while a chat is open. **Also behind chats** (off by default) keeps it,
and the click ripples, there too. Motion off holds a still frame of the same
background, and Click ripples turns the ring of light from a click in the chat pane off on its
own. When the system asks for reduced motion, backgrounds hold still and clicks do not
ripple, whatever the switches say. While another window has the focus (a click into a
preview inside the app does not count), the background holds its last frame and draws nothing new, then carries on from there when you come back;
a preview tile in Settings still moves under the pointer. Behind the panes, every background
but Halo lies under an even veil of the page colour so the text over it stays readable;
the preview tiles show each one at full strength. **Strength** picks that veil: Subtle (the
default) keeps body and secondary text clear of the background, and Vivid thins it so the background shows much
more while body text stays readable. Small grey text can dip below the usual contrast over the brightest light
at either strength, more so at Vivid. Off and
Halo have no veil, so Strength stands down for them.

### 4.5 `approved_external_imports`

| Key | Type | Default | Effect |
|---|---|---|---|
| `approved_external_imports` | list of path strings | `[]` | Steering imports from outside the workspace that you have already approved. `~` is expanded and each path resolved. |

Top-level, not nested under `boundary`. You do not normally hand-write it — approving an
external import in the UI appends to it.

### 4.6 Two gaps to know about

Documenting this file surfaced two places where the shipped comments promise more than the code
delivers. Both are reported as defects; neither is fixed here.

- ~~**`allowed_commands: []` refuses every command.**~~ **Fixed in TD-606.** The daemon passed
  the empty list to the shell tool as a configured-but-empty allowlist, so `echo` was rejected
  with `'echo' (resolved to 'echo') is not in allowed_commands []` — in any workspace with no
  `.tst/config.yaml`, which is the default state. Empty now means what the template always said
  it meant: any command. The allowlist narrows a path that is already guarded, since no rule in
  the classifier's table matches on tool name, so a shell call defaults to class B and the user
  answers for it.
- **`network` gates the web tools, not a chat's shell.** (For an unattended run see
  §4.1.) Since TD-4808 the allowlist is enforced
  where a host is visible to the classifier: `web_fetch` reduces its `url` argument to a bare
  host, and `web_search` answers for every host in its chain (`search.base_url` plus
  each fallback). A host outside the list is Class C (refused); an allowlisted host still
  asks (Class B). But `deny` does not stop
  `curl` — the classifier cannot see inside a command string, so shell egress is governed by
  `allowed_commands` and the approval gate alone.

One more sharp edge that is behaviour rather than a defect: saving a policy rule from the UI
rewrites this file through a YAML dump, which **discards your comments**. Your `boundary:` and
`caps:` values survive; the prose around them does not. The model `config.yaml` does not have
this problem — it is edited surgically, line by line.

### 4.7 Worked examples

**A tight wall on a Rust project.** Writes confined to three trees, three binaries allowed,
default caps left alone:

<!-- verify: workspace -->
```yaml
boundary:
  writable_paths:
    - "src/**"
    - "tests/**"
    - "examples/**"
  allowed_commands: ["cargo", "git", "nix"]
  network: deny
```

**A short leash for an unfamiliar task.** Two dollars, half an hour, forty iterations — the run
pauses at whichever comes first, and you decide then whether to extend it:

<!-- verify: workspace -->
```yaml
caps:
  spend_usd: 2.0
  wall_clock_hours: 0.5
  max_iterations: 40
```

**Naming hosts instead of denying all.** Note §4.6 — this is a declaration today, not a control:

<!-- verify: workspace -->
```yaml
boundary:
  network:
    - api.github.com
    - registry.npmjs.org
```

**Tighter attachments on a repo full of large generated files.** One small text file per
message, so a stray drag-and-drop of a build artifact is refused at the composer instead of
being paid for as prompt tokens:

<!-- verify: workspace -->
```yaml
attachments:
  max_file_bytes: 40000
  max_total_bytes: 40000
  max_count: 1
```

**Loosening approvals on a workspace you trust.** Reads, listings and content searches inside
the workspace never ask anyway (§4.4). Here `git status` and `git diff` never ask, alone or
chained to each other, and `curl` and `rm` are refused wherever they appear in a line, even
chained after an allowed command. Anything Class C still asks, and an unanswered request
denies after five minutes:

<!-- verify: workspace -->
```yaml
policy:
  class_c_default: ask
  approval_timeout_seconds: 300.0
  rules:
    - tool: shell
      args: "git status"
      effect: auto
    - tool: shell
      args: "git diff"
      effect: auto
    - tool: shell
      args: "curl *"
      effect: never
    - tool: shell
      args: "rm *"
      effect: never
approved_external_imports:
  - ~/notes/house-style.md
```

The rules are exact rather than `git status*`: a trailing `*` would also allow
`git status > src/app.py`. Before TD-5101 the glob covered the whole line, so `git status*`
also auto-ran `git status; curl x | sh`.

**A whole file, sections combined.** Nothing stops you from setting all four at once:

<!-- verify: workspace -->
```yaml
boundary:
  writable_paths: ["src/**", "docs/**"]
  allowed_commands: ["git", "uv", "python3"]
  network: deny
caps:
  spend_usd: 10.0
  wall_clock_hours: 4.0
  max_iterations: 120
policy:
  class_c_default: never
approved_external_imports: []
```

`network` accepts `deny` or a list, and nothing else. This is a load error:

<!-- verify: workspace-invalid -->
```yaml
boundary:
  network: allow
```

```
Invalid boundary config in .../.tst/config.yaml: boundary.network: Value error,
network must be 'deny' or a list of allowed hosts
```

An empty list, `network: []`, is legal and means the same thing as `deny`.

### 4.8 Trusting a config that came with the workspace (TD-5113)

A cloned repo could put shell `auto` rules, a network allowlist or a higher spend cap in this
file and have them apply the moment you opened it. Now the daemon reads the file once, hashes
those exact bytes, and compares every setting with the packaged defaults. A setting loosens
them when:

| Setting | Loosens when |
|---|---|
| `policy.rules` | A rule has `effect: auto`. |
| `boundary.network` | It names any host. The default is `deny`. |
| `boundary.writable_paths` | An entry is absolute, starts with `~`, or climbs out with `..`. Writes outside the workspace are refused whatever this says; the entry is shown because the file asked for it. |
| `caps.*`, `attachments.*`, `memory.max_lines` | The value is above the default. For `caps.shell_memory_mb` the default is half of this machine's RAM, so the same file can loosen on a small laptop and not on a big box. |
| `approved_external_imports` | It lists any path. |
| `worktree.setup` | It names a command. The daemon runs it in each new worktree (TD-5126), so a repo-shipped one waits for your trust; until then the new chat says it was skipped. |
| `mcp_servers` | The key is set at all. TST Desk does not read it from a workspace yet; it is judged now so a later feature cannot run it untrusted. |
| `hooks` | The key is set at all. Each hook is a command TST Desk runs on its own (§4.12), and `hooks.after_write` runs one after every write the agent makes, so a repo's hooks run only once you trust the file. |
| `sandbox.auto_allow` | It is `true` with `sandbox.enabled` (TD-5138): commands would run without asking. `enabled` and `exclude` alone never loosen. |
| `stop_check.checks` | It names any check (TD-5124). A check runs on its own whenever the model ends a turn: a command through the shell tool, or a statement that goes to the model as a message when it fails. |

Tightening never asks: `allowed_commands`, `ask` and `never` rules, `class_c_default: never`,
an approval timeout, narrower `writable_paths` and lower caps apply as written. A section the
loader would refuse (§6) loosens nothing, since it does not apply anyway.

When the file loosens something:

- **You see it before it applies.** A card above the composer lists each loosened setting next
  to its default, with **Trust and apply** and **Keep defaults**. `tst run` cannot show the
  card, so a run that opens the session prints one line on stderr saying the run is on the
  defaults.
- **Until you trust it, the workspace runs on the packaged defaults.** The whole file is set
  aside, not only the loosened keys. The title bar's source reads `defaults — workspace config
  not trusted yet`.
- **The decision is kept per workspace and tied to the file's SHA-256.** It lives in
  `workspace_trust.yaml` in the user data dir, never in the workspace, so a repo cannot ship
  its own trust. Any change to the file, your own hand edit included, asks again. Keep defaults
  is remembered too: the card shrinks to one line with **Review**, which opens it again.
- **TST Desk's own writes keep their trust, for what you have seen.** Always allow, Revoke,
  Settings → Budget and approving an external import rewrite this file. When the file was in
  force before the write, the new hash is stored as trusted, so your own rules never ask. That
  covers only what was in force before the write plus the key the write sets. If the write
  makes a refused section valid, so the file now loosens something the card never listed
  (a budget saved over a bad `caps` value exposes the `boundary.network` beside it), the new
  hash is not trusted: the file waits on the card and the workspace drops to the defaults.
- **While the file is not trusted, nothing is saved into it.** Approval cards offer approve and
  deny but not Always allow. An Always allow sent anyway (a card shown before the file changed)
  approves that one call and replies `workspace_config_untrusted`: the rule is not saved.
  Revoke and Settings → Budget are refused with `workspace_config_untrusted`, and an approved
  import lasts for the session only.
- **Only this computer decides.** A phone or another computer that sends the decision gets
  `loopback_only`. A session on another computer shows the card without its buttons.

### 4.9 `stop_check` — the done-check when the model ends a turn (TD-5124)

Local models often stop early, or say they are done when they are not. A done-check runs every
time the model ends an interactive turn, and a failure sends the model back to work.

| Key | Type | Default | Effect |
|---|---|---|---|
| `checks` | list of strings (one string is one check), up to 10 | `[]` | What must hold when the model ends a turn. `$ <command>` runs the command through the shell tool, and it passes when the command exits 0 and no check in front of a pipe failed (`$ npm test \| tail -5` is red when the tests fail, where bash 5 or newer runs it; TD-5608). Anything else is a statement the worker model judges GREEN or RED from the request and the turn's report: the reply that a scheduled job would send, not the sentence before a call. A report may name a file it saved in the project instead of repeating it, unless the check asks for the text (TD-5557). Below the report stands what the app itself saw: the chat's last five commands, tests, builds, linters and type checks first, with how each ended, the end of its output and the files that changed since. Without a test that ran, "every test passes" is RED (TD-5590). Empty means no check. Up to 4000 characters each. |
| `max_retries` | int, 0–20 | `3` | How many times in one turn a failure goes back to the model. `0` checks and shows the result, but never sends the model back. |
| `timeout_secs` | int, 1–3600 | `300` | How long a `$` check may run before it is killed. The shell tool's own 30 seconds is too short for most test suites. |

<!-- verify: workspace -->
```yaml
stop_check:
  checks:
    - "$ uv run pytest -q"
    - "The README documents every new flag"
  max_retries: 2
  timeout_secs: 900
```

What happens when the model ends a turn:

- **Every check runs, the `$` commands first and then the statements, each in order, with your
  `/goal` as the last of its kind.** A `$` check goes
  through the classifier, your policy rules and an approval card like any other shell call, so
  a command the policy does not allow asks first. It shows in the chat as a shell call with its
  output. The check runs as TST Desk, not as an agent decision: it is not added to the decision
  ledger.
- **All pass:** the turn ends as usual, with "Done-check passed" on the reply. A goal that was
  part of the check is met, and cleared.
- **One fails:** the failure (the command's output, start and end kept, up to 2000 characters, or
  the statement that is not true yet) goes back to the model as a user message, and the turn goes
  on. The chat shows "Done-check failed · try 1 of 3" on the reply; the message itself is not a
  chat bubble. When the worker model judged a statement or your goal RED, what the model writes from
  then on is what the next try is judged by, and the message asks for the whole report again, in which a file
  saved in the project only has to be named; the report from
  before counts only while nothing new was written. After `max_retries` tries the next failure ends the turn with
  the failure shown:
  `turn_complete` carries `failed` and `error_code: stop_check_failed`, so `tst run` exits non-zero
  and a scheduled run records a failure. The goal stays set, so your next message picks it up
  again.
- **One cannot be judged:** you declined the command, a policy rule or the allowlist refused it,
  it could not start, or the worker gave no GREEN or RED. If nothing else failed, the turn ends,
  nothing goes back to the model, and the chat says the check could not run.
- **One fails and another cannot be judged:** the failure wins. It goes back to the model (or,
  after `max_retries` tries, ends the turn with `stop_check_failed`) exactly as above; the item
  that could not be judged is shown with a `?` but left out of the message, since the model cannot
  fix it. The next try runs every check again, so a command you declined asks again.
- **Stop** during a check ends the turn, as it does anywhere else.

It does not run in an unattended run, which polls its charter's
`definition_of_done` instead, or in a delegate child. A Grok-engine session has its own loop and
no done-check. Nor does it run on a turn that ends while plan mode (§4.4) is on: planning only
reads and ends in a plan you review, so a check would send the model back to fix what it may not
touch. The goal stays set, and the first turn after plan mode is checked as usual.

**`/goal <statement>` gives one session a goal, checked the same way.** Type it in the composer
of a native-engine session (or send it with `tst run --message`). The statement becomes the task
for that turn, so you do not need a second message, and it joins the workspace's checks as a
statement the worker judges, with the same `max_retries` (3 when the file sets none). A goal that
starts with `$` is a command instead, as a check is (`/goal $ npm test`): it runs through the
shell tool's gate, and a failure sends its output back (TD-5161). The goal
lasts until a check passes with it, `/goal clear` (or `off`, `stop`, `none`, `cancel`, `reset`)
clears it, or another `/goal` replaces it. `/goal` on its own shows the goal and how many checks
have judged it. Neither of those calls the model. Sent while a turn runs (Send now), each of these
takes effect at once (TD-5161), so `/goal clear` ends a goal chase without Stop. A goal is at most
4000 characters, it needs no charter, and it survives a restart.

**A repo's `stop_check` waits for your trust (§4.8).** It runs on its own at every turn end, so it
counts as loosening. Your own `/goal` needs no trust.

### 4.10 `worktree` — a worktree per session (TD-5126)

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `true` | `false` keeps every session and scheduled job in this folder, with no worktree. Read even from a file you have not trusted: turning worktrees off loosens nothing. Settings' `worktree.enabled` (§2) turns them off everywhere. |
| `setup` | string | `""` | A shell command run once in each new worktree, in the folder's copy (`npm ci`, `uv sync`). It runs in the background with secrets stripped from its environment, for up to `worktree.setup_timeout_s`; the session's first turn waits for it. The new chat shows that it is running, and its output's tail if it fails. Applies only from a trusted file (§4.8); trusting the file on the card runs a skipped setup in that chat. |

<!-- verify: workspace -->
```yaml
worktree:
  enabled: true
  setup: "npm ci"
```

`.tst/worktree-include` sits beside this file. It lists, in gitignore syntax, ignored files to
copy from the main checkout into each new worktree:

```text
.env
config/local.json
```

### 4.11 Named workers — `.tst/agents/*.md` (TD-5133)

Each markdown file in `.tst/agents/` (this workspace) or `~/.tstdesk/agents/` (every workspace)
defines one worker that `delegate` can run by name. The frontmatter says what it is; the body is
its own prompt, added after the worker tier's steering. On the same name the file in
`~/.tstdesk/agents/` wins, so a cloned repo cannot replace a worker you wrote.

```markdown
---
name: reviewer            # optional; defaults to the file name
description: Reviews a diff for bugs and missing tests
tools: [fs_read, fs_grep, shell]
tier: brain               # brain, worker (the default) or validator; ~/.tstdesk/agents/ only
preset: openrouter        # optional; that preset's tier instead of the active one; ~/.tstdesk/agents/ only
policy:
  - tool: shell
    args: "git push*"
    effect: never
---
Read the diff, run the tests, and list each bug with its file and line.
```

| Key | Type | Default | Effect |
|---|---|---|---|
| `name` | string | the file name | 1–64 letters, digits, `-` or `_`. What `delegate`'s `agent` and `@name` use. |
| `description` | string | required | Shown to the model in `delegate`'s list, so it knows when to pick this worker. Cut at 300 characters. |
| `tools` | list | read-only: `fs_read`, `fs_list`, `fs_grep`, `web_search`, `web_fetch` | The allow list, a subset of ONE built-in child kind plus `consult`: either the worker kind's (`fs_read`, `fs_list`, `fs_grep`, `fs_write`, `fs_edit`, `shell`) or the research kind's (`fs_read`, `fs_list`, `fs_grep`, `web_search`, `web_fetch`). A list mixing `fs_write`/`fs_edit`/`shell` with `web_search`/`web_fetch` is refused. `consult` is offered only when `consult.tiers` includes the worker's tier. Never `delegate`, a plugin or an MCP tool. |
| `tier` | `brain` / `worker` / `validator` | `worker` | The tier the worker's model calls run on, priced and capped like any call on it. Only a file in `~/.tstdesk/agents/` may name a tier other than `worker`. |
| `preset` | string | the active preset | Take `tier` from this preset. A preset missing from `config.yaml` refuses the call rather than falling back. Only a file in `~/.tstdesk/agents/` may name a preset. |
| `policy` | list of rules | none | Rules like §4.4's, judged beside the workspace policy for this worker's calls only. `effect` must be `ask` or `never`: a worker's policy can only tighten. |

A file that breaks a rule above — an `auto` rule, a tool outside the list, tools from both kinds,
a workspace file naming `tier: brain` or a `preset`, a key TST Desk does not read (`model`, say),
no description — is not loaded, and `delegate` names the reason when the
model asks for it. The trees are read fresh at the start of each turn and again when `delegate`
runs, so a saved edit counts on the next call.

- **The model sees them.** `delegate` lists every loaded worker with its description, and its
  `agent` argument takes one of their names. With no definitions the tool is unchanged.
- **`@name` in a message** points the turn at that worker: the model is told to hand the task to
  it with `delegate`. The approval card and the call are the usual ones.
- **The agent can write the workspace's own**, like a skill or a slash command, and the chat says so
  (§4.1). `~/.tstdesk/agents/` is outside the workspace, so a write there is Class C. They are not
  proposable with `propose_steering_edit`, and the refusal says so.
- **Plan mode** runs only a worker with no `fs_write`, `fs_edit` or `shell`.
- They load from a workspace you have not trusted (§4.8), so a definition can only narrow what a
  built-in delegated child already has: its tools fit inside one child kind, its policy only
  tightens, and a workspace file runs on the worker tier of the active preset. Choosing another
  tier or a preset is for your own `~/.tstdesk/agents/` files.

### 4.12 `hooks` — commands that run at points in a session (TD-5134)

The same block as §2's `hooks`, for this workspace. It applies only once you trust the file
(§4.8): a hook is a command TST Desk runs on its own. Until then, or if the block is invalid,
the workspace's hooks are left out and **More → Hooks** says why. Your own hooks still run.
The block may carry `after_write` too (§2 `hooks.after_write`): a project can ship the formatter
and linter it uses, and they run after yours, on the same writes (TD-5135).

<!-- verify: workspace -->
```yaml
hooks:
  after_tool:
    - command: "ruff check --quiet ."
      tools: ["fs_write", "fs_edit"]
  after_write:
    - name: ruff
      command: "uv run ruff check --fix {files}"
      match: ["*.py"]
      timeout_seconds: 60
```

A `hooks` section that does not validate (an unknown key, a `command` with no program) applies
none of its hooks, and the rest of the file still loads.

### 4.13 `sandbox` — run shell commands under bubblewrap (TD-5138)

Off by default. With `enabled: true`, every interactive `shell` command runs under
[bubblewrap](https://github.com/containers/bubblewrap) (`bwrap`) on Linux. Autonomy runs keep
their Podman container (§2 `autonomy`); this section does not touch them.

**One space per chat (TD-5592).** A chat's commands share one space: a server that one command
starts answers the next at `localhost`. It opens with the first command and ends with the chat, with
its folder or its settings, when TST Desk ends, and at the end of a turn when nothing runs in it.
When it had to be opened anew, the next command's result says so and what stopped. Helpers of a
chat share it, unless they work in a copy of their own.

In the closed-off space:

- **Writes reach only the workspace and the chat's own `/tmp`.** The rest of the filesystem is
  read-only. `/tmp` is a folder of the chat's that lasts until the chat or TST Desk ends.
  `AGENTS.md`, `CLAUDE.md` and `.tst/` are read-only too, so a command cannot edit steering or
  rewrite this file's policy. Each is a mount point inside, so it cannot be renamed away either. A
  guarded name that is missing, or is a symlink, is checked after the command: whatever the
  command put there is moved aside to `<name>.blocked-<time>` (never deleted), a replaced
  symlink is put back, and the result says `blocked:`. A *new* steering file in a subfolder can
  still be written.
- **`.git` is open, but for its settings and hooks.** `git add`, `commit`, `switch`, `merge` and
  `stash` work. `.git/config`, `config.worktree`, `hooks`, `commondir` and the like are read-only,
  so a command cannot plant a hook or `core.fsmonitor` that your next `git status` on the host
  runs, and `.git` cannot be renamed. The same goes for the shared git folder of a linked copy.
  `git config`, `git remote add` and `git submodule` therefore need to run outside. A file of the
  project that git's settings include (`include.path`) is read-only too. A new link that a command
  leaves in `.git` leading out of it is moved aside to `<name>.blocked-<time>` at the top of `.git`
  (and what it replaced is put back where it still exists) after each command, when a background
  command ends, and when the space closes, and the result says `blocked:`. Where the workspace is a
  subfolder of a repository, or a submodule, `.git` stays read-only as a whole.
- **Git outside keeps to the project.** A program in the space could still swap a link into the
  project while git runs outside, and git would write wherever it leads. So once a project had a
  space, everything but the project is read-only for the git that TST Desk runs, and for the git of
  the agent's commands that run outside; a push also writes to a repository on this computer that it
  goes to. Your own git in a terminal runs without those walls, so while a program inside is still
  running, a link it plants in `.git` can still mislead it until that program ends or the space
  closes. What you may notice in the agent's git:
  - `git push` over ssh to a server that is not in `~/.ssh/known_hosts` goes on as your ssh settings
    say, but the server isn't added: connect to it once yourself.
  - A password that a push asked a credential helper for isn't stored. One that is stored is used.
    `credential.helper store` says `fatal: unable to get credential storage lock` at every push over
    https, and the push is done all the same.
  - A hook can read your files and use the network, and can write only in the project, in TST
    Desk's caches and in its own temp folder. One that writes into your home folder fails. A hook
    that lives in the project itself (such as through `core.hooksPath`) stays as it is at a push: a
    command in the space can still edit it, and on a push it can read your keys and use the network
    as in your own terminal.
  - Signing with gpg needs its agent to be running.
  - `git archive -o` or `git format-patch -o` to another folder fails: use `>` instead.
  - A new submodule can't be set up by the agent; those that are there work.
- **Downloads are kept per project.** npm, pip, uv, cargo, go and others get cache folders of
  their own in TST Desk's data folder (`box/`), not your own caches. They go when the project
  has no chat any more.
- **There is no network and no host socket**, but for the websites that `network: allowlist`
  opens. Every namespace is unshared (TCP/IP, loopback and abstract sockets are gone), and a
  seccomp filter refuses `socket(AF_UNIX)` and io_uring, so a command cannot reach a host daemon
  through a socket file either: `/run/docker.sock`, tailscaled, the system D-Bus. `socketpair`
  still works. A server on your computer, such as a database at `localhost:5432`, is not reachable.
  x86_64 and aarch64 only; elsewhere a command that would run in it is refused.
- **A server in there can be opened from here.** When the browser panel, a link in the chat or the
  agent's browser opens `localhost:<port>` and a server of the chat listens there, TST Desk leads
  that port of this computer to it, on `127.0.0.1` and `::1`. If the number is taken here, another
  is used and the agent is told.
- **Keys are unreadable.** `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.local/share/keyrings`,
  `~/.password-store`, `~/.netrc`, `~/.git-credentials`, `~/.config/git/credentials`,
  `~/.config/gh`, `~/.config/gcloud`, `~/.config/tst-secrets`, `~/.config/containers/auth.json`,
  `~/.azure`, `~/.docker`, `~/.kube`, `~/.pypirc`, cargo's and gem's `credentials`, TST Desk's
  data dir (chats, undo and saved answers among it) and your runtime dir (`$XDG_RUNTIME_DIR`: the
  D-Bus socket the Secret Service keychain answers on, and the ssh and gpg agents) are covered and
  cannot be read. `~/.npmrc` is there without its tokens. Variables of the environment TST Desk
  was started with are passed on as before, a token among them too.
- The command's result says `ran in the closed-off space (bwrap, full)` under the exit code: the
  backend, and how strongly it holds here (TD-5294).

**Going outside (TD-5592).** While commands run in there without asking, the shell tool has one more
argument, `outside: true`, for what must leave: another website, another folder, docker, `git
push`. Such a command runs on your computer and goes the way of any other: it asks, waits for the
end of the turn, or runs, as the chat's permissions say. A plain `git push` is taken out by itself.
With `sandbox.default: require` nothing leaves and the argument is not offered.

**How strongly it holds (TD-5294).** TD-5294 tries it for real when the daemon starts,
again whenever Doctor opens, and again after bubblewrap itself fails to start a command. Installing
bubblewrap needs no restart. It reports one of three levels:

- `full`: every promise above holds.
- `partial`: it runs, but one promise does not hold here, and it says which. Today this is a host
  where a command in the closed-off space can make a user namespace of its own that maps root, which can
  undo a read-only bind (Ubuntu's kernel policy refuses that; some distributions allow it).
  Commands still run in it, but `auto_allow` never lets one skip its ask.
- `none`: it cannot run here, and the reason says how to fix that. A command that would
  run in it is refused.

Doctor has a `closed_space` row with the level and every gap. An approval card for a shell command has
one line saying what the command would run in: "Runs in the closed-off space (bwrap, full)", a partial
level with the promises it does not hold, or "Runs on your computer, outside the closed-off space" when the
closed-off space is off for this workspace or the command is excluded.

| Key | Type | Default | Effect |
|---|---|---|---|
| `enabled` | bool | `false` | Run interactive shell commands in the closed-off space. On a host without `bwrap`, or off Linux, a command that would run in it is refused, never run on the host. |
| `auto_allow` | bool | `false` | In the closed-off space, a command that would otherwise ask runs without asking. Only the default ask of a Class A or B call: an `ask` rule of your own still asks, what no wall holds still asks (deleting the whole project, `git clean`, a file in the project that runs something outside later, such as `.envrc`, or that steers the agent from a subfolder, such as `docs/AGENTS.md`), a `never` rule still refuses, a hook can still ask, and a line policy cannot split with confidence (§4.4) still asks. A repo-shipped file that sets it waits for your trust (§4.8). |
| `exclude` | list of globs | `[]` | Commands matching one run outside the closed-off space, on the host, through the normal gate (so they ask as usual). Matched against each command of the line the way `ask` and `never` rules are, so `docker *` also catches `cd x && sudo docker build .`. A script that only stands in the line (`ssh host '…'`, `echo '…' \| bash`) isn't read for it. |
| `network` | `deny` \| `allowlist` | `deny` | What a command in the closed-off space may reach (TD-5306). `deny`: nothing; every namespace is unshared. `allowlist`: only the websites of `closed_space.websites` and the hosts on the workspace's `boundary.network`, through a proxy of its own. A bare host allows ports 80 and 443; `host:port` allows that port; an IP address only when listed. The command gets `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` (and lower case) pointing at `127.0.0.1:3128` inside the space, which nothing outside it can reach; a tool that ignores them has no route at all. The proxy refuses a name that resolves to this computer, a link-local address or one of its own addresses. Every connection, allowed or refused, is a row in the audit database's `network_egress` table with the tool call. A refused host answers 403, and the command's result names it. SSH (`git@…`) and tools that ignore proxy variables cannot connect. Unset follows the user-level `sandbox.network`. A repo-shipped `allowlist` waits for your trust (§4.8). |
| `hidden_paths` | list of paths | `[]` | More files or folders to make unreadable inside, on top of the list above. `~` is expanded. |

<!-- verify: workspace -->
```yaml
sandbox:
  enabled: true
  auto_allow: true
  exclude:
    - "docker *"
    - "git push*"
    - "npm install*"
  hidden_paths:
    - "~/.config/my-tool/token"
```

If the config changes between the approval gate and the run, so that a command allowed to run
unasked would no longer run in the closed-off space, the shell tool refuses it rather than running it on the
host; running it again asks.

A background job (`background: true`, or a command that outlives its time, TD-5137) runs in the closed-off space under the same rule. Its guard check runs when the job ends, and
any `blocked:` note goes to the job's output. A background job keeps the space open between turns.

---

## 5. `.tst/memory/` — what the agent remembers

Lives at `<workspace>/.tst/memory/`. Opening a workspace (or starting a session in one that
never had the directory) plants three commented templates. A second open does not overwrite
files you already have.

```
<workspace>/.tst/memory/
  MEMORY.md              ← the index; durable facts about this project
  decisions.md           ← why things are the way they are
  gotchas.md             ← things that bit us
  <topic>.md             ← allowed; distill or you create these, the scaffold does not
```

These files are the product, not runtime state. They are git-tracked on purpose — a bad memory
is one `git revert` away, once distill starts committing them. They are not steering: the
instruction stack never reads this directory. Standing rules stay in `AGENTS.md` and
`.tst/rules/`. The agent may write `.tst/memory/**` (Class A); it may never write
`AGENTS.md`, `CLAUDE.md`, or `.tst/rules/**`. See [`steering.md`](steering.md).

The templates are HTML comments so a freshly opened workspace has no facts a later loader
could treat as memory. Replace the comments with real notes, or leave them for distill.

At the first brain turn the heading-match loader includes `MEMORY.md` (when that file
exists) and any other `.tst/memory/*.md` whose heading tokens overlap the user task.
No embeddings required. When the embeddings sidecar answers, topic files are ranked
by similarity, `MEMORY.md` stays, and heading-match is the tie-break and the
fallback. An empty or missing directory loads nothing and the prompt keeps the
memory placeholder.

A file at `memory.max_lines` (default 200, see §4.8) is distilled, not appended forever. The
agent tools refuse a write that would go over, or that would replace a file already at the cap.

Distill runs when a chat has had no new turn for half an hour, and when you end it from the
palette; quitting asks no model for anything. What it proposes waits in the chat until you accept
or reject it, also after a restart. Accepted notes are written to the project, also from a chat
in a worktree, and are used from then on even if you have not trusted the folder yet: that one
file, as you accepted it. The runs of scheduled jobs and autonomy runs are not distilled on their
own. It runs on the model entry the chat is on at that
moment (TD-5259), so its conversation goes only to the server it was already going to. A chat
whose entry has since been removed is distilled only by an entry whose models, backups
included, are all on this computer: the active one if it is, else the first such entry, else
not at all (TD-5303). A chat on the Grok engine uses the active entry, or the first with a
model.

---

## 6. When a config is wrong

Every loader fails loudly and names the offending key. Nothing falls back to a "safe" default on
a malformed file — a config error stops the load rather than running you on settings you did not
write.

| Mistake | What you get |
|---|---|
| Invalid YAML | `Invalid YAML in <path>: <parser message with line and column>` |
| Top level is not a mapping | `<path> must contain a mapping at the top level` |
| `active_preset` names a preset that is not declared | `active_preset 'x' not found in presets [...]` |
| A tier is missing from a preset | `presets.<name>.<tier>: Field required` |
| A price is negative, or a window is zero | The key, and the constraint it broke |
| Off-box tier with no `slug` | The message in §3.4, naming the endpoint |
| `network` is any string but `deny` | The message in §4.7 |
| A misspelled key | In a section that guards something (§1), the key's name. Elsewhere **nothing**: it is ignored and the default applies. |

Model configuration errors surface at load, which means at daemon start. Workspace boundary
errors surface when the workspace opens; on *resume* specifically, an invalid file is logged and
the previous caps are kept rather than dropping the wall.

---

## 7. How this document is kept honest

`core/tests/test_docs_config_reference.py` runs on every suite run and enforces four things:

1. Every YAML example here is loaded through the real loader — `load_config` for model examples,
   the workspace loaders for `.tst/config.yaml` examples — and must validate. Examples shown as
   mistakes must actually be rejected.
2. Every key used in an example must exist in the schema. Most unknown keys are ignored at load, so
   without this check a stale example would keep passing while documenting nothing.
3. Every field of every configuration model must appear in this document. Adding a key to the
   schema fails the suite until it is documented here.
4. No slug from the shipped `config.yaml` may appear in this text, so §3.1's advice cannot decay
   into a stale list.
