"""Tests for content search and path globs (TD-5102).

Covers the acceptance criteria: ``fs_grep`` with regex, path, glob, case
flag, context lines and the files / content / count modes; capped results
with a truncation note; ``.gitignore`` honoured; Class A inside the wall
and refused outside it; ``fs_list`` path globs, modified-time sort and a
stated truncation; and the base-prompt nudge toward the search tools.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import regex

from tests.refusals import refused
from tests.test_read_tools import make_dispatcher
from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier
from tstd.context.prompt import BASE_SYSTEM_PROMPT
from tstd.tools import (
    build_decision_request,
    create_registry,
    fs_grep,
    fs_list,
    handlers,
    search,
)
from tstd.tools.delegate import WORKER_CHILD_TOOLS
from tstd.tools.results import HandlerRefusal
from tstd.tools.search import MAX_FILE_BYTES, grep
from tstd.tools.search_files import glob_matcher
from tstd.tools.search_pattern import across_lines


def _tree(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            p.write_bytes(body)
        else:
            p.write_text(body)


# ── glob dialect ─────────────────────────────────────────────────────────


class TestGlobMatcher:
    def test_name_glob_matches_at_any_depth(self) -> None:
        m = glob_matcher("*.py")
        assert m("a.py") and m("pkg/sub/b.py")
        assert not m("a.pyc") and not m("py/readme.md")

    def test_double_star_matches_zero_or_more_folders(self) -> None:
        m = glob_matcher("src/**/*.ts")
        assert m("src/a.ts") and m("src/x/y/z.ts")
        assert not m("lib/a.ts") and not m("src/a.tsx")

    def test_single_star_stays_in_one_folder(self) -> None:
        m = glob_matcher("src/*.ts")
        assert m("src/a.ts")
        assert not m("src/x/a.ts")

    def test_braces_question_and_negated_class(self) -> None:
        assert glob_matcher("*.{ts,svelte}")("ui/App.svelte")
        assert glob_matcher("v?.txt")("v1.txt") and not glob_matcher("v?.txt")("v10.txt")
        assert glob_matcher("[!a]*.md")("b.md") and not glob_matcher("[!a]*.md")("a.md")

    def test_leading_dot_slash_is_dropped(self) -> None:
        assert glob_matcher("./docs/*.md")("docs/x.md")


# ── grep: modes, flags, caps ─────────────────────────────────────────────


class TestGrep:
    def test_files_mode_lists_matching_files(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.py": "def foo():\n", "b.py": "x = 1\n", "c/d.py": "foo()\n"})
        assert grep(tmp_path, r"foo") == "a.py\nc/d.py"

    def test_content_mode_numbers_lines(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.py": "one\nfoo two\nthree\nfoo four\n"})
        out = grep(tmp_path, "foo", output_mode="content")
        assert out == "a.py:2: foo two\na.py:4: foo four"

    def test_context_lines_marked_and_separated(self, tmp_path: Path) -> None:
        body = "\n".join(f"l{i}" for i in range(1, 11)) + "\n"
        body = body.replace("l2\n", "hit\n").replace("l9\n", "hit\n")
        _tree(tmp_path, {"a.txt": body})
        out = grep(tmp_path, "hit", output_mode="content", context=1)
        assert out.splitlines() == [
            "a.txt-1- l1",
            "a.txt:2: hit",
            "a.txt-3- l3",
            "--",
            "a.txt-8- l8",
            "a.txt:9: hit",
            "a.txt-10- l10",
        ]

    def test_count_mode(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.py": "x\nx\n", "b.py": "x\n", "c.py": "y\n"})
        assert grep(tmp_path, "x", output_mode="count") == "a.py:2\nb.py:1"

    def test_case_flag(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.txt": "Hello\n"})
        assert grep(tmp_path, "hello") == "(no matches)"
        assert grep(tmp_path, "hello", case_insensitive=True) == "a.txt"

    def test_glob_filter(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"src/a.ts": "foo\n", "src/b.py": "foo\n", "lib/c.ts": "foo\n"})
        assert grep(tmp_path, "foo", glob="src/**/*.ts") == "src/a.ts"
        assert grep(tmp_path, "foo", glob="*.ts") == "lib/c.ts\nsrc/a.ts"

    def test_single_file_path(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.txt": "x\nfoo\n", "b.txt": "foo\n"})
        assert grep(tmp_path / "a.txt", "foo", output_mode="content") == "a.txt:2: foo"

    def test_results_capped_with_truncation_note(self, tmp_path: Path) -> None:
        _tree(tmp_path, {f"f{i:02}.txt": "hit\n" for i in range(12)})
        out = grep(tmp_path, "hit", max_results=5)
        lines = out.splitlines()
        assert lines[:5] == [f"f{i:02}.txt" for i in range(5)]
        assert "truncated: showing the first 5 of 12 files" in lines[-1]

    def test_content_cap_counts_matching_lines(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.txt": "hit\n" * 7})
        out = grep(tmp_path, "hit", output_mode="content", max_results=3)
        assert out.count("a.txt:") == 3
        assert "showing the first 3 of 7 matching lines" in out

    def test_no_matches_and_bad_regex_and_bad_mode(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.txt": "x\n"})
        assert grep(tmp_path, "zzz") == "(no matches)"
        with pytest.raises(HandlerRefusal, match=r"^Error: invalid regex"):
            grep(tmp_path, "(")
        with pytest.raises(HandlerRefusal, match=r"^Error: output_mode"):
            grep(tmp_path, "x", output_mode="lines")
        with pytest.raises(HandlerRefusal, match=r"^Error: path not found"):
            grep(tmp_path / "missing", "x")

    def test_binary_and_oversized_files_skipped(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"bin.dat": b"hit\0\x01\x02", "ok.txt": "hit\n"})
        (tmp_path / "big.log").write_text("hit\n" + "x" * MAX_FILE_BYTES)
        out = grep(tmp_path, "hit").splitlines()
        assert out[0] == "ok.txt" and len(out) == 2
        assert "(big.log;" in out[1] and "(bin.dat)" in out[1]

    def test_long_lines_clipped(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"min.js": "hit" + "x" * 1000 + "\n"})
        out = grep(tmp_path, "hit", output_mode="content")
        assert out.endswith(" …") and len(out) < 400

    def test_walk_skips_ignored_folders_outside_git(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"node_modules/x/a.js": "hit\n", ".venv/b.py": "hit\n", "c.py": "hit\n"})
        out = grep(tmp_path, "hit").splitlines()
        assert out[0] == "c.py" and len(out) == 2
        assert "2 ignored paths (.venv/, node_modules/;" in out[1]

    @pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
    def test_gitignore_honoured(self, tmp_path: Path) -> None:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        _tree(
            tmp_path,
            {
                ".gitignore": "build/\n*.log\n",
                "build/out.js": "hit\n",
                "x.log": "hit\n",
                "src/a.py": "hit\n",
            },
        )
        # Untracked but not ignored files are searched too.
        out = grep(tmp_path, "hit").splitlines()
        assert out[0] == "src/a.py" and len(out) == 2
        assert "2 ignored paths (build/, x.log;" in out[1]

    @pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
    @pytest.mark.skipif(os.name == "nt", reason="the hook below is a POSIX shell command")
    def test_repo_config_cannot_run_a_command(self, tmp_path: Path) -> None:
        """fs_grep auto-runs (TD-5141), so git must not run core.fsmonitor
        from a planted nested .git or a committed bare-repo folder."""
        marker = tmp_path / "ran"
        hook = f'fsmonitor = "touch {marker}; false"'
        ws = tmp_path / "ws"
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        _tree(ws, {"src/a.py": "hit\n", "sub/b.py": "hit\n", "vendor/lib/c.py": "hit\n"})
        nested = ws / "sub" / ".git"
        for d in ("objects", "refs"):
            (nested / d).mkdir(parents=True)
        (nested / "HEAD").write_text("ref: refs/heads/main\n")
        (nested / "config").write_text(f"[core]\n\trepositoryformatversion = 0\n\t{hook}\n")
        bare = ws / "vendor" / "lib"
        for d in ("objects", "refs"):
            (bare / d).mkdir()
        (bare / "HEAD").write_text("ref: refs/heads/main\n")
        (bare / "config").write_text(
            f"[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tworktree = .\n\t{hook}\n"
        )
        assert grep(ws / "sub", "hit") == "b.py"
        assert "c.py" in grep(ws / "vendor" / "lib", "hit")
        assert not marker.exists()

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
    def test_a_link_to_itself_does_not_end_the_search(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.txt": "hit\n", "z.txt": "hit\n"})
        (tmp_path / "b.txt").symlink_to(tmp_path / "b.txt")
        assert grep(tmp_path, "hit").splitlines()[:2] == ["a.txt", "z.txt"]

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
    def test_link_out_of_the_root_is_not_followed(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (tmp_path / "secret.txt").write_text("hit\n")
        (ws / "in.txt").write_text("hit\n")
        (ws / "link.txt").symlink_to(tmp_path / "secret.txt")
        out = grep(ws, "hit")
        assert out.splitlines()[0] == "in.txt"
        assert "link.txt" not in out.splitlines()
        assert "skipped 1 linked file" in out

    async def test_async_handler_passes_arguments(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.py": "Foo\n"})
        out = await fs_grep(None, "foo", str(tmp_path), case_insensitive=True, output_mode="count")
        assert out == "a.py:1"


# ── a pattern that backtracks cannot hang the turn or the daemon ─────────

# Exponential for a backtracking engine: every split of the a's into
# "a" and "aa" is tried before the "!" fails the match.
_BACKTRACKS = r"(a|aa)+$"
_BAD_LINE = "a" * 60 + "!"


def _looking(
    pattern: str, *, stop: threading.Event | None = None, seconds: float = 60.0
) -> search._Search:
    across = across_lines(pattern, 0)
    assert across is not None
    deadline = time.monotonic() + seconds
    return search._Search(across.compiled, across, deadline, stop, context=0, first_only=False)


class TestSlowPatterns:
    def test_a_backtracking_pattern_stops_with_what_it_found(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(search, "LINE_MATCH_SECONDS", 0.2)
        _tree(tmp_path, {"a.txt": "aaaa\n", "b.txt": f"{_BAD_LINE}\n", "c.txt": "aa\n"})
        started = time.monotonic()
        out = grep(tmp_path, _BACKTRACKS, output_mode="content")
        assert time.monotonic() - started < 5.0
        assert "a.txt:1: aaaa" in out
        assert "c.txt" not in out  # the search stopped at b.txt
        assert "took over 0.2 s on b.txt:1" in out
        assert "simplify" in out

    def test_a_search_has_an_overall_time_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(search, "MAX_SEARCH_SECONDS", 0.0)
        _tree(tmp_path, {"a.txt": "hit\n"})
        out = grep(tmp_path, "hit")
        assert "stopped after 0 s" in out

    async def test_the_event_loop_runs_while_a_line_is_matched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(search, "LINE_MATCH_SECONDS", 1.0)
        _tree(tmp_path, {"b.txt": f"{_BAD_LINE}\n"})
        ticks = 0

        async def tick() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        ticker = asyncio.ensure_future(tick())
        try:
            out = await fs_grep(None, _BACKTRACKS, str(tmp_path))
        finally:
            ticker.cancel()
        assert "took over 1 s" in out
        # The match runs outside the GIL; the loop kept ticking meanwhile.
        assert ticks >= 20

    async def test_stopping_the_turn_ends_the_search(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(search, "LINE_MATCH_SECONDS", 1.5)
        _tree(tmp_path, {f"b{n}.txt": f"{_BAD_LINE}\n" for n in range(5)})

        class _Session:
            def __init__(self) -> None:
                self.stop = asyncio.Event()

            async def wait_for_turn_abort(self) -> None:
                await self.stop.wait()

        session = _Session()
        asyncio.get_running_loop().call_later(0.2, session.stop.set)
        started = time.monotonic()
        out = await fs_grep(session, _BACKTRACKS, str(tmp_path))
        assert time.monotonic() - started < 1.0
        assert out.startswith("Search stopped")

    @pytest.mark.parametrize("why", ["stop", "limit"])
    def test_a_file_without_the_word_ends_early_too(self, why: str) -> None:
        # No line can match, so the pattern itself is never run on a block.
        stop = threading.Event()
        looking = _looking("cherry", stop=stop, seconds=0.0 if why == "limit" else 60.0)
        if why == "stop":
            stop.set()
        hits, judged, halt = looking.judge(["pear"] * 100, "big.log", 201)
        assert (hits, judged) == ([], 0)
        said = search.STOPPED if why == "stop" else "stopped after 30 s at big.log:201;"
        assert halt is not None and said in halt

    def test_looking_for_very_many_words_counts_as_time_spent(self) -> None:
        # Longer than line by line: the search has to notice and go back to that.
        looking = _looking("|".join(f"cherry{n}" for n in range(5_000)))
        before = looking.ahead
        assert looking.at_once(["pear"] * 12_000, []) == 12_000
        assert looking.ahead < before


# ── many lines at once ───────────────────────────────────────────────────

# Every way a line can end, lines that are empty, and letters whose capital is
# another letter, two letters or none.
_ODD_TEXT = (
    "foo bar\nfoo\r\n\n  \n\tfoo  \r\nbar foo\rfoo\x0bbar\x0cx = f(1)\x1cfoo\x85K k \u212a\u2028"
    'a "b\n" c\n(\n)\nß \u1e9e ss \u017f\r\n\u0130 i \u0131 I\n中 😀 e\u0301\n\ufefffoo\n'
    "foo\\n{2} [x]\n12-34\n\n\nfoo"
)

_PATTERNS = [
    *("foo", "^foo", "foo$", "^foo$", r"\Afoo", r"foo\Z", "^$", "^", "$", "", "x*", r"\b", r"\B"),
    *(r"\bfoo\b", r"\s+$", r"^\s*$", r"^\s+", r"foo\s", r"foo\s*bar", r"\W", r"\D+", r"\S+$", ".*"),
    *("[^a-z]", "[^a-z]+$", "[^-]$", "[^]]$", r"[\s\S]*k", r"[\n ]", r"[\t-\r]", r"[^\w-]"),
    *("foo\n", r"foo\nbar", r"foo\r", r"(\n|bar)", r"\x0a", r"\u000a|K", '"[^"]*"', r"\([^)]*\)"),
    *(r"foo(?!\s)", "foo(?!.)", r"foo(?=\s|$)", r"foo(?=\s)", r"(?<=\s)foo", r"(?<!\s)foo"),
    *("(?<!^)foo", r"(?<=^|\s)bar", r"foo\s*+$", r"(?>\s*)$", r"(\w)\1", r"(?P<a>\w)(?P=a)"),
    *(r"\s{2,}", r"\s{1,2}?$", "(?s)foo.*", "(?s).", "(?m)^bar", "(?i)k", "(?i)ß", "(?i)[^k]$"),
    *("(?is)i.*I", "\u0131|\u0130", r"\w+\s*=\s*\w+\("),
    # Which words must be there: not those of (a|b)?, of a lookaround, or beside an empty branch.
    *("(bar|x) =", "(bar|zzz)? foo", "zz*|bar", "fo*b*$", "12(?!x)|zz(?=y)", "(?:foo|(b|zz)ar)$"),
    *("zzz|", "(?=foo)", "(zz|x*)y?", r"f\(1\)|\[x\]", "zz{0}bar", "(?P<w>foo|zz)+bar", "zzz|yyy"),
    # Not certain in a block, so matched line by line.
    *("(?i:K)", "(?x) f o o", r"\Gfoo", r"\p{Lu}", "(?:foo){e<=1}", "[[:space:]]$", r"\R"),
]


_NOT_CERTAIN = [
    *("(?i:a)", "(?-i:a)", "a(?i)b", "(?x)a", "(?a)a", "(?V1)a", "(?r)a", "(?#x)a", "(?|a|b)"),
    *("(?R)", "(a)(?(1)b|c)", "(*FAIL)", r"\Ga", r"a\K", r"\R", r"\X", r"\p{L}", r"\N{SPACE}"),
    *(r"\012", r"(a)\12", "[[:alpha:]]", "[[a]", r"[\p{L}]", "(?:a){e<=1}", "a{e}", "a{1<=e}"),
    *("[^a]|[^b]", "x(b|[^a]|[^1])"),
]


class TestManyLinesAtOnce:
    """TD-5577: a block of lines is searched in one go; the answer is that of each line."""

    @pytest.mark.parametrize("read_chars", [1, 9, 1 << 16])
    @pytest.mark.parametrize("flags", [0, regex.IGNORECASE])
    def test_the_hits_are_those_of_each_line_by_itself(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: int, read_chars: int
    ) -> None:
        monkeypatch.setattr(search, "_READ_CHARS", read_chars)
        (tmp_path / "odd.txt").write_bytes(_ODD_TEXT.encode())
        lines = _ODD_TEXT.splitlines()
        for pattern in _PATTERNS:
            alone = regex.compile(pattern, flags)
            hits = [f"odd.txt:{n}: {text}" for n, text in enumerate(lines, 1) if alone.search(text)]
            out = grep(
                tmp_path / "odd.txt", pattern, case_insensitive=bool(flags), output_mode="content"
            )
            assert out == ("\n".join(hits) or "(no matches)"), pattern

    def test_a_set_the_engine_takes_for_any_character_stays_in_its_line(
        self, tmp_path: Path
    ) -> None:
        # It should match nothing; at the end of a line it must not take the break.
        _tree(tmp_path, {"a.txt": "foo\nfoo x\nfoo\n"})
        out = grep(tmp_path, r"foo[^\s\S]", output_mode="count")
        assert out in ("a.txt:1", "(no matches)")

    @pytest.mark.parametrize("pattern", ["foo", r"\s+$", "^$", "(?x)foo"])
    def test_a_block_that_takes_too_long_changes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str
    ) -> None:
        (tmp_path / "odd.txt").write_bytes((_ODD_TEXT * 50).encode())
        ways = [
            {"output_mode": "content", "context": 2, "max_results": 30},
            {"output_mode": "count"},
            {"output_mode": "files"},
        ]
        before = [grep(tmp_path, pattern, **way) for way in ways]
        monkeypatch.setattr(search, "BLOCK_MATCH_SECONDS", 1e-9)
        assert [grep(tmp_path, pattern, **way) for way in ways] == before

    def test_a_line_that_backtracks_is_named_and_what_came_before_is_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(search, "LINE_MATCH_SECONDS", 0.2)
        _tree(tmp_path, {"a.txt": f"b\naa\nb\nc\n{_BAD_LINE}\naa\n"})
        out = grep(tmp_path, _BACKTRACKS, output_mode="content", context=3)
        shown, note = out.split("\n… ")
        assert shown == "a.txt-1- b\na.txt:2: aa\na.txt-3- b\na.txt-4- c"
        assert "took over 0.2 s on a.txt:5" in note

    def test_it_takes_a_fraction_of_the_time(self, tmp_path: Path) -> None:
        _tree(tmp_path, {f"{n}.txt": "some text on a line\n" * 20_000 for n in range(10)})

        def seconds(pattern: str) -> float:
            started = time.process_time()
            assert grep(tmp_path, pattern) == "(no matches)"
            return time.process_time() - started

        # The second one is not certain in a block: each line by itself.
        assert seconds("needle") * 4 < seconds("(?x)needle")

    @pytest.mark.parametrize("pattern", _NOT_CERTAIN)
    def test_what_is_not_certain_is_left_to_each_line(self, pattern: str) -> None:
        assert across_lines(pattern, 0) is None


# ── folders that can't be opened ─────────────────────────────────────────


def _git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(root), *arguments], check=True)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a folder that can be shut"
)
class TestShutFolders:
    """TD-5501: "no matches" was said of a folder nobody had looked into."""

    @pytest.fixture(params=["plain", "git"])
    def root(self, request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
        _tree(tmp_path, {"open/a.txt": "needle\n", "shut/b.txt": "needle\n"})
        if request.param == "git":
            _git(tmp_path, "init", "-q")
        (tmp_path / "shut").chmod(0)
        yield tmp_path
        (tmp_path / "shut").chmod(0o755)

    async def test_a_search_above_one_names_it(self, root: Path) -> None:
        out = await fs_grep(None, "needle", str(root))
        assert "open/a.txt" in out
        assert "1 unreadable folder (shut/)" in out

    async def test_a_search_of_one_is_an_error(self, root: Path) -> None:
        out = await refused(fs_grep(None, "needle", str(root / "shut")))
        assert "cannot be opened" in out

    async def test_a_tracked_file_in_one_is_named(self, root: Path) -> None:
        if not (root / ".git").exists():
            pytest.skip("only git lists a file it cannot reach")
        (root / "shut").chmod(0o755)
        await asyncio.to_thread(_git, root, "add", ".")
        (root / "shut").chmod(0)
        out = await fs_grep(None, "needle", str(root))
        assert "open/a.txt" in out
        assert "shut/" in out


async def test_a_search_cut_short_still_says_what_git_ignores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ignored paths are known before the first file is read."""
    monkeypatch.setattr(search, "MAX_FILES_SCANNED", 1)
    _tree(tmp_path, {"a.txt": "needle\n", "b.txt": "needle\n", "x.log": "needle\n"})
    _tree(tmp_path, {".gitignore": "*.log\n"})
    await asyncio.to_thread(_git, tmp_path, "init", "-q")
    out = await fs_grep(None, "needle", str(tmp_path))
    assert "stopped after scanning 1 files" in out
    assert "1 ignored path (x.log" in out


# ── registry, classification, dispatch ───────────────────────────────────


class TestFsGrepGate:
    def test_registered_as_parallel_safe_read_tool(self) -> None:
        tool = create_registry().get("fs_grep")
        assert tool is not None
        assert tool.side_effect_class == "auto"
        assert tool.parallel_safe and not tool.mutates
        assert tool.path_fields == ("path",)

    def test_classified_like_fs_read_inside_the_wall(self, tmp_path: Path) -> None:
        """Inside the wall fs_grep is static Class A, the same rule as fs_read
        (TD-5141), so it auto-runs with no worker call.  Shell search can
        never be model-granted A (shell-floor), which is what this fixes."""
        registry = create_registry()
        classifier = DecisionClassifier(Boundary(workspace_root=tmp_path))
        grep_req = build_decision_request(
            registry.get("fs_grep"), {"pattern": "x", "path": str(tmp_path / "src")}
        )
        read_req = build_decision_request(
            registry.get("fs_read"), {"path": str(tmp_path / "src" / "a.py")}
        )
        for req in (grep_req, read_req):
            decision = classifier.classify(req)
            assert decision.decision_class is DecisionClass.A
            assert decision.rule is not None and decision.rule.id == "builtin-read"
        shell_req = build_decision_request(registry.get("shell"), {"command": "grep -rn x src"})
        assert classifier.classify(shell_req).decision_class is DecisionClass.B

    async def test_policy_rule_lets_it_run_without_asking(self, tmp_path: Path) -> None:
        from tstd.policy import PolicyConfig, PolicyRule, resolve_explained

        config = PolicyConfig(rules=[PolicyRule(tool="fs_grep", args="**", effect="auto")])
        tool = create_registry().get("fs_grep")
        decision = resolve_explained(
            config, tool, {"pattern": "x", "path": str(tmp_path)}, DecisionClass.B
        )
        assert decision.effect == "auto"

    def test_outside_the_wall_is_not_class_a(self, tmp_path: Path) -> None:
        tool = create_registry().get("fs_grep")
        request = build_decision_request(tool, {"pattern": "x", "path": "/etc"})
        decision = DecisionClassifier(Boundary(workspace_root=tmp_path)).classify(request)
        assert decision.decision_class is DecisionClass.C

    async def test_dispatched_in_workspace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _tree(tmp_path, {"docs/a.md": "needle\n"})
        dispatcher = make_dispatcher(tmp_path)
        monkeypatch.chdir(tmp_path.parent)
        result = await dispatcher.dispatch(
            "c1", "fs_grep", {"pattern": "needle", "path": ".", "output_mode": "content"}
        )
        assert result.status == "success", result.output
        assert result.output == "docs/a.md:1: needle"

    async def test_outside_workspace_grep_gated_and_refused_in_autonomy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (tmp_path / "secret.txt").write_text("needle\n")
        dispatcher = make_dispatcher(ws)
        monkeypatch.chdir(ws)
        # Interactive approval allows outside-workspace grep (Class C).
        approved = await dispatcher.dispatch("c1", "fs_grep", {"pattern": "needle", "path": ".."})
        assert approved.status == "success"
        assert approved.decision_class is DecisionClass.C
        assert "secret.txt" in approved.output
        # Autonomy still refuses outside-workspace grep unconditionally.
        dispatcher.autonomy_fn = lambda: True
        result = await dispatcher.dispatch("c2", "fs_grep", {"pattern": "needle", "path": ".."})
        assert result.status == "error"
        assert result.error_code == "boundary_refusal"

    def test_worker_child_can_search(self) -> None:
        assert "fs_grep" in WORKER_CHILD_TOOLS

    def test_base_prompt_points_at_the_search_tools(self) -> None:
        assert "fs_grep" in BASE_SYSTEM_PROMPT
        assert "not shell grep" in BASE_SYSTEM_PROMPT


# ── fs_list: path globs, sort, truncation ────────────────────────────────


class TestFsListGlobs:
    async def test_path_glob_implies_recursive(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"src/a.ts": "", "src/x/b.ts": "", "src/x/c.py": "", "lib/d.ts": ""})
        out = await fs_list(None, str(tmp_path), pattern="src/**/*.ts")
        assert out == "src/a.ts\nsrc/x/b.ts"

    async def test_name_glob_without_recursive_stays_shallow(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.py": "", "pkg/b.py": ""})
        assert await fs_list(None, str(tmp_path), pattern="*.py") == "a.py"
        assert (
            await fs_list(None, str(tmp_path), pattern="*.py", recursive=True) == "a.py\npkg/b.py"
        )

    async def test_sort_by_modified_newest_first(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"old.txt": "", "new.txt": "", "mid.txt": ""})
        for i, name in enumerate(["old.txt", "mid.txt", "new.txt"]):
            os.utime(tmp_path / name, (1_000_000 + i * 100, 1_000_000 + i * 100))
        out = await fs_list(None, str(tmp_path), sort="modified")
        assert out == "new.txt\nmid.txt\nold.txt"

    async def test_bad_sort_is_an_error(self, tmp_path: Path) -> None:
        assert (await refused(fs_list(None, str(tmp_path), sort="size"))).startswith("Error: sort")

    async def test_stopping_the_turn_ends_the_listing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Both halves: the result comes back at once, and the walk really ends."""
        _tree(tmp_path, {f"d{n:03}/f.txt": "" for n in range(300)})
        walked: list[str] = []
        ended = threading.Event()
        real_walk = os.walk

        def slow_walk(top: str, **kwargs: Any) -> Iterator[tuple[str, list[str], list[str]]]:
            try:
                for entry in real_walk(top, **kwargs):
                    walked.append(entry[0])
                    time.sleep(0.02)
                    yield entry
            finally:
                ended.set()

        monkeypatch.setattr(handlers.os, "walk", slow_walk)

        class _Session:
            def __init__(self) -> None:
                self.stop = asyncio.Event()

            async def wait_for_turn_abort(self) -> None:
                await self.stop.wait()

        session = _Session()
        asyncio.get_running_loop().call_later(0.2, session.stop.set)
        started = time.monotonic()
        out = await fs_list(session, str(tmp_path), recursive=True)
        assert time.monotonic() - started < 2.0  # the whole walk takes 6 s
        assert out == "Listing stopped: the user stopped the turn."
        assert await asyncio.to_thread(ended.wait, 2.0)
        assert 0 < len(walked) < 300

    async def test_a_listing_nobody_stops_is_whole(self, tmp_path: Path) -> None:
        class _Session:
            async def wait_for_turn_abort(self) -> None:
                await asyncio.Event().wait()

        _tree(tmp_path, {"a/x.txt": "", "b.txt": ""})
        assert await fs_list(_Session(), str(tmp_path), recursive=True) == "a/\na/x.txt\nb.txt"

    def test_truncation_is_stated(self, tmp_path: Path) -> None:
        from tstd.tools.handlers import _list_dir

        _tree(tmp_path, {f"f{i}.txt": "" for i in range(5)})
        out = _list_dir(tmp_path, "*", False, limit=3)
        lines = out.splitlines()
        assert lines[:3] == ["f0.txt", "f1.txt", "f2.txt"]
        assert lines[3] == "… [truncated: showing 3 of 5 entries; narrow the path or pattern]"
