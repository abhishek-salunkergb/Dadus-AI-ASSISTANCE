"""Architectural cleanliness & tool-registry completeness invariant tests."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.agent.agent import DadusAgent
from app.agent.cognitive_executive import TOOL_SIDE_EFFECT_MAP
from app.agent.router import intent_router
from app.config.settings import BASE_DIR
from app.tools.base import ExecutionStatus
from app.tools.browser import ReadWebPageTool
from app.tools.registry import tool_registry
from app.tools.selector import TOOL_DOMAINS


def test_every_registered_tool_has_domain_and_side_effect_classification():
    registered = {t.name for t in tool_registry.list_tools() if not t.name.startswith("_test_")}
    missing_domains = registered - set(TOOL_DOMAINS.keys())
    missing_side_effects = registered - set(TOOL_SIDE_EFFECT_MAP.keys())
    assert not missing_domains, f"Tools missing from TOOL_DOMAINS: {sorted(missing_domains)}"
    assert not missing_side_effects, f"Tools missing from TOOL_SIDE_EFFECT_MAP: {sorted(missing_side_effects)}"


def test_stray_root_test_script_removed():
    assert not (Path(BASE_DIR) / "testinhpython.py").exists()


def test_consolidated_intent_router_shared_paths():
    # Fast-path and offline fallback agree cleanly on shared intents
    fast_close, _ = intent_router.route_fast_path("Close Notepad")
    assert fast_close is not None and fast_close.tool_name == "close_app"

    sem_close, _ = intent_router._semantic_parse("Close Notepad")
    assert sem_close is not None and sem_close.tool_name == "close_app"

    fast_vol, _ = intent_router.route_fast_path("set volume to 35")
    assert fast_vol is not None and fast_vol.tool_name == "set_volume" and fast_vol.arguments["level"] == 35

    sem_vol, _ = intent_router._semantic_parse("set volume to 35")
    assert sem_vol is not None and sem_vol.tool_name == "set_volume" and sem_vol.arguments["level"] == 35


def test_tool_registry_decomposed_gateway_preserves_financial_and_schema_guards():
    fin = tool_registry.execute_tool("open_browser", {"url": "https://pay.google.com"}, user_input="pay now")
    assert fin.success is False
    assert fin.execution_status == ExecutionStatus.BLOCKED

    with patch("app.tools.system.GetCurrentTimeTool.execute") as m_time:
        bad = tool_registry.execute_tool("set_volume", {"level": "not_an_int"}, user_input="set volume")
        assert bad.success is False
        assert bad.execution_status == ExecutionStatus.FAILED
        assert not m_time.called


def test_router_avoids_substring_false_positives_on_complex_queries():
    # Conflicting intent markers must defer to LLM rather than hijacking fast-path tools
    for complex_q in (
        "send an email replying to my latest email",
        "delete draft about recruiter emails",
        "what is the current time in Tokyo compared to London",
    ):
        call, reply = intent_router.route_fast_path(complex_q)
        assert call is None and reply is None, f"False-positive fast-path on '{complex_q}'"

    # Direct clean commands still resolve deterministically
    c_time, _ = intent_router.route_fast_path("what time is it")
    assert c_time is not None and c_time.tool_name == "get_current_time"
    c_mail, _ = intent_router.route_fast_path("read my latest email")
    assert c_mail is not None and c_mail.tool_name == "read_latest_email"


def test_read_webpage_blocks_dns_rebinding_peer_ip():
    fake_sock = MagicMock()
    fake_sock.getpeername.return_value = ("127.0.0.1", 8000)
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.raw = SimpleNamespace(_connection=SimpleNamespace(sock=fake_sock))

    with patch("app.tools.browser.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]), \
         patch("app.tools.browser.requests.get", return_value=fake_resp):
        res = ReadWebPageTool().execute("https://example.com/")
        assert res.success is False
        assert res.execution_status == ExecutionStatus.BLOCKED
        assert res.error == "DNS_REBINDING_BLOCKED"
        assert fake_resp.close.called


def test_session_cleanup_preserves_pending_and_audio_cache_prunes(tmp_path):
    from app.api.server import _prune_audio_cache

    agent = DadusAgent()
    idle = agent.get_or_create_session("qa_idle_sess")
    pending = agent.get_or_create_session("qa_pending_sess")
    pending.pending_confirmation_id = "conf_123"
    removed = agent.cleanup_idle_sessions()
    assert removed >= 1
    assert "qa_idle_sess" not in agent._sessions
    assert "qa_pending_sess" in agent._sessions

    for idx in range(4):
        p = tmp_path / f"resp_{idx}.wav"
        p.write_bytes(b"RIFF")
    _prune_audio_cache(tmp_path, max_files=2)
    assert len(list(tmp_path.glob("resp_*.wav"))) == 2

