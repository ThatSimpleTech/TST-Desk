"""The same promises for somebody who writes Spanish."""

from wholejobs import Job, call, equal, holds, job, say, todo

HOURS, PHOTO = "Poner el horario", "Poner la foto de la tienda"
CHECK = "sh check.sh"


@job("In Spanish: a question is answered in own words, what is missing is named, 'sigue' ends it.")
async def sigue(j: Job) -> None:
    j.put("index.html", "<h1>Panadería</h1>\n<p>Horario</p>\n")
    j.put("check.sh", "grep -q jueves index.html && echo bien\n")
    waits = "falta la foto"
    ask = {"question": "¿Qué día abre?", "options": [{"label": "lunes"}, {"label": "martes"}]}
    words = "El jueves, de 8 a 13."
    j.model.will(
        call("ask_user", questions=[ask], asked="Termina index.html"),
        todo(
            (HOURS, "in_progress"),
            (PHOTO, "blocked", waits),
            goal="La página está lista",
            asked=words,
        ),
        call("fs_edit", path="index.html", old_string="Horario", new_string=words),
        call("shell", command=CHECK),
        todo((HOURS, "done", "está"), (PHOTO, "blocked", waits), asked="bien"),
        say("Yes, check.sh pasó.\n\nEl horario está. Falta la foto.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: needs the user, la foto de la tienda", asked="bien"),
        # The next message: at first it only says that it goes on.
        say("Sigo con la foto.", asked="Sigue"),
        call("fs_edit", path="index.html", old_string="</p>", new_string="</p><img src=foto.png>"),
        call("shell", command=CHECK),
        todo((HOURS, "done", "está"), (PHOTO, "done", "está"), asked="bien"),
        say("Yes, check.sh pasó.\n\nLa foto está en la página.", asked="You marked"),
        call("shell", command=CHECK, asked="Review round 1"),
        say("Goal: met", asked="bien"),
    )
    window = await j.open_chat()
    await window.write("Termina index.html: el horario y la foto de la tienda.")
    card = await window.wait("question_request")
    equal(card["questions"][0]["question"], ask["question"], "the question on the card")
    # Neither day fits: the person writes it.
    await window.send(
        "answer_question",
        session_id=window.chat,
        tool_call_id=card["tool_call_id"],
        answers=[{"selected": [], "text": words}],
    )
    end = await window.end(approving=True)
    holds(j.read("index.html"), words, "the hours on the page")
    equal(end["outcome"], "needs_you", "how the first turn ended")
    left = [{"kind": "blocked", "text": PHOTO, "reason": waits}]
    equal(end["needs"], left, "what the person still has to give")
    said = {"state": "needs_you", "line": "La foto de la tienda.", "more": 0, "wakes": False}
    equal(end["card"], said, "the card")
    j.put("foto.png", "foto")
    end = await window.say("Sigue, la foto es foto.png.", approving=True)
    equal((end["outcome"], end["needs"]), ("checked", []), "how the second turn ended")
    holds(j.read("index.html"), "<img src=foto.png>", "the page")
    holds(window.answer(), "La foto está en la página.", "the answer")
