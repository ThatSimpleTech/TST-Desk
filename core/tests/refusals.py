"""The text of a tool call that ends as an error (TD-5501)."""

from __future__ import annotations

from collections.abc import Awaitable

import pytest

from tstd.tools.results import HandlerRefusal


async def refused(call: Awaitable[object]) -> str:
    """What *call*'s error says; the test fails if it returned a result."""
    with pytest.raises(HandlerRefusal) as caught:
        await call
    return caught.value.message
