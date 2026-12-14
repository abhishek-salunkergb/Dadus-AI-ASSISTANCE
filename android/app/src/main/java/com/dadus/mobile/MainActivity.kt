package com.dadus.mobile

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import com.dadus.mobile.ui.DadusMobileApp

class MainActivity : ComponentActivity() {

    private val coordinator: DadusCoordinator
        get() = (application as DadusApplication).coordinator

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            DadusMobileApp(coordinator)
        }
        handleLaunchExtras(intent)
    }

    override fun onResume() {
        super.onResume()
        coordinator.refreshDiagnostics()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleLaunchExtras(intent)
    }

    private fun handleLaunchExtras(intent: Intent?) {
        intent ?: return
        if (intent.getBooleanExtra("auto_listen", false) ||
            intent.action == Intent.ACTION_VOICE_COMMAND ||
            intent.action == Intent.ACTION_ASSIST
        ) {
            coordinator.startPushToTalk()
        } else if (intent.getBooleanExtra("resume_voice", false)) {
            coordinator.toggleWakeWordService(true)
        }
    }
}
