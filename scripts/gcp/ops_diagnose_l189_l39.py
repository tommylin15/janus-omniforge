#!/usr/bin/env python3
"""Read-only Stage B1 live diagnostics for L189 (ETF sync) and L39 (Gemini key bundle).

Executes:
1. REST v2 Job config metadata (non-secret env names, secretKeyRef names, SA, image).
2. Recent janus-ingestion-core executions and unified-collection Cloud Logging summaries.
3. Ephemeral read-only janus-ingestion-core probe (DB privileges, batch_occurrences,
   etf_catalog_sync_state, and dry-run official ETF fetches with zero DB writes).
4. Ephemeral read-only janus-intelligence-mart probe (runtime bundle JSON key names,
   Secret Manager key-bundle shape/IAM without secret values, insight_v2 DB state).

Zero DB writes, zero LLM calls, zero secret values or secret lengths logged.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ghcr_jobs_rollout as rollout
import ghcr_public_inspect

_NON_SECRET_ENV_ALLOWLIST = frozenset(
    {
        "GCP_PROJECT_ID",
        "JANUS_LLM_MODEL",
        "JANUS_LLM_THINKING_LEVEL",
        "AI_SYNTHESIS_ENABLED",
        "MART_OPERATION",
        "JANUS_UNIFIED_COLLECTION",
        "JANUS_ETF_PROXY_ENABLED",
        "JANUS_ETF_CATALOG_SYNC_ENABLED",
        "CONTROL_DB_USER",
        "PUBLICATION_DB_USER",
        "JANUS_SHIOAJI_PROXY_URL",
        "BATCH_CONTROLLER_MODE",
        "BATCH_CONTROLLER_NOT_BEFORE",
        "FINOPS_WEEKLY_MAINTENANCE",
        "JANUS_P02_ANALYSIS_RECOVERY",
        "JANUS_P02_ANALYSIS_EXECUTION_REF",
    }
)

INGESTION_DIAG_SCRIPT = r"""
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

out = {"db": {}, "env": {}, "etf_probes": {}}

try:
    from ingestion_core.__main__ import _control_plane

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT current_user, "
                "has_table_privilege(current_user, 'control.etf_catalog_sync_state', 'UPDATE'), "
                "has_function_privilege(current_user, 'control.register_verified_etf(text,text,text,date,text)', 'EXECUTE')"
            )
            priv_row = cur.fetchone()
            out["db"]["privileges"] = {
                "current_user": str(priv_row[0]),
                "etf_sync_state_update": bool(priv_row[1]),
                "register_verified_etf_execute": bool(priv_row[2]),
            }

            cur.execute(
                "SELECT occurrence_id, scheduled_at::text, state->>'batch', state->>'status', "
                "state->>'execution', state->>'origin', left(COALESCE(state->>'error', ''), 120), updated_at::text "
                "FROM control.batch_occurrences "
                "WHERE state->>'batch' IN ('ingestion', 'market-screening') "
                "ORDER BY scheduled_at DESC LIMIT 20"
            )
            out["db"]["batch_occurrences"] = [
                {
                    "occurrence_id": str(r[0]),
                    "scheduled_at": r[1],
                    "batch": r[2],
                    "status": r[3],
                    "execution": r[4],
                    "origin": r[5],
                    "error": r[6] or None,
                    "updated_at": r[7],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT singleton, last_success_at::text, last_count, updated_at::text "
                "FROM control.etf_catalog_sync_state"
            )
            out["db"]["etf_catalog_sync_state"] = [
                {
                    "singleton": bool(r[0]),
                    "last_success_at": r[1],
                    "last_count": int(r[2]),
                    "updated_at": r[3],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT count(*) "
                "FROM control.official_instrument_identity_provenance "
                "WHERE instrument_kind IN ('ETF', 'BOND_ETF')"
            )
            out["db"]["etf_provenance_count"] = int(cur.fetchone()[0])
    finally:
        control.close()
except Exception as exc:
    out["db"]["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

try:
    from packages import etf_catalog

    try:
        proxy_host = urlsplit(etf_catalog._proxy_base_url()).hostname
    except Exception as exc:
        proxy_host = f"err:{type(exc).__name__}"

    out["env"] = {
        "cloud_run_job_set": bool(os.getenv("CLOUD_RUN_JOB", "").strip()),
        "k_service_set": bool(os.getenv("K_SERVICE", "").strip()),
        "etf_proxy_enabled": os.getenv("JANUS_ETF_PROXY_ENABLED", "true"),
        "etf_sync_enabled": os.getenv("JANUS_ETF_CATALOG_SYNC_ENABLED", "true"),
        "proxy_host": proxy_host,
        "should_use_proxy_default": etf_catalog._should_use_proxy(None, None),
    }

    def _probe(fn):
        try:
            etf_catalog.clear_cache()
            rows = fn()
            return {
                "ok": True,
                "count": len(rows),
                "sample": [r.symbol for r in rows[:5]],
                "markets": sorted({r.market for r in rows}),
            }
        except Exception as exc:
            cause = exc.__cause__ or exc.__context__
            return {
                "ok": False,
                "error_type": type(exc).__name__,
                "error_msg": str(exc)[:180],
                "cause_type": type(cause).__name__ if cause else None,
                "cause_msg": str(cause)[:180] if cause else None,
            }

    probes = {
        "twse_openapi_proxy": _probe(lambda: etf_catalog.fetch_twse_openapi_etfs(timeout_seconds=12.0, use_proxy=True)),
        "twse_isin_proxy": _probe(lambda: etf_catalog.fetch_isin_etfs("TWSE", timeout_seconds=12.0, use_proxy=True)),
        "tpex_isin_proxy": _probe(lambda: etf_catalog.fetch_isin_etfs("TPEX", timeout_seconds=12.0, use_proxy=True)),
        "weekly_official_catalogue": _probe(lambda: etf_catalog.weekly_official_catalogue()),
    }

    if not all(probes[k].get("ok") for k in ("twse_openapi_proxy", "twse_isin_proxy", "tpex_isin_proxy")):
        token = None
        try:
            base_url = etf_catalog._proxy_base_url()
            token = etf_catalog._proxy_identity_token(base_url)
            req = Request(
                base_url + "/fetch",
                data=json.dumps({"url": etf_catalog.TWSE_OPENAPI_URL, "timeout": 12.0}).encode("utf-8"),
                method="POST",
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            with urlopen(req, timeout=16.0) as resp:
                raw_env = json.loads(resp.read(65_536).decode("utf-8", "replace"))
                probes["proxy_fetch_diag"] = {
                    "http_status": int(resp.status),
                    "envelope_status": raw_env.get("status") if isinstance(raw_env, dict) else None,
                    "envelope_http_status": raw_env.get("http_status") if isinstance(raw_env, dict) else None,
                    "envelope_error": str(raw_env.get("error", ""))[:120] if isinstance(raw_env, dict) else None,
                }
        except HTTPError as err:
            probes["proxy_fetch_diag"] = {
                "http_status": int(err.code),
                "body_snippet": err.read(300).decode("utf-8", "replace")[:120],
            }
        except Exception as exc:
            probes["proxy_fetch_diag"] = {
                "error_type": type(exc).__name__,
                "error_msg": str(exc)[:180],
            }
        finally:
            token = None

    if not probes["weekly_official_catalogue"].get("ok"):
        probes["twse_openapi_direct"] = _probe(
            lambda: etf_catalog.fetch_twse_openapi_etfs(timeout_seconds=12.0, use_proxy=False)
        )

    out["etf_probes"] = probes
except Exception as exc:
    out["etf_probes"]["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_DIAG_L189=" + json.dumps(out, sort_keys=True, ensure_ascii=False), flush=True)
"""

MART_DIAG_SCRIPT = r"""
import base64
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

out = {"runtime_bundle": {}, "gemini_env": {}, "secret_manager": {}, "db": {}}


def _safe_key(k):
    s = str(k)
    if len(s) > 48 or "AIza" in s or "sk-" in s or "Bearer " in s:
        return "<redacted_key>"
    return s


def _safe_shape(obj, depth=0):
    if isinstance(obj, dict) and depth < 2:
        return {_safe_key(k): _safe_shape(v, depth + 1) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
    if isinstance(obj, dict):
        return f"dict[{len(obj)}]"
    if isinstance(obj, list):
        return f"list[{len(obj)}]"
    if isinstance(obj, str):
        return "non_empty_str" if obj.strip() else "empty_str"
    return type(obj).__name__


raw_bundle = os.environ.get("JANUS_MART_POSTGRES_BUNDLE", "")
try:
    if not raw_bundle.strip():
        out["runtime_bundle"] = {"present": False}
    else:
        parsed_bundle = json.loads(raw_bundle)
        out["runtime_bundle"] = {
            "present": True,
            "is_json_object": isinstance(parsed_bundle, dict),
            "shape": _safe_shape(parsed_bundle),
        }
        del parsed_bundle
except json.JSONDecodeError:
    out["runtime_bundle"] = {"present": True, "is_json_object": False, "json_error": True}
finally:
    raw_bundle = ""

out["gemini_env"] = {
    "GEMINI_API_KEY_present": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
    "JANUS_LLM_MODEL": os.environ.get("JANUS_LLM_MODEL", ""),
    "JANUS_LLM_THINKING_LEVEL": os.environ.get("JANUS_LLM_THINKING_LEVEL", ""),
    "AI_SYNTHESIS_ENABLED": os.environ.get("AI_SYNTHESIS_ENABLED", ""),
    "GCP_PROJECT_ID": os.environ.get("GCP_PROJECT_ID", ""),
}


def _metadata_get(path):
    req = Request(
        f"http://metadata.google.internal/computeMetadata/v1/{path}",
        headers={"Metadata-Flavor": "Google"},
    )
    with urlopen(req, timeout=3.0) as resp:
        return resp.read(16_384).decode("utf-8")


def _sm_get(url, token):
    req = Request(
        url,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
    )
    try:
        with urlopen(req, timeout=10.0) as resp:
            return int(resp.status), json.loads(resp.read(1_048_576).decode("utf-8")), None
    except HTTPError as err:
        rpc_status = None
        try:
            err_doc = json.loads(err.read(4096).decode("utf-8", "replace"))
            if isinstance(err_doc, dict) and isinstance(err_doc.get("error"), dict):
                rpc_status = err_doc["error"].get("status")
        except Exception:
            rpc_status = None
        return int(err.code), None, rpc_status


access_token = ""
try:
    out["secret_manager"]["runtime_sa_email"] = _metadata_get(
        "instance/service-accounts/default/email"
    ).strip()
    token_doc = json.loads(_metadata_get("instance/service-accounts/default/token"))
    access_token = str(token_doc.get("access_token") or "")
    del token_doc

    project = (os.environ.get("GCP_PROJECT_ID") or "gen-lang-client-0593591102").strip()
    sm_base = f"https://secretmanager.googleapis.com/v1/projects/{project}/secrets"
    list_status, list_doc, list_rpc = _sm_get(f"{sm_base}?pageSize=50", access_token)
    discovered_names = []
    if list_status == 200 and isinstance(list_doc, dict):
        discovered_names = sorted(
            str(item["name"]).rsplit("/", 1)[-1]
            for item in (list_doc.get("secrets") or [])
            if isinstance(item, dict) and item.get("name")
        )
        out["secret_manager"]["list"] = {"http_status": 200, "secret_names": discovered_names}
    else:
        out["secret_manager"]["list"] = {"http_status": list_status, "rpc_status": list_rpc}

    targets = ["gemini-key-bundle", "janus-runtime-bundle"]
    for name in discovered_names:
        low = name.lower()
        if ("gemini" in low or "hydrogen" in low) and name not in targets:
            targets.append(name)

    inspected = {}
    for sname in targets:
        meta_status, meta_doc, meta_rpc = _sm_get(f"{sm_base}/{sname}", access_token)
        if meta_status == 200 and isinstance(meta_doc, dict):
            meta_entry = {"http_status": 200, "create_time": meta_doc.get("createTime")}
        else:
            meta_entry = {"http_status": meta_status, "rpc_status": meta_rpc}

        acc_status, acc_doc, acc_rpc = _sm_get(f"{sm_base}/{sname}/versions/latest:access", access_token)
        if acc_status == 200 and isinstance(acc_doc, dict):
            b64_data = ((acc_doc.get("payload") or {}).get("data")) or ""
            raw_bytes = base64.b64decode(b64_data)
            del b64_data, acc_doc
            try:
                parsed_secret = json.loads(raw_bytes.decode("utf-8"))
                del raw_bytes
                acc_entry = {"http_status": 200, "is_json": True, "shape": _safe_shape(parsed_secret)}
                del parsed_secret
            except (UnicodeDecodeError, json.JSONDecodeError):
                raw_bytes = b""
                acc_entry = {"http_status": 200, "is_json": False}
        else:
            acc_entry = {"http_status": acc_status, "rpc_status": acc_rpc}

        inspected[sname] = {"metadata": meta_entry, "access_latest": acc_entry}

    out["secret_manager"]["secrets"] = inspected
except Exception as exc:
    out["secret_manager"]["error"] = f"{type(exc).__name__}:{str(exc)[:160]}"
finally:
    access_token = ""

try:
    import psycopg
    from intelligence_mart.runtime import _settings
    from packages.postgres_bundle import load_postgres_bundle

    load_postgres_bundle(
        "JANUS_MART_POSTGRES_BUNDLE",
        {"PUBLICATION_DB_PASSWORD": ("mart_publication_password", "publication_password")},
    )
    settings = _settings("PUBLICATION_DB")
    with psycopg.connect(
        host=settings["host"],
        dbname=settings["name"],
        user=settings["user"],
        password=settings["password"],
        sslmode=os.environ.get("PUBLICATION_DB_SSLMODE", "require"),
        connect_timeout=5,
    ) as conn:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")
            cur.execute("SELECT symbol, market, instrument_kind FROM control.ai_insight_v2_target_symbols() LIMIT 50")
            targets = [
                {"symbol": str(r[0]), "market": str(r[1]), "instrument_kind": str(r[2])}
                for r in cur.fetchall()
            ]
            cur.execute(
                "SELECT canonical_symbol, as_of_date::text, session, model_id, mode, "
                "review_status, source_status, updated_at::text "
                "FROM control.stock_insight_v2_snapshots ORDER BY updated_at DESC LIMIT 15"
            )
            snapshots = [
                {
                    "canonical_symbol": str(r[0]),
                    "as_of_date": r[1],
                    "session": str(r[2]),
                    "model_id": str(r[3]),
                    "mode": str(r[4]),
                    "review_status": str(r[5]),
                    "source_status": str(r[6]),
                    "updated_at": r[7],
                }
                for r in cur.fetchall()
            ]
            out["db"] = {
                "target_symbol_count": len(targets),
                "target_symbols": targets,
                "snapshot_count": len(snapshots),
                "snapshots": snapshots,
            }
except Exception as exc:
    out["db"]["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_DIAG_L39=" + json.dumps(out, sort_keys=True, ensure_ascii=False), flush=True)
"""

TPEX_ETF_PROBE_SCRIPT = r"""
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

out = {"db": {}, "isin": {}, "tpex_openapi": {}}

try:
    from ingestion_core.__main__ import _control_plane

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT execution_id::text, config_id, trigger_type, status, "
                "requested_at::text, finished_at::text, error_code "
                "FROM control.executions "
                "ORDER BY requested_at DESC LIMIT 12"
            )
            out["db"]["executions"] = [
                {
                    "execution_id": str(r[0]),
                    "config_id": str(r[1]),
                    "trigger_type": str(r[2]),
                    "status": str(r[3]),
                    "requested_at": r[4],
                    "finished_at": r[5],
                    "error_code": r[6],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT e.requested_at::text, ei.dataset_id, ei.source_id, ei.state, "
                "ei.rows_received, ei.error_code, left(COALESCE(ei.safe_message, ''), 140) "
                "FROM control.execution_items ei "
                "JOIN control.executions e ON e.execution_id = ei.execution_id "
                "WHERE ei.state NOT IN ('success') "
                "ORDER BY e.requested_at DESC, ei.dataset_id LIMIT 20"
            )
            out["db"]["failed_execution_items"] = [
                {
                    "requested_at": r[0],
                    "dataset_id": str(r[1]),
                    "source_id": str(r[2]),
                    "state": str(r[3]),
                    "rows_received": int(r[4]),
                    "error_code": r[5],
                    "safe_message": r[6] or None,
                }
                for r in cur.fetchall()
            ]
    finally:
        control.close()
except Exception as exc:
    out["db"]["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

token = ""
try:
    from packages import etf_catalog

    base_url = etf_catalog._proxy_base_url()
    token = etf_catalog._proxy_identity_token(base_url)

    def _proxy_fetch(url, timeout=15.0):
        try:
            req = Request(
                base_url + "/fetch",
                data=json.dumps({"url": url, "timeout": float(timeout)}).encode("utf-8"),
                method="POST",
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            with urlopen(req, timeout=float(timeout) + 5.0) as resp:
                raw = resp.read(4_000_000)
                env = json.loads(raw.decode("utf-8", "replace"))
                err_val = env.get("error") if isinstance(env, dict) else None
                return {
                    "http_status": int(resp.status),
                    "envelope_status": env.get("status") if isinstance(env, dict) else None,
                    "envelope_http_status": env.get("http_status") if isinstance(env, dict) else None,
                    "envelope_error": str(err_val)[:120] if err_val is not None else None,
                    "body": env.get("body") if isinstance(env, dict) and isinstance(env.get("body"), str) else "",
                }
        except HTTPError as err:
            return {
                "http_status": int(err.code),
                "envelope_status": None,
                "envelope_http_status": None,
                "envelope_error": err.read(300).decode("utf-8", "replace")[:120],
                "body": "",
            }
        except Exception as exc:
            return {
                "http_status": None,
                "envelope_status": None,
                "envelope_http_status": None,
                "envelope_error": f"{type(exc).__name__}:{str(exc)[:120]}",
                "body": "",
            }

    def _inspect_isin_html(url):
        res = _proxy_fetch(url, timeout=15.0)
        body = res.pop("body") or ""
        parser = etf_catalog._TableRows()
        if body:
            parser.feed(body)
        rows = parser.rows
        hist = {}
        pairs = set()
        for r in rows:
            hist[len(r)] = hist.get(len(r), 0) + 1
            if len(r) >= 6:
                pairs.add((r[4][:20], r[5][:20]))
        rows_00 = [r for r in rows if any(c.startswith("00") for c in r[:3])]
        return {
            **res,
            "body_len": len(body),
            "total_rows": len(rows),
            "row_len_hist": {str(k): hist[k] for k in sorted(hist)},
            "col4_col5_pairs": [[c4, c5] for c4, c5 in sorted(pairs)[:30]],
            "section_headers": [r[0][:40] for r in rows if len(r) == 1][:20],
            "first_8_rows": [[c[:32] for c in r[:10]] for r in rows[:8]],
            "sample_00_rows": [[c[:32] for c in r[:10]] for r in rows_00[:8]],
            "count_00_rows": len(rows_00),
        }

    out["isin"] = {
        "isin_m2_I": _inspect_isin_html("https://isin.twse.com.tw/isin/class_main.jsp?Page=1&chklike=Y&issuetype=I&market=2"),
        "isin_m2_3": _inspect_isin_html("https://isin.twse.com.tw/isin/class_main.jsp?Page=1&chklike=Y&issuetype=3&market=2"),
        "isin_c_public_4": _inspect_isin_html("https://isin.twse.com.tw/isin/C_public.jsp?strMode=4"),
    }

    sw_res = _proxy_fetch("https://www.tpex.org.tw/openapi/swagger.json", timeout=15.0)
    sw_body = sw_res.pop("body") or ""
    sw_info = {**sw_res, "body_len": len(sw_body)}
    if sw_body:
        try:
            sw_doc = json.loads(sw_body.lstrip("\ufeff"))
            paths = sw_doc.get("paths") or {}
            sw_info["total_paths"] = len(paths)
            matched = []
            for p in sorted(paths):
                low = p.lower()
                if any(tok in low for tok in ("etf", "t187ap47", "bond", "fund")):
                    methods = paths[p]
                    summary = ""
                    if isinstance(methods, dict) and isinstance(methods.get("get"), dict):
                        summary = str(methods["get"].get("summary") or "")[:40]
                    matched.append({"path": p, "summary": summary})
                    if len(matched) >= 30:
                        break
            sw_info["matched_paths"] = matched
        except Exception as exc:
            sw_info["parse_error"] = f"{type(exc).__name__}:{str(exc)[:120]}"
    out["tpex_openapi"]["swagger_etf_paths"] = sw_info

    t187_res = _proxy_fetch("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap47_O", timeout=15.0)
    t187_body = t187_res.pop("body") or ""
    t187_info = {**t187_res, "body_len": len(t187_body)}
    if t187_body:
        try:
            parsed = json.loads(t187_body.lstrip("\ufeff"))
            if isinstance(parsed, list):
                first = parsed[0] if parsed and isinstance(parsed[0], dict) else None
                t187_info["count"] = len(parsed)
                t187_info["first_keys"] = sorted(str(k) for k in first.keys()) if first else []
                t187_info["sample_row"] = (
                    {str(k): str(v)[:40] for k, v in first.items()} if first else None
                )
            else:
                t187_info["json_type"] = type(parsed).__name__
                t187_info["body_head"] = t187_body[:120]
        except Exception as exc:
            t187_info["parse_error"] = f"{type(exc).__name__}:{str(exc)[:120]}"
            t187_info["body_head"] = t187_body[:120]
    out["tpex_openapi"]["tpex_t187ap47_O"] = t187_info
except Exception as exc:
    out["probe_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
finally:
    token = ""

print("OPS_PROBE_TPEX=" + json.dumps(out, sort_keys=True, ensure_ascii=False), flush=True)
"""


def _extract_job_metadata(job_name: str) -> dict[str, Any]:
    data = rollout.job(job_name)
    tmpl = (data.get("template") or {}).get("template") or {}
    containers = tmpl.get("containers") or []
    c0 = containers[0] if containers else {}
    env_meta = []
    for entry in c0.get("env") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "")
        ref = ((entry.get("valueSource") or {}).get("secretKeyRef")) or None
        if isinstance(ref, dict):
            env_meta.append(
                {
                    "name": name,
                    "secret": ref.get("secret"),
                    "version": ref.get("version"),
                }
            )
        else:
            item: dict[str, Any] = {
                "name": name,
                "has_inline_value": "value" in entry,
            }
            if name in _NON_SECRET_ENV_ALLOWLIST and "value" in entry:
                item["value"] = entry.get("value")
            env_meta.append(item)
    return {
        "serviceAccount": tmpl.get("serviceAccount"),
        "image": rollout.image(data),
        "fingerprint": rollout.fingerprint(data),
        "command": c0.get("command") or [],
        "args": c0.get("args") or [],
        "env_metadata": env_meta,
    }


def _collect_recent_ingestion_executions() -> dict[str, Any]:
    listing = rollout.cloud(f"{rollout.ROOT}/jobs/janus-ingestion-core/executions?pageSize=20")
    executions = (listing.get("executions") or [])[:15]
    summaries: list[dict[str, Any]] = []
    for ex in executions:
        exe_name = str(ex.get("name") or "").rsplit("/", 1)[-1]
        containers = ((ex.get("template") or {}).get("containers")) or []
        c0 = containers[0] if containers else {}
        env_map = {
            str(e.get("name")): e.get("value")
            for e in (c0.get("env") or [])
            if isinstance(e, dict) and e.get("name") and "value" in e
        }
        args = c0.get("args") or []
        summaries.append(
            {
                "name": exe_name,
                "createTime": ex.get("createTime"),
                "completionTime": ex.get("completionTime"),
                "succeededCount": ex.get("succeededCount", 0),
                "failedCount": ex.get("failedCount", 0),
                "unified_collection_env": env_map.get("JANUS_UNIFIED_COLLECTION"),
                "supplement_mode_env": env_map.get("JANUS_DATA_SUPPLEMENT_MODE"),
                "args_is_override": bool(args),
            }
        )

    selected = [s["name"] for s in summaries if s.get("unified_collection_env") == "true"][:3]
    if not selected:
        selected = [s["name"] for s in summaries if not s.get("args_is_override")][:2]

    logs_by_execution: dict[str, Any] = {}
    for exe in selected:
        query = (
            'resource.type="cloud_run_job" '
            'AND resource.labels.job_name="janus-ingestion-core" '
            f'AND labels."run.googleapis.com/execution_name"="{exe}"'
        )
        proc = subprocess.run(
            [
                "gcloud",
                "logging",
                "read",
                query,
                f"--project={rollout.PROJECT}",
                "--freshness=30d",
                "--limit=80",
                "--format=json",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            logs_by_execution[exe] = {"error": f"gcloud_exit_{proc.returncode}"}
            continue
        entries = json.loads(proc.stdout or "[]")
        entries.sort(key=lambda item: str(item.get("timestamp") or ""))
        compact_entries = []
        for entry in entries[-12:]:
            payload = entry.get("jsonPayload")
            text_payload = entry.get("textPayload") or ""
            if not isinstance(payload, dict) and text_payload.strip().startswith("{"):
                try:
                    maybe_json = json.loads(text_payload)
                    if isinstance(maybe_json, dict):
                        payload = maybe_json
                except json.JSONDecodeError:
                    payload = None
            if isinstance(payload, dict):
                collection = payload.get("collection")
                item: dict[str, Any] = {
                    "timestamp": entry.get("timestamp"),
                    "severity": entry.get("severity"),
                    "operation": payload.get("operation"),
                    "status": payload.get("status"),
                    "error_code": payload.get("error_code"),
                    "etf_catalog": payload.get("etf_catalog"),
                    "corporate_actions": payload.get("corporate_actions"),
                    "collection_status": collection.get("status") if isinstance(collection, dict) else None,
                }
            else:
                item = {
                    "timestamp": entry.get("timestamp"),
                    "severity": entry.get("severity"),
                    "text": text_payload.strip()[:220],
                }
            compact_entries.append(item)
        logs_by_execution[exe] = compact_entries

    return {
        "executions": summaries,
        "selected_for_logs": selected,
        "logs_by_execution": logs_by_execution,
    }


def _run_ephemeral_diag(
    *,
    job_name: str,
    script: str,
    marker: str,
    timeout_seconds: str,
    env_overrides: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    rollout.wait_for_terminal_executions(timeout=180)
    job_data = rollout.cloud(f"{rollout.ROOT}/jobs/{job_name}")
    containers = job_data["template"]["template"]["containers"]
    if len(containers) != 1:
        raise ValueError(f"{job_name}_single_container_required")
    container = containers[0]
    command = container.get("command") or []
    if command not in ([], ["python"]):
        raise ValueError(f"{job_name}_container_entrypoint_not_expected")

    override: dict[str, Any] = {
        "args": (["-c", script] if command else ["python", "-c", script]),
        "env": list(env_overrides or []),
    }
    if container.get("name"):
        override["name"] = container["name"]

    operation = rollout.cloud(
        f"{rollout.ROOT}/jobs/{job_name}:run",
        {
            "etag": job_data["etag"],
            "overrides": {
                "taskCount": 1,
                "timeout": timeout_seconds,
                "containerOverrides": [override],
            },
        },
        "POST",
    )
    op_name = operation.get("name", "")
    if not op_name.startswith(rollout.ROOT + "/operations/"):
        raise RuntimeError(f"{job_name}_operation_invalid")

    deadline = time.monotonic() + 300
    while not operation.get("done") and time.monotonic() < deadline:
        time.sleep(5)
        operation = rollout.cloud(op_name)
    if not operation.get("done"):
        raise RuntimeError(f"{job_name}_timeout")
    if operation.get("error"):
        raise RuntimeError(f"{job_name}_operation_error:{str(operation.get('error'))[:140]}")

    execution = operation.get("response") or {}
    if not rollout.terminal(execution) or execution.get("succeededCount") != 1:
        raise RuntimeError(f"{job_name}_execution_failed")

    exe_name = str(execution.get("name", "")).rsplit("/", 1)[-1]
    if not re.fullmatch(rf"{re.escape(job_name)}-[a-z0-9]+", exe_name):
        raise RuntimeError(f"{job_name}_execution_name_invalid")

    query = (
        'resource.type="cloud_run_job" '
        f'AND resource.labels.job_name="{job_name}" '
        f'AND labels."run.googleapis.com/execution_name"="{exe_name}"'
    )
    found: dict[str, Any] | None = None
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
        for entry in json.loads(proc.stdout or "[]"):
            text = entry.get("textPayload") or ""
            for line in text.splitlines():
                if line.startswith(marker):
                    found = json.loads(line[len(marker) :])
                    break
            if found is not None:
                break
        if found is not None:
            break
        if attempt < 7:
            time.sleep(5)

    if found is None:
        raise RuntimeError(f"diag_log_marker_not_found_for_{exe_name}")

    found["execution_name"] = exe_name
    return found


ETF_SYNC_DB_READBACK_SCRIPT = r"""
import json
from ingestion_core.__main__ import _control_plane

out = {}
control = _control_plane()
try:
    with control._tx() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '15000ms'")
        cur.execute(
            "SELECT singleton, last_success_at::text, last_count, updated_at::text "
            "FROM control.etf_catalog_sync_state"
        )
        out["etf_catalog_sync_state"] = [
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
            "GROUP BY instrument_kind, source_id ORDER BY instrument_kind, source_id"
        )
        out["official_instrument_identity_provenance"] = [
            {
                "instrument_kind": str(r[0]),
                "source_id": str(r[1]),
                "count": int(r[2]),
                "max_verified_on": r[3],
            }
            for r in cur.fetchall()
        ]
        cur.execute(
            "SELECT market, count(*) FILTER (WHERE enabled), count(*) "
            "FROM control.stock_master GROUP BY market ORDER BY market"
        )
        out["stock_master_by_market"] = [
            {
                "market": str(r[0]),
                "enabled_count": int(r[1]),
                "total_count": int(r[2]),
            }
            for r in cur.fetchall()
        ]
finally:
    control.close()

print("OPS_ETF_SYNC_DB=" + json.dumps(out, sort_keys=True, ensure_ascii=False), flush=True)
"""


def _collect_jobs_baseline() -> dict[str, Any]:
    rollback_images: dict[str, str] = {}
    rollback_config_hashes: dict[str, str] = {}
    rollback_source_shas: dict[str, str] = {}
    for name, _ in rollout.JOB_COMPONENT:
        data = rollout.job(name)
        ref = rollout.image(data)
        meta = ghcr_public_inspect.inspect_public_image(ref)
        rollback_images[name] = ref
        rollback_config_hashes[name] = rollout.fingerprint(data)
        rollback_source_shas[name] = meta["Labels"]["org.opencontainers.image.revision"]
    return {
        "rollback_images": rollback_images,
        "rollback_config_hashes": rollback_config_hashes,
        "rollback_source_shas": rollback_source_shas,
    }


def _trigger_etf_sync_once() -> dict[str, Any]:
    rollout.wait_for_terminal_executions(timeout=180)
    job_data = rollout.job("janus-ingestion-core")
    containers = job_data["template"]["template"]["containers"]
    if len(containers) != 1:
        raise ValueError("janus-ingestion-core_single_container_required")
    container = containers[0]
    override: dict[str, Any] = {
        "env": [{"name": "JANUS_DATA_SUPPLEMENT_MODE", "value": "etf-catalog-sync"}],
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
        raise RuntimeError("etf_sync_operation_invalid")

    deadline = time.monotonic() + 300
    while not operation.get("done") and time.monotonic() < deadline:
        time.sleep(5)
        operation = rollout.cloud(op_name)
    if not operation.get("done") or operation.get("error"):
        raise RuntimeError("etf_sync_operation_failed")

    execution = operation.get("response") or {}
    if not rollout.terminal(execution) or execution.get("succeededCount") != 1:
        raise RuntimeError("etf_sync_execution_failed")

    exe_name = str(execution.get("name", "")).rsplit("/", 1)[-1]
    query = (
        'resource.type="cloud_run_job" '
        'AND resource.labels.job_name="janus-ingestion-core" '
        f'AND labels."run.googleapis.com/execution_name"="{exe_name}"'
    )
    receipt: dict[str, Any] | None = None
    for attempt in range(8):
        proc = subprocess.run(
            [
                "gcloud",
                "logging",
                "read",
                query,
                f"--project={rollout.PROJECT}",
                "--freshness=30m",
                "--limit=100",
                "--format=json",
            ],
            check=True,
            text=True,
            capture_output=True,
            timeout=45,
        )
        for entry in json.loads(proc.stdout or "[]"):
            jp = entry.get("jsonPayload")
            if isinstance(jp, dict) and jp.get("operation") == "etf-catalog-sync":
                receipt = jp
                break
            tp = entry.get("textPayload") or ""
            for line in tp.splitlines():
                if line.strip().startswith("{"):
                    try:
                        parsed = json.loads(line.strip())
                    except json.JSONDecodeError:
                        continue
                    if isinstance(parsed, dict) and parsed.get("operation") == "etf-catalog-sync":
                        receipt = parsed
                        break
            if receipt is not None:
                break
        if receipt is not None:
            break
        if attempt < 7:
            time.sleep(5)

    if receipt is None:
        raise RuntimeError(f"etf_sync_receipt_not_found_for_{exe_name}")
    return {"execution_name": exe_name, **receipt}


def _run_controlled_etf_sync() -> dict[str, Any]:
    first_run = _trigger_etf_sync_once()
    second_run = _trigger_etf_sync_once()
    db_readback = _run_ephemeral_diag(
        job_name="janus-ingestion-core",
        script=ETF_SYNC_DB_READBACK_SCRIPT,
        marker="OPS_ETF_SYNC_DB=",
        timeout_seconds="120s",
    )
    return {
        "first_run": first_run,
        "second_run": second_run,
        "db_readback": db_readback,
    }


DAILY_FAILURE_PROBE_SCRIPT = r"""
from datetime import date
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# 1. OPS_DAILY_DB=
db_out = {}
recent_execution_ids = []
try:
    from ingestion_core.__main__ import _control_plane
    from ingestion_core.stage import GcsObjectStore

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT occurrence_id, scheduled_at::text, state->>'status', state->>'origin', "
                "left(COALESCE(state->>'reason', state->>'error', ''), 120), "
                "state->>'execution', updated_at::text "
                "FROM control.batch_occurrences "
                "WHERE state->>'batch' = 'ingestion' "
                "ORDER BY scheduled_at DESC LIMIT 35"
            )
            db_out["batch_occurrences_ingestion"] = [
                {
                    "occurrence_id": str(r[0]),
                    "scheduled_at": r[1],
                    "status": r[2],
                    "origin": r[3],
                    "reason": r[4] or None,
                    "execution_tail": str(r[5]).rsplit("/", 1)[-1] if r[5] else None,
                    "updated_at": r[6],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT occurrence_id, state->>'batch', state->>'status', "
                "left(COALESCE(state->>'reason', state->>'error', ''), 120), updated_at::text "
                "FROM control.batch_occurrences "
                "WHERE state->>'batch' IN ('ingestion', 'market-screening', 'private', 'serving-prune') "
                "ORDER BY scheduled_at DESC, occurrence_id LIMIT 16"
            )
            db_out["latest_chain"] = [
                {
                    "occurrence_id": str(r[0]),
                    "batch": r[1],
                    "status": r[2],
                    "reason": r[3] or None,
                    "updated_at": r[4],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT config_id, dataset_id, source_ids, market, enabled, collection_enabled, batch_scope "
                "FROM control.collection_configs ORDER BY config_id"
            )
            db_out["collection_configs"] = [
                {
                    "config_id": str(r[0]),
                    "dataset_id": str(r[1]),
                    "source_ids": r[2],
                    "market": str(r[3]),
                    "enabled": bool(r[4]),
                    "collection_enabled": bool(r[5]),
                    "batch_scope": str(r[6]),
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT cursor_key, last_observed_at::text, last_success_at::text, "
                "coverage_json->>'date', coverage_json->>'status', "
                "coverage_json->>'coverage_accepted', coverage_json->>'expected_count', "
                "coverage_json->>'received_count', coverage_json->>'missing_count' "
                "FROM control.collection_cursors ORDER BY cursor_key"
            )
            cursor_rows = [
                {
                    "cursor_key": str(r[0]),
                    "last_observed_at": r[1],
                    "last_success_at": r[2],
                    "cov_date": r[3],
                    "cov_status": r[4],
                    "cov_accepted": r[5],
                    "expected_count": int(r[6]) if r[6] is not None else None,
                    "received_count": int(r[7]) if r[7] is not None else None,
                    "missing_count": int(r[8]) if r[8] is not None else None,
                }
                for r in cur.fetchall()
            ]
            db_out["collection_cursors_total"] = len(cursor_rows)
            if len(cursor_rows) > 80:
                market_cursors = [c for c in cursor_rows if c["cursor_key"].endswith(":market")]
                other_cursors = [c for c in cursor_rows if not c["cursor_key"].endswith(":market")][:30]
                db_out["collection_cursors"] = market_cursors + other_cursors
                db_out["collection_cursors_truncated"] = True
            else:
                db_out["collection_cursors"] = cursor_rows

            cur.execute(
                "SELECT source_id, dataset_id, success_count, failure_count, "
                "last_fetched_at::text, latest_observation_at::text, "
                "last_state, expected_symbols, received_symbols "
                "FROM control.source_health ORDER BY dataset_id, source_id"
            )
            db_out["source_health"] = [
                {
                    "source_id": str(r[0]),
                    "dataset_id": str(r[1]),
                    "success_count": int(r[2]),
                    "failure_count": int(r[3]),
                    "last_fetched_at": r[4],
                    "latest_observation_at": r[5],
                    "last_state": r[6],
                    "expected_symbols": r[7],
                    "received_symbols": r[8],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT execution_id::text, config_id, status, requested_at::text, "
                "finished_at::text, error_code, request_options "
                "FROM control.executions "
                "WHERE COALESCE(request_options->>'operation', '') <> 'stock-supplement' "
                "  AND trigger_type = 'collection' "
                "ORDER BY requested_at DESC LIMIT 8"
            )
            exec_rows = [
                {
                    "execution_id": str(r[0]),
                    "config_id": str(r[1]),
                    "status": str(r[2]),
                    "requested_at": r[3],
                    "finished_at": r[4],
                    "error_code": r[5],
                    "request_options": r[6],
                }
                for r in cur.fetchall()
            ]
            db_out["recent_scheduled_executions"] = exec_rows
            recent_execution_ids = [row["execution_id"] for row in exec_rows]

            top4 = recent_execution_ids[:4]
            if top4:
                cur.execute(
                    "SELECT execution_id::text, item_key, source_id, dataset_id, state, "
                    "rows_received, cache_hit, error_code, left(COALESCE(safe_message, ''), 120) "
                    "FROM control.execution_items "
                    "WHERE execution_id::text = ANY(%s) "
                    "ORDER BY execution_id, dataset_id, source_id, item_key",
                    (top4,),
                )
                db_out["scheduled_execution_items"] = [
                    {
                        "execution_id": str(r[0]),
                        "item_key": str(r[1]),
                        "source_id": str(r[2]),
                        "dataset_id": str(r[3]),
                        "state": str(r[4]),
                        "rows_received": int(r[5]),
                        "cache_hit": bool(r[6]),
                        "error_code": r[7],
                        "safe_message": r[8] or None,
                    }
                    for r in cur.fetchall()
                ]
            else:
                db_out["scheduled_execution_items"] = []
    finally:
        control.close()

    core_bucket = os.environ.get("CORE_BUCKET", "").strip()
    inventories = []
    if core_bucket and recent_execution_ids[:2]:
        store = GcsObjectStore(core_bucket)
        for eid in recent_execution_ids[:2]:
            try:
                raw_inv = store.read(f"executions/{eid}/coverage-inventory.json")
                doc = json.loads(raw_inv.decode("utf-8"))
                compact_items = []
                for item in doc.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    accepted = item.get("coverage_accepted")
                    compact_items.append(
                        {
                            "date": item.get("date"),
                            "dataset": item.get("dataset"),
                            "source": item.get("source"),
                            "market": item.get("market"),
                            "status": item.get("status"),
                            "coverage_accepted": accepted,
                            "expected_count": item.get("expected_count"),
                            "received_count": item.get("received_count"),
                            "missing_count": item.get("missing_count"),
                            "missing_ratio": item.get("missing_ratio"),
                            "max_missing_ratio": item.get("max_missing_ratio"),
                            "reason": item.get("reason"),
                            "cache_hit": item.get("cache_hit"),
                            "sample_missing": (item.get("missing") or [])[:5] if not accepted else [],
                        }
                    )
                inventories.append(
                    {
                        "execution_id": eid,
                        "coverage_status": doc.get("coverage_status"),
                        "coverage_accepted": doc.get("coverage_accepted"),
                        "universe_status": doc.get("universe_status"),
                        "items": compact_items,
                    }
                )
            except Exception as exc:
                inventories.append(
                    {
                        "execution_id": eid,
                        "read_error": f"{type(exc).__name__}:{str(exc)[:140]}",
                    }
                )
    db_out["coverage_inventories"] = inventories
except Exception as exc:
    db_out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_DAILY_DB=" + json.dumps(db_out, sort_keys=True, ensure_ascii=False), flush=True)

# 2. OPS_DAILY_SUPP=
supp_out = {}
try:
    from ingestion_core.__main__ import _control_plane

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT demanded, status, count(*), min(finished_at)::text, max(finished_at)::text "
                "FROM control.stock_supplement_requests "
                "GROUP BY demanded, status ORDER BY demanded DESC, status"
            )
            supp_out["status_counts"] = [
                {
                    "demanded": bool(r[0]),
                    "status": str(r[1]),
                    "count": int(r[2]),
                    "min_finished_at": r[3],
                    "max_finished_at": r[4],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT symbol, status, attempts, started_at::text, finished_at::text, receipt "
                "FROM control.stock_supplement_requests "
                "WHERE demanded = true AND status <> 'succeeded' "
                "ORDER BY updated_at DESC LIMIT 30"
            )
            non_succeeded = []
            for r in cur.fetchall():
                rec = r[5] if isinstance(r[5], dict) else {}
                ds_raw = rec.get("datasets") if isinstance(rec.get("datasets"), dict) else {}
                ds_compact = {}
                for k, v in ds_raw.items():
                    if isinstance(v, dict):
                        ds_compact[str(k)] = {
                            "status": v.get("status"),
                            "rows": v.get("rows"),
                            "error_code": v.get("error_code"),
                            "source_ids": v.get("source_ids"),
                        }
                non_succeeded.append(
                    {
                        "symbol": str(r[0]),
                        "status": str(r[1]),
                        "attempts": int(r[2]),
                        "started_at": r[3],
                        "finished_at": r[4],
                        "receipt": {
                            "ready": rec.get("ready"),
                            "cancelled": rec.get("cancelled"),
                            "error_code": rec.get("error_code"),
                            "errors": rec.get("errors"),
                            "datasets": ds_compact,
                        },
                    }
                )
            supp_out["non_succeeded"] = non_succeeded

            cur.execute(
                "SELECT count(*), min(started_at)::text, max(finished_at)::text "
                "FROM control.stock_supplement_requests "
                "WHERE demanded = true AND finished_at >= now() - interval '24 hours'"
            )
            r24 = cur.fetchone()
            supp_out["recent_24h_summary"] = {
                "count": int(r24[0]),
                "min_started_at": r24[1],
                "max_finished_at": r24[2],
            }

            cur.execute(
                "SELECT setting_key, value_json, updated_at::text "
                "FROM control.admin_settings "
                "WHERE setting_key IN ('schedule', 'batch_schedule_epoch') "
                "ORDER BY setting_key"
            )
            supp_out["admin_settings"] = [
                {
                    "setting_key": str(r[0]),
                    "value_json": r[1],
                    "updated_at": r[2],
                }
                for r in cur.fetchall()
            ]
    finally:
        control.close()
except Exception as exc:
    supp_out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_DAILY_SUPP=" + json.dumps(supp_out, sort_keys=True, ensure_ascii=False), flush=True)

# 3. OPS_DAILY_ADAPTERS=
adapters_out = {"adapters": {}, "candidate_endpoints": {}, "tpex_swagger": {}}
token = ""
try:
    from ingestion_core.adapters import CollectionRequest
    from ingestion_core.first_batch import dataset_adapters
    from packages import etf_catalog

    base_url = etf_catalog._proxy_base_url()
    token = etf_catalog._proxy_identity_token(base_url)

    def _summarize_body(raw_bytes):
        if raw_bytes is None:
            return None
        try:
            doc = json.loads(raw_bytes)
        except Exception as exc:
            return {
                "json_type": "non_json",
                "parse_error": f"{type(exc).__name__}:{str(exc)[:80]}",
                "starts_with_bom": raw_bytes.startswith(b"\xef\xbb\xbf"),
                "head": raw_bytes[:200].decode("utf-8", "replace"),
            }
        if isinstance(doc, list):
            first = doc[0] if doc and isinstance(doc[0], dict) else None
            return {
                "json_type": "list",
                "len": len(doc),
                "first_keys": sorted(str(k) for k in first.keys())[:15] if first else [],
                "sample_date": first.get("Date") if first else None,
            }
        if isinstance(doc, dict):
            tables_raw = doc.get("tables")
            tables = None
            if isinstance(tables_raw, list):
                tables = []
                for t in tables_raw[:4]:
                    if not isinstance(t, dict):
                        continue
                    t_fields = t.get("fields") or []
                    t_data = t.get("data") or []
                    row0 = t_data[0] if t_data and isinstance(t_data[0], list) else None
                    tables.append(
                        {
                            "title": str(t.get("title", ""))[:36],
                            "fields_len": len(t_fields),
                            "fields_head": [str(f)[:20] for f in t_fields[:8]],
                            "data_len": len(t_data),
                            "row0_len": len(row0) if row0 is not None else None,
                            "row0_head": [str(x)[:18] for x in row0[:6]] if row0 is not None else None,
                        }
                    )
            return {
                "json_type": "dict",
                "keys": sorted(str(k) for k in doc.keys())[:15],
                "stat": str(doc.get("stat", ""))[:80] if "stat" in doc else None,
                "date": doc.get("date"),
                "data_len": len(doc["data"]) if isinstance(doc.get("data"), list) else None,
                "fields_head": [str(f)[:24] for f in (doc.get("fields") or [])[:10]] if isinstance(doc.get("fields"), list) else None,
                "tables": tables,
            }
        return {"json_type": type(doc).__name__}

    def _direct_fetch(url, timeout=12.0):
        req = Request(
            url,
            headers={
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
                "User-Agent": "Mozilla/5.0 (compatible; JanusAI-Ingestion/1.0; +https://github.com/tommylin15/janus-omniforge)",
            },
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read(4_500_000)
                return {
                    "ok": True,
                    "http_status": int(resp.status),
                    "final_url": str(resp.geturl())[:140],
                    "content_type": resp.headers.get("Content-Type"),
                    "body_len": len(raw),
                    "summary": _summarize_body(raw),
                }, raw
        except HTTPError as err:
            err_body = b""
            try:
                err_body = err.read(500)
            except Exception:
                pass
            return {
                "ok": False,
                "error_type": "HTTPError",
                "http_status": int(err.code),
                "content_type": err.headers.get("Content-Type") if err.headers else None,
                "body_head": err_body[:200].decode("utf-8", "replace"),
            }, None
        except Exception as exc:
            return {
                "ok": False,
                "error_type": type(exc).__name__,
                "error_msg": str(exc)[:180],
            }, None

    def _proxy_fetch(url, timeout=15.0):
        try:
            req = Request(
                base_url + "/fetch",
                data=json.dumps({"url": url, "timeout": float(timeout)}).encode("utf-8"),
                method="POST",
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
            with urlopen(req, timeout=float(timeout) + 6.0) as resp:
                raw = resp.read(4_500_000)
                env = json.loads(raw.decode("utf-8", "replace"))
                body = env.get("body") if isinstance(env, dict) and isinstance(env.get("body"), str) else ""
                err_val = env.get("error") if isinstance(env, dict) else None
                raw_body = body.encode("utf-8") if body else None
                return {
                    "proxy_http_status": int(resp.status),
                    "envelope_status": env.get("status") if isinstance(env, dict) else None,
                    "envelope_http_status": env.get("http_status") if isinstance(env, dict) else None,
                    "envelope_error": str(err_val)[:120] if err_val is not None else None,
                    "final_url": str(env.get("url", ""))[:140] if isinstance(env, dict) else None,
                    "content_type": env.get("content_type") if isinstance(env, dict) else None,
                    "body_len": len(body),
                    "truncated_2mb": len(body) >= 1_999_990,
                    "summary": _summarize_body(raw_body),
                }, raw_body
        except HTTPError as err:
            return {
                "proxy_http_status": int(err.code),
                "envelope_error": err.read(300).decode("utf-8", "replace")[:140],
            }, None
        except Exception as exc:
            return {
                "error_type": type(exc).__name__,
                "error_msg": str(exc)[:180],
            }, None

    def _dry_run_adapter(adapter_key, target_date, raw_bytes):
        if not raw_bytes:
            return {"adapter_ok": False, "reason": "no_body"}
        try:
            adapter = dataset_adapters(transport=lambda _u: raw_bytes)[adapter_key]
            symbols = ("2330", "2317", "2882", "2454") if adapter.market == "TWSE" else ("5274", "8299", "6488", "3293")
            req = CollectionRequest(
                execution_id="diag-probe",
                trace_id="diag-trace",
                source_id=adapter.source_id,
                dataset_id=adapter.dataset_id,
                market=adapter.market,
                symbols=symbols,
                window_start=target_date,
                window_end=target_date,
                timeout_seconds=12.0,
            )
            resp = adapter.fetch(req)
            distinct_symbols = len({str(r.get("symbol", "")) for r in resp.rows if r.get("symbol")})
            metrics_sample = sorted({str(r.get("metric", "")) for r in resp.rows if r.get("metric")})[:6]
            return {
                "adapter_ok": True,
                "rows_count": len(resp.rows),
                "distinct_symbols": distinct_symbols,
                "metrics_sample": metrics_sample,
            }
        except Exception as exc:
            return {
                "adapter_ok": False,
                "error_type": type(exc).__name__,
                "error_msg": str(exc)[:180],
            }

    base_adapters = dataset_adapters(transport=lambda _u: b"[]")
    probe_dates = (date(2026, 12, 4), date(2026, 12, 7))
    target_keys = (
        "twse-financing",
        "twse-securities-lending-short",
        "twse-market-activity",
        "tpex-market-activity",
        "twse-institutional",
        "tpex-securities-lending-short",
    )

    for key in target_keys:
        adapter = base_adapters[key]
        per_date = {}
        for td in probe_dates:
            req = CollectionRequest(
                execution_id="diag-probe",
                trace_id="diag-trace",
                source_id=adapter.source_id,
                dataset_id=adapter.dataset_id,
                market=adapter.market,
                symbols=("2330", "5274"),
                window_start=td,
                window_end=td,
                timeout_seconds=12.0,
            )
            url = adapter.url_builder(req) if adapter.url_builder else adapter.endpoint
            d_meta, d_raw = _direct_fetch(url, timeout=12.0)
            p_meta, p_raw = _proxy_fetch(url, timeout=15.0)
            per_date[td.isoformat()] = {
                "url": url,
                "direct": d_meta,
                "direct_adapter": _dry_run_adapter(key, td, d_raw),
                "proxy": p_meta,
                "proxy_adapter": _dry_run_adapter(key, td, p_raw),
            }
        adapters_out["adapters"][key] = per_date

    candidate_builders = {
        "twse_rwd_TWT93U": lambda td: "https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?" + urlencode({"response": "json", "date": td.strftime("%Y%m%d")}),
        "twse_rwd_TWTB4U": lambda td: "https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?" + urlencode({"response": "json", "date": td.strftime("%Y%m%d")}),
    }
    for cname, builder in candidate_builders.items():
        per_date = {}
        for td in probe_dates:
            url = builder(td)
            d_meta, _ = _direct_fetch(url, timeout=12.0)
            p_meta, _ = _proxy_fetch(url, timeout=15.0)
            per_date[td.isoformat()] = {"url": url, "direct": d_meta, "proxy": p_meta}
        adapters_out["candidate_endpoints"][cname] = per_date

    sw_meta, sw_raw = _proxy_fetch("https://www.tpex.org.tw/openapi/swagger.json", timeout=15.0)
    sw_out = {k: v for k, v in sw_meta.items() if k != "summary"}
    if sw_raw:
        try:
            sw_doc = json.loads(sw_raw.decode("utf-8", "replace").lstrip("\ufeff"))
            paths = sw_doc.get("paths") or {}
            sw_out["total_paths"] = len(paths)
            matched = []
            tokens = ("intraday", "day", "margin", "sbl", "short", "credit", "lend")
            for p in sorted(paths):
                low = p.lower()
                if any(tok in low for tok in tokens):
                    methods = paths[p]
                    summary = ""
                    if isinstance(methods, dict) and isinstance(methods.get("get"), dict):
                        summary = str(methods["get"].get("summary") or "")[:40]
                    matched.append({"path": p, "summary": summary})
                    if len(matched) >= 25:
                        break
            sw_out["matched_paths"] = matched
        except Exception as exc:
            sw_out["parse_error"] = f"{type(exc).__name__}:{str(exc)[:120]}"
    adapters_out["tpex_swagger"] = sw_out
except Exception as exc:
    adapters_out["probe_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
finally:
    token = ""

print("OPS_DAILY_ADAPTERS=" + json.dumps(adapters_out, sort_keys=True, ensure_ascii=False), flush=True)
"""


def _collect_recent_ingestion_failure_logs() -> dict[str, Any]:
    listing = rollout.cloud(f"{rollout.ROOT}/jobs/janus-ingestion-core/executions?pageSize=20")
    executions = (listing.get("executions") or [])[:20]
    summaries: list[dict[str, Any]] = []
    for ex in executions:
        exe_name = str(ex.get("name") or "").rsplit("/", 1)[-1]
        containers = ((ex.get("template") or {}).get("containers")) or []
        c0 = containers[0] if containers else {}
        env_map = {
            str(e.get("name")): e.get("value")
            for e in (c0.get("env") or [])
            if isinstance(e, dict) and e.get("name") and "value" in e
        }
        args = c0.get("args") or []
        summaries.append(
            {
                "name": exe_name,
                "createTime": ex.get("createTime"),
                "completionTime": ex.get("completionTime"),
                "succeededCount": ex.get("succeededCount", 0),
                "failedCount": ex.get("failedCount", 0),
                "unified_collection_env": env_map.get("JANUS_UNIFIED_COLLECTION"),
                "supplement_mode_env": env_map.get("JANUS_DATA_SUPPLEMENT_MODE"),
                "ingestion_date_env": env_map.get("INGESTION_DATE"),
                "args_is_override": bool(args),
            }
        )

    selected = [s["name"] for s in summaries if s.get("unified_collection_env") == "true"][:3]
    if not selected:
        selected = [s["name"] for s in summaries if not s.get("args_is_override")][:3]

    logs_by_execution: dict[str, Any] = {}
    for exe in selected:
        query = (
            'resource.type="cloud_run_job" '
            'AND resource.labels.job_name="janus-ingestion-core" '
            f'AND labels."run.googleapis.com/execution_name"="{exe}"'
        )
        proc = subprocess.run(
            [
                "gcloud",
                "logging",
                "read",
                query,
                f"--project={rollout.PROJECT}",
                "--freshness=30d",
                "--limit=120",
                "--format=json",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            logs_by_execution[exe] = {"error": f"gcloud_exit_{proc.returncode}"}
            continue
        entries = json.loads(proc.stdout or "[]")
        entries.sort(key=lambda item: str(item.get("timestamp") or ""))
        compact_entries: list[dict[str, Any]] = []
        for entry in entries:
            payload = entry.get("jsonPayload")
            text_payload = (entry.get("textPayload") or "").strip()
            if not isinstance(payload, dict) and text_payload.startswith("{"):
                try:
                    maybe_json = json.loads(text_payload)
                    if isinstance(maybe_json, dict):
                        payload = maybe_json
                except json.JSONDecodeError:
                    payload = None
            if isinstance(payload, dict):
                collection = payload.get("collection")
                compact_entries.append(
                    {
                        "timestamp": entry.get("timestamp"),
                        "severity": entry.get("severity"),
                        "operation": payload.get("operation"),
                        "status": payload.get("status"),
                        "error_code": payload.get("error_code"),
                        "failures": payload.get("failures"),
                        "collection_status": collection.get("status") if isinstance(collection, dict) else None,
                        "stock_supplement": payload.get("stock_supplement"),
                        "etf_catalog": payload.get("etf_catalog"),
                        "corporate_actions": payload.get("corporate_actions"),
                    }
                )
            elif text_payload:
                compact_entries.append(
                    {
                        "timestamp": entry.get("timestamp"),
                        "severity": entry.get("severity"),
                        "text": text_payload[:200],
                    }
                )
        logs_by_execution[exe] = compact_entries[-16:]

    return {
        "executions": summaries[:8],
        "selected_for_logs": selected,
        "logs_by_execution": logs_by_execution,
    }


def _run_ephemeral_multi_diag(
    *,
    job_name: str,
    script: str,
    markers: dict[str, str],
    timeout_seconds: str = "240s",
) -> dict[str, Any]:
    rollout.wait_for_terminal_executions(timeout=180)
    job_data = rollout.job(job_name)
    containers = job_data["template"]["template"]["containers"]
    if len(containers) != 1:
        raise ValueError(f"{job_name}_single_container_required")
    container = containers[0]
    command = container.get("command") or []
    if command not in ([], ["python"]):
        raise ValueError(f"{job_name}_container_entrypoint_not_expected")

    override: dict[str, Any] = {
        "args": (["-c", script] if command else ["python", "-c", script]),
        "env": [],
    }
    if container.get("name"):
        override["name"] = container["name"]

    operation = rollout.cloud(
        f"{rollout.ROOT}/jobs/{job_name}:run",
        {
            "etag": job_data["etag"],
            "overrides": {
                "taskCount": 1,
                "timeout": timeout_seconds,
                "containerOverrides": [override],
            },
        },
        "POST",
    )
    op_name = operation.get("name", "")
    if not op_name.startswith(rollout.ROOT + "/operations/"):
        raise RuntimeError(f"{job_name}_operation_invalid")

    deadline = time.monotonic() + 360
    while not operation.get("done") and time.monotonic() < deadline:
        time.sleep(5)
        operation = rollout.cloud(op_name)
    if not operation.get("done"):
        raise RuntimeError(f"{job_name}_timeout")
    if operation.get("error"):
        raise RuntimeError(f"{job_name}_operation_error:{str(operation.get('error'))[:140]}")

    execution = operation.get("response") or {}
    if not rollout.terminal(execution) or execution.get("succeededCount") != 1:
        raise RuntimeError(f"{job_name}_execution_failed")

    exe_name = str(execution.get("name", "")).rsplit("/", 1)[-1]
    if not re.fullmatch(rf"{re.escape(job_name)}-[a-z0-9]+", exe_name):
        raise RuntimeError(f"{job_name}_execution_name_invalid")

    query = (
        'resource.type="cloud_run_job" '
        f'AND resource.labels.job_name="{job_name}" '
        f'AND labels."run.googleapis.com/execution_name"="{exe_name}"'
    )
    found: dict[str, Any] = {}
    for attempt in range(10):
        proc = subprocess.run(
            [
                "gcloud",
                "logging",
                "read",
                query,
                f"--project={rollout.PROJECT}",
                "--freshness=30m",
                "--limit=200",
                "--format=json",
            ],
            check=True,
            text=True,
            capture_output=True,
            timeout=45,
        )
        for entry in json.loads(proc.stdout or "[]"):
            text = entry.get("textPayload") or ""
            for line in text.splitlines():
                for out_key, marker in markers.items():
                    if out_key not in found and line.startswith(marker):
                        found[out_key] = json.loads(line[len(marker) :])
        if set(found) == set(markers):
            break
        if attempt < 9:
            time.sleep(5)

    missing = sorted(set(markers) - set(found))
    if missing:
        raise RuntimeError(f"diag_log_markers_missing_for_{exe_name}:{','.join(missing)}")

    return {"execution_name": exe_name, **found}


DAILY_DETAILS_PROBE_SCRIPT = r"""
from datetime import date, datetime, timedelta, timezone
import json
import os
import traceback
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

# 1. OPS_D15_COV=
cov_out = {
    "db": {},
    "adapters_coverage": {},
    "twse_t86_allbut0999": {},
    "tpex_web_margin_balance": {},
    "tpex_web_margin_sbl": {},
}
symbol_markets = {}
members_by_market = {"TWSE": set(), "TPEX": set()}
try:
    from ingestion_core.__main__ import _control_plane
    from ingestion_core.adapters import CollectionRequest
    from ingestion_core.first_batch import dataset_adapters
    from ingestion_core.full_market import coverage_receipt
    from packages import etf_catalog

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT symbol, market FROM control.stock_master "
                "WHERE symbol = ANY(%s)",
                (["3363", "2413", "2344", "2891", "3491"],),
            )
            symbol_markets = {str(r[0]): str(r[1]) for r in cur.fetchall()}

            cur.execute(
                "SELECT source_id, dataset_id, success_count, failure_count, "
                "last_fetched_at::text, latest_observation_at::text, "
                "last_state, expected_symbols, received_symbols "
                "FROM control.source_health ORDER BY dataset_id, source_id"
            )
            cov_out["db"]["source_health"] = [
                {
                    "source_id": str(r[0]),
                    "dataset_id": str(r[1]),
                    "success_count": int(r[2]),
                    "failure_count": int(r[3]),
                    "last_fetched_at": r[4],
                    "latest_observation_at": r[5],
                    "last_state": r[6],
                    "expected_symbols": r[7],
                    "received_symbols": r[8],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT execution_id::text, status, requested_at::text, "
                "finished_at::text, error_code "
                "FROM control.executions "
                "WHERE COALESCE(request_options->>'operation', '') <> 'stock-supplement' "
                "  AND trigger_type = 'collection' "
                "ORDER BY requested_at DESC LIMIT 4"
            )
            recent_execs = [
                {
                    "execution_id": str(r[0]),
                    "status": str(r[1]),
                    "requested_at": r[2],
                    "finished_at": r[3],
                    "error_code": r[4],
                }
                for r in cur.fetchall()
            ]
            cov_out["db"]["recent_executions"] = recent_execs
            eids = [e["execution_id"] for e in recent_execs]
            if eids:
                cur.execute(
                    "SELECT execution_id::text, item_key, source_id, dataset_id, "
                    "state, rows_received, error_code "
                    "FROM control.execution_items "
                    "WHERE execution_id::text = ANY(%s) AND state <> 'success' "
                    "ORDER BY execution_id, dataset_id, source_id, item_key",
                    (eids,),
                )
                cov_out["db"]["non_success_items"] = [
                    {
                        "execution_id": str(r[0])[:8],
                        "item_key": str(r[1]),
                        "source_id": str(r[2]),
                        "dataset_id": str(r[3]),
                        "state": str(r[4]),
                        "rows_received": int(r[5]),
                        "error_code": r[6],
                    }
                    for r in cur.fetchall()
                ]
            else:
                cov_out["db"]["non_success_items"] = []

            try:
                cur.execute(
                    "SELECT symbol, metric, as_of_date::text, "
                    "payload_json->>'status', payload_json->>'count', "
                    "payload_json->>'months_with_valid_observation', "
                    "payload_json->>'earliest', payload_json->>'latest' "
                    "FROM control.stock_valuation_five_year "
                    "WHERE symbol = ANY(%s) ORDER BY symbol, metric",
                    (["3363", "2413", "2344", "2891", "3491"],),
                )
                cov_out["db"]["stock_valuation_five_year"] = [
                    {
                        "symbol": str(r[0]),
                        "metric": str(r[1]),
                        "as_of_date": r[2],
                        "status": r[3],
                        "count": int(r[4]) if r[4] is not None else None,
                        "months": int(r[5]) if r[5] is not None else None,
                        "earliest": r[6],
                        "latest": r[7],
                    }
                    for r in cur.fetchall()
                ]
            except Exception as exc:
                cov_out["db"]["stock_valuation_five_year_err"] = f"{type(exc).__name__}:{str(exc)[:140]}"

            universe = control.full_market_snapshot()
            for item in universe.get("items") or []:
                mkt = item.get("market")
                if mkt in members_by_market:
                    members_by_market[mkt].add(str(item.get("symbol")))
            cov_out["db"]["universe_status"] = universe.get("status")
            cov_out["db"]["universe_counts"] = {k: len(v) for k, v in members_by_market.items()}
    finally:
        control.close()

    token = ""
    try:
        base_url = etf_catalog._proxy_base_url()
        token = etf_catalog._proxy_identity_token(base_url)

        def _proxy_fetch(url, timeout=15.0):
            try:
                req = Request(
                    base_url + "/fetch",
                    data=json.dumps({"url": url, "timeout": float(timeout)}).encode("utf-8"),
                    method="POST",
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                )
                with urlopen(req, timeout=float(timeout) + 6.0) as resp:
                    raw = resp.read(4_500_000)
                    env = json.loads(raw.decode("utf-8", "replace"))
                    body = env.get("body") if isinstance(env, dict) and isinstance(env.get("body"), str) else ""
                    err_val = env.get("error") if isinstance(env, dict) else None
                    raw_body = body.encode("utf-8") if body else None
                    return {
                        "proxy_http_status": int(resp.status),
                        "envelope_status": env.get("status") if isinstance(env, dict) else None,
                        "envelope_http_status": env.get("http_status") if isinstance(env, dict) else None,
                        "envelope_error": str(err_val)[:120] if err_val is not None else None,
                        "body_len": len(body),
                        "truncated_2mb": len(body) >= 1_999_990,
                    }, raw_body
            except HTTPError as err:
                return {"proxy_http_status": int(err.code), "envelope_error": err.read(300).decode("utf-8", "replace")[:140]}, None
            except Exception as exc:
                return {"error": f"{type(exc).__name__}:{str(exc)[:140]}"}, None

        def _compact_receipt(expected_set, received_set, market):
            rec = coverage_receipt(expected_set, received_set, market)
            missing = rec.pop("missing", [])
            rec["missing_sample"] = missing[:5]
            return rec

        base_adapters = dataset_adapters(transport=lambda _u: b"[]")
        probe_dates = (date(2026, 12, 4), date(2026, 12, 7))
        for key in (
            "twse-financing",
            "twse-securities-lending-short",
            "twse-market-activity",
            "tpex-market-activity",
            "tpex-financing",
            "tpex-securities-lending-short",
        ):
            adapter = base_adapters[key]
            mkt = adapter.market
            expected_set = members_by_market.get(mkt, set())
            per_date = {}
            for td in probe_dates:
                req = CollectionRequest(
                    execution_id="d15-probe",
                    trace_id="d15-trace",
                    source_id=adapter.source_id,
                    dataset_id=adapter.dataset_id,
                    market=mkt,
                    symbols=("2330", "5274"),
                    window_start=td,
                    window_end=td,
                    timeout_seconds=12.0,
                )
                url = adapter.url_builder(req) if adapter.url_builder else adapter.endpoint
                meta, raw_body = _proxy_fetch(url, timeout=15.0)
                if not raw_body:
                    per_date[td.isoformat()] = {"meta": meta, "adapter_ok": False, "reason": "no_body"}
                    continue
                try:
                    resp = dataset_adapters(transport=lambda _u, b=raw_body: b)[key].fetch(req)
                    received_for_date = {
                        str(r.get("symbol", ""))
                        for r in resp.rows
                        if str(r.get("trade_date", ""))[:10] == td.isoformat()
                        and (adapter.dataset_id not in {"financing", "securities_lending_short", "day_trading"} or r.get("value") is not None)
                    }
                    received_any_date = {
                        str(r.get("symbol", ""))
                        for r in resp.rows
                        if adapter.dataset_id not in {"financing", "securities_lending_short", "day_trading"} or r.get("value") is not None
                    }
                    trade_dates = sorted({str(r.get("trade_date", ""))[:10] for r in resp.rows if r.get("trade_date")})[:8]
                    per_date[td.isoformat()] = {
                        "meta": meta,
                        "adapter_ok": True,
                        "rows_count": len(resp.rows),
                        "trade_dates": trade_dates,
                        "coverage_for_date": _compact_receipt(expected_set, received_for_date, mkt),
                        "coverage_any_date": _compact_receipt(expected_set, received_any_date, mkt),
                    }
                except Exception as exc:
                    per_date[td.isoformat()] = {
                        "meta": meta,
                        "adapter_ok": False,
                        "error_type": type(exc).__name__,
                        "error_msg": str(exc)[:160],
                    }
            cov_out["adapters_coverage"][key] = per_date

        # Test T86 selectType=ALLBUT0999 for 2026-12-07
        t86_url = "https://www.twse.com.tw/rwd/zh/fund/T86?" + urlencode(
            {"selectType": "ALLBUT0999", "response": "json", "date": "20261207"}
        )
        t86_meta, t86_raw = _proxy_fetch(t86_url, timeout=15.0)
        if t86_raw:
            try:
                td = date(2026, 12, 7)
                t86_adapter = dataset_adapters(transport=lambda _u, b=t86_raw: b)["twse-institutional"]
                t86_req = CollectionRequest("d15", "d15", "twse", "institutional", "TWSE", ("2330",), td, td, 12.0)
                t86_resp = t86_adapter.fetch(t86_req)
                rec_syms = {str(r.get("symbol", "")) for r in t86_resp.rows if str(r.get("trade_date", ""))[:10] == "2026-12-07"}
                cov_out["twse_t86_allbut0999"] = {
                    "url": t86_url,
                    "meta": t86_meta,
                    "adapter_ok": True,
                    "rows_count": len(t86_resp.rows),
                    "coverage_for_date": _compact_receipt(members_by_market["TWSE"], rec_syms, "TWSE"),
                }
            except Exception as exc:
                cov_out["twse_t86_allbut0999"] = {"url": t86_url, "meta": t86_meta, "adapter_ok": False, "error": f"{type(exc).__name__}:{str(exc)[:160]}"}
        else:
            cov_out["twse_t86_allbut0999"] = {"url": t86_url, "meta": t86_meta, "adapter_ok": False}

        def _probe_tpex_web(path):
            out = {}
            tpex_set = members_by_market["TPEX"]
            for td in probe_dates:
                url = f"https://www.tpex.org.tw{path}?" + urlencode({"date": td.strftime("%Y/%m/%d"), "id": "", "response": "json"})
                meta, raw_b = _proxy_fetch(url, timeout=15.0)
                entry = {"url": url, "meta": meta}
                if raw_b:
                    try:
                        doc = json.loads(raw_b)
                        entry["json_type"] = type(doc).__name__
                        if isinstance(doc, dict):
                            entry["stat"] = str(doc.get("stat", ""))[:60] if "stat" in doc else None
                            entry["date"] = doc.get("date")
                            entry["keys"] = sorted(str(k) for k in doc.keys())[:12]
                            tables = []
                            for t in (doc.get("tables") or [])[:4]:
                                if not isinstance(t, dict):
                                    continue
                                data_rows = t.get("data") or []
                                col0 = {str(r[0]).strip() for r in data_rows if isinstance(r, list) and r}
                                tables.append({
                                    "title": str(t.get("title", ""))[:36],
                                    "fields_len": len(t.get("fields") or []),
                                    "fields_head": [str(f)[:20] for f in (t.get("fields") or [])[:10]],
                                    "data_len": len(data_rows),
                                    "tpex_overlap": len(col0 & tpex_set),
                                    "row0_head": [str(x)[:18] for x in (data_rows[0][:8] if data_rows and isinstance(data_rows[0], list) else [])],
                                })
                            entry["tables"] = tables
                    except Exception as exc:
                        entry["parse_error"] = f"{type(exc).__name__}:{str(exc)[:120]}"
                        entry["head"] = raw_b[:160].decode("utf-8", "replace")
                out[td.isoformat()] = entry
            return out

        cov_out["tpex_web_margin_balance"] = _probe_tpex_web("/www/zh-tw/margin/balance")
        cov_out["tpex_web_margin_sbl"] = _probe_tpex_web("/www/zh-tw/margin/sbl")
    finally:
        token = ""
except Exception as exc:
    cov_out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_D15_COV=" + json.dumps(cov_out, sort_keys=True, ensure_ascii=True), flush=True)

# 2. OPS_D15_SUPP_DIAG= (strictly read-only Iceberg core + FinMind dry-run)
supp_diag = {"2891_revenue": {}, "3491_ohlcv": {}, "symbol_markets": symbol_markets}
core = None
try:
    from ingestion_core.__main__ import _iceberg_core
    from ingestion_core.data_supplement import _fetch, _rows
    from ingestion_core.dq import validate_ohlcv
    from ingestion_core.stock_supplement import revenue_months
    from ingestion_core.supplement_sources import finmind_rows, parse_prices, parse_revenue

    core_bucket = os.environ.get("CORE_BUCKET", "").strip()
    core = _iceberg_core(core_bucket, read_only=True)
    taipei_today = datetime.now(ZoneInfo("Asia/Taipei")).date()
    today = date(2026, 12, 7)
    supp_diag["taipei_today"] = taipei_today.isoformat()
    supp_diag["probe_today"] = today.isoformat()

    # Diagnose 2891 revenue
    rev_diag = {}
    try:
        existing_2891 = _rows(core, "financials", ("2891",))
        rev_rows = [
            r for r in existing_2891
            if str(r.get("metric", "")).startswith("monthly_revenue")
            and r.get("unit") in {"TWD", "TWD_thousands"}
        ]
        none_month = [r for r in rev_rows if r.get("fiscal_month") is None]
        none_year = [r for r in rev_rows if r.get("fiscal_year") is None]
        existing_periods = {
            (int(r["fiscal_year"]), int(r["fiscal_month"]))
            for r in rev_rows
            if r.get("period_basis") == "monthly" and r.get("value") is not None and r.get("fiscal_month")
        }
        expected_months = sorted(revenue_months(today))
        missing_months = sorted(set(revenue_months(today)) - existing_periods)
        rev_diag["existing_total_financials"] = len(existing_2891)
        rev_diag["existing_rev_metric_unit_count"] = len(rev_rows)
        rev_diag["none_fiscal_month_count"] = len(none_month)
        rev_diag["none_fiscal_year_count"] = len(none_year)
        rev_diag["source_ids"] = sorted({str(r.get("source_id")) for r in rev_rows})
        rev_diag["period_bases"] = sorted({str(r.get("period_basis")) for r in rev_rows})
        rev_diag["sample_none_fiscal_month"] = [
            {
                "fiscal_year": r.get("fiscal_year"),
                "fiscal_quarter": r.get("fiscal_quarter"),
                "fiscal_month": r.get("fiscal_month"),
                "metric": r.get("metric"),
                "unit": r.get("unit"),
                "period_basis": r.get("period_basis"),
                "source_id": r.get("source_id"),
                "fiscal_period_end": r.get("fiscal_period_end"),
                "provenance_id_present": bool(r.get("provenance_id")),
            }
            for r in none_month[:8]
        ]
        rev_diag["existing_periods_covered"] = sorted(existing_periods)
        rev_diag["expected_months_count"] = len(expected_months)
        rev_diag["missing_months"] = missing_months
        rev_diag["reused_guard_passes"] = (set(revenue_months(today)) <= existing_periods)

        # Simulate FinMind + line 153 + line 191 in memory
        start_rev = today - timedelta(days=550)
        fm_rev_url = "https://api.finmindtrade.com/api/v4/data?" + urlencode({
            "dataset": "TaiwanStockMonthRevenue",
            "data_id": "2891",
            "start_date": start_rev.isoformat(),
            "end_date": today.isoformat(),
        })
        try:
            raw_rev, _ = _fetch(fm_rev_url)
            now_iso = datetime.now(timezone.utc).isoformat()
            parsed_rev = parse_revenue(raw_rev, "2891", start=start_rev, end=today, received_at=now_iso)
            rev_diag["finmind_parsed_count"] = len(parsed_rev)
            rev_diag["finmind_filtered_count"] = len([r for r in parsed_rev if (r["fiscal_year"], r["fiscal_month"]) in revenue_months(today)])
        except Exception as exc:
            rev_diag["finmind_fetch_or_parse_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

        try:
            _known = {
                (int(r["fiscal_year"]), int(r.get("fiscal_month") or r["fiscal_quarter"]))
                for r in existing_2891
                if r.get("value") is not None
                and r.get("provenance_id")
                and str(r.get("metric", "")).startswith("monthly_revenue")
                and r.get("unit") in {"TWD", "TWD_thousands"}
            }
            rev_diag["sim_known_ok"] = True
            rev_diag["sim_known_count"] = len(_known)
        except Exception as exc:
            rev_diag["sim_known_ok"] = False
            rev_diag["sim_known_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            rev_diag["sim_known_tb"] = traceback.format_exc()[-400:]

        try:
            _persisted = [
                r for r in existing_2891
                if r.get("source_id") in {"twse", "tpex", "mops", "finmind", "yahoo-finance"}
                and r.get("provenance_id")
                and str(r.get("metric", "")).startswith("monthly_revenue")
                and r.get("unit") in {"TWD", "TWD_thousands"}
            ]
            _periods = {(int(r["fiscal_year"]), int(r["fiscal_month"])) for r in _persisted}
            rev_diag["sim_line191_ok"] = True
            rev_diag["sim_line191_count"] = len(_periods)
        except Exception as exc:
            rev_diag["sim_line191_ok"] = False
            rev_diag["sim_line191_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            rev_diag["sim_line191_tb"] = traceback.format_exc()[-400:]
    except Exception as exc:
        rev_diag["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
    supp_diag["2891_revenue"] = rev_diag

    # Diagnose 3491 ohlcv
    ohlcv_diag = {}
    try:
        start_px = today - timedelta(days=400)
        mkt_3491 = symbol_markets.get("3491", "TPEX")
        existing_3491 = _rows(
            core, "ohlcv", ("3491",),
            date_field="trade_date", start_date=start_px.isoformat(), end_date=today.isoformat(),
        )
        ex_dates = sorted({str(r.get("trade_date"))[:10] for r in existing_3491 if r.get("close") is not None})
        ohlcv_diag["market"] = mkt_3491
        ohlcv_diag["existing_count"] = len(existing_3491)
        ohlcv_diag["existing_distinct_dates"] = len(ex_dates)
        ohlcv_diag["existing_min_date"] = ex_dates[0] if ex_dates else None
        ohlcv_diag["existing_max_date"] = ex_dates[-1] if ex_dates else None
        ohlcv_diag["existing_sources"] = sorted({str(r.get("source_id")) for r in existing_3491})

        fm_px_url = "https://api.finmindtrade.com/api/v4/data?" + urlencode({
            "dataset": "TaiwanStockPrice",
            "data_id": "3491",
            "start_date": start_px.isoformat(),
            "end_date": today.isoformat(),
        })
        try:
            raw_px, _ = _fetch(fm_px_url)
            now_iso = datetime.now(timezone.utc).isoformat()
            try:
                rows_raw = finmind_rows(raw_px, "3491", start_px, today)
                ohlcv_diag["finmind_rows_count"] = len(rows_raw)
                ohlcv_diag["finmind_min_date"] = min(str(r.get("date")) for r in rows_raw) if rows_raw else None
                ohlcv_diag["finmind_max_date"] = max(str(r.get("date")) for r in rows_raw) if rows_raw else None
                cand_rows = []
                num_err = None
                try:
                    cand_rows = [
                        {
                            "symbol": "3491",
                            "market": mkt_3491,
                            "trade_date": row["date"],
                            "open": str(row["open"]),
                            "high": str(row["max"]),
                            "low": str(row["min"]),
                            "close": str(row["close"]),
                            "volume_shares": str(row["Trading_Volume"]),
                            "turnover_twd": str(row["Trading_money"]),
                            "source_id": "finmind",
                            "observed_at": now_iso,
                        }
                        for row in rows_raw
                    ]
                except Exception as exc:
                    num_err = f"{type(exc).__name__}:{str(exc)[:160]}"
                if num_err:
                    ohlcv_diag["cand_build_error"] = num_err
                else:
                    dq = validate_ohlcv(cand_rows, analysis_as_of=today)
                    ohlcv_diag["dq_accepted_count"] = len(dq.accepted)
                    ohlcv_diag["dq_quarantined_count"] = len(dq.quarantined)
                    ohlcv_diag["dq_warnings_count"] = len(dq.warnings)
                    ohlcv_diag["dq_quarantined_sample"] = [
                        {
                            "trade_date": r.get("trade_date"),
                            "open": r.get("open"),
                            "high": r.get("high"),
                            "low": r.get("low"),
                            "close": r.get("close"),
                            "volume_shares": r.get("volume_shares"),
                            "violations": [v.to_dict() for v in vs],
                        }
                        for r, vs in dq.quarantined[:5]
                    ]
            except Exception as exc:
                ohlcv_diag["finmind_rows_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

            try:
                parsed_px = parse_prices(raw_px, "3491", mkt_3491, start=start_px, end=today, received_at=now_iso)
                ohlcv_diag["parse_prices_ok"] = True
                ohlcv_diag["parse_prices_count"] = len(parsed_px)
            except Exception as exc:
                ohlcv_diag["parse_prices_ok"] = False
                ohlcv_diag["parse_prices_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
        except Exception as exc:
            ohlcv_diag["finmind_fetch_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
    except Exception as exc:
        ohlcv_diag["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
    supp_diag["3491_ohlcv"] = ohlcv_diag
except Exception as exc:
    supp_diag["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
finally:
    if core is not None:
        core.close()

print("OPS_D15_SUPP_DIAG=" + json.dumps(supp_diag, sort_keys=True, ensure_ascii=True), flush=True)
"""


VERIFY_DAILY_FIX_SCRIPT = r"""
from datetime import date, datetime, timedelta, timezone
import json
import os
import traceback
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

# 1. OPS_VERIFY_DB=
db_out = {}
symbol_markets = {}
try:
    from ingestion_core.__main__ import _control_plane
    from ingestion_core.stage import GcsObjectStore

    control = _control_plane()
    recent_eids = []
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT symbol, market FROM control.stock_master "
                "WHERE symbol = ANY(%s)",
                (["2891", "3491", "3363", "2413", "2344"],),
            )
            symbol_markets = {str(r[0]): str(r[1]) for r in cur.fetchall()}

            cur.execute(
                "SELECT occurrence_id, state->>'batch', state->>'status', state->>'origin', "
                "left(COALESCE(state->>'reason', state->>'error', ''), 120), "
                "state->>'execution', updated_at::text "
                "FROM control.batch_occurrences "
                "WHERE state->>'batch' IN ('ingestion', 'market-screening', 'private', 'serving-prune') "
                "ORDER BY updated_at DESC, occurrence_id LIMIT 20"
            )
            db_out["batch_occurrences"] = [
                {
                    "occurrence_id": str(r[0]),
                    "batch": r[1],
                    "status": r[2],
                    "origin": r[3],
                    "reason": r[4] or None,
                    "execution_tail": str(r[5]).rsplit("/", 1)[-1] if r[5] else None,
                    "updated_at": r[6],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT cursor_key, last_observed_at::text, last_success_at::text, "
                "coverage_json->>'date', coverage_json->>'status', "
                "coverage_json->>'coverage_accepted', coverage_json->>'expected_count', "
                "coverage_json->>'received_count', coverage_json->>'missing_count' "
                "FROM control.collection_cursors "
                "WHERE cursor_key LIKE %s ORDER BY cursor_key",
                ("%:market",),
            )
            db_out["market_cursors"] = [
                {
                    "cursor_key": str(r[0]),
                    "last_observed_at": r[1],
                    "last_success_at": r[2],
                    "cov_date": r[3],
                    "cov_status": r[4],
                    "cov_accepted": r[5],
                    "expected_count": int(r[6]) if r[6] is not None else None,
                    "received_count": int(r[7]) if r[7] is not None else None,
                    "missing_count": int(r[8]) if r[8] is not None else None,
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT source_id, dataset_id, last_state, last_fetched_at::text, "
                "latest_observation_at::text, expected_symbols, received_symbols "
                "FROM control.source_health ORDER BY dataset_id, source_id"
            )
            db_out["source_health"] = [
                {
                    "source_id": str(r[0]),
                    "dataset_id": str(r[1]),
                    "last_state": r[2],
                    "last_fetched_at": r[3],
                    "latest_observation_at": r[4],
                    "expected_symbols": r[5],
                    "received_symbols": r[6],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT execution_id::text, config_id, status, requested_at::text, "
                "finished_at::text, error_code, request_options "
                "FROM control.executions "
                "WHERE COALESCE(request_options->>'operation', '') <> 'stock-supplement' "
                "  AND trigger_type = 'collection' "
                "ORDER BY requested_at DESC LIMIT 3"
            )
            exec_rows = [
                {
                    "execution_id": str(r[0]),
                    "config_id": str(r[1]),
                    "status": str(r[2]),
                    "requested_at": r[3],
                    "finished_at": r[4],
                    "error_code": r[5],
                    "request_options": r[6],
                }
                for r in cur.fetchall()
            ]
            db_out["recent_executions"] = exec_rows
            recent_eids = [e["execution_id"] for e in exec_rows]

            if recent_eids:
                cur.execute(
                    "SELECT execution_id::text, item_key, source_id, dataset_id, state, "
                    "rows_received, cache_hit, error_code, left(COALESCE(safe_message, ''), 120) "
                    "FROM control.execution_items "
                    "WHERE execution_id::text = %s AND state <> 'success' "
                    "ORDER BY dataset_id, source_id, item_key LIMIT 40",
                    (recent_eids[0],),
                )
                db_out["latest_non_success_items"] = [
                    {
                        "execution_id": str(r[0])[:8],
                        "item_key": str(r[1]),
                        "source_id": str(r[2]),
                        "dataset_id": str(r[3]),
                        "state": str(r[4]),
                        "rows_received": int(r[5]),
                        "cache_hit": bool(r[6]),
                        "error_code": r[7],
                        "safe_message": r[8] or None,
                    }
                    for r in cur.fetchall()
                ]
            else:
                db_out["latest_non_success_items"] = []

            cur.execute(
                "SELECT demanded, status, count(*), max(finished_at)::text "
                "FROM control.stock_supplement_requests "
                "GROUP BY demanded, status ORDER BY demanded DESC, status"
            )
            db_out["stock_supplement_counts"] = [
                {
                    "demanded": bool(r[0]),
                    "status": str(r[1]),
                    "count": int(r[2]),
                    "max_finished_at": r[3],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT symbol, status, attempts, started_at::text, finished_at::text, "
                "receipt->'datasets', receipt->'errors' "
                "FROM control.stock_supplement_requests "
                "WHERE symbol = ANY(%s) OR (demanded = true AND status <> 'succeeded') "
                "ORDER BY symbol LIMIT 30",
                (["2891", "3491", "3363", "2413", "2344"],),
            )
            db_out["stock_supplement_focus"] = [
                {
                    "symbol": str(r[0]),
                    "status": str(r[1]),
                    "attempts": int(r[2]),
                    "started_at": r[3],
                    "finished_at": r[4],
                    "datasets": {
                        str(k): {
                            "status": v.get("status"),
                            "rows": v.get("rows"),
                            "error_code": v.get("error_code"),
                        }
                        for k, v in (r[5] or {}).items()
                        if isinstance(v, dict)
                    },
                    "errors": r[6] or [],
                }
                for r in cur.fetchall()
            ]
    finally:
        control.close()

    core_bucket = os.environ.get("CORE_BUCKET", "").strip()
    if core_bucket and recent_eids:
        store = GcsObjectStore(core_bucket)
        try:
            raw_inv = store.read(f"executions/{recent_eids[0]}/coverage-inventory.json")
            doc = json.loads(raw_inv.decode("utf-8"))
            db_out["latest_coverage_inventory"] = {
                "execution_id": recent_eids[0],
                "coverage_status": doc.get("coverage_status"),
                "coverage_accepted": doc.get("coverage_accepted"),
                "universe_status": doc.get("universe_status"),
                "items": [
                    {
                        "date": item.get("date"),
                        "dataset": item.get("dataset"),
                        "source": item.get("source"),
                        "market": item.get("market"),
                        "status": item.get("status"),
                        "coverage_accepted": item.get("coverage_accepted"),
                        "expected_count": item.get("expected_count"),
                        "received_count": item.get("received_count"),
                        "missing_count": item.get("missing_count"),
                        "missing_ratio": item.get("missing_ratio"),
                        "reason": item.get("reason"),
                        "cache_hit": item.get("cache_hit"),
                    }
                    for item in (doc.get("items") or [])
                    if isinstance(item, dict)
                ],
            }
        except Exception as exc:
            db_out["latest_coverage_inventory_err"] = f"{type(exc).__name__}:{str(exc)[:140]}"
except Exception as exc:
    db_out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_VERIFY_DB=" + json.dumps(db_out, sort_keys=True, ensure_ascii=True), flush=True)

# 2. OPS_VERIFY_SUPP= (read-only live dry-run of fixed 5 stock_supplement paths)
supp_out = {"2891_revenue": {}, "3491_ohlcv": {}, "valuation_ready": {}}
core = None
try:
    from ingestion_core.__main__ import _iceberg_core
    from ingestion_core.data_supplement import _fetch, _rows
    from ingestion_core.stock_supplement import _is_verified_financial_row, revenue_months
    from ingestion_core.supplement_sources import parse_prices
    from ingestion_core.valuation_history import two_year_profile

    core_bucket = os.environ.get("CORE_BUCKET", "").strip()
    core = _iceberg_core(core_bucket, read_only=True)
    taipei_today = datetime.now(ZoneInfo("Asia/Taipei")).date()
    as_of = date(2026, 12, 7)
    supp_out["taipei_today"] = taipei_today.isoformat()

    try:
        ex_2891 = _rows(core, "financials", ("2891",))
        rev_filtered = [
            r for r in ex_2891
            if r.get("source_id") in {"twse", "tpex", "mops", "finmind", "yahoo-finance"}
            and r.get("provenance_id")
            and _is_verified_financial_row(r, "revenue")
        ]
        rev_periods = {(int(r["fiscal_year"]), int(r["fiscal_month"])) for r in rev_filtered}
        expected_months = revenue_months(taipei_today)
        supp_out["2891_revenue"] = {
            "ok": True,
            "total_financials": len(ex_2891),
            "verified_rev_rows": len(rev_filtered),
            "distinct_months": len(rev_periods),
            "expected_months_covered": expected_months <= rev_periods,
            "missing_months": sorted(expected_months - rev_periods),
        }
    except Exception as exc:
        supp_out["2891_revenue"] = {"ok": False, "error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    try:
        start_px = taipei_today - timedelta(days=400)
        fm_px_url = "https://api.finmindtrade.com/api/v4/data?" + urlencode({
            "dataset": "TaiwanStockPrice",
            "data_id": "3491",
            "start_date": start_px.isoformat(),
            "end_date": as_of.isoformat(),
        })
        raw_px, _ = _fetch(fm_px_url)
        now_iso = datetime.now(timezone.utc).isoformat()
        mkt_3491 = symbol_markets.get("3491", "TPEX")
        parsed_px = parse_prices(raw_px, "3491", mkt_3491, start=start_px, end=as_of, received_at=now_iso)
        supp_out["3491_ohlcv"] = {
            "ok": bool(parsed_px),
            "market": mkt_3491,
            "accepted_count": len(parsed_px),
            "min_date": min(str(r["trade_date"]) for r in parsed_px) if parsed_px else None,
            "max_date": max(str(r["trade_date"]) for r in parsed_px) if parsed_px else None,
        }
    except Exception as exc:
        supp_out["3491_ohlcv"] = {"ok": False, "error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    start_val = (as_of - timedelta(days=760)).isoformat()
    for sym in ("3363", "2413", "2344"):
        try:
            val_rows = _rows(
                core,
                "valuation",
                (sym,),
                date_field="observed_date",
                start_date=start_val,
                end_date=as_of.isoformat(),
            )
            statuses = {}
            details = {}
            for metric in ("pe_ratio", "pb_ratio"):
                prof = two_year_profile(val_rows, symbol=sym, metric=metric, as_of=as_of)
                statuses[metric] = prof["status"]
                details[metric] = {
                    "status": prof["status"],
                    "count": prof.get("count"),
                    "months": prof.get("months_with_valid_observation"),
                }
            two_ready = sum(v == "ready" for v in statuses.values())
            ready = two_ready == 2 or (statuses.get("pb_ratio") == "ready" and "pe_ratio" in statuses)
            supp_out["valuation_ready"][sym] = {
                "ok": ready,
                "scanned_rows": len(val_rows),
                "two_year_ready": two_ready,
                "ready_under_fix": ready,
                "metrics": details,
            }
        except Exception as exc:
            supp_out["valuation_ready"][sym] = {"ok": False, "error": f"{type(exc).__name__}:{str(exc)[:180]}"}
except Exception as exc:
    supp_out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
finally:
    if core is not None:
        core.close()

print("OPS_VERIFY_SUPP=" + json.dumps(supp_out, sort_keys=True, ensure_ascii=True), flush=True)
"""


STOCK_DETAIL_V2_PROBE_SCRIPT = r"""
from datetime import datetime, timezone
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# 1. OPS_S0_NATURAL=
natural_out = {}
try:
    from ingestion_core.__main__ import _control_plane
    from ingestion_core.stage import GcsObjectStore

    control = _control_plane()
    recent_eids = []
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT occurrence_id, state->>'batch', state->>'status', state->>'origin', "
                "left(COALESCE(state->>'reason', state->>'error', ''), 80), updated_at::text "
                "FROM control.batch_occurrences "
                "WHERE state->>'batch' IN ('ingestion', 'market-screening', 'private', 'serving-prune') "
                "  AND updated_at >= '2026-12-08T00:00:00Z'::timestamptz "
                "ORDER BY updated_at DESC, occurrence_id LIMIT 60"
            )
            natural_out["batch_occurrences"] = [
                {
                    "id": str(r[0]),
                    "b": r[1],
                    "s": r[2],
                    "o": r[3],
                    "r": r[4] or None,
                    "u": str(r[5])[:19] if r[5] else None,
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT demanded, status, count(*) "
                "FROM control.stock_supplement_requests "
                "GROUP BY demanded, status ORDER BY demanded DESC, status"
            )
            natural_out["supp_counts"] = [
                {"d": bool(r[0]), "s": str(r[1]), "n": int(r[2])}
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT symbol, status, attempts, finished_at::text, receipt->'errors' "
                "FROM control.stock_supplement_requests "
                "WHERE demanded = true AND status <> 'succeeded' "
                "ORDER BY updated_at DESC LIMIT 20"
            )
            natural_out["supp_non_ok"] = [
                {
                    "sym": str(r[0]),
                    "s": str(r[1]),
                    "a": int(r[2]),
                    "f": str(r[3])[:19] if r[3] else None,
                    "err": r[4] or [],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT symbol, status, attempts, finished_at::text, receipt->'errors' "
                "FROM control.stock_supplement_requests "
                "WHERE symbol = ANY(%s) ORDER BY symbol",
                (["2891", "3491", "3363", "2413", "2344"],),
            )
            natural_out["supp_focus"] = [
                {
                    "sym": str(r[0]),
                    "s": str(r[1]),
                    "a": int(r[2]),
                    "f": str(r[3])[:19] if r[3] else None,
                    "err": r[4] or [],
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT execution_id::text, status, requested_at::text, finished_at::text, error_code "
                "FROM control.executions "
                "WHERE COALESCE(request_options->>'operation', '') <> 'stock-supplement' "
                "  AND trigger_type = 'collection' "
                "ORDER BY requested_at DESC LIMIT 3"
            )
            natural_out["recent_execs"] = [
                {
                    "eid": str(r[0]),
                    "s": str(r[1]),
                    "req": str(r[2])[:19] if r[2] else None,
                    "fin": str(r[3])[:19] if r[3] else None,
                    "err": r[4],
                }
                for r in cur.fetchall()
            ]
            recent_eids = [row["eid"] for row in natural_out["recent_execs"]]
    finally:
        control.close()

    core_bucket = os.environ.get("CORE_BUCKET", "").strip()
    if core_bucket and recent_eids:
        store = GcsObjectStore(core_bucket)
        try:
            raw_inv = store.read(f"executions/{recent_eids[0]}/coverage-inventory.json")
            doc = json.loads(raw_inv.decode("utf-8"))
            items = [it for it in (doc.get("items") or []) if isinstance(it, dict)]
            unaccepted = [
                {
                    "ds": it.get("dataset"),
                    "m": it.get("market"),
                    "src": it.get("source"),
                    "s": it.get("status"),
                    "exp": it.get("expected_count"),
                    "rec": it.get("received_count"),
                    "rsn": it.get("reason"),
                }
                for it in items
                if not it.get("coverage_accepted")
            ]
            natural_out["latest_cov"] = {
                "eid": recent_eids[0],
                "status": doc.get("coverage_status"),
                "accepted": doc.get("coverage_accepted"),
                "total_items": len(items),
                "unaccepted_count": len(unaccepted),
                "unaccepted": unaccepted[:15],
            }
        except Exception as exc:
            natural_out["latest_cov_err"] = f"{type(exc).__name__}:{str(exc)[:120]}"
except Exception as exc:
    natural_out["error"] = f"{type(exc).__name__}:{str(exc)[:160]}"

print("OPS_S0_NATURAL=" + json.dumps(natural_out, sort_keys=True, ensure_ascii=True), flush=True)

# 2. OPS_S0_SCHEMAS=
schemas_out = {}
try:
    from packages.taiwan_proxy import ProxyFetchError, fetch_bytes_via_proxy, should_use_official_proxy

    def _get_bytes(url, max_bytes=None, force_direct=False):
        if not force_direct and should_use_official_proxy(url):
            try:
                raw = fetch_bytes_via_proxy(url, timeout_seconds=10.0, require_json=False)
                return {"via": "proxy", "http": 200, "len": len(raw)}, raw
            except (ProxyFetchError, HTTPError, OSError, ValueError) as exc:
                proxy_err = f"{type(exc).__name__}:{str(exc)[:80]}"
        else:
            proxy_err = None
        req = Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; JanusAI-Probe/1.0)",
                "Accept": "application/json,text/csv,*/*;q=0.8",
            },
        )
        try:
            with urlopen(req, timeout=10) as resp:
                raw = resp.read() if max_bytes is None else resp.read(max_bytes)
                meta = {
                    "via": "direct",
                    "http": resp.status,
                    "ct": resp.headers.get_content_type(),
                    "len": len(raw),
                }
                if proxy_err:
                    meta["proxy_err"] = proxy_err
                return meta, raw
        except HTTPError as exc:
            meta = {"via": "direct", "http": exc.code, "err": str(exc)[:80]}
            if proxy_err:
                meta["proxy_err"] = proxy_err
            return meta, None
        except Exception as exc:
            meta = {"via": "direct", "http": None, "err": f"{type(exc).__name__}:{str(exc)[:80]}"}
            if proxy_err:
                meta["proxy_err"] = proxy_err
            return meta, None

    def _clip_row(row):
        if not isinstance(row, dict):
            return str(row)[:80]
        out = {}
        for k, v in list(row.items())[:24]:
            out[str(k)] = str(v)[:36] if v is not None else None
        return out

    def _probe_json_list(name, url, target_sym):
        meta, raw = _get_bytes(url)
        info = {"meta": meta}
        if raw:
            try:
                doc = json.loads(raw.decode("utf-8-sig"))
                if isinstance(doc, list):
                    info["count"] = len(doc)
                    if doc and isinstance(doc[0], dict):
                        info["keys"] = list(doc[0].keys())[:45]
                        match = next(
                            (
                                r for r in doc
                                if isinstance(r, dict)
                                and str(
                                    r.get("公司代號")
                                    or r.get("SecuritiesCompanyCode")
                                    or ""
                                ).strip() == target_sym
                            ),
                            doc[0],
                        )
                        info["sample"] = _clip_row(match)
                else:
                    info["type"] = type(doc).__name__
            except Exception as exc:
                info["parse_err"] = f"{type(exc).__name__}:{str(exc)[:100]}"
        schemas_out[name] = info

    _probe_json_list("twse_profile", "https://openapi.twse.com.tw/v1/opendata/t187ap03_L", "2330")
    _probe_json_list("tpex_profile", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O", "6488")
    _probe_json_list("twse_bs", "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_ci", "2330")
    _probe_json_list("tpex_bs", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap07_O_ci", "6488")
    _probe_json_list("twse_is", "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci", "2330")
    _probe_json_list("tpex_is", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci", "6488")

    for tname, turl in (
        ("tdcc_openapi", "https://openapi.tdcc.com.tw/v1/opendata/1-5"),
        ("tdcc_smart", "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5"),
    ):
        meta, raw = _get_bytes(turl, max_bytes=65536, force_direct=True)
        entry = {"meta": meta}
        if raw:
            text = raw.decode("utf-8-sig", "replace")
            head = text.lstrip()[:1]
            if head in ("[", "{"):
                entry["fmt"] = "json"
                entry["head"] = text[:500]
            else:
                lines = text.splitlines()
                entry["fmt"] = "text"
                entry["lines_in_64k"] = len(lines)
                entry["head_lines"] = [ln[:120] for ln in lines[:4]]
        schemas_out[tname] = entry

    for sname, surl in (
        ("twse_conf_paths", "https://openapi.twse.com.tw/v1/swagger.json"),
        ("tpex_conf_paths", "https://www.tpex.org.tw/openapi/swagger.json"),
    ):
        meta, raw = _get_bytes(surl)
        info = {"meta": meta}
        if raw:
            try:
                doc = json.loads(raw.decode("utf-8-sig"))
                paths = doc.get("paths") or {}
                hits = []
                for p in sorted(paths):
                    methods = paths[p]
                    summary = ""
                    if isinstance(methods, dict) and isinstance(methods.get("get"), dict):
                        summary = str(methods["get"].get("summary") or "")
                    blob = (p + " " + summary).lower()
                    if any(k in blob for k in ("法說", "conference", "investor", "t187ap")):
                        hits.append({"p": p, "s": summary[:40]})
                        if len(hits) >= 25:
                            break
                info["total_paths"] = len(paths)
                info["hits"] = hits
            except Exception as exc:
                info["parse_err"] = f"{type(exc).__name__}:{str(exc)[:100]}"
        schemas_out[sname] = info
except Exception as exc:
    schemas_out["error"] = f"{type(exc).__name__}:{str(exc)[:160]}"

print("OPS_S0_SCHEMAS=" + json.dumps(schemas_out, sort_keys=True, ensure_ascii=True), flush=True)

# 3. OPS_S0_CAPACITY=
cap_out = {}
core = None
try:
    from ingestion_core.__main__ import _control_plane, _iceberg_core
    from ingestion_core.data_supplement import _rows

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT pg_database_size(current_database()), "
                "pg_total_relation_size('control.market_serving_recent'), "
                "pg_total_relation_size('control.stock_serving_recent')"
            )
            r = cur.fetchone()
            cap_out["db_bytes"] = int(r[0]) if r and r[0] is not None else None
            cap_out["market_serving_bytes"] = int(r[1]) if r and r[1] is not None else None
            cap_out["stock_serving_bytes"] = int(r[2]) if r and r[2] is not None else None

            cur.execute(
                "SELECT dataset_id, count(*), sum(octet_length(payload_json::text)) "
                "FROM control.market_serving_recent GROUP BY dataset_id ORDER BY dataset_id"
            )
            cap_out["market_serving_by_ds"] = [
                {"ds": str(x[0]), "rows": int(x[1]), "json_bytes": int(x[2] or 0)}
                for x in cur.fetchall()
            ]

            cur.execute(
                "SELECT count(*), count(DISTINCT symbol), min(sort_at)::text, max(sort_at)::text, "
                "round(avg(octet_length(payload_json::text)))::bigint "
                "FROM control.market_serving_recent "
                "WHERE dataset_id = %s AND payload_json->>'metric' = %s",
                ("financials", "monthly_revenue"),
            )
            rv = cur.fetchone()
            cap_out["serving_monthly_revenue"] = {
                "rows": int(rv[0]) if rv else 0,
                "symbols": int(rv[1]) if rv else 0,
                "min_sort_at": str(rv[2])[:10] if rv and rv[2] else None,
                "max_sort_at": str(rv[3])[:10] if rv and rv[3] else None,
                "avg_json_bytes": int(rv[4]) if rv and rv[4] is not None else None,
            }
    finally:
        control.close()

    core_bucket = os.environ.get("CORE_BUCKET", "").strip()
    if core_bucket:
        core = _iceberg_core(core_bucket, read_only=True)
        fin_2330 = _rows(core, "financials", ("2330",))
        rev_periods = sorted({
            (int(r["fiscal_year"]), int(r["fiscal_month"]))
            for r in fin_2330
            if str(r.get("metric", "")).startswith("monthly_revenue")
            and r.get("fiscal_year") is not None
            and r.get("fiscal_month") is not None
        })
        cap_out["core_2330_revenue"] = {
            "total_fin_rows": len(fin_2330),
            "distinct_months": len(rev_periods),
            "min_ym": f"{rev_periods[0][0]}-{rev_periods[0][1]:02d}" if rev_periods else None,
            "max_ym": f"{rev_periods[-1][0]}-{rev_periods[-1][1]:02d}" if rev_periods else None,
        }
except Exception as exc:
    cap_out["error"] = f"{type(exc).__name__}:{str(exc)[:160]}"
finally:
    if core is not None:
        core.close()

print("OPS_S0_CAPACITY=" + json.dumps(cap_out, sort_keys=True, ensure_ascii=True), flush=True)
"""


STAGE05_PROBE_SCRIPT = r"""
import json
import os
from datetime import date
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# 1. OPS_S05_DAILY=
daily_out = {"exec_items": [], "cursors": [], "adapters": {}}
try:
    from ingestion_core.__main__ import _control_plane

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")

            cur.execute(
                "SELECT execution_id::text, item_key, source_id, dataset_id, state, "
                "rows_received, error_code, left(COALESCE(safe_message, ''), 160) "
                "FROM control.execution_items "
                "WHERE execution_id IN ("
                "  '32611569-7f15-4b24-a8bd-629e74638261'::uuid,"
                "  '4cce9784-f578-43bc-8b0f-c34a630b7220'::uuid"
                ") ORDER BY execution_id, item_key LIMIT 60"
            )
            daily_out["exec_items"] = [
                {
                    "eid": str(r[0])[:8],
                    "k": str(r[1]),
                    "src": str(r[2]),
                    "ds": str(r[3]),
                    "st": str(r[4]),
                    "rows": int(r[5]),
                    "err": r[6],
                    "msg": str(r[7] or ""),
                }
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT cursor_key, last_success_at::text, "
                "coverage_json->>'date', coverage_json->>'status', coverage_json->>'coverage_accepted' "
                "FROM control.collection_cursors "
                "WHERE cursor_key LIKE '%financing%' "
                "   OR cursor_key LIKE '%lending%' "
                "   OR cursor_key LIKE '%day_trading%' "
                "   OR cursor_key LIKE '%ohlcv%' "
                "   OR cursor_key LIKE '%market-volume%' "
                "   OR cursor_key LIKE '%market-activity%' "
                "ORDER BY cursor_key LIMIT 40"
            )
            daily_out["cursors"] = [
                {
                    "k": str(r[0]),
                    "ok_at": str(r[1])[:19] if r[1] else None,
                    "cov_d": r[2],
                    "cov_s": r[3],
                    "cov_ok": r[4],
                }
                for r in cur.fetchall()
            ]
    finally:
        control.close()
except Exception as exc:
    daily_out["db_error"] = f"{type(exc).__name__}:{str(exc)[:160]}"

try:
    from ingestion_core.adapters import CollectionRequest
    from ingestion_core.first_batch import dataset_adapters

    target_day = date(2026, 12, 18)
    adapters = dataset_adapters()
    for akey in (
        "twse-financing",
        "twse-securities-lending-short",
        "twse-market-activity",
        "tpex-financing",
        "tpex-securities-lending-short",
        "tpex-market-activity",
    ):
        adapter = adapters[akey]
        try:
            req = CollectionRequest(
                execution_id="s05-probe",
                trace_id="s05-probe",
                source_id=adapter.source_id,
                dataset_id=adapter.dataset_id,
                market=getattr(adapter, "market", "TWSE"),
                symbols=("2330", "2317", "6488", "8069"),
                window_start=target_day,
                window_end=target_day,
                timeout_seconds=25,
            )
            resp = adapter.fetch(req)
            syms = {str(r.get("symbol", "")).strip() for r in resp.rows if r.get("symbol")}
            dates = sorted({str(r.get("trade_date", ""))[:10] for r in resp.rows if r.get("trade_date")})[:3]
            daily_out["adapters"][akey] = {
                "ok": True,
                "row_count": len(resp.rows),
                "unique_symbols": len(syms),
                "sample_dates": dates,
                "raw_len": len(resp.raw_payload or b""),
            }
        except Exception as exc:
            daily_out["adapters"][akey] = {
                "ok": False,
                "err_type": type(exc).__name__,
                "err_msg": str(exc)[:200],
            }
except Exception as exc:
    daily_out["adapters_error"] = f"{type(exc).__name__}:{str(exc)[:160]}"

print("OPS_S05_DAILY=" + json.dumps(daily_out, sort_keys=True, ensure_ascii=True), flush=True)

# 2. OPS_S05_CONF=
conf_out = {}
try:
    from packages.taiwan_proxy import ProxyFetchError, fetch_bytes_via_proxy, should_use_official_proxy

    def _get_via_proxy_or_direct(url, max_bytes=None):
        proxy_err = None
        if should_use_official_proxy(url):
            try:
                raw = fetch_bytes_via_proxy(url, timeout_seconds=15.0, require_json=False)
                return {"via": "proxy", "http": 200, "len": len(raw)}, raw
            except (ProxyFetchError, HTTPError, OSError, ValueError) as exc:
                proxy_err = f"{type(exc).__name__}:{str(exc)[:80]}"
        req = Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; JanusAI-Probe/1.0)",
                "Accept": "application/json,text/plain,*/*;q=0.8",
            },
        )
        try:
            with urlopen(req, timeout=15) as resp:
                raw = resp.read() if max_bytes is None else resp.read(max_bytes)
                meta = {"via": "direct", "http": resp.status, "ct": resp.headers.get_content_type(), "len": len(raw)}
                if proxy_err:
                    meta["proxy_err"] = proxy_err
                return meta, raw
        except HTTPError as exc:
            meta = {"via": "direct", "http": exc.code, "err": str(exc)[:80]}
            if proxy_err:
                meta["proxy_err"] = proxy_err
            return meta, None
        except Exception as exc:
            meta = {"via": "direct", "http": None, "err": f"{type(exc).__name__}:{str(exc)[:80]}"}
            if proxy_err:
                meta["proxy_err"] = proxy_err
            return meta, None

    conf_keywords = (
        "法說", "說明會", "業績", "conference", "investor", "briefing",
        "event", "t187ap04", "t187ap38", "t187ap39", "t187ap40",
    )

    for sname, surl in (
        ("twse_swagger_conf", "https://openapi.twse.com.tw/v1/swagger.json"),
        ("tpex_swagger_conf", "https://www.tpex.org.tw/openapi/swagger.json"),
    ):
        try:
            meta, raw = _get_via_proxy_or_direct(surl)
            info = {"meta": meta}
            if raw:
                doc = json.loads(raw.decode("utf-8-sig"))
                paths = doc.get("paths") or {}
                hits = []
                for p in sorted(paths):
                    methods = paths[p]
                    summary = ""
                    desc = ""
                    if isinstance(methods, dict) and isinstance(methods.get("get"), dict):
                        summary = str(methods["get"].get("summary") or "")
                        desc = str(methods["get"].get("description") or "")
                    blob = (p + " " + summary + " " + desc).lower()
                    if any(k in blob for k in conf_keywords):
                        hits.append({"p": p, "s": summary[:48]})
                        if len(hits) >= 30:
                            break
                info["total_paths"] = len(paths)
                info["hits"] = hits
            conf_out[sname] = info
        except Exception as exc:
            conf_out[sname] = {"err": f"{type(exc).__name__}:{str(exc)[:120]}"}

    def _clip_event_row(row):
        if not isinstance(row, dict):
            return str(row)[:120]
        return {str(k): (str(v)[:120] if v is not None else None) for k, v in list(row.items())[:12]}

    for ename, eurl in (
        ("twse_events_t187ap04_L", "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"),
        ("tpex_events_mopsfin_t187ap04_O", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"),
    ):
        try:
            meta, raw = _get_via_proxy_or_direct(eurl)
            info = {"meta": meta}
            if raw:
                doc = json.loads(raw.decode("utf-8-sig"))
                if isinstance(doc, list):
                    matches = []
                    for r in doc:
                        if not isinstance(r, dict):
                            continue
                        blob = json.dumps(r, ensure_ascii=False)
                        clause = str(r.get("符合條款") or r.get("Clause") or "").strip()
                        if "法說" in blob or "說明會" in blob or clause == "12" or "第12款" in blob:
                            matches.append(_clip_event_row(r))
                    info["total"] = len(doc)
                    info["keys"] = list(doc[0].keys())[:20] if doc and isinstance(doc[0], dict) else []
                    info["conf_count"] = len(matches)
                    info["conf_samples"] = matches[:3]
                else:
                    info["type"] = type(doc).__name__
            conf_out[ename] = info
        except Exception as exc:
            conf_out[ename] = {"err": f"{type(exc).__name__}:{str(exc)[:120]}"}

    cands = {}
    for cname, curl in (
        ("twse_event_list", "https://www.twse.com.tw/rwd/zh/news/eventList?response=json"),
        ("tpex_inv_conf", "https://www.tpex.org.tw/www/zh-tw/bulletin/investorConference?response=json"),
        ("mops_t100sb07_1", "https://mops.twse.com.tw/mops/api/t100sb07_1"),
    ):
        try:
            meta, raw = _get_via_proxy_or_direct(curl, max_bytes=4096)
            entry = {"meta": meta}
            if raw:
                entry["head"] = raw.decode("utf-8-sig", "replace")[:240]
            cands[cname] = entry
        except Exception as exc:
            cands[cname] = {"err": f"{type(exc).__name__}:{str(exc)[:120]}"}
    conf_out["direct_conf_candidates"] = cands
except Exception as exc:
    conf_out["http_error"] = f"{type(exc).__name__}:{str(exc)[:160]}"

try:
    from ingestion_core.__main__ import _control_plane

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '5000ms'")
            cur.execute(
                "SELECT count(*), min(sort_at)::text, max(sort_at)::text "
                "FROM control.stock_serving_recent WHERE dataset_id = 'events'"
            )
            ev = cur.fetchone()
            cur.execute(
                "SELECT symbol, sort_at::text, left(payload_json::text, 180) "
                "FROM control.stock_serving_recent WHERE dataset_id = 'events' "
                "ORDER BY sort_at DESC LIMIT 3"
            )
            samples = [
                {"sym": str(r[0]), "at": str(r[1])[:19] if r[1] else None, "p": str(r[2] or "")}
                for r in cur.fetchall()
            ]
            conf_out["existing_serving_events"] = {
                "count": int(ev[0]) if ev else 0,
                "min_sort_at": str(ev[1])[:19] if ev and ev[1] else None,
                "max_sort_at": str(ev[2])[:19] if ev and ev[2] else None,
                "samples": samples,
            }
    finally:
        control.close()
except Exception as exc:
    conf_out["existing_serving_events_err"] = f"{type(exc).__name__}:{str(exc)[:140]}"

print("OPS_S05_CONF=" + json.dumps(conf_out, sort_keys=True, ensure_ascii=True), flush=True)

# 3. OPS_S05_CAP=
cap_out = {"pg": {}, "core": {}}

try:
    from ingestion_core.__main__ import _control_plane

    control = _control_plane()
    try:
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '10000ms'")

            cur.execute(
                "SELECT pg_database_size(current_database()), "
                "pg_total_relation_size('control.market_serving_recent'), "
                "pg_total_relation_size('control.stock_serving_recent')"
            )
            sz = cur.fetchone()
            cap_out["pg"]["sizes"] = {
                "db_bytes": int(sz[0]) if sz and sz[0] is not None else None,
                "market_serving_bytes": int(sz[1]) if sz and sz[1] is not None else None,
                "stock_serving_bytes": int(sz[2]) if sz and sz[2] is not None else None,
            }

            cur.execute(
                "SELECT relname, n_live_tup FROM pg_stat_user_tables "
                "WHERE schemaname = 'control' "
                "  AND relname IN ('market_serving_recent', 'stock_serving_recent', 'stock_master') "
                "ORDER BY relname"
            )
            cap_out["pg"]["live_tups"] = {str(r[0]): int(r[1]) for r in cur.fetchall()}

            cur.execute(
                "SELECT count(*) FROM control.stock_master "
                "WHERE enabled AND market IN ('TWSE', 'TPEX')"
            )
            cap_out["pg"]["enabled_stocks"] = int(cur.fetchone()[0])

            per_sym = {}
            for sym in ("2330", "2317", "4958", "6488"):
                cur.execute(
                    "SELECT count(*) FILTER (WHERE payload_json->>'metric' = 'monthly_revenue'), "
                    "min(payload_json->>'fiscal_period_end') FILTER (WHERE payload_json->>'metric' = 'monthly_revenue'), "
                    "max(payload_json->>'fiscal_period_end') FILTER (WHERE payload_json->>'metric' = 'monthly_revenue'), "
                    "min(sort_at)::text FILTER (WHERE payload_json->>'metric' = 'monthly_revenue'), "
                    "max(sort_at)::text FILTER (WHERE payload_json->>'metric' = 'monthly_revenue'), "
                    "round(avg(octet_length(payload_json::text)) FILTER (WHERE payload_json->>'metric' = 'monthly_revenue'))::bigint, "
                    "array_agg(DISTINCT COALESCE(payload_json->>'statement_type', '')) "
                    "FROM control.market_serving_recent "
                    "WHERE dataset_id = 'financials' AND symbol = %s",
                    (sym,),
                )
                r = cur.fetchone()
                per_sym[sym] = {
                    "rev_rows": int(r[0] or 0),
                    "min_pe": r[1],
                    "max_pe": r[2],
                    "min_sa": str(r[3])[:10] if r[3] else None,
                    "max_sa": str(r[4])[:10] if r[4] else None,
                    "avg_bytes": int(r[5]) if r[5] is not None else None,
                    "stmt_types": sorted(str(x) for x in (r[6] or []) if x),
                }
            cap_out["pg"]["per_symbol_financials"] = per_sym
    finally:
        control.close()
except Exception as exc:
    cap_out["pg"]["error"] = f"{type(exc).__name__}:{str(exc)[:160]}"

core = None
try:
    from ingestion_core.__main__ import _iceberg_core
    from ingestion_core.data_supplement import _rows

    core_bucket = os.environ.get("CORE_BUCKET", "").strip()
    if not core_bucket:
        raise ValueError("CORE_BUCKET missing")
    core = _iceberg_core(core_bucket, read_only=True)
    core_syms = {}
    for sym in ("2330", "2317", "6488"):
        fin_rows = _rows(core, "financials", (sym,))
        rev_ym = sorted({
            (int(r["fiscal_year"]), int(r["fiscal_month"]))
            for r in fin_rows
            if str(r.get("metric", "")).startswith("monthly_revenue")
            and r.get("fiscal_year") is not None
            and r.get("fiscal_month") is not None
        })
        rev_sources = sorted({
            str(r.get("source_id") or "")
            for r in fin_rows
            if str(r.get("metric", "")).startswith("monthly_revenue") and r.get("source_id")
        })
        non_rev = [
            r for r in fin_rows
            if str(r.get("statement_type") or "") != "monthly_revenue"
            and not str(r.get("metric", "")).startswith("monthly_revenue")
        ]
        stmt_types = sorted({str(r.get("statement_type") or "") for r in non_rev if r.get("statement_type")})
        metric_counts = {}
        yq_list = []
        for r in non_rev:
            m = str(r.get("metric") or "")
            if m:
                metric_counts[m] = metric_counts.get(m, 0) + 1
            if r.get("fiscal_year") is not None and r.get("fiscal_quarter") is not None:
                yq_list.append((int(r["fiscal_year"]), int(r["fiscal_quarter"])))
        top_metrics = [
            f"{k}:{v}"
            for k, v in sorted(metric_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
        ]
        yq_sorted = sorted(set(yq_list))
        core_syms[sym] = {
            "total_fin_rows": len(fin_rows),
            "rev_months": {
                "count": len(rev_ym),
                "min_ym": f"{rev_ym[0][0]}-{rev_ym[0][1]:02d}" if rev_ym else None,
                "max_ym": f"{rev_ym[-1][0]}-{rev_ym[-1][1]:02d}" if rev_ym else None,
                "sources": rev_sources,
            },
            "non_rev": {
                "rows": len(non_rev),
                "statement_types": stmt_types[:10],
                "min_yq": f"{yq_sorted[0][0]}Q{yq_sorted[0][1]}" if yq_sorted else None,
                "max_yq": f"{yq_sorted[-1][0]}Q{yq_sorted[-1][1]}" if yq_sorted else None,
                "top_metrics": top_metrics,
            },
        }
    cap_out["core"]["symbols"] = core_syms
except Exception as exc:
    cap_out["core"]["error"] = f"{type(exc).__name__}:{str(exc)[:160]}"
finally:
    if core is not None:
        core.close()

print("OPS_S05_CAP=" + json.dumps(cap_out, sort_keys=True, ensure_ascii=True), flush=True)
"""


POPULATE_SDV2_ING_SCRIPT = r"""
import json
from ingestion_core.stock_detail_v2_sync import run_daily_sync, run_revenue_5y_backfill
from ingestion_core.__main__ import _control_plane

out = {"sync": None, "rev5y": None, "sample_conf_symbols": [], "table_counts": {}}
try:
    out["sync"] = run_daily_sync(include_profiles=True)
except Exception as exc:
    out["sync"] = {"status": "error", "err": f"{type(exc).__name__}:{str(exc)[:160]}"}

try:
    out["rev5y"] = run_revenue_5y_backfill(max_symbols=60, start_year=2021)
except Exception as exc:
    out["rev5y"] = {"status": "error", "err": f"{type(exc).__name__}:{str(exc)[:160]}"}

try:
    with _control_plane() as control:
        with control.connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM control.stock_company_profiles")
            out["table_counts"]["profiles"] = int(cur.fetchone()[0])
            cur.execute(
                "SELECT pub_kind, count(*) FROM control.stock_detail_publications GROUP BY pub_kind ORDER BY pub_kind"
            )
            out["table_counts"]["pubs"] = {str(r[0]): int(r[1]) for r in cur.fetchall()}
            cur.execute(
                "SELECT symbol, payload_json->'next_conference'->>'conference_date' "
                "FROM control.stock_detail_publications "
                "WHERE pub_kind='investor_conferences_v1' "
                "  AND payload_json->'next_conference' IS NOT NULL "
                "  AND jsonb_typeof(payload_json->'next_conference') = 'object' "
                "ORDER BY symbol LIMIT 5"
            )
            out["sample_conf_symbols"] = [{"sym": str(r[0]), "date": r[1]} for r in cur.fetchall()]
except Exception as exc:
    out["counts_err"] = f"{type(exc).__name__}:{str(exc)[:140]}"

print("OPS_S2_ING=" + json.dumps(out, sort_keys=True, ensure_ascii=True), flush=True)
"""


POPULATE_SDV2_MART_SCRIPT = r"""
import json
from intelligence_mart.stock_detail_pub import run_stock_detail_publications

out = {}
try:
    out = run_stock_detail_publications()
except Exception as exc:
    out = {"status": "error", "err": f"{type(exc).__name__}:{str(exc)[:180]}"}

print("OPS_S2_MART=" + json.dumps(out, sort_keys=True, ensure_ascii=True), flush=True)
"""


def _safe_ai_env_map(env_list: list[dict[str, Any]], *, extra_allow: set[str] | None = None) -> dict[str, Any]:
    secret_refs: dict[str, str] = {}
    safe_env: dict[str, str] = {}
    admin_email_count: int | None = None
    deny_tokens = ("SECRET", "KEY", "TOKEN", "PASSWORD", "EMAIL", "BUNDLE", "URL")
    allow_prefixes = ("PRIVATE_PIPELINE_", "PERSONAL_", "CEO_", "MART_", "JANUS_LLM_", "AI_SYNTHESIS_")
    allow_exact = {"GCP_PROJECT_ID", "GCP_REGION", "MART_OMNI_GATEWAY_URL", "JANUS_SHIOAJI_PROXY_URL", "MART_JOB", "CEO_JOB_NAME"}
    if extra_allow:
        allow_exact |= extra_allow
    for item in env_list or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        vf = item.get("valueFrom") or item.get("valueSource") or {}
        sk = vf.get("secretKeyRef") if isinstance(vf, dict) else None
        if isinstance(sk, dict) and sk.get("name"):
            secret_refs[name] = f"{sk.get('name')}:{sk.get('version') or sk.get('key') or 'latest'}"
            continue
        if name == "GOOGLE_ADMIN_ALLOWED_EMAILS":
            val = str(item.get("value") or "")
            admin_email_count = len([x for x in val.split(",") if x.strip()])
            continue
        if "value" in item:
            if name in allow_exact or (
                any(name.startswith(p) for p in allow_prefixes)
                and not any(t in name.upper() for t in deny_tokens)
            ):
                safe_env[name] = str(item.get("value") or "")[:180]
    out: dict[str, Any] = {"secret_refs": secret_refs, "env": safe_env}
    if admin_email_count is not None:
        out["admin_email_count"] = admin_email_count
    return out


def _gcloud_json(args: list[str], *, timeout: int = 30) -> tuple[bool, Any]:
    proc = subprocess.run(
        ["gcloud", *args, f"--project={rollout.PROJECT}", "--format=json"],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, (err[-1][:160] if err else f"exit_{proc.returncode}")
    try:
        return True, json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return False, "invalid_json"


def _invoker_members(policy: Any) -> list[str]:
    if not isinstance(policy, dict):
        return []
    members: list[str] = []
    for b in policy.get("bindings") or []:
        if isinstance(b, dict):
            role = b.get("role")
            for m in b.get("members") or []:
                members.append(f"{role}:{m}")
    return sorted(members)


def _collect_ai_gcp_metadata() -> dict[str, Any]:
    out: dict[str, Any] = {"services": {}, "jobs": {}, "secrets": {}}

    # 1) Cloud Run Service: janus-api
    ok, svc = _gcloud_json(["run", "services", "describe", "janus-api", f"--region={rollout.REGION}"])
    if ok and isinstance(svc, dict):
        tmpl = (svc.get("spec") or {}).get("template") or {}
        spec = tmpl.get("spec") or {}
        c0 = (spec.get("containers") or [{}])[0]
        parsed_env = _safe_ai_env_map(c0.get("env") or [])
        out["services"]["janus-api"] = {
            "exists": True,
            "service_account": spec.get("serviceAccountName"),
            "image": str(c0.get("image") or "").removeprefix("cache.us-docker.pkg.dev/"),
            "secret_names": sorted(parsed_env["secret_refs"].keys()),
            "secret_refs": parsed_env["secret_refs"],
            "env": parsed_env["env"],
            "admin_email_count": parsed_env.get("admin_email_count"),
        }
    else:
        out["services"]["janus-api"] = {"exists": False, "error": str(svc)}

    # 2) Cloud Run Service: omniagent-agent-gateway
    ok, gw = _gcloud_json(["run", "services", "describe", "omniagent-agent-gateway", f"--region={rollout.REGION}"])
    if ok and isinstance(gw, dict):
        st = gw.get("status") or {}
        conds = st.get("conditions") or []
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in conds if isinstance(c, dict))
        ok_iam, gw_iam = _gcloud_json(["run", "services", "get-iam-policy", "omniagent-agent-gateway", f"--region={rollout.REGION}"])
        out["services"]["omniagent-agent-gateway"] = {
            "exists": True,
            "url": st.get("url"),
            "ready": ready,
            "latest_ready_revision": st.get("latestReadyRevisionName"),
            "traffic": [
                {"rev": t.get("revisionName"), "pct": t.get("percent"), "tag": t.get("tag")}
                for t in (st.get("traffic") or [])
                if isinstance(t, dict)
            ],
            "iam_invokers": _invoker_members(gw_iam) if ok_iam else [f"iam_err:{str(gw_iam)[:100]}"],
        }
    else:
        out["services"]["omniagent-agent-gateway"] = {"exists": False, "error": str(gw)}

    # 3) Cloud Run Jobs: janus-intelligence-mart, janus-private-pipeline, janus-ceo-analysis
    for jname in ("janus-intelligence-mart", "janus-private-pipeline", "janus-ceo-analysis"):
        ok, jd = _gcloud_json(["run", "jobs", "describe", jname, f"--region={rollout.REGION}"])
        if ok and isinstance(jd, dict):
            tspec = (((jd.get("spec") or {}).get("template") or {}).get("spec") or {}).get("template", {}).get("spec") or {}
            c0 = (tspec.get("containers") or [{}])[0]
            parsed_env = _safe_ai_env_map(c0.get("env") or [])
            limits = ((c0.get("resources") or {}).get("limits")) or {}
            ok_iam, j_iam = _gcloud_json(["run", "jobs", "get-iam-policy", jname, f"--region={rollout.REGION}"])
            v2_container_name = None
            v2_terminal_state = None
            v2_err = None
            try:
                v2_job = rollout.cloud(f"{rollout.ROOT}/jobs/{jname}")
                v2_containers = ((v2_job.get("template") or {}).get("template") or {}).get("containers") or []
                v2_container_name = v2_containers[0].get("name") if v2_containers else None
                v2_terminal_state = (v2_job.get("terminalCondition") or {}).get("state")
            except Exception as exc:
                v2_err = f"{type(exc).__name__}:{str(exc)[:100]}"
            entry: dict[str, Any] = {
                "exists": True,
                "image": str(c0.get("image") or "").removeprefix("cache.us-docker.pkg.dev/"),
                "container_name": c0.get("name"),
                "v2_container_name": v2_container_name,
                "v2_terminal_state": v2_terminal_state,
                "service_account": tspec.get("serviceAccountName"),
                "cpu": limits.get("cpu"),
                "memory": limits.get("memory"),
                "timeout_seconds": tspec.get("timeoutSeconds"),
                "secret_refs": parsed_env["secret_refs"],
                "env": parsed_env["env"],
                "iam_invokers": _invoker_members(j_iam) if ok_iam else [f"iam_err:{str(j_iam)[:100]}"],
            }
            if v2_err is not None:
                entry["v2_err"] = v2_err
            out["jobs"][jname] = entry
        else:
            out["jobs"][jname] = {"exists": False, "error": str(jd)}

    # 4) Secret Manager IAM: gemini-key-bundle
    ok_sec, sec_iam = _gcloud_json(["secrets", "get-iam-policy", "gemini-key-bundle"])
    out["secrets"]["gemini-key-bundle"] = {
        "iam_accessors": _invoker_members(sec_iam) if ok_sec else [f"iam_err:{str(sec_iam)[:120]}"],
    }
    return out


AI_PROBE_PRIV_SCRIPT = r"""
import json
import os
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
from packages.postgres_bundle import load_postgres_bundle

out = {
    "env_shape": {},
    "gateway_probe": None,
    "gateway_probe_legacy_ceo_url": None,
    "gateway_execute_smoke": None,
    "db": {},
}

try:
    for var in ("GEMINI_KEY_BUNDLE", "JANUS_API_POSTGRES_BUNDLE"):
        raw = os.environ.get(var, "").strip()
        if not raw:
            out["env_shape"][var] = {"present": False}
        else:
            try:
                doc = json.loads(raw)
                out["env_shape"][var] = {
                    "present": True,
                    "keys": sorted(str(k)[:48] for k in doc.keys()) if isinstance(doc, dict) else [],
                    "has_gemini_api_key": bool(isinstance(doc, dict) and any(str(doc.get(k) or "").strip() for k in ("gemini_api_key", "GEMINI_API_KEY", "hydrogen_api_key", "api_key"))),
                }
            except Exception:
                out["env_shape"][var] = {"present": True, "json_ok": False}
    out["env_shape"]["GEMINI_API_KEY_present"] = bool(os.environ.get("GEMINI_API_KEY", "").strip())
except Exception as exc:
    out["env_shape"]["err"] = f"{type(exc).__name__}:{str(exc)[:100]}"

try:
    from packages.omni_gateway import AUDIENCE, mint_gateway_token, probe_gateway
    probe_gateway()
    out["gateway_probe"] = "PASS"
    token = mint_gateway_token()

    legacy_url = "https://ghcr-965b05542a35---omniagent-agent-gateway-2oo7qbkd5q-uc.a.run.app/v1/gemini/execute"
    try:
        req = Request(
            legacy_url,
            data=b"{}",
            method="POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        with urlopen(req, timeout=15) as resp:
            out["gateway_probe_legacy_ceo_url"] = {
                "http_status": int(resp.status),
                "body_preview": resp.read(200).decode("utf-8", "replace")[:120],
            }
    except HTTPError as err:
        out["gateway_probe_legacy_ceo_url"] = {
            "http_status": int(err.code),
            "body_preview": err.read(200).decode("utf-8", "replace")[:120],
        }
    except Exception as exc:
        out["gateway_probe_legacy_ceo_url"] = {"error": f"{type(exc).__name__}:{str(exc)[:120]}"}

    started = time.monotonic()
    try:
        smoke_body = json.dumps({
            "project": "market-mart",
            "ownerId": "00000000-0000-0000-0000-000000000001",
            "requestId": str(uuid4()),
            "prompt": "\u8acb\u53ea\u8f38\u51fa JSON: {\"ok\": true}",
            "model": "gemini-3.5-flash-lite",
        }, ensure_ascii=False).encode("utf-8")
        req = Request(
            AUDIENCE + "/v1/gemini/execute",
            data=smoke_body,
            method="POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        with urlopen(req, timeout=30) as resp:
            raw_reply = resp.read(4096)
            doc = json.loads(raw_reply.decode("utf-8", "replace"))
            txt = ((doc.get("result") or {}).get("text") if isinstance(doc, dict) else None)
            out["gateway_execute_smoke"] = {
                "http_status": int(resp.status),
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                "status": doc.get("status") if isinstance(doc, dict) else None,
                "model": doc.get("model") if isinstance(doc, dict) else None,
                "usage": doc.get("usage") if isinstance(doc, dict) else None,
                "text_preview": str(txt)[:80] if txt is not None else None,
            }
    except HTTPError as err:
        out["gateway_execute_smoke"] = {
            "http_status": int(err.code),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "body_preview": err.read(200).decode("utf-8", "replace")[:120],
        }
    except Exception as exc:
        out["gateway_execute_smoke"] = {
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "error": f"{type(exc).__name__}:{str(exc)[:120]}",
        }
except Exception as exc:
    out["gateway_probe"] = f"{type(exc).__name__}:{str(exc)[:120]}"

try:
    import psycopg
    load_postgres_bundle("JANUS_API_POSTGRES_BUNDLE", {
        "PRIVATE_DATABASE_URL": ("database_url", "pipeline_database_url"),
    })
    with psycopg.connect(os.environ["PRIVATE_DATABASE_URL"], connect_timeout=5) as conn:
        def _q(key, fn):
            try:
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION READ ONLY")
                    cur.execute("SET LOCAL statement_timeout = '15000ms'")
                    out["db"][key] = fn(cur)
                conn.rollback()
            except Exception as exc:
                conn.rollback()
                out["db"][key] = {"error": f"{type(exc).__name__}:{str(exc)[:140]}"}

        def _basic(cur):
            cur.execute("SELECT count(*) FROM private.users")
            users = int(cur.fetchone()[0])
            cur.execute("SELECT count(*), count(DISTINCT symbol) FROM private.current_positions WHERE shares > 0")
            pr = cur.fetchone()
            cur.execute("SELECT count(*), count(DISTINCT symbol) FROM private.watchlist WHERE active")
            wr = cur.fetchone()
            return {
                "users_count": users,
                "current_positions": {"rows": int(pr[0]), "distinct_symbols": int(pr[1])},
                "watchlist": {"rows": int(wr[0]), "distinct_symbols": int(wr[1])},
            }
        _q("basic", _basic)

        def _tables(cur):
            res = {}
            for tbl in (
                "private.personal_strategies",
                "private.personal_strategy_state",
                "private.personal_research_requests",
                "private.personal_reports",
                "private.ceo_capability_revisions",
                "private.ceo_profile_revisions",
                "private.ceo_requests",
                "private.specialist_product",
                "control.stock_insight_v2_snapshots",
                "control.stock_serving_recent",
                "control.stock_detail_publications",
            ):
                cur.execute("SELECT to_regclass(%s)", (tbl,))
                res[tbl] = cur.fetchone()[0] is not None
            return res
        _q("tables", _tables)

        def _p_strats(cur):
            cur.execute("SELECT count(*) FROM private.personal_strategies")
            cnt = int(cur.fetchone()[0])
            cur.execute(
                "SELECT left(version_id::text, 8), week_start::text, rules->>'template_id', "
                "(rules->>'private_ai_consent')::boolean, created_at::text "
                "FROM private.personal_strategies ORDER BY created_at DESC LIMIT 3"
            )
            return {
                "count": cnt,
                "recent": [
                    {"version_prefix": r[0], "week_start": r[1], "template_id": r[2], "consent": r[3], "created_at": r[4]}
                    for r in cur.fetchall()
                ],
            }
        _q("personal_strategies", _p_strats)

        def _p_state(cur):
            cur.execute(
                "SELECT count(*), count(*) FILTER (WHERE active_version IS NOT NULL), "
                "count(*) FILTER (WHERE paused), count(*) FILTER (WHERE draft IS NOT NULL) "
                "FROM private.personal_strategy_state"
            )
            r = cur.fetchone()
            return {"rows": int(r[0]), "active_count": int(r[1]), "paused_count": int(r[2]), "draft_count": int(r[3])}
        _q("personal_strategy_state", _p_state)

        def _p_reqs(cur):
            cur.execute("SELECT count(*) FROM private.personal_research_requests")
            total = int(cur.fetchone()[0])
            cur.execute(
                "SELECT kind, status, period_start::text, attempts, left(COALESCE(safe_error,''), 100), "
                "requested_at::text, finished_at::text "
                "FROM private.personal_research_requests ORDER BY requested_at DESC LIMIT 10"
            )
            return {
                "total": total,
                "recent": [
                    {"kind": r[0], "status": r[1], "period_start": r[2], "attempts": int(r[3] or 0),
                     "safe_error": r[4] or None, "requested_at": r[5], "finished_at": r[6]}
                    for r in cur.fetchall()
                ],
            }
        _q("personal_research_requests", _p_reqs)

        def _p_reps(cur):
            cur.execute("SELECT count(*) FROM private.personal_reports")
            total = int(cur.fetchone()[0])
            cur.execute(
                "SELECT kind, status, model, length(markdown), created_at::text "
                "FROM private.personal_reports ORDER BY created_at DESC LIMIT 6"
            )
            return {
                "total": total,
                "recent": [
                    {"kind": r[0], "status": r[1], "model": r[2], "markdown_len": int(r[3] or 0), "created_at": r[4]}
                    for r in cur.fetchall()
                ],
            }
        _q("personal_reports", _p_reps)

        def _ceo_caps(cur):
            cur.execute(
                "SELECT DISTINCT ON (user_id) left(user_id::text, 8), enabled, daily_quota, cooldown_seconds, version "
                "FROM private.ceo_capability_revisions ORDER BY user_id, version DESC"
            )
            return [
                {"user_prefix": r[0], "enabled": bool(r[1]), "daily_quota": int(r[2]),
                 "cooldown_seconds": int(r[3]), "version": int(r[4])}
                for r in cur.fetchall()
            ]
        _q("ceo_capabilities", _ceo_caps)

        def _ceo_profiles(cur):
            cur.execute(
                "SELECT DISTINCT ON (profile_id) profile_id, version, approved, route_json "
                "FROM private.ceo_profile_revisions ORDER BY profile_id, version DESC"
            )
            return [
                {"profile_id": r[0], "version": int(r[1]), "approved": bool(r[2]), "route_json": r[3]}
                for r in cur.fetchall()
            ]
        _q("ceo_profiles", _ceo_profiles)

        def _ceo_reqs(cur):
            cur.execute("SELECT count(*) FROM private.ceo_requests")
            total = int(cur.fetchone()[0])
            cur.execute(
                "SELECT symbol, status, safe_reason, requested_at::text, finished_at::text, "
                "audit_json->>'provider', audit_json->>'model', audit_json->>'execution_policy' "
                "FROM private.ceo_requests ORDER BY requested_at DESC LIMIT 8"
            )
            return {
                "total": total,
                "recent": [
                    {"sym": r[0], "status": r[1], "reason": r[2], "req_at": r[3], "fin_at": r[4],
                     "provider": r[5], "model": r[6], "policy": r[7]}
                    for r in cur.fetchall()
                ],
            }
        _q("ceo_requests", _ceo_reqs)

        def _spec(cur):
            cur.execute(
                "SELECT count(*), count(DISTINCT symbol), max(analysis_as_of)::text, "
                "count(*) FILTER (WHERE analysis_as_of >= current_date - 7), "
                "count(DISTINCT symbol) FILTER (WHERE analysis_as_of >= current_date - 7) "
                "FROM private.specialist_product"
            )
            r = cur.fetchone()
            cur.execute(
                "SELECT DISTINCT ON (symbol) symbol, analysis_as_of::text, "
                "(payload_json ? 'stock_report'), (payload_json ? 'change_analysis'), "
                "octet_length(payload_json::text), "
                "(SELECT count(*) FROM jsonb_array_elements(COALESCE(payload_json->'specialists','[]'::jsonb)) elem WHERE elem->>'status'='blocked') "
                "FROM private.specialist_product "
                "WHERE symbol IN ('2330','2317','2882','0050','2308','6488') "
                "ORDER BY symbol, analysis_as_of DESC, created_at DESC"
            )
            return {
                "rows": int(r[0]),
                "distinct_symbols": int(r[1]),
                "max_as_of": r[2],
                "recent_7d_rows": int(r[3]),
                "recent_7d_distinct_symbols": int(r[4]),
                "samples": [
                    {"sym": x[0], "as_of": x[1], "has_stock_report": bool(x[2]),
                     "has_change_analysis": bool(x[3]), "payload_bytes": int(x[4] or 0),
                     "blocked_roles_count": int(x[5] or 0)}
                    for x in cur.fetchall()
                ],
            }
        _q("specialist_product", _spec)

        def _insight_v2(cur):
            cur.execute("SELECT count(*), count(DISTINCT canonical_symbol), max(as_of_date)::text FROM control.stock_insight_v2_snapshots")
            r = cur.fetchone()
            return {"rows": int(r[0]), "distinct_symbols": int(r[1]), "max_as_of": r[2]}
        _q("insight_v2_snapshots", _insight_v2)

        def _serving_recent(cur):
            cur.execute(
                "SELECT dataset_id, count(*), count(DISTINCT symbol), max(sort_at)::text "
                "FROM control.stock_serving_recent GROUP BY dataset_id ORDER BY dataset_id"
            )
            return [
                {"dataset_id": r[0], "rows": int(r[1]), "distinct_symbols": int(r[2]), "max_sort_at": r[3]}
                for r in cur.fetchall()
            ]
        _q("stock_serving_recent_datasets", _serving_recent)

        def _detail_pubs(cur):
            cur.execute("SELECT count(*), count(DISTINCT symbol), max(as_of_date)::text FROM control.stock_detail_publications")
            r = cur.fetchone()
            return {"rows": int(r[0]), "distinct_symbols": int(r[1]), "max_as_of": r[2]}
        _q("stock_detail_publications", _detail_pubs)
except Exception as exc:
    out["db"]["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_AI_PRIV=" + json.dumps(out, sort_keys=True, ensure_ascii=True), flush=True)
"""


AI_PROBE_MART_SCRIPT = r"""
import json
import os
from packages.ai_insight_engine import (
    get_llm_model_id,
    get_llm_thinking_level,
    is_ai_synthesis_enabled,
    resolve_gemini_api_key_from_env,
)
from packages.postgres_bundle import load_postgres_bundle

out = {"llm_config": {}, "gateway_probe": None, "db": {}}

try:
    api_key, key_source = resolve_gemini_api_key_from_env()
    out["llm_config"] = {
        "key_source": key_source,
        "configured": bool(api_key),
        "model": get_llm_model_id(),
        "thinking_level": get_llm_thinking_level(),
        "ai_synthesis_enabled": is_ai_synthesis_enabled(),
    }
except Exception as exc:
    out["llm_config"] = {"err": f"{type(exc).__name__}:{str(exc)[:100]}"}

try:
    from packages.omni_gateway import probe_gateway
    probe_gateway()
    out["gateway_probe"] = "PASS"
except Exception as exc:
    out["gateway_probe"] = f"{type(exc).__name__}:{str(exc)[:120]}"

try:
    import psycopg
    from intelligence_mart.runtime import _settings
    load_postgres_bundle("JANUS_MART_POSTGRES_BUNDLE", {
        "PUBLICATION_DB_PASSWORD": ("mart_publication_password", "publication_password"),
    })
    settings = _settings("PUBLICATION_DB")
    with psycopg.connect(
        host=settings["host"],
        dbname=settings["name"],
        user=settings["user"],
        password=settings["password"],
        sslmode=os.environ.get("PUBLICATION_DB_SSLMODE", "require"),
        connect_timeout=5,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")
            cur.execute(
                "SELECT "
                "has_table_privilege(current_user, 'private.ceo_requests', 'SELECT'), "
                "has_table_privilege(current_user, 'private.ceo_requests', 'UPDATE'), "
                "has_column_privilege(current_user, 'private.ceo_requests', 'report_json', 'UPDATE'), "
                "has_table_privilege(current_user, 'private.specialist_product', 'SELECT'), "
                "has_table_privilege(current_user, 'control.stock_insight_v2_snapshots', 'SELECT'), "
                "has_table_privilege(current_user, 'control.stock_insight_v2_snapshots', 'INSERT')"
            )
            pr = cur.fetchone()
            out["db"]["privileges"] = {
                "ceo_requests_select": bool(pr[0]),
                "ceo_requests_update": bool(pr[1]),
                "ceo_requests_update_col": bool(pr[2]),
                "specialist_product_select": bool(pr[3]),
                "insight_v2_select": bool(pr[4]),
                "insight_v2_insert": bool(pr[5]),
            }
            cur.execute("SELECT symbol, market, instrument_kind FROM control.ai_insight_v2_target_symbols()")
            trows = cur.fetchall()
            symbols = [str(r[0]) for r in trows]
            out["db"]["target_symbols"] = {
                "count": len(symbols),
                "symbols": symbols,
            }
            if symbols:
                cur.execute(
                    "SELECT count(DISTINCT symbol) FILTER (WHERE analysis_as_of >= current_date - 7), "
                    "max(analysis_as_of)::text "
                    "FROM private.specialist_product WHERE symbol = ANY(%s)",
                    (symbols,),
                )
                sr = cur.fetchone()
                out["db"]["target_specialist_coverage"] = {
                    "target_count": len(symbols),
                    "recent_7d_covered_count": int(sr[0] or 0),
                    "max_as_of": sr[1],
                }
            else:
                out["db"]["target_specialist_coverage"] = {
                    "target_count": 0,
                    "recent_7d_covered_count": 0,
                    "max_as_of": None,
                }
            cur.execute(
                "SELECT canonical_symbol, as_of_date::text, session, mode, model_id, review_status, updated_at::text "
                "FROM control.stock_insight_v2_snapshots ORDER BY updated_at DESC LIMIT 15"
            )
            out["db"]["snapshots_recent"] = [
                {"sym": r[0], "as_of": r[1], "session": r[2], "mode": r[3], "model": r[4], "review": r[5], "at": r[6]}
                for r in cur.fetchall()
            ]
except Exception as exc:
    out["db"]["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_AI_MART=" + json.dumps(out, sort_keys=True, ensure_ascii=True), flush=True)
"""


AI_ACT_F1_VERIFY_SCRIPT = r"""
import json
import os
from packages.postgres_bundle import load_postgres_bundle

out = {}
try:
    load_postgres_bundle("JANUS_API_POSTGRES_BUNDLE", {
        "PRIVATE_DATABASE_URL": ("database_url", "pipeline_database_url"),
    })
    from services.api.repository import PostgresWorkspaceRepository
    repo = PostgresWorkspaceRepository(os.environ["PRIVATE_DATABASE_URL"])
    res = repo.list_latest_insight_v2(["2330", "2317", "0050"], "postmarket")
    out["bare_lookup"] = {
        sym: {
            "found": sym in res,
            "schema_version": (res.get(sym) or {}).get("schema_version"),
            "canonical_symbol": (res.get(sym) or {}).get("canonical_symbol"),
            "as_of_date": (res.get(sym) or {}).get("as_of_date"),
            "mode": ((res.get(sym) or {}).get("generation_meta") or {}).get("mode"),
            "model_id": ((res.get(sym) or {}).get("generation_meta") or {}).get("model_id"),
            "review_status": (res.get(sym) or {}).get("review_status"),
        }
        for sym in ("2330", "2317", "0050")
    }
    import psycopg
    with psycopg.connect(os.environ["PRIVATE_DATABASE_URL"], connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(
                "SELECT count(*), count(DISTINCT canonical_symbol), max(as_of_date)::text, "
                "count(*) FILTER (WHERE mode='ai_synthesis' AND as_of_date=(SELECT max(as_of_date) FROM control.stock_insight_v2_snapshots)), "
                "count(*) FILTER (WHERE mode='deterministic_fallback' AND as_of_date=(SELECT max(as_of_date) FROM control.stock_insight_v2_snapshots)) "
                "FROM control.stock_insight_v2_snapshots"
            )
            r = cur.fetchone()
            out["db_summary"] = {
                "total_rows": int(r[0]),
                "distinct_symbols": int(r[1]),
                "max_as_of": r[2],
                "latest_day_ai_synthesis": int(r[3]),
                "latest_day_fallback": int(r[4]),
            }
except Exception as exc:
    out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_AI_ACT_F1=" + json.dumps(out, sort_keys=True, ensure_ascii=True), flush=True)
"""


AI_ACT_F2_VERIFY_SCRIPT = r"""
import json
import os
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
from packages.omni_gateway import AUDIENCE, mint_gateway_token
from packages.postgres_bundle import load_postgres_bundle

out = {"snapshot": {}, "strategy_gen": {}, "production_report_gen": {}}

def _gw_post(owner, prompt_text, *, timeout=65):
    body_bytes = json.dumps({
        "project": "market-mart",
        "ownerId": owner,
        "requestId": str(uuid4()),
        "prompt": prompt_text,
        "model": "gemini-3.5-flash-lite",
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    p_bytes = len(prompt_text.encode("utf-8"))
    t0 = time.monotonic()
    token = mint_gateway_token()
    req = Request(
        AUDIENCE + "/v1/gemini/execute",
        data=body_bytes,
        method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(65537)
            doc = json.loads(raw.decode("utf-8", "replace"))
            txt = ((doc.get("result") or {}).get("text") if isinstance(doc, dict) else None)
            return {
                "http_status": int(resp.status),
                "elapsed_ms": round((time.monotonic() - t0) * 1000),
                "prompt_bytes": p_bytes,
                "body_bytes": len(body_bytes),
                "usage": doc.get("usage") if isinstance(doc, dict) else None,
                "reply_chars": len(txt) if isinstance(txt, str) else 0,
                "text": txt if isinstance(txt, str) else "",
            }
    except HTTPError as err:
        err_code = None
        err_preview = None
        try:
            body_err = err.read(2048).decode("utf-8", "replace")
            parsed = json.loads(body_err)
            if isinstance(parsed, dict):
                err_code = str(parsed.get("error") or parsed.get("code") or "")[:80]
                if parsed.get("message"):
                    err_preview = str(parsed.get("message"))[:100]
            else:
                err_preview = body_err[:100]
        except Exception:
            pass
        return {
            "http_status": int(err.code),
            "elapsed_ms": round((time.monotonic() - t0) * 1000),
            "prompt_bytes": p_bytes,
            "body_bytes": len(body_bytes),
            "error_code": err_code,
            "error_preview": err_preview,
        }
    except Exception as exc:
        return {
            "elapsed_ms": round((time.monotonic() - t0) * 1000),
            "prompt_bytes": p_bytes,
            "body_bytes": len(body_bytes),
            "error": f"{type(exc).__name__}:{str(exc)[:120]}",
        }

try:
    load_postgres_bundle("JANUS_API_POSTGRES_BUNDLE", {
        "PRIVATE_DATABASE_URL": ("database_url", "pipeline_database_url"),
    })
    from services.api.repository import PostgresWorkspaceRepository
    from services.api.personal_strategy import PersonalStrategyService, encoded
    from services.api.personal_strategy_contract import (
        DAILY, ReportOutput, Risk, StrategyInput, TAIPEI, preview
    )
    from services.api.personal_research_worker import (
        FlashClient, SYSTEM, _build_report_prompt, _extract_json_object, _normalize_symbol
    )

    repo = PostgresWorkspaceRepository(os.environ["PRIVATE_DATABASE_URL"])
    svc = PersonalStrategyService(repo)
    with repo._connection() as c:
        row = c.execute(
            "SELECT user_id FROM private.current_positions WHERE shares > 0 "
            "GROUP BY user_id ORDER BY count(*) DESC LIMIT 1"
        ).fetchone()
        if not row:
            row = c.execute("SELECT user_id FROM private.users LIMIT 1").fetchone()
        owner_id = row["user_id"]
        snap = svc.snapshot(c, owner_id)

    symbols = sorted({s["symbol"] for s in (snap.get("holdings") or []) + (snap.get("watchlist") or [])})
    out["snapshot"] = {
        "bytes": len(encoded(snap).encode("utf-8")),
        "holdings_count": len(snap.get("holdings") or []),
        "watchlist_count": len(snap.get("watchlist") or []),
        "distinct_symbols": len(symbols),
        "products_count": len(snap.get("products") or []),
        "insight_v2_count": len(snap.get("insight_v2") or {}),
    }

    synthetic_owner = "00000000-0000-4000-8000-000000000001"
    prepared = preview(StrategyInput(
        template_id="stock",
        custom_text="E2E read-only strategy verification without persisting to Owner.",
        private_ai_consent=True,
        protected_symbols=[],
        risk=Risk(
            tolerance="moderate",
            horizon="medium",
            minimum_cash_ratio=0.2,
            max_position_ratio=0.25,
            max_sector_ratio=0.4,
            loss_budget_ratio=0.05,
            max_drawdown_ratio=0.15,
            liquidity_need="none",
        ),
    ))

    # Test 1: Production FlashClient strategy generation (zero DB writes)
    t_strat = time.monotonic()
    try:
        client = FlashClient()
        client.bind_context(synthetic_owner, uuid4())
        client.select()
        strat_text, _ = client.generate(
            "說明以下已固定策略規則的適用方式、風險與待補條件，不改數值／規則，不查個人持股。只輸出Markdown，不使用HTML。\n"
            + encoded(prepared)
        )
        out["strategy_gen"] = {
            "status": "PASS" if isinstance(strat_text, str) and len(strat_text.strip()) > 0 else "EMPTY",
            "elapsed_ms": round((time.monotonic() - t_strat) * 1000),
            "reply_chars": len(strat_text or ""),
        }
    except Exception as exc:
        out["strategy_gen"] = {
            "status": "FAILED",
            "elapsed_ms": round((time.monotonic() - t_strat) * 1000),
            "error": f"{type(exc).__name__}:{str(exc)[:140]}",
        }

    # Test 2: Production _build_report_prompt -> live Gateway -> ReportOutput validator (zero DB writes)
    test_snap = dict(snap)
    test_snap["strategy"] = {
        "version_id": str(uuid4()),
        "week_start": datetime.now(TAIPEI).date().isoformat(),
        "paused": False,
        "rules": prepared["rules"],
    }
    external = {
        "facts": [{
            "source": "janus_verified_db",
            "symbols": symbols,
            "insight_v2_count": len(snap.get("insight_v2") or {}),
            "products_count": len(snap.get("products") or []),
            "last_quotes_count": len(snap.get("last_quotes") or []),
        }],
        "sources": [],
        "missing": [],
        "queried_at": datetime.now(TAIPEI).isoformat(),
    }
    prod_prompt = SYSTEM + "\n" + _build_report_prompt(
        "postmarket", test_snap, external, DAILY, symbols, concise_schema=True
    )
    res_rep = _gw_post(synthetic_owner, prod_prompt)
    raw_rep = res_rep.pop("text", "")
    if raw_rep:
        try:
            parsed_rep = ReportOutput.model_validate_json(_extract_json_object(raw_rep))
            norm_cov = {_normalize_symbol(s) for s in parsed_rep.covered_symbols}
            norm_exp = {_normalize_symbol(s) for s in symbols}
            res_rep["parsed_ok"] = True
            res_rep["sections_count"] = len(parsed_rep.sections)
            res_rep["expected_sections"] = len(DAILY)
            res_rep["covered_count"] = len(norm_cov)
            res_rep["expected_symbols_count"] = len(norm_exp)
            res_rep["missing_symbols"] = sorted(norm_exp - norm_cov)[:10]
            res_rep["status"] = "PASS" if (len(parsed_rep.sections) == len(DAILY) and norm_cov == norm_exp) else "COVERAGE_MISMATCH"
        except Exception as exc:
            res_rep["parsed_ok"] = False
            res_rep["parse_error"] = f"{type(exc).__name__}:{str(exc)[:140]}"
            res_rep["status"] = "INVALID_JSON"
    else:
        res_rep["status"] = "HTTP_ERROR"
    out["production_report_gen"] = res_rep
except Exception as exc:
    out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_AI_ACT_F2=" + json.dumps(out, sort_keys=True, ensure_ascii=True), flush=True)
"""


AI_ACT_F3_VERIFY_SCRIPT = r"""
import json
import os
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
from packages.analysis_product import content_hash, numeric_facts
from packages.postgres_bundle import load_postgres_bundle
from intelligence_mart.runtime import _settings
from intelligence_mart.product_runtime import _compact_ceo_fact_pack, execute_ceo
from intelligence_mart.provider_routing import ProviderRouter, _prompt

out = {"results": []}
try:
    load_postgres_bundle("JANUS_MART_POSTGRES_BUNDLE", {
        "PUBLICATION_DB_PASSWORD": ("mart_publication_password", "publication_password"),
    })
    settings = _settings("PUBLICATION_DB")
    with psycopg.connect(
        host=settings["host"],
        dbname=settings["name"],
        user=settings["user"],
        password=settings["password"],
        sslmode="require",
        connect_timeout=5,
        row_factory=dict_row,
        options="-c statement_timeout=15000",
    ) as conn:
        for sym in ("2330", "0050"):
            row = conn.execute(
                "SELECT payload_json, octet_length(payload_json::text) AS raw_bytes "
                "FROM private.specialist_product "
                "WHERE symbol=%s ORDER BY analysis_as_of DESC, created_at DESC LIMIT 1",
                (sym,),
            ).fetchone()
            if not row:
                out["results"].append({"symbol": sym, "status": "NO_BASELINE"})
                continue
            baseline = dict(row["payload_json"])
            raw_bytes = int(row["raw_bytes"] or 0)
            baseline_hash = baseline["content_hash"]
            compact_pack = _compact_ceo_fact_pack(baseline)
            compact_specialists = compact_pack.pop("specialists")
            inputs_preview = {
                "fact_pack": compact_pack,
                "validated_specialists": compact_specialists,
                "validated_role_artifact_hashes": [a["output_hash"] for a in baseline["specialists"]],
                "canonical_numbers_are_read_only": True,
                "previous_analysis": None,
                "numeric_facts": numeric_facts(baseline),
                "numeric_claim_policy": (
                    "Prefer narrative prose without numbers. Any number in claim text or missing_information "
                    "must appear as an exact numeric_facts key=value binding. Do not repeat numeric dates, horizons or stock codes "
                    "outside a binding. The canonical UI already displays formatted numbers."
                ),
            }
            prompt_bytes = len(_prompt("ceo", inputs_preview).encode("utf-8"))
            if prompt_bytes > 28_000:
                compact_pack = _compact_ceo_fact_pack(
                    baseline, max_evidence=4, max_plain=120, max_missing=8
                )
                compact_specialists = compact_pack.pop("specialists")
                inputs_preview["fact_pack"] = compact_pack
                inputs_preview["validated_specialists"] = compact_specialists
                prompt_bytes = len(_prompt("ceo", inputs_preview).encode("utf-8"))
            req_id = str(uuid4())
            request = {
                "request_id": req_id,
                "symbol": sym,
                "profile_id": "default",
                "profile_version": 2,
                "baseline_json": baseline,
                "baseline_hash": baseline_hash,
                "previous_report": None,
            }
            router = ProviderRouter.from_environment({}, bounded_manual=True)
            gw = router.providers["gemini"]
            if hasattr(gw, "bind_context"):
                gw.bind_context(owner_id="00000000-0000-4000-8000-000000000001", request_id=req_id)

            class _SpyRouter:
                def __init__(self, inner):
                    self._inner = inner
                    self.last_output = None
                    self.last_prompt_bytes = None
                def invoke(self, role, role_input, *, should_stop=None):
                    self.last_prompt_bytes = len(_prompt(role, role_input).encode("utf-8"))
                    res = self._inner.invoke(role, role_input, should_stop=should_stop)
                    self.last_output = res.output
                    return res

            spy = _SpyRouter(router)
            state, report, audit, reason = execute_ceo(request, spy)
            validation_error = None
            if reason == "output_validation_failed" and spy.last_output is not None:
                from packages.analysis_product import validate_ceo_output
                try:
                    validate_ceo_output(spy.last_output, baseline, has_previous=False)
                except ValueError as ve:
                    validation_error = str(ve)[:100]
            entry = {
                "symbol": sym,
                "analysis_as_of": baseline.get("analysis_as_of"),
                "raw_bytes": raw_bytes,
                "prompt_bytes": spy.last_prompt_bytes,
                "gateway_url": os.environ.get("MART_OMNI_GATEWAY_URL"),
                "state": state,
                "reason": reason,
                "has_report": report is not None,
                "stance": ((report or {}).get("output") or {}).get("stance"),
                "missing_count": len(((report or {}).get("output") or {}).get("missing_information") or []),
                "attempts": audit.get("attempts"),
                "execution_policy": audit.get("execution_policy"),
            }
            if validation_error is not None:
                entry["validation_error"] = validation_error
            out["results"].append(entry)
except Exception as exc:
    out["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

print("OPS_AI_ACT_F3=" + json.dumps(out, sort_keys=True, ensure_ascii=True), flush=True)
"""


def _ensure_job_iam_roles(job_name: str, member: str, roles: tuple[str, ...]) -> dict[str, Any]:
    path = f"{rollout.ROOT}/jobs/{job_name}"
    policy = rollout.cloud(path + ":getIamPolicy")
    updated = json.loads(json.dumps(policy))
    bindings = updated.setdefault("bindings", [])
    changed = False
    for role in roles:
        binding = next((b for b in bindings if b.get("role") == role and not b.get("condition")), None)
        if binding is None:
            binding = {"role": role, "members": []}
            bindings.append(binding)
        if member not in binding["members"]:
            binding["members"].append(member)
            changed = True
    if changed:
        rollout.cloud(path + ":setIamPolicy", {"policy": updated}, "POST")
    readback = rollout.cloud(path + ":getIamPolicy")
    verified = all(
        any(b.get("role") == role and not b.get("condition") and member in (b.get("members") or [])
            for b in (readback.get("bindings") or []))
        for role in roles
    )
    return {"job": job_name, "changed": changed, "verified": verified, "roles": list(roles)}


def _run_job_env_and_read_log(
    *,
    job_name: str,
    env_overrides: list[dict[str, str]],
    timeout_seconds: str,
    poll_deadline_seconds: int = 720,
) -> dict[str, Any]:
    job_data = rollout.cloud(f"{rollout.ROOT}/jobs/{job_name}")
    containers = job_data["template"]["template"]["containers"]
    if len(containers) != 1:
        raise ValueError(f"{job_name}_single_container_required")
    container = containers[0]
    override: dict[str, Any] = {"env": env_overrides}
    if container.get("name"):
        override["name"] = container["name"]
    operation = rollout.cloud(
        f"{rollout.ROOT}/jobs/{job_name}:run",
        {
            "etag": job_data["etag"],
            "overrides": {
                "taskCount": 1,
                "timeout": timeout_seconds,
                "containerOverrides": [override],
            },
        },
        "POST",
    )
    op_name = operation.get("name", "")
    if not op_name.startswith(rollout.ROOT + "/operations/"):
        raise RuntimeError(f"{job_name}_operation_invalid")
    deadline = time.monotonic() + poll_deadline_seconds
    exec_full = ""
    while time.monotonic() < deadline:
        op = rollout.cloud(op_name)
        if op.get("done"):
            if op.get("error"):
                raise RuntimeError(f"{job_name}_op_error:{str(op['error'])[:120]}")
            exec_full = (op.get("response") or {}).get("name", "")
            break
        time.sleep(3)
    if not exec_full:
        raise RuntimeError(f"{job_name}_poll_timeout")
    exec_short = exec_full.rsplit("/", 1)[-1]
    exec_state = rollout.cloud(exec_full)
    succeeded = int(exec_state.get("succeededCount") or 0)
    failed = int(exec_state.get("failedCount") or 0)
    entries: list[Any] = []
    time.sleep(3)
    ok_log, logs = _gcloud_json([
        "logging", "read",
        f'resource.type="cloud_run_job" AND labels."run.googleapis.com/execution_name"="{exec_short}"',
        "--limit=40",
    ], timeout=45)
    if ok_log and isinstance(logs, list):
        for r in reversed(logs):
            jp = r.get("jsonPayload")
            tp = r.get("textPayload")
            if isinstance(jp, dict):
                entries.append(jp)
            elif isinstance(tp, str) and tp.strip().startswith("{"):
                try:
                    entries.append(json.loads(tp.strip()))
                except json.JSONDecodeError:
                    entries.append(tp.strip()[:260])
    return {
        "execution": exec_short,
        "succeeded": succeeded,
        "failed": failed,
        "entries": entries[-5:],
    }


def _activate_and_verify_ai_reports(*, run_f1: bool = True) -> dict[str, Any]:
    from urllib.request import urlopen as _urlopen
    out: dict[str, Any] = {"gcp": {}, "f1": {}, "f2": {}, "f3": {}}

    # 1) IAM binding on janus-intelligence-mart + deploy janus-ceo-analysis to current SHA + canonical gateway
    try:
        api_member = f"serviceAccount:janus-user-api@{rollout.PROJECT}.iam.gserviceaccount.com"
        iam_res = _ensure_job_iam_roles(
            "janus-intelligence-mart",
            api_member,
            ("roles/run.jobsExecutorWithOverrides", "roles/run.viewer"),
        )
        out["gcp"]["mart_iam"] = iam_res
        mart_job = rollout.cloud(f"{rollout.ROOT}/jobs/janus-intelligence-mart")
        mart_image = mart_job["template"]["template"]["containers"][0]["image"].removeprefix("cache.us-docker.pkg.dev/")
        with _urlopen("https://janus-api-2oo7qbkd5q-uc.a.run.app/app/build-id.txt", timeout=20) as resp:
            api_sha = resp.read(128).decode("utf-8").strip()
        skopeo_meta = json.loads(
            subprocess.check_output(["skopeo", "inspect", "--no-creds", f"docker://{mart_image}"], text=True)
        )
        mart_sha = str(((skopeo_meta.get("Labels") or {}).get("org.opencontainers.image.revision")) or "").strip()
        out["gcp"]["mart_image"] = mart_image
        out["gcp"]["mart_sha"] = mart_sha
        out["gcp"]["api_sha"] = api_sha
        if api_sha != mart_sha:
            raise RuntimeError(f"sha_mismatch:api={api_sha}:mart={mart_sha}")
        proc = subprocess.run(
            ["python3", "scripts/gcp/ceo_worker_deploy.py", "--image", mart_image, "--sha", api_sha],
            capture_output=True,
            text=True,
            timeout=540,
            check=False,
        )
        out["gcp"]["ceo_deploy"] = {
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip()[-800:],
            "stderr": (proc.stderr or "").strip()[-400:],
        }
        ceo_job = rollout.cloud(f"{rollout.ROOT}/jobs/janus-ceo-analysis")
        ceo_env = {e["name"]: e.get("value") for e in ceo_job["template"]["template"]["containers"][0].get("env", []) if "value" in e}
        out["gcp"]["ceo_after"] = {
            "sha": (ceo_job.get("labels") or {}).get("janus-git-sha"),
            "image": ceo_job["template"]["template"]["containers"][0]["image"].removeprefix("cache.us-docker.pkg.dev/"),
            "gateway_url": ceo_env.get("MART_OMNI_GATEWAY_URL"),
            "container_name": ceo_job["template"]["template"]["containers"][0].get("name"),
        }
    except Exception as exc:
        out["gcp"]["error"] = f"{type(exc).__name__}:{str(exc)[:220]}"

    # 2) Feature 1: StockInsightV2 (optional skip when already verified)
    if run_f1:
        try:
            out["f1"]["full_batch"] = _run_job_env_and_read_log(
                job_name="janus-intelligence-mart",
                env_overrides=[
                    {"name": "MART_OPERATION", "value": "ai-insight-v2"},
                    {"name": "INSIGHT_V2_SYMBOLS", "value": ""},
                    {"name": "INSIGHT_V2_MAX_SYMBOLS", "value": "50"},
                    {"name": "AI_SYNTHESIS_ENABLED", "value": "true"},
                    {"name": "JANUS_LLM_MODEL", "value": "gemini-4-hydrogen"},
                    {"name": "JANUS_LLM_THINKING_LEVEL", "value": "LOW"},
                ],
                timeout_seconds="600s",
                poll_deadline_seconds=720,
            )
        except Exception as exc:
            out["f1"]["full_batch_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
        try:
            out["f1"]["force_refresh_2330"] = _run_job_env_and_read_log(
                job_name="janus-intelligence-mart",
                env_overrides=[
                    {"name": "MART_OPERATION", "value": "ai-insight-v2"},
                    {"name": "INSIGHT_V2_SYMBOLS", "value": "2330"},
                    {"name": "INSIGHT_V2_FORCE_REFRESH", "value": "true"},
                    {"name": "AI_SYNTHESIS_ENABLED", "value": "true"},
                    {"name": "JANUS_LLM_MODEL", "value": "gemini-4-hydrogen"},
                    {"name": "JANUS_LLM_THINKING_LEVEL", "value": "LOW"},
                ],
                timeout_seconds="180s",
                poll_deadline_seconds=300,
            )
        except Exception as exc:
            out["f1"]["force_refresh_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
        try:
            out["f1"]["readback"] = _run_ephemeral_diag(
                job_name="janus-private-pipeline",
                script=AI_ACT_F1_VERIFY_SCRIPT,
                marker="OPS_AI_ACT_F1=",
                timeout_seconds="120s",
            )
        except Exception as exc:
            out["f1"]["readback_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
    else:
        out["f1"]["skipped"] = "already_verified_in_run_50630305160"

    # 3) Feature 2: Personal Strategy Gateway diagnostics + concise report smoke (zero Owner writes)
    try:
        out["f2"]["gateway_e2e"] = _run_ephemeral_diag(
            job_name="janus-private-pipeline",
            script=AI_ACT_F2_VERIFY_SCRIPT,
            marker="OPS_AI_ACT_F2=",
            timeout_seconds="180s",
        )
    except Exception as exc:
        out["f2"]["gateway_e2e_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

    # 4) Feature 3: CEO direct v2 REST preflight + dispatch probe + live Gateway execute_ceo on real 2330 & 0050
    try:
        ceo_meta = rollout.cloud(f"{rollout.ROOT}/jobs/janus-ceo-analysis")
        containers = ((ceo_meta.get("template") or {}).get("template") or {}).get("containers") or []
        ceo_iam = rollout.cloud(f"{rollout.ROOT}/jobs/janus-ceo-analysis:getIamPolicy")
        api_member = f"serviceAccount:janus-user-api@{rollout.PROJECT}.iam.gserviceaccount.com"
        iam_ok = all(
            any(b.get("role") == role and not b.get("condition") and api_member in (b.get("members") or [])
                for b in (ceo_iam.get("bindings") or []))
            for role in ("roles/run.jobsExecutorWithOverrides", "roles/run.viewer")
        )
        ok_state = (
            not ceo_meta.get("reconciling", False)
            and len(containers) == 1
            and containers[0].get("name") == "ceo"
            and (ceo_meta.get("terminalCondition") or {}).get("state") == "CONDITION_SUCCEEDED"
            and iam_ok
        )
        out["f3"]["preflight"] = "PASS" if ok_state else {
            "status": "FAILED",
            "reconciling": bool(ceo_meta.get("reconciling", False)),
            "container_count": len(containers),
            "container_name": containers[0].get("name") if containers else None,
            "terminal_state": (ceo_meta.get("terminalCondition") or {}).get("state"),
            "iam_ok": iam_ok,
        }
    except Exception as exc:
        out["f3"]["preflight"] = f"FAILED:{type(exc).__name__}:{str(exc)[:140]}"
    try:
        import uuid as _uuid
        out["f3"]["dispatch_probe"] = _run_job_env_and_read_log(
            job_name="janus-ceo-analysis",
            env_overrides=[
                {"name": "MART_OPERATION", "value": "ceo-request"},
                {"name": "CEO_REQUEST_ID", "value": str(_uuid.uuid4())},
            ],
            timeout_seconds="120s",
            poll_deadline_seconds=240,
        )
    except Exception as exc:
        out["f3"]["dispatch_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
    try:
        out["f3"]["gateway_e2e"] = _run_ephemeral_diag(
            job_name="janus-ceo-analysis",
            script=AI_ACT_F3_VERIFY_SCRIPT,
            marker="OPS_AI_ACT_F3=",
            timeout_seconds="300s",
        )
    except Exception as exc:
        out["f3"]["gateway_e2e_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

    return out


def _diff_json_safe(a: Any, b: Any, path: str = "") -> list[dict[str, Any]]:
    deny = ("KEY", "TOKEN", "SECRET", "PASSWORD", "BUNDLE", "AUTH")
    diffs: list[dict[str, Any]] = []
    if type(a) is not type(b):
        diffs.append({"path": path, "a": str(a)[:120], "b": str(b)[:120]})
        return diffs
    if isinstance(a, dict):
        for k in sorted(set(a.keys()) | set(b.keys())):
            sub = f"{path}.{k}" if path else str(k)
            if any(tok in str(k).upper() for tok in deny):
                if (k in a) != (k in b) or (a.get(k) != b.get(k)):
                    diffs.append({"path": sub, "a": "<redacted>", "b": "<redacted>"})
                continue
            if k not in a:
                diffs.append({"path": sub, "a": "<missing>", "b": str(b[k])[:160]})
            elif k not in b:
                diffs.append({"path": sub, "a": str(a[k])[:160], "b": "<missing>"})
            else:
                diffs.extend(_diff_json_safe(a[k], b[k], sub))
    elif isinstance(a, list):
        if len(a) != len(b):
            diffs.append({"path": f"{path}.__len__", "a": len(a), "b": len(b)})
        # For env lists, compare by name so reordering/extra keys are super clear.
        if path.endswith(".env") and all(isinstance(x, dict) and "name" in x for x in a + b):
            amap = {x["name"]: x for x in a}
            bmap = {x["name"]: x for x in b}
            for nm in sorted(set(amap.keys()) | set(bmap.keys())):
                sub = f"{path}[{nm}]"
                is_sec = any(tok in nm.upper() for tok in deny)
                if nm not in amap:
                    diffs.append({"path": sub, "a": "<missing>", "b": "<redacted>" if is_sec else str(bmap[nm])[:160]})
                elif nm not in bmap:
                    diffs.append({"path": sub, "a": "<redacted>" if is_sec else str(amap[nm])[:160], "b": "<missing>"})
                elif amap[nm] != bmap[nm]:
                    diffs.append({"path": sub, "a": "<redacted>" if is_sec else str(amap[nm])[:160], "b": "<redacted>" if is_sec else str(bmap[nm])[:160]})
        else:
            for idx, (xa, xb) in enumerate(zip(a, b)):
                diffs.extend(_diff_json_safe(xa, xb, f"{path}[{idx}]"))
    elif a != b:
        diffs.append({"path": path, "a": str(a)[:160], "b": str(b)[:160]})
    return diffs[:40]


def _diag_ceo_drift_and_f3() -> dict[str, Any]:
    from urllib.request import urlopen as _urlopen
    import ceo_worker_template
    out: dict[str, Any] = {"gcp": {}, "f3": {}}

    try:
        existing = rollout.cloud(f"{rollout.ROOT}/jobs/janus-ceo-analysis")
        mart_job = rollout.job("janus-intelligence-mart")
        mart_image = mart_job["template"]["template"]["containers"][0]["image"].removeprefix("cache.us-docker.pkg.dev/")
        with _urlopen("https://janus-api-2oo7qbkd5q-uc.a.run.app/app/build-id.txt", timeout=20) as resp:
            api_sha = resp.read(128).decode("utf-8").strip()
        desired = ceo_worker_template.template(mart_job, mart_image, api_sha)
        previous = json.loads(json.dumps(existing["template"]))
        previous["template"]["containers"][0]["image"] = desired["template"]["template"]["containers"][0]["image"]
        env = previous["template"]["containers"][0].get("env", [])
        target_env = desired["template"]["template"]["containers"][0]["env"]
        gateway_keys = {"MART_CEO_GEMINI_VIA_OMNIAGENT", "MART_OMNI_GATEWAY_URL"}
        out["gcp"]["env_non_gateway_equal"] = (
            [e for e in env if e["name"] not in gateway_keys]
            == [e for e in target_env if e["name"] not in gateway_keys]
        )
        previous["template"]["containers"][0]["env"] = target_env
        out["gcp"]["drift_diff"] = _diff_json_safe(previous, desired["template"])
        out["gcp"]["raw_env_diff"] = _diff_json_safe(
            {"env": env}, {"env": target_env}
        )
        out["gcp"]["ceo_labels"] = existing.get("labels")
        out["gcp"]["mart_image"] = mart_image
        out["gcp"]["api_sha"] = api_sha
    except Exception as exc:
        out["gcp"]["error"] = f"{type(exc).__name__}:{str(exc)[:220]}"

    try:
        out["f3"]["mart_gateway_e2e"] = _run_ephemeral_diag(
            job_name="janus-intelligence-mart",
            script=AI_ACT_F3_VERIFY_SCRIPT,
            marker="OPS_AI_ACT_F3=",
            timeout_seconds="240s",
            env_overrides=[
                {"name": "MART_CEO_GEMINI_ONLY", "value": "true"},
                {"name": "MART_CEO_GEMINI_VIA_OMNIAGENT", "value": "true"},
                {"name": "MART_OMNI_GATEWAY_URL", "value": "https://omniagent-agent-gateway-2oo7qbkd5q-uc.a.run.app"},
                {"name": "MART_GEMINI_MODEL", "value": "gemini-3.5-flash-lite"},
                {"name": "MART_GEMINI_FREE_TIER_CONFIRMED", "value": "true"},
            ],
        )
    except Exception as exc:
        out["f3"]["mart_gateway_e2e_error"] = f"{type(exc).__name__}:{str(exc)[:220]}"

    return out


CONTROLLER_ERRORS_DB_SCRIPT = r"""
from datetime import datetime, timezone
import json

out = {}

def _q(name, fn):
    try:
        out[name] = fn()
    except Exception as exc:
        out[name] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}

def _check_controller_import():
    from ingestion_core import batch_controller
    rows = batch_controller.due_batches(datetime.now(timezone.utc))
    return {"import_ok": True, "due_keys": [r[0] for r in rows]}

_q("controller_import_check", _check_controller_import)

control = None
try:
    from ingestion_core.__main__ import _control_plane
    control = _control_plane()

    def _run_ro(fn):
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")
            return fn(cur)

    def _status_counts(cur):
        cur.execute("SELECT state->>'status', count(*) FROM control.batch_occurrences GROUP BY 1 ORDER BY 2 DESC")
        return [{"s": r[0], "n": int(r[1])} for r in cur.fetchall()]

    def _recent_occurrences(cur):
        cur.execute(
            "SELECT occurrence_id, scheduled_at::text, updated_at::text, "
            "state->>'batch', state->>'job', state->>'status', state->>'origin', "
            "left(COALESCE(state->>'reason', state->>'error', ''), 120), "
            "state->>'execution', state->>'backup_date', state->>'backup_status', "
            "state->'dependencies', state->>'duration_seconds' "
            "FROM control.batch_occurrences "
            "WHERE scheduled_at >= '2026-12-23T00:00:00Z'::timestamptz "
            "   OR updated_at >= '2026-12-24T00:00:00Z'::timestamptz "
            "   OR state->>'status' IN ('pending','dispatching','running','ambiguous','failed') "
            "ORDER BY updated_at DESC, occurrence_id LIMIT 45"
        )
        rows = []
        for r in cur.fetchall():
            rows.append({
                "id": str(r[0]),
                "sched": str(r[1])[:19] if r[1] else None,
                "upd": str(r[2])[:19] if r[2] else None,
                "b": r[3],
                "j": str(r[4]).replace("janus-", "") if r[4] else None,
                "s": r[5],
                "o": r[6],
                "r": r[7] or None,
                "ex": str(r[8]).rsplit("/", 1)[-1] if r[8] else None,
                "bd": r[9],
                "bs": r[10],
                "dep": r[11],
                "dur": r[12],
            })
        return rows

    def _recent_outbox(cur):
        cur.execute(
            "SELECT created_at::text, payload->>'occurrence_id', payload->>'batch', "
            "payload->>'action', payload->>'status', "
            "left(COALESCE(payload->>'reason', ''), 120), "
            "payload->>'controller_execution' "
            "FROM control.batch_event_outbox "
            "WHERE created_at >= '2026-12-24T16:00:00Z'::timestamptz "
            "ORDER BY created_at DESC LIMIT 35"
        )
        return [
            {
                "at": str(r[0])[:19] if r[0] else None,
                "id": r[1],
                "b": r[2],
                "a": r[3],
                "s": r[4],
                "r": r[5] or None,
                "ce": str(r[6]).rsplit("/", 1)[-1] if r[6] else None,
            }
            for r in cur.fetchall()
        ]

    def _ledger_backups(cur):
        cur.execute(
            "SELECT backup_date::text, status, retention_status, size_bytes, error_code, "
            "requested_at::text, completed_at::text "
            "FROM control.ledger_backup_requests "
            "ORDER BY backup_date DESC LIMIT 10"
        )
        return [
            {
                "d": r[0],
                "s": r[1],
                "rs": r[2],
                "sz": int(r[3]) if r[3] is not None else None,
                "err": r[4],
                "req": str(r[5])[:19] if r[5] else None,
                "cmp": str(r[6])[:19] if r[6] else None,
            }
            for r in cur.fetchall()
        ]

    def _admin_settings(cur):
        cur.execute(
            "SELECT setting_key, version, updated_at::text, updated_by, value_json "
            "FROM control.admin_settings "
            "WHERE setting_key IN ('schedule', 'batch_schedule_epoch', 'batch_controller_runtime') "
            "   OR setting_key LIKE 'batch_control:%%' "
            "ORDER BY setting_key"
        )
        items = []
        for key, ver, upd, upd_by, val in cur.fetchall():
            safe_val = val
            if isinstance(val, dict):
                if key == "batch_controller_runtime":
                    safe_val = {
                        k: val.get(k)
                        for k in ("observed_at", "mode", "not_before", "latest_logs")
                        if k in val
                    }
                elif key == "schedule":
                    safe_val = {"holiday_overrides": val.get("holiday_overrides")}
            items.append({
                "k": key,
                "v": int(ver) if ver is not None else None,
                "u": str(upd)[:19] if upd else None,
                "by": upd_by,
                "val": safe_val,
            })
        return items

    def _recent_executions(cur):
        cur.execute(
            "SELECT execution_id::text, trigger_type, status, error_code, "
            "requested_at::text, started_at::text, finished_at::text, "
            "claimed_by, claimed_until::text "
            "FROM control.executions "
            "ORDER BY requested_at DESC LIMIT 12"
        )
        return [
            {
                "id": str(r[0])[:8],
                "t": r[1],
                "s": r[2],
                "err": r[3],
                "req": str(r[4])[:19] if r[4] else None,
                "st": str(r[5])[:19] if r[5] else None,
                "fin": str(r[6])[:19] if r[6] else None,
                "cb": r[7],
                "cu": str(r[8])[:19] if r[8] else None,
            }
            for r in cur.fetchall()
        ]

    def _private_recalc_counts(cur):
        cur.execute(
            "SELECT status, count(*) FROM private.recalculation_requests "
            "GROUP BY status ORDER BY status"
        )
        return [{"s": r[0], "n": int(r[1])} for r in cur.fetchall()]

    def _advisory_locks(cur):
        cur.execute(
            "SELECT pid, granted, classid, objid FROM pg_locks "
            "WHERE locktype='advisory' AND classid=1835102836"
        )
        return [{"pid": int(r[0]), "g": bool(r[1]), "c": int(r[2]), "o": int(r[3])} for r in cur.fetchall()]

    for name, fn in (
        ("status_counts", _status_counts),
        ("recent_occurrences", _recent_occurrences),
        ("recent_outbox", _recent_outbox),
        ("ledger_backups", _ledger_backups),
        ("admin_settings", _admin_settings),
        ("recent_executions", _recent_executions),
        ("private_recalc_counts", _private_recalc_counts),
        ("advisory_locks", _advisory_locks),
    ):
        _q(name, lambda f=fn: _run_ro(f))
except Exception as exc:
    out["db_connect_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
finally:
    if control is not None:
        control.close()

print("OPS_CTRL_DB=" + json.dumps(out, sort_keys=True, ensure_ascii=True, separators=(",", ":")), flush=True)
"""


def _redact_log_text(text: str) -> str:
    redacted = re.sub(r"(?i)bearer\s+\S+", "Bearer [REDACTED]", text)
    redacted = re.sub(
        r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*([=:])\s*([^\s,\"'\}]+)",
        r"\1\2[REDACTED]",
        redacted,
    )
    redacted = re.sub(r"postgres(?:ql)?://[^\s\"']+", "postgresql://[REDACTED]", redacted)
    return redacted


def _collect_controller_errors_gcp() -> dict[str, Any]:
    out: dict[str, Any] = {"controller_job": {}, "scheduler": {}, "executions": {}}
    try:
        out["controller_job"] = _extract_job_metadata("janus-batch-controller")
    except Exception as exc:
        out["controller_job"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    try:
        proc = subprocess.run(
            [
                "gcloud",
                "scheduler",
                "jobs",
                "describe",
                "janus-ingestion-daily",
                f"--project={rollout.PROJECT}",
                f"--location={rollout.REGION}",
                "--format=json",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0:
            sched = json.loads(proc.stdout or "{}")
            out["scheduler"] = {
                k: sched.get(k)
                for k in ("state", "schedule", "timeZone", "lastAttemptTime", "status")
            }
        else:
            out["scheduler"] = {"error": f"gcloud_exit_{proc.returncode}"}
    except Exception as exc:
        out["scheduler"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    for job_name, limit in (
        ("janus-batch-controller", 15),
        ("janus-ingestion-core", 8),
        ("janus-intelligence-mart", 8),
        ("janus-private-pipeline", 8),
    ):
        try:
            listing = rollout.cloud(f"{rollout.ROOT}/jobs/{job_name}/executions?pageSize=20")
            raw_execs = list(listing.get("executions") or [])
            raw_execs.sort(key=lambda e: str(e.get("createTime") or ""), reverse=True)
            rows = []
            for ex in raw_execs[:limit]:
                conditions = ex.get("conditions") or []
                comp = next((c for c in conditions if c.get("type") == "Completed"), {})
                if not comp:
                    comp = ex.get("terminalCondition") or {}
                containers = ((ex.get("template") or {}).get("containers")) or []
                c0 = containers[0] if containers else {}
                rows.append({
                    "name": str(ex.get("name") or "").rsplit("/", 1)[-1],
                    "createTime": ex.get("createTime"),
                    "startTime": ex.get("startTime"),
                    "completionTime": ex.get("completionTime"),
                    "succeededCount": int(ex.get("succeededCount") or 0),
                    "failedCount": int(ex.get("failedCount") or 0),
                    "cancelledCount": int(ex.get("cancelledCount") or 0),
                    "completed_state": comp.get("state"),
                    "completed_reason": comp.get("reason"),
                    "completed_message": _redact_log_text(str(comp.get("message") or ""))[:200] or None,
                    "args_override": bool(c0.get("args")),
                })
            out["executions"][job_name] = rows
        except Exception as exc:
            out["executions"][job_name] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    return out


CONTROLLER_DETAIL_DB_SCRIPT = r"""
import json

out = {}

def _q(name, fn):
    try:
        out[name] = fn()
    except Exception as exc:
        out[name] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}

control = None
try:
    from ingestion_core.__main__ import _control_plane
    control = _control_plane()

    def _run_ro(fn):
        with control._tx() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")
            return fn(cur)

    def _status_counts(cur):
        cur.execute("SELECT state->>'status', count(*) FROM control.batch_occurrences GROUP BY 1 ORDER BY 2 DESC")
        return [{"s": r[0], "n": int(r[1])} for r in cur.fetchall()]

    def _ledger_backups(cur):
        cur.execute(
            "SELECT backup_date::text, status, retention_status, size_bytes, error_code, "
            "requested_at::text, started_at::text, completed_at::text, retention_receipt "
            "FROM control.ledger_backup_requests "
            "ORDER BY backup_date DESC LIMIT 14"
        )
        rows = []
        for r in cur.fetchall():
            rr = r[8]
            rr_str = json.dumps(rr, ensure_ascii=True, separators=(",", ":"))[:250] if rr is not None else None
            rows.append({
                "d": r[0],
                "s": r[1],
                "rs": r[2],
                "sz": int(r[3]) if r[3] is not None else None,
                "err": r[4],
                "req": str(r[5])[:19] if r[5] else None,
                "st": str(r[6])[:19] if r[6] else None,
                "cmp": str(r[7])[:19] if r[7] else None,
                "rr": rr_str,
            })
        return rows

    def _recent_occurrences(cur):
        cur.execute(
            "SELECT occurrence_id, scheduled_at::text, updated_at::text, "
            "state->>'batch', state->>'status', "
            "left(COALESCE(state->>'reason', state->>'error', ''), 100), "
            "state->>'execution', state->>'backup_date', state->>'backup_status', "
            "state->>'duration_seconds' "
            "FROM control.batch_occurrences "
            "WHERE scheduled_at >= '2026-12-19T00:00:00Z'::timestamptz "
            "   OR state->>'status' IN ('pending','dispatching','running','ambiguous','failed') "
            "ORDER BY scheduled_at DESC, occurrence_id LIMIT 35"
        )
        return [
            {
                "id": str(r[0]),
                "sched": str(r[1])[:19] if r[1] else None,
                "upd": str(r[2])[:19] if r[2] else None,
                "b": r[3],
                "s": r[4],
                "r": r[5] or None,
                "ex": str(r[6]).rsplit("/", 1)[-1] if r[6] else None,
                "bd": r[7],
                "bs": r[8],
                "dur": r[9],
            }
            for r in cur.fetchall()
        ]

    def _recent_outbox(cur):
        cur.execute(
            "SELECT created_at::text, payload->>'occurrence_id', payload->>'batch', "
            "payload->>'action', payload->>'status', "
            "left(COALESCE(payload->>'reason', ''), 100), "
            "payload->>'controller_execution' "
            "FROM control.batch_event_outbox "
            "WHERE created_at >= '2026-12-24T00:00:00Z'::timestamptz "
            "  AND COALESCE(payload->>'action', '') <> 'tick' "
            "ORDER BY created_at DESC LIMIT 25"
        )
        return [
            {
                "at": str(r[0])[:19] if r[0] else None,
                "id": r[1],
                "b": r[2],
                "a": r[3],
                "s": r[4],
                "r": r[5] or None,
                "ce": str(r[6]).rsplit("/", 1)[-1] if r[6] else None,
            }
            for r in cur.fetchall()
        ]

    def _db_sizes(cur):
        cur.execute("SELECT pg_database_size('janus_control')")
        db_bytes = int(cur.fetchone()[0])
        cur.execute(
            "SELECT n.nspname || '.' || c.relname, pg_total_relation_size(c.oid), c.reltuples::bigint "
            "FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind IN ('r', 'p') "
            "  AND n.nspname IN ('control', 'private', 'publication', 'public') "
            "ORDER BY pg_total_relation_size(c.oid) DESC LIMIT 15"
        )
        tables = [
            {"t": str(r[0]), "b": int(r[1]), "rows": int(r[2])}
            for r in cur.fetchall()
        ]
        return {"janus_control_bytes": db_bytes, "top_tables": tables}

    def _batch_control_settings(cur):
        cur.execute(
            "SELECT setting_key, version, updated_at::text, updated_by, value_json "
            "FROM control.admin_settings "
            "WHERE setting_key = 'batch_schedule_epoch' "
            "   OR setting_key LIKE 'batch_control:%%' "
            "ORDER BY setting_key"
        )
        return [
            {
                "k": r[0],
                "v": int(r[1]) if r[1] is not None else None,
                "u": str(r[2])[:19] if r[2] else None,
                "by": r[3],
                "val": r[4],
            }
            for r in cur.fetchall()
        ]

    def _private_recalc_counts(cur):
        cur.execute(
            "SELECT status, count(*) FROM private.recalculation_requests "
            "GROUP BY status ORDER BY status"
        )
        return [{"s": r[0], "n": int(r[1])} for r in cur.fetchall()]

    for name, fn in (
        ("status_counts", _status_counts),
        ("ledger_backups", _ledger_backups),
        ("recent_occurrences", _recent_occurrences),
        ("recent_outbox", _recent_outbox),
        ("db_sizes", _db_sizes),
        ("batch_control_settings", _batch_control_settings),
        ("private_recalc_counts", _private_recalc_counts),
    ):
        _q(name, lambda f=fn: _run_ro(f))
except Exception as exc:
    out["db_connect_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
finally:
    if control is not None:
        control.close()

print("OPS_CTRL_DETAIL_DB=" + json.dumps(out, sort_keys=True, ensure_ascii=True, separators=(",", ":")), flush=True)
"""


def _read_execution_logs(job_name: str, exe_name: str, *, freshness: str = "7d") -> list[dict[str, Any]]:
    query = (
        'resource.type="cloud_run_job" '
        f'AND resource.labels.job_name="{job_name}" '
        f'AND labels."run.googleapis.com/execution_name"="{exe_name}"'
    )
    proc = subprocess.run(
        [
            "gcloud",
            "logging",
            "read",
            query,
            f"--project={rollout.PROJECT}",
            f"--freshness={freshness}",
            "--limit=80",
            "--format=json",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        return [{"error": f"gcloud_exit_{proc.returncode}"}]
    entries = json.loads(proc.stdout or "[]")
    entries.sort(key=lambda item: str(item.get("timestamp") or ""))
    lines: list[dict[str, Any]] = []
    for entry in entries:
        ts = str(entry.get("timestamp") or "")[:23]
        sev = entry.get("severity")
        jp = entry.get("jsonPayload")
        tp = entry.get("textPayload")
        if isinstance(jp, dict):
            compact = _redact_log_text(json.dumps(jp, ensure_ascii=True, separators=(",", ":")))[:350]
            lines.append({"ts": ts, "sev": sev, "json": compact})
        elif isinstance(tp, str) and tp.strip():
            lines.append({"ts": ts, "sev": sev, "text": _redact_log_text(tp.strip())[:350]})
    return lines[-25:]


def _collect_vm_and_gcs_backup_diag() -> dict[str, Any]:
    out: dict[str, Any] = {"gcs_backups": {}, "vm_diag": {}}
    prefix = f"gs://{rollout.PROJECT}-dev-private/pilot-ledger-backups/"
    try:
        proc = subprocess.run(
            [
                "gcloud",
                "storage",
                "ls",
                "-l",
                prefix + "daily/",
                prefix + "weekly/",
                prefix + "monthly/",
                f"--project={rollout.PROJECT}",
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if proc.returncode == 0:
            items: list[dict[str, Any]] = []
            for raw_line in (proc.stdout or "").splitlines():
                parts = raw_line.strip().split()
                if len(parts) >= 3 and parts[0].isdigit() and parts[2].startswith(prefix):
                    items.append({
                        "obj": parts[2][len(prefix):],
                        "b": int(parts[0]),
                        "ts": parts[1][:19],
                    })
            items.sort(key=lambda x: (x["ts"], x["obj"]), reverse=True)
            out["gcs_backups"] = {"total_seen": len(items), "latest": items[:30]}
        else:
            out["gcs_backups"] = {
                "error": f"gcloud_exit_{proc.returncode}",
                "stderr": _redact_log_text(proc.stderr or "")[:300],
            }
    except Exception as exc:
        out["gcs_backups"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    remote_cmd = (
        "echo '===DF==='; df -h / /tmp /var /var/lib/janus 2>/dev/null || df -h; "
        "echo '===MEM==='; free -m; "
        "echo '===OOM==='; sudo dmesg -T 2>/dev/null | grep -iE 'oom|out of memory|killed process' | tail -n 15 || true; "
        "echo '===FILES==='; sudo ls -lh /var/lib/janus/ 2>/dev/null || true; ls -ldh /tmp/janus-* 2>/dev/null || true; "
        "echo '===HASHES==='; sudo sha256sum /var/lib/janus/ledger-durability /var/lib/janus/ledger-backup-executor.py /var/lib/janus/private_ledger_backup_retention.py 2>/dev/null || true; "
        "echo '===UNITS==='; sudo systemctl show janus-ledger-backup-executor.timer janus-ledger-backup-executor.service janus-ledger-backup.timer --no-pager -p Id -p ActiveState -p UnitFileState -p Result -p ExecMainStatus -p ExecMainExitTimestamp -p LastTriggerUSec || true; "
        "echo '===RETENTION_RECEIPT==='; sudo head -c 1000 /var/lib/janus/private-ledger-backup-retention-receipt.json 2>/dev/null || true; "
        "echo ''; echo '===JOURNAL==='; sudo journalctl -u janus-ledger-backup-executor.service --since '2026-12-23 00:00:00' --no-pager -n 80 2>/dev/null | tail -n 60 || true"
    )
    try:
        proc = subprocess.run(
            [
                "gcloud",
                "compute",
                "ssh",
                "janus-postgres-dev",
                f"--project={rollout.PROJECT}",
                "--zone=us-central1-a",
                "--tunnel-through-iap",
                "--quiet",
                f"--command={remote_cmd}",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            out["vm_diag"] = {
                "exit_code": proc.returncode,
                "stderr": _redact_log_text(proc.stderr or "")[:500],
                "stdout": _redact_log_text(proc.stdout or "")[:500],
            }
        else:
            sections: dict[str, str] = {}
            cur_name: str | None = None
            buf: list[str] = []
            for line in (proc.stdout or "").splitlines():
                m = re.fullmatch(r"===([A-Z_]+)===", line.strip())
                if m:
                    if cur_name is not None:
                        text = _redact_log_text("\n".join(buf).strip())
                        sections[cur_name] = text[-2500:] if cur_name == "JOURNAL" else text[:800]
                    cur_name = m.group(1)
                    buf = []
                elif cur_name is not None:
                    buf.append(line)
            if cur_name is not None:
                text = _redact_log_text("\n".join(buf).strip())
                sections[cur_name] = text[-2500:] if cur_name == "JOURNAL" else text[:800]
            out["vm_diag"] = sections
    except Exception as exc:
        out["vm_diag"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    return out


def _collect_compaction_failure_logs(db_result: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"matched_occurrences": [], "execution_logs": {}, "keyword_logs": []}
    occs = db_result.get("recent_occurrences") if isinstance(db_result, dict) else None
    exe_names: list[str] = []
    if isinstance(occs, list):
        for row in occs:
            if not isinstance(row, dict):
                continue
            oid = str(row.get("id") or "")
            if oid == "iceberg-compaction/2026-12-19/22" or (
                row.get("b") == "iceberg-compaction" and row.get("s") == "failed"
            ):
                out["matched_occurrences"].append(row)
                ex = row.get("ex")
                if isinstance(ex, str) and ex and ex not in exe_names:
                    exe_names.append(ex)

    need_fallback = not exe_names
    for ex in exe_names[:2]:
        try:
            lines = _read_execution_logs("janus-ingestion-core", ex, freshness="14d")
            out["execution_logs"][ex] = lines
            if not lines or (len(lines) == 1 and "error" in lines[0]):
                need_fallback = True
        except Exception as exc:
            out["execution_logs"][ex] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
            need_fallback = True

    if need_fallback:
        try:
            query = (
                'resource.type="cloud_run_job" '
                'AND resource.labels.job_name="janus-ingestion-core" '
                'AND (textPayload:"compact" OR textPayload:"ICEBERG_MAINTENANCE")'
            )
            proc = subprocess.run(
                [
                    "gcloud",
                    "logging",
                    "read",
                    query,
                    f"--project={rollout.PROJECT}",
                    "--freshness=14d",
                    "--limit=30",
                    "--format=json",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0:
                entries = json.loads(proc.stdout or "[]")
                entries.sort(key=lambda item: str(item.get("timestamp") or ""))
                compact_lines = []
                for entry in entries[-25:]:
                    ts = str(entry.get("timestamp") or "")[:23]
                    sev = entry.get("severity")
                    ex_lbl = (entry.get("labels") or {}).get("run.googleapis.com/execution_name")
                    jp = entry.get("jsonPayload")
                    tp = entry.get("textPayload")
                    item: dict[str, Any] = {"ts": ts, "sev": sev, "ex": ex_lbl}
                    if isinstance(jp, dict):
                        item["json"] = _redact_log_text(json.dumps(jp, ensure_ascii=True, separators=(",", ":")))[:300]
                    elif isinstance(tp, str) and tp.strip():
                        item["text"] = _redact_log_text(tp.strip())[:300]
                    compact_lines.append(item)
                out["keyword_logs"] = compact_lines
            else:
                out["keyword_logs"] = [{"error": f"gcloud_exit_{proc.returncode}"}]
        except Exception as exc:
            out["keyword_logs"] = [{"error": f"{type(exc).__name__}:{str(exc)[:180]}"}]

    return out


def _collect_controller_error_logs(executions_map: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    targets: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(label: str, job_name: str, exe_name: str) -> None:
        if exe_name and (job_name, exe_name) not in seen:
            seen.add((job_name, exe_name))
            targets.append((label, job_name, exe_name))

    ctrl_rows = executions_map.get("janus-batch-controller")
    if isinstance(ctrl_rows, list) and ctrl_rows:
        failed_ctrl = [
            r for r in ctrl_rows
            if r.get("failedCount", 0) > 0 or r.get("completed_state") == "CONDITION_FAILED"
        ]
        if failed_ctrl:
            _add("ctrl_latest_failed", "janus-batch-controller", str(failed_ctrl[0]["name"]))
        idx_9mglj = next(
            (i for i, r in enumerate(ctrl_rows) if str(r.get("name")) == "janus-batch-controller-9mglj"),
            None,
        )
        if any(str(r.get("name")) == "janus-batch-controller-b6g98" for r in ctrl_rows):
            _add("ctrl_first_failed_b6g98", "janus-batch-controller", "janus-batch-controller-b6g98")
        elif failed_ctrl:
            _add("ctrl_oldest_failed", "janus-batch-controller", str(failed_ctrl[-1]["name"]))
        if idx_9mglj is not None and idx_9mglj + 1 < len(ctrl_rows):
            _add("ctrl_before_9mglj", "janus-batch-controller", str(ctrl_rows[idx_9mglj + 1]["name"]))
    else:
        _add("ctrl_first_failed_b6g98", "janus-batch-controller", "janus-batch-controller-b6g98")

    worker_failed_count = 0
    for job_name in ("janus-ingestion-core", "janus-intelligence-mart", "janus-private-pipeline"):
        rows = executions_map.get(job_name)
        if not isinstance(rows, list):
            continue
        for r in rows:
            if worker_failed_count >= 3:
                break
            created = str(r.get("createTime") or "")
            is_failed = r.get("failedCount", 0) > 0 or r.get("completed_state") == "CONDITION_FAILED"
            if is_failed and created >= "2026-12-25T00:00:00Z":
                _add(f"worker_failed_{r['name']}", job_name, str(r["name"]))
                worker_failed_count += 1

    for label, job_name, exe_name in targets:
        try:
            out[label] = {
                "job": job_name,
                "execution": exe_name,
                "lines": _read_execution_logs(job_name, exe_name),
            }
        except Exception as exc:
            out[label] = {
                "job": job_name,
                "execution": exe_name,
                "error": f"{type(exc).__name__}:{str(exc)[:180]}",
            }
    return out


_REPAIR_VM_SCRIPT = r"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

EXPECTED_HASHES = __EXPECTED_HASHES__
BUCKET = "gen-lang-client-0593591102-dev-private"
PREFIX = "pilot-ledger-backups/"
DAY = "2026-12-26"

out = {"reconcile_ok": False, "steps": {}}

def _run(cmd, *, input_data=None, timeout=120):
    return subprocess.run(cmd, input=input_data, capture_output=True, text=True, timeout=timeout, check=False)

def _psql(sql):
    p = _run(
        ["docker", "exec", "-i", "--user", "postgres", "janus-postgres",
         "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-d", "janus_control"],
        input_data=sql, timeout=60,
    )
    if p.returncode != 0:
        raise RuntimeError(f"psql_failed_rc_{p.returncode}:{p.stderr.strip()[:200]}")
    return p.stdout.strip()

def _get_token():
    req = Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    with urlopen(req, timeout=10) as resp:
        return json.load(resp)["access_token"]

def _stream_download(token, obj_rel, dest_path):
    name = PREFIX + obj_rel
    url = f"https://storage.googleapis.com/download/storage/v1/b/{quote(BUCKET, safe='')}/o/{quote(name, safe='')}?alt=media"
    req = Request(url, headers={"Authorization": "Bearer " + token}, method="GET")
    with urlopen(req, timeout=300) as resp, open(dest_path, "wb") as dst:
        shutil.copyfileobj(resp, dst, 1024 * 1024)

def _pg_restore_list(path):
    with open(path, "rb") as src:
        p = subprocess.run(
            ["docker", "exec", "-i", "--user", "postgres", "janus-postgres", "pg_restore", "--list"],
            stdin=src, capture_output=True, timeout=180, check=False,
        )
    return p.returncode == 0

workdir = None
try:
    tmp_du = _run(["bash", "-c", "du -sh /tmp/* 2>/dev/null | sort -rh | head -n 10"], timeout=30)
    out["steps"]["tmp_usage"] = tmp_du.stdout.strip()[:600]

    # Always read compaction occurrence read-only regardless of repair outcome.
    try:
        comp_row = _psql(
            "SELECT occurrence_id || '|' || COALESCE(scheduled_at::text,'') || '|' || "
            "COALESCE(updated_at::text,'') || '|' || COALESCE(state::text,'') "
            "FROM control.batch_occurrences WHERE occurrence_id='iceberg-compaction/2026-12-19/22'"
        )
        out["compaction_occurrence"] = comp_row[:1200] if comp_row else None
    except Exception as exc:
        out["compaction_occurrence_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

    actual_hashes = {}
    for fname in ("ledger-durability", "private_ledger_backup_retention.py"):
        fpath = Path("/var/lib/janus") / fname
        actual_hashes[fname] = hashlib.sha256(fpath.read_bytes()).hexdigest()
    out["steps"]["hashes"] = actual_hashes
    out["steps"]["hashes_match"] = (actual_hashes == EXPECTED_HASHES)
    if not out["steps"]["hashes_match"]:
        raise RuntimeError("installed_vm_script_hash_mismatch")

    tmp_root = Path("/var/lib/janus/tmp")
    tmp_root.mkdir(parents=True, exist_ok=True)
    os.chmod(tmp_root, 0o700)
    workdir = Path(tempfile.mkdtemp(prefix="verify-2026-12-26.", dir=str(tmp_root)))

    token = _get_token()

    # 1. Verify daily/2026-12-26.dump restore integrity
    daily_file = workdir / f"{DAY}.dump"
    _stream_download(token, f"daily/{DAY}.dump", daily_file)
    daily_size = daily_file.stat().st_size
    h = hashlib.sha256()
    with daily_file.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    daily_sha = h.hexdigest()
    rv = _run(["python3", "/var/lib/janus/ledger-restore-verify.py", str(daily_file)], timeout=600)
    if rv.returncode != 0:
        raise RuntimeError(f"restore_verify_rc_{rv.returncode}:{rv.stdout.strip()[:250]}")
    restore_receipt = json.loads(rv.stdout)
    checks = restore_receipt.get("checks") or {}
    bool_keys = (
        "owner_boundary_valid", "latest_versions_valid", "correction_links_valid",
        "watchlist_owner_valid", "profile_owner_valid", "broker_owner_valid",
        "cash_owner_anchor_valid", "notes_owner_valid",
    )
    restore_ok = (
        restore_receipt.get("restore") == "PASS"
        and all(checks.get(k) is True for k in bool_keys)
        and int(checks.get("owners") or 0) >= 1
        and int(checks.get("ledger_events") or 0) >= 1
    )
    out["steps"]["daily_verify"] = {
        "size_bytes": daily_size,
        "sha256": daily_sha,
        "restore": restore_receipt.get("restore"),
        "restore_ok": restore_ok,
        "owners": checks.get("owners"),
        "ledger_events": checks.get("ledger_events"),
    }
    daily_file.unlink(missing_ok=True)
    if not restore_ok:
        raise RuntimeError("daily_restore_integrity_failed")

    # 2. Validate weekly/2026-12-21.dump and monthly/2026-12.dump one at a time
    period_results = {}
    for rel in ("weekly/2026-12-21.dump", "monthly/2026-12.dump"):
        pfile = workdir / "period.dump"
        try:
            _stream_download(token, rel, pfile)
            psize = pfile.stat().st_size
            ok = psize >= 1024 and _pg_restore_list(pfile)
            period_results[rel] = {"size_bytes": psize, "pg_restore_list_ok": ok}
            if not ok:
                raise RuntimeError(f"period_archive_invalid:{rel}")
        finally:
            pfile.unlink(missing_ok=True)
    out["steps"]["period_verify"] = period_results

    # 3. Non-mutating dry pg_dump on /var/lib/janus/tmp
    dry_file = workdir / "dry-pgdump.dump"
    t0 = time.monotonic()
    with dry_file.open("wb") as out_f:
        dp = subprocess.run(
            ["docker", "exec", "--user", "postgres", "janus-postgres",
             "pg_dump", "--format=custom", "--compress=9", "--no-owner", "--no-acl", "--dbname=janus_control"],
            stdout=out_f, stderr=subprocess.PIPE, timeout=600, check=False,
        )
    elapsed = round(time.monotonic() - t0, 2)
    if dp.returncode != 0:
        raise RuntimeError(f"dry_pg_dump_rc_{dp.returncode}")
    dry_size = dry_file.stat().st_size
    dry_ok = dry_size >= 1024 and _pg_restore_list(dry_file)
    df_out = _run(["df", "-h", "/tmp", "/var"], timeout=15).stdout.strip()
    dry_file.unlink(missing_ok=True)
    out["steps"]["dry_pg_dump"] = {
        "size_bytes": dry_size,
        "elapsed_s": elapsed,
        "pg_restore_list_ok": dry_ok,
        "df": df_out,
    }
    if not dry_ok:
        raise RuntimeError("dry_pg_dump_list_invalid")

    # 4. Run retention dry-run then apply
    sys.path.insert(0, "/var/lib/janus")
    import private_ledger_backup_retention as retention
    req_data = json.loads(Path("/var/lib/janus/private-ledger-backup-retention-request.json").read_text())
    retention.OUT = Path("/var/lib/janus/private-ledger-backup-retention-receipt.json")
    os.environ["JANUS_BACKUP_RETENTION_SCHEDULED_APPLY"] = "true"
    dry_ret = retention.run(mode="dry-run", request=req_data, token=token)
    if dry_ret.get("status") != "DRY_RUN_PASS":
        raise RuntimeError(f"retention_dry_run_status:{dry_ret.get('status')}")
    apply_ret = retention.run(mode="apply", request=req_data, token=token)
    if apply_ret.get("status") != "APPLY_PASS":
        raise RuntimeError(f"retention_apply_status:{apply_ret.get('status')}")
    out["steps"]["retention"] = {
        "dry_run_status": dry_ret.get("status"),
        "apply_status": apply_ret.get("status"),
        "count_before": apply_ret.get("count_before"),
        "count_after": apply_ret.get("count_after"),
        "actual_deletes": apply_ret.get("actual_deletes"),
        "actual_deleted_bytes": apply_ret.get("actual_deleted_bytes"),
    }

    # 5. Reconcile ONLY 2026-12-26 after all verifications passed
    encoded_ret = json.dumps(apply_ret, sort_keys=True).replace("'", "''")
    req_upd = _psql(
        f"UPDATE control.ledger_backup_requests "
        f"SET status='succeeded', size_bytes={daily_size}, sha256='{daily_sha}', "
        f"error_code=NULL, completed_at=COALESCE(completed_at, now()), "
        f"retention_status='succeeded', retention_receipt='{encoded_ret}'::jsonb "
        f"WHERE backup_date='{DAY}' AND status='failed' "
        f"RETURNING backup_date::text || '|' || status || '|' || size_bytes::text || '|' || retention_status;"
    )
    occ_upd = _psql(
        f"UPDATE control.batch_occurrences "
        f"SET state=(state - 'reason') || '{{\"status\":\"running\",\"backup_status\":\"succeeded\"}}'::jsonb, "
        f"updated_at=now() "
        f"WHERE occurrence_id='ledger-backup/{DAY}/00' AND state->>'status'='failed' "
        f"RETURNING occurrence_id || '|' || (state->>'status');"
    )
    out["steps"]["reconcile_req"] = req_upd
    out["steps"]["reconcile_occ"] = occ_upd
    if not req_upd or not occ_upd:
        raise RuntimeError("reconcile_expected_one_row_each")
    out["reconcile_ok"] = True
except Exception as exc:
    out["error"] = f"{type(exc).__name__}:{str(exc)[:260]}"
finally:
    if workdir is not None:
        shutil.rmtree(workdir, ignore_errors=True)

print("OPS_REPAIR_VM=" + json.dumps(out, sort_keys=True, ensure_ascii=True, separators=(",", ":")), flush=True)
"""


def _run_vm_ssh_python(script: str, *, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
    remote_cmd = f"sudo python3 -c \"import base64; exec(base64.b64decode('{encoded}'))\""
    return subprocess.run(
        [
            "gcloud",
            "compute",
            "ssh",
            "janus-postgres-dev",
            f"--project={rollout.PROJECT}",
            "--zone=us-central1-a",
            "--tunnel-through-iap",
            "--quiet",
            f"--command={remote_cmd}",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _run_repair_and_verify_ledger_backup() -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    expected_hashes = {
        "ledger-durability": hashlib.sha256((repo_root / "scripts/gcp/ledger-durability-dev.sh").read_bytes()).hexdigest(),
        "private_ledger_backup_retention.py": hashlib.sha256((repo_root / "scripts/gcp/private_ledger_backup_retention.py").read_bytes()).hexdigest(),
    }
    vm_script = _REPAIR_VM_SCRIPT.replace("__EXPECTED_HASHES__", repr(expected_hashes))

    vm_out: dict[str, Any] = {}
    ctrl_out: dict[str, Any] = {}
    comp_out: dict[str, Any] = {}

    try:
        proc = _run_vm_ssh_python(vm_script, timeout=900)
        parsed = None
        for line in (proc.stdout or "").splitlines():
            if line.startswith("OPS_REPAIR_VM="):
                parsed = json.loads(line[len("OPS_REPAIR_VM="):])
                break
        if parsed is not None:
            vm_out = parsed
        else:
            vm_out = {
                "reconcile_ok": False,
                "exit_code": proc.returncode,
                "stdout": _redact_log_text(proc.stdout or "")[:500],
                "stderr": _redact_log_text(proc.stderr or "")[:500],
            }
    except Exception as exc:
        vm_out = {"reconcile_ok": False, "error": f"{type(exc).__name__}:{str(exc)[:220]}"}

    # Read-only compaction occurrence & logs check
    comp_row = vm_out.get("compaction_occurrence")
    comp_out["raw_row"] = comp_row
    if isinstance(comp_row, str) and "|" in comp_row:
        parts = comp_row.split("|", 3)
        if len(parts) == 4:
            try:
                state_obj = json.loads(parts[3])
                comp_out["state"] = state_obj
                ex_full = state_obj.get("execution")
                if isinstance(ex_full, str) and ex_full:
                    ex_name = ex_full.rsplit("/", 1)[-1]
                    comp_out["execution"] = ex_name
                    comp_out["logs"] = _read_execution_logs("janus-ingestion-core", ex_name, freshness="14d")
            except Exception as exc:
                comp_out["parse_or_log_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"

    # Trigger real un-overridden janus-batch-controller ONLY if VM repair passed
    if vm_out.get("reconcile_ok") is True:
        try:
            rollout.wait_for_terminal_executions(timeout=180)
            op = rollout.cloud(f"{rollout.ROOT}/jobs/janus-batch-controller:run", {}, "POST")
            op_name = op.get("name", "")
            if not op_name.startswith(rollout.ROOT + "/operations/"):
                raise RuntimeError("controller_operation_invalid")
            deadline = time.monotonic() + 420
            while not op.get("done") and time.monotonic() < deadline:
                time.sleep(5)
                op = rollout.cloud(op_name)
            if not op.get("done"):
                raise RuntimeError("controller_operation_timeout")
            ex = op.get("response") or {}
            exe_name = str(ex.get("name") or "").rsplit("/", 1)[-1]
            conditions = ex.get("conditions") or []
            comp_cond = next((c for c in conditions if c.get("type") == "Completed"), {})
            ctrl_out = {
                "execution": exe_name,
                "operation_error": op.get("error"),
                "succeededCount": int(ex.get("succeededCount") or 0),
                "failedCount": int(ex.get("failedCount") or 0),
                "cancelledCount": int(ex.get("cancelledCount") or 0),
                "completed_state": comp_cond.get("state"),
                "completed_message": _redact_log_text(str(comp_cond.get("message") or ""))[:200] or None,
                "logs": _read_execution_logs("janus-batch-controller", exe_name, freshness="1d") if exe_name else [],
            }
            # Read back final 2026-12-26 state from PostgreSQL
            rb_script = (
                "import json, subprocess\n"
                "def q(s):\n"
                "  p = subprocess.run(['docker','exec','-i','--user','postgres','janus-postgres',"
                "'psql','-X','-qAt','-v','ON_ERROR_STOP=1','-d','janus_control'],"
                "input=s,capture_output=True,text=True,timeout=30,check=False)\n"
                "  return p.stdout.strip() if p.returncode==0 else f'ERR:{p.returncode}'\n"
                "print('OPS_CTRL_RB=' + json.dumps({\n"
                "  'occurrence': q(\"SELECT occurrence_id || '|' || COALESCE(state->>'status','') || '|' || COALESCE(state->>'reason','') FROM control.batch_occurrences WHERE occurrence_id='ledger-backup/2026-12-26/00'\"),\n"
                "  'backup_req': q(\"SELECT backup_date::text || '|' || status || '|' || COALESCE(size_bytes::text,'') || '|' || retention_status || '|' || COALESCE(error_code,'') FROM control.ledger_backup_requests WHERE backup_date='2026-12-26'\"),\n"
                "}, ensure_ascii=True, separators=(',',':')))\n"
            )
            rb_proc = _run_vm_ssh_python(rb_script, timeout=60)
            for line in (rb_proc.stdout or "").splitlines():
                if line.startswith("OPS_CTRL_RB="):
                    ctrl_out["post_readback"] = json.loads(line[len("OPS_CTRL_RB="):])
                    break
        except Exception as exc:
            ctrl_out["error"] = f"{type(exc).__name__}:{str(exc)[:220]}"
    else:
        ctrl_out = {"skipped": True, "reason": "vm_repair_not_ok"}

    return {"vm": vm_out, "ctrl": ctrl_out, "comp": comp_out}


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage B1/B1.5/B2/D1/D1.5/D2 ops diagnostics and controlled checks.")
    parser.add_argument(
        "--mode",
        choices=(
            "full",
            "probe-tpex-etf",
            "jobs-baseline",
            "controlled-etf-sync",
            "probe-daily-failure",
            "probe-daily-details",
            "verify-daily-fix",
            "probe-stock-detail-v2",
            "probe-stage05",
            "populate-stock-detail-v2",
            "probe-ai-reports",
            "activate-and-verify-ai-reports",
            "activate-f2-f3",
            "diag-ceo-drift-and-f3",
            "probe-controller-errors",
            "probe-controller-errors-detail",
            "repair-and-verify-ledger-backup",
        ),
        default="full",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    if args.mode == "repair-and-verify-ledger-backup":
        result: dict[str, Any] = {"vm": {}, "ctrl": {}, "comp": {}}
        try:
            result = _run_repair_and_verify_ledger_backup()
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-controller-errors-detail":
        result: dict[str, Any] = {"db": {}, "vm_gcs": {}, "compaction": {}}
        try:
            try:
                result["db"] = _run_ephemeral_diag(
                    job_name="janus-ingestion-core",
                    script=CONTROLLER_DETAIL_DB_SCRIPT,
                    marker="OPS_CTRL_DETAIL_DB=",
                    timeout_seconds="120s",
                )
            except Exception as exc:
                result["db"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
            try:
                result["vm_gcs"] = _collect_vm_and_gcs_backup_diag()
            except Exception as exc:
                result["vm_gcs"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
            try:
                result["compaction"] = _collect_compaction_failure_logs(result["db"])
            except Exception as exc:
                result["compaction"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-controller-errors":
        result: dict[str, Any] = {"gcp": {}, "logs": {}, "db": {}}
        try:
            try:
                result["gcp"] = _collect_controller_errors_gcp()
            except Exception as exc:
                result["gcp"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
            try:
                result["logs"] = _collect_controller_error_logs(
                    result["gcp"].get("executions") if isinstance(result["gcp"], dict) else {}
                )
            except Exception as exc:
                result["logs"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
            try:
                result["db"] = _run_ephemeral_diag(
                    job_name="janus-ingestion-core",
                    script=CONTROLLER_ERRORS_DB_SCRIPT,
                    marker="OPS_CTRL_DB=",
                    timeout_seconds="120s",
                )
            except Exception as exc:
                result["db"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "diag-ceo-drift-and-f3":
        result: dict[str, Any] = {"activate_and_verify_ai_reports": {}}
        try:
            result["activate_and_verify_ai_reports"] = _diag_ceo_drift_and_f3()
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode in ("activate-and-verify-ai-reports", "activate-f2-f3"):
        result: dict[str, Any] = {"activate_and_verify_ai_reports": {}}
        try:
            result["activate_and_verify_ai_reports"] = _activate_and_verify_ai_reports(
                run_f1=(args.mode == "activate-and-verify-ai-reports")
            )
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-ai-reports":
        result: dict[str, Any] = {"probe_ai_reports": {}}
        try:
            try:
                result["probe_ai_reports"]["gcp"] = _collect_ai_gcp_metadata()
            except Exception as exc:
                result["probe_ai_reports"]["gcp"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
            try:
                result["probe_ai_reports"]["priv"] = _run_ephemeral_diag(
                    job_name="janus-private-pipeline",
                    script=AI_PROBE_PRIV_SCRIPT,
                    marker="OPS_AI_PRIV=",
                    timeout_seconds="120s",
                )
            except Exception as exc:
                result["probe_ai_reports"]["priv"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
            try:
                result["probe_ai_reports"]["mart"] = _run_ephemeral_diag(
                    job_name="janus-intelligence-mart",
                    script=AI_PROBE_MART_SCRIPT,
                    marker="OPS_AI_MART=",
                    timeout_seconds="120s",
                )
            except Exception as exc:
                result["probe_ai_reports"]["mart"] = {"error": f"{type(exc).__name__}:{str(exc)[:180]}"}
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "populate-stock-detail-v2":
        result: dict[str, Any] = {"populate_stock_detail_v2": {}}
        try:
            ing = _run_ephemeral_diag(
                job_name="janus-ingestion-core",
                script=POPULATE_SDV2_ING_SCRIPT,
                marker="OPS_S2_ING=",
                timeout_seconds="300s",
            )
            result["populate_stock_detail_v2"]["ing"] = ing
            mart = _run_ephemeral_diag(
                job_name="janus-intelligence-mart",
                script=POPULATE_SDV2_MART_SCRIPT,
                marker="OPS_S2_MART=",
                timeout_seconds="300s",
            )
            result["populate_stock_detail_v2"]["mart"] = mart
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-stage05":
        result: dict[str, Any] = {"probe_stage05": {}}
        try:
            result["probe_stage05"] = _run_ephemeral_multi_diag(
                job_name="janus-ingestion-core",
                script=STAGE05_PROBE_SCRIPT,
                markers={
                    "daily": "OPS_S05_DAILY=",
                    "conf": "OPS_S05_CONF=",
                    "cap": "OPS_S05_CAP=",
                },
                timeout_seconds="180s",
            )
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-stock-detail-v2":
        result: dict[str, Any] = {"probe_stock_detail_v2": {}}
        try:
            result["probe_stock_detail_v2"] = _run_ephemeral_multi_diag(
                job_name="janus-ingestion-core",
                script=STOCK_DETAIL_V2_PROBE_SCRIPT,
                markers={
                    "natural": "OPS_S0_NATURAL=",
                    "schemas": "OPS_S0_SCHEMAS=",
                    "capacity": "OPS_S0_CAPACITY=",
                },
                timeout_seconds="180s",
            )
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "verify-daily-fix":
        result: dict[str, Any] = {"job": {}, "verify_daily_fix": {}}
        try:
            result["job"] = _extract_job_metadata("janus-ingestion-core")
            result["verify_daily_fix"] = _run_ephemeral_multi_diag(
                job_name="janus-ingestion-core",
                script=VERIFY_DAILY_FIX_SCRIPT,
                markers={
                    "db": "OPS_VERIFY_DB=",
                    "supp": "OPS_VERIFY_SUPP=",
                },
                timeout_seconds="180s",
            )
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-daily-details":
        result: dict[str, Any] = {"recent_logs": {}, "probe_daily_details": {}}
        try:
            result["recent_logs"] = _collect_recent_ingestion_failure_logs()
            result["probe_daily_details"] = _run_ephemeral_multi_diag(
                job_name="janus-ingestion-core",
                script=DAILY_DETAILS_PROBE_SCRIPT,
                markers={
                    "cov": "OPS_D15_COV=",
                    "supp_diag": "OPS_D15_SUPP_DIAG=",
                },
                timeout_seconds="180s",
            )
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-daily-failure":
        result: dict[str, Any] = {"recent_logs": {}, "probe_daily_failure": {}}
        try:
            result["recent_logs"] = _collect_recent_ingestion_failure_logs()
            result["probe_daily_failure"] = _run_ephemeral_multi_diag(
                job_name="janus-ingestion-core",
                script=DAILY_FAILURE_PROBE_SCRIPT,
                markers={
                    "db": "OPS_DAILY_DB=",
                    "stock_supplement": "OPS_DAILY_SUPP=",
                    "adapter_probes": "OPS_DAILY_ADAPTERS=",
                },
                timeout_seconds="240s",
            )
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "probe-tpex-etf":
        result: dict[str, Any] = {"probe_tpex_etf": {}}
        try:
            result["probe_tpex_etf"] = _run_ephemeral_diag(
                job_name="janus-ingestion-core",
                script=TPEX_ETF_PROBE_SCRIPT,
                marker="OPS_PROBE_TPEX=",
                timeout_seconds="120s",
            )
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "jobs-baseline":
        result = {"jobs_baseline": {}}
        try:
            result["jobs_baseline"] = _collect_jobs_baseline()
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    if args.mode == "controlled-etf-sync":
        result = {"controlled_etf_sync": {}}
        try:
            result["controlled_etf_sync"] = _run_controlled_etf_sync()
        except Exception as exc:
            result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            raise
        finally:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return

    result = {
        "jobs": {},
        "recent_ingestion_executions": {},
        "l189_diag": {},
        "l39_diag": {},
    }
    try:
        result["jobs"] = {
            "janus-intelligence-mart": _extract_job_metadata("janus-intelligence-mart"),
            "janus-ingestion-core": _extract_job_metadata("janus-ingestion-core"),
        }
        result["recent_ingestion_executions"] = _collect_recent_ingestion_executions()
        result["l189_diag"] = _run_ephemeral_diag(
            job_name="janus-ingestion-core",
            script=INGESTION_DIAG_SCRIPT,
            marker="OPS_DIAG_L189=",
            timeout_seconds="180s",
        )
        result["l39_diag"] = _run_ephemeral_diag(
            job_name="janus-intelligence-mart",
            script=MART_DIAG_SCRIPT,
            marker="OPS_DIAG_L39=",
            timeout_seconds="120s",
        )
    except Exception as exc:
        result["fatal_error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
        raise
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
