package com.smsledger.app

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import android.util.Log
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.materialswitch.MaterialSwitch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** The Connection, SMS access, and the app's own preferences. */
class SettingsScreen(
    parent: ViewGroup,
    private val prefs: Prefs,
    private val hasSmsPermission: () -> Boolean,
    private val askPermission: () -> Unit,
    private val changed: () -> Unit,  // the other tabs reload next time they are shown
) {
    val view: View = LayoutInflater.from(parent.context).inflate(R.layout.screen_settings, parent, false)
    private val ctx = parent.context
    private val url = view.findViewById<TextView>(R.id.url)
    private val apiKey = view.findViewById<TextView>(R.id.api_key)
    private val apiSecret = view.findViewById<TextView>(R.id.api_secret)
    private val status = view.findViewById<TextView>(R.id.status)
    private val version = view.findViewById<TextView>(R.id.version)

    init {
        url.text = prefs.baseUrl
        apiKey.text = prefs.apiKey
        apiSecret.text = prefs.apiSecret
        view.findViewById<View>(R.id.save).setOnClickListener { saveAndTest() }
        view.findViewById<View>(R.id.permission).setOnClickListener { askPermission() }
        view.findViewById<View>(R.id.sync).setOnClickListener { syncNow() }
        view.findViewById<View>(R.id.history).setOnClickListener { readOlder() }
        view.findViewById<View>(R.id.find_senders).setOnClickListener { findSenders() }
        view.findViewById<View>(R.id.lines).setOnClickListener { setLines() }
        view.findViewById<View>(R.id.check_update).setOnClickListener { checkForUpdate() }
        view.findViewById<MaterialSwitch>(R.id.auto_update).apply {
            isChecked = prefs.autoUpdate
            setOnCheckedChangeListener { _, on -> prefs.autoUpdate = on }
        }
        view.findViewById<MaterialSwitch>(R.id.notify).apply {
            isChecked = prefs.notify
            setOnCheckedChangeListener { _, on -> prefs.notify = on }
        }
        view.findViewById<MaterialSwitch>(R.id.hide_amounts).apply {
            isChecked = prefs.hideAmounts
            setOnCheckedChangeListener { _, on -> prefs.hideAmounts = on; changed() }
        }
    }

    fun refresh() {
        status.text = statusText()
        version.text = listOf("Version ${Updater.installedName(ctx)}", prefs.updateProblem)
            .filter { it.isNotEmpty() }.joinToString("\n")
    }

    private fun checkForUpdate() {
        toast("Checking…")
        Background.run({ Updater.newer(ctx) }) { result ->
            result.onFailure { Log.w(Updater.LOG, "check", it) }
            val release = result.getOrElse { return@run toast("Could not check: ${it.message}") }
                ?: return@run toast("This is the newest version")
            if (!Updater.mayInstall(ctx)) return@run askToInstall(release)
            version.text = ctx.getString(R.string.downloading, release.name)
            Background.run({ Updater.install(ctx, release, asked = true) }) { done ->
                done.onFailure { prefs.updateProblem = it.message ?: "The update failed" }
                version.postDelayed({ refresh() }, 3000)
            }
        }
    }

    private fun askToInstall(release: AppRelease) {
        MaterialAlertDialogBuilder(ctx)
            .setTitle(ctx.getString(R.string.version_available, release.name))
            .setMessage(R.string.allow_updates)
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(R.string.open_settings) { _, _ ->
                ctx.startActivity(
                    Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
                )
            }
            .show()
    }

    private fun syncNow() {
        if (!prefs.isConfigured) return toast("Save the connection details first")
        SyncWorker.runNow(ctx)
        toast("Sync started")
        status.postDelayed({ refresh() }, 4000)
    }

    private fun readOlder() {
        if (!prefs.isConfigured || prefs.senders.isEmpty()) return toast("Connect to your site first")
        if (!hasSmsPermission()) return askPermission()
        val day = 24L * 60 * 60 * 1000
        val choices = listOf("Last 3 months" to 92 * day, "Last year" to 366 * day, "Everything" to Long.MAX_VALUE)
        MaterialAlertDialogBuilder(ctx)
            .setTitle(R.string.read_older)
            .setItems(choices.map { it.first }.toTypedArray()) { _, i ->
                val back = choices[i].second
                prefs.rewindScan(if (back == Long.MAX_VALUE) 1L else System.currentTimeMillis() - back)
                SyncWorker.runNow(ctx)
                toast("Reading ${choices[i].first.lowercase()}; this can take a few minutes")
                status.postDelayed({ refresh() }, 6000)
            }
            .show()
    }

    /** Which inbox senders send Ksh/KES, so a source can be pointed at the right sender name. */
    private fun findSenders() {
        if (!hasSmsPermission()) return askPermission()
        toast("Looking through the inbox…")
        Background.run({ SenderFinder.find(ctx, prefs.senders) }) { result ->
            val found = result.getOrElse { return@run toast(it.message ?: "Could not read the inbox") }
            val lines = found.take(15).joinToString("\n") { s ->
                "${if (s.watched) "✓" else "✗"} ${s.address}: ${s.count} message${if (s.count == 1) "" else "s"}"
            }
            MaterialAlertDialogBuilder(ctx)
                .setTitle(R.string.find_senders)
                .setMessage(
                    if (found.isEmpty()) "No message on this phone mentions Ksh or KES."
                    else "$lines\n\n✓ is read by a Modem Source. For a ✗ sender you want, add its name as a " +
                        "Sender ID on that Modem Source on your site, then Sync now."
                )
                .setPositiveButton(android.R.string.ok, null)
                .show()
        }
    }

    /** Which number each SIM has, so two M-PESA lines go to two accounts. */
    private fun setLines() {
        if (!hasSmsPermission()) return askPermission()
        if (prefs.senders.isEmpty()) return toast("Save and test the connection first")
        toast("Looking through the inbox…")
        Background.run({ LineFinder.find(ctx, prefs.senders) }) { result ->
            val found = result.getOrElse { return@run toast(it.message ?: "Could not read the inbox") }
            if (found.isEmpty()) return@run toast("No message on this phone says which SIM it came on")
            showLines(found)
        }
    }

    private fun showLines(found: List<SimLine>) {
        val saved = prefs.lines
        val inflater = LayoutInflater.from(ctx)
        val body = inflater.inflate(R.layout.dialog_lines, null)
        val list = body.findViewById<ViewGroup>(R.id.lines_list)
        val fields = found.map { line ->
            val row = inflater.inflate(R.layout.item_line, list, false)
            row.findViewById<TextView>(R.id.line_name).text =
                LineFinder.slotName(line.sim) ?: ctx.getString(R.string.earlier_sim)
            val date = SimpleDateFormat("d MMM yyyy", Locale.getDefault()).format(Date(line.latest.timestamp))
            val text = line.latest.body.replace(Regex("\\s+"), " ").take(110)
            row.findViewById<TextView>(R.id.line_latest).text =
                ctx.getString(R.string.line_latest, line.count, date, text)
            val number = row.findViewById<TextView>(R.id.line_number)
            number.text = saved[line.sim] ?: ""
            list.addView(row)
            line.sim to number
        }
        body.findViewById<TextView>(R.id.lines_hint).text =
            prefs.siteLines.entries.joinToString("\n") { (number, source) -> "$number: $source" }
                .ifEmpty { ctx.getString(R.string.no_site_lines) }
        val dialog = MaterialAlertDialogBuilder(ctx)
            .setTitle(R.string.lines)
            .setView(body)
            .setNegativeButton(android.R.string.cancel, null)
            .setPositiveButton(R.string.save, null)
            .show()
        // set here so a wrong number keeps the dialog open
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val typed = fields.map { (sim, field) -> Triple(sim, field, field.text.filter { it.isDigit() || it == '+' }.toString()) }
            val wrong = typed.firstOrNull { it.third.isNotEmpty() && !it.third.matches(Regex("\\+?\\d{9,13}")) }
            if (wrong != null) {
                wrong.second.error = ctx.getString(R.string.line_wrong)
                return@setOnClickListener
            }
            val shown = typed.map { it.first }.toSet()
            prefs.lines = saved.filterKeys { it !in shown } +
                typed.filter { it.third.isNotEmpty() }.associate { it.first to it.third }
            dialog.dismiss()
            syncNow()
        }
    }

    private fun saveAndTest() {
        val u = url.text.toString().trim()
        if (!u.startsWith("https://")) return toast("Use the https:// address of your site")
        prefs.baseUrl = u
        prefs.apiKey = apiKey.text.toString()
        prefs.apiSecret = apiSecret.text.toString()
        status.text = "Testing connection…"
        Background.run({ ErpClient(prefs).getConfig() }) { result ->
            val message = result.fold(
                onSuccess = { cfg ->
                    prefs.applyConfig(cfg)
                    SyncWorker.schedule(ctx)
                    SyncWorker.runNow(ctx)
                    changed()
                    val senders = prefs.senders.joinToString { it.senderId }
                    "Connected as ${cfg.optString("user")}.\nWatching senders: " +
                        "${senders.ifEmpty { "none - enable a Modem Source in your site" }}\n" +
                        "First sync reads the last ${prefs.syncDaysBack} days."
                },
                onFailure = { "Connection failed: ${it.message ?: it.javaClass.simpleName}" },
            )
            status.text = message + "\n\n" + statusText()
        }
    }

    private fun statusText(): String {
        val senders = prefs.senders.joinToString { it.senderId }.ifEmpty { "-" }
        return buildString {
            appendLine("SMS access: ${if (hasSmsPermission()) "allowed" else "NOT allowed"}")
            appendLine("Senders: $senders")
            appendLine("Waiting to upload: ${PendingQueue(ctx).size()}")
            if (prefs.waitingForLine > 0) {
                appendLine("${prefs.waitingForLine} messages need their SIM's number: open M-PESA lines")
            }
            append("Last sync: ${prefs.lastSyncSummary}")
        }
    }

    private fun toast(message: String) = Toast.makeText(ctx, message, Toast.LENGTH_SHORT).show()
}
