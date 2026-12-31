package com.smsledger.app

import android.app.ActivityManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import android.util.Log

/** How an update went, and the first moment of the new version. */
class UpdateReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_MY_PACKAGE_REPLACED -> replaced(context)
            ACTION_STATUS -> status(context, intent)
        }
    }

    private fun replaced(ctx: Context) {
        Updater.forgetDownloads(ctx)
        Notifier.clearUpdate(ctx)
        val prefs = Prefs(ctx)
        prefs.updateProblem = ""
        UpdateWorker.schedule(ctx)
        if (prefs.isConfigured) {
            SyncWorker.schedule(ctx)
            SyncWorker.runNow(ctx)  // anything that arrived while the app was being replaced
        }
    }

    private fun status(ctx: Context, intent: Intent) {
        val name = intent.getStringExtra(EXTRA_NAME) ?: ""
        Log.i(Updater.LOG, "$name: ${intent.getIntExtra(PackageInstaller.EXTRA_STATUS, -9)} " +
            "${intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}, asked " +
            "${intent.getBooleanExtra(EXTRA_ASKED, false)}, on screen ${onScreen()}")
        when (val code = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_SUCCESS -> Prefs(ctx).updateProblem = ""
            PackageInstaller.STATUS_PENDING_USER_ACTION -> confirm(ctx, intent, name)
            PackageInstaller.STATUS_FAILURE_ABORTED -> Unit  // the person said no
            else -> Prefs(ctx).updateProblem = when (code) {
                PackageInstaller.STATUS_FAILURE_CONFLICT, PackageInstaller.STATUS_FAILURE_INCOMPATIBLE ->
                    "Version $name can't replace this one. Uninstall Modem, then install it from the release page."
                PackageInstaller.STATUS_FAILURE_STORAGE -> "Not enough space to install version $name"
                else -> intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: "Android refused version $name"
            }
        }
    }

    /** Android wants a tap: its own question straight away if the person asked, else a notification. */
    private fun confirm(ctx: Context, intent: Intent, name: String) {
        val question = (if (Build.VERSION.SDK_INT >= 33) {
            intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
        } else {
            @Suppress("DEPRECATION") intent.getParcelableExtra(Intent.EXTRA_INTENT)
        }) ?: return
        question.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (intent.getBooleanExtra(EXTRA_ASKED, false) && onScreen()) ctx.startActivity(question)
        else Notifier.update(ctx, "Modem $name is ready", "Tap to install it", question)
    }

    private fun onScreen(): Boolean {
        val me = ActivityManager.RunningAppProcessInfo()
        ActivityManager.getMyMemoryState(me)
        return me.importance <= ActivityManager.RunningAppProcessInfo.IMPORTANCE_VISIBLE
    }

    companion object {
        const val ACTION_STATUS = "com.smsledger.app.UPDATE_STATUS"
        const val EXTRA_ASKED = "asked"
        const val EXTRA_NAME = "name"
    }
}
