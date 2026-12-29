package com.thatsimpletech.tstdesk

import android.annotation.SuppressLint
import android.app.AlarmManager
import android.app.KeyguardManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.PowerManager
import android.os.SystemClock
import java.io.File
import java.io.PrintWriter
import java.time.LocalTime
import java.time.temporal.ChronoUnit

/** Where the alerts keep their small files. */
fun alertsFolder(context: Context) = File(context.filesDir, "alerts")

/**
 * Android's side of [AlertLink] (TD-5599), one for the alerts' process. The
 * service only keeps that process alive; whoever comes first, the service, an
 * alarm or a press, finds the same desk.
 */
class AlertDesk private constructor(private val context: Context) : AlertPlace {
    private val folder = alertsFolder(context)
    private val wish = AlertWish(folder)
    private val memory = AlertMemory(folder)
    private val standing = AlertStanding(folder)
    private val notices = AlertNotices(context)
    // Reads only: this process never makes a key and never drops what the app has saved.
    private val vault = AttachVault(KeystoreSealer(makesKey = false), wish.computer)
    private val lines = ArrayDeque<String>()
    private var link: AlertLink? = null
    private var said: Pair<LinkState, Boolean>? = null

    /** Set by the service while it runs. */
    @Volatile var service: AlertService? = null

    /** The quiet notice was swiped away and stays away until the service starts anew. */
    @Volatile var swiped = false

    val state: LinkState get() = said?.first ?: LinkState.CONNECTING

    /** This computer doesn't know the phone any more. A look may still ask, but nothing stays on for it. */
    val refused: Boolean get() = standing.read() == LinkState.REFUSED

    fun look(why: String, eager: Boolean = true, then: () -> Unit = {}) {
        // Before the look, not after it: Android may end this process in the middle.
        if (wish.on) nextLook(context)
        started().look(why, eager) {
            if (refused) noLook(context)
            then()
        }
    }

    fun press(alert: Alert, approve: Boolean, then: () -> Unit = {}) = started().press(alert, approve, then)

    @Synchronized
    private fun started(): AlertLink = link ?: AlertLink(this).also { link = it }

    /** The line goes. A look or a press begins a new one. */
    @Synchronized
    fun stop() {
        link?.stop()
        link = null
        said = null
        if (!refused) standing.write(LinkState.CONNECTING)
        notices.leaveQuiet()
    }

    /** The switch is off. */
    fun off() {
        service?.stopSelf()
        stop()
        notices.clear()
    }

    /** The person has wiped this one away: it doesn't come back, unless there is something new to say about it. */
    fun wiped(alert: Alert) = memory.wipe(alert.id)

    /** After a restart of the phone or an update of the app no notice is left. */
    fun begun() = memory.forget()

    // ── AlertPlace ───────────────────────────────────────────────────────

    override fun saved(): Saved {
        val (status, text) = vault.peek()
        return if (status == AttachVault.STATUS_UNAVAILABLE) Saved.Later else Saved.of(text)
    }

    override fun canShow() = wish.on && notices.allowed()

    override fun hidden(alert: Alert) = notices.hidden(alert)

    override var who: String
        get() = memory.who
        set(value) {
            notices.clear()
            memory.begin(value)
        }

    override var anew: Boolean
        get() = memory.round != wish.round
        set(value) {
            if (!value) memory.round = wish.round
        }

    /** The app's own network is Tailscale's while Tailscale is on. */
    override val vpn: Boolean
        get() {
            val manager = context.getSystemService(ConnectivityManager::class.java)
            return manager.getNetworkCapabilities(manager.activeNetwork)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
        }

    /** Not for a lock screen that only wants a swipe: there is nothing to prove. */
    override val locked: Boolean get() = context.getSystemService(KeyguardManager::class.java).isDeviceLocked

    override fun shown(alert: Alert) = memory.shown(alert, up = notices.up().any { it.alert.id == alert.id })

    override fun show(alert: Alert, note: String?, unsure: Boolean) {
        // Switched off this very moment: the app has taken the notices away already.
        if (!wish.on) return
        notices.show(alert, note, unsure)
        memory.ring(alert.id)
    }

    override fun waiting() = notices.up().filter { it.alert.open }

    override fun leave(id: String) {
        // Not the last words about it: they ask for nothing any more, and nobody may have read them yet.
        if (notices.up().any { it.alert.id == id && (it.alert.open || it.alert.needsYou) }) notices.leave(id)
    }

    override fun say(alert: Alert, words: String) = notices.say(alert, words)

    override fun state(state: LinkState) {
        val now = state to vpn
        if (now == said) return
        val before = said?.first
        said = now
        standing.write(state)
        context.sendBroadcast(Intent(ACTION_STANDING).setPackage(context.packageName))
        if (state == LinkState.REFUSED && before != state) return end()
        if (state != LinkState.ON) return showQuiet()
        memory.toldRefused = false
        // Known again after all, or Android had refused the service before.
        if (service == null && wish.on) AlertService.start(context) else showQuiet()
    }

    private fun showQuiet() {
        if (service != null && !swiped && wish.on) said?.let { (state, vpn) -> notices.showQuiet(state, vpn) }
    }

    /** Nothing more comes from this computer: one notice says so, and the service ends. A new pairing starts it again. */
    private fun end() {
        notices.clear()
        if (!memory.toldRefused) notices.refused()
        memory.toldRefused = true
        noLook(context)
        service?.stopSelf()
    }

    override fun awake(): AutoCloseable {
        val lock = context.getSystemService(PowerManager::class.java)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "tstdesk:alerts")
        lock.acquire(AWAKE_MS)
        return AutoCloseable { if (lock.isHeld) lock.release() }
    }

    override fun diary(line: String) = synchronized(lines) {
        lines.addLast("${LocalTime.now().truncatedTo(ChronoUnit.SECONDS)} $line")
        while (lines.size > DIARY) lines.removeAt(0)
    }

    /** `adb shell dumpsys activity service com.thatsimpletech.tstdesk/.AlertService` */
    fun tell(writer: PrintWriter) = synchronized(lines) { lines.forEach(writer::println) }

    companion object {
        /** To the app's window: how the connection stands has changed. */
        const val ACTION_STANDING = "com.thatsimpletech.tstdesk.alerts.STANDING"

        private const val LOOK_EVERY_MS = 15 * 60_000L

        /** The longest step, a look with a dead line and a new one, takes twenty seconds. */
        private const val AWAKE_MS = 30_000L
        private const val DIARY = 500

        @Volatile private var only: AlertDesk? = null

        fun of(context: Context): AlertDesk = only ?: synchronized(this) {
            only ?: AlertDesk(context.applicationContext).also { only = it }
        }

        /**
         * A sleeping phone counts no time, so an alarm wakes it. An app that may
         * run in the background gets an exact one without a permission; else
         * Android refuses that and takes its time, about an hour. It is tried,
         * because `canScheduleExactAlarms` speaks of the permission only.
         */
        @SuppressLint("MissingPermission", "ScheduleExactAlarm")
        fun nextLook(context: Context) {
            val alarms = context.getSystemService(AlarmManager::class.java)
            val at = SystemClock.elapsedRealtime() + LOOK_EVERY_MS
            try {
                alarms.setExactAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, alarm(context))
            } catch (_: SecurityException) {
                alarms.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, alarm(context))
            }
        }

        fun noLook(context: Context) = context.getSystemService(AlarmManager::class.java).cancel(alarm(context))

        private fun alarm(context: Context): PendingIntent = PendingIntent.getBroadcast(
            context,
            0,
            Intent(context, AlertReceiver::class.java).setAction(ACTION_LOOK),
            PendingIntent.FLAG_IMMUTABLE,
        )
    }
}
