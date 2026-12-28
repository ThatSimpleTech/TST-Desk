"""Writes ``docs/protocol.schema.json``: every message, for a program in any language (TD-5566).

The shapes and limits are pydantic's own JSON Schema (draft 2020-12). Added
to it: the texts, named value lists, the defaults pydantic leaves out, and
what JSON Schema has no word for, under keys that start with ``x-``.
"""

from __future__ import annotations

import inspect
import json
from typing import Any

from pydantic.json_schema import models_json_schema
from pydantic_core import to_jsonable_python

from tstd.protocol import MIN_PROTOCOL_VERSION, PROTOCOL_VERSION

from .comments import paragraphs, plain, wire_words
from .source import Wire, WireField, WireModel, WireValues
from .types import OneOf, Plain, Values, refs

READ_ME = """\
Every message between TST Desk's engine (the daemon) and a client. Written by
core/scripts/generate_protocol.py from core/tstd/protocol.py; do not edit it.

A message is one JSON object, told apart by its `type`. AnyClientMessage lists what a
client sends, AnyDaemonEvent the events the engine sends, and AnyReply what it sends
straight to one client and is no event: the answers to the first frame, and a refusal.
Only `error` is in two lists: with a `seq` it is the event Error, without one it is
ErrorReply. docs/architecture.md says when each is sent.

Reading: a field that is not in `required` may be missing, because an older peer does not
know it; `default` is then its value. Ignore a field you do not know, and a `type` you do
not know. The engine ignores unknown fields too, except where `additionalProperties` is
false: there it refuses the message.

Writing: the engine writes every field of an event or a reply, its defaults and nulls too,
with three exceptions. The fields in `x-left-out-when-null` are left out when they are
null. The fields in `x-left-out-for-a-phone` are for the window on the engine's own
computer: a phone or another computer is never sent them. The fields in
`x-own-value-for-a-phone` are about the phone or computer that reads them: each is sent its
own value, and a frame sent to all of them at once goes without the field. A client may
leave out any field that is not required.

Taking: a part that reads a client's messages in the engine's place takes everything the
engine takes, and that is more than the types here say. The limits hold for the value as it
is read:
- A whole number may also come as `7.0`, as text (`"7"`, `"7.0"`, `"+7"`, `" 7 "`,
  `"1_000"`), or as true or false (1 and 0). A number may come the same ways, and as text
  like `"7.5"`, `"1e3"`, `"inf"` or `"nan"`. Where the field takes text too, text stays text.
- True or false may also come as 1 or 0, or as the text `true`, `false`, `t`, `f`, `yes`,
  `no`, `y`, `n`, `on`, `off`, `1` or `0`, in small or capital letters.
- A value may be an older client's word for it, such as `ultracode` for the effort of
  `set_effort`. The message's `x-engine-checks` says how it is read.
- A message may use more than one of its `x-shapes`, such as `add_machine` with a link and
  an address. Its description says which one counts.
- The JSON is read as Python reads it: of a name that stands twice the last one counts, and
  `NaN` and `Infinity` are numbers. `NaN` is inside no `minimum` or `maximum`.

`x-engine-checks` says what the engine checks or changes beyond this file. `x-values` are
the only values a field holds whose type is a plain string. `x-shapes` are the forms a
message may take, each with only the fields named; a client writes exactly one of them.
`x-counted-on` are fields with a default that the window reads without expecting them to
be missing."""


#: When a field of an event is not written, and the tag that says so.
LEFT_OUT = {
    "x-left-out-when-null": "omits",
    "x-left-out-for-a-phone": "local",
    "x-own-value-for-a-phone": "own",
}


def write_schema(wire: Wire) -> str:
    """The schema file's text."""
    models = [entry for entry in wire.types if isinstance(entry, WireModel)]
    _, found = models_json_schema(
        [(entry.cls, "validation") for entry in models], ref_template="#/$defs/{model}"
    )
    shapes: dict[str, Any] = found["$defs"]
    defs: dict[str, Any] = {}
    for entry in wire.types:
        if isinstance(entry, WireValues):
            defs[entry.name] = _values(entry)
        else:
            defs[entry.name] = _model(entry, shapes[entry.name], wire)
    defs["JsonValue"] = {"description": "Any JSON value."}
    unions = {
        "AnyClientMessage": ("What a client sends.", wire.client),
        "AnyDaemonEvent": ("What the engine sends.", wire.daemon),
        "AnyReply": ("What the engine sends straight to one client, without a seq.", wire.replies),
    }
    for name, (says, members) in unions.items():
        if members:
            defs[name] = _any_of(says, members)
    whole = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TST Desk's messages",
        "description": "\n\n".join(paragraphs(READ_ME)),
        "x-protocol-version": PROTOCOL_VERSION,
        "x-min-protocol-version": MIN_PROTOCOL_VERSION,
        "anyOf": [{"$ref": f"#/$defs/{name}"} for name in unions if name in defs],
        "$defs": defs,
    }
    return json.dumps(whole, indent=1, ensure_ascii=False) + "\n"


def _text(text: str) -> dict[str, str]:
    said = wire_words("\n\n".join(paragraphs(text)))
    return {"description": said} if said else {}


def _any_of(says: str, members: tuple[WireModel, ...]) -> dict[str, Any]:
    links = {str(entry.message_type): f"#/$defs/{entry.name}" for entry in members}
    return {
        "description": says,
        "oneOf": [{"$ref": link} for link in links.values()],
        "discriminator": {"propertyName": "type", "mapping": links},
    }


def _values(entry: WireValues) -> dict[str, Any]:
    """A named list of values, or a named plain union (``str | int``)."""
    if isinstance(entry.type, Values):
        return {**_text(entry.comment), "type": "string", "enum": list(entry.type.values)}
    return {**_text(entry.comment), "type": _plain_types(entry)}


def _plain_types(entry: WireValues) -> list[str]:
    options = entry.type.options if isinstance(entry.type, OneOf) else (entry.type,)
    names = [option.name for option in options if isinstance(option, Plain)]
    if len(names) != len(options):
        raise ValueError(f"{entry.name}: a named type is a list of values or of plain types")
    return names


def _model(entry: WireModel, shape: dict[str, Any], wire: Wire) -> dict[str, Any]:
    """One object: pydantic's schema in a fixed order, with the texts."""
    out: dict[str, Any] = {**_text(entry.doc), "type": "object"}
    if "additionalProperties" in shape:
        out["additionalProperties"] = shape["additionalProperties"]
    comments = _fields(entry, wire)
    out["properties"] = {
        name: _property(entry, name, part, comments.get(name), wire)
        for name, part in shape.get("properties", {}).items()
    }
    if required := shape.get("required"):
        out["required"] = required
    if entry.message_type and "type" not in out.get("required", ()):
        # The models give ``type`` a default; on the wire it is what tells
        # the messages apart, so it is always there.
        out["required"] = ["type", *out.get("required", [])]
    if entry.shapes:
        out["x-shapes"] = {name: list(names) for name, names in entry.shapes.items()}
    for key, tag in LEFT_OUT.items():
        if names := _said(entry, tag, wire):
            out[key] = names
    counted = [field.name for field in comments.values() if field.always]
    if counted := [name for name in counted if name not in out.get("required", ())]:
        out["x-counted-on"] = counted
    if checks := _checks(entry):
        out["x-engine-checks"] = checks
    return out


def _said(entry: WireModel, tag: str, wire: Wire) -> list[str]:
    """The fields the tag names, with those of its base."""
    base = wire.by_name.get(entry.base or "")
    above = _said(base, tag, wire) if isinstance(base, WireModel) else []
    return [*above, *entry.said(tag)]


def _fields(entry: WireModel, wire: Wire) -> dict[str, WireField]:
    """The model's fields with those of its base."""
    base = wire.by_name.get(entry.base or "")
    above = _fields(base, wire) if isinstance(base, WireModel) else {}
    return above | {field.name: field for field in entry.fields}


def _property(
    entry: WireModel, name: str, part: dict[str, Any], field: WireField | None, wire: Wire
) -> dict[str, Any]:
    part = {key: value for key, value in _untitled(part).items() if key != "description"}
    if field is None:
        return part
    for used in refs(field.type):
        named = wire.by_name.get(used)
        if isinstance(named, WireValues):
            part = _use_name(part, named)
    info = entry.cls.model_fields[name]
    if "default" not in part and not info.is_required():
        part["default"] = to_jsonable_python(info.get_default(call_default_factory=True))
    if field.values:
        part["x-values"] = list(field.values)
    if name == "type" and entry.message_type:
        part = {"const": entry.message_type}
    if "$ref" in part and len(part) == 1 and not field.comment:
        return part
    return {**_text(field.comment), **part}


def _untitled(part: Any) -> Any:
    """Without pydantic's ``title``, which only repeats the field's name."""
    if isinstance(part, dict):
        return {
            key: value if key in ("default", "enum", "const") else _untitled(value)
            for key, value in part.items()
            if key != "title"
        }
    return [_untitled(value) for value in part] if isinstance(part, list) else part


def _use_name(part: Any, named: WireValues) -> Any:
    """Point at a named value list instead of writing its values out again."""
    if isinstance(part, list):
        return [_use_name(value, named) for value in part]
    if not isinstance(part, dict):
        return part
    if isinstance(named.type, Values):
        found = part.get("enum") == list(named.type.values)
    else:
        found = part.get("anyOf") == [{"type": plain_type} for plain_type in _plain_types(named)]
    if found:
        rest = {key: value for key, value in part.items() if key not in ("anyOf", "enum", "type")}
        return {"$ref": f"#/$defs/{named.name}", **rest}
    return {key: _use_name(value, named) for key, value in part.items()}


def _checks(entry: WireModel) -> list[str]:
    """What the model's own validators do, in their docstrings' words."""
    decorators = entry.cls.__pydantic_decorators__
    out = []
    for check in (*decorators.field_validators.values(), *decorators.model_validators.values()):
        fields = ", ".join(getattr(check.info, "fields", ()))
        says = " ".join(paragraphs(inspect.getdoc(check.func) or check.cls_var_name))
        says = plain(says)
        out.append(wire_words(f"`{fields}`: {says}" if fields else says))
    return out
