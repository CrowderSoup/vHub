package com.crowdersoup.vhub;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * The kitchen screen: the hub in a full-screen WebView that never sleeps.
 *
 * Everything on screen is served by vHub, so this stays small. Cookies
 * persist (the hub's sign-in, later the paired device's token). If the hub
 * can't be reached, it shows a short notice and tries again every 15 s.
 *
 * Pages on the hub can set the backlight through window.vHubShell (the idle
 * screen dims it at night; any other hub page puts it back).
 */
public class HubActivity extends Activity {
    private static final long RETRY_MS = 15_000;
    private static final String OFFLINE_HTML =
        "<html><body style=\"margin:0;height:100vh;display:grid;place-content:center;"
            + "background:#11161D;color:#93A0AE;font:600 28px system-ui;text-align:center\">"
            + "<div>Can't reach vHub.<br><span style=\"font-size:20px\">Trying again…</span></div>"
            + "</body></html>";

    /** Hosts a URL handed to the shell may open (adb shell am start -d ...). */
    private static final String[] OPENABLE_HOSTS = {"hub.crowdersoup.com", "id.crowdersoup.com"};

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WebView web;
    private boolean offline;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        web = new WebView(this);
        web.setBackgroundColor(0xFF11161D);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setUserAgentString(settings.getUserAgentString() + " vHubShell/" + BuildConfig.VERSION_NAME);
        web.addJavascriptInterface(new Shell(), "vHubShell");
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return false; // Pocket ID's sign-in pages open here too.
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showOffline();
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                CookieManager.getInstance().flush();
            }
        });
        setContentView(web);

        if (state == null) {
            web.loadUrl(openableUrl(getIntent()) != null ? openableUrl(getIntent()) : BuildConfig.HUB_URL);
        } else {
            web.restoreState(state);
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String url = openableUrl(intent);
        if (url != null) web.loadUrl(url);
    }

    /**
     * A URL to open from the intent, for setting the screen up over ADB (e.g. a
     * Pocket ID one-time sign-in link), or null. Only https on our own hosts.
     */
    private static String openableUrl(Intent intent) {
        Uri uri = intent == null ? null : intent.getData();
        if (uri == null || !"https".equals(uri.getScheme())) return null;
        for (String host : OPENABLE_HOSTS) {
            if (host.equals(uri.getHost())) return uri.toString();
        }
        return null;
    }

    /** What hub pages can ask of the shell. Calls come in on a binder thread. */
    private class Shell {
        /**
         * The backlight for this window: 0..1, or below 0 for the system
         * setting. Only for pages on the hub itself.
         */
        @JavascriptInterface
        public void setBrightness(float level) {
            handler.post(() -> {
                Uri page = Uri.parse(String.valueOf(web.getUrl()));
                if (!"https".equals(page.getScheme()) || !Uri.parse(BuildConfig.HUB_URL).getHost().equals(page.getHost())) {
                    return;
                }
                WindowManager.LayoutParams attrs = getWindow().getAttributes();
                attrs.screenBrightness = level < 0
                    ? WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
                    : Math.max(0.01f, Math.min(1f, level));
                getWindow().setAttributes(attrs);
            });
        }

        @JavascriptInterface
        public String version() {
            return BuildConfig.VERSION_NAME;
        }
    }

    private void showOffline() {
        if (offline) return;
        offline = true;
        web.loadDataWithBaseURL(null, OFFLINE_HTML, "text/html", "utf-8", null);
        handler.postDelayed(() -> {
            offline = false;
            web.loadUrl(BuildConfig.HUB_URL);
        }, RETRY_MS);
    }

    @Override
    protected void onResume() {
        super.onResume();
        hideSystemBars();
        web.onResume();
    }

    @Override
    protected void onPause() {
        CookieManager.getInstance().flush();
        web.onPause();
        super.onPause();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideSystemBars();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    public void onBackPressed() {
        // Back goes back within the hub; there's nothing behind the home screen.
        if (web.canGoBack()) web.goBack();
    }

    @SuppressWarnings("deprecation")
    private void hideSystemBars() {
        getWindow().getDecorView().setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
    }
}
