package com.thatsimpletech.tstdesk

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.TimeUnit

/** TD-5599: the phone's own WebSocket, against a computer played by [StandInComputer]. */
class AlertSocketTest {
    private val computer = StandInComputer()
    private val socket = AlertSocket("127.0.0.1", computer.port)

    @After
    fun done() {
        socket.drop()
        computer.close()
    }

    private fun opened(): StandInComputer.Line {
        socket.open(3_000)
        return computer.next()
    }

    @Test
    fun textsOfEveryLengthArriveWhole() {
        val line = opened()
        for (size in listOf(0, 1, 125, 126, 127, 65535, 65536, 200_000)) {
            val text = "é".repeat(size / 2) + "x".repeat(size % 2)
            line.frame(1, text.toByteArray())
            assertEquals(text, socket.next())
        }
        for (size in listOf(1, 126, 65535, 70_000)) {
            socket.send("""{"type":"t","x":"${"y".repeat(size)}"}""")
            assertEquals(size, line.heard("t").getString("x").length)
        }
    }

    @Test
    fun aTextInPiecesIsPutTogetherAndPingsInBetweenAreAnswered() {
        val line = opened()
        line.frame(1, "one ".toByteArray(), last = false)
        line.frame(9, "still there?".toByteArray())
        line.frame(0, "two".toByteArray())
        assertEquals("one two", socket.next())
        assertEquals("still there?", line.heard("pong").getString("body"))
    }

    @Test
    fun theComputerClosing() {
        val line = opened()
        line.frame(8, byteArrayOf(3, -16))
        assertNull(socket.next())
        line.close()
        assertNull(socket.next())
    }

    @Test
    fun onlyAnAnsweredPingSaysThatTheLineLives() {
        opened()
        socket.stay()
        Thread { runCatching { while (socket.next() != null) Unit } }.apply { isDaemon = true }.start()
        assertTrue(socket.answers(2_000))
        computer.deaf = true
        assertFalse(socket.answers(200))
        computer.deaf = false
        assertTrue(socket.answers(2_000))
    }

    @Test
    fun aDroppedLineLeavesNothingBehind() {
        val line = opened()
        socket.drop()
        // Closed the ordinary way, what was sent into the line would still arrive.
        assertEquals("Connection reset", line.ended.poll(3, TimeUnit.SECONDS))
        assertThrows(IOException::class.java) { socket.send("{}") }
    }

    @Test
    fun whoeverAnswersMustSpeakWebSocket() {
        computer.answersWith = "something else"
        assertThrows(IOException::class.java) { socket.open(3_000) }
    }

    @Test
    fun aComputerThatSaysNothingIsGivenUp() {
        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { silent ->
            val since = System.nanoTime()
            assertThrows(IOException::class.java) { AlertSocket("127.0.0.1", silent.localPort).open(300) }
            assertTrue((System.nanoTime() - since) / 1_000_000 in 250..2_500)
        }
    }

    @Test
    fun aNameNobodyKnows() {
        assertThrows(IOException::class.java) { AlertSocket("nobody.invalid", 1).open(2_000) }
    }
}
