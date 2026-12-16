"""Application detection, launching, and process termination for Windows."""
import os
import sys
import shutil
import subprocess
import threading
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple
from pydantic import BaseModel, Field
import psutil

from app.tools.base import BaseTool, ToolResult, ExecutionStatus
from app.security.permissions import PermissionLevel, permission_manager

logger = logging.getLogger("DADUS.Apps")

# Well-known Windows system application commands
SYSTEM_APPS = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "task manager": "taskmgr.exe",
    "control panel": "control.exe",
    "paint": "mspaint.exe",
    "snipping tool": "snippingtool.exe"
}

class AppInfo(BaseModel):
    name: str
    executable_or_path: str
    source: str  # system, start_apps, app_paths, start_menu, registry, path, special, protocol, android
    app_id: Optional[str] = None
    protocol_uri: Optional[str] = None
    package_name: Optional[str] = None

class AppDetector:
    """Discovers installed desktop and modern store applications across Windows & mobile platforms."""
    _cached_apps: Optional[Dict[str, AppInfo]] = None
    _cache_time: float = 0.0
    _CACHE_TTL_SECONDS: float = 600.0
    _scan_lock = threading.Lock()

    @classmethod
    def get_installed_apps(cls, force_refresh: bool = False) -> Dict[str, AppInfo]:
        """Scans registry, App Paths, StartApps (UWP), start menu, and PATH with thread-safe caching."""
        import time
        now = time.time()
        if not force_refresh and cls._cached_apps is not None and (now - cls._cache_time < cls._CACHE_TTL_SECONDS):
            return cls._cached_apps

        with cls._scan_lock:
            now = time.time()
            if not force_refresh and cls._cached_apps is not None and (now - cls._cache_time < cls._CACHE_TTL_SECONDS):
                return cls._cached_apps

            return cls._scan_installed_apps_locked(now)

    @classmethod
    def _scan_installed_apps_locked(cls, now: float) -> Dict[str, AppInfo]:
        """Performs full installed-application discovery under _scan_lock."""

        apps: Dict[str, AppInfo] = {}

        # 1. Well-known Windows system utilities (instant 0ms)
        for name, exe in SYSTEM_APPS.items():
            apps[name.lower()] = AppInfo(name=name.title(), executable_or_path=exe, source="system")

        # 2. Windows Registered App Paths (HKLM & HKCU - e.g. Excel, Word, PowerPoint, VLC, Photoshop)
        try:
            import winreg
            for hive in [winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER]:
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as ap_key:
                        count = winreg.QueryInfoKey(ap_key)[0]
                        for i in range(count):
                            try:
                                exe_name = winreg.EnumKey(ap_key, i)
                                with winreg.OpenKey(ap_key, exe_name) as item_key:
                                    raw_p, _ = winreg.QueryValueEx(item_key, "")
                                    if raw_p:
                                        clean_p = raw_p.strip('"')
                                        if os.path.exists(clean_p):
                                            stem = Path(clean_p).stem.lower()
                                            if stem not in apps:
                                                apps[stem] = AppInfo(name=stem.title(), executable_or_path=clean_p, source="app_paths")
                                            base_no_ext = exe_name.lower().replace(".exe", "")
                                            if base_no_ext not in apps:
                                                apps[base_no_ext] = AppInfo(name=base_no_ext.title(), executable_or_path=clean_p, source="app_paths")
                            except OSError:
                                pass
                except OSError:
                    pass
        except Exception:
            pass

        # 3. Windows Modern Store Apps & UWP via Get-StartApps (shell:AppsFolder)
        try:
            ps_cmd = ["powershell.exe", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"]
            cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            out = subprocess.check_output(ps_cmd, stderr=subprocess.DEVNULL, timeout=8, creationflags=cflags).decode("utf-8", errors="ignore")
            import json
            start_apps_data = json.loads(out)
            if isinstance(start_apps_data, dict):
                start_apps_data = [start_apps_data]
            for item in start_apps_data:
                aname = item.get("Name", "").strip()
                appid = item.get("AppID", "").strip()
                if aname and appid:
                    lower_a = aname.lower()
                    if lower_a not in apps:
                        apps[lower_a] = AppInfo(
                            name=aname,
                            executable_or_path=f"shell:AppsFolder\\{appid}",
                            source="start_apps",
                            app_id=appid
                        )
        except Exception as ex:
            logger.debug(f"Get-StartApps discovery note: {ex}")

        # 3b. Fast Windows Store AppModel registry fallback for critical apps (e.g. WhatsApp/Telegram)
        # Ensures cold PowerShell delays never drop installed Store messaging apps.
        try:
            import winreg
            pkg_root = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
            store_aliases = {
                "5319275A.WhatsAppDesktop": ("WhatsApp", "App"),
                "TelegramMessengerLLP.TelegramDesktop": ("Telegram", "Telegram"),
                "MSTeams": ("Microsoft Teams", "MSTeams"),
            }
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, pkg_root) as pk:
                pcount = winreg.QueryInfoKey(pk)[0]
                for i in range(pcount):
                    try:
                        full_name = winreg.EnumKey(pk, i)
                        for prefix, (disp_name, entry_id) in store_aliases.items():
                            if full_name.startswith(prefix) and disp_name.lower() not in apps:
                                parts = full_name.split("_")
                                pub_id = parts[-1] if len(parts) >= 2 else ""
                                if pub_id:
                                    aumid = f"{prefix}_{pub_id}!{entry_id}"
                                    apps[disp_name.lower()] = AppInfo(
                                        name=disp_name,
                                        executable_or_path=f"shell:AppsFolder\\{aumid}",
                                        source="appmodel_reg",
                                        app_id=aumid,
                                    )
                    except OSError:
                        pass
        except Exception as ex:
            logger.debug(f"AppModel registry discovery note: {ex}")

        # 2. Windows Start Menu shortcuts (.lnk files)
        start_menu_dirs = [
            os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
            os.path.expandvars(r"%ALLUSERSPROFILE%\Microsoft\Windows\Start Menu\Programs")
        ]
        for sdir in start_menu_dirs:
            if os.path.exists(sdir):
                for root, _, files in os.walk(sdir):
                    for file in files:
                        if file.lower().endswith(".lnk"):
                            shortcut_name = file[:-4].strip()
                            full_path = os.path.join(root, file)
                            lower_name = shortcut_name.lower()
                            if lower_name not in apps:
                                apps[lower_name] = AppInfo(
                                    name=shortcut_name,
                                    executable_or_path=full_path,
                                    source="start_menu"
                                )

        # 3. Windows Registry (Uninstall keys)
        try:
            import winreg
            hives = [
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")
            ]
            for hive, subkey in hives:
                try:
                    with winreg.OpenKey(hive, subkey) as key:
                        for i in range(winreg.QueryInfoKey(key)[0]):
                            try:
                                skey_name = winreg.EnumKey(key, i)
                                with winreg.OpenKey(key, skey_name) as skey:
                                    try:
                                        display_name, _ = winreg.QueryValueEx(skey, "DisplayName")
                                        if display_name:
                                            # Try to get InstallLocation or DisplayIcon
                                            exe_path = ""
                                            try:
                                                icon, _ = winreg.QueryValueEx(skey, "DisplayIcon")
                                                if icon and icon.lower().endswith(".exe"):
                                                    exe_path = icon.split(",")[0].strip('"')
                                            except OSError:
                                                pass

                                            lower_dn = display_name.lower()
                                            if lower_dn not in apps:
                                                apps[lower_dn] = AppInfo(
                                                    name=display_name,
                                                    executable_or_path=exe_path or display_name,
                                                    source="registry"
                                                )
                                    except OSError:
                                        pass
                            except OSError:
                                pass
                except OSError:
                    pass
        except ImportError:
            pass

        # 4. Standard PATH lookup for developer tools
        dev_tools = ["code", "cursor", "git", "python", "node", "npm", "wt", "spotify"]
        for tool in dev_tools:
            found = shutil.which(tool)
            if found:
                apps[tool.lower()] = AppInfo(name=tool.title(), executable_or_path=found, source="path")

        # 5. Common Spotify / Chrome / VS Code fallback locations
        special_paths = {
            "spotify": [
                os.path.expandvars(r"%APPDATA%\Spotify\Spotify.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\Spotify.exe"),
                r"C:\Program Files\Spotify\Spotify.exe"
            ],
            "google chrome": [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")
            ],
            "visual studio code": [
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
                r"C:\Program Files\Microsoft VS Code\Code.exe"
            ],
            "cursor": [
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\cursor\Cursor.exe")
            ]
        }
        for name, paths in special_paths.items():
            for p in paths:
                if os.path.exists(p):
                    apps[name] = AppInfo(name=name.title(), executable_or_path=p, source="special")
                    break

        # 6. Registered URI Protocols (Direct instant OS handler activation)
        URI_PROTOCOLS = {
            "whatsapp": "whatsapp:",
            "settings": "ms-settings:",
            "windows settings": "ms-settings:",
            "clock": "ms-clock:",
            "alarms": "ms-clock:",
            "photos": "ms-photos:",
            "microsoft store": "ms-windows-store:",
            "store": "ms-windows-store:",
            "todo": "ms-todo:",
            "microsoft todo": "ms-todo:",
            "teams": "msteams:",
            "microsoft teams": "msteams:",
            "phone link": "ms-phone:"
        }
        for uname, uri in URI_PROTOCOLS.items():
            if uname not in apps:
                apps[uname] = AppInfo(name=uname.title(), executable_or_path=uri, source="protocol", protocol_uri=uri)

        # 7. Common Android Mobile Packages (For remote companion / ADB execution)
        ANDROID_PACKAGES = {
            "whatsapp": "com.whatsapp",
            "spotify": "com.spotify.music",
            "youtube": "com.google.android.youtube",
            "chrome": "com.android.chrome",
            "gmail": "com.google.android.gm",
            "instagram": "com.instagram.android",
            "telegram": "org.telegram.messenger",
            "maps": "com.google.android.apps.maps",
            "camera": "com.android.camera",
            "phone": "com.android.dialer",
            "photos": "com.google.android.apps.photos"
        }
        for pname, pkg in ANDROID_PACKAGES.items():
            apk_key = f"android_{pname}"
            if apk_key not in apps:
                apps[apk_key] = AppInfo(
                    name=f"{pname.title()} (Mobile)",
                    executable_or_path=pkg,
                    source="android",
                    package_name=pkg
                )

        cls._cached_apps = apps
        cls._cache_time = now
        return apps

    @classmethod
    def find_app(cls, query: str) -> Optional[AppInfo]:
        """Fuzzy and alias match an application name."""
        clean_q = query.strip().lower()

        # Instant check for well-known Windows system tools (0.00001s)
        if clean_q in SYSTEM_APPS:
            return AppInfo(name=clean_q.title(), executable_or_path=SYSTEM_APPS[clean_q], source="system")

        apps = cls.get_installed_apps()

        # Common aliases (evaluated first so canonical branding takes precedence over generic App Paths stems)
        aliases = {
            "chrome": "google chrome",
            "vscode": "visual studio code",
            "vs code": "visual studio code",
            "code editor": "visual studio code",
            "editor": "visual studio code",
            "code": "visual studio code",
            "spotify": "spotify",
            "edge": "microsoft edge",
            "calc": "calculator",
            "explorer": "file explorer",
            "wa": "whatsapp",
            "whats app": "whatsapp",
            "telegram": "telegram desktop" if "telegram desktop" in apps else "telegram",
            "tg": "telegram",
            "teams": "microsoft teams",
            "ms teams": "microsoft teams",
        }
        if clean_q in aliases:
            target = aliases[clean_q]
            if target in apps:
                return apps[target]

        # Direct exact match
        if clean_q in apps:
            return apps[clean_q]

        # Substring / partial match
        for key, info in apps.items():
            if clean_q in key or key in clean_q or clean_q in info.name.lower():
                return info

        return None

    @classmethod
    def get_installed_messaging_apps(cls, force_refresh: bool = False) -> Dict[str, AppInfo]:
        """Return installed/discovered messaging applications (excluding bare web-login-only fallbacks)."""
        apps = cls.get_installed_apps(force_refresh=force_refresh)
        messaging: Dict[str, AppInfo] = {}
        canonical_patterns = {
            "whatsapp": ("whatsapp",),
            "telegram": ("telegram desktop", "telegram"),
            "teams": ("microsoft teams", "ms-teams", "teams"),
            "phone_link": ("phone link", "yourphone"),
            "slack": ("slack",),
            "discord": ("discord",),
            "signal": ("signal",),
        }
        for canonical, keys in canonical_patterns.items():
            for k in keys:
                info = apps.get(k)
                if info and info.source != "android":
                    messaging[canonical] = info
                    break
        return messaging

# Well-known web services for automatic browser fallback when desktop app is not installed
WEB_APP_URLS = {
    "youtube": "https://www.youtube.com",
    "whatsapp": "https://web.whatsapp.com",
    "netflix": "https://www.netflix.com",
    "prime video": "https://www.primevideo.com",
    "prime": "https://www.primevideo.com",
    "amazon": "https://www.amazon.com",
    "gmail": "https://mail.google.com",
    "google maps": "https://maps.google.com",
    "maps": "https://maps.google.com",
    "twitter": "https://twitter.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "github": "https://github.com",
    "linkedin": "https://www.linkedin.com",
    "chatgpt": "https://chatgpt.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "twitch": "https://www.twitch.tv",
    "spotify": "https://open.spotify.com",
    "discord": "https://discord.com/app",
    "telegram": "https://web.telegram.org",
    "canva": "https://www.canva.com",
    "notion": "https://www.notion.so",
    "figma": "https://www.figma.com",
}

def focus_existing_app(app_name: str, executable_or_path: Optional[str] = None) -> bool:
    """
    Attempts to bring an existing running application window to the foreground.
    Fast-checks running process names first to avoid unnecessary COM dispatch overhead (~1-4s) when not running.
    Returns True if an existing window was successfully focused, False if a fresh launch is needed.
    """
    clean_target = (Path(executable_or_path).stem if executable_or_path else app_name).lower().strip()
    target_stem = clean_target.replace(".exe", "")

    # 1. Fast O(N) process name scan (~15ms, avoids expensive 'exe' handle queries & COM init on cold launches)
    matching_pids: List[int] = []
    try:
        for proc in psutil.process_iter(['pid', 'name']):
            pname = (proc.info.get('name') or '').lower()
            pstem = pname[:-4] if pname.endswith(".exe") else pname
            if target_stem and (pstem == target_stem or pname == f"{target_stem}.exe"):
                matching_pids.append(proc.info['pid'])
    except Exception:
        pass

    if not matching_pids:
        return False

    # 2. Activate matching running window via WScript.Shell AppActivate only when process exists
    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        if shell.AppActivate(app_name):
            logger.info(f"Existing window for '{app_name}' brought to foreground via AppActivate.")
            return True
        if executable_or_path:
            stem = Path(executable_or_path).stem
            if stem.lower() != app_name.lower() and shell.AppActivate(stem):
                logger.info(f"Existing window for executable '{stem}' brought to foreground.")
                return True
        for pid in matching_pids:
            if shell.AppActivate(pid):
                logger.info(f"Existing process PID {pid} ({target_stem}) brought to foreground.")
                return True
    except Exception as ex:
        logger.debug(f"AppActivate check failed: {ex}")

    return False

def _has_visible_window_for_pids(target_pids: set) -> bool:
    """Return True if any process in `target_pids` owns a visible top-level Win32 window."""
    if sys.platform != "win32" or not target_pids:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found = [False]
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            if pid_val.value in target_pids:
                found[0] = True
                return False
            return True

        user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        return found[0]
    except Exception:
        return False


def _verify_app_launch(app_name: str, target: str, pid: Optional[int] = None, timeout: float = 0.8) -> Tuple[ExecutionStatus, Dict[str, Any]]:
    """Verify launch stages honestly: process_running vs real Win32 visible window detection."""
    import time
    stem = (Path(target).stem if target and not target.startswith(("http://", "https://", "shell:", "ms-")) else app_name).lower().replace(".exe", "").strip()
    deadline = time.monotonic() + timeout
    saw_process = False
    found_pid: Optional[int] = None

    while time.monotonic() < deadline:
        matching_pids = set()
        # 1. Check explicit PID if spawned via Popen
        if isinstance(pid, int):
            try:
                proc = psutil.Process(pid)
                if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                    saw_process = True
                    found_pid = pid
                    matching_pids.add(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        # 2. Check running processes by executable stem
        if stem and len(stem) >= 3:
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    pname = (proc.info.get("name") or "").lower().replace(".exe", "")
                    if pname == stem:
                        saw_process = True
                        if found_pid is None:
                            found_pid = proc.info["pid"]
                        matching_pids.add(proc.info["pid"])
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue

        if matching_pids and _has_visible_window_for_pids(matching_pids):
            return ExecutionStatus.VERIFIED, {
                "pid": found_pid,
                "process_running": True,
                "window_detected": True,
                "window_visible": True,
                "stage": "window_visible",
            }

        time.sleep(0.1)

    if saw_process:
        return ExecutionStatus.STARTED, {
            "pid": found_pid,
            "process_running": True,
            "window_detected": False,
            "window_visible": False,
            "stage": "process_running",
        }
    return ExecutionStatus.STARTED, {
        "pid": pid,
        "process_running": False,
        "window_detected": False,
        "window_visible": False,
        "stage": "launch_requested",
    }


# ==========================================
# Tool: open_app
# ==========================================
class OpenAppInput(BaseModel):
    app_name: str = Field(description="Name of the application to open, e.g. 'Google Chrome', 'VS Code', 'Spotify', 'YouTube'")

class OpenAppTool(BaseTool):
    name = "open_app"
    description = "Opens an application on Windows. Prioritizes native desktop app first; if not installed, automatically opens in browser."
    permission_level = PermissionLevel.SAFE
    args_schema = OpenAppInput

    def execute(self, app_name: str) -> ToolResult:
        if not permission_manager.is_permitted("app_control"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Application Control permission is currently disabled in your DADUS settings. Please enable Application Control in settings to allow me to open applications.",
                error="PERMISSION_DENIED"
            )

        clean_name = app_name.strip().lower()
        if not clean_name:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.ACCEPTED,
                message="Boss, which application would you like me to open?",
                needs_clarification=True,
                clarification_type="app_choice",
            )
        logger.info(f"Executing open_app for '{app_name}'")

        # 1. First priority: Check for installed native desktop application (cached registry, start menu, PATH)
        app_info = AppDetector.find_app(app_name)
        if not app_info:
            resolved = shutil.which(app_name)
            if resolved:
                app_info = AppInfo(name=app_name, executable_or_path=resolved, source="path")

        # If found as a local app, focus existing window or launch it
        if app_info:
            target = app_info.executable_or_path

            # If application window is already running, switch to it instead of spawning duplicate processes
            if focus_existing_app(app_info.name, target):
                return self._build_success_result(
                    app_info.name, "window_focused", target,
                    execution_status=ExecutionStatus.VERIFIED,
                    extra_data={"window_detected": True, "process_running": True}
                )

            try:
                # 1. Direct AppID or shell:AppsFolder launch (Windows Store / UWP apps)
                if app_info.app_id or target.lower().startswith("shell:appsfolder\\"):
                    shell_target = target if target.lower().startswith("shell:appsfolder\\") else f"shell:AppsFolder\\{app_info.app_id}"
                    os.startfile(shell_target)
                    status, meta = _verify_app_launch(app_info.name, target, timeout=0.6)
                    return self._build_success_result(app_info.name, "store_app", shell_target, execution_status=status, extra_data=meta)

                # 2. Registered URI Protocol launch (e.g. whatsapp:, ms-settings:, ms-clock:)
                if app_info.protocol_uri:
                    os.startfile(app_info.protocol_uri)
                    status, meta = _verify_app_launch(app_info.name, target, timeout=0.5)
                    return self._build_success_result(app_info.name, "protocol_app", app_info.protocol_uri, execution_status=status, extra_data=meta)

                # 3. Android companion package launch (via ADB bridge if available)
                if app_info.package_name:
                    from app.platform.adb_bridge import adb_bridge
                    if adb_bridge.is_available:
                        launched = adb_bridge.launch_package(app_info.package_name)
                        if launched:
                            return self._build_success_result(app_info.name, "android_package", app_info.package_name, execution_status=ExecutionStatus.STARTED)

                # 4. Direct verified Win32 executable or .lnk launch
                spawned_pid = None
                if target.lower().endswith(".lnk") or os.path.exists(target):
                    os.startfile(target)
                else:
                    proc = subprocess.Popen([target], shell=False)
                    spawned_pid = getattr(proc, "pid", None)

                status, meta = _verify_app_launch(app_info.name, target, pid=spawned_pid, timeout=0.8)
                return self._build_success_result(app_info.name, "desktop_app", target, execution_status=status, extra_data=meta)
            except Exception as ex:
                logger.warning(f"Local app launch failed for '{app_name}', falling back to web: {ex}")

        # 2. Second priority: If not installed locally, check known web services (YouTube, ChatGPT, Spotify Web, etc.)
        if clean_name in WEB_APP_URLS:
            fallback_url = WEB_APP_URLS[clean_name]
            try:
                from app.tools.browser import launch_browser_url_verified
                ok, br_status, br_err = launch_browser_url_verified(fallback_url)
                if ok:
                    return self._build_success_result(app_name, "browser_fallback", fallback_url, execution_status=br_status)
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=br_status,
                    message=f"Boss, I couldn't open {app_name} in your browser.",
                    error=br_err or "BROWSER_LAUNCH_FAILED"
                )
            except Exception as web_ex:
                logger.error(f"Failed to open browser for '{app_name}': {web_ex}")

        # 3. Partial Web App matching or Search Fallback
        fallback_url = None
        for key, url in WEB_APP_URLS.items():
            if len(key) >= 3 and (key in clean_name or clean_name in key):
                fallback_url = url
                break

        if not fallback_url:
            # If query looks like a domain name (e.g. "google.com")
            if "." in clean_name and not clean_name.endswith(".exe"):
                fallback_url = f"https://{clean_name}"
            elif any(w in clean_name for w in ["search", "web", "site"]):
                fallback_url = f"https://www.google.com/search?q={clean_name}"

        if fallback_url:
            try:
                from app.tools.browser import launch_browser_url_verified
                ok, br_status, br_err = launch_browser_url_verified(fallback_url)
                if ok:
                    return self._build_success_result(app_name, "browser_fallback", fallback_url, execution_status=br_status)
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=br_status,
                    message=f"Boss, I couldn't open {app_name} in your browser.",
                    error=br_err or "BROWSER_LAUNCH_FAILED"
                )
            except Exception as web_ex:
                logger.error(f"Failed to open browser for '{app_name}': {web_ex}")

        return ToolResult(
            tool_name=self.name,
            success=False,
            message=f"Boss, I couldn't find '{app_name}' installed as an app or as a recognized web service.",
            error="APP_NOT_FOUND"
        )

    def _build_success_result(
        self,
        app_name: str,
        mode: str,
        target: str,
        execution_status: ExecutionStatus = ExecutionStatus.STARTED,
        extra_data: Optional[Dict[str, Any]] = None
    ) -> ToolResult:
        # Standard clean app launch response: opens directly without asking redundant questions
        if mode == "browser_fallback":
            msg = f"Opening {app_name.title()} in your browser, boss."
        elif mode == "window_focused":
            msg = f"Switched to {app_name.title()}, boss."
        else:
            msg = f"Opening {app_name.title()}, boss."
        url_target = target if (isinstance(target, str) and (target.startswith("http://") or target.startswith("https://"))) else None
        payload = {"app_name": app_name, "target": target, "mode": mode, "url": url_target}
        if extra_data:
            payload.update(extra_data)
        return ToolResult(
            tool_name=self.name,
            success=True,
            execution_status=execution_status,
            message=msg,
            data=payload
        )


# ==========================================
# Tool: close_app
# ==========================================
class CloseAppInput(BaseModel):
    app_name: str = Field(description="Name of the application to close, e.g. 'Chrome', 'Notepad'")

class CloseAppTool(BaseTool):
    name = "close_app"
    description = "Closes a running desktop application on Windows."
    permission_level = PermissionLevel.SAFE
    args_schema = CloseAppInput

    def execute(self, app_name: str) -> ToolResult:
        if not permission_manager.is_permitted("app_control"):
            return ToolResult(
                tool_name=self.name,
                success=False,
                message="Boss, the Application Control permission is currently disabled in your DADUS settings. Please enable Application Control in settings to allow me to close applications.",
                error="PERMISSION_DENIED"
            )

        clean_name = app_name.strip().lower()
        if not clean_name:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message="Boss, please tell me which application to close.",
                error="MISSING_APP_NAME",
            )
        target_patterns = {clean_name, f"{clean_name}.exe"}

        # Aliases for exact process names (prevents short substring kills like 'code' hitting unrelated processes)
        alias_proc = {
            "chrome": ["chrome.exe"],
            "google chrome": ["chrome.exe"],
            "vs code": ["code.exe"],
            "vscode": ["code.exe"],
            "visual studio code": ["code.exe"],
            "spotify": ["spotify.exe"],
            "notepad": ["notepad.exe"],
            "calculator": ["calculatorapp.exe", "calculator.exe", "calc.exe"],
            "edge": ["msedge.exe"],
            "microsoft edge": ["msedge.exe"],
        }
        if clean_name in alias_proc:
            target_patterns.update(alias_proc[clean_name])

        protected_system_procs = {
            "csrss.exe", "winlogon.exe", "lsass.exe", "services.exe",
            "explorer.exe", "dwm.exe", "taskhostw.exe", "smss.exe", "svchost.exe",
        }
        self_pid = os.getpid()

        candidate_procs = []
        access_denied_count = 0
        for proc in psutil.process_iter(['pid', 'name']):
            try:
                pid = proc.info.get('pid')
                pname = proc.info['name'].lower() if proc.info['name'] else ""
                if not pname or pid == self_pid or pname in protected_system_procs:
                    continue
                pstem = Path(pname).stem
                if pname in target_patterns or pstem in target_patterns:
                    candidate_procs.append((proc, pname))
            except psutil.AccessDenied:
                access_denied_count += 1
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue

        distinct_names = sorted({pname for _, pname in candidate_procs})
        if len(distinct_names) > 1 and clean_name not in alias_proc:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.ACCEPTED,
                message=f"Boss, multiple processes match '{app_name}': {', '.join(distinct_names)}. Which one should I close?",
                needs_clarification=True,
                clarification_type="app_choice",
                options=distinct_names,
            )

        targeted_procs = []
        for proc, _ in candidate_procs:
            try:
                proc.terminate()
                targeted_procs.append(proc)
            except psutil.AccessDenied:
                access_denied_count += 1
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue

        if targeted_procs:
            gone, alive = psutil.wait_procs(targeted_procs, timeout=1.5)
            closed_count = len(gone)
            if alive and closed_count == 0:
                return ToolResult(
                    tool_name=self.name,
                    success=False,
                    execution_status=ExecutionStatus.FAILED,
                    message=f"Boss, I sent a close signal to {app_name}, but {len(alive)} process(es) are still running.",
                    error="PROCESS_STILL_RUNNING",
                    data={"closed_processes": 0, "still_running": len(alive)}
                )
            return ToolResult(
                tool_name=self.name,
                success=True,
                execution_status=ExecutionStatus.VERIFIED if not alive else ExecutionStatus.STARTED,
                message=f"Closed {app_name}." if not alive else f"Terminated {closed_count} process(es) for {app_name}; {len(alive)} shutting down.",
                data={"closed_processes": closed_count, "still_running": len(alive), "verified": not alive}
            )
        if access_denied_count > 0:
            return ToolResult(
                tool_name=self.name,
                success=False,
                execution_status=ExecutionStatus.FAILED,
                message=f"Boss, permission was denied while trying to close {app_name}.",
                error="ACCESS_DENIED",
                data={"closed_processes": 0}
            )
        return ToolResult(
            tool_name=self.name,
            success=False,
            execution_status=ExecutionStatus.FAILED,
            message=f"Boss, {app_name} is not currently running.",
            error="APP_NOT_RUNNING",
            data={"closed_processes": 0}
        )

# ==========================================
# Tool: list_installed_apps
# ==========================================
class ListAppsInput(BaseModel):
    filter: Optional[str] = Field(default=None, description="Optional text filter to search for applications")

class ListInstalledAppsTool(BaseTool):
    name = "list_installed_apps"
    description = "Lists installed desktop applications on the system."
    permission_level = PermissionLevel.SAFE
    args_schema = ListAppsInput

    def execute(self, filter: Optional[str] = None) -> ToolResult:
        apps = AppDetector.get_installed_apps()
        app_list = []
        filter_lower = filter.lower() if filter else None

        for key, info in sorted(apps.items(), key=lambda x: x[1].name):
            if filter_lower and filter_lower not in key and filter_lower not in info.name.lower():
                continue
            app_list.append(info.name)

        unique_apps = sorted(list(set(app_list)))
        return ToolResult(
            tool_name=self.name,
            success=True,
            message=f"Found {len(unique_apps)} applications.",
            data={"apps": unique_apps[:50]}  # limit output for readability
        )
