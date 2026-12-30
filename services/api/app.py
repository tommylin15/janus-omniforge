"""FastAPI boundary for the WBS 4J private workspace."""

from __future__ import annotations

import json
from functools import lru_cache
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from hashlib import sha256
import logging
import os
import re
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, Callable
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, BackgroundTasks, Body, Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

from packages.observability import redact
from packages.stock_safety_and_dividends import compute_technical_bias_vote
from packages.etf_catalog import EtfCatalogUnavailable, find_official_etf, looks_like_etf_code
from packages.admin_api import AdminConflictError, AdminValidationError
from packages.web_api import (PublicReportNotFound, PublicReportWaiting, PublicStockNotFound,
                              QueryValidationError)
from .auth import (AuthenticatedAdmin, AuthenticatedUser, GoogleAdminAuthenticator,
                   GoogleUserAuthenticator, allowed_admin_emails)
from .context_sources import ContextSourceError, ContextSourceService, CoreContextReader
from .mcp_adapter import McpAdapter
from .mcp_oauth import MCP_WATCHLIST_WRITE_SCOPE, McpOAuth, OAuthSettings, RepositoryOAuthCodeStore, parse_form
from .models import (AdminResponseOut, AnalysisFeedbackIn, CorePageOut, CoreSummaryOut, MarketHomeOut,
                     BrokerProfileIn, CashPositionIn, CorrectionIn,
                     DividendConfirmIn, DividendDismissIn, DividendDraftPatchIn, DividendScanIn,
                     HealthOut, InvestmentProfileIn, InvestmentProfileOut, LedgerEventIn,
                     LedgerReversalIn, MonthlyLedgerSummaryOut,
                     NoteIn, NoteRevisionIn, PortfolioExposureOut, PortfolioPerformanceOut,
                     PortfolioStressOut, PortfolioSummaryOut,
                     PrivateResponseOut, PublicDatasetOut, PublicVisualSeriesOut, PublicReportListOut, PublicReportOut, PublicWaitingOut,
                     WatchlistIn, WatchlistOrderIn, WatchlistSyncIn,
                     GovernanceDiffIn, GovernanceEditIn, MembershipEditIn)
from .repository import ConflictError, NotFoundError, OversellError, repository_from_env
from .private_pipeline import ledger_net_cash_flow, stock_identity
from .portfolio_value_history import load_portfolio_value_history
from .fast_annual_pnl import FastPnlTooLarge, FastPnlVersionMoved, read_annual_pnl, read_pnl_breakdowns
from .private_recalc_queue import CloudRunPrivateRecalcTrigger, QueuedPrivateRecalculator
from .public_runtime import build_admin_service, build_core_service, build_pipeline_service, build_public_service
from .store import PrivateIcebergStore
from .intraday_quotes import MisQuotes, TAIPEI, market_phase, value_holdings
from .quote_router import QuoteRouter, ROUTE_VERSION
from .shioaji_quotes import ShioajiQuotes
from .analysis import AnalysisService, CEOJobTrigger, InsightV2JobTrigger, CEORequestIn, CEOCapabilityIn, CEOProfileIn
from .usage import UsageBatch, UsagePreference, UsageService, UsageBodyLimit


class AiAssistantAskIn(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=20)
    skill: str = Field("change", max_length=32)
    question: str = Field("", max_length=300)
    stream: bool = False




def _watchlist_signal(change_percent: Any, price_status: Any) -> dict[str, str]:
    """Pure descriptive daily momentum weather signal (never a buy/sell directive)."""
    if str(price_status or "") == "missing" or change_percent is None:
        return {"signal_label": "今日平盤", "signal_tone": "neutral"}
    try:
        pct = float(change_percent) * 100.0
    except (TypeError, ValueError):
        return {"signal_label": "今日平盤", "signal_tone": "neutral"}
    if pct >= 4.0:
        return {"signal_label": "今日強彈", "signal_tone": "strong_bull"}
    if pct >= 1.2:
        return {"signal_label": "今日偏多", "signal_tone": "bull"}
    if pct <= -4.0:
        return {"signal_label": "今日轉弱", "signal_tone": "strong_bear"}
    if pct <= -1.2:
        return {"signal_label": "今日偏弱", "signal_tone": "bear"}
    return {"signal_label": "今日平盤", "signal_tone": "neutral"}


def _watchlist_price_change(row: dict[str, Any], quote: dict[str, Any] | None) -> dict[str, Any]:
    """Quote vs the correct persisted prior session, fail-closed on mismatched dates."""
    result = {"change": None, "change_percent": None, "previous_close": None,
              "previous_close_date": None}
    base_date = str(row.get("price_date") or "")[:10]
    if not base_date:
        return result
    raw_current = row.get("market_price")
    raw_reference = row.get("previous_close")
    reference_date = str(row.get("previous_close_date") or "")[:10]
    if quote:
        quote_date = str(quote.get("price_date") or "")[:10]
        if quote_date > base_date and len(quote_date) == 10:
            raw_reference = raw_current
            reference_date = base_date
        elif quote_date != base_date:
            return result
        raw_current = quote.get("price")
    try:
        current = Decimal(str(raw_current))
        previous = Decimal(str(raw_reference))
        if not (current.is_finite() and previous.is_finite() and current > 0 and previous > 0):
            return result
        if not reference_date or reference_date >= (str(quote.get("price_date"))[:10] if quote else base_date):
            return result
        delta = current - previous
        return {"change": str(delta), "change_percent": str(delta / previous),
                "previous_close": str(previous), "previous_close_date": reference_date}
    except (InvalidOperation, TypeError, ValueError):
        return result


def _owner_today_relevant(rows: list[dict[str, Any]], now: date) -> dict[str, Any]:
    """Deterministic owner-scoped follow-up/target relevance; not a trade signal."""
    items: list[tuple[int, dict[str, Any]]] = []
    for row in rows[:50]:
        symbol = str(row.get("symbol") or "").strip()
        if not symbol:
            continue
        name = str(row.get("stock_name") or symbol).strip()[:80]
        price_date = str(row.get("price_date") or "")[:10]
        try:
            age = (now - date.fromisoformat(price_date)).days
        except ValueError:
            age = None
        followups = row.get("pending_note_count")
        try:
            n = max(0, int(followups or 0))
        except (ValueError, TypeError):
            n = 0
        if n:
            items.append((0, {"symbol": symbol, "title": f"{name}：有 {n} 項待追蹤筆記",
                              "kind": "follow_up", "note_count": n, "data_as_of": None}))
        if age is not None and 0 <= age <= 7:
            try:
                current = Decimal(str(row.get("market_price") or ""))
                target = Decimal(str(row.get("target_price") or ""))
                if (current.is_finite() and target.is_finite() and current > 0 and target > 0
                        and abs(current / target - 1) <= Decimal("0.03")):
                    pct = abs(current / target - 1) * 100
                    items.append((1, {"symbol": symbol,
                        "title": f"{name}：距自行設定目標價約 {pct:.1f}%",
                        "kind": "near_owner_target", "note_count": 0, "data_as_of": price_date}))
            except (InvalidOperation, ValueError, TypeError, ZeroDivisionError):
                pass
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _, item in sorted(items, key=lambda x: (x[0], x[1]["symbol"])):
        if item["symbol"] in seen:
            continue
        seen.add(item["symbol"])
        unique.append(item)
        if len(unique) == 3:
            break
    return {"schema_version": "owner-today.v1", "status": "available" if unique else "missing",
            "as_of": now.isoformat(), "items": unique}


LOGGER = logging.getLogger(__name__)
LOGGER.setLevel(logging.INFO)
AUDIT_LOGGER = logging.getLogger("uvicorn.error")
AUDIT_LOGGER.setLevel(logging.INFO)


def _router_family(path: str) -> str | None:
    for family, prefix in (("mcp", "/mcp"), ("mcp", "/oauth/"), ("public", "/api/v1/public/"), ("private", "/api/v1/me/"),
                           ("admin", "/api/v1/admin/"), ("admin", "/api/v1/core/")):
        if path.startswith(prefix):
            return family
    return None


class _RateLimiter:
    """Small per-process fixed-window guard; Cloud Run instance scaling remains the outer ceiling."""

    def __init__(self, limits: dict[str, int], *, window_seconds: int = 60) -> None:
        self.limits, self.window_seconds = limits, window_seconds
        self._buckets: dict[tuple[str, str], tuple[float, int]] = {}
        self._lock = Lock()

    def retry_after(self, family: str, identity: str) -> int:
        now, bucket = monotonic(), (family, identity)
        with self._lock:
            if bucket not in self._buckets and len(self._buckets) >= 4096:
                self._buckets = {key: value for key, value in self._buckets.items()
                                 if now - value[0] < self.window_seconds}
                if len(self._buckets) >= 4096:
                    self._buckets.pop(next(iter(self._buckets)))
            started, count = self._buckets.get(bucket, (now, 0))
            if now - started >= self.window_seconds:
                started, count = now, 0
            if count >= self.limits[family]:
                return max(1, int(self.window_seconds - (now - started) + .999))
            self._buckets[bucket] = (started, count + 1)
        return 0


def _positive_env(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


class _PublicUserCORSMiddleware(CORSMiddleware):
    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http" and not scope["path"].startswith(("/api/v1/public/", "/api/v1/me/")):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


_FLUTTER_NO_STORE_FILES = frozenset({
    "index.html",
    "admin-index.html",
    "manifest.json",
    "admin-manifest.json",
    "build-id.txt",
    "flutter_service_worker.js",
    "main.dart.js",
})


def _flutter_asset_headers(path: str = "") -> dict[str, str]:
    """Revalidate the dev app shell after deploy; cache only content-hashed bundles."""
    name = Path(path).name
    headers = {"Cross-Origin-Opener-Policy": "unsafe-none"}
    if not path or name in _FLUTTER_NO_STORE_FILES:
        headers["Cache-Control"] = "no-store, max-age=0"
    elif name.startswith("flutter_bootstrap"):
        headers["Cache-Control"] = "no-store, max-age=0"
    elif name.startswith("main.") and name.endswith(".dart.js"):
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif (
        "canvaskit/" in path
        or Path(name).suffix.lower() in {".wasm", ".ttf", ".otf", ".png", ".svg", ".ico", ".webp", ".woff2"}
    ):
        headers["Cache-Control"] = "public, max-age=86400"
    return headers


class _SelectiveGZipMiddleware:
    """Compress responses >= 500 bytes while bypassing SSE streaming routes."""

    def __init__(self, app: Any, minimum_size: int = 500) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path") or "")
            if path == "/api/v1/me/ai-assistant/ask":
                await self.app(scope, receive, send)
                return
        await self.gzip(scope, receive, send)


async def _bounded_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Request too large")
        body.extend(chunk)
    return bytes(body)


class _Lazy:
    def __init__(self, factory: Callable[[], Any]) -> None:
        self.factory, self.value = factory, None

    def __getattr__(self, name: str) -> Any:
        if self.value is None: self.value = self.factory()
        return getattr(self.value, name)


def create_app(repository: Any | None = None, store: Any | None = None,
               verifier: Callable[..., Any] | None = None, *, audience: str | None = None,
               core: Any | None = None, query_core: Any | None = None,
               admin_verifier: Callable[..., Any] | None = None,
               admin_audience: str | None = None,
               admin_emails: frozenset[str] | None = None,
               admin_service: Any | None = None,
               pipeline_service: Any | None = None,
               public: Any | None = None,
               oauth_facade: Any | None = None,
               quotes: Any | None = None,
               private_recalculator: Any | None = None,
               analysis_service: Any | None = None) -> FastAPI:
    from packages.postgres_bundle import load_postgres_bundle
    bundle_fields: dict[str, str | tuple[str, ...]] = {
        "GOOGLE_USER_CLIENT_ID": "google_user_client_id",
        "GOOGLE_ADMIN_CLIENT_ID": ("web_google_client_id", "google_client_id"),
    }
    if oauth_facade is None and os.getenv("MCP_OAUTH_ENABLED", "false").strip().lower() == "true":
        bundle_fields.update({
            "GOOGLE_USER_CLIENT_SECRET": "google_user_client_secret",
            "MCP_OAUTH_SIGNING_KEY": "mcp_oauth_signing_key",
        })
    load_postgres_bundle("JANUS_API_POSTGRES_BUNDLE", bundle_fields)
    quotes = quotes or (ShioajiQuotes() if os.getenv("JANUS_SHIOAJI_QUOTES_ENABLED", "true").lower() == "true" else MisQuotes())
    repository = repository or _Lazy(repository_from_env)
    quote_router = QuoteRouter(repository, quotes)
    analysis_service = analysis_service or AnalysisService(repository, CEOJobTrigger(), InsightV2JobTrigger())
    store = store or _Lazy(PrivateIcebergStore.from_env)
    queued_recalculator = private_recalculator is None
    core = core or _Lazy(CoreContextReader.from_env)
    if query_core is None:
        def unavailable_core() -> Any:
            try:
                return build_core_service()
            except Exception as error:
                LOGGER.warning("core runtime unavailable: %s", type(error).__name__)
                raise HTTPException(status_code=503, detail="core query unavailable") from error
        query_core = _Lazy(unavailable_core)
    if public is None:
        def unavailable_public() -> Any:
            try:
                return build_public_service()
            except Exception as error:
                detail = str(error)
                prefix = "public runtime setup failed at "
                detail = detail.removeprefix(prefix) if detail.startswith(prefix) else type(error).__name__
                LOGGER.warning("public runtime unavailable: %s", detail)
                raise HTTPException(status_code=503, detail="public reports unavailable") from error
        public = _Lazy(unavailable_public)
    if admin_service is None:
        def unavailable_admin() -> Any:
            try:
                return build_admin_service()
            except Exception as error:
                LOGGER.warning("admin runtime unavailable: %s", type(error).__name__)
                raise HTTPException(status_code=503, detail="admin unavailable") from error
        admin_service = _Lazy(unavailable_admin)
    if pipeline_service is None:
        def unavailable_pipeline() -> Any:
            try:
                return build_pipeline_service()
            except Exception as error:
                LOGGER.warning("pipeline service unavailable: %s", type(error).__name__)
                raise HTTPException(status_code=503, detail="pipeline service unavailable") from error
        pipeline_service = _Lazy(unavailable_pipeline)

    if queued_recalculator:
        def private_recalc_worker_count() -> int:
            setting = admin_service.setting("private_recalc_workers").get("value") or {"workers": 2}
            workers = int(setting.get("workers", 2)) if isinstance(setting, dict) else 2
            if not 2 <= workers <= 8:
                raise RuntimeError("private recalculation worker setting is invalid")
            return workers

        private_recalculator = _Lazy(lambda: QueuedPrivateRecalculator(
            repository,
            private_recalc_worker_count,
            CloudRunPrivateRecalcTrigger.from_env(),
        ))

    contexts = ContextSourceService(repository,store,core)
    # Any verified Google account may create and access its own owner-scoped workspace;
    # GOOGLE_USER_ALLOWED_EMAILS remains enforced only on MCP OAuth (OAuthSettings).
    auth = GoogleUserAuthenticator(audience or os.getenv("GOOGLE_USER_CLIENT_ID", ""), repository,
                                   verifier=verifier)
    admin_auth = GoogleAdminAuthenticator(
        admin_audience or os.getenv("GOOGLE_ADMIN_CLIENT_ID", ""),
        admin_emails if admin_emails is not None else allowed_admin_emails(),
        shared_audience=audience or os.getenv("GOOGLE_USER_CLIENT_ID", ""),
        verifier=admin_verifier,
    )
    mcp_oauth = oauth_facade if oauth_facade is not None else _Lazy(lambda: McpOAuth(
        OAuthSettings.from_env(), RepositoryOAuthCodeStore(repository), repository.resolve_user,
    ))

    def oauth_service() -> McpOAuth:
        try:
            if not isinstance(mcp_oauth, _Lazy): return mcp_oauth
            if mcp_oauth.value is None:
                mcp_oauth.value = mcp_oauth.factory()
            return mcp_oauth.value
        except ValueError as error:
            LOGGER.warning("MCP OAuth configuration unavailable: %s", error)
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "MCP OAuth is unavailable") from error

    def quote_session(now: datetime | None = None) -> tuple[datetime, str]:
        current = now or datetime.now(TAIPEI)
        phase = market_phase(current)
        if phase in {"regular", "closing_pending_eod"}:
            try:
                schedule = admin_service.setting("schedule").get("value") or {}
                holidays = set(schedule.get("holiday_overrides", [])) | {
                    value for value in os.getenv("MARKET_HOLIDAYS", "").split(",") if value
                }
                if current.astimezone(TAIPEI).date().isoformat() in holidays:
                    phase = "closed"
            except Exception as error:
                LOGGER.warning("quote calendar unavailable: %s", type(error).__name__)
                phase = "closed"
        return current, phase

    def recalculate_private_mart(user_id: UUID, trigger_source: str) -> dict[str, Any]:
        if queued_recalculator:
            return dict(private_recalculator.run_user(user_id, trigger_source))
        return dict(private_recalculator.run_user(user_id))

    def recalculate_private_mart_safely(user_id: UUID) -> None:
        try:
            recalculate_private_mart(user_id, "mutation")
        except Exception as error:
            LOGGER.warning(
                "immediate private recalculation enqueue/dispatch failed; scheduled pipeline remains fallback: %s",
                type(error).__name__,
            )

    def supplement_stocks_safely() -> None:
        from .stock_supplement import wake_stock_supplement
        wake_stock_supplement(repository,pipeline_service)

    def resolve_prices(identities: dict[str, dict[str, Any]], *, force: bool = False,
                       cache_only: bool = False):
        # Read *all* actual owner holdings, even outside the research 500
        # and including TPEx ETFs; exact exchange-symbol echo is checked
        # by MIS before accepting candidate or verified OTC observations.
        mis = {
            symbol: identity for symbol, identity in identities.items()
            if identity.get("enabled", True) is not False
            and str(identity.get("market", "")).upper() in {"TWSE", "TWSE_INDEX", "TPEX", "OTC", "TPEX_UNVERIFIED"}
        }
        current, phase = quote_session()
        authorized = os.getenv("JANUS_MIS_QUOTES_ENABLED", "false").lower() == "true"
        prices, refresh = quote_router.resolve(
            identities,
            # Manual refresh is an explicit, 10-second-throttled request:
            # it remains available after market close and while an EOD
            # projection is late. The MIS tick date stays authoritative and
            # old observations remain STALE; only regular hours auto-refresh.
            refresh=bool(mis) and authorized and not cache_only and (phase == "regular" or force),
            force=force, now=current,
        )
        # Official TPEx OpenAPI provides *EOD only*, never an intraday
        # tick. A single owner-demand batch after the EOD handoff is enough;
        # existing last-success stays visible when that source is blocked.
        # A forced Owner request may already include a 5s MIS direct
        # attempt + the private Taiwan proxy fallback. Do not serially add
        # up to two 12s TPEx EOD probes to that interactive request and
        # cause the UI to timeout. The next non-forced GET performs the
        # independent official TPEx EOD handoff.
        if phase != "regular" and not force:
            tpex = quote_router.refresh_tpex(identities, now=current)
            if tpex["updated"]:
                prices = quote_router.read(identities, now=current)
            if tpex["status"] != "idle":
                refresh = {**refresh, "tpex_eod": tpex["status"],
                           "tpex_updated": tpex["updated"]}
        return prices, refresh, current, phase, authorized

    api = FastAPI(title="Janus User API", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
    limiter = _RateLimiter({
        "public": _positive_env("PUBLIC_RATE_LIMIT_PER_MINUTE", 120),
        "private": _positive_env("PRIVATE_RATE_LIMIT_PER_MINUTE", 60),
        "private_peer": _positive_env("PRIVATE_RATE_LIMIT_PER_MINUTE", 60) * 2,
        "admin": _positive_env("ADMIN_RATE_LIMIT_PER_MINUTE", 30),
        "admin_peer": _positive_env("ADMIN_RATE_LIMIT_PER_MINUTE", 30) * 2,
        "mcp": _positive_env("MCP_RATE_LIMIT_PER_MINUTE", 60),
        "mcp_peer": _positive_env("MCP_RATE_LIMIT_PER_MINUTE", 60) * 2,
    })

    @api.middleware("http")
    async def boundary_policy(request: Request, call_next: Callable[..., Any]):
        started = monotonic()
        family = _router_family(request.url.path)
        if family and not request.url.path.endswith("/health"):
            authorization = request.headers.get("authorization", "")
            peer = request.client.host if request.client else "unknown"
            if family == "public":
                retry = limiter.retry_after("public", peer)
            elif authorization:
                auth_identity = sha256(authorization.encode()).hexdigest()[:16]
                retry = limiter.retry_after(family, auth_identity) or limiter.retry_after(f"{family}_peer", peer)
            else:
                retry = limiter.retry_after(family, peer)
            if retry:
                response = JSONResponse({"detail": "rate limit exceeded"}, status_code=429,
                                        headers={"Retry-After": str(retry)})
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        request_id = str(uuid4())
        duration_ms = round((monotonic() - started) * 1000)
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if family:
            request_message = (f"api_request family={family} method={request.method} "
                               f"status={response.status_code} duration_ms={duration_ms} request_id={request_id}")
            LOGGER.info(request_message)
            AUDIT_LOGGER.info(request_message)
        if family and (family == "admin" or request.method not in {"GET", "HEAD", "OPTIONS"}
                       or response.status_code >= 400):
            audit_message = (f"api_audit family={family} method={request.method} "
                             f"status={response.status_code} duration_ms={duration_ms} request_id={request_id}")
            LOGGER.info(audit_message)
            AUDIT_LOGGER.info(audit_message)
        return response
    api.add_middleware(UsageBodyLimit)
    api.add_middleware(_SelectiveGZipMiddleware, minimum_size=500)
    origins=[value.strip() for value in os.getenv("USER_CORS_ORIGINS","").split(",") if value.strip()]
    if origins:
        api.add_middleware(_PublicUserCORSMiddleware,allow_origins=origins,allow_credentials=False,
                           allow_methods=["GET","POST","PUT","PATCH","DELETE"],allow_headers=["Authorization","Content-Type","Idempotency-Key"])
    def authenticate(request: Request) -> AuthenticatedUser: return auth(request)
    def authenticate_admin(request: Request) -> Any: return admin_auth(request)
    public_router = APIRouter(prefix="/api/v1/public", tags=["public"])
    private = APIRouter(prefix="/api/v1/me", dependencies=[Depends(authenticate)], tags=["private"],
                        responses={200: {"model": PrivateResponseOut}})
    admin = APIRouter(prefix="/api/v1/admin", dependencies=[Depends(authenticate_admin)], tags=["admin"],
                      responses={200: {"model": AdminResponseOut}})
    legacy_core = APIRouter(prefix="/api/v1/core", dependencies=[Depends(authenticate_admin)], tags=["admin"])

    def user(request_user: AuthenticatedUser = Depends(authenticate)) -> AuthenticatedUser: return request_user
    def key(value: str = Header(alias="Idempotency-Key", min_length=8, max_length=128)) -> str: return value

    @api.get("/.well-known/oauth-protected-resource/mcp")
    @api.get("/.well-known/oauth-protected-resource")
    def mcp_protected_resource() -> dict[str, Any]:
        return oauth_service().protected_resource_metadata()

    @api.get("/.well-known/oauth-authorization-server")
    def mcp_authorization_server() -> dict[str, Any]:
        return oauth_service().authorization_server_metadata()

    @api.post("/oauth/register", status_code=status.HTTP_201_CREATED)
    async def mcp_register(request: Request) -> Response:
        try:
            metadata = json.loads(await _bounded_body(request, 4096))
            if not isinstance(metadata, dict):
                raise ValueError("invalid metadata")
            result = oauth_service().register_client(metadata)
        except (ValueError, TypeError, HTTPException):
            return JSONResponse({"error": "invalid_client_metadata"}, status_code=400,
                                headers={"Cache-Control": "no-store"})
        return JSONResponse(result, status_code=201, headers={"Cache-Control": "no-store"})

    @api.get("/oauth/authorize")
    def mcp_authorize(request: Request) -> Response:
        return oauth_service().begin_authorization(dict(request.query_params))

    @api.get("/oauth/google/callback")
    def mcp_google_callback(request: Request) -> Response:
        return oauth_service().google_callback(dict(request.query_params))

    @api.post("/oauth/authorize/complete")
    async def mcp_authorize_complete(request: Request) -> Response:
        form = parse_form(request, await _bounded_body(request, 16_384))
        return oauth_service().complete_authorization(form.get("token", ""), form.get("approved") == "true")

    @api.post("/oauth/token")
    async def mcp_token(request: Request) -> Response:
        form = parse_form(request, await _bounded_body(request, 16_384))
        return JSONResponse(oauth_service().exchange_token(form),
                            headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    @api.post("/oauth/revoke", status_code=status.HTTP_200_OK)
    async def mcp_revoke(request: Request) -> Response:
        form = parse_form(request, await _bounded_body(request, 16_384))
        oauth_service().revoke_token(form)
        return Response(status_code=status.HTTP_200_OK, headers={"Cache-Control": "no-store"})

    @api.post("/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        try:
            body = await _bounded_body(request, 65_536)
        except HTTPException:
            return JSONResponse({"jsonrpc":"2.0","id":None,
                                 "error":{"code":-32600,"message":"Request too large"}}, status_code=413)
        try: value = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"jsonrpc":"2.0","id":None,
                                 "error":{"code":-32700,"message":"Parse error"}}, status_code=400)
        response, response_status, headers = McpAdapter(contexts, oauth_service()).handle(
            value, request.headers.get("authorization", ""))
        if response is None: return Response(status_code=response_status, headers=headers)
        return JSONResponse(jsonable_encoder(response), status_code=response_status, headers=headers)

    async def conflict_handler(_request: Any, error: Exception):
        return JSONResponse({"detail":redact(error)}, status_code=status.HTTP_409_CONFLICT)

    async def missing_handler(_request: Any, error: Exception):
        return JSONResponse({"detail":redact(error) or "not found"}, status_code=status.HTTP_404_NOT_FOUND)

    async def invalid_handler(_request: Any, error: Exception):
        return JSONResponse({"detail":redact(error)}, status_code=status.HTTP_422_UNPROCESSABLE_ENTITY)

    async def unavailable_handler(_request: Any, error: Exception):
        LOGGER.warning("api request failed: %s", type(error).__name__)
        return JSONResponse({"detail":"service unavailable"}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    async def admin_invalid_handler(_request: Any, error: Exception):
        return JSONResponse({"detail": redact(error)}, status_code=status.HTTP_422_UNPROCESSABLE_ENTITY)

    api.add_exception_handler(ConflictError, conflict_handler)
    api.add_exception_handler(AdminConflictError, conflict_handler)
    api.add_exception_handler(OversellError, conflict_handler)
    api.add_exception_handler(NotFoundError, missing_handler)
    api.add_exception_handler(PublicReportNotFound, missing_handler)
    api.add_exception_handler(PublicStockNotFound, missing_handler)
    api.add_exception_handler(ContextSourceError, invalid_handler)
    api.add_exception_handler(QueryValidationError, invalid_handler)
    api.add_exception_handler(AdminValidationError, admin_invalid_handler)
    api.add_exception_handler(Exception, unavailable_handler)

    @api.get("/health", response_model=HealthOut)
    def health() -> dict[str, str]: return {"status":"ok"}

    @public_router.get("/health", response_model=HealthOut)
    def public_health() -> dict[str, str]: return {"status":"ok"}

    static_dir = Path(__file__).resolve().parents[2] / "apps" / "web" / "static"
    flutter_dir = Path(__file__).resolve().parents[2] / "apps" / "user_app" / "build" / "web"

    @api.get("/", include_in_schema=False)
    def web_root():
        return RedirectResponse("/app")

    @api.get("/app", include_in_schema=False)
    def flutter_app_root():
        return FileResponse(
            flutter_dir / "index.html",
            headers=_flutter_asset_headers("index.html"),
        )

    @api.get("/app/admin", include_in_schema=False)
    @api.get("/app/admin/", include_in_schema=False)
    def flutter_admin_root():
        return FileResponse(
            flutter_dir / "admin-index.html",
            headers=_flutter_asset_headers("admin-index.html"),
        )

    @api.get("/app/{path:path}", include_in_schema=False)
    def flutter_app(path: str):
        relative = Path(path)
        # Reject Windows UNC/drive paths before resolve can touch a remote share.
        if relative.anchor or ".." in relative.parts:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        candidate = (flutter_dir / relative).resolve()
        if not candidate.is_relative_to(flutter_dir.resolve()):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        if candidate.is_file():
            return FileResponse(candidate, headers=_flutter_asset_headers(path))
        shell = "admin-index.html" if path.startswith("admin/") else "index.html"
        return FileResponse(
            flutter_dir / shell,
            headers=_flutter_asset_headers(shell),
        )

    @api.get("/admin", include_in_schema=False)
    @api.get("/admin/stocks", include_in_schema=False)
    def admin_page():
        return FileResponse(static_dir / "admin.html")

    @api.get("/assets/admin.css", include_in_schema=False)
    def admin_css(): return FileResponse(static_dir / "admin.css")

    @api.get("/assets/admin.js", include_in_schema=False)
    def admin_js(): return FileResponse(static_dir / "admin.js")

    @api.get("/private-journal-acceptance.html", include_in_schema=False)
    def private_journal_acceptance():
        return FileResponse(static_dir / "private-journal-acceptance.html")

    @api.get("/usefulness-feedback-acceptance.html", include_in_schema=False)
    def usefulness_feedback_acceptance():
        return FileResponse(static_dir / "usefulness-feedback-acceptance.html")

    @public_router.get("/reports/{scope_type}/{scope_id}", response_model=PublicReportOut | PublicWaitingOut)
    def public_report(scope_type: str, scope_id: str, analysis_as_of: str = Query(default="", max_length=10)):
        try:
            return jsonable_encoder(public.report(scope_type, scope_id, analysis_as_of=analysis_as_of))
        except PublicReportWaiting:
            return {"analysis_as_of": analysis_as_of, "scope_type": "symbol", "scope_id": scope_id.upper(),
                    "data_status": "waiting", "data": {}}

    def public_report_list(scope_type: str, scope_id: str, analysis_as_of: str = "") -> dict[str, Any]:
        return {"items": [jsonable_encoder(public.report(scope_type, scope_id, analysis_as_of=analysis_as_of))]}

    @public_router.get("/daily-brief", response_model=PublicReportListOut)
    def daily_brief(scope_id: str = Query("market", max_length=80), analysis_as_of: str = Query("", max_length=10)):
        return public_report_list("market", scope_id, analysis_as_of)

    market_home_lock = Lock()
    market_quote_schedule_lock = Lock()
    market_quote_next_at = 0.0

    def refresh_index_after_response() -> None:
        # Page demand only, not a new scheduler. Shared PG quote lease still
        # serializes provider requests across Cloud Run instances.
        try:
            resolve_prices({"TAIEX": {"market": "TWSE_INDEX", "enabled": True}})
        except Exception as error:
            LOGGER.warning("post-response index quote refresh unavailable: %s",
                           type(error).__name__)

    @lru_cache(maxsize=1)
    def market_home_snapshot(minute: int):
        result = query_core.market_home()
        prices, refresh, current, phase, authorized = resolve_prices({
            "TAIEX": {"market": "TWSE_INDEX", "enabled": True},
        }, cache_only=True)
        quote = prices.get("TAIEX")
        section = (result.get("sections") or {}).get("taiex")
        if quote and isinstance(section, dict):
            quote_date = str(quote.get("price_date") or "")
            eod_date = str(section.get("as_of") or "")
            if quote_date and (not eod_date or quote_date > eod_date):
                section.update({
                    "status": "available" if quote.get("state") == "intraday" else "partial",
                    "as_of": quote_date,
                    "freshness_days": 0,
                    "row_count": 1,
                    "coverage": {"requested_symbols": 1, "received_symbols": 1},
                    "provenance": {"source": quote.get("source"), "route_version": ROUTE_VERSION},
                    # MIS quote is a distinct, non-final observation. Preserve
                    # official Core close-history; never splice MIS into EOD line.
                    "data": {**(section.get("data") or {}),
                             "benchmark_id": "TAIEX", "close": quote.get("price"),
                             # Exchange-provided previous close, tick timestamp
                             # and freshness state travel with this same quote.
                             # The UI must not infer a live change from a
                             # stale official Core close or first minute sample.
                             "quote_previous_close": quote.get("previous_close"),
                             "quote_at": quote.get("quote_at"),
                             "quote_state": quote.get("state"),
                             "quote_source": quote.get("source")},
                    "quote_state": quote.get("state"),
                    "is_final": False,
                })
        if isinstance(section, dict):
            try:
                points_reader = getattr(repository, "market_intraday_points", None)
                if points_reader is not None:
                    section["data"] = {**(section.get("data") or {}),
                                       "intraday_points": points_reader()}
            except Exception as error:
                # Migration 073 can trail API rollout. Keep old EOD chart.
                LOGGER.warning("intraday index points unavailable: %s", type(error).__name__)
        result["latest_price"] = {
            "route_version": ROUTE_VERSION,
            "session": phase,
            "refresh_status": "blocked" if not authorized else refresh.get("status", "idle"),
            "checked_at": current.isoformat(),
        }
        return result

    @public_router.get("/market-home", response_model=MarketHomeOut)
    def market_home(background_tasks: BackgroundTasks):
        nonlocal market_quote_next_at
        with market_home_lock:
            result = jsonable_encoder(market_home_snapshot(int(monotonic()) // 60))
        # Do not hold the public response open during broker / PG singleflight
        # or let many simultaneous readers queue identical background tasks.
        if (os.getenv("JANUS_MIS_QUOTES_ENABLED", "false").lower() == "true"
                and market_phase(datetime.now(TAIPEI)) == "regular"):
            with market_quote_schedule_lock:
                now = monotonic()
                if now >= market_quote_next_at:
                    market_quote_next_at = now + 50
                    background_tasks.add_task(refresh_index_after_response)
        return result

    @public_router.get("/market-index-quote")
    def market_index_quote(force: bool = False):
        # TAIEX-only path: no market-home/Core scan or Owner holdings query.
        # Read back the durable quote in the same request.
        prices, refresh, current, phase, authorized = resolve_prices(
            {"TAIEX": {"market": "TWSE_INDEX", "enabled": True}}, force=force)
        quote = prices.get("TAIEX") or {}
        price = quote.get("price")
        section = None
        if price is not None and quote.get("price_date"):
            section = {
                "status": "available" if quote.get("state") == "intraday" else "partial",
                "as_of": quote["price_date"],
                "quote_state": quote.get("state"),
                "is_final": bool(quote.get("is_final")),
                "provenance": {"source": quote.get("source"), "route_version": ROUTE_VERSION},
                "data": {"benchmark_id": "TAIEX", "close": price,
                         "quote_previous_close": quote.get("previous_close"),
                         "quote_at": quote.get("quote_at"), "quote_state": quote.get("state"),
                         "quote_source": quote.get("source")},
            }
        return JSONResponse(jsonable_encoder({
            "schema_version": "market-index-quote.v1", "symbol": "TAIEX",
            "section": section, "session": phase, "checked_at": current.isoformat(),
            "refresh_status": "blocked" if not authorized else refresh.get("status", "idle"),
        }), headers={"Cache-Control": "no-store, max-age=0"})

    @public_router.get("/market-leverage-flow")
    def market_leverage_flow():
        # Separate from minute quotes and the existing market-home.v1 snapshot.
        # EOD official research series; no Owner data, trading or minute polling.
        from .market_leverage_flow import cached_market_leverage_flow
        return cached_market_leverage_flow()

    @public_router.get("/sector-rotation", response_model=PublicReportListOut)
    def sector_rotation(scope_id: str = Query(..., min_length=1, max_length=80), analysis_as_of: str = Query("", max_length=10)):
        return public_report_list("industry", scope_id, analysis_as_of)

    @public_router.get("/topics", response_model=PublicReportListOut)
    def topics(scope_id: str = Query("market", max_length=80), analysis_as_of: str = Query("", max_length=10)):
        return public_report_list("market", scope_id, analysis_as_of)

    @public_router.get("/candidates", response_model=PublicReportListOut)
    def candidates(scope_id: str = Query("market", max_length=80), analysis_as_of: str = Query("", max_length=10)):
        return public_report_list("market", scope_id, analysis_as_of)

    @public_router.get("/stock-health/{symbol}", response_model=PublicReportOut | PublicWaitingOut)
    def stock_health(symbol: str, analysis_as_of: str = Query("", max_length=10)):
        try:
            return jsonable_encoder(public.report("symbol", symbol, analysis_as_of=analysis_as_of))
        except PublicReportWaiting:
            return {"analysis_as_of": analysis_as_of, "scope_type": "symbol", "scope_id": symbol.upper(),
                    "data_status": "waiting", "data": {}}

    @public_router.get("/stock-header/{symbol}")
    def stock_header(symbol: str):
        # The public allowlist view is precisely control.stock_master.enabled.
        # Reuse the identity already required for this route instead of
        # initializing the entire PublicMart/Iceberg catalog just to check it.
        normalized = str(symbol).strip().upper()
        if not re.fullmatch(r"[A-Z0-9._-]{1,20}", normalized):
            raise PublicStockNotFound("stock not found")
        identity = repository.stock_identities({normalized}).get(normalized)
        if identity is None:
            symbol = public.require_enabled_symbol(normalized)
        elif identity.get("enabled") is not True:
            raise PublicStockNotFound("stock not found")
        else:
            symbol = normalized
        name, identity_status, _ = stock_identity(identity)
        result = {"symbol": symbol, "stock_name": name, "identity_status": identity_status,
                  "instrument_kind": identity.get("instrument_kind") if identity else None,
                  "close": None, "trade_date": None, "price_status": "missing",
                  "previous_close": None, "change": None, "change_percent": None}
        persisted_rows = []
        try:
            visual_reader = getattr(query_core, "visual_series", None)
            if callable(visual_reader):
                # Serving-only PG read: a missing price projection must not
                # trigger a 60-second Iceberg scan on the public quote header.
                series = visual_reader(symbol, "close", limit=2)
                persisted_rows = [
                    {"trade_date": point.get("date"), "close": point.get("value")}
                    for point in reversed(series.get("points") or [])
                    if isinstance(point, dict) and point.get("value") is not None
                ]
            else:
                # Compatibility for injected CoreQuery fixtures.
                page = query_core.page("ohlcv", symbol, limit=2, offset=0)
                persisted_rows = list(page.rows)
            if persisted_rows:
                row = persisted_rows[0]
                result.update(close=row.get("close"), trade_date=row.get("trade_date"),
                              price_status="persisted" if row.get("close") is not None else "missing")
        except (QueryValidationError, RuntimeError):
            pass
        if identity:
            prices, refresh, current, phase, authorized = resolve_prices({symbol: identity})
            quote = prices.get(symbol)
            if quote:
                result.update(
                    close=quote.get("price"),
                    trade_date=quote.get("price_date"),
                    price_status="stale" if quote.get("state") == "stale" else "available",
                    price_source=quote.get("source"),
                    quote_state=quote.get("state"),
                    quote_at=quote.get("quote_at"),
                    is_final=bool(quote.get("is_final")),
                    route_version=ROUTE_VERSION,
                    refresh_status=("updated" if refresh.get("tpex_updated", 0)
                            else "blocked" if not authorized
                            else refresh.get("status", "idle")),
                    session=phase,
                    checked_at=current.isoformat(),
                )
        if persisted_rows and result.get("close") is not None:
            current_date = str(result.get("trade_date") or "")
            latest_date = str(persisted_rows[0].get("trade_date") or "")
            reference = (
                persisted_rows[1].get("close")
                if current_date and current_date == latest_date and len(persisted_rows) > 1
                else persisted_rows[0].get("close")
            )
            try:
                current_close = Decimal(str(result["close"]))
                previous_close = Decimal(str(reference))
                if current_close.is_finite() and previous_close.is_finite() and previous_close != 0:
                    change = current_close - previous_close
                    result.update(
                        previous_close=str(previous_close),
                        change=str(change),
                        change_percent=str(change / previous_close),
                    )
            except (InvalidOperation, TypeError, ValueError):
                pass
        return jsonable_encoder(result)

    def public_dataset(symbol: str, dataset_id: str, limit: int, offset: int) -> dict[str, Any]:
        symbol = public.require_enabled_symbol(symbol)
        try:
            page = query_core.page(dataset_id, symbol, limit=limit, offset=offset)
        except QueryValidationError:
            return {"data_status": "waiting", "dataset_id": dataset_id, "symbol": symbol.upper(),
                    "rows": [], "limit": limit, "offset": offset}
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail="public data unavailable") from error
        status_name = "available" if page.rows else "waiting"
        return jsonable_encoder({"data_status": status_name, "dataset_id": page.dataset_id,
                                 "symbol": page.symbol, "rows": page.rows,
                                 "limit": page.limit, "offset": page.offset})

    @public_router.get("/stocks/{symbol}/visual-series", response_model=PublicVisualSeriesOut)
    def stock_visual_series(symbol: str,
                            metric: str = Query(..., pattern="^(close|pe|pb|yield|foreign|investment_trust|dealer|revenue|eps|margin_balance|margin_short_balance|sbl_short_balance|day_trade_shares)$"),
                            limit: int = Query(120, ge=2, le=200)):
        symbol = public.require_enabled_symbol(symbol)
        # Only a published serving projection is eligible; no request-time Core scan.
        series = getattr(query_core, "visual_series", None)
        if series is None:
            return {"schema_version": "visual-series.v1", "symbol": symbol,
                    "metric": metric, "unit": "TWD" if metric == "close" else
                    "percent" if metric == "yield" else "times",
                    "data_status": "unavailable", "points": [], "usable_points": 0,
                    "requested_rows": limit, "data_as_of": None, "source_ids": [],
                    "missing_reason": "serving_unavailable",
                    "calculation_version": "published-raw-v1"}
        return jsonable_encoder(series(symbol, metric, limit=limit))

    @public_router.get("/stocks/{symbol}/detail-v2")
    def stock_detail_v2(symbol: str):
        symbol = public.require_enabled_symbol(symbol)
        getter = getattr(query_core, "stock_detail_v2", None)
        if getter is None:
            return {
                "schema_version": "stock-detail-v2.v1",
                "symbol": symbol,
                "data_status": "unavailable",
                "company_profile": None,
                "peer_pe": None,
                "attributes_v1": None,
                "bull_bear_v1": None,
                "tdcc_chips_v1": None,
                "investor_conferences_v1": None,
                "financial_ratios_v1": None,
            }
        try:
            return jsonable_encoder(getter(symbol))
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail="public data unavailable") from error

    @public_router.get("/stocks/{symbol}/price-series")
    def stock_price_series(symbol: str,
                           period: str = Query("day", pattern="^(day|week|month)$"),
                           limit: int = Query(120, ge=2, le=300)):
        symbol = public.require_enabled_symbol(symbol)
        # Published serving projection only; aggregation happens in memory.
        series = getattr(query_core, "price_series", None)
        if series is None:
            return {"schema_version": "price-series.v1", "symbol": symbol, "period": period,
                    "data_status": "unavailable", "bars": [], "data_as_of": None,
                    "source_ids": [], "missing_reason": "serving_unavailable", "adjusted": False,
                    "ma_windows": [5, 20, 60, 240], "calculation_version": "raw-ohlcv-aggregate-v1"}
        try:
            return jsonable_encoder(series(symbol, period, limit=limit))
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail="public data unavailable") from error

    @public_router.get("/stocks/{symbol}/overview")
    def stock_overview(symbol: str):
        """Aggregated public stock-detail bootstrap endpoint (header + detail-v2 + daily K + dividends + safety)."""
        from packages.stock_safety_and_dividends import (
            compute_dividend_fill_summary,
            compute_safety_assessment,
        )

        # Validate symbol via existing stock_header logic so 404/422 behavior matches identically.
        header = stock_header(symbol)
        normalized = str(header.get("symbol") or symbol).strip().upper()

        detail_v2: dict[str, Any] = {
            "schema_version": "stock-detail-v2.v1",
            "symbol": normalized,
            "data_status": "unavailable",
            "company_profile": None,
            "peer_pe": None,
            "attributes_v1": None,
            "bull_bear_v1": None,
            "tdcc_chips_v1": None,
            "investor_conferences_v1": None,
            "financial_ratios_v1": None,
        }
        getter = getattr(query_core, "stock_detail_v2", None)
        if callable(getter):
            try:
                loaded_v2 = getter(normalized)
                if isinstance(loaded_v2, dict):
                    detail_v2 = loaded_v2
            except (QueryValidationError, RuntimeError):
                pass

        price_day: dict[str, Any] = {
            "schema_version": "price-series.v1",
            "symbol": normalized,
            "period": "day",
            "data_status": "unavailable",
            "bars": [],
            "data_as_of": None,
            "source_ids": [],
            "missing_reason": "serving_unavailable",
            "adjusted": False,
            "ma_windows": [5, 20, 60, 240],
            "calculation_version": "raw-ohlcv-aggregate-v1",
        }
        price_reader = getattr(query_core, "price_series", None)
        if callable(price_reader):
            try:
                loaded_price = price_reader(normalized, "day", limit=300)
                if isinstance(loaded_price, dict):
                    price_day = loaded_price
            except (QueryValidationError, RuntimeError):
                pass

        raw_dividends: dict[str, Any] = {}
        div_reader = getattr(repository, "stock_dividends", None)
        if callable(div_reader):
            try:
                loaded_div = div_reader(normalized)
                if isinstance(loaded_div, dict):
                    raw_dividends = loaded_div
            except Exception:
                raw_dividends = {}

        div_history = raw_dividends.get("history")
        if not isinstance(div_history, list):
            div_history = []
            for key in ("next_dividend", "previous_dividend"):
                item = raw_dividends.get(key)
                if isinstance(item, dict):
                    div_history.append(item)

        bars = price_day.get("bars") if isinstance(price_day.get("bars"), list) else []
        dividends_v1 = compute_dividend_fill_summary(div_history, bars)
        dividends_v1["next_dividend"] = raw_dividends.get("next_dividend")
        dividends_v1["previous_dividend"] = raw_dividends.get("previous_dividend")

        safety_v1 = compute_safety_assessment(
            company_profile=detail_v2.get("company_profile") if isinstance(detail_v2, dict) else None,
            financial_ratios=detail_v2.get("financial_ratios_v1") if isinstance(detail_v2, dict) else None,
            dividend_summary=dividends_v1,
            latest_close=header.get("close"),
        )

        inst_kind = str(header.get("instrument_kind") or "").strip().upper()
        is_etf = inst_kind in {"ETF", "ETN", "FUND"} or (
            not inst_kind and looks_like_etf_code(normalized)
        )
        etf_profile_v1: dict[str, Any] | None = None
        if is_etf:
            pub_etf = detail_v2.get("etf_profile_v1") if isinstance(detail_v2, dict) and isinstance(detail_v2.get("etf_profile_v1"), dict) else None
            prof = detail_v2.get("company_profile") if isinstance(detail_v2, dict) and isinstance(detail_v2.get("company_profile"), dict) else {}
            pub_strategy = pub_etf.get("strategy") if pub_etf and isinstance(pub_etf.get("strategy"), dict) else {}
            pub_holdings = pub_etf.get("holdings") if pub_etf and isinstance(pub_etf.get("holdings"), dict) else {}
            top_holdings = pub_holdings.get("top_holdings") if isinstance(pub_holdings.get("top_holdings"), list) else []
            pub_ann = pub_etf.get("announcements") if pub_etf and isinstance(pub_etf.get("announcements"), dict) else {}
            ann_items = list(pub_ann.get("items")) if isinstance(pub_ann.get("items"), list) else []
            if not ann_items:
                confs = detail_v2.get("investor_conferences_v1") if isinstance(detail_v2, dict) and isinstance(detail_v2.get("investor_conferences_v1"), dict) else {}
                for ev in (confs.get("events") or [])[-5:]:
                    if isinstance(ev, dict):
                        ann_items.append({
                            "date": str(ev.get("conference_date") or "")[:10],
                            "category": "公告",
                            "title": str(ev.get("subject") or ""),
                            "summary": "",
                        })

            # Infer dividend frequency strictly from observed same-year ex-dividend events.
            year_counts: dict[str, int] = {}
            for row in dividends_v1.get("history") or []:
                ex_d = str(row.get("ex_date") or "")
                if len(ex_d) >= 4:
                    year_counts[ex_d[:4]] = year_counts.get(ex_d[:4], 0) + 1
            inferred_freq = pub_strategy.get("dividend_frequency")
            if not inferred_freq and year_counts:
                max_per_yr = max(year_counts.values())
                if max_per_yr >= 10:
                    inferred_freq = "月配"
                elif max_per_yr >= 3:
                    inferred_freq = "季配"
                elif max_per_yr == 2:
                    inferred_freq = "半年配"

            etf_profile_v1 = {
                "schema_version": "etf-profile.v1",
                "symbol": normalized,
                "name": header.get("stock_name") or normalized,
                "as_of_date": (
                    (pub_etf.get("as_of_date") if pub_etf else None)
                    or pub_holdings.get("as_of_date")
                    or prof.get("as_of_date")
                ),
                "data_status": "available" if pub_etf else "partial",
                "strategy": {
                    "tracking_index": pub_strategy.get("tracking_index"),
                    "issuer": pub_strategy.get("issuer"),
                    "strategy_summary": pub_strategy.get("strategy_summary"),
                    "dividend_frequency": inferred_freq,
                    "listing_date": pub_strategy.get("listing_date") or prof.get("listing_date"),
                    "expense_ratio_pct": pub_strategy.get("expense_ratio_pct"),
                    "status": "available" if pub_strategy else "pending_ingestion",
                },
                "holdings": {
                    "as_of_date": pub_holdings.get("as_of_date"),
                    "total_count": pub_holdings.get("total_count"),
                    "top_holdings": top_holdings,
                    "source": pub_holdings.get("source"),
                    "status": "available" if top_holdings else "pending_ingestion",
                },
                "announcements": {
                    "items": ann_items,
                    "status": "available" if ann_items else "pending_ingestion",
                },
            }

        valuation_v1: dict[str, Any] | None = None
        if not is_etf:
            peer_pe_obj = detail_v2.get("peer_pe") if isinstance(detail_v2, dict) and isinstance(detail_v2.get("peer_pe"), dict) else {}
            pe_ratio_val = peer_pe_obj.get("symbol_pe")
            pe_as_of = peer_pe_obj.get("as_of_date")
            pe_source = "peer_pe_v1" if pe_ratio_val is not None else None
            if pe_ratio_val is None:
                visual_reader = getattr(query_core, "visual_series", None)
                if callable(visual_reader):
                    try:
                        pe_series = visual_reader(normalized, "pe", limit=2)
                        pts = pe_series.get("points") if isinstance(pe_series, dict) else None
                        if isinstance(pts, list):
                            for pt in reversed(pts):
                                if not isinstance(pt, dict) or pt.get("value") is None:
                                    continue
                                try:
                                    v = float(pt["value"])
                                except (TypeError, ValueError):
                                    continue
                                if v > 0:
                                    pe_ratio_val = round(v, 2)
                                    pe_as_of = pt.get("date") or pe_series.get("data_as_of")
                                    pe_source = "valuation_series"
                                    break
                    except (QueryValidationError, RuntimeError):
                        pass
            if pe_ratio_val is not None or pe_as_of is not None:
                valuation_v1 = {
                    "schema_version": "valuation-latest.v1",
                    "pe_ratio": pe_ratio_val,
                    "as_of_date": pe_as_of,
                    "source": pe_source,
                }

        return jsonable_encoder({
            "schema_version": "stock-overview.v1",
            "symbol": normalized,
            "header": header,
            "detail_v2": detail_v2,
            "price_day": price_day,
            "dividends_v1": dividends_v1,
            "safety_v1": safety_v1,
            "valuation_v1": valuation_v1,
            "etf_profile_v1": etf_profile_v1,
        })

    @public_router.get("/history/{symbol}", response_model=PublicDatasetOut)
    def public_history(symbol: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        return public_dataset(symbol, "ohlcv", limit, offset)

    @public_router.get("/kline/{symbol}", response_model=PublicDatasetOut)
    def public_kline(symbol: str, limit: int = Query(200, ge=1, le=200), offset: int = Query(0, ge=0)):
        return public_dataset(symbol, "ohlcv", limit, offset)

    @public_router.get("/events/{symbol}", response_model=PublicDatasetOut)
    def public_events(symbol: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        return public_dataset(symbol, "events", limit, offset)

    def core_summary(symbol: str):
        try:
            return jsonable_encoder(query_core.summary(symbol))
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail="core query unavailable") from error

    def core_page(symbol: str, dataset_id: str, limit: int = Query(50, ge=1, le=200),
                  offset: int = Query(0, ge=0)):
        try:
            page = query_core.page(dataset_id, symbol, limit=limit, offset=offset)
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail="core query unavailable") from error
        return jsonable_encoder({"dataset_id":page.dataset_id,"symbol":page.symbol,"rows":page.rows,
                                 "limit":page.limit,"offset":page.offset})

    admin.add_api_route("/core/{symbol}/summary", core_summary, methods=["GET"], response_model=CoreSummaryOut)
    admin.add_api_route("/core/{symbol}/datasets/{dataset_id}", core_page, methods=["GET"], response_model=CorePageOut)
    legacy_core.add_api_route("/{symbol}/summary", core_summary, methods=["GET"], response_model=CoreSummaryOut,
                              deprecated=True)
    legacy_core.add_api_route("/{symbol}/datasets/{dataset_id}", core_page, methods=["GET"],
                              response_model=CorePageOut, deprecated=True)

    @private.get("/analysis/capability")
    def analysis_capability(current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(analysis_service.capability(current.user_id))

    @private.get("/analysis/{symbol}")
    def analysis_product(symbol: str, execution_id: UUID | None = Query(None),
                         current: AuthenticatedUser = Depends(user)):
        symbol = public.require_enabled_symbol(symbol)
        return jsonable_encoder(analysis_service.baseline(symbol, execution_id))

    @private.get("/analysis/{symbol}/valuation-reference")
    def valuation_reference(symbol: str, current: AuthenticatedUser = Depends(user)):
        # A read-only projection of the same immutable, validated Fact Pack.
        # Never fetch Core/Iceberg or calculate a price during API requests.
        symbol = public.require_enabled_symbol(symbol)
        product = analysis_service.baseline(symbol)
        reference = product.get("valuation_reference")
        if reference is None:
            return {"schema_version": "valuation-reference-card.v1",
                    "symbol": symbol, "as_of": product.get("analysis_as_of"),
                    "status": "missing", "lower": None, "mid": None, "upper": None,
                    "excluded_reasons": ["valuation_reference_not_published"]}
        return jsonable_encoder(reference)

    @private.get("/analysis/{symbol}/model-timeline")
    def model_timeline(symbol: str, current: AuthenticatedUser = Depends(user)):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from packages.model_timeline import build_timeline
        symbol = public.require_enabled_symbol(symbol)
        products = analysis_service.model_history(current.user_id, symbol)
        # Bounded existing serving readers only: no model calls, Core scans or writes.
        prices = query_core.price_series(symbol, 'day', limit=300)
        series = {metric: query_core.visual_series(symbol, metric, limit=200)
                  for metric in ('revenue', 'pe', 'pb')}
        return jsonable_encoder(build_timeline(products, prices, **series,
            today=datetime.now(ZoneInfo('Asia/Taipei')).date().isoformat()))

    @private.get("/analysis/{symbol}/reports")
    def stock_report_history(symbol: str, limit: int = Query(10, ge=1, le=20),
                             current: AuthenticatedUser = Depends(user)):
        symbol = public.require_enabled_symbol(symbol)
        return jsonable_encoder(analysis_service.stock_report_history(current.user_id, symbol, limit))

    @private.get("/analysis/{symbol}/ceo")
    def ceo_history(symbol: str, limit: int = Query(10, ge=1, le=20),
                    current: AuthenticatedUser = Depends(user)):
        symbol = public.require_enabled_symbol(symbol)
        return jsonable_encoder({"items": analysis_service.history(current.user_id, symbol, limit),
                                 "capability": analysis_service.capability(current.user_id)})

    @private.get('/analysis/{symbol}/changes')
    def stock_changes(symbol: str, session: str = Query('postmarket', pattern='^(premarket|postmarket)$'),
                      current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(analysis_service.changes(public.require_enabled_symbol(symbol), session))

    @private.post('/analysis/{symbol}/insight-v2/refresh', status_code=202)
    def stock_insight_v2_refresh(symbol: str, current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(analysis_service.refresh_insight_v2(
            current.user_id, public.require_enabled_symbol(symbol)))

    from packages.ai_assistant_service import (
        AssistantReplyCache,
        DailyUserQuota,
        QuotaExceededError,
        ask_stock_assistant,
        stream_assistant_sse,
    )
    assistant_cache = AssistantReplyCache()
    assistant_quota = DailyUserQuota()

    @private.post("/ai-assistant/ask")
    def ai_assistant_ask(
        value: AiAssistantAskIn,
        current: AuthenticatedUser = Depends(user),
    ):
        overview = stock_overview(value.symbol)
        try:
            result = ask_stock_assistant(
                user_id=str(current.user_id),
                overview=overview,
                skill=value.skill,
                question=value.question,
                cache=assistant_cache,
                quota=assistant_quota,
            )
        except QuotaExceededError as error:
            raise HTTPException(status_code=429, detail=str(error)) from error
        if value.stream:
            return StreamingResponse(
                stream_assistant_sse(result),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        return jsonable_encoder(result)

    @private.get('/today-changes')
    def today_changes(session: str = Query('postmarket', pattern='^(premarket|postmarket)$'),
                      current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(analysis_service.today_changes(current.user_id, session))

    @private.post("/analysis/{symbol}/ceo", status_code=202)
    def ceo_request(symbol: str, value: CEORequestIn,
                    current: AuthenticatedUser = Depends(user),
                    idempotency_key: str = Header(..., min_length=1, max_length=128)):
        symbol = public.require_enabled_symbol(symbol)
        return jsonable_encoder(analysis_service.enqueue(current.user_id, symbol, value.profile_id, idempotency_key))

    @private.get("/ceo-requests/{request_id}")
    def ceo_status(request_id: UUID, current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(analysis_service.request_status(current.user_id, request_id))

    @private.post("/ceo-requests/{request_id}/cancel")
    def ceo_cancel(request_id: UUID, current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(analysis_service.cancel(current.user_id, request_id))

    @private.post('/ceo-requests/{request_id}/reconcile')
    def ceo_reconcile(request_id: UUID, current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(analysis_service.reconcile(current.user_id, request_id))

    @private.get("/profile")
    def profile(current: AuthenticatedUser = Depends(user)) -> dict[str, Any]:
        return {"user_id":current.user_id,"email":current.email}

    @private.get("/investment-profile", response_model=InvestmentProfileOut)
    def investment_profile(current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(repository.investment_profile(current.user_id))

    @private.get("/cash-position")
    def cash_position(current: AuthenticatedUser = Depends(user)):
        """Cash derives from a user-entered ledger checkpoint; never from market prices."""
        row = repository.cash_position(current.user_id)
        return jsonable_encoder({**row, "cash_balance":
            str(row["cash_balance"]) if row["cash_balance"] is not None else None})

    @private.put("/cash-position")
    def save_cash_position(value: CashPositionIn, background_tasks: BackgroundTasks,
                           current: AuthenticatedUser = Depends(user),
                           idempotency_key: str = Depends(key)):
        row = repository.set_cash_position(current.user_id, value, idempotency_key)
        background_tasks.add_task(recalculate_private_mart_safely, current.user_id)
        return jsonable_encoder({**row, "cash_balance":
            str(row["cash_balance"]) if row["cash_balance"] is not None else None})

    @private.get("/broker-profile")
    def broker_profile(current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(repository.broker_profile(current.user_id))

    @private.put("/broker-profile")
    def save_broker_profile(value: BrokerProfileIn, background_tasks: BackgroundTasks,
                            current: AuthenticatedUser = Depends(user),
                            idempotency_key: str = Depends(key)):
        result = repository.save_broker_profile(current.user_id,value,idempotency_key)
        background_tasks.add_task(recalculate_private_mart_safely, current.user_id)
        return jsonable_encoder(result)

    @private.put("/investment-profile", response_model=InvestmentProfileOut)
    def update_investment_profile(value: InvestmentProfileIn, background_tasks: BackgroundTasks,
                                  current: AuthenticatedUser = Depends(user),
                                  idempotency_key: str = Depends(key)):
        result=repository.save_investment_profile(current.user_id,value,idempotency_key)
        store.upsert("investment_profile_revisions",[{"user_id":current.user_id,**result}])
        background_tasks.add_task(recalculate_private_mart_safely, current.user_id)
        return jsonable_encoder(result)

    @private.get("/ai-sources")
    def ai_sources(_current: AuthenticatedUser = Depends(user)):
        return {"items":contexts.sources()}

    @private.post("/journal/preview")
    def preview_ledger(value: LedgerEventIn, current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(repository.preview_ledger(current.user_id, value))

    @private.post("/journal/events", status_code=201)
    def add_ledger(value: LedgerEventIn, background_tasks: BackgroundTasks,
                   current: AuthenticatedUser = Depends(user), idempotency_key: str = Depends(key)):
        result = repository.add_ledger(current.user_id,value,idempotency_key)
        background_tasks.add_task(supplement_stocks_safely)
        background_tasks.add_task(recalculate_private_mart_safely,current.user_id)
        return jsonable_encoder(result)

    @private.post("/journal/events/{event_id}/corrections", status_code=201)
    def correct_ledger(event_id: UUID,value:CorrectionIn,background_tasks:BackgroundTasks,
                       current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        result=repository.correct_ledger(current.user_id,event_id,value.expected_version,value.replacement,idempotency_key)
        background_tasks.add_task(supplement_stocks_safely)
        background_tasks.add_task(recalculate_private_mart_safely,current.user_id)
        return jsonable_encoder(result)

    @private.post("/journal/events/{event_id}/reversals", status_code=201)
    def reverse_ledger(event_id:UUID,value:LedgerReversalIn,background_tasks:BackgroundTasks,
                       current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        """Append a reversal-only event; the original ledger row remains immutable for audit."""
        result=repository.reverse_ledger(current.user_id,event_id,value.expected_version,idempotency_key)
        background_tasks.add_task(supplement_stocks_safely)
        background_tasks.add_task(recalculate_private_mart_safely,current.user_id)
        return jsonable_encoder(result)

    @private.get("/dividends/pending")
    def pending_dividends(
        status_filter: str = Query("PENDING", alias="status", pattern="^(PENDING|CONFIRMED|DISMISSED|ALREADY_RECORDED|STALE)$"),
        symbol: str | None = Query(None, pattern=r"^[0-9A-Z.-]{1,16}$"),
        current: AuthenticatedUser = Depends(user),
    ):
        return jsonable_encoder(
            repository.list_pending_dividends(current.user_id, status=status_filter, symbol=symbol)
        )

    @private.post("/dividends/scan")
    def scan_dividends(
        value: DividendScanIn = Body(default_factory=DividendScanIn),
        current: AuthenticatedUser = Depends(user),
    ):
        return jsonable_encoder(
            repository.scan_dividends(current.user_id, from_date=value.from_date, symbols=value.symbols)
        )

    @private.patch("/dividends/pending/{draft_id}")
    def patch_pending_dividend(
        draft_id: UUID,
        value: DividendDraftPatchIn,
        current: AuthenticatedUser = Depends(user),
    ):
        return jsonable_encoder(repository.patch_pending_dividend(current.user_id, draft_id, value))

    @private.post("/dividends/pending/confirm")
    def confirm_pending_dividends(
        value: DividendConfirmIn,
        background_tasks: BackgroundTasks,
        current: AuthenticatedUser = Depends(user),
    ):
        result = repository.confirm_pending_dividends(
            current.user_id,
            value.draft_ids,
            value.expected_ledger_version,
            trade_date_override=value.trade_date_override,
        )
        background_tasks.add_task(supplement_stocks_safely)
        background_tasks.add_task(recalculate_private_mart_safely, current.user_id)
        return jsonable_encoder(result)

    @private.post("/dividends/pending/dismiss")
    def dismiss_pending_dividends(
        value: DividendDismissIn,
        current: AuthenticatedUser = Depends(user),
    ):
        return jsonable_encoder(
            repository.dismiss_pending_dividends(current.user_id, value.draft_ids, reason=value.reason)
        )

    @private.post("/journal/recalculate")
    def recalculate_ledger(current: AuthenticatedUser = Depends(user)):
        """Recompute yearly realized PnL inline, without a Cloud Run Job."""
        year = datetime.now(TAIPEI).year
        try:
            rows, version = read_annual_pnl(repository, current.user_id, year)
        except FastPnlTooLarge as error:
            raise HTTPException(status_code=409, detail="交易筆數超出即時計算範圍，請使用完整報表重建") from error
        except FastPnlVersionMoved as error:
            raise HTTPException(status_code=409, detail="交易紀錄更新中，請重新整理後重試") from error
        return jsonable_encoder({
            "status": "SUCCEEDED", "mode": "inline", "year": year,
            "ledger_version": version, "items": rows, "already_active": False,
        })

    @private.get("/journal/recalculation-status")
    def recalculation_status(current: AuthenticatedUser = Depends(user)):
        value = repository.recalculation_status(current.user_id)
        if not value:
            return {"status": "IDLE", "can_retry": True}
        return jsonable_encoder({
            "request_id": value["request_id"],
            "requested_ledger_version": value["requested_ledger_version"],
            "status": value["status"],
            "trigger_source": value["trigger_source"],
            "error_code": value.get("error_code"),
            "message": value.get("safe_message"),
            "requested_at": value.get("requested_at"),
            "started_at": value.get("started_at"),
            "finished_at": value.get("finished_at"),
            "can_retry": value["status"] in {"SUCCEEDED","FAILED","CANCELLED"},
        })

    @private.get("/journal/history")
    def history(symbol: str|None=None,year:int|None=Query(None,ge=1900,le=9999),current:AuthenticatedUser=Depends(user)):
        rows=repository.ledger_history(current.user_id,symbol,year)
        symbols={str(row.get("symbol")) for row in rows if row.get("symbol")}
        identities=repository.stock_identities(symbols) if symbols else {}
        enriched=[]
        for row in rows:
            identity=identities.get(str(row.get("symbol")))
            stock_name,identity_status,identity_missing_reason=stock_identity(identity)
            enriched.append({**row,"stock_name":stock_name,"identity_status":identity_status,
                "identity_missing_reason":identity_missing_reason,
                "net_cash_flow":ledger_net_cash_flow(row)})
        return jsonable_encoder(enriched)

    @private.get("/journal/positions")
    def positions(current:AuthenticatedUser=Depends(user)):
        operational = None
        try:
            reader = getattr(repository, "positions", None)
            operational = reader(current.user_id) if reader is not None else None
        except Exception as error:
            LOGGER.warning("operational positions unavailable; falling back to Private Mart: %s", type(error).__name__)
            operational = None

        if operational is None:
            summaries=store.mart("mart_user_portfolio_summary",current.user_id)
            if not summaries: return []
            anchors={(str(row.get("valuation_date")),int(row.get("ledger_version",0))) for row in summaries}
            if len(anchors)!=1: return []
            valuation_date,ledger_version=next(iter(anchors))
            snapshot={"valuation_date":valuation_date,"ledger_version":ledger_version}
            rows=store.mart("mart_user_positions",current.user_id,**snapshot)
            missing_names={str(row.get("symbol")) for row in rows
                           if row.get("symbol") and not str(row.get("stock_name") or "").strip()}
            identities=repository.stock_identities(missing_names) if missing_names else {}
            unrealized={(row.get("symbol"),row.get("currency")):row for row in
                        store.mart("mart_user_unrealized_pnl",current.user_id,**snapshot)}
            result=[]
            for row in rows:
                detail=unrealized.get((row.get("symbol"),row.get("currency")),{})
                identity=identities.get(str(row.get("symbol")))
                fallback_name,fallback_status,fallback_reason=stock_identity(identity)
                stock_name=str(row.get("stock_name") or fallback_name or "").strip() or None
                identity_status=(fallback_status if identity else row.get("identity_status") or fallback_status)
                result.append({**row,"unrealized_pnl":detail.get("unrealized_pnl"),
                    "unrealized_return":detail.get("unrealized_return"),
                    "stock_name":stock_name,"identity_status":identity_status,
                    "identity_missing_reason":fallback_reason if identity else row.get("identity_missing_reason") or fallback_reason,
                    "price_status":row.get("price_status") or detail.get("price_status","missing"),
                    "price_date":row.get("price_date") or detail.get("price_date"),
                    "missing_reason":row.get("missing_reason") or detail.get("missing_reason")})
            return jsonable_encoder(result)

        if not operational:
            return []
        latest_version=max(int(row.get("ledger_version",0)) for row in operational)
        identities=repository.stock_identities({str(row["symbol"]) for row in operational})
        canonical_positions={}
        canonical_unrealized={}
        summaries=store.mart("mart_user_portfolio_summary",current.user_id)
        anchors={(str(row.get("valuation_date")),int(row.get("ledger_version",0))) for row in summaries}
        if len(anchors)==1:
            valuation_date,canonical_version=next(iter(anchors))
            if canonical_version==latest_version:
                snapshot={"valuation_date":valuation_date,"ledger_version":canonical_version}
                canonical_positions={(row.get("symbol"),row.get("currency")):row for row in
                                     store.mart("mart_user_positions",current.user_id,**snapshot)}
                canonical_unrealized={(row.get("symbol"),row.get("currency")):row for row in
                                      store.mart("mart_user_unrealized_pnl",current.user_id,**snapshot)}
        result=[]
        for row in operational:
            key_=(row.get("symbol"),row.get("currency"))
            priced=canonical_positions.get(key_,{})
            detail=canonical_unrealized.get(key_,{})
            identity=identities.get(str(row.get("symbol")))
            stock_name,identity_status,identity_missing_reason=stock_identity(identity)
            has_canonical=bool(priced)
            result.append({**row,
                "stock_name":stock_name,"identity_status":identity_status,
                "identity_missing_reason":identity_missing_reason,
                "valuation_date":priced.get("valuation_date"),
                "market_price":priced.get("market_price"),"market_value":priced.get("market_value"),
                "unrealized_pnl":detail.get("unrealized_pnl"),
                "unrealized_return":detail.get("unrealized_return"),
                "price_status":priced.get("price_status") or detail.get("price_status") or "pending",
                "price_date":priced.get("price_date") or detail.get("price_date"),
                "missing_reason":priced.get("missing_reason") or detail.get("missing_reason") or
                                 (None if has_canonical else "private_mart_pending")})
        return jsonable_encoder(result)

    def resolved_portfolio_quotes(current: AuthenticatedUser, *, force: bool = False,
                                  persisted_only: bool = False):
        rows = repository.positions(current.user_id)
        latest_version = repository.latest_ledger_version(current.user_id) if rows else 0
        if rows and any(int(row.get("ledger_version", 0)) != latest_version for row in rows):
            raise HTTPException(status_code=409, detail="交易已儲存，等待投資組合批次更新")
        identities = repository.stock_identities({str(row["symbol"]) for row in rows}) if rows else {}
        industries: dict[str, dict[str, Any]] = {}
        if rows:
            held_symbols = sorted({str(row["symbol"]).upper() for row in rows})
            pub_ind_reader = getattr(query_core, "stock_industries", None)
            if callable(pub_ind_reader):
                try:
                    loaded_ind = pub_ind_reader(held_symbols)
                    if isinstance(loaded_ind, dict):
                        industries = loaded_ind
                except Exception as error:
                    LOGGER.warning("publication stock_industries lookup failed: %s", type(error).__name__)
            if not industries:
                repo_ind_reader = getattr(repository, "stock_industries", None)
                if callable(repo_ind_reader):
                    try:
                        loaded_ind = repo_ind_reader(set(held_symbols))
                        if isinstance(loaded_ind, dict):
                            industries = loaded_ind
                    except Exception:
                        industries = {}

        def _classify_sector(instrument_kind: str, industry_code: str | None, industry_name: str | None) -> str:
            kind = str(instrument_kind or "").strip().upper()
            if "ETF" in kind or kind in {"ETN", "FUND"}:
                return "ETF"
            code = str(industry_code or "").strip().zfill(2) if industry_code else ""
            name = str(industry_name or "").strip()
            if code == "17" or "金融" in name or "保險" in name:
                return "金融業"
            if code in {"13", "24", "25", "26", "27", "28", "29", "30", "31", "34", "36"} or any(
                k in name for k in ("半導體", "電子", "電腦", "光電", "通信", "網路", "資訊", "雲端", "軟體")
            ):
                return "科技業"
            if code in {"07", "22"} or "生技" in name or "醫療" in name:
                return "生技醫療"
            if code in {"01", "02", "03", "04", "05", "06", "08", "09", "10", "11", "12", "14", "15", "16", "18", "21", "23", "33", "35", "37", "38"} or any(
                k in name for k in ("水泥", "食品", "塑膠", "紡織", "電機", "電器", "玻璃", "造紙", "鋼鐵", "橡膠", "汽車", "建材", "營造", "航運", "觀光", "貿易", "百貨", "化學", "油電", "燃氣", "綠能", "環保", "運動", "居家", "農業")
            ):
                return "傳產／工業"
            return "其他"

        # Strictly owner-scoped: unresolved ledger-held securities still receive
        # a read-model lookup, without admitting them to research stock_master.
        # B-suffix is only a TPEx *candidate*. The source must confirm a match.
        for holding in rows:
            symbol = str(holding["symbol"]).upper()
            if symbol not in identities:
                identities[symbol] = {
                    "symbol": symbol, "name": None, "enabled": True,
                    "market": ("TPEX_UNVERIFIED" if symbol.endswith("B") and
                               symbol[:-1].isdigit() else "UNKNOWN"),
                }
        enriched_rows = []
        for row in rows:
            sym = str(row["symbol"]).upper()
            inst_kind = (
                identities.get(str(row["symbol"]), {}).get("instrument_kind")
                or ("ETF" if looks_like_etf_code(str(row["symbol"])) else "EQUITY")
            )
            ind = industries.get(sym) or {}
            ind_code = ind.get("industry_code")
            ind_name = ind.get("industry_name")
            enriched_rows.append({
                **row,
                "stock_name": stock_identity(identities.get(str(row["symbol"])))[0],
                # UI-only classification: verified identity wins; code-shaped ETF
                # fallback does not register it in the canonical research universe.
                "instrument_kind": inst_kind,
                "industry_code": ind_code,
                "industry_name": ind_name,
                "sector_group": _classify_sector(inst_kind, ind_code, ind_name),
            })
        rows = enriched_rows
        try:
            if persisted_only:
                current_time, phase = quote_session()
                authorized = os.getenv("JANUS_MIS_QUOTES_ENABLED", "false").lower() == "true"
                prices = quote_router.read(identities, now=current_time)
                refresh = {"status": "cache_only", "requested": 0, "updated": 0}
            else:
                prices, refresh, current_time, phase, authorized = resolve_prices(identities, force=force)
        except Exception as error:
            LOGGER.warning("latest price resolver unavailable: %s", type(error).__name__)
            raise HTTPException(status_code=503, detail="最後行情讀取暫時無法使用") from error
        # One bounded PostgreSQL query across the owner's eligible holdings;
        # never issue a Core/Iceberg reader request per symbol on page load.
        price_dates = {
            symbol: str(quote.get("price_date") or "")[:10]
            for symbol, quote in prices.items()
            if quote.get("state") in {"intraday", "closing_pending_eod", "eod_final", "stale"}
            and quote.get("source") in {"twse_mis", "shioaji", "core_ohlcv", "tpex_openapi_eod"}
            and str(quote.get("price_date") or "")[:10].count("-") == 2
        }
        previous = {}
        if price_dates:
            try:
                reader = getattr(repository, "official_previous_closes", None)
                if reader is not None:
                    previous = reader(price_dates)
            except Exception as error:
                LOGGER.warning("official previous close unavailable: %s", type(error).__name__)
        result = value_holdings(rows, prices, current_time, previous_closes=previous)
        result["market_open"] = phase == "regular"
        result.update(
            ledger_version=latest_version,
            snapshot_kind="persisted_last_success" if persisted_only else "latest_price",
            route_version=ROUTE_VERSION,
            refresh_status="blocked" if not authorized else refresh.get("status", "idle"),
            session=phase,
            fallback="persistent_last_success" if prices else "missing",
        )
        # Operational cash is independent of delayed PnL jobs; the assets
        # number is published only when ALL TWD holdings have eligible prices.
        cash_reader = getattr(repository, "cash_position", None)
        if cash_reader is not None:
            cash = cash_reader(current.user_id)
            balance = cash.get("cash_balance")
            summaries = result.get("items", [])
            stock_value = None
            asset_status = "cash_not_configured" if balance is None else "incomplete_prices"
            if balance is not None:
                if not rows and not summaries:
                    stock_value = Decimal(0)
                elif (len(summaries) == 1 and summaries[0].get("currency") == "TWD"
                      and summaries[0].get("aggregate_status") == "available"
                      and summaries[0].get("market_value") is not None):
                    stock_value = Decimal(str(summaries[0]["market_value"]))
                elif any(item.get("currency") != "TWD" for item in summaries):
                    asset_status = "multi_currency"
            if stock_value is not None:
                asset_status = "available"
            # This is NOT the formal total. It uses each holding's last
            # independently dated/authorized observation and may span days.
            # Never add unrealized PnL a second time to market value.
            reference_value = None
            if balance is not None:
                if not rows and not summaries:
                    reference_value = Decimal(0)
                elif (len(summaries) == 1
                      and summaries[0].get("currency") == "TWD"
                      and summaries[0].get("reference_status") == "available"
                      and summaries[0].get("reference_market_value") is not None):
                    reference_value = Decimal(str(summaries[0]["reference_market_value"]))
            # Incomplete but useful: also expose CASH + verifiably priced
            # REFERENCE HOLDINGS SUBTOTAL with explicit coverage. This is not
            # a claim about total assets when any held symbol is unpriced.
            priced_reference = None
            partial_assets = None
            if (balance is not None and len(summaries) == 1 and
                    summaries[0].get("currency") == "TWD" and
                    int(summaries[0].get("reference_priced_symbol_count") or 0) > 0):
                priced_reference = Decimal(str(summaries[0]["reference_priced_market_value"]))
                partial_assets = balance + priced_reference
            result.update(cash={
                **cash, "cash_balance": str(balance) if balance is not None else None,
            }, total_asset_value=str(balance + stock_value)
               if balance is not None and stock_value is not None else None,
               asset_status=asset_status,
               reference_total_asset_value=str(balance + reference_value)
               if balance is not None and reference_value is not None else None,
               reference_asset_status="available" if balance is not None
               and reference_value is not None else "incomplete",
               reference_partial_asset_value=str(partial_assets)
               if partial_assets is not None and reference_value is None else None,
               reference_partial_asset_status="partial" if partial_assets is not None
               and reference_value is None else "not_applicable",
               asset_currency="TWD")
        return jsonable_encoder(result)

    @private.get("/workspace-snapshots")
    def workspace_snapshots(valuation_date: date,
                            current: AuthenticatedUser = Depends(user)):
        """Owner-only bounded history of the inputs actually used by Private Mart."""
        rows = store.rows("workspace_snapshots", current.user_id, limit=200,
                          filters={"valuation_date": valuation_date.isoformat()})
        return {"items": jsonable_encoder(rows), "valuation_date": valuation_date.isoformat(),
                "limit": 200, "may_be_truncated": len(rows) == 200}

    @private.get("/portfolio/snapshot")
    def portfolio_snapshot(current: AuthenticatedUser = Depends(user)):
        """DB-only, owner-checked first paint. Never calls a market network source."""
        return resolved_portfolio_quotes(current, persisted_only=True)

    @private.get("/portfolio/quotes")
    def portfolio_quotes(current: AuthenticatedUser = Depends(user)):
        return resolved_portfolio_quotes(current)

    @private.post("/market/minute-backfill")
    def request_minute_kbar_backfill(payload: dict[str, Any],
                                   current: AuthenticatedUser = Depends(user)):
        """OAuth-protected on-demand broker history, bounded by PG shared claims.

        Historical 1m closes are separate from sampled live quote observations.
        Never called by minute refresh, and no trading/account actions allowed.
        """
        symbol = str(payload.get("symbol") or "").strip().upper()
        if not re.fullmatch(r"[0-9A-Z]{4,10}|TAIEX", symbol):
            raise HTTPException(status_code=422, detail="invalid backfill symbol")
        clock = datetime.now(TAIPEI)
        trade_day = clock.date()
        if symbol != "TAIEX":
            positions = repository.positions(current.user_id)
            held = any(str(row.get("symbol")) == symbol and
                       row.get("currency") == "TWD" and
                       Decimal(str(row.get("shares") or 0)) > 0 for row in positions)
            watched_reader = getattr(repository, "is_watchlisted_symbol", None)
            watched = (bool(watched_reader(current.user_id, symbol))
                       if not held and callable(watched_reader) else False)
            if not held and not watched:
                raise HTTPException(status_code=404, detail="未持有或未關注此標的")
        if clock.weekday() >= 5 or clock.hour * 60 + clock.minute < 560:
            return {"status": "not_session", "saved": 0, "symbol": symbol,
                    "date": trade_day.isoformat()}
        reserve = getattr(repository, "reserve_session_kbar_backfill", None)
        save = getattr(repository, "save_session_kbars", None)
        fetch = getattr(quotes, "historical_minutes", None)
        if not all(callable(method) for method in (reserve, save, fetch)):
            return {"status": "unavailable", "saved": 0, "symbol": symbol,
                    "date": trade_day.isoformat()}
        if not reserve(symbol, trade_day, clock):
            return {"status": "cached_or_throttled", "saved": 0, "symbol": symbol,
                    "date": trade_day.isoformat()}
        state, rows = "unavailable", []
        try:
            response = fetch(symbol, trade_day.isoformat())
            if isinstance(response, dict) and response.get("source") == "shioaji_kbars":
                state = str(response.get("status") or "unavailable")
                rows = response.get("points") or []
        except Exception as error:
            LOGGER.warning("minute backfill broker unavailable: %s",
                           type(error).__name__)
        saved = save(symbol, trade_day, rows, status=state)
        return {"status": state, "saved": saved, "symbol": symbol,
                "source": "shioaji_kbars", "date": trade_day.isoformat(),
                "bar_semantics": "historical_1m_close_not_realtime"}

    @private.get("/portfolio/order-book")
    def portfolio_order_book(symbol: str = Query(..., pattern=r"^[0-9A-Z]{4,10}$"),
                             current: AuthenticatedUser = Depends(user)):
        """One-shot Owner-only five-level reading; never tied to minute polling."""
        positions = repository.positions(current.user_id)
        if not any(str(row.get("symbol")) == symbol
                   and row.get("currency") == "TWD"
                   and Decimal(str(row.get("shares") or 0)) > 0 for row in positions):
            raise HTTPException(status_code=404, detail="未持有此標的")
        source = getattr(quotes, "order_book", None)
        if not callable(source):
            return {"symbol": symbol, "status": "unavailable",
                    "source": "shioaji_bidask", "unit": "lots", "bid": [], "ask": []}
        identities = repository.stock_identities({symbol})
        market = (identities.get(symbol) or {}).get("market", "")
        try:
            return source(symbol, market=market)
        except Exception as error:
            LOGGER.warning("Owner order-book unavailable: %s", type(error).__name__)
            return {"symbol": symbol, "status": "unavailable",
                    "source": "shioaji_bidask", "unit": "lots", "bid": [], "ask": []}

    def stored_symbol_intraday(symbol: str) -> dict[str, Any]:
        """Shared bounded price-series read. Both routes enforce Owner scope first."""
        today = datetime.now(TAIPEI).date()
        rows = repository.stock_intraday_points(symbol, trade_date=today)
        # Only an official dated prior close can anchor the zero-percent axis.
        prior = {}
        reader = getattr(repository, "official_previous_closes", None)
        if reader is not None:
            try:
                prior = reader({symbol: today.isoformat()}).get(symbol) or {}
            except Exception as error:
                LOGGER.warning("intraday official previous close unavailable: %s",
                               type(error).__name__)
        return {
            "symbol": symbol, "as_of": today.isoformat(), "items": rows,
            "observation_kind": (
                "historical_kbars_and_live_observations"
                if any(row.get("source") == "shioaji_kbars" for row in rows)
                else "page_demanded_minutes"
            ),
            "historical_kbar_count": sum(
                row.get("source") == "shioaji_kbars" for row in rows
            ),
            "sampled_live_count": sum(
                row.get("source") != "shioaji_kbars" for row in rows
            ),
            "is_full_day": False, "count": len(rows),
            "previous_close": prior.get("previous_close"),
            "previous_close_date": prior.get("previous_close_date"),
            "previous_close_source": (
                "official_previous_close" if prior.get("previous_close")
                and prior.get("previous_close_date")
                and str(prior["previous_close_date"]) < today.isoformat()
                else None
            ),
        }

    @private.get("/portfolio/intraday")
    def portfolio_intraday(symbol: str = Query(..., pattern=r"^[0-9A-Z]{4,10}$"),
                           current: AuthenticatedUser = Depends(user)):
        """Held positions only. No upstream quote request on chart reading."""
        owned = repository.positions(current.user_id)
        if not any(str(p.get("symbol")) == symbol and
                   p.get("currency") == "TWD" and
                   Decimal(str(p.get("shares") or 0)) > 0 for p in owned):
            raise HTTPException(status_code=404, detail="未持有此標的")
        return jsonable_encoder(stored_symbol_intraday(symbol))

    @private.get("/watchlist/intraday")
    def watchlist_intraday(symbol: str = Query(..., pattern=r"^[0-9A-Z]{4,10}$"),
                           current: AuthenticatedUser = Depends(user)):
        """Read only the requesting owner's active watchlist symbol observations."""
        watched = getattr(repository, "is_watchlisted_symbol", None)
        if not callable(watched) or not watched(current.user_id, symbol):
            raise HTTPException(status_code=404, detail="未關注此標的")
        return jsonable_encoder(stored_symbol_intraday(symbol))

    @private.get("/stocks/{symbol}/intraday")
    def stock_intraday(symbol: str, current: AuthenticatedUser = Depends(user)):
        """Read persisted minute observations if the owner holds or watches the symbol."""
        normalized = str(symbol).strip().upper()
        if not re.fullmatch(r"[0-9A-Z]{4,10}", normalized):
            raise HTTPException(status_code=422, detail="invalid symbol")
        positions_reader = getattr(repository, "positions", None)
        positions = positions_reader(current.user_id) if callable(positions_reader) else []
        held = any(str(row.get("symbol")) == normalized and
                   row.get("currency") == "TWD" and
                   Decimal(str(row.get("shares") or 0)) > 0 for row in positions)
        watched_reader = getattr(repository, "is_watchlisted_symbol", None)
        watched = bool(watched_reader(current.user_id, normalized)) if not held and callable(watched_reader) else False
        if not held and not watched:
            raise HTTPException(status_code=404, detail="未持有或未關注此標的")
        return jsonable_encoder(stored_symbol_intraday(normalized))

    @private.get("/stocks/{symbol}/context")
    def stock_context(symbol: str, current: AuthenticatedUser = Depends(user)):
        """Owner-scoped watchlist/holding status plus merged official dividend dates."""
        normalized = str(symbol).strip().upper()
        if not re.fullmatch(r"[A-Z0-9._-]{1,20}", normalized):
            raise HTTPException(status_code=422, detail="invalid symbol")
        item_reader = getattr(repository, "watchlist_item", None)
        if callable(item_reader):
            watch_item = item_reader(current.user_id, normalized)
            watched = watch_item is not None
        else:
            watch_item = None
            watched_reader = getattr(repository, "is_watchlisted_symbol", None)
            watched = bool(watched_reader(current.user_id, normalized)) if callable(watched_reader) else False
        positions_reader = getattr(repository, "positions", None)
        positions = positions_reader(current.user_id) if callable(positions_reader) else []
        held = any(str(row.get("symbol")) == normalized and
                   row.get("currency") == "TWD" and
                   Decimal(str(row.get("shares") or 0)) > 0 for row in positions)
        div_reader = getattr(repository, "stock_dividends", None)
        dividends = (div_reader(normalized) if callable(div_reader) else None) or {}
        return jsonable_encoder({
            "symbol": normalized,
            "watched": watched,
            "watchlist_tier": watch_item.get("tier") if watch_item else None,
            "target_price": str(watch_item["target_price"]) if watch_item and watch_item.get("target_price") is not None else None,
            "sync_locked": bool(watch_item.get("sync_locked")) if watch_item else False,
            "watchlist_version": watch_item.get("version") if watch_item else None,
            "held": held,
            "can_view_intraday": bool(held or watched),
            "next_dividend": dividends.get("next_dividend"),
            "previous_dividend": dividends.get("previous_dividend"),
        })

    @private.post("/portfolio/quotes/refresh")
    def refresh_portfolio_quotes(current: AuthenticatedUser = Depends(user)):
        return resolved_portfolio_quotes(current, force=True)

    @private.get("/journal/pnl")
    def pnl(year:int=Query(...,ge=1900,le=9999),current:AuthenticatedUser=Depends(user)):
        # Realized PnL depends only on executed ledger events, not market quotes.
        try:
            rows, _ = read_annual_pnl(repository, current.user_id, year)
        except FastPnlTooLarge as error:
            raise HTTPException(status_code=409, detail="交易筆數超出即時計算範圍，請使用完整報表重建") from error
        except FastPnlVersionMoved as error:
            raise HTTPException(status_code=409, detail="交易紀錄更新中，請重新整理後重試") from error
        return jsonable_encoder(rows)

    def live_ledger_breakdowns(owner_id: UUID, year: int):
        try:
            return read_pnl_breakdowns(repository, owner_id, year)
        except FastPnlTooLarge as error:
            raise HTTPException(status_code=409, detail="交易筆數超出即時計算範圍，請使用完整報表重建") from error
        except FastPnlVersionMoved as error:
            raise HTTPException(status_code=409, detail="交易紀錄更新中，請重新整理後重試") from error

    @private.get("/journal/monthly-summary", response_model=MonthlyLedgerSummaryOut)
    def monthly_ledger_summary(year:int=Query(...,ge=1900,le=9999),current:AuthenticatedUser=Depends(user)):
        views, _ = live_ledger_breakdowns(current.user_id, year)
        return {"items": jsonable_encoder(views["monthly"])}

    @private.get("/journal/symbol-summary")
    def symbol_ledger_summary(year:int=Query(...,ge=1900,le=9999),current:AuthenticatedUser=Depends(user)):
        views, _ = live_ledger_breakdowns(current.user_id, year)
        symbols = {str(row.get("symbol")) for row in views["symbols"] if row.get("symbol")}
        names = repository.stock_identities(symbols) if symbols else {}
        enriched = []
        for row in views["symbols"]:
            name, state, reason = stock_identity(names.get(str(row.get("symbol"))))
            enriched.append({**row, "stock_name": name,
                             "identity_status": state, "identity_missing_reason": reason})
        return {"items": jsonable_encoder(enriched)}

    @private.get("/journal/records")
    def journal_records(year:int=Query(...,ge=1900,le=9999),current:AuthenticatedUser=Depends(user)):
        """One owner-scoped request for all record-tab data, never waits for Mart."""
        before = repository.latest_ledger_version(current.user_id)
        events = repository.ledger_history(current.user_id, None, year)
        views, version = live_ledger_breakdowns(current.user_id, year)
        if version != before:
            raise HTTPException(status_code=409, detail="交易紀錄更新中，請重新整理後重試")
        symbols = {
            str(row["symbol"]) for row in events + views["symbols"] if row.get("symbol")
        }
        identities = repository.stock_identities(symbols) if symbols else {}
        history_rows = []
        for row in events:
            name, state, reason = stock_identity(identities.get(str(row.get("symbol"))))
            history_rows.append({
                **row, "stock_name": name, "identity_status": state,
                "identity_missing_reason": reason, "net_cash_flow": ledger_net_cash_flow(row),
            })
        symbol_rows = []
        for row in views["symbols"]:
            name, state, reason = stock_identity(identities.get(str(row.get("symbol"))))
            symbol_rows.append({
                **row, "stock_name": name, "identity_status": state,
                "identity_missing_reason": reason,
            })
        return jsonable_encoder({
            "history": history_rows, "monthly": views["monthly"],
            "symbols": symbol_rows, "annual": views["annual"],
            "ledger_version": version, "source": "owner_ledger_derived",
            "history_may_be_truncated": len(events) >= 200,
        })

    def portfolio_mart(table: str, current: AuthenticatedUser, **filters: Any) -> dict[str, Any]:
        rows=jsonable_encoder(store.mart(table,current.user_id,**filters))
        if table=="mart_user_exposure":
            for row in rows:
                row["symbols"]=json.loads(row["symbols"]); row["membership_snapshot"]=json.loads(row["membership_snapshot"])
        if table=="mart_user_portfolio_summary":
            for row in rows:
                missing=int(row.get("missing_price_count") or 0); stale=int(row.get("stale_price_count") or 0)
                affected=bool(missing or stale)
                row.setdefault("aggregate_status","withheld" if affected else "available")
                raw=row.get("affected_symbols",[])
                row["affected_symbols"]=json.loads(raw) if isinstance(raw,str) else list(raw or [])
                row.setdefault("affected_symbol_count",len(row["affected_symbols"]))
                row.setdefault("unrealized_return",None)
                if row["aggregate_status"]=="withheld":
                    row["market_value"]=None; row["unrealized_pnl"]=None; row["unrealized_return"]=None
        return {"items":rows}

    @private.get("/portfolio/summary", response_model=PortfolioSummaryOut)
    def portfolio_summary(current: AuthenticatedUser = Depends(user)):
        return portfolio_mart("mart_user_portfolio_summary",current)

    @private.get("/portfolio/exposure", response_model=PortfolioExposureOut)
    def portfolio_exposure(current: AuthenticatedUser = Depends(user)):
        return portfolio_mart("mart_user_exposure",current)

    @private.get("/portfolio/value-history")
    def portfolio_value_history(days: int = Query(365, ge=30, le=1825),
                                current: AuthenticatedUser = Depends(user)):
        """Owner-only chart data from pre-aggregated daily cache; read-only fallback."""
        through = datetime.now(ZoneInfo("Asia/Taipei")).date()
        start = through - timedelta(days=days - 1)
        return jsonable_encoder(load_portfolio_value_history(
            repository, store, current.user_id, start=start, end=through))

    @private.get("/portfolio/performance", response_model=PortfolioPerformanceOut)
    def portfolio_performance(year:int=Query(...,ge=1900,le=9999),current:AuthenticatedUser=Depends(user)):
        return portfolio_mart("mart_user_annual_performance",current,year=year)

    @private.get("/portfolio/stress-tests", response_model=PortfolioStressOut)
    def portfolio_stress_tests(current: AuthenticatedUser = Depends(user)):
        return portfolio_mart("mart_user_stress_tests",current)

    @private.get("/analysis-feedback")
    def analysis_feedback(analysis_execution_id:UUID,scope_type:str=Query(...,pattern="^(market|industry|symbol)$"),
                          scope_id:str=Query(...,min_length=1,max_length=80),
                          current:AuthenticatedUser=Depends(user)):
        return jsonable_encoder(repository.analysis_feedback(
            current.user_id,analysis_execution_id,scope_type,scope_id))

    @private.put("/analysis-feedback")
    def save_analysis_feedback(value:AnalysisFeedbackIn,current:AuthenticatedUser=Depends(user),
                               idempotency_key:str=Depends(key)):
        return jsonable_encoder(repository.save_analysis_feedback(current.user_id,value,idempotency_key))

    @private.post("/notes",status_code=201)
    def add_note(value:NoteIn,current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        repository.require_owned_trade(current.user_id,value.trade_event_id)
        note_id=uuid5(NAMESPACE_URL,f"janus-note:{current.user_id}:{idempotency_key}")
        ref=store.write_note(user_id=current.user_id,note_id=note_id,revision=1,**value.model_dump())
        return jsonable_encoder(repository.add_note(current.user_id,value,idempotency_key,ref,note_id))

    @private.put("/notes/{note_id}")
    def revise_note(note_id:UUID,value:NoteRevisionIn,current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        payload=NoteIn.model_validate(value.model_dump(exclude={"expected_version"}))
        repository.require_owned_trade(current.user_id,payload.trade_event_id)
        ref=store.write_note(user_id=current.user_id,note_id=note_id,revision=value.expected_version+1,**payload.model_dump())
        return jsonable_encoder(repository.revise_note(current.user_id,note_id,value.expected_version,payload,idempotency_key,ref))

    @private.get("/notes")
    def notes(symbol:str|None=None,current:AuthenticatedUser=Depends(user)):
        return jsonable_encoder(store.read_notes(current.user_id,repository.notes(current.user_id,symbol)))

    @private.get("/today-relevant")
    def today_relevant(current: AuthenticatedUser = Depends(user)):
        rows = repository.watchlist(current.user_id)
        today = datetime.now(ZoneInfo("Asia/Taipei")).date()
        return jsonable_encoder(_owner_today_relevant(rows, today))

    def _owner_tradeable_search(query: str, *, for_watchlist: bool = False) -> dict[str, Any]:
        """Shared Owner resolver; verified ETF-only miss path, no ticker guessing."""
        q = query.strip()
        search = repository.search_watchlist_stocks if for_watchlist else repository.search_trade_instruments
        rows = search(q)
        status = "local"
        if looks_like_etf_code(q) and not any(
            str(row.get("symbol", "")).upper() == q.upper() for row in rows
        ):
            try:
                identity = find_official_etf(q)
                if identity is not None:
                    repository.register_verified_etf(identity)
                    rows = search(q)
                    status = "official_imported"
                else:
                    status = "official_not_found"
            except Exception as exc:
                LOGGER.warning("ETF identity resolution unavailable: %s", type(exc).__name__)
                status = "official_unavailable"
        return {"items": rows, "lookup_status": status}

    @private.get("/journal/instruments")
    def trade_instruments(q: str = Query(..., min_length=0, max_length=80),
                          current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(_owner_tradeable_search(q))

    @private.get("/watchlist/search")
    def watchlist_search(q: str = Query(..., min_length=1, max_length=80),
                         current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(_owner_tradeable_search(q, for_watchlist=True))

    def refresh_watchlist_quotes_safely(identities: dict[str, dict[str, Any]]) -> None:
        # A slow exchange provider or quote persistence must never hold up an
        # authenticated owner's already-saved list. Revalidation remains
        # demand-triggered, but runs only after the response is sent.
        try:
            resolve_prices(identities)
        except Exception as error:
            LOGGER.warning("watchlist quote refresh unavailable: %s", type(error).__name__)

    def _build_watchlist_payload(
        current: AuthenticatedUser,
        *,
        force_refresh: bool = False,
        background_tasks: BackgroundTasks | None = None,
    ):
        rows = list(repository.watchlist(current.user_id))
        existing_symbols = {str(row["symbol"]).upper() for row in rows if row.get("symbol")}
        fetch_positions = getattr(repository, "positions", None)
        if callable(fetch_positions):
            try:
                positions_raw = fetch_positions(current.user_id)
            except Exception as error:
                LOGGER.warning("watchlist held positions merge unavailable: %s", type(error).__name__)
                positions_raw = []
            if isinstance(positions_raw, list):
                for pos in positions_raw:
                    if not isinstance(pos, dict):
                        continue
                    try:
                        shares = float(pos.get("shares") or 0)
                    except (TypeError, ValueError):
                        shares = 0.0
                    sym = str(pos.get("symbol") or "").strip().upper()
                    if shares <= 0 or not sym or sym in existing_symbols:
                        continue
                    existing_symbols.add(sym)
                    rows.append({
                        "symbol": sym,
                        "stock_name": pos.get("stock_name") or pos.get("name") or sym,
                        "tier": "HELD",
                        "sort_order": 999999,
                        "held": True,
                        "auto_held": True,
                        "in_market": pos.get("in_market", True),
                        "market_price": pos.get("market_price"),
                        "price_date": pos.get("price_date"),
                        "previous_close": pos.get("previous_close"),
                        "previous_close_date": pos.get("previous_close_date"),
                        "price_status": pos.get("price_status") or (
                            "persisted" if pos.get("market_price") is not None else "missing"
                        ),
                        "pending_note_count": 0,
                        "target_price": None,
                        "sync_locked": False,
                        "currency": pos.get("currency"),
                    })

        identities: dict[str, dict[str, Any]] = {}
        prices: dict[str, dict[str, Any]] = {}
        recent_ohlcv_by_symbol: dict[str, list[dict[str, Any]]] = {}
        if rows:
            symbols = {str(row["symbol"]).upper() for row in rows if row.get("symbol")}
            try:
                identities = repository.stock_identities(symbols)
            except Exception as error:
                LOGGER.warning("watchlist identities unavailable: %s", type(error).__name__)
                identities = {}
            fetch_ohlcv = getattr(repository, "watchlist_recent_ohlcv", None)
            if callable(fetch_ohlcv):
                try:
                    fetched = fetch_ohlcv(symbols, 80)
                    recent_ohlcv_by_symbol = fetched if isinstance(fetched, dict) else {}
                except Exception as error:
                    LOGGER.warning("watchlist recent ohlcv unavailable: %s", type(error).__name__)
                    recent_ohlcv_by_symbol = {}
            if identities:
                if force_refresh:
                    try:
                        resolved_prices, *_ = resolve_prices(identities, force=True)
                        prices = resolved_prices if isinstance(resolved_prices, dict) else {}
                    except Exception as error:
                        LOGGER.warning("watchlist live quote refresh unavailable: %s", type(error).__name__)
                        try:
                            prices = quote_router.read(identities)
                        except Exception:
                            prices = {}
                else:
                    try:
                        prices = quote_router.read(identities)
                    except Exception as error:
                        # The persisted watchlist and its stored EOD columns are still
                        # readable when the optional quote overlay fails.
                        LOGGER.warning("watchlist cached quote overlay unavailable: %s", type(error).__name__)
                        prices = {}
                    if background_tasks is not None:
                        background_tasks.add_task(refresh_watchlist_quotes_safely, identities)

        result = []
        for row in rows:
            sym = str(row["symbol"]).upper()
            bars = recent_ohlcv_by_symbol.get(sym) or []
            identity = identities.get(sym) or identities.get(str(row["symbol"])) or {}
            if row.get("auto_held"):
                if (not row.get("stock_name") or str(row.get("stock_name")) == sym) and identity.get("name"):
                    row = {**row, "stock_name": identity.get("name")}
                if row.get("market_price") is None and bars:
                    last_bar = bars[-1]
                    prev_bar = bars[-2] if len(bars) >= 2 else None
                    row = {
                        **row,
                        "market_price": last_bar.get("close"),
                        "price_date": last_bar.get("trade_date") or last_bar.get("date"),
                        "previous_close": prev_bar.get("close") if prev_bar else row.get("previous_close"),
                        "previous_close_date": (
                            prev_bar.get("trade_date") or prev_bar.get("date")
                            if prev_bar
                            else row.get("previous_close_date")
                        ),
                        "price_status": "persisted" if last_bar.get("close") is not None else "missing",
                    }
            quote = prices.get(sym) or prices.get(str(row["symbol"]))
            movement = _watchlist_price_change(row, quote)
            if quote:
                row = {**row,
                       "market_price": quote.get("price"),
                       "price_date": quote.get("price_date"),
                       "price_status": "stale" if quote.get("state") == "stale" else "available",
                       "price_source": quote.get("source"),
                       "quote_state": quote.get("state"),
                       "quote_at": quote.get("quote_at"),
                       "is_final": bool(quote.get("is_final")),
                       "route_version": ROUTE_VERSION}
            # Supply already-authorized identity and dated official reference
            # metadata for shared visual-limit treatment, not invented quotes.
            signal = _watchlist_signal(movement.get("change_percent"), row.get("price_status"))
            tech_vote = compute_technical_bias_vote(bars)
            result.append({
                **row, **movement, **signal, **tech_vote,
                "instrument_kind": identity.get("instrument_kind"),
                "currency": ("TWD" if str(identity.get("market") or "").upper()
                             in {"TWSE", "TPEX", "OTC", "TPEX_UNVERIFIED"}
                             else row.get("currency")),
                "previous_close_source": (
                    "official_previous_close" if movement.get("previous_close") is not None
                    and movement.get("previous_close_date") else None
                ),
            })
        return jsonable_encoder(result)

    @private.get("/watchlist")
    def watchlist(background_tasks: BackgroundTasks, current:AuthenticatedUser=Depends(user)):
        return _build_watchlist_payload(current, force_refresh=False, background_tasks=background_tasks)

    @private.post("/watchlist/quotes/refresh")
    def refresh_watchlist_quotes(current: AuthenticatedUser = Depends(user)):
        return _build_watchlist_payload(current, force_refresh=True)

    @private.post("/watchlist",status_code=201)
    def follow(value:WatchlistIn,background_tasks:BackgroundTasks,current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        result = repository.follow(current.user_id,value,idempotency_key)
        background_tasks.add_task(supplement_stocks_safely)
        background_tasks.add_task(recalculate_private_mart_safely, current.user_id)
        return jsonable_encoder(result)

    @private.delete("/watchlist/{symbol}",status_code=204)
    def unfollow(symbol:str,background_tasks:BackgroundTasks,current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        repository.unfollow(current.user_id,symbol,idempotency_key)
        background_tasks.add_task(supplement_stocks_safely)
        background_tasks.add_task(recalculate_private_mart_safely, current.user_id)
        return Response(status_code=204)

    @private.put("/watchlist/order")
    def reorder(value:WatchlistOrderIn,background_tasks:BackgroundTasks,
                current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        result=repository.reorder(current.user_id,value.symbols,value.expected_version,idempotency_key)
        background_tasks.add_task(recalculate_private_mart_safely, current.user_id)
        return jsonable_encoder(result)

    def watchlist_sync_owner(request: Request) -> UUID:
        """Accept either scoped OAuth (`janus.watchlist.write`) or Google OIDC ID Token."""
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "authentication required")
        oauth_checked_401 = False
        oauth_unavailable = False
        try:
            claims = oauth_service().verify_access_token(token, MCP_WATCHLIST_WRITE_SCOPE)
            return UUID(str(claims["sub"]))
        except HTTPException as exc:
            if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                oauth_unavailable = True
            else:
                oauth_checked_401 = True
        except ValueError:
            oauth_checked_401 = True
        try:
            return authenticate(request).user_id
        except HTTPException as exc:
            if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                if oauth_checked_401:
                    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credential") from None
                if oauth_unavailable:
                    raise exc
            raise

    @api.post("/api/v1/me/watchlist/sync", tags=["private"], responses={200: {"model": PrivateResponseOut}})
    def sync_watchlist_endpoint(
        value: WatchlistSyncIn,
        background_tasks: BackgroundTasks,
        owner_id: UUID = Depends(watchlist_sync_owner),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", min_length=8, max_length=128),
    ):
        if not value.dry_run and not idempotency_key:
            raise HTTPException(
                status_code=422,
                detail="Idempotency-Key header is required when dry_run is false",
            )
        result = repository.sync_watchlist(owner_id, value, idempotency_key)
        if not value.dry_run and not result.get("replayed") and int(result.get("changed_count") or 0) > 0:
            background_tasks.add_task(supplement_stocks_safely)
            background_tasks.add_task(recalculate_private_mart_safely, owner_id)
        return jsonable_encoder(result)

    @private.get("/export")
    def export(current:AuthenticatedUser=Depends(user)):
        indexes=repository.notes(current.user_id)
        return jsonable_encoder({"journal":repository.ledger_history(current.user_id,None,None),
            "notes":store.read_notes(current.user_id,indexes),"watchlist":repository.watchlist(current.user_id),
            "investment_profile":repository.investment_profile(current.user_id),
            "broker_profile_revisions":repository.broker_profile_history(current.user_id),
            "positions":store.mart("mart_user_positions",current.user_id),
            "portfolio_summary":store.mart("mart_user_portfolio_summary",current.user_id),
            "portfolio_exposure":store.mart("mart_user_exposure",current.user_id),
            "portfolio_performance":store.mart("mart_user_annual_performance",current.user_id),
            "portfolio_stress_tests":store.mart("mart_user_stress_tests",current.user_id),
            "analysis_feedback":repository.analysis_feedback_export(current.user_id),
            "assistant":store.export_assistant(current.user_id)})

    @private.delete("/private-data",status_code=202)
    def delete_private_data(current:AuthenticatedUser=Depends(user),idempotency_key:str=Depends(key)):
        return jsonable_encoder(repository.request_deletion(current.user_id,idempotency_key))

    @private.get("/private-data/{request_id}")
    def deletion_status(request_id: UUID, current: AuthenticatedUser = Depends(user)):
        return jsonable_encoder(repository.deletion_request(current.user_id, request_id))

    @admin.get("/session")
    def admin_session() -> Response:
        # Authenticate via the Admin router dependency before entering the UI.
        # Do not expose Google claims or any Owner-private fields.
        return JSONResponse({"authorized": True}, headers={"Cache-Control": "no-store"})

    def admin_actor(current: AuthenticatedAdmin = Depends(authenticate_admin)) -> str:
        return current.email

    usage = UsageService(repository)

    @private.get('/usage/preference')
    def usage_preference(current: AuthenticatedUser = Depends(user)):
        return usage.preference(current.user_id)

    @private.put('/usage/preference')
    def save_usage_preference(value: UsagePreference, current: AuthenticatedUser = Depends(user)):
        return usage.preference(current.user_id, value.enabled)

    @private.delete('/usage')
    def delete_usage(current: AuthenticatedUser = Depends(user)):
        return usage.delete(current.user_id)

    @private.post('/usage/batches')
    def usage_batch(value: UsageBatch, current: AuthenticatedUser = Depends(user)):
        if any(event.feature_id.startswith('admin_') for event in value.events):
            raise HTTPException(422, 'feature unavailable for this audience')
        return usage.ingest(current.user_id, value)

    @admin.get('/usage/overview')
    def usage_overview(days: int = Query(7), grain: str = Query('day'), actor: str = Depends(admin_actor)):
        if days not in (7,30,90) or grain not in ('day','week','month'):
            raise HTTPException(422, 'days must be 7, 30 or 90')
        return jsonable_encoder(usage.read(actor=actor, days=days, grain=grain))

    def admin_usage_owner(current: AuthenticatedAdmin = Depends(authenticate_admin)):
        return repository.resolve_user(current.google_sub, current.email)

    @admin.get('/usage/self/preference')
    def admin_usage_preference(owner=Depends(admin_usage_owner)):
        return usage.preference(owner)

    @admin.put('/usage/self/preference')
    def admin_usage_save_preference(value: UsagePreference, owner=Depends(admin_usage_owner)):
        return usage.preference(owner, value.enabled)

    @admin.post('/usage/self/batches')
    def admin_usage_batch(value: UsageBatch, owner=Depends(admin_usage_owner)):
        if any(not event.feature_id.startswith('admin_') for event in value.events):
            raise HTTPException(422, 'feature unavailable for this audience')
        return usage.ingest(owner, value)

    @admin.delete('/usage/self')
    def admin_usage_delete(owner=Depends(admin_usage_owner)):
        return usage.delete(owner)

    @admin.get('/usage/users')
    def usage_users(q: str = Query('', max_length=100), actor: str = Depends(admin_actor)):
        return jsonable_encoder(usage.read(actor=actor, query=q))

    @admin.get('/usage/users/{user_id}')
    def usage_user(user_id: UUID, days: int = Query(7), grain: str = Query('day'), actor: str = Depends(admin_actor)):
        if days not in (7,30,90) or grain not in ('day','week','month'):
            raise HTTPException(422, 'days must be 7, 30 or 90')
        return jsonable_encoder(usage.read(actor=actor, days=days, user_id=user_id, grain=grain))

    @admin.get('/usage/users/{user_id}/recent')
    def usage_recent(user_id: UUID, actor: str = Depends(admin_actor)):
        return jsonable_encoder(usage.read(actor=actor, user_id=user_id, recent=True))

    @admin.get("/broker-profile")
    def admin_broker_profile(current: AuthenticatedAdmin = Depends(authenticate_admin)):
        owner = repository.resolve_user(current.google_sub, current.email)
        return jsonable_encoder(repository.broker_profile(owner))

    @admin.put("/broker-profile")
    def admin_save_broker_profile(value: BrokerProfileIn, current: AuthenticatedAdmin = Depends(authenticate_admin),
                                  idempotency_key: str = Depends(key)):
        owner = repository.resolve_user(current.google_sub, current.email)
        return jsonable_encoder(repository.save_broker_profile(owner, value, idempotency_key))

    @admin.get("/analysis")
    def admin_analysis():
        return jsonable_encoder(analysis_service.admin_summary())

    @admin.get('/analysis/compare')
    def admin_analysis_compare(symbol: str = Query(..., pattern=r'^[A-Za-z0-9.-]{1,20}$')):
        return jsonable_encoder(analysis_service.compare(symbol))

    @admin.put("/analysis/capability")
    def admin_analysis_capability(value: CEOCapabilityIn, actor: str = Depends(admin_actor)):
        return jsonable_encoder(analysis_service.save_capability(value, actor))

    @admin.put("/analysis/profiles/{profile_id}")
    def admin_analysis_profile(profile_id: str, value: CEOProfileIn, actor: str = Depends(admin_actor)):
        return jsonable_encoder(analysis_service.save_profile(profile_id, value, actor))

    @admin.get("/stocks")
    def admin_stocks(q: str = Query("", max_length=80), enabled: bool | None = Query(None),
                     limit: int = Query(10, ge=1, le=100), cursor: str | None = Query(None)):
        items = admin_service.stocks(q, enabled=enabled, limit=limit + 1, cursor=cursor)
        page = items[:limit]
        return jsonable_encoder({"items": page, "limit": limit,
                                 "next_cursor": page[-1]["symbol"] if len(items) > limit else None})

    @admin.post("/stocks")
    @admin.put("/stocks")
    def admin_upsert_stock(payload: dict[str, Any] = Body(...)):
        return jsonable_encoder(admin_service.upsert_stock(payload))

    @admin.patch("/stocks/{symbol}/enabled")
    def admin_set_stock_enabled(symbol: str, payload: dict[str, Any] = Body(...)):
        if not isinstance(payload.get("enabled"), bool):
            raise AdminValidationError("enabled must be a boolean")
        admin_service.set_stock_enabled(symbol, payload["enabled"])
        return {"symbol": symbol, "enabled": payload["enabled"]}

    @admin.get("/stocks/{symbol}/references")
    def admin_stock_references(symbol: str):
        return jsonable_encoder(admin_service.stock_references(symbol))

    @admin.delete("/stocks/{symbol}")
    def admin_delete_stock(symbol: str):
        admin_service.delete_stock(symbol)
        return {"symbol": symbol, "deleted": True}

    @admin.get("/stocks/{symbol}/status")
    def admin_stock_status(symbol: str):
        return jsonable_encoder(admin_service.stock_status(symbol))

    @admin.get("/executions")
    def admin_executions(limit: int = Query(10, ge=1, le=50), cursor: str | None = Query(None)):
        items = admin_service.executions(limit=limit + 1, cursor=cursor)
        page = items[:limit]
        next_cursor = f'{page[-1]["requested_at"]},{page[-1]["execution_id"]}' if len(items) > limit else None
        return jsonable_encoder({"items": page, "limit": limit, "next_cursor": next_cursor})

    @admin.get("/executions/{execution_id}")
    def admin_execution_details(execution_id: str):
        return jsonable_encoder(admin_service.execution_details(execution_id))

    @admin.post("/executions/{execution_id}/items/{item_key}/retry", status_code=202)
    def admin_retry_execution_item(execution_id: str, item_key: str):
        return jsonable_encoder(admin_service.retry_execution_item(execution_id, item_key))

    @admin.post("/executions/collection", status_code=202)
    def admin_enqueue_collection(payload: dict[str, Any] = Body(...)):
        config_id = payload.get("config_id")
        if not isinstance(config_id, str) or not config_id.strip():
            raise AdminValidationError("config_id is required")
        symbols = tuple(payload["symbols"]) if isinstance(payload.get("symbols"), list) else None
        return jsonable_encoder(admin_service.enqueue_collection(
            config_id, symbols, request_options=payload.get("options") or {},
        ))

    @admin.post("/executions/analysis", status_code=202)
    def admin_enqueue_analysis(payload: dict[str, Any] = Body(...)):
        config_id = payload.get("config_id")
        if not isinstance(config_id, str) or not config_id.strip():
            raise AdminValidationError("config_id is required")
        symbols = tuple(payload["symbols"]) if isinstance(payload.get("symbols"), list) else None
        return jsonable_encoder(admin_service.enqueue_analysis(config_id, symbols))

    @admin.get("/mart-reports")
    def admin_mart_reports(analysis_as_of: str = Query("", max_length=10), scope_type: str = Query(""),
                           scope_id: str = Query(""), role: str = Query(""), prompt_version: str = Query(""),
                           analysis_outcome: str = Query(""), publication_status: str = Query(""),
                           limit: int = Query(50, ge=1, le=100)):
        return jsonable_encoder({"items": admin_service.mart_reports(
            analysis_as_of=analysis_as_of, scope_type=scope_type, scope_id=scope_id, role=role,
            prompt_version=prompt_version, analysis_outcome=analysis_outcome,
            publication_status=publication_status, limit=limit), "limit": limit})

    @admin.patch("/mart-reports/{execution_id}/{scope_type}/{scope_id}/publication")
    def admin_review_mart_report(execution_id: str, scope_type: str, scope_id: str,
                                 payload: dict[str, Any] = Body(...), actor: str = Depends(admin_actor)):
        return jsonable_encoder(admin_service.review_mart_report(
            execution_id, scope_type, scope_id, payload.get("action", ""), payload.get("reason", ""), actor,
        ))

    @admin.get("/source-health")
    def admin_source_health(limit: int = Query(200, ge=1, le=200), cursor: str | None = Query(None),
                            active_only: bool = False):
        items = admin_service.source_health(limit=limit + 1, cursor=cursor, **({"active_only": True} if active_only else {}))
        page = items[:limit]
        next_cursor = f'{page[-1]["source_id"]},{page[-1]["dataset_id"]}' if len(items) > limit else None
        return jsonable_encoder({"items": page, "limit": limit, "next_cursor": next_cursor})

    @admin.get("/memberships/{coverage_tier}")
    def admin_membership(coverage_tier: str):
        return jsonable_encoder(admin_service.membership_snapshot(coverage_tier))

    @admin.get("/market-universe")
    def admin_market_universe():
        return jsonable_encoder(admin_service.full_market_snapshot())

    @admin.get("/batch-dashboard")
    def admin_batch_dashboard():
        return jsonable_encoder(admin_service.batch_dashboard())

    @admin.post("/batches/{name}/actions")
    def admin_batch_action(name: str, payload: dict[str, Any] = Body(...),
                           actor: str = Depends(admin_actor)):
        if set(payload) - {"action", "expected_version", "occurrence_id"}:
            raise AdminValidationError("unexpected batch action fields")
        return jsonable_encoder(admin_service.batch_action(name, payload.get("action"),
            payload.get("expected_version"), actor=actor, occurrence_id=payload.get("occurrence_id")))

    @admin.get("/batches")
    def admin_batches(days: int = Query(3, ge=1, le=31),
                      until: datetime | None = None, limit: int = Query(100, ge=1, le=100),
                      before_id: str | None = Query(None, max_length=200)):
        return jsonable_encoder(admin_service.batches(days=days, until=until, limit=limit, before_id=before_id))

    @admin.get("/data-governance")
    def admin_data_governance():
        return jsonable_encoder(admin_service.data_governance())

    @admin.post("/gcs-storage/inspect")
    async def admin_gcs_storage_inspect(response: Response):
        """Explicit Admin-only metadata scan, no object reads or deletions."""
        import asyncio
        from packages.admin_api.gcs_inventory import scan_allowlisted_buckets
        response.headers["Cache-Control"] = "no-store"
        try:
            result = await asyncio.wait_for(asyncio.to_thread(scan_allowlisted_buckets), timeout=80)
        except TimeoutError:
            raise HTTPException(status_code=504, detail="GCS metadata scan timed out")
        except Exception as exc:
            LOGGER.warning("admin GCS metadata scan unavailable: %s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="GCS metadata scan unavailable") from None
        return jsonable_encoder(result)

    @admin.get('/operational-summary')
    def operational_summary():
        result = admin_service.operational_summary()
        build = flutter_dir / 'build-id.txt'
        source_sha = build.read_text().strip() if build.is_file() else None
        result['serving_revision'] = os.getenv('K_REVISION') or None
        result['serving_sha'] = source_sha if source_sha and len(source_sha)==40 else None
        result['verified_deployment_status'] = 'unknown'
        result['verified_digest'] = None
        return jsonable_encoder(result)

    @admin.post("/market-universe/swap")
    def admin_swap_market_universe():
        raise HTTPException(status_code=409, detail="全市場名冊依官方來源更新，不再提供前500換股")

    @admin.put("/memberships/{coverage_tier}")
    def admin_save_membership(coverage_tier: str, payload: MembershipEditIn,
                              actor: str = Depends(admin_actor)):
        return jsonable_encoder(admin_service.set_membership(
            coverage_tier, tuple(payload.symbols), effective_from=payload.effective_from,
            reason=payload.reason, owner=actor, expected_version=payload.expected_version,
        ))

    @admin.get("/source-catalog")
    def admin_source_catalog(limit: int = Query(200, ge=1, le=200), cursor: str | None = Query(None)):
        items = admin_service.collection_configs(limit=limit + 1, cursor=cursor)
        page = items[:limit]
        return jsonable_encoder({"items": page, "limit": limit,
                                 "next_cursor": page[-1]["config_id"] if len(items) > limit else None})

    @admin.post("/source-catalog")
    @admin.put("/source-catalog")
    def admin_save_source_catalog(payload: dict[str, Any] = Body(...), actor: str = Depends(admin_actor)):
        return jsonable_encoder(admin_service.save_collection_config(payload, actor=actor))

    @admin.get("/source-reviews/{adapter_id}")
    def admin_source_review(adapter_id: str):
        return jsonable_encoder(admin_service.source_review(adapter_id))

    @admin.post("/source-reviews/{adapter_id}")
    @admin.put("/source-reviews/{adapter_id}")
    def admin_save_source_review(adapter_id: str, payload: dict[str, Any] = Body(...), actor: str = Depends(admin_actor)):
        expected = payload.get("expected_version")
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise AdminValidationError("expected_version is required")
        return jsonable_encoder(admin_service.save_source_review(
            adapter_id, payload.get("value"), actor=actor, expected_version=expected,
        ))

    @admin.get("/private-recalculations")
    def admin_private_recalculations(limit: int = Query(50, ge=1, le=100)):
        rows = repository.admin_recalculations(limit)
        configured = admin_service.setting("private_recalc_workers").get("value") or {"workers": 2}
        workers = int(configured.get("workers", 2)) if isinstance(configured, dict) else 2
        return jsonable_encoder({
            "workers": workers,
            "running": sum(1 for row in rows if row["status"] in {"RUNNING","CANCEL_REQUESTED"}),
            "queued": sum(1 for row in rows if row["status"] == "QUEUED"),
            "items": rows,
        })

    @admin.post("/private-recalculations/{request_id}/cancel")
    def admin_cancel_private_recalculation(
        request_id: UUID,
        payload: dict[str, Any] = Body(default={}),
        actor: str = Depends(admin_actor),
    ):
        message = str(payload.get("reason") or "管理員要求中止")
        return jsonable_encoder(repository.admin_cancel_recalculation(request_id, message, actor))

    @admin.post("/private-recalculations/{request_id}/fail")
    def admin_fail_private_recalculation(
        request_id: UUID,
        payload: dict[str, Any] = Body(...),
        actor: str = Depends(admin_actor),
    ):
        reason = str(payload.get("reason") or "").strip()
        if not reason:
            raise HTTPException(status_code=422, detail="失敗原因不可為空白")
        return jsonable_encoder(repository.admin_fail_recalculation(request_id, reason, actor))

    @admin.get("/settings/{setting_key}")
    def admin_setting(setting_key: str):
        return jsonable_encoder(admin_service.setting(setting_key))

    @admin.get("/data-quality/runbook")
    def admin_data_quality_runbook():
        document = Path(__file__).resolve().parents[2] / "doc" / "runbook-data-supplement.md"
        return {"title": "資料補充操作（例行稽核已退役）", "content": document.read_text(encoding="utf-8")}

    @admin.post("/settings/{setting_key}")
    @admin.put("/settings/{setting_key}")
    def admin_save_setting(setting_key: str, payload: dict[str, Any] = Body(...), actor: str = Depends(admin_actor)):
        expected = payload.get("expected_version")
        if expected is not None and (isinstance(expected, bool) or not isinstance(expected, int) or expected < 0):
            raise AdminValidationError("expected_version must be a non-negative integer")
        return jsonable_encoder(admin_service.save_setting(
            setting_key, payload.get("value"), actor=actor, expected_version=expected,
        ))

    @admin.get("/governance/{governance_key}/history")
    def admin_governance_history(governance_key: str, limit: int = Query(50, ge=1, le=50)):
        return jsonable_encoder({"items": admin_service.governance_history(governance_key, limit=limit), "limit": limit})

    @admin.post("/governance/{governance_key}/diff")
    def admin_governance_diff(governance_key: str, payload: GovernanceDiffIn):
        return jsonable_encoder(admin_service.governance_diff(governance_key, payload.value))

    @admin.get("/governance/{governance_key}")
    def admin_governance(governance_key: str):
        return jsonable_encoder(admin_service.governance(governance_key))

    @admin.put("/governance/{governance_key}")
    def admin_save_governance(governance_key: str, payload: GovernanceEditIn, actor: str = Depends(admin_actor)):
        return jsonable_encoder(admin_service.save_governance(
            governance_key, payload.value, actor=actor, reason=payload.reason,
            status=payload.status, expected_version=payload.expected_version,
        ))

    @admin.get("/audit")
    def admin_audit(limit: int = Query(50, ge=1, le=50)):
        return jsonable_encoder({"items": admin_service.audit(limit=limit)})

    api.include_router(public_router)
    api.include_router(private)
    from .personal_strategy import router as personal_strategy_router
    def personal_strategy_allowed(current):
        if current.email.strip().lower() in admin_auth.allowed_emails:
            return True
        try:
            value = admin_service.setting("personal_strategy_access").get("value")
            return isinstance(value, dict) and set(value) == {"allow_all_users"} and value.get("allow_all_users") is True
        except Exception:
            return False

    api.include_router(personal_strategy_router(repository, user, access_policy=personal_strategy_allowed))
    api.include_router(admin)
    api.include_router(legacy_core)
    return api


app = create_app()
