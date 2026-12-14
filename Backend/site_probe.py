"""
WordPress & WooCommerce site metadata prober.
Safely inspects public HTTP/HTTPS sites to extract title, theme color,
favicon URL, and WordPress / WooCommerce capabilities without SSRF risk.
"""

import html
import ipaddress
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request


USER_AGENT = "WappPressPro/1.0 (+https://wapppress.local)"
REQUEST_TIMEOUT_SECONDS = 8
MAX_HTML_BYTES = 512 * 1024


class UnsafeUrlError(ValueError):
    """Raised when a target URL violates public HTTP/HTTPS safety rules."""


def _is_public_ip(raw_ip):
    ip_obj = ipaddress.ip_address(raw_ip)
    return not (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_url(raw_url):
    candidate = (raw_url or "").strip()
    if not candidate:
        raise UnsafeUrlError("Site URL is required.")

    if not candidate.startswith(("http://", "https://")):
        candidate = "https://" + candidate

    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeUrlError("Only http and https URLs are supported.")

    hostname = parsed.hostname
    if not hostname:
        raise UnsafeUrlError("URL must include a valid hostname.")

    if hostname.lower() in ("localhost", "localhost.localdomain"):
        raise UnsafeUrlError("Localhost addresses cannot be probed.")

    try:
        addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeUrlError(f"Could not resolve hostname: {hostname}") from exc

    resolved_ips = {item[4][0] for item in addr_info if item[4]}
    if not resolved_ips:
        raise UnsafeUrlError("No IP address resolved for host.")

    for ip_str in resolved_ips:
        clean_ip = ip_str.split("%")[0]
        if not _is_public_ip(clean_ip):
            raise UnsafeUrlError("Private or internal network addresses are not permitted.")

    normalized = urllib.parse.urlunparse((
        parsed.scheme,
        parsed.netloc,
        parsed.path or "/",
        "",
        parsed.query,
        "",
    ))
    return normalized


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_opener():
    ctx = ssl.create_default_context()
    https_handler = urllib.request.HTTPSHandler(context=ctx)
    return urllib.request.build_opener(_SafeRedirectHandler(), https_handler)


def _fetch_text(url, max_bytes=MAX_HTML_BYTES):
    opener = _build_opener()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener.open(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
        final_url = resp.geturl()
        validate_public_url(final_url)
        raw = resp.read(max_bytes)
        charset = resp.headers.get_content_charset() or "utf-8"
        return final_url, raw.decode(charset, errors="replace"), dict(resp.headers)


def _extract_meta(html_text, final_url):
    title_match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.IGNORECASE | re.DOTALL)
    title = html.unescape(title_match.group(1)).strip() if title_match else ""
    if " - " in title:
        title = title.split(" - ")[0].strip()
    elif " | " in title:
        title = title.split(" | ")[0].strip()

    color_match = re.search(
        r'<meta[^>]+name=["\']theme-color["\'][^>]+content=["\'](#[0-9a-fA-F]{6})["\']',
        html_text,
        re.IGNORECASE,
    )
    if not color_match:
        color_match = re.search(
            r'<meta[^>]+content=["\'](#[0-9a-fA-F]{6})["\'][^>]+name=["\']theme-color["\']',
            html_text,
            re.IGNORECASE,
        )
    theme_color = color_match.group(1).upper() if color_match else "#2563EB"

    icon_match = re.search(
        r'<link[^>]+rel=["\'](?:shortcut\s+icon|icon|apple-touch-icon)["\'][^>]+href=["\']([^"\']+)["\']',
        html_text,
        re.IGNORECASE,
    )
    icon_url = urllib.parse.urljoin(final_url, icon_match.group(1)) if icon_match else ""

    lower_html = html_text.lower()
    is_wordpress = (
        "wp-content/" in lower_html
        or "wp-includes/" in lower_html
        or 'name="generator" content="wordpress' in lower_html
        or "wp-json" in lower_html
    )
    is_woocommerce = (
        "woocommerce" in lower_html
        or "wc-block" in lower_html
        or "add-to-cart" in lower_html
    )

    return {
        "title": title[:40] if title else urllib.parse.urlparse(final_url).netloc,
        "themeColor": theme_color,
        "iconUrl": icon_url,
        "isWordPress": is_wordpress,
        "isWooCommerce": is_woocommerce,
    }


def _suggest_package_id(url):
    netloc = urllib.parse.urlparse(url).hostname or "example.com"
    parts = [re.sub(r"[^a-z0-9]", "", part.lower()) for part in netloc.split(".") if part and part != "www"]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        parts = ["wapppress", "store"]
    reversed_parts = list(reversed(parts[-3:]))
    cleaned = []
    for seg in reversed_parts:
        if seg[0].isdigit():
            seg = "app" + seg
        cleaned.append(seg)
    return ".".join(cleaned)


def probe_site(raw_url):
    safe_url = validate_public_url(raw_url)
    final_url, html_text, _ = _fetch_text(safe_url)
    meta = _extract_meta(html_text, final_url)

    wp_api_available = False
    woo_detected = meta["isWooCommerce"]

    parsed = urllib.parse.urlparse(final_url)
    wp_json_url = f"{parsed.scheme}://{parsed.netloc}/wp-json/"
    try:
        _, wp_raw, _ = _fetch_text(wp_json_url, max_bytes=131072)
        wp_payload = json.loads(wp_raw)
        if isinstance(wp_payload, dict) and ("name" in wp_payload or "namespaces" in wp_payload):
            wp_api_available = True
            meta["isWordPress"] = True
            if wp_payload.get("name"):
                meta["title"] = str(wp_payload["name"]).strip()[:40]
            namespaces = wp_payload.get("namespaces") or []
            if any(str(ns).startswith("wc/") for ns in namespaces):
                woo_detected = True
    except (urllib.error.URLError, json.JSONDecodeError, UnsafeUrlError, TimeoutError, ValueError):
        pass

    suggested_tabs = [
        {"label": "Home", "icon": "home-outline", "path": "/"},
        {"label": "Shop" if woo_detected else "Posts", "icon": "bag-handle-outline" if woo_detected else "newspaper-outline", "path": "/shop" if woo_detected else "/blog"},
        {"label": "Cart" if woo_detected else "Search", "icon": "cart-outline" if woo_detected else "search-outline", "path": "/cart" if woo_detected else "/?s="},
        {"label": "Account", "icon": "person-outline", "path": "/my-account" if woo_detected else "/wp-login.php"},
    ]

    return {
        "siteUrl": final_url,
        "appName": meta["title"] or "My Store App",
        "packageId": _suggest_package_id(final_url),
        "themeColor": meta["themeColor"],
        "iconUrl": meta["iconUrl"],
        "isWordPress": meta["isWordPress"],
        "isWooCommerce": woo_detected,
        "wpRestApi": wp_api_available,
        "suggestedTabs": suggested_tabs,
    }
