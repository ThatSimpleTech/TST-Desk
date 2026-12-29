"""A key in an answer never stands on the screen or in the chat's file."""

import json
from collections.abc import Mapping, Sequence
from typing import Any

from wholejobs import Job, call, equal, holds, job, lacks, say, todo

#: Shaped like a private key, and none.
FIRST = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7Vx3Lm9Tq2Rk8"
SECOND = "Zp4Wn6Hs1Jd5Fg7Yb0Ue3Ic8Ov2Xa9Mt6Lr4Qk1Pw7Nz5Bh3Gj8Df0Sc2Vy6Eu"
BEGIN, END = (f"-----{word} PRIVATE KEY-----" for word in ("BEGIN", "END"))


@job("An answer that begins like a key and has no end is there to its last word, without the key.")
async def key_without_an_end(j: Job) -> None:
    j.model.will(
        say(f"It begins with {BEGIN}\n", "and ends like that, too.\n", "Ask me for more."),
        say("Like this:\n", f"{BEGIN}\n{FIRST}\n", "And so on."),
    )
    window = await j.open_chat()
    await window.say("How do I know a private key?")
    shown = "It begins with [REDACTED]\nand ends like that, too.\nAsk me for more."
    equal(window.answer(), shown, "the answer about keys")
    await window.say("Show me one.")
    equal(window.answer(), "Like this:\n[REDACTED]\nAnd so on.", "the answer with half a key")
    lacks(str(window.messages), FIRST, "what the window was sent")


@job("A private key that comes in two pieces of a streamed answer shows in neither.")
async def key_in_two_pieces(j: Job) -> None:
    key = f"{BEGIN}\n{FIRST}\n", f"{SECOND}\n{END}\n"
    j.model.will(say("Here it is:\n", *key, "Keep it safe."))
    window = await j.open_chat()
    await window.say("What is in key.pem?")
    equal(window.answer(), "Here it is:\n[REDACTED]\nKeep it safe.", "the answer")
    (log,) = j.data.glob("sessions/*/events.jsonl")
    for line in (FIRST, SECOND):
        lacks(str(window.messages), line, "what the window was sent")
        lacks(log.read_text(encoding="utf-8"), line, "the chat's file")


#: What stands around a password, and the password: as a program writes its settings.
PASSWORDS = {
    ('{"user": "app", "password": "', '", "port": 5432}'): "MapleHarbour4417",
    ("{'api_key': '", "', 'size': 4}"): "deadbeefcafe0123",
    ('secret = "', '"'): "CopperMeadow9035",
    ("DB_PASSWORD=", ""): "PepperViolet6128",
    ("DATABASE_URL=postgres://app:", "@db.example.org/shop"): "SilverGarden2754",
    ("+ mysqldump --password ", " shop"): "FalconMonday8306",
    ("> Authorization: Bearer ", ""): "LanternRiver5591",
}
#: Writes these and stops for longer than the engine waits, twice in each password.
WRITES = """import json, time
def write(text):
    print(text, end="", flush=True)
    time.sleep(0.8)
for before, after, word in json.load(open("words.json")):
    write(before + word[:9])
    write(word[9:14])
    write(word[14:] + after + "\\n")
write("open http://localhost:3000")
while True:
    time.sleep(1)
"""


@job("A program that stops in the middle of a password shows none of it, and all else at once.")
async def program_stops_in_a_password(j: Job) -> None:
    texts = [[*around, word] for around, word in PASSWORDS.items()]
    j.put("words.json", json.dumps(texts))
    j.put("write.py", WRITES)
    j.model.will(
        todo(("Start it", "in_progress"), goal="It runs"),
        call("shell", command="python3 write.py"),
    )
    window = await j.open_chat()
    await window.write("Start it.")
    await window.approve()
    # The program waits here for the person: what it says is there, and no end came after it.
    await window.until(
        lambda: "http://localhost:3000" in _output(window.messages) or None,
        "the address the program waits with",
    )
    await window.stop()
    await window.end()
    (log,) = j.data.glob("sessions/*/events.jsonl")
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    for where, text in {
        "the window": _output(window.messages),
        "the chat's file": _output(rows),
    }.items():
        for (before, after), word in PASSWORDS.items():
            holds(text, f"{before}[REDACTED]{after}\n", f"the output in {where}")
            lacks(text, word[:4], f"the output in {where}")


def _output(messages: Sequence[Mapping[str, Any]]) -> str:
    """What the commands wrote, in one piece."""
    return "".join(m["chunk"] for m in messages if m["type"] == "shell_output")
