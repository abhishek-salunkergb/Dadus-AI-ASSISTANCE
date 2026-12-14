package com.dadus.mobile.network

import com.dadus.mobile.execution.BackendStatus
import com.dadus.mobile.execution.DeviceTelemetry
import com.dadus.mobile.execution.EmailPreview
import com.dadus.mobile.execution.ExecutionStatus
import com.dadus.mobile.execution.LocalMemoryEntry
import com.dadus.mobile.execution.NativeActionResult
import com.dadus.mobile.execution.PendingConfirmation
import com.dadus.mobile.execution.RoutingMode
import com.dadus.mobile.security.FinancialPolicyGuard
import com.dadus.mobile.security.SecureStorage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

/**
 * Authenticated HTTP client reusing existing DADUS Python FastAPI endpoints:
 *  - /api/health
 *  - /api/devices/auto-enroll
 *  - /api/devices/verify
 *  - /api/chat
 *  - /api/confirm
 *  - /api/memory
 *  - /api/mobile/policy
 *  - /api/mobile/audit
 */
class DadusHubClient(private val storage: SecureStorage) {

    data class HttpResponse(val code: Int, val body: String)

    suspend fun checkHealth(): Boolean = withContext(Dispatchers.IO) {
        try {
            val res = request("GET", "/api/health", authenticated = false, timeoutMs = 2500)
            res.code in 200..299
        } catch (_: Exception) {
            false
        }
    }

    suspend fun fetchBackendStatus(): BackendStatus = withContext(Dispatchers.IO) {
        val reachable = checkHealth()
        if (!reachable || !storage.isPaired()) {
            return@withContext BackendStatus(hubReachable = reachable)
        }
        try {
            val res = request("GET", "/api/mobile/policy", authenticated = true, timeoutMs = 3500)
            if (res.code !in 200..299) {
                return@withContext BackendStatus(hubReachable = true)
            }
            val json = JSONObject(res.body)
            val llm = json.optJSONObject("llm_status") ?: JSONObject()
            val gmail = json.optJSONObject("gmail_status") ?: JSONObject()
            BackendStatus(
                hubReachable = true,
                activeProvider = llm.optString("active_provider", llm.optString("provider", "auto")),
                model = llm.optString("model", ""),
                llmReady = llm.optBoolean("llm_ready", false),
                hasApiKey = llm.optBoolean("has_api_key", false),
                ollamaDetected = llm.optBoolean("ollama_detected", false),
                gmailConnected = gmail.optBoolean("connected", false),
                gmailTokenLocation = gmail.optString("token_location", "data/credentials/gmail_token.json")
            )
        } catch (_: Exception) {
            BackendStatus(hubReachable = reachable)
        }
    }

    suspend fun enrollWithPairingCode(
        pairingCode: String,
        deviceName: String,
        capabilities: List<String> = listOf(
            "audio_playback",
            "microphone",
            "local_app_execution",
            "hardware_media_keys",
            "system_notifications"
        )
    ): Result<Pair<String, String>> = withContext(Dispatchers.IO) {
        try {
            val payload = JSONObject().apply {
                put("device_name", deviceName)
                put("device_type", "android_mobile")
                put("pairing_code", pairingCode.trim())
                put("capabilities", JSONArray(capabilities))
            }
            val res = request("POST", "/api/devices/auto-enroll", payload, authenticated = false, timeoutMs = 8000)
            if (res.code !in 200..299) {
                val detail = runCatching { JSONObject(res.body).optString("detail") }.getOrNull()
                return@withContext Result.failure(IllegalStateException(detail ?: "Pairing failed (HTTP ${res.code})"))
            }
            val json = JSONObject(res.body)
            val devId = json.getString("device_id")
            val token = json.getString("auth_token")
            val role = json.optString("role", "companion")
            storage.saveDeviceCredentials(devId, token, role)
            Result.success(devId to role)
        } catch (ex: Exception) {
            Result.failure(ex)
        }
    }

    suspend fun sendChat(message: String, telemetry: DeviceTelemetry): NativeActionResult =
        withContext(Dispatchers.IO) {
            val localFin = FinancialPolicyGuard.evaluateText(message)
            if (localFin.blocked) {
                return@withContext NativeActionResult(
                    toolName = "financial_policy_guard",
                    success = false,
                    executionStatus = ExecutionStatus.BLOCKED,
                    message = localFin.reason ?: FinancialPolicyGuard.REFUSAL_MESSAGE,
                    error = "FINANCIAL_ACTION_PROHIBITED",
                    routeUsed = RoutingMode.OFFLINE_LOCAL
                )
            }

            if (!storage.isPaired()) {
                return@withContext NativeActionResult(
                    toolName = "dadus_hub",
                    success = false,
                    executionStatus = ExecutionStatus.FAILED,
                    message = "Device is not paired with a DADUS PC hub.",
                    error = "DEVICE_NOT_PAIRED",
                    routeUsed = RoutingMode.ONLINE_AGENT
                )
            }

            try {
                val payload = JSONObject().apply {
                    put("message", message)
                    put("session_id", storage.getOrCreateSessionId())
                    put("speak_response", false)
                    put("client_context", JSONObject().apply {
                        put("platform", "android")
                        put("manufacturer", telemetry.manufacturer)
                        put("model", telemetry.model)
                        put("android_version", telemetry.androidVersion)
                        put("sdk_int", telemetry.sdkInt)
                        put("battery_percent", telemetry.batteryPercent)
                    })
                }
                val res = request("POST", "/api/chat", payload, authenticated = true, timeoutMs = 30000)
                if (res.code == 401 || res.code == 403) {
                    return@withContext NativeActionResult(
                        toolName = "dadus_hub",
                        success = false,
                        executionStatus = ExecutionStatus.FAILED,
                        message = "DADUS hub authentication rejected or revoked (HTTP ${res.code}). Re-pair in Settings.",
                        error = "AUTH_REJECTED",
                        routeUsed = RoutingMode.ONLINE_AGENT
                    )
                }
                if (res.code !in 200..299) {
                    return@withContext NativeActionResult(
                        toolName = "dadus_hub",
                        success = false,
                        executionStatus = ExecutionStatus.FAILED,
                        message = "DADUS hub error HTTP ${res.code}.",
                        error = "HTTP_${res.code}",
                        routeUsed = RoutingMode.ONLINE_AGENT
                    )
                }

                val json = JSONObject(res.body)
                val text = json.optString("text", "")
                val execStr = json.optString("execution_status", "")
                val needsConf = json.optBoolean("needs_confirmation", false)
                val needsClarify = json.optBoolean("needs_clarification", false)
                val confId = json.optString("confirmation_id", "").takeIf { it.isNotBlank() }
                val toolCalled = json.optString("tool_called", "").takeIf { it.isNotBlank() } ?: "dadus_agent"
                val toolResultObj = json.optJSONObject("tool_result")
                val optionsArr = json.optJSONArray("options")
                val optionsList = buildList {
                    if (optionsArr != null) {
                        for (i in 0 until optionsArr.length()) {
                            val opt = optionsArr.optString(i)
                            if (opt.isNotBlank()) add(opt)
                        }
                    }
                }

                val emailPreview = toolResultObj
                    ?.optJSONObject("data")
                    ?.optJSONObject("preview")
                    ?.let { p ->
                        EmailPreview(
                            to = p.optString("to", ""),
                            cc = p.optString("cc", ""),
                            bcc = p.optString("bcc", ""),
                            subject = p.optString("subject", ""),
                            body = p.optString("body", ""),
                            threadId = p.optString("thread_id", "")
                        )
                    }

                val inboundFin = FinancialPolicyGuard.evaluateText(text)
                val status = when {
                    execStr.equals("BLOCKED", ignoreCase = true) -> ExecutionStatus.BLOCKED
                    needsConf -> ExecutionStatus.REQUIRES_CONFIRMATION
                    needsClarify -> ExecutionStatus.ACCEPTED
                    execStr.isNotBlank() -> runCatching { ExecutionStatus.valueOf(execStr) }.getOrDefault(ExecutionStatus.EXECUTED)
                    json.optString("status") == "ERROR" -> ExecutionStatus.FAILED
                    else -> ExecutionStatus.EXECUTED
                }
                val ok = status !in setOf(ExecutionStatus.FAILED, ExecutionStatus.UNSUPPORTED, ExecutionStatus.BLOCKED)
                val conf = if (needsConf && confId != null) {
                    PendingConfirmation(
                        id = confId,
                        source = "backend",
                        toolName = toolCalled,
                        promptMessage = text,
                        emailPreview = emailPreview
                    )
                } else null

                if (inboundFin.blocked && status != ExecutionStatus.BLOCKED &&
                    !text.contains("permanently restricted", ignoreCase = true)
                ) {
                    return@withContext NativeActionResult(
                        toolName = toolCalled,
                        success = false,
                        executionStatus = ExecutionStatus.BLOCKED,
                        message = FinancialPolicyGuard.REFUSAL_MESSAGE,
                        error = "FINANCIAL_ACTION_PROHIBITED",
                        routeUsed = RoutingMode.ONLINE_AGENT
                    )
                }

                NativeActionResult(
                    toolName = toolCalled,
                    success = ok,
                    executionStatus = status,
                    message = text.ifBlank { "Done, boss." },
                    pendingConfirmation = conf,
                    clarificationOptions = optionsList,
                    routeUsed = RoutingMode.ONLINE_AGENT
                )
            } catch (ex: Exception) {
                NativeActionResult(
                    toolName = "dadus_hub",
                    success = false,
                    executionStatus = ExecutionStatus.FAILED,
                    message = "Could not reach DADUS hub: ${ex.message}",
                    error = "NETWORK_ERROR",
                    routeUsed = RoutingMode.ONLINE_AGENT
                )
            }
        }

    suspend fun resolveConfirmation(confirmationId: String, confirmed: Boolean): NativeActionResult =
        withContext(Dispatchers.IO) {
            try {
                val payload = JSONObject().apply {
                    put("confirmation_id", confirmationId)
                    put("confirmed", confirmed)
                    put("session_id", storage.getOrCreateSessionId())
                }
                val res = request("POST", "/api/confirm", payload, authenticated = true, timeoutMs = 15000)
                if (res.code !in 200..299) {
                    return@withContext NativeActionResult(
                        toolName = "confirm",
                        success = false,
                        executionStatus = ExecutionStatus.FAILED,
                        message = "Confirmation failed (HTTP ${res.code}).",
                        error = "CONFIRM_HTTP_${res.code}",
                        routeUsed = RoutingMode.ONLINE_AGENT
                    )
                }
                val json = JSONObject(res.body)
                val resultObj = json.optJSONObject("result")
                val toolOk = resultObj?.optBoolean("success", true) ?: json.optBoolean("success", true)
                val execStr = resultObj?.optString("execution_status", "") ?: ""
                val msg = json.optString("message", if (confirmed) "Confirmed, boss." else "Cancelled, boss.")
                val execStatus = when {
                    !confirmed -> ExecutionStatus.FAILED
                    execStr.isNotBlank() -> runCatching { ExecutionStatus.valueOf(execStr) }.getOrDefault(
                        if (toolOk) ExecutionStatus.EXECUTED else ExecutionStatus.FAILED
                    )
                    toolOk -> ExecutionStatus.EXECUTED
                    else -> ExecutionStatus.FAILED
                }
                NativeActionResult(
                    toolName = resultObj?.optString("tool_name", "confirm") ?: "confirm",
                    success = confirmed && toolOk,
                    executionStatus = execStatus,
                    message = msg,
                    routeUsed = RoutingMode.ONLINE_AGENT
                )
            } catch (ex: Exception) {
                NativeActionResult(
                    toolName = "confirm",
                    success = false,
                    executionStatus = ExecutionStatus.FAILED,
                    message = "Confirmation network error: ${ex.message}",
                    error = "NETWORK_ERROR",
                    routeUsed = RoutingMode.ONLINE_AGENT
                )
            }
        }

    suspend fun fetchMemories(): List<LocalMemoryEntry> = withContext(Dispatchers.IO) {
        if (!storage.isPaired()) return@withContext emptyList()
        return@withContext try {
            val res = request("GET", "/api/memory", authenticated = true, timeoutMs = 5000)
            if (res.code !in 200..299) return@withContext emptyList()
            val arr = JSONObject(res.body).optJSONArray("memories") ?: JSONArray()
            val list = mutableListOf<LocalMemoryEntry>()
            for (i in 0 until arr.length()) {
                val obj = arr.getJSONObject(i)
                list.add(
                    LocalMemoryEntry(
                        key = obj.optString("key"),
                        value = obj.optString("value"),
                        category = obj.optString("category", "preference")
                    )
                )
            }
            list
        } catch (_: Exception) {
            emptyList()
        }
    }

    suspend fun saveMemory(key: String, value: String, category: String = "preference"): Boolean =
        withContext(Dispatchers.IO) {
            if (!storage.isPaired()) return@withContext false
            try {
                val payload = JSONObject().apply {
                    put("key", key)
                    put("value", value)
                    put("category", category)
                }
                request("POST", "/api/memory", payload, authenticated = true, timeoutMs = 4000).code in 200..299
            } catch (_: Exception) {
                false
            }
        }

    suspend fun reportSanitizedAudit(toolName: String, status: ExecutionStatus, summary: String) =
        withContext(Dispatchers.IO) {
            if (!storage.isPaired()) return@withContext
            try {
                val payload = JSONObject().apply {
                    put("tool_name", toolName)
                    put("execution_status", status.name)
                    put("summary", FinancialPolicyGuard.redactSensitiveFinancialData(summary))
                }
                request("POST", "/api/mobile/audit", payload, authenticated = true, timeoutMs = 3000)
            } catch (_: Exception) {
            }
        }

    private fun request(
        method: String,
        path: String,
        body: JSONObject? = null,
        authenticated: Boolean = true,
        customBearer: String? = null,
        timeoutMs: Int = 8000
    ): HttpResponse {
        val url = URL(storage.getHubUrl().trimEnd('/') + path)
        val conn = (url.openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = timeoutMs
            readTimeout = timeoutMs
            setRequestProperty("Accept", "application/json")
            if (body != null) {
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
                doOutput = true
            }
            if (authenticated) {
                val tok = customBearer ?: storage.getAuthToken()
                val devId = storage.getDeviceId()
                if (!tok.isNullOrBlank()) setRequestProperty("Authorization", "Bearer $tok")
                if (!devId.isNullOrBlank()) setRequestProperty("X-Device-ID", devId)
            } else if (!customBearer.isNullOrBlank()) {
                setRequestProperty("Authorization", "Bearer $customBearer")
            }
        }
        return try {
            if (body != null) {
                OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use {
                    it.write(body.toString())
                }
            }
            val code = conn.responseCode
            val stream = if (code in 200..399) conn.inputStream else conn.errorStream
            val text = stream?.let { BufferedReader(InputStreamReader(it, Charsets.UTF_8)).readText() }.orEmpty()
            HttpResponse(code, text)
        } finally {
            conn.disconnect()
        }
    }
}
