"""
Role-based access for the Jarvis Intelligence Platform.

Roles (ascending privilege):
  public → subscriber → client → admin

Deploy modes:
  - Local: no tokens required; localhost gets admin when JARVIS_PLATFORM_DEV_ADMIN=1
  - VPS: set per-role tokens via env or users file
  - SaaS: JARVIS_PLATFORM_USERS_FILE with multi-user token map

Business logic is unchanged — only HTTP visibility is gated.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]

ROLE_PUBLIC = "public"
ROLE_SUBSCRIBER = "subscriber"
ROLE_CLIENT = "client"
ROLE_ADMIN = "admin"

ROLE_RANK: dict[str, int] = {
    ROLE_PUBLIC: 0,
    ROLE_SUBSCRIBER: 1,
    ROLE_CLIENT: 2,
    ROLE_ADMIN: 3,
}

LAYER_MIN_ROLE: dict[str, str] = {
    "investor": ROLE_PUBLIC,
    "opportunity": ROLE_SUBSCRIBER,
    "client": ROLE_CLIENT,
    "ops": ROLE_ADMIN,
}


@dataclass(frozen=True)
class AuthContext:
    role: str
    user_id: str | None = None
    display_name: str | None = None
    source: str = "anonymous"

    def at_least(self, required: str) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK.get(required, 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "user_id": self.user_id,
            "display_name": self.display_name,
            "source": self.source,
            "layers": {
                "investor": self.at_least(LAYER_MIN_ROLE["investor"]),
                "opportunity": self.at_least(LAYER_MIN_ROLE["opportunity"]),
                "client": self.at_least(LAYER_MIN_ROLE["client"]),
                "ops": self.at_least(LAYER_MIN_ROLE["ops"]),
            },
        }


def _load_users_file() -> list[dict[str, Any]]:
    path = os.getenv("JARVIS_PLATFORM_USERS_FILE", "").strip()
    if not path:
        default = _REPO / "data" / "platform" / "users.json"
        if default.is_file():
            path = str(default)
    if not path:
        return []
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        users = raw.get("users") if isinstance(raw, dict) else raw
        return [u for u in users if isinstance(u, dict)] if isinstance(users, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _token_role_map() -> dict[str, str]:
    out: dict[str, str] = {}
    for user in _load_users_file():
        tok = str(user.get("token") or "").strip()
        role = str(user.get("role") or ROLE_PUBLIC).strip().lower()
        if tok and role in ROLE_RANK:
            out[tok] = role
    for env_key, role in (
        ("JARVIS_PLATFORM_SUBSCRIBER_TOKEN", ROLE_SUBSCRIBER),
        ("JARVIS_PLATFORM_CLIENT_TOKEN", ROLE_CLIENT),
        ("JARVIS_PLATFORM_ADMIN_TOKEN", ROLE_ADMIN),
    ):
        tok = str(os.getenv(env_key, "") or "").strip()
        if tok:
            out[tok] = role
    admin_ops = str(os.getenv("DASHBOARD_OPS_TOKEN", "") or "").strip()
    if admin_ops:
        out[admin_ops] = ROLE_ADMIN
    return out


def _match_user(token: str) -> AuthContext | None:
    if not token:
        return None
    role = _token_role_map().get(token)
    if not role:
        return None
    for user in _load_users_file():
        if str(user.get("token") or "").strip() == token:
            return AuthContext(
                role=role,
                user_id=str(user.get("id") or ""),
                display_name=str(user.get("name") or user.get("display_name") or ""),
                source="users_file",
            )
    return AuthContext(role=role, source="env_token")


def resolve_auth(
    *,
    client_host: str | None = None,
    token_header: str | None = None,
    cookie_token: str | None = None,
    query_token: str | None = None,
) -> AuthContext:
    """Resolve role from token (header > cookie > query) with localhost dev fallback."""
    token = (
        str(token_header or "").strip()
        or str(cookie_token or "").strip()
        or str(query_token or "").strip()
    )
    if token:
        matched = _match_user(token)
        if matched:
            return matched

    host = str(client_host or "").strip()
    is_local = host in ("127.0.0.1", "::1", "localhost")

    if is_local and str(os.getenv("JARVIS_PLATFORM_DEV_ADMIN", "1")).strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        return AuthContext(role=ROLE_ADMIN, user_id="local", display_name="Local Operator", source="localhost_dev")

    default_role = str(os.getenv("JARVIS_PLATFORM_DEFAULT_ROLE", ROLE_PUBLIC) or ROLE_PUBLIC).strip().lower()
    if default_role not in ROLE_RANK:
        default_role = ROLE_PUBLIC
    return AuthContext(role=default_role, source="default")


def require_role(auth: AuthContext, minimum: str) -> dict[str, Any] | None:
    """Return error dict if auth insufficient, else None."""
    if auth.at_least(minimum):
        return None
    return {
        "ok": False,
        "error": "forbidden",
        "required_role": minimum,
        "current_role": auth.role,
    }
