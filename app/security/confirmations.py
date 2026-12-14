"""Session-scoped, SQLite-backed, thread-safe confirmation manager for sensitive DADUS operations."""
import copy
import json
import time
import secrets
import threading
import logging
from typing import Dict, Any, Optional
from dataclasses import dataclass, field

from app.database.database import get_db_context
from app.database.models import PendingConfirmationRecord

logger = logging.getLogger("DADUS.Confirmations")


@dataclass
class PendingAction:
    """Represents a sensitive tool call awaiting explicit user confirmation within one session."""
    id: str
    tool_name: str
    arguments: Dict[str, Any]
    prompt_message: str
    session_id: str = "default_session"
    device_id: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 60.0)
    status: str = "pending"  # pending, confirmed, rejected, expired, executed, failed
    idempotency_key: Optional[str] = None
    resolved_at: Optional[float] = None


class ConfirmationManager:
    """Persistent, session/device-isolated, one-time confirmation manager surviving restarts."""

    def __init__(self, timeout_seconds: int = 60):
        self.timeout_seconds = timeout_seconds
        self._lock = threading.RLock()
        self._pending_actions: Dict[str, PendingAction] = {}
        self._pending_by_session: Dict[str, str] = {}

    @staticmethod
    def _record_to_action(rec: PendingConfirmationRecord) -> PendingAction:
        try:
            args = json.loads(rec.arguments_json or "{}")
            if not isinstance(args, dict):
                args = {}
        except Exception:
            args = {}
        return PendingAction(
            id=rec.action_id,
            tool_name=rec.tool_name,
            arguments=args,
            prompt_message=rec.prompt_message,
            session_id=rec.session_id,
            device_id=rec.device_id,
            created_at=float(rec.created_at),
            expires_at=float(rec.expires_at),
            status=rec.status,
            idempotency_key=rec.idempotency_key,
            resolved_at=float(rec.resolved_at) if rec.resolved_at is not None else None,
        )

    HOST_OWNER_DEVICE_IDS: tuple = ("host_windows_pc", "host_owner")

    @staticmethod
    def _is_caller_authorized_for_action(
        action: PendingAction,
        session_id: Optional[str],
        device_id: Optional[str],
    ) -> bool:
        if session_id is not None and action.session_id != session_id:
            return False
        if device_id is not None:
            if device_id in ConfirmationManager.HOST_OWNER_DEVICE_IDS:
                # Host workstation identity can authorize host-bound or legacy unscoped host actions,
                # never actions owned by a separate paired/enrolled dev_... device.
                if action.device_id and action.device_id not in ConfirmationManager.HOST_OWNER_DEVICE_IDS:
                    return False
                return True
            return bool(action.device_id and action.device_id == device_id)
        return not action.device_id or action.device_id in ConfirmationManager.HOST_OWNER_DEVICE_IDS

    def request_confirmation(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        prompt_message: str,
        session_id: str = "default_session",
        device_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> PendingAction:
        """Create and persist a session- and device-scoped pending action needing approval."""
        with self._lock:
            self._cleanup_expired_locked()
            sid = session_id or "default_session"
            now = time.time()
            args_copy = copy.deepcopy(arguments or {})
            args_json = json.dumps(args_copy, sort_keys=True, default=str)

            # Idempotent deduplication scoped strictly to session, device, tool, and arguments
            if idempotency_key:
                try:
                    with get_db_context() as db:
                        existing = (
                            db.query(PendingConfirmationRecord)
                            .filter(
                                PendingConfirmationRecord.session_id == sid,
                                PendingConfirmationRecord.device_id == device_id,
                                PendingConfirmationRecord.tool_name == tool_name,
                                PendingConfirmationRecord.arguments_json == args_json,
                                PendingConfirmationRecord.idempotency_key == idempotency_key,
                                PendingConfirmationRecord.status == "pending",
                                PendingConfirmationRecord.expires_at > now,
                            )
                            .first()
                        )
                        if existing:
                            act = self._record_to_action(existing)
                            self._pending_actions[act.id] = act
                            self._pending_by_session[sid] = act.id
                            return copy.deepcopy(act)
                except Exception as ex:
                    logger.debug(f"Idempotent lookup failed: {ex}")

            # Supersede older still-pending actions in this same session so rejected/replaced prompts never resurrect
            for aid, prev_act in list(self._pending_actions.items()):
                if prev_act.session_id == sid and prev_act.status == "pending":
                    prev_act.status = "expired"
            try:
                with get_db_context() as db:
                    db.query(PendingConfirmationRecord).filter(
                        PendingConfirmationRecord.session_id == sid,
                        PendingConfirmationRecord.status == "pending",
                    ).update({"status": "expired"}, synchronize_session=False)
            except Exception:
                pass

            action_id = secrets.token_urlsafe(16)
            expires_at = now + self.timeout_seconds
            action = PendingAction(
                id=action_id,
                tool_name=tool_name,
                arguments=args_copy,
                prompt_message=prompt_message,
                session_id=sid,
                device_id=device_id,
                created_at=now,
                expires_at=expires_at,
                status="pending",
                idempotency_key=idempotency_key,
            )

            try:
                with get_db_context() as db:
                    db.add(PendingConfirmationRecord(
                        action_id=action_id,
                        session_id=sid,
                        device_id=device_id,
                        tool_name=tool_name,
                        arguments_json=args_json,
                        prompt_message=prompt_message,
                        status="pending",
                        idempotency_key=idempotency_key,
                        created_at=now,
                        expires_at=expires_at,
                    ))
            except Exception as ex:
                logger.warning(f"Failed to persist confirmation [{action_id}] to SQLite: {ex}")

            self._pending_actions[action_id] = action
            self._pending_by_session[sid] = action_id
            logger.info(f"Registered confirmation [{action_id}] for tool '{tool_name}' in session [{sid}]")
            return copy.deepcopy(action)

    def get_latest_pending(
        self,
        session_id: Optional[str] = None,
        device_id: Optional[str] = None,
    ) -> Optional[PendingAction]:
        """Return the active pending action for `(session_id, device_id)` (persisted across restarts)."""
        with self._lock:
            self._cleanup_expired_locked()
            now = time.time()
            try:
                with get_db_context() as db:
                    q = db.query(PendingConfirmationRecord).filter(
                        PendingConfirmationRecord.status == "pending",
                        PendingConfirmationRecord.expires_at > now,
                    )
                    if session_id is not None:
                        q = q.filter(PendingConfirmationRecord.session_id == session_id)
                    recs = q.order_by(PendingConfirmationRecord.created_at.desc()).all()
                    for rec in recs:
                        act = self._record_to_action(rec)
                        if self._is_caller_authorized_for_action(act, session_id, device_id):
                            self._pending_actions[act.id] = act
                            self._pending_by_session[act.session_id] = act.id
                            return copy.deepcopy(act)
            except Exception as ex:
                logger.debug(f"DB pending lookup fallback to memory: {ex}")

            if session_id is not None:
                aid = self._pending_by_session.get(session_id)
                if aid and aid in self._pending_actions:
                    action = self._pending_actions[aid]
                    if action.status == "pending" and now <= action.expires_at and self._is_caller_authorized_for_action(action, session_id, device_id):
                        return copy.deepcopy(action)
                return None

            for aid in reversed(list(self._pending_actions.keys())):
                action = self._pending_actions[aid]
                if action.status == "pending" and now <= action.expires_at and self._is_caller_authorized_for_action(action, session_id, device_id):
                    return copy.deepcopy(action)
            return None

    def get_action(
        self,
        action_id: str,
        session_id: Optional[str] = None,
        device_id: Optional[str] = None,
    ) -> Optional[PendingAction]:
        """Retrieve action by ID, enforcing session & device ownership."""
        with self._lock:
            self._cleanup_expired_locked()
            action = self._pending_actions.get(action_id)
            if not action:
                try:
                    with get_db_context() as db:
                        rec = db.query(PendingConfirmationRecord).filter(
                            PendingConfirmationRecord.action_id == action_id
                        ).first()
                        if rec:
                            action = self._record_to_action(rec)
                            self._pending_actions[action.id] = action
                except Exception as ex:
                    logger.debug(f"Failed loading action [{action_id}] from DB: {ex}")
            if not action:
                return None
            if not self._is_caller_authorized_for_action(action, session_id, device_id):
                return None
            return copy.deepcopy(action)

    def resolve_action(
        self,
        action_id: str,
        confirmed: bool,
        session_id: Optional[str] = None,
        device_id: Optional[str] = None,
    ) -> Optional[PendingAction]:
        """Atomically resolve a pending confirmation once, enforcing session, device, expiry, and DB state."""
        with self._lock:
            self._cleanup_expired_locked()
            action = self.get_action(action_id, session_id=session_id, device_id=device_id)
            if not action:
                return None

            if not self._is_caller_authorized_for_action(action, session_id, device_id):
                logger.warning(
                    f"Unauthorized confirmation attempt blocked: action=[{action_id}] "
                    f"caller=({session_id}, {device_id}) owner=({action.session_id}, {action.device_id})"
                )
                return None

            if action.status != "pending":
                return None

            now = time.time()
            if now > action.expires_at:
                self._update_status_locked(action_id, "expired", resolved_at=now)
                return None

            new_status = "confirmed" if confirmed else "rejected"
            # Atomic compare-and-set in SQLite (fail closed on DB errors to guarantee single execution)
            try:
                with get_db_context() as db:
                    updated = (
                        db.query(PendingConfirmationRecord)
                        .filter(
                            PendingConfirmationRecord.action_id == action_id,
                            PendingConfirmationRecord.status == "pending",
                            PendingConfirmationRecord.expires_at >= now,
                        )
                        .update(
                            {"status": new_status, "resolved_at": now},
                            synchronize_session=False,
                        )
                    )
                    db.flush()
                    if updated != 1:
                        rec_exists = db.query(PendingConfirmationRecord).filter(
                            PendingConfirmationRecord.action_id == action_id
                        ).first()
                        if rec_exists is not None:
                            self._pending_actions[action_id] = self._record_to_action(rec_exists)
                        return None
            except Exception as ex:
                logger.error(f"DB atomic confirmation update failed cleanly (fail-closed): {ex}")
                return None

            action.status = new_status
            action.resolved_at = now
            self._pending_actions[action_id] = action
            if self._pending_by_session.get(action.session_id) == action_id:
                self._pending_by_session.pop(action.session_id, None)
            return copy.deepcopy(action)

    def mark_executed(self, action_id: str, success: bool = True) -> None:
        """Record final tool execution status on a consumed confirmation."""
        with self._lock:
            final_status = "executed" if success else "failed"
            self._update_status_locked(action_id, final_status, resolved_at=time.time())

    def has_pending(self, session_id: Optional[str] = None, device_id: Optional[str] = None) -> bool:
        """Check if a valid pending action exists for `(session_id, device_id)`."""
        return self.get_latest_pending(session_id=session_id, device_id=device_id) is not None

    def clear_all(self) -> None:
        """Clear transient & persisted confirmations (used by test teardown)."""
        with self._lock:
            self._pending_actions.clear()
            self._pending_by_session.clear()
            try:
                with get_db_context() as db:
                    db.query(PendingConfirmationRecord).delete()
            except Exception:
                pass

    def _update_status_locked(self, action_id: str, new_status: str, resolved_at: Optional[float] = None) -> None:
        act = self._pending_actions.get(action_id)
        if act:
            act.status = new_status
            if resolved_at is not None:
                act.resolved_at = resolved_at
            if new_status != "pending" and self._pending_by_session.get(act.session_id) == action_id:
                self._pending_by_session.pop(act.session_id, None)
        try:
            with get_db_context() as db:
                upd: Dict[str, Any] = {"status": new_status}
                if resolved_at is not None:
                    upd["resolved_at"] = resolved_at
                db.query(PendingConfirmationRecord).filter(
                    PendingConfirmationRecord.action_id == action_id
                ).update(upd, synchronize_session=False)
        except Exception:
            pass

    def _cleanup_expired_locked(self) -> None:
        """Mark expired pending confirmations and purge old resolved entries."""
        now = time.time()
        for aid, action in list(self._pending_actions.items()):
            if now > action.expires_at and action.status == "pending":
                action.status = "expired"
                if self._pending_by_session.get(action.session_id) == aid:
                    self._pending_by_session.pop(action.session_id, None)
            elif action.status != "pending" and (now - action.created_at) > 600.0:
                self._pending_actions.pop(aid, None)
        try:
            with get_db_context() as db:
                db.query(PendingConfirmationRecord).filter(
                    PendingConfirmationRecord.status == "pending",
                    PendingConfirmationRecord.expires_at < now,
                ).update({"status": "expired"}, synchronize_session=False)
        except Exception:
            pass


confirmation_manager = ConfirmationManager()
