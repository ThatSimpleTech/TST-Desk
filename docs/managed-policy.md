# A managed policy file

An organisation can pin settings, limit what TST Desk may use, and set how it
updates, with one file per computer. MDM, Intune, Jamf and Group Policy can all
deploy a file, so the format is the same on every OS. There is no server and no
account: the file is all there is.

## Where it lives

| OS | Path |
|---|---|
| Linux | `/etc/tst-desk/policy.yaml` |
| macOS | `/Library/Application Support/TST Desk/policy.yaml` |
| Windows | `%ProgramData%\TST Desk\policy.yaml` (the machine's ProgramData folder, as Windows records it; the environment variable is not read) |

## When it is used

TST Desk reads the file only when an administrator controls it:

- **Linux and macOS:** owned by root, not writable by its group or by others,
  and not writable by the person using TST Desk. A link to it must be owned by
  root too.
- **Windows:** owned by SYSTEM, the Administrators group or TrustedInstaller,
  and the person cannot write it, change its attributes, permissions or owner,
  or delete it.

A file that fails this is **ignored**, as if it were not there, and Doctor's
`policy` row says why. A "managed" file the person can edit manages nothing.

The file stops changes made through TST Desk. It is not a sandbox against a
person who can run other software as themselves.

## What it can say

```yaml
lock:
  sandbox.default: require       # any config.yaml key, dotted
  shell.read_only.enabled: false
  remote.bind: ""                # remote attach stays off
  policy.skip_all: false         # "Skip all approvals" stays off
  audit.key_store: keychain      # the audit key stays in the OS keychain
allow:
  model_hosts: [api.openai.com, models.example.org]
  mcp_servers: [github, "npx -y @modelcontextprotocol/server-filesystem"]
  workspace_roots: [/srv/projects, ~/work]
updates:
  automatic: false
  channel_pin: "0.5"             # quoted: only 0.5.x releases
```

Every section, and every key in `allow` and `updates`, may be left out.
The file is one YAML document with no explicit tags (`!!bool` and the like),
and its top level is plain `lock:`, `allow:` and `updates:` lines, written
from the start of a line (not quoted, not in braces).
The updater reads only two parts of it, and so that it and TST Desk always
agree, both read those parts line by line rather than as YAML:

- `updates:` is written as indented lines, as above (not `updates: {...}`).
  `automatic` is `true` or `false` (or `yes`/`no`, `on`/`off`), not a
  number, and `channel_pin` is quoted.
- A `network.proxy` or `network.ca_file` lock is written as its own line
  under `lock:` (`network.proxy: "http://proxy.example:8080"`), or as
  `network:` with `proxy:` / `ca_file:` lines under it, each value on its
  own line. An empty value or `null` pins it to none. Write a Windows path
  in single quotes (`'C:\corp\ca.pem'`): a backslash in double quotes is a
  YAML escape. TST Desk and the updater both use these over
  `config.yaml`, even when something else in the file cannot be read.

Written any other way, the `updates:` block stops updates (no background
check, and "Check for updates" says why), and a network lock makes the file
unreadable.

- **`lock:`** pins config keys to a value. The value applies over the
  person's `config.yaml` every time it loads; their file is never changed.
  Doctor names each key whose value in their file the policy replaced. Every
  control for a pinned key in Settings is disabled and says "Managed by your
  organisation" with the file's path, and the daemon refuses a change to one
  however it arrives. A Settings panel that saves a whole section (Judgments,
  for one) is refused when any key in it is pinned. A lock may be written as
  a section (`remote: {bind: ""}`); it pins the keys it names and leaves the
  section's others alone. A key whose value is a map, such as an MCP
  server's `env`, is pinned whole, exactly as written. A key inside a named entry can be pinned too
  (`presets.<name>.brain_every_message`). Pinning `active_preset` needs that
  model to be on the computer; it cannot then be removed, and "Add a model"
  is refused (it makes the new one the default). A copy made with Duplicate
  is allowed, since it does not become the default. `audit.key_store` locks
  where the audit log's integrity key is kept: `keychain` keeps a person from
  moving it into the data folder, and `data_folder` sets it for computers
  with no secret service (`docs/configuration.md`, `audit`). It is read when
  TST Desk starts, so a changed lock applies at the next start.
  `policy.skip_all` is the one key
  that is not in `config.yaml`: it pins the "Skip all approvals" switch. A
  lock that names a key this version does not know, pins a value the key
  does not take, or does not fit this computer's `config.yaml` (a key of a
  model it does not have) makes the file unreadable (below).
- **`allow:`** limits what may be used. A list that is left out restricts
  nothing; an empty list allows nothing.
  - `model_hosts`: the host names a model's address may use, exactly
    (no wildcards, no scheme or path). A model on this computer is allowed
    only if `localhost` or `127.0.0.1` is listed. No chat turn, key test,
    model card or "Find models" request reaches any other host. Other
    services that send to a model are covered too: embeddings, hold to talk,
    voice input's transcription and the desktop click checker on a host not
    listed are turned off (voice input falls back to the computer's own
    dictation), TypeSafe judgments use the worker model instead, and Doctor
    says so. The Grok engine sends chats to its own service, which cannot be
    checked against the list, so it does not run while `model_hosts` is set,
    including a Grok chat saved before. Web search, connectors and email are
    not model addresses, so this list leaves them alone.
  - `mcp_servers`: a server may start when its full command line (as
    `npx -y @acme/mcp`) or its URL is listed. Its id is not enough, since
    the person names it. Others show as not allowed and never start;
    Settings cannot add or import one.
  - `workspace_roots`: a chat may start, move or run a turn only in one of
    these folders or below. Links are followed first, so a link that leads
    outside is refused. A chat saved in another folder stays readable, and
    can be renamed, archived or deleted, but nothing runs in it.
- **`updates:`** a mapping, or left out (`updates: false` is a mistake that
  makes the file unreadable). `automatic` turns the background update check on or off;
  the switch in Settings follows it and cannot be changed. `channel_pin`
  keeps the computer on one release line: a newer release on another line is
  not offered.

## The audit key store

Locking `audit.key_store` decides where the audit log's integrity key is
kept; these four rules decide what each choice can and cannot do
(`docs/configuration.md`, `audit`; B as the manager replaced it in TD-5420's
review round 4):

- **A.** `audit.key_store: data_folder` is ignored when the OS keychain already
  holds this folder's key or its chain-begun record, or the folder records that
  the keychain keyed it, and Doctor says so; it applies only to folders the
  keychain has never keyed.
- **B.** Switching from `data_folder` to `keychain`, the log the folder key
  signed is checked once with that key, set aside as
  `audit.db.folder-key-<stamp>` with the result in its note, and a new log
  begins with a new keychain key.
- **C.** "Not verified" exports cover only rows written inside a recorded
  outage window; an unsigned row outside every window is a break, and the
  export refuses.
- **D.** A locked or timed-out keychain never makes `audit.key`: rows are
  written unsigned during the outage, and `audit.key` is made only on a
  computer with no keychain helper, or with `data_folder`.

So a `data_folder` lock on a computer whose keychain already keyed a data
folder leaves that folder's key in the keychain.

## When it cannot be read

A file that is used but does not parse, has a key this version does not
know, or pins a value a key does not take, **fails closed**:

- the window still opens, with a banner naming the file and the line;
- the shell runs nothing without asking, the sandbox is required with no
  network, remote attach is off, and every tool asks for approval;
- no model host, MCP server or folder is allowed, so no chat can run;
- updates follow the file's `updates:` lines, which both TST Desk and the
  updater still read; if those lines cannot be read either, nothing
  updates: the background check is off, and "Check for updates" says why
  instead of checking or installing;
- chats and their files stay readable.

Doctor's `policy` row shows what the file pins and allows, why it was
ignored, or where it failed, with the fix.
