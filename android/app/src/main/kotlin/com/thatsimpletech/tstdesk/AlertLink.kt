package com.thatsimpletech.tstdesk

import java.io.IOException
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit

/** What the link asks of the phone around it. Android's part is [AlertDesk]; the tests bring their own. */
interface AlertPlace {
    /** What the phone has saved, read anew each time: the page may have paired again meanwhile. */
    fun saved(): Saved

    /** Whether Android lets this app show notices. What can't be shown isn't confirmed either. */
    fun canShow(): Boolean

    /** The computer this phone's notices belong to ([AlertTarget.who]). Setting another one takes them all away. */
    var who: String

    /** The alerts were switched on, and no computer has been listened to since. */
    var anew: Boolean

    /** Whether a VPN is on, which on this phone is Tailscale. It decides what the person is told to try. */
    val vpn: Boolean

    /** Whether an alert has rung here before. */
    fun rang(id: String): Boolean

    /**
     * Shows an alert, or shows it again with [note] under it. It rings the
     * first time only. [unsure]: an answer went out and was never confirmed;
     * [waiting] tells it again, also after the app has been away.
     */
    fun show(alert: Alert, note: String? = null, unsure: Boolean = false)

    /** What is up and leaves once the computer names it no longer: questions, a pause. */
    fun waiting(): List<Waiting>

    fun leave(id: String)

    /** The last words about a question: no buttons, a tap opens the chat. */
    fun say(alert: Alert, words: String)

    fun state(state: LinkState)

    /** Keeps the phone awake until it is closed. */
    fun awake(): AutoCloseable

    /** For whoever looks for the reason of a late alert. Never a command and never a key. */
    fun diary(line: String)
}

data class Waiting(val alert: Alert, val unsure: Boolean)

/** How long the link waits, in milliseconds. The plan's numbers, but for [dial], [pauses], [settled] and [staysAwake]. */
data class AlertTimes(
    /** The look: a line that doesn't answer in this time is dead. */
    val look: Long = 10_000,
    /** A press: the first question to the line, and everything together. */
    val firstPing: Long = 4_000,
    val press: Long = 10_000,
    /** From the press to `alert_over`. */
    val confirm: Long = 10_000,
    /** Connecting, with the computer's first word. */
    val dial: Long = 10_000,
    /** After a line broke. Then only the next look tries again. */
    val pauses: List<Long> = listOf(0, 2_000, 5_000, 15_000, 60_000),
    /** A line that lived this long begins the pauses anew. */
    val settled: Long = 60_000,
    /** A sleeping phone counts no time. For a wait up to this long it is kept awake. */
    val staysAwake: Long = 15_000,
)

/**
 * The phone's own connection to the computer (TD-5599): it shows what comes,
 * sends the answers, and finds out whether the line still lives. Everything
 * happens on one thread, in turn; each line has a second one that only reads.
 */
class AlertLink(
    private val place: AlertPlace,
    private val times: AlertTimes = AlertTimes(),
    private val path: String = "/",
) {
    private class Line(val socket: AlertSocket, val target: AlertTarget) {
        val since = System.nanoTime()
    }

    private class Press(val alert: Alert, val approve: Boolean, val line: Line) {
        var late = false
        var wait: Later? = null
    }

    private val desk = Executors.newSingleThreadScheduledExecutor { work -> Thread(work, "alerts").apply { isDaemon = true } }
    private val looks = ArrayList<() -> Unit>()
    private val pressed = HashMap<String, Press>()
    @Volatile private var line: Line? = null
    @Volatile private var stopped = false
    private var tries = 0
    private var again: Later? = null
    private var eager = false
    private var stands = LinkState.CONNECTING

    /**
     * The look: does the line still answer? If not, dial again. Several at once
     * are one. Not [eager], for the alarm: a computer that is off all night
     * gets one call each time, and not all the [AlertTimes.pauses] after it.
     */
    fun look(why: String, eager: Boolean = true, then: () -> Unit = {}) {
        synchronized(looks) {
            looks += then
            if (eager) this.eager = true
            if (looks.size > 1) return
        }
        order {
            val all = synchronized(looks) { this.eager.also { this.eager = false } }
            place.diary("look: $why")
            tries = if (all || stands != LinkState.UNREACHED) 0 else times.pauses.size
            try {
                check()
            } finally {
                val waiting = synchronized(looks) { looks.toList().also { looks.clear() } }
                waiting.forEach { it() }
            }
        }
    }

    /** Approve or Deny on a notice. */
    fun press(alert: Alert, approve: Boolean, then: () -> Unit = {}) = order {
        try {
            answer(alert, approve)
        } finally {
            then()
        }
    }

    /** For good, at once, from any thread: the switch is off, or the service ends. */
    fun stop() {
        stopped = true
        line?.socket?.drop()
        desk.shutdownNow()
    }

    // ── The line ─────────────────────────────────────────────────────────

    private fun check() {
        val target = wanted() ?: return
        if (alive(target, times.look)) return state(LinkState.ON)
        hangUp()
        connect(target, times.dial)
    }

    /** Where to call. Null when there is nothing to call or nothing to show; the line is gone then. */
    private fun wanted(): AlertTarget? {
        if (!place.canShow()) return rest(LinkState.NO_NOTICES)
        val target = when (val saved = place.saved()) {
            is Saved.Computer -> saved.target
            Saved.Later -> line?.target ?: return rest(LinkState.LOCKED).also { retry() }
            Saved.Refused -> return refused()
            Saved.None -> return rest(LinkState.NOT_PAIRED)
        }
        if (place.who != target.who) {
            hangUp()
            pressed.clear()
            place.who = target.who
        }
        return target
    }

    private fun alive(target: AlertTarget, withinMs: Long): Boolean {
        val now = line ?: return false
        if (now.target != target) return false
        return try {
            now.socket.answers(withinMs)
        } catch (_: IOException) {
            false
        }.also { if (!it) place.diary("the line doesn't answer") }
    }

    private fun connect(target: AlertTarget, withinMs: Long): Boolean {
        if (stands != LinkState.UNREACHED) state(LinkState.CONNECTING)
        val socket = AlertSocket(target.host, target.port, path)
        val first = try {
            socket.open(withinMs)
            socket.send(helloText(target.token, place.anew))
            FromComputer.of(socket.next())
        } catch (e: IOException) {
            place.diary("no connection: ${e.javaClass.simpleName}")
            null
        }
        if (stopped) {
            socket.drop()
            return false
        }
        if (first is FromComputer.Welcome && first.alerts) {
            socket.stay()
            val now = Line(socket, target)
            line = now
            place.diary("connected")
            state(LinkState.ON)
            Thread({ read(now) }, "alerts-line").apply { isDaemon = true }.start()
            return true
        }
        socket.drop()
        when {
            first is FromComputer.Welcome -> state(LinkState.OLD_ENGINE)
            first is FromComputer.Refusal && first.code == "auth_failed" -> refused()
            first is FromComputer.Refusal && first.code == "version_unsupported" -> state(LinkState.OLD_APP)
            else -> {
                state(LinkState.UNREACHED)
                retry()
            }
        }
        return false
    }

    /** Runs on the line's own thread. */
    private fun read(from: Line) {
        try {
            while (true) {
                val text = from.socket.next() ?: break
                // The network woke the phone for this text only; it must not fall asleep before the notice is up.
                val awake = place.awake()
                if (!order { awake.use { if (line === from) take(from, FromComputer.of(text)) } }) awake.close()
            }
        } catch (_: IOException) {
            // Told below, like a proper end.
        }
        order {
            if (line === from) {
                place.diary("the line ended")
                if ((System.nanoTime() - from.since) / 1_000_000 > times.settled) tries = 0
                hangUp()
                retry()
            }
        }
    }

    private fun retry() {
        again?.cancel()
        val pause = times.pauses.getOrNull(tries++) ?: return
        again = later(pause) { if (line == null) check() }
    }

    private fun hangUp() {
        again?.cancel()
        line?.socket?.drop()
        line = null
    }

    private fun rest(state: LinkState): Nothing? {
        hangUp()
        state(state)
        return null
    }

    /** The computer has taken this phone off its list. */
    private fun refused(): Nothing? {
        pressed.clear()
        return rest(LinkState.REFUSED)
    }

    private fun state(state: LinkState) {
        if (state != stands) place.diary(state.name.lowercase())
        stands = state
        place.state(state)
    }

    // ── What the computer says ───────────────────────────────────────────

    private fun take(from: Line, said: FromComputer) {
        when (said) {
            is FromComputer.All -> all(from, said.alerts)
            is FromComputer.One -> if (one(said.alert)) confirm(from, listOf(said.alert.id))
            is FromComputer.Over -> over(said)
            else -> Unit
        }
    }

    /** What is true now: a question or a pause that isn't in here is over. */
    private fun all(from: Line, alerts: List<Alert>) {
        place.anew = false
        val here = alerts.map { it.id }.toSet()
        for (old in place.waiting()) {
            val id = old.alert.id
            if (id in here) continue
            // The phone answered and never heard whether it counted, or heard nothing at all.
            if (settled(id) != null || old.unsure) place.say(old.alert, AlertWords.OVER) else place.leave(id)
        }
        val unsure = place.waiting().filter { it.unsure }.map { it.alert.id }.toSet()
        val shown = alerts.filter { alert ->
            val press = pressed[alert.id]
            // The computer wrote this list before it could read an answer sent on the same line.
            val lost = if (press != null) press.line !== from else alert.id in unsure
            if (lost) {
                settled(alert.id)
                place.show(alert, AlertWords.PRESS_AGAIN)
            }
            one(alert)
        }
        confirm(from, shown.map { it.id })
    }

    /** False when it could not be shown: the computer keeps it then. */
    private fun one(alert: Alert): Boolean {
        if (place.rang(alert.id)) return true
        if (!place.canShow()) return false
        place.diary("alert: ${alert.kind}")
        place.show(alert)
        return true
    }

    private fun confirm(on: Line, ids: List<String>) {
        if (ids.isEmpty()) return
        try {
            on.socket.send(seenText(ids))
        } catch (_: IOException) {
            // The computer sends them again; each rings once.
        }
    }

    private fun over(said: FromComputer.Over) {
        val press = settled(said.id)
        // After "Not confirmed" it says in any case what became of it.
        val open = place.waiting().find { it.unsure && it.alert.id == said.id }?.alert ?: press?.alert
        val asPressed = press == null || said.how == (if (press.approve) "approved" else "denied")
        if (open == null || (asPressed && press?.late == false)) place.leave(said.id)
        else place.say(open, AlertWords.ended(said.how, said.words))
    }

    // ── A press ──────────────────────────────────────────────────────────

    /**
     * Only on a line that has just answered. A press into a dead one would wait
     * in the phone and arrive whenever the line came back.
     */
    private fun answer(alert: Alert, approve: Boolean) {
        val before = pressed[alert.id]
        // Still under way on this line. After "Not confirmed" the person may press again.
        if (before != null && before.line === line && !before.late) return
        val unsure = before != null || place.waiting().any { it.unsure && it.alert.id == alert.id }
        val until = System.nanoTime() + times.press * 1_000_000
        fun left() = ((until - System.nanoTime()) / 1_000_000).coerceAtLeast(1)
        val computer = place.who
        val target = wanted()
        // Another computer meanwhile: its notices are not this one's.
        if (place.who != computer) return
        if (target != null && !alive(target, times.firstPing)) {
            hangUp()
            place.show(alert, AlertWords.SENDING, unsure)
            tries = 0
            if (connect(target, left()) && !alive(target, left())) hangUp()
        }
        val on = line
        try {
            if (on == null) throw IOException("no line")
            on.socket.send(answerText(alert, approve))
        } catch (_: IOException) {
            place.diary("a press was not sent")
            // Refused: its notices are gone, and the one that says why is up.
            if (stands != LinkState.REFUSED) place.show(alert, AlertWords.notSent(stands, place.vpn), unsure)
            return
        }
        place.diary("a press was sent")
        val press = Press(alert, approve, on)
        pressed[alert.id] = press
        press.wait = later(times.confirm) { if (pressed[alert.id] === press) unconfirmed(press) }
    }

    /** What became of a press is known now. */
    private fun settled(id: String): Press? = pressed.remove(id)?.also { it.wait?.cancel() }

    private fun unconfirmed(press: Press) {
        place.diary("a press was not confirmed")
        press.late = true
        place.show(press.alert, AlertWords.NOT_CONFIRMED, unsure = true)
        if (line !== press.line) return
        val target = wanted() ?: return
        hangUp()
        tries = 0
        connect(target, times.dial)
    }

    // ── The one thread ───────────────────────────────────────────────────

    /** False when the link has been stopped. */
    private fun order(work: () -> Unit): Boolean = try {
        desk.execute { run(work) }
        true
    } catch (_: RejectedExecutionException) {
        false
    }

    private class Later(private val awake: AutoCloseable?) {
        var timer: ScheduledFuture<*>? = null

        fun cancel() {
            timer?.cancel(false)
            awake?.close()
        }
    }

    private fun later(ms: Long, work: () -> Unit): Later {
        val awake = if (ms <= times.staysAwake) place.awake() else null
        val later = Later(awake)
        try {
            later.timer = desk.schedule({ run { AutoCloseable { awake?.close() }.use { work() } } }, ms, TimeUnit.MILLISECONDS)
        } catch (_: RejectedExecutionException) {
            later.cancel()
        }
        return later
    }

    /** A fault in one step must not end the alerts: the next look goes on. */
    private fun run(work: () -> Unit) {
        try {
            place.awake().use { work() }
        } catch (e: Exception) {
            place.diary("fault: ${e.javaClass.simpleName}")
        }
    }
}
