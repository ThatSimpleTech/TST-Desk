# Admin and security guide

For the person who installs, manages and secures TST Desk on an organisation's computers. It
says what the app needs, how to install and remove it without a person clicking through, where
it keeps its files, and which settings to pin. Long reference material stays where it is
written: every config key is in [configuration.md](configuration.md), the policy file in
[managed-policy.md](managed-policy.md), and how the pieces fit together in
[architecture.md](architecture.md).

TST Desk has no server and no account. Everything below happens on the computer itself.

---

## 1. OS matrix and prerequisites

Every release (the README's [Install](../README.md#install) links it) is built by `release.yml`
from the five desktop legs of `package.yml`, and publishes every file those legs build with a
`SHA256SUMS.txt`.

| Platform | Files on the release | Built on | Minimum OS |
|---|---|---|---|
| macOS, Apple silicon | `TST.Desk_<version>_aarch64.dmg` | GitHub `macos-latest` | Not documented yet. |
| macOS, Intel | `TST.Desk_<version>_x64.dmg` | GitHub `macos-15-intel` | Not documented yet. |
| Linux, x86_64 | `TST.Desk_<version>_amd64.AppImage`, `TST.Desk_<version>_amd64.deb` | Ubuntu 22.04 | glibc 2.35 or newer: the build fails if any shipped binary needs a newer C library. |
| Linux, ARM64 | `TST.Desk_<version>_aarch64.AppImage`, `TST.Desk_<version>_arm64.deb` | Ubuntu 22.04 (ARM) | glibc 2.35 or newer, as above. |
| Windows, x64 | `TST.Desk_<version>_x64_en-US.msi`, and an NSIS `…-setup.exe` | GitHub `windows-latest` | Not documented yet. |
| Android (optional) | `.apk`, built by hand and added to the release | — | Not documented yet. |

The Android app is a viewer for sessions on your own computer, and both devices need
Tailscale ([android/README.md](../android/README.md)).

Release builds are **not code-signed or notarized** ([signing.md](signing.md)). macOS
Gatekeeper and Windows SmartScreen warn on first launch; the README's
[Installing an unsigned build](../README.md#installing-an-unsigned-build) has the one-time
click-through. Check each download against `SHA256SUMS.txt` before you deploy it.

**What each computer needs:**

- **A model.** No model ships. A model server on the computer (no key) or a hosted
  OpenAI-compatible API (its key goes in the OS keychain) — see [models.md](models.md).
- **Linux: a keychain.** API keys go through `secret-tool`. Install `libsecret-tools` and have
  a Secret Service running (GNOME Keyring, KWallet or the desktop's equivalent). Without it the
  app still starts and runs a keyless local model; saving a key fails with "install
  libsecret-tools" ([linux.md §2](linux.md#2-keychain)).
- **Linux: the shell sandbox** uses bubblewrap (`bwrap`), on x86_64 and aarch64 only
  ([configuration.md §4.13](configuration.md#413-sandbox--run-shell-commands-under-bubblewrap-td-5138)).
  It is off by default.
- **Linux: desktop computer use** works on an X11 session only. A Wayland session is refused
  ([linux.md §4](linux.md#4-computer-use)).
- **macOS: desktop computer use** asks for Screen Recording and Accessibility the first time.
  Windows has no such grant ([windows.md §7](windows.md#7-computer-use-integrity)).
- **Browser tools** need Playwright installed and `computer_use.browser: playwright`.
- **Unattended (autonomy) runs** use a container runtime, Podman by default
  (`autonomy.runtime`).
- **Chat search** needs SQLite 3.35 or later; on an older library the search box says search is
  unavailable ([configuration.md `session`](configuration.md#session)).

The packaged app bundles the daemon (`tstd`), not the `tst` command line. The `tst` commands in
this guide (`tst support-bundle`, `tst audit export`, `tst drain`) run from a source checkout as
`cd core && uv run tst …` ([README, Development](../README.md#development)).

---

## 2. Silent install, per package

| Package | Unattended install | Notes |
|---|---|---|
| `.dmg` | The in-app updater installs a disk image this way: `hdiutil attach -nobrowse -readonly -mountpoint <dir> <file>.dmg`, then `ditto "<dir>/TST Desk.app" "/Applications/TST Desk.app"`, then `hdiutil detach <dir>`. It also clears the download quarantine: `xattr -dr com.apple.quarantine "/Applications/TST Desk.app"`. | No `.pkg` is built. |
| `.AppImage` | Copy the file where it should live and `chmod +x` it. Nothing is installed. | The updater can replace it only when the person can write its folder (see §6). |
| `.deb` | `sudo apt install ./<file>.deb` (the README's command). It installs `/usr/bin/tst-desk` and `/usr/bin/tstd`. | The project's own clean-machine test uses `dpkg -i` then `apt-get install -f` ([linux.md §8](linux.md#8-clean-guest-smoke)). |
| `.msi` | The in-app updater runs `msiexec /i <file>.msi /passive /norestart` (a progress bar, no questions). | A fully quiet `/qn` install, an install folder of your choice and other MSI properties are not documented or tested by the project yet. CI only unpacks the MSI with an administrative image (`msiexec /a <file>.msi /qn TARGETDIR=<dir>`), which registers nothing and is not an install. |
| NSIS `…-setup.exe` | `<file>-setup.exe /S /D=<folder>`, with `/D` last and unquoted. CI installs it this way. | The in-app updater on Windows always downloads the `.msi`, whichever package was installed. |

The project documents no install-time options for settings or keys. Settings go in the person's
`config.yaml` (created on first run) and in the machine policy file (§6); keys go in the OS
keychain.

---

## 3. Where everything lives

### Per OS

| What | Linux / BSD | macOS | Windows |
|---|---|---|---|
| The app | AppImage: wherever you put it. `.deb`: `/usr/bin/tst-desk` and `/usr/bin/tstd` | `/Applications/TST Desk.app` | The updater looks for `tst-desk.exe` in `%ProgramFiles%\TST Desk\`, `%ProgramFiles(x86)%\TST Desk\` or `%LOCALAPPDATA%\TST Desk\`; `tstd.exe` sits beside it |
| Data folder | `$XDG_DATA_HOME/tst-desk`, else `~/.local/share/tst-desk` | `~/Library/Application Support/com.thatsimpletech.tstdesk` | `%APPDATA%\com.thatsimpletech.tstdesk` (`<home>\AppData\Roaming\…` when `APPDATA` is unset) |
| The person's settings | `config.yaml` in the data folder | same | same |
| Logs | `logs/` in the data folder | same | same |
| Machine policy file | `/etc/tst-desk/policy.yaml` | `/Library/Application Support/TST Desk/policy.yaml` | `%ProgramData%\TST Desk\policy.yaml` (the known ProgramData folder; the variable is not read) |
| API keys and audit key | Secret Service, attribute `service` = `com.thatsimpletech.tstdesk` | Keychain, service `com.thatsimpletech.tstdesk` | Credential Manager, target `com.thatsimpletech.tstdesk:<account>` |
| Bundle made from `network.ca_file` | `$XDG_CACHE_HOME/tst-desk`, else `~/.cache/tst-desk` | `~/Library/Caches/TST Desk` | `%LOCALAPPDATA%\TST Desk\Cache` |
| Named workers | `~/.tstdesk/agents/*.md` | same | same |
| Computer-use stop file | `~/.tst-cu-mcp/STOP` unless `killswitch.stop_file` or `TST_CU_MCP_STOP_FILE` says otherwise | same | same |

On Linux the folder leaf is `tst-desk`, not the app identifier. A leftover
`~/.local/share/com.thatsimpletech.tstdesk` from an older build is renamed once; if both exist,
`tst-desk` is used and the leftover is left alone ([linux.md §1](linux.md#1-data-directory)).

`tstd --data-dir <dir>` (and `tst --data-dir <dir>`) moves the whole data folder, `config.yaml`
included. The OS keychain does not move. There is no environment variable for the path.

Each workspace also has its own `.tst/` folder (wall, approvals, memory, named workers) inside
the project ([configuration.md §4](configuration.md#4-tstconfigyaml--the-workspace-wall)).

### Inside the data folder

| Name | What it is |
|---|---|
| `config.yaml` | The person's settings, copied from the packaged seed on first run and never overwritten by an upgrade. |
| `sessions.json`, `sessions/<id>/` | The chat list, and each chat's event log (`events.jsonl`) and files. Each save keeps a `.bak`. |
| `session_index.db` | The chat search index. It can be deleted; it is rebuilt from the chat logs. |
| `audit.db` (with `-wal`, `-shm`) | The tamper-evident audit log. A copy that was set aside keeps its `audit.db.<reason>-<stamp>` name and is never deleted. |
| `audit.key`, `audit.chain-begun` | Only on a computer whose keychain cannot be used: the audit integrity key and the chain's start record. |
| `audit.jsonl`, `audit.jsonl.1` | Only with `audit.forward: jsonl` (§8). |
| `data_version.json` | The version and data format that last ran on the folder ([upgrade-rollback.md](upgrade-rollback.md)). |
| `update.yaml` | `automatic: true` or `false`: the person's **Check online in the background** switch. |
| `port.json` | The loopback port and its auth token, while the daemon runs. |
| `remote-token`, `remote-attach.yaml`, `remote-devices.yaml`, `device-trust.yaml`, `phone-permissions.yaml`, `computers.yaml`, `machine-id` | Remote attach, paired phones and paired computers. |
| `scheduler/jobs.json` | Scheduled jobs. |
| `logs/` | `tstd.log`, `tstd.stderr.log`, `host.log` (§8). |
| `exports/` | Audit and usage exports, and support bundles. |
| `updates/` | The updater's download area (`stage/`) and its install log (`apply.log`). |
| `browser-profile/` | The browser tools' profile. |

**Permissions.** On Linux and macOS, `sessions.json`, `port.json`, `remote-token`, `audit.db`
with its WAL and SHM, `session_index.db`, audit exports, support bundles, `tstd.log` and
`tstd.stderr.log` are owner-only (0600). On Windows those modes do nothing: the folder's own
permissions protect the files, and any local Administrator can read the port file's token
([windows.md §3](windows.md#3-file-permissions)).

---

## 4. Backup

1. Quit TST Desk (**Quit TST Desk**, not the close button: closing only hides the window and
   `tstd` keeps running).
2. Copy the whole data folder (§3).

What a copy of the data folder does **not** hold:

- **API keys.** They are in the OS keychain. Back them up with the keychain, or enter them
  again after a restore.
- **The audit log's integrity key**, when the keychain holds it. Its keychain account is named
  after the data folder's path (`audit-integrity-key-<first 16 hex of SHA-256 of the folder's
  absolute path>`). Restored to another path or another computer, the rows are still readable,
  but Doctor's `audit` row reports rows it cannot check because their key is not there
  ([configuration.md](configuration.md#the-audit-logs-integrity-key-no-setting)).
- **The machine policy file**, the workspaces' `.tst/` folders and `~/.tstdesk/agents/`.

When the keychain could not be used, the key is `audit.key` in the data folder, so anyone who
can read a backup of the folder has the key. Doctor warns "integrity key not in the OS keychain"
in that case.

**Going back a version.** A folder a newer TST Desk wrote opens read-only in an older one.
**Settings → About → Continue with a backup…** copies the folder to
`<folder>.backup-<newer version>-<date>`, checks the copy, and only then lets the older version
write. Rolling back from that copy is in [upgrade-rollback.md](upgrade-rollback.md).

---

## 5. Uninstall and full removal

**Remove the app:**

- **macOS:** quit TST Desk and delete `/Applications/TST Desk.app`.
- **AppImage:** quit TST Desk and delete the file.
- **`.deb`:** `sudo apt remove tst-desk` (`dpkg -S /usr/bin/tst-desk` shows the package
  name).
- **Windows (`.msi` or NSIS):** uninstall from Windows' installed-apps list. Silent uninstall
  switches are not documented or tested by the project yet.

Removing the app leaves the person's data, keys and the policy file in place.

**Full removal**, after the app is gone:

1. Delete the data folder (§3). This removes chats, settings, the audit log and its exports,
   logs and support bundles.
2. Delete the cache folder that holds the `network.ca_file` bundle (§3).
3. Delete the keychain items:
   - **Linux:** every item with attribute `service` = `com.thatsimpletech.tstdesk` (labelled
     `TST Desk <account>`). TST Desk removes one with
     `secret-tool clear service com.thatsimpletech.tstdesk account <account>`.
   - **macOS:** every Keychain item with service `com.thatsimpletech.tstdesk`; TST Desk removes
     one with `security delete-generic-password -a <account> -s com.thatsimpletech.tstdesk`.
   - **Windows:** every Credential Manager entry whose name starts with
     `com.thatsimpletech.tstdesk:`.

   They include the audit log's `audit-integrity-key-…` and `audit-chain-begun-…` accounts.
4. If you deployed one, delete the machine policy file (§3).
5. Optionally, `~/.tstdesk/agents/`, `~/.tst-cu-mcp/` and the `.tst/` folders in projects.
   These are the person's own files and may be shared with a team in git.

On Linux, also delete `~/.local/share/com.thatsimpletech.tstdesk` if an older build left it.

---

## 6. Update control and the policy file

### How updates work

A packaged app checks GitHub releases for a newer `tstdesk-v*` tag about 8 seconds after it
opens and every four hours after that. **Check for Updates…** in the app menu (File menu on
Windows and Linux) and **Check for updates** in the command palette do the same on demand. The
request carries no account and no install identifier.

A download is installed only if it matches `SHA256SUMS.txt` on the same release. How it
installs depends on the package:

| Package | What **Restart to update** does |
|---|---|
| `.dmg` | Replaces `TST Desk.app` in place, if the person can write its folder; otherwise it opens the downloaded installer. |
| AppImage | Replaces the AppImage in place, if the person can write its folder; otherwise it opens the download. |
| `.deb` | Opens the download in the system installer. |
| `.msi` (and NSIS installs) | Quits, then runs `msiexec /i <file>.msi /passive /norestart`. |
| Run from a source checkout | Reports the release; never replaces itself. |

Downloads are staged in `updates/stage/` in the data folder, and the installer's output is
appended to `updates/apply.log`. The updater reaches only `api.github.com`, `github.com` and
GitHub's asset hosts (`release-assets.githubusercontent.com`,
`objects.githubusercontent.com`, `github-releases.githubusercontent.com`), over HTTPS on port
443. Allow those through a firewall if updates should work.

**The person's switch.** **Settings → About → Check online in the background** writes
`automatic` to `update.yaml` in the data folder (on when the file is missing). It is the one
switch for the app's own background calls: the release check and the daily model price refresh
(`model_refresh`).

**Rolling out yourself.** If you deploy new versions with your own tools, let open turns finish
first: `tst drain --timeout 120` waits for them and then holds new ones off, then quit TST Desk
and replace the app ([linux.md, Restarting for a deploy](linux.md#restarting-for-a-deploy)).
Launching a new build while the old one runs only raises the old window.

### The policy file

One `policy.yaml` per computer pins settings, limits what may be used, and sets updates. MDM,
Intune, Jamf and Group Policy can all deploy a file; the format is the same on every OS. The
full reference is [managed-policy.md](managed-policy.md); in short:

- **Where:** the paths in §3.
- **When it counts:** on Linux and macOS, owned by root, not writable by its group, others or
  the person (`sudo chown root <file>` and `sudo chmod 644 <file>` meet this; a link to it must
  be root's too). On Windows, owned by SYSTEM, Administrators or TrustedInstaller, and the
  person cannot write it, change its attributes, permissions or owner, or delete it. Any other
  file is **ignored**, and Doctor's `policy` row says why.
- **`lock:`** pins any `config.yaml` key (dotted) to a value, plus `policy.skip_all` for the
  "Skip all approvals" switch. Pinned controls in Settings say "Managed by your organisation"
  with the file's path, and the daemon refuses a change however it arrives.
- **`allow:`** `model_hosts`, `mcp_servers` and `workspace_roots`. A list left out restricts
  nothing; an empty list allows nothing.
- **`updates:`** `automatic` (`true` or `false`) turns the background release check on or off,
  and the person's switch follows it and cannot be changed. `channel_pin` (quoted, such as
  `"0.5"` or `"0.5.x"`) keeps the computer on one release line: a release on another line is
  not offered or installed. `channel_pin` takes a release line, not an exact version.
- **A file that does not parse fails closed:** the window opens with a banner naming the file
  and line, the app runs at its most restrictive (no model host, MCP server or folder is
  allowed, so no chat can run), and chats stay readable.

Write `updates:` and any `network.proxy` / `network.ca_file` lock in the line-by-line form
[managed-policy.md](managed-policy.md#what-it-can-say) shows: the updater reads those parts
line by line, not as YAML.

`updates.automatic` controls the release check only. The daemon's model price refresh follows
the person's switch and its own key, so to stop it from the policy file, lock
`model_refresh.auto: false`.

There is no key that turns off the manual **Check for updates**. With `automatic: false` it
still works, within `channel_pin` if one is set.

---

## 7. Proxy and TLS

The daemon and the updater both trust the operating system's certificate store (the macOS
keychain, the Windows certificate store, the system bundle on Linux) as well as their own
built-in list. A TLS-inspecting proxy whose root your organisation has already installed works
with no setting. Two keys in `config.yaml` cover the rest
([configuration.md `network`](configuration.md#network)):

| Key | Use it when |
|---|---|
| `network.ca_file` | Your organisation's root is not in the OS store. A PEM bundle trusted as well as the OS store, by the daemon and the updater. |
| `network.proxy` | A GUI-launched app does not see the proxy your shell uses. An `http://` or `https://` URL for model providers, web search, hosted MCP servers and the updater. It may not hold a user name or password; a proxy that needs one goes in `HTTPS_PROXY`. |

Without `network.proxy`, the daemon takes `HTTPS_PROXY` / `HTTP_PROXY` or, on macOS and Windows,
the system proxy; **the updater takes `HTTPS_PROXY` / `HTTP_PROXY` only**. A model on this
computer, a paired computer on the tailnet and `web_fetch` never go through the proxy. One MCP
server can stay direct with `use_proxy: false` in its entry.

To set them for everyone, lock them in the policy file, each on its own line:

```yaml
lock:
  network.proxy: "http://proxy.example:8080"
  network.ca_file: '/etc/ssl/certs/corp-root.pem'
```

Write a Windows path in single quotes (`'C:\corp\ca.pem'`). `SSL_CERT_FILE` still works when the
daemon is started from a shell; `network.ca_file` is the way that also reaches the desktop app.

**Checking it.** Doctor makes one TLS request to each hosted model host (up to six) and names a
certificate that is not trusted, or a host that could not be reached. A `ca_file` that is
missing or not PEM is not used, and Doctor says why.

---

## 8. Logs and the support bundle

### Logs

All in `logs/` in the data folder:

| File | Written by | Rotation |
|---|---|---|
| `tstd.log` | The daemon, one JSON object per line | At 10 MiB, five old files kept |
| `tstd.stderr.log` | The daemon's raw error output (crashes before its logger starts) | At 5 MiB, one `.1` kept |
| `host.log` | The app window's host, release builds only: start, spawn, attach, restart, quit | At 5 MiB, one dated archive kept |

`tstd --log-level` sets the daemon's level (default `INFO`). Every line passes the secret
redactor; URL query strings are cut, and the hosts a request went to are written as a class
(`local`, `lan`, `tailnet`, `internet`), not a name. Files written by an older build are cleaned
again when the daemon starts.

### Doctor

**Run doctor** (the stethoscope button in the window, or the command palette) checks the daemon,
keys, providers, the policy file, the audit chain, TLS, the sandbox and more. Each failed row
says how to fix it.

### The audit log

`audit.db` records tool calls, decisions, approvals, judgments, hook runs, network egress and
model calls in a hash chain signed with a key in the OS keychain. **Settings → Audit** shows and
filters it, and exports CSV or JSONL with the chain check in the header; `tst audit export`
does the same from a source checkout
([configuration.md](configuration.md#the-audit-view-and-its-export-no-setting)).

To hand the audit log to a log collector already on the computer, set `audit.forward` (no
server; nothing is sent over the network):

| Value | Effect |
|---|---|
| `off` (default) | Nothing is forwarded. |
| `jsonl` | Each committed row, redacted, with its chain hashes, is appended to `audit.jsonl` in the data folder (0600, rotated at 10 MiB to `audit.jsonl.1`). |
| `oslog` | Each row goes to this computer's own log: the syslog socket on Linux (`journalctl -t tst-desk-audit`) and macOS, the Application event log on Windows (source `TST Desk`). |

The OS log is read by more people than the data folder (on Linux, the `adm` and
`systemd-journal` groups; on Windows, normally any local user), and on macOS it refuses most
rows over 2 KiB. `jsonl` keeps every row whole. Details are in
[configuration.md `audit`](configuration.md#audit).

### The support bundle

**Settings → About → Save a support bundle…** or `tst support-bundle` (from a source checkout)
builds a zip for whoever helps the person, and lists every file in it, with its size, before
anything is saved. The command asks before saving; `--yes` saves without asking, and
`--output <file>` also copies the zip there.

It holds: the Doctor report (no device named, the open workspace only as "the open workspace"),
versions, `config.yaml` as Settings shows it with secrets hidden, the policy file, the last
1,000 lines of `tstd.log` and `tstd.stderr.log` scrubbed again, `data_version.json`, the audit
chain's status, and the data folder's file names and sizes. It never holds chats, the audit
log, keys or memory. It is saved owner-only (0600) in `exports/` in the data folder as
`support-bundle-<time>-<random>.zip`.

---

## 9. Hardening checklist

Each item is a setting you can choose; none is on by default unless it says so. `lock:`,
`allow:` and `updates:` go in the machine policy file (§6).

- [ ] **Deploy the policy file** with the right owner, then check Doctor's `policy` row on one
      computer: a file with the wrong owner or permissions is ignored.
- [ ] **Keep "Skip all approvals" off:** `lock: policy.skip_all: false`.
- [ ] **Keep remote attach off:** `lock: remote.bind: ""` (it is off by default; the daemon
      listens on `127.0.0.1` only).
- [ ] **Limit model servers:** `allow: model_hosts: [...]`, exact host names. List `localhost`
      or `127.0.0.1` to allow a model on the computer. While it is set, the Grok engine does not
      run.
- [ ] **Limit MCP servers:** `allow: mcp_servers: [...]`, each a full command line or URL.
- [ ] **Limit folders:** `allow: workspace_roots: [...]`.
- [ ] **Make every shell command ask:** `lock: shell.read_only.enabled: false` (by default 16
      read-only commands run without asking).
- [ ] **Linux: require the shell sandbox:** `lock: sandbox.default: require`. Off Linux, `on`
      and `require` refuse every sandboxed command, so this stops interactive shell commands
      there.
- [ ] **Decide how updates arrive:** `updates: automatic: false` if you roll out releases
      yourself, and `channel_pin: "<line>"` to stay on one release line.
- [ ] **Stop the background price refresh** if no background calls are wanted:
      `lock: model_refresh.auto: false`.
- [ ] **Set the proxy and CA for everyone:** `lock: network.proxy: …` and
      `lock: network.ca_file: …` (§7).
- [ ] **Forward the audit log** to your collector: `lock: audit.forward: jsonl` (or `oslog`,
      with the wider readership in §8).
- [ ] **Keep keys in the OS keychain.** On Linux install `libsecret-tools` and run a Secret
      Service. Doctor's "integrity key not in the OS keychain" means the audit key is a file in
      the data folder.
- [ ] **Verify every download** against `SHA256SUMS.txt`; releases are not code-signed.
- [ ] **Windows:** know that any local Administrator can read `port.json`'s token
      ([windows.md §3](windows.md#3-file-permissions)).

The policy file stops changes made through TST Desk. It is not a sandbox against a person who
can run other software as themselves.

---

## 10. What of DOCS-13 is planned

The organisation features built so far are the policy file, the OS trust store with
`network.ca_file` and `network.proxy`, the tamper-evident audit log with its view, export and
forwarding, and the support bundle, all described above. The rest of DOCS-13 was left out of that work. Where each item stands:

| Item | Status |
|---|---|
| OpenTelemetry (OTLP) export | Not built; not scheduled. Recorded as an open gap in the [2026-10-14 gap audit](gap-audit-2026-10-14-appendix.md). The nearest thing today is `audit.forward` (§8). |
| mTLS client certificates | Not built; not scheduled. `network.ca_file` adds trusted roots for the server's certificate; there is no client certificate. |
| A key helper (a command that supplies or refreshes a key) | Not built; not scheduled. Keys are fixed entries in the OS keychain. |
| Safe mode (start with steering, skills, commands, plugins and MCP off) | Not built; not scheduled. **Safe start** in the command palette is something else: it reloads the window on New chat when a chat breaks it. |
| Retention (removing old chats by age) | Not built; not scheduled. Today `session.log_max_events` caps each chat's event log (default 10,000 events), and chats are deleted by hand. |
| Release pinning | Partly built: the policy file's `updates.channel_pin` keeps a computer on one release line. An exact version, a version floor or ceiling, and release channels are not built and not scheduled. |

"Not scheduled" means no backlog story or decision names it yet.
