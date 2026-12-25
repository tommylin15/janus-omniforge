"""離線單元測試：GeminiInsightCaller、intelligence-mart ai-insight-v2 批次與 082 Migration。"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from intelligence_mart.ai_insight_batch import run_ai_insight_v2_batch
from packages.ai_insight_engine import (
    DailyLLMBudget,
    GeminiCallResult,
    GeminiInsightCaller,
    get_llm_model_id,
    get_llm_thinking_level,
    resolve_gemini_api_key_from_env,
    synthesize_stock_insight,
)
from packages.ai_insight_contracts import (
    AIAnalysisInput,
    AnalysisMeta,
    DeterministicFact,
    DeterministicReview,
    ExternalEstimates,
)


class _FakeHTTPResponse(io.BytesIO):
    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _sample_input(symbol: str = "2330.TW") -> AIAnalysisInput:
    from datetime import date

    return AIAnalysisInput(
        meta=AnalysisMeta(
            canonical_symbol=symbol,
            company_name="台積電",
            market="TWSE",
            security_type="common_stock",
            as_of_date=date(2026, 11, 28),
            price_as_of_date=date(2026, 11, 28),
            session="post_market",
        ),
        deterministic_review=DeterministicReview(review_status="OK", triggered_rules=[]),
        deterministic_facts=[
            DeterministicFact(
                evidence_id="fact:price:2330:close:2026-11-28",
                category="price",
                metric="close_price",
                label="收盤價",
                value=1050.0,
                display_value="1,050.00 元",
                currency="TWD",
                source_name="TWSE/TPEx",
                as_of=date(2026, 11, 28),
                deep_link="janus://stock/price",
            )
        ],
        recent_events=[],
        external_estimates=ExternalEstimates(status="not_covered"),
        previous_insights=[],
    )


def test_gemini_insight_caller_extracts_text_and_usage_metadata() -> None:
    captured: dict[str, object] = {}

    def fake_opener(request, timeout=60):  # type: ignore[no-untyped-def]
        captured["url"] = request.full_url
        captured["api_key"] = request.headers.get("X-goog-api-key")
        captured["body"] = json.loads(request.data.decode("utf-8"))
        reply = {
            "candidates": [
                {"content": {"parts": [{"text": '{"summary_30s":{"headline":"t","one_liner":"o","key_change":"k"},"primary_insights":[],"secondary_insights":[]}'}]}}
            ],
            "usageMetadata": {
                "promptTokenCount": 321,
                "candidatesTokenCount": 89,
                "totalTokenCount": 410,
            },
        }
        return _FakeHTTPResponse(json.dumps(reply).encode("utf-8"))

    caller = GeminiInsightCaller(api_key="test-key", opener=fake_opener)
    result = caller("sys", "usr", "gemini-hydrogen")
    assert result.prompt_tokens == 321
    assert result.candidates_tokens == 89
    assert result.total_tokens == 410
    assert captured["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-hydrogen:generateContent"
    assert captured["api_key"] == "test-key"
    assert captured["body"]["generationConfig"]["responseMimeType"] == "application/json"


def test_synthesize_stock_insight_records_actual_gemini_tokens() -> None:
    draft_json = json.dumps(
        {
            "summary_30s": {
                "current_state": "台積電收盤 1,050.00 元。",
                "key_delta": "今日收盤價為 1,050.00 元。",
                "top_watch": "觀察下一個交易日量價表現。",
            },
            "primary_insights": [
                {
                    "previous_id": None,
                    "statement_type": "ai_synthesis",
                    "category": "price",
                    "state": "new",
                    "rank_reason": "price_volume_anomaly",
                    "headline": "收盤價維持 1,050.00 元",
                    "meaning": None,
                    "next_check": "觀察下一個交易日量價表現。",
                    "invalidation_condition": "若後續收盤跌破 1,050.00 元則重新檢視。",
                    "evidence_ids": ["fact:price:2330:close:2026-11-28"],
                }
            ],
        },
        ensure_ascii=False,
    )
    budget = DailyLLMBudget(max_calls=10, max_tokens=10_000)

    def fake_caller(_sys: str, _usr: str, _model: str) -> GeminiCallResult:
        return GeminiCallResult(text=draft_json, prompt_tokens=500, candidates_tokens=120, total_tokens=620)

    insight = synthesize_stock_insight(_sample_input(), llm_caller=fake_caller, budget=budget)
    assert insight.generation_meta.mode == "ai_synthesis"
    assert budget.used_calls == 1
    assert budget.used_prompt_tokens == 500
    assert budget.used_candidates_tokens == 120
    assert budget.used_tokens == 620


class _FakeCursor:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConnection:
    def __init__(self, *, existing_snapshot: dict | None = None) -> None:
        self.upserted: list[tuple[object, ...]] = []
        self.committed = False
        self._existing_snapshot = existing_snapshot

    def execute(self, sql: str, params=()):
        if "FROM control.ai_insight_v2_target_symbols()" in sql:
            return _FakeCursor([("2330", "TWSE", "台積電", "EQUITY")])
        if "FROM control.stock_serving_recent" in sql:
            dataset = params[0]
            if dataset == "ohlcv":
                return _FakeCursor(
                    [
                        ({"trade_date": "2026-11-28", "close": 1050.0},),
                        ({"trade_date": "2026-11-27", "close": 1040.0},),
                    ]
                )
            if dataset == "events":
                return _FakeCursor(
                    [
                        ({"event_type": "mops_notice", "title": "公告測試", "summary": "重訊摘要", "as_of_date": "2026-11-28"},),
                    ]
                )
            return _FakeCursor([])
        if "FROM control.stock_insight_v2_snapshots" in sql:
            return _FakeCursor([(self._existing_snapshot,)] if self._existing_snapshot else [])
        if "INSERT INTO control.stock_insight_v2_snapshots" in sql:
            self.upserted.append(params)
            return _FakeCursor([])
        return _FakeCursor([])

    def commit(self) -> None:
        self.committed = True


def test_ai_insight_v2_batch_writes_snapshots_without_leaking_private_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INSIGHT_V2_AS_OF_DATE", "2026-11-28")
    monkeypatch.delenv("INSIGHT_V2_SYMBOLS", raising=False)
    monkeypatch.delenv("GEMINI_KEY_BUNDLE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("JANUS_MART_POSTGRES_BUNDLE", raising=False)

    conn = _FakeConnection()
    receipt = run_ai_insight_v2_batch(connection=conn)

    assert receipt["status"] == "succeeded"
    assert receipt["symbols_processed"] == 1
    assert receipt["fallback_count"] == 1
    assert receipt["llm_calls"] == 0
    assert conn.committed is True
    assert len(conn.upserted) == 1
    assert conn.upserted[0][0] == "2330.TW"
    payload_str = str(conn.upserted[0][-1])
    assert "owner_id" not in payload_str
    assert "average_cost" not in payload_str

    # 第二日已有快照時，應正確組裝 PreviousInsight 且不因欄位名稱錯誤而失敗
    existing = json.loads(str(conn.upserted[0][-1]))
    monkeypatch.setenv("INSIGHT_V2_AS_OF_DATE", "2026-11-29")
    conn2 = _FakeConnection(existing_snapshot=existing)
    receipt2 = run_ai_insight_v2_batch(connection=conn2)
    assert receipt2["status"] == "succeeded"
    assert receipt2["symbols_processed"] == 1


def test_migration_082_files_and_allowlists_registered() -> None:
    root = Path(__file__).resolve().parents[1]
    sql_082 = (root / "infra/postgres/migrations/082_ai_insight_v2_mart_access.sql").read_text(encoding="utf-8")
    sql_down = (root / "infra/postgres/migrations/rollback/082_ai_insight_v2_mart_access_down.sql").read_text(encoding="utf-8")
    bootstrap = (root / "scripts/gcp/analysis_schema_bootstrap.py").read_text(encoding="utf-8")
    workflow = (root / ".github/workflows/serving-schema-migration-dev.yml").read_text(encoding="utf-8")

    assert "control.ai_insight_v2_target_symbols()" in sql_082
    assert "GRANT SELECT, INSERT, UPDATE ON control.stock_insight_v2_snapshots TO janus_mart_publication;" in sql_082
    assert "082_ai_insight_v2_mart_access" in sql_down
    assert "082_ai_insight_v2_mart_access" in bootstrap
    assert "082_ai_insight_v2_mart_access" in workflow


def test_resolve_gemini_key_priority_and_hydrogen_low_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_KEY_BUNDLE", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("JANUS_MART_POSTGRES_BUNDLE", raising=False)
    monkeypatch.delenv("JANUS_LLM_MODEL", raising=False)
    monkeypatch.delenv("JANUS_LLM_THINKING_LEVEL", raising=False)

    assert get_llm_model_id() == "gemini-4-hydrogen"
    assert get_llm_thinking_level() == "LOW"
    assert resolve_gemini_api_key_from_env() == ("", "none")

    monkeypatch.setenv("JANUS_MART_POSTGRES_BUNDLE", json.dumps({"gemini_api_key": "rt-key"}))
    assert resolve_gemini_api_key_from_env() == ("rt-key", "runtime_bundle")

    monkeypatch.setenv("GEMINI_API_KEY", "env-key")
    assert resolve_gemini_api_key_from_env() == ("env-key", "env_gemini_api_key")

    monkeypatch.setenv("GEMINI_KEY_BUNDLE", json.dumps({"GEMINI_API_KEY": "bundle-key"}))
    assert resolve_gemini_api_key_from_env() == ("bundle-key", "gemini_key_bundle")

    captured: dict[str, object] = {}

    def fake_opener(request, timeout=60):  # type: ignore[no-untyped-def]
        captured["url"] = request.full_url
        captured["api_key"] = request.headers.get("X-goog-api-key")
        captured["body"] = json.loads(request.data.decode("utf-8"))
        reply = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "internal reasoning ignored"},
                            {"text": '{"summary_30s":{"current_state":"a","key_delta":"b","top_watch":"c"},"primary_insights":[]}'},
                        ]
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 400,
                "candidatesTokenCount": 90,
                "thoughtsTokenCount": 45,
                "totalTokenCount": 535,
            },
        }
        return _FakeHTTPResponse(json.dumps(reply).encode("utf-8"))

    env_caller = GeminiInsightCaller.from_environment()
    env_caller.opener = fake_opener
    assert env_caller.key_source == "gemini_key_bundle"
    assert env_caller.thinking_level == "LOW"

    result = env_caller("sys", "usr", "gemini-4-hydrogen")
    assert captured["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-hydrogen:generateContent"
    assert captured["api_key"] == "bundle-key"
    gen_cfg = captured["body"]["generationConfig"]  # type: ignore[index]
    assert "temperature" not in gen_cfg
    assert gen_cfg["thinkingConfig"] == {"thinkingLevel": "LOW"}
    assert "internal reasoning ignored" not in result.text
    assert result.thoughts_tokens == 45
    assert result.total_tokens == 535


def test_migration_083_files_and_allowlists_registered() -> None:
    root = Path(__file__).resolve().parents[1]
    sql_083 = (root / "infra/postgres/migrations/083_ai_insight_v2_target_symbols_owner.sql").read_text(encoding="utf-8")
    sql_down = (root / "infra/postgres/migrations/rollback/083_ai_insight_v2_target_symbols_owner_down.sql").read_text(encoding="utf-8")
    bootstrap = (root / "scripts/gcp/analysis_schema_bootstrap.py").read_text(encoding="utf-8")
    workflow = (root / ".github/workflows/serving-schema-migration-dev.yml").read_text(encoding="utf-8")

    assert "-- PHASE: private-api" in sql_083
    assert "-- PHASE: control-finalize" in sql_083
    assert "-- PHASE: acceptance" in sql_083
    assert "SET ROLE janus_private_api;" in sql_083
    assert "pg_get_userbyid(proowner) = 'janus_private_api'" in sql_083
    assert "083_ai_insight_v2_target_symbols_owner" in sql_083
    assert "083_ai_insight_v2_target_symbols_owner" in sql_down
    assert "083_ai_insight_v2_target_symbols_owner" in bootstrap
    assert "083_ai_insight_v2_target_symbols_owner" in workflow


def test_ai_insight_v2_force_refresh_and_market_cycle_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    from intelligence_mart import ai_insight_batch, market_cycle

    monkeypatch.setenv("INSIGHT_V2_AS_OF_DATE", "2026-11-28")
    monkeypatch.setenv("INSIGHT_V2_FORCE_REFRESH", "true")
    monkeypatch.delenv("INSIGHT_V2_SYMBOLS", raising=False)
    monkeypatch.setenv("AI_SYNTHESIS_ENABLED", "true")

    conn = _FakeConnection()
    r1 = run_ai_insight_v2_batch(connection=conn)
    assert r1["force_refresh"] is True
    existing = json.loads(str(conn.upserted[0][-1]))

    # Even with identical facts_events_hash, force_refresh must call LLM again.
    called = {"count": 0}
    def fake_caller(_sys: str, _usr: str, _model: str) -> GeminiCallResult:
        called["count"] += 1
        return GeminiCallResult(
            text=json.dumps({
                "summary_30s": {
                    "current_state": "台積電收盤 1,050.00 元。",
                    "key_delta": "最新收盤維持 1,050.00 元。",
                    "top_watch": "持續觀察量價與公告。",
                },
                "primary_insights": [{
                    "previous_id": None,
                    "statement_type": "ai_synthesis",
                    "category": "price",
                    "state": "ongoing",
                    "rank_reason": "price_volume_anomaly",
                    "headline": "收盤價維持 1,050.00 元",
                    "meaning": None,
                    "next_check": "觀察下個交易日收盤價量。",
                    "invalidation_condition": "若後續收盤跌破 1,050.00 元則重新檢視。",
                    "evidence_ids": ["fact:price:2330:close:2026-11-28"],
                }],
            }, ensure_ascii=False),
            prompt_tokens=100,
            candidates_tokens=50,
            total_tokens=150,
        )

    existing["generation_meta"]["mode"] = "ai_synthesis"
    conn2 = _FakeConnection(existing_snapshot=existing)
    r2 = run_ai_insight_v2_batch(connection=conn2, llm_caller=fake_caller)
    assert called["count"] == 1
    assert r2["ai_synthesis_count"] == 1
    assert r2["cache_hit_count"] == 0

    # Default is disabled (on-demand AI assistant replaces scheduled batch LLM).
    monkeypatch.setenv("SCREENING_DATE", "2026-11-28")
    monkeypatch.setenv("MART_STOCK_DETAIL_PUB_ENABLED", "false")
    monkeypatch.delenv("MART_AI_INSIGHT_V2_ENABLED", raising=False)
    monkeypatch.delenv("INSIGHT_V2_AS_OF_DATE", raising=False)
    monkeypatch.setattr("intelligence_mart.market_screening.run_daily", lambda: {"screening_count": 1})
    monkeypatch.setattr("intelligence_mart.runtime.run_queued_analysis", lambda: {"claimed": False, "status": "idle"})
    mc_default_off = market_cycle.run()
    assert mc_default_off["status"] == "succeeded"
    assert mc_default_off["ai_insight_v2"] == {"status": "disabled"}
    assert mc_default_off["llm_api_tokens"] == 0

    # Non-blocking market_cycle hook records tokens honestly and survives exceptions when explicitly enabled.
    monkeypatch.setenv("MART_AI_INSIGHT_V2_ENABLED", "true")
    monkeypatch.setattr(ai_insight_batch, "run_ai_insight_v2_batch", lambda: {"status": "succeeded", "total_tokens": 150})
    mc_ok = market_cycle.run()
    assert mc_ok["status"] == "succeeded"
    assert mc_ok["llm_api_tokens"] == 150

    def boom():
        raise RuntimeError("transient")
    monkeypatch.setattr(ai_insight_batch, "run_ai_insight_v2_batch", boom)
    mc_fail = market_cycle.run()
    assert mc_fail["status"] == "succeeded"
    assert mc_fail["ai_insight_v2"]["status"] == "unavailable"
    assert mc_fail["llm_api_tokens"] == 0


def test_list_latest_insight_v2_matches_bare_and_canonical_symbols() -> None:
    from services.api.repository import PostgresWorkspaceRepository

    class FakeRepo(PostgresWorkspaceRepository):
        def __init__(self):
            pass

        def _connection(self):
            class Ctx:
                def __enter__(self_inner):
                    class Conn:
                        def execute(self_c, sql, params=()):
                            if "to_regclass" in sql:
                                return _FakeCursor([{"rel": "control.stock_insight_v2_snapshots"}])
                            self_c.last_params = params
                            assert "2330.TW" in params[0] and "2330.TWO" in params[0]
                            return _FakeCursor([
                                {"canonical_symbol": "2330.TW", "payload_json": {"schema_version": "insight.v2", "canonical_symbol": "2330.TW"}},
                                {"canonical_symbol": "6488.TWO", "payload_json": {"schema_version": "insight.v2", "canonical_symbol": "6488.TWO"}},
                            ])
                    return Conn()
                def __exit__(self_inner, *_args):
                    pass
            return Ctx()

    res = FakeRepo().list_latest_insight_v2(["2330", "6488"], "postmarket")
    assert res["2330"]["canonical_symbol"] == "2330.TW"
    assert res["2330.TW"]["canonical_symbol"] == "2330.TW"
    assert res["6488"]["canonical_symbol"] == "6488.TWO"


def test_batch_priority_sorting_escalation_cap_and_immaterial_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INSIGHT_V2_AS_OF_DATE", "2026-12-02")
    monkeypatch.delenv("INSIGHT_V2_SYMBOLS", raising=False)
    monkeypatch.delenv("INSIGHT_V2_FORCE_REFRESH", raising=False)
    monkeypatch.delenv("JANUS_LLM_TIERED_ROUTING", raising=False)
    monkeypatch.delenv("JANUS_LLM_MODEL", raising=False)
    monkeypatch.delenv("JANUS_LLM_STANDARD_MODEL", raising=False)
    monkeypatch.delenv("JANUS_LLM_ESCALATION_MODEL", raising=False)
    monkeypatch.delenv("MAX_DAILY_LLM_CALLS", raising=False)
    monkeypatch.delenv("MAX_DAILY_ESCALATION_CALLS", raising=False)
    monkeypatch.delenv("MAX_DAILY_TOKENS", raising=False)

    # 先產生 2330 前一日的 OK 快取
    prior_input = _sample_input("2330.TW")
    from datetime import date
    prior_input = prior_input.model_copy(
        update={
            "meta": prior_input.meta.model_copy(
                update={"as_of_date": date(2026, 12, 1), "price_as_of_date": date(2026, 12, 1)}
            )
        }
    )
    prior_snapshot = synthesize_stock_insight(
        prior_input,
        llm_caller=lambda *_a: GeminiCallResult(
            text=json.dumps({
                "summary_30s": {"current_state": "收盤 1,050.00 元", "key_delta": "無", "top_watch": "量價"},
                "primary_insights": [{
                    "previous_id": None,
                    "statement_type": "confirmed_fact",
                    "category": "price",
                    "state": "new",
                    "rank_reason": "price_volume_anomaly",
                    "headline": "收盤 1,050.00 元",
                    "meaning": None,
                    "next_check": "觀察量價",
                    "invalidation_condition": "跌破 1,050.00 元",
                    "evidence_ids": ["fact:price:2330:close:2026-11-28"],
                }],
            }, ensure_ascii=False),
            prompt_tokens=100,
            candidates_tokens=40,
            total_tokens=140,
        ),
    )

    class _MultiSymbolConn:
        def __init__(self, snapshots: dict[str, dict]) -> None:
            self.upserted: list[tuple[object, ...]] = []
            self.committed = False
            self._snapshots = snapshots

        def execute(self, sql: str, params=()):
            if "FROM control.ai_insight_v2_target_symbols()" in sql:
                # 故意讓 1101/2330 排在字母序前面，2882 (REVIEW) 排在最後
                return _FakeCursor([
                    ("1101", "TWSE", "台泥", "EQUITY"),
                    ("2330", "TWSE", "台積電", "EQUITY"),
                    ("2882", "TWSE", "國泰金", "EQUITY"),
                    ("2317", "TWSE", "鴻海", "EQUITY"),
                ])
            if "FROM control.stock_serving_recent" in sql:
                dataset, sym = params[0], params[1]
                if dataset == "ohlcv":
                    if sym == "2330":
                        return _FakeCursor([
                            ({"trade_date": "2026-12-02", "close": 100.5},),
                            ({"trade_date": "2026-12-01", "close": 100.0},),
                        ])
                    if sym == "1101":
                        return _FakeCursor([
                            ({"trade_date": "2026-12-02", "close": 102.5},),
                            ({"trade_date": "2026-12-01", "close": 100.0},),
                        ])
                    if sym == "2317":
                        return _FakeCursor([
                            ({"trade_date": "2026-12-02", "close": 106.0},),
                            ({"trade_date": "2026-12-01", "close": 100.0},),
                        ])
                    return _FakeCursor([
                        ({"trade_date": "2026-12-02", "close": 100.2},),
                        ({"trade_date": "2026-12-01", "close": 100.0},),
                    ])
                if dataset == "events" and sym == "2882":
                    return _FakeCursor([
                        ({"event_type": "mops_disposition", "title": "處置股票公告", "summary": "本公司經公告列為處置股票分盤交易。", "as_of_date": "2026-12-02"},),
                    ])
                return _FakeCursor([])
            if "FROM control.stock_insight_v2_snapshots" in sql:
                snap = self._snapshots.get(params[0])
                return _FakeCursor([(snap,)] if snap else [])
            if "INSERT INTO control.stock_insight_v2_snapshots" in sql:
                self.upserted.append(params)
                return _FakeCursor([])
            return _FakeCursor([])

        def commit(self) -> None:
            self.committed = True

    calls: list[str] = []

    def _caller(_sys: str, _usr: str, model: str) -> GeminiCallResult:
        calls.append(model)
        return GeminiCallResult(
            text=json.dumps({
                "summary_30s": {"current_state": "狀態正常", "key_delta": "當日變動", "top_watch": "量價"},
                "primary_insights": [],
            }, ensure_ascii=False),
            prompt_tokens=100,
            candidates_tokens=40,
            total_tokens=140,
        )

    conn = _MultiSymbolConn({"2330.TW": json.loads(prior_snapshot.model_dump_json())})
    receipt = run_ai_insight_v2_batch(connection=conn, llm_caller=_caller)

    assert receipt["max_daily_calls"] == 30
    assert receipt["max_daily_escalation_calls"] == 3
    assert receipt["max_daily_tokens"] == 120000
    assert receipt["tiered_routing_enabled"] is True
    assert receipt["standard_model_id"] == "gemini-3.5-flash-lite"
    assert receipt["escalation_model_id"] == "gemini-4-hydrogen"
    assert receipt["materiality_skip_enabled"] is True
    assert receipt["symbols_processed"] == 4
    # 2330 無顯著變化 (+0.5%, OK, 無新事件, 前日 AI OK 快取) 跳過 LLM
    assert receipt["immaterial_skip_count"] == 1
    assert receipt["cache_hit_count"] == 0
    # 排序：2882 (REVIEW) -> 2317 (+6.0% shock) -> 1101 (+2.5% OK) -> 2330 (+0.5% OK skipped)
    assert [r["symbol"] for r in receipt["results"]] == ["2882.TW", "2317.TW", "1101.TW", "2330.TW"]
    assert receipt["escalation_llm_calls"] == 2
    assert receipt["standard_llm_calls"] == 1
    assert calls == ["gemini-4-hydrogen", "gemini-4-hydrogen", "gemini-3.5-flash-lite"]
    assert receipt["results"][0]["model_id"] == "gemini-4-hydrogen"
    assert receipt["results"][1]["model_id"] == "gemini-4-hydrogen"
    assert receipt["results"][2]["model_id"] == "gemini-3.5-flash-lite"
    assert receipt["results"][3]["model_id"] == "gemini-3.5-flash-lite"
