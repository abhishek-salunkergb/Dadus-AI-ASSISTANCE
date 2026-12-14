package com.dadus.mobile.reliability

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.core.app.NotificationCompat
import com.dadus.mobile.MainActivity
import com.dadus.mobile.execution.DeviceTelemetry
import com.dadus.mobile.offline.LocalReminderReceiver
import com.dadus.mobile.offline.OfflineLocalDatabase
import com.dadus.mobile.security.SecureStorage

/**
 * Checks OnePlus / OxygenOS reliability criteria honestly without root or hidden APIs.
 */
object OnePlusReliabilityManager {

    data class ReliabilityChecklist(
        val items: List<ChecklistEntry>
    )

    data class ChecklistEntry(
        val title: String,
        val ok: Boolean,
        val guidance: String
    )

    fun evaluateChecklist(telemetry: DeviceTelemetry, serviceActive: Boolean): ReliabilityChecklist {
        val entries = listOf(
            ChecklistEntry(
                title = "Unrestricted Battery (Don't Optimize)",
                ok = telemetry.isBatteryOptimizationIgnored,
                guidance = if (telemetry.isBatteryOptimizationIgnored) {
                    "Battery optimization is disabled for DADUS."
                } else {
                    "On ${telemetry.manufacturer}, set Battery usage -> Allow background activity & Auto-launch so OxygenOS does not freeze DADUS."
                }
            ),
            ChecklistEntry(
                title = "Foreground Microphone Service",
                ok = serviceActive,
                guidance = if (serviceActive) {
                    "Foreground voice service is running cleanly with status notification."
                } else {
                    "Enable Wake-Word Service on Home or Reliability tab when hands-free listening is desired."
                }
            ),
            ChecklistEntry(
                title = "Default Digital Assistant Role",
                ok = telemetry.isDefaultAssistant,
                guidance = if (telemetry.isDefaultAssistant) {
                    "DADUS holds RoleManager.ROLE_ASSISTANT."
                } else {
                    "Grant Default Assistant in Wizard to invoke DADUS from Power button / corner swipe."
                }
            ),
            ChecklistEntry(
                title = "Recent App Lock (OnePlus Recents Tip)",
                ok = telemetry.isOnePlusFamily.not() || telemetry.isBatteryOptimizationIgnored,
                guidance = "In OxygenOS Recents, tap the 3-dot menu on DADUS Mobile and choose 'Lock' to keep the service alive."
            )
        )
        return ReliabilityChecklist(entries)
    }
}

/**
 * Handles BOOT_COMPLETED / app updates within Android 14+ foreground service limits:
 * reschedules pending local reminders and posts a user-tappable recovery notification
 * rather than attempting an illegal background microphone FGS start on boot.
 */
class BootRecoveryReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) {
            return
        }
        val db = OfflineLocalDatabase(context)
        val pending = db.getPendingReminders()
        val now = System.currentTimeMillis()
        val am = context.getSystemService(Context.ALARM_SERVICE) as android.app.AlarmManager

        for (rem in pending) {
            val targetMs = if (rem.triggerAtMs <= now) now + 3_000L else rem.triggerAtMs
            val rIntent = Intent(context, LocalReminderReceiver::class.java).apply {
                putExtra("reminder_id", rem.id)
                putExtra("reminder_title", rem.title)
            }
            val pi = PendingIntent.getBroadcast(
                context,
                rem.id.toInt(),
                rIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            am.setAndAllowWhileIdle(android.app.AlarmManager.RTC_WAKEUP, targetMs, pi)
        }

        if (SecureStorage(context).isWakeWordEnabled()) {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val channelId = "dadus_recovery"
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                nm.createNotificationChannel(
                    NotificationChannel(channelId, "DADUS Boot Recovery", NotificationManager.IMPORTANCE_DEFAULT)
                )
            }
            val openIntent = PendingIntent.getActivity(
                context,
                91,
                Intent(context, MainActivity::class.java).putExtra("resume_voice", true),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            val n = NotificationCompat.Builder(context, channelId)
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("DADUS Mobile Ready After Reboot")
                .setContentText("Android requires tapping to resume background microphone wake-word listening.")
                .setContentIntent(openIntent)
                .setAutoCancel(true)
                .build()
            nm.notify(901, n)
        }
    }
}
