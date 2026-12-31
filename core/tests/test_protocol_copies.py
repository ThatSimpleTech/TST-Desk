"""The copies of the wire messages are what ``generate_protocol.py`` writes (TD-5566)."""

from __future__ import annotations

import inspect
import json
import math
import sys
from pathlib import Path
from typing import Annotated, Any, Union, get_args

import jsonschema
import pytest

import tstd.protocol as protocol
from tstd.daemon import _name_refused
from tstd.hub import scrub_setup_state
from tstd.machine_pairing import parse_target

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


@pytest.mark.parametrize(
    ("union", "forgotten"),
    [("ClientMessageT", protocol.SetVoice), ("DaemonEventT", protocol.TurnComplete)],
)
def test_a_message_left_out_of_its_union_stops_the_script(
    union: str, forgotten: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The window's file is written from the models, so a test that compares the two
    # finds the message there. Only the union says that nobody can send or read it.
    members, tag = get_args(getattr(protocol, union))
    left = Union[tuple(cls for cls in get_args(members) if cls is not forgotten)]  # noqa: UP007
    monkeypatch.setattr(protocol, union, Annotated[left, tag])
    with pytest.raises(ValueError, match=rf"^{forgotten.__name__}: .*ClientMessageT.*@reply"):
        generate_protocol.main(["--check"])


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


def test_the_direct_error_is_what_its_model_says() -> None:
    # ``error`` is a type of two shapes: the log's event has a ``seq``, the direct
    # reply none. Every argument of ``build_error`` is a field, so a new one that the
    # model lacks fails here.
    said: dict[str, Any] = {
        "code": "bad_request",
        "message": "No.",
        "session_id": "s1",
        "machine": "mch_0123456789ab",
        "in_reply_to": "save_job",
        "tool_call_id": "c1",
        "proposal_id": "p1",
        "comment_ids": ["c1"],
        "fields": {"name": "It is empty."},
        "files": ["a.txt"],
        "check_lacks": True,
    }
    assert list(said) == list(inspect.signature(protocol.build_error).parameters)
    named = _name_refused(protocol.build_error(**said), "m1")
    assert named is not None
    full = json.loads(named)
    assert full == {"type": "error", **said, "message_id": "m1"}
    assert set(full) == set(protocol.ErrorReply.model_fields)
    assert protocol.ErrorReply.model_validate(full).model_dump() == full
    bare = json.loads(protocol.build_error("bad_request", "No."))
    left_out = SCHEMA["$defs"]["ErrorReply"]["x-left-out-when-null"]
    assert set(full) - set(bare) == set(left_out)
    for frame in (bare, full):
        assert _taken("ErrorReply", frame) and not _taken("Error", frame)


def test_a_direct_error_has_the_fields_of_the_event() -> None:
    fields = dict(protocol.Error.model_fields)
    del fields["seq"], fields["ts"]
    reply = protocol.ErrorReply.model_fields
    assert list(reply) == list(fields)
    for name, field in fields.items():
        assert (reply[name].annotation, reply[name].default) == (field.annotation, field.default)


def test_the_schema_says_that_the_window_counts_on_every_events_seq() -> None:
    for entry in generate_protocol.read_wire().daemon:
        if "seq" not in entry.cls.model_fields:
            continue  # ``ping``, which is no DaemonEvent
        shape = SCHEMA["$defs"][entry.name]
        fixed = not entry.cls.model_fields["seq"].is_required()
        assert ("seq" in shape["required"]) is not fixed, entry.name
        assert ("seq" in shape.get("x-counted-on", ())) is fixed, entry.name


def test_the_schema_names_what_a_phone_is_not_sent() -> None:
    state = SCHEMA["$defs"]["SetupState"]
    hidden, own = state["x-left-out-for-a-phone"], state["x-own-value-for-a-phone"]
    whole = json.loads(_dump(fixtures.FIXTURES["setup_state"]))
    to_one = json.loads(scrub_setup_state(json.dumps(whole), full_trust=True))
    to_all = json.loads(scrub_setup_state(json.dumps(whole)))
    shown = {name: value for name, value in whole.items() if name not in hidden}
    assert to_one == {**shown, **dict.fromkeys(own, True)}
    assert to_all == {name: value for name, value in shown.items() if name not in own}
    for frame in (whole, to_one, to_all):
        assert _taken("SetupState", frame)


#: What the schema's text says a client may also send, with what the engine reads.
ALSO_TAKEN: list[tuple[str, str, Any]] = [
    *(
        (f'{{"type": "attach", "session_id": "s", "from_seq": {sent}}}', "from_seq", read)
        for sent, read in (
            ("7.0", 7),
            ('"7"', 7),
            ('"7.0"', 7),
            ('"+7"', 7),
            ('" 7 "', 7),
            ('"1_000"', 1000),
            ("true", 1),
        )
    ),
    *(
        (f'{{"type": "set_spend_cap", "session_id": "s", "spend_usd": {sent}}}', "spend_usd", read)
        for sent, read in (
            ('"7"', 7.0),
            ('"7.5"', 7.5),
            ('"1e3"', 1000.0),
            ("true", 1.0),
            ('"inf"', math.inf),
            ("Infinity", math.inf),
        )
    ),
    *(
        (f'{{"type": "set_voice", "enabled": {sent}}}', "enabled", read)
        for read, forms in (
            (True, ("1", "1.0", '"true"', '"t"', '"yes"', '"y"', '"on"', '"1"', '"True"', '"YES"')),
            (False, ("0", "0.0", '"false"', '"f"', '"no"', '"n"', '"off"', '"0"', '"OFF"')),
        )
        for sent in forms
    ),
    ('{"type": "set_effort", "session_id": "s", "effort": "ultracode"}', "effort", "max"),
    ('{"type": "set_effort", "session_id": "s", "effort": "ultracode"}', "ultracode", True),
    ('{"type": "set_voice", "enabled": false, "enabled": true}', "enabled", True),
]


@pytest.mark.parametrize(("raw", "field", "read"), ALSO_TAKEN)
def test_the_engine_takes_the_forms_the_schemas_text_names(raw: str, field: str, read: Any) -> None:
    value = getattr(protocol.parse_client_message(raw), field)
    assert (type(value), value) == (type(read), read)


@pytest.mark.parametrize(
    "raw",
    [
        '{"type": "attach", "session_id": "s", "from_seq": 7.5}',
        '{"type": "attach", "session_id": "s", "from_seq": "0"}',  # the limit is 1
        '{"type": "set_voice", "enabled": 2}',
        '{"type": "set_voice", "enabled": " true"}',
        '{"type": "set_voice", "enabled": null}',
        '{"type": "end_session", "session_id": 7}',
        '{"type": "reset_config_value", "path": ["tiers", 1.0]}',
        '{"type": "set_config_value", "path": ["tiers", true], "value": 1}',
    ],
)
def test_the_engine_takes_no_more_than_that(raw: str) -> None:
    with pytest.raises(protocol.HandshakeError):
        protocol.parse_client_message(raw)


def test_a_message_that_uses_both_of_its_shapes_is_taken() -> None:
    link = "tstdesk://pair?h=100.64.0.7&p=8080&c=ABCD2345&n=tower"
    both = {"link": link, "host": "100.64.0.9", "port": 9, "code": "ZZZZ9999"}
    message = protocol.parse_client_message(json.dumps({"type": "add_machine", **both}))
    assert isinstance(message, protocol.AddMachine)
    by_link = parse_target(link=link)
    assert parse_target(**message.model_dump(exclude={"type"})) == by_link
    assert parse_target(**{**both, "link": " "}).host == "100.64.0.9"


def _taken(name: str, frame: dict[str, Any]) -> bool:
    """Whether the schema's *name* takes *frame*."""
    one = {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]}
    return bool(jsonschema.Draft202012Validator(one).is_valid(frame))


def _dump(sample: Any) -> str:
    return str(sample.model_dump_json())


def test_the_handshake_replies_are_what_their_models_say() -> None:
    hello = protocol.build_hello_ack("mid_0123456789abcdef", "desk", engine_version="0.5.20")
    ack = json.loads(hello)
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
