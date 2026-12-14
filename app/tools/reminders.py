"""Reminder creation, modification, deletion, and listing tools backed by SQLite."""
from datetime import datetime, timedelta
import re
import logging
from typing import Optional
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.tools.alarms import parse_natural_alarm_time
from app.security.permissions import PermissionLevel
from app.database.database import get_db_context
from app.database.models import Reminder

logger = logging.getLogger("DADUS.Reminders")


def parse_natural_time(time_str: str) -> datetime:
    """Strictly parse natural or ISO time expressions into a concrete datetime.

    Raises ValueError instead of fabricating a silent default when time_str is missing or invalid.
    """
    if not time_str or not time_str.strip():
        raise ValueError("Time expression cannot be empty.")

    target_dt, err_msg = parse_natural_alarm_time(time_str)
    if target_dt is not None:
        return target_dt

    try:
        return datetime.fromisoformat(time_str.strip())
    except Exception:
        raise ValueError(err_msg or f"Could not parse time '{time_str}'.")


def _wake_reminder_daemon() -> None:
    try:
        from app.productivity.reminder_daemon import reminder_daemon
        reminder_daemon.notify_change()
    except Exception:
        pass


# ==========================================
# Tool: create_reminder
# ==========================================
class CreateReminderInput(BaseModel):
    title: str = Field(default="", description="Exact task or action description to remind the user about whenever mentioned (e.g. 'follow up with HR' or 'study Python'). Leave empty only if omitted by user.")
    time: str = Field(default="", description="Specific date/time for the reminder, e.g. '7 PM', 'tomorrow at 9 AM', 'in 15 minutes', 'every day at 8 AM'.")
    recurrence: Optional[str] = Field(default="none", description="Recurrence: 'none', 'daily', 'weekly'")


class CreateReminderTool(BaseTool):
    name = "create_reminder"
    description = "Creates a persistent reminder or recurring reminder for a specific time."
    permission_level = PermissionLevel.SAFE
    args_schema = CreateReminderInput

    def execute(self, title: str = "", time: str = "", recurrence: Optional[str] = "none") -> ToolResult:
        clean_title = (title or "").strip()
        clean_time_arg = (time or "").strip()

        if not clean_title:
            prompt = (
                f"Boss, what should I remind you about for {clean_time_arg}?"
                if clean_time_arg
                else "Boss, what should I remind you about?"
            )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.ACCEPTED,
                message=prompt,
                needs_clarification=True,
                clarification_type="reminder_title",
                options=[],
                follow_up_tool=self.name,
            )

        if not clean_time_arg or clean_time_arg.lower() in ("tomorrow", "today", "later", "tonight"):
            time_hint = f" {clean_time_arg}" if clean_time_arg else ""
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.ACCEPTED,
                message=f"Boss, what time{time_hint} should I set the reminder '{clean_title}' for?",
                needs_clarification=True,
                clarification_type="reminder_time",
                options=[],
                follow_up_tool=self.name,
            )

        try:
            time_lower = clean_time_arg.lower()
            rec = recurrence or "none"
            if "every day" in time_lower or "daily" in time_lower or "everyday" in time_lower:
                rec = "daily"
                time_clean = re.sub(r"\b(every\s*day|daily|everyday)\b", "", clean_time_arg, flags=re.IGNORECASE).strip()
            elif "every week" in time_lower or "weekly" in time_lower:
                rec = "weekly"
                time_clean = re.sub(r"\b(every\s*week|weekly)\b", "", clean_time_arg, flags=re.IGNORECASE).strip()
            else:
                time_clean = clean_time_arg

            target_dt = parse_natural_time(time_clean)
            with get_db_context() as db:
                reminder = Reminder(
                    title=clean_title,
                    target_time=target_dt,
                    status="pending",
                    recurrence=rec,
                )
                db.add(reminder)
                db.flush()
                rem_id = reminder.id

            _wake_reminder_daemon()

            time_formatted = target_dt.strftime("%I:%M %p").lstrip("0")
            if rec == "daily":
                msg = f"I've set a daily reminder to '{clean_title}' every day at {time_formatted}, boss."
            elif rec == "weekly":
                msg = f"I've set a weekly reminder to '{clean_title}' at {time_formatted}, boss."
            else:
                full_dt = target_dt.strftime("%I:%M %p on %A, %B %d").lstrip("0")
                msg = f"I've set a reminder to '{clean_title}' for {full_dt}, boss."

            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=msg,
                data={
                    "id": rem_id,
                    "title": clean_title,
                    "target_time": target_dt.isoformat(),
                    "recurrence": rec,
                },
            )
        except ValueError as val_ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=str(val_ex),
                error="INVALID_TIME",
            )
        except Exception as ex:
            logger.error(f"Failed to create reminder: {ex}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, I couldn't save that reminder.",
                error=str(ex),
            )


# ==========================================
# Tool: modify_reminder
# ==========================================
class ModifyReminderInput(BaseModel):
    new_time: Optional[str] = Field(default=None, description="Updated time expression, e.g. '10 AM', 'tomorrow at 9 AM'")
    new_title: Optional[str] = Field(default=None, description="Optional updated reminder title")
    reminder_id_or_title: Optional[str] = Field(default=None, description="ID or title of the reminder to modify; defaults to latest pending reminder")


class ModifyReminderTool(BaseTool):
    name = "modify_reminder"
    description = "Modifies an existing pending reminder's time or title."
    permission_level = PermissionLevel.SAFE
    args_schema = ModifyReminderInput

    def execute(
        self,
        new_time: Optional[str] = None,
        new_title: Optional[str] = None,
        reminder_id_or_title: Optional[str] = None,
    ) -> ToolResult:
        if not new_time and not new_title:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, please tell me what time or title you want to change the reminder to.",
                error="MISSING_UPDATE_FIELDS",
            )

        updated_dt: Optional[datetime] = None
        if new_time:
            try:
                updated_dt = parse_natural_time(new_time)
            except ValueError as val_ex:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=str(val_ex),
                    error="INVALID_TIME",
                )

        with get_db_context() as db:
            target_rem: Optional[Reminder] = None
            query = db.query(Reminder).filter(Reminder.status == "pending")
            if reminder_id_or_title and str(reminder_id_or_title).strip():
                key = str(reminder_id_or_title).strip()
                if key.isdigit():
                    target_rem = query.filter(Reminder.id == int(key)).first()
                if not target_rem:
                    cands = query.order_by(Reminder.id.desc()).all()
                    exact = [c for c in cands if c.title.strip().lower() == key.lower()]
                    matches = exact or [c for c in cands if key.lower() in c.title.lower()]
                    if len(matches) > 1:
                        opts = [f"{c.id}: {c.title}" for c in matches[:6]]
                        return ToolResult(
                            tool_name=self.name,
                            success=False,
                            execution_status=ExecutionStatus.ACCEPTED,
                            message=f"Boss, multiple pending reminders match '{key}'. Which one should I modify? {', '.join(opts)}",
                            needs_clarification=True,
                            clarification_type="reminder_choice",
                            options=opts,
                        )
                    target_rem = matches[0] if matches else None
            else:
                pending_list = query.order_by(Reminder.id.desc()).all()
                if len(pending_list) > 1:
                    opts = [f"{c.id}: {c.title}" for c in pending_list[:6]]
                    return ToolResult(
                        tool_name=self.name,
                        success=False,
                        execution_status=ExecutionStatus.ACCEPTED,
                        message=f"Boss, you have multiple pending reminders. Which one should I modify? {', '.join(opts)}",
                        needs_clarification=True,
                        clarification_type="reminder_choice",
                        options=opts,
                    )
                target_rem = pending_list[0] if pending_list else None

            if not target_rem:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message="Boss, I couldn't find a matching pending reminder to update.",
                    error="REMINDER_NOT_FOUND",
                )

            if new_title and new_title.strip():
                target_rem.title = new_title.strip()
            if updated_dt is not None:
                # Preserve date of the existing reminder unless the new time explicitly specifies a day or moves earlier than now
                if "tomorrow" not in (new_time or "").lower() and "in " not in (new_time or "").lower():
                    cand_dt = target_rem.target_time.replace(
                        hour=updated_dt.hour,
                        minute=updated_dt.minute,
                        second=0,
                        microsecond=0,
                    )
                    if cand_dt > datetime.now():
                        updated_dt = cand_dt
                target_rem.target_time = updated_dt

            db.flush()
            rem_dict = target_rem.to_dict()

        _wake_reminder_daemon()

        time_label = rem_dict["target_time"]
        try:
            dt_obj = datetime.fromisoformat(time_label)
            time_label = dt_obj.strftime("%I:%M %p on %A, %B %d").lstrip("0")
        except Exception:
            pass

        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Updated your reminder '{rem_dict['title']}' to {time_label}, boss.",
            data=rem_dict,
        )


# ==========================================
# Tool: delete_reminder
# ==========================================
class DeleteReminderInput(BaseModel):
    reminder_id_or_title: str = Field(description="ID or title of the reminder to delete")


class DeleteReminderTool(BaseTool):
    name = "delete_reminder"
    description = "Deletes an existing reminder by ID or title."
    permission_level = PermissionLevel.CONFIRMATION_REQUIRED
    args_schema = DeleteReminderInput

    def execute(self, reminder_id_or_title: str) -> ToolResult:
        key = (reminder_id_or_title or "").strip()
        if not key:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, please tell me which reminder to delete.",
                error="MISSING_IDENTIFIER",
            )

        with get_db_context() as db:
            target: Optional[Reminder] = None
            if key.isdigit():
                target = db.query(Reminder).filter(Reminder.id == int(key)).first()
            if not target:
                cands = db.query(Reminder).order_by(Reminder.id.desc()).all()
                exact = [c for c in cands if c.title.strip().lower() == key.lower()]
                matches = exact or [c for c in cands if key.lower() in c.title.lower()]
                if len(matches) > 1:
                    opts = [f"{c.id}: {c.title}" for c in matches[:6]]
                    return ToolResult(
                        tool_name=self.name,
                        success=False,
                        execution_status=ExecutionStatus.ACCEPTED,
                        message=f"Boss, multiple reminders match '{key}'. Which one should I delete? {', '.join(opts)}",
                        needs_clarification=True,
                        clarification_type="reminder_choice",
                        options=opts,
                    )
                target = matches[0] if matches else None
            if not target:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I couldn't find any reminder matching '{key}'.",
                    error="REMINDER_NOT_FOUND",
                )
            title = target.title
            rem_id = target.id
            db.delete(target)
            db.flush()
            still_there = db.query(Reminder).filter(Reminder.id == rem_id).first()
            if still_there is not None:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, failed to verify deletion of reminder '{title}'.",
                    error="DELETE_VERIFICATION_FAILED",
                )

        _wake_reminder_daemon()
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Deleted reminder '{title}', boss.",
            data={"id": rem_id, "title": title},
        )


# ==========================================
# Tool: list_reminders
# ==========================================
class ListRemindersInput(BaseModel):
    status: Optional[str] = Field(default="pending", description="Filter by status: 'pending', 'completed', 'all'")


class ListRemindersTool(BaseTool):
    name = "list_reminders"
    description = "Lists user reminders."
    permission_level = PermissionLevel.SAFE
    args_schema = ListRemindersInput

    def execute(self, status: Optional[str] = "pending") -> ToolResult:
        with get_db_context() as db:
            query = db.query(Reminder)
            if status and status != "all":
                query = query.filter(Reminder.status == status)
            reminders = query.order_by(Reminder.target_time.asc()).all()

            if not reminders:
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.VERIFIED,
                    message="Boss, you have no pending reminders.",
                    data={"reminders": []},
                )

            lines = []
            for r in reminders:
                t_str = r.target_time.strftime("%I:%M %p (%b %d)").lstrip("0")
                lines.append(f"• {r.title} at {t_str}")

            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message="Here are your reminders, boss:\n" + "\n".join(lines),
                data={"reminders": [r.to_dict() for r in reminders]},
            )
