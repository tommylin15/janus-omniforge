#!/usr/bin/env python3
"""Bounded read-only PostgreSQL readback for L150 (Kbar) and L189 (ETF catalog).

Runs one ephemeral janus-ingestion-core execution override using the existing
janus_private_api role under SET TRANSACTION READ ONLY. Emits aggregate counts
and status metadata only (no owner IDs, no PII, no job template mutations).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ghcr_jobs_rollout as rollout

READONLY_SQL_SCRIPT = r"""
import json
from ingestion_core.serving_schema_migration import _private_api_connection

db = _private_api_connection()
try:
    with db.transaction(), db.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '15000ms'")

        cur.execute(
            "SELECT count(*), count(DISTINCT symbol), min(minute_at)::text, "
            "max(minute_at)::text, count(volume) "
            "FROM control.operational_session_kbars"
        )
        kbar_row = cur.fetchone()

        cur.execute(
            "SELECT symbol, count(*), min(minute_at)::text, max(minute_at)::text, count(volume) "
            "FROM control.operational_session_kbars "
            "GROUP BY symbol ORDER BY count(*) DESC LIMIT 20"
        )
        kbar_by_symbol = [
            {
                "symbol": str(r[0]),
                "rows": int(r[1]),
                "min_minute_at": r[2],
                "max_minute_at": r[3],
                "volume_non_null_rows": int(r[4]),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            "SELECT trade_day::text, symbol, attempts, last_status, last_saved, "
            "last_attempt_at::text, completed_at::text "
            "FROM control.operational_kbar_backfill_state "
            "ORDER BY trade_day DESC, last_attempt_at DESC LIMIT 30"
        )
        backfill_state = [
            {
                "trade_day": str(r[0]),
                "symbol": str(r[1]),
                "attempts": int(r[2]),
                "last_status": str(r[3]),
                "last_saved": int(r[4]),
                "last_attempt_at": r[5],
                "completed_at": r[6],
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            "SELECT 'index_minutes' AS tbl, count(*), min(minute_at)::text, max(minute_at)::text, "
            "COALESCE(array_agg(DISTINCT source), ARRAY[]::text[]) "
            "FROM control.operational_index_minutes "
            "UNION ALL "
            "SELECT 'symbol_minutes' AS tbl, count(*), min(minute_at)::text, max(minute_at)::text, "
            "COALESCE(array_agg(DISTINCT source), ARRAY[]::text[]) "
            "FROM control.operational_symbol_minutes"
        )
        live_minutes = [
            {
                "table": str(r[0]),
                "rows": int(r[1]),
                "min_minute_at": r[2],
                "max_minute_at": r[3],
                "sources": sorted(str(s) for s in (r[4] or []) if s),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            "SELECT singleton, last_success_at::text, last_count, updated_at::text "
            "FROM control.etf_catalog_sync_state"
        )
        etf_state_rows = [
            {
                "singleton": bool(r[0]),
                "last_success_at": r[1],
                "last_count": int(r[2]),
                "updated_at": r[3],
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            "SELECT instrument_kind, source_id, count(*), max(verified_on)::text "
            "FROM control.official_instrument_identity_provenance "
            "GROUP BY instrument_kind, source_id "
            "ORDER BY instrument_kind, source_id"
        )
        etf_provenance = [
            {
                "instrument_kind": str(r[0]),
                "source_id": str(r[1]),
                "count": int(r[2]),
                "max_verified_on": r[3],
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            "SELECT market, count(*) FILTER (WHERE enabled) AS enabled_cnt, count(*) AS total_cnt "
            "FROM control.stock_master GROUP BY market ORDER BY market"
        )
        stock_master = [
            {
                "market": str(r[0]),
                "enabled_count": int(r[1]),
                "total_count": int(r[2]),
            }
            for r in cur.fetchall()
        ]

        payload = {
            "operation": "ops_readback_l150_l189",
            "read_only": True,
            "status": "PASS",
            "l150": {
                "operational_session_kbars_summary": {
                    "total_rows": int(kbar_row[0]),
                    "distinct_symbols": int(kbar_row[1]),
                    "min_minute_at": kbar_row[2],
                    "max_minute_at": kbar_row[3],
                    "volume_non_null_rows": int(kbar_row[4]),
                },
                "operational_session_kbars_by_symbol": kbar_by_symbol,
                "operational_kbar_backfill_state": backfill_state,
                "live_minute_tables": live_minutes,
            },
            "l189": {
                "etf_catalog_sync_state": etf_state_rows,
                "official_instrument_identity_provenance": etf_provenance,
                "stock_master_by_market": stock_master,
            },
        }
        print("OPS_READBACK_L150_L189=" + json.dumps(payload, sort_keys=True, ensure_ascii=False), flush=True)
finally:
    db.close()
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Bounded read-only DB readback for L150 and L189.")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    job_data = rollout.job("janus-ingestion-core")
    rollout.fence()
    containers = job_data["template"]["template"]["containers"]
    if len(containers) != 1:
        raise ValueError("single_container_required")
    container = containers[0]
    command = container.get("command") or []
    if command not in ([], ["python"]):
        raise ValueError("ingestion_container_entrypoint_not_expected")

    override: dict[str, object] = {
        "args": (["-c", READONLY_SQL_SCRIPT] if command else ["python", "-c", READONLY_SQL_SCRIPT]),
        "env": [],
    }
    if container.get("name"):
        override["name"] = container["name"]

    operation = rollout.cloud(
        f"{rollout.ROOT}/jobs/janus-ingestion-core:run",
        {
            "etag": job_data["etag"],
            "overrides": {
                "taskCount": 1,
                "timeout": "180s",
                "containerOverrides": [override],
            },
        },
        "POST",
    )
    op_name = operation.get("name", "")
    if not op_name.startswith(rollout.ROOT + "/operations/"):
        raise RuntimeError("ops_readback_operation_invalid")

    deadline = time.monotonic() + 300
    while not operation.get("done") and time.monotonic() < deadline:
        time.sleep(5)
        operation = rollout.cloud(op_name)
    if not operation.get("done") or operation.get("error"):
        raise RuntimeError("ops_readback_operation_failed")

    execution = operation.get("response") or {}
    if not rollout.terminal(execution) or execution.get("succeededCount") != 1:
        raise RuntimeError("ops_readback_execution_failed")
    exe_name = str(execution.get("name", "")).rsplit("/", 1)[-1]
    if not re.fullmatch(r"janus-ingestion-core-[a-z0-9]+", exe_name):
        raise RuntimeError("ops_readback_execution_name_invalid")

    query = (
        'resource.type="cloud_run_job" '
        'AND resource.labels.job_name="janus-ingestion-core" '
        f'AND labels."run.googleapis.com/execution_name"="{exe_name}"'
    )
    found: dict[str, object] | None = None
    for attempt in range(8):
        proc = subprocess.run(
            [
                "gcloud",
                "logging",
                "read",
                query,
                f"--project={rollout.PROJECT}",
                "--freshness=30m",
                "--limit=150",
                "--format=json",
            ],
            check=True,
            text=True,
            capture_output=True,
            timeout=45,
        )
        for entry in json.loads(proc.stdout):
            text = entry.get("textPayload") or ""
            if text.startswith("OPS_READBACK_L150_L189="):
                found = json.loads(text.split("=", 1)[1])
                break
        if found is not None:
            break
        if attempt < 7:
            time.sleep(5)

    if found is None:
        raise RuntimeError(f"ops_readback_log_not_found_for_{exe_name}")

    found["execution_name"] = exe_name
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(found, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"execution_name": exe_name, "status": found.get("status")}, sort_keys=True))


if __name__ == "__main__":
    main()
