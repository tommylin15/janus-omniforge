"""Checkpointed PostgreSQL-to-Private-Iceberg normalization and marts."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import reduce
from hashlib import sha256
from math import exp
import json
import os
from typing import Any, Callable, Iterable
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ZERO = Decimal("0")


def ledger_net_cash_flow(row: dict[str, Any]) -> Decimal | None:
    event_type=row.get("event_type")
    fee=Decimal(str(row.get("fee") or 0)); tax=Decimal(str(row.get("tax") or 0))
    if event_type=="BUY": return -(Decimal(str(row["shares"]))*Decimal(str(row["price"]))+fee+tax)
    if event_type=="SELL": return Decimal(str(row["shares"]))*Decimal(str(row["price"]))-fee-tax
    if event_type=="CASH_DIV": return Decimal(str(row["cash_amount"]))-fee-tax
    return None


try: TAIPEI = ZoneInfo("Asia/Taipei")
except ZoneInfoNotFoundError: TAIPEI = timezone(timedelta(hours=8))


class CorePriceReader:
    def __init__(self, catalog: Any) -> None: self.catalog=catalog

    @classmethod
    def from_env(cls) -> "CorePriceReader":
        from pyiceberg.catalog.sql import SqlCatalog
        from sqlalchemy import URL
        names=("POSTGRES_HOST","POSTGRES_DB","CORE_CATALOG_USER","CORE_CATALOG_PASSWORD","CORE_ICEBERG_WAREHOUSE","GCP_PROJECT_ID")
        values={name:os.getenv(name,"") for name in names}; missing=[name for name,value in values.items() if not value]
        if missing: raise ValueError(f"missing Core price settings: {','.join(missing)}")
        uri=URL.create("postgresql+psycopg",username=values["CORE_CATALOG_USER"],password=values["CORE_CATALOG_PASSWORD"],
                       host=values["POSTGRES_HOST"],port=5432,database=values["POSTGRES_DB"],
                       query={"sslmode":os.getenv("POSTGRES_SSLMODE","require"),"options":"-csearch_path=catalog"})
        return cls(SqlCatalog("janus",type="sql",uri=uri,warehouse=values["CORE_ICEBERG_WAREHOUSE"],
                   init_catalog_tables="false",**{"py-io-impl":"pyiceberg.io.pyarrow.PyArrowFileIO","gcs.project-id":values["GCP_PROJECT_ID"],
                   "pool_size":1,"max_overflow":0,"pool_timeout":5}))

    def __call__(self, symbols: set[str], valuation_date: date) -> dict[str, tuple[Decimal, date]]:
        if not symbols or not self.catalog.table_exists("core.ohlcv_v1"): return {}
        from pyiceberg.expressions import And, EqualTo, LessThanOrEqual, Or
        symbol_filter=reduce(Or,(EqualTo("symbol",symbol) for symbol in sorted(symbols)))
        rows=self.catalog.load_table("core.ohlcv_v1").scan(
            row_filter=And(symbol_filter,LessThanOrEqual("trade_date",valuation_date)),
            selected_fields=("symbol","trade_date","close")).to_arrow().to_pylist()
        latest:dict[str,dict[str,Any]]={}
        for row in rows:
            if row["symbol"] not in latest or row["trade_date"]>latest[row["symbol"]]["trade_date"]: latest[row["symbol"]]=row
        return {symbol:(Decimal(str(row["close"])),row["trade_date"].date()
                        if isinstance(row["trade_date"],datetime) else row["trade_date"])
                for symbol,row in latest.items()}

    def latest_valuation_date(self, eligible_through: date) -> date:
        identifier="core.ohlcv_v1"
        if not self.catalog.table_exists(identifier):
            raise ValueError("no persisted OHLCV is available for valuation")
        from pyiceberg.expressions import LessThanOrEqual
        rows=self.catalog.load_table(identifier).scan(
            row_filter=LessThanOrEqual("trade_date",eligible_through),
            selected_fields=("trade_date",)).to_arrow().to_pylist()
        dates=[value.date() if isinstance(value:=row["trade_date"],datetime)
               else value if isinstance(value,date) else date.fromisoformat(str(value)) for row in rows]
        if not dates: raise ValueError("no eligible persisted valuation date is available")
        return max(dates)

    def memberships(self, symbols: set[str], valuation_date: date) -> dict[str, list[dict[str, Any]]]:
        identifier="mart.mart_sector_rotation_daily_v1"
        if not symbols or not self.catalog.table_exists(identifier): return {}
        from pyiceberg.expressions import LessThanOrEqual
        rows=self.catalog.load_table(identifier).scan(
            row_filter=LessThanOrEqual("analysis_date",valuation_date),limit=10_000).to_arrow().to_pylist()
        latest:dict[str,dict[str,Any]]={}
        for row in rows:
            industry=str(row.get("industry") or row.get("scope_id") or "")
            if industry and (industry not in latest or row["analysis_date"]>latest[industry]["analysis_date"]): latest[industry]=row
        result:dict[str,list[dict[str,Any]]]=defaultdict(list)
        for industry,row in latest.items():
            payload=json.loads(row["payload_json"])
            for symbol in payload.get("membership_snapshot",[]):
                if symbol in symbols:
                    result[symbol].append({"industry":industry,"effective_date":str(row["analysis_date"]),
                        "membership_snapshot_hash":row["membership_snapshot_hash"],
                        "provenance_id":"sha256:"+sha256(str(row["artifact_ref"]).encode()).hexdigest()})
        return dict(result)


def xirr(cash_flows: Iterable[tuple[date, Decimal]]) -> dict[str, Any]:
    flows=sorted((day,Decimal(str(amount))) for day,amount in cash_flows if amount)
    if len(flows)<2 or not any(amount<0 for _,amount in flows) or not any(amount>0 for _,amount in flows):
        return {"status":"insufficient_data","value":None}
    origin=flows[0][0]
    def npv(log_rate: float) -> float:
        return sum(float(amount)*exp(max(-700,min(700,-log_rate*((day-origin).days/365.0)))) for day,amount in flows)
    roots=[]; left=-9.0; left_value=npv(left)
    for step in range(1,361):
        right=-9.0+step*.05; right_value=npv(right)
        if left_value==0: roots.append(left)
        elif left_value*right_value<0:
            low,high=left,right
            for _ in range(80):
                middle=(low+high)/2; value=npv(middle)
                if npv(low)*value<=0: high=middle
                else: low=middle
            roots.append((low+high)/2)
        left,left_value=right,right_value
    unique=[]
    for root in roots:
        rate=exp(root)-1
        if not any(abs(rate-known)<1e-7 for known in unique): unique.append(rate)
    if not unique: return {"status":"no_root","value":None}
    if len(unique)>1: return {"status":"multiple_roots","value":None}
    return {"status":"available","value":round(unique[0],10)}


def calculate_risk_marts(events: Iterable[dict[str, Any]], positions: list[dict[str, Any]],
                         profile: dict[str, Any] | None, memberships: dict[str,list[dict[str,Any]]],
                         valuation_date: date) -> dict[str,list[dict[str,Any]]]:
    rows=list(events); user_id=str(rows[0]["user_id"]) if rows else str(profile["user_id"]) if profile else ""
    ledger_version=max((int(row["ledger_version"]) for row in rows),default=0)
    common={"user_id":user_id,"ledger_version":ledger_version,"valuation_date":valuation_date.isoformat()}
    totals:dict[str,dict[str,Any]]=defaultdict(lambda:{"market_value":ZERO,"cost_basis":ZERO,
        "missing_price_count":0,"stale_price_count":0,"affected_symbols":set()})
    exposure:dict[tuple[str,str],dict[str,Any]]=defaultdict(lambda:{"market_value":ZERO,"symbols":set(),"memberships":[]})
    for position in positions:
        currency=position["currency"]; total=totals[currency]
        total["cost_basis"]+=Decimal(str(position["average_cost"]))*Decimal(str(position["shares"]))
        if position.get("price_status")=="stale":
            total["stale_price_count"]+=1; total["affected_symbols"].add(position["symbol"])
        if position["market_value"] is None:
            total["missing_price_count"]+=1; total["affected_symbols"].add(position["symbol"]); continue
        value=Decimal(str(position["market_value"])); total["market_value"]+=value
        refs=memberships.get(position["symbol"],[])
        if not refs: refs=[{"industry":"unclassified","effective_date":None,"membership_snapshot_hash":None,"provenance_id":None}]
        share=value/len(refs)
        for ref in refs:
            bucket=exposure[(currency,ref["industry"])]
            bucket["market_value"]+=share; bucket["symbols"].add(position["symbol"]); bucket["memberships"].append({"symbol":position["symbol"],**ref})
    exposure_rows=[]
    for (currency,industry),value in exposure.items():
        snapshot=json.dumps(sorted(value["memberships"],key=lambda row:(row["symbol"],row["industry"])),sort_keys=True,separators=(",",":"))
        exposure_rows.append({**common,"currency":currency,"industry":industry,"market_value":value["market_value"],
            "portfolio_ratio":value["market_value"]/totals[currency]["market_value"] if totals[currency]["market_value"] else None,
            "allocation_method":"equal_weight_per_membership_v1","symbols":json.dumps(sorted(value["symbols"])),
            "membership_snapshot":snapshot,"membership_snapshot_hash":"sha256:"+sha256(snapshot.encode()).hexdigest()})
    active_ids={str(row["reverses_event_id"]) for row in rows if row.get("event_action")=="REVERSAL"}
    active=[row for row in rows if row.get("event_action")!="REVERSAL" and str(row["event_id"]) not in active_ids]
    performance=[]
    for currency in sorted({row["currency"] for row in active}):
        flows=[]
        for row in active:
            if row["currency"]!=currency: continue
            fee=Decimal(str(row.get("fee") or 0)); tax=Decimal(str(row.get("tax") or 0))
            if row["event_type"]=="BUY": amount=-(Decimal(str(row["shares"]))*Decimal(str(row["price"]))+fee+tax)
            elif row["event_type"]=="SELL": amount=Decimal(str(row["shares"]))*Decimal(str(row["price"]))-fee-tax
            elif row["event_type"]=="CASH_DIV": amount=Decimal(str(row["cash_amount"]))-fee-tax
            else: continue
            flows.append((row["trade_date"],amount))
        terminal=totals[currency]["market_value"]
        if terminal: flows.append((valuation_date,terminal))
        result={"status":"insufficient_data","value":None} if (
            totals[currency]["missing_price_count"] or totals[currency]["stale_price_count"]
        ) else xirr(flows)
        performance.append({**common,"year":valuation_date.year,"currency":currency,"xirr_status":result["status"],
            "xirr":result["value"],"cash_flow_count":len(flows),"method":"xirr_actual_365_v1"})
    scenarios=(("broad_market_down_20",Decimal("-0.20")),("sector_shock_down_30",Decimal("-0.30")),
               ("liquidity_shock_down_15",Decimal("-0.15")))
    stress=[]; summary=[]
    minimum_cash=Decimal(str(profile["minimum_cash_ratio"])) if profile and profile.get("minimum_cash_ratio") is not None else None
    for currency,total in totals.items():
        for scenario,shock in scenarios:
            stress.append({**common,"currency":currency,"scenario_id":scenario,"shock":shock,
                "portfolio_value_before":total["market_value"],"portfolio_value_after":total["market_value"]*(1+shock),
                "loss":total["market_value"]*shock,"cash_safety_status":"insufficient_data","cash_ratio":None,
                "minimum_cash_ratio":minimum_cash,"valuation_status":("partial" if total["missing_price_count"] else
                    "stale" if total["stale_price_count"] else "available"),
                "method":"deterministic_parallel_shock_v1"})
        affected=bool(total["missing_price_count"] or total["stale_price_count"])
        market_value=None if affected else total["market_value"]
        unrealized_pnl=None if affected else total["market_value"]-total["cost_basis"]
        unrealized_return=(unrealized_pnl/total["cost_basis"] if unrealized_pnl is not None and total["cost_basis"] else None)
        affected_symbols=json.dumps(sorted(total["affected_symbols"]),separators=(",",":"))
        summary.append({**common,"currency":currency,"market_value":market_value,"cost_basis":total["cost_basis"],
            "unrealized_pnl":unrealized_pnl,"unrealized_return":unrealized_return,
            "aggregate_status":"withheld" if affected else "available",
            "affected_symbol_count":len(total["affected_symbols"]),"affected_symbols":affected_symbols,
            "missing_price_count":total["missing_price_count"],"stale_price_count":total["stale_price_count"],
            "valuation_status":("partial" if total["missing_price_count"] else
                "stale" if total["stale_price_count"] else "available"),"cash_safety_status":"insufficient_data",
            "cash_ratio":None,"minimum_cash_ratio":minimum_cash})
    return {"mart_user_exposure":exposure_rows,"mart_user_annual_performance":performance,
            "mart_user_stress_tests":stress,"mart_user_portfolio_summary":summary}


def stock_identity(identity: dict[str, Any] | None) -> tuple[str | None, str, str | None]:
    name = str(identity.get("name") or "").strip() if identity else ""
    if not name:
        return None, "missing", "stock_master_name_missing" if identity else "stock_master_not_found"
    return name, "available" if identity.get("enabled") is True else "disabled", None


def effective_ledger_events(rows):
    """Corrections keep the original same-day position in the trade sequence."""
    by_id = {str(row['event_id']): row for row in rows}
    reversed_ids = {str(row['reverses_event_id']) for row in rows if row.get('event_action') == 'REVERSAL'}
    orders = {}
    def order(row):
        path = []
        seen = set()
        while str(row['event_id']) not in orders:
            key = str(row['event_id'])
            if key in seen:
                raise ValueError('ledger correction lineage cycle')
            seen.add(key)
            path.append(key)
            parent = by_id.get(str(row.get('replaces_event_id')))
            if parent is None:
                orders[key] = row['ledger_version']
                break
            row = parent
        version = orders[str(row['event_id'])]
        for key in path:
            orders[key] = version
        return version
    active = [row for row in rows if row.get('event_action') != 'REVERSAL' and str(row['event_id']) not in reversed_ids]
    return sorted(active, key=lambda row: (row['trade_date'], order(row)))


def calculate_marts(events: Iterable[dict[str, Any]], prices: dict[str, Decimal | tuple[Decimal, date] | None],
                    valuation_date: date, identities: dict[str, dict[str, Any]] | None = None) -> dict[str, list[dict[str, Any]]]:
    rows=list(events); identities=identities or {}
    states:dict[tuple[str,str,str],dict[str,Any]]={}
    annual:dict[tuple[str,int,str],dict[str,Any]]=defaultdict(lambda:{"realized_pnl":ZERO,"fees":ZERO,"taxes":ZERO,"cash_dividends":ZERO,"transaction_count":0})
    monthly:dict[tuple[str,int,int,str],dict[str,Any]]=defaultdict(lambda:{"purchase_outflow":ZERO,"sale_proceeds":ZERO,
        "cash_dividends":ZERO,"realized_pnl":ZERO,"fees":ZERO,"taxes":ZERO,"transaction_count":0})
    by_symbol:dict[tuple[str,int,str,str],dict[str,Any]]=defaultdict(lambda:{"purchase_outflow":ZERO,"sale_proceeds":ZERO,
        "cash_dividends":ZERO,"realized_pnl":ZERO,"fees":ZERO,"taxes":ZERO,"transaction_count":0})
    realized_rows=[]
    ledger_version=max((int(row["ledger_version"]) for row in rows),default=0)
    for row in effective_ledger_events(rows):
        user_id,symbol,currency=str(row["user_id"]),row["symbol"],row["currency"]
        key=(user_id,symbol,currency); state=states.setdefault(key,{"shares":ZERO,"cost":ZERO,"realized":ZERO})
        shares=Decimal(str(row.get("shares") or 0)); price=Decimal(str(row.get("price") or 0))
        fee=Decimal(str(row.get("fee") or 0)); tax=Decimal(str(row.get("tax") or 0))
        bucket=annual[(user_id,row["trade_date"].year,currency)]
        bucket["fees"]+=fee; bucket["taxes"]+=tax; bucket["transaction_count"]+=1
        month=monthly[(user_id,row["trade_date"].year,row["trade_date"].month,currency)]
        month["fees"]+=fee; month["taxes"]+=tax; month["transaction_count"]+=1
        symbol_bucket=by_symbol[(user_id,row["trade_date"].year,symbol,currency)]
        symbol_bucket["fees"]+=fee; symbol_bucket["taxes"]+=tax; symbol_bucket["transaction_count"]+=1
        if row["event_type"]=="BUY":
            state["shares"]+=shares; state["cost"]+=shares*price+fee+tax
            outflow=-(ledger_net_cash_flow(row) or ZERO)
            month["purchase_outflow"]+=outflow; symbol_bucket["purchase_outflow"]+=outflow
        elif row["event_type"]=="SELL":
            average=state["cost"]/state["shares"] if state["shares"] else ZERO
            realized=shares*price-fee-tax-shares*average
            state["shares"]-=shares; state["cost"]-=shares*average; state["realized"]+=realized; bucket["realized_pnl"]+=realized
            proceeds=ledger_net_cash_flow(row) or ZERO
            month["sale_proceeds"]+=proceeds; month["realized_pnl"]+=realized
            symbol_bucket["sale_proceeds"]+=proceeds; symbol_bucket["realized_pnl"]+=realized
            realized_rows.append({"user_id":user_id,"symbol":symbol,"currency":currency,"event_id":str(row["event_id"]),"realized_pnl":realized})
        elif row["event_type"]=="STOCK_DIV": state["shares"]+=shares
        elif row["event_type"]=="CASH_DIV":
            cash=Decimal(str(row.get("cash_amount") or 0)); state["realized"]+=cash-fee-tax; bucket["cash_dividends"]+=cash; bucket["realized_pnl"]+=cash-fee-tax
            dividend_pnl=ledger_net_cash_flow(row) or ZERO
            month["cash_dividends"]+=cash; month["realized_pnl"]+=dividend_pnl
            symbol_bucket["cash_dividends"]+=cash; symbol_bucket["realized_pnl"]+=dividend_pnl
    common={"ledger_version":ledger_version,"valuation_date":valuation_date.isoformat(),"cost_basis_method":"MOVING_AVERAGE"}
    positions=[]; unrealized=[]
    for (user_id,symbol,currency),state in states.items():
        if state["shares"]<=0: continue
        average=state["cost"]/state["shares"]; quote=prices.get(symbol)
        stock_name,identity_status,identity_missing_reason=stock_identity(identities.get(symbol))
        if isinstance(quote,tuple): price,price_date=quote
        else: price,price_date=quote,valuation_date if quote is not None else None
        price_status=("missing" if price is None else
                      "stale" if price_date is not None and price_date<valuation_date else "available")
        missing_reason="no_eligible_persisted_ohlcv" if price is None else None
        market_value=price*state["shares"] if price is not None else None
        unrealized_pnl=(price-average)*state["shares"] if price is not None else None
        cost_basis=average*state["shares"]
        unrealized_return=(unrealized_pnl/cost_basis if unrealized_pnl is not None and cost_basis else None)
        lineage={"ledger_version":ledger_version,"price_status":price_status,
                 "price_date":price_date.isoformat() if price_date else None,"missing_reason":missing_reason,
                 "identity_status":identity_status}
        positions.append({"user_id":user_id,"symbol":symbol,"currency":currency,"shares":state["shares"],"average_cost":average,
                          "market_price":price,"market_value":market_value,"stock_name":stock_name,
                          "identity_status":identity_status,"identity_missing_reason":identity_missing_reason,
                          "price_status":price_status,"price_date":price_date.isoformat() if price_date else None,
                          "missing_reason":missing_reason,"lineage":str(lineage),**common})
        unrealized.append({"user_id":user_id,"symbol":symbol,"currency":currency,"unrealized_pnl":unrealized_pnl,
                           "unrealized_return":unrealized_return,"price_status":price_status,
                           "price_date":price_date.isoformat() if price_date else None,"missing_reason":missing_reason,
                           "lineage":str(lineage),**common})
    realized=[{**row,**common,"lineage":f"ledger:{row['event_id']}"} for row in realized_rows]
    annual_rows=[{"user_id":user,"year":year,"currency":currency,**values,**common,"lineage":f"ledger-version:{ledger_version}"}
                 for (user,year,currency),values in annual.items()]
    monthly_rows=[{"user_id":user,"year":year,"month":month,"currency":currency,**values,**common,
                   "lineage":f"ledger-version:{ledger_version}"}
                  for (user,year,month,currency),values in monthly.items()]
    # Canonical yearly per-symbol totals back the ledger "按個股" UI; Flutter must not recalculate these totals.
    symbol_rows: list[dict[str, Any]] = []
    for (user,year,symbol,currency),values in by_symbol.items():
        stock_name,identity_status,identity_missing_reason=stock_identity(identities.get(symbol))
        symbol_rows.append({"user_id":user,"year":year,"symbol":symbol,"currency":currency,
                            "stock_name":stock_name,"identity_status":identity_status,
                            "identity_missing_reason":identity_missing_reason,**values,**common,
                            "lineage":f"ledger-version:{ledger_version}"})
    return {"mart_user_positions":positions,"mart_user_realized_pnl":realized,
            "mart_user_unrealized_pnl":unrealized,"mart_user_annual_pnl":annual_rows,
            "mart_user_monthly_ledger_summary":monthly_rows,
            "mart_user_symbol_ledger_summary":symbol_rows}


class RecalculationCancelled(RuntimeError):
    pass


class PrivatePipeline:
    def __init__(self, repository: Any, store: Any,
                 prices: Callable[[set[str],date],dict[str,Decimal|None]],
                 memberships: Callable[[set[str],date],dict[str,list[dict[str,Any]]]] | None = None,
                 valuation_date_resolver: Callable[[],date] | None = None) -> None:
        self.repository,self.store,self.prices=repository,store,prices
        self.memberships=memberships or (lambda _symbols,_when:{})
        self.valuation_date_resolver=valuation_date_resolver
        self.last_valuation_date: date | None = None

    def _resolve_valuation_date(self, valuation_date: date | None) -> date:
        if valuation_date is not None:
            return valuation_date
        if self.valuation_date_resolver is None:
            raise ValueError("valuation date is unavailable")
        return self.valuation_date_resolver()

    def _prepare_user(self, user_id: Any, valuation_date: date) -> dict[str, Any]:
        # Capture watermark before reading owner inputs. Any subsequent edit
        # requeues the owner instead of publishing an outdated version as latest.
        version_reader=getattr(self.repository,"workspace_change_version",None)
        change_version=version_reader(user_id) if version_reader else None
        ledger=self.repository.ledger_for_pipeline(user_id)
        watchlist=self.repository.watchlist_for_pipeline(user_id)
        profile=self.repository.investment_profile_for_pipeline(user_id)
        cash_reader=getattr(self.repository,"cash_position",None)
        raw_cash=cash_reader(user_id) if cash_reader else None
        cash=({field:raw_cash.get(field) for field in (
            "cash_status","cash_balance","cash_version","currency",
            "anchor_ledger_version","current_ledger_version") if field in raw_cash}
            if raw_cash else None)
        broker_reader=getattr(self.repository,"broker_profile",None)
        raw_broker=broker_reader(user_id) if broker_reader else None
        broker=({field:raw_broker.get(field) for field in (
            "version","fee_discount_multiplier","minimum_fee",
            "cash_strategy","currency","rule_version") if field in raw_broker}
            if raw_broker else None)
        symbols={row["symbol"] for row in ledger}
        identity_reader=getattr(self.repository,"stock_identities",None)
        identities=identity_reader(symbols) if identity_reader else {}
        marts=calculate_marts(ledger,self.prices(symbols,valuation_date),valuation_date,identities)
        risk=calculate_risk_marts(
            ledger,marts["mart_user_positions"],profile,
            self.memberships(symbols,valuation_date),valuation_date,
        )
        return {
            "user_id": str(user_id), "valuation_date": valuation_date.isoformat(),
            "ledger":ledger,
            "ledger_version":max((int(row.get("ledger_version",0)) for row in ledger),default=0),
            "change_version":change_version,
            "watchlist":watchlist,
            "profile":profile,"cash":cash,"broker_profile":broker,
            "marts":marts,
            "risk":risk,
        }

    def _write_prepared(self, prepared: dict[str, Any], stop: Callable[[], bool] | None = None) -> None:
        def check() -> None:
            if stop is not None and stop():
                raise RecalculationCancelled("recalculation cancelled")
        check()
        self.store.upsert("ledger_events",prepared["ledger"])
        check()
        self.store.upsert("watchlist_events",[
            {**row,"change_version":row["version"]} for row in prepared["watchlist"]
        ])
        if prepared["profile"]:
            check()
            self.store.upsert("investment_profile_revisions",[prepared["profile"]])
        for table,rows in prepared["marts"].items():
            check()
            self.store.upsert(table,rows)
        for table,rows in prepared["risk"].items():
            check()
            self.store.upsert(table,rows)
        check()
        # Preserve what this analysis actually used; event history remains authoritative.
        payload = {
            "schema_version": "1", "user_id": prepared["user_id"],
            "valuation_date": prepared["valuation_date"],
            "ledger_version": prepared["ledger_version"],
            "change_version": prepared.get("change_version"),
            "watchlist": prepared["watchlist"], "profile": prepared["profile"],
            "cash": prepared.get("cash"), "broker_profile": prepared.get("broker_profile"),
            "positions": prepared["marts"]["mart_user_positions"], "risk": prepared["risk"],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        snapshot_id = "sha256:" + sha256(encoded.encode()).hexdigest()
        self.store.upsert("workspace_snapshots", [{
            "user_id": prepared["user_id"], "snapshot_id": snapshot_id,
            "schema_version": "1", "valuation_date": prepared["valuation_date"],
            "ledger_version": prepared["ledger_version"], "payload": encoded,
        }])
        history_writer = getattr(self.repository, "upsert_portfolio_value_history_daily", None)
        if callable(history_writer):
            try:
                owner_uuid = UUID(str(prepared["user_id"]))
            except (ValueError, TypeError):
                owner_uuid = None
            if owner_uuid is not None:
                from .portfolio_value_history import build_portfolio_value_history_point
                point = build_portfolio_value_history_point(
                    prepared["valuation_date"],
                    int(prepared["ledger_version"]),
                    int(prepared.get("change_version") or 0),
                    snapshot_id,
                    payload,
                )
                if point is not None:
                    history_writer(
                        owner_uuid,
                        [point],
                        synced_through=date.fromisoformat(prepared["valuation_date"]),
                        synced_ledger_version=int(prepared["ledger_version"]),
                        synced_change_version=int(prepared.get("change_version") or 0),
                    )

    def _write_user(self, user_id: Any, valuation_date: date) -> None:
        prepared=self._prepare_user(user_id, valuation_date)
        guard=getattr(self.repository,"private_mart_write_lock",None)
        if guard is None:
            self._write_prepared(prepared)
        else:
            with guard():
                self._write_prepared(prepared)

    def run_user(
        self,
        user_id: Any,
        valuation_date: date | None = None,
        *,
        stop: Callable[[], bool] | None = None,
        write_guard: Callable[[], Any] | None = None,
    ) -> dict[str, str]:
        resolved=self._resolve_valuation_date(valuation_date)
        self.last_valuation_date=resolved
        prepared=self._prepare_user(user_id,resolved)
        if stop is not None and stop():
            raise RecalculationCancelled("recalculation cancelled")
        if write_guard is None:
            self._write_prepared(prepared,stop)
        else:
            with write_guard():
                self._write_prepared(prepared,stop)
        return {
            "status":"updated",
            "valuation_date":resolved.isoformat(),
            "ledger_version":prepared["ledger_version"],
            **({"change_version":prepared["change_version"]}
               if prepared["change_version"] is not None else {}),
        }

    def run(self, valuation_date: date | None = None, limit: int = 500) -> int:
        checkpoint=self.repository.pipeline_checkpoint(); changes=self.repository.pipeline_batch(checkpoint,limit)
        completed=checkpoint
        changed_user_ids={row["user_id"] for row in changes}
        revaluation_reader=getattr(self.repository,"portfolio_user_ids_for_pipeline",None)
        revaluation_user_ids=set(revaluation_reader(limit)) if revaluation_reader else set()
        user_ids=changed_user_ids | revaluation_user_ids
        if user_ids:
            valuation_date=self._resolve_valuation_date(valuation_date)
            self.last_valuation_date=valuation_date
            for user_id in user_ids:
                self._write_user(user_id,valuation_date)
        if changes:
            completed=changes[-1]["change_id"]
            self.repository.advance_pipeline_checkpoint(completed)
        for request in self.repository.pending_deletions():
            self.store.delete_user(request["user_id"])
            self.repository.complete_deletion(request["request_id"],request["user_id"])
        return completed


def resolve_valuation_date(override: str | None, latest: Callable[[date],date],
                           now: datetime | None = None) -> date:
    if override: return date.fromisoformat(override)
    current=(now or datetime.now(TAIPEI)).astimezone(TAIPEI).date()
    resolved=latest(current)
    if resolved>current: raise ValueError("valuation date cannot use future data")
    return resolved


def owner_price_reader(repository, market):
    """Core first; only official persisted TPEx EOD for missing ledger symbols.

    Last-success from MIS or a quote after the PIT valuation cutoff is never
    eligible for Private Mart. All values remain owner-scoped through ledger.
    """
    # Existing scheduled Private Pipeline and owner-triggered queue both
    # use this reader, so a newly bought TPEx ETF is eligible at EOD even if
    # its owner never opens the holdings tab that afternoon.
    from .quote_router import QuoteRouter
    from .tpex_quotes import TpexDailyQuotes
    tpex_router = QuoteRouter(repository, source=None, tpex_source=TpexDailyQuotes())

    def owner_prices(symbols: set[str], valuation_date: date):
        # Canonical Core prices have priority. The only fallback allowed here
        # is a *persisted, verified official TPEx close* for a real ledger
        # symbol, with an effective date not later than the valuation date.
        # Other operational/MIS prices never enter Private Mart.
        prices=market(symbols,valuation_date)
        missing=symbols-set(prices)
        if missing:
            identity_reader = getattr(repository, "stock_identities", None)
            if identity_reader is not None:
                try:
                    identities = identity_reader(missing)
                    for symbol in missing:
                        if symbol not in identities and symbol.endswith("B") and symbol[:-1].isdigit():
                            identities[symbol] = {
                                "symbol": symbol, "market": "TPEX_UNVERIFIED",
                                "enabled": True,
                            }
                    tpex_router.refresh_tpex(identities, now=datetime.now(TAIPEI), as_of=valuation_date)
                except Exception:
                    # Official source failure cannot destroy existing Core or
                    # persisted EOD data, or block other canonical marts.
                    pass
            historical = getattr(repository, "official_eod_quotes", None)
            if historical is not None:
                persisted = historical(missing, valuation_date)
            else:
                # Older test doubles may only implement operational last-quote.
                persisted = repository.last_quotes({symbol: {} for symbol in missing})
            for symbol, row in persisted.items():
                if row.get("source") != "tpex_openapi_eod":
                    continue
                try:
                    price = Decimal(str(row["price"]))
                    if row.get("price_date"):
                        effective = date.fromisoformat(str(row["price_date"])[:10])
                    else:
                        at = datetime.fromisoformat(str(row["quote_at"]))
                        effective = at.astimezone(TAIPEI).date()
                except (ValueError, TypeError, InvalidOperation):
                    continue
                if effective > valuation_date or price <= 0 or not price.is_finite():
                    continue
                prices[symbol] = (price, effective)
        return prices

    return owner_prices


def main() -> None:
    from packages.postgres_bundle import load_postgres_bundle
    load_postgres_bundle("JANUS_API_POSTGRES_BUNDLE", {
        "PRIVATE_DATABASE_URL": ("pipeline_database_url", "database_url"),
        "PRIVATE_CATALOG_PASSWORD": ("pipeline_catalog_password", "catalog_password"),
        "CORE_CATALOG_PASSWORD": "core_catalog_password",
    })
    from .repository import repository_from_env
    from .store import PrivateIcebergStore

    market=CorePriceReader.from_env()
    repository=repository_from_env()

    override=os.getenv("VALUATION_DATE") or None
    completed=PrivatePipeline(repository,PrivateIcebergStore.from_env(),
        owner_price_reader(repository,market),market.memberships,
        lambda:resolve_valuation_date(None,market.latest_valuation_date)).run(
        date.fromisoformat(override) if override else None)
    print(f"private pipeline checkpoint={completed}")


if __name__ == "__main__": main()
