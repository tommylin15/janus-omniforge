"""Owner-scoped stock intraday and context (watchlist + dividend) API tests."""
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from uuid import UUID

from fastapi.testclient import TestClient

from services.api.app import create_app
from services.api.repository import PostgresWorkspaceRepository
from tests.test_portfolio_api_completeness import Repository, Store, auth


OWNER_A = UUID("00000000-0000-0000-0000-000000000001")
OWNER_B = UUID("00000000-0000-0000-0000-000000000002")


def _claims(sub: str, email: str):
    return {
        "iss": "https://accounts.google.com",
        "aud": "user-client",
        "sub": sub,
        "email": email,
        "email_verified": True,
        "exp": 1_900_000_000,
    }


def _client(repo):
    def verify(token, _aud):
        if token == "token-b":
            return _claims("google-b", "owner-b@example.com")
        return _claims("google-a", "owner-a@example.com")

    return TestClient(create_app(repo, Store(), verify, audience="user-client"))


def _auth_b():
    return {"Authorization": "Bearer token-b"}


def test_stock_intraday_enforces_owner_held_or_watched_boundary():
    repo = Repository()
    repo.resolve_user = lambda sub, email: OWNER_B if sub == "google-b" else OWNER_A
    repo.positions = lambda owner: (
        [{"symbol": "2330", "currency": "TWD", "shares": "1000"}]
        if owner == OWNER_A else []
    )
    repo.is_watchlisted_symbol = lambda owner, symbol: (
        owner == OWNER_A and symbol == "2327"
    )
    seen = []
    repo.stock_intraday_points = lambda symbol, trade_date=None: (
        seen.append(symbol) or [
            {"date": "2026-12-21T09:05:00+08:00", "value": "1050", "source": "shioaji_kbars"}
        ]
    )
    repo.official_previous_closes = lambda dates: {
        "2330": {"previous_close": "1040", "previous_close_date": "2026-12-18"},
        "2327": {"previous_close": "400", "previous_close_date": "2026-12-18"},
    }
    client = _client(repo)

    assert client.get("/api/v1/me/stocks/2330/intraday").status_code == 401
    assert client.get("/api/v1/me/stocks/2330!bad/intraday", headers=auth()).status_code == 422
    # Neither held nor watched by Owner A
    assert client.get("/api/v1/me/stocks/2382/intraday", headers=auth()).status_code == 404
    # Owner B cannot view Owner A's held or watched symbol
    assert client.get("/api/v1/me/stocks/2330/intraday", headers=_auth_b()).status_code == 404
    assert client.get("/api/v1/me/stocks/2327/intraday", headers=_auth_b()).status_code == 404

    held_res = client.get("/api/v1/me/stocks/2330/intraday", headers=auth())
    assert held_res.status_code == 200
    assert held_res.json()["symbol"] == "2330"
    assert held_res.json()["previous_close"] == "1040"
    assert held_res.json()["count"] == 1

    watched_res = client.get("/api/v1/me/stocks/2327/intraday", headers=auth())
    assert watched_res.status_code == 200
    assert watched_res.json()["symbol"] == "2327"
    assert watched_res.json()["previous_close"] == "400"
    assert seen == ["2330", "2327"]


def test_stock_context_isolates_owner_and_exposes_merged_dividends():
    repo = Repository()
    repo.resolve_user = lambda sub, email: OWNER_B if sub == "google-b" else OWNER_A
    repo.positions = lambda owner: (
        [{"symbol": "2330", "currency": "TWD", "shares": "1000"}]
        if owner == OWNER_A else []
    )
    repo.watchlist_item = lambda owner, symbol: (
        {
            "symbol": "2330",
            "tier": "A",
            "tier_confirmed": True,
            "target_price": Decimal("1200.50"),
            "sync_locked": True,
            "version": 4,
        }
        if owner == OWNER_A and symbol == "2330" else None
    )
    repo.is_watchlisted_symbol = lambda owner, symbol: owner == OWNER_A and symbol == "2330"
    repo.stock_dividends = lambda symbol: {
        "next_dividend": {
            "ex_date": "2027-03-11",
            "payment_date": "2027-04-08",
            "cash_dividend_per_share": "9.0",
            "stock_dividend_ratio": "0.1",
            "source_name": "TWSE",
            "days_until": 80,
        },
        "previous_dividend": {
            "ex_date": "2026-12-10",
            "payment_date": "2027-01-08",
            "cash_dividend_per_share": "7.0",
            "stock_dividend_ratio": "0",
            "source_name": "TWSE",
        },
    }
    client = _client(repo)

    assert client.get("/api/v1/me/stocks/2330/context").status_code == 401
    assert client.get("/api/v1/me/stocks/2330%20bad/context", headers=auth()).status_code == 422

    res_a = client.get("/api/v1/me/stocks/2330/context", headers=auth())
    assert res_a.status_code == 200
    body_a = res_a.json()
    assert body_a["watched"] is True
    assert body_a["watchlist_tier"] == "A"
    assert body_a["target_price"] == "1200.50"
    assert body_a["sync_locked"] is True
    assert body_a["watchlist_version"] == 4
    assert body_a["held"] is True
    assert body_a["can_view_intraday"] is True
    assert body_a["next_dividend"]["ex_date"] == "2027-03-11"
    assert body_a["next_dividend"]["days_until"] == 80
    assert body_a["previous_dividend"]["ex_date"] == "2026-12-10"

    res_b = client.get("/api/v1/me/stocks/2330/context", headers=_auth_b())
    assert res_b.status_code == 200
    body_b = res_b.json()
    assert body_b["watched"] is False
    assert body_b["watchlist_tier"] is None
    assert body_b["target_price"] is None
    assert body_b["sync_locked"] is False
    assert body_b["watchlist_version"] is None
    assert body_b["held"] is False
    assert body_b["can_view_intraday"] is False


class _FakeResult:
    def __init__(self, one=None, many=None):
        self._one = one
        self._many = many or []

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._many


class _FakeConn:
    def __init__(self, reg_exists: bool, rows: list[dict]):
        self.reg_exists = reg_exists
        self.rows = rows

    def execute(self, sql: str, params=()):
        if "to_regclass('control.corporate_actions')" in sql:
            return _FakeResult(one={"rel": "control.corporate_actions" if self.reg_exists else None})
        if "FROM control.corporate_actions" in sql:
            return _FakeResult(many=self.rows)
        raise AssertionError(f"unexpected SQL: {sql}")


def _repo_with_conn(reg_exists: bool, rows: list[dict]):
    repo = PostgresWorkspaceRepository.__new__(PostgresWorkspaceRepository)

    @contextmanager
    def fake_connection():
        yield _FakeConn(reg_exists, rows)

    repo._connection = fake_connection
    return repo


def test_stock_dividends_merges_same_ex_date_and_handles_missing_table():
    missing_repo = _repo_with_conn(False, [])
    assert missing_repo.stock_dividends("2330", today=date(2026, 12, 21)) == {
        "next_dividend": None,
        "previous_dividend": None,
        "history": [],
    }

    repo = _repo_with_conn(
        True,
        [
            {
                "ex_date": date(2027, 6, 15),
                "payment_date": date(2027, 7, 10),
                "action_type": "CASH_DIVIDEND",
                "cash_dividend_per_share": Decimal("10.0"),
                "stock_dividend_ratio": Decimal("0"),
                "source_name": "TWSE",
            },
            {
                "ex_date": date(2027, 3, 11),
                "payment_date": date(2027, 4, 9),
                "action_type": "CASH_DIVIDEND",
                "cash_dividend_per_share": Decimal("9.0"),
                "stock_dividend_ratio": Decimal("0"),
                "source_name": "TWSE",
            },
            {
                "ex_date": date(2027, 3, 11),
                "payment_date": None,
                "action_type": "STOCK_DIVIDEND",
                "cash_dividend_per_share": Decimal("0"),
                "stock_dividend_ratio": Decimal("0.1"),
                "source_name": "TWSE",
            },
            {
                "ex_date": date(2026, 12, 10),
                "payment_date": date(2027, 1, 8),
                "action_type": "CASH_DIVIDEND",
                "cash_dividend_per_share": Decimal("7.0"),
                "stock_dividend_ratio": Decimal("0"),
                "source_name": "TWSE",
            },
        ],
    )
    out = repo.stock_dividends("2330", today=date(2026, 12, 21))
    assert out["next_dividend"] == {
        "ex_date": "2027-03-11",
        "payment_date": "2027-04-09",
        "cash_dividend_per_share": "9.0",
        "stock_dividend_ratio": "0.1",
        "source_name": "TWSE",
        "days_until": 80,
    }
    assert out["previous_dividend"] == {
        "ex_date": "2026-12-10",
        "payment_date": "2027-01-08",
        "cash_dividend_per_share": "7.0",
        "stock_dividend_ratio": "0",
        "source_name": "TWSE",
    }
