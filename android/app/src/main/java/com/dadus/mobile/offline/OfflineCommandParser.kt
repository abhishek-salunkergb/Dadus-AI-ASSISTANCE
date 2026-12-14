package com.dadus.mobile.offline

import com.dadus.mobile.security.FinancialPolicyGuard
import java.util.Locale

sealed class OfflineIntent {
    data class BlockedFinancial(val reason: String) : OfflineIntent()
    data class OpenApp(val appName: String) : OfflineIntent()
    object ListApps : OfflineIntent()
    data class Call(val target: String) : OfflineIntent()
    data class SendSms(val target: String, val body: String) : OfflineIntent()
    object ReadSms : OfflineIntent()
    object ReadNotifications : OfflineIntent()
    data class WhatsApp(val target: String, val body: String?) : OfflineIntent()
    data class AddContact(val name: String, val phone: String) : OfflineIntent()
    data class DeleteContact(val name: String) : OfflineIntent()
    data class SetVolume(val percent: Int) : OfflineIntent()
    data class SetBrightness(val percent: Int) : OfflineIntent()
    data class ToggleBluetooth(val enable: Boolean) : OfflineIntent()
    object WifiPanel : OfflineIntent()
    data class Camera(val video: Boolean) : OfflineIntent()
    object RecentPhotos : OfflineIntent()
    data class SetAlarm(val hour: Int, val minute: Int, val label: String) : OfflineIntent()
    data class SetTimer(val seconds: Int, val label: String) : OfflineIntent()
    data class LocalReminder(val title: String, val delayMinutes: Int) : OfflineIntent()
    object ReadCalendar : OfflineIntent()
    data class CreateCalendarEvent(val title: String) : OfflineIntent()
    data class Navigate(val destination: String?) : OfflineIntent()
    data class WebSearch(val query: String) : OfflineIntent()
    object ReadScreen : OfflineIntent()
    data class Remember(val key: String, val value: String) : OfflineIntent()
    data class RecallMemory(val query: String) : OfflineIntent()
    object CurrentTime : OfflineIntent()
    object DeviceStatus : OfflineIntent()
    data class DirectReply(val text: String) : OfflineIntent()
    data class UnsupportedAction(val message: String) : OfflineIntent()
    object Unknown : OfflineIntent()
}

/**
 * Pure Kotlin deterministic command parser for offline phone control and fallback intelligence.
 * Never depends on Android framework classes so it runs directly in JVM unit tests.
 */
object OfflineCommandParser {

    fun parse(rawInput: String): OfflineIntent {
        val trimmed = rawInput.trim()
        val guard = FinancialPolicyGuard.evaluateText(trimmed)
        if (guard.blocked) {
            return OfflineIntent.BlockedFinancial(guard.reason ?: FinancialPolicyGuard.REFUSAL_MESSAGE)
        }

        val clean = stripWakePrefix(trimmed).trimEnd('.', '?', '!')
        val lower = clean.lowercase(Locale.ROOT)

        if (lower in setOf("", "hi", "hello", "hey", "are you there", "good morning", "good afternoon", "good evening")) {
            return OfflineIntent.DirectReply("Hello, boss. DADUS Mobile is ready.")
        }
        if (lower in setOf("thanks", "thank you", "thank you dadus", "thanks dadus")) {
            return OfflineIntent.DirectReply("You're welcome, boss.")
        }
        if (lower in setOf("open", "launch", "start")) {
            return OfflineIntent.DirectReply("Boss, which app would you like me to open?")
        }
        if (lower in setOf("call", "dial", "phone")) {
            return OfflineIntent.DirectReply("Boss, who would you like me to call?")
        }

        if (lower.contains("what is the time") || lower.contains("current time") || lower == "time" || lower == "what time is it" || lower.contains("today's date") || lower.contains("what is the date")) {
            return OfflineIntent.CurrentTime
        }
        if (lower.contains("battery") || lower.contains("phone status") || lower.contains("device status") || lower.contains("system status")) {
            return OfflineIntent.DeviceStatus
        }

        if (lower.contains("read screen") || lower.contains("what is on my screen") || lower.contains("screen context")) {
            return OfflineIntent.ReadScreen
        }
        if (lower.contains("read notifications") || lower.contains("my notifications") || lower.contains("check notifications")) {
            return OfflineIntent.ReadNotifications
        }
        if (lower.contains("read sms") || lower.contains("read messages") || lower.contains("recent sms") || lower.contains("check sms")) {
            return OfflineIntent.ReadSms
        }

        // Remember / Recall
        Regex("""remember\s+(?:that\s+)?(.+?)\s+(?:is|=|are)\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.Remember(it.groupValues[1].trim(), it.groupValues[2].trim())
        }
        Regex("""(?:what\s+is|recall|do\s+you\s+remember)\s+(?:my\s+)?(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            val q = it.groupValues[1].trim().trimEnd('?')
            if (!q.contains("time") && !q.contains("upi")) {
                return OfflineIntent.RecallMemory(q)
            }
        }

        // Contacts
        Regex("""(?:add|save|create)\s+contact\s+([a-zA-Z ]+?)\s+(?:number|phone)?\s*([+\d][\d\s\-]{6,})""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.AddContact(it.groupValues[1].trim(), it.groupValues[2].trim())
        }
        Regex("""(?:delete|remove)\s+contact\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.DeleteContact(it.groupValues[1].trim())
        }

        // SMS
        Regex("""send\s+(?:an?\s+)?sms\s+to\s+(.+?)\s+(?:saying|that|message)\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.SendSms(it.groupValues[1].trim(), it.groupValues[2].trim())
        }
        // WhatsApp / message
        Regex("""(?:whatsapp|message)\s+(.+?)\s+(?:saying|that)\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.WhatsApp(it.groupValues[1].trim(), it.groupValues[2].trim())
        }
        // Call
        Regex("""^(?:call|dial|phone)\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.Call(it.groupValues[1].trim())
        }

        // Settings
        Regex("""(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})\s*%?""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.SetVolume(it.groupValues[1].toIntOrNull() ?: 50)
        }
        Regex("""(?:set\s+)?brightness\s+(?:to\s+)?(\d{1,3})\s*%?""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.SetBrightness(it.groupValues[1].toIntOrNull() ?: 60)
        }
        if (lower.contains("bluetooth")) {
            return OfflineIntent.ToggleBluetooth(!lower.contains("off") && !lower.contains("disable"))
        }
        if (lower.contains("wi-fi") || lower.contains("wifi")) {
            return OfflineIntent.WifiPanel
        }

        // Camera & Gallery
        if (lower.contains("record video") || lower.contains("record a video")) {
            return OfflineIntent.Camera(video = true)
        }
        if (lower.contains("take a photo") || lower.contains("take photo") || lower.contains("open camera")) {
            return OfflineIntent.Camera(video = false)
        }
        if (lower.contains("recent photos") || lower.contains("show photos") || lower.contains("gallery")) {
            return OfflineIntent.RecentPhotos
        }

        // Alarms, Timers, Local Reminders, Calendar
        Regex("""set\s+(?:an?\s+)?alarm\s+(?:for|at)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?""", RegexOption.IGNORE_CASE).find(clean)?.let {
            var h = it.groupValues[1].toIntOrNull() ?: 7
            val m = it.groupValues[2].toIntOrNull() ?: 0
            val ampm = it.groupValues[3].lowercase(Locale.ROOT)
            if (ampm == "pm" && h < 12) h += 12
            if (ampm == "am" && h == 12) h = 0
            return OfflineIntent.SetAlarm(h, m, "DADUS Alarm")
        }
        Regex("""set\s+(?:a\s+)?timer\s+for\s+(\d+)\s*(minutes?|mins?|seconds?|secs?)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            val n = it.groupValues[1].toIntOrNull() ?: 1
            val unit = it.groupValues[2].lowercase(Locale.ROOT)
            val secs = if (unit.startsWith("min")) n * 60 else n
            return OfflineIntent.SetTimer(secs, "DADUS Timer")
        }
        Regex("""remind\s+me\s+to\s+(.+?)\s+in\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            val title = it.groupValues[1].trim()
            val n = it.groupValues[2].toIntOrNull() ?: 5
            val unit = it.groupValues[3].lowercase(Locale.ROOT)
            val mins = if (unit.startsWith("h")) n * 60 else n
            return OfflineIntent.LocalReminder(title, mins)
        }
        if (lower.contains("calendar") || lower.contains("schedule")) {
            Regex("""(?:create|add)\s+(?:a\s+)?calendar\s+event\s+(?:for|called)?\s*(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
                return OfflineIntent.CreateCalendarEvent(it.groupValues[1].trim())
            }
            return OfflineIntent.ReadCalendar
        }

        // Navigation & Location
        Regex("""navigate\s+to\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.Navigate(it.groupValues[1].trim())
        }
        if (lower.contains("where am i") || lower.contains("my location") || lower.contains("gps")) {
            return OfflineIntent.Navigate(null)
        }

        // Search & Apps
        Regex("""search\s+(?:web|google|the web)?\s*(?:for\s+)?(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.WebSearch(it.groupValues[1].trim())
        }
        if (lower.contains("list apps") || lower.contains("installed apps")) {
            return OfflineIntent.ListApps
        }
        Regex("""^(?:close|quit|force stop|kill)\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            val targetApp = it.groupValues[1].trim()
            return OfflineIntent.UnsupportedAction(
                "Android restricts assistant apps from force-closing other apps ('$targetApp') without special OS privileges. Please close it from the Recents screen."
            )
        }
        Regex("""^(?:open|launch|start)\s+(.+)""", RegexOption.IGNORE_CASE).find(clean)?.let {
            return OfflineIntent.OpenApp(it.groupValues[1].trim())
        }

        return OfflineIntent.Unknown
    }

    /**
     * Negation-first word-boundary confirmation classifier matching Python DadusAgent rules.
     * Returns false for rejection, true for concise confirmation, or null when unrelated.
     */
    fun classifyConfirmationReply(rawText: String): Boolean? {
        val lower = rawText.trim().lowercase(Locale.ROOT)
        if (lower.isEmpty()) return null
        val negRegex = Regex(
            """\b(?:no|nope|nah|cancel|stop|nevermind|never mind|abort|reject|decline|deny|refuse|negative|forget\s+it|don't|dont|do not|cannot|can't|cant|won't|wont|not now|skip)\b""",
            RegexOption.IGNORE_CASE
        )
        if (negRegex.containsMatchIn(lower)) return false

        val affRegex = Regex(
            """^\s*(?:yes|yeah|yep|yup|confirm|confirmed|proceed|sure|go ahead|do it|continue|okay|ok|approve|approved)(?:[,\s]+(?:yes|confirm|confirmed|proceed|sure|go ahead|do it|continue|okay|ok|please|boss|dadus|now))*\s*[.!]?\s*$""",
            RegexOption.IGNORE_CASE
        )
        if (affRegex.matches(lower)) return true
        return null
    }

    private fun stripWakePrefix(text: String): String {
        val prefixes = listOf("hey dadus", "ok dadus", "hi dadus", "dadus")
        val lower = text.lowercase(Locale.ROOT)
        for (p in prefixes) {
            if (lower.startsWith(p)) {
                return text.substring(p.length).trimStart(',', ' ').trim()
            }
        }
        return text
    }
}
