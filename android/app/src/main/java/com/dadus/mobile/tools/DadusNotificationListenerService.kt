package com.dadus.mobile.tools

import android.app.Notification
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import com.dadus.mobile.security.FinancialPolicyGuard
import java.util.concurrent.CopyOnWriteArrayList

/**
 * User-consented NotificationListenerService.
 * Strictly drops notifications from banking/UPI/payment apps or containing OTP/PIN markers
 * so sensitive financial codes are never cached or spoken aloud.
 */
class DadusNotificationListenerService : NotificationListenerService() {

    data class SafeNotificationItem(
        val packageName: String,
        val title: String,
        val text: String,
        val postTimeMs: Long
    )

    override fun onListenerConnected() {
        isConnected = true
    }

    override fun onListenerDisconnected() {
        isConnected = false
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        sbn ?: return
        val pkg = sbn.packageName ?: return
        if (pkg == applicationContext.packageName) return

        val extras = sbn.notification?.extras ?: return
        val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty()
        val text = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString().orEmpty()
        val combined = "$title $text"

        // Privacy + financial guard: never capture financial/payment notifications or OTPs
        if (FinancialPolicyGuard.evaluatePackage(pkg).blocked ||
            FinancialPolicyGuard.isPaymentScreen(pkg, combined).blocked ||
            Regex("""\b(?:otp|one[- ]time\s+password|verification\s+code|debited|credited)\b""", RegexOption.IGNORE_CASE)
                .containsMatchIn(combined)
        ) {
            return
        }

        val item = SafeNotificationItem(
            packageName = pkg,
            title = title.ifBlank { pkg },
            text = FinancialPolicyGuard.redactSensitiveFinancialData(text).take(160),
            postTimeMs = sbn.postTime
        )
        recentNotifications.add(0, item)
        while (recentNotifications.size > 20) {
            recentNotifications.removeAt(recentNotifications.lastIndex)
        }
    }

    companion object {
        @Volatile
        var isConnected: Boolean = false
            private set

        val recentNotifications = CopyOnWriteArrayList<SafeNotificationItem>()
    }
}
