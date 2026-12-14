package com.dadus.mobile

import android.app.Application
import android.content.Context
import android.content.Intent
import android.os.Build
import com.dadus.mobile.execution.AuditActivityEntry
import com.dadus.mobile.execution.BackendStatus
import com.dadus.mobile.execution.CapabilityItem
import com.dadus.mobile.execution.ChatEntry
import com.dadus.mobile.execution.DeviceTelemetry
import com.dadus.mobile.execution.ExecutionStatus
import com.dadus.mobile.execution.LocalMemoryEntry
import com.dadus.mobile.execution.NativeActionResult
import com.dadus.mobile.execution.PendingConfirmation
import com.dadus.mobile.execution.RoutingMode
import com.dadus.mobile.execution.ThemeMode
import com.dadus.mobile.execution.VoiceState
import com.dadus.mobile.network.DadusHubClient
import com.dadus.mobile.offline.ConnectivityRouter
import com.dadus.mobile.offline.OfflineCommandParser
import com.dadus.mobile.offline.OfflineLocalDatabase
import com.dadus.mobile.reliability.OnePlusReliabilityManager
import com.dadus.mobile.security.FinancialPolicyGuard
import com.dadus.mobile.security.SecureStorage
import com.dadus.mobile.tools.AndroidCapabilityExecutor
import com.dadus.mobile.tools.AndroidCapabilityInspector
import com.dadus.mobile.voice.DadusAssistantForegroundService
import com.dadus.mobile.voice.SpeechAndTtsManager
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class DadusUiState(
    val telemetry: DeviceTelemetry,
    val capabilities: List<CapabilityItem> = emptyList(),
    val checklist: OnePlusReliabilityManager.ReliabilityChecklist = OnePlusReliabilityManager.ReliabilityChecklist(emptyList()),
    val backendStatus: BackendStatus = BackendStatus(),
    val voiceState: VoiceState = VoiceState.IDLE,
    val livePartialTranscript: String = "",
    val hubReachable: Boolean = false,
    val isPaired: Boolean = false,
    val pairedDeviceId: String? = null,
    val hubUrl: String = SecureStorage.DEFAULT_HUB_URL,
    val sessionId: String = "",
    val wakeWordEnabled: Boolean = false,
    val fgsRunning: Boolean = false,
    val fgsDetail: String = "",
    val forceOfflineMode: Boolean = false,
    val ttsMuted: Boolean = false,
    val isThinking: Boolean = false,
    val themeMode: ThemeMode = ThemeMode.SYSTEM,
    val chatHistory: List<ChatEntry> = emptyList(),
    val memories: List<LocalMemoryEntry> = emptyList(),
    val audits: List<AuditActivityEntry> = emptyList(),
    val pendingConfirmation: PendingConfirmation? = null,
    val clarificationOptions: List<String> = emptyList(),
    val lastFailedQuery: String? = null,
    val statusBanner: String? = null,
    val lastRouteUsed: RoutingMode = RoutingMode.OFFLINE_LOCAL
)

class DadusCoordinator(private val appContext: Context) {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    val storage = SecureStorage(appContext)
    val localDb = OfflineLocalDatabase(appContext)
    val hubClient = DadusHubClient(storage)
    val executor = AndroidCapabilityExecutor(appContext, localDb)
    val router = ConnectivityRouter(hubClient, executor, localDb)

    private val _uiState = MutableStateFlow(
        DadusUiState(
            telemetry = AndroidCapabilityInspector.collectTelemetry(appContext),
            hubUrl = storage.getHubUrl(),
            sessionId = storage.getOrCreateSessionId(),
            isPaired = storage.isPaired(),
            pairedDeviceId = storage.getDeviceId(),
            wakeWordEnabled = storage.isWakeWordEnabled(),
            ttsMuted = storage.isTtsMuted(),
            themeMode = runCatching { ThemeMode.valueOf(storage.getThemeMode()) }.getOrDefault(ThemeMode.SYSTEM),
            fgsRunning = DadusAssistantForegroundService.isRunning,
            fgsDetail = DadusAssistantForegroundService.lastHealthDetail,
            chatHistory = localDb.getChatHistory(),
            memories = localDb.getMemories(),
            audits = localDb.getAudits()
        )
    )
    val uiState: StateFlow<DadusUiState> = _uiState.asStateFlow()

    private val speechManager = SpeechAndTtsManager(
        context = appContext,
        onStateChanged = { st -> _uiState.update { it.copy(voiceState = st) } },
        onPartialTranscript = { p -> _uiState.update { it.copy(livePartialTranscript = p) } },
        onFinalTranscript = { text ->
            _uiState.update { it.copy(livePartialTranscript = "") }
            handleSpokenTranscript(text)
        },
        onErrorMessage = { err -> _uiState.update { it.copy(statusBanner = err) } }
    )

    private fun handleSpokenTranscript(transcript: String) {
        if (_uiState.value.voiceState == VoiceState.WAKE_LISTENING) {
            val lower = transcript.lowercase()
            if (!lower.contains("dadus")) {
                return
            }
            val stripped = transcript.replace(Regex("""^(?:hey|ok|hi)?\s*dadus[,\s]*""", RegexOption.IGNORE_CASE), "").trim()
            if (stripped.isEmpty()) {
                if (!_uiState.value.ttsMuted) speechManager.speak("Yes, boss?")
                startPushToTalk()
                return
            }
            submitCommand(stripped)
            return
        }
        submitCommand(transcript)
    }

    fun refreshDiagnostics() {
        val t = AndroidCapabilityInspector.collectTelemetry(appContext)
        val caps = AndroidCapabilityInspector.buildCapabilityMatrix(appContext)
        val fgs = DadusAssistantForegroundService.isRunning
        val checklist = OnePlusReliabilityManager.evaluateChecklist(t, fgs)
        _uiState.update {
            it.copy(
                telemetry = t,
                capabilities = caps,
                checklist = checklist,
                isPaired = storage.isPaired(),
                pairedDeviceId = storage.getDeviceId(),
                hubUrl = storage.getHubUrl(),
                sessionId = storage.getOrCreateSessionId(),
                fgsRunning = fgs,
                fgsDetail = DadusAssistantForegroundService.lastHealthDetail,
                chatHistory = localDb.getChatHistory(),
                memories = localDb.getMemories(),
                audits = localDb.getAudits()
            )
        }
        scope.launch {
            val bStatus = if (t.isOnlineNetwork && !_uiState.value.forceOfflineMode) {
                hubClient.fetchBackendStatus()
            } else {
                BackendStatus(hubReachable = false)
            }
            _uiState.update { it.copy(hubReachable = bStatus.hubReachable, backendStatus = bStatus) }
            if (bStatus.hubReachable && storage.isPaired()) {
                val queued = localDb.getPendingSafeSync()
                queued.forEach { item ->
                    if (item.actionType == "memory_upsert" && hubClient.saveMemory(item.key, item.value)) {
                        localDb.markSafeSyncDone(item.id)
                    }
                }
                val remoteMems = hubClient.fetchMemories()
                remoteMems.forEach { localDb.upsertMemory(it.key, it.value, it.category) }
                _uiState.update { it.copy(memories = localDb.getMemories()) }
            }
        }
    }

    fun startPushToTalk(): Boolean {
        speechManager.stopSpeaking()
        val t = AndroidCapabilityInspector.collectTelemetry(appContext)
        return speechManager.startListening(preferOffline = !t.isOnlineNetwork || _uiState.value.forceOfflineMode, isWakeMode = false)
    }

    fun startWakeListeningPass(): Boolean {
        if (_uiState.value.voiceState == VoiceState.LISTENING || _uiState.value.voiceState == VoiceState.THINKING) {
            return false
        }
        val t = AndroidCapabilityInspector.collectTelemetry(appContext)
        return speechManager.startListening(preferOffline = !t.isOnlineNetwork || _uiState.value.forceOfflineMode, isWakeMode = true)
    }

    fun stopVoiceInput() {
        speechManager.stopListening()
        speechManager.stopSpeaking()
    }

    fun stopSpeakingOnly() {
        speechManager.stopSpeaking()
    }

    fun toggleWakeWordService(enable: Boolean) {
        storage.setWakeWordEnabled(enable)
        val intent = Intent(appContext, DadusAssistantForegroundService::class.java)
        if (enable) {
            runCatching {
                appContext.startForegroundService(intent)
            }.onFailure { ex ->
                _uiState.update { it.copy(statusBanner = "Could not start microphone service: ${ex.message}") }
            }
        } else {
            intent.action = DadusAssistantForegroundService.ACTION_STOP
            runCatching { appContext.startService(intent) }
        }
        _uiState.update { it.copy(wakeWordEnabled = enable) }
        refreshDiagnostics()
    }

    fun setForceOffline(offline: Boolean) {
        _uiState.update { it.copy(forceOfflineMode = offline) }
        refreshDiagnostics()
    }

    fun setThemeMode(mode: ThemeMode) {
        storage.setThemeMode(mode.name)
        _uiState.update { it.copy(themeMode = mode) }
    }

    fun toggleMuteTts() {
        val next = !_uiState.value.ttsMuted
        storage.setTtsMuted(next)
        if (next) speechManager.stopSpeaking()
        _uiState.update { it.copy(ttsMuted = next) }
    }

    fun startNewSession() {
        val nextSid = storage.rotateSessionId()
        _uiState.update {
            it.copy(
                sessionId = nextSid,
                pendingConfirmation = null,
                clarificationOptions = emptyList(),
                lastFailedQuery = null,
                statusBanner = "Started new assistant conversation session."
            )
        }
    }

    fun dismissBanner() {
        _uiState.update { it.copy(statusBanner = null) }
    }

    fun retryLastCommand() {
        val failed = _uiState.value.lastFailedQuery ?: return
        submitCommand(failed)
    }

    fun submitCommand(rawInput: String) {
        val text = rawInput.trim()
        if (text.isEmpty()) return

        // Check active local/backend confirmation BEFORE forwarding text to avoid cross-context leakage
        val activePending = _uiState.value.pendingConfirmation
        if (activePending != null) {
            val replyDecision = OfflineCommandParser.classifyConfirmationReply(text)
            if (replyDecision != null) {
                localDb.addChatMessage(
                    ChatEntry(role = "user", text = text, executionStatus = ExecutionStatus.REQUESTED)
                )
                resolveConfirmation(replyDecision)
                return
            }
            if (activePending.source == "local") {
                // Unrelated new command discards stale unconfirmed local prompt without executing it
                _uiState.update { it.copy(pendingConfirmation = null) }
            }
        }

        localDb.addChatMessage(
            ChatEntry(role = "user", text = text, executionStatus = ExecutionStatus.REQUESTED)
        )
        _uiState.update {
            it.copy(
                chatHistory = localDb.getChatHistory(),
                voiceState = VoiceState.THINKING,
                isThinking = true,
                clarificationOptions = emptyList(),
                lastFailedQuery = null,
                statusBanner = null
            )
        }

        scope.launch {
            val t = AndroidCapabilityInspector.collectTelemetry(appContext)
            val result = router.routeAndExecute(text, t, preferOfflineOnly = _uiState.value.forceOfflineMode)
            val retryable = !result.success && result.error in setOf("NETWORK_ERROR", "OFFLINE_OR_UNPAIRED_FOR_LLM")
            localDb.addChatMessage(
                ChatEntry(
                    role = "assistant",
                    text = result.message,
                    executionStatus = result.executionStatus,
                    routeMode = result.routeUsed
                )
            )
            _uiState.update {
                it.copy(
                    chatHistory = localDb.getChatHistory(),
                    audits = localDb.getAudits(),
                    memories = localDb.getMemories(),
                    pendingConfirmation = result.pendingConfirmation,
                    clarificationOptions = result.clarificationOptions,
                    lastFailedQuery = if (retryable) text else null,
                    lastRouteUsed = result.routeUsed,
                    isThinking = false,
                    voiceState = VoiceState.IDLE
                )
            }
            if (!_uiState.value.ttsMuted && result.message.length <= 280) {
                speechManager.speak(result.message)
            }
        }
    }

    fun resolveConfirmation(approved: Boolean) {
        val pending = _uiState.value.pendingConfirmation ?: return
        _uiState.update { it.copy(pendingConfirmation = null, clarificationOptions = emptyList(), isThinking = true) }
        scope.launch {
            val result = if (!approved) {
                if (pending.source == "backend") {
                    hubClient.resolveConfirmation(pending.id, false)
                } else {
                    NativeActionResult(pending.toolName, false, ExecutionStatus.FAILED, "Cancelled, boss.")
                }
            } else if (pending.source == "backend") {
                hubClient.resolveConfirmation(pending.id, true)
            } else {
                executor.executeConfirmedAction(pending)
            }
            localDb.addAudit(pending.toolName, result.executionStatus, result.routeUsed, result.message)
            localDb.addChatMessage(
                ChatEntry(role = "assistant", text = result.message, executionStatus = result.executionStatus, routeMode = result.routeUsed)
            )
            _uiState.update {
                it.copy(
                    chatHistory = localDb.getChatHistory(),
                    audits = localDb.getAudits(),
                    isThinking = false,
                    voiceState = VoiceState.IDLE
                )
            }
            if (!_uiState.value.ttsMuted) speechManager.speak(result.message)
        }
    }

    fun updateHubAndPair(hubUrl: String, pairingCode: String) {
        storage.saveHubUrl(hubUrl)
        scope.launch {
            val t = AndroidCapabilityInspector.collectTelemetry(appContext)
            val deviceLabel = "${t.manufacturer} ${t.model}".trim()
            val res = hubClient.enrollWithPairingCode(pairingCode, deviceLabel)
            res.fold(
                onSuccess = { (devId, role) ->
                    localDb.addAudit("device_pairing", ExecutionStatus.VERIFIED, RoutingMode.ONLINE_AGENT, "Paired as $devId ($role)")
                    _uiState.update {
                        it.copy(
                            statusBanner = "Paired with DADUS Hub as $devId ($role).",
                            isPaired = true,
                            pairedDeviceId = devId,
                            hubUrl = storage.getHubUrl()
                        )
                    }
                    refreshDiagnostics()
                },
                onFailure = { ex ->
                    _uiState.update { it.copy(statusBanner = "Pairing failed: ${ex.message}") }
                }
            )
        }
    }

    fun unpairDevice() {
        storage.clearDeviceCredentials()
        _uiState.update {
            it.copy(
                isPaired = false,
                pairedDeviceId = null,
                backendStatus = BackendStatus(hubReachable = it.hubReachable),
                statusBanner = "Device credentials cleared."
            )
        }
        refreshDiagnostics()
    }

    fun addMemory(key: String, value: String) {
        if (key.isBlank() || value.isBlank()) return
        val guard = FinancialPolicyGuard.evaluateText("$key $value")
        if (guard.blocked) {
            _uiState.update { it.copy(statusBanner = FinancialPolicyGuard.REFUSAL_MESSAGE) }
            return
        }
        localDb.upsertMemory(key, value)
        scope.launch {
            val synced = if (_uiState.value.hubReachable && storage.isPaired()) {
                hubClient.saveMemory(key, value)
            } else {
                false
            }
            if (!synced) {
                localDb.enqueueSafeSync("memory_upsert", key, value)
            }
        }
        _uiState.update { it.copy(memories = localDb.getMemories()) }
    }

    fun deleteMemory(key: String) {
        localDb.deleteMemory(key)
        _uiState.update { it.copy(memories = localDb.getMemories()) }
    }
}

class DadusApplication : Application() {
    lateinit var coordinator: DadusCoordinator
        private set

    override fun onCreate() {
        super.onCreate()
        coordinator = DadusCoordinator(this)
    }
}
