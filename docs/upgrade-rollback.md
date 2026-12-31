# Data from a newer TST Desk, and going back

TST Desk stamps its data folder (`data_version.json`) with the version that last ran on it and its data format.

The data format is 2 since the audit log became a hash chain (TD-5420). An older TST Desk (format 1) opens a format-2 folder read-only, as below: its audit rows would carry no chain, and Doctor would fail the audit log from then on.

## Opening a folder a newer version wrote

If you open a folder that a newer TST Desk wrote, for example after going back to an older release, this version only reads it. You can read and copy your chats; nothing in the folder changes. A banner says which version wrote it. The way to keep working is to update TST Desk to that version or later.

### Settings from the newer version

config.yaml may hold settings this version does not know:

- **Safety sections** (`shell`, `sandbox`, `remote`, `policy`): the section runs at its most restrictive setting while this version reads that data. A banner and Doctor name the setting and the effect:
  - the shell runs nothing without asking;
  - the closed-off space is required, with no network and nothing auto-allowed, and one that only partly holds refuses the command;
  - remote attach is off;
  - every tool asks for approval.
- **Other sections and preset `overrides`**: the setting is ignored and named.

In a folder this version wrote itself, an unknown key in a safety section or in `overrides` is a load error, because it is probably a misspelt switch.

## Continue with a backup

To keep using this version anyway, open **Settings → About → Continue with a backup…**:

1. TST Desk shows how big the copy is and how much free space there is.
2. On confirmation, it copies the whole data folder (chats, logs, settings; not what undo keeps of your projects) next to it, as `<folder>.backup-<newer version>-<date>`.
3. It checks the copy: the same number of files and bytes. Only then does it stamp the folder as this version's. The stamp also remembers the newer version, so that version's unknown safety settings stay held as above.
4. Restart TST Desk to carry on.

The copy holds the folder as it was when you asked for the size. Files written after that, such as new lines in a log, are not in it. If there is not enough room, or the copy does not match, nothing is stamped and the folder stays read-only. A failed copy is renamed `.incomplete`.

## Rolling back from the copy

To return to the state before you continued:

1. Quit TST Desk.
2. Move the current data folder aside, for example rename it to `<folder>.after`.
3. Rename the backup copy to the original folder name.
4. Start the newer version of TST Desk.

**The newer version may refuse the folder you carried on with.** Once this version has changed it, the newer version reads the stamp as written by an older build. It can open it, but anything this version changed there (new chats, settings) is in a format the newer version may not expect. To be safe, keep using the backup copy with the newer version, and copy over only what you need.

Data folder locations:
- Linux: `~/.local/share/tst-desk`
- macOS: `~/Library/Application Support/com.thatsimpletech.tstdesk`
- Windows: `%APPDATA%\com.thatsimpletech.tstdesk`
