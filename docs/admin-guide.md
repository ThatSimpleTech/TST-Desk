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
| Android (optional) | `.apk`, built by hand and added to the release | — | Android 8.0 (API level 26, the app's `minSdk`). |

The Android app is a viewer for sessions on your own computer, and both devices need
Tailscale ([android/README.md](../android/README.md)).

Release builds are **not code-signed or notarized** ([signing.md](signing.md)). macOS
Gatekeeper and Windows SmartScreen warn on first launch; the README's
[Installing an unsigned build](../README.md#installing-an-unsigned-build) has the one-time
click-through. Check each download against `SHA256SUMS.txt` before you deploy it.

**Which release has what.** When this guide was written, the newest release was `tstdesk-v0.5.13`. These features came after
it, so they need the first release after 0.5.13:

- the machine policy file (§6),
- `network.ca_file`, `network.proxy` and trust in the OS certificate store (§7),
- the audit log's hash chain, the Audit view and its export (§8).

The support bundle and `audit.forward` (§8) are not on the main branch yet; they need the first
release made after they are merged. On 0.5.13 a deployed `policy.yaml` is not read at all.

**What each computer needs:**

- **A model.** No model ships. A model server on the computer (no key) or a hosted
  OpenAI-compatible API (its key goes in the OS keychain) — see [models.md](models.md).
- **Linux: a keychain.** API keys go through `secret-tool`. Install `libsecret-tools` and have
  a Secret Service running (GNOME Keyring, KWallet or the desktop's equivalent). Without it the
  app still starts and runs a keyless local model; saving a key fails with "install
  libsecret-tools" ([linux.md §2](linux.md#2-keychain)).
- **Linux: the closed-off space for commands** uses bubblewrap (`bwrap`), on x86_64 and aarch64 only
  ([configuration.md §4.13](configuration.md#413-sandbox--run-shell-commands-under-bubblewrap-td-5138)).
  It is off by default.
- **Linux: desktop computer use** works on an X11 session only. A Wayland session is refused
  ([linux.md §4](linux.md#4-computer-use)).
- **macOS: desktop computer use** asks for Screen Recording and Accessibility the first time.
  Windows has no such grant ([windows.md §7](windows.md#7-computer-use-integrity)).
- **Browser tools** use the Google Chrome, Microsoft Edge, Chromium or Brave that is installed,
  started apart from the person's own and with an empty profile (not one from Snap or Flatpak). On
  macOS web pages open in the app's side panel. The browser's own policy
  `RemoteDebuggingAllowed: false` keeps the agent out of it
  ([configuration.md `computer_use`](configuration.md#computer_use)).
- **Unattended (autonomy) runs** use a container runtime, Podman by default
  (`autonomy.runtime`).
- **Chat search** needs SQLite 3.35 or later; on an older library the search box says search is
  unavailable ([configuration.md `session`](configuration.md#session)).

The packaged app bundles the daemon (`tstd`), not the `tst` command line. The `tst` commands in
this guide (`tst support-bundle`, `tst audit export`, `tst drain`, `tst stop`) run from a source checkout as
`cd core && uv run tst …` ([README, Development](../README.md#development)).

---

## 2. Silent install, per package

| Package | Unattended install | Notes |
|---|---|---|
| `.dmg` | What the in-app updater does: mount the image read-only (`hdiutil attach -nobrowse -readonly -mountpoint <dir> <file>.dmg`), copy `TST Desk.app` out to a staging folder with `ditto`, and `hdiutil detach <dir>`. Once the app has quit, it moves the old `/Applications/TST Desk.app` aside, copies the staged app into place with `ditto`, clears the download quarantine (`xattr -dr com.apple.quarantine "/Applications/TST Desk.app"`) and deletes the old copy. A script should also remove or move aside the old app first: `ditto` onto an existing bundle merges into it and leaves stale files. | No `.pkg` is built. |
| `.AppImage` | Copy the file where it should live and `chmod +x` it. Nothing is installed. | The updater can replace it only when the person can write its folder (see §6). |
| `.deb` | `sudo apt install ./<file>.deb` (the README's command). It installs `/usr/bin/tst-desk`, `/usr/bin/tstd`, `/usr/bin/agent-desktop` and `/usr/bin/agent-desktop-linux-clipboard-owner`, the engine that `/usr/bin/tstd` starts in `/usr/libexec/tst-desk/engine/`, and `LICENSE` and `NOTICE` under `/usr/lib/…/licenses/`. | The project's own clean-machine test uses `dpkg -i` then `apt-get install -f` ([linux.md §8](linux.md#8-clean-guest-smoke)). |
| `.msi` | The in-app updater runs `msiexec /i <file>.msi /passive /norestart` (a progress bar, no questions). | A fully quiet `/qn` install, an install folder of your choice and other MSI properties are not documented or tested by the project yet. CI only unpacks the MSI with an administrative image (`msiexec /a <file>.msi /qn TARGETDIR=<dir>`), which registers nothing and is not an install. |
| NSIS `…-setup.exe` | `<file>-setup.exe /S /D=<folder>`, with `/D` last and unquoted. CI installs it this way. | An app installed this way is updated with the next `…-setup.exe`, one from the `.msi` with the next `.msi`. |

The project documents no install-time options for settings or keys. Settings go in the person's
`config.yaml` (created on first run) and in the machine policy file (§6); keys go in the OS
keychain.

---

## 3. Where everything lives

### Per OS

| What | Linux / BSD | macOS | Windows |
|---|---|---|---|
| The app | AppImage: wherever you put it. `.deb`: `/usr/bin/tst-desk`, `/usr/bin/tstd`, `/usr/bin/agent-desktop`, `/usr/bin/agent-desktop-linux-clipboard-owner`, the engine in `/usr/libexec/tst-desk/engine/`, licenses under `/usr/lib/…/licenses/` | `/Applications/TST Desk.app` | The updater looks for `tst-desk.exe` in `%ProgramFiles%\TST Desk\`, `%ProgramFiles(x86)%\TST Desk\` or `%LOCALAPPDATA%\TST Desk\`; `tstd.exe` sits beside it |
| Data folder | `$XDG_DATA_HOME/tst-desk`, else `~/.local/share/tst-desk` | `~/Library/Application Support/com.thatsimpletech.tstdesk` | `%APPDATA%\com.thatsimpletech.tstdesk` (`<home>\AppData\Roaming\…` when `APPDATA` is unset) |
| The person's settings | `config.yaml` in the data folder | same | same |
| Logs | `logs/` in the data folder | same | same |
| Machine policy file | `/etc/tst-desk/policy.yaml` | `/Library/Application Support/TST Desk/policy.yaml` | `%ProgramData%\TST Desk\policy.yaml` (the known ProgramData folder; the variable is not read) |
| API keys and audit key | Secret Service, attribute `service` = `com.thatsimpletech.tstdesk` | Keychain, service `com.thatsimpletech.tstdesk` | Credential Manager, target `com.thatsimpletech.tstdesk:<account>` |
| Bundle made from `network.ca_file` | `$XDG_CACHE_HOME/tst-desk`, else `~/.cache/tst-desk` | `~/Library/Caches/TST Desk` | `%LOCALAPPDATA%\TST Desk\Cache` |
| The app's cache, with files the agent sent from a chat on another computer (`received/`) | `$XDG_CACHE_HOME/com.thatsimpletech.tstdesk`, else `~/.cache/com.thatsimpletech.tstdesk` | `~/Library/Caches/com.thatsimpletech.tstdesk` | `%LOCALAPPDATA%\com.thatsimpletech.tstdesk` |
| The window's web storage | `$XDG_DATA_HOME/com.thatsimpletech.tstdesk`, else `~/.local/share/com.thatsimpletech.tstdesk` | Kept by macOS for the app; its path is not documented here | `%LOCALAPPDATA%\com.thatsimpletech.tstdesk` |
| Named workers | `~/.tstdesk/agents/*.md` | same | same |
| Computer-use stop file | `~/.tst-cu-mcp/STOP` unless `killswitch.stop_file` or `TST_CU_MCP_STOP_FILE` says otherwise | same | same |

On Linux the data folder's leaf is `tst-desk`, not the app identifier. A data folder an older
build left in `~/.local/share/com.thatsimpletech.tstdesk` is renamed once; if both exist,
`tst-desk` is used and the leftover is left alone ([linux.md §1](linux.md#1-data-directory)).
The cache and web storage rows come from the app framework (Tauri 2), which names them after
the app identifier. On Linux the web storage folder is created again each time the app opens a
window, so finding `~/.local/share/com.thatsimpletech.tstdesk` doesn't mean an older build left it.

All of these are per user: each person who used TST Desk on the computer has their own.

`tstd --data-dir <dir>` (and `tst --data-dir <dir>`) moves the whole data folder, `config.yaml`
included. The OS keychain does not move. There is no environment variable for the path.

Each workspace also has its own `.tst/` folder (wall, approvals, memory, named workers) inside
the project ([configuration.md §4](configuration.md#4-tstconfigyaml--the-workspace-wall)).

### Inside the data folder

| Name | What it is |
|---|---|
| `config.yaml` | The person's settings, copied from the packaged seed on first run and never overwritten by an upgrade. |
| `sessions.json`, `sessions/<id>/` | The chat list, and each chat's event log (`events.jsonl`) and files. Each save keeps a `.bak`. A `sessions.json` that is gone or damaged is put together again at the next start, from the `.bak` and the chats' folders. In a chat's folder `conversation.json` is what the model reads and `earlier.json` the messages that `events.jsonl` no longer has. A damaged `conversation.json` is made again from those two. |
| `<name>.damaged-<stamp>` | A file that could not be read, as it was, kept beside the one that took its place (`remote-devices.yaml` and `computers.yaml` are kept as `<name>.corrupt-<stamp>`). The app never changes or deletes it, so it goes on holding what was in it: a kept `sessions.json` the title and folder of every chat in it, chats deleted later too, and a kept `scheduler/jobs.json` the text of every job. Delete such a file by hand once nothing in it is needed. |
| `deleting.json` | The ids of the chats being deleted, only while that takes. After a hard stop the next start finishes those deletions. |
| `recoveries.json` | Files that a run found damaged while no window was open. The next window is told, and the file goes. |
| `session_index.db` | The chat search index. It can be deleted; it is rebuilt from the chat logs, also when it is damaged. After a chat is deleted, `session_index.db.new` stands beside it for a moment: the index written anew without that chat's words. |
| `audit.db` (with `-wal`, `-shm`) | The tamper-evident audit log. A copy that was set aside keeps its `audit.db.<reason>-<stamp>` name and is never deleted. |
| `audit.key`, `audit.chain-begun` | Only on a computer whose keychain cannot be used: the audit integrity key and the chain's start record. |
| `audit.jsonl`, `audit.jsonl.1` | Only with `audit.forward: jsonl` (§8). |
| `data_version.json` | The version and data format that last ran on the folder ([upgrade-rollback.md](upgrade-rollback.md)). |
| `update.yaml` | `automatic: true` or `false`: the person's **Check online in the background** switch. |
| `autostart.yaml` | That the person was asked about **Start with the computer**, and the answer. The system's own login entry decides ([linux.md](linux.md#5-close-vs-quit), [windows.md](windows.md#6-close-vs-quit); on macOS `~/Library/LaunchAgents/com.thatsimpletech.tstdesk.plist`). |
| `port.json` | The loopback port and its auth token, while the daemon runs. |
| `window.lock` | Held by the window that looks after the daemon. Empty. |
| `engine/<version>/` | Only on Windows: the copy of the daemon that runs. |
| `remote-token`, `remote-attach.yaml`, `remote-devices.yaml`, `device-trust.yaml`, `phone-permissions.yaml`, `computers.yaml`, `machine-id` | Remote attach, paired phones and paired computers. |
| `scheduler/jobs.json` | Scheduled jobs. |
| `telegram-alerts.json` | Only with Telegram on: which messages in the chat still have buttons, with their text, and which presses were read. No token and no address. |
| `logs/` | `tstd.log`, `tstd.stderr.log`, `host.log` (§8). |
| `exports/` | Audit and usage exports, and support bundles. |
| `updates/` | The updater's download area (one `stage-<process id>/` per open window) and its install log (`apply.log`). |
| `browser-profile/` | The profile of `computer_use.browser: playwright`. |
| `browser-run/` | Empty unless the agent's Chrome runs: then its throw-away profile and downloads. What a hard stop leaves there goes at the next start. |
| `browser.json`, `browser-told` | Which browser the agent uses and how it draws here; and an empty file that says the person was told of it once. |
| `read-aloud/` | The voice that reads replies aloud, once someone has downloaded it (125 MB on Linux). It can be deleted; the speaker button then offers the download again. |
| `undo/` | How each project's files were at each message, for up to 30 days, so that they can be put back; files with keys (`.env`) included. Readable by its user alone. A project's part goes with its last chat, and Settings → About → **Free up** empties it. |
| `worktrees/` | Each chat's git worktree, one folder per worktree (`<repository>-<id>`) on a branch `tst/wt/<id>`, with any edits not yet merged back. `worktree.folder` can put them elsewhere ([configuration.md `worktree`](configuration.md#worktree)). |
| `<folder>.backup-<version>-<date>`, `….incomplete` (beside the data folder) | Copies made by **Continue with a backup…** (§4), and a copy that failed its check. Each holds the chats and the audit log. |

**Permissions.** On Linux and macOS, `config.yaml`, `sessions.json`, `port.json`, `remote-token`,
`audit.db` with its WAL and SHM, `session_index.db`, audit and usage exports, support bundles, `tstd.log` and
`tstd.stderr.log` are owner-only (0600). A `config.yaml` that an earlier version made becomes
owner-only at the next start. On Windows those modes do nothing: the folder's own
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
- **Worktrees kept outside it** when `worktree.folder` is set. A worktree's branch and commits
  are in its repository, not in the worktree folder.

When the keychain could not be used, the key is `audit.key` in the data folder, so anyone who
can read a backup of the folder has the key. Doctor warns "integrity key not in the OS keychain"
in that case.

**Going back a version.** A folder a newer TST Desk wrote opens read-only in an older one.
**Settings → About → Continue with a backup…** copies the folder to
`<folder>.backup-<newer version>-<date>`, checks the copy, and only then lets the older version
write. Rolling back from that copy is in [upgrade-rollback.md](upgrade-rollback.md).

---

## 5. Uninstall and full removal

**Remove the app.** Switch **Start with the computer** off first (Settings → Appearance → Options),
or delete its login entry (`autostart.yaml` in §3 says where). An entry that is left does nothing.

- **macOS:** quit TST Desk and delete `/Applications/TST Desk.app`.
- **AppImage:** quit TST Desk and delete the file.
- **`.deb`:** `sudo apt remove tst-desk` (`dpkg -S /usr/bin/tst-desk` shows the package
  name).
- **Windows (`.msi` or NSIS):** uninstall from Windows' installed-apps list. Silent uninstall
  switches are not documented or tested by the project yet.

What removing the app leaves:

- **macOS, AppImage, `.deb`:** the person's data folder, cache, keys and the policy file all
  stay.
- **NSIS:** the uninstaller's confirm page has a **Delete the application data** box, unticked
  unless the person ticks it. Ticked, it deletes `%APPDATA%\com.thatsimpletech.tstdesk` (the
  whole data folder: chats, settings, the audit log, exports, logs and every chat's worktree in
  it, with edits not merged back) and `%LOCALAPPDATA%\com.thatsimpletech.tstdesk`, for the user
  running the uninstaller. Keys and the policy file stay either way. This box comes from the
  framework's NSIS installer (Tauri 2).
- **`.msi`:** what its uninstall removes is not documented or checked by the project yet.

**Full removal.** Do it for each user who used TST Desk on the computer.

1. **Before removing the app, close each chat's worktree.** Deleting the data folder deletes
   every worktree in `worktrees/`, edits not merged back included. Merge the work back (a chat
   row's **Close worktree…**, or commit and merge its `tst/wt/*` branch yourself), or remove the
   worktree with `git worktree remove`. A worktree folder deleted any other way leaves its
   worktree entry and its `tst/wt/*` branch in the repository (`git worktree prune` and
   `git branch -D` clear them). With `worktree.folder` set, the worktrees are in that folder.
2. Remove the app (above).
3. Delete the data folder (§3). This removes chats, settings, the audit log and its exports,
   logs, support bundles and what undo kept of the projects.
4. Delete any `<folder>.backup-…` and `….incomplete` copies beside it; they hold chats and the
   audit log too.
5. Delete the cache folders (the `network.ca_file` bundle and the app's cache) and, on Linux and
   Windows, the web storage folder (§3).
6. Delete the keychain items:
   - **Linux:** every item with attribute `service` = `com.thatsimpletech.tstdesk` (labelled
     `TST Desk <account>`). TST Desk removes one with
     `secret-tool clear service com.thatsimpletech.tstdesk account <account>`.
   - **macOS:** every Keychain item with service `com.thatsimpletech.tstdesk`; TST Desk removes
     one with `security delete-generic-password -a <account> -s com.thatsimpletech.tstdesk`.
   - **Windows:** every Credential Manager entry whose name starts with
     `com.thatsimpletech.tstdesk:`.

   They include the audit log's `audit-integrity-key-…` and `audit-chain-begun-…` accounts.
7. If you deployed one, delete the machine policy file (§3).
8. Optionally, `~/.tstdesk/agents/`, `~/.tst-cu-mcp/` and the `.tst/` folders in projects.
   These are the person's own files and may be shared with a team in git.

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
| `.msi` | Quits, then runs `msiexec /i <file>.msi /passive /norestart`. |
| NSIS `…-setup.exe` | Quits, then runs `<file>-setup.exe /P /UPDATE` (a progress bar, no questions). |
| Run from a source checkout | Reports the release; never replaces itself. |

When an install fails after the app has quit, the app opens again in the version from before and
says why. Until then the reason stands in `updates/failed.txt`.

While agents work, **Restart to update** waits until each is between two steps, and they go on after
the restart. **Restart now** cuts the step off. The installer waits until the old daemon has ended,
too, and the new version opens without a window if none was open. If **Keep working** was chosen at
Quit, the new version quits when the agents are done. **Quit TST Desk** asks first
([linux.md, Close vs Quit](linux.md#5-close-vs-quit)).

Downloads are staged in `updates/stage-<process id>/` in the data folder, one folder per open
window, and the installer's output is appended to `updates/apply.log`. When a window opens,
and at each timed check, it removes the folders of windows that have quit, unless the updater is
still installing from one. It does not know about a package you opened in the system installer.
The updater reaches only `api.github.com`, `github.com` and GitHub's asset hosts
(`release-assets.githubusercontent.com`, `objects.githubusercontent.com`,
`github-releases.githubusercontent.com`), over HTTPS on port 443. Allow those through a firewall if updates should work.

**The read-aloud voice.** The first tap on a reply's speaker button offers a download, 121 to
193 MB depending on the computer. It comes from `huggingface.co`, which hands over to its own
`*.hf.co` servers, and from `files.pythonhosted.org`. `read_aloud.model_url` and
`read_aloud.packages_url` in `config.yaml` can point at a copy of your own; empty, they turn
the download off ([configuration.md `read_aloud`](configuration.md#read_aloud)).

**The person's switch.** **Settings → About → Check online in the background** writes
`automatic` to `update.yaml` in the data folder (on when the file is missing). It is the one
switch for the app's own background calls: the release check and the daily model price refresh
(`model_refresh`).

**Rolling out yourself.** If you deploy new versions with your own tools, let open turns finish
first: `tst drain --timeout 120` waits for them and then holds new ones off, then quit TST Desk
and replace the app ([linux.md, Restarting for a deploy](linux.md#restarting-for-a-deploy)).
The daemon can go on without the app while agents work; `tst stop` ends all work and the daemon.
Launching a new build while the old one runs only raises the old window.

### The policy file

One `policy.yaml` per computer pins settings, limits what may be used, and sets updates. MDM,
Intune, Jamf and Group Policy can all deploy a file; the format is the same on every OS. The
full reference is [managed-policy.md](managed-policy.md); in short:

- **Which builds read it:** the first release after 0.5.13 and later (§1). 0.5.13 and older
  ignore the file.
- **Where:** the paths in §3.
- **When it counts:** on Linux and macOS, owned by root, not writable by its group, others or
  the person (`sudo chown root <file>` and `sudo chmod 644 <file>` meet this; a link to it must
  be root's too). On Windows, owned by SYSTEM, Administrators or TrustedInstaller, and the
  person cannot write it, change its attributes, permissions or owner, or delete it. Any other
  file is **ignored**, and Doctor's `policy` row says why.
- **`lock:`** pins any `config.yaml` key (dotted) to a value, plus `policy.skip_all` for the
  "Skip all approvals" switch and, when it is `false`, for "Work freely" in a single chat or
  scheduled job. Pinned controls in Settings say "Managed by your organisation"
  with the file's path, and the daemon refuses a change however it arrives. A lock naming a key
  the running build does not know makes the whole file unreadable (see the checklist, §9).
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

No key turns off only the manual **Check for updates**. With `automatic: false` it still works,
within `channel_pin` if one is set. A policy file whose `updates:` lines cannot be read stops
updates altogether: no background check, and **Check for updates** says why instead of checking
or installing.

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
keys, providers, the policy file, the audit chain, TLS, the closed-off space and more. Each failed row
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
`allow:` and `updates:` go in the machine policy file (§6), which needs the first release after
0.5.13 (§1).

**Lock only keys the running build knows.** A lock naming a key that build does not know makes
the whole file unreadable, and the computer fails closed (no chat can run). The `network.*`
keys came before the policy file, so every build that reads the file knows them.
`audit.forward` arrives later (§1): lock it only once every computer runs a release that has
it.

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
- [ ] **Linux: commands in the closed-off space by default:** `lock: sandbox.default: require`. Every
      interactive shell command runs under bubblewrap unless the workspace says otherwise, and
      one the closed-off space only partly holds is refused. It does not bind a workspace: a workspace's
      own `.tst/config.yaml` can still turn the closed-off space off, exclude commands or turn on
      auto-run, once the person trusts that file (excluded commands run on the host and ask as
      usual). Off Linux, `on` and `require` refuse every command that would run in it, so this stops
      interactive shell commands there unless a workspace turns the closed-off space off.
- [ ] **Decide how updates arrive:** `updates: automatic: false` if you roll out releases
      yourself, and `channel_pin: "<line>"` to stay on one release line.
- [ ] **Stop the background price refresh** if no background calls are wanted:
      `lock: model_refresh.auto: false`.
- [ ] **Set the proxy and CA for everyone:** `lock: network.proxy: …` and
      `lock: network.ca_file: …` (§7).
- [ ] **Forward the audit log** to your collector: `lock: audit.forward: jsonl` (or `oslog`,
      with the wider readership in §8). Only on releases that have `audit.forward` (see above).
- [ ] **Keep keys in the OS keychain.** On Linux install `libsecret-tools` and run a Secret
      Service. Doctor's "integrity key not in the OS keychain" means the audit key is a file in
      the data folder.
- [ ] **Verify every download** against `SHA256SUMS.txt`; releases are not code-signed.
- [ ] **Windows:** know that any local Administrator can read `port.json`'s token
      ([windows.md §3](windows.md#3-file-permissions)).

The policy file stops changes made through TST Desk. It is no wall against a person who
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
