"""Which last words of a reply are a promise, and which only look like one (promise.py).

A turn that made no call and ends with a promise is asked for the work. An ordinary
answer that is taken for one costs a call for nothing.
"""

from __future__ import annotations

import time

import pytest

from tstd.goal_end import says_go_on
from tstd.promise import says_next

PROMISES = [
    "I'll build it now.",
    "I'm going to fix the header.",
    "Let me check the file.",
    "On it.",
    "Voy a arreglarlo.",
    "Lo haré ahora.",
    "Ahora lo arreglo.",
    "Me pongo con ello.",
    "I'll check the weather for tomorrow.",
    "Let me look at today's log.",
    "Let me check tomorrow's calendar.",
    "I'll go through Monday's sales first.",
    "I'll keep working on the header.",
    "I'll use the browser to check the page.",
    'I\'ll change the title to "Home" now.',
    "Let me run `npm test` first.",
    "The error message says:\n\n`port in use`\n\nI'll change the port now.",
    "The error message is clear: the port is taken. I'll change it now.",
    "Next step: I'll run the tests.",
    "Here's the plan: I'll start with the header, then the footer.",
    "Quick update: the page is built. Now I'll add the switch.",
    "After that I'll run the tests.",
    "In the meantime I'll look at the log.",
    "Working on it.",
    "Will do!",
    "Starting with the header, then the footer.",
    "Got it, fixing that now. I'll update the file.",
    "I'm going to rewrite the parser so that it accepts both forms.",
    "Good catch, I'll take a look.",
    "Okay, let's go.",
    "Let me check if the file exists.",
    'You said "make it blue". I\'ll do that.',
    "Here is a draft:\n\n---\nHi Ana,\n\nthe numbers are ready.\n\nBest,\nSam\n---\n\n"
    "I'll save it to drafts now.",
    "I'll add the hours, with a placeholder for the number until Monday.",
    "I'll stop the old server and start the new one.",
    "I'll keep the header and rewrite the rest.",
    "Let me add that to the file.",
    "Voy a revisar los correos de hoy.",
    "Primero revisaré el archivo.",
    "Pondré el botón en la cabecera.",
    "Ahora mismo lo reviso.",
    "Enseguida lo corrijo.",
    "Usaré el navegador para comprobar la página.",
    "Vale, lo arreglo ahora.",
    "Saldré a buscar el error en los registros.",
    "Déjame ver si el archivo existe.",
    "Generaré la tabla ahora.",
    # What comes next, with nobody named who does it.
    "Okay, next is summary.md.",
    "Next up is the chart.",
    "The table is written, next is the summary.",
    "Great. summary.md and chart.svg are next.",
    "The table is written; the summary is next.",
    "The chart comes next.",
    "Moving on to summary.md.",
    "Okay, moving on to the summary, then the chart.",
    "Continuing with the summary.",
    "Proceeding with step 2.",
    "Now on to the chart.",
    "Vale, sigo con el resumen.",
    "Ahora paso a la gráfica.",
    "Lo siguiente es el resumen.",
    "El resumen es lo siguiente.",
]

ORDINARY = [
    "Got it. I'll use metric units from now on.",
    "Understood, I'll answer in Spanish from here on.",
    "Noted. I'll avoid em dashes in this chat.",
    "Understood. I'll ask before I delete anything.",
    "Starting with Python 3.6, you can use f-strings.",
    "Starting a new branch for this is a good idea.",
    "Working on two branches at once is fine as long as you commit often.",
    "Beginning in 2024, the API returns JSON by default.",
    "Here is a draft:\n\nHi Ana,\n\nthe numbers are ready. I'll send the report on Monday.",
    'You could write: "I\'ll call you tomorrow."',
    'In English that is: "I\'m going to the store."',
    'The error means the process said "I\'m going to exit" and then did.',
    "In that chapter Pip says: I will go to London.",
    "I would start with the login page.",
    "For a first version, let's build only the login page, and leave the rest for later.",
    "Short version: it is a cache. Let me explain with an example: a library keeps popular "
    "books at the desk.",
    "Let me add that this only works on Linux.",
    "Let me be clear: the data is gone.",
    "I'm an AI, so I will make mistakes; check the numbers.",
    "I can't open that page, so I'll rely on what you pasted.",
    "The file stays as it is. I'll leave it alone.",
    "Good choice. I'll keep the blue header.",
    "Thanks, I'll remember that.",
    'The guard looks up. "I will let you pass," he says.',
    "Your update for the standup: Yesterday I fixed the login. Today I'll write the tests.",
    'Commit message: "Starting the server no longer needs a config file".',
    "As a user I will see my last three orders on the home page.",
    "You're welcome! I'll be here.",
    "You're welcome, happy to help.",
    "Okay, I'll wait for your files.",
    "Okay, I'll stop here.",
    "Okay, I won't touch it.",
    "Your vow could end with: I will love you always.",
    "The plan is on the list. Today is the login, then I'm going to the dashboard tomorrow.",
    "Para la cena puedes hacer un puré.",
    "El autor del libro es André.",
    "Entendido, usaré unidades métricas a partir de ahora.",
    "De acuerdo, te responderé siempre en español.",
    "Vale, evitaré las rayas en este chat.",
    "Entendido, te preguntaré antes de borrar algo.",
    "Aquí tienes un borrador:\n\nHola Ana:\n\nLos números están listos. "
    "El lunes te enviaré el informe.",
    "En español es: «Voy a la tienda».",
    "En español se dice: «Mañana iré al cine».",
    "En español se dice: «Voy a comprar pan».",
    "La primera persona del futuro de hablar es hablaré.",
    "Gracias, lo recordaré.",
    "Gracias, lo tendré en cuenta.",
    "Muy bien, lo dejaré como está.",
    "El presente de empezar en primera persona es empiezo.",
    "El archivo ya lo tengo, está en la carpeta docs.",
    "Los datos ya los cargo cada noche con el script.",
    "Sí, ya la veo: es la línea 12.",
    "De nada, aquí estaré.",
    "De acuerdo, pararé aquí.",
    "La mejor cafetería cerca es el Café Bistré.",
    "Vale, esperaré.",
    "I'll always show the units.",
    "Going forward I'll keep answers short.",
    "I'll be careful with that file.",
    "I'll stick to the short form.",
    "I'll send you the numbers tomorrow.",
    "Tomorrow I'll be in the office.",
    "Next week I will present the results.",
    "On Friday I'm going to the dentist.",
    "The line `I'll be back` is from a film.",
    "A polite form is 'I will let you know'.",
    "> I'll get back to you soon.",
    "Message for the team: I'll be late for the call.",
    "Here's a text you can post:\n\nI'm going to run a marathon this spring.",
    "As an admin I'll see all accounts.",
    "The status means that I will retry.",
    "Starting in version 2, the flag is gone.",
    "Starting early gives you more time.",
    "Working on one thing at a time helps.",
    "I'll ask you first.",
    "I will not be able to open it.",
    "Let me say it plainly: no.",
    "Hi Tom,\n\nthanks for the mail. I'll get back to you soon.\n\nBest,\nSam",
    "Ya preparé el archivo.",
    "Encontré el error en la línea 12.",
    "Comparé los dos archivos y son iguales.",
    "Cerré la pestaña.",
    "El bistró se llama Paré.",
    "De ahora en adelante usaré euros.",
    "Mañana iré al banco.",
    "El viernes voy a presentar los resultados.",
    "Siempre pondré las unidades.",
    "Mantendré el azul.",
    "Me quedaré aquí.",
    "Asunto: Reunión\n\nEstimada Ana:\n\nVoy a llegar tarde.\n\nSaludos,\nSam",
    "Lo tengo ya.",
    "Next is your turn.",
    "Your review is next.",
    "What comes next is up to you.",
    "I don't know who is next.",
    "Next is Monday.",
    "The next step is to run `npm start`.",
    "The table is next to the window.",
    "Moving on to a new phone is easy with a backup.",
    "Continuing with the old version is fine.",
    "Te lo explico paso a paso.",
    "Lo siguiente es que me digas el color.",
    "Lo siguiente es tu decisión.",
]

#: Not to be told from a promise by its words: it costs a call.
ASKED_FOR_NOTHING = ["No puedo abrir esa página, así que usaré lo que pegaste."]


#: German, French and Portuguese, and two English forms (TD-5580).
OTHER_PROMISES = [
    "I'm moving on to the price table.",
    "I am now moving on to the price table.",
    "I'm continuing with the tests.",
    "Ich mache jetzt mit der Preistabelle weiter.",
    "Als Nächstes baue ich die Preistabelle.",
    "Ich werde jetzt die Tabelle bauen.",
    "Als Nächstes werde ich die Tests schreiben.",
    "Die Seite steht. Ich beginne mit der Tabelle.",
    "Jetzt schreibe ich die Tests.",
    "Weiter mit der Preistabelle.",
    "Weiter geht's mit der Preistabelle.",
    "Lass mich die Tests ausführen.",
    "Als Nächstes kommt die Preistabelle.",
    "Ich kümmere mich jetzt um die Tabelle.",
    "Je vais maintenant créer le tableau des prix.",
    "Ensuite, je passe au tableau des prix.",
    "Je m'en occupe.",
    "Je commence par le tableau.",
    "Maintenant, je crée le tableau.",
    "Je créerai ensuite le tableau.",
    "Laissez-moi vérifier les tests.",
    "Passons au tableau des prix.",
    "Je vais d'abord lire le fichier.",
    "Je passe maintenant aux tests.",
    "Ensuite vient le tableau des prix.",
    "Agora vou criar a tabela de preços.",
    "Vou passar para a tabela de preços.",
    "Vou agora corrigir o rodapé.",
    "Em seguida criarei a tabela.",
    "Deixe-me verificar os testes.",
    "Passo agora para a tabela.",
    "Continuo com a tabela de preços.",
    "A seguir vem a tabela de preços.",
    "A página está pronta. Vou executar os testes. Isso leva um minuto.",
    "J'ajouterai ensuite le tableau.",
    "Je vais l'ajouter au tableau.",
    "Je le corrigerai maintenant.",
    "Die Seite steht. Danach schreibe ich die Tests.",
    "Dann \u00e4ndere ich noch die \u00dcberschrift.",
    "La page est l\u00e0. Puis j'ajouterai le tableau.",
    "Ensuite, je corrige le pied de page.",
]

#: And what only looks like one there.
OTHER_ORDINARY = [
    "Die Tabelle ist fertig.",
    "Jetzt sehe ich den Fehler nicht mehr.",
    "Jetzt habe ich alles.",
    "Ich warte jetzt auf deine Antwort.",
    "Sag mir Bescheid, dann baue ich die Tabelle.",
    "Wenn du willst, baue ich als Nächstes die Tabelle.",
    "Ich werde das nicht ändern.",
    "Morgen baue ich die Tabelle.",
    "Ab jetzt schreibe ich alles auf Deutsch.",
    "Die Seite der Bäckerei ist online.",
    "Lass mich wissen, ob es passt.",
    "Die neue Metzgerei.",
    "Soll ich die Tabelle bauen?",
    "Ich werde morgen kommen.",
    "Le tableau est prêt.",
    "Je ne vais pas changer cela.",
    "Dites-moi si je dois continuer.",
    "Si vous voulez, je vais créer le tableau.",
    "Désormais, je répondrai en français.",
    "Demain, je vais créer le tableau.",
    "Je vais bien.",
    "Maintenant, je vois tout.",
    "J'ai créé le tableau.",
    "Je reste à votre disposition.",
    "Dès que vous confirmez, je passe au tableau.",
    "A tabela está pronta.",
    "Não vou mudar isso.",
    "Se você quiser, vou criar a tabela.",
    "Me avise se quiser mais.",
    "A partir de agora vou responder em português.",
    "Amanhã vou criar a tabela.",
    "Agora tudo funciona.",
    "Criei a tabela passo a passo.",
    "Quando você confirmar, vou criar a tabela.",
    "In German: Ich werde das Paket schicken.",
    "Here is the French text: Je vais créer le tableau.",
    "The letter:\n\nLiebe Anna,\nich werde dich besuchen.\nViele Grüße,\nTom",
    "„Ich werde kommen“ steht im Brief.",
    # How something works, or is done now (TD-5605).
    "Ich nutze jetzt SQLite statt JSON.",
    "Ich verwende jetzt den neuen Schl\u00fcssel.",
    "Die Funktion beginnt bei null. Dann addiere ich die Steuer.",
    "Ich werde oft gefragt, ob das geht.",
    "Wenn der Test fehlschl\u00e4gt, werde ich benachrichtigt.",
    "Je commence toujours par lire le fichier.",
    "Je continue de recommander SQLite.",
    "Je passe \u00e0 la ligne apr\u00e8s chaque mot, comme demand\u00e9.",
    "Puis je fais la somme des lignes.",
    "I'm moving on.",
    "I moved on to the price table.",
]

#: A message that is nothing but this goes on with the open work.
GO_ON_IN_SPANISH = [
    "sigue",
    "siga",
    "continúa",
    "continua",
    "Continúa.",
    "continúe",
    "prosigue",
    "Sí, sigue",
    "sí sigue por favor",
    "sigue, por favor",
    "adelante con el plan",
    "continúa con el trabajo",
    "sigue con eso",
    "sigue donde lo dejaste",
    "continúa desde donde te quedaste",
    "termina el resto",
    "termínalo",
    "sigue adelante",
    "sigue con los siguientes pasos",
    "¡Sigue!",
    "Sigue, gracias",
]

#: "adelante" and "sí" may answer something else, as "go ahead" and "yes" do.
NOT_GOING_ON = [
    "adelante",
    "sí, adelante",
    "sí",
    "sigue los pasos del correo",
    "sigue sin funcionar",
    "continúa el error",
    "el error continúa",
    "vale",
    "ok, sigue",
    "sigue con el logo nuevo",
    "sigues?",
    "siguen",
    "continuamos mañana",
]


@pytest.mark.parametrize("reply", PROMISES + ASKED_FOR_NOTHING)
def test_a_promise(reply: str) -> None:
    assert says_next(reply)


@pytest.mark.parametrize("reply", ORDINARY)
def test_an_ordinary_answer(reply: str) -> None:
    assert not says_next(reply)


@pytest.mark.parametrize("reply", OTHER_PROMISES)
def test_a_promise_in_another_language(reply: str) -> None:
    assert says_next(reply)


@pytest.mark.parametrize("reply", OTHER_ORDINARY)
def test_an_ordinary_answer_in_another_language(reply: str) -> None:
    assert not says_next(reply)


def test_a_very_long_sentence_is_read_at_once() -> None:
    began = time.monotonic()
    for word in ("ich", "je vais", "vou", "jetzt", "morgen", "je le"):
        says_next(f"{word} " * 20_000)
    assert time.monotonic() - began < 10


@pytest.mark.parametrize("message", GO_ON_IN_SPANISH)
def test_spanish_words_for_going_on(message: str) -> None:
    assert says_go_on(message)


@pytest.mark.parametrize("message", NOT_GOING_ON)
def test_spanish_words_that_say_something_else(message: str) -> None:
    assert not says_go_on(message)
