"""
Android APK Build Engine for WappPress Pro.
Generates a configured native Android Gradle project from android_template,
signs the APK with keytool/apksigner (or Gradle release signingConfig),
and streams build progress and logs for the Expo frontend.
"""

import base64
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import uuid
import xml.sax.saxutils as xml_utils

from site_probe import UnsafeUrlError, validate_public_url


PACKAGE_ID_REGEX = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,6}$")
HEX_COLOR_REGEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
BUILD_ID_REGEX = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")

JAVA_RESERVED_WORDS = {
    "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char",
    "class", "const", "continue", "default", "do", "double", "else", "enum",
    "extends", "final", "finally", "float", "for", "goto", "if", "implements",
    "import", "instanceof", "int", "interface", "long", "native", "new",
    "package", "private", "protected", "public", "return", "short", "static",
    "strictfp", "super", "switch", "synchronized", "this", "throw", "throws",
    "transient", "try", "void", "volatile", "while",
}


class BuildValidationError(ValueError):
    """Raised when build input parameters fail schema or security checks."""


def _escape_java_string(value):
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "")
    )


def _find_android_sdk():
    candidates = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        "/opt/android-sdk",
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk"),
        os.path.expanduser("~/Android/Sdk"),
        os.path.expanduser("~/Library/Android/sdk"),
    ]
    for path in candidates:
        if path and os.path.isdir(path) and os.path.isdir(os.path.join(path, "platforms")):
            return path
    return None


def _find_gradle():
    gradle_bin = shutil.which("gradle")
    if gradle_bin:
        return gradle_bin
    linux_default = "/opt/gradle/gradle-8.7/bin/gradle"
    if os.path.isfile(linux_default):
        return linux_default
    return None


def _is_valid_png(raw_bytes):
    if len(raw_bytes) < 24:
        return False
    if raw_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    width, height = struct.unpack(">II", raw_bytes[16:24])
    return 16 <= width <= 4096 and 16 <= height <= 4096


def validate_build_payload(payload):
    if not isinstance(payload, dict):
        raise BuildValidationError("Request body must be a JSON object.")

    try:
        site_url = validate_public_url(payload.get("siteUrl", ""))
    except UnsafeUrlError as exc:
        raise BuildValidationError(str(exc)) from exc

    app_name = str(payload.get("appName", "")).strip()
    if not app_name or len(app_name) > 40:
        raise BuildValidationError("App Name must be between 1 and 40 characters.")

    package_id = str(payload.get("packageId", "")).strip().lower()
    if not PACKAGE_ID_REGEX.match(package_id):
        raise BuildValidationError("Package ID must look like com.yourstore.app using lowercase letters, digits, or underscores.")
    for segment in package_id.split("."):
        if segment in JAVA_RESERVED_WORDS:
            raise BuildValidationError(f"Package ID segment '{segment}' is a reserved Java keyword.")

    version_name = str(payload.get("versionName", "1.0.0")).strip()
    if not re.match(r"^\d+\.\d+(\.\d+)?$", version_name):
        raise BuildValidationError("Version Name must follow semantic versioning like 1.0.0.")

    try:
        version_code = int(payload.get("versionCode", 1))
    except (TypeError, ValueError) as exc:
        raise BuildValidationError("Version Code must be a positive integer.") from exc
    if version_code < 1 or version_code > 999999:
        raise BuildValidationError("Version Code must be between 1 and 999999.")

    theme_color = str(payload.get("themeColor", "#2563EB")).strip()
    if not HEX_COLOR_REGEX.match(theme_color):
        raise BuildValidationError("Theme Color must be a valid 6-digit hex code like #2563EB.")

    splash_color = str(payload.get("splashColor", "#0F172A")).strip()
    if not HEX_COLOR_REGEX.match(splash_color):
        raise BuildValidationError("Splash Color must be a valid 6-digit hex code.")

    deep_link_scheme = re.sub(r"[^a-z0-9]", "", str(payload.get("deepLinkScheme", "wapppress")).lower()) or "wapppress"

    raw_tabs = payload.get("bottomTabs", [])
    if not isinstance(raw_tabs, list):
        raise BuildValidationError("bottomTabs must be a list.")

    cleaned_tabs = []
    for tab in raw_tabs[:5]:
        if not isinstance(tab, dict):
            continue
        label = str(tab.get("label", "")).strip()[:16]
        path = str(tab.get("path", "/")).strip()
        icon = str(tab.get("icon", "home-outline")).strip()[:32]
        if not label:
            continue
        if not path.startswith("/"):
            path = "/" + path
        cleaned_tabs.append({"label": label, "path": path, "icon": icon})

    icon_base64 = payload.get("iconBase64") or ""
    icon_bytes = None
    if icon_base64:
        if "," in icon_base64:
            icon_base64 = icon_base64.split(",", 1)[1]
        try:
            decoded = base64.b64decode(icon_base64, validate=True)
        except Exception as exc:
            raise BuildValidationError("App icon must be valid base64 PNG data.") from exc
        if len(decoded) > 2 * 1024 * 1024:
            raise BuildValidationError("App icon image exceeds 2 MB limit.")
        if _is_valid_png(decoded):
            icon_bytes = decoded

    return {
        "siteUrl": site_url,
        "appName": app_name,
        "packageId": package_id,
        "versionName": version_name,
        "versionCode": version_code,
        "themeColor": theme_color.upper(),
        "splashColor": splash_color.upper(),
        "enablePullToRefresh": bool(payload.get("enablePullToRefresh", True)),
        "enablePushNotifications": bool(payload.get("enablePushNotifications", True)),
        "enableDeepLinking": bool(payload.get("enableDeepLinking", True)),
        "enableBottomNav": bool(payload.get("enableBottomNav", True)),
        "enableWooPersistence": bool(payload.get("enableWooPersistence", True)),
        "deepLinkScheme": deep_link_scheme,
        "bottomTabs": cleaned_tabs,
        "iconBytes": icon_bytes,
    }


class ApkBuildManager:
    def __init__(self, template_dir, data_dir):
        self.template_dir = os.path.abspath(template_dir)
        self.data_dir = os.path.abspath(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self._lock = threading.Lock()
        self._builds = {}
        self._load_existing_builds()

    def _load_existing_builds(self):
        for entry in os.listdir(self.data_dir):
            if not BUILD_ID_REGEX.match(entry):
                continue
            meta_path = os.path.join(self.data_dir, entry, "meta.json")
            if os.path.isfile(meta_path):
                try:
                    with open(meta_path, "r", encoding="utf-8") as fh:
                        record = json.load(fh)
                    if record.get("status") in ("queued", "configuring", "compiling_gradle", "signing_apk"):
                        record["status"] = "failed"
                        record["error"] = "Server restarted while build was in progress."
                    self._builds[entry] = record
                except Exception:
                    continue

    def _save_meta(self, build_id):
        with self._lock:
            record = dict(self._builds[build_id])
        build_dir = os.path.join(self.data_dir, build_id)
        os.makedirs(build_dir, exist_ok=True)
        with open(os.path.join(build_dir, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2)

    def _update_build(self, build_id, **fields):
        with self._lock:
            if build_id not in self._builds:
                return
            self._builds[build_id].update(fields)
        self._save_meta(build_id)

    def _append_log(self, build_id, line):
        timestamp = time.strftime("%H:%M:%S")
        formatted = f"[{timestamp}] {line}"
        with self._lock:
            if build_id in self._builds:
                self._builds[build_id]["logs"].append(formatted)
                self._builds[build_id]["logs"] = self._builds[build_id]["logs"][-120:]
        self._save_meta(build_id)

    def get_environment_status(self):
        sdk_path = _find_android_sdk()
        gradle_bin = _find_gradle()
        keytool_bin = shutil.which("keytool")
        return {
            "androidSdkFound": sdk_path is not None,
            "androidSdkPath": sdk_path or "",
            "gradleFound": gradle_bin is not None,
            "gradlePath": gradle_bin or "",
            "keytoolFound": keytool_bin is not None,
            "readyForApkCompile": bool(sdk_path and gradle_bin and keytool_bin),
        }

    def enqueue_build(self, raw_payload):
        config = validate_build_payload(raw_payload)
        build_id = "apk_" + uuid.uuid4().hex[:12]

        record = {
            "buildId": build_id,
            "status": "queued",
            "progress": 5,
            "appName": config["appName"],
            "packageId": config["packageId"],
            "siteUrl": config["siteUrl"],
            "versionName": config["versionName"],
            "versionCode": config["versionCode"],
            "themeColor": config["themeColor"],
            "createdAt": int(time.time() * 1000),
            "completedAt": None,
            "durationSec": None,
            "apkSizeBytes": 0,
            "apkFilename": f"{re.sub(r'[^a-zA-Z0-9_-]', '_', config['appName'].lower())}-v{config['versionName']}.apk",
            "error": None,
            "logs": [f"[{time.strftime('%H:%M:%S')}] Build queued for {config['appName']} ({config['packageId']})"],
        }

        with self._lock:
            self._builds[build_id] = record
        self._save_meta(build_id)

        worker = threading.Thread(target=self._run_build, args=(build_id, config), daemon=True)
        worker.start()
        return self.get_build(build_id)

    def get_build(self, build_id):
        if not BUILD_ID_REGEX.match(build_id or ""):
            return None
        with self._lock:
            record = self._builds.get(build_id)
            return dict(record) if record else None

    def get_apk_path(self, build_id):
        if not BUILD_ID_REGEX.match(build_id or ""):
            return None
        build_dir = os.path.realpath(os.path.join(self.data_dir, build_id))
        base_dir = os.path.realpath(self.data_dir)
        if not build_dir.startswith(base_dir + os.sep):
            return None
        apk_path = os.path.realpath(os.path.join(build_dir, "output.apk"))
        if not apk_path.startswith(build_dir + os.sep) or not os.path.isfile(apk_path):
            return None
        return apk_path

    def _ensure_keystore(self, keystore_path, build_id):
        if os.path.isfile(keystore_path):
            return
        keystore_pass = os.environ.get("ANDROID_KEYSTORE_PASS", "wapppress2026")
        cmd = [
            "keytool", "-genkeypair", "-v",
            "-keystore", keystore_path,
            "-alias", "wapppress",
            "-keyalg", "RSA",
            "-keysize", "2048",
            "-validity", "10000",
            "-storepass", keystore_pass,
            "-keypass", keystore_pass,
            "-dname", "CN=WappPress Builder, OU=Mobile, O=WappPress, L=Cloud, S=CA, C=US",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise RuntimeError(f"Keystore generation failed: {result.stderr.strip()}")
        self._append_log(build_id, "Generated signing keystore via keytool.")

    def _write_project_config(self, work_dir, config):
        # 1. Update app/build.gradle with packageId, versionCode, versionName
        app_gradle_path = os.path.join(work_dir, "app", "build.gradle")
        with open(app_gradle_path, "r", encoding="utf-8") as fh:
            gradle_text = fh.read()

        keystore_pass = _escape_java_string(os.environ.get("ANDROID_KEYSTORE_PASS", "wapppress2026"))
        gradle_text = (
            gradle_text
            .replace("__PACKAGE_ID__", config["packageId"])
            .replace("__VERSION_CODE__", str(config["versionCode"]))
            .replace("__VERSION_NAME__", config["versionName"])
            .replace("__KEYSTORE_PASS__", keystore_pass)
        )
        with open(app_gradle_path, "w", encoding="utf-8") as fh:
            fh.write(gradle_text)

        # 2. Update strings.xml & colors.xml safely escaped
        strings_path = os.path.join(work_dir, "app", "src", "main", "res", "values", "strings.xml")
        strings_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<resources>\n"
            f'    <string name="app_name">{xml_utils.escape(config["appName"])}</string>\n'
            f'    <string name="deep_link_scheme">{xml_utils.escape(config["deepLinkScheme"])}</string>\n'
            "</resources>\n"
        )
        with open(strings_path, "w", encoding="utf-8") as fh:
            fh.write(strings_xml)

        colors_path = os.path.join(work_dir, "app", "src", "main", "res", "values", "colors.xml")
        colors_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<resources>\n"
            f'    <color name="colorPrimary">{config["themeColor"]}</color>\n'
            f'    <color name="colorSplash">{config["splashColor"]}</color>\n'
            '    <color name="colorSurface">#FFFFFF</color>\n'
            '    <color name="colorInk">#0F172A</color>\n'
            "</resources>\n"
        )
        with open(colors_path, "w", encoding="utf-8") as fh:
            fh.write(colors_xml)

        # 3. Update AndroidManifest.xml with package host for optional deep linking
        parsed_host = urllib.parse.urlparse(config["siteUrl"]).hostname or "example.com"
        manifest_path = os.path.join(work_dir, "app", "src", "main", "AndroidManifest.xml")
        with open(manifest_path, "r", encoding="utf-8") as fh:
            manifest_text = fh.read()
        manifest_text = (
            manifest_text
            .replace("__DEEP_LINK_HOST__", xml_utils.escape(parsed_host))
            .replace("__DEEP_LINK_SCHEME__", xml_utils.escape(config["deepLinkScheme"]))
        )
        with open(manifest_path, "w", encoding="utf-8") as fh:
            fh.write(manifest_text)

        # 4. Generate AppConfig.java
        tabs_json = json.dumps(config["bottomTabs"])
        app_config_path = os.path.join(
            work_dir, "app", "src", "main", "java", "com", "wapppress", "app", "AppConfig.java"
        )
        app_config_java = (
            "package com.wapppress.app;\n\n"
            "public final class AppConfig {\n"
            f'    public static final String APP_NAME = "{_escape_java_string(config["appName"])}";\n'
            f'    public static final String SITE_URL = "{_escape_java_string(config["siteUrl"])}";\n'
            f'    public static final String THEME_COLOR = "{config["themeColor"]}";\n'
            f'    public static final String SPLASH_COLOR = "{config["splashColor"]}";\n'
            f'    public static final boolean ENABLE_PULL_TO_REFRESH = {"true" if config["enablePullToRefresh"] else "false"};\n'
            f'    public static final boolean ENABLE_PUSH_NOTIFICATIONS = {"true" if config["enablePushNotifications"] else "false"};\n'
            f'    public static final boolean ENABLE_DEEP_LINKING = {"true" if config["enableDeepLinking"] else "false"};\n'
            f'    public static final boolean ENABLE_BOTTOM_NAV = {"true" if config["enableBottomNav"] else "false"};\n'
            f'    public static final boolean ENABLE_WOO_PERSISTENCE = {"true" if config["enableWooPersistence"] else "false"};\n'
            f'    public static final String TABS_JSON = "{_escape_java_string(tabs_json)}";\n'
            "}\n"
        )
        with open(app_config_path, "w", encoding="utf-8") as fh:
            fh.write(app_config_java)

        # 5. Write custom PNG launcher icon if provided
        if config.get("iconBytes"):
            for density in ("mipmap-mdpi", "mipmap-hdpi", "mipmap-xhdpi", "mipmap-xxhdpi", "mipmap-xxxhdpi"):
                icon_dir = os.path.join(work_dir, "app", "src", "main", "res", density)
                os.makedirs(icon_dir, exist_ok=True)
                with open(os.path.join(icon_dir, "ic_launcher.png"), "wb") as fh:
                    fh.write(config["iconBytes"])

    def _run_build(self, build_id, config):
        start_ts = time.time()
        build_dir = os.path.join(self.data_dir, build_id)
        work_dir = os.path.join(build_dir, "gradle_project")

        try:
            env_status = self.get_environment_status()
            if not env_status["readyForApkCompile"]:
                raise RuntimeError(
                    "Android SDK or Gradle is not configured on this server. "
                    "Deploy Backend/Dockerfile to Render.com (Free Plan) or install Android Studio SDK & Gradle locally."
                )

            self._update_build(build_id, status="configuring", progress=20)
            self._append_log(build_id, "Preparing native Android template workspace...")

            if os.path.exists(work_dir):
                shutil.rmtree(work_dir)
            shutil.copytree(self.template_dir, work_dir)

            self._write_project_config(work_dir, config)
            self._append_log(build_id, f"Injected config for {config['siteUrl']} ({config['packageId']}).")

            keystore_path = os.path.join(work_dir, "app", "release.keystore")
            self._ensure_keystore(keystore_path, build_id)

            self._update_build(build_id, status="compiling_gradle", progress=45)
            self._append_log(build_id, "Compiling signed release APK with Gradle...")

            env = os.environ.copy()
            env["ANDROID_HOME"] = env_status["androidSdkPath"]
            env["ANDROID_SDK_ROOT"] = env_status["androidSdkPath"]

            proc = subprocess.Popen(
                [env_status["gradlePath"], "assembleRelease", "--no-daemon", "--stacktrace"],
                cwd=work_dir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )

            for raw_line in iter(proc.stdout.readline, ""):
                line = raw_line.strip()
                if line:
                    if "> Task" in line or "BUILD" in line or "error:" in line.lower():
                        self._append_log(build_id, line[:180])
                    if ":app:compileReleaseJavaWithJavac" in line:
                        self._update_build(build_id, progress=65)
                    elif ":app:packageRelease" in line:
                        self._update_build(build_id, status="signing_apk", progress=85)

            proc.wait(timeout=300)
            if proc.returncode != 0:
                raise RuntimeError(f"Gradle exited with code {proc.returncode}. Check build logs.")

            release_apk = os.path.join(work_dir, "app", "build", "outputs", "apk", "release", "app-release.apk")
            if not os.path.isfile(release_apk):
                raise RuntimeError("Gradle finished without producing app-release.apk.")

            final_apk = os.path.join(build_dir, "output.apk")
            shutil.copy2(release_apk, final_apk)
            apk_size = os.path.getsize(final_apk)

            # Clean heavy intermediate Gradle build directory to conserve disk on free hosting
            shutil.rmtree(work_dir, ignore_errors=True)

            duration = round(time.time() - start_ts, 1)
            self._append_log(build_id, f"Signed APK ready ({round(apk_size / (1024 * 1024), 2)} MB) in {duration}s.")
            self._update_build(
                build_id,
                status="completed",
                progress=100,
                completedAt=int(time.time() * 1000),
                durationSec=duration,
                apkSizeBytes=apk_size,
            )
        except Exception as exc:
            shutil.rmtree(work_dir, ignore_errors=True)
            self._append_log(build_id, f"Build failed: {exc}")
            self._update_build(
                build_id,
                status="failed",
                progress=100,
                completedAt=int(time.time() * 1000),
                durationSec=round(time.time() - start_ts, 1),
                error=str(exc),
            )
