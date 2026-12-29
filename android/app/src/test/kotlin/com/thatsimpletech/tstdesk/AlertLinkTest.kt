package com.thatsimpletech.tstdesk

import com.thatsimpletech.tstdesk.StandInComputer.Companion.ending
import com.thatsimpletech.tstdesk.StandInComputer.Companion.listed
import com.thatsimpletech.tstdesk.StandInComputer.Companion.one
import com.thatsimpletech.tstdesk.StandInComputer.Companion.over
import com.thatsimpletech.tstdesk.StandInComputer.Companion.question
import com.thatsimpletech.tstdesk.StandInComputer.Companion.tooLate
import com.thatsimpletech.tstdesk.StandInComputer.Companion.tooLateInWords
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * TD-5599: what the phone does with alerts and presses, over a real socket to
 * a computer played by [StandInComputer]. Only the waits are shorter here.
 */
class AlertLinkTest {
    /** The phone around the link: what its notices show, and how often each rang. */
    private class Phone(@Volatile var saved: Saved) : AlertPlace {
        class Up(val alert: Alert, val note: String?, val unsure: Boolean)

        @Volatile var notices = true
        @Volatile override var vpn = false
        @Volatile override var anew = false
        @Volatile override var locked = false
        val up: MutableMap<String, Up> = java.util.concurrent.ConcurrentHashMap()
        val rung = java.util.concurrent.CopyOnWriteArrayList<String>()
        private val wiped = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()
        val notes = java.util.concurrent.CopyOnWriteArrayList<String>()
        val said = java.util.concurrent.CopyOnWriteArrayList<String>()
        val states = java.util.concurrent.CopyOnWriteArrayList<LinkState>()
        val lines = java.util.concurrent.CopyOnWriteArrayList<String>()

        override fun saved() = saved
        override fun canShow() = notices
        override fun hidden(alert: Alert) = false
        override var who = ""
            set(value) {
                field = value
                up.clear()
                rung.clear()
                wiped.clear()
            }

        /** The person takes the notice away. Whoever clears [up] is Android. */
        fun wipe(id: String) {
            up.remove(id)
            wiped += id
        }

        override fun shown(alert: Alert) = alert.id in rung && (!alert.open || alert.id in up || alert.id in wiped)
        override fun show(alert: Alert, note: String?, unsure: Boolean) {
            if (alert.id !in up) rung += alert.id
            wiped -= alert.id
            up[alert.id] = Up(alert, note, unsure)
            note?.let(notes::add)
        }

        override fun waiting() = up.values.filter { it.alert.open }.map { Waiting(it.alert, it.unsure) }
        override fun leave(id: String) {
            up.remove(id)
            last.remove(id)
        }

        /** The last words that still stand, by alert. */
        val last: MutableMap<String, String> = java.util.concurrent.ConcurrentHashMap()

        override fun say(alert: Alert, words: String) {
            up.remove(alert.id)
            last[alert.id] = words
            said += words
        }

        override fun state(state: LinkState) {
            states += state
        }

        /** How many hold the phone awake right now. */
        val awake = java.util.concurrent.atomic.AtomicInteger()

        override fun awake(): AutoCloseable {
            awake.incrementAndGet()
            val once = java.util.concurrent.atomic.AtomicBoolean(true)
            return AutoCloseable { if (once.compareAndSet(true, false)) awake.decrementAndGet() }
        }

        override fun diary(line: String) {
            lines += line
        }
    }

    private val quick = AlertTimes(
        look = 800, firstPing = 500, press = 1_500, confirm = 700, dial = 1_500, pauses = listOf(0, 50), settled = 60_000, unlock = 400,
    )
    private val computer = StandInComputer()
    private val phone = Phone(target(computer.port))
    private var link = AlertLink(phone, quick)

    @After
    fun done() {
        link.stop()
        computer.close()
    }

    private fun target(port: Int, key: String = StandInComputer.KEY, device: String = "phone-1") =
        Saved.Computer(AlertTarget("127.0.0.1", port, key, device))

    private fun eventually(what: String, withinMs: Long = 4_000, holds: () -> Boolean) {
        val until = System.nanoTime() + withinMs * 1_000_000
        while (!holds()) {
            if (System.nanoTime() > until) throw AssertionError("$what. Diary: ${phone.lines}")
            Thread.sleep(5)
        }
    }

    private fun looked(): StandInComputer.Line {
        val done = CountDownLatch(1)
        link.look("test") { done.countDown() }
        assertTrue(done.await(5, TimeUnit.SECONDS))
        return computer.next()
    }

    private fun press(alert: Alert, approve: Boolean) {
        val done = CountDownLatch(1)
        link.press(alert, approve) { done.countDown() }
        assertTrue(done.await(5, TimeUnit.SECONDS))
    }

    private fun ids(seen: JSONObject): List<String> = seen.getJSONArray("ids").map(Any::toString)

    @Test
    fun onConnectingItShowsWhatIsOpenAndConfirmsIt() {
        computer.open = listOf(question("a1"), ending("e1", "failed"))
        val line = looked()
        val hello = line.heard("hello")
        assertEquals("[\"alerts\"]", hello.getJSONArray("features").toString())
        assertEquals(1, hello.getInt("version"))
        assertEquals(listOf("a1", "e1"), ids(line.heard("alert_seen")))
        assertEquals(listOf("a1", "e1"), phone.rung)
        assertEquals(LinkState.ON, phone.states.last())
    }

    @Test
    fun eachAlertRingsOnceAlsoOverANewLine() {
        computer.open = listOf(question("a1"))
        val line = looked()
        eventually("a1 rings") { phone.rung == listOf("a1") }
        // The person has swiped it away; the computer still has it open.
        phone.wipe("a1")
        line.close()
        assertEquals(listOf("a1"), ids(computer.next().heard("alert_seen")))
        assertEquals(listOf("a1"), phone.rung)
        assertTrue("it doesn't come back", phone.up.isEmpty())
    }

    /** The switch was off and on again, or Android's own switch for this app's notices. */
    @Test
    fun whatWentWithoutThePersonComesBack() {
        val paused = question("p1").copy(title = "Paused", call = "", open = true)
        computer.open = listOf(question("a1"), question("a2"), paused, ending("e1"))
        val line = looked()
        line.heard("alert_seen")
        line.say(over("a2", "approved"))
        eventually("a2 has left") { "a2" !in phone.up }
        phone.up.clear()
        // The line stands, so the computer has no reason to name them again.
        link.look("test")
        eventually("the two that are open are back") { phone.up.keys == setOf("a1", "p1") }
        assertEquals(listOf("a1", "a2", "p1", "e1", "a1", "p1"), phone.rung)
        phone.up.clear()
        phone.wipe("p1")
        computer.open = listOf(question("a1"), paused)
        line.close()
        computer.next().heard("alert_seen")
        assertEquals("over a new line too, and not what the person took away", setOf("a1"), phone.up.keys)
    }

    @Test
    fun oneThatIsAnsweredOnTheComputerLeaves() {
        val line = looked()
        line.say(one(question("a1")))
        eventually("a1 is up") { "a1" in phone.up }
        line.say(over("a1", "approved", "Approved on the computer."))
        eventually("a1 has left") { phone.up.isEmpty() }
        assertTrue(phone.said.isEmpty())
    }

    @Test
    fun approveAndDenyNameTheChatAndTheCall() {
        val line = looked()
        for ((id, approve) in listOf("a1" to true, "a2" to false)) {
            line.say(one(question(id)))
            eventually("$id is up") { id in phone.up }
            press(question(id), approve)
            val sent = line.heard(if (approve) "approve" else "deny")
            assertEquals("chat-1", sent.getString("session_id"))
            assertEquals("call-$id", sent.getString("tool_call_id"))
            line.say(over(id, if (approve) "approved" else "denied"))
            eventually("$id has left") { phone.up.isEmpty() }
        }
        assertTrue(phone.said.isEmpty() && phone.notes.isEmpty())
    }

    @Test
    fun aSecondPressOnTheWayIsNotSentTwice() {
        val line = looked()
        press(question("a1"), approve = true)
        press(question("a1"), approve = false)
        line.heard("approve")
        line.say(over("a1", "approved"))
        press(question("a2"), approve = false)
        assertEquals("call-a2", line.heard("deny").getString("tool_call_id"))
    }

    @Test
    fun aQuestionThatIsAskedAgainCanBeAnsweredAgain() {
        val line = looked()
        line.heard("hello")
        line.say(one(question("a1")))
        eventually("a1 is up") { "a1" in phone.up }
        press(question("a1"), approve = true)
        line.heard("approve")
        line.say(over("a1", "approved", "Approved on this phone."))
        eventually("it leaves") { phone.up.isEmpty() }
        // The computer went down before the call began, and asks the same question again.
        line.say(one(question("a1")))
        eventually("it is back") { "a1" in phone.up }
        assertEquals(listOf("a1", "a1"), phone.rung)
        press(question("a1"), approve = true)
        assertEquals("call-a1", line.heard("approve").getString("tool_call_id"))
    }

    @Test
    fun aRestartOfTheComputerLeavesTheQuestionAlone() {
        computer.open = listOf(question("a1"))
        val first = looked()
        eventually("a1 is up") { "a1" in phone.up }
        // It listens again, and has yet to look which of its chats go on.
        computer.open = null
        first.close()
        val second = computer.next()
        second.heard("hello")
        Thread.sleep(200)
        assertEquals("the notice waits for the list", setOf("a1"), phone.up.keys.toSet())
        press(question("a1"), approve = false)
        assertEquals("call-a1", second.heard("deny").getString("tool_call_id"))
        second.say(listed(listOf(question("a1"))))
        second.say(one(question("a1")))
        second.say(over("a1", "denied", "Denied on this phone."))
        eventually("a1 has left") { phone.up.isEmpty() }
        assertEquals("one ring in all", listOf("a1"), phone.rung)
        assertTrue(phone.said.isEmpty())
    }

    /** Whether [line] is still the one, with no answer on it but what [heard] has taken. */
    private fun assertQuiet(line: StandInComputer.Line) {
        Thread.sleep(quick.confirm + 200)
        assertEquals(emptyList<String>(), line.texts.map { it.optString("type") }.filter { it != "alert_seen" })
        assertTrue("the line stands", line.ended.isEmpty() && computer.lines.isEmpty())
        assertTrue("nothing is up", phone.up.isEmpty())
        assertTrue(phone.notes.isEmpty())
    }

    @Test
    fun aSecondTapOnWhatIsOverDoesNothing() {
        val line = looked()
        line.heard("hello")
        line.say(one(question("a1")))
        eventually("a1 is up") { "a1" in phone.up }
        press(question("a1"), approve = true)
        line.heard("approve")
        line.say(over("a1", "approved", "Approved on this phone."))
        eventually("it leaves") { phone.up.isEmpty() }
        press(question("a1"), approve = true)
        assertQuiet(line)
        assertTrue(phone.said.isEmpty())
        press(question("a1"), approve = false)
        assertEquals("the other button says how it ended", listOf("Approved on this phone."), phone.said)
        assertQuiet(line)
        assertEquals("one ring in all", listOf("a1"), phone.rung)
    }

    @Test
    fun anAnswerThatCameTooLateIsNotUnsure() = cameTooLate { alert, code -> tooLate(alert, code) }

    @Test
    fun norIsItWithAnEngineThatSaysItInWordsAlone() = cameTooLate { alert, code -> tooLateInWords(alert, code) }

    private fun cameTooLate(refusal: (Alert, String) -> JSONObject) {
        val line = looked()
        line.heard("hello")
        for (id in listOf("a1", "a10")) press(question(id), approve = true)
        repeat(2) { line.heard("approve") }
        line.say(over("a10", "approved"))
        // About another chat's call of the same name, then about this one.
        line.say(refusal(question("a1").copy(chat = "chat-2"), "no_pending_approval"))
        line.say(refusal(question("a10"), "no_pending_approval"))
        Thread.sleep(100)
        assertTrue(phone.said.isEmpty())
        line.say(refusal(question("a1"), "no_pending_approval"))
        eventually("it is over") { phone.said == listOf(AlertWords.OVER) }
        // The computer's own word about it can come after that.
        line.say(over("a1", "approved", "Approved on the computer."))
        eventually("and says how") { phone.last["a1"] == "Approved on the computer." }
        press(question("a2"), approve = false)
        line.heard("deny")
        line.say(refusal(question("a2"), "session_not_found"))
        eventually("the chat is gone") { phone.last["a2"] == AlertWords.OVER }
        assertQuiet(line)
    }

    @Test
    fun theLastWordsStayWhenTheComputerTellsTheEndAgain() {
        val line = looked()
        line.say(one(question("a1")))
        press(question("a1"), approve = true)
        val end = over("a1", "denied", "Denied on the computer.")
        line.say(end)
        eventually("it says how") { phone.last["a1"] == "Denied on the computer." }
        // It does so on each new line, until it knows that the phone has read it.
        computer.missed = listOf(end)
        computer.open = listOf(ending("e1"))
        line.close()
        computer.next().also { it.heard("alert_seen") }.say(one(question("a2")))
        eventually("the new line is read") { "a2" in phone.up }
        assertEquals("Denied on the computer.", phone.last["a1"])
    }

    @Test
    fun ifItEndedOtherwiseItSaysHow() {
        val line = looked()
        line.say(one(question("a1")))
        press(question("a1"), approve = true)
        line.say(over("a1", "denied", "Denied on the computer."))
        eventually("it says how") { phone.said == listOf("Denied on the computer.") }
        press(question("a2"), approve = false)
        line.say(over("a2", "over"))
        eventually("without words from the computer") { phone.said.last() == AlertWords.OVER }
    }

    @Test
    fun aPressOnADeadLineGoesOutOnANewOne() {
        computer.open = listOf(question("a1"))
        val dead = looked()
        dead.heard("alert_seen")
        dead.dead = true
        press(question("a1"), approve = true)
        assertEquals("the phone asked the line first", 1, dead.pings.size)
        val fresh = computer.next()
        assertEquals("call-a1", fresh.heard("approve").getString("tool_call_id"))
        assertTrue("nothing went into the dead one", dead.texts.none { it.optString("type") == "approve" })
        // The list on the new line was written before the computer read the answer: no "didn't count".
        fresh.heard("alert_seen")
        fresh.say(over("a1", "approved"))
        eventually("it leaves") { phone.up.isEmpty() }
        assertEquals(listOf(AlertWords.SENDING), phone.notes)
    }

    @Test
    fun aNoticeWipedAwayAfterThePressComesBackOnlyWithNews() {
        computer.open = listOf(question("a1"))
        val dead = looked()
        dead.heard("alert_seen")
        computer.deaf = true
        link.press(question("a1"), approve = true)
        eventually("it asks the line") { dead.pings.isNotEmpty() }
        phone.wipe("a1")
        eventually("the person has to know this") { "a1" in phone.up }
        assertEquals(listOf("Not sent. Is Tailscale on?"), phone.notes)
    }

    @Test
    fun whatCouldNotBeSentSaysSoAndNeverArrivesLater() {
        computer.open = listOf(question("a1"))
        val dead = looked()
        dead.heard("alert_seen")
        computer.deaf = true
        val since = System.nanoTime()
        press(question("a1"), approve = true)
        assertTrue("all together no longer than the press may take", (System.nanoTime() - since) / 1_000_000 < 3_000)
        assertEquals("Not sent. Is Tailscale on?", phone.up.getValue("a1").note)
        assertFalse(phone.up.getValue("a1").unsure)
        computer.deaf = false
        link.look("test")
        eventually("on again") { phone.states.last() == LinkState.ON }
        val lines = generateSequence { computer.lines.poll(100, TimeUnit.MILLISECONDS) }.toList()
        assertTrue((lines + dead).none { line -> line.texts.any { it.optString("type") == "approve" } })
        // The buttons are still there, and the next press works.
        press(question("a1"), approve = true)
        lines.last().heard("approve")
    }

    /** A look that finds [dead] silent and has a long time to wait for it. The press comes into the middle of that. */
    private fun lookingAt(dead: StandInComputer.Line) {
        dead.dead = true
        link.look("network lost")
        eventually("it asks the line") { dead.pings.isNotEmpty() }
    }

    private fun patient() {
        link.stop()
        link = AlertLink(phone, quick.copy(look = 6_000, dial = 6_000, press = 2_000))
    }

    @Test
    fun aPressDoesNotWaitForALookAtADeadLine() {
        patient()
        computer.open = listOf(question("a1"))
        val dead = looked()
        dead.heard("alert_seen")
        lookingAt(dead)
        val since = System.nanoTime()
        link.press(question("a1"), approve = true)
        eventually("at once a sign that it is on its way", withinMs = 200) { phone.up.getValue("a1").note == AlertWords.SENDING }
        assertEquals("call-a1", computer.next().heard("approve").getString("tool_call_id"))
        assertTrue("its own time, not the look's", (System.nanoTime() - since) / 1_000_000 < 2_000)
        assertTrue(dead.texts.none { it.optString("type") == "approve" })
        eventually("the look is done as well") { phone.states.last() == LinkState.ON }
    }

    @Test
    fun aPressDoesNotWaitForALookThatDials() {
        patient()
        computer.open = listOf(question("a1"))
        looked().heard("alert_seen")
        computer.deaf = true
        link.press(question("a1"), approve = true)
        eventually("not sent") { phone.up.getValue("a1").note == "Not sent. Is Tailscale on?" }
        // The look after it dials for six seconds. Meanwhile the way is free again, but not for a call that is under way.
        eventually("it dials") { computer.lines.size >= 2 }
        Thread.sleep(100)
        computer.deaf = false
        computer.lines.clear()
        link.press(question("a1"), approve = true)
        computer.next(1_500).heard("approve")
    }

    @Test
    fun aPressIntoALookSaysInItsOwnTimeThatItWasNotSent() {
        patient()
        computer.open = listOf(question("a1"))
        val dead = looked()
        dead.heard("alert_seen")
        computer.deaf = true
        lookingAt(dead)
        val since = System.nanoTime()
        press(question("a1"), approve = true)
        val took = (System.nanoTime() - since) / 1_000_000
        assertEquals("Not sent. Is Tailscale on?", phone.up.getValue("a1").note)
        assertTrue("$took ms", took in 1_900..3_000)
    }

    @Test
    fun aChangedMindCountsUntilTheAnswerIsOut() {
        patient()
        computer.open = listOf(question("a1"), question("a2"))
        val dead = looked()
        dead.heard("alert_seen")
        computer.deaf = true
        lookingAt(dead)
        link.press(question("a1"), approve = true)
        link.press(question("a2"), approve = true)
        eventually("the first is being dialled for") { computer.lines.size == 1 }
        Thread.sleep(600)
        link.press(question("a1"), approve = false)
        computer.deaf = false
        // The call under way was lost, so the time of the first two runs out; Deny has some left.
        eventually("a2 was not sent") { phone.up.getValue("a2").note == "Not sent. Is Tailscale on?" }
        val lines = ArrayList<StandInComputer.Line>()
        val sent = { lines.flatMap { it.texts }.filter { it.has("tool_call_id") }.map { "${it.getString("type")} ${it.getString("tool_call_id")}" } }
        eventually("an answer has gone out") {
            computer.lines.drainTo(lines)
            sent().isNotEmpty()
        }
        Thread.sleep(300)
        assertEquals("the last word, once", listOf("deny call-a1"), sent())
        assertEquals("of a2 only", 1, phone.notes.count { it == "Not sent. Is Tailscale on?" })
    }

    @Test
    fun aLookGoesOnAfterAPressThatHadNothingToSend() {
        val dead = looked()
        dead.say(one(question("a1")))
        eventually("a1 is up") { "a1" in phone.up }
        dead.say(over("a1", "approved"))
        eventually("a1 is over") { phone.up.isEmpty() }
        lookingAt(dead)
        press(question("a1"), approve = true)
        assertFalse("no answer on the new line", computer.next().also { it.heard("hello") }.texts.any { it.has("tool_call_id") })
    }

    @Test
    fun aChangedMindGoesOutOnTheLineTheFirstPressHasMade() {
        computer.open = listOf(question("a1"))
        val dead = looked()
        dead.heard("alert_seen")
        dead.dead = true
        link.press(question("a1"), approve = true)
        eventually("it asks the line") { dead.pings.isNotEmpty() }
        link.press(question("a1"), approve = false)
        val line = computer.next()
        val sent = { line.texts.map { it.getString("type") }.filter { it == "approve" || it == "deny" } }
        eventually("an answer has gone out") { sent().isNotEmpty() }
        Thread.sleep(300)
        assertEquals(listOf("deny"), sent())
    }

    @Test
    fun aChangedMindAfterTheAnswerWasOutIsToldHowItEnded() {
        val line = looked()
        line.say(one(question("a1")))
        eventually("a1 is up") { "a1" in phone.up }
        press(question("a1"), approve = true)
        press(question("a1"), approve = false)
        line.heard("approve")
        line.say(over("a1", "approved", "Approved on this phone."))
        eventually("Deny didn't count, and it says so") { phone.said == listOf("Approved on this phone.") }
        assertTrue(line.texts.none { it.optString("type") == "deny" })
    }

    private fun StandInComputer.Line.answers() = texts.map { it.getString("type") }.filter { it == "approve" || it == "deny" }

    @Test
    fun approveNeverGoesOutOnALockedPhone() {
        computer.open = listOf(question("a1"))
        val line = looked()
        phone.locked = true
        press(question("a1"), approve = true)
        assertEquals(AlertWords.UNLOCK_FIRST, phone.up.getValue("a1").note)
        press(question("a1"), approve = false)
        eventually("Deny goes out") { line.answers().isNotEmpty() }
        assertEquals(listOf("deny"), line.answers())
    }

    @Test
    fun approveInThePlaceOfADenyWaitsForTheUnlockToo() {
        computer.open = listOf(question("a1"))
        val dead = looked()
        dead.heard("alert_seen")
        dead.dead = true
        phone.locked = true
        link.press(question("a1"), approve = false)
        eventually("it asks the line") { dead.pings.isNotEmpty() }
        press(question("a1"), approve = true)
        assertEquals(AlertWords.UNLOCK_FIRST, phone.up.getValue("a1").note)
        assertEquals(emptyList<String>(), computer.next().answers())
    }

    @Test
    fun approveWaitsAMomentForAndroidToNoticeTheUnlock() {
        computer.open = listOf(question("a1"))
        val line = looked()
        phone.locked = true
        link.press(question("a1"), approve = true)
        Thread.sleep(100)
        phone.locked = false
        line.heard("approve")
        assertEquals(emptyList<String>(), phone.notes.toList())
    }

    @Test
    fun denyDoesNotWaitForAnApproveThatWaitsForTheUnlock() {
        link = AlertLink(phone, quick.copy(press = 20_000, unlock = 10_000))
        computer.open = listOf(question("a1"))
        val line = looked()
        phone.locked = true
        link.press(question("a1"), approve = true)
        Thread.sleep(50)
        link.press(question("a1"), approve = false)
        eventually("Deny goes out") { line.answers().isNotEmpty() }
        assertEquals(listOf("deny"), line.answers())
        assertEquals(emptyList<String>(), phone.notes.toList())
    }

    @Test
    fun withTailscaleOnTheSentenceIsAnother() {
        looked()
        computer.leave()
        phone.vpn = true
        press(question("a1"), approve = false)
        assertEquals("Not sent. If the computer is awake, switch Tailscale off and on.", phone.up.getValue("a1").note)
        assertEquals(LinkState.UNREACHED, phone.states.last())
    }

    @Test
    fun unconfirmedAndStillOpenAsksAgain() {
        computer.open = listOf(question("a1"))
        val line = looked()
        line.heard("alert_seen")
        press(question("a1"), approve = true)
        line.heard("approve")
        val fresh = computer.next()
        fresh.heard("alert_seen")
        assertEquals(listOf(AlertWords.NOT_CONFIRMED, AlertWords.PRESS_AGAIN), phone.notes)
        assertFalse(phone.up.getValue("a1").unsure)
        assertEquals("one ring in all", listOf("a1"), phone.rung)
        press(question("a1"), approve = true)
        fresh.heard("approve")
    }

    @Test
    fun unconfirmedAndGoneSaysThatItIsOver() {
        computer.open = listOf(question("a1"))
        val line = looked()
        line.heard("alert_seen")
        press(question("a1"), approve = true)
        line.heard("approve")
        computer.open = emptyList()
        computer.next()
        eventually("it says so") { phone.said == listOf(AlertWords.OVER) }
        assertTrue(phone.up.isEmpty())
    }

    @Test
    fun unconfirmedAndToldLaterSaysWhatBecameOfIt() {
        computer.open = listOf(question("a1"), question("a2"))
        val line = looked()
        line.heard("alert_seen")
        press(question("a1"), approve = true)
        line.heard("approve")
        computer.open = emptyList()
        computer.missed = listOf(over("a1", "approved", "Approved on the phone."), over("a2", "denied", "Denied on the computer."))
        computer.next()
        eventually("it says that it counted") { phone.said == listOf("Approved on the phone.") }
        eventually("nobody pressed on a2, so it just leaves") { phone.up.isEmpty() }
    }

    @Test
    fun aPauseLeavesOnceTheComputerNamesItNoLonger() {
        computer.open = listOf(question("p1").copy(title = "Paused", call = ""), ending("e1"))
        val line = looked()
        line.heard("alert_seen")
        line.close()
        val again = computer.next()
        again.heard("alert_seen")
        assertEquals("still paused", setOf("p1", "e1"), phone.up.keys)
        // The engine started anew and names neither: the pause is over, and the ending is still news.
        computer.open = emptyList()
        again.close()
        eventually("the pause has left") { phone.up.keys == setOf("e1") }
        assertEquals("one ring each", listOf("p1", "e1"), phone.rung)
    }

    @Test
    fun switchedOnItSaysThatItBeginsUntilItHasHeardTheComputer() {
        fun features(line: StandInComputer.Line) = line.heard("hello").getJSONArray("features").toString()
        phone.anew = true
        val line = looked()
        assertEquals("[\"alerts\",\"alerts_begin\"]", features(line))
        eventually("it has begun") { !phone.anew }
        line.close()
        assertEquals("[\"alerts\"]", features(computer.next()))
        // Nothing was heard on this one, so the next one says it still.
        phone.anew = true
        phone.saved = target(computer.port, key = "not now")
        computer.refusesWith = "devices_unavailable"
        assertEquals("[\"alerts\",\"alerts_begin\"]", features(looked()))
        assertTrue(phone.anew)
    }

    /** An older engine doesn't say whether a pause still is one. */
    @Test
    fun aPauseStaysAfterTheLineWasGone() {
        val paused = question("p1").copy(title = "Paused", call = "", open = false)
        computer.open = listOf(paused)
        val line = looked()
        line.heard("alert_seen")
        // Shown once, the computer names it no longer. That doesn't mean that it is over.
        computer.open = emptyList()
        line.close()
        computer.next().heard("hello")
        eventually("on again") { phone.states.count { it == LinkState.ON } == 2 }
        Thread.sleep(100)
        assertEquals(setOf("p1"), phone.up.keys)
    }

    @Test
    fun unconfirmedWithTheComputerGoneCanBePressedAgain() {
        computer.open = listOf(question("a1"))
        val line = looked()
        line.heard("alert_seen")
        press(question("a1"), approve = true)
        line.heard("approve")
        computer.leave()
        eventually("not confirmed") { AlertWords.NOT_CONFIRMED in phone.notes }
        press(question("a1"), approve = true)
        assertEquals("Not sent. Is Tailscale on?", phone.up.getValue("a1").note)
        assertTrue("the first press may still have counted", phone.up.getValue("a1").unsure)
    }

    @Test
    fun aPhoneThatWasAwayStillKnowsThatAPressIsUnsure() {
        phone.who = (phone.saved as Saved.Computer).target.who
        phone.show(question("a1"), AlertWords.NOT_CONFIRMED, unsure = true)
        phone.show(question("a2"), AlertWords.NOT_CONFIRMED, unsure = true)
        phone.show(question("a3"))
        phone.show(question("a4"), AlertWords.NOT_CONFIRMED, unsure = true)
        computer.open = listOf(question("a1"))
        computer.missed = listOf(over("a4", "denied", "Denied on the computer."))
        looked().heard("alert_seen")
        assertEquals(AlertWords.PRESS_AGAIN, phone.up.getValue("a1").note)
        assertEquals(listOf("Denied on the computer.", AlertWords.OVER), phone.said)
        assertEquals("nobody pressed on a3, so it just leaves", setOf("a1"), phone.up.keys)
    }

    @Test
    fun anOlderEngineIsLeftAlone() {
        StandInComputer(alerts = false).use { older ->
            phone.saved = target(older.port)
            link.look("test")
            val line = older.next()
            assertTrue(line.ended.poll(3, TimeUnit.SECONDS) != null)
            eventually("it says so") { phone.states.last() == LinkState.OLD_ENGINE }
            assertNull("no second call before the next look", older.lines.poll(300, TimeUnit.MILLISECONDS))
            press(question("a1"), approve = true)
            assertEquals("Not sent. Update TST Desk on the computer first.", phone.up.getValue("a1").note)
        }
    }

    @Test
    fun aRefusedKeyEndsIt() {
        phone.saved = target(computer.port, key = "removed")
        link.look("test")
        computer.next()
        eventually("it says so") { phone.states.last() == LinkState.REFUSED }
        assertNull(computer.lines.poll(300, TimeUnit.MILLISECONDS))
        // The page has dropped the key meanwhile: nothing left to call with.
        phone.saved = Saved.Refused
        press(question("a1"), approve = true)
        assertTrue(phone.up.isEmpty())
        assertNull(computer.lines.poll(100, TimeUnit.MILLISECONDS))
    }

    @Test
    fun otherRefusalsAreNotTheEnd() {
        phone.saved = target(computer.port, key = "not now")
        computer.refusesWith = "devices_unavailable"
        link.look("test")
        repeat(3) { computer.next() }
        eventually("only the look goes on") { phone.states.last() == LinkState.UNREACHED }
        computer.refusesWith = "version_unsupported"
        link.look("test")
        eventually("the app is too old") { phone.states.last() == LinkState.OLD_APP }
    }

    @Test
    fun pairedAnewItTakesTheNewKeyAndForgetsTheOldNotices() {
        computer.open = listOf(question("a1"))
        val old = looked()
        old.heard("alert_seen")
        phone.saved = target(computer.port, device = "phone-2")
        val fresh = looked()
        assertEquals("Connection reset", old.ended.poll(3, TimeUnit.SECONDS))
        assertEquals(listOf("a1"), ids(fresh.heard("alert_seen")))
        assertEquals("the new pairing's own ring", listOf("a1"), phone.rung)
    }

    @Test
    fun pairedAnewNothingOfTheOldComputerComesBack() {
        computer.open = listOf(question("a1"))
        looked().heard("alert_seen")
        phone.saved = target(computer.port, device = "phone-2")
        computer.open = null
        looked()
        val done = CountDownLatch(1)
        link.look("the line stands, and its list hasn't come yet") { done.countDown() }
        assertTrue(done.await(5, TimeUnit.SECONDS))
        assertTrue(phone.up.isEmpty())
    }

    @Test
    fun aPressForTheOldComputerGoesNowhere() {
        looked()
        phone.saved = target(computer.port, device = "phone-2")
        press(question("a1"), approve = true)
        assertTrue(phone.up.isEmpty())
        val line = computer.lines.poll(200, TimeUnit.MILLISECONDS)
        assertTrue(line == null || line.texts.none { it.optString("type") == "approve" })
    }

    @Test
    fun withoutNoticesThereIsNoLine() {
        phone.notices = false
        link.look("test")
        eventually("it says so") { phone.states.lastOrNull() == LinkState.NO_NOTICES }
        assertNull(computer.lines.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test
    fun whatCannotBeShownIsNotConfirmed() {
        val line = looked()
        phone.notices = false
        line.say(one(question("a1")))
        Thread.sleep(200)
        assertTrue(line.texts.none { "a1" in it.toString() })
    }

    @Test
    fun aBrokenLineIsDialledAgainAndThenOnlyByTheLook() {
        looked().close()
        computer.next()
        eventually("on again") { phone.states.count { it == LinkState.ON } == 2 }
        computer.leave()
        eventually("it says that it can't reach the computer") { phone.states.last() == LinkState.UNREACHED }
        val tried = { phone.lines.count { it.startsWith("no connection") } }
        Thread.sleep(300)
        assertEquals(1, tried())
        link.look("test")
        eventually("the look tries again") { tried() > 1 }
    }

    @Test
    fun theAlarmCallsAComputerThatIsOffOnlyOnce() {
        looked()
        computer.leave()
        val tried = { phone.lines.count { it.startsWith("no connection") } }
        eventually("the broken line is dialled again twice") { tried() == 2 }
        link.look("LOOK", eager = false)
        eventually("the alarm tries") { tried() == 3 }
        Thread.sleep(300)
        assertEquals("a night without the computer costs one call each time", 3, tried())
    }

    @Test
    fun theLookFindsADeadLine() {
        val line = looked()
        line.dead = true
        link.look("alarm")
        computer.next().heard("hello")
        assertEquals("asked first", 1, line.pings.size)
        eventually("on again") { phone.states.last() == LinkState.ON }
    }

    @Test
    fun theLookLeavesALivingLineAlone() {
        val line = looked()
        repeat(5) { link.look("network") }
        val done = CountDownLatch(1)
        link.look("last") { done.countDown() }
        assertTrue(done.await(5, TimeUnit.SECONDS))
        assertTrue("several at once are one", line.pings.size <= 2)
        assertTrue(computer.lines.isEmpty())
    }

    @Test
    fun thePhoneIsKeptAwakeWhileItWaitsAndNoLonger() {
        val line = looked()
        eventually("a quiet line lets it sleep") { phone.awake.get() == 0 }
        line.say(one(question("a1")))
        eventually("a1 is up") { "a1" in phone.up }
        press(question("a1"), approve = true)
        line.heard("approve")
        assertTrue("it waits for the answer", phone.awake.get() > 0)
        line.say(over("a1", "approved"))
        eventually("it leaves") { phone.up.isEmpty() }
        eventually("and sleeps again") { phone.awake.get() == 0 }
    }

    @Test
    fun strangeTextsAreNotTheEnd() {
        val line = looked()
        for (text in listOf("", "[]", "null", "{", """{"type":"alert"}""", """{"type":"alerts"}""", """{"type":"alerts","alerts":[1,null,{}]}""")) {
            line.frame(1, text.toByteArray())
        }
        line.say(JSONObject().put("type", "session_state").put("sessions", JSONArray()))
        line.say(one(question("a1")))
        eventually("the next one still comes") { "a1" in phone.up }
    }

    @Test
    fun switchedOffNothingGoesOn() {
        computer.open = listOf(ending("e1"))
        // Read to the end: a computer that is still writing would word the reset otherwise.
        val line = looked().also { it.heard("alert_seen") }
        link.stop()
        assertEquals("Connection reset", line.ended.poll(3, TimeUnit.SECONDS))
        link.look("test")
        assertNull(computer.lines.poll(300, TimeUnit.MILLISECONDS))
    }

    @Test
    fun theDiaryHoldsNoCommandAndNoKey() {
        computer.open = listOf(question("a1", text = "secret-command"))
        val line = looked()
        press(question("a1", text = "secret-command"), approve = true)
        line.heard("approve")
        assertTrue(phone.lines.none { "secret-command" in it || StandInComputer.KEY in it || "chat-1" in it })
        assertFalse(StandInComputer.KEY in (phone.saved as Saved.Computer).target.toString())
    }
}
