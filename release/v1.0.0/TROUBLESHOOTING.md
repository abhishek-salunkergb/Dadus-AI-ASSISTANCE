# Troubleshooting Guide — DADUS AI v1.0.0

## 1. Windows SmartScreen Prompt on Unsigned Installer/EXE
This open-source release is built without a paid Authenticode EV certificate. If Windows Defender SmartScreen shows *"Windows protected your PC"*, verify the binary against `SHA256SUMS.txt` (`certutil -hashfile DADUS_AI_Setup_v1.0.0.exe SHA256`), then choose **More info -> Run anyway**.

## 2. Browser Asks for Device Authentication
- Localhost endpoints require Bearer authentication by design.
- Open Start Menu -> **DADUS AI -> User Data & Config Folder** (`%LOCALAPPDATA%\DADUS AI\data`), open `.hub_secret` in Notepad, and paste the secret into the DADUS authentication prompt.
- Never share `.hub_secret` or expose port `8000` to untrusted public networks.

## 3. Port 8000 Already in Use
If another local service occupies port `8000`, DADUS automatically tests fallback ports `8001`, `8002`, and `8080` and opens the active port in your browser. Check `%LOCALAPPDATA%\DADUS AI\logs\dadus.log` if needed.

## 4. Voice Input / Microphone Issues
- Check **Windows Settings -> Privacy & security -> Microphone** and ensure *"Let desktop apps access your microphone"* is enabled.
- Verify a default recording device is selected in Windows Sound settings.
- For Deepgram STT, ensure `DEEPGRAM_API_KEY` is configured in `%LOCALAPPDATA%\DADUS AI\.env`.
- Use **Alt + Shift + D** anytime to trigger listening manually.

## 5. Offline TTS / System Tray Exit
- Text-to-speech uses Windows SAPI offline by default (`TTS_PROVIDER=sapi`).
- Right-click the **DADUS** icon in the Windows Notification Area (System Tray) to open the Dashboard or cleanly **Exit DADUS**.

## 6. Inspecting Diagnostic Logs
Check `%LOCALAPPDATA%\DADUS AI\logs\dadus.log` (or `.\logs\dadus.log` in Portable mode). Sensitive API keys and tokens are automatically redacted in logs.
