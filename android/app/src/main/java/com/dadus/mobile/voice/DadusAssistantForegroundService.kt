package com.dadus.mobile.voice

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.dadus.mobile.DadusApplication
import com.dadus.mobile.MainActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Legal Android Foreground Microphone Service for active 'Hey Dadus' wake-word detection.
 * Always displays a transparent status notification and handles permission revocation cleanly.
 */
class DadusAssistantForegroundService : Service() {

    private val handler = Handler(Looper.getMainLooper())
    private val serviceScope = CoroutineScope(Dispatchers.Main + Job())
    private var pausedByUser = false
    private var lastTickMs = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        isRunning = true
        ensureChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                pausedByUser = false
                isRunning = false
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_TOGGLE_PAUSE -> {
                pausedByUser = !pausedByUser
                updateNotification(if (pausedByUser) "Paused by user" else "Wake-word ready ('Hey Dadus')")
                if (!pausedByUser) scheduleWakeCycle(400L)
                return START_STICKY
            }
        }

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            lastHealthDetail = "Stopped: Microphone permission was revoked."
            isRunning = false
            stopSelf()
            return START_NOT_STICKY
        }

        val notif = buildNotification("Wake-word listening active ('Hey Dadus')")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTIF_ID, notif)
        }
        lastHealthDetail = "Healthy microphone foreground service active."
        scheduleWakeCycle(500L)
        return START_STICKY
    }

    private fun scheduleWakeCycle(delayMs: Long) {
        if (!isRunning || pausedByUser) return
        handler.removeCallbacksAndMessages(null)
        handler.postDelayed({ runWakeIteration() }, delayMs)
    }

    private fun runWakeIteration() {
        if (!isRunning || pausedByUser) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            lastHealthDetail = "Microphone permission revoked; shutting down service."
            stopSelf()
            return
        }
        lastTickMs = System.currentTimeMillis()
        val app = application as? DadusApplication
        val coord = app?.coordinator
        if (coord != null) {
            val started = coord.startWakeListeningPass()
            val retryMs = if (started) 6500L else 2500L
            serviceScope.launch {
                delay(retryMs)
                if (isRunning && !pausedByUser) scheduleWakeCycle(400L)
            }
        } else {
            scheduleWakeCycle(3000L)
        }
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val ch = NotificationChannel(
                CHANNEL_ID,
                "DADUS Background Voice",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Persistent indicator while DADUS microphone wake-word service runs."
            }
            nm.createNotificationChannel(ch)
        }
    }

    private fun updateNotification(statusText: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIF_ID, buildNotification(statusText))
    }

    private fun buildNotification(statusText: String): Notification {
        val openPi = PendingIntent.getActivity(
            this,
            1,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val pausePi = PendingIntent.getService(
            this,
            2,
            Intent(this, DadusAssistantForegroundService::class.java).setAction(ACTION_TOGGLE_PAUSE),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val stopPi = PendingIntent.getService(
            this,
            3,
            Intent(this, DadusAssistantForegroundService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("DADUS Voice Assistant")
            .setContentText(statusText)
            .setOngoing(true)
            .setContentIntent(openPi)
            .addAction(0, if (pausedByUser) "Resume" else "Pause", pausePi)
            .addAction(0, "Stop", stopPi)
            .build()
    }

    override fun onDestroy() {
        isRunning = false
        handler.removeCallbacksAndMessages(null)
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL_ID = "dadus_mic_fgs"
        private const val NOTIF_ID = 701
        const val ACTION_STOP = "com.dadus.mobile.ACTION_STOP_VOICE_FGS"
        const val ACTION_TOGGLE_PAUSE = "com.dadus.mobile.ACTION_TOGGLE_VOICE_FGS"

        @Volatile
        var isRunning: Boolean = false
            private set

        @Volatile
        var lastHealthDetail: String = "Stopped (tap Wake-Word toggle to start)"
            private set
    }
}
