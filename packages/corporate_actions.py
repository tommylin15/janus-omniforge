"""台灣證券交易所（TWSE）與櫃買中心（TPEx）除權息公司行動解析器。

僅處理公開市場除權息資訊，全面使用 Decimal 精確解析，不含任何私人帳本欄位。
"""
from __future__ import annotations

from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from http.cookiejar import CookieJar
import json
import re
import time
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
from uuid import NAMESPACE_URL, uuid5

from packages.taiwan_proxy import ProxyFetchError, fetch_bytes_via_proxy, should_use_official_proxy

ZERO = Decimal("0")
DEFAULT_PAR_VALUE = Decimal("10")

TWSE_EX_PREVIEW_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT48U"
TWSE_EX_RESULT_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49U"
TWSE_EX_RESULT_DETAIL_URL = "https://www.twse.com.tw/rwd/zh/exRight/TWT49UDetail"
TPEX_EX_PREVIEW_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_exright_preannounce"
TPEX_EX_RESULT_URL = "https://www.tpex.org.tw/web/stock/exright/dailyquo/exDailyQ_result.php"


@dataclass(frozen=True)
class CorporateActionRecord:
    """標準化公共公司行動紀錄（現金股利與股票股利拆分為獨立紀錄）。"""

    action_id: str
    symbol: str
    market: str
    security_type: str
    ex_date: date
    payment_date: date | None
    action_type: str
    cash_dividend_per_share: Decimal
    stock_dividend_ratio: Decimal
    par_value: Decimal | None
    source_name: str
    source_updated_at: datetime


def _action_uuid(symbol: str, ex_date: date, action_type: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"janus-corp-action/{symbol}/{ex_date.isoformat()}/{action_type}"))


def _parse_decimal(raw: Any, default: Decimal | None = ZERO) -> Decimal | None:
    if raw is None:
        return default
    text = str(raw).strip().replace(",", "")
    for unit in ("元／股", "元/股", "股", "元"):
        text = text.replace(unit, "")
    text = text.strip()
    if not text or "<" in text or text in {"-", "--", "N/A", "null", "無", "尚未公告"}:
        return default
    try:
        value = Decimal(text)
    except InvalidOperation:
        return default
    if not value.is_finite() or value < ZERO:
        return default
    return value


def _parse_tw_date(raw: Any) -> date | None:
    """解析民國日期（如 115年09月17日、115/09/17、1150917）或西元 YYYY-MM-DD / YYYYMMDD。"""
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {"-", "--", "N/A", "null", "尚未公告"}:
        return None
    match_roc_cjk = re.fullmatch(r"(\d{2,3})年(\d{1,2})月(\d{1,2})日", text)
    if match_roc_cjk:
        y, m, d = (int(match_roc_cjk.group(1)) + 1911, int(match_roc_cjk.group(2)), int(match_roc_cjk.group(3)))
        return date(y, m, d)
    normalized = text.replace("/", "-")
    if normalized.isdigit() and len(normalized) == 8:
        return date(int(normalized[:4]), int(normalized[4:6]), int(normalized[6:]))
    if normalized.isdigit() and len(normalized) == 7:
        return date(int(normalized[:3]) + 1911, int(normalized[3:5]), int(normalized[5:]))
    if re.fullmatch(r"\d{2,3}-\d{1,2}-\d{1,2}", normalized):
        y, m, d = (int(part) for part in normalized.split("-"))
        return date(y + 1911, m, d)
    try:
        return date.fromisoformat(normalized)
    except ValueError:
        return None


def _pick(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def _infer_security_type(symbol: str, *, name: str = "", explicit: str | None = None) -> str:
    if explicit in {"common_stock", "financial", "etf", "reit", "ky_stock"}:
        return explicit
    upper = symbol.strip().upper()
    if re.fullmatch(r"00\d{2,4}[A-Z]?", upper):
        return "etf"
    if upper.endswith("T1") or "REIT" in name.upper():
        return "reit"
    if "-KY" in name.upper():
        return "ky_stock"
    return "common_stock"


def _build_split_records(
    *,
    symbol: str,
    market: str,
    security_type: str,
    ex_date: date,
    payment_date: date | None,
    cash_per_share: Decimal,
    stock_ratio: Decimal,
    par_value: Decimal | None,
    source_name: str,
    observed_at: datetime,
) -> list[CorporateActionRecord]:
    records: list[CorporateActionRecord] = []
    if cash_per_share > ZERO:
        records.append(
            CorporateActionRecord(
                action_id=_action_uuid(symbol, ex_date, "CASH_DIVIDEND"),
                symbol=symbol,
                market=market,
                security_type=security_type,
                ex_date=ex_date,
                payment_date=payment_date,
                action_type="CASH_DIVIDEND",
                cash_dividend_per_share=cash_per_share,
                stock_dividend_ratio=ZERO,
                par_value=par_value,
                source_name=source_name,
                source_updated_at=observed_at,
            )
        )
    if stock_ratio > ZERO:
        records.append(
            CorporateActionRecord(
                action_id=_action_uuid(symbol, ex_date, "STOCK_DIVIDEND"),
                symbol=symbol,
                market=market,
                security_type=security_type,
                ex_date=ex_date,
                payment_date=payment_date,
                action_type="STOCK_DIVIDEND",
                cash_dividend_per_share=ZERO,
                stock_dividend_ratio=stock_ratio,
                par_value=par_value,
                source_name=source_name,
                source_updated_at=observed_at,
            )
        )
    return records


def _extract_dict_rows(document: Any) -> list[dict[str, Any]]:
    if isinstance(document, list):
        return [item for item in document if isinstance(item, dict)]
    if isinstance(document, dict):
        if isinstance(document.get("tables"), list) and document["tables"]:
            table = document["tables"][0]
            fields = table.get("fields") or []
            return [dict(zip(fields, row, strict=False)) for row in table.get("data", [])]
        if isinstance(document.get("data"), list):
            fields = document.get("fields") or []
            if fields and document["data"] and isinstance(document["data"][0], list):
                return [dict(zip(fields, row, strict=False)) for row in document["data"]]
            return [item for item in document["data"] if isinstance(item, dict)]
    return []


def parse_twse_ex_dividend_rows(
    payload: bytes,
    *,
    source_name: str = "TWSE",
    observed_at: datetime | None = None,
) -> tuple[CorporateActionRecord, ...]:
    """解析 TWSE TWT48U / TWT49U 除權息 JSON，現金與股票拆為獨立事件。"""
    doc = json.loads(payload)
    now = observed_at or datetime.now(timezone.utc)
    records: list[CorporateActionRecord] = []
    for row in _extract_dict_rows(doc):
        symbol = str(_pick(row, "symbol", "Code", "股票代號", "公司代號", "證券代號") or "").strip().upper()
        if not re.fullmatch(r"[0-9A-Z]{4,8}", symbol):
            continue
        ex_date = _parse_tw_date(_pick(row, "ex_date", "除權除息日期", "除權息日期", "除息日期", "除權日期", "日期"))
        if ex_date is None:
            continue
        payment_date = _parse_tw_date(_pick(row, "payment_date", "發放日", "現金股利發放日", "股利發放日"))
        name = str(_pick(row, "company_name", "Name", "名稱", "股票名稱", "公司名稱") or "").strip()
        security_type = _infer_security_type(symbol, name=name, explicit=_pick(row, "security_type"))
        par_value = _parse_decimal(_pick(row, "par_value", "面額"), default=DEFAULT_PAR_VALUE)

        cash_per_share = _parse_decimal(
            _pick(row, "cash_dividend_per_share", "現金股利", "每股現金股利", "權值+息值", "息值"),
            default=ZERO,
        ) or ZERO
        # 優先採用權威配股率（股／每股）；若僅提供每張配股數（千股為單位）則換算成每股比率。
        stock_ratio = _parse_decimal(_pick(row, "stock_dividend_ratio", "無償配股率", "配股率"), default=None)
        if stock_ratio is None:
            per_thousand = _parse_decimal(_pick(row, "每仟股無償配股數", "每仟股無償配股", "每千股配股"), default=None)
            if per_thousand is not None:
                stock_ratio = per_thousand / Decimal("1000")
            else:
                stock_yuan = _parse_decimal(_pick(row, "股票股利", "盈餘配股", "公積配股"), default=ZERO) or ZERO
                denom = par_value if par_value and par_value > ZERO else DEFAULT_PAR_VALUE
                stock_ratio = stock_yuan / denom if stock_yuan > ZERO else ZERO

        records.extend(
            _build_split_records(
                symbol=symbol,
                market="TWSE",
                security_type=security_type,
                ex_date=ex_date,
                payment_date=payment_date,
                cash_per_share=cash_per_share,
                stock_ratio=stock_ratio,
                par_value=par_value,
                source_name=source_name,
                observed_at=now,
            )
        )
    return tuple(records)


def parse_tpex_ex_dividend_rows(
    payload: bytes,
    *,
    source_name: str = "TPEX",
    observed_at: datetime | None = None,
) -> tuple[CorporateActionRecord, ...]:
    """解析 TPEx 除權息 JSON（相容 OpenAPI 與每日報表表格欄位）。"""
    doc = json.loads(payload)
    now = observed_at or datetime.now(timezone.utc)
    records: list[CorporateActionRecord] = []
    for row in _extract_dict_rows(doc):
        symbol = str(
            _pick(row, "symbol", "SecuritiesCompanyCode", "代號", "股票代號", "公司代號") or ""
        ).strip().upper()
        if not re.fullmatch(r"[0-9A-Z]{4,8}", symbol):
            continue
        ex_date = _parse_tw_date(_pick(row, "ex_date", "ExdividendDate", "除權息日期", "除權除息日期", "除息交易日", "除權交易日"))
        if ex_date is None:
            continue
        payment_date = _parse_tw_date(_pick(row, "payment_date", "PaymentDate", "發放日", "現金股利發放日"))
        name = str(_pick(row, "company_name", "CompanyName", "名稱", "公司名稱") or "").strip()
        security_type = _infer_security_type(symbol, name=name, explicit=_pick(row, "security_type"))
        par_value = _parse_decimal(_pick(row, "par_value", "面額"), default=DEFAULT_PAR_VALUE)

        cash_per_share = _parse_decimal(
            _pick(row, "cash_dividend_per_share", "CashDividend", "現金股利", "息值"),
            default=ZERO,
        ) or ZERO
        stock_ratio = _parse_decimal(_pick(row, "stock_dividend_ratio", "StockDividendRatio", "配股率", "無償配股率"), default=None)
        if stock_ratio is None:
            per_thousand = _parse_decimal(_pick(row, "每仟股無償配股數", "每仟股無償配股", "StockDividendSharesPerThousand"), default=None)
            if per_thousand is not None:
                stock_ratio = per_thousand / Decimal("1000")
            else:
                stock_yuan = _parse_decimal(_pick(row, "StockDividend", "股票股利"), default=ZERO) or ZERO
                denom = par_value if par_value and par_value > ZERO else DEFAULT_PAR_VALUE
                stock_ratio = stock_yuan / denom if stock_yuan > ZERO else ZERO

        records.extend(
            _build_split_records(
                symbol=symbol,
                market="TPEX",
                security_type=security_type,
                ex_date=ex_date,
                payment_date=payment_date,
                cash_per_share=cash_per_share,
                stock_ratio=stock_ratio,
                par_value=par_value,
                source_name=source_name,
                observed_at=now,
            )
        )
    return tuple(records)


def _parse_retry_after(headers: Any) -> float | None:
    """解析 Retry-After 標頭秒數（限制最大等待 8 秒）。"""
    if headers is None:
        return None
    raw = headers.get("Retry-After") if hasattr(headers, "get") else None
    if raw is None:
        return None
    try:
        seconds = float(str(raw).strip())
    except ValueError:
        return None
    if seconds <= 0:
        return None
    return min(8.0, seconds)


class _NoLoopRedirectHandler(HTTPRedirectHandler):
    """攔截 307/308 或相同 URL 重導向，交由退避重試機制處理。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code in (307, 308) or newurl == req.full_url:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_HTTP_OPENER = build_opener(HTTPCookieProcessor(CookieJar()), _NoLoopRedirectHandler())


def _open_https(request: Request, *, timeout: int = 10):
    """透過共用 CookieJar 與防迴圈 RedirectHandler 開啟 HTTPS 連線。"""
    return _HTTP_OPENER.open(request, timeout=timeout)


def _default_https_get(
    url: str,
    *,
    max_attempts: int = 4,
    backoff_seconds: float = 0.8,
) -> bytes:
    """發送 HTTPS GET 請求，雲端環境對台灣官方網站優先走 proxy，並對暫時性錯誤自動退避重試。"""
    if should_use_official_proxy(url):
        try:
            return fetch_bytes_via_proxy(url, timeout_seconds=15.0, require_json=True)
        except (ProxyFetchError, HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass
    request = Request(
        url,
        headers={
            "Accept": "application/json, text/plain, */*",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        },
    )
    retryable_codes = {307, 308, 429, 500, 502, 503, 504}
    for attempt in range(1, max_attempts + 1):
        try:
            with _open_https(request, timeout=10) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code not in retryable_codes or attempt >= max_attempts:
                raise
            delay = _parse_retry_after(exc.headers)
            if delay is None:
                delay = min(8.0, backoff_seconds * (2 ** (attempt - 1)))
            time.sleep(delay)
        except (URLError, TimeoutError, OSError):
            if attempt >= max_attempts:
                raise
            delay = min(8.0, backoff_seconds * (2 ** (attempt - 1)))
            time.sleep(delay)
    raise RuntimeError(f"Unreachable retry loop for {url}")


def fetch_twse_ex_dividend_preview(
    *,
    transport: Callable[[str], bytes] | None = None,
) -> tuple[CorporateActionRecord, ...]:
    """抓取 TWSE 除權息預告表（TWT48U），支援注入 transport 進行離線測試。"""
    url = f"{TWSE_EX_PREVIEW_URL}?{urlencode({'response': 'json'})}"
    raw = (transport or _default_https_get)(url)
    return parse_twse_ex_dividend_rows(raw, source_name="TWSE_TWT48U")


def fetch_tpex_ex_dividend_preview(
    *,
    transport: Callable[[str], bytes] | None = None,
) -> tuple[CorporateActionRecord, ...]:
    """抓取 TPEx 除權息預告資料，支援注入 transport 進行離線測試。"""
    raw = (transport or _default_https_get)(TPEX_EX_PREVIEW_URL)
    return parse_tpex_ex_dividend_rows(raw, source_name="TPEX_OPENAPI")


def parse_twse_twt49u_detail(payload: bytes) -> tuple[Decimal, Decimal]:
    """解析 TWSE TWT49UDetail JSON，回傳 (每股現金股利, 每股無償配股率)。"""
    doc = json.loads(payload)
    rows = _extract_dict_rows(doc)
    if not rows:
        return ZERO, ZERO
    row = rows[0]
    cash = _parse_decimal(_pick(row, "(每股配發現金股利)除息", "每股配發現金股利"), default=ZERO) or ZERO
    per_thousand = _parse_decimal(
        _pick(row, "A. 按普通股股東持股比例每千股無償配股", "按普通股股東持股比例每千股無償配股"),
        default=ZERO,
    ) or ZERO
    ratio = (per_thousand / Decimal("1000")) if per_thousand > ZERO else ZERO
    return cash, ratio


def parse_twse_twt49u_rows(
    payload: bytes,
    *,
    detail_fetcher: Callable[[str, date], bytes] | None = None,
    source_name: str = "TWSE_TWT49U",
    observed_at: datetime | None = None,
    detail_workers: int = 1,
) -> tuple[CorporateActionRecord, ...]:
    """解析 TWSE TWT49U 除權息計算結果表；遇配股（權／權息）時可選查 TWT49UDetail 拆出精確配股率。"""
    doc = json.loads(payload)
    now = observed_at or datetime.now(timezone.utc)
    parsed_items: list[dict[str, Any]] = []
    detail_targets: list[tuple[str, date]] = []

    for row in _extract_dict_rows(doc):
        symbol = str(_pick(row, "股票代號", "symbol", "Code") or "").strip().upper()
        if not re.fullmatch(r"[0-9A-Z]{4,8}", symbol):
            continue
        ex_date = _parse_tw_date(_pick(row, "資料日期", "ex_date", "除權息日期"))
        if ex_date is None:
            continue
        name = str(_pick(row, "股票名稱", "company_name", "名稱") or "").strip()
        security_type = _infer_security_type(symbol, name=name)
        kind = str(_pick(row, "權/息") or "").strip()
        prev_close = _parse_decimal(_pick(row, "除權息前收盤價"))
        div_ref = _parse_decimal(_pick(row, "減除股利參考價"))
        # 若僅標示「權」且「除權息前收盤價 == 減除股利參考價」，屬現金增資除權，無配股／無配息
        is_cash_capital_increase = (
            kind == "權"
            and prev_close is not None
            and div_ref is not None
            and prev_close == div_ref
        )
        item = {
            "symbol": symbol,
            "ex_date": ex_date,
            "security_type": security_type,
            "kind": kind,
            "cash_total": _parse_decimal(_pick(row, "權值+息值"), default=ZERO) or ZERO,
        }
        parsed_items.append(item)
        if kind != "息" and "權" in kind and not is_cash_capital_increase and detail_fetcher is not None:
            detail_targets.append((symbol, ex_date))

    detail_cache: dict[tuple[str, date], tuple[Decimal, Decimal]] = {}
    if detail_targets and detail_fetcher is not None:
        unique_targets = list(dict.fromkeys(detail_targets))
        if detail_workers <= 1 or len(unique_targets) <= 1:
            for sym, ex_d in unique_targets:
                try:
                    detail_cache[(sym, ex_d)] = parse_twse_twt49u_detail(detail_fetcher(sym, ex_d))
                except Exception:
                    pass
        else:
            with ThreadPoolExecutor(max_workers=detail_workers) as pool:
                future_map = {
                    pool.submit(detail_fetcher, sym, ex_d): (sym, ex_d)
                    for sym, ex_d in unique_targets
                }
                for fut in as_completed(future_map):
                    key = future_map[fut]
                    try:
                        detail_cache[key] = parse_twse_twt49u_detail(fut.result())
                    except Exception:
                        pass

    records: list[CorporateActionRecord] = []
    for item in parsed_items:
        kind = item["kind"]
        cash_per_share = ZERO
        stock_ratio = ZERO
        if kind == "息":
            cash_per_share = item["cash_total"]
        elif "權" in kind and (item["symbol"], item["ex_date"]) in detail_cache:
            cash_per_share, stock_ratio = detail_cache[(item["symbol"], item["ex_date"])]
        elif "息" in kind:
            cash_per_share = item["cash_total"]

        records.extend(
            _build_split_records(
                symbol=item["symbol"],
                market="TWSE",
                security_type=item["security_type"],
                ex_date=item["ex_date"],
                payment_date=None,
                cash_per_share=cash_per_share,
                stock_ratio=stock_ratio,
                par_value=DEFAULT_PAR_VALUE,
                source_name=source_name,
                observed_at=now,
            )
        )
    return tuple(records)


def parse_tpex_ex_dividend_history_rows(
    payload: bytes,
    *,
    source_name: str = "TPEX_EXDAILYQ",
    observed_at: datetime | None = None,
) -> tuple[CorporateActionRecord, ...]:
    """解析櫃買中心 exDailyQ_result.php 歷史除權息結果表。"""
    return parse_tpex_ex_dividend_rows(payload, source_name=source_name, observed_at=observed_at)


def _iter_year_ranges(start_date: date, end_date: date) -> list[tuple[date, date]]:
    ranges: list[tuple[date, date]] = []
    cur_year = start_date.year
    while cur_year <= end_date.year:
        seg_start = max(start_date, date(cur_year, 1, 1))
        seg_end = min(end_date, date(cur_year, 12, 31))
        if seg_start <= seg_end:
            ranges.append((seg_start, seg_end))
        cur_year += 1
    return ranges


def _roc_slash(day: date) -> str:
    return f"{day.year - 1911:03d}/{day.month:02d}/{day.day:02d}"


def fetch_twse_ex_dividend_history(
    start_date: date,
    end_date: date,
    *,
    transport: Callable[[str], bytes] | None = None,
    include_rights_detail: bool = True,
    pause_seconds: float = 0.15,
) -> tuple[CorporateActionRecord, ...]:
    """抓取指定區間的 TWSE TWT49U 歷史除權息計算結果。"""
    getter = transport or _default_https_get

    def detail_fetcher(symbol: str, ex_date: date) -> bytes:
        if pause_seconds > 0:
            time.sleep(pause_seconds)
        detail_url = f"{TWSE_EX_RESULT_DETAIL_URL}?{urlencode({'STK_NO': symbol, 'T1': ex_date.strftime('%Y%m%d'), 'response': 'json'})}"
        return getter(detail_url)

    batches: list[tuple[CorporateActionRecord, ...]] = []
    for seg_start, seg_end in _iter_year_ranges(start_date, end_date):
        url = f"{TWSE_EX_RESULT_URL}?{urlencode({'startDate': seg_start.strftime('%Y%m%d'), 'endDate': seg_end.strftime('%Y%m%d'), 'response': 'json'})}"
        raw = getter(url)
        batches.append(
            parse_twse_twt49u_rows(
                raw,
                detail_fetcher=detail_fetcher if include_rights_detail else None,
            )
        )
    return merge_corporate_actions(*batches)


def fetch_tpex_ex_dividend_history(
    start_date: date,
    end_date: date,
    *,
    transport: Callable[[str], bytes] | None = None,
) -> tuple[CorporateActionRecord, ...]:
    """抓取指定區間的 TPEx 歷史除權息結果表。"""
    getter = transport or _default_https_get
    batches: list[tuple[CorporateActionRecord, ...]] = []
    for seg_start, seg_end in _iter_year_ranges(start_date, end_date):
        url = f"{TPEX_EX_RESULT_URL}?{urlencode({'l': 'zh-tw', 'd': _roc_slash(seg_start), 'ed': _roc_slash(seg_end), 'o': 'json'})}"
        raw = getter(url)
        batches.append(parse_tpex_ex_dividend_history_rows(raw))
    return merge_corporate_actions(*batches)


def fetch_historical_corporate_actions(
    start_date: date,
    end_date: date,
    *,
    transport: Callable[[str], bytes] | None = None,
    include_rights_detail: bool = True,
    pause_seconds: float = 0.15,
) -> tuple[CorporateActionRecord, ...]:
    """一次抓取 TWSE TWT49U + TPEx 歷史除權息結果，並合併最新預告表去重。"""
    batches: list[tuple[CorporateActionRecord, ...]] = [
        fetch_twse_ex_dividend_history(
            start_date,
            end_date,
            transport=transport,
            include_rights_detail=include_rights_detail,
            pause_seconds=pause_seconds,
        ),
        fetch_tpex_ex_dividend_history(start_date, end_date, transport=transport),
    ]
    for preview_fetcher in (fetch_twse_ex_dividend_preview, fetch_tpex_ex_dividend_preview):
        try:
            batches.append(preview_fetcher(transport=transport))
        except Exception:
            pass
    return merge_corporate_actions(*batches)


def merge_corporate_actions(
    *batches: Iterable[CorporateActionRecord],
) -> tuple[CorporateActionRecord, ...]:
    """依 (symbol, ex_date, action_type) 去重，保留較新或已有發放日之紀錄。"""
    merged: dict[tuple[str, date, str], CorporateActionRecord] = {}
    for batch in batches:
        for item in batch:
            key = (item.symbol, item.ex_date, item.action_type)
            existing = merged.get(key)
            if existing is None:
                merged[key] = item
                continue
            # 優先保留有 payment_date 或 source_updated_at 較新的資料
            if (existing.payment_date is None and item.payment_date is not None) or (
                item.source_updated_at >= existing.source_updated_at
                and not (existing.payment_date is not None and item.payment_date is None)
            ):
                merged[key] = item
    return tuple(sorted(merged.values(), key=lambda x: (x.ex_date, x.symbol, x.action_type)))
