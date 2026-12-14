package com.dadus.mobile.tools

import android.accessibilityservice.AccessibilityService
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import com.dadus.mobile.security.FinancialPolicyGuard

/**
 * Minimal-scope AccessibilityService (opt-in only in Android Accessibility Settings).
 * Provides user-requested non-financial screen context only.
 * Any banking, UPI, wallet, checkout, PIN, OTP, or CVV screen is immediately blocked
 * from inspection or UI automation.
 */
class DadusAccessibilityService : AccessibilityService() {

    override fun onServiceConnected() {
        activeInstance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Minimal event processing; do not continuously harvest screen content
        val pkg = event?.packageName?.toString()
        if (pkg != null && FinancialPolicyGuard.evaluatePackage(pkg).blocked) {
            lastBlockedReason = "Protected financial package active ($pkg)"
        }
    }

    override fun onInterrupt() = Unit

    override fun onDestroy() {
        if (activeInstance === this) activeInstance = null
        super.onDestroy()
    }

    fun inspectSafeScreenSummary(): Result<String> {
        val root = rootInActiveWindow
            ?: return Result.failure(IllegalStateException("No active window available to inspect."))
        val pkg = root.packageName?.toString().orEmpty()
        if (FinancialPolicyGuard.evaluatePackage(pkg).blocked) {
            return Result.failure(SecurityException(FinancialPolicyGuard.REFUSAL_MESSAGE))
        }

        val lines = mutableListOf<String>()
        collectVisibleText(root, lines, maxNodes = 40)
        val joined = lines.joinToString(" | ")
        val screenGuard = FinancialPolicyGuard.isPaymentScreen(pkg, joined)
        if (screenGuard.blocked) {
            return Result.failure(SecurityException(FinancialPolicyGuard.REFUSAL_MESSAGE))
        }
        val safeSummary = FinancialPolicyGuard.redactSensitiveFinancialData(joined)
        return Result.success("Active app: $pkg\nVisible items: ${safeSummary.take(400)}")
    }

    private fun collectVisibleText(node: AccessibilityNodeInfo?, out: MutableList<String>, maxNodes: Int) {
        if (node == null || out.size >= maxNodes) return
        if (node.isPassword) return // Never read password/PIN fields
        val text = node.text?.toString()?.trim()
        val desc = node.contentDescription?.toString()?.trim()
        val chosen = text?.takeIf { it.isNotBlank() } ?: desc?.takeIf { it.isNotBlank() }
        if (chosen != null) out.add(chosen)
        for (i in 0 until node.childCount) {
            if (out.size >= maxNodes) break
            collectVisibleText(node.getChild(i), out, maxNodes)
        }
    }

    companion object {
        @Volatile
        var activeInstance: DadusAccessibilityService? = null
            private set

        @Volatile
        var lastBlockedReason: String? = null
            private set
    }
}
