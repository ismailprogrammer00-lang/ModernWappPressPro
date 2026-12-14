package com.wapppress.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity {

    private static final String CHANNEL_ID = "wapppress_updates";
    private static final int FILE_CHOOSER_REQUEST_CODE = 1001;
    private static final int NOTIFICATION_PERMISSION_CODE = 1002;

    private WebView webView;
    private ProgressBar progressBar;
    private FrameLayout splashOverlay;
    private LinearLayout errorLayout;
    private LinearLayout bottomNavBar;
    private ValueCallback<Uri[]> fileUploadCallback;

    private final List<TextView> tabLabelViews = new ArrayList<>();
    private final List<String> tabPaths = new ArrayList<>();
    private int activeTabIndex = 0;
    private float pullStartY = -1f;
    private int primaryColor;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        primaryColor = parseColorSafe(AppConfig.THEME_COLOR, Color.parseColor("#2563EB"));
        int splashColor = parseColorSafe(AppConfig.SPLASH_COLOR, Color.parseColor("#0F172A"));

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            getWindow().setStatusBarColor(primaryColor);
        }

        webView = findViewById(R.id.webView);
        progressBar = findViewById(R.id.progressBar);
        splashOverlay = findViewById(R.id.splashOverlay);
        errorLayout = findViewById(R.id.errorLayout);
        bottomNavBar = findViewById(R.id.bottomNavBar);
        TextView splashTitle = findViewById(R.id.splashTitle);
        Button retryButton = findViewById(R.id.retryButton);

        splashOverlay.setBackgroundColor(splashColor);
        splashTitle.setText(AppConfig.APP_NAME);

        retryButton.setBackgroundColor(primaryColor);
        retryButton.setOnClickListener(v -> {
            errorLayout.setVisibility(View.GONE);
            webView.reload();
        });

        configureWebView();
        configureBottomNav();
        setupNotificationChannel();

        String initialUrl = resolveLaunchUrl(getIntent());
        webView.loadUrl(initialUrl);

        new Handler(Looper.getMainLooper()).postDelayed(this::hideSplash, 2600);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (AppConfig.ENABLE_DEEP_LINKING) {
            String target = resolveLaunchUrl(intent);
            if (target != null && !target.isEmpty()) {
                webView.loadUrl(target);
            }
        }
    }

    @SuppressLint({"SetJavaScriptEnabled", "ClickableViewAccessibility"})
    private void configureWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setBuiltInZoomControls(false);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setUserAgentString(settings.getUserAgentString() + " WappPressAndroid/1.0");

        if (AppConfig.ENABLE_WOO_PERSISTENCE) {
            CookieManager cookieManager = CookieManager.getInstance();
            cookieManager.setAcceptCookie(true);
            cookieManager.setAcceptThirdPartyCookies(webView, true);
        }

        webView.addJavascriptInterface(new NativeBridge(), "WappPressNative");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String scheme = uri.getScheme() != null ? uri.getScheme().toLowerCase() : "";
                if ("http".equals(scheme) || "https".equals(scheme)) {
                    return false;
                }
                try {
                    Intent external = new Intent(Intent.ACTION_VIEW, uri);
                    startActivity(external);
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                errorLayout.setVisibility(View.GONE);
                progressBar.setVisibility(View.VISIBLE);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progressBar.setVisibility(View.GONE);
                hideSplash();
                if (AppConfig.ENABLE_WOO_PERSISTENCE) {
                    CookieManager.getInstance().flush();
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    progressBar.setVisibility(View.GONE);
                    hideSplash();
                    errorLayout.setVisibility(View.VISIBLE);
                }
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progressBar.setProgress(newProgress);
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> filePathCallback, FileChooserParams fileChooserParams) {
                if (fileUploadCallback != null) {
                    fileUploadCallback.onReceiveValue(null);
                }
                fileUploadCallback = filePathCallback;
                Intent intent = fileChooserParams.createIntent();
                try {
                    startActivityForResult(intent, FILE_CHOOSER_REQUEST_CODE);
                } catch (Exception e) {
                    fileUploadCallback = null;
                    return false;
                }
                return true;
            }
        });

        if (AppConfig.ENABLE_PULL_TO_REFRESH) {
            webView.setOnTouchListener((v, event) -> {
                switch (event.getAction()) {
                    case MotionEvent.ACTION_DOWN:
                        pullStartY = webView.getScrollY() == 0 ? event.getY() : -1f;
                        break;
                    case MotionEvent.ACTION_UP:
                        if (pullStartY >= 0 && webView.getScrollY() == 0 && (event.getY() - pullStartY) > 220f) {
                            Toast.makeText(MainActivity.this, "Refreshing...", Toast.LENGTH_SHORT).show();
                            webView.reload();
                        }
                        pullStartY = -1f;
                        break;
                    default:
                        break;
                }
                return false;
            });
        }
    }

    private void configureBottomNav() {
        if (!AppConfig.ENABLE_BOTTOM_NAV) {
            bottomNavBar.setVisibility(View.GONE);
            return;
        }
        try {
            JSONArray tabs = new JSONArray(AppConfig.TABS_JSON);
            if (tabs.length() == 0) {
                bottomNavBar.setVisibility(View.GONE);
                return;
            }
            bottomNavBar.removeAllViews();
            tabLabelViews.clear();
            tabPaths.clear();

            for (int i = 0; i < tabs.length(); i++) {
                JSONObject item = tabs.getJSONObject(i);
                String label = item.optString("label", "Tab");
                String path = item.optString("path", "/");
                final int tabIndex = i;

                LinearLayout tabBtn = new LinearLayout(this);
                tabBtn.setOrientation(LinearLayout.VERTICAL);
                tabBtn.setGravity(Gravity.CENTER);
                LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
                tabBtn.setLayoutParams(params);

                TextView titleView = new TextView(this);
                titleView.setText(label);
                titleView.setTextSize(13f);
                titleView.setGravity(Gravity.CENTER);
                titleView.setSingleLine(true);

                tabBtn.addView(titleView);
                tabLabelViews.add(titleView);
                tabPaths.add(path);

                tabBtn.setOnClickListener(v -> navigateToTab(tabIndex));
                bottomNavBar.addView(tabBtn);
            }
            updateTabSelection(0);
        } catch (Exception e) {
            bottomNavBar.setVisibility(View.GONE);
        }
    }

    private void navigateToTab(int index) {
        if (index < 0 || index >= tabPaths.size()) {
            return;
        }
        updateTabSelection(index);
        String base = AppConfig.SITE_URL.endsWith("/")
                ? AppConfig.SITE_URL.substring(0, AppConfig.SITE_URL.length() - 1)
                : AppConfig.SITE_URL;
        String path = tabPaths.get(index);
        if (!path.startsWith("/")) {
            path = "/" + path;
        }
        webView.loadUrl(base + path);
    }

    private void updateTabSelection(int index) {
        activeTabIndex = index;
        for (int i = 0; i < tabLabelViews.size(); i++) {
            TextView tv = tabLabelViews.get(i);
            if (i == activeTabIndex) {
                tv.setTextColor(primaryColor);
                tv.setTypeface(null, Typeface.BOLD);
            } else {
                tv.setTextColor(Color.parseColor("#64748B"));
                tv.setTypeface(null, Typeface.NORMAL);
            }
        }
    }

    private String resolveLaunchUrl(Intent intent) {
        if (AppConfig.ENABLE_DEEP_LINKING && intent != null && intent.getData() != null) {
            Uri data = intent.getData();
            if ("http".equalsIgnoreCase(data.getScheme()) || "https".equalsIgnoreCase(data.getScheme())) {
                return data.toString();
            }
            String path = data.getPath();
            if (path != null && !path.isEmpty()) {
                String base = AppConfig.SITE_URL.endsWith("/")
                        ? AppConfig.SITE_URL.substring(0, AppConfig.SITE_URL.length() - 1)
                        : AppConfig.SITE_URL;
                return base + (path.startsWith("/") ? path : "/" + path);
            }
        }
        return AppConfig.SITE_URL;
    }

    private void hideSplash() {
        if (splashOverlay.getVisibility() == View.VISIBLE) {
            splashOverlay.animate().alpha(0f).setDuration(220).withEndAction(() -> splashOverlay.setVisibility(View.GONE)).start();
        }
    }

    private void setupNotificationChannel() {
        if (!AppConfig.ENABLE_PUSH_NOTIFICATIONS) {
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    AppConfig.APP_NAME + " Updates",
                    NotificationManager.IMPORTANCE_DEFAULT
            );
            NotificationManager manager = getSystemService(NotificationManager.class);
            if (manager != null) {
                manager.createNotificationChannel(channel);
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTIFICATION_PERMISSION_CODE);
            }
        }
    }

    private int parseColorSafe(String hex, int fallback) {
        try {
            return Color.parseColor(hex);
        } catch (Exception e) {
            return fallback;
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == FILE_CHOOSER_REQUEST_CODE && fileUploadCallback != null) {
            Uri[] results = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
            fileUploadCallback.onReceiveValue(results);
            fileUploadCallback = null;
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    public void onBackPressed() {
        if (webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    private class NativeBridge {
        @JavascriptInterface
        public void sharePage(String title, String url) {
            Intent share = new Intent(Intent.ACTION_SEND);
            share.setType("text/plain");
            share.putExtra(Intent.EXTRA_SUBJECT, title);
            share.putExtra(Intent.EXTRA_TEXT, url);
            startActivity(Intent.createChooser(share, "Share via"));
        }

        @JavascriptInterface
        public void showToast(String message) {
            runOnUiThread(() -> Toast.makeText(MainActivity.this, message, Toast.LENGTH_SHORT).show());
        }
    }
}
