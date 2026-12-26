"""Deterministic stock safety assessment (7 checks) and 5-year dividend fill summary.

Pure computation module: no network calls, no LLM calls, no synthetic placeholders.
Missing official data is honestly surfaced as ``insufficient_data`` / ``None``.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

_TAIPEI = ZoneInfo("Asia/Taipei")
_TWO_DP = Decimal("0.01")


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError, TypeError):
        return None
    return dec if dec.is_finite() else None


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _q2(value: Decimal | None) -> float | None:
    if value is None or not value.is_finite():
        return None
    return float(value.quantize(_TWO_DP, rounding=ROUND_HALF_UP))


def _normalize_bars(daily_bars: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    if not daily_bars:
        return normalized
    for raw in daily_bars:
        if not isinstance(raw, Mapping):
            continue
        bar_date = _to_date(raw.get("date") or raw.get("trade_date"))
        close = _to_decimal(raw.get("close"))
        high = _to_decimal(raw.get("high"))
        if bar_date is None or close is None:
            continue
        normalized.append({
            "date": bar_date,
            "close": close,
            "high": high if high is not None else close,
        })
    normalized.sort(key=lambda item: item["date"])
    return normalized


def _consecutive_recent_years(years: Sequence[int]) -> int:
    if not years:
        return 0
    unique = sorted(set(years), reverse=True)
    count = 1
    for prev_year, curr_year in zip(unique, unique[1:]):
        if prev_year - curr_year == 1:
            count += 1
        else:
            break
    return count


def compute_dividend_fill_summary(
    dividend_history: Sequence[Mapping[str, Any]] | None,
    daily_bars: Sequence[Mapping[str, Any]] | None,
    *,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Compute ex-dividend reference price, fill days, and 5-year fill summary."""
    cutoff = as_of_date or datetime.now(_TAIPEI).date()
    bars = _normalize_bars(daily_bars)
    bar_dates = [b["date"] for b in bars]
    history_out: list[dict[str, Any]] = []
    paid_years: list[int] = []
    cash_years: dict[int, Decimal] = {}

    if dividend_history:
        for raw in dividend_history:
            if not isinstance(raw, Mapping):
                continue
            ex_d = _to_date(raw.get("ex_date"))
            if ex_d is None:
                continue
            cash = _to_decimal(raw.get("cash_dividend_per_share")) or Decimal("0")
            stock_ratio = _to_decimal(raw.get("stock_dividend_ratio")) or Decimal("0")
            pay_d = _to_date(raw.get("payment_date"))
            source_name = str(raw.get("source_name") or "").strip()

            if ex_d <= cutoff and (cash > 0 or stock_ratio > 0):
                paid_years.append(ex_d.year)
            if ex_d <= cutoff and cash > 0:
                cash_years[ex_d.year] = cash_years.get(ex_d.year, Decimal("0")) + cash

            pre_close: Decimal | None = None
            ex_ref: Decimal | None = None
            fill_days: int | None = None
            fill_status = "not_applicable"

            if cash > 0 and ex_d <= cutoff:
                if not bar_dates:
                    fill_status = "insufficient_bars"
                else:
                    ex_idx = bisect_left(bar_dates, ex_d)
                    if ex_idx == 0 or ex_idx >= len(bars):
                        fill_status = "insufficient_bars"
                    else:
                        pre_close = bars[ex_idx - 1]["close"]
                        ex_ref = pre_close - cash
                        if ex_ref < 0:
                            ex_ref = Decimal("0")
                        for idx, bar in enumerate(bars[ex_idx:], start=1):
                            if bar["high"] >= pre_close:
                                fill_days = idx
                                fill_status = "filled"
                                break
                        else:
                            fill_status = "unfilled"
            elif ex_d > cutoff:
                fill_status = "upcoming"

            history_out.append({
                "ex_date": ex_d.isoformat(),
                "payment_date": pay_d.isoformat() if pay_d else None,
                "cash_dividend_per_share": _q2(cash) if cash > 0 else 0.0,
                "stock_dividend_ratio": float(stock_ratio) if stock_ratio > 0 else 0.0,
                "ex_reference_price": _q2(ex_ref),
                "pre_close": _q2(pre_close),
                "fill_days": fill_days,
                "fill_status": fill_status,
                "source_name": source_name,
            })

    history_out.sort(key=lambda item: item["ex_date"], reverse=True)

    # Evaluate up to the 5 most recent annual ex-dividend events with computable bars.
    min_5y_year = cutoff.year - 5
    recent_cash = [
        item for item in history_out
        if (item["cash_dividend_per_share"] or 0) > 0
        and item["fill_status"] in {"filled", "unfilled"}
        and int(item["ex_date"][:4]) >= min_5y_year
    ]
    recent_5 = recent_cash[:5]
    evaluated_count = len(recent_5)
    filled_items = [item for item in recent_5 if item["fill_status"] == "filled"]
    filled_count = len(filled_items)

    fill_rate_5y_pct: float | None = None
    avg_fill_days_5y: float | None = None
    filled_all_5y: bool | None = None

    if evaluated_count > 0:
        fill_rate_5y_pct = _q2(Decimal(filled_count) / Decimal(evaluated_count) * Decimal("100"))
        if filled_count > 0:
            total_days = sum(int(item["fill_days"]) for item in filled_items if item["fill_days"] is not None)
            avg_fill_days_5y = _q2(Decimal(total_days) / Decimal(filled_count))
        if filled_count < evaluated_count:
            filled_all_5y = False
        elif evaluated_count >= 5:
            filled_all_5y = True
        else:
            # All available recent events filled, but fewer than 5 evaluated years in bars.
            filled_all_5y = None

    latest_annual_cash: float | None = None
    if cash_years:
        latest_year = max(cash_years.keys())
        latest_annual_cash = _q2(cash_years[latest_year])

    return {
        "schema_version": "dividends-summary.v1",
        "as_of_date": cutoff.isoformat(),
        "fill_rate_5y_pct": fill_rate_5y_pct,
        "avg_fill_days_5y": avg_fill_days_5y,
        "evaluated_5y_count": evaluated_count,
        "consecutive_dividend_years": _consecutive_recent_years(paid_years),
        "filled_all_5y": filled_all_5y,
        "latest_annual_cash_dividend": latest_annual_cash,
        "history": history_out,
    }


def _check_item(
    rule_id: str,
    label: str,
    threshold_label: str,
    display_value: str,
    status: str,
    *,
    numeric_value: float | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "label": label,
        "threshold_label": threshold_label,
        "display_value": display_value,
        "numeric_value": numeric_value,
        "status": status,  # "pass" | "fail" | "insufficient_data"
        "reason": reason,
    }


def compute_safety_assessment(
    *,
    company_profile: Mapping[str, Any] | None,
    financial_ratios: Mapping[str, Any] | None,
    dividend_summary: Mapping[str, Any] | None,
    latest_close: Any = None,
    as_of_date: date | None = None,
) -> dict[str, Any]:
    """Evaluate the 7 approved deterministic safety assessment criteria."""
    cutoff = as_of_date or datetime.now(_TAIPEI).date()
    profile = company_profile if isinstance(company_profile, Mapping) else {}
    ratios = financial_ratios if isinstance(financial_ratios, Mapping) else {}
    latest_ratio = ratios.get("latest") if isinstance(ratios.get("latest"), Mapping) else {}
    div_sum = dividend_summary if isinstance(dividend_summary, Mapping) else {}

    close_dec = _to_decimal(latest_close)
    checks: list[dict[str, Any]] = []

    # 1. 現金殖利率 > 4%
    annual_cash = _to_decimal(div_sum.get("latest_annual_cash_dividend"))
    yield_pct: Decimal | None = None
    if annual_cash is not None and close_dec is not None and close_dec > 0:
        yield_pct = annual_cash / close_dec * Decimal("100")
    else:
        fallback_yield = _to_decimal(ratios.get("dividend_yield_pct") or latest_ratio.get("dividend_yield_pct"))
        if fallback_yield is not None:
            yield_pct = fallback_yield
    if yield_pct is None:
        checks.append(_check_item("cash_yield_gt_4", "現金殖利率 > 4%", "> 4%", "資料不足", "insufficient_data"))
    else:
        y_val = _q2(yield_pct)
        checks.append(_check_item(
            "cash_yield_gt_4",
            "現金殖利率 > 4%",
            "> 4%",
            f"{y_val:.2f}%",
            "pass" if yield_pct > Decimal("4") else "fail",
            numeric_value=y_val,
        ))

    # 2. 年年填息 > 5年
    filled_all = div_sum.get("filled_all_5y")
    fill_rate = div_sum.get("fill_rate_5y_pct")
    eval_cnt = int(div_sum.get("evaluated_5y_count") or 0)
    if filled_all is True:
        checks.append(_check_item("fill_5y", "年年填息 > 5年", "連 5 年填息", "是", "pass", numeric_value=100.0))
    elif filled_all is False:
        disp = f"填息率 {fill_rate:.0f}%" if isinstance(fill_rate, (int, float)) else "未全數填息"
        checks.append(_check_item("fill_5y", "年年填息 > 5年", "連 5 年填息", disp, "fail", numeric_value=fill_rate if isinstance(fill_rate, (int, float)) else None))
    else:
        disp = f"歷史不足（{eval_cnt} 年）" if eval_cnt > 0 else "資料不足"
        checks.append(_check_item("fill_5y", "年年填息 > 5年", "連 5 年填息", disp, "insufficient_data"))

    # 3. 連續配息 > 5年
    consec_div = div_sum.get("consecutive_dividend_years")
    if isinstance(consec_div, int) and consec_div > 0:
        checks.append(_check_item(
            "consecutive_div_5y",
            "連續配息 > 5年",
            ">= 5 年",
            f"連續配息 {consec_div} 年",
            "pass" if consec_div >= 5 else "fail",
            numeric_value=float(consec_div),
        ))
    else:
        checks.append(_check_item("consecutive_div_5y", "連續配息 > 5年", ">= 5 年", "資料不足", "insufficient_data"))

    # 4. 上市櫃時間 (> 10 年)
    listing_date = _to_date(profile.get("listing_date"))
    if listing_date is None or listing_date > cutoff:
        checks.append(_check_item("listing_years_gt_10", "上市櫃時間", "> 10 年", "資料不足", "insufficient_data"))
    else:
        years = Decimal((cutoff - listing_date).days) / Decimal("365.25")
        years_val = _q2(years) or 0.0
        checks.append(_check_item(
            "listing_years_gt_10",
            "上市櫃時間",
            "> 10 年",
            f"{years_val:.1f} 年" if years_val < 10 else f"{int(years_val)} 年",
            "pass" if years > Decimal("10") else "fail",
            numeric_value=years_val,
        ))

    # 5. 連續獲利能力 (> 10 年) — require >= 10 annual observations to assert pass honestly.
    annual_eps_raw = ratios.get("annual_eps")
    annual_profit_years = ratios.get("consecutive_profit_years")
    if isinstance(annual_profit_years, int) and annual_profit_years >= 0:
        checks.append(_check_item(
            "consecutive_profit_10y",
            "連續獲利能力",
            ">= 10 年",
            f"{annual_profit_years} 年" if annual_profit_years < 10 else "10 年以上",
            "pass" if annual_profit_years >= 10 else "fail",
            numeric_value=float(annual_profit_years),
        ))
    elif isinstance(annual_eps_raw, Sequence) and not isinstance(annual_eps_raw, (str, bytes)):
        parsed_eps: list[tuple[int, Decimal]] = []
        for row in annual_eps_raw:
            if not isinstance(row, Mapping):
                continue
            yr = row.get("year") or row.get("fiscal_year")
            eps = _to_decimal(row.get("eps"))
            if isinstance(yr, int) and eps is not None:
                parsed_eps.append((yr, eps))
        parsed_eps.sort(key=lambda pair: pair[0], reverse=True)
        if len(parsed_eps) >= 10:
            streak = 0
            for _, eps in parsed_eps:
                if eps > 0:
                    streak += 1
                else:
                    break
            checks.append(_check_item(
                "consecutive_profit_10y",
                "連續獲利能力",
                ">= 10 年",
                "10 年以上" if streak >= 10 else f"{streak} 年",
                "pass" if streak >= 10 else "fail",
                numeric_value=float(streak),
            ))
        else:
            disp = f"僅 {len(parsed_eps)} 年資料" if parsed_eps else "資料不足"
            checks.append(_check_item("consecutive_profit_10y", "連續獲利能力", ">= 10 年", disp, "insufficient_data"))
    else:
        quarters = ratios.get("quarters")
        q_count = len(quarters) if isinstance(quarters, Sequence) and not isinstance(quarters, (str, bytes)) else 0
        disp = f"僅 {q_count} 季資料" if q_count > 0 else "資料不足"
        checks.append(_check_item(
            "consecutive_profit_10y",
            "連續獲利能力",
            ">= 10 年",
            disp,
            "insufficient_data",
            reason="official_10y_history_not_loaded",
        ))

    # 6. ROA > 5% (prefer annualized ROA from latest cumulative quarter)
    roa_dec = _to_decimal(
        latest_ratio.get("roa_annualized_pct")
        if latest_ratio.get("roa_annualized_pct") is not None
        else latest_ratio.get("roa_ytd_pct")
        if latest_ratio.get("roa_ytd_pct") is not None
        else ratios.get("roa_pct")
    )
    if roa_dec is None:
        checks.append(_check_item("roa_gt_5", "ROA > 5%", "> 5%", "資料不足", "insufficient_data"))
    else:
        roa_val = _q2(roa_dec)
        checks.append(_check_item(
            "roa_gt_5",
            "ROA > 5%",
            "> 5%",
            f"{roa_val:.2f}%",
            "pass" if roa_dec > Decimal("5") else "fail",
            numeric_value=roa_val,
        ))

    # 7. 本業佔比 (> 80%)
    core_dec = _to_decimal(
        latest_ratio.get("core_business_ratio_pct")
        if latest_ratio.get("core_business_ratio_pct") is not None
        else ratios.get("core_business_ratio_pct")
    )
    if core_dec is None:
        checks.append(_check_item("core_income_ratio_gt_80", "本業佔比", "> 80%", "資料不足", "insufficient_data"))
    else:
        core_val = _q2(core_dec)
        checks.append(_check_item(
            "core_income_ratio_gt_80",
            "本業佔比",
            "> 80%",
            f"{core_val:.2f}%",
            "pass" if core_dec > Decimal("80") else "fail",
            numeric_value=core_val,
        ))

    passed_count = sum(1 for item in checks if item["status"] == "pass")
    evaluated_count = sum(1 for item in checks if item["status"] in {"pass", "fail"})
    if passed_count >= 6:
        grade = "優良"
    elif passed_count >= 4:
        grade = "一般"
    else:
        grade = "留意"

    return {
        "schema_version": "safety-assessment.v1",
        "as_of_date": cutoff.isoformat(),
        "passed_count": passed_count,
        "total_count": 7,
        "evaluated_count": evaluated_count,
        "grade": grade,
        "checks": checks,
    }


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN guard
        return None
    return out


def compute_technical_bias_vote(bars: Sequence[dict[str, Any]] | None) -> dict[str, Any]:
    """Deterministic 3-indicator vote matching apps/user_app stock_technical_summary.dart.

    Indicators:
      - MACD(12,26,9): latest OSC = DIF - DEA (>0 bull, <0 bear)
      - KD(9,3,3): latest K vs D (K>D bull, K<D bear)
      - MA20: latest close vs 20-bar simple moving average (>MA20 bull, <MA20 bear)
    """
    empty: dict[str, Any] = {
        "tech_bias_label": None,
        "tech_bias_tone": "neutral",
        "tech_vote_sum": None,
        "tech_vote_count": 0,
    }
    if not bars:
        return empty

    parsed: list[tuple[str, float, float, float]] = []
    for row in bars:
        if not isinstance(row, dict):
            continue
        close = _to_float(row.get("close"))
        if close is None:
            continue
        high = _to_float(row.get("high"))
        low = _to_float(row.get("low"))
        day = str(row.get("trade_date") or row.get("date") or "")[:10]
        parsed.append((
            day,
            high if high is not None else close,
            low if low is not None else close,
            close,
        ))
    if not parsed:
        return empty
    # Ensure oldest -> newest order when trade dates are present.
    if all(item[0] for item in parsed):
        parsed.sort(key=lambda item: item[0])

    # MACD(12,26,9)
    ema12: float | None = None
    ema26: float | None = None
    dea: float | None = None
    latest_osc: float | None = None
    k12 = 2.0 / 13.0
    k26 = 2.0 / 27.0
    k9 = 2.0 / 10.0
    for i, (_, _, _, close) in enumerate(parsed):
        ema12 = close if ema12 is None else ema12 + k12 * (close - ema12)
        ema26 = close if ema26 is None else ema26 + k26 * (close - ema26)
        if i < 25:
            continue
        dif = ema12 - ema26
        dea = dif if dea is None else dea + k9 * (dif - dea)
        latest_osc = dif - dea

    # KD(9,3,3)
    prev_k = 50.0
    prev_d = 50.0
    latest_k: float | None = None
    latest_d: float | None = None
    for i in range(8, len(parsed)):
        window = parsed[i - 8 : i + 1]
        hi = max(item[1] for item in window)
        lo = min(item[2] for item in window)
        close = parsed[i][3]
        if abs(hi - lo) < 1e-9:
            rsv = 50.0
        else:
            rsv = max(0.0, min(100.0, (close - lo) / (hi - lo) * 100.0))
        prev_k = (2.0 / 3.0) * prev_k + (1.0 / 3.0) * rsv
        prev_d = (2.0 / 3.0) * prev_d + (1.0 / 3.0) * prev_k
        latest_k = prev_k
        latest_d = prev_d

    # MA20
    latest_close = parsed[-1][3]
    ma20 = (
        sum(item[3] for item in parsed[-20:]) / 20.0
        if len(parsed) >= 20
        else None
    )

    vote_sum = 0
    vote_count = 0
    if latest_osc is not None:
        vote_count += 1
        if latest_osc > 0:
            vote_sum += 1
        elif latest_osc < 0:
            vote_sum -= 1
    if latest_k is not None and latest_d is not None:
        vote_count += 1
        if latest_k > latest_d:
            vote_sum += 1
        elif latest_k < latest_d:
            vote_sum -= 1
    if ma20 is not None:
        vote_count += 1
        if latest_close > ma20:
            vote_sum += 1
        elif latest_close < ma20:
            vote_sum -= 1

    if vote_count < 2:
        return {
            "tech_bias_label": None,
            "tech_bias_tone": "neutral",
            "tech_vote_sum": None,
            "tech_vote_count": vote_count,
        }
    if vote_sum >= 2:
        label, tone = "技術偏多", "bull"
    elif vote_sum <= -2:
        label, tone = "技術偏空", "bear"
    else:
        label, tone = "技術中性", "neutral"
    return {
        "tech_bias_label": label,
        "tech_bias_tone": tone,
        "tech_vote_sum": vote_sum,
        "tech_vote_count": vote_count,
    }
