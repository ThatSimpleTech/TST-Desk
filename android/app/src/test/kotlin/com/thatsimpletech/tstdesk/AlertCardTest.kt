package com.thatsimpletech.tstdesk

import com.thatsimpletech.tstdesk.StandInComputer.Companion.question
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** TD-5599: what a notice shows, and what comes before a press on it counts. The two rules of the person's own are in here. */
class AlertCardTest {
    private val androids = 26..36

    private fun AlertCard.has(which: AlertButton) = buttons.any { it.which == which }
    private fun AlertCard.way(which: AlertButton) = buttons.single { it.which == which }.way

    @Test
    fun approveNeverGoesOutWithoutTheUnlock() {
        for (sdk in androids) {
            val card = alertCard(question(), null, rows = 1.0, sdk)
            // Android 8 to 11 have no button that asks, so the app does it itself.
            assertEquals("Android $sdk", if (sdk < 31) PressWay.APP_UNLOCKS else PressWay.ANDROID_UNLOCKS, card.way(AlertButton.APPROVE))
            assertEquals("Android $sdk", PressWay.AT_ONCE, card.way(AlertButton.DENY))
            assertEquals("Android $sdk", PressWay.OPENS_CHAT, card.way(AlertButton.OPEN))
        }
    }

    @Test
    fun anUnlockThatDidNotHappenApprovesNothing() {
        assertTrue(approvesAfter(UnlockAnswer.DONE, locked = false))
        assertFalse(approvesAfter(UnlockAnswer.CANCELLED, locked = true))
        // Somebody pressed "back": no approval, whatever the lock says by then.
        assertFalse(approvesAfter(UnlockAnswer.CANCELLED, locked = false))
        assertFalse(approvesAfter(UnlockAnswer.ERROR, locked = true))
        // What a phone answers that was unlocked already.
        assertTrue(approvesAfter(UnlockAnswer.ERROR, locked = false))
    }

    @Test
    fun approveStandsOnlyUnderALineThatIsWhole() {
        for (sdk in androids) {
            assertTrue(alertCard(question(), null, rows = 10.0, sdk).has(AlertButton.APPROVE))
            for ((alert, rows) in listOf(
                question() to 10.01,
                question().copy(text = "a".repeat(WHOLE_CHARS + 1)) to 1.0,
                question().copy(text = "npm publish\nrm -rf ~") to 1.0,
                question().copy(text = "") to 0.0,
            )) {
                for (note in listOf(null, AlertWords.NOT_CONFIRMED)) {
                    val card = alertCard(alert, note, rows, sdk)
                    assertFalse("${alert.text} in $rows rows", card.has(AlertButton.APPROVE))
                    assertTrue(card.has(AlertButton.DENY))
                }
            }
        }
    }

    @Test
    fun aPopUpWithApproveHasTheCommandInItsOneLine() {
        val short = alertCard(question(), null, rows = 1.0, sdk = 35)
        assertEquals(NoticeKind.NEEDS_YOU, short.kind)
        assertEquals(question().text, short.line)
        // Both ring without a pop-up: the pop-up would cut the first, and have other words than the command in the second.
        assertEquals(NoticeKind.NEEDS_YOU_LONG, alertCard(question(), null, rows = 1.01, sdk = 35).kind)
        val answered = alertCard(question(), AlertWords.NOT_CONFIRMED, rows = 1.0, sdk = 35)
        assertEquals(NoticeKind.NEEDS_YOU_LONG, answered.kind)
        assertEquals("${question().text}\n${AlertWords.NOT_CONFIRMED}", answered.whole)
    }

    @Test
    fun whatBecameOfAPressIsSeenAlsoWithTheLongerCommandsOff() {
        val off = setOf(NoticeKind.NEEDS_YOU_LONG)
        val told = alertCard(question(), "Not sent. ${AlertWords.IS_TAILSCALE_ON}", rows = 1.0, sdk = 35, off)
        assertEquals(NoticeKind.NEEDS_YOU, told.kind)
        // It can pop up there, and the command is not in its one line.
        assertFalse(told.has(AlertButton.APPROVE))
        assertTrue(told.has(AlertButton.DENY) && told.has(AlertButton.OPEN))
        // Without a press it stays what the person has turned off, and the other kinds are as ever.
        assertEquals(NoticeKind.NEEDS_YOU_LONG, alertCard(question(), null, rows = 2.0, sdk = 35, off).kind)
        assertEquals(alertCard(question(), null, rows = 1.0, sdk = 35), alertCard(question(), null, rows = 1.0, sdk = 35, off))
    }

    @Test
    fun theSwitchNamesTheKindsThatAreOff() {
        assertEquals("", AlertWords.hidden(emptySet()))
        assertEquals(" Android hides \"Needs you\".", AlertWords.hidden(setOf(NoticeKind.NEEDS_YOU)))
        assertEquals(
            " Android hides \"Needs you, longer commands\" and \"Finished or failed\".",
            AlertWords.hidden(setOf(NoticeKind.NEEDS_YOU_LONG, NoticeKind.ENDINGS)),
        )
    }

    @Test
    fun rowsAreHalfTheSmallerSideOfTheScreen() {
        assertEquals(1.0, rowsOf(width = 206f, smallerSide = 412), 0.0)
        assertEquals(10.0, rowsOf(width = 2060f, smallerSide = 412), 0.0)
    }

    @Test
    fun aCallWithItsArgumentsHasApproveAndDoesNotPopUp() {
        assertEquals("one line as before", 1.5, rowsOf(listOf(309f), smallerSide = 412), 0.0)
        val rows = rowsOf(listOf(206f, 20f, 250f), smallerSide = 412)
        assertEquals("each line begins a row", 4.0, rows, 0.0)
        val text = "Use send message of Slack\nchannel: general\ntext: Hello"
        val card = alertCard(question().copy(text = text), null, rows, sdk = 35)
        assertTrue(card.has(AlertButton.APPROVE))
        assertEquals(text, card.whole)
        // A pop-up would show the first line alone above the buttons.
        assertEquals(NoticeKind.NEEDS_YOU_LONG, card.kind)
    }

    @Test
    fun noTwoButtonsShareAnAddress() {
        val alerts = listOf(
            question("a1"),
            question("a2").copy(call = "other"),
            question("a3").copy(chat = "other"),
            // Names that would run into one another without their edges.
            question("a4").copy(chat = "a/b", call = "c"),
            question("a5").copy(chat = "a", call = "b/c"),
            question("a6").copy(chat = "a b", call = "c"),
            question("a7").copy(chat = "a+b", call = "c"),
        )
        val addresses = alerts.flatMap { alert -> alertCard(alert, null, 1.0, 35).buttons.map { it.address } }
        assertEquals(addresses.size, addresses.toSet().size)
        assertNotEquals(alertAddress("wiped", "s1", "a1"), alertAddress("wiped", "s1", "a2"))
    }

    @Test
    fun openLeadsToTheAlertsOwnChat() {
        val open = alertCard(question(), null, 1.0, 35).buttons.single { it.which == AlertButton.OPEN }
        assertEquals(question().chat, chatToOpen(open.address))
        assertEquals("job:7.x", chatToOpen(chatAddress("job:7.x", "a1")))
        // An alert without a chat opens the app alone.
        assertEquals(null, chatToOpen(chatAddress("", "a1")))
        // A press is no address to open.
        assertEquals(null, chatToOpen(alertAddress("approve", "s1", "c1")))
    }
}
