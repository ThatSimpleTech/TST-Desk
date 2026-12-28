package com.thatsimpletech.tstdesk

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * TD-5567: the phone's bars follow the look. The page answers with its own
 * colours, Classic with "plain", and the last answer is there at the next
 * start. How it looks on a phone these tests cannot say.
 */
class PhoneBarsTest {
    private class Memory(var kept: BarColors? = null) : BarsMemory {
        var writes = 0

        override fun recall() = kept

        override fun remember(colors: BarColors?) {
            kept = colors
            writes++
        }
    }

    private fun rgb(value: Int) = value or (0xFF shl 24)

    private val ink = rgb(0x1F1F1C).let { BarColors(it, it, it) }
    private val navy = BarColors(top = rgb(0x1F3F6E), foot = rgb(0xD4D0C7), page = rgb(0xFFFFFF))
    private val navyAnswer = """{"top":"#1f3f6e","foot":"#d4d0c7","page":"#ffffff"}"""

    @Test
    fun thePageIsAskedOnlyForItsColours() {
        assertEquals("__tstDeskBars", BARS_FUNCTION)
        val script = pageBarsScript()
        assertTrue(script.contains("window.__tstDeskBars;"))
        assertTrue("no answer yet", script.contains("if(typeof f!=='function')return null;"))
        assertTrue("a page that throws has no answer", script.endsWith("return null;}})()"))
    }

    @Test
    fun threeOpaqueColoursAreRead() {
        assertEquals(BarsAnswer.Colors(navy), barsAnswer(navyAnswer))
        assertEquals(BarsAnswer.Colors(navy), barsAnswer(navyAnswer.uppercase().replace("TOP", "top").replace("FOOT", "foot").replace("PAGE", "page")))
    }

    @Test
    fun classicIsPlainAndAnythingElseIsNoAnswer() {
        assertEquals(BarsAnswer.Plain, barsAnswer("\"plain\""))
        for (junk in listOf(
            null, "", "null", "undefined", "plain", "true", "\"classic\"", "[]", "{", "{}",
            """{"top":"#1f3f6e","foot":"#d4d0c7"}""",
            """{"top":"#1f3f6e","foot":"#d4d0c7","page":"white"}""",
            """{"top":"#1f3f6e","foot":"#d4d0c7","page":"#ffffff80"}""",
            """{"top":"#1f3f6e","foot":"#d4d0c7","page":"#fff"}""",
            """{"top":2047854,"foot":"#d4d0c7","page":"#ffffff"}""",
            """{"top":null,"foot":"#d4d0c7","page":"#ffffff"}""",
        )) {
            assertEquals("$junk", BarsAnswer.None, barsAnswer(junk))
        }
    }

    /** The grounds the looks have above and below, and Classic's ink. */
    @Test
    fun theSignsAreDarkOnLightGroundAndLightOnDark() {
        for (light in listOf(0xFFFFFF, 0xEFEFEF, 0xD4D0C7, 0xCF8F35, 0xF8F6F1)) {
            assertTrue(Integer.toHexString(light), needsDarkSigns(rgb(light)))
        }
        for (dark in listOf(0x000000, 0x111111, 0x1F3F6E, 0x0F0B05, 0x1F1F1C)) {
            assertFalse(Integer.toHexString(dark), needsDarkSigns(rgb(dark)))
        }
    }

    /** Black and white read alike on a grey of 117.6: white 4.6:1 below it, black above. */
    @Test
    fun theSignsChangeOverWhereBothReadAlike() {
        val firstDark = (0..255).first { needsDarkSigns(rgb(it * 0x010101)) }
        assertEquals(0x76, firstDark)
        assertTrue((firstDark..255).all { needsDarkSigns(rgb(it * 0x010101)) })
    }

    @Test
    fun aFirstStartIsInkAndStaysSoUntilThePageAnswers() {
        val memory = Memory()
        val state = BarsState(memory, ink)
        assertEquals(ink, state.colors)
        assertFalse(state.take(BarsAnswer.None))
        assertEquals(ink, state.colors)
        assertTrue(state.take(barsAnswer(navyAnswer)))
        assertEquals(navy, state.colors)
        assertEquals(navy, memory.kept)
    }

    @Test
    fun theNextStartHasTheLastColoursFromTheBeginning() {
        val memory = Memory()
        BarsState(memory, ink).take(barsAnswer(navyAnswer))
        val next = BarsState(memory, ink)
        assertEquals(navy, next.colors)
        assertFalse("the page says the same: nothing to paint", next.take(barsAnswer(navyAnswer)))
        assertEquals("nor to write", 1, memory.writes)
    }

    @Test
    fun classicBringsTheInkBackAndForgetsTheColours() {
        val memory = Memory(navy)
        val state = BarsState(memory, ink)
        assertTrue(state.take(BarsAnswer.Plain))
        assertEquals(ink, state.colors)
        assertNull(memory.kept)
        assertEquals(ink, BarsState(memory, ink).colors)
        assertFalse(state.take(BarsAnswer.Plain))
        assertEquals("written once", 1, memory.writes)
    }

    @Test
    fun aPageWithoutAnAnswerChangesNothing() {
        val memory = Memory(navy)
        val state = BarsState(memory, ink)
        assertFalse(state.take(BarsAnswer.None))
        assertEquals(navy, state.colors)
        assertEquals(0, memory.writes)
    }

    @Test
    fun theOlderFlagsChangeOnlyTheSigns() {
        val other = 0x00000100
        val above = 0x00002000
        val below = 0x00000010
        assertEquals(other or above or below, signFlags(other, darkAbove = true, darkBelow = true))
        assertEquals(other or below, signFlags(other or above, darkAbove = false, darkBelow = true))
        assertEquals(other or above, signFlags(other or below, darkAbove = true, darkBelow = false))
        assertEquals(other, signFlags(other or above or below, darkAbove = false, darkBelow = false))
    }

    /** The page's "System" colours are those the web view gives it, and that goes by the app's theme (TD-5575). */
    @Test
    fun theThemeIsLightByDayAndDarkByNight() {
        fun base(folder: String) = Regex("name=\"Theme.TstDeskBase\" parent=\"([^\"]+)\"")
            .find(File("src/main/res/$folder/themes.xml").readText())?.groupValues?.get(1)
        assertEquals("android:Theme.Material.Light.NoActionBar", base("values"))
        assertEquals("android:Theme.Material.NoActionBar", base("values-night"))
    }

    @Test
    fun theBridgeTakesNothingAndOnlyAsks() {
        var asked = 0
        BarsBridge { asked++ }.changed()
        assertEquals(1, asked)
        val callable = BarsBridge::class.java.declaredMethods.filter { method ->
            method.annotations.any { it.annotationClass.simpleName == "JavascriptInterface" }
        }
        assertEquals(listOf("changed"), callable.map { it.name })
        assertEquals("nothing comes in with the call", 0, callable.single().parameterCount)
    }
}
