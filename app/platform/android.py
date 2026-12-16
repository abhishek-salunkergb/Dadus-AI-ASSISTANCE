"""Android platform adapter for DADUS.
Routes Android actions through a real ADB bridge when a device is connected;
never fabricates success on ordinary Linux/Docker hosts or disconnected devices.
"""
import os
import platform
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any

from app.platform.base import BasePlatformAdapter, DeviceInfo

logger = logging.getLogger("DADUS.Platform.Android")


def is_android_os() -> bool:
    """Detect whether Python is genuinely running inside an Android OS environment."""
    return bool(
        os.environ.get("ANDROID_ROOT")
        or os.environ.get("ANDROID_DATA")
        or Path("/system/build.prop").exists()
    )


class AndroidPlatformAdapter(BasePlatformAdapter):
    """Platform adapter for Android or ADB-bridged mobile environments."""

    def __init__(self):
        self.last_error: Optional[str] = None

    def _get_connected_adb(self):
        from app.platform.adb_bridge import adb_bridge
        if not adb_bridge.is_available:
            self.last_error = "UNSUPPORTED: ADB toolchain is not installed."
            return None, []
        devices = adb_bridge.detect_connected_devices()
        if not devices:
            self.last_error = "DEVICE_UNAVAILABLE: No connected Android device detected over ADB."
            return adb_bridge, []
        self.last_error = None
        return adb_bridge, devices

    def get_device_info(self) -> DeviceInfo:
        try:
            import psutil
            mem_gb = round(psutil.virtual_memory().total / (1024 ** 3), 2)
        except Exception:
            mem_gb = 0.0

        has_battery = False
        battery_pct = None
        is_charging = None
        try:
            import psutil
            b = psutil.sensors_battery()
            if b:
                has_battery = True
                battery_pct = int(b.percent)
                is_charging = bool(b.power_plugged)
        except Exception:
            pass

        android_native = is_android_os()
        return DeviceInfo(
            os_name="Android" if android_native else platform.system(),
            os_version=platform.version(),
            platform_release=platform.release(),
            architecture=platform.machine(),
            device_type="Mobile / Tablet" if android_native else "Linux / Container Host",
            hostname=platform.node(),
            cpu_count=os.cpu_count() or 1,
            memory_total_gb=mem_gb,
            has_camera=False,
            camera_name=None,
            has_microphone=False,
            microphone_count=0,
            has_battery=has_battery,
            battery_percent=battery_pct,
            is_charging=is_charging,
            has_bluetooth=False,
            bluetooth_device_name=None,
            connected_accounts={},
            supported_capabilities=["app_control"] if android_native else []
        )

    def discover_capability_applications(self) -> Dict[str, List[Dict[str, Any]]]:
        _, devices = self._get_connected_adb()
        is_avail = len(devices) > 0
        return {
            "camera": [{"app_name": "Camera", "integration_type": "adb_intent", "identifier": "android.media.action.IMAGE_CAPTURE", "is_available": is_avail, "priority": 100}],
            "calling": [{"app_name": "Dialer", "integration_type": "adb_intent", "identifier": "android.intent.action.DIAL", "is_available": is_avail, "priority": 100}],
            "gallery": [{"app_name": "Photos", "integration_type": "adb_intent", "identifier": "android.intent.action.VIEW", "is_available": is_avail, "priority": 100}],
            "messaging": [
                {"app_id": "android_sms", "app_name": "Android SMS", "capability": "send_message", "integration_type": "android_companion", "interface_tier": "native_api", "identifier": "SmsManager", "is_available": is_avail, "priority": 95},
                {"app_id": "whatsapp", "app_name": "WhatsApp (Android)", "capability": "send_message", "integration_type": "adb_intent", "interface_tier": "draft_only", "identifier": "com.whatsapp", "is_available": is_avail, "priority": 80},
            ],
        }

    def launch_camera(self, mode: str = "photo") -> bool:
        adb, devices = self._get_connected_adb()
        if not adb or not devices:
            logger.warning(f"launch_camera unavailable: {self.last_error}")
            return False
        ok = adb.launch_camera(mode=mode, serial=devices[0]["serial"])
        if not ok:
            self.last_error = "ADB camera launch command failed."
        return ok

    def launch_gallery(self, target_image: Optional[Path] = None) -> bool:
        adb, devices = self._get_connected_adb()
        if not adb or not devices:
            logger.warning(f"launch_gallery unavailable: {self.last_error}")
            return False
        out = adb._run_cmd(["-s", devices[0]["serial"], "shell", "am", "start", "-a", "android.intent.action.VIEW", "-t", "image/*"])
        if out is None:
            self.last_error = "ADB gallery launch command failed."
            return False
        return True

    def get_recent_photos(self, limit: int = 5) -> List[Path]:
        return []

    def dial_phone(self, phone_number: str) -> bool:
        adb, devices = self._get_connected_adb()
        if not adb or not devices:
            logger.warning(f"dial_phone unavailable: {self.last_error}")
            return False
        ok = adb.dial_phone(phone_number, serial=devices[0]["serial"])
        if not ok:
            self.last_error = "ADB dialer launch command failed."
        return ok

    def lock_workstation(self) -> bool:
        self.last_error = "UNSUPPORTED: Device lock on Android requires DevicePolicyManager administrative privileges."
        logger.warning(self.last_error)
        return False

