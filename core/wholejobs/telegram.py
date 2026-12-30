"""A stand-in for Telegram: its Bot API, and the person who holds the chat.

It answers as Telegram's own documentation says and refuses what Telegram refuses: a text
that is too long, a button that carries too much, an edit that changes nothing, a second
program that asks for news with the same bot. Nothing ever leaves this computer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

BOT = "123456789"
#: Made up, in the shape of a real one.
TOKEN = f"{BOT}:AAStandInForTelegramNotARealToken00"
CHAT = 4711


@dataclass
class Shown:
    """One message, as the person sees it now."""

    chat: int
    text: str
    buttons: list[tuple[str, str]]
    reply_to: int | None = None
    #: What it said before each edit.
    before: list[str] = field(default_factory=list)

    @property
    def labels(self) -> list[str]:
        return [label for label, _ in self.buttons]


class _Refused(Exception):
    def __init__(self, code: int, why: str, **more: Any) -> None:
        self.answer = {"ok": False, "error_code": code, "description": why, **more}


class Telegram:
    """Telegram's servers with one bot. ``press`` is the person's thumb."""

    def __init__(self, port: int = 0, chat: int | str = CHAT) -> None:
        self.chat = chat
        self.messages: dict[int, Shown] = {}
        #: Every call, in order: its method and what it gave.
        self.calls: list[tuple[str, dict[str, Any]]] = []
        #: The short lines over the chat that answered a press, by the press.
        self.toasts: list[tuple[str, str]] = []
        #: Of two that ask for news, Telegram ends the older question. Its documentation
        #: can also be read so that the second is refused.
        self.conflict: Literal["ends the old one", "refuses the new one"] = "ends the old one"
        self.webhook = ""
        self.kinds: list[str] | None = None
        #: Methods that are carried out, but whose answer never arrives: once each.
        self.loses: set[str] = set()
        #: Methods that are answered with this code, once each.
        self.refuses: dict[str, tuple[int, dict[str, Any]]] = {}
        #: Questions for news that stand open now, and how many there ever were.
        self.standing = 0
        self.asked = 0
        self._port = port
        self._updates: list[dict[str, Any]] = []
        self._queries: set[str] = set()
        self._number = 1000
        self._came = asyncio.Event()
        self._ends: asyncio.Event | None = None
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.Task[Any]] = set()

    @property
    def url(self) -> str:
        """What the person puts into the key store."""
        return f"http://127.0.0.1:{self._port}/bot{TOKEN}/sendMessage?chat_id={self.chat}"

    @property
    def waiting(self) -> int:
        """Presses nobody has fetched, or not said so."""
        return len(self._updates)

    async def start(self) -> None:
        """Listen, at first or again after ``stop``."""
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self._port)
        self._port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """The connection is gone, in the middle of a question too."""
        if self._server is not None:
            self._server.close()
        self._server = None
        for task in list(self._open):
            task.cancel()
        await asyncio.gather(*self._open, return_exceptions=True)

    # -- the person -------------------------------------------------------

    def last(self) -> Shown:
        return self.messages[max(self.messages)]

    def press(
        self,
        label: str,
        message: int | None = None,
        *,
        chat: int | None = None,
        user: int | None = None,
        data: str | None = None,
    ) -> str:
        """Press a button. *data* is for a press that no button of the message gives."""
        number = max(self.messages) if message is None else message
        shown = self.messages[number]
        data = dict(shown.buttons)[label] if data is None else data
        self._number += 1
        query = f"q{self._number}"
        self._queries.add(query)
        place = shown.chat if chat is None else chat
        said: dict[str, Any] = {
            "message_id": number,
            "date": 1,
            "chat": {"id": place, "type": "private" if place > 0 else "group"},
            "text": shown.text,
        }
        if shown.buttons:
            said["reply_markup"] = {"inline_keyboard": [[{"text": x} for x in shown.labels]]}
        who = {"id": place if user is None else user, "is_bot": False, "first_name": "Person"}
        self._add(callback_query={"id": query, "from": who, "message": said, "data": data})
        return query

    def write(self, text: str) -> None:
        """The person writes to the bot."""
        self._number += 1
        self._add(message={"message_id": 1, "chat": {"id": self.chat}, "text": text})

    def _add(self, **update: Any) -> None:
        if self.kinds and not set(update) & set(self.kinds):
            return
        self._updates.append({"update_id": self._number, **update})
        self._came.set()

    # -- the calls --------------------------------------------------------

    async def _do(self, method: str, given: dict[str, Any]) -> Any:
        self.calls.append((method, given))
        if (refused := self.refuses.pop(method, None)) is not None:
            raise _Refused(refused[0], "as the test wants it", parameters=refused[1])
        if method == "sendMessage":
            number = max(self.messages, default=0) + 1
            reply = given.get("reply_parameters", {}).get("message_id")
            self.messages[number] = Shown(self._chat(given), *_words(given), reply)
            return {"message_id": number, "date": 1, "chat": {"id": self._chat(given)}}
        if method == "editMessageText":
            shown = self.messages.get(given["message_id"])
            if shown is None or shown.chat != self._chat(given):
                raise _Refused(400, "Bad Request: message to edit not found")
            text, buttons = _words(given)
            if (text, buttons) == (shown.text, shown.buttons):
                raise _Refused(400, "Bad Request: message is not modified")
            shown.before.append(shown.text)
            shown.text, shown.buttons = text, buttons
            return True
        if method == "answerCallbackQuery":
            if given["callback_query_id"] not in self._queries:
                raise _Refused(400, "Bad Request: query is too old")
            self._queries.remove(given["callback_query_id"])
            if len(given.get("text", "")) > 200:
                raise _Refused(400, "Bad Request: MESSAGE_TOO_LONG")
            self.toasts.append((given["callback_query_id"], given.get("text", "")))
            return True
        if method == "getWebhookInfo":
            kinds = {"allowed_updates": self.kinds} if self.kinds else {}
            return {"url": self.webhook, "pending_update_count": len(self._updates), **kinds}
        if method == "getUpdates":
            return await self._news(given)
        raise _Refused(404, "Not Found")

    async def _news(self, given: dict[str, Any]) -> list[dict[str, Any]]:
        self.asked += 1
        if self.webhook:
            raise _Refused(409, "Conflict: can't use getUpdates method while webhook is active")
        other = "Conflict: terminated by other getUpdates request"
        if self._ends is not None:
            if self.conflict == "refuses the new one":
                raise _Refused(409, other)
            self._ends.set()
        if "allowed_updates" in given:
            self.kinds = given["allowed_updates"]
        since = given.get("offset", 0)
        self._updates = [each for each in self._updates if each["update_id"] >= since]
        mine = self._ends = asyncio.Event()
        held = given.get("timeout", 0)
        self.standing += bool(held)
        try:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(held or 0.001):
                    while not self._updates and not mine.is_set():
                        await self._something(mine)
        finally:
            self.standing -= bool(held)
            if self._ends is mine:
                self._ends = None
        if mine.is_set():
            raise _Refused(409, other)
        return list(self._updates)

    async def _something(self, ends: asyncio.Event) -> None:
        """Until there is news, or a newer question."""
        self._came.clear()
        waits = {asyncio.create_task(event.wait()) for event in (self._came, ends)}
        try:
            await asyncio.wait(waits, return_when="FIRST_COMPLETED")
        finally:
            for wait in waits:
                wait.cancel()

    def _chat(self, given: dict[str, Any]) -> int:
        chat = str(given.get("chat_id", ""))
        if chat != str(self.chat):
            raise _Refused(400, "Bad Request: chat not found")
        return int(chat) if chat.lstrip("-").isdecimal() else -1

    # -- the line ---------------------------------------------------------

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._open.add(task)
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
            _, _, method = head[0].split(" ")[1].rpartition("/")
            fields = dict(line.lower().split(": ", 1) for line in head[1:] if line)
            body = await reader.readexactly(int(fields.get("content-length", 0)))
            if f"/bot{TOKEN}/" not in head[0]:
                answer = _Refused(401, "Unauthorized").answer
            else:
                answer = await self._answer(method, json.loads(body or b"{}"), reader)
            if method in self.loses:
                self.loses.remove(method)
                return
            said = json.dumps(answer).encode()
            code = answer.get("error_code", 200)
            writer.write(b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\n" % code)
            writer.write(b"Connection: close\r\nContent-Length: %d\r\n\r\n%b" % (len(said), said))
            await writer.drain()
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self._open.discard(task)
            writer.close()

    async def _answer(
        self, method: str, given: dict[str, Any], reader: asyncio.StreamReader
    ) -> dict[str, Any]:
        """Carry it out, unless the one who asks hangs up first."""
        doing = asyncio.ensure_future(self._do(method, given))
        gone = asyncio.ensure_future(reader.read(1))
        try:
            await asyncio.wait({doing, gone}, return_when="FIRST_COMPLETED")
            if not doing.done():
                raise ConnectionResetError
            return {"ok": True, "result": doing.result()}
        except _Refused as refused:
            return refused.answer
        finally:
            doing.cancel()
            gone.cancel()


def _words(given: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    """The text and the buttons of a message, if Telegram takes them."""
    text = given["text"].strip()
    if not text:
        raise _Refused(400, "Bad Request: message text is empty")
    if len(text.encode("utf-16-le")) // 2 > 4096:
        raise _Refused(400, "Bad Request: message is too long")
    rows = given.get("reply_markup", {}).get("inline_keyboard", [])
    buttons = [(each["text"], each["callback_data"]) for row in rows for each in row]
    if any(not 1 <= len(data.encode()) <= 64 for _, data in buttons):
        raise _Refused(400, "Bad Request: BUTTON_DATA_INVALID")
    return text, buttons
