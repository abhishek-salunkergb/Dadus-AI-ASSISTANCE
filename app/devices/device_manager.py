"""Registry, cryptographic pairing, token lifecycle, and revocation management for DADUS devices."""
from enum import Enum
from typing import Dict, List, Optional, Tuple, Callable, Any
from datetime import datetime, timedelta
from pathlib import Path
import os
import json
import time
import hashlib
import secrets
import threading
import logging
from pydantic import BaseModel, Field

from app.config.settings import settings
from app.database.database import get_db_context
from app.database.models import PairedDevice, PairingCodeRecord, SystemSetting

logger = logging.getLogger("DADUS.Devices")


def apply_restrictive_file_acl(file_path: Path) -> None:
    """Restrict secret file permissions on POSIX (0o600) and Windows (current user NTFS ACL).

    Raises PermissionError if OS-level ACL hardening fails so insecure secret files are never silently ignored.
    """
    try:
        os.chmod(file_path, 0o600)
    except Exception as ex:
        logger.error(f"Failed to set POSIX permissions on {file_path}: {ex}")
        if os.name != "nt":
            raise PermissionError(f"Failed to restrict permissions on {file_path}: {ex}") from ex

    if os.name == "nt":
        import getpass
        import subprocess
        user = os.environ.get("USERNAME") or getpass.getuser()
        if not user:
            msg = f"Cannot determine Windows account to apply restrictive ACL on {file_path}"
            logger.error(msg)
            raise PermissionError(msg)
        CREATE_NO_WINDOW = 0x08000000
        try:
            proc = subprocess.run(
                ["icacls", str(file_path), "/inheritance:r", "/grant:r", f"{user}:F"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as ex:
            logger.error(f"icacls execution failed for {file_path}: {ex}")
            raise PermissionError(f"Failed to apply restrictive Windows ACL on {file_path}: {ex}") from ex

        if proc.returncode != 0:
            err_detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
            logger.error(f"icacls failed for {file_path} (rc={proc.returncode}): {err_detail}")
            raise PermissionError(f"Failed to apply restrictive Windows ACL on {file_path}: {err_detail}")


class DeviceType(str, Enum):
    WINDOWS_DESKTOP = "windows_desktop"
    ANDROID_MOBILE = "android_mobile"
    WEB_CLIENT = "web_client"
    MCP_CLIENT = "mcp_client"


class DeviceCapability(str, Enum):
    AUDIO_PLAYBACK = "audio_playback"
    MICROPHONE = "microphone"
    SCREEN_CAPTURE = "screen_capture"
    LOCAL_APP_EXECUTION = "local_app_execution"
    HARDWARE_MEDIA_KEYS = "hardware_media_keys"
    SYSTEM_NOTIFICATIONS = "system_notifications"


class ConnectedDevice(BaseModel):
    device_id: str
    name: str
    device_type: DeviceType
    role: str = "companion"  # "owner" or "companion"
    capabilities: List[DeviceCapability] = Field(default_factory=list)
    registered_at: datetime = Field(default_factory=datetime.utcnow)
    last_active: datetime = Field(default_factory=datetime.utcnow)
    ip_address: Optional[str] = None
    auth_token: Optional[str] = None
    is_revoked: bool = False
    revoked_at: Optional[datetime] = None
    token_expires_at: Optional[datetime] = None


class PairingAuthError(Exception):
    """Raised when pairing or enrollment authorization fails."""
    def __init__(self, code: str, message: str, status_code: int = 401):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class DeviceManager:
    """Manages active and persistent devices, pairing codes, token rotation, and atomic revocation."""

    DEFAULT_TOKEN_TTL_DAYS = 30
    DEFAULT_PAIRING_TTL_SECONDS = 300
    MAX_PAIRING_ATTEMPTS_PER_MIN = 5
    DESKTOP_OWNER_CAPABILITIES: Tuple[DeviceCapability, ...] = (
        DeviceCapability.AUDIO_PLAYBACK,
        DeviceCapability.MICROPHONE,
        DeviceCapability.SCREEN_CAPTURE,
        DeviceCapability.LOCAL_APP_EXECUTION,
        DeviceCapability.HARDWARE_MEDIA_KEYS,
        DeviceCapability.SYSTEM_NOTIFICATIONS,
    )

    def __init__(self):
        self._lock = threading.RLock()
        self._devices: Dict[str, ConnectedDevice] = {}
        self._pairing_failures: Dict[str, List[float]] = {}
        self._ws_tickets: Dict[str, Dict[str, Any]] = {}
        self._revocation_callbacks: List[Callable[[str], None]] = []
        self._hub_secret_cache: Optional[str] = None

        # Register host Windows workstation entry (metadata only, no auth bypass token)
        self.register_device(ConnectedDevice(
            device_id="host_windows_pc",
            name="Host Windows PC",
            device_type=DeviceType.WINDOWS_DESKTOP,
            role="owner",
            capabilities=list(self.DESKTOP_OWNER_CAPABILITIES),
        ), persist=False)
        self._load_paired_devices_from_db()

    def add_revocation_listener(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            self._revocation_callbacks.append(cb)

    def get_or_create_hub_secret(self) -> str:
        """Load or generate a CSPRNG 32-byte installation secret stored in data/.hub_secret."""
        with self._lock:
            secret_path: Path = settings.DATA_DIR / ".hub_secret"
            if secret_path.exists():
                val = secret_path.read_text(encoding="utf-8").strip()
                if len(val) >= 32:
                    apply_restrictive_file_acl(secret_path)
                    self._hub_secret_cache = val
                    return val
            val = secrets.token_urlsafe(32)
            secret_path.parent.mkdir(parents=True, exist_ok=True)
            secret_path.write_text(val, encoding="utf-8")
            apply_restrictive_file_acl(secret_path)
            self._hub_secret_cache = val
            return val

    def is_valid_hub_secret(self, candidate: Optional[str]) -> bool:
        if not candidate:
            return False
        actual = self.get_or_create_hub_secret()
        return secrets.compare_digest(actual, candidate.strip())

    def _load_paired_devices_from_db(self) -> None:
        """Loads persistently paired devices from SQLite on system startup."""
        try:
            with get_db_context() as db:
                rows = db.query(PairedDevice).all()
                with self._lock:
                    for r in rows:
                        try:
                            caps = [DeviceCapability(c) for c in json.loads(r.capabilities_json or "[]")]
                            dev_type = DeviceType(r.device_type)
                            dev = ConnectedDevice(
                                device_id=r.device_id,
                                name=r.name,
                                device_type=dev_type,
                                role=getattr(r, "role", "companion") or "companion",
                                capabilities=caps,
                                registered_at=r.created_at or datetime.utcnow(),
                                last_active=r.last_active or datetime.utcnow(),
                                ip_address=r.ip_address,
                                auth_token=r.auth_token,
                                is_revoked=bool(getattr(r, "is_revoked", False)),
                                revoked_at=getattr(r, "revoked_at", None),
                                token_expires_at=getattr(r, "token_expires_at", None),
                            )
                            self._devices[dev.device_id] = dev
                        except Exception as ex:
                            logger.debug(f"Could not load paired device [{r.device_id}]: {ex}")
        except Exception as ex:
            logger.debug(f"Device database query skipped: {ex}")

    def reload_from_db(self) -> None:
        """Synchronize in-memory device registry from persistent database."""
        with self._lock:
            host = self._devices.get("host_windows_pc")
            self._devices.clear()
            if host:
                self._devices["host_windows_pc"] = host
        self._load_paired_devices_from_db()

    @staticmethod
    @staticmethod
    def _hash_token(raw_token: str) -> str:
        """Hash a token or pairing secret using SHA-256 before persistence."""
        if raw_token.startswith("sha256:"):
            return raw_token
        return "sha256:" + hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    @staticmethod
    def _digest_raw_token(raw_input: str) -> str:
        """Always hash caller-supplied raw token/code/ticket inputs (never trust pre-hashed 'sha256:' inputs)."""
        return "sha256:" + hashlib.sha256((raw_input or "").encode("utf-8")).hexdigest()

    def register_device(self, device: ConnectedDevice, persist: bool = True) -> ConnectedDevice:
        """Register or update a connected client device with persistent database synchronization."""
        with self._lock:
            device.last_active = datetime.utcnow()
            if device.auth_token and not device.auth_token.startswith("sha256:"):
                device.auth_token = self._hash_token(device.auth_token)
            self._devices[device.device_id] = device

            if persist:
                try:
                    with get_db_context() as db:
                        existing = db.query(PairedDevice).filter(PairedDevice.device_id == device.device_id).first()
                        caps_json = json.dumps([c.value for c in device.capabilities])
                        if existing:
                            if existing.is_revoked and device.auth_token is None and not device.is_revoked:
                                logger.info(f"Preserving revoked status during device sync for [{device.device_id}]")
                                device.is_revoked = True
                                device.revoked_at = existing.revoked_at
                                self._devices[device.device_id] = device
                            else:
                                existing.name = device.name
                                existing.device_type = device.device_type.value
                                existing.role = device.role
                                existing.capabilities_json = caps_json
                                existing.auth_token = device.auth_token
                                existing.ip_address = device.ip_address
                                existing.is_revoked = bool(device.is_revoked)
                                existing.revoked_at = device.revoked_at
                                existing.token_expires_at = device.token_expires_at
                                existing.last_active = device.last_active
                        else:
                            new_dev = PairedDevice(
                                device_id=device.device_id,
                                name=device.name,
                                device_type=device.device_type.value,
                                role=device.role,
                                capabilities_json=caps_json,
                                auth_token=device.auth_token,
                                ip_address=device.ip_address,
                                is_revoked=bool(device.is_revoked),
                                revoked_at=device.revoked_at,
                                token_expires_at=device.token_expires_at,
                                created_at=device.registered_at,
                                last_active=device.last_active
                            )
                            db.add(new_dev)
                        db.flush()
                except Exception as ex:
                    logger.debug(f"Error persisting device [{device.device_id}]: {ex}")

            logger.info(f"Registered device [{device.device_id}]: {device.name} ({device.device_type.value}, role={device.role})")
            return device

    def create_pairing_code(
        self,
        ttl_seconds: int = DEFAULT_PAIRING_TTL_SECONDS,
        role: str = "companion",
        created_by: str = "owner"
    ) -> Dict[str, Any]:
        """Generate a cryptographically random, single-use, time-limited pairing code."""
        safe_role = role if role in ("companion", "owner") else "companion"
        ttl = max(30, min(900, int(ttl_seconds)))
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        raw_code = "".join(secrets.choice(alphabet) for _ in range(8))
        formatted_code = f"{raw_code[:4]}-{raw_code[4:]}"
        code_hash = self._hash_token(raw_code)
        code_id = f"pair_{secrets.token_hex(6)}"
        now = datetime.utcnow()
        expires_at = now + timedelta(seconds=ttl)

        with get_db_context() as db:
            db.add(PairingCodeRecord(
                code_id=code_id,
                code_hash=code_hash,
                role=safe_role,
                created_by=created_by,
                created_at=now,
                expires_at=expires_at,
                consumed=False
            ))
            db.flush()

        logger.info(f"Issued single-use pairing code [{code_id}] (role={safe_role}, ttl={ttl}s)")
        return {
            "code_id": code_id,
            "pairing_code": formatted_code,
            "role": safe_role,
            "expires_at": expires_at.isoformat(),
            "expires_in_seconds": ttl,
        }

    _PAIRING_RATE_SETTING_KEY = "pairing_rate_limits"

    def _load_persisted_rate_limits(self, now: float) -> Dict[str, List[float]]:
        """Load and prune pairing failure timestamps from SQLite for restart persistence."""
        try:
            with get_db_context() as db:
                row = db.query(SystemSetting).filter(SystemSetting.key == self._PAIRING_RATE_SETTING_KEY).first()
                if row and row.value_json:
                    parsed = json.loads(row.value_json)
                    if isinstance(parsed, dict):
                        return {
                            str(k): [float(t) for t in v if isinstance(t, (int, float)) and (now - float(t)) < 60.0]
                            for k, v in parsed.items()
                            if isinstance(v, list)
                        }
        except Exception as ex:
            logger.debug(f"Could not read persisted pairing rate limits: {ex}")
        return {}

    def _save_persisted_rate_limits(self, data: Dict[str, List[float]]) -> None:
        """Persist active pairing failure timestamps to SQLite so lockouts survive restarts."""
        try:
            pruned = {k: v for k, v in data.items() if v}
            payload = json.dumps(pruned)
            with get_db_context() as db:
                row = db.query(SystemSetting).filter(SystemSetting.key == self._PAIRING_RATE_SETTING_KEY).first()
                if row:
                    row.value_json = payload
                else:
                    db.add(SystemSetting(key=self._PAIRING_RATE_SETTING_KEY, value_json=payload, is_encrypted=False))
                db.flush()
        except Exception as ex:
            logger.debug(f"Could not persist pairing rate limits: {ex}")

    def _check_pairing_rate_limit(self, client_key: str) -> None:
        now = time.time()
        with self._lock:
            persisted = self._load_persisted_rate_limits(now)
            in_mem = [t for t in self._pairing_failures.get(client_key, []) if (now - t) < 60.0]
            persisted_list = persisted.get(client_key, [])
            # Use the fuller record in case DB was written by prior instance
            history = persisted_list if len(persisted_list) >= len(in_mem) else in_mem
            self._pairing_failures[client_key] = history
            if len(history) >= self.MAX_PAIRING_ATTEMPTS_PER_MIN:
                raise PairingAuthError("RATE_LIMITED", "Too many failed pairing attempts. Please wait 60 seconds.", status_code=429)

    def _record_pairing_failure(self, client_key: str) -> None:
        now = time.time()
        with self._lock:
            all_limits = self._load_persisted_rate_limits(now)
            mem_hist = [t for t in self._pairing_failures.get(client_key, []) if (now - t) < 60.0]
            db_hist = all_limits.get(client_key, [])
            history = db_hist if len(db_hist) >= len(mem_hist) else mem_hist
            history.append(now)
            self._pairing_failures[client_key] = history
            all_limits[client_key] = history
            self._save_persisted_rate_limits(all_limits)

    def reset_pairing_rate_limits(self) -> None:
        """Clear pairing rate-limit counters in memory and SQLite (intended for test isolation teardown)."""
        with self._lock:
            self._pairing_failures.clear()
            try:
                with get_db_context() as db:
                    db.query(SystemSetting).filter(SystemSetting.key == self._PAIRING_RATE_SETTING_KEY).delete()
            except Exception:
                pass

    def _consume_pairing_code(self, raw_code: str, consumer_device_id: str) -> str:
        """Atomically verify and consume a single-use pairing code. Returns granted role."""
        normalized = (raw_code or "").replace("-", "").replace(" ", "").upper().strip()
        if len(normalized) < 6:
            raise PairingAuthError("INVALID_PAIRING_CODE", "Malformed pairing code.", status_code=401)

        candidate_hash = self._digest_raw_token(normalized)
        now = datetime.utcnow()

        with self._lock:
            with get_db_context() as db:
                rec = db.query(PairingCodeRecord).filter(PairingCodeRecord.code_hash == candidate_hash).first()
                if not rec or not secrets.compare_digest(rec.code_hash, candidate_hash):
                    raise PairingAuthError("INVALID_PAIRING_CODE", "Invalid pairing code.", status_code=401)
                if rec.consumed:
                    raise PairingAuthError("PAIRING_CODE_CONSUMED", "Pairing code has already been used.", status_code=401)
                if rec.expires_at <= now:
                    raise PairingAuthError("PAIRING_CODE_EXPIRED", "Pairing code has expired.", status_code=401)

                # Atomic single-use DB update to prevent concurrent replay
                updated = db.query(PairingCodeRecord).filter(
                    PairingCodeRecord.code_id == rec.code_id,
                    PairingCodeRecord.consumed == False  # noqa: E712
                ).update({
                    "consumed": True,
                    "consumed_at": now,
                    "consumed_by_device_id": consumer_device_id
                }, synchronize_session=False)
                db.flush()
                if updated != 1:
                    raise PairingAuthError("PAIRING_CODE_CONSUMED", "Pairing code was already consumed.", status_code=401)
                return rec.role or "companion"

    def pair_new_device(
        self,
        name: str,
        device_type: DeviceType,
        capabilities: Optional[List[DeviceCapability]] = None,
        ip_address: Optional[str] = None,
        role: str = "companion",
        ttl_days: int = DEFAULT_TOKEN_TTL_DAYS,
    ) -> Tuple[ConnectedDevice, str]:
        """Pairs a new client device and generates a CSPRNG token stored hashed with expiry."""
        raw_token = secrets.token_urlsafe(32)
        dev_id = f"dev_{secrets.token_hex(6)}"
        caps = capabilities or []
        expires_at = datetime.utcnow() + timedelta(days=max(1, ttl_days))
        safe_role = role if role in ("companion", "owner") else "companion"

        dev = ConnectedDevice(
            device_id=dev_id,
            name=name,
            device_type=device_type,
            role=safe_role,
            capabilities=caps,
            auth_token=raw_token,
            ip_address=ip_address,
            is_revoked=False,
            token_expires_at=expires_at,
        )
        self.register_device(dev, persist=True)
        return dev, raw_token

    def auto_enroll_device(
        self,
        name: str,
        device_type: DeviceType,
        capabilities: Optional[List[DeviceCapability]] = None,
        existing_device_id: Optional[str] = None,
        existing_token: Optional[str] = None,
        pairing_code: Optional[str] = None,
        owner_token: Optional[str] = None,
        requested_role: str = "companion",
        ip_address: Optional[str] = None
    ) -> Tuple[ConnectedDevice, str, bool]:
        """
        Authorized device enrollment and verified re-enrollment.
        Requires ONE of:
          1. Valid non-revoked, non-expired (existing_device_id + existing_token)
          2. Valid single-use pairing_code
          3. Valid owner_token (host hub secret)
        Never issues tokens to unauthenticated callers.
        """
        rate_key = ip_address or "unknown"
        self._check_pairing_rate_limit(rate_key)

        with self._lock:
            # 1. Re-enrollment of an already paired, non-revoked device
            if existing_device_id or existing_token:
                if not existing_device_id or not existing_token:
                    self._record_pairing_failure(rate_key)
                    raise PairingAuthError("INVALID_CREDENTIALS", "Both device_id and token are required for re-enrollment.", status_code=401)
                dev = self.get_device(existing_device_id)
                if dev and dev.is_revoked:
                    self._record_pairing_failure(rate_key)
                    raise PairingAuthError("DEVICE_REVOKED", "This device has been revoked and must re-pair with a new pairing code.", status_code=403)
                if self.authenticate_device(existing_device_id, existing_token):
                    dev = self.get_device(existing_device_id)
                    if ip_address:
                        dev.ip_address = ip_address
                    dev.last_active = datetime.utcnow()
                    self.register_device(dev, persist=True)
                    logger.info(f"Verified returning device [{dev.device_id}] '{dev.name}' (capabilities unchanged).")
                    return dev, existing_token, False
                self._record_pairing_failure(rate_key)
                raise PairingAuthError("INVALID_CREDENTIALS", "Invalid or expired device credentials.", status_code=401)

            # 2. Default & allowed capabilities (companions pairing via code cannot self-grant host screen/app exec)
            safe_companion_self_caps = {
                DeviceCapability.AUDIO_PLAYBACK,
                DeviceCapability.MICROPHONE,
                DeviceCapability.HARDWARE_MEDIA_KEYS,
                DeviceCapability.SYSTEM_NOTIFICATIONS,
            }
            caps = capabilities
            if caps is None or len(caps) == 0:
                if device_type == DeviceType.ANDROID_MOBILE:
                    caps = [
                        DeviceCapability.AUDIO_PLAYBACK,
                        DeviceCapability.MICROPHONE,
                        DeviceCapability.HARDWARE_MEDIA_KEYS,
                        DeviceCapability.SYSTEM_NOTIFICATIONS,
                    ]
                else:
                    caps = [DeviceCapability.AUDIO_PLAYBACK, DeviceCapability.SYSTEM_NOTIFICATIONS]
            elif not owner_token:
                caps = [c for c in caps if c in safe_companion_self_caps]
                if not caps:
                    caps = [DeviceCapability.AUDIO_PLAYBACK, DeviceCapability.SYSTEM_NOTIFICATIONS]

            # 3. Owner token authorization (only path that can grant "owner" role directly)
            if owner_token:
                if not self.is_valid_hub_secret(owner_token):
                    self._record_pairing_failure(rate_key)
                    raise PairingAuthError("INVALID_OWNER_TOKEN", "Invalid owner authorization token.", status_code=401)
                role_to_grant = "owner" if requested_role == "owner" else "companion"
                if role_to_grant == "owner" and device_type in (DeviceType.WEB_CLIENT, DeviceType.WINDOWS_DESKTOP):
                    # Authenticated local desktop/Web UI owners receive full desktop host capabilities
                    # regardless of partial client hints; companion/mobile roles remain capability-scoped.
                    caps = list(self.DESKTOP_OWNER_CAPABILITIES)
                dev, token = self.pair_new_device(
                    name=name,
                    device_type=device_type,
                    capabilities=caps,
                    ip_address=ip_address,
                    role=role_to_grant
                )
                return dev, token, True

            # 4. Single-use pairing code authorization
            if pairing_code:
                dev_id_preview = f"dev_{secrets.token_hex(6)}"
                try:
                    granted_role = self._consume_pairing_code(pairing_code, consumer_device_id=dev_id_preview)
                except PairingAuthError:
                    self._record_pairing_failure(rate_key)
                    raise
                raw_token = secrets.token_urlsafe(32)
                dev = ConnectedDevice(
                    device_id=dev_id_preview,
                    name=name,
                    device_type=device_type,
                    role=granted_role,
                    capabilities=caps,
                    auth_token=raw_token,
                    ip_address=ip_address,
                    is_revoked=False,
                    token_expires_at=datetime.utcnow() + timedelta(days=self.DEFAULT_TOKEN_TTL_DAYS),
                )
                self.register_device(dev, persist=True)
                return dev, raw_token, True

            self._record_pairing_failure(rate_key)
            raise PairingAuthError(
                "PAIRING_AUTH_REQUIRED",
                "Device enrollment requires a valid pairing_code, owner_token, or active device credentials.",
                status_code=401
            )

    def revoke_device(self, device_id: str) -> Tuple[bool, str]:
        """Persistently and atomically revoke a device and invalidate its authentication token."""
        if device_id == "host_windows_pc":
            return False, "Cannot revoke the local host workstation identity."

        callbacks: List[Callable[[str], None]] = []
        with self._lock:
            dev = self._devices.get(device_id)
            now = datetime.utcnow()
            if dev:
                if dev.is_revoked:
                    return True, "already_revoked"
                dev.is_revoked = True
                dev.revoked_at = now
                dev.auth_token = None

            found_in_db = False
            try:
                with get_db_context() as db:
                    row = db.query(PairedDevice).filter(PairedDevice.device_id == device_id).first()
                    if row:
                        found_in_db = True
                        if row.is_revoked and not dev:
                            return True, "already_revoked"
                        row.is_revoked = True
                        row.revoked_at = now
                        row.auth_token = None
                        db.flush()
            except Exception as ex:
                logger.error(f"Database error revoking device [{device_id}]: {ex}")
                return False, f"Database error: {ex}"

            if not dev and not found_in_db:
                return False, "not_found"

            callbacks = list(self._revocation_callbacks)

        for cb in callbacks:
            try:
                cb(device_id)
            except Exception as ex:
                logger.debug(f"Revocation callback error for [{device_id}]: {ex}")

        logger.warning(f"Revoked device [{device_id}] and invalidated authentication token.")
        return True, "revoked"

    def rotate_device_token(self, device_id: str, ttl_days: int = DEFAULT_TOKEN_TTL_DAYS) -> Optional[str]:
        """Issue a fresh token for an active device, immediately invalidating the previous token."""
        with self._lock:
            dev = self.get_device(device_id)
            if not dev or dev.is_revoked:
                return None
            new_raw = secrets.token_urlsafe(32)
            dev.auth_token = new_raw
            dev.token_expires_at = datetime.utcnow() + timedelta(days=max(1, ttl_days))
            self.register_device(dev, persist=True)
            logger.info(f"Rotated authentication token for device [{device_id}].")
            return new_raw

    def _is_device_active_and_valid(self, dev: ConnectedDevice) -> bool:
        if dev.is_revoked or not dev.auth_token:
            return False
        if dev.token_expires_at and dev.token_expires_at <= datetime.utcnow():
            return False
        return True

    def authenticate_device(self, device_id: str, auth_token: str) -> bool:
        """Validate incoming token against stored SHA-256 digest, revocation state, and expiry."""
        if not device_id or not auth_token:
            return False
        with self._lock:
            dev = self.get_device(device_id)
            if not dev or not self._is_device_active_and_valid(dev):
                return False
            stored = dev.auth_token
            candidate = self._digest_raw_token(auth_token) if stored.startswith("sha256:") else auth_token
            if secrets.compare_digest(stored, candidate):
                dev.last_active = datetime.utcnow()
                return True
            return False

    def authenticate_token(self, auth_token: str) -> Optional[ConnectedDevice]:
        """Validate a Bearer token across all non-revoked, non-expired devices."""
        if not auth_token:
            return None
        with self._lock:
            for dev in list(self._devices.values()):
                if self._is_device_active_and_valid(dev):
                    stored = dev.auth_token
                    candidate = self._digest_raw_token(auth_token) if stored.startswith("sha256:") else auth_token
                    if secrets.compare_digest(stored, candidate):
                        dev.last_active = datetime.utcnow()
                        return dev
        return None

    def authenticate_bearer(self, auth_token: str, device_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Authenticate an incoming Bearer token as either the Host Owner secret
        or an active PairedDevice. Returns principal dict or None.
        """
        if not auth_token:
            return None

        # 1. Host Owner internal/admin token
        if self.is_valid_hub_secret(auth_token):
            return {"principal_type": "owner", "role": "owner", "device_id": "host_windows_pc"}

        # 2. Paired device token (never trust spoofed device_id without matching its token!)
        if device_id:
            if self.authenticate_device(device_id, auth_token):
                dev = self.get_device(device_id)
                return {"principal_type": "device", "role": dev.role if dev else "companion", "device_id": device_id}
            return None

        dev = self.authenticate_token(auth_token)
        if dev:
            return {"principal_type": "device", "role": dev.role, "device_id": dev.device_id}
        return None

    def issue_ws_ticket(self, principal: Dict[str, Any], ttl_seconds: int = 30) -> Dict[str, Any]:
        """Issue a short-lived, single-use, device-bound WebSocket connection ticket (hashed at rest)."""
        raw_ticket = secrets.token_urlsafe(24)
        digest = self._hash_token(raw_ticket)
        ttl = max(5, min(int(ttl_seconds), 120))
        now = time.monotonic()

        with self._lock:
            # Purge expired tickets
            expired = [k for k, v in self._ws_tickets.items() if v["expires_mono"] <= now]
            for k in expired:
                self._ws_tickets.pop(k, None)

            self._ws_tickets[digest] = {
                "device_id": principal.get("device_id") or "host_owner",
                "role": principal.get("role") or "companion",
                "principal_type": principal.get("principal_type") or "device",
                "expires_mono": now + ttl,
            }

        return {
            "ticket": raw_ticket,
            "expires_in_seconds": ttl,
            "device_id": principal.get("device_id") or "host_owner",
        }

    def consume_ws_ticket(self, raw_ticket: Optional[str], expected_device_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Atomically verify and consume a single-use WebSocket ticket; rejects replay, expiry, and revoked devices."""
        if not raw_ticket or not raw_ticket.strip():
            return None
        digest = self._digest_raw_token(raw_ticket.strip())
        now = time.monotonic()

        with self._lock:
            meta = self._ws_tickets.pop(digest, None)
            if not meta:
                return None
            if meta["expires_mono"] <= now:
                return None
            bound_device_id = meta.get("device_id")
            if expected_device_id and bound_device_id and expected_device_id != bound_device_id:
                return None
            if bound_device_id and bound_device_id != "host_owner":
                dev = self._devices.get(bound_device_id)
                if not dev or not self._is_device_active_and_valid(dev):
                    return None
            return {
                "principal_type": meta.get("principal_type", "device"),
                "role": meta.get("role", "companion"),
                "device_id": bound_device_id,
            }

    def get_device(self, device_id: str) -> Optional[ConnectedDevice]:
        with self._lock:
            return self._devices.get(device_id)

    def list_devices(self, include_revoked: bool = False) -> List[ConnectedDevice]:
        with self._lock:
            if include_revoked:
                return list(self._devices.values())
            return [d for d in self._devices.values() if not d.is_revoked]

    def update_activity(self, device_id: str) -> None:
        with self._lock:
            if device_id in self._devices and not self._devices[device_id].is_revoked:
                self._devices[device_id].last_active = datetime.utcnow()

    def set_device_capabilities(self, device_id: str, capabilities: List[DeviceCapability]) -> Optional[ConnectedDevice]:
        """Update paired device capabilities (strictly reserved for owner authorization)."""
        with self._lock:
            dev = self.get_device(device_id)
            if not dev or dev.is_revoked:
                return None
            dev.capabilities = list(dict.fromkeys(capabilities))
            self.register_device(dev, persist=True)
            logger.info(f"Updated capabilities for [{device_id}]: {[c.value for c in dev.capabilities]}")
            return dev

    def can_device_execute_tool(self, device_id: Optional[str], tool_name: str) -> bool:
        """Check if target device exists, is active/non-revoked, holds owner role if required, and possesses capability."""
        if not device_id or device_id in ("host_windows_pc", "host_owner"):
            return True

        dev = self.get_device(device_id)
        if not dev or not self._is_device_active_and_valid(dev):
            logger.warning(f"Device capability check failed: Unregistered, expired, or revoked device [{device_id}] attempted '{tool_name}'")
            return False

        # Sensitive desktop, destructive, and administrative operations are owner-only
        owner_only_tools = {
            "clean_logs",
            "lock_device",
            "toggle_bluetooth",
            "save_workstation_state",
            "restore_workstation_state",
            "open_folder",
            "find_project_and_open",
            "open_project_github",
            "delete_file_or_folder",
            "search_files",
            "read_document",
            "create_document",
            "close_app",
            "app_interact",
            "inspect_app",
            "delete_task",
            "delete_reminder",
            "cancel_alarm",
            "delete_contact",
            "import_contacts",
            "forget_memory",
            "open_camera",
            "record_video",
            "open_gallery",
            "show_recent_photos",
        }
        if tool_name in owner_only_tools and dev.role != "owner":
            logger.warning(f"Role check failed: Companion device [{device_id}] attempted owner-only tool '{tool_name}'")
            return False

        desktop_only_tools = {
            "take_screenshot": DeviceCapability.SCREEN_CAPTURE,
            "open_app": DeviceCapability.LOCAL_APP_EXECUTION,
            "close_app": DeviceCapability.LOCAL_APP_EXECUTION,
            "pause_music": DeviceCapability.HARDWARE_MEDIA_KEYS,
            "resume_music": DeviceCapability.HARDWARE_MEDIA_KEYS,
            "skip_music_track": DeviceCapability.HARDWARE_MEDIA_KEYS,
            "set_volume": DeviceCapability.AUDIO_PLAYBACK,
            "adjust_volume": DeviceCapability.AUDIO_PLAYBACK,
            "mute_volume": DeviceCapability.AUDIO_PLAYBACK,
        }

        if tool_name in desktop_only_tools:
            required_cap = desktop_only_tools[tool_name]
            if required_cap not in dev.capabilities:
                logger.warning(f"Device capability check failed: [{device_id}] lacks '{required_cap.value}' for '{tool_name}'")
                return False
            return True

        # Explicit narrow allowlist for companion devices (deny unknown/unlisted tools by default)
        companion_allowed_tools = {
            "get_current_time",
            "get_system_status",
            "list_tasks",
            "create_task",
            "complete_task",
            "get_daily_briefing",
            "get_today_schedule",
            "create_schedule_item",
            "create_reminder",
            "modify_reminder",
            "list_reminders",
            "set_alarm",
            "modify_alarm",
            "list_alarms",
            "store_memory",
            "list_contacts",
            "find_contact",
            "add_contact",
            "call_contact",
            "message_contact",
            "list_installed_apps",
            "discover_capabilities",
            "search_app_entities",
            "search_web",
            "search_youtube",
            "play_music",
            "read_latest_email",
            "search_emails",
            "find_recruiter_emails",
            "draft_email",
            "send_email",
            "open_email_thread",
            "open_gmail",
        }
        if dev.role != "owner" and tool_name not in companion_allowed_tools:
            logger.warning(f"Companion allowlist denied unlisted tool '{tool_name}' for [{device_id}]")
            return False

        return True


device_manager = DeviceManager()
