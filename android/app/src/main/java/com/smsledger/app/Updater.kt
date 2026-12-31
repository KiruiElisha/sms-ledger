package com.smsledger.app

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import android.util.Log
import androidx.core.content.pm.PackageInfoCompat
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** A published version of this app. */
data class AppRelease(val code: Long, val name: String)

/**
 * Keeps the app current from its GitHub releases. Android itself refuses an APK that is not signed with
 * the same key as the installed app, so a tampered file can't replace it. Nothing about you, your site or
 * your messages is sent: the app only asks GitHub which version is the newest.
 */
object Updater {
    const val LOG = "ModemUpdate"
    private const val RELEASES = "https://github.com/KiruiElisha/sms-ledger/releases"
    private val tag = Regex("android-v(\\d+\\.\\d+\\.(\\d+))")

    /** "android-v0.1.15" is version 15: the build number is the last part. Null for any other tag. */
    fun codeOf(name: String): Long? = tag.matchEntire(name)?.groupValues?.get(2)?.toLongOrNull()

    fun installedCode(ctx: Context): Long =
        PackageInfoCompat.getLongVersionCode(ctx.packageManager.getPackageInfo(ctx.packageName, 0))

    fun installedName(ctx: Context): String =
        ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName ?: ""

    /** Android asks once, per app, whether it may install apps. Before Android 8 it is a phone-wide setting. */
    fun mayInstall(ctx: Context): Boolean =
        Build.VERSION.SDK_INT < 26 || ctx.packageManager.canRequestPackageInstalls()

    /** From Android 12 an app may update itself without a tap. */
    fun installsQuietly(ctx: Context): Boolean = Build.VERSION.SDK_INT >= 31 && mayInstall(ctx)

    /** The newest release, or null when this phone already has it. */
    fun newer(ctx: Context): AppRelease? {
        // The page's redirect names the newest tag. GitHub's API would too, but it allows 60 questions an
        // hour from one address, and phones on a mobile network share theirs with many others.
        val name = open("$RELEASES/latest", expect = 302) { it.getHeaderField("Location") ?: "" }
            .substringAfterLast('/')
        val code = codeOf(name)
        Log.i(LOG, "newest is $name, this is ${installedCode(ctx)}")
        if (code == null || code <= installedCode(ctx)) return null
        return AppRelease(code, name.removePrefix("android-v"))
    }

    /** Downloads and hands the APK to Android; [UpdateReceiver] hears how it went. */
    @Synchronized
    fun install(ctx: Context, release: AppRelease, asked: Boolean) {
        val apk = download(ctx, release)
        val installer = ctx.packageManager.packageInstaller
        installer.mySessions.forEach { runCatching { installer.abandonSession(it.sessionId) } }
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(ctx.packageName)
        if (Build.VERSION.SDK_INT >= 31) {
            params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        }
        val id = installer.createSession(params)
        installer.openSession(id).use { session ->
            session.openWrite("modem.apk", 0, apk.length()).use { out ->
                apk.inputStream().use { it.copyTo(out) }
                session.fsync(out)
            }
            val heard = Intent(ctx, UpdateReceiver::class.java)
                .setAction(UpdateReceiver.ACTION_STATUS)
                .putExtra(UpdateReceiver.EXTRA_ASKED, asked)
                .putExtra(UpdateReceiver.EXTRA_NAME, release.name)
            // mutable: Android adds the result to it
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or
                if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
            session.commit(PendingIntent.getBroadcast(ctx, id, heard, flags).intentSender)
        }
    }

    fun forgetDownloads(ctx: Context) {
        folder(ctx).listFiles()?.forEach { it.delete() }
    }

    private fun folder(ctx: Context) = File(ctx.cacheDir, "updates").apply { mkdirs() }

    /** The release's APK; one already downloaded in full is used again. */
    private fun download(ctx: Context, release: AppRelease): File {
        val file = File(folder(ctx), "modem-${release.code}.apk")
        if (isRelease(ctx, file, release)) return file
        forgetDownloads(ctx)
        open("$RELEASES/download/android-v${release.name}/modem-${release.name}.apk") { conn ->
            conn.inputStream.use { input -> file.outputStream().use { input.copyTo(it) } }
        }
        if (!isRelease(ctx, file, release)) {
            file.delete()
            throw IOException("The download was damaged; try again")
        }
        return file
    }

    /** Whether [file] is a whole APK of this app at that version. Its signature is Android's to check. */
    private fun isRelease(ctx: Context, file: File, release: AppRelease): Boolean {
        if (!file.exists()) return false
        val info = ctx.packageManager.getPackageArchiveInfo(file.path, 0) ?: return false
        return info.packageName == ctx.packageName && PackageInfoCompat.getLongVersionCode(info) == release.code
    }

    private fun <T> open(address: String, expect: Int = 200, read: (HttpURLConnection) -> T): T {
        val conn = URL(address).openConnection() as HttpURLConnection
        conn.instanceFollowRedirects = expect == 200
        conn.connectTimeout = 20_000
        conn.readTimeout = 60_000
        conn.setRequestProperty("User-Agent", "Modem")
        try {
            if (conn.responseCode != expect) throw IOException("GitHub answered ${conn.responseCode}")
            return read(conn)
        } finally {
            conn.disconnect()
        }
    }
}
