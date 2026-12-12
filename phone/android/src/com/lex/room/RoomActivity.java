package com.lex.room;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.ShortcutInfo;
import android.content.pm.ShortcutManager;
import android.graphics.drawable.Icon;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebResourceError;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.TextView;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.Collections;
import org.json.JSONObject;

public final class RoomActivity extends Activity {
    private WebView web;
    private String endpoint;
    private String token;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.rgb(30, 34, 43));
        getWindow().setNavigationBarColor(Color.rgb(30, 34, 43));
        try {
            JSONObject config = new JSONObject(new String(Files.readAllBytes(new File(getFilesDir(), "room.json").toPath()), StandardCharsets.UTF_8));
            endpoint = config.getString("endpoint");
            token = config.getString("token");
            Uri uri = Uri.parse(endpoint);
            if (!"http".equals(uri.getScheme()) || uri.getHost() == null || !tailnetAddress(uri.getHost()) || uri.getPort() < 1) {
                throw new IllegalArgumentException("The room address must be its configured tailnet endpoint.");
            }
            web = new WebView(this);
            web.setBackgroundColor(Color.rgb(23, 26, 32));
            WebSettings settings = web.getSettings();
            settings.setJavaScriptEnabled(true);
            settings.setDomStorageEnabled(true);
            settings.setAllowFileAccess(false);
            settings.setAllowContentAccess(false);
            settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
            settings.setSafeBrowsingEnabled(true);
            CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
            WebView.setWebContentsDebuggingEnabled(config.optBoolean("debug", false));
            web.setWebViewClient(new WebViewClient() {
                @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                    if (request.isForMainFrame()) {
                        TextView retry = new TextView(RoomActivity.this);
                        retry.setPadding(32, 64, 32, 32);
                        retry.setTextColor(Color.WHITE);
                        retry.setText("Room is offline. Check Tailscale, then tap here to reconnect.");
                        retry.setOnClickListener(v -> { setContentView(web); loadRoom(); });
                        setContentView(retry);
                    }
                }
                @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                    Uri next = request.getUrl();
                    return !uri.getScheme().equals(next.getScheme()) || !uri.getHost().equals(next.getHost()) || uri.getPort() != next.getPort();
                }
            });
            setContentView(web);
            loadRoom();
            if (getIntent().getBooleanExtra("room_pin", false)) web.post(() -> pinHome());
        } catch (Exception error) {
            TextView message = new TextView(this);
            message.setPadding(32, 64, 32, 32);
            message.setTextColor(Color.WHITE);
            message.setText("Room needs its private connection settings. Run phone/install.py from the Mac.");
            setContentView(message);
        }
    }

    private void pinHome() {
        ShortcutManager manager = getSystemService(ShortcutManager.class);
        if (manager == null || !manager.isRequestPinShortcutSupported()) return;
        for (ShortcutInfo shortcut : manager.getPinnedShortcuts()) {
            if ("room".equals(shortcut.getId())) return;
        }
        int icon = getResources().getIdentifier("icon", "drawable", getPackageName());
        ShortcutInfo shortcut = new ShortcutInfo.Builder(this, "room")
            .setShortLabel("Room")
            .setIcon(Icon.createWithResource(this, icon))
            .setIntent(new Intent(Intent.ACTION_VIEW).setClass(this, RoomActivity.class))
            .build();
        manager.requestPinShortcut(shortcut, null);
    }

    private boolean tailnetAddress(String host) {
        String[] parts = host.split("\\.");
        if (parts.length != 4) return false;
        try {
            int[] octets = new int[4];
            for (int i = 0; i < 4; i++) {
                octets[i] = Integer.parseInt(parts[i]);
                if (octets[i] < 0 || octets[i] > 255) return false;
            }
            return octets[0] == 100 && octets[1] >= 64 && octets[1] <= 127;
        } catch (NumberFormatException error) { return false; }
    }

    private void loadRoom() { web.loadUrl(endpoint + "/", Collections.singletonMap("Authorization", "Bearer " + token)); }

    @Override protected void onPause() { if (web != null) web.onPause(); super.onPause(); }
    @Override protected void onResume() { super.onResume(); if (web != null) web.onResume(); }
    @Override protected void onDestroy() { if (web != null) web.destroy(); super.onDestroy(); }
    @Override public void onBackPressed() {
        if (web != null) web.evaluateJavascript("(()=>{const d=document.querySelector('dialog[open]'); if(d){d.close();return true;} return false;})()", result -> { if (!"true".equals(result)) finish(); });
        else super.onBackPressed();
    }
}
