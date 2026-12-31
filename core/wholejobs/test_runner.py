"""The runner's own tests: a runner that sees no difference would prove nothing."""

from __future__ import annotations

import ast
import asyncio
import json
import shutil
import socket
import sqlite3
import subprocess
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from . import Request, box, call, cut, model, pause, refuse, say, think, together, wait
from .__main__ import main
from .compare import compare
from .job import every
from .model import StandIn
from .record import Recording
from .run import How, Result, running
from .steady import IN_TEXT, steady

HERE = Path(__file__).parent
CHAT_A = "11111111-aaaa-4bbb-8ccc-000000000001"
CHAT_B = "22222222-aaaa-4bbb-8ccc-000000000002"


def test_nothing_here_imports_the_engine() -> None:
    """The jobs hold for an engine in any language only while they know none from inside."""
    for path in HERE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            names += [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not [n for n in names if n.split(".")[0] in ("tstd", "tests")], path


# -- the fixed form ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ('{"ts": 1798383551.159457}', '{"ts": 1798383999.1}'),
        ("Sunday, 2026-12-27 15:04, UTC", "Monday, 2026-12-28 09:00, UTC"),
        ("2026-12-27T15:04:02.084969+00:00", "2026-12-27T15:04:03+00:00"),
        ('{"duration":0.029}', '{"duration":1.5}'),
        ('{"size_bytes":10,"target":"/a"}', '{"size_bytes":11,"target":"/a"}'),
        (f"sessions/{CHAT_A}/meta.json", f"sessions/{CHAT_B}/meta.json"),
        ("worktrees/work-" + "a" * 8 + "/.git", "worktrees/work-" + "b" * 8 + "/.git"),
        ('"artifact_id": "' + "a" * 32 + '"', '"artifact_id": "' + "b" * 32 + '"'),
        ("artifacts/" + "a" * 32 + "/plan.txt", "artifacts/" + "b" * 32 + "/plan.txt"),
        ('{"row_hash": "' + "a" * 64 + '"}', '{"row_hash": "' + "b" * 64 + '"}'),
        ("run-" + "a" * 12 + "/call_1_0", "run-" + "b" * 12 + "/call_1_0"),
        ("git revert " + "a" * 40, "git revert " + "b" * 40),
        ('{"plan_id":"' + "a" * 20 + '"}', '{"plan_id":"' + "b" * 20 + '"}'),
        (
            f"http://shop-{'a' * 16}.tst-desk.localhost/",
            f"http://shop-{'b' * 16}.tst-desk.localhost/",
        ),
        ("screens/" + "a" * 32 + ".png", "screens/" + "b" * 32 + ".png"),
        (
            '{"name": "browser_check", "result_hash": "' + "a" * 64 + '"}',
            '{"name": "browser_check", "result_hash": "' + "b" * 64 + '"}',
        ),
    ],
)
def test_what_may_differ_has_one_form(one: str, other: str) -> None:
    assert steady(one).text == steady(other).text


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ('{"digest_of": "' + "a" * 32 + '"}', '{"digest_of": "' + "b" * 32 + '"}'),
        ('{"result_hash": "' + "a" * 64 + '"}', '{"result_hash": "' + "b" * 64 + '"}'),
        ("http://shop.tst-desk.localhost/", "http://shoe.tst-desk.localhost/"),
        ("00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"),
        ('{"tokens": 5242}', '{"tokens": 5243}'),
        ('{"size_bytes":10,"title":"a"}', '{"size_bytes":11,"title":"a"}'),
        ("http://127.0.0.1:4141/v1", "http://127.0.0.1:4142/v1"),
        ("version 0.5.20", "version 0.5.21"),
    ],
)
def test_nothing_else_is_put_in_a_form(one: str, other: str) -> None:
    assert steady(one).text != steady(other).text


def test_each_entry_says_why() -> None:
    assert all(entry.why.endswith(".") for entry in IN_TEXT)


def test_a_folder_that_goes_while_the_data_folder_is_read_is_no_fault(tmp_path: Path) -> None:
    for name in ("one", "other"):
        (tmp_path / name / "deep").mkdir(parents=True)
        (tmp_path / name / "file").touch()
    walk = box.below(tmp_path)
    first = next(walk)
    left = "other" if first.name == "one" else "one"
    shutil.rmtree(tmp_path / left)
    assert first / "file" in list(walk)


def test_a_file_that_goes_before_it_is_read_holds_no_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("conversation.json", "meta.json", "turn.json"):
        (tmp_path / name).write_text("a key" if name != "meta.json" else "no")
    read = Path.read_bytes

    def slowly(path: Path) -> bytes:
        (tmp_path / "turn.json").unlink(missing_ok=True)  # the turn ends
        return read(path)

    assert [path.name for path in box.holding(tmp_path, "a key")] == [
        "conversation.json",
        "turn.json",
    ]
    monkeypatch.setattr(Path, "read_bytes", slowly)
    monkeypatch.setattr(Path, "is_file", lambda _path: True)
    assert [path.name for path in box.holding(tmp_path, "a key")] == ["conversation.json"]


# -- compare -------------------------------------------------------------------------


def _recording(folder: Path, chat: str, *, second: str | None = None, answer: str = "Two.") -> Path:
    """A small recording as a job leaves it, with a chat that is called *chat*."""
    second = second or chat
    (folder / "model").mkdir(parents=True)
    (folder / "windows").mkdir()
    data = folder / "after/data"
    data.mkdir(parents=True)
    (folder / "job.json").write_text('{"good": true, "engine_runs": [{"exit": 0}]}')
    (folder / "model/001-request.json").write_text(f'{{"model":"m","chat":"{chat}"}}')
    note = {"at": 1.5, "request": 1, "answer": "1", "path": "/v1", "headers": {"host": "h"}}
    (folder / "model/calls.jsonl").write_text(json.dumps(note) + "\n")
    rows: list[tuple[str, dict[str, Any]]] = [
        ("window", {"type": "attach", "session_id": chat}),
        ("engine", {"type": "assistant_delta", "session_id": chat, "seq": 1, "delta": "One. "}),
        ("engine", {"type": "ping"}),
        ("engine", {"type": "cost_update", "session_id": chat, "seq": 2}),
        ("engine", {"type": "assistant_delta", "session_id": second, "seq": 3, "delta": answer}),
    ]
    lines = [json.dumps({"at": i, "from": who, "message": m}) for i, (who, m) in enumerate(rows)]
    (folder / "windows/1.jsonl").write_text("\n".join(lines) + "\n")
    (data / "notes.txt").write_text("a line\n")
    with closing(sqlite3.connect(data / "index.db")) as base, base:
        base.execute("create table chats (id text, title text)")
        base.execute("insert into chats values (?, 'Hello')", (chat,))
    return folder


@pytest.fixture
def two(tmp_path: Path) -> tuple[Path, Path]:
    return _recording(tmp_path / "one", CHAT_A), _recording(tmp_path / "other", CHAT_B)


def test_two_good_runs_do_not_differ(two: tuple[Path, Path]) -> None:
    assert list(compare(*two, {})) == []


def test_a_broken_message_is_recorded_as_it_was(tmp_path: Path) -> None:
    """A job may send what is no message at all; the recording must stay readable."""
    frames = ('{"type": "ping"}', "{oops", '{"a": 1}\n{"b": 2}', "")
    recording = Recording(tmp_path)
    log = recording.window(1)
    for frame in frames:
        log.note("window", frame)
    recording.close()
    rows = [json.loads(line) for line in (tmp_path / "windows/1.jsonl").read_text().splitlines()]
    assert [row["message"] for row in rows] == [{"type": "ping"}, *frames[1:]]


def _rewrite(name: str, old: str, new: str) -> Callable[[Path], None]:
    def change(folder: Path) -> None:
        path = folder / name
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new))

    return change


def _title(folder: Path) -> None:
    with closing(sqlite3.connect(folder / "after/data/index.db")) as base, base:
        base.execute("update chats set title = 'Hallo'")


@pytest.mark.parametrize(
    ("change", "told"),
    [
        (_rewrite("model/001-request.json", '"model":"m"', '"model": "m"'), "in other letters"),
        (_rewrite("model/001-request.json", '"m"', '"n"'), "model: at letter 1: 'm' / 'n'"),
        (_rewrite("model/calls.jsonl", '"host": "h"', '"host": "i"'), "headers.host"),
        (_rewrite("windows/1.jsonl", "One. ", "One."), "delta: at letter 5"),
        (_rewrite("windows/1.jsonl", '"cost_update"', '"cost"'), "cost_update"),
        (_rewrite("after/data/notes.txt", "a line", "a  line"), "after/data/notes.txt"),
        (_rewrite("job.json", '"exit": 0', '"exit": 1'), "exits[0]: 0 / 1"),
        (lambda f: (f / "after/data/notes.txt").chmod(0o600), "the files of after/data"),
        (lambda f: (f / "after/data/notes.txt").unlink(), "only in the first"),
        (_title, "title: at letter 2: 'Hello' / 'Hallo'"),
    ],
)
def test_a_difference_is_told(
    two: tuple[Path, Path], change: Callable[[Path], object], told: str
) -> None:
    change(two[1])
    found = list(compare(*two, {}))
    assert found
    assert told in "\n".join(map(": ".join, found))


def test_a_message_with_other_line_ends_stays_one(tmp_path: Path) -> None:
    text = "One\u2028two\u2029three\u0085four"
    one = _recording(tmp_path / "one", CHAT_A, answer=text)
    path = one / "windows/1.jsonl"
    path.write_text(path.read_text().encode().decode("unicode_escape", "surrogatepass"))
    other = _recording(tmp_path / "other", CHAT_B, answer=text)
    assert list(compare(one, other, {})) == []


def test_a_file_named_by_the_time_is_compared(two: tuple[Path, Path]) -> None:
    """The engine puts a damaged file aside under the time; two of them stay two."""
    for folder, day in zip(two, ("27", "28"), strict=True):
        for hour, text in (("10", "a"), ("11", "b")):
            kept = folder / f"after/data/list.json.damaged-202612{day}T{hour}0000Z"
            kept.write_text(text)
    assert list(compare(*two, {})) == []
    kept.write_text("c")
    ((place, told),) = compare(*two, {})
    assert (place, "'b' / 'c'" in told) == ("after/data/list.json.damaged-<time>+", True)


def test_an_id_that_stands_for_another_chat_is_told(tmp_path: Path) -> None:
    one = _recording(tmp_path / "one", CHAT_A)
    mixed_up = _recording(tmp_path / "other", CHAT_B, second=CHAT_A)
    ((place, told),) = compare(one, mixed_up, {})
    assert place == "window 1, from the engine"
    assert "is not the one it was before" in told


def test_only_the_place_of_a_kind_that_may_swap_is_let_go(two: tuple[Path, Path]) -> None:
    path = two[1] / "windows/1.jsonl"
    lines = path.read_text().splitlines()
    path.write_text("\n".join([*lines[:1], lines[3], lines[1], lines[2], lines[4]]) + "\n")
    may_swap = {"cost_update": "told beside the answer"}
    assert list(compare(*two, {}))
    assert list(compare(*two, may_swap)) == []
    _rewrite("windows/1.jsonl", "Two.", "Three.")(two[1])
    assert list(compare(*two, may_swap))


def test_a_long_run_of_one_letter_still_counts(tmp_path: Path) -> None:
    one = _recording(tmp_path / "one", CHAT_A, answer="z" * 100_000)
    other = _recording(tmp_path / "other", CHAT_B, answer="z" * 100_001)
    assert list(compare(one, one, {})) == []
    assert list(compare(one, other, {}))


def test_a_line_that_was_cut_off_is_compared_as_text(two: tuple[Path, Path]) -> None:
    for folder in two:
        (folder / "after/data/events.jsonl").write_text('{"type": "ping"}\n{"type": "assist')
    may_swap = {"cost_update": "told beside the answer"}
    assert list(compare(*two, may_swap)) == []
    (two[1] / "after/data/events.jsonl").write_text('{"type": "ping"}\n{"type": "use')
    assert list(compare(*two, may_swap))


def test_compare_never_says_nothing(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A wrong folder, a job that is gone and one that is missing are not taken for equal."""
    with pytest.raises(SystemExit, match="no recordings"):
        main(["compare", str(tmp_path / "typo"), str(tmp_path / "typos")])
    for folder, name in ((two[0], "one"), (two[1], "other")):
        (tmp_path / "runs" / name).mkdir(parents=True)
        folder.rename(tmp_path / "runs" / name / "a-job-that-is-gone")
    runs = [str(tmp_path / "runs/one"), str(tmp_path / "runs/other")]
    assert main(["compare", *runs]) == 1
    assert "a-job-that-is-gone: there is no such job" in capsys.readouterr().out
    assert main(["compare", *runs, "stop-in-an-answer"]) == 1
    assert "stop-in-an-answer: in neither" in capsys.readouterr().out


def test_a_receipt_may_lie_elsewhere_but_not_be_missing(two: tuple[Path, Path]) -> None:
    receipt = {"type": "user_message_accepted", "session_id": CHAT_A, "message_id": "m-1"}
    for folder, chat, place in ((two[0], CHAT_A, 1), (two[1], CHAT_B, 3)):
        path = folder / "windows/1.jsonl"
        lines = path.read_text().splitlines()
        row = {"at": 1, "from": "engine", "message": {**receipt, "session_id": chat}}
        path.write_text("\n".join([*lines[:place], json.dumps(row), *lines[place:]]) + "\n")
    assert list(compare(*two, {})) == []
    _rewrite("windows/1.jsonl", '"user_message_accepted"', '"ping"')(two[1])
    ((place_told, told),) = compare(*two, {})
    assert "user_message_accepted" in place_told
    assert "only in the first" in told


# -- the stand-in model --------------------------------------------------------------


class _Asked:
    """A stand-in on a free port, and what a client reads from it."""

    def __init__(self, server: StandIn, port: int, trouble: list[str]) -> None:
        self.server, self.port, self.trouble = server, port, trouble

    async def ask(self, content: str, *, stream: bool = True) -> bytes:
        body = {"model": "m", "stream": stream, "tools": [{"function": {"name": "t"}}]}
        body |= {"messages": [{"role": "user", "content": content}]}
        raw = json.dumps(body).encode()
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(b"POST /v1/chat/completions HTTP/1.1\r\nConnection: close\r\n")
        writer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
        got = b""
        while not got.endswith((b"0\r\n\r\n", b"}")) and (part := await reader.read(65536)):
            got += part
        writer.close()
        await writer.wait_closed()
        return got


@pytest.fixture
async def asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Asked]:
    with closing(socket.create_server(("127.0.0.1", 0))) as free:
        port = int(free.getsockname()[1])
    monkeypatch.setattr(model, "FIRST_PORT", port)
    trouble: list[str] = []
    recording = Recording(tmp_path)
    server = StandIn(recording, trouble.append)
    await server.start()
    yield _Asked(server, port, trouble)
    await server.stop()
    recording.close()


async def test_the_pieces_of_an_answer_stay_pieces(asked: _Asked) -> None:
    asked.server.will(say(think("Hm."), "One. ", "Two."), together(call("a", x=1), call("b")))
    told = await asked.ask("Hello")
    for piece in (b'"reasoning_content": "Hm."', b'"One. "', b'"Two."'):
        assert piece in told
    assert b'"finish_reason": "stop"' in told
    tools = await asked.ask("Go on")
    assert b"call_2_0" in tools
    assert b"call_2_1" in tools
    assert b'"finish_reason": "tool_calls"' in tools
    assert asked.trouble == []


async def test_half_a_sign_is_sent_as_a_server_can_send_it(asked: _Asked) -> None:
    """It has no bytes of its own, so it comes as JSON writes it."""
    asked.server.will(say("A leaf: ", "\ud83c", "\udf31"))
    told = await asked.ask("Draw a leaf.")
    assert (b'"\\ud83c"' in told, b'"\\udf31"' in told) == (True, True)


async def test_an_answer_waits_until_the_job_says_go(asked: _Asked) -> None:
    asked.server.will(say("One. ", wait("half"), "Two."))
    reading = asyncio.create_task(asked.ask("Hello"))
    await asked.server.waits("half")
    assert not reading.done()
    asked.server.go_on("half")
    assert b"Two." in await reading


async def test_errors_cuts_and_slowness(asked: _Asked) -> None:
    asked.server.will(refuse(402, "no money left"), say("One. ", cut()), say(pause(0.01), "Slow."))
    assert (await asked.ask("a")).startswith(b"HTTP/1.1 402")
    half = await asked.ask("b")
    assert b"One. " in half
    assert b'finish_reason": "' not in half
    assert b"Slow." in await asked.ask("c")


async def test_a_request_that_asks_for_no_stream(asked: _Asked) -> None:
    asked.server.will(say("One. ", "Two."))
    assert b'"content": "One. Two."' in await asked.ask("Hello", stream=False)


async def test_a_conversation_that_drifted_is_loud(asked: _Asked) -> None:
    def in_spanish(request: Request) -> bool:
        return "Hola" in request.text

    asked.server.will(say("a", asked="Bye"), say("b", asked=in_spanish))
    await asked.ask("Hello")
    await asked.ask("Hello")
    assert "request 1 does not say 'Bye'" in asked.trouble[0]
    assert "in_spanish" in asked.trouble[1]
    assert b"HTTP/1.1 400" in await asked.ask("Hello")
    assert "once more than the job has answers for" in asked.trouble[2]


async def test_answers_beside_the_others(asked: _Asked) -> None:
    asked.server.will(say("main"))
    asked.server.when(lambda r: "aside" in r.text, say("beside"))
    assert b"beside" in await asked.ask("aside")
    assert b"main" in await asked.ask("Hello")
    assert asked.server.left() == 0


# -- the box -------------------------------------------------------------------------


def _in_box(folder: Path, script: str, *engine: str) -> tuple[list[str], str]:
    """What a script says in a box of its own that shows *engine*: its lines, and its errors."""
    if lack := box.missing():
        pytest.skip(lack)
    byte_code = folder / "byte-code"
    byte_code.mkdir(parents=True)
    words = box.command(folder / "job", box.shown(engine), ["sh", "-c", script], byte_code)
    done = subprocess.run(words, capture_output=True, text=True, check=False)
    return done.stdout.splitlines(), done.stderr


def test_the_box_shows_nothing_of_this_computer(tmp_path: Path) -> None:
    (tmp_path / "mine.txt").write_text("mine")
    who, _ = _in_box(tmp_path / "1", "echo $HOME; id -un; hostname; ls -A /home/person /tmp")
    assert who[:3] == ["/home/person", "person", "desk"]
    _, told = _in_box(tmp_path / "2", f"cat {tmp_path}/mine.txt")
    assert "No such file" in told
    _, told = _in_box(tmp_path / "3", f"touch /usr/x /etc/x /x {box.CORE}/x")
    assert told.count("Read-only file system") == 4
    # Of the folders above the runner's own only the way to it is there.
    seen, _ = _in_box(tmp_path / "4", f"ls -A {box.CORE.parent}")
    assert seen == ["core"]


def test_an_engine_in_tmp_is_seen(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        engine = Path(folder, "bin/engine")
        engine.parent.mkdir()
        engine.write_text("here")
        said, told = _in_box(tmp_path / "1", f"cat {engine}; touch {engine}", str(engine))
    assert said == ["here"], told
    assert "Read-only file system" in told


def test_a_program_of_the_job_comes_first(tmp_path: Path) -> None:
    ours = "mkdir ~/bin; printf '#!/bin/sh\\necho ours' > ~/bin/git; chmod +x ~/bin/git; git"
    said, told = _in_box(tmp_path / "1", ours)
    assert said == ["ours"], told


def test_the_box_reaches_no_server_of_this_computer(tmp_path: Path) -> None:
    with closing(socket.create_server(("127.0.0.1", 0))) as outside:
        port = outside.getsockname()[1]
        _, told = _in_box(tmp_path / "1", f"bash -c 'echo hello > /dev/tcp/127.0.0.1/{port}'")
        assert "Connection refused" in told
    # And the addresses it has are its own: loopback and the phone's.
    lines, _ = _in_box(tmp_path / "2", "ip -o addr")
    assert {line.split()[1] for line in lines} == {"lo", box.PHONE_INTERFACE}


def test_a_known_fault_hides_no_other(tmp_path: Path) -> None:
    marked = replace(
        next(iter(every().values())), known_fault={"Two. is missing": "Words get lost: seen in 5/5"}
    )
    fault = marked.fault("the answer: Two. is missing in 'One. '")
    assert fault == "Words get lost: seen in 5/5"
    assert marked.fault("the answer: One. is missing") == ""
    facts = {"good": False, "why": "Two. is missing", "known_fault": fault}
    red = Result(marked, facts, tmp_path)
    assert red.known
    assert red.told().startswith("known ")
    assert not Result(marked, {**facts, "known_fault": ""}, tmp_path).known
    good = Result(marked, {"good": True, "why": "", "known_fault": ""}, tmp_path)
    assert "did not show" in good.told()


def test_an_engine_that_does_not_start_is_told(tmp_path: Path) -> None:
    if lack := box.missing():
        pytest.skip(lack)
    first = next(iter(every().values()))
    with running([first], How(engine=("/bin/false",), keep=tmp_path)) as runs:
        result = runs.results[first.name].result()
    assert not result.good
    assert result.facts["why"] == "the engine ended at once, with 1"
