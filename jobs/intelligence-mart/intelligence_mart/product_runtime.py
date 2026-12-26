"""Explicit CEO Job operation and validated baseline serving projection."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from uuid import UUID, uuid4

from packages.analysis_product import baseline_projection, content_hash, freshness, numeric_facts, validate_ceo_output


def persist_screening(connection, artifact):
    from .specialists import digest
    if artifact['output_hash'] != digest({k: v for k, v in artifact.items() if k != 'output_hash'}):
        raise ValueError('screening product hash mismatch')
    identity = artifact['identity']
    with connection.transaction(), connection.cursor() as cursor:
        for row in artifact['rows']:
            payload = {'analysis_as_of': identity['analysis_as_of'], 'core_snapshot_id': identity['core_snapshot_id'],
                       'source_artifact_hash': artifact['output_hash'],
                       'membership_version': identity['membership']['membership_version'],
                       'cohort_size': len(identity['membership']['symbols']),
                       'metrics': row['metrics'], 'cross_sectional_rank': row['cross_sectional_rank'],
                       'candidate_rank': row['candidate_rank'], 'symbol': row['symbol'],
                       'latest_trade_date': row['latest_trade_date'], 'status': row['status'],
                       'model_quality': 'RETIRED'}
            hashed = content_hash(payload)
            cursor.execute('''INSERT INTO private.market_screening_product
                (analysis_as_of,core_snapshot_id,symbol,content_hash,payload_json)
                VALUES (%s,%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING''',
                (identity['analysis_as_of'], identity['core_snapshot_id'], row['symbol'], hashed, json.dumps(payload)))
            cursor.execute('''SELECT content_hash FROM private.market_screening_product
                WHERE analysis_as_of=%s AND core_snapshot_id=%s AND symbol=%s''',
                (identity['analysis_as_of'], identity['core_snapshot_id'], row['symbol']))
            if cursor.fetchone()[0] != hashed:
                raise ValueError('immutable screening product conflict')


def persist_products(connection, manifest, store, bucket):
    from hashlib import sha256
    from packages.change_analysis import observations, RULE_VERSION
    change_facts = None
    if manifest.get('change_facts'):
        ref = manifest['change_facts']
        prefix = f'gs://{bucket}/executions/{manifest["execution_id"]}/'
        if not ref['artifact_uri'].startswith(prefix):
            raise ValueError('change facts outside execution prefix')
        raw = store.read(ref['artifact_uri'][len(f'gs://{bucket}/'):])
        if 'sha256:' + sha256(raw).hexdigest() != ref['artifact_hash']:
            raise ValueError('change facts byte hash mismatch')
        change_facts = json.loads(raw)
    analyst_rows = {}
    if manifest.get("analyst_inputs"):
        ref = manifest["analyst_inputs"]
        expected = f'gs://{bucket}/executions/{manifest["execution_id"]}/analyst-inputs.json'
        if ref["artifact_uri"] != expected:
            raise ValueError("analyst input outside execution")
        raw = store.read(expected[len(f"gs://{bucket}/"):])
        if "sha256:" + sha256(raw).hexdigest() != ref["artifact_hash"]:
            raise ValueError("analyst input hash mismatch")
        document = json.loads(raw)
        if (document.get("analysis_as_of") != manifest["analysis_as_of"]
                or document.get("core_snapshot_id") != manifest["core_snapshot_id"]):
            raise ValueError("analyst input identity mismatch")
        for item in document["rows"]:
            if item["symbol"] in analyst_rows:
                raise ValueError("duplicate analyst symbol")
            analyst_rows[item["symbol"]] = item
    # Four ML models retired (2026-11-23 / 2026-12-26); keep empty dicts for deterministic projection compatibility.
    risk_rows = {}
    model_rows = {}

    for symbol in sorted({r["symbol"] for r in manifest["specialists"]}):
        artifacts = []
        for ref in manifest["specialists"]:
            if ref["symbol"] != symbol:
                continue
            prefix = f"gs://{bucket}/specialists/"
            if not ref["artifact_uri"].startswith(prefix):
                raise ValueError("product artifact outside Mart specialist prefix")
            raw = store.read(ref["artifact_uri"][len(f"gs://{bucket}/"):])
            if "sha256:" + sha256(raw).hexdigest() != ref["artifact_hash"]:
                raise ValueError("product artifact byte hash mismatch")
            artifacts.append(json.loads(raw))
        payload = baseline_projection(manifest, artifacts)
        if symbol in model_rows:
            payload["four_model_serving"] = model_rows[symbol]
            payload["content_hash"] = content_hash(
                {k: v for k, v in payload.items() if k != "content_hash"})
        if symbol in risk_rows:
            # Persist original deterministic baseline and the candidate
            # separately. The API dynamically gates exposure against the
            # current append-only PG activation state, so rollback is instant
            # and never requires rewriting immutable prior analysis.
            payload["risk_first_release_candidate"] = risk_rows[symbol]
            payload["content_hash"] = content_hash(
                {k: v for k, v in payload.items() if k != "content_hash"})
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute('''SELECT payload_json FROM private.specialist_product
                WHERE execution_id=%s AND symbol=%s''', (manifest['execution_id'], symbol))
            existing = cursor.fetchone()
            if existing:
                saved = existing[0]
                if (saved['source_manifest_hash'] != manifest['output_hash'] or
                        saved['content_hash'] != content_hash({k: v for k, v in saved.items() if k != 'content_hash'})):
                    raise ValueError('immutable product projection conflict')
                continue
            if change_facts is not None:
                payload['change_analysis'] = {}
                for session, view in change_facts['views'].items():
                    cursor.execute('''SELECT payload_json FROM private.specialist_product
                        WHERE symbol=%s AND analysis_as_of<=%s
                        AND (payload_json->'change_analysis'->%s->>'cutoff_at')::timestamptz<=%s
                        ORDER BY analysis_as_of DESC,created_at DESC LIMIT 1''',
                        (symbol, manifest['analysis_as_of'], session, view['cutoff_at']))
                    prior = cursor.fetchone()
                    previous = prior[0] if prior else {}
                    if previous and previous['content_hash'] != content_hash(
                            {k: v for k, v in previous.items() if k != 'content_hash'}):
                        raise ValueError('previous observation hash mismatch')
                    payload['change_analysis'][session] = {'rule_version': RULE_VERSION,
                        'cutoff_at': view['cutoff_at'],
                        'observations': observations(view['symbols'][symbol],
                            previous.get('change_analysis', {}).get(session, {}).get('observations', []),
                            symbol=symbol, cutoff_at=view['cutoff_at'])}
                payload['content_hash'] = content_hash({k: v for k, v in payload.items() if k != 'content_hash'})
            if symbol in analyst_rows:
                cursor.execute("""SELECT payload_json FROM private.specialist_product
                    WHERE symbol=%s AND analysis_as_of<=%s AND execution_id<>%s
                    ORDER BY analysis_as_of DESC,created_at DESC LIMIT 1""",
                    (symbol, manifest["analysis_as_of"], manifest["execution_id"]))
                prior = cursor.fetchone()
                previous = prior[0] if prior else None
                if previous and previous["content_hash"] != content_hash(
                        {k: v for k, v in previous.items() if k != "content_hash"}):
                    raise ValueError("previous analyst product hash mismatch")
                payload["analyst_inputs"] = analyst_rows[symbol]
                reference = analyst_rows[symbol].get("valuation_reference")
                if reference is not None:
                    from packages.valuation_reference import validate_published_card
                    payload["valuation_reference"] = validate_published_card(
                        reference, symbol=symbol, as_of=manifest["analysis_as_of"],
                        core_snapshot_id=str(manifest["core_snapshot_id"]))
                from packages.stock_report_policy import attach_stock_report
                attach_stock_report(payload, analyst_rows[symbol], previous)
                payload["content_hash"] = content_hash({k: v for k, v in payload.items() if k != "content_hash"})
            cursor.execute("""INSERT INTO private.specialist_product
                (execution_id,symbol,analysis_as_of,content_hash,payload_json)
                VALUES (%s,%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING""",
                (manifest["execution_id"], symbol, manifest["analysis_as_of"], payload["content_hash"],
                 json.dumps(payload, ensure_ascii=False)))
            cursor.execute("SELECT content_hash FROM private.specialist_product WHERE execution_id=%s AND symbol=%s",
                           (manifest["execution_id"], symbol))
            if cursor.fetchone()[0] != payload["content_hash"]:
                raise ValueError("immutable product projection conflict")


def _compact_ceo_fact_pack(baseline, *, max_evidence=4, max_plain=120, max_missing=6):
    market = baseline.get("market_context")
    compact_market = None
    if isinstance(market, dict):
        compact_market = {
            k: market[k] for k in ("analysis_as_of", "cohort_size", "candidate_rank", "cross_sectional_rank")
            if k in market and market[k] is not None
        }
        if isinstance(market.get("metrics"), dict):
            compact_market["metrics"] = {mk: mv for mk, mv in market["metrics"].items() if mv is not None}
    compact_specialists = []
    for item in baseline.get("specialists") or []:
        metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
        compact_specialists.append({
            "role": item.get("role"),
            "status": item.get("status"),
            "baseline_status": item.get("baseline_status"),
            "output_hash": item.get("output_hash"),
            "analysis_as_of": item.get("analysis_as_of"),
            "metrics": {mk: mv for mk, mv in metrics.items() if mv is not None},
            "missing_data": list(item.get("missing_data") or [])[:max_missing],
            "evidence_ids": list(item.get("evidence_ids") or [])[:max_evidence],
            "plain_language": str(item.get("plain_language") or "")[:max_plain],
        })
    return {
        "schema_version": baseline.get("schema_version"),
        "symbol": baseline.get("symbol"),
        "analysis_as_of": baseline.get("analysis_as_of"),
        "core_snapshot_id": baseline.get("core_snapshot_id"),
        "content_hash": baseline.get("content_hash"),
        "market_context": compact_market,
        "specialists": compact_specialists,
    }


def run_ceo_request():
    """Retired 2026-12-26: replaced by 4-Skill on-demand AI Assistant."""
    return {
        "operation": "ceo-request",
        "status": "retired",
        "reason": "replaced_by_on_demand_ai_assistant",
    }
