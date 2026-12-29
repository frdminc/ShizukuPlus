// Class __default
// Dafny class __default compiled into Java
package BinderFirewall;

@SuppressWarnings({"unchecked", "deprecation"})
public class __default {
  public __default() {
  }
  public static dafny.Tuple2 OverrideFromProfile(boolean packagePresent, boolean keyPresent, boolean keyValue)
  {
    boolean overridePresent = false;
    boolean overrideOn = false;
    if(true) {
      if (!(packagePresent)) {
        overridePresent = false;
        overrideOn = false;
      } else if (!(keyPresent)) {
        overridePresent = true;
        overrideOn = false;
      } else {
        overridePresent = true;
        overrideOn = keyValue;
      }
    }
    return new dafny.Tuple2<>(overridePresent, overrideOn);
  }
  public static boolean Effective(boolean overridePresent, boolean overrideOn, boolean userSwitch, boolean trustedNetwork)
  {
    boolean on = false;
    if(true) {
      if (overridePresent) {
        on = overrideOn;
      } else {
        on = (userSwitch) && (!(trustedNetwork));
      }
    }
    return on;
  }
  public static dafny.Tuple4 Clear(boolean userSwitch, boolean trustedNetwork, boolean overridePresent, boolean overrideOn)
  {
    boolean userSwitchOut = false;
    boolean trustedOut = false;
    boolean overridePresentOut = false;
    boolean overrideOnOut = false;
    if(true) {
      userSwitchOut = userSwitch;
      trustedOut = false;
      overridePresentOut = false;
      overrideOnOut = false;
    }
    return new dafny.Tuple4<>(userSwitchOut, trustedOut, overridePresentOut, overrideOnOut);
  }
  public static boolean NetworkTrusted(boolean wifiConnected, boolean ssidPresent, boolean ssidListed)
  {
    boolean trusted = false;
    if(true) {
      trusted = ((wifiConnected) && (ssidPresent)) && (ssidListed);
    }
    return trusted;
  }
  @Override
  public java.lang.String toString() {
    return "BinderFirewall._default";
  }
}
