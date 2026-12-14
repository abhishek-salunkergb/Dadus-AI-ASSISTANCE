"""Test configuration and shared fixtures for DADUS tests."""
import pytest
import os
import sys
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config.settings import settings
from app.database.database import init_db, get_db_context
from app.database.models import (
    Base, Reminder, ScheduleItem, MemoryItem, AuditLog, TaskItem, Alarm, Contact,
    SessionRecord, PairedDevice, PairingCodeRecord, WorkstationSnapshot, SystemSetting,
    NotificationOutbox, PendingConfirmationRecord, ExecutionIdempotencyRecord, ExecutionCheckpointRecord
)
from app.tools import register_default_tools
from app.voice.tts import MockTTS
from app.agent.agent import DadusAgent
from app.agent.cognitive_executive import cognitive_executive
from app.devices.device_manager import device_manager
from app.security.confirmations import confirmation_manager

@pytest.fixture(scope="session", autouse=True)
def setup_test_environment():
    """Ensure testing directories and database are clean."""
    settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
    settings.LOG_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    register_default_tools()

@pytest.fixture(autouse=True)
def clean_database():
    """Wipe database tables and transient security caches between individual tests for isolation."""
    yield
    with get_db_context() as db:
        db.query(Reminder).delete()
        db.query(ScheduleItem).delete()
        db.query(MemoryItem).delete()
        db.query(AuditLog).delete()
        db.query(TaskItem).delete()
        db.query(Alarm).delete()
        db.query(Contact).delete()
        db.query(SessionRecord).delete()
        db.query(PairedDevice).delete()
        db.query(PairingCodeRecord).delete()
        db.query(WorkstationSnapshot).delete()
        db.query(SystemSetting).delete()
        db.query(NotificationOutbox).delete()
        db.query(PendingConfirmationRecord).delete()
        db.query(ExecutionIdempotencyRecord).delete()
        db.query(ExecutionCheckpointRecord).delete()
    device_manager.reload_from_db()
    device_manager.reset_pairing_rate_limits()
    confirmation_manager.clear_all()
    cognitive_executive.clear_memory_cache()

@pytest.fixture
def owner_headers():
    """Return legitimate Owner Bearer auth headers from the host hub secret."""
    return {"Authorization": f"Bearer {device_manager.get_or_create_hub_secret()}"}

@pytest.fixture(autouse=True)
def mock_external_side_effects(monkeypatch):
    """Prevent automated test runs from launching external browser windows, processes, or local Ollama."""
    import webbrowser
    from app.agent.llm_provider import llm_manager
    monkeypatch.setattr(webbrowser, "open", lambda *args, **kwargs: True)
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", lambda *args, **kwargs: None)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
    monkeypatch.setattr(llm_manager, "probe_ollama", lambda force=False: (False, []))

@pytest.fixture
def test_agent():
    """Create a fresh DadusAgent instance for testing."""
    return DadusAgent()

