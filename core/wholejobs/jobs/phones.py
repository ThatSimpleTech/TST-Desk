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


async def _shows(window: Window, *devices: tuple[str, bool]) -> Message:
    """Until the settings show these phones: the name of each, and whether it is connected.

    The computer's windows are told by themselves when a phone comes or goes.
    """

    def fits(state: Message) -> bool:
        return [(d["name"], d["connected"]) for d in state["remote_devices"]] == list(devices)

    return await window.wait("setup_state", fits=fits)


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
    state = str(phone.all("setup_state")[-1])
    for private in ("remote_devices", "remote_bind", code["host"]):
        lacks(state, private, "the settings a phone is shown")
    key = str(phone.way.token)
    for path in j.data.rglob("*"):
        true(not path.is_file() or key.encode() not in path.read_bytes(), f"{path} has the key")

    # The computer is started anew: same address, same key. Then the phone is paired once more.
    await j.engine.end()
    await phone.closed()
    await j.start_again(window)
    equal(j.engine.port, code["port"], "the port after a restart")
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

    # Switched off, the address is closed and the phones' keys stay as they are.
    await window.ask("set_remote_attach", "setup_state", enabled=False)
    try:
        await asyncio.open_connection(code["host"], code["port"])
    except OSError:
        pass
    else:
        true(False, "the port is still open on the Tailscale address after it was switched off")


@job("A phone may do what it was allowed to and no more, and the computer is told what it changed.")
async def phone_may_do_what_it_was_allowed(j: Job) -> None:
    j.put("plan.txt", "a plan\n")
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

    async def refused(kind: str, code: str, by: Window = phone, **fields: Any) -> None:
        await by.send(kind, **fields)
        told = await by.wait("error")
        equal(told["code"], code, f"the answer to {kind} from a phone")

    async def skip_all(on: bool) -> None:
        await phone.ask("set_skip_all_approvals", "setup_state", enabled=on)

    # What gives rights, and what belongs to this computer alone.
    acts: tuple[tuple[str, dict[str, Any]], ...] = (
        ("set_phone_permission", {"capability": "approval_switches", "enabled": True}),
        ("get_config_editor", {}),
        ("get_audit_rows", {}),
        ("start_pairing", {}),
        ("set_cu_kill", {"killed": False}),
        ("shutdown", {}),
    )
    for kind, fields in acts:
        await refused(kind, "loopback_only", **fields)
    # With leave only, but for what makes things stricter.
    await refused("set_skip_all_approvals", "phone_permission_off", enabled=True)
    await skip_all(False)
    grant: dict[str, Any] = {"capability": "approval_switches", "enabled": True}
    state = await window.ask("set_phone_permission", "setup_state", **grant)
    true(state["phone_permissions"]["approval_switches"]["enabled"], "the switch is not on")
    await skip_all(True)
    for each in (window, other):
        told = await each.wait("phone_change")
        equal(
            (told["device_name"], told["capability"]),
            ("Phone", "approval_switches"),
            "what the computer is told of the phone's change",
        )
    await skip_all(False)
    # Taken back it counts from the next message on.
    await window.ask("set_phone_permission", "setup_state", **{**grant, "enabled": False})
    await refused("set_skip_all_approvals", "phone_permission_off", enabled=True)

    # A turn from the phone: the card is on both screens, and one answer closes it on both.
    await phone.write("Copy the plan.")
    card = await phone.wait("approval_request")
    await window.wait("approval_request", tool_call_id=card["tool_call_id"])
    await phone.approve(card)
    await phone.end(approving=True)
    await window.end()
    equal(j.read("copy.txt"), "a plan\n", "the copy")

    # Full trust makes it the window's equal, but for giving rights to others.
    (device,) = (await window.ask("get_setup_state", "setup_state"))["remote_devices"]
    await window.ask("set_device_trust", "setup_state", device_id=device["id"], full_trust=True)
    await phone.ask("get_config_editor", "config_editor")
    true(
        (await phone.ask("get_setup_state", "setup_state"))["this_device_full_trust"],
        "the phone is not told that it has full trust",
    )
    await refused("set_phone_permission", "loopback_only", **grant)
    await window.ask("set_device_trust", "setup_state", device_id=device["id"], full_trust=False)
    await refused("get_config_editor", "loopback_only")

    # It may forget itself, and nobody else.
    second = await j.phone(window, "Tablet")
    await _shows(window, ("Phone", True), ("Tablet", True))
    await refused("remove_remote_device", "loopback_only", by=second, device_id=device["id"])
    await phone.ask("remove_remote_device", "setup_state", device_id=device["id"])
    equal(await phone.closed(), (1008, "device removed"), "how its line ended")
    await _shows(window, ("Tablet", True))
