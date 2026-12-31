package com.smsledger.app

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import androidx.core.content.pm.PackageInfoCompat
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/** A published version of this app: where its APK is and what the file must hash to. */
data class AppRelease(val code: Long, val name: String, val url: String, val sha256: String)

/**
 * Keeps the app current from its GitHub releases. Android itself refuses an APK that is not signed with
 * the same key as the installed app, so a tampered file can't replace it. Nothing about you, your site or
 * your messages is sent: the app only asks GitHub which version is the newest.
 */
object Updater {
    private const val RELEASES = "https://github.com/KiruiElisha/sms-ledger/releases/download/"
    private const val LATEST = "https://api.github.com/repos/KiruiElisha/sms-ledger/releases/latest"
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
        val json = JSONObject(open(LATEST) { it.inputStream.bufferedReader().readText() })
        val name = json.optString("tag_name")
        val code = codeOf(name) ?: return null
        if (code <= installedCode(ctx)) return null
        val assets = json.getJSONArray("assets")
        val apk = (0 until assets.length()).map { assets.getJSONObject(it) }
            .firstOrNull { it.optString("name").endsWith(".apk") } ?: return null
        val url = apk.getString("browser_download_url")
        val digest = apk.optString("digest")
        if (!url.startsWith(RELEASES) || !digest.startsWith("sha256:")) throw IOException("Unexpected release file")
        return AppRelease(code, name.removePrefix("android-v"), url, digest.removePrefix("sha256:"))
    }

    /** Downloads and hands the APK to Android; [UpdateReceiver] hears how it went. */
    @Synchronized
    fun install(ctx: Context, release: AppRelease, asked: Boolean) {
        val apk = download(ctx, release)
        val info = ctx.packageManager.getPackageArchiveInfo(apk.path, 0)
        if (info?.packageName != ctx.packageName || PackageInfoCompat.getLongVersionCode(info) != release.code) {
            apk.delete()
            throw IOException("The downloaded file is not Modem ${release.name}")
        }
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

    /** The verified APK; one already downloaded is used again. */
    private fun download(ctx: Context, release: AppRelease): File {
        val file = File(folder(ctx), "modem-${release.code}.apk")
        if (file.exists() && sha256(file) == release.sha256) return file
        forgetDownloads(ctx)
        open(release.url) { conn ->
            conn.inputStream.use { input -> file.outputStream().use { input.copyTo(it) } }
        }
        if (sha256(file) != release.sha256) {
            file.delete()
            throw IOException("The download was damaged; try again")
        }
        return file
    }

    private fun <T> open(address: String, read: (HttpURLConnection) -> T): T {
        val conn = URL(address).openConnection() as HttpURLConnection
        conn.connectTimeout = 20_000
        conn.readTimeout = 60_000
        conn.setRequestProperty("User-Agent", "Modem")
        try {
            if (conn.responseCode != 200) throw IOException("GitHub answered ${conn.responseCode}")
            return read(conn)
        } finally {
            conn.disconnect()
        }
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }
}
