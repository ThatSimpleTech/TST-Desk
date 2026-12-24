"""Leave out, or rename, a setting the model server refuses (TD-5516).

Hosted models drop settings that older ones took. OpenAI's current ones
refuse ``max_tokens`` and ask for ``max_completion_tokens``, others take no
``temperature`` beside their own, or no ``reasoning_effort``. The app sends
all three, so one refusal stopped the setup test, every chat message and
the calls the app makes for itself.

A 400 (or 422) that names a setting of the request is answered here: the
request goes out again without that setting, or under the name the server
asks for. What worked is kept per server and model, for as long as the
engine runs, so the next request is right the first time. A refusal that
names no setting is not touched: sending it again would only be refused
again.

The wording is the only thing to go by, since servers do not share a code
for this. ``error.param`` and the ``loc`` of a validation error are used
when they are there.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .logging import get_logger

if TYPE_CHECKING:
    from .provider import ProviderError

log = get_logger("tstd.request_adapt")

#: What the request says, not how it is to be answered. Never left out.
_CONTENT = frozenset({"model", "messages", "input", "instructions", "system", "tools", "stream"})

#: One-word settings that a sentence only uses for the setting itself. The
#: others (``stop``, ``seed``, ``user``) count only in quotes.
_PLAIN = frozenset({"temperature"})

#: A server that names what the setting asks for instead of the setting.
_NO_THINKING = re.compile(r"\bnot support (?:thinking|reasoning)\b", re.IGNORECASE)
_THINKING_SETTINGS = ("reasoning_effort", "reasoning.effort", "think")

# ``"loc": ["body", "top_k"]`` in JSON, or the Python tuple some servers quote.
_LOC = re.compile(r"""['"]loc['"]\s*:\s*[\[(]\s*['"]body['"]((?:\s*,\s*['"]\w+['"])+)""")
# ``messages.0.content: ...``: the path a validation message opens with.
_LEADING_PATH = re.compile(r"\s*([A-Za-z_]\w*)(?:[.\[]\S*)?: ")
_INSTEAD = re.compile(
    r"\b(?:use|did you mean|replaced (?:by|with)|renamed to|in favou?r of)\s+"
    r"(?:the\s+)?(?:parameter\s+)?['\"`]?([A-Za-z]\w*(?:\.\w+)*)",
    re.IGNORECASE,
)

# The server refuses the setting whatever its value ...
_BY_NAME = re.compile(
    r"not (?:supported|permitted|allowed)|unsupported param|unknown|unrecogni[sz]ed|unexpected"
    r"|deprecated|does not (?:support|accept|take)|cannot be (?:used|set)",
    re.IGNORECASE,
)
# ... or only the value it had.
_BY_VALUE = re.compile(
    r"(?:unsupported|invalid) value|supported values|only .{0,40}(?:allowed|supported|accepted)"
    r"|must be|too (?:large|high|small|low)|at (?:most|least)|(?:greater|less) than|out of range",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Refusal:
    """One setting a server refused, and what is done about it."""

    #: The setting as it stands in the request: ``temperature``, ``reasoning.effort``.
    setting: str
    #: The name the server asked for, or empty: the setting is left out.
    sent_as: str = ""
    #: The value it refused. Read only with ``value_only``.
    value: Any = None
    #: Another value of the same setting is still sent.
    value_only: bool = False

    def applies_to(self, body: dict[str, Any]) -> bool:
        found, value = _get(body, self.setting)
        return found and (not self.value_only or value == self.value)

    def change(self, body: dict[str, Any]) -> dict[str, Any]:
        """*body* without the setting, or with it under the new name."""
        _found, value = _get(body, self.setting)
        changed = _without(body, self.setting.split("."))
        return _with(changed, self.sent_as.split("."), value) if self.sent_as else changed

    def label(self) -> str:
        """The setting as a person reads it, with the value when only that was refused."""
        shown = self.value_only and isinstance(self.value, str | int | float)
        return f"{self.setting} ({self.value})" if shown else self.setting


class RefusedSettings:
    """What each model on each server was found to refuse.

    One instance per engine, shared by every client it builds
    (``Daemon._build_client``). It is not saved: a server that learns to
    take a setting is asked again after a restart, at the price of one
    refused request per model.
    """

    def __init__(self) -> None:
        self._known: dict[tuple[str, str], list[Refusal]] = {}

    def open(self, server: str, model: str, body: dict[str, Any]) -> Adapting:
        """One call's request, already without what is known to be refused."""
        for refusal in self._known.get((server, model), ()):
            if refusal.applies_to(body):
                body = refusal.change(body)
        return Adapting(self, server, model, body)

    def learn(self, server: str, model: str, refusals: Iterable[Refusal]) -> None:
        known = self._known.setdefault((server, model), [])
        for refusal in refusals:
            if refusal in known:
                continue
            known.append(refusal)
            # The one sign in the log: from here on it is left out in silence.
            log.warning(
                "model server refused a setting",
                extra={
                    "extra_fields": {
                        "base_url": server,
                        "model": model,
                        "setting": refusal.label(),
                        "sent_as": refusal.sent_as or None,
                    }
                },
            )

    def left_out(self, server: str, model: str) -> list[str]:
        """The settings that are not sent to *model*, for a person to read."""
        known = self._known.get((server.rstrip("/"), model), ())
        return [refusal.label() for refusal in known if not refusal.sent_as]


class Adapting:
    """One call's request while the server's refusals are worked through."""

    def __init__(
        self, memory: RefusedSettings, server: str, model: str, body: dict[str, Any]
    ) -> None:
        self.body = body
        self._memory = memory
        self._server = server
        self._model = model
        self._made: list[Refusal] = []
        self._first: ProviderError | None = None

    def adapt(self, error: ProviderError) -> bool:
        """Change the request so *error* does not happen again; False when it cannot be.

        Every change takes a setting out or gives it its one new name, so
        this ends however long a server goes on refusing.
        """
        if error.status_code not in (400, 422) or error.retryable:
            return False
        if error.code not in ("bad_request", "request_refused"):
            return False  # a full window or a chat template: neither is a setting
        setting = _named(error, _settings(self.body))
        if setting is None:
            return False
        self._first = self._first or error
        refusal = self._refusal(error.message, setting)
        self._made.append(refusal)
        self.body = refusal.change(self.body)
        return True

    def _refusal(self, message: str, setting: str) -> Refusal:
        _found, value = _get(self.body, setting)
        quoted = isinstance(value, str) and re.search(rf"['\"`]{re.escape(value)}['\"`]", message)
        if quoted or _BY_VALUE.search(message) or not _BY_NAME.search(message):
            return Refusal(setting, value=value, value_only=True)
        renamed_already = any(made.sent_as == setting for made in self._made)
        sent_as = "" if renamed_already else _new_name(message, setting, self.body)
        return Refusal(setting, sent_as)

    def accepted(self) -> None:
        """The server took the request as it stands now: keep what that needed."""
        if self._made:
            self._memory.learn(self._server, self._model, self._made)
            self._made = []

    def final(self, error: ProviderError) -> ProviderError:
        """The error to hand on when the request stays refused.

        A server that now misses what was left out ("max_tokens: Field
        required") is answering our change. The first refusal is about what
        was asked for, so that is the one a person can act on.
        """
        removed = [made.setting for made in self._made if not made.sent_as]
        if self._first is not None and error.status_code in (400, 422):
            return self._first if _named(error, removed) is not None else error
        return error


def _settings(body: dict[str, Any], prefix: str = "") -> Iterator[str]:
    """The settings in *body*, a key inside a setting as ``outer.inner``."""
    for key, value in body.items():
        if not prefix and key in _CONTENT:
            continue
        if isinstance(value, dict):
            yield from _settings(value, f"{prefix}{key}.")
        yield f"{prefix}{key}"


def _tokens(name: str) -> list[str]:
    return [token for token in re.split(r"[._]", name.lower()) if token]


def _named(error: ProviderError, settings: Iterable[str]) -> str | None:
    """The one of *settings* that *error* refuses, or None."""
    settings = list(settings)
    pointed_at = [*_params(error.detail), *_locs(f"{error.message}\n{error.detail}")]
    if pointed_at:
        for name in pointed_at:
            for setting in settings:
                if _tokens(setting) == _tokens(name):
                    return setting
        return None  # it names a message or a tool, not a setting
    leading = _LEADING_PATH.match(error.message)
    if leading is not None and leading.group(1) in _CONTENT:
        return None
    mentions = [
        (found.start(), -len(setting), setting)
        for setting in settings
        if (found := _mention(setting).search(error.message)) is not None
    ]
    if mentions:
        return min(mentions)[2]
    if _NO_THINKING.search(error.message):
        return next((name for name in _THINKING_SETTINGS if name in settings), None)
    return None


def _mention(setting: str) -> re.Pattern[str]:
    """Matches *setting* in a sentence, in the spellings servers use for it."""
    tokens = _tokens(setting)
    if len(tokens) > 1:
        # max_tokens, maxTokens, "max tokens"; reasoning.effort, reasoning_effort.
        spelled = r"[\s._-]?".join(map(re.escape, tokens))
        whole = rf"(?<![A-Za-z0-9_.]){spelled}(?![A-Za-z0-9_])"
        leaf = setting.rpartition(".")[2]
        if leaf != setting and "_" in leaf:
            whole = rf"{whole}|(?<![A-Za-z0-9_]){re.escape(leaf)}(?![A-Za-z0-9_])"
        return re.compile(whole, re.IGNORECASE)
    word = re.escape(setting)
    if setting in _PLAIN:
        return re.compile(rf"\b{word}\b", re.IGNORECASE)
    return re.compile(rf"['\"`]{word}['\"`]", re.IGNORECASE)


def _params(detail: str) -> list[str]:
    """``error.param``, when the server fills it."""
    try:
        data = json.loads(detail)
    except ValueError:
        return []
    error = data.get("error", data) if isinstance(data, dict) else None
    param = error.get("param") if isinstance(error, dict) else None
    return [param] if isinstance(param, str) and param else []


def _locs(text: str) -> list[str]:
    return [".".join(re.findall(r"\w+", match)) for match in _LOC.findall(text)]


def _new_name(message: str, setting: str, body: dict[str, Any]) -> str:
    """The name the server asks for in place of *setting*, or empty.

    It has to share a word with the old one: "use 'low' instead" is about a
    value, and a sentence that recommends another model is about neither.
    """
    for match in _INSTEAD.finditer(message):
        name = match.group(1)
        same = _tokens(name) == _tokens(setting)
        if same or not set(_tokens(name)) & set(_tokens(setting)):
            continue
        if name.startswith(f"{setting}.") or _get(body, name)[0]:
            continue
        return name
    return ""


def _get(body: dict[str, Any], path: str) -> tuple[bool, Any]:
    node: Any = body
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return False, None
        node = node[key]
    return True, node


def _without(body: dict[str, Any], path: list[str]) -> dict[str, Any]:
    """A copy of *body* without *path*, nor a mapping that is empty without it."""
    key, *rest = path
    out = dict(body)
    inner = _without(out[key], rest) if rest else {}
    if inner:
        out[key] = inner
    else:
        del out[key]
    return out


def _with(body: dict[str, Any], path: list[str], value: Any) -> dict[str, Any]:
    """A copy of *body* with *value* at *path*."""
    key, *rest = path
    if not rest:
        return {**body, key: value}
    inner = body.get(key)
    return {**body, key: _with(inner if isinstance(inner, dict) else {}, rest, value)}
