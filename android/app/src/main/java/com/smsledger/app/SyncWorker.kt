package com.smsledger.app

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * 1. refreshes the sender list from your site
 * 2. collects messages caught live + anything in the inbox since the last scan
 * 3. uploads them in batches; the server ignores duplicates
 */
class SyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val ctx = applicationContext
        val prefs = Prefs(ctx)
        if (!prefs.isConfigured) return@withContext Result.success()

        try {
            val client = ErpClient(prefs)
            prefs.applyConfig(client.getConfig())
            if (!prefs.serverEnabled) {
                prefs.lastSyncSummary = "${stamp()} - paused (Modem is switched off in your site)"
                return@withContext Result.success()
            }

            val queue = PendingQueue(ctx)
            val queued = queue.readAll()
            val startedAt = System.currentTimeMillis()
            val rules = prefs.senders
            val since = sinceBySender(rules, prefs, startedAt)

            val canRead = ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_SMS) ==
                PackageManager.PERMISSION_GRANTED
            val inbox = if (canRead && rules.isNotEmpty()) {
                InboxReader.read(ctx, since.values.min(), rules).filter { sms ->
                    rules.any { it.matches(sms.sender) && sms.timestamp > since.getValue(it.key) }
                }
            } else emptyList()

            // the same message caught live and read from the inbox: keep the copy that knows its SIM
            val all = (queued + inbox).groupBy { it.dedupeKey }.values
                .map { same -> same.firstOrNull { it.sim != SmsData.NO_SIM } ?: same.first() }
                .sortedBy { it.timestamp }
            var duplicates = 0
            val recorded = mutableListOf<SmsData>()
            val held = mutableListOf<SmsData>()
            all.chunked(BATCH).forEach { batch ->
                val res = client.ingest(prefs.deviceId, batch)
                duplicates += res.optInt("duplicates")
                recorded += withStatus("accepted", batch, res)
                held += withStatus("needs_line", batch, res)
            }
            val accepted = recorded.size
            Notifier.recorded(ctx, recorded)

            // One whose SIM is known but has no number yet is sent again once it has one in Settings.
            val waiting = held.filter { it.sim != SmsData.NO_SIM }
            val waitingKeys = waiting.map { it.dedupeKey }.toSet()
            queue.remove(queued.filter { it.dedupeKey !in waitingKeys }.map { it.id })
            // only senders actually read move on: one added later in your site still gets its history
            if (canRead) prefs.scanMarks = prefs.scanMarks + rules.associate { rule ->
                val oldest = waiting.filter { rule.matches(it.sender) }.minOfOrNull { it.timestamp }
                rule.key to minOf(startedAt, oldest ?: startedAt)
            }
            prefs.waitingForLine = waiting.size
            prefs.lastSyncSummary = "${stamp()} - sent ${all.size}: $accepted new, $duplicates already in your site" +
                (if (held.isNotEmpty()) ", ${held.size} waiting for a line number (see M-PESA lines)" else "") +
                if (!canRead) " (SMS permission missing: only live messages)" else ""
            Result.success()
        } catch (e: Exception) {
            prefs.lastSyncSummary = "${stamp()} - failed: ${e.message ?: e.javaClass.simpleName}"
            if (runAttemptCount < 5) Result.retry() else Result.failure()
        }
    }

    /** Each sender from where it was last read (less an overlap), or [Prefs.syncDaysBack] days back. */
    private fun sinceBySender(rules: List<SenderRule>, prefs: Prefs, now: Long): Map<String, Long> {
        val marks = prefs.scanMarks
        val fresh = now - prefs.syncDaysBack * DAY_MS
        return rules.associate { rule -> rule.key to (marks[rule.key]?.let { it - OVERLAP_MS } ?: fresh) }
    }

    /** The messages in [batch] the server answered with [status]: "accepted" are the new ones. */
    private fun withStatus(status: String, batch: List<SmsData>, res: org.json.JSONObject): List<SmsData> {
        val results = res.optJSONArray("results") ?: return emptyList()
        val ids = (0 until results.length()).map { results.getJSONObject(it) }
            .filter { it.optString("status") == status }
            .map { it.optString("id") }
            .toSet()
        return batch.filter { it.id in ids }
    }

    private fun stamp(): String = SimpleDateFormat("dd MMM HH:mm", Locale.getDefault()).format(Date())

    companion object {
        private const val DAY_MS = 24L * 60 * 60 * 1000
        private const val OVERLAP_MS = 6L * 60 * 60 * 1000
        private const val BATCH = 100
        private const val PERIODIC = "sms_ledger_periodic"
        private const val NOW = "sms_ledger_now"

        private val network = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

        /** Every 15 minutes (Android's minimum), as a safety net for anything the receiver missed. */
        fun schedule(ctx: Context) {
            val req = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES)
                .setConstraints(network)
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
                .build()
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, req)
        }

        fun runNow(ctx: Context) {
            val req = OneTimeWorkRequestBuilder<SyncWorker>()
                .setConstraints(network)
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(ctx).enqueueUniqueWork(NOW, ExistingWorkPolicy.APPEND_OR_REPLACE, req)
        }
    }
}
