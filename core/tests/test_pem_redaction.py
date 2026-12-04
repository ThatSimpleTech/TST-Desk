"""A private key's body never shows, whatever shape it is in or wherever it is cut (TD-5447).

The scrubber knew a PEM block with its END line, and one cut short only while its
newlines were real. Written with "\\n" escapes (a JSON or .env value, a Python
repr) and cut short (no END line), the body after the first escape showed: in chat
text, in tool output and on the wire. Prose that mentions a BEGIN line kept losing
the words after it. A text with many BEGIN lines and no END line took minutes.

Every key here is made up; the BEGIN lines are built so no file holds one whole.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator

import pytest

from tstd.logging import REDACTED, redact_secrets, secret_spans
from tstd.protocol import AssistantDelta, ShellOutput, ToolResult, scrub_wire_json
from tstd.session import _redact_event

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
# How output limits end a text they cut: nothing, a closing quote, an ellipsis, a note.
ENDINGS = ["", '"', "…", "\n[output truncated]", " (truncated)"]


def _wire(text: str) -> str:
    return json.loads(scrub_wire_json(json.dumps({"type": "x", "text": text})))["text"]


def _wire_escaped(text: str) -> str:
    """The text as a JSON string inside a frame's string: its newlines become "\\n"."""
    return json.loads(scrub_wire_json(json.dumps({"type": "x", "text": json.dumps(text)})))["text"]


def _cut_short(text: str) -> Iterator[str]:
    """*text* cut at every point after its BEGIN line, each way a cut can end."""
    start = re.search(r"(?i)KEY(?: BLOCK)?-----|KEY ----", text).end()  # type: ignore[union-attr]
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
