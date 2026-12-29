package com.thatsimpletech.tstdesk

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Everything that wakes the alerts (TD-5599): the alarm, the phone's restart,
 * the app's update, the app being opened, and the buttons on a notice.
 */
class AlertReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val desk = AlertDesk.of(context)
        if (!AlertWish(alertsFolder(context)).on) return desk.off()
        if (intent.action == AlertNotices.ACTION_SWIPED) {
            desk.swiped = true
            return
        }
        if (intent.action == AlertNotices.ACTION_WIPED) {
            Alert.of(intent.getStringExtra(EXTRA_ALERT))?.let(desk::wiped)
            return
        }
        if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) desk.begun()
        val stays = desk.service != null || (desk.canShow() && !desk.refused && AlertService.start(context))
        val approve = intent.action == ACTION_APPROVE
        // Without the service this process lasts only as long as the broadcast does.
        val done: () -> Unit = if (stays) ({}) else ending(goAsync(), if (approve || intent.action == ACTION_DENY) PRESS_MS else LOOK_MS)
        if (!approve && intent.action != ACTION_DENY) {
            return desk.look(intent.action?.substringAfterLast('.') ?: "", eager = intent.action != ACTION_LOOK, done)
        }
        val alert = Alert.of(intent.getStringExtra(EXTRA_ALERT))
        if (alert != null) desk.press(alert, approve, done) else done()
    }

    /** Ends the broadcast once the work is done, and in any case before Android loses its patience. */
    private fun ending(broadcast: PendingResult, patience: Long): () -> Unit {
        val open = AtomicBoolean(true)
        val end = { if (open.compareAndSet(true, false)) broadcast.finish() }
        Handler(Looper.getMainLooper()).postDelayed(end, patience)
        return end
    }

    private companion object {
        /** Android waits ten seconds for a press and a minute for the rest. */
        const val PRESS_MS = 9_000L
        const val LOOK_MS = 25_000L
    }
}
