package com.thatsimpletech.tstdesk

import org.json.JSONException
import org.json.JSONObject
import java.net.InetAddress
import java.security.MessageDigest

/*
 * What the phone's alerts (TD-5599) are made of: the messages between the
 * computer and the phone, the buttons, the words. Nothing of Android in here,
 * so that the phone's tests can read all of it.
 */

/** The feature named in `hello`. An engine that doesn't know it takes no notice. */
const val ALERTS_FEATURE = "alerts"
/** Named beside it when the alerts were just switched on: what ended before that is no news. */
const val ALERTS_BEGIN_FEATURE = "alerts_begin"
private const val PROTOCOL_VERSION = 1

/** One alert, as the computer sends it. */
data class Alert(
    val id: String,
    /** `needs_you`, `failed`, `ended` or `first_version`. */
    val kind: String,
    val title: String,
    val text: String,
    val chat: String,
    /** The call that waits for it. Empty for an ending, a pause and everything else that waits for nobody. */
    val call: String,
    val canApprove: Boolean,
    val canDeny: Boolean,
    /** The chat's own name, for the small line beside the app's. Empty while it has none. */
    val chatName: String = "",
    /**
     * It tells of what still is so, a question or a pause: the computer names it
     * on every connection until it is over, and then it leaves. Anything else is
     * named only until the phone has shown it, and stays until the person has seen it.
     */
    val open: Boolean = call.isNotEmpty(),
) {
    /** It waits for an answer. */
    val waits: Boolean get() = call.isNotEmpty()

    /** Somebody is needed, for an answer or only to look. */
    val needsYou: Boolean get() = kind == NEEDS_YOU

    /** The same alert when nothing can be answered any more. */
    fun closed(): Alert = copy(kind = "ended", call = "", canApprove = false, canDeny = false, open = false)

    fun toJson(): String = JSONObject()
        .put("id", id).put("kind", kind).put("title", title).put("text", text)
        .put("session_id", chat).put("tool_call_id", call)
        .put("can_approve", canApprove).put("can_deny", canDeny)
        .put("chat_name", chatName).put("open", open)
        .toString()

    companion object {
        const val NEEDS_YOU = "needs_you"

        /** Null for something without an id or without words. */
        fun of(json: JSONObject?): Alert? {
            if (json == null) return null
            val alert = Alert(
                id = json.text("id"),
                kind = json.text("kind"),
                title = json.text("title"),
                text = json.text("text"),
                chat = json.text("session_id"),
                call = json.text("tool_call_id"),
                canApprove = json.optBoolean("can_approve"),
                canDeny = json.optBoolean("can_deny"),
                chatName = json.text("chat_name"),
                open = json.optBoolean("open", json.text("tool_call_id").isNotEmpty()),
            )
            return alert.takeIf { it.id.isNotEmpty() && it.title.isNotEmpty() }
        }

        fun of(raw: String?): Alert? = of(jsonOrNull(raw))
    }
}

/** What the computer says on the alert line. */
sealed interface FromComputer {
    /** The first word. [alerts] is false when its engine is older than the alerts. */
    data class Welcome(val alerts: Boolean) : FromComputer

    /** On connecting: everything that is still open, and the endings nobody has confirmed. */
    data class All(val alerts: List<Alert>) : FromComputer
    data class One(val alert: Alert) : FromComputer

    /** [how]: `approved`, `denied`, or `over` for everything else that ends a question. */
    data class Over(val id: String, val how: String, val words: String) : FromComputer

    /** [chat] and [call]: what the refused message was about. Empty from an engine before these fields. */
    data class Refusal(val code: String, val message: String = "", val chat: String = "", val call: String = "") : FromComputer

    /** Anything this app doesn't know. */
    data object Other : FromComputer

    companion object {
        fun of(raw: String?): FromComputer {
            val json = jsonOrNull(raw) ?: return Other
            return when (json.text("type")) {
                "hello_ack" -> Welcome(json.optBoolean("alerts"))
                "alerts" -> {
                    val list = json.optJSONArray("alerts")
                    All((0 until (list?.length() ?: 0)).mapNotNull { Alert.of(list?.optJSONObject(it)) })
                }
                "alert" -> Alert.of(json)?.let(::One) ?: Other
                "alert_over" -> Over(json.text("id"), json.text("how"), json.text("text"))
                "error" -> Refusal(json.text("code"), json.text("message"), json.text("session_id"), json.text("tool_call_id"))
                else -> Other
            }
        }
    }
}

fun helloText(token: String, anew: Boolean = false): String = JSONObject()
    .put("type", "hello").put("token", token).put("version", PROTOCOL_VERSION)
    .put("features", org.json.JSONArray(listOfNotNull(ALERTS_FEATURE, ALERTS_BEGIN_FEATURE.takeIf { anew })))
    .toString()

fun answerText(alert: Alert, approve: Boolean): String = JSONObject()
    .put("type", if (approve) "approve" else "deny")
    .put("session_id", alert.chat).put("tool_call_id", alert.call)
    .toString()

/** Whether the computer says of [alert]'s answer that nobody waits for it: the question is over, or its chat is gone. */
fun cameTooLate(said: FromComputer.Refusal, alert: Alert): Boolean = named(said.chat, alert.chat, said) && when (said.code) {
    "no_pending_approval" -> named(said.call, alert.call, said)
    "session_not_found" -> true
    else -> false
}

/** Its field names [id]; an older engine names it in the sentence alone. */
private fun named(field: String, id: String, said: FromComputer.Refusal): Boolean =
    if (field.isNotEmpty()) field == id else "'$id'" in said.message

fun seenText(ids: Collection<String>): String =
    JSONObject().put("type", "alert_seen").put("ids", org.json.JSONArray(ids)).toString()

private fun jsonOrNull(raw: String?): JSONObject? = try {
    raw?.let(::JSONObject)
} catch (_: JSONException) {
    null
}

/** Empty when it is missing or null, which `optString` would call "null". */
private fun JSONObject.text(name: String): String = if (isNull(name)) "" else optString(name)

// ── The buttons ──────────────────────────────────────────────────────────

enum class AlertButton(val label: String) { APPROVE("Approve"), DENY("Deny"), OPEN("Open") }

/** A notice shows this much. The engine and the window hold to the same. */
const val WHOLE_CHARS = 100

/** Below what a call does stands each of its arguments on a line of its own (TD-5612). A command has one line. */
private val ARGUMENT = Regex("\\S.*: \\S.*")

/**
 * The buttons under an alert. The computer says what may be answered here: a
 * dangerous command has none, and a tap opens the chat. [fits] is this phone's
 * part: Approve never stands under a line that is cut off.
 */
fun alertButtons(alert: Alert, fits: Boolean): List<AlertButton> {
    if (!alert.waits || !(alert.canApprove || alert.canDeny)) return emptyList()
    val whole = alert.text.length in 1..WHOLE_CHARS && '\r' !in alert.text && alert.text.split('\n').drop(1).all(ARGUMENT::matches)
    return listOfNotNull(
        AlertButton.APPROVE.takeIf { alert.canApprove && whole && fits },
        AlertButton.DENY.takeIf { alert.canDeny },
        AlertButton.OPEN,
    )
}

/** Android's channels for the alerts, by the names its settings show. The person can turn off each of them alone. */
enum class NoticeKind(val channel: String, val label: String) {
    NEEDS_YOU("needs_you", "Needs you"),
    NEEDS_YOU_LONG("needs_you_long", "Needs you, longer commands"),
    ENDINGS("endings", "Finished or failed"),
}

/**
 * Only [NoticeKind.NEEDS_YOU] pops up, and a pop-up shows the buttons under one
 * short line. So Approve pops up only when that line is the command itself, and
 * whole: neither a [note] in its place nor more than [oneRow].
 */
fun noticeKind(alert: Alert, buttons: List<AlertButton>, note: String?, oneRow: Boolean): NoticeKind = when {
    !alert.needsYou -> NoticeKind.ENDINGS
    AlertButton.APPROVE in buttons && (note != null || !oneRow) -> NoticeKind.NEEDS_YOU_LONG
    else -> NoticeKind.NEEDS_YOU
}

// ── The words ────────────────────────────────────────────────────────────

/** How the connection stands. */
enum class LinkState { CONNECTING, ON, UNREACHED, OLD_ENGINE, OLD_APP, REFUSED, NOT_PAIRED, LOCKED, NO_NOTICES }

object AlertWords {
    const val IS_TAILSCALE_ON = "Is Tailscale on?"
    const val SWITCH_TAILSCALE = "If the computer is awake, switch Tailscale off and on."
    const val SENDING = "Sending…"
    const val NOT_CONFIRMED = "Not confirmed. It may still have counted."
    const val PRESS_AGAIN = "That didn't count. Please answer again."
    const val UNLOCK_FIRST = "Not sent. Unlock the phone, then press Approve again."
    const val OVER = "This question is over. The chat says how it ended."
    const val REFUSED = "This computer no longer knows this phone."
    const val COVERED = "TST Desk needs you"
    const val COVERED_ENDING = "News from TST Desk"

    /** For the quiet notice (title, line) and, joined, for the switch in Settings. [vpn]: Tailscale says it is on. */
    fun of(state: LinkState, vpn: Boolean): Pair<String, String> = when (state) {
        LinkState.CONNECTING -> "Connecting to the computer…" to ""
        LinkState.ON -> "Alerts are on" to ""
        LinkState.UNREACHED -> "Can't reach the computer" to if (vpn) SWITCH_TAILSCALE else IS_TAILSCALE_ON
        LinkState.OLD_ENGINE -> "No alerts yet" to "Update TST Desk on the computer first."
        LinkState.OLD_APP -> "No alerts yet" to "Update TST Desk on this phone first."
        LinkState.REFUSED -> REFUSED to ""
        LinkState.NOT_PAIRED -> "No alerts yet" to "Pair this phone first: scan the code on the computer."
        LinkState.LOCKED -> "Connecting to the computer…" to "Android's key store hasn't answered yet."
        LinkState.NO_NOTICES -> "Android doesn't let TST Desk show alerts" to ""
    }

    fun line(state: LinkState, vpn: Boolean): String {
        val (title, line) = of(state, vpn)
        return if (line.isEmpty()) title.trimEnd('.').let { if (it.endsWith('…')) it else "$it." } else "$title. $line"
    }

    /** For the switch, when the person has turned [off] some of the kinds in Android's settings. All of them: NO_NOTICES. */
    fun hidden(off: Set<NoticeKind>): String =
        if (off.isEmpty()) "" else " Android hides ${off.joinToString(" and ") { "\"${it.label}\"" }}."

    /** A press that never left the phone. */
    fun notSent(state: LinkState, vpn: Boolean): String = "Not sent. " + when (state) {
        LinkState.OLD_ENGINE, LinkState.OLD_APP, LinkState.NOT_PAIRED, LinkState.LOCKED -> of(state, vpn).second
        else -> if (vpn) SWITCH_TAILSCALE else IS_TAILSCALE_ON
    }

    /** The question ended another way than the person pressed here. */
    fun ended(how: String, words: String): String = words.ifBlank {
        when (how) {
            "approved" -> "It was approved already."
            "denied" -> "It was denied already."
            else -> OVER
        }
    }
}

// ── The computer ─────────────────────────────────────────────────────────

/** Where to call and as whom. */
data class AlertTarget(val host: String, val port: Int, val token: String, val deviceId: String) {
    /** This computer and this pairing. What was shown for another one is gone. Holds no key. */
    val who: String get() = hex(MessageDigest.getInstance("SHA-256").digest("$host $port $deviceId".toByteArray())).take(16)

    override fun toString() = "AlertTarget($who)"
}

/** What the phone has saved about its computer. */
sealed interface Saved {
    data class Computer(val target: AlertTarget) : Saved

    /** Never paired, forgotten, or attached the older way with the computer's own token. */
    data object None : Saved

    /** The computer refused the key and the app has dropped it. */
    data object Refused : Saved

    /** Android's key store doesn't answer right now. */
    data object Later : Saved

    companion object {
        /** From the record the page saves (`remote-connect.ts`, serializeAttach). */
        fun of(raw: String?): Saved {
            val json = jsonOrNull(raw) ?: return None
            val host = json.text("host").removeSurrounding("[", "]")
            val port = json.optInt("port")
            val token = json.text("token")
            if (!isPrivateHost(host) || port !in 1..65535) return None
            if (token.isEmpty()) return Refused
            val device = json.text("deviceId")
            // Only a paired phone has a line of its own; `wss` belongs to the older way, too.
            if (device.isEmpty() || json.text("scheme") == "wss") return None
            return Computer(AlertTarget(host, port, token, device))
        }
    }
}

private val NAME = Regex("(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+(?:ts\\.net|local|lan)")
private val NUMBERS = Regex("[0-9]{1,3}(?:\\.[0-9]{1,3}){3}|[0-9a-f:]*:[0-9a-f:.]*")

/** The page's own rule (`isRemoteShellHost`): the key goes to Tailscale or the home network, nowhere else. */
fun isPrivateHost(host: String): Boolean {
    val name = host.lowercase()
    if (name == "localhost" || NAME.matches(name)) return true
    if (!NUMBERS.matches(name) || (':' !in name && name.split('.').any { it.toInt() > 255 })) return false
    // An address in numbers is only read here, nobody is asked for it.
    val address = runCatching { InetAddress.getByName(name) }.getOrNull() ?: return false
    val bytes = address.address
    val first = bytes[0].toInt() and 0xff
    return if (bytes.size == 4) {
        address.isLoopbackAddress || address.isSiteLocalAddress || (first == 100 && (bytes[1].toInt() and 0xc0) == 64)
    } else {
        address.isLoopbackAddress || (first and 0xfe) == 0xfc
    }
}

// ── Back into the app ────────────────────────────────────────────────────

const val OPENS_SCHEME = "tstdesk-alert"
const val OPENS_CHAT = "open"
private val CHAT_ID = Regex("[A-Za-z0-9_.:-]{1,128}")

/** The chat a notice was tapped for, from `tstdesk-alert://open/<chat>/…`. The page opens it only if the computer has it. */
fun chatToOpen(address: String?): String? {
    val uri = runCatching { java.net.URI(address.orEmpty()) }.getOrNull() ?: return null
    if (uri.scheme != OPENS_SCHEME || uri.rawAuthority != OPENS_CHAT) return null
    val chat = uri.path.orEmpty().removePrefix("/").substringBefore('/')
    return chat.takeIf { CHAT_ID.matches(it) }
}
