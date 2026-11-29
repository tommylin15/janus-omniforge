"""盤後 AI + 確定性個股洞察 v2 批次管線（寫入 control.stock_insight_v2_snapshots）。"""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import os
from typing import Any, Callable, Sequence
from zoneinfo import ZoneInfo

from packages.ai_insight_contracts import (
    AIAnalysisInput,
    AnalysisMeta,
    DeterministicFact,
    ExternalEstimates,
    PreviousInsight,
    RecentEvent,
    StockInsightV2,
)
from packages.ai_insight_engine import (
    DailyLLMBudget,
    GeminiCallResult,
    GeminiInsightCaller,
    get_llm_model_id,
    is_ai_synthesis_enabled,
    synthesize_stock_insight,
)
from packages.postgres_bundle import load_postgres_bundle
from packages.review_rules import evaluate_deterministic_review

TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def _parse_as_of_date(raw: str | None) -> date:
    cleaned = (raw or "").strip()
    if cleaned:
        return date.fromisoformat(cleaned)
    return datetime.now(TAIPEI_TZ).date()


def _map_security_type(symbol: str, instrument_kind: str | None) -> str:
    kind = (instrument_kind or "EQUITY").strip().upper()
    if kind in {"ETF", "BOND_ETF"}:
        return "etf"
    if kind == "REIT":
        return "reit"
    if kind == "KY":
        return "ky_stock"
    if symbol.startswith("28") or symbol.startswith("58"):
        return "financial"
    return "common_stock"


def _map_market(raw_market: str | None) -> str:
    cleaned = (raw_market or "TWSE").strip().upper()
    return "TPEx" if cleaned == "TPEX" else "TWSE"


def _canonical_symbol(symbol: str, market: str) -> str:
    clean = symbol.strip().upper()
    if "." in clean:
        return clean
    return f"{clean}.TWO" if market == "TPEx" else f"{clean}.TW"


def _safe_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _build_facts_and_events(
    *,
    symbol: str,
    as_of_date: date,
    ohlcv_rows: Sequence[dict[str, Any]],
    valuation_rows: Sequence[dict[str, Any]],
    event_rows: Sequence[dict[str, Any]],
) -> tuple[date, list[DeterministicFact], list[RecentEvent], list[dict[str, Any]], str]:
    facts: list[DeterministicFact] = []
    price_as_of = as_of_date
    source_status = "available"

    if ohlcv_rows:
        latest = ohlcv_rows[0]
        latest_date_raw = str(latest.get("trade_date") or "")[:10]
        if latest_date_raw:
            try:
                price_as_of = date.fromisoformat(latest_date_raw)
            except ValueError:
                pass
        close_val = _safe_float(latest.get("close") or latest.get("close_price") or latest.get("price"))
        if close_val is not None:
            facts.append(
                DeterministicFact(
                    evidence_id=f"fact:price:{symbol}:close:{price_as_of.isoformat()}",
                    category="price",
                    metric="close_price",
                    label="收盤價",
                    value=close_val,
                    display_value=f"{close_val:,.2f} 元",
                    currency="TWD",
                    source_name="TWSE/TPEx",
                    as_of=price_as_of,
                    deep_link="janus://stock/price",
                )
            )
        if len(ohlcv_rows) >= 2:
            prev_close = _safe_float(ohlcv_rows[1].get("close") or ohlcv_rows[1].get("close_price") or ohlcv_rows[1].get("price"))
            if close_val is not None and prev_close and prev_close > 0:
                ret_pct = (close_val - prev_close) / prev_close * 100.0
                facts.append(
                    DeterministicFact(
                        evidence_id=f"fact:price:{symbol}:day_ret:{price_as_of.isoformat()}",
                        category="price",
                        metric="day_return_pct",
                        label="單日漲跌幅",
                        value=round(ret_pct, 2),
                        display_value=f"{ret_pct:+.2f}%",
                        currency="N/A",
                        source_name="TWSE/TPEx",
                        as_of=price_as_of,
                        deep_link="janus://stock/price",
                    )
                )
    else:
        source_status = "partial"

    if valuation_rows:
        val = valuation_rows[0]
        val_date = price_as_of
        val_date_raw = str(val.get("trade_date") or val.get("as_of_date") or "")[:10]
        if val_date_raw:
            try:
                val_date = date.fromisoformat(val_date_raw)
            except ValueError:
                pass
        pe = _safe_float(val.get("pe") or val.get("pe_ratio"))
        if pe is not None:
            facts.append(
                DeterministicFact(
                    evidence_id=f"fact:val:{symbol}:pe:{val_date.isoformat()}",
                    category="valuation",
                    metric="pe_ratio",
                    label="本益比",
                    value=round(pe, 2),
                    display_value=f"{pe:.2f}x",
                    currency="N/A",
                    source_name="TWSE/TPEx",
                    as_of=val_date,
                    deep_link="janus://stock/valuation",
                )
            )
        pb = _safe_float(val.get("pb") or val.get("pb_ratio"))
        if pb is not None:
            facts.append(
                DeterministicFact(
                    evidence_id=f"fact:val:{symbol}:pb:{val_date.isoformat()}",
                    category="valuation",
                    metric="pb_ratio",
                    label="股價淨值比",
                    value=round(pb, 2),
                    display_value=f"{pb:.2f}x",
                    currency="N/A",
                    source_name="TWSE/TPEx",
                    as_of=val_date,
                    deep_link="janus://stock/valuation",
                )
            )

    recent_events: list[RecentEvent] = []
    review_events: list[dict[str, Any]] = []
    for idx, ev in enumerate(event_rows[:10]):
        title = str(ev.get("title") or ev.get("subject") or ev.get("event_type") or "市場公告").strip()
        summary = str(ev.get("summary") or ev.get("description") or title).strip()[:300]
        ev_date_raw = str(ev.get("as_of_date") or ev.get("published_at") or as_of_date.isoformat())[:10]
        try:
            ev_date = date.fromisoformat(ev_date_raw)
        except ValueError:
            ev_date = as_of_date
        ev_id = f"event:{symbol}:{idx}:{ev_date.isoformat()}"
        recent_events.append(
            RecentEvent(
                evidence_id=ev_id,
                event_type=str(ev.get("event_type") or "mops_notice"),
                title=title[:120],
                summary=summary,
                source_name=str(ev.get("source_name") or "MOPS"),
                as_of=ev_date,
                llm_input_allowed=True,
                deep_link="janus://stock/events",
            )
        )
        review_events.append({"evidence_id": ev_id, "title": title, "summary": summary})

    if not facts and not recent_events:
        source_status = "not_covered"

    return price_as_of, facts, recent_events, review_events, source_status


def _load_target_universe(connection: Any, explicit_symbols: Sequence[str], limit: int) -> list[dict[str, str]]:
    if explicit_symbols:
        rows = connection.execute(
            """SELECT sm.symbol, COALESCE(sm.market, 'TWSE') AS market,
                      COALESCE(sm.name, sm.symbol) AS stock_name,
                      COALESCE(ip.instrument_kind, 'EQUITY') AS instrument_kind
               FROM control.stock_master sm
               LEFT JOIN control.official_instrument_identity_provenance ip ON ip.symbol = sm.symbol
               WHERE sm.symbol = ANY(%s) AND sm.enabled
               ORDER BY sm.symbol""",
            (list(explicit_symbols),),
        ).fetchall()
    else:
        rows = connection.execute(
            """SELECT symbol, market, stock_name, instrument_kind
               FROM control.ai_insight_v2_target_symbols()
               LIMIT %s""",
            (limit,),
        ).fetchall()
    return [
        {
            "symbol": str(r[0]),
            "market": str(r[1]),
            "stock_name": str(r[2]),
            "instrument_kind": str(r[3]),
        }
        for r in rows
    ]


def _load_recent_rows(connection: Any, symbol: str, dataset_id: str, limit: int) -> list[dict[str, Any]]:
    rows = connection.execute(
        """SELECT payload_json
           FROM control.stock_serving_recent
           WHERE dataset_id = %s AND symbol = %s
           ORDER BY sort_at DESC
           LIMIT %s""",
        (dataset_id, symbol, limit),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for (payload,) in rows:
        if isinstance(payload, dict):
            result.append(payload)
    return result


def _load_latest_snapshot(connection: Any, canonical: str) -> StockInsightV2 | None:
    row = connection.execute(
        """SELECT payload_json
           FROM control.stock_insight_v2_snapshots
           WHERE canonical_symbol = %s
           ORDER BY as_of_date DESC, updated_at DESC
           LIMIT 1""",
        (canonical,),
    ).fetchone()
    if not row or not isinstance(row[0], dict):
        return None
    try:
        return StockInsightV2.model_validate(row[0])
    except Exception:
        return None


def _upsert_snapshot(connection: Any, insight: StockInsightV2, *, session: str) -> None:
    connection.execute(
        """INSERT INTO control.stock_insight_v2_snapshots (
               canonical_symbol, as_of_date, price_as_of_date, session,
               facts_events_hash, prompt_version, model_id, mode,
               review_status, source_status, payload_json
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
           ON CONFLICT (canonical_symbol, as_of_date, session)
           DO UPDATE SET
               price_as_of_date = EXCLUDED.price_as_of_date,
               facts_events_hash = EXCLUDED.facts_events_hash,
               prompt_version = EXCLUDED.prompt_version,
               model_id = EXCLUDED.model_id,
               mode = EXCLUDED.mode,
               review_status = EXCLUDED.review_status,
               source_status = EXCLUDED.source_status,
               payload_json = EXCLUDED.payload_json,
               updated_at = now()""",
        (
            insight.canonical_symbol,
            insight.as_of_date,
            insight.price_as_of_date,
            session,
            insight.generation_meta.facts_events_hash,
            insight.generation_meta.prompt_version,
            insight.generation_meta.model_id,
            insight.generation_meta.mode,
            insight.review_status,
            insight.generation_meta.source_status,
            insight.model_dump_json(),
        ),
    )


def run_ai_insight_v2_batch(
    *,
    connection: Any | None = None,
    llm_caller: Callable[[str, str, str], str | GeminiCallResult] | None = None,
) -> dict[str, Any]:
    """執行盤後個股洞察 v2 批次：讀取去識別母體 -> 合成/降級 -> 寫入 snapshots。"""
    as_of = _parse_as_of_date(os.getenv("INSIGHT_V2_AS_OF_DATE"))
    session = os.getenv("INSIGHT_V2_SESSION", "post_market").strip() or "post_market"
    max_symbols = max(1, min(200, int(os.getenv("INSIGHT_V2_MAX_SYMBOLS", "50"))))
    max_calls = max(1, int(os.getenv("MAX_DAILY_LLM_CALLS", "200")))
    max_tokens = max(1000, int(os.getenv("MAX_DAILY_TOKENS", "500000")))
    explicit_raw = os.getenv("INSIGHT_V2_SYMBOLS", "").strip()
    explicit_symbols = [s.strip().upper() for s in explicit_raw.split(",") if s.strip()]

    budget = DailyLLMBudget(max_calls=max_calls, max_tokens=max_tokens)
    caller = llm_caller
    gemini_configured = caller is not None
    if caller is None:
        env_caller = GeminiInsightCaller.from_environment()
        if env_caller.is_configured():
            caller = env_caller
            gemini_configured = True

    def _execute(conn: Any) -> dict[str, Any]:
        targets = _load_target_universe(conn, explicit_symbols, max_symbols)
        ai_count = 0
        cache_hit_count = 0
        fallback_count = 0
        results: list[dict[str, str]] = []

        for item in targets:
            symbol = item["symbol"]
            market = _map_market(item["market"])
            canonical = _canonical_symbol(symbol, market)
            security_type = _map_security_type(symbol, item["instrument_kind"])

            ohlcv_rows = _load_recent_rows(conn, symbol, "ohlcv", 2)
            val_rows = _load_recent_rows(conn, symbol, "valuation", 1)
            event_rows = _load_recent_rows(conn, symbol, "events", 10)

            price_as_of, facts, recent_events, review_events, source_status = _build_facts_and_events(
                symbol=symbol,
                as_of_date=as_of,
                ohlcv_rows=ohlcv_rows,
                valuation_rows=val_rows,
                event_rows=event_rows,
            )
            review = evaluate_deterministic_review(
                security_type=security_type,
                events=review_events,
            )
            cached = _load_latest_snapshot(conn, canonical)
            prev_refs = [
                PreviousInsight(
                    insight_id=ins.insight_id,
                    title=ins.title,
                    state=ins.state,
                    as_of_date=cached.as_of_date,
                )
                for ins in (cached.primary_insights[:3] if cached else [])
            ]

            input_data = AIAnalysisInput(
                meta=AnalysisMeta(
                    canonical_symbol=canonical,
                    company_name=item["stock_name"],
                    market=market,  # type: ignore[arg-type]
                    security_type=security_type,  # type: ignore[arg-type]
                    as_of_date=as_of,
                    price_as_of_date=price_as_of,
                    session=session,  # type: ignore[arg-type]
                ),
                deterministic_review=review,
                deterministic_facts=facts,
                recent_events=recent_events,
                external_estimates=ExternalEstimates(status="not_covered"),
                previous_insights=prev_refs,
            )

            calls_before = budget.used_calls
            insight = synthesize_stock_insight(
                input_data,
                cached_insight=cached,
                llm_caller=caller,
                budget=budget,
                source_status=source_status,
            )
            _upsert_snapshot(conn, insight, session=session)

            if budget.used_calls == calls_before and cached is not None and insight.generation_meta.mode == "ai_synthesis":
                cache_hit_count += 1
            elif insight.generation_meta.mode == "ai_synthesis":
                ai_count += 1
            else:
                fallback_count += 1

            results.append(
                {
                    "symbol": canonical,
                    "mode": insight.generation_meta.mode,
                    "review_status": insight.review_status,
                    "source_status": insight.generation_meta.source_status,
                }
            )

        conn.commit()
        return {
            "component": "intelligence-mart",
            "operation": "ai-insight-v2",
            "status": "succeeded",
            "as_of_date": as_of.isoformat(),
            "session": session,
            "model_id": get_llm_model_id(),
            "ai_synthesis_enabled": is_ai_synthesis_enabled(),
            "gemini_configured": gemini_configured,
            "symbols_processed": len(targets),
            "ai_synthesis_count": ai_count,
            "cache_hit_count": cache_hit_count,
            "fallback_count": fallback_count,
            "llm_calls": budget.used_calls,
            "prompt_tokens": budget.used_prompt_tokens,
            "candidates_tokens": budget.used_candidates_tokens,
            "total_tokens": budget.used_tokens,
            "results": results,
        }

    if connection is not None:
        return _execute(connection)

    import psycopg

    load_postgres_bundle(
        "JANUS_MART_POSTGRES_BUNDLE",
        {
            "host": ("SERVING_DB_HOST", "PGHOST"),
            "port": ("SERVING_DB_PORT", "PGPORT"),
            "name": ("SERVING_DB_NAME", "PGDATABASE"),
            "user": ("SERVING_DB_USER", "PGUSER"),
            "password": ("SERVING_DB_PASSWORD", "PGPASSWORD"),
        },
    )
    with psycopg.connect(
        host=os.environ["SERVING_DB_HOST"],
        port=int(os.environ.get("SERVING_DB_PORT", "5432")),
        dbname=os.environ["SERVING_DB_NAME"],
        user=os.environ["SERVING_DB_USER"],
        password=os.environ["SERVING_DB_PASSWORD"],
        sslmode=os.environ.get("PUBLICATION_DB_SSLMODE", "require"),
        connect_timeout=5,
    ) as conn:
        return _execute(conn)
