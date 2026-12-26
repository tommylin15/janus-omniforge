import json
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "jobs/intelligence-mart"))
from intelligence_mart.analytics_reader import AnalyticsSnapshot, AnalyticsSnapshotReader, IcebergSnapshotReader
from intelligence_mart.specialists import (analyze_specialists, discounted_cash_flow, reverse_dcf,
                                         screening, risk_metrics, digest, validated_inputs)
from intelligence_mart.specialist_runtime import specialist_processor
from intelligence_mart.storage import load_core_datasets
from intelligence_mart.runtime import AnalysisExecution


def source():
    start = date(2026, 1, 1)
    prices = [{"symbol": "2330", "source_id": "twse", "provenance_id": f"p-{i}",
               "observed_at": str(start + timedelta(days=i)), "trade_date": str(start + timedelta(days=i)),
               "close": 100 + i, "volume_shares": 100000, "turnover_twd": 10000000}
              for i in range(121)]
    return {"ohlcv": prices, "events": [], "benchmark": [dict(r, symbol=None, benchmark_id="TAIEX", close=10000 + i)
                                                            for i, r in enumerate(prices)]}



def test_iceberg_snapshot_reader_preserves_exact_snapshot_semantics():
    class Arrow:
        def to_pylist(self):
            return [
                {"symbol": "2330", "trade_date": "2026-10-06", "close": 100, "provenance_id": "p1"},
                {"symbol": "2330", "trade_date": "2026-10-06", "close": None, "provenance_id": "p2"},
            ]

    class Scan:
        def plan_files(self):
            return [SimpleNamespace(length=120), SimpleNamespace(length=80)]
        def to_arrow(self):
            return Arrow()

    class Table:
        def schema(self):
            return SimpleNamespace(fields=[SimpleNamespace(name="symbol"), SimpleNamespace(name="trade_date")])
        def scan(self, **kwargs):
            assert kwargs["snapshot_id"] == 42
            assert kwargs["limit"] == 11
            assert "row_filter" in kwargs
            return Scan()

    class Catalog:
        def load_table(self, identifier):
            assert identifier == "core.ohlcv_v1"
            return Table()

    manifest = {
        "snapshot_id": "sha256:core",
        "iceberg_tables": {"core.ohlcv_v1": {"snapshot_id": 42}},
    }
    reader = IcebergSnapshotReader(Catalog())
    assert isinstance(reader, AnalyticsSnapshotReader)
    result = reader.read(manifest, ("2330",), core_snapshot_id="sha256:core", row_limit=10)
    assert result.core_snapshot_id == "sha256:core"
    assert len(result.datasets["ohlcv"]) == 2
    assert result.datasets["ohlcv"][1]["close"] is None
    assert result.datasets["ohlcv"][1]["provenance_id"] == "p2"
    assert result.datasets["ohlcv"][1]["__snapshot_id"] == 42
    assert result.telemetry["source"] == "pyiceberg"
    assert result.telemetry["core_snapshot_id"] == "sha256:core"
    assert result.telemetry["total_rows"] == 2
    assert result.telemetry["rows_by_dataset"] == {"ohlcv": 2}
    assert result.telemetry["scan_evidence"]["ohlcv"] == {
        "table_identifier": "core.ohlcv_v1", "snapshot_id": 42, "row_count": 2,
        "symbol_filter_applied": True, "planned_file_count": None, "planned_scan_bytes": None,
        "plan_diagnostics_enabled": False,
        "actual_gcs_read_bytes": None, "planning_error_code": None,
    }

    telemetry = {}
    assert load_core_datasets(Catalog(), manifest, ("2330",), row_limit=10, telemetry=telemetry) == result.datasets
    assert telemetry == result.telemetry
    with pytest.raises(ValueError, match="identity mismatch"):
        reader.read(manifest, ("2330",), core_snapshot_id="sha256:different", row_limit=10)


@pytest.mark.parametrize("manifest,identity,limit,message", [
    ({"snapshot_id": "core"}, "", 10, "core_snapshot_id is required"),
    ({}, "core", 10, "missing immutable snapshot identity"),
    ({"snapshot_id": "core"}, "core", 0, "row_limit must be positive"),
    ({"snapshot_id": "core", "iceberg_tables": {"core.ohlcv_v1": {}}}, "core", 10, "immutable snapshot ID"),
    ({"snapshot_id": "core", "iceberg_tables": {"private.ohlcv_v1": {"snapshot_id": 1}}}, "core", 10, "non-Core table"),
    ({"snapshot_id": "core", "datasets": {"ohlcv": [{}, {}]}}, "core", 1, "row limit exceeded"),
])
def test_snapshot_reader_rejects_invalid_fences_before_catalog_access(manifest, identity, limit, message):
    class Catalog:
        def load_table(self, identifier):
            raise AssertionError("invalid read must not access the catalog")
    with pytest.raises(ValueError, match=message):
        IcebergSnapshotReader(Catalog()).read(manifest, ("2330",), core_snapshot_id=identity, row_limit=limit)


def test_snapshot_reader_closes_catalog_engine():
    disposed = []
    reader = IcebergSnapshotReader(SimpleNamespace(engine=SimpleNamespace(dispose=lambda: disposed.append(True))))
    reader.close()
    assert disposed == [True]

def test_replay_is_deterministic_and_no_probabilities_are_invented():
    a = analyze_specialists(source(), "2330", "2026-05-01", "core")
    assert a == analyze_specialists(source(), "2330", "2026-05-01", "core")
    assert {r["role"] for r in a} == {"fundamental", "valuation", "quant", "risk", "event"}
    assert all(r["llm_api_tokens"] == 0 and not r["ceo_triggered"] and not r["publication_authority"] for r in a)
    assert next(r for r in a if r["role"] == "quant")["metrics"]["outperform_probability"] is None
    assert all(r["output_hash"] == digest({k: v for k, v in r.items() if k != "output_hash"}) for r in a)



@pytest.mark.parametrize("field", ["availability_at", "published_at", "observed_at", "record_at", "trade_date"])
def test_every_pit_timestamp_is_fenced(field):
    data = source()
    bad = dict(data["ohlcv"][-1], provenance_id="future", close=9999, **{field: "2026-05-02"})
    data["ohlcv"].append(bad)
    rows, _, rejected = validated_inputs(data, "2330", "2026-05-01", "core")
    assert bad not in rows["ohlcv"]
    assert rejected


@pytest.mark.parametrize("observed,accepted", [("2026-05-01T15:59:59Z", True), ("2026-05-01T16:00:00Z", False)])
def test_pit_fence_uses_taipei_end_of_day(observed, accepted):
    data = source()
    data["ohlcv"] = [dict(data["ohlcv"][-1], observed_at=observed)]
    rows, _, _ = validated_inputs(data, "2330", "2026-05-01", "core")
    assert bool(rows["ohlcv"]) is accepted


def test_event_update_does_not_change_price_role_inputs():
    before = {r["role"]: r for r in analyze_specialists(source(), "2330", "2026-05-01", "core")}
    data = source()
    data["events"] = [{"symbol": "2330", "source_id": "mops", "provenance_id": "e1", "severity": "high",
                       "published_at": "2026-05-01", "observed_at": "2026-05-01", "event_type": "earnings"}]
    after = {r["role"]: r for r in analyze_specialists(data, "2330", "2026-05-01", "core")}
    assert before["quant"] == after["quant"]
    assert before["risk"] == after["risk"]
    assert before["event"]["input_hash"] != after["event"]["input_hash"]
    assert after["event"]["metrics"]["max_severity"] == 75


def test_screening_does_not_create_deep_targets_and_has_stable_rank():
    rows = screening(source(), ["2330", "no-data"], "2026-05-01", "core")
    assert rows[0]["candidate_rank"] == 1
    assert rows[1]["candidate_rank"] is None
    assert all(r["llm_api_tokens"] == 0 for r in rows)
    data = source()
    data["financials"] = [{"symbol": "2330", "source_id": "unapproved", "value": 999}]
    assert screening(data, ["2330", "no-data"], "2026-05-01", "core") == rows


def test_screening_rank_compares_the_same_window_for_short_and_long_history():
    data = source()
    data["ohlcv"] += [dict(r, symbol="new") for r in data["ohlcv"][-21:]]
    rows = screening(data, ["2330", "new"], "2026-05-01", "core")
    assert rows[0]["screening_score"] == rows[1]["screening_score"]
    assert rows[0]["metrics"]["return_120d_percent"] is not None
    assert rows[1]["metrics"]["return_120d_percent"] is None


def test_dcf_reverse_dcf_and_invalid_assumptions():
    price = discounted_cash_flow(10, .1, .02, .08)
    assert reverse_dcf(price, 10, .1, .02) == pytest.approx(.08)
    with pytest.raises(ValueError):
        discounted_cash_flow(10, .02, .03, .08)
    with pytest.raises(ValueError):
        discounted_cash_flow(float("nan"), .1, .02, .08)


def test_screening_accepts_exactly_ten_percent_and_requests_discussion_above():
    from intelligence_mart.specialists import screening_quality
    good = {"latest_trade_date": "2026-05-01", "latest_close": 10,
            "latest_volume_shares": 0, "latest_turnover_twd": 0,
            "metrics": {f"return_{w}d_percent": None for w in (5, 20, 60, 120)}}
    bad = dict(good, latest_close=None)
    accepted = screening_quality([good] * 450 + [bad] * 50)
    assert accepted["eod"]["status"] == "accepted"
    assert accepted["eod"]["missing_ratio"] == .1
    poor = screening_quality([good] * 449 + [bad] * 51)
    assert poor["eod"]["status"] == "discussion_required"
    assert not poor["auto_fail"]
    assert accepted["history"]["120"]["status"] == "discussion_required"


def test_beta_joins_same_intervals_and_short_history_is_missing():
    result = risk_metrics({"a": 100, "c": 110}, {"a": 100, "b": 105, "c": 110})
    assert result["aligned_intervals"] == 0
    assert result["beta_120d"] is None
    assert result["volatility_annualized"] is None



class Store:
    def __init__(self): self.data = {}
    def create(self, name, data, kind):
        if name in self.data: return False
        self.data[name] = data
        return True
    def read(self, name):
        if name not in self.data: raise FileNotFoundError(name)
        return self.data[name]


def test_runtime_watch_only_held_only_overlap_off_market_and_exit(monkeypatch):
    stores = {"core": Store(), "mart": Store()}
    core = {"execution_id": "core-ex", "snapshot_id": "core", "datasets": source()}
    payload = json.dumps(core).encode()
    stores["core"].data["snapshot.json"] = payload
    options = {"analysis_as_of": "2026-05-01", "core_execution_id": "core-ex", "core_snapshot_id": "core",
               "core_snapshot_uri": "gs://core/snapshot.json", "core_snapshot_hash": "sha256:" + sha256(payload).hexdigest(),
               "schema_version": "1", "feature_version": "2", "model_version": "rules", "governance_snapshot_version": "1"}
    monkeypatch.setenv("MART_BUCKET", "mart")
    monkeypatch.setattr("intelligence_mart.specialist_runtime.load_market_membership",
                        lambda *args: {"symbols": ["2330"], "membership_version": "1", "analysis_as_of": "2026-05-01"})
    members = [{"symbol": "2330", "watchlisted": True, "held": False},
               {"symbol": "2330", "watchlisted": False, "held": True},
               {"symbol": "off-market", "watchlisted": False, "held": True}]
    monkeypatch.setattr("intelligence_mart.coverage.load_target_rows", lambda *args: members)
    monkeypatch.setattr(
        "intelligence_mart.specialist_runtime.iceberg_snapshot_reader_from_environment",
        lambda: (_ for _ in ()).throw(AssertionError("default Iceberg reader should not be constructed")),
    )

    readers = []
    class InjectedReader:
        def __init__(self):
            self.closed = False
            readers.append(self)
        def read(self, manifest, requested_symbols, *, core_snapshot_id, row_limit=250_000):
            assert manifest["snapshot_id"] == core_snapshot_id == "core"
            assert requested_symbols in {("2330",), ("2330", "off-market")}
            datasets = {name: [dict(row) for row in rows] for name, rows in manifest["datasets"].items()}
            rows_by_dataset = {name: len(rows) for name, rows in sorted(datasets.items())}
            return AnalyticsSnapshot(
                core_snapshot_id=core_snapshot_id,
                datasets=datasets,
                telemetry={"source": "injected-test", "core_snapshot_id": core_snapshot_id,
                           "rows_by_dataset": rows_by_dataset, "total_rows": sum(rows_by_dataset.values()),
                           "scan_evidence": {}},
            )
        def close(self):
            self.closed = True

    run = lambda identity: specialist_processor(
        AnalysisExecution(identity, "config", ("2330",), 0, options),
        None,
        store_factory=stores.__getitem__,
        reader_factory=InjectedReader,
    )
    first = run("ex1")
    assert first["specialist_count"] == 10
    assert first["screening_count"] == 0  # full-market screening runs separately
    assert first["publishable"] == 0
    assert first["model_training"] == "external_colab_only"
    assert "evaluation_output_hash" not in first
    assert "reconciliation_status" not in first
    assert readers and readers[-1].closed
    assert run("ex1") == {k: v for k, v in first.items() if k != "artifact_hash"}
    saved = json.loads(stores["mart"].read("executions/ex1/specialist-manifest.json"))
    assert saved["input_telemetry"]["source"] == "injected-test"
    assert saved["screening"] is None
    assert "user_id" not in json.dumps(saved)
    assert {r["symbol"] for r in saved["specialists"]} == {"2330", "off-market"}
    members.pop()
    second = run("ex2")
    assert second["specialist_count"] == 5
    assert readers[-1].closed
    assert json.loads(stores["mart"].read("executions/ex1/specialist-manifest.json")) == saved

    monkeypatch.setattr(InjectedReader, "read", lambda *args, **kwargs: AnalyticsSnapshot("different", {}, {}))
    with pytest.raises(RuntimeError, match="different Core snapshot"):
        run("ex3")
    assert readers[-1].closed
    assert "executions/ex3/specialist-manifest.json" not in stores["mart"].data

def test_screening_date_selects_its_snapshot_before_newer_demand_event():
    from intelligence_mart.specialist_runtime import latest_training_input
    cores = {
        name: json.dumps({'execution_id': name, 'analysis_as_of': day,
                          'snapshot_id': 'sha256:' + name, 'iceberg_tables': {'core.ohlcv_v1': {'snapshot_id': 1}}}).encode()
        for name, day in [('demand', '2026-10-29'), ('canonical', '2026-10-28')]
    }
    store = SimpleNamespace(bucket='dev-core',
        read=lambda name: cores[name.split('/')[1]],
        objects=lambda prefix: [{'name': f'executions/{name}/core-snapshot.json', 'updated': stamp}
                                for name, stamp in [('demand', '2026-10-29T06:00'), ('canonical', '2026-10-29T05:00')]])
    result = latest_training_input(store, date(2026, 10, 29), analysis_as_of='2026-10-28')
    assert result['executionId'] == 'canonical'
    assert result['analysisAsOf'] == '2026-10-28'
    assert latest_training_input(store, date(2026, 10, 29))['executionId'] == 'demand'
    with pytest.raises(ValueError, match='snapshot not ready'):
        latest_training_input(store, date(2026, 10, 29), analysis_as_of='2026-10-27')
