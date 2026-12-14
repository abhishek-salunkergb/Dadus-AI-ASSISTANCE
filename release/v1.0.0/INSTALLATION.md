# Installation & Uninstallation Guide — DADUS AI v1.0.0

## Option A: Standard Windows Installer (`DADUS_AI_Setup_v1.0.0.exe`)
1. Download `DADUS_AI_Setup_v1.0.0.exe` and verify its checksum in `SHA256SUMS.txt`.
2. Double-click `DADUS_AI_Setup_v1.0.0.exe`.
   - Installs per-user into `%LOCALAPPDATA%\Programs\DADUS AI` — **no Administrator rights required**.
   - Creates Start Menu shortcuts (`DADUS AI`, `DADUS AI (System Tray)`, `DADUS AI Desktop Window`, `User Data & Config Folder`, `Uninstall DADUS AI`) and an optional Desktop shortcut.
3. Launch **DADUS AI** from the Desktop or Start Menu:
   - Starts the local backend (`http://127.0.0.1:8000`), system tray icon, global hotkey (`Alt + Shift + D`), and opens the Web UI.
   - On first run, DADUS creates `%LOCALAPPDATA%\DADUS AI\.env`, `data\dadus.db`, and `data\.hub_secret`.
4. **First-Run Web Authentication:**
   - When the browser UI prompts for authentication, paste your Owner Hub Secret from `%LOCALAPPDATA%\DADUS AI\data\.hub_secret` (accessible via Start Menu -> `User Data & Config Folder`).

## Option B: Portable ZIP (`DADUS_AI_Portable_v1.0.0_win64.zip`)
1. Extract the ZIP to a writable folder (e.g., `D:\Apps\DADUS AI\`).
2. Keep the `.portable` file in the same folder as `DADUS AI.exe` so database, `.env`, and logs remain self-contained inside that folder.
3. Run `DADUS AI.exe` (or `DADUS AI.exe --tray` for silent tray mode, `DADUS AI.exe --window` for a standalone desktop window).

## Uninstallation
- Use **Windows Settings -> Installed Apps -> DADUS AI -> Uninstall**, or Start Menu -> **Uninstall DADUS AI**.
- **User Data Preservation:** Uninstalling removes application binaries and shortcuts while intentionally preserving your database, memories, `.hub_secret`, and `.env` in `%LOCALAPPDATA%\DADUS AI\`. Delete that folder manually only if you wish to erase all personal data permanently.
