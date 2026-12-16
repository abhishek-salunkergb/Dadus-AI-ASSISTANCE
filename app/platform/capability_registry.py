"""Application Capability Registry for DADUS.
Indexes available applications and integration channels by functional capability
rather than merely relying on application names.
"""
import logging
import threading
import time
from typing import Any, Dict, List, Optional
from app.platform.base import BasePlatformAdapter

logger = logging.getLogger("DADUS.CapabilityRegistry")

# Canonical ranking for interface reliability (higher is stronger/more verifiable)
INTERFACE_TIER_WEIGHTS: Dict[str, int] = {
    "native_api": 500,
    "os_protocol": 400,
    "desktop_uia": 300,
    "android_companion": 250,
    "browser_dom": 200,
    "web_client": 100,
    "draft_only": 50,
}


class CapabilityRegistry:
    """Central registry linking user intents to dynamically discovered application capabilities."""

    _CACHE_TTL_SECONDS = 60.0

    def __init__(self, platform_adapter: BasePlatformAdapter):
        self.platform_adapter = platform_adapter
        self._capabilities: Dict[str, List[Dict[str, Any]]] = {}
        self._last_refresh: float = 0.0
        self._lock = threading.Lock()
        self.refresh()

    def refresh(self, *, force: bool = False) -> None:
        """Query platform adapter to refresh discovered applications with thread-safe caching."""
        now = time.monotonic()
        if not force and self._capabilities and (now - self._last_refresh) < self._CACHE_TTL_SECONDS:
            return
        with self._lock:
            now = time.monotonic()
            if not force and self._capabilities and (now - self._last_refresh) < self._CACHE_TTL_SECONDS:
                return
            try:
                self._capabilities = self.platform_adapter.discover_capability_applications()
                self._last_refresh = now
                logger.info(f"Capability registry refreshed: {len(self._capabilities)} categories indexed.")
            except Exception as ex:
                logger.error(f"Error refreshing capability registry: {ex}")
                self._capabilities = {}

    def get_providers_for_capability(
        self,
        capability: str,
        *,
        only_available: bool = True,
    ) -> List[Dict[str, Any]]:
        """Return ranked providers for a normalized capability."""
        providers = list(self._capabilities.get(capability.lower(), []))
        if only_available:
            providers = [p for p in providers if p.get("is_available", False)]
        providers.sort(
            key=lambda p: (
                int(p.get("priority", 0)),
                INTERFACE_TIER_WEIGHTS.get(str(p.get("interface_tier", "")), 0),
                1 if p.get("is_running") else 0,
            ),
            reverse=True,
        )
        return providers

    def get_best_provider(self, capability: str) -> Optional[Dict[str, Any]]:
        """Returns the highest priority available application for a given capability."""
        ranked = self.get_providers_for_capability(capability, only_available=True)
        return ranked[0] if ranked else None

    def get_all_providers(self, capability: str) -> List[Dict[str, Any]]:
        """Returns all registered providers for a specific capability."""
        return self._capabilities.get(capability.lower(), [])

    def list_all_capabilities(self) -> Dict[str, List[Dict[str, Any]]]:
        """Returns the complete map of indexed capabilities and apps."""
        return self._capabilities

    def resolve_app(
        self,
        *,
        explicit_app: Optional[str] = None,
        capability: Optional[str] = None,
        preferred_app: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Resolve a provider strictly respecting explicit user app selection.
        If explicit_app is provided, ONLY matching providers are returned (never silently falls back).
        """
        self.refresh()
        pool = (
            self.get_providers_for_capability(capability, only_available=True)
            if capability
            else [p for plist in self._capabilities.values() for p in plist if p.get("is_available", False)]
        )
        if explicit_app:
            needle = explicit_app.strip().lower()
            for p in pool:
                pid = str(p.get("app_id") or "").lower()
                pname = str(p.get("app_name") or "").lower()
                if needle == pid or needle == pname or needle in pname:
                    return p
            return None

        if preferred_app:
            pref_low = preferred_app.strip().lower()
            for p in pool:
                pid = str(p.get("app_id") or "").lower()
                pname = str(p.get("app_name") or "").lower()
                if pref_low == pid or pref_low == pname or pref_low in pname:
                    return p

        return pool[0] if pool else None

    def summarize_for_prompt(self, max_categories: int = 10) -> str:
        """Produce a compact factual capability summary for Path B planning/LLM prompts."""
        self.refresh()
        lines: List[str] = []
        for cat in list(self._capabilities.keys())[:max_categories]:
            avail = [p for p in self._capabilities[cat] if p.get("is_available", False)]
            if not avail:
                continue
            labels = []
            for p in avail[:4]:
                tier = p.get("interface_tier") or p.get("integration_type") or "available"
                labels.append(f"{p.get('app_name')} [{tier}]")
            lines.append(f"- {cat}: {', '.join(labels)}")
        return "\n".join(lines)
