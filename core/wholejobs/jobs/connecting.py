"""The first words on the socket, and words nobody understands."""

import asyncio
import json
import stat

from wholejobs import Job, Way, equal, holds, job, lacks, say, true

HELLO = {"type": "hello", "version": 1}
WRONG = "0" * 64


async def _http(port: int, method: str, *headers: str) -> str:
    """The head of what the port answers to plain HTTP."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    lines = [f"{method} /any/path?x=1 HTTP/1.1", f"Host: 127.0.0.1:{port}", *headers, "", ""]
    writer.write("\r\n".join(lines).encode())
    head = await reader.readuntil(b"\r\n\r\n")
    writer.close()
    return head.decode("latin-1")


@job("Whoever comes without the right token is told why, once, and cut off; the app goes on.")
async def strangers_are_refused(j: Job) -> None:
    window = await j.window()
    token = {"token": j.engine.token}
    port_file = j.data / "port.json"
    equal(stat.S_IMODE(port_file.stat().st_mode), 0o600, "who may read the token's file")
    told = json.loads(port_file.read_bytes())
    mine = {"pid": j.engine.runs[-1]["pid"], "port": j.engine.port, "token": j.engine.token}
    equal({name: told.get(name) for name in mine}, mine, "what the app reads in port.json")
    # Ten seconds is what a connection gets to say its first word; this one never does.
    silent = await j.line()
    strangers: tuple[tuple[str, str, str | bytes | dict[str, object]], ...] = (
        ("a wrong token", "auth_failed", {**HELLO, "token": WRONG}),
        ("an empty token", "bad_request", {**HELLO, "token": ""}),
        ("no token", "bad_request", HELLO),
        ("a version too old", "version_unsupported", {**HELLO, **token, "version": 0}),
        ("a version too new", "version_unsupported", {**HELLO, "token": WRONG, "version": 2}),
        ("a wrong form of features", "bad_request", {**HELLO, **token, "features": "all"}),
        ("no JSON", "bad_request", "{oops"),
        ("a list", "bad_request", "[1]"),
        ("half a letter", "bad_request", '{"type":"hello","version":1,"token":"\\ud800"}'),
        ("bytes that are no text", "bad_request", b"\x00\x01"),
        ("a question before the hello", "bad_request", {"type": "list_sessions"}),
        ("a phone's code on this computer", "bad_request",
         {"type": "pair", "version": 1, "code": "ABCD2345", "device_name": "x"}),
    )  # fmt: skip
    for what, code, first in strangers:
        line = await j.line()
        await line.send_text(json.dumps(first) if isinstance(first, dict) else first)
        equal(await line.closed(), (1008, code), f"how a connection with {what} ended")
        equal([m.get("code") for m in line.messages], [code], f"what was told to {what}")
        for secret in (WRONG, j.engine.token):
            lacks(str(line.messages), secret, f"what was told to {what}")
    big = await j.line()
    await big.send_text("x" * (16 * 1024 * 1024 + 1))
    equal((await big.closed())[0], 1009, "how a connection with a message over 16 MiB ended")

    # A web page of somebody else's, in a browser on this computer.
    page = await j.line(Way(headers={"Origin": "https://foreign.example"}))
    await page.send("hello", token=WRONG, version=1)
    equal(await page.closed(), (1008, "auth_failed"), "how a foreign page without the token ended")

    # A newer window says things this engine has never heard of. That is no reason to refuse it.
    newer = await j.line(Way(features=("something_new", "replay_done")))
    await newer.send("hello", **token, version=1, features=["something_new"], glow=1)
    hello = await newer.wait("hello_ack")
    equal((hello["version"], hello["message_ids"]), (1, True), "what the hello is answered with")

    equal(await silent.closed(), (1008, "handshake_timeout"), "how a silent connection ended")
    true(window.open, "the first window lost its line")
    equal(j.files_with(j.engine.token), ["port.json"], "the files with the token")
    await window.ask("list_sessions", "session_list")

    # A browser that is pointed at the port gets no page; a client gets smaller messages if it can.
    port = j.engine.port
    equal((await _http(port, "GET")).split()[1], "426", "the answer to a browser")
    equal(
        (await _http(port, "POST", "Content-Length: 0")).split()[1], "405", "the answer to a form"
    )
    upgrade = (
        *("Connection: Upgrade", "Upgrade: websocket", "Sec-WebSocket-Version: 13"),
        "Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==",
        "Sec-WebSocket-Extensions: permessage-deflate",
    )
    head = await _http(port, "GET", *upgrade)
    equal(head.split()[1], "101", "the answer to a client on another path")
    holds(
        head.lower(), "sec-websocket-extensions: permessage-deflate", "what the client is offered"
    )


@job("A message the app cannot use is answered in its turn with what is wrong, and harms nothing.")
async def odd_messages_are_answered(j: Job) -> None:
    j.model.will(say("Still here."))
    window = await j.open_chat()
    secret = "myserverkey-Zq7Rt2Lm9Xw4"
    odd: tuple[tuple[str, str, str | None, str | None], ...] = (
        ("{oops", "bad_request", None, None),
        ("[1]", "bad_request", None, None),
        ("{}", "bad_request", None, None),
        ('{"type": "make_tea"}', "unknown_message", "make_tea", None),
        ('{"type": "attach"}', "bad_request", "attach", "session_id"),
        ('{"type": "attach", "session_id": "nope"}', "session_not_found", None, None),
        ('{"type": "attach", "session_id": "../../x"}', "session_not_found", None, None),
        (json.dumps({"type": "set_api_key", "api_key": {"secret": secret}}),
         "bad_request", "set_api_key", "api_key"),
    )  # fmt: skip
    for text, code, kind, field in odd:
        await window.send_text(text)
        told = await window.wait("error")
        equal((told["code"], told.get("in_reply_to")), (code, kind), f"the answer to {text}")
        if field:
            true(field in told["fields"], f"the answer to {text} does not name {field}: {told}")
        lacks(str(told), secret, "the answer to a key in the wrong place")

    # Nothing to say to these; what comes after them is answered, and in the order it was asked.
    mark = len(window.messages)
    await window.send_text(b"\x00")
    await window.send("hello", token=j.engine.token, version=1)
    await window.send("list_sessions", glow=1)
    await window.send("make_tea")
    await window.send("search_sessions", query="tea")
    await window.send("get_setup_state")
    await window.send("get_instruction_stack", session_id=window.chat)
    await window.wait("error", code="unknown_message")
    stack = await window.wait("instruction_stack")
    answers = [m["type"] for m in window.messages[mark:] if m["type"] != "ping"]
    want = ["session_list", "error", "session_search_results", "setup_state", "instruction_stack"]
    equal(answers, want, "the answers in their order")
    equal(stack["seq"], 1, "the number of an answer, which is none of the chat's")

    # Brackets in brackets, too deep to be read. What is said to it is not looked at here: today
    # its line is cut without a word. The others go on.
    deep = await j.line()
    await deep.greet()
    await deep.send_text("[" * 100_000)
    await deep.until(lambda: deep.over or deep.all("error") or None, "its end", errors=False)

    await window.say("Are you still there?")
    equal(window.answer(), "Still here.", "the answer in the chat")
