import json
from datetime import date

from services.api.portfolio_value_history import build_portfolio_value_history


def snapshot(day, positions, version=1, *, change_version=None, cash=None):
    payload = {"positions": positions, "ledger_version": version}
    if change_version is not None:
        payload["change_version"] = change_version
    if cash is not None:
        payload["cash"] = cash
    return {
        "valuation_date": day,
        "ledger_version": version,
        "snapshot_id": f"{day}/{version}/{change_version or 0}",
        "payload": json.dumps(payload),
    }


def position(symbol="2330", market="120", price_date="2026-10-20",
             status="available", currency="TWD"):
    return {
        "symbol": symbol, "stock_name": "台積電", "currency": currency,
        "shares": "2", "average_cost": "50", "market_value": market,
        "price_status": status, "price_date": price_date,
    }


def history(snapshots, *, truncated=False):
    return build_portfolio_value_history(
        snapshots, start=date(2026, 10, 1), end=date(2026, 10, 22),
        truncated=truncated)


def test_distinct_real_valuation_days_with_cost_and_value():
    result = history([
        snapshot("2026-10-20", [position()]),
        snapshot("2026-10-21", [position(market="130", price_date="2026-10-21")]),
    ])
    assert result["status"] == "available"
    assert [p["market_value"] for p in result["points"]] == ["120", "130"]
    assert [p["cost_basis"] for p in result["points"]] == ["100", "100"]
    assert result["points"][0]["positions"][0]["symbol"] == "2330"


def test_stale_price_withheld_not_assumed_zero():
    point = history([snapshot("2026-10-20", [position(status="stale")])])["points"][0]
    assert point["status"] == "partial"
    assert point["market_value"] is None
    assert point["positions"][0]["market_value"] is None
    assert point["cost_basis"] == "100"


def test_same_day_newer_ledger_version_and_no_mixed_currency_sum():
    point = history([
        snapshot("2026-10-20", [position()], version=1),
        snapshot("2026-10-20", [position(market="140"),
            position(symbol="AAPL", market="999", currency="USD")], version=3),
    ])["points"][0]
    assert point["ledger_version"] == 3
    assert point["market_value"] == "140"
    assert point["other_currency_excluded"] is True
    assert len(point["positions"]) == 1


def test_single_history_point_is_not_an_invented_line():
    result = history([snapshot("2026-10-20", [position()])])
    assert result["status"] == "insufficient_history"
    assert len(result["points"]) == 1


def test_missing_payload_and_truncation_are_not_full_success():
    result = history([
        {"valuation_date": "2026-10-20", "payload": "{broken"},
        snapshot("2026-10-20", [position()]),
    ], truncated=True)
    assert len(result["points"]) == 1
    assert result["status"] == "partial"
    assert result["truncated"] is True


def test_no_holdings_explicit_zero_not_missing():
    point = history([snapshot("2026-10-20", [])])["points"][0]
    assert point["status"] == "available"
    assert point["market_value"] == "0"
    assert point["cost_basis"] == "0"


def test_cash_position_included_when_available_in_snapshot():
    point = history([
        snapshot(
            "2026-10-20",
            [position()],
            cash={"cash_status": "available", "cash_balance": "50000", "currency": "TWD"},
        ),
    ])["points"][0]
    assert point["cash_balance"] == "50000"
    assert point["cash_status"] == "available"
    assert point["status"] == "available"


def test_cash_missing_or_not_configured_is_not_fabricated():
    result = history([
        snapshot("2026-10-20", [position()]),
        snapshot(
            "2026-10-21",
            [position(price_date="2026-10-21")],
            cash={"cash_status": "not_configured", "cash_balance": None, "currency": "TWD"},
        ),
    ])
    assert result["status"] == "available"
    first, second = result["points"]
    assert first["cash_balance"] is None
    assert first["cash_status"] == "unavailable"
    assert first["status"] == "available"
    assert second["cash_balance"] is None
    assert second["cash_status"] == "not_configured"
    assert second["status"] == "available"


def test_same_day_newer_change_version_picks_latest_cash():
    point = history([
        snapshot(
            "2026-10-20",
            [position()],
            version=1,
            change_version=2,
            cash={"cash_status": "available", "cash_balance": "10000", "currency": "TWD"},
        ),
        snapshot(
            "2026-10-20",
            [position()],
            version=1,
            change_version=5,
            cash={"cash_status": "available", "cash_balance": "25000", "currency": "TWD"},
        ),
    ])["points"][0]
    assert point["cash_balance"] == "25000"
    assert point["cash_status"] == "available"


def test_private_history_endpoint_enforces_owner_isolation():
    from uuid import UUID
    from fastapi.testclient import TestClient
    from services.api.app import create_app

    owners = {
        "alice": UUID("00000000-0000-0000-0000-000000000001"),
        "bob": UUID("00000000-0000-0000-0000-000000000002"),
    }

    class Repo:
        def resolve_user(self, sub, email):
            return owners[sub]

    class Store:
        def __init__(self):
            self.queries = []

        def valuation_snapshots(self, user_id, start):
            self.queries.append((user_id, start))
            return {"items": [], "truncated": False}

    def verify(token, audience):
        assert audience == "user-client"
        return {
            "iss": "https://accounts.google.com", "aud": "user-client",
            "sub": token.replace("Bearer ", ""),
            "email": "user@example.com", "email_verified": True,
            "exp": 1900000000,
        }

    store = Store()
    api = TestClient(create_app(Repo(), store, verify, audience="user-client"),
                     raise_server_exceptions=False)
    unauthenticated = api.get("/api/v1/me/portfolio/value-history?days=365")
    assert unauthenticated.status_code in (401, 403)
    assert store.queries == []
    for user, owner_id in owners.items():
        response = api.get("/api/v1/me/portfolio/value-history?days=365",
                           headers={"Authorization": f"Bearer {user}"})
        assert response.status_code == 200
        assert response.json()["status"] == "insufficient_history"
        assert store.queries[-1][0] == owner_id
    assert len(store.queries) == 2


def test_load_portfolio_value_history_uses_pg_cache_and_incremental_sync():
    from datetime import datetime, timezone
    from pathlib import Path
    from uuid import UUID
    from services.api.portfolio_value_history import load_portfolio_value_history

    owner = UUID("00000000-0000-0000-0000-000000000010")
    t0 = datetime(2026, 10, 22, 2, 0, tzinfo=timezone.utc)

    class CacheRepo:
        def __init__(self):
            self.state = None
            self.rows = {}
            self.ledger_version = 1
            self.change_version = 2

        def latest_ledger_version(self, user_id):
            assert user_id == owner
            return self.ledger_version

        def workspace_change_version(self, user_id):
            assert user_id == owner
            return self.change_version

        def portfolio_value_history_state(self, user_id):
            assert user_id == owner
            return dict(self.state) if self.state else None

        def portfolio_value_history_daily_rows(self, user_id, start, end):
            assert user_id == owner
            return [
                self.rows[d] for d in sorted(self.rows)
                if start <= date.fromisoformat(d) <= end
            ]

        def upsert_portfolio_value_history_daily(
            self, user_id, rows, *, synced_from=None, synced_through=None,
            synced_ledger_version=None, synced_change_version=None, truncated=None,
        ):
            assert user_id == owner
            for row in rows:
                self.rows[row["date"]] = dict(row)
            prev = self.state or {}
            self.state = {
                "synced_from": min(x for x in (prev.get("synced_from"), synced_from) if x is not None),
                "synced_through": max(x for x in (prev.get("synced_through"), synced_through) if x is not None),
                "synced_ledger_version": max(prev.get("synced_ledger_version", 0), synced_ledger_version or 0),
                "synced_change_version": max(prev.get("synced_change_version", 0), synced_change_version or 0),
                "truncated": prev.get("truncated", False) if truncated is None else truncated,
                "last_checked_at": t0,
            }

    class FakeStore:
        def __init__(self):
            self.calls = []
            self.all_snapshots = [
                snapshot("2026-09-10", [position(market="100", price_date="2026-09-10")], version=1, change_version=1),
                snapshot("2026-10-20", [position(market="120", price_date="2026-10-20")], version=1, change_version=2),
            ]

        def valuation_snapshots(self, user_id, start):
            assert user_id == owner
            self.calls.append(start)
            return {
                "items": [s for s in self.all_snapshots if date.fromisoformat(s["valuation_date"]) >= start],
                "truncated": False,
            }

    repo = CacheRepo()
    store = FakeStore()

    # 1. Cold cache backfill for [2026-10-01 .. 2026-10-22]
    r1 = load_portfolio_value_history(
        repo, store, owner, start=date(2026, 10, 1), end=date(2026, 10, 22), now=t0,
    )
    assert store.calls == [date(2026, 10, 1)]
    assert r1["source"] == "private_value_history_cache"
    assert [p["date"] for p in r1["points"]] == ["2026-10-20"]

    # 2. Warm cache hit -> zero Iceberg reads
    r2 = load_portfolio_value_history(
        repo, store, owner, start=date(2026, 10, 1), end=date(2026, 10, 22), now=t0,
    )
    assert store.calls == [date(2026, 10, 1)]
    assert [p["market_value"] for p in r2["points"]] == ["120"]

    # 3. Cash updated (change_version advances) -> incremental tail catch-up from synced_through only
    repo.change_version = 3
    store.all_snapshots.append(
        snapshot("2026-10-22", [position(market="130", price_date="2026-10-22")],
                 version=1, change_version=3,
                 cash={"cash_status": "available", "cash_balance": "50000", "currency": "TWD"})
    )
    r3 = load_portfolio_value_history(
        repo, store, owner, start=date(2026, 10, 1), end=date(2026, 10, 22), now=t0,
    )
    assert store.calls == [date(2026, 10, 1), date(2026, 10, 22)]
    assert [p["date"] for p in r3["points"]] == ["2026-10-20", "2026-10-22"]
    assert r3["points"][-1]["cash_balance"] == "50000"

    # 4. Expand window earlier -> backfill from new earlier start
    r4 = load_portfolio_value_history(
        repo, store, owner, start=date(2026, 9, 1), end=date(2026, 10, 22), now=t0,
    )
    assert store.calls == [date(2026, 10, 1), date(2026, 10, 22), date(2026, 9, 1)]
    assert [p["date"] for p in r4["points"]] == ["2026-09-10", "2026-10-20", "2026-10-22"]

    # 5. Migration 085 registration & rollback sanity
    root = Path(__file__).resolve().parents[1]
    up_sql = (root / "infra/postgres/migrations/085_portfolio_value_history_daily.sql").read_text(encoding="utf-8")
    down_sql = (root / "infra/postgres/migrations/rollback/085_portfolio_value_history_daily_down.sql").read_text(encoding="utf-8")
    assert "085_portfolio_value_history_daily" in up_sql
    assert "private.portfolio_value_history_daily" in up_sql
    assert "private.portfolio_value_history_state" in up_sql
    assert "DROP TABLE IF EXISTS private.portfolio_value_history_daily" in down_sql
    assert "DROP TABLE IF EXISTS private.portfolio_value_history_state" in down_sql
    assert "085_portfolio_value_history_daily" in (root / "scripts/gcp/analysis_schema_bootstrap.py").read_text(encoding="utf-8")
    assert "085_portfolio_value_history_daily" in (root / ".github/workflows/serving-schema-migration-dev.yml").read_text(encoding="utf-8")


def test_private_pipeline_write_through_guards_non_uuid_owner():
    from unittest.mock import Mock
    from uuid import UUID
    from services.api.private_pipeline import PrivatePipeline

    # Non-UUID mock owner (mirrors test_unified_batch_flow.py) must not raise ValueError
    mock_repo = Mock()
    mock_store = Mock()
    pipeline = PrivatePipeline(mock_repo, mock_store, lambda *_: {})
    pipeline._write_prepared({
        "user_id": "owner-a",
        "valuation_date": "2026-10-23",
        "ledger_version": 4,
        "ledger": [],
        "watchlist": [],
        "profile": None,
        "marts": {"mart_user_positions": []},
        "risk": {},
    })
    mock_repo.upsert_portfolio_value_history_daily.assert_not_called()

    # Valid UUID owner writes through to daily cache
    owner = UUID("00000000-0000-0000-0000-000000000020")
    calls = []

    class Repo:
        def upsert_portfolio_value_history_daily(self, user_id, rows, **kwargs):
            calls.append((user_id, rows, kwargs))

    pipeline_real = PrivatePipeline(Repo(), Mock(), lambda *_: {})
    pipeline_real._write_prepared({
        "user_id": str(owner),
        "valuation_date": "2026-10-23",
        "ledger_version": 4,
        "change_version": 7,
        "ledger": [],
        "watchlist": [],
        "profile": None,
        "marts": {"mart_user_positions": []},
        "risk": {},
    })
    assert len(calls) == 1
    assert calls[0][0] == owner
    assert calls[0][1][0]["date"] == "2026-10-23"
    assert calls[0][2]["synced_through"] == date(2026, 10, 23)
    assert calls[0][2]["synced_ledger_version"] == 4
    assert calls[0][2]["synced_change_version"] == 7


def test_upsert_portfolio_value_history_daily_never_passes_null_truncated():
    from contextlib import contextmanager
    from uuid import UUID
    from services.api.repository import PostgresWorkspaceRepository

    executed = []

    class FakeConn:
        def execute(self, sql, params):
            executed.append((sql, params))

    repo = PostgresWorkspaceRepository.__new__(PostgresWorkspaceRepository)

    @contextmanager
    def fake_conn():
        yield FakeConn()

    repo._connection = fake_conn  # type: ignore[method-assign]
    owner = UUID("00000000-0000-0000-0000-000000000030")
    repo.upsert_portfolio_value_history_daily(
        owner,
        [{"date": "2026-12-28", "ledger_version": 5, "change_version": 2, "cost_basis": None}],
        synced_through=date(2026, 12, 28),
        synced_ledger_version=5,
        synced_change_version=2,
        truncated=None,
    )
    assert len(executed) == 2
    daily_sql, daily_params = executed[0]
    state_sql, state_params = executed[1]
    assert "portfolio_value_history_daily" in daily_sql
    assert daily_params[7] == "0"
    assert "portfolio_value_history_state" in state_sql
    assert state_params[5] is False  # NOT NULL boolean column never receives None
    assert state_params[6] is False  # explicit truncated flag is False -> preserves existing on conflict

