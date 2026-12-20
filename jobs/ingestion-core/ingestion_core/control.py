"""Durable control-plane models and repository implementations.

SQLite remains the fast, isolated unit-test reference.  PostgreSQLControlPlane
uses the same domain objects and transition rules for production persistence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterable
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5


class ExecutionStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    RETRYING = "retrying"


class TriggerType(StrEnum):
    COLLECTION = "collection"
    ANALYSIS = "analysis"


class DataState(StrEnum):
    SUCCESS = "success"
    EMPTY = "empty"
    PARTIAL = "partial"
    FALLBACK = "fallback"
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    SCHEMA_DRIFT = "schema_drift"
    FAILED = "failed"


class CoverageTier(StrEnum):
    MARKET_WIDE = "market_wide"
    CORE_FOCUS = "core_focus"
    MARKET_MACRO = "market_macro"


class AuthorizationStatus(StrEnum):
    OFFICIAL = "official"
    APPROVED_FALLBACK = "approved_fallback"
    CANDIDATE = "candidate"
    BLOCKED = "blocked"


SOURCE_AUTHORIZATION: dict[str, AuthorizationStatus] = {
    "twse": AuthorizationStatus.OFFICIAL,
    "tpex": AuthorizationStatus.OFFICIAL,
    "mops": AuthorizationStatus.OFFICIAL,
    "taiex": AuthorizationStatus.OFFICIAL,
    "taifex": AuthorizationStatus.OFFICIAL,
    "tdcc": AuthorizationStatus.APPROVED_FALLBACK,
    "finmind": AuthorizationStatus.APPROVED_FALLBACK,
    "fugle": AuthorizationStatus.CANDIDATE,
    "shioaji": AuthorizationStatus.CANDIDATE,
    "yahoo-finance": AuthorizationStatus.APPROVED_FALLBACK,
    "google-finance": AuthorizationStatus.CANDIDATE,
    "tiingo": AuthorizationStatus.CANDIDATE,
    "cmoney": AuthorizationStatus.CANDIDATE,
    "factset": AuthorizationStatus.CANDIDATE,
    "podcast": AuthorizationStatus.CANDIDATE,
    "ptt": AuthorizationStatus.CANDIDATE,
    "dcard": AuthorizationStatus.CANDIDATE,
    "stock-buzz": AuthorizationStatus.CANDIDATE,
}

SOURCE_REVIEW_CHECKS = (
    "license", "terms", "robots", "rate_limit", "stability", "duplication",
    "retention", "deletion", "republishing", "cost", "security",
)


def source_review_approved(review: dict[str, Any]) -> bool:
    checks = review.get("checks")
    return bool(
        review.get("status") == AuthorizationStatus.APPROVED_FALLBACK.value
        and isinstance(checks, dict) and all(checks.get(key) is True for key in SOURCE_REVIEW_CHECKS)
        and isinstance(review.get("evidence_url"), str) and review["evidence_url"].startswith("https://")
        and isinstance(review.get("reviewer"), str) and review["reviewer"].strip()
        and isinstance(review.get("reason"), str) and review["reason"].strip()
        and isinstance(review.get("decided_at"), str) and review["decided_at"]
    )


class ControlPlaneError(RuntimeError):
    """Base class for safe, user-facing control-plane errors."""


class StockInUseError(ControlPlaneError):
    """Raised when a stock is still referenced by control records."""

    def __init__(self, references: dict[str, int]):
        self.references = {key: int(value) for key, value in references.items()}
        used = ", ".join(f"{key}={value}" for key, value in self.references.items() if value)
        super().__init__(f"stock cannot be deleted while referenced: {used}")


class InvalidTransitionError(ControlPlaneError):
    """Raised when an execution state transition is not allowed."""


@dataclass(frozen=True)
class Stock:
    symbol: str
    name: str
    market: str
    enabled: bool = True
    updated_at: datetime | None = None
    listing_status: str = "unknown"
    effective_from: datetime | None = None


@dataclass(frozen=True)
class CollectionConfig:
    config_id: str
    dataset_id: str
    source_ids: tuple[str, ...]
    expected_fields: frozenset[str]
    market: str = "TWSE"
    enabled: bool = True
    collection_enabled: bool = True
    analysis_enabled: bool = True
    lookback_days: int = 30
    overlap_days: int = 2
    full_refresh_interval_days: int = 0
    batch_scope: str = "market"
    coverage_tier: str = CoverageTier.MARKET_WIDE.value
    cadence: str = "daily"
    scope: str = "market"
    authorization_status: str = AuthorizationStatus.OFFICIAL.value
    retention_class: str = "core_standard"
    contains_pii: bool = False
    republish_allowed: bool = False
    max_symbols: int = 50

    def __post_init__(self) -> None:
        if not self.config_id or not self.dataset_id or not self.source_ids:
            raise ValueError("config_id, dataset_id, and source_ids are required")
        if any(not source_id.strip() for source_id in self.source_ids):
            raise ValueError("source_ids cannot contain empty values")
        if self.batch_scope not in {"market", "symbol"}:
            raise ValueError("batch_scope must be market or symbol")
        if self.coverage_tier not in {item.value for item in CoverageTier}:
            raise ValueError("coverage_tier is invalid")
        if self.cadence not in {"intraday", "daily", "公告頻率", "weekly", "quarterly", "on_demand"}:
            raise ValueError("cadence is invalid")
        if not self.scope.strip():
            raise ValueError("scope is required")
        if self.authorization_status not in {item.value for item in AuthorizationStatus}:
            raise ValueError("authorization_status is invalid")
        if self.retention_class not in {"raw_short", "core_standard", "deep_research", "audit"}:
            raise ValueError("retention_class is invalid")
        if not 1 <= self.max_symbols <= 50:
            raise ValueError("max_symbols must be between 1 and 50")
        if self.coverage_tier == CoverageTier.CORE_FOCUS.value and self.max_symbols > 50:
            raise ValueError("core_focus cannot exceed 50 symbols")
        if self.lookback_days < 0 or self.overlap_days < 0 or self.full_refresh_interval_days < 0:
            raise ValueError("collection windows cannot be negative")


@dataclass(frozen=True)
class Execution:
    execution_id: str
    trace_id: str
    config_id: str
    trigger_type: TriggerType
    status: ExecutionStatus
    requested_symbols: tuple[str, ...]
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    retry_count: int
    error_code: str | None
    request_options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutionItem:
    execution_id: str
    item_key: str
    source_id: str
    dataset_id: str
    state: DataState
    rows_received: int
    retry_count: int
    cache_hit: bool
    is_fallback: bool
    error_code: str | None
    safe_message: str | None


@dataclass(frozen=True)
class Cursor:
    cursor_key: str
    last_observed_at: datetime | None
    last_success_at: datetime | None
    coverage: dict[str, Any] | None = None


@dataclass(frozen=True)
class CacheMetadata:
    cache_key: str
    source_id: str
    dataset_id: str
    payload_uri: str
    content_hash: str
    fetched_at: datetime
    expires_at: datetime
    observed_at: datetime | None
    state: DataState


@dataclass(frozen=True)
class CoverageMembership:
    coverage_tier: CoverageTier
    symbol: str
    effective_from: datetime
    effective_to: datetime | None
    reason: str
    owner: str


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS stock_master (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    market TEXT NOT NULL CHECK (market IN ('TWSE', 'TPEX')),
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    listing_status TEXT NOT NULL DEFAULT 'unknown' CHECK (listing_status IN ('listed', 'suspended', 'delisted', 'unknown')),
    effective_from TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_configs (
    config_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    source_ids TEXT NOT NULL,
    expected_fields TEXT NOT NULL,
    market TEXT NOT NULL CHECK (market IN ('TWSE', 'TPEX')),
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    collection_enabled INTEGER NOT NULL CHECK (collection_enabled IN (0, 1)),
    analysis_enabled INTEGER NOT NULL CHECK (analysis_enabled IN (0, 1)),
    lookback_days INTEGER NOT NULL CHECK (lookback_days >= 0),
    overlap_days INTEGER NOT NULL CHECK (overlap_days >= 0),
    full_refresh_interval_days INTEGER NOT NULL CHECK (full_refresh_interval_days >= 0),
    batch_scope TEXT NOT NULL CHECK (batch_scope IN ('market', 'symbol')),
    coverage_tier TEXT NOT NULL DEFAULT 'market_wide' CHECK (coverage_tier IN ('market_wide', 'core_focus', 'market_macro')),
    cadence TEXT NOT NULL DEFAULT 'daily',
    scope TEXT NOT NULL DEFAULT 'market',
    authorization_status TEXT NOT NULL DEFAULT 'official' CHECK (authorization_status IN ('official', 'approved_fallback', 'candidate', 'blocked')),
    retention_class TEXT NOT NULL DEFAULT 'core_standard',
    contains_pii INTEGER NOT NULL DEFAULT 0 CHECK (contains_pii IN (0, 1)),
    republish_allowed INTEGER NOT NULL DEFAULT 0 CHECK (republish_allowed IN (0, 1)),
    max_symbols INTEGER NOT NULL DEFAULT 50 CHECK (max_symbols BETWEEN 1 AND 50)
);
CREATE TABLE IF NOT EXISTS collection_symbols (
    config_id TEXT NOT NULL REFERENCES collection_configs(config_id) ON DELETE RESTRICT,
    symbol TEXT NOT NULL REFERENCES stock_master(symbol) ON DELETE RESTRICT,
    PRIMARY KEY (config_id, symbol)
);
CREATE TABLE IF NOT EXISTS coverage_memberships (
    membership_id INTEGER PRIMARY KEY AUTOINCREMENT,
    coverage_tier TEXT NOT NULL CHECK (coverage_tier IN ('market_wide', 'core_focus', 'market_macro')),
    symbol TEXT NOT NULL REFERENCES stock_master(symbol) ON DELETE RESTRICT,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    owner TEXT NOT NULL CHECK (length(trim(owner)) > 0),
    UNIQUE (coverage_tier, symbol, effective_from),
    CHECK (effective_to IS NULL OR effective_to > effective_from)
);
CREATE INDEX IF NOT EXISTS coverage_memberships_lookup_idx ON coverage_memberships(coverage_tier, symbol, effective_from, effective_to);
CREATE TABLE IF NOT EXISTS coverage_membership_versions (
    coverage_tier TEXT NOT NULL,
    version INTEGER NOT NULL,
    effective_from TEXT NOT NULL,
    PRIMARY KEY (coverage_tier, version),
    UNIQUE (coverage_tier, effective_from)
);
CREATE TABLE IF NOT EXISTS executions (
    execution_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    config_id TEXT NOT NULL REFERENCES collection_configs(config_id) ON DELETE RESTRICT,
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('collection', 'analysis')),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'partial', 'failed', 'retrying')),
    requested_symbols TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    claimed_by TEXT,
    claimed_until TEXT,
    request_options TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS executions_recent_idx ON executions(requested_at DESC, execution_id DESC);
CREATE INDEX IF NOT EXISTS executions_admin_page_idx ON executions(requested_at DESC, execution_id DESC);
CREATE INDEX IF NOT EXISTS executions_claim_idx ON executions(status, trigger_type, claimed_until, requested_at);
CREATE TABLE IF NOT EXISTS execution_symbols (
    execution_id TEXT NOT NULL REFERENCES executions(execution_id) ON DELETE CASCADE,
    symbol TEXT NOT NULL REFERENCES stock_master(symbol) ON DELETE RESTRICT,
    PRIMARY KEY (execution_id, symbol)
);
CREATE TABLE IF NOT EXISTS execution_items (
    execution_id TEXT NOT NULL REFERENCES executions(execution_id) ON DELETE CASCADE,
    item_key TEXT NOT NULL,
    source_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    state TEXT NOT NULL,
    rows_received INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    is_fallback INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    safe_message TEXT,
    PRIMARY KEY (execution_id, item_key)
);
CREATE TABLE IF NOT EXISTS core_ready_events (
    core_execution_id TEXT PRIMARY KEY REFERENCES executions(execution_id) ON DELETE RESTRICT,
    analysis_execution_id TEXT UNIQUE,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mart_report_index (
    execution_id TEXT NOT NULL,
    analysis_as_of TEXT NOT NULL,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    core_snapshot_id TEXT NOT NULL,
    artifact_uri TEXT NOT NULL,
    artifact_hash TEXT NOT NULL,
    deterministic_hash TEXT NOT NULL,
    table_identifier TEXT NOT NULL,
    iceberg_snapshot_id INTEGER NOT NULL,
    schema_version TEXT NOT NULL,
    feature_version TEXT NOT NULL,
    model_version TEXT NOT NULL,
    governance_snapshot_version TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    completeness REAL NOT NULL,
    confidence REAL NOT NULL,
    data_quality TEXT NOT NULL,
    analysis_outcome TEXT NOT NULL,
    publication_status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    ready_at TEXT,
    PRIMARY KEY(execution_id,scope_type,scope_id)
);
CREATE TABLE IF NOT EXISTS response_cache (
    cache_key TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    observed_at TEXT
);
CREATE TABLE IF NOT EXISTS collection_cursors (
    cursor_key TEXT PRIMARY KEY,
    last_observed_at TEXT,
    last_success_at TEXT,
    coverage_json TEXT
);
CREATE TABLE IF NOT EXISTS source_health (
    source_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    total_latency_ms REAL NOT NULL DEFAULT 0,
    last_fetched_at TEXT,
    latest_observation_at TEXT,
    last_state TEXT,
    expected_symbols INTEGER NOT NULL DEFAULT 0,
    received_symbols INTEGER NOT NULL DEFAULT 0,
    cache_hits INTEGER NOT NULL DEFAULT 0,
    fallback_count INTEGER NOT NULL DEFAULT 0,
    schema_drift_count INTEGER NOT NULL DEFAULT 0,
    coverage_tier TEXT NOT NULL DEFAULT 'market_wide',
    last_cache_age_seconds REAL,
    PRIMARY KEY (source_id, dataset_id)
);
CREATE TABLE IF NOT EXISTS admin_settings (
    setting_key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_audit (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    resource TEXT NOT NULL,
    resource_key TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS admin_audit_recent_idx ON admin_audit(created_at DESC);
"""


class SQLiteControlPlane:
    """Small durable control repository with explicit transition enforcement."""

    def __init__(self, database: str | Path = ":memory:") -> None:
        self.connection = sqlite3.connect(str(database), check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)
        if 'coverage_json' not in {row[1] for row in self.connection.execute('PRAGMA table_info(collection_cursors)')}:
            self.connection.execute('ALTER TABLE collection_cursors ADD COLUMN coverage_json TEXT')

    def close(self) -> None:
        self.connection.close()

    def upsert_stock(self, stock: Stock) -> Stock:
        symbol = _symbol(stock.symbol)
        if not stock.name.strip():
            raise ValueError("stock name is required")
        if stock.market not in {"TWSE", "TPEX"}:
            raise ValueError("market must be TWSE or TPEX")
        if stock.listing_status not in {"listed", "suspended", "delisted", "unknown"}:
            raise ValueError("listing_status is invalid")
        timestamp = _iso(stock.updated_at or utc_now())
        effective_from = _iso(stock.effective_from or stock.updated_at or utc_now())
        self.connection.execute(
            """INSERT INTO stock_master(symbol, name, market, enabled, updated_at, listing_status, effective_from)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, market=excluded.market,
               enabled=excluded.enabled, updated_at=excluded.updated_at, listing_status=excluded.listing_status,
               effective_from=excluded.effective_from""",
            (symbol, stock.name.strip(), stock.market, int(stock.enabled), timestamp, stock.listing_status, effective_from),
        )
        self.connection.commit()
        return Stock(symbol, stock.name.strip(), stock.market, stock.enabled, _parse_time(timestamp), stock.listing_status, _parse_time(effective_from))

    def refresh_official_stock_profiles(self, rows: tuple[dict[str, Any], ...]) -> None:
        timestamp = _iso(utc_now())
        with self.connection:
            self.connection.executemany(
                """INSERT INTO stock_master(symbol,name,market,enabled,updated_at,listing_status,effective_from)
                   VALUES (?,?,?,1,?,'listed',?)
                   ON CONFLICT(symbol) DO UPDATE SET name=excluded.name,market=excluded.market,
                   listing_status='listed',updated_at=excluded.updated_at""",
                [(row["symbol"], row["stock_name"], row["market"], timestamp, timestamp) for row in rows],
            )

    def upsert_stock_company_profiles(self, rows: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> int:
        return 0

    def read_stock_detail_publications(self, pub_kind: str) -> dict[str, dict[str, Any]]:
        return {}

    def upsert_stock_detail_publications(self, rows: list[tuple[str, str, str, list[str], str, dict[str, Any]]]) -> int:
        return 0

    def portfolio_coverage_symbols(self) -> tuple[str, ...]:
        rows = self.connection.execute(
            """SELECT DISTINCT cs.symbol FROM collection_symbols cs
               JOIN collection_configs cc USING(config_id)
               JOIN stock_master sm ON sm.symbol=cs.symbol
               WHERE cc.dataset_id='ohlcv' AND cc.batch_scope='symbol' AND cc.enabled=1
                 AND sm.enabled=1 AND sm.market='TWSE'
               ORDER BY cs.symbol""").fetchall()
        return tuple(row[0] for row in rows)

    def enabled_stock_symbols(self) -> tuple[str, ...]:
        rows = self.connection.execute(
            "SELECT symbol FROM stock_master WHERE enabled=1 AND market='TWSE' ORDER BY symbol"
        ).fetchall()
        return tuple(row[0] for row in rows)

    def registered_etf_symbols(self, market: str | None = None) -> tuple[str, ...]:
        """Return enabled ETF/BOND_ETF symbols registered in provenance without touching equity universe."""
        if market is not None and market not in {"TWSE", "TPEX"}:
            raise ValueError("market must be TWSE or TPEX")
        has_table = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='official_instrument_identity_provenance'"
        ).fetchone()
        if has_table is None:
            return ()
        if market is not None:
            rows = self.connection.execute(
                """SELECT sm.symbol
                   FROM stock_master sm
                   JOIN official_instrument_identity_provenance ip ON ip.symbol = sm.symbol
                   WHERE sm.enabled=1 AND sm.market=? AND ip.instrument_kind IN ('ETF', 'BOND_ETF')
                   ORDER BY sm.symbol""",
                (market,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                """SELECT sm.symbol
                   FROM stock_master sm
                   JOIN official_instrument_identity_provenance ip ON ip.symbol = sm.symbol
                   WHERE sm.enabled=1 AND sm.market IN ('TWSE', 'TPEX')
                     AND ip.instrument_kind IN ('ETF', 'BOND_ETF')
                   ORDER BY sm.symbol"""
            ).fetchall()
        return tuple(row[0] for row in rows)

    def set_stock_enabled(self, symbol: str, enabled: bool) -> None:
        cursor = self.connection.execute(
            "UPDATE stock_master SET enabled=?, updated_at=? WHERE symbol=? AND (?=0 OR market='TWSE')",
            (int(enabled), _iso(utc_now()), _symbol(symbol), int(enabled)),
        )
        if cursor.rowcount != 1:
            raise KeyError("stock not found or outside active TWSE scope")
        self.connection.commit()

    def stock_references(self, symbol: str) -> dict[str, int]:
        symbol = _symbol(symbol)
        return {
            "collection_config": self.connection.execute("SELECT COUNT(*) FROM collection_symbols WHERE symbol=?", (symbol,)).fetchone()[0],
            "execution": self.connection.execute("SELECT COUNT(*) FROM execution_symbols WHERE symbol=?", (symbol,)).fetchone()[0],
            "market": self.connection.execute("SELECT COUNT(*) FROM coverage_memberships WHERE symbol=?", (symbol,)).fetchone()[0],
            "report": 0,
            "fundamental": 0,
        }

    def delete_stock(self, symbol: str, *, external_references: dict[str, int] | None = None) -> None:
        symbol = _symbol(symbol)
        references = self.stock_references(symbol)
        for key, value in (external_references or {}).items():
            if key in references:
                references[key] += int(value)
        if any(references.values()):
            raise StockInUseError(references)
        cursor = self.connection.execute("DELETE FROM stock_master WHERE symbol=?", (symbol,))
        if cursor.rowcount != 1:
            raise KeyError("stock not found")
        self.connection.commit()

    def search_stocks(self, query: str = "", *, enabled: bool | None = None, limit: int = 50,
                      after: str | None = None) -> tuple[Stock, ...]:
        if limit < 1 or limit > 500:
            raise ValueError("limit must be 1..500")
        clauses = ["(symbol LIKE ? OR name LIKE ?)"]
        args: list[Any] = [f"%{query}%", f"%{query}%"]
        if enabled is not None:
            clauses.append("enabled=?")
            args.append(int(enabled))
        if after is not None:
            clauses.append("symbol>?")
            args.append(_symbol(after))
        args.append(limit)
        rows = self.connection.execute(
            f"SELECT * FROM stock_master WHERE {' AND '.join(clauses)} ORDER BY symbol LIMIT ?", args
        ).fetchall()
        return tuple(Stock(row["symbol"], row["name"], row["market"], bool(row["enabled"]), _parse_time(row["updated_at"]), row["listing_status"], _parse_time(row["effective_from"])) for row in rows)

    def put_collection_config(self, config: CollectionConfig, symbols: Iterable[str] | None = None, *, actor: str | None = None) -> None:
        normalized_symbols = None if symbols is None else tuple(sorted({_symbol(value) for value in symbols}))
        if normalized_symbols is not None and config.coverage_tier == CoverageTier.CORE_FOCUS.value and len(normalized_symbols) > config.max_symbols:
            raise ControlPlaneError("core_focus collection exceeds max_symbols")
        self.connection.execute(
            """INSERT INTO collection_configs(config_id, dataset_id, source_ids, expected_fields, market,
               enabled, collection_enabled, analysis_enabled, lookback_days, overlap_days,
               full_refresh_interval_days, batch_scope, coverage_tier, cadence, scope,
               authorization_status, retention_class, contains_pii, republish_allowed, max_symbols)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(config_id) DO UPDATE SET dataset_id=excluded.dataset_id,
               source_ids=excluded.source_ids, expected_fields=excluded.expected_fields,
               market=excluded.market, enabled=excluded.enabled, collection_enabled=excluded.collection_enabled,
               analysis_enabled=excluded.analysis_enabled, lookback_days=excluded.lookback_days,
               overlap_days=excluded.overlap_days, full_refresh_interval_days=excluded.full_refresh_interval_days,
               batch_scope=excluded.batch_scope, coverage_tier=excluded.coverage_tier, cadence=excluded.cadence,
               scope=excluded.scope, authorization_status=excluded.authorization_status,
               retention_class=excluded.retention_class, contains_pii=excluded.contains_pii,
               republish_allowed=excluded.republish_allowed, max_symbols=excluded.max_symbols""",
            (config.config_id, config.dataset_id, json.dumps(config.source_ids), json.dumps(sorted(config.expected_fields)), config.market,
             int(config.enabled), int(config.collection_enabled), int(config.analysis_enabled), config.lookback_days,
             config.overlap_days, config.full_refresh_interval_days, config.batch_scope, config.coverage_tier,
             config.cadence, config.scope, config.authorization_status, config.retention_class, int(config.contains_pii),
             int(config.republish_allowed), config.max_symbols),
        )
        if normalized_symbols is not None:
            self.connection.execute("DELETE FROM collection_symbols WHERE config_id=?", (config.config_id,))
            for symbol in normalized_symbols:
                exists = self.connection.execute("SELECT 1 FROM stock_master WHERE symbol=?", (symbol,)).fetchone()
                if exists is None:
                    raise KeyError(f"stock not found: {symbol}")
                self.connection.execute("INSERT INTO collection_symbols(config_id, symbol) VALUES (?, ?)", (config.config_id, symbol))
        if actor:
            self.connection.execute(
                "INSERT INTO admin_audit(action,resource,resource_key,actor,detail_json,created_at) VALUES (?,?,?,?,?,?)",
                ("update", "collection_config", config.config_id, actor.strip(), json.dumps({"authorization_status": config.authorization_status, "enabled": config.enabled}), _iso(utc_now())),
            )
        self.connection.commit()

    def get_collection_config(self, config_id: str) -> CollectionConfig:
        row = self.connection.execute("SELECT * FROM collection_configs WHERE config_id=?", (config_id,)).fetchone()
        if row is None:
            raise KeyError("collection config not found")
        return CollectionConfig(row["config_id"], row["dataset_id"], tuple(json.loads(row["source_ids"])), frozenset(json.loads(row["expected_fields"])), row["market"], bool(row["enabled"]), bool(row["collection_enabled"]), bool(row["analysis_enabled"]), row["lookback_days"], row["overlap_days"], row["full_refresh_interval_days"], row["batch_scope"], row["coverage_tier"], row["cadence"], row["scope"], row["authorization_status"], row["retention_class"], bool(row["contains_pii"]), bool(row["republish_allowed"]), row["max_symbols"])

    def list_collection_configs(self, *, limit: int = 200, after: str | None = None) -> tuple[CollectionConfig, ...]:
        if not 1 <= limit <= 201:
            raise ValueError("limit must be 1..201")
        clause = "WHERE config_id>?" if after is not None else ""
        values = (after, limit) if after is not None else (limit,)
        rows = self.connection.execute(
            f"SELECT config_id FROM collection_configs {clause} ORDER BY config_id LIMIT ?", values,
        ).fetchall()
        return tuple(self.get_collection_config(row[0]) for row in rows)

    def config_symbols(self, config_id: str, *, only_enabled: bool = True) -> tuple[str, ...]:
        config = self.get_collection_config(config_id)
        condition = " AND s.enabled=1" if only_enabled else ""
        rows = self.connection.execute(f"SELECT cs.symbol FROM collection_symbols cs JOIN stock_master s ON s.symbol=cs.symbol WHERE cs.config_id=?{condition} ORDER BY cs.symbol", (config_id,)).fetchall()
        if not rows and config.coverage_tier == CoverageTier.CORE_FOCUS.value:
            now = _iso(utc_now())
            rows = self.connection.execute(f"SELECT cm.symbol FROM coverage_memberships cm JOIN stock_master s ON s.symbol=cm.symbol WHERE cm.coverage_tier=? AND cm.effective_from<=? AND (cm.effective_to IS NULL OR cm.effective_to>?)" + (" AND s.enabled=1" if only_enabled else "") + " ORDER BY cm.symbol", (config.coverage_tier, now, now)).fetchall()
        elif not rows and config.coverage_tier == CoverageTier.MARKET_WIDE.value:
            rows = self.connection.execute(f"SELECT s.symbol FROM stock_master s WHERE 1=1{condition} ORDER BY s.symbol").fetchall()
        return tuple(row["symbol"] for row in rows)

    def set_coverage_membership(self, coverage_tier: str, symbols: Iterable[str], *, effective_from: datetime, reason: str, owner: str,
                                expected_version: int | None = None) -> tuple[CoverageMembership, ...]:
        if coverage_tier not in {item.value for item in CoverageTier}:
            raise ValueError("coverage_tier is invalid")
        if effective_from.tzinfo is None or not reason.strip() or not owner.strip():
            raise ValueError("effective_from, reason, and owner are required")
        normalized = tuple(sorted({_symbol(value) for value in symbols}))
        if coverage_tier == CoverageTier.CORE_FOCUS.value and len(normalized) > 50:
            raise ControlPlaneError("core_focus membership cannot exceed 50 symbols")
        timestamp = _iso(effective_from)
        missing = [symbol for symbol in normalized if self.connection.execute("SELECT 1 FROM stock_master WHERE symbol=?", (symbol,)).fetchone() is None]
        if missing:
            raise KeyError(f"stock not found: {missing[0]}")
        row = self.connection.execute("SELECT COALESCE(MAX(version),0), MAX(effective_from) FROM coverage_membership_versions WHERE coverage_tier=?", (coverage_tier,)).fetchone()
        version, current = row[0], row[1]
        if expected_version is not None and expected_version != version:
            raise ControlPlaneError("membership version conflict")
        if current is not None and timestamp <= current:
            raise ValueError("effective_from must be after the current membership")
        previous = {row[0] for row in self.connection.execute("SELECT symbol FROM coverage_memberships WHERE coverage_tier=? AND effective_to IS NULL", (coverage_tier,)).fetchall()}
        version += 1
        detail = {"version": version, "effective_from": timestamp, "reason": reason.strip(), "added": sorted(set(normalized) - previous), "removed": sorted(previous - set(normalized))}
        with self.connection:
            self.connection.execute("UPDATE coverage_memberships SET effective_to=? WHERE coverage_tier=? AND effective_to IS NULL", (timestamp, coverage_tier))
            self.connection.executemany("INSERT INTO coverage_memberships(coverage_tier,symbol,effective_from,reason,owner) VALUES (?,?,?,?,?)", [(coverage_tier, symbol, timestamp, reason.strip(), owner.strip()) for symbol in normalized])
            self.connection.execute("INSERT INTO coverage_membership_versions(coverage_tier,version,effective_from) VALUES (?,?,?)", (coverage_tier, version, timestamp))
            self.connection.execute("INSERT INTO admin_audit(action,resource,resource_key,actor,detail_json,created_at) VALUES (?,?,?,?,?,?)", ("update", "coverage_membership", coverage_tier, owner.strip(), json.dumps(detail), _iso(utc_now())))
        return self.coverage_membership(coverage_tier, as_of=effective_from)

    def coverage_membership_revision(self, coverage_tier: str) -> tuple[int, datetime | None]:
        row = self.connection.execute("SELECT version,effective_from FROM coverage_membership_versions WHERE coverage_tier=? ORDER BY version DESC LIMIT 1", (coverage_tier,)).fetchone()
        return (row[0], _parse_time(row[1])) if row else (0, None)

    def coverage_membership(self, coverage_tier: str, *, as_of: datetime | None = None) -> tuple[CoverageMembership, ...]:
        if coverage_tier not in {item.value for item in CoverageTier}:
            raise ValueError("coverage_tier is invalid")
        point = as_of or utc_now()
        if point.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        timestamp = _iso(point)
        rows = self.connection.execute("SELECT coverage_tier,symbol,effective_from,effective_to,reason,owner FROM coverage_memberships WHERE coverage_tier=? AND effective_from<=? AND (effective_to IS NULL OR effective_to>?) ORDER BY symbol", (coverage_tier, timestamp, timestamp)).fetchall()
        return tuple(CoverageMembership(CoverageTier(row["coverage_tier"]), row["symbol"], _parse_time(row["effective_from"]), _parse_time(row["effective_to"]), row["reason"], row["owner"]) for row in rows)

    def enqueue_collection(self, config_id: str, symbols: Iterable[str] | None = None, *, trace_id: str | None = None,
                           request_options: dict[str, Any] | None = None) -> Execution:
        return self._enqueue(config_id, TriggerType.COLLECTION, symbols, trace_id, request_options)

    def enqueue_analysis(self, config_id: str, symbols: Iterable[str] | None = None, *, trace_id: str | None = None) -> Execution:
        row = self.connection.execute(
            "SELECT payload_json FROM core_ready_events WHERE json_extract(payload_json,'$.configId')=? ORDER BY created_at DESC LIMIT 1",
            (config_id,),
        ).fetchone()
        if row is None:
            raise ControlPlaneError("no successful Core snapshot is available for analysis")
        requested, options = _analysis_request(json.loads(row[0]), symbols)
        return self._enqueue(config_id, TriggerType.ANALYSIS, requested, trace_id, options)

    def _enqueue(self, config_id: str, trigger_type: TriggerType, symbols: Iterable[str] | None,
                 trace_id: str | None, request_options: dict[str, Any] | None) -> Execution:
        config = self.get_collection_config(config_id)
        if not config.enabled or not getattr(config, f"{trigger_type.value}_enabled"):
            raise ControlPlaneError(f"{trigger_type.value} trigger is disabled")
        if config.authorization_status in {AuthorizationStatus.CANDIDATE.value, AuthorizationStatus.BLOCKED.value}:
            raise ControlPlaneError("collection source authorization is not approved")
        unapproved = [source_id for source_id in config.source_ids if not self.source_is_approved(source_id)]
        if unapproved:
            raise ControlPlaneError("collection includes a candidate or blocked source")
        requested = tuple(sorted({_symbol(value) for value in (symbols if symbols is not None else self.config_symbols(config_id))}))
        if not requested:
            raise ControlPlaneError("no enabled stocks are selected")
        if config.coverage_tier == CoverageTier.CORE_FOCUS.value and len(requested) > config.max_symbols:
            raise ControlPlaneError("core_focus execution exceeds max_symbols")
        unknown = [value for value in requested if self.connection.execute("SELECT 1 FROM stock_master WHERE symbol=?", (value,)).fetchone() is None]
        if unknown:
            raise KeyError(f"stock not found: {unknown[0]}")
        execution_id = str(uuid4())
        timestamp = _iso(utc_now())
        self.connection.execute("INSERT INTO executions(execution_id, trace_id, config_id, trigger_type, status, requested_symbols, requested_at, request_options) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (execution_id, trace_id or str(uuid4()), config_id, trigger_type.value, ExecutionStatus.QUEUED.value, json.dumps(requested), timestamp, json.dumps(request_options or {})))
        self.connection.executemany("INSERT INTO execution_symbols(execution_id, symbol) VALUES (?, ?)", ((execution_id, symbol) for symbol in requested))
        self.connection.commit()
        return self.get_execution(execution_id)

    def source_is_approved(self, source_id: str) -> bool:
        baseline = SOURCE_AUTHORIZATION.get(source_id, AuthorizationStatus.BLOCKED)
        if baseline in {AuthorizationStatus.OFFICIAL, AuthorizationStatus.APPROVED_FALLBACK}:
            return True
        setting = self.get_admin_setting(f"source_review:{source_id}")
        if not setting or not isinstance(setting[0], dict):
            return False
        review = setting[0]
        return source_review_approved(review)

    def get_execution(self, execution_id: str) -> Execution:
        row = self.connection.execute("SELECT * FROM executions WHERE execution_id=?", (execution_id,)).fetchone()
        if row is None:
            raise KeyError("execution not found")
        return self._execution(row)

    def list_executions(self, *, limit: int = 50,
                        before: tuple[datetime, str] | None = None) -> tuple[Execution, ...]:
        if limit < 1 or limit > 51:
            raise ValueError("limit must be 1..51")
        clause = ""
        values: list[Any] = []
        if before is not None:
            clause = "WHERE (requested_at < ? OR (requested_at = ? AND execution_id < ?))"
            values.extend((_iso(before[0]), _iso(before[0]), before[1]))
        values.append(limit)
        rows = self.connection.execute(f"SELECT * FROM executions {clause} ORDER BY requested_at DESC, execution_id DESC LIMIT ?", values).fetchall()
        return tuple(self._execution(row) for row in rows)

    def list_executions_by_trace(self, trace_id: str, *, limit: int = 20) -> tuple[Execution, ...]:
        if not trace_id.strip() or not 1 <= limit <= 50:
            raise ValueError("trace_id and limit 1..50 are required")
        rows = self.connection.execute(
            "SELECT * FROM executions WHERE trace_id=? ORDER BY requested_at,execution_id LIMIT ?",
            (trace_id, limit),
        ).fetchall()
        return tuple(self._execution(row) for row in rows)

    @staticmethod
    def _execution(row: sqlite3.Row) -> Execution:
        return Execution(row["execution_id"], row["trace_id"], row["config_id"], TriggerType(row["trigger_type"]), ExecutionStatus(row["status"]), tuple(json.loads(row["requested_symbols"])), _parse_time(row["requested_at"]), _parse_time(row["started_at"]), _parse_time(row["finished_at"]), row["retry_count"], row["error_code"], json.loads(row["request_options"]))

    def cleanup_candidates(self, *, before: datetime, limit: int = 20) -> tuple[str, ...]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be 1..100")
        rows = self.connection.execute(
            "SELECT execution_id FROM executions WHERE status='succeeded' AND finished_at < ? ORDER BY finished_at LIMIT ?",
            (_iso(before), limit),
        ).fetchall()
        return tuple(row[0] for row in rows)

    def list_mart_reports(self, *, filters: dict[str, str], limit: int = 50) -> tuple[dict[str, Any], ...]:
        clauses, values = [], []
        for field, value in filters.items():
            if field not in {"execution_id","analysis_as_of","scope_type","scope_id","prompt_version","analysis_outcome","publication_status"}:
                raise ValueError("invalid Mart report filter")
            clauses.append(f"{field}=?")
            values.append(value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(limit)
        return tuple(dict(row) for row in self.connection.execute(
            f"SELECT * FROM mart_report_index{where} ORDER BY analysis_as_of DESC,created_at DESC,execution_id DESC,scope_type,scope_id LIMIT ?",
            values,
        ).fetchall())

    def review_mart_report(self, execution_id: str, scope_type: str, scope_id: str,
                           action: str, reason: str, actor: str) -> dict[str, Any]:
        if action not in {"block", "unblock"} or not reason.strip() or not actor.strip():
            raise ValueError("publication review action, reason and actor are required")
        row = self.connection.execute(
            "SELECT * FROM mart_report_index WHERE execution_id=? AND scope_type=? AND scope_id=?",
            (execution_id, scope_type, scope_id),
        ).fetchone()
        if row is None:
            raise KeyError("Mart report not found")
        current = row["publication_status"]
        if action == "block" and current not in {"publishable", "published"}:
            raise ValueError("only publishable reports can be blocked")
        if action == "unblock" and current != "blocked":
            raise ValueError("only blocked reports can be unblocked")
        target = "blocked" if action == "block" else "publishable"
        self.connection.execute(
            "UPDATE mart_report_index SET publication_status=? WHERE execution_id=? AND scope_type=? AND scope_id=?",
            (target, execution_id, scope_type, scope_id),
        )
        now = _iso(utc_now())
        self.connection.execute(
            "INSERT INTO admin_audit(action,resource,resource_key,actor,detail_json,created_at) VALUES (?,?,?,?,?,?)",
            (action, "mart_report_publication", f"{execution_id}:{scope_type}:{scope_id}", actor.strip(),
             json.dumps({"reason": reason.strip(), "publication_status": target}, ensure_ascii=False), now),
        )
        self.connection.commit()
        return {"execution_id": execution_id, "scope_type": scope_type, "scope_id": scope_id,
                "publication_status": target, "reason": reason.strip(), "actor": actor.strip(), "updated_at": now}

    def claim_execution(self, worker_id: str, *, trigger_type: TriggerType | None = None,
                        lease: timedelta = timedelta(minutes=5), now: datetime | None = None,
                        execution_id: str | None = None) -> Execution | None:
        if not worker_id.strip() or lease <= timedelta(0):
            raise ValueError("worker_id and a positive lease are required")
        point = now or utc_now()
        if point.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        clauses = ["status IN ('queued','retrying','running')", "(claimed_until IS NULL OR claimed_until < ?)"]
        values: list[Any] = [_iso(point)]
        if trigger_type is not None:
            clauses.append("trigger_type=?")
            values.append(trigger_type.value)
        if execution_id is not None:
            clauses.append("execution_id=?")
            values.append(str(UUID(execution_id)))
        row = self.connection.execute(
            f"SELECT execution_id FROM executions WHERE {' AND '.join(clauses)} ORDER BY requested_at LIMIT 1",
            values,
        ).fetchone()
        if row is None:
            return None
        self.connection.execute(
            "UPDATE executions SET status='running',claimed_by=?,claimed_until=?,started_at=COALESCE(started_at,?) WHERE execution_id=?",
            (worker_id.strip(), _iso(point + lease), _iso(point), row["execution_id"]),
        )
        self.connection.commit()
        return self.get_execution(row["execution_id"])

    def transition_execution(self, execution_id: str, status: ExecutionStatus, *, error_code: str | None = None, retry_count: int | None = None) -> Execution:
        current = self.get_execution(execution_id)
        allowed = {
            ExecutionStatus.QUEUED: {ExecutionStatus.RUNNING, ExecutionStatus.RETRYING, ExecutionStatus.FAILED},
            ExecutionStatus.RETRYING: {ExecutionStatus.RUNNING, ExecutionStatus.RETRYING, ExecutionStatus.FAILED},
            ExecutionStatus.RUNNING: {ExecutionStatus.SUCCEEDED, ExecutionStatus.PARTIAL, ExecutionStatus.FAILED, ExecutionStatus.RETRYING},
            ExecutionStatus.SUCCEEDED: set(), ExecutionStatus.PARTIAL: set(), ExecutionStatus.FAILED: set(),
        }
        if status not in allowed[current.status]:
            raise InvalidTransitionError(f"cannot transition execution from {current.status} to {status}")
        started = current.started_at or (utc_now() if status in {ExecutionStatus.RUNNING, ExecutionStatus.RETRYING} else None)
        finished = utc_now() if status in {ExecutionStatus.SUCCEEDED, ExecutionStatus.PARTIAL, ExecutionStatus.FAILED} else None
        self.connection.execute("UPDATE executions SET status=?, started_at=?, finished_at=?, retry_count=?, error_code=?, claimed_by=NULL, claimed_until=NULL WHERE execution_id=?", (status.value, _iso(started), _iso(finished), current.retry_count if retry_count is None else retry_count, error_code, execution_id))
        self.connection.commit()
        return self.get_execution(execution_id)

    def complete_collection(self, execution_id: str, ready_event: dict[str, Any] | None = None, *,
                            partial: bool = False) -> tuple[Execution, Execution | None]:
        """Atomically commit collection success and idempotently enqueue its Mart work."""
        current = self.get_execution(execution_id)
        existing = self.connection.execute(
            "SELECT analysis_execution_id,payload_json FROM core_ready_events WHERE core_execution_id=?", (execution_id,)
        ).fetchone()
        if current.status in {ExecutionStatus.SUCCEEDED, ExecutionStatus.PARTIAL} and existing:
            if ready_event is not None and json.loads(existing["payload_json"]) != ready_event:
                raise ControlPlaneError("immutable Core ready event conflict")
            analysis = self.get_execution(existing["analysis_execution_id"]) if existing["analysis_execution_id"] else None
            return current, analysis
        if current.status is not ExecutionStatus.RUNNING:
            raise InvalidTransitionError(f"cannot complete collection from {current.status}")
        if ready_event and (ready_event.get("executionId") != execution_id or ready_event.get("configId") != current.config_id):
            raise ControlPlaneError("Core ready event does not match its collection execution")
        analysis_id = str(uuid5(NAMESPACE_URL, f"janus:mart:{execution_id}")) if ready_event else None
        options = _analysis_options(ready_event) if ready_event else None
        with self.connection:
            self.connection.execute(
                "UPDATE executions SET status=?,finished_at=?,claimed_by=NULL,claimed_until=NULL WHERE execution_id=?",
                ("partial" if partial else "succeeded", _iso(utc_now()), execution_id),
            )
            if ready_event:
                self.connection.execute(
                    "INSERT INTO core_ready_events(core_execution_id,analysis_execution_id,payload_json,created_at) VALUES(?,?,?,?)",
                    (execution_id, analysis_id, json.dumps(ready_event, sort_keys=True, separators=(",", ":")), _iso(utc_now())),
                )
                config = self.get_collection_config(current.config_id)
                if config.analysis_enabled:
                    self.connection.execute(
                        "INSERT INTO executions(execution_id,trace_id,config_id,trigger_type,status,requested_symbols,requested_at,request_options) VALUES(?,?,?,?,?,?,?,?)",
                        (analysis_id, current.trace_id, current.config_id, "analysis", "queued", json.dumps(current.requested_symbols), _iso(utc_now()), json.dumps(options)),
                    )
                    self.connection.executemany(
                        "INSERT INTO execution_symbols(execution_id,symbol) VALUES(?,?)",
                        ((analysis_id, symbol) for symbol in current.requested_symbols),
                    )
                else:
                    self.connection.execute("UPDATE core_ready_events SET analysis_execution_id=NULL WHERE core_execution_id=?", (execution_id,))
                    analysis_id = None
        return self.get_execution(execution_id), self.get_execution(analysis_id) if analysis_id else None

    def save_item(self, item: ExecutionItem) -> None:
        self.connection.execute(
            """INSERT INTO execution_items(execution_id, item_key, source_id, dataset_id, state,
               rows_received, retry_count, cache_hit, is_fallback, error_code, safe_message)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(execution_id, item_key) DO UPDATE SET source_id=excluded.source_id,
               dataset_id=excluded.dataset_id, state=excluded.state, rows_received=excluded.rows_received,
               retry_count=excluded.retry_count, cache_hit=excluded.cache_hit, is_fallback=excluded.is_fallback,
               error_code=excluded.error_code, safe_message=excluded.safe_message""",
            (item.execution_id, item.item_key, item.source_id, item.dataset_id, item.state.value, item.rows_received, item.retry_count, int(item.cache_hit), int(item.is_fallback), item.error_code, item.safe_message),
        )
        self.connection.commit()

    def list_items(self, execution_id: str) -> tuple[ExecutionItem, ...]:
        rows = self.connection.execute("SELECT * FROM execution_items WHERE execution_id=? ORDER BY item_key", (execution_id,)).fetchall()
        return tuple(ExecutionItem(row["execution_id"], row["item_key"], row["source_id"], row["dataset_id"], DataState(row["state"]), row["rows_received"], row["retry_count"], bool(row["cache_hit"]), bool(row["is_fallback"]), row["error_code"], row["safe_message"]) for row in rows)

    def put_cache(self, cache_key: str, source_id: str, dataset_id: str, payload: list[dict[str, Any]], content_hash_value: str, fetched_at: datetime, ttl: timedelta, observed_at: datetime | None = None) -> None:
        self.connection.execute("INSERT OR REPLACE INTO response_cache(cache_key, source_id, dataset_id, payload_json, content_hash, fetched_at, expires_at, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (cache_key, source_id, dataset_id, json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), content_hash_value, _iso(fetched_at), _iso(fetched_at + ttl), _iso(observed_at)))
        self.connection.commit()

    def get_cache(self, cache_key: str, *, now: datetime | None = None) -> tuple[list[dict[str, Any]], str, datetime | None] | None:
        row = self.connection.execute("SELECT * FROM response_cache WHERE cache_key=?", (cache_key,)).fetchone()
        if row is None or _parse_time(row["expires_at"]) <= (now or utc_now()):
            return None
        return list(json.loads(row["payload_json"])), row["content_hash"], _parse_time(row["observed_at"])

    def get_cursor(self, cursor_key: str) -> Cursor:
        row = self.connection.execute("SELECT * FROM collection_cursors WHERE cursor_key=?", (cursor_key,)).fetchone()
        return Cursor(cursor_key, _parse_time(row["last_observed_at"]) if row else None,
                      _parse_time(row["last_success_at"]) if row else None,
                      json.loads(row['coverage_json']) if row and row['coverage_json'] else None)

    def advance_cursor(self, cursor_key: str, observed_at: datetime, *, successful: bool,
                       coverage: dict[str, Any] | None = None) -> None:
        current = self.get_cursor(cursor_key)
        latest = max(filter(None, (current.last_observed_at, observed_at)), default=observed_at)
        success = observed_at if successful else current.last_success_at
        self.connection.execute("INSERT OR REPLACE INTO collection_cursors(cursor_key, last_observed_at, last_success_at,coverage_json) VALUES (?, ?, ?, ?)",
                                (cursor_key, _iso(latest), _iso(success), json.dumps(coverage if coverage is not None else current.coverage)))
        self.connection.commit()

    def record_health(self, source_id: str, dataset_id: str, *, state: DataState, latency_ms: float, fetched_at: datetime, latest_observation_at: datetime | None = None, expected_symbols: int = 0, received_symbols: int = 0, cache_hit: bool = False, coverage_tier: str = CoverageTier.MARKET_WIDE.value, cache_age_seconds: float | None = None) -> None:
        success = int(state in {DataState.SUCCESS, DataState.FALLBACK, DataState.PARTIAL})
        self.connection.execute("""INSERT INTO source_health(source_id, dataset_id, success_count, failure_count, total_latency_ms, last_fetched_at, latest_observation_at, last_state, expected_symbols, received_symbols, cache_hits, fallback_count, schema_drift_count, coverage_tier, last_cache_age_seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(source_id, dataset_id) DO UPDATE SET success_count=source_health.success_count+excluded.success_count, failure_count=source_health.failure_count+excluded.failure_count, total_latency_ms=source_health.total_latency_ms+excluded.total_latency_ms, last_fetched_at=excluded.last_fetched_at, latest_observation_at=COALESCE(excluded.latest_observation_at, source_health.latest_observation_at), last_state=excluded.last_state, expected_symbols=excluded.expected_symbols, received_symbols=excluded.received_symbols, cache_hits=source_health.cache_hits+excluded.cache_hits, fallback_count=source_health.fallback_count+excluded.fallback_count, schema_drift_count=source_health.schema_drift_count+excluded.schema_drift_count, coverage_tier=excluded.coverage_tier, last_cache_age_seconds=excluded.last_cache_age_seconds""", (source_id, dataset_id, success, int(not success), latency_ms, _iso(fetched_at), _iso(latest_observation_at), state.value, expected_symbols, received_symbols, int(cache_hit), int(state == DataState.FALLBACK), int(state == DataState.SCHEMA_DRIFT), coverage_tier, cache_age_seconds))
        self.connection.commit()

    def source_health_summary(self, *, source_id: str | None = None, dataset_id: str | None = None,
                              limit: int = 200, after: tuple[str, str] | None = None) -> tuple[dict[str, Any], ...]:
        """Return persisted health aggregates without exposing raw responses."""
        if not 1 <= limit <= 201:
            raise ValueError("limit must be 1..201")
        clauses, values = [], []
        if source_id is not None:
            clauses.append("source_id=?"); values.append(source_id)
        if dataset_id is not None:
            clauses.append("dataset_id=?"); values.append(dataset_id)
        if after is not None:
            clauses.append("(source_id>? OR (source_id=? AND dataset_id>?))")
            values.extend((after[0], after[0], after[1]))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(limit)
        rows = self.connection.execute(f"SELECT source_id,dataset_id,success_count,failure_count,total_latency_ms,last_fetched_at,latest_observation_at,last_state,expected_symbols,received_symbols,cache_hits,fallback_count,schema_drift_count,coverage_tier,last_cache_age_seconds FROM source_health{where} ORDER BY source_id,dataset_id LIMIT ?", values).fetchall()
        result = []
        for row in rows:
            total = row[2] + row[3]
            result.append({"source_id": row[0], "dataset_id": row[1], "success_rate": row[2] / total if total else 0.0, "average_latency_ms": row[4] / total if total else 0.0, "last_fetched_at": row[5], "latest_observation_at": row[6], "last_state": row[7], "expected_symbols": row[8], "received_symbols": row[9], "missing_symbols": max(0,row[8]-row[9]), "cache_hits": row[10], "fallback_count": row[11], "schema_drift_count": row[12], "coverage_tier": row[13], "cache_age_seconds": row[14]})
        return tuple(result)

    def source_health(self, source_id: str, dataset_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM source_health WHERE source_id=? AND dataset_id=?", (source_id, dataset_id)).fetchone()
        if row is None:
            return None
        total = row["success_count"] + row["failure_count"]
        return {"source_id": source_id, "dataset_id": dataset_id, "success_rate": row["success_count"] / total if total else 0.0, "average_latency_ms": row["total_latency_ms"] / total if total else 0.0, "last_fetched_at": row["last_fetched_at"], "latest_observation_at": row["latest_observation_at"], "last_state": row["last_state"], "expected_symbols": row["expected_symbols"], "received_symbols": row["received_symbols"], "missing_symbols": max(0,row["expected_symbols"]-row["received_symbols"]), "cache_hits": row["cache_hits"], "fallback_count": row["fallback_count"], "schema_drift_count": row["schema_drift_count"], "coverage_tier": row["coverage_tier"], "cache_age_seconds": row["last_cache_age_seconds"]}

    def get_admin_setting(self, key: str) -> tuple[Any, int] | None:
        row = self.connection.execute("SELECT value_json,version FROM admin_settings WHERE setting_key=?", (key,)).fetchone()
        return (json.loads(row[0]), row[1]) if row else None

    def put_admin_setting(self, key: str, value: Any, *, actor: str, expected_version: int | None = None,
                          audit_resource: str = "admin_setting", audit_detail: dict[str, Any] | None = None) -> int:
        current = self.get_admin_setting(key)
        if expected_version is not None and expected_version < 0:
            raise ControlPlaneError("expected version must be non-negative")
        now = _iso(utc_now())
        detail = dict(audit_detail or {})
        with self.connection:
            if current is None:
                if expected_version not in (None, 0):
                    raise ControlPlaneError("setting has changed; reload before saving")
                version = 1
                try:
                    self.connection.execute("INSERT INTO admin_settings(setting_key,value_json,version,updated_at,updated_by) VALUES (?,?,?,?,?)", (key, json.dumps(value, ensure_ascii=False), version, now, actor))
                except sqlite3.IntegrityError as error:
                    raise ControlPlaneError("setting has changed; reload before saving") from error
            else:
                if expected_version is not None and current[1] != expected_version:
                    raise ControlPlaneError("setting has changed; reload before saving")
                version = current[1] + 1
                updated = self.connection.execute("UPDATE admin_settings SET value_json=?,version=?,updated_at=?,updated_by=? WHERE setting_key=?" + (" AND version=?" if expected_version is not None else ""), (json.dumps(value, ensure_ascii=False), version, now, actor, key, expected_version) if expected_version is not None else (json.dumps(value, ensure_ascii=False), version, now, actor, key))
                if expected_version is not None and updated.rowcount != 1:
                    raise ControlPlaneError("setting has changed; reload before saving")
            detail["version"] = version
            self.connection.execute("INSERT INTO admin_audit(action,resource,resource_key,actor,detail_json,created_at) VALUES (?,?,?,?,?,?)", ("update", audit_resource, key.removeprefix("governance:"), actor, json.dumps(detail, ensure_ascii=False), now))
        return version

    def admin_audit(self, *, limit: int = 50) -> tuple[dict[str, Any], ...]:
        rows = self.connection.execute("SELECT action,resource,resource_key,actor,detail_json,created_at FROM admin_audit ORDER BY created_at DESC,audit_id DESC LIMIT ?", (limit,)).fetchall()
        return tuple({"action": r[0], "resource": r[1], "resource_key": r[2], "actor": r[3], "detail": json.loads(r[4]), "created_at": r[5]} for r in rows)

    def governance_history(self, governance_key: str, *, limit: int = 50) -> tuple[dict[str, Any], ...]:
        rows = self.connection.execute("SELECT action,resource,resource_key,actor,detail_json,created_at FROM admin_audit WHERE resource='governance' AND resource_key=? ORDER BY created_at DESC,audit_id DESC LIMIT ?", (governance_key, limit)).fetchall()
        return tuple({"action": r[0], "resource": r[1], "resource_key": r[2], "actor": r[3], "detail": json.loads(r[4]), "created_at": r[5]} for r in rows)

    def prune(self, *, before: datetime, batch_size: int = 500) -> dict[str, int]:
        """Bounded retention for the SQLite reference, matching PostgreSQL."""
        if batch_size < 1 or batch_size > 5000:
            raise ValueError("batch_size must be 1..5000")
        counts: dict[str, int] = {}
        for table, column in (("response_cache", "expires_at"), ("executions", "requested_at"), ("source_health", "last_fetched_at")):
            rows = self.connection.execute(f"SELECT rowid FROM {table} WHERE {column} < ? LIMIT ?", (_iso(before), batch_size)).fetchall()
            if not rows:
                counts[table] = 0
                continue
            placeholders = ",".join("?" for _ in rows)
            cursor = self.connection.execute(f"DELETE FROM {table} WHERE rowid IN ({placeholders})", tuple(row[0] for row in rows))
            counts[table] = cursor.rowcount
        self.connection.commit()
        return counts

    def __enter__(self) -> "SQLiteControlPlane":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _symbol(value: str) -> str:
    normalized = str(value).strip().upper()
    if not normalized or len(normalized) > 20 or not all(character.isalnum() or character in "-_" for character in normalized):
        raise ValueError("invalid stock symbol")
    return normalized


def _analysis_options(event: dict[str, Any]) -> dict[str, Any]:
    required = {
        "eventType": "core.dataset.ready.v1", "datasetId": "core", "schemaVersion": "1.0.0",
        "executionId": None, "analysisAsOf": None, "coreSnapshotId": None,
        "coreSnapshotUri": None, "coreSnapshotHash": None,
    }
    missing = [key for key, expected in required.items() if not str(event.get(key, "")).strip() or expected and event[key] != expected]
    if missing or not isinstance(event.get("rowCount"), int) or event["rowCount"] < 0:
        raise ControlPlaneError(f"invalid Core ready event: {','.join(missing) or 'rowCount'}")
    if not str(event["coreSnapshotUri"]).startswith("gs://"):
        raise ControlPlaneError("invalid Core ready event: coreSnapshotUri")
    digest = str(event["coreSnapshotHash"])
    if len(digest) != 71 or not digest.startswith("sha256:") or any(character not in "0123456789abcdef" for character in digest[7:]):
        raise ControlPlaneError("invalid Core ready event: coreSnapshotHash")
    date.fromisoformat(str(event["analysisAsOf"]))
    options = {
        "core_execution_id": event["executionId"], "analysis_as_of": event["analysisAsOf"],
        "core_snapshot_id": event["coreSnapshotId"], "core_snapshot_uri": event["coreSnapshotUri"],
        "core_snapshot_hash": event["coreSnapshotHash"], "schema_version": event.get("martSchemaVersion", "1"),
        "feature_version": event.get("featureVersion", "1"), "model_version": event.get("modelVersion", "deterministic-v1"),
        "governance_snapshot_version": event.get("governanceSnapshotVersion", "gov-1"),
    }
    if isinstance(event.get("scopes"), list):
        options["scopes"] = event["scopes"]
    return options


def _analysis_request(event: dict[str, Any], symbols: Iterable[str] | None) -> tuple[tuple[str, ...], dict[str, Any]]:
    options = _analysis_options(event)
    scopes = options.get("scopes", [])
    if any(not isinstance(scope, dict) or not isinstance(scope.get("symbols"), list) for scope in scopes):
        raise ControlPlaneError("Core snapshot scopes are invalid")
    available = {_symbol(symbol) for scope in scopes for symbol in scope["symbols"]}
    requested = tuple(sorted({_symbol(symbol) for symbol in symbols})) if symbols is not None else tuple(sorted(available))
    if not requested:
        raise ControlPlaneError("Core snapshot has no symbols available for analysis")
    if available and not set(requested) <= available:
        raise ControlPlaneError("selected stocks are not available in the latest Core snapshot")
    if symbols is not None:
        options["scopes"] = [{"type": "symbol", "id": symbol, "symbols": [symbol]} for symbol in requested]
    return requested, options
