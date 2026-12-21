package af.shizuku.manager.automation

import af.shizuku.formal.FirewallKernel
import af.shizuku.manager.ShizukuSettings
import af.shizuku.manager.harness.FakePrefs
import android.app.Application
import android.content.Context
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * Compares ShizukuSettings and the automation rules with the generated Dafny kernel.
 * Excluded from unit-test compilation unless the build is invoked with -Pshizuku.fv=true.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class BinderFirewallOracleTest {
    private lateinit var prefs: FakePrefs
    private lateinit var context: Context

    @Before
    fun setUp() {
        prefs = FakePrefs()
        ShizukuSettings.setPreferencesForTesting(prefs)
        ShizukuSettings.clearAutomationFirewallState()
        context = RuntimeEnvironment.getApplication()
    }

    private fun profileBits(packageName: String): Triple<Boolean, Boolean, Boolean> {
        val profile =
            org.json.JSONObject(ShizukuSettings.getAutomationAppProfilesJson()).optJSONObject(packageName)
        if (profile == null) {
            return Triple(false, false, false)
        }
        val keyPresent = profile.has("binder_firewall")
        val keyValue = keyPresent && profile.getBoolean("binder_firewall")
        return Triple(true, keyPresent, keyValue)
    }

    private fun applyProfile(packageName: String) {
        val rule = AppSpecificProfileRule()
        rule.evaluate(ForegroundAppEvent(packageName), context)
        rule.execute(context)
    }

    private fun assertEffectiveMatchesKernel() {
        val override = ShizukuSettings.getAppFirewallOverride()
        val kernel =
            FirewallKernel.effective(
                override != null,
                override == true,
                ShizukuSettings.isBinderFirewallEnabled(),
                ShizukuSettings.isOnTrustedNetwork(),
            )
        assertEquals(kernel, ShizukuSettings.isBinderFirewallEffective())
    }

    @Test
    fun missingPackageEntryLeavesOverrideAbsent() {
        prefs.edit().putBoolean(ShizukuSettings.Keys.KEY_BINDER_FIREWALL_ENABLED, true).apply()
        ShizukuSettings.setAutomationAppProfilesJson("""{"com.other":{"binder_firewall":true}}""")
        applyProfile("com.example")
        assertNull(ShizukuSettings.getAppFirewallOverride())
        val bits = profileBits("com.example")
        assertFalse(FirewallKernel.overridePresent(bits.first, bits.second, bits.third))
        assertEffectiveMatchesKernel()
        assertTrue(ShizukuSettings.isBinderFirewallEffective())
    }

    @Test
    fun presentPackageMissingBinderFirewallForcesOff() {
        prefs.edit().putBoolean(ShizukuSettings.Keys.KEY_BINDER_FIREWALL_ENABLED, true).apply()
        ShizukuSettings.setAutomationAppProfilesJson("""{"com.example":{}}""")
        applyProfile("com.example")
        assertEquals(false, ShizukuSettings.getAppFirewallOverride())
        val bits = profileBits("com.example")
        assertTrue(FirewallKernel.overridePresent(bits.first, bits.second, bits.third))
        assertFalse(FirewallKernel.overrideOn(bits.first, bits.second, bits.third))
        assertEffectiveMatchesKernel()
        assertFalse(ShizukuSettings.isBinderFirewallEffective())
    }

    @Test
    fun presentOverrideWinsOtherwiseUserSwitchAndNotTrustedNetwork() {
        prefs.edit().putBoolean(ShizukuSettings.Keys.KEY_BINDER_FIREWALL_ENABLED, true).apply()
        ShizukuSettings.setOnTrustedNetwork(true)
        ShizukuSettings.setAppFirewallOverride(true)
        assertEffectiveMatchesKernel()
        assertTrue(ShizukuSettings.isBinderFirewallEffective())

        ShizukuSettings.setAppFirewallOverride(null)
        assertEffectiveMatchesKernel()
        assertFalse(ShizukuSettings.isBinderFirewallEffective())

        ShizukuSettings.setOnTrustedNetwork(false)
        assertEffectiveMatchesKernel()
        assertTrue(ShizukuSettings.isBinderFirewallEffective())
    }

    @Test
    fun clearDropsTrustedBitAndOverrideAndKeepsUserSwitch() {
        prefs.edit().putBoolean(ShizukuSettings.Keys.KEY_BINDER_FIREWALL_ENABLED, true).apply()
        ShizukuSettings.setOnTrustedNetwork(true)
        ShizukuSettings.setAppFirewallOverride(false)
        val user = ShizukuSettings.isBinderFirewallEnabled()
        val trusted = ShizukuSettings.isOnTrustedNetwork()
        val override = ShizukuSettings.getAppFirewallOverride()
        ShizukuSettings.clearAutomationFirewallState()
        assertEquals(
            FirewallKernel.clearedUserSwitch(user, trusted, override != null, override == true),
            ShizukuSettings.isBinderFirewallEnabled(),
        )
        assertEquals(
            FirewallKernel.clearedTrustedNetwork(user, trusted, override != null, override == true),
            ShizukuSettings.isOnTrustedNetwork(),
        )
        assertNull(ShizukuSettings.getAppFirewallOverride())
        assertFalse(FirewallKernel.clearedOverridePresent(user, trusted, override != null, override == true))
        assertTrue(ShizukuSettings.isBinderFirewallEnabled())
        assertEffectiveMatchesKernel()
    }

    @Test
    fun missingSsidIsUntrusted() {
        ShizukuSettings.setTrustedNetworks("CafeWiFi")
        val rule = NetworkFirewallRule()
        rule.evaluate(NetworkEvent(true, null), context)
        rule.execute(context)
        assertFalse(ShizukuSettings.isOnTrustedNetwork())
        assertFalse(FirewallKernel.networkTrusted(true, false, true))

        val listed = NetworkFirewallRule()
        listed.evaluate(NetworkEvent(true, "CafeWiFi"), context)
        listed.execute(context)
        assertTrue(ShizukuSettings.isOnTrustedNetwork())
        assertTrue(FirewallKernel.networkTrusted(true, true, true))
    }
}
