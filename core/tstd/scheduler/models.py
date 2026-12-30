"""Pydantic job schema (TD-3803).

A draft is what a worker would fill from natural language. It is not a
job until ``validate_draft`` succeeds. Validation never writes disk.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal, cast, get_args
from zoneinfo import ZoneInfo

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

from ..chat_permissions import read_permissions
from ..form_refusal import sentence
from ..late_model import BaseModel
from ..logging import redact_secrets
from ..named_secrets import without_named_secrets
from ..protocol import CardState, ChatPermissions, TurnOutcome
from .calendar_path import CalendarPathError, normalize_skip_calendar, normalize_skip_match
from .grace import GraceError, parse_grace
from .limit import MaxRunError, parse_max_run
from .phrases import expand_alias, phrase_to_cron
from .pin import normalize_engine, normalize_preset
from .retry import (
    DEFAULT_RETRY_DELAY_SECONDS,
    RetryError,
    parse_retries,
    parse_retry_delay,
)

DeliverTo = Literal["window", "slack", "ntfy", "email"]
RunStatus = Literal["ok", "failed", "missed", "waiting", "skipped"]
DeliveryStatus = Literal["ok", "failed"]


def _known_outcome(value: object) -> object:
    """A newer build's word reads as none here instead of costing the whole row."""
    return value if value in get_args(TurnOutcome) else None


KnownOutcome = Annotated[TurnOutcome | None, BeforeValidator(_known_outcome)]


def _known_card(value: object) -> object:
    """The same for the title of a card."""
    return value if value in get_args(CardState) else None


KnownCard = Annotated[CardState | None, BeforeValidator(_known_card)]

#: A run summary is a receipt, not a transcript. Anything longer is cut so
#: jobs.json cannot grow without bound on a job that fires every minute.
MAX_SUMMARY_CHARS = 2000

_CRON_FIELD = re.compile(
    r"^(?:\*(?:/\d+)?|[0-9]+(?:-[0-9]+)?(?:/\d+)?(?:,[0-9]+(?:-[0-9]+)?(?:/\d+)?)*)$"
)
_INTERVAL = re.compile(
    r"^every\s+([1-9]\d*)\s+(minutes?|hours?|days?)$",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
# Inclusive bounds per cron field. Day-of-week allows 7 because Sunday is
# both 0 and 7. Checked at save time so a typo is refused with the form still
# open, instead of failing inside the runner's next-fire search.
_CRON_BOUNDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day", 1, 31),
    ("month", 1, 12),
    ("weekday", 0, 7),
)
_FIELD_LABELS = {
    "workspace": "Workspace",
    "instruction": "Instruction",
    "cadence": "Cadence",
    "next_run": "Next run",
    "deliver_to": "Deliver to",
    "email_to": "Email address",
    "timezone": "Time zone",
    "preset": "Preset",
    "engine": "Engine",
    "grace": "If late",
    "retries": "Retries",
    "retry_delay": "Retry delay",
    "max_run": "Max run",
    "then": "Then",
    "skip_calendar": "Skip calendar",
    "skip_match": "Only events matching",
    "permissions": "Permissions",
}
#: Checks across fields, whose errors name no field, and the field to say it at.
EMAIL_REQUIRED = "email address is required"
_NO_SCHEDULE = "cadence or next_run is required"
_WHOLE_JOB_FIELDS = {EMAIL_REQUIRED: "email_to", _NO_SCHEDULE: "cadence"}
_UNITS = {
    "minute": "minute",
    "minutes": "minute",
    "hour": "hour",
    "hours": "hour",
    "day": "day",
    "days": "day",
}


class JobError(Exception):
    """Scheduler store error."""


class JobValidationError(JobError, ValueError):
    """Draft or job failed validation. Nothing was persisted.

    ``fields`` has the reason for each form field at fault (TD-5537). The
    message is the same in one line, for whoever shows no form.
    """

    def __init__(self, message: str, fields: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.fields = fields or {}

    @classmethod
    def about(cls, field: str, words: str) -> JobValidationError:
        """*words* about one field; the line starts with the field's label."""
        return cls(f"{_FIELD_LABELS[field]}: {words}", {field: sentence(words)})


@contextmanager
def naming(field: str) -> Iterator[None]:
    """Say a refusal raised in here is about *field*, unless it already names one."""
    try:
        yield
    except JobValidationError as exc:
        if not exc.fields:
            exc.fields = {field: sentence(drop_field_name(str(exc), field))}
        raise


class JobDraft(BaseModel):
    """Editable parse result. All fields optional so the user can fill gaps."""

    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    workspace: str | None = None
    instruction: str | None = None
    cadence: str | None = None
    next_run: str | None = None
    deliver_to: DeliverTo | None = None
    # One address when ``deliver_to`` is email. Blank is none.
    email_to: str | None = None
    paused: bool = False
    timezone: str | None = None
    # Catalog name and engine kind (TD-3812). Blank becomes None in ``Job``.
    preset: str | None = None
    engine: str | None = None
    # Phrase ("2 hours") or seconds. Blank is no grace. ``Job`` stores seconds.
    grace: str | int | None = None
    # Extra tries after a transient scheduled failure (TD-3814). Blank is
    # none. ``retry_delay`` is a phrase or seconds; blank becomes the
    # 10-minute default once retries is at least 1.
    retries: int | None = None
    retry_delay: str | int | None = None
    # Phrase ("20 minutes") or seconds. Blank uses the config limit.
    # ``Job`` stores seconds, from 1 to 60 minutes (TD-3819).
    max_run: str | int | None = None
    # Another job's id, run once after this one ends ok (TD-3817). Blank
    # is no follow-on. The cycle check needs the other jobs, so it is not
    # done here.
    then: str | None = None
    # Absolute path of a local .ics file (TD-3818). Blank is no calendar.
    # Existence is checked at save, not here: a file that later disappears
    # must still load so the job can be paused.
    skip_calendar: str | None = None
    # Case-insensitive substrings joined by ``|``. Blank matches any event.
    skip_match: str | None = None


class CutRun(BaseModel):
    """The run whose turn works now, for the start after a stop in the middle (cut.py)."""

    model_config = ConfigDict(extra="ignore")

    session_id: str = Field(min_length=1)
    started_at: str
    #: The time it is for. None for Run now and after another job.
    slot: str | None = None
    #: What began it: its time, Run now, or the job before it.
    trigger: Literal["schedule", "manual", "chained"] = "schedule"
    #: Of a run after another job: its history note, and its place in the chain.
    note: str | None = None
    depth: int = 0

    @field_validator("started_at")
    @classmethod
    def _started_iso(cls, value: str) -> str:
        return normalize_next_run(value)


class Job(BaseModel):
    """A persisted scheduled job.

    Create still supplies exactly one of ``cadence`` or ``next_run``.
    After a run the runner may keep ``cadence`` and stamp ``next_run``
    (TD-3804) so the next fire is a single slot, not a catch-up burst.
    """

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    workspace: str = Field(min_length=1)
    instruction: str = Field(min_length=1)
    cadence: str | None = None
    next_run: str | None = None
    deliver_to: DeliverTo
    # Required when ``deliver_to`` is email. One address, no display name.
    email_to: str | None = None
    paused: bool = False
    # IANA name the cron cadence is read in. None is UTC, which is what every
    # job saved before this field existed already means.
    timezone: str | None = None
    # Catalog preset name and engine kind for this job's runs (TD-3812).
    # None means "whatever the window is using when the job fires". The
    # catalog is not checked here: a name that later leaves the catalog
    # must still load, so the run can fail with a receipt and pause still
    # works. Slugs, URLs, and keys are not stored.
    preset: str | None = None
    engine: Literal["native", "grok"] | None = None
    # Seconds a slot may be late and still run (TD-3813). None fires a
    # missed slot once, however old it is. The phrase is not stored:
    # "2 hours" and 7200 are one window, and the tick subtracts it.
    grace: int | None = None
    # Extra tries after the first scheduled fire (TD-3814). 0 is the old
    # behaviour: a failure waits for the next regular slot. The delay is
    # seconds. None only while retries is 0; a positive count with no
    # delay becomes 10 minutes in the model validator.
    retries: int = 0
    retry_delay: int | None = None
    # Seconds this job's turn may run (TD-3819). None uses
    # ``scheduler.max_run_seconds``. The phrase is not stored.
    max_run: int | None = None
    # Tries already used for the slot in progress. 0 means the next fire
    # is the regular slot (grace applies). Above 0, ``next_run`` is the
    # retry instant and ``resume_at`` is the regular slot to restore.
    attempt: int = 0
    resume_at: str | None = None
    # The ``next_run`` the last scheduled run was for, written before it
    # began (TD-5579, slot.py), and whether that run is still to end.
    # Disk only.
    used_slot: str | None = None
    run_open: bool = False
    # The job to start once after this one ends ok (TD-3817). None means
    # the run stands alone. The id is not checked against the other rows
    # here: a receipt stamp must still save when the follow-on was deleted
    # between the read and the write. Save refuses a missing id and a cycle.
    then: str | None = None
    # Local .ics whose events can block a regular slot (TD-3818). None
    # means the slot always runs. The file is not opened here.
    skip_calendar: str | None = None
    # Substrings, joined by ``|``, that an event summary must contain.
    # None matches every event in the file.
    skip_match: str | None = None

    # ── Last run (TD-3807) ────────────────────────────────────────────
    # Optional so a jobs.json written before this landed still loads.
    # Without them a job is a black box: it fires, and nothing on disk or
    # on screen says whether it ever worked.
    last_run: str | None = None
    last_status: RunStatus | None = None
    # How the job of an ``ok`` run ended (TD-5521). None when its turn was no
    # job, on every other status, and on a receipt written before the field.
    last_outcome: KnownOutcome = None
    # The title of the card it ended with (TD-5607): what a person is shown.
    last_card: KnownCard = None
    last_summary: str | None = None
    last_session_id: str | None = None
    # Mail outcome for the last fire (TD-3820). Separate from ``last_status``
    # so a rejected SMTP session does not turn a finished run into a failure.
    # None on window, slack, and ntfy, and until the first email send.
    last_delivery: DeliveryStatus | None = None
    last_delivery_error: str | None = None
    # The session parked on an approval card, and the history line that
    # records it (TD-3815). Disk only: a restart has to find the run
    # after the process that was waiting is gone. The pane uses
    # ``last_status`` and ``last_session_id``; these two are not on the wire.
    parked_session_id: str | None = None
    parked_started_at: str | None = None
    # TD-5587: the run whose turn works now (cut.py). Disk only.
    running: CutRun | None = None
    # TD-5263: who wrote the job. ``agent`` is one the person saved from the
    # agent's proposal card; the daemon sets it, never a client. Such a job
    # does not run under skip-all unless the person set ``allow_skip_all``: its
    # asks park for them instead. Old rows are the person's own, and those run under it.
    origin: Literal["user", "agent"] = "user"
    origin_session_id: str | None = None
    allow_skip_all: bool = True
    # TD-5586: whether a run asks before it acts, as the person set it on the
    # job. Not the project's last choice: that is about the chats they watch.
    permissions: ChatPermissions = "ask"

    @field_validator("permissions", mode="before")
    @classmethod
    def _known_permissions(cls, value: object) -> ChatPermissions:
        # A newer build's word must not make the whole job unreadable.
        return read_permissions(value)

    @field_validator("running", mode="wrap")
    @classmethod
    def _readable_run(cls, value: object, read: ValidatorFunctionWrapHandler) -> CutRun | None:
        # A mark that cannot be read ends the run it was for, not the job.
        try:
            found: CutRun | None = read(value)
        except ValueError:
            return None
        return found

    @field_validator("id")
    @classmethod
    def _id_is_a_name(cls, value: str) -> str:
        if Path(value).name != value or not value.strip():
            raise ValueError("id must be a single path segment")
        return value

    @field_validator("workspace")
    @classmethod
    def _absolute_workspace(cls, value: str) -> str:
        return normalize_workspace(value)

    @field_validator("instruction")
    @classmethod
    def _instruction_plain(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("instruction is required")
        reject_secrets(text, "instruction")
        return text

    @field_validator("cadence")
    @classmethod
    def _cadence_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_cadence(value)

    @field_validator("timezone")
    @classmethod
    def _timezone_known(cls, value: str | None) -> str | None:
        return normalize_timezone(value)

    @field_validator("preset", mode="before")
    @classmethod
    def _preset_name(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be a catalog name")
        return normalize_preset(value)

    @field_validator("engine", mode="before")
    @classmethod
    def _engine_kind(cls, value: object) -> Literal["native", "grok"] | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be native or grok")
        return normalize_engine(value)

    @field_validator("grace", mode="before")
    @classmethod
    def _grace_seconds(cls, value: object) -> int | None:
        # The annotation is the stored seconds. The phrase is accepted
        # here so a hand-edited jobs.json and a save both land as one int.
        try:
            return parse_grace(value)
        except GraceError as exc:
            raise ValueError(str(exc)) from None

    @field_validator("retries", mode="before")
    @classmethod
    def _retries_count(cls, value: object) -> int:
        try:
            return parse_retries(value)
        except RetryError as exc:
            raise ValueError(str(exc)) from None

    @field_validator("retry_delay", mode="before")
    @classmethod
    def _retry_delay_seconds(cls, value: object) -> int | None:
        try:
            return parse_retry_delay(value)
        except RetryError as exc:
            raise ValueError(str(exc)) from None

    @field_validator("max_run", mode="before")
    @classmethod
    def _max_run_seconds(cls, value: object) -> int | None:
        # The annotation is the stored seconds. The phrase is accepted
        # here so a hand-edited jobs.json and a save both land as one int.
        try:
            return parse_max_run(value)
        except MaxRunError as exc:
            raise ValueError(str(exc)) from None

    @field_validator("attempt", mode="before")
    @classmethod
    def _attempt_count(cls, value: object) -> int:
        # Null is the same as absent: a jobs.json from before retries
        # has no counter, and a hand edit that writes null must still load.
        if value is None:
            return 0
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("must be a whole number")
        return value

    @field_validator("then", mode="before")
    @classmethod
    def _then_is_a_job_id(cls, value: object) -> str | None:
        # Blank clears the link. A slash would be a path, and the id rule
        # is the same one history uses so the follow-on can be named.
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be a job id")
        text = value.strip()
        if not text:
            return None
        if Path(text).name != text or text in {".", ".."}:
            raise ValueError("must be a job id")
        return text

    @field_validator("skip_calendar", mode="before")
    @classmethod
    def _skip_calendar_path(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be a filesystem path")
        try:
            return normalize_skip_calendar(value)
        except CalendarPathError as exc:
            raise ValueError(str(exc)) from None

    @field_validator("skip_match", mode="before")
    @classmethod
    def _skip_match_terms(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be text")
        try:
            return normalize_skip_match(value)
        except CalendarPathError as exc:
            raise ValueError(str(exc)) from None

    @field_validator("resume_at")
    @classmethod
    def _resume_at_iso(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_next_run(value)

    @field_validator("parked_session_id")
    @classmethod
    def _parked_session(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    @field_validator("parked_started_at")
    @classmethod
    def _parked_started_iso(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_next_run(value)

    @field_validator("next_run")
    @classmethod
    def _next_run_iso(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_next_run(value)

    @field_validator("last_run")
    @classmethod
    def _last_run_iso(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_next_run(value)

    @field_validator("email_to")
    @classmethod
    def _one_address(cls, value: str | None) -> str | None:
        return normalize_email_address(value)

    @field_validator("last_summary", "last_delivery_error")
    @classmethod
    def _last_summary_is_safe(cls, value: str | None) -> str | None:
        return normalize_summary(value)

    @model_validator(mode="after")
    def _one_schedule(self) -> Job:
        """A job needs a schedule, unless it has already spent the one it had.

        ``advance_job`` clears a one-shot's ``next_run`` once it fires, so
        that Resume cannot re-run last week's instruction on the next tick.
        That leaves a row with neither field, which is the honest shape for
        a job with nothing left to do. Create is guarded separately by
        ``validate_draft``, which still demands exactly one of the two — so
        this only widens what may be *loaded*, never what may be made.
        """
        if self.cadence is None and self.next_run is None and self.last_run is None:
            raise ValueError(_NO_SCHEDULE)
        # The default delay depends on the count, so it cannot live on the
        # delay field alone. A count of 0 stores no delay: the number would
        # not be used, and a later edit that turns retries on names its own.
        delay = self.retry_delay
        if self.retries > 0 and delay is None:
            delay = DEFAULT_RETRY_DELAY_SECONDS
        elif self.retries == 0:
            delay = None
        if delay != self.retry_delay:
            self.retry_delay = delay
        if self.deliver_to == "email" and not self.email_to:
            raise ValueError(EMAIL_REQUIRED)
        return self


def reject_secrets(text: str, field: str) -> None:
    """No-op: logs and audit events redact secrets at output time instead of blocking prompts."""
    _ = (text, field)


def normalize_email_address(raw: str | None) -> str | None:
    """One address, or None when blank. Commas and display names are refused."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if not _EMAIL.fullmatch(text):
        raise ValueError("must be one email address")
    return text


def normalize_workspace(raw: str) -> str:
    """Absolute filesystem path, no credentials, not a URL."""
    text = raw.strip()
    if not text:
        raise JobValidationError("workspace is required")
    reject_secrets(text, "workspace")
    if "://" in text:
        raise JobValidationError("workspace must be a filesystem path")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise JobValidationError(
            f"must be a full folder path such as ~/Documents/project (got {raw.strip()!r})"
        )
    return os.path.normpath(str(path))


def normalize_cadence(raw: str) -> str:
    """Canonical cron (5 fields) or ``every N {minute|hour|day}[s]``."""
    text = " ".join(raw.split())
    if not text:
        raise JobValidationError("cadence is empty")
    interval = _INTERVAL.fullmatch(text)
    if interval is not None:
        count = int(interval.group(1))
        stem = _UNITS[interval.group(2).lower()]
        unit = stem if count == 1 else f"{stem}s"
        return f"every {count} {unit}"
    fields = text.split()
    if len(fields) == 5 and all(_CRON_FIELD.fullmatch(part) for part in fields):
        _check_cron_ranges(fields, text)
        return " ".join(fields)
    cron = expand_alias(text) or phrase_to_cron(text)
    if cron is not None:
        return cron
    raise JobValidationError(
        f"cadence not understood: {text!r}. "
        "Try 'weekdays at 7:45', 'every 2 hours', or cron like '45 7 * * 1-5'"
    )


def _check_cron_ranges(fields: list[str], text: str) -> None:
    for (name, low, high), field in zip(_CRON_BOUNDS, fields, strict=True):
        for part in field.split(","):
            base, _, step = part.partition("/")
            numbers = [] if base == "*" else [int(n) for n in base.split("-")]
            in_range = all(low <= n <= high for n in numbers)
            if not in_range or numbers != sorted(numbers) or step == "0":
                raise JobValidationError(
                    f"cadence has an impossible {name} in {text!r} "
                    f"(allowed {low}-{high}); cron is 'minute hour day month weekday'"
                )


def normalize_timezone(raw: str | None) -> str | None:
    """A known IANA zone name, or None for UTC. Blank means unset."""
    if raw is None or not raw.strip():
        return None
    name = raw.strip()
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        # Unknown names are ZoneInfoNotFoundError (a KeyError), malformed
        # keys like "../etc" are ValueError, a directory name like "America"
        # is an OSError. To the user they are all the same mistake.
        raise JobValidationError(f"timezone '{name}' is not a known IANA time zone") from None
    return name


def describe_validation_error(exc: ValidationError) -> str:
    """One human line for a pydantic failure: ``Workspace: …; Cadence: …``.

    The default rendering is a multi-line dump with a docs link, which the
    window shows verbatim. Each part is cut down to the message the
    validator wrote; a model-level error has no field and is the bare message.
    """
    parts: list[str] = []
    for error in exc.errors():
        message = error["msg"].removeprefix("Value error, ")
        field = str(error["loc"][0]) if error["loc"] else ""
        label = _FIELD_LABELS.get(field, field.replace("_", " ").capitalize())
        parts.append(f"{label}: {drop_field_name(message, field)}" if label else message)
    return "; ".join(parts)


def refused_job(exc: ValidationError) -> JobValidationError:
    """*exc* as the error a save reports: one line, and the words by field."""
    fields: dict[str, str] = {}
    for error in exc.errors():
        message = error["msg"].removeprefix("Value error, ")
        # A check across fields has no location; its words are about one all the same.
        field = str(error["loc"][0]) if error["loc"] else _WHOLE_JOB_FIELDS.get(message)
        if field is not None:
            fields.setdefault(field, sentence(drop_field_name(message, field)))
    return JobValidationError(describe_validation_error(exc), fields)


def drop_field_name(message: str, field: str) -> str:
    """Validators name their own field ("cadence not understood"); after the
    label that reads twice, so the repeat goes."""
    for name in (field, field.replace("_", " ")):
        if name and message.lower().startswith(name + " "):
            return message[len(name) + 1 :]
    return message


def normalize_summary(raw: str | None) -> str | None:
    """Redact and cap a run summary. The turn's own text, so not trusted.

    ``instruction`` *rejects* secret-shaped text because the user typed it
    and can retype it. A summary is model output arriving after the fact —
    refusing it would throw away the run record, so redact instead.

    Module level, not just a validator: ``model_copy`` does not re-validate,
    and the runner stamps the summary that way.
    """
    if raw is None:
        return None
    text = without_named_secrets(redact_secrets(raw)).strip()
    if len(text) > MAX_SUMMARY_CHARS:
        text = text[:MAX_SUMMARY_CHARS] + "…"
    return text or None


def local_next_run(raw: str | None, zone: str | None) -> str | None:
    """*raw* as a time in *zone* when it is a time with no offset of its own (TD-5534).

    Anything else comes back as it is: a time that has one, and text the
    checks that follow will refuse.
    """
    if not raw or not zone:
        return raw
    try:
        when = datetime.fromisoformat(raw.strip())
        return raw if when.tzinfo else when.replace(tzinfo=ZoneInfo(zone)).isoformat()
    except (KeyError, ValueError, OSError):
        return raw


def normalize_next_run(raw: str) -> str:
    """Timezone-aware ISO-8601. A naive value from an older file is UTC."""
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(text)
    except ValueError as exc:
        raise JobValidationError(
            "next_run must be a date and time, such as 2026-12-25 09:00"
        ) from exc
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.isoformat()


def refused_schedule(has_cadence: bool, has_next: bool) -> dict[str, str]:
    """Why a form without exactly one of the two is refused, by field."""
    if has_cadence and has_next:
        both = "Fill in Cadence or Next run, not both."
        return {"cadence": both, "next_run": both}
    return {} if has_cadence or has_next else {"cadence": "Fill in Cadence or Next run."}


def validate_draft(draft: JobDraft) -> Job:
    """Turn an editable draft into a Job. Does not persist."""
    refused: dict[str, str] = {}
    if not (draft.workspace and draft.workspace.strip()):
        refused["workspace"] = "Choose a folder."
    if not (draft.instruction and draft.instruction.strip()):
        refused["instruction"] = "Write what the job should do."
    if draft.deliver_to is None:
        refused["deliver_to"] = "Choose where to send the result."
    has_cadence = bool(draft.cadence and draft.cadence.strip())
    has_next = bool(draft.next_run and draft.next_run.strip())
    refused |= refused_schedule(has_cadence, has_next)
    if has_cadence and has_next:
        raise JobValidationError("provide cadence or next_run, not both", refused)
    if refused:
        named = ["cadence or next_run" if name == "cadence" else name for name in refused]
        raise JobValidationError("missing " + ", ".join(named), refused)
    try:
        return Job(
            id=draft.id or str(uuid.uuid4()),
            workspace=draft.workspace or "",
            instruction=draft.instruction or "",
            cadence=draft.cadence,
            next_run=local_next_run(draft.next_run, draft.timezone),
            deliver_to=draft.deliver_to or "window",
            email_to=draft.email_to,
            paused=draft.paused,
            timezone=draft.timezone,
            preset=draft.preset,
            # The field is the stored kind. The validator still accepts "",
            # "Native", and a bad string, and turns the last into the error.
            engine=cast(Literal["native", "grok"] | None, draft.engine),
            # Same as engine: the annotation is seconds, the validator
            # accepts the phrase and a blank.
            grace=cast(int | None, draft.grace),
            retries=0 if draft.retries is None else draft.retries,
            retry_delay=cast(int | None, draft.retry_delay),
            max_run=cast(int | None, draft.max_run),
            then=draft.then,
            skip_calendar=draft.skip_calendar,
            skip_match=draft.skip_match,
        )
    except ValidationError as exc:
        raise refused_job(exc) from exc
