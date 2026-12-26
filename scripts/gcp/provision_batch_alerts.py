"""Idempotent GCP Cloud Monitoring alert policy & log-based metric provisioner (Plan B).

Provisions ($0 GCP free tier):
1. Email Notification Channel -> tommylin15@gmail.com
2. Log-based Metric `janus_batch_job_errors` covering all 4 Dev Cloud Run Jobs
   (severity >= ERROR or silent zero-data alert_anomaly=true)
3. Cloud Monitoring Alert Policy notifying the Email channel when metric > 0
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PROJECT_ID = os.getenv("GCP_PROJECT_ID", "gen-lang-client-0593591102").strip()
ALERT_EMAIL = os.getenv("JANUS_ALERT_EMAIL", "tommylin15@gmail.com").strip()
METRIC_NAME = "janus_batch_job_errors"
CHANNEL_DISPLAY_NAME = f"Janus Batch Alerts Email ({ALERT_EMAIL})"
POLICY_DISPLAY_NAME = "Janus Dev Batch Jobs Error & Zero-Data Alert"
METRIC_FILTER = (
    'resource.type="cloud_run_job" '
    'AND resource.labels.job_name=("janus-ingestion-core" OR "janus-intelligence-mart" '
    'OR "janus-batch-controller" OR "janus-private-pipeline") '
    'AND (severity>=ERROR OR jsonPayload.alert_anomaly=true)'
)


def _access_token() -> str:
    return subprocess.check_output(["gcloud", "auth", "print-access-token"], text=True).strip()


def _mon_api(method: str, path: str, token: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"https://monitoring.googleapis.com/v3/projects/{PROJECT_ID}/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(req, timeout=20) as resp:
            raw = resp.read(2_000_000).decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except HTTPError as exc:
        body = exc.read(4096).decode("utf-8", errors="replace")
        raise RuntimeError(f"monitoring_api_{method}_{exc.code}: {body[:240]}") from exc


def ensure_email_channel(token: str) -> tuple[str, str]:
    existing = _mon_api("GET", "notificationChannels", token)
    for ch in existing.get("notificationChannels", []):
        if (
            ch.get("type") == "email"
            and (ch.get("labels") or {}).get("email_address", "").strip().lower() == ALERT_EMAIL.lower()
        ):
            return str(ch["name"]), "existing"
    created = _mon_api(
        "POST",
        "notificationChannels",
        token,
        {
            "type": "email",
            "displayName": CHANNEL_DISPLAY_NAME,
            "labels": {"email_address": ALERT_EMAIL},
            "enabled": True,
        },
    )
    return str(created["name"]), "created"


def ensure_log_metric() -> str:
    desc = subprocess.run(
        ["gcloud", "logging", "metrics", "describe", METRIC_NAME, f"--project={PROJECT_ID}", "--format=json"],
        capture_output=True,
        text=True,
    )
    if desc.returncode == 0:
        subprocess.run(
            [
                "gcloud", "logging", "metrics", "update", METRIC_NAME,
                f"--project={PROJECT_ID}",
                f"--log-filter={METRIC_FILTER}",
                "--description=Counts ERROR and silent zero-data anomaly logs across Janus Dev batch Cloud Run Jobs",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return "updated"
    subprocess.run(
        [
            "gcloud", "logging", "metrics", "create", METRIC_NAME,
            f"--project={PROJECT_ID}",
            f"--log-filter={METRIC_FILTER}",
            "--description=Counts ERROR and silent zero-data anomaly logs across Janus Dev batch Cloud Run Jobs",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return "created"


def ensure_alert_policy(token: str, channel_name: str) -> tuple[str, str]:
    existing = _mon_api("GET", "alertPolicies", token)
    policy_body: dict[str, Any] = {
        "displayName": POLICY_DISPLAY_NAME,
        "documentation": {
            "content": (
                "Janus Dev 盤後批次（ingestion-core / intelligence-mart / batch-controller / private-pipeline）"
                "偵測到執行錯誤（severity>=ERROR）或靜默 0 筆資料異常（alert_anomaly=true）。"
                "請查看 Cloud Run Jobs 執行紀錄或執行每日巡檢排查。"
            ),
            "mimeType": "text/markdown",
        },
        "combiner": "OR",
        "enabled": True,
        "notificationChannels": [channel_name],
        "alertStrategy": {
            "autoClose": "3600s",
        },
        "conditions": [
            {
                "displayName": "Janus batch jobs error or zero-data anomaly > 0",
                "conditionThreshold": {
                    "filter": f'resource.type="cloud_run_job" AND metric.type="logging.googleapis.com/user/{METRIC_NAME}"',
                    "comparison": "COMPARISON_GT",
                    "thresholdValue": 0.0,
                    "duration": "0s",
                    "aggregations": [
                        {
                            "alignmentPeriod": "300s",
                            "perSeriesAligner": "ALIGN_DELTA",
                            "crossSeriesReducer": "REDUCE_SUM",
                        }
                    ],
                    "trigger": {"count": 1},
                },
            }
        ],
    }

    for pol in existing.get("alertPolicies", []):
        if pol.get("displayName") == POLICY_DISPLAY_NAME:
            pol_name = str(pol["name"])
            policy_body["name"] = pol_name
            _mon_api("PATCH", pol_name.split(f"projects/{PROJECT_ID}/", 1)[-1], token, policy_body)
            return pol_name, "updated"

    created = _mon_api("POST", "alertPolicies", token, policy_body)
    return str(created["name"]), "created"


def main() -> int:
    token = _access_token()
    channel_name, ch_state = ensure_email_channel(token)
    metric_state = ensure_log_metric()
    policy_name, pol_state = ensure_alert_policy(token, channel_name)
    out = {
        "status": "PASS",
        "project": PROJECT_ID,
        "email": ALERT_EMAIL,
        "channel_name": channel_name,
        "channel_state": ch_state,
        "metric_name": METRIC_NAME,
        "metric_state": metric_state,
        "policy_name": policy_name,
        "policy_state": pol_state,
    }
    print(f"::notice title=provision-batch-alerts::{json.dumps(out, ensure_ascii=False, separators=(',', ':'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
