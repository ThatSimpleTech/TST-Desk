"""What the person has written to a file: the usage, and the list of what was allowed."""

import json

from wholejobs import Job, equal, job, say, true


@job("Every export is a file of its own: a second one, also in the same second, changes none.")
async def exports_are_files_of_their_own(j: Job) -> None:
    j.model.will(say("One."), say("Two."))
    window = await j.open_chat()
    folder = j.data / "exports"
    held: dict[str, bytes] = {}
    calls = []
    for question in ("Say one.", "Say two."):
        await window.say(question)
        for kind, answer in (
            ("export_usage", "usage_exported"),
            ("export_audit", "audit_exported"),
        ):
            for form in ("jsonl", "csv", "jsonl", "csv"):
                done = await window.ask(kind, answer, format=form)
                (name,) = [p.name for p in folder.iterdir() if str(p) == done["path"]]
                true(name not in held, f"{kind} has written over {name}")
                true(name.endswith(f".{form}"), f"{name} is not named as a {form} file")
                held[name] = (folder / name).read_bytes()
                if (kind, form) == ("export_usage", "jsonl"):
                    rows = [json.loads(line) for line in held[name].splitlines()]
                    equal(len(rows), done["rows"], "the rows that are told of the export")
                    calls.append(done["rows"])
    now = {path.name: path.read_bytes() for path in folder.iterdir()}
    equal(sorted(now), sorted(held), "the exports in the folder")
    changed = [name for name, was in held.items() if now[name] != was]
    equal(changed, [], "the exports that a later one has changed")
    true(calls[0] == calls[1] < calls[2] == calls[3], f"the calls in the four exports: {calls}")
