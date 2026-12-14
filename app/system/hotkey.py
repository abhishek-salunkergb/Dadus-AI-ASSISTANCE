"""Global system-wide hotkey listener for DADUS.
Allows summoning DADUS from anywhere in Windows (e.g. Alt + Shift + D)
just like holding the iPhone Side Button for Siri.
"""
import sys
import ctypes
import ctypes.wintypes
import threading
import logging
from typing import Callable, Optional

logger = logging.getLogger("DADUS.Hotkey")

# Windows message constants
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_SHIFT = 0x0004
HOTKEY_ID = 1001

class GlobalHotkeyListener:
    """Listens for a global Windows hotkey across all applications."""

    def __init__(self, key: str = "D", modifiers: int = MOD_ALT | MOD_SHIFT):
        self.key = ord(key.upper())
        self.modifiers = modifiers
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._running = False
        self.is_registered = False
        self.last_error: Optional[str] = None
        self._callback: Optional[Callable[[], None]] = None
        self._ready_event: Optional[threading.Event] = None

    def start(self, callback: Callable[[], None], timeout: float = 1.5) -> bool:
        """Start listening for the global hotkey and verify OS registration."""
        if self._running and self.is_registered:
            return True

        if sys.platform != "win32":
            self.last_error = "UNSUPPORTED_PLATFORM"
            return False

        self._callback = callback
        self._running = True
        self.is_registered = False
        self.last_error = None
        self._ready_event = threading.Event()
        self._thread = threading.Thread(target=self._message_loop, daemon=True)
        self._thread.start()

        # Wait for real background thread to confirm RegisterHotKey result
        if isinstance(threading.Thread, type) and isinstance(self._thread, threading.Thread):
            if not self._ready_event.wait(timeout=timeout):
                self.last_error = "Hotkey registration timed out."
                self._running = False
                return False
            if not self.is_registered:
                self._running = False
                return False

        logger.info("Global hotkey registered: Alt + Shift + D")
        return True

    def stop(self) -> None:
        """Stop listening and unregister hotkey."""
        self._running = False
        self.is_registered = False
        if self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if isinstance(threading.Thread, type) and isinstance(self._thread, threading.Thread) and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        logger.info("Global hotkey unregistered.")

    def _message_loop(self) -> None:
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._thread_id = kernel32.GetCurrentThreadId()

            success = user32.RegisterHotKey(0, HOTKEY_ID, self.modifiers, self.key)
            if not success:
                self.is_registered = False
                self.last_error = "RegisterHotKey failed (hotkey may already be occupied by another application)."
                logger.warning(self.last_error)
                if self._ready_event:
                    self._ready_event.set()
                return

            self.is_registered = True
            if self._ready_event:
                self._ready_event.set()

            try:
                msg = ctypes.wintypes.MSG()
                while self._running:
                    res = user32.GetMessageW(ctypes.byref(msg), 0, 0, 0)
                    if res <= 0:
                        break

                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                        logger.info("Global hotkey triggered!")
                        if self._callback:
                            threading.Thread(target=self._callback, daemon=True).start()

                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                user32.UnregisterHotKey(0, HOTKEY_ID)
                self.is_registered = False
        except Exception as ex:
            self.is_registered = False
            self.last_error = str(ex)
            logger.error(f"Global hotkey thread error: {ex}")
            if self._ready_event:
                self._ready_event.set()

global_hotkey = GlobalHotkeyListener()
