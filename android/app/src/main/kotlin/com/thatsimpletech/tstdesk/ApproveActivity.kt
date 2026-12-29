package com.thatsimpletech.tstdesk

import android.app.Activity
import android.app.KeyguardManager
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.view.WindowManager

/**
 * Approve on Android 8 to 11, where the button on a notice can't ask for the
 * finger or the PIN itself (TD-5599). It shows nothing of its own.
 */
class ApproveActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val guard = getSystemService(KeyguardManager::class.java)
        if (!guard.isKeyguardLocked) return send()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED)
        }
        guard.requestDismissKeyguard(
            this,
            object : KeyguardManager.KeyguardDismissCallback() {
                override fun onDismissSucceeded() = after(UnlockAnswer.DONE)
                override fun onDismissCancelled() = after(UnlockAnswer.CANCELLED)
                override fun onDismissError() = after(UnlockAnswer.ERROR)

                private fun after(answer: UnlockAnswer) = if (approvesAfter(answer, guard.isKeyguardLocked)) send() else finish()
            },
        )
    }

    private fun send() {
        sendBroadcast(
            Intent(this, AlertReceiver::class.java).setAction(ACTION_APPROVE)
                .putExtras(intent).addFlags(Intent.FLAG_RECEIVER_FOREGROUND),
        )
        finish()
    }
}
