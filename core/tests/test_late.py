"""The libraries only some work needs are loaded by that work (TD-5572)."""

from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest

from tstd import late
from tstd.late import late_function

#: Libraries, and the parts of Python only they bring in, that a waiting engine
#: does without.
LATE = [
    *("anyio", "attr", "h11", "html", "httpcore", "httpx", "httpx_sse", "idna", "jsonschema"),
    *("referencing", "regex", "segno", "smtplib", "urllib.request", "xml.etree"),
]


def _loaded_by(code: str) -> set[str]:
    printed = subprocess.run(
        [sys.executable, "-c", f"{code}\nimport json, sys; print(json.dumps(list(sys.modules)))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return set(json.loads(printed))


def test_loading_the_engine_loads_none_of_them() -> None:
    assert _loaded_by("import tstd.daemon") & set(LATE) == set()


def test_a_chats_tools_load_none_of_them() -> None:
    loaded = _loaded_by(
        "from tstd.tools import ToolDispatcher, ToolRegistry\n"
        "from tstd.tools.registry import create_registry\n"
        "from tstd.tools.handlers import register_builtin_handlers\n"
        "register_builtin_handlers(ToolDispatcher(create_registry()))"
    )
    assert loaded & set(LATE) == set()


def test_the_wall_around_a_shown_chat_loads_none_of_them() -> None:
    """It names the hosts of the web search, and made every shown chat load httpx."""
    loaded = _loaded_by(
        "from tstd.config import ModelConfig, Preset, SearchConfig, TierConfig\n"
        "from tstd.loop import session_boundary\n"
        "from tstd.session import Session\n"
        "tier = TierConfig(slug='m', base_url='http://127.0.0.1:1/v1', input_price=0,"
        " output_price=0, cache_read_price=0, context_window=9000, max_output_tokens=100)\n"
        "session = Session('.')\n"
        "session.config = ModelConfig(active_preset='p',"
        " presets={'p': Preset(brain=tier, worker=tier, validator=tier)},"
        " search=SearchConfig(base_url='https://Find.example/s'))\n"
        "assert 'find.example' in session_boundary(session).allowed_hosts"
    )
    assert loaded & set(LATE) == set()


def test_a_late_library_is_the_library() -> None:
    import httpx

    assert late.httpx.AsyncClient is httpx.AsyncClient
    with pytest.raises(AttributeError, match="has no attribute 'nothing_of_the_kind'"):
        _ = late.httpx.nothing_of_the_kind  # type: ignore[attr-defined]


def test_what_is_set_on_it_is_set_on_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    real = httpx.AsyncClient
    with monkeypatch.context() as patch:
        patch.setattr("tstd.provider.httpx.AsyncClient", dict)
        assert httpx.AsyncClient is dict  # type: ignore[comparison-overlap]
    assert httpx.AsyncClient is real


def test_a_late_function_passes_everything_on() -> None:
    dumps = late_function("json", "dumps")
    assert dumps.__name__ == "dumps"
    assert dumps({"b": 1, "a": 2}, sort_keys=True) == '{"a": 2, "b": 1}'


def test_a_late_pattern_is_compiled_at_its_first_use(monkeypatch: pytest.MonkeyPatch) -> None:
    compiled: list[str] = []
    real = re.compile

    def noted(pattern: str, flags: int = 0) -> re.Pattern[str]:
        compiled.append(pattern)
        return real(pattern, flags)

    monkeypatch.setattr(re, "compile", noted)
    late_pattern = late.late_re.compile(r"no (credits)", late.late_re.IGNORECASE)
    assert compiled == []
    found = late_pattern.search("You have No Credits left")
    assert found is not None and found[1] == "Credits"
    assert late_pattern.sub("none", "no credits") == "none"
    assert (late_pattern.pattern, late_pattern.flags & re.I) == ("no (credits)", re.I)
    assert compiled == [r"no (credits)"]
    assert late.late_re.sub("a", "b", "aa") == "bb"


def test_the_words_for_an_empty_account_are_compiled_by_the_first_refusal() -> None:
    from tstd import credit

    assert isinstance(credit._KEY_LIMIT, type(late.late_re.compile("")))
    assert not isinstance(credit._KEY_LIMIT, re.Pattern)
