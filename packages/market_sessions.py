"""Verified TWSE/TPEx non-trading sessions used for market session filtering.

The 2026 scheduled closures are approved in
infra/postgres/migrations/029_twse_2026_holiday_overrides.sql (plus 2026-10-23
verified typhoon shutdown for both exchanges).
The 2027 (ROC 116) scheduled weekday closures are approved in
infra/postgres/migrations/087_twse_2027_holiday_overrides.sql (19 weekday
closures; 242 trading days).
This is a feature-calendar filter only: never rewrite canonical OHLCV or
benchmark source rows. Unverified closures in later years must not be guessed.
"""
from __future__ import annotations

from datetime import date

CLOSED_2026 = frozenset({
    "2026-01-01", "2026-02-12", "2026-02-13",
    "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18",
    "2026-02-19", "2026-02-20", "2026-02-27", "2026-02-28",
    "2026-04-03", "2026-04-04", "2026-04-05", "2026-04-06",
    "2026-05-01", "2026-06-19", "2026-09-25", "2026-09-28",
    "2026-10-09", "2026-10-10", "2026-10-23", "2026-10-25",
    "2026-10-26", "2026-12-25",
})

CLOSED_2027 = frozenset({
    "2027-01-01",
    "2027-02-02", "2027-02-03", "2027-02-04", "2027-02-05",
    "2027-02-08", "2027-02-09", "2027-02-10",
    "2027-03-01",
    "2027-04-05", "2027-04-06",
    "2027-04-30",
    "2027-06-09",
    "2027-09-15",
    "2027-09-28",
    "2027-10-11",
    "2027-10-25",
    "2027-12-24",
    "2027-12-31",
})

CLOSED_DAYS = CLOSED_2026 | CLOSED_2027


def verified_stock_market_day(value: str) -> bool:
    """Reject only the verified 2026-2027 closures and ordinary weekends.

    A benchmark on a closed market date is not a trading-day observation.
    This must not create stock prices, shift the PIT cutoff, or relax the
    >=100 symbol same-market denominator. Source rows remain unmodified.
    """
    try:
        day = date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return False
    return day.weekday() < 5 and day.isoformat() not in CLOSED_DAYS
