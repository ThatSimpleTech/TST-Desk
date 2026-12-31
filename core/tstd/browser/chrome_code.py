"""The agent's own code in a page, and what it gives back (TD-5591)."""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .chrome_errors import exception_text
from .chrome_scripts import PLAIN_FN

if TYPE_CHECKING:
    from .chrome_page import ChromePage

#: Names the values one line of code leaves in the page, so that they can be let go.
_GROUP = "tst-check"


class ScriptFailed(Exception):
    """A line of code in the page ended with a mistake; its text is the mistake's."""


class _NotReadable(ScriptFailed):
    """The code could not even be read, so nothing of it has run."""


@dataclass(frozen=True)
class Value:
    """What a line of code gave back."""

    #: What JSON can carry; None for everything else.
    json: Any
    #: The value as text, also for an element or a function.
    text: str
    #: Whether JavaScript takes it for true.
    true: bool


async def run_code(page: ChromePage, code: str) -> Value:
    """Run the agent's own code, as the browser's console would.

    ``await`` works at the top, a promise is waited for, a function is
    called, and ``return`` may stand there as in a function's body.

    Raises:
        ScriptFailed: The code has a mistake or threw one.
    """
    try:
        result = await _evaluate(page, code)
        if result.get("type") == "function":
            result = await _of(page, result, "function () { return this(); }")
        if result.get("subtype") == "promise":
            awaited = {"promiseObjectId": result["objectId"]}
            result = result_of(await page.ask("Runtime.awaitPromise", awaited))
        return await _value(page, result)
    finally:
        page.post("Runtime.releaseObjectGroup", {"objectGroup": _GROUP})


async def _evaluate(page: ChromePage, code: str) -> dict[str, Any]:
    bare = code.strip()
    if bare.startswith("{") and bare.endswith("}"):
        # An object, as in the browser's console; a block when it can't be read as one.
        with contextlib.suppress(_NotReadable):
            return await _try(page, f"({bare})")
    try:
        return await _try(page, code)
    except _NotReadable as exc:
        if "Illegal return" not in str(exc):
            raise
    return await _try(page, f"(async () => {{ {code}\n}})()")


async def _try(page: ChromePage, code: str) -> dict[str, Any]:
    asked = {"expression": code, "objectGroup": _GROUP, "awaitPromise": True}
    answer = await page.ask("Runtime.evaluate", {**asked, "replMode": True, "userGesture": True})
    return result_of(answer)


async def _of(page: ChromePage, thing: dict[str, Any], function: str) -> dict[str, Any]:
    asked = {
        "objectId": thing["objectId"],
        "functionDeclaration": function,
        "objectGroup": _GROUP,
        "userGesture": True,
    }
    return result_of(await page.ask("Runtime.callFunctionOn", asked))


async def _value(page: ChromePage, result: dict[str, Any]) -> Value:
    kind, special = result.get("type"), result.get("unserializableValue")
    if kind == "undefined":
        return Value(None, "undefined", False)
    if special is not None:  # NaN, Infinity, -0, 10n
        return Value(None, str(special), special not in ("NaN", "-0", "0n"))
    if "value" in result:
        value = result["value"]
        text = value if isinstance(value, str) else json.dumps(value)
        return Value(value, text, bool(value))
    described = str(result.get("description") or kind)
    try:
        plain = (await _of(page, result, PLAIN_FN)).get("value")
    except ScriptFailed:
        plain = None  # it holds itself, or something the page may not read
    if not isinstance(plain, str):
        return Value(None, described, True)
    return Value(json.loads(plain), plain, True)


def result_of(answer: dict[str, Any]) -> dict[str, Any]:
    """The value in an answer of the browser's, or the mistake as ``ScriptFailed``."""
    if details := answer.get("exceptionDetails"):
        text = exception_text(details).removesuffix(" (in a promise)")
        # The same kind of mistake made by code that runs (JSON.parse) has a place in it.
        unread = text.startswith("SyntaxError") and "stackTrace" not in details
        raise (_NotReadable if unread else ScriptFailed)(text)
    result = answer.get("result")
    return result if isinstance(result, dict) else {}
