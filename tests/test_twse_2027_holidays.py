from datetime import date, timedelta
from pathlib import Path

from packages.market_sessions import CLOSED_2027, verified_stock_market_day


def test_2027_twse_verified_trading_days_count_and_boundaries() -> None:
    assert len(CLOSED_2027) == 19
    d = date(2027, 1, 1)
    trading_days = []
    while d.year == 2027:
        if verified_stock_market_day(d.isoformat()):
            trading_days.append(d.isoformat())
        d += timedelta(days=1)
    assert len(trading_days) == 242
    # New Year's Day closed; Jan 4 opens
    assert not verified_stock_market_day("2027-01-01")
    assert verified_stock_market_day("2027-01-04")
    # Lunar New Year: Feb 1 last trading day, Feb 2-10 closed (incl. settlement-only 2/2-2/3), Feb 11 opens
    assert verified_stock_market_day("2027-02-01")
    for closed_day in ("2027-02-02", "2027-02-03", "2027-02-04", "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10"):
        assert not verified_stock_market_day(closed_day)
    assert verified_stock_market_day("2027-02-11")
    # Year-end: Dec 30 last trading day, Dec 31 observed holiday for 2028-01-01 Saturday
    assert verified_stock_market_day("2027-12-30")
    assert not verified_stock_market_day("2027-12-31")


def test_migration_087_files_allowlists_and_bootstrap_parse() -> None:
    root = Path(__file__).parents[1]
    up_sql = (root / "infra/postgres/migrations/087_twse_2027_holiday_overrides.sql").read_text(encoding="utf-8")
    down_sql = (root / "infra/postgres/migrations/rollback/087_twse_2027_holiday_overrides_down.sql").read_text(encoding="utf-8")

    assert "-- PHASE: control-prepare" in up_sql
    assert "-- PHASE: acceptance" in up_sql
    assert "087_twse_2027_holiday_overrides" in up_sql
    assert "DELETE FROM control.schema_migrations WHERE version = '087_twse_2027_holiday_overrides'" in down_sql
    for day in CLOSED_2027:
        assert f"'{day}'" in up_sql
        assert f"'{day}'" in down_sql

    # Verify analysis_schema_bootstrap.py split contract matches cleanly
    cleaned = "\n".join(
        line for line in up_sql.splitlines()
        if not line.strip().startswith(("\\set", "BEGIN;", "COMMIT;", "SET ROLE ")) and line.strip() != "RESET ROLE;"
    ).strip()
    prepare, rest = cleaned.split("-- PHASE: acceptance", 1)
    checks, record = rest.split("INSERT INTO control.schema_migrations", 1)
    assert "UPDATE control.admin_settings" in prepare
    assert "SELECT" in checks and "= 19" in checks
    assert "'087_twse_2027_holiday_overrides'" in record

    assert "087_twse_2027_holiday_overrides" in (root / "scripts/gcp/analysis_schema_bootstrap.py").read_text(encoding="utf-8")
    assert "087_twse_2027_holiday_overrides" in (root / ".github/workflows/serving-schema-migration-dev.yml").read_text(encoding="utf-8")
