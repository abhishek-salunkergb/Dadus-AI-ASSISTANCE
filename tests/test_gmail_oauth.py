"""Regression tests for Gmail OAuth 2.0 + PKCE configuration, flow, RBAC, and callback security."""
import json
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api.server import app
from app.devices.device_manager import device_manager
from app.tools.gmail import GmailClient


def _owner_headers():
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}


def _pair_companion(client: TestClient, name: str = "Gmail Test Companion"):
    code_res = client.post(
        "/api/devices/pairing-code",
        json={"ttl_seconds": 300, "role": "companion"},
        headers=_owner_headers(),
    )
    assert code_res.status_code == 200
    enr = client.post(
        "/api/devices/auto-enroll",
        json={
            "device_name": name,
            "device_type": "android_mobile",
            "pairing_code": code_res.json()["pairing_code"],
        },
    )
    assert enr.status_code == 200
    body = enr.json()
    return body["device_id"], body["auth_token"]


@pytest.fixture(autouse=True)
def isolated_gmail_paths(tmp_path, monkeypatch):
    """Isolates Gmail OAuth files and state from real host credentials."""
    token_path = tmp_path / "credentials" / "gmail_token.json"
    cfg_path = tmp_path / "credentials" / "credentials.json"
    monkeypatch.setattr(GmailClient, "TOKEN_PATHS", [token_path, cfg_path])
    monkeypatch.setattr(GmailClient, "CLIENT_CONFIG_PATHS", [cfg_path])
    monkeypatch.setattr(GmailClient, "_pending_oauth_states", {})
    for env_key in (
        "GMAIL_ACCESS_TOKEN",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "GMAIL_CLIENT_ID",
        "GMAIL_CLIENT_SECRET",
    ):
        monkeypatch.delenv(env_key, raising=False)
    return {"token_path": token_path, "cfg_path": cfg_path}


def test_gmail_client_scopes_and_unauthenticated_client_config(isolated_gmail_paths):
    assert GmailClient.SCOPES == [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
        "https://www.googleapis.com/auth/gmail.send",
    ]

    # Saving client credentials alone must NOT mark Gmail as connected
    saved = GmailClient.save_oauth_client_config(
        raw_json={
            "installed": {
                "client_id": "test-client-id.apps.googleusercontent.com",
                "client_secret": "test-client-secret",
                "redirect_uris": ["http://localhost:8000/api/gmail/oauth/callback"],
            }
        }
    )
    assert saved["client_configured"] is True
    assert isolated_gmail_paths["cfg_path"].exists()
    assert GmailClient.is_connected() is False

    status = GmailClient.get_connection_status()
    assert status["connected"] is False
    assert status["client_configured"] is True
    assert "client_secret" not in status
    assert "access_token" not in status
    assert "refresh_token" not in status


def test_gmail_oauth_pkce_flow_exchange_and_replay_protection(isolated_gmail_paths):
    GmailClient.save_oauth_client_config(
        client_id="cid-123.apps.googleusercontent.com",
        client_secret="csec-abc",
    )
    redirect_uri = "http://127.0.0.1:8000/api/gmail/oauth/callback"
    started = GmailClient.start_oauth_flow(redirect_uri=redirect_uri, device_id="host_pc")

    parsed = urllib.parse.urlparse(started["auth_url"])
    qs = urllib.parse.parse_qs(parsed.query)
    assert parsed.netloc == "accounts.google.com"
    assert qs["client_id"] == ["cid-123.apps.googleusercontent.com"]
    assert qs["redirect_uri"] == [redirect_uri]
    assert qs["access_type"] == ["offline"]
    assert qs["code_challenge_method"] == ["S256"]
    assert len(qs["code_challenge"][0]) >= 40
    for scope in GmailClient.SCOPES:
        assert scope in qs["scope"][0]

    tok_resp = MagicMock()
    tok_resp.status_code = 200
    tok_resp.json.return_value = {
        "access_token": "ya29.test_access_tok",
        "refresh_token": "1//test_refresh_tok",
        "expires_in": 3600,
        "scope": " ".join(GmailClient.SCOPES),
    }
    prof_resp = MagicMock()
    prof_resp.status_code = 200
    prof_resp.json.return_value = {"emailAddress": "owner@example.com"}

    with patch("app.tools.gmail.requests.post", return_value=tok_resp) as m_post, \
         patch("app.tools.gmail.requests.get", return_value=prof_resp):
        done = GmailClient.complete_oauth_callback(code="auth_code_xyz", state=started["state"])

    assert done["success"] is True
    assert done["account_email"] == "owner@example.com"
    assert m_post.called
    assert "code_verifier" in m_post.call_args.kwargs["data"]
    assert isolated_gmail_paths["token_path"].exists()
    assert GmailClient.is_connected() is True
    assert GmailClient.get_token() == "ya29.test_access_tok"

    status = GmailClient.get_connection_status()
    assert status["connected"] is True
    assert status["account_email"] == "owner@example.com"
    assert status["can_refresh"] is True
    assert status["missing_scopes"] == []

    # Replaying same state must be rejected
    replay = GmailClient.complete_oauth_callback(code="auth_code_xyz", state=started["state"])
    assert replay["success"] is False
    assert replay["error"] == "INVALID_OR_EXPIRED_STATE"


def test_gmail_oauth_rejects_expired_state_and_error_callback(isolated_gmail_paths):
    GmailClient.save_oauth_client_config(
        client_id="cid-exp.apps.googleusercontent.com",
        client_secret="csec-exp",
    )
    started = GmailClient.start_oauth_flow(redirect_uri="http://127.0.0.1:8000/api/gmail/oauth/callback")
    GmailClient._pending_oauth_states[started["state"]]["expires_at"] = time.time() - 5

    expired = GmailClient.complete_oauth_callback(code="abc", state=started["state"])
    assert expired["success"] is False
    assert expired["error"] == "INVALID_OR_EXPIRED_STATE"

    started2 = GmailClient.start_oauth_flow(redirect_uri="http://127.0.0.1:8000/api/gmail/oauth/callback")
    denied = GmailClient.complete_oauth_callback(code=None, state=started2["state"], error="access_denied")
    assert denied["success"] is False
    assert denied["error"] == "OAUTH_ACCESS_DENIED"
    assert GmailClient.is_connected() is False


def test_gmail_expired_token_refresh_falls_back_to_client_config(isolated_gmail_paths):
    GmailClient.save_oauth_client_config(
        client_id="cid-ref.apps.googleusercontent.com",
        client_secret="csec-ref",
    )
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    isolated_gmail_paths["token_path"].write_text(
        json.dumps(
            {
                "access_token": "ya29.old",
                "refresh_token": "1//keep_refresh",
                "expiry": past,
            }
        ),
        encoding="utf-8",
    )

    ref_resp = MagicMock()
    ref_resp.status_code = 200
    ref_resp.json.return_value = {"access_token": "ya29.new_fresh", "expires_in": 3600}

    with patch("app.tools.gmail.requests.post", return_value=ref_resp):
        tok = GmailClient.get_token()

    assert tok == "ya29.new_fresh"
    saved_data = json.loads(isolated_gmail_paths["token_path"].read_text(encoding="utf-8"))
    assert saved_data["refresh_token"] == "1//keep_refresh"


def test_gmail_oauth_api_rbac_and_callback_security(isolated_gmail_paths):
    with TestClient(app) as client:
        comp_id, comp_tok = _pair_companion(client)
        comp_hdr = {"Authorization": f"Bearer {comp_tok}", "X-Device-ID": comp_id}
        own_hdr = _owner_headers()

        # Unauthenticated requests to owner OAuth endpoints must fail closed (401)
        assert client.get("/api/gmail/oauth/status").status_code == 401
        assert client.post("/api/gmail/oauth/client-config", json={"client_id": "a", "client_secret": "b"}).status_code == 401
        assert client.post("/api/gmail/oauth/start").status_code == 401
        assert client.post("/api/gmail/oauth/disconnect").status_code == 401
        assert client.post("/api/gmail/oauth/callback").status_code == 401

        # Companion device must be denied (403)
        assert client.get("/api/gmail/oauth/status", headers=comp_hdr).status_code == 403
        assert client.post("/api/gmail/oauth/client-config", json={"client_id": "a", "client_secret": "b"}, headers=comp_hdr).status_code == 403
        assert client.post("/api/gmail/oauth/start", headers=comp_hdr).status_code == 403
        assert client.post("/api/gmail/oauth/disconnect", headers=comp_hdr).status_code == 403

        # Starting without client config yields 400 GMAIL_CLIENT_CONFIG_MISSING
        missing_res = client.post("/api/gmail/oauth/start", headers=own_hdr)
        assert missing_res.status_code == 400
        assert missing_res.json()["error"] == "GMAIL_CLIENT_CONFIG_MISSING"

        # Owner saves OAuth client config & starts flow
        save_res = client.post(
            "/api/gmail/oauth/client-config",
            json={"client_id": "cid-api.apps.googleusercontent.com", "client_secret": "csec-api"},
            headers=own_hdr,
        )
        assert save_res.status_code == 200
        assert save_res.json()["client_configured"] is True

        start_res = client.post("/api/gmail/oauth/start", headers=own_hdr)
        assert start_res.status_code == 200
        auth_url = start_res.json()["auth_url"]
        state_val = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)["state"][0]

        # Bad CSRF state on GET callback fails cleanly with 400
        bad_cb = client.get("/api/gmail/oauth/callback?code=fake&state=wrong_state")
        assert bad_cb.status_code == 400

        # Valid loopback GET callback (without Bearer header) completes exchange and notifies opener
        tok_resp = MagicMock()
        tok_resp.status_code = 200
        tok_resp.json.return_value = {
            "access_token": "ya29.api_tok",
            "refresh_token": "1//api_refresh",
            "expires_in": 3600,
            "scope": " ".join(GmailClient.SCOPES),
        }
        prof_resp = MagicMock()
        prof_resp.status_code = 200
        prof_resp.json.return_value = {"emailAddress": "dadus.owner@gmail.com"}

        with patch("app.tools.gmail.requests.post", return_value=tok_resp), \
             patch("app.tools.gmail.requests.get", return_value=prof_resp):
            ok_cb = client.get(f"/api/gmail/oauth/callback?code=real_code&state={urllib.parse.quote(state_val)}")

        assert ok_cb.status_code == 200
        assert "dadus-gmail-oauth" in ok_cb.text
        assert GmailClient.is_connected() is True

        # Status & mobile policy report connected safely without leaking raw secrets
        st_res = client.get("/api/gmail/oauth/status", headers=own_hdr)
        assert st_res.status_code == 200
        assert st_res.json()["connected"] is True
        assert st_res.json()["account_email"] == "dadus.owner@gmail.com"
        assert "ya29.api_tok" not in st_res.text
        assert "csec-api" not in st_res.text

        # Owner disconnect revokes local token
        disc = client.post("/api/gmail/oauth/disconnect", headers=own_hdr)
        assert disc.status_code == 200
        assert disc.json()["connected"] is False
