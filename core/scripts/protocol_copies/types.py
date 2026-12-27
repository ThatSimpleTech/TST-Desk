"""The type of a wire field, read from its annotation (TD-5566)."""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from typing import Any

#: Python's name for a plain value, and the wire's.
PLAIN = {
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "Any": "any",
    "JsonValue": "json",
    "datetime": "datetime",
}


@dataclass(frozen=True)
class Plain:
    """A plain value: string, integer, number, boolean, null, any, json or datetime."""

    name: str


@dataclass(frozen=True)
class Values:
    """One of a fixed list of values."""

    values: tuple[Any, ...]


@dataclass(frozen=True)
class Ref:
    """Another wire type, by its Python name."""

    name: str


@dataclass(frozen=True)
class ListOf:
    """A list of one type."""

    item: WireType


@dataclass(frozen=True)
class MapOf:
    """An object used as a map: any string is a key."""

    value: WireType


@dataclass(frozen=True)
class OneOf:
    """Any of these types."""

    options: tuple[WireType, ...]


WireType = Plain | Values | Ref | ListOf | MapOf | OneOf
NULL = Plain("null")


def one_of(options: list[WireType]) -> WireType:
    """A union without repeats; one option is that option."""
    flat: list[WireType] = []
    for option in options:
        for part in option.options if isinstance(option, OneOf) else (option,):
            if part not in flat:
                flat.append(part)
    return flat[0] if len(flat) == 1 else OneOf(tuple(flat))


def without_null(wire: WireType) -> WireType:
    """The type when it is not null."""
    if isinstance(wire, OneOf):
        return one_of([option for option in wire.options if option != NULL])
    return wire


def read_type(node: ast.expr, names: set[str]) -> WireType:
    """Read an annotation. *names* are the models and value lists it may name."""
    if isinstance(node, ast.Constant) and node.value is None:
        return NULL
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return one_of([read_type(node.left, names), read_type(node.right, names)])
    if isinstance(node, ast.Name):
        if node.id in PLAIN:
            return Plain(PLAIN[node.id])
        if node.id in names:
            return Ref(node.id)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        inner = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        match node.value.id:
            case "Annotated":
                return read_type(inner[0], names)
            case "Literal":
                return Values(tuple(ast.literal_eval(value) for value in inner))
            case "list":
                return ListOf(read_type(inner[0], names))
            case "dict":
                return MapOf(read_type(inner[1], names))
    raise ValueError(f"no wire type for the annotation {ast.unparse(node)!r}")


def refs(wire: WireType) -> list[str]:
    """The names a type uses, in order."""
    match wire:
        case Ref(name):
            return [name]
        case ListOf(item) | MapOf(item):
            return refs(item)
        case OneOf(options):
            return [name for option in options for name in refs(option)]
    return []


def literal(value: Any) -> str:
    """A value as it is written in JSON and in TypeScript."""
    return json.dumps(value, ensure_ascii=False)
