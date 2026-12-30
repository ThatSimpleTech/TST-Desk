package com.thatsimpletech.tstdesk

import java.net.URLEncoder
import kotlin.math.ceil

/*
 * What a notice of the alerts (TD-5599) shows, and what has to happen before a
 * press on it counts. Two rules of the person's own are decided here: Approve
 * on a locked phone takes the unlock first, and Approve stands only under a
 * line that is whole. Nothing of Android in here, so that the tests can hold
 * both; [AlertNotices] and [ApproveActivity] only do what this says.
 */

/** From here on (Android 12) the button on a notice can ask for the unlock itself. */
const val BUTTONS_CAN_UNLOCK = 31

/** Where a button leads, and what comes before. */
enum class PressWay {
    /** Into the app, to the chat. */
    OPENS_CHAT,

    /** It counts as it is, also on a locked phone. */
    AT_ONCE,

    /** Android asks for the finger, the face or the PIN, and passes the press on after that. */
    ANDROID_UNLOCKS,

    /** [ApproveActivity] asks for it. */
    APP_UNLOCKS,
}

fun pressWay(which: AlertButton, sdk: Int): PressWay = when (which) {
    AlertButton.OPEN -> PressWay.OPENS_CHAT
    AlertButton.DENY -> PressWay.AT_ONCE
    AlertButton.APPROVE -> if (sdk >= BUTTONS_CAN_UNLOCK) PressWay.ANDROID_UNLOCKS else PressWay.APP_UNLOCKS
}

/** What Android answers when [ApproveActivity] asks for the unlock. */
enum class UnlockAnswer { DONE, CANCELLED, ERROR }

/** Whether Approve goes out then. ERROR is also what a phone answers that isn't [locked]. */
fun approvesAfter(answer: UnlockAnswer, locked: Boolean): Boolean = when (answer) {
    UnlockAnswer.DONE -> true
    UnlockAnswer.CANCELLED -> false
    UnlockAnswer.ERROR -> !locked
}

/** [address] is the button's own, so that Android can never take two of them for one another. */
data class CardButton(val which: AlertButton, val way: PressWay, val address: String)

/** A notice: [line] is what stands there folded and in a pop-up, [whole] what stands there unfolded. */
data class AlertCard(val kind: NoticeKind, val line: String, val whole: String, val buttons: List<CardButton>)

/**
 * [rows]: how many rows of this phone the alert's text fills ([rowsOf]).
 * [note]: what became of a press. [off]: the kinds that Android doesn't show,
 * because the person has turned them off.
 */
fun alertCard(alert: Alert, note: String?, rows: Double, sdk: Int, off: Set<NoticeKind> = emptySet()): AlertCard {
    val all = alertButtons(alert, fits = rows <= FULL_ROWS)
    val usual = noticeKind(alert, all, note, oneRow = rows <= ONE_ROW)
    // What became of the person's own press has to be seen: where the usual kind is off, without Approve, which mustn't pop up there.
    val moved = note != null && usual == NoticeKind.NEEDS_YOU_LONG && usual in off
    val buttons = if (moved) all - AlertButton.APPROVE else all
    return AlertCard(
        kind = if (moved) NoticeKind.NEEDS_YOU else usual,
        line = note ?: alert.text,
        whole = listOfNotNull(alert.text.ifEmpty { null }, note).joinToString("\n"),
        buttons = buttons.map { which ->
            val address = if (which == AlertButton.OPEN) chatAddress(alert.chat, alert.id)
            else alertAddress(which.name.lowercase(), alert.chat, alert.call)
            CardButton(which, pressWay(which, sdk), address)
        },
    )
}

/** The part of the screen's smaller side that one row of a notice's text surely has. */
private const val ROW_SHARE = 0.5
private const val ONE_ROW = 1.0

/** Unfolded, Android shows about nine rows above the buttons. These are ten of the half rows above. */
private const val FULL_ROWS = 10.0

/** How many rows a text of this [width] fills, in pixels of a phone whose screen is [smallerSide] wide or high. */
fun rowsOf(width: Float, smallerSide: Int): Double = width / (smallerSide * ROW_SHARE)

/** The same for a text of several lines with these [widths]: each begins a row of its own. */
fun rowsOf(widths: List<Float>, smallerSide: Int): Double =
    if (widths.size == 1) rowsOf(widths[0], smallerSide) else widths.sumOf { ceil(rowsOf(it, smallerSide)).coerceAtLeast(ONE_ROW) }

/** `tstdesk-alert://<what>/<chat>/<id>`. Whatever stands in the names, they stay apart. */
fun alertAddress(what: String, chat: String, id: String): String {
    fun part(name: String) = URLEncoder.encode(name, "UTF-8").replace("+", "%20")
    return "$OPENS_SCHEME://$what/${part(chat)}/${part(id)}"
}

/** Opens [chat] ([chatToOpen]), or the app alone when there is none. */
fun chatAddress(chat: String, id: String): String = alertAddress(if (chat.isEmpty()) "app" else OPENS_CHAT, chat, id)
