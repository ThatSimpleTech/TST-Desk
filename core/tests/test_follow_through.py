"""The follow-through detector (TD-5428): which final replies say they go on.

This table is the rule. Each row is a whole reply as a model writes one.
"""

from __future__ import annotations

import pytest

from tstd.follow_through import PHRASES, announced_next_step

MUST_TRIGGER = [
    # ── A still-working or next-step phrase ─────────────────────────────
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
    (
        "Two files are done. I'll continue with the remaining four.",
        "i'll continue with the remaining",
    ),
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
    (
        "The export works.\n\nNext I'll:\n\n- add the date filter\n- update the docs",
        "next i'll",
    ),
    ("Moving on to the settings page.", "moving on to"),
    ("Still working on the report. I'll have the totals computed shortly.", "still working on"),
    (
        "Next I'll extract the unfinished actions from each file.\n\nThis will take a moment.",
        "next i'll",
    ),
    ("I'll now run the tests. This takes a few minutes. Hang tight.", "i'll now"),
    ("Give me a moment. Next I'll rebuild the index.", "next i'll"),
    ("The rename is done. Next I'll check if there are other callers.", "next i'll"),
    ("Next I'll run:\n\n```bash\nnpm test\n```", "next i'll"),
    ("Next I'll update `config.py` to read the new key.", "next i'll"),
    # A report-back tail does not take the step back.
    ("Next I'll run the tests and let you know the results.", "next i'll"),
    ("The patch is in. Next I'll run the suite, and I'll let you know.", "next i'll"),
    # "when you're offline" describes the thing being built.
    ("Next I'll make the app save drafts for when you're offline.", "next i'll"),
    ("Now I will add a retry that fires when you're back online.", "now i will"),
    ("My plan is set. I will now apply it.", "i will now"),
    ("I'm still working through the remaining logs.", "i'm still working"),
    ("The schema is in place. Now, I'll seed the table.", "now, i'll"),
    ("I'll keep working on the failing cases.", "i'll keep working"),
    ("Half the pages are converted. I'll keep going.", "i'll keep going"),
    ("Hi! Next I'll read the changelog.", "next i'll"),
    # ── First person and future, with a time cue ────────────────────────
    ("I'll check the logs now.", "i'll"),
    ("The directory has 40 files. Let me look at the largest ones next.", "let me"),
    ("I have what I need, and I'm going to draft the summary now.", "i'm going to"),
    ("I'll read these three modules, then I'll propose a split.", "i'll"),
    ("After that I will inventory the open pull requests.", "i will"),
    ("The schema is clear, so I'm about to run the migration now.", "i'm about to"),
    ("Sure, I'll run the tests now.", "i'll"),
    ("The branch is clean. Then I shall tag the release.", "i shall"),
    ("I'm going to bisect the history next.", "i'm going to"),
    ("I'll then compare the two outputs line by line.", "i'll"),
    ("Both parsers are read. I am going to merge them now.", "i am going to"),
    ("I'll run the migration now and let you know the results.", "i'll"),
    # ── Work under way ──────────────────────────────────────────────────
    ("Running the tests now.", "running"),
    ("Checking the second log now\u2026", "checking"),
    ("The fix is in. Now running the full suite.", "running"),
    ("I'm updating the docs now.", "updating"),
    ("Okay, searching the repository now.", "searching"),
    ("Looking into the stack trace now.", "looking into"),
    ("I'm now reading the migration files.", "reading"),
    ("Re-running the failed job now and watching its output.", "re-running"),
    # ── Spanish ─────────────────────────────────────────────────────────
    ("S\u00ed, sigo trabajando en ello.", "sigo trabajando"),
    ("Ya le\u00ed las notas. Ahora voy a extraer las acciones pendientes.", "ahora voy a"),
    (
        "La configuraci\u00f3n est\u00e1 lista. A continuaci\u00f3n, voy a revisar las pruebas.",
        "a continuaci\u00f3n, voy a",
    ),
    (
        "Dos archivos listos. Continuar\u00e9 con los dem\u00e1s.",
        "continuar\u00e9 con los dem\u00e1s",
    ),
    ("Tengo los datos. Despu\u00e9s generar\u00e9 la tabla resumen.", "generar\u00e9"),
    (
        "El registro es largo. Ahora d\u00e9jame revisar las \u00faltimas entradas.",
        "ahora d\u00e9jame",
    ),
    ("Perfecto. Ahora procedo a actualizar el esquema.", "ahora procedo a"),
    ("Ahora mismo voy a revisarlo.", "ahora mismo voy a"),
    ("He visto el fallo. Luego voy a corregir el paginador.", "luego voy a"),
    ("La copia termin\u00f3. Lo siguiente es verificar las sumas.", "lo siguiente es"),
    ("Todav\u00eda estoy trabajando en el informe.", "todav\u00eda estoy trabajando"),
    ("Ahora voy a ejecutar las pruebas y te aviso del resultado.", "ahora voy a"),
    ("Luego revisar\u00e9 los registros y te aviso del resultado.", "revisar\u00e9"),
    ("Primero compilo; despu\u00e9s voy a probarlo.", "despu\u00e9s voy a"),
    ("A continuaci\u00f3n revisar\u00e9 las dependencias.", "revisar\u00e9"),
    ("Ya est\u00e1 el esquema, y ahora vamos a poblar la tabla.", "vamos a"),
    ("Ejecutando las pruebas ahora.", "ejecutando"),
    ("Ahora estoy revisando los registros.", "revisando"),
    ("Analizando el segundo archivo ahora mismo.", "analizando"),
    ("Quedan tres. Sigo en ello.", "sigo en ello"),
    # ── A future with no time cue is a stop too (product owner's table) ──
    ("The test hangs. I'll fix the call that is waiting on the lock.", "i'll"),
    ("The body is written. I'll add the footer at the end.", "i'll"),
    ("Encontr\u00e9 el error. Voy a corregirlo en el paginador.", "voy a"),
    ("El registro es largo. D\u00e9jame revisar las \u00faltimas entradas.", "d\u00e9jame"),
    ("I'll check the logs and see why the worker restarted.", "i'll"),
    ("I have what I need. I'm going to draft the summary.", "i'm going to"),
    ("Understood. I'll fix the paginator now.", "i'll"),
    ("Understood. I'll fix the paginator.", "i'll"),
    ("Got it. I'll update the README with the new flag.", "i'll"),
    ("Entendido. Voy a corregir el paginador.", "voy a"),
    ("Moving on to the parser.", "moving on to"),
    ("Moving on to the parser.\n\n## Next steps", "moving on to"),
    # ── A closing "Next: <step>" line, the progress note's own form (TD-5437) ──
    # Real turn endings that stopped with no tool call.
    (
        "I could not find it under the data folder.\n\nNext: Locate the actual session handoff "
        "file with `ls -la ~/.local/share/app/sessions*` to read the correct prior context.",
        "next:",
    ),
    (
        "I found `vision: true` on the fast tiers and `vision: false` on the local tiers. "
        "Next: enable `vision: true` on the local brain, worker, and validator tiers.",
        "next:",
    ),
    (
        "The stream stalls in the browser only.\n\nNext: Reproduce the office stream through "
        "the hub's WebSocket to separate a playback failure from a relay failure.",
        "next:",
    ),
    ("Next: `web_fetch https://example.com/products.json` to list the models.", "next:"),
    ("The parser is fixed. Next step: run the full suite.", "next:"),
    ("**Next:** rerun the migration on a copy of the database.", "next:"),
    ("Encontré el fallo. Siguiente paso: revisar los registros del nodo.", "next:"),
    ("Próximo paso: corregir el paginador.", "next:"),
    (
        "The relay is configured. The remaining work is ensuring the camera feeds actually "
        "reach those vision tools reliably.",
        "next:",
    ),
    ("Two files are done. The remaining step is to update the index.", "next:"),
    ("Next up: run the full suite.", "next:"),
    ("Next action: inspect the worker logs.", "next:"),
    ("NEXT STEP \u2014 rerun the migration test on a copy.", "next:"),
    ("Next step - fix the parser's date handling.", "next:"),
    ("The parser is fixed. The next step is to run the full suite.", "next:"),
    ("The only remaining step is to update the index.", "next:"),
    ("_Next:_ check the cache keys.", "next:"),
]

#: Replies that end the turn as they are.
MUST_NOT_TRIGGER = [
    # ── Offers, sign-offs, questions, finished work ─────────────────────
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
    "This will take a moment.",
    "If anything breaks, I'll fix it.",
    "The report is final. I'll wrap up.",
    "I'm done here, so I'll leave it there.",
    "Now I'll summarize what changed.",
    "I'll let you know when the nightly run finishes.",
    # ── Hand-backs and permission asks ──────────────────────────────────
    'Reply "yes" and I\'ll run it.',
    'Reply "yes" and I\'ll run it now.',
    "I'll run it after your go ahead.",
    "I'll run it now, after your go-ahead.",
    "The script is ready. I'll run it with your permission.",
    "Next I'll delete the cache, with your permission.",
    "Pick an option and I'll implement it.",
    "Two options are above. Pick one and I'll implement it next.",
    "Send me the log file and I'll look at it next.",
    "Paste the error here, then I'll dig in.",
    "Choose A or B; I'll apply it right after that.",
    "A quick yes and I'll push it now.",
    "Merge the branch and I'll tag the release next.",
    "Say the word and I'll start now.",
    "Just say go and I'll run it now.",
    "If you approve, I'll apply the patch now.",
    "Once approved, I'll deploy it next.",
    "I need your approval first. Then I'll deploy.",
    "I'll need your API key before the next step.",
    "I'm still working on it, but I'll need your password to go on.",
    "Once you confirm the path, next I'll copy the files.",
    "When you've reviewed the plan, I'll start on it right after that.",
    "Tell me which one and I'll do it now.",
    "Can you share the config? Next I'll compare it.",
    "Please restart the server. After that I'll run the check.",
    "The migration drops a column. Should I go on? Then I'll run it.",
    "Do you want me to continue now",
    "I can push now if you like.",
    "Reply with 1 or 2:\n\n1. Rebase\n2. Merge\n\nThen I'll do it.",
    "Grant access to the folder, and I'll index it next.",
    "Your move. Then I'll continue.",
    "Once I have the key, next I'll upload it.",
    "Pending approval, I'll deploy next.",
    "Answer the question above so I can continue; then I'll run it.",
    "Either option works; you choose. Then I'll build it.",
    "Next, you should run the migration; then I'll verify.",
    "I'll proceed once I hear back, and then I'll deploy.",
    "Hold on until the owner agrees; after that I'll merge.",
    "I'll defer to you now.",
    "Right now I'll have to decline.",
    "I'll be quiet now.",
    "I'll now end this session.",
    "I'm going to sign off now.",
    "Goodbye, I'll go now.",
    "We'll see. Now I will rest.",
    "I'll treat that as the rule now.",
    "Thank you! I'll take that into account now.",
    # ── Bare acknowledgements and habits ────────────────────────────────
    "Understood. I'll use tabs.",
    "Understood. I'll use tabs from now on.",
    "Got it \u2014 I'll keep the answers short.",
    "Sure, I'll skip the tests.",
    "Okay, I'll call it `parser_v2`.",
    "Noted. I will avoid force pushes.",
    "Will do. I'll stick to British spelling.",
    "Okay then, I'll use the second layout.",
    "All right, I'll go with your first idea then.",
    "Thanks for the correction. I'll treat it as final.",
    "Of course. I'll remember that now.",
    "Sure thing, I'll do that next time.",
    "Makes sense. I'll leave the file alone for now.",
    "Fine by me, I'll proceed that way.",
    "Absolutely, I'll continue in Spanish.",
    # ── Offers of availability and talk ─────────────────────────────────
    "I'll answer any follow-up questions.",
    "Now I'll answer any questions you have.",
    "Let me add one caveat: the numbers are estimates.",
    "Let me now be clear: nothing was deleted.",
    "Next I'll be around to review whatever comes back.",
    "I'm happy to take the next step now.",
    "Feel free to ask; I'll be ready then.",
    "I'll need about ten minutes next time.",
    "I'll review the next release notes when they exist.",
    "I'll keep an eye on it in the future.",
    "I'll look at it again next week.",
    # ── Summaries and status ────────────────────────────────────────────
    "Everything is working now.",
    "Logging now works as expected.",
    "All 40 tests are passing now.",
    "Passing now.",
    "Building now takes two minutes instead of nine.",
    "Testing is complete now.",
    "Nothing else is running now.",
    "The page loads correctly now, and the cache is warm.",
    "The bug is fixed. I'll note the cause: a stale lock.",
    "Done: the exporter handles empty rows now.",
    "I ran the next job and it passed.",
    "Before this change, the next run failed. Now it succeeds.",
    "The worker restarts cleanly now, so I'm finished.",
    "Summary:\n- parser fixed\n- docs updated\n- nothing left to do",
    "The release is tagged. Next up for the team: the changelog.",
    "Moved the settings. The app reads them from the new path now.",
    "The file is parsed and tested.\n\n## Next steps",
    "Done.\n\n### Moving on to the parser",
    # ── Drafted messages ────────────────────────────────────────────────
    "Here's a draft email:\n\nSubject: Status\n\nHi Sam,\n\nNext I'll send you the figures.",
    "Hi Sam,\n\nThe build is green. Next I'll ship it.\n\nBest,\nAlex",
    "Here is the reply you can send:\n\nThanks for waiting. I'll check the account now.",
    "Draft:\n\nI'm still working on the contract and will send it Friday.",
    "Subject: Delay\n\nNow I will review the invoice and respond.",
    "I wrote the note below.\n\nDear team,\n\nI'll now take over the rota.\n\nRegards,\nKim",
    "Next I'll send this email:\n\nHello Ana,\n\nThe files are attached.",
    "Running the export now.\n\nThanks,\nJo",
    "You could send this:\n\nI'm running the numbers now.",
    # ── Quoted text and code ────────────────────────────────────────────
    'The email you pasted says: "I\'ll send the contract tomorrow."',
    'Here is the command:\n\n```bash\necho "Next I\'ll deploy"\n```',
    "The log line reads 'next i'll retry' and nothing follows it.",
    "Her message was 'Now I will restart the node.'",
    "The ticket says \u2018I\u2019m still working on it\u2019.",
    "The banner text is \u201cRunning the tests now.\u201d",
    "The status string is `Next I'll sync`.",
    "> Next I'll migrate the table.\n\nThat was the earlier plan; it is done.",
    "The transcript ends like this:\n\n    next i'll rebuild the index",
    'They wrote:\n"Now I will check.\nThen I will report."',
    "| step | note |\n| --- | --- |\n| 1 | next i'll verify |",
    # ── Spanish ─────────────────────────────────────────────────────────
    "El valor es 3. Eso es todo lo que haré.",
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
    "Pásame el archivo y lo revisaré.",
    "Pasame el archivo y ahora lo revisaré.",
    "Perfecto, así lo haré.",
    "Entendido, usaré tabulaciones.",
    "Claro, lo haré así desde ahora en adelante.",
    "Desde luego, lo haré.",
    "Vale, haré el resumen más corto.",
    "Elige una opción y después la implementaré.",
    "Confírmame la ruta y luego copiaré los archivos.",
    "Envíame el registro; después lo analizaré.",
    "Si me das permiso, ahora voy a desplegarlo.",
    "Cuando me pases la clave, continuaré con el resto.",
    "Con tu permiso, ahora voy a borrar la caché.",
    "Lo ejecutaré después de tu aprobación.",
    "¿Quieres que siga? Después generaré la tabla.",
    "Di que sí y lo haré ahora.",
    "Avisa cuando esté listo y después lo probaré.",
    "Necesito la contraseña; luego continuaré.",
    "Una vez aprobado, ahora voy a desplegarlo.",
    "Tú dirás. Luego lo haré.",
    "Queda a tu elección; después lo implementaré.",
    "En cuanto lo confirmes, ahora voy a hacerlo.",
    "Ahora no haré nada más.",
    "Déjame saber cuál y luego lo haré.",
    "Contestaré cualquier duda después.",
    "Déjame añadir una advertencia: las cifras son estimadas.",
    "Ahora voy a explicarte el resultado.",
    "Por ahora lo dejaré como está.",
    "Hasta luego, estaré pendiente.",
    "Ahora todo funciona correctamente.",
    "Lo siguiente es lo que encontré: dos archivos duplicados.",
    "Lo revisaré la próxima vez.",
    "Aquí tienes el borrador del correo:\n\nHola Ana:\n\nAhora voy a revisar tu pedido.",
    "Hola Luis,\n\nA continuación voy a enviarte las cifras.\n\nUn saludo,\nMarta",
    "El mensaje dice «ahora voy a reiniciar el nodo».",
    # ── "Next:" and "remaining work" that are the person's, or nothing (TD-5437) ──
    "Next: send me the FCC ID from the back label.",
    "Next: you'll need to approve the change.",
    "Done.\n\nNext: your call on which camera to buy.",
    "Next: if you want, I can add the camera.",
    "Next: nothing, it's all done.",
    "Next: none. Everything passed.",
    "Next time: I'll remember that.",
    "Next steps for you: install the camera and connect it to Wi-Fi.",
    "The prompt template says 'Next: run the tests'.",
    "The remaining work is yours: install the camera.",
    "The remaining work is up to you.",
    "Next: pick an option and I'll implement it.",
    "Próximo paso: pásame la foto de la etiqueta.",
    "Siguiente paso: dime qué cámara prefieres.",
    # A step a person owns (TD-5437 review): shipping, deciding, anything
    # that cannot be undone, or a step that names the person.
    "Done \u2014 PR #123 is open and CI is green.\n\nNext: merge it once CI passes.",
    "All tests pass.\n\nNext: deploy to production.",
    "The fix is pushed to the branch.\n\nNext: review and merge the PR.",
    "Next: decide between option A and option B.",
    "Next: you can merge the PR.",
    "Next: the user needs to restart the app.",
    "Done.\n\nNext: the owner to review.",
    "Next: your review.",
    "**Next:** release notes (yours)",
    "Next: I'd suggest adding a cache.",
    "**Next:** two options:\n- Ship as is\n- Add caching first",
    "The remaining step is to approve and merge the PR.",
    "Next: `gh pr merge 123` to merge it.",
    "Next: restart the app to load it.",
    "Next: push the branch and open the PR.",
    "Vision is on for the fast tiers. Next: enable it on the local tiers, then restart the app.",
    # A status list, not a step.
    "## Status\n\n- Done: parser fix\n- Next: release notes",
    "Here's where things stand.\n\n- Done: parser fix\n- Next: run the release checks",
    # Nothing left, or not work at all.
    "Next: no further action needed.",
    "Next: not needed.",
    "Next: all set.",
    "Next: TBD",
    "Siguiente paso: no hay nada más.",
    "The remaining work is nothing major.",
    "The remaining work is being tracked in the backlog.",
    "The remaining work is being handled by the other session.",
    "The remaining work is something only you can do.",
    "The remaining work is during the maintenance window on Friday.",
    "The remaining work is waiting on the vendor's API key.",
    "The remaining work is to be done by the design team.",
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
    found = announced_next_step("I'll email the quarterly figures to the board now.")
    assert found == "i'll"


def test_no_reply_is_listed_twice() -> None:
    replies = [reply for reply, _ in MUST_TRIGGER] + MUST_NOT_TRIGGER
    assert len(replies) == len(set(replies))


@pytest.mark.parametrize(
    "reply",
    [
        "The migration is ready. Reply 'yes' and I'll run it.",
        "Say yes and I'll apply the patch.",
        "Confirm and I'll push the branch.",
        "With your approval I'll delete the old logs.",
        "Do you want me to proceed? I'll run it next.",
        "Responde 'sí' y lo ejecuto ahora.",
        "Con tu aprobación voy a borrar los registros.",
    ],
)
def test_a_permission_ask_never_triggers(reply: str) -> None:
    """TD-5428 review: a hand-back waits for the person, it is never nudged."""
    assert announced_next_step(reply) is None
