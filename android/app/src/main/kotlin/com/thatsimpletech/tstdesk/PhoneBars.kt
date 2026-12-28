package com.thatsimpletech.tstdesk

import android.app.Activity
import android.content.Context
import android.content.res.Resources
import android.graphics.Canvas
import android.graphics.Paint
import android.os.Build
import android.view.View
import android.view.WindowInsetsController
import android.webkit.JavascriptInterface
import android.widget.FrameLayout
import org.json.JSONException
import org.json.JSONObject

/**
 * What the strips above and below the page wear (TD-5567), as opaque ARGB:
 * the page header's colour, the colour of its lowest line, and the page's own
 * ground for the screen before it has drawn.
 */
data class BarColors(val top: Int, val foot: Int, val page: Int)

/** What the page says when it is asked. */
sealed interface BarsAnswer {
    /** The page wants the bars in these colours. */
    data class Colors(val colors: BarColors) : BarsAnswer

    /** Classic: the dark bars this app has always had. */
    data object Plain : BarsAnswer

    /** No page yet, or nothing usable. The bars stay as they are. */
    data object None : BarsAnswer
}

const val BARS_FUNCTION = "__tstDeskBars"

/** Script that asks the page for its colours. `null` when it has no answer yet. */
fun pageBarsScript(): String =
    "(function(){var f=window.$BARS_FUNCTION;if(typeof f!=='function')return null;" +
        "try{return f();}catch(e){setTimeout(function(){throw e;},0);return null;}})()"

/** Reads what evaluateJavascript hands back for [pageBarsScript], which is JSON. */
fun barsAnswer(result: String?): BarsAnswer {
    if (result == "\"plain\"") return BarsAnswer.Plain
    if (result == null || !result.startsWith("{")) return BarsAnswer.None
    return try {
        val json = JSONObject(result)
        val top = opaqueColor(json.optString("top"))
        val foot = opaqueColor(json.optString("foot"))
        val page = opaqueColor(json.optString("page"))
        if (top == null || foot == null || page == null) BarsAnswer.None
        else BarsAnswer.Colors(BarColors(top, foot, page))
    } catch (_: JSONException) {
        BarsAnswer.None
    }
}

private val HEX_COLOR = Regex("#[0-9a-fA-F]{6}")

private fun opaqueColor(text: String): Int? =
    if (HEX_COLOR.matches(text)) text.substring(1).toInt(16) or OPAQUE else null

private const val OPAQUE = 0xFF shl 24

/**
 * Whether the clock and the other signs have to be dark to be read on
 * [color]: true where black stands out more than white (WCAG contrast).
 */
fun needsDarkSigns(color: Int): Boolean {
    fun light(shift: Int): Double {
        val part = ((color shr shift) and 0xFF) / 255.0
        return if (part <= 0.04045) part / 12.92 else Math.pow((part + 0.055) / 1.055, 2.4)
    }
    val luminance = 0.2126 * light(16) + 0.7152 * light(8) + 0.0722 * light(0)
    return (luminance + 0.05) / 0.05 > 1.05 / (luminance + 0.05)
}

/** The last colours the page gave, so the next start has them from its first frame. */
interface BarsMemory {
    /** Null after Classic, and before a page has ever answered. */
    fun recall(): BarColors?
    fun remember(colors: BarColors?)
}

/** Private app storage, next to the loopback port. */
class PrefsBarsMemory(context: Context) : BarsMemory {
    private val prefs = context.getSharedPreferences("shell", Context.MODE_PRIVATE)

    override fun recall(): BarColors? = try {
        if (KEYS.all(prefs::contains)) {
            val (top, foot, page) = KEYS.map { prefs.getInt(it, 0) or OPAQUE }
            BarColors(top, foot, page)
        } else {
            null
        }
    } catch (_: ClassCastException) {
        null
    }

    override fun remember(colors: BarColors?) {
        val edit = prefs.edit()
        if (colors == null) {
            KEYS.forEach(edit::remove)
        } else {
            KEYS.zip(listOf(colors.top, colors.foot, colors.page)).forEach { (key, value) -> edit.putInt(key, value) }
        }
        edit.apply()
    }

    private companion object {
        val KEYS = listOf("bar_top", "bar_foot", "bar_page")
    }
}

/**
 * What the app wears now. [plain] is Classic's: one dark ink everywhere, also
 * for a first start, when no page has said anything yet.
 */
class BarsState(private val memory: BarsMemory, private val plain: BarColors) {
    var colors: BarColors = memory.recall() ?: plain
        private set

    /** Takes the page's answer and keeps it for the next start. False when nothing changes. */
    fun take(answer: BarsAnswer): Boolean {
        val next = when (answer) {
            is BarsAnswer.Colors -> answer.colors
            BarsAnswer.Plain -> null
            BarsAnswer.None -> return false
        }
        if (next != memory.recall()) memory.remember(next)
        val shown = next ?: plain
        if (shown == colors) return false
        colors = shown
        return true
    }
}

/**
 * The `TstDeskBars` object. WebView injects it into iframes too, so it takes
 * nothing: a call only makes the app ask the main frame. Calls arrive on
 * WebView's bridge thread.
 */
class BarsBridge(private val onChanged: () -> Unit) {
    @JavascriptInterface
    fun changed() = onChanged()
}

/**
 * The frame around the WebView. From Android 15 on the window lies under the
 * phone's bars, which are then see-through: what shows behind them is this
 * frame's padding (see [applySystemBarInsets]).
 */
class BarsFrame(context: Context) : FrameLayout(context) {
    private val above = Paint()
    private var below = 0

    init {
        setWillNotDraw(false)
    }

    fun paint(colors: BarColors) {
        above.color = colors.top
        below = colors.foot
        invalidate()
    }

    override fun setPadding(left: Int, top: Int, right: Int, bottom: Int) {
        super.setPadding(left, top, right, bottom)
        invalidate()
    }

    /** The WebView covers all but the padding, which beside the page wears the foot's colour. */
    override fun onDraw(canvas: Canvas) {
        canvas.drawColor(below)
        canvas.drawRect(0f, 0f, width.toFloat(), paddingTop.toFloat(), above)
    }
}

/**
 * Colours the phone's own bars and picks light or dark signs for each. Up to
 * Android 14 the bars have a colour of their own; later the two setters do
 * nothing and [BarsFrame] shows through instead.
 */
internal fun colorSystemBars(activity: Activity, colors: BarColors) {
    val window = activity.window
    @Suppress("DEPRECATION")
    window.statusBarColor = colors.top
    @Suppress("DEPRECATION")
    window.navigationBarColor = colors.foot
    val darkAbove = needsDarkSigns(colors.top)
    val darkBelow = needsDarkSigns(colors.foot)
    // Android 11 gets both, as AndroidX does it there.
    if (Build.VERSION.SDK_INT <= Build.VERSION_CODES.R) {
        @Suppress("DEPRECATION")
        window.decorView.systemUiVisibility = signFlags(window.decorView.systemUiVisibility, darkAbove, darkBelow)
    }
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
        val above = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
        val below = WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
        window.insetsController?.setSystemBarsAppearance(
            (if (darkAbove) above else 0) or (if (darkBelow) below else 0),
            above or below,
        )
    }
}

/** The older flags for dark signs, with everything else in [flags] left alone. */
@Suppress("DEPRECATION")
internal fun signFlags(flags: Int, darkAbove: Boolean, darkBelow: Boolean): Int {
    val above = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
    val below = View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
    return (flags and (above or below).inv()) or
        (if (darkAbove) above else 0) or
        (if (darkBelow) below else 0)
}

/**
 * The screen Android shows while the app starts, before any of its code runs,
 * comes from a theme. From Android 12 on the app can name the one for its next
 * start: the light one when the page is light, else the manifest's dark one.
 */
internal fun chooseStartScreen(activity: Activity, colors: BarColors) {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return
    activity.splashScreen.setSplashScreenTheme(
        if (needsDarkSigns(colors.page)) R.style.Theme_TstDesk_LightStart else Resources.ID_NULL,
    )
}
