"""Edits and writes leave a file's permissions and line endings alone (TD-5496).

The write goes through a temp file and a rename, so the file on disk is a new
one each time. A script lost its "can run" flag that way, a web server lost
read access, and a Windows file came back with every line ending changed.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tstd.tools import fs_edit, fs_write
from tstd.tools import write as write_module
from tstd.tools.line_endings import EndedText

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _file(tmp_path: Path, raw: bytes, mode: int = 0o644) -> Path:
    target = tmp_path / "f.txt"
    target.write_bytes(raw)
    target.chmod(mode)
    return target


@pytest.fixture
def umask_027() -> Iterator[None]:
    old = os.umask(0o027)
    yield
    os.umask(old)


@posix_only
class TestPermissionBits:
    @pytest.mark.parametrize("mode", [0o755, 0o644, 0o664, 0o600, 0o444])
    async def test_an_edit_keeps_them(self, tmp_path: Path, mode: int) -> None:
        target = _file(tmp_path, b"echo one\n", mode)
        await fs_edit(None, str(target), "one", "two")
        assert target.read_bytes() == b"echo two\n"
        assert _mode(target) == mode

    @pytest.mark.parametrize("append", [False, True])
    async def test_a_write_and_an_append_keep_them(self, tmp_path: Path, append: bool) -> None:
        target = _file(tmp_path, b"#!/bin/sh\n", 0o755)
        await fs_write(None, str(target), "echo hi\n", append=append)
        assert _mode(target) == 0o755

    @pytest.mark.parametrize("append", [False, True])
    async def test_a_new_file_follows_the_umask(
        self, tmp_path: Path, umask_027: None, append: bool
    ) -> None:
        target = tmp_path / "new.txt"
        await fs_write(None, str(target), "x\n", append=append)
        assert _mode(target) == 0o640

    async def test_a_private_file_is_never_readable_by_others_on_the_way(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The temp file holds the same text, so it must not be more open than
        # the file it replaces, not even for the length of the write.
        target = _file(tmp_path, b"KEY=1\n", 0o600)
        seen: list[int] = []
        monkeypatch.setattr(
            "tstd.tools.write.os.fsync", lambda fd: seen.append(os.fstat(fd).st_mode & 0o777)
        )
        await fs_edit(None, str(target), "1", "2")
        assert seen == [0o600]

    async def test_the_temp_file_is_gone_after_a_failed_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = _file(tmp_path, b"one\n", 0o755)

        def fail(*_: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("tstd.tools.write.os.replace", fail)
        with pytest.raises(OSError, match="disk full"):
            await fs_edit(None, str(target), "one", "two")
        assert os.listdir(tmp_path) == ["f.txt"]
        assert target.read_bytes() == b"one\n"

    async def test_so_is_that_of_a_read_only_file_where_windows_would_keep_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = _file(tmp_path, b"one\n", 0o444)
        unlink = os.unlink

        def fail(*_: object) -> None:
            raise PermissionError("read-only")

        def windows_unlink(path: Path) -> None:
            if not _mode(path) & stat.S_IWUSR:
                raise PermissionError("read-only")
            unlink(path)

        monkeypatch.setattr("tstd.tools.write.os.replace", fail)
        monkeypatch.setattr("tstd.tools.write.os.unlink", windows_unlink)
        with pytest.raises(PermissionError):
            await fs_edit(None, str(target), "one", "two")
        assert os.listdir(tmp_path) == ["f.txt"]


class TestOneKindOfEnding:
    async def test_an_edit_of_a_crlf_file_changes_only_its_line(self, tmp_path: Path) -> None:
        target = _file(tmp_path, b"one\r\ntwo\r\nthree\r\n")
        await fs_edit(None, str(target), "two", "2")
        assert target.read_bytes() == b"one\r\n2\r\nthree\r\n"

    async def test_a_snippet_over_several_lines_matches_and_new_lines_get_crlf(
        self, tmp_path: Path
    ) -> None:
        target = _file(tmp_path, b"one\r\ntwo\r\nthree\r\n")
        await fs_edit(None, str(target), "one\ntwo\n", "one\nextra\nmore\ntwo\n")
        assert target.read_bytes() == b"one\r\nextra\r\nmore\r\ntwo\r\nthree\r\n"

    async def test_append_and_overwrite_keep_crlf_and_say_so(self, tmp_path: Path) -> None:
        target = _file(tmp_path, b"one\r\n")
        out = await fs_write(None, str(target), "two\n", append=True)
        assert target.read_bytes() == b"one\r\ntwo\r\n"
        assert "wrote 5 bytes" in out and "CRLF" in out
        out = await fs_write(None, str(target), "a\nb\n")
        assert target.read_bytes() == b"a\r\nb\r\n"
        assert "wrote 6 bytes" in out and "CRLF" in out

    async def test_lf_stays_lf_and_nothing_is_said(self, tmp_path: Path) -> None:
        target = _file(tmp_path, b"one\ntwo\n")
        await fs_edit(None, str(target), "two", "2\n3")
        out = await fs_write(None, str(target), "four\n", append=True)
        assert target.read_bytes() == b"one\n2\n3\nfour\n"
        assert "line ending" not in out
        await fs_write(None, str(target), "x\ny\n")
        assert target.read_bytes() == b"x\ny\n"

    async def test_endings_written_out_in_the_call_are_used_as_given(self, tmp_path: Path) -> None:
        # Asking for "\r\n" (or for "\n" in its place) is how a call says it
        # wants the endings themselves changed.
        target = _file(tmp_path, b"one\ntwo\n")
        await fs_write(None, str(target), "one\r\ntwo\r\n")
        assert target.read_bytes() == b"one\r\ntwo\r\n"
        await fs_edit(None, str(target), "\r\n", "\n", replace_all=True)
        assert target.read_bytes() == b"one\ntwo\n"
        await fs_edit(None, str(target), "one\n", "one\r\n")
        assert target.read_bytes() == b"one\r\ntwo\n"

    async def test_a_crlf_snippet_pasted_against_an_lf_file_still_fits(
        self, tmp_path: Path
    ) -> None:
        target = _file(tmp_path, b"one\ntwo\n")
        await fs_edit(None, str(target), "one\r\ntwo", "1\r\n2")
        assert target.read_bytes() == b"1\n2\n"

    async def test_a_new_file_is_written_as_given(self, tmp_path: Path) -> None:
        target = tmp_path / "new.bat"
        await fs_write(None, str(target), "a\r\nb\r\n")
        assert target.read_bytes() == b"a\r\nb\r\n"

    async def test_a_file_that_is_not_text_can_still_be_replaced(self, tmp_path: Path) -> None:
        target = _file(tmp_path, b"\xff\xfe\x00\r\n")
        await fs_write(None, str(target), "a\nb\n")
        assert target.read_bytes() == b"a\nb\n"


class TestMixedEndings:
    RAW = b"a\r\nb\nc\r\nd\re\r\nf"

    async def test_an_edit_leaves_every_other_line_as_it_was(self, tmp_path: Path) -> None:
        target = _file(tmp_path, self.RAW)
        await fs_edit(None, str(target), "c", "C")
        assert target.read_bytes() == self.RAW.replace(b"c", b"C")

    async def test_kept_lines_inside_the_snippet_keep_theirs(self, tmp_path: Path) -> None:
        target = _file(tmp_path, self.RAW)
        await fs_edit(None, str(target), "a\nb\nc\n", "a\nnew\nb\nC\n")
        assert target.read_bytes() == b"a\r\nnew\r\nb\nC\r\nd\re\r\nf"

    async def test_removed_lines_do_not_shift_the_rest(self, tmp_path: Path) -> None:
        target = _file(tmp_path, self.RAW)
        await fs_edit(None, str(target), "a\nb\n", "")
        assert target.read_bytes() == b"c\r\nd\re\r\nf"

    async def test_every_occurrence_keeps_its_own_ending(self, tmp_path: Path) -> None:
        target = _file(tmp_path, b"x\r\ny\nx\ny\r\nx\r\n")
        await fs_edit(None, str(target), "x\n", "z\n", replace_all=True)
        assert target.read_bytes() == b"z\r\ny\nz\ny\r\nz\r\n"

    async def test_append_and_overwrite_keep_lines_that_are_still_there(
        self, tmp_path: Path
    ) -> None:
        target = _file(tmp_path, self.RAW)
        await fs_write(None, str(target), "\ng\n", append=True)
        assert target.read_bytes() == self.RAW + b"\r\ng\r\n"
        await fs_write(None, str(target), "a\nb\nnew\nd\ne\n")
        assert target.read_bytes() == b"a\r\nb\nnew\r\nd\re\r\n"


class TestEndedText:
    @pytest.mark.parametrize("raw", ["", "a", "\n", "\r\n\r\n", "a\r\nb\nc\rd", "a\r\r\nb\u2028c"])
    def test_splitting_and_joining_gives_the_same_text(self, raw: str) -> None:
        assert EndedText.of(raw).raw() == raw


async def test_an_empty_target_fills_an_empty_file_and_is_ambiguous_elsewhere(
    tmp_path: Path,
) -> None:
    target = _file(tmp_path, b"")
    await fs_edit(None, str(target), "", "a\nb\n")
    assert target.read_bytes() == b"a\nb\n"
    with pytest.raises(ValueError, match="ambiguous: 5 occurrences"):
        await fs_edit(None, str(target), "", "x")


async def test_the_file_is_still_written_through_one_atomic_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _file(tmp_path, b"a\r\nb\r\n")
    texts: list[str] = []
    monkeypatch.setattr(write_module, "_atomic_write", lambda _path, text: texts.append(text))
    await fs_edit(None, str(target), "b", "c")
    assert texts == ["a\r\nc\r\n"]
