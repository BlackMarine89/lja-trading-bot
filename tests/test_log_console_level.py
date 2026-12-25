"""LOG_CONSOLE_LEVEL — file INFO, console WARNING (Phase A log efficiency)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler


def _reset_root_logging() -> None:
    import core.logging.logger as log_mod

    log_mod._configured = False
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.setLevel(logging.WARNING)


def test_console_warning_file_info(monkeypatch, tmp_path):
    _reset_root_logging()
    log_file = tmp_path / "test_bot.log"
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FILE_LEVEL", "INFO")
    monkeypatch.setenv("LOG_CONSOLE_LEVEL", "WARNING")

    import importlib

    import config

    importlib.reload(config)
    monkeypatch.setattr(config, "LOG_FILE", str(log_file), raising=False)

    import core.logging.logger as log_mod

    importlib.reload(log_mod)

    log = log_mod.get_logger("test_log_efficiency")
    log.info("[WOULD_ENTER] pair=BTC/USDT forensic=1")
    log.warning("[BOOT] exchange connectivity ok")

    root = logging.getLogger()
    console_handlers = [h for h in root.handlers if isinstance(h, logging.StreamHandler)]
    file_handlers = [h for h in root.handlers if isinstance(h, RotatingFileHandler)]
    assert console_handlers, "missing StreamHandler"
    assert file_handlers, "missing RotatingFileHandler"
    assert console_handlers[0].level == logging.WARNING
    assert file_handlers[0].level == logging.INFO

    text = log_file.read_text(encoding="utf-8")
    assert "[WOULD_ENTER]" in text
    assert "[BOOT]" in text


def test_info_not_emitted_to_stdout(monkeypatch, tmp_path, capsys):
    _reset_root_logging()
    log_file = tmp_path / "test_stdout.log"
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FILE_LEVEL", "INFO")
    monkeypatch.setenv("LOG_CONSOLE_LEVEL", "WARNING")

    import importlib

    import config

    importlib.reload(config)
    monkeypatch.setattr(config, "LOG_FILE", str(log_file), raising=False)

    import core.logging.logger as log_mod

    importlib.reload(log_mod)

    log = log_mod.get_logger("test_stdout_split")
    log.info("[PIPELINE_FORENSIC] cycle=1 would_enter=99")
    log.warning("[SHUTDOWN] clean_exit")

    out = capsys.readouterr().out
    assert "[PIPELINE_FORENSIC]" not in out
    assert "[SHUTDOWN]" in out
    assert "[PIPELINE_FORENSIC]" in log_file.read_text(encoding="utf-8")


def test_log_profile_on_configure(monkeypatch, tmp_path, capsys):
    _reset_root_logging()
    monkeypatch.setenv("LOG_FILE_LEVEL", "INFO")
    monkeypatch.setenv("LOG_CONSOLE_LEVEL", "WARNING")
    import importlib

    import config

    importlib.reload(config)
    monkeypatch.setattr(config, "LOG_FILE", str(tmp_path / "prof.log"), raising=False)
    import core.logging.logger as log_mod

    importlib.reload(log_mod)
    log_mod.get_logger("profile_test")
    out = capsys.readouterr().out
    assert "[LOG_PROFILE]" in out
    assert "terminal_memory_protected=true" in out


def test_config_default_console_level(monkeypatch):
    monkeypatch.delenv("LOG_CONSOLE_LEVEL", raising=False)
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    import importlib

    import config

    importlib.reload(config)
    assert config.LOG_CONSOLE_LEVEL == "WARNING"
