"""A phone on the computer's Tailscale address: how it gets in, and what it may do there."""

import asyncio
from typing import Any

from wholejobs import (
    WOKEN,
    Job,
    Message,
    Way,
    Window,
    box,
    call,
    ending,
    equal,
    holds,
    job,
    lacks,
    say,
    todo,
    true,
)

PHONE = "the phone"
HERE = "127.0.0.1"
LEAVE = "approval_switches"
#: Shaped like a key, and none; in two parts, so that nobody's search for lost keys finds it.
KEY = "sk-or-" + "v1-" + "31ce42df53e064f1" * 4

_CHAT = {"session_id": "a chat"}
_SECRET = {"server_id": "a", "target": "env", "name": "A"}
#: What only the computer itself may send: each kind with the least a message of it needs. A phone
#: that sends it is told so before anything else about it is looked at.
ONLY_HERE: dict[str, dict[str, Any]] = {
    # What gives rights, and what lets others in.
    "set_phone_permission": {"capability": "approval_switches", "enabled": True},
    "set_device_trust": {"device_id": "a", "full_trust": True},
    "start_pairing": {},
    "add_machine": {"host": "100.64.1.2", "port": 1, "code": "ABCD2345"},
    "remove_machine": {"machine": "mch_a"},
    "reconnect_machine": {"machine": "mch_a"},
    # What a project's own files may do here.
    "trust_workspace_config": {**_CHAT, "sha256": "0" * 64, "trust": True},
    "decide_folder_trust": {**_CHAT, "trust": True},
    "revoke_folder_trust": {"folder": "/a"},
    "steering_accept": {**_CHAT, "proposal_id": "a"},
    "steering_edit": {**_CHAT, "proposal_id": "a", "content": "a"},
    # Every setting there is, and what the computer keeps for itself.
    "get_config_editor": {},
    "set_config_value": {"path": ["session"], "value": 1},
    "reset_config_value": {"path": ["session"]},
    "restore_last_good_config": {},
    "delete_preset": {"name": "stand-in"},
    "scan_local_servers": {},
    "get_audit_rows": {},
    "export_audit": {},
    "plan_support_bundle": {},
    "save_support_bundle": {"plan_id": "a"},
    "browser_logins_list": {},
    "browser_logins_import": {"path": "/a"},
    "browser_login_remove": {"site": "a", "username": "a"},
    "browser_import_file_delete": {"path": "/a"},
    "plan_data_backup": {},
    "continue_with_backup": {},
    # Nothing on a phone could start the engine again, or see who stands at the computer.
    "drain": {},
    "shutdown": {},
    "set_cu_kill": {"killed": False},
}
#: What a phone may send with the person's leave only.
WITH_LEAVE: dict[str, dict[str, Any]] = {
    "set_mcp_server": {"id": "a", "transport": "stdio", "command": ["a"]},
    "delete_mcp_server": {"id": "a"},
    "set_mcp_secret": {**_SECRET, "value": "a"},
    "delete_mcp_secret": _SECRET,
    "preview_mcp_import": {"text": "{}"},
    "import_mcp_servers": {"text": "{}", "servers": [{"source_name": "a", "id": "a"}]},
    "set_skip_all_approvals": {"enabled": True},
    "add_model": {"label": "a", "base_url": "http://127.0.0.1:4141/v1", "slug": "a"},
    "set_api_key": {"api_key": "a"},
    "set_credential": {"name": "a", "credential": "a"},
    "set_tier_credential": {"preset": "stand-in", "tier": "brain"},
    "set_cu_policy": {"enabled": True, "mode": "background", "unhide_on_finish": True},
    "set_cu_indicators": {"glow": False, "agent_cursor": True, "show_on_real_display": True},
    "start_autonomy": {"workspace_path": "/a"},
    "run_job": {"job_id": "a"},
    "restore_job": {"job_id": "a"},
    "save_job": {"instruction": "a"},
}


async def _pair(j: Job, code: Message, **more: str) -> Window:
    """A phone that sends the code it read from the window; it has a key, or its line is cut."""
    phone = await j.line(Way(host=code["host"], port=code["port"]))
    await phone.send("pair", **{"code": code["code"], "device_name": PHONE, "version": 1, **more})
    told = await phone.wait("pair_ok", "error")
    phone.way.token = told.get("token")
    await phone.closed()
    return phone


async def _refused(phone: Window) -> str:
    """How the engine turns this phone away when it comes with the key it has."""
    await phone.connect()
    await phone.send("hello", token=phone.way.token, version=1)
    code, why = await phone.closed()
    equal((code, phone.messages[-1]["code"]), (1008, why), "how the line was cut")
    return why


async def _hears(window: Window, states: int) -> None:
    """Until this window was sent the settings so many times."""
    await window.until(lambda: len(window.all("setup_state")) >= states or None, "the settings")


async def _shows(window: Window, *devices: tuple[str, bool]) -> Message:
    """Until the settings show these phones: the name of each, and whether it is connected.

    The computer's windows are told by themselves when a phone comes or goes.
    """

    def fits(state: Message) -> bool:
        return [(d["name"], d["connected"]) for d in state["remote_devices"]] == list(devices)

    return await window.wait("setup_state", fits=fits)


def _no_more_than_a_phone_gets(phone: Window) -> None:
    """Of the computer's settings: who else is let in, and at which address, is not for a phone."""
    for state in phone.all("setup_state"):
        for private in ("remote_devices", "remote_bind", box.PHONE_ADDRESS):
            lacks(str(state), private, "the settings a phone was sent")


@job(
    "A phone gets in only with the code on the computer's screen, and stays in until removed.",
    may_swap=WOKEN,
)
async def phone_is_paired_and_removed(j: Job) -> None:
    j.model.will(say("Hello, phone."), say("Hello again."))
    window = await j.open_chat()
    # Until the person asks for a phone's code nobody can reach the app from outside.
    try:
        await asyncio.open_connection(box.PHONE_ADDRESS, j.engine.port)
    except OSError:
        pass
    else:
        true(False, "the port is open on the Tailscale address before a phone was asked for")

    first = await window.ask("start_pairing", "pairing_code")
    holds(first["link"], f"c={first['code']}", "the link behind the picture")
    code = await window.ask("start_pairing", "pairing_code")
    old = await _pair(j, first)
    equal(old.messages[-1]["code"], "pair_failed", "the answer to a code that was replaced")
    phone = await _pair(j, code)
    equal(phone.over, "closed with 1000", "how the pairing ended for the phone")
    told = await window.wait("pairing_completed")
    equal(told["device"]["name"], PHONE, "the name the computer is told")
    again = await _pair(j, code)
    equal(again.messages[-1]["code"], "pair_failed", "the answer to a code that was used before")

    # The key on this computer's disk opens nothing from outside; the phone's own does.
    burglar = await j.line(Way(host=code["host"], port=code["port"], token=j.engine.token))
    await burglar.send("hello", token=j.engine.token, version=1)
    equal(await burglar.closed(), (1008, "auth_failed"), "the window's token from outside")
    await phone.connect()
    await phone.greet()
    await _shows(window, (PHONE, True))
    await phone.show(window.chat)
    await phone.say("Hello from the phone.")
    equal(phone.answer(), "Hello, phone.", "the answer on the phone")
    await window.sees("Hello, phone.")
    _no_more_than_a_phone_gets(phone)
    key = str(phone.way.token)
    for path in j.data.rglob("*"):
        true(not path.is_file() or key.encode() not in path.read_bytes(), f"{path} has the key")

    # The computer is started anew. Its port is taken by another program, and the list of phones
    # cannot be read: the phone is told to try again, and not that its key is worth nothing.
    await j.engine.end()
    await phone.closed()
    devices = j.data / "remote-devices.yaml"
    devices.chmod(0)
    async with await asyncio.start_server(lambda _, writer: writer.close(), HERE, code["port"]):
        await j.start_again(window)
    phone.way.port = port = j.engine.port
    true(port != code["port"], "the engine is on a port that was taken")
    equal(await _refused(phone), "devices_unavailable", "the key while the list cannot be read")
    devices.chmod(0o600)
    await phone.come_back()
    await phone.leave()
    # And once more: from now on this is the port. Then the phone is paired a second time.
    await j.engine.end()
    await window.closed()
    await j.start_again(window)
    equal(j.engine.port, port, "the port after a restart")
    await window.show(window.chat, window.last_seq() + 1)
    await phone.come_back()
    await _shows(window, (PHONE, True))
    await phone.say("And after a restart?")
    equal(phone.answer(), "Hello again.", "the answer on the phone after a restart")
    await phone.leave()
    await _shows(window, (PHONE, False))
    new = await _pair(j, await window.ask("start_pairing", "pairing_code"), replaces=key)
    paired = await window.wait("pairing_completed")
    equal(await _refused(phone), "auth_failed", "the key that was replaced")
    await new.connect()
    await new.greet()
    # One entry for the one phone, though it was paired twice.
    await _shows(window, (PHONE, True))
    await window.send("remove_remote_device", device_id=paired["device"]["id"])
    await _shows(window)
    equal(await new.closed(), (1008, "device removed"), "how the removed phone's line ended")
    equal(await _refused(new), "auth_failed", "the key of the removed phone")

    # Five wrong codes and the right one is worth nothing any more.
    code = await window.ask("start_pairing", "pairing_code")
    wrong = Message({**code, "code": "ZZZZZZZZ"})
    ends = [(await _pair(j, wrong)).messages[-1]["code"] for _ in range(5)]
    ends.append((await _pair(j, code)).messages[-1]["code"])
    equal(ends[0], "pair_failed", "the answer to a wrong code")
    equal(ends[-1], "pair_locked", "the answer to the right code after five wrong ones")

    # From the time before each phone had a key: one for all, in a file. It gives no phone's leave,
    # and a new one can be made for it.
    shared = j.data / "remote-token"
    old = await j.line(Way(host=code["host"], port=code["port"], token=shared.read_text().strip()))
    await old.greet()
    await old.send("set_skip_all_approvals", enabled=True)
    equal((await old.wait("error"))["code"], "phone_permission_off", "the leave of a shared key")
    await window.ask("rotate_remote_token", "setup_state")
    equal((await old.closed())[0], 1001, "how the line with the shared key ended")
    equal(await _refused(old), "auth_failed", "the shared key that was replaced")
    old.way.token = shared.read_text().strip()
    await old.connect()
    await old.greet()

    # Switched off, the address is closed and the phones' keys stay as they are.
    await window.ask(
        "set_remote_attach",
        "setup_state",
        lambda m: m["remote_attach_enabled"] is False,
        enabled=False,
    )
    try:
        await asyncio.open_connection(code["host"], code["port"])
    except OSError:
        pass
    else:
        true(False, "the port is still open on the Tailscale address after it was switched off")
    equal((await old.closed())[0], 1001, "how the phones' lines ended")
    true(not shared.exists(), "the shared key is still there after it was switched off")


@job("A phone may do what it was allowed to and no more, and the computer is told what it changed.")
async def phone_may_do_what_it_was_allowed(j: Job) -> None:
    j.put("plan.txt", "a plan\n")
    j.put("AGENTS.md", f"The door code is {KEY}.\n")
    check = "diff plan.txt copy.txt"
    j.model.will(
        todo(("Copy it", "in_progress"), goal="A copy of the plan"),
        call("shell", command="cp plan.txt copy.txt"),
        call("shell", command=check, asked="exit code: 0"),
        *ending("Copy it", check, "It is copy.txt."),
    )
    window = await j.open_chat()
    other = await j.window()
    phone = await j.phone(window)
    await phone.show(window.chat)
    for each in (window, other):
        await _shows(each, ("Phone", True))
    # Whether the project's own words may be read to the model is decided here, so the text
    # stands here as it is. A phone gets it without the key, unless it is as good as the window.
    (card,) = window.all("folder_trust_local")
    holds(card["files"][0]["text"], KEY, "the project's own words on the computer")
    holds(str(phone.messages), "The door code is [REDACTED].", "the project's own words")
    lacks(str(phone.messages), KEY, "what the phone was sent")

    grant: dict[str, Any] = {"capability": LEAVE, "enabled": True}
    (device,) = (await window.ask("get_setup_state", "setup_state"))["remote_devices"]

    async def refused(kind: str, code: str, /, by: Window = phone, **fields: Any) -> None:
        await by.send(kind, **fields)
        told = await by.wait("error")
        equal(told["code"], code, f"the answer to {kind} from a phone")

    async def allow(on: bool) -> None:
        """The computer gives the phone its leave, or takes it back, and the phone hears it."""
        await window.ask("set_phone_permission", "setup_state", **{**grant, "enabled": on})
        await phone.wait(
            "setup_state", fits=lambda m: m["phone_permissions"][LEAVE]["enabled"] is on
        )

    async def trust(on: bool) -> None:
        """The same with full trust."""
        fields = {"device_id": device["id"], "full_trust": on}
        await window.ask("set_device_trust", "setup_state", **fields)
        await phone.wait("setup_state", this_device_full_trust=on)

    async def skip_all(on: bool) -> None:
        await phone.ask("set_skip_all_approvals", "setup_state", enabled=on)

    # What belongs to this computer alone; and what needs leave, but for what makes things stricter.
    for kind, fields in ONLY_HERE.items():
        await refused(kind, "loopback_only", **fields)
    for kind, fields in WITH_LEAVE.items():
        await refused(kind, "phone_permission_off", **fields)
    # Nor may it say beforehand what a turn needs no approval for.
    turn: dict[str, Any] = {"session_id": window.chat, "content": "Copy it"}
    rules = {"allow": [{"tool": "shell"}]}
    await refused("user_message", "loopback_only", run_permissions=rules, **turn)
    await skip_all(False)
    await allow(True)
    await skip_all(True)
    for each in (window, other):
        told = await each.wait("phone_change")
        equal(
            (told["device_name"], told["capability"]),
            ("Phone", LEAVE),
            "what the computer is told of the phone's change",
        )
    await skip_all(False)
    # Taken back it counts from the next message on.
    await allow(False)
    await refused("set_skip_all_approvals", "phone_permission_off", enabled=True)

    # A turn from the phone: the card is on both screens, and one answer closes it on both.
    await phone.write("Copy the plan.")
    card = await phone.wait("approval_request")
    await window.wait("approval_request", tool_call_id=card["tool_call_id"])
    await phone.approve(card)
    await phone.end(approving=True)
    await window.end()
    equal(j.read("copy.txt"), "a plan\n", "the copy")

    # A program on this computer that comes with the phone's key is the phone, and not the window.
    before = {each: len(each.all("setup_state")) for each in (window, other)}
    inside = await j.line(Way(token=phone.way.token))
    await inside.greet()
    await refused("get_config_editor", "loopback_only", by=inside)
    await inside.leave()
    for each, had in before.items():
        await _hears(each, had + 2)  # that it came, and that it went

    # Full trust makes it the window's equal, but for giving rights to others.
    await trust(True)
    await phone.ask("get_config_editor", "config_editor")
    true(
        (await phone.ask("get_setup_state", "setup_state"))["this_device_full_trust"],
        "the phone is not told that it has full trust",
    )
    await phone.show(window.chat)
    card = await phone.wait("folder_trust_local")
    holds(card["files"][0]["text"], KEY, "the project's own words on its screen")
    await refused("set_phone_permission", "loopback_only", **grant)
    await trust(False)
    await refused("get_config_editor", "loopback_only")

    # It may forget itself, and nobody else.
    second = await j.phone(window, "Tablet")
    await _shows(window, ("Phone", True), ("Tablet", True))
    await refused("remove_remote_device", "loopback_only", by=second, device_id=device["id"])
    await phone.send("remove_remote_device", device_id=device["id"])
    equal(await phone.closed(), (1008, "device removed"), "how its line ended")
    kinds = [m["type"] for m in phone.messages if m["type"] != "ping"]
    equal(kinds[-1], "setup_state", "the last thing it was told")
    await _shows(window, ("Tablet", True))

    # Another computer sees the chats and may work in them. It gets no settings, asked for or not.
    far = await _pair(j, await window.ask("start_pairing", "pairing_code"), kind="machine")
    await far.connect()
    await far.send("hello", token=far.way.token, version=1, features=["bridge", "replay_done"])
    await far.wait("hello_ack")
    (row,) = (await far.ask("list_sessions", "session_list"))["sessions"]
    equal(row["session_id"], window.chat, "the chats another computer sees")
    await far.show(window.chat)
    holds(far.answer(), "It is copy.txt.", "the answer on another computer")
    await refused("get_setup_state", "not_allowed", by=far)
    await refused("set_skip_all_approvals", "not_allowed", by=far, enabled=True)
    await refused("get_config_editor", "loopback_only", by=far)
    await window.ask("set_skip_all_approvals", "setup_state", enabled=True)
    await second.wait("setup_state", skip_all_approvals=True)
    await far.ask("list_sessions", "session_list")
    equal(far.all("setup_state"), [], "the settings another computer was sent")
    for each in (phone, second):
        _no_more_than_a_phone_gets(each)
    # Only an address of the person's own networks is taken for the phones.
    for bind in ("8.8.8.8", "0.0.0.0"):
        path = {"path": ["remote", "bind"]}
        told = await window.ask("set_config_value", "config_value_rejected", value=bind, **path)
        holds(told["message"], bind, "why the address is refused")
