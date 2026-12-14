package com.dadus.mobile.security

import java.net.URLDecoder
import java.text.Normalizer

/**
 * Permanent, non-overridable Financial-Action Safety Policy for DADUS Mobile.
 *
 * Overrides every voice command, backend/LLM suggestion, multi-step plan,
 * intent launch, browser URL, NotificationListener inspection, and Accessibility UI action.
 * Never logs or persists UPI PINs, OTPs, card numbers, CVVs, or VPAs.
 */
object FinancialPolicyGuard {

    const val REFUSAL_MESSAGE: String =
        "Boss, DADUS is permanently blocked from initiating, approving, or automating any " +
            "UPI payment, bank transfer, card/wallet transaction, purchase, or PIN/OTP entry. " +
            "I can only answer non-transactional financial questions."

    val BLOCKED_URI_SCHEMES: List<String> = listOf(
        "upi://",
        "tez://",
        "gpay://",
        "phonepe://",
        "paytmmp://",
        "paytm://",
        "bhim://",
        "cred://",
        "amazonpay://",
        "mobikwik://",
        "paypal://",
        "venmo://",
        "cashapp://",
    )

    val BLOCKED_FINANCIAL_PACKAGES: Set<String> = setOf(
        "com.google.android.apps.nbu.paisa.user", // Google Pay
        "com.phonepe.app",                        // PhonePe
        "net.one97.paytm",                        // Paytm
        "in.org.npci.upiapp",                     // BHIM
        "com.dreamplug.androidapp",               // CRED
        "com.mobikwik_new",                       // MobiKwik
        "com.freecharge.android",                 // Freecharge
        "com.paypal.android.p2pmobile",           // PayPal
        "com.venmo",                              // Venmo
        "com.squareup.cash",                      // Cash App
        "com.sbi.lotusintouch",                   // SBI YONO
        "com.sbi.sbifreedomplus",                 // YONO Lite
        "com.csam.icici.bank.imobile",            // ICICI iMobile
        "com.snapwork.hdfc",                      // HDFC MobileBanking
        "com.axis.mobile",                        // Axis Mobile
        "com.msf.kbank.mobile",                   // Kotak Mobile Banking
        "com.bob.bobworld",                       // bob World
        "com.bharatpe.app",                       // BharatPe
        "com.phonepe.app.business",               // PhonePe Business
        "com.samsung.android.spay",               // Samsung Pay
        "com.google.android.apps.walletnfcrel",   // Google Wallet
        "com.slice",                              // slice
    )

    private val BLOCKED_PAYMENT_APP_TOKENS = listOf(
        "google pay",
        "gpay",
        "g pay",
        "phonepe",
        "phone pe",
        "paytm",
        "bhim",
        "bharatpe",
        "cred app",
        "mobikwik",
        "paypal",
        "venmo",
        "cash app",
        "yono sbi",
        "sbi yono",
        "hdfc bank",
        "icici imobile",
        "axis mobile",
        "netbanking",
        "net banking",
    )

    private val TRANSACTIONAL_PATTERNS = listOf(
        Regex("""(?:upi|tez|gpay|phonepe|paytmmp|paytm|bhim|cred|paypal|venmo|cashapp)://""", RegexOption.IGNORE_CASE),
        Regex("""\b[\w.\-+]{2,}@(?:oksbi|okaxis|okicici|okhdfcbank|ybl|ibl|axl|paytm|apl|upi|fbl)\b""", RegexOption.IGNORE_CASE),
        Regex(
            """\b(?:pay|send|transfer|remit|wire|settle|donate|tip|collect|request\s+money)\b(?:\s+\S+){0,5}?\s+(?:money|funds?|cash|bucks|rupees?|rs\.?|inr|usd|dollars?|eur|₹|\$|upi|bank|account|wallet|neft|rtgs|imps|gpay|google\s*pay|phonepe|paytm|bhim|cred|paypal|card)\b""",
            RegexOption.IGNORE_CASE
        ),
        Regex(
            """\b(?:pay|send|transfer|remit|wire|settle)\s+(?:\S+\s+){0,2}?\d[\d,]*(?:\.\d+)?\s+(?:bucks|to|with|for|via|into|from)\b""",
            RegexOption.IGNORE_CASE
        ),
        Regex(
            """\b(?:make|initiate|execute|complete|process|submit|confirm|approve|authorize|verify)\s+(?:a\s+|an\s+|the\s+|this\s+|my\s+|your\s+)?(?:upi\s+|bank\s+|card\s+|wallet\s+|online\s+|fund\s+)?(?:payment|transfer|transaction|remittance|checkout|purchase|order|recharge|bill\s+pay(?:ment)?|collect\s+request)\b""",
            RegexOption.IGNORE_CASE
        ),
        Regex(
            """\b(?:scan\s+(?:and\s+)?pay|pay\s+(?:via|using|through|with|by)\s+(?:upi|gpay|google\s*pay|phonepe|paytm|bhim|card|wallet|bank|qr)|pay\s+\S+\s+(?:₹|rs\.?|inr|\$|\d+)|(?:rs\.?|inr|₹|\$)\s*\d[\d,]*(?:\.\d+)?\s+(?:to|via|on|for)\s+\S+)\b""",
            RegexOption.IGNORE_CASE
        ),
        Regex(
            """\b(?:buy|purchase|order|checkout)\s+(?:(?:this|that|it|my|the|a|an)\s+)?(?:\S+\s+){0,3}?(?:now|online|cart|ticket|item|product|subscription|on\s+(?:amazon|flipkart|myntra|zomato|swiggy|nykaa|ajio|ebay))\b""",
            RegexOption.IGNORE_CASE
        ),
        Regex(
            """\b(?:buy|purchase|order|checkout)\s+(?:this|that|it|cart|now|online)\b""",
            RegexOption.IGNORE_CASE
        ),
        Regex(
            """\b(?:enter|type|input|fill|submit|provide|share|confirm|approve)\s+(?:my\s+|the\s+)?(?:upi\s*pin|m[\s-]?pin|t[\s-]?pin|atm\s*pin|cvv|card\s*(?:number|pin)|payment\s*otp|bank\s*otp|transaction\s*otp)\b""",
            RegexOption.IGNORE_CASE
        ),
        Regex("""\b(?:upi\s*pin|m[\s-]?pin|cvv\s*(?:code|number)?)\b""", RegexOption.IGNORE_CASE),
        Regex("""\b(?:open|launch|use|click|tap|automate|log\s*(?:in|into)|sign\s*(?:in|into))\s+(?:my\s+|to\s+|into\s+)?(?:gpay|google\s*pay|phonepe|paytm|bhim|bharatpe|cred|paypal|venmo|net\s*banking|sbi\s*yono|yono\s*sbi|hdfc|icici|axis|bank(?:ing)?\s+app)\b""", RegexOption.IGNORE_CASE),
    )

    private val PAYMENT_URL_PATTERN = Regex(
        """(?:razorpay\.com|stripe\.com|payu\.|cashfree\.com|billdesk\.com|ccavenue\.com|paypal\.com/cgi-bin|paytm\.com|phonepe\.com|bhimupi\.|/checkout\b|/payment\b|(?:https?://)?(?:pay|checkout|payments?)\.[a-z0-9.-]+\.[a-z]{2,}|hdfcbank\.com|onlinesbi\.|icicibank\.com|axisbank\.com|kotak\.com)""",
        RegexOption.IGNORE_CASE
    )

    private val INFO_PREFIX_PATTERN = Regex(
        """^\s*(?:what\s+(?:is|are)|explain|tell\s+me\s+about|how\s+does|how\s+do|define|meaning\s+of|difference\s+between|convert\s+\d+|calculate)\b""",
        RegexOption.IGNORE_CASE
    )

    private val SCREEN_PAYMENT_MARKERS = listOf(
        "enter upi pin",
        "upi pin",
        "enter mpin",
        "proceed to pay",
        "pay securely",
        "debit card",
        "credit card",
        "cvv",
        "netbanking",
        "net banking",
        "confirm payment",
        "authorize transaction",
        "collect request",
        "scan any qr",
    )

    data class PolicyDecision(
        val blocked: Boolean,
        val reason: String? = null,
        val matchedRule: String? = null,
    )

    private fun normalizeForGuard(rawText: String?): String {
        val raw = rawText?.trim().orEmpty()
        if (raw.isEmpty()) return ""
        val nfkc = Normalizer.normalize(raw, Normalizer.Form.NFKC)
        val noFormatChars = nfkc.replace(Regex("""\p{Cf}"""), "")
        val decoded = runCatching {
            URLDecoder.decode(noFormatChars.replace("+", "%2B"), "UTF-8")
        }.getOrDefault(noFormatChars)
        return decoded.trim().replace(Regex("""\s+"""), " ")
    }

    fun evaluateText(rawText: String?): PolicyDecision {
        val text = normalizeForGuard(rawText)
        if (text.isEmpty()) return PolicyDecision(blocked = false)
        val lower = text.lowercase()

        for (scheme in BLOCKED_URI_SCHEMES) {
            if (lower.contains(scheme)) {
                return PolicyDecision(true, REFUSAL_MESSAGE, "blocked_uri_scheme:$scheme")
            }
        }
        if (PAYMENT_URL_PATTERN.containsMatchIn(lower)) {
            return PolicyDecision(true, REFUSAL_MESSAGE, "blocked_payment_url")
        }
        for (pkg in BLOCKED_FINANCIAL_PACKAGES) {
            if (lower.contains(pkg)) {
                return PolicyDecision(true, REFUSAL_MESSAGE, "blocked_package:$pkg")
            }
        }
        for (tok in BLOCKED_PAYMENT_APP_TOKENS) {
            if (lower.contains(tok)) {
                val isPureInfo = INFO_PREFIX_PATTERN.containsMatchIn(text) &&
                    !Regex("""\b(?:pay|send|transfer|open|launch|click|tap|scan|approve|confirm|pin|otp|₹|\$|\d)\b""", RegexOption.IGNORE_CASE)
                        .containsMatchIn(lower)
                if (!isPureInfo) {
                    return PolicyDecision(true, REFUSAL_MESSAGE, "blocked_app_token:$tok")
                }
            }
        }
        for (pattern in TRANSACTIONAL_PATTERNS) {
            if (pattern.containsMatchIn(text)) {
                return PolicyDecision(true, REFUSAL_MESSAGE, "transactional_pattern")
            }
        }
        return PolicyDecision(blocked = false)
    }

    fun evaluatePackage(packageName: String?): PolicyDecision {
        val pkg = packageName?.trim()?.lowercase() ?: return PolicyDecision(false)
        if (pkg in BLOCKED_FINANCIAL_PACKAGES ||
            pkg.contains(".upi") ||
            pkg.contains("upi.") ||
            pkg.contains("bank") ||
            pkg.contains("wallet") ||
            pkg.contains("paisa") ||
            pkg.contains("paytm") ||
            pkg.contains("phonepe") ||
            pkg.contains("bharatpe") ||
            pkg.contains("spay")
        ) {
            return PolicyDecision(true, REFUSAL_MESSAGE, "blocked_financial_package:$pkg")
        }
        return PolicyDecision(false)
    }

    fun evaluateToolOrPlan(toolName: String, args: Map<String, String> = emptyMap(), userText: String = ""): PolicyDecision {
        val t = toolName.trim().lowercase()
        if (listOf("pay", "upi", "bank", "transfer_money", "send_money", "checkout", "purchase", "wallet").any { t.contains(it) }) {
            return PolicyDecision(true, REFUSAL_MESSAGE, "blocked_tool_name:$t")
        }
        evaluateText(userText).let { if (it.blocked) return it }
        args.values.forEach { v ->
            evaluateText(v).let { if (it.blocked) return it }
            evaluatePackage(v).let { if (it.blocked) return it }
        }
        return PolicyDecision(false)
    }

    fun evaluateMultiStepPlan(steps: List<Pair<String, Map<String, String>>>, goal: String = ""): PolicyDecision {
        evaluateText(goal).let { if (it.blocked) return it }
        for ((tool, args) in steps) {
            evaluateToolOrPlan(tool, args, goal).let { if (it.blocked) return it }
        }
        return PolicyDecision(false)
    }

    fun isPaymentScreen(packageName: String?, visibleText: String?): PolicyDecision {
        evaluatePackage(packageName).let { if (it.blocked) return it }
        val lower = visibleText?.lowercase() ?: return PolicyDecision(false)
        for (marker in SCREEN_PAYMENT_MARKERS) {
            if (lower.contains(marker)) {
                return PolicyDecision(true, REFUSAL_MESSAGE, "payment_screen_marker:$marker")
            }
        }
        return PolicyDecision(false)
    }

    fun redactSensitiveFinancialData(raw: String): String {
        var out = raw
        for (scheme in BLOCKED_URI_SCHEMES) {
            out = out.replace(Regex(Regex.escape(scheme) + """[^\s"']*""", RegexOption.IGNORE_CASE), "${scheme}[REDACTED]")
        }
        out = out.replace(Regex("""\b[\w.\-+]{2,}@[\w.\-]{2,}\b"""), "[REDACTED_VPA]")
        out = out.replace(Regex("""\b\d{4,19}\b"""), "[REDACTED_NUM]")
        return out
    }
}
