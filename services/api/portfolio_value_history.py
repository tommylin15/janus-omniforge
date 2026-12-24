"""Read-only historical portfolio valuation with persistent PG pre-aggregation."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from typing import Any

from packages.etf_catalog import looks_like_etf_code


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (TypeError, ValueError, InvalidOperation):
        return None


def _str_decimal(value: Any) -> str | None:
    number = _decimal(value)
    if number is None:
        return None
    if number == 0:
        return "0"
    return format(number.normalize(), "f")


def build_portfolio_value_history_point(
    day: str,
    version: int,
    change_version: int,
    snapshot_id: str,
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    """Build one daily point dict from a validated workspace_snapshots payload."""
    if not isinstance(payload, dict) or not isinstance(payload.get("positions"), list):
        return None
    day_iso = str(day)[:10]
    try:
        date.fromisoformat(day_iso)
    except ValueError:
        return None
    positions: list[dict[str, Any]] = []
    market = Decimal("0")
    cost = Decimal("0")
    partial = False
    other_currency = False
    for original in payload["positions"]:
        if not isinstance(original, dict):
            partial = True
            continue
        if str(original.get("currency") or "") != "TWD":
            other_currency = True
            continue
        symbol = str(original.get("symbol") or "").strip().upper()
        shares = _decimal(original.get("shares"))
        average_cost = _decimal(original.get("average_cost"))
        raw_value = _decimal(original.get("market_value"))
        valid_cost = (
            shares is not None and shares > 0
            and average_cost is not None and average_cost >= 0
        )
        valid_price = (
            original.get("price_status") == "available"
            and str(original.get("price_date") or "")[:10] == day_iso
            and raw_value is not None and raw_value >= 0
        )
        if not symbol or not valid_cost:
            partial = True
            continue
        holding_cost = shares * average_cost
        cost += holding_cost
        if not valid_price:
            partial = True
        else:
            market += raw_value
        positions.append({
            "symbol": symbol,
            "name": str(original.get("stock_name") or symbol)[:80],
            "instrument_kind": "ETF" if looks_like_etf_code(symbol) else "EQUITY",
            "market_value": _str_decimal(raw_value) if valid_price else None,
            "cost_basis": _str_decimal(holding_cost),
            "status": "available" if valid_price else "missing_price",
        })
    raw_cash = payload.get("cash")
    cash_balance: Decimal | None = None
    cash_status = "unavailable"
    if isinstance(raw_cash, dict):
        raw_status = str(raw_cash.get("cash_status") or "")
        raw_currency = str(raw_cash.get("currency") or "TWD")
        parsed_cash = _decimal(raw_cash.get("cash_balance"))
        if raw_status == "available" and raw_currency == "TWD" and parsed_cash is not None:
            cash_balance = parsed_cash
            cash_status = "available"
        elif raw_status == "not_configured":
            cash_status = "not_configured"
    return {
        "date": day_iso,
        "ledger_version": int(version),
        "change_version": int(change_version),
        "snapshot_id": str(snapshot_id or ""),
        "currency": "TWD",
        "market_value": None if partial else _str_decimal(market),
        "cost_basis": _str_decimal(cost),
        "cash_balance": _str_decimal(cash_balance) if cash_balance is not None else None,
        "cash_status": cash_status,
        "status": "partial" if partial else "available",
        "other_currency_excluded": other_currency,
        "positions": positions,
    }


def _collect_daily_points(
    snapshots: list[dict[str, Any]], *, start: date, end: date,
) -> list[dict[str, Any]]:
    chosen: dict[str, tuple[int, int, str, dict[str, Any]]] = {}
    for snapshot in snapshots:
        day = str(snapshot.get("valuation_date") or "")[:10]
        try:
            valued = date.fromisoformat(day)
        except ValueError:
            continue
        if not start <= valued <= end:
            continue
        raw = snapshot.get("payload")
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("positions"), list):
            continue
        try:
            version = int(snapshot.get("ledger_version") or payload.get("ledger_version") or 0)
        except (ValueError, TypeError):
            continue
        try:
            change_version = int(payload.get("change_version") or 0)
        except (ValueError, TypeError):
            change_version = 0
        snapshot_id = str(snapshot.get("snapshot_id") or "")
        order = (version, change_version, snapshot_id)
        previous = chosen.get(day)
        if previous is None or order > (previous[0], previous[1], previous[2]):
            chosen[day] = (version, change_version, snapshot_id, payload)

    points: list[dict[str, Any]] = []
    for day, (version, change_version, snapshot_id, payload) in sorted(chosen.items()):
        point = build_portfolio_value_history_point(
            day, version, change_version, snapshot_id, payload,
        )
        if point is not None:
            points.append(point)
    return points


def format_portfolio_value_history(
    points: list[dict[str, Any]],
    *,
    start: date,
    end: date,
    truncated: bool = False,
    source: str = "private_workspace_snapshots",
) -> dict[str, Any]:
    """Normalize in-memory point dicts or PostgreSQL rows to the API shape."""
    normalized: list[dict[str, Any]] = []
    for row in points:
        raw_day = row.get("date") or row.get("valuation_date")
        day = raw_day.isoformat() if isinstance(raw_day, date) else str(raw_day or "")[:10]
        raw_positions = row.get("positions")
        if raw_positions is None:
            raw_positions = row.get("positions_json")
        if isinstance(raw_positions, str):
            try:
                positions = json.loads(raw_positions)
            except (ValueError, TypeError):
                positions = []
        elif isinstance(raw_positions, list):
            positions = raw_positions
        else:
            positions = []
        status = str(row.get("status") or "partial")
        normalized.append({
            "date": day,
            "ledger_version": int(row.get("ledger_version") or 0),
            "currency": str(row.get("currency") or "TWD"),
            "market_value": None if status == "partial" and row.get("market_value") is None
                            else _str_decimal(row.get("market_value")),
            "cost_basis": _str_decimal(row.get("cost_basis")) or "0",
            "cash_balance": _str_decimal(row.get("cash_balance")),
            "cash_status": str(row.get("cash_status") or "unavailable"),
            "status": status,
            "other_currency_excluded": bool(row.get("other_currency_excluded", False)),
            "positions": positions,
        })
    valid_count = sum(point["status"] == "available" for point in normalized)
    return {
        "currency": "TWD",
        "points": normalized,
        "truncated": bool(truncated),
        "status": "partial" if truncated or any(p["status"] == "partial" for p in normalized)
                  else "available" if valid_count >= 2 else "insufficient_history",
        "coverage": "TWD_only",
        "source": source,
        "from": start.isoformat(),
        "through": end.isoformat(),
    }


def build_portfolio_value_history(
    snapshots: list[dict[str, Any]], *, start: date, end: date,
    truncated: bool = False,
) -> dict[str, Any]:
    """Project one genuine saved valuation per day, never backfill from today's quote."""
    points = _collect_daily_points(snapshots, start=start, end=end)
    return format_portfolio_value_history(
        points, start=start, end=end, truncated=truncated,
        source="private_workspace_snapshots",
    )


def load_portfolio_value_history(
    repository: Any,
    store: Any,
    user_id: Any,
    *,
    start: date,
    end: date,
    refresh_ttl_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read pre-aggregated daily history from PostgreSQL; scan Iceberg incrementally."""
    has_cache = all(
        callable(getattr(repository, name, None))
        for name in (
            "portfolio_value_history_state",
            "portfolio_value_history_daily_rows",
            "upsert_portfolio_value_history_daily",
        )
    )
    if not has_cache:
        saved = store.valuation_snapshots(user_id, start)
        return build_portfolio_value_history(
            saved["items"], start=start, end=end, truncated=saved["truncated"],
        )

    state = repository.portfolio_value_history_state(user_id)
    latest_ledger_fn = getattr(repository, "latest_ledger_version", None)
    change_version_fn = getattr(repository, "workspace_change_version", None)
    current_ledger = int(latest_ledger_fn(user_id)) if callable(latest_ledger_fn) else 0
    current_change = int(change_version_fn(user_id)) if callable(change_version_fn) else 0
    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    synced_from = state.get("synced_from") if state else None
    synced_through = state.get("synced_through") if state else None
    synced_ledger = int(state.get("synced_ledger_version") or 0) if state else 0
    synced_change = int(state.get("synced_change_version") or 0) if state else 0
    truncated = bool(state.get("truncated")) if state else False
    last_checked = state.get("last_checked_at") if state else None
    if isinstance(last_checked, datetime) and last_checked.tzinfo is None:
        last_checked = last_checked.replace(tzinfo=timezone.utc)

    if state is None or synced_from is None or start < synced_from:
        # Case A: initial backfill or expanding window earlier than cached history.
        saved = store.valuation_snapshots(user_id, start)
        points = _collect_daily_points(saved["items"], start=start, end=end)
        truncated = bool(saved["truncated"])
        repository.upsert_portfolio_value_history_daily(
            user_id,
            points,
            synced_from=start,
            synced_through=end,
            synced_ledger_version=current_ledger,
            synced_change_version=current_change,
            truncated=truncated,
        )
    else:
        tail_stale = (
            synced_through is None or synced_through < end
        ) and (
            last_checked is None
            or (now_utc - last_checked).total_seconds() >= refresh_ttl_seconds
        )
        if current_change > synced_change or current_ledger > synced_ledger or tail_stale:
            # Case B: incremental tail catch-up from synced_through (never full history).
            catchup_start = max(start, synced_through) if synced_through is not None else start
            saved = store.valuation_snapshots(user_id, catchup_start)
            points = _collect_daily_points(saved["items"], start=catchup_start, end=end)
            truncated = truncated or bool(saved["truncated"])
            repository.upsert_portfolio_value_history_daily(
                user_id,
                points,
                synced_through=end,
                synced_ledger_version=current_ledger,
                synced_change_version=current_change,
                truncated=truncated,
            )

    rows = repository.portfolio_value_history_daily_rows(user_id, start, end)
    return format_portfolio_value_history(
        rows, start=start, end=end, truncated=truncated,
        source="private_value_history_cache",
    )
