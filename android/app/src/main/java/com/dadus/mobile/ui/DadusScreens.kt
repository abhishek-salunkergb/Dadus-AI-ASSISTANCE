package com.dadus.mobile.ui

import android.app.role.RoleManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Call
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Delete
import androidx.compose.material.icons.rounded.Email
import androidx.compose.material.icons.rounded.Home
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Send
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import com.dadus.mobile.DadusCoordinator
import com.dadus.mobile.DadusUiState
import com.dadus.mobile.execution.CapabilityState
import com.dadus.mobile.execution.ExecutionStatus
import com.dadus.mobile.execution.ThemeMode
import com.dadus.mobile.execution.VoiceState

@Composable
fun DadusMobileApp(coordinator: DadusCoordinator) {
    val state by coordinator.uiState.collectAsState()
    var selectedTab by rememberSaveable { mutableIntStateOf(0) }
    val ctx = LocalContext.current

    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        coordinator.refreshDiagnostics()
    }
    val roleLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) {
        coordinator.refreshDiagnostics()
    }

    DadusTheme(themeMode = state.themeMode) {
        Scaffold(
            contentWindowInsets = WindowInsets.safeDrawing,
            bottomBar = {
                NavigationBar {
                    NavigationBarItem(
                        selected = selectedTab == 0,
                        onClick = { selectedTab = 0; coordinator.refreshDiagnostics() },
                        icon = { Icon(Icons.Rounded.Home, contentDescription = "Home") },
                        label = { Text("Home", maxLines = 1, softWrap = false) }
                    )
                    NavigationBarItem(
                        selected = selectedTab == 1,
                        onClick = { selectedTab = 1; coordinator.refreshDiagnostics() },
                        icon = { Icon(Icons.Rounded.Email, contentDescription = "Chat") },
                        label = { Text("Chat", maxLines = 1, softWrap = false) }
                    )
                    NavigationBarItem(
                        selected = selectedTab == 2,
                        onClick = { selectedTab = 2; coordinator.refreshDiagnostics() },
                        icon = { Icon(Icons.Rounded.PlayArrow, contentDescription = "Voice") },
                        label = { Text("Voice", maxLines = 1, softWrap = false) }
                    )
                    NavigationBarItem(
                        selected = selectedTab == 3,
                        onClick = { selectedTab = 3; coordinator.refreshDiagnostics() },
                        icon = { Icon(Icons.Rounded.Settings, contentDescription = "Settings") },
                        label = { Text("Settings", maxLines = 1, softWrap = false) }
                    )
                }
            }
        ) { innerPadding ->
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(innerPadding)
                    .imePadding()
                    .padding(horizontal = 16.dp)
            ) {
                TopStatusHeader(state)

                state.statusBanner?.let { banner ->
                    Card(
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(bottom = 8.dp)
                    ) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 12.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Text(
                                text = banner,
                                style = MaterialTheme.typography.bodySmall,
                                modifier = Modifier.weight(1f)
                            )
                            IconButton(onClick = { coordinator.dismissBanner() }, modifier = Modifier.size(28.dp)) {
                                Icon(Icons.Rounded.Close, contentDescription = "Dismiss", modifier = Modifier.size(16.dp))
                            }
                        }
                    }
                }

                when (selectedTab) {
                    0 -> HomeAssistantScreen(
                        state = state,
                        onSpeakClick = {
                            coordinator.startPushToTalk()
                            selectedTab = 2
                        },
                        onQuickSend = { cmd ->
                            coordinator.submitCommand(cmd)
                            selectedTab = 1
                        },
                        onOpenSettings = { selectedTab = 3 }
                    )
                    1 -> ChatAssistantScreen(
                        state = state,
                        coordinator = coordinator
                    )
                    2 -> VoiceAssistantScreen(
                        state = state,
                        coordinator = coordinator,
                        onRequestMicPermission = { permLauncher.launch(arrayOf(android.Manifest.permission.RECORD_AUDIO)) }
                    )
                    3 -> SettingsDashboardScreen(
                        state = state,
                        coordinator = coordinator,
                        onRequestPermission = { perm -> permLauncher.launch(arrayOf(perm)) },
                        onRequestAssistantRole = { requestAssistantRole(ctx, roleLauncher::launch) },
                        onOpenSettings = { action -> openSettingsAction(ctx, action) }
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun HomeAssistantScreen(
    state: DadusUiState,
    onSpeakClick: () -> Unit,
    onQuickSend: (String) -> Unit,
    onOpenSettings: () -> Unit
) {
    var quickInput by remember { mutableStateOf("") }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        // Hero Assistant Status Card
        Card(
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            shape = RoundedCornerShape(16.dp),
            modifier = Modifier.fillMaxWidth()
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(16.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                VoiceOrb(voiceState = state.voiceState, size = 92.dp)
                Text(
                    text = if (state.hubReachable && state.isPaired) {
                        "Connected to DADUS Agent (${state.backendStatus.model.ifBlank { "ready" }})"
                    } else {
                        "Local Mobile Engine Ready (Pair Hub in Settings for Full AI + Gmail)"
                    },
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    Button(
                        onClick = onSpeakClick,
                        modifier = Modifier.weight(1f)
                    ) {
                        Icon(Icons.Rounded.PlayArrow, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Speak to DADUS", maxLines = 1, softWrap = false)
                    }
                    OutlinedButton(onClick = onOpenSettings) {
                        Icon(Icons.Rounded.Settings, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Setup", maxLines = 1, softWrap = false)
                    }
                }
            }
        }

        // Hub / AI / Gmail Summary Card
        Card(
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            shape = RoundedCornerShape(16.dp),
            modifier = Modifier.fillMaxWidth()
        ) {
            Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("System Overview", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                OverviewRow(
                    label = "PC Backend Hub",
                    value = if (state.hubReachable) "Reachable (${state.hubUrl})" else "Offline / Unreachable",
                    ok = state.hubReachable
                )
                OverviewRow(
                    label = "LLM Brain",
                    value = if (state.backendStatus.llmReady) "${state.backendStatus.activeProvider}: ${state.backendStatus.model}" else "Local Deterministic Only",
                    ok = state.backendStatus.llmReady
                )
                OverviewRow(
                    label = "Gmail OAuth",
                    value = if (state.backendStatus.gmailConnected) "Connected" else "Not configured on PC host",
                    ok = state.backendStatus.gmailConnected
                )
                OverviewRow(
                    label = "Financial Policy",
                    value = "Payments & PINs permanently blocked",
                    ok = true
                )
            }
        }

        // Quick Text Prompt Bar
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            OutlinedTextField(
                value = quickInput,
                onValueChange = { quickInput = it },
                placeholder = { Text("Ask DADUS anything...") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                keyboardActions = KeyboardActions(onSend = {
                    if (quickInput.isNotBlank()) {
                        val q = quickInput
                        quickInput = ""
                        onQuickSend(q)
                    }
                }),
                modifier = Modifier.weight(1f)
            )
            Button(
                onClick = {
                    if (quickInput.isNotBlank()) {
                        val q = quickInput
                        quickInput = ""
                        onQuickSend(q)
                    }
                },
                contentPadding = PaddingValues(horizontal = 16.dp, vertical = 14.dp)
            ) {
                Icon(Icons.Rounded.Send, contentDescription = "Send")
            }
        }

        // Starter Commands
        Text("Quick Prompts", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            listOf(
                "Find the latest email from HR" to "Find the latest email from HR.",
                "Remind me tomorrow to follow up" to "Remind me tomorrow to follow up.",
                "Morning briefing" to "Give me my daily briefing",
                "Phone status" to "device status",
                "Open Wi-Fi" to "open wifi"
            ).forEach { (label, prompt) ->
                AssistChip(onClick = { onQuickSend(prompt) }, label = { Text(label) })
            }
        }
        Spacer(Modifier.height(8.dp))
    }
}

@Composable
private fun OverviewRow(label: String, value: String, ok: Boolean) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Spacer(Modifier.width(12.dp))
        Text(
            text = value,
            style = MaterialTheme.typography.bodySmall,
            fontWeight = FontWeight.SemiBold,
            color = if (ok) Color(0xFF16A34A) else Color(0xFFF59E0B),
            maxLines = 1,
            modifier = Modifier.weight(1f, fill = false)
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ChatAssistantScreen(
    state: DadusUiState,
    coordinator: DadusCoordinator
) {
    var inputText by remember { mutableStateOf("") }
    val listState = rememberLazyListState()

    LaunchedEffect(state.chatHistory.size, state.isThinking) {
        if (state.chatHistory.isNotEmpty()) {
            listState.animateScrollToItem(state.chatHistory.size - 1)
        }
    }

    Column(modifier = Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = "Session: ${state.sessionId}",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
            TextButton(onClick = { coordinator.startNewSession() }) {
                Icon(Icons.Rounded.Add, contentDescription = null, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
                Text("New Chat", maxLines = 1, softWrap = false)
            }
        }

        state.pendingConfirmation?.let { conf ->
            ConfirmationApprovalCard(
                confirmation = conf,
                onApprove = { coordinator.resolveConfirmation(true) },
                onReject = { coordinator.resolveConfirmation(false) }
            )
            Spacer(Modifier.height(8.dp))
        }

        LazyColumn(
            state = listState,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            contentPadding = PaddingValues(vertical = 8.dp)
        ) {
            if (state.chatHistory.isEmpty()) {
                item {
                    Card(
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Text(
                            text = "Start a conversation with DADUS, boss. Online messages route to DadusAgent; phone actions run natively.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(14.dp)
                        )
                    }
                }
            }
            items(state.chatHistory) { msg ->
                val isLatest = msg == state.chatHistory.lastOrNull()
                ChatMessageBubble(
                    entry = msg,
                    showRetry = isLatest && state.lastFailedQuery != null,
                    onRetry = { coordinator.retryLastCommand() }
                )
            }
        }

        if (state.clarificationOptions.isNotEmpty()) {
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
                modifier = Modifier.padding(vertical = 4.dp)
            ) {
                state.clarificationOptions.forEach { option ->
                    AssistChip(onClick = { coordinator.submitCommand(option) }, label = { Text(option) })
                }
            }
        }

        if (state.isThinking) {
            LinearProgressIndicator(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp))
            Text(
                text = "DADUS is thinking...",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.primary
            )
        }

        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 6.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            OutlinedTextField(
                value = inputText,
                onValueChange = { inputText = it },
                placeholder = { Text("Message DADUS...") },
                maxLines = 4,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                keyboardActions = KeyboardActions(onSend = {
                    if (inputText.isNotBlank()) {
                        val q = inputText
                        inputText = ""
                        coordinator.submitCommand(q)
                    }
                }),
                modifier = Modifier.weight(1f)
            )
            Button(
                onClick = {
                    if (inputText.isNotBlank()) {
                        val q = inputText
                        inputText = ""
                        coordinator.submitCommand(q)
                    }
                },
                enabled = !state.isThinking && inputText.isNotBlank(),
                contentPadding = PaddingValues(horizontal = 16.dp, vertical = 14.dp)
            ) {
                Icon(Icons.Rounded.Send, contentDescription = "Send")
            }
        }
    }
}

@Composable
private fun VoiceAssistantScreen(
    state: DadusUiState,
    coordinator: DadusCoordinator,
    onRequestMicPermission: () -> Unit
) {
    val micPerm = state.capabilities.firstOrNull { it.id == "microphone" }
    val micGranted = micPerm?.state == CapabilityState.GRANTED

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState()),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(16.dp)
    ) {
        Spacer(Modifier.height(8.dp))
        VoiceOrb(voiceState = state.voiceState, size = 148.dp)

        val stateDescription = when (state.voiceState) {
            VoiceState.IDLE -> "Tap Speak below to give a voice command."
            VoiceState.WAKE_LISTENING -> "Foreground wake-word service active ('Hey Dadus')."
            VoiceState.LISTENING -> "Listening to your microphone..."
            VoiceState.THINKING -> "Processing with DADUS..."
            VoiceState.SPEAKING -> "Speaking response..."
            VoiceState.ERROR -> state.statusBanner ?: "Microphone error encountered."
        }
        Text(
            text = stateDescription,
            style = MaterialTheme.typography.bodyLarge,
            fontWeight = FontWeight.Medium
        )

        if (state.livePartialTranscript.isNotBlank()) {
            Card(
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(
                    text = "\"${state.livePartialTranscript}\"",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.padding(14.dp)
                )
            }
        }

        if (!micGranted) {
            Card(
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Microphone Permission Required", fontWeight = FontWeight.Bold)
                    Text("Grant RECORD_AUDIO to speak commands or enable background 'Hey Dadus' listening.", style = MaterialTheme.typography.bodySmall)
                    Button(onClick = onRequestMicPermission) { Text("Grant Microphone") }
                }
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Button(
                onClick = {
                    if (state.voiceState == VoiceState.LISTENING) coordinator.stopVoiceInput()
                    else coordinator.startPushToTalk()
                },
                modifier = Modifier.weight(1f)
            ) {
                Text(if (state.voiceState == VoiceState.LISTENING) "Stop Mic" else "Speak", maxLines = 1, softWrap = false)
            }
            OutlinedButton(
                onClick = { coordinator.stopSpeakingOnly() },
                enabled = state.voiceState == VoiceState.SPEAKING,
                modifier = Modifier.weight(1f)
            ) {
                Text("Stop Speaking", maxLines = 1, softWrap = false)
            }
        }

        Card(
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            modifier = Modifier.fillMaxWidth()
        ) {
            Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Background 'Hey Dadus' Service", fontWeight = FontWeight.SemiBold)
                        Text(state.fgsDetail, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Switch(checked = state.wakeWordEnabled, onCheckedChange = { coordinator.toggleWakeWordService(it) })
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text("Mute Spoken Replies (TTS)", fontWeight = FontWeight.SemiBold)
                    Switch(checked = state.ttsMuted, onCheckedChange = { coordinator.toggleMuteTts() })
                }
            }
        }
    }
}

@Composable
private fun SettingsDashboardScreen(
    state: DadusUiState,
    coordinator: DadusCoordinator,
    onRequestPermission: (String) -> Unit,
    onRequestAssistantRole: () -> Unit,
    onOpenSettings: (String) -> Unit
) {
    var hubUrl by remember(state.hubUrl) { mutableStateOf(state.hubUrl) }
    var pairingCode by remember { mutableStateOf("") }
    var memKey by remember { mutableStateOf("") }
    var memVal by remember { mutableStateOf("") }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        verticalArrangement = Arrangement.spacedBy(12.dp),
        contentPadding = PaddingValues(vertical = 8.dp)
    ) {
        // 1. Backend Connection & Device Pairing
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Backend Connection & Pairing", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.primary)
                    Text(
                        if (state.isPaired) "Paired ID: ${state.pairedDeviceId} (${if (state.hubReachable) "Online" else "Offline"})"
                        else "Use http://127.0.0.1:8000 (USB adb reverse) or your PC's Wi-Fi URL + a single-use pairing code.",
                        style = MaterialTheme.typography.bodySmall
                    )
                    OutlinedTextField(value = hubUrl, onValueChange = { hubUrl = it }, label = { Text("DADUS Hub URL") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                    OutlinedTextField(value = pairingCode, onValueChange = { pairingCode = it }, label = { Text("Single-Use Pairing Code") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        Button(onClick = { coordinator.updateHubAndPair(hubUrl, pairingCode) }, modifier = Modifier.weight(1f)) {
                            Text("Pair", maxLines = 1, softWrap = false)
                        }
                        OutlinedButton(onClick = { coordinator.refreshDiagnostics() }, modifier = Modifier.weight(1f)) {
                            Icon(Icons.Rounded.Refresh, contentDescription = null, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(4.dp))
                            Text("Check", maxLines = 1, softWrap = false)
                        }
                        if (state.isPaired) {
                            OutlinedButton(
                                onClick = { coordinator.unpairDevice() },
                                colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error)
                            ) {
                                Text("Unpair", maxLines = 1, softWrap = false)
                            }
                        }
                    }
                }
            }
        }

        // 2. LLM & Gmail & Offline Preferences
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("AI Brain, Gmail & Preferences", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.primary)
                    Text("LLM: ${state.backendStatus.activeProvider} (${state.backendStatus.model.ifBlank { "not loaded" }})", style = MaterialTheme.typography.bodySmall)
                    Text(
                        if (state.backendStatus.gmailConnected) "Gmail OAuth: Connected on host PC"
                        else "Gmail OAuth: Not configured (${state.backendStatus.gmailTokenLocation})",
                        style = MaterialTheme.typography.bodySmall,
                        color = if (state.backendStatus.gmailConnected) Color(0xFF16A34A) else Color(0xFFF59E0B)
                    )
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Text("Force Offline Mode", style = MaterialTheme.typography.bodyMedium)
                        Switch(checked = state.forceOfflineMode, onCheckedChange = { coordinator.setForceOffline(it) })
                    }
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        ThemeMode.entries.forEach { mode ->
                            FilterChip(
                                selected = state.themeMode == mode,
                                onClick = { coordinator.setThemeMode(mode) },
                                label = { Text(mode.name.lowercase().replaceFirstChar { it.uppercase() }, maxLines = 1) },
                                modifier = Modifier.weight(1f)
                            )
                        }
                    }
                }
            }
        }

        // 3. Default Assistant Role & Memory Manager
        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Default Digital Assistant", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.primary)
                    Text(
                        if (state.telemetry.isDefaultAssistant) "DADUS Mobile holds the Default Assistant role."
                        else "Not yet set as default assistant.",
                        style = MaterialTheme.typography.bodySmall
                    )
                    Button(onClick = onRequestAssistantRole) { Text("Set Default Assistant") }
                }
            }
        }

        item {
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Saved Memories (${state.memories.size})", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.primary)
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.fillMaxWidth()) {
                        OutlinedTextField(value = memKey, onValueChange = { memKey = it }, label = { Text("Key") }, modifier = Modifier.weight(1f), singleLine = true)
                        OutlinedTextField(value = memVal, onValueChange = { memVal = it }, label = { Text("Value") }, modifier = Modifier.weight(1f), singleLine = true)
                    }
                    Button(onClick = {
                        coordinator.addMemory(memKey, memVal)
                        memKey = ""
                        memVal = ""
                    }) { Text("Save Memory") }
                    state.memories.take(6).forEach { mem ->
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(mem.key, fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodySmall)
                                Text(mem.value, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            IconButton(onClick = { coordinator.deleteMemory(mem.key) }) {
                                Icon(Icons.Rounded.Delete, contentDescription = "Forget")
                            }
                        }
                    }
                }
            }
        }

        // 4. Permissions & OnePlus Reliability
        item {
            Text("Permissions & Capabilities", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        }
        items(state.capabilities) { cap ->
            val stateColor = when (cap.state) {
                CapabilityState.GRANTED -> Color(0xFF16A34A)
                CapabilityState.DENIED -> Color(0xFFF59E0B)
                CapabilityState.UNSUPPORTED -> MaterialTheme.colorScheme.onSurfaceVariant
            }
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text(cap.title, fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                        Spacer(Modifier.width(8.dp))
                        StatusPill(label = cap.state.name, accentColor = stateColor)
                    }
                    Text(cap.detail, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    if (cap.state != CapabilityState.GRANTED) {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 4.dp)) {
                            cap.permissionName?.let { p ->
                                OutlinedButton(onClick = { onRequestPermission(p) }) { Text("Grant", maxLines = 1) }
                            }
                            cap.settingsAction?.let { act ->
                                OutlinedButton(onClick = { onOpenSettings(act) }) { Text("Settings", maxLines = 1) }
                            }
                        }
                    }
                }
            }
        }

        item {
            Text("OnePlus Reliability Checklist", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        }
        items(state.checklist.items) { entry ->
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(12.dp)) {
                    Text(
                        text = "${if (entry.ok) "[OK]" else "[ACTION]"} ${entry.title}",
                        fontWeight = FontWeight.SemiBold,
                        color = if (entry.ok) Color(0xFF16A34A) else Color(0xFFF59E0B)
                    )
                    Text(entry.guidance, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }

        item {
            Text("Recent Security & Execution Activity", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        }
        items(state.audits.take(15)) { item ->
            Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(10.dp)) {
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Text(item.action, fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                        StatusPill(
                            label = item.status.name,
                            accentColor = if (item.status == ExecutionStatus.BLOCKED) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
                        )
                    }
                    Text(item.detail, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}

private fun requestAssistantRole(context: Context, launch: (Intent) -> Unit) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
        val rm = context.getSystemService(RoleManager::class.java)
        if (rm != null && rm.isRoleAvailable(RoleManager.ROLE_ASSISTANT) && !rm.isRoleHeld(RoleManager.ROLE_ASSISTANT)) {
            launch(rm.createRequestRoleIntent(RoleManager.ROLE_ASSISTANT))
            return
        }
    }
    openSettingsAction(context, Settings.ACTION_VOICE_INPUT_SETTINGS)
}

private fun openSettingsAction(context: Context, action: String) {
    val intent = when (action) {
        Settings.ACTION_MANAGE_WRITE_SETTINGS ->
            Intent(action, Uri.parse("package:${context.packageName}"))
        else -> Intent(action)
    }.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    runCatching { context.startActivity(intent) }
}
