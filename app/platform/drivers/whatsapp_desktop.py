"""WhatsApp Desktop (Microsoft Store WebView2) UI Automation driver for DADUS."""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from app.platform.drivers.base import (
    DriverExecutionResult,
    DriverHealth,
    EntityCandidate,
)
from app.platform.drivers.generic_uia import GenericWindowsUIADriver
from app.platform.uia_windows import (
    UIA_BUTTON,
    UIA_DATA_ITEM,
    UIA_DOCUMENT,
    UIA_EDIT,
    UIA_GROUP,
    UIA_LIST_ITEM,
    UIA_PANE,
    UIA_TEXT,
    UIAElementInfo,
    WindowMatch,
    uia_client,
)
from app.security.financial_guard import is_financial_transaction_text
from app.tools.base import ExecutionStatus

logger = logging.getLogger("DADUS.Drivers.WhatsAppDesktop")

WHATSAPP_STORE_APPID = r"shell:AppsFolder\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"

_IGNORED_AUTOMATION_IDS = {
    "Close", "Minimize", "Restore", "Maximize",
    "all-filter", "additional-filters", "unread-filter",
    "favorites-filter", "groups-filter", "label_item_1", "label_item_2",
}

_IGNORED_LABELS = {
    "all", "unread", "favorites", "favourites", "groups", "chats",
    "contacts", "messages", "ask meta ai or search", "search or start a new chat",
    "new chat", "menu", "filters", "chat filters", "archived",
    "close", "minimize", "maximize", "restore",
}


class WhatsAppDesktopUIADriver(GenericWindowsUIADriver):
    """Drives the native Store WhatsApp Desktop WebView2 window using Windows UIA."""

    app_id = "whatsapp"
    display_name = "WhatsApp Desktop"
    capabilities = ("send_message", "search_contacts", "messaging", "read_screen")
    interface_tier = "desktop_uia"
    supports_autonomous_send = True
    supports_verification = True

    def __init__(self) -> None:
        super().__init__(
            app_id="whatsapp",
            display_name="WhatsApp Desktop",
            process_names=["WhatsApp.Root", "WhatsApp"],
            window_title_contains="WhatsApp",
            class_names=["WinUIDesktopWin32WindowClass", "ApplicationFrameWindow"],
            launch_target=WHATSAPP_STORE_APPID,
        )

    def _find_search_box(self, elements: List[UIAElementInfo], win: WindowMatch) -> Optional[UIAElementInfo]:
        w_left, _, w_right, _ = win.rect
        mid_x = w_left + max(1, (w_right - w_left)) * 0.45
        edits = [e for e in elements if e.control_type in (UIA_EDIT, UIA_DOCUMENT) and e.is_enabled and not e.is_password]
        for el in edits:
            low_name = el.name.lower()
            if "search" in low_name or "new chat" in low_name or "find" in low_name:
                return el
        # Fallback: editable control in left sidebar
        sidebar_edits = [e for e in edits if ((e.rect[0] + e.rect[2]) / 2.0) <= mid_x]
        if sidebar_edits:
            sidebar_edits.sort(key=lambda e: e.rect[1])
            return sidebar_edits[0]
        return None

    def _find_composer_box(
        self,
        elements: List[UIAElementInfo],
        win: WindowMatch,
        search_box: Optional[UIAElementInfo] = None,
    ) -> Optional[UIAElementInfo]:
        w_left, w_top, w_right, w_bottom = win.rect
        mid_x = w_left + max(1, (w_right - w_left)) * 0.35
        edits = [e for e in elements if e.control_type in (UIA_EDIT, UIA_DOCUMENT) and e.is_enabled and not e.is_password]
        for el in edits:
            low = el.name.lower()
            if "search" in low or "new chat" in low:
                continue
            if "type a message" in low or "message" in low:
                return el
        # Right-pane, lower-half edit box distinct from search box
        candidates = []
        for el in edits:
            if search_box and el.rect == search_box.rect and el.name == search_box.name:
                continue
            cx = (el.rect[0] + el.rect[2]) / 2.0
            cy = (el.rect[1] + el.rect[3]) / 2.0
            if cx >= mid_x and cy >= (w_top + max(1, (w_bottom - w_top)) * 0.55):
                candidates.append(el)
        if candidates:
            candidates.sort(key=lambda e: e.rect[1], reverse=True)
            return candidates[0]
        return None

    def _is_login_required(self, elements: List[UIAElementInfo]) -> bool:
        for el in elements[:120]:
            low = el.name.lower()
            if any(tok in low for tok in ("scan the qr", "link with phone number", "steps to log in", "use whatsapp on your phone to scan")):
                return True
        return False

    def _doc_root(self, hwnd: int) -> Any:
        finder = getattr(uia_client, "find_first_document", None)
        return finder(hwnd) if callable(finder) else None

    def probe(self, *, launch_if_needed: bool = False) -> DriverHealth:
        win, err = self._get_or_launch_window(launch_if_needed=launch_if_needed)
        if not win:
            from app.tools.apps import AppDetector
            installed = bool(AppDetector.find_app("whatsapp"))
            return DriverHealth(
                app_id=self.app_id,
                display_name=self.display_name,
                installed=installed,
                running=False,
                authenticated=False,
                interface_tier=self.interface_tier,
                supports_autonomous_execution=False,
                supports_verification=True,
                reason=err or "WhatsApp Desktop is not running.",
            )

        installed = True
        doc = self._doc_root(win.hwnd)
        kw = {"root_element": doc} if doc is not None else {}
        edit_els = uia_client.snapshot_tree(win.hwnd, max_nodes=12, control_types=[UIA_EDIT], max_scan=200, **kw)
        search_el = self._find_search_box(edit_els, win)

        if not search_el:
            text_els = uia_client.snapshot_tree(win.hwnd, max_nodes=60, control_types=[UIA_TEXT, UIA_BUTTON], max_scan=400, **kw)
            if self._is_login_required(text_els):
                return DriverHealth(
                    app_id=self.app_id,
                    display_name=self.display_name,
                    installed=installed,
                    running=True,
                    authenticated=False,
                    interface_tier=self.interface_tier,
                    supports_autonomous_execution=False,
                    supports_verification=True,
                    window_title=win.title,
                    reason="WhatsApp Desktop is waiting for QR / account linking.",
                )
            if launch_if_needed or (doc is None and len(text_els) <= 10):
                uia_client.bring_window_to_foreground(win.hwnd, wait_s=0.65)
                doc = self._doc_root(win.hwnd)
                kw = {"root_element": doc} if doc is not None else {}
                edit_els = uia_client.snapshot_tree(win.hwnd, max_nodes=12, control_types=[UIA_EDIT], max_scan=200, **kw)
                search_el = self._find_search_box(edit_els, win)

        has_search = search_el is not None
        return DriverHealth(
            app_id=self.app_id,
            display_name=self.display_name,
            installed=installed,
            running=True,
            authenticated=has_search,
            interface_tier=self.interface_tier,
            supports_autonomous_execution=has_search,
            supports_verification=True,
            window_title=win.title,
            reason=None if has_search else "WhatsApp search control not yet ready.",
        )

    def _find_app_windows(self) -> List[WindowMatch]:
        wins = super()._find_app_windows()
        if not wins:
            # Handle tray-hidden WhatsApp Desktop (WinUIDesktopWin32WindowClass with ShowWindow=SW_HIDE)
            hidden = uia_client.find_windows(
                title_contains="WhatsApp",
                process_names=self.process_names,
                class_names=["WinUIDesktopWin32WindowClass"],
                include_hidden=True,
            )
            if hidden:
                return hidden
        return wins

    def _get_or_launch_window(self, launch_if_needed: bool = False) -> Tuple[Optional[WindowMatch], Optional[str]]:
        win, err = super()._get_or_launch_window(launch_if_needed=launch_if_needed)
        if win and launch_if_needed:
            try:
                import win32gui
                if not win32gui.IsWindowVisible(win.hwnd):
                    uia_client.bring_window_to_foreground(win.hwnd, wait_s=0.45)
            except Exception:
                pass
        return win, err

    def _extract_sidebar_candidates(
        self,
        elements: List[UIAElementInfo],
        win: WindowMatch,
        query: str,
        search_box: Optional[UIAElementInfo],
        limit: int = 6,
    ) -> List[EntityCandidate]:
        w_left, w_top, w_right, w_bottom = win.rect
        sidebar_right = w_left + max(1, (w_right - w_left)) * 0.44
        min_y = (search_box.rect[3] + 4) if search_box and search_box.rect[3] > 0 else (w_top + 110)
        q_low = (query or "").strip().lower()
        q_tokens = [tok for tok in re.split(r"\s+", q_low) if len(tok) >= 2]

        # Collect interactive sidebar row items sorted top-to-bottom
        row_elems: List[UIAElementInfo] = []
        for el in elements:
            if el.is_offscreen or el.is_password:
                continue
            if el.automation_id in _IGNORED_AUTOMATION_IDS:
                continue
            if el.control_type not in (UIA_DATA_ITEM, UIA_LIST_ITEM, UIA_GROUP, UIA_BUTTON, UIA_PANE):
                continue
            # Prefer row containers over duplicate child gridcell/button wrappers
            left, top, right, bottom = el.rect
            width = right - left
            height = bottom - top
            if width < 90 or height < 32 or height > 150:
                continue
            cx = (left + right) / 2.0
            cy = (top + bottom) / 2.0
            if cx > sidebar_right or cy < min_y or cy > w_bottom:
                continue
            label = (el.name or "").strip()
            if not label:
                continue
            low = label.lower()
            if low in _IGNORED_LABELS or low.startswith("filter chats"):
                continue
            row_elems.append(el)

        row_elems.sort(
            key=lambda e: (
                e.rect[1],
                0 if e.aria_role == "row" else (1 if e.control_type in (UIA_DATA_ITEM, UIA_LIST_ITEM) else 2),
            )
        )

        candidates: List[EntityCandidate] = []
        seen_names = set()
        seen_y_bands: List[int] = []
        for idx, el in enumerate(row_elems):
            if any(abs(el.rect[1] - y0) < 28 for y0 in seen_y_bands):
                continue
            raw_lines = [ln.strip() for ln in el.name.splitlines() if ln.strip()]
            primary = raw_lines[0] if raw_lines else el.name.strip()
            # Clean leading WhatsApp status badges and trailing inline timestamps/dates if WebView2 flattens lines
            primary_clean = re.sub(r"^(?:Pinned|Muted)\s+", "", primary, flags=re.IGNORECASE).strip()
            trailing_match = re.search(
                r"\s+((?:\d{1,2}/\d{1,2}/\d{2,4}|\d{1,2}:\d{2}\s*(?:AM|PM)?|Yesterday|Today)(?:\s+.*)?)$",
                primary_clean,
                re.IGNORECASE,
            )
            inline_secondary = ""
            if trailing_match:
                inline_secondary = trailing_match.group(1).strip()
                primary_clean = primary_clean[:trailing_match.start()].strip()
            if not primary_clean or primary_clean.lower() in _IGNORED_LABELS:
                continue
            full_lower = el.name.lower()
            if q_low and q_low not in full_lower:
                if not q_tokens or not all(tok in full_lower for tok in q_tokens):
                    continue
            # Filter noisy group/message rows ("X is also in this group") when contact query matches a real name
            is_group_mention = ("is also in this group" in full_lower or "are also in this group" in full_lower)
            norm_key = primary_clean.lower()
            if norm_key in seen_names:
                continue
            seen_names.add(norm_key)
            seen_y_bands.append(el.rect[1])
            secondary_parts = raw_lines[1:3] if len(raw_lines) > 1 else ([inline_secondary] if inline_secondary else [])
            secondary = " · ".join(secondary_parts)[:80] if secondary_parts else "WhatsApp"
            candidates.append(
                EntityCandidate(
                    entity_id=f"wa_row:{idx}:{primary_clean}",
                    display_name=primary_clean,
                    app_id=self.app_id,
                    source="whatsapp_uia",
                    secondary=secondary,
                    metadata={"rect": list(el.rect), "raw_index": idx, "is_group_mention": is_group_mention},
                )
            )
            if len(candidates) >= limit:
                break

        direct_only = [c for c in candidates if not c.metadata.get("is_group_mention")]
        if direct_only:
            candidates = direct_only

        # Fallback to sidebar UIA_TEXT nodes if WhatsApp rendered rows without row-level names
        if not candidates:
            text_elems = [
                e for e in elements
                if e.control_type == UIA_TEXT and not e.is_offscreen and not e.is_password
                and ((e.rect[0] + e.rect[2]) / 2.0) <= sidebar_right
                and ((e.rect[1] + e.rect[3]) / 2.0) >= min_y
                and e.name.strip()
                and e.name.strip().lower() not in _IGNORED_LABELS
            ]
            text_elems.sort(key=lambda e: e.rect[1])
            for idx, el in enumerate(text_elems):
                lbl = el.name.strip()
                low = lbl.lower()
                if q_low and q_low not in low:
                    continue
                if low in seen_names:
                    continue
                seen_names.add(low)
                candidates.append(
                    EntityCandidate(
                        entity_id=f"wa_txt:{idx}:{lbl}",
                        display_name=lbl,
                        app_id=self.app_id,
                        source="whatsapp_uia",
                        secondary="WhatsApp",
                        metadata={"rect": list(el.rect)},
                    )
                )
                if len(candidates) >= limit:
                    break

        return candidates

    def search_entities(self, query: str, kind: str = "contact", limit: int = 6) -> Tuple[List[EntityCandidate], Optional[str]]:
        """Search contacts/chats live inside WhatsApp Desktop without clicking Send."""
        win, err = self._get_or_launch_window(launch_if_needed=True)
        if not win:
            return [], err or "WhatsApp Desktop is unavailable."

        uia_client.bring_window_to_foreground(win.hwnd, wait_s=0.18)
        doc = self._doc_root(win.hwnd)
        kw = {"root_element": doc} if doc is not None else {}

        edit_elems = uia_client.snapshot_tree(win.hwnd, max_nodes=12, control_types=[UIA_EDIT], max_scan=200, **kw)
        search_box = self._find_search_box(edit_elems, win)
        if not search_box:
            text_elems = uia_client.snapshot_tree(win.hwnd, max_nodes=60, control_types=[UIA_TEXT, UIA_BUTTON], max_scan=400, **kw)
            if self._is_login_required(text_elems):
                return [], "WhatsApp Desktop is not linked yet. Please scan the QR code in WhatsApp Desktop first."
            time.sleep(0.55)
            doc = self._doc_root(win.hwnd)
            kw = {"root_element": doc} if doc is not None else {}
            edit_elems = uia_client.snapshot_tree(win.hwnd, max_nodes=12, control_types=[UIA_EDIT], max_scan=200, **kw)
            search_box = self._find_search_box(edit_elems, win)
        if not search_box:
            return [], "Could not locate the WhatsApp Desktop search bar."

        clean_q = query.strip()
        cur_sb = (uia_client.read_element_text(search_box) or "").strip()
        need_type = cur_sb.lower() != clean_q.lower()
        if need_type:
            if not uia_client.focus_and_set_text(win.hwnd, search_box, clean_q, clear_existing=True):
                return [], "Failed entering contact query into WhatsApp search."

        # Poll fast inside single WebView2 document root
        w_left, w_top, w_right, w_bottom = win.rect
        sidebar_bounds = (
            w_left,
            max(w_top + 80, search_box.rect[3] if search_box.rect[3] > 0 else w_top + 100),
            w_left + int(max(1, w_right - w_left) * 0.45),
            w_bottom,
        )
        candidates: List[EntityCandidate] = []
        wait_schedule = (0.45, 0.45, 0.55) if need_type else (0.12, 0.35)
        for idx_attempt, wait_s in enumerate(wait_schedule):
            time.sleep(wait_s)
            snap = uia_client.snapshot_tree(
                win.hwnd,
                max_nodes=45,
                control_types=[UIA_DATA_ITEM, UIA_LIST_ITEM],
                rect_bounds=sidebar_bounds,
                max_scan=350,
                **kw,
            )
            candidates = self._extract_sidebar_candidates(snap, win, clean_q, search_box, limit=limit)
            if candidates:
                break
            if idx_attempt == len(wait_schedule) - 1:
                snap_fb = uia_client.snapshot_tree(
                    win.hwnd,
                    max_nodes=120,
                    control_types=[UIA_DATA_ITEM, UIA_LIST_ITEM, UIA_BUTTON, UIA_GROUP, UIA_TEXT],
                    rect_bounds=sidebar_bounds,
                    max_scan=800,
                    **kw,
                )
                candidates = self._extract_sidebar_candidates(snap_fb, win, clean_q, search_box, limit=limit)

        return candidates, None

    def _clear_search(self, win: WindowMatch) -> None:
        doc_kw = {"root_element": doc} if (doc := self._doc_root(win.hwnd)) is not None else {}
        elems = uia_client.snapshot_tree(win.hwnd, max_nodes=35, control_types=[UIA_EDIT, UIA_BUTTON], max_scan=300, **doc_kw)
        end_btns = [e for e in elems if "end icon" in (e.name or "").lower() or "clear search" in (e.name or "").lower()]
        if end_btns:
            uia_client.click_element(end_btns[0], hwnd=win.hwnd)
            time.sleep(0.2)
            return
        search_box = self._find_search_box(elems, win)
        if search_box:
            uia_client.focus_and_set_text(win.hwnd, search_box, "", clear_existing=True)
            uia_client.press_key("escape", hwnd=win.hwnd)

    def _verify_active_chat_header(self, win: WindowMatch, expected_name: str) -> Tuple[bool, str]:
        w_left, w_top, w_right, w_bottom = win.rect
        pane_left = int(w_left + max(1, (w_right - w_left)) * 0.34)
        header_bottom = int(w_top + min(190, max(120, int((w_bottom - w_top) * 0.25))))
        header_bounds = (pane_left, w_top, w_right, header_bottom)
        chrome_ignored = {
            "non client input sink window",
            "appwindow custom title bar",
            "minimize",
            "restore",
            "maximize",
            "close",
            "video call",
            "voice call",
            "search",
        }
        exp_low = expected_name.strip().lower()

        doc = self._doc_root(win.hwnd)
        kw = {"root_element": doc} if doc is not None else {}
        joined = ""
        for attempt in range(2):
            elems = uia_client.snapshot_tree(
                win.hwnd,
                max_nodes=60,
                control_types=[UIA_BUTTON, UIA_TEXT, UIA_GROUP],
                rect_bounds=header_bounds,
                max_scan=600,
                **kw,
            )
            header_texts: List[str] = []
            for el in elems:
                if el.is_offscreen or el.is_password or not el.name.strip():
                    continue
                nm = el.name.strip()
                if nm.lower() in chrome_ignored:
                    continue
                cx = (el.rect[0] + el.rect[2]) / 2.0
                cy = (el.rect[1] + el.rect[3]) / 2.0
                if cx >= pane_left and cy <= header_bottom:
                    header_texts.append(nm)

            joined = " | ".join(header_texts)
            for ht in header_texts:
                ht_low = ht.lower()
                if exp_low == ht_low or exp_low in ht_low or ht_low in exp_low:
                    return True, ht
            if attempt == 0:
                time.sleep(0.35)

        return False, joined[:120]

    def _find_send_button(self, elements: List[UIAElementInfo], win: WindowMatch) -> Optional[UIAElementInfo]:
        w_left, w_top, w_right, w_bottom = win.rect
        min_x = w_left + max(1, (w_right - w_left)) * 0.50
        min_y = w_top + max(1, (w_bottom - w_top)) * 0.55
        for el in elements:
            if el.control_type != UIA_BUTTON or not el.is_enabled or el.is_offscreen:
                continue
            cx = (el.rect[0] + el.rect[2]) / 2.0
            cy = (el.rect[1] + el.rect[3]) / 2.0
            if cx >= min_x and cy >= min_y and "send" in el.name.lower():
                return el
        return None

    def _verify_message_dispatched(
        self,
        win: WindowMatch,
        search_box: Optional[UIAElementInfo],
        message_text: str,
        timeout_s: float = 2.6,
    ) -> ExecutionStatus:
        """Verify outcome honestly by checking both empty composer and outgoing bubble presence."""
        target_msg = message_text.strip()
        w_left, w_top, w_right, w_bottom = win.rect
        pane_left = int(w_left + max(1, (w_right - w_left)) * 0.34)
        pane_bounds = (pane_left, w_top + 60, w_right, w_bottom)
        deadline = time.monotonic() + timeout_s
        composer_cleared = False

        doc = self._doc_root(win.hwnd)
        kw = {"root_element": doc} if doc is not None else {}
        while time.monotonic() < deadline:
            elems = uia_client.snapshot_tree(
                win.hwnd,
                max_nodes=120,
                control_types=[UIA_EDIT, UIA_DOCUMENT, UIA_DATA_ITEM, UIA_LIST_ITEM, UIA_GROUP, UIA_TEXT],
                rect_bounds=pane_bounds,
                max_scan=1000,
                read_values=False,
                **kw,
            )
            composer = self._find_composer_box(elems, win, search_box=search_box)
            if composer is not None:
                cur_val = (uia_client.read_element_text(composer) or "").strip()
                if not cur_val or target_msg not in cur_val:
                    composer_cleared = True

            # Scan conversation pane nodes for our sent message text
            bubble_seen = False
            for el in reversed(elems):
                if el.is_offscreen or el.is_password:
                    continue
                if composer and el.rect == composer.rect:
                    continue
                cx = (el.rect[0] + el.rect[2]) / 2.0
                cy = (el.rect[1] + el.rect[3]) / 2.0
                if cx < pane_left or cy < (w_top + 90):
                    continue
                if target_msg and target_msg in (el.name or ""):
                    bubble_seen = True
                    break

            if composer_cleared and bubble_seen:
                return ExecutionStatus.VERIFIED
            time.sleep(0.35)

        if composer_cleared:
            return ExecutionStatus.UNKNOWN
        return ExecutionStatus.FAILED

    def execute_action(
        self,
        action: str,
        *,
        target: Optional[str] = None,
        payload: Optional[str] = None,
        entity: Optional[EntityCandidate] = None,
    ) -> DriverExecutionResult:
        act = (action or "").strip().lower()
        if act in ("inspect", "focus", "click", "press_key"):
            return super().execute_action(act, target=target, payload=payload, entity=entity)

        if act == "type_text":
            msg_payload = payload or ""
            tgt = (target or "").strip()
            win, err = self._get_or_launch_window(launch_if_needed=True)
            if not win:
                return super().execute_action(act, target=target, payload=payload, entity=entity)
            if tgt and not any(k in tgt.lower() for k in ("search", "message", "composer", "chat box", "main window", "input")):
                # If caller gave a contact/chat target, click/open that chat first before focusing composer
                open_res = self.execute_action("open_chat", target=tgt, entity=entity)
                if not open_res.success:
                    return open_res
            doc_kw = {"root_element": doc} if (doc := self._doc_root(win.hwnd)) is not None else {}
            els = uia_client.snapshot_tree(win.hwnd, max_nodes=25, control_types=[UIA_EDIT, UIA_DOCUMENT], max_scan=250, **doc_kw)
            sb = self._find_search_box(els, win)
            target_box = sb if (tgt and "search" in tgt.lower()) else self._find_composer_box(els, win, search_box=sb)
            if not target_box:
                return super().execute_action(act, target=target, payload=payload, entity=entity)
            if not uia_client.focus_and_set_text(win.hwnd, target_box, msg_payload, clear_existing=True):
                return DriverExecutionResult(
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message="Boss, failed placing text into the WhatsApp message input.",
                    app_id=self.app_id,
                    app_name=self.display_name,
                    interface_tier=self.interface_tier,
                    error="COMPOSER_WRITE_FAILED",
                )
            return DriverExecutionResult(
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message="Placed draft text into the WhatsApp message box, boss.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                data={"sent": False, "draft_placed": True},
            )

        if act not in ("send_message", "open_chat"):
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message=f"WhatsApp Desktop driver does not support action '{action}'.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="UNSUPPORTED_ACTION",
            )

        recipient_name = (entity.display_name if entity else target or "").strip()
        msg_text = (payload or "").strip()
        if not recipient_name:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, no recipient name was provided for WhatsApp.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="MISSING_RECIPIENT",
            )

        # Financial guard on both recipient and payload
        is_fin, fin_reason = is_financial_transaction_text(f"{recipient_name} {msg_text}")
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

        # 1. Re-search or locate matching sidebar row right before interacting
        win, err = self._get_or_launch_window(launch_if_needed=True)
        if not win:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=err or "WhatsApp Desktop is unavailable.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="WINDOW_NOT_FOUND",
            )

        candidates, search_err = self.search_entities(recipient_name, kind="contact", limit=6)
        if search_err:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=search_err,
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="WHATSAPP_SEARCH_FAILED",
            )

        exact = [c for c in candidates if c.display_name.lower() == recipient_name.lower()]
        chosen = exact[0] if exact else (candidates[0] if len(candidates) == 1 else None)
        if not chosen and candidates:
            # Ambiguous at execution time -> cancel cleanly rather than messaging wrong person
            self._clear_search(win)
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.ACCEPTED,
                message=f"Boss, multiple WhatsApp chats match '{recipient_name}'. Please pick one.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                needs_clarification=True,
                clarification_type="contact_choice",
                options=[c.format_option(i + 1) for i, c in enumerate(candidates[:6])],
            )
        if not chosen:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I couldn't find '{recipient_name}' in WhatsApp Desktop.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="CONTACT_NOT_FOUND",
            )

        # 2. Click the matching search row
        rect = chosen.metadata.get("rect")
        if not isinstance(rect, list) or len(rect) != 4:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, could not resolve clickable bounds for '{chosen.display_name}'.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="TARGET_BOUNDS_MISSING",
            )
        cx = (int(rect[0]) + int(rect[2])) // 2
        cy = (int(rect[1]) + int(rect[3])) // 2
        uia_client.bring_window_to_foreground(win.hwnd, wait_s=0.15)
        uia_client.click_point(cx, cy)
        time.sleep(0.45)

        # 3. Verify opened conversation header matches recipient strictly!
        header_ok, header_seen = self._verify_active_chat_header(win, chosen.display_name)
        if not header_ok:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=(
                    f"Boss, aborted sending because the active WhatsApp chat header ('{header_seen or 'unknown'}') "
                    f"could not be verified as '{chosen.display_name}'."
                ),
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="RECIPIENT_HEADER_MISMATCH",
            )

        if act == "open_chat" or not msg_text:
            return DriverExecutionResult(
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Opened verified WhatsApp chat with {chosen.display_name}, boss.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                data={"contact": chosen.to_dict(), "header": header_seen, "sent": False},
            )

        # 4. Find composer, place message, verify text is inside composer, and send
        w_left, w_top, w_right, w_bottom = win.rect
        bottom_right_bounds = (
            int(w_left + max(1, w_right - w_left) * 0.35),
            int(w_top + max(1, w_bottom - w_top) * 0.55),
            w_right,
            w_bottom,
        )
        doc_kw = {"root_element": doc} if (doc := self._doc_root(win.hwnd)) is not None else {}
        elems_after = uia_client.snapshot_tree(
            win.hwnd,
            max_nodes=20,
            control_types=[UIA_EDIT, UIA_DOCUMENT],
            max_scan=250,
            **doc_kw,
        )
        search_box = self._find_search_box(elems_after, win)
        composer = self._find_composer_box(elems_after, win, search_box=search_box)
        if not composer:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I opened '{chosen.display_name}' on WhatsApp, but couldn't locate the message composer box.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="COMPOSER_NOT_FOUND",
            )

        # Re-check foreground window before entering payload & triggering Send
        fg = uia_client.get_foreground_window_info()
        if fg and fg.hwnd != win.hwnd:
            uia_client.bring_window_to_foreground(win.hwnd, wait_s=0.15)

        if not uia_client.focus_and_set_text(win.hwnd, composer, msg_text, clear_existing=True):
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, failed placing the message text into WhatsApp Desktop.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="COMPOSER_WRITE_FAILED",
            )

        placed = (uia_client.read_element_text(composer) or "").strip()
        if placed and msg_text not in placed:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, aborted send because the WhatsApp message input did not match the intended text.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                error="COMPOSER_TEXT_MISMATCH",
            )

        # Trigger Send via UIA Send button or Enter key
        elems_send = uia_client.snapshot_tree(
            win.hwnd,
            max_nodes=30,
            control_types=[UIA_BUTTON],
            rect_bounds=bottom_right_bounds,
            max_scan=400,
            **doc_kw,
        )
        send_btn = self._find_send_button(elems_send, win)
        if send_btn:
            uia_client.click_element(send_btn, hwnd=win.hwnd)
        else:
            uia_client.press_key("enter", hwnd=win.hwnd)

        # 5. Mandatory post-send outcome verification
        verify_status = self._verify_message_dispatched(win, search_box, msg_text)
        if verify_status == ExecutionStatus.VERIFIED:
            return DriverExecutionResult(
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Sent WhatsApp message to {chosen.display_name} and verified delivery in chat, boss.",
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                data={"contact": chosen.to_dict(), "header": header_seen, "sent": True, "verified": True},
            )
        if verify_status == ExecutionStatus.UNKNOWN:
            return DriverExecutionResult(
                success=True,
                execution_status=ExecutionStatus.UNKNOWN,
                message=(
                    f"Triggered Send in WhatsApp Desktop for {chosen.display_name} and the input cleared, "
                    "but I could not read back the outgoing bubble to verify delivery. Please double-check WhatsApp."
                ),
                app_id=self.app_id,
                app_name=self.display_name,
                interface_tier=self.interface_tier,
                data={"contact": chosen.to_dict(), "header": header_seen, "sent": None, "verified": False},
            )

        return DriverExecutionResult(
            success=False,
            execution_status=ExecutionStatus.FAILED,
            message=f"Boss, the message to {chosen.display_name} did not appear to send (text remained in WhatsApp composer).",
            app_id=self.app_id,
            app_name=self.display_name,
            interface_tier=self.interface_tier,
            error="WHATSAPP_SEND_UNCONFIRMED",
            data={"contact": chosen.to_dict(), "header": header_seen, "sent": False},
        )
