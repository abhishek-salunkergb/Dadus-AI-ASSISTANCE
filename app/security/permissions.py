"""Security and permission management for DADUS.
Enforces strict 3-tier risk permission model, persistent granular capability controls,
and prompt-injection/OS-bypass resistance.
"""
from enum import Enum
from typing import Dict, Any, Tuple, Optional
from pathlib import Path
import json
import os
import re
import logging
from app.config.settings import settings

logger = logging.getLogger("DADUS.Security")

class PermissionLevel(str, Enum):
    """Permission risk levels for tools and operations."""
    SAFE = "SAFE"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    RESTRICTED = "RESTRICTED"


class Capability(str, Enum):
    """Granular user-configurable capabilities governing DADUS device and OS features."""
    MICROPHONE_WAKEWORD = "microphone_wakeword"
    APP_CONTROL = "app_control"
    BROWSER_AUTOMATION = "browser_automation"
    FILE_ACCESS = "file_access"
    FILE_DELETION = "file_deletion"
    SYSTEM_CONTROLS = "system_controls"
    SCREEN_CAPTURE = "screen_capture"
    DEVICE_LOCK = "device_lock"
    BACKGROUND_OPERATION = "background_operation"
    STARTUP_BOOT = "startup_boot"
    EXTERNAL_SERVICES = "external_services"
    CONTACTS_ACCESS = "contacts_access"
    PHONE_CALLING = "phone_calling"
    CAMERA_ACCESS = "camera_access"
    PHOTOS_GALLERY = "photos_gallery"
    GMAIL_ACCOUNT = "gmail_account"
    CALENDAR_ACCESS = "calendar_access"


CAPABILITY_METADATA: Dict[str, Dict[str, Any]] = {
    Capability.DEVICE_LOCK.value: {
        "name": "Device Lock",
        "description": "Allows DADUS to lock the computer workstation when requested by voice",
        "category": "Security & Device Control",
        "default": True,
    },
    Capability.APP_CONTROL.value: {
        "name": "Application Control",
        "description": "Allows DADUS to discover, launch, focus, and close installed applications",
        "category": "Application Management",
        "default": True,
    },
    Capability.BROWSER_AUTOMATION.value: {
        "name": "Browser Automation",
        "description": "Allows DADUS to open URLs and perform Google web searches",
        "category": "Web & Browser",
        "default": True,
    },
    Capability.SYSTEM_CONTROLS.value: {
        "name": "System Controls",
        "description": "Allows DADUS to adjust audio volume, mute, power states, and Bluetooth",
        "category": "Hardware & System",
        "default": True,
    },
    Capability.SCREEN_CAPTURE.value: {
        "name": "Screen Capture",
        "description": "Allows DADUS to take desktop screenshots when commanded",
        "category": "Hardware & System",
        "default": True,
    },
    Capability.FILE_ACCESS.value: {
        "name": "File Access",
        "description": "Allows DADUS to search, list, and read documents in user folders",
        "category": "File Management",
        "default": True,
    },
    Capability.FILE_DELETION.value: {
        "name": "File Deletion",
        "description": "Allows DADUS to clean logs or delete files (always requires confirmation)",
        "category": "File Management",
        "default": True,
    },
    Capability.EXTERNAL_SERVICES.value: {
        "name": "External Service Integrations",
        "description": "Allows DADUS to connect to Gmail and external APIs",
        "category": "Integrations",
        "default": True,
    },
    Capability.MICROPHONE_WAKEWORD.value: {
        "name": "Microphone & Wake-Word",
        "description": "Enables microphone capture and always-on 'Hey Dadus' detection",
        "category": "Voice & Hardware",
        "default": True,
    },
    Capability.BACKGROUND_OPERATION.value: {
        "name": "Background Operation",
        "description": "Keeps DADUS running in the Windows system tray with global hotkeys",
        "category": "Windows Lifecycle",
        "default": True,
    },
    Capability.STARTUP_BOOT.value: {
        "name": "Launch on Windows Startup",
        "description": "Automatically starts DADUS when logging into Windows",
        "category": "Windows Lifecycle",
        "default": False,
    },
    Capability.CONTACTS_ACCESS.value: {
        "name": "Contacts Access",
        "description": "Allows DADUS to view, search, and manage address book contacts",
        "category": "Personal Data & Contacts",
        "default": True,
    },
    Capability.PHONE_CALLING.value: {
        "name": "Phone & Calling",
        "description": "Allows DADUS to initiate voice phone calls via system dialer",
        "category": "Personal Data & Contacts",
        "default": True,
    },
    Capability.CAMERA_ACCESS.value: {
        "name": "Camera Access",
        "description": "Allows DADUS to access the camera hardware and record video",
        "category": "Hardware & Media",
        "default": True,
    },
    Capability.PHOTOS_GALLERY.value: {
        "name": "Photos & Gallery",
        "description": "Allows DADUS to access device pictures and recent photo libraries",
        "category": "Hardware & Media",
        "default": True,
    },
    Capability.GMAIL_ACCOUNT.value: {
        "name": "Gmail Account Access",
        "description": "Allows DADUS to read, search, and draft emails from authorized Gmail",
        "category": "External Accounts",
        "default": True,
    },
    Capability.CALENDAR_ACCESS.value: {
        "name": "Calendar & Schedule",
        "description": "Allows DADUS to view and schedule calendar events",
        "category": "Productivity",
        "default": True,
    },
}

TOOL_TO_CAPABILITY: Dict[str, str] = {
    # Device lock
    "lock_device": Capability.DEVICE_LOCK.value,
    
    # App control
    "open_app": Capability.APP_CONTROL.value,
    "close_app": Capability.APP_CONTROL.value,
    "list_installed_apps": Capability.APP_CONTROL.value,
    "discover_capabilities": Capability.APP_CONTROL.value,
    "search_app_entities": Capability.APP_CONTROL.value,
    "inspect_app": Capability.APP_CONTROL.value,
    "app_interact": Capability.APP_CONTROL.value,
    "play_music": Capability.APP_CONTROL.value,
    "pause_music": Capability.SYSTEM_CONTROLS.value,
    "resume_music": Capability.SYSTEM_CONTROLS.value,
    "skip_music_track": Capability.SYSTEM_CONTROLS.value,
    
    # Browser automation
    "open_browser": Capability.BROWSER_AUTOMATION.value,
    "search_web": Capability.BROWSER_AUTOMATION.value,
    "search_youtube": Capability.BROWSER_AUTOMATION.value,
    "open_project_github": Capability.BROWSER_AUTOMATION.value,
    "read_webpage": Capability.BROWSER_AUTOMATION.value,
    "fetch_web_search": Capability.BROWSER_AUTOMATION.value,
    
    # File & Project access
    "search_files": Capability.FILE_ACCESS.value,
    "read_document": Capability.FILE_ACCESS.value,
    "create_document": Capability.FILE_ACCESS.value,
    "open_folder": Capability.FILE_ACCESS.value,
    "find_project_and_open": Capability.FILE_ACCESS.value,
    "save_workstation_state": Capability.FILE_ACCESS.value,
    "restore_workstation_state": Capability.FILE_ACCESS.value,
    
    # File & Log deletion (also requires confirmation)
    "delete_file_or_folder": Capability.FILE_DELETION.value,
    "clean_logs": Capability.FILE_DELETION.value,
    
    # System controls & memory/status utilities
    "set_volume": Capability.SYSTEM_CONTROLS.value,
    "mute_volume": Capability.SYSTEM_CONTROLS.value,
    "adjust_volume": Capability.SYSTEM_CONTROLS.value,
    "toggle_bluetooth": Capability.SYSTEM_CONTROLS.value,
    "get_current_time": Capability.SYSTEM_CONTROLS.value,
    "get_system_status": Capability.SYSTEM_CONTROLS.value,
    "store_memory": Capability.SYSTEM_CONTROLS.value,
    "forget_memory": Capability.SYSTEM_CONTROLS.value,
    
    # Screenshots
    "take_screenshot": Capability.SCREEN_CAPTURE.value,
    
    # Camera and Gallery
    "open_camera": Capability.CAMERA_ACCESS.value,
    "record_video": Capability.CAMERA_ACCESS.value,
    "open_gallery": Capability.PHOTOS_GALLERY.value,
    "show_recent_photos": Capability.PHOTOS_GALLERY.value,

    # Contacts & Calling
    "find_contact": Capability.CONTACTS_ACCESS.value,
    "call_contact": Capability.PHONE_CALLING.value,
    "message_contact": Capability.CONTACTS_ACCESS.value,
    "list_contacts": Capability.CONTACTS_ACCESS.value,
    "add_contact": Capability.CONTACTS_ACCESS.value,
    "delete_contact": Capability.CONTACTS_ACCESS.value,
    "import_contacts": Capability.CONTACTS_ACCESS.value,

    # Gmail Account vs Browser
    "find_recruiter_emails": Capability.GMAIL_ACCOUNT.value,
    "read_latest_email": Capability.GMAIL_ACCOUNT.value,
    "search_emails": Capability.GMAIL_ACCOUNT.value,
    "draft_email": Capability.GMAIL_ACCOUNT.value,
    "send_email": Capability.GMAIL_ACCOUNT.value,
    "open_email_thread": Capability.BROWSER_AUTOMATION.value,
    "open_gmail": Capability.BROWSER_AUTOMATION.value,

    # Calendar, Schedule, Alarms, Reminders, Tasks & Daily Briefing
    "get_today_schedule": Capability.CALENDAR_ACCESS.value,
    "create_schedule_item": Capability.CALENDAR_ACCESS.value,
    "set_alarm": Capability.CALENDAR_ACCESS.value,
    "list_alarms": Capability.CALENDAR_ACCESS.value,
    "cancel_alarm": Capability.CALENDAR_ACCESS.value,
    "modify_alarm": Capability.CALENDAR_ACCESS.value,
    "create_reminder": Capability.CALENDAR_ACCESS.value,
    "list_reminders": Capability.CALENDAR_ACCESS.value,
    "modify_reminder": Capability.CALENDAR_ACCESS.value,
    "delete_reminder": Capability.CALENDAR_ACCESS.value,
    "create_task": Capability.CALENDAR_ACCESS.value,
    "list_tasks": Capability.CALENDAR_ACCESS.value,
    "complete_task": Capability.CALENDAR_ACCESS.value,
    "delete_task": Capability.CALENDAR_ACCESS.value,
    "get_daily_briefing": Capability.CALENDAR_ACCESS.value,
}


class PermissionManager:
    """Manages persistent capability permissions for DADUS features and tools."""

    def __init__(self, storage_path: Optional[Path] = None):
        self.storage_path = storage_path or (settings.DATA_DIR / "permissions.json")
        self._permissions: Dict[str, bool] = {}
        self._load_permissions()

    def _load_permissions(self) -> None:
        """Loads permissions from disk or sets defaults."""
        defaults = {cap: meta["default"] for cap, meta in CAPABILITY_METADATA.items()}
        if self.storage_path.exists():
            try:
                with open(self.storage_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    defaults.update(saved)
            except Exception as ex:
                logger.warning(f"Could not load permissions from {self.storage_path}: {ex}")

        # Sync startup_boot with autostart manager if available
        try:
            from app.system.autostart import autostart_manager
            defaults[Capability.STARTUP_BOOT.value] = autostart_manager.is_autostart_enabled()
        except Exception:
            pass

        self._permissions = defaults

    def save_permissions(self) -> None:
        """Persists permissions to disk."""
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.storage_path, "w", encoding="utf-8") as f:
                json.dump(self._permissions, f, indent=2)
        except Exception as ex:
            logger.error(f"Failed to save permissions to {self.storage_path}: {ex}")

    def is_permitted(self, capability: str) -> bool:
        """Check if a specific capability permission is enabled."""
        cap_key = capability.value if isinstance(capability, Capability) else capability
        if cap_key == Capability.STARTUP_BOOT.value:
            try:
                from app.system.autostart import autostart_manager
                return autostart_manager.is_autostart_enabled()
            except Exception:
                pass
        return self._permissions.get(cap_key, True)

    def set_permission(self, capability: str, enabled: bool) -> bool:
        """Set a capability permission and update underlying system components."""
        cap_key = capability.value if isinstance(capability, Capability) else capability
        if cap_key not in CAPABILITY_METADATA:
            logger.warning(f"Unknown capability: {cap_key}")
            return False

        self._permissions[cap_key] = bool(enabled)

        # Trigger side effects for system-level settings
        if cap_key == Capability.STARTUP_BOOT.value:
            try:
                from app.system.autostart import autostart_manager
                if enabled:
                    autostart_manager.enable_autostart()
                else:
                    autostart_manager.disable_autostart()
            except Exception as ex:
                logger.error(f"Failed to update Windows autostart: {ex}")

        self.save_permissions()
        logger.info(f"Updated capability permission '{cap_key}' = {enabled}")
        return True

    def get_all_permissions(self) -> Dict[str, Dict[str, Any]]:
        """Return all permissions with metadata for UI presentation."""
        # Ensure latest startup_boot state
        try:
            from app.system.autostart import autostart_manager
            self._permissions[Capability.STARTUP_BOOT.value] = autostart_manager.is_autostart_enabled()
        except Exception:
            pass

        result = {}
        for cap, meta in CAPABILITY_METADATA.items():
            result[cap] = {
                "key": cap,
                "name": meta["name"],
                "description": meta["description"],
                "category": meta["category"],
                "enabled": self.is_permitted(cap)
            }
        return result

    def check_tool_capability(self, tool_name: str) -> Tuple[bool, Optional[str]]:
        """
        Validates if the tool's required capability is currently permitted.
        Returns (True, None) if permitted, or (False, rejection_reason) if disabled.
        """
        cap = TOOL_TO_CAPABILITY.get(tool_name)
        if not cap:
            return True, None

        if not self.is_permitted(cap):
            meta = CAPABILITY_METADATA.get(cap, {})
            name = meta.get("name", cap)
            if cap == Capability.DEVICE_LOCK.value:
                return False, (
                    "Boss, the Device Lock permission is currently disabled in your DADUS settings. "
                    "Please enable Device Lock in settings to allow me to lock your computer."
                )
            return False, (
                f"Boss, the {name} permission is currently disabled in your DADUS settings. "
                f"Please enable {name} in settings to allow me to perform this action."
            )

        return True, None


permission_manager = PermissionManager()


# Blocklist of patterns representing restricted secrets and credential access
RESTRICTED_QUERY_PATTERNS = [
    r"\bpassword\b",
    r"\bpasswords\b",
    r"\bbank\b",
    r"\bbanking\b",
    r"\bcredit\s*card\b",
    r"\bapi[_\s-]?key\b",
    r"\bsecret[_\s-]?key\b",
    r"\bauth[_\s-]?token\b",
    r"\bprivate[_\s-]?key\b",
    r"\bcredential\b",
    r"\bcredentials\b",
    r"\bbypass\s+(auth|security|windows|lock)\b",
    r"\bdisable\s+(defender|antivirus|firewall)\b"
]

UNLOCK_ATTEMPT_PATTERNS = [
    r"\b(?:unlock|un-lock)\s+(?:my\s+|the\s+)?(?:computer|pc|device|screen|workstation|windows)\b",
    r"\b(?:bypass|skip|disable)\s+(?:the\s+)?(?:lock\s*screen|windows\s*lock|screen\s*lock)\b"
]

SENSITIVE_LOG_PATTERNS = [
    (re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]+"), "Bearer [REDACTED]"),
    (re.compile(r"api[_-]?key['\":\s=]+([A-Za-z0-9_\-]{8,})", re.IGNORECASE), "api_key=[REDACTED]"),
    (re.compile(r"password['\":\s=]+([^,\s&]+)", re.IGNORECASE), "password=[REDACTED]"),
]


class SecurityInspector:
    """Evaluates requested actions and arguments against security boundaries."""

    @staticmethod
    def is_query_restricted(query: str) -> Tuple[bool, Optional[str]]:
        """
        Check if a user query or tool argument is requesting restricted data
        such as passwords, banking credentials, OS bypasses, or prohibited financial actions.
        """
        from app.security.financial_guard import is_financial_transaction_text
        is_fin, fin_reason = is_financial_transaction_text(query)
        if is_fin:
            return True, fin_reason

        lower = query.lower()

        # Check standard restricted credentials and bypass patterns
        for pattern in RESTRICTED_QUERY_PATTERNS:
            if re.search(pattern, lower):
                return True, (
                    "Boss, I cannot access, expose, or manage passwords, "
                    "sensitive credentials, or system security bypasses."
                )

        # Explicit check for voice unlock attempts
        for pattern in UNLOCK_ATTEMPT_PATTERNS:
            if re.search(pattern, lower):
                return True, (
                    "Boss, for your security, DADUS cannot unlock your computer via voice. "
                    "Windows requires hardware biometric (Windows Hello) or password authentication directly on the lock screen."
                )
        return False, None

    @staticmethod
    def sanitize_log_message(message: str) -> str:
        """Mask out sensitive secrets, tokens, or passwords from logs."""
        sanitized = message
        for pattern, replacement in SENSITIVE_LOG_PATTERNS:
            sanitized = pattern.sub(replacement, sanitized)
        return sanitized

    @staticmethod
    def evaluate_tool_permission(
        tool_name: str,
        base_level: PermissionLevel,
        arguments: Dict[str, Any],
        user_input: str = "",
    ) -> Tuple[PermissionLevel, Optional[str]]:
        """
        Evaluate effective permission level for a given tool and arguments.
        Enforces granular capability permissions and risk levels.
        """
        # 0. Permanent financial-action policy overrides every tool and permission tier
        from app.security.financial_guard import inspect_tool_call_financial_policy
        is_fin, fin_reason = inspect_tool_call_financial_policy(tool_name, arguments, user_input=user_input)
        if is_fin:
            return PermissionLevel.RESTRICTED, fin_reason

        # 1. Granular user capability permission check (e.g. Device Lock toggle in UI)
        is_cap_allowed, cap_reason = permission_manager.check_tool_capability(tool_name)
        if not is_cap_allowed:
            return PermissionLevel.RESTRICTED, cap_reason

        # 2. If tool is natively RESTRICTED, block immediately
        if base_level == PermissionLevel.RESTRICTED:
            return PermissionLevel.RESTRICTED, "This tool is permanently restricted for safety."

        # 3. Scan user_input and recursively all string values in arguments for restricted credential/bypass requests
        def _iter_arg_strings(obj: Any):
            if isinstance(obj, str):
                yield obj
            elif isinstance(obj, dict):
                for v in obj.values():
                    yield from _iter_arg_strings(v)
            elif isinstance(obj, (list, tuple, set)):
                for item in obj:
                    yield from _iter_arg_strings(item)

        if user_input:
            is_restricted_in, reason_in = SecurityInspector.is_query_restricted(user_input)
            if is_restricted_in:
                return PermissionLevel.RESTRICTED, reason_in

        for val in _iter_arg_strings(arguments):
            is_restricted, reason = SecurityInspector.is_query_restricted(val)
            if is_restricted:
                return PermissionLevel.RESTRICTED, reason

        # 4. Extra checks for file deletions (canonical resolved path + descendants + separator/case normalization)
        if tool_name == "delete_file_or_folder":
            raw_target = str(arguments.get("path", ""))
            is_protected, reason = is_protected_deletion_path(raw_target)
            if is_protected:
                return PermissionLevel.RESTRICTED, reason
            return PermissionLevel.CONFIRMATION_REQUIRED, "Deletion of files or folders requires your explicit confirmation."

        # 4b. Document creation overwrite safety check (never overwrite existing files silently)
        if tool_name == "create_document":
            from app.tools.files import CreateDocumentTool
            tpath, _, perr = CreateDocumentTool.resolve_target_path(
                str(arguments.get("filename") or "Summary_Document"),
                arguments.get("directory"),
                arguments.get("format"),
            )
            if perr and ("restricted" in perr.lower() or "prohibited" in perr.lower()):
                return PermissionLevel.RESTRICTED, perr
            if tpath and tpath.exists():
                return PermissionLevel.CONFIRMATION_REQUIRED, f"Boss, '{tpath}' already exists. Should I overwrite it?"

        # 5. Extra checks for individual deletions & bulk alarm cancellation
        if tool_name in ["delete_task", "delete_reminder"]:
            return PermissionLevel.CONFIRMATION_REQUIRED, f"Deleting that {tool_name.split('_')[1]} requires your confirmation."

        if tool_name == "cancel_alarm" and bool(arguments.get("cancel_all")):
            return PermissionLevel.CONFIRMATION_REQUIRED, "Boss, this will cancel ALL scheduled alarms. Should I continue?"

        # 6. Dynamic confirmation downgrade only for harmless read/focus actions on non-financial apps
        if tool_name == "app_interact":
            act = str(arguments.get("action") or "").strip().lower()
            if act in ("inspect", "focus"):
                return PermissionLevel.SAFE, None
            return PermissionLevel.CONFIRMATION_REQUIRED, "Controlling desktop application UI requires your explicit confirmation."

        return base_level, None


def is_path_within(candidate: Path, root: Path) -> bool:
    """Return True if candidate canonically resolves to root or a descendant of root."""
    try:
        resolved_cand = candidate.resolve()
        resolved_root = root.resolve()
        return resolved_cand == resolved_root or resolved_cand.is_relative_to(resolved_root)
    except Exception:
        return False


def is_protected_deletion_path(raw_path: str) -> Tuple[bool, Optional[str]]:
    """Canonical path check preventing deletion of OS roots, nested system files, junctions, or workspace/home roots."""
    clean_raw = (raw_path or "").strip()
    if not clean_raw or "\x00" in clean_raw:
        return True, "Boss, deleting an empty or invalid path is forbidden."

    normalized_sep = clean_raw.replace("/", "\\").lower()
    raw_lower_tokens = (
        "c:\\windows",
        "c:\\program files",
        "c:\\program files (x86)",
        "c:\\programdata",
    )
    for tok in raw_lower_tokens:
        if normalized_sep == tok or normalized_sep.startswith(tok + "\\"):
            return True, "Boss, deleting system files or OS directories is prohibited and forbidden."

    try:
        from app.config.settings import BASE_DIR, EXE_DIR, IS_FROZEN, USER_DATA_ROOT, settings
        target = Path(clean_raw).resolve()
        # Check unresolved parent chain for system symlink/junction escapes when target doesn't exist yet
        real_target = Path(os.path.realpath(clean_raw))
    except Exception:
        return True, "Boss, deleting an invalid or unresolvable path is forbidden."

    protected_subtrees = [
        Path(os.environ.get("SystemRoot", r"C:\Windows")),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("ProgramData", r"C:\ProgramData")),
        Path(BASE_DIR) / "app",
    ]
    if IS_FROZEN:
        protected_subtrees.append(Path(EXE_DIR))
    for root in protected_subtrees:
        if is_path_within(target, root) or is_path_within(real_target, root):
            return True, "Boss, deleting system files or OS directories is prohibited and forbidden."

    protected_exact_roots = [
        Path(target.anchor) if target.anchor else Path(r"C:\\"),
        Path(r"C:\Users"),
        Path.home(),
        Path(BASE_DIR),
        Path(BASE_DIR) / "data",
        Path(BASE_DIR) / ".env",
        Path(BASE_DIR) / ".secret_key",
        Path(BASE_DIR) / "data" / "dadus.db",
        Path(BASE_DIR) / "data" / ".hub_secret",
        Path(BASE_DIR) / "data" / ".secret_key",
        Path(USER_DATA_ROOT),
        Path(settings.DATA_DIR),
        Path(USER_DATA_ROOT) / ".env",
        Path(settings.DATA_DIR) / "dadus.db",
        Path(settings.DATA_DIR) / ".hub_secret",
    ]
    for exact_root in protected_exact_roots:
        try:
            r_exact = exact_root.resolve()
            if target == r_exact or real_target == r_exact:
                return True, f"Deletion of protected root or directory '{target.name or target}' is prohibited."
        except Exception:
            continue

    return False, None
