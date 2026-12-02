package af.shizuku.manager.adb

import af.shizuku.manager.R
import af.shizuku.manager.utils.ShizukuIssues
import android.app.Application
import android.os.Build
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers

/**
 * What a background start does when Android still wants the user's local-network decision. The
 * system prompt itself is not exercised here (a JVM test cannot show it); the API 37.0 emulator
 * job (scripts/ci/android17-consent.sh) drives the real prompt.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class LocalNetworkConsentTest {
    private lateinit var app: Application
    private val originalSdk = Build.VERSION.SDK_INT

    @Before
    fun setUp() {
        app = RuntimeEnvironment.getApplication()
        ShizukuIssues.clear(app, ShizukuIssues.KEY_LOCAL_NETWORK)
    }

    @After
    fun tearDown() {
        setSdk(originalSdk)
        ShizukuIssues.clear(app, ShizukuIssues.KEY_LOCAL_NETWORK)
    }

    private fun setSdk(sdk: Int) = ReflectionHelpers.setStaticField(Build.VERSION::class.java, "SDK_INT", sdk)

    @Test
    fun nothing_to_wait_for_before_android_16() {
        setSdk(35)
        assertTrue(LocalNetworkConsent.isSatisfied(app))
        LocalNetworkConsent.requireOrThrow(app)
    }

    @Test
    fun android_17_without_the_permission_waits_for_the_user() {
        setSdk(37)
        shadowOf(app).denyPermissions("android.permission.ACCESS_LOCAL_NETWORK")
        try {
            LocalNetworkConsent.requireOrThrow(app)
            fail("expected LocalNetworkConsentNeededException")
        } catch (_: LocalNetworkConsentNeededException) {
        }
    }

    @Test
    fun android_17_with_the_permission_carries_on() {
        setSdk(37)
        shadowOf(app).grantPermissions("android.permission.ACCESS_LOCAL_NETWORK")
        LocalNetworkConsent.requireOrThrow(app)
    }

    @Test
    fun android_16_gates_on_nearby_wifi_devices_not_the_android_17_permission() {
        setSdk(36)
        shadowOf(app).denyPermissions(android.Manifest.permission.NEARBY_WIFI_DEVICES)
        shadowOf(app).grantPermissions("android.permission.ACCESS_LOCAL_NETWORK")
        assertFalse(LocalNetworkConsent.isSatisfied(app))
    }

    @Test
    fun the_card_offers_allow_then_app_info_once_android_stops_asking() {
        LocalNetworkConsent.report(app)
        val asking = ShizukuIssues.top()!!
        assertEquals(ShizukuIssues.KEY_LOCAL_NETWORK, asking.key)
        assertEquals(ShizukuIssues.Severity.URGENT, asking.severity)
        assertEquals(app.getString(R.string.issue_local_network_allow), asking.actions.first().label)

        LocalNetworkConsent.report(app, denied = true, permanent = true)
        val permanent = ShizukuIssues.top()!!
        assertEquals(app.getString(R.string.issue_local_network_open_settings), permanent.actions.first().label)
        assertEquals(app.getString(R.string.issue_local_network_settings_text), permanent.text)
    }

    @Test
    fun a_running_server_clears_the_card() {
        LocalNetworkConsent.report(app)
        ShizukuIssues.clearStartProblems(app)
        assertNull(ShizukuIssues.top())
    }
}
