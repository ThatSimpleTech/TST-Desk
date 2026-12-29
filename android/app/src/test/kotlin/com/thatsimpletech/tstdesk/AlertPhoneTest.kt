package com.thatsimpletech.tstdesk

import android.content.Context
import com.thatsimpletech.tstdesk.StandInComputer.Companion.question
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * TD-5599: the alerts' Android side, on [StandInPhone]. [AlertCardTest] holds
 * what is decided; this holds that the phone's own classes do it.
 */
class AlertPhoneTest {
    private fun on(android: Int = 35, test: StandInPhone.() -> Unit) = StandInPhone(android).use(test)

    private fun StandInPhone.show(vararg alerts: Alert) = AlertNotices(context).let { up -> alerts.forEach { up.show(it, null, false) } }

    private val StandInPhone.approved get() = sent.filter { it.action == ACTION_APPROVE }.map { Alert.of(it.getStringExtra(EXTRA_ALERT))!!.id }

    // ── The unlock ───────────────────────────────────────────────────────

    @Test
    fun fromAndroid12OnApproveHasAndroidsOwnUnlock() {
        for (android in listOf(31, 35)) on(android) {
            show(question())
            assertTrue("Android $android", button("a1", AlertButton.APPROVE)!!.unlocks)
            assertFalse(button("a1", AlertButton.DENY)!!.unlocks)
            assertFalse(button("a1", AlertButton.APPROVE)!!.actionIntent.opensActivity)
        }
    }

    @Test
    fun beforeAndroid12ApproveWaitsForTheUnlock() {
        for (android in listOf(26, 27, 30)) on(android) {
            lock.locked = true
            show(question())
            press("a1", AlertButton.APPROVE)
            assertTrue("Android $android", approved.isEmpty())
            lock.locked = false
            lock.asked.onDismissSucceeded()
            assertEquals(listOf("a1"), approved)
            assertTrue(opened.single().finished)
        }
    }

    @Test
    fun beforeAndroid12AnUnlockThatDidNotHappenApprovesNothing() = on(30) {
        lock.locked = true
        show(question())
        press("a1", AlertButton.APPROVE)
        lock.asked.onDismissCancelled()
        press("a1", AlertButton.APPROVE)
        lock.asked.onDismissError()
        assertTrue(approved.isEmpty())
        assertTrue(opened.size == 2 && opened.all { it.finished })
        // An unlocked phone answers "error" too when it is asked.
        lock.locked = false
        lock.asked.onDismissError()
        assertEquals(listOf("a1"), approved)
    }

    @Test
    fun anUnlockedPhoneApprovesAtOnceAndDenyNeverAsks() = on(30) {
        show(question())
        press("a1", AlertButton.APPROVE)
        assertEquals(listOf("a1"), approved)
        lock.locked = true
        press("a1", AlertButton.DENY)
        assertEquals(listOf(ACTION_APPROVE, ACTION_DENY), sent.map { it.action })
        assertNull(lock.asked)
    }

    // ── The whole line ───────────────────────────────────────────────────

    @Test
    fun noApproveUnderATextThatThisPhoneCuts() = on {
        // 7 pixels a letter here, 206 pixels a row: 29 letters are one row.
        show(question("one", "a".repeat(29)), question("two", "a".repeat(30)))
        assertEquals("needs_you", shown("one")!!.channel)
        assertEquals("needs_you_long", shown("two")!!.channel)
        assertNotNull(button("two", AlertButton.APPROVE))
        // The same hundred letters on a very small screen are more than it shows unfolded.
        Context.resources.displayMetrics.widthPixels = 120
        try {
            show(question("cut", "a".repeat(WHOLE_CHARS)))
        } finally {
            Context.resources.displayMetrics.widthPixels = 412
        }
        assertNull(button("cut", AlertButton.APPROVE))
        assertNotNull(button("cut", AlertButton.DENY))
    }

    @Test
    fun theWholeCommandStandsInTheNotice() = on {
        val alert = question(text = "npm publish --dry-run --tag beta --access public")
        val up = AlertNotices(context)
        up.show(alert, null, false)
        assertEquals(alert.text, shown("a1")!!.whole)
        assertEquals(alert.text, shown("a1")!!.line)
        up.show(alert, AlertWords.NOT_CONFIRMED, true)
        assertEquals("${alert.text}\n${AlertWords.NOT_CONFIRMED}", shown("a1")!!.whole)
        // The last words have no buttons any more.
        up.say(alert, "Denied on the computer.")
        assertTrue(shown("a1")!!.actions.isEmpty())
    }

    // ── Which button is which ────────────────────────────────────────────

    @Test
    fun eachButtonAnswersItsOwnQuestion() {
        for (android in listOf(30, 35)) on(android) {
            show(question("a1"), question("a2"), question("a3"))
            press("a1", AlertButton.APPROVE)
            press("a2", AlertButton.APPROVE)
            assertEquals("Android $android", listOf("a1", "a2"), approved)
            assertEquals("tstdesk-alert://open/chat-1/a1", button("a1", AlertButton.OPEN)!!.actionIntent.intent.data.toString())
            assertEquals("tstdesk-alert://open/chat-1/a3", shown("a3")!!.opens.intent.data.toString())
        }
    }

    // ── With a computer: the receiver, the desk, the service ─────────────

    private fun withComputer(test: StandInPhone.(StandInComputer) -> Unit) = StandInComputer().use { computer ->
        on {
            receives = true
            switchOn(computer)
            test(computer)
        }
    }

    @Test
    fun aPressOnTheNoticeReachesTheComputer() = withComputer { computer ->
        computer.open = listOf(question("a1"), question("a2"))
        wake(ACTION_OPENED)
        until("both are up") { shown("a1") != null && shown("a2") != null }
        val line = computer.next()
        press("a2", AlertButton.APPROVE)
        assertEquals("call-a2", line.heard("approve").getString("tool_call_id"))
        press("a1", AlertButton.DENY)
        assertEquals("call-a1", line.heard("deny").getString("tool_call_id"))
        until("Android has its broadcasts back") { android.content.BroadcastReceiver.waiting.get() == 0 }
    }

    @Test
    fun onALockedPhoneNobodyElseCanSendTheButtonsPress() = withComputer { computer ->
        computer.open = listOf(question())
        wake(ACTION_OPENED)
        until("it is up") { shown("a1") != null }
        val line = computer.next()
        lock.locked = true
        // What a program with access to the notices can do: Android's own unlock is not asked for here.
        button("a1", AlertButton.APPROVE)!!.actionIntent.send()
        until("the notice says why") { shown("a1")?.line == AlertWords.UNLOCK_FIRST }
        press("a1", AlertButton.DENY)
        line.heard("deny")
        assertTrue(line.texts.none { it.getString("type") == "approve" })
    }

    @Test
    fun switchedOffNothingGoesOutAndNothingWakesThePhone() = withComputer { computer ->
        computer.open = listOf(question())
        wake(ACTION_OPENED)
        until("it is up") { shown("a1") != null }
        assertNotNull(alarms.next)
        val approve = button("a1", AlertButton.APPROVE)!!.actionIntent
        val line = computer.next()
        AlertSwitch.turnOff(context)
        assertTrue(notices.up.isEmpty())
        // The press was on its way when the switch went off.
        approve.send()
        line.ended.poll(3, java.util.concurrent.TimeUnit.SECONDS)
        assertTrue(line.texts.none { it.getString("type") == "approve" })
        assertNull(computer.lines.poll())
        assertNull(alarms.next)
    }

    @Test
    fun whatThePersonWipesAwayStaysAwayAndWhatAndroidTookComesBack() = withComputer { computer ->
        computer.open = listOf(question("a1"), question("a2"))
        wake(ACTION_OPENED)
        until("both are up") { shown("a1") != null && shown("a2") != null }
        wipe("a1")
        synchronized(notices) { notices.up.remove("a2") }
        wake(ACTION_LOOK)
        until("a2 is back") { shown("a2") != null }
        assertNull(shown("a1"))
        // After a restart of the phone nothing is up, and what is still open rings again.
        synchronized(notices) { notices.up.clear() }
        wake("android.intent.action.BOOT_COMPLETED")
        until("both are up again") { shown("a1") != null && shown("a2") != null }
    }

    // ── The kinds of notice in Android's settings ────────────────────────

    private val long = question("long", "a".repeat(60))
    private val short = question("short")
    private val ending = StandInComputer.ending("end")

    private fun StandInComputer.Line.confirmed() = heard("alert_seen").getJSONArray("ids").map(Any::toString)

    @Test
    fun withTheLongerCommandsOffTheSwitchSaysSoAndNobodyIsToldTheyWereSeen() = withComputer { computer ->
        turn(NoticeKind.NEEDS_YOU_LONG, on = false)
        computer.open = listOf(long, short, ending)
        wake(ACTION_OPENED)
        until("the others are up") { shown("short") != null && shown("end") != null }
        assertEquals(listOf("short", "end"), computer.next().confirmed())
        assertEquals("Alerts are on. Android hides \"Needs you, longer commands\".", told().getString("line"))
        assertFalse("the page offers Android's settings", told().getBoolean("notices"))
        // Turned on again, the question that still waits comes.
        turn(NoticeKind.NEEDS_YOU_LONG, on = true)
        wake(ACTION_OPENED)
        until("the long one is up") { shown("long") != null }
        assertEquals("Alerts are on.", told().getString("line"))
        assertTrue(told().getBoolean("notices"))
    }

    @Test
    fun withTheQuestionsOffTheEndingsStillCome() = withComputer { computer ->
        turn(NoticeKind.NEEDS_YOU, on = false)
        computer.open = listOf(short, ending)
        wake(ACTION_OPENED)
        until("the ending is up") { shown("end") != null }
        assertEquals(listOf("end"), computer.next().confirmed())
        assertEquals("Alerts are on. Android hides \"Needs you\".", told().getString("line"))
    }

    @Test
    fun endingsThatThePersonHasSilencedAreNoNewsLaterAndLeaveNoButtons() = withComputer { computer ->
        turn(NoticeKind.ENDINGS, on = false)
        computer.open = listOf(short, ending)
        wake(ACTION_OPENED)
        until("the question is up") { shown("short") != null }
        val line = computer.next()
        assertEquals(listOf("short", "end"), line.confirmed())
        assertEquals("Alerts are on. Android hides \"Finished or failed\".", told().getString("line"))
        assertTrue("nothing the person needs is missing", told().getBoolean("notices"))
        press("short", AlertButton.APPROVE)
        line.heard("approve")
        line.say(StandInComputer.over("short", "denied", "Denied on the computer."))
        until("its last words have no place, but it is over") { shown("short") == null }
    }

    @Test
    fun withEveryKindOffThereIsNoLine() = withComputer { computer ->
        NoticeKind.entries.forEach { turn(it, on = false) }
        wake(ACTION_OPENED)
        until("it says so") { AlertStanding(alertsFolder(context)).read() == LinkState.NO_NOTICES }
        assertNull(computer.lines.poll())
        assertEquals("Android doesn't let TST Desk show alerts.", told().getString("line"))
        assertFalse(told().getBoolean("notices"))
    }

    @Test
    fun theServiceIsInFrontAndLooksWhenTheNetworkChanges() = withComputer { computer ->
        allowService()
        wake(ACTION_OPENED)
        val service = service!!
        assertNotNull(service.front)
        until("the quiet notice says so") { shown(AlertNotices.QUIET_ID.toString())?.title == "Alerts are on" }
        // Now, and not with the next alarm, it asks whether the line still lives.
        val line = computer.next()
        assertEquals(2, networks.listeners.size)
        for (listener in networks.listeners) {
            val before = line.pings.size
            // Again and again, because a look that is still going on takes the next one in.
            until("it has asked the line") { listener.onAvailable(android.net.Network()); Thread.sleep(5); line.pings.size > before }
        }
        AlertSwitch.turnOff(context)
        assertTrue(service.stopped)
        assertTrue(networks.listeners.isEmpty())
        assertTrue(notices.up.isEmpty())
    }

    @Test
    fun aPhoneTheComputerNoLongerKnowsSaysItOnce() = StandInComputer(key = "another").use { computer ->
        on {
            receives = true
            switchOn(computer)
            wake(ACTION_OPENED)
            until("it says so") { notices.up.values.any { it.title == AlertWords.REFUSED } }
            until("nothing wakes the phone any more") { alarms.next == null }
            notices.cancelAll()
            wake(ACTION_OPENED)
            until("it has asked again") { computer.lines.size == 2 && android.content.BroadcastReceiver.waiting.get() == 0 }
            assertTrue(notices.up.isEmpty())
            assertNull(alarms.next)
            // The page has dropped the key by now. The phone needn't call any more to know it.
            switchOn(computer, token = "")
            repeat(2) {
                wake(ACTION_OPENED)
                until("it has looked") { android.content.BroadcastReceiver.waiting.get() == 0 }
                assertNull(alarms.next)
            }
            assertEquals(2, computer.lines.size)
        }
    }
}
