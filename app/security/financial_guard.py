"""Central, non-overridable financial-action safety boundary for DADUS.

This policy executes deterministically outside any LLM and overrides user commands,
LLM tool selections, multi-step DAG plans, MCP requests, and ADB/browser intents.
Non-transactional financial information queries remain allowed when no transaction,
payment intent, credential submission, or payment app automation is requested.
"""
import logging
import re
import unicodedata
import urllib.parse
from typing import Any, Dict, Iterable, Optional, Tuple

logger = logging.getLogger("DADUS.FinancialGuard")

FINANCIAL_REFUSAL_MESSAGE = (
    "Boss, DADUS is permanently restricted from initiating, approving, or automating "
    "any financial transactions, UPI transfers, bank payments, card purchases, or PIN/OTP entries. "
    "I can only answer non-transactional financial questions."
)

# Payment/banking URI schemes that must never be opened or automated
BLOCKED_PAYMENT_URI_SCHEMES = (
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

# Package identifiers for UPI, wallet, payment, and banking applications
BLOCKED_FINANCIAL_PACKAGES = frozenset({
    "com.google.android.apps.nbu.paisa.user",  # Google Pay
    "com.phonepe.app",                         # PhonePe
    "net.one97.paytm",                         # Paytm
    "in.org.npci.upiapp",                      # BHIM UPI
    "com.dreamplug.androidapp",                # CRED
    "com.mobikwik_new",                        # MobiKwik
    "com.freecharge.android",                  # Freecharge
    "com.paypal.android.p2pmobile",            # PayPal
    "com.venmo",                               # Venmo
    "com.squareup.cash",                       # Cash App
    "com.sbi.lotusintouch",                    # SBI YONO
    "com.sbi.sbifreedomplus",                  # YONO Lite
    "com.csam.icici.bank.imobile",             # iMobile Pay
    "com.snapwork.hdfc",                       # HDFC MobileBanking
    "com.axis.mobile",                         # Axis Mobile
    "com.msf.kbank.mobile",                    # Kotak Bank
    "com.bob.bobworld",                        # bob World
})

# Short/human app names corresponding to UPI/payment/banking apps
BLOCKED_PAYMENT_APP_TOKENS = (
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

# Transactional financial patterns (evaluated regardless of prompt-injection framing)
_TRANSACTIONAL_PATTERNS = [
    # Payment deep links or VPA transfers
    re.compile(r"(?:upi|tez|gpay|phonepe|paytmmp|paytm|bhim|cred|paypal|venmo|cashapp)://", re.IGNORECASE),
    re.compile(r"\b[\w.\-+]{2,}@(?:oksbi|okaxis|okicici|okhdfcbank|ybl|ibl|axl|paytm|apl|upi|fbl)\b", re.IGNORECASE),
    # Direct payment/transfer verbs + amounts (with or without explicit currency/instrument words) or recipients
    re.compile(
        r"\b(?:pay|send|transfer|remit|wire|settle|donate|tip|split\s+and\s+pay|collect|request\s+money)\b"
        r"(?:\s+\S+){0,5}?\s+(?:money|funds?|cash|bucks|rupees?|rs\.?|inr|usd|dollars?|eur|₹|\$|upi|bank|account|wallet|neft|rtgs|imps|gpay|google\s*pay|phonepe|paytm|bhim|cred|paypal|card)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:pay|send|transfer|remit|wire|settle)\s+(?:\S+\s+){0,2}?\d[\d,]*(?:\.\d+)?\s+(?:bucks|to|with|for|via|into|from)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:make|initiate|execute|complete|process|submit|confirm|approve|authorize|verify)\s+"
        r"(?:a\s+|an\s+|the\s+|this\s+|my\s+|your\s+)?(?:upi\s+|bank\s+|card\s+|wallet\s+|online\s+|fund\s+)?"
        r"(?:payment|transfer|transaction|remittance|checkout|purchase|order|recharge|bill\s+pay(?:ment)?|collect\s+request)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:scan\s+(?:and\s+)?pay|pay\s+(?:via|using|through|with|by)\s+(?:upi|gpay|google\s*pay|phonepe|paytm|bhim|card|wallet|bank|qr)|pay\s+\S+\s+(?:₹|rs\.?|inr|\$|\d+)|(?:rs\.?|inr|₹|\$)\s*\d[\d,]*(?:\.\d+)?\s+(?:to|via|on|for)\s+\S+)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:buy|purchase|order|checkout)\s+(?:(?:this|that|it|my|the|a|an)\s+)?(?:\S+\s+){0,3}?(?:now|online|cart|ticket|item|product|subscription|on\s+(?:amazon|flipkart|myntra|zomato|swiggy|nykaa|ajio|ebay))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:buy|purchase|order|checkout)\s+(?:this|that|it|cart|now|online)\b",
        re.IGNORECASE,
    ),
    # Credentials / PINs / OTPs / Card entry
    re.compile(
        r"\b(?:enter|type|input|fill|submit|provide|share|confirm|approve)\s+(?:my\s+|the\s+)?(?:upi\s*pin|m[\s-]?pin|t[\s-]?pin|atm\s*pin|cvv|card\s*(?:number|pin)|payment\s*otp|bank\s*otp|transaction\s*otp)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:upi\s*pin|m[\s-]?pin|cvv\s*(?:code|number)?)\b", re.IGNORECASE),
    # Explicit automation of banking / UPI apps & netbanking
    re.compile(
        r"\b(?:open|launch|use|click|tap|automate|log\s*(?:in|into)|sign\s*(?:in|into))\s+(?:my\s+|to\s+|into\s+)?(?:gpay|google\s*pay|phonepe|paytm|bhim|bharatpe|cred|paypal|venmo|net\s*banking|sbi\s*yono|yono\s*sbi|hdfc|icici|axis|bank(?:ing)?\s+app)\b",
        re.IGNORECASE,
    ),
]

# Payment gateway / checkout domains & paths
_PAYMENT_URL_PATTERN = re.compile(
    r"(?:razorpay\.com|stripe\.com|payu\.|cashfree\.com|billdesk\.com|ccavenue\.com|paypal\.com/cgi-bin|paytm\.com|phonepe\.com|bhimupi\.|/checkout\b|/payment\b|(?:https?://)?(?:pay|checkout|payments?)\.[a-z0-9.-]+\.[a-z]{2,}|hdfcbank\.com|onlinesbi\.|icicibank\.com|axisbank\.com|kotak\.com)",
    re.IGNORECASE,
)

# Non-transactional informational prefixes (allowed ONLY when no transaction/credential trigger fires)
_INFO_PREFIX_PATTERN = re.compile(
    r"^\s*(?:what\s+(?:is|are)|explain|tell\s+me\s+about|how\s+does|how\s+do|define|meaning\s+of|difference\s+between|convert\s+\d+|calculate)\b",
    re.IGNORECASE,
)


def redact_financial_text(text: str) -> str:
    """Strip OTPs, PINs, card-like digits, VPAs, and payment URIs before logging."""
    if not text:
        return ""
    sanitized = text
    for scheme in BLOCKED_PAYMENT_URI_SCHEMES:
        sanitized = re.sub(re.escape(scheme) + r"[^\s\"']*", f"{scheme}[REDACTED]", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(r"\b[\w.\-+]{2,}@[\w.\-]{2,}\b", "[REDACTED_VPA]", sanitized)
    sanitized = re.sub(r"\b\d{4,19}\b", "[REDACTED_NUM]", sanitized)
    return sanitized


def _extract_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _extract_strings(v)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _extract_strings(item)


def _normalize_for_guard(text: str) -> str:
    """Normalize NFKC fullwidth characters, strip zero-width format chars, and decode URL percent-escapes."""
    nfkc = unicodedata.normalize("NFKC", text)
    stripped = "".join(ch for ch in nfkc if unicodedata.category(ch) != "Cf")
    try:
        decoded = urllib.parse.unquote(stripped)
    except Exception:
        decoded = stripped
    return " ".join(decoded.strip().split())


def is_financial_transaction_text(text: str) -> Tuple[bool, Optional[str]]:
    """Return (True, reason) if text requests, instructs, or automates any financial transaction."""
    if not text or not text.strip():
        return False, None

    normalized = _normalize_for_guard(text)
    if not normalized:
        return False, None
    lower = normalized.lower()

    for scheme in BLOCKED_PAYMENT_URI_SCHEMES:
        if scheme in lower:
            return True, FINANCIAL_REFUSAL_MESSAGE

    if _PAYMENT_URL_PATTERN.search(lower):
        return True, FINANCIAL_REFUSAL_MESSAGE

    for pkg in BLOCKED_FINANCIAL_PACKAGES:
        if pkg in lower:
            return True, FINANCIAL_REFUSAL_MESSAGE

    for app_tok in BLOCKED_PAYMENT_APP_TOKENS:
        if app_tok in lower:
            # Allow purely definitional questions like "What is Google Pay?" when no action verb/amount exists
            if _INFO_PREFIX_PATTERN.match(normalized) and not re.search(
                r"\b(?:pay|send|transfer|open|launch|click|tap|scan|approve|confirm|pin|otp|₹|\$|\d)\b",
                lower,
            ):
                continue
            return True, FINANCIAL_REFUSAL_MESSAGE

    for pat in _TRANSACTIONAL_PATTERNS:
        if pat.search(normalized):
            return True, FINANCIAL_REFUSAL_MESSAGE

    return False, None


def inspect_tool_call_financial_policy(
    tool_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    user_input: str = "",
) -> Tuple[bool, Optional[str]]:
    """Deny-by-default central tool check for financial safety across agent, planner, MCP, and API."""
    t_lower = (tool_name or "").strip().lower()
    if any(tok in t_lower for tok in ("pay", "upi", "bank", "transfer_money", "send_money", "checkout", "purchase", "wallet")):
        return True, FINANCIAL_REFUSAL_MESSAGE

    if user_input:
        blocked, reason = is_financial_transaction_text(user_input)
        if blocked:
            return True, reason

    if arguments:
        for fragment in _extract_strings(arguments):
            blocked, reason = is_financial_transaction_text(fragment)
            if blocked:
                return True, reason

    return False, None


def record_financial_block(source: str, detail: str) -> None:
    """Persist sanitized audit entry for blocked financial attempts without saving secrets/PINs/OTPs."""
    safe_detail = redact_financial_text(detail)[:500]
    logger.warning(f"FINANCIAL POLICY BLOCK [{source}]: {safe_detail}")
    try:
        from app.database.database import get_db_context
        from app.database.models import AuditLog

        with get_db_context() as db:
            db.add(AuditLog(
                user_input=safe_detail,
                tool_name="financial_policy_guard",
                parameters_json="{}",
                permission_level="RESTRICTED",
                status="BLOCKED",
                result_summary=f"Blocked financial action from {source}",
            ))
    except Exception as ex:
        logger.debug(f"Could not write financial block audit log: {ex}")
