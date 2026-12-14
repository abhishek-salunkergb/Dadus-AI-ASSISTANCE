package com.dadus.mobile.security

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Hardware-backed Android Keystore AES-256-GCM encrypted store for device pairing credentials
 * and endpoint settings. Reusable owner hub secrets are never persisted in mobile companion storage.
 */
class SecureStorage(context: Context) {

    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun saveHubUrl(url: String) = putString(KEY_HUB_URL, url.trim().trimEnd('/'))
    fun getHubUrl(): String = getString(KEY_HUB_URL) ?: DEFAULT_HUB_URL

    fun saveDeviceCredentials(deviceId: String, authToken: String, role: String) {
        putEncrypted(KEY_DEVICE_ID, deviceId)
        putEncrypted(KEY_AUTH_TOKEN, authToken)
        putString(KEY_DEVICE_ROLE, role)
    }

    fun getDeviceId(): String? = getEncrypted(KEY_DEVICE_ID)
    fun getAuthToken(): String? = getEncrypted(KEY_AUTH_TOKEN)
    fun getDeviceRole(): String = getString(KEY_DEVICE_ROLE) ?: "companion"
    fun isPaired(): Boolean = !getDeviceId().isNullOrBlank() && !getAuthToken().isNullOrBlank()

    fun clearDeviceCredentials() {
        prefs.edit()
            .remove(KEY_DEVICE_ID)
            .remove(KEY_AUTH_TOKEN)
            .remove(KEY_DEVICE_ROLE)
            .apply()
    }

    fun getOrCreateSessionId(): String {
        val existing = getString(KEY_SESSION_ID)
        if (!existing.isNullOrBlank()) return existing
        val created = "android_${java.util.UUID.randomUUID().toString().take(12)}"
        putString(KEY_SESSION_ID, created)
        return created
    }

    fun rotateSessionId(): String {
        val created = "android_${java.util.UUID.randomUUID().toString().take(12)}"
        putString(KEY_SESSION_ID, created)
        return created
    }

    fun setThemeMode(mode: String) = putString(KEY_THEME_MODE, mode)
    fun getThemeMode(): String = getString(KEY_THEME_MODE) ?: "SYSTEM"

    fun setTtsMuted(muted: Boolean) = prefs.edit().putBoolean(KEY_TTS_MUTED, muted).apply()
    fun isTtsMuted(): Boolean = prefs.getBoolean(KEY_TTS_MUTED, false)

    fun setWakeWordEnabled(enabled: Boolean) = prefs.edit().putBoolean(KEY_WAKE_WORD, enabled).apply()
    fun isWakeWordEnabled(): Boolean = prefs.getBoolean(KEY_WAKE_WORD, false)

    fun setOnboardingDone(done: Boolean) = prefs.edit().putBoolean(KEY_ONBOARDING_DONE, done).apply()
    fun isOnboardingDone(): Boolean = prefs.getBoolean(KEY_ONBOARDING_DONE, false)

    private fun putString(key: String, value: String) {
        prefs.edit().putString(key, value).apply()
    }

    private fun getString(key: String): String? = prefs.getString(key, null)

    private fun getOrCreateKey(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val existing = ks.getKey(KEY_ALIAS, null) as? SecretKey
        if (existing != null) return existing
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        gen.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return gen.generateKey()
    }

    private fun putEncrypted(key: String, value: String) {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
        val iv = cipher.iv
        val ct = cipher.doFinal(value.toByteArray(Charsets.UTF_8))
        val encoded = Base64.encodeToString(iv, Base64.NO_WRAP) + ":" + Base64.encodeToString(ct, Base64.NO_WRAP)
        prefs.edit().putString(key, encoded).apply()
    }

    private fun getEncrypted(key: String): String? {
        val raw = prefs.getString(key, null) ?: return null
        val parts = raw.split(":", limit = 2)
        if (parts.size != 2) return null
        return try {
            val iv = Base64.decode(parts[0], Base64.NO_WRAP)
            val ct = Base64.decode(parts[1], Base64.NO_WRAP)
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), GCMParameterSpec(128, iv))
            String(cipher.doFinal(ct), Charsets.UTF_8)
        } catch (_: Exception) {
            null
        }
    }

    companion object {
        private const val PREFS_NAME = "dadus_secure_prefs"
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val KEY_ALIAS = "dadus_mobile_aes_key"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"

        private const val KEY_HUB_URL = "hub_url"
        private const val KEY_DEVICE_ID = "enc_device_id"
        private const val KEY_AUTH_TOKEN = "enc_auth_token"
        private const val KEY_DEVICE_ROLE = "device_role"
        private const val KEY_SESSION_ID = "session_id"
        private const val KEY_THEME_MODE = "theme_mode"
        private const val KEY_TTS_MUTED = "tts_muted"
        private const val KEY_WAKE_WORD = "wake_word_enabled"
        private const val KEY_ONBOARDING_DONE = "onboarding_done"

        // ADB reverse (usb) or LAN PC IP can be changed during onboarding
        const val DEFAULT_HUB_URL = "http://127.0.0.1:8000"
    }
}
