import base64
import io
import json
import os
import re
import shutil
import struct
import subprocess
import time
import urllib.parse
import zipfile
import zlib

try:
    from PIL import Image, ImageDraw
    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False


ANDROID_HOME = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or "/opt/android-sdk"
BUILD_TOOLS_DIR = os.path.join(ANDROID_HOME, "build-tools", "34.0.0")
ANDROID_JAR = os.path.join(ANDROID_HOME, "platforms", "android-34", "android.jar")
KEYSTORE_DIR = os.path.abspath(os.environ.get("WAPPPRESS_KEYSTORE_DIR", "./keystore"))
KEYSTORE_PATH = os.path.join(KEYSTORE_DIR, "wapppress_release.jks")
KEY_ALIAS = "wapppress"
KEY_PASS = "wapppress123"


def find_tool(name):
    candidates = [
        os.path.join(BUILD_TOOLS_DIR, name),
        shutil.which(name) or "",
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def inspect_toolchain():
    tools = {
        "aapt2": find_tool("aapt2"),
        "javac": shutil.which("javac"),
        "d8": find_tool("d8"),
        "zipalign": find_tool("zipalign"),
        "apksigner": find_tool("apksigner"),
        "keytool": shutil.which("keytool"),
        "androidJar": ANDROID_JAR if os.path.isfile(ANDROID_JAR) else None,
    }
    ready = all(tools.values())
    return ready, tools


def _xml_escape(text):
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _normalize_hex(hex_color, fallback="#1D4ED8"):
    if not isinstance(hex_color, str):
        return fallback
    cleaned = hex_color.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", cleaned):
        return cleaned.upper()
    return fallback


def _hex_to_rgb(hex_color):
    c = _normalize_hex(hex_color).lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _make_minimal_png(width, height, rgb):
    """Pure-Python fallback PNG generator when Pillow is unavailable."""
    r, g, b = rgb
    raw_row = b"\x00" + bytes([r, g, b, 255]) * width
    raw_data = raw_row * height

    def chunk(chunk_type, data):
        c = chunk_type + data
        return struct.pack("!I", len(data)) + c + struct.pack("!I", zlib.crc32(c) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw_data, 6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _decode_base64_image(data_uri):
    if not data_uri or not isinstance(data_uri, str):
        return None
    if "," in data_uri and data_uri.startswith("data:"):
        data_uri = data_uri.split(",", 1)[1]
    try:
        return base64.b64decode(data_uri)
    except Exception:
        return None


def _write_icon_assets(res_dir, icon_b64, primary_hex):
    densities = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    raw_bytes = _decode_base64_image(icon_b64)
    rgb = _hex_to_rgb(primary_hex)

    source_img = None
    if HAS_PILLOW:
        if raw_bytes:
            try:
                source_img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
            except Exception:
                source_img = None
        if source_img is None:
            source_img = Image.new("RGBA", (512, 512), rgb + (255,))
            draw = ImageDraw.Draw(source_img)
            draw.rounded_rectangle([56, 56, 456, 456], radius=96, fill=(255, 255, 255, 38))
            draw.rounded_rectangle([140, 140, 372, 372], radius=48, fill=(255, 255, 255, 235))
            draw.rounded_rectangle([200, 200, 312, 312], radius=24, fill=rgb + (255,))

    for folder, size in densities.items():
        out_dir = os.path.join(res_dir, folder)
        os.makedirs(out_dir, exist_ok=True)
        out_file = os.path.join(out_dir, "ic_launcher.png")
        if HAS_PILLOW and source_img is not None:
            resized = source_img.resize((size, size), Image.Resampling.LANCZOS)
            resized.save(out_file, format="PNG")
        else:
            with open(out_file, "wb") as f:
                f.write(_make_minimal_png(size, size, rgb))


def _write_splash_asset(res_dir, splash_b64, primary_hex):
    drawable_dir = os.path.join(res_dir, "drawable")
    os.makedirs(drawable_dir, exist_ok=True)
    out_file = os.path.join(drawable_dir, "splash_logo.png")
    raw_bytes = _decode_base64_image(splash_b64)
    rgb = _hex_to_rgb(primary_hex)

    if HAS_PILLOW:
        img = None
        if raw_bytes:
            try:
                img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
                img.thumbnail((720, 1280), Image.Resampling.LANCZOS)
            except Exception:
                img = None
        if img is None:
            img = Image.new("RGBA", (420, 420), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle([30, 30, 390, 390], radius=84, fill=(255, 255, 255, 240))
            draw.rounded_rectangle([115, 115, 305, 305], radius=40, fill=rgb + (255,))
        img.save(out_file, format="PNG")
    else:
        with open(out_file, "wb") as f:
            f.write(_make_minimal_png(256, 256, (255, 255, 255)))


def _ensure_keystore(log_fn):
    os.makedirs(KEYSTORE_DIR, exist_ok=True)
    if os.path.isfile(KEYSTORE_PATH):
        return KEYSTORE_PATH
    keytool = shutil.which("keytool")
    if not keytool:
        raise RuntimeError("keytool binary not found in PATH")
    log_fn("Generating persistent RSA-2048 APK signing keystore...")
    cmd = [
        keytool,
        "-genkeypair",
        "-v",
        "-keystore", KEYSTORE_PATH,
        "-storetype", "PKCS12",
        "-alias", KEY_ALIAS,
        "-keyalg", "RSA",
        "-keysize", "2048",
        "-validity", "10000",
        "-storepass", KEY_PASS,
        "-keypass", KEY_PASS,
        "-dname", "CN=WappPress Builder, OU=Android, O=ModernWappPressPro, L=Cloud, ST=App, C=US",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"keytool failed: {proc.stderr or proc.stdout}")
    return KEYSTORE_PATH


def _generate_manifest(package_id, site_url, enable_deep_links, enable_push):
    parsed = urllib.parse.urlparse(site_url)
    host = parsed.netloc.split(":")[0] if parsed.netloc else ""
    push_perm = '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />' if enable_push else ""

    deep_link_filter = ""
    if enable_deep_links and host:
        deep_link_filter = f"""
            <intent-filter android:autoVerify="true">
                <action android:name="android.intent.action.VIEW" />
                <category android:name="android.intent.category.DEFAULT" />
                <category android:name="android.intent.category.BROWSABLE" />
                <data android:scheme="https" android:host="{_xml_escape(host)}" />
                <data android:scheme="http" android:host="{_xml_escape(host)}" />
            </intent-filter>"""

    return f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{_xml_escape(package_id)}">

    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
    {push_perm}

    <application
        android:allowBackup="true"
        android:icon="@mipmap/ic_launcher"
        android:label="@string/app_name"
        android:supportsRtl="true"
        android:theme="@style/AppTheme"
        android:usesCleartextTraffic="true">

        <activity
            android:name=".SplashActivity"
            android:exported="true"
            android:theme="@style/SplashTheme">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>

        <activity
            android:name=".MainActivity"
            android:configChanges="orientation|screenSize|keyboardHidden"
            android:exported="true"
            android:launchMode="singleTop">{deep_link_filter}
        </activity>
    </application>
</manifest>
"""


def _generate_resources(res_dir, app_name, primary_hex, accent_hex):
    values_dir = os.path.join(res_dir, "values")
    os.makedirs(values_dir, exist_ok=True)

    with open(os.path.join(values_dir, "strings.xml"), "w", encoding="utf-8") as f:
        f.write(
            f"""<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">{_xml_escape(app_name)}</string>
</resources>
"""
        )

    with open(os.path.join(values_dir, "colors.xml"), "w", encoding="utf-8") as f:
        f.write(
            f"""<?xml version="1.0" encoding="utf-8"?>
<resources>
    <color name="colorPrimary">{primary_hex}</color>
    <color name="colorAccent">{accent_hex}</color>
</resources>
"""
        )

    with open(os.path.join(values_dir, "styles.xml"), "w", encoding="utf-8") as f:
        f.write(
            """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <style name="AppTheme" parent="android:Theme.Material.Light.NoActionBar">
        <item name="android:statusBarColor">@color/colorPrimary</item>
        <item name="android:colorPrimary">@color/colorPrimary</item>
        <item name="android:colorAccent">@color/colorAccent</item>
    </style>

    <style name="SplashTheme" parent="android:Theme.Material.Light.NoActionBar">
        <item name="android:windowBackground">@color/colorPrimary</item>
        <item name="android:statusBarColor">@color/colorPrimary</item>
    </style>
</resources>
"""
        )


def _generate_java_sources(java_pkg_dir, package_id):
    os.makedirs(java_pkg_dir, exist_ok=True)

    splash_java = f"""package {package_id};

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.TypedValue;
import android.view.Gravity;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;

public class SplashActivity extends Activity {{
    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);

        String appName = getString(R.string.app_name);
        int primaryColor = Color.parseColor("#1D4ED8");

        try {{
            InputStream is = getAssets().open("wapp_config.json");
            byte[] buffer = new byte[is.available()];
            int read = is.read(buffer);
            is.close();
            if (read > 0) {{
                JSONObject cfg = new JSONObject(new String(buffer, 0, read, StandardCharsets.UTF_8));
                if (cfg.has("primaryColor")) {{
                    primaryColor = Color.parseColor(cfg.getString("primaryColor"));
                }}
                if (cfg.has("appName")) {{
                    appName = cfg.getString("appName");
                }}
            }}
        }} catch (Exception ignored) {{}}

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER);
        root.setBackgroundColor(primaryColor);

        ImageView logo = new ImageView(this);
        logo.setImageResource(R.drawable.splash_logo);
        int logoSize = (int) TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, 128, getResources().getDisplayMetrics());
        LinearLayout.LayoutParams logoParams = new LinearLayout.LayoutParams(logoSize, logoSize);
        logo.setLayoutParams(logoParams);
        root.addView(logo);

        TextView title = new TextView(this);
        title.setText(appName);
        title.setTextColor(Color.WHITE);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 22);
        title.setPadding(32, 28, 32, 0);
        title.setGravity(Gravity.CENTER);
        root.addView(title);

        setContentView(root);

        new Handler(Looper.getMainLooper()).postDelayed(new Runnable() {{
            @Override
            public void run() {{
                Intent intent = new Intent(SplashActivity.this, MainActivity.class);
                startActivity(intent);
                finish();
            }}
        }}, 1100);
    }}
}}
"""

    main_java = f"""package {package_id};

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.webkit.CookieManager;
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

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity {{
    private static final int FILE_CHOOSER_CODE = 2001;

    private WebView webView;
    private ProgressBar progressBar;
    private LinearLayout errorOverlay;
    private LinearLayout bottomNavLayout;
    private ValueCallback<Uri[]> filePathCallback;

    private String baseUrl = "https://wordpress.org";
    private int primaryColor = Color.parseColor("#1D4ED8");
    private int accentColor = Color.parseColor("#0F172A");
    private boolean enablePullToRefresh = true;
    private boolean enableBottomNav = true;
    private boolean hideHeaderFooter = false;
    private boolean woocommerceMode = true;
    private boolean enablePush = true;
    private String customUserAgent = "";

    private final List<TextView> tabViews = new ArrayList<>();
    private final List<String> tabUrls = new ArrayList<>();
    private float pullStartY = -1f;

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        loadConfig();

        if (enablePush && Build.VERSION.SDK_INT >= 33) {{
            requestPermissions(new String[]{{"android.permission.POST_NOTIFICATIONS"}}, 101);
        }}

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.WHITE);

        progressBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progressBar.setMax(100);
        progressBar.setVisibility(View.GONE);
        int barHeight = dp(3);
        root.addView(progressBar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, barHeight));

        FrameLayout webContainer = new FrameLayout(this);
        LinearLayout.LayoutParams webParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        root.addView(webContainer, webParams);

        webView = new WebView(this);
        configureWebView();
        webContainer.addView(webView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        errorOverlay = createOfflineOverlay();
        errorOverlay.setVisibility(View.GONE);
        webContainer.addView(errorOverlay, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));

        if (enableBottomNav && !tabUrls.isEmpty()) {{
            bottomNavLayout = createBottomNav();
            root.addView(bottomNavLayout, new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, dp(58)));
        }}

        setContentView(root);

        String launchUrl = resolveIntentUrl(getIntent());
        webView.loadUrl(launchUrl);
    }}

    @Override
    protected void onNewIntent(Intent intent) {{
        super.onNewIntent(intent);
        String nextUrl = resolveIntentUrl(intent);
        if (nextUrl != null && !nextUrl.isEmpty()) {{
            webView.loadUrl(nextUrl);
        }}
    }}

    private String resolveIntentUrl(Intent intent) {{
        if (intent != null && Intent.ACTION_VIEW.equals(intent.getAction()) && intent.getData() != null) {{
            return intent.getData().toString();
        }}
        return baseUrl;
    }}

    private void loadConfig() {{
        try {{
            InputStream is = getAssets().open("wapp_config.json");
            byte[] buffer = new byte[is.available()];
            int read = is.read(buffer);
            is.close();
            if (read <= 0) return;

            JSONObject cfg = new JSONObject(new String(buffer, 0, read, StandardCharsets.UTF_8));
            baseUrl = cfg.optString("siteUrl", baseUrl);
            primaryColor = safeColor(cfg.optString("primaryColor", "#1D4ED8"), primaryColor);
            accentColor = safeColor(cfg.optString("accentColor", "#0F172A"), accentColor);
            enablePullToRefresh = cfg.optBoolean("enablePullToRefresh", true);
            enableBottomNav = cfg.optBoolean("enableBottomNav", true);
            hideHeaderFooter = cfg.optBoolean("hideHeaderFooter", false);
            woocommerceMode = cfg.optBoolean("woocommerceMode", true);
            enablePush = cfg.optBoolean("enablePush", true);
            customUserAgent = cfg.optString("customUserAgent", "");

            JSONArray tabs = cfg.optJSONArray("bottomNavTabs");
            if (tabs != null) {{
                for (int i = 0; i < tabs.length(); i++) {{
                    JSONObject item = tabs.getJSONObject(i);
                    String label = item.optString("label", "Tab");
                    String route = item.optString("route", "/");
                    String target = route.startsWith("http") ? route : joinUrl(baseUrl, route);
                    tabUrls.add(target);
                    tabViews.add(createTabLabel(label, i));
                }}
            }}
        }} catch (Exception ignored) {{}}
    }}

    private String joinUrl(String root, String route) {{
        String cleanRoot = root.endsWith("/") ? root.substring(0, root.length() - 1) : root;
        String cleanRoute = route.startsWith("/") ? route : "/" + route;
        return cleanRoot + cleanRoute;
    }}

    private int safeColor(String hex, int fallback) {{
        try {{
            return Color.parseColor(hex);
        }} catch (Exception e) {{
            return fallback;
        }}
    }}

    private void configureWebView() {{
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        if (customUserAgent != null && !customUserAgent.trim().isEmpty()) {{
            settings.setUserAgentString(customUserAgent.trim());
        }} else {{
            settings.setUserAgentString(settings.getUserAgentString() + " WappPressAndroid/1.0");
        }}

        CookieManager cookieManager = CookieManager.getInstance();
        cookieManager.setAcceptCookie(true);
        cookieManager.setAcceptThirdPartyCookies(webView, woocommerceMode);

        webView.setWebViewClient(new WebViewClient() {{
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {{
                String url = request.getUrl().toString();
                if (url.startsWith("http://") || url.startsWith("https://")) {{
                    return false;
                }}
                try {{
                    Intent external = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    startActivity(external);
                }} catch (Exception ignored) {{}}
                return true;
            }}

            @Override
            public void onPageFinished(WebView view, String url) {{
                errorOverlay.setVisibility(View.GONE);
                if (hideHeaderFooter) {{
                    String css = "header, .site-header, #masthead, footer, .site-footer, #colophon {{ display: none !important; }}";
                    String js = "var s=document.createElement('style');s.innerHTML='" + css + "';document.head.appendChild(s);";
                    view.evaluateJavascript(js, null);
                }}
                CookieManager.getInstance().flush();
            }}

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {{
                if (request.isForMainFrame()) {{
                    errorOverlay.setVisibility(View.VISIBLE);
                }}
            }}
        }});

        webView.setWebChromeClient(new WebChromeClient() {{
            @Override
            public void onProgressChanged(WebView view, int newProgress) {{
                if (newProgress < 100) {{
                    progressBar.setVisibility(View.VISIBLE);
                    progressBar.setProgress(newProgress);
                }} else {{
                    progressBar.setVisibility(View.GONE);
                }}
            }}

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {{
                if (filePathCallback != null) {{
                    filePathCallback.onReceiveValue(null);
                }}
                filePathCallback = callback;
                try {{
                    startActivityForResult(params.createIntent(), FILE_CHOOSER_CODE);
                }} catch (Exception e) {{
                    filePathCallback = null;
                    return false;
                }}
                return true;
            }}
        }});

        if (enablePullToRefresh) {{
            webView.setOnTouchListener(new View.OnTouchListener() {{
                @Override
                public boolean onTouch(View v, MotionEvent event) {{
                    if (event.getAction() == MotionEvent.ACTION_DOWN && webView.getScrollY() == 0) {{
                        pullStartY = event.getY();
                    }} else if (event.getAction() == MotionEvent.ACTION_UP && pullStartY >= 0) {{
                        float delta = event.getY() - pullStartY;
                        pullStartY = -1f;
                        if (delta > dp(120) && webView.getScrollY() == 0) {{
                            webView.reload();
                        }}
                    }}
                    return false;
                }}
            }});
        }}
    }}

    private TextView createTabLabel(String label, final int index) {{
        TextView tv = new TextView(this);
        tv.setText(label);
        tv.setGravity(Gravity.CENTER);
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        tv.setSingleLine(true);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setTextColor(index == 0 ? primaryColor : Color.parseColor("#64748B"));
        tv.setOnClickListener(new View.OnClickListener() {{
            @Override
            public void onClick(View v) {{
                selectTab(index);
            }}
        }});
        return tv;
    }}

    private void selectTab(int activeIndex) {{
        for (int i = 0; i < tabViews.size(); i++) {{
            tabViews.get(i).setTextColor(i == activeIndex ? primaryColor : Color.parseColor("#64748B"));
        }}
        if (activeIndex >= 0 && activeIndex < tabUrls.size()) {{
            webView.loadUrl(tabUrls.get(activeIndex));
        }}
    }}

    private LinearLayout createBottomNav() {{
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.VERTICAL);
        bar.setBackgroundColor(Color.WHITE);

        View divider = new View(this);
        divider.setBackgroundColor(Color.parseColor("#E2E8F0"));
        bar.addView(divider, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 1));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        for (TextView tv : tabViews) {{
            row.addView(tv, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.MATCH_PARENT, 1f));
        }}
        bar.addView(row, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.MATCH_PARENT));
        return bar;
    }}

    private LinearLayout createOfflineOverlay() {{
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(Color.WHITE);
        box.setPadding(dp(24), dp(24), dp(24), dp(24));

        TextView heading = new TextView(this);
        heading.setText("Connection Unavailable");
        heading.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        heading.setTypeface(Typeface.DEFAULT_BOLD);
        heading.setTextColor(accentColor);
        heading.setGravity(Gravity.CENTER);
        box.addView(heading);

        TextView body = new TextView(this);
        body.setText("Unable to reach the store right now. Check your internet connection and retry.");
        body.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        body.setTextColor(Color.parseColor("#64748B"));
        body.setGravity(Gravity.CENTER);
        body.setPadding(0, dp(10), 0, dp(20));
        box.addView(body);

        Button retryBtn = new Button(this);
        retryBtn.setText("Reload Page");
        retryBtn.setBackgroundColor(primaryColor);
        retryBtn.setTextColor(Color.WHITE);
        retryBtn.setOnClickListener(new View.OnClickListener() {{
            @Override
            public void onClick(View v) {{
                errorOverlay.setVisibility(View.GONE);
                webView.reload();
            }}
        }});
        box.addView(retryBtn);
        return box;
    }}

    private int dp(int value) {{
        return (int) TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, value, getResources().getDisplayMetrics());
    }}

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {{
        if (requestCode == FILE_CHOOSER_CODE && filePathCallback != null) {{
            Uri[] results = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
            filePathCallback.onReceiveValue(results);
            filePathCallback = null;
            return;
        }}
        super.onActivityResult(requestCode, resultCode, data);
    }}

    @Override
    public void onBackPressed() {{
        if (webView != null && webView.canGoBack()) {{
            webView.goBack();
        }} else {{
            super.onBackPressed();
        }}
    }}
}}
"""

    with open(os.path.join(java_pkg_dir, "SplashActivity.java"), "w", encoding="utf-8") as f:
        f.write(splash_java)

    with open(os.path.join(java_pkg_dir, "MainActivity.java"), "w", encoding="utf-8") as f:
        f.write(main_java)


def _run_cmd(cmd, log_fn, step_name, timeout=120):
    env = os.environ.copy()
    env["JAVA_TOOL_OPTIONS"] = "-Xmx256m"
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if proc.stdout.strip():
        log_fn(proc.stdout.strip())
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or "Unknown exit error"
        raise RuntimeError(f"{step_name} failed: {err}")


def build_apk(build_dir, config, update_progress):
    ready, tools = inspect_toolchain()
    if not ready:
        missing = [k for k, v in tools.items() if not v]
        raise RuntimeError(
            f"Android SDK toolchain incomplete on server. Missing: {', '.join(missing)}. "
            "Deploy using Backend/Dockerfile on Render.com to include Android SDK Build Tools."
        )

    app_name = (config.get("appName") or "WappPress Store").strip()
    package_id = (config.get("packageId") or "com.wapppress.store").strip().lower()
    site_url = (config.get("siteUrl") or "https://wordpress.org").strip()
    version_name = (config.get("versionName") or "1.0.0").strip()
    version_code = str(int(config.get("versionCode") or 1))
    primary_hex = _normalize_hex(config.get("primaryColor"), "#1D4ED8")
    accent_hex = _normalize_hex(config.get("accentColor"), "#0F172A")

    work_dir = os.path.join(build_dir, "project")
    res_dir = os.path.join(work_dir, "res")
    assets_dir = os.path.join(work_dir, "assets")
    src_dir = os.path.join(work_dir, "src")
    java_gen_dir = os.path.join(work_dir, "java_gen")
    classes_dir = os.path.join(work_dir, "classes")
    dex_dir = os.path.join(work_dir, "dex")

    for d in (res_dir, assets_dir, src_dir, java_gen_dir, classes_dir, dex_dir):
        os.makedirs(d, exist_ok=True)

    logs = []

    def log_fn(msg):
        timestamp = time.strftime("%H:%M:%S")
        logs.append(f"[{timestamp}] {msg}")
        update_progress(None, None, logs)

    # Step 1: Prepare manifest, resources, assets, Java sources
    update_progress(15, "Generating AndroidManifest, resources, and native Java sources", logs)
    log_fn(f"Configuring package {package_id} for {site_url}")

    manifest_path = os.path.join(work_dir, "AndroidManifest.xml")
    with open(manifest_path, "w", encoding="utf-8") as f:
        f.write(
            _generate_manifest(
                package_id,
                site_url,
                bool(config.get("enableDeepLinks", True)),
                bool(config.get("enablePush", True)),
            )
        )

    _generate_resources(res_dir, app_name, primary_hex, accent_hex)
    _write_icon_assets(res_dir, config.get("iconBase64"), primary_hex)
    _write_splash_asset(res_dir, config.get("splashBase64"), primary_hex)

    runtime_cfg = {
        "appName": app_name,
        "siteUrl": site_url,
        "primaryColor": primary_hex,
        "accentColor": accent_hex,
        "enablePullToRefresh": bool(config.get("enablePullToRefresh", True)),
        "enableBottomNav": bool(config.get("enableBottomNav", True)),
        "enablePush": bool(config.get("enablePush", True)),
        "hideHeaderFooter": bool(config.get("hideHeaderFooter", False)),
        "woocommerceMode": bool(config.get("woocommerceMode", True)),
        "customUserAgent": config.get("customUserAgent") or "",
        "bottomNavTabs": config.get("bottomNavTabs") or [
            {"label": "Home", "route": "/"},
            {"label": "Shop", "route": "/shop"},
            {"label": "Cart", "route": "/cart"},
            {"label": "Account", "route": "/my-account"},
        ],
    }
    with open(os.path.join(assets_dir, "wapp_config.json"), "w", encoding="utf-8") as f:
        json.dump(runtime_cfg, f, indent=2)

    pkg_rel_path = os.path.join(*package_id.split("."))
    _generate_java_sources(os.path.join(src_dir, pkg_rel_path), package_id)

    # Step 2: aapt2 compile & link
    update_progress(38, "Compiling Android resources (aapt2)", logs)
    compiled_res_zip = os.path.join(work_dir, "compiled_res.zip")
    _run_cmd([tools["aapt2"], "compile", "--dir", res_dir, "-o", compiled_res_zip], log_fn, "aapt2 compile")

    unsigned_unaligned = os.path.join(work_dir, "unsigned_unaligned.apk")
    _run_cmd(
        [
            tools["aapt2"],
            "link",
            "-o", unsigned_unaligned,
            "-I", tools["androidJar"],
            "--manifest", manifest_path,
            "-A", assets_dir,
            "--min-sdk-version", "24",
            "--target-sdk-version", "34",
            "--version-code", version_code,
            "--version-name", version_name,
            "--java", java_gen_dir,
            compiled_res_zip,
        ],
        log_fn,
        "aapt2 link",
    )

    # Step 3: javac compilation
    update_progress(58, "Compiling Java sources (javac)", logs)
    java_files = []
    for root_dir in (java_gen_dir, src_dir):
        for r, _, files in os.walk(root_dir):
            for fn in files:
                if fn.endswith(".java"):
                    java_files.append(os.path.join(r, fn))

    _run_cmd(
        [
            tools["javac"],
            "-J-Xmx256m",
            "--release", "11",
            "-classpath", tools["androidJar"],
            "-d", classes_dir,
            *java_files,
        ],
        log_fn,
        "javac",
    )

    # Step 4: d8 bytecode conversion
    update_progress(74, "Building Dalvik bytecode (d8)", logs)
    class_files = []
    for r, _, files in os.walk(classes_dir):
        for fn in files:
            if fn.endswith(".class"):
                class_files.append(os.path.join(r, fn))

    _run_cmd(
        [
            tools["d8"],
            "--min-api", "24",
            "--lib", tools["androidJar"],
            "--output", dex_dir,
            *class_files,
        ],
        log_fn,
        "d8",
    )

    dex_path = os.path.join(dex_dir, "classes.dex")
    with zipfile.ZipFile(unsigned_unaligned, "a", compression=zipfile.ZIP_DEFLATED) as apk_zip:
        apk_zip.write(dex_path, "classes.dex")

    # Step 5: zipalign & apksigner
    update_progress(88, "Aligning and signing APK (zipalign + apksigner)", logs)
    unsigned_aligned = os.path.join(work_dir, "unsigned_aligned.apk")
    _run_cmd([tools["zipalign"], "-f", "-p", "4", unsigned_unaligned, unsigned_aligned], log_fn, "zipalign")

    ks_path = _ensure_keystore(log_fn)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", app_name).strip("-").lower() or "wapppress-app"
    final_apk = os.path.join(build_dir, f"{slug}.apk")

    _run_cmd(
        [
            tools["apksigner"],
            "sign",
            "--ks", ks_path,
            "--ks-key-alias", KEY_ALIAS,
            "--ks-pass", f"pass:{KEY_PASS}",
            "--key-pass", f"pass:{KEY_PASS}",
            "--out", final_apk,
            unsigned_aligned,
        ],
        log_fn,
        "apksigner",
    )

    size_bytes = os.path.getsize(final_apk)
    log_fn(f"Build complete: {os.path.basename(final_apk)} ({size_bytes} bytes)")
    update_progress(100, "APK signed and ready for installation", logs)
    return final_apk, size_bytes
