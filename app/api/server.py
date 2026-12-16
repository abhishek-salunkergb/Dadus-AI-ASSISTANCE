"""FastAPI backend server for DADUS.
Exposes clean REST and WebSocket endpoints for Desktop UI and future Android mobile clients.
"""
from fastapi import (
    FastAPI,
    UploadFile,
    File,
    Form,
    HTTPException,
    BackgroundTasks,
    Depends,
    WebSocket,
    WebSocketDisconnect,
    Request,
    Header
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any
from pathlib import Path
import hashlib
import html
import os
import json
import shutil
import logging
import platform
import asyncio
from sqlalchemy.orm import Session

from app.config.settings import settings
from app.agent.agent import dadus_agent, AgentResponse
from app.tools.registry import tool_registry
from app.security.confirmations import confirmation_manager
from app.database.database import get_db, init_db, get_db_context
from app.database.models import Reminder, ScheduleItem, MemoryItem, AuditLog, TaskItem, Alarm
from app.productivity.reminder_daemon import reminder_daemon
from app.productivity.alarm_daemon import alarm_daemon
from app.tools.tasks import CreateTaskTool, ListTasksTool, CompleteTaskTool, GetDailyBriefingTool
from app.voice.tts import get_tts_provider
from contextlib import asynccontextmanager
from app.voice.stt import get_stt_provider
from app.devices.device_manager import device_manager, DeviceType, DeviceCapability, PairingAuthError
from app.devices.discovery import discovery_service
from app.platform.adb_bridge import adb_bridge

logger = logging.getLogger("DADUS.API")

# Ensure database is initialized
init_db()

@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio
    voice_broadcaster.set_loop(asyncio.get_running_loop())
    try:
        reminder_daemon.start()
    except Exception as ex:
        logger.warning(f"Could not start reminder daemon: {ex}")
    try:
        alarm_daemon.start()
    except Exception as ex:
        logger.warning(f"Could not start alarm daemon: {ex}")
    try:
        discovery_service.start()
    except Exception as ex:
        logger.warning(f"Could not start discovery service: {ex}")
    try:
        device_manager.get_or_create_hub_secret()
    except Exception as ex:
        logger.warning(f"Could not initialize hub secret: {ex}")
    try:
        adb_bridge.sync_attached_android_devices()
    except Exception as ex:
        logger.debug(f"ADB device auto-sync note: {ex}")
    try:
        if settings.ENABLE_RESUMABLE_EXECUTIVE:
            from app.agent.cognitive_executive import cognitive_executive
            recovery_summary = cognitive_executive.recover_unfinished_on_startup()
            if recovery_summary.get("discovered", 0) > 0:
                logger.info(f"Startup executive checkpoint recovery: {recovery_summary}")
    except Exception as ex:
        logger.warning(f"Startup executive recovery warning: {ex}")
    try:
        import threading

        def _warm_caches():
            try:
                from app.tools.apps import AppDetector
                from app.platform import capability_registry
                AppDetector.get_installed_apps()
                capability_registry.refresh()
            except Exception:
                pass

        threading.Thread(target=_warm_caches, daemon=True, name="DADUS-CacheWarm").start()
    except Exception:
        pass
    yield
    try:
        discovery_service.stop()
    except Exception as ex:
        logger.warning(f"Could not stop discovery service: {ex}")
    try:
        reminder_daemon.stop()
    except Exception as ex:
        logger.warning(f"Could not stop reminder daemon: {ex}")
    try:
        alarm_daemon.stop()
    except Exception as ex:
        logger.warning(f"Could not stop alarm daemon: {ex}")

app = FastAPI(
    title="DADUS Personal AI Assistant API",
    description="Backend API powering DADUS Desktop and future Mobile clients.",
    version="1.0.0",
    lifespan=lifespan
)

# CORS setup: Restrict origins to prevent arbitrary web pages from exploiting local agent endpoints
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


PUBLIC_API_PATHS = {
    "/api/health",
    "/api/status",
    "/api/devices/auto-enroll",
    "/api/devices/pair",
    "/api/devices/verify",
}

OWNER_ONLY_PREFIXES = (
    "/api/settings/",
    "/api/system/",
    "/api/mcp",
    "/api/workstation/",
    "/api/gmail/",
)

OWNER_ONLY_EXACT = {
    ("POST", "/api/devices/pairing-code"),
    ("POST", "/api/devices/sync-attached"),
    ("POST", "/api/apps/open"),
    ("POST", "/api/voice/listen"),
    ("POST", "/api/voice/state"),
    ("POST", "/api/voice/trigger"),
    ("GET", "/api/logs"),
}


@app.middleware("http")
async def enforce_api_security(request: Request, call_next):
    """Fail-closed API security: strict Origin validation, universal Bearer auth (including loopback), and owner RBAC."""
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)

    # Validate Origin header if present (blocks cross-origin browser SSRF/CSRF)
    origin = request.headers.get("origin")
    if origin and origin not in settings.CORS_ORIGINS:
        return JSONResponse(status_code=403, content={"detail": "Untrusted Origin rejected."})

    # Allow CORS preflight after Origin validation
    if request.method.upper() == "OPTIONS":
        return await call_next(request)

    auth_header = request.headers.get("authorization", "")
    bearer_token = auth_header.split("Bearer ", 1)[1].strip() if auth_header.startswith("Bearer ") else None
    device_id_hdr = request.headers.get("x-device-id")

    request.state.principal = None
    if bearer_token is not None:
        principal = device_manager.authenticate_bearer(bearer_token, device_id_hdr)
        if not principal:
            return JSONResponse(status_code=401, content={"detail": "Invalid, expired, or revoked Bearer token."})
        request.state.principal = principal

    is_public_oauth_callback = request.method.upper() == "GET" and path == "/api/gmail/oauth/callback"
    if path not in PUBLIC_API_PATHS and not is_public_oauth_callback and request.state.principal is None:
        return JSONResponse(status_code=401, content={"detail": "Authentication required."})

    if request.state.principal is not None:
        role = request.state.principal.get("role", "companion")
        method_up = request.method.upper()
        is_owner_destructive = method_up == "DELETE" and (
            path.startswith("/api/tasks/") or path.startswith("/api/memory/")
        )
        is_owner_cap_update = (
            method_up == "POST"
            and path.startswith("/api/devices/")
            and path.endswith("/capabilities")
        )
        is_owner_route = (
            path.startswith(OWNER_ONLY_PREFIXES)
            or (method_up, path) in OWNER_ONLY_EXACT
            or is_owner_destructive
            or is_owner_cap_update
        )
        if is_owner_route and role != "owner":
            return JSONResponse(status_code=403, content={"detail": "Owner authorization required for this operation."})

    return await call_next(request)

tts_provider = get_tts_provider()
stt_provider = get_stt_provider()

# ==========================================
# Request / Response Schemas
# ==========================================
class ChatRequest(BaseModel):
    message: str = Field(description="User natural language command or message")
    session_id: Optional[str] = Field(default="default_session", description="Session ID for context")
    speak_response: Optional[bool] = Field(default=True, description="Whether to synthesize audio")
    device_id: Optional[str] = Field(default=None, description="Optional client device ID (Windows, Android, Web)")
    client_context: Optional[Dict[str, Any]] = Field(default=None, description="Optional authenticated mobile/client telemetry context")
    idempotency_key: Optional[str] = Field(default=None, max_length=128, description="Optional client retry key preventing duplicate side effects")

class ConfirmationRequest(BaseModel):
    confirmation_id: str = Field(description="ID of the pending action")
    confirmed: bool = Field(description="True to approve, False to reject")
    session_id: Optional[str] = Field(default="default_session")
    idempotency_key: Optional[str] = Field(default=None, max_length=128)

class MemoryCreateRequest(BaseModel):
    key: str
    value: str
    category: Optional[str] = "preference"

# ==========================================
# Core Agent Endpoints
# ==========================================
@app.get("/api/health")
def get_health():
    """Minimal public readiness endpoint."""
    return {
        "status": "ok",
        "product": settings.PRODUCT_NAME,
        "assistant": settings.ASSISTANT_NAME,
    }


@app.get("/api/status")
def get_status(request: Request, session_id: Optional[str] = None):
    """Retrieve operational status; detailed tools and pending confirmations require authentication."""
    principal = getattr(request.state, "principal", None)
    base = {
        "product": settings.PRODUCT_NAME,
        "assistant": settings.ASSISTANT_NAME,
        "wake_phrase": settings.WAKE_PHRASE,
        "status": "ready",
        "authenticated": principal is not None,
    }
    if principal is not None:
        role = principal.get("role", "companion")
        dev_id = principal.get("device_id") or ("host_windows_pc" if role == "owner" else None)
        if session_id and session_id != "default_session" and not dadus_agent.is_session_accessible(session_id, dev_id, role):
            raise HTTPException(status_code=403, detail="Access denied: session belongs to another device.")
        device_scope = dev_id
        session_scope = session_id if (role == "owner" or (session_id and session_id != "default_session")) else f"device_{dev_id}"
        base.update({
            "role": role,
            "device_id": dev_id,
            "pending_confirmation": confirmation_manager.has_pending(session_id=session_scope, device_id=device_scope),
            "latest_pending": confirmation_manager.get_latest_pending(session_id=session_scope, device_id=device_scope),
            "tool_count": len(tool_registry.list_tools()),
            "tools": [t.name for t in tool_registry.list_tools()],
        })
    return base


@app.post("/api/chat")
def process_chat(req: ChatRequest, background_tasks: BackgroundTasks, request: Request):
    """
    Process natural language command through DADUS agent.
    Returns agent text response, tool outcome, and audio URL.
    """
    principal = getattr(request.state, "principal", None) or {}
    # Derive caller device identity strictly from verified Bearer principal (never untrusted body/header overrides)
    if principal.get("principal_type") == "device" and principal.get("device_id"):
        calling_device = principal["device_id"]
    elif principal.get("role") == "owner":
        calling_device = principal.get("device_id") or "host_windows_pc"
    else:
        raise HTTPException(status_code=401, detail="Authenticated device identity required.")
    device_manager.update_activity(calling_device)
    role = principal.get("role", "companion")
    if role != "owner" and (not req.session_id or req.session_id == "default_session"):
        target_session = f"device_{calling_device}"
    else:
        target_session = req.session_id or "default_session"
    if not dadus_agent.is_session_accessible(target_session, calling_device, role):
        raise HTTPException(status_code=403, detail="Access denied: session belongs to another device.")

    idem_key = (req.idempotency_key or request.headers.get("Idempotency-Key") or "").strip() or None
    resp: AgentResponse = dadus_agent.process_input(
        req.message,
        target_session,
        device_id=calling_device,
        client_context=req.client_context,
        idempotency_key=idem_key,
    )

    audio_url = None
    if req.speak_response and resp.text:
        # Also speak locally on desktop via SAPI / TTS
        background_tasks.add_task(tts_provider.speak, resp.text, True)

        # Deterministic WAV cache key + bounded cache eviction (prevents unbounded disk growth)
        digest = hashlib.sha256(resp.text.encode("utf-8")).hexdigest()[:16]
        audio_filename = f"resp_{digest}.wav"
        audio_dir = settings.DATA_DIR / "audio"
        dest_path = str(audio_dir / audio_filename)
        if not os.path.exists(dest_path):
            synthesized = tts_provider.synthesize_to_file(resp.text, dest_path)
            _prune_audio_cache(audio_dir)
        else:
            synthesized = dest_path

        if synthesized and os.path.exists(synthesized):
            audio_url = f"/api/audio/{audio_filename}"

    return {
        "text": resp.text,
        "status": resp.status,
        "execution_status": resp.execution_status,
        "tool_called": resp.tool_called,
        "tool_result": resp.tool_result,
        "needs_confirmation": resp.needs_confirmation,
        "confirmation_id": resp.confirmation_id,
        "needs_clarification": resp.needs_clarification,
        "options": resp.options,
        "audio_url": audio_url
    }

@app.post("/api/confirm")
def handle_confirmation(req: ConfirmationRequest, request: Request):
    """Explicitly resolve a session-scoped pending confirmation via UI or Mobile button."""
    principal = getattr(request.state, "principal", None) or {}
    role = principal.get("role", "companion")
    caller_device_id = principal.get("device_id") or ("host_windows_pc" if role == "owner" else None)
    if not caller_device_id:
        raise HTTPException(status_code=401, detail="Authenticated device identity required.")
    scope_device_id = caller_device_id
    if role != "owner" and (not req.session_id or req.session_id == "default_session"):
        session_scope = f"device_{caller_device_id}"
    else:
        session_scope = req.session_id or "default_session"
    if not dadus_agent.is_session_accessible(session_scope, caller_device_id, role):
        raise HTTPException(status_code=403, detail="Access denied: session belongs to another device.")

    existing = confirmation_manager.get_action(req.confirmation_id, session_id=session_scope, device_id=scope_device_id)
    if not existing or existing.status == "expired":
        raise HTTPException(status_code=400, detail="Confirmation request expired, unauthorized, or invalid")
    if existing.status != "pending":
        raise HTTPException(status_code=409, detail=f"Confirmation request already processed ({existing.status}).")

    action = confirmation_manager.resolve_action(
        req.confirmation_id,
        req.confirmed,
        session_id=session_scope,
        device_id=scope_device_id
    )
    if not action:
        raise HTTPException(status_code=400, detail="Confirmation request expired, unauthorized, or invalid")

    if req.confirmed:
        idem_key = (req.idempotency_key or request.headers.get("Idempotency-Key") or "").strip() or None
        exec_res = tool_registry.execute_tool(
            name=action.tool_name,
            arguments=action.arguments,
            user_input=f"[UI Confirmed: {action.tool_name}]",
            bypass_confirmation=True,
            session_id=session_scope,
            device_id=action.device_id or caller_device_id,
            idempotency_key=idem_key,
            confirmation_id=action.id,
        )
        with dadus_agent._sessions_lock:
            session = dadus_agent.get_or_create_session(session_scope, owner_device_id=caller_device_id)
            if session.pending_confirmation_id == req.confirmation_id:
                session.pending_confirmation_id = None
            session.add_assistant_message(exec_res.message)
            dadus_agent._persist_session(session)
        tts_provider.speak(exec_res.message)
        return {
            "success": bool(exec_res.success),
            "status": "blocked" if (exec_res.execution_status and exec_res.execution_status.value == "BLOCKED") else "confirmed",
            "execution_status": exec_res.execution_status.value if exec_res.execution_status else None,
            "message": exec_res.message,
            "result": exec_res.to_dict()
        }
    else:
        msg = "Cancelled, boss."
        with dadus_agent._sessions_lock:
            session = dadus_agent.get_or_create_session(session_scope, owner_device_id=caller_device_id)
            if session.pending_confirmation_id == req.confirmation_id:
                session.pending_confirmation_id = None
            session.add_assistant_message(msg)
            dadus_agent._persist_session(session)
        tts_provider.speak(msg)
        return {
            "success": True,
            "status": "rejected",
            "message": msg
        }

class VoiceListenRequest(BaseModel):
    session_id: Optional[str] = Field(default="default_session", description="Session ID for context")

@app.post("/api/voice/listen")
def trigger_voice_listen(request: Request, req: Optional[VoiceListenRequest] = None):
    """
    Trigger one-shot voice listening from microphone (Owner Push-to-Talk only).
    Transcribes audio and processes through agent immediately with verified owner identity.
    """
    principal = getattr(request.state, "principal", None) or {}
    calling_device = principal.get("device_id") or "host_windows_pc"
    session_id = req.session_id if (req and req.session_id) else "default_session"
    transcribed = stt_provider.listen_and_transcribe(timeout=5, phrase_time_limit=10)
    if not transcribed or not transcribed.strip():
        return {
            "success": False,
            "message": "Boss, I couldn't hear any speech.",
            "transcription": None
        }

    resp = dadus_agent.process_input(transcribed, session_id, device_id=calling_device)
    if resp.text:
        tts_provider.speak(resp.text, async_mode=True)

    return {
        "success": True,
        "transcription": transcribed,
        "response": resp.to_dict()
    }

# ==========================================
# Audio Streaming Endpoint
# ==========================================
def _prune_audio_cache(audio_dir: Path, max_files: int = 40) -> None:
    """Keep generated TTS audio cache bounded by mtime."""
    try:
        files = sorted(audio_dir.glob("resp_*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[max_files:]:
            stale.unlink(missing_ok=True)
    except Exception:
        pass


@app.get("/api/audio/{filename}")
def get_audio_file(filename: str):
    """Serve synthesized audio WAV file with canonical path containment."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename or Path(filename).is_absolute():
        raise HTTPException(status_code=400, detail="Invalid audio filename")
    audio_dir = (settings.DATA_DIR / "audio").resolve()
    audio_path = (audio_dir / filename).resolve()
    if not audio_path.is_relative_to(audio_dir):
        raise HTTPException(status_code=400, detail="Invalid audio path")
    if not audio_path.exists() or not audio_path.is_file():
        raise HTTPException(status_code=404, detail="Audio file not found")
    return FileResponse(str(audio_path), media_type="audio/wav")

class TaskCreateRequest(BaseModel):
    title: str
    priority: Optional[str] = "medium"
    due_date: Optional[str] = None
    description: Optional[str] = None

# ==========================================
# Task & Briefing Endpoints (routed cleanly through ToolRegistry)
# ==========================================
def _caller_device_id(request: Request) -> str:
    principal = getattr(request.state, "principal", None) or {}
    return principal.get("device_id") or "host_windows_pc"

@app.get("/api/tasks")
def list_tasks_endpoint(request: Request, status: Optional[str] = "pending", priority: Optional[str] = None):
    """Retrieve user productivity tasks through centralized ToolRegistry."""
    res = tool_registry.execute_tool(
        name="list_tasks",
        arguments={"status": status, "priority": priority},
        user_input="[API GET /api/tasks]",
        device_id=_caller_device_id(request),
    )
    if not res.success and res.error == "DEVICE_UNAUTHORIZED":
        raise HTTPException(status_code=403, detail=res.message)
    return res.data or {"tasks": []}

@app.post("/api/tasks")
def create_task_endpoint(req: TaskCreateRequest, request: Request):
    """Create a new task through centralized ToolRegistry."""
    res = tool_registry.execute_tool(
        name="create_task",
        arguments={"title": req.title, "priority": req.priority, "due_date": req.due_date, "description": req.description},
        user_input="[API POST /api/tasks]",
        device_id=_caller_device_id(request),
    )
    if not res.success and res.error in ("DEVICE_UNAUTHORIZED", "LOCK_SCREEN_RESTRICTED", "FINANCIAL_ACTION_PROHIBITED"):
        raise HTTPException(status_code=403, detail=res.message)
    return {"success": res.success, "message": res.message, "task": res.data}

@app.post("/api/tasks/{task_id}/complete")
def complete_task_endpoint(task_id: str, request: Request):
    """Mark a task as completed through centralized ToolRegistry."""
    res = tool_registry.execute_tool(
        name="complete_task",
        arguments={"task_id_or_title": task_id},
        user_input="[API POST /api/tasks/complete]",
        device_id=_caller_device_id(request),
    )
    if not res.success and res.error in ("DEVICE_UNAUTHORIZED", "LOCK_SCREEN_RESTRICTED"):
        raise HTTPException(status_code=403, detail=res.message)
    return {"success": res.success, "message": res.message, "task": res.data}

@app.delete("/api/tasks/{task_id}")
def delete_task_endpoint(task_id: str, request: Request):
    """Delete a task by ID or title through centralized ToolRegistry (owner-only route)."""
    res = tool_registry.execute_tool(
        name="delete_task",
        arguments={"task_id_or_title": task_id},
        user_input="[API DELETE /api/tasks]",
        bypass_confirmation=True,
        device_id=_caller_device_id(request),
    )
    if not res.success and res.error in ("DEVICE_UNAUTHORIZED", "LOCK_SCREEN_RESTRICTED"):
        raise HTTPException(status_code=403, detail=res.message)
    return {"success": res.success, "message": res.message, "task": res.data}

@app.get("/api/briefing")
def get_briefing_endpoint(request: Request):
    """Retrieve executive morning briefing through centralized ToolRegistry."""
    res = tool_registry.execute_tool(
        name="get_daily_briefing",
        arguments={},
        user_input="[API GET /api/briefing]",
        device_id=_caller_device_id(request),
    )
    if not res.success and res.error == "DEVICE_UNAUTHORIZED":
        raise HTTPException(status_code=403, detail=res.message)
    return {"success": res.success, "message": res.message, "data": res.data}

# ==========================================
# Schedule & Reminder Endpoints
# ==========================================
@app.get("/api/schedule")
def list_schedule(request: Request, db: Session = Depends(get_db)):
    """Retrieve all reminders and schedule items with permission & audit enforcement."""
    from app.security.permissions import permission_manager
    if not permission_manager.is_permitted("calendar_access"):
        raise HTTPException(status_code=403, detail="Calendar access permission is disabled.")
    reminders = db.query(Reminder).order_by(Reminder.target_time.asc()).all()
    schedule_items = db.query(ScheduleItem).order_by(ScheduleItem.start_time.asc()).all()
    tool_registry._log_audit("[API GET /api/schedule]", "get_today_schedule", {}, "SAFE", "EXECUTED", f"{len(schedule_items)} items", device_id=_caller_device_id(request))
    return {
        "reminders": [r.to_dict() for r in reminders],
        "schedule_items": [s.to_dict() for s in schedule_items]
    }

# ==========================================
# Memory & Preference Endpoints
# ==========================================
_HOST_PROTECTED_MEMORY_KEYS = {
    "preferred_editor",
    "preferred_code_editor",
    "preferred_browser",
    "preferred_music_app",
    "preferred_ide",
}


@app.get("/api/memory")
def list_memories(request: Request, db: Session = Depends(get_db)):
    """Retrieve stored user memories (sensitive/identity memories hidden from companion devices)."""
    principal = getattr(request.state, "principal", None) or {}
    q = db.query(MemoryItem).filter(MemoryItem.category != "system_config")
    if principal.get("role") != "owner":
        q = q.filter(~MemoryItem.category.in_(["sensitive", "identity"]))
    memories = q.order_by(MemoryItem.updated_at.desc()).all()
    return {"memories": [m.to_dict() for m in memories]}

@app.post("/api/memory")
def create_memory(req: MemoryCreateRequest, request: Request):
    """Store or update a user preference through central ToolRegistry (enforces financial, security, lock-screen & audit)."""
    principal = getattr(request.state, "principal", None) or {}
    role = principal.get("role", "companion")
    clean_key = (req.key or "").strip().lower()
    cat = (req.category or "preference").strip().lower()
    if role != "owner":
        if cat in ("system_config", "sensitive", "identity") or clean_key in _HOST_PROTECTED_MEMORY_KEYS or clean_key.startswith("__"):
            raise HTTPException(status_code=403, detail="Companion devices cannot modify protected host preferences or sensitive categories.")

    res = tool_registry.execute_tool(
        name="store_memory",
        arguments={"key": req.key, "value": req.value, "category": cat},
        user_input=f"[API POST /api/memory] {req.key}={req.value}",
        device_id=_caller_device_id(request),
    )
    if not res.success:
        raise HTTPException(status_code=403, detail=res.message or "Memory update rejected by security policy.")
    return {"success": True, "memory": res.data}

@app.delete("/api/memory/{key}")
def delete_memory(key: str):
    """Remove a preference from memory."""
    from app.memory.memory import memory_store
    removed = memory_store.forget(key)
    return {"success": removed}

# ==========================================
# Audit Logs Endpoint
# ==========================================
@app.get("/api/logs")
def get_audit_logs(limit: int = 50, db: Session = Depends(get_db)):
    """Retrieve recent audit logs."""
    logs = db.query(AuditLog).order_by(AuditLog.timestamp.desc()).limit(limit).all()
    return {"logs": [l.to_dict() for l in logs]}
# ==========================================
# Connected Devices Endpoints (Zero-Friction Multi-Device Onboarding)
# ==========================================
class AutoEnrollRequest(BaseModel):
    device_name: str = Field(description="Display name of client device, e.g. 'Abhinav's Pixel 8'")
    device_type: Optional[str] = Field(default="android_mobile", description="windows_desktop, android_mobile, web_client, mcp_client")
    capabilities: Optional[List[str]] = Field(default_factory=list)
    existing_device_id: Optional[str] = None
    existing_token: Optional[str] = None
    pairing_code: Optional[str] = None
    owner_token: Optional[str] = None
    role: Optional[str] = "companion"


class PairingCodeCreateRequest(BaseModel):
    ttl_seconds: Optional[int] = Field(default=300, ge=30, le=3600)
    role: Optional[str] = Field(default="companion")


@app.post("/api/devices/pairing-code")
def create_pairing_code_endpoint(req: Optional[PairingCodeCreateRequest] = None):
    """Owner-only: issue a short-lived, single-use pairing code for device onboarding."""
    ttl = req.ttl_seconds if req else 300
    role = req.role if req else "companion"
    code_info = device_manager.create_pairing_code(ttl_seconds=ttl, role=role)
    return {
        "success": True,
        **code_info,
        "message": "Single-use pairing code generated. Share privately with the target device."
    }


@app.post("/api/devices/auto-enroll")
@app.post("/api/devices/pair")
def auto_enroll_device_endpoint(
    req: AutoEnrollRequest,
    request: Request,
    authorization: Optional[str] = Header(None)
):
    """
    Authorized device enrollment/re-verification for client devices (Windows, Android, Web).
    Requires a valid single-use pairing code, Owner hub secret, or valid non-revoked returning credentials.
    """
    try:
        dev_type = DeviceType(req.device_type)
    except Exception:
        dev_type = DeviceType.ANDROID_MOBILE if "android" in (req.device_type or "").lower() else DeviceType.WEB_CLIENT

    parsed_caps = []
    if req.capabilities:
        for c in req.capabilities:
            try:
                parsed_caps.append(DeviceCapability(c))
            except Exception:
                pass

    owner_token = req.owner_token
    if not owner_token and authorization and authorization.startswith("Bearer "):
        candidate = authorization.split("Bearer ", 1)[1].strip()
        if device_manager.is_valid_hub_secret(candidate):
            owner_token = candidate

    client_ip = request.client.host if request.client else None
    try:
        dev, token, is_new = device_manager.auto_enroll_device(
            name=req.device_name,
            device_type=dev_type,
            capabilities=parsed_caps,
            existing_device_id=req.existing_device_id,
            existing_token=req.existing_token,
            pairing_code=req.pairing_code,
            owner_token=owner_token,
            requested_role=req.role or "companion",
            ip_address=client_ip
        )
    except PairingAuthError as ex:
        raise HTTPException(status_code=ex.status_code, detail=ex.message)

    try:
        from app.platform import capability_registry
        capability_registry.refresh(force=True)
    except Exception:
        pass

    return {
        "status": "enrolled",
        "is_new": is_new,
        "device_id": dev.device_id,
        "auth_token": token,
        "role": dev.role,
        "name": dev.name,
        "device_type": dev.device_type.value,
        "capabilities": [c.value for c in dev.capabilities],
        "hub_hostname": platform.node(),
        "message": f"Device '{dev.name}' authenticated and connected to DADUS."
    }


@app.get("/api/devices/verify")
def verify_device_endpoint(
    device_id: Optional[str] = None,
    token: Optional[str] = None,
    authorization: Optional[str] = Header(None)
):
    """Verify that a device credentials token or owner secret is valid and unrevoked."""
    auth_token = token
    if not auth_token and authorization and authorization.startswith("Bearer "):
        auth_token = authorization.split("Bearer ", 1)[1].strip()

    if not auth_token:
        raise HTTPException(status_code=401, detail="Missing Bearer authentication token")

    if not device_id and device_manager.is_valid_hub_secret(auth_token):
        return {
            "verified": True,
            "role": "owner",
            "device": {
                "device_id": "host_owner",
                "name": f"Owner Console ({platform.node()})",
                "device_type": "windows_desktop",
                "role": "owner",
                "capabilities": ["desktop_control", "voice_audio"]
            }
        }

    if not device_id:
        raise HTTPException(status_code=401, detail="Missing device_id or Bearer authentication token")

    is_valid = device_manager.authenticate_device(device_id, auth_token)
    if not is_valid:
        raise HTTPException(status_code=403, detail="Invalid, expired, or revoked device authentication token")

    dev = device_manager.get_device(device_id)
    return {
        "verified": True,
        "role": dev.role,
        "device": {
            "device_id": dev.device_id,
            "name": dev.name,
            "role": dev.role,
            "device_type": dev.device_type.value,
            "capabilities": [c.value for c in dev.capabilities],
            "last_active": dev.last_active.isoformat()
        }
    }


@app.post("/api/devices/{device_id}/revoke")
@app.delete("/api/devices/{device_id}")
def revoke_device_endpoint(device_id: str, request: Request):
    """Revoke a paired device immediately (owner or the device itself)."""
    principal = getattr(request.state, "principal", None) or {}
    if principal.get("role") != "owner" and principal.get("device_id") != device_id:
        raise HTTPException(status_code=403, detail="Only the host owner or the device itself can revoke this device.")

    ok, reason = device_manager.revoke_device(device_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found.")

    return {
        "success": True,
        "device_id": device_id,
        "status": reason,
        "message": f"Device '{device_id}' revoked."
    }


@app.post("/api/devices/{device_id}/capabilities")
def update_device_capabilities_endpoint(device_id: str, payload: Dict[str, Any], request: Request):
    """Update paired device capabilities (owner-only endpoint)."""
    from app.devices.device_manager import DeviceCapability
    raw_caps = payload.get("capabilities")
    if not isinstance(raw_caps, list):
        raise HTTPException(status_code=400, detail="'capabilities' list is required.")
    parsed_caps: List[DeviceCapability] = []
    for c in raw_caps:
        try:
            parsed_caps.append(DeviceCapability(str(c)))
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Unknown capability: {c}")
    updated = device_manager.set_device_capabilities(device_id, parsed_caps)
    if not updated:
        raise HTTPException(status_code=404, detail="Device not found or revoked.")
    return {
        "success": True,
        "device_id": updated.device_id,
        "capabilities": [c.value for c in updated.capabilities],
    }


@app.post("/api/devices/{device_id}/rotate-token")
def rotate_device_token_endpoint(device_id: str, request: Request):
    """Rotate Bearer token for an active device (owner or self); invalidates previous token."""
    principal = getattr(request.state, "principal", None) or {}
    if principal.get("role") != "owner" and principal.get("device_id") != device_id:
        raise HTTPException(status_code=403, detail="Only the host owner or the device itself can rotate its token.")

    new_token = device_manager.rotate_device_token(device_id)
    if not new_token:
        raise HTTPException(status_code=404, detail="Device not found or revoked.")

    return {
        "success": True,
        "device_id": device_id,
        "auth_token": new_token,
        "message": "Device authentication token rotated."
    }


@app.get("/api/devices")
def list_connected_devices(request: Request):
    """Retrieve active connected client devices (owner sees all; companions see self only)."""
    principal = getattr(request.state, "principal", None) or {}
    devices = device_manager.list_devices(include_revoked=False)
    if principal.get("role") != "owner":
        caller_id = principal.get("device_id")
        devices = [d for d in devices if d.device_id == caller_id]

    return {
        "count": len(devices),
        "devices": [
            {
                "device_id": d.device_id,
                "name": d.name,
                "role": d.role,
                "device_type": d.device_type.value,
                "capabilities": [c.value for c in d.capabilities],
                "last_active": d.last_active.isoformat(),
                "registered_at": d.registered_at.isoformat(),
                "ip_address": d.ip_address
            }
            for d in devices
        ]
    }


@app.post("/api/devices/sync-attached")
def sync_attached_hardware_devices(request: Request):
    """Detect and auto-mount attached mobile hardware (owner-only with lock-screen & audit check)."""
    from app.security.lock_screen import check_lock_screen_restriction
    lock_refusal = check_lock_screen_restriction("sync_attached_devices")
    if lock_refusal:
        raise HTTPException(status_code=403, detail=lock_refusal)
    synced = adb_bridge.sync_attached_android_devices()
    tool_registry._log_audit("[API POST /api/devices/sync-attached]", "sync_attached_devices", {}, "SAFE", "EXECUTED", f"{len(synced)} synced", device_id=_caller_device_id(request))
    return {
        "success": True,
        "synced_count": len(synced),
        "devices": [d.model_dump() if hasattr(d, "model_dump") else d.dict() for d in synced]
    }


@app.get("/api/apps")
def list_indexed_applications(q: Optional[str] = None):
    """List indexed host applications across Win32, App Paths, UWP Store apps, and URI protocols."""
    from app.security.permissions import permission_manager
    if not permission_manager.is_permitted("app_control"):
        raise HTTPException(status_code=403, detail="Application control permission is disabled.")
    from app.tools.apps import AppDetector
    all_apps = AppDetector.get_installed_apps()
    clean_q = (q or "").strip().lower()

    matched = []
    for key, info in all_apps.items():
        if not clean_q or clean_q in key or clean_q in info.name.lower() or (info.app_id and clean_q in info.app_id.lower()):
            matched.append({
                "key": key,
                "name": info.name,
                "executable_or_path": info.executable_or_path,
                "source": info.source,
                "app_id": info.app_id,
                "protocol_uri": info.protocol_uri,
                "package_name": info.package_name
            })

    # Sort alphabetically by app name
    matched.sort(key=lambda x: x["name"].lower())

    return {
        "success": True,
        "total_indexed": len(all_apps),
        "count": len(matched),
        "apps": matched[:80]
    }


@app.post("/api/apps/open")
def launch_application_api(payload: Dict[str, Any], request: Request):
    """Launch an indexed application directly from the UI or API (via central registry & device capability checks)."""
    app_name = payload.get("app_name") or payload.get("name")
    if not app_name:
        raise HTTPException(status_code=400, detail="Missing required 'app_name' field.")
    principal = getattr(request.state, "principal", None) or {}
    calling_device = principal.get("device_id") or "host_windows_pc"
    res = tool_registry.execute_tool(
        name="open_app",
        arguments={"app_name": app_name},
        user_input=f"[API Apps Open: {app_name}]",
        device_id=calling_device,
    )
    return {"success": res.success, "execution_status": res.execution_status.value if res.execution_status else None, "message": res.message, "data": res.data}


@app.get("/api/workstation/snapshots")
def get_workstation_snapshots():
    """Retrieve saved workstation snapshots."""
    from app.database.models import WorkstationSnapshot
    with get_db_context() as db:
        snapshots = db.query(WorkstationSnapshot).order_by(WorkstationSnapshot.id.desc()).all()
        return {
            "success": True,
            "count": len(snapshots),
            "snapshots": [
                {
                    "id": s.id,
                    "name": s.name,
                    "created_at": s.created_at.isoformat() if s.created_at else None,
                    "data": json.loads(s.snapshot_data_json) if s.snapshot_data_json else {}
                }
                for s in snapshots
            ]
        }


@app.post("/api/workstation/save")
def save_workstation_snapshot_api(request: Request, payload: Optional[Dict[str, Any]] = None):
    """Capture current workstation state into snapshot."""
    name = (payload or {}).get("name", "latest")
    principal = getattr(request.state, "principal", None) or {}
    calling_device = principal.get("device_id") or "host_windows_pc"
    res = tool_registry.execute_tool(
        name="save_workstation_state",
        arguments={"name": name},
        user_input=f"[API Workstation Save: {name}]",
        device_id=calling_device,
    )
    return {"success": res.success, "execution_status": res.execution_status.value if res.execution_status else None, "message": res.message, "data": res.data}


@app.post("/api/workstation/restore")
def restore_workstation_snapshot_api(request: Request, payload: Optional[Dict[str, Any]] = None):
    """Restore workstation state from snapshot."""
    name = (payload or {}).get("name", "latest")
    principal = getattr(request.state, "principal", None) or {}
    calling_device = principal.get("device_id") or "host_windows_pc"
    res = tool_registry.execute_tool(
        name="restore_workstation_state",
        arguments={"name": name},
        user_input=f"[API Workstation Restore: {name}]",
        device_id=calling_device,
    )
    return {"success": res.success, "execution_status": res.execution_status.value if res.execution_status else None, "message": res.message, "data": res.data}


# ==========================================
# Model Context Protocol (MCP) Endpoints
# ==========================================
@app.post("/api/mcp")
async def handle_mcp_request(http_request: Request):
    """Standard Model Context Protocol (MCP) JSON-RPC 2.0 endpoint with authenticated identity."""
    from app.mcp.server import mcp_server
    payload = await http_request.json()
    principal = getattr(http_request.state, "principal", None) or {}
    calling_device = principal.get("device_id") or "host_windows_pc"
    return mcp_server.handle_request(payload, authenticated_device_id=calling_device)

@app.get("/api/mcp/tools")
def get_mcp_tools(
    request: Request,
    query: Optional[str] = None,
    domain: Optional[str] = None,
    max_tools: Optional[int] = None,
):
    """List permitted MCP tools and their schemas, optionally filtered by query or domain."""
    from app.mcp.server import mcp_server
    principal = getattr(request.state, "principal", None) or {}
    calling_device = principal.get("device_id") or "host_windows_pc"
    params: Dict[str, Any] = {}
    if query:
        params["query"] = query
    if domain:
        params["domain"] = domain
    if max_tools is not None:
        params["max_tools"] = max_tools
    res = mcp_server.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": params},
        authenticated_device_id=calling_device,
    )
    return res.get("result", {})

@app.get("/api/mcp/info")
def get_mcp_info():
    """Get MCP server protocol status and metadata."""
    from app.mcp.server import mcp_server
    res = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    return res.get("result", {})

# ==========================================
# Phase 5: Voice Health, Gmail & Autostart Endpoints
# ==========================================
@app.get("/api/voice/health")
def get_voice_health():
    """Provides real-time health and connection status of background voice engine."""
    from app.voice.service import voice_service
    return voice_service.get_health()

@app.post("/api/voice/trigger")
def trigger_voice_manually(payload: Optional[Dict[str, str]] = None):
    """Trigger voice recognition directly without wake word."""
    from app.voice.service import voice_service
    cmd = payload.get("command") if payload else None
    voice_service.trigger_wake_manually(cmd)
    return {"success": True, "message": "Triggered active listening"}

@app.get("/api/gmail/insights")
def get_gmail_insights(request: Request, query: Optional[str] = None):
    """Retrieve recruiter responses via centralized ToolRegistry (owner-only)."""
    res = tool_registry.execute_tool(
        name="find_recruiter_emails",
        arguments={"query": query},
        user_input="[API GET /api/gmail/insights]",
        device_id=_caller_device_id(request),
    )
    return res.to_dict()


@app.get("/api/gmail/oauth/status")
def get_gmail_oauth_status():
    """Return safe Gmail OAuth configuration and connection status (owner-only)."""
    from app.tools.gmail import GmailClient
    return {"success": True, **GmailClient.get_connection_status()}


@app.post("/api/gmail/oauth/client-config")
def save_gmail_oauth_client_config(payload: Dict[str, Any], request: Request):
    """Save Google Cloud OAuth Client ID/Secret or credentials.json safely (owner-only)."""
    from app.security.lock_screen import check_lock_screen_restriction
    lock_refusal = check_lock_screen_restriction("gmail_oauth_config")
    if lock_refusal:
        raise HTTPException(status_code=403, detail=lock_refusal)

    from app.tools.gmail import GmailClient
    try:
        saved = GmailClient.save_oauth_client_config(
            client_id=payload.get("client_id"),
            client_secret=payload.get("client_secret"),
            raw_json=payload.get("raw_json"),
        )
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    except Exception as ex:
        raise HTTPException(status_code=400, detail=f"Invalid OAuth client config: {ex}")

    tool_registry._log_audit(
        "[API POST /api/gmail/oauth/client-config]",
        "gmail_oauth_config",
        {"client_type": saved.get("client_type")},
        "SENSITIVE",
        "EXECUTED",
        "Google OAuth client config saved",
        device_id=_caller_device_id(request),
    )
    return {"success": True, **saved}


def _resolve_loopback_gmail_redirect_uri(request: Request) -> str:
    """Builds a loopback-only OAuth callback URL matching localhost or 127.0.0.1."""
    raw_host = (request.headers.get("host") or "").strip().lower()
    host_only = raw_host.split(":", 1)[0]
    port = int(getattr(settings, "API_PORT", 8000))
    if host_only in ("localhost", "127.0.0.1"):
        port_part = f":{raw_host.split(':', 1)[1]}" if ":" in raw_host and raw_host.split(":", 1)[1].isdigit() else f":{port}"
        return f"http://{host_only}{port_part}/api/gmail/oauth/callback"
    return f"http://127.0.0.1:{port}/api/gmail/oauth/callback"


@app.post("/api/gmail/oauth/start")
def start_gmail_oauth(request: Request):
    """Start Google OAuth 2.0 + PKCE authorization flow for Gmail (owner-only)."""
    from app.security.lock_screen import check_lock_screen_restriction
    lock_refusal = check_lock_screen_restriction("gmail_oauth_start")
    if lock_refusal:
        raise HTTPException(status_code=403, detail=lock_refusal)

    from app.tools.gmail import GmailClient
    redirect_uri = _resolve_loopback_gmail_redirect_uri(request)
    try:
        flow = GmailClient.start_oauth_flow(
            redirect_uri=redirect_uri,
            device_id=_caller_device_id(request),
        )
    except ValueError as ex:
        if "GMAIL_CLIENT_CONFIG_MISSING" in str(ex):
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": "GMAIL_CLIENT_CONFIG_MISSING",
                    "detail": "Google OAuth Client ID and Client Secret are required before signing in with Google.",
                    "redirect_uris": [
                        f"http://localhost:{int(getattr(settings, 'API_PORT', 8000))}/api/gmail/oauth/callback",
                        f"http://127.0.0.1:{int(getattr(settings, 'API_PORT', 8000))}/api/gmail/oauth/callback",
                    ],
                },
            )
        raise HTTPException(status_code=400, detail=str(ex))

    tool_registry._log_audit(
        "[API POST /api/gmail/oauth/start]",
        "gmail_oauth_start",
        {"redirect_uri": redirect_uri},
        "SENSITIVE",
        "EXECUTED",
        "Started Gmail OAuth authorization flow",
        device_id=_caller_device_id(request),
    )
    return {
        "success": True,
        "auth_url": flow["auth_url"],
        "redirect_uri": flow["redirect_uri"],
        "scopes": flow["scopes"],
        "expires_in": flow["expires_in"],
    }


@app.get("/api/gmail/oauth/callback", response_class=HTMLResponse)
def complete_gmail_oauth_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
):
    """OAuth 2.0 browser redirect endpoint guarded by single-use expiring CSRF state + PKCE."""
    from app.tools.gmail import GmailClient
    result = GmailClient.complete_oauth_callback(code=code, state=state, error=error)
    ok = bool(result.get("success"))
    tool_registry._log_audit(
        "[API GET /api/gmail/oauth/callback]",
        "gmail_oauth_callback",
        {"success": ok, "error": result.get("error")},
        "SENSITIVE",
        "EXECUTED" if ok else "FAILED",
        str(result.get("message") or ""),
    )

    title_text = "Gmail Connected to DADUS AI" if ok else "Gmail Authorization Failed"
    msg_text = html.escape(str(result.get("message") or title_text))
    accent = "#10b981" if ok else "#ef4444"
    payload_json = json.dumps({"type": "dadus-gmail-oauth", "success": ok, "message": str(result.get("message") or "")})
    body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>{title_text}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: #070b14; color: #f8fafc; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; }}
    .card {{ max-width: 480px; background: rgba(15, 23, 42, 0.92); border: 1px solid {accent}; border-radius: 14px; padding: 28px; text-align: center; box-shadow: 0 20px 50px rgba(0,0,0,0.45); }}
    h2 {{ margin: 0 0 12px; color: {accent}; font-size: 1.25rem; }}
    p {{ color: #cbd5e1; line-height: 1.5; font-size: 0.92rem; margin: 0 0 20px; }}
    button {{ background: {accent}; color: #041016; border: none; border-radius: 8px; padding: 10px 18px; font-weight: 700; cursor: pointer; }}
  </style>
</head>
<body>
  <div class="card">
    <h2>{title_text}</h2>
    <p>{msg_text}</p>
    <button onclick="window.close()">Close Tab</button>
  </div>
  <script>
    (function() {{
      try {{
        if (window.opener && !window.opener.closed) {{
          window.opener.postMessage({payload_json}, window.location.origin);
        }}
      }} catch (e) {{}}
      {"setTimeout(function() { try { window.close(); } catch (e) {} }, 1800);" if ok else ""}
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(content=body, status_code=200 if ok else 400)


@app.post("/api/gmail/oauth/disconnect")
def disconnect_gmail_oauth(request: Request):
    """Purge saved Gmail OAuth tokens from the host (owner-only)."""
    from app.security.lock_screen import check_lock_screen_restriction
    lock_refusal = check_lock_screen_restriction("gmail_oauth_disconnect")
    if lock_refusal:
        raise HTTPException(status_code=403, detail=lock_refusal)

    from app.tools.gmail import GmailClient
    ok = GmailClient.disconnect()
    tool_registry._log_audit(
        "[API POST /api/gmail/oauth/disconnect]",
        "gmail_oauth_disconnect",
        {},
        "SENSITIVE",
        "EXECUTED" if ok else "FAILED",
        "Disconnected Gmail OAuth session" if ok else "Failed to remove Gmail token",
        device_id=_caller_device_id(request),
    )
    return {"success": ok, "connected": GmailClient.is_connected()}

@app.get("/api/system/autostart")
def get_autostart_status():
    """Check if DADUS is configured to launch on Windows login."""
    from app.system.autostart import autostart_manager
    return {"enabled": autostart_manager.is_autostart_enabled()}


@app.get("/api/settings/llm")
def get_llm_settings():
    """Retrieve current LLM provider configuration, presets, and local Ollama status."""
    from app.agent.llm_provider import llm_manager
    return {"success": True, **llm_manager.get_config(include_secret=False)}


@app.post("/api/settings/llm")
def update_llm_settings(payload: Dict[str, Any], request: Request):
    """Update and persist LLM provider / BYOK API key configuration (owner-only with lock-screen & audit)."""
    from app.security.lock_screen import check_lock_screen_restriction
    lock_refusal = check_lock_screen_restriction("update_llm_settings")
    if lock_refusal:
        raise HTTPException(status_code=403, detail=lock_refusal)
    from app.agent.llm_provider import llm_manager
    cfg = llm_manager.save_config(
        provider=payload.get("provider", "auto"),
        api_key=payload.get("api_key"),
        base_url=payload.get("base_url"),
        model=payload.get("model"),
        temperature=float(payload.get("temperature", 0.2))
    )
    tool_registry._log_audit("[API POST /api/settings/llm]", "update_llm_settings", {"provider": payload.get("provider", "auto"), "model": payload.get("model")}, "SAFE", "EXECUTED", "LLM config updated", device_id=_caller_device_id(request))
    return {"success": True, **cfg}


@app.post("/api/settings/llm/test")
def test_llm_settings(payload: Dict[str, Any]):
    """Test connectivity for the provided LLM provider and credentials."""
    from app.agent.llm_provider import llm_manager
    return llm_manager.test_connection(
        provider=payload.get("provider", "auto"),
        api_key=payload.get("api_key"),
        base_url=payload.get("base_url"),
        model=payload.get("model")
    )

@app.post("/api/system/autostart")
def set_autostart_status(payload: Dict[str, bool], request: Request):
    """Toggle Windows startup registry entry (owner-only with lock-screen & audit)."""
    from app.security.lock_screen import check_lock_screen_restriction
    lock_refusal = check_lock_screen_restriction("set_autostart_status")
    if lock_refusal:
        raise HTTPException(status_code=403, detail=lock_refusal)
    from app.system.autostart import autostart_manager
    enable = payload.get("enabled", True)
    success = autostart_manager.enable_autostart() if enable else autostart_manager.disable_autostart()
    tool_registry._log_audit("[API POST /api/system/autostart]", "set_autostart_status", {"enabled": enable}, "SAFE", "EXECUTED" if success else "FAILED", f"enabled={enable}", device_id=_caller_device_id(request))
    return {"success": success, "enabled": autostart_manager.is_autostart_enabled()}

@app.get("/api/system/permissions")
def get_system_permissions():
    """Retrieve full catalog of capability permissions and their current toggle states."""
    from app.security.permissions import permission_manager
    return permission_manager.get_all_permissions()

@app.post("/api/system/permissions")
def update_system_permissions(payload: Dict[str, Any], request: Request):
    """
    Update granular capability permissions (owner-only with lock-screen & audit).
    """
    from app.security.lock_screen import check_lock_screen_restriction
    lock_refusal = check_lock_screen_restriction("update_system_permissions")
    if lock_refusal:
        raise HTTPException(status_code=403, detail=lock_refusal)
    from app.security.permissions import permission_manager
    if "permissions" in payload and isinstance(payload["permissions"], dict):
        for cap, val in payload["permissions"].items():
            permission_manager.set_permission(cap, bool(val))
    elif "permission" in payload:
        cap = payload.get("permission")
        val = payload.get("enabled", True)
        if cap:
            permission_manager.set_permission(cap, bool(val))
    else:
        raise HTTPException(status_code=400, detail="Expected 'permission' or 'permissions' in request body")

    tool_registry._log_audit("[API POST /api/system/permissions]", "update_system_permissions", payload, "SAFE", "EXECUTED", "Permissions updated", device_id=_caller_device_id(request))
    return {
        "success": True,
        "message": "Permissions updated successfully",
        "permissions": permission_manager.get_all_permissions()
    }

# ==========================================
# Device Context & Capability Registry Endpoints
# ==========================================
@app.get("/api/device/info")
def get_device_info_endpoint():
    """Returns detected operating system, hardware devices, and connected accounts."""
    from app.platform import platform_adapter
    return {"success": True, "device": platform_adapter.get_device_info().to_dict()}

@app.get("/api/device/capabilities")
def get_device_capabilities_endpoint(refresh: bool = False):
    """Returns indexed applications and integration channels mapped by capability."""
    from app.platform import capability_registry
    capability_registry.refresh(force=bool(refresh))
    return {"success": True, "capabilities": capability_registry.list_all_capabilities()}


@app.get("/api/mobile/policy")
def get_mobile_policy_endpoint():
    """Return non-overridable financial safety rules, safe LLM status, and Gmail OAuth status for authenticated devices."""
    from app.security.financial_guard import (
        BLOCKED_FINANCIAL_PACKAGES,
        BLOCKED_PAYMENT_APP_TOKENS,
        BLOCKED_PAYMENT_URI_SCHEMES,
        FINANCIAL_REFUSAL_MESSAGE,
    )
    from app.agent.llm_provider import llm_manager
    from app.agent.metrics import routing_metrics
    from app.tools.gmail import GmailClient

    llm_cfg = llm_manager.get_config(include_secret=False)
    active_backend = llm_manager.resolve_active_backend()
    gmail_status = GmailClient.get_connection_status()
    return {
        "success": True,
        "financial_transactions_allowed": False,
        "financial_refusal_message": FINANCIAL_REFUSAL_MESSAGE,
        "blocked_uri_schemes": list(BLOCKED_PAYMENT_URI_SCHEMES),
        "blocked_packages": sorted(BLOCKED_FINANCIAL_PACKAGES),
        "blocked_app_tokens": list(BLOCKED_PAYMENT_APP_TOKENS),
        "llm_status": {
            "provider": llm_cfg.get("provider", "auto"),
            "active_provider": active_backend.get("provider") if active_backend else "deterministic_only",
            "model": active_backend.get("model") if active_backend else llm_cfg.get("model"),
            "has_api_key": bool(llm_cfg.get("has_api_key")),
            "ollama_detected": bool(llm_cfg.get("ollama_detected")),
            "llm_ready": active_backend is not None,
        },
        "gmail_status": {
            "connected": gmail_status["connected"],
            "client_configured": gmail_status["client_configured"],
            "account_email": gmail_status["account_email"],
            "token_location": gmail_status["token_location"],
            "required_scopes": gmail_status["required_scopes"],
        },
        "execution_states": [
            "REQUESTED",
            "ACCEPTED",
            "STARTED",
            "EXECUTED",
            "VERIFIED",
            "FAILED",
            "REQUIRES_CONFIRMATION",
            "UNSUPPORTED",
            "BLOCKED",
        ],
        "routing_metrics": routing_metrics.snapshot(),
    }


@app.get("/api/metrics/routing")
def get_routing_metrics_endpoint():
    """Return privacy-safe hybrid routing metrics (counts, averages, fallback/clarification/block counters)."""
    from app.agent.metrics import routing_metrics
    return {"success": True, "metrics": routing_metrics.snapshot()}


@app.get("/api/mobile/session/{session_id}")
def get_mobile_session_history(session_id: str, request: Request, limit: int = 40):
    """Return persisted DadusAgent session conversation messages enforcing device-session isolation."""
    principal = getattr(request.state, "principal", None) or {}
    role = principal.get("role", "companion")
    dev_id = principal.get("device_id")
    if not dadus_agent.is_session_accessible(session_id, dev_id, role):
        raise HTTPException(status_code=403, detail="Access denied: session belongs to another device.")

    sess = dadus_agent.get_or_create_session(session_id, owner_device_id=dev_id if role != "owner" else None)
    if role != "owner":
        dadus_agent._persist_session(sess)
    msgs = [
        {"role": m.role, "content": m.content, "timestamp": m.timestamp}
        for m in sess.messages[-max(1, min(100, limit)):]
        if m.role in ("user", "assistant")
    ]
    return {
        "success": True,
        "session_id": sess.session_id,
        "messages": msgs,
        "pending_confirmation_id": sess.pending_confirmation_id,
        "needs_clarification": sess.pending_clarification is not None,
    }


@app.post("/api/mobile/audit")
def record_mobile_audit_endpoint(payload: Dict[str, Any], request: Request):
    """Record a sanitized native Android execution or financial-block event to DADUS AuditLog."""
    from app.database.database import get_db_context
    from app.database.models import AuditLog
    from app.security.financial_guard import redact_financial_text
    from app.security.permissions import SecurityInspector

    principal = getattr(request.state, "principal", None) or {}
    calling_device = principal.get("device_id") or "android_client"
    raw_input = str(payload.get("summary") or payload.get("action") or "mobile_event")
    safe_summary = SecurityInspector.sanitize_log_message(redact_financial_text(raw_input))[:400]
    tool_name = str(payload.get("tool_name") or "android_native_action")[:100]
    outcome = str(payload.get("execution_status") or payload.get("outcome") or "EXECUTED")[:50]
    error_detail = SecurityInspector.sanitize_log_message(redact_financial_text(str(payload.get("detail") or "")))[:400]

    with get_db_context() as db:
        db.add(AuditLog(
            user_input=f"[{calling_device}] {safe_summary}",
            tool_name=tool_name,
            parameters_json=json.dumps({"device_id": calling_device, "source": "android_mobile"}),
            permission_level=str(payload.get("permission_level") or "SAFE")[:50],
            status=outcome,
            result_summary=error_detail or None,
        ))
    return {"success": True, "recorded": True, "device_id": calling_device}




class VoiceStateBroadcaster:
    """Manages real-time WebSocket state synchronization while isolating host voice transcripts to owner sockets."""
    def __init__(self):
        import threading
        self._connections: Dict[WebSocket, Dict[str, Optional[str]]] = {}
        self._lock = threading.Lock()
        self.current_state = "idle"
        self._loop = None

    def set_loop(self, loop):
        self._loop = loop

    async def connect(self, ws: WebSocket, device_id: Optional[str] = None, role: str = "companion"):
        await ws.accept()
        with self._lock:
            self._connections[ws] = {"device_id": device_id, "role": role}
        try:
            await ws.send_json({"type": "state", "state": self.current_state})
        except Exception:
            pass

    def disconnect(self, ws: WebSocket):
        with self._lock:
            self._connections.pop(ws, None)

    async def _close_ws(self, ws: WebSocket):
        try:
            await ws.close(code=1008, reason="Device revoked")
        except Exception:
            pass

    def disconnect_device(self, device_id: str) -> None:
        """Immediately sever active WebSockets owned by a revoked device."""
        with self._lock:
            targets = [ws for ws, meta in list(self._connections.items()) if meta.get("device_id") == device_id]
            for ws in targets:
                self._connections.pop(ws, None)

        if not targets:
            return

        if self._loop and self._loop.is_running():
            for ws in targets:
                try:
                    asyncio.run_coroutine_threadsafe(self._close_ws(ws), self._loop)
                except Exception:
                    pass

    async def broadcast(self, state: str, text: str = ""):
        self.current_state = state
        dead = []
        with self._lock:
            connections = list(self._connections.items())

        for ws, meta in connections:
            try:
                is_owner = meta.get("role") == "owner"
                await ws.send_json({"type": "state", "state": state, "text": text if is_owner else ""})
            except Exception:
                dead.append(ws)

        for ws in dead:
            self.disconnect(ws)

    def broadcast_sync(self, state: str, text: str = "") -> None:
        """Thread-safe state update callable from background worker threads."""
        self.current_state = state
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self.broadcast(state, text), self._loop)

voice_broadcaster = VoiceStateBroadcaster()
device_manager.add_revocation_listener(voice_broadcaster.disconnect_device)

def sync_voice_state(state: str, text: str = "") -> None:
    """Safely updates DADUS state both in-process and across WebSockets."""
    try:
        voice_broadcaster.broadcast_sync(state, text)
    except Exception:
        pass

@app.post("/api/ws-ticket")
def create_websocket_ticket(request: Request):
    """Issue a short-lived, single-use, device-bound ticket for /ws/voice-state so Bearer tokens never sit in WS URLs."""
    principal = getattr(request.state, "principal", None)
    if not principal:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return device_manager.issue_ws_ticket(principal, ttl_seconds=30)


@app.websocket("/ws/voice-state")
async def ws_voice_state(websocket: WebSocket):
    """WebSocket channel for live DADUS 3D orb state sync (single-use ticket or Bearer header; rejects query tokens)."""
    origin = websocket.headers.get("origin")
    if origin and origin not in settings.CORS_ORIGINS:
        await websocket.close(code=1008)
        return

    # Never accept reusable Bearer tokens in WebSocket query URLs
    if websocket.query_params.get("token"):
        await websocket.close(code=1008)
        return

    ticket = websocket.query_params.get("ticket")
    device_id_hdr = websocket.query_params.get("device_id") or websocket.headers.get("x-device-id")

    principal = None
    if ticket:
        principal = device_manager.consume_ws_ticket(ticket, expected_device_id=device_id_hdr)
    else:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            bearer = auth_header.split("Bearer ", 1)[1].strip()
            principal = device_manager.authenticate_bearer(bearer, device_id_hdr)

    if not principal:
        await websocket.close(code=1008)
        return

    dev_id = principal.get("device_id")
    role = principal.get("role", "companion")
    await voice_broadcaster.connect(websocket, device_id=dev_id, role=role)
    try:
        while True:
            # Verify device remains active in case of revocation without WS close propagation
            if dev_id and dev_id != "host_owner":
                dev = device_manager.get_device(dev_id)
                if not dev or dev.is_revoked:
                    await websocket.close(code=1008)
                    break
            await websocket.receive_text()
    except WebSocketDisconnect:
        voice_broadcaster.disconnect(websocket)
    except Exception:
        voice_broadcaster.disconnect(websocket)

@app.get("/api/voice/state")
def get_voice_state():
    """Get current voice state."""
    return {"state": voice_broadcaster.current_state}

@app.post("/api/voice/state")
async def update_voice_state(payload: Dict[str, Any]):
    """Update and broadcast voice state."""
    state = payload.get("state", "idle")
    text = payload.get("text", "")
    await voice_broadcaster.broadcast(state, text)
    return {"success": True, "state": state}

# Mount static files for UI if directory exists
from app.config.settings import BUNDLE_DIR
static_dir = Path(__file__).resolve().parent.parent / "ui" / "static"
if not static_dir.exists():
    static_dir = BUNDLE_DIR / "app" / "ui" / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

@app.get("/")
def serve_index():
    """Serve desktop Web UI."""
    index_file = static_dir / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"product": settings.PRODUCT_NAME, "message": "DADUS Agent Backend is running."}
