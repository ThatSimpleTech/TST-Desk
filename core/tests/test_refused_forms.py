"""A refused form says which field is wrong, in plain words (TD-5537).

The window keeps what was typed and puts these words beside the field. That
needs two things from the engine: which message a refusal answers
(``in_reply_to``), and the reason by field name (``fields``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_mcp_secrets import MemoryKeychain, memory_keychain  # noqa: F401
from tstd.config import cached_config, ensure_user_config
from tstd.daemon import Daemon
from tstd.keychain import KeychainError


@pytest.fixture
def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Daemon:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    cached_config.cache_clear()
    built = Daemon(data_dir=tmp_path / "data")
    built.config_path = ensure_user_config(tmp_path / "config.yaml")
    return built


async def _refused(daemon: Daemon, payload: dict[str, Any]) -> dict[str, Any]:
    raw = await daemon._handle_message(json.dumps(payload), None)
    assert raw is not None
    reply: dict[str, Any] = json.loads(raw)
    assert reply["type"] == "error", reply
    assert reply["in_reply_to"] == payload["type"]
    return reply


def _mcp(**over: Any) -> dict[str, Any]:
    server = {"id": "notes", "transport": "http", "command": [], "url": "http://127.0.0.1:1/mcp"}
    return {"type": "set_mcp_server", **server, **over}


def _job(**over: Any) -> dict[str, Any]:
    return {"type": "save_job", "instruction": "water", "deliver_to": "window", **over}


@pytest.mark.parametrize(
    ("payload", "fields"),
    [
        (
            _mcp(id="My Notes"),
            {
                "id": 'The id "My Notes" can\'t be used. Use lowercase letters, numbers and '
                "dashes, starting with a letter, such as my-notes."
            },
        ),
        (
            _mcp(url="notes.local"),
            {
                "url": "The URL must start with http:// or https://, such as http://127.0.0.1:3000/mcp."
            },
        ),
        (
            _mcp(url="https://notes.example.com/mcp"),
            {
                "url": "This URL is on another computer. Use Import to add it, or set "
                "allow_remote: true for it in config.yaml."
            },
        ),
        (
            {"type": "set_credential", "name": "Lab", "base_url": "lab.example.com"},
            {"base_url": "The host must be a web address, such as http://127.0.0.1:8000/v1."},
        ),
        ({"type": "set_credential", "name": "  "}, {"name": "The name can't be blank."}),
        (
            {"type": "set_credential", "name": "x" * 41},
            {"name": "Use at most 40 characters."},
        ),
        (
            {"type": "set_email_notify", "host": "smtp.example.com", "port": 70000},
            {"port": "Must be 65535 or less."},
        ),
        (
            {"type": "set_email_notify", "host": "smtp.example.com", "port": "abc"},
            {"port": "Must be a whole number."},
        ),
    ],
)
async def test_a_settings_form_names_its_field(
    daemon: Daemon, payload: dict[str, Any], fields: dict[str, str]
) -> None:
    reply = await _refused(daemon, payload)
    assert reply["code"] == "bad_request"
    assert reply["fields"] == fields


async def test_a_key_that_cannot_be_kept_is_about_the_key(daemon: Daemon) -> None:
    reply = await _refused(daemon, {"type": "set_api_key", "name": "Lab", "api_key": "sk-lab-1 "})
    assert reply["code"] == "key_store_failed"
    assert reply["fields"] == {
        "api_key": "There is a space at the end, at position 9. Remove it and save again."
    }


async def test_a_keychain_that_fails_is_nobodys_field(
    daemon: Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key is fine: the words are for the form, not under the key."""

    async def broken(_key: str, _id: str = "") -> None:
        raise KeychainError("the keychain did not answer")

    monkeypatch.setattr("tstd.daemon.store_api_key", broken)
    reply = await _refused(daemon, {"type": "set_api_key", "name": "Lab", "api_key": "sk-lab-1"})
    assert "fields" not in reply
    assert "the keychain did not answer" in reply["message"]


async def test_an_mcp_value_names_the_name_or_the_value(daemon: Daemon) -> None:
    ok = await daemon._handle_message(json.dumps(_mcp()), None)
    assert ok is not None and json.loads(ok)["type"] == "setup_state"
    secret = {"type": "set_mcp_secret", "server_id": "notes", "target": "header"}
    bad_name = await _refused(daemon, {**secret, "name": "a b", "value": "tok-123456789"})
    assert list(bad_name["fields"]) == ["name"]
    bad_value = await _refused(daemon, {**secret, "name": "Authorization", "value": "short"})
    assert list(bad_value["fields"]) == ["value"]
    assert "must be at least" in bad_value["fields"]["value"]


async def test_a_refused_window_size_and_slug(daemon: Daemon) -> None:
    preset = next(iter(daemon.config.presets))
    where = {"preset": preset, "tier": "brain"}
    small = await _refused(
        daemon, {"type": "set_tier_context_window", **where, "context_window": 2048}
    )
    assert small["fields"] == {"context_window": small["message"]}
    assert "too little room" in small["message"]
    tiny = await _refused(daemon, {"type": "set_tier_context_window", **where, "context_window": 5})
    assert tiny["fields"] == {"context_window": "Must be 1024 or more."}
    blank = await _refused(daemon, {"type": "set_tier_slug", **where, "slug": "  "})
    assert list(blank["fields"]) == ["slug"]


async def test_a_refused_form_never_repeats_what_was_typed(daemon: Daemon) -> None:
    """The input may be a password: the words are about it and never quote it."""
    reply = await _refused(
        daemon, {"type": "set_email_notify", "host": "h", "port": 25, "password": ["hunter2pass"]}
    )
    assert "hunter2pass" not in json.dumps(reply)
    assert list(reply["fields"]) == ["password"]


@pytest.mark.parametrize(
    ("over", "fields"),
    [
        (
            {"next_run": "tomorrow-ish"},
            {"next_run": "Must be a date and time, such as 2026-12-25 09:00"},
        ),
        (
            {"cadence": "every 1 hour", "next_run": "2030-01-01T09:00"},
            {
                "cadence": "Fill in Cadence or Next run, not both.",
                "next_run": "Fill in Cadence or Next run, not both.",
            },
        ),
        ({}, {"cadence": "Fill in Cadence or Next run."}),
        (
            {"instruction": " ", "workspace": "", "cadence": "every 1 hour"},
            {"workspace": "Choose a folder.", "instruction": "Write what the job should do."},
        ),
        ({"cadence": "every blue moon"}, {"cadence": "Not understood: "}),
        ({"cadence": "every 1 hour", "workspace": "/no/such/folder"}, {"workspace": "Folder not"}),
        ({"cadence": "every 1 hour", "preset": "nope"}, {"preset": "'nope' is not in the catalog"}),
        ({"cadence": "every 1 hour", "then": "missing"}, {"then": "No job 'missing'"}),
        (
            {"cadence": "every 1 hour", "deliver_to": "email", "email_to": "nobody"},
            {"email_to": "Must be one email address"},
        ),
        (
            {"cadence": "every 1 hour", "deliver_to": "email"},
            {"email_to": "Email address is required"},
        ),
        ({"cadence": "every 1 hour", "skip_calendar": "/no.ics"}, {"skip_calendar": ""}),
    ],
)
async def test_a_job_names_its_fields(
    daemon: Daemon, tmp_path: Path, over: dict[str, Any], fields: dict[str, str]
) -> None:
    reply = await _refused(daemon, _job(**{"workspace": str(tmp_path), **over}))
    assert reply["code"] == "job_invalid"
    assert list(reply["fields"]) == list(fields)
    for name, words in fields.items():
        assert reply["fields"][name].startswith(words)
    # One line for a window that shows no fields: every reason is in it.
    assert "ISO" not in reply["message"]


async def test_a_job_edit_and_a_template_name_theirs(daemon: Daemon, tmp_path: Path) -> None:
    saved = await daemon._handle_message(
        json.dumps(_job(workspace=str(tmp_path), cadence="every 1 hour")), None
    )
    assert saved is not None
    job_id = json.loads(saved)["jobs"][0]["id"]
    edit = {"type": "save_job", "id": job_id}
    gone = await _refused(daemon, {**edit, "cadence": "", "next_run": ""})
    assert list(gone["fields"]) == ["cadence"]
    moved = await _refused(daemon, {**edit, "workspace": "/no/such/folder"})
    assert list(moved["fields"]) == ["workspace"]
    late = await _refused(daemon, {**edit, "cadence": "", "next_run": "soon"})
    assert list(late["fields"]) == ["next_run"]

    template = {"type": "save_job_template", "instruction": "x", "deliver_to": "window"}
    unnamed = await _refused(daemon, {**template, "name": " ", "cadence": "every 1 hour"})
    assert unnamed["fields"] == {"name": "Give the template a name."}
    odd = await _refused(daemon, {**template, "name": "Mail", "cadence": "every blue moon"})
    assert list(odd["fields"]) == ["cadence"]
    pinned = await _refused(
        daemon, {**template, "name": "Mail", "cadence": "every 1 hour", "preset": "nope"}
    )
    assert list(pinned["fields"]) == ["preset"]


async def test_a_saved_form_is_named_and_a_push_is_not(daemon: Daemon) -> None:
    """A key that replaces a stored one looks stored in any ``setup_state``."""

    async def answer(payload: dict[str, Any]) -> dict[str, Any]:
        raw = await daemon._handle_message(json.dumps(payload), None)
        assert raw is not None
        reply: dict[str, Any] = json.loads(raw)
        assert reply["type"] == "setup_state", reply
        return reply

    other = next(n for n in daemon.config.presets if n != daemon.config.active_preset)
    for form in (
        _mcp(),
        {"type": "set_voice", "enabled": True},
        {"type": "set_engine", "kind": "native"},
        {"type": "switch_preset", "name": other, "make_default": True},
    ):
        assert (await answer(form))["in_reply_to"] == form["type"]
    assert (await answer({"type": "get_setup_state"}))["in_reply_to"] is None
    assert (await daemon._setup_state_event()).in_reply_to is None


async def test_a_saved_job_is_named_and_a_run_that_starts_is_not(
    daemon: Daemon, tmp_path: Path
) -> None:
    job = _job(workspace=str(tmp_path), cadence="every 1 hour")
    raw = await daemon._handle_message(json.dumps(job), None)
    assert raw is not None
    made = json.loads(raw)
    assert made["saved"] == made["jobs"][0]["id"]
    edit = {"type": "save_job", "id": made["saved"], "instruction": "water twice"}
    raw = await daemon._handle_message(json.dumps(edit), None)
    assert raw is not None and json.loads(raw)["saved"] == made["saved"]
    raw = await daemon._handle_message(json.dumps({"type": "list_jobs"}), None)
    assert raw is not None and json.loads(raw)["saved"] is None
    assert json.loads(await daemon._job_list_event())["saved"] is None


async def test_a_refused_new_chat_says_what_it_answers(
    daemon: Daemon, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window gives the message box back to the chat in view on it (TD-5527)."""
    refused = await _refused(daemon, {"type": "new_session", "session_id": "gone"})
    assert refused["code"] == "session_not_found"
    anchor = await daemon.session_registry.create(str(tmp_path))
    new_chat = {"type": "new_session", "session_id": anchor.id}
    assert (await _refused(daemon, {**new_chat, "preset": "nope"}))["code"] == "unknown_preset"

    async def outside(*_: object) -> str:
        return "This folder is outside the ones this computer's policy allows."

    monkeypatch.setattr("tstd.daemon.managed_guard.folder_refusal", outside)
    assert (await _refused(daemon, new_chat))["code"] == "managed_by_policy"


async def test_a_folder_that_cannot_be_opened_says_what_it_answers(
    daemon: Daemon, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What was typed for the folder's chat goes back to the one in view (TD-5547)."""
    gone = {"type": "open_workspace", "path": str(tmp_path / "gone")}
    assert (await _refused(daemon, gone))["code"] == "workspace_not_found"
    here = {"type": "open_workspace", "path": str(tmp_path)}
    assert (await _refused(daemon, {**here, "preset": "nope"}))["code"] == "unknown_preset"

    async def outside(*_: object) -> str:
        return "This folder is outside the ones this computer's policy allows."

    monkeypatch.setattr("tstd.daemon.managed_guard.folder_refusal", outside)
    assert (await _refused(daemon, here))["code"] == "managed_by_policy"


async def test_the_window_that_added_a_model_or_a_server_knows_its_answer(
    daemon: Daemon,
    memory_keychain: MemoryKeychain,  # noqa: F811
) -> None:
    """Both forms close on a ``setup_state`` that names them, and on no other (TD-5605)."""
    server = {"mcpServers": {"notes": {"command": "notes-server", "args": []}}}
    chosen = [{"source_name": "notes", "id": "notes"}]
    where = {"base_url": "http://127.0.0.1:9/v1", "slug": "m"}
    for form in (
        {"type": "import_mcp_servers", "text": json.dumps(server), "servers": chosen},
        {"type": "add_model", "label": "Mine", "description": "", **where},
    ):
        raw = await daemon._handle_message(json.dumps(form), None)
        assert raw is not None
        reply = json.loads(raw)
        assert (reply["type"], reply["in_reply_to"]) == ("setup_state", form["type"])
