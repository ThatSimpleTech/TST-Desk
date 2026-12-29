package com.thatsimpletech.tstdesk

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.text.TextPaint
import android.util.TypedValue

const val ACTION_LOOK = "com.thatsimpletech.tstdesk.alerts.LOOK"
const val ACTION_OPENED = "com.thatsimpletech.tstdesk.alerts.OPENED"
const val ACTION_APPROVE = "com.thatsimpletech.tstdesk.alerts.APPROVE"
const val ACTION_DENY = "com.thatsimpletech.tstdesk.alerts.DENY"

/** The alert itself, in a press and in its own notice: the app may have been away in between. */
const val EXTRA_ALERT = "tstdesk.alert"
private const val EXTRA_UNSURE = "tstdesk.unsure"

/**
 * The phone's notices for the alerts (TD-5599): builds them, puts one in the
 * other's place, takes them away. Each alert's notice carries the alert.
 */
class AlertNotices(private val context: Context) {
    private val manager = context.getSystemService(NotificationManager::class.java)

    init {
        for ((id, name, importance) in listOf(
            Triple(QUIET, "Connection", NotificationManager.IMPORTANCE_LOW),
            Triple(NEEDS_YOU, "Needs you", NotificationManager.IMPORTANCE_HIGH),
            // Rings, but doesn't pop up: a pop-up shows the buttons and may cut the line above them to one row.
            Triple(NEEDS_YOU_LONG, "Needs you, longer commands", NotificationManager.IMPORTANCE_DEFAULT),
            Triple(ENDINGS, "Finished or failed", NotificationManager.IMPORTANCE_DEFAULT),
        )) {
            manager.createNotificationChannel(NotificationChannel(id, name, importance))
        }
    }

    /** Whether the person lets this app show its questions, in Android's own settings. */
    fun allowed(): Boolean = manager.areNotificationsEnabled() &&
        manager.getNotificationChannel(NEEDS_YOU)?.importance != NotificationManager.IMPORTANCE_NONE

    /** The one that stays while the alerts are on. */
    fun quiet(state: LinkState, vpn: Boolean): Notification {
        val (title, line) = AlertWords.of(state, vpn)
        return Notification.Builder(context, QUIET).setSmallIcon(R.drawable.ic_alert)
            .setContentTitle(title).setContentText(line.ifEmpty { null })
            .setOngoing(true).setShowWhen(false).setLocalOnly(true)
            .setContentIntent(open("", QUIET_ID.toString()))
            .setDeleteIntent(gone())
            .build()
    }

    fun showQuiet(state: LinkState, vpn: Boolean) = manager.notify(QUIET_ID, quiet(state, vpn))

    fun leaveQuiet() = manager.cancel(QUIET_ID)

    /** The computer has taken this phone off its list. Said once; everything else of it is gone. */
    fun refused() {
        manager.notify(
            REFUSED_ID,
            Notification.Builder(context, ENDINGS).setSmallIcon(R.drawable.ic_alert)
                .setContentTitle(AlertWords.REFUSED).setContentText("Scan the code on the computer again.")
                .setAutoCancel(true).setShowWhen(true).setLocalOnly(true)
                .setContentIntent(open("", REFUSED_ID.toString())).build(),
        )
    }

    fun show(alert: Alert, note: String?, unsure: Boolean) {
        // What a chat said last is news of yesterday once there is something newer.
        if (!alert.waits && alert.chat.isNotEmpty()) {
            up().filter { !it.alert.waits && it.alert.chat == alert.chat && it.alert.id != alert.id }.forEach { leave(it.alert.id) }
        }
        val rows = rows(alert.text)
        val buttons = alertButtons(alert, fits = rows <= FULL_ROWS)
        val channel = when {
            !alert.needsYou -> ENDINGS
            AlertButton.APPROVE in buttons && rows > ONE_ROW -> NEEDS_YOU_LONG
            else -> NEEDS_YOU
        }
        val built = plain(alert, channel, listOfNotNull(alert.text.ifEmpty { null }, note).joinToString("\n"), note ?: alert.text)
        built.extras.putBoolean(EXTRA_UNSURE, unsure)
        buttons.forEach { built.addAction(button(it, alert)) }
        manager.notify(alert.id, ALERT_ID, built.build())
    }

    /** The last words about a question. */
    fun say(alert: Alert, words: String) =
        manager.notify(alert.id, ALERT_ID, plain(alert.closed(), ENDINGS, "${alert.text}\n$words", words).build())

    fun leave(id: String) = manager.cancel(id, ALERT_ID)

    /** What is up right now, read from the notices themselves. */
    fun up(): List<Waiting> = manager.activeNotifications.mapNotNull { shown ->
        val extras = shown.notification.extras
        Alert.of(extras.getString(EXTRA_ALERT))?.let { Waiting(it, extras.getBoolean(EXTRA_UNSURE)) }
    }

    /** All of a computer's alerts; the quiet one belongs to the service. */
    fun clear() {
        up().forEach { leave(it.alert.id) }
        manager.cancel(REFUSED_ID)
    }

    private fun plain(alert: Alert, channel: String, whole: String, folded: String): Notification.Builder {
        val covered = Notification.Builder(context, channel).setSmallIcon(R.drawable.ic_alert)
            .setContentTitle(if (channel == ENDINGS) AlertWords.COVERED_ENDING else AlertWords.COVERED).build()
        val built = Notification.Builder(context, channel).setSmallIcon(R.drawable.ic_alert)
            .setContentTitle(alert.title).setContentText(folded)
            // The long form: folded there are no buttons, unfolded there is everything.
            .setStyle(Notification.BigTextStyle().bigText(whole))
            .setVisibility(Notification.VISIBILITY_PRIVATE).setPublicVersion(covered)
            .setOnlyAlertOnce(true).setShowWhen(true).setLocalOnly(true)
            // A question or a pause stays until it is over; anything else is done with once it is opened.
            .setAutoCancel(!alert.open)
            .setDeleteIntent(wiped(alert))
            .setContentIntent(open(alert.chat, alert.id))
        // The small line beside the app's name. The covered notice hasn't it.
        if (alert.chatName.isNotEmpty()) built.setSubText(alert.chatName)
        built.extras.putString(EXTRA_ALERT, alert.toJson())
        return built
    }

    private fun button(which: AlertButton, alert: Alert): Notification.Action {
        val intent = when (which) {
            AlertButton.OPEN -> open(alert.chat, alert.id)
            AlertButton.APPROVE -> press(ACTION_APPROVE, alert)
            AlertButton.DENY -> press(ACTION_DENY, alert)
        }
        val built = Notification.Action.Builder(null, which.label, intent)
        // Android asks for the finger, the face or the PIN itself. Older ones: ApproveActivity.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) built.setAuthenticationRequired(which == AlertButton.APPROVE)
        return built.build()
    }

    /** The chat and the call stand in the address: two buttons can never be taken for one another. */
    private fun press(action: String, alert: Alert): PendingIntent {
        val asksItself = action == ACTION_APPROVE && Build.VERSION.SDK_INT < Build.VERSION_CODES.S
        val intent = Intent(context, if (asksItself) ApproveActivity::class.java else AlertReceiver::class.java)
            .setAction(action)
            .setData(address(action, alert.chat, alert.call))
            .putExtra(EXTRA_ALERT, alert.toJson())
        val flags = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        return if (asksItself) PendingIntent.getActivity(context, 0, intent, flags)
        else PendingIntent.getBroadcast(context, 0, intent.addFlags(Intent.FLAG_RECEIVER_FOREGROUND), flags)
    }

    private fun open(chat: String, id: String): PendingIntent = PendingIntent.getActivity(
        context,
        0,
        Intent(context, MainActivity::class.java).setAction(Intent.ACTION_VIEW)
            .setData(if (chat.isEmpty()) address(APP, "", id) else address(OPENS_CHAT, chat, id)),
        PendingIntent.FLAG_IMMUTABLE,
    )

    /** From Android 14 on the quiet notice can be swiped away. It then stays away. */
    private fun gone(): PendingIntent = PendingIntent.getBroadcast(
        context,
        0,
        Intent(context, AlertReceiver::class.java).setAction(ACTION_SWIPED),
        PendingIntent.FLAG_IMMUTABLE,
    )

    /** Android sends this when the person takes the notice away, and not when it does so itself or this app does. */
    private fun wiped(alert: Alert): PendingIntent = PendingIntent.getBroadcast(
        context,
        0,
        Intent(context, AlertReceiver::class.java).setAction(ACTION_WIPED)
            .setData(address(ACTION_WIPED, alert.chat, alert.id))
            .putExtra(EXTRA_ALERT, alert.toJson()),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    /** How many rows of an unfolded notice the text fills, measured with this phone's letters. */
    private fun rows(text: String): Double {
        val screen = context.resources.displayMetrics
        val paint = TextPaint().apply { textSize = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, NOTICE_SP, screen) }
        return paint.measureText(text).toDouble() / (minOf(screen.widthPixels, screen.heightPixels) * ROW_SHARE)
    }

    companion object {
        const val ACTION_SWIPED = "com.thatsimpletech.tstdesk.alerts.SWIPED"
        const val ACTION_WIPED = "com.thatsimpletech.tstdesk.alerts.WIPED"
        const val QUIET_ID = 1
        private const val REFUSED_ID = 2
        private const val ALERT_ID = 3
        private const val APP = "app"
        private const val QUIET = "link"
        private const val NEEDS_YOU = "needs_you"
        private const val NEEDS_YOU_LONG = "needs_you_long"
        private const val ENDINGS = "endings"

        /** The size of a notice's text, and the part of the screen's width one row of it surely has. */
        private const val NOTICE_SP = 14f
        private const val ROW_SHARE = 0.5
        private const val ONE_ROW = 1.0

        /** Unfolded, Android shows about nine rows above the buttons. These are ten of the half rows above. */
        private const val FULL_ROWS = 10.0

        private fun address(what: String, chat: String, call: String): Uri =
            Uri.Builder().scheme(OPENS_SCHEME).authority(what).appendPath(chat).appendPath(call).build()
    }
}
