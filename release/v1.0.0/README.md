# DADUS AI v1.0.0 (Windows Desktop Edition)

**DADUS AI** is a security-first personal AI operating assistant for Windows 10 and Windows 11 (64-bit). It combines a local-first deterministic command engine, a Three.js 3D holographic Web UI, Windows OS automation (`pycaw`, `pywin32`, `comtypes`), SQLite-backed memory/tasks/reminders, and a Model Context Protocol (MCP) tool architecture.

## System Requirements
- **OS:** Windows 10 (64-bit) or Windows 11 (64-bit)
- **RAM:** 4 GB minimum (8 GB recommended)
- **Storage:** ~350 MB free disk space for installation + user data
- **Optional Hardware:** Microphone and speakers/headphones for voice control (`Hey Dadus` / `Alt+Shift+D`)
- **No Python Installation Required:** Runtime dependencies are bundled inside the application.

## Key Features
- **Zero-LLM Deterministic Fast Path (Path A):** Instant local execution for time, hardware status, volume, application launching, and reminders.
- **61 Registered MCP Tools & 17 Capability Toggles:** Fine-grained control over device lock, files, apps, browser, system controls, calendar, and optional Gmail access.
- **Non-Bypassable Execution Gateway:** Every tool call passes through `ToolRegistry.execute_tool()` with Bearer auth, lock-screen enforcement, and two-phase confirmation dialogs for destructive actions.
- **Permanent Financial Transaction Prohibition:** Code-level guard blocks UPI, banking transfers, card payments, and PIN/OTP automation regardless of prompt phrasing.
- **Localhost-Only API Security:** Server binds strictly to `127.0.0.1:8000` (with fallback ports `8001/8002/8080` if occupied).

## User Data & Configuration Location
All persistent user data stays separate from the application binary:
- **Installed Edition (`Setup.exe`):** `%LOCALAPPDATA%\DADUS AI\`
  - `.env` — User configuration (API keys, model settings; created empty on first launch)
  - `data\dadus.db` — SQLite database (tasks, reminders, memories, audit logs, paired devices)
  - `data\.hub_secret` — Auto-generated local Owner authentication secret
  - `logs\dadus.log` — Rotating application log (secrets redacted)
- **Portable Edition (`ZIP`):** Stored in `data\`, `logs\`, and `.env` right next to `DADUS AI.exe` (controlled by the `.portable` marker file).

## Optional External Integrations (Bring Your Own Credentials)
No API keys, OAuth credentials, or tokens are shipped with DADUS AI.
- **Cloud LLM (Optional):** Open **Configuration -> AI Brain** in the Web UI (or edit `%LOCALAPPDATA%\DADUS AI\.env`) to supply an OpenAI, Groq, Gemini, or local Ollama configuration. Deterministic local commands and offline TTS work without any cloud key.
- **Deepgram STT (Optional):** Add `DEEPGRAM_API_KEY` to `.env` for Nova-2 cloud speech-to-text, or configure `STT_PROVIDER=speech_recognition`.
- **Gmail OAuth (Optional):** Place your own Google Cloud OAuth `credentials.json` inside `%LOCALAPPDATA%\DADUS AI\data\credentials\`.
