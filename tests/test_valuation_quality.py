"""B9 Valuation PIT, missing/extreme official features and overfit diagnostics."""
import sys
from datetime import date, timedelta
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "jobs/intelligence-mart"))
from intelligence_mart.specialists import comparable_valuation_features, analyze_specialists


def test_official_multiple_guards_keep_null_and_zero_yield():
    values, reasons = comparable_valuation_features({"pe_ratio": None, "pb_ratio": 3, "dividend_yield_percent": 0})
    assert values == {"pe_ratio": None, "pb_ratio": 3., "dividend_yield_percent": 0.}
    assert reasons["pe_ratio"] == "missing_or_nonfinite"
    values, reasons = comparable_valuation_features({"pe_ratio": 999, "pb_ratio": -1, "dividend_yield_percent": 110})
    assert all(v is None for v in values.values())
    assert reasons["pe_ratio"] == "extreme_research_excluded"
    assert reasons["pb_ratio"] == "invalid_nonpositive_or_negative"


def test_relative_valuation_keeps_original_official_and_dcf_missing():
    row = {"symbol": "2330", "source_id": "twse", "provenance_id": "off1",
           "observed_at": "2026-03-01", "observed_date": "2026-03-01",
           "pe_ratio": 500, "pb_ratio": 2.8, "dividend_yield_percent": 0}
    report = analyze_specialists({"valuation": [row]}, "2330", "2026-03-08", "core", roles=["valuation"])[0]
    assert row["pe_ratio"] == 500 and report["metrics"]["pe_ratio"] is None
    assert report["metrics"]["dividend_yield_percent"] == 0
    assert report["metrics"]["dcf_value_per_share"] is None
    assert report["data_quality"]["pe_ratio"] == "extreme_research_excluded"
    assert "no_verified_fcf" in report["data_quality"]["dcf_value_per_share"]
    assert "pe_ratio" in report["missing_data"]
    assert not report["publication_authority"]


def test_valuation_feature_version_does_not_invalidate_other_b7_specialists():
    from intelligence_mart.specialists import (DEPENDENCIES, FEATURE_VERSION, MODEL_VERSION,
                                                VERSION, digest, specialist_versions)
    from intelligence_mart.specialist_runtime import _cache_identity
    assert (FEATURE_VERSION, VERSION) == ("2", "specialist-rules-v2")
    assert specialist_versions("valuation") == ("3", "specialist-rules-v3")
    sample = "sha256:" + "a" * 64
    for role in DEPENDENCIES:
        identity = _cache_identity("2330", role, sample)
        prior_feature, prior_engine = (specialist_versions(role) if role != "valuation"
                                       else (FEATURE_VERSION, VERSION))
        old_identity = digest({"cache_version": "deep-coverage-cache-v1", "symbol": "2330",
                               "role": role, "input_hash": sample,
                               "feature_version": prior_feature,
                               "engine_version": prior_engine, "model_version": MODEL_VERSION})
        assert (identity != old_identity) == (role == "valuation")
