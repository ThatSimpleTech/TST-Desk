"""A key in an answer never stands on the screen or in the chat's file."""

from wholejobs import Job, equal, job, lacks, say

#: Shaped like a private key, and none.
FIRST = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7Vx3Lm9Tq2Rk8"
SECOND = "Zp4Wn6Hs1Jd5Fg7Yb0Ue3Ic8Ov2Xa9Mt6Lr4Qk1Pw7Nz5Bh3Gj8Df0Sc2Vy6Eu"
BEGIN, END = (f"-----{word} PRIVATE KEY-----" for word in ("BEGIN", "END"))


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
