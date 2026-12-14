"""Media playback controls and relative volume adjustments for Windows."""
import sys
import ctypes
import logging
from typing import Optional, Tuple
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel
from app.tools.system import SetVolumeTool

logger = logging.getLogger("DADUS.Media")

# Windows Virtual Key Codes for Media
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002


def _send_media_key(vk_code: int) -> Tuple[bool, Optional[str]]:
    """Send Windows keybd_event for hardware media control. Returns (success, error)."""
    if sys.platform != "win32":
        return False, "UNSUPPORTED_PLATFORM"
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
        return True, None
    except Exception as ex:
        logger.error(f"Failed to send media key {vk_code}: {ex}")
        return False, str(ex)

def is_system_audio_rendering() -> bool:
    """Check if any application is actively rendering audio on Windows Core Audio."""
    try:
        from pycaw.pycaw import AudioUtilities
        sessions = AudioUtilities.GetAllSessions()
        for session in sessions:
            if session.Process:
                pname = session.Process.name().lower()
                if pname not in ["python.exe", "pythonw.exe"]:
                    # State 1 = AudioSessionStateActive
                    if getattr(session, "State", 0) == 1:
                        return True
        return False
    except Exception:
        return False

# ==========================================
# Tool: pause_music
# ==========================================
class PauseMusicInput(BaseModel):
    pass

class PauseMusicTool(BaseTool):
    name = "pause_music"
    description = "Pauses active media playback on Windows (Spotify, YouTube, browser)."
    permission_level = PermissionLevel.SAFE
    args_schema = PauseMusicInput

    def execute(self) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message="Boss, media key controls are not supported on this platform.",
                error="UNSUPPORTED_PLATFORM"
            )
        was_playing = is_system_audio_rendering()
        ok, err = _send_media_key(VK_MEDIA_PLAY_PAUSE)
        if not ok:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, failed to dispatch pause media key ({err}).",
                error=err
            )
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.EXECUTED,
            message="Paused playback, boss." if was_playing else "Dispatched pause media key, boss (no active audio session detected).",
            data={"audio_session_detected": was_playing, "verified": False}
        )

# ==========================================
# Tool: resume_music
# ==========================================
class ResumeMusicInput(BaseModel):
    pass

class ResumeMusicTool(BaseTool):
    name = "resume_music"
    description = "Resumes paused media playback on Windows."
    permission_level = PermissionLevel.SAFE
    args_schema = ResumeMusicInput

    def execute(self) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message="Boss, media key controls are not supported on this platform.",
                error="UNSUPPORTED_PLATFORM"
            )
        ok, err = _send_media_key(VK_MEDIA_PLAY_PAUSE)
        if not ok:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, failed to dispatch resume media key ({err}).",
                error=err
            )
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.EXECUTED,
            message="Resumed playback, boss.",
            data={"verified": False}
        )

# ==========================================
# Tool: skip_music_track
# ==========================================
class SkipTrackInput(BaseModel):
    pass

class SkipMusicTrackTool(BaseTool):
    name = "skip_music_track"
    description = "Skips to the next media track on Windows."
    permission_level = PermissionLevel.SAFE
    args_schema = SkipTrackInput

    def execute(self) -> ToolResult:
        if sys.platform != "win32":
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message="Boss, media key controls are not supported on this platform.",
                error="UNSUPPORTED_PLATFORM"
            )
        was_playing = is_system_audio_rendering()
        ok, err = _send_media_key(VK_MEDIA_NEXT_TRACK)
        if not ok:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, failed to dispatch next-track media key ({err}).",
                error=err
            )
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.EXECUTED,
            message="Skipped to next song, boss.",
            data={"audio_session_detected": was_playing, "verified": False}
        )

# ==========================================
# Tool: adjust_volume
# ==========================================
class AdjustVolumeInput(BaseModel):
    delta: int = Field(description="Amount to adjust volume by, e.g. -10 for slightly lower, +15 for louder", default=-10)
    direction: Optional[str] = Field(default=None, description="'up', 'down', 'higher', 'lower'")

class AdjustVolumeTool(BaseTool):
    name = "adjust_volume"
    description = "Adjusts system volume relatively (e.g. slightly lower, louder, softer)."
    permission_level = PermissionLevel.SAFE
    args_schema = AdjustVolumeInput

    def execute(self, delta: int = -10, direction: Optional[str] = None) -> ToolResult:
        try:
            from pycaw.pycaw import AudioUtilities
            speakers = AudioUtilities.GetSpeakers()
            if not speakers or not speakers.EndpointVolume:
                raise RuntimeError("No audio endpoint")

            current_scalar = speakers.EndpointVolume.GetMasterVolumeLevelScalar()
            current_pct = int(round(current_scalar * 100))

            change = delta
            if direction in ["down", "lower", "softer"] and change > 0:
                change = -change
            elif direction in ["up", "higher", "louder"] and change < 0:
                change = abs(change)

            new_level = max(0, min(100, current_pct + change))
            speakers.EndpointVolume.SetMasterVolumeLevelScalar(new_level / 100.0, None)
            actual_scalar = speakers.EndpointVolume.GetMasterVolumeLevelScalar()
            action_desc = "lowered" if change < 0 else "increased"

            if isinstance(actual_scalar, (int, float)):
                actual_pct = int(round(actual_scalar * 100))
                if abs(actual_pct - new_level) > 2:
                    return ToolResult(
                        tool_name=self.name,
                        success=False,
                        execution_status=ExecutionStatus.FAILED,
                        message=f"Boss, I attempted to adjust volume to {new_level}%, but the system reported {actual_pct}%.",
                        error="VOLUME_MISMATCH",
                        data={"old_level": current_pct, "requested_level": new_level, "new_level": actual_pct, "change": change, "verified": False}
                    )
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.VERIFIED,
                    message=f"Volume {action_desc} to {actual_pct} percent, boss.",
                    data={"old_level": current_pct, "new_level": actual_pct, "requested_level": new_level, "change": change, "verified": True}
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.UNKNOWN,
                message=f"Requested volume {action_desc} to {new_level} percent, but could not verify resulting level.",
                data={"old_level": current_pct, "new_level": new_level, "change": change, "verified": False}
            )
        except Exception as ex:
            logger.error(f"Failed to adjust volume: {ex}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, I couldn't adjust the volume.",
                error=str(ex)
            )
