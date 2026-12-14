"""System control tools for Windows (volume, screenshot, system info, lock)."""
import os
import sys
import ctypes
from datetime import datetime
import logging
from typing import Optional, Dict, Any, Tuple
from pathlib import Path
from pydantic import BaseModel, Field
import psutil
from PIL import ImageGrab

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel, permission_manager
from app.config.settings import settings

logger = logging.getLogger("DADUS.System")

# ==========================================
# Tool: set_volume
# ==========================================
class SetVolumeInput(BaseModel):
    level: int = Field(description="Volume level percentage from 0 to 100", ge=0, le=100)

class SetVolumeTool(BaseTool):
    name = "set_volume"
    description = "Sets system audio volume to a percentage between 0 and 100."
    permission_level = PermissionLevel.SAFE
    args_schema = SetVolumeInput

    def execute(self, level: int) -> ToolResult:
        try:
            from pycaw.pycaw import AudioUtilities
            speakers = AudioUtilities.GetSpeakers()
            if not speakers or not speakers.EndpointVolume:
                raise RuntimeError("No active speaker endpoint found")

            scalar = max(0.0, min(1.0, level / 100.0))
            speakers.EndpointVolume.SetMasterVolumeLevelScalar(scalar, None)
            actual_scalar = speakers.EndpointVolume.GetMasterVolumeLevelScalar()
            if isinstance(actual_scalar, (int, float)):
                actual_pct = int(round(actual_scalar * 100))
                if abs(actual_pct - level) > 2:
                    return ToolResult(
                        tool_name=self.name,
                        success=False,
                        execution_status=ExecutionStatus.FAILED,
                        message=f"Boss, I attempted to set volume to {level}%, but the system reported {actual_pct}%.",
                        error="VOLUME_MISMATCH",
                        data={"requested_level": level, "level": actual_pct, "verified": False}
                    )
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.VERIFIED,
                    message=f"Set volume to {level} percent.",
                    data={"level": actual_pct, "requested_level": level, "verified": True}
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.UNKNOWN,
                message=f"Requested volume {level} percent, but could not read back resulting level.",
                data={"level": level, "verified": False}
            )
        except Exception as ex:
            logger.error(f"Failed to set volume: {ex}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, I couldn't adjust the system volume.",
                error=str(ex)
            )

# ==========================================
# Tool: mute_volume
# ==========================================
class MuteVolumeInput(BaseModel):
    mute: bool = Field(default=True, description="True to mute, False to unmute")

class MuteVolumeTool(BaseTool):
    name = "mute_volume"
    description = "Mutes or unmutes the system audio."
    permission_level = PermissionLevel.SAFE
    args_schema = MuteVolumeInput

    def execute(self, mute: bool = True) -> ToolResult:
        try:
            from pycaw.pycaw import AudioUtilities
            speakers = AudioUtilities.GetSpeakers()
            if not speakers or not speakers.EndpointVolume:
                raise RuntimeError("No active speaker endpoint found")

            speakers.EndpointVolume.SetMute(1 if mute else 0, None)
            actual_raw = speakers.EndpointVolume.GetMute()
            if isinstance(actual_raw, (int, bool)):
                actual_mute = bool(actual_raw)
                if actual_mute != bool(mute):
                    return ToolResult(
                        tool_name=self.name,
                        success=False,
                        execution_status=ExecutionStatus.FAILED,
                        message=f"Boss, I attempted to {'mute' if mute else 'unmute'} audio, but the system remained {'muted' if actual_mute else 'unmuted'}.",
                        error="MUTE_MISMATCH",
                        data={"requested_muted": bool(mute), "muted": actual_mute, "verified": False}
                    )
                action_str = "Muted" if actual_mute else "Unmuted"
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    execution_status=ExecutionStatus.VERIFIED,
                    message=f"{action_str} system audio.",
                    data={"muted": actual_mute, "verified": True}
                )
            action_str = "Muted" if mute else "Unmuted"
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.UNKNOWN,
                message=f"{action_str} system audio (could not verify resulting mute state).",
                data={"muted": mute, "verified": False}
            )
        except Exception as ex:
            logger.error(f"Failed to toggle mute: {ex}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, I couldn't change the mute setting.",
                error=str(ex)
            )

# ==========================================
# Tool: take_screenshot
# ==========================================
class TakeScreenshotInput(BaseModel):
    filename: Optional[str] = Field(default=None, description="Optional custom filename for the screenshot")

class TakeScreenshotTool(BaseTool):
    name = "take_screenshot"
    description = "Takes a screenshot of the primary screen and saves it."
    permission_level = PermissionLevel.SAFE
    args_schema = TakeScreenshotInput

    def execute(self, filename: Optional[str] = None) -> ToolResult:
        if not permission_manager.is_permitted("screen_capture"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Screen Capture permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED"
            )

        try:
            shots_dir = (settings.DATA_DIR / "screenshots").resolve()
            shots_dir.mkdir(parents=True, exist_ok=True)

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            if filename is not None:
                clean_name = filename.strip()
                if (
                    not clean_name
                    or "/" in clean_name
                    or "\\" in clean_name
                    or ".." in clean_name
                    or Path(clean_name).is_absolute()
                    or "\x00" in clean_name
                ):
                    return ToolResult(
                        tool_name=self.name,
                        success=False,
                        execution_status=ExecutionStatus.FAILED,
                        message="Boss, invalid screenshot filename; paths must stay within screenshots directory.",
                        error="INVALID_PATH"
                    )
                fname = clean_name
            else:
                fname = f"screenshot_{timestamp}.png"

            if not fname.lower().endswith(".png"):
                fname += ".png"

            save_path = (shots_dir / fname).resolve()
            if not save_path.is_relative_to(shots_dir):
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message="Boss, screenshot path escapes the allowed screenshots directory.",
                    error="INVALID_PATH"
                )

            screenshot = ImageGrab.grab()
            screenshot.save(str(save_path))

            # Verify that the screenshot was actually saved and has content
            if not save_path.exists() or save_path.stat().st_size == 0:
                raise RuntimeError("Screenshot file was not written to disk")

            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message="Screenshot captured, boss.",
                data={"path": str(save_path), "filename": fname}
            )
        except Exception as ex:
            logger.error(f"Failed to capture screenshot: {ex}")
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, I couldn't take a screenshot.",
                error=str(ex)
            )

# ==========================================
# Tool: get_current_time
# ==========================================
class GetCurrentTimeInput(BaseModel):
    pass

class GetCurrentTimeTool(BaseTool):
    name = "get_current_time"
    description = "Returns current date, time, and day of the week."
    permission_level = PermissionLevel.SAFE
    args_schema = GetCurrentTimeInput

    def execute(self) -> ToolResult:
        now = datetime.now()
        time_str = now.strftime("%I:%M %p")
        date_str = now.strftime("%A, %B %d, %Y")
        msg = f"Boss, it is {time_str} on {date_str}."
        return ToolResult(
            tool_name=self.name,
            success=True,
            message=msg,
            data={"time": time_str, "date": date_str, "iso": now.isoformat()}
        )

# ==========================================
# Tool: get_system_status
# ==========================================
class GetSystemStatusInput(BaseModel):
    pass

class GetSystemStatusTool(BaseTool):
    name = "get_system_status"
    description = "Returns CPU usage, RAM utilization, battery status, and disk space."
    permission_level = PermissionLevel.SAFE
    args_schema = GetSystemStatusInput

    def execute(self) -> ToolResult:
        try:
            cpu_pct = psutil.cpu_percent(interval=0.1)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage("C:\\")
            used_gb = round(mem.used / (1024**3), 1)
            total_gb = round(mem.total / (1024**3), 1)

            battery_info = "Desktop / AC power"
            try:
                bat = psutil.sensors_battery()
                if bat:
                    charging = "charging" if bat.power_plugged else "discharging"
                    battery_info = f"{bat.percent}% ({charging})"
            except Exception:
                pass

            msg = (
                f"Boss, CPU is at {cpu_pct}%, and {used_gb} GB of RAM is currently being used out of {total_gb} GB ({mem.percent}%). "
                f"Battery is at {battery_info}, and C: drive has {disk.free // (2**30)} GB free."
            )
            return ToolResult(
                tool_name=self.name,
                success=True,
                message=msg,
                data={
                    "cpu_percent": cpu_pct,
                    "ram_percent": mem.percent,
                    "ram_used_gb": used_gb,
                    "ram_total_gb": total_gb,
                    "battery": battery_info,
                    "disk_free_gb": disk.free // (2**30)
                }
            )
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, I couldn't retrieve the system status.",
                error=str(ex)
            )

# ==========================================
# Tool: lock_device
# ==========================================
class LockDeviceInput(BaseModel):
    pass

class LockDeviceTool(BaseTool):
    name = "lock_device"
    description = "Locks the Windows workstation screen."
    permission_level = PermissionLevel.SAFE
    args_schema = LockDeviceInput

    def execute(self) -> ToolResult:
        if not permission_manager.is_permitted("device_lock"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Device Lock permission is currently disabled in your DADUS settings. Please enable Device Lock in settings to allow me to lock your computer.",
                error="PERMISSION_DENIED"
            )

        if sys.platform != "win32":
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message="Boss, workstation locking is only supported on Windows.",
                error="UNSUPPORTED_PLATFORM",
            )

        try:
            lock_ret = bool(ctypes.windll.user32.LockWorkStation())
            if not lock_ret:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message="Boss, Windows rejected the LockWorkStation request.",
                    error="LOCK_WORKSTATION_FAILED",
                    data={"locked": False},
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.STARTED,
                message="Locking device, boss.",
                data={"locked": True, "api_returned": True}
            )
        except Exception as ex:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, I couldn't lock the workstation.",
                error=str(ex)
            )

# ==========================================
# Tool: toggle_bluetooth
# ==========================================
_WINRT_RADIO_PRELUDE = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$bt = $radios | Where-Object { $_.Kind -eq 'Bluetooth' } | Select-Object -First 1
"""


def _query_bluetooth_radio_state() -> Tuple[Optional[str], Optional[str]]:
    """Query actual Windows Bluetooth radio state via WinRT. Returns (state, error)."""
    import subprocess
    ps = _WINRT_RADIO_PRELUDE + "\nif ($bt) { Write-Output ('STATE:' + $bt.State) } else { Write-Output 'NONE' }\n"
    CREATE_NO_WINDOW = 0x08000000
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=6, creationflags=CREATE_NO_WINDOW
        )
        out = (res.stdout or "").strip()
        if "NONE" in out:
            return None, "UNSUPPORTED_NO_RADIO"
        for line in out.splitlines():
            if line.startswith("STATE:"):
                return line.split("STATE:", 1)[1].strip(), None
        err = (res.stderr or "").strip() or f"Unexpected WinRT output (rc={res.returncode})"
        return None, err
    except Exception as ex:
        return None, str(ex)


def _set_bluetooth_radio_state(enable: bool) -> Tuple[bool, Optional[str]]:
    """Set Windows Bluetooth radio state via WinRT Radio.SetStateAsync."""
    import subprocess
    target = "On" if enable else "Off"
    ps = _WINRT_RADIO_PRELUDE + f"""
if (-not $bt) {{ Write-Output 'ERR:NO_RADIO'; exit 1 }}
$access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
if ($access -ne 'Allowed') {{ Write-Output ('ERR:ACCESS_' + $access); exit 1 }}
$res = Await ($bt.SetStateAsync([Windows.Devices.Radios.RadioState]::{target})) ([Windows.Devices.Radios.RadioAccessStatus])
Write-Output ('SET:' + $res + ':' + $bt.State)
"""
    CREATE_NO_WINDOW = 0x08000000
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=8, creationflags=CREATE_NO_WINDOW
        )
        out = (res.stdout or "").strip()
        if "ERR:" in out:
            return False, out
        if "SET:Allowed" in out:
            return True, None
        return False, (res.stderr or out or "Bluetooth radio state change was rejected by OS.").strip()
    except Exception as ex:
        return False, str(ex)


class ToggleBluetoothInput(BaseModel):
    enable: bool = Field(default=True, description="True to turn on Bluetooth, False to turn off Bluetooth")


class ToggleBluetoothTool(BaseTool):
    name = "toggle_bluetooth"
    description = "Turns Bluetooth on or off and verifies the actual hardware radio state."
    permission_level = PermissionLevel.SAFE
    args_schema = ToggleBluetoothInput

    def execute(self, enable: bool = True) -> ToolResult:
        if not permission_manager.is_permitted("system_controls"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, the System Controls permission is currently disabled in your DADUS settings.",
                error="PERMISSION_DENIED"
            )

        if sys.platform != "win32":
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message="Boss, Bluetooth radio control is not supported on this platform.",
                error="UNSUPPORTED_PLATFORM"
            )

        desired_state = "On" if enable else "Off"

        # 1. Query current radio state before changing
        current_state, q_err = _query_bluetooth_radio_state()
        if q_err == "UNSUPPORTED_NO_RADIO":
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNSUPPORTED,
                message="Boss, no Bluetooth radio hardware was detected on this device.",
                error="UNSUPPORTED_HARDWARE"
            )
        if q_err is not None or current_state is None:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I could not query the Bluetooth radio state: {q_err or 'unknown error'}.",
                error=q_err or "BLUETOOTH_QUERY_FAILED"
            )

        # 2. If already in desired state, verify and report truthfully
        if current_state.lower() == desired_state.lower():
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED,
                message=f"Bluetooth is already {desired_state.lower()}, boss.",
                data={"enabled": enable, "previous_state": current_state, "resulting_state": current_state, "verified": True}
            )

        # 3. Attempt radio state change
        ok, set_err = _set_bluetooth_radio_state(enable)
        if not ok:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, I couldn't turn {desired_state.lower()} Bluetooth ({set_err}). You can toggle it manually in Windows Bluetooth Settings.",
                error=set_err or "BLUETOOTH_SET_FAILED",
                data={"enabled": enable, "previous_state": current_state, "verified": False}
            )

        # 4. Re-query resulting radio state to verify
        resulting_state, post_err = _query_bluetooth_radio_state()
        if post_err or not resulting_state:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.UNKNOWN,
                message="Boss, I attempted to change Bluetooth, but could not verify the resulting radio state.",
                error=post_err or "BLUETOOTH_VERIFY_FAILED",
                data={"previous_state": current_state, "verified": False}
            )

        if resulting_state.lower() != desired_state.lower():
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, Bluetooth radio remained {resulting_state} instead of switching {desired_state}.",
                error="BLUETOOTH_STATE_UNCHANGED",
                data={"previous_state": current_state, "resulting_state": resulting_state, "verified": False}
            )

        action_word = "on" if enable else "off"
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=ExecutionStatus.VERIFIED,
            message=f"Turned {action_word} Bluetooth and verified the radio is {resulting_state}, boss.",
            data={"enabled": enable, "previous_state": current_state, "resulting_state": resulting_state, "verified": True}
        )

