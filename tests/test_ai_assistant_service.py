"""Tests for the on-demand AI stock assistant service and /api/v1/me/ai-assistant/ask."""
from __future__ import annotations

import json
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from packages.ai_assistant_service import (
    AssistantReplyCache,
    DailyUserQuota,
    QuotaExceededError,
    ask_stock_assistant,
    validate_assistant_reply,
)
from packages.web_api.core import CoreQueryService
from services.api.app import create_app
from services.api.auth import AuthenticatedUser


def _sample_overview() -> dict:
    return {
        "schema_version": "stock-overview.v1",
        "symbol": "3037",
        "header": {
            "symbol": "3037",
            "stock_name": "欣興",
            "close": "561.0",
            "previous_close": "532.0",
            "change": "29.0",
            "change_percent": "0.0545",
            "trade_date": "2026-12-24",
        },
        "detail_v2": {
            "company_profile": {"market": "TWSE", "industry_name": "電子上游-ABF", "listing_date": "1998-05-01"},
            "financial_ratios_v1": {"latest": {"roa_annualized_pct": 4.45, "core_business_ratio_pct": 53.42}},
            "investor_conferences_v1": {"events": [{"conference_date": "2026-12-10", "subject": "Q4 法說會"}]},
        },
        "price_day": {
            "bars": [
                {"date": "2026-12-23", "close": 532, "volume_shares": 25000000},
                {"date": "2026-12-24", "close": 561, "volume_shares": 31229000, "ma20": 661, "ma60": 858, "ma240": 769},
            ]
        },
        "dividends_v1": {
            "fill_rate_5y_pct": 100.0,
            "avg_fill_days_5y": 1.0,
            "consecutive_dividend_years": 26,
            "latest_annual_cash_dividend": 1.98,
        },
        "safety_v1": {
            "grade": "一般",
            "passed_count": 4,
            "total_count": 7,
            "checks": [
                {"rule_id": "consecutive_div_5y", "label": "連續配息 > 5年", "display_value": "連續配息 26 年", "status": "pass"},
                {"rule_id": "roa_gt_5", "label": "ROA > 5%", "display_value": "4.45%", "status": "fail"},
            ],
        },
    }


def test_all_four_skills_and_preset_cache_hit() -> None:
    calls = {"count": 0}

    def fake_llm(sys_p: str, usr_p: str, model: str) -> tuple[str, int]:
        calls["count"] += 1
        assert "<INPUT_DATA>" in usr_p
        return f"依據輸入數據，欣興收盤 561.0 元（第 {calls['count']} 次生成）。", 120

    cache = AssistantReplyCache()
    quota = DailyUserQuota(limit=5)
    overview = _sample_overview()

    for skill in ("change", "technical", "safety", "bull_bear"):
        res = ask_stock_assistant(
            user_id="user-1", overview=overview, skill=skill, llm_caller=fake_llm, cache=cache, quota=quota
        )
        assert res["mode"] == "ai_assistant"
        assert res["skill"] == skill
        assert res["tokens"] == 120

    assert calls["count"] == 4
    assert quota.remaining("user-1") == 1

    # Second call to preset skill MUST hit cache with 0 tokens and 0 quota spent.
    hit = ask_stock_assistant(
        user_id="user-2", overview=overview, skill="change", llm_caller=fake_llm, cache=cache, quota=quota
    )
    assert hit["mode"] == "cache_hit"
    assert hit["tokens"] == 0
    assert calls["count"] == 4
    assert quota.remaining("user-2") == 5


def test_guardrail_blocks_directive_but_allows_neutral_news() -> None:
    ok_neutral, reason_neutral = validate_assistant_reply("公告顯示大股東申報賣出持股，屬中性資訊。")
    assert ok_neutral is True
    assert reason_neutral is None

    ok_bad, reason_bad = validate_assistant_reply("基本面轉強，建議買進並看目標價必達。")
    assert ok_bad is False
    assert reason_bad is not None and reason_bad.startswith("forbidden_directive:")

    def bad_llm(_s: str, _u: str, _m: str) -> tuple[str, int]:
        return "短期拉回建議買進，保證獲利。", 80

    res = ask_stock_assistant(
        user_id="u1", overview=_sample_overview(), skill="change", llm_caller=bad_llm
    )
    assert res["mode"] == "deterministic_fallback"
    assert "建議買進" not in res["answer"]


def test_missing_api_key_uses_deterministic_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_KEY_BUNDLE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("JANUS_MART_POSTGRES_BUNDLE", raising=False)

    res = ask_stock_assistant(user_id="u1", overview=_sample_overview(), skill="safety")
    assert res["mode"] == "deterministic_fallback"
    assert "4/7" in res["answer"]
    assert res["tokens"] == 0


def test_quota_exceeded_raises() -> None:
    quota = DailyUserQuota(limit=1)

    def ok_llm(_s: str, _u: str, _m: str) -> tuple[str, int]:
        return "收盤 561.0 元，屬盤面波動。", 50

    ask_stock_assistant(user_id="u-q", overview=_sample_overview(), skill="custom", question="Q1", llm_caller=ok_llm, quota=quota)
    with pytest.raises(QuotaExceededError):
        ask_stock_assistant(user_id="u-q", overview=_sample_overview(), skill="custom", question="Q2", llm_caller=ok_llm, quota=quota)


def test_api_ai_assistant_ask_json_and_sse(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_KEY_BUNDLE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("JANUS_MART_POSTGRES_BUNDLE", raising=False)

    repo = MagicMock()
    repo.resolve_user.return_value = uuid4()
    repo.stock_identities.return_value = {
        "3037": {"symbol": "3037", "name": "欣興", "enabled": True, "instrument_kind": "COMMON_STOCK"}
    }
    repo.stock_dividends.return_value = {"next_dividend": None, "previous_dividend": None, "history": []}

    claims = {
        "iss": "https://accounts.google.com",
        "aud": "user-client",
        "sub": "sub-owner",
        "email": "owner@example.com",
        "email_verified": True,
        "exp": 1_900_000_000,
    }
    query_core = CoreQueryService(lambda *_: [], serving_series=lambda *_: [], serving_stock_detail_v2=lambda _: None)
    public = MagicMock()
    public.require_enabled_symbol.return_value = "3037"

    app = create_app(
        repo,
        object(),
        lambda _token, _aud: claims,
        audience="user-client",
        public=public,
        query_core=query_core,
    )
    client = TestClient(app)
    headers = {"Authorization": "Bearer test-token"}

    r_json = client.post(
        "/api/v1/me/ai-assistant/ask",
        json={"symbol": "3037", "skill": "safety", "stream": False},
        headers=headers,
    )
    assert r_json.status_code == 200
    body = r_json.json()
    assert body["schema_version"] == "ai-assistant-reply.v1"
    assert body["symbol"] == "3037"
    assert body["skill"] == "safety"

    r_sse = client.post(
        "/api/v1/me/ai-assistant/ask",
        json={"symbol": "3037", "skill": "change", "stream": True},
        headers=headers,
    )
    assert r_sse.status_code == 200
    assert "text/event-stream" in r_sse.headers["content-type"]
    events = [
        json.loads(line[len("data: "):])
        for line in r_sse.text.splitlines()
        if line.startswith("data: ")
    ]
    assert any(ev["type"] == "chunk" for ev in events)
    assert events[-1]["type"] == "done"
    assert events[-1]["payload"]["symbol"] == "3037"
