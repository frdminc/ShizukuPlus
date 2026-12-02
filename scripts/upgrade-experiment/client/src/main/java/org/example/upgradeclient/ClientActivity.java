package org.example.upgradeclient;

import android.app.Activity;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.util.Log;
import android.widget.TextView;

import rikka.shizuku.Shizuku;

/**
 * A normal Shizuku client: it shows WAITING_FOR_BINDER until a server hands it a binder, then
 * GRANTED or DENIED from checkSelfPermission(), plus the server's reported API version. With
 * the intent extra mode=request it asks for permission once, through the manager's own dialog.
 */
public final class ClientActivity extends Activity {
    private static final int REQUEST_CODE = 41;
    private TextView status;
    private boolean requestSent;

    private final Shizuku.OnBinderReceivedListener binderReceived = this::checkOrRequest;
    private final Shizuku.OnRequestPermissionResultListener permissionResult = (code, result) -> {
        if (code == REQUEST_CODE) {
            show(result == PackageManager.PERMISSION_GRANTED ? "GRANTED" : "DENIED");
        }
    };

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        status = new TextView(this);
        status.setTextSize(24);
        setContentView(status);
        show("WAITING_FOR_BINDER");
        Shizuku.addRequestPermissionResultListener(permissionResult);
        Shizuku.addBinderReceivedListenerSticky(binderReceived);
    }

    private void checkOrRequest() {
        try {
            if (Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED) {
                show("GRANTED api=" + Shizuku.getVersion() + " uid=" + Shizuku.getUid());
            } else if ("request".equals(getIntent().getStringExtra("mode"))) {
                if (!requestSent) {
                    requestSent = true;
                    show("REQUESTING");
                    Shizuku.requestPermission(REQUEST_CODE);
                }
            } else {
                show("DENIED");
            }
        } catch (RuntimeException failure) {
            show("ERROR");
            Log.e("UpgradeClient", "Permission check failed", failure);
        }
    }

    private void show(String text) {
        status.setText(text);
        Log.i("UpgradeClient", text);
    }

    @Override
    public void onDestroy() {
        Shizuku.removeBinderReceivedListener(binderReceived);
        Shizuku.removeRequestPermissionResultListener(permissionResult);
        super.onDestroy();
    }
}
