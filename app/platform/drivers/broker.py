"""Shared AppCapabilityBroker unifying app selection, live entity resolution, and verified execution."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.platform.drivers.base import BaseAppDriver, DriverExecutionResult, EntityCandidate
from app.platform.drivers.generic_uia import GenericWindowsUIADriver
from app.platform.drivers.telegram_desktop import TelegramDesktopDriver
from app.platform.drivers.whatsapp_desktop import WhatsAppDesktopUIADriver
from app.tools.base import ExecutionStatus

logger = logging.getLogger("DADUS.Drivers.Broker")


class AppCapabilityBroker:
    """
    Central orchestration layer decoupling capability resolution, target disambiguation,
    approval formatting, and outcome verification from individual tool handlers.
    """

    def __init__(self) -> None:
        self._specialized: Dict[str, BaseAppDriver] = {}
        self.register_driver(WhatsAppDesktopUIADriver())
        self.register_driver(TelegramDesktopDriver())

    def register_driver(self, driver: BaseAppDriver) -> None:
        self._specialized[driver.app_id.lower()] = driver

    def get_driver(self, app_name_or_id: str) -> BaseAppDriver:
        key = self._normalize_app_id(app_name_or_id)
        if key in self._specialized:
            return self._specialized[key]

        from app.tools.apps import AppDetector

        found = AppDetector.find_app(app_name_or_id)
        display = found.name if found else (app_name_or_id or "Desktop Application").strip()
        proc_candidates = []
        launch_target = None
        if found:
            launch_target = (
                f"shell:AppsFolder\\{found.app_id}"
                if found.app_id
                else (found.protocol_uri or found.executable_or_path)
            )
            exe = found.executable_or_path or ""
            if exe.lower().endswith(".exe"):
                import pathlib
                proc_candidates.append(pathlib.Path(exe).stem)
            proc_candidates.append(found.name.split()[0])
        elif app_name_or_id:
            proc_candidates.append(app_name_or_id.strip().split()[0])

        return GenericWindowsUIADriver(
            app_id=key or "generic_uia",
            display_name=display,
            process_names=proc_candidates,
            window_title_contains=display if not proc_candidates else None,
            launch_target=launch_target,
        )

    @staticmethod
    def infer_explicit_app_from_text(text: Optional[str]) -> Tuple[Optional[str], bool]:
        """Infer an explicitly requested messaging app when caller omitted app_name."""
        low = (text or "").strip().lower()
        if not low:
            return None, False
        patterns = [
            ("whatsapp", r"\b(?:whatsapp|whats app|wa)\b"),
            ("telegram", r"\btelegram\b"),
            ("teams", r"\b(?:microsoft teams|ms teams|teams)\b"),
            ("phone_link", r"\b(?:phone link|sms|text message)\b"),
        ]
        found = [app_id for app_id, pat in patterns if re.search(pat, low)]
        if len(found) == 1:
            return found[0], True
        return None, False

    @staticmethod
    def _normalize_app_id(raw: Optional[str]) -> str:
        low = (raw or "").strip().lower()
        if not low:
            return ""
        if "whatsapp" in low or low == "wa":
            return "whatsapp"
        if "telegram" in low or low == "tg":
            return "telegram"
        if "teams" in low:
            return "teams"
        if "phone link" in low or "sms" in low or "messages" in low:
            return "phone_link"
        if "gmail" in low or "email" in low or "mail" in low:
            return "gmail"
        return low

    def list_messaging_providers(self) -> List[Dict[str, Any]]:
        """Return dynamically discovered messaging providers from CapabilityRegistry."""
        from app.platform import capability_registry

        capability_registry.refresh()
        return capability_registry.get_providers_for_capability("messaging", only_available=True)

    def resolve_messaging_app(
        self,
        *,
        app_name: Optional[str] = None,
        explicit_app: bool = False,
        session_context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
        """
        Resolve target messaging app cleanly.
        Returns (resolved_app_id, clarification_or_error_reason, clarification_meta).
        Enforces strict explicit-app lock: if explicit_app=True, NEVER picks a different app.
        """
        providers = self.list_messaging_providers()
        requested_id = self._normalize_app_id(app_name)

        if explicit_app or requested_id:
            if not requested_id:
                return None, "Boss, which messaging app should I use?", {"type": "messaging_app_choice", "options": [p["app_name"] for p in providers[:5]]}
            # Strictly pin requested app! Never fall back to another app.
            matching = [p for p in providers if self._normalize_app_id(p.get("app_id") or p.get("app_name")) == requested_id]
            if not matching and requested_id in self._specialized:
                return requested_id, None, None
            if not matching:
                pretty = requested_id.replace("_", " ").title()
                return None, f"Boss, {pretty} is not installed or available on this system, and I will not switch apps silently.", {"error": "EXPLICIT_APP_UNAVAILABLE"}
            return requested_id, None, None

        # Unspecified app: check session context -> stored preference -> single available -> clarify
        if session_context and isinstance(session_context.get("active_messaging_app"), str):
            ctx_id = self._normalize_app_id(session_context["active_messaging_app"])
            if any(self._normalize_app_id(p.get("app_id") or p.get("app_name")) == ctx_id for p in providers):
                return ctx_id, None, None

        from app.memory.memory import memory_store

        pref = memory_store.get_preferred_messaging_app()
        if pref:
            pref_id = self._normalize_app_id(pref)
            if any(self._normalize_app_id(p.get("app_id") or p.get("app_name")) == pref_id for p in providers):
                return pref_id, None, None

        # Rank live installed messaging apps (exclude draft-only web URLs unless nothing else exists)
        actionable = [p for p in providers if p.get("interface_tier") != "draft_only"]
        pool = actionable or providers
        if len(pool) == 1:
            return self._normalize_app_id(pool[0].get("app_id") or pool[0].get("app_name")), None, None

        if len(pool) > 1:
            opts = [p["app_name"] for p in pool[:5]]
            return None, f"Boss, which messaging app should I use: {', '.join(opts)}?", {
                "type": "messaging_app_choice",
                "options": opts,
            }

        return "whatsapp", None, None

    def prepare_message(
        self,
        *,
        contact_name: str,
        message_text: Optional[str] = None,
        app_name: Optional[str] = None,
        explicit_app: bool = False,
        selected_contact_id: Optional[str] = None,
        session_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Pre-confirmation resolution step for messaging:
        1. Resolves app (respecting explicit_app lock + preferences + clarification)
        2. Searches live app entities first (and falls back to SQLite contacts when needed)
        3. Resolves ambiguity BEFORE confirmation
        Returns dict with keys: action ('ready_confirm' | 'draft_only' | 'clarify' | 'error'), plus details.
        """
        resolved_app, err_or_prompt, meta = self.resolve_messaging_app(
            app_name=app_name,
            explicit_app=explicit_app,
            session_context=session_context,
        )
        if not resolved_app:
            if meta and meta.get("type") == "messaging_app_choice":
                return {
                    "action": "clarify",
                    "clarification_type": "messaging_app_choice",
                    "message": err_or_prompt,
                    "options": meta["options"],
                }
            return {
                "action": "error",
                "error": (meta or {}).get("error", "APP_UNAVAILABLE"),
                "message": err_or_prompt or "Boss, that messaging app is not available.",
            }

        # Missing message text: ask user cleanly BEFORE searching/confirming send (unless explicit draft open)
        clean_msg = (message_text or "").strip()
        if not clean_msg:
            return {
                "action": "clarify",
                "clarification_type": "message_body",
                "app_id": resolved_app,
                "message": f"Boss, what message would you like me to send to {contact_name} on {resolved_app.replace('_', ' ').title()}?",
                "options": [],
            }

        driver = self.get_driver(resolved_app)
        health = driver.probe(launch_if_needed=False)

        # If desktop app driver is live & authenticated (or launchable on real desktop), prefer in-app contact search!
        if driver.supports_autonomous_send and (health.running or health.installed):
            # Try live search on desktop UIA only when desktop UIA is genuinely available
            from app.platform.uia_windows import uia_client

            if uia_client._can_touch_desktop():
                prev_fg = uia_client.get_foreground_window_info()
                try:
                    if not health.running or not health.authenticated:
                        health = driver.probe(launch_if_needed=True)
                    if health.running and not health.authenticated:
                        return {
                            "action": "error",
                            "error": "APP_NOT_AUTHENTICATED",
                            "message": health.reason or f"Boss, please sign in to {driver.display_name} first.",
                        }
                    if health.authenticated:
                        candidates, s_err = driver.search_entities(contact_name, kind="contact", limit=6)
                        if s_err:
                            return {"action": "error", "error": "SEARCH_FAILED", "message": s_err}
                        # Also resolve SQLite alias phone fallback if live search had 0 hits (e.g., nickname "Dad")
                        if not candidates:
                            from app.tools.contacts import find_matching_contacts
                            sql_matches = find_matching_contacts(contact_name)
                            if len(sql_matches) == 1 and sql_matches[0].phone:
                                candidates, _ = driver.search_entities(sql_matches[0].phone, kind="contact", limit=6)
                        if not candidates:
                            return {
                                "action": "error",
                                "error": "CONTACT_NOT_FOUND",
                                "message": f"Boss, I searched {driver.display_name} for '{contact_name}' and found no matching contact or chat.",
                            }
                        chosen = self._select_candidate(candidates, contact_name, selected_contact_id)
                        if isinstance(chosen, list):
                            return {
                                "action": "clarify",
                                "clarification_type": "contact_choice",
                                "app_id": resolved_app,
                                "message": f"Boss, multiple contacts match '{contact_name}' in {driver.display_name}. Which one should I message?",
                                "options": [c.format_option(i + 1) for i, c in enumerate(chosen[:6])],
                            }
                        return {
                            "action": "ready_confirm",
                            "app_id": resolved_app,
                            "app_name": driver.display_name,
                            "candidate": chosen,
                            "message_text": clean_msg,
                        }
                finally:
                    # Restore caller window (e.g. Chrome DADUS UI) so confirmation/clarification modal stays visible
                    import os
                    if (
                        not os.environ.get("PYTEST_CURRENT_TEST")
                        and prev_fg
                        and prev_fg.hwnd
                        and resolved_app not in (prev_fg.process_name or "").lower()
                    ):
                        uia_client.bring_window_to_foreground(prev_fg.hwnd, wait_s=0.05)

        # Non-desktop-UIA path (headless/test/Telegram unconfigured/WhatsApp offline):
        # Strictly reject non-WhatsApp apps rather than opening wa.me for Telegram!
        if resolved_app != "whatsapp":
            return {
                "action": "error",
                "error": "UNSUPPORTED_MESSAGING_DRIVER",
                "message": health.reason or f"Boss, {driver.display_name} cannot autonomously send messages on this system right now.",
            }

        # WhatsApp fallback: resolve SQLite contact -> draft-only wa.me (never claim sent)
        from app.tools.contacts import find_matching_contacts

        sql_matches = find_matching_contacts(contact_name)
        if len(sql_matches) > 1:
            exact = [m for m in sql_matches if m.name.strip().lower() == contact_name.strip().lower()]
            pool = exact if len(exact) == 1 else sql_matches
            if len(pool) > 1 and not selected_contact_id:
                return {
                    "action": "clarify",
                    "clarification_type": "contact_choice",
                    "app_id": "whatsapp",
                    "message": f"Boss, multiple contacts match '{contact_name}'. Which one did you mean?",
                    "options": [f"{i + 1}: {m.name} ({m.phone or 'no phone'})" for i, m in enumerate(pool[:6])],
                }
            sql_matches = pool

        if not sql_matches:
            return {
                "action": "error",
                "error": "CONTACT_NOT_FOUND",
                "message": (
                    f"Boss, WhatsApp Desktop isn't active/reachable for live search and I couldn't find '{contact_name}' in saved contacts."
                ),
            }

        return {
            "action": "draft_only",
            "app_id": "whatsapp",
            "app_name": "WhatsApp Web Draft",
            "contact": sql_matches[0],
            "message_text": clean_msg,
        }

    @staticmethod
    def _select_candidate(
        candidates: List[EntityCandidate],
        query: str,
        selected_contact_id: Optional[str],
    ) -> Any:
        if selected_contact_id:
            raw_sel = str(selected_contact_id).strip()
            idx_match = re.match(r"^\s*#?(\d+)\s*(?:[:.)-]|$)", raw_sel)
            stripped_name = re.sub(r"^\s*#?\d+\s*[:.)-]?\s*", "", raw_sel)
            stripped_base = re.sub(r"\s*\([^)]*\)\s*$", "", stripped_name).strip().lower()
            for idx, c in enumerate(candidates, 1):
                c_disp = re.sub(r"\s+", " ", c.display_name.strip()).lower()
                if (
                    c.entity_id == raw_sel
                    or str(idx) == raw_sel
                    or (idx_match and int(idx_match.group(1)) == idx)
                    or c_disp == raw_sel.lower()
                    or (stripped_name and c_disp == stripped_name.lower())
                    or (stripped_base and c_disp == stripped_base)
                ):
                    return c
        if len(candidates) == 1:
            return candidates[0]
        q_low = re.sub(r"\s+", " ", query.strip().lower())
        exact = [c for c in candidates if re.sub(r"\s+", " ", c.display_name.lower()) == q_low]
        if len(exact) == 1:
            return exact[0]
        return candidates

    def send_verified_message(
        self,
        *,
        contact_name: str,
        message_text: str,
        app_name: Optional[str] = None,
        explicit_app: bool = False,
        selected_contact_id: Optional[str] = None,
        entity_payload: Optional[Dict[str, Any]] = None,
    ) -> DriverExecutionResult:
        """Execute verified post-confirmation message send via the resolved driver."""
        resolved_app, err_msg, meta = self.resolve_messaging_app(
            app_name=app_name,
            explicit_app=explicit_app,
        )
        if not resolved_app:
            return DriverExecutionResult(
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=err_msg or "Messaging app unavailable.",
                app_id=app_name or "unknown",
                app_name=app_name or "Messaging App",
                interface_tier="none",
                error=(meta or {}).get("error", "APP_UNAVAILABLE"),
            )

        driver = self.get_driver(resolved_app)
        entity = EntityCandidate(**entity_payload) if isinstance(entity_payload, dict) else None
        if entity is None and selected_contact_id:
            entity = EntityCandidate(
                entity_id=selected_contact_id,
                display_name=contact_name,
                app_id=resolved_app,
                source="resolved",
            )
        return driver.execute_action(
            "send_message",
            target=contact_name,
            payload=message_text,
            entity=entity,
        )


app_capability_broker = AppCapabilityBroker()
