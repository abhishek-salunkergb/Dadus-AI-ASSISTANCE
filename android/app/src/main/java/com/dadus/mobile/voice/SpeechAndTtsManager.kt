package com.dadus.mobile.voice

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import androidx.core.content.ContextCompat
import com.dadus.mobile.execution.VoiceState
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Coordinates Android SpeechRecognizer (online and offline extra-prefer-offline fallback),
 * TextToSpeech playback, duplicate-listener prevention, and barge-in interruption.
 */
class SpeechAndTtsManager(
    private val context: Context,
    private val onStateChanged: (VoiceState) -> Unit,
    private val onPartialTranscript: (String) -> Unit,
    private val onFinalTranscript: (String) -> Unit,
    private val onErrorMessage: (String) -> Unit
) {

    private val mainHandler = Handler(Looper.getMainLooper())
    private val listenerBusy = AtomicBoolean(false)
    private var recognizer: SpeechRecognizer? = null
    private var tts: TextToSpeech? = null
    @Volatile
    private var ttsReady = false
    @Volatile
    var isSpeaking = false
        private set

    init {
        mainHandler.post {
            tts = TextToSpeech(context.applicationContext) { status ->
                if (status == TextToSpeech.SUCCESS) {
                    val res = tts?.setLanguage(Locale.getDefault())
                    ttsReady = res != TextToSpeech.LANG_MISSING_DATA && res != TextToSpeech.LANG_NOT_SUPPORTED
                    tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                        override fun onStart(utteranceId: String?) {
                            isSpeaking = true
                            onStateChanged(VoiceState.SPEAKING)
                        }

                        override fun onDone(utteranceId: String?) {
                            isSpeaking = false
                            if (!listenerBusy.get()) onStateChanged(VoiceState.IDLE)
                        }

                        @Deprecated("Deprecated in Java")
                        override fun onError(utteranceId: String?) {
                            isSpeaking = false
                            onStateChanged(VoiceState.IDLE)
                        }
                    })
                }
            }
        }
    }

    fun isRecognizerAvailable(): Boolean = SpeechRecognizer.isRecognitionAvailable(context)

    fun speak(text: String) {
        if (text.isBlank()) return
        mainHandler.post {
            if (ttsReady) {
                tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "dadus_utt_${System.currentTimeMillis()}")
            }
        }
    }

    fun stopSpeaking() {
        isSpeaking = false
        mainHandler.post { tts?.stop() }
    }

    fun startListening(preferOffline: Boolean, isWakeMode: Boolean = false): Boolean {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            onErrorMessage("Microphone permission denied.")
            onStateChanged(VoiceState.ERROR)
            return false
        }
        if (!isRecognizerAvailable()) {
            onErrorMessage("Android SpeechRecognizer service is not installed on this device.")
            onStateChanged(VoiceState.ERROR)
            return false
        }
        // Prevent overlapping SpeechRecognizer sessions (duplicate listener prevention)
        if (!listenerBusy.compareAndSet(false, true)) {
            return false
        }
        stopSpeaking() // Support conversational barge-in interruption

        mainHandler.post {
            runCatching {
                recognizer?.destroy()
                val rec = SpeechRecognizer.createSpeechRecognizer(context.applicationContext)
                recognizer = rec
                rec.setRecognitionListener(object : RecognitionListener {
                    override fun onReadyForSpeech(params: Bundle?) {
                        onStateChanged(if (isWakeMode) VoiceState.WAKE_LISTENING else VoiceState.LISTENING)
                    }

                    override fun onBeginningOfSpeech() = Unit
                    override fun onRmsChanged(rmsdB: Float) = Unit
                    override fun onBufferReceived(buffer: ByteArray?) = Unit
                    override fun onEndOfSpeech() {
                        if (!isWakeMode) onStateChanged(VoiceState.THINKING)
                    }

                    override fun onError(error: Int) {
                        listenerBusy.set(false)
                        if (!isWakeMode && error != SpeechRecognizer.ERROR_CLIENT) {
                            val label = mapError(error)
                            onErrorMessage(label)
                        }
                        if (!isSpeaking) onStateChanged(VoiceState.IDLE)
                    }

                    override fun onResults(results: Bundle?) {
                        listenerBusy.set(false)
                        val list = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                        val text = list?.firstOrNull().orEmpty().trim()
                        if (text.isNotEmpty()) {
                            onFinalTranscript(text)
                        } else if (!isSpeaking) {
                            onStateChanged(VoiceState.IDLE)
                        }
                    }

                    override fun onPartialResults(partialResults: Bundle?) {
                        val list = partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                        val partial = list?.firstOrNull().orEmpty().trim()
                        if (partial.isNotEmpty()) onPartialTranscript(partial)
                    }

                    override fun onEvent(eventType: Int, params: Bundle?) = Unit
                })

                val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                    putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                    putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
                    putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, preferOffline)
                }
                rec.startListening(intent)
            }.onFailure { ex ->
                listenerBusy.set(false)
                onErrorMessage("Failed to start microphone recognizer: ${ex.message}")
                onStateChanged(VoiceState.ERROR)
            }
        }
        return true
    }

    fun stopListening() {
        listenerBusy.set(false)
        mainHandler.post {
            runCatching { recognizer?.stopListening() }
            if (!isSpeaking) onStateChanged(VoiceState.IDLE)
        }
    }

    fun shutdown() {
        listenerBusy.set(false)
        mainHandler.post {
            runCatching { recognizer?.destroy() }
            runCatching { tts?.shutdown() }
        }
    }

    private fun mapError(code: Int): String = when (code) {
        SpeechRecognizer.ERROR_AUDIO -> "Microphone audio capture error."
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Microphone permission revoked."
        SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT ->
            "Speech recognition network error (install Android offline speech pack for offline STT)."
        SpeechRecognizer.ERROR_NO_MATCH -> "Didn't catch speech clearly; try again."
        SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> "Speech recognizer already busy."
        else -> "Speech recognition error code $code."
    }
}
