"""Comprehensive Phase 1 Security & Concurrency Remediation Verification Suite.

Tests all 5 audit findings and threat scenarios without mocking away security/DB/locking behavior:
1. Unauthenticated loopback & LAN access rejection (401 / WS 1008).
2. Unauthenticated auto-enroll elimination & pairing code lifecycle (hash-at-rest, expiry, replay, rate limit).
3. Role-based access control (companion vs owner isolation).
4. Persistent device revocation, token rotation, restart survival, and active WebSocket termination.
5. Session-scoped & device-scoped ConfirmationManager + atomic single-resolution barrier race test.
6. Per-session DadusAgent concurrency guard (same-session BUSY, parallel other-session execution, idle cleanup safety).
7. Non-destructive SQLite schema migration preserving pre-existing paired_devices rows.
"""
import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from starlette.websockets import WebSocketDisconnect

from app.agent.agent import DadusAgent
from app.agent.llm_provider import llm_manager
from app.api.server import app
from app.config.settings import settings
from app.database.database import get_db_context, init_db
from app.database.models import Base, PairedDevice, PairingCodeRecord
from app.devices.device_manager import DeviceManager, DeviceType, PairingAuthError, device_manager
from app.security.confirmations import confirmation_manager
from app.tools.registry import tool_registry


def _owner_headers():
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def _pair_companion(client: TestClient, name: str = "Pixel Companion", role_req: str = "companion"):
    code_res = client.post("/api/devices/pairing-code", json={"ttl_seconds": 300, "role": "companion"}, headers=_owner_headers())
    assert code_res.status_code == 200
    code = code_res.json()["pairing_code"]

    enroll_res = client.post("/api/devices/auto-enroll", json={
        "device_name": name,
        "device_type": "android_mobile",
        "pairing_code": code,
        "role": role_req,
    })
    assert enroll_res.status_code == 200
    data = enroll_res.json()
    return data["device_id"], data["auth_token"], data


# ==============================================================================
# 1. Universal Authentication & Loopback Bypass Elimination
# ==============================================================================
@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/chat", {"message": "What time is it?", "speak_response": False}),
    ("POST", "/api/confirm", {"confirmation_id": "fake", "confirmed": True}),
    ("GET", "/api/tasks", None),
    ("POST", "/api/tasks", {"title": "Unauthorized Task"}),
    ("GET", "/api/memory", None),
    ("POST", "/api/memory", {"key": "k", "value": "v"}),
    ("GET", "/api/devices", None),
    ("POST", "/api/devices/pairing-code", {"ttl_seconds": 60}),
    ("GET", "/api/settings/llm", None),
    ("POST", "/api/settings/llm", {"provider": "auto"}),
    ("GET", "/api/system/permissions", None),
    ("POST", "/api/system/permissions", {"permission": "device_lock", "enabled": False}),
    ("POST", "/api/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
    ("GET", "/api/voice/state", None),
    ("POST", "/api/voice/state", {"state": "listening"}),
    ("GET", "/api/apps", None),
])
def test_loopback_client_without_token_is_rejected_401(method, path, body):
    """Requests from localhost / testclient without Bearer credentials must fail closed with 401."""
    client = TestClient(app)
    if method == "GET":
        resp = client.get(path)
    else:
        resp = client.post(path, json=body)
    assert resp.status_code == 401, f"{method} {path} unexpectedly returned {resp.status_code}"


def test_public_health_and_minimal_status_vs_authenticated_status():
    """Public /api/status must omit tools and pending actions until authenticated."""
    client = TestClient(app)
    h = client.get("/api/health")
    assert h.status_code == 200

    pub_status = client.get("/api/status")
    assert pub_status.status_code == 200
    pdata = pub_status.json()
    assert pdata["authenticated"] is False
    assert "tools" not in pdata
    assert "latest_pending" not in pdata

    auth_status = client.get("/api/status", headers=_owner_headers())
    assert auth_status.status_code == 200
    adata = auth_status.json()
    assert adata["authenticated"] is True
    assert adata["role"] == "owner"
    assert adata["tool_count"] >= 20


def test_unauthenticated_websocket_rejected_even_from_loopback():
    """WebSocket /ws/voice-state must reject connections without valid token even on loopback."""
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws/voice-state"):
                pass
        assert exc.value.code == 1008


# ==============================================================================
# 2. Authorized Enrollment, Pairing Code Security, Replay & Brute-Force Limits
# ==============================================================================
def test_pairing_code_hashed_at_rest_single_use_and_prevents_escalation():
    """Pairing codes are hashed at rest, single-use, and cannot escalate companion -> owner."""
    with TestClient(app) as client:
        # Unauthenticated enrollment with missing/bad credentials rejected
        for bad_payload in [
            {"device_name": "Rogue", "device_type": "android_mobile"},
            {"device_name": "Rogue", "device_type": "android_mobile", "pairing_code": "BADCODE"},
            {"device_name": "Rogue", "device_type": "android_mobile", "owner_token": "wrong-secret"},
        ]:
            r = client.post("/api/devices/auto-enroll", json=bad_payload)
            assert r.status_code == 401

        code_res = client.post("/api/devices/pairing-code", json={"ttl_seconds": 300, "role": "companion"}, headers=_owner_headers())
        assert code_res.status_code == 200
        raw_code = code_res.json()["pairing_code"]

        # Verify code is stored hashed (SHA-256) in SQLite, never plaintext
        with get_db_context() as db:
            rec = db.query(PairingCodeRecord).filter(PairingCodeRecord.code_id == code_res.json()["code_id"]).first()
            assert rec is not None
            assert rec.code_hash.startswith("sha256:")
            assert raw_code not in rec.code_hash

        # Enroll companion (attempting to request role='owner' must NOT escalate!)
        dev_id, token, data = None, None, None
        enroll_res = client.post("/api/devices/auto-enroll", json={
            "device_name": "Companion Phone",
            "device_type": "android_mobile",
            "pairing_code": raw_code,
            "role": "owner",
        })
        assert enroll_res.status_code == 200
        data = enroll_res.json()
        assert data["role"] == "companion"
        dev_id, token = data["device_id"], data["auth_token"]

        # Verify device token stored hashed in SQLite
        with get_db_context() as db:
            drow = db.query(PairedDevice).filter(PairedDevice.device_id == dev_id).first()
            assert drow is not None
            assert drow.auth_token.startswith("sha256:")
            assert token not in drow.auth_token
            assert "auth_token" not in drow.to_dict()

        # Replay of the exact same pairing code must fail
        replay_res = client.post("/api/devices/auto-enroll", json={
            "device_name": "Attacker Replay",
            "device_type": "android_mobile",
            "pairing_code": raw_code,
        })
        assert replay_res.status_code == 401


def test_expired_pairing_code_and_rate_limit():
    """Expired pairing codes are rejected and repeated bad guesses trigger 429 rate limiting."""
    dm = DeviceManager()
    info = dm.create_pairing_code(ttl_seconds=60)
    with get_db_context() as db:
        row = db.query(PairingCodeRecord).filter(PairingCodeRecord.code_id == info["code_id"]).first()
        row.expires_at = datetime.utcnow() - timedelta(seconds=5)

    with pytest.raises(PairingAuthError) as exc:
        dm.auto_enroll_device("Late Device", DeviceType.ANDROID_MOBILE, pairing_code=info["pairing_code"], ip_address="10.0.0.50")
    assert exc.value.code == "PAIRING_CODE_EXPIRED"

    # Trigger rate limit with repeated bad pairing attempts from same IP
    for _ in range(5):
        with pytest.raises(PairingAuthError) as bad:
            dm.auto_enroll_device("Brute", DeviceType.ANDROID_MOBILE, pairing_code="WRONG1", ip_address="10.0.0.77")
        assert bad.value.status_code == 401

    with pytest.raises(PairingAuthError) as blocked:
        dm.auto_enroll_device("Brute", DeviceType.ANDROID_MOBILE, pairing_code="WRONG1", ip_address="10.0.0.77")
    assert blocked.value.status_code == 429
    assert blocked.value.code == "RATE_LIMITED"


# ==============================================================================
# 3. Companion Least-Privilege RBAC
# ==============================================================================
def test_companion_device_denied_owner_admin_routes():
    """Companion device tokens must get 403 on owner-only admin routes and other devices' endpoints."""
    with TestClient(app) as client:
        dev_a, tok_a, _ = _pair_companion(client, "Companion A")
        dev_b, tok_b, _ = _pair_companion(client, "Companion B")
        comp_a_headers = {"Authorization": f"Bearer {tok_a}", "X-Device-ID": dev_a}

        # Companion CAN use chat & see own device
        chat_res = client.post("/api/chat", json={"message": "What time is it?", "speak_response": False}, headers=comp_a_headers)
        assert chat_res.status_code == 200
        list_res = client.get("/api/devices", headers=comp_a_headers)
        assert list_res.status_code == 200
        ids = [d["device_id"] for d in list_res.json()["devices"]]
        assert ids == [dev_a]

        # Companion CANNOT access owner-only routes
        for method, path, payload in [
            ("POST", "/api/devices/pairing-code", {"ttl_seconds": 60}),
            ("GET", "/api/settings/llm", None),
            ("POST", "/api/settings/llm", {"provider": "auto"}),
            ("POST", "/api/system/permissions", {"permission": "device_lock", "enabled": False}),
            ("POST", "/api/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
            ("POST", "/api/devices/sync-attached", None),
        ]:
            res = client.get(path, headers=comp_a_headers) if method == "GET" else client.post(path, json=payload, headers=comp_a_headers)
            assert res.status_code == 403, f"Companion escaped RBAC on {method} {path}: {res.status_code}"

        # Companion A CANNOT revoke or rotate Companion B
        assert client.post(f"/api/devices/{dev_b}/revoke", headers=comp_a_headers).status_code == 403
        assert client.post(f"/api/devices/{dev_b}/rotate-token", headers=comp_a_headers).status_code == 403


# ==============================================================================
# 4. Revocation Persistence, Token Rotation & Active WebSocket Termination
# ==============================================================================
def test_device_revocation_persists_across_restart_and_closes_websocket():
    """Revoking a device persists across reload/restart, blocks re-enroll, and closes active WebSockets."""
    with TestClient(app) as client:
        dev_id, token, _ = _pair_companion(client, "Revokable Phone")
        comp_headers = {"Authorization": f"Bearer {token}", "X-Device-ID": dev_id}

        # Acquire single-use WebSocket ticket instead of putting reusable token in URL
        t_res = client.post("/api/ws-ticket", headers=comp_headers)
        assert t_res.status_code == 200
        ws_ticket = t_res.json()["ticket"]

        # Connect active authenticated WebSocket and verify initial state frame
        with client.websocket_connect(f"/ws/voice-state?ticket={ws_ticket}&device_id={dev_id}") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "state"

            # Owner revokes device while WebSocket is open
            rev_res = client.post(f"/api/devices/{dev_id}/revoke", headers=_owner_headers())
            assert rev_res.status_code == 200
            assert rev_res.json()["status"] == "revoked"

            # Server closes WebSocket cleanly with 1008
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()

        # Revoked token rejected on REST & WS & verify & auto-enroll re-auth
        assert client.get("/api/devices", headers=comp_headers).status_code == 401
        assert client.get(f"/api/devices/verify?device_id={dev_id}&token={token}").status_code == 403
        assert client.post("/api/devices/auto-enroll", json={
            "device_name": "Revokable Phone",
            "device_type": "android_mobile",
            "existing_device_id": dev_id,
            "existing_token": token,
        }).status_code in (401, 403)

        # Simulate full process restart reading from SQLite
        restarted_dm = DeviceManager()
        assert restarted_dm.authenticate_device(dev_id, token) is False
        assert restarted_dm.authenticate_bearer(token, dev_id) is None
        with get_db_context() as db:
            row = db.query(PairedDevice).filter(PairedDevice.device_id == dev_id).first()
            assert row.is_revoked is True
            assert row.revoked_at is not None


def test_device_token_rotation_invalidates_previous_token():
    """Rotating a device token issues a working replacement and immediately invalidates the old token."""
    with TestClient(app) as client:
        dev_id, old_token, _ = _pair_companion(client, "Rotatable Tablet")

        rot_res = client.post(f"/api/devices/{dev_id}/rotate-token", headers={
            "Authorization": f"Bearer {old_token}",
            "X-Device-ID": dev_id,
        })
        assert rot_res.status_code == 200
        new_token = rot_res.json()["auth_token"]
        assert new_token != old_token

        # Old token rejected, new token accepted
        assert client.post("/api/chat", json={"message": "hello", "speak_response": False}, headers={
            "Authorization": f"Bearer {old_token}", "X-Device-ID": dev_id
        }).status_code == 401
        assert client.post("/api/chat", json={"message": "hello", "speak_response": False}, headers={
            "Authorization": f"Bearer {new_token}", "X-Device-ID": dev_id
        }).status_code == 200


# ==============================================================================
# 5. Session-Scoped & Device-Scoped Confirmation Isolation + Concurrency Race
# ==============================================================================
def test_confirmation_session_and_device_isolation_and_atomic_race():
    """Confirmations are isolated per session/device and cannot be double-resolved under contention."""
    with TestClient(app) as client:
        dev_a, tok_a, _ = _pair_companion(client, "Device A")
        dev_b, tok_b, _ = _pair_companion(client, "Device B")
        hdr_a = {"Authorization": f"Bearer {tok_a}", "X-Device-ID": dev_a}
        hdr_b = {"Authorization": f"Bearer {tok_b}", "X-Device-ID": dev_b}

        # Device A triggers confirmation-required action in sess_A (host file deletion is owner-only)
        res_gate = tool_registry.execute_tool(
            "send_email",
            {"to": "alice@example.com", "subject": "Confirmation Race", "body": "Isolated check"},
            session_id="sess_A",
            device_id=dev_a,
        )
        assert res_gate.confirmation_required is True
        cid_a = res_gate.confirmation_id
        assert cid_a and len(cid_a) >= 16

        # Device B saying 'yes' in sess_B MUST NOT confirm Device A's action
        r_b_yes = client.post("/api/chat", json={
            "message": "yes",
            "session_id": "sess_B",
            "speak_response": False
        }, headers=hdr_b)
        assert r_b_yes.status_code == 200
        assert r_b_yes.json().get("tool_called") != "send_email"
        assert confirmation_manager.get_action(cid_a, session_id="sess_A", device_id=dev_a).status == "pending"

        # Device B trying to approve cid_a via /api/confirm (wrong session AND even guessed session) is blocked
        assert client.post("/api/confirm", json={
            "confirmation_id": cid_a, "confirmed": True, "session_id": "sess_B"
        }, headers=hdr_b).status_code == 400
        assert client.post("/api/confirm", json={
            "confirmation_id": cid_a, "confirmed": True, "session_id": "sess_A"
        }, headers=hdr_b).status_code == 400

        # Barrier race: 6 threads attempt to resolve cid_a for sess_A + dev_a simultaneously
        barrier = threading.Barrier(6)
        winners = []
        w_lock = threading.Lock()

        def try_resolve():
            barrier.wait()
            res = confirmation_manager.resolve_action(cid_a, confirmed=False, session_id="sess_A", device_id=dev_a)
            with w_lock:
                winners.append(res)

        threads = [threading.Thread(target=try_resolve) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        non_null = [w for w in winners if w is not None]
        assert len(non_null) == 1


# ==============================================================================
# 6. DadusAgent Concurrency Guard & Active Cleanup Protection
# ==============================================================================
def test_agent_same_session_busy_guard_other_session_parallel_and_cleanup_safe(monkeypatch):
    """Overlapping calls to one session return BUSY without blocking unrelated sessions or losing state."""
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-valid-key-123456")
    entered = threading.Event()
    release = threading.Event()

    def slow_llm(messages, tools=None, backend_override=None):
        user_txt = messages[-1]["content"]
        if "slow_trigger" in user_txt:
            entered.set()
            assert release.wait(timeout=5.0)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Finished slow task.", tool_calls=None))])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Fast reply on independent session.", tool_calls=None))])

    monkeypatch.setattr(llm_manager, "chat_completion", slow_llm)
    agent = DadusAgent()

    first_result = {}

    def run_first():
        first_result["resp"] = agent.process_input("Please explain slow_trigger now", session_id="busy_sess")

    t1 = threading.Thread(target=run_first)
    t1.start()
    assert entered.wait(timeout=3.0), "First request never entered LLM call"

    # Overlapping call to the SAME session returns BUSY immediately without blocking
    t0 = time.monotonic()
    overlap_resp = agent.process_input("Hello while busy", session_id="busy_sess")
    elapsed_overlap = time.monotonic() - t0
    assert overlap_resp.status == "BUSY"
    assert overlap_resp.execution_status == "FAILED"
    assert elapsed_overlap < 1.0

    # Parallel call to a DIFFERENT session completes immediately (no global lock held across LLM I/O!)
    t0_other = time.monotonic()
    other_resp = agent.process_input("What is quantum computing?", session_id="independent_sess")
    elapsed_other = time.monotonic() - t0_other
    assert other_resp.status == "DONE"
    assert "Fast reply" in other_resp.text
    assert elapsed_other < 1.0

    # Idle session cleanup while busy_sess is active must NOT evict busy_sess
    agent.cleanup_idle_sessions(keep_session_ids={"independent_sess"})
    assert "busy_sess" in agent._sessions

    release.set()
    t1.join(timeout=5.0)
    assert first_result["resp"].status == "DONE"

    # Once finished and idle, cleanup evicts it cleanly while preserving kept sessions
    evicted_after = agent.cleanup_idle_sessions(keep_session_ids={"independent_sess"})
    assert evicted_after >= 1
    assert "busy_sess" not in agent._sessions
    assert "independent_sess" in agent._sessions


# ==============================================================================
# 7. Non-Destructive Existing SQLite Migration Preservation
# ==============================================================================
def test_existing_legacy_sqlite_migrates_without_losing_paired_devices(tmp_path):
    """Existing SQLite paired_devices rows survive Phase 1 security schema migration intact."""
    db_path = tmp_path / "legacy_dadus.db"
    test_engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})

    # Create pre-remediation legacy schema without role, is_revoked, revoked_at, token_expires_at
    with test_engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE paired_devices (
                device_id VARCHAR(100) PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                device_type VARCHAR(50) NOT NULL,
                capabilities_json TEXT DEFAULT '[]',
                ip_address VARCHAR(100),
                auth_token VARCHAR(255) NOT NULL,
                is_active BOOLEAN DEFAULT 1,
                last_active DATETIME,
                created_at DATETIME
            )
        """))
        conn.execute(text("""
            INSERT INTO paired_devices (device_id, name, device_type, capabilities_json, ip_address, auth_token, is_active)
            VALUES ('dev_legacy123', 'Legacy Phone', 'android_mobile', '["audio_playback"]', '192.168.1.44', 'sha256:legacyhash', 1)
        """))

    init_db(target_engine=test_engine)

    with test_engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(paired_devices)")).fetchall()}
        assert {"role", "is_revoked", "revoked_at", "token_expires_at"}.issubset(cols)
        tables = {row[0] for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
        assert "pairing_codes" in tables

        # Existing legacy row data preserved
        SessionLocal = sessionmaker(bind=test_engine)
        s = SessionLocal()
        try:
            row = s.query(PairedDevice).filter(PairedDevice.device_id == "dev_legacy123").first()
            assert row is not None
            assert row.name == "Legacy Phone"
            assert row.auth_token == "sha256:legacyhash"
            assert row.role == "companion"
            assert row.is_revoked is False
        finally:
            s.close()
    test_engine.dispose()
