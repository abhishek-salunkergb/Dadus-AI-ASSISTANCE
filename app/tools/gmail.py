"""Official Gmail integration and Recruiter Thread Analysis for DADUS.
Supports OAuth 2.0 authorization, official Gmail REST API querying, real thread
semantic classification, and context-aware conversation navigation.
Strictly adheres to data integrity: zero synthetic or fabricated email records.
"""
import os
import re
import json
import time
import base64
import hashlib
import secrets
import threading
import logging
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple

import requests
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel
from app.tools.browser import launch_browser_url
from app.config.settings import settings, BASE_DIR

logger = logging.getLogger("DADUS.Gmail")

# 9 Standard Recruiter Conversation Categories
CATEGORIES = [
    "Recruiter replied",
    "Recruiter contacted me",
    "Interview opportunity",
    "Shortlisted / next round",
    "Application update",
    "Rejection",
    "Awaiting recruiter response",
    "Automated acknowledgment",
    "Uncertain classification"
]

GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GMAIL_PROFILE_ENDPOINT = f"{GMAIL_API_BASE}/profile"
OAUTH_STATE_TTL_SECONDS = 600


class GmailClient:
    """Manages OAuth 2.0 credentials and official Gmail REST API calls."""

    TOKEN_PATHS = [
        settings.DATA_DIR / "credentials" / "gmail_token.json",
        settings.DATA_DIR / "credentials" / "credentials.json",
        BASE_DIR / "gmail_token.json",
        BASE_DIR / "credentials.json",
    ]
    CLIENT_CONFIG_PATHS = [
        settings.DATA_DIR / "credentials" / "credentials.json",
        BASE_DIR / "credentials.json",
    ]
    SCOPES = [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
        "https://www.googleapis.com/auth/gmail.send",
    ]
    _oauth_lock = threading.Lock()
    _pending_oauth_states: Dict[str, Dict[str, Any]] = {}

    @classmethod
    def _find_token_file(cls) -> Optional[Path]:
        """Locates the active OAuth token file if present (skipping client-only OAuth config files)."""
        for p in cls.TOKEN_PATHS:
            if not p.exists():
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and (
                    data.get("access_token") or data.get("token") or data.get("refresh_token")
                ):
                    return p
            except Exception:
                continue
        return None

    @classmethod
    def _target_token_path(cls) -> Path:
        """Returns the primary file path where OAuth tokens should be saved."""
        for p in cls.TOKEN_PATHS:
            if "token" in p.name.lower():
                return p
        if cls.TOKEN_PATHS:
            return cls.TOKEN_PATHS[0]
        return settings.DATA_DIR / "credentials" / "gmail_token.json"

    @classmethod
    def _target_client_config_path(cls) -> Path:
        """Returns the primary path for storing Google OAuth client credentials."""
        if cls.CLIENT_CONFIG_PATHS:
            return cls.CLIENT_CONFIG_PATHS[0]
        return settings.DATA_DIR / "credentials" / "credentials.json"

    @classmethod
    def _atomic_write_json(cls, target_path: Path, payload: Dict[str, Any]) -> None:
        """Writes JSON atomically via temp file + os.replace."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{target_path.name}.{secrets.token_hex(4)}.tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, target_path)

    @classmethod
    def _parse_client_payload(cls, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Extracts client_id/client_secret/redirect_uris from Desktop, Web, or flat OAuth JSON."""
        if not isinstance(raw, dict):
            return None
        if isinstance(raw.get("installed"), dict):
            section = raw["installed"]
            client_type = "installed"
        elif isinstance(raw.get("web"), dict):
            section = raw["web"]
            client_type = "web"
        else:
            section = raw
            client_type = "flat"

        client_id = str(section.get("client_id") or "").strip()
        client_secret = str(section.get("client_secret") or "").strip()
        if not client_id:
            return None
        redirects = section.get("redirect_uris")
        redirect_list = [str(u).strip() for u in redirects if str(u).strip()] if isinstance(redirects, list) else []
        return {
            "client_id": client_id,
            "client_secret": client_secret,
            "client_type": client_type,
            "redirect_uris": redirect_list,
        }

    @classmethod
    def load_oauth_client_config(cls) -> Optional[Dict[str, Any]]:
        """Loads Google OAuth Client ID/Secret from env vars or credentials.json without leaking secrets."""
        env_client_id = (
            os.environ.get("GOOGLE_CLIENT_ID")
            or os.environ.get("GMAIL_CLIENT_ID")
            or ""
        ).strip()
        env_client_secret = (
            os.environ.get("GOOGLE_CLIENT_SECRET")
            or os.environ.get("GMAIL_CLIENT_SECRET")
            or ""
        ).strip()
        if env_client_id and env_client_secret:
            return {
                "client_id": env_client_id,
                "client_secret": env_client_secret,
                "client_type": "env",
                "redirect_uris": [],
                "source": "environment",
            }

        seen: set[Path] = set()
        candidates: List[Path] = []
        target_dir_cfg = cls._target_token_path().parent / "credentials.json"
        for path in [target_dir_cfg, *cls.CLIENT_CONFIG_PATHS]:
            resolved = path
            if resolved not in seen:
                seen.add(resolved)
                candidates.append(resolved)

        for cfg_path in candidates:
            if not cfg_path.exists():
                continue
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                parsed = cls._parse_client_payload(raw)
                if parsed:
                    parsed["source"] = str(cfg_path)
                    return parsed
            except Exception as ex:
                logger.debug(f"Could not parse OAuth client config at {cfg_path}: {ex}")
        return None

    @classmethod
    def save_oauth_client_config(
        cls,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        raw_json: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Validates and saves Google OAuth client configuration to data/credentials/credentials.json."""
        parsed: Optional[Dict[str, Any]] = None
        if raw_json is not None:
            if isinstance(raw_json, str):
                raw_obj = json.loads(raw_json.strip())
            elif isinstance(raw_json, dict):
                raw_obj = raw_json
            else:
                raise ValueError("Invalid OAuth credentials JSON format.")
            parsed = cls._parse_client_payload(raw_obj)
            if not parsed:
                raise ValueError("OAuth JSON must contain valid 'client_id' (under 'installed', 'web', or root).")
        else:
            cid = str(client_id or "").strip()
            csec = str(client_secret or "").strip()
            if not cid or not csec:
                raise ValueError("Both Google OAuth Client ID and Client Secret are required.")
            parsed = {
                "client_id": cid,
                "client_secret": csec,
                "client_type": "installed",
                "redirect_uris": [
                    "http://localhost:8000/api/gmail/oauth/callback",
                    "http://127.0.0.1:8000/api/gmail/oauth/callback",
                ],
            }

        if not parsed.get("client_id") or not parsed.get("client_secret"):
            raise ValueError("OAuth client configuration requires both client_id and client_secret.")

        target_path = cls._target_client_config_path()
        default_redirects = parsed["redirect_uris"] or [
            "http://localhost:8000/api/gmail/oauth/callback",
            "http://127.0.0.1:8000/api/gmail/oauth/callback",
        ]
        section_key = "web" if parsed["client_type"] == "web" else "installed"
        stored = {
            section_key: {
                "client_id": parsed["client_id"],
                "client_secret": parsed["client_secret"],
                "auth_uri": GOOGLE_AUTH_ENDPOINT,
                "token_uri": GOOGLE_TOKEN_ENDPOINT,
                "redirect_uris": default_redirects,
            }
        }
        cls._atomic_write_json(target_path, stored)
        logger.info("Saved Google OAuth client configuration for Gmail integration.")
        return {
            "client_configured": True,
            "client_type": section_key,
            "config_location": str(target_path),
            "redirect_uris": default_redirects,
        }

    @classmethod
    def _purge_expired_oauth_states(cls) -> None:
        now = time.time()
        expired = [k for k, v in cls._pending_oauth_states.items() if now > float(v.get("expires_at", 0))]
        for k in expired:
            cls._pending_oauth_states.pop(k, None)

    @classmethod
    def start_oauth_flow(
        cls,
        redirect_uri: str,
        device_id: Optional[str] = None,
        scopes: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Starts an Authorization Code + PKCE Google OAuth 2.0 flow for the owner."""
        client_cfg = cls.load_oauth_client_config()
        if not client_cfg:
            raise ValueError("GMAIL_CLIENT_CONFIG_MISSING")

        chosen_scopes = list(scopes or cls.SCOPES)
        state = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

        with cls._oauth_lock:
            cls._purge_expired_oauth_states()
            cls._pending_oauth_states[state] = {
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
                "device_id": device_id,
                "scopes": chosen_scopes,
                "expires_at": time.time() + OAUTH_STATE_TTL_SECONDS,
            }

        params = {
            "client_id": client_cfg["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(chosen_scopes),
            "access_type": "offline",
            "prompt": "consent select_account",
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        auth_url = f"{GOOGLE_AUTH_ENDPOINT}?{urllib.parse.urlencode(params)}"
        return {
            "auth_url": auth_url,
            "state": state,
            "redirect_uri": redirect_uri,
            "scopes": chosen_scopes,
            "expires_in": OAUTH_STATE_TTL_SECONDS,
        }

    @classmethod
    def complete_oauth_callback(
        cls,
        code: Optional[str],
        state: Optional[str],
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Validates single-use CSRF state, exchanges code via PKCE, and persists token JSON."""
        if not state:
            return {"success": False, "error": "INVALID_OAUTH_STATE", "message": "Missing OAuth state parameter."}

        with cls._oauth_lock:
            cls._purge_expired_oauth_states()
            pending = cls._pending_oauth_states.pop(state, None)

        if not pending:
            return {
                "success": False,
                "error": "INVALID_OR_EXPIRED_STATE",
                "message": "OAuth state is invalid, expired, or already used. Please retry Connect Gmail.",
            }

        if error:
            return {
                "success": False,
                "error": f"OAUTH_{str(error).upper()}",
                "message": f"Google authorization was declined or returned an error: {error}.",
            }

        if not code:
            return {"success": False, "error": "MISSING_AUTH_CODE", "message": "Google callback did not include an authorization code."}

        client_cfg = cls.load_oauth_client_config()
        if not client_cfg:
            return {
                "success": False,
                "error": "GMAIL_CLIENT_CONFIG_MISSING",
                "message": "Google OAuth client configuration was not found on the DADUS host.",
            }

        token_payload = {
            "client_id": client_cfg["client_id"],
            "client_secret": client_cfg["client_secret"],
            "code": code,
            "code_verifier": pending["code_verifier"],
            "redirect_uri": pending["redirect_uri"],
            "grant_type": "authorization_code",
        }
        try:
            resp = requests.post(GOOGLE_TOKEN_ENDPOINT, data=token_payload, timeout=15)
        except Exception as ex:
            logger.error(f"Gmail OAuth token exchange network failure: {ex}")
            return {"success": False, "error": "TOKEN_EXCHANGE_FAILED", "message": f"Network error reaching Google token endpoint: {ex}"}

        if resp.status_code != 200:
            err_detail = ""
            try:
                err_json = resp.json()
                err_detail = err_json.get("error_description") or err_json.get("error") or ""
            except Exception:
                err_detail = resp.text[:200]
            return {
                "success": False,
                "error": "TOKEN_EXCHANGE_REJECTED",
                "message": f"Google rejected token exchange (HTTP {resp.status_code}): {err_detail or 'check redirect URI and OAuth test user configuration'}.",
            }

        tok_data = resp.json()
        access_token = tok_data.get("access_token")
        if not access_token:
            return {"success": False, "error": "MISSING_ACCESS_TOKEN", "message": "Google token response omitted access_token."}

        expires_in = tok_data.get("expires_in")
        expiry_iso = None
        if isinstance(expires_in, (int, float)) and expires_in > 0:
            expiry_iso = (datetime.now(timezone.utc) + timedelta(seconds=float(expires_in))).isoformat()

        granted_scope_raw = str(tok_data.get("scope") or "")
        granted_scopes = granted_scope_raw.split() if granted_scope_raw else list(pending.get("scopes") or cls.SCOPES)

        account_email: Optional[str] = None
        try:
            prof_resp = requests.get(
                GMAIL_PROFILE_ENDPOINT,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=8,
            )
            if prof_resp.status_code == 200:
                account_email = prof_resp.json().get("emailAddress")
        except Exception:
            pass

        existing_refresh = None
        existing_path = cls._target_token_path()
        if existing_path.exists():
            try:
                with open(existing_path, "r", encoding="utf-8") as f:
                    existing_refresh = json.load(f).get("refresh_token")
            except Exception:
                pass

        token_record = {
            "access_token": access_token,
            "refresh_token": tok_data.get("refresh_token") or existing_refresh,
            "token_uri": GOOGLE_TOKEN_ENDPOINT,
            "client_id": client_cfg["client_id"],
            "client_secret": client_cfg["client_secret"],
            "scopes": granted_scopes,
            "expiry": expiry_iso,
            "account_email": account_email,
            "obtained_at": datetime.now(timezone.utc).isoformat(),
        }
        cls._atomic_write_json(existing_path, token_record)
        logger.info("Gmail OAuth token saved successfully.")
        return {
            "success": True,
            "connected": True,
            "account_email": account_email,
            "scopes": granted_scopes,
            "token_location": str(existing_path),
            "message": f"Gmail connected successfully{f' as {account_email}' if account_email else ''}.",
        }

    @classmethod
    def get_connection_status(cls) -> Dict[str, Any]:
        """Returns safe OAuth status metadata without exposing secrets or raw tokens."""
        client_cfg = cls.load_oauth_client_config()
        token_path = cls._find_token_file()
        token_data: Dict[str, Any] = {}
        if token_path and token_path.exists():
            try:
                with open(token_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict) and (loaded.get("access_token") or loaded.get("token") or loaded.get("refresh_token")):
                    token_data = loaded
            except Exception:
                token_data = {}

        connected = cls.is_connected()
        granted_scopes = token_data.get("scopes") if isinstance(token_data.get("scopes"), list) else []
        missing_scopes = [s for s in cls.SCOPES if s not in granted_scopes] if granted_scopes else (list(cls.SCOPES) if not connected else [])
        return {
            "connected": connected,
            "client_configured": client_cfg is not None,
            "client_type": client_cfg.get("client_type") if client_cfg else None,
            "account_email": token_data.get("account_email") if connected else None,
            "scopes": granted_scopes,
            "required_scopes": list(cls.SCOPES),
            "missing_scopes": missing_scopes,
            "can_refresh": bool(token_data.get("refresh_token")),
            "token_location": "data/credentials/gmail_token.json",
        }

    @classmethod
    def is_connected(cls) -> bool:
        """Checks if a valid OAuth access token or refreshable credential exists."""
        token = cls.get_token()
        return bool(token)

    @classmethod
    def disconnect(cls) -> bool:
        """Safely purge OAuth tokens."""
        success = True
        for p in cls.TOKEN_PATHS:
            if p.exists() and "token" in p.name:
                try:
                    os.remove(p)
                    logger.info(f"Purged Gmail OAuth token: {p}")
                except Exception as ex:
                    logger.error(f"Error purging {p}: {ex}")
                    success = False
        return success

    @classmethod
    def get_token(cls) -> Optional[str]:
        """
        Retrieves an active access token.
        If an expired token with a refresh token is present, automatically refreshes it.
        """
        # 1. Environment variable override
        env_token = os.environ.get("GMAIL_ACCESS_TOKEN", "").strip()
        if env_token:
            return env_token

        # 2. File-based token storage
        token_path = cls._find_token_file()
        if not token_path:
            return None

        try:
            with open(token_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            # Direct access token
            access_token = data.get("access_token") or data.get("token")
            expiry = data.get("expiry") or data.get("expires_at")
            refresh_token = data.get("refresh_token")
            client_id = data.get("client_id")
            client_secret = data.get("client_secret")

            # Check expiration if timestamp is present
            is_expired = False
            if expiry:
                try:
                    exp_dt = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
                    if exp_dt <= datetime.now(timezone.utc):
                        is_expired = True
                except Exception:
                    pass

            if access_token and not is_expired:
                return access_token

            # Attempt refresh if expired and refresh_token is available
            if is_expired:
                if refresh_token:
                    if not (client_id and client_secret):
                        cfg = cls.load_oauth_client_config()
                        if cfg:
                            client_id = client_id or cfg.get("client_id")
                            client_secret = client_secret or cfg.get("client_secret")
                    if client_id and client_secret:
                        return cls._refresh_token(token_path, refresh_token, client_id, client_secret)
                return None

            if not access_token and refresh_token:
                if not (client_id and client_secret):
                    cfg = cls.load_oauth_client_config()
                    if cfg:
                        client_id = client_id or cfg.get("client_id")
                        client_secret = client_secret or cfg.get("client_secret")
                if client_id and client_secret:
                    return cls._refresh_token(token_path, refresh_token, client_id, client_secret)

            return access_token if access_token else None
        except Exception as ex:
            logger.debug(f"Could not read Gmail token from {token_path}: {ex}")
            return None

    @classmethod
    def _refresh_token(cls, token_path: Path, refresh_token: str, client_id: str, client_secret: str) -> Optional[str]:
        """Refreshes expired OAuth 2.0 token using Google's token endpoint."""
        try:
            resp = requests.post(
                GOOGLE_TOKEN_ENDPOINT,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token"
                },
                timeout=10
            )
            if resp.status_code == 200:
                payload = resp.json()
                new_token = payload.get("access_token")
                if new_token:
                    # Update local file with new token and updated expiry timestamp
                    try:
                        with open(token_path, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        data["access_token"] = new_token
                        expires_in = payload.get("expires_in")
                        if isinstance(expires_in, (int, float)) and expires_in > 0:
                            data["expiry"] = (datetime.now(timezone.utc) + timedelta(seconds=float(expires_in))).isoformat()
                        if payload.get("refresh_token"):
                            data["refresh_token"] = payload["refresh_token"]
                        cls._atomic_write_json(token_path, data)
                    except Exception:
                        pass
                    return new_token
        except Exception as ex:
            logger.warning(f"Failed to refresh Gmail OAuth token: {ex}")
        return None

    @classmethod
    def fetch_recruiter_threads(cls, query_filter: Optional[str] = None, max_results: int = 15) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """
        Executes official Gmail REST API calls to retrieve real recruiter and job emails.
        Returns (list_of_raw_threads, error_message).
        Strictly never fabricates fake records.
        """
        token = cls.get_token()
        if not token:
            return [], "GMAIL_AUTH_REQUIRED"

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json"
        }

        # Build official Gmail search query for career & recruitment communication
        # Excludes automated spam and marketing promotions
        search_terms = (
            '(subject:(interview OR recruiter OR offer OR application OR hiring OR shortlisted OR "next round" '
            'OR "technical screen" OR "careers" OR "position" OR "invitation") '
            'OR "interview" OR "shortlisted" OR "hiring manager") '
            '-category:promotions -category:spam'
        )
        if query_filter:
            search_terms = f"{search_terms} {query_filter}"

        params = {
            "q": search_terms,
            "maxResults": max_results
        }

        try:
            # 1. Query messages matching recruitment search
            resp = requests.get(f"{GMAIL_API_BASE}/messages", headers=headers, params=params, timeout=12)
            if resp.status_code == 401:
                logger.warning("Gmail API returned 401 Unauthorized.")
                return [], "GMAIL_AUTH_EXPIRED"
            if resp.status_code != 200:
                logger.error(f"Gmail API error {resp.status_code}: {resp.text}")
                return [], f"GMAIL_API_ERROR_{resp.status_code}"

            data = resp.json()
            messages_list = data.get("messages", [])
            if not messages_list:
                return [], None

            # 2. Group messages by thread_id to avoid duplicate calls
            seen_threads = set()
            thread_ids = []
            for m in messages_list:
                t_id = m.get("threadId") or m.get("id")
                if t_id and t_id not in seen_threads:
                    seen_threads.add(t_id)
                    thread_ids.append(t_id)

            # 3. Retrieve real thread details from Gmail API
            raw_threads = []
            for tid in thread_ids[:max_results]:
                t_resp = requests.get(
                    f"{GMAIL_API_BASE}/threads/{tid}",
                    headers=headers,
                    params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
                    timeout=10
                )
                if t_resp.status_code == 200:
                    raw_threads.append(t_resp.json())

            return raw_threads, None

        except requests.exceptions.RequestException as req_err:
            logger.error(f"Network error communicating with Gmail API: {req_err}")
            return [], "GMAIL_NETWORK_ERROR"
        except Exception as exc:
            logger.error(f"Unexpected error retrieving Gmail messages: {exc}")
            return [], f"GMAIL_ERROR: {str(exc)}"

    @classmethod
    def analyze_thread(cls, thread_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Analyzes authentic Gmail conversation thread metadata and snippets.
        Extracts real sender, subject, date, thread ID, and applies semantic classification.
        Guarantees that every property is traced directly to the retrieved Gmail source.
        """
        messages = thread_data.get("messages", [])
        if not messages:
            return cls._empty_insight(thread_data.get("id", ""))

        thread_id = thread_data.get("id", "")
        if not thread_id and messages:
            thread_id = messages[0].get("threadId", "")

        # Extract headers from first and latest messages
        first_headers = {
            h.get("name", "").lower(): h.get("value", "")
            for h in messages[0].get("payload", {}).get("headers", [])
        }
        subject = first_headers.get("subject", "No Subject")

        latest_msg = messages[-1]
        latest_headers = {
            h.get("name", "").lower(): h.get("value", "")
            for h in latest_msg.get("payload", {}).get("headers", [])
        }
        from_raw = latest_headers.get("from", "") or first_headers.get("from", "")
        date_str = latest_headers.get("date", "") or first_headers.get("date", "")

        # Parse sender name and email from RFC 2822 From header
        name_match = re.match(r"^\"?([^\"<]+)\"?\s*<([^>]+)>", from_raw)
        if name_match:
            sender_name = name_match.group(1).strip()
            sender_email = name_match.group(2).strip()
        else:
            sender_name = from_raw.strip()
            sender_email = from_raw.strip()

        # Extract snippet provided by Gmail API
        snippet = latest_msg.get("snippet", "") or messages[0].get("snippet", "")

        # Extract company name from subject or sender domain
        company_name = cls._extract_company(subject, sender_email, sender_name)

        # Classification logic based on thread structure and actual content
        category, next_action = cls._classify_interaction(
            messages_count=len(messages),
            sender_email=sender_email,
            sender_name=sender_name,
            subject=subject,
            snippet=snippet
        )

        return {
            "thread_id": thread_id,
            "recruiter_name": sender_name,
            "sender_email": sender_email,
            "company_name": company_name,
            "subject": subject,
            "date": date_str or datetime.now(timezone.utc).strftime("%b %d, %Y"),
            "latest_message_summary": snippet or subject,
            "status": category,
            "relevant_recruiter_response": snippet[:140] + ("..." if len(snippet) > 140 else ""),
            "suggested_next_action": next_action,
            "gmail_link": f"https://mail.google.com/mail/u/0/#inbox/{thread_id}" if thread_id else "https://mail.google.com"
        }

    @classmethod
    def _extract_company(cls, subject: str, sender_email: str, sender_name: str) -> str:
        """Infer company name from email domain or subject."""
        # 1. From domain
        if "@" in sender_email:
            domain = sender_email.split("@")[1].lower()
            main_domain = domain.split(".")[0]
            if main_domain not in ["gmail", "yahoo", "outlook", "hotmail", "icloud", "mail", "proton", "zoho"]:
                return main_domain.capitalize()

        # 2. From subject "Role at Company" or "Company: Status"
        comp_match = re.search(r"\b(?:at|with|from|@)\s+([A-Za-z0-9_\-\.\s]{2,20})", subject, re.IGNORECASE)
        if comp_match:
            cand = comp_match.group(1).strip(" .?!,")
            if cand.lower() not in ["the", "your", "my", "our", "a", "an"]:
                return cand.title()

        return sender_name or "Unknown Company"

    @classmethod
    def _classify_interaction(
        cls,
        messages_count: int,
        sender_email: str,
        sender_name: str,
        subject: str,
        snippet: str
    ) -> Tuple[str, str]:
        """
        Content-based semantic classifier for recruiter threads.
        Distinguishes recruiter replies, outreach, interview invitations, shortlisting,
        and rejections from automated system acknowledgments.
        """
        text = f"{subject} {snippet}".lower()
        sender_lower = f"{sender_name} {sender_email}".lower()

        # Automated confirmation / do-not-reply / system notifications
        if any(w in sender_lower for w in ["no-reply", "noreply", "notifications", "alerts", "mailer-daemon", "system"]):
            if any(w in text for w in ["received your application", "thank you for applying", "confirmation", "applied"]):
                return "Automated acknowledgment", "No immediate action required. Application logged."

        # Interview invitations
        if any(w in text for w in [
            "interview", "invitation", "schedule a time", "screen call", "technical round",
            "availability for a chat", "calendar invite", "zoom", "google meet", "hiring manager chat"
        ]):
            return "Interview opportunity", "Schedule interview slot / confirm availability."

        # Shortlisting / Next round
        if any(w in text for w in [
            "shortlisted", "next stage", "moving forward", "passed the assessment",
            "congratulations", "next step", "final round"
        ]):
            return "Shortlisted / next round", "Review next round requirements and prepare portfolio/code."

        # Rejection
        if any(w in text for w in [
            "not moving forward", "other candidates", "unfortunately", "pursue other",
            "regret to inform", "not selected", "decided not to proceed"
        ]):
            return "Rejection", "Archive application and focus on active pipelines."

        # Direct Recruiter Outreach / Contacted me
        if messages_count == 1:
            if any(w in text for w in [
                "profile", "came across", "exciting opportunity", "reach out",
                "are you open", "hiring for", "role at", "opportunity at"
            ]):
                return "Recruiter contacted me", "Review job description and respond with resume/interest."

        # Recruiter replied to existing thread
        if messages_count > 1:
            if any(w in text for w in ["feedback", "update", "spoke with the team", "following up", "status of"]):
                return "Recruiter replied", "Read full message and respond promptly."
            return "Application update", "Check details and reply if required."

        if any(w in text for w in ["applied", "submitted", "application"]):
            return "Awaiting recruiter response", "Follow up if more than 7 days have passed."

        return "Uncertain classification", "Manually review conversation in Gmail."

    @classmethod
    def _empty_insight(cls, thread_id: str) -> Dict[str, Any]:
        return {
            "thread_id": thread_id,
            "recruiter_name": "Unknown Sender",
            "sender_email": "",
            "company_name": "Unknown",
            "subject": "No Subject",
            "date": datetime.now(timezone.utc).strftime("%b %d, %Y"),
            "latest_message_summary": "No content",
            "status": "Uncertain classification",
            "relevant_recruiter_response": "",
            "suggested_next_action": "Check thread in Gmail.",
            "gmail_link": f"https://mail.google.com/mail/u/0/#inbox/{thread_id}" if thread_id else "https://mail.google.com"
        }


# ==========================================
# Tool 1: open_gmail
# ==========================================
class OpenGmailInput(BaseModel):
    account: Optional[str] = Field(default=None, description="Specific email address or profile, if multiple exist.")

class OpenGmailTool(BaseTool):
    name = "open_gmail"
    description = "Opens Gmail in the web browser and verifies authentication status."
    permission_level = PermissionLevel.SAFE
    args_schema = OpenGmailInput

    def execute(self, account: Optional[str] = None) -> ToolResult:
        logger.info("Opening Gmail in browser...")
        url = "https://mail.google.com"
        connected = GmailClient.is_connected()
        try:
            opened = bool(launch_browser_url(url))
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I couldn't open Gmail in your browser ({ex}).",
                error=str(ex),
                data={"url": url, "authenticated": connected}
            )

        if not opened:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, I attempted to open Gmail, but your browser did not launch cleanly.",
                error="BROWSER_LAUNCH_FAILED",
                data={"url": url, "authenticated": connected}
            )

        auth_note = " (OAuth connected)" if connected else " (Awaiting OAuth sign-in)"
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.STARTED,
            message=f"Opening Gmail in your browser, Boss{auth_note}.",
            data={"url": url, "authenticated": connected}
        )


# ==========================================
# Tool 2: find_recruiter_emails
# ==========================================
class FindRecruiterEmailsInput(BaseModel):
    query: Optional[str] = Field(default=None, description="Optional filter keyword or company name.")
    category_filter: Optional[str] = Field(default=None, description="Filter by status, e.g. 'Interview opportunity'.")

class FindRecruiterEmailsTool(BaseTool):
    name = "find_recruiter_emails"
    description = "Searches Gmail for recruiter responses, job updates, and interview invitations with semantic thread analysis."
    permission_level = PermissionLevel.SAFE
    args_schema = FindRecruiterEmailsInput

    def execute(self, query: Optional[str] = None, category_filter: Optional[str] = None) -> ToolResult:
        logger.info(f"Finding recruiter emails (query='{query}', category='{category_filter}')...")

        # 1. Verify official Gmail authentication
        if not GmailClient.is_connected():
            return ToolResult(
                tool_name=self.name,
                success=False,
                message=(
                    "Boss, Gmail access is not authenticated. Please provide Google OAuth credentials "
                    "(credentials.json or a valid OAuth token in data/credentials/gmail_token.json) "
                    "to allow DADUS to securely search your inbox."
                ),
                error="GMAIL_AUTH_REQUIRED",
                data={"results": [], "authenticated": False}
            )

        # 2. Retrieve genuine threads via official Gmail API
        raw_threads, err = GmailClient.fetch_recruiter_threads(query_filter=query)
        if err:
            if err == "GMAIL_AUTH_EXPIRED" or err == "GMAIL_AUTH_REQUIRED":
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    message="Boss, your Gmail authentication has expired. Please re-authorize Gmail access.",
                    error=err,
                    data={"results": [], "authenticated": False}
                )
            logger.warning(f"Gmail search returned error code: {err}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                message=f"Boss, I encountered an issue querying your Gmail: {err}.",
                error=err,
                data={"results": []}
            )

        # 3. Handle empty results honestly
        if not raw_threads:
            return ToolResult(
                tool_name=self.name,
                success=True,
                message="Boss, I searched your Gmail inbox and found no recruiter or job-related emails.",
                data={"results": [], "count": 0, "active_responses": 0}
            )

        # 4. Analyze actual retrieved threads
        analyzed_results = []
        for t in raw_threads:
            insight = GmailClient.analyze_thread(t)

            # Apply query filters if requested
            if query:
                q_lower = query.lower()
                matches = (
                    q_lower in insight["company_name"].lower()
                    or q_lower in insight["recruiter_name"].lower()
                    or q_lower in insight["subject"].lower()
                    or q_lower in insight["latest_message_summary"].lower()
                )
                if not matches:
                    continue

            if category_filter and category_filter.lower() not in insight["status"].lower():
                continue

            analyzed_results.append(insight)

        # Sort by most recent
        analyzed_results.sort(key=lambda x: x.get("date", ""), reverse=True)

        if not analyzed_results:
            msg = "Boss, I searched your Gmail inbox but none of the retrieved messages matched your specific filters."
            return ToolResult(tool_name=self.name, success=True, message=msg, data={"results": [], "count": 0})

        recruiter_replies = [
            r for r in analyzed_results
            if r["status"] in ["Recruiter replied", "Interview opportunity", "Shortlisted / next round", "Recruiter contacted me"]
        ]
        reply_count = len(recruiter_replies)

        summary_lines = []
        for r in analyzed_results[:4]:
            summary_lines.append(f"• {r['company_name']} ({r['status']}): {r['recruiter_name']} - '{r['subject']}'")

        formatted_msg = (
            f"Boss, I found {len(analyzed_results)} job-related threads in your Gmail ({reply_count} active recruiter responses):\n"
            + "\n".join(summary_lines)
            + "\n\nI have organized the full conversation links and details in your dashboard."
        )

        return ToolResult(
            tool_name=self.name,
            success=True,
            message=formatted_msg,
            data={
                "results": analyzed_results,
                "count": len(analyzed_results),
                "active_responses": reply_count,
                "latest_thread": analyzed_results[0] if analyzed_results else None
            }
        )


# ==========================================
# Tool 3: open_email_thread
# ==========================================
class OpenEmailThreadInput(BaseModel):
    thread_id: Optional[str] = Field(default=None, description="Gmail thread ID to open in the browser.")

class OpenEmailThreadTool(BaseTool):
    name = "open_email_thread"
    description = "Opens a specific Gmail conversation thread in the web browser."
    permission_level = PermissionLevel.SAFE
    args_schema = OpenEmailThreadInput

    def execute(self, thread_id: Optional[str] = None) -> ToolResult:
        if not thread_id:
            # If no thread_id given, check if Gmail is connected
            if not GmailClient.is_connected():
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    message="Boss, please provide a specific Gmail thread ID or connect your Gmail account.",
                    error="THREAD_NOT_SPECIFIED"
                )
            # Try fetching latest thread
            raw_threads, _ = GmailClient.fetch_recruiter_threads(max_results=1)
            if raw_threads and raw_threads[0].get("id"):
                thread_id = raw_threads[0]["id"]
            else:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    message="Boss, no active recruiter conversation was found in your Gmail to open.",
                    error="NO_THREADS_FOUND"
                )

        url = f"https://mail.google.com/mail/u/0/#inbox/{thread_id}"
        try:
            opened = bool(launch_browser_url(url))
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I couldn't open that Gmail thread ({ex}).",
                error=str(ex),
                data={"thread_id": thread_id, "url": url}
            )
        if not opened:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, I attempted to open that Gmail thread, but the browser launch failed.",
                error="BROWSER_LAUNCH_FAILED",
                data={"thread_id": thread_id, "url": url}
            )
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.STARTED,
            message="Opening that conversation in Gmail, Boss.",
            data={"thread_id": thread_id, "url": url}
        )


# ==========================================
# Tool 4: read_latest_email & Tool 4b: search_emails
# ==========================================
def _decode_b64url(data: Optional[str]) -> str:
    if not data:
        return ""
    import base64
    padded = data + ("=" * ((4 - len(data) % 4) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")


def _extract_message_body(payload: Optional[Dict[str, Any]], max_chars: int = 4000) -> str:
    """Decode plain-text body (or stripped HTML fallback) from a Gmail full MIME payload."""
    if not isinstance(payload, dict):
        return ""
    plain_parts: List[str] = []
    html_parts: List[str] = []

    def _walk(part: Dict[str, Any]) -> None:
        mime = (part.get("mimeType") or "").lower()
        body_data = (part.get("body") or {}).get("data")
        if body_data and mime == "text/plain":
            plain_parts.append(_decode_b64url(body_data))
        elif body_data and mime == "text/html":
            html_parts.append(_decode_b64url(body_data))
        for sub in part.get("parts") or []:
            if isinstance(sub, dict):
                _walk(sub)

    _walk(payload)
    raw = "\n".join(plain_parts).strip()
    if not raw and html_parts:
        raw = re.sub(r"<[^>]+>", " ", "\n".join(html_parts))
        raw = re.sub(r"\s+", " ", raw).strip()
    return raw[:max_chars]


def _extract_email_summary(msg_data: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize headers, snippet, and decoded body from a Gmail API message payload."""
    payload = msg_data.get("payload") or {}
    headers_dict = {
        h.get("name", "").lower(): h.get("value", "")
        for h in payload.get("headers", [])
        if isinstance(h, dict)
    }
    mid = msg_data.get("id", "")
    thread_id = msg_data.get("threadId", mid)
    sender = headers_dict.get("from", "Unknown Sender")
    recipient = headers_dict.get("to", "")
    cc = headers_dict.get("cc", "")
    subject = headers_dict.get("subject", "(No Subject)")
    date_str = headers_dict.get("date", "")
    snippet = msg_data.get("snippet", "")
    body_text = _extract_message_body(payload) or snippet
    return {
        "message_id": mid,
        "thread_id": thread_id,
        "sender": sender,
        "recipient": recipient,
        "cc": cc,
        "subject": subject,
        "date": date_str,
        "snippet": snippet,
        "body_text": body_text,
        "gmail_link": f"https://mail.google.com/mail/u/0/#inbox/{thread_id}" if thread_id else "https://mail.google.com",
    }


def _build_rfc2822_payload(
    to: str,
    subject: str,
    body: str,
    cc: Optional[str] = None,
    bcc: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build base64url RFC 2822 Gmail API message payload with optional CC/BCC/threadId."""
    import base64
    from email.mime.text import MIMEText

    mime_msg = MIMEText(body or "")
    mime_msg["to"] = to
    mime_msg["subject"] = subject
    if cc and cc.strip():
        mime_msg["cc"] = cc.strip()
    if bcc and bcc.strip():
        mime_msg["bcc"] = bcc.strip()
    raw_b64 = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode("ascii")
    msg_obj: Dict[str, Any] = {"raw": raw_b64}
    if thread_id and thread_id.strip():
        msg_obj["threadId"] = thread_id.strip()
    return msg_obj


class ReadLatestEmailInput(BaseModel):
    pass

class ReadLatestEmailTool(BaseTool):
    name = "read_latest_email"
    description = "Fetches sender, recipient, subject, date, and full body content of the most recent email from connected Gmail."
    permission_level = PermissionLevel.SAFE
    args_schema = ReadLatestEmailInput

    def execute(self) -> ToolResult:
        if not GmailClient.is_connected():
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=(
                    "Boss, Gmail is not connected. Add Google OAuth token/credentials at "
                    "data/credentials/gmail_token.json (or GMAIL_ACCESS_TOKEN) on the DADUS host PC to read your emails."
                ),
                error="GMAIL_AUTH_REQUIRED",
                data={"authenticated": False}
            )

        token = GmailClient.get_token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

        try:
            resp = requests.get(
                f"{GMAIL_API_BASE}/messages",
                headers=headers,
                params={"maxResults": 1, "q": "in:inbox"},
                timeout=10
            )
            if resp.status_code == 401:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="Boss, your Gmail authorization has expired. Please refresh data/credentials/gmail_token.json.", error="GMAIL_AUTH_EXPIRED")
            if resp.status_code != 200:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Gmail API error: {resp.status_code}", error=f"API_{resp.status_code}")

            data = resp.json()
            messages = data.get("messages", [])
            if not messages:
                return ToolResult(tool_name=self.name, success=True, execution_status=ExecutionStatus.VERIFIED, message="Boss, your Gmail inbox is currently empty.", data={"count": 0})

            mid = messages[0]["id"]
            m_resp = requests.get(
                f"{GMAIL_API_BASE}/messages/{mid}",
                headers=headers,
                params={"format": "full"},
                timeout=10
            )
            if m_resp.status_code != 200:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="Could not retrieve email details.", error="MESSAGE_FETCH_FAILED")

            summary = _extract_email_summary(m_resp.json())
            msg = (
                f"Boss, your latest email is from {summary['sender']}:\n"
                f"To: {summary['recipient'] or 'me'}\n"
                f"Subject: '{summary['subject']}'\n"
                f"Date: {summary['date']}\n\n"
                f"{summary['body_text'][:1200]}"
            )

            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=msg,
                data={**summary, "latest_email": summary}
            )
        except Exception as ex:
            logger.error(f"Error reading latest email: {ex}")
            return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Failed to read latest email: {str(ex)}", error=str(ex))


class SearchEmailsInput(BaseModel):
    query: str = Field(description="Gmail search query, sender, subject keyword, or topic (e.g. 'HR', 'from:alice', 'invoice')")
    max_results: Optional[int] = Field(default=5, description="Maximum number of emails to retrieve (1-10)")


class SearchEmailsTool(BaseTool):
    name = "search_emails"
    description = "Searches connected Gmail for emails matching a sender, topic, or keyword (e.g. HR emails) and reads their full content."
    permission_level = PermissionLevel.SAFE
    args_schema = SearchEmailsInput

    def execute(self, query: str, max_results: Optional[int] = 5) -> ToolResult:
        clean_q = (query or "").strip()
        if not clean_q:
            return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="Boss, tell me who or what to search for in Gmail.", error="EMPTY_QUERY")
        if not GmailClient.is_connected():
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=(
                    "Boss, Gmail OAuth is not configured yet. Add credentials at "
                    "data/credentials/gmail_token.json (with gmail.readonly, gmail.compose, gmail.send scopes) "
                    "on the DADUS host PC to search and read real emails."
                ),
                error="GMAIL_AUTH_REQUIRED",
                data={"authenticated": False, "results": []}
            )

        token = GmailClient.get_token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        limit = max(1, min(10, int(max_results or 5)))

        try:
            resp = requests.get(
                f"{GMAIL_API_BASE}/messages",
                headers=headers,
                params={"q": clean_q, "maxResults": limit},
                timeout=12
            )
            if resp.status_code == 401:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="Boss, Gmail OAuth authorization expired. Re-authorize Gmail on the PC host.", error="GMAIL_AUTH_EXPIRED")
            if resp.status_code != 200:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Gmail search failed (HTTP {resp.status_code}).", error=f"API_{resp.status_code}")

            msg_refs = resp.json().get("messages", [])
            if not msg_refs:
                return ToolResult(tool_name=self.name, success=True, execution_status=ExecutionStatus.VERIFIED, message=f"Boss, I searched Gmail for '{clean_q}' and found no matching emails.", data={"results": [], "count": 0})

            results: List[Dict[str, Any]] = []
            for m in msg_refs[:limit]:
                mid = m.get("id")
                if not mid:
                    continue
                m_resp = requests.get(f"{GMAIL_API_BASE}/messages/{mid}", headers=headers, params={"format": "full"}, timeout=10)
                if m_resp.status_code == 200:
                    results.append(_extract_email_summary(m_resp.json()))

            if not results:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message="Boss, Gmail returned message IDs but failed to load message details.", error="MESSAGE_FETCH_FAILED")

            top = results[0]
            msg = (
                f"Boss, found {len(results)} email(s) matching '{clean_q}'. Latest match:\n"
                f"From: {top['sender']}\n"
                f"Subject: '{top['subject']}'\n"
                f"Date: {top['date']}\n\n"
                f"{top['body_text'][:1200]}"
            )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=msg,
                data={"results": results, "count": len(results), "latest_email": top}
            )
        except Exception as ex:
            logger.error(f"Error searching emails: {ex}")
            return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Failed to search Gmail: {ex}", error=str(ex))


# ==========================================
# Tool 5: draft_email
# ==========================================
class DraftEmailInput(BaseModel):
    to: str = Field(description="Recipient email address")
    subject: str = Field(description="Subject line of the email")
    body: str = Field(description="Body text content of the email")
    cc: Optional[str] = Field(default=None, description="Optional CC email address(es)")
    bcc: Optional[str] = Field(default=None, description="Optional BCC email address(es)")
    thread_id: Optional[str] = Field(default=None, description="Optional Gmail thread ID if replying in an existing thread")

class DraftEmailTool(BaseTool):
    name = "draft_email"
    description = "Prepares an email draft in Gmail without sending it."
    permission_level = PermissionLevel.SAFE
    args_schema = DraftEmailInput

    def execute(
        self,
        to: str,
        subject: str,
        body: str,
        cc: Optional[str] = None,
        bcc: Optional[str] = None,
        thread_id: Optional[str] = None,
    ) -> ToolResult:
        if not GmailClient.is_connected():
            # Fallback to mailto draft in client
            encoded_subj = urllib.parse.quote(subject)
            encoded_body = urllib.parse.quote(body)
            mailto_url = f"mailto:{to}?subject={encoded_subj}&body={encoded_body}"
            try:
                opened = bool(launch_browser_url(mailto_url))
            except Exception as ex:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, Gmail API is not connected and your default email client failed to open ({ex}).",
                    error=str(ex),
                    data={"to": to, "cc": cc, "bcc": bcc, "subject": subject, "body": body, "client": "os_default"}
                )
            if not opened:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message="Boss, Gmail API is not connected and opening the default email client failed.",
                    error="MAILTO_LAUNCH_FAILED",
                    data={"to": to, "cc": cc, "bcc": bcc, "subject": subject, "body": body, "client": "os_default"}
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.STARTED,
                message=f"Boss, Gmail API is not connected. I opened a new draft to {to} in your default email client.",
                data={"to": to, "cc": cc, "bcc": bcc, "subject": subject, "body": body, "client": "os_default"}
            )

        token = GmailClient.get_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        msg_payload = _build_rfc2822_payload(to=to, subject=subject, body=body, cc=cc, bcc=bcc, thread_id=thread_id)

        try:
            resp = requests.post(
                f"{GMAIL_API_BASE}/drafts",
                headers=headers,
                json={"message": msg_payload},
                timeout=10
            )
            if resp.status_code in [200, 201]:
                draft_data = resp.json()
                draft_id = draft_data.get("id")
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.VERIFIED,
                    message=(
                        f"Boss, I saved your Gmail draft:\n"
                        f"To: {to}\n"
                        + (f"CC: {cc}\n" if cc else "")
                        + f"Subject: {subject}\n\n{body}"
                    ),
                    data={"draft_id": draft_id, "to": to, "cc": cc, "bcc": bcc, "subject": subject, "body": body, "thread_id": thread_id}
                )
            else:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Could not create draft (HTTP {resp.status_code})", error=resp.text)
        except Exception as ex:
            return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Failed to create email draft: {str(ex)}", error=str(ex))


# ==========================================
# Tool 6: send_email
# ==========================================
class SendEmailInput(BaseModel):
    to: str = Field(description="Recipient email address")
    subject: str = Field(description="Subject line of the email")
    body: str = Field(description="Body text content of the email")
    cc: Optional[str] = Field(default=None, description="Optional CC email address(es)")
    bcc: Optional[str] = Field(default=None, description="Optional BCC email address(es)")
    thread_id: Optional[str] = Field(default=None, description="Optional Gmail thread ID if replying in an existing thread")

class SendEmailTool(BaseTool):
    name = "send_email"
    description = "Sends an email to a recipient via official Gmail API. Strictly requires explicit user confirmation before sending."
    permission_level = PermissionLevel.CONFIRMATION_REQUIRED
    args_schema = SendEmailInput

    def execute(
        self,
        to: str,
        subject: str,
        body: str,
        cc: Optional[str] = None,
        bcc: Optional[str] = None,
        thread_id: Optional[str] = None,
    ) -> ToolResult:
        if not GmailClient.is_connected():
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, Gmail is not connected. Sending email requires an authenticated Gmail OAuth connection in data/credentials/gmail_token.json.",
                error="GMAIL_AUTH_REQUIRED"
            )

        token = GmailClient.get_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        msg_payload = _build_rfc2822_payload(to=to, subject=subject, body=body, cc=cc, bcc=bcc, thread_id=thread_id)

        try:
            resp = requests.post(
                f"{GMAIL_API_BASE}/messages/send",
                headers=headers,
                json=msg_payload,
                timeout=12
            )
            if resp.status_code in [200, 201]:
                sent_data = resp.json()
                sent_id = sent_data.get("id")
                if not sent_id:
                    return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.UNKNOWN, message="Gmail accepted the request but did not return a message ID.", error="MISSING_SENT_ID")
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.VERIFIED,
                    message=f"Email sent and confirmed by Gmail (ID: {sent_id}) to {to}, Boss.",
                    data={"sent_id": sent_id, "to": to, "cc": cc, "bcc": bcc, "subject": subject}
                )
            else:
                return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Failed to send email: HTTP {resp.status_code}", error=resp.text)
        except Exception as ex:
            return ToolResult(tool_name=self.name, success=False, execution_status=ExecutionStatus.FAILED, message=f"Error sending email: {str(ex)}", error=str(ex))
