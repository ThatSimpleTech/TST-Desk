"""Closes every closed-off space that a test's chats opened (TD-5592).

In the app the end of a chat does it. Import :func:`spaces_end` into a test file that runs
commands in one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tstd.closed_space import ClosedSpace


@pytest.fixture(autouse=True)
async def spaces_end(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    made: list[ClosedSpace] = []
    begin = ClosedSpace.__init__

    def noted(self: ClosedSpace, *args: object) -> None:
        begin(self, *args)  # type: ignore[arg-type]
        made.append(self)

    monkeypatch.setattr(ClosedSpace, "__init__", noted)
    yield
    for space in made:
        await space.close()
