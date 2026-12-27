"""The copies of the wire messages are what ``generate_protocol.py`` writes (TD-5566)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import tstd.protocol as protocol

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import generate_protocol
import generate_protocol_fixtures as fixtures

SCHEMA: dict[str, Any] = json.loads(
    (generate_protocol.REPO / "docs/protocol.schema.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("name", generate_protocol.COPIES)
def test_the_copy_in_the_repo_is_what_the_script_writes(name: str) -> None:
    now, new = generate_protocol.written()[name]
    assert now == new, (
        f"{name} is out of date; run scripts/generate_protocol.py\n"
        + generate_protocol.first_difference(now, new)
    )


def test_check_says_which_copy_is_old_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, (now, _) in generate_protocol.written().items():
        copy = tmp_path / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text(now, encoding="utf-8", newline="\n")
    schema = tmp_path / "docs/protocol.schema.json"
    old = schema.read_text(encoding="utf-8").replace('"machine_id"', '"machine"')
    schema.write_text(old, encoding="utf-8", newline="\n")
    monkeypatch.setattr(generate_protocol, "REPO", tmp_path)
    assert generate_protocol.main(["--check"]) == 1
    assert "docs/protocol.schema.json is not what" in capsys.readouterr().out
    assert schema.read_text(encoding="utf-8") == old
    assert generate_protocol.main([]) == 0
    assert generate_protocol.main(["--check"]) == 0


def test_every_message_has_a_sample_and_the_schema_takes_it() -> None:
    wire = generate_protocol.read_wire()
    samples = {**fixtures.FIXTURES, **fixtures.made_samples(wire)}
    known = {entry.message_type for entry in (*wire.client, *wire.daemon)}
    assert {getattr(sample, "type", None) for sample in samples.values()} == known
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    validator = jsonschema.Draft202012Validator(SCHEMA)
    for name, sample in samples.items():
        errors = [error.message for error in validator.iter_errors(json.loads(_dump(sample)))]
        assert not errors, f"{name}: {errors}"


def test_the_schema_takes_an_error_sent_straight_to_a_client() -> None:
    # ``build_error`` writes its own frame: no ``seq``, and no null field.
    bare = json.loads(protocol.build_error("bad_request", "No such chat."))
    assert "seq" not in bare
    jsonschema.validate(bare, SCHEMA)


def _dump(sample: Any) -> str:
    return str(sample.model_dump_json())


def test_the_handshake_replies_are_what_their_models_say() -> None:
    ack = json.loads(protocol.build_hello_ack("mid_0123456789abcdef", "desk"))
    assert protocol.HelloAck.model_validate(ack).model_dump() == ack
    ok = json.loads(protocol.build_pair_ok("dev_1", "Pixel", "0" * 64, "desk", "mid_1"))
    assert protocol.PairOk.model_validate(ok).model_dump() == ok
    # Without them the fields are left out, as the models' ``@omits`` says.
    for bare, model in (
        (protocol.build_hello_ack(), protocol.HelloAck),
        (protocol.build_pair_ok("dev_1", "Pixel", "0" * 64, "desk"), protocol.PairOk),
    ):
        left_out = set(model.model_fields) - set(json.loads(bare))
        assert left_out == set(SCHEMA["$defs"][model.__name__]["x-left-out-when-null"])
