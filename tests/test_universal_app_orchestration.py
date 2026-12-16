"""Comprehensive tests for universal app capability discovery, UIA drivers, orchestration, and WhatsApp E2E flow."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.agent.agent import DadusAgent
from app.agent.planner import ExecutionPlan, PlanStep, task_planner
from app.agent.prompts import get_system_prompt
from app.agent.router import intent_router
from app.config.settings import settings
from app.devices.device_manager import ConnectedDevice, DeviceCapability, DeviceType, device_manager
from app.memory.memory import memory_store
from app.platform import capability_registry
from app.platform.drivers.base import DriverExecutionResult, DriverHealth, EntityCandidate
from app.platform.drivers.broker import app_capability_broker
from app.platform.drivers.generic_uia import GenericWindowsUIADriver
from app.platform.drivers.whatsapp_desktop import WhatsAppDesktopUIADriver
from app.platform.uia_windows import (
    UIA_BUTTON,
    UIA_DOCUMENT,
    UIA_EDIT,
    UIA_GROUP,
    UIA_LIST_ITEM,
    UIA_TEXT,
    UIAElementInfo,
    WindowMatch,
    uia_client,
)
from app.security.confirmations import confirmation_manager
from app.tools.app_interaction import (
    DiscoverCapabilitiesTool,
    InspectAppTool,
    InteractWithAppTool,
    SearchAppEntitiesTool,
)
from app.tools.base import ExecutionStatus
from app.tools.registry import tool_registry
from app.tools.selector import TOOL_DOMAINS


def _win(hwnd: int = 101, title: str = "Untitled - Notepad", proc: str = "Notepad.exe", cls: str = "Notepad") -> WindowMatch:
    return WindowMatch(hwnd=hwnd, title=title, class_name=cls, pid=4242, process_name=proc, rect=(0, 0, 1200, 800))


def _wa_win() -> WindowMatch:
    return WindowMatch(
        hwnd=202,
        title="WhatsApp",
        class_name="WinUIDesktopWin32WindowClass",
        pid=12076,
        process_name="WhatsApp.Root",
        rect=(0, 0, 1200, 800),
    )


def test_dynamic_capability_discovery_and_explicit_lock():
    registered = {t.name for t in tool_registry.list_tools() if not t.name.startswith("_test_")}
    assert {"discover_capabilities", "search_app_entities", "inspect_app", "app_interact"}.issubset(registered)
    assert registered.issubset(set(TOOL_DOMAINS.keys()))

    res = tool_registry.execute_tool("discover_capabilities", {}, user_input="list capabilities")
    assert res.success is True
    assert res.execution_status == ExecutionStatus.VERIFIED
    caps = res.data["capabilities"]
    assert "messaging" in caps
    assert "desktop_ui_automation" in caps

    # Strict explicit app lock must return None rather than switching apps when requested app is missing
    missing = capability_registry.resolve_app(explicit_app="nonexistent_chat_app", capability="messaging")
    assert missing is None

    # Prompt dynamically includes discovered active capabilities
    prompt = get_system_prompt(user_query="help me message someone")
    assert "Discovered Active Capabilities & Interfaces" in prompt
    assert "messaging:" in prompt


def test_android_companion_sync_adds_sms_provider():
    dev = device_manager.register_device(
        ConnectedDevice(
            device_id="dev_oneplus_test",
            name="OnePlus Nord CE 2 Lite",
            device_type=DeviceType.ANDROID_MOBILE,
            capabilities=[DeviceCapability.SYSTEM_NOTIFICATIONS, DeviceCapability.LOCAL_APP_EXECUTION],
        )
    )
    assert dev.device_id
    capability_registry.refresh(force=True)
    providers = capability_registry.get_providers_for_capability("messaging")
    assert any(p.get("app_id") == "android_sms" for p in providers)


def test_deterministic_messaging_intent_parsing_without_llm():
    # 1. Explicit WhatsApp command extracts app + recipient + body deterministically
    call1, _ = intent_router.route_fast_path("Hey Dadus, WhatsApp Rahul and tell him I'm sick today")
    assert call1 is not None
    assert call1.tool_name == "message_contact"
    assert call1.arguments["app_name"] == "whatsapp"
    assert call1.arguments["explicit_app"] is True
    assert call1.arguments["contact_name"] == "Rahul"
    assert call1.arguments["message_text"] == "I'm sick today"

    # 1b. "send <msg> to <name> in whatsapp" and "open whatsapp and send <msg> to <name>" route deterministically
    for cmd in (
        "send hi to pratik mmantc in whatsapp",
        "open whatsapp and send hi to pratik mmantc",
    ):
        call1b, _ = intent_router.route_fast_path(cmd)
        assert call1b is not None
        assert call1b.tool_name == "message_contact"
        assert call1b.arguments["app_name"] == "whatsapp"
        assert call1b.arguments["explicit_app"] is True
        assert call1b.arguments["contact_name"] == "pratik mmantc"
        assert call1b.arguments["message_text"] == "hi"

    # 2. Explicit Telegram command locks Telegram
    call2, _ = intent_router.route_fast_path("Telegram Aman saying build passed")
    assert call2 is not None
    assert call2.arguments["app_name"] == "telegram"
    assert call2.arguments["explicit_app"] is True
    assert call2.arguments["contact_name"] == "Aman"
    assert call2.arguments["message_text"] == "build passed"

    # 3. Unspecified app omits explicit_app so broker resolves preference or asks clarification
    call3, _ = intent_router.route_fast_path("Message Rahul that I'm running 10 mins late")
    assert call3 is not None
    assert call3.arguments.get("explicit_app", False) is False
    assert call3.arguments["contact_name"] == "Rahul"
    assert call3.arguments["message_text"] == "I'm running 10 mins late"

    # 4. Preference classification supports messaging apps
    call4, _ = intent_router.route_fast_path("remember that I prefer WhatsApp")
    assert call4 is not None
    assert call4.tool_name == "store_memory"
    assert call4.arguments["key"] == "preferred_messaging_app"
    assert call4.arguments["value"] == "WhatsApp Desktop"


def test_explicit_telegram_never_falls_back_to_whatsapp(monkeypatch):
    agent = DadusAgent()
    resp = agent.process_input("Telegram Rahul saying hello", session_id="tg_strict")
    # Must NOT open wa.me or pretend success when Telegram cannot send autonomously
    assert resp.execution_status in ("FAILED", "UNSUPPORTED")
    assert "whatsapp" not in resp.text.lower() or "telegram" in resp.text.lower()


def test_unspecified_app_clarification_and_preference_resolution(monkeypatch):
    providers = [
        {"app_id": "whatsapp", "app_name": "WhatsApp Desktop", "is_available": True, "interface_tier": "desktop_uia"},
        {"app_id": "telegram", "app_name": "Telegram Desktop", "is_available": True, "interface_tier": "desktop_uia"},
    ]
    monkeypatch.setattr(app_capability_broker, "list_messaging_providers", lambda: providers)

    # Without stored preference -> broker asks messaging_app_choice
    prep = app_capability_broker.prepare_message(contact_name="Rahul", message_text="Hello", explicit_app=False)
    assert prep["action"] == "clarify"
    assert prep["clarification_type"] == "messaging_app_choice"
    assert "WhatsApp Desktop" in prep["options"]

    # With stored preference -> automatically resolves preferred app
    memory_store.remember("preferred_messaging_app", "WhatsApp Desktop", category="preference")
    assert memory_store.get_preferred_messaging_app() == "WhatsApp Desktop"
    app_id, err, _ = app_capability_broker.resolve_messaging_app(app_name=None, explicit_app=False)
    assert app_id == "whatsapp"
    assert err is None


def test_whatsapp_uia_search_header_verify_confirm_send_and_verify(monkeypatch):
    driver = WhatsAppDesktopUIADriver()
    wa_win = _wa_win()
    composer_state = {"text": "I'm sick today", "sent": False}

    search_el = UIAElementInfo(
        name="Search or start a new chat",
        control_type=UIA_EDIT,
        control_type_name="edit",
        rect=(40, 120, 320, 160),
        raw_element=object(),
    )
    rahul_row = UIAElementInfo(
        name="Rahul Sharma\nHey there\n10:30 AM",
        control_type=UIA_LIST_ITEM,
        control_type_name="listitem",
        rect=(40, 220, 320, 280),
        raw_element=object(),
    )
    rahul_two = UIAElementInfo(
        name="Rahul Verma\nYesterday",
        control_type=UIA_LIST_ITEM,
        control_type_name="listitem",
        rect=(40, 290, 320, 350),
        raw_element=object(),
    )
    header_el = UIAElementInfo(
        name="Rahul Sharma",
        control_type=UIA_TEXT,
        control_type_name="text",
        rect=(460, 40, 700, 80),
        raw_element=object(),
    )
    composer_el = UIAElementInfo(
        name="Type a message",
        control_type=UIA_EDIT,
        control_type_name="edit",
        rect=(460, 710, 1080, 760),
        raw_element=object(),
    )
    send_btn = UIAElementInfo(
        name="Send",
        control_type=UIA_BUTTON,
        control_type_name="button",
        rect=(1100, 710, 1160, 760),
        raw_element=object(),
    )

    monkeypatch.setattr(uia_client, "_can_touch_desktop", lambda: True)
    monkeypatch.setattr(uia_client, "is_available", lambda: True)
    monkeypatch.setattr(uia_client, "find_windows", lambda **kw: [wa_win])
    monkeypatch.setattr(uia_client, "bring_window_to_foreground", lambda hwnd, wait_s=0.25: True)
    monkeypatch.setattr(uia_client, "get_foreground_window_info", lambda: wa_win)

    def _fake_snapshot(hwnd, **kw):
        if composer_state["sent"]:
            bubble = UIAElementInfo(
                name="I'm sick today\n4:45 PM\nSent",
                control_type=UIA_GROUP,
                control_type_name="group",
                rect=(650, 580, 1050, 640),
                raw_element=object(),
            )
            return [search_el, header_el, composer_el, bubble]
        return [search_el, rahul_row, rahul_two, header_el, composer_el, send_btn]

    monkeypatch.setattr(uia_client, "snapshot_tree", _fake_snapshot)
    monkeypatch.setattr(uia_client, "focus_and_set_text", lambda hwnd, el, text, clear_existing=True: composer_state.__setitem__("text", text) or True)
    monkeypatch.setattr(uia_client, "read_element_text", lambda el: "" if (el is composer_el and composer_state["sent"]) else composer_state["text"])
    monkeypatch.setattr(uia_client, "click_point", lambda x, y: True)
    monkeypatch.setattr(uia_client, "click_element", lambda el, hwnd=None: composer_state.__setitem__("sent", True) or True if el is send_btn else True)

    with patch.dict(app_capability_broker._specialized, {"whatsapp": driver}):
        # 1. Ambiguous in-app search ("Rahul" matches 2 rows) asks contact_choice clarification BEFORE confirmation
        agent = DadusAgent()
        r1 = agent.process_input("WhatsApp Rahul and tell him I'm sick today", session_id="wa_e2e")
        assert r1.needs_clarification is True
        assert len(r1.options) == 2
        assert "Rahul Sharma" in r1.options[0]

        # 2. User picks "1" -> now transitions to WAITING_CONFIRMATION with explicit preview!
        r2 = agent.process_input("1", session_id="wa_e2e")
        assert r2.needs_confirmation is True
        assert r2.confirmation_id
        assert "Rahul Sharma" in r2.text
        assert "I'm sick today" in r2.text
        assert composer_state["sent"] is False  # Never sends before confirmation!

        # 3. User approves -> sends and verifies outgoing bubble -> VERIFIED
        r3 = agent.process_input("yes", session_id="wa_e2e")
        assert r3.execution_status == "VERIFIED"
        assert composer_state["sent"] is True
        assert r3.tool_result["data"]["sent"] is True
        assert r3.tool_result["data"]["verified"] is True


def test_whatsapp_header_mismatch_aborts_before_typing(monkeypatch):
    driver = WhatsAppDesktopUIADriver()
    wa_win = _wa_win()
    search_el = UIAElementInfo(name="Search or start a new chat", control_type=UIA_EDIT, control_type_name="edit", rect=(40, 120, 320, 160), raw_element=object())
    rahul_row = UIAElementInfo(name="Rahul Sharma", control_type=UIA_LIST_ITEM, control_type_name="listitem", rect=(40, 220, 320, 280), raw_element=object())
    wrong_header = UIAElementInfo(name="Stranger Group", control_type=UIA_TEXT, control_type_name="text", rect=(460, 40, 700, 80), raw_element=object())

    monkeypatch.setattr(uia_client, "_can_touch_desktop", lambda: True)
    monkeypatch.setattr(uia_client, "is_available", lambda: True)
    monkeypatch.setattr(uia_client, "find_windows", lambda **kw: [wa_win])
    monkeypatch.setattr(uia_client, "bring_window_to_foreground", lambda hwnd, wait_s=0.25: True)
    monkeypatch.setattr(uia_client, "snapshot_tree", lambda hwnd, **kw: [search_el, rahul_row, wrong_header])
    monkeypatch.setattr(uia_client, "focus_and_set_text", lambda *a, **kw: True)
    monkeypatch.setattr(uia_client, "click_point", lambda x, y: True)

    out = driver.execute_action("send_message", target="Rahul Sharma", payload="Secret meeting notes")
    assert out.success is False
    assert out.execution_status == ExecutionStatus.FAILED
    assert out.error == "RECIPIENT_HEADER_MISMATCH"


def test_whatsapp_unknown_outcome_is_not_retried_by_cognitive_executive(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESUMABLE_EXECUTIVE", True)
    calls = {"count": 0}

    def _unknown_send(**kwargs):
        calls["count"] += 1
        return DriverExecutionResult(
            success=True,
            execution_status=ExecutionStatus.UNKNOWN,
            message="Triggered Send, could not verify outgoing bubble.",
            app_id="whatsapp",
            app_name="WhatsApp Desktop",
            interface_tier="desktop_uia",
            data={"sent": None, "verified": False},
        )

    monkeypatch.setattr(
        app_capability_broker,
        "prepare_message",
        lambda **kwargs: {
            "action": "ready_confirm",
            "app_id": "whatsapp",
            "app_name": "WhatsApp Desktop",
            "candidate": EntityCandidate(
                entity_id="wa_row:0:Rahul Sharma",
                display_name="Rahul Sharma",
                app_id="whatsapp",
                source="whatsapp_uia",
            ),
            "message_text": "Status check",
        },
    )
    monkeypatch.setattr(app_capability_broker, "send_verified_message", _unknown_send)
    agent = DadusAgent()
    plan = ExecutionPlan(
        goal="Send verified message",
        explanation="Send once without retrying unknown outcome",
        steps=[
            PlanStep(
                step_number=1,
                tool_name="message_contact",
                arguments={
                    "contact_name": "Rahul Sharma",
                    "message_text": "Status check",
                    "app_name": "whatsapp",
                    "explicit_app": True,
                    "resolved_entity": {"entity_id": "wa_row:0:Rahul Sharma", "display_name": "Rahul Sharma", "app_id": "whatsapp", "source": "whatsapp_uia"},
                },
                description="Send WhatsApp message",
            )
        ],
    )
    from app.agent.cognitive_executive import cognitive_executive
    from app.agent.agent import AgentResponse

    sess = agent.get_or_create_session("unknown_no_retry")
    resp = cognitive_executive.run_planned_workflow(
        plan=plan,
        user_input="WhatsApp Rahul Sharma Status check",
        session=sess,
        response_cls=AgentResponse,
    )
    assert resp.needs_confirmation is True
    assert calls["count"] == 0

    # User approves -> executes ONCE, returns UNKNOWN, never retries automatically!
    resp2 = agent.process_input("yes", session_id="unknown_no_retry")
    assert calls["count"] == 1
    assert resp2.execution_status in ("UNKNOWN", "EXECUTED")


def test_generic_uia_notepad_interaction_confirmation_and_financial_block(monkeypatch):
    win = _win()
    text_buf = {"val": ""}
    doc_el = UIAElementInfo(name="Text Editor", control_type=UIA_DOCUMENT, control_type_name="document", rect=(10, 50, 1180, 750), raw_element=object())

    monkeypatch.setattr(uia_client, "_can_touch_desktop", lambda: True)
    monkeypatch.setattr(uia_client, "is_available", lambda: True)
    monkeypatch.setattr(uia_client, "find_windows", lambda **kw: [win])
    monkeypatch.setattr(uia_client, "bring_window_to_foreground", lambda hwnd, wait_s=0.25: True)
    monkeypatch.setattr(uia_client, "snapshot_tree", lambda hwnd, **kw: [doc_el])
    monkeypatch.setattr(uia_client, "focus_and_set_text", lambda hwnd, el, text, clear_existing=True: text_buf.__setitem__("val", text) or True)
    monkeypatch.setattr(uia_client, "read_element_text", lambda el: text_buf["val"])

    # 1. Inspect / Focus are SAFE
    r_insp = tool_registry.execute_tool("inspect_app", {"app_name": "Notepad"}, user_input="inspect notepad")
    assert r_insp.success is True
    assert r_insp.execution_status == ExecutionStatus.VERIFIED

    # 2. Mutating type_text requires confirmation first!
    r_req = tool_registry.execute_tool(
        "app_interact",
        {"app_name": "Notepad", "action": "type_text", "payload": "Daily engineering summary"},
        user_input="write summary in notepad",
        session_id="np_sess",
    )
    assert r_req.confirmation_required is True
    assert text_buf["val"] == ""

    # 3. After confirmation -> writes and verifies readback -> VERIFIED
    act = confirmation_manager.resolve_action(r_req.confirmation_id, confirmed=True, session_id="np_sess")
    assert act is not None
    r_exec = tool_registry.execute_tool(
        "app_interact",
        act.arguments,
        user_input="confirm",
        bypass_confirmation=True,
        session_id="np_sess",
        confirmation_id=act.id,
    )
    assert r_exec.success is True
    assert r_exec.execution_status == ExecutionStatus.VERIFIED
    assert text_buf["val"] == "Daily engineering summary"

    # 4. Financial OTP/UPI text is permanently BLOCKED on both app_interact and message_contact
    r_fin = tool_registry.execute_tool(
        "app_interact",
        {"app_name": "Notepad", "action": "type_text", "payload": "Send ₹5000 via UPI pin 1234"},
        user_input="enter upi pin",
    )
    assert r_fin.success is False
    assert r_fin.execution_status == ExecutionStatus.BLOCKED

    r_fin_msg = tool_registry.execute_tool(
        "message_contact",
        {"contact_name": "Rahul", "message_text": "My OTP is 445566 for bank transfer", "app_name": "whatsapp"},
        user_input="WhatsApp Rahul my OTP is 445566 for bank transfer",
    )
    assert r_fin_msg.success is False
    assert r_fin_msg.execution_status == ExecutionStatus.BLOCKED


def test_parallel_and_sequential_plan_execution():
    seen_threads = set()

    def _rec_tool(name, *args, **kwargs):
        return name

    plan = ExecutionPlan(
        goal="Gather system time & capabilities concurrently then check reminders",
        explanation="Parallel read batch + sequential check",
        steps=[
            PlanStep(step_number=1, tool_name="get_current_time", arguments={}, description="Get time", parallel_group="g1"),
            PlanStep(step_number=2, tool_name="discover_capabilities", arguments={"capability": "messaging"}, description="Discover messaging", parallel_group="g1"),
            PlanStep(step_number=3, tool_name="list_reminders", arguments={"status": "pending"}, description="List reminders", depends_on=[1, 2]),
        ],
    )
    ok, msg, results = task_planner.execute_plan(plan, "check time capabilities and reminders", session_id="par_sess")
    assert ok is True
    assert len(results) == 3
    assert all(r["status"] == "completed" for r in results)


def test_companion_device_cannot_execute_desktop_uia_mutation():
    comp, _tok = device_manager.pair_new_device(
        name="Companion Tablet",
        device_type=DeviceType.ANDROID_MOBILE,
        capabilities=[DeviceCapability.SYSTEM_NOTIFICATIONS],
        role="companion",
    )
    # Companion CAN discover capabilities read-only
    r_disc = tool_registry.execute_tool(
        "discover_capabilities",
        {},
        user_input="discover capabilities",
        device_id=comp.device_id,
    )
    assert r_disc.success is True

    # Companion MUST be blocked from driving host Windows desktop UI directly
    r_ui = tool_registry.execute_tool(
        "app_interact",
        {"app_name": "Notepad", "action": "type_text", "payload": "hi"},
        user_input="type hi",
        device_id=comp.device_id,
    )
    assert r_ui.success is False
    assert r_ui.execution_status == ExecutionStatus.BLOCKED
    assert r_ui.error == "DEVICE_UNAUTHORIZED"


def test_explicit_app_inference_and_formatted_candidate_selection(monkeypatch):
    providers = [
        {"app_id": "telegram", "app_name": "Telegram Desktop", "is_available": True, "interface_tier": "desktop_uia"},
        {"app_id": "whatsapp", "app_name": "WhatsApp Desktop", "is_available": True, "interface_tier": "desktop_uia"},
    ]
    monkeypatch.setattr(app_capability_broker, "list_messaging_providers", lambda: providers)
    driver = WhatsAppDesktopUIADriver()
    wa_win = _wa_win()
    c1 = EntityCandidate(entity_id="wa_0", display_name="Rahul Borse", app_id="whatsapp", source="whatsapp_uia", secondary="12:30 PM")
    c2 = EntityCandidate(entity_id="wa_1", display_name="Rahul Amadar", app_id="whatsapp", source="whatsapp_uia", secondary="Yesterday")

    monkeypatch.setattr(uia_client, "_can_touch_desktop", lambda: True)
    monkeypatch.setattr(driver, "probe", lambda launch_if_needed=False: DriverHealth(
        app_id="whatsapp", display_name="WhatsApp Desktop", installed=True, running=True,
        authenticated=True, interface_tier="desktop_uia", supports_autonomous_execution=True,
        supports_verification=True, window_title=wa_win.title,
    ))
    monkeypatch.setattr(driver, "search_entities", lambda q, kind="contact", limit=6: ([c1, c2], None))

    # 1. LLM omitted app_name, but user explicitly asked for WhatsApp -> must lock WhatsApp & clarify Rahul candidates
    with patch.dict(app_capability_broker._specialized, {"whatsapp": driver}):
        res = tool_registry.execute_tool(
            "message_contact",
            {"contact_name": "Rahul", "message_text": "Report is ready"},
            user_input="open WhatsApp, find Rahul, prepare a message telling him the report is ready",
            session_id="explicit_wa_infer",
        )
        assert res.needs_clarification is True
        assert res.clarification_type == "contact_choice"
        assert res.data and res.data.get("app_id") == "whatsapp"
        assert res.options == ["1: Rahul Borse (12:30 PM)", "2: Rahul Amadar (Yesterday)"]

        # 2. Choosing formatted option resolves exact candidate cleanly instead of looping
        chosen = app_capability_broker._select_candidate([c1, c2], "Rahul", "2: Rahul Amadar (Yesterday)")
        assert isinstance(chosen, EntityCandidate)
        assert chosen.display_name == "Rahul Amadar"

        # 3. active_messaging_app in session_context resolves generic follow-up without re-asking app
        res_ctx = tool_registry.execute_tool(
            "message_contact",
            {"contact_name": "Rahul", "message_text": "Report is ready", "selected_contact_id": "1"},
            user_input="message Rahul",
            session_id="explicit_wa_ctx",
            session_context={"active_messaging_app": "whatsapp"},
        )
        assert res_ctx.confirmation_required is True
        assert "WhatsApp Desktop" in res_ctx.message
        assert "Rahul Borse" in res_ctx.message


def test_whatsapp_dataitem_row_extraction_and_y_dedup():
    from app.platform.uia_windows import UIA_DATA_ITEM

    driver = WhatsAppDesktopUIADriver()
    wa_win = _wa_win()
    search_box = UIAElementInfo(name="Search or start a new chat", control_type=UIA_EDIT, control_type_name="edit", rect=(20, 120, 320, 155))
    elements = [
        UIAElementInfo(name="Chats", control_type=UIA_TEXT, control_type_name="text", rect=(20, 60, 120, 90)),
        UIAElementInfo(name="Rahul Borse 12:30 PM Hey there", control_type=UIA_DATA_ITEM, control_type_name="dataitem", aria_role="row", rect=(20, 200, 320, 260)),
        # Duplicate text element inside the same y-band should be deduped against the DataItem row
        UIAElementInfo(name="Rahul Borse", control_type=UIA_TEXT, control_type_name="text", rect=(80, 210, 240, 235)),
        UIAElementInfo(name="Rahul Amadar Yesterday Hello", control_type=UIA_DATA_ITEM, control_type_name="dataitem", aria_role="row", rect=(20, 270, 320, 330)),
    ]
    cands = driver._extract_sidebar_candidates(elements, wa_win, "Rahul", search_box)
    assert len(cands) == 2
    assert cands[0].display_name == "Rahul Borse"
    assert "12:30 PM" in cands[0].secondary
    assert cands[1].display_name == "Rahul Amadar"
    assert "Yesterday" in cands[1].secondary


def test_app_detector_appmodel_fallback_on_start_apps_timeout(monkeypatch):
    import subprocess
    import winreg
    from app.tools.apps import AppDetector

    AppDetector._cached_apps = None
    AppDetector._cache_time = 0.0
    orig_check_output = subprocess.check_output

    def _timeout_start_apps(cmd, *args, **kwargs):
        if isinstance(cmd, list) and any("Get-StartApps" in str(c) for c in cmd):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=8)
        return orig_check_output(cmd, *args, **kwargs)

    class _FakeKey:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    monkeypatch.setattr(subprocess, "check_output", _timeout_start_apps)
    monkeypatch.setattr(winreg, "OpenKey", lambda root, sub: _FakeKey() if "AppModel" in sub else (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(winreg, "QueryInfoKey", lambda k: (1,))
    monkeypatch.setattr(winreg, "EnumKey", lambda k, i: "5319275A.WhatsAppDesktop_2.2647.1.0_x64__cv1g1gvanyjgm")

    apps = AppDetector.get_installed_apps(force_refresh=True)
    assert "whatsapp" in apps
    assert apps["whatsapp"].source == "appmodel_reg"
    assert apps["whatsapp"].app_id == "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"
    AppDetector._cached_apps = None
    AppDetector._cache_time = 0.0


def test_find_contact_searches_live_whatsapp_when_sqlite_empty(monkeypatch):
    driver = WhatsAppDesktopUIADriver()
    c1 = EntityCandidate(entity_id="wa_0", display_name="Rahul Borse", app_id="whatsapp", source="whatsapp_uia", secondary="WhatsApp")
    c2 = EntityCandidate(entity_id="wa_1", display_name="Rahul Amadar", app_id="whatsapp", source="whatsapp_uia", secondary="04/03/2026")
    monkeypatch.setattr(uia_client, "_can_touch_desktop", lambda: True)
    monkeypatch.setattr(driver, "probe", lambda launch_if_needed=False: DriverHealth(
        app_id="whatsapp", display_name="WhatsApp Desktop", installed=True, running=True,
        authenticated=True, interface_tier="desktop_uia", supports_autonomous_execution=True,
        supports_verification=True, window_title="WhatsApp",
    ))
    monkeypatch.setattr(driver, "search_entities", lambda q, kind="contact", limit=6: ([c1, c2], None))

    with patch.dict(app_capability_broker._specialized, {"whatsapp": driver}):
        res = tool_registry.execute_tool(
            "find_contact",
            {"contact_name": "Rahul"},
            user_input="open WhatsApp, find Rahul and tell him report is ready",
            session_id="find_wa_live",
        )
    assert res.success is True
    assert res.execution_status == ExecutionStatus.VERIFIED
    assert res.data and res.data.get("app_id") == "whatsapp"
    assert len(res.data["matches"]) == 2
    assert "Rahul Borse" in res.message

    # ToolSelector must retain message_contact on numeric follow-up ("3") when active_messaging_app is set
    from app.tools.selector import select_tools
    selected = select_tools(
        tool_registry.list_tools(),
        query="3",
        session_context={"active_app": "WhatsApp", "active_messaging_app": "whatsapp"},
        recent_tool_names=["open_app", "find_contact"],
    )
    assert "message_contact" in {t.name for t in selected}


def test_whatsapp_type_text_targets_composer_not_search_box(monkeypatch):
    driver = WhatsAppDesktopUIADriver()
    wa_win = _wa_win()
    search_el = UIAElementInfo(name="Search or start a new chat", control_type=UIA_EDIT, control_type_name="edit", rect=(40, 120, 320, 160), raw_element=object())
    composer_el = UIAElementInfo(name="Type a message to Rahul Borse", control_type=UIA_EDIT, control_type_name="edit", rect=(460, 710, 1080, 760), raw_element=object())
    focused_targets = []

    monkeypatch.setattr(uia_client, "_can_touch_desktop", lambda: True)
    monkeypatch.setattr(uia_client, "is_available", lambda: True)
    monkeypatch.setattr(uia_client, "find_windows", lambda **kw: [wa_win])
    monkeypatch.setattr(uia_client, "snapshot_tree", lambda hwnd, **kw: [search_el, composer_el])
    monkeypatch.setattr(
        uia_client,
        "focus_and_set_text",
        lambda hwnd, el, text, clear_existing=True: focused_targets.append((el.name, text)) or True,
    )

    out = driver.execute_action("type_text", target="main window", payload="Draft hello")
    assert out.success is True
    assert out.execution_status == ExecutionStatus.VERIFIED
    assert focused_targets == [("Type a message to Rahul Borse", "Draft hello")]
    assert out.data and out.data["sent"] is False


def test_finalize_react_outcome_preserves_contact_choice_clarification():
    from app.agent.agent import AgentResponse
    from app.agent.state import AgentSessionState
    from app.agent.turn_gate import TurnStateGate
    from app.tools.base import ToolResult

    sess = AgentSessionState(session_id="react_contact_clarify")
    res = ToolResult(
        tool_name="find_contact",
        success=True,
        execution_status=ExecutionStatus.VERIFIED,
        message="Found 2 matches",
        data={
            "app_id": "whatsapp",
            "options": ["1: Rahul Amadar (WhatsApp)", "2: Rahul Borse (WhatsApp)"],
        },
    )
    resp = TurnStateGate.finalize_react_outcome(
        session=sess,
        last_tool_name="find_contact",
        last_tool_result=res,
        response_cls=AgentResponse,
        synthesized_text="Which Rahul should I message, boss?",
        original_goal="Open WhatsApp, find Rahul, and prepare a message",
    )
    assert resp.needs_clarification is True
    assert sess.pending_clarification is not None
    assert sess.pending_clarification.clarification_type == "contact_choice"
    assert sess.pending_clarification.tool_name == "find_contact"
    assert sess.pending_clarification.context_data["app_id"] == "whatsapp"


def test_whatsapp_header_verification_skips_chrome_and_uses_right_pane(monkeypatch):
    driver = WhatsAppDesktopUIADriver()
    wa_win = _wa_win()
    chrome_el = UIAElementInfo(name="Non Client Input Sink Window", control_type=UIA_BUTTON, control_type_name="button", rect=(450, 0, 1180, 40))
    contact_hdr = UIAElementInfo(name="Contact info Pratik Mmantc", control_type=UIA_BUTTON, control_type_name="button", rect=(520, 45, 760, 85))
    seen_kwargs = {}

    def _snap(hwnd, **kw):
        seen_kwargs.update(kw)
        return [chrome_el, contact_hdr]

    monkeypatch.setattr(uia_client, "snapshot_tree", _snap)
    ok, seen = driver._verify_active_chat_header(wa_win, "Pratik Mmantc")
    assert ok is True
    assert seen == "Contact info Pratik Mmantc"
    assert "rect_bounds" in seen_kwargs


def test_frontend_action_chips_wired_to_handlers_and_fast_paths():
    import pathlib
    html = pathlib.Path("app/ui/static/index.html").read_text(encoding="utf-8")
    js = pathlib.Path("app/ui/static/app.js").read_text(encoding="utf-8")
    assert 'class="action-chip"' in html
    assert ".action-chip" in js

    for chip_cmd in (
        "open youtube",
        "call abhishek",
        "play believer on spotify",
        "give me my daily briefing",
        "what are my tasks for today",
    ):
        call, _ = intent_router.route_fast_path(chip_cmd)
        assert call is not None, f"Chip command {chip_cmd!r} did not route cleanly"
