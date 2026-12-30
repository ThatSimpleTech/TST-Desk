package com.thatsimpletech.tstdesk

import com.thatsimpletech.tstdesk.StandInComputer.Companion.ending
import com.thatsimpletech.tstdesk.StandInComputer.Companion.question
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

private const val LINES = "Use send message of Slack\nchannel: general\ntext: Hello"

/** TD-5599: messages, buttons, words, the saved computer and what is kept between starts. */
class AlertsTest {
    private val all = listOf(AlertButton.APPROVE, AlertButton.DENY, AlertButton.OPEN)
    private val noApprove = listOf(AlertButton.DENY, AlertButton.OPEN)

    // ── The buttons ──────────────────────────────────────────────────────

    @Test
    fun approveStandsOnlyUnderAWholeLine() {
        assertEquals(all, alertButtons(question(), fits = true))
        assertEquals(all, alertButtons(question(text = "x".repeat(100)), fits = true))
        assertEquals("the phone would cut it", noApprove, alertButtons(question(), fits = false))
        assertEquals(noApprove, alertButtons(question(text = "x".repeat(101)), fits = true))
        assertEquals(noApprove, alertButtons(question(text = "npm publish\nrm -rf build"), fits = true))
        assertEquals(noApprove, alertButtons(question(text = ""), fits = true))
        // What a call does, with each argument on a line of its own (TD-5612).
        assertEquals(all, alertButtons(question(text = LINES), fits = true))
        assertEquals(
            "MCP argument name containing a colon keeps Approve (W3B-12)",
            all,
            alertButtons(question(text = "Use fetch of svc\nhttp:path: /v1/run"), fits = true),
        )
        assertEquals(noApprove, alertButtons(question(text = "Use fetch of svc\n: /v1/run"), fits = true))
        assertEquals(noApprove, alertButtons(question(text = "Use fetch of svc\nhttp:path: "), fits = true))
        assertEquals("the phone would cut it", noApprove, alertButtons(question(text = LINES), fits = false))
        assertEquals(noApprove, alertButtons(question(text = "$LINES\r"), fits = true))
        assertEquals(noApprove, alertButtons(question(text = "$LINES${"x".repeat(100)}"), fits = true))
        assertEquals("the computer says it isn't whole", noApprove, alertButtons(question(approve = false), fits = true))
    }

    @Test
    fun aDangerousCommandAndAnEndingHaveNoButtons() {
        assertTrue(alertButtons(question(approve = false, deny = false), fits = true).isEmpty())
        assertTrue(alertButtons(ending(), fits = true).isEmpty())
        // An ending can't be approved, whatever it says.
        assertTrue(alertButtons(ending().copy(canApprove = true, canDeny = true), fits = true).isEmpty())
    }

    @Test
    fun approvePopsUpOnlyAboveTheCommandItself() {
        fun kind(alert: Alert, note: String?, oneRow: Boolean = true) =
            noticeKind(alert, alertButtons(alert, fits = true), note, oneRow)
        assertEquals(NoticeKind.NEEDS_YOU, kind(question(), note = null))
        assertEquals("a longer one may be cut", NoticeKind.NEEDS_YOU_LONG, kind(question(), note = null, oneRow = false))
        // A pop-up shows one short line above the buttons, and with a note that line is the note.
        for (note in listOf(AlertWords.SENDING, AlertWords.NOT_CONFIRMED, AlertWords.PRESS_AGAIN, "Not sent. Is Tailscale on?")) {
            assertEquals(note, NoticeKind.NEEDS_YOU_LONG, kind(question(), note))
        }
        val dangerous = question().copy(canApprove = false, canDeny = false)
        assertEquals("no Approve, nothing to mistake", NoticeKind.NEEDS_YOU, kind(dangerous, note = null, oneRow = false))
        assertEquals(NoticeKind.ENDINGS, kind(StandInComputer.ending(), note = null))
    }

    @Test
    fun aPauseWaitsForNoAnswer() {
        val paused = question().copy(title = "Paused", call = "")
        assertTrue("it rings like a question", paused.needsYou)
        assertFalse(paused.waits)
        assertTrue(alertButtons(paused, fits = true).isEmpty())
        val closed = question().closed()
        assertFalse(closed.waits || closed.open)
        assertTrue(alertButtons(closed, fits = true).isEmpty())
    }

    // ── The messages ─────────────────────────────────────────────────────

    @Test
    fun anAlertGoesThroughItsOwnTextUnchanged() {
        for (alert in listOf(question(text = "echo \"é\" \\ 'x'"), ending())) assertEquals(alert, Alert.of(alert.toJson()))
        assertNull(Alert.of("""{"title":"Approve?"}"""))
        assertNull(Alert.of("not json"))
        assertNull(Alert.of(null as String?))
    }

    @Test
    fun anEndingWithNullsIsStillAnEnding() {
        val raw = """{"type":"alert","id":"e1","kind":"ended","title":"Finished","text":"Done.","session_id":"s","tool_call_id":null}"""
        val alert = (FromComputer.of(raw) as FromComputer.One).alert
        assertEquals("", alert.call)
        assertFalse(alert.waits)
    }

    @Test
    fun whichChatItIsAndWhetherItStillIsSo() {
        val raw = """{"id":"p1","kind":"needs_you","title":"Paused","tool_call_id":null,"chat_name":"The importer","open":true}"""
        val paused = Alert.of(raw)!!
        assertEquals("The importer" to true, paused.chatName to paused.open)
        val nameless = Alert.of(raw.replace("\"The importer\"", "null").replace(",\"open\":true", ""))!!
        assertEquals("" to false, nameless.chatName to nameless.open)
        // An engine from before that field: a question is open all the same.
        assertTrue(Alert.of("""{"id":"a1","title":"Approve?","tool_call_id":"c"}""")!!.open)
    }

    @Test
    fun whatTheComputerSays() {
        assertEquals(FromComputer.Welcome(true), FromComputer.of("""{"type":"hello_ack","alerts":true,"version":1}"""))
        assertEquals("today's engine", FromComputer.Welcome(false), FromComputer.of("""{"type":"hello_ack","version":1}"""))
        assertEquals(FromComputer.Over("a", "denied", ""), FromComputer.of("""{"type":"alert_over","id":"a","how":"denied","text":null}"""))
        assertEquals(FromComputer.Refusal("auth_failed"), FromComputer.of("""{"type":"error","code":"auth_failed"}"""))
        assertEquals(FromComputer.Other, FromComputer.of("""{"type":"text_delta"}"""))
        val list = """{"type":"alerts","alerts":[${question().toJson()},{"id":""},${ending().toJson()}]}"""
        assertEquals(FromComputer.All(listOf(question(), ending())), FromComputer.of(list))
    }

    @Test
    fun whatThePhoneSays() {
        val hello = JSONObject(helloText("k"))
        assertEquals("hello k 1 [\"alerts\"]", listOf("type", "token", "version", "features").joinToString(" ") { hello.get(it).toString() })
        assertEquals("""["alerts","alerts_begin"]""", JSONObject(helloText("k", anew = true)).getJSONArray("features").toString())
        val deny = JSONObject(answerText(question(), approve = false))
        assertEquals("deny chat-1 call-a1", listOf("type", "session_id", "tool_call_id").joinToString(" ") { deny.getString(it) })
        assertEquals("""["a","b"]""", JSONObject(seenText(listOf("a", "b"))).getJSONArray("ids").toString())
    }

    // ── The words ────────────────────────────────────────────────────────

    @Test
    fun theWordsForTheSwitch() {
        fun line(state: LinkState, vpn: Boolean = false) = AlertWords.line(state, vpn)
        assertEquals("Alerts are on.", line(LinkState.ON))
        assertEquals("Connecting to the computer…", line(LinkState.CONNECTING))
        assertEquals("Can't reach the computer. Is Tailscale on?", line(LinkState.UNREACHED))
        assertEquals("Can't reach the computer. If the computer is awake, switch Tailscale off and on.", line(LinkState.UNREACHED, vpn = true))
        assertEquals("No alerts yet. Update TST Desk on the computer first.", line(LinkState.OLD_ENGINE))
        assertEquals("This computer no longer knows this phone.", line(LinkState.REFUSED))
        for (state in LinkState.entries) assertTrue(line(state), line(state).last() in ".?…")
    }

    @Test
    fun whatWasNotSentSaysWhatToDo() {
        for (state in LinkState.entries) {
            val words = AlertWords.notSent(state, vpn = false)
            assertTrue(words, words.startsWith("Not sent. ") && words.length > 15 && words.last() in ".?")
        }
    }

    // ── The computer ─────────────────────────────────────────────────────

    @Test
    fun theSavedComputer() {
        fun saved(host: String = "100.64.7.7", port: String = "39079", token: String = "k", more: String = ""","deviceId":"d1"""") =
            Saved.of("""{"host":"$host","port":$port,"token":"$token"$more}""")
        val target = (saved() as Saved.Computer).target
        assertEquals(listOf("100.64.7.7", 39079, "k", "d1"), listOf(target.host, target.port, target.token, target.deviceId))
        assertEquals("fd7a:115c:a1e0::1", (saved(host = "[fd7a:115c:a1e0::1]") as Saved.Computer).target.host)
        assertEquals("the page has dropped a refused key", Saved.Refused, saved(token = ""))
        assertEquals("the older way, with the computer's own token", Saved.None, saved(more = ""))
        assertEquals(Saved.None, saved(more = ""","deviceId":"d1","scheme":"wss""""))
        assertEquals(Saved.None, saved(host = "example.com"))
        assertEquals(Saved.None, saved(port = "0"))
        assertEquals(Saved.None, Saved.of(null))
        assertEquals(Saved.None, Saved.of("{"))
    }

    @Test
    fun anotherPairingIsAnotherComputerButANewKeyIsNot() {
        val one = AlertTarget("100.64.7.7", 39079, "k", "d1")
        assertEquals(one.who, one.copy(token = "k2").who)
        for (other in listOf(one.copy(deviceId = "d2"), one.copy(host = "100.64.7.8"), one.copy(port = 1))) assertNotEquals(one.who, other.who)
    }

    @Test
    fun theKeyGoesOnlyToTailscaleOrTheHomeNetwork() {
        val yes = listOf(
            "100.64.0.1", "100.127.255.254", "10.0.0.2", "172.16.0.1", "172.31.9.9", "192.168.1.5", "127.0.0.1", "localhost",
            "desk.tail1234.ts.net", "Desk.local", "desk.lan", "fd7a:115c:a1e0::1", "::1",
        )
        val no = listOf(
            "", "8.8.8.8", "100.63.0.1", "100.128.0.1", "172.32.0.1", "192.169.0.1", "256.1.1.1", "1.2.3", "ts.net", "example.com",
            "desk.ts.net.example.com", "2606:4700::1111", "a b.lan", "-x.lan", "0.0.0.0", "::",
        )
        for (host in yes) assertTrue(host, isPrivateHost(host))
        for (host in no) assertFalse(host, isPrivateHost(host))
    }

    // ── Back into the app ────────────────────────────────────────────────

    @Test
    fun aTappedNoticeNamesItsChat() {
        assertEquals("s-1.2_3:4", chatToOpen("tstdesk-alert://open/s-1.2_3:4/a1"))
        assertEquals("s1", chatToOpen("tstdesk-alert://open/s1"))
        for (bad in listOf(
            null, "", "tstdesk-alert://open/", "tstdesk-alert://open//a1", "tstdesk-alert://app//1", "tstdesk-alert://approve/s1/c1",
            "tstdesk://pair?h=x", "https://open/s1", "tstdesk-alert://open/a%20b/c", "tstdesk-alert://open/${"x".repeat(129)}/c",
            "tstdesk-alert://user@open/s1", "tstdesk-alert://open/');alert(1);('/c",
        )) assertNull(bad, chatToOpen(bad))
    }

    // ── Kept between starts ──────────────────────────────────────────────

    private fun inFolder(test: (File) -> Unit) {
        val folder = Files.createTempDirectory("alerts").toFile()
        try {
            test(folder)
        } finally {
            folder.deleteRecursively()
        }
    }

    @Test
    fun theSwitchIsOffAtFirst() = inFolder { folder ->
        val wish = AlertWish(File(folder, "new"))
        assertFalse(wish.on)
        assertNull(wish.computer.read())
        assertTrue(wish.write(true, "iv:sealed"))
        assertTrue(AlertWish(File(folder, "new")).on)
        assertEquals("iv:sealed", wish.computer.read())
        wish.write(false, "iv:sealed")
        assertNull("off, nothing of the computer stays there", wish.computer.read())
    }

    @Test
    fun offAndOnAgainIsAnotherRound() = inFolder { folder ->
        val wish = AlertWish(folder)
        val memory = AlertMemory(folder)
        assertEquals("a phone that was never switched on", wish.round, memory.round)
        wish.write(true, "one")
        assertNotEquals(memory.round, wish.round)
        memory.round = wish.round
        wish.write(true, "paired anew")
        assertEquals("still the same", AlertMemory(folder).round, wish.round)
        wish.write(false, null)
        wish.write(true, "one")
        assertNotEquals(memory.round, wish.round)
    }

    private fun AlertMemory.has(id: String) = shown(StandInComputer.question(id), up = true)

    @Test
    fun whatIsOpenComesAgainUnlessThePersonHasWipedItAway() = inFolder { folder ->
        val memory = AlertMemory(folder)
        val asks = StandInComputer.question("a1")
        val paused = asks.copy(id = "p1", call = "", open = true)
        val ended = StandInComputer.ending("e1")
        for (alert in listOf(asks, paused, ended)) {
            assertFalse("never shown", memory.shown(alert, up = false))
            memory.ring(alert.id)
            assertTrue(memory.shown(alert, up = true))
        }
        // The switch was off, or Android's own: the notices went without the person.
        assertFalse(memory.shown(asks, up = false) || memory.shown(paused, up = false))
        assertTrue("an ending is told once", memory.shown(ended, up = false))
        memory.wipe("a1")
        memory.wipe("never seen")
        assertTrue(AlertMemory(folder).shown(asks, up = false))
        assertFalse(AlertMemory(folder).shown(asks.copy(id = "never seen"), up = false))
        memory.ring("a1")
        assertFalse("shown again since", AlertMemory(folder).shown(asks, up = false))
        memory.wipe("a1")
        memory.forget()
        assertFalse(AlertMemory(folder).shown(asks, up = false))
    }

    @Test
    fun whatHasRungIsKeptForThisComputerOnly() = inFolder { folder ->
        AlertMemory(folder).apply {
            begin("one")
            ring("a1")
            toldRefused = true
        }
        val again = AlertMemory(folder)
        assertEquals("one", again.who)
        assertTrue(again.has("a1") && again.toldRefused)
        again.begin("two")
        assertFalse(again.has("a1") || again.toldRefused)
        again.ring("b1")
        again.forget()
        AlertMemory(folder).apply {
            assertEquals("two", who)
            assertFalse(has("b1"))
        }
    }

    @Test
    fun theOldestRingsAreForgottenFirst() = inFolder { folder ->
        val memory = AlertMemory(folder)
        repeat(501) { memory.ring("a$it") }
        assertFalse(memory.has("a0"))
        assertTrue(memory.has("a1") && AlertMemory(folder).has("a500"))
    }

    @Test
    fun aBrokenFileIsAnEmptyOne() = inFolder { folder ->
        for (name in listOf("wish", "rang", "standing")) File(folder, "$name.json").writeText("{\"on\":tr")
        assertFalse(AlertWish(folder).on)
        assertEquals("", AlertMemory(folder).who)
        assertEquals(LinkState.CONNECTING, AlertStanding(folder).read())
        AlertStanding(folder).write(LinkState.UNREACHED)
        assertEquals(LinkState.UNREACHED, AlertStanding(folder).read())
    }

    // ── The page ─────────────────────────────────────────────────────────

    @Test
    fun thePageIsAskedWhatThePersonPressed() {
        val script = pageAlertsScript()
        assertTrue(script.contains("window.__tstDeskAlerts;"))
        assertTrue("no answer yet", script.contains("if(typeof f!=='function')return null;"))
        assertEquals(AlertWant.ON, alertWant("\"on\""))
        assertEquals(AlertWant.BACKGROUND, alertWant("\"background\""))
        for (nothing in listOf(null, "null", "\"\"", "on", "\"else\"", "{}")) assertNull(alertWant(nothing))
        val told = JSONObject(alertsJson(on = true, notices = false, background = true, line = "It's \"on\"."))
        assertEquals("true false true It's \"on\".", listOf("on", "notices", "background", "line").joinToString(" ") { told.get(it).toString() })
        assertTrue(pageCallScript(ALERTS_CALLBACK, told.toString()).contains("window.__tstDeskOnAlerts;"))
        assertTrue(pageCallScript(OPEN_CHAT_CALLBACK, "\"s1\"").contains("f(\"s1\")"))
    }
}
