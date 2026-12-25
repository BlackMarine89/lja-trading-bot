import asyncio
import threading
import time

from core.brain import llm_gate as g


def test_hold_didahulukan_atas_entry():
    urutan = []
    ditahan = threading.Event()

    def pegang():                                            # entry sedang berjalan
        with g.giliran("entry"):
            ditahan.set(); time.sleep(0.4); urutan.append("entry1")

    t0 = threading.Thread(target=pegang); t0.start(); ditahan.wait()

    def entry2():
        with g.giliran("entry"):
            urutan.append("entry2")

    def hold():
        with g.giliran("hold"):
            urutan.append("hold")

    te = threading.Thread(target=entry2); te.start(); time.sleep(0.05)     # entry2 antre lebih dulu
    th = threading.Thread(target=hold); th.start()
    for t in (t0, te, th):
        t.join(5)
    assert urutan == ["entry1", "hold", "entry2"]


def test_async_dan_mati(monkeypatch):
    async def go():
        async with g.giliran_async("hold"):
            return True
    assert asyncio.run(go())
    monkeypatch.setenv("ORCH_V2_GATE", "0")
    with g.giliran("entry"):
        pass
    assert not g.aktif()
