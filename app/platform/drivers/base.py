"""Abstract driver contracts shared across desktop, web, API, and companion adapters."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

from app.tools.base import ExecutionStatus


@dataclass
class DriverHealth:
    """Live runtime health and authentication state of an application driver."""
    app_id: str
    display_name: str
    installed: bool
    running: bool
    authenticated: bool
    interface_tier: str
    supports_autonomous_execution: bool
    supports_verification: bool
    window_title: Optional[str] = None
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class EntityCandidate:
    """Normalized in-app entity discovered dynamically (contact, chat, control, item)."""
    entity_id: str
    display_name: str
    app_id: str
    source: str  # whatsapp_uia, telegram_uia, sqlite_contacts, android_contacts, generic_uia
    secondary: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def format_option(self, index_1: int) -> str:
        detail = f" ({self.secondary})" if self.secondary else ""
        return f"{index_1}: {self.display_name}{detail}"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DriverExecutionResult:
    """Structured outcome returned by application drivers and the shared broker."""
    success: bool
    execution_status: ExecutionStatus
    message: str
    app_id: str
    app_name: str
    interface_tier: str
    data: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    needs_clarification: bool = False
    clarification_type: Optional[str] = None
    options: Optional[List[str]] = None


class BaseAppDriver(ABC):
    """Unified interface implemented by generic and specialized application drivers."""

    app_id: str = "generic"
    display_name: str = "Application"
    capabilities: Tuple[str, ...] = ()
    interface_tier: str = "desktop_uia"
    supports_autonomous_send: bool = False
    supports_verification: bool = False

    @abstractmethod
    def probe(self, *, launch_if_needed: bool = False) -> DriverHealth:
        """Check whether the app is installed, running, and logged in/usable."""
        raise NotImplementedError

    @abstractmethod
    def search_entities(self, query: str, kind: str = "any", limit: int = 6) -> Tuple[List[EntityCandidate], Optional[str]]:
        """Search live application entities (contacts, chats, UI items). Returns (candidates, error_or_reason)."""
        raise NotImplementedError

    @abstractmethod
    def inspect_context(self) -> DriverExecutionResult:
        """Read safe non-financial context and interactive controls from the application."""
        raise NotImplementedError

    @abstractmethod
    def execute_action(
        self,
        action: str,
        *,
        target: Optional[str] = None,
        payload: Optional[str] = None,
        entity: Optional[EntityCandidate] = None,
    ) -> DriverExecutionResult:
        """Execute a concrete application action with truthful verification."""
        raise NotImplementedError
