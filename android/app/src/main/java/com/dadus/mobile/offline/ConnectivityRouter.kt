package com.dadus.mobile.offline

import com.dadus.mobile.execution.DeviceTelemetry
import com.dadus.mobile.execution.ExecutionStatus
import com.dadus.mobile.execution.NativeActionResult
import com.dadus.mobile.execution.RoutingMode
import com.dadus.mobile.network.DadusHubClient
import com.dadus.mobile.security.FinancialPolicyGuard
import com.dadus.mobile.tools.AndroidCapabilityExecutor
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Explicit Online/Offline Intelligence Router.
 *
 * 1. FinancialPolicyGuard is checked first and cannot be bypassed online or offline.
 * 2. Phone-native hardware/device commands (call, SMS, apps, volume, brightness,
 *    Bluetooth/Wi-Fi panels, camera, gallery, alarms, timers, navigation, notifications,
 *    screen context) execute on-device via Android APIs regardless of network state.
 * 3. Conversational reasoning, Gmail emails/drafts/revisions/sends, memory, reminders,
 *    tasks, multi-step plans, and follow-ups route directly to the Python DadusAgent +
 *    configured LLM over authenticated /api/chat when online and paired, falling back to
 *    local deterministic handling only when offline or unpaired.
 */
class ConnectivityRouter(
    private val hubClient: DadusHubClient,
    private val executor: AndroidCapabilityExecutor,
    private val localDb: OfflineLocalDatabase
) {

    suspend fun routeAndExecute(
        rawQuery: String,
        telemetry: DeviceTelemetry,
        preferOfflineOnly: Boolean = false
    ): NativeActionResult {
        val guard = FinancialPolicyGuard.evaluateText(rawQuery)
        if (guard.blocked) {
            val reason = guard.reason ?: FinancialPolicyGuard.REFUSAL_MESSAGE
            localDb.addAudit("financial_policy", ExecutionStatus.BLOCKED, RoutingMode.OFFLINE_LOCAL, rawQuery)
            if (telemetry.isOnlineNetwork && !preferOfflineOnly) {
                hubClient.reportSanitizedAudit("financial_policy_guard", ExecutionStatus.BLOCKED, rawQuery)
            }
            return NativeActionResult(
                toolName = "financial_policy_guard",
                success = false,
                executionStatus = ExecutionStatus.BLOCKED,
                message = reason,
                error = "FINANCIAL_ACTION_PROHIBITED",
                routeUsed = RoutingMode.OFFLINE_LOCAL
            )
        }

        val parsed = OfflineCommandParser.parse(rawQuery)
        if (parsed is OfflineIntent.BlockedFinancial) {
            return NativeActionResult(
                "financial_policy_guard", false, ExecutionStatus.BLOCKED, parsed.reason, "FINANCIAL_ACTION_PROHIBITED"
            )
        }

        // Phone-hardware actions execute directly on Android whether online or offline
        if (isPhoneNativeIntent(parsed)) {
            val localResult = executeLocalIntent(parsed, telemetry, preferOfflineOnly)
            if (localResult != null) {
                if (telemetry.isOnlineNetwork && !preferOfflineOnly) {
                    hubClient.reportSanitizedAudit(localResult.toolName, localResult.executionStatus, rawQuery)
                }
                return localResult
            }
        }

        // Route intelligence, Gmail, reminders, memory, multi-step, and follow-ups to DadusAgent when online & paired
        if (!preferOfflineOnly && telemetry.isOnlineNetwork && hubClient.checkHealth()) {
            val cloudResult = hubClient.sendChat(rawQuery, telemetry)
            if (cloudResult.error != "DEVICE_NOT_PAIRED" && cloudResult.error != "NETWORK_ERROR") {
                localDb.addAudit(cloudResult.toolName, cloudResult.executionStatus, RoutingMode.ONLINE_AGENT, cloudResult.message)
                return cloudResult
            }
        }

        // Offline / unpaired deterministic fallback for remaining supported intents
        if (parsed !is OfflineIntent.Unknown) {
            val offlineResult = executeLocalIntent(parsed, telemetry, preferOfflineOnly)
            if (offlineResult != null) return offlineResult
        }

        val fallbackMsg = if (!telemetry.isOnlineNetwork) {
            "Offline mode active, boss: DADUS PC hub is unreachable. Local phone controls (calls, SMS, apps, volume, brightness, alarms, timers, offline reminders, camera, memory) remain ready; cloud LLM and Gmail require an online hub."
        } else {
            "DADUS PC hub is unpaired or unreachable, boss. Open Settings to check your Hub URL or pairing code, or tap Retry."
        }
        return NativeActionResult(
            toolName = "offline_fallback",
            success = false,
            executionStatus = ExecutionStatus.FAILED,
            message = fallbackMsg,
            error = "OFFLINE_OR_UNPAIRED_FOR_LLM",
            routeUsed = RoutingMode.OFFLINE_LOCAL
        )
    }

    private fun isPhoneNativeIntent(intent: OfflineIntent): Boolean = when (intent) {
        is OfflineIntent.OpenApp -> !intent.appName.contains("gmail", ignoreCase = true)
        is OfflineIntent.ListApps,
        is OfflineIntent.Call,
        is OfflineIntent.SendSms,
        is OfflineIntent.ReadSms,
        is OfflineIntent.ReadNotifications,
        is OfflineIntent.WhatsApp,
        is OfflineIntent.AddContact,
        is OfflineIntent.DeleteContact,
        is OfflineIntent.SetVolume,
        is OfflineIntent.SetBrightness,
        is OfflineIntent.ToggleBluetooth,
        is OfflineIntent.WifiPanel,
        is OfflineIntent.Camera,
        is OfflineIntent.RecentPhotos,
        is OfflineIntent.SetAlarm,
        is OfflineIntent.SetTimer,
        is OfflineIntent.Navigate,
        is OfflineIntent.ReadScreen,
        is OfflineIntent.DeviceStatus,
        is OfflineIntent.DirectReply,
        is OfflineIntent.CurrentTime,
        is OfflineIntent.UnsupportedAction -> true
        else -> false
    }

    private suspend fun executeLocalIntent(intent: OfflineIntent, t: DeviceTelemetry, preferOfflineOnly: Boolean = false): NativeActionResult? {
        return when (intent) {
            is OfflineIntent.BlockedFinancial -> NativeActionResult(
                "financial_policy_guard", false, ExecutionStatus.BLOCKED, intent.reason, "FINANCIAL_ACTION_PROHIBITED"
            )
            is OfflineIntent.DirectReply -> NativeActionResult("conversation", true, ExecutionStatus.EXECUTED, intent.text)
            is OfflineIntent.UnsupportedAction -> NativeActionResult(
                "unsupported_action",
                false,
                ExecutionStatus.UNSUPPORTED,
                intent.message,
                error = "ANDROID_RESTRICTED",
                routeUsed = RoutingMode.OFFLINE_LOCAL
            )
            is OfflineIntent.OpenApp -> executor.openApp(intent.appName)
            is OfflineIntent.ListApps -> executor.listInstalledApps()
            is OfflineIntent.Call -> executor.callContactOrNumber(intent.target)
            is OfflineIntent.SendSms -> executor.requestSendSms(intent.target, intent.body)
            is OfflineIntent.ReadSms -> executor.readRecentSms()
            is OfflineIntent.ReadNotifications -> executor.readNotifications()
            is OfflineIntent.WhatsApp -> executor.openWhatsAppOrMessage(intent.target, intent.body)
            is OfflineIntent.AddContact -> executor.addContact(intent.name, intent.phone)
            is OfflineIntent.DeleteContact -> executor.requestDeleteContact(intent.name)
            is OfflineIntent.SetVolume -> executor.setVolumePercent(intent.percent)
            is OfflineIntent.SetBrightness -> executor.setBrightnessPercent(intent.percent)
            is OfflineIntent.ToggleBluetooth -> executor.openBluetoothControls(intent.enable)
            is OfflineIntent.WifiPanel -> executor.openWifiPanel()
            is OfflineIntent.Camera -> executor.launchCamera(intent.video)
            is OfflineIntent.RecentPhotos -> executor.searchRecentPhotos()
            is OfflineIntent.SetAlarm -> executor.setAlarm(intent.hour, intent.minute, intent.label)
            is OfflineIntent.SetTimer -> executor.setTimer(intent.seconds, intent.label)
            is OfflineIntent.LocalReminder -> executor.createLocalReminder(intent.title, intent.delayMinutes)
            is OfflineIntent.ReadCalendar -> executor.readTodayCalendar()
            is OfflineIntent.CreateCalendarEvent -> executor.createCalendarEvent(intent.title)
            is OfflineIntent.Navigate -> executor.navigateOrLocation(intent.destination)
            is OfflineIntent.WebSearch -> executor.searchBrowser(intent.query)
            is OfflineIntent.ReadScreen -> executor.readScreenContext()
            is OfflineIntent.Remember -> {
                localDb.upsertMemory(intent.key, intent.value)
                val synced = if (t.isOnlineNetwork && !preferOfflineOnly) hubClient.saveMemory(intent.key, intent.value) else false
                if (!synced) {
                    localDb.enqueueSafeSync("memory_upsert", intent.key, intent.value)
                }
                val suffix = if (synced) "locally and synced to your PC hub, boss." else "locally (queued for hub sync when online), boss."
                NativeActionResult(
                    "store_memory",
                    true,
                    ExecutionStatus.VERIFIED,
                    "Remembered '${intent.key}' = '${intent.value}' $suffix",
                    routeUsed = RoutingMode.OFFLINE_LOCAL
                )
            }
            is OfflineIntent.RecallMemory -> {
                val matches = localDb.getMemories().filter {
                    it.key.contains(intent.query, ignoreCase = true) || it.value.contains(intent.query, ignoreCase = true)
                }
                if (matches.isNotEmpty()) {
                    NativeActionResult(
                        "recall_memory",
                        true,
                        ExecutionStatus.VERIFIED,
                        "From offline memory: ${matches.first().key} is ${matches.first().value}.",
                        routeUsed = RoutingMode.OFFLINE_LOCAL
                    )
                } else null
            }
            is OfflineIntent.CurrentTime -> {
                val now = SimpleDateFormat("hh:mm a 'on' EEEE, MMM d", Locale.getDefault()).format(Date())
                NativeActionResult("get_current_time", true, ExecutionStatus.VERIFIED, "Boss, it is $now.")
            }
            is OfflineIntent.DeviceStatus -> NativeActionResult(
                "device_status",
                true,
                ExecutionStatus.VERIFIED,
                "${t.manufacturer} ${t.model} (Android ${t.androidVersion}, API ${t.sdkInt}) — Battery: ${t.batteryPercent}%, Free RAM: ${t.availableMemoryMb} MB, Network: ${if (t.isOnlineNetwork) "Online" else "Offline"}."
            )
            is OfflineIntent.Unknown -> null
        }
    }
}
