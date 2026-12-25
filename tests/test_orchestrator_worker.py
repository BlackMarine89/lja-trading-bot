"""Worker orkestra: submit tidak memblokir, satu pekerjaan sekaligus, hasil memicu catat memori."""
import threading
import time

from core.brain import orchestrator_worker as w


def _reset():
    with w._lock:
        for st in w._states.values():
            st.update(busy=False, started=0.0, gen=0, last_done=0.0, last_ms=0, last_error="", n_done=0)


def _tunggu(maks=5.0):
    t = time.time()
    while w.status()["busy"] and time.time() - t < maks:
        time.sleep(0.02)


def test_submit_tidak_memblokir_dan_menolak_saat_sibuk(monkeypatch):
    _reset()
    gate = threading.Event()
    import core.brain.orchestrator as o
    monkeypatch.setattr(o, "decide", lambda ctx: (gate.wait(2), {"entries": [], "exits": [], "holds": []})[1])
    import core.brain.llm_memory as lm
    rec = []
    monkeypatch.setattr(lm, "record_decision", lambda r, c: rec.append(1))
    t = time.time()
    assert w.submit({"equity": 1, "positions": []}) == "started"
    assert time.time() - t < 0.2
    assert w.submit({}) == "busy"
    gate.set()
    _tunggu()
    t0 = time.time()
    while not rec and time.time() - t0 < 2:      # catat memori berjalan sesaat setelah slot dibebaskan
        time.sleep(0.02)
    assert w.status()["n_done"] == 1
    assert rec == [1]


def test_konteks_di_deepcopy(monkeypatch):
    _reset()
    import core.brain.orchestrator as o
    seen = []
    monkeypatch.setattr(o, "decide", lambda ctx: (time.sleep(0.2), seen.append(list(ctx["positions"])), {})[2])
    import core.brain.llm_memory as lm
    monkeypatch.setattr(lm, "record_decision", lambda r, c: None)
    ctx = {"positions": [1, 2]}
    w.submit(ctx)
    ctx["positions"].append(99)
    _tunggu()
    assert seen == [[1, 2]]


def test_galat_decide_membebaskan_slot_dan_tidak_mencatat_memori(monkeypatch):
    _reset()
    import core.brain.orchestrator as o
    import core.brain.llm_memory as lm
    rec = []
    monkeypatch.setattr(lm, "record_decision", lambda r, c: rec.append(1))

    def boom(ctx):
        raise RuntimeError("x")
    monkeypatch.setattr(o, "decide", boom)
    w.submit({})
    _tunggu()
    time.sleep(0.1)
    st = w.status()
    assert st["busy"] is False and st["last_error"] and rec == []
    assert w.submit({}) == "started"        # slot bebas lagi
    _tunggu()


def test_jalur_entry_dan_hold_berjalan_bersamaan(monkeypatch):
    _reset()
    gate = threading.Event()
    import core.brain.orchestrator as o
    monkeypatch.setattr(o, "decide", lambda ctx: (gate.wait(2), {"entries": [], "exits": [], "holds": []})[1])
    import core.brain.llm_memory as lm
    monkeypatch.setattr(lm, "record_decision", lambda r, c: None)
    assert w.submit({"equity": 1}, "entry") == "started"
    assert w.submit({"equity": 1}, "entry") == "busy"
    assert w.submit({"equity": 1}, "hold") == "started"      # hold tidak menunggu entry
    assert w.submit({"equity": 1}, "hold") == "busy"
    gate.set()
    t = time.time()
    while (w.status("entry")["busy"] or w.status("hold")["busy"]) and time.time() - t < 5:
        time.sleep(0.02)
    assert w.status("entry")["n_done"] == 1 and w.status("hold")["n_done"] == 1
