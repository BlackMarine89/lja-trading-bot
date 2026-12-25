"""HTTP routing helpers for the intelligence platform layer."""

from __future__ import annotations

import json
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from dashboard.platform.api import build_platform_payload
from dashboard.platform.auth import resolve_auth

_PLATFORM_UI = Path(__file__).resolve().parent / "ui"


def parse_auth_from_request(
    *,
    client_host: str | None,
    headers: Any,
    path: str,
) -> Any:
    parsed = urlparse(path)
    qs = parse_qs(parsed.query or "")
    cookie_token = None
    raw_cookie = headers.get("Cookie") if headers else None
    if raw_cookie:
        jar = SimpleCookie()
        jar.load(raw_cookie)
        if "jarvis_token" in jar:
            cookie_token = jar["jarvis_token"].value
    return resolve_auth(
        client_host=client_host,
        token_header=headers.get("X-Jarvis-Token") if headers else None,
        cookie_token=cookie_token,
        query_token=(qs.get("token") or [None])[0],
    )


_ROUTE_MAP: dict[str, str] = {
    "/intel": "landing.html",
    "/intel/": "landing.html",
    "/intel/investor": "investor.html",
    "/intel/opportunity": "opportunity.html",
    "/intel/client": "client.html",
}


def handle_platform_request(
    method: str,
    path: str,
    *,
    client_host: str | None = None,
    headers: Any = None,
) -> tuple[int, bytes, str, list[str]] | None:
    """Handle /intel/* requests. Returns None if not a platform route."""
    parsed = urlparse(path)
    clean_path = parsed.path

    if not clean_path.startswith("/intel"):
        return None

    if method == "OPTIONS":
        return 204, b"", "text/plain", [
            "Access-Control-Allow-Methods: GET, OPTIONS",
            "Access-Control-Allow-Headers: Content-Type, X-Jarvis-Token",
        ]

    if method != "GET":
        return 405, b'{"ok":false,"error":"method_not_allowed"}', "application/json", []

    auth = parse_auth_from_request(client_host=client_host, headers=headers, path=path)

    if clean_path.startswith("/intel/api"):
        qs = parse_qs(parsed.query or "")
        status, body = build_platform_payload(clean_path, auth, query=qs)
        return status, json.dumps(body, default=str).encode("utf-8"), "application/json", []

    if clean_path.startswith("/intel/static/"):
        rel = clean_path[len("/intel/static/") :].lstrip("/")
        if ".." in rel.split("/"):
            return 404, b"not found", "text/plain", []
        fp = _PLATFORM_UI / "static" / rel
        if not fp.is_file():
            return 404, b"not found", "text/plain", []
        suffix = fp.suffix.lower()
        ctype = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
        }.get(suffix, "application/octet-stream")
        return 200, fp.read_bytes(), ctype, ["Cache-Control: public, max-age=3600"]

    html_file = _ROUTE_MAP.get(clean_path) or _ROUTE_MAP.get(clean_path.rstrip("/"))
    if html_file and (_PLATFORM_UI / html_file).is_file():
        return 200, (_PLATFORM_UI / html_file).read_bytes(), "text/html; charset=utf-8", []

    return 404, b'{"ok":false,"error":"not_found"}', "application/json", []
