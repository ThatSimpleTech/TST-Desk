"""A private key's body never shows, whatever shape it is in or wherever it is cut (TD-5447).

The scrubber knew a PEM block with its END line, and one cut short only while its
newlines were real. Written with "\\n" escapes (a JSON or .env value, a Python
repr) and cut short (no END line), the body after the first escape showed: in chat
text, in tool output and on the wire. Prose that mentions a BEGIN line kept losing
the words after it. A text with many BEGIN lines and no END line took minutes.

Every key here is made up; the BEGIN lines are built so no file holds one whole.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import string
import time
from collections.abc import Callable, Iterator
from typing import Literal

import pytest

from tstd.logging import REDACTED, KeyStreams, redact_secrets, secret_spans
from tstd.protocol import (
    AssistantDelta,
    AssistantRetract,
    DaemonEvent,
    ShellOutput,
    ToolCall,
    ToolResult,
    TurnComplete,
    scrub_wire_json,
)
from tstd.session import SessionEventLog, _redact_event

DASHES = "-" * 5
BODY = [
    "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7secretLINEone",
    "Zm9vYmFyYmF6cXV4c2VjcmV0TElORXR3b3NlY3JldExJTkV0d29zZWNyZXQ=",
    "c2VjcmV0TElORXRocmVlc2VjcmV0TElORXRocmVl",
]
# A base64url body ("-" and "_"), as some tools write it.
URL_BODY = [
    "MIIEvQIBADANBgkqhkiG9w0BAQEF-_ASCBKcwggSjAgEAAoIBAQC7urlLINEone",
    "Zm9vYmFy_YmF6-cXV4c2VjcmV0TElORXR3b3NlY3JldExJTkV0d29zZWNyZXQ",
]
# A body with "/" and "+" in every line, for shapes that escape them. Each run
# between them is 8 or more characters, so a run that shows is caught however
# "/" and "+" are written (re-review: with shorter runs, one gram did it all).
SLASH_BODY = [
    "MIIEvQIBADAN/gkqhkiG9w0BA+QEFAASCBKcw/ggSjAgEAAoIB+AQC7slashLINEn",
    "Zm9vYmFyYmF6/cXV4c2VjcmV0+TElORXR3b3Nl/Y3JldExJTkV0+d29zZWNyZXQ=",
]
# Any 8 characters in a row from a body would be part of the key showing.
GRAMS = {line[i : i + 8] for line in BODY + URL_BODY + SLASH_BODY for i in range(len(line) - 7)}


def begin(kind: str = "RSA ") -> str:
    return f"{DASHES}BEGIN {kind}PRIVATE KEY{DASHES}"


def pem(
    kind: str,
    newline: str,
    *,
    end: bool = True,
    info: bool = False,
    body: list[str] = BODY,
    prefix: str = "",
) -> str:
    """A key: BEGIN line, body lines split by *newline*, each after *prefix*, END line."""
    lines = [begin(kind)]
    if info:  # an old-style encrypted key's header lines
        lines += ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,0123456789ABCDEF", ""]
    lines += body
    if end:
        lines.append(f"{DASHES}END {kind}PRIVATE KEY{DASHES}")
    text = newline.join(prefix + line if n else line for n, line in enumerate(lines))
    return text if end else text + newline


def armored(begin_line: str, end_line: str, headers: list[str], *, end: bool = True) -> str:
    """A PGP or SSH2 block: its header lines, a blank line, the body."""
    lines = [begin_line, *headers, "", *BODY, "=Zm9v"]
    return "\n".join(lines + ([end_line] if end else [])) + ("" if end else "\n")


def _escaped_body(slash: str, plus: str) -> list[str]:
    return [line.replace("/", slash).replace("+", plus) for line in SLASH_BODY]


def _lower_begin(text: str) -> str:
    begin_line, rest = text.split("\n", 1)
    return begin_line.lower() + "\n" + rest


def _numbered(text: str, gutter: Callable[[int], str]) -> str:
    return "\n".join(gutter(n) + line for n, line in enumerate(text.splitlines(), 1))


# The 11 shapes checked first (TD-5445's report), then the ones found since.
SHAPES: dict[str, str] = {
    "plain, real newlines, END": pem("", "\n"),
    "RSA, real newlines, END": pem("RSA ", "\n"),
    "EC, real newlines, END": pem("EC ", "\n"),
    "OPENSSH, real newlines, END": pem("OPENSSH ", "\n"),
    "ENCRYPTED, real newlines, END": pem("ENCRYPTED ", "\n"),
    "real newlines, no END": pem("RSA ", "\n", end=False),
    "CRLF, END": pem("RSA ", "\r\n"),
    "escaped \\n, END": pem("RSA ", "\\n"),
    "escaped \\n, no END": pem("RSA ", "\\n", end=False),
    "service-account JSON": json.dumps(
        {"type": "service_account", "private_key": pem("", "\n") + "\n"}, indent=2
    ),
    "in chat text": "here is the key:\n" + pem("RSA ", "\n") + "\nthanks",
    "escaped twice (JSON in JSON), no END": pem("RSA ", "\\\\n", end=False),
    "escaped \\r\\n, no END": pem("RSA ", "\\r\\n", end=False),
    "Python repr, no END": repr(pem("RSA ", "\n", end=False)),
    "old-style encrypted, no END": pem("RSA ", "\n", end=False, info=True),
    "old-style encrypted, escaped, no END": pem("RSA ", "\\n", end=False, info=True),
    "numbered lines (cat -n), no END": _numbered(
        pem("RSA ", "\n", end=False), lambda n: f"{n:6}\t"
    ),
    "numbered lines (N→), no END": _numbered(pem("RSA ", "\n", end=False), lambda n: f"{n:>5}→"),
    "one line, spaces for newlines, no END": pem("RSA ", " ", end=False),
    "one line, no newlines, no END": pem("RSA ", "", end=False),
    # Found by the review: line breaks Word and Unicode use, and line prefixes.
    "vertical tab breaks, no END": pem("RSA ", "\x0b", end=False),
    "form feed breaks, no END": pem("RSA ", "\x0c", end=False),
    "NEL breaks, no END": pem("RSA ", "\x85", end=False),
    "line separator breaks, no END": pem("RSA ", "\u2028", end=False),
    "no-break space before breaks, no END": pem("RSA ", "\xa0\n", end=False),
    "// comments, no END": pem("RSA ", "\n", end=False, prefix="// "),
    "# comments, no END": pem("RSA ", "\n", end=False, prefix="# "),
    "> quoted, no END": pem("RSA ", "\n", end=False, prefix="> "),
    "diff, added lines, no END": pem("RSA ", "\n", end=False, prefix="+"),
    "diff, removed lines, no END": pem("RSA ", "\n", end=False, prefix="-"),
    "N | numbered, no END": _numbered(pem("RSA ", "\n", end=False), lambda n: f"{n:4} | "),
    "source string per line, no END": pem("RSA ", '\\n"\n    "', end=False),
    "source string concat, no END": pem("RSA ", '\\n" +\n    "', end=False),
    "escaped tab after escaped newline, no END": pem("RSA ", "\\n\\t", end=False),
    "\\u000a escapes, no END": pem("RSA ", "\\u000a", end=False),
    "%0A escapes, no END": pem("RSA ", "%0A", end=False),
    "<br> breaks, no END": pem("RSA ", "<br>", end=False),
    "&#10; breaks, no END": pem("RSA ", "&#10;", end=False),
    "ANSI coloured lines, no END": pem("RSA ", "\x1b[0m\n\x1b[32m", end=False),
    "base64url body, no END": pem("RSA ", "\n", end=False, body=URL_BODY),
    # Found by the second review.
    "escaped / (PHP JSON), no END": pem("RSA ", "\\n", end=False, body=_escaped_body("\\/", "+")),
    "URL-encoded / and +, no END": pem("RSA ", "%0A", end=False, body=_escaped_body("%2F", "%2B")),
    "HTML entities for / and +, no END": pem(
        "RSA ", "&#10;", end=False, body=_escaped_body("&#x2F;", "&#43;")
    ),
    "grep -n, no END": _numbered(pem("RSA ", "\n", end=False), lambda n: f"{n}:"),
    "grep -n with a file name, no END": _numbered(
        pem("RSA ", "\n", end=False), lambda n: f"keys/k.pem:{n}:"
    ),
    "grep context lines, no END": _numbered(pem("RSA ", "\n", end=False), lambda n: f"{n}-"),
    "-- comments, no END": pem("RSA ", "\n", end=False, prefix="-- "),
    "% comments, no END": pem("RSA ", "\n", end=False, prefix="% "),
    "shell line continuation, no END": pem("RSA ", "\\\n", end=False),
    "markdown table rows, no END": "| " + pem("RSA ", " |\n| ", end=False),
    "JSON array of lines on one line, no END": '["' + pem("RSA ", '", "', end=False),
    "&#x000A; breaks, no END": pem("RSA ", "&#x000A;", end=False),
    "&NewLine; breaks, no END": pem("RSA ", "&NewLine;", end=False),
    "octal \\012 escapes, no END": pem("RSA ", "\\012", end=False),
    "lower-case BEGIN line, no END": _lower_begin(pem("RSA ", "\n", end=False)),
    "zero-width space after breaks, no END": pem("RSA ", "\n\u200b", end=False),
    "byte order mark after breaks, no END": pem("RSA ", "\n\ufeff", end=False),
    # Found by the third review.
    "grep -A with a file name, no END": _numbered(
        pem("RSA ", "\n", end=False), lambda n: f"./certs/dev.pem{':' if n == 1 else '-'}{n}-"
    ),
    "bat gutter, no END": _numbered(pem("RSA ", "\n", end=False), lambda n: f"{n:4}   │ "),
    # Found by the fourth review.
    "journalctl lines, no END": pem(
        "RSA ", "\n", end=False, prefix="Dec 03 07:59:59 host app[1234]: "
    ),
    "container log lines, no END": pem(
        "RSA ", "\n", end=False, prefix="2026-12-03T07:59:59.123Z stdout F "
    ),
    "log level lines, no END": pem("RSA ", "\n", end=False, prefix="INFO "),
    "less -N, no END": _numbered(pem("RSA ", "\n", end=False), lambda n: f"{n:6} "),
    "normal diff, no END": pem("RSA ", "\n", end=False, prefix="< "),
    "nested quotes, no END": pem("RSA ", "\n", end=False, prefix="> > "),
    "Python prompt, no END": pem("RSA ", "\n", end=False, prefix="... "),
    "cat -A, no END": pem("RSA ", "$\n", end=False),
    "<div> per line, no END": "<div>" + pem("RSA ", "</div><div>", end=False),
    "SQL chr(10), no END": "'" + pem("RSA ", "' || chr(10) || '", end=False),
    "ordered list, no END": _numbered(pem("RSA ", "\n", end=False), lambda n: f"{n}. "),
    "&amp;#10; breaks, no END": pem("RSA ", "&amp;#10;", end=False),
    "\\N{LINE FEED} escapes, no END": pem("RSA ", "\\N{LINE FEED}", end=False),
    "comment between source strings, no END": pem("RSA ", '\\n"  # nosec\n  "', end=False),
    "URL-encoded, with END": pem("RSA ", "%0A").replace(" ", "%20"),
    "form-encoded, with END": pem("RSA ", "%0A").replace(" ", "+"),
    # Found by the re-review: main's header allowed several spaces.
    "two spaces in the BEGIN line, no END": pem("RSA ", "\n", end=False).replace(
        "RSA PRIVATE", "RSA  PRIVATE"
    ),
    "\\u002b and \\u002f escapes, no END": pem(
        "RSA ", "\\n", end=False, body=_escaped_body("\\u002f", "\\u002b")
    ),
    "PGP private key block, END": armored(
        f"{DASHES}BEGIN PGP PRIVATE KEY BLOCK{DASHES}",
        f"{DASHES}END PGP PRIVATE KEY BLOCK{DASHES}",
        ["Version: 1"],
    ),
    "PGP private key block, no END": armored(
        f"{DASHES}BEGIN PGP PRIVATE KEY BLOCK{DASHES}", "", ["Version: 1"], end=False
    ),
    "SSH2 private key, END": armored(
        "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----",
        "---- END SSH2 ENCRYPTED PRIVATE KEY ----",
        ['Comment: "rsa-key-1"'],
    ),
    "SSH2 private key, no END": armored(
        "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----", "", ['Comment: "rsa-key-1"'], end=False
    ),
}


def _with_begin(text: str, begin_line: str) -> str:
    return text.replace(begin("RSA "), begin_line, 1)


# Found later (TD-5451): log and container line prefixes, PHP and PowerShell
# strings, XML lines, a mixed-case header, spaces before the closing dashes,
# and a one-line key whose last run has no digit, "+" or "/".
LETTERS = "kqhkiGwBAQEFAASCBKcwggSjAgEAAoIBAQCsecretLINEtwoLetters"
GRAMS |= {LETTERS[i : i + 8] for i in range(len(LETTERS) - 7)}
_PY_LOG = "2026-12-03 10:00:00,123 INFO app: "
SHAPES.update(
    {
        "Python log format, no END": pem("RSA ", "\n", end=False, prefix=_PY_LOG),
        "PHP string concat, no END": pem("RSA ", '\\r\\n" .\n    "', end=False),
        "PHP string concat on one line, no END": pem("RSA ", '\\n" . "', end=False),
        "PowerShell `n, no END": pem("RSA ", "`n", end=False),
        "PowerShell `r`n, no END": pem("RSA ", "`r`n", end=False),
        "<line> elements, no END": "\n".join(
            f"<line>{line}</line>" for line in pem("RSA ", "\n", end=False).splitlines()
        )
        + "\n",
        "mixed-case header, no END": _with_begin(
            pem("RSA ", "\n", end=False), f"{DASHES}Begin RSA Private Key{DASHES}"
        ),
        "mixed-case header and END line": _with_begin(
            pem("RSA ", "\n"), f"{DASHES}Begin RSA Private Key{DASHES}"
        ).replace(f"{DASHES}END RSA PRIVATE KEY{DASHES}", f"{DASHES}End RSA Private Key{DASHES}"),
        "compose v1 prefix, no END": pem("RSA ", "\n", end=False, prefix="app_1  | "),
        "spaces before the closing dashes, no END": _with_begin(
            pem("RSA ", "\n", end=False), f"{DASHES}BEGIN RSA PRIVATE KEY  {DASHES}"
        ),
        "one line, letters-only run, no END": pem(
            "RSA ", " ", end=False, body=[BODY[0], LETTERS, BODY[2]]
        ),
        "letters-only line, no END": pem("RSA ", "\n", end=False, body=[BODY[0], LETTERS, BODY[2]]),
    }
)
# How output limits end a text they cut: nothing, a closing quote, an ellipsis, a note.
ENDINGS = ["", '"', "…", "\n[output truncated]", " (truncated)"]


def _wire(text: str) -> str:
    return json.loads(scrub_wire_json(json.dumps({"type": "x", "text": text})))["text"]


def _wire_escaped(text: str) -> str:
    """The text as a JSON string inside a frame's string: its newlines become "\\n"."""
    return json.loads(scrub_wire_json(json.dumps({"type": "x", "text": json.dumps(text)})))["text"]


def _cut_short(text: str) -> Iterator[str]:
    """*text* cut at every point after its BEGIN line, each way a cut can end."""
    start = re.search(r"(?i)KEY(?: BLOCK)? *-----|KEY ----", text).end()  # type: ignore[union-attr]
    for at in range(start, len(text) + 1):
        for ending in ENDINGS:
            yield text[:at] + ending


def test_every_run_between_escaped_characters_is_long_enough_to_catch() -> None:
    # The escaped-"/" and "+" shapes only catch a run that shows if it holds a gram.
    for line in SLASH_BODY:
        assert "/" in line and "+" in line
        assert all(len(run) >= 8 for run in re.split(r"[/+]", line)), line


@pytest.mark.parametrize("shape", list(SHAPES))
@pytest.mark.parametrize(
    "where", [redact_secrets, _wire, _wire_escaped], ids=["text", "wire", "wire-escaped"]
)
def test_no_part_of_a_key_shows_however_it_is_cut(shape: str, where: Callable[[str], str]) -> None:
    shown = [out for out in map(where, _cut_short(SHAPES[shape])) if any(g in out for g in GRAMS)]
    assert not shown, shown[:3]


@pytest.mark.parametrize("shape", list(SHAPES))
def test_chat_text_and_tool_output_lose_the_key(shape: str) -> None:
    for text in _cut_short(SHAPES[shape]):
        if len(text) % 7:  # every seventh cut: the events add nothing the texts above don't
            continue
        events = [
            AssistantDelta(seq=1, session_id="s1", delta=text),
            ToolResult(seq=1, session_id="s1", tool_call_id="t1", status="success", output=text),
            ShellOutput(seq=1, session_id="s1", tool_call_id="t1", stream="stdout", chunk=text),
        ]
        for event in events:
            scrubbed = _redact_event(event)
            for shown in (
                json.dumps(scrubbed.model_dump()),
                scrub_wire_json(event.model_dump_json()),
            ):
                assert not any(g in shown for g in GRAMS), (type(event).__name__, text[-40:])


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        (
            f"{begin('')} marks where a key starts; keep that file out of git.",
            f"{REDACTED} marks where a key starts; keep that file out of git.",
        ),
        (
            f"A PEM file begins with {begin()}\nand the lines after it are base64.",
            f"A PEM file begins with {REDACTED}\nand the lines after it are base64.",
        ),
        (f"{begin('')}\nPaste your key here\n", f"{REDACTED}\nPaste your key here\n"),
        (f"{begin('')}\\nPaste your key here\\n", f"{REDACTED}\\nPaste your key here\\n"),
        (
            f"{begin('OPENSSH ')}\nExample only, not a real key.",
            f"{REDACTED}\nExample only, not a real key.",
        ),
        (
            "Look for a line like BEGIN PRIVATE KEY in the file; if it is there, rotate it.",
            "Look for a line like BEGIN PRIVATE KEY in the file; if it is there, rotate it.",
        ),
        (
            f"The header {begin('EC ')} is followed by the key, then the END line.",
            f"The header {REDACTED} is followed by the key, then the END line.",
        ),
    ],
)
def test_prose_about_a_begin_line_keeps_its_words(text: str, kept: str) -> None:
    assert redact_secrets(text) == kept
    assert _wire(text) == kept
    assert _wire_escaped(text) == json.dumps(kept)


@pytest.mark.parametrize(
    "code",
    [
        'HEADER = "{begin}"\nkey_bytes = base64.b64decode(body)',
        'b"{begin}\\n"\nprivate_key = load(data)',
        '{{\n  "pem": "{begin}",\n  "user_id": 42\n}}',
        "{begin}\nsha256_digest = hashlib.sha256(x)",
        "{begin}\nb64key = read(path)",
        "{begin}\nkey2.load()",
        # Found by the third review.
        "{begin}\nb64encode(der)",
        "{begin}\nsha256sum key.pem",
        "{begin}\n  base64encoded body here",
        # Found by the fourth review.
        'pem := "{begin}\\n" + base64Body + "\\n"',
        'pem = "{begin}\\n" +\n    b64_payload +\n    "\\n"',
        "{begin}\nMIN_KEY_LEN = 2048",
    ],
)
def test_code_after_a_begin_line_keeps_its_words(code: str) -> None:
    # A mask written back into a file would break it (found by the second review).
    text = code.format(begin=begin(""))
    assert redact_secrets(text) == code.format(begin=REDACTED)


@pytest.mark.parametrize(
    ("code", "kept"),
    [
        # A key cut short inside a string: the string's end and what follows stay.
        (
            'FAKE = "{begin}\\nMIIEvQIBADAN1234\\n"\nother = 1',
            'FAKE = "{masked}\\n"\nother = 1',
        ),
        (
            'KEY = """{begin}\nMIIEvQIBADAN1234\n"""\n\ndef test_load():',
            'KEY = """{masked}\n"""\n\ndef test_load():',
        ),
        (
            '{{\n    "pem_escaped": "{begin}\\nMIIEpemBODYmarkerA0b1C2d3E4\\nf5G6h7",\n'
            '    "pem": "x",\n    "api_key": "y",\n}}',
            '{{\n    "pem_escaped": "{masked}",\n    "pem": "x",\n    "api_key": "y",\n}}',
        ),
        (
            "KEY = {begin}\nMIIEvQIBADAN1234\nother = 1",
            "KEY = {masked}\nother = 1",
        ),
        # Found by the fourth review: a closing quote after "\n" never opens a string.
        ('KEY = "{begin}\\nMIIEvQIBADAN1234\\n"\nreturn KEY', 'KEY = "{masked}\\n"\nreturn KEY'),
        (
            'k = "{begin}\\nMIIEvQIBADAN1234\\n";\nexport default k;',
            'k = "{masked}\\n";\nexport default k;',
        ),
        (
            'k = "{begin}\\nMIIEvQIBADAN1234\\n"\n// ignore this',
            'k = "{masked}\\n"\n// ignore this',
        ),
        ('["{begin}\\nMIIEvQIBADAN1234", "hello", "world"]', '["{masked}", "hello", "world"]'),
        ("{begin}\nMIIEvQIBADAN1234\nThen I ran the tests.", "{masked}\nThen I ran the tests."),
    ],
)
def test_code_after_a_cut_short_key_keeps_its_words(code: str, kept: str) -> None:
    text = code.format(begin=begin(""), masked="{masked}")
    assert redact_secrets(text) == kept.format(masked=REDACTED)


@pytest.mark.parametrize(
    "text",
    [
        begin() + "\nProc-Type: " + "\\" * 64000,
        begin() + "\nMIIEvQIBADAN" + "\\" * 64000,
        begin() + "\nMIIEvQIBADAN" + "<br " * 64000,
    ],
    ids=["header line of backslashes", "key line then backslashes", "key line then <br"],
)
def test_a_long_run_after_a_begin_line_is_read_once(text: str) -> None:
    # A header line of backslashes took 32 s at 64,000 (found by the second review).
    started = time.perf_counter()
    redact_secrets(text)
    secret_spans(text)
    assert time.perf_counter() - started < 10


def test_many_begin_lines_without_an_end_line_are_read_once() -> None:
    # 2,000 BEGIN lines in 1 MiB took about two minutes when each one searched the
    # rest of the text for an END line.
    text = ((begin() + " then some words that go on for a while\n") * 15000)[: 1 << 20]
    started = time.perf_counter()
    out = redact_secrets(text)
    assert time.perf_counter() - started < 10
    assert "then some words that go on for a while" in out


def test_a_key_with_its_end_line_still_goes_whole() -> None:
    out = redact_secrets(f"key:\n{pem('RSA ', chr(92) + 'n')}\nafter")
    assert out == f"key:\n{REDACTED}\nafter"
    assert redact_secrets(f"{pem('', chr(10))} {pem('EC ', chr(10))}") == f"{REDACTED} {REDACTED}"


# ── Key names in any case (TD-5447) ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        (
            "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "aws_secret_access_key = ",
        ),
        ("aws_secret_access_key=wJalrXUtnFEMI/K7MDENG", "aws_secret_access_key="),
        ("Aws_Secret_Access_Key: abcd1234efgh", "Aws_Secret_Access_Key: "),
        ("db_password=s3cr3tPass", "db_password="),
        ("github_token='ghq1234567890'", "github_token='"),
        ("lastToken: 'ab12cd34ef56'", "lastToken: '"),
        ("aws_secret_access_key = AKIAAAAAAAAAAAAAAAAAabc+/=", "aws_secret_access_key = "),
        ("Set `api_token=abc123/xyz` in config.", "Set `api_token="),
    ],
)
def test_a_secret_named_in_lower_or_mixed_case_goes(text: str, kept: str) -> None:
    out = redact_secrets(text)
    assert out.startswith(kept + REDACTED)
    assert text[len(kept) :].strip("'") not in out
    ((start, _end),) = secret_spans(text)
    assert start == len(kept)


@pytest.mark.parametrize(
    "text",
    [
        "token = get_token()",
        "secret_token = os.environ['X']",
        "self.api_token = cfg.token",
        "apiToken: string;",
        "access_token: str = field(default='')",
        "my_secret = load_secret(path)",
        "api_token = token_v2.value",
        "db_password = None",
        "user_password_hash = h(x)",
        # Counts and names a model's settings use (found by the review).
        "max_tokens=4096",
        "prompt_tokens: 1200,",
        "input_tokens=1234",
        "completion_tokens=3456)",
        "x_tokenizer=gpt2",
        "api_token = token_v2",
        "my_secret = secret1",
        # Found by the second review: arithmetic, comparisons, types, settings.
        "next_token = pos+1",
        "let lastToken = idx+1;",
        "ctx.prev_token=tok+1",
        "x_token_id = vocab_size-1",
        "my_token = 0.5*x",
        "if user_token==expected_token:",
        "a.access_token===b.access_token",
        "my_token != x2",
        "apiToken: Uint8Array;",
        "authToken: Base64String",
        "ssl_secret_path = /etc/ssl/private/key2.pem",
        "db_password_file: /run/secrets/db1",
        'oauth_token_url="https://oauth2.googleapis.com/token"',
        "auth_token_ttl=3600s",
        "refresh_token_ttl: 720h",
        "x_secret_version: v1.2.3",
        "embed_token_model: text-embedding-3-small",
        "my_token=1.2.3",
        "my_token=1e10",
        "ui_password_min=8chars",
        "refresh_token_expires_at=2026-12-03T08:00:00Z",
        "request_token_id=1b4e28ba-2fa1-11d2-883f-0016d3cca427",
        "data_token: 0x1f2e3d",
        "user_password_hash=5e884898da28047151d0e56f8dc6292773603d0d",
        # Found by the third review: code with no spaces.
        "const sameToken=prevToken===nextToken;",
        "var hasToken=t!==null",
        "nextToken=offset+limit",
        "expiresToken=now+3600*1000",
        "num_token=2**16",
        'o.accessToken=e.data.token+"x"',
        # Found by the fourth review: numbers with units, other bases, comparisons.
        "refresh_token = 1_000",
        "refresh_token = 3600s",
        "refresh_token = 0o755",
        "refresh_token = 0b1010",
        "refresh_token = 0.5f",
        "refresh_token = 100L",
        "refresh_token = 512MB",
        "has_token=count>=1",
        "apiToken: x<=10",
    ],
)
def test_code_that_names_a_secret_is_left_alone(text: str) -> None:
    assert redact_secrets(text) == text
    assert secret_spans(text) == []


# ── Real tokens after a secret name; code that names a type (TD-5450) ────────


@pytest.mark.parametrize(
    ("text", "kept", "after"),
    [
        # Values that read as a snake_case, dotted or type name, or as arithmetic.
        # The provider-shaped ones are put together here, so the repository holds
        # no text a secret scanner takes for a real token.
        ("npm_token=" + "npm_" + "aBcDeFgHiJkLmNoPqRsTuVwXyZ" + "0123456789", "npm_token=", ""),
        (
            "shopify_access_token=" + "shpat_" + "0123456789abcdef" * 2,
            "shopify_access_token=",
            "",
        ),
        (
            "sendgrid_api_key=" + "SG." + "aBcDeFgHiJkLmNoPqRsTuV" + "." + "wXyZ0123456789" * 3,
            "sendgrid_api_key=",
            "",
        ),
        ("jwt_secret=MySuperSecretKey2024", "jwt_secret=", ""),
        ("smtp_password=Abc123Def456", "smtp_password=", ""),
        ("db_password=Summer2024!", "db_password=", ""),
        # The name alone, in any case.
        ("password=AbC123/xyz+9Q=", "password=", ""),
        ("PASSWORD=AbC123/xyz+9Q=", "PASSWORD=", ""),
        ("Token: abc123/xyz", "Token: ", ""),
        # A quoted key, as JSON and Python dicts write one.
        (
            '{"client_secret": "x9K2mQ7vB4nL8pR3tY6wZ1aS5dF0gH"}',
            '{"client_secret": "',
            '"}',  # the mask ends at the closing quote
        ),
        (
            "{'api_token': 'x9K2mQ7vB4nL8pR3tY6wZ1aS5dF0gH'}",
            "{'api_token': '",
            "'}",
        ),
        ('{"password":"Summer2024!"}', '{"password":"', '"}'),
        # A key's "==" padding is not a comparison.
        ("db_secret=dGhpcyBpcyBhIHNlY3JldDEy==", "db_secret=", ""),
        ("password=AbC123/xyz+9Q==", "password=", ""),
        # A quoted type name is a value, not an annotation.
        ('{"smtp_password": "Abc123Def456"}', '{"smtp_password": "', '"}'),
        # Found by the review: escaped JSON, PHP and Go, a header, a quoted value
        # with "&" in it, and a key whose parts read as names but mix case.
        (
            '{\\"client_secret\\":\\"x9K2mQ7vB4nL8pR3tY6wZ1aS5dF0gH\\"}',
            '{\\"client_secret\\":\\"',
            '\\"}',
        ),
        ('"{\\"password\\": \\"Summer2024!\\"}"', '"{\\"password\\": \\"', '\\"}"'),
        ("'password' => 'Summer2024!'", "'password' => '", "'"),
        ("TOKEN := x9K2mQ7vB4nL8pR3tY6wZ1aS5dF0gH", "TOKEN := ", ""),
        ("X-API-Key: 9f8e7d6c5b4a39281706f5e4d3c2b1a0", "X-API-Key: ", ""),
        ("secret_key = 'django-insecure-h7#q!x2v@k9$z&3m'", "secret_key = '", "'"),
        ("api_token=tok_xK9MqVbNlPrT", "api_token=", ""),
        ("password=Passw0rd!", "password=", ""),
        # Found by the re-review: a random key after an unquoted name reads as a
        # type when its cases fall into words; a type has one acronym at most.
        ("  client_secret: RVdD53X83RZJzzzzgEOzdmenCkhvMdga", "  client_secret: ", ""),
        ("password: QXVOC06GR67YxrEBgneO", "password: ", ""),
        ("X-Auth-Token: ITclorXwIS8HGNWkz2YS", "X-Auth-Token: ", ""),
        ("x-api-key: AbCdEf0123456789XyZ", "x-api-key: ", ""),
        ("token: IyGaiTcEhIlKc6UbjPcX", "token: ", ""),
        ("client_secret: MgmY0T5s1U7P4V2O6Zfd", "client_secret: ", ""),  # 4 digit groups
        (
            "client_secret: JleFjhneu1UMSCnRmtlD",
            "client_secret: ",
            "",
        ),  # "SCn": acronym, one letter
        # Backticks and Make.
        ("token=`x9K2mQ7vB4nL8pR3tY6wZ1aS5dF0gH`", "token=`", "`"),
        ("TOKEN ?= x9K2mQ7vB4nL8pR3tY6wZ1aS5dF0gH", "TOKEN ?= ", ""),
        ("secret_key = `django-insecure-h7#q!x2v@k9$z&3m`", "secret_key = `", "`"),
        # An upper-case name after an escaped line break.
        ('"text": "a\\nDB_PASSWORD=hunter22"', '"text": "a\\nDB_PASSWORD=', '"'),
        # Masked on main, and so still masked (TD-5450 review): "$" inside a
        # word, an upper-case word with digits after ":", "=" in a quoted or
        # long value, a trailing "." or "$", a JSON-escaped "/" or a "\\".
        ("db_password=Pa$$w0rd", "db_password=", ""),
        ("jwt_secret=k3y$tore9", "jwt_secret=", ""),
        ("db_password=Secret$2024", "db_password=", ""),
        ("db_password: ORACLE2024", "db_password: ", ""),
        ("client_secret: X14CVQFX8D", "client_secret: ", ""),
        ('db_password="Pa55=word"', 'db_password="', '"'),
        ("db_password=Tr0ub4dor=3", "db_password=", ""),
        ("db_password=summer2024.", "db_password=", ""),
        ("client_secret=COMPANY66.", "client_secret=", ""),
        ("api_token=monkey2010$", "api_token=", ""),
        (
            "aws_secret_access_key=wJalrXUtnFEMI\\/K7MDENG\\/bPxRfiCYEXAMPLEKEY",
            "aws_secret_access_key=",
            "",
        ),
        ("db_password=Xy\\9kQ2mvB4nL8pR3", "db_password=", ""),
        # Missed on main too, found by the review: an index, a flag and its
        # value, a quoted value that reads as a path, string prefixes and
        # triple quotes, YAML's unquoted value.
        ('os.environ["DB_PASSWORD"] = "Hx7kQ2mvB4nL8pR3"', 'os.environ["DB_PASSWORD"] = "', '"'),
        ("run --password Hx7kQ2mvB4nL8pR3 --x", "run --password ", " --x"),
        ("run --token Hx7kQ2mvB4nL8pR3", "run --token ", ""),
        (
            '{"access_token": "' + "ya29" + "." + "a0AfH6SMBxQ2mvB4nL8pR3" + '"}',
            '{"access_token": "',
            '"}',
        ),
        ("db_password=b'Hx7kQ2mvB4nL8pR3'", "db_password=b'", "'"),
        ("db_password=r'Hx7kQ2mvB4nL8pR3'", "db_password=r'", "'"),
        ("db_password='''Hx7kQ2mvB4nL8pR3'''", "db_password='''", "'''"),
        ("db_password: Summer2024!", "db_password: ", ""),
    ],
)
def test_a_real_token_after_a_secret_name_goes(text: str, kept: str, after: str) -> None:
    # The whole value goes, and only the value: the mask starts after *kept*
    # and *after* follows it as it was.
    assert redact_secrets(text) == kept + REDACTED + after
    assert secret_spans(text) == [(len(kept), len(text) - len(after))]


@pytest.mark.parametrize(
    "text",
    [
        # Found in real code by the corpus check (TD-5450): types in annotations.
        "private_key: Ed25519PrivateKey | Ed448PrivateKey",
        "        private_key: PKCS7PrivateKeyTypes,",
        "    private_key: x25519.X25519PrivateKey",
        "MLKEM768X25519PrivateKey = rust_openssl.hpke.MLKEM768X25519PrivateKey",
        "self, private_key: ed25519.Ed25519PrivateKey, f_priv: _FragList",
        "authToken: Int32Array;",
        # Colours, version ranges, minified code.
        'Token: "#ddd0c0",',
        "Token:              '#d0d0d0',",
        '"@esfx/canceltoken": "^1.0.0",',
        '"next-token": "~2.1",',
        'case"Token":i=e.value;break',
        # Quoted keys whose values are code, references or settings.
        '{"password": password}',
        '{"token": None, "max_tokens": 4096}',
        '"secret": "${SECRET}"',
        '"api_key": "<YOUR_API_KEY>"',
        '"access_token": {"type": "string"}',
        '"token": "token_v2"',
        "password: str = field(default='')",
        "Password: Optional[str]",
        # The name alone, with code after it.
        "token = pos+1",
        "secret: cfg.secret_v2",
        # Found by the review in real Rust: paths, generics, algorithm names.
        "use winnow::token::take_till1;",
        "            [::]          => { $crate::token::Colon2 };",
        "    secret: Zeroizing<PayloadU8>,",
        "    generate_private_key: x25519_generate_private_key,",
        "    let raw_private_key: Curve25519SeedBin<'_> = private_key",
        "    pub Token: super::super::super::Win32::Foundation::HANDLE,",
        "    pub Token: D3DKMT_PRESENTHISTORYTOKEN_0,",
        # Names in code, joined or typed, outside an annotation.
        "my_token = Http2Client",
        "api_token = Config.TOKEN_V2",
        "private_key = x25519_private_key",
        # Numeronyms (found by the re-review), addresses, paths, exponents.
        "db_secret = k8s_secret",
        "api_token = i18n_token",
        "next_token = e2e_token",
        "my_password = p2p_password",
        "api_key = a11y_key",
        "x_token = l10n_key",
        "token = e2e-0001",
        "token: x2-ab3c",
        "    secret_key: SecretKey<Secp256k1>,",
        "{token:1e3*r}",
        "token: 127.0.0.1:8080",
        "secret: /run/secrets/db.pem",
        # Minified and plain JavaScript, package specs, selectors, escapes.
        "{token:e?1:0}",
        'throw new Error("at state: "+Br+", token: "+Ot);switch(Tt[0]){case 1:jt.push(Ot)',
        '"input:p|input:password": "inp[type=password]",',
        "const token = /--ease-out:\\s*cubic-bezier\\(([^)]*)\\)/.exec(css)",
        '"jsonwebtoken": "npm:jsonwebtoken@9.0.0",',
        '"@x/token": "^1.0.0-beta.2",',
        'parse_document("token: 12345\\nx")',
        "token => token.trim()",
        "x_token := pos+1",
        # Prose and resource names (TD-5450 review): a docstring, a file path,
        # a secret's name inside an ARN.
        "@param password: Password/secret this value",
        ":param token: Token/key pair",
        "token: docs/auth/v2.md",
        "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/app-token-AbCdEf",
        '"SecretId": "arn:aws:secretsmanager:us-east-2:1:secret:prod/db-secret:AbCdEf1"',
        # A version, a home path, a digest (re-review).
        "token: v1.2.3-rc.1+build.5",
        "api_key: ~/.keys/openai.txt",
        "token=sha256:abcd1234ef",
    ],
)
def test_code_that_names_a_type_or_setting_is_left_alone(text: str) -> None:
    assert redact_secrets(text) == text
    assert secret_spans(text) == []


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("        pub frag_token: crate::__u32,", f"        pub frag_token: {REDACTED},"),
        (
            "pub const InheritPrivateKey: X509RequestInheritOptions = 3i32;",
            f"pub const InheritPrivateKey: {REDACTED} = 3i32;",
        ),
        ("api_token = Config::TOKEN_V2", f"api_token = {REDACTED}"),
    ],
)
def test_code_main_masked_stays_masked(text: str, masked: str) -> None:
    # Nothing main masked may show (the TD-5450 bar), so main's rule still
    # runs beside the new one, and the code it masked stays masked.
    assert redact_secrets(text) == masked


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("x_" + "token" * 64000, None),
        ("q_token=" * 64000 + "(", None),
        ("my_token = " * 64000 + "x(y)", None),
        ("x_token=" + "a_" * 64000 + "/", f"x_token={REDACTED}"),
        ("x_token=" + "a=" * 64000 + "b.c", f"x_token={REDACTED}"),
        ('"token": ' * 64000 + "x", None),
    ],
    ids=[
        "one long name",
        "names in one value",
        "names in a chain",
        "a long snake_case value",
        "an assignment chain",
        "quoted keys",
    ],
)
def test_many_secret_words_in_a_row_are_read_once(text: str, kept: str | None) -> None:
    # Each word was read to the end of the run: 24 s for 80 KB; a snake_case
    # check backtracked once per "_" (found by the reviews).
    started = time.perf_counter()
    assert redact_secrets(text) == (text if kept is None else kept)
    secret_spans(text)
    assert time.perf_counter() - started < 10


def test_many_lower_case_assignments_are_masked_in_one_pass() -> None:
    text = "my token is here and x_token=abc12345 then " * 20000
    started = time.perf_counter()
    out = redact_secrets(text)
    assert time.perf_counter() - started < 10
    assert out.count(REDACTED) == 20000 and "abc12345" not in out


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        # Found by the re-review: the upper-case rule's mask ran over the next
        # name, and a mask cut the "scheme://" off a URL's user info.
        (
            '{"env": "FOO=1\\nDB_PASSWORD=Abc123xyz\\napi_token = Zry9LRJRYFu3NuMkv"}',
            f'{{"env": "FOO=1\\nDB_PASSWORD={REDACTED} = {REDACTED}"}}',
        ),
        (
            '"\\tDB_TOKEN=abc12345\\ttoken = Zry9LRJRYFu3NuMkv"',
            f'"\\tDB_TOKEN={REDACTED} = {REDACTED}"',
        ),
        ("secret: https://admin:Abc\\\\def123@db.local", f"secret: {REDACTED}@db.local"),
        ('"password": "postgres://admin:p4ss\\\\word@db"', f'"password": "{REDACTED}@db"'),
        # Main's rules still run as main ran them (the second re-review): an
        # upper-case name after an escaped line break doesn't take the next
        # line's key, or its own value's end, from main's any-case rule.
        (
            '"\\nDB_TOKEN=abc123\\n' + "AKIA" + 'IOSFODNN7EXAMPLEwJalrXUtnFEMI"',
            f'"\\nDB_TOKEN={REDACTED}"',
        ),
        ('"\\nDB_TOKEN=abc123\\n' + "ghp_" + "a" * 36 + '-rest"', f'"\\nDB_TOKEN={REDACTED}"'),
        (
            '"\\nX_TOKEN=abc12\\naws_secret_access_key = 1fCKuL/9\\"}"',
            f'"\\nX_TOKEN={REDACTED} = {REDACTED}"}}"',
        ),
        # A quoted value doesn't run into the next key.
        ('password="ab1cd2;user="bob"', f'password="{REDACTED};user="bob"'),
    ],
)
def test_one_mask_never_hides_the_next_secret(text: str, masked: str) -> None:
    assert redact_secrets(text) == masked
    # secret_spans says what redact_secrets hides.
    shown = "".join(
        text[a:b]
        for a, b in zip(
            [0] + [e for _, e in secret_spans(text)],
            [s for s, _ in secret_spans(text)] + [len(text)],
            strict=True,
        )
    )
    assert shown == masked.replace(REDACTED, "")


def test_a_closing_backtick_stays() -> None:
    # Found by the third review: the mask ate the backtick that closes the code.
    assert redact_secrets("Set `api_token=abc123/xyz` in config.") == (
        f"Set `api_token={REDACTED}` in config."
    )


def test_a_first_key_line_cut_before_a_word_still_goes() -> None:
    # Found by the fourth review: 8 to 39 characters of a DER key's first line showed.
    text = f"{begin('')}\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC575 truncated"
    assert not any(gram in redact_secrets(text) for gram in GRAMS)


@pytest.mark.parametrize(
    "text",
    [
        "İstanbul office password",
        "İ token",
        "İzmir db_password=hunter2x9 and more",
        "İ app_secret_key=AbC123/xyz+9Q=",
        "İstanbul jwtSecretKey: AbC123/xyz+9Q=",
        "İ aws_secretkey=AbC123/xyz+9Q=",
        "İ" * 50 + " api_secret: Abc123xyz/=",
    ],
)
def test_text_that_changes_length_when_lower_cased_never_raises(text: str) -> None:
    # Re-review: "İ" lower-cases to two characters, so positions found in the
    # lower-cased copy drifted, and redact_secrets raised StopIteration.
    out = redact_secrets(text)
    assert out.startswith("İ")
    _wire(text)
    if "=" in text or ": " in text:
        value = re.split(r"=|: ", text, maxsplit=1)[1].split()[0]
        assert value not in out
        assert REDACTED in out
    # Re-review 2: with "İ" in the text, "secret" hid "secret_key"; the same
    # text with "I" is masked the same way.
    assert out.replace("İ", "I") == redact_secrets(text.replace("İ", "I"))


# ── A key streamed in chunks (TD-5451) ───────────────────────────────────
# A reply or a command's output reaches the event log a chunk at a time. Each
# chunk was scrubbed alone, so a key whose BEGIN line came in one chunk showed
# every body line after it.
# Chunks of one character, for the shapes whose separators run over several
# characters; every shape streams in chunks of 5 and 64.
STREAMED_BY_ONE = [
    "RSA, real newlines, END",
    "escaped \\n, no END",
    "service-account JSON",
    "one line, spaces for newlines, no END",
    "numbered lines (cat -n), no END",
    "SSH2 private key, no END",
    "source string per line, no END",
    "source string concat, no END",
    "ANSI coloured lines, no END",
    "shell line continuation, no END",
    "PHP string concat, no END",
    "Python log format, no END",
]


def _chunks(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _turn_complete() -> DaemonEvent:
    return TurnComplete(seq=1, session_id="s1", tokens=0, cost=0, tier="brain", duration=0)


async def _streamed(kind: str, chunks: list[str]) -> str:
    """*chunks* through the event log as a reply or a command's output, ended
    as a stream ends (the turn, or the tool's result), shown as a client sees it."""
    log = SessionEventLog()
    for chunk in chunks:
        if kind == "reply":
            await log.add(AssistantDelta(seq=1, session_id="s1", delta=chunk, response_id="r1"))
        else:
            await log.add(
                ShellOutput(seq=1, session_id="s1", tool_call_id="t1", stream="stdout", chunk=chunk)
            )
    if kind == "reply":
        await log.add(_turn_complete())
    else:
        await log.add(
            ToolResult(seq=1, session_id="s1", tool_call_id="t1", status="success", output="")
        )
    assert len(log._key_streams) == 0
    return "".join(
        e.delta if isinstance(e, AssistantDelta) else e.chunk
        for e in log.events_from(0)
        if isinstance(e, AssistantDelta | ShellOutput)
    )


@pytest.mark.parametrize(
    ("shape", "size"),
    [(shape, 1) for shape in STREAMED_BY_ONE] + [(shape, n) for shape in SHAPES for n in (5, 64)],
)
@pytest.mark.parametrize("kind", ["reply", "output"])
async def test_a_key_streamed_in_chunks_never_shows(kind: str, shape: str, size: int) -> None:
    text = SHAPES[shape] + "\nthat was the key"
    shown = await _streamed(kind, _chunks(text, size))
    assert not any(g in shown for g in GRAMS), shown
    assert shown.endswith("\nthat was the key")  # the text after the key stays


# The review's log prefixes (TD-5451): Python's default, Go, logback, Rust's
# tracing, a Procfile runner, glog, logfmt, pytest, fluentd, a box-drawn column.
LOG_PREFIXES = [
    "INFO:root:",
    "2026/12/03 10:00:00 ",
    "2026-12-03 10:00:00.123 [main] INFO  c.e.App - ",
    "2026-12-03T10:00:00.123Z  INFO app::module: ",
    "web.1    | ",
    "I1203 10:00:00.123456    1 main.go:42] ",
    'level=info msg="',
    "E   ",
    "2026-12-03 10:00:00 +0000 [info]: ",
    "  \u2502 ",
]


@pytest.mark.parametrize("prefix", LOG_PREFIXES)
@pytest.mark.parametrize("end", [True, False], ids=["END", "no END"])
async def test_a_key_behind_any_log_prefix_never_shows(prefix: str, end: bool) -> None:
    text = pem("RSA ", "\n", end=end, prefix=prefix) + "\nafter"
    for shown in [redact_secrets(text)] + [
        await _streamed("output", _chunks(text, n)) for n in (1, 7, 64)
    ]:
        assert not any(g in shown for g in GRAMS), shown
        assert shown.endswith("\nafter")


@pytest.mark.parametrize(
    "text",
    [
        begin() + "\n" * 300 + "\n".join(BODY) + "\n",
        begin() + " " * 300 + "\n" + "\n".join(BODY) + "\n",
        begin() + "\r\n" * 300 + "\r\n".join(BODY) + "\r\n",
        begin() + "\n" + "".join(line.ljust(330) + "\n" for line in BODY),
    ],
    ids=["300 blank lines", "300 spaces", "300 CRLF lines", "lines padded to 330"],
)
async def test_padding_never_ends_a_streamed_key(text: str) -> None:
    assert not any(g in redact_secrets(text) for g in GRAMS)
    for n in (7, 64):
        shown = await _streamed("output", _chunks(text, n))
        assert not any(g in shown for g in GRAMS), shown


def _held_most(text: str, size: int) -> tuple[int, float, str]:
    """*text* through one stream in chunks of *size*: the most it held at
    once, the seconds it took, and all it let go, its end included."""
    streams, most, shown = KeyStreams(), 0, []
    started = time.perf_counter()
    for chunk in _chunks(text, size):
        shown.append(streams.scrub("s", chunk))
        most = max(most, len(streams._held.get("s", "")))
    shown.append(streams.flush("s"))
    return most, time.perf_counter() - started, "".join(shown)


# What a stream holds is at most 16 KB and a chunk (the most after a BEGIN
# line), and it is scrubbed once when it goes, not on every chunk: the time
# is the whole-text scrub's, whatever the chunks.
@pytest.mark.parametrize(
    "text",
    [
        # about 13.8 KB: an RSA-16384 key is about 12.6 KB, the most a stream
        # holds 16 KB
        begin() + "\n" + " ".join(f"{line}{i:04d}" for i in range(200) for line in BODY[:1]),
        begin() + "\nMIIEvQIBADANBgkq\n" + "a1\n" * 2000,
        begin().replace(" ", "+") + "%0A" + "%2F".join("MIIEvQ0" for _ in range(3000)),
    ],
    ids=["one line, spaces", "short lines", "form-encoded, %2F"],
)
def test_what_a_stream_keeps_stays_small(text: str) -> None:
    # The review: the whole text was kept and read again on every chunk, so a
    # 13 KB key in 4-character chunks took 8 s.
    most, seconds, shown = _held_most(text, 4)
    assert most <= 16384 + 4, most
    assert seconds < 5
    assert not any(g in shown for g in GRAMS)


@pytest.mark.parametrize("size", [1, 3, 4, 7, 40])
@pytest.mark.parametrize(
    "text",
    [
        f"{begin()} base64encodedvalue here, and v2 of it.\nNext line of prose.\n",
        f"{begin()}\npath/to/file_v2.txt is where it was.\n",
        "- a list item -- and a dash run ---\nSome prose; x = a - b.\n"
        f"{begin('')} marks where a key starts; keep that file out of git.\n"
        "The next line is prose, about sha256 and base64 and v1.2.3.\n",
    ],
    ids=["words after BEGIN", "a path after BEGIN", "prose"],
)
@pytest.mark.parametrize("kind", ["reply", "output"])
async def test_text_with_no_key_streams_as_the_whole_text_scrubs(
    kind: str, text: str, size: int
) -> None:
    # The review: a chunk's end cut a word, and a cut word with a digit or "/"
    # read as a key's last line cut short.
    assert await _streamed(kind, _chunks(text * 2, size)) == redact_secrets(text * 2)


@pytest.mark.parametrize("size", [1, 7, 64, 500])
async def test_a_key_in_no_known_shape_goes_when_its_end_line_comes(size: int) -> None:
    # Lines no rule reads as a key's: the whole text's BEGIN-to-END rule masks
    # them, and a stream holds them back until END comes.
    body = "\n".join(f"~~ {line} ~~" for line in BODY)
    text = f"Here it is:\n{begin()}\n{body}\n{DASHES}END RSA PRIVATE KEY{DASHES}\nDone."
    assert redact_secrets(text) == f"Here it is:\n{REDACTED}\nDone."
    shown = await _streamed("output", _chunks(text, size))
    assert not any(g in shown for g in GRAMS), shown
    assert shown.startswith("Here it is:\n") and shown.endswith("\nDone.")


async def test_one_mask_streamed_in_pieces_shows_once() -> None:
    text = pem("RSA ", "\n", end=False) + "\nthat was the key"
    shown = await _streamed("output", _chunks(text, 3))
    assert shown == redact_secrets(text)


async def test_held_text_goes_out_before_the_tool_call_that_ends_it() -> None:
    log = SessionEventLog()
    for chunk in [f"{begin()}\n", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nDone. Now the ", "tool"]:
        await log.add(AssistantDelta(seq=1, session_id="s1", delta=chunk, response_id="r1"))
    await log.add(ToolCall(seq=1, session_id="s1", tool_call_id="t1", name="fs_read", arguments={}))
    kinds = [e.type for e in log.events_from(0)]
    assert kinds[-1] == "tool_call"
    reply = "".join(e.delta for e in log.events_from(0) if isinstance(e, AssistantDelta))
    assert reply.endswith("Done. Now the tool")
    assert "MIIEvQIB" not in reply


async def test_a_key_on_stdout_while_stderr_interleaves() -> None:
    text = pem("RSA ", "\n", end=False) + "\nthat was the key"
    log = SessionEventLog()
    for chunk in _chunks(text, 5):
        for name, part in (("stdout", chunk), ("stderr", "warn ")):
            await log.add(
                ShellOutput(seq=1, session_id="s1", tool_call_id="t1", stream=name, chunk=part)
            )
    await log.add(
        ToolResult(seq=1, session_id="s1", tool_call_id="t1", status="success", output="")
    )
    out = "".join(
        e.chunk for e in log.events_from(0) if isinstance(e, ShellOutput) and e.stream == "stdout"
    )
    err = "".join(
        e.chunk for e in log.events_from(0) if isinstance(e, ShellOutput) and e.stream == "stderr"
    )
    assert not any(g in out for g in GRAMS), out
    # stderr's chunks come between stdout's: stdout holds on until its result,
    # and comes out as its whole text is scrubbed; stderr stays as it was.
    assert out == redact_secrets(text)
    assert err == "warn " * len(_chunks(text, 5))


async def test_a_withdrawn_response_loses_what_it_held() -> None:
    log = SessionEventLog()
    await log.add(
        AssistantDelta(seq=1, session_id="s1", delta=f"{begin()}\nMIIE", response_id="r1")
    )
    await log.add(
        AssistantRetract(seq=1, session_id="s1", response_id="r1", reason="stream_stalled")
    )
    assert len(log._key_streams) == 0
    assert all(e.type != "assistant_delta" or "MIIE" not in e.delta for e in log.events_from(0))


async def test_a_stream_is_forgotten_when_its_tool_or_turn_ends() -> None:
    log = SessionEventLog()
    head = f"{begin()}\nMIIEvQIB"
    await log.add(
        ShellOutput(seq=1, session_id="s1", tool_call_id="t1", stream="stdout", chunk=head)
    )
    await log.add(AssistantDelta(seq=1, session_id="s1", delta=head, response_id="r1"))
    assert len(log._key_streams) == 2
    await log.add(
        ToolResult(seq=1, session_id="s1", tool_call_id="t1", status="success", output="")
    )
    assert len(log._key_streams) == 1
    await log.add(_turn_complete())
    assert len(log._key_streams) == 0


@pytest.mark.parametrize(
    "padding", ["\n", " ", "\t", "\r\n", "|", ", "], ids=["LF", "space", "tab", "CRLF", "|", ", "]
)
def test_padding_after_a_key_is_held_back_only_so_far(padding: str) -> None:
    # The review: padding never ended the key, and all of it was held: a
    # million blank lines held 1 MB and took 104 s.
    text = begin() + "\n" + padding * (400_000 // len(padding)) + "after"
    most, seconds, shown = _held_most(text, 4096)
    assert most <= 16384 + 4096, most
    assert seconds < 5
    assert shown.endswith("after")  # the word after it stays


def test_a_table_after_a_begin_line_is_kept_only_so_far() -> None:
    # The review: rows that repeat a pattern no squeeze knows were all kept.
    text = begin() + "\n" + "|        |        |\n" * 10_000
    most, seconds, shown = _held_most(text, 4096)
    assert most <= 16384 + 4096, most
    assert seconds < 5
    assert shown.endswith("|        |        |\n")


QUOTED_LOG_LINES = {
    "logfmt": lambda line: f'level=info msg="{line}"',
    "slog": lambda line: f'time=2026-12-03T10:00:00Z level=INFO msg="{line}"',
    "JSON lines": lambda line: '{"level": 30, "msg": "' + line + '"}',
    "Python repr": lambda line: f"INFO:root:'{line}'",
    "Go %q": lambda line: f'2026/12/03 10:00:00 "{line}"',
    "logfmt with more fields": lambda line: f'level=info msg="{line}" caller=main.go:12',
    "JSON lines, msg first": lambda line: '{"msg": "' + line + '", "level": 30}',
}


@pytest.mark.parametrize("shape", list(QUOTED_LOG_LINES))
async def test_a_key_logged_line_by_line_in_quotes_never_shows(shape: str) -> None:
    quote = QUOTED_LOG_LINES[shape]
    text = "\n".join(quote(line) for line in [begin(), *BODY]) + "\nafter"
    for shown in [redact_secrets(text)] + [
        await _streamed("output", _chunks(text, n)) for n in (1, 7, 64)
    ]:
        assert not any(g in shown for g in GRAMS), shown
        assert shown.endswith("\nafter")
    # On the wire, inside a JSON string: escaped quotes and line breaks.
    assert not any(g in redact_secrets(_wire_escaped(text)) for g in GRAMS)
    # With another stream's chunk after each one, every chunk is let go at once.
    log = SessionEventLog()
    for chunk in _chunks(text, 3):
        for name, part in (("stdout", chunk), ("stderr", ".")):
            await log.add(
                ShellOutput(seq=1, session_id="s1", tool_call_id="t1", stream=name, chunk=part)
            )
    out = "".join(
        e.chunk for e in log.events_from(0) if isinstance(e, ShellOutput) and e.stream == "stdout"
    )
    assert not any(g in out for g in GRAMS), out


@pytest.mark.parametrize(
    "line",
    [
        "The file is at src/components/Button123",
        "-rw------- 1 root root 1704 Dec  3 /etc/ssl/private/server2048",
        "see the notes in src/server/tls/config2024",
        "commit 3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b",
    ],
)
def test_a_line_after_a_begin_line_that_ends_in_a_path_or_hash_stays(line: str) -> None:
    # The review: a log prefix taken as any words cost these lines.
    assert redact_secrets(f"{begin()}\n{line}\n") == f"{REDACTED}\n{line}\n"
    assert redact_secrets(f"{begin()}\n...\n{line}\n") == f"{REDACTED}\n...\n{line}\n"


async def test_a_chunk_held_back_whole_adds_no_event() -> None:
    log = SessionEventLog()
    text = pem("RSA ", "\n", end=False) + "\nthat was the key"
    for chunk in _chunks(text, 3):
        await log.add(AssistantDelta(seq=1, session_id="s1", delta=chunk, response_id="r1"))
    await log.add(_turn_complete())
    deltas = [e.delta for e in log.events_from(0) if isinstance(e, AssistantDelta)]
    assert all(deltas), deltas
    assert "".join(deltas) == redact_secrets(text)


async def test_every_stream_ends_with_the_turn() -> None:
    log = SessionEventLog()
    head = f"{begin()}\nMIIEvQIB"
    await log.add(
        ShellOutput(seq=1, session_id="s1", tool_call_id="bg", stream="stdout", chunk=head)
    )
    await log.add(_turn_complete())
    assert len(log._key_streams) == 0
    assert not log._stream_events


# The third review (TD-5451).
@pytest.mark.parametrize(
    "lines",
    [
        [f"10:00:0{i} INFO http: GET /api/v1/Accounts/ListAllTransactions{i}" for i in range(4)],
        ["The file is at src/components/LoginButton/v2/IndexPage"],
        ["export PYTHONPATH=/home/User/projects/MyApp/src/v2"],
        ['level=info path="/api/v1/Accounts/ListAllTransactions7"'],
    ],
    ids=["log lines with paths", "a path", "an export", "a logfmt path"],
)
def test_a_log_line_that_ends_in_a_path_stays(lines: list[str]) -> None:
    # The review: a log prefix before any long mixed-case run took lines main kept.
    text = begin() + "\n" + "\n".join(lines) + "\nnext\n"
    assert redact_secrets(text) == REDACTED + text[len(begin()) :]


@pytest.mark.parametrize("body", [URL_BODY, SLASH_BODY], ids=["base64url", "with / and +"])
@pytest.mark.parametrize("prefix", LOG_PREFIXES)
def test_a_base64url_key_behind_a_log_prefix_never_shows(prefix: str, body: list[str]) -> None:
    text = pem("RSA ", "\n", end=False, prefix=prefix, body=body) + "\nafter"
    assert not any(g in redact_secrets(text) for g in GRAMS)


async def test_stdout_reads_on_while_stderr_comes_between_its_chunks() -> None:
    # The review: a grep over certificates, with "Permission denied" on stderr
    # between stdout's chunks, came out as [REDACTED] pieces.
    found = "".join(f"./certs/site{i}/server.pem:1:{begin()}\n" for i in range(5))
    text = found + "./README.md:3:keep keys out of git\n./notes.txt:9:rotate yearly\n"
    log = SessionEventLog()
    for chunk in _chunks(text, 16):
        await log.add(
            ShellOutput(seq=1, session_id="s1", tool_call_id="t1", stream="stdout", chunk=chunk)
        )
        await log.add(
            ShellOutput(
                seq=1, session_id="s1", tool_call_id="t1", stream="stderr", chunk="denied\n"
            )
        )
    await log.add(
        ToolResult(seq=1, session_id="s1", tool_call_id="t1", status="success", output="")
    )
    out = "".join(
        e.chunk for e in log.events_from(0) if isinstance(e, ShellOutput) and e.stream == "stdout"
    )
    assert out == redact_secrets(text)


async def test_a_long_key_in_no_known_shape_goes_when_its_end_line_comes() -> None:
    # The review: a body over 4,096 characters (an RSA-8192 key's size) showed.
    body = "\n".join(f"~~ {BODY[i % 3]} ~~" for i in range(100))
    text = f"{begin()}\n{body}\n{DASHES}END RSA PRIVATE KEY{DASHES}\nDone."
    assert redact_secrets(text) == f"{REDACTED}\nDone."
    shown = await _streamed("output", _chunks(text, 64))
    assert not any(g in shown for g in GRAMS), shown
    assert shown.endswith("\nDone.")


async def test_a_streams_text_keeps_its_order_while_a_subscriber_waits() -> None:
    # The third review's sequence: each stream's text comes out in its order.
    # (A chunk of another stream no longer lets a stream's held text go, so
    # this race can't arise; a stream's held text and the event that ends it
    # also go in under one hold of the lock.)
    log = SessionEventLog()

    async def slow(_event: DaemonEvent, _log: object) -> None:
        await asyncio.sleep(0.01)

    def out(chunk: str, stream: Literal["stdout", "stderr"]) -> ShellOutput:
        return ShellOutput(seq=1, session_id="s1", tool_call_id="t1", stream=stream, chunk=chunk)

    log.subscribe(slow)
    await log.add(out("e1 -", "stderr"))  # holds "-": it may start a BEGIN line
    first = asyncio.create_task(log.add(out("o1 o2 -", "stdout")))
    await asyncio.sleep(0.001)  # the first add() waits on the subscriber
    second = asyncio.create_task(log.add(out("e2", "stderr")))
    await asyncio.gather(first, second)
    await log.add(
        ToolResult(seq=1, session_id="s1", tool_call_id="t1", status="success", output="")
    )
    shown = log.events_from(0)
    stdout = "".join(e.chunk for e in shown if isinstance(e, ShellOutput) and e.stream == "stdout")
    stderr = "".join(e.chunk for e in shown if isinstance(e, ShellOutput) and e.stream == "stderr")
    assert (stdout, stderr) == ("o1 o2 -", "e1 -e2")


def test_a_key_split_by_other_spaces_stays_small() -> None:
    # The review: no-break spaces between runs were never a line's end, so all
    # of the key was kept and read again on every chunk.
    text = begin() + "\n" + "\u00a0".join(f"{BODY[0]}{i:04d}" for i in range(200))
    most, seconds, shown = _held_most(text, 7)
    assert most <= 16384 + 7, most
    assert seconds < 5
    assert not any(g in shown for g in GRAMS)


async def test_a_chunk_held_back_whole_returns_scrubbed() -> None:
    log = SessionEventLog()
    first = await log.add(
        AssistantDelta(seq=1, session_id="s1", delta=begin()[:20], response_id="r1")
    )
    assert isinstance(first, AssistantDelta)
    assert first.delta == ""


@pytest.mark.parametrize("size", [1, 7, 64])
async def test_a_key_behind_long_colour_codes_never_shows(size: int) -> None:
    # Each line behind about 400 characters of colour codes: while they come
    # in, the line has no key text yet, and that never ends the key.
    colours = "\x1b[38;5;123m\x1b[48;5;12m\x1b[1m" * 12
    text = begin() + "\n" + "\n".join(colours + line for line in BODY) + "\nafter"
    shown = await _streamed("output", _chunks(text, size))
    assert not any(g in shown for g in GRAMS), shown


# The fifth review (TD-5451).
@pytest.mark.parametrize("size", [64, 4096])
async def test_a_key_after_a_long_window_never_shows(size: int) -> None:
    # A grep hit's BEGIN line opened the window, 16 KB of other output filled
    # it, and the whole key after it showed past the cut.
    key = pem("RSA ", "\n")
    text = f"./a.pem:1:{begin()}\n" + "./b.txt: nothing to see here\n" * 560 + key + "after\n"
    assert not any(g in redact_secrets(text) for g in GRAMS)
    shown = await _streamed("output", _chunks(text, size))
    assert not any(g in shown for g in GRAMS), shown[-600:]
    assert shown == redact_secrets(text)


@pytest.mark.parametrize("size", [64, 4096])
async def test_many_keys_cut_short_one_after_another_never_show(size: int) -> None:
    # `head -n 31 keys/*.pem` over 12 RSA-4096 keys: each cut short after 30
    # lines, 24 KB in all, so the 16 KB cut falls inside a key.
    rng = random.Random(4096)
    alphabet = string.ascii_letters + string.digits + "+/"
    keys = [
        ["".join(rng.choice(alphabet) for _ in range(64)) for _ in range(30)] for _ in range(12)
    ]
    text = "".join(
        f"==> keys/{i}.pem <==\n{begin()}\n" + "\n".join(lines) + "\n\n"
        for i, lines in enumerate(keys)
    )
    shown = await _streamed("output", _chunks(text, size))
    assert not any(line in shown for lines in keys for line in lines)
    assert shown == redact_secrets(text)


def test_a_run_with_many_case_switches_is_read_in_linear_time() -> None:
    # The review: a run with 11 switches made the 12-switch test try every
    # subset of them, from each "=" before it: 1.1 s a line.
    run = "1A" + "a" * 10 + "".join("A" * 10 + "a" * 10 for _ in range(5))  # 11 switches
    line = "=" * 250 + run + "=" * 10 + " ."
    text = begin() + "\n" + "\n".join([line] * 20) + "\n"
    started = time.perf_counter()
    redact_secrets(text)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    "line",
    [
        "web.1 | GET /v1/Organizations/OrgUnits/ListAllMembersWithRolesV2",
        "ok: TestUserAccountRegistrationServiceHandlesDuplicateEmails2",
    ],
)
def test_a_log_line_that_ends_in_a_long_name_stays(line: str) -> None:
    text = begin() + "\n" + line + "\nnext\n"
    assert redact_secrets(text) == REDACTED + text[len(begin()) :]


# The re-review of the fifth round (TD-5451).
@pytest.mark.parametrize("extra", range(55, 85, 3))
def test_a_window_that_ends_inside_a_begin_line_still_holds_it(extra: int) -> None:
    # The window ran over while a key's BEGIN line was being written, and the
    # next chunk began mid-line ("ATE KEY-----"), read as plain text.
    text = f"./a.pem:1:{begin()}\n" + "./b.txt: nothing\n" * 960 + "x" * extra + "\n"
    text += pem("RSA ", "\n") + "after\n"
    _most, _seconds, shown = _held_most(text, 64)
    assert not any(g in shown for g in GRAMS)
    assert shown == redact_secrets(text)


def test_a_key_whose_first_line_has_few_digits_never_shows_behind_a_prefix() -> None:
    # One random 64-character line in about 700 has fewer than three digits.
    first = "JllRalzS+LFH9JBCnKsCxM+uQOEZWCOtDcvvsLBqIXQRTTrBsafGSxwSTPcpMtl1"
    text = f"x: {begin()}\nx: {first}\nx: {BODY[1]}\nx: done\n"
    assert first not in redact_secrets(text)
    assert BODY[1] not in redact_secrets(text)


def test_a_key_behind_pythons_padded_level_never_shows_however_cut() -> None:
    text = pem("RSA ", "\n", end=False, prefix="2026-12-03 10:00:00,123 INFO     app: ")
    for cut in range(len(begin()) + 1, len(text) + 1):
        assert not any(g in redact_secrets(text[:cut]) for g in GRAMS), cut


def test_a_long_run_of_equals_signs_after_a_begin_line_is_read_once() -> None:
    # The re-review: "=" counted as key text, so each of 256 places a prefix
    # could end scanned the whole run: 2.4 s for 200 KB.
    text = f"{begin()}\nx: " + "=" * 200_000 + "a1B\n"
    started = time.perf_counter()
    redact_secrets(text)
    assert time.perf_counter() - started < 0.5
