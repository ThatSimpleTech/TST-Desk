"""Approve, Deny and Open under an alert in Telegram (TD-5599).

For people whose phone has no TST Desk app, such as an iPhone. ``phone_alerts.py`` says
which question is open and when it is over; this module puts it into the saved chat with
its buttons, listens for a press while a message there has buttons, and takes them away
once the question is over, however that came about.

What the phone's own alerts may not do, these may not either: ``alerts.alert_for`` says
which buttons may stand. A button carries the alert's id, so an answer belongs to the one
call whose words stood above it.

- A press counts when it was just made. Telegram keeps presses for a day, and one from
  before a restart, an outage or the computer's sleep would else decide something nobody
  thinks of any more. Such a press does nothing, and the message says so.
- Only a chat with one person gets buttons. A group's press doesn't say whose it is.
- What stands in the chat is kept in ``telegram-alerts.json``: a question that goes on after
  a restart keeps its message, and one that doesn't loses its buttons.
- Two computers may write with one bot. Telegram hands a press to whichever asks, so one
  that belongs to another TST Desk is left for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import tempfile
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .alert_text import message_for
from .alerts import AlertText
from .call_words import call_words
from .clip_text import keep_start
from .data_version import read_only
from .logging import REDACTED, get_logger
from .managed_guard import remote_off
from .named_secrets import names_secret, without_named_secrets
from .notify import telegram
from .notify.telegram import Bot, BotError
from .phone_alerts import NOBODY_WAITS
from .protocol import ApprovalRequest, DaemonEvent, PlanReview, QuestionRequest
from .reveal import reveal
from .tools.typed_text import mask_typed_text

if TYPE_CHECKING:
    from .config import ModelConfig

log = get_logger("tstd.telegram_alerts")

STATE_FILE = "telegram-alerts.json"
#: The events that wait for an answer.
ASKS = (ApprovalRequest, QuestionRequest, PlanReview)

#: How long Telegram holds a question for news before it answers that there is none.
POLL_SECONDS: float = 30
#: A press counts when it can't have waited longer than this for somebody to listen.
FRESH_SECONDS = 10.0
#: Tries after a lost connection: 1, 2, 4 ... seconds apart, and never more than this.
_MOST_SECONDS = 30.0
#: Another program asked Telegram with this bot: the next try.
_TURN_SECONDS = 3.0
#: A press for another TST Desk: this long nobody here asks, so that it gets its turn.
_ROOM_SECONDS = 5.0
#: ... and after this long it isn't listening.
_LEFT_SECONDS = 15.0
#: Telegram keeps what nobody fetched for a day.
_KEPT_SECONDS = 86_400.0
#: An answer that a chat takes up later than this is told as on its way.
_TOAST_SECONDS = 2.0

#: What is on its way when TST Desk ends has this long.
_QUIT_SECONDS = 1.0

#: As long as the phone's banners (``alerts.py``). Approve needs far less.
_TEXT_CHARS = 200
#: Telegram takes 4,096 UTF-16 units. 2,000 characters always fit.
_WHOLE_CHARS = (3_900, 1_950)
_WHOLE_UNITS = 4_000

_LABELS = {"a": "Approve", "d": "Deny", "o": "Open"}
_NOT_HERE = "Another program uses this bot, so no button works here. Answer in TST Desk."
_NOBODY_THERE = "The TST Desk that asked this isn't listening. Answer it on that computer."
_POLICY_OFF = "This computer's policy allows no answer from here."

#: The wall's clock and the computer's own: the first can be set, the second stands still in sleep.
Moment = tuple[float, float]
#: Give an answer to the chat: its id, the call, yes or no. What went wrong, or None.
Answer = Callable[[str, str, bool], Awaitable[str | None]]


def now() -> Moment:
    return time.time(), time.monotonic()


def _apart(since: Moment, until: Moment) -> float:
    return max(until[0] - since[0], until[1] - since[1])


@dataclass
class _Asked:
    """One question in the chat, until its message has lost its buttons."""

    id: str
    #: Which bot and chat its messages are in (``Bot.key``).
    bot: str = ""
    text: str = ""
    #: More than one only when Telegram took a message and its answer was lost.
    messages: list[int] = field(default_factory=list)
    #: How it ended. Set: its messages are still to be told.
    over: str | None = None
    # From here on nothing is kept over a restart: the question is asked anew then.
    session_id: str = ""
    tool_call_id: str = ""
    buttons: str = ""
    whole: str = ""
    #: What is said where no button can be: the channel's plain text.
    plain: str = ""
    sent: Moment = (0.0, 0.0)
    answering: bool = False
    opened: bool = False
    #: One call after the other: an end follows the message it belongs to.
    line: asyncio.Lock = field(default_factory=asyncio.Lock)


class TelegramAlerts:
    """The questions in the saved Telegram chat, and the presses under them."""

    def __init__(
        self,
        config: Callable[[], ModelConfig],
        data_dir: Path,
        answer: Answer,
        name: Callable[[str], str | None],
        looked: asyncio.Event,
        clock: Callable[[], Moment] = now,
    ) -> None:
        self._config = config
        self._path = data_dir / STATE_FILE
        self._answer = answer
        #: What a chat is called.
        self._name = name
        #: Set once the engine has found the chats that go on after its start.
        self._looked = looked
        self._clock = clock
        #: The bot's address as it was in the key store at the last question. It holds the token.
        self._url: str | None = None
        #: This TST Desk's own mark on its buttons.
        self._tag = secrets.token_hex(4)
        self._asked: dict[str, _Asked] = {}
        #: What the messages say whose buttons went while this listens.
        self._ended: dict[str, str] = {}
        self._work: set[asyncio.Task[None]] = set()
        self._start: asyncio.Task[None] | None = None
        self._listener: asyncio.Task[None] | None = None
        #: No message has buttons.
        self._quiet = asyncio.Event()
        self._quiet.set()
        #: Up to when Telegram has given all presses there were.
        self._heard: Moment = (0.0, 0.0)
        self._offset: int | None = None
        #: Updates that are done with, though one before them is left for another TST Desk.
        self._done: set[int] = set()
        self._left: dict[int, Moment] = {}
        #: Of each bot: the kinds of updates it is set to; None while a webhook gets them.
        self._kinds: dict[str, list[str] | None] = {}

    # ── the questions ────────────────────────────────────────────────

    def start(self) -> None:
        """Take up what stood in the chat when TST Desk ended."""
        self._load()
        if self._asked:
            self._start = self._do(self._take_up())

    async def _take_up(self) -> None:
        before = list(self._asked.values())
        await self._looked.wait()
        bot = await self._bot(anew=True)
        allowed = self._allowed()
        for asked in before:
            if not asked.session_id:
                self.over(asked.id, NOBODY_WAITS)
            elif bot is not None and asked.bot != bot.key:
                asked.messages.clear()  # another chat since: it is told there
                self._do(self._send(asked))
            elif not allowed:
                self.over(asked.id, _POLICY_OFF)
        self._listen()

    def asks(self, alert_id: str, session_id: str, said: AlertText, event: DaemonEvent) -> None:
        """A question is open. The same one may be told again: its message stays."""
        if not self._enabled() or said.tool_call_id is None:
            return
        asked = self._asked.get(alert_id)
        if asked is not None and asked.over is not None:
            asked = None  # asked again while its end was on the way: a new message
        new = asked is None
        if asked is None:
            self._ended.pop(alert_id, None)
            asked = self._asked[alert_id] = _Asked(alert_id)
        text = keep_start(without_named_secrets(said.text), _TEXT_CHARS)
        # As on the phone: Approve stands below all that the call does, or not at all.
        approve = said.can_approve and text == said.text
        asked.buttons = "a" * approve + "d" * said.can_deny + "o"
        asked.session_id, asked.tool_call_id = session_id, said.tool_call_id
        asked.whole = _whole(event)
        asked.plain = without_named_secrets(message_for(event) or said.title)
        if new:
            name = keep_start(without_named_secrets(self._name(session_id) or ""), _TEXT_CHARS)
            asked.text = "\n".join(filter(None, (said.title, text, name and f"\nChat: {name}")))
            self._do(self._send(asked))

    def over(self, alert_id: str, text: str) -> None:
        """The question is over, and how: its buttons go."""
        asked = self._asked.get(alert_id)
        if asked is None or asked.over is not None:
            return
        asked.over = text
        if asked.messages:
            self._save()
        self._do(self._tell_end(asked))

    async def _send(self, asked: _Asked) -> None:
        async with asked.line:
            if asked.over is not None:
                return
            bot = await self._bot(anew=True)
            if asked.over is not None:
                return
            if bot is None or not bot.private or not self._allowed() or not await self._hears(bot):
                if asked.over is None:
                    await telegram.send(self._config(), asked.plain, bot_url=self._url)
                return
            asked.bot = bot.key
            message = await self._through(
                bot,
                "sendMessage",
                lambda: asked.over is None,
                chat_id=bot.chat_id,
                text=asked.text,
                reply_markup=self._keyboard(asked),
                link_preview_options={"is_disabled": True},
            )
            number = message.get("message_id") if isinstance(message, dict) else None
            if isinstance(number, int):
                asked.messages = list(dict.fromkeys([*asked.messages, number]))
                asked.sent = self._clock()
                self._save()
                self._listen()
            elif asked.over is None:
                log.warning("telegram notify failed")

    async def _tell_end(self, asked: _Asked) -> None:
        async with asked.line:
            bot = await self._bot() if asked.messages else None
            if bot is not None and bot.key == asked.bot:
                text = self._ended.get(asked.id) or f"{asked.text}\n\n{asked.over}"
                self._ended[asked.id] = text
                for message in asked.messages:
                    await self._edit(bot, message, text, None, self._enabled)
        if self._asked.get(asked.id) is asked:
            del self._asked[asked.id]
        if asked.messages:
            self._save()
            self._count()

    async def _bot(self, *, anew: bool = False) -> Bot | None:
        """The bot and its chat, as long as Telegram is on. *anew*: look into the key store."""
        if anew or self._url is None:
            self._url = await telegram.saved_url()
        return telegram.bot_at(self._config(), self._url) if self._url else None

    def _keyboard(self, asked: _Asked) -> dict[str, Any]:
        row = [
            {"text": _LABELS[verb], "callback_data": f"{verb}:{self._tag}:{asked.id}"}
            for verb in asked.buttons
        ]
        return {"inline_keyboard": [row]}

    async def _edit(
        self,
        bot: Bot,
        message: int,
        text: str,
        asked: _Asked | None,
        wanted: Callable[[], bool],
    ) -> None:
        """Say *text* in that message, with the buttons of *asked* or with none."""
        await self._through(
            bot,
            "editMessageText",
            wanted,
            chat_id=bot.chat_id,
            message_id=message,
            text=text,
            reply_markup=self._keyboard(asked) if asked else {"inline_keyboard": []},
            link_preview_options={"is_disabled": True},
        )

    async def _through(
        self, bot: Bot, method: str, wanted: Callable[[], bool], **params: Any
    ) -> Any:
        """Call until Telegram took it or refused it, or nobody wants it any more."""
        tries = 0
        while wanted() and self._enabled():
            try:
                return await telegram.call(bot, method, **params)
            except BotError as e:
                if e.final:
                    return None
                await asyncio.sleep(max(e.wait, _backoff(tries)))
                tries += 1
        return None

    # ── the presses ──────────────────────────────────────────────────

    def _enabled(self) -> bool:
        """Whether Telegram alerts are switched on."""
        return self._config().notify.telegram.enabled

    def _allowed(self) -> bool:
        """The computer's policy lets somebody answer from elsewhere."""
        return not remote_off(self._config())

    async def _hears(self, bot: Bot, *, anew: bool = False) -> bool:
        """Whether this bot's presses can be fetched. With a webhook they go to that alone."""
        if anew or self._kinds.get(bot.key) is None:
            try:
                info = await telegram.call(bot, "getWebhookInfo")
            except BotError:
                return True  # it is asked again by the first conflict
            info = info if isinstance(info, dict) else {}
            kinds = info.get("allowed_updates")
            self._kinds[bot.key] = (
                None if info.get("url") else list(kinds) if isinstance(kinds, list) else []
            )
            if info.get("url"):
                log.warning("telegram alerts have no buttons: the bot has a webhook")
        return self._kinds[bot.key] is not None

    def _count(self) -> None:
        if any(asked.messages for asked in self._asked.values()):
            self._quiet.clear()
        else:
            self._quiet.set()

    def _listen(self) -> None:
        """Fetch presses for as long as a message has buttons."""
        self._count()
        if (
            self._allowed()
            and not self._quiet.is_set()
            and (self._listener is None or self._listener.done())
        ):
            self._listener = self._do(self._listening())

    async def _listening(self) -> None:
        tries = conflicts = 0
        refused = False
        while True:
            last = self._quiet.is_set()
            if not self._allowed():
                for asked in [each for each in self._asked.values() if each.messages]:
                    self.over(asked.id, _POLICY_OFF)
                break
            bot = await self._bot(anew=refused)
            if bot is None:
                break  # Telegram was switched off, or its address is gone
            try:
                moved = await self._fetch(bot, last)
                tries = conflicts = 0
                refused = False
            except BotError as e:
                refused = e.code in (401, 404)
                if last and self._quiet.is_set():
                    break
                if e.code == 409:
                    conflicts += 1
                    if conflicts == 1 and not await self._hears(bot, anew=True):
                        for asked in [each for each in self._asked.values() if each.messages]:
                            self.over(asked.id, _NOT_HERE)
                        break
                    await self._rest(_TURN_SECONDS)
                    continue
                if tries == 0:
                    log.warning("telegram buttons: %s, trying again", e)
                await self._rest(max(e.wait, _backoff(tries)))
                tries += 1
                continue
            if last and not moved and self._quiet.is_set():
                break
            if self._left:
                await self._rest(_ROOM_SECONDS)
        self._ended.clear()
        self._left.clear()
        # Telegram's numbers begin anew after a quiet week; what was done with stays known.
        self._offset = None

    async def _rest(self, seconds: float) -> None:
        """Wait, but no longer than there are buttons."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._quiet.wait()

    async def _fetch(self, bot: Bot, last: bool) -> bool:
        """Ask for presses once. Whether there may be more."""
        began = self._clock()
        # What has been waiting comes first and at once, apart from what is pressed now.
        known = _apart(self._heard, began) <= FRESH_SECONDS
        wait = POLL_SECONDS if known and not last else 0
        params: dict[str, Any] = {"timeout": wait}
        if self._offset is not None:
            params["offset"] = self._offset
        kinds = self._kinds.get(bot.key)
        if kinds and "callback_query" not in kinds:
            # Telegram remembers the list, so the bot keeps what another program set.
            params["allowed_updates"] = [*kinds, "callback_query"]
        asking = asyncio.ensure_future(telegram.call(bot, "getUpdates", wait=wait, **params))
        quiet = asyncio.ensure_future(self._quiet.wait())
        try:
            await asyncio.wait({asking, *(() if last else (quiet,))}, return_when="FIRST_COMPLETED")
            if not asking.done():
                return False  # no button is left, and what came meanwhile comes again
            updates = asking.result()
        finally:
            for task in (asking, quiet):
                task.cancel()
            await asyncio.gather(asking, quiet, return_exceptions=True)
        before = self._offset
        came = updates if isinstance(updates, list) else []
        self._take(
            bot,
            [u for u in came if isinstance(u, dict) and isinstance(u.get("update_id"), int)],
            began,
        )
        return self._offset != before

    def _take(self, bot: Bot, updates: list[dict[str, Any]], began: Moment) -> None:
        ended = self._clock()
        since, self._heard = self._heard, ended
        # An answer that took longer than Telegram holds it lay somewhere, say in a sleep.
        slow = _apart(began, ended) > POLL_SECONDS + bot.timeout + FRESH_SECONDS
        left: dict[int, Moment] = {}
        confirmed = self._offset
        before_read = (self._offset, set(self._done))
        for update in updates:
            number = update["update_id"]
            press = _Press.of(update, bot.chat_id) if number not in self._done else None
            if press is not None and press.tag != self._tag:
                seen = self._left.get(number, ended)
                if _apart(seen, ended) <= _LEFT_SECONDS:
                    left[number] = seen
                    continue
            if press is not None:
                self._pressed(bot, press, None if slow else since, began)
            self._done.add(number)
        self._left = left
        # Telegram drops all before this number, so it stops at one that is left for another.
        if updates:
            self._offset = min(left, default=max(u["update_id"] for u in updates) + 1)
        # The number this was asked with is what Telegram has dropped up to by now.
        self._done = {n for n in self._done if n >= (confirmed or 0)}
        if (self._offset, self._done) != before_read:
            self._save()

    def _pressed(self, bot: Bot, press: _Press, since: Moment | None, began: Moment) -> None:
        """One press in the saved chat. *since*: up to then all presses were known."""
        asked = self._asked.get(press.alert)
        if press.tag != self._tag:
            self._do(self._toast(bot, press, _NOBODY_THERE))
            return
        if asked is not None and asked.over is None and press.message not in asked.messages:
            asked.messages.append(press.message)  # Telegram's answer to it was lost
            self._save()
        waited = (
            float("inf")
            if since is None
            else min(_apart(since, began), _apart(asked.sent, began) if asked else float("inf"))
        )
        if asked is None or asked.over is not None:
            self._do(self._late(bot, press, asked))
        elif not self._allowed():
            self._do(self._toast(bot, press, _POLICY_OFF))
        elif waited > FRESH_SECONDS:
            self._do(self._late(bot, press, asked))
        elif press.verb not in asked.buttons:
            self._do(self._toast(bot, press, "Answer this one in TST Desk."))
        elif press.verb == "o":
            if asked.opened:
                self._do(self._toast(bot, press, "It is in this chat already."))
            else:
                asked.opened = True
                self._do(self._open(bot, press, asked))
        elif asked.answering:
            self._do(self._toast(bot, press, "You answered this already."))
        else:
            asked.answering = True
            self._do(self._decide(bot, press, asked))

    async def _decide(self, bot: Bot, press: _Press, asked: _Asked) -> None:
        """Approve or Deny: the chat takes it, and its end then takes the buttons away."""
        yes = press.verb == "a"
        taken = asyncio.ensure_future(self._answer(asked.session_id, asked.tool_call_id, yes))
        try:
            await asyncio.wait({taken}, timeout=_TOAST_SECONDS)
            slow = not taken.done()
            if slow:
                await self._toast(bot, press, "It counts as soon as the chat goes on.")
            refused = await taken
        except Exception as e:
            log.warning("telegram answer failed: %s", type(e).__name__)
            slow, refused = False, "Answer in TST Desk."
        finally:
            taken.cancel()
        if not slow:
            await self._toast(bot, press, refused or ("Approved." if yes else "Denied."))
        if refused is not None:
            asked.answering = False
            async with asked.line:
                text = f"{asked.text}\n\n{press.nothing()} {refused}"
                await self._edit(bot, press.message, text, asked, lambda: asked.over is None)

    async def _open(self, bot: Bot, press: _Press, asked: _Asked) -> None:
        """All of what asks, as a message of its own."""
        said = await self._through(
            bot,
            "sendMessage",
            lambda: asked.over is None,
            chat_id=bot.chat_id,
            text=asked.whole,
            reply_parameters={"message_id": press.message, "allow_sending_without_reply": True},
            link_preview_options={"is_disabled": True},
        )
        asked.opened = said is not None
        await self._toast(bot, press, "")

    async def _late(self, bot: Bot, press: _Press, asked: _Asked | None) -> None:
        """Say in the message that this press did nothing, and why."""
        note = press.nothing(late=True)
        await self._toast(bot, press, note)
        async with asked.line if asked is not None else asyncio.Lock():
            if asked is not None and asked.over is None:
                again = f"{asked.text}\n\n{note} Press again."
                await self._edit(bot, press.message, again, asked, lambda: asked.over is None)
            else:
                said = self._ended.get(press.alert)
                if said is None:
                    if asked is not None and asked.over is not None:
                        said = f"{asked.text}\n\n{asked.over}"
                    else:
                        said = f"{press.text}\n\n{NOBODY_WAITS}" if press.buttons else press.text
                if note not in said:
                    said = f"{said}\n\n{note}"
                if press.alert in self._ended or (asked is not None and asked.over is not None):
                    self._ended[press.alert] = said
                await self._edit(bot, press.message, said, None, self._enabled)

    async def _toast(self, bot: Bot, press: _Press, text: str) -> None:
        """The answer to the press itself: a line over the chat for a moment."""
        # Too old for Telegram, or no connection: the message says it as well.
        with contextlib.suppress(BotError):
            await telegram.call(bot, "answerCallbackQuery", callback_query_id=press.id, text=text)

    # ── what is kept ─────────────────────────────────────────────────

    def _load(self) -> None:
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return
        try:
            kept = json.loads(self._path.read_text(encoding="utf-8"))
            found = [
                (
                    _Asked(
                        str(each["id"]),
                        bot=str(each["bot"]),
                        text=str(each["text"]),
                        messages=[int(message) for message in each["messages"]],
                    ),
                    each["over"],
                )
                for each in kept["asked"]
            ]
            self._tag = str(kept["tag"])
            read = kept["read"]
            if 0 <= self._clock()[0] - float(read["at"]) < _KEPT_SECONDS:
                self._done = {int(number) for number in read["done"]}
                self._offset = int(read["next"]) if read["next"] is not None else None
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("%s could not be read: %s", STATE_FILE, type(e).__name__)
            return
        self._asked = {asked.id: asked for asked, _ in found}
        for asked, over in found:
            if over is not None:
                self.over(asked.id, str(over))

    def _save(self) -> None:
        if read_only() is not None:
            return
        kept = [
            {"id": a.id, "bot": a.bot, "text": a.text, "messages": a.messages, "over": a.over}
            for a in self._asked.values()
            if a.messages
        ]
        # A press that counted isn't read again after a restart.
        read = {"at": self._clock()[0], "next": self._offset, "done": sorted(self._done)}
        state = {"tag": self._tag, "read": read, "asked": kept}
        tmp = ""
        try:
            fd, tmp = tempfile.mkstemp(
                dir=self._path.parent, prefix=f".{STATE_FILE}.", suffix=".tmp"
            )
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(state, file)
            os.replace(tmp, self._path)
        except OSError as e:
            log.warning("%s could not be written: %s", STATE_FILE, type(e).__name__)
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)

    def _do(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Beside the chats: neither a slow Telegram nor a fault here holds one up."""

        async def quietly() -> None:
            try:
                await work
            except Exception as e:
                # Never its text: that can hold the bot's address.
                log.warning("telegram alert failed: %s", type(e).__name__)

        task = asyncio.ensure_future(quietly())
        self._work.add(task)
        task.add_done_callback(self._work.discard)
        return task

    async def close(self) -> None:
        """TST Desk ends. What can't be told in a moment is told after the next start."""
        for task in filter(None, (self._listener, self._start)):
            task.cancel()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_QUIT_SECONDS):
                while self._work:
                    await asyncio.wait(self._work)
        for task in (left := list(self._work)):
            task.cancel()
        await asyncio.gather(*left, return_exceptions=True)


@dataclass(frozen=True)
class _Press:
    """A press on a button under one of these alerts, in the saved chat."""

    id: str
    verb: str
    tag: str
    alert: str
    message: int
    #: What the message said when it was pressed, and whether it had its buttons then.
    text: str
    buttons: bool

    def nothing(self, *, late: bool = False) -> str:
        return f"The press on {_LABELS[self.verb]} {'came late and ' * late}did nothing."

    @classmethod
    def of(cls, update: dict[str, Any], chat_id: str) -> _Press | None:
        """The press in *update*; None for anything else, and for every other chat's."""
        try:
            query = update["callback_query"]
            message = query["message"]
            verb, tag, alert = str(query["data"]).split(":")
            if {str(message["chat"]["id"]), str(query["from"]["id"])} != {chat_id}:
                return None
            if verb not in _LABELS:
                return None
            text = str(message.get("text") or "")
            number = int(message["message_id"])
            buttons = bool(message.get("reply_markup"))
            return cls(str(query["id"]), verb, tag, alert, number, text, buttons)
        except (KeyError, TypeError, ValueError, AttributeError):
            return None


def _backoff(tries: int) -> float:
    return min(2.0**tries, _MOST_SECONDS)


def _whole(event: DaemonEvent) -> str:
    """All that somebody needs who looks at it closely, as far as Telegram takes it."""
    text = without_named_secrets(reveal("\n\n".join(filter(None, _parts(event)))))
    for limit in _WHOLE_CHARS:
        said = keep_start(text, limit)
        if len(said.encode("utf-16-le", "replace")) // 2 <= _WHOLE_UNITS:
            break
    if said.endswith("\u2026") and not text.endswith("\u2026"):
        said += "\nThe rest is in TST Desk."
    return said


def _parts(event: DaemonEvent) -> list[str]:
    if isinstance(event, ApprovalRequest):
        return _call_parts(event)
    if isinstance(event, QuestionRequest):
        asked = [
            "\n".join(
                [
                    question.question,
                    *(
                        f"- {option.label}" + (f": {option.description}" * bool(option.description))
                        for option in question.options
                    ),
                ]
            )
            for question in event.questions
        ]
        return [*asked, "Answer in TST Desk."]
    if isinstance(event, PlanReview):
        return [event.plan, "Answer in TST Desk."]
    return []


def _call_parts(event: ApprovalRequest) -> list[str]:
    # What a file is to hold stays on the computer.
    writes = event.diff is not None or event.tool_name in ("fs_write", "fs_edit")
    given = {} if writes else mask_typed_text(event.tool_name, event.arguments)
    words = call_words(without_named_secrets(event.summary))
    texts = {
        key: REDACTED
        if names_secret(key)
        else without_named_secrets(
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
        for key, value in given.items()
        if value is not None
    }
    sandbox, worker = event.sandbox, event.worker
    return [
        words,
        "\n".join(f"{key}: {text}" for key, text in texts.items() if text not in words),
        "What it changes is shown in TST Desk." if writes else "",
        f"Why it asks: {event.reason}" if event.reason else "",
        sandbox.line if sandbox is not None and sandbox.level != "full" else "",
        f"Asked by a helper: {worker.label or worker.task}" if worker is not None else "",
        "Answer in TST Desk." if event.decision_class != "B" else "",
    ]
