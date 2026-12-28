"""Reads ``tstd.protocol`` into one description of the wire (TD-5566).

The description is what every copy is written from. The names, types and
defaults are the models' own; the texts and tags are read from the source,
because Python keeps no comment at run time.
"""

from __future__ import annotations

import ast
import re
import sys
import types
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import get_args

from pydantic import BaseModel

import tstd.protocol as protocol

from .comments import CLASS_TAGS, FIELD_TAGS, Comment, comment_above, docstring, plain
from .types import WireType, read_type, refs

#: The three parts of ``protocol.py``, in its order.
BASE, CLIENT, DAEMON = "Base types", "Client → Daemon", "Daemon → Client"


@dataclass(frozen=True)
class WireField:
    """One field of a wire type."""

    name: str
    type: WireType
    required: bool
    #: Has a default, and the window may still count on it.
    always: bool
    comment: str
    #: The window's name for the field's type, and what it leaves out of it.
    type_name: str | None
    values: tuple[str, ...]
    not_null: bool

    @property
    def optional(self) -> bool:
        """Whether a reader has to expect the field to be missing."""
        return not (self.required or self.always)


@dataclass(frozen=True)
class WireModel:
    """One object that goes over the wire."""

    cls: type[BaseModel]
    base: str | None
    doc: str
    tags: dict[str, str]
    fields: tuple[WireField, ...]
    section: str

    @property
    def name(self) -> str:
        """Its Python name."""
        return self.cls.__name__

    @property
    def window_name(self) -> str:
        """Its name in the window's file."""
        return self.tags.get("name", self.name)

    @cached_property
    def message_type(self) -> str | None:
        """Its ``type``, when it is a message."""
        info = self.cls.model_fields.get("type")
        values = get_args(info.annotation) if info else ()
        return values[0] if len(values) == 1 and isinstance(values[0], str) else None

    def said(self, tag: str) -> tuple[str, ...]:
        """The fields that ``@omits``, ``@local`` or ``@own`` names."""
        return tuple(re.findall(r"\w+", self.tags.get(tag, "")))

    @cached_property
    def shapes(self) -> dict[str, tuple[str, ...]]:
        """``@shapes``: the name of each shape and its fields."""
        found = re.findall(r"(\w+)\(([^)]*)\)", self.tags.get("shapes", ""))
        return {name: tuple(re.findall(r"\w+", names)) for name, names in found}


@dataclass(frozen=True)
class WireValues:
    """A named type that is no object: a list of values, or a plain union."""

    name: str
    type: WireType
    comment: str
    section: str


@dataclass(frozen=True)
class Wire:
    """Everything that goes over the wire, in the order of ``protocol.py``."""

    types: tuple[WireModel | WireValues, ...]
    client: tuple[WireModel, ...]
    daemon: tuple[WireModel, ...]
    #: In neither union: what the engine sends straight to one client.
    replies: tuple[WireModel, ...]

    @cached_property
    def by_name(self) -> dict[str, WireModel | WireValues]:
        """Each type by its Python name."""
        return {entry.name: entry for entry in self.types}


class _Module:
    """One module's source, with its classes and value lists by name."""

    def __init__(self, module: types.ModuleType) -> None:
        self.module = module
        self.lines = Path(str(module.__file__)).read_text(encoding="utf-8").split("\n")
        self.classes: dict[str, ast.ClassDef] = {}
        self.values: dict[str, ast.Assign] = {}
        self.imported: dict[str, str] = {}
        for node in ast.parse("\n".join(self.lines)).body:
            if isinstance(node, ast.ClassDef):
                self.classes[node.name] = node
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                self.values[node.targets[0].id] = node
            elif isinstance(node, ast.ImportFrom) and node.level:
                package = str(module.__package__).split(".")
                home = ".".join(package[: len(package) - node.level + 1])
                for name in node.names:
                    self.imported[name.name] = f"{home}.{node.module}"


class _Reader:
    """Follows the types out from ``protocol.py``, each one once."""

    def __init__(self) -> None:
        self.modules: dict[str, _Module] = {}
        self.types: dict[str, WireModel | WireValues] = {}
        #: The types being read: a model may name itself (``ConfigNode``).
        self.open: set[str] = set()

    def module(self, name: str) -> _Module:
        if name not in self.modules:
            self.modules[name] = _Module(sys.modules[name])
        return self.modules[name]

    def home(self, name: str, module: _Module) -> _Module:
        """The module that defines *name*, seen from *module*."""
        while name not in module.classes and name not in module.values:
            module = self.module(module.imported[name])
        return module

    def add(self, name: str, seen_from: _Module, section: str) -> None:
        if name in self.types or name in self.open:
            return
        self.open.add(name)
        module = self.home(name, seen_from)
        if name in module.classes:
            self.add_model(module.classes[name], module, section)
        else:
            self.add_values(name, module, section)

    def add_values(self, name: str, module: _Module, section: str) -> None:
        node = module.values[name]
        comment = comment_above(module.lines, node.lineno, set(), name)
        self.types[name] = WireValues(
            name, self.read(node.value, module, section), plain(comment.text), section
        )

    def add_model(self, node: ast.ClassDef, module: _Module, section: str) -> None:
        cls: type[BaseModel] = getattr(module.module, node.name)
        comment = comment_above(module.lines, node.lineno, CLASS_TAGS, node.name)
        base = cls.__base__
        named = base.__name__ if base not in (BaseModel, None) else None
        if named:
            self.add(named, module, section)
        own = [entry for entry in node.body if isinstance(entry, ast.AnnAssign)]
        always = self.always(comment, cls) | self.promised(named)
        fields = tuple(self.field(entry, cls, module, section, always) for entry in own)
        model = WireModel(
            cls, named, docstring(cls.__dict__.get("__doc__")), comment.tags, fields, section
        )
        said = {name for tag in ("omits", "local", "own") for name in model.said(tag)}
        said |= {name for names in model.shapes.values() for name in names}
        if unknown := said - set(cls.model_fields):
            raise ValueError(f"{node.name}: its tags name {sorted(unknown)}: no such field")
        self.types[node.name] = model

    def always(self, comment: Comment, cls: type[BaseModel]) -> set[str]:
        """The fields ``@always`` names; each has to be there, with a default."""
        said = comment.tags.get("always", "")
        defaulted = {name for name, info in cls.model_fields.items() if not info.is_required()}
        named = set(re.findall(r"\w+", said))
        if stale := named - defaulted:
            raise ValueError(f"{cls.__name__}: @always names {sorted(stale)}: no default there")
        return named

    def promised(self, base: str | None) -> set[str]:
        """What the base says is always there: a default here (``seq: int = 1``) keeps that."""
        entry = self.types.get(base or "")
        if not isinstance(entry, WireModel):
            return set()
        return {field.name for field in entry.fields if field.required}

    def field(
        self,
        node: ast.AnnAssign,
        cls: type[BaseModel],
        module: _Module,
        section: str,
        always: set[str],
    ) -> WireField:
        assert isinstance(node.target, ast.Name)
        name = node.target.id
        info = cls.model_fields[name]
        comment = comment_above(module.lines, node.lineno, FIELD_TAGS, f"{cls.__name__}.{name}")
        text = comment.text or info.description or ""
        values = comment.tags.get("values", "")
        return WireField(
            name=name,
            type=self.read(node.annotation, module, section),
            required=info.is_required(),
            always=name in always,
            comment=plain(text),
            type_name=comment.tags.get("name"),
            values=tuple(re.findall(r'"([^"]*)"', values)),
            not_null="notnull" in comment.tags,
        )

    def read(self, node: ast.expr, module: _Module, section: str) -> WireType:
        """Read an annotation, and the types it names before the one that names them."""
        names = set(module.classes) | set(module.values) | set(module.imported)
        wire = read_type(node, names)
        for name in refs(wire):
            self.add(name, module, section)
        return wire


def _sections(module: _Module) -> list[tuple[int, str]]:
    """Where each part of ``protocol.py`` starts."""
    starts = [(1, BASE)]
    for number, line in enumerate(module.lines, start=1):
        for section in (CLIENT, DAEMON):
            if line.startswith(f"# ── {section} ─"):
                starts.append((number, section))
    if [section for _, section in starts] != [BASE, CLIENT, DAEMON]:
        raise ValueError(f"protocol.py has lost a heading: found {starts}")
    return starts


def _members(union: object) -> list[type[BaseModel]]:
    return list(get_args(get_args(union)[0]))


def read_wire() -> Wire:
    """Describe the wire as ``tstd.protocol`` has it now."""
    reader = _Reader()
    module = reader.module(protocol.__name__)
    starts = _sections(module)
    for name, node in module.classes.items():
        cls = getattr(protocol, name)
        if issubclass(cls, BaseModel):
            section = [title for line, title in starts if line < node.lineno][-1]
            reader.add(name, module, section)
    found = reader.types

    def models(classes: list[type[BaseModel]]) -> tuple[WireModel, ...]:
        named = [found[cls.__name__] for cls in classes]
        return tuple(entry for entry in named if isinstance(entry, WireModel))

    client = models(_members(protocol.ClientMessageT))
    daemon = models(_members(protocol.DaemonEventT))
    inside = {entry.name for entry in (*client, *daemon)}
    outside = [e for e in found.values() if isinstance(e, WireModel) and e.message_type]
    replies = tuple(entry for entry in outside if entry.name not in inside)
    # Nobody else would notice: every copy is written from the models, so they agree.
    if forgotten := [entry.name for entry in replies if "reply" not in entry.tags]:
        raise ValueError(
            f"{', '.join(forgotten)}: in neither union. Name a message in ClientMessageT or "
            "DaemonEventT and in the list of types beside it; one that the engine answers a "
            "client with outside both takes a `#: @reply` above its class"
        )
    return Wire(tuple(found.values()), client, daemon, replies)
