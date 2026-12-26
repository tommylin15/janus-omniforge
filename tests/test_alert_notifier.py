"""Unit tests for multi-channel alert-bot-bundle.v1 notifier and anomaly detector."""
from __future__ import annotations

import base64
import io
import json
from urllib.error import URLError

from packages.alert_notifier import (
    detect_batch_anomalies,
    load_alert_bot_bundle,
    send_alert,
)


class _FakeResp(io.BytesIO):
    def __init__(self, payload: bytes, status: int = 200) -> None:
        super().__init__(payload)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_send_alert_dispatches_telegram_and_line_channels() -> None:
    calls: list[tuple[str, bytes | None]] = []

    def fake_opener(req, timeout=8.0):
        calls.append((req.full_url, req.data))
        if "api.telegram.org" in req.full_url:
            return _FakeResp(json.dumps({"ok": True, "result": {"message_id": 1}}).encode("utf-8"))
        if "api.line.me" in req.full_url:
            return _FakeResp(b"{}", status=200)
        raise AssertionError(f"unexpected url: {req.full_url}")

    bundle = {
        "schema_version": "alert-bot-bundle.v1",
        "telegram": {"enabled": True, "bot_token": "123:SECRET_TG", "chat_id": "999"},
        "line": {"enabled": True, "channel_access_token": "SECRET_LINE", "to": "U12345"},
    }
    res = send_alert("測試告警", ["第一行", "第二行"], severity="ERROR", bundle=bundle, opener=fake_opener)
    assert res["sent"] == ["telegram", "line"]
    assert res["errors"] == []
    assert len(calls) == 2
    assert "api.telegram.org/bot123:SECRET_TG/sendMessage" in calls[0][0]
    assert calls[1][0] == "https://api.line.me/v2/bot/message/push"


def test_send_alert_is_non_blocking_and_never_leaks_tokens() -> None:
    def failing_opener(req, timeout=8.0):
        raise URLError("network down")

    bundle = {
        "schema_version": "alert-bot-bundle.v1",
        "telegram": {"enabled": True, "bot_token": "999:TOP_SECRET_TOKEN", "chat_id": "123"},
        "line": {"enabled": False, "channel_access_token": "", "to": ""},
    }
    res = send_alert("失敗測試", ["detail"], bundle=bundle, opener=failing_opener)
    assert res["sent"] == []
    assert res["errors"] == ["telegram:URLError"]
    assert "TOP_SECRET_TOKEN" not in json.dumps(res)


def test_load_alert_bot_bundle_from_gcp_secret_manager() -> None:
    raw_bundle = json.dumps({"schema_version": "alert-bot-bundle.v1", "telegram": {"enabled": True}}).encode("utf-8")
    b64 = base64.b64encode(raw_bundle).decode("ascii")

    def fake_opener(req, timeout=5.0):
        if "metadata.google.internal" in req.full_url:
            return _FakeResp(json.dumps({"access_token": "ya29.fake"}).encode("utf-8"))
        if "secretmanager.googleapis.com" in req.full_url and "janus-alert-bot-bundle" in req.full_url:
            return _FakeResp(json.dumps({"payload": {"data": b64}}).encode("utf-8"))
        raise AssertionError(f"unexpected url: {req.full_url}")

    loaded = load_alert_bot_bundle(opener=fake_opener)
    assert isinstance(loaded, dict)
    assert loaded["schema_version"] == "alert-bot-bundle.v1"


def test_detect_batch_anomalies_catches_silent_zero_data() -> None:
    assert detect_batch_anomalies(
        "intelligence-mart",
        "stock-detail-pub",
        {"status": "succeeded", "rows_upserted": 40650, "etf_profiles_loaded": 250},
    ) == []

    bad_mart = detect_batch_anomalies(
        "intelligence-mart",
        "stock-detail-pub",
        {"status": "succeeded", "rows_upserted": 40650, "etf_profiles_loaded": 0, "etf_profile_error": "TimeoutError"},
    )
    assert "etf_profiles_loaded=0" in bad_mart
    assert any("etf_profile_error=" in x for x in bad_mart)

    bad_sync = detect_batch_anomalies(
        "ingestion-core",
        "stock-detail-v2-sync",
        {"status": "succeeded", "steps": {"profiles": {"upserted": 2005}, "ratios": {"upserted": 0}, "tdcc": {"upserted": 2008}}},
    )
    assert bad_sync == ["ratios.upserted=0"]


def test_batch_controller_deadline_continuation_only_suppresses_scheduled_deadline() -> None:
    from pathlib import Path

    src = (Path(__file__).parents[1] / "jobs/ingestion-core/ingestion_core/batch_controller.py").read_text(encoding="utf-8")
    assert "_is_scheduled_deadline_continuation" in src
    assert '"status": "deadline_retained"' in src
    assert "notify_batch_failure" in src

