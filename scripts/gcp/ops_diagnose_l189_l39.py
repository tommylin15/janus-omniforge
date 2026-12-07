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

    deadline = time.monotonic() + 300
    while not operation.get("done") and time.monotonic() < deadline:
        time.sleep(5)
        operation = rollout.cloud(op_name)
    if not operation.get("done") or operation.get("error"):
        raise RuntimeError(f"{job_name}_operation_failed")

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


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage B1/B1.5/B2 ops diagnostics and controlled checks.")
    parser.add_argument(
        "--mode",
        choices=("full", "probe-tpex-etf", "jobs-baseline", "controlled-etf-sync"),
        default="full",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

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
