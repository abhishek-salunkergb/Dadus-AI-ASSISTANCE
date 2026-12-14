package com.dadus.mobile.voice

import android.app.assist.AssistContent
import android.app.assist.AssistStructure
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.speech.RecognitionService
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import com.dadus.mobile.MainActivity
import com.dadus.mobile.security.FinancialPolicyGuard

/**
 * Primary Android VoiceInteractionService registered with RoleManager.ROLE_ASSISTANT.
 * Android invokes this service when DADUS is set as the device's default digital assistant.
 * Holding ROLE_ASSISTANT grants invocation eligibility only—never hidden system privileges.
 */
class DadusVoiceInteractionService : VoiceInteractionService() {
    override fun onReady() {
        super.onReady()
        isServiceReady = true
    }

    override fun onShutdown() {
        isServiceReady = false
        super.onShutdown()
    }

    companion object {
        @Volatile
        var isServiceReady: Boolean = false
            private set
    }
}

class DadusVoiceInteractionSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession =
        DadusVoiceInteractionSession(this)
}

class DadusVoiceInteractionSession(context: Context) : VoiceInteractionSession(context) {

    private var statusView: TextView? = null
    private var assistNote: String = "Assistant overlay active."

    override fun onCreateContentView(): View {
        val density = context.resources.displayMetrics.density
        val pad = (20 * density).toInt()
        val container = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            setBackgroundColor(0xEE101725.toInt())
        }
        val title = TextView(context).apply {
            text = "DADUS Assistant"
            textSize = 18f
            setTextColor(0xFF38BDF8.toInt())
        }
        val subtitle = TextView(context).apply {
            text = assistNote
            textSize = 14f
            setTextColor(0xFFE2E8F0.toInt())
            setPadding(0, (8 * density).toInt(), 0, (14 * density).toInt())
        }
        statusView = subtitle
        val openBtn = Button(context).apply {
            text = "Talk to DADUS"
            setOnClickListener {
                val intent = Intent(context, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    putExtra("auto_listen", true)
                }
                context.startActivity(intent)
                hide()
            }
        }
        container.addView(title)
        container.addView(subtitle)
        container.addView(openBtn)
        return container
    }

    override fun onHandleAssist(state: AssistState) {
        super.onHandleAssist(state)
        val (pkg, webUri) = if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.Q) {
            val structure: AssistStructure? = state.assistStructure
            val content: AssistContent? = state.assistContent
            structure?.activityComponent?.packageName to content?.webUri?.toString()
        } else {
            null to null
        }

        if (FinancialPolicyGuard.evaluatePackage(pkg).blocked ||
            FinancialPolicyGuard.evaluateText(webUri).blocked
        ) {
            assistNote = "Protected banking/payment screen detected: DADUS screen assistance is blocked."
        } else {
            assistNote = if (pkg != null) "Ready on $pkg. Tap below to speak." else "Ready, boss."
        }
        statusView?.text = assistNote
    }
}

/**
 * Companion RecognitionService declaration required by Android's VoiceInteractionService XML contract.
 */
class DadusRecognitionService : RecognitionService() {
    override fun onStartListening(recognizerIntent: Intent?, listener: Callback?) {
        listener?.error(android.speech.SpeechRecognizer.ERROR_NO_MATCH)
    }

    override fun onCancel(listener: Callback?) = Unit
    override fun onStopListening(listener: Callback?) = Unit
}
