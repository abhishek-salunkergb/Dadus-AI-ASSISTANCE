package com.dadus.mobile.ui

import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Check
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Email
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.dadus.mobile.DadusUiState
import com.dadus.mobile.execution.ChatEntry
import com.dadus.mobile.execution.ExecutionStatus
import com.dadus.mobile.execution.PendingConfirmation
import com.dadus.mobile.execution.RoutingMode
import com.dadus.mobile.execution.VoiceState

@Composable
fun StatusPill(
    label: String,
    accentColor: Color,
    modifier: Modifier = Modifier
) {
    Surface(
        color = accentColor.copy(alpha = 0.14f),
        shape = RoundedCornerShape(999.dp),
        modifier = modifier
    ) {
        Text(
            text = label,
            color = accentColor,
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            softWrap = false,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp)
        )
    }
}

@Composable
fun TopStatusHeader(state: DadusUiState) {
    val micLive = state.voiceState in setOf(VoiceState.LISTENING, VoiceState.WAKE_LISTENING)
    val hubColor = when {
        state.forceOfflineMode -> Color(0xFFF59E0B)
        state.hubReachable && state.isPaired -> Color(0xFF16A34A)
        state.telemetry.isOnlineNetwork -> Color(0xFF0284C7)
        else -> Color(0xFFF59E0B)
    }
    val hubLabel = when {
        state.forceOfflineMode -> "Offline"
        state.hubReachable && state.isPaired -> "Hub Live"
        state.telemetry.isOnlineNetwork -> "Local Net"
        else -> "Offline"
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = "DADUS",
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
                color = MaterialTheme.colorScheme.primary,
                maxLines = 1
            )
            Text(
                text = "${state.telemetry.manufacturer} ${state.telemetry.model} • Android ${state.telemetry.androidVersion}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
        }
        StatusPill(label = hubLabel, accentColor = hubColor)
        StatusPill(
            label = if (micLive) "Mic On" else "Mic Off",
            accentColor = if (micLive) Color(0xFFDC2626) else MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
}

@Composable
fun VoiceOrb(
    voiceState: VoiceState,
    size: Dp = 112.dp
) {
    val active = voiceState in setOf(VoiceState.LISTENING, VoiceState.WAKE_LISTENING, VoiceState.SPEAKING, VoiceState.THINKING)
    val pulseTransition = rememberInfiniteTransition(label = "orbPulse")
    val pulseScale by pulseTransition.animateFloat(
        initialValue = 1f,
        targetValue = if (active) 1.08f else 1f,
        animationSpec = infiniteRepeatable(animation = tween(900), repeatMode = RepeatMode.Reverse),
        label = "orbScale"
    )
    val orbColor = when (voiceState) {
        VoiceState.LISTENING -> Color(0xFFEF4444)
        VoiceState.WAKE_LISTENING -> Color(0xFF38BDF8)
        VoiceState.THINKING -> Color(0xFFF59E0B)
        VoiceState.SPEAKING -> Color(0xFF22C55E)
        VoiceState.ERROR -> Color(0xFFDC2626)
        VoiceState.IDLE -> MaterialTheme.colorScheme.primary
    }
    val readableLabel = when (voiceState) {
        VoiceState.IDLE -> "Ready"
        VoiceState.WAKE_LISTENING -> "Wake Ready"
        VoiceState.LISTENING -> "Listening"
        VoiceState.THINKING -> "Thinking"
        VoiceState.SPEAKING -> "Speaking"
        VoiceState.ERROR -> "Error"
    }

    Box(
        modifier = Modifier
            .size(size)
            .scale(pulseScale)
            .clip(CircleShape)
            .background(orbColor.copy(alpha = 0.16f))
            .border(width = 2.dp, color = orbColor, shape = CircleShape),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text = readableLabel,
            color = orbColor,
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.SemiBold,
            textAlign = TextAlign.Center,
            maxLines = 2
        )
    }
}

@Composable
fun ChatMessageBubble(
    entry: ChatEntry,
    showRetry: Boolean,
    onRetry: () -> Unit
) {
    val isUser = entry.role == "user"
    val isBlocked = entry.executionStatus == ExecutionStatus.BLOCKED
    val isFailed = entry.executionStatus == ExecutionStatus.FAILED

    val bubbleBg = when {
        isBlocked -> Color(0xFF7F1D1D).copy(alpha = 0.22f)
        isUser -> MaterialTheme.colorScheme.primaryContainer
        else -> MaterialTheme.colorScheme.surface
    }
    val borderColor = when {
        isBlocked -> MaterialTheme.colorScheme.error.copy(alpha = 0.5f)
        isUser -> MaterialTheme.colorScheme.primary.copy(alpha = 0.25f)
        else -> MaterialTheme.colorScheme.outline.copy(alpha = 0.4f)
    }

    Column(
        modifier = Modifier.fillMaxWidth(),
        horizontalAlignment = if (isUser) Alignment.End else Alignment.Start
    ) {
        Surface(
            color = bubbleBg,
            shape = RoundedCornerShape(
                topStart = 16.dp,
                topEnd = 16.dp,
                bottomStart = if (isUser) 16.dp else 4.dp,
                bottomEnd = if (isUser) 4.dp else 16.dp
            ),
            modifier = Modifier
                .widthIn(max = 312.dp)
                .border(
                    1.dp,
                    borderColor,
                    RoundedCornerShape(
                        topStart = 16.dp,
                        topEnd = 16.dp,
                        bottomStart = if (isUser) 16.dp else 4.dp,
                        bottomEnd = if (isUser) 4.dp else 16.dp
                    )
                )
        ) {
            Column(modifier = Modifier.padding(12.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = if (isUser) "You" else "DADUS",
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Bold,
                        color = if (isUser) MaterialTheme.colorScheme.onPrimaryContainer else MaterialTheme.colorScheme.primary
                    )
                    if (!isUser) {
                        Spacer(Modifier.width(8.dp))
                        val statusColor = when (entry.executionStatus) {
                            ExecutionStatus.VERIFIED, ExecutionStatus.EXECUTED -> Color(0xFF16A34A)
                            ExecutionStatus.STARTED, ExecutionStatus.ACCEPTED -> Color(0xFF0284C7)
                            ExecutionStatus.BLOCKED, ExecutionStatus.FAILED -> MaterialTheme.colorScheme.error
                            else -> MaterialTheme.colorScheme.onSurfaceVariant
                        }
                        val routeStr = if (entry.routeMode == RoutingMode.ONLINE_AGENT) "HUB" else "LOCAL"
                        Text(
                            text = "${entry.executionStatus.name} • $routeStr",
                            style = MaterialTheme.typography.labelSmall,
                            color = statusColor,
                            maxLines = 1,
                            softWrap = false
                        )
                    }
                }
                Spacer(Modifier.height(4.dp))
                Text(
                    text = entry.text,
                    style = MaterialTheme.typography.bodyMedium,
                    color = if (isUser) MaterialTheme.colorScheme.onPrimaryContainer else MaterialTheme.colorScheme.onSurface
                )
                if (showRetry && (isFailed || entry.isRetryableError)) {
                    Spacer(Modifier.height(8.dp))
                    OutlinedButton(onClick = onRetry) {
                        Icon(Icons.Rounded.Refresh, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Retry", maxLines = 1, softWrap = false)
                    }
                }
            }
        }
    }
}

@Composable
fun ConfirmationApprovalCard(
    confirmation: PendingConfirmation,
    onApprove: () -> Unit,
    onReject: () -> Unit
) {
    val preview = confirmation.emailPreview
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
        shape = RoundedCornerShape(14.dp),
        modifier = Modifier
            .fillMaxWidth()
            .border(1.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.5f), RoundedCornerShape(14.dp))
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(
                    imageVector = if (preview != null) Icons.Rounded.Email else Icons.Rounded.Lock,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(20.dp)
                )
                Text(
                    text = if (preview != null) "Confirm Email Send" else "Confirm Action (${confirmation.toolName})",
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold
                )
            }

            if (preview != null) {
                Text("To: ${preview.to}", style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold)
                if (preview.cc.isNotBlank()) {
                    Text("CC: ${preview.cc}", style = MaterialTheme.typography.bodySmall)
                }
                if (preview.bcc.isNotBlank()) {
                    Text("BCC: ${preview.bcc}", style = MaterialTheme.typography.bodySmall)
                }
                Text("Subject: ${preview.subject}", style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.SemiBold)
                HorizontalDivider()
                Text(
                    text = preview.body,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurface
                )
            } else {
                Text(confirmation.promptMessage, style = MaterialTheme.typography.bodyMedium)
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                Button(
                    onClick = onApprove,
                    modifier = Modifier.weight(1f)
                ) {
                    Icon(Icons.Rounded.Check, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(if (preview != null) "Approve & Send" else "Approve", maxLines = 1, softWrap = false)
                }
                OutlinedButton(
                    onClick = onReject,
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
                    modifier = Modifier.weight(1f)
                ) {
                    Icon(Icons.Rounded.Close, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Cancel", maxLines = 1, softWrap = false)
                }
            }
        }
    }
}
