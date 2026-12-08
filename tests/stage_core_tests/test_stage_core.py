import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError


ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "jobs" / "ingestion-core"))

from ingestion_core.dq import merge_without_null_overwrite, semantic_zero, validate_ohlcv
from ingestion_core.stage import LocalObjectStore, StageWriter
from ingestion_core.iceberg_maintenance import _keep_snapshots, _protected_metadata
from packages.provenance import Provenance, content_hash
from ingestion_core.__main__ import (_coverage_status, _core_ready_event, _full_market_eod_ready,
                                     _empty_is_nonfatal, _fetch_source, _limit_response,
                                     _requested_dates, _should_collect, _skip_symbol_adapter_for_500,
                                     consume_queued_collection, run_scheduled_collection)
from ingestion_core import CollectionConfig, ExecutionStatus, SQLiteControlPlane, Stock
from ingestion_core.adapters import SourceResponse


class StageWriterTests(unittest.TestCase):
    def provenance(self, payload: bytes) -> Provenance:
        return Provenance(
            provenance_id="prov-1",
            source_id="twse",
            source_url="https://example.twse.test/api?api_key=secret#fragment",
            dataset_id="ohlcv",
            observed_at=datetime(2026, 8, 25, tzinfo=timezone.utc),
            published_at=None,
            fetched_at=datetime(2026, 8, 25, 1, tzinfo=timezone.utc),
            content_hash=content_hash(payload),
            quality_details={"rows": 1},
        )

    def test_raw_sidecar_manifest_and_idempotent_reuse(self):
        payload = b'{"symbol":"2330"}'
        with tempfile.TemporaryDirectory() as directory:
            writer = StageWriter(LocalObjectStore(Path(directory)))
            first = writer.write_raw(
                payload=payload,
                media_type="application/json",
                extension="json",
                execution_id="exec-1",
                provenance=self.provenance(payload),
            )
            second = writer.write_raw(
                payload=payload,
                media_type="application/json",
                extension="json",
                execution_id="exec-2",
                provenance=self.provenance(payload),
            )
            self.assertFalse(first.reused)
            self.assertTrue(second.reused)
            self.assertEqual(first.object_name, second.object_name)
            self.assertTrue((Path(directory) / second.manifest_name).exists())
            sidecar = json.loads((Path(directory) / first.sidecar_name).read_text(encoding="utf-8"))
            self.assertEqual(sidecar["provenance"]["source_url"], "https://example.twse.test/api")
            self.assertNotIn("secret", json.dumps(sidecar))

    def test_quarantine_writes_payload_and_violations(self):
        payload = b"bad,csv"
        with tempfile.TemporaryDirectory() as directory:
            writer = StageWriter(LocalObjectStore(Path(directory)))
            prefix = writer.quarantine(
                payload=payload,
                media_type="text/csv",
                extension="csv",
                execution_id="exec-1",
                provenance=self.provenance(payload),
                violations=[{"code": "SCHEMA_DRIFT", "field": "x", "message": "unexpected"}],
            )
            self.assertTrue((Path(directory) / prefix / "payload.csv").exists())
            self.assertTrue((Path(directory) / prefix / "violations.json").exists())

    def test_payload_hash_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = StageWriter(LocalObjectStore(Path(directory)))
            with self.assertRaises(ValueError):
                writer.write_raw(
                    payload=b"changed",
                    media_type="application/json",
                    extension="json",
                    execution_id="exec-1",
                    provenance=self.provenance(b"original"),
                )

    def test_execution_scoped_stage_is_cleaned_only_after_core_commit(self):
        payload = b'{"symbol":"2330"}'
        with tempfile.TemporaryDirectory() as directory:
            store = LocalObjectStore(Path(directory))
            writer = StageWriter(store)
            staged = writer.write_raw(payload=payload, media_type="application/json", extension="json",
                                      execution_id="exec-1", provenance=self.provenance(payload), execution_scoped=True)
            self.assertTrue(Path(directory, staged.object_name).exists())
            self.assertEqual(writer.cleanup_committed_execution("exec-1"), {"committed": False, "deleted": 0})
            self.assertTrue(Path(directory, staged.object_name).exists())
            writer.mark_core_committed("exec-1", stage_results=(staged,))
            result = writer.cleanup_committed_execution("exec-1")
            self.assertEqual(result, {"committed": True, "deleted": 2})
            # Execution metadata is retired; content-addressed raw may still
            # belong to another execution and is removed by Stage 48h TTL.
            self.assertTrue(Path(directory, staged.object_name).exists())
            self.assertFalse(Path(directory, staged.sidecar_name).exists())
            self.assertFalse(Path(directory, staged.manifest_name).exists())

    def test_execution_scoped_payload_reuse_keeps_distinct_manifest_provenance(self):
        payload = b'{"symbol":"2330"}'
        with tempfile.TemporaryDirectory() as directory:
            store = LocalObjectStore(Path(directory))
            writer = StageWriter(store)
            first = writer.write_raw(
                payload=payload, media_type="application/json", extension="json",
                execution_id="exec-a", provenance=self.provenance(payload),
                execution_scoped=True)
            from dataclasses import replace
            other = replace(self.provenance(payload), provenance_id="prov-b")
            second = writer.write_raw(
                payload=payload, media_type="application/json", extension="json",
                execution_id="exec-b", provenance=other, execution_scoped=True)
            self.assertFalse(first.reused)
            self.assertTrue(second.reused)
            self.assertEqual(first.object_name, second.object_name)
            self.assertTrue(first.object_name.startswith("raw/twse/ohlcv/"))
            self.assertNotEqual(first.manifest_name, second.manifest_name)
            self.assertNotEqual(first.sidecar_name, second.sidecar_name)
            self.assertEqual(store.read(first.object_name), payload)
            self.assertEqual(json.loads(store.read(first.manifest_name))["provenance"]["provenance_id"], "prov-1")
            self.assertEqual(json.loads(store.read(second.manifest_name))["provenance"]["provenance_id"], "prov-b")
            writer.mark_core_committed("exec-a", stage_results=(first,))
            self.assertEqual(writer.cleanup_committed_execution("exec-a")["deleted"], 2)
            self.assertEqual(store.read(second.object_name), payload)
            self.assertTrue(Path(directory, second.manifest_name).exists())

    def test_shared_payload_is_not_reused_for_distinct_source_or_day(self):
        from dataclasses import replace
        from datetime import timedelta
        payload = b'{"symbol":"2330"}'
        with tempfile.TemporaryDirectory() as directory:
            writer = StageWriter(LocalObjectStore(Path(directory)))
            base = self.provenance(payload)
            first = writer.write_raw(payload=payload, media_type="application/json",
                                     extension="json", execution_id="a", provenance=base,
                                     execution_scoped=True)
            second = writer.write_raw(payload=payload, media_type="application/json",
                                      extension="json", execution_id="b",
                                      provenance=replace(base, source_id="tpex"),
                                      execution_scoped=True)
            third = writer.write_raw(payload=payload, media_type="application/json",
                                     extension="json", execution_id="c",
                                     provenance=replace(base, observed_at=base.observed_at + timedelta(days=1)),
                                     execution_scoped=True)
            self.assertEqual(len({first.object_name, second.object_name, third.object_name}), 3)
            self.assertFalse(second.reused)
            self.assertFalse(third.reused)

    def test_failed_execution_without_commit_fence_is_preserved(self):
        payload = b'{"symbol":"2330"}'
        with tempfile.TemporaryDirectory() as directory:
            store = LocalObjectStore(Path(directory))
            writer = StageWriter(store)
            staged = writer.write_raw(payload=payload, media_type="application/json", extension="json",
                                      execution_id="exec-failed", provenance=self.provenance(payload), execution_scoped=True)
            self.assertEqual(writer.cleanup_committed_execution("exec-failed"), {"committed": False, "deleted": 0})
            self.assertTrue(Path(directory, staged.object_name).exists())

    def test_retention_candidates_require_success_and_core_commit_fence(self):
        payload = b'{"symbol":"2330"}'
        with tempfile.TemporaryDirectory() as directory:
            control = SQLiteControlPlane(Path(directory) / "control.db")
            control.upsert_stock(Stock("2330", "TSMC", "TWSE"))
            control.put_collection_config(CollectionConfig("ohlcv", "ohlcv", ("twse",), frozenset({"symbol"})), ("2330",))
            execution = control.enqueue_collection("ohlcv", ("2330",))
            control.transition_execution(execution.execution_id, ExecutionStatus.RUNNING)
            control.transition_execution(execution.execution_id, ExecutionStatus.SUCCEEDED)
            control.connection.execute("UPDATE executions SET finished_at='2026-01-01T00:00:00+00:00' WHERE execution_id=?", (execution.execution_id,))
            control.connection.commit()
            store = LocalObjectStore(Path(directory) / "stage")
            writer = StageWriter(store)
            staged = writer.write_raw(payload=payload, media_type="application/json", extension="json", execution_id=execution.execution_id, provenance=self.provenance(payload), execution_scoped=True)
            writer.mark_core_committed(execution.execution_id, stage_results=(staged,))
            candidate = control.cleanup_candidates(before=datetime(2026, 2, 1, tzinfo=timezone.utc))[0]
            self.assertEqual(writer.cleanup_committed_execution(candidate), {"committed": True, "deleted": 2})
            control.close()

    def test_scheduled_runtime_persists_execution_and_honors_disable(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "control.db"
            control = SQLiteControlPlane(database)
            control.upsert_stock(Stock("2330", "TSMC", "TWSE"))
            control.put_collection_config(CollectionConfig("first-batch", "ohlcv", ("twse",), frozenset({"symbol"})), ("2330",))
            control.close()

            def repository():
                return SQLiteControlPlane(database)

            with patch("ingestion_core.__main__.datetime") as clock:
                clock.now.return_value = datetime(2026, 8, 30, 9, tzinfo=timezone.utc)
                with patch.dict("os.environ", {"INGESTION_DATE": "2026-08-28"}):
                    with patch("ingestion_core.__main__._control_plane", repository), patch("ingestion_core.__main__.collect_stage", return_value={"component": "ingestion-core"}) as collect:
                        self.assertEqual(run_scheduled_collection()["status"], "succeeded")
            control = SQLiteControlPlane(database)
            persisted = control.list_executions()[0]
            self.assertEqual(persisted.status, ExecutionStatus.SUCCEEDED)
            self.assertEqual(collect.call_args.kwargs["trace_id"], persisted.trace_id)
            control.put_admin_setting("schedule", {"time": "08:00", "enabled": False}, actor="operator")
            control.close()
            with patch("ingestion_core.__main__._control_plane", repository):
                self.assertEqual(run_scheduled_collection()["status"], "disabled")

    def test_replay_date_resolution_supports_single_day_and_bounded_range(self):
        holidays = {date(2026, 8, 24)}
        self.assertEqual(_requested_dates(today=date(2026, 8, 26), holidays=holidays, single="2026-08-24"), (date(2026, 8, 21),))
        self.assertEqual(_requested_dates(today=date(2026, 8, 26), holidays=set(), start="2026-08-24", end="2026-08-25"), (date(2026, 8, 24), date(2026, 8, 25)))
        with self.assertRaises(ValueError):
            _requested_dates(today=date(2026, 8, 26), holidays=set(), start="2026-08-25")

    def test_market_eod_date_resolution_before_and_after_cutoff(self):
        self.assertEqual(_requested_dates(today=date(2026, 10, 22), holidays=set()),
                         (date(2026, 10, 21),))
        self.assertEqual(_requested_dates(today=date(2026, 10, 22), holidays=set(), after_eod=True),
                         (date(2026, 10, 22),))
        # On a weekend / holiday the last real session remains the reference.
        self.assertEqual(_requested_dates(today=date(2026, 10, 24), holidays=set(), after_eod=True),
                         (date(2026, 10, 23),))
        self.assertEqual(_requested_dates(today=date(2026, 10, 22), holidays=set(),
                                          single="2026-10-20", after_eod=True),
                         (date(2026, 10, 20),))

    def test_full_market_eod_ready_requires_both_markets_same_session(self):
        rows = [
            {"date": "2026-10-21", "dataset": "ohlcv", "market": market,
             "received_count": count, "coverage_accepted": True,
             "snapshot_id": 123, "status": "complete"}
            for market, count in (("TWSE", 900), ("TPEX", 700))]
        self.assertTrue(_full_market_eod_ready(rows, "2026-10-21"))
        self.assertFalse(_full_market_eod_ready(rows, "2026-10-22"))
        self.assertFalse(_full_market_eod_ready(rows[:1], "2026-10-21"))
        self.assertFalse(_full_market_eod_ready(rows + [rows[0]], "2026-10-21"))
        self.assertFalse(_full_market_eod_ready([{**rows[0], "received_count": 0}, rows[1]], "2026-10-21"))
        self.assertFalse(_full_market_eod_ready([rows[0], {**rows[1], "coverage_accepted": False}], "2026-10-21"))
        self.assertFalse(_full_market_eod_ready([rows[0], {**rows[1], "snapshot_id": None}], "2026-10-21"))

    def test_core_manifest_never_promotes_newer_roster_date_to_missing_eod(self):
        with patch("ingestion_core.__main__.GcsObjectStore") as store:
            common = dict(core_bucket="core", execution_id="run-001", config_id="batch",
                          analysis_as_of="2026-10-21",
                          iceberg_tables={"core.ohlcv_v1": {"rows": 10, "snapshot_id": 123}},
                          symbols=("2330",), market="market", scope_as_of="2026-10-22")
            self.assertIsNone(_core_ready_event(**common, ohlcv_eod_ready=True))
            self.assertIsNone(_core_ready_event(**{**common, "scope_as_of": "2026-10-21"},
                                                 ohlcv_eod_ready=False))
            store.assert_not_called()

    def test_verified_same_day_core_manifest_preserves_eod_date(self):
        with patch("ingestion_core.__main__.GcsObjectStore") as store:
            store.return_value.create.return_value = True
            event = _core_ready_event(core_bucket="core", execution_id="run-001",
                config_id="batch", analysis_as_of="2026-10-22",
                iceberg_tables={"core.ohlcv_v1": {"rows": 10, "snapshot_id": 123}},
                symbols=("2330",), market="market", scope_as_of="2026-10-22",
                ohlcv_eod_ready=True)
            self.assertEqual(event["analysisAsOf"], "2026-10-22")
            self.assertEqual(event["scopes"][0]["symbols"], ["2330"])
            store.return_value.create.assert_called_once()
            written = json.loads(store.return_value.create.call_args.args[1])
            self.assertEqual(written["analysis_as_of"], "2026-10-22")

    def test_selected_symbol_filter_is_applied_before_stage(self):
        response = SourceResponse(
            rows=(
                {"symbol": "2330", "close": "100"},
                {"symbol": "1102", "close": "20"},
                {"symbol": "9999", "close": "1"},
            ),
            raw_payload=b"full-market-payload",
        )
        limited = _limit_response(response, ("2330", "1102"))
        self.assertEqual([row["symbol"] for row in limited.rows], ["2330", "1102"])
        self.assertNotIn(b"full-market-payload", limited.raw_payload or b"")

    def test_sparse_financial_and_event_sources_allow_empty_windows(self):
        self.assertTrue(_empty_is_nonfatal("finmind"))
        self.assertTrue(_empty_is_nonfatal("twse-events"))

    def test_effective_500_never_uses_symbol_scoped_adapter(self):
        class Adapter:
            batch_scope = "symbol"

        self.assertTrue(_skip_symbol_adapter_for_500(Adapter(), True))
        self.assertFalse(_skip_symbol_adapter_for_500(Adapter(), False))
        self.assertFalse(_skip_symbol_adapter_for_500(object(), True))

    def test_market_coverage_status_preserves_partial_and_blocked_states(self):
        self.assertEqual(_coverage_status([{"status": "complete"}], True), "complete")
        self.assertEqual(_coverage_status([{"status": "partial"}], True), "partial")
        self.assertEqual(_coverage_status([{"status": "blocked"}], True), "partial")
        self.assertEqual(_coverage_status([{"status": "failed"}], True), "failed")
        self.assertEqual(_coverage_status([], False), "not_applicable")

    def test_partial_market_coverage_finishes_without_publishing_ready_event(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "control.db"
            control = SQLiteControlPlane(database)
            control.upsert_stock(Stock("2330", "台積電", "TWSE"))
            control.put_collection_config(
                CollectionConfig("first-batch", "ohlcv", ("twse",), frozenset({"symbol"})),
                ("2330",),
            )
            queued = control.enqueue_collection("first-batch")
            control.close()

            with patch("ingestion_core.__main__._control_plane", lambda: SQLiteControlPlane(database)), \
                 patch("ingestion_core.__main__.collect_stage", return_value={
                     "coverage_status": "partial",
                     "ready_event": {"eventType": "core.dataset.ready.v1"},
                 }):
                result = consume_queued_collection()

            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["mart_trigger"]["status"], "not_required")
            control = SQLiteControlPlane(database)
            try:
                self.assertEqual(control.get_execution(queued.execution_id).status, ExecutionStatus.PARTIAL)
                self.assertEqual(control.connection.execute("SELECT count(*) FROM executions").fetchone()[0], 1)
                self.assertEqual(control.connection.execute("SELECT count(*) FROM core_ready_events").fetchone()[0], 0)
            finally:
                control.close()

    def test_freshness_guard_skips_committed_targets_and_uses_finmind_only_as_fallback(self):
        control = SQLiteControlPlane()
        try:
            target = date(2026, 8, 28)
            observed = datetime(2026, 8, 28, tzinfo=timezone.utc)
            self.assertEqual(_should_collect("mops", "mops", "financials", ("2330",), target, control), (True, "missing_target"))
            control.advance_cursor("mops:financials:market", observed, successful=True)
            self.assertEqual(_should_collect("finmind", "finmind", "financials", ("2330",), target, control), (False, "official_source_fresh"))
            self.assertEqual(_should_collect("mops", "mops", "financials", (), target, control), (False, "already_fresh"))
            self.assertEqual(_should_collect("finmind", "finmind", "financials", ("2330",), target, control, force=True), (True, "forced"))
            control.advance_cursor(
                "tpex:financing:market",
                observed,
                successful=True,
                coverage={"date": "2026-08-28", "market": "TPEX", "expected": ["6488"], "received": [], "coverage_accepted": False},
            )
            self.assertEqual(_should_collect("tpex", "tpex", "financing", (), target, control), (True, "missing_target"))
            control.advance_cursor(
                "twse:financing:market",
                observed,
                successful=True,
                coverage={"date": "2026-08-28", "market": "TWSE", "expected": ["2330"], "received": ["2330"], "coverage_accepted": True},
            )
            self.assertEqual(_should_collect("twse", "twse", "financing", (), target, control), (False, "already_fresh"))
        finally:
            control.close()
        self.assertFalse(_empty_is_nonfatal("twse-valuation"))

    def test_source_fetch_retries_transient_errors_once(self):
        response = SourceResponse(rows=())
        for error in (json.JSONDecodeError("bad JSON", "", 0),
                      HTTPError("https://example.test", 503, "unavailable", {}, None)):
            with self.subTest(error=type(error).__name__):
                adapter = SimpleNamespace(fetch=Mock(side_effect=[error, response]))
                with patch("ingestion_core.__main__.sleep") as pause:
                    self.assertIs(_fetch_source(adapter, object()), response)
                self.assertEqual(adapter.fetch.call_count, 2)
                pause.assert_called_once_with(1)

        adapter = SimpleNamespace(fetch=Mock(side_effect=HTTPError("https://example.test", 403, "forbidden", {}, None)))
        with patch("ingestion_core.__main__.sleep") as pause, self.assertRaises(HTTPError):
            _fetch_source(adapter, object())
        self.assertEqual(adapter.fetch.call_count, 1)
        pause.assert_not_called()


class CoreDqTests(unittest.TestCase):
    def valid_row(self):
        return {
            "symbol": "2330",
            "market": "TWSE",
            "trade_date": "2026-08-25",
            "open": "1000",
            "high": "1030",
            "low": "995",
            "close": "1020",
            "volume_shares": 0,
            "turnover_twd": 0,
            "change_percent": "12.5",
            "source_id": "twse",
            "observed_at": "2026-08-25T06:00:00Z",
        }

    def test_extreme_move_is_retained_with_warning(self):
        result = validate_ohlcv([self.valid_row()], analysis_as_of=date(2026, 8, 25))
        self.assertEqual(len(result.accepted), 1)
        self.assertEqual(result.accepted[0]["volume_shares"], Decimal("0"))
        self.assertEqual(result.warnings[0][1].code, "EXTREME_MOVE_REVIEW")

    def test_duplicate_schema_drift_and_future_date_are_quarantined(self):
        row = self.valid_row()
        duplicate = self.valid_row() | {"unexpected": 1}
        result = validate_ohlcv([row, duplicate], analysis_as_of=date(2026, 8, 24))
        codes = {violation.code for _, violations in result.quarantined for violation in violations}
        self.assertTrue({"FUTURE_DATE", "DUPLICATE", "SCHEMA_DRIFT"}.issubset(codes))

    def test_null_does_not_overwrite_and_zero_is_semantic(self):
        self.assertEqual(merge_without_null_overwrite({"close": 10}, {"close": None})["close"], 10)
        self.assertEqual(semantic_zero(0, "volume_shares"), 0)
        with self.assertRaises(ValueError):
            semantic_zero(0, "close")

    def test_price_range_and_type_fail(self):
        row = self.valid_row() | {"high": "900", "close": "not-a-number"}
        result = validate_ohlcv([row], analysis_as_of=date(2026, 8, 25))
        codes = {violation.code for violation in result.quarantined[0][1]}
        self.assertIn("TYPE", codes)
        self.assertIn("PRICE_RANGE", codes)


class IcebergSchemaTests(unittest.TestCase):
    def test_ohlcv_schema_has_stable_ids_and_bounded_partitions(self):
        schema = json.loads((ROOT / "jobs/ingestion-core/schemas/core/ohlcv.v1.json").read_text())
        ids = [field["id"] for field in schema["schema"]["fields"]]
        self.assertEqual(len(ids), len(set(ids)))
        transforms = {field["transform"] for field in schema["partition-spec"]}
        self.assertEqual(transforms, {"month", "bucket[32]"})
        self.assertEqual(schema["format-version"], 2)

    def test_first_phase_core_catalog_is_complete_and_versioned(self):
        catalog = json.loads((ROOT / "jobs/ingestion-core/schemas/core/catalog.v1.json").read_text())
        self.assertEqual(
            set(catalog["tables"]),
            {"valuation_v1", "institutional_v1", "financials_v1", "events_v1", "market_activity_v1", "benchmark_v1"},
        )
        for table in catalog["tables"].values():
            self.assertIn("provenance_id", table["required_fields"])
            self.assertIn("execution_id", table["required_fields"])
            self.assertTrue(table["partitions"])
        self.assertEqual(catalog["evolution"]["snapshots"], "immutable")


class IcebergMaintenanceTests(unittest.TestCase):
    def test_only_current_survives_referenced_and_recent_historical_snapshots(self):
        timestamps = ["2026-09-20T10:00:00Z", "2026-09-20T11:00:00Z",
                      "2026-09-21T10:00:00Z", "2026-09-21T11:00:00Z",
                      "2026-09-27T11:00:00Z", "2026-09-27T12:00:00Z"]
        snapshots = [SimpleNamespace(snapshot_id=index + 1,
                                     timestamp_ms=int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000))
                     for index, value in enumerate(timestamps)]
        table = SimpleNamespace(snapshots=lambda: snapshots, current_snapshot=lambda: snapshots[-1],
                                metadata=SimpleNamespace(refs={"main": SimpleNamespace(snapshot_id=6)}))
        keep = _keep_snapshots(table, {1}, datetime(2026, 9, 27, 13, tzinfo=timezone.utc))
        self.assertEqual(keep, {6})
        self.assertEqual(_keep_snapshots(table, {999}, datetime(2026, 9, 27, tzinfo=timezone.utc)), {6})

    def test_protects_current_catalog_log_but_not_historical_report_metadata(self):
        prefix = "gs://dev-core/warehouse/financials_v1/metadata/"
        table = SimpleNamespace(
            metadata_location=prefix + "current.metadata.json",
            metadata=SimpleNamespace(metadata_log=[SimpleNamespace(metadata_file=prefix + "previous.metadata.json")]),
        )
        self.assertEqual(_protected_metadata(table, "dev-core", {prefix + "pinned.metadata.json"}), {
            "warehouse/financials_v1/metadata/current.metadata.json",
            "warehouse/financials_v1/metadata/previous.metadata.json",
        })
        table.metadata_location = "gs://other-bucket/metadata.json"
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            _protected_metadata(table, "dev-core", set())


if __name__ == "__main__":
    unittest.main()
