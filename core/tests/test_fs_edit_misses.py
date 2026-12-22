"""A batch edit does what it can and says what it couldn't (TD-5497).

One wrong snippet used to throw away every right one beside it, and the
answer didn't say where the text it was looking for might be.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_read_tools import make_dispatcher
from tstd.tools import create_registry, fs_edit
from tstd.tools.edit_hint import TextIndex

TEXT = """import os


def load(path):
    with open(path) as f:
        return f.read()


def save(path, text):
    with open(path, "w") as f:
        f.write(text)
"""


def _file(tmp_path: Path, text: str = TEXT) -> Path:
    target = tmp_path / "a.py"
    target.write_text(text, encoding="utf-8")
    return target


def _pair(old: str, new: str = "NEW", **more: Any) -> dict[str, Any]:
    return {"old_string": old, "new_string": new, **more}


class TestABatchWithMisses:
    async def test_the_edits_that_match_are_applied(self, tmp_path: Path) -> None:
        target = _file(tmp_path)
        out = await fs_edit(
            None,
            str(target),
            edits=[
                _pair("import os", "import sys"),
                _pair("def lod(path):", "def read(path):"),
                _pair("open(path", "open(name", replace_all=True),
                _pair("path", "p"),
                _pair("f.write(text)", "f.write(text + end)"),
            ],
        )
        assert target.read_text() == TEXT.replace("import os", "import sys").replace(
            "open(path", "open(name"
        ).replace("f.write(text)", "f.write(text + end)")
        first = out.splitlines()[0]
        assert first.startswith("WARNING: 2 of 5 edits were NOT applied (edits 2, 4).")
        assert f"The other 3 were written to {target}" in first
        assert "replaced 1, 2, 1 (4 occurrences)" in first

    async def test_each_miss_is_named_with_the_closest_text_and_its_line(
        self, tmp_path: Path
    ) -> None:
        target = _file(tmp_path)
        out = await fs_edit(
            None,
            str(target),
            edits=[
                _pair("import os", "import os\nimport sys"),
                _pair("def lod(path):", "def read(path):"),
                _pair("path", "p"),
            ],
        )
        # Line 5, not 4: the numbers are for the file as it now is.
        assert (
            "edit 2: target string not found. The closest text is line 5:\ndef load(path):" in out
        )
        assert "edit 3: target string is ambiguous: 4 occurrences (lines 5, 6, 10, 11)" in out
        assert "edit 1:" not in out

    async def test_one_miss_reads_as_one(self, tmp_path: Path) -> None:
        target = _file(tmp_path)
        out = await fs_edit(None, str(target), edits=[_pair("import os"), _pair("zzz qqq")])
        assert out.startswith("WARNING: 1 of 2 edits was NOT applied (edit 2). The other 1 was")
        assert "edit 2: target string not found. Nothing in the file is close to it." in out

    async def test_a_target_an_earlier_edit_changed_says_so(self, tmp_path: Path) -> None:
        target = _file(tmp_path)
        out = await fs_edit(
            None, str(target), edits=[_pair("def load(path):", "def read(p):"), _pair("load(path)")]
        )
        assert "edit 2: target string not found. An earlier edit in this call changed it." in out

    async def test_when_none_match_nothing_is_written(self, tmp_path: Path) -> None:
        target = _file(tmp_path)
        before = target.stat()
        with pytest.raises(ValueError, match="none of the 2 edits matched") as caught:
            await fs_edit(None, str(target), edits=[_pair("def lod(path):"), _pair("path")])
        says = str(caught.value)
        assert "nothing was changed" in says.splitlines()[0]
        assert "edit 1: target string not found" in says and "line 4:\ndef load(path):" in says
        assert "edit 2: target string is ambiguous: 4 occurrences" in says
        after = target.stat()
        assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)

    async def test_a_single_edit_gets_the_same_help(self, tmp_path: Path) -> None:
        target = _file(tmp_path)
        with pytest.raises(ValueError, match="nothing was changed") as caught:
            await fs_edit(None, str(target), "def sav(path, text):", "x")
        assert "The closest text is line 9:\ndef save(path, text):" in str(caught.value)

    async def test_the_dispatcher_counts_it_as_a_change(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Change tracking, checkpoints and the diff all key on "success". The
        # file did change, so anything else would lose the edits that landed.
        target = _file(tmp_path)
        monkeypatch.chdir(tmp_path)
        result = await make_dispatcher(tmp_path).dispatch(
            "call-1",
            "fs_edit",
            {"path": "a.py", "edits": [_pair("import os", "import re"), _pair("def lod")]},
        )
        assert result.status == "success"
        assert result.output.startswith("WARNING: 1 of 2 edits was NOT applied (edit 2).")
        assert result.diff is not None and "+import re" in result.diff
        assert target.read_text() == TEXT.replace("import os", "import re")


class TestTheHint:
    def _hint(self, old: str, text: str = TEXT) -> str:
        return TextIndex(text).explain(old)

    def test_only_the_indentation_differs(self) -> None:
        says = self._hint("def load(path):\n  with open(path) as f:\n    return f.read()\n")
        assert says == (
            "Only the indentation or trailing space differs from lines 4-6:\n"
            "def load(path):\n    with open(path) as f:\n        return f.read()"
        )

    def test_trailing_space_in_the_file(self) -> None:
        says = self._hint("a = 1\nb = 2\n", "x\na = 1  \nb = 2\n")
        assert says.startswith("Only the indentation or trailing space differs from lines 2-3:")

    def test_tabs_are_named_because_they_look_like_spaces(self) -> None:
        says = self._hint("if x:\n    y()", "if x:\n\ty()\n")
        assert "Only the indentation or trailing space differs from lines 1-2" in says
        assert "the file indents with tabs" in says

    def test_spacing_inside_a_line_and_blank_lines(self) -> None:
        assert self._hint("x=1", "a\nx = 1\n").startswith("Only the spacing differs from line 2:")
        says = self._hint("a = 1\nb = 2", "a = 1\n\nb = 2\n")
        assert says.startswith("Only the spacing or blank lines differ from lines 1-3:")

    def test_line_breaks_at_the_ends(self) -> None:
        says = self._hint("return 1\n", "def f():\n    return 1")
        assert says == "Only the line breaks at its start or end differ from line 2."

    @pytest.mark.parametrize(
        "old",
        [
            "4: def load(path):\n5:     with open(path) as f:",
            "a.py:4: def load(path):\na.py:5:     with open(path) as f:",
            "a.py-4- def load(path):\na.py-5-     with open(path) as f:",
        ],
    )
    def test_pasted_line_numbers(self, old: str) -> None:
        says = self._hint(old)
        assert says.startswith("It has line numbers pasted in from a read or a search")
        assert "Without them it matches lines 4-5." in says

    def test_a_number_that_belongs_to_the_text_is_not_called_pasted(self) -> None:
        assert "pasted" not in self._hint("1: red", "2: red\n3: blue\n")

    def test_several_places_that_differ_only_in_indentation(self) -> None:
        says = self._hint("\tgo()", "  go()\nx\n    go()\n")
        assert "differs from line 1 (also at line 3):\n  go()" in says

    def test_the_closest_of_several_lines_wins(self) -> None:
        says = self._hint('def save(path, txt):\n    with open(path, "w") as f:\n        pass')
        assert says.startswith("The closest text is lines 9-11:\ndef save(path, text):\n")

    def test_a_long_target_shows_the_part_that_differs(self) -> None:
        text = "".join(f"line number {i}\n" for i in range(1, 201))
        says = self._hint(text.replace("line number 150\n", "line nr 150\n"), text)
        assert says.startswith("The closest text is lines 1-200; from line 147:\nline number 147\n")
        assert "line number 150\n" in says and len(says.splitlines()) <= 21

    def test_nothing_alike(self) -> None:
        assert self._hint("SELECT * FROM users;") == "Nothing in the file is close to it."
        assert self._hint("   \n\t\n   ") == "Nothing in the file is close to it."
        assert self._hint("anything", "") == "Nothing in the file is close to it."

    def test_line_numbers_are_the_ones_fs_read_shows(self) -> None:
        # A form feed ends a line there too.
        assert self._hint("def tow():", "one\x0c\ndef two():\n").startswith(
            "The closest text is line 3:"
        )

    def test_a_large_file_is_searched_in_reasonable_time(self) -> None:
        text = "".join(f"    value_{i} = compute(value_{i - 1}, {i % 7})\n" for i in range(60_000))
        index = TextIndex(text)
        started = time.monotonic()
        says = index.explain("value_41234 = compte(value_41233, 4)")
        assert "The closest text is line 41235:" in says
        assert time.monotonic() - started < 10


def test_the_model_is_told_that_the_rest_still_applies() -> None:
    tool = create_registry().get("fs_edit")
    assert tool is not None
    said = tool.parameters["properties"]["edits"]["description"]
    assert "nothing is written if one fails" not in said
    assert re.search(r"the ones that match are written", said)
