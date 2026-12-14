package com.dadus.mobile.execution

enum class ExecutionStatus {
    REQUESTED,
    ACCEPTED,
    STARTED,
    EXECUTED,
    VERIFIED,
    FAILED,
    REQUIRES_CONFIRMATION,
    UNSUPPORTED,
    BLOCKED
}

enum class CapabilityState {
    GRANTED,
    DENIED,
    UNSUPPORTED
}

enum class RoutingMode {
    ONLINE_AGENT,
    OFFLINE_LOCAL
}

enum class VoiceState {
    IDLE,
    WAKE_LISTENING,
    LISTENING,
    THINKING,
    SPEAKING,
    ERROR
}

enum class ThemeMode {
    SYSTEM,
    LIGHT,
    DARK
}

data class CapabilityItem(
    val id: String,
    val title: String,
    val description: String,
    val state: CapabilityState,
    val detail: String,
    val permissionName: String? = null,
    val settingsAction: String? = null
)

data class DeviceTelemetry(
    val manufacturer: String,
    val brand: String,
    val model: String,
    val androidVersion: String,
    val sdkInt: Int,
    val displayId: String,
    val isOnePlusFamily: Boolean,
    val isDefaultAssistant: Boolean,
    val isAssistantRoleAvailable: Boolean,
    val isBatteryOptimizationIgnored: Boolean,
    val isNotificationListenerEnabled: Boolean,
    val isAccessibilityEnabled: Boolean,
    val batteryPercent: Int,
    val availableMemoryMb: Long,
    val isOnlineNetwork: Boolean
)

data class EmailPreview(
    val to: String,
    val cc: String = "",
    val bcc: String = "",
    val subject: String,
    val body: String,
    val threadId: String = ""
)

data class BackendStatus(
    val hubReachable: Boolean = false,
    val activeProvider: String = "unknown",
    val model: String = "",
    val llmReady: Boolean = false,
    val hasApiKey: Boolean = false,
    val ollamaDetected: Boolean = false,
    val gmailConnected: Boolean = false,
    val gmailTokenLocation: String = "data/credentials/gmail_token.json"
)

data class PendingConfirmation(
    val id: String,
    val source: String, // "local" | "backend"
    val toolName: String,
    val promptMessage: String,
    val arguments: Map<String, String> = emptyMap(),
    val emailPreview: EmailPreview? = null
)

data class NativeActionResult(
    val toolName: String,
    val success: Boolean,
    val executionStatus: ExecutionStatus,
    val message: String,
    val error: String? = null,
    val data: Map<String, String> = emptyMap(),
    val pendingConfirmation: PendingConfirmation? = null,
    val clarificationOptions: List<String> = emptyList(),
    val routeUsed: RoutingMode = RoutingMode.OFFLINE_LOCAL
)

data class ChatEntry(
    val id: Long = 0L,
    val role: String, // "user" | "assistant" | "system"
    val text: String,
    val executionStatus: ExecutionStatus = ExecutionStatus.EXECUTED,
    val routeMode: RoutingMode = RoutingMode.OFFLINE_LOCAL,
    val timestampMs: Long = System.currentTimeMillis(),
    val toolName: String? = null,
    val isRetryableError: Boolean = false
)

data class AuditActivityEntry(
    val id: Long = 0L,
    val action: String,
    val status: ExecutionStatus,
    val routeMode: RoutingMode,
    val detail: String,
    val timestampMs: Long = System.currentTimeMillis()
)

data class LocalMemoryEntry(
    val key: String,
    val value: String,
    val category: String = "preference",
    val updatedAtMs: Long = System.currentTimeMillis()
)

data class LocalReminderEntry(
    val id: Long = 0L,
    val title: String,
    val triggerAtMs: Long,
    val status: String = "pending"
)
