package af.shizuku.manager.adb

import af.shizuku.manager.receiver.NotifAttemptReceiver
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import timber.log.Timber

/**
 * Raises Android's own local-network prompt (the user's normal system consent, nothing granted on
 * their behalf) for a start that is waiting on it, then acts on the answer:
 *
 *  - Allow: the start is retried once, explicitly, as "Attempt now" would.
 *  - Deny: nothing is started and discovery stays stopped; the card says so and offers another go.
 *  - Deny with Android not asking again: the card opens App info instead.
 *
 * Translucent rather than NoDisplay: a permission prompt needs the activity to stay resumed.
 */
class LocalNetworkConsentActivity : ComponentActivity() {
    private val request =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted -> onAnswer(granted) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val permission = LocalNetworkPermission.required()
        if (permission == null || LocalNetworkPermission.granted(this)) {
            // Allowed in the meantime (App info, Service Doctor): just carry on.
            proceed()
            return
        }
        // After a recreation (rotation) the system prompt, and its result, are already in flight.
        if (savedInstanceState == null) request.launch(permission)
    }

    private fun onAnswer(granted: Boolean) {
        Timber.tag(TAG).i("local network prompt answered: granted=%b", granted)
        if (granted) {
            proceed()
            return
        }
        val permission = LocalNetworkPermission.required()
        // First denial: Android will ask again. A denial it will not repeat shows no prompt at all.
        val permanent = permission != null && !shouldShowRequestPermissionRationale(permission)
        LocalNetworkConsent.report(applicationContext, denied = true, permanent = permanent)
        finish()
    }

    private fun proceed() {
        LocalNetworkConsent.clear(applicationContext)
        NotifAttemptReceiver.attempt(applicationContext)
        finish()
    }

    private companion object {
        const val TAG = "LocalNetworkConsent"
    }
}
