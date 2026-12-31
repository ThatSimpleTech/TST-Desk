package com.thatsimpletech.tstdesk

import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.IBinder
import java.io.FileDescriptor
import java.io.PrintWriter

/**
 * Keeps the alerts' process alive and hears when the network changes
 * (TD-5599). It has a process of its own: in the app's, the page and its busy
 * connection would stay awake with it all night.
 */
class AlertService : Service() {
    private lateinit var desk: AlertDesk
    private var inFront = false

    private val networks = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) = desk.look("network")
        override fun onLost(network: Network) = desk.look("network lost")
    }
    private val defaults = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) = desk.look("network")
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        desk = AlertDesk.of(this)
        // Before anybody else can stop this service: one that ends without having been in front takes the app with it.
        inFront = stayInFront()
        desk.service = this
        val manager = getSystemService(ConnectivityManager::class.java)
        // Under Tailscale as well: with it on, the app's own network is Tailscale's and stays when Wi-Fi goes.
        manager.registerNetworkCallback(
            NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
                .build(),
            networks,
        )
        manager.registerDefaultNetworkCallback(defaults)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!inFront || !AlertWish(alertsFolder(this)).on) {
            stopSelf()
            return START_NOT_STICKY
        }
        desk.look("start") { if (desk.refused) stopSelf() }
        return START_STICKY
    }

    private fun stayInFront(): Boolean = try {
        val notice = AlertNotices(this).quiet(desk.state, desk.vpn)
        desk.swiped = false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(AlertNotices.QUIET_ID, notice, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        } else {
            startForeground(AlertNotices.QUIET_ID, notice)
        }
        true
    } catch (e: IllegalStateException) {
        // Android 12 and up, without leave to run in the background. The next look goes on alone.
        desk.diary("not in front: ${e.javaClass.simpleName}")
        false
    }

    override fun onDestroy() {
        val manager = getSystemService(ConnectivityManager::class.java)
        manager.unregisterNetworkCallback(networks)
        manager.unregisterNetworkCallback(defaults)
        desk.service = null
        desk.stop()
        super.onDestroy()
    }

    override fun dump(fd: FileDescriptor?, writer: PrintWriter, args: Array<out String>?) = desk.tell(writer)

    companion object {
        /** False when Android refuses it: from the background, without leave to run there. */
        fun start(context: Context): Boolean = try {
            context.startForegroundService(Intent(context, AlertService::class.java))
            true
        } catch (_: IllegalStateException) {
            false
        }
    }
}
