"""All the kinds of keys the app knows by their form, and the addresses of the person's servers."""

from wholejobs import KEY, Job, box, equal, job, lacks, leaks, refuse, say, true

#: Letters and digits as they stand in keys; none of these is one. Each kind below is put together
#: from parts, so that nobody's search for lost keys finds it here.
MIXED = "7Qm2Xv9LrT4bWc8NzK1pYd6HsJ3fGa5RkE0uVt"
HEX = "aa11bb22cc33dd44" * 4
#: What stands in place of a key.
GONE = "[REDACTED]"


def _private(kind: str) -> str:
    """A private key as it stands in a file, of this kind."""
    line = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7Vx3Lm9Tq2Rk8"
    begin, end = (f"-----{word} {kind}PRIVATE " + "KEY-----" for word in ("BEGIN", "END"))
    return f"{begin}\n{line}\n{line[::-1]}\n{end}"


#: Each kind: its name, and the key by which it is known, all of which has to go.
KEYS = {
    "a key of a model's server": "sk-" + MIXED,
    "one of a server for many models": "sk-or-" + "v1-" + HEX,
    "one of a project": "sk-" + "proj-" + MIXED,
    "one with a name in it": "sk-" + "ant-api03-" + MIXED,
    "a fine-grained one for a code host": "github_" + "pat_" + MIXED,
    "a classic one": "ghp_" + MIXED[:36],
    "one of a user": "ghu_" + MIXED[:24],
    "one to renew it": "ghr_" + MIXED[:24],
    "one of an app": "gho_" + MIXED[:24],
    "one of a server": "ghs_" + MIXED[:24],
    "one of another code host": "glpat-" + MIXED[:20],
    "one of a cloud": "AKIA" + "Q7M2XV9LRT4BWC8N",
    "one of a shop": "sk_" + "live_" + MIXED[:24],
    "a restricted one for tries": "rk_" + "test_" + MIXED[:24],
    "one of a chat's bot": "xoxb-" + "12345678901-" + MIXED[:24],
    "one of a chat's app": "xapp-" + "1-A0B1C2D3E4-" + MIXED[:24],
    "one for maps": "AIza" + MIXED[:35],
    "one of a host of models": "hf_" + MIXED[:34],
    "a signed pass": ".".join(("eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "zdWIiOiIxMjM0NSJ9", MIXED)),
    "a private key": _private(""),
    "an older private key": _private("RSA "),
    "a private key for a login": _private("OPENSSH "),
    "a private key of a curve": _private("EC "),
}
#: Where only a part has to go: what is written, the secret in it, and what is left of it.
IN_PLACE = {
    "a header": (f"Authorization: Bearer {MIXED}", MIXED, f"Authorization: Bearer {GONE}"),
    "a line of settings": ("DB_PASSWORD=hunter2-and-3", "hunter2-and-3", f"DB_PASSWORD={GONE}"),
    "a line in small letters": (
        f"aws_secret_access_key = {MIXED}/+x", f"{MIXED}/+x", f"aws_secret_access_key = {GONE}",
    ),
    "a command's option": (
        "login --password Zq7Rt2Lm9Xw4", "Zq7Rt2Lm9Xw4", f"login --password {GONE}",
    ),
    "a link": (
        "https://ann:open-sesame-77@example.org/plan",
        "open-sesame-77",
        f"https://ann:{GONE}@example.org/plan",
    ),
    "a database": (
        "postgres://ann:open-sesame-88@db.example.org:5432/garden",
        "open-sesame-88",
        f"postgres://ann:{GONE}@db.example.org:5432/garden",
    ),
}  # fmt: skip
#: None of these is one, though it looks like it.
ORDINARY = (
    "token = get_token()",
    "max_tokens=4096",
    "see tas" + "k-tool-availability and tst-desk-gap-audit",
    "Bearer YOUR_API_KEY_HERE",
    "a password is asked for",
)


@job("Every kind of key that the app knows is hidden, typed or said, and the words around it stay.")
async def every_kind_of_key_is_hidden(j: Job) -> None:
    kinds = {name: (key, key, GONE) for name, key in KEYS.items()} | IN_PLACE
    text = "\n".join([*(f"{name}: {told[0]}" for name, told in kinds.items()), *ORDINARY])
    shown = "\n".join([*(f"{name}: {told[2]}" for name, told in kinds.items()), *ORDINARY])
    # From the model each kind comes in one piece; a key in small pieces is another job's matter.
    parts = [f"{name}: {told[0]}\n" for name, told in kinds.items()]
    j.model.will(say(*parts, "\n".join(ORDINARY)))
    window = await j.open_chat(KEY)
    await window.say(text)
    (typed,) = window.all("user_turn")
    for got, what in ((typed["content"], "what was typed"), (window.answer(), "the answer")):
        for line, right in zip(got.split("\n"), shown.split("\n"), strict=False):
            equal(line, right, f"a line of {what}")
        equal(got, shown, what)
    await j.engine.end()
    for name, (_, secret, _) in kinds.items():
        line = secret.split("\n")[1 if "\n" in secret else 0]
        lacks(str(window.messages), line, f"what the window was sent with {name}")
        # The model is told what was typed, so one file has it, and nothing else anywhere.
        files = [path.name for path in leaks.files_with(line)]
        equal(files, ["conversation.json"], f"the files with {name}")
    # The key for the model's own server is in the key store only.
    equal(list(leaks.look(j)), [], "where the saved key stands")


@job("The app's log names the servers of a person by their kind, never by their address.")
async def log_names_no_address(j: Job) -> None:
    # What a gateway says when it finds no way: such words of others reach the log, too.
    lost = (
        "no way to http://192.0.2.7:8000/v1/share?pass=tulip, models.example.org:8000 or 192.0.2.8"
    )
    j.model.when(lambda r: r.path == "/mcp", refuse(502, lost), always=True)
    j.model.will(refuse(400, lost), say("Hello."))
    window = await j.open_chat()
    tools = {"id": "tools", "transport": "http", "url": j.model.url.replace("/v1", "/mcp")}
    await window.ask("set_mcp_server", "setup_state", **tools)
    await window.say("Hello.")
    phone = await j.phone(window)
    await phone.show(window.chat)
    await phone.say("Hello again.")
    await j.saved()  # and at rest: the list of chats comes a moment after the turn
    await j.engine.end()
    addresses = ("192.0.2.", "example.org", "tulip", "127.0.0.1", box.PHONE_ADDRESS)
    logs = [path for path in j.data.rglob("*") if path.is_file() and "logs" in path.parts]
    true(logs, "there is no log")
    for path in (*logs, *(j.recording.folder / "engine").glob("*")):
        for address in addresses:
            lacks(path.read_text("utf-8", "replace"), address, f"what stands in {path.name}")
