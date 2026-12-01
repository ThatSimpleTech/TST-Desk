"""The follow-through detector (TD-5428): which final replies say they go on.

Each row is a whole reply as a model writes one.
"""

from __future__ import annotations

import pytest

from tstd.follow_through import PHRASES, announced_next_step

MUST_TRIGGER = [
    # The reported reply.
    (
        "Yes \u2014 I'm still working on it. I've read the meeting notes so far. "
        "Next I'll extract the unfinished actions and group them by owner.",
        "next i'll",
    ),
    ("Yes \u2014 I\u2019m still working on this.", "i'm still working"),
    (
        "I've mapped the module layout.\n\nNext, I'll read the tests that cover the parser.",
        "next, i'll",
    ),
    ("The config loads cleanly. Now I will update the migration script.", "now i will"),
    ("That confirms the cause. Let me now fix the off-by-one in the pager.", "let me now"),
    ("Two files are done. I'll continue with the remaining four.", "i'll continue"),
    ("I found the failing test. Now I'm going to bisect the last ten commits.", "now i'm going to"),
    ("Good, the build is green. I'll now write the release notes.", "i'll now"),
    (
        "Step 1 is complete.\n\n**Next I will** wire the new endpoint into the router.",
        "next i will",
    ),
    (
        "Here's where things stand: the export works.\n\nNext I'll:\n- add the date filter\n"
        "- update the docs",
        "next i'll",
    ),
    ("Moving on to the settings page.", "moving on to"),
    ("I'll check the logs and see why the worker restarted.", "i'll"),
    ("The directory has 40 files. Let me look at the largest ones first.", "let me"),
    ("I have what I need. I'm going to draft the summary.", "i'm going to"),
    ("Understood. First, I will inventory the open pull requests.", "i will"),
    ("After reading these three modules I'll propose a split.", "i'll"),
    ("The schema is clear, so I'm about to run the migration.", "i'm about to"),
    ("Still working on the report. I'll have the totals computed shortly.", "i'll"),
    (
        "Next I'll extract the unfinished actions from each file.\n\nThis will take a moment.",
        "next i'll",
    ),
    ("I'll now run the tests. This takes a few minutes. Hang tight.", "i'll now"),
    ("The rename is done. Next I'll check if there are other callers.", "next i'll"),
    ("The body is written. I'll add the footer at the end.", "i'll"),
    ("The test hangs. I'll fix the call that is waiting on the lock.", "i'll"),
    ("El registro muestra la causa. Voy a revisar lo que indica el log.", "voy a"),
    # Spanish
    ("Sí, sigo trabajando en ello.", "sigo trabajando"),
    (
        "Ya leí las notas. Ahora voy a extraer las acciones pendientes.",
        "ahora voy a",
    ),
    (
        "La configuración está lista. A continuación, voy a revisar las pruebas.",
        "a continuación, voy a",
    ),
    ("Dos archivos listos. Continuaré con los demás.", "continuaré"),
    ("Encontré el error. Voy a corregirlo en el paginador.", "voy a"),
    ("Tengo los datos. Después generaré la tabla resumen.", "generaré"),
    ("El registro es largo. Déjame revisar las últimas entradas.", "déjame"),
    ("Perfecto. Ahora procedo a actualizar el esquema.", "ahora procedo a"),
]

MUST_NOT_TRIGGER = [
    "I'll be here if you need anything.",
    "All three actions are listed above. Let me know if you want them as a table.",
    "I've finished the refactor and the tests pass.",
    "I'll wait for your answer before touching the database.",
    "Next I'll delete the old branch. Is that okay?",
    "Which folder should I use? I'll start once you confirm.",
    "Done. If you'd like, I'll open a pull request.",
    "That's the fix. I'll keep that in mind for the rest of this project.",
    "Understood \u2014 from now on I'll use British spelling.",
    "The summary is above. Happy to dig into any of it.",
    "You'll find the report in docs/. It will refresh nightly.",
    "Next steps:\n1. Run the migration\n2. Deploy to staging",
    "The script now retries twice. In production you will want a longer timeout.",
    'The email you pasted says: "I\'ll send the contract tomorrow."',
    'Here is the command:\n\n```bash\necho "Next I\'ll deploy"\n```',
    "I will not change the public API; the patch only touches the parser.",
    "Everything I'll need is already in the repo, and the work is complete.",
    "That's all done. I'll stop here.",
    "When you're ready, I'll run the release.",
    "I can't reach the server. Once you share the new address, I'll retry.",
    "Now I'll explain the result. The cache was stale. Rebuilding it fixed the test. "
    "All 214 tests pass.",
    "Yes, the job finished at 10:42 with no errors.",
    "",
    "I've sent the draft. I'll also be available tomorrow.",
    "Done. I'll let you decide.",
    "The fix is in; let me summarize the changes:\n- the pager\n- its tests",
    "Let me explain: the cache was stale, and rebuilding it fixed the test.",
    "El valor es 3. Eso es todo lo que haré.",
    "This will take a moment.",
    "If anything breaks, I'll fix it.",
    "The report is final. I'll wrap up.",
    "I'm done here, so I'll leave it there.",
    # Spanish
    "Aquí estaré si necesitas algo más.",
    "Listo. Avísame si quieres que lo exporte.",
    "Esperaré tu respuesta antes de continuar.",
    "Voy a borrar la rama antigua, ¿te parece bien?",
    "He terminado la revisión y todas las pruebas pasan.",
    "Si quieres, prepararé un resumen.",
    "De ahora en adelante usaré fechas ISO.",
    "Dime cuál prefieres y seguiré con esa opción.",
    "El informe está en la carpeta docs. Se actualizará cada noche.",
    "Cuando me confirmes el nombre, continuaré.",
]


@pytest.mark.parametrize(("reply", "phrase"), MUST_TRIGGER)
def test_an_announced_next_step_is_found(reply: str, phrase: str) -> None:
    assert announced_next_step(reply) == phrase


@pytest.mark.parametrize("reply", MUST_NOT_TRIGGER)
def test_offers_sign_offs_and_finished_replies_are_left_alone(reply: str) -> None:
    assert announced_next_step(reply) is None


def test_every_listed_phrase_matches_on_its_own() -> None:
    for phrase in PHRASES:
        assert announced_next_step(f"Done so far. {phrase} the rest.") is not None, phrase


def test_the_match_is_never_more_than_the_marker() -> None:
    found = announced_next_step("I'll email the quarterly figures to the board.")
    assert found == "i'll"
