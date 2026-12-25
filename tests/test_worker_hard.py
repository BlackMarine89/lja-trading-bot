from core.brain import orchestrator_worker as w


def test_hold_timeout_lebih_pendek():
    assert w._hard("hold") <= w._hard("entry")
