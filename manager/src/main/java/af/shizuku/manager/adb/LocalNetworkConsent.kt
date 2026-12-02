package af.shizuku.manager.adb

import af.shizuku.manager.R
import af.shizuku.manager.utils.ShizukuIssues
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import timber.log.Timber

/**
 * Thrown by a background start that reaches mDNS discovery while Android still wants the user's
 * decision on local-network access (Android 17 blocks the lookup until it is allowed; targeting
 * SDK 37 or later is what makes the platform ask). Not retried: a retry would only time out the
 * same way, 15 seconds later, and then wrongly suggest TCP Mode.
 */
class LocalNetworkConsentNeededException(
    message: String = "Local network access is not allowed, so wireless debugging cannot be discovered",
) : Exception(message)

/**
 * What a start that needs local-network access tells the user, and where it sends them. The
 * system prompt itself is raised only by [LocalNetworkConsentActivity], in front of the user:
 * a background worker cannot show it.
 */
object LocalNetworkConsent {
    /** Nothing to wait for on this OS, or access is allowed. */
    fun isSatisfied(context: Context): Boolean = LocalNetworkPermission.granted(context)

    /** Called where discovery would start; throws when the user's decision is still needed. */
    fun requireOrThrow(context: Context) {
        if (!isSatisfied(context)) throw LocalNetworkConsentNeededException()
    }

    /**
     * Posts the card that sends the user to the system prompt. [permanent] is true once Android
     * will not show the prompt again; the card then opens App info instead.
     */
    fun report(
        context: Context,
        denied: Boolean = false,
        permanent: Boolean = false,
    ) {
        Timber.tag(TAG).i("card: denied=%b permanent=%b", denied, permanent)
        val action =
            if (permanent) {
                ShizukuIssues.Action(
                    context.getString(R.string.issue_local_network_open_settings),
                    PendingIntent.getActivity(
                        context,
                        REQUEST_APP_INFO,
                        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", context.packageName, null))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
                    ),
                )
            } else {
                ShizukuIssues.Action(
                    context.getString(R.string.issue_local_network_allow),
                    PendingIntent.getActivity(
                        context,
                        REQUEST_ALLOW,
                        Intent(context, LocalNetworkConsentActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
                    ),
                )
            }
        val text =
            when {
                permanent -> R.string.issue_local_network_settings_text
                denied -> R.string.issue_local_network_denied_text
                else -> R.string.issue_local_network_text
            }
        ShizukuIssues.report(
            context,
            ShizukuIssues.Issue(
                ShizukuIssues.KEY_LOCAL_NETWORK,
                ShizukuIssues.Severity.URGENT,
                context.getString(R.string.issue_local_network_title),
                context.getString(text),
                listOf(action, ShizukuIssues.openDoctorAction(context)),
            ),
        )
    }

    fun clear(context: Context) = ShizukuIssues.clear(context, ShizukuIssues.KEY_LOCAL_NETWORK)

    private const val TAG = "LocalNetworkConsent"
    private const val REQUEST_ALLOW = 21
    private const val REQUEST_APP_INFO = 22
}
