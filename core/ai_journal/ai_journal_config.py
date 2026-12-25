"""
core/ai_journal/ai_journal_config.py
====================================
Konfigurasi layer jurnal AI (ADVISORY ONLY) untuk bot Jarvis.

DESAIN PALING PENTING:
    Modul ini HANYA menulis skor ke jurnal. Tidak ada satu pun nilai yang
    dikembalikan ke jalur keputusan entry. Tidak ada fungsi di sini yang
    bisa mengubah signal, qty, SL, TP, atau status allow/block.

    Semua knob dibaca dari config.py -> ENV -> default, dengan urutan itu.

Semua nama ENV diberi prefiks AI_JOURNAL_ supaya tidak bentrok dengan
konstanta bot yang sudah ada.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_str(key: str, default: str = "") -> str:
    return str(os.getenv(key, default) or default).strip()


def _env_bool(key: str, default: bool = False) -> bool:
    raw = str(os.getenv(key, "1" if default else "0") or "").strip().lower()
    return raw in ("1", "true", "yes", "on", "y", "t")


def _env_int(key: str, default: int) -> int:
    try:
        return int(float(str(os.getenv(key, default) or default)))
    except Exception:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(str(os.getenv(key, default) or default))
    except Exception:
        return default


# ── Nama kunci untuk bot.config.py ────────────────────────────────────
# Kalau config.py punya AI_JOURNAL_* maka itu menang atas ENV.
_CONFIG_KEY_PREFIX = "AI_JOURNAL_"


def _from_config(key: str, default):
    """Ambil dari config.py kalau ada. Gagal -> default. Tidak pernah raise."""
    try:
        import config as bot_config  # noqa: WPS433

        return getattr(bot_config, _CONFIG_KEY_PREFIX + key, default)
    except Exception:
        return default


def _resolve(key: str, default, cast=str):
    """Urutan resolusi: config.py -> ENV -> default."""
    val = _from_config(key, None)
    if val is None:
        val = os.getenv(_CONFIG_KEY_PREFIX + key)
    if val is None or val == "":
        return default
    try:
        if cast is bool:
            return str(val).strip().lower() in ("1", "true", "yes", "on", "y", "t")
        return cast(val)
    except Exception:
        return default


@dataclass(frozen=True)
class AIJournalConfig:
    """Snapshot konfigurasi. Dibuat sekali, dibaca banyak kali."""

    # ── Saklar utama ──────────────────────────────────────────────────
    enabled: bool = field(default_factory=lambda: _resolve("ENABLED", False, bool))

    # ── Backbone LLM ──────────────────────────────────────────────────
    provider: str = field(
        default_factory=lambda: _resolve("PROVIDER", "anthropic", str)
    )
    base_url: str = field(
        default_factory=lambda: _resolve(
            "BASE_URL", "https://api.anthropic.com", str
        )
    )
    model: str = field(
        default_factory=lambda: _resolve("MODEL", "claude-sonnet-5", str)
    )
    api_version: str = field(
        default_factory=lambda: _resolve("API_VERSION", "2023-06-01", str)
    )
    max_tokens: int = field(default_factory=lambda: _resolve("MAX_TOKENS", 700, int))
    temperature: float = field(
        default_factory=lambda: _resolve("TEMPERATURE", 0.0, float)
    )
    timeout_s: float = field(default_factory=lambda: _resolve("TIMEOUT_S", 25.0, float))

    # ── Budget (TERPISAH dari budget API exchange) ─────────────────────
    max_requests_per_hour: int = field(
        default_factory=lambda: _resolve("MAX_REQUESTS_PER_HOUR", 60, int)
    )
    max_requests_per_day: int = field(
        default_factory=lambda: _resolve("MAX_REQUESTS_PER_DAY", 400, int)
    )
    min_interval_s: float = field(
        default_factory=lambda: _resolve("MIN_INTERVAL_S", 3.0, float)
    )
    backoff_base_s: float = field(
        default_factory=lambda: _resolve("BACKOFF_BASE_S", 5.0, float)
    )
    max_consecutive_errors: int = field(
        default_factory=lambda: _resolve("MAX_CONSECUTIVE_ERRORS", 5, int)
    )

    # ── Jurnal ────────────────────────────────────────────────────────
    # Diturunkan dari letak modul ini (core/ai_journal/ -> naik 2 level = repo),
    # bukan dari Path.home(). Versi lama memakai
    #   Path.home()/"trading-system"/"JarvistradingBybit"/...
    # yang benar HANYA bila repo ada persis di situ. Kalau repo dipindah atau
    # dijalankan dari lingkungan lain, jurnal menulis ke direktori hantu tanpa
    # error sama sekali — kegagalan senyap, kelas yang paling sulit terdeteksi.
    # (Terbukti 2026-09-16: di lingkungan uji, 4 baris "hilang" padahal tertulis
    # ke path lain.) AI_JOURNAL_DIR tetap menimpa bila diisi.
    journal_dir: Path = field(
        default_factory=lambda: Path(
            _resolve("DIR", "", str)
            or str(Path(__file__).resolve().parents[2] / "data" / "ai_journal")
        )
    )
    fsync_every_write: bool = field(
        default_factory=lambda: _resolve("FSYNC_EVERY_WRITE", False, bool)
    )

    # ── Horizon label hasil (untuk kandidat yang tidak dieksekusi) ────
    # Detik. Forward return hipotetis dihitung pada horizon ini.
    label_horizons_s: tuple = field(
        default_factory=lambda: (
            _resolve("LABEL_HORIZON_1H_S", 3600, int),
            _resolve("LABEL_HORIZON_4H_S", 14400, int),
            _resolve("LABEL_HORIZON_24H_S", 86400, int),
        )
    )

    # ── Privasi / kirim apa ke LLM ────────────────────────────────────
    # Kalau True, nama pair dikirim apa adanya. Kalau False, di-hash.
    send_pair_name: bool = field(
        default_factory=lambda: _resolve("SEND_PAIR_NAME", True, bool)
    )
    # Kalau True, kirim angka ukuran posisi. Bisa dimatikan kalau tak perlu.
    send_position_size: bool = field(
        default_factory=lambda: _resolve("SEND_POSITION_SIZE", False, bool)
    )

    # ── Fase 1: jurnal-saja (NOL panggilan LLM di jalur commit) ───────
    # Selama False, tidak ada klien LLM yang di-instansiasi sama sekali.
    llm_enabled: bool = field(
        default_factory=lambda: _resolve("LLM_ENABLED", False, bool)
    )

    # ── Rotasi: DIMATIKAN (0). Trim ditangani scripts/trim_data_logs.py.
    # Blok commit dipanggil ribuan kali/hari — makin sedikit logika di sana
    # makin baik. Diukur: rotasi internal membuang 1.850 dari 2.001 baris dan
    # menambah 4.163 syscall stat(). Biarkan 0.
    journal_max_bytes: int = field(
        default_factory=lambda: _resolve("MAX_BYTES", 0, int)
    )
    journal_max_files: int = field(
        default_factory=lambda: _resolve("MAX_FILES", 0, int)
    )

    # ── Buffering tulis ───────────────────────────────────────────────
    # Flush tiap N tulisan ATAU tiap 2 detik, mana yang lebih dulu.
    # fsync default OFF: di jalur commit, fsync bisa menyendatkan siklus.
    flush_every_writes: int = field(
        default_factory=lambda: _resolve("FLUSH_EVERY_WRITES", 50, int)
    )

    def api_key(self) -> str:
        """Kredensial TIDAK PERNAH di-log. Ambil dari ENV saja."""
        key = os.getenv("ANTHROPIC_API_KEY", "") or os.getenv("CLAUDE_API_KEY", "")
        return str(key).strip()

    def ensure_dirs(self) -> None:
        self.journal_dir.mkdir(parents=True, exist_ok=True)

    def snapshot(self) -> dict:
        """Untuk ditulis ke header jurnal. TIDAK memuat kredensial."""
        return {
            "enabled": self.enabled,
            "provider": self.provider,
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "timeout_s": self.timeout_s,
            "budget_per_hour": self.max_requests_per_hour,
            "budget_per_day": self.max_requests_per_day,
            "label_horizons_s": list(self.label_horizons_s),
            "send_pair_name": self.send_pair_name,
            "send_position_size": self.send_position_size,
            "authority": "advisory_only_no_decision_impact",
        }


_CONFIG: AIJournalConfig | None = None


def get_config(refresh: bool = False) -> AIJournalConfig:
    global _CONFIG
    if _CONFIG is None or refresh:
        _CONFIG = AIJournalConfig()
    return _CONFIG
