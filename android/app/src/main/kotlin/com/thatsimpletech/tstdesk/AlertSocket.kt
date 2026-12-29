package com.thatsimpletech.tstdesk

import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.io.IOException
import java.io.OutputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException

/**
 * One WebSocket (RFC 6455) to the computer's engine, with nothing but what
 * Java brings (TD-5599): no library, and nobody in between.
 *
 * Two things it does that an ordinary client doesn't need. [answers] says
 * whether the line is alive, so that a press goes out only on one that has
 * just answered. [drop] throws a dead line away with all that still waits in
 * it: closed the ordinary way, a press arrived 43 seconds after the phone had
 * given it up.
 */
class AlertSocket(private val host: String, private val port: Int, private val path: String = "/") {
    private val socket = Socket()
    private lateinit var input: DataInputStream
    private lateinit var output: OutputStream
    private val random = SecureRandom()
    private val address = CompletableFuture<InetAddress>()

    private class Ping(val body: ByteArray, val answered: CompletableFuture<Boolean>)

    @Volatile private var ping: Ping? = null

    /** Connects and shakes hands. Until [stay], each wait for the other end lasts at most what is left of [withinMs]. */
    fun open(withinMs: Long) {
        val until = System.nanoTime() + withinMs * NANOS
        socket.connect(InetSocketAddress(lookUp(withinMs), port), left(until))
        socket.tcpNoDelay = true
        socket.soTimeout = left(until)
        input = DataInputStream(BufferedInputStream(socket.getInputStream()))
        output = socket.getOutputStream()
        val key = Base64.getEncoder().encodeToString(ByteArray(16).also(random::nextBytes))
        val name = if (':' in host) "[$host]" else host
        output.write(
            (
                "GET $path HTTP/1.1\r\nHost: $name:$port\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
                    "Sec-WebSocket-Key: $key\r\nSec-WebSocket-Version: 13\r\n\r\n"
                ).toByteArray(),
        )
        val status = line()
        if (!status.startsWith("HTTP/1.1 101")) throw IOException("no WebSocket there")
        var accepted = ""
        while (true) {
            val header = line()
            if (header.isEmpty()) break
            if (header.startsWith(ACCEPT, ignoreCase = true)) accepted = header.substring(ACCEPT.length).trim()
        }
        val sha = MessageDigest.getInstance("SHA-1").digest((key + MAGIC).toByteArray())
        if (accepted != Base64.getEncoder().encodeToString(sha)) throw IOException("not a WebSocket")
        socket.soTimeout = left(until)
    }

    /** From here on [next] waits as long as it takes. */
    fun stay() {
        socket.soTimeout = 0
    }

    fun send(text: String) = frame(OP_TEXT, text.toByteArray())

    /**
     * Whether the other end answers a ping within [withinMs]. Another thread has
     * to be in [next]. Whoever completes [answered] with false ends the wait.
     */
    fun answers(withinMs: Long, answered: CompletableFuture<Boolean> = CompletableFuture()): Boolean {
        val asked = Ping(ByteArray(8).also(random::nextBytes), answered)
        ping = asked
        frame(OP_PING, asked.body)
        return try {
            answered.get(withinMs, TimeUnit.MILLISECONDS)
        } catch (_: TimeoutException) {
            false
        }
    }

    /** The next text, answering pings on the way. Null once the other end has closed. */
    fun next(): String? {
        val message = ByteArrayOutputStream()
        while (true) {
            val first = input.read()
            if (first < 0) return null
            val second = input.readUnsignedByte()
            val size = when (val short = second and 0x7f) {
                126 -> input.readUnsignedShort()
                127 -> input.readLong().also { if (it !in 0..Int.MAX_VALUE) throw IOException("too long") }.toInt()
                else -> short
            }
            val body = ByteArray(size).also(input::readFully)
            when (first and 0x0f) {
                OP_PING -> frame(OP_PONG, body)
                OP_PONG -> ping?.takeIf { it.body.contentEquals(body) }?.answered?.complete(true)
                OP_CLOSE -> return null
                OP_TEXT, OP_MORE -> {
                    message.write(body)
                    if (first and 0x80 != 0) return message.toString("UTF-8")
                }
            }
        }
    }

    /**
     * Gives the line up at once, from any thread: a wait in [open] or [next] ends with an error.
     * Without the zero, what was sent into a dead line still arrives when it is back.
     */
    fun drop() {
        address.completeExceptionally(IOException("given up"))
        runCatching { socket.setSoLinger(true, 0) }
        runCatching { socket.close() }
    }

    /** A name is asked for beside this thread: Java itself waits for it as long as the network likes. */
    private fun lookUp(withinMs: Long): InetAddress = try {
        CompletableFuture.supplyAsync { InetAddress.getByName(host) }
            .whenComplete { found, fault -> if (fault == null) address.complete(found) else address.completeExceptionally(fault) }
        address.get(withinMs, TimeUnit.MILLISECONDS)
    } catch (e: Exception) {
        throw IOException("no address for the computer", e)
    }

    @Synchronized
    private fun frame(op: Int, body: ByteArray) {
        val mask = ByteArray(4).also(random::nextBytes)
        val head = ByteBuffer.allocate(10).put((0x80 or op).toByte())
        when {
            body.size < 126 -> head.put((0x80 or body.size).toByte())
            body.size < 65536 -> head.put(0xfe.toByte()).putShort(body.size.toShort())
            else -> head.put(0xff.toByte()).putLong(body.size.toLong())
        }
        val masked = ByteArray(body.size) { (body[it].toInt() xor mask[it % 4].toInt()).toByte() }
        output.write(head.array().copyOf(head.position()) + mask + masked)
        output.flush()
    }

    private fun line(): String {
        val text = StringBuilder()
        while (true) {
            val byte = input.readUnsignedByte()
            if (byte == '\n'.code) return text.toString().trimEnd('\r')
            text.append(byte.toChar())
        }
    }

    private companion object {
        const val OP_MORE = 0
        const val OP_TEXT = 1
        const val OP_CLOSE = 8
        const val OP_PING = 9
        const val OP_PONG = 10
        const val NANOS = 1_000_000L
        const val ACCEPT = "Sec-WebSocket-Accept:"
        const val MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

        /** What is left until then, for calls to which 0 means "for ever". */
        fun left(until: Long): Int = ((until - System.nanoTime()) / NANOS).coerceIn(1, Int.MAX_VALUE.toLong()).toInt()
    }
}
