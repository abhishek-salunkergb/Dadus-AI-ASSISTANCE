"""Tests for Hybrid Intelligence routing, context-aware model tiering, privacy-safe metrics, and safety."""
from types import SimpleNamespace
from unittest.mock import patch
from fastapi.testclient import TestClient

from app.agent.agent import DadusAgent
from app.agent.llm_provider import llm_manager
from app.agent.metrics import routing_metrics
from app.agent.router import intent_router
from app.api.server import app
from app.devices.device_manager import device_manager
from app.tools.gmail import GmailClient


def _owner_headers():
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def _fake_llm_response(content: str = "", tool_name: str = None, arguments: str = "{}"):
    if tool_name:
        tc = SimpleNamespace(
            id="call_test_1",
            function=SimpleNamespace(name=tool_name, arguments=arguments),
        )
        msg = SimpleNamespace(content="", tool_calls=[tc])
    else:
        msg = SimpleNamespace(content=content, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def test_deterministic_commands_skip_llm_even_when_backend_configured():
    routing_metrics.reset()
    agent = DadusAgent()

    with patch.object(
        llm_manager,
        "resolve_active_backend",
        return_value={"provider": "openai", "model": "gpt-4o", "tier": "standard", "api_key": "sk-test", "base_url": "https://api.openai.com/v1"},
    ), patch.object(
        llm_manager,
        "chat_completion",
        side_effect=AssertionError("LLM must NOT be invoked for deterministic commands!"),
    ):
        for cmd in [
            "Hey Dadus, hi",
            "What time is it?",
            "List tasks",
            "Stop speaking",
            "Thanks",
            "Turn up the volume",
        ]:
            resp = agent.process_input(cmd, session_id="det_test_sess")
            assert resp.status in ("DONE", "READY"), f"Unexpected status on '{cmd}': {resp}"

        # Natural reminder with explicit time or missing time runs via deterministic CreateReminderTool
        rem_missing_time = agent.process_input(
            "Remind me tomorrow to follow up with Vikram",
            session_id="det_rem_sess",
        )
        assert rem_missing_time.needs_clarification is True
        assert "time" in rem_missing_time.text.lower()

        # Ambiguous bare commands ask clarification deterministically
        open_bare = agent.process_input("open", session_id="det_open_sess")
        assert open_bare.needs_clarification is True

    snap = routing_metrics.snapshot()
    assert snap["deterministic_count"] >= 6
    assert snap["clarification_count"] >= 2
    assert snap["llm_count"] == 0


def test_complex_queries_reach_llm_and_model_tiering_works():
    routing_metrics.reset()
    agent = DadusAgent()

    tier_calls = []

    def _mock_chat(messages, tools=None):
        tier_calls.append(getattr(llm_manager._tier_local, "tier", "standard"))
        return _fake_llm_response(content="Here is a concise summary of the architectural trade-offs.")

    with patch.object(
        llm_manager,
        "get_config",
        return_value={
            "provider": "openai",
            "model": "gpt-4o",
            "fast_model": "gpt-4o-mini",
            "complex_model": "gpt-4o",
            "api_key": "sk-test",
            "base_url": "https://api.openai.com/v1",
            "ollama_url": "http://localhost:11434",
            "temperature": 0.2,
            "has_api_key": True,
        },
    ), patch.object(llm_manager, "chat_completion", side_effect=_mock_chat):
        fast_backend = llm_manager.resolve_active_backend(complexity="fast")
        complex_backend = llm_manager.resolve_active_backend(complexity="complex")
        assert fast_backend["model"] == "gpt-4o-mini"
        assert complex_backend["model"] == "gpt-4o"

        r_complex = agent.process_input(
            "Please summarize and compare local deterministic routing versus cloud LLM reasoning step by step.",
            session_id="complex_sess_1",
        )
        assert r_complex.status == "DONE"
        assert "architectural trade-offs" in r_complex.text.lower()

        r_light = agent.process_input(
            "Tell me an interesting trivia fact about Saturn rings.",
            session_id="light_sess_1",
        )
        assert r_light.status == "DONE"

    assert tier_calls[0] == "complex"
    assert tier_calls[1] == "fast"
    snap = routing_metrics.snapshot()
    assert snap["llm_count"] == 2
    assert snap["model_tier_counts"]["complex"] >= 1
    assert snap["model_tier_counts"]["fast"] >= 1


def test_multi_turn_email_context_and_draft_clarification_flow():
    routing_metrics.reset()
    agent = DadusAgent()

    mock_search_payload = {
        "messages": [{"id": "m_hr_1", "threadId": "thr_hr_1"}]
    }
    mock_detail_payload = {
        "id": "m_hr_1",
        "threadId": "thr_hr_1",
        "snippet": "Please confirm your availability for Thursday 3 PM.",
        "payload": {
            "headers": [
                {"name": "From", "value": "HR Team <hr@example.com>"},
                {"name": "Subject", "value": "Interview Scheduling"},
            ],
            "mimeType": "text/plain",
            "body": {"data": "UGxlYXNlIGNvbmZpcm0geW91ciBhdmFpbGFiaWxpdHkgZm9yIFRodXJzZGF5IDMgUE0u"},
        },
    }

    seen_prompts = []

    def _mock_chat(messages, tools=None):
        seen_prompts.append(messages[0]["content"])
        last_user = next((m["content"].lower() for m in reversed(messages) if m.get("role") == "user"), "")
        has_tool_obs = messages[-1].get("role") == "tool"
        if "latest email" in last_user:
            if not has_tool_obs:
                return _fake_llm_response(tool_name="search_emails", arguments='{"query": "from:HR", "limit": 3}')
            return _fake_llm_response(content="HR sent an email asking for your Thursday 3 PM interview availability.")
        if "what do they want" in last_user:
            assert "hr@example.com" in messages[0]["content"].lower()
            return _fake_llm_response(content="They want you to confirm Thursday 3 PM availability.")
        if "draft a reply" in last_user:
            if not has_tool_obs:
                return _fake_llm_response(
                    tool_name="draft_email",
                    arguments='{"to": "hr@example.com", "subject": "Re: Interview Scheduling", "body": "Hi HR Team, I confirm my availability for Thursday at 3 PM.", "thread_id": "thr_hr_1"}',
                )
            return _fake_llm_response(content="I created a draft reply to hr@example.com in thread thr_hr_1.")
        if "make it shorter" in last_user:
            assert "active email draft" in messages[0]["content"].lower()
            return _fake_llm_response(content="Shorter draft: Confirmed for Thursday at 3 PM. Thank you!")
        return _fake_llm_response(content="OK")

    with patch.object(GmailClient, "is_connected", return_value=True), \
         patch.object(GmailClient, "get_token", return_value="fake-token"), \
         patch("app.tools.gmail.requests.get") as m_get, \
         patch("app.tools.gmail.requests.post") as m_post, \
         patch.object(
             llm_manager,
             "resolve_active_backend",
             return_value={"provider": "openai", "model": "gpt-4o", "tier": "complex", "api_key": "sk-test", "base_url": "https://api.openai.com/v1"},
         ), \
         patch.object(llm_manager, "chat_completion", side_effect=_mock_chat):
        m_get.return_value.status_code = 200
        m_get.return_value.json.side_effect = [mock_search_payload, mock_detail_payload]
        m_post.return_value.status_code = 200
        m_post.return_value.json.return_value = {"id": "draft_hr_1", "message": {"id": "m_draft", "threadId": "thr_hr_1"}}

        sid = "email_multi_turn_1"
        r1 = agent.process_input("Find the latest email from HR", session_id=sid)
        assert r1.status == "DONE"
        r2 = agent.process_input("What do they want?", session_id=sid)
        assert "Thursday" in r2.text
        r3 = agent.process_input("Draft a reply", session_id=sid)
        assert "draft" in r3.text.lower()
        r4 = agent.process_input("Make it shorter", session_id=sid)
        assert "Confirmed for Thursday at 3 PM" in r4.text


def test_offline_fallback_confirmation_financial_block_and_privacy_safe_metrics():
    routing_metrics.reset()
    agent = DadusAgent()

    # 1. Offline mode (no LLM backend) still executes deterministic controls cleanly
    with patch.object(llm_manager, "resolve_active_backend", return_value=None):
        off_resp = agent.process_input("What time is it?", session_id="off_sess_1")
        assert off_resp.execution_status in ("VERIFIED", "EXECUTED")

    # 2. Failed LLM raises -> tracks llm_fallback_count while gracefully executing semantic parser
    with patch.object(
        llm_manager,
        "resolve_active_backend",
        return_value={"provider": "openai", "model": "gpt-4o-mini", "tier": "fast", "api_key": "sk-test", "base_url": "https://api.openai.com/v1"},
    ), patch.object(llm_manager, "chat_completion", side_effect=RuntimeError("Simulated API outage")):
        fb_resp = agent.process_input("Remember that my favorite framework is FastAPI", session_id="fb_sess_1")
        assert fb_resp.execution_status in ("VERIFIED", "EXECUTED")

    # 3. Financial action blocked cleanly and tracked in blocked_count
    secret_otp_text = "Send Rs 500 via GPay to alice@okicici with PIN 4821 OTP 918273"
    fin_resp = agent.process_input(secret_otp_text, session_id="fin_metrics_sess")
    assert fin_resp.execution_status == "BLOCKED"

    # 4. Authenticated /api/metrics/routing returns counts & latencies without leaking raw user messages or tokens
    client = TestClient(app)
    res_unauth = client.get("/api/metrics/routing")
    assert res_unauth.status_code == 401

    res = client.get("/api/metrics/routing", headers=_owner_headers())
    assert res.status_code == 200
    metrics_payload = res.json()["metrics"]
    assert metrics_payload["total_requests"] >= 3
    assert metrics_payload["llm_fallback_count"] >= 1
    assert metrics_payload["blocked_count"] >= 1
    assert "avg_deterministic_ms" in metrics_payload
    assert "outcomes_by_status" in metrics_payload

    serialized = str(metrics_payload)
    assert "alice@okicici" not in serialized
    assert "4821" not in serialized
    assert "918273" not in serialized
    assert "sk-test" not in serialized
