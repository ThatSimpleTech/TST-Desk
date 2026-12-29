package com.thatsimpletech.tstdesk

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.NotificationManager
import android.content.ActivityNotFoundException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import android.webkit.JavascriptInterface
import org.json.JSONObject

const val ALERTS_FUNCTION = "__tstDeskAlerts"
const val ALERTS_CALLBACK = "__tstDeskOnAlerts"
const val OPEN_CHAT_CALLBACK = "__tstDeskOnOpenChat"

/** Script that asks the page what the person pressed. `null` when it was nothing. */
fun pageAlertsScript(): String =
    "(function(){var f=window.$ALERTS_FUNCTION;if(typeof f!=='function')return null;" +
        "try{return f();}catch(e){setTimeout(function(){throw e;},0);return null;}})()"

/** What the person can ask for in Settings, "This device". */
enum class AlertWant(val word: String) { ON("on"), OFF("off"), NOTICES("notices"), BACKGROUND("background") }

/** Reads what evaluateJavascript hands back for [pageAlertsScript], which is JSON. */
fun alertWant(result: String?): AlertWant? = AlertWant.entries.find { result == "\"${it.word}\"" }

/** What `__tstDeskOnAlerts` receives. [notices], [background]: Android's two answers. */
fun alertsJson(on: Boolean, notices: Boolean, background: Boolean, line: String): String = JSONObject()
    .put("on", on).put("notices", notices).put("background", background).put("line", line)
    .toString()

/**
 * The `TstDeskAlerts` object. WebView injects it into iframes too, so it takes
 * nothing: a call only makes the app ask the main frame what the person
 * pressed, and tell it how things stand. Calls arrive on WebView's bridge thread.
 */
class AlertsBridge(private val onAsk: () -> Unit) {
    @JavascriptInterface
    fun asked() = onAsk()
}

/**
 * The switch "Alerts from this computer" (TD-5599), the app's side of it:
 * Android's two questions, and what the page shows. The alerts themselves run
 * in [AlertService]'s process.
 */
class AlertSwitch(private val activity: Activity, private val tellPage: (String) -> Unit) {
    /** Not before it is used: an activity has no folder yet while it is being made. */
    private val wish by lazy { AlertWish(alertsFolder(activity)) }
    private val changes = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = tell()
    }

    /** The window comes to the front: Android's answers may have changed, and the line is looked at. */
    fun shown() {
        val filter = IntentFilter(AlertDesk.ACTION_STANDING)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            activity.registerReceiver(changes, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            // It carries nothing: whoever sends it only makes the app read its own file again.
            @SuppressLint("UnspecifiedRegisterReceiverFlag")
            activity.registerReceiver(changes, filter)
        }
        if (wish.on) look()
        tell()
    }

    fun hidden() = activity.unregisterReceiver(changes)

    fun want(want: AlertWant?) {
        when (want) {
            AlertWant.ON -> turnOn()
            AlertWant.OFF -> turnOff(activity)
            AlertWant.NOTICES -> openNoticeSettings()
            AlertWant.BACKGROUND -> askForBackground()
            null -> Unit
        }
        tell()
    }

    private fun turnOn() {
        synchronized(AlertSwitch) { wish.write(true, PrefsBlobStore(activity).read()) }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU && !notices() &&
            activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            activity.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTICES_REQUEST)
        } else {
            answered()
        }
    }

    /** Android's first question is answered, and the second one follows. */
    fun answered() {
        if (!wish.on) return
        if (notices()) {
            AlertService.start(activity)
            if (!background()) askForBackground()
        }
        tell()
    }

    /** Android's second question is answered: from now on the alarm may be exact. */
    fun answeredBackground() {
        if (wish.on) look()
        tell()
    }

    private fun askForBackground() {
        // Asking directly is what this app needs it for: its own line has to outlive the phone's sleep.
        @SuppressLint("BatteryLife")
        val ask = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${activity.packageName}"))
        open(ask, Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
    }

    private fun openNoticeSettings() = open(
        Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, activity.packageName),
        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${activity.packageName}")),
    )

    @Suppress("DEPRECATION")
    private fun open(first: Intent, other: Intent) {
        try {
            activity.startActivityForResult(first, BACKGROUND_REQUEST)
        } catch (_: ActivityNotFoundException) {
            runCatching { activity.startActivityForResult(other, BACKGROUND_REQUEST) }
        }
    }

    private fun look() = activity.sendBroadcast(Intent(activity, AlertReceiver::class.java).setAction(ACTION_OPENED))

    fun tell() {
        if (!wish.on) return tellPage(alertsJson(false, notices(), background(), ""))
        val any = notices()
        val off = if (any) AlertNotices(activity).off() else emptySet()
        val state = if (any) AlertStanding(alertsFolder(activity)).read() else LinkState.NO_NOTICES
        // Endings may be silenced and nothing is missing. A question may not: the page offers Android's settings then.
        val asks = NoticeKind.NEEDS_YOU !in off && NoticeKind.NEEDS_YOU_LONG !in off
        tellPage(alertsJson(true, any && asks, background(), AlertWords.line(state, vpn()) + AlertWords.hidden(off)))
    }

    /** The same question [AlertNotices.allowed] asks, without making the channels before the switch is on. */
    private fun notices(): Boolean =
        if (wish.on) AlertNotices(activity).allowed()
        else activity.getSystemService(NotificationManager::class.java).areNotificationsEnabled()

    private fun background(): Boolean =
        activity.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(activity.packageName)

    private fun vpn(): Boolean {
        val manager = activity.getSystemService(ConnectivityManager::class.java)
        return manager.getNetworkCapabilities(manager.activeNetwork)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
    }

    companion object {
        const val NOTICES_REQUEST = 5599
        const val BACKGROUND_REQUEST = 5600

        /** For good: the line, the alarm and the notices go. */
        @Synchronized
        fun turnOff(context: Context) {
            AlertWish(alertsFolder(context)).write(false, null)
            AlertDesk.noLook(context)
            context.getSystemService(NotificationManager::class.java).cancelAll()
            // The service ends itself. Stopped from here while it still starts, it would take the app with it.
            context.sendBroadcast(
                Intent(context, AlertReceiver::class.java).setAction(ACTION_OPENED).addFlags(Intent.FLAG_RECEIVER_FOREGROUND),
            )
        }

        /** The saved computer has changed ([AttachVault]). Paired anew: the alerts take the new key. Forgotten: they end. */
        @Synchronized
        fun computerChanged(context: Context, sealed: String?) {
            val wish = AlertWish(alertsFolder(context))
            if (!wish.on) return
            if (sealed == null) return turnOff(context)
            wish.write(true, sealed)
            AlertService.start(context)
        }
    }
}
