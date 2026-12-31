"""Leave out, or rename, a setting the model server refuses (TD-5516).

Hosted models drop settings that older ones took. OpenAI's current ones
refuse ``max_tokens`` and ask for ``max_completion_tokens``, others take no
``temperature`` beside their own, or no ``reasoning_effort``. The app sends
all three, so one refusal stopped the setup test, every chat message and
the calls the app makes for itself.

A 400 (or 422) that names a setting of the request is answered here: the
request goes out again without that setting, or under the name the server
asks for. What worked is kept per server and model, over a restart too
(refused_store.py), so the next request is right the first time. A refusal that
names no setting is not touched: sending it again would only be refused
again.

The wording is the only thing to go by, since servers do not share a code
for this. ``error.param`` and the ``loc`` of a validation error are used
when they are there.

A refusal can also name the API to use instead (TD-5517). OpenAI's current
models take function tools only on ``/v1/responses`` and say so. The
request then goes there, and that is kept in the same way.

Some chat templates (Mistral's) take user and assistant in turn and count
no tool step, so they refuse a user message right after a tool's result
(TD-5548). For a model that says so, a line of the assistant's goes between.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

from . import refused_store
from .logging import get_logger
from .refusal_words import FALLBACK_TAIL, complains_of_a_part, own_words
from .wires import ModelApi

if TYPE_CHECKING:
    from .provider import ProviderError

log = get_logger("tstd.request_adapt")

#: What the request says, not how it is to be answered. Never left out.
_CONTENT = frozenset({"model", "messages", "input", "instructions", "system", "tools", "stream"})

#: One-word settings that a sentence only uses for the setting itself. The
#: others (``stop``, ``seed``, ``user``) count only in quotes.
_PLAIN = frozenset({"temperature"})

#: A server that names what the setting asks for instead of the setting.
_NO_THINKING = re.compile(r"\bnot support (?:the )?(?:thinking|reasoning|effort)\b", re.IGNORECASE)
_APIS: frozenset[str] = frozenset(get_args(ModelApi))
_THINKING_SETTINGS = ("reasoning_effort", "reasoning.effort", "output_config.effort", "think")

# ``"loc": ["body", "top_k"]`` in JSON, or the Python tuple some servers quote.
_LOC = re.compile(r"""['"]loc['"]\s*:\s*[\[(]\s*['"]body['"]((?:\s*,\s*['"]\w+['"])+)""")
# ``messages.0.content: ...``: the path a validation message opens with.
_LEADING_PATH = re.compile(r"\s*([A-Za-z_]\w*)(?:[.\[]\S*)?: ")
_INSTEAD = re.compile(
    r"\b(?:use|did you mean|replaced (?:by|with)|(?:renamed|moved) to|in favou?r of)\s+"
    r"(?:the\s+)?(?:parameter\s+)?['\"`]?([A-Za-z]\w*(?:\.\w+)*)",
    re.IGNORECASE,
)

# "Please use /v1/responses instead", "only supported in v1/responses". Not
# the address of a help page that happens to be about it.
_RESPONSES = re.compile(
    r"(?<![\w./-])/?v\d/responses\b|(?:^|[\s'\"`(])/responses\b|\bResponses API\b",
    re.IGNORECASE,
)

# A chat template that counts user and assistant only, and Mistral's own API.
_IN_TURN = re.compile(
    r"\broles must alternate\b|\bunexpected role '?user'? after role '?tool\b", re.IGNORECASE
)
#: Stands between a tool's result and a message that joins the running turn (TD-5548).
STILL_AT_WORK = "[Still at work when the next message came.]"

# The value a check did not take, the way pydantic prints it; a longer text in quotes.
_INPUT_VALUE = re.compile(r"\binput_value=.*?(?=, input_type=|\]|$)", re.DOTALL)
_QUOTED = re.compile(
    r"""(?<!\w)'(?=(?:[^'\s]|'(?=\w))*\s)(?:[^']|'(?=\w))*'"""  # an apostrophe is no end
    r"""|"(?=[^"\s]*\s)[^"]*"|`(?=[^`\s]*\s)[^`]*`"""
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
    #: When it was learned (ISO 8601).
    learned: str = field(default="", compare=False)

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
    (``Daemon._build_client``). With a *path* it is kept there over a restart
    (TD-5579), each entry for 30 days: a server that learns to take a setting is
    asked again after that, at the price of one refused request per model.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        # By API too: they name their settings differently.
        self._known: dict[tuple[str, str, ModelApi], list[Refusal]] = {}
        self._apis: dict[tuple[str, str], ModelApi] = {}
        self._apis_learned: dict[tuple[str, str], str] = {}
        # The models that take user and assistant in turn only (TD-5548), and since when.
        self._in_turn: dict[tuple[str, str], str] = {}
        for entry in refused_store.load(path) if path is not None else ():
            self._take(entry)

    def open(
        self,
        server: str,
        model: str,
        body_for: Callable[[ModelApi], dict[str, Any]],
        api: ModelApi | None = None,
    ) -> Adapting:
        """One call's request, already without what is known to be refused.

        *body_for* writes the request for an API. *api* is the one the model
        entry names; None goes by what the server said so far.
        """
        return Adapting(self, server, model, body_for, api)

    def api(self, server: str, model: str) -> ModelApi:
        return self._apis.get((server, model), "chat")

    def without_known(
        self, server: str, model: str, api: ModelApi, body: dict[str, Any]
    ) -> dict[str, Any]:
        for refusal in self._known.get((server, model, api), ()):
            if refusal.applies_to(body):
                body = refusal.change(body)
        return _answered(body) if api == "chat" and (server, model) in self._in_turn else body

    def _take(self, entry: refused_store.Entry) -> None:
        """One entry of the file; one that does not read as one is passed over."""
        server, model, api = entry.get("server"), entry.get("model"), entry.get("api")
        if not (isinstance(server, str) and isinstance(model, str) and api in _APIS):
            return
        learned = entry["learned"]
        setting = entry.get("setting")
        if entry.get("in_turn") is True:
            self._in_turn[server, model] = learned
        elif setting is None:
            self._apis[server, model], self._apis_learned[server, model] = api, learned
        elif isinstance(setting, str) and isinstance(sent_as := entry.get("sent_as", ""), str):
            value_only = entry.get("value_only") is True
            refusal = Refusal(setting, sent_as, entry.get("value"), value_only, learned)
            self._known.setdefault((server, model, api), []).append(refusal)

    def _save(self) -> None:
        if self._path is None:
            return
        entries: list[refused_store.Entry] = [
            {"server": key[0], "model": key[1], "api": api, "learned": self._apis_learned[key]}
            for key, api in self._apis.items()
        ]
        entries += [
            {"server": key[0], "model": key[1], "api": "chat", "in_turn": True, "learned": learned}
            for key, learned in self._in_turn.items()
        ]
        entries += [
            {"server": server, "model": model, "api": api, **asdict(refusal)}
            for (server, model, api), refusals in self._known.items()
            for refusal in refusals
        ]
        refused_store.save(self._path, entries)

    def learn(self, server: str, model: str, api: ModelApi, refusals: Iterable[Refusal]) -> None:
        known = self._known.setdefault((server, model, api), [])
        learned = refused_store.now()
        before = len(known)
        for refusal in refusals:
            if refusal in known:
                continue
            known.append(replace(refusal, learned=learned))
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
        if len(known) > before:
            self._save()

    def learn_api(self, server: str, model: str, api: ModelApi) -> None:
        if self.api(server, model) == api:
            return
        self._apis[server, model] = api
        self._apis_learned[server, model] = refused_store.now()
        self._save()
        log.info(
            "model server asked for another API",
            extra={"extra_fields": {"base_url": server, "model": model, "api": api}},
        )

    def learn_in_turn(self, server: str, model: str) -> None:
        if (server, model) not in self._in_turn:
            self._in_turn[server, model] = refused_store.now()
            self._save()
            log.info(
                "model server takes user and assistant messages in turn only",
                extra={"extra_fields": {"base_url": server, "model": model}},
            )

    def left_out(self, server: str, model: str, api: ModelApi | None = None) -> list[str]:
        """The settings that are not sent to *model*, for a person to read."""
        server = server.rstrip("/")
        known = self._known.get((server, model, api or self.api(server, model)), ())
        return [refusal.label() for refusal in known if not refusal.sent_as]


class Adapting:
    """One call's request while the server's refusals are worked through."""

    def __init__(
        self,
        memory: RefusedSettings,
        server: str,
        model: str,
        body_for: Callable[[ModelApi], dict[str, Any]],
        api: ModelApi | None,
    ) -> None:
        self._memory = memory
        self._server = server
        self._model = model
        self._body_for = body_for
        # An entry that names its API is never sent to another one.
        self._may_move = api is None
        self._made: list[Refusal] = []
        self._answered = False
        self._first: ProviderError | None = None
        # The refusal that named the other API, while that one is tried.
        self._pointer: ProviderError | None = None
        self._ask(api or memory.api(server, model))

    def _ask(self, api: ModelApi) -> None:
        self.api: ModelApi = api
        self.body = self._memory.without_known(self._server, self._model, api, self._body_for(api))
        self._made = []
        self._answered = False

    def adapt(self, error: ProviderError) -> bool:
        """Change the request so *error* does not happen again; False when it cannot be.

        Every change takes a setting out or gives it its one new name, and
        the API changes once at most, so this ends however long a server
        goes on refusing.
        """
        if self._may_move and self.api == "chat" and _points_to_responses(error):
            self._may_move = False
            self._pointer = error
            self._ask("responses")
            return True
        if self._pointer is not None and error.status_code in (404, 405):
            # A gateway handed on the model's advice and has no such path.
            # What is left is what the refusal says about the request itself.
            error, self._pointer = self._pointer, None
            self._ask("chat")
            self._first = error
        return self._answer_tools(error) or self._leave_out(error)

    def _answer_tools(self, error: ProviderError) -> bool:
        if self.api != "chat" or error.status_code not in (400, 422, 500):
            return False
        said = error.heard or error.message
        if not _IN_TURN.search(own_words(said.split(FALLBACK_TAIL, 1)[0])):
            return False
        body = _answered(self.body)
        if body == self.body:
            return False
        self._first = self._first or error
        self._answered = True
        self.body = body
        return True

    def _leave_out(self, error: ProviderError) -> bool:
        if error.status_code not in (400, 422) or error.retryable:
            return False
        if error.code not in ("bad_request", "request_refused"):
            return False  # a full window or a chat template: neither is a setting
        setting = _named(error, _settings(self.body))
        if setting is None:
            return False
        self._first = self._first or error
        refusal = self._refusal(error.heard or error.message, setting)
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
        if self._pointer is not None:
            self._memory.learn_api(self._server, self._model, self.api)
            self._pointer = None
        if self._answered:
            self._memory.learn_in_turn(self._server, self._model)
        if self._made:
            self._memory.learn(self._server, self._model, self.api, self._made)
            self._made = []

    def final(self, error: ProviderError) -> ProviderError:
        """The error to hand on when the request stays refused.

        A server that now misses what was left out ("max_tokens: Field
        required") is answering our change, and one without the API it was
        said to have is answering our move. The first refusal is about what
        was asked for, so that is the one a person can act on.
        """
        if self._first is None:
            return error
        if error.status_code in (404, 405):
            return self._first
        removed = [made.setting for made in self._made if not made.sent_as]
        if error.status_code in (400, 422) and _named(error, removed) is not None:
            return self._first
        return error


def _points_to_responses(error: ProviderError) -> bool:
    if error.status_code not in (400, 404, 422) or error.retryable:
        return False
    # A body without a message is the message, cut short: read the body then.
    said = error.heard or error.message
    texts = {error.detail, "" if error.detail.startswith(said) else said}
    return any(_RESPONSES.search(_unquoted(own_words(text))) for text in texts)


def _unquoted(said: str) -> str:
    """*said* without what it quotes of the chat (TD-5581).

    A gateway may put the server's whole sentence in quotes. Only a sentence
    that finds fault with a value or a content quotes the chat's.
    """
    said = _INPUT_VALUE.sub("", said)
    rest = _QUOTED.sub("", said)
    return rest if complains_of_a_part(rest) else said


def _answered(body: dict[str, Any]) -> dict[str, Any]:
    """*body* with a line of the assistant's before a user message that follows a tool's result."""
    messages: list[dict[str, Any]] = []
    for message in body["messages"]:
        if message["role"] == "user" and messages and messages[-1]["role"] == "tool":
            messages.append({"role": "assistant", "content": STILL_AT_WORK})
        messages.append(message)
    return {**body, "messages": messages}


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
    said = error.heard or error.message
    pointed_at = [*_params(error.detail), *_locs(f"{said}\n{error.detail}")]
    if pointed_at:
        for name in pointed_at:
            for setting in settings:
                if _tokens(setting) == _tokens(name):
                    return setting
        return None  # it names a message or a tool, not a setting
    leading = _LEADING_PATH.match(said)
    if leading is not None and leading.group(1) in _CONTENT:
        return None
    if leading is not None and leading.group(1) in settings:
        # "reasoning: Extra inputs are not permitted": one word, no quotes.
        path = leading.group().strip().removesuffix(":")
        return path if path in settings else leading.group(1)
    mentions = [
        (found.start(), -len(setting), setting)
        for setting in settings
        if (found := _mention(setting).search(said)) is not None
    ]
    if mentions:
        return min(mentions)[2]
    if _NO_THINKING.search(said):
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
