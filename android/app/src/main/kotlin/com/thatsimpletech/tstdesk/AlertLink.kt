package com.thatsimpletech.tstdesk

import java.io.IOException
import java.util.concurrent.CompletableFuture
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/** What the link asks of the phone around it. Android's part is [AlertDesk]; the tests bring their own. */
interface AlertPlace {
    /** What the phone has saved, read anew each time: the page may have paired again meanwhile. */
    fun saved(): Saved

    /** Whether Android lets this app show notices. What can't be shown isn't confirmed either. */
    fun canShow(): Boolean

    /** Whether the person has turned off [alert]'s kind in Android's settings. */
    fun hidden(alert: Alert): Boolean

    /** The computer this phone's notices belong to ([AlertTarget.who]). Setting another one takes them all away. */
    var who: String

    /** The alerts were switched on, and no computer has been listened to since. */
    var anew: Boolean

    /** Whether a VPN is on, which on this phone is Tailscale. It decides what the person is told to try. */
    val vpn: Boolean

    /** Whether the phone is locked and wants the finger, the face or the PIN. Approve doesn't go out then. */
    val locked: Boolean

    /** Whether an alert has been shown here and needn't be shown again ([AlertMemory.shown]). */
    fun shown(alert: Alert): Boolean

    /**
     * Shows an alert, or shows it again with [note] under it. It rings only
     * when its notice isn't up. [unsure]: an answer went out and was never confirmed;
     * [waiting] tells it again, also after the app has been away.
     */
    fun show(alert: Alert, note: String? = null, unsure: Boolean = false)

    /** What is up and leaves once the computer names it no longer: questions, a pause. */
    fun waiting(): List<Waiting>

    /** Takes an alert away that is over. What [say] has said last about it stays. */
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

/** How long the link waits, in milliseconds. The plan's numbers, but for [dial], [pauses], [settled], [staysAwake] and [unlock]. */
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
    /** Right after the unlock Android can still call the phone locked. Approve waits this long for it. */
    val unlock: Long = 3_000,
)

/**
 * The phone's own connection to the computer (TD-5599): it shows what comes,
 * sends the answers, and finds out whether the line still lives. Everything
 * happens on one thread, in turn; each line has a second one that only reads.
 * A press is the one thing that doesn't wait for its turn: it cuts a look short.
 */
class AlertLink(
    private val place: AlertPlace,
    private val times: AlertTimes = AlertTimes(),
    private val path: String = "/",
) {
    private class Line(val socket: AlertSocket, val target: AlertTarget) {
        val since = System.nanoTime()
    }

    /** A press on its way out. [until]: its ten seconds count from the tap. */
    private class Wish(val alert: Alert, val approve: Boolean, val until: Long, then: () -> Unit) {
        private val then = AtomicReference<(() -> Unit)?>(then)

        fun done() {
            then.getAndSet(null)?.invoke()
        }
    }

    /** A press that has gone out on [line]. [last]: what the person pressed last on this alert. */
    private class Press(val alert: Alert, var last: Boolean, val line: Line) {
        var late = false
        var wait: Later? = null
    }

    /** A look was cut short, because a press waits. */
    private class Cut : Exception()

    private val desk = Executors.newSingleThreadScheduledExecutor { work -> Thread(work, "alerts").apply { isDaemon = true } }
    private val looks = ArrayList<() -> Unit>()
    private val pressed = HashMap<String, Press>()

    /** What the computer has named as open on this line and not taken back. */
    private val open = LinkedHashMap<String, Alert>()

    /** The alerts that ended, and how. The person may press on one that has just gone. */
    private val ended = object : LinkedHashMap<String, FromComputer.Over>() {
        override fun removeEldestEntry(eldest: Map.Entry<String, FromComputer.Over>) = size > KEPT_ALERTS
    }
    @Volatile private var line: Line? = null
    @Volatile private var stopped = false
    private var tries = 0
    private var again: Later? = null
    private var eager = false
    private var stands = LinkState.CONNECTING

    /**
     * While the one thread waits for the computer it touches nothing else, and
     * it can't leave the wait without the gate. So whoever holds the gate then
     * may do its work: a press shows at once that it is on its way.
     */
    private val gate = Any()

    /** Under [gate]: the newest press on each alert that hasn't gone out, the oldest first. */
    private val wishes = LinkedHashMap<String, Wish>()

    /** Under [gate]: ends the wait the one thread is in. Null while it isn't in one. */
    private var endWait: (() -> Unit)? = null

    /** The waits right now belong to a press, not to a look. */
    private var answering = false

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

    /** Approve or Deny on a notice. Until it has gone out, another press on the same alert takes its place. */
    fun press(alert: Alert, approve: Boolean, then: () -> Unit = {}): Boolean {
        synchronized(gate) {
            wishes.remove(alert.id)?.done()
            wishes[alert.id] = Wish(alert, approve, System.nanoTime() + times.press * 1_000_000, then)
            endWait?.let { end ->
                sending(alert)
                if (!answering) end()
            }
        }
        return order(::answerAll)
    }

    /** For good, at once, from any thread: the switch is off, or the service ends. */
    fun stop() {
        stopped = true
        // First, or the end of the line would have it dialled once more.
        desk.shutdownNow()
        line?.socket?.drop()
    }

    // ── The line ─────────────────────────────────────────────────────────

    private fun check() {
        while (true) {
            answerAll()
            try {
                return place.awake().use { lookOnce() }
            } catch (_: Cut) {
                place.diary("a press comes first")
            }
        }
    }

    private fun lookOnce() {
        val target = wanted() ?: return
        if (alive(target, times.look)) {
            state(LinkState.ON)
            // A notice may be gone meanwhile without the person, and this line names its question only once.
            return open.values.toList().forEach(::one)
        }
        hangUp()
        connect(target, times.dial)
    }

    /** Waits for the computer. A look's wait ends with [Cut] as soon as a press is there; [end] is what ends it. */
    private fun <T> waitFor(end: () -> Unit, wait: () -> T): T {
        fun pressed() = !answering && wishes.isNotEmpty()
        synchronized(gate) { if (pressed()) throw Cut() else endWait = end }
        val came = runCatching(wait)
        synchronized(gate) {
            endWait = null
            if (pressed()) throw Cut()
        }
        return came.getOrThrow()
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
        val answered = CompletableFuture<Boolean>()
        return try {
            waitFor({ answered.complete(false) }) { now.socket.answers(withinMs, answered) }
        } catch (_: IOException) {
            false
        }.also { if (!it) place.diary("the line doesn't answer") }
    }

    private fun connect(target: AlertTarget, withinMs: Long): Boolean {
        if (stands != LinkState.UNREACHED) state(LinkState.CONNECTING)
        val socket = AlertSocket(target.host, target.port, path)
        val first = try {
            waitFor(socket::drop) {
                socket.open(withinMs)
                socket.send(helloText(target.token, place.anew))
                FromComputer.of(socket.next())
            }
        } catch (e: IOException) {
            place.diary("no connection: ${e.javaClass.simpleName}")
            null
        } catch (cut: Cut) {
            socket.drop()
            throw cut
        }
        if (stopped) {
            socket.drop()
            return false
        }
        if (first is FromComputer.Welcome && first.alerts) {
            socket.stay()
            val now = Line(socket, target)
            line = now
            // In between, and it hasn't seen this line.
            if (stopped) {
                socket.drop()
                return false
            }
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
        open.clear()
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
            is FromComputer.Refusal -> tooLate(from, said)
            else -> Unit
        }
    }

    /** What is true now: a question or a pause that isn't in here is over. */
    private fun all(from: Line, alerts: List<Alert>) {
        place.anew = false
        open.clear()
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

    /** False when it could not be shown: the computer isn't told that anybody has seen it. */
    private fun one(alert: Alert): Boolean {
        if (alert.open) {
            open[alert.id] = alert
            // A question keeps its id when it is asked again, and then it isn't over.
            ended.remove(alert.id)
        }
        if (place.shown(alert)) return true
        if (!place.canShow()) return false
        if (place.hidden(alert)) {
            place.diary("hidden by Android's settings: ${alert.kind}")
            // An ending that the person doesn't want to see is done with. Somebody who is needed isn't.
            return !alert.needsYou
        }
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
        open.remove(said.id)
        // It tells this again on each new line, until it knows that the phone has read it.
        if (ended.put(said.id, said) != null) return
        val press = settled(said.id)
        // After "Not confirmed" it says in any case what became of it.
        val open = place.waiting().find { it.unsure && it.alert.id == said.id }?.alert ?: press?.alert
        if (open == null || (press?.late == false && asPressed(said, press.last))) place.leave(said.id)
        else place.say(open, AlertWords.ended(said.how, said.words))
    }

    private fun asPressed(said: FromComputer.Over, approve: Boolean) = said.how == (if (approve) "approved" else "denied")

    /** Somebody else was quicker. How it ended comes with the question's own end, before this or after it. */
    private fun tooLate(from: Line, said: FromComputer.Refusal) {
        for (press in pressed.values.filter { it.line === from && !it.late && cameTooLate(said, it.alert) }) {
            place.diary("a press came too late")
            press.wait?.cancel()
            press.late = true
            place.say(press.alert, AlertWords.OVER)
        }
    }

    // ── A press ──────────────────────────────────────────────────────────

    /** Every press that hasn't gone out, whichever came first. */
    private fun answerAll() {
        answering = true
        try {
            while (true) {
                val wish = synchronized(gate) { wishes.values.firstOrNull() } ?: return
                try {
                    place.awake().use { answer(wish) }
                } finally {
                    // But not one that has taken its place.
                    synchronized(gate) { wishes.remove(wish.alert.id, wish) }
                    wish.done()
                }
            }
        } finally {
            answering = false
        }
    }

    /**
     * Only on a line that has just answered. A press into a dead one would wait
     * in the phone and arrive whenever the line came back.
     */
    private fun answer(wish: Wish) {
        val alert = wish.alert
        ended[alert.id]?.let { said ->
            // A second tap, or it ended while the finger was on its way.
            if (!asPressed(said, wish.approve)) place.say(alert, AlertWords.ended(said.how, said.words))
            return
        }
        val before = pressed[alert.id]
        // Still under way on this line. After "Not confirmed" the person may press again.
        if (before != null && before.line === line && !before.late) {
            before.last = wish.approve
            return
        }
        val unsure = unsure(alert.id)
        // Where Android asks for the unlock, it has done so by now. A press that came another way ends here.
        if (wish.approve && !unlocked(wish)) {
            if (!replaced(wish)) {
                place.diary("Approve on a locked phone")
                place.show(alert, AlertWords.UNLOCK_FIRST, unsure)
            }
            return
        }
        fun left() = ((wish.until - System.nanoTime()) / 1_000_000).coerceAtLeast(1)
        val computer = place.who
        val target = wanted()
        // Another computer meanwhile: its notices are not this one's.
        if (place.who != computer) return
        if (target != null && !alive(target, minOf(times.firstPing, left()))) {
            hangUp()
            sending(alert)
            tries = 0
            if (connect(target, left()) && !alive(target, left())) hangUp()
        }
        // The person may have pressed again meanwhile: the last word goes out, or has time left of its own.
        val on = line
        val last = synchronized(gate) {
            val newest = wishes[alert.id] ?: return
            // An Approve in the other one's place has its own turn: nobody has looked at the lock for it.
            if (newest !== wish && (on == null || newest.approve)) return
            if (on != null) wishes.remove(alert.id)
            newest
        }
        try {
            send(last, on, unsure)
        } finally {
            last.done()
        }
    }

    private fun replaced(wish: Wish) = synchronized(gate) { wishes[wish.alert.id] !== wish }

    private fun unlocked(wish: Wish): Boolean {
        val until = System.nanoTime() + times.unlock * 1_000_000
        while (place.locked) {
            if (System.nanoTime() > until || replaced(wish)) return false
            Thread.sleep(50)
        }
        return true
    }

    private fun send(wish: Wish, on: Line?, unsure: Boolean) {
        val alert = wish.alert
        try {
            if (on == null) throw IOException("no line")
            on.socket.send(answerText(alert, wish.approve))
        } catch (_: IOException) {
            place.diary("a press was not sent")
            // Refused: its notices are gone, and the one that says why is up.
            if (stands != LinkState.REFUSED) place.show(alert, AlertWords.notSent(stands, place.vpn), unsure)
            return
        }
        place.diary("a press was sent")
        val press = Press(alert, wish.approve, on)
        pressed[alert.id] = press
        press.wait = later(times.confirm) { if (pressed[alert.id] === press) unconfirmed(press) }
    }

    /** An answer went out before, and nobody knows whether it counted. */
    private fun unsure(id: String) = id in pressed || place.waiting().any { it.unsure && it.alert.id == id }

    /** On its notice only: one that the person has wiped away meanwhile comes back with news, not with this. */
    private fun sending(alert: Alert) {
        if (place.waiting().any { it.alert.id == alert.id }) place.show(alert, AlertWords.SENDING, unsure(alert.id))
    }

    /** What became of a press is known now. */
    private fun settled(id: String): Press? = pressed.remove(id)?.also { it.wait?.cancel() }

    private fun unconfirmed(press: Press) {
        place.diary("a press was not confirmed")
        press.late = true
        place.show(press.alert, AlertWords.NOT_CONFIRMED, unsure = true)
        if (line !== press.line) return
        hangUp()
        tries = 0
        check()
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
