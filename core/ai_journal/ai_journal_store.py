"""
core/ai_journal/ai_journal_store.py  — REVISI (mode jurnal-saja + trim)
=======================================================================
Perubahan dari versi terpasang:

  1. BATAS UKURAN FILE. Rotasi otomatis saat melewati max_bytes.
     Wajib: bot memanggil ini ~2.342x/hari; tanpa batas, file tumbuh
     tanpa kendali dan pembacaan analisa jadi lambat.

  2. APPEND + BUFFERED. Menulis lewat buka-tutup per baris dihapus;
     handle file dipertahankan dan di-flush berkala. fsync default OFF
     (di jalur commit, fsync bisa menyendatkan siklus).

  3. NOL JARINGAN. Modul ini tidak mengimpor apa pun yang berjaringan.

  4. score_source WAJIB tersimpan di setiap baris kandidat.

INVARIAN TETAP:
  - Append-only secara semantik (tidak ada update/delete baris).
  - Baris rusak dilewati saat baca, bukan menggagalkan.
  - Kredensial disanitasi.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator, Optional

log = logging.getLogger(__name__)

_LOCK = threading.Lock()

_FORBIDDEN_KEYS = {
    "api_key", "apikey", "secret", "token", "password",
    "private_key", "authorization", "x-api-key",
}


def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if str(k).strip().lower() in _FORBIDDEN_KEYS:
                continue
            out[k] = _sanitize(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_sanitize(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    if obj is None or isinstance(obj, (str, int, bool)):
        return obj
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return obj
    for attr in ("item", "isoformat"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                return _json_safe(fn())
            except Exception:
                pass
    try:
        return str(obj)
    except Exception:
        return None


class JournalStore:
    """
    Penulis jurnal append-only, buffered, dengan batas ukuran murni-python.

    Catatan arsitektur: rotasi dilakukan DI SINI (bukan hanya di
    scripts/trim_data_logs.py) supaya file tidak pernah melewati batas
    walaupun script trim tidak jalan. Script trim tetap didaftarkan
    sebagai lapis kedua.
    """

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.cfg.ensure_dirs()
        self.dir: Path = Path(cfg.journal_dir)
        self.path: Path = self.dir / "candidates.jsonl"
        self._header_written = False
        self._fh = None
        self._unsynced = 0
        self._last_flush = time.time()

        # Batas ukuran: default 64 MB. ~2.342 baris/hari x ~1,2 KB = ~2,8 MB/hari
        # -> rotasi sekitar tiap 22 hari, arsip tetap tersimpan.
        self.max_bytes = int(getattr(cfg, "journal_max_bytes", 64 * 1024 * 1024) or 0)
        self.max_files = int(getattr(cfg, "journal_max_files", 6) or 0)
        self.flush_every = int(getattr(cfg, "flush_every_writes", 50) or 1)

    # ── handle file ───────────────────────────────────────────────────
    def _open(self):
        if self._fh is not None:
            return self._fh
        self.dir.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a", encoding="utf-8", buffering=64 * 1024)
        return self._fh

    def _rotate_if_needed(self) -> bool:
        """
        Kalau file melewati batas: tutup, geser ke .1, .1 -> .2, dst.
        Return True kalau rotasi terjadi.
        """
        if self.max_bytes <= 0 or self.max_files <= 0:
            return False
        try:
            if not self.path.exists():
                return False
            if self.path.stat().st_size < self.max_bytes:
                return False
        except Exception:
            return False

        try:
            if self._fh is not None:
                self._fh.flush()
                self._fh.close()
                self._fh = None
            # geser arsip terlama keluar
            oldest = self.path.with_suffix(self.path.suffix + f".{self.max_files}")
            if oldest.exists():
                oldest.unlink()
            for i in range(self.max_files - 1, 0, -1):
                src = self.path.with_suffix(self.path.suffix + f".{i}")
                dst = self.path.with_suffix(self.path.suffix + f".{i + 1}")
                if src.exists():
                    src.replace(dst)
            self.path.replace(self.path.with_suffix(self.path.suffix + ".1"))
            log.info("ai_journal rotated -> %s.1", self.path.name)
            return True
        except Exception as exc:
            log.warning("ai_journal rotate gagal: %s", type(exc).__name__)
            return False

    def _flush(self, force: bool = False) -> None:
        fh = self._fh
        if fh is None:
            return
        now = time.time()
        if not force and self._unsynced < self.flush_every and (now - self._last_flush) < 2.0:
            return
        try:
            fh.flush()
            if bool(getattr(self.cfg, "fsync_every_write", False)):
                os.fsync(fh.fileno())
            self._unsynced = 0
            self._last_flush = now
        except Exception:
            pass

    def close(self) -> None:
        with _LOCK:
            self._flush(force=True)
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None

    # ── tulis ─────────────────────────────────────────────────────────
    def _write_line(self, record: dict) -> bool:
        try:
            line = json.dumps(
                _sanitize(_json_safe(record)),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        except Exception as exc:
            log.warning("ai_journal serialize gagal: %s", type(exc).__name__)
            return False

        with _LOCK:
            try:
                self._rotate_if_needed()
                fh = self._open()
                fh.write(line + "\n")
                self._unsynced += 1
                self._flush()
                return True
            except Exception as exc:
                log.warning("ai_journal write gagal: %s", type(exc).__name__)
                return False

    def write_header_once(self) -> None:
        if self._header_written:
            return
        self._header_written = True
        marker = self.dir / ".header.json"
        if marker.exists():
            return
        self._write_line({
            "kind": "header",
            "ts": time.time(),
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "schema_version": 2,
            "config": self.cfg.snapshot(),
            "note": "advisory-only journal; scores never influence decisions",
        })
        try:
            marker.write_text("written\n", encoding="utf-8")
        except Exception:
            pass

    # ── API publik ────────────────────────────────────────────────────
    def record_candidate(
        self,
        *,
        pair: str,
        direction: str = "",
        features: Optional[dict] = None,
        bot_scores: Optional[dict] = None,
        score_source: Optional[dict] = None,
        ai_score: Optional[float] = None,
        ai_reason: str = "",
        ai_raw: Optional[dict] = None,
        decision: str = "",
        gate_rejected_at: str = "",
        candidate_id: str = "",
        entry_price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        strategy_name: str = "",
        regime: str = "",
        extra: Optional[dict] = None,
    ) -> Optional[str]:
        """
        Catat satu kandidat. Return candidate_id, atau None kalau gagal tulis.

        `score_source` WAJIB diisi pemanggil. Dipakai untuk membedakan
        nilai yang benar-benar ada dari yang tak bisa dibedakan dari default.
        """
        self.write_header_once()
        cid = candidate_id or uuid.uuid4().hex[:16]
        rec = {
            "kind": "candidate",
            "candidate_id": cid,
            "ts": time.time(),
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "pair": pair,
            "direction": direction,
            "strategy_name": strategy_name,
            "regime": regime,
            "decision": decision,
            "gate_rejected_at": gate_rejected_at,
            "entry_price": entry_price,
            "sl": sl,
            "tp": tp,
            "features": features or {},
            "bot_scores": bot_scores or {},
            "score_source": score_source or {"__summary__": "not_provided"},
            "ai": {
                "score": ai_score,
                "reason": (ai_reason or "")[:600],
                "raw": ai_raw or {},
            },
            "outcome": None,
            "label": None,
        }
        # ── Kunci dedupe (27 Sep 2026) ────────────────────────────────
        # Bot menilai pair yang sama tiap ~8 detik dengan fitur identik.
        # Dari 30.636 kandidat tercatat, sebagian besar adalah pertanyaan
        # yang SAMA diulang. Itu dua masalah sekaligus:
        #   * biaya — LLM ditanya hal yang sama ratusan kali per hari
        #   * statistik — n menggelembung, sehingga kalibrasi tampak kuat
        #     padahal sampel independennya sedikit (pseudo-replikasi)
        #
        # Baris tetap ditulis SEMUA: entry_funnel_aborts.jsonl di-join lewat
        # candidate_id, jadi membuang baris akan memutus jejak itu. Yang kita
        # tambahkan hanya penanda, supaya pelabel, LLM, dan kalibrasi bisa
        # memilih SATU wakil per kunci tanpa harus menebak.
        rec["dedup_key"] = self._kunci_dedupe(rec)
        if extra:
            rec["extra"] = extra
        return cid if self._write_line(rec) else None

    # Lebar ember waktu. Dua penilaian pair yang sama dalam ember yang sama
    # dianggap satu pengamatan, bukan dua.
    DEDUP_BUCKET_S = 900

    def _kunci_dedupe(self, rec: dict) -> str:
        """
        Kunci yang sama = pengamatan yang sama, bukan bukti baru.

        Sengaja memakai edge yang DIBULATKAN, bukan mentah: dua penilaian
        yang berbeda di desimal keenam adalah derau pengukuran, bukan dua
        pendapat berbeda tentang pasar.
        """
        try:
            f = rec.get("features") or {}
            edge = f.get("final_edge_score")
            edge_s = f"{float(edge):.3f}" if edge is not None else "na"
        except Exception:
            edge_s = "na"
        try:
            ember = int(float(rec.get("ts") or 0.0) // self.DEDUP_BUCKET_S)
        except Exception:
            ember = 0
        return "|".join((
            str(rec.get("pair") or "?"),
            str(rec.get("direction") or "?"),
            str(rec.get("strategy_name") or "?"),
            str(rec.get("regime") or "?"),
            edge_s,
            str(ember),
        ))

    def record_llm_score(self, *, candidate_id: str, out: dict) -> bool:
        """
        Catat skor LLM sebagai rekaman TERPISAH.

        Sengaja tidak menimpa rekaman kandidat: skor LLM datang asinkron,
        beberapa detik sesudahnya, dan jurnal ini append-only. Rekaman
        terpisah juga membuat dua penilai (rule engine & LLM) bisa
        dikalibrasi dengan mistar yang sama tanpa saling menimpa.

        kind='llm_score' — kalibrasi menggabungkannya lewat candidate_id.
        """
        try:
            cid = str(candidate_id or "").strip()
            if not cid or not isinstance(out, dict):
                return False
            rec = {
                "kind": "llm_score",
                "candidate_id": cid,
                "ts": time.time(),
                "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "score": out.get("score"),
                "confidence": out.get("confidence"),
                "reason": str(out.get("reason") or "")[:600],
                "red_flags": (out.get("red_flags") or [])[:4],
            }
            return self._write_line(rec)
        except Exception:
            return False

    def record_outcome(
        self, *, candidate_id: str, pnl_pct: Optional[float],
        exit_reason: str = "", exit_reason_raw: str = "",
        hold_seconds: Optional[float] = None, fee_pct: Optional[float] = None,
        extra: Optional[dict] = None,
    ) -> bool:
        rec = {
            "kind": "outcome",
            "candidate_id": candidate_id,
            "ts": time.time(),
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "pnl_pct": pnl_pct,
            "exit_reason": exit_reason,
            "exit_reason_raw": exit_reason_raw,
            "hold_seconds": hold_seconds,
            "fee_pct": fee_pct,
        }
        if extra:
            rec["extra"] = extra
        return self._write_line(rec)

    def record_label(
        self, *, candidate_id: str, horizon_s: int,
        fwd_return_pct: Optional[float], price_at_horizon: Optional[float] = None,
        reference_price: Optional[float] = None, note: str = "",
    ) -> bool:
        return self._write_line({
            "kind": "label",
            "candidate_id": candidate_id,
            "ts": time.time(),
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "horizon_s": int(horizon_s),
            "fwd_return_pct": fwd_return_pct,
            "price_at_horizon": price_at_horizon,
            "reference_price": reference_price,
            "note": note,
        })

    # ── baca ──────────────────────────────────────────────────────────
    def iter_records(self) -> Iterator[dict]:
        if not self.path.exists():
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                for ln, line in enumerate(fh, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except Exception:
                        log.debug("ai_journal: baris %s rusak, dilewati", ln)
                        continue
        except Exception as exc:
            log.warning("ai_journal read gagal: %s", type(exc).__name__)

    def stats(self) -> dict:
        n_cand = n_out = n_lab = n_rej = n_with_ai = n_src = 0
        for rec in self.iter_records():
            k = rec.get("kind")
            if k == "candidate":
                n_cand += 1
                if rec.get("decision") == "rejected":
                    n_rej += 1
                if (rec.get("ai") or {}).get("score") is not None:
                    n_with_ai += 1
                if "score_source" in rec:
                    n_src += 1
            elif k == "outcome":
                n_out += 1
            elif k == "label":
                n_lab += 1
        sz = self.path.stat().st_size if self.path.exists() else 0
        return {
            "journal_path": str(self.path),
            "exists": self.path.exists(),
            "size_bytes": sz,
            "size_mb": round(sz / 1048576, 2),
            "max_bytes": self.max_bytes,
            "candidates": n_cand,
            "candidates_rejected": n_rej,
            "candidates_with_ai_score": n_with_ai,
            "candidates_with_score_source": n_src,
            "outcomes": n_out,
            "labels": n_lab,
        }
