package cloud.nergaa.modem

import android.content.Context
import android.content.Intent
import android.net.Uri
import com.google.android.material.dialog.MaterialAlertDialogBuilder

/** Says what is read and where it goes, before Android asks for SMS access. Google Play requires it. */
object SmsDisclosure {
    private const val PRIVACY_URL = "https://github.com/KiruiElisha/sms-ledger/blob/main/docs/PRIVACY.md"

    fun show(ctx: Context, siteUrl: String, onAgree: () -> Unit) {
        val site = Uri.parse(siteUrl).host ?: ctx.getString(R.string.your_site)
        MaterialAlertDialogBuilder(ctx)
            .setTitle(R.string.disclosure_title)
            .setMessage(ctx.getString(R.string.disclosure, site))
            .setPositiveButton(R.string.agree) { _, _ -> onAgree() }
            .setNegativeButton(R.string.not_now, null)
            .setNeutralButton(R.string.privacy_policy) { _, _ -> openPrivacyPolicy(ctx) }
            .setCancelable(false)
            .show()
    }

    fun openPrivacyPolicy(ctx: Context) {
        ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(PRIVACY_URL)))
    }
}
