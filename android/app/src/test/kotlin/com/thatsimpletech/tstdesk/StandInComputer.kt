package com.thatsimpletech.tstdesk

import org.json.JSONArray
import org.json.JSONObject
import java.io.DataInputStream
import java.io.IOException
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * Plays the computer's engine for the alerts' tests (TD-5599), with the
 * messages the engine half has: `hello_ack` with `alerts`, then the list of
 * what is open, then single ones and their ends.
 */
class StandInComputer(val alerts: Boolean = true, private val key: String = KEY) : AutoCloseable {
    /** One connection of the phone. */
    inner class Line(private val socket: Socket) {
        private val input = DataInputStream(socket.getInputStream())
        private val output: OutputStream = socket.getOutputStream()
        val texts = LinkedBlockingQueue<JSONObject>()
        val pings = CopyOnWriteArrayList<ByteArray>()

        /** This line stands and nothing comes back, as after Wi-Fi is gone. */
        @Volatile var dead = false
        private val silent get() = dead || deaf

        /** How the phone let go: "closed" or the error it left. */
        val ended = LinkedBlockingQueue<String>()

        fun heard(type: String, withinMs: Long = 3_000): JSONObject {
            val until = System.nanoTime() + withinMs * 1_000_000
            while (true) {
                val left = (until - System.nanoTime()) / 1_000_000
                val text = texts.poll(left.coerceAtLeast(1), TimeUnit.MILLISECONDS)
                    ?: throw AssertionError("the phone sent no $type")
                if (text.optString("type") == type) return text
            }
        }

        fun frame(op: Int, body: ByteArray, last: Boolean = true) = synchronized(output) {
            val head = ArrayList<Byte>()
            head += ((if (last) 0x80 else 0) or op).toByte()
            when {
                body.size < 126 -> head += body.size.toByte()
                body.size < 65536 -> head += listOf(126, body.size shr 8, body.size).map(Int::toByte)
                else -> head += listOf(127, 0, 0, 0, 0, body.size shr 24, body.size shr 16, body.size shr 8, body.size).map(Int::toByte)
            }
            output.write(head.toByteArray() + body)
            output.flush()
        }

        fun say(json: JSONObject) = frame(1, json.toString().toByteArray())

        fun close() = socket.close()

        fun serve() {
            try {
                shakeHands()
                while (true) {
                    val op = input.readUnsignedByte() and 0x0f
                    val second = input.readUnsignedByte()
                    if (second and 0x80 == 0) throw IOException("the phone must mask")
                    val size = when (val short = second and 0x7f) {
                        126 -> input.readUnsignedShort()
                        127 -> input.readLong().toInt()
                        else -> short
                    }
                    val mask = ByteArray(4).also(input::readFully)
                    val body = ByteArray(size).also(input::readFully)
                    for (i in body.indices) body[i] = (body[i].toInt() xor mask[i % 4].toInt()).toByte()
                    when (op) {
                        9 -> {
                            pings += body
                            if (!silent) frame(10, body)
                        }
                        1 -> take(JSONObject(String(body)))
                        10 -> texts += JSONObject().put("type", "pong").put("body", String(body))
                    }
                }
            } catch (e: IOException) {
                ended += e.message ?: "closed"
            }
        }

        private fun shakeHands() {
            var key = ""
            while (true) {
                val header = StringBuilder()
                while (true) {
                    val c = input.readUnsignedByte().toChar()
                    if (c == '\n') break
                    header.append(c)
                }
                val text = header.trim().toString()
                if (text.isEmpty()) break
                if (text.startsWith("Sec-WebSocket-Key:")) key = text.substringAfter(':').trim()
            }
            val sha = MessageDigest.getInstance("SHA-1").digest((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").toByteArray())
            val accept = answersWith ?: Base64.getEncoder().encodeToString(sha)
            output.write(
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: $accept\r\n\r\n"
                    .toByteArray(),
            )
        }

        private fun take(text: JSONObject) {
            // The phone's words lie somewhere on the way.
            if (silent) return
            texts += text
            if (text.optString("type") != "hello") return
            if (text.optString("token") != this@StandInComputer.key) {
                say(JSONObject().put("type", "error").put("code", refusesWith))
                socket.close()
                return
            }
            // Nothing of a test comes between the two.
            synchronized(output) {
                say(JSONObject().put("type", "hello_ack").also { if (alerts) it.put("alerts", true) })
                missed.forEach(::say)
                val list = open
                if (alerts && list != null) say(listed(list))
            }
        }
    }

    private val server = ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"))
    val port: Int = server.localPort
    val lines = LinkedBlockingQueue<Line>()
    private val all = CopyOnWriteArrayList<Line>()

    /** What is still open, for `alerts`. Null: that list hasn't come yet. */
    @Volatile var open: List<Alert>? = emptyList()

    /** The ends that are told again before `alerts`. */
    @Volatile var missed: List<JSONObject> = emptyList()

    /** Every line is dead, new ones too. */
    @Volatile var deaf = false
    @Volatile var refusesWith = "auth_failed"
    @Volatile var answersWith: String? = null

    private val accepts = Thread {
        while (true) {
            val socket = try {
                server.accept()
            } catch (_: IOException) {
                break
            }
            val line = Line(socket)
            all += line
            lines += line
            Thread(line::serve).apply { isDaemon = true }.start()
        }
    }.apply { isDaemon = true }

    init {
        accepts.start()
    }

    fun next(withinMs: Long = 3_000): Line = lines.poll(withinMs, TimeUnit.MILLISECONDS) ?: throw AssertionError("the phone didn't call")

    /** The address stays, nobody listens. */
    fun leave() {
        server.close()
        // Until this thread has left its call, the port still takes one more line.
        accepts.join()
        all.forEach { runCatching { it.close() } }
    }

    override fun close() = leave()

    companion object {
        const val KEY = "test-key"

        fun over(id: String, how: String, text: String = ""): JSONObject =
            JSONObject().put("type", "alert_over").put("id", id).put("how", how).put("text", text)

        /** What the engine says to an answer that nobody waits for: in fields, whatever its sentence is. */
        fun tooLate(alert: Alert, code: String = "no_pending_approval"): JSONObject = JSONObject()
            .put("type", "error").put("code", code).put("message", "Nobody waits for this.")
            .put("session_id", alert.chat).put("tool_call_id", alert.call)

        /** The same from an engine before these fields. */
        fun tooLateInWords(alert: Alert, code: String = "no_pending_approval"): JSONObject = JSONObject().put("type", "error").put("code", code).put(
            "message",
            if (code == "no_pending_approval") "No pending approval '${alert.call}' in session '${alert.chat}'" else "Session '${alert.chat}' not found",
        )

        fun question(id: String = "a1", text: String = "npm publish", approve: Boolean = true, deny: Boolean = true) =
            Alert(id, "needs_you", "Approve?", text, "chat-1", "call-$id", approve, deny)

        fun ending(id: String = "e1", kind: String = "ended") =
            Alert(id, kind, "Finished", "The tests pass.", "chat-1", "", canApprove = false, canDeny = false)

        fun one(alert: Alert): JSONObject = JSONObject(alert.toJson()).put("type", "alert")

        /** What is open now. */
        fun listed(alerts: List<Alert>): JSONObject =
            JSONObject().put("type", "alerts").put("alerts", JSONArray(alerts.map { JSONObject(it.toJson()) }))
    }
}
