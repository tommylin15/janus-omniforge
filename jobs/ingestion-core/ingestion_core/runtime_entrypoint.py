"""Cloud Run entrypoint with bounded, secret-safe failure diagnostics."""

from __future__ import annotations

import json
import os
import sys
from time import monotonic, sleep
from typing import Any

from .__main__ import _control_plane, _trigger_mart, consume_queued_collection, run_scheduled_collection


CONTROL_MIGRATION_PRIVATE_STOCK_MASTER_READ = "030_private_stock_master_read"
CONTROL_MIGRATION_PORTFOLIO_MARKET_COVERAGE = "031_portfolio_market_coverage"
CONTROL_MIGRATION_LIQUID_500 = "032_liquid_500"
CONTROL_MIGRATION_BATCH_CONTROLLER = "037_batch_controller"
CONTROL_MIGRATIONS = {
    CONTROL_MIGRATION_PRIVATE_STOCK_MASTER_READ,
    CONTROL_MIGRATION_PORTFOLIO_MARKET_COVERAGE,
    CONTROL_MIGRATION_LIQUID_500,
    CONTROL_MIGRATION_BATCH_CONTROLLER,
}
ANALYSIS_REPLAY_RETRIGGER_SECONDS = 60


def _apply_private_stock_master_read(cursor: Any) -> None:
    cursor.execute(
        "GRANT USAGE ON SCHEMA control TO janus_private_api, janus_private_pipeline"
    )
    cursor.execute(
        "GRANT SELECT ON control.stock_master TO janus_private_api, janus_private_pipeline"
    )
    cursor.execute(
        """SELECT
            has_schema_privilege('janus_private_api', 'control', 'USAGE'),
            has_table_privilege('janus_private_api', 'control.stock_master', 'SELECT'),
            has_schema_privilege('janus_private_pipeline', 'control', 'USAGE'),
            has_table_privilege('janus_private_pipeline', 'control.stock_master', 'SELECT')"""
    )
    privileges = cursor.fetchone()
    if privileges is None or not all(bool(value) for value in privileges):
        raise RuntimeError("private stock-master ACL verification failed")


def _apply_portfolio_market_coverage(cursor: Any) -> None:
    cursor.execute("SET LOCAL ROLE janus_control")
    cursor.execute(
        """CREATE OR REPLACE FUNCTION control.request_portfolio_market_coverage(requested_symbols text[])
        RETURNS TABLE(symbol text)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $function$
          WITH eligible AS (
            SELECT sm.symbol, cc.config_id
            FROM control.stock_master AS sm
            JOIN control.collection_configs AS cc
              ON cc.market = sm.market
            WHERE sm.enabled
              AND sm.market = 'TWSE'
              AND cc.market = 'TWSE'
              AND cc.enabled
              AND cc.collection_enabled
              AND cc.dataset_id = 'ohlcv'
              AND cc.batch_scope = 'symbol'
              AND cc.coverage_tier <> 'core_focus'
              AND sm.symbol = ANY(requested_symbols)
          ),
          inserted AS (
            INSERT INTO control.collection_symbols(config_id, symbol)
            SELECT config_id, symbol
            FROM eligible
            ON CONFLICT (config_id, symbol) DO NOTHING
            RETURNING symbol
          )
          SELECT DISTINCT eligible.symbol
          FROM eligible
          ORDER BY eligible.symbol
        $function$"""
    )
    cursor.execute(
        "REVOKE ALL ON FUNCTION control.request_portfolio_market_coverage(text[]) FROM PUBLIC"
    )
    cursor.execute(
        "GRANT EXECUTE ON FUNCTION control.request_portfolio_market_coverage(text[]) TO janus_private_pipeline"
    )
    cursor.execute(
        """SELECT
            has_function_privilege(
              'janus_private_pipeline',
              'control.request_portfolio_market_coverage(text[])',
              'EXECUTE'
            ),
            EXISTS (
              SELECT 1
              FROM pg_proc AS p
              JOIN pg_namespace AS n ON n.oid = p.pronamespace
              JOIN pg_roles AS r ON r.oid = p.proowner
              WHERE n.nspname = 'control'
                AND p.proname = 'request_portfolio_market_coverage'
                AND p.prosecdef
                AND r.rolname = 'janus_control'
            )"""
    )
    privileges = cursor.fetchone()
    if privileges is None or not all(bool(value) for value in privileges):
        raise RuntimeError("portfolio market coverage ACL verification failed")


def _apply_liquid_500(cursor: Any) -> None:
    cursor.execute("SET LOCAL ROLE janus_control")
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS control.liquid_500_versions (
          version bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          week_start date NOT NULL,
          effective_from timestamptz NOT NULL UNIQUE,
          reason text NOT NULL CHECK (btrim(reason) <> ''),
          actor text NOT NULL CHECK (btrim(actor) <> ''),
          source_snapshot jsonb NOT NULL CHECK (jsonb_typeof(source_snapshot) = 'object'),
          created_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS control.liquid_500_members (
          version bigint NOT NULL REFERENCES control.liquid_500_versions(version) ON DELETE RESTRICT,
          rank integer NOT NULL CHECK (rank BETWEEN 1 AND 500),
          symbol text NOT NULL REFERENCES control.stock_master(symbol) ON DELETE RESTRICT,
          volume_shares bigint,
          turnover_twd numeric(24,2),
          manual_override boolean NOT NULL DEFAULT false,
          PRIMARY KEY (version, symbol),
          UNIQUE (version, rank),
          CHECK (volume_shares IS NULL OR volume_shares >= 0),
          CHECK (turnover_twd IS NULL OR turnover_twd >= 0)
        )"""
    )
    cursor.execute(
        "GRANT SELECT, INSERT ON control.liquid_500_versions, control.liquid_500_members TO janus_web_control"
    )
    cursor.execute(
        "GRANT USAGE, SELECT ON SEQUENCE control.liquid_500_versions_version_seq TO janus_web_control"
    )
    cursor.execute(
        "GRANT SELECT ON control.liquid_500_versions, control.liquid_500_members TO janus_private_api"
    )
    cursor.execute(
        "INSERT INTO control.schema_migrations(version) VALUES ('032_liquid_500') ON CONFLICT DO NOTHING"
    )
    cursor.execute(
        """SELECT
          has_table_privilege('janus_web_control', 'control.liquid_500_versions', 'INSERT'),
          has_table_privilege('janus_web_control', 'control.liquid_500_members', 'INSERT'),
          has_table_privilege('janus_private_api', 'control.liquid_500_versions', 'SELECT'),
          has_table_privilege('janus_private_api', 'control.liquid_500_members', 'SELECT'),
          EXISTS (SELECT 1 FROM control.schema_migrations WHERE version = '032_liquid_500')"""
    )
    privileges = cursor.fetchone()
    if privileges is None or not all(bool(value) for value in privileges):
        raise RuntimeError("liquid-500 schema and ACL verification failed")


def _run_control_migration(name: str) -> dict[str, Any]:
    """Apply one allow-listed control-owner migration used by portfolio completeness."""
    if name not in CONTROL_MIGRATIONS:
        raise ValueError("unsupported control migration")
    control = _control_plane()
    try:
        with control.connection.transaction(), control.connection.cursor() as cursor:
            if name == CONTROL_MIGRATION_PRIVATE_STOCK_MASTER_READ:
                _apply_private_stock_master_read(cursor)
            elif name == CONTROL_MIGRATION_PORTFOLIO_MARKET_COVERAGE:
                _apply_portfolio_market_coverage(cursor)
            elif name == CONTROL_MIGRATION_LIQUID_500:
                _apply_liquid_500(cursor)
            elif name == CONTROL_MIGRATION_BATCH_CONTROLLER:
                from pathlib import Path
                path = Path(__file__).resolve().parents[3] / "infra/postgres/migrations/037_batch_controller.sql"
                sql = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                                if not line.startswith("\\") and line not in {"BEGIN;", "COMMIT;"})
                cursor.execute(sql)
    finally:
        control.close()
    return {
        "component": "ingestion-core",
        "status": "succeeded",
        "operation": "control_migration",
        "migration": name,
    }


def _run_analysis_replay(config_id: str, symbols: tuple[str, ...], *, timeout_seconds: int = 900) -> dict[str, Any]:
    """Replay one analysis from the latest immutable successful Core snapshot and wait for Mart."""
    if not config_id or len(config_id) > 80 or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for character in config_id):
        raise ValueError("invalid analysis replay config")
    if not symbols or len(symbols) > 50 or any(not symbol or len(symbol) > 20 for symbol in symbols):
        raise ValueError("analysis replay requires 1..50 bounded symbols")
    if not 30 <= timeout_seconds <= 1800:
        raise ValueError("analysis replay timeout must be 30..1800 seconds")
    control = _control_plane()
    try:
        execution = control.enqueue_analysis(config_id, symbols)
        trigger = _trigger_mart(execution.execution_id, delay_seconds=0)
        if trigger.get("status") != "accepted":
            raise RuntimeError(f"Mart trigger was not accepted: {trigger.get('status', 'unknown')}")
        started = monotonic()
        deadline = started + timeout_seconds
        next_trigger_at = started + ANALYSIS_REPLAY_RETRIGGER_SECONDS
        mart_triggers = 1
        while True:
            now = monotonic()
            if now >= deadline:
                break
            current = control.get_execution(execution.execution_id)
            if current.status.value == "succeeded":
                reports = control.list_mart_reports(filters={"execution_id": execution.execution_id}, limit=51)
                if not reports:
                    raise RuntimeError("succeeded Mart replay has no publication index rows")
                return {
                    "component": "ingestion-core",
                    "status": "succeeded",
                    "operation": "analysis_replay",
                    "analysis_execution_id": execution.execution_id,
                    "config_id": config_id,
                    "symbols": list(symbols),
                    "reports": len(reports),
                    "analysis_outcomes": sorted({str(report["analysis_outcome"]) for report in reports}),
                    "publication_statuses": sorted({str(report["publication_status"]) for report in reports}),
                    "mart_trigger": "accepted",
                    "mart_triggers": mart_triggers,
                }
            if current.status.value in {"failed", "partial"}:
                raise RuntimeError(f"Mart replay ended in {current.status.value}")
            if current.status.value in {"queued", "retrying"} and now >= next_trigger_at:
                retrigger = _trigger_mart(execution.execution_id, delay_seconds=0)
                if retrigger.get("status") == "accepted":
                    mart_triggers += 1
                next_trigger_at = now + ANALYSIS_REPLAY_RETRIGGER_SECONDS
            sleep(5)
        raise TimeoutError("Mart replay did not finish within the bounded acceptance window")
    finally:
        control.close()


def _failure_details(error: Exception) -> list[dict[str, str]]:
    """Return only allow-listed aggregate failure fields from collect_stage()."""
    if not isinstance(error, RuntimeError):
        return []
    try:
        payload = json.loads(str(error))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    failures = payload.get("failures") if isinstance(payload, dict) else None
    if not isinstance(failures, list):
        return []
    result: list[dict[str, str]] = []
    for item in failures[:20]:
        if not isinstance(item, dict):
            continue
        safe = {
            key: str(item[key])[:80]
            for key in ("dataset", "date", "error")
            if item.get(key) is not None
        }
        if safe:
            result.append(safe)
    return result


def main() -> None:
    started = monotonic()
    try:
        maintenance_mode = os.environ.get("ICEBERG_MAINTENANCE_MODE", "").strip()
        control_migration = os.environ.get("JANUS_CONTROL_MIGRATION", "").strip()
        analysis_replay = os.environ.get("JANUS_ANALYSIS_REPLAY_CONFIG", "").strip()
        supplement_mode = os.environ.get("JANUS_DATA_SUPPLEMENT_MODE", "").strip()
        private_recalc_acceptance = os.environ.get(
            "JANUS_PRIVATE_RECALC_ACCEPTANCE_MODE", ""
        ).strip()
        if private_recalc_acceptance:
            from .private_recalc_acceptance import run_from_env
            result = run_from_env()
        elif supplement_mode:
            if supplement_mode == 'demand':
                from .stock_supplement import run_pending
                result = run_pending()
            elif supplement_mode == "etf-ohlcv-backfill":
                from .etf_ohlcv_backfill import run_from_env
                result = run_from_env()
            elif supplement_mode == "etf-catalog-sync":
                from .etf_catalog_sync import run_weekly
                result = {
                    "component": "ingestion-core",
                    "operation": "etf-catalog-sync",
                    **run_weekly(),
                }
            elif supplement_mode == "stock-detail-v2-sync":
                from .stock_detail_v2_sync import run_daily_sync
                result = run_daily_sync(include_profiles=True)
            elif supplement_mode == "revenue-5y-backfill":
                from .stock_detail_v2_sync import run_revenue_5y_backfill
                result = run_revenue_5y_backfill()
            elif supplement_mode == "market-history":
                from .market_history import run_market_history
                result = run_market_history()
            elif supplement_mode in {"backfill", "daily"}:
                from .data_supplement import run_backfill
                demand_result = None
                if supplement_mode == 'daily' and os.getenv('JANUS_STOCK_SUPPLEMENT_ENABLED','true').lower() == 'true':
                    from .stock_supplement import run_pending
                    demand_result = run_pending(daily=True)
                result = run_backfill(incremental=supplement_mode == "daily")
                if demand_result is not None:
                    result['stock_supplement'] = demand_result
            elif supplement_mode == "valuation-history":
                from .data_supplement import run_backfill
                result = run_backfill(valuation_only=True)
            elif supplement_mode == "fundamental-history":
                from .data_supplement import run_backfill
                result = run_backfill(fundamental_only=True)
            else:
                raise ValueError("unsupported data supplement mode")
        elif maintenance_mode:
            from .iceberg_maintenance import run

            result = run(maintenance_mode)
        elif control_migration:
            result = _run_control_migration(control_migration)
        elif analysis_replay:
            symbols = tuple(sorted({item.strip().upper() for item in os.environ.get("JANUS_ANALYSIS_REPLAY_SYMBOLS", "").split(",") if item.strip()}))
            result = _run_analysis_replay(
                analysis_replay,
                symbols,
                timeout_seconds=int(os.environ.get("JANUS_ANALYSIS_REPLAY_TIMEOUT_SECONDS", "900")),
            )
        elif os.getenv("JANUS_UNIFIED_COLLECTION", "false").lower() == "true":
            from .unified_collection import run
            result = run()
        else:
            operation = (
                consume_queued_collection
                if os.environ.get("QUEUE_CONSUMER", "false").lower() in {"1", "true", "yes"}
                else run_scheduled_collection
            )
            result = operation()
        if result.get("status") in {"failed", "retrying", "partial"}:
            raise RuntimeError("batch did not complete successfully")
        result["duration_ms"] = round((monotonic() - started) * 1000)
        from packages.alert_notifier import notify_batch_anomalies
        notify_batch_anomalies("ingestion-core", str(result.get("operation") or supplement_mode or "default"), result)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except Exception as error:
        from packages.alert_notifier import notify_batch_failure
        notify_batch_failure(
            "ingestion-core",
            os.environ.get("JANUS_DATA_SUPPLEMENT_MODE", "").strip() or "default",
            error,
        )
        output: dict[str, Any] = {
            "component": "ingestion-core",
            "status": "failed",
            "error_code": type(error).__name__.upper()[:64],
            "duration_ms": round((monotonic() - started) * 1000),
        }
        failures = _failure_details(error)
        if failures:
            output["failures"] = failures
        print(json.dumps(output, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
