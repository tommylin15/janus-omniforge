from datetime import datetime, timedelta
from uuid import UUID
from contextlib import nullcontext

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from services.api.app import create_app
from services.api.intraday_quotes import TAIPEI, value_holdings
from services.api.models import BrokerProfileIn
from services.api.quote_router import QuoteRouter
from services.api.repository import PostgresWorkspaceRepository, ConflictError
from tests.test_portfolio_api_completeness import Repository, Store, auth, USER_ID


class QuoteRepository(Repository):
    def __init__(self):
        self.saved = {}
        self.eod = {}

    def positions(self, owner):
        assert owner == USER_ID
        return [{'symbol':'2330','currency':'TWD','shares':'1','average_cost':'100','ledger_version':7}]

    def last_quotes(self, identities):
        return {s: dict(r) for s, r in self.saved.items() if s in identities}

    def save_last_quotes(self, quotes):
        self.saved.update(quotes)

    def eod_quotes(self, identities):
        return {s: dict(r) for s, r in self.eod.items() if s in identities}


def test_regular_session_same_day_provider_quote_skips_slow_eod_query():
    class Repository:
        def __init__(self):
            self.reads = []
        def last_quotes(self, identities):
            self.reads.append(("live", tuple(identities)))
            return {"2330": {
                "price": "170", "source": "shioaji",
                "quote_at": "2026-11-11T09:06:00+08:00",
                "received_at": "2026-11-11T09:06:05+08:00",
            }}
        def eod_quotes(self, identities):
            self.reads.append(("eod", tuple(identities)))
            raise AssertionError("same-session broker quote must not read slow EOD")

    repo = Repository()
    at = datetime(2026, 11, 11, 9, 6, 10, tzinfo=TAIPEI)
    result = QuoteRouter(repo, object()).read({"2330": {"market": "TWSE"}}, now=at)
    assert result["2330"]["price"] == "170"
    assert result["2330"]["state"] == "intraday"
    assert repo.reads == [("live", ("2330",))]


def test_last_success_survives_source_failure_and_new_router_instance():
    repository = QuoteRepository()
    at = (datetime.now(TAIPEI) - timedelta(seconds=10)).isoformat()
    class Source:
        fail = False
        def prices(self, identities):
            assert identities == {'2330': {'market': 'TWSE'}}
            if self.fail:
                raise RuntimeError('upstream unavailable')
            return {'2330': {'price': '100.25', 'quote_at': at},
                    '9999': {'price': '999', 'quote_at': at}}
    source = Source()
    identities = {'2330': {'market': 'TWSE'}}
    router = QuoteRouter(repository, source)
    assert router.read(identities) == {}
    router.refresh(identities)
    saved = router.read(identities)
    assert saved['2330']['received_at']
    assert saved['2330']['route_version'] == 'latest-price.v2'
    source.fail = True
    router.refresh(identities)
    assert QuoteRouter(repository, source).read(identities) == saved
    assert '9999' not in repository.saved


def test_router_preserves_actual_source_receipt_time():
    repository = QuoteRepository()
    receipts = []
    class Source:
        def prices(self, _):
            receipt = datetime.now(TAIPEI)
            receipts.append(receipt.isoformat())
            return {'2330': {'price':'100', 'quote_at':(receipt-timedelta(seconds=10)).isoformat(),
                             'received_at':receipt.isoformat()}}
    QuoteRouter(repository, Source()).refresh({'2330': {'market':'TWSE'}})
    assert repository.saved['2330']['received_at'] == receipts[0]


@pytest.mark.parametrize('price,at', [
    ('0', datetime.now(TAIPEI).isoformat()), ('NaN', datetime.now(TAIPEI).isoformat()),
    ('100', (datetime.now(TAIPEI) + timedelta(days=1)).isoformat()),
    ('100', '2026-10-05T10:00:00'), ('100', 'bad'),
])
def test_router_rejects_invalid_trade_without_overwriting_last_success(price, at):
    repository = QuoteRepository()
    repository.saved = {'2330': {'price': '99', 'quote_at': '2026-10-01T10:00:00+08:00'}}
    class Source:
        def prices(self, _): return {'2330': {'price': price, 'quote_at': at}}
    QuoteRouter(repository, Source()).refresh({'2330': {'market':'TWSE'}})
    assert repository.saved['2330']['price'] == '99'


def test_resolver_prefers_same_day_eod_and_uses_persistent_sixty_second_ttl():
    repository = QuoteRepository()
    now = datetime(2026, 10, 6, 10, 0, tzinfo=TAIPEI)
    calls = []
    class Source:
        def prices(self, identities):
            calls.append(tuple(sorted(identities)))
            return {'2330': {'price':'101', 'quote_at':now.isoformat(),
                             'received_at':now.isoformat()}}

    router = QuoteRouter(repository, Source())
    identities = {'2330': {'market':'TWSE', 'enabled':True}}
    prices, refresh = router.resolve(identities, refresh=True, now=now)
    assert refresh == {'status':'updated', 'requested':1, 'updated':1}
    assert prices['2330']['state'] == 'intraday'
    assert prices['2330']['price'] == '101'

    # Under 15 seconds the persisted DB receipt suppresses an upstream fetch.
    prices, refresh = router.resolve(
        identities, refresh=True, now=now + timedelta(seconds=14))
    assert refresh['requested'] == 0
    assert len(calls) == 1

    # A manual refresh has a 10-second hard throttle, not the normal 15-second TTL.
    _, refresh = router.resolve(
        identities, refresh=True, force=True, now=now + timedelta(seconds=11))
    assert refresh['requested'] == 1
    assert len(calls) == 2

    # Non-forced refresh resumes after 15 seconds from the prior fetch.
    _, refresh = router.resolve(
        identities, refresh=True, now=now + timedelta(seconds=27))
    assert refresh['requested'] == 1
    assert len(calls) == 3

    repository.eod['2330'] = {
        'price':'102', 'price_date':'2026-10-06',
        'received_at':'2026-10-06T14:30:00+08:00',
        'source':'core_ohlcv', 'is_final':True,
    }
    final = router.read(identities, now=datetime(2026, 10, 6, 14, 31, tzinfo=TAIPEI))
    assert final['2330']['price'] == '102'
    assert final['2330']['state'] == 'eod_final'
    assert final['2330']['is_final'] is True


def test_tpex_and_bond_etf_quotes_reach_exact_exchange_mis_dispatch():
    repository = QuoteRepository()
    now = datetime(2026, 10, 6, 10, 0, tzinfo=TAIPEI)
    calls = []
    class Source:
        def prices(self, identities):
            calls.append(set(identities))
            return {
                s: {"price": p, "previous_close": y,
                    "quote_at": now.isoformat(), "received_at": now.isoformat()}
                for s, p, y in [
                    ("00719B", "31.68", "31.63"),
                    ("00697B", "34.95", "34.90"),
                    ("6488", "200", "198"),
                ] if s in identities
            }
    identities = {
        "00719B": {"market": "TPEX", "enabled": True, "instrument_kind": "BOND_ETF"},
        "00697B": {"market": "TPEX", "enabled": True, "instrument_kind": "BOND_ETF"},
        "6488": {"market": "TPEX", "enabled": True},
        "7777": {"market": "UNKNOWN", "enabled": True},
        "00888B": {"market": "TPEX_UNVERIFIED", "enabled": False},
    }
    router = QuoteRouter(repository, Source())
    quote, refresh = router.resolve(identities, refresh=True, now=now)
    assert refresh == {"status": "updated", "requested": 3, "updated": 3}
    assert calls == [{"00719B", "00697B", "6488"}]
    for s in ("00719B", "00697B"):
        assert quote[s]["source"] == "twse_mis"
        assert quote[s]["state"] == "intraday"
        assert quote[s]["previous_close"] in ("31.63", "34.90")
    assert "7777" not in quote
    assert router.resolve(identities, refresh=True, now=now + timedelta(seconds=14))[1]["requested"] == 0
    assert router.resolve(identities, refresh=True, now=now + timedelta(seconds=15))[1]["requested"] == 3


def test_unverified_b_suffix_candidate_is_attempted_but_unknown_skipped():
    repository = QuoteRepository()
    now = datetime(2026, 10, 6, 10, 0, tzinfo=TAIPEI)
    requested = []
    class Source:
        def prices(self, identities):
            requested.append(set(identities))
            return {}
    result = QuoteRouter(repository, Source()).refresh(
        {"00719B": {"market": "TPEX_UNVERIFIED", "enabled": True},
         "00697B": {"market": "UNKNOWN", "enabled": True}},
        now=now,
    )
    assert requested == [{"00719B"}]
    assert result == {"status": "unavailable", "requested": 1, "updated": 0}


def test_profile_validation_forbids_owner_override_and_incomplete_cash():
    payload = dict(fee_discount_multiplier='0.6', minimum_fee='20', cash_strategy='balanced', expected_version=0)
    assert BrokerProfileIn(**payload).declared_cash is None
    for extra in ({'user_id': str(USER_ID)}, {'declared_cash': '100'},
                  {'cash_as_of':'2026-10-05'}, {'fee_discount_multiplier':'1.1'}, {'minimum_fee':'-1'}):
        with pytest.raises(ValidationError):
            BrokerProfileIn(**{**payload, **extra})


def test_profile_api_uses_authenticated_owner_and_rejects_unauthenticated_calls():
    class Profiles(QuoteRepository):
        def resolve_user(self, sub, email): return UUID(int=1 if sub == 'a' else 2)
        def broker_profile(self, owner): return {'version':0, 'owner':str(owner)}
        def save_broker_profile(self, owner, value, key): return {'version':1, 'owner':str(owner)}
    def verifier(token, audience):
        return {'iss':'https://accounts.google.com','aud':audience,'sub':token,
                'email':'owner@example.com','email_verified':True,'exp':1900000000}
    api = TestClient(create_app(Profiles(),Store(),verifier,audience='user-client'))
    assert api.get('/api/v1/me/broker-profile').status_code == 401
    a = api.get('/api/v1/me/broker-profile',headers={'Authorization':'Bearer a'}).json()
    b = api.get('/api/v1/me/broker-profile',headers={'Authorization':'Bearer b'}).json()
    assert a['owner'] != b['owner']
    payload = dict(fee_discount_multiplier='0.6',minimum_fee='20',cash_strategy='reserve',expected_version=0)
    assert api.put('/api/v1/me/broker-profile',json=payload,headers=auth()).status_code == 422
    response = api.put('/api/v1/me/broker-profile',json=payload,
        headers={'Authorization':'Bearer a','Idempotency-Key':'profile-1'})
    assert response.status_code == 200
    assert response.json()['owner'] == a['owner']


def test_missing_quote_is_explicit_and_upstream_failure_does_not_fail_db_read():
    repository = QuoteRepository()
    repository.latest_ledger_version = lambda owner: 7
    class Source:
        def prices(self, _): raise RuntimeError('unavailable')
    class Calendar:
        def setting(self, _): return {'value':{}}
    claims = {'iss':'https://accounts.google.com','aud':'user-client','sub':'a',
              'email':'owner@example.com','email_verified':True,'exp':1900000000}
    api = TestClient(create_app(repository,Store(),lambda *_:claims,audience='user-client',
                               quotes=Source(),admin_service=Calendar()))
    response = api.get('/api/v1/me/portfolio/quotes',headers=auth())
    assert response.status_code == 200
    assert response.json()['fallback'] == 'missing'
    assert response.json()['positions'][0]['market_price'] is None
    assert response.json()['items'][0]['aggregate_status'] == 'withheld'
    assert response.json()['refresh_status'] == 'blocked'
    assert api.get('/api/v1/me/portfolio/quotes').status_code == 401


def test_quote_read_does_not_scan_private_mart(monkeypatch):
    repository = QuoteRepository()
    repository.latest_ledger_version = lambda _: 7
    class NoMart:
        def mart(self, *_args, **_kwargs): raise AssertionError('quote path scanned Private Mart')
    claims = {'iss':'https://accounts.google.com','aud':'user-client','sub':'a',
              'email':'owner@example.com','email_verified':True,'exp':1900000000}
    monkeypatch.setenv('JANUS_MIS_QUOTES_ENABLED', 'false')
    api = TestClient(create_app(repository,NoMart(),lambda *_:claims,audience='user-client'))
    assert api.get('/api/v1/me/portfolio/quotes',headers=auth()).status_code == 200


def test_profile_repository_replays_original_revision_and_guards_conflicts():
    rows = []
    class Connection:
        result = None
        def execute(self, sql, params):
            self.result = None
            if 'SELECT user_id FROM private.users' in sql:
                self.result = {'user_id':params[0]}
            elif 'idempotency_key=%s' in sql:
                self.result = next((r for r in rows if r['user_id']==params[0] and r['key']==params[1]), None)
            elif 'MAX(version)' in sql:
                self.result = {'version':max((r['version'] for r in rows if r['user_id']==params[0]),default=0)}
            elif 'INSERT INTO private.broker_profile_revisions' in sql:
                self.result = {'user_id':params[0],'version':params[1],'key':params[-1], 'minimum_fee':params[3]}
                rows.append(self.result)
            return self
        def fetchone(self): return self.result
    repository = PostgresWorkspaceRepository('not-used')
    repository._connection = lambda: nullcontext(Connection())
    repository._next_change_version = lambda *_: 1
    repository._change = lambda *_: None
    payload = dict(fee_discount_multiplier='0.6',minimum_fee='20',cash_strategy='reserve',expected_version=0)
    first = repository.save_broker_profile(USER_ID,BrokerProfileIn(**payload),'first')
    second = repository.save_broker_profile(USER_ID,BrokerProfileIn(**{**payload,'expected_version':1,'minimum_fee':'10'}),'second')
    assert second['version'] == 2
    assert repository.save_broker_profile(USER_ID,BrokerProfileIn(**payload),'first') == first
    with pytest.raises(ConflictError):
        repository.save_broker_profile(USER_ID,BrokerProfileIn(**payload),'third')
    other = UUID(int=2)
    assert repository.save_broker_profile(other,BrokerProfileIn(**payload),'first')['version'] == 1
    assert len(rows) == 3


def test_owner_deletion_clears_profile_before_user_and_keeps_shared_quotes():
    statements = []
    class Connection:
        def execute(self, sql, params):
            statements.append((sql,params))
    repository = PostgresWorkspaceRepository('not-used')
    repository._connection = lambda: nullcontext(Connection())
    repository.complete_deletion(UUID(int=10),USER_ID)
    sql = [s for s,_ in statements]
    assert sql.index('DELETE FROM private.broker_profile_revisions WHERE user_id=%s') < sql.index('DELETE FROM private.users WHERE user_id=%s')
    assert all(params[0] == USER_ID for sql,params in statements[:-1]
               if sql != 'SELECT control.sync_stock_supplement_demand()')
    assert ('SELECT control.sync_stock_supplement_demand()',()) in statements
    assert not any('operational_last_quotes' in s for s in sql)
    for table in ('usage_preferences','usage_recent_events','usage_ingest_receipts','usage_user_feature_daily','usage_daily_sessions'):
        assert f'DELETE FROM private.{table} WHERE user_id=%s' in sql


def test_persisted_snapshot_never_fetches_mis_or_private_mart_and_is_owner_scoped(monkeypatch):
    repo = QuoteRepository()
    repo.saved["2330"] = {
        "price": "101.25",
        "quote_at": "2026-10-08T09:59:00+08:00",
        "received_at": "2026-10-08T09:59:00+08:00",
    }
    calls = []
    class ForbiddenSource:
        def prices(self, identities):
            calls.append(identities)
            raise AssertionError("snapshot endpoint must not call MIS")
    class NoMart:
        def mart(self, *_args, **_kwargs):
            raise AssertionError("snapshot endpoint must not query Private Mart")
    class Calendar:
        def setting(self, _):
            return {"value": {}}
    claims = {'iss':'https://accounts.google.com','aud':'user-client','sub':'a',
              'email':'owner@example.com','email_verified':True,'exp':1900000000}
    monkeypatch.setenv('JANUS_MIS_QUOTES_ENABLED', 'true')
    api = TestClient(create_app(repo,NoMart(),lambda *_:claims,audience='user-client',
                                quotes=ForbiddenSource(),admin_service=Calendar()))
    response = api.get('/api/v1/me/portfolio/snapshot',headers=auth())
    assert response.status_code == 200
    result = response.json()
    assert result['snapshot_kind'] == 'persisted_last_success'
    assert result['ledger_version'] == 7
    assert result['refresh_status'] == 'cache_only'
    assert result['positions'][0]['symbol'] == '2330'
    assert not calls
    assert api.get('/api/v1/me/portfolio/snapshot').status_code == 401


def test_persisted_snapshot_refuses_stale_ledger_version():
    repo = QuoteRepository()
    repo.latest_ledger_version = lambda _: 8
    claims = {'iss':'https://accounts.google.com','aud':'user-client','sub':'a',
              'email':'owner@example.com','email_verified':True,'exp':1900000000}
    api = TestClient(create_app(repo,Store(),lambda *_:claims,audience='user-client'))
    assert api.get('/api/v1/me/portfolio/snapshot',headers=auth()).status_code == 409


def test_admin_broker_profile_is_bound_to_same_google_subject_and_rejects_owner_override():
    class Profiles(QuoteRepository):
        def resolve_user(self, sub, email): return UUID(int=1 if sub == 'a' else 2)
        def broker_profile(self, owner): return {'version': 1, 'owner': str(owner), 'fee_discount_multiplier': '0.4'}
        def save_broker_profile(self, owner, value, key): return {'version': 2, 'owner': str(owner)}
    def verifier(token, audience):
        assert audience == 'admin-client'
        return {'iss': 'https://accounts.google.com', 'aud': 'admin-client', 'sub': token,
                'email': token+'@example.invalid', 'email_verified': True, 'exp': 1900000000}
    api = TestClient(create_app(Profiles(), Store(), audience='user-client', admin_audience='admin-client',
        admin_verifier=verifier, admin_emails=frozenset({'a@example.invalid', 'b@example.invalid'})))
    path = '/api/v1/admin/broker-profile'
    assert api.get(path).status_code == 401
    a = api.get(path, headers={'Authorization': 'Bearer a'}).json()
    b = api.get(path, headers={'Authorization': 'Bearer b'}).json()
    assert a['owner'] != b['owner']
    payload = dict(fee_discount_multiplier='0.4', minimum_fee='20', cash_strategy='balanced', expected_version=1)
    headers = {'Authorization': 'Bearer a', 'Idempotency-Key': 'admin-fees-1'}
    assert api.put(path, json={**payload, 'user_id': b['owner']}, headers=headers).status_code == 422
    result = api.put(path, json=payload, headers=headers)
    assert result.status_code == 200 and result.json()['owner'] == a['owner']


def test_trade_instrument_search_is_authenticated_and_accepts_one_character():
    repository = QuoteRepository()
    searches = []
    def search(query):
        searches.append(query)
        return [{'symbol': '00719B', 'stock_name': '元大美債1-3'}]
    repository.search_trade_instruments = search
    client = TestClient(create_app(repository, Store(), lambda *_: {
        'sub': 'google-a', 'email': 'owner@example.com', 'email_verified': True, 'exp': 1_900_000_000,
        'aud': 'user-client', 'iss': 'https://accounts.google.com',
    }, audience='user-client'))
    response = client.get('/api/v1/me/journal/instruments', params={'q': '元'}, headers={'Authorization': 'Bearer user'})
    assert response.status_code == 200
    assert response.json()['items'][0]['symbol'] == '00719B'
    assert searches == ['元']
    assert client.get('/api/v1/me/journal/instruments', params={'q': '元'}).status_code == 401
    first_use = client.get('/api/v1/me/journal/instruments', params={'q': ''}, headers={'Authorization': 'Bearer user'})
    assert first_use.status_code == 200
    assert first_use.json()['items'][0]['symbol'] == '00719B'
    assert searches == ['元', '']


def test_trade_instrument_search_imports_official_etf_and_reports_unavailable(monkeypatch):
    from datetime import date
    from packages.etf_catalog import EtfCatalogUnavailable, OfficialEtf
    import services.api.app as app_module

    repository = QuoteRepository()
    registered = []

    def search(query):
        return [dict(item) for item in registered if query in item['symbol'] or query in item['stock_name']]

    def register(identity):
        registered.append({
            'symbol': identity.symbol,
            'stock_name': identity.name,
            'market': identity.market,
            'enabled': True,
            'instrument_kind': 'ETF',
        })

    repository.search_trade_instruments = search
    repository.register_verified_etf = register
    client = TestClient(create_app(repository, Store(), lambda *_: {
        'sub': 'google-a', 'email': 'owner@example.com', 'email_verified': True, 'exp': 1_900_000_000,
        'aud': 'user-client', 'iss': 'https://accounts.google.com',
    }, audience='user-client'))

    monkeypatch.setattr(
        app_module,
        'find_official_etf',
        lambda sym: OfficialEtf('0056', '元大高股息', 'TWSE', date(2007, 12, 26), 'twse_openapi_etf') if sym == '0056' else None,
    )
    imported = client.get('/api/v1/me/journal/instruments', params={'q': '0056'}, headers={'Authorization': 'Bearer user'})
    assert imported.status_code == 200
    assert imported.json()['lookup_status'] == 'official_imported'
    assert imported.json()['items'][0]['symbol'] == '0056'

    def raise_unavailable(_):
        raise EtfCatalogUnavailable('upstream timeout')

    monkeypatch.setattr(app_module, 'find_official_etf', raise_unavailable)
    unavailable = client.get('/api/v1/me/journal/instruments', params={'q': '00919'}, headers={'Authorization': 'Bearer user'})
    assert unavailable.status_code == 200
    assert unavailable.json() == {'items': [], 'lookup_status': 'official_unavailable'}


def test_published_core_eod_does_not_claim_fresh_after_seven_days_or_in_the_future():
    repository = QuoteRepository()
    class NoSource:
        def prices(self, _): raise AssertionError("DB-only EOD test must never call MIS")
    router = QuoteRouter(repository, NoSource())
    identities = {"2330": {"market": "TWSE"}}
    now = datetime(2026, 10, 15, 15, 0, tzinfo=TAIPEI)
    repository.eod["2330"] = {"price": "100", "price_date": "2026-10-06",
                                "received_at": "2026-10-06T15:00:00+08:00"}
    old = router.read(identities, now=now)["2330"]
    assert old["state"] == "stale" and old["is_final"] is True
    assert old["price"] == "100"
    repository.eod["2330"]["price_date"] = "2026-10-16"
    # Future-dated official records cannot enter the owner's read model.
    assert "2330" not in router.read(identities, now=now)
    repository.eod["2330"]["price_date"] = "2026-10-14"
    assert router.read(identities, now=now)["2330"]["state"] == "eod_final"


def test_future_tpex_cache_cannot_be_counted_as_official_current_quote():
    repository = QuoteRepository()
    repository.saved["00719B"] = {
        "price": "31", "price_date": "2026-10-16",
        "source": "tpex_openapi_eod", "quote_at": "2026-10-16T13:30:00+08:00",
    }
    q = QuoteRouter(repository, object()).read(
        {"00719B": {"market": "TPEX"}}, now=datetime(2026, 10, 15, 15, 0, tzinfo=TAIPEI)
    )["00719B"]
    assert q["state"] == "stale"


def test_stale_mis_retains_latest_tick_for_indicative_portfolio_without_live_claim():
    repo = QuoteRepository()
    now = datetime(2026, 10, 16, 13, 12, tzinfo=TAIPEI)
    repo.saved["2330"] = {
        "price": "115", "quote_at": "2026-10-16T12:58:00+08:00",
        "received_at": "2026-10-16T12:58:03+08:00",
        "source": "twse_mis",
    }
    repo.eod["2330"] = {
        "price": "110", "price_date": "2026-10-15",
        "source": "core_ohlcv", "is_final": True,
    }
    quote = QuoteRouter(repo, object()).read({"2330": {"market": "TWSE"}}, now=now)["2330"]
    assert quote["price"] == "115"  # latest known 10/16 tick, not yesterday
    assert quote["price_date"] == "2026-10-16"
    assert quote["source"] == "twse_mis"
    assert quote["state"] == "stale" and quote["is_final"] is False

    repo.saved["00719B"] = {
        "price": "30", "price_date": "2026-10-15",
        "source": "tpex_openapi_eod",
    }
    prices = QuoteRouter(repo, object()).read(
        {"2330": {"market": "TWSE"}, "00719B": {"market": "TPEX"}}, now=now)
    rows = [
        {"symbol": "2330", "currency": "TWD", "shares": "1", "average_cost": "100"},
        {"symbol": "00719B", "currency": "TWD", "shares": "2", "average_cost": "32"},
    ]
    result = value_holdings(rows, prices, now)
    total = result["items"][0]
    assert total["aggregate_status"] == "withheld"
    assert total["reference_status"] == "available"
    assert total["reference_market_value"] == "175"
    assert total["reference_unrealized_pnl"] == "11"
    assert total["reference_price_dates"] == ["2026-10-15", "2026-10-16"]
    assert result["positions"][0]["reference_eligible"] is True
    assert result["positions"][0]["price_status"] == "stale"

    # Current session tick remains usable for display, but a mismatched
    # previous close or mixed quote dates must never be published as
    # a single official current-day PnL.
    repo.saved["2330"]["received_at"] = "2026-10-16T13:11:30+08:00"
    repo.saved["2330"]["quote_at"] = "2026-10-16T13:11:25+08:00"
    current = QuoteRouter(repo, object()).read(
        {"2330": {"market": "TWSE"}, "00719B": {"market": "TPEX"}}, now=now)
    assert current["2330"]["state"] == "intraday"
    mixed = value_holdings(rows, current, now)["items"][0]
    assert mixed["aggregate_status"] == "withheld"
    assert mixed["aggregate_missing_reason"] == "mixed_price_dates"


def test_eod_precedence_rejects_future_day_and_older_quote():
    repo = QuoteRepository()
    now = datetime(2026, 10, 16, 13, 12, tzinfo=TAIPEI)
    repo.saved["2330"] = {
        "price": "115", "quote_at": "2026-10-16T12:58:00+08:00",
        "received_at": "2026-10-16T12:58:03+08:00",
    }
    for date_string in ["2026-10-08", "2026-10-17"]:
        repo.eod["2330"] = {"price": "110", "price_date": date_string}
        out = QuoteRouter(repo, object()).read({"2330": {"market": "TWSE"}}, now=now)
        assert out["2330"]["state"] == "stale"
        assert out["2330"]["price"] == "115"


def test_index_15_second_ttl_and_independent_distributed_lane():
    from contextlib import contextmanager
    now = datetime(2026, 11, 12, 10, 0, tzinfo=TAIPEI)
    calls, lanes = [], []
    class Repo(QuoteRepository):
        @contextmanager
        def quote_refresh_guard(self):
            lanes.append("stocks")
            yield True
        @contextmanager
        def index_quote_refresh_guard(self):
            lanes.append("index")
            yield True
    class Source:
        def prices(self, identities):
            calls.append(tuple(identities))
            return {s: {"price":"100", "quote_at": now.isoformat(),
                        "received_at": now.isoformat()} for s in identities}
    repo = Repo()
    router = QuoteRouter(repo, Source())
    index = {"TAIEX": {"market": "TWSE_INDEX"}}
    stocks = {"2330": {"market": "TWSE"}}
    assert router.refresh({**index, **stocks}, now=now)["updated"] == 2
    assert calls == [("TAIEX",), ("2330",)] and lanes == ["index", "stocks"]
    assert router.refresh(index, now=now + timedelta(seconds=14))["status"] == "fresh"
    assert router.refresh(index, now=now + timedelta(seconds=15))["updated"] == 1
    assert router.refresh(stocks, now=now + timedelta(seconds=14))["status"] == "fresh"
    assert router.refresh(stocks, now=now + timedelta(seconds=15))["updated"] == 1
    assert router.refresh(index, force=True, now=now + timedelta(seconds=24))["status"] == "throttled"
    assert router.refresh(index, force=True, now=now + timedelta(seconds=25))["updated"] == 1
    assert calls == [("TAIEX",), ("2330",), ("TAIEX",), ("2330",), ("TAIEX",)]


def test_index_busy_does_not_block_equities_and_never_dispatches_duplicate():
    from contextlib import contextmanager
    class Repo(QuoteRepository):
        @contextmanager
        def index_quote_refresh_guard(self):
            yield False
        @contextmanager
        def quote_refresh_guard(self):
            yield True
    calls = []
    class Source:
        def prices(self, identities):
            calls.append(tuple(identities))
            return {}
    router = QuoteRouter(Repo(), Source())
    assert router.refresh({"TAIEX": {"market":"TWSE_INDEX"}})["status"] == "in_flight"
    assert calls == []
    router.refresh({"2330": {"market":"TWSE"}})
    assert calls == [("2330",)]


def test_index_failed_provider_attempt_is_bounded_without_faking_receipt():
    now = datetime(2026, 10, 6, 10, 0, tzinfo=TAIPEI)
    calls = []
    class Source:
        def prices(self, identities):
            calls.append(tuple(identities))
            return {}
    repo = QuoteRepository()
    router = QuoteRouter(repo, Source())
    index = {"TAIEX": {"market": "TWSE_INDEX"}}
    assert router.refresh(index, now=now)["status"] == "unavailable"
    assert router.refresh(index, now=now + timedelta(seconds=1))["status"] == "throttled"
    assert router.refresh(index, force=True, now=now + timedelta(seconds=9))["status"] == "throttled"
    assert router.refresh(index, force=True, now=now + timedelta(seconds=10))["status"] == "unavailable"
    assert repo.saved == {} and calls == [("TAIEX",), ("TAIEX",)]
