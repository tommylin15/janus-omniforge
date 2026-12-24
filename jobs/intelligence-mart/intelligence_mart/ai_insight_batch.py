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
    compute_facts_events_hash,
)
from packages.ai_insight_engine import (
    DailyLLMBudget,
    GeminiCallResult,
    GeminiInsightCaller,
    PROMPT_VERSION,
    _extract_abs_day_return_pct,
    get_llm_escalation_model_id,
    get_llm_model_id,
    get_llm_standard_model_id,
    get_llm_thinking_level,
    is_ai_synthesis_enabled,
    is_materiality_skip_enabled,
    is_tiered_routing_enabled,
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
    institutional_rows: Sequence[dict[str, Any]] = (),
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

    seen_inst: set[str] = set()
    for inst in institutional_rows:
        inv_type = str(inst.get("investor_type") or "").strip().lower()
        if inv_type not in {"foreign", "investment_trust"} or inv_type in seen_inst:
            continue
        net_shares = _safe_float(inst.get("net_shares"))
        if net_shares is None:
            continue
        seen_inst.add(inv_type)
        inst_date = price_as_of
        inst_date_raw = str(inst.get("trade_date") or inst.get("as_of_date") or "")[:10]
        if inst_date_raw:
            try:
                inst_date = date.fromisoformat(inst_date_raw)
            except ValueError:
                pass
        net_lots = net_shares / 1000.0
        inv_label = "外資買賣超" if inv_type == "foreign" else "投信買賣超"
        facts.append(
            DeterministicFact(
                evidence_id=f"fact:inst:{symbol}:{inv_type}:{inst_date.isoformat()}",
                category="institutional",
                metric=f"{inv_type}_net_lots",
                label=inv_label,
                value=round(net_lots, 1),
                display_value=f"{net_lots:+,.1f} 張",
                currency="N/A",
                source_name="TWSE/TPEx",
                as_of=inst_date,
                deep_link="janus://stock/chips",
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
        ev_published_at = datetime(ev_date.year, ev_date.month, ev_date.day, tzinfo=TAIPEI_TZ)
        ev_id = f"event:{symbol}:{idx}:{ev_date.isoformat()}"
        recent_events.append(
            RecentEvent(
                evidence_id=ev_id,
                event_type=str(ev.get("event_type") or "mops_notice"),
                title=title[:120],
                summary=summary,
                source_name=str(ev.get("source_name") or "MOPS"),
                published_at=ev_published_at,
                source_url=ev.get("source_url"),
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
                      'EQUITY' AS instrument_kind
               FROM control.stock_master sm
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
    """執行盤後個股洞察 v2 批次：讀取去識別母體 -> 分級排序/略過/合成/降級 -> 寫入 snapshots。"""
    as_of = _parse_as_of_date(os.getenv("INSIGHT_V2_AS_OF_DATE"))
    session = os.getenv("INSIGHT_V2_SESSION", "post_market").strip() or "post_market"
    max_symbols = max(1, min(200, int(os.getenv("INSIGHT_V2_MAX_SYMBOLS", "50"))))
    max_calls = max(1, int(os.getenv("MAX_DAILY_LLM_CALLS", "30")))
    max_escalation_calls = max(0, int(os.getenv("MAX_DAILY_ESCALATION_CALLS", "3")))
    max_tokens = max(1000, int(os.getenv("MAX_DAILY_TOKENS", "120000")))
    explicit_raw = os.getenv("INSIGHT_V2_SYMBOLS", "").strip()
    explicit_symbols = [s.strip().upper() for s in explicit_raw.split(",") if s.strip()]
    force_refresh = os.getenv("INSIGHT_V2_FORCE_REFRESH", "false").strip().lower() in {"1", "true", "yes", "on"}
    skip_immaterial = (not force_refresh) and (not explicit_symbols) and is_materiality_skip_enabled()

    budget = DailyLLMBudget(
        max_calls=max_calls,
        max_tokens=max_tokens,
        max_escalation_calls=max_escalation_calls,
    )
    caller = llm_caller
    gemini_configured = caller is not None
    if caller is None:
        env_caller = GeminiInsightCaller.from_environment()
        if env_caller.is_configured():
            caller = env_caller
            gemini_configured = True

    def _execute(conn: Any) -> dict[str, Any]:
        targets = _load_target_universe(conn, explicit_symbols, max_symbols)
        prepared: list[tuple[str, AIAnalysisInput, StockInsightV2 | None, str]] = []

        for item in targets:
            symbol = item["symbol"]
            market = _map_market(item["market"])
            canonical = _canonical_symbol(symbol, market)
            security_type = _map_security_type(symbol, item["instrument_kind"])

            ohlcv_rows = _load_recent_rows(conn, symbol, "ohlcv", 2)
            val_rows = _load_recent_rows(conn, symbol, "valuation", 1)
            event_rows = _load_recent_rows(conn, symbol, "events", 10)
            inst_rows = _load_recent_rows(conn, symbol, "institutional", 6)

            price_as_of, facts, recent_events, review_events, source_status = _build_facts_and_events(
                symbol=symbol,
                as_of_date=as_of,
                ohlcv_rows=ohlcv_rows,
                valuation_rows=val_rows,
                event_rows=event_rows,
                institutional_rows=inst_rows,
            )
            review = evaluate_deterministic_review(
                security_type=security_type,
                events=review_events,
            )
            cached = _load_latest_snapshot(conn, canonical)
            prev_refs = [
                PreviousInsight(
                    insight_id=ins.insight_id,
                    category=ins.category,
                    headline=ins.headline,
                    state=ins.state,
                    as_of=cached.as_of_date,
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
            prepared.append((canonical, input_data, cached, source_status))

        # 優先處理異常/大幅波動標的，確保有限的升級名額優先配給最需要深度分析的個股
        _severity_rank = {"REVIEW": 0, "WARN": 1, "OK": 2}
        prepared.sort(
            key=lambda entry: (
                _severity_rank.get(entry[1].deterministic_review.review_status, 2),
                -(_extract_abs_day_return_pct(entry[1]) or 0.0),
                entry[0],
            )
        )

        ai_count = 0
        cache_hit_count = 0
        immaterial_skip_count = 0
        fallback_count = 0
        results: list[dict[str, str]] = []

        for canonical, input_data, cached, source_status in prepared:
            calls_before = budget.used_calls
            err_before = len(budget.last_errors)
            target_hash = compute_facts_events_hash(input_data)
            exact_cache_match = (
                not force_refresh
                and cached is not None
                and cached.canonical_symbol == input_data.meta.canonical_symbol
                and cached.generation_meta.facts_events_hash == target_hash
                and cached.generation_meta.prompt_version == PROMPT_VERSION
            )

            insight = synthesize_stock_insight(
                input_data,
                cached_insight=None if force_refresh else cached,
                llm_caller=caller,
                budget=budget,
                source_status=source_status,
                skip_immaterial=skip_immaterial,
            )
            _upsert_snapshot(conn, insight, session=session)

            if budget.used_calls == calls_before and cached is not None and insight.generation_meta.mode == "ai_synthesis":
                if exact_cache_match:
                    cache_hit_count += 1
                else:
                    immaterial_skip_count += 1
            elif insight.generation_meta.mode == "ai_synthesis":
                ai_count += 1
            else:
                fallback_count += 1

            entry_result: dict[str, str] = {
                "symbol": canonical,
                "mode": insight.generation_meta.mode,
                "model_id": insight.generation_meta.model_id or "",
                "review_status": insight.review_status,
                "source_status": insight.generation_meta.source_status,
            }
            if len(budget.last_errors) > err_before:
                entry_result["error_reason"] = budget.last_errors[-1]
            results.append(entry_result)

        conn.commit()
        return {
            "component": "intelligence-mart",
            "operation": "ai-insight-v2",
            "status": "succeeded",
            "as_of_date": as_of.isoformat(),
            "session": session,
            "model_id": get_llm_model_id(),
            "tiered_routing_enabled": is_tiered_routing_enabled(),
            "standard_model_id": get_llm_standard_model_id(),
            "escalation_model_id": get_llm_escalation_model_id(),
            "materiality_skip_enabled": skip_immaterial,
            "thinking_level": get_llm_thinking_level(),
            "key_source": getattr(caller, "key_source", "injected" if llm_caller is not None else "none"),
            "ai_synthesis_enabled": is_ai_synthesis_enabled(),
            "force_refresh": force_refresh,
            "gemini_configured": gemini_configured,
            "max_daily_calls": max_calls,
            "max_daily_escalation_calls": max_escalation_calls,
            "max_daily_tokens": max_tokens,
            "symbols_processed": len(prepared),
            "ai_synthesis_count": ai_count,
            "cache_hit_count": cache_hit_count,
            "immaterial_skip_count": immaterial_skip_count,
            "fallback_count": fallback_count,
            "llm_calls": budget.used_calls,
            "standard_llm_calls": budget.used_standard_calls,
            "escalation_llm_calls": budget.used_escalation_calls,
            "prompt_tokens": budget.used_prompt_tokens,
            "candidates_tokens": budget.used_candidates_tokens,
            "thoughts_tokens": budget.used_thoughts_tokens,
            "total_tokens": budget.used_tokens,
            "error_reasons": budget.last_errors[:10],
            "results": results,
        }

    if connection is not None:
        return _execute(connection)

    import psycopg
    from .runtime import _settings

    load_postgres_bundle(
        "JANUS_MART_POSTGRES_BUNDLE",
        {
            "PUBLICATION_DB_PASSWORD": ("mart_publication_password", "publication_password"),
        },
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
        return _execute(conn)
