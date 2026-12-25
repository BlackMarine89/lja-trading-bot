"""
core/ai_journal/__init__.py  — REVISI (mode JURNAL-SAJA, nol panggilan LLM)
==========================================================================
FASE 1: hanya menulis ke disk. Tidak ada jaringan, tidak ada worker,
tidak ada antrian. Sampler + LLM menyusul di fase 2.

═══════════════════════════════════════════════════════════════════════
BATAS KEWENANGAN (ditegakkan struktural, bukan lewat flag):

  Layer ini TIDAK PUNYA kemampuan untuk:
    - mengubah signal, qty, ukuran posisi, SL, atau TP
    - memblokir atau memaksa entry
    - menyentuh stop_loss / hard_stop_loss / profit ratchet

  Yang dilakukannya HANYA: mencatat ke jurnal append-only.

  Bukti struktural: `on_candidate()` mengembalikan str|None (ID jurnal),
  dan tidak ada satu pun nilai yang dipakai bercabang di jalur entry.
  Metode publik: on_candidate, on_outcome, on_label, stats, healthcheck.
  Tidak ada allow/block/veto/gate.
═══════════════════════════════════════════════════════════════════════

JAMINAN JALUR COMMIT (dipanggil ~2.342x/hari):
    1. NOL panggilan jaringan. Modul ini tidak mengimpor requests/urllib/http.
    2. NOL diskusi prompt. build_prompt tidak dipanggil di mode ini.
    3. Tulis append + buffered; flush berkala, fsync OFF secara default.
    4. Kalau apa pun gagal -> log.debug, lanjut. Tidak pernah raise.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)

__all__ = ["get_ai_journal", "AIJournalLayer", "is_enabled"]

# Modul jaringan yang HARAM diimpor di layer ini (dijaga oleh uji).
_FORBIDDEN_NET_MODULES = ("requests", "urllib.request", "http.client", "socket")


class AIJournalLayer:
    """
    Fasad jurnal. Fase 1: murni tulis-ke-disk.

    `llm_enabled` dikendalikan konfigurasi terpisah (AI_JOURNAL_LLM_ENABLED,
    default False). Selama False, tidak ada klien LLM yang di-instansiasi.
    """

    def __init__(self) -> None:
        self._ready = False
        self._cfg = None
        self._store = None
        self._client = None
        self._scorer = None
        self._llm_enabled = False
        try:
            from .ai_journal_config import get_config
            from .ai_journal_store import JournalStore

            self._cfg = get_config()
            self._store = JournalStore(self._cfg)

            # LLM hanya disiapkan kalau diminta EKSPLISIT.
            self._llm_enabled = bool(getattr(self._cfg, "llm_enabled", False))
            if self._llm_enabled:
                from .ai_journal_client import LLMClient
                from .ai_journal_scorer import AIScorer

                self._client = LLMClient(self._cfg)
                self._scorer = AIScorer(self._cfg, self._client)
                self._scorer.start()

            if self._cfg.enabled:
                self._store.write_header_once()

            self._ready = True
            log.info(
                "ai_journal siap (enabled=%s, llm=%s, mode=%s)",
                self._cfg.enabled, self._llm_enabled,
                "journal_only" if not self._llm_enabled else "journal+llm",
            )
        except Exception as exc:
            log.warning("ai_journal gagal init: %s", type(exc).__name__)
            self._ready = False
            self._cfg = None

    # ── status ────────────────────────────────────────────────────────
    @property
    def enabled(self) -> bool:
        return bool(self._ready and self._cfg and self._cfg.enabled)

    @property
    def llm_enabled(self) -> bool:
        return bool(self._llm_enabled)

    def stats(self) -> dict:
        try:
            base = {
                "ready": self._ready,
                "enabled": self.enabled,
                "llm_enabled": self.llm_enabled,
                "mode": "journal_only" if not self._llm_enabled else "journal+llm",
            }
            if self._store:
                base.update(self._store.stats())
            if self._scorer:
                base["scorer"] = self._scorer.counters()
            return base
        except Exception as exc:
            return {"error": type(exc).__name__}

    # ── pencatatan kandidat ───────────────────────────────────────────
    def on_candidate(
        self,
        *,
        pair: str,
        candidate_id: str = "",
        direction: str = "",
        features: Optional[dict] = None,
        bot_scores: Optional[dict] = None,
        score_source: Optional[dict] = None,
        decision: str = "",
        gate_rejected_at: str = "",
        entry: Any = None,
        sl: Any = None,
        tp: Any = None,
        strategy_name: str = "",
        regime: str = "",
        extra: Optional[dict] = None,
    ) -> Optional[str]:
        """
        Catat satu kandidat ke jurnal. JALUR COMMIT: nol jaringan.

        `score_source` WAJIB. Dipakai untuk membedakan nilai yang benar
        ada dari yang tak bisa dibedakan dari default kelas.
        """
        if not self.enabled:
            return None
        try:
            cid = self._store.record_candidate(
                pair=pair,
                candidate_id=candidate_id,
                direction=direction,
                features=features or {},
                bot_scores=bot_scores or {},
                score_source=score_source or {"__summary__": "missing_at_callsite"},
                decision=decision,
                gate_rejected_at=gate_rejected_at,
                entry_price=_num(entry),
                sl=_num(sl),
                tp=_num(tp),
                strategy_name=strategy_name,
                regime=regime,
                extra=extra,
            )
            # ── Fase 2: sampler + LLM (28 Sep 2026) ──────────────────
            #
            # BAYANGAN SAJA. Skor LLM dicatat dan nanti dikalibrasi; ia
            # TIDAK dibaca oleh satu pun keputusan entry/exit. Tujuannya
            # menjawab satu pertanyaan: apakah skor LLM punya daya
            # pembeda yang tidak dimiliki final_edge_score (terukur datar,
            # skill -0,24)?
            #
            # Panggilannya ASINKRON — submit() menaruh ke antrean worker
            # thread dan langsung kembali. Jalur commit tetap nol jaringan,
            # persis seperti janji di docstring kelas ini.
            #
            # Semua dibungkus try sendiri: LLM gagal, antrean penuh, API
            # mati — tidak satu pun boleh menyentuh pencatatan jurnal yang
            # sudah berhasil di atas.
            if cid and self._llm_enabled and self._scorer is not None:
                try:
                    from . import sampler

                    _rec = {
                        "candidate_id": cid,
                        "dedup_key": self._store._kunci_dedupe({
                            "pair": pair,
                            "direction": direction,
                            "strategy_name": strategy_name,
                            "regime": regime,
                            "features": features or {},
                            "ts": time.time(),
                        }),
                        "entry_price": _num(entry),
                    }
                    if sampler.boleh_panggil(_rec):
                        _sys, _usr = self._scorer.build_prompt(
                            pair=pair,
                            direction=direction,
                            features=features or {},
                            entry=_num(entry),
                            sl=_num(sl),
                            tp=_num(tp),
                            regime=regime,
                            strategy_name=strategy_name,
                        )
                        self._scorer.submit(cid, _sys, _usr)
                except Exception:
                    log.debug("sampler/LLM dilewati", exc_info=True)

                # Panen hasil yang sudah siap dari panggilan sebelumnya.
                # Murah (dict pop), dan menaruhnya di sini berarti tidak
                # perlu thread tambahan hanya untuk mengalirkan hasil.
                try:
                    siap = self._scorer.collect_ready(max_items=20)
                    for _cid, _out in (siap or {}).items():
                        self._store.record_llm_score(candidate_id=_cid, out=_out)
                except Exception:
                    log.debug("panen skor LLM dilewati", exc_info=True)

            return cid
        except Exception as exc:
            log.debug("ai_journal on_candidate gagal: %s", type(exc).__name__)
            return None

    # ── hasil trade nyata ─────────────────────────────────────────────
    def on_outcome(
        self, *, candidate_id: str, pnl_pct: Optional[float],
        exit_reason: str = "", exit_reason_raw: str = "",
        hold_seconds: Optional[float] = None, fee_pct: Optional[float] = None,
        extra: Optional[dict] = None,
    ) -> bool:
        if not self.enabled:
            return False
        try:
            return self._store.record_outcome(
                candidate_id=candidate_id, pnl_pct=_num(pnl_pct),
                exit_reason=exit_reason, exit_reason_raw=exit_reason_raw,
                hold_seconds=_num(hold_seconds), fee_pct=_num(fee_pct),
                extra=extra,
            )
        except Exception:
            return False

    def on_label(
        self, *, candidate_id: str, horizon_s: int,
        fwd_return_pct: Optional[float], price_at_horizon: Optional[float] = None,
        reference_price: Optional[float] = None, note: str = "",
    ) -> bool:
        if not self.enabled:
            return False
        try:
            return self._store.record_label(
                candidate_id=candidate_id, horizon_s=horizon_s,
                fwd_return_pct=_num(fwd_return_pct),
                price_at_horizon=_num(price_at_horizon),
                reference_price=_num(reference_price), note=note,
            )
        except Exception:
            return False

    # ── diagnostik ────────────────────────────────────────────────────
    def healthcheck(self) -> dict:
        """Fase 1: tidak menyentuh jaringan sama sekali."""
        try:
            if not self._ready:
                return {"ready": False, "reason": "init_failed_or_disabled"}
            out = {
                "ready": True,
                "mode": "journal_only" if not self._llm_enabled else "journal+llm",
                "journal_writable": False,
            }
            if self._store:
                try:
                    probe = self._store.dir / ".write_probe"
                    probe.write_text("ok\n", encoding="utf-8")
                    probe.unlink()
                    out["journal_writable"] = True
                except Exception:
                    pass
            if self.llm_enabled and self._client:
                out.update(self._client.healthcheck())
            return out
        except Exception as exc:
            return {"ready": False, "reason": type(exc).__name__}

    def close(self) -> None:
        try:
            if self._store:
                self._store.close()
            if self._scorer:
                self._scorer.stop()
        except Exception:
            pass


# ── helper ────────────────────────────────────────────────────────────
def _num(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    except Exception:
        return None


# ── singleton ─────────────────────────────────────────────────────────
_LAYER: Optional[AIJournalLayer] = None


def get_ai_journal() -> AIJournalLayer:
    """
    Singleton. Kalau init gagal, kembalikan layer dengan enabled=False
    dan semua metode jadi no-op. Bot tidak boleh terganggu.
    """
    global _LAYER
    if _LAYER is None:
        try:
            _LAYER = AIJournalLayer()
        except Exception as exc:
            log.warning("ai_journal singleton gagal: %s", type(exc).__name__)

            class _NullLayer(AIJournalLayer):
                def __init__(self) -> None:  # noqa: D107
                    self._ready = False
                    self._cfg = None
                    self._store = None
                    self._client = None
                    self._scorer = None
                    self._llm_enabled = False

            _LAYER = _NullLayer()  # type: ignore
    return _LAYER


def is_enabled() -> bool:
    try:
        return get_ai_journal().enabled
    except Exception:
        return False
