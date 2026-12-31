package com.smsledger.app

import android.content.Context
import android.content.Intent
import android.util.Log
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.concurrent.TimeUnit

/** Once a day: installs a newer version, or says once that one is waiting for a tap. */
class UpdateWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val ctx = applicationContext
        val prefs = Prefs(ctx)
        if (!prefs.autoUpdate) return@withContext Result.success()
        try {
            val release = Updater.newer(ctx) ?: return@withContext Result.success()
            if (!Updater.installsQuietly(ctx)) {
                if (prefs.updateMentioned == release.code) return@withContext Result.success()
                prefs.updateMentioned = release.code
            }
            if (Updater.mayInstall(ctx)) {
                Updater.install(ctx, release, asked = false)
            } else {
                val settings = Intent(ctx, MainActivity::class.java)
                    .putExtra(MainActivity.EXTRA_TAB, R.id.tab_settings)
                Notifier.update(
                    ctx, "Modem ${release.name} is available",
                    "Open Settings and tap Check for updates", settings,
                )
            }
            Result.success()
        } catch (e: Exception) {
            Log.w(Updater.LOG, "daily check", e)
            prefs.updateProblem = e.message ?: e.javaClass.simpleName
            Result.success()  // tomorrow is soon enough
        }
    }

    companion object {
        private const val DAILY = "modem_update"

        fun schedule(ctx: Context) {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(NetworkType.CONNECTED)
                .setRequiresBatteryNotLow(true)
                .build()
            val req = PeriodicWorkRequestBuilder<UpdateWorker>(24, TimeUnit.HOURS)
                .setConstraints(constraints)
                .build()
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(DAILY, ExistingPeriodicWorkPolicy.KEEP, req)
        }
    }
}
