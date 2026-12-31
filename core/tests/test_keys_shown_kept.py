"""What the scrub hides of keys, and says it hid (TD-5581)."""

from __future__ import annotations

import pytest

from tstd import logging as tstd_logging
from tstd.logging import REDACTED, KeyStreams, redact_secrets, register_secret_value
from tstd.protocol import ToolResult, UserTurn
from tstd.session import _redact_event


@pytest.fixture
def no_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tstd_logging, "_KNOWN_SECRETS", ())


@pytest.mark.parametrize("value", ["Tulip-77/x", "pos+1", "blue*7", "Summer-2024", "a1b2-c3/d4"])
@pytest.mark.parametrize("flag", ["--password", "--token", "--api-key", "--secret"])
def test_a_flags_value_is_no_sum(flag: str, value: str) -> None:
    assert redact_secrets(f"login {flag} {value} --yes") == f"login {flag} {REDACTED} --yes"


@pytest.mark.parametrize(
    "text",
    [
        "next_token = pos+1",
        "max_token=offset+limit",
        "--token secret1",
        "--token docs/auth/v2.md",
        "--password 4096",
        "--token $TOKEN",
        "--token /run/secrets/db.pem",
        # TD-5605: these say where the secret is, or are no flag.
        "sign --private-key /Users/Ana/Keys/Dev1.pem",
        "sign --private-key C:\\Keys\\dev1.pem",
        "sign --private-key ../Keys/dev1.pem",
        "openssl rsa -passin env:PEM_1 -pass file:/run/A1",
        "+token 1\n-token 12/ab",
        "the x-auth-token 12/ab",
        "--bypass 1/2b",
        "--token-type 12/ab",
        "--private-key-file 12/ab",
        "a private-key 12/ab",
        "--password --user a/1",
    ],
)
def test_code_and_paths_stay(text: str) -> None:
    assert redact_secrets(text) == text


@pytest.mark.parametrize("value", ["Tulip-77/x", "a+b/c1", "7-Tulip/x"])
@pytest.mark.parametrize(
    "words",
    [
        "login --password={} --yes",
        'login --password="{}" --yes',
        "login -password {}",
        "login --Password {}",
        "login --pass {}",
        "login --db-password {}",
        "login --db_password {}",
        "login --client-secret {}",
        "login --secret-key {}",
        "login --aws-secret-key={}",
        "login --auth-token {}",
        "login --access-token {}",
        "login --access-key {}",
        "login --private-key {}",
        "login --password \\\n  {} \\\n  --yes",
        "login --password \\\r\n  '{}'",
        "login --password `\r\n  {}",
        "login --password ^\r\n  {}",
        "['login', '--password', '{}']",
        '["login","--password","{}"]',
        '{{"args": [\n  "--password",\n  "{}"\n]}}',
        r'{{"command": "login --password \\\n {}"}}',
        r'{{"command": "[\"login\", \"--password\", \"{}\"]"}}',
    ],
)
def test_a_flags_value_is_hidden_however_it_is_written(words: str, value: str) -> None:
    """TD-5605: only ``--password X`` and its like, with a blank, hid theirs."""
    text = words.format(value)
    assert redact_secrets(text) == words.format(REDACTED)
    # And whole or in pieces, nothing of it goes out of a chat's stream.
    for size in (1, 3, 7):
        streams = KeyStreams()
        said = [streams.scrub("s", text[at : at + size]) for at in range(0, len(text), size)]
        assert "".join([*said, streams.flush("s")]) == words.format(REDACTED), size


def _in_pieces(text: str, size: int, pause: bool) -> str:
    streams, said = KeyStreams(), ""
    for at in range(0, len(text), size):
        said += streams.scrub("s", text[at : at + size])
        said += streams.flush_quiet("s") if pause else ""
    return said + streams.flush("s")


@pytest.mark.parametrize("value", ["Tulip-77/x", "hunter2", "root", "123456", "X", "a,b{2}"])
@pytest.mark.parametrize(
    "words",
    [
        "mysql -p{} shop",
        "mysql -uroot -p{} shop < dump.sql",
        "mysql -h db.internal -u root -p'{}' -e 'select 1; select 2' shop",
        'mysql "-p{}" shop',
        "/usr/bin/mysqldump --single-transaction -p{} shop | gzip > shop.gz",
        "docker compose exec -T db mysqladmin ping -h localhost -uroot -p{}",
        "mariadb-dump -p{}",
        "curl -u ana:{} https://api.example.org/v1?a=1",
        "curl -sSfu ana:{} https://api.example.org",
        "curl -uana:{} https://api.example.org",
        "curl -u 'ana:{}' https://api.example.org",
        'curl -s "https://$HOST/a?b=1&c=2" -u "ana:{}"',
        'curl https://$HOST/"$ID"/run -u ana:{}',
        "curl --user ana:{} https://api.example.org",
        'curl --user="ana:{}" https://api.example.org',
        "curl -U ana:{} -x http://proxy.example.org https://api.example.org",
        "curl --proxy-user ana:{} https://api.example.org",
        "curl -X POST -H 'Accept: a; q=1' -d '{{\n  \"a\": 1\n}}' -u ana:{} https://api.example.org",
        "curl https://api.example.org \\\n  -u ana:{} \\\n  -o out.json",
        '"C:\\tools\\curl.exe" -u ana:{} https://api.example.org',
        "cd web && x=$(curl -s -u ana:{} https://api.example.org) && echo $x",
        'curl -d "$(mysql -uroot -p{} -e x)" https://api.example.org',
        "['curl', '-s', '-u', 'ana:{}', 'https://api.example.org']",
        'test: ["CMD", "mysqladmin", "ping", "-uroot", "-p{}"]',
        r'{{"command": "cd x\ncurl -u \"ana:{}\" https://api.example.org", "timeout": 5}}',
        r'{{"command": "curl https://api.example.org \\\n -u ana:{}", "timeout": 5}}',
        "Run `mysql -p{}` and `curl -u ana:{} https://api.example.org` by hand.",
    ],
)
def test_a_password_in_a_short_flag_of_its_program_is_hidden(words: str, value: str) -> None:
    """TD-5608: `-p` and `-u` are a password's only on the lines of these programs."""
    text = words.replace("{}", value).replace("{{", "{").replace("}}", "}")
    hidden = words.replace("{}", REDACTED).replace("{{", "{").replace("}}", "}")
    assert redact_secrets(text) == hidden
    for size in (1, 2, 3, 7, 20):
        assert _in_pieces(text, size, pause=False) == hidden, size
        assert _in_pieces(text, size, pause=True) == hidden, size


@pytest.mark.parametrize("line", ["mysql -p'{}' x", 'mysql "-p{}" x', "curl -u 'ana:{}' x"])
def test_a_password_in_quotes_is_hidden_whole(line: str) -> None:
    text, hidden = line.replace("{}", "a b;c|(1)&2"), line.replace("{}", REDACTED)
    assert redact_secrets(text) == hidden
    for size in (1, 2, 5):
        assert _in_pieces(text, size, pause=False) == hidden
        assert _in_pieces(text, size, pause=True) == hidden


@pytest.mark.parametrize("before", ["", " -H 'X-Long: " + "word " * 80 + "'", " -o " + "a/" * 200])
def test_a_long_line_hides_its_password_in_a_stream_too(before: str) -> None:
    for text, hidden in (
        (f"curl{before} -u ana:hunter2 https://api.example.org\nready", "hunter2"),
        (f"curl{before} -u 'ana:hun ter2' https://api.example.org\nready", "hun ter2"),
        (f"mysql{before} -phunter2 shop\nready", "hunter2"),
    ):
        said = text.replace(hidden, REDACTED)
        assert redact_secrets(text) == said
        for size in (1, 4, 50):
            assert _in_pieces(text, size, pause=False) == said
            assert _in_pieces(text, size, pause=True) == said


@pytest.mark.parametrize(
    "text",
    [
        "mysql -p shop",
        "mysql -P3306 -h db shop",
        "mysql -p$PW shop",
        'mysql -p"$PW" shop',
        "mysql -p${PW} -p$(cat pw)",
        "docker run --name mysql -p3306:3306 -p 127.0.0.1:3307:3306 mysql:8",
        "docker run --name mysql -p127.0.0.1:3306:3306/tcp mysql:8",
        "ssh -p2222 host",
        "mkdir -pv a/b1",
        "cp mysql.conf -p2",
        "curl -u ana https://api.example.org",
        "curl -u ana: https://api.example.org",
        "curl -u $NAME:$PW https://api.example.org",
        'curl -u "ana:${PW}" https://api.example.org',
        "curl -u ana:<password> https://api.example.org",
        "f'curl -u ana:{password} {url}'",
        "curl https://api.example.org; sudo -u ana:staff ls",
        "curl https://api.example.org | sudo -u ana:staff tee x",
        "curl https://api.example.org\nsudo -u ana:staff ls",
        "docker run -u 1000:1000 img",
        "chown -u ana:a1 x",
        "curl -o u:1 https://api.example.org",
        "Use `curl` or `wget`, then `docker run -u 1000:1000 img`.",
        'I asked "does curl work" and "tool -u ana:a1 runs"',
        "rm -p1 mysqlx.py",
    ],
)
def test_the_same_flags_of_other_programs_stay(text: str) -> None:
    assert redact_secrets(text) == text
    for size in (1, 3, 8):
        assert _in_pieces(text, size, pause=False) == text
        if "docker run --name" not in text:  # `-p3` and a stop: a password until ":" comes
            assert _in_pieces(text, size, pause=True) == text


def test_a_long_hex_number_after_a_flag_is_a_key() -> None:
    key = "0x" + "59c6995e998f97a5" * 4
    assert redact_secrets(f"cast send --private-key {key}") == (
        f"cast send --private-key {REDACTED}"
    )
    assert redact_secrets("x --token 0x1f") == "x --token 0x1f"


@pytest.mark.parametrize(
    "key", ["lm-studio", "LM-Studio", "not-needed", "sk-no-key-required", "no-key-required"]
)
def test_the_word_for_no_key_is_no_secret(key: str, no_known: None) -> None:
    said = f"I use {key} on this machine"
    before = redact_secrets(said)
    register_secret_value(key)
    register_secret_value(f"Bearer {key}")
    assert redact_secrets(said) == before


def test_a_key_that_only_holds_such_a_word_is_one(no_known: None) -> None:
    register_secret_value("lm-studio-7f3a9c")
    assert redact_secrets("I use lm-studio-7f3a9c here") == f"I use {REDACTED} here"


KEY = "sk-ant-api03-" + "Ab3" * 12


def test_a_result_with_a_hidden_key_says_the_model_read_it() -> None:
    def result(output: str) -> ToolResult:
        row = ToolResult(session_id="s", tool_call_id="c", status="success", output=output, seq=1)
        logged = _redact_event(row)
        assert isinstance(logged, ToolResult)
        return logged

    hidden = result(f"KEY={KEY}")
    assert KEY not in hidden.output and hidden.masked is True
    assert result("nothing to hide").masked is None
    # Hidden before the model read it, as a web page is: nothing is said.
    assert result(f"KEY={REDACTED}").masked is None


def test_a_message_with_a_hidden_key_says_so_unless_no_model_read_it() -> None:
    def turn(masked: bool | None) -> bool | None:
        row = UserTurn(session_id="s", turn_id="t", content=f"use {KEY}", masked=masked, seq=1)
        logged = _redact_event(row)
        assert isinstance(logged, UserTurn) and KEY not in logged.content
        return logged.masked

    assert turn(None) is True
    assert turn(False) is False  # a hook refused it
