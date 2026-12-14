package com.dadus.mobile.offline

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import com.dadus.mobile.execution.AuditActivityEntry
import com.dadus.mobile.execution.ChatEntry
import com.dadus.mobile.execution.ExecutionStatus
import com.dadus.mobile.execution.LocalMemoryEntry
import com.dadus.mobile.execution.LocalReminderEntry
import com.dadus.mobile.execution.RoutingMode
import com.dadus.mobile.security.FinancialPolicyGuard

data class QueuedSyncEntry(
    val id: Long,
    val actionType: String,
    val key: String,
    val value: String,
    val createdAtMs: Long
)

/**
 * Local SQLite database supporting offline conversations, local memories, local reminders,
 * safe deferred memory sync queue, and sanitized execution/security audit history.
 */
class OfflineLocalDatabase(context: Context) :
    SQLiteOpenHelper(context.applicationContext, DB_NAME, null, DB_VERSION) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                execution_status TEXT NOT NULL,
                route_mode TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL
            )
            """.trimIndent()
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS local_memories (
                mem_key TEXT PRIMARY KEY,
                mem_value TEXT NOT NULL,
                category TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )
            """.trimIndent()
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS local_reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                trigger_at_ms INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            )
            """.trimIndent()
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS execution_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                route_mode TEXT NOT NULL,
                detail TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL
            )
            """.trimIndent()
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS offline_sync_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action_type TEXT NOT NULL,
                mem_key TEXT NOT NULL,
                mem_value TEXT NOT NULL,
                created_at_ms INTEGER NOT NULL
            )
            """.trimIndent()
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = onCreate(db)

    fun addChatMessage(entry: ChatEntry) {
        val safeText = FinancialPolicyGuard.redactSensitiveFinancialData(entry.text)
        writableDatabase.insert(
            "chat_history",
            null,
            ContentValues().apply {
                put("role", entry.role)
                put("text", safeText)
                put("execution_status", entry.executionStatus.name)
                put("route_mode", entry.routeMode.name)
                put("timestamp_ms", entry.timestampMs)
            }
        )
    }

    fun getChatHistory(limit: Int = 60): List<ChatEntry> {
        val list = mutableListOf<ChatEntry>()
        readableDatabase.rawQuery(
            "SELECT id, role, text, execution_status, route_mode, timestamp_ms FROM chat_history ORDER BY id DESC LIMIT ?",
            arrayOf(limit.toString())
        ).use { c ->
            while (c.moveToNext()) {
                val status = runCatching { ExecutionStatus.valueOf(c.getString(3)) }.getOrDefault(ExecutionStatus.EXECUTED)
                val route = runCatching { RoutingMode.valueOf(c.getString(4)) }.getOrDefault(RoutingMode.OFFLINE_LOCAL)
                list.add(
                    ChatEntry(
                        id = c.getLong(0),
                        role = c.getString(1),
                        text = c.getString(2),
                        executionStatus = status,
                        routeMode = route,
                        timestampMs = c.getLong(5)
                    )
                )
            }
        }
        return list.reversed()
    }

    fun upsertMemory(key: String, value: String, category: String = "preference") {
        val cleanKey = key.trim().lowercase()
        val safeVal = FinancialPolicyGuard.redactSensitiveFinancialData(value.trim())
        writableDatabase.insertWithOnConflict(
            "local_memories",
            null,
            ContentValues().apply {
                put("mem_key", cleanKey)
                put("mem_value", safeVal)
                put("category", category)
                put("updated_at_ms", System.currentTimeMillis())
            },
            SQLiteDatabase.CONFLICT_REPLACE
        )
    }

    fun deleteMemory(key: String): Boolean =
        writableDatabase.delete("local_memories", "mem_key = ?", arrayOf(key.trim().lowercase())) > 0

    fun getMemories(): List<LocalMemoryEntry> {
        val items = mutableListOf<LocalMemoryEntry>()
        readableDatabase.rawQuery(
            "SELECT mem_key, mem_value, category, updated_at_ms FROM local_memories ORDER BY updated_at_ms DESC",
            null
        ).use { c ->
            while (c.moveToNext()) {
                items.add(LocalMemoryEntry(c.getString(0), c.getString(1), c.getString(2), c.getLong(3)))
            }
        }
        return items
    }

    fun addReminder(title: String, triggerAtMs: Long): Long {
        return writableDatabase.insert(
            "local_reminders",
            null,
            ContentValues().apply {
                put("title", title.trim())
                put("trigger_at_ms", triggerAtMs)
                put("status", "pending")
            }
        )
    }

    fun getPendingReminders(): List<LocalReminderEntry> {
        val list = mutableListOf<LocalReminderEntry>()
        readableDatabase.rawQuery(
            "SELECT id, title, trigger_at_ms, status FROM local_reminders WHERE status = 'pending' ORDER BY trigger_at_ms ASC",
            null
        ).use { c ->
            while (c.moveToNext()) {
                list.add(LocalReminderEntry(c.getLong(0), c.getString(1), c.getLong(2), c.getString(3)))
            }
        }
        return list
    }

    fun markReminderTriggered(id: Long) {
        writableDatabase.update(
            "local_reminders",
            ContentValues().apply { put("status", "triggered") },
            "id = ?",
            arrayOf(id.toString())
        )
    }

    fun addAudit(action: String, status: ExecutionStatus, routeMode: RoutingMode, detail: String) {
        val safeDetail = FinancialPolicyGuard.redactSensitiveFinancialData(detail).take(400)
        writableDatabase.insert(
            "execution_audit",
            null,
            ContentValues().apply {
                put("action", action)
                put("status", status.name)
                put("route_mode", routeMode.name)
                put("detail", safeDetail)
                put("timestamp_ms", System.currentTimeMillis())
            }
        )
    }

    fun getAudits(limit: Int = 50): List<AuditActivityEntry> {
        val list = mutableListOf<AuditActivityEntry>()
        readableDatabase.rawQuery(
            "SELECT id, action, status, route_mode, detail, timestamp_ms FROM execution_audit ORDER BY id DESC LIMIT ?",
            arrayOf(limit.toString())
        ).use { c ->
            while (c.moveToNext()) {
                val status = runCatching { ExecutionStatus.valueOf(c.getString(2)) }.getOrDefault(ExecutionStatus.EXECUTED)
                val route = runCatching { RoutingMode.valueOf(c.getString(3)) }.getOrDefault(RoutingMode.OFFLINE_LOCAL)
                list.add(AuditActivityEntry(c.getLong(0), c.getString(1), status, route, c.getString(4), c.getLong(5)))
            }
        }
        return list
    }

    fun enqueueSafeSync(actionType: String, key: String, value: String): Boolean {
        if (!isSafeQueueAction(actionType, "$key $value")) return false
        writableDatabase.insert(
            "offline_sync_queue",
            null,
            ContentValues().apply {
                put("action_type", actionType)
                put("mem_key", key.trim().lowercase())
                put("mem_value", FinancialPolicyGuard.redactSensitiveFinancialData(value.trim()))
                put("created_at_ms", System.currentTimeMillis())
            }
        )
        return true
    }

    fun getPendingSafeSync(): List<QueuedSyncEntry> {
        val list = mutableListOf<QueuedSyncEntry>()
        readableDatabase.rawQuery(
            "SELECT id, action_type, mem_key, mem_value, created_at_ms FROM offline_sync_queue ORDER BY id ASC",
            null
        ).use { c ->
            while (c.moveToNext()) {
                list.add(QueuedSyncEntry(c.getLong(0), c.getString(1), c.getString(2), c.getString(3), c.getLong(4)))
            }
        }
        return list
    }

    fun markSafeSyncDone(id: Long) {
        writableDatabase.delete("offline_sync_queue", "id = ?", arrayOf(id.toString()))
    }

    companion object {
        private const val DB_NAME = "dadus_mobile_local.db"
        private const val DB_VERSION = 2

        /** Only non-destructive, non-financial memory persistence may be deferred offline. */
        fun isSafeQueueAction(actionType: String, payloadText: String): Boolean {
            if (actionType != "memory_upsert") return false
            return !FinancialPolicyGuard.evaluateText(payloadText).blocked
        }
    }
}
