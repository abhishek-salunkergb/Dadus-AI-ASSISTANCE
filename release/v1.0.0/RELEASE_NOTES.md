# Release Notes — DADUS AI v1.0.0 (Windows Release)

## Highlights
- **Standalone Windows Distribution:** Zero-Python-required Windows 64-bit desktop bundle packaged via PyInstaller (`onedir`) + Inno Setup 6 (`DADUS_AI_Setup_v1.0.0.exe`) + Portable ZIP.
- **Persistent User Data Separation:** Clean AppData storage (`%LOCALAPPDATA%\DADUS AI\`) for SQLite databases, `.env`, `.hub_secret`, and logs; clean uninstall preserves user records.
- **Security-First Core:**
  - Mandatory `ToolRegistry.execute_tool()` execution gateway across API, UI, ReAct, Planner, and MCP.
  - Permanent financial transaction prohibition blocking UPI, banking, card, payment, and PIN/OTP actions.
  - Persistent two-phase confirmation state and lock-screen restrictions.
- **Deterministic-First Intelligence:** Unified `TurnStateGate` and `PathAClassifier` executing simple commands locally without LLM calls (`ENABLE_RESUMABLE_EXECUTIVE` remains `false` by default).
- **Windows Integration:** Native SAPI TTS, `pycaw` audio control, `pywin32` System Tray daemon + HKCU startup registry support, `Alt+Shift+D` global hotkey, and Win32 named single-instance mutex.

## Reproducible Build
Run from the repository root in PowerShell:
```powershell
powershell -ExecutionPolicy Bypass -File ".\release\packaging\build_release.ps1"
```
