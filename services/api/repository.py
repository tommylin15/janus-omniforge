"""Bounded PostgreSQL operations for the private workspace."""

from __future__ import annotations

import calendar
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
import queue
from typing import Any, Iterator
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from .models import AnalysisFeedbackIn, InvestmentProfileIn, LedgerEventIn, LedgerType, NoteIn, WatchlistIn, WatchlistSyncIn
from .watchlist_sync import sync_watchlist as _sync_watchlist_impl


class ConflictError(ValueError): pass
class NotFoundError(ValueError): pass
class OversellError(ValueError): pass


class PostgresWorkspaceRepository:
    @staticmethod
    def _sync_supplement_demand(connection: Any) -> None:
        if os.getenv('JANUS_STOCK_SUPPLEMENT_ENABLED', 'true').lower() == 'true':
            connection.execute('SELECT control.sync_stock_supplement_demand()',())

    def reserve_supplement_dispatch(self) -> bool:
        if os.getenv('JANUS_STOCK_SUPPLEMENT_ENABLED', 'true').lower() != 'true':
            return False
        with self._connection() as connection:
            return connection.execute("""UPDATE control.stock_supplement_dispatch SET reserved_at=now()
                WHERE singleton AND (reserved_at IS NULL OR reserved_at<now()-interval '35 minutes')
                  AND EXISTS(SELECT 1 FROM control.stock_supplement_requests
                    WHERE demanded AND status IN ('pending','partial') AND next_attempt_at<=now())
                RETURNING singleton"""
            ).fetchone() is not None

    def __init__(self, dsn: str, *, max_pool_size: int = 8) -> None:
        if not dsn.strip():
            raise ValueError("PRIVATE_DATABASE_URL is required")
        self.dsn = dsn
        self._pool: queue.LifoQueue[Any] = queue.LifoQueue(maxsize=max(1, max_pool_size))
        self._has_corporate_actions_table = False

    def _acquire_connection(self) -> Any:
        import psycopg
        from psycopg.rows import dict_row

        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                return psycopg.connect(
                    self.dsn,
                    connect_timeout=5,
                    sslmode="require",
                    row_factory=dict_row,
                )
            if not getattr(conn, "closed", True):
                return conn

    def _release_connection(self, connection: Any, *, broken: bool = False) -> None:
        if broken or getattr(connection, "closed", True):
            try:
                connection.close()
            except Exception:
                pass
            return
        try:
            self._pool.put_nowait(connection)
        except queue.Full:
            try:
                connection.close()
            except Exception:
                pass

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        connection = self._acquire_connection()
        broken = False
        try:
            with connection.transaction():
                yield connection
        except Exception:
            broken = True
            raise
        finally:
            self._release_connection(connection, broken=broken)

    def resolve_user(self, google_sub: str, email: str) -> UUID:
        with self._connection() as connection:
            row = connection.execute(
                """INSERT INTO private.users(user_id, google_sub, display_email)
                   VALUES (%s, %s, %s)
                   ON CONFLICT (google_sub) DO UPDATE SET display_email=EXCLUDED.display_email, updated_at=now()
                   RETURNING user_id""",
                (uuid4(), google_sub, email),
            ).fetchone()
            return row["user_id"]

    def user_id_for_email(self, email: str) -> UUID:
        normalized = email.strip().lower()
        if not normalized:
            raise NotFoundError("user email is required")
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT user_id FROM private.users
                   WHERE lower(display_email)=%s
                   ORDER BY user_id
                   LIMIT 2""",
                (normalized,),
            ).fetchall()
        if len(rows) != 1:
            raise NotFoundError("user email does not resolve uniquely")
        return rows[0]["user_id"]

    def create_mcp_oauth_code(self, code_hash: str, value: dict[str, Any], expires_at: int) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO private.mcp_oauth_codes
                   (code_hash,user_id,client_id,redirect_uri,resource,scope,code_challenge,expires_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s))""",
                (code_hash, value["user_id"], value["client_id"], value["redirect_uri"], value["resource"],
                 value["scope"], value["challenge"], expires_at),
            )

    def consume_mcp_oauth_code(self, code_hash: str, now: int) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                """UPDATE private.mcp_oauth_codes
                   SET consumed_at=now()
                   WHERE code_hash=%s AND consumed_at IS NULL AND expires_at > to_timestamp(%s)
                   RETURNING user_id,client_id,redirect_uri,resource,scope,code_challenge""",
                (code_hash, now),
            ).fetchone()
            return dict(row) if row else None

    def create_mcp_oauth_refresh_token(self, token_hash: str, value: dict[str, Any], expires_at: int) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO private.mcp_oauth_refresh_tokens
                   (token_hash,user_id,client_id,resource,scope,expires_at)
                   VALUES (%s,%s,%s,%s,%s,to_timestamp(%s))""",
                (token_hash, value["user_id"], value["client_id"], value["resource"], value["scope"], expires_at),
            )

    def rotate_mcp_oauth_refresh_token(self, old_hash: str, new_hash: str, client_id: str,
                                      resource: str, now: int, expires_at: int) -> dict[str, Any] | None:
        with self._connection() as connection:
            row = connection.execute(
                """UPDATE private.mcp_oauth_refresh_tokens
                   SET token_hash=%s,issued_at=to_timestamp(%s),expires_at=to_timestamp(%s)
                   WHERE token_hash=%s AND client_id=%s AND resource=%s
                     AND revoked_at IS NULL AND expires_at > to_timestamp(%s)
                   RETURNING user_id,client_id,resource,scope""",
                (new_hash, now, expires_at, old_hash, client_id, resource, now),
            ).fetchone()
            return dict(row) if row else None

    def revoke_mcp_oauth_refresh_token(self, token_hash: str, client_id: str) -> None:
        with self._connection() as connection:
            connection.execute(
                """UPDATE private.mcp_oauth_refresh_tokens SET revoked_at=now()
                   WHERE token_hash=%s AND client_id=%s AND revoked_at IS NULL""",
                (token_hash, client_id),
            )

    def require_owned_trade(self, user_id: UUID, event_id: UUID | None) -> None:
        with self._connection() as connection: self._require_owned_trade(connection,user_id,event_id)

    def add_ledger(self, user_id: UUID, value: LedgerEventIn, key: str) -> dict[str, Any]:
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            existing = connection.execute(
                "SELECT * FROM private.ledger_events WHERE user_id=%s AND idempotency_key=%s", (user_id, key)
            ).fetchone()
            if existing:
                fields = value.model_dump(exclude={'expected_ledger_version', 'expected_broker_profile_version', 'fee', 'tax'})
                if existing['event_action'] != 'ORIGINAL' or any(existing.get(name) != item for name, item in fields.items()):
                    raise ConflictError('交易冪等鍵已用於不同內容')
                return self._ledger_result(connection, user_id, existing)
            value, fee_rule = self._automatic_ledger_charges(connection, user_id, value)
            if value.expected_ledger_version is not None:
                version = connection.execute("SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s", (user_id,)).fetchone()['version']
                if version != value.expected_ledger_version:
                    raise ConflictError("交易版本已變更，請重新試算")
            version = self._next_version(connection, user_id)
            row = connection.execute(
                """INSERT INTO private.ledger_events
                   (event_id,user_id,ledger_version,event_action,event_type,trade_date,symbol,shares,price,cash_amount,fee,tax,currency,memo,idempotency_key,fee_rule_snapshot)
                   VALUES (%s,%s,%s,'ORIGINAL',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) RETURNING *""",
                (uuid4(), user_id, version, value.event_type, value.trade_date, value.symbol, value.shares,
                 value.price, value.cash_amount, value.fee, value.tax, value.currency, value.memo, key, json.dumps(fee_rule)),
            ).fetchone()
            self._change(connection, user_id, self._next_change_version(connection,user_id), "ledger", row["event_id"], None)
            self._mark_pending_dividends_stale(connection, user_id, value.symbol, value.trade_date)
            result = self._ledger_result(connection, user_id, row)
            connection.execute("SELECT private.refresh_current_positions(%s)", (user_id,))
            self._sync_supplement_demand(connection)
            return result

    def _symbol_events(self, connection: Any, user_id: UUID, symbol: str) -> list[dict[str, Any]]:
        events = connection.execute(
            "SELECT * FROM private.ledger_events WHERE user_id=%s AND symbol=%s "
            "ORDER BY trade_date,ledger_version LIMIT 10001", (user_id, symbol),
        ).fetchall()
        if len(events) > 10000:
            raise ConflictError("此個股交易超過即時計算範圍，需先完成有界重建")
        return events

    def _ledger_result(self, connection: Any, user_id: UUID, row: dict[str, Any]) -> dict[str, Any]:
        from .trade_calculation import transaction_result
        events = self._symbol_events(connection, user_id, row['symbol'])
        result = transaction_result(events, row, valuation_date=max(event['trade_date'] for event in events))
        return {**dict(row), 'transaction_result': result}

    def preview_ledger(self, user_id: UUID, value: LedgerEventIn) -> dict[str, Any]:
        from .trade_calculation import transaction_result
        with self._connection() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            version = connection.execute("SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s", (user_id,)).fetchone()['version']
            if value.expected_ledger_version is not None and value.expected_ledger_version != version:
                raise ConflictError("交易版本已變更，請重新試算")
            events = self._symbol_events(connection, user_id, value.symbol)
            value, fee_rule = self._automatic_ledger_charges(connection, user_id, value, lock=False)
            profile_version = fee_rule.get('broker_profile_version', 0)
        event = {**value.model_dump(), 'event_id': 'preview', 'event_action': 'ORIGINAL', 'user_id': user_id, 'ledger_version': version + 1}
        return {**transaction_result([*events, event], event, valuation_date=max(row['trade_date'] for row in [*events, event])),
                'preview': True, 'based_on_ledger_version': version,
                'broker_profile_version': profile_version, 'fee_tax_rule_version': fee_rule['rule_version'],
                'fee': value.fee, 'tax': value.tax, 'fee_rule_snapshot': fee_rule}

    def _automatic_ledger_charges(self, connection: Any, user_id: UUID, value: LedgerEventIn, *, lock=True):
        from .trade_fees import automatic_charges
        if lock:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f'broker-profile:{user_id}',))
        profile = connection.execute(
            "SELECT * FROM private.broker_profile_revisions WHERE user_id=%s ORDER BY version DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if value.expected_broker_profile_version is not None and value.expected_broker_profile_version != (profile['version'] if profile else 0):
            raise ConflictError('券商設定已變更，請重新試算')
        try:
            fee, tax, rule = automatic_charges(value, profile)
        except ValueError as error:
            raise ConflictError(str(error)) from error
        return value.model_copy(update={'fee': fee, 'tax': tax}), rule

    def correct_ledger(self, user_id: UUID, event_id: UUID, expected: int, value: LedgerEventIn, key: str) -> dict[str, Any]:
        with self._connection() as connection:
            return self._correct_ledger(connection, user_id, event_id, expected, value, key)

    def _correct_ledger(self, connection: Any, user_id: UUID, event_id: UUID, expected: int, value: LedgerEventIn, key: str) -> dict[str, Any]:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(str(event_id),))
        repeated=connection.execute("SELECT * FROM private.ledger_events WHERE user_id=%s AND idempotency_key=%s",(user_id,key)).fetchone()
        if repeated:
            fields = value.model_dump(exclude={'expected_ledger_version', 'expected_broker_profile_version', 'fee', 'tax'})
            if (repeated['event_action'] != 'REPLACEMENT' or repeated['replaces_event_id'] != event_id
                    or any(repeated.get(name) != item for name, item in fields.items())):
                raise ConflictError('交易更正冪等鍵已用於不同內容')
            return self._ledger_result(connection, user_id, repeated)
        value, fee_rule = self._automatic_ledger_charges(connection, user_id, value)
        original = connection.execute(
            "SELECT * FROM private.ledger_events WHERE user_id=%s AND event_id=%s", (user_id, event_id)
        ).fetchone()
        if not original:
            raise NotFoundError("ledger event not found")
        if original["record_version"] != expected:
            raise ConflictError("ledger event version changed")
        if connection.execute("SELECT 1 FROM private.ledger_events WHERE user_id=%s AND reverses_event_id=%s", (user_id, event_id)).fetchone():
            raise ConflictError("ledger event was already corrected")
        if value.expected_ledger_version is not None:
            version = connection.execute("SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s", (user_id,)).fetchone()['version']
            if version != value.expected_ledger_version:
                raise ConflictError("交易版本已變更，請重新試算")
        reversal_version = self._next_version(connection, user_id)
        reversal_id = uuid4()
        connection.execute(
            """INSERT INTO private.ledger_events
               (event_id,user_id,ledger_version,event_action,event_type,trade_date,symbol,shares,price,cash_amount,fee,tax,currency,memo,idempotency_key,reverses_event_id)
               VALUES (%s,%s,%s,'REVERSAL',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (reversal_id,user_id,reversal_version,original["event_type"],original["trade_date"],original["symbol"],original["shares"],
             original["price"],original["cash_amount"],original["fee"],original["tax"],original["currency"],original["memo"],f"reversal:{uuid4()}",event_id),
        )
        version = self._next_version(connection, user_id)
        row = connection.execute(
            """INSERT INTO private.ledger_events
               (event_id,user_id,ledger_version,event_action,event_type,trade_date,symbol,shares,price,cash_amount,fee,tax,currency,memo,idempotency_key,replaces_event_id,fee_rule_snapshot)
               VALUES (%s,%s,%s,'REPLACEMENT',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) RETURNING *""",
            (uuid4(),user_id,version,value.event_type,value.trade_date,value.symbol,value.shares,value.price,value.cash_amount,
             value.fee,value.tax,value.currency,value.memo,key,event_id,json.dumps(fee_rule)),
        ).fetchone()
        self._change(connection, user_id, self._next_change_version(connection,user_id), "ledger", reversal_id, None)
        self._change(connection, user_id, self._next_change_version(connection,user_id), "ledger", row["event_id"], None)
        self._mark_pending_dividends_stale(connection, user_id, original["symbol"], original["trade_date"])
        self._mark_pending_dividends_stale(connection, user_id, value.symbol, value.trade_date)
        if original['symbol'] != value.symbol:
            self._ledger_result(connection, user_id, original)
        result = self._ledger_result(connection, user_id, row)
        connection.execute("SELECT private.refresh_current_positions(%s)", (user_id,))
        self._sync_supplement_demand(connection)
        return result

    def reprice_ledger_fees(self, user_id: UUID, *, expected_ledger_version: int, expected_profile_version: int, apply=False):
        """One owner's bounded repair; immutable originals and all corrections share one transaction."""
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f'ledger:{user_id}',))
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f'broker-profile:{user_id}',))
            version = connection.execute(
                "SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s",
                (user_id,),
            ).fetchone()['version']
            if version != expected_ledger_version:
                raise ConflictError('交易版本已變更，請重新預覽費稅更正')
            rows = connection.execute(
                "SELECT e.* FROM private.ledger_events e WHERE e.user_id=%s AND e.event_action<>'REVERSAL' "
                "AND NOT EXISTS (SELECT 1 FROM private.ledger_events r WHERE r.user_id=e.user_id AND r.reverses_event_id=e.event_id) "
                "ORDER BY e.trade_date,e.ledger_version LIMIT 501", (user_id,),
            ).fetchall()
            if len(rows) > 500:
                raise ConflictError('費稅更正超過單次受控範圍')
            changes = []
            for row in rows:
                value = LedgerEventIn(**{name: row[name] for name in
                    ('event_type', 'trade_date', 'symbol', 'shares', 'price', 'cash_amount', 'currency', 'memo')},
                    expected_broker_profile_version=expected_profile_version)
                computed, rule = self._automatic_ledger_charges(connection, user_id, value)
                if (row['fee'], row['tax']) != (computed.fee, computed.tax):
                    changes.append((row, computed, rule))
            result = {
                'status': 'applied' if apply else 'preview', 'effective_events': len(rows),
                'corrections': len(changes), 'based_on_ledger_version': version,
                'broker_profile_version': expected_profile_version,
                'fee_delta': sum((value.fee-row['fee'] for row, value, _ in changes), Decimal(0)),
                'tax_delta': sum((value.tax-row['tax'] for row, value, _ in changes), Decimal(0)),
            }
            if apply:
                for row, value, rule in changes:
                    self._correct_ledger(connection, user_id, row['event_id'], row['record_version'], value,
                                         f"auto-fees-v1:{row['event_id']}:{expected_profile_version}")
                result['ledger_version'] = version + 2 * len(changes)
            return result

    def reverse_ledger(self, user_id: UUID, event_id: UUID, expected: int, key: str) -> dict[str, Any]:
        """Void one effective ledger event by appending a reversal-only event."""
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(str(event_id),))
            repeated=connection.execute(
                "SELECT * FROM private.ledger_events WHERE user_id=%s AND idempotency_key=%s",
                (user_id,key),
            ).fetchone()
            if repeated:
                if repeated["event_action"]=="REVERSAL" and repeated["reverses_event_id"]==event_id:
                    return dict(repeated)
                raise ConflictError("ledger reversal idempotency key was reused")
            original=connection.execute(
                "SELECT * FROM private.ledger_events WHERE user_id=%s AND event_id=%s",
                (user_id,event_id),
            ).fetchone()
            if not original:
                raise NotFoundError("ledger event not found")
            if original["event_action"]=="REVERSAL":
                raise ConflictError("ledger reversal cannot be reversed")
            if original["record_version"]!=expected:
                raise ConflictError("ledger event version changed")
            if connection.execute(
                "SELECT 1 FROM private.ledger_events WHERE user_id=%s AND reverses_event_id=%s",
                (user_id,event_id),
            ).fetchone():
                raise ConflictError("ledger event was already reversed")

            if original["event_type"] in (LedgerType.BUY,LedgerType.STOCK_DIV):
                active=connection.execute(
                    """SELECT e.event_type,e.shares
                       FROM private.ledger_events e
                       WHERE e.user_id=%s AND e.symbol=%s AND e.event_id<>%s
                         AND e.event_action<>'REVERSAL'
                         AND NOT EXISTS (
                           SELECT 1 FROM private.ledger_events r
                           WHERE r.user_id=e.user_id
                             AND r.event_action='REVERSAL'
                             AND r.reverses_event_id=e.event_id
                         )
                       ORDER BY e.trade_date,e.ledger_version""",
                    (user_id,original["symbol"],event_id),
                ).fetchall()
                running=Decimal("0")
                for row in active:
                    if row["event_type"] in (LedgerType.BUY,LedgerType.STOCK_DIV):
                        running+=Decimal(str(row["shares"] or 0))
                    elif row["event_type"]==LedgerType.SELL:
                        running-=Decimal(str(row["shares"] or 0))
                    if running<0:
                        raise OversellError("reversal would leave a sell without enough shares")

            reversal_version=self._next_version(connection,user_id)
            reversal_id=uuid4()
            row=connection.execute(
                """INSERT INTO private.ledger_events
                   (event_id,user_id,ledger_version,event_action,event_type,trade_date,symbol,shares,price,cash_amount,fee,tax,currency,memo,idempotency_key,reverses_event_id)
                   VALUES (%s,%s,%s,'REVERSAL',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   RETURNING *""",
                (reversal_id,user_id,reversal_version,original["event_type"],original["trade_date"],original["symbol"],
                 original["shares"],original["price"],original["cash_amount"],original["fee"],original["tax"],
                 original["currency"],original["memo"],key,event_id),
            ).fetchone()
            self._change(connection,user_id,self._next_change_version(connection,user_id),"ledger",reversal_id,None)
            self._mark_pending_dividends_stale(connection, user_id, original["symbol"], original["trade_date"])
            connection.execute("SELECT private.refresh_current_positions(%s)",(user_id,))
            self._sync_supplement_demand(connection)
            return dict(row)

    def ledger_history(self, user_id: UUID, symbol: str | None, year: int | None, limit: int = 200) -> list[dict[str, Any]]:
        clauses, values = ["user_id=%s"], [user_id]
        if symbol:
            clauses.append("symbol=%s"); values.append(symbol)
        if year:
            clauses.append("trade_date >= %s AND trade_date < %s"); values.extend((date(year, 1, 1), date(year + 1, 1, 1)))
        values.append(min(limit, 200))
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                f"SELECT * FROM private.ledger_events WHERE {' AND '.join(clauses)} ORDER BY ledger_version DESC LIMIT %s", values
            ).fetchall()]

    def stock_identities(self, symbols: set[str]) -> dict[str, dict[str, Any]]:
        requested=sorted({str(symbol).upper() for symbol in symbols if str(symbol).strip()})
        if not requested: return {}
        with self._connection() as connection:
            rows=connection.execute(
                """SELECT sm.symbol,sm.name,sm.market,sm.enabled,ip.instrument_kind
                   FROM control.stock_master sm
                   LEFT JOIN control.official_instrument_identity_provenance ip
                     ON ip.symbol=sm.symbol
                   WHERE sm.symbol = ANY(%s) ORDER BY sm.symbol""",
                (requested,),
            ).fetchall()
        return {str(row["symbol"]):dict(row) for row in rows}

    def stock_industries(self, symbols: set[str]) -> dict[str, dict[str, Any]]:
        requested = sorted({str(symbol).upper() for symbol in symbols if str(symbol).strip()})
        if not requested:
            return {}
        with self._connection() as connection:
            reg = connection.execute(
                "SELECT to_regclass('publication.stock_company_profiles') AS tbl"
            ).fetchone()
            if not reg or not reg.get("tbl"):
                return {}
            rows = connection.execute(
                """SELECT symbol, industry_code, industry_name
                   FROM publication.stock_company_profiles
                   WHERE symbol = ANY(%s)""",
                (requested,),
            ).fetchall()
        return {str(row["symbol"]).upper(): dict(row) for row in rows}

    def latest_ledger_version(self, user_id: UUID) -> int:
        with self._connection() as connection:
            return connection.execute(
                "SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s",
                (user_id,),
            ).fetchone()["version"]

    def positions(self, user_id: UUID) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM private.current_positions WHERE user_id=%s ORDER BY symbol", (user_id,)
            ).fetchall()]

    def ledger_for_fast_pnl(self, user_id: UUID) -> list[dict[str, Any]]:
        """Bounded, owner-only ledger projection: no market prices or Iceberg reads."""
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                """SELECT user_id,event_id,ledger_version,event_action,event_type,
                          trade_date,symbol,currency,shares,price,cash_amount,fee,tax,
                          reverses_event_id,replaces_event_id
                   FROM private.ledger_events WHERE user_id=%s
                   ORDER BY trade_date,ledger_version LIMIT 20001""",
                (user_id,),
            ).fetchall()]

    def annual_pnl(self, user_id: UUID, year: int) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM private.annual_pnl WHERE user_id=%s AND year=%s ORDER BY currency", (user_id, year)
            ).fetchall()]

    def analysis_feedback(self, user_id: UUID, execution_id: UUID, scope_type: str, scope_id: str) -> dict[str, Any] | None:
        with self._connection() as connection:
            row=connection.execute(
                """SELECT analysis_execution_id,scope_type,scope_id,feedback,reason,version,updated_at
                   FROM private.analysis_feedback
                   WHERE user_id=%s AND analysis_execution_id=%s AND scope_type=%s AND scope_id=%s""",
                (user_id,execution_id,scope_type,scope_id),
            ).fetchone()
            return dict(row) if row else None

    def analysis_feedback_export(self, user_id: UUID) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                """SELECT analysis_execution_id,scope_type,scope_id,feedback,reason,version,updated_at
                   FROM private.analysis_feedback WHERE user_id=%s ORDER BY updated_at,feedback_id""",
                (user_id,),
            ).fetchall()]

    def save_analysis_feedback(self, user_id: UUID, value: AnalysisFeedbackIn, key: str) -> dict[str, Any]:
        with self._connection() as connection:
            target=connection.execute(
                """SELECT deterministic_hash FROM publication.feedback_analysis_targets
                   WHERE execution_id=%s AND scope_type=%s AND scope_id=%s""",
                (value.analysis_execution_id,value.scope_type,value.scope_id),
            ).fetchone()
            if not target: raise NotFoundError("analysis result not found")
            repeated=connection.execute(
                "SELECT * FROM private.analysis_feedback WHERE user_id=%s AND idempotency_key=%s",
                (user_id,key),
            ).fetchone()
            if repeated:
                if (repeated["analysis_execution_id"],repeated["scope_type"],repeated["scope_id"],
                    repeated["feedback"],repeated["reason"]) != (
                    value.analysis_execution_id,value.scope_type,value.scope_id,value.feedback,value.reason):
                    raise ConflictError("feedback idempotency key was reused")
                return dict(repeated)
            row=connection.execute(
                """INSERT INTO private.analysis_feedback(
                       feedback_id,user_id,analysis_execution_id,scope_type,scope_id,analysis_hash,
                       feedback,reason,idempotency_key)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT(user_id,analysis_execution_id,scope_type,scope_id) DO UPDATE
                     SET feedback=EXCLUDED.feedback,reason=EXCLUDED.reason,
                         analysis_hash=EXCLUDED.analysis_hash,idempotency_key=EXCLUDED.idempotency_key,
                         version=private.analysis_feedback.version+1,updated_at=now()
                   RETURNING *""",
                (uuid4(),user_id,value.analysis_execution_id,value.scope_type,value.scope_id,
                 target["deterministic_hash"],value.feedback,value.reason,key),
            ).fetchone()
            return dict(row)

    def add_note(self, user_id: UUID, value: NoteIn, key: str, artifact_ref: str, note_id: UUID | None = None) -> dict[str, Any]:
        with self._connection() as connection:
            replay=self._mutation(connection,user_id,key)
            existing = connection.execute("SELECT * FROM private.note_index WHERE user_id=%s AND note_id=%s", (user_id,replay["entity_id"])).fetchone() if replay else None
            if existing: return dict(existing)
            self._require_owned_trade(connection,user_id,value.trade_event_id)
            note_id, version = note_id or uuid4(), 1
            row = connection.execute(
                """INSERT INTO private.note_index(note_id,user_id,current_version,symbol,trade_event_id,needs_follow_up,artifact_ref,idempotency_key)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (note_id,user_id,version,value.symbol,value.trade_event_id,value.needs_follow_up,artifact_ref,key),
            ).fetchone()
            change_version = self._next_change_version(connection, user_id)
            self._change(connection,user_id,change_version,"note",note_id,artifact_ref)
            self._record_mutation(connection,user_id,key,"note",note_id)
            return dict(row)

    def revise_note(self, user_id: UUID, note_id: UUID, expected: int, value: NoteIn, key: str, artifact_ref: str) -> dict[str, Any]:
        with self._connection() as connection:
            replay=self._mutation(connection,user_id,key)
            repeated=connection.execute("SELECT * FROM private.note_index WHERE user_id=%s AND note_id=%s",(user_id,replay["entity_id"])).fetchone() if replay else None
            if repeated: return dict(repeated)
            self._require_owned_trade(connection,user_id,value.trade_event_id)
            row=connection.execute("SELECT * FROM private.note_index WHERE user_id=%s AND note_id=%s FOR UPDATE",(user_id,note_id)).fetchone()
            if not row: raise NotFoundError("note not found")
            if row["current_version"] != expected: raise ConflictError("note version changed")
            updated = connection.execute(
                """UPDATE private.note_index SET current_version=current_version+1,symbol=%s,trade_event_id=%s,needs_follow_up=%s,
                   artifact_ref=%s,idempotency_key=%s,updated_at=now() WHERE user_id=%s AND note_id=%s RETURNING *""",
                (value.symbol,value.trade_event_id,value.needs_follow_up,artifact_ref,key,user_id,note_id),
            ).fetchone()
            change_version = self._next_change_version(connection,user_id)
            self._change(connection,user_id,change_version,"note",note_id,artifact_ref)
            self._record_mutation(connection,user_id,key,"note",note_id)
            return dict(updated)

    def notes(self, user_id: UUID, symbol: str | None = None) -> list[dict[str, Any]]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM private.note_index WHERE user_id=%s AND (%s::text IS NULL OR symbol=%s) ORDER BY updated_at DESC LIMIT 200",
                (user_id,symbol,symbol),
            ).fetchall()
            return [dict(row) for row in rows]

    def is_watchlisted_symbol(self, user_id: UUID, symbol: str) -> bool:
        """Fast owner authorization for a single *active* watched ticker."""
        with self._connection() as connection:
            return connection.execute(
                "SELECT 1 FROM private.watchlist WHERE user_id=%s AND symbol=%s "
                "AND active LIMIT 1", (user_id, symbol),
            ).fetchone() is not None

    def watchlist_item(self, user_id: UUID, symbol: str) -> dict[str, Any] | None:
        """Return a single active watchlist row for this owner, or None."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT symbol, tier, tier_confirmed, target_price, sync_locked, version "
                "FROM private.watchlist WHERE user_id=%s AND symbol=%s AND active LIMIT 1",
                (user_id, symbol),
            ).fetchone()
            return dict(row) if row is not None else None

    def stock_dividends(self, symbol: str, *, today: date | None = None) -> dict[str, Any]:
        """Return merged next/previous and recent official corporate actions for a symbol."""
        cutoff = today or datetime.now(ZoneInfo("Asia/Taipei")).date()
        empty = {"next_dividend": None, "previous_dividend": None, "history": []}
        with self._connection() as connection:
            if not getattr(self, "_has_corporate_actions_table", False):
                reg = connection.execute(
                    "SELECT to_regclass('control.corporate_actions') AS rel"
                ).fetchone()
                reg_val = (reg.get("rel") if isinstance(reg, dict) else reg[0]) if reg is not None else None
                if not reg_val:
                    return empty
                self._has_corporate_actions_table = True
            rows = connection.execute(
                "SELECT ex_date, payment_date, action_type, cash_dividend_per_share, "
                "stock_dividend_ratio, source_name "
                "FROM control.corporate_actions WHERE symbol=%s "
                "ORDER BY ex_date DESC LIMIT 40",
                (symbol,),
            ).fetchall()
        if not rows:
            return empty
        merged: dict[date, dict[str, Any]] = {}
        for raw in rows:
            item = dict(raw)
            ex_d = item.get("ex_date")
            if isinstance(ex_d, str):
                ex_d = date.fromisoformat(ex_d[:10])
            if not isinstance(ex_d, date):
                continue
            pay_d = item.get("payment_date")
            if isinstance(pay_d, str) and pay_d.strip():
                pay_d = date.fromisoformat(pay_d[:10])
            elif not isinstance(pay_d, date):
                pay_d = None
            bucket = merged.setdefault(ex_d, {
                "ex_date": ex_d,
                "payment_date": None,
                "cash_dividend_per_share": Decimal("0"),
                "stock_dividend_ratio": Decimal("0"),
                "sources": [],
            })
            if pay_d is not None and bucket["payment_date"] is None:
                bucket["payment_date"] = pay_d
            action_type = str(item.get("action_type") or "")
            if action_type == "CASH_DIVIDEND":
                bucket["cash_dividend_per_share"] += Decimal(str(item.get("cash_dividend_per_share") or 0))
            elif action_type == "STOCK_DIVIDEND":
                bucket["stock_dividend_ratio"] += Decimal(str(item.get("stock_dividend_ratio") or 0))
            src = str(item.get("source_name") or "").strip()
            if src and src not in bucket["sources"]:
                bucket["sources"].append(src)

        def serialize(bucket: dict[str, Any], *, include_days: bool = False) -> dict[str, Any]:
            out = {
                "ex_date": bucket["ex_date"].isoformat(),
                "payment_date": bucket["payment_date"].isoformat() if bucket["payment_date"] else None,
                "cash_dividend_per_share": str(bucket["cash_dividend_per_share"]),
                "stock_dividend_ratio": str(bucket["stock_dividend_ratio"]),
                "source_name": "、".join(bucket["sources"]) if bucket["sources"] else "",
            }
            if include_days:
                out["days_until"] = (bucket["ex_date"] - cutoff).days
            return out

        upcoming = sorted(d for d in merged if d >= cutoff)
        past = sorted((d for d in merged if d < cutoff), reverse=True)
        history = [serialize(merged[d]) for d in sorted(merged.keys(), reverse=True)[:15]]
        return {
            "next_dividend": serialize(merged[upcoming[0]], include_days=True) if upcoming else None,
            "previous_dividend": serialize(merged[past[0]]) if past else None,
            "history": history,
        }

    def watchlist(self, user_id: UUID) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                """SELECT w.*,s.name AS stock_name,
                   price.payload_json->>'close' AS market_price,
                   price.payload_json->>'trade_date' AS price_date,
                   previous.payload_json->>'close' AS previous_close,
                   previous.payload_json->>'trade_date' AS previous_close_date,
                   CASE WHEN price.payload_json IS NULL THEN 'missing' ELSE 'persisted' END AS price_status,
                   EXISTS(SELECT 1 FROM private.current_positions p
                          WHERE p.user_id=w.user_id AND p.symbol=w.symbol AND p.shares>0) AS held,
                   (SELECT count(*) FROM private.note_index n
                    WHERE n.user_id=w.user_id AND n.symbol=w.symbol AND n.needs_follow_up) AS pending_note_count,
                   EXISTS(
                     SELECT 1 FROM control.market_universe_members m
                     WHERE m.symbol=w.symbol AND s.market IN ('TWSE','TPEX') AND m.version=(
                       SELECT version FROM control.market_universe_versions
                       WHERE effective_from<=now() ORDER BY effective_from DESC LIMIT 1)
                   ) AS in_market
                   FROM private.watchlist w LEFT JOIN control.stock_master s ON s.symbol=w.symbol
                   -- Restrict price reads to the Owner's actual symbols.
                   -- The full-market latest View performs a global DISTINCT ON.
                   LEFT JOIN LATERAL (
                     SELECT r.payload_json,r.sort_at
                     FROM publication.stock_serving_recent r
                     WHERE r.symbol=w.symbol AND r.dataset_id='ohlcv'
                     ORDER BY r.sort_at DESC LIMIT 1
                   ) price ON true
                   LEFT JOIN LATERAL (
                     SELECT r.payload_json FROM publication.stock_serving_recent r
                     WHERE r.symbol=w.symbol AND r.dataset_id='ohlcv' AND r.sort_at<price.sort_at
                     ORDER BY r.sort_at DESC LIMIT 1
                   ) previous ON true
                   WHERE w.user_id=%s AND w.active
                   ORDER BY w.sort_order,w.symbol""",
                (user_id,),
            ).fetchall()]

    def watchlist_recent_ohlcv(self, symbols: set[str], limit_per_symbol: int = 80) -> dict[str, list[dict[str, Any]]]:
        """Batch-fetch recent OHLCV bars (oldest -> newest) for watchlist 3-indicator voting."""
        clean_symbols = sorted({str(sym).strip().upper() for sym in symbols if str(sym).strip()})
        if not clean_symbols:
            return {}
        limit = max(1, min(int(limit_per_symbol), 120))
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT t.symbol, t.payload_json
                   FROM unnest(%s::text[]) AS u(symbol)
                   JOIN LATERAL (
                       SELECT r.symbol, r.payload_json, r.sort_at
                       FROM publication.stock_serving_recent r
                       WHERE r.symbol = u.symbol AND r.dataset_id = 'ohlcv'
                       ORDER BY r.sort_at DESC
                       LIMIT %s
                   ) t ON true
                   ORDER BY t.symbol, t.sort_at ASC""",
                (clean_symbols, limit),
            ).fetchall()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            sym = str(row["symbol"]).upper()
            payload = row["payload_json"]
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    continue
            if isinstance(payload, dict):
                grouped.setdefault(sym, []).append(payload)
        return grouped

    def search_watchlist_stocks(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        query = query.strip()
        if not query:
            return []
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                """SELECT s.symbol,s.name AS stock_name,s.market,
                          COALESCE(ip.instrument_kind,'EQUITY') AS instrument_kind
                   FROM control.stock_master s
                   LEFT JOIN control.official_instrument_identity_provenance ip
                     ON ip.symbol=s.symbol
                   WHERE s.market IN ('TWSE','TPEX') AND s.enabled
                     AND (EXISTS(
                       SELECT 1 FROM control.market_universe_members m
                       WHERE m.symbol=s.symbol AND m.version=(
                         SELECT version FROM control.market_universe_versions
                         WHERE effective_from<=now() ORDER BY effective_from DESC LIMIT 1)
                     ) OR ip.instrument_kind IN ('ETF','BOND_ETF'))
                   AND (strpos(lower(s.symbol),lower(%s))>0 OR strpos(s.name,%s)>0)
                   ORDER BY (lower(s.symbol)=lower(%s)) DESC,s.symbol LIMIT %s""",
                (query, query, query, min(limit, 20)),
            ).fetchall()]

    def search_trade_instruments(self, query: str) -> list[dict[str, Any]]:
        # New owners can select from the shared master without prior holdings.
        # A blank query provides a bounded starter list, not a fake portfolio.
        query = query.strip()
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                """SELECT sm.symbol,sm.name AS stock_name,sm.market,sm.enabled,
                          COALESCE(ip.instrument_kind,'EQUITY') AS instrument_kind
                   FROM control.stock_master sm
                   LEFT JOIN control.official_instrument_identity_provenance ip
                     ON ip.symbol=sm.symbol
                   WHERE sm.market IN ('TWSE','TPEX') AND sm.enabled
                   AND (%s='' OR strpos(lower(sm.symbol),lower(%s))>0 OR strpos(sm.name,%s)>0)
                   ORDER BY (lower(sm.symbol)=lower(%s)) DESC,
                            (strpos(sm.name,%s)=1) DESC,sm.symbol LIMIT 20""",
                (query, query, query, query, query),
            ).fetchall()]

    def register_verified_etf(self, identity: Any) -> None:
        """Only the official-code resolver is allowed to reach the bounded DB function."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT control.register_verified_etf(%s,%s,%s,%s,%s) AS accepted",
                (identity.symbol, identity.name, identity.market, identity.listed_on, identity.source_id),
            ).fetchone()
            if not row or row["accepted"] is not True:
                raise ConflictError("verified ETF registration was rejected")

    def investment_profile(self, user_id: UUID) -> dict[str, Any]:
        with self._connection() as connection:
            row=connection.execute("""SELECT risk_tolerance,investment_horizon,primary_goal,minimum_cash_ratio,
                                      ai_context_opt_in,version,updated_at
                                      FROM private.investment_profiles WHERE user_id=%s""",(user_id,)).fetchone()
            return dict(row) if row else {"risk_tolerance":None,"investment_horizon":None,"primary_goal":None,
                "minimum_cash_ratio":None,"ai_context_opt_in":False,"version":0,"updated_at":None}

    @contextmanager
    def _quote_refresh_guard(self, key):
        """Nonblocking distributed quote singleflight with PG session lock."""
        with self._connection() as connection:
            acquired = bool(connection.execute(
                "SELECT pg_try_advisory_lock(hashtext(%s)) AS acquired", (key,),
            ).fetchone()["acquired"])
            try:
                yield acquired
            finally:
                if acquired:
                    connection.execute(
                        "SELECT pg_advisory_unlock(hashtext(%s))", (key,),
                    )

    def quote_refresh_guard(self):
        return self._quote_refresh_guard("janus-shared-live-quotes-v1")

    def index_quote_refresh_guard(self):
        return self._quote_refresh_guard("janus-taiex-live-quotes-v1")

    def last_quotes(self, identities) -> dict[str, dict[str, Any]]:
        if not identities:
            return {}
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM control.operational_last_quotes WHERE symbol=ANY(%s)",
                (sorted(identities),)).fetchall()
            return {row['symbol']: {**dict(row), 'price': str(row['price']),
                    'quote_at': row['quote_at'].isoformat(),
                    'received_at': row['received_at'].isoformat()} for row in rows}

    def eod_quotes(self, identities) -> dict[str, dict[str, Any]]:
        if not identities:
            return {}
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT selected.symbol,latest.sort_at,latest.payload_json
                   FROM unnest(%s::text[]) AS selected(symbol)
                   JOIN LATERAL (
                     SELECT r.sort_at,r.payload_json
                     FROM publication.stock_serving_recent r
                     WHERE r.dataset_id='ohlcv' AND r.symbol=selected.symbol
                     ORDER BY r.sort_at DESC LIMIT 1
                   ) latest ON true""",
                (sorted(identities),),
            ).fetchall()
        result = {}
        for row in rows:
            payload = row["payload_json"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            close = payload.get("close") if isinstance(payload, dict) else None
            trade_date = payload.get("trade_date") if isinstance(payload, dict) else None
            if close in (None, "") or trade_date in (None, ""):
                continue
            result[str(row["symbol"])] = {
                "price": str(close),
                "price_date": str(trade_date)[:10],
                "quote_at": None,
                "received_at": row["sort_at"].isoformat() if row.get("sort_at") else None,
                "session": "eod",
                "source": "core_ohlcv",
                "route_version": "latest-price.v2",
                "is_final": True,
            }
        return result

    def official_previous_closes(self, price_dates: dict[str, str]) -> dict[str, dict[str, str]]:
        """Batch prior closes from the published PostgreSQL serving read model.

        Use each quote's effective trading day, never the server wall-clock day.
        Missing reference means unavailable, not an invented zero.
        """
        if not price_dates:
            return {}
        symbols = sorted(price_dates)
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT target.symbol, prior.previous_close, prior.previous_close_date
                   FROM unnest(%s::text[], %s::date[]) AS target(symbol, quote_date)
                   LEFT JOIN LATERAL (
                       SELECT candidate.previous_close, candidate.previous_close_date
                       FROM (
                         SELECT payload_json->>'close' AS previous_close,
                                payload_json->>'trade_date' AS previous_close_date
                         FROM publication.stock_serving_recent
                         WHERE dataset_id='ohlcv' AND symbol=target.symbol
                           AND payload_json->>'trade_date' < to_char(target.quote_date, 'YYYY-MM-DD')
                         UNION ALL
                         SELECT price::text, trade_date::text
                         FROM control.official_tpex_eod_history
                         WHERE symbol=target.symbol AND trade_date<target.quote_date
                       ) candidate
                       WHERE candidate.previous_close IS NOT NULL
                       ORDER BY candidate.previous_close_date DESC LIMIT 1
                   ) prior ON TRUE""",
                (symbols, [price_dates[symbol] for symbol in symbols]),
            ).fetchall()
        return {
            str(row["symbol"]): {
                "previous_close": str(row["previous_close"]),
                "previous_close_date": str(row["previous_close_date"]),
            }
            for row in rows if row["previous_close"] is not None
            and row["previous_close_date"] is not None
        }

    def official_eod_quotes(self, symbols: set[str], as_of: date) -> dict[str, dict[str, str]]:
        """Latest stored official close on or before a PIT valuation date.

        Official daily snapshots are immutable, shared, and never contain
        owner IDs. Latest operational quotes cannot substitute later dates.
        """
        if not symbols:
            return {}
        with self._connection() as connection:
            rows = connection.execute(
                """SELECT DISTINCT ON(symbol) symbol,trade_date,price,source_uri,record_sha256
                   FROM control.official_tpex_eod_history
                   WHERE symbol=ANY(%s) AND trade_date<=%s
                   ORDER BY symbol,trade_date DESC""",
                (sorted(symbols), as_of),
            ).fetchall()
        return {str(row["symbol"]): {
            "price": str(row["price"]), "price_date": row["trade_date"].isoformat(),
            "source": "tpex_openapi_eod", "source_uri": row["source_uri"],
            "record_sha256": row["record_sha256"],
        } for row in rows}

    def save_official_eod_quotes(self, history: dict[str, list[dict]]) -> int:
        """Insert-only public TPEx per-session history, reject conflicting revisions.

        Do not update Core canonical data, users, or private Mart.
        """
        from .tpex_quotes import TPEX_OFFICIAL_EOD_URL, TPEX_OFFICIAL_DATED_URL
        import re
        bounded = []
        if len(history) > 250:
            raise ValueError("official EOD symbols bound exceeded")
        for symbol, values in sorted(history.items()):
            if not re.fullmatch(r"[A-Za-z0-9]{4,10}", symbol) or len(values) > 8:
                raise ValueError("invalid official EOD history scope")
            for quote in values:
                target = date.fromisoformat(str(quote["price_date"]))
                price = Decimal(str(quote["price"]))
                uri = quote.get("source_uri")
                digest = quote.get("record_sha256")
                if (quote.get("source") != "tpex_openapi_eod" or
                    not price.is_finite() or price <= 0 or
                    (uri != TPEX_OFFICIAL_EOD_URL and
                     not (isinstance(uri, str) and
                          uri.startswith(TPEX_OFFICIAL_DATED_URL + "?") and "response=json" in uri)) or
                    not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                    raise ValueError("unverified official EOD record")
                bounded.append((symbol, target, price, uri, digest))
        if not bounded:
            return 0
        unique = {}
        for record in bounded:
            key = record[:2]
            if key in unique and unique[key][2] != record[2]:
                raise ValueError("official EOD immutable price conflict")
            unique.setdefault(key, record)
        symbols, days, prices, uris, digests = map(list, zip(*unique.values()))
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO control.official_tpex_eod_history
                   (symbol,trade_date,price,source_uri,record_sha256)
                   SELECT * FROM unnest(%s::text[],%s::date[],%s::numeric[],%s::text[],%s::text[]) WHERE true
                   ON CONFLICT (symbol,trade_date) DO NOTHING""",
                (symbols, days, prices, uris, digests),
            )
            # Separate statement sees a concurrent insert after ON CONFLICT waits.
            conflict = connection.execute(
                """SELECT 1 FROM unnest(%s::text[],%s::date[],%s::numeric[])
                       AS expected(symbol,trade_date,price)
                   LEFT JOIN control.official_tpex_eod_history saved
                     USING (symbol,trade_date)
                   WHERE saved.price IS DISTINCT FROM expected.price LIMIT 1""",
                (symbols, days, prices),
            ).fetchone()
            if conflict:
                raise ValueError("official EOD immutable price conflict")
        return len(bounded)

    @staticmethod
    def _merge_minute_sources(snapshots, kbars, taipei):
        """Historical completed one-minute closes and live sampled quotes differ.

        Keep the Kbar where both exist; include true live quotes after the
        last available Kbar minute without pretending gaps were continuous.
        """
        result = {}
        for row in kbars:
            minute = row["minute_at"].astimezone(taipei)
            result[minute] = {
                "date": minute.isoformat(), "value": str(row["price"]),
                "source": "shioaji_kbars",
                "observation_kind": "historical_1m_close",
            }
            # Only provider-authored Kbar volume, never sampled quote quantity.
            if row.get("volume") is not None:
                result[minute]["volume"] = str(row["volume"])
        most_recent_kbar = max(result) if result else None
        for row in snapshots:
            minute = row["minute_at"].astimezone(taipei)
            if minute not in result or (most_recent_kbar is not None
                                         and minute > most_recent_kbar):
                result[minute] = {
                    "date": minute.isoformat(), "value": str(row["price"]),
                    "source": str(row.get("source") or "shioaji"),
                    "observation_kind": "sampled_live_quote",
                }
        return [result[key] for key in sorted(result)][:271]

    def _session_minute_rows(self, symbol: str, trade_date=None):
        """One day only; no external network and no backfill as a read side effect."""
        from datetime import datetime, time, timedelta, timezone
        import re
        if not (symbol == "TAIEX" or re.fullmatch(r"[0-9A-Z]{4,10}", symbol)):
            raise ValueError("invalid intraday symbol")
        taipei = timezone(timedelta(hours=8))
        day = trade_date or datetime.now(taipei).date()
        start = datetime.combine(day, time.min, tzinfo=taipei)
        end = start + timedelta(days=1)
        with self._connection() as connection:
            if symbol == "TAIEX":
                snapshots = connection.execute(
                    """SELECT minute_at,price,source FROM control.operational_index_minutes
                       WHERE benchmark_id='TAIEX' AND minute_at >= %s
                         AND minute_at < %s ORDER BY minute_at ASC LIMIT 271""",
                    (start, end),
                ).fetchall()
            else:
                snapshots = connection.execute(
                    """SELECT minute_at,price,source FROM control.operational_symbol_minutes
                       WHERE symbol=%s AND minute_at >= %s AND minute_at < %s
                       ORDER BY minute_at ASC LIMIT 271""",
                    (symbol, start, end),
                ).fetchall()
            # 078 is additive. Never roll back an active psycopg transaction
            # merely because its new table has not reached this Dev revision.
            optional = connection.execute(
                "SELECT to_regclass('control.operational_session_kbars') AS relation"
            ).fetchone()
            kbars = connection.execute(
                """SELECT minute_at,price,to_jsonb(bar)->>'volume' AS volume
                   FROM control.operational_session_kbars AS bar
                   WHERE symbol=%s AND minute_at >= %s AND minute_at < %s
                   ORDER BY minute_at ASC LIMIT 271""",
                (symbol, start, end),
            ).fetchall() if optional and optional["relation"] is not None else []
        return self._merge_minute_sources(snapshots, kbars, taipei)

    def market_intraday_points(self, trade_date=None):
        return self._session_minute_rows("TAIEX", trade_date)

    def stock_intraday_points(self, symbol: str, trade_date=None) -> list[dict[str, str]]:
        """Same-day owner-authorized observed or separately sourced 1m Kbars."""
        return self._session_minute_rows(symbol, trade_date)

    @staticmethod
    def _needs_session_kbar_backfill(minute_indices, expected: int) -> bool:
        """Detect actual missing minute slots, not only aggregate 85% coverage.

        A recent quote cannot disguise earlier holes. Keep the broker request
        separate from every read; the existing shared claim still limits calls.
        """
        observed = sorted({int(slot) for slot in minute_indices
                           if 0 <= int(slot) < expected})
        if not observed:
            return True
        if len(observed) < expected * 0.85:
            return True
        # Ignore a single not-yet-closed minute at the right edge.
        if observed[0] > 0 or observed[-1] < expected - 2:
            return True
        return any(b - a > 1 for a, b in zip(observed, observed[1:]))

    def reserve_session_kbar_backfill(self, symbol: str, trade_day, now) -> bool:
        """Cross-instance sparse-data claim: 30-minute cooldown, max 3/day.

        Client requests do not bypass the quota. Claim and commit BEFORE
        calling the broker; a failed query still consumes the cooldown.
        """
        from datetime import datetime, time, timedelta, timezone
        import re
        if not (symbol == "TAIEX" or re.fullmatch(r"[0-9A-Z]{4,10}", symbol)):
            return False
        taipei = timezone(timedelta(hours=8))
        clock = now.astimezone(taipei)
        if trade_day != clock.date() or clock.weekday() >= 5:
            return False
        elapsed = clock.hour * 60 + clock.minute - 540
        if elapsed < 20:
            return False
        expected = min(elapsed, 270)
        start = datetime.combine(trade_day, time.min, tzinfo=taipei)
        with self._connection() as connection:
            try:
                # Only fill a visibly sparse interval. Illiquid symbols may
                # naturally have fewer Kbars; no fabricated empty minutes.
                table = ("control.operational_index_minutes" if symbol == "TAIEX"
                         else "control.operational_symbol_minutes")
                criterion = ("benchmark_id='TAIEX'" if symbol == "TAIEX"
                             else "symbol=%s")
                args = (start, clock) if symbol == "TAIEX" else (symbol, start, clock)
                samples = connection.execute(
                    f"""SELECT minute_at FROM {table}
                        WHERE {criterion} AND minute_at >= %s AND minute_at < %s
                        ORDER BY minute_at ASC LIMIT 271""",
                    args,
                ).fetchall()
                bars = connection.execute(
                    """SELECT minute_at FROM control.operational_session_kbars
                       WHERE symbol=%s AND minute_at >= %s AND minute_at < %s
                       ORDER BY minute_at ASC LIMIT 271""",
                    (symbol, start, clock),
                ).fetchall()
                observed_slots = [
                    row["minute_at"].astimezone(taipei).hour * 60 +
                    row["minute_at"].astimezone(taipei).minute - 540
                    for row in (*samples, *bars)
                ]
                if not self._needs_session_kbar_backfill(observed_slots, expected):
                    return False
                claim = connection.execute(
                    """INSERT INTO control.operational_kbar_backfill_state
                       (symbol,trade_day,last_attempt_at,attempts,last_status)
                       VALUES (%s,%s,now(),1,'reserved')
                       ON CONFLICT(symbol,trade_day) DO UPDATE
                       SET last_attempt_at=now(),attempts=
                           control.operational_kbar_backfill_state.attempts+1,
                           last_status='reserved'
                       WHERE control.operational_kbar_backfill_state.attempts < 3
                         AND control.operational_kbar_backfill_state.last_attempt_at <
                             now()-interval '30 minutes'
                       RETURNING symbol""",
                    (symbol, trade_day),
                ).fetchone()
                return claim is not None
            except Exception:
                connection.rollback()
                return False

    def save_session_kbars(self, symbol: str, trade_day, rows: list[dict],
                           status: str = "missing") -> int:
        """Save valid provider-authored completed 1m close only; 72h retention."""
        from datetime import datetime, timedelta, timezone
        from decimal import Decimal, InvalidOperation
        import re
        taipei = timezone(timedelta(hours=8))
        if (not (symbol == "TAIEX" or re.fullmatch(r"[0-9A-Z]{4,10}", symbol))
                or len(rows) > 271):
            raise ValueError("invalid kbar payload scope")
        validated = {}
        for item in rows:
            try:
                when = datetime.fromisoformat(str(item["date"])).astimezone(taipei)
                price = Decimal(str(item["value"]))
            except (KeyError, ValueError, TypeError, InvalidOperation):
                continue
            minute = when.hour * 60 + when.minute
            if (when.date() != trade_day or when.second or when.microsecond
                    or not 540 <= minute < 810
                    or not price.is_finite() or price <= 0
                    or price > Decimal("10000000")):
                continue
            raw_volume = str(item.get("volume") or "")
            volume = int(raw_volume) if (raw_volume.isdecimal() and
                  len(raw_volume) <= 16 and int(raw_volume) <= 10**15) else None
            validated[when] = (str(price), volume)
        with self._connection() as connection:
            connection.execute(
                "DELETE FROM control.operational_session_kbars "
                "WHERE minute_at < now()-interval '3 days'"
            )
            connection.execute(
                "DELETE FROM control.operational_kbar_backfill_state "
                "WHERE trade_day < (now() AT TIME ZONE 'Asia/Taipei')::date - 3"
            )
            for when, (price, volume) in sorted(validated.items()):
                connection.execute(
                    """INSERT INTO control.operational_session_kbars
                       (symbol,minute_at,price,volume,source,retrieved_at)
                       VALUES (%s,%s,%s,%s,'shioaji_kbars',now())
                       ON CONFLICT(symbol,minute_at) DO UPDATE
                       SET price=EXCLUDED.price,
                           volume=COALESCE(EXCLUDED.volume,control.operational_session_kbars.volume),
                           retrieved_at=EXCLUDED.retrieved_at""",
                    (symbol, when, price, volume),
                )
            connection.execute(
                """UPDATE control.operational_kbar_backfill_state
                   SET last_status=%s,last_saved=%s,completed_at=now()
                   WHERE symbol=%s AND trade_day=%s""",
                (status if status in {"available", "missing", "unavailable", "invalid"}
                 else "invalid", len(validated), symbol, trade_day),
            )
        return len(validated)

    def save_last_quotes(self, quotes, chunk_size: int = 250) -> int:
        if not quotes:
            return 0
        items = [
            (
                symbol, row['price'], row['quote_at'], row['received_at'],
                row['session'], row['source'], row['route_version'],
                row.get('previous_close') if row['source'] in {'twse_mis', 'shioaji'} else None
            )
            for symbol, row in sorted(quotes.items())
        ]
        with self._connection() as connection:
            index = quotes.get("TAIEX")
            if (index and index.get("source") in {"shioaji", "twse_mis"}
                and connection.execute(
                    "SELECT to_regclass('control.operational_index_minutes') AS table_name"
                ).fetchone()["table_name"] is not None):
                # Do not block ordinary quote persistence while additive
                # migration 077 is rolling out; prune on the next actual TAIEX
                # quote write after the private role gains DELETE permission.
                if connection.execute(
                    "SELECT has_table_privilege(current_user, "
                    "'control.operational_index_minutes', 'DELETE') AS allowed"
                ).fetchone()["allowed"]:
                    connection.execute(
                        "DELETE FROM control.operational_index_minutes "
                        "WHERE minute_at < now() - interval '3 days'"
                    )
                connection.execute(
                    """INSERT INTO control.operational_index_minutes
                       (benchmark_id,minute_at,quote_at,price,received_at,source)
                       VALUES ('TAIEX',date_trunc('minute', %s::timestamptz),
                               %s,%s,%s,%s)
                       ON CONFLICT (benchmark_id,minute_at) DO UPDATE
                         SET quote_at=EXCLUDED.quote_at,price=EXCLUDED.price,
                             received_at=EXCLUDED.received_at,source=EXCLUDED.source
                       WHERE EXCLUDED.quote_at >
                             control.operational_index_minutes.quote_at""",
                    (index["quote_at"], index["quote_at"], index["price"],
                     index["received_at"], index["source"]),
                )
            symbol_minutes = [
                (symbol, row["quote_at"], row["quote_at"], row["price"],
                 row["received_at"], row["source"])
                for symbol, row in quotes.items()
                if symbol != "TAIEX" and row.get("session") == "regular"
                and row.get("source") in {"shioaji", "twse_mis"}
            ]
            if (symbol_minutes and connection.execute(
                    "SELECT to_regclass('control.operational_symbol_minutes') AS relation"
                ).fetchone()["relation"] is not None):
                # Bounded three-day storage; no mock ticks, no unattended sampler.
                connection.execute(
                    "DELETE FROM control.operational_symbol_minutes "
                    "WHERE minute_at < now() - interval '3 days'"
                )
                for offset in range(0, len(symbol_minutes), chunk_size):
                    connection.cursor().executemany(
                        """INSERT INTO control.operational_symbol_minutes
                           (symbol,minute_at,quote_at,price,received_at,source)
                           VALUES (%s,date_trunc('minute',%s::timestamptz),%s,%s,%s,%s)
                           ON CONFLICT(symbol,minute_at) DO UPDATE
                              SET quote_at=EXCLUDED.quote_at,
                                  price=EXCLUDED.price,
                                  received_at=EXCLUDED.received_at,
                                  source=EXCLUDED.source
                           WHERE EXCLUDED.quote_at >
                                 control.operational_symbol_minutes.quote_at""",
                        symbol_minutes[offset:offset + chunk_size],
                    )
            for offset in range(0, len(items), chunk_size):
                chunk = items[offset:offset + chunk_size]
                connection.cursor().executemany("""INSERT INTO control.operational_last_quotes
                    (symbol,price,quote_at,received_at,session,source,route_version,previous_close)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(symbol) DO UPDATE SET price=EXCLUDED.price,
                    quote_at=EXCLUDED.quote_at,received_at=EXCLUDED.received_at,
                    session=EXCLUDED.session,source=EXCLUDED.source,route_version=EXCLUDED.route_version,
                    previous_close=EXCLUDED.previous_close
                    WHERE EXCLUDED.quote_at >= operational_last_quotes.quote_at""",
                    chunk)
        return len(items)

    @staticmethod
    def _cash_position_in_tx(connection: Any, user_id: UUID) -> dict[str, Any]:
        """Reconcile manual cash to subsequent immutable ledger entries only.

        A revision saves an absolute balance, not another flow. BUY/SELL,
        CASH_DIV and REVERSAL use the *persisted* broker fee/tax values. This
        is operational cash, independent of delayed Private Mart publication.
        """
        checkpoint = connection.execute(
            """SELECT version, amount, anchor_ledger_version, updated_at
               FROM private.cash_balance_snapshots WHERE user_id=%s
               ORDER BY version DESC LIMIT 1""", (user_id,)
        ).fetchone()
        if not checkpoint:
            return {'cash_status': 'not_configured', 'cash_balance': None,
                    'cash_version': 0, 'currency': 'TWD',
                    'anchor_ledger_version': None, 'current_ledger_version': None}
        row = connection.execute(
            """SELECT COALESCE(MAX(ledger_version),0) AS current_ledger_version,
                      COALESCE(SUM(
                        (CASE WHEN event_action='REVERSAL' THEN -1 ELSE 1 END) *
                        (CASE event_type
                          WHEN 'BUY' THEN -(shares * price + COALESCE(fee,0) + COALESCE(tax,0))
                          WHEN 'SELL' THEN shares * price - COALESCE(fee,0) - COALESCE(tax,0)
                          WHEN 'CASH_DIV' THEN cash_amount - COALESCE(fee,0) - COALESCE(tax,0)
                          ELSE 0 END)
                      ) FILTER (WHERE ledger_version > %s),0) AS delta
               FROM private.ledger_events WHERE user_id=%s AND currency='TWD'""",
            (checkpoint['anchor_ledger_version'], user_id),
        ).fetchone()
        balance = checkpoint['amount'] + row['delta']
        return {'cash_status': 'available', 'cash_balance': balance,
                'cash_version': checkpoint['version'], 'currency': 'TWD',
                'anchor_ledger_version': checkpoint['anchor_ledger_version'],
                'current_ledger_version': row['current_ledger_version'],
                'updated_at': checkpoint['updated_at']}

    def cash_position(self, user_id: UUID) -> dict[str, Any]:
        with self._connection() as connection:
            connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            return self._cash_position_in_tx(connection, user_id)

    def set_cash_position(self, user_id: UUID, value, key: str) -> dict[str, Any]:
        """Owner can re-anchor to any nonnegative cash amount at any time.

        Shared ledger advisory lock excludes concurrent trade append/correction;
        unique owner/idempotency key prevents accidental duplicate resets.
        """
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            current = connection.execute(
                "SELECT user_id FROM private.users WHERE user_id=%s FOR UPDATE",
                (user_id,),
            ).fetchone()
            if not current:
                raise NotFoundError('private user not found')
            replay = connection.execute(
                """SELECT * FROM private.cash_balance_snapshots
                   WHERE user_id=%s AND idempotency_key=%s""", (user_id, key),
            ).fetchone()
            if replay:
                if replay['amount'] != value.amount or replay['version'] != value.expected_version + 1:
                    raise ConflictError('現金設定冪等鍵已用於不同內容')
                return self._cash_position_in_tx(connection, user_id)
            prior = connection.execute(
                """SELECT COALESCE(MAX(version),0) AS version
                   FROM private.cash_balance_snapshots WHERE user_id=%s""", (user_id,),
            ).fetchone()
            if prior['version'] != value.expected_version:
                raise ConflictError('現金設定已在其他裝置修改，請重新載入')
            anchor = connection.execute(
                "SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s",
                (user_id,),
            ).fetchone()['version']
            connection.execute(
                """INSERT INTO private.cash_balance_snapshots
                   (user_id,version,amount,anchor_ledger_version,idempotency_key)
                   VALUES(%s,%s,%s,%s,%s)""",
                (user_id, value.expected_version + 1, value.amount, anchor, key),
            )
            self._change(connection,user_id,self._next_change_version(connection,user_id),'cash-position',user_id,None)
            return self._cash_position_in_tx(connection, user_id)

    def broker_profile(self, user_id: UUID) -> dict[str, Any]:
        with self._connection() as connection:
            row = connection.execute("""SELECT * FROM private.broker_profile_revisions
                WHERE user_id=%s ORDER BY version DESC LIMIT 1""", (user_id,)).fetchone()
            return dict(row) if row else {'version': 0, 'declared_cash': None,
                'cash_as_of': None, 'currency': 'TWD', 'rule_version': 'broker-profile.v1'}

    def broker_profile_history(self, user_id: UUID) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute("""SELECT * FROM private.broker_profile_revisions
                WHERE user_id=%s ORDER BY version""", (user_id,)).fetchall()]

    def save_broker_profile(self, user_id: UUID, value, key: str) -> dict[str, Any]:
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f'broker-profile:{user_id}',))
            if not connection.execute("SELECT user_id FROM private.users WHERE user_id=%s FOR UPDATE", (user_id,)).fetchone():
                raise NotFoundError('private user not found')
            replay = connection.execute("""SELECT * FROM private.broker_profile_revisions
                WHERE user_id=%s AND idempotency_key=%s""", (user_id,key)).fetchone()
            if replay:
                return dict(replay)
            current = connection.execute("""SELECT COALESCE(MAX(version),0) AS version
                FROM private.broker_profile_revisions WHERE user_id=%s""", (user_id,)).fetchone()
            if current['version'] != value.expected_version:
                raise ConflictError('broker profile version changed')
            row = connection.execute("""INSERT INTO private.broker_profile_revisions
                (user_id,version,fee_discount_multiplier,minimum_fee,cash_strategy,declared_cash,cash_as_of,idempotency_key)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (user_id,value.expected_version+1,value.fee_discount_multiplier,value.minimum_fee,
                 value.cash_strategy,value.declared_cash,value.cash_as_of,key)).fetchone()
            self._change(connection,user_id,self._next_change_version(connection,user_id),'broker-profile',user_id,None)
            return dict(row)

    def save_investment_profile(self, user_id: UUID, value: InvestmentProfileIn, key: str) -> dict[str, Any]:
        with self._connection() as connection:
            replay=self._mutation(connection,user_id,key)
            if replay:
                row=connection.execute("""SELECT risk_tolerance,investment_horizon,primary_goal,minimum_cash_ratio,
                                          ai_context_opt_in,version,updated_at
                                          FROM private.investment_profiles WHERE user_id=%s""",(user_id,)).fetchone()
                if row: return dict(row)
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(f"investment-profile:{user_id}",))
            current=connection.execute("SELECT version FROM private.investment_profiles WHERE user_id=%s FOR UPDATE",(user_id,)).fetchone()
            version=int(current["version"]) if current else 0
            if version != value.expected_version: raise ConflictError("investment profile version changed")
            row=connection.execute(
                """INSERT INTO private.investment_profiles
                   (user_id,risk_tolerance,investment_horizon,primary_goal,minimum_cash_ratio,ai_context_opt_in,version,idempotency_key)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT(user_id) DO UPDATE SET risk_tolerance=EXCLUDED.risk_tolerance,
                   investment_horizon=EXCLUDED.investment_horizon,primary_goal=EXCLUDED.primary_goal,
                   minimum_cash_ratio=EXCLUDED.minimum_cash_ratio,ai_context_opt_in=EXCLUDED.ai_context_opt_in,
                   version=EXCLUDED.version,idempotency_key=EXCLUDED.idempotency_key,updated_at=now()
                   RETURNING risk_tolerance,investment_horizon,primary_goal,minimum_cash_ratio,
                             ai_context_opt_in,version,updated_at""",
                (user_id,value.risk_tolerance,value.investment_horizon,value.primary_goal,value.minimum_cash_ratio,
                 value.ai_context_opt_in,version+1,key),).fetchone()
            change_version=self._next_change_version(connection,user_id)
            self._change(connection,user_id,change_version,"investment-profile",user_id,None)
            self._record_mutation(connection,user_id,key,"investment-profile",user_id)
            return dict(row)

    def follow(self, user_id: UUID, value: WatchlistIn, key: str) -> dict[str, Any]:
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('private-watchlist-symbol-limit'))")
            connection.execute("SELECT user_id FROM private.users WHERE user_id=%s FOR UPDATE", (user_id,))
            replay=self._mutation(connection,user_id,key)
            if replay:
                row=connection.execute("SELECT * FROM private.watchlist WHERE user_id=%s AND symbol=%s",(user_id,replay["entity_id"])).fetchone()
                if row: return dict(row)
            count = connection.execute("SELECT count(*) AS count FROM private.watchlist WHERE user_id=%s AND active",(user_id,)).fetchone()["count"]
            existing = connection.execute("SELECT * FROM private.watchlist WHERE user_id=%s AND symbol=%s FOR UPDATE",(user_id,value.symbol)).fetchone()
            if existing and existing["idempotency_key"]==key: return dict(existing)
            if not existing or not existing["active"]:
                eligible = connection.execute(
                    """SELECT 1 FROM control.stock_master s
                       LEFT JOIN control.official_instrument_identity_provenance ip
                         ON ip.symbol=s.symbol
                       WHERE s.symbol=%s AND s.enabled
                       AND s.market IN ('TWSE','TPEX')
                       AND (ip.instrument_kind IN ('ETF','BOND_ETF') OR EXISTS(
                         SELECT 1 FROM control.market_universe_members m
                         WHERE m.symbol=s.symbol AND m.version=(
                           SELECT version FROM control.market_universe_versions
                           WHERE effective_from<=now() ORDER BY effective_from DESC LIMIT 1)))""",
                    (value.symbol,),
                ).fetchone()
                if not eligible: raise ConflictError("stock is not in the current listed/OTC universe")
            if count >= 50 and not (existing and existing["active"]): raise ConflictError("watchlist limit reached")
            globally_known=connection.execute("SELECT 1 FROM private.watchlist WHERE symbol=%s AND active LIMIT 1",(value.symbol,)).fetchone()
            global_count=connection.execute("SELECT count(DISTINCT symbol) AS count FROM private.watchlist WHERE active").fetchone()["count"]
            if not globally_known and global_count>=50: raise ConflictError("deep-tracking symbol limit reached")
            version = (existing["version"] + 1) if existing else 1
            row = connection.execute(
                """INSERT INTO private.watchlist(user_id,symbol,target_price,sort_order,active,version,idempotency_key)
                   VALUES (%s,%s,%s,%s,true,%s,%s) ON CONFLICT(user_id,symbol) DO UPDATE SET target_price=EXCLUDED.target_price,
                   active=true,version=EXCLUDED.version,idempotency_key=EXCLUDED.idempotency_key,updated_at=now() RETURNING *""",
                (user_id,value.symbol,value.target_price,count,version,key),
            ).fetchone()
            change_version=self._next_change_version(connection,user_id); self._change(connection,user_id,change_version,"watchlist",value.symbol,None)
            self._record_mutation(connection,user_id,key,"watchlist",value.symbol)
            # ETFs are tradable Owner instruments, not automatic equity-model demand.
            is_etf = connection.execute(
                """SELECT 1 FROM control.official_instrument_identity_provenance
                   WHERE symbol=%s AND instrument_kind IN ('ETF','BOND_ETF')""",
                (value.symbol,),
            ).fetchone()
            if not is_etf:
                connection.execute("SELECT control.record_deep_tracking_demand(%s)", (value.symbol,))
            self._sync_supplement_demand(connection)
            return dict(row)

    def unfollow(self, user_id: UUID, symbol: str, key: str) -> None:
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('private-watchlist-symbol-limit'))")
            connection.execute("SELECT user_id FROM private.users WHERE user_id=%s FOR UPDATE", (user_id,))
            if self._mutation(connection,user_id,key): return
            existing=connection.execute("SELECT active,idempotency_key FROM private.watchlist WHERE user_id=%s AND symbol=%s FOR UPDATE",(user_id,symbol)).fetchone()
            if existing and not existing["active"] and existing["idempotency_key"]==key: return
            row=connection.execute("UPDATE private.watchlist SET active=false,version=version+1,idempotency_key=%s,updated_at=now() WHERE user_id=%s AND symbol=%s AND active RETURNING symbol",(key,user_id,symbol)).fetchone()
            if not row: raise NotFoundError("watchlist item not found")
            version=self._next_change_version(connection,user_id); self._change(connection,user_id,version,"watchlist",symbol,None)
            self._record_mutation(connection,user_id,key,"watchlist",symbol)
            connection.execute("SELECT control.record_deep_tracking_demand(%s)", (symbol,))
            self._sync_supplement_demand(connection)

    def reorder(self, user_id: UUID, symbols: list[str], expected: int, key: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('private-watchlist-symbol-limit'))")
            connection.execute("SELECT user_id FROM private.users WHERE user_id=%s FOR UPDATE", (user_id,))
            if self._mutation(connection,user_id,key): return self.watchlist(user_id)
            current=connection.execute("SELECT symbol,version,idempotency_key FROM private.watchlist WHERE user_id=%s AND active FOR UPDATE",(user_id,)).fetchall()
            if set(symbols)!={row["symbol"] for row in current}: raise ConflictError("order must contain the active watchlist")
            if current and all(row["idempotency_key"]==key for row in current): return self.watchlist(user_id)
            if max((row["version"] for row in current),default=0)!=expected: raise ConflictError("watchlist version changed")
            for order,symbol in enumerate(symbols):
                connection.execute("UPDATE private.watchlist SET sort_order=%s,version=version+1,idempotency_key=%s,updated_at=now() WHERE user_id=%s AND symbol=%s",(order,key,user_id,symbol))
            version=self._next_change_version(connection,user_id); self._change(connection,user_id,version,"watchlist-order",str(uuid4()),None)
            self._record_mutation(connection,user_id,key,"watchlist-order",str(uuid4()))
        return self.watchlist(user_id)

    def sync_watchlist(self, user_id: UUID, value: WatchlistSyncIn, key: str | None) -> dict[str, Any]:
        return _sync_watchlist_impl(self, user_id, value, key, conflict_error_cls=ConflictError)

    @staticmethod
    def _reap_stale_recalculations(connection: Any) -> None:
        connection.execute(
            """UPDATE private.recalculation_requests
               SET status=CASE WHEN status='CANCEL_REQUESTED' THEN 'CANCELLED' ELSE 'FAILED' END,
                   error_code=CASE WHEN status='CANCEL_REQUESTED' THEN 'ADMIN_CANCELLED' ELSE 'WORKER_TIMEOUT' END,
                   safe_message=CASE
                     WHEN status='CANCEL_REQUESTED' THEN COALESCE(safe_message,'管理員已中止本次重算')
                     ELSE '損益重算 worker 中斷或逾時，已停止等待，可重新嘗試'
                   END,
                   finished_at=now(),updated_at=now()
               WHERE status IN ('RUNNING','CANCEL_REQUESTED')
                 AND updated_at < now() - interval '35 minutes'"""
        )
        dispatch = connection.execute(
            "SELECT active,updated_at FROM private.recalculation_dispatch WHERE singleton=true FOR UPDATE"
        ).fetchone()
        if dispatch and dispatch["active"]:
            running = connection.execute(
                """SELECT 1 FROM private.recalculation_requests
                   WHERE status IN ('RUNNING','CANCEL_REQUESTED') LIMIT 1"""
            ).fetchone()
            connection.execute(
                """UPDATE private.recalculation_requests
                   SET status='FAILED',error_code='DISPATCH_TIMEOUT',
                       safe_message='損益重算 worker 未能啟動，已停止等待，可重新嘗試',
                       finished_at=now(),updated_at=now()
                   WHERE status='QUEUED'
                     AND %s < now() - interval '5 minutes'
                     AND %s = false""",
                (dispatch["updated_at"], bool(running)),
            )
        connection.execute(
            """UPDATE private.recalculation_dispatch
               SET active=false,updated_at=now()
               WHERE singleton=true
                 AND NOT EXISTS (
                   SELECT 1 FROM private.recalculation_requests
                   WHERE status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')
                 )"""
        )

    def enqueue_recalculation(self, user_id: UUID, trigger_source: str) -> dict[str, Any]:
        if trigger_source not in {"mutation", "manual"}:
            raise ValueError("recalculation trigger source is invalid")
        with self._connection() as connection:
            self._reap_stale_recalculations(connection)
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"private-recalc:{user_id}",))
            latest = connection.execute(
                "SELECT ledger_version FROM private.users WHERE user_id=%s",
                (user_id,),
            ).fetchone()
            if not latest:
                raise NotFoundError("user not found")
            active = connection.execute(
                """SELECT * FROM private.recalculation_requests
                   WHERE user_id=%s AND status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')
                   ORDER BY requested_at DESC LIMIT 1""",
                (user_id,),
            ).fetchone()
            if active:
                refreshed = connection.execute(
                    """UPDATE private.recalculation_requests
                       SET requested_ledger_version=GREATEST(requested_ledger_version,%s),updated_at=now()
                       WHERE request_id=%s RETURNING *""",
                    (int(latest["ledger_version"]), active["request_id"]),
                ).fetchone()
                result = dict(refreshed)
                result["should_dispatch"] = False
                result["already_active"] = True
                return result
            request_id = uuid4()
            row = connection.execute(
                """INSERT INTO private.recalculation_requests(
                       request_id,user_id,requested_ledger_version,status,trigger_source
                   ) VALUES(%s,%s,%s,'QUEUED',%s)
                   RETURNING *""",
                (request_id, user_id, int(latest["ledger_version"]), trigger_source),
            ).fetchone()
            dispatch = connection.execute(
                "SELECT active,generation FROM private.recalculation_dispatch WHERE singleton=true FOR UPDATE"
            ).fetchone()
            if not dispatch:
                raise RuntimeError("recalculation dispatch state is unavailable")
            should_dispatch = not bool(dispatch["active"])
            if should_dispatch:
                connection.execute(
                    """UPDATE private.recalculation_dispatch
                       SET active=true,generation=generation+1,updated_at=now()
                       WHERE singleton=true"""
                )
            result = dict(row)
            result["should_dispatch"] = should_dispatch
            result["already_active"] = False
            return result

    def recalculation_status(self, user_id: UUID) -> dict[str, Any] | None:
        with self._connection() as connection:
            self._reap_stale_recalculations(connection)
            row = connection.execute(
                """SELECT request_id,requested_ledger_version,status,trigger_source,error_code,safe_message,
                          requested_at,started_at,finished_at,updated_at
                   FROM private.recalculation_requests
                   WHERE user_id=%s
                   ORDER BY requested_at DESC LIMIT 1""",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None

    def fail_recalculation_dispatch(self, request_id: UUID, code: str, message: str) -> None:
        safe_code = str(code or "TRIGGER_FAILED")[:80]
        safe_message = str(message or "重算服務啟動失敗")[:300]
        with self._connection() as connection:
            connection.execute(
                """UPDATE private.recalculation_requests
                   SET status='FAILED',error_code=%s,safe_message=%s,finished_at=now(),updated_at=now()
                   WHERE request_id=%s AND status='QUEUED'""",
                (safe_code, safe_message, request_id),
            )
            connection.execute(
                """UPDATE private.recalculation_dispatch d
                   SET active=false,updated_at=now()
                   WHERE d.singleton=true
                     AND NOT EXISTS (
                       SELECT 1 FROM private.recalculation_requests
                       WHERE status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')
                     )"""
            )

    def claim_recalculation(self, execution_name: str | None, task_index: int) -> dict[str, Any] | None:
        if task_index < 0:
            raise ValueError("worker task index is invalid")
        with self._connection() as connection:
            self._reap_stale_recalculations(connection)
            row = connection.execute(
                """SELECT * FROM private.recalculation_requests
                   WHERE status='QUEUED'
                   ORDER BY requested_at,request_id
                   FOR UPDATE SKIP LOCKED
                   LIMIT 1"""
            ).fetchone()
            if not row:
                return None
            lease = uuid4()
            claimed = connection.execute(
                """UPDATE private.recalculation_requests
                   SET status='RUNNING',lease_token=%s,worker_execution=%s,worker_task_index=%s,
                       attempt_count=attempt_count+1,started_at=COALESCE(started_at,now()),updated_at=now(),
                       error_code=NULL,safe_message=NULL
                   WHERE request_id=%s
                   RETURNING *""",
                (lease, (execution_name or "")[:300] or None, task_index, row["request_id"]),
            ).fetchone()
            connection.execute(
                "UPDATE private.recalculation_dispatch SET updated_at=now() WHERE singleton=true AND active"
            )
            return dict(claimed)

    def heartbeat_recalculation(self, request_id: UUID, lease_token: UUID) -> None:
        with self._connection() as connection:
            connection.execute(
                """UPDATE private.recalculation_requests
                   SET updated_at=now()
                   WHERE request_id=%s AND lease_token=%s AND status='RUNNING'""",
                (request_id, lease_token),
            )
            connection.execute(
                "UPDATE private.recalculation_dispatch SET updated_at=now() WHERE singleton=true AND active"
            )

    def recalculation_should_stop(self, request_id: UUID, lease_token: UUID) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT status,lease_token FROM private.recalculation_requests
                   WHERE request_id=%s""",
                (request_id,),
            ).fetchone()
            return (
                not row
                or row["lease_token"] != lease_token
                or row["status"] != "RUNNING"
            )

    def finish_recalculation(
        self,
        request_id: UUID,
        lease_token: UUID,
        *,
        succeeded: bool,
        processed_ledger_version: int | None = None,
        processed_change_version: int | None = None,
        error_code: str | None = None,
        safe_message: str | None = None,
    ) -> dict[str, Any] | None:
        with self._connection() as connection:
            current = connection.execute(
                """SELECT status FROM private.recalculation_requests
                   WHERE request_id=%s AND lease_token=%s FOR UPDATE""",
                (request_id, lease_token),
            ).fetchone()
            if not current:
                return None
            if current["status"] == "CANCEL_REQUESTED":
                status_value, code, message = "CANCELLED", "ADMIN_CANCELLED", safe_message or "管理員已中止本次重算"
            elif current["status"] != "RUNNING":
                return None
            elif succeeded:
                if processed_ledger_version is None:
                    raise ValueError("processed ledger version is required for success")
                version = connection.execute(
                    """SELECT requested_ledger_version FROM private.recalculation_requests
                       WHERE request_id=%s AND lease_token=%s""",
                    (request_id, lease_token),
                ).fetchone()
                changed_during_run = False
                if processed_change_version is not None:
                    current_owner = connection.execute(
                        "SELECT change_version FROM private.users WHERE user_id=("
                        "SELECT user_id FROM private.recalculation_requests WHERE request_id=%s)",
                        (request_id,),
                    ).fetchone()
                    changed_during_run = bool(
                        current_owner and int(current_owner["change_version"]) > int(processed_change_version)
                    )
                if (version and int(version["requested_ledger_version"]) > int(processed_ledger_version)) or changed_during_run:
                    row = connection.execute(
                        """UPDATE private.recalculation_requests
                           SET status='QUEUED',lease_token=NULL,worker_execution=NULL,worker_task_index=NULL,
                               error_code=NULL,safe_message='私人資料版本已更新，重新排隊計算',updated_at=now()
                           WHERE request_id=%s AND lease_token=%s
                           RETURNING *""",
                        (request_id, lease_token),
                    ).fetchone()
                    return dict(row) if row else None
                status_value, code, message = "SUCCEEDED", None, None
            else:
                status_value = "FAILED"
                code = str(error_code or "RECALCULATION_FAILED")[:80]
                message = str(safe_message or "損益重算失敗，可重新嘗試")[:300]
            row = connection.execute(
                """UPDATE private.recalculation_requests
                   SET status=%s,error_code=%s,safe_message=%s,finished_at=now(),updated_at=now()
                   WHERE request_id=%s AND lease_token=%s
                   RETURNING *""",
                (status_value, code, message, request_id, lease_token),
            ).fetchone()
            return dict(row) if row else None

    def release_recalculation_dispatch_if_idle(self) -> bool:
        with self._connection() as connection:
            dispatch = connection.execute(
                "SELECT active FROM private.recalculation_dispatch WHERE singleton=true FOR UPDATE"
            ).fetchone()
            if not dispatch:
                return False
            active = connection.execute(
                """SELECT 1 FROM private.recalculation_requests
                   WHERE status IN ('QUEUED','RUNNING','CANCEL_REQUESTED') LIMIT 1"""
            ).fetchone()
            if active:
                return False
            connection.execute(
                "UPDATE private.recalculation_dispatch SET active=false,updated_at=now() WHERE singleton=true"
            )
            return True

    @contextmanager
    def private_mart_write_lock(self) -> Iterator[None]:
        import psycopg
        with psycopg.connect(self.dsn, connect_timeout=5, sslmode="require", autocommit=True) as connection:
            # Key 3 is the batch-controller lock; private writers use key 4.
            # The server's 5s lock timeout is too short for another Mart writer.
            connection.execute("SET lock_timeout='0'; SET statement_timeout='120s'")
            connection.execute("SELECT pg_advisory_lock(1835102836,4)")
            try:
                yield
            finally:
                connection.execute("SELECT pg_advisory_unlock(1835102836,4)")

    def admin_recalculations(self, limit: int = 50) -> list[dict[str, Any]]:
        bounded = min(max(int(limit), 1), 100)
        with self._connection() as connection:
            self._reap_stale_recalculations(connection)
            return [dict(row) for row in connection.execute(
                """SELECT request_id,left(user_id::text,8) AS owner_ref,requested_ledger_version,
                          status,trigger_source,worker_execution,worker_task_index,attempt_count,
                          error_code,safe_message,requested_at,started_at,finished_at,updated_at
                   FROM private.recalculation_requests
                   ORDER BY requested_at DESC LIMIT %s""",
                (bounded,),
            ).fetchall()]

    def admin_cancel_recalculation(self, request_id: UUID, message: str, actor: str) -> dict[str, Any]:
        safe_message = str(message or "管理員要求中止")[:300]
        safe_actor = str(actor or "").strip()[:254]
        if not safe_actor:
            raise ValueError("admin actor is required")
        with self._connection() as connection:
            row = connection.execute(
                """SELECT status FROM private.recalculation_requests
                   WHERE request_id=%s FOR UPDATE""",
                (request_id,),
            ).fetchone()
            if not row:
                raise NotFoundError("recalculation request not found")
            if row["status"] == "QUEUED":
                status_value = "CANCELLED"
                finished = True
            elif row["status"] == "RUNNING":
                status_value = "CANCEL_REQUESTED"
                finished = False
            elif row["status"] == "CANCEL_REQUESTED":
                status_value = "CANCEL_REQUESTED"
                finished = False
            else:
                return dict(connection.execute(
                    "SELECT * FROM private.recalculation_requests WHERE request_id=%s",
                    (request_id,),
                ).fetchone())
            updated = connection.execute(
                """UPDATE private.recalculation_requests
                   SET status=%s,error_code='ADMIN_CANCELLED',safe_message=%s,
                       admin_actor=%s,admin_action='cancel',
                       finished_at=CASE WHEN %s THEN now() ELSE finished_at END,updated_at=now()
                   WHERE request_id=%s RETURNING *""",
                (status_value, safe_message, safe_actor, finished, request_id),
            ).fetchone()
            connection.execute(
                """UPDATE private.recalculation_dispatch
                   SET active=false,updated_at=now()
                   WHERE singleton=true
                     AND NOT EXISTS (
                       SELECT 1 FROM private.recalculation_requests
                       WHERE status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')
                     )"""
            )
            return dict(updated)

    def admin_fail_recalculation(self, request_id: UUID, message: str, actor: str) -> dict[str, Any]:
        safe_message = str(message or "").strip()
        safe_actor = str(actor or "").strip()[:254]
        if not safe_actor:
            raise ValueError("admin actor is required")
        if not safe_message:
            raise ValueError("failure reason is required")
        if len(safe_message) > 300:
            raise ValueError("failure reason is too long")
        with self._connection() as connection:
            row = connection.execute(
                """UPDATE private.recalculation_requests
                   SET status='FAILED',error_code='ADMIN_FORCED_FAILED',safe_message=%s,
                       admin_actor=%s,admin_action='force_failed',
                       finished_at=now(),updated_at=now()
                   WHERE request_id=%s AND status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')
                   RETURNING *""",
                (safe_message, safe_actor, request_id),
            ).fetchone()
            if row:
                connection.execute(
                    """UPDATE private.recalculation_dispatch
                       SET active=false,updated_at=now()
                       WHERE singleton=true
                         AND NOT EXISTS (
                           SELECT 1 FROM private.recalculation_requests
                           WHERE status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')
                         )"""
                )
                return dict(row)
            existing = connection.execute(
                "SELECT * FROM private.recalculation_requests WHERE request_id=%s",
                (request_id,),
            ).fetchone()
            if not existing:
                raise NotFoundError("recalculation request not found")
            return dict(existing)

    def pipeline_batch(self, checkpoint: int, limit: int = 500) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM private.change_log WHERE change_id>%s ORDER BY change_id LIMIT %s",(checkpoint,min(limit,500))
            ).fetchall()]

    def pipeline_checkpoint(self, name: str = "private-core") -> int:
        with self._connection() as connection:
            row=connection.execute("SELECT change_id FROM private.pipeline_checkpoints WHERE pipeline_name=%s",(name,)).fetchone()
            return row["change_id"] if row else 0

    def advance_pipeline_checkpoint(self, change_id: int, name: str = "private-core") -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO private.pipeline_checkpoints(pipeline_name,change_id,updated_at) VALUES(%s,%s,now())
                   ON CONFLICT(pipeline_name) DO UPDATE SET change_id=GREATEST(private.pipeline_checkpoints.change_id,EXCLUDED.change_id),updated_at=now()""",
                (name,change_id),
            )

    def record_pipeline_status(
        self,
        *,
        valuation_date: date | None,
        result: str,
        execution_name: str | None = None,
        name: str = "private-core",
    ) -> dict[str, Any]:
        if result not in {"running", "succeeded", "failed"}:
            raise ValueError("private pipeline result is invalid")
        execution = (execution_name or "").strip() or None
        if execution is not None:
            execution = execution[:300]
        with self._connection() as connection:
            metrics = connection.execute(
                """WITH checkpoint AS (
                       SELECT COALESCE((
                           SELECT change_id FROM private.pipeline_checkpoints
                           WHERE pipeline_name=%s
                       ), 0) AS value
                   )
                   SELECT
                     checkpoint.value AS checkpoint_change_id,
                     GREATEST(
                       checkpoint.value,
                       COALESCE((SELECT MAX(change_id) FROM private.change_log), 0)
                     ) AS latest_change_id,
                     (SELECT COUNT(*) FROM private.change_log
                       WHERE change_id > checkpoint.value) AS pending_changes,
                     COALESCE((SELECT MAX(ledger_version) FROM private.ledger_events), 0)
                       AS latest_ledger_version
                   FROM checkpoint""",
                (name,),
            ).fetchone()
            row = connection.execute(
                """INSERT INTO control.private_pipeline_status(
                       pipeline_name,checkpoint_change_id,latest_change_id,pending_changes,
                       latest_ledger_version,valuation_date,last_result,execution_name,updated_at
                   ) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,now())
                   ON CONFLICT(pipeline_name) DO UPDATE SET
                       checkpoint_change_id=EXCLUDED.checkpoint_change_id,
                       latest_change_id=EXCLUDED.latest_change_id,
                       pending_changes=EXCLUDED.pending_changes,
                       latest_ledger_version=EXCLUDED.latest_ledger_version,
                       valuation_date=COALESCE(
                           EXCLUDED.valuation_date,
                           control.private_pipeline_status.valuation_date
                       ),
                       last_result=EXCLUDED.last_result,
                       execution_name=EXCLUDED.execution_name,
                       updated_at=now()
                   RETURNING pipeline_name,checkpoint_change_id,latest_change_id,pending_changes,
                             latest_ledger_version,valuation_date,last_result,execution_name,updated_at""",
                (
                    name,
                    metrics["checkpoint_change_id"],
                    metrics["latest_change_id"],
                    metrics["pending_changes"],
                    metrics["latest_ledger_version"],
                    valuation_date,
                    result,
                    execution,
                ),
            ).fetchone()
            return dict(row)

    def portfolio_user_ids_for_pipeline(self, limit: int = 500) -> list[UUID]:
        bounded_limit = min(max(int(limit), 1), 500)
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT user_id FROM private.ledger_events ORDER BY user_id LIMIT %s",
                (bounded_limit,),
            ).fetchall()
            return [row["user_id"] for row in rows]

    def ledger_for_pipeline(self, user_id: UUID) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM private.ledger_events WHERE user_id=%s ORDER BY trade_date,ledger_version",(user_id,)
            ).fetchall()]

    def watchlist_for_pipeline(self, user_id: UUID) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM private.watchlist WHERE user_id=%s ORDER BY updated_at,symbol", (user_id,)
            ).fetchall()]

    def workspace_change_version(self, user_id: UUID) -> int:
        """Owner mutation watermark for a consistent snapshot/version fence."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT change_version FROM private.users WHERE user_id=%s", (user_id,),
            ).fetchone()
            return int(row["change_version"]) if row else 0

    def portfolio_value_history_state(self, user_id: UUID) -> dict[str, Any] | None:
        with self._connection() as connection:
            connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            row = connection.execute(
                """SELECT user_id, synced_from, synced_through,
                          synced_ledger_version, synced_change_version,
                          truncated, last_checked_at
                   FROM private.portfolio_value_history_state
                   WHERE user_id=%s""",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None

    def portfolio_value_history_daily_rows(
        self, user_id: UUID, start: date, end: date,
    ) -> list[dict[str, Any]]:
        with self._connection() as connection:
            connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            rows = connection.execute(
                """SELECT valuation_date, ledger_version, change_version, snapshot_id,
                          currency, market_value, cost_basis, cash_balance, cash_status,
                          status, other_currency_excluded, positions_json
                   FROM private.portfolio_value_history_daily
                   WHERE user_id=%s AND valuation_date >= %s AND valuation_date <= %s
                   ORDER BY valuation_date ASC""",
                (user_id, start, end),
            ).fetchall()
            return [dict(row) for row in rows]

    def upsert_portfolio_value_history_daily(
        self,
        user_id: UUID,
        rows: list[dict[str, Any]],
        *,
        synced_from: date | None = None,
        synced_through: date | None = None,
        synced_ledger_version: int | None = None,
        synced_change_version: int | None = None,
        truncated: bool | None = None,
    ) -> None:
        with self._connection() as connection:
            for row in rows:
                day_raw = row.get("valuation_date") or row.get("date")
                day = day_raw if isinstance(day_raw, date) else date.fromisoformat(str(day_raw)[:10])
                positions = row.get("positions_json")
                if positions is None:
                    positions = row.get("positions") or []
                positions_str = positions if isinstance(positions, str) else json.dumps(
                    positions, separators=(",", ":"), default=str,
                )
                connection.execute(
                    """INSERT INTO private.portfolio_value_history_daily (
                           user_id, valuation_date, ledger_version, change_version,
                           snapshot_id, currency, market_value, cost_basis,
                           cash_balance, cash_status, status, other_currency_excluded,
                           positions_json, updated_at
                       ) VALUES (
                           %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now()
                       )
                       ON CONFLICT (user_id, valuation_date) DO UPDATE SET
                           ledger_version = EXCLUDED.ledger_version,
                           change_version = EXCLUDED.change_version,
                           snapshot_id = EXCLUDED.snapshot_id,
                           currency = EXCLUDED.currency,
                           market_value = EXCLUDED.market_value,
                           cost_basis = EXCLUDED.cost_basis,
                           cash_balance = EXCLUDED.cash_balance,
                           cash_status = EXCLUDED.cash_status,
                           status = EXCLUDED.status,
                           other_currency_excluded = EXCLUDED.other_currency_excluded,
                           positions_json = EXCLUDED.positions_json,
                           updated_at = now()
                       WHERE (EXCLUDED.ledger_version, EXCLUDED.change_version, EXCLUDED.snapshot_id)
                          >= (private.portfolio_value_history_daily.ledger_version,
                              private.portfolio_value_history_daily.change_version,
                              private.portfolio_value_history_daily.snapshot_id)""",
                    (
                        user_id,
                        day,
                        int(row.get("ledger_version") or 0),
                        int(row.get("change_version") or 0),
                        str(row.get("snapshot_id") or ""),
                        str(row.get("currency") or "TWD"),
                        row.get("market_value"),
                        row.get("cost_basis") if row.get("cost_basis") is not None else "0",
                        row.get("cash_balance"),
                        str(row.get("cash_status") or "unavailable"),
                        str(row.get("status") or "partial"),
                        bool(row.get("other_currency_excluded", False)),
                        positions_str,
                    ),
                )
            if any(v is not None for v in (
                synced_from, synced_through, synced_ledger_version,
                synced_change_version, truncated,
            )):
                connection.execute(
                    """INSERT INTO private.portfolio_value_history_state (
                           user_id, synced_from, synced_through,
                           synced_ledger_version, synced_change_version,
                           truncated, last_checked_at, updated_at
                       ) VALUES (%s, %s, %s, %s, %s, %s, now(), now())
                       ON CONFLICT (user_id) DO UPDATE SET
                           synced_from = CASE
                               WHEN private.portfolio_value_history_state.synced_from IS NULL
                                   THEN EXCLUDED.synced_from
                               WHEN EXCLUDED.synced_from IS NULL
                                   THEN private.portfolio_value_history_state.synced_from
                               ELSE LEAST(private.portfolio_value_history_state.synced_from,
                                          EXCLUDED.synced_from)
                           END,
                           synced_through = CASE
                               WHEN private.portfolio_value_history_state.synced_through IS NULL
                                   THEN EXCLUDED.synced_through
                               WHEN EXCLUDED.synced_through IS NULL
                                   THEN private.portfolio_value_history_state.synced_through
                               ELSE GREATEST(private.portfolio_value_history_state.synced_through,
                                             EXCLUDED.synced_through)
                           END,
                           synced_ledger_version = GREATEST(
                               private.portfolio_value_history_state.synced_ledger_version,
                               EXCLUDED.synced_ledger_version
                           ),
                           synced_change_version = GREATEST(
                               private.portfolio_value_history_state.synced_change_version,
                               EXCLUDED.synced_change_version
                           ),
                           truncated = CASE
                               WHEN %s THEN EXCLUDED.truncated
                               ELSE private.portfolio_value_history_state.truncated
                           END,
                           last_checked_at = now(),
                           updated_at = now()""",
                    (
                        user_id,
                        synced_from,
                        synced_through,
                        int(synced_ledger_version or 0),
                        int(synced_change_version or 0),
                        bool(truncated) if truncated is not None else False,
                        truncated is not None,
                    ),
                )

    def investment_profile_for_pipeline(self, user_id: UUID) -> dict[str, Any] | None:
        with self._connection() as connection:
            row=connection.execute("""SELECT user_id,risk_tolerance,investment_horizon,primary_goal,
                                      minimum_cash_ratio,ai_context_opt_in,version,updated_at
                                      FROM private.investment_profiles WHERE user_id=%s""",(user_id,)).fetchone()
            return dict(row) if row else None

    def request_deletion(self, user_id: UUID, key: str) -> dict[str, Any]:
        with self._connection() as connection:
            row=connection.execute(
                """INSERT INTO private.deletion_requests(request_id,user_id,idempotency_key) VALUES(%s,%s,%s)
                   ON CONFLICT(user_id,idempotency_key) DO NOTHING RETURNING *""",
                (uuid4(),user_id,key),
            ).fetchone()
            if not row:
                row=connection.execute("SELECT * FROM private.deletion_requests WHERE user_id=%s AND idempotency_key=%s",(user_id,key)).fetchone()
            return dict(row)

    def deletion_request(self, user_id: UUID, request_id: UUID) -> dict[str, Any]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM private.deletion_requests WHERE user_id=%s AND request_id=%s",
                (user_id, request_id),
            ).fetchone()
            if not row: raise NotFoundError("deletion request not found")
            return dict(row)

    def pending_deletions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM private.deletion_requests WHERE status IN ('QUEUED','CLEANUP_PENDING') ORDER BY requested_at LIMIT %s",(min(limit,20),)
            ).fetchall()]

    def complete_deletion(self, request_id: UUID, user_id: UUID) -> None:
        with self._connection() as connection:
            # Serialize with profile creation before deleting its revisions.
            connection.execute("SELECT user_id FROM private.users WHERE user_id=%s FOR UPDATE", (user_id,))
            connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s::text,0))', (user_id,))
            for table in ('usage_preferences','usage_recent_events','usage_ingest_receipts','usage_user_feature_daily','usage_daily_sessions'):
                connection.execute(f'DELETE FROM private.{table} WHERE user_id=%s', (user_id,))
            connection.execute("DELETE FROM private.assistant_threads WHERE user_id=%s",(user_id,))
            connection.execute("DELETE FROM private.assistant_skill_state WHERE user_id=%s",(user_id,))
            connection.execute("DELETE FROM private.assistant_skill_revisions WHERE user_id=%s",(user_id,))
            for table in ("portfolio_value_history_daily","portfolio_value_history_state","personal_reports","personal_research_requests","personal_strategy_state","personal_strategies","personal_strategy_seeds","analysis_feedback","pending_dividend_events","change_log","mutation_keys","note_index","watchlist","mcp_servers","mcp_oauth_refresh_tokens","mcp_oauth_codes","broker_profile_revisions","investment_profiles","cash_balance_snapshots","current_positions","ledger_events","users"):
                connection.execute(f"DELETE FROM private.{table} WHERE user_id=%s",(user_id,))
            self._sync_supplement_demand(connection)
            connection.execute("""UPDATE private.deletion_requests SET status='COMPLETED',cleanup_pending='{}',completed_at=now()
                                WHERE request_id=%s AND user_id=%s""",(request_id,user_id))

    @staticmethod
    def _next_version(connection: Any, user_id: UUID) -> int:
        return connection.execute("UPDATE private.users SET ledger_version=ledger_version+1 WHERE user_id=%s RETURNING ledger_version",(user_id,)).fetchone()["ledger_version"]

    @staticmethod
    def _next_change_version(connection: Any, user_id: UUID) -> int:
        return connection.execute("UPDATE private.users SET change_version=change_version+1 WHERE user_id=%s RETURNING change_version",(user_id,)).fetchone()["change_version"]

    @staticmethod
    def _change(connection: Any,user_id: UUID,version: int,kind: str,entity: Any,artifact: str | None) -> None:
        connection.execute("INSERT INTO private.change_log(user_id,change_version,kind,entity_id,artifact_ref) VALUES (%s,%s,%s,%s,%s)",(user_id,version,kind,str(entity),artifact))

    @staticmethod
    def _mutation(connection: Any,user_id: UUID,key: str) -> Any:
        return connection.execute("SELECT kind,entity_id FROM private.mutation_keys WHERE user_id=%s AND idempotency_key=%s",(user_id,key)).fetchone()

    @staticmethod
    def _record_mutation(connection: Any,user_id: UUID,key: str,kind: str,entity: Any) -> None:
        connection.execute("INSERT INTO private.mutation_keys(user_id,idempotency_key,kind,entity_id) VALUES(%s,%s,%s,%s)",(user_id,key,kind,str(entity)))

    @staticmethod
    def _position(connection: Any,user_id: UUID,symbol:str,exclude: UUID | None=None) -> Decimal:
        clause=" AND event_id<>%s" if exclude else ""
        row=connection.execute(
            """SELECT COALESCE(sum(CASE WHEN event_action='REVERSAL' THEN -1 ELSE 1 END *
                   CASE WHEN event_type IN ('BUY','STOCK_DIV') THEN shares WHEN event_type='SELL' THEN -shares ELSE 0 END),0) AS shares
               FROM private.ledger_events WHERE user_id=%s AND symbol=%s"""+clause,(user_id,symbol,*([exclude] if exclude else []))
        ).fetchone()
        return row["shares"]

    @staticmethod
    def _require_owned_trade(connection: Any,user_id: UUID,event_id: UUID | None) -> None:
        if event_id and not connection.execute("SELECT 1 FROM private.ledger_events WHERE user_id=%s AND event_id=%s",(user_id,event_id)).fetchone():
            raise NotFoundError("trade event not found")

    @staticmethod
    def _mark_pending_dividends_stale(connection: Any, user_id: UUID, symbol: str, trade_date: date) -> None:
        """補登或更正除權息日前之交易時，將尚未確認之 PENDING 草稿標記為 STALE 等待重算。"""
        exists = connection.execute(
            "SELECT to_regclass('private.pending_dividend_events') AS rel"
        ).fetchone()
        if not exists or exists["rel"] is None:
            return
        connection.execute(
            """UPDATE private.pending_dividend_events
                  SET status = 'STALE', updated_at = now()
                WHERE user_id = %s
                  AND symbol = %s
                  AND status = 'PENDING'
                  AND ex_date > %s""",
            (user_id, str(symbol).strip().upper(), trade_date),
        )

    @staticmethod
    def _load_owner_ledger_events(connection: Any, user_id: UUID) -> tuple[list[dict[str, Any]], int]:
        rows = [dict(row) for row in connection.execute(
            """SELECT event_id, user_id, ledger_version, event_action, event_type,
                      reverses_event_id, replaces_event_id,
                      trade_date, symbol, shares, price, cash_amount, fee, tax, currency
                 FROM private.ledger_events
                WHERE user_id = %s
                ORDER BY trade_date, ledger_version LIMIT 20001""",
            (user_id,),
        ).fetchall()]
        version = max((int(row["ledger_version"]) for row in rows), default=0)
        return rows, version

    @staticmethod
    def _upsert_pending_draft(connection: Any, draft: dict[str, Any]) -> None:
        connection.execute(
            """INSERT INTO private.pending_dividend_events (
                   draft_id, user_id, symbol, company_name, security_type, action_type,
                   ex_date, payment_date, eligible_shares, rate_per_share,
                   gross_cash_amount, estimated_remit_fee, estimated_nhi_fee, net_cash_amount,
                   estimated_stock_shares, fractional_shares, confirmed_stock_shares,
                   status, warnings, ledger_version_at_calc, confirmed_trade_id, user_note,
                   created_at, updated_at
               ) VALUES (
                   %s, %s, %s, %s, %s, %s,
                   %s, %s, %s, %s,
                   %s, %s, %s, %s,
                   %s, %s, %s,
                   %s, %s::jsonb, %s, %s, %s,
                   now(), now()
               )
               ON CONFLICT (user_id, symbol, ex_date, action_type) DO UPDATE SET
                   company_name = EXCLUDED.company_name,
                   security_type = EXCLUDED.security_type,
                   payment_date = EXCLUDED.payment_date,
                   eligible_shares = EXCLUDED.eligible_shares,
                   rate_per_share = EXCLUDED.rate_per_share,
                   gross_cash_amount = EXCLUDED.gross_cash_amount,
                   estimated_remit_fee = EXCLUDED.estimated_remit_fee,
                   estimated_nhi_fee = EXCLUDED.estimated_nhi_fee,
                   net_cash_amount = EXCLUDED.net_cash_amount,
                   estimated_stock_shares = EXCLUDED.estimated_stock_shares,
                   fractional_shares = EXCLUDED.fractional_shares,
                   confirmed_stock_shares = EXCLUDED.confirmed_stock_shares,
                   status = EXCLUDED.status,
                   warnings = EXCLUDED.warnings,
                   ledger_version_at_calc = EXCLUDED.ledger_version_at_calc,
                   confirmed_trade_id = EXCLUDED.confirmed_trade_id,
                   user_note = EXCLUDED.user_note,
                   updated_at = now()
               WHERE private.pending_dividend_events.status NOT IN ('CONFIRMED', 'DISMISSED')""",
            (
                draft["draft_id"],
                draft["user_id"],
                draft["symbol"],
                draft.get("company_name"),
                draft["security_type"],
                draft["action_type"],
                draft["ex_date"],
                draft.get("payment_date"),
                draft["eligible_shares"],
                draft["rate_per_share"],
                draft.get("gross_cash_amount"),
                draft["estimated_remit_fee"],
                draft["estimated_nhi_fee"],
                draft.get("net_cash_amount"),
                draft.get("estimated_stock_shares"),
                draft.get("fractional_shares"),
                draft.get("confirmed_stock_shares"),
                draft["status"],
                json.dumps(draft.get("warnings") or []),
                draft["ledger_version_at_calc"],
                draft.get("confirmed_trade_id"),
                draft.get("user_note"),
            ),
        )

    def upsert_corporate_actions(self, records: list[dict[str, Any]]) -> int:
        """同步寫入公共公司行動資料（僅更新非私人欄位）。"""
        if not records:
            return 0
        with self._connection() as connection:
            for item in records:
                connection.execute(
                    """INSERT INTO control.corporate_actions (
                           action_id, symbol, market, security_type, ex_date, payment_date,
                           action_type, cash_dividend_per_share, stock_dividend_ratio,
                           par_value, source_name, source_updated_at
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (symbol, ex_date, action_type) DO UPDATE SET
                           market = EXCLUDED.market,
                           security_type = EXCLUDED.security_type,
                           payment_date = COALESCE(EXCLUDED.payment_date, control.corporate_actions.payment_date),
                           cash_dividend_per_share = EXCLUDED.cash_dividend_per_share,
                           stock_dividend_ratio = EXCLUDED.stock_dividend_ratio,
                           par_value = EXCLUDED.par_value,
                           source_name = EXCLUDED.source_name,
                           source_updated_at = EXCLUDED.source_updated_at""",
                    (
                        item["action_id"],
                        item["symbol"],
                        item["market"],
                        item.get("security_type", "common_stock"),
                        item["ex_date"],
                        item.get("payment_date"),
                        item["action_type"],
                        item.get("cash_dividend_per_share", Decimal("0")),
                        item.get("stock_dividend_ratio", Decimal("0")),
                        item.get("par_value", Decimal("10")),
                        item.get("source_name", "TWSE"),
                        item.get("source_updated_at"),
                    ),
                )
        return len(records)

    def _refresh_stale_drafts_in_tx(self, connection: Any, user_id: UUID) -> None:
        """對標記為 STALE 的草稿執行確定性重算並回復 PENDING 或自動忽略。"""
        from .dividend_engine import compute_dividend_draft, reconcile_draft_with_existing

        stale_rows = [dict(row) for row in connection.execute(
            "SELECT * FROM private.pending_dividend_events WHERE user_id = %s AND status = 'STALE'",
            (user_id,),
        ).fetchall()]
        if not stale_rows:
            return
        events, ledger_version = self._load_owner_ledger_events(connection, user_id)
        symbols = sorted({str(row["symbol"]) for row in stale_rows})
        identities = self.stock_identities(set(symbols)) if symbols else {}
        actions = {
            (str(row["symbol"]), row["ex_date"], str(row["action_type"])): dict(row)
            for row in connection.execute(
                "SELECT * FROM control.corporate_actions WHERE symbol = ANY(%s)",
                (symbols,),
            ).fetchall()
        }
        for existing in stale_rows:
            key = (str(existing["symbol"]), existing["ex_date"], str(existing["action_type"]))
            action = actions.get(key)
            if action is None:
                continue
            computed = compute_dividend_draft(
                user_id=user_id,
                action=action,
                events=events,
                ledger_version=ledger_version,
                identity=identities.get(str(existing["symbol"])),
            )
            merged = reconcile_draft_with_existing(existing, computed)
            if merged is not None:
                self._upsert_pending_draft(connection, merged)

    @staticmethod
    def _dividend_compare_window(ex_date: date, payment_date: date | None) -> tuple[date, date, str]:
        """計算待確認股利的前後一個月帳本對照區間（涵蓋發放日所在月底）。"""
        if ex_date.month == 1:
            window_start = date(ex_date.year - 1, 12, 1)
        else:
            window_start = date(ex_date.year, ex_date.month - 1, 1)
        next_year = ex_date.year + (1 if ex_date.month == 12 else 0)
        next_month = 1 if ex_date.month == 12 else ex_date.month + 1
        window_end = date(next_year, next_month, calendar.monthrange(next_year, next_month)[1])
        if payment_date is not None:
            pay_month_end = date(
                payment_date.year,
                payment_date.month,
                calendar.monthrange(payment_date.year, payment_date.month)[1],
            )
            window_end = max(window_end, pay_month_end)
        return window_start, window_end, f"{window_start:%Y-%m}～{window_end:%Y-%m}"

    def list_pending_dividends(
        self,
        user_id: UUID,
        *,
        status: str = "PENDING",
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """取得使用者的待確認股利草稿清單、目前帳本版本與前後一個月帳本股利對照。"""
        from .private_pipeline import effective_ledger_events

        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            self._refresh_stale_drafts_in_tx(connection, user_id)
            version = connection.execute(
                "SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s",
                (user_id,),
            ).fetchone()["version"]
            clauses = ["user_id = %s", "status = %s"]
            params: list[Any] = [user_id, status]
            if symbol:
                clauses.append("symbol = %s")
                params.append(symbol.strip().upper())
            items = [dict(row) for row in connection.execute(
                f"""SELECT * FROM private.pending_dividend_events
                     WHERE {' AND '.join(clauses)}
                     ORDER BY ex_date DESC, symbol ASC, action_type ASC""",
                params,
            ).fetchall()]
            if items:
                events, _ = self._load_owner_ledger_events(connection, user_id)
                div_events = [
                    ev
                    for ev in effective_ledger_events(events)
                    if str(ev.get("event_type") or "") in {"CASH_DIV", "STOCK_DIV"}
                ]
                for item in items:
                    ex_val = item["ex_date"]
                    if isinstance(ex_val, str):
                        ex_val = date.fromisoformat(ex_val[:10])
                    pay_val = item.get("payment_date")
                    if isinstance(pay_val, str):
                        pay_val = date.fromisoformat(pay_val[:10])
                    w_start, w_end, w_label = self._dividend_compare_window(ex_val, pay_val)
                    expected_type = "CASH_DIV" if item.get("action_type") == "CASH_DIVIDEND" else "STOCK_DIV"
                    sym = str(item.get("symbol") or "").strip().upper()
                    matches: list[dict[str, Any]] = []
                    for ev in div_events:
                        if str(ev.get("symbol") or "").strip().upper() != sym:
                            continue
                        if str(ev.get("event_type") or "") != expected_type:
                            continue
                        t_date = ev.get("trade_date")
                        if isinstance(t_date, str):
                            t_date = date.fromisoformat(t_date[:10])
                        if isinstance(t_date, date) and w_start <= t_date <= w_end:
                            matches.append(
                                {
                                    "event_id": str(ev["event_id"]),
                                    "trade_date": t_date.isoformat(),
                                    "event_type": str(ev["event_type"]),
                                    "cash_amount": ev.get("cash_amount"),
                                    "shares": ev.get("shares"),
                                    "fee": ev.get("fee"),
                                    "tax": ev.get("tax"),
                                }
                            )
                    matches.sort(key=lambda m: m["trade_date"], reverse=True)
                    item["compare_window_label"] = w_label
                    item["nearby_ledger_dividends"] = matches
            pending_count = connection.execute(
                "SELECT COUNT(*) AS cnt FROM private.pending_dividend_events WHERE user_id = %s AND status = 'PENDING'",
                (user_id,),
            ).fetchone()["cnt"]
        return {
            "pending_count": int(pending_count),
            "ledger_version": int(version),
            "items": items,
        }

    def scan_dividends(
        self,
        user_id: UUID,
        *,
        from_date: date | None = None,
        symbols: list[str] | None = None,
    ) -> dict[str, int]:
        """掃描使用者持股期間之公司行動並產生／重算待確認股利草稿。"""
        from .dividend_engine import compute_dividend_draft, reconcile_draft_with_existing

        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            events, ledger_version = self._load_owner_ledger_events(connection, user_id)
            if not events:
                return {"newly_created": 0, "recalculated": 0, "already_recorded": 0}
            held_symbols = sorted({str(row["symbol"]).strip().upper() for row in events if row.get("symbol")})
            target_symbols = (
                sorted({s.strip().upper() for s in symbols if s.strip()})
                if symbols
                else held_symbols
            )
            if not target_symbols:
                return {"newly_created": 0, "recalculated": 0, "already_recorded": 0}
            earliest_date = from_date or min(row["trade_date"] for row in events)
            actions = [dict(row) for row in connection.execute(
                """SELECT * FROM control.corporate_actions
                    WHERE symbol = ANY(%s) AND ex_date >= %s
                    ORDER BY ex_date ASC, symbol ASC""",
                (target_symbols, earliest_date),
            ).fetchall()]
            if not actions:
                return {"newly_created": 0, "recalculated": 0, "already_recorded": 0}
            identities = self.stock_identities(set(target_symbols))
            existing_rows = {
                (str(row["symbol"]), row["ex_date"], str(row["action_type"])): dict(row)
                for row in connection.execute(
                    "SELECT * FROM private.pending_dividend_events WHERE user_id = %s AND symbol = ANY(%s)",
                    (user_id, target_symbols),
                ).fetchall()
            }
            newly_created = 0
            recalculated = 0
            already_recorded = 0
            for action in actions:
                key = (str(action["symbol"]).strip().upper(), action["ex_date"], str(action["action_type"]))
                existing = existing_rows.get(key)
                computed = compute_dividend_draft(
                    user_id=user_id,
                    action=action,
                    events=events,
                    ledger_version=ledger_version,
                    identity=identities.get(key[0]),
                )
                merged = reconcile_draft_with_existing(existing, computed)
                if merged is None:
                    continue
                if existing is None:
                    self._upsert_pending_draft(connection, merged)
                    if merged["status"] == "ALREADY_RECORDED":
                        already_recorded += 1
                    else:
                        newly_created += 1
                elif existing["status"] in {"CONFIRMED", "DISMISSED"}:
                    continue
                else:
                    self._upsert_pending_draft(connection, merged)
                    if merged["status"] == "ALREADY_RECORDED":
                        already_recorded += 1
                    else:
                        recalculated += 1
        return {
            "newly_created": newly_created,
            "recalculated": recalculated,
            "already_recorded": already_recorded,
        }

    def patch_pending_dividend(self, user_id: UUID, draft_id: UUID, value: Any) -> dict[str, Any]:
        """逐筆微調待確認草稿之匯費、二代健保補充保費、實領金額或實得股數。"""
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            row = connection.execute(
                "SELECT * FROM private.pending_dividend_events WHERE user_id = %s AND draft_id = %s",
                (user_id, draft_id),
            ).fetchone()
            if not row:
                raise NotFoundError("pending dividend draft not found")
            if row["status"] not in {"PENDING", "STALE"}:
                raise ConflictError("已確認或已忽略的股利草稿無法再修改")
            draft = dict(row)
            if draft["action_type"] == "CASH_DIVIDEND":
                remit = (
                    value.estimated_remit_fee
                    if value.estimated_remit_fee is not None
                    else Decimal(str(draft["estimated_remit_fee"]))
                )
                nhi = (
                    value.estimated_nhi_fee
                    if value.estimated_nhi_fee is not None
                    else Decimal(str(draft["estimated_nhi_fee"]))
                )
                gross = Decimal(str(draft["gross_cash_amount"]))
                if value.net_cash_amount is not None:
                    net_cash = value.net_cash_amount
                else:
                    net_cash = max(Decimal("0"), gross - remit - nhi)
                updated = connection.execute(
                    """UPDATE private.pending_dividend_events
                          SET estimated_remit_fee = %s,
                              estimated_nhi_fee = %s,
                              net_cash_amount = %s,
                              user_note = COALESCE(%s, user_note),
                              updated_at = now()
                        WHERE user_id = %s AND draft_id = %s
                        RETURNING *""",
                    (remit, nhi, net_cash, value.user_note, user_id, draft_id),
                ).fetchone()
            else:
                shares = (
                    value.confirmed_stock_shares
                    if value.confirmed_stock_shares is not None
                    else Decimal(str(draft["confirmed_stock_shares"] or 0))
                )
                updated = connection.execute(
                    """UPDATE private.pending_dividend_events
                          SET confirmed_stock_shares = %s,
                              user_note = COALESCE(%s, user_note),
                              updated_at = now()
                        WHERE user_id = %s AND draft_id = %s
                        RETURNING *""",
                    (shares, value.user_note, user_id, draft_id),
                ).fetchone()
            return dict(updated)

    def confirm_pending_dividends(
        self,
        user_id: UUID,
        draft_ids: list[UUID],
        expected_ledger_version: int,
        *,
        trade_date_override: date | None = None,
    ) -> dict[str, Any]:
        """以單一交易與樂觀鎖原子寫入一筆或多筆待確認股利至正式帳本。"""
        from .dividend_engine import eligible_shares_before_ex_date

        unique_ids = list(dict.fromkeys(draft_ids))
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            current_version = int(connection.execute(
                "SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s",
                (user_id,),
            ).fetchone()["version"])
            if current_version != expected_ledger_version:
                raise ConflictError("交易版本已變更，請重新整理待確認股利")

            rows = [dict(row) for row in connection.execute(
                """SELECT * FROM private.pending_dividend_events
                    WHERE user_id = %s AND draft_id = ANY(%s)
                    ORDER BY ex_date ASC, symbol ASC, action_type ASC""",
                (user_id, unique_ids),
            ).fetchall()]
            if len(rows) != len(unique_ids):
                raise NotFoundError("pending dividend draft not found")
            if any(row["status"] != "PENDING" for row in rows):
                raise ConflictError("部分股利草稿狀態非待確認，請重新整理")

            events, _ = self._load_owner_ledger_events(connection, user_id)
            for draft in rows:
                recomputed = eligible_shares_before_ex_date(events, draft["symbol"], draft["ex_date"])
                if recomputed != Decimal(str(draft["eligible_shares"])):
                    connection.execute(
                        "UPDATE private.pending_dividend_events SET status='STALE', updated_at=now() WHERE user_id=%s AND draft_id=%s",
                        (user_id, draft["draft_id"]),
                    )
                    raise ConflictError("除權息前持股已變動，請先重新整理股利推算")

            confirmed_items: list[dict[str, Any]] = []
            for draft in rows:
                event_id = uuid4()
                version = self._next_version(connection, user_id)
                idem_key = f"dividend-draft:{draft['draft_id']}"
                memo = (draft.get("user_note") or "").strip() or (
                    f"自動推算除權息入帳 ({draft['ex_date']})"
                )
                if draft["action_type"] == "CASH_DIVIDEND":
                    fee = Decimal(str(draft["estimated_remit_fee"] or 0))
                    tax = Decimal(str(draft["estimated_nhi_fee"] or 0))
                    net_cash = Decimal(str(draft["net_cash_amount"] or 0))
                    cash_amount = net_cash + fee + tax
                    trade_day = trade_date_override or draft.get("payment_date") or draft["ex_date"]
                    ledger_row = connection.execute(
                        """INSERT INTO private.ledger_events (
                               event_id, user_id, ledger_version, event_action, event_type,
                               trade_date, symbol, shares, price, cash_amount, fee, tax,
                               currency, memo, idempotency_key, fee_rule_snapshot
                           ) VALUES (
                               %s, %s, %s, 'ORIGINAL', 'CASH_DIV',
                               %s, %s, NULL, NULL, %s, %s, %s,
                               'TWD', %s, %s, %s::jsonb
                           ) RETURNING *""",
                        (
                            event_id,
                            user_id,
                            version,
                            trade_day,
                            draft["symbol"],
                            cash_amount,
                            fee,
                            tax,
                            memo[:500],
                            idem_key,
                            json.dumps({"rule_version": "dividend-auto-ledger.v1", "draft_id": str(draft["draft_id"])}),
                        ),
                    ).fetchone()
                else:
                    shares = Decimal(str(draft["confirmed_stock_shares"] or 0))
                    if shares <= 0:
                        raise ConflictError("實得股票股利股數必須大於 0 才可入帳")
                    preferred_day = trade_date_override or draft.get("payment_date") or draft["ex_date"]
                    # 若發放日當時已全數賣出，改用除權息日寫入以符合帳本持倉重播存在性檢核
                    held_on_preferred = eligible_shares_before_ex_date(
                        events, draft["symbol"], preferred_day + timedelta(days=1)
                    )
                    trade_day = preferred_day if held_on_preferred > 0 else draft["ex_date"]
                    ledger_row = connection.execute(
                        """INSERT INTO private.ledger_events (
                               event_id, user_id, ledger_version, event_action, event_type,
                               trade_date, symbol, shares, price, cash_amount, fee, tax,
                               currency, memo, idempotency_key, fee_rule_snapshot
                           ) VALUES (
                               %s, %s, %s, 'ORIGINAL', 'STOCK_DIV',
                               %s, %s, %s, NULL, NULL, 0, 0,
                               'TWD', %s, %s, %s::jsonb
                           ) RETURNING *""",
                        (
                            event_id,
                            user_id,
                            version,
                            trade_day,
                            draft["symbol"],
                            shares,
                            memo[:500],
                            idem_key,
                            json.dumps({"rule_version": "dividend-auto-ledger.v1", "draft_id": str(draft["draft_id"])}),
                        ),
                    ).fetchone()
                    events.append(dict(ledger_row))

                self._change(
                    connection, user_id, self._next_change_version(connection, user_id), "ledger", event_id, None
                )
                connection.execute(
                    """UPDATE private.pending_dividend_events
                          SET status = 'CONFIRMED',
                              confirmed_trade_id = %s,
                              updated_at = now()
                        WHERE user_id = %s AND draft_id = %s""",
                    (event_id, user_id, draft["draft_id"]),
                )
                confirmed_items.append({
                    "draft_id": draft["draft_id"],
                    "event_id": event_id,
                    "ledger_version": version,
                    "event_type": ledger_row["event_type"],
                    "trade_date": ledger_row["trade_date"],
                })

            connection.execute("SELECT private.refresh_current_positions(%s::uuid)", (user_id,))
            self._sync_supplement_demand(connection)
            final_version = int(connection.execute(
                "SELECT COALESCE(MAX(ledger_version),0) AS version FROM private.ledger_events WHERE user_id=%s",
                (user_id,),
            ).fetchone()["version"])
        return {
            "confirmed_count": len(confirmed_items),
            "ledger_version": final_version,
            "items": confirmed_items,
        }

    def dismiss_pending_dividends(
        self,
        user_id: UUID,
        draft_ids: list[UUID],
        *,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """將指定的待確認股利草稿標記為已忽略。"""
        unique_ids = list(dict.fromkeys(draft_ids))
        with self._connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ledger:{user_id}",))
            rows = [dict(row) for row in connection.execute(
                "SELECT draft_id, status FROM private.pending_dividend_events WHERE user_id = %s AND draft_id = ANY(%s)",
                (user_id, unique_ids),
            ).fetchall()]
            if len(rows) != len(unique_ids):
                raise NotFoundError("pending dividend draft not found")
            if any(row["status"] == "CONFIRMED" for row in rows):
                raise ConflictError("已確認入帳的股利草稿不可忽略")
            connection.execute(
                """UPDATE private.pending_dividend_events
                      SET status = 'DISMISSED',
                          user_note = COALESCE(%s, user_note),
                          updated_at = now()
                    WHERE user_id = %s AND draft_id = ANY(%s)""",
                (reason, user_id, unique_ids),
            )
        return {"dismissed_count": len(unique_ids), "draft_ids": unique_ids}

    def scan_all_owners_dividends(self, *, from_date: date | None = None) -> dict[str, Any]:
        """盤後批次替所有有交易紀錄的 Owner 掃描並推算待確認股利草稿。"""
        from .dividend_engine import dividend_auto_scan_enabled

        if not dividend_auto_scan_enabled():
            return {"status": "disabled", "owners_scanned": 0, "newly_created": 0, "recalculated": 0, "already_recorded": 0, "errors": 0}

        with self._connection() as connection:
            rel = connection.execute(
                """SELECT to_regclass('private.pending_dividend_events') AS drafts,
                          to_regclass('control.corporate_actions') AS actions"""
            ).fetchone()
            if not rel or rel["drafts"] is None or rel["actions"] is None:
                return {"status": "skipped", "reason": "schema_not_installed", "owners_scanned": 0, "newly_created": 0, "recalculated": 0, "already_recorded": 0, "errors": 0}
            owner_rows = connection.execute(
                "SELECT DISTINCT user_id FROM private.ledger_events"
            ).fetchall()

        totals = {"status": "succeeded", "owners_scanned": 0, "newly_created": 0, "recalculated": 0, "already_recorded": 0, "errors": 0}
        for row in owner_rows:
            uid = row["user_id"]
            try:
                res = self.scan_dividends(uid, from_date=from_date)
                totals["owners_scanned"] += 1
                totals["newly_created"] += int(res.get("newly_created", 0))
                totals["recalculated"] += int(res.get("recalculated", 0))
                totals["already_recorded"] += int(res.get("already_recorded", 0))
            except Exception:
                totals["errors"] += 1
        if totals["errors"]:
            totals["status"] = "partial"
        return totals

    def list_latest_insight_v2(
        self,
        symbols: list[str],
        session: str = "postmarket",
    ) -> dict[str, dict[str, Any]]:
        """唯讀查詢公共控制面 control.stock_insight_v2_snapshots 最新洞察（不在 Page Load 呼叫 LLM）。"""
        clean_symbols = sorted({str(s).strip().upper() for s in symbols if str(s).strip()})
        if not clean_symbols:
            return {}
        candidates: list[str] = []
        for sym in clean_symbols:
            if "." in sym:
                candidates.append(sym)
            else:
                candidates.extend((sym, f"{sym}.TW", f"{sym}.TWO"))
        candidates = sorted(set(candidates))
        mapped_session = "pre_market" if session == "premarket" else "post_market"
        with self._connection() as connection:
            rel = connection.execute(
                "SELECT to_regclass('control.stock_insight_v2_snapshots') AS rel"
            ).fetchone()
            if not rel or rel["rel"] is None:
                return {}
            rows = connection.execute(
                """SELECT DISTINCT ON (canonical_symbol) canonical_symbol, payload_json
                     FROM control.stock_insight_v2_snapshots
                    WHERE canonical_symbol = ANY(%s)
                      AND session IN (%s, 'holiday')
                    ORDER BY canonical_symbol, as_of_date DESC, updated_at DESC""",
                (candidates, mapped_session),
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        exact_bare: set[str] = set()
        for row in rows:
            raw_payload = row.get("payload_json")
            if raw_payload is None:
                continue
            payload = (
                json.loads(raw_payload)
                if isinstance(raw_payload, str)
                else dict(raw_payload)
            )
            canonical = str(row["canonical_symbol"]).strip().upper()
            result[canonical] = payload
            bare = canonical.split(".", 1)[0]
            if canonical == bare:
                result[bare] = payload
                exact_bare.add(bare)
            elif bare not in exact_bare and bare not in result:
                result[bare] = payload
        return result


def repository_from_env() -> PostgresWorkspaceRepository:
    from packages.postgres_bundle import load_postgres_bundle
    load_postgres_bundle("JANUS_API_POSTGRES_BUNDLE", {
        "PRIVATE_DATABASE_URL": "database_url",
        "PRIVATE_CATALOG_PASSWORD": "catalog_password",
        "CORE_CATALOG_PASSWORD": "core_catalog_password",
    })
    return PostgresWorkspaceRepository(os.getenv("PRIVATE_DATABASE_URL", ""))
