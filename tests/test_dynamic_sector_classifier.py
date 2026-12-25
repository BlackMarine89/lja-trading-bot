"""Tests for Phase 2.5 dynamic sector classifier."""

from __future__ import annotations

from core.dynamic_sector_classifier import (
    classify_pair,
    classify_pair_legacy_manual_only,
    compute_coverage_stats,
    suggest_sector_keyword_only,
)
from core.sector_map import classify_sector, classify_sector_detail, resolve_sector


def test_manual_map_high_confidence():
    c = classify_pair("FET/USDT")
    assert c.sector == "AI"
    assert c.confidence >= 0.95
    assert c.source == "manual"


def test_ai_agents_manual():
    assert classify_pair("VIRTUAL/USDT").sector == "AI_AGENTS"
    assert classify_pair("AIXBT/USDT").sector == "AI_AGENTS"


def test_ecosystem_and_data_examples():
    assert classify_pair("WLFI/USDT").sector == "ECOSYSTEM"
    assert classify_pair("PROVE/USDT").sector == "DATA"
    assert classify_pair("ASTER/USDT").sector == "DEFI"


def test_unknown_low_confidence():
    c = classify_pair("ZZZUNKNOWNCOIN/USDT")
    assert c.sector == "OTHER"
    assert c.confidence <= 0.15


def test_classifier_failure_safe():
    c = classify_pair("")
    assert c.sector == "OTHER"


def test_legacy_vs_dynamic_coverage():
    pairs = ["FET/USDT", "WLFI/USDT", "BTC/USDT", "ZZZFOO/USDT", "RENDER/USDT"]
    after = compute_coverage_stats(pairs, use_dynamic=True)
    before = compute_coverage_stats(pairs, use_dynamic=False)
    assert after["other_pairs"] <= before["other_pairs"]
    assert after["coverage_pct"] >= before["coverage_pct"]


def test_resolve_sector_wrapper():
    assert resolve_sector("BTC/USDT") == "STORE_OF_VALUE"
    detail = classify_sector_detail("FET/USDT")
    assert detail["sector"] == "AI"
    assert detail["sector_confidence"] >= 0.9


def test_keyword_suggestion():
    assert suggest_sector_keyword_only("VIRTUAL/USDT") in ("AI_AGENTS", "AI")


def test_other_not_in_ranking_sectors():
    from core.sector_map import RANKING_SECTORS

    assert "OTHER" not in RANKING_SECTORS


def test_classify_sector_compat():
    assert classify_sector("DOGE/USDT") == "MEME"
