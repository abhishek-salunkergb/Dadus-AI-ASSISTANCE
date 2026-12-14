"""Main application entry point for DADUS Personal AI Assistant."""
import sys
import os
from pathlib import Path

# Ensure project root is in sys.path so running directly via `python app/main.py` works seamlessly
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class _NullStream:
    """Safe no-op stream when launched in Windows GUI subsystem (console=False) without stdout/stderr."""
    encoding = "utf-8"

    def write(self, _data: str) -> int:
        return len(_data) if _data else 0

    def writelines(self, lines) -> None:
        return None

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False


if sys.stdout is None:
    sys.stdout = _NullStream()
if sys.stderr is None:
    sys.stderr = _NullStream()

import argparse
import logging
import threading
import time
import uvicorn

from app.config.settings import settings
from app.database.database import init_db
from app.tools import register_default_tools
from app.agent.agent import dadus_agent
from app.voice.tts import get_tts_provider
from app.voice.stt import get_stt_provider
from app.voice.wakeword import get_wakeword_provider
from app.ui.web_ui import open_ui
from app.api.server import app as fastapi_app

# Configure logging (ensure log folder exists for frozen/installed runs)
Path(settings.LOG_FILE).parent.mkdir(parents=True, exist_ok=True)
_log_handlers = [logging.FileHandler(settings.LOG_FILE, encoding="utf-8")]
if not getattr(sys, "frozen", False):
    _log_handlers.insert(0, logging.StreamHandler(sys.stdout))
logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=_log_handlers
)
logger = logging.getLogger("DADUS.Main")

def start_api_server(host: str, port: int) -> None:
    """Run FastAPI uvicorn server."""
    logger.info(f"Starting DADUS API Server at http://{host}:{port}")
    uvicorn.run(fastapi_app, host=host, port=port, log_level="warning")

def run_cli_mode() -> None:
    """Interactive command-line loop for testing."""
    tts = get_tts_provider()
    print("\n" + "=" * 55)
    print("      DADUS - Personal AI Operating Assistant")
    print(f"      Wake Phrase: '{settings.WAKE_PHRASE}'")
    print("      Type 'exit' or 'quit' to quit.")
    print("=" * 55 + "\n")

    greeting = "Hello boss. DADUS is online and ready."
    print(f"Dadus: {greeting}")
    tts.speak(greeting)

    while True:
        try:
            user_input = input("\nBoss: ").strip()
            if not user_input:
                continue
            if user_input.lower() in ["exit", "quit", "q"]:
                farewell = "Goodbye, boss."
                print(f"Dadus: {farewell}")
                tts.speak(farewell, async_mode=False)
                break

            response = dadus_agent.process_input(user_input, session_id="cli_session")
            print(f"Dadus: {response.text}")
            if response.tool_called:
                print(f"       [Tool executed: {response.tool_called}]")
            tts.speak(response.text)

        except (KeyboardInterrupt, EOFError):
            print("\nShutting down DADUS.")
            break
        except Exception as ex:
            logger.exception(f"CLI interaction error: {ex}")
            print("Dadus: Boss, an unexpected error occurred.")

def run_voice_loop() -> None:
    """Continuous wake-word listening loop with audio ducking and global hotkey."""
    from app.audio.ducking import audio_ducker
    from app.system.hotkey import global_hotkey
    from app.voice.service import voice_service

    tts = get_tts_provider()
    logger.info(f"DADUS Voice Engine running. Say '{settings.WAKE_PHRASE}' or press Alt+Shift+D.")
    tts.speak(f"DADUS voice monitoring active, boss. I am listening for {settings.WAKE_PHRASE}.", async_mode=False)

    # Register global hotkey (Alt + Shift + D) to trigger active listening
    global_hotkey.start(lambda: voice_service.trigger_wake_manually())

    # Start always-on background voice service
    voice_service.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received.")
    finally:
        voice_service.stop()
        global_hotkey.stop()
        audio_ducker.restore()
        logger.info("Voice monitoring stopped.")

def run_tray_mode(host: str, port: int) -> None:
    """Run DADUS silently in Windows System Tray with global hotkey and background wake word."""
    from app.audio.ducking import audio_ducker
    from app.system.hotkey import global_hotkey
    from app.system.tray import dadus_tray
    from app.voice.service import voice_service

    tts = get_tts_provider()

    logger.info("Starting DADUS in Windows System Tray Daemon mode.")
    print("=" * 60)
    print("      DADUS - Personal AI Operating Assistant Daemon")
    print(f"      • Wake Phrase: '{settings.WAKE_PHRASE}'")
    print("      • Global Hotkey: Alt + Shift + D")
    print(f"      • Dashboard API: http://{host}:{port}")
    print("      • System Tray: Active in Windows Notification Area")
    print("=" * 60)

    # 1. Start API Server in background thread
    server_thread = threading.Thread(
        target=start_api_server,
        args=(host, port),
        daemon=True
    )
    server_thread.start()

    # 2. Register global hotkey (Alt + Shift + D)
    global_hotkey.start(lambda: voice_service.trigger_wake_manually())

    # 3. Start background voice service
    voice_service.start()

    # 4. Start System Tray icon
    shutdown_event = threading.Event()

    def on_tray_exit():
        logger.info("Shutting down from tray menu...")
        shutdown_event.set()

    dadus_tray.start(on_exit=on_tray_exit)

    # Voice confirmation of startup
    try:
        tts.speak("DADUS background daemon active, boss. Press Alt Shift D or say Hey Dadus anytime.", async_mode=False)
    except Exception:
        pass

    try:
        while not shutdown_event.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt received.")
    finally:
        logger.info("Stopping all background services...")
        voice_service.stop()
        global_hotkey.stop()
        dadus_tray.stop()
        audio_ducker.restore()
        logger.info("DADUS shutdown complete.")

def main() -> None:
    """Parse arguments and start DADUS components."""
    parser = argparse.ArgumentParser(description="DADUS Personal AI Assistant")
    parser.add_argument("--mode", choices=["web", "voice", "cli", "tray"], default=None, help="Operating mode: web, voice, cli, or tray")
    parser.add_argument("--cli", action="store_true", help="Start in interactive CLI mode")
    parser.add_argument("--voice", action="store_true", help="Start continuous voice wake-word monitoring")
    parser.add_argument("--tray", action="store_true", help="Start silently in Windows System Tray with global hotkey and background wake listener")
    parser.add_argument("--window", action="store_true", help="Launch in dedicated desktop window")
    parser.add_argument("--host", default=settings.API_HOST, help="API server host")
    parser.add_argument("--port", type=int, default=settings.API_PORT, help="API server port")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open browser on startup")

    args = parser.parse_args()

    # 1. Single-Instance Protection: prevent duplicate background audio processes
    from app.system.single_instance import single_instance
    import atexit
    if not single_instance.acquire():
        logger.warning("Another instance of DADUS is already active. Focusing dashboard and exiting.")
        if not args.no_browser:
            open_ui(use_webview=args.window, port=args.port)
        return
    atexit.register(single_instance.release)

    # 2. Initialize environment, database tables, hub secret, and default tools
    settings.ensure_directories()
    
    init_db()
    register_default_tools()
    try:
        from app.devices.device_manager import device_manager
        device_manager.get_or_create_hub_secret()
    except Exception as ex:
        logger.warning(f"Hub secret bootstrap note: {ex}")
    if settings.ENABLE_RESUMABLE_EXECUTIVE:
        try:
            from app.agent.cognitive_executive import cognitive_executive
            recovery_summary = cognitive_executive.recover_unfinished_on_startup()
            if recovery_summary.get("discovered", 0) > 0:
                logger.info(f"Startup executive checkpoint recovery: {recovery_summary}")
        except Exception as ex:
            logger.warning(f"Startup executive recovery warning: {ex}")

    logger.info(f"Initialized {settings.PRODUCT_NAME} v1.0.0")

    # 3. System Tray Daemon mode
    if args.tray or args.mode == "tray":
        run_tray_mode(args.host, args.port)
        return

    # 4. Start API Server in background thread if CLI or voice mode requested
    if args.cli or args.mode == "cli":
        server_thread = threading.Thread(
            target=start_api_server,
            args=(args.host, args.port),
            daemon=True
        )
        server_thread.start()
        run_cli_mode()
        return

   
    if args.voice or args.mode == "voice":
        server_thread = threading.Thread(
            target=start_api_server,
            args=(args.host, args.port),
            daemon=True
        )
        server_thread.start()
        run_voice_loop()
        return

    # 5. Default: Launch Web / Desktop UI mode with Always-On Voice Service
    import socket
    def is_port_busy(h: str, p: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            return s.connect_ex((h, p)) == 0

    if is_port_busy(args.host, args.port):
        # Check if DADUS is already active and responding
        try:
            import urllib.request
            req = urllib.request.urlopen(f"http://{args.host}:{args.port}/api/status", timeout=1.0)
            if req.status == 200:
                logger.info(f"DADUS API Server is already active on http://{args.host}:{args.port}.")
                if not args.no_browser:
                    open_ui(use_webview=args.window, port=args.port)
                return
        except Exception:
            pass

        # If port is held by an unknown process, try next fallback port
        orig = args.port
        for fp in [8001, 8002, 8080]:
            if not is_port_busy(args.host, fp):
                args.port = fp
                logger.info(f"Port {orig} was occupied; dynamically bound DADUS to http://{args.host}:{args.port}")
                break

    # Start Always-On Voice Background Service and Hotkey in default mode
    from app.voice.service import voice_service
    from app.system.hotkey import global_hotkey
    voice_service.start()
    global_hotkey.start(lambda: voice_service.trigger_wake_manually())

    uv_config = uvicorn.Config(
        fastapi_app,
        host=args.host,
        port=args.port,
        log_level="warning",
        use_colors=not getattr(sys, "frozen", False),
    )
    uv_server = uvicorn.Server(uv_config)

    tray_active = False
    if getattr(sys, "frozen", False):
        try:
            from app.system.tray import dadus_tray
            from app.audio.ducking import audio_ducker

            def _on_gui_tray_exit():
                logger.info("Shutting down DADUS AI from system tray.")
                uv_server.should_exit = True
                voice_service.stop()
                global_hotkey.stop()
                audio_ducker.restore()
                single_instance.release()

            dadus_tray.start(on_exit=_on_gui_tray_exit)
            tray_active = True
        except Exception as ex:
            logger.warning(f"System tray startup note: {ex}")

    if not args.no_browser:
        # Schedule browser / window launch after server boots
        def _open_later():
            time.sleep(1.2)
            open_ui(use_webview=args.window, port=args.port)

        threading.Thread(target=_open_later, daemon=True).start()

    try:
        logger.info(f"Starting DADUS API Server at http://{args.host}:{args.port}")
        uv_server.run()
    finally:
        voice_service.stop()
        global_hotkey.stop()
        if tray_active:
            try:
                from app.system.tray import dadus_tray
                dadus_tray.stop()
            except Exception:
                pass
        single_instance.release()


def _run_with_frozen_guard() -> None:
    try:
        main()
    except Exception as exc:
        logger.exception(f"Fatal startup error: {exc}")
        if getattr(sys, "frozen", False) and sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0,
                    f"DADUS AI encountered a startup error:\n{exc}\n\nLogs: {settings.LOG_FILE}",
                    "DADUS AI - Startup Error",
                    0x10,
                )
            except Exception:
                pass
        raise


if __name__ == "__main__":
    _run_with_frozen_guard()
