"""The read tools say what they left out, and a failure is an error (TD-5501).

A folder that isn't listed, a file that wasn't searched and a page that
couldn't be fetched all used to look like a normal answer.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_read_tools import make_dispatcher
from tstd.tools import create_registry, fs_grep, fs_list
from tstd.tools import web_search as search_mod
from tstd.tools.search import MAX_FILE_BYTES, grep

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
as_a_user = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs a file its reader may not open"
)


def _tree(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)


class TestFoldersAreListed:
    async def test_folders_come_first_with_a_slash(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"src/a.py": "", "docs/x/y.md": "", "a.txt": "", "z.txt": ""})
        assert await fs_list(None, str(tmp_path)) == "docs/\nsrc/\na.txt\nz.txt"

    async def test_a_folder_of_folders_is_not_no_matches(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"one/a": "", "two/b": ""})
        assert await fs_list(None, str(tmp_path)) == "one/\ntwo/"

    async def test_a_recursive_list_puts_each_folder_above_what_is_in_it(
        self, tmp_path: Path
    ) -> None:
        _tree(tmp_path, {"src/a.py": "", "src/lib/b.py": "", "top.txt": ""})
        (tmp_path / "empty").mkdir()
        out = await fs_list(None, str(tmp_path), recursive=True)
        assert out == "empty/\nsrc/\nsrc/a.py\nsrc/lib/\nsrc/lib/b.py\ntop.txt"

    async def test_a_pattern_filters_folders_by_name_too(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"tests/a.py": "", "src/b.py": "", "test.txt": ""})
        assert await fs_list(None, str(tmp_path), pattern="test*") == "tests/\ntest.txt"
        assert await fs_list(None, str(tmp_path), pattern="*.py") == "(no matches)"

    async def test_an_empty_folder_says_so(self, tmp_path: Path) -> None:
        assert await fs_list(None, str(tmp_path)) == "(the folder is empty)"
        assert await fs_list(None, str(tmp_path), pattern="*.py") == "(the folder is empty)"

    async def test_a_folder_with_only_ignored_ones_is_not_called_empty(
        self, tmp_path: Path
    ) -> None:
        _tree(tmp_path, {"node_modules/x.js": "", ".git/HEAD": ""})
        out = await fs_list(None, str(tmp_path))
        assert out == "(nothing but ignored folders here: .git/, node_modules/)"
        assert await fs_list(None, str(tmp_path), include_ignored=True) == "node_modules/"


class TestSearchNamesWhatItSkipped:
    def test_large_and_binary_files(self, tmp_path: Path) -> None:
        big = b"needle\n" + b"x" * MAX_FILE_BYTES
        _tree(
            tmp_path,
            {"big.log": big, "utf16.txt": "needle".encode("utf-16"), "a.txt": "hay\n"},
        )
        out = grep(tmp_path, "needle")
        assert out == (
            "(no matches)\n… [not searched: "
            "1 file over 2 MB (big.log; name one as path to search it), "
            "1 binary file (utf16.txt)]"
        )

    @as_a_user
    def test_a_file_it_may_not_open(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.txt": "hit\n", "locked.txt": "hit\n"})
        (tmp_path / "locked.txt").chmod(0)
        out = grep(tmp_path, "hit")
        assert out == "a.txt\n… [not searched: 1 unreadable file (locked.txt)]"

    def test_only_the_first_names_are_listed(self, tmp_path: Path) -> None:
        _tree(tmp_path, {f"b{i}.bin": b"\0" for i in range(8)})
        assert "8 binary files (b0.bin, b1.bin, b2.bin, b3.bin, b4.bin and 3 more)" in grep(
            tmp_path, "x"
        )

    @needs_git
    def test_ignored_files_and_folders(self, tmp_path: Path) -> None:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        _tree(
            tmp_path,
            {
                ".gitignore": "build/\n*.log\n",
                "build/deep/out.js": "hit\n",
                "src/x.log": "hit\n",
                "node_modules/m.js": "hit\n",
                "a.py": "hit\n",
            },
        )
        ignored = "3 ignored paths (build/, node_modules/, src/x.log; include_ignored=true"
        assert grep(tmp_path, "hit") == f"a.py\n… [not searched: {ignored} searches them)]"
        # A glob says which files were wanted, so x.log was not left out of it.
        assert "2 ignored paths (build/, node_modules/;" in grep(tmp_path, "hit", glob="*.py")
        assert "ignored" not in grep(tmp_path, "hit", include_ignored=True)

    def test_files_the_glob_rules_out_are_not_named(self, tmp_path: Path) -> None:
        _tree(tmp_path, {"a.py": "x\n", "pic.png": b"\0"})
        assert grep(tmp_path, "zzz", glob="*.py") == "(no matches)"


class TestOneNamedFile:
    def test_it_is_searched_at_any_size(self, tmp_path: Path) -> None:
        filler = "".join(f"line {i}\n" for i in range(1, 300_001))
        _tree(tmp_path, {"big.log": filler + "ERROR needle\nafter\n"})
        big = tmp_path / "big.log"
        assert big.stat().st_size > MAX_FILE_BYTES
        out = grep(big, "needle", output_mode="content", context=1)
        assert out == (
            "big.log-300000- line 300000\nbig.log:300001: ERROR needle\nbig.log-300002- after"
        )
        assert grep(big, "^line", output_mode="count") == "big.log:300000"
        assert grep(big, "needle") == "big.log"

    def test_lines_are_numbered_as_fs_read_numbers_them(self, tmp_path: Path) -> None:
        text = "a\r\nb\rc\x0cd\ne\u2028needle\n"
        _tree(tmp_path, {"odd.txt": text})
        line = text.splitlines().index("needle") + 1
        out = grep(tmp_path / "odd.txt", "needle", output_mode="content")
        assert out == f"odd.txt:{line}: needle"

    # The second pattern has to be tried line by line (TD-5577).
    @pytest.mark.parametrize("pattern", ["needle", "(?x)needle"])
    async def test_the_event_loop_runs_meanwhile(self, tmp_path: Path, pattern: str) -> None:
        _tree(tmp_path, {"big.log": "some text on a line\n" * 400_000})
        loop = asyncio.get_running_loop()
        gaps: list[float] = []

        async def tick() -> None:
            while True:
                before = loop.time()
                await asyncio.sleep(0.01)
                gaps.append(loop.time() - before)

        ticker = asyncio.ensure_future(tick())
        started = loop.time()
        try:
            await fs_grep(None, pattern, str(tmp_path / "big.log"))
        finally:
            ticker.cancel()
        # A search of 0.03 s has room for two or three turns of 0.01 s.
        turns = min(5.0, (loop.time() - started) / 0.04)
        assert gaps and len(gaps) >= turns and max(gaps) < 0.5

    def test_it_is_not_all_read_into_memory(self, tmp_path: Path) -> None:
        import tracemalloc

        _tree(tmp_path, {"big.log": b"some text on a line\n" * 1_000_000})
        tracemalloc.start()
        try:
            assert grep(tmp_path / "big.log", "zzz") == "(no matches)"
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 2_000_000  # the file is 20 MB


class TestFailuresAreErrors:
    @pytest.mark.parametrize(
        ("tool", "arguments", "code", "says"),
        [
            ("fs_read", {"path": "no.txt"}, "read_failed", "Error: file not found"),
            ("fs_read", {"path": "sub"}, "read_failed", "is a directory; use fs_list"),
            ("fs_read", {"path": "b.bin"}, "read_failed", "binary file"),
            ("fs_read", {"path": "latin.txt"}, "read_failed", "not valid UTF-8"),
            ("fs_read", {"path": "p.png"}, "read_failed", "does not accept images"),
            ("fs_read", {"path": "p.pdf"}, "read_failed", "Error: could not read PDF"),
            ("fs_list", {"path": "no"}, "list_failed", "Error: directory not found"),
            ("fs_list", {"path": "a.txt"}, "list_failed", "not a directory; use fs_read"),
            ("fs_grep", {"path": "no", "pattern": "x"}, "search_failed", "path not found"),
            ("fs_grep", {"path": ".", "pattern": "("}, "search_failed", "invalid regex"),
            ("fs_grep", {"path": "b.bin", "pattern": "x"}, "search_failed", "is binary, so it was"),
            ("web_search", {"query": " "}, "web_search_failed", "Error: query is empty"),
            ("web_fetch", {"url": "ftp://x/y"}, "web_fetch_failed", "Error: only http"),
            (
                "web_fetch",
                {"url": "http://169.254.169.254/latest"},
                "web_fetch_failed",
                "Error: that address cannot be fetched",
            ),
        ],
    )
    async def test_the_result_is_an_error_with_the_same_text(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        tool: str,
        arguments: dict[str, Any],
        code: str,
        says: str,
    ) -> None:
        _tree(
            tmp_path,
            {
                "a.txt": "x\n",
                "b.bin": b"\0\1",
                "latin.txt": b"\xff\xfe\x80",
                "p.png": b"\x89PNG\r\n\x1a\n" + b"\0" * 64,
                "p.pdf": b"%PDF-1.4\nnot really",
                "sub/x": "",
            },
        )
        monkeypatch.chdir(tmp_path)
        result = await make_dispatcher(tmp_path).dispatch("c1", tool, arguments)
        assert (result.status, result.error_code) == ("error", code), result.output
        assert says in result.output
        assert not result.output.startswith("Tool '")

    @as_a_user
    async def test_a_folder_that_cannot_be_read_is_not_called_empty(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "locked").mkdir()
        (tmp_path / "locked").chmod(0)
        monkeypatch.chdir(tmp_path)
        try:
            result = await make_dispatcher(tmp_path).dispatch("c1", "fs_list", {"path": "locked"})
        finally:
            (tmp_path / "locked").chmod(0o700)
        assert (result.status, result.error_code) == ("error", "list_failed")


class TestTheToolText:
    def _said(self, name: str) -> str:
        tool = create_registry().get(name)
        assert tool is not None
        return tool.description

    def test_web_fetch_says_what_the_address_check_allows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        said = self._said("web_fetch")
        assert "localhost" in said and "local network" in said and "Loopback" not in said
        for url in ("http://localhost:3000/", "http://127.0.0.1/", "http://192.168.1.20/"):
            assert search_mod._blocked_reason(url) is None, url
        assert "169.254" in said and "metadata" in said
        for url in ("http://169.254.169.254/", "http://metadata.google.internal/"):
            assert search_mod._blocked_reason(url) is not None, url

    def test_fs_list_and_fs_grep(self) -> None:
        assert "trailing /" in self._said("fs_list")
        grep_says = self._said("fs_grep")
        assert "names" in grep_says and "any size" in grep_says
