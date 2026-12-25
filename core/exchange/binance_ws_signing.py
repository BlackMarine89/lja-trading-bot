"""HMAC signing for Binance WebSocket API v3 requests."""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from typing import Any


def hmac_signature(secret: str, params: dict[str, Any]) -> str:
    payload = "&".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    return hmac.new(
        secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def signed_subscribe_message(api_key: str, secret: str) -> dict[str, Any]:
    ts = int(time.time() * 1000)
    params = {"apiKey": api_key, "timestamp": ts}
    params["signature"] = hmac_signature(secret, params)
    return {
        "id": str(uuid.uuid4()),
        "method": "userDataStream.subscribe.signature",
        "params": params,
    }
