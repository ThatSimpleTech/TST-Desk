"""Makes a sample of each message that has none written by hand (TD-5566).

``generate_protocol_fixtures.py`` holds the samples whose values a test
reads. A message without one still gets a sample here, made from its
types, so the window's tests and any other reader see every message. One
whose own checks refuse such values needs its sample written by hand.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from .source import Wire, WireModel, WireValues
from .types import NULL, ListOf, MapOf, OneOf, Plain, Ref, Values, WireType

#: The value of a plain field. Text is the field's own name.
PLAIN: dict[str, Any] = {
    "integer": 1,
    "number": 1.0,
    "boolean": True,
    "datetime": "2026-01-01T00:00:00Z",
    "null": None,
}


def missing_samples(wire: Wire, have: set[str]) -> dict[str, BaseModel]:
    """A sample by ``type`` for each message that *have* does not name."""
    made = {}
    for entry in (*wire.client, *wire.daemon):
        name = entry.message_type
        if name is not None and name not in have:
            made[name] = entry.cls.model_validate(_model(entry, wire))
    return made


def _model(entry: WireModel, wire: Wire) -> dict[str, Any]:
    """Every field of the model, with a value. Inherited fields keep their defaults."""
    out: dict[str, Any] = {}
    if entry.base:
        base = wire.by_name[entry.base]
        assert isinstance(base, WireModel)
        out = {f.name: _value(f.type, f.name, wire) for f in base.fields if f.required}
    return out | {
        field.name: field.values[0] if field.values else _value(field.type, field.name, wire)
        for field in entry.fields
    }


def _value(kind: WireType, name: str, wire: Wire) -> Any:
    match kind:
        case Plain(plain):
            return PLAIN.get(plain, name)
        case Values(values):
            return values[0]
        case ListOf(item):
            return [_value(item, name, wire)]
        case MapOf(value):
            return {name: _value(value, name, wire)}
        case OneOf(options):
            return _value(next(o for o in options if o != NULL), name, wire)
        case Ref(target):
            found = wire.by_name[target]
            if isinstance(found, WireValues):
                return _value(found.type, name, wire)
            return _model(found, wire)
