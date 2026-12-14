# DADUS Mobile — OnePlus / Android Installation & Setup Guide

## 1. Install the Debug APK

With **USB Debugging** enabled on your OnePlus device (`Settings → About device → Version → Tap Build number 7 times → Additional settings → Developer options → USB debugging`):

```powershell
# Verify device detection (model, Android version, API level)
adb devices -l
adb shell getprop ro.product.manufacturer
adb shell getprop ro.product.model
adb shell getprop ro.build.version.release
adb shell getprop ro.build.version.sdk

# Install APK
adb install -r "android\app\build\outputs\apk\debug\app-debug.apk"
```

---

## 2. Pair Securely With Your DADUS PC Hub

1. Start DADUS on your Windows PC (`python run.py`).
2. In the PC Dashboard → **Devices** (or via Owner API `POST /api/devices/pairing-code`), generate a **single-use 8-character pairing code**.
   - DADUS Mobile **never** stores reusable owner hub secrets; it exchanges the pairing code via `POST /api/devices/auto-enroll` for a dedicated revocable `device_id` + `auth_token` encrypted in Android Keystore (`AES/GCM/NoPadding`).
3. Choose Hub URL in **DADUS Mobile → Setup**:
   - **Over USB (simplest for testing):** Run `adb reverse tcp:8000 tcp:8000`, then keep `http://127.0.0.1:8000`.
   - **Over Home Wi-Fi LAN:** Enter your PC's LAN URL (or TLS reverse proxy `https://...`), e.g. `http://192.168.x.x:8000`.

---

## 3. Set DADUS as Default Digital Assistant

1. Open **DADUS Mobile → Setup → Set DADUS as Default Assistant** (`RoleManager.ROLE_ASSISTANT`).
2. Select **DADUS Mobile** as your Digital Assistant app (`Settings → Apps → Default apps → Digital assistant app`).
3. Depending on your OnePlus OxygenOS version:
   - Enable corner swipe or Power-button hold to invoke Assistant (`Settings → Additional settings → Power button`).
   - Holding the assistant role grants standard Android `VoiceInteractionService` invocation eligibility only—it does not grant hidden/system privileges.

---

## 4. Runtime Permissions & Opt-In Special Access

From **DADUS Mobile → Setup → Capability Permission Dashboard**, grant only what you want DADUS to access:
- **Microphone (`RECORD_AUDIO`):** Voice commands and foreground wake-word loop.
- **Notifications (`POST_NOTIFICATIONS`):** Foreground mic indicator (Android 13+) and local offline reminders.
- **Contacts & Phone (`READ_CONTACTS`, `WRITE_CONTACTS`, `CALL_PHONE`):** Lookup, CRUD (confirmation for delete), and calling via `TelecomManager`.
- **SMS (`READ_SMS`, `SEND_SMS`):** Summarizes non-OTP messages and requests confirmation before sending SMS.
- **Camera & Media (`CAMERA`, `READ_MEDIA_IMAGES`):** Verified photo/video capture intents and MediaStore search.
- **Calendar & Location (`READ_CALENDAR`, `WRITE_CALENDAR`, `ACCESS_FINE_LOCATION`):** Calendar schedule and Google Maps navigation.
- **Opt-in Special Access:**
  - *Notification Access* (`ACTION_NOTIFICATION_LISTENER_SETTINGS`) — optional; automatically excludes banking/UPI/OTP alerts.
  - *Accessibility Context Helper* (`ACTION_ACCESSIBILITY_SETTINGS`) — optional; reads non-financial screens on demand only.
  - *Modify System Settings* (`WRITE_SETTINGS`) — needed only for direct screen brightness adjustments.

---

## 5. OnePlus / OxygenOS Background Reliability Setup

To keep background voice and local reminders reliable within Android restrictions:
1. Open **Settings → Apps → App management → DADUS Mobile → Battery usage**:
   - Enable **Allow background activity**.
   - Enable **Allow auto-launch** (when offered on OxygenOS).
   - Set **Battery optimization** → **Don't optimize**.
2. Open the Android **Recents** switcher, tap the **three-dot menu (`⋮`)** on DADUS Mobile, and select **Lock**.
3. After device reboot:
   - Local alarms/reminders are automatically rescheduled by `BootRecoveryReceiver`.
   - Android 14/15 prohibits starting a `microphone` Foreground Service silently from `BOOT_COMPLETED`, so tap the post-boot *"DADUS Mobile Ready After Reboot"* notification when you want hands-free wake listening resumed.

---

## 6. Permanent Financial Safety Guarantee

DADUS Mobile enforces a hardcoded local + server `FinancialPolicyGuard` that permanently blocks:
- UPI/wallet deep links (`upi://`, `tez://`, `phonepe://`, `paytmmp://`, `bhim://`, `paypal://`),
- Launching or automating UPI/banking apps (GPay, PhonePe, Paytm, BHIM, CRED, HDFC/ICICI/SBI/Axis apps),
- Submitting UPI PINs, MPINs, CVVs, card numbers, or payment OTPs,
- Prompt injections or multi-step plans attempting payments or purchases.

Non-transactional financial questions (e.g., *"What is UPI?"*, *"Calculate compound interest"*) remain supported.
