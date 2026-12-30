"""A turn whose model server fails waits for it, and goes on by itself.

One model call has its own short tries (``provider_retry``), a reply that
broke off is asked for again (reply_retry.py), and a tier has its backups
(fallback.py). When all of those are spent and the failure is still the
server's, the turn does not end: the loop waits, with no model call, and
sends the same request again. The conversation already holds every finished
tool result, so only the model call is repeated, and the todo list, the
goal and the work checks go on as if nothing had happened, also after a
restart: the row keeps where the todo loop stood.

Each try after a wait is one request to each model it asks: the wait is what
the short tries inside a call were for. A try the server took and then failed
(:func:`took_and_failed`) is a model call of the turn, so the caps the person
set end a wait on a server that keeps breaking off. One that never reached
the server is not.

A helper (tools/delegate.py) that works beside the turn waits like it. One
the turn waits for does so only when it works with the chat's own model, at
the same address; otherwise it hands its failure back, and the chat goes on
without it.

A turn that ``tst run`` started waits for no server: somebody waits for the
command, so it ends with the server's error once the normal tries are spent.
A due job that waits lets the next ones work meanwhile (scheduler/line.py),
and of one scheduler pass only the first that finds a server down waits for
it (:class:`FirstToWait`). The same server is the same address and the same
model, here as for helpers: one address may serve many, each up or down by
itself.

The wait ends at the next try, at once when the person presses Try now,
sends a message or switches the model, and for good on Stop. A restart does
not end it: the chat's row keeps it (:meth:`ServerWait.kept`), and the turn
goes on waiting. A failure the person has to fix (a key, the balance, a model
that does not exist) is not waited for: the turn fails with its card, as
before. Nor is a 500 that is about the request: one that names the grammar, a
schema or the chat template ends the turn with its error, and one that names
the context size gets the request made smaller (size_recovery.py). Any other
500 is waited out, also when the same one comes back: the card shows it.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from .config import ModelDiscoveryError, ProviderRetryConfig
from .fallback import MID_REPLY_CODES, server_down
from .logging import get_logger
from .protocol import AssistantRetract, ProviderRetry, ProviderWait
from .provider import ProviderError, RetryConfig, about_the_request, retry_delay
from .provider_refresh import host_label
from .reply_retry import StreamResult

if TYPE_CHECKING:
    from .session import Session

log = get_logger(__name__)

# Seconds before the first try after a call's own tries are spent, and the
# longest gap between two later ones. It doubles in between.
FIRST_WAIT = 30.0
LONGEST_WAIT = 300.0
# The step at which the waits have long stopped growing. Counting on without
# an end would double a number until it no longer fits.
_LAST_STEP = 16
# A computer that slept wakes up to a timer that did not run: the clock is
# read again this often.
_LOOK_EVERY = 60.0

# A 400 that asks for the model's thinking back is sent again (TD-5476), so it
# counts as retryable. It is still the request that was refused.
_REFUSED = 400

# What a failed turn tells the person to do and a waiting one does by itself.
_BY_HAND = re.compile(
    r"(?:\s*(?:Resend to (?:retry|try again)|Send again then[^.]*)|, or resend)\.$"
)


def allowed(retry: ProviderRetryConfig) -> bool:
    """``provider_retry.max_retries: 0`` turns retries off, this one included."""
    return retry.max_retries > 0


def waits(reply: StreamResult, retry: ProviderRetryConfig) -> bool:
    """Whether the turn waits for this failure's server.

    The tests are the ones for a server that is down and for asking again
    after a reply broke off: a failure of the endpoint, not of the request. An
    empty account moves the turn to a backup too, but nothing refills it here.
    """
    return (
        allowed(retry)
        and reply.failed
        and (server_down(reply) or reply.resendable)
        and reply.status_code != _REFUSED
        and not about_the_request(reply.status_code, reply.error_msg)
    )


def waits_to_start(error: ModelDiscoveryError, retry: ProviderRetryConfig) -> bool:
    """Whether the turn waits for a local server that is not up yet."""
    return allowed(retry) and error.server_down


def server_failed(error: ProviderError, retry: ProviderRetryConfig) -> bool:
    """:func:`waits` for a helper's call, which has the provider's error itself."""
    return (
        allowed(retry)
        and error.status_code != _REFUSED
        and not about_the_request(error.status_code, error.message)
        and (
            error.retryable
            or error.endpoint_failed
            or error.resendable
            or error.code in MID_REPLY_CODES
            or error.code == "asked_to_wait"
        )
    )


def no_server(_host: str, _model: str) -> bool:
    """``Session.waits_for`` of a turn that waits for no server (``tst run``)."""
    return False


class FirstToWait:
    """One pass of the scheduler, whose jobs work one after another.

    The first job that finds a server down waits for it, up to its own time
    limit. The later ones make their normal tries and fail.
    """

    def __init__(self) -> None:
        self._first: dict[tuple[str, str], str] = {}

    def rule(self, session_id: str) -> Callable[[str, str], bool]:
        """``Session.waits_for`` of the job that runs in *session_id*."""
        return lambda *server: self._first.setdefault(server, session_id) == session_id


def took_and_failed(reply: StreamResult | ProviderError) -> bool:
    """Whether the server took the request and then failed it.

    A reply that broke off, came back empty or did not come in time. Not a
    refused connection, and not a 429 or a 5xx, which a server that is busy
    or down answers without doing the work.
    """
    if isinstance(reply, ProviderError):
        return reply.taken
    return reply.failed and (reply.taken or reply.began)


@dataclass(frozen=True)
class Outage:
    """A server that is down for this chat's turn, whoever asked it.

    The turn and the helpers it waits for count its failures together, so the
    chat says "first try" once and one alert goes out (alert_text.py).
    """

    tries: int
    since: datetime


class ServerWait:
    """A turn's wait for its model server, or one *helper*'s.

    A session has one for its turns; a helper makes its own. ``code`` is the
    last failure's from the first wait until the server answers, and None
    otherwise. ``host`` is the server it waits for.
    """

    def __init__(self, session: Session, *, helper: bool = False) -> None:
        self._session = session
        self._helper = helper
        self.over()

    def over(self) -> None:
        """The turn or the helper ended, or :meth:`answered`."""
        self.code: str | None = None
        self.host = ""
        self.tries = 0
        self.since: datetime | None = None
        self.next_try: datetime | None = None
        self._step = 0  # how far the waits have grown
        self._taken = False
        self._broke: set[str] = set()  # models whose last answer was a 500
        #: Where the turn stood when a restart cut the wait (``TurnTodoLoop.place``).
        self.place: Mapping[str, Any] | None = None
        self._session.helper_waits.discard(self)

    def may(self, base_url: str, model: str = "") -> bool:
        """Whether this turn waits for the server of *model* at *base_url* when it is down.
        *model* is "" while the server could not even be asked which one it has."""
        rule = self._session.waits_for
        return rule is None or rule(host_label(base_url), model)

    def answered(self, base_url: str) -> None:
        """The server at *base_url* gave a whole reply: its outage is over."""
        self.over()
        self._session.outages.pop(host_label(base_url), None)

    def answers(self) -> None:
        """The first piece of a reply is here: nobody waits for the server now."""
        self.code = None

    def named(self, violation: str) -> str:
        """*violation* of a cap, with the server the turn waits for when it does."""
        if self.code is None:
            return violation
        where = f" at {self.host}" if self.host else ""
        return f"{violation}, waiting for the model server{where}"

    def due(self) -> None:
        """The next try is now, also in a wait the loop has yet to take up."""
        if self.next_try is not None:
            self.next_try = datetime.now(UTC)

    @property
    def waiting(self) -> bool:
        """Whether the turn itself waits. One paused at a cap waits for the person."""
        return self.code is not None and self._session.state == "running"

    @property
    def one_try(self) -> bool:
        """The next request is a try of this wait, so nothing inside it is tried again."""
        return self.tries > 0

    def note(self, model: str, reply: StreamResult | ProviderError) -> None:
        """Keep whether the server took this call to *model* and then failed it.

        A 500 is a server that is down the first time. The same one again
        may well be this request, so from the second on it counts.
        """
        failed = isinstance(reply, ProviderError) or reply.failed
        broke = failed and reply.status_code == 500
        self._taken = self._taken or took_and_failed(reply) or (broke and model in self._broke)
        if broke:
            self._broke.add(model)
        else:
            self._broke.discard(model)

    def counts(self) -> bool:
        """Whether the calls noted since the last wait are a model call of the turn."""
        taken, self._taken = self._taken, False
        return taken

    def _delay(self, asked: float | None) -> float:
        """Seconds until the next try; at least what the provider *asked* for."""
        policy = RetryConfig(initial_delay=FIRST_WAIT, max_delay=LONGEST_WAIT)
        return retry_delay(self._step, policy, asked)

    async def pause(
        self,
        failure: str,
        *,
        code: str,
        host: str,
        model: str = "",
        asked: float | None = None,
        withdrawn: str | None = None,
        announce: bool = True,
        at_most: float | None = None,
    ) -> float:
        """Say so in the chat and wait until the next try. Returns the seconds waited.

        *failure* is the server's last failure in a sentence. *withdrawn* is
        the reply that broke off, taken off the chat: the next try writes it
        anew. *announce* off keeps the wait out of the chat, and *at_most* is
        a helper's own time that is left.
        """
        session = self._session
        now = datetime.now(UTC)
        self.code, self.host = code, host
        self.tries += 1
        tries = self.tries
        self._step = min(self._step + 1, _LAST_STEP)
        delay = self._delay(asked)
        if at_most is not None:
            delay = min(delay, max(0.0, at_most))
        self.since = self.since or now
        if announce:
            # One outage for the whole chat, whoever meets it.
            known = session.outages.get(host)
            if known is not None:
                tries = max(tries, known.tries + 1)
                self.since = min(self.since, known.since)
            session.outages[host] = Outage(tries, self.since)
        self.next_try = now + timedelta(seconds=delay)
        if self._helper and announce:
            session.helper_waits.add(self)
        if withdrawn is not None:
            await session.event_log.add(
                AssistantRetract(session_id=session.id, response_id=withdrawn, reason=code, seq=1)
            )
        log.warning(
            "model server failed, the turn waits for it",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "code": code,
                    "host": host,
                    "model": model,
                    "tries": self.tries,
                    "delay": f"{delay:.0f}s",
                }
            },
        )
        text = _BY_HAND.sub("", failure)
        said = ProviderRetry(
            session_id=session.id,
            attempt=tries + 1,
            of=tries + 1,
            code=code,
            waiting=ProviderWait(
                failure=text if text.endswith(".") else f"{text}.",
                since=self.since,
                next_try=self.next_try,
                tries=tries,
            ),
            seq=1,
        )
        return await self._sit_out(self.next_try, said if announce else None, announce=announce)

    def kept(self) -> dict[str, Any] | None:
        """The wait as the chat's row stores it, for a restart to go on with.

        No helper outlives a restart, so nothing is left to wait for then: the
        agent goes on at once.
        """
        if self.code is None or self.since is None or self.next_try is None:
            return None
        next_try = self.since if self._helper else self.next_try
        loop = self._session.todo_loop
        return {
            "code": self.code,
            "tries": self.tries,
            "since": self.since.isoformat(),
            "next_try": next_try.isoformat(),
            "place": loop.place() if loop is not None else self.place,
        }

    def restore(self, row: Mapping[str, Any]) -> None:
        """Take a wait over from before a restart. Raises on a row that is not one."""
        since, next_try = (datetime.fromisoformat(row[k]) for k in ("since", "next_try"))
        self.code, self.tries = str(row["code"]), max(1, int(row["tries"]))
        self.since, self.next_try = since, next_try
        self._step = min(self.tries, _LAST_STEP)
        place = row.get("place")
        self.place = place if isinstance(place, Mapping) else None

    async def go_on(self) -> float:
        """Wait on from before a restart, until the try that was due then."""
        return await self._sit_out(self.next_try or datetime.now(UTC), None)

    async def _sit_out(
        self, until: datetime, said: ProviderRetry | None, *, announce: bool = True
    ) -> float:
        session = self._session
        started = time.time()
        with session.server_try() as try_now:
            if said is not None:
                await session.event_log.add(said)
            # A background helper works beside the turn: a message is not for it.
            early = [try_now, session.steer_arrived] if announce else [try_now]
            async with session.while_it_waits():
                if await _until(session, until.timestamp(), early):
                    self._step = 0  # the person did something about it: look again soon
        return max(0.0, time.time() - started)


async def _until(session: Session, deadline: float, early: list[asyncio.Event]) -> bool:
    """Until *deadline* (Unix seconds), one of *early*, Stop or cancel. False at the deadline."""
    waits: list[asyncio.Future[Any]] = [asyncio.ensure_future(e.wait()) for e in early]
    waits.append(asyncio.ensure_future(session.wait_for_turn_abort()))
    try:
        while (left := deadline - time.time()) > 0:
            done, _ = await asyncio.wait(
                waits, timeout=min(left, _LOOK_EVERY), return_when=asyncio.FIRST_COMPLETED
            )
            if done:
                return True
        return False
    finally:
        for wait in waits:
            wait.cancel()
        for wait in waits:
            with contextlib.suppress(asyncio.CancelledError):
                await wait
