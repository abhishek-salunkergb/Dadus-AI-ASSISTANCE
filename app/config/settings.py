"""Configuration module for DADUS."""
import os
import sys
from pathlib import Path
from typing import List, Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

IS_FROZEN: bool = bool(getattr(sys, "frozen", False))
BUNDLE_DIR: Path = (
    Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent.parent
)
EXE_DIR: Path = Path(sys.executable).resolve().parent if IS_FROZEN else BUNDLE_DIR
BASE_DIR: Path = BUNDLE_DIR


def _resolve_user_data_root() -> Path:
    """Resolve writable user data root (isolated AppData in installed EXE, portable folder if .portable exists, BASE_DIR in dev)."""
    override = os.environ.get("DADUS_HOME", "").strip()
    if override:
        return Path(override)
    if not IS_FROZEN:
        return BASE_DIR
    if (EXE_DIR / ".portable").exists():
        return EXE_DIR
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "DADUS AI"


USER_DATA_ROOT: Path = _resolve_user_data_root()


def resolve_windows_known_folder(folder_kind: str) -> Path:
    """Resolve real Windows Known Folders (including OneDrive-redirected Documents/Desktop/Downloads)."""
    kind = (folder_kind or "documents").strip().lower()
    fallback_names = {"documents": "Documents", "desktop": "Desktop", "downloads": "Downloads"}
    fallback = Path.home() / fallback_names.get(kind, "Documents")

    if sys.platform != "win32":
        return fallback

    # 1. Windows Shell Known Folder API (SHGetKnownFolderPath)
    guids = {
        "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
        "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
        "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    }
    reg_keys = {"documents": "Personal", "desktop": "Desktop", "downloads": "{374DE290-123F-4565-9164-39C4925E467B}"}
    guid_str = guids.get(kind)
    if guid_str:
        try:
            import ctypes
            import uuid
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            u = uuid.UUID(guid_str)
            g = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:]))
            p_path = ctypes.c_wchar_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p_path))
            if hr == 0 and p_path.value:
                resolved = Path(p_path.value)
                ctypes.windll.ole32.CoTaskMemFree(p_path)
                if resolved.exists():
                    return resolved
        except Exception:
            pass

    # 2. Registry User Shell Folders fallback
    reg_val = reg_keys.get(kind)
    if reg_val:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                raw, _ = winreg.QueryValueEx(key, reg_val)
                expanded = Path(os.path.expandvars(str(raw)))
                if expanded.exists():
                    return expanded
        except Exception:
            pass

    return fallback


def resolve_default_search_roots() -> List[str]:
    """Return deduplicated user search roots including dynamically resolved OneDrive Known Folders."""
    candidates = [
        resolve_windows_known_folder("documents"),
        resolve_windows_known_folder("desktop"),
        resolve_windows_known_folder("downloads"),
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        USER_DATA_ROOT,
    ]
    roots: List[str] = []
    seen = set()
    for c in candidates:
        s = str(c)
        key = s.lower()
        if key not in seen:
            seen.add(key)
            roots.append(s)
    return roots


def _bootstrap_frozen_first_run_env() -> Path:
    """Create a non-secret starter .env inside writable USER_DATA_ROOT on first frozen launch."""
    env_path = USER_DATA_ROOT / ".env"
    if IS_FROZEN and not env_path.exists():
        try:
            USER_DATA_ROOT.mkdir(parents=True, exist_ok=True)
            starter = (
                "# DADUS AI - User Configuration (Stored locally in AppData)\n"
                "# Configure your optional API keys below or inside Settings -> AI Brain.\n"
                "PRODUCT_NAME=DADUS\n"
                "ASSISTANT_NAME=Dadus\n"
                "WAKE_PHRASE=\"Hey Dadus\"\n"
                "USER_TITLE=boss\n"
                "ENVIRONMENT=production\n"
                "\n"
                "# Optional Cloud / Local LLM Provider (leave OPENAI_API_KEY empty for offline/deterministic mode)\n"
                "OPENAI_API_KEY=\n"
                "OPENAI_BASE_URL=https://api.openai.com/v1\n"
                "LLM_MODEL=gpt-4o-mini\n"
                "LLM_TEMPERATURE=0.2\n"
                "\n"
                "# Speech-to-Text & Text-to-Speech\n"
                "STT_PROVIDER=deepgram\n"
                "DEEPGRAM_API_KEY=\n"
                "TTS_PROVIDER=sapi\n"
                "TTS_ENABLED=true\n"
                "\n"
                "# Localhost-only API binding\n"
                "API_HOST=127.0.0.1\n"
                "API_PORT=8000\n"
                "LOG_LEVEL=INFO\n"
            )
            env_path.write_text(starter, encoding="utf-8")
        except Exception:
            pass
    return env_path


_ACTIVE_ENV_FILE: Path = _bootstrap_frozen_first_run_env()
_DEFAULT_DB_PATH = (USER_DATA_ROOT / "data" / "dadus.db").as_posix() if IS_FROZEN else str(USER_DATA_ROOT / "data" / "dadus.db")


class Settings(BaseSettings):
    """Centralized configuration for DADUS personal assistant."""
    model_config = SettingsConfigDict(
        env_file=str(_ACTIVE_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Product Identity
    PRODUCT_NAME: str = "DADUS"
    ASSISTANT_NAME: str = "Dadus"
    WAKE_PHRASE: str = "Hey Dadus"
    USER_TITLE: str = "boss"

    # Environment & Paths
    ENVIRONMENT: str = Field(default="production" if IS_FROZEN else "development", description="Environment mode (development/production/testing)")
    DATA_DIR: Path = Field(default=USER_DATA_ROOT / "data")
    LOG_DIR: Path = Field(default=USER_DATA_ROOT / "logs")
    DATABASE_URL: str = Field(default=f"sqlite:///{_DEFAULT_DB_PATH}")

    # LLM Settings (OpenAI-compatible)
    OPENAI_API_KEY: Optional[str] = Field(default=None, description="API Key for OpenAI or OpenAI-compatible provider")
    OPENAI_BASE_URL: str = Field(default="https://api.openai.com/v1", description="Base URL for OpenAI-compatible endpoint")
    LLM_MODEL: str = Field(default="gpt-4o-mini", description="Model name for reasoning and tool selection")
    LLM_FAST_MODEL: Optional[str] = Field(default=None, description="Optional cheaper/faster model for lightweight reasoning")
    LLM_COMPLEX_MODEL: Optional[str] = Field(default=None, description="Optional higher-capability model for complex reasoning")
    LLM_TEMPERATURE: float = Field(default=0.2, ge=0.0, le=1.0)
    LLM_TIMEOUT_SECONDS: int = Field(default=30)

    # Voice / STT Settings
    STT_PROVIDER: str = Field(default="deepgram", description="STT Provider: deepgram, whisper, speech_recognition, mock")
    STT_LANGUAGE: str = Field(default="en-US")
    STT_ENERGY_THRESHOLD: int = Field(default=300)
    STT_DYNAMIC_ENERGY_THRESHOLD: bool = Field(default=True)
    DEEPGRAM_API_KEY: Optional[str] = Field(default=None, description="Deepgram API key for Nova-2 speech-to-text")
    DEEPGRAM_MODEL: str = Field(default="nova-2", description="Deepgram model: nova-2 (flagship low-latency), nova-3")

    # Voice / TTS Settings
    TTS_PROVIDER: str = Field(default="sapi", description="TTS Provider: sapi (Windows native), pyttsx3, openai, mock")
    TTS_VOICE: str = Field(default="alloy", description="OpenAI voice: alloy, shimmer, echo, onyx")
    TTS_VOICE_RATE: int = Field(default=1, description="Speech rate adjustment (-10 to 10 for SAPI)")
    TTS_VOICE_VOLUME: int = Field(default=100, description="Volume 0-100")
    TTS_ENABLED: bool = Field(default=True)

    # Wake-word Settings
    WAKEWORD_PROVIDER: str = Field(default="keyword", description="Wake-word engine: keyword, mock")
    WAKEWORD_SENSITIVITY: float = Field(default=0.5)

    # Agent & Cognitive Executive Controls
    ENABLE_RESUMABLE_EXECUTIVE: bool = Field(
        default=False,
        description="Route eligible complex multi-step & ReAct workflows through resumable CognitiveExecutive",
    )
    EXECUTIVE_MAX_STEPS: int = Field(default=8, ge=1, le=20)
    EXECUTIVE_MAX_RETRIES_PER_STEP: int = Field(default=1, ge=0, le=3)

    # Security & Permission Settings
    REQUIRE_CONFIRMATIONS: bool = Field(default=True, description="Strictly enforce confirmation on sensitive tools")
    CONFIRMATION_TIMEOUT_SECONDS: int = Field(default=60)
    ALLOWED_SEARCH_ROOTS: List[str] = Field(default_factory=resolve_default_search_roots)

    # API & UI Server
    API_HOST: str = Field(default="127.0.0.1")
    API_PORT: int = Field(default=8000)
    CORS_ORIGINS: List[str] = Field(default_factory=lambda: [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ], description="Allowed CORS origins for web UI and local development clients")

    # Logging
    LOG_LEVEL: str = Field(default="INFO")
    LOG_FILE: str = Field(default=str(USER_DATA_ROOT / "logs" / "dadus.log"))

    def ensure_directories(self) -> None:
        """Ensure required data and log directories exist."""
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.LOG_DIR.mkdir(parents=True, exist_ok=True)
        (self.DATA_DIR / "screenshots").mkdir(parents=True, exist_ok=True)
        (self.DATA_DIR / "audio").mkdir(parents=True, exist_ok=True)
        (self.DATA_DIR / "scratch").mkdir(parents=True, exist_ok=True)

settings = Settings()
settings.ensure_directories()
