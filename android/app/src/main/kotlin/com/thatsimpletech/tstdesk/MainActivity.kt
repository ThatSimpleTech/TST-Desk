package com.thatsimpletech.tstdesk

import android.annotation.SuppressLint
import android.Manifest
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.view.WindowInsets
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/** Viewer for one TST Desk daemon. The page is the bundled UI. The socket is not. */
class MainActivity : Activity(), PairingHost {
    private var server: AssetServer? = null
    private var webView: WebView? = null
    private var shellPort = -1
    private val pendingLink = PendingPairLink()
    private val scanning = AtomicBoolean(false)
    /** The switch "Alerts from this computer", and the chat a notice was tapped for until the page has it (TD-5599). */
    private val alerts = AlertSwitch(this) { json -> callPage(ALERTS_CALLBACK, json) {} }
    private var chatToShow: String? = null
    private val filesKey = FilesKey()
    private var fileWork: ExecutorService? = null
    /** The colours of the phone's bars, and the frame that shows them (TD-5567). */
    private var bars: BarsState? = null
    private var frame: BarsFrame? = null
    /** The page's file input waiting for a picker result (TD-5026). One at a time. */
    private var pendingChooser: ValueCallback<Array<Uri>>? = null
    /** The getUserMedia request waiting on an OS runtime-permission answer. One at a time. */
    private var pendingWebPermission: PermissionRequest? = null

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // TD-5014: a link the page had not taken yet when a configuration
        // change recreated the activity. Held in memory only, so a Recents
        // launch after the process died never brings one back.
        (lastNonConfigurationInstance as? Kept)?.let { kept ->
            pendingLink.offer(kept.pairLink)
            chatToShow = kept.chat
        }
        // A fresh launch from a tstdesk://pair link. A restored or Recents
        // launch re-delivers the old intent, whose code is spent.
        if (savedInstanceState == null) {
            acceptPairIntent(intent)
            acceptChatIntent(intent)
        }
        val started = AssetServer(ports = PrefsPortMemory(this)) { path -> readAsset(path) }
        started.start()
        server = started
        val view = WebView(this)
        webView = view
        val settings = view.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.allowFileAccess = false
        settings.allowContentAccess = false
        settings.javaScriptCanOpenWindowsAutomatically = false
        settings.setSupportMultipleWindows(false)
        // 127.0.0.1 is a secure context. The daemon is cleartext ws:// on a
        // Tailscale address, which a secure page otherwise refuses. CSP, not
        // this switch, limits scripts and hosts. The attach parser limits
        // the socket to Tailscale.
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
        settings.mediaPlaybackRequiresUserGesture = true
        // TD-5005: the saved daemon address and token, sealed with a Keystore
        // key. Only the bundled shell page loads here, so only it can call this.
        view.addJavascriptInterface(
            AttachBridge(AttachVault(KeystoreSealer(), PrefsBlobStore(this), ::computerChanged), this),
            "TstDeskNative",
        )
        view.addJavascriptInterface(AlertsBridge { runOnUiThread { askForAlerts() } }, "TstDeskAlerts")
        // TD-5145: files the agent sent. Hashing and copying share one worker,
        // which first clears out stale downloads.
        val files = receivedFilesFor(this)
        val work = Executors.newSingleThreadExecutor()
        fileWork = work
        work.execute { files.sweep(System.currentTimeMillis()) }
        val actions = FileActions(this, files, work) { json -> callPage(FILE_CALLBACK, json) {} }
        view.addJavascriptInterface(
            FileBridge(filesKey, files, actions) { runOnUiThread { pushFilesKey() } },
            "TstDeskFiles",
        )
        view.addJavascriptInterface(BarsBridge { runOnUiThread { askForBars() } }, "TstDeskBars")
        val port = started.port
        shellPort = port
        view.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val url = request.url
                if (isShellPage(url.toString(), port)) return false
                val scheme = url.scheme?.lowercase()
                if (scheme == "http" || scheme == "https") {
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, url))
                    } catch (_: ActivityNotFoundException) {
                        // No browser installed to handle the link.
                    }
                }
                return true
            }
        }
        // TD-5026: a `<input type=file>` is inert on Android WebView unless the
        // host opens a picker and returns the URIs through this callback. The
        // composer's paperclip calls input.click(); without this the tap does
        // nothing and no attachment is ever staged.
        view.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                view: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams,
            ): Boolean {
                return openChooser(callback, params)
            }

            /**
             * The WebView grants no `getUserMedia` by default; without this the
             * composer's camera tap fails silently with NotAllowedError. Grant
             * capture for the loopback shell only, and only once the matching OS
             * runtime permission is held — asking here is what makes the grant
             * stick, the same way ScanActivity asks for itself.
             */
            override fun onPermissionRequest(request: PermissionRequest) {
                if (!isShellPage(request.origin.toString(), shellPort)) {
                    request.deny()
                    return
                }
                val missing = mutableListOf<String>()
                if (PermissionRequest.RESOURCE_VIDEO_CAPTURE in request.resources &&
                    checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED
                ) {
                    missing += Manifest.permission.CAMERA
                }
                if (PermissionRequest.RESOURCE_AUDIO_CAPTURE in request.resources &&
                    checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED
                ) {
                    missing += Manifest.permission.RECORD_AUDIO
                }
                if (missing.isEmpty()) {
                    request.grant(request.resources)
                    return
                }
                // One request at a time; a second grant while asking replaces it.
                pendingWebPermission = request
                requestPermissions(missing.toTypedArray(), WEB_PERMISSION_REQUEST)
            }
        }
        // WebView draws through its own padding, so the inset has to be a
        // parent. Target 35 lays the window out under the status bar.
        val root = BarsFrame(this)
        frame = root
        root.addView(
            view,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        applySystemBarInsets(root)
        setContentView(root)
        // TD-5567: the last look's colours, until this start's page has answered.
        val ink = getColor(R.color.ink)
        bars = BarsState(PrefsBarsMemory(this), BarColors(ink, ink, ink))
        showBars()
        root.requestApplyInsets()
        // `/` is the app route. `/index.html` is only the file, and the
        // client router turns that pathname into its 404 page.
        view.loadUrl("http://${AssetServer.LOOPBACK_HOST}:$port/")
    }

    /** singleTask: a pairing link opened while the app runs lands here. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (acceptChatIntent(intent)) return showChat()
        val link = acceptPairIntent(intent) ?: return
        callPage(PAIR_LINK_CALLBACK, JSONObject.quote(link)) { delivered ->
            // Not delivered: the page is still starting and takes it with takePairLink().
            if (delivered) pendingLink.clearIf(link)
        }
    }

    /** Moves an untaken link to the next instance; the old page can no longer take it. */
    override fun onRetainNonConfigurationInstance(): Any = Kept(pendingLink.take(), chatToShow)

    override fun onResume() {
        super.onResume()
        alerts.shown()
    }

    override fun onPause() {
        alerts.hidden()
        super.onPause()
    }

    /**
     * Open the system picker for a `<input type=file>` (TD-5026). `ACTION_GET_CONTENT`
     * is used rather than `OpenDocument` because `OpenDocument` needs the Storage
     * Access Framework on the DocumentsProvider, which some pickers do not provide;
     * GET_CONTENT is the path WebView itself uses. The chosen URIs are returned via
     * [pendingChooser]. Returns false so WebView knows we did not act.
     */
    private fun openChooser(
        callback: ValueCallback<Array<Uri>>,
        params: WebChromeClient.FileChooserParams,
    ): Boolean {
        // If a previous picker never reported back, close it before starting a new
        // one so the page is not left with a dangling callback it will never resolve.
        if (pendingChooser != null) {
            pendingChooser?.onReceiveValue(null)
            pendingChooser = null
        }
        val intent = params.createIntent() ?: Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_MIME_TYPES, chooserMimeTypes(params.acceptTypes))
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, chooserAllowsMultiple(params.mode == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE))
        }
        return try {
            pendingChooser = callback
            startActivityForResult(Intent.createChooser(intent, null), CHOOSER_REQUEST)
            true
        } catch (_: ActivityNotFoundException) {
            pendingChooser = null
            false
        }
    }

    /**
     * Deliver picker URIs back to the page. The page's `onchange` reads these as
     * content:// or file:// URIs and base64's them through the same attachment gate
     * the desktop uses. Cancelled with null so the input can fire again.
     */
    private fun finishChooser(requestCode: Int, data: Intent?) {
        val callback = pendingChooser ?: return
        pendingChooser = null
        if (data == null) {
            callback.onReceiveValue(null)
            return
        }
        val uris = mutableListOf<Uri>()
        data.clipData?.let { clip ->
            for (i in 0 until clip.itemCount) {
                clip.getItemAt(i).uri?.let { uris.add(it) }
            }
        }
        data.data?.let { if (uris.isEmpty()) uris.add(it) }
        val usable = uris.filter { it.scheme?.lowercase() in setOf("content", "file") }
        callback.onReceiveValue(usable.toTypedArray().ifEmpty { null })
    }

    /**
     * The OS answered a runtime-permission ask raised from
     * [WebChromeClient.onPermissionRequest]. Whatever the user chose, the page's
     * `getUserMedia` promise is settled from it — grant only if every resource's
     * permission was granted, otherwise deny, so the page shows its own copy.
     */
    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == AlertSwitch.NOTICES_REQUEST) alerts.answered()
        if (requestCode != WEB_PERMISSION_REQUEST) return
        val request = pendingWebPermission
        pendingWebPermission = null
        if (request == null) return
        val allGranted = grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }
        if (allGranted) request.grant(request.resources) else request.deny()
    }

    override fun onDestroy() {
        webView?.destroy()
        webView = null
        frame = null
        fileWork?.shutdown()
        fileWork = null
        server?.stop()
        server = null
        // A destroyed activity can no longer answer for a pending grant.
        pendingWebPermission?.deny()
        pendingWebPermission = null
        super.onDestroy()
    }

    override fun deviceName(): String {
        val chosen = try {
            Settings.Global.getString(contentResolver, Settings.Global.DEVICE_NAME)
        } catch (_: Exception) {
            null
        }
        return deviceLabel(chosen, Build.MANUFACTURER, Build.MODEL)
    }

    override fun takePairLink(): String? = pendingLink.take()

    /** Called on the bridge thread. One scan at a time; the result is a page callback. */
    override fun startScan(): Boolean {
        if (isFinishing || isDestroyed) return false
        if (!scanning.compareAndSet(false, true)) return false
        runOnUiThread {
            if (!packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)) {
                finishScan(scanResultJson(null, ScanReason.NO_CAMERA))
                return@runOnUiThread
            }
            try {
                startActivityForResult(Intent(this, ScanActivity::class.java), SCAN_REQUEST)
            } catch (_: ActivityNotFoundException) {
                finishScan(scanResultJson(null, ScanReason.ERROR))
            }
        }
        return true
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == CHOOSER_REQUEST) {
            finishChooser(requestCode, data)
            return
        }
        if (requestCode == AlertSwitch.BACKGROUND_REQUEST) alerts.answeredBackground()
        if (requestCode != SCAN_REQUEST) return
        val text = if (resultCode == RESULT_OK) data?.getStringExtra(ScanActivity.EXTRA_TEXT) else null
        finishScan(scanResultJson(text, data?.getStringExtra(ScanActivity.EXTRA_REASON))) { delivered ->
            // Recreated while the scanner was open: the reloading page takes
            // the scanned link through takePairLink() instead.
            pendingLink.keepUndeliveredScan(text, delivered)
        }
    }

    private fun finishScan(resultJson: String, done: (Boolean) -> Unit = {}) {
        scanning.set(false)
        callPage(SCAN_CALLBACK, resultJson, done)
    }

    private fun acceptPairIntent(intent: Intent?): String? {
        if (intent == null || intent.action != Intent.ACTION_VIEW) return null
        if (intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0) return null
        return pendingLink.offer(intent.dataString)
    }

    /** A tapped notice (TD-5599). Without a chat in it, it only opens the app. */
    private fun acceptChatIntent(intent: Intent?): Boolean {
        if (intent == null || intent.action != Intent.ACTION_VIEW) return false
        if (intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0) return false
        chatToShow = chatToOpen(intent.dataString) ?: return false
        return true
    }

    private fun showChat() {
        val chat = chatToShow ?: return
        callPage(OPEN_CHAT_CALLBACK, JSONObject.quote(chat)) { delivered ->
            // Not delivered: the page is still starting and asks once it can.
            if (delivered && chatToShow == chat) chatToShow = null
        }
    }

    /** The page is there, or the person pressed something under the switch. */
    private fun askForAlerts() {
        val view = webView ?: return
        if (!isShellPage(view.url ?: "", shellPort)) return
        view.evaluateJavascript(pageAlertsScript()) { result -> alerts.want(alertWant(result)) }
        showChat()
    }

    /** Called on the bridge thread. */
    private fun computerChanged(sealed: String?) {
        AlertSwitch.computerChanged(this, sealed)
        runOnUiThread { alerts.tell() }
    }

    /**
     * Calls a fixed page callback with a JSON value, on the UI thread, and
     * only while the WebView shows the shell page (TD-5014).
     */
    private fun callPage(function: String, jsonArgument: String, done: (Boolean) -> Unit) {
        runInPage(pageCallScript(function, jsonArgument), done)
    }

    private fun runInPage(script: String, done: (Boolean) -> Unit) {
        val view = webView
        if (view == null || !isShellPage(view.url ?: "", shellPort)) {
            done(false)
            return
        }
        view.evaluateJavascript(script) { result -> done(result == "true") }
    }

    /** The page said its look or theme changed (TD-5567). */
    private fun askForBars() {
        val view = webView ?: return
        if (!isShellPage(view.url ?: "", shellPort)) return
        view.evaluateJavascript(pageBarsScript()) { result ->
            if (bars?.take(barsAnswer(result)) == true) showBars()
        }
    }

    private fun showBars() {
        val colors = bars?.colors ?: return
        frame?.paint(colors)
        webView?.setBackgroundColor(colors.page)
        colorSystemBars(this, colors)
        chooseStartScreen(this, colors)
    }

    /** Back closes what is open in the page, one layer per press, and leaves the app only from the bare chat (TD-5535). */
    @Deprecated("The replacement needs API 33; this app runs from API 26.")
    override fun onBackPressed() {
        runInPage(pageBackScript()) { closed -> if (!closed) super.onBackPressed() }
    }

    /**
     * A fresh TstDeskFiles key, sent by evaluateJavascript on the main frame,
     * so an iframe that asks for one rotates the key but never learns it.
     */
    private fun pushFilesKey() {
        callPage(FILES_KEY_CALLBACK, JSONObject.quote(filesKey.rotate())) {}
    }

    private fun readAsset(path: String): ByteArray? {
        return try {
            assets.open(path).use { it.readBytes() }
        } catch (_: IOException) {
            null
        }
    }

    /** What the page has not taken yet when Android makes this activity anew. */
    private class Kept(val pairLink: String?, val chat: String?)

    private companion object {
        const val SCAN_REQUEST = 5014
        const val CHOOSER_REQUEST = 5026
        const val WEB_PERMISSION_REQUEST = 5027
    }
}

/**
 * Pads [root] by the system bars and, while it is up, the keyboard. Target
 * 35 lays the window out edge-to-edge, so the keyboard is an inset rather
 * than a resize; without the padding it covers the composer's toolbar.
 */
internal fun applySystemBarInsets(root: View) {
    root.setOnApplyWindowInsetsListener { view, insets ->
        val pad = systemBarPadding(insets)
        view.setPadding(pad[0], pad[1], pad[2], pad[3])
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsets.CONSUMED
        } else {
            @Suppress("DEPRECATION")
            insets.consumeSystemWindowInsets()
        }
    }
}

/**
 * Status bar, navigation bar, cutout and the keyboard. The IME can be the
 * deepest of the two bottom insets, so the padding follows whichever is up.
 */
internal fun systemBarPadding(insets: WindowInsets): IntArray {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
        val bars = insets.getInsets(
            WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout(),
        )
        val keyboard = insets.getInsets(WindowInsets.Type.ime()).bottom
        return intArrayOf(bars.left, bars.top, bars.right, bottomInset(bars.bottom, keyboard))
    }
    @Suppress("DEPRECATION")
    // Pre-R reports the IME in systemWindowInsetBottom, above the navigation
    // bar, so the deepest value is already in this one.
    return intArrayOf(
        insets.systemWindowInsetLeft,
        insets.systemWindowInsetTop,
        insets.systemWindowInsetRight,
        insets.systemWindowInsetBottom,
    )
}

/** The nearest edge: the navigation bar or the keyboard's top, whichever is higher. */
internal fun bottomInset(systemBarBottom: Int, keyboardBottom: Int): Int =
    maxOf(systemBarBottom, keyboardBottom)
