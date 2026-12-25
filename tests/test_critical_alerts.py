from core.ops.critical_alerts import drain_critical_alerts, push_critical_alert


def test_critical_alerts_drain():
    push_critical_alerts = push_critical_alert
    push_critical_alerts("one")
    push_critical_alerts("two")
    out = drain_critical_alerts()
    assert out == ["one", "two"]
    assert drain_critical_alerts() == []
