"""Persistent DB-first latest-price resolver for TWSE/TPEx cash instruments."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import logging
from contextlib import nullcontext
from time import monotonic

from .intraday_quotes import TAIPEI, market_phase

LOGGER = logging.getLogger(__name__)
ROUTE_VERSION = "latest-price.v2"
TTL_SECONDS = 15
STALE_WINDOW_SECONDS = 120
INDEX_TTL_SECONDS = 15
MANUAL_THROTTLE_SECONDS = 10


def _timestamp(value):
    if value in {None, ""}:
        return None
    if isinstance(value, datetime):
        return value
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=TAIPEI)
    except ValueError:
        return None


def _strict_timestamp(value):
    if value in {None, ""}:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _day(row):
    raw = row.get("price_date")
    if raw:
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            pass
    at = _timestamp(row.get("quote_at"))
    return at.astimezone(TAIPEI).date() if at else None


class QuoteRouter:
    def __init__(self, repository, source, tpex_source=None):
        self.repository, self.source = repository, source
        self._index_attempt_at = None
        if tpex_source is None:
            from .tpex_quotes import TpexDailyQuotes
            tpex_source = TpexDailyQuotes()
        self.tpex_source = tpex_source

    def _live(self, identities):
        reader = getattr(self.repository, "last_quotes", None)
        return reader(identities) if reader is not None else {}

    def _eod(self, identities):
        reader = getattr(self.repository, "eod_quotes", None)
        return reader(identities) if reader is not None else {}

    def read(self, identities, *, now=None):
        now = now or datetime.now(TAIPEI)
        live = self._live(identities)
        # During regular trading hours a provider-authored same-day quote
        # necessarily outranks the previous official close. Avoid an
        # unnecessary per-owner PostgreSQL EOD lookup on the hot read path.
        # The EOD lookup remains mandatory for missing/older observations and
        # after the closing handoff so official closes retain precedence.
        current_day = now.astimezone(TAIPEI).date()
        regular = market_phase(now) == "regular"
        needs_eod = {
            symbol: identity for symbol, identity in identities.items()
            if not (regular
                    and live.get(symbol, {}).get("source") in {"shioaji", "twse_mis"}
                    and _day(live[symbol]) == current_day)
        }
        eod = self._eod(needs_eod) if needs_eod else {}
        result = {}
        for symbol in identities:
            live_row = dict(live.get(symbol) or {})
            eod_row = dict(eod.get(symbol) or {})
            live_day, eod_day = _day(live_row), _day(eod_row)
            # A future-dated or undated serving row cannot outrank a real
            # observation, and must never be labelled as today's final close.
            if (eod_row and eod_day is not None and
                    eod_day <= now.astimezone(TAIPEI).date() and
                    (not live_row or live_day is None or eod_day >= live_day)):
                result[symbol] = {
                    **eod_row,
                    "source": "core_ohlcv",
                    "route_version": ROUTE_VERSION,
                    # A last-success Core close remains readable for a suspended
                    # security, but it is not a current quote indefinitely.
                    "state": ("eod_final" if eod_day is not None and
                              0 <= (now.astimezone(TAIPEI).date() - eod_day).days <= 7
                              else "stale"),
                    "is_final": True,
                    "price_date": eod_day.isoformat() if eod_day else eod_row.get("price_date"),
                }
                continue
            if not live_row:
                continue
            if live_row.get("source") == "tpex_openapi_eod":
                # Persistent TPEx official close is not a TWSE MIS tick.
                # Published Core wins for the same or newer trade date.
                if live_day is not None and 0 <= (now.astimezone(TAIPEI).date() - live_day).days <= 7:
                    result[symbol] = {
                        **live_row, "source": "tpex_openapi_eod",
                        "route_version": ROUTE_VERSION,
                        "state": "eod_final", "is_final": True,
                        "price_date": live_day.isoformat(),
                    }
                else:
                    result[symbol] = {
                        **live_row, "state": "stale", "is_final": True,
                        "price_date": live_day.isoformat() if live_day else None,
                    }
                continue
            at = _timestamp(live_row.get("quote_at"))
            received = _timestamp(live_row.get("received_at"))
            phase = market_phase(now)
            same_day = at is not None and at.astimezone(TAIPEI).date() == now.astimezone(TAIPEI).date()
            age = (now - received).total_seconds() if received is not None else None
            tick_age = (now - at).total_seconds() if at is not None else None
            if (same_day and phase == "regular" and age is not None
                and tick_age is not None and 0 <= age <= STALE_WINDOW_SECONDS
                and 0 <= tick_age <= STALE_WINDOW_SECONDS):
                state = "intraday"
            elif same_day and phase != "regular":
                state = "closing_pending_eod"
            else:
                state = "stale"
            # The newest legitimate MIS observation may be older than 120s
            # and newer than the latest official close. Keep it as an
            # explicitly STALE/indicative observation; the owner UI can value
            # holdings without falsely marking it as a real-time quote.
            # The formally publishable total remains independently gated.
            result[symbol] = {
                **live_row,
                "source": live_row.get("source") if live_row.get("source") in {"shioaji", "twse_mis"} else "twse_mis",
                "route_version": ROUTE_VERSION,
                "state": state,
                "is_final": False,
                "price_date": live_day.isoformat() if live_day else None,
            }
        return result

    def _due(self, identities, *, force=False, now=None):
        now = now or datetime.now(TAIPEI)
        current = self._live(identities)
        due = {}
        for symbol, identity in identities.items():
            market = str(identity.get("market", "")).upper()
            if identity.get("enabled") is False or market not in {"TWSE", "TWSE_INDEX", "TPEX", "OTC", "TPEX_UNVERIFIED"}:
                continue
            threshold = MANUAL_THROTTLE_SECONDS if force else (INDEX_TTL_SECONDS if symbol == "TAIEX" else TTL_SECONDS)
            row = current.get(symbol)
            received = _timestamp(row.get("received_at")) if row else None
            if received is None or (now - received).total_seconds() >= threshold:
                due[symbol] = identity
        return due

    def refresh(self, identities, *, force=False, now=None):
        # Distributed singleflight: a PostgreSQL advisory session lock is
        # held across upstream I/O and quote persistence. Recheck TTL inside.
        if "TAIEX" in identities and len(identities) > 1:
            index = self.refresh({"TAIEX": identities["TAIEX"]}, force=force, now=now)
            stocks = self.refresh({s: v for s, v in identities.items() if s != "TAIEX"}, force=force, now=now)
            statuses = {index["status"], stocks["status"]}
            updated = index["updated"] + stocks["updated"]
            return {"status": "updated" if updated else ("in_flight" if "in_flight" in statuses else ("unavailable" if "unavailable" in statuses else "fresh")),
                    "requested": index["requested"] + stocks["requested"], "updated": updated}
        guard = (getattr(self.repository, "index_quote_refresh_guard", None)
                 if set(identities) == {"TAIEX"} else None)
        guard = guard or getattr(self.repository, "quote_refresh_guard", None)
        with (guard() if guard is not None else nullcontext(True)) as acquired:
            if not acquired:
                return {"status": "in_flight", "requested": 0, "updated": 0}
            return self._refresh_unlocked(identities, force=force, now=now)

    def _refresh_unlocked(self, identities, *, force=False, now=None):
        now = now or datetime.now(TAIPEI)
        due = self._due(identities, force=force, now=now)
        if not due:
            return {"status": "fresh", "requested": 0, "updated": 0}
        if set(due) == {"TAIEX"}:
            # Receipt timestamps are provider observations, not poll times.
            # Do not fake their freshness just to suppress repeated polls
            # when a stream returns the same tick or has no data.
            threshold = MANUAL_THROTTLE_SECONDS if force else INDEX_TTL_SECONDS
            elapsed = ((now - self._index_attempt_at).total_seconds()
                       if self._index_attempt_at is not None else None)
            if elapsed is not None and 0 <= elapsed < threshold:
                return {"status": "throttled", "requested": 0, "updated": 0}
            self._index_attempt_at = now
        try:
            rows = self.source.prices(due)
            received = datetime.now(TAIPEI)
            successful = {}
            for symbol, row in rows.items():
                if symbol not in due:
                    continue
                try:
                    price = Decimal(str(row["price"]))
                    at = _strict_timestamp(row["quote_at"])
                    raw_received = row.get("received_at")
                    source_received = _strict_timestamp(raw_received) if raw_received not in {None, ""} else received
                    if (
                        not price.is_finite()
                        or price <= 0
                        or at is None
                        or source_received is None
                        or at > source_received
                        or source_received > received
                    ):
                        continue
                except (KeyError, ValueError, TypeError, InvalidOperation):
                    continue
                try:
                    prior = Decimal(str(row.get("previous_close"))) if row.get("previous_close") is not None else None
                    if prior is not None and (not prior.is_finite() or prior <= 0):
                        prior = None
                except (ValueError, TypeError, InvalidOperation):
                    prior = None
                successful[symbol] = {
                    **row,
                    "previous_close": str(prior) if prior is not None else None,
                    "received_at": source_received.isoformat(),
                    "session": "regular" if market_phase(at) == "regular" else "off_session",
                    "source": row.get("source") if row.get("source") in {"shioaji", "twse_mis"} else "twse_mis",
                    "route_version": ROUTE_VERSION,
                }
            if not successful:
                # Bounded operational counts only: no symbols, owner IDs,
                # source bodies, token content or private holdings in logs.
                LOGGER.warning(
                    "quote refresh yielded no accepted rows: requested=%d parsed=%d",
                    len(due), len(rows),
                )
            if successful:
                writer = getattr(self.repository, "save_last_quotes", None)
                if writer is None:
                    raise RuntimeError("persistent quote writer unavailable")
                writer(successful)
            return {"status": "updated" if successful else "unavailable", "requested": len(due), "updated": len(successful)}
        except Exception as error:
            # Preserve the HTTP *status* when the direct/proxy source fails.
            # Never log the URL, raw body or exception string (which could
            # expose account details or service tokens).
            from urllib.error import HTTPError
            code = error.code if isinstance(error, HTTPError) else None
            LOGGER.warning("quote refresh unavailable: %s http_status=%s",
                           type(error).__name__, code if code is not None else "none")
            return {"status": "unavailable", "requested": len(due), "updated": 0}


    def refresh_tpex(self, identities, *, now=None, as_of=None):
        """Persist official daily sessions, then update latest operational quote.

        The historical write is independent of the latest quote's freshness;
        otherwise an older PIT date becomes irretrievable after next close.
        """
        now = now or datetime.now(TAIPEI)
        scoped = {symbol for symbol, identity in identities.items()
                  if str(identity.get("market") or "").upper()
                  in {"TPEX", "TPEX_UNVERIFIED", "OTC"}
                  and identity.get("enabled") is not False}
        if not scoped:
            return {"status": "idle", "requested": 0, "updated": 0}
        try:
            current = self._live({s: identities[s] for s in scoped})
            persisted = self._eod({s: identities[s] for s in scoped})
            local = now.astimezone(TAIPEI)
            expected_day = as_of or local.date()
            if as_of is None and (local.weekday() >= 5 or (local.hour, local.minute) < (14, 30)):
                expected_day -= timedelta(days=1)
                while expected_day.weekday() >= 5:
                    expected_day -= timedelta(days=1)
            missing_history = set()
            history_reader = getattr(self.repository, "official_eod_quotes", None)
            if history_reader is not None:
                known = history_reader(scoped, expected_day)
                missing_history = {
                    symbol for symbol in scoped if symbol not in known or
                    (as_of is not None and
                     _day(known[symbol]) is not None and _day(known[symbol]) < expected_day)
                }
            due = {
                symbol for symbol in scoped
                if (_day(persisted.get(symbol, {})) is None or _day(persisted[symbol]) < expected_day)
                and (current.get(symbol, {}).get("source") != "tpex_openapi_eod"
                     or _day(current[symbol]) is None or _day(current[symbol]) < expected_day)
            } | missing_history
            if not due:
                return {"status": "fresh", "requested": 0, "updated": 0}
            history = {}
            # Rolling OpenAPI may return HTML/JSONDecodeError in Cloud Run.
            # Dated official history remains independently eligible and
            # checks TPEx's response date; never label newer data as past.
            try:
                history = self.tpex_source.history(due, now)
            except Exception as error:
                LOGGER.warning("official TPEx rolling source unavailable: %s",
                               type(error).__name__)
            on_day = getattr(self.tpex_source, "dated_history", None)
            if on_day is not None:
                covered = {symbol for symbol, rows in history.items()
                           if any(_day(row) == expected_day for row in rows)}
                wanted = due - covered
                if wanted:
                    try:
                        dated = on_day(wanted, expected_day, now)
                        for symbol, records in dated.items():
                            history.setdefault(symbol, []).extend(records)
                    except Exception as error:
                        LOGGER.warning("official TPEx exact-date source unavailable: %s",
                                       type(error).__name__)
            if history:
                writer = getattr(self.repository, "save_official_eod_quotes", None)
                if writer is not None:
                    writer(history)
                latest = {symbol: max(records, key=lambda row: row["price_date"])
                          for symbol, records in history.items() if records}
                if latest:
                    writer_latest = getattr(self.repository, "save_last_quotes", None)
                    if writer_latest is None:
                        raise RuntimeError("persistent latest quote writer unavailable")
                    writer_latest(latest)
            return {"status": "updated" if history else "unavailable",
                    "requested": len(due), "updated": len(history)}
        except Exception as error:
            LOGGER.warning("official TPEx EOD refresh unavailable: %s", type(error).__name__)
            return {"status": "unavailable", "requested": len(scoped), "updated": 0}

    def resolve(self, identities, *, refresh=False, force=False, now=None):
        # Keep the caller's time for refresh scheduling, but evaluate freshness
        # AFTER network I/O. A newly arrived tick can otherwise be later than
        # the timestamp taken before a slow candidate cold start and appear
        # incorrectly STALE (negative tick age).
        started = monotonic()
        refresh_result = {"status": "idle", "requested": 0, "updated": 0}
        if refresh:
            refresh_result = self.refresh(identities, force=force, now=now)
        read_at = now + timedelta(seconds=max(0, monotonic() - started)) if now is not None else None
        return self.read(identities, now=read_at), refresh_result
