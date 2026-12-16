"""Telegram Desktop driver for DADUS (honest Qt/UIA detection and guarded fallback)."""
from __future__ import annotations

import logging
import time
from typing import List, Optional, Tuple

from app.platform.drivers.base import DriverExecutionResult, DriverHealth, EntityCandidate
from app.platform.drivers.generic_uia import GenericWindowsUIADriver
from app.platform.uia_windows import UIA_EDIT, UIA_LIST_ITEM, UIA_TEXT, uia_client
from app.security.financial_guard import is_financial_transaction_text
from app.tools.base import ExecutionStatus

logger = logging.getLogger("DADUS.Drivers.TelegramDesktop")


class TelegramDesktopDriver(GenericWindowsUIADriver):
    """Discovers Telegram Desktop and exposes honest search/send capabilities without silent cross-app fallback."""

    app_id = "telegram"
    display_name = "Telegram Desktop"
    capabilities = ("send_message", "search_contacts", "messaging", "read_screen")
    interface_tier = "desktop_uia"
    supports_autonomous_send = False
    supports_verification = True

    def __init__(self) -> None:
        super().__init__(
            app_id="telegram",
            display_name="Telegram Desktop",
            process_names=["Telegram"],
            window_title_contains="Telegram",
            launch_target=r"shell:AppsFolder\Telegram.TelegramDesktop",
        )

    def probe(self, *, launch_if_needed: bool = False) -> DriverHealth:
        from app.tools.apps import AppDetector

        app_info = AppDetector.find_app("telegram") or AppDetector.find_app("telegram desktop")
        installed = bool(app_info or self._find_app_windows())
        win, err = self._get_or_launch_window(launch_if_needed=launch_if_needed)
        if not win:
            return DriverHealth(
                app_id=self.app_id,
                display_name=self.display_name,
                installed=installed,
                running=False,
                authenticated=False,
                interface_tier=self.interface_tier,
                supports_autonomous_execution=False,
                supports_verification=False,
                reason=err or "Telegram Desktop is not running.",
            )

        elems = uia_client.snapshot_tree(win.hwnd, max_nodes=160, control_types=[UIA_EDIT, UIA_TEXT])
        locked = any("passcode" in (e.name or "").lower() or "start messaging" in (e.name or "").lower() for e in elems)
        return DriverHealth(
            app_id=self.app_id,
            display_name=self.display_name,
            installed=installed,
            running=True,
            authenticated=not locked,
            interface_tier=self.interface_tier,
            supports_autonomous_execution=not locked and len(elems) > 0,
            supports_verification=len(elems) > 0,
            window_title=win.title,
            reason="Telegram Desktop appears locked or awaiting sign-in." if locked else None,
        )

    def search_entities(self, query: str, kind: str = "contact", limit: int = 6) -> Tuple[List[EntityCandidate], Optional[str]]:
        win, err = self._get_or_launch_window(launch_if_needed=True)
        if not win:
            return [], err or "Telegram Desktop is not running or accessible."

        uia_client.bring_window_to_foreground(win.hwnd, wait_s=0.2)
        uia_client.press_key("ctrl+f", hwnd=win.hwnd)
        time.sleep(0.2)
        elems = uia_client.snapshot_tree(win.hwnd, max_nodes=200, control_types=[UIA_EDIT])
        if elems:
            uia_client.focus_and_set_text(win.hwnd, elems[0], query.strip(), clear_existing=True)
            time.sleep(0.5)

        snap = uia_client.snapshot_tree(win.hwnd, max_nodes=250, control_types=[UIA_LIST_ITEM, UIA_TEXT])
        q_low = query.strip().lower()
        candidates: List[EntityCandidate] = []
        seen = set()
        for idx, el in enumerate(snap):
            lbl = (el.name or "").strip()
            if not lbl or (q_low and q_low not in lbl.lower()):
                continue
            if lbl.lower() in seen:
                continue
            seen.add(lbl.lower())
            candidates.append(
                EntityCandidate(
                    entity_id=f"tg:{idx}:{lbl}",
                    display_name=lbl,
                    app_id=self.app_id,
                    source="telegram_uia",
                    secondary="Telegram",
                    metadata={"rect": list(el.rect)},
                )
            )
            if len(candidates) >= limit:
                break
        return candidates, None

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
                    message=fin_reason or "Financial transactions are permanently prohibited.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="FINANCIAL_ACTION_PROHIBITED",
                )
        if act in ("inspect", "focus", "click", "press_key", "type_text"):
            return super().execute_action(act, target=target, payload=payload, entity=entity)

        health = self.probe(launch_if_needed=True)
        if not health.running or not health.authenticated:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=health.reason or "Boss, Telegram Desktop is not signed in or accessible.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="TELEGRAM_UNAVAILABLE",
            )

        # Qt Desktop windows may not expose reliable recipient-header + bubble verification;
        # avoid claiming sent without verification unless an accessible window & entities are confirmed.
        return DriverExecutionResult(
            success=False,
            execution_status=ExecutionStatus.UNSUPPORTED,
            message=(
                "Boss, Telegram Desktop is installed, but verified autonomous send/delivery confirmation is "
                "not yet supported without a Telegram MTProto/Bot session (I opened Telegram instead of guessing)."
            ),
            app_id=self.app_id,
            app_name=self.display_name,
            interface_tier=self.interface_tier,
            error="UNSUPPORTED_VERIFIED_SEND",
        )
