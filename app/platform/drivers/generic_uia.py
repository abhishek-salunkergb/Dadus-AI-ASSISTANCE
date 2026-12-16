"""Generic Windows UI Automation driver supporting arbitrary desktop applications."""
from __future__ import annotations

import logging
import os
import subprocess
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.platform.drivers.base import (
    BaseAppDriver,
    DriverExecutionResult,
    DriverHealth,
    EntityCandidate,
)
from app.platform.uia_windows import (
    UIA_BUTTON,
    UIA_DOCUMENT,
    UIA_EDIT,
    UIA_LIST_ITEM,
    UIA_MENU_ITEM,
    UIA_TEXT,
    UIAElementInfo,
    WindowMatch,
    uia_client,
)
from app.security.financial_guard import is_financial_transaction_text
from app.tools.base import ExecutionStatus

logger = logging.getLogger("DADUS.Drivers.GenericUIA")


class GenericWindowsUIADriver(BaseAppDriver):
    """Reuses Windows UI Automation to inspect, search, and interact with arbitrary desktop apps."""

    interface_tier = "desktop_uia"
    capabilities = ("desktop_ui_automation", "edit_text", "read_screen")
    supports_autonomous_send = False
    supports_verification = True

    def __init__(
        self,
        *,
        app_id: str = "generic_uia",
        display_name: str = "Desktop Application",
        process_names: Optional[Sequence[str]] = None,
        window_title_contains: Optional[str] = None,
        class_names: Optional[Sequence[str]] = None,
        launch_target: Optional[str] = None,
    ) -> None:
        self.app_id = app_id
        self.display_name = display_name
        self.process_names = list(process_names or [])
        self.window_title_contains = window_title_contains
        self.class_names = list(class_names or [])
        self.launch_target = launch_target

    def _find_app_windows(self) -> List[WindowMatch]:
        wins = uia_client.find_windows(
            title_contains=self.window_title_contains,
            process_names=self.process_names or None,
            class_names=self.class_names or None,
        )
        if not wins and not self.process_names and self.display_name and self.display_name != "Desktop Application":
            wins = uia_client.find_windows(title_contains=self.display_name)
        return wins

    def _launch_app_if_needed(self) -> bool:
        from app.tools.apps import AppDetector

        target = self.launch_target
        if not target and self.app_id not in ("generic_uia", ""):
            found = AppDetector.find_app(self.app_id) or AppDetector.find_app(self.display_name)
            if found:
                target = f"shell:AppsFolder\\{found.app_id}" if found.app_id else (found.protocol_uri or found.executable_or_path)
        if not target:
            return False
        try:
            if target.lower().startswith("shell:appsfolder\\") or ":" in target[:20] and not os.path.exists(target):
                os.startfile(target)
            elif os.path.exists(target):
                if target.lower().endswith(".lnk"):
                    os.startfile(target)
                else:
                    subprocess.Popen([target], shell=False)
            else:
                os.startfile(target)
        except Exception as ex:
            logger.debug(f"Launch failed for {self.display_name} ({target}): {ex}")
            return False

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self._find_app_windows():
                return True
            time.sleep(0.2)
        return False

    def _get_or_launch_window(self, launch_if_needed: bool = False) -> Tuple[Optional[WindowMatch], Optional[str]]:
        if not uia_client.is_available():
            return None, "Windows UI Automation is unavailable on this host."
        wins = self._find_app_windows()
        if not wins and launch_if_needed:
            self._launch_app_if_needed()
            wins = self._find_app_windows()
        if not wins:
            return None, f"{self.display_name} window is not open."
        # Guard against inspecting or driving financial windows
        for w in wins:
            is_fin, reason = is_financial_transaction_text(w.title)
            if is_fin:
                return None, reason or "Financial window automation is permanently prohibited."
        # Prefer largest visible window area
        wins.sort(key=lambda w: max(0, (w.rect[2] - w.rect[0]) * (w.rect[3] - w.rect[1])), reverse=True)
        return wins[0], None

    def probe(self, *, launch_if_needed: bool = False) -> DriverHealth:
        from app.tools.apps import AppDetector

        app_info = AppDetector.find_app(self.app_id) or AppDetector.find_app(self.display_name)
        installed = bool(app_info or self.launch_target or self._find_app_windows())
        win, err = self._get_or_launch_window(launch_if_needed=launch_if_needed)
        return DriverHealth(
            app_id=self.app_id,
            display_name=self.display_name,
            installed=installed,
            running=win is not None,
            authenticated=win is not None,
            interface_tier=self.interface_tier,
            supports_autonomous_execution=win is not None,
            supports_verification=self.supports_verification,
            window_title=win.title if win else None,
            reason=err,
        )

    def inspect_context(self) -> DriverExecutionResult:
        win, err = self._get_or_launch_window(launch_if_needed=False)
        if not win:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=err or f"Boss, {self.display_name} is not currently open.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="WINDOW_NOT_FOUND",
            )

        elements = uia_client.snapshot_tree(
            win.hwnd,
            max_nodes=250,
            control_types=[UIA_EDIT, UIA_DOCUMENT, UIA_BUTTON, UIA_LIST_ITEM, UIA_MENU_ITEM, UIA_TEXT],
            read_values=True,
        )
        controls: List[Dict[str, Any]] = []
        text_excerpts: List[str] = []
        for el in elements:
            if el.is_password:
                continue
            combined = f"{el.name} {el.value or ''}"
            is_fin, _ = is_financial_transaction_text(combined)
            if is_fin:
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.BLOCKED,
                    message="Boss, inspecting or interacting with financial screens is permanently blocked.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="FINANCIAL_ACTION_PROHIBITED",
                )
            if el.control_type in (UIA_EDIT, UIA_DOCUMENT) and el.value:
                text_excerpts.append(el.value[:600])
            if el.control_type in (UIA_EDIT, UIA_DOCUMENT, UIA_BUTTON, UIA_LIST_ITEM) and (el.name or el.automation_id):
                if len(controls) < 25:
                    controls.append(el.to_public_dict())

        return DriverExecutionResult(
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Inspected {win.title}, boss ({len(controls)} interactive controls visible).",
            app_id=self.app_id,
            app_name=self.display_name,
            interface_tier=self.interface_tier,
            data={
                "window_title": win.title,
                "process_name": win.process_name,
                "controls": controls,
                "text_excerpt": "\n".join(text_excerpts)[:1200] if text_excerpts else "",
            },
        )

    def search_entities(self, query: str, kind: str = "any", limit: int = 6) -> Tuple[List[EntityCandidate], Optional[str]]:
        win, err = self._get_or_launch_window(launch_if_needed=False)
        if not win:
            return [], err

        q_low = (query or "").strip().lower()
        elements = uia_client.snapshot_tree(
            win.hwnd,
            max_nodes=350,
            control_types=[UIA_LIST_ITEM, UIA_BUTTON, UIA_MENU_ITEM, UIA_EDIT, UIA_DOCUMENT, UIA_TEXT],
            read_values=False,
        )
        candidates: List[EntityCandidate] = []
        seen = set()
        for idx, el in enumerate(elements):
            if el.is_password:
                continue
            label = (el.name or el.automation_id or "").strip()
            if not label:
                continue
            if q_low and q_low not in label.lower() and q_low not in (el.automation_id or "").lower():
                continue
            key = (label.lower(), el.control_type_name)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                EntityCandidate(
                    entity_id=f"uia:{win.hwnd}:{idx}",
                    display_name=label[:120],
                    app_id=self.app_id,
                    source="generic_uia",
                    secondary=el.control_type_name,
                    metadata={"automation_id": el.automation_id, "rect": list(el.rect)},
                )
            )
            if len(candidates) >= limit:
                break
        return candidates, None

    def _find_editable_element(self, hwnd: int, target: Optional[str] = None) -> Optional[UIAElementInfo]:
        elements = uia_client.snapshot_tree(
            hwnd,
            max_nodes=250,
            control_types=[UIA_DOCUMENT, UIA_EDIT],
            read_values=False,
        )
        enabled = [e for e in elements if e.is_enabled and not e.is_password and not e.is_offscreen]
        if not enabled:
            enabled = [e for e in elements if e.is_enabled and not e.is_password]
        if not enabled:
            return None
        if target:
            t_low = target.strip().lower()
            for el in enabled:
                if t_low in el.name.lower() or t_low in el.automation_id.lower() or t_low == el.control_type_name:
                    return el
        # Prefer largest area editable control (e.g. main editor pane)
        enabled.sort(key=lambda e: max(1, (e.rect[2] - e.rect[0]) * (e.rect[3] - e.rect[1])), reverse=True)
        return enabled[0]

    def _find_clickable_element(self, hwnd: int, target: str) -> Optional[UIAElementInfo]:
        t_low = (target or "").strip().lower()
        if not t_low:
            return None
        elements = uia_client.snapshot_tree(
            hwnd,
            max_nodes=350,
            control_types=[UIA_BUTTON, UIA_MENU_ITEM, UIA_LIST_ITEM],
            read_values=False,
        )
        exact = [e for e in elements if e.is_enabled and e.name.strip().lower() == t_low]
        if exact:
            return exact[0]
        partial = [e for e in elements if e.is_enabled and (t_low in e.name.lower() or t_low in e.automation_id.lower())]
        return partial[0] if partial else None

    def execute_action(
        self,
        action: str,
        *,
        target: Optional[str] = None,
        payload: Optional[str] = None,
        entity: Optional[EntityCandidate] = None,
    ) -> DriverExecutionResult:
        act = (action or "").strip().lower()
        if payload:
            is_fin, fin_reason = is_financial_transaction_text(payload)
            if is_fin:
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.BLOCKED,
                    message=fin_reason or "Financial input is permanently prohibited.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="FINANCIAL_ACTION_PROHIBITED",
                )

        if act == "inspect":
            return self.inspect_context()

        win, err = self._get_or_launch_window(launch_if_needed=(act == "focus"))
        if not win:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=err or f"Boss, {self.display_name} window was not found.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="WINDOW_NOT_FOUND",
            )

        if act == "focus":
            focused = uia_client.bring_window_to_foreground(win.hwnd)
            return DriverExecutionResult(
                success=focused,
                execution_status=ExecutionStatus.VERIFIED if focused else ExecutionStatus.STARTED,
                message=f"Focused {win.title}, boss." if focused else f"Attempted to bring {win.title} to front.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                data={"window_title": win.title, "focused": focused},
            )

        if act in ("type_text", "replace_text", "append_text"):
            if payload is None:
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message="Boss, no text was provided to enter.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="MISSING_PAYLOAD",
                )
            edit_el = self._find_editable_element(win.hwnd, target)
            if not edit_el:
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I couldn't locate an editable field inside {win.title}.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="CONTROL_NOT_FOUND",
                )
            clear = act in ("type_text", "replace_text")
            ok = uia_client.focus_and_set_text(win.hwnd, edit_el, payload, clear_existing=clear)
            if not ok:
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, failed to enter text into {win.title}.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="INPUT_FAILED",
                )
            time.sleep(0.12)
            readback = uia_client.read_element_text(edit_el)
            verified = bool(payload.strip() and payload.strip() in (readback or ""))
            status = ExecutionStatus.VERIFIED if verified else ExecutionStatus.UNKNOWN
            return DriverExecutionResult(
                success=True,
                execution_status=status,
                message=(
                    f"Entered and verified text in {win.title}, boss."
                    if verified
                    else f"Entered text into {win.title}, boss, though readback could not confirm the updated contents."
                ),
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                data={"window_title": win.title, "verified": verified, "readback_excerpt": (readback or "")[:300]},
            )

        if act == "click":
            if not target:
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message="Boss, specify which button or control to click.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="MISSING_TARGET",
                )
            btn = self._find_clickable_element(win.hwnd, target)
            if not btn:
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I couldn't find '{target}' in {win.title}.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="CONTROL_NOT_FOUND",
                )
            clicked = uia_client.click_element(btn, hwnd=win.hwnd)
            return DriverExecutionResult(
                success=clicked,
                execution_status=ExecutionStatus.EXECUTED if clicked else ExecutionStatus.FAILED,
                message=f"Clicked '{btn.name or target}' in {win.title}, boss." if clicked else f"Failed clicking '{target}'.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                data={"window_title": win.title, "control": btn.name or target},
            )

        if act == "press_key":
            sent = uia_client.press_key(payload or target or "", hwnd=win.hwnd)
            return DriverExecutionResult(
                success=sent,
                execution_status=ExecutionStatus.EXECUTED if sent else ExecutionStatus.FAILED,
                message=f"Sent key '{payload or target}' to {win.title}, boss." if sent else f"Unsupported or failed key '{payload or target}'.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error=None if sent else "KEY_PRESS_FAILED",
            )

        return DriverExecutionResult(
            success=False,
            execution_status=ExecutionStatus.UNSUPPORTED,
            message=f"Boss, action '{action}' is not supported by {self.display_name}.",
            app_id=self.app_id,
            app_name=self.display_name,
            interface_tier=self.interface_tier,
            error="UNSUPPORTED_ACTION",
        )
