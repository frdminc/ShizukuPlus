// Phase 0 reference oracle. Kotlin and Java stay the implementation.
// Missing package entry leaves the override absent. A present package object
// with no binder_firewall key uses optBoolean's default, false, so the
// firewall is forced off. A present override wins. Otherwise the user switch
// applies, relaxed on a trusted network. Clear drops the trusted-network bit
// and the override and leaves the user switch. A missing SSID is untrusted.

module BinderFirewall {
  method OverrideFromProfile(packagePresent: bool, keyPresent: bool, keyValue: bool)
      returns (overridePresent: bool, overrideOn: bool)
    ensures !packagePresent ==> !overridePresent
    ensures packagePresent && !keyPresent ==> overridePresent && !overrideOn
    ensures packagePresent && keyPresent ==> overridePresent && overrideOn == keyValue
  {
    if !packagePresent {
      overridePresent := false;
      overrideOn := false;
    } else if !keyPresent {
      overridePresent := true;
      overrideOn := false;
    } else {
      overridePresent := true;
      overrideOn := keyValue;
    }
  }

  method Effective(overridePresent: bool, overrideOn: bool, userSwitch: bool, trustedNetwork: bool)
      returns (on: bool)
    ensures overridePresent ==> on == overrideOn
    ensures !overridePresent ==> on == (userSwitch && !trustedNetwork)
  {
    if overridePresent {
      on := overrideOn;
    } else {
      on := userSwitch && !trustedNetwork;
    }
  }

  method Clear(userSwitch: bool, trustedNetwork: bool, overridePresent: bool, overrideOn: bool)
      returns (userSwitchOut: bool, trustedOut: bool, overridePresentOut: bool, overrideOnOut: bool)
    ensures userSwitchOut == userSwitch
    ensures !trustedOut
    ensures !overridePresentOut
    ensures !overrideOnOut
  {
    userSwitchOut := userSwitch;
    trustedOut := false;
    overridePresentOut := false;
    overrideOnOut := false;
  }

  method NetworkTrusted(wifiConnected: bool, ssidPresent: bool, ssidListed: bool)
      returns (trusted: bool)
    ensures !ssidPresent ==> !trusted
    ensures trusted == (wifiConnected && ssidPresent && ssidListed)
  {
    trusted := wifiConnected && ssidPresent && ssidListed;
  }
}
