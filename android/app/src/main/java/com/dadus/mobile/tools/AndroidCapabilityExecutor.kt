package com.dadus.mobile.tools

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlarmManager
import android.app.PendingIntent
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothManager
import android.content.ContentProviderOperation
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.location.LocationManager
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.provider.AlarmClock
import android.provider.CalendarContract
import android.provider.ContactsContract
import android.provider.MediaStore
import android.provider.Settings
import android.provider.Telephony
import android.telecom.TelecomManager
import android.telephony.SmsManager
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import com.dadus.mobile.execution.ExecutionStatus
import com.dadus.mobile.execution.NativeActionResult
import com.dadus.mobile.execution.PendingConfirmation
import com.dadus.mobile.execution.RoutingMode
import com.dadus.mobile.offline.LocalReminderReceiver
import com.dadus.mobile.offline.OfflineLocalDatabase
import com.dadus.mobile.security.FinancialPolicyGuard
import java.io.File
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.UUID

/**
 * Genuine native Android execution engine with runtime permission checks,
 * non-overridable FinancialPolicyGuard enforcement, confirmation gates for destructive/messaging actions,
 * and honest post-execution verification (never reporting STARTED as VERIFIED).
 */
class AndroidCapabilityExecutor(
    private val context: Context,
    private val localDb: OfflineLocalDatabase
) {

    private fun hasPerm(perm: String): Boolean =
        ContextCompat.checkSelfPermission(context, perm) == PackageManager.PERMISSION_GRANTED

    private fun blockedFinancial(tool: String, detail: String): NativeActionResult {
        localDb.addAudit(tool, ExecutionStatus.BLOCKED, RoutingMode.OFFLINE_LOCAL, detail)
        return NativeActionResult(
            toolName = tool,
            success = false,
            executionStatus = ExecutionStatus.BLOCKED,
            message = FinancialPolicyGuard.REFUSAL_MESSAGE,
            error = "FINANCIAL_ACTION_PROHIBITED"
        )
    }

    fun openApp(appQuery: String): NativeActionResult {
        FinancialPolicyGuard.evaluateText("open $appQuery").let {
            if (it.blocked) return blockedFinancial("open_app", "Blocked payment/banking app: $appQuery")
        }
        val pm = context.packageManager
        val mainIntent = Intent(Intent.ACTION_MAIN, null).addCategory(Intent.CATEGORY_LAUNCHER)
        val activities = pm.queryIntentActivities(mainIntent, 0)
        val q = appQuery.trim().lowercase()
        val match = activities.firstOrNull { ri ->
            val label = ri.loadLabel(pm).toString().lowercase()
            val pkg = ri.activityInfo.packageName.lowercase()
            label == q || label.contains(q) || pkg.contains(q)
        } ?: return NativeActionResult(
            toolName = "open_app",
            success = false,
            executionStatus = ExecutionStatus.FAILED,
            message = "Boss, I couldn't find an installed launchable app matching '$appQuery'.",
            error = "APP_NOT_FOUND"
        )

        val pkg = match.activityInfo.packageName
        FinancialPolicyGuard.evaluatePackage(pkg).let {
            if (it.blocked) return blockedFinancial("open_app", "Blocked financial package $pkg")
        }

        val launch = pm.getLaunchIntentForPackage(pkg)?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            ?: return NativeActionResult(
                toolName = "open_app",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, '$appQuery' does not expose a launchable activity.",
                error = "LAUNCH_INTENT_UNAVAILABLE"
            )
        return try {
            context.startActivity(launch)
            localDb.addAudit("open_app", ExecutionStatus.STARTED, RoutingMode.OFFLINE_LOCAL, "Started ${match.loadLabel(pm)} ($pkg)")
            NativeActionResult(
                toolName = "open_app",
                success = true,
                executionStatus = ExecutionStatus.STARTED,
                message = "Opening ${match.loadLabel(pm)}, boss.",
                data = mapOf("package" to pkg, "label" to match.loadLabel(pm).toString())
            )
        } catch (ex: Exception) {
            NativeActionResult(
                toolName = "open_app",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, failed to open '$appQuery': ${ex.message}",
                error = ex.javaClass.simpleName
            )
        }
    }

    fun listInstalledApps(): NativeActionResult {
        val pm = context.packageManager
        val mainIntent = Intent(Intent.ACTION_MAIN, null).addCategory(Intent.CATEGORY_LAUNCHER)
        val labels = pm.queryIntentActivities(mainIntent, 0)
            .map { it.loadLabel(pm).toString() to it.activityInfo.packageName }
            .filter { (_, pkg) -> !FinancialPolicyGuard.evaluatePackage(pkg).blocked }
            .distinctBy { it.second }
            .sortedBy { it.first.lowercase() }
        val preview = labels.take(15).joinToString(", ") { it.first }
        return NativeActionResult(
            toolName = "list_installed_apps",
            success = true,
            executionStatus = ExecutionStatus.VERIFIED,
            message = "Boss, discovered ${labels.size} launchable apps on this phone (top: $preview).",
            data = mapOf("count" to labels.size.toString())
        )
    }

    fun findContact(query: String): List<Pair<String, String>> {
        if (!hasPerm(Manifest.permission.READ_CONTACTS)) return emptyList()
        val results = mutableListOf<Pair<String, String>>()
        val uri = ContactsContract.CommonDataKinds.Phone.CONTENT_URI
        val proj = arrayOf(
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
            ContactsContract.CommonDataKinds.Phone.NUMBER
        )
        context.contentResolver.query(
            uri,
            proj,
            "${ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME} LIKE ?",
            arrayOf("%${query.trim()}%"),
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME + " ASC"
        )?.use { c ->
            while (c.moveToNext() && results.size < 10) {
                val name = c.getString(0).orEmpty()
                val num = c.getString(1).orEmpty()
                if (name.isNotBlank() && num.isNotBlank()) results.add(name to num)
            }
        }
        return results
    }

    @SuppressLint("MissingPermission")
    fun callContactOrNumber(target: String): NativeActionResult {
        FinancialPolicyGuard.evaluateText(target).let {
            if (it.blocked) return blockedFinancial("call_contact", target)
        }
        val cleanDigits = target.replace(Regex("""[^\d+]"""), "")
        val resolved: Pair<String, String>? = if (cleanDigits.length >= 7) {
            target to cleanDigits
        } else {
            if (!hasPerm(Manifest.permission.READ_CONTACTS)) {
                return NativeActionResult(
                    toolName = "call_contact",
                    success = false,
                    executionStatus = ExecutionStatus.FAILED,
                    message = "Boss, Contacts permission is required to look up '$target' before calling.",
                    error = "PERMISSION_DENIED"
                )
            }
            findContact(target).firstOrNull()
        }

        if (resolved == null) {
            return NativeActionResult(
                toolName = "call_contact",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, I couldn't find a phone number for '$target'.",
                error = "CONTACT_NOT_FOUND"
            )
        }

        val (name, number) = resolved
        val telUri = Uri.parse("tel:${Uri.encode(number)}")
        return try {
            if (hasPerm(Manifest.permission.CALL_PHONE)) {
                val telecom = context.getSystemService(Context.TELECOM_SERVICE) as TelecomManager
                telecom.placeCall(telUri, android.os.Bundle())
                localDb.addAudit("call_contact", ExecutionStatus.STARTED, RoutingMode.OFFLINE_LOCAL, "TelecomManager.placeCall -> $name")
                NativeActionResult(
                    toolName = "call_contact",
                    success = true,
                    executionStatus = ExecutionStatus.STARTED,
                    message = "Placing phone call to $name, boss.",
                    data = mapOf("contact" to name, "method" to "TelecomManager")
                )
            } else {
                val dialIntent = Intent(Intent.ACTION_DIAL, telUri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                if (dialIntent.resolveActivity(context.packageManager) == null) {
                    return NativeActionResult(
                        toolName = "call_contact",
                        success = false,
                        executionStatus = ExecutionStatus.UNSUPPORTED,
                        message = "No Phone dialer app available on this device.",
                        error = "UNSUPPORTED"
                    )
                }
                context.startActivity(dialIntent)
                NativeActionResult(
                    toolName = "call_contact",
                    success = true,
                    executionStatus = ExecutionStatus.STARTED,
                    message = "Opened dialer for $name (grant CALL_PHONE permission for direct calling), boss.",
                    data = mapOf("contact" to name, "method" to "ACTION_DIAL")
                )
            }
        } catch (ex: Exception) {
            NativeActionResult(
                toolName = "call_contact",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, call failed: ${ex.message}",
                error = ex.javaClass.simpleName
            )
        }
    }

    fun addContact(name: String, phone: String): NativeActionResult {
        if (!hasPerm(Manifest.permission.WRITE_CONTACTS)) {
            return NativeActionResult(
                toolName = "add_contact",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, WRITE_CONTACTS permission is needed to save a new contact.",
                error = "PERMISSION_DENIED"
            )
        }
        return try {
            val ops = ArrayList<ContentProviderOperation>().apply {
                add(
                    ContentProviderOperation.newInsert(ContactsContract.RawContacts.CONTENT_URI)
                        .withValue(ContactsContract.RawContacts.ACCOUNT_TYPE, null)
                        .withValue(ContactsContract.RawContacts.ACCOUNT_NAME, null)
                        .build()
                )
                add(
                    ContentProviderOperation.newInsert(ContactsContract.Data.CONTENT_URI)
                        .withValueBackReference(ContactsContract.Data.RAW_CONTACT_ID, 0)
                        .withValue(ContactsContract.Data.MIMETYPE, ContactsContract.CommonDataKinds.StructuredName.CONTENT_ITEM_TYPE)
                        .withValue(ContactsContract.CommonDataKinds.StructuredName.DISPLAY_NAME, name)
                        .build()
                )
                add(
                    ContentProviderOperation.newInsert(ContactsContract.Data.CONTENT_URI)
                        .withValueBackReference(ContactsContract.Data.RAW_CONTACT_ID, 0)
                        .withValue(ContactsContract.Data.MIMETYPE, ContactsContract.CommonDataKinds.Phone.CONTENT_ITEM_TYPE)
                        .withValue(ContactsContract.CommonDataKinds.Phone.NUMBER, phone)
                        .withValue(ContactsContract.CommonDataKinds.Phone.TYPE, ContactsContract.CommonDataKinds.Phone.TYPE_MOBILE)
                        .build()
                )
            }
            context.contentResolver.applyBatch(ContactsContract.AUTHORITY, ops)
            val verified = findContact(name).isNotEmpty()
            val status = if (verified) ExecutionStatus.VERIFIED else ExecutionStatus.EXECUTED
            localDb.addAudit("add_contact", status, RoutingMode.OFFLINE_LOCAL, "Saved contact $name")
            NativeActionResult(
                toolName = "add_contact",
                success = true,
                executionStatus = status,
                message = "Saved contact '$name' (${if (verified) "verified" else "written"}), boss."
            )
        } catch (ex: Exception) {
            NativeActionResult("add_contact", false, ExecutionStatus.FAILED, "Failed to save contact: ${ex.message}", ex.javaClass.simpleName)
        }
    }

    fun requestDeleteContact(name: String): NativeActionResult {
        if (!hasPerm(Manifest.permission.WRITE_CONTACTS) || !hasPerm(Manifest.permission.READ_CONTACTS)) {
            return NativeActionResult("delete_contact", false, ExecutionStatus.FAILED, "Contacts permissions required.", "PERMISSION_DENIED")
        }
        val cid = UUID.randomUUID().toString().take(12)
        return NativeActionResult(
            toolName = "delete_contact",
            success = false,
            executionStatus = ExecutionStatus.REQUIRES_CONFIRMATION,
            message = "Boss, permanently delete contact matching '$name'? Please confirm.",
            pendingConfirmation = PendingConfirmation(
                id = cid,
                source = "local",
                toolName = "delete_contact",
                promptMessage = "Delete contact matching '$name'?",
                arguments = mapOf("name" to name)
            )
        )
    }

    fun executeConfirmedAction(conf: PendingConfirmation): NativeActionResult {
        FinancialPolicyGuard.evaluateToolOrPlan(conf.toolName, conf.arguments, conf.promptMessage).let {
            if (it.blocked) return blockedFinancial(conf.toolName, conf.promptMessage)
        }
        return when (conf.toolName) {
            "delete_contact" -> deleteContactConfirmed(conf.arguments["name"].orEmpty())
            "send_sms" -> sendSmsConfirmed(conf.arguments["target"].orEmpty(), conf.arguments["body"].orEmpty())
            else -> NativeActionResult(conf.toolName, false, ExecutionStatus.FAILED, "Unknown confirmed local action.")
        }
    }

    private fun deleteContactConfirmed(name: String): NativeActionResult {
        return try {
            var deleted = 0
            context.contentResolver.query(
                ContactsContract.Contacts.CONTENT_URI,
                arrayOf(ContactsContract.Contacts.LOOKUP_KEY),
                "${ContactsContract.Contacts.DISPLAY_NAME_PRIMARY} LIKE ?",
                arrayOf("%$name%"),
                null
            )?.use { c ->
                if (c.moveToFirst()) {
                    val lookup = c.getString(0)
                    val uri = Uri.withAppendedPath(ContactsContract.Contacts.CONTENT_LOOKUP_URI, lookup)
                    deleted = context.contentResolver.delete(uri, null, null)
                }
            }
            if (deleted > 0) {
                NativeActionResult("delete_contact", true, ExecutionStatus.VERIFIED, "Deleted contact matching '$name', boss.")
            } else {
                NativeActionResult("delete_contact", false, ExecutionStatus.FAILED, "Could not find contact '$name' to delete.", "NOT_FOUND")
            }
        } catch (ex: Exception) {
            NativeActionResult("delete_contact", false, ExecutionStatus.FAILED, "Delete failed: ${ex.message}")
        }
    }

    fun requestSendSms(target: String, body: String): NativeActionResult {
        FinancialPolicyGuard.evaluateText("$target $body").let {
            if (it.blocked) return blockedFinancial("send_sms", "Blocked financial SMS")
        }
        if (!hasPerm(Manifest.permission.SEND_SMS)) {
            val intent = Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:${Uri.encode(target)}")).apply {
                putExtra("sms_body", body)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            if (intent.resolveActivity(context.packageManager) == null) {
                return NativeActionResult("send_sms", false, ExecutionStatus.UNSUPPORTED, "No SMS app installed.", "UNSUPPORTED")
            }
            context.startActivity(intent)
            return NativeActionResult(
                toolName = "send_sms",
                success = true,
                executionStatus = ExecutionStatus.STARTED,
                message = "Opened Messages draft to $target (confirm Send manually in app), boss."
            )
        }
        val cid = UUID.randomUUID().toString().take(12)
        return NativeActionResult(
            toolName = "send_sms",
            success = false,
            executionStatus = ExecutionStatus.REQUIRES_CONFIRMATION,
            message = "Boss, send SMS to $target saying \"$body\"? Please confirm.",
            pendingConfirmation = PendingConfirmation(
                id = cid,
                source = "local",
                toolName = "send_sms",
                promptMessage = "Send SMS to $target: \"$body\"",
                arguments = mapOf("target" to target, "body" to body)
            )
        )
    }

    private fun sendSmsConfirmed(target: String, body: String): NativeActionResult {
        FinancialPolicyGuard.evaluateText("$target $body").let {
            if (it.blocked) return blockedFinancial("send_sms", "Blocked financial SMS")
        }
        val resolvedNumber = if (target.replace(Regex("""[^\d+]"""), "").length >= 7) {
            target.replace(Regex("""[^\d+]"""), "")
        } else {
            findContact(target).firstOrNull()?.second
        } ?: return NativeActionResult("send_sms", false, ExecutionStatus.FAILED, "No valid number for '$target'.", "NO_NUMBER")

        return try {
            val smsManager = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                context.getSystemService(SmsManager::class.java)
            } else {
                @Suppress("DEPRECATION")
                SmsManager.getDefault()
            }
            smsManager.sendTextMessage(resolvedNumber, null, body, null, null)
            localDb.addAudit("send_sms", ExecutionStatus.STARTED, RoutingMode.OFFLINE_LOCAL, "Dispatched SMS to $target")
            NativeActionResult("send_sms", true, ExecutionStatus.STARTED, "SMS dispatched to $target, boss.")
        } catch (ex: Exception) {
            NativeActionResult("send_sms", false, ExecutionStatus.FAILED, "SMS failed: ${ex.message}")
        }
    }

    fun readRecentSms(): NativeActionResult {
        if (!hasPerm(Manifest.permission.READ_SMS)) {
            return NativeActionResult("read_sms", false, ExecutionStatus.FAILED, "READ_SMS permission is required.", "PERMISSION_DENIED")
        }
        val items = mutableListOf<String>()
        context.contentResolver.query(
            Telephony.Sms.Inbox.CONTENT_URI,
            arrayOf(Telephony.Sms.ADDRESS, Telephony.Sms.BODY),
            null,
            null,
            "${Telephony.Sms.DATE} DESC"
        )?.use { c ->
            while (c.moveToNext() && items.size < 10) {
                val addr = c.getString(0).orEmpty()
                val body = c.getString(1).orEmpty()
                if (Regex("""\b(?:otp|verification\s+code|debited|credited|upi|pin|mpin|tpin|passcode|security\s+code|one[- ]time\s+password|cvv|withdrawn)\b""", RegexOption.IGNORE_CASE).containsMatchIn(body) ||
                    FinancialPolicyGuard.isPaymentScreen(null, body).blocked
                ) {
                    continue // Strictly exclude banking/OTP/card messages
                }
                items.add("$addr: ${FinancialPolicyGuard.redactSensitiveFinancialData(body).take(80)}")
                if (items.size >= 5) break
            }
        }
        val msg = if (items.isEmpty()) "No non-sensitive recent SMS messages found, boss."
        else "Recent messages:\n" + items.joinToString("\n• ", prefix = "• ")
        return NativeActionResult("read_sms", true, ExecutionStatus.VERIFIED, msg)
    }

    fun readNotifications(): NativeActionResult {
        if (!AndroidCapabilityInspector.isNotificationListenerGranted(context)) {
            return NativeActionResult(
                toolName = "read_notifications",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, enable 'DADUS Notification Assistant' in Notification Access settings first.",
                error = "NOTIFICATION_LISTENER_DISABLED"
            )
        }
        val items = DadusNotificationListenerService.recentNotifications.take(5)
        if (items.isEmpty()) {
            return NativeActionResult("read_notifications", true, ExecutionStatus.VERIFIED, "No recent non-financial notifications queued, boss.")
        }
        val summary = items.joinToString("\n• ", prefix = "• ") { "${it.title}: ${it.text}" }
        return NativeActionResult("read_notifications", true, ExecutionStatus.VERIFIED, "Recent notifications:\n$summary")
    }

    fun setVolumePercent(percent: Int): NativeActionResult {
        val clamped = percent.coerceIn(0, 100)
        val audio = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val max = audio.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
        val targetIdx = ((clamped / 100.0) * max).toInt().coerceIn(0, max)
        audio.setStreamVolume(AudioManager.STREAM_MUSIC, targetIdx, AudioManager.FLAG_SHOW_UI)
        val actual = audio.getStreamVolume(AudioManager.STREAM_MUSIC)
        return if (actual == targetIdx) {
            localDb.addAudit("set_volume", ExecutionStatus.VERIFIED, RoutingMode.OFFLINE_LOCAL, "Media volume -> $clamped% ($actual/$max)")
            NativeActionResult("set_volume", true, ExecutionStatus.VERIFIED, "Set media volume to $clamped%, boss.")
        } else {
            NativeActionResult("set_volume", false, ExecutionStatus.FAILED, "Attempted volume $targetIdx but system reported $actual.", "VOLUME_MISMATCH")
        }
    }

    fun setBrightnessPercent(percent: Int): NativeActionResult {
        if (!Settings.System.canWrite(context)) {
            val intent = Intent(Settings.ACTION_MANAGE_WRITE_SETTINGS, Uri.parse("package:${context.packageName}"))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            runCatching { context.startActivity(intent) }
            return NativeActionResult(
                toolName = "set_brightness",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, please grant 'Modify system settings' on the opened screen so DADUS can adjust brightness.",
                error = "WRITE_SETTINGS_DENIED"
            )
        }
        val clamped = percent.coerceIn(5, 100)
        val value = ((clamped / 100.0) * 255).toInt().coerceIn(5, 255)
        Settings.System.putInt(context.contentResolver, Settings.System.SCREEN_BRIGHTNESS_MODE, Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL)
        Settings.System.putInt(context.contentResolver, Settings.System.SCREEN_BRIGHTNESS, value)
        val actual = Settings.System.getInt(context.contentResolver, Settings.System.SCREEN_BRIGHTNESS, -1)
        return if (kotlin.math.abs(actual - value) <= 2) {
            NativeActionResult("set_brightness", true, ExecutionStatus.VERIFIED, "Set screen brightness to $clamped%, boss.")
        } else {
            NativeActionResult("set_brightness", false, ExecutionStatus.FAILED, "Brightness mismatch (wanted $value, actual $actual).")
        }
    }

    fun openBluetoothControls(enable: Boolean): NativeActionResult {
        val bm = context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
        val adapter = bm?.adapter
            ?: return NativeActionResult("toggle_bluetooth", false, ExecutionStatus.UNSUPPORTED, "Bluetooth hardware unavailable.", "UNSUPPORTED")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && !hasPerm(Manifest.permission.BLUETOOTH_CONNECT)) {
            return NativeActionResult("toggle_bluetooth", false, ExecutionStatus.FAILED, "Grant Bluetooth Connect permission first.", "PERMISSION_DENIED")
        }
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                val intent = Intent(Settings.ACTION_BLUETOOTH_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(intent)
                NativeActionResult(
                    toolName = "toggle_bluetooth",
                    success = true,
                    executionStatus = ExecutionStatus.STARTED,
                    message = "Android 13+ requires toggling Bluetooth in Settings. Opened Bluetooth settings (current enabled=${adapter.isEnabled}), boss."
                )
            } else {
                @SuppressLint("MissingPermission")
                val intent = if (enable) Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE) else Intent(Settings.ACTION_BLUETOOTH_SETTINGS)
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(intent)
                NativeActionResult("toggle_bluetooth", true, ExecutionStatus.STARTED, "Opened Bluetooth prompt/settings, boss.")
            }
        } catch (se: SecurityException) {
            NativeActionResult("toggle_bluetooth", false, ExecutionStatus.FAILED, "Bluetooth Connect permission rejected: ${se.message}", "PERMISSION_DENIED")
        }
    }

    fun openWifiPanel(): NativeActionResult {
        val action = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) Settings.Panel.ACTION_WIFI else Settings.ACTION_WIFI_SETTINGS
        val intent = Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return if (intent.resolveActivity(context.packageManager) != null) {
            context.startActivity(intent)
            NativeActionResult(
                toolName = "wifi_panel",
                success = true,
                executionStatus = ExecutionStatus.STARTED,
                message = "Opened Android Wi-Fi quick panel (Android restricts silent background Wi-Fi toggling), boss."
            )
        } else {
            NativeActionResult("wifi_panel", false, ExecutionStatus.UNSUPPORTED, "Wi-Fi settings unavailable.", "UNSUPPORTED")
        }
    }

    fun launchCamera(video: Boolean): NativeActionResult {
        if (!hasPerm(Manifest.permission.CAMERA)) {
            return NativeActionResult("camera", false, ExecutionStatus.FAILED, "Camera permission is required.", "PERMISSION_DENIED")
        }
        val action = if (video) MediaStore.ACTION_VIDEO_CAPTURE else MediaStore.ACTION_IMAGE_CAPTURE
        val intent = Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
        if (!video) {
            val dir = File(context.cacheDir, "camera").apply { mkdirs() }
            val outFile = File(dir, "dadus_capture_${System.currentTimeMillis()}.jpg")
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", outFile)
            intent.putExtra(MediaStore.EXTRA_OUTPUT, uri)
        }
        if (intent.resolveActivity(context.packageManager) == null) {
            return NativeActionResult("camera", false, ExecutionStatus.UNSUPPORTED, "No compatible Camera app resolved.", "UNSUPPORTED")
        }
        context.startActivity(intent)
        return NativeActionResult("camera", true, ExecutionStatus.STARTED, "Opened Camera for ${if (video) "video" else "photo"} capture, boss.")
    }

    fun searchRecentPhotos(): NativeActionResult {
        val perm = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) Manifest.permission.READ_MEDIA_IMAGES
        else Manifest.permission.READ_EXTERNAL_STORAGE
        if (!hasPerm(perm)) {
            return NativeActionResult("gallery", false, ExecutionStatus.FAILED, "Photos/Media permission is required.", "PERMISSION_DENIED")
        }
        val names = mutableListOf<String>()
        context.contentResolver.query(
            MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
            arrayOf(MediaStore.Images.Media.DISPLAY_NAME),
            null,
            null,
            "${MediaStore.Images.Media.DATE_ADDED} DESC"
        )?.use { c ->
            while (c.moveToNext() && names.size < 5) {
                c.getString(0)?.let { names.add(it) }
            }
        }
        return NativeActionResult(
            toolName = "gallery",
            success = true,
            executionStatus = ExecutionStatus.VERIFIED,
            message = if (names.isEmpty()) "No photos found in MediaStore, boss." else "Latest photos: ${names.joinToString(", ")}"
        )
    }

    fun setAlarm(hour: Int, minute: Int, label: String = "DADUS Alarm"): NativeActionResult {
        val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_HOUR, hour.coerceIn(0, 23))
            putExtra(AlarmClock.EXTRA_MINUTES, minute.coerceIn(0, 59))
            putExtra(AlarmClock.EXTRA_MESSAGE, label)
            putExtra(AlarmClock.EXTRA_SKIP_UI, false)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        if (intent.resolveActivity(context.packageManager) == null) {
            return NativeActionResult("set_alarm", false, ExecutionStatus.UNSUPPORTED, "No Clock app supports ACTION_SET_ALARM.", "UNSUPPORTED")
        }
        context.startActivity(intent)
        return NativeActionResult("set_alarm", true, ExecutionStatus.STARTED, "Setting alarm '$label' for %02d:%02d, boss.".format(hour, minute))
    }

    fun setTimer(seconds: Int, label: String = "DADUS Timer"): NativeActionResult {
        val intent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
            putExtra(AlarmClock.EXTRA_LENGTH, seconds.coerceAtLeast(1))
            putExtra(AlarmClock.EXTRA_MESSAGE, label)
            putExtra(AlarmClock.EXTRA_SKIP_UI, false)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        if (intent.resolveActivity(context.packageManager) == null) {
            return NativeActionResult("set_timer", false, ExecutionStatus.UNSUPPORTED, "No Clock app supports ACTION_SET_TIMER.", "UNSUPPORTED")
        }
        context.startActivity(intent)
        return NativeActionResult("set_timer", true, ExecutionStatus.STARTED, "Starting timer '$label' for $seconds seconds, boss.")
    }

    fun createLocalReminder(title: String, delayMinutes: Int): NativeActionResult {
        val triggerAt = System.currentTimeMillis() + delayMinutes.coerceAtLeast(1) * 60_000L
        val id = localDb.addReminder(title, triggerAt)
        val am = context.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val intent = Intent(context, LocalReminderReceiver::class.java).apply {
            putExtra("reminder_id", id)
            putExtra("reminder_title", title)
        }
        val pi = PendingIntent.getBroadcast(
            context,
            id.toInt(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pi)
        val timeFmt = SimpleDateFormat("hh:mm a", Locale.getDefault()).format(Date(triggerAt))
        localDb.addAudit("create_reminder", ExecutionStatus.VERIFIED, RoutingMode.OFFLINE_LOCAL, "Local reminder #$id at $timeFmt")
        return NativeActionResult("create_reminder", true, ExecutionStatus.VERIFIED, "Saved offline reminder '$title' for $timeFmt, boss.")
    }

    fun readTodayCalendar(): NativeActionResult {
        if (!hasPerm(Manifest.permission.READ_CALENDAR)) {
            return NativeActionResult("calendar", false, ExecutionStatus.FAILED, "READ_CALENDAR permission is required.", "PERMISSION_DENIED")
        }
        val start = Calendar.getInstance().apply { set(Calendar.HOUR_OF_DAY, 0); set(Calendar.MINUTE, 0) }.timeInMillis
        val end = start + 24L * 60L * 60L * 1000L
        val events = mutableListOf<String>()
        val builder = CalendarContract.Instances.CONTENT_URI.buildUpon()
        android.content.ContentUris.appendId(builder, start)
        android.content.ContentUris.appendId(builder, end)
        context.contentResolver.query(
            builder.build(),
            arrayOf(CalendarContract.Instances.TITLE, CalendarContract.Instances.BEGIN),
            null,
            null,
            "${CalendarContract.Instances.BEGIN} ASC"
        )?.use { c ->
            val fmt = SimpleDateFormat("hh:mm a", Locale.getDefault())
            while (c.moveToNext() && events.size < 8) {
                val title = c.getString(0) ?: "(Event)"
                val begin = fmt.format(Date(c.getLong(1)))
                events.add("$begin — $title")
            }
        }
        return NativeActionResult(
            "calendar",
            true,
            ExecutionStatus.VERIFIED,
            if (events.isEmpty()) "No calendar events remaining today, boss." else "Today's schedule:\n• " + events.joinToString("\n• ")
        )
    }

    fun createCalendarEvent(title: String, startInMinutes: Int = 60): NativeActionResult {
        if (!hasPerm(Manifest.permission.WRITE_CALENDAR) || !hasPerm(Manifest.permission.READ_CALENDAR)) {
            return NativeActionResult("calendar_create", false, ExecutionStatus.FAILED, "Calendar permissions required.", "PERMISSION_DENIED")
        }
        var calId = -1L
        context.contentResolver.query(
            CalendarContract.Calendars.CONTENT_URI,
            arrayOf(CalendarContract.Calendars._ID),
            "${CalendarContract.Calendars.VISIBLE} = 1",
            null,
            null
        )?.use { if (it.moveToFirst()) calId = it.getLong(0) }
        if (calId <= 0L) {
            return NativeActionResult("calendar_create", false, ExecutionStatus.FAILED, "No writable local/synced calendar found on device.")
        }
        val startMs = System.currentTimeMillis() + startInMinutes * 60_000L
        val values = ContentValues().apply {
            put(CalendarContract.Events.CALENDAR_ID, calId)
            put(CalendarContract.Events.TITLE, title)
            put(CalendarContract.Events.DTSTART, startMs)
            put(CalendarContract.Events.DTEND, startMs + 30 * 60_000L)
            put(CalendarContract.Events.EVENT_TIMEZONE, TimeZone.getDefault().id)
        }
        val inserted = context.contentResolver.insert(CalendarContract.Events.CONTENT_URI, values)
        return if (inserted != null) {
            NativeActionResult("calendar_create", true, ExecutionStatus.VERIFIED, "Created calendar event '$title', boss.")
        } else {
            NativeActionResult("calendar_create", false, ExecutionStatus.FAILED, "Calendar provider refused event creation.")
        }
    }

    @SuppressLint("MissingPermission")
    fun navigateOrLocation(destination: String?): NativeActionResult {
        if (!destination.isNullOrBlank()) {
            FinancialPolicyGuard.evaluateText(destination).let {
                if (it.blocked) return blockedFinancial("navigate", destination)
            }
            val uri = Uri.parse("google.navigation:q=${Uri.encode(destination)}")
            val mapIntent = Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            val fallback = Intent(Intent.ACTION_VIEW, Uri.parse("geo:0,0?q=${Uri.encode(destination)}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            val targetIntent = when {
                mapIntent.resolveActivity(context.packageManager) != null -> mapIntent
                fallback.resolveActivity(context.packageManager) != null -> fallback
                else -> return NativeActionResult("navigate", false, ExecutionStatus.UNSUPPORTED, "No maps/navigation app installed.", "UNSUPPORTED")
            }
            context.startActivity(targetIntent)
            return NativeActionResult("navigate", true, ExecutionStatus.STARTED, "Launching navigation to '$destination', boss.")
        }

        if (!hasPerm(Manifest.permission.ACCESS_FINE_LOCATION) && !hasPerm(Manifest.permission.ACCESS_COARSE_LOCATION)) {
            return NativeActionResult("location", false, ExecutionStatus.FAILED, "Location permission is required.", "PERMISSION_DENIED")
        }
        val lm = context.getSystemService(Context.LOCATION_SERVICE) as LocationManager
        val loc = listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
            .firstNotNullOfOrNull { p -> runCatching { lm.getLastKnownLocation(p) }.getOrNull() }
        return if (loc != null) {
            NativeActionResult(
                "location",
                true,
                ExecutionStatus.VERIFIED,
                "Current coordinates: ${"%.5f".format(loc.latitude)}, ${"%.5f".format(loc.longitude)} (accuracy ~${loc.accuracy.toInt()}m)."
            )
        } else {
            NativeActionResult("location", false, ExecutionStatus.FAILED, "No cached GPS/network fix available yet; ensure Location is turned on.", "NO_FIX")
        }
    }

    fun searchBrowser(queryOrUrl: String): NativeActionResult {
        FinancialPolicyGuard.evaluateText(queryOrUrl).let {
            if (it.blocked) return blockedFinancial("browser", queryOrUrl)
        }
        val intent = if (queryOrUrl.startsWith("http://") || queryOrUrl.startsWith("https://")) {
            Intent(Intent.ACTION_VIEW, Uri.parse(queryOrUrl))
        } else {
            Intent(Intent.ACTION_WEB_SEARCH).putExtra("query", queryOrUrl)
        }.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

        if (intent.resolveActivity(context.packageManager) == null) {
            return NativeActionResult("browser", false, ExecutionStatus.UNSUPPORTED, "No browser handler installed.", "UNSUPPORTED")
        }
        context.startActivity(intent)
        return NativeActionResult("browser", true, ExecutionStatus.STARTED, "Opened browser search for '$queryOrUrl', boss.")
    }

    fun readScreenContext(): NativeActionResult {
        val svc = DadusAccessibilityService.activeInstance
            ?: return NativeActionResult(
                toolName = "screen_context",
                success = false,
                executionStatus = ExecutionStatus.FAILED,
                message = "Boss, enable 'DADUS UI Context Helper' in Accessibility Settings to inspect non-financial screens.",
                error = "ACCESSIBILITY_DISABLED"
            )
        return svc.inspectSafeScreenSummary().fold(
            onSuccess = { NativeActionResult("screen_context", true, ExecutionStatus.VERIFIED, it) },
            onFailure = { ex ->
                val status = if (ex is SecurityException) ExecutionStatus.BLOCKED else ExecutionStatus.FAILED
                NativeActionResult("screen_context", false, status, ex.message ?: "Screen context denied.")
            }
        )
    }

    fun openWhatsAppOrMessage(contactQuery: String, message: String?): NativeActionResult {
        FinancialPolicyGuard.evaluateText("$contactQuery ${message.orEmpty()}").let {
            if (it.blocked) return blockedFinancial("message_app", contactQuery)
        }
        val matches = findContact(contactQuery)
        val digits = matches.firstOrNull()?.second?.replace(Regex("""[^\d+]"""), "").orEmpty()
        val uri = if (digits.length >= 7) {
            Uri.parse("https://wa.me/${digits.removePrefix("+")}?text=${Uri.encode(message.orEmpty())}")
        } else {
            return NativeActionResult("message_app", false, ExecutionStatus.FAILED, "Boss, couldn't find '$contactQuery' with a valid number in contacts.")
        }
        val intent = Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (intent.resolveActivity(context.packageManager) == null) {
            return NativeActionResult("message_app", false, ExecutionStatus.UNSUPPORTED, "No compatible messaging/browser app resolved.")
        }
        context.startActivity(intent)
        return NativeActionResult("message_app", true, ExecutionStatus.STARTED, "Opened chat draft with ${matches.first().first} (send must be confirmed in app), boss.")
    }
}
