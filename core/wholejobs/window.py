"""A window (or a phone) on the engine, and the person in front of it.

What a job waits for is a message the window gets. ``wait`` hands out each message
once, looking at those that came since the person last wrote something (or since the
window connected), so the order in which two different kinds arrive does not matter.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import json
import termios
from array import array
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from .checks import JobFailed
from .replay import opened

if TYPE_CHECKING:
    from .job import Job
    from .model import StandIn

T = TypeVar("T")


class Message(dict[str, Any]):
    """A message as the window got it; a field it does not have fails the job by its name."""

    #: The first number it stands for, when a replay had several pieces of a text in one.
    first: int | None = None

    def __missing__(self, name: str) -> Any:
        raise JobFailed(f"a {self.get('type')} has no field {name!r}: {str(self)[:300]}")


#: What the app's own window asks for in its hello.
FEATURES = (
    *("machines", "history", "local_card", "replay_done"),
    *("code_feed_delta", "replay_events"),
)
#: Seconds a job waits for a message before it says that it did not come.
WAIT_S = 60.0
#: A question that changes nothing and is answered at once, to the window that asked and to no
#: other: what a job for the calendar would be. Another computer is refused it, by name.
ASIDE, ASIDE_ANSWER = "parse_job", "job_draft"


@dataclass
class Way:
    """How a window reaches the engine: as the app's own window does unless it says else."""

    host: str = "127.0.0.1"
    #: None is the engine's port of the moment; so with the token.
    port: int | None = None
    token: str | None = None
    features: Sequence[str] = FEATURES
    headers: Mapping[str, str] = field(default_factory=dict)
    #: Whether it offers to have the messages compressed, as browsers do.
    compressed: bool = True


class Window:
    """One connection, everything that came over it, and what a person does there."""

    def __init__(self, job: Job, number: int, way: Way) -> None:
        self.number = number
        #: How it reaches the engine; a job may change it before it comes back.
        self.way = way
        #: Every message from the engine, in the order in which it came.
        self.messages: list[Message] = []
        #: The chat this window shows.
        self.chat = ""
        self._job = job
        self._log = job.recording.window(number)
        self._mark = 0
        self._taken: set[int] = set()
        self._news = asyncio.Condition()
        self._closed = "never opened"
        self._line: ClientConnection
        self._reader: asyncio.Task[None]

    @property
    def open(self) -> bool:
        """Whether the line to the engine is there."""
        return not self._closed

    @property
    def over(self) -> str:
        """How its line ended, such as ``closed with 1000`` or ``refused with 403``."""
        return self._closed

    # -- the line -------------------------------------------------------

    async def connect(self) -> None:
        """Open the line; nothing is said yet. See ``over`` when it may be refused."""
        self._mark = len(self.messages)
        way = self.way
        address = f"ws://{way.host}:{way.port or self._job.engine.port}"
        try:
            self._line = await connect(
                address,
                additional_headers=way.headers,
                compression="deflate" if way.compressed else None,
                max_size=None,
                open_timeout=30,
            )
        except InvalidStatus as e:
            self._closed = f"refused with {e.response.status_code}"
            self._log.note("connection", self._closed)
            return
        self._closed = ""
        self._reader = asyncio.create_task(self._read(self._line))

    async def greet(self) -> None:
        """Say hello and ask what the app's window asks first."""
        token = self.way.token or self._job.engine.token
        await self.send("hello", token=token, version=1, features=list(self.way.features))
        await self.wait("hello_ack")
        await self.ask("get_setup_state", "setup_state")
        await self.ask("list_sessions", "session_list")

    async def come_back(self) -> None:
        """The same window connects again and asks for what it missed in its chat."""
        await self.connect()
        await self.greet()
        if self.chat:
            await self.show(self.chat, self.last_seq() + 1)

    async def _read(self, line: ClientConnection) -> None:
        with contextlib.suppress(ConnectionClosed):
            async for frame in line:
                text = frame if isinstance(frame, str) else frame.decode("utf-8", "replace")
                self._log.note("engine", text)
                messages = []
                for first, event in opened(json.loads(text)):
                    messages.append(message := Message(event))
                    message.first = first
                async with self._news:
                    self.messages.extend(messages)
                    self._news.notify_all()
        code, why = line.close_code, line.close_reason
        self._closed = f"closed with {code} {why}".strip()
        self._log.note("connection", self._closed)
        async with self._news:
            self._news.notify_all()

    async def send(self, kind: str, /, **fields: Any) -> None:
        """Send one message as the window does."""
        await self.send_text(json.dumps({"type": kind, **fields}))

    async def send_text(self, text: str | bytes, asks_for: str = "") -> None:
        """Send these characters, whatever they are; bytes go as a binary message."""
        self._log.note("window", text if isinstance(text, str) else repr(text), asks_for)
        await self._line.send(text)

    async def leave(self) -> None:
        """Close the window; the engine goes on without it."""
        if not self._closed:
            await self._line.close()
            await self._reader

    async def vanish(self) -> None:
        """Lose the connection without a goodbye, as when a laptop is shut."""
        self._line.transport.abort()
        await self._reader

    def hold(self) -> None:
        """Read nothing more, as a window whose computer has no time for it; see ``read_on``."""
        self._line.transport.pause_reading()

    async def unread(self, letters: int) -> None:
        """While it reads nothing: until so much has come for it and waits."""
        line = self._line.transport.get_extra_info("socket")

        async def look() -> None:
            waits = array("i", [0])
            while waits[0] < letters:
                await asyncio.sleep(0.01)
                fcntl.ioctl(line.fileno(), termios.FIONREAD, waits)

        await asyncio.wait_for(look(), WAIT_S)

    def read_on(self) -> None:
        """Read again, with everything that came meanwhile."""
        self._line.transport.resume_reading()

    async def closed(self, seconds: float = WAIT_S) -> tuple[int, str]:
        """Until the engine closes the line; its code and its reason."""
        await asyncio.wait_for(asyncio.shield(self._reader), seconds)
        return self._line.close_code or 0, self._line.close_reason or ""

    # -- waiting --------------------------------------------------------

    async def wait(
        self,
        *kinds: str,
        fits: Callable[[Message], bool] | None = None,
        seconds: float = WAIT_S,
        **fields: Any,
    ) -> Message:
        """The next message of one of these kinds with these fields.

        It fails when the engine tells an error first, or nothing comes in *seconds*.
        """

        def next_one() -> Message | None:
            for i in range(self._mark, len(self.messages)):
                message = self.messages[i]
                if (
                    i not in self._taken
                    and message.get("type") in kinds
                    and all(message.get(name) == value for name, value in fields.items())
                    and (fits is None or fits(message))
                ):
                    self._taken.add(i)
                    return message
            return None

        what = " ".join([" or ".join(kinds), *(f"{k}={v!r}" for k, v in fields.items())])
        return await self.until(next_one, what, seconds, errors="error" not in kinds)

    async def until(
        self,
        found: Callable[[], T | None],
        what: str,
        seconds: float = WAIT_S,
        *,
        errors: bool = True,
    ) -> T:
        """Until *found* gives something; fails when the engine tells an error first."""

        async def look() -> T:
            async with self._news:
                while True:
                    self._job.trouble()
                    if (it := found()) is not None:
                        return it
                    if errors:
                        self._no_error(what)
                    if self._closed:
                        raise JobFailed(
                            f"window {self.number} waited for {what}, but its line was "
                            f"{self._closed}"
                        )
                    # Not only for news: the stand-in model tells its trouble beside this line.
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._news.wait(), 0.25)

        try:
            return await asyncio.wait_for(look(), seconds)
        except TimeoutError as e:
            raise JobFailed(
                f"window {self.number}: no {what} within {seconds:.0f} s; it last got "
                f"{self._last_kinds()}"
            ) from e

    def _no_error(self, what: str) -> None:
        for i in range(self._mark, len(self.messages)):
            message = self.messages[i]
            if message.get("type") == "error" and i not in self._taken:
                raise JobFailed(
                    f"window {self.number} waited for {what} and was told the error "
                    f"{message.get('code')}: {message.get('message')}"
                )

    def _last_kinds(self) -> str:
        kinds = [str(m.get("type")) for m in self.messages if m.get("type") != "ping"]
        return ", ".join(kinds[-8:]) or "nothing"

    def all(self, kind: str) -> list[Message]:
        """Every message of this kind so far."""
        return [m for m in self.messages if m.get("type") == kind]

    # -- the person -----------------------------------------------------

    async def ask(
        self,
        kind: str,
        answer: str,
        fits: Callable[[Message], bool] | None = None,
        /,
        **fields: Any,
    ) -> Message:
        """Send a question of the window's and wait for the message that answers it.

        Most kinds of answer are also sent when nobody asked, and such a message may be on its
        way already. So the window asks something aside right after its question. The engine
        answers a window in turn: the answer has come before that to the question aside, and it is
        the last of its kind that has. *fits* tells it from what is sent about other chats.
        """
        self._mark = start = len(self.messages)
        await self.send_text(json.dumps({"type": kind, **fields}), asks_for=answer)
        with contextlib.suppress(ConnectionClosed):  # it may have ended with the answer
            await self.send(ASIDE, text="")
        aside: int | None = None

        def found() -> Message | None:
            nonlocal aside
            if aside is None:
                aside = next((i for i in self._from(start) if self._is_aside(i)), None)
                if aside is None:
                    return None
                self._taken.add(aside)
            fit = [
                i
                for i in self._from(start)
                if self.messages[i].get("type") == answer
                and (fits is None or fits(self.messages[i]))
            ]
            if not fit:
                return None
            # An answer that is one of the chat's own messages may come after it.
            chosen = max((i for i in fit if i < aside), default=fit[0])
            self._taken.add(chosen)
            return self.messages[chosen]

        try:
            return await self.until(found, f"{answer} for its {kind}", errors=answer != "error")
        except JobFailed:
            # What was asked aside is waited for, too. Without it the window would leave with that
            # answer on its way, and two recordings of one fault would differ by chance.
            with contextlib.suppress(JobFailed):
                await self.until(lambda: self._aside_after(start), "word", 5, errors=False)
            raise

    def _from(self, start: int) -> Iterator[int]:
        """The places from *start* on of the messages that no wait has got yet."""
        return (i for i in range(start, len(self.messages)) if i not in self._taken)

    def _aside_after(self, start: int) -> bool | None:
        return any(self._is_aside(i) for i in range(start, len(self.messages))) or None

    def _is_aside(self, i: int) -> bool:
        message = self.messages[i]
        refused = message.get("type") == "error" and message.get("in_reply_to") == ASIDE
        return refused or message.get("type") == ASIDE_ANSWER

    async def add_model(
        self, key: str | None = None, model: StandIn | None = None, label: str = "Stand-in"
    ) -> Message:
        """The first screens: the server's address, a key, its first model, one try."""
        url = (model or self._job.model).url
        server = {"base_url": url, **({"api_key": key} if key else {})}
        listed = await self.ask("list_endpoint_models", "endpoint_models", **server)
        if not listed["models"]:
            raise JobFailed(f"the engine lists no model: {listed.get('error')}")
        row = listed["models"][0]
        prices = ("context_window", "input_price", "output_price")
        cache = ("cache_read_price", "cache_write_price")
        chosen = {n: row[n] for n in (*prices, *cache) if row.get(n) is not None}
        await self.ask(
            "add_model",
            "setup_state",
            label=label,
            description="",
            slug=row["id"],
            **server,
            **chosen,
        )
        tested = await self.ask("test_model", "model_tested")
        if not tested["ok"]:
            raise JobFailed(f"the model's test failed: {tested}")
        return tested

    async def open_project(self, folder: Path | None = None) -> str:
        """Open a folder; its new chat is the one this window shows."""
        path = str(folder or self._job.work)
        self._mark = len(self.messages)
        await self.send("open_workspace", path=path)
        self.chat = str((await self.wait("session_state"))["session_id"])
        return self.chat

    async def new_chat(self) -> str:
        """Press New chat: one more in the same folder, which this window then shows."""
        known = {m.get("session_id") for m in self.messages}
        chat = await self.ask(
            "new_session",
            "session_state",
            lambda m: m["session_id"] not in known,
            session_id=self.chat,
        )
        await self.show(chat["session_id"])
        return self.chat

    async def show(self, chat: str, from_seq: int = 1) -> None:
        """Show this chat: everything in it from *from_seq* on, then what happens."""
        self.chat = chat
        self._mark = len(self.messages)
        await self.send("attach", session_id=chat, from_seq=from_seq)
        await self.wait("replay_done", session_id=chat)

    def of_chat(self, chat: str = "") -> list[Message]:
        """The numbered messages this window has of its chat, or of another."""
        return [m for m in self.messages if in_log(m, chat or self.chat)]

    def numbers(self, chat: str = "") -> list[int]:
        """The numbers of those messages, with every one that a joined message stands for."""
        found: list[int] = []
        for m in self.of_chat(chat):
            found.extend(range(m.first or m["seq"], m["seq"] + 1))
        return found

    def last_seq(self) -> int:
        """The number of the last message this window has of its chat."""
        return max((m["seq"] for m in self.of_chat()), default=0)

    async def write(self, text: str, files: Mapping[str, bytes] | None = None, **more: Any) -> str:
        """Type a message and send it; its id."""
        self._mark = len(self.messages)
        message_id = self._job.next_id()
        if files:
            more["attachments"] = [
                {"name": name, "content_b64": base64.b64encode(data).decode()}
                for name, data in files.items()
            ]
        await self.send(
            "user_message",
            session_id=self.chat,
            content=text,
            message_id=message_id,
            timezone="UTC",
            **more,
        )
        return message_id

    async def end(self, seconds: float = WAIT_S, *, approving: bool = False) -> Message:
        """Until the turn is over; how the window is told it ended.

        With *approving* the person presses Approve on every card that comes before.
        """
        kinds = ("turn_complete", "approval_request") if approving else ("turn_complete",)
        while True:
            message = await self.wait(*kinds, seconds=seconds, session_id=self.chat)
            if message["type"] == "turn_complete":
                return message
            await self.approve(message)

    async def say(
        self, text: str, files: Mapping[str, bytes] | None = None, *, approving: bool = False
    ) -> Message:
        """Type a message and read until its turn is over; see ``end``."""
        await self.write(text, files)
        return await self.end(approving=approving)

    async def sees(self, text: str, seconds: float = WAIT_S) -> str:
        """Until the answer on the screen has this text in it; the answer so far."""
        return await self.until(
            lambda: self.answer() if text in self.answer() else None,
            f"{text!r} in the answer",
            seconds,
        )

    async def approve(self, card: Message | None = None) -> Message:
        """Press Approve on the card that asks for leave, or on the next one; the card."""
        card = card or await self.wait("approval_request")
        await self.send("approve", session_id=self.chat, tool_call_id=card["tool_call_id"])
        return card

    async def deny(self, card: Message | None = None, reason: str | None = None) -> Message:
        """Press Deny on the card that asks for leave, or on the next one; the card."""
        card = card or await self.wait("approval_request")
        why = {"reason": reason} if reason else {}
        await self.send("deny", session_id=self.chat, tool_call_id=card["tool_call_id"], **why)
        return card

    async def choose(self, *picks: str | Sequence[str]) -> Message:
        """Wait for the model's questions and pick these answers, one for each; the card."""
        card = await self.wait("question_request")
        answers = [
            {"selected": [pick] if isinstance(pick, str) else list(pick), "text": ""}
            for pick in picks
        ]
        call = card["tool_call_id"]
        await self.send("answer_question", session_id=self.chat, tool_call_id=call, answers=answers)
        return card

    async def stop(self) -> None:
        """Press Stop."""
        await self.send("stop_turn", session_id=self.chat)

    # -- what stands on the screen --------------------------------------

    def answer(self) -> str:
        """The answer on the screen since the last thing the person wrote in this chat."""
        parts: list[tuple[Any, str]] = []
        for message in self.messages:
            if message.get("session_id") != self.chat:
                continue
            kind = message.get("type")
            if kind == "user_turn":
                parts = []
            elif kind == "assistant_delta":
                parts.append((message.get("response_id"), str(message["delta"])))
            elif kind == "assistant_retract":
                gone = message.get("response_id")
                parts = [p for p in parts if p[0] != gone]
        return "".join(p[1] for p in parts)

    def turns(self) -> list[tuple[list[str], str]]:
        """Each finished turn of the chat: what the person said in it, and what the model did.

        When a message waits, the next turn begins the moment this one is over, and ``answer`` is
        about that one then.
        """
        turns: list[tuple[list[str], str]] = []
        asked: list[str] = []
        told = ""
        for message in self.of_chat():
            if message["type"] == "user_turn":
                asked.append(message["content"])
            elif message["type"] == "assistant_delta":
                told += message["delta"]
            elif message["type"] == "turn_complete":
                turns.append((asked, told))
                asked, told = [], ""
        return turns


def in_log(message: Message, chat: str) -> bool:
    """Whether the message is one of the chat's own numbered ones.

    They have a time, but for the one that stands for a message the engine cannot read.
    """
    own = "ts" in message or message.get("type") == "event_unreadable"
    return own and message.get("session_id") == chat
