"""
Jarvis Intelligence Platform — monetization layer above the operational dashboard.

Layers:
  A — Investor Intelligence (public+)
  B — Opportunity Intelligence (subscriber+)
  C — Client Portfolio (client+)
  D — Internal Command Center (existing dashboard at /, admin only link)

Reuses dashboard/data_bridge.py pipelines — zero exchange API.
"""

from dashboard.platform.auth import AuthContext, resolve_auth
from dashboard.platform.api import build_platform_payload

__all__ = ["AuthContext", "resolve_auth", "build_platform_payload"]
