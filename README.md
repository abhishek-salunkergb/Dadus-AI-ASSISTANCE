# DADUS: Desktop AI Assistant & Automation Agent

[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078d4.svg)](https://www.microsoft.com/windows/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg)](https://fastapi.tiangolo.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

DADUS is a desktop AI operating assistant for Windows that integrates natural voice processing, application automation, system controls, and contextual task memory. It operates completely offline out-of-the-box using local speech synthesis and deterministic intent routing, with optional OpenAI-compatible LLM tool calling and Model Context Protocol (MCP) server support.

---

## Architecture Overview

DADUS separates speech perception, intent resolution, security evaluation, and native desktop execution into decoupled layers:

```mermaid
flowchart TD
    In([User Audio / Text / API]) --> Gateway[Input Layer: Audio / REST / MCP]
    Gateway --> Parser[Intent Router: Fast-Path Heuristics / LLM Tool Calling]
    Parser --> Guard{Security Guard}
    
    Guard -->|SAFE| Registry[Tool Execution Registry]
    Guard -->|CONFIRMATION_REQUIRED| ConfirmMgr[Confirmation State Manager]
    ConfirmMgr -->|User Confirms| Registry
    ConfirmMgr -->|User Declines| Cancel([Cancel Operation])
    Guard -->|RESTRICTED| Denied([Access Denied: Secrets Protected])
    
    Registry --> NativeTools[Windows Native Tools: Apps / Volume / System]
    Registry --> Storage[SQLite Persistence: Memory / Tasks / Reminders]
    Registry --> External[Web & Media Tools: Spotify / YouTube / Browser]
    
    NativeTools --> Response[Agent Response Synthesis]
    Storage --> Response
    External --> Response
    
    Response --> Out([Voice Output / Web UI / Client API])
```

---

## Core Capabilities

- **Desktop Application Lifecycle:** Dynamically resolves installed software across the Windows Registry, Start Menu (`.lnk`), and system `PATH` with caching to launch and manage applications.
- **Audio & Media Control:** Native Windows master volume control (0-100% and incremental adjustments) via `pycaw`, system audio ducking during speech recognition, and media player integration (Spotify, YouTube).
- **Multi-Tier Security Enforcement:**
  - **`SAFE`:** Non-destructive actions execute immediately (app launch, volume control, status checks).
  - **`CONFIRMATION_REQUIRED`:** Potentially destructive operations (file deletion, system shutdown) pause and require affirmative user consent before execution.
  - **`RESTRICTED`:** System-level secret queries (passwords, auth tokens, banking credentials) are intercepted and rejected at the code level.
- **Persistent Memory & Task Management:** SQLite database layer tracking user preferences, natural-language reminders, daily schedules, and conversation context.
- **Zero-Latency Offline Voice Pipeline:**
  - **TTS:** Windows native `SAPI.SpVoice` for zero-latency, offline text-to-speech without cloud API fees.
  - **STT:** Local speech recognition with background ambient noise calibration and conversational pause thresholding.
  - **Wake Word:** Background detection for `"Hey Dadus"` with audio ducking and lock-screen awareness.
- **Model Context Protocol (MCP) Server & Permissions:** Fully compliant JSON-RPC 2.0 MCP server exposing **61 registered tools** over stdio and HTTP, governed by **17 granular capability toggles** and a permanent code-level financial transaction prohibition.

---

## Project Structure

```
DADUS/
├── app/
│   ├── main.py                  # CLI, Voice daemon, and Server entry points
│   ├── agent/
│   │   ├── agent.py             # Core agent coordinator & session state
│   │   ├── router.py            # Intent classification & tool dispatch
│   │   ├── planner.py           # Multi-step task decomposition
│   │   ├── prompts.py           # Agent persona and system prompts
│   │   └── state.py             # Session and conversation data models
│   ├── api/
│   │   └── server.py            # FastAPI REST endpoints & WebSocket feeds
│   ├── audio/
│   │   └── ducking.py           # Windows hardware audio ducking
│   ├── config/
│   │   └── settings.py          # Environment settings & Pydantic config
│   ├── database/
│   │   ├── database.py          # SQLAlchemy SQLite connection session
│   │   └── models.py            # ORM models (Memory, Tasks, Reminders, Audit)
│   ├── devices/
│   │   └── device_manager.py    # Client endpoint & capability registry
│   ├── mcp/
│   │   ├── server.py            # Model Context Protocol JSON-RPC server
│   │   └── client.py            # Programmatic MCP client
│   ├── security/
│   │   ├── permissions.py       # 3-tier permission validator & query sanitizer
│   │   ├── confirmations.py     # Pending action confirmation manager
│   │   ├── lock_screen.py       # Workstation lock-state restriction logic
│   │   └── identity.py          # User authentication and identity validation
│   ├── system/
│   │   ├── hotkey.py            # Global keyboard shortcut listener
│   │   └── tray.py              # Windows system tray integration
│   ├── tools/                   # Native automation tool implementations
│   │   ├── apps.py              # Windows Registry & Start Menu application indexer
│   │   ├── system.py            # Hardware diagnostics, volume, screenshots
│   │   ├── music.py             # Spotify & YouTube routing
│   │   ├── tasks.py             # Productivity task tracker
│   │   ├── reminders.py         # Time-based reminder scheduler
│   │   ├── files.py             # File search and management
│   │   └── registry.py          # Central tool registry and schema exporter
│   ├── ui/
│   │   ├── web_ui.py            # Local web server runner
│   │   └── static/              # Web UI, 3D WebGL visualizer, and dashboard
│   └── voice/
│       ├── stt.py               # Speech-to-text engine abstractions
│       ├── tts.py               # Native Windows SAPI & cloud TTS providers
│       └── wakeword.py          # Wake-word detection engine
├── tests/                       # Automated pytest test suite
├── data/                        # Persistent SQLite database, logs, and artifacts
├── run.py                       # Unified command-line runner
└── requirements.txt             # Project dependencies
```

---

## Installation & Setup

### Prerequisites
- **Operating System:** Windows 10 or Windows 11 (64-bit)
- **Python:** Python 3.10 or higher
- **Audio Hardware:** Working microphone and speaker for voice operations

### Setup Steps

1. **Clone the repository and enter directory:**
   ```powershell
   git clone <repo-url>
   cd "Dadus AI Agent"
   ```

2. **Create and activate a virtual environment:**
   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```

3. **Install dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

4. **Configure environment settings:**
   Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```

---

## Configuration Reference

Edit `.env` to configure assistant behavior:

| Setting | Default | Description |
|---|---|---|
| `OPENAI_API_KEY` | `""` | Optional API key for LLM tool calling (OpenAI, Groq, Ollama). |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Base URL for LLM provider. |
| `LLM_MODEL` | `gpt-4o-mini` | Target language model name. |
| `TTS_PROVIDER` | `sapi` | Text-to-speech backend (`sapi` for local Windows, `openai` for cloud). |
| `TTS_ENABLED` | `true` | Enable or disable voice synthesis output. |
| `STT_PROVIDER` | `deepgram` | Speech recognition provider (`deepgram`, `whisper`, `speech_recognition`, `mock`). |
| `WAKE_PHRASE` | `"Hey Dadus"` | Trigger phrase for background voice detection. |
| `DATA_DIR` | `./data` | Directory for SQLite database, logs, and temporary files. |

> **Offline Operation:** If `OPENAI_API_KEY` is not provided or set to a placeholder, DADUS automatically runs using its internal heuristic parser and local Windows voice engine with zero external dependencies.

---

## Running the Application

### ⚡ One-Click Windows Launcher (Quickest)
Double-click `start_dadus.bat` or execute in command prompt:
```cmd
start_dadus.bat
```
This verifies your environment, activates your Python virtual environment, checks core dependencies, and launches the DADUS Web Dashboard on `http://127.0.0.1:8000`.

### 1. Web Dashboard (Default)
Starts the FastAPI server, background reminder/alarm daemons, always-on voice service, and opens the dashboard:
```powershell
python run.py
```
Default URL: `http://127.0.0.1:8000` (dedicated desktop window via `python run.py --window`, system tray daemon via `python run.py --tray`).

### 2. Continuous Voice Daemon
Runs the background listener for wake-word activation (`"Hey Dadus"`):
```powershell
python run.py --voice
```

### 3. Terminal CLI Mode
Runs an interactive read-eval-print loop with voice feedback:
```powershell
python run.py --cli
```

### 4. Model Context Protocol (MCP) Server
Starts the standards-compliant MCP server over standard I/O for integration with external developer tools:
```powershell
python -m app.mcp.server
```

---

## Authentication, Device Pairing & WebSockets

DADUS enforces fail-closed authentication across all REST endpoints (including `127.0.0.1`) and WebSocket streams:

1. **Installation Owner Hub Secret (`data/.hub_secret`):** Generated automatically as a 32-byte CSPRNG secret with restricted permissions (`0o600` POSIX + Windows `icacls` current-user-only NTFS ACL enforced on creation and access).
2. **Browser / Console Access:** Open the **Devices** panel (or enter credentials when prompted) and paste either a single-use **Pairing Code** or the local **Owner Hub Secret**. The browser exchanges it via `POST /api/devices/auto-enroll` for a dedicated, rotatable, revocable `device_id` + `auth_token` stored as SHA-256 at rest (never retaining the master secret in `localStorage`).
3. **Companion Pairing:** Owner sessions issue short-lived single-use 8-character pairing codes (`POST /api/devices/pairing-code`). Repeated invalid attempts trigger SQLite-persisted per-IP rate limiting (`HTTP 429`). Companion tokens are denied owner-only admin and host-control routes (`HTTP 403`) and restricted by device capabilities.
4. **Single-Use WebSocket Tickets:** Clients call `POST /api/ws-ticket` with Bearer auth and connect to `/ws/voice-state?ticket=<ticket>&device_id=<id>`. Reusable tokens in WebSocket URL query strings are rejected (`1008`). Tickets are stored hashed in-memory; deploy with a single ASGI worker (`workers=1`).
5. **Revocation & Token Rotation:** `POST /api/devices/{device_id}/revoke` (or `DELETE /api/devices/{device_id}`) immediately invalidates persisted credentials and closes active WebSockets for that device; `POST /api/devices/{device_id}/rotate-token` issues a fresh token.

---

## LLM Providers & Audio Setup

- **LLM Providers (Settings → AI Brain or `POST /api/settings/llm`):** Supports **Smart Auto** (local Ollama on `http://localhost:11434/v1` with deterministic fallback), **Google Gemini**, **Groq**, **OpenAI**, **OpenRouter**, **Ollama**, and **Custom** OpenAI-compatible endpoints. API keys are encrypted at rest via Windows DPAPI.
- **Microphone & Speakers:** Configure default Windows input/output devices before launching `--voice`. Adjust `STT_PROVIDER` (`deepgram` with `DEEPGRAM_API_KEY`, `whisper`, or local `speech_recognition`), `STT_LANGUAGE` (e.g., `en-US`, `en-IN`), and `TTS_PROVIDER` (`sapi` native offline Windows TTS, `pyttsx3`, or `openai`).

---

## Health Checks, Safe Shutdown & Troubleshooting

- **Public Readiness Check:** `GET http://127.0.0.1:8000/api/health` (or `GET /api/status` for minimal readiness; full tool/state info requires `Authorization: Bearer <token>`).
- **Safe Shutdown:** Press `Ctrl+C` in the terminal (or **Exit** from the System Tray menu) so background voice, reminder, alarm, discovery, and Win32 single-instance mutex resources release cleanly.
- **Troubleshooting:**
  - `401 Unauthorized` on local calls: supply a paired device token or Owner Hub Secret in `Authorization: Bearer <token>`.
  - `403 Forbidden` on `/api/settings/*`, `/api/system/*`, or `/api/devices/pairing-code`: these endpoints require `owner` role credentials rather than a `companion` token.
  - `429 Too Many Requests` on pairing: wait 60 seconds after failed pairing attempts before retrying.
  - Microphone/Wake-word unresponsive: verify Windows microphone privacy permissions and default recording device, or trigger active listening manually with `Alt+Shift+D` / `POST /api/voice/listen`.

---

## Security Architecture

DADUS implements strict programmatic boundaries to ensure system safety:

1. **Three-Tier Permission Enforcement:**
   - Evaluated before tool execution in `app/security/permissions.py`.
   - Tool execution metadata defines whether an action is `SAFE`, `CONFIRMATION_REQUIRED`, or `RESTRICTED`.
2. **Workstation Lock Detection & Session-Scoped Confirmations:**
   - Uses the Windows `User32` API to check workstation lock state and isolates pending confirmations by `(session_id, device_id)` with single-use atomic resolution.
3. **Sensitive Data Redaction:**
   - Audit logging automatically masks API keys, Bearer tokens, and credentials before writing to persistent storage.

---

## Testing

Run the full automated test suite:

```powershell
pytest -q
```

Targeted security and Phase 2 hardening suites:

```powershell
pytest tests/test_phase1_security_and_concurrency.py tests/test_phase2_features_and_hardening.py -v
```

---

## License

This project is licensed under the MIT License.
