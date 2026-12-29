package af.shizuku.formal;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import BinderFirewall.__default;
import dafny.Tuple2;
import dafny.Tuple4;
import org.json.JSONObject;
import org.junit.Test;

/**
 * Differential check: the same profile JSON rules AppSpecificProfileRule uses,
 * compared with the generated Dafny kernel.
 */
public class BinderFirewallKernelTest {
    private static Boolean productionOverride(String profilesJson, String packageName) {
        try {
            JSONObject profile = new JSONObject(profilesJson).optJSONObject(packageName);
            if (profile == null) {
                return null;
            }
            return profile.optBoolean("binder_firewall", false);
        } catch (Exception e) {
            return null;
        }
    }

    private static Tuple2 kernelOverride(String profilesJson, String packageName) throws Exception {
        JSONObject root = new JSONObject(profilesJson);
        JSONObject profile = root.optJSONObject(packageName);
        boolean packagePresent = profile != null;
        boolean keyPresent = packagePresent && profile.has("binder_firewall");
        boolean keyValue = keyPresent && profile.getBoolean("binder_firewall");
        return __default.OverrideFromProfile(packagePresent, keyPresent, keyValue);
    }

    private static void assertOverrideAgrees(String json, String pkg) throws Exception {
        Boolean production = productionOverride(json, pkg);
        Tuple2 kernel = kernelOverride(json, pkg);
        boolean present = (Boolean) kernel.dtor__0();
        boolean on = (Boolean) kernel.dtor__1();
        if (production == null) {
            assertFalse(present);
        } else {
            assertTrue(present);
            assertEquals(production.booleanValue(), on);
        }
    }

    @Test
    public void missingPackageEntryLeavesOverrideAbsent() throws Exception {
        String json = "{\"com.other\":{\"binder_firewall\":true}}";
        assertNull(productionOverride(json, "com.example"));
        assertOverrideAgrees(json, "com.example");
        Tuple2 kernel = kernelOverride(json, "com.example");
        assertFalse((Boolean) kernel.dtor__0());
    }

    @Test
    public void presentPackageMissingBinderFirewallForcesOff() throws Exception {
        String json = "{\"com.example\":{}}";
        assertEquals(Boolean.FALSE, productionOverride(json, "com.example"));
        assertOverrideAgrees(json, "com.example");
        Tuple2 kernel = kernelOverride(json, "com.example");
        assertTrue((Boolean) kernel.dtor__0());
        assertFalse((Boolean) kernel.dtor__1());
        assertFalse(__default.Effective(true, false, true, false));
    }

    @Test
    public void presentOverrideWinsOverUserSwitchAndTrustedNetwork() {
        assertTrue(__default.Effective(true, true, false, true));
        assertFalse(__default.Effective(true, false, true, false));
    }

    @Test
    public void withoutOverrideUserSwitchRelaxesOnTrustedNetwork() {
        assertTrue(__default.Effective(false, false, true, false));
        assertFalse(__default.Effective(false, false, true, true));
        assertFalse(__default.Effective(false, false, false, false));
    }

    @Test
    public void clearDropsTrustedBitAndOverrideAndKeepsUserSwitch() {
        Tuple4 cleared = __default.Clear(true, true, true, true);
        assertTrue((Boolean) cleared.dtor__0());
        assertFalse((Boolean) cleared.dtor__1());
        assertFalse((Boolean) cleared.dtor__2());
        assertFalse((Boolean) cleared.dtor__3());
        assertTrue(__default.Effective(
                (Boolean) cleared.dtor__2(),
                (Boolean) cleared.dtor__3(),
                (Boolean) cleared.dtor__0(),
                (Boolean) cleared.dtor__1()));
    }

    @Test
    public void missingSsidIsUntrusted() {
        assertFalse(__default.NetworkTrusted(true, false, true));
        assertFalse(__default.NetworkTrusted(true, false, false));
        assertTrue(__default.NetworkTrusted(true, true, true));
        assertFalse(__default.NetworkTrusted(true, true, false));
        assertFalse(__default.NetworkTrusted(false, true, true));
    }
}
