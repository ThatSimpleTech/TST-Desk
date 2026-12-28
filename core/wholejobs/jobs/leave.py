"""What a phone may do with the person's leave: until when, and what no leave opens."""

import time
from datetime import datetime

from wholejobs import KEY, Job, equal, job, true

#: Shaped like a key, and none; in two parts, so that nobody's search for lost keys finds it.
SECOND_KEY = "sk-or-" + "v1-" + "4d5c6b7a8f9e0d1c" * 4
LEAVE = "models_and_keys"


@job("A leave given to a phone for a time ends by itself, and the computer is told that it did.")
async def leave_for_a_time_ends(j: Job) -> None:
    window = await j.window()
    other = await j.window()
    phone = await j.phone(window)

    async def give(seconds: int) -> float:
        """The leave for so long; the time at which the window shows it to end."""
        fields = {"capability": "approval_switches", "enabled": True}
        state = await window.ask(
            "set_phone_permission", "setup_state", expires_in_seconds=seconds, **fields
        )
        shown = state["phone_permissions"]["approval_switches"]
        true(shown["enabled"], "the window does not show the leave it has just given")
        return datetime.fromisoformat(shown["expires_at"]).timestamp()

    ends = await give(3600)
    equal(round((ends - time.time()) / 60), 60, "the minutes of a leave for one hour")
    await phone.ask("set_skip_all_approvals", "setup_state", enabled=True)
    await phone.ask("set_skip_all_approvals", "setup_state", enabled=False)
    # The same for two seconds, and nobody does anything more about it.
    await give(2)
    for each in (window, other):
        gone = await each.wait("phone_permission_lapsed", seconds=20)
        equal(gone["capability"], "approval_switches", "the leave that the computer is told of")
    refused = await phone.ask("set_skip_all_approvals", "error", enabled=True)
    equal(refused.get("code"), "phone_permission_off", "the answer to a phone after the leave")
    state = await window.ask("get_setup_state", "setup_state")
    true(not state["skip_all_approvals"], "a phone whose leave was over has switched approvals off")
    shown = state["phone_permissions"]["approval_switches"]
    true(not shown["enabled"], "the window still shows the leave")


@job("With leave for models and keys a phone still sends no saved key to another server.")
async def phone_sends_no_key_elsewhere(j: Job) -> None:
    window = await j.window()
    await window.add_model(KEY)
    # A model on another computer, and a key that the person saved without saying for which server.
    far = {"label": "Far", "base_url": "http://192.0.2.7:8000/v1", "slug": "far-1"}
    await window.ask("add_model", "setup_state", description="", **far)
    second = {"credential": "second", "name": "Second", "api_key": SECOND_KEY}
    await window.ask("set_api_key", "setup_state", **second)
    phone = await j.phone(window)
    await window.ask("set_phone_permission", "setup_state", capability=LEAVE, enabled=True)
    # On this computer it may go to a model, and does.
    here = {"preset": "stand-in", "tier": "brain", "credential": "second"}
    await phone.ask("set_tier_credential", "setup_state", **here)
    await window.ask("test_model", "model_tested", preset="stand-in")
    used = j.model.requests[-1].headers.get("authorization")
    equal(used, f"Bearer {SECOND_KEY}", "the key with which the model is asked")
    before = (j.data / "config.yaml").read_bytes()
    refused = await phone.ask("set_tier_credential", "error", **(here | {"preset": "far"}))
    equal(refused["code"], "loopback_only", "the answer to a phone that sends the key elsewhere")
    true((j.data / "config.yaml").read_bytes() == before, "the refused phone changed the settings")
