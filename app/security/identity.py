"""Voice identity and user authorization layer for DADUS.
Prepares speaker verification abstraction while ensuring voice alone
never bypasses operating system authentication.
"""
from typing import Optional, Dict, Any
from dataclasses import dataclass
import logging

logger = logging.getLogger("DADUS.Identity")

@dataclass
class UserProfile:
    """Represents an authorized user profile."""
    user_id: str
    display_name: str
    role: str  # "owner", "family", "guest"
    voiceprint_enrolled: bool = False

class IdentityManager:
    """Manages user profiles and speaker identity checks."""

    def __init__(self):
        # Default owner profile (the Boss)
        self._primary_user = UserProfile(
            user_id="user_owner_01",
            display_name="Boss",
            role="owner",
            voiceprint_enrolled=False
        )
        self._profiles: Dict[str, UserProfile] = {
            self._primary_user.user_id: self._primary_user
        }

    def get_primary_user(self) -> UserProfile:
        """Return the default primary user profile."""
        return self._primary_user

    def verify_speaker(self, audio_data: Optional[bytes] = None) -> Dict[str, Any]:
        """
        Verify speaker identity based on audio sample.
        No speaker-embedding model is currently configured, so this method NEVER fabricates
        a verified=True result. Sensitive operations must rely on explicit OS/UI confirmation.
        """
        if not audio_data:
            return {
                "verified": False,
                "confidence": 0.0,
                "status": "NO_AUDIO",
                "user": None,
                "note": "No audio sample provided for speaker verification."
            }

        if not self._primary_user.voiceprint_enrolled:
            return {
                "verified": False,
                "confidence": 0.0,
                "status": "NOT_CONFIGURED",
                "user": None,
                "note": "No voiceprint is enrolled; speaker verification is not configured."
            }

        return {
            "verified": False,
            "confidence": 0.0,
            "status": "UNSUPPORTED",
            "user": None,
            "note": "No speaker-verification model is installed; cannot authorize via voiceprint."
        }

identity_manager = IdentityManager()
