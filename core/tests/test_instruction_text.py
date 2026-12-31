"""A project's instructions are read however the editor saved them (TD-5581).

A Windows editor writes Windows-1252 or UTF-16 for some texts. Such an
AGENTS.md was left out with a line in the log, and nothing on the screen.
"""

# ruff: noqa: RUF001
from __future__ import annotations

from pathlib import Path

import pytest

from tstd.context import ContextAssembler, SteeringFileResolver
from tstd.context.assembler import UNREAD_WARNING
from tstd.context.discover import append_steering_notice
from tstd.context.stack import build_instruction_stack
from tstd.folder_trust import _imported
from tstd.instruction_text import read_instructions

RULES = "Café rules: keep it “short”.\nRun the tests.\n"


def _assembler(tmp_path: Path) -> ContextAssembler:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return ContextAssembler(SteeringFileResolver(home))


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project


@pytest.mark.parametrize(
    "raw",
    [
        RULES.encode(),
        RULES.encode("utf-8-sig"),
        RULES.encode("cp1252"),
        RULES.replace("\n", "\r\n").encode("cp1252"),
        RULES.encode("utf-16"),
        b"\xfe\xff" + RULES.encode("utf-16-be"),
    ],
    ids=["utf-8", "utf-8 with a mark", "cp1252", "cp1252, Windows lines", "utf-16", "utf-16be"],
)
def test_the_rules_are_in_force_in_every_encoding(tmp_path: Path, raw: bytes) -> None:
    project = _project(tmp_path)
    (project / "AGENTS.md").write_bytes(raw)
    (project / ".tst" / "rules").mkdir(parents=True)
    (project / ".tst" / "rules" / "a.md").write_bytes(b"@more.md\n")
    (project / ".tst" / "rules" / "more.md").write_bytes(raw)
    found = _assembler(tmp_path).assemble_sync(project)
    assert found.block.count(RULES.strip()) >= 2  # the file's own, and the imported one
    assert "\ufeff" not in found.block
    assert not found.import_issues and not found.notices
    assert all(s.active and not s.warnings for s in found.sources)


def test_a_front_matter_after_the_mark_still_scopes_a_rule(tmp_path: Path) -> None:
    project = _project(tmp_path)
    rules = project / ".tst" / "rules"
    rules.mkdir(parents=True)
    text = '---\nappliesTo: ["**/*.py"]\n---\nPython only.\n'
    (rules / "py.md").write_bytes(text.encode("utf-8-sig"))
    found = _assembler(tmp_path).assemble_sync(project, matched_paths=set())
    assert [s.active for s in found.sources] == [False]
    assert "Python only." not in found.block


@pytest.mark.parametrize("raw", [b"\x00\x01\xff\xfa", b"a \x81 b"], ids=["no text", "undefined"])
def test_a_file_that_is_no_text_is_named_in_the_context_list(tmp_path: Path, raw: bytes) -> None:
    project = _project(tmp_path)
    (project / "AGENTS.md").write_bytes(raw)
    (project / ".tst" / "rules").mkdir(parents=True)
    (project / ".tst" / "rules" / "a.md").write_text("Run the tests.\n", encoding="utf-8")
    found = _assembler(tmp_path).assemble_sync(project)
    assert "Run the tests." in found.block and "AGENTS.md" not in found.block
    listed = {Path(e.path).name: e for e in build_instruction_stack("s", found).sources}
    assert listed["AGENTS.md"].warnings == [UNREAD_WARNING]
    assert not listed["AGENTS.md"].active and listed["AGENTS.md"].tokens == 0
    assert listed["a.md"].active and not listed["a.md"].warnings
    # Doctor says it too.
    assert f"AGENTS.md {UNREAD_WARNING}" in append_steering_notice("2 parsed", found.notices)


OTHER_CODE_PAGES = {
    "cp1251": "Не трогай папку release. Тесты запускай через make.\n",
    "koi8-r": "Не трогай папку release.\n",
    "gbk": "不要修改发布文件夹。\n",
    "big5": "不要修改發布資料夾。\n",
    "shift_jis": "リリースを触らないで\n",
    "euc-kr": "릴리스 폴더를 건드리지 마세요.\n",
    "cp1250": "Nie ruszaj ścieżki żółw. Testy uruchamiaj przez make, a nie ręcznie.\n",
    "cp1254": "Sürüm klasörüne dokunmayın, değişiklikleri önce sınayın ve bekleyin.\n",
    "cp1253": "Μην αγγίζετε τον φάκελο release.\n",
}


@pytest.mark.parametrize("page", OTHER_CODE_PAGES)
def test_another_code_page_is_not_guessed_at(tmp_path: Path, page: str) -> None:
    """TD-5605: a Russian file came to the model as "Íå òðîãàé"."""
    path = tmp_path / "AGENTS.md"
    path.write_bytes(OTHER_CODE_PAGES[page].encode(page))
    with pytest.raises(UnicodeDecodeError):
        read_instructions(path)


@pytest.mark.parametrize(
    "text",
    [
        "Größe prüfen, dann Ärzte und Öl\n",
        "N'exécute pas les tests « œuvre » … déjà terminés\n",
        "¿Qué pasa? No toques la carpeta: años, pingüino, n.º 5\n",
        "Não alterar a versão; ações só às terças\n",
        "Perché così? È già fatto, più o meno\n",
        "Kör testerna först på ön, även små\n",
        "Skriv på norsk: ærlig, først, også – “sitat”\n",
        "Run the tests in 5 µs – “quickly” – at 20 °C, 3 m³\n",
        "Ask Zoë, São or Müller about the " + "release folder of this project " * 8 + "\n",
    ],
)
def test_windows_1252_is_read_in_the_languages_it_was_made_for(tmp_path: Path, text: str) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_bytes(text.encode("cp1252"))
    assert read_instructions(path) == text


def test_one_bad_byte_garbles_nothing_else(tmp_path: Path) -> None:
    path = tmp_path / "AGENTS.md"
    path.write_bytes("Größe \N{EM DASH} ok ".encode() + b"\xe9" + " Не трогай\n".encode())
    assert read_instructions(path) == "Größe \N{EM DASH} ok é Не трогай\n"


def test_what_such_a_file_imports_is_part_of_what_is_trusted(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "AGENTS.md").write_bytes("Café\n@more.md\n".encode("cp1252"))
    (project / "more.md").write_text("More.\n", encoding="utf-8")
    assert _imported(project, [project / "AGENTS.md"]) == [(project / "more.md").resolve()]
