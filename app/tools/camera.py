"""Camera launching and media recording tools for DADUS.
Interacts with the real operating-system camera application and hardware.
"""
import sys
import logging
from typing import Optional
from pydantic import BaseModel, Field

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel, permission_manager
from app.platform import platform_adapter

logger = logging.getLogger("DADUS.Camera")


# ==========================================
# Tool 1: open_camera
# ==========================================
class OpenCameraInput(BaseModel):
    mode: Optional[str] = Field(default="photo", description="Camera mode: 'photo' or 'video'.")

class OpenCameraTool(BaseTool):
    name = "open_camera"
    description = "Launches the device camera application for capturing photos or videos."
    permission_level = PermissionLevel.SAFE
    args_schema = OpenCameraInput

    def execute(self, mode: Optional[str] = "photo") -> ToolResult:
        if not permission_manager.is_permitted("camera_access"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, Camera Access permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED"
            )

        success = platform_adapter.launch_camera(mode=mode or "photo")
        if success:
            mode_desc = "video recording" if mode == "video" else "taking photos"
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.STARTED,
                message=f"Launched the Camera for {mode_desc}, Boss (live capture/recording cannot be verified externally).",
                data={"mode": mode, "launched": True, "verified": False}
            )
        else:
            from app.platform.adb_bridge import adb_bridge
            unsupported = sys.platform != "win32" and not adb_bridge.detect_connected_devices()
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED if unsupported else ExecutionStatus.FAILED,
                message="Boss, camera launching is unsupported on this platform without an attached device." if unsupported else "Boss, I could not launch the camera application on this device.",
                error="UNSUPPORTED_CAMERA_PLATFORM" if unsupported else "CAMERA_LAUNCH_FAILED"
            )


# ==========================================
# Tool 2: record_video
# ==========================================
class RecordVideoInput(BaseModel):
    pass

class RecordVideoTool(BaseTool):
    name = "record_video"
    description = "Opens the camera in video recording mode."
    permission_level = PermissionLevel.SAFE
    args_schema = RecordVideoInput

    def execute(self) -> ToolResult:
        if not permission_manager.is_permitted("camera_access"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, Camera Access permission is disabled in your DADUS settings.",
                error="PERMISSION_DENIED"
            )

        success = platform_adapter.launch_camera(mode="video")
        if success:
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.STARTED,
                message="Opened the Camera in video mode, Boss (recording must be started in the app and cannot be externally verified).",
                data={"mode": "video", "launched": True, "verified": False}
            )
        else:
            from app.platform.adb_bridge import adb_bridge
            unsupported = sys.platform != "win32" and not adb_bridge.detect_connected_devices()
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED if unsupported else ExecutionStatus.FAILED,
                message="Boss, video recording launch is unsupported on this platform without an attached device." if unsupported else "Boss, unable to launch the video recorder on this device.",
                error="UNSUPPORTED_VIDEO_PLATFORM" if unsupported else "VIDEO_RECORDER_FAILED"
            )

