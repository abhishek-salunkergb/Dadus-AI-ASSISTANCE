"""Safe file and log management for DADUS.
Enforces two-phase user confirmation, protects active system logs and SQLite security audit records,
and calculates verified freed disk space.
"""
import os
import time
import logging
from pathlib import Path
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel
from app.config.settings import settings

logger = logging.getLogger("DADUS.LogManager")

class CleanLogsInput(BaseModel):
    retain_days: Optional[int] = Field(default=0, description="Retain logs newer than N days (0 = clean all non-active logs)")

class CleanLogsTool(BaseTool):
    name = "clean_logs"
    description = "Inspects and safely cleans up temporary application log files with explicit user confirmation, strictly protecting database files and security audit logs."
    permission_level = PermissionLevel.CONFIRMATION_REQUIRED
    args_schema = CleanLogsInput

    def execute(self, retain_days: int = 0) -> ToolResult:
        log_dir = Path(settings.LOG_FILE).parent.resolve()
        active_log = Path(settings.LOG_FILE).resolve()

        if not log_dir.exists() or not log_dir.is_dir():
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message="Boss, there are no log files present to clean up.",
                data={"deleted_count": 0, "skipped_count": 0, "failed_count": 0, "freed_kb": 0.0, "verified": True}
            )

        retain = max(0, int(retain_days or 0))
        cutoff_ts = time.time() - (retain * 86400) if retain > 0 else None

        eligible_files: List[Path] = []
        skipped_files: List[str] = []

        for f in log_dir.glob("*"):
            if not f.is_file():
                continue
            resolved = f.resolve()
            # Ensure file is strictly inside log_dir
            if log_dir not in resolved.parents:
                continue
            if f.suffix in [".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".json", ".env"]:
                skipped_files.append(f.name)
                continue
            if resolved == active_log:
                skipped_files.append(f.name)
                continue

            if f.suffix in [".log", ".tmp", ".bak"] or ".log." in f.name:
                if cutoff_ts is not None:
                    try:
                        if f.stat().st_mtime > cutoff_ts:
                            skipped_files.append(f.name)
                            continue
                    except Exception:
                        skipped_files.append(f.name)
                        continue
                eligible_files.append(f)

        deleted_count = 0
        freed_bytes = 0
        failed_files: List[Dict[str, str]] = []

        for f in eligible_files:
            try:
                f_size = f.stat().st_size
                f.unlink(missing_ok=True)
                if f.exists():
                    failed_files.append({"file": f.name, "error": "File still exists after unlink"})
                else:
                    deleted_count += 1
                    freed_bytes += f_size
            except Exception as ex:
                logger.warning(f"Could not delete log file {f.name}: {ex}")
                failed_files.append({"file": f.name, "error": str(ex)})

        freed_kb = freed_bytes / 1024.0
        all_ok = len(failed_files) == 0

        if not all_ok:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=(
                    f"Log cleanup finished with {len(failed_files)} failure(s), Boss. "
                    f"Removed {deleted_count} files ({freed_kb:.1f} KB freed), skipped {len(skipped_files)}."
                ),
                error="PARTIAL_CLEANUP_FAILURE" if deleted_count > 0 else "CLEANUP_FAILED",
                data={
                    "deleted_count": deleted_count,
                    "skipped_count": len(skipped_files),
                    "failed_count": len(failed_files),
                    "failed_files": failed_files,
                    "freed_kb": freed_kb,
                    "verified": False
                }
            )

        logger.info(f"Cleaned up {deleted_count} log files ({freed_kb:.1f} KB freed).")
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=(
                f"Log cleanup complete, Boss. Removed {deleted_count} temporary files "
                f"({freed_kb:.1f} KB freed, {len(skipped_files)} retained/protected)."
            ),
            data={
                "deleted_count": deleted_count,
                "skipped_count": len(skipped_files),
                "failed_count": 0,
                "freed_kb": freed_kb,
                "verified": True
            }
        )
