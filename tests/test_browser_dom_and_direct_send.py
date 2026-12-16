"""Regression tests for ReadWebPageTool, FetchWebSearchTool, fast focus_existing_app, and owner direct WhatsApp send."""
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.agent.agent import DadusAgent
from app.agent.state import TurnState
from app.api.server import app
from app.devices.device_manager import device_manager
from app.platform.capability_registry import CapabilityRegistry
from app.platform.drivers.base import DriverExecutionResult, DriverHealth, EntityCandidate
from app.platform.drivers.broker import app_capability_broker
from app.platform.drivers.whatsapp_desktop import WhatsAppDesktopUIADriver
from app.platform.uia_windows import uia_client
from app.tools.apps import focus_existing_app
from app.tools.base import ExecutionStatus
from app.tools.browser import FetchWebSearchTool, ReadWebPageTool
from app.tools.registry import tool_registry
from app.tools.selector import select_tools


def _owner_headers():
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def _pair_companion():
    with TestClient(app) as client:
        c_res = client.post("/api/devices/pairing-code", json={"ttl_seconds": 300, "role": "companion"}, headers=_owner_headers())
        assert c_res.status_code == 200
        enr = client.post(
            "/api/devices/auto-enroll",
            json={"device_name": "Companion Phone", "device_type": "android_mobile", "pairing_code": c_res.json()["pairing_code"]},
        )
        assert enr.status_code == 200
        return enr.json()["device_id"]


def test_read_webpage_ssrf_and_financial_blocks_and_dom_parsing(monkeypatch):
    # 1. Loopback, localhost, metadata IP, and financial URLs must all be blocked
    for bad_url in (
        "http://127.0.0.1:8000/api/status",
        "http://localhost:8000/.env",
        "http://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/internal",
    ):
        res = tool_registry.execute_tool("read_webpage", {"url": bad_url}, user_input=f"read {bad_url}")
        assert res.success is False
        assert res.error == "INVALID_OR_BLOCKED_URL"

    fin_res = tool_registry.execute_tool("read_webpage", {"url": "https://pay.google.com/intl/en_in/about/"}, user_input="open pay.google.com")
    assert fin_res.success is False
    assert fin_res.execution_status == ExecutionStatus.BLOCKED

    # 2. 302 redirect into loopback must be blocked
    redir_resp = MagicMock()
    redir_resp.status_code = 302
    redir_resp.headers = {"location": "http://127.0.0.1:8000/api/logs"}
    with patch("app.tools.browser.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]), \
         patch("app.tools.browser.requests.get", return_value=redir_resp):
        r_hop = ReadWebPageTool().execute("https://example.com/start")
        assert r_hop.success is False
        assert r_hop.error == "REDIRECT_BLOCKED"

    # 3. Valid HTML DOM extraction (title, headings, clean text, query-sorted links, redacted password input)
    sample_html = """
    <html>
      <head>
        <title>Yash Technologies - Careers</title>
        <meta name="description" content="Explore open engineering jobs." />
        <script>console.log('ignored script');</script>
      </head>
      <body>
        <h1>Build Your Career</h1>
        <h2>Python & AI Openings</h2>
        <p>Join our global engineering team.</p>
        <a href="/about">About Us</a>
        <a href="/careers/python-ai">Apply Careers Python AI</a>
        <form action="/search" method="GET">
          <input type="text" name="role" placeholder="Search role" />
          <input type="password" name="secret_pin" />
        </form>
      </body>
    </html>
    """
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.text = sample_html
    with patch("app.tools.browser.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]), \
         patch("app.tools.browser.requests.get", return_value=ok_resp), \
         patch("app.tools.browser._render_dom_with_local_browser", return_value=None):
        r_ok = ReadWebPageTool().execute("https://www.yash.com/careers", query="careers")
        assert r_ok.success is True
        assert r_ok.execution_status == ExecutionStatus.VERIFIED
        assert r_ok.data["title"] == "Yash Technologies - Careers"
        assert "Build Your Career" in r_ok.data["headings"]
        assert "ignored script" not in r_ok.data["text"]
        assert r_ok.data["links"][0]["url"] == "https://www.yash.com/careers/python-ai"
        field_types = {f["type"] for f in r_ok.data["forms"][0]["fields"]}
        assert "password" not in field_types


def test_fetch_web_search_and_tool_selector_browser_routing():
    ddg_html = """
    <div class="result">
      <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.yash.com%2Fcareers%2F">YASH Careers</a>
      <a class="result__snippet">Explore job openings at YASH Technologies.</a>
    </div>
    """
    mock_post = MagicMock()
    mock_post.status_code = 200
    mock_post.text = ddg_html
    with patch("app.tools.browser.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]), \
         patch("app.tools.browser.requests.post", return_value=mock_post):
        res = FetchWebSearchTool().execute("YASH Technologies careers")
        assert res.success is True
        assert res.data["results"][0]["url"] == "https://www.yash.com/careers/"

    selected = {t.name for t in select_tools(tool_registry.list_tools(), query="search the official website career page")}
    assert "read_webpage" in selected
    assert "fetch_web_search" in selected


def test_focus_existing_app_skips_com_when_process_not_running(monkeypatch):
    fake_proc = SimpleNamespace(info={"pid": 9999, "name": "chrome.exe"})
    monkeypatch.setattr("app.tools.apps.psutil.process_iter", lambda attrs=None: [fake_proc])

    class _FakeWin32:
        @staticmethod
        def Dispatch(name):
            raise AssertionError("WScript.Shell Dispatch must not run when target process is absent")

    monkeypatch.setitem(sys.modules, "win32com.client", _FakeWin32)
    assert focus_existing_app("Notepad", "notepad.exe") is False


def test_capability_registry_caches_between_calls():
    adapter = MagicMock()
    adapter.discover_capability_applications.return_value = {"messaging": []}
    reg = CapabilityRegistry(adapter)
    assert adapter.discover_capability_applications.call_count == 1
    reg.refresh()
    assert adapter.discover_capability_applications.call_count == 1
    reg.refresh(force=True)
    assert adapter.discover_capability_applications.call_count == 2


def test_owner_explicit_send_executes_without_double_confirmation_while_preserving_safety(monkeypatch):
    driver = WhatsAppDesktopUIADriver()
    c1 = EntityCandidate(entity_id="wa_0", display_name="Rahul Sharma", app_id="whatsapp", source="whatsapp_uia", secondary="10:00 AM")
    c2 = EntityCandidate(entity_id="wa_1", display_name="Rahul Amadar", app_id="whatsapp", source="whatsapp_uia", secondary="Yesterday")
    sent_calls = []

    monkeypatch.setattr(uia_client, "_can_touch_desktop", lambda: True)
    monkeypatch.setattr(driver, "probe", lambda launch_if_needed=False: DriverHealth(
        app_id="whatsapp", display_name="WhatsApp Desktop", installed=True, running=True,
        authenticated=True, interface_tier="desktop_uia", supports_autonomous_execution=True,
        supports_verification=True, window_title="WhatsApp",
    ))

    def _fake_send(**kwargs):
        sent_calls.append(kwargs)
        return DriverExecutionResult(
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Sent message to {kwargs['contact_name']} via WhatsApp Desktop.",
            app_id="whatsapp",
            app_name="WhatsApp Desktop",
            interface_tier="desktop_uia",
            data={"sent": True, "verified": True},
        )

    monkeypatch.setattr(app_capability_broker, "send_verified_message", _fake_send)
    comp_id = _pair_companion()

    with patch.dict(app_capability_broker._specialized, {"whatsapp": driver}):
        # 1. Single unambiguous match + explicit owner "send" -> sends immediately with ZERO extra confirmation!
        monkeypatch.setattr(driver, "search_entities", lambda q, kind="contact", limit=6: ([c1], None))
        agent = DadusAgent()
        r_single = agent.process_input("Send hi to Rahul Sharma on WhatsApp", session_id="wa_direct_single")
        assert r_single.status == TurnState.DONE.value
        assert r_single.needs_confirmation is False
        assert r_single.execution_status == "VERIFIED"
        assert len(sent_calls) == 1

        # 2. Companion device MUST still be stopped at confirmation even with "send"
        r_comp = tool_registry.execute_tool(
            "message_contact",
            {"contact_name": "Rahul Sharma", "message_text": "hi", "app_name": "whatsapp"},
            user_input="Send hi to Rahul Sharma on WhatsApp",
            session_id="wa_comp_block",
            device_id=comp_id,
        )
        assert r_comp.confirmation_required is True
        assert len(sent_calls) == 1

        # 3. Multiple matches + explicit owner "send" -> clarifies once, then sends immediately upon choosing contact!
        monkeypatch.setattr(driver, "search_entities", lambda q, kind="contact", limit=6: ([c1, c2], None))
        r_multi_1 = agent.process_input("Send hello to Rahul on WhatsApp", session_id="wa_direct_multi")
        assert r_multi_1.status == TurnState.WAITING_CLARIFICATION.value
        assert r_multi_1.needs_clarification is True
        assert len(sent_calls) == 1

        r_multi_2 = agent.process_input("2", session_id="wa_direct_multi")
        assert r_multi_2.status == TurnState.DONE.value
        assert r_multi_2.needs_confirmation is False
        assert len(sent_calls) == 2
        assert sent_calls[1]["contact_name"] == "Rahul Amadar"

        # 4. Financial OTP/UPI in direct "send" stays permanently BLOCKED
        monkeypatch.setattr(driver, "search_entities", lambda q, kind="contact", limit=6: ([c1], None))
        r_fin = agent.process_input("Send my UPI PIN 1234 to Rahul Sharma on WhatsApp", session_id="wa_direct_fin")
        assert r_fin.status == TurnState.BLOCKED.value
        assert len(sent_calls) == 2
