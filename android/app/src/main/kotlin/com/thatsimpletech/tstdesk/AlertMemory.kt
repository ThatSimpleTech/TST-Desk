package com.thatsimpletech.tstdesk

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.util.UUID

/*
 * What the alerts keep between starts (TD-5599). They run in a process of
 * their own, so nothing here is held in memory for the other one: each file
 * has one writer, is replaced whole, and is read anew.
 */

/** A small JSON file. Unreadable or missing is empty. */
class SmallFile(private val file: File) {
    fun read(): JSONObject = try {
        JSONObject(file.readText())
    } catch (_: IOException) {
        JSONObject()
    } catch (_: JSONException) {
        JSONObject()
    }

    fun write(json: JSONObject): Boolean = try {
        file.parentFile?.mkdirs()
        val fresh = File(file.path + ".new")
        fresh.writeText(json.toString())
        Files.move(fresh.toPath(), file.toPath(), REPLACE_EXISTING, ATOMIC_MOVE)
        true
    } catch (_: IOException) {
        false
    }
}

/**
 * What the app has decided: the switch in Settings, and the saved computer,
 * sealed as it is in [AttachVault]. Android's own preferences can't be read by
 * another process with certainty. The app's process writes it.
 */
class AlertWish(folder: File) {
    private val file = SmallFile(File(folder, "wish.json"))

    val on: Boolean get() = file.read().optBoolean("on")

    /** Which switching-on this is. Off and on again is another one. */
    val round: String get() = file.read().optString("round")

    /** For the alerts' process, which only reads. */
    val computer: BlobStore = object : BlobStore {
        override fun read(): String? = file.read().optString("computer").ifEmpty { null }
        override fun write(value: String) = error("the app writes this")
        override fun remove() = error("the app writes this")
    }

    fun write(on: Boolean, sealed: String?): Boolean {
        val round = if (!on) "" else if (this.on) round else UUID.randomUUID().toString()
        return file.write(JSONObject().put("on", on).put("computer", if (on) sealed.orEmpty() else "").put("round", round))
    }
}

/** How the connection stands, for the switch. The alerts' process writes it. */
class AlertStanding(folder: File) {
    private val file = SmallFile(File(folder, "standing.json"))

    fun read(): LinkState = LinkState.entries.find { it.name == file.read().optString("state") } ?: LinkState.CONNECTING

    fun write(state: LinkState) = file.write(JSONObject().put("state", state.name))
}

/** Which alerts have rung, and for which computer. The alerts' process writes it. */
class AlertMemory(folder: File) {
    private val file = SmallFile(File(folder, "rang.json"))
    private val ids = LinkedHashSet<String>()

    /** Those of [ids] whose notice the person has wiped away. */
    private val wiped = HashSet<String>()

    /** [AlertTarget.who]. Another computer begins with nothing. */
    var who: String = ""
        private set

    /** "This computer no longer knows this phone" is said once. */
    var toldRefused = false
        set(value) {
            if (field == value) return
            field = value
            keep()
        }

    /** [AlertWish.round] of the last switching-on in which the computer was heard. */
    var round = ""
        set(value) {
            if (field == value) return
            field = value
            keep()
        }

    init {
        val json = file.read()
        val list = json.optJSONArray("ids") ?: JSONArray()
        for (i in 0 until list.length()) ids += list.optString(i)
        val gone = json.optJSONArray("wiped") ?: JSONArray()
        for (i in 0 until gone.length()) wiped += gone.optString(i)
        who = json.optString("who")
        toldRefused = json.optBoolean("told_refused")
        round = json.optString("round")
    }

    @Synchronized
    fun begin(computer: String) {
        who = computer
        ids.clear()
        wiped.clear()
        toldRefused = false
        keep()
    }

    /** The phone has started anew and every notice is gone: what is still open rings again. */
    @Synchronized
    fun forget() {
        ids.clear()
        wiped.clear()
        keep()
    }

    /**
     * Whether [alert] needn't be shown any more. What is still open comes again
     * when its notice is not [up] and it wasn't the person who took it away: the
     * switch was off, or Android's own switch for this app's notices.
     */
    @Synchronized
    fun shown(alert: Alert, up: Boolean): Boolean = alert.id in ids && (up || !alert.open || alert.id in wiped)

    /** Its notice is up. */
    @Synchronized
    fun ring(id: String) {
        val again = wiped.remove(id)
        if (!ids.add(id) && !again) return
        while (ids.size > KEPT) ids.first().let { oldest ->
            ids.remove(oldest)
            wiped.remove(oldest)
        }
        keep()
    }

    @Synchronized
    fun wipe(id: String) {
        if (id in ids && wiped.add(id)) keep()
    }

    @Synchronized
    private fun keep() {
        file.write(
            JSONObject().put("who", who).put("told_refused", toldRefused).put("round", round)
                .put("ids", JSONArray(ids)).put("wiped", JSONArray(wiped)),
        )
    }

    private companion object {
        /** The computer sends only what is open or unconfirmed, so older ones don't come back. */
        const val KEPT = 500
    }
}
