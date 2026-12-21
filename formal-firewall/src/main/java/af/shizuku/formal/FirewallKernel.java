package af.shizuku.formal;

import BinderFirewall.__default;
import dafny.Tuple2;
import dafny.Tuple4;

/** Boolean facade over the generated Dafny kernel, so callers avoid raw tuple types. */
public final class FirewallKernel {
    private FirewallKernel() {}

    public static boolean overridePresent(boolean packagePresent, boolean keyPresent, boolean keyValue) {
        Tuple2 result = __default.OverrideFromProfile(packagePresent, keyPresent, keyValue);
        return (Boolean) result.dtor__0();
    }

    public static boolean overrideOn(boolean packagePresent, boolean keyPresent, boolean keyValue) {
        Tuple2 result = __default.OverrideFromProfile(packagePresent, keyPresent, keyValue);
        return (Boolean) result.dtor__1();
    }

    public static boolean effective(
            boolean overridePresent, boolean overrideOn, boolean userSwitch, boolean trustedNetwork) {
        return __default.Effective(overridePresent, overrideOn, userSwitch, trustedNetwork);
    }

    public static boolean clearedUserSwitch(
            boolean userSwitch, boolean trustedNetwork, boolean overridePresent, boolean overrideOn) {
        Tuple4 cleared = __default.Clear(userSwitch, trustedNetwork, overridePresent, overrideOn);
        return (Boolean) cleared.dtor__0();
    }

    public static boolean clearedTrustedNetwork(
            boolean userSwitch, boolean trustedNetwork, boolean overridePresent, boolean overrideOn) {
        Tuple4 cleared = __default.Clear(userSwitch, trustedNetwork, overridePresent, overrideOn);
        return (Boolean) cleared.dtor__1();
    }

    public static boolean clearedOverridePresent(
            boolean userSwitch, boolean trustedNetwork, boolean overridePresent, boolean overrideOn) {
        Tuple4 cleared = __default.Clear(userSwitch, trustedNetwork, overridePresent, overrideOn);
        return (Boolean) cleared.dtor__2();
    }

    public static boolean networkTrusted(boolean wifiConnected, boolean ssidPresent, boolean ssidListed) {
        return __default.NetworkTrusted(wifiConnected, ssidPresent, ssidListed);
    }
}
