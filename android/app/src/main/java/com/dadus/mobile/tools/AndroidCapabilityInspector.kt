package com.dadus.mobile.tools

import android.Manifest
import android.app.ActivityManager
import android.app.role.RoleManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.core.content.ContextCompat
import com.dadus.mobile.execution.CapabilityItem
import com.dadus.mobile.execution.CapabilityState
import com.dadus.mobile.execution.DeviceTelemetry

/**
 * Reads authentic runtime device details (never hardcoding OnePlus model/OxygenOS versions),
 * capability permission status (GRANTED / DENIED / UNSUPPORTED), and default-assistant role state.
 */
object AndroidCapabilityInspector {

    fun collectTelemetry(context: Context): DeviceTelemetry {
        val pm = context.getSystemService(Context.POWER_SERVICE) as PowerManager
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val am = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        val memInfo = ActivityManager.MemoryInfo().also { am.getMemoryInfo(it) }

        val batteryIntent = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = batteryIntent?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = batteryIntent?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        val batteryPct = if (level >= 0 && scale > 0) (level * 100) / scale else -1

        val network = cm.activeNetwork
        val caps = network?.let { cm.getNetworkCapabilities(it) }
        val isOnline = caps != null &&
            (caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET))

        val manufacturer = Build.MANUFACTURER.orEmpty()
        val brand = Build.BRAND.orEmpty()
        val isOnePlus = manufacturer.equals("OnePlus", ignoreCase = true) ||
            brand.equals("OnePlus", ignoreCase = true)

        val (roleAvail, roleHeld) = inspectAssistantRole(context)

        return DeviceTelemetry(
            manufacturer = manufacturer.ifBlank { "Unknown" },
            brand = brand.ifBlank { "Unknown" },
            model = Build.MODEL.orEmpty().ifBlank { "Unknown" },
            androidVersion = Build.VERSION.RELEASE.orEmpty().ifBlank { "Unknown" },
            sdkInt = Build.VERSION.SDK_INT,
            displayId = Build.DISPLAY.orEmpty(),
            isOnePlusFamily = isOnePlus,
            isDefaultAssistant = roleHeld,
            isAssistantRoleAvailable = roleAvail,
            isBatteryOptimizationIgnored = pm.isIgnoringBatteryOptimizations(context.packageName),
            isNotificationListenerEnabled = isNotificationListenerGranted(context),
            isAccessibilityEnabled = isAccessibilityGranted(context),
            batteryPercent = batteryPct,
            availableMemoryMb = memInfo.availMem / (1024L * 1024L),
            isOnlineNetwork = isOnline
        )
    }

    fun inspectAssistantRole(context: Context): Pair<Boolean, Boolean> {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val rm = context.getSystemService(RoleManager::class.java)
            if (rm != null) {
                val avail = rm.isRoleAvailable(RoleManager.ROLE_ASSISTANT)
                val held = avail && rm.isRoleHeld(RoleManager.ROLE_ASSISTANT)
                return avail to held
            }
        }
        val activeAssist = Settings.Secure.getString(context.contentResolver, "voice_interaction_service").orEmpty()
        val heldLegacy = activeAssist.contains(context.packageName)
        return true to heldLegacy
    }

    fun isNotificationListenerGranted(context: Context): Boolean {
        val enabled = Settings.Secure.getString(context.contentResolver, "enabled_notification_listeners").orEmpty()
        val expected = ComponentName(context, DadusNotificationListenerService::class.java).flattenToString()
        return enabled.contains(expected)
    }

    fun isAccessibilityGranted(context: Context): Boolean {
        val enabled = Settings.Secure.getString(context.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
        val expected = ComponentName(context, DadusAccessibilityService::class.java).flattenToString()
        return enabled.contains(expected)
    }

    fun buildCapabilityMatrix(context: Context): List<CapabilityItem> {
        val t = collectTelemetry(context)
        val pm = context.packageManager

        fun permState(perm: String): CapabilityState =
            if (ContextCompat.checkSelfPermission(context, perm) == PackageManager.PERMISSION_GRANTED) {
                CapabilityState.GRANTED
            } else {
                CapabilityState.DENIED
            }

        val items = mutableListOf<CapabilityItem>()

        items += CapabilityItem(
            id = "assistant_role",
            title = "Default Digital Assistant Role",
            description = "Respond to Power/Gesture assistant trigger & VoiceInteractionService.",
            state = when {
                !t.isAssistantRoleAvailable -> CapabilityState.UNSUPPORTED
                t.isDefaultAssistant -> CapabilityState.GRANTED
                else -> CapabilityState.DENIED
            },
            detail = when {
                !t.isAssistantRoleAvailable -> "RoleManager ROLE_ASSISTANT not available on this OS build."
                t.isDefaultAssistant -> "DADUS Mobile holds Android's default assistant role."
                else -> "Tap to request Default Assistant role via RoleManager."
            },
            settingsAction = Settings.ACTION_VOICE_INPUT_SETTINGS
        )

        items += CapabilityItem(
            id = "microphone",
            title = "Microphone & Wake-Word Audio",
            description = "Voice capture, local STT & foreground assistant service.",
            state = if (pm.hasSystemFeature(PackageManager.FEATURE_MICROPHONE)) {
                permState(Manifest.permission.RECORD_AUDIO)
            } else CapabilityState.UNSUPPORTED,
            detail = "Required for voice commands and 'Hey Dadus' listening.",
            permissionName = Manifest.permission.RECORD_AUDIO
        )

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            items += CapabilityItem(
                id = "notifications_post",
                title = "Post Service & Reminder Notifications",
                description = "Required for Android 13+ foreground service status & reminders.",
                state = permState(Manifest.permission.POST_NOTIFICATIONS),
                detail = "Shows visible microphone/service state and local reminder alerts.",
                permissionName = Manifest.permission.POST_NOTIFICATIONS
            )
        }

        items += CapabilityItem(
            id = "phone_calls",
            title = "Phone Calling & Contacts",
            description = "Look up contacts and initiate calls via Android TelecomManager.",
            state = if (pm.hasSystemFeature(PackageManager.FEATURE_TELEPHONY)) {
                if (permState(Manifest.permission.READ_CONTACTS) == CapabilityState.GRANTED &&
                    permState(Manifest.permission.CALL_PHONE) == CapabilityState.GRANTED
                ) CapabilityState.GRANTED else CapabilityState.DENIED
            } else CapabilityState.UNSUPPORTED,
            detail = "Supports contact search, create/edit/delete (confirmed), and dialing.",
            permissionName = Manifest.permission.CALL_PHONE
        )

        items += CapabilityItem(
            id = "sms",
            title = "SMS Messaging",
            description = "Confirmation-gated SMS sending & non-OTP inbox inspection.",
            state = if (pm.hasSystemFeature(PackageManager.FEATURE_TELEPHONY)) {
                if (permState(Manifest.permission.SEND_SMS) == CapabilityState.GRANTED &&
                    permState(Manifest.permission.READ_SMS) == CapabilityState.GRANTED
                ) CapabilityState.GRANTED else CapabilityState.DENIED
            } else CapabilityState.UNSUPPORTED,
            detail = "OTP/bank SMS alerts are excluded from assistant summarization.",
            permissionName = Manifest.permission.SEND_SMS
        )

        items += CapabilityItem(
            id = "camera",
            title = "Camera & Media Capture",
            description = "Launch verified photo/video capture flows.",
            state = if (pm.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)) {
                permState(Manifest.permission.CAMERA)
            } else CapabilityState.UNSUPPORTED,
            detail = "Uses FileProvider + Android Camera capture intents.",
            permissionName = Manifest.permission.CAMERA
        )

        val mediaPerm = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            Manifest.permission.READ_MEDIA_IMAGES
        } else {
            Manifest.permission.READ_EXTERNAL_STORAGE
        }
        items += CapabilityItem(
            id = "gallery",
            title = "Gallery & Media Search",
            description = "Search and share permitted MediaStore photos.",
            state = permState(mediaPerm),
            detail = "Reads permitted device images via MediaStore.",
            permissionName = mediaPerm
        )

        items += CapabilityItem(
            id = "calendar",
            title = "Calendar & Reminders",
            description = "Read/create Calendar events plus native AlarmClock timers.",
            state = if (permState(Manifest.permission.READ_CALENDAR) == CapabilityState.GRANTED &&
                permState(Manifest.permission.WRITE_CALENDAR) == CapabilityState.GRANTED
            ) CapabilityState.GRANTED else CapabilityState.DENIED,
            detail = "Alarms/timers open Clock; local reminders also run offline.",
            permissionName = Manifest.permission.WRITE_CALENDAR
        )

        items += CapabilityItem(
            id = "location",
            title = "Location & Navigation",
            description = "Current GPS status and Google Maps route navigation.",
            state = if (pm.hasSystemFeature(PackageManager.FEATURE_LOCATION)) {
                permState(Manifest.permission.ACCESS_FINE_LOCATION)
            } else CapabilityState.UNSUPPORTED,
            detail = "Required for local coordinates and 'navigate to...' commands.",
            permissionName = Manifest.permission.ACCESS_FINE_LOCATION
        )

        items += CapabilityItem(
            id = "notification_listener",
            title = "Notification Listener (Opt-In)",
            description = "Summarize non-financial incoming notifications.",
            state = if (t.isNotificationListenerEnabled) CapabilityState.GRANTED else CapabilityState.DENIED,
            detail = "Financial/OTP notifications are automatically filtered out.",
            settingsAction = Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS
        )

        items += CapabilityItem(
            id = "accessibility",
            title = "Screen Context Helper (Accessibility Opt-In)",
            description = "On-demand reading of non-financial screens only.",
            state = if (t.isAccessibilityEnabled) CapabilityState.GRANTED else CapabilityState.DENIED,
            detail = "Hard-blocked on UPI, banking, card, and password/PIN fields.",
            settingsAction = Settings.ACTION_ACCESSIBILITY_SETTINGS
        )

        items += CapabilityItem(
            id = "write_settings",
            title = "System Brightness Control (WRITE_SETTINGS)",
            description = "Modify screen brightness directly.",
            state = if (Settings.System.canWrite(context)) CapabilityState.GRANTED else CapabilityState.DENIED,
            detail = if (Settings.System.canWrite(context)) "Allowed to adjust system brightness." else "Grant 'Modify system settings' to control brightness.",
            settingsAction = Settings.ACTION_MANAGE_WRITE_SETTINGS
        )

        items += CapabilityItem(
            id = "wifi_silent_toggle",
            title = "Silent Background Wi-Fi Toggle (Android 10+ Restriction)",
            description = "On Android 10+, third-party apps open Settings.Panel.ACTION_WIFI instead.",
            state = CapabilityState.UNSUPPORTED,
            detail = "Android SDK restricts silent Wi-Fi toggling; DADUS opens Wi-Fi panel honestly.",
            settingsAction = Settings.Panel.ACTION_WIFI
        )

        items += CapabilityItem(
            id = "battery_opt",
            title = "Unrestricted Background Battery (OnePlus/OxygenOS)",
            description = "Prevents OxygenOS background freeze from stopping voice service.",
            state = if (t.isBatteryOptimizationIgnored) CapabilityState.GRANTED else CapabilityState.DENIED,
            detail = "Allow 'Don't optimize' + OnePlus Auto-launch in battery settings.",
            settingsAction = Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS
        )

        return items
    }
}
