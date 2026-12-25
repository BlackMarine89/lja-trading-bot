"""
Otak keputusan bot — lapisan wewenang.

    contract.py    bentuk keputusan yang diterima; tidak valid = ditolak
    guardrails.py  batas yang tidak bisa ditembus; Hermes usul, pagar putuskan
    router.py      siapa yang memutuskan + fail-closed saat otak diam
    shadow.py      mesin lama mencatat apa yang AKAN diputuskannya

Dibaca berurutan, keempatnya menjawab satu pertanyaan: bagaimana memberi
wewenang penuh kepada sesuatu yang bisa salah dengan cara yang tidak bisa
diprediksi, tanpa kesalahannya berubah jadi order.
"""

from __future__ import annotations

__all__ = ["contract", "guardrails", "router", "shadow"]
