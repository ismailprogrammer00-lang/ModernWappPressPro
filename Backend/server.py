"""
WappPress Pro - Pure Python Backend Server.
Uses only Python standard library modules (http.server, json, os, re)
to handle WordPress site probing, APK compilation jobs, and APK downloads.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import time
import urllib.parse

from apk_builder import ApkBuildManager, BuildValidationError
from site_probe import UnsafeUrlError, probe_site


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(BASE_DIR, "android_template")
DATA_DIR = os.environ.get("WAPPPRESS_DATA_DIR", os.path.join(BASE_DIR, "builds_data"))
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")
MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MB max JSON payload (for optional PNG icon)

BUILD_MANAGER = ApkBuildManager(template_dir=TEMPLATE_DIR, data_dir=DATA_DIR)


class WappPressHandler(BaseHTTPRequestHandler):
    server_version = "WappPressPython/1.0"

    def log_message(self, format_str, *args):
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{timestamp}] {self.address_string()} - {format_str % args}")

    def _send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")

    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length_header = self.headers.get("Content-Length")
        if not length_header:
            raise ValueError("Missing Content-Length header.")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc

        if length <= 0 or length > MAX_BODY_BYTES:
            raise ValueError(f"Request body must be between 1 byte and {MAX_BODY_BYTES} bytes.")

        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ValueError("Request body is not valid JSON.") from exc

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path == "/" or path == "/api/health":
            env_info = BUILD_MANAGER.get_environment_status()
            self._send_json(200, {
                "ok": True,
                "service": "WappPress Pro APK Engine",
                "timestamp": int(time.time() * 1000),
                "environment": env_info,
            })
            return

        status_match = re.match(r"^/api/builds/([a-zA-Z0-9_-]{8,64})$", path)
        if status_match:
            build_id = status_match.group(1)
            record = BUILD_MANAGER.get_build(build_id)
            if not record:
                self._send_json(404, {"error": "Build job not found."})
                return
            self._send_json(200, record)
            return

        download_match = re.match(r"^/api/builds/([a-zA-Z0-9_-]{8,64})/download$", path)
        if download_match:
            build_id = download_match.group(1)
            record = BUILD_MANAGER.get_build(build_id)
            apk_path = BUILD_MANAGER.get_apk_path(build_id)
            if not record or not apk_path:
                self._send_json(404, {"error": "Compiled APK not available."})
                return

            file_size = os.path.getsize(apk_path)
            filename = record.get("apkFilename") or f"{build_id}.apk"
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(file_size))
            self._send_cors_headers()
            self.end_headers()

            with open(apk_path, "rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        self._send_json(404, {"error": "Endpoint not found."})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")

        if path == "/api/probe-site":
            try:
                body = self._read_json_body()
                result = probe_site(body.get("url", ""))
                self._send_json(200, result)
            except (ValueError, UnsafeUrlError) as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(502, {"error": f"Failed to reach site: {exc}"})
            return

        if path == "/api/builds":
            try:
                body = self._read_json_body()
                record = BUILD_MANAGER.enqueue_build(body)
                self._send_json(202, record)
            except (ValueError, BuildValidationError) as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:
                self._send_json(500, {"error": f"Could not start build: {exc}"})
            return

        self._send_json(404, {"error": "Endpoint not found."})


def main():
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer((host, port), WappPressHandler)
    print(f"WappPress Pro Backend running on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
