package cloud.nergaa.modem

import android.annotation.SuppressLint
import android.content.Context
import android.provider.Settings
import org.json.JSONArray
import org.json.JSONObject

/** One "Sender ID" row from a Modem Source in your site. */
data class SenderRule(val senderId: String, val matchType: String) {
    val key: String get() = "$matchType:${normalize(senderId)}"

    fun matches(address: String?): Boolean {
        val a = normalize(address ?: return false)
        val s = normalize(senderId)
        if (s.isEmpty()) return false
        return when (matchType) {
            "Starts With" -> a.startsWith(s)
            "Contains" -> a.contains(s)
            else -> a == s
        }
    }

    companion object {
        fun normalize(v: String) = v.uppercase().filter { it.isLetterOrDigit() }
    }
}

class Prefs(private val ctx: Context) {
    private val sp = ctx.getSharedPreferences("sms_ledger", Context.MODE_PRIVATE)

    var baseUrl: String
        get() = sp.getString("base_url", "") ?: ""
        set(v) = sp.edit().putString("base_url", v.trim().trimEnd('/')).apply()

    var apiKey: String
        get() = sp.getString("api_key", "") ?: ""
        set(v) = sp.edit().putString("api_key", v.trim()).apply()

    var apiSecret: String
        get() = sp.getString("api_secret", "") ?: ""
        set(v) = sp.edit().putString("api_secret", v.trim()).apply()

    /**
     * How far each sender's inbox has been read (epoch ms), keyed by [SenderRule.key]. Kept per sender
     * so one added or corrected in your site still has its history read; a sender with no mark reads
     * the last [syncDaysBack] days.
     */
    var scanMarks: Map<String, Long>
        get() {
            val o = JSONObject(sp.getString("scan_marks", "{}") ?: "{}")
            return o.keys().asSequence().associateWith { o.getLong(it) }
        }
        set(v) = sp.edit().putString("scan_marks", JSONObject(v).toString()).apply()

    /** Read every watched sender again from [fromMs]; the server drops what it already has. */
    fun rewindScan(fromMs: Long) {
        scanMarks = senders.associate { it.key to fromMs }
    }

    var syncDaysBack: Int
        get() = sp.getInt("sync_days_back", 30)
        set(v) = sp.edit().putInt("sync_days_back", v).apply()

    var serverEnabled: Boolean
        get() = sp.getBoolean("server_enabled", true)
        set(v) = sp.edit().putBoolean("server_enabled", v).apply()

    var lastSyncSummary: String
        get() = sp.getString("last_sync_summary", "Never synced") ?: ""
        set(v) = sp.edit().putString("last_sync_summary", v).apply()

    var senders: List<SenderRule>
        get() {
            val raw = sp.getString("senders", "[]") ?: "[]"
            val arr = JSONArray(raw)
            return (0 until arr.length()).map {
                val o = arr.getJSONObject(it)
                SenderRule(o.optString("sender_id"), o.optString("match_type", "Exact"))
            }
        }
        set(v) {
            val arr = JSONArray()
            v.forEach { arr.put(JSONObject().put("sender_id", it.senderId).put("match_type", it.matchType)) }
            sp.edit().putString("senders", arr.toString()).apply()
        }

    /** The SMS explanation was shown once by itself; after that only the button in Settings asks. */
    var smsAsked: Boolean
        get() = sp.getBoolean("sms_asked", false)
        set(v) = sp.edit().putBoolean("sms_asked", v).apply()

    var notify: Boolean
        get() = sp.getBoolean("notify", true)
        set(v) = sp.edit().putBoolean("notify", v).apply()

    var hideAmounts: Boolean
        get() = sp.getBoolean("hide_amounts", false)
        set(v) = sp.edit().putBoolean("hide_amounts", v).apply()

    /** The last dashboard the server sent, so the home screen opens with numbers when offline. */
    var cachedDashboard: String
        get() = sp.getString("cached_dashboard", "") ?: ""
        set(v) = sp.edit().putString("cached_dashboard", v).apply()

    var cachedInsights: String
        get() = sp.getString("cached_insights", "") ?: ""
        set(v) = sp.edit().putString("cached_insights", v).apply()

    var cachedDashboardAt: Long
        get() = sp.getLong("cached_dashboard_at", 0L)
        set(v) = sp.edit().putLong("cached_dashboard_at", v).apply()

    val isConfigured: Boolean
        get() = baseUrl.startsWith("https://") && apiKey.isNotBlank() && apiSecret.isNotBlank()

    @get:SuppressLint("HardwareIds")
    val deviceId: String
        get() = Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ANDROID_ID) ?: "unknown"

    /** Store the sender list and options returned by modem.api.get_config. */
    fun applyConfig(cfg: JSONObject) {
        serverEnabled = cfg.optInt("enabled", 1) == 1
        syncDaysBack = cfg.optInt("sync_days_back", 30)
        val rules = mutableListOf<SenderRule>()
        val sources = cfg.optJSONArray("sources") ?: JSONArray()
        for (i in 0 until sources.length()) {
            val senders = sources.getJSONObject(i).optJSONArray("senders") ?: continue
            for (j in 0 until senders.length()) {
                val s = senders.getJSONObject(j)
                rules.add(SenderRule(s.optString("sender_id"), s.optString("match_type", "Exact")))
            }
        }
        senders = rules
    }
}
