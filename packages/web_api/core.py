"""Application boundary for public Core queries.

The service deliberately depends on a tiny read-only query callable instead of
owning a database connection.  Cloud Run can inject a bounded DuckDB/Iceberg
reader, while tests can use an in-memory callable.  This prevents request code
from opening connections or accidentally receiving Core write capabilities.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from typing import Any, Callable, Mapping, Sequence


_HIDDEN_FIELDS = frozenset({
    "artifact_ref", "artifact_uri", "authorization", "credential", "gcs_uri", "object_path",
    "password", "raw_payload", "secret", "storage_uri", "token", "traceback",
})
_HIDDEN_SUFFIXES = ("_credential", "_password", "_secret", "_token", "_uri", "_path")


def _is_hidden_key(key: Any) -> bool:
    normalized = str(key).lower()
    return normalized in _HIDDEN_FIELDS or normalized.endswith(_HIDDEN_SUFFIXES)


def _safe_record(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _safe_record(item)
            for key, item in value.items()
            if not _is_hidden_key(key)
        }
    if isinstance(value, (list, tuple)):
        return [_safe_record(item) for item in value]
    return value



def _comparable_single_quarter_eps(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Expose published official or approved-provider single-quarter EPS.

    Cumulative basic EPS uses period-specific weighted average shares. Subtracting
    two YTD EPS figures is not a valid single-quarter EPS calculation when the
    denominator changes. Q1 YTD is one quarter; Q2-Q4 require a provider's
    explicitly identified single-quarter figure or a separately verified
    numerator/denominator reconstruction. Research-only cumulative values stay
    available in Core but must not be relabelled as quarterly presentation facts.
    """
    from calendar import monthrange

    explicit: dict[tuple[int, int], dict[str, Any]] = {}
    q1_ytd: dict[tuple[int, int], dict[str, Any]] = {}
    for source in rows:
        if (source.get("value") is None or source.get("unit") != "TWD_per_share"
                or source.get("source_id") not in {"mops", "yahoo-finance"}
                or not source.get("provenance_id")):
            continue
        try:
            if source.get("fiscal_year") is not None and source.get("fiscal_quarter") is not None:
                year, quarter = int(source["fiscal_year"]), int(source["fiscal_quarter"])
            elif source.get("metric") == "eps_single_quarter":
                end = date.fromisoformat(str(source.get("fiscal_period_end") or source.get("period_end"))[:10])
                year, quarter = end.year, (end.month - 1) // 3 + 1
            else:
                continue
            value = Decimal(str(source["value"]))
            expected_end = date(year, quarter * 3, monthrange(year, quarter * 3)[1]).isoformat()
            actual_end = source.get("fiscal_period_end") or source.get("period_end")
            if actual_end and str(actual_end)[:10] != expected_end:
                continue
        except (ValueError, TypeError, InvalidOperation):
            continue
        if not value.is_finite() or not 1 <= quarter <= 4:
            continue
        row = dict(source)
        row["fiscal_period_end"] = expected_end
        key = year, quarter
        if (row.get("metric") == "eps_single_quarter"
                and row.get("period_basis") == "single_quarter"):
            previous = explicit.get(key)
            if previous is None or (row["source_id"] == "mops" and previous["source_id"] != "mops"):
                explicit[key] = row
        elif (row["source_id"] == "mops" and quarter == 1
              and ("每股盈餘" in str(row.get("metric") or "")
                   or row.get("metric") == "eps_year_to_date")
              and row.get("statement_type") in ("income", "financial")
              and row.get("period_basis") in (None, "year_to_date")):
            q1_ytd[key] = row
    result = list(explicit.values())
    for key, row in sorted(q1_ytd.items()):
        if key not in explicit:
            result.append({**row, "metric": "eps_single_quarter",
                           "period_basis": "single_quarter", "is_single_quarter": True,
                           "calculation_version": "mops-q1-ytd-is-quarter-v2"})
    return result


class QueryValidationError(ValueError):
    """Safe client-facing validation error."""


@dataclass(frozen=True)
class QueryPage:
    dataset_id: str
    symbol: str
    rows: tuple[dict[str, Any], ...]
    limit: int
    offset: int


class CoreQueryService:
    """Bounded, read-only Core query facade."""

    DATASETS = frozenset({
        "ohlcv", "valuation", "institutional", "financials", "events",
        "market-activity", "benchmark",
    })
    DEFAULT_SUMMARY_DATASETS = tuple(sorted(DATASETS - {"benchmark"}))
    TABLE_NAMES = {dataset: f"core.{dataset.replace('-', '_')}_v1" for dataset in DATASETS}
    FILTER_FIELDS = {dataset: ("benchmark_id" if dataset == "benchmark" else "symbol") for dataset in DATASETS}
    ORDER_FIELDS = {
        "ohlcv": "trade_date",
        "valuation": "observed_date",
        "institutional": "trade_date",
        "financials": "published_at",
        "events": "published_at",
        "market-activity": "trade_date",
        "benchmark": "trade_date",
    }
    DATE_FIELDS = ("trade_date", "observed_date", "published_at", "effective_date", "date")

    def __init__(self, query: Callable[[str, str, Sequence[Any]], Sequence[Mapping[str, Any]]],
                 *, max_limit: int = 200,
                 serving_series: Callable[[str, str, int], Sequence[Mapping[str, Any]] | None] | None = None,
                 serving_home_market_snapshot: Callable[[], Mapping[str, Any] | None] | None = None,
                 serving_valuation_profile: Callable[[str, str], Mapping[str, Any] | None] | None = None,
                 serving_stock_detail_v2: Callable[[str], Mapping[str, Any] | None] | None = None,
                 serving_stock_industries: Callable[[Sequence[str]], Mapping[str, Mapping[str, Any]] | None] | None = None) -> None:
        if not 1 <= max_limit <= 10_000:
            raise ValueError("max_limit must be between 1 and 10000")
        self._query = query
        self._serving_series = serving_series
        self._serving_home_market_snapshot = serving_home_market_snapshot
        self._serving_valuation_profile = serving_valuation_profile
        self._serving_stock_detail_v2 = serving_stock_detail_v2
        self._serving_stock_industries = serving_stock_industries
        self.max_limit = max_limit

    def page(self, dataset_id: str, symbol: str, *, limit: int = 50, offset: int = 0) -> QueryPage:
        dataset = self._dataset(dataset_id)
        normalized_symbol = self._symbol(symbol)
        if not 1 <= limit <= self.max_limit or offset < 0:
            raise QueryValidationError("limit or offset is invalid")
        # Identifiers are selected only from the fixed allowlist; values remain
        # parameters, so callers cannot inject SQL through symbols.
        field = ("upper(benchmark_id)" if dataset == "benchmark" else self.FILTER_FIELDS[dataset])
        sql = (
            f"SELECT * FROM {self.TABLE_NAMES[dataset]} "
            f"WHERE {field} = ? ORDER BY {self.ORDER_FIELDS[dataset]} DESC "
            "LIMIT ? OFFSET ?"
        )
        try:
            rows = self._query(self.TABLE_NAMES[dataset], sql, (normalized_symbol, limit, offset))
        except Exception as error:
            raise RuntimeError("Core query unavailable") from error
        return QueryPage(dataset, normalized_symbol, tuple(_safe_record(row) for row in rows), limit, offset)

    def visual_series(self, symbol: str, metric: str, *, limit: int = 120) -> dict[str, Any]:
        """Read a small *published serving-only* price/valuation series.

        No Iceberg fallback: slow core scans cannot be triggered by opening a
        chart. Missing projection is visible as unavailable/missing, never 0.
        """
        normalized = self._symbol(symbol)
        mapping = {
            "close": ("ohlcv", "trade_date", "close", "TWD"),
            "pe": ("valuation", "observed_date", "pe_ratio", "times"),
            "pb": ("valuation", "observed_date", "pb_ratio", "times"),
            "yield": ("valuation", "observed_date", "dividend_yield_percent", "percent"),
            "foreign": ("institutional", "trade_date", "net_shares", "shares"),
            "investment_trust": ("institutional", "trade_date", "net_shares", "shares"),
            "dealer": ("institutional", "trade_date", "net_shares", "shares"),
            "revenue": ("financials", "fiscal_period_end", "value", "TWD_thousands"),
            "eps": ("financials", "fiscal_period_end", "value", "TWD_per_share"),
            "margin_balance": ("market-activity", "trade_date", "value", "trading_units"),
            "margin_short_balance": ("market-activity", "trade_date", "value", "shares"),
            "sbl_short_balance": ("market-activity", "trade_date", "value", "shares"),
            "day_trade_shares": ("market-activity", "trade_date", "value", "shares"),
        }
        if metric not in mapping or not 2 <= limit <= min(self.max_limit, 200):
            raise QueryValidationError("invalid visual series metric or limit")
        dataset, date_key, value_key, unit = mapping[metric]
        response: dict[str, Any] = {
            "schema_version": "visual-series.v1", "symbol": normalized,
            "metric": metric, "unit": unit, "data_status": "unavailable",
            "points": [], "usable_points": 0, "requested_rows": limit,
            "data_as_of": None, "source_ids": [], "missing_reason": "serving_unavailable",
            "calculation_version": "published-raw-v1",
        }
        if self._serving_series is None:
            return response
        raw = self._serving_series(dataset, normalized, 600 if dataset == 'financials' else
                                   min(limit * 11, 1500) if dataset == "market-activity" else
                                   limit * 3 if dataset in {"institutional", "ohlcv", "valuation"} else limit)
        if raw is None:
            return response
        response["data_status"] = "missing"
        response["missing_reason"] = "no_published_points"
        if dataset == "institutional":
            raw = [row for row in raw if row.get("investor_type") == metric][:limit]
        elif dataset == "market-activity":
            raw = [row for row in raw if row.get("metric") == metric][:limit]
        elif dataset == 'financials':
            raw = ([row for row in raw if row.get('unit') == unit and
                     row.get('metric') == 'monthly_revenue' and row.get('period_basis') == 'monthly' and row.get('fiscal_month') is not None]
                   if metric == 'revenue' else _comparable_single_quarter_eps(raw))
            if metric == 'eps':
                response['calculation_version'] = ('eps-provider-reported-single-quarter-v3'
                    if any(row.get('source_id') == 'yahoo-finance' for row in raw)
                    else 'eps-official-single-quarter-or-q1-ytd-v2')
                if not raw:
                    response['missing_reason'] = 'no_verified_single_quarter_eps'
        # Published null/invalid values remain dated gaps so the chart does not
        # silently connect across missing sessions. A valid duplicate wins.
        dated: dict[str, dict[str, str | None]] = {}
        taipei_today = datetime.now(ZoneInfo("Asia/Taipei")).date()
        for row in raw if dataset == 'financials' else raw[:limit]:
            day = row.get(date_key) or (row.get('period_end') if dataset == 'financials' else None)
            if day is None:
                continue
            day_string = str(day)[:10]
            try:
                observed_day = date.fromisoformat(day_string)
                if observed_day > taipei_today:
                    continue
            except (ValueError, TypeError):
                continue
            number: Decimal | None = None
            try:
                if row.get(value_key) is not None:
                    candidate = Decimal(str(row[value_key]))
                    if candidate.is_finite() and (dataset == "institutional" or metric == 'eps' or
                            candidate >= 0 and (dataset == "market-activity" or metric in {"yield", "revenue"} or candidate > 0)):
                        number = candidate
            except (InvalidOperation, ValueError, TypeError):
                pass
            source = str(row.get("source_id") or "").strip()
            if day_string in dated:
                current_source = dated[day_string].get("source_id")
                if current_source in {"twse", "tpex", "mops"} and source == "yahoo-finance":
                    continue
                if dated[day_string]["value"] is not None and source not in {"twse", "tpex", "mops"}:
                    continue
            allowed_sources = {"twse", "tpex", "mops"} | ({"yahoo-finance"} if metric in {"eps", "revenue"} else set())
            if metric == 'revenue':
                allowed_sources.add('finmind')
            if dataset in {"institutional", "financials"} and (source not in allowed_sources or not row.get("provenance_id")):
                number = None
            dated[day_string] = {
                "date": day_string, "value": str(number) if number is not None else None,
                "source_id": source or None,
                "provenance_id": str(row["provenance_id"]) if row.get("provenance_id") else None,
            }
        points = sorted(dated.values(), key=lambda item: str(item["date"]))[-limit:]
        usable = [point for point in points if point["value"] is not None]
        response["points"] = points
        response["usable_points"] = len(usable)
        response["data_as_of"] = usable[-1]["date"] if usable else None
        response["source_ids"] = sorted({str(point["source_id"]) for point in points if point["source_id"]})
        if metric == "eps":
            # The launch gate measures only currently due quarters, not
            # unproven prior-year Q4, trailing-four-quarter EPS or TTM.
            local_today = datetime.now(ZoneInfo("Asia/Taipei")).date()
            required = ([1, 2, 3] if local_today.month >= 12 else
                        [1, 2] if local_today.month >= 9 else
                        [1] if local_today.month >= 6 else [])
            available = sorted({
                (date.fromisoformat(str(point["date"])).month - 1) // 3 + 1
                for point in usable
                if date.fromisoformat(str(point["date"])).year == local_today.year
            })
            response["eps_current_year"] = {
                "year": local_today.year,
                "required_quarters": required,
                "available_quarters": available,
                "status": "ready" if required and set(required).issubset(available)
                          else "not_due" if not required else "partial",
                "trailing_four_quarter_status": "not_certified",
                "calculation_version": "official-due-quarters-mvp-v1",
            }
        if metric == "revenue":
            # A month-to-month chart is useful even if the same-month year-ago
            # comparator is missing. Never invent an annual growth observation.
            latest = usable[-1] if usable else None
            comparison = None
            percentage = None
            if latest is not None:
                current_date = date.fromisoformat(str(latest["date"]))
                prior = next((
                    item for item in usable
                    if (date.fromisoformat(str(item["date"])).year == current_date.year - 1
                        and date.fromisoformat(str(item["date"])).month == current_date.month)
                ), None)
                if prior is not None:
                    old = Decimal(str(prior["value"]))
                    if old != 0:
                        percentage = str(
                            ((Decimal(str(latest["value"])) - old) / abs(old) * 100)
                            .quantize(Decimal("0.01"))
                        )
                        comparison = str(prior["date"])
            response["revenue_yoy"] = {
                "status": "available" if percentage is not None else "missing",
                "percent": percentage,
                "current_period": latest["date"] if latest else None,
                "comparison_period": comparison,
                "calculation_version": "same-fiscal-month-official-published-v1",
            }
        if metric in {"pe", "pb"}:
            # Optional ONE-ROW publication read; never construct 2Y percentiles
            # from the short chart or query Core/Iceberg at request time.
            profile = None
            if self._serving_valuation_profile is not None:
                try:
                    profile = self._serving_valuation_profile(normalized, mapping[metric][2])
                except Exception:
                    profile = None
            if (isinstance(profile, Mapping)
                    and profile.get("symbol") == normalized
                    and profile.get("metric") == mapping[metric][2]
                    and profile.get("status") in {"ready", "partial_history", "pending"}
                    and profile.get("window_years") == 2):
                response["two_year_profile"] = _safe_record(profile)
            else:
                response["two_year_profile"] = {
                    "symbol": normalized, "metric": mapping[metric][2],
                    "status": "unavailable" if self._serving_valuation_profile is None else "pending",
                    "historical_pit_certified": False,
                }
        if points:
            complete = len(usable) >= 2 and len(usable) == len(points) and (dataset == 'financials' or len(points) == len(raw))
            response["data_status"] = "available" if complete else "partial"
            response["missing_reason"] = None if complete else "insufficient_or_invalid_points"
        return response

    PRICE_SERIES_PERIODS = ("day", "week", "month")
    PRICE_SERIES_MA = (5, 20, 60, 240)

    def price_series(self, symbol: str, period: str = "day", *, limit: int = 120) -> dict[str, Any]:
        """Published serving-only OHLCV aggregated to day/week/month bars.

        Raw official prices, not adjusted for dividends. Moving averages are
        computed on the aggregated closes and stay null until the full window
        is available, so a short history never yields a fabricated MA.
        """
        normalized = self._symbol(symbol)
        if period not in self.PRICE_SERIES_PERIODS or not 2 <= limit <= 300:
            raise QueryValidationError("invalid price series period or limit")
        response: dict[str, Any] = {
            "schema_version": "price-series.v1", "symbol": normalized, "period": period,
            "data_status": "unavailable", "bars": [], "data_as_of": None, "source_ids": [],
            "missing_reason": "serving_unavailable", "adjusted": False,
            "ma_windows": list(self.PRICE_SERIES_MA), "calculation_version": "raw-ohlcv-aggregate-v1",
        }
        if self._serving_series is None:
            return response
        fetch_limit = min(limit + 260, 1500) if period == "day" else 1500
        raw = self._serving_series("ohlcv", normalized, fetch_limit)
        if raw is None:
            return response
        response["data_status"] = "missing"
        response["missing_reason"] = "no_published_points"
        today = datetime.now(ZoneInfo("Asia/Taipei")).date()
        daily: dict[date, dict[str, Any]] = {}
        for row in raw:
            try:
                day = date.fromisoformat(str(row.get("trade_date"))[:10])
                values = [Decimal(str(row[key])) for key in ("open", "high", "low", "close")]
            except (ValueError, TypeError, KeyError, InvalidOperation):
                continue
            if day > today or day in daily or not all(v.is_finite() and v > 0 for v in values):
                continue
            open_, high, low, close = values
            if high < low:
                continue
            try:
                volume = Decimal(str(row.get("volume_shares"))) if row.get("volume_shares") is not None else None
                if volume is not None and (not volume.is_finite() or volume < 0):
                    volume = None
            except (InvalidOperation, ValueError, TypeError):
                volume = None
            daily[day] = {"open": open_, "high": high, "low": low, "close": close, "volume": volume,
                          "source_id": str(row.get("source_id") or "") or None}
        if not daily:
            return response

        def bucket(day: date) -> date:
            if period == "week":
                return date.fromordinal(day.toordinal() - day.weekday())
            if period == "month":
                return day.replace(day=1)
            return day

        bars: list[dict[str, Any]] = []
        for day in sorted(daily):
            item = daily[day]
            key = bucket(day)
            if bars and bars[-1]["_key"] == key:
                bar = bars[-1]
                bar["high"] = max(bar["high"], item["high"])
                bar["low"] = min(bar["low"], item["low"])
                bar["close"] = item["close"]
                bar["date"] = day
                bar["volume"] = (None if bar["volume"] is None or item["volume"] is None
                                 else bar["volume"] + item["volume"])
                bar["sessions"] += 1
            else:
                bars.append({"_key": key, "date": day, "open": item["open"], "high": item["high"],
                             "low": item["low"], "close": item["close"], "volume": item["volume"],
                             "sessions": 1})
        prefix = [Decimal("0")]
        for bar in bars:
            prefix.append(prefix[-1] + bar["close"])
        start_idx = max(0, len(bars) - limit)
        out = []
        for index in range(start_idx, len(bars)):
            bar = bars[index]
            record = {"date": bar["date"].isoformat(), "period_start": bar["_key"].isoformat(),
                      "open": str(bar["open"]), "high": str(bar["high"]), "low": str(bar["low"]),
                      "close": str(bar["close"]),
                      "volume_shares": str(bar["volume"]) if bar["volume"] is not None else None,
                      "sessions": bar["sessions"]}
            for window in self.PRICE_SERIES_MA:
                record[f"ma{window}"] = (
                    str(((prefix[index + 1] - prefix[index + 1 - window]) / window).quantize(Decimal("0.01")))
                    if index + 1 >= window else None
                )
            out.append(record)
        response.update({
            "bars": out, "data_as_of": out[-1]["date"],
            "source_ids": sorted({v["source_id"] for v in daily.values() if v["source_id"]}),
            "data_status": "available" if len(out) >= 2 else "partial",
            "missing_reason": None if len(out) >= 2 else "insufficient_points",
        })
        return response

    def market_home(self, *, as_of_date: date | None = None) -> dict[str, Any]:
        """Published Core baseline; each fixed section fails independently."""
        today = as_of_date or datetime.now(ZoneInfo("Asia/Taipei")).date()
        if self._serving_home_market_snapshot is not None:
            try:
                cached = self._serving_home_market_snapshot()
                if (cached and isinstance(cached, Mapping) and cached.get('schema_version') == 'market-home.v1'
                        and set(cached.get('sections', {})) == {'taiex', 'market-activity', 'institutional'}):
                    current = True
                    for part in cached['sections'].values():
                        if part.get('as_of'):
                            age = (today - date.fromisoformat(str(part['as_of']))).days
                            current = current and age >= 0 and part.get('freshness_days') == age
                    if current:
                        return dict(cached)
            except Exception:
                pass
        sections: dict[str, dict[str, Any]] = {}
        benchmark_table = self.TABLE_NAMES["benchmark"]
        # One bounded historical read replaces the old latest-only read.
        # No extra homepage request, no raw payload, no LLM or synthetic trend.
        try:
            rows = self._query(benchmark_table, (
                f"SELECT * FROM {benchmark_table} "
                "WHERE upper(benchmark_id) = ? ORDER BY trade_date DESC LIMIT ?"
            ), ("TAIEX", 40))
            benchmarks = [row for row in rows
                          if str(row.get("benchmark_id", "")).upper() == "TAIEX"]
        except Exception:
            benchmarks = None
        for benchmark_id in ("TAIEX",):
            candidates = benchmarks if benchmarks is not None else []
            # Only points with verifiable observation date and official lineage
            # qualify for the chart. Reject future dates and non-finite closes.
            history_by_day: dict[str, dict[str, str]] = {}
            latest_readable = None
            for candidate in candidates:
                day = str(candidate.get("trade_date") or "")[:10]
                try:
                    trade_day = date.fromisoformat(day)
                    value = Decimal(str(candidate.get("close")))
                except (ValueError, TypeError, InvalidOperation):
                    continue
                if trade_day > today or not value.is_finite() or value <= 0:
                    continue
                # Current single-day index remains independently readable even
                # if this row lacks complete chart lineage. The historical
                # trend itself stays strict: source+provenance required.
                if latest_readable is None:
                    latest_readable = candidate
                source = str(candidate.get("source_id") or "").strip()
                provenance = str(candidate.get("provenance_id") or "").strip()
                if not source or not provenance or day in history_by_day:
                    continue
                history_by_day[day] = {
                    "date": day, "value": str(value),
                    "source_id": source, "provenance_id": provenance,
                }
            history = sorted(history_by_day.values(), key=lambda item: item["date"])[-30:]
            row = latest_readable
            section = self._market_section(
                row, today, 1 if row else 0,
                {"requested_symbols": 1, "received_symbols": 1 if row else 0},
                unavailable=benchmarks is None)
            section["data"]["history_points"] = history
            section["data"]["history_unit"] = "index_points"
            section["data"]["history_as_of"] = history[-1]["date"] if history else None
            section["data"]["history_status"] = ("available" if len(history) >= 2
                                                     else "missing")
            section["data"]["history_source_ids"] = sorted({
                point["source_id"] for point in history
            })
            sections[benchmark_id.lower()] = section
        for dataset in ("market-activity", "institutional"):
            table = self.TABLE_NAMES[dataset]
            try:
                if dataset == "market-activity":
                    aggregates = """sum(try_cast(value AS DOUBLE)) FILTER (WHERE metric = 'day_trade_shares') AS day_trade_shares,
                        sum(try_cast(value AS DOUBLE)) FILTER (WHERE metric = 'day_trade_buy_twd') AS day_trade_buy_twd,
                        sum(try_cast(value AS DOUBLE)) FILTER (WHERE metric = 'day_trade_sell_twd') AS day_trade_sell_twd"""
                else:
                    aggregates = """sum(try_cast(net_shares AS DOUBLE)) FILTER (WHERE investor_type = 'foreign') AS foreign_net_shares,
                        sum(try_cast(net_shares AS DOUBLE)) FILTER (WHERE investor_type = 'investment_trust') AS investment_trust_net_shares,
                        sum(try_cast(net_shares AS DOUBLE)) FILTER (WHERE investor_type = 'dealer') AS dealer_net_shares"""
                rows = self._query(table, (
                    f"SELECT trade_date, count(*) AS row_count, count(DISTINCT symbol) AS covered_symbols, "
                    "list_sort(list(DISTINCT source_id)) AS source_ids, "
                    "list_sort(list(DISTINCT provenance_id)) AS provenance_ids, "
                    f"list_sort(list(DISTINCT execution_id)) AS execution_ids, {aggregates} FROM {table} "
                    f"WHERE trade_date = (SELECT max(trade_date) FROM {table}) GROUP BY trade_date"
                ), ())
                row = rows[0] if rows else None
                data_fields = ("day_trade_shares", "day_trade_buy_twd", "day_trade_sell_twd") if dataset == "market-activity" else (
                    "foreign_net_shares", "investment_trust_net_shares", "dealer_net_shares")
                data = {key: row[key] for key in data_fields if row and row.get(key) is not None}
                sections[dataset] = self._market_section(
                    row, today, int(row["row_count"]) if row else 0,
                    {"received_symbols": int(row["covered_symbols"]) if row else 0, "expected_symbols": None}, data)
            except Exception:
                sections[dataset] = self._market_section(None, today, 0, {}, unavailable=True)
        dates = [part["as_of"] for part in sections.values()]
        available = [part for part in sections.values() if part["status"] in {"available", "partial", "stale"}]
        return {"schema_version": "market-home.v1", "as_of": dates[0] if dates[0] and len(set(dates)) == 1 else None,
                "status": "missing" if not available else "available" if len(available) == len(sections)
                and all(part["status"] == "available" for part in sections.values()) else "partial",
                "sections": sections}

    @staticmethod
    def _market_section(row: Mapping[str, Any] | None, today: date, row_count: int,
                        coverage: Mapping[str, Any], data: Mapping[str, Any] | None = None,
                        *, unavailable: bool = False) -> dict[str, Any]:
        as_of = str(row.get("trade_date")) if row and row.get("trade_date") else None
        try:
            age = (today - date.fromisoformat(as_of)).days if as_of else None
        except ValueError:
            age = -1
        if row and (age is None or age < 0):
            return {"status": "unavailable", "as_of": None, "freshness_days": None,
                    "row_count": 0, "coverage": {}, "provenance": {}, "data": {}}
        values = dict(data) if data is not None else {
            key: row[key] for key in ("benchmark_id", "close", "return_percent", "index_kind")
            if row and row.get(key) is not None}
        metric_count = len(data) if data is not None else int("close" in values)
        expected_metrics = 3 if data is not None else 1
        return {"status": "unavailable" if unavailable else "missing" if not row or not metric_count else
                "stale" if age is not None and age > 7 else "partial" if metric_count < expected_metrics else "available",
                "as_of": as_of, "freshness_days": age, "row_count": row_count,
                "coverage": dict(coverage),
                "provenance": {key: [str(item) for item in row[key] if item is not None]
                               for key in ("source_ids", "provenance_ids", "execution_ids")
                               if row and row.get(key) is not None} if data is not None else {
                    key: str(row[key]) for key in ("source_id", "provenance_id", "execution_id")
                    if row and row.get(key) is not None},
                "data": values}

    def summary(self, symbol: str, *, datasets: Sequence[str] | None = None) -> dict[str, Any]:
        normalized_symbol = self._symbol(symbol)
        # A stock symbol cannot be used as a benchmark_id. Benchmark remains
        # queryable explicitly (for example TAIEX), but is not mixed into a
        # stock summary without an explicit market-to-benchmark mapping.
        selected = tuple(datasets or self.DEFAULT_SUMMARY_DATASETS)
        result: dict[str, Any] = {"symbol": normalized_symbol, "datasets": {}}
        for dataset in selected:
            page = self.page(dataset, normalized_symbol, limit=self.max_limit)
            rows = page.rows
            profile_rows = self._query(
                self.TABLE_NAMES[dataset],
                f"SELECT count(*) AS __row_count, count(COLUMNS(*)) FROM {self.TABLE_NAMES[dataset]} "
                f"WHERE {self.FILTER_FIELDS[dataset]} = ?",
                (normalized_symbol,),
            )
            profile = dict(profile_rows[0]) if profile_rows else {}
            row_count = int(profile.pop("__row_count", 0))
            result["datasets"][dataset] = {
                "row_count": row_count,
                "coverage": {"received_symbols": 1 if row_count else 0, "requested_symbols": 1},
                "latest_date": self._latest_date(rows),
                "null_profile": {
                    field: row_count - int(non_null_count)
                    for field, non_null_count in sorted(profile.items())
                    if not _is_hidden_key(field) and row_count - int(non_null_count)
                },
                "quality_flags": sorted({
                    str(row["quality_flag"]) for row in rows
                    if row.get("quality_flag") not in (None, "")
                }),
                "associations": self._associations(rows),
            }
        return result

    def stock_detail_v2(self, symbol: str) -> dict[str, Any]:
        """Read-only Stock Detail v2 publications (zero Iceberg/Core scans)."""
        normalized = self._symbol(symbol)
        result: dict[str, Any] = {
            "schema_version": "stock-detail-v2.v1",
            "symbol": normalized,
            "data_status": "unavailable",
            "company_profile": None,
            "peer_pe": None,
            "attributes_v1": None,
            "bull_bear_v1": None,
            "tdcc_chips_v1": None,
            "investor_conferences_v1": None,
            "financial_ratios_v1": None,
        }
        if self._serving_stock_detail_v2 is None:
            return result
        raw = self._serving_stock_detail_v2(normalized)
        if raw is None:
            return result
        prof = raw.get("company_profile")
        pubs = raw.get("publications") if isinstance(raw.get("publications"), Mapping) else {}
        if isinstance(prof, Mapping):
            result["company_profile"] = _safe_record(prof)
        mapping = (
            ("peer_pe", "peer_pe_v1"),
            ("attributes_v1", "attributes_v1"),
            ("bull_bear_v1", "bull_bear_v1"),
            ("tdcc_chips_v1", "tdcc_chips_v1"),
            ("investor_conferences_v1", "investor_conferences_v1"),
            ("financial_ratios_v1", "financial_ratios_v1"),
            ("etf_profile_v1", "etf_profile_v1"),
        )
        present = 1 if result["company_profile"] is not None else 0
        for out_key, pub_key in mapping:
            val = pubs.get(pub_key)
            if isinstance(val, Mapping):
                result[out_key] = _safe_record(val)
                present += 1
        result["data_status"] = "available" if present == 7 else ("partial" if present > 0 else "missing")
        return result

    def stock_industries(self, symbols: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Read-only batch lookup of official industry_code/industry_name from publication DB."""
        requested = sorted({str(s).strip().upper() for s in symbols if str(s).strip()})
        if not requested:
            return {}
        if self._serving_stock_industries is not None:
            raw = self._serving_stock_industries(requested)
            if isinstance(raw, Mapping):
                return {str(k).upper(): _safe_record(v) for k, v in raw.items() if isinstance(v, Mapping)}
            return {}
        if self._serving_stock_detail_v2 is not None:
            out: dict[str, dict[str, Any]] = {}
            for sym in requested:
                detail = self._serving_stock_detail_v2(sym)
                prof = detail.get("company_profile") if isinstance(detail, Mapping) else None
                if isinstance(prof, Mapping):
                    out[sym] = {
                        "symbol": sym,
                        "industry_code": prof.get("industry_code"),
                        "industry_name": prof.get("industry_name"),
                    }
            return out
        return {}

    @classmethod
    def _dataset(cls, dataset_id: str) -> str:
        if dataset_id not in cls.DATASETS:
            raise QueryValidationError("dataset is not available")
        return dataset_id

    @staticmethod
    def _symbol(symbol: str) -> str:
        value = str(symbol).strip().upper()
        if not value or len(value) > 20 or not all(c.isalnum() or c in "-_" for c in value):
            raise QueryValidationError("symbol is invalid")
        return value

    @classmethod
    def _latest_date(cls, rows: Sequence[Mapping[str, Any]]) -> str | None:
        values = []
        for row in rows:
            for field in cls.DATE_FIELDS:
                value = row.get(field)
                if value is not None:
                    values.append(value.isoformat() if hasattr(value, "isoformat") else str(value))
                    break
        return max(values) if values else None

    @staticmethod
    def _null_profile(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in rows:
            for key, value in row.items():
                if value is None:
                    counts[key] = counts.get(key, 0) + 1
        return dict(sorted(counts.items()))

    @staticmethod
    def _associations(rows: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
        """Expose only correlation metadata, never raw payload or credentials."""
        fields = ("source_id", "dataset_id", "provenance_id", "execution_id", "snapshot_id")
        return {field: sorted({str(row[field]) for row in rows if row.get(field) not in (None, "")}) for field in fields}
