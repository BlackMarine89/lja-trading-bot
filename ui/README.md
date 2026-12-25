# UI

## HTML dashboard (primary — zero exchange API)

```bash
python3 dashboard/server.py
# or: bash scripts/start_html_dashboard.sh
# → http://127.0.0.1:8600
```

Browser polls `/api/*` JSON endpoints every 2–3s. Reads bot state files only — no exchange API calls.

LaunchAgent (Terminal.app):

```bash
bash scripts/install_html_dashboard_service.sh
bash scripts/restart_html_dashboard_service.sh
bash scripts/check_html_dashboard_health.sh
```

Tabs: Overview, Performance, Positions, Signals, **Audit** (200-trade cycle), **Shadow**, Risk/System, ML.

## Install everything (bot + HTML dashboard + supervisor)

```bash
bash scripts/install_all_services.sh
```

## Terminal dashboard (optional)

```bash
python ui/dashboard.py
```

Requires `rich`. Reads the same runtime snapshot via `ui/utils/runtime_state.py`.
