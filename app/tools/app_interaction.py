"""General-purpose application capability discovery, inspection, entity search, and UI interaction tools."""
from __future__ import annotations

import logging
from typing import Optional
from pydantic import BaseModel, Field

from app.security.permissions import PermissionLevel, permission_manager
from app.tools.base import BaseTool, ExecutionStatus, ToolResult

logger = logging.getLogger("DADUS.Tools.AppInteraction")


class DiscoverCapabilitiesInput(BaseModel):
    capability: Optional[str] = Field(
        default=None,
        description="Optional capability filter (e.g. 'messaging', 'email', 'browser', 'music', 'camera', 'desktop_ui_automation').",
    )


class DiscoverCapabilitiesTool(BaseTool):
    name = "discover_capabilities"
    description = "Dynamically discovers installed/running applications, active integrations, and supported execution interfaces by capability."
    permission_level = PermissionLevel.SAFE
    args_schema = DiscoverCapabilitiesInput

    def execute(self, capability: Optional[str] = None) -> ToolResult:
        from app.platform import capability_registry

        capability_registry.refresh(force=True)
        if capability and capability.strip():
            cat = capability.strip().lower()
            providers = capability_registry.get_providers_for_capability(cat, only_available=False)
            if not providers:
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.EXECUTED,
                    message=f"Boss, no applications are currently indexed under capability '{cat}'.",
                    data={"capability": cat, "providers": []},
                )
            lines = [
                f"{p.get('app_name')} [{p.get('interface_tier') or p.get('integration_type')}]"
                f"{' (running)' if p.get('is_running') else ''}"
                for p in providers
            ]
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Boss, discovered {len(providers)} provider(s) for {cat}: {', '.join(lines)}.",
                data={"capability": cat, "providers": providers},
            )

        all_caps = capability_registry.list_all_capabilities()
        summary = capability_registry.summarize_for_prompt(max_categories=12)
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Boss, discovered capabilities across {len(all_caps)} categories:\n{summary}",
            data={"capabilities": all_caps},
        )


class SearchAppEntitiesInput(BaseModel):
    app_name: str = Field(description="Application name or ID to search inside (e.g. 'WhatsApp', 'Telegram', 'Notepad')")
    query: str = Field(description="Search query (e.g. contact name, chat name, button or menu text)")
    entity_kind: str = Field(default="any", description="Entity kind: 'contact', 'chat', 'control', or 'any'")


class SearchAppEntitiesTool(BaseTool):
    name = "search_app_entities"
    description = "Searches live entities (contacts, chats, UI controls) inside a running or installed desktop application."
    permission_level = PermissionLevel.SAFE
    args_schema = SearchAppEntitiesInput

    def execute(self, app_name: str, query: str, entity_kind: str = "any") -> ToolResult:
        if not permission_manager.is_permitted("app_control"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message="Boss, Application Control permission is disabled in DADUS settings.",
                error="PERMISSION_DENIED",
            )

        from app.platform.drivers.broker import app_capability_broker

        driver = app_capability_broker.get_driver(app_name)
        candidates, err = driver.search_entities(query, kind=entity_kind, limit=6)
        if err and not candidates:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=err,
                error="APP_ENTITY_SEARCH_FAILED",
            )
        if not candidates:
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Boss, I searched {driver.display_name} for '{query}' and found no matches.",
                data={"app_name": driver.display_name, "query": query, "candidates": []},
            )

        labels = [c.format_option(i + 1) for i, c in enumerate(candidates)]
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Boss, found {len(candidates)} match(es) in {driver.display_name}: {', '.join(labels)}",
            data={"app_name": driver.display_name, "query": query, "candidates": [c.to_dict() for c in candidates]},
        )


class InspectAppInput(BaseModel):
    app_name: str = Field(description="Application name or window title to inspect safely (non-financial)")


class InspectAppTool(BaseTool):
    name = "inspect_app"
    description = "Safely reads visible text and enabled controls from a non-financial desktop application window via UI Automation."
    permission_level = PermissionLevel.SAFE
    args_schema = InspectAppInput

    def execute(self, app_name: str) -> ToolResult:
        if not permission_manager.is_permitted("app_control"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message="Boss, Application Control permission is disabled in DADUS settings.",
                error="PERMISSION_DENIED",
            )

        from app.platform.drivers.broker import app_capability_broker

        driver = app_capability_broker.get_driver(app_name)
        outcome = driver.inspect_context()
        return ToolResult(
            tool_name=self.name,
            success=outcome.success,
            execution_status=outcome.execution_status,
            message=outcome.message,
            data=outcome.data,
            error=outcome.error,
        )


class InteractWithAppInput(BaseModel):
    app_name: str = Field(description="Target desktop application (e.g. 'Notepad', 'WhatsApp', 'Calculator', 'Google Chrome')")
    action: str = Field(description="Action: 'focus', 'type_text', 'replace_text', 'append_text', 'click', 'press_key'")
    target: Optional[str] = Field(default=None, description="Target UI control name/label/automationId (optional for main editor/focus)")
    payload: Optional[str] = Field(default=None, description="Text to enter or key to press (e.g. 'enter', 'ctrl+f')")


class InteractWithAppTool(BaseTool):
    name = "app_interact"
    description = (
        "Executes verified UI Automation actions inside any non-financial desktop application "
        "(focus window, enter/replace text with readback check, click named control, press key). Mutating actions require confirmation."
    )
    permission_level = PermissionLevel.CONFIRMATION_REQUIRED
    args_schema = InteractWithAppInput

    def execute(
        self,
        app_name: str,
        action: str,
        target: Optional[str] = None,
        payload: Optional[str] = None,
    ) -> ToolResult:
        if not permission_manager.is_permitted("app_control"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.BLOCKED,
                message="Boss, Application Control permission is disabled in DADUS settings.",
                error="PERMISSION_DENIED",
            )

        from app.platform.drivers.broker import app_capability_broker

        driver = app_capability_broker.get_driver(app_name)
        outcome = driver.execute_action(action, target=target, payload=payload)
        return ToolResult(
            tool_name=self.name,
            success=outcome.success,
            execution_status=outcome.execution_status,
            message=outcome.message,
            data=outcome.data,
            error=outcome.error,
            needs_clarification=outcome.needs_clarification,
            clarification_type=outcome.clarification_type,
            options=outcome.options,
        )
