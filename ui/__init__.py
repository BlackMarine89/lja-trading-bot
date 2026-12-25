"""
Terminal monitoring UI (Rich dashboard).

Isolated from trading: the bot writes ``data/runtime_state.json``; the dashboard
reads that file only (separate process).
"""
