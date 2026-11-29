package org.example.profilecanary;

import android.app.Activity;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.util.Log;
import android.widget.TextView;

import rikka.shizuku.Shizuku;

public final class ClientActivity extends Activity {
    private static final int REQUEST_CODE = 37;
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
                show("GRANTED");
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
            Log.e("ProfileCanary", "Permission check failed", failure);
        }
    }

    private void show(String text) {
        status.setText(text);
        Log.i("ProfileCanary", getPackageName() + " " + text);
    }

    @Override
    public void onDestroy() {
        Shizuku.removeBinderReceivedListener(binderReceived);
        Shizuku.removeRequestPermissionResultListener(permissionResult);
        super.onDestroy();
    }
}
