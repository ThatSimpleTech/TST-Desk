"""What the computer shows for a new phone: a code to type, a picture to scan, and how long."""

import time
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from wholejobs import Job, Way, box, equal, job, say, true
from wholejobs.picture import read

#: A name as a careless or a hostile phone sends it: two lines, a bell, and no end.
NAME = "My\nphone\u2028\x07 " + "x" * 500


@job("The code as the screen shows it lets a phone in, and the picture beside it says the same.")
async def phone_pairs_with_what_the_screen_shows(j: Job) -> None:
    j.model.will(say("Hello, phone."))
    window = await j.open_chat()
    shown = await window.ask("start_pairing", "pairing_code")
    ends = datetime.fromisoformat(shown["expires_at"]).timestamp()
    # That it opens nothing after them is not tried: the job would take as long.
    equal(round((ends - time.time()) / 60), 10, "the minutes for which the code is good")
    code = shown["code"]
    equal(shown["display_code"], f"{code[:4]}-{code[4:]}", "the code as a person reads it")

    # What a phone's camera makes of the picture, and what the link behind it says.
    link = read(shown["qr_svg"])
    equal(link, shown["link"], "what the picture says")
    said = {name: values for name, values in parse_qs(urlsplit(link).query).items() if name != "n"}
    where = {"h": [box.PHONE_ADDRESS], "p": [str(j.engine.port)], "c": [code]}
    equal(said, where, "where the link leads to, and with which code")

    # This phone's camera is broken: the person types the code as it stands on the screen.
    phone = await j.line(Way(host=said["h"][0], port=int(said["p"][0])))
    await phone.send("pair", code=shown["display_code"], device_name=NAME, version=1)
    phone.way.token = str((await phone.wait("pair_ok", "error")).get("token"))
    equal([m["type"] for m in phone.messages], ["pair_ok"], "the answer to the code as shown")
    await phone.closed()
    told = await window.wait("pairing_completed")
    state = await window.ask("get_setup_state", "setup_state")
    names = [told["device"]["name"], *(device["name"] for device in state["remote_devices"])]
    equal(len(set(names)), 1, "the names the phone has on the computer")
    true(names[0].isprintable() and len(names[0]) <= 64, f"a name of more than a line: {names[0]}")
    true(names[0].startswith("My"), f"the phone has another name: {names[0]}")

    await phone.connect()
    await phone.greet()
    await phone.show(window.chat)
    await phone.say("Hello from the phone.")
    equal(phone.answer(), "Hello, phone.", "the answer on the phone")
