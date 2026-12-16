"""Reusable Windows UI Automation (UIA) & Win32 input engine for DADUS.

Built exclusively on dependencies already included in DADUS (`comtypes`, `pywin32`,
`psutil`, and Windows `UIAutomationCore.dll` / `ctypes`) so no extra third-party
automation binaries or packages are required for dev or Windows EXE releases.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import logging
import os
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("DADUS.Platform.UIA")

# Standard UI Automation ControlType IDs (UIA_ControlTypeIds)
UIA_BUTTON = 50000
UIA_EDIT = 50004
UIA_HYPERLINK = 50005
UIA_LIST = 50008
UIA_LIST_ITEM = 50007
UIA_MENU = 50009
UIA_MENU_ITEM = 50011
UIA_TEXT = 50020
UIA_TOOLBAR = 50021
UIA_DOCUMENT = 50030
UIA_WINDOW = 50032
UIA_PANE = 50033
UIA_CUSTOM = 50025
UIA_GROUP = 50026
UIA_DATA_GRID = 50028
UIA_DATA_ITEM = 50029

CONTROL_TYPE_NAMES: Dict[int, str] = {
    UIA_BUTTON: "button",
    UIA_EDIT: "edit",
    UIA_HYPERLINK: "hyperlink",
    UIA_LIST: "list",
    UIA_LIST_ITEM: "listitem",
    UIA_MENU: "menu",
    UIA_MENU_ITEM: "menuitem",
    UIA_TEXT: "text",
    UIA_TOOLBAR: "toolbar",
    UIA_DOCUMENT: "document",
    UIA_WINDOW: "window",
    UIA_PANE: "pane",
    UIA_CUSTOM: "custom",
    UIA_GROUP: "group",
    UIA_DATA_GRID: "datagrid",
    UIA_DATA_ITEM: "dataitem",
}

# Standard UIA Pattern IDs
UIA_INVOKE_PATTERN_ID = 10000
UIA_VALUE_PATTERN_ID = 10002
UIA_TEXT_PATTERN_ID = 10014

# Key virtual codes for SendInput
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_TAB = 0x09
VK_BACK = 0x08
VK_A = 0x41
VK_C = 0x43
VK_F = 0x46
VK_V = 0x56

_KEYEVENTF_KEYUP = 0x0002
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1


@dataclass
class WindowMatch:
    """Represents a visible Windows desktop window."""
    hwnd: int
    title: str
    class_name: str
    pid: int
    process_name: str
    rect: Tuple[int, int, int, int] = (0, 0, 0, 0)


@dataclass
class UIAElementInfo:
    """Sanitized representation of a UI Automation element."""
    name: str
    control_type: int
    control_type_name: str
    automation_id: str = ""
    class_name: str = ""
    aria_role: str = ""
    rect: Tuple[int, int, int, int] = (0, 0, 0, 0)
    value: Optional[str] = None
    is_enabled: bool = True
    is_offscreen: bool = False
    is_password: bool = False
    raw_element: Any = field(default=None, repr=False, compare=False)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "control_type": self.control_type_name,
            "automation_id": self.automation_id,
            "aria_role": self.aria_role,
            "rect": list(self.rect),
            "is_enabled": self.is_enabled,
            "is_offscreen": self.is_offscreen,
            "value": None if self.is_password else self.value,
        }


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _send_inputs(inputs: List[_INPUT]) -> bool:
    if sys.platform != "win32" or not inputs:
        return False
    arr = (_INPUT * len(inputs))(*inputs)
    sent = ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    return sent == len(inputs)


_KEYEVENTF_UNICODE = 0x0004


def _send_vk_combo(*vk_codes: int) -> bool:
    """Press modifier+key sequence cleanly using Win32 SendInput with hardware scan codes."""
    if sys.platform != "win32" or not vk_codes:
        return False
    inputs: List[_INPUT] = []
    for vk in vk_codes:
        scan = int(ctypes.windll.user32.MapVirtualKeyW(vk, 0))
        inputs.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan))))
    for vk in reversed(vk_codes):
        scan = int(ctypes.windll.user32.MapVirtualKeyW(vk, 0))
        inputs.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=_KEYEVENTF_KEYUP))))
    return _send_inputs(inputs)


def _send_unicode_text(text: str) -> bool:
    """Type Unicode characters directly into the focused input via KEYEVENTF_UNICODE."""
    if sys.platform != "win32" or not text:
        return False
    inputs: List[_INPUT] = []
    for ch in text:
        if ch == "\n":
            scan = int(ctypes.windll.user32.MapVirtualKeyW(VK_RETURN, 0))
            inputs.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=VK_RETURN, wScan=scan))))
            inputs.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=VK_RETURN, wScan=scan, dwFlags=_KEYEVENTF_KEYUP))))
            continue
        code = ord(ch)
        inputs.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=_KEYEVENTF_UNICODE))))
        inputs.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP))))
    return _send_inputs(inputs)


class WindowsUIAClient:
    """Thread-safe Windows UI Automation wrapper using comtypes + UIAutomationCore.dll."""

    def __init__(self) -> None:
        self._allow_real_in_pytest = False
        self._dpi_initialized = False

    def _ensure_dpi_aware(self) -> None:
        if self._dpi_initialized or sys.platform != "win32":
            return
        self._dpi_initialized = True
        try:
            # Per-Monitor v2 DPI awareness keeps UIA BoundingRectangles aligned with SetCursorPos
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

    def _can_touch_desktop(self) -> bool:
        if sys.platform != "win32":
            return False
        # Guard automated pytest runs from inadvertently manipulating live user windows
        if os.environ.get("PYTEST_CURRENT_TEST") and not self._allow_real_in_pytest:
            return False
        self._ensure_dpi_aware()
        return True

    def is_available(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import comtypes.client  # noqa: F401
            import win32gui  # noqa: F401
            return True
        except Exception:
            return False

    def _get_uia(self) -> Tuple[Any, Any]:
        import comtypes
        import comtypes.client

        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=mod.IUIAutomation,
        )
        return mod, uia

    def find_windows(
        self,
        *,
        title_contains: Optional[str] = None,
        process_names: Optional[Sequence[str]] = None,
        class_names: Optional[Sequence[str]] = None,
        include_hidden: bool = False,
    ) -> List[WindowMatch]:
        """Find desktop windows matching optional title/process/class filters."""
        if not self._can_touch_desktop():
            return []
        try:
            import psutil
            import win32gui
            import win32process
        except Exception:
            return []

        proc_filter = {p.lower().replace(".exe", "") for p in (process_names or []) if p}
        class_filter = {c.lower() for c in (class_names or []) if c}
        title_needle = (title_contains or "").strip().lower()
        pid_name_cache: Dict[int, str] = {}
        matches: List[WindowMatch] = []

        def _enum_cb(hwnd: int, _extra: Any) -> bool:
            try:
                if not include_hidden and not win32gui.IsWindowVisible(hwnd):
                    return True
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                cls_name = (win32gui.GetClassName(hwnd) or "").strip()
                if not title and not proc_filter:
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid not in pid_name_cache:
                    try:
                        pid_name_cache[pid] = psutil.Process(pid).name()
                    except Exception:
                        pid_name_cache[pid] = ""
                pname = pid_name_cache[pid]
                pstem = pname.lower().replace(".exe", "")

                if proc_filter and pstem not in proc_filter:
                    return True
                if class_filter and cls_name.lower() not in class_filter:
                    return True
                if title_needle and title_needle not in title.lower():
                    return True

                try:
                    rect = tuple(int(x) for x in win32gui.GetWindowRect(hwnd))
                except Exception:
                    rect = (0, 0, 0, 0)
                matches.append(
                    WindowMatch(
                        hwnd=int(hwnd),
                        title=title,
                        class_name=cls_name,
                        pid=int(pid),
                        process_name=pname,
                        rect=rect,  # type: ignore[arg-type]
                    )
                )
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception as ex:
            logger.debug(f"EnumWindows error: {ex}")
        return matches

    def get_foreground_window_info(self) -> Optional[WindowMatch]:
        if not self._can_touch_desktop():
            return None
        try:
            import psutil
            import win32gui
            import win32process

            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return None
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            cls_name = (win32gui.GetClassName(hwnd) or "").strip()
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            pname = ""
            try:
                pname = psutil.Process(pid).name()
            except Exception:
                pass
            rect = tuple(int(x) for x in win32gui.GetWindowRect(hwnd))
            return WindowMatch(hwnd=int(hwnd), title=title, class_name=cls_name, pid=int(pid), process_name=pname, rect=rect)  # type: ignore[arg-type]
        except Exception:
            return None

    def bring_window_to_foreground(self, hwnd: int, wait_s: float = 0.25) -> bool:
        """Restore and safely foreground a target HWND."""
        if not self._can_touch_desktop() or not hwnd:
            return False
        try:
            import win32con
            import win32gui
            import win32process

            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

            fg_hwnd = win32gui.GetForegroundWindow()
            fg_tid = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            attached = False
            if fg_tid and fg_tid != cur_tid:
                attached = bool(ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, True))
            try:
                win32gui.BringWindowToTop(hwnd)
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                # Fallback Alt-tap technique allowed by Windows foreground lock
                _send_vk_combo(VK_MENU)
                win32gui.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
            time.sleep(max(0.05, wait_s))
            return win32gui.GetForegroundWindow() == hwnd
        except Exception as ex:
            logger.debug(f"Foreground switch failed for hwnd={hwnd}: {ex}")
            return False

    def _element_to_info(self, mod: Any, elem: Any, *, read_value: bool = False) -> Optional[UIAElementInfo]:
        try:
            ctype = int(elem.CurrentControlType)
            is_pwd = bool(getattr(elem, "CurrentIsPassword", False))
            name = "" if is_pwd else str(elem.CurrentName or "").strip()
            aid = str(getattr(elem, "CurrentAutomationId", "") or "").strip()
            cls = str(getattr(elem, "CurrentClassName", "") or "").strip()
            aria = str(getattr(elem, "CurrentAriaRole", "") or "").strip()
            enabled = bool(getattr(elem, "CurrentIsEnabled", True))
            offscreen = bool(getattr(elem, "CurrentIsOffscreen", False))
            try:
                r = elem.CurrentBoundingRectangle
                rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            except Exception:
                rect = (0, 0, 0, 0)

            val: Optional[str] = None
            if read_value and not is_pwd:
                val = self._read_element_value(mod, elem)

            return UIAElementInfo(
                name=name,
                control_type=ctype,
                control_type_name=CONTROL_TYPE_NAMES.get(ctype, str(ctype)),
                automation_id=aid,
                class_name=cls,
                aria_role=aria,
                rect=rect,
                value=val,
                is_enabled=enabled,
                is_offscreen=offscreen,
                is_password=is_pwd,
                raw_element=elem,
            )
        except Exception:
            return None

    def _read_element_value(self, mod: Any, elem: Any) -> Optional[str]:
        if bool(getattr(elem, "CurrentIsPassword", False)):
            return None
        try:
            pat = elem.GetCurrentPattern(UIA_VALUE_PATTERN_ID)
            if pat:
                vpat = pat.QueryInterface(mod.IUIAutomationValuePattern)
                return str(vpat.CurrentValue or "")
        except Exception:
            pass
        try:
            pat = elem.GetCurrentPattern(UIA_TEXT_PATTERN_ID)
            if pat:
                tpat = pat.QueryInterface(mod.IUIAutomationTextPattern)
                doc_range = tpat.DocumentRange
                if doc_range:
                    return str(doc_range.GetText(1000) or "")
        except Exception:
            pass
        return None

    def find_first_document(self, hwnd: int) -> Any:
        """Return the first UIA Document subtree inside a WebView2/browser window to avoid mirror scans."""
        if not self._can_touch_desktop() or not hwnd:
            return None
        try:
            mod, uia = self._get_uia()
            root = uia.ElementFromHandle(hwnd)
            if not root:
                return None
            cond = uia.CreatePropertyCondition(mod.UIA_ControlTypePropertyId, UIA_DOCUMENT)
            return root.FindFirst(mod.TreeScope_Descendants, cond)
        except Exception:
            return None

    def snapshot_tree(
        self,
        hwnd: int,
        *,
        max_nodes: int = 450,
        control_types: Optional[Sequence[int]] = None,
        read_values: bool = False,
        rect_bounds: Optional[Tuple[int, int, int, int]] = None,
        max_scan: Optional[int] = None,
        root_element: Any = None,
    ) -> List[UIAElementInfo]:
        """Collect structured UIA descendant elements for a window with optional spatial filtering."""
        if not self._can_touch_desktop() or (not hwnd and root_element is None):
            return []
        try:
            mod, uia = self._get_uia()
            root = root_element if root_element is not None else uia.ElementFromHandle(hwnd)
            if not root:
                return []

            if control_types:
                conds = [uia.CreatePropertyCondition(mod.UIA_ControlTypePropertyId, int(ct)) for ct in control_types]
                cond = conds[0]
                for c in conds[1:]:
                    cond = uia.CreateOrCondition(cond, c)
            else:
                cond = uia.CreateTrueCondition()

            arr = root.FindAll(mod.TreeScope_Descendants, cond)
            if not arr:
                return []
            scan_limit = min(int(arr.Length), max_scan if max_scan is not None else max(max_nodes, 2500))
            out: List[UIAElementInfo] = []
            seen_nodes = set()
            for idx in range(scan_limit):
                try:
                    raw_el = arr.GetElement(idx)
                    if rect_bounds is not None:
                        b = raw_el.CurrentBoundingRectangle
                        cx = (int(b.left) + int(b.right)) / 2.0
                        cy = (int(b.top) + int(b.bottom)) / 2.0
                        if cx < rect_bounds[0] or cy < rect_bounds[1] or cx > rect_bounds[2] or cy > rect_bounds[3]:
                            continue
                except Exception:
                    continue
                info = self._element_to_info(mod, raw_el, read_value=read_values)
                if info is not None:
                    dedup_key = (info.control_type, info.aria_role, info.name, info.rect, info.automation_id)
                    if dedup_key in seen_nodes:
                        continue
                    seen_nodes.add(dedup_key)
                    out.append(info)
                    if len(out) >= max_nodes:
                        break
            return out
        except Exception as ex:
            logger.debug(f"UIA snapshot failed for hwnd={hwnd}: {ex}")
            return []

    def read_element_text(self, elem_info: UIAElementInfo) -> str:
        """Read current text/value of an element without leaking password controls."""
        if not self._can_touch_desktop() or elem_info.is_password or elem_info.raw_element is None:
            return ""
        try:
            mod, _ = self._get_uia()
            val = self._read_element_value(mod, elem_info.raw_element)
            if val is not None:
                return val
            return elem_info.name or ""
        except Exception:
            return elem_info.name or ""

    def click_element(self, elem_info: UIAElementInfo, hwnd: Optional[int] = None) -> bool:
        """Invoke a UIA element safely via InvokePattern or centered coordinate click."""
        if not self._can_touch_desktop() or elem_info.raw_element is None:
            return False
        if hwnd:
            self.bring_window_to_foreground(hwnd, wait_s=0.1)

        try:
            mod, _ = self._get_uia()
            pat = elem_info.raw_element.GetCurrentPattern(UIA_INVOKE_PATTERN_ID)
            if pat:
                inv = pat.QueryInterface(mod.IUIAutomationInvokePattern)
                inv.Invoke()
                return True
        except Exception:
            pass

        # Coordinate click fallback inside element center
        left, top, right, bottom = elem_info.rect
        if right > left and bottom > top:
            cx = (left + right) // 2
            cy = (top + bottom) // 2
            return self.click_point(cx, cy)

        try:
            elem_info.raw_element.SetFocus()
            return True
        except Exception:
            return False

    def click_point(self, x: int, y: int) -> bool:
        if not self._can_touch_desktop():
            return False
        try:
            ctypes.windll.user32.SetCursorPos(int(x), int(y))
            time.sleep(0.03)
            down = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=_MOUSEEVENTF_LEFTDOWN)))
            up = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(dwFlags=_MOUSEEVENTF_LEFTUP)))
            return _send_inputs([down, up])
        except Exception:
            return False

    def set_clipboard_text(self, text: str) -> Optional[str]:
        """Set clipboard text via win32clipboard and return previous text if readable."""
        if sys.platform != "win32":
            return None
        import win32clipboard
        import win32con

        prev: Optional[str] = None
        for _ in range(3):
            try:
                win32clipboard.OpenClipboard()
                try:
                    if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                        prev = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                except Exception:
                    prev = None
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
                return prev
            except Exception:
                time.sleep(0.05)
            finally:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
        return prev

    def _restore_clipboard_text(self, prev: Optional[str]) -> None:
        if sys.platform != "win32" or prev is None:
            return
        import win32clipboard
        import win32con

        try:
            win32clipboard.OpenClipboard()
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(prev, win32con.CF_UNICODETEXT)
        except Exception:
            pass
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:
                pass

    def focus_and_set_text(
        self,
        hwnd: int,
        elem_info: UIAElementInfo,
        text: str,
        *,
        clear_existing: bool = True,
        prefer_paste: bool = False,
    ) -> bool:
        """Focus a target edit/document control and enter text reliably (WebView2, Win32, Qt)."""
        if not self._can_touch_desktop() or elem_info.is_password or elem_info.raw_element is None:
            return False

        self.bring_window_to_foreground(hwnd, wait_s=0.14)
        try:
            elem_info.raw_element.SetFocus()
        except Exception:
            pass
        time.sleep(0.05)
        left, top, right, bottom = elem_info.rect
        if right > left and bottom > top and not elem_info.is_offscreen:
            # Click physically inside WebView2/custom inputs AFTER SetFocus so the DOM caret stays active
            self.click_point((left + right) // 2, (top + bottom) // 2)
            time.sleep(0.1)

        if clear_existing:
            _send_vk_combo(VK_CONTROL, VK_A)
            time.sleep(0.04)
            _send_vk_combo(VK_BACK)
            time.sleep(0.04)

        if not text:
            try:
                mod, _ = self._get_uia()
                pat = elem_info.raw_element.GetCurrentPattern(UIA_VALUE_PATTERN_ID)
                if pat:
                    vpat = pat.QueryInterface(mod.IUIAutomationValuePattern)
                    if not bool(getattr(vpat, "CurrentIsReadOnly", False)):
                        vpat.SetValue("")
            except Exception:
                pass
            return True

        # Strategy 1: Direct Unicode keyboard events for concise text (triggers WebView2 React onInput reliably)
        if not prefer_paste and "\n" not in text and len(text) <= 180:
            if _send_unicode_text(text):
                time.sleep(0.16)
                raw_cur = self.read_element_text(elem_info)
                if raw_cur is None or text.strip() in raw_cur.strip():
                    return True

        # Strategy 2: Re-focus and Clipboard Ctrl+V paste (for multiline/long strings or missed key events)
        if right > left and bottom > top and not elem_info.is_offscreen:
            self.click_point((left + right) // 2, (top + bottom) // 2)
            time.sleep(0.08)
        prev_clip = self.set_clipboard_text(text)
        try:
            _send_vk_combo(VK_CONTROL, VK_V)
            time.sleep(0.22)
            cur = (self.read_element_text(elem_info) or "").strip()
            if text.strip() in cur:
                return True
        finally:
            self._restore_clipboard_text(prev_clip)

        # Strategy 3: Native UIA ValuePattern fallback
        try:
            mod, _ = self._get_uia()
            pat = elem_info.raw_element.GetCurrentPattern(UIA_VALUE_PATTERN_ID)
            if pat:
                vpat = pat.QueryInterface(mod.IUIAutomationValuePattern)
                if not bool(getattr(vpat, "CurrentIsReadOnly", False)):
                    vpat.SetValue(text)
                    time.sleep(0.1)
                    return True
        except Exception:
            pass

        return True

    def press_key(self, key_name: str, hwnd: Optional[int] = None) -> bool:
        if not self._can_touch_desktop():
            return False
        if hwnd:
            self.bring_window_to_foreground(hwnd, wait_s=0.08)
        key_map = {
            "enter": (VK_RETURN,),
            "return": (VK_RETURN,),
            "escape": (VK_ESCAPE,),
            "esc": (VK_ESCAPE,),
            "tab": (VK_TAB,),
            "backspace": (VK_BACK,),
            "ctrl+f": (VK_CONTROL, VK_F),
            "ctrl+a": (VK_CONTROL, VK_A),
            "ctrl+c": (VK_CONTROL, VK_C),
            "ctrl+v": (VK_CONTROL, VK_V),
        }
        seq = key_map.get((key_name or "").strip().lower())
        if not seq:
            return False
        return _send_vk_combo(*seq)


uia_client = WindowsUIAClient()
