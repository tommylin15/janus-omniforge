"""Multi-channel non-blocking batch alert notifier (alert-bot-bundle.v1).

Reads credentials from JANUS_ALERT_BOT_BUNDLE_JSON or on-demand from GCP Secret Manager
(default secret: janus-alert-bot-bundle) using the GCE metadata OAuth token.
Supports:
- Telegram Bot API (telegram.enabled=true)
- LINE Messaging API (line.enabled=true, future-ready)

Strictly non-blocking: alert delivery failures never crash a batch job and never log tokens.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import os
import sys
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_PROJECT_ID = "gen-lang-client-0593591102"
DEFAULT_SECRET_NAME = "janus-alert-bot-bundle"
TAIPEI = timezone(timedelta(hours=8))


def _alerts_enabled() -> bool:
    raw = os.getenv("JANUS_BATCH_ALERTS_ENABLED", "").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True
    return bool(
        os.getenv("JANUS_ALERT_BOT_BUNDLE_JSON", "").strip()
        or os.getenv("CLOUD_RUN_JOB")
        or os.getenv("K_SERVICE")
    )


def _fetch_secret_bundle_from_gcp(
    *,
    project_id: str | None = None,
    secret_name: str | None = None,
    timeout_seconds: float = 5.0,
    opener=None,
) -> dict[str, Any] | None:
    actual_opener = urlopen if opener is None else opener
    proj = (project_id or os.getenv("GCP_PROJECT_ID") or DEFAULT_PROJECT_ID).strip()
    sec = (secret_name or os.getenv("JANUS_ALERT_BOT_BUNDLE_SECRET") or DEFAULT_SECRET_NAME).strip()
    if not proj or not sec:
        return None
    try:
        tok_req = Request(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
            headers={"Metadata-Flavor": "Google"},
        )
        with actual_opener(tok_req, timeout=2.5) as resp:
            tok_data = json.loads(resp.read(16384).decode("utf-8"))
        access_token = str(tok_data.get("access_token") or "").strip()
        if not access_token:
            return None
        sec_url = (
            f"https://secretmanager.googleapis.com/v1/projects/{proj}"
            f"/secrets/{sec}/versions/latest:access"
        )
        sec_req = Request(
            sec_url,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
        with actual_opener(sec_req, timeout=timeout_seconds) as resp:
            envelope = json.loads(resp.read(65536).decode("utf-8"))
        raw_b64 = str((envelope.get("payload") or {}).get("data") or "").strip()
        if not raw_b64:
            return None
        decoded = base64.b64decode(raw_b64).decode("utf-8")
        parsed = json.loads(decoded)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def load_alert_bot_bundle(*, opener=None) -> dict[str, Any] | None:
    """Load alert-bot-bundle.v1 from env JSON or GCP Secret Manager."""
    inline = os.getenv("JANUS_ALERT_BOT_BUNDLE_JSON", "").strip()
    if inline:
        try:
            parsed = json.loads(inline)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return _fetch_secret_bundle_from_gcp(opener=opener)


def _send_telegram(cfg: dict[str, Any], text: str, *, timeout_seconds: float, opener) -> None:
    token = str(cfg.get("bot_token") or "").strip()
    chat_id = str(cfg.get("chat_id") or "").strip()
    if not token or not chat_id:
        raise ValueError("missing_telegram_config")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urlencode({"chat_id": chat_id, "text": text[:3900]}).encode("utf-8")
    req = Request(url, data=data, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"})
    with opener(req, timeout=timeout_seconds) as resp:
        body = json.loads(resp.read(65536).decode("utf-8"))
    if not isinstance(body, dict) or not body.get("ok"):
        raise RuntimeError("telegram_api_rejected")


def _send_line(cfg: dict[str, Any], text: str, *, timeout_seconds: float, opener) -> None:
    token = str(cfg.get("channel_access_token") or "").strip()
    to = str(cfg.get("to") or "").strip()
    if not token or not to:
        raise ValueError("missing_line_config")
    url = "https://api.line.me/v2/bot/message/push"
    payload = json.dumps({"to": to, "messages": [{"type": "text", "text": text[:4500]}]}).encode("utf-8")
    req = Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with opener(req, timeout=timeout_seconds) as resp:
        if getattr(resp, "status", 200) >= 400:
            raise RuntimeError(f"line_api_http_{getattr(resp, 'status', 500)}")


def send_alert(
    title: str,
    lines: list[str],
    *,
    severity: str = "ERROR",
    bundle: dict[str, Any] | None = None,
    timeout_seconds: float = 8.0,
    opener=None,
) -> dict[str, Any]:
    """Send a structured alert message to all enabled channels in alert-bot-bundle.v1."""
    actual_opener = urlopen if opener is None else opener
    loaded = bundle if isinstance(bundle, dict) else load_alert_bot_bundle(opener=actual_opener)
    if not isinstance(loaded, dict):
        return {"sent": [], "skipped": True, "reason": "bundle_unavailable"}

    ts = datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M CST")
    icon = "🚨" if severity.upper() == "ERROR" else "⚠️"
    body_lines = [f"{icon} [Janus {severity.upper()}] {title}", f"時間：{ts}"]
    body_lines.extend(str(line) for line in lines if str(line).strip())
    message = "\n".join(body_lines)

    sent: list[str] = []
    errors: list[str] = []

    tg = loaded.get("telegram")
    if isinstance(tg, dict) and tg.get("enabled") is True:
        try:
            _send_telegram(tg, message, timeout_seconds=timeout_seconds, opener=actual_opener)
            sent.append("telegram")
        except Exception as exc:
            errors.append(f"telegram:{type(exc).__name__}")

    line_cfg = loaded.get("line")
    if isinstance(line_cfg, dict) and line_cfg.get("enabled") is True:
        try:
            _send_line(line_cfg, message, timeout_seconds=timeout_seconds, opener=actual_opener)
            sent.append("line")
        except Exception as exc:
            errors.append(f"line:{type(exc).__name__}")

    return {"sent": sent, "errors": errors, "skipped": False}


def detect_batch_anomalies(component: str, operation: str, result: Any) -> list[str]:
    """Detect silent zero-data or degraded batch outputs that did not raise an exception."""
    if not isinstance(result, dict):
        return []
    anomalies: list[str] = []
    status = str(result.get("status") or "").strip().lower()
    if status in {"failed", "error", "retrying"}:
        anomalies.append(f"status={status}")
    if result.get("etf_profile_error"):
        anomalies.append(f"etf_profile_error={str(result['etf_profile_error'])[:120]}")

    op = (operation or str(result.get("operation") or "")).strip().lower()
    if op == "stock-detail-pub":
        if result.get("rows_upserted") == 0:
            anomalies.append("rows_upserted=0")
        if result.get("etf_profiles_loaded") == 0:
            anomalies.append("etf_profiles_loaded=0")
    elif op == "stock-detail-v2-sync":
        steps = result.get("steps")
        if isinstance(steps, dict):
            for step_name in ("profiles", "ratios", "tdcc"):
                st = steps.get(step_name)
                if isinstance(st, dict) and st.get("upserted") == 0:
                    anomalies.append(f"{step_name}.upserted=0")
    return anomalies


def notify_batch_failure(
    component: str,
    operation: str,
    error: BaseException,
    *,
    extra_lines: list[str] | None = None,
) -> None:
    """Emit structured log + non-blocking bot alert on batch exception."""
    if not _alerts_enabled():
        return
    try:
        err_code = type(error).__name__
        err_msg = str(error)[:240]
        lines = [
            f"元件：{component}",
            f"作業：{operation or 'default'}",
            f"錯誤：{err_code}: {err_msg}",
        ]
        if extra_lines:
            lines.extend(extra_lines)
        send_alert(f"批次執行失敗 ({component})", lines, severity="ERROR")
    except Exception:
        pass


def notify_batch_anomalies(component: str, operation: str, result: Any) -> list[str]:
    """Check for silent zero-data anomalies; log structured ERROR + send bot warning if found."""
    anomalies = detect_batch_anomalies(component, operation, result)
    if not anomalies:
        return []
    print(
        json.dumps(
            {
                "severity": "ERROR",
                "alert_anomaly": True,
                "component": component,
                "operation": operation or str((result or {}).get("operation") or ""),
                "anomalies": anomalies,
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        file=sys.stderr,
    )
    if _alerts_enabled():
        try:
            lines = [
                f"元件：{component}",
                f"作業：{operation or str((result or {}).get('operation') or 'default')}",
                "異常項目：" + "、".join(anomalies),
            ]
            send_alert(f"批次資料異常／0 筆警示 ({component})", lines, severity="WARNING")
        except Exception:
            pass
    return anomalies
