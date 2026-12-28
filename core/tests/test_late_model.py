"""Message models and the largest key patterns are built at their first use (TD-5572)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from typing import Any, get_args

import pydantic
import pytest
from pydantic import TypeAdapter, ValidationError

from tstd import late_model, protocol

UNIONS = [protocol.ClientMessageT, protocol.DaemonEventT]


def _loaded_only(code: str) -> str:
    """What *code* prints in a fresh engine that did nothing else."""
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_loading_the_messages_builds_none_of_them() -> None:
    built = _loaded_only(
        "from typing import get_args\n"
        "from tstd import protocol as p\n"
        "both = [m for u in (p.ClientMessageT, p.DaemonEventT) for m in get_args(get_args(u)[0])]\n"
        "print(len(both) > 200, [m.__name__ for m in both if m.__pydantic_complete__])"
    )
    assert built == "True []"


def test_a_message_builds_its_own_kind_only() -> None:
    built = _loaded_only(
        "from typing import get_args\n"
        "from tstd import protocol as p\n"
        'p.parse_client_message(\'{"type": "list_sessions"}\')\n'
        "both = [m for u in (p.ClientMessageT, p.DaemonEventT) for m in get_args(get_args(u)[0])]\n"
        "print([m.__name__ for m in both if m.__pydantic_complete__])"
    )
    assert built == "['ListSessions']"


@pytest.mark.parametrize("union", UNIONS, ids=["client", "daemon"])
def test_a_refusal_is_worded_as_the_whole_unions_own(union: Any) -> None:
    whole: TypeAdapter[Any] = TypeAdapter(union)
    reader: Any = protocol._MessageReader(union)
    refused = 0
    for model in get_args(get_args(union)[0]):
        for name in get_args(model.model_fields["type"].annotation):
            for wrong in ([], {"a": 1}, None, "x" * 70000):
                message = {field: wrong for field in model.model_fields} | {"type": name}
                try:
                    expected = whole.validate_python(message)
                except ValidationError as error:
                    refused += 1
                    with pytest.raises(ValidationError) as own:
                        reader.read(message)
                    assert str(own.value) == str(error)
                    assert own.value.errors(include_url=False, include_context=False) == (
                        error.errors(include_url=False, include_context=False)
                    )
                else:
                    assert reader.read(message) == expected
    assert refused > 300


def test_a_type_outside_the_union_is_refused_as_before() -> None:
    reader: Any = protocol._MessageReader(protocol.ClientMessageT)
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        reader.read({"type": "nobody_sends_this"})


def test_many_threads_may_meet_a_models_first_use_together() -> None:
    for _ in range(20):

        class Parent(late_model.BaseModel):
            name: str

        class Child(Parent):
            sizes: dict[str, list[int]]
            other: Parent | None = None

        start = threading.Barrier(8)
        read: list[Any] = []

        def first_use(
            start: threading.Barrier = start, model: Any = Child, read: list[Any] = read
        ) -> None:
            start.wait()
            read.append(model.model_validate({"name": "a", "sizes": {"b": [1]}}))

        threads = [threading.Thread(target=first_use) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert [(type(m), m.sizes) for m in read] == [(Child, {"b": [1]})] * 8


def test_names_come_from_the_models_module_not_from_its_first_user() -> None:
    module: dict[str, Any] = {"__name__": "somewhere", "BaseModel": late_model.BaseModel}
    exec("class Late(BaseModel):\n    size: 'Size'\n", module)
    late = module["Late"]

    def first_use() -> Any:
        Size = str  # noqa: F841
        return late.model_validate({"size": "7"})

    with pytest.raises(pydantic.PydanticUserError):
        first_use()
    module["Size"] = int
    sys.modules["somewhere"] = type(sys)("somewhere")
    try:
        vars(sys.modules["somewhere"]).update(module)
        assert first_use().size == 7
    finally:
        del sys.modules["somewhere"]


def test_a_key_block_pattern_waits_for_a_key_block() -> None:
    compiled = _loaded_only(
        "from tstd import logging as l\n"
        "blocks = [p for p in l.SECRET_PATTERNS if isinstance(p, l._KeyBlock)]\n"
        "l.redact_secrets('a line without one ' * 50)\n"
        "before = ['_whole' in vars(p) for p in blocks]\n"
        "l.redact_secrets('-----BEGIN PRIVATE KEY-----')\n"
        "print(before, ['_whole' in vars(p) for p in blocks])"
    )
    assert json.loads(compiled.replace("] [", "], [").join("[]").lower()) == [
        [False, False],
        [True, False],
    ]
