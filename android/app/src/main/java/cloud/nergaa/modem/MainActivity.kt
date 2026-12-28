package cloud.nergaa.modem

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.widget.FrameLayout
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.google.android.material.bottomnavigation.BottomNavigationView
import com.google.android.material.dialog.MaterialAlertDialogBuilder

/** Four tabs: Home (the month), Insights (trends and where money went), Activity (every message) and Settings. */
class MainActivity : AppCompatActivity() {

    private lateinit var prefs: Prefs
    private lateinit var nav: BottomNavigationView
    private lateinit var home: HomeScreen
    private lateinit var insights: InsightsScreen
    private lateinit var feed: ActivityScreen
    private lateinit var settings: SettingsScreen
    private val loaded = mutableSetOf<Int>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        prefs = Prefs(this)
        keepClearOfSystemBars()
        val screens = findViewById<FrameLayout>(R.id.screens)
        home = HomeScreen(screens, prefs) { nav.selectedItemId = R.id.tab_activity; feed.showAttention() }
        insights = InsightsScreen(screens, prefs)
        feed = ActivityScreen(screens, this, prefs)
        settings = SettingsScreen(screens, prefs, ::hasSmsPermission, ::askPermissions) { loaded.clear() }
        listOf(home.view, insights.view, feed.view, settings.view).forEach { screens.addView(it) }

        nav = findViewById(R.id.nav)
        nav.setOnItemSelectedListener { show(it.itemId); true }
        val first = intent.getIntExtra(EXTRA_TAB, if (prefs.isConfigured) R.id.tab_home else R.id.tab_settings)
        nav.selectedItemId = first
        show(first)

        if (prefs.isConfigured) SyncWorker.schedule(this)
        if (prefs.isConfigured && !hasSmsPermission() && !prefs.smsAsked) askPermissions()
    }

    /** Android 15 and later draw the app behind the status bar and the keyboard. */
    private fun keepClearOfSystemBars() {
        ViewCompat.setOnApplyWindowInsetsListener(findViewById(R.id.root)) { root, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val keyboard = insets.getInsets(WindowInsetsCompat.Type.ime()).bottom
            // the bottom navigation adds the navigation bar's height itself
            root.setPadding(bars.left, bars.top, bars.right, (keyboard - bars.bottom).coerceAtLeast(0))
            insets
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getIntExtra(EXTRA_TAB, 0).takeIf { it != 0 }?.let {
            nav.selectedItemId = it
            loaded.remove(it)
            show(it)
        }
    }

    override fun onResume() {
        super.onResume()
        settings.refresh()
    }

    /** Each tab loads the first time it is opened, and again by pulling down. */
    private fun show(tab: Int) {
        home.view.visibility = if (tab == R.id.tab_home) View.VISIBLE else View.GONE
        insights.view.visibility = if (tab == R.id.tab_insights) View.VISIBLE else View.GONE
        feed.view.visibility = if (tab == R.id.tab_activity) View.VISIBLE else View.GONE
        settings.view.visibility = if (tab == R.id.tab_settings) View.VISIBLE else View.GONE
        if (!loaded.add(tab)) return
        when (tab) {
            R.id.tab_home -> home.load()
            R.id.tab_insights -> insights.load()
            R.id.tab_activity -> feed.reload()
            R.id.tab_settings -> settings.refresh()
        }
    }

    private fun hasSmsPermission(): Boolean =
        checkSelfPermission(Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED &&
            checkSelfPermission(Manifest.permission.RECEIVE_SMS) == PackageManager.PERMISSION_GRANTED

    private fun needsNotificationPermission() = Build.VERSION.SDK_INT >= 33 &&
        checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED

    /** Asked for once the site is known, and never before the person agrees to what is read and sent. */
    private fun askPermissions() {
        if (hasSmsPermission()) return requestNotifications()
        prefs.smsAsked = true
        SmsDisclosure.show(this, prefs.baseUrl) {
            val wanted = mutableListOf(Manifest.permission.READ_SMS, Manifest.permission.RECEIVE_SMS)
            if (needsNotificationPermission()) wanted += Manifest.permission.POST_NOTIFICATIONS
            requestPermissions(wanted.toTypedArray(), REQ_PERMISSIONS)
        }
    }

    private fun requestNotifications() {
        if (needsNotificationPermission()) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_PERMISSIONS)
        }
    }

    /** After two refusals Android stops asking, so the only way left is the app's settings page. */
    private fun offerAppSettings() {
        MaterialAlertDialogBuilder(this)
            .setTitle(R.string.sms_blocked_title)
            .setMessage(R.string.sms_blocked)
            .setPositiveButton(R.string.open_settings) { _, _ ->
                val app = Uri.fromParts("package", packageName, null)
                startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, app))
            }
            .setNegativeButton(R.string.not_now, null)
            .show()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQ_PERMISSIONS) return
        settings.refresh()
        if (hasSmsPermission()) {
            if (prefs.isConfigured) SyncWorker.runNow(this)
        } else if (!shouldShowRequestPermissionRationale(Manifest.permission.READ_SMS)) {
            offerAppSettings()
        }
    }

    companion object {
        const val EXTRA_TAB = "tab"
        private const val REQ_PERMISSIONS = 42
    }
}
