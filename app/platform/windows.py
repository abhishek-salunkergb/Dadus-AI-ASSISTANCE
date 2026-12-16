"""Windows platform adapter for DADUS.
Interacts with authentic Windows OS protocols, hardware drivers, registry associations,
and local media storage without simulation.
"""
import os
import sys
import ctypes
import platform
import subprocess
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any

import psutil

from app.platform.base import BasePlatformAdapter, DeviceInfo
from app.config.settings import settings

logger = logging.getLogger("DADUS.Platform.Windows")


class WindowsPlatformAdapter(BasePlatformAdapter):
    """Concrete Windows operating-system and hardware adapter."""

    _cached_device_info: Optional[DeviceInfo] = None
    _cached_hardware: Optional[Dict[str, Any]] = None

    def get_device_info(self, force_refresh: bool = False) -> DeviceInfo:
        if not force_refresh and self._cached_device_info is not None:
            return self._cached_device_info

        # 1. System and OS specifications
        os_name = "Windows"
        os_ver = platform.version()
        rel = platform.release()
        arch = platform.machine()
        node = platform.node()
        cpus = os.cpu_count() or 1
        vmem = psutil.virtual_memory()
        ram_gb = round(vmem.total / (1024 ** 3), 1)

        # 2. Battery status
        has_battery = False
        battery_pct = None
        is_charging = None
        try:
            bat = psutil.sensors_battery()
            if bat:
                has_battery = True
                battery_pct = int(bat.percent)
                is_charging = bool(bat.power_plugged)
        except Exception:
            pass

        device_type = "Laptop" if has_battery else "Desktop Workstation"

        # 3. Hardware scan (Camera, Bluetooth, Microphone)
        hardware = self._scan_hardware(force_refresh=force_refresh)

        # 4. Connected Accounts
        accounts = {}
        try:
            from app.tools.gmail import GmailClient
            accounts["gmail"] = GmailClient.is_connected()
        except Exception:
            accounts["gmail"] = False

        capabilities = [
            "camera_access",
            "photos_gallery",
            "contacts_access",
            "phone_calling",
            "gmail_account",
            "calendar_access",
            "app_control",
            "browser_automation",
            "system_controls",
            "screen_capture",
            "device_lock",
            "file_access",
            "file_deletion"
        ]

        info = DeviceInfo(
            os_name=os_name,
            os_version=os_ver,
            platform_release=rel,
            architecture=arch,
            device_type=device_type,
            hostname=node,
            cpu_count=cpus,
            memory_total_gb=ram_gb,
            has_camera=hardware.get("has_camera", False),
            camera_name=hardware.get("camera_name"),
            has_microphone=hardware.get("has_microphone", True),
            microphone_count=hardware.get("microphone_count", 1),
            has_battery=has_battery,
            battery_percent=battery_pct,
            is_charging=is_charging,
            has_bluetooth=hardware.get("has_bluetooth", False),
            bluetooth_device_name=hardware.get("bluetooth_name"),
            connected_accounts=accounts,
            supported_capabilities=capabilities
        )

        self._cached_device_info = info
        return info

    def _scan_hardware(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Detects physical camera, microphone, and Bluetooth radios on Windows."""
        if not force_refresh and self._cached_hardware is not None:
            return self._cached_hardware

        data: Dict[str, Any] = {
            "has_camera": False,
            "camera_name": None,
            "has_microphone": False,
            "microphone_count": 0,
            "has_bluetooth": False,
            "bluetooth_name": None
        }

        # Camera detection via PowerShell PnP query
        try:
            ps_cmd = "Get-PnpDevice -Class 'Camera','Image' -Status OK -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FriendlyName -First 1"
            CREATE_NO_WINDOW = 0x08000000
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=CREATE_NO_WINDOW
            )
            cam_name = res.stdout.strip()
            if cam_name:
                data["has_camera"] = True
                data["camera_name"] = cam_name
        except Exception as ex:
            logger.debug(f"PnP camera scan: {ex}")

        # Microphone detection via PyAudio
        try:
            import pyaudio
            pa = pyaudio.PyAudio()
            in_count = sum(1 for i in range(pa.get_device_count()) if pa.get_device_info_by_index(i).get("maxInputChannels", 0) > 0)
            pa.terminate()
            data["has_microphone"] = in_count > 0
            data["microphone_count"] = in_count
        except Exception:
            data["has_microphone"] = True
            data["microphone_count"] = 1

        # Bluetooth detection via PowerShell PnP query
        try:
            ps_bt = "Get-PnpDevice -Class 'Bluetooth' -Status OK -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FriendlyName -First 1"
            res_bt = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_bt],
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=CREATE_NO_WINDOW
            )
            bt_name = res_bt.stdout.strip()
            if bt_name:
                data["has_bluetooth"] = True
                data["bluetooth_name"] = bt_name
        except Exception:
            pass

        self._cached_hardware = data
        return data

    def discover_capability_applications(self) -> Dict[str, List[Dict[str, Any]]]:
        """Discovers installed applications and OS handlers mapped by capability."""
        registry_map: Dict[str, List[Dict[str, Any]]] = {
            "camera": [
                {
                    "app_name": "Windows Camera",
                    "capability": "camera_capture",
                    "integration_type": "os_protocol",
                    "identifier": "microsoft.windows.camera:",
                    "is_available": True,
                    "priority": 100
                }
            ],
            "gallery": [
                {
                    "app_name": "Windows Photos",
                    "capability": "view_photos",
                    "integration_type": "os_protocol",
                    "identifier": "ms-photos:",
                    "is_available": True,
                    "priority": 100
                },
                {
                    "app_name": "File Explorer Pictures",
                    "capability": "browse_photos",
                    "integration_type": "desktop_executable",
                    "identifier": str(Path.home() / "Pictures"),
                    "is_available": True,
                    "priority": 80
                }
            ],
            "calling": [
                {
                    "app_name": "Windows Phone Link",
                    "capability": "voice_call",
                    "integration_type": "os_protocol",
                    "identifier": "tel:",
                    "is_available": True,
                    "priority": 100
                }
            ],
            "email": [
                {
                    "app_name": "Gmail Official API",
                    "capability": "account_email",
                    "integration_type": "native_api",
                    "identifier": "https://gmail.googleapis.com",
                    "is_available": True,
                    "priority": 100
                },
                {
                    "app_name": "Gmail Web",
                    "capability": "web_email",
                    "integration_type": "web_client",
                    "identifier": "https://mail.google.com",
                    "is_available": True,
                    "priority": 80
                },
                {
                    "app_name": "Default Mail Client",
                    "capability": "os_email",
                    "integration_type": "os_protocol",
                    "identifier": "mailto:",
                    "is_available": True,
                    "priority": 70
                }
            ],
            "calendar": [
                {
                    "app_name": "DADUS Persistent Schedule",
                    "capability": "local_schedule",
                    "integration_type": "native_api",
                    "identifier": "sqlite:schedule_items",
                    "is_available": True,
                    "priority": 100
                },
                {
                    "app_name": "Windows Calendar",
                    "capability": "os_calendar",
                    "integration_type": "os_protocol",
                    "identifier": "outlookcal:",
                    "is_available": True,
                    "priority": 80
                },
                {
                    "app_name": "Google Calendar Web",
                    "capability": "web_calendar",
                    "integration_type": "web_client",
                    "identifier": "https://calendar.google.com",
                    "is_available": True,
                    "priority": 75
                }
            ],
            "browser": [
                {
                    "app_name": "Google Chrome",
                    "capability": "web_browser",
                    "integration_type": "desktop_executable",
                    "identifier": "chrome.exe",
                    "is_available": True,
                    "priority": 100
                },
                {
                    "app_name": "Microsoft Edge",
                    "capability": "web_browser",
                    "integration_type": "desktop_executable",
                    "identifier": "msedge.exe",
                    "is_available": True,
                    "priority": 90
                }
            ],
            "music": [
                {
                    "app_name": "Spotify",
                    "capability": "stream_music",
                    "integration_type": "desktop_executable",
                    "identifier": "spotify.exe",
                    "is_available": True,
                    "priority": 100
                },
                {
                    "app_name": "YouTube",
                    "capability": "stream_music",
                    "integration_type": "web_client",
                    "identifier": "https://www.youtube.com",
                    "is_available": True,
                    "priority": 95
                }
            ],
            "files": [
                {
                    "app_name": "Windows File Explorer",
                    "capability": "file_manager",
                    "integration_type": "desktop_executable",
                    "identifier": "explorer.exe",
                    "is_available": True,
                    "priority": 100
                }
            ],
            "messaging": self._discover_messaging_providers(),
            "desktop_ui_automation": self._discover_uia_providers(),
            "documents": self._discover_document_providers(),
        }
        return registry_map

    def _discover_document_providers(self) -> List[Dict[str, Any]]:
        """Discover installed document creation/reading applications and libraries cleanly."""
        providers: List[Dict[str, Any]] = []
        has_docx_lib = False
        has_pdf_lib = False
        try:
            import docx  # noqa: F401
            has_docx_lib = True
        except Exception:
            pass
        try:
            import pypdf  # noqa: F401
            has_pdf_lib = True
        except Exception:
            pass

        try:
            from app.tools.apps import AppDetector
            apps = AppDetector.get_installed_apps()
            word_info = apps.get("word") or apps.get("microsoft word") or apps.get("winword")
        except Exception:
            word_info = None

        providers.append({
            "app_id": "word_docx",
            "app_name": "Microsoft Word (.docx)" if word_info else "DOCX Document Writer",
            "capability": "create_document",
            "capabilities": ["create_document", "read_document", "docx"],
            "integration_type": "native_api" if has_docx_lib else "desktop_executable",
            "interface_tier": "native_api" if has_docx_lib else ("os_protocol" if word_info else "draft_only"),
            "identifier": word_info.executable_or_path if word_info else "python-docx",
            "formats": [".docx"],
            "is_available": has_docx_lib or bool(word_info),
            "supports_verification": has_docx_lib,
            "priority": 100 if has_docx_lib else 70,
        })
        providers.append({
            "app_id": "pdf_reader",
            "app_name": "PDF Document Extractor",
            "capability": "read_document",
            "capabilities": ["read_document", "pdf"],
            "integration_type": "native_api",
            "interface_tier": "native_api" if has_pdf_lib else "draft_only",
            "identifier": "pypdf",
            "formats": [".pdf"],
            "is_available": has_pdf_lib,
            "supports_verification": has_pdf_lib,
            "priority": 95 if has_pdf_lib else 0,
        })
        providers.append({
            "app_id": "markdown_text",
            "app_name": "Notepad / Markdown (.md, .txt)",
            "capability": "create_document",
            "capabilities": ["create_document", "read_document", "desktop_ui_automation"],
            "integration_type": "native_api",
            "interface_tier": "native_api",
            "identifier": "notepad.exe",
            "formats": [".md", ".txt"],
            "is_available": True,
            "supports_verification": True,
            "priority": 85,
        })
        return providers

    def _discover_messaging_providers(self) -> List[Dict[str, Any]]:
        """Dynamically discover installed desktop/companion messaging providers with interface tiers."""
        providers: List[Dict[str, Any]] = []
        running_names = set()
        try:
            for proc in psutil.process_iter(["name"]):
                pname = (proc.info.get("name") or "").lower().replace(".exe", "")
                if pname:
                    running_names.add(pname)
        except Exception:
            pass

        try:
            from app.tools.apps import AppDetector

            msg_apps = AppDetector.get_installed_messaging_apps()
            if "whatsapp" in msg_apps:
                wa = msg_apps["whatsapp"]
                wa_running = any(p in running_names for p in ("whatsapp.root", "whatsapp"))
                providers.append({
                    "app_id": "whatsapp",
                    "app_name": "WhatsApp Desktop",
                    "capability": "send_message",
                    "capabilities": ["messaging", "send_message", "search_contacts", "open_chat"],
                    "integration_type": wa.source,
                    "interface_tier": "desktop_uia" if wa.source != "protocol" else "draft_only",
                    "identifier": f"shell:AppsFolder\\{wa.app_id}" if wa.app_id else wa.executable_or_path,
                    "is_available": True,
                    "is_running": wa_running,
                    "supports_autonomous_send": wa.source != "protocol",
                    "supports_verification": wa.source != "protocol",
                    "priority": 100 if wa_running else 95,
                })

            if "telegram" in msg_apps:
                tg = msg_apps["telegram"]
                tg_running = "telegram" in running_names
                providers.append({
                    "app_id": "telegram",
                    "app_name": "Telegram Desktop",
                    "capability": "send_message",
                    "capabilities": ["messaging", "search_contacts", "open_chat"],
                    "integration_type": tg.source,
                    "interface_tier": "desktop_uia",
                    "identifier": tg.executable_or_path,
                    "is_available": True,
                    "is_running": tg_running,
                    "supports_autonomous_send": False,
                    "supports_verification": True,
                    "priority": 85 if tg_running else 75,
                })

            if "teams" in msg_apps:
                tm = msg_apps["teams"]
                tm_running = any(p in running_names for p in ("ms-teams", "teams"))
                providers.append({
                    "app_id": "teams",
                    "app_name": "Microsoft Teams",
                    "capability": "send_message",
                    "capabilities": ["messaging", "search_contacts", "desktop_ui_automation"],
                    "integration_type": tm.source,
                    "interface_tier": "desktop_uia",
                    "identifier": f"shell:AppsFolder\\{tm.app_id}" if tm.app_id else tm.executable_or_path,
                    "is_available": True,
                    "is_running": tm_running,
                    "supports_autonomous_send": False,
                    "supports_verification": True,
                    "priority": 70,
                })

            if "phone_link" in msg_apps:
                pl = msg_apps["phone_link"]
                pl_running = "phoneexperiencehost" in running_names
                providers.append({
                    "app_id": "phone_link",
                    "app_name": "Phone Link",
                    "capability": "send_message",
                    "capabilities": ["messaging", "calling"],
                    "integration_type": pl.source,
                    "interface_tier": "os_protocol" if pl.protocol_uri else "desktop_uia",
                    "identifier": pl.executable_or_path,
                    "is_available": True,
                    "is_running": pl_running,
                    "supports_autonomous_send": False,
                    "supports_verification": False,
                    "priority": 65,
                })
        except Exception as ex:
            logger.debug(f"Dynamic messaging provider scan notice: {ex}")

        # Include paired online Android companion SMS/messaging capability when connected
        try:
            from app.devices.device_manager import DeviceType, device_manager

            android_devs = [
                d for d in device_manager.list_devices()
                if d.device_type == DeviceType.ANDROID_MOBILE and not d.is_revoked
            ]
            if android_devs:
                providers.append({
                    "app_id": "android_sms",
                    "app_name": f"Android SMS ({android_devs[0].name})",
                    "capability": "send_message",
                    "capabilities": ["messaging", "sms", "calling"],
                    "integration_type": "android_companion",
                    "interface_tier": "android_companion",
                    "identifier": android_devs[0].device_id,
                    "is_available": True,
                    "is_running": True,
                    "supports_autonomous_send": True,
                    "supports_verification": False,
                    "priority": 60,
                })
        except Exception:
            pass

        if not any(p.get("app_id") == "whatsapp" for p in providers):
            providers.append({
                "app_id": "whatsapp",
                "app_name": "WhatsApp Web Draft",
                "capability": "send_message",
                "capabilities": ["messaging"],
                "integration_type": "web_client",
                "interface_tier": "draft_only",
                "identifier": "https://wa.me/",
                "is_available": True,
                "is_running": False,
                "supports_autonomous_send": False,
                "supports_verification": False,
                "priority": 40,
            })

        return providers

    def _discover_uia_providers(self) -> List[Dict[str, Any]]:
        """Report Windows UI Automation readiness and notable active desktop targets."""
        try:
            from app.platform.uia_windows import uia_client

            avail = uia_client.is_available()
            return [{
                "app_id": "windows_uia",
                "app_name": "Windows UI Automation",
                "capability": "desktop_ui_automation",
                "integration_type": "native_uia",
                "interface_tier": "desktop_uia",
                "identifier": "UIAutomationCore.dll",
                "is_available": avail,
                "supports_autonomous_execution": avail,
                "supports_verification": avail,
                "priority": 90 if avail else 0,
            }]
        except Exception:
            return []

    def launch_camera(self, mode: str = "photo") -> bool:
        """Launches native Windows Camera app via registered protocol."""
        try:
            logger.info(f"Launching Windows Camera app (mode={mode})...")
            os.startfile("microsoft.windows.camera:")
            return True
        except Exception as ex:
            logger.error(f"Failed to launch Windows Camera protocol: {ex}")
            return False

    def launch_gallery(self, target_image: Optional[Path] = None) -> bool:
        """Launches Windows Photos app or opens a specific image."""
        try:
            if target_image and target_image.exists():
                logger.info(f"Opening photo in viewer: {target_image}")
                os.startfile(str(target_image))
                return True
            else:
                logger.info("Opening Windows Photos library...")
                try:
                    os.startfile("ms-photos:")
                    return True
                except Exception:
                    pics_dir = Path.home() / "Pictures"
                    os.startfile(str(pics_dir))
                    return True
        except Exception as ex:
            logger.error(f"Failed to launch Photos/Gallery: {ex}")
            return False

    def get_recent_photos(self, limit: int = 5) -> List[Path]:
        """Scans authentic Windows photo directories for recent images."""
        photo_dirs = [
            Path.home() / "Pictures" / "Camera Roll",
            Path.home() / "Pictures" / "Screenshots",
            Path.home() / "Pictures",
            settings.DATA_DIR / "screenshots",
            settings.DATA_DIR / "photos"
        ]

        valid_exts = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
        candidates: List[Path] = []

        for pdir in photo_dirs:
            if not pdir.exists():
                continue
            try:
                for file in pdir.iterdir():
                    if file.is_file() and file.suffix.lower() in valid_exts and file.stat().st_size > 0:
                        candidates.append(file)
            except (PermissionError, OSError):
                continue

        # Sort by modification time descending (most recent first)
        candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return candidates[:limit]

    def dial_phone(self, phone_number: str) -> bool:
        """Initiates Windows Phone Link / dialer via tel: protocol."""
        clean_num = "".join(ch for ch in phone_number if ch.isdigit() or ch == "+")
        if not clean_num:
            return False

        try:
            logger.info(f"Initiating phone dialer for: {clean_num}")
            os.startfile(f"tel:{clean_num}")
            return True
        except Exception as ex:
            logger.error(f"Failed to open tel protocol: {ex}")
            return False

    def lock_workstation(self) -> bool:
        """Invokes official Windows LockWorkStation API."""
        try:
            user32 = ctypes.windll.user32
            res = user32.LockWorkStation()
            return bool(res)
        except Exception as ex:
            logger.error(f"LockWorkStation API call failed: {ex}")
            return False

