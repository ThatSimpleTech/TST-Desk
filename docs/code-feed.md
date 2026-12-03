# The Code feed (TD-5440)

The **Code** section in the rail shows what your projects are doing, live, without asking an
agent for a status report. Any tool can feed it: a script, a scheduled job, a shell alias, an
agent. It writes small files into one folder and TST Desk shows them on this computer, on a
paired phone, and on paired computers.

TST Desk only reads the folder. There is no server and no network call: the folder is local,
and the daemon sends changes over the connection your windows and phone already use.

## Where

`code_feed.folder` in `config.yaml` ([configuration.md](configuration.md#code_feed)). Empty is
`code-feed/` in the data dir (`~/.local/share/tst-desk/code-feed/` on Linux).

```
code-feed/
  cards/<id>.json     one card per project
  events.jsonl        append-only, one milestone per line
```

## A card

`cards/<id>.json`. The file name is the card's `id`: 1 to 64 of `a-z`, `0-9` and `-`.

```json
{
  "format": 1,
  "id": "api-speed",
  "title": "API speed",
  "order": 10,
  "state": "running",
  "owner": "Build agent",
  "where": "Live at 6.8 requests per second.",
  "now": "A test run until 1:06 PM.",
  "next": "Turn the faster setting on.",
  "needs_you": "",
  "updated": "2026-12-02T13:40:00Z"
}
```

| Field | Required | Meaning |
|---|---|---|
| `format` | yes | `1`. |
| `id` | yes | Same as the file name. |
| `title` | yes | The card's heading. |
| `order` | no | Lower comes first; ties sort by title. Cards with `needs_you` set come first in the window. |
| `state` | no | `running`, `waiting`, `blocked`, `paused` or `done`. Shown as a chip. |
| `owner` | no | Who runs it, shown as "Run by …". |
| `where` | no | Where it stands. |
| `now` | no | What is running now. |
| `next` | no | What comes next. |
| `needs_you` | no | What you need to do. Empty means nothing; set, it is highlighted. |
| `updated` | no | When the card was last written: ISO-8601 with a zone, best in UTC ending in `Z`. |

Unknown keys are ignored, so a writer can keep its own fields in the same file.

## A milestone

One JSON object per line of `events.jsonl`:

```json
{"ts": "2026-12-02T13:04:42Z", "card": "api-speed", "kind": "milestone", "text": "The faster setting passed every check.", "source": "speed-lab"}
```

`kind` is `milestone`, `report`, `needs_you`, `window` or `note` (default). `ts` needs a zone.
`source` is optional free text. A milestone whose `card` has no card file is still sent; the
window shows it under "Other".

The window gets the newest 200 lines. The file itself is never trimmed by TST Desk; rotate it
from your own tool if it grows.

### Limits

TST Desk reads only regular files inside the folder (a symlink that leads outside it, a
symlink loop, or a pipe named like a card, is listed as a problem and skipped). Text is cut at 200 characters
for a title, owner or source, 4,000 for where / now / next / needs you, and 2,000 for a
milestone; a card file over 64 KiB or an events line over 16 KiB (spaces included) is left
out; at most 100 cards are read; reading `events.jsonl` stops after its last 200 non-blank
lines, or once it has read about 3.1 MiB (room for 200 full-length lines); a frame stays
under 4 MiB in bytes as it is sent, its problems list included, dropping the oldest
milestones first. Every cut or skip is listed under "Couldn't read" with the reason:
which field and what's wrong, never the value itself.
Secret-shaped text (a key, a token, a password in a URL) is shown as `[REDACTED]`. A phone or
another computer sees the feed without the folder's path.

## Writing safely

- Replace a card in one step: write `cards/.<id>.json.tmp`, then rename it onto `cards/<id>.json`.
- Append whole lines to `events.jsonl`, each ending in a newline. A last line without its
  newline is treated as still being written and is read on the next change.
- Times in files are UTC; each device shows them in its own time zone.

A card or line that cannot be read is not hidden: the Code section lists it under
"Couldn't read" with the reason.

## Live

The daemon checks the folder every 2 seconds and pushes a change to every window and paired
phone. A computer paired with another one (Settings, Machines) also shows that computer's
feed, grouped under its name, refreshed every 30 seconds while a window is open. A paired
computer whose TST Desk predates the Code feed is shown as needing an update.
