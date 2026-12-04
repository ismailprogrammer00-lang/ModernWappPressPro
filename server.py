import html.parser
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from apk_builder import build_apk, inspect_toolchain

PORT = int(os.environ.get("PORT", "10000"))
BUILDS_ROOT = os.path.abspath(os.environ.get("WAPPPRESS_BUILDS_DIR", "./builds"))
MAX_JOB_AGE_SECONDS = 7200  # Clean temporary APKs older than 2 hours

os.makedirs(BUILDS_ROOT, exist_ok=True)

JOBS_LOCK = threading.Lock()
JOBS = {}


class SiteMetadataParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.title_parts = []
        self.theme_color = None
        self.icon_href = None
        self.generator = None

    def handle_starttag(self, tag, attrs):
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tag = tag.lower()
        if tag == "title":
            self.in_title = True
        elif tag == "meta":
            name = attr_map.get("name", "").lower()
            if name == "theme-color" and attr_map.get("content"):
                self.theme_color = attr_map["content"].strip()
            elif name == "generator" and attr_map.get("content"):
                self.generator = attr_map["content"].strip()
        elif tag == "link":
            rel = attr_map.get("rel", "").lower()
            if ("icon" in rel or "apple-touch-icon" in rel) and attr_map.get("href"):
                if not self.icon_href or "apple-touch-icon" in rel:
                    self.icon_href = attr_map["href"].strip()

    def handle_endtag(self, tag):
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)


def cleanup_old_builds():
    while True:
        time.sleep(900)
        now = time.time()
        expired_ids = []
        with JOBS_LOCK:
            for jid, job in list(JOBS.items()):
                if now - job.get("createdAtEpoch", now) > MAX_JOB_AGE_SECONDS:
                    expired_ids.append(jid)
            for jid in expired_ids:
                JOBS.pop(jid, None)
        for jid in expired_ids:
            shutil.rmtree(os.path.join(BUILDS_ROOT, jid), ignore_errors=True)


def inspect_wordpress_url(raw_url):
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("URL is required")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )

    final_url = url
    html_text = ""
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            final_url = resp.geturl() or url
            raw_bytes = resp.read(300000)
            html_text = raw_bytes.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        html_text = e.read(100000).decode("utf-8", errors="replace") if hasattr(e, "read") else ""
    except Exception as exc:
        parsed = urllib.parse.urlparse(url)
        fallback_name = (parsed.netloc.replace("www.", "").split(".")[0] or "MyStore").capitalize()
        return {
            "url": url,
            "reachable": False,
            "warning": str(exc),
            "appName": fallback_name,
            "suggestedPackageId": _suggest_package_id(parsed.netloc or fallback_name),
            "isWordPress": False,
            "isWooCommerce": False,
            "themeColor": "#1D4ED8",
            "faviconUrl": None,
        }

    parser = SiteMetadataParser()
    parser.feed(html_text)
    raw_title = "".join(parser.title_parts).strip()
    clean_title = re.split(r"\s+[|\-–—]\s+", raw_title)[0].strip() if raw_title else ""
    parsed_final = urllib.parse.urlparse(final_url)

    if not clean_title:
        clean_title = (parsed_final.netloc.replace("www.", "").split(".")[0] or "WappStore").capitalize()

    lower_html = html_text.lower()
    is_wp = (
        "wp-content" in lower_html
        or "wp-includes" in lower_html
        or "wordpress" in (parser.generator or "").lower()
    )
    is_woo = (
        "woocommerce" in lower_html
        or "wc-ajax" in lower_html
        or "add-to-cart" in lower_html
    )

    favicon_url = None
    if parser.icon_href:
        favicon_url = urllib.parse.urljoin(final_url, parser.icon_href)

    theme_color = parser.theme_color if parser.theme_color and re.fullmatch(r"#[0-9a-fA-F]{6}", parser.theme_color) else "#1D4ED8"

    return {
        "url": final_url,
        "reachable": True,
        "appName": clean_title[:28],
        "suggestedPackageId": _suggest_package_id(parsed_final.netloc or clean_title),
        "isWordPress": is_wp,
        "isWooCommerce": is_woo,
        "generator": parser.generator,
        "themeColor": theme_color.upper(),
        "faviconUrl": favicon_url,
    }


def _suggest_package_id(host_or_name):
    cleaned = re.sub(r"^www\.", "", host_or_name.lower())
    parts = [re.sub(r"[^a-z0-9]", "", p) for p in cleaned.split(".") if p]
    parts = [p for p in parts if p]
    if len(parts) >= 2:
        slug = re.sub(r"[^a-z0-9]", "", parts[0]) or "store"
    elif len(parts) == 1:
        slug = parts[0]
    else:
        slug = "store"
    if slug[0].isdigit():
        slug = "app" + slug
    return f"com.wapppress.{slug[:20]}"


def run_build_worker(job_id, payload):
    job_dir = os.path.join(BUILDS_ROOT, job_id)
    os.makedirs(job_dir, exist_ok=True)

    def update_progress(progress, stage, logs):
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if not job:
                return
            if progress is not None:
                job["progress"] = progress
            if stage is not None:
                job["stage"] = stage
            job["logs"] = list(logs)

    try:
        with JOBS_LOCK:
            JOBS[job_id]["status"] = "building"
            JOBS[job_id]["stage"] = "Preparing build workspace"
            JOBS[job_id]["progress"] = 5

        apk_path, size_bytes = build_apk(job_dir, payload, update_progress)

        with JOBS_LOCK:
            job = JOBS[job_id]
            job["status"] = "completed"
            job["progress"] = 100
            job["stage"] = "Completed"
            job["apkPath"] = apk_path
            job["apkFileName"] = os.path.basename(apk_path)
            job["apkSizeBytes"] = size_bytes
            job["completedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    except Exception as exc:
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job:
                job["status"] = "failed"
                job["stage"] = "Build failed"
                job["error"] = str(exc)
                job["logs"].append(f"[ERROR] {exc}")


class WappPressHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        if length > 15 * 1024 * 1024:
            raise ValueError("Payload exceeds 15MB limit")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _public_base_url(self):
        proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip()
        host = self.headers.get("Host", "").strip()
        if not proto:
            proto = "https" if "onrender.com" in host else "http"
        if not host:
            host = f"localhost:{PORT}"
        return f"{proto}://{host}"

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path in ("/", "/api/health"):
            ready, tools = inspect_toolchain()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "ModernWappPressPro APK Compiler",
                    "compilerReady": ready,
                    "toolchain": {k: bool(v) for k, v in tools.items()},
                    "activeJobs": len(JOBS),
                },
            )
            return

        match_download = re.fullmatch(r"/api/builds/([a-zA-Z0-9_-]+)/download", path)
        if match_download:
            job_id = match_download.group(1)
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                apk_path = job.get("apkPath") if job else None
                apk_name = job.get("apkFileName") if job else None
            if not job or not apk_path or not os.path.isfile(apk_path):
                self._send_json(404, {"error": "APK artifact not found or expired"})
                return

            file_size = os.path.getsize(apk_path)
            self.send_response(200)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Disposition", f'attachment; filename="{apk_name}"')
            self.send_header("Content-Length", str(file_size))
            self.end_headers()
            with open(apk_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        match_status = re.fullmatch(r"/api/builds/([a-zA-Z0-9_-]+)", path)
        if match_status:
            job_id = match_status.group(1)
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                if not job:
                    self._send_json(404, {"error": "Build job not found"})
                    return
                snapshot = dict(job)
            snapshot.pop("apkPath", None)
            if snapshot.get("status") == "completed":
                snapshot["downloadUrl"] = f"{self._public_base_url()}/api/builds/{job_id}/download"
            self._send_json(200, snapshot)
            return

        self._send_json(404, {"error": "Endpoint not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")

        if path == "/api/inspect-site":
            try:
                body = self._read_json_body()
                result = inspect_wordpress_url(body.get("url"))
                self._send_json(200, result)
            except ValueError as ve:
                self._send_json(400, {"error": str(ve)})
            except Exception as exc:
                self._send_json(500, {"error": f"Inspection failed: {exc}"})
            return

        if path == "/api/builds":
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON payload: {exc}"})
                return

            site_url = (body.get("siteUrl") or "").strip()
            app_name = (body.get("appName") or "").strip()
            package_id = (body.get("packageId") or "").strip().lower()

            if not site_url.startswith(("http://", "https://")):
                self._send_json(400, {"error": "siteUrl must start with http:// or https://"})
                return
            if not app_name:
                self._send_json(400, {"error": "appName is required"})
                return
            if not re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+", package_id):
                self._send_json(400, {"error": "packageId must be valid reverse-domain (e.g. com.example.store)"})
                return

            job_id = uuid.uuid4().hex[:12]
            with JOBS_LOCK:
                JOBS[job_id] = {
                    "buildId": job_id,
                    "status": "queued",
                    "progress": 0,
                    "stage": "Queued for APK compilation",
                    "appName": app_name,
                    "packageId": package_id,
                    "siteUrl": site_url,
                    "logs": [],
                    "createdAtEpoch": time.time(),
                    "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }

            worker = threading.Thread(target=run_build_worker, args=(job_id, body), daemon=True)
            worker.start()

            self._send_json(
                202,
                {
                    "buildId": job_id,
                    "status": "queued",
                    "statusUrl": f"{self._public_base_url()}/api/builds/{job_id}",
                },
            )
            return

        self._send_json(404, {"error": "Endpoint not found"})

    def log_message(self, format, *args):
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.address_string()} - {format % args}")


if __name__ == "__main__":
    cleaner = threading.Thread(target=cleanup_old_builds, daemon=True)
    cleaner.start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), WappPressHandler)
    print(f"ModernWappPressPro Python APK Server listening on 0.0.0.0:{PORT}")
    server.serve_forever()
