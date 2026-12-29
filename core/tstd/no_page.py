"""What a browser tool says first when the page that is open is none to judge the work by.

The server answered with an error, or a script broke and nothing is to be seen (TD-5591). The
agent reads why, and the look counts as no check of the work (``work_checks``).
"""

from __future__ import annotations

import json

#: The first key of an answer in JSON, or what its first line begins with.
_NAME = "no_page"


def say_no_page(why: str, output: str) -> str:
    """*output* of a browser tool with *why* before it."""
    said = f"{why} This look counts as no check."
    if output.startswith("{"):
        return f"{{{json.dumps(_NAME)}: {json.dumps(said)}, {output[1:]}"
    return f"{_NAME}: {said}\n\n{output}"


def says_no_page(output: str) -> bool:
    """Whether :func:`say_no_page` made *output*."""
    return output.startswith((f"{{{json.dumps(_NAME)}: ", f"{_NAME}: "))
