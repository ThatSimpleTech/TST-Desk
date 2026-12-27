"""Writes ``ui/src/lib/protocol.ts``, the window's types (TD-5566)."""

from __future__ import annotations

import textwrap

from .comments import paragraphs, wire_words
from .source import BASE, CLIENT, DAEMON, Wire, WireField, WireModel, WireValues
from .types import (
    ListOf,
    MapOf,
    OneOf,
    Plain,
    Ref,
    Values,
    WireType,
    literal,
    one_of,
    without_null,
)

WIDTH = 100
HEAD = """\
// Written by core/scripts/generate_protocol.py from core/tstd/protocol.py (TD-5566).
// Do not edit it here: change the Python side, then run the script.
//
// `?` is a field that may be missing: an older peer does not know it, or the
// sender left it out. What a missing one means is in its comment.
"""
PLAIN_NAMES = {
    "string": "string",
    "integer": "number",
    "number": "number",
    "boolean": "boolean",
    "null": "null",
    "any": "unknown",
    "json": "JsonValue",
    # Written as ISO 8601 text.
    "datetime": "string",
}
JSON_VALUE = """\
/** Any JSON value. */
export type JsonValue =
  | null
  | boolean
  | number
  | string
  | JsonValue[]
  | { [key: string]: JsonValue };
"""


def write_typescript(wire: Wire) -> str:
    """The whole file's text."""
    writer = _Writer(wire)
    parts = [HEAD, _heading(BASE), JSON_VALUE]
    for section, union, members in (
        (BASE, "", ()),
        (CLIENT, "ClientMessageUnion", wire.client),
        (DAEMON, "DaemonEventUnion", wire.daemon),
    ):
        if section != BASE:
            parts.append(_heading(section))
        for entry in wire.types:
            if entry.section == section:
                parts += writer.write(entry)
        if union:
            names = [entry.window_name for entry in members if entry.tags.get("window") != "no"]
            parts.append(_alias(union, " | ".join(names), ""))
    return "\n".join(parts)


class _Writer:
    def __init__(self, wire: Wire) -> None:
        self.wire = wire
        #: The names given to a field's type, with what each one is.
        self.named: dict[str, str] = {}

    def write(self, entry: WireModel | WireValues) -> list[str]:
        """The declarations of one type."""
        if isinstance(entry, WireValues):
            return [_alias(entry.name, self.type(entry.type), entry.comment)]
        return self.model(entry)

    def model(self, entry: WireModel) -> list[str]:
        if entry.shapes:
            return self.shapes(entry)
        base = self.wire.by_name.get(entry.base or "")
        above = {}
        if isinstance(base, WireModel):
            above = {field.name: self.type(field.type) for field in base.fields}
        before: list[str] = []
        lines = []
        for field in entry.fields:
            if field.name == "type" and entry.message_type:
                lines.append(f"  type: {literal(entry.message_type)};")
            elif field.comment or above.get(field.name) != self.type(field.type):
                before += self.name(field)
                lines += self.field(field)
        head = f"export interface {entry.window_name}"
        if isinstance(base, WireModel):
            head += f" extends {base.window_name}"
        body = "\n".join([f"{head} {{", *lines, "}\n"])
        return [*before, comment(entry.doc) + body]

    def shapes(self, entry: WireModel) -> list[str]:
        """A message with more than one form: a type for each, and the choice."""
        parts = []
        by_name = {field.name: field for field in entry.fields}
        for name, fields in entry.shapes.items():
            lines = [f"  type: {literal(entry.message_type)};"]
            for field in (by_name[one] for one in fields):
                lines.append(f"  {field.name}: {self.type(without_null(field.type))};")
            body = "\n".join([f"export interface {name} extends {entry.base} {{", *lines, "}\n"])
            parts.append(body)
        parts.append(_alias(entry.window_name, " | ".join(entry.shapes), entry.doc))
        return parts

    def name(self, field: WireField) -> list[str]:
        """The type a field's ``@name`` gives a name, the first time it is used."""
        if not field.type_name:
            return []
        body = self.type(without_null(self.narrowed(field.type, field)))
        if self.named.setdefault(field.type_name, body) != body:
            raise ValueError(f"@name {field.type_name} is two different types")
        if field.type_name in self.named and self.named[field.type_name] is not body:
            return []
        return [_alias(field.type_name, body, field.comment)]

    def field(self, field: WireField) -> list[str]:
        wire = self.narrowed(field.type, field)
        if field.type_name:
            null = " | null" if without_null(wire) != wire else ""
            text, said = field.type_name + null, ""
        else:
            text, said = self.type(wire), field.comment
        mark = "?" if field.optional else ""
        line = f"  {field.name}{mark}: {text};"
        if len(line) > WIDTH and isinstance(wire, OneOf | Values):
            options = "".join(f"\n    | {option}" for option in text.split(" | "))
            line = f"  {field.name}{mark}:{options};"
        return [comment(said, "  ") + line]

    @staticmethod
    def narrowed(wire: WireType, field: WireField) -> WireType:
        """The type as the window takes it: ``@values`` for a plain string, ``@notnull``."""
        if field.not_null:
            wire = without_null(wire)
        if not field.values:
            return wire
        options = wire.options if isinstance(wire, OneOf) else (wire,)
        if Plain("string") not in options:
            raise ValueError(f"{field.name}: @values is for a plain string")
        return one_of(
            [Values(field.values) if option == Plain("string") else option for option in options]
        )

    def type(self, wire: WireType) -> str:
        match wire:
            case Plain(name):
                return PLAIN_NAMES[name]
            case Values(values):
                return " | ".join(literal(value) for value in values)
            case Ref(name):
                entry = self.wire.by_name.get(name)
                return entry.window_name if isinstance(entry, WireModel) else name
            case ListOf(item):
                text = self.type(item)
                several = len(getattr(item, "options", getattr(item, "values", ()))) > 1
                return f"({text})[]" if several else f"{text}[]"
            case MapOf(value):
                return f"Record<string, {self.type(value)}>"
            case OneOf(options):
                parts = dict.fromkeys(self.type(option) for option in options)
                return " | ".join(parts)
        raise AssertionError(wire)


def _heading(section: str) -> str:
    return f"// ── {section} ".ljust(70, "─") + "\n"


def _alias(name: str, body: str, said: str) -> str:
    line = f"export type {name} = {body};"
    if len(line) > WIDTH:
        line = (
            f"export type {name} =" + "".join(f"\n  | {part}" for part in body.split(" | ")) + ";"
        )
    return comment(said) + line + "\n"


def comment(text: str, indent: str = "") -> str:
    """The text as a doc comment above a declaration, or nothing."""
    text = wire_words(text).replace("*/", "*\\/")
    if not text:
        return ""
    lines: list[str] = []
    for number, paragraph in enumerate(paragraphs(text)):
        if number:
            lines.append("")
        lines += textwrap.wrap(
            paragraph, 88 - len(indent), break_long_words=False, break_on_hyphens=False
        )
    if len(lines) == 1:
        return f"{indent}/** {lines[0]} */\n"
    body = f"\n{indent} *  ".join(lines).replace(" *  \n", " *\n")
    return f"{indent}/** {body} */\n"
