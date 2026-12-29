package com.thatsimpletech.tstdesk

import android.app.AlarmManager
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.os.Build
import android.os.PowerManager
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.nio.file.Files
import java.security.Key
import java.security.KeyStoreSpi
import java.security.Provider
import java.security.Security
import java.security.cert.Certificate
import java.util.Collections
import java.util.Date
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.spec.SecretKeySpec

/**
 * A phone for the tests of the alerts' own Android side (TD-5599): the small
 * Android in `src/test/java/android`, with this app's receiver and its
 * [ApproveActivity] in it. One at a time: Android's classes are for the whole process.
 */
class StandInPhone(android: Int = 35) : AutoCloseable {
    val context = Context()
    val notices = NotificationManager()
    val lock = KeyguardManager()
    val alarms = AlarmManager()
    val networks = ConnectivityManager()

    /** What was sent to this app's receiver, the oldest first. */
    val sent = CopyOnWriteArrayList<Intent>()

    /** The windows that a press has opened. */
    val opened = CopyOnWriteArrayList<ApproveActivity>()

    /** The alerts' service, once Android has let it start. */
    @Volatile var service: AlertService? = null

    /** Whether the receiver gets what is sent to it. */
    var receives = false
    private val keys = PhoneKeys()
    val folder: File = Files.createTempDirectory("tstdesk-phone").toFile()

    init {
        Security.addProvider(keys)
        Build.VERSION.SDK_INT = android
        Context.folder = folder
        Context.onService = null
        Context.services.clear()
        for (one in listOf(notices, lock, alarms, PowerManager(), networks)) Context.services[one.javaClass] = one
        Context.onBroadcast = java.util.function.Consumer { intent ->
            if (intent.target == AlertReceiver::class.java) {
                sent += intent
                if (receives) AlertReceiver().onReceive(context, intent)
            }
        }
        Context.onActivity = java.util.function.Consumer { intent ->
            if (intent.target == ApproveActivity::class.java) opened += ApproveActivity().also { it.intent = intent; it.create() }
        }
        desk(null)
    }

    /** From here on Android lets the app start its service, as it does while the app is open. */
    fun allowService() {
        Context.onService = java.util.function.Consumer { intent ->
            val running = service?.takeIf { !it.stopped } ?: AlertService().also { service = it; it.onCreate() }
            running.onStartCommand(intent, 0, 1)
        }
    }

    /** The phone's restart, the alarm, the app being opened. */
    fun wake(action: String) = context.sendBroadcast(Intent(context, AlertReceiver::class.java).setAction(action))

    /** The app is paired with this computer, and the alerts are switched on. */
    fun switchOn(computer: StandInComputer, token: String = StandInComputer.KEY) {
        var sealed = ""
        val vault = AttachVault(KeystoreSealer(), object : BlobStore {
            override fun read(): String? = null
            override fun write(value: String) { sealed = value }
            override fun remove() = Unit
        })
        check(vault.save("""{"host":"127.0.0.1","port":${computer.port},"token":"$token","deviceId":"d1"}"""))
        AlertWish(alertsFolder(context)).write(true, sealed)
    }

    fun shown(id: String): Notification? = notices.shown(id)

    fun button(id: String, which: AlertButton): Notification.Action? = shown(id)?.actions?.find { it.title == which.label }

    fun press(id: String, which: AlertButton) = checkNotNull(button(id, which)) { "no ${which.label} on $id" }.actionIntent.send()

    /** The person wipes a notice away. Android tells the app, which it doesn't when the app takes it away. */
    fun wipe(id: String) {
        val wiped: PendingIntent = checkNotNull(shown(id)).wiped
        synchronized(notices) { notices.up.remove(id) }
        wiped.send()
    }

    /** In Android's own settings the person turns one kind of this app's notices off, or on again. */
    fun turn(kind: NoticeKind, on: Boolean) {
        AlertNotices(context)
        notices.channels.getValue(kind.channel).importance = if (on) NotificationManager.IMPORTANCE_HIGH else NotificationManager.IMPORTANCE_NONE
    }

    /** What the switch in Settings is told. */
    fun told(): org.json.JSONObject {
        var told = ""
        AlertSwitch(android.app.Activity()) { told = it }.tell()
        return org.json.JSONObject(told)
    }

    fun until(what: String, holds: () -> Boolean) {
        val end = System.nanoTime() + 5_000_000_000
        while (!holds()) {
            if (System.nanoTime() > end) throw AssertionError("not within 5 s: $what. ${diary()}")
            Thread.sleep(5)
        }
    }

    /** What the alerts have written down, for a test that fails. */
    private fun diary() = java.io.StringWriter().also { AlertDesk.of(context).tell(java.io.PrintWriter(it, true)) }.toString()

    override fun close() {
        if (receives) AlertDesk.of(context).off()
        desk(null)
        Security.removeProvider(keys.name)
        folder.deleteRecursively()
    }

    /** The app's process begins anew: its one desk is made when somebody asks for it. */
    private fun desk(desk: AlertDesk?) =
        AlertDesk::class.java.getDeclaredField("only").apply { isAccessible = true }.set(null, desk)

    /** Android itself calls this. */
    private fun ApproveActivity.create() = ApproveActivity::class.java
        .getDeclaredMethod("onCreate", android.os.Bundle::class.java).apply { isAccessible = true }.invoke(this, null)
}

/** Android's key store with one key, always there. */
class PhoneKeys : Provider("AndroidKeyStore", 1.0, "for the tests") {
    init {
        put("KeyStore.AndroidKeyStore", Store::class.java.name)
    }

    class Store : KeyStoreSpi() {
        override fun engineGetKey(alias: String?, password: CharArray?): Key = SecretKeySpec(ByteArray(32), "AES")
        override fun engineContainsAlias(alias: String?) = true
        override fun engineIsKeyEntry(alias: String?) = true
        override fun engineSize() = 1
        override fun engineAliases() = Collections.emptyEnumeration<String>()
        override fun engineLoad(from: InputStream?, password: CharArray?) = Unit
        override fun engineStore(to: OutputStream?, password: CharArray?) = Unit
        override fun engineDeleteEntry(alias: String?) = Unit
        override fun engineIsCertificateEntry(alias: String?) = false
        override fun engineGetCertificate(alias: String?): Certificate? = null
        override fun engineGetCertificateChain(alias: String?): Array<Certificate>? = null
        override fun engineGetCertificateAlias(cert: Certificate?): String? = null
        override fun engineGetCreationDate(alias: String?): Date? = null
        override fun engineSetKeyEntry(alias: String?, key: Key?, password: CharArray?, chain: Array<Certificate>?) = Unit
        override fun engineSetKeyEntry(alias: String?, key: ByteArray?, chain: Array<Certificate>?) = Unit
        override fun engineSetCertificateEntry(alias: String?, cert: Certificate?) = Unit
    }
}
