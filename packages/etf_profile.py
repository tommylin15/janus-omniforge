"""Official TWSE ETF profile parser & MoneyDJ third-party holdings + snapshot diff.

Batch-only module: never called during page load.
- Official strategy/basic info: TWSE OpenAPI t187ap47_L (source: twse_openapi_etf).
- Third-party holdings & weights: MoneyDJ Basic0007B (honestly tagged source: moneydj).
- Change announcements: deterministic snapshot diff between previous & current holdings.
Preserves last-success snapshot when upstream feeds are unavailable.
"""
from __future__ import annotations

from datetime import date
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from packages.etf_catalog import (
    TWSE_OPENAPI_URL,
    _fetch_text_via_proxy,
    _parse_official_date,
    _should_use_proxy,
    looks_like_etf_code,
)

MONEYDJ_ETF_HOLDINGS_URL = "https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm"
_HOLDING_NAME_TICKER_RE = re.compile(r"^(.+?)\(([0-9A-Za-z._-]+?)(?:\.TW[O]?)?\)$")
_DATE_YMD_RE = re.compile(r"(20\d{2})[/-](\d{1,2})[/-](\d{1,2})")
_SUMMARY_ROW_LABELS = frozenset({"合計", "總計", "小計", "total"})


def _pick_str(row: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = row.get(key)
        if val is None:
            continue
        text = str(val).strip()
        if text and text not in {"-", "--", "N/A", "無"}:
            return text
    return None


def build_fallback_etf_profile(
    symbol: str,
    *,
    name: str | None = None,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Build a minimal honest etf-profile.v1 shell for ETFs absent from TWSE t187ap47_L (e.g. TPEx)."""
    today = date.fromisoformat(as_of_date[:10]) if as_of_date else date.today()
    sym = str(symbol or "").strip().upper()
    return {
        "schema_version": "etf-profile.v1",
        "symbol": sym,
        "name": (name or "").strip() or sym,
        "as_of_date": today.isoformat(),
        "data_status": "partial",
        "strategy": {
            "tracking_index": None,
            "issuer": None,
            "fund_type": None,
            "strategy_summary": None,
            "dividend_frequency": None,
            "listing_date": None,
            "expense_ratio_pct": None,
            "status": "pending_ingestion",
        },
        "holdings": {
            "as_of_date": None,
            "total_count": None,
            "top_holdings": [],
            "status": "pending_ingestion",
        },
        "announcements": {
            "items": [],
            "status": "pending_ingestion",
        },
    }


def parse_twse_etf_profiles(
    payload: object,
    *,
    as_of_date: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Parse TWSE OpenAPI t187ap47_L JSON into normalized etf-profile.v1 records."""
    if not isinstance(payload, list):
        raise ValueError("invalid TWSE ETF OpenAPI JSON payload")
    today = date.fromisoformat(as_of_date[:10]) if as_of_date else date.today()
    out: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("基金代號") or item.get("證券代號") or "").strip().upper()
        if not looks_like_etf_code(symbol) or symbol.endswith(("C", "K")):
            continue
        name = _pick_str(item, "基金簡稱", "基金中文名稱") or symbol
        issuer = _pick_str(item, "發行人", "經理公司名稱", "投信公司", "總代理")
        tracking_index = _pick_str(item, "標的指數", "追蹤指數", "標的指數名稱", "投資標的")
        fund_type = _pick_str(item, "基金類型", "證券種類")
        listed_raw = _pick_str(item, "上市日期", "成立日期")
        listed_date = _parse_official_date(listed_raw, today=today) if listed_raw else None
        div_freq = _pick_str(item, "收益分配", "配息頻率")

        summary_parts = []
        if fund_type:
            summary_parts.append(f"基金類型：{fund_type}")
        if tracking_index:
            summary_parts.append(f"追蹤標的：{tracking_index}")
        if issuer:
            summary_parts.append(f"發行機構：{issuer}")
        strategy_summary = "｜".join(summary_parts) if summary_parts else None

        out[symbol] = {
            "schema_version": "etf-profile.v1",
            "symbol": symbol,
            "name": name,
            "as_of_date": today.isoformat(),
            "data_status": "partial",
            "strategy": {
                "tracking_index": tracking_index,
                "issuer": issuer,
                "fund_type": fund_type,
                "strategy_summary": strategy_summary,
                "dividend_frequency": div_freq,
                "listing_date": listed_date.isoformat() if listed_date else None,
                "expense_ratio_pct": None,
                "status": "available" if (tracking_index or issuer or fund_type) else "pending_ingestion",
            },
            "holdings": {
                "as_of_date": None,
                "total_count": None,
                "top_holdings": [],
                "status": "pending_ingestion",
            },
            "announcements": {
                "items": [],
                "status": "pending_ingestion",
            },
        }
    return out


def fetch_twse_etf_profiles(
    *,
    as_of_date: str | None = None,
    timeout_seconds: float = 10.0,
    opener=None,
    use_proxy: bool | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch TWSE t187ap47_L ETF basic profiles via approved proxy or direct HTTPS."""
    actual_opener = urlopen if opener is None else opener
    if _should_use_proxy(opener, use_proxy):
        body_text = _fetch_text_via_proxy(
            TWSE_OPENAPI_URL,
            timeout_seconds=timeout_seconds,
            opener=actual_opener,
        )
        return parse_twse_etf_profiles(json.loads(body_text.lstrip("\ufeff")), as_of_date=as_of_date)
    request = Request(TWSE_OPENAPI_URL, headers={"User-Agent": "Janus/1.0", "Accept": "application/json"})
    with actual_opener(request, timeout=timeout_seconds) as response:
        body = response.read(4_000_001)
    if len(body) > 4_000_000:
        raise RuntimeError("oversized TWSE ETF OpenAPI response")
    return parse_twse_etf_profiles(json.loads(body.decode("utf-8-sig")), as_of_date=as_of_date)


class _HtmlTableExtractor(HTMLParser):
    """Lightweight stdlib HTML table parser for MoneyDJ Basic0007B."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._cur_table: list[list[str]] = []
        self._cur_row: list[str] = []
        self._cur_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            self._in_table = True
            self._cur_table = []
        elif t == "tr" and self._in_table:
            self._in_row = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            self._cur_row.append(" ".join("".join(self._cur_cell).split()))
        elif t == "tr" and self._in_row:
            self._in_row = False
            if any(self._cur_row):
                self._cur_table.append(self._cur_row)
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._cur_table:
                self.tables.append(self._cur_table)

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_cell.append(data)


def _parse_holding_label(raw_label: str) -> tuple[str, str]:
    text = " ".join(str(raw_label or "").split()).strip()
    match = _HOLDING_NAME_TICKER_RE.match(text)
    if match:
        return match.group(1).strip(), match.group(2).strip().upper()
    return text, ""


def _parse_shares(raw_val: str) -> int | None:
    cleaned = str(raw_val or "").strip().replace(",", "")
    if not cleaned or cleaned.upper() in {"N/A", "-", "--", "NA"}:
        return None
    try:
        val = int(float(cleaned))
        return val if val >= 0 else None
    except ValueError:
        return None


def _extract_moneydj_date(html_text: str, *, today: date) -> str | None:
    valid_dates: list[date] = []
    for y_s, m_s, d_s in _DATE_YMD_RE.findall(html_text):
        try:
            parsed = date(int(y_s), int(m_s), int(d_s))
        except ValueError:
            continue
        if date(2000, 1, 1) <= parsed <= today:
            valid_dates.append(parsed)
    return max(valid_dates).isoformat() if valid_dates else None


def parse_moneydj_etf_holdings(
    html_text: str,
    *,
    as_of_date: str | None = None,
    top_limit: int = 20,
) -> dict[str, Any]:
    """Parse MoneyDJ Basic0007B HTML into normalized etf-profile.v1 holdings dict."""
    today = date.fromisoformat(as_of_date[:10]) if as_of_date else date.today()
    parser = _HtmlTableExtractor()
    parser.feed(str(html_text or ""))

    holdings_rows: list[dict[str, Any]] = []
    for tbl in parser.tables:
        if len(tbl) < 2:
            continue
        header = tbl[0]
        if len(header) < 2:
            continue
        h0 = header[0].strip()
        h1 = header[1].strip()
        if ("個股名稱" not in h0 and "持股" not in h0 and "標的" not in h0) or ("比例" not in h1 and "權重" not in h1):
            continue
        for row in tbl[1:]:
            if len(row) < 2:
                continue
            raw_name = row[0].strip()
            if not raw_name or raw_name.lower() in _SUMMARY_ROW_LABELS:
                continue
            weight_str = row[1].strip().replace("%", "").replace(",", "")
            try:
                weight_pct = round(float(weight_str), 2)
            except ValueError:
                continue
            if not (0.0 < weight_pct <= 100.0):
                continue
            name, symbol = _parse_holding_label(raw_name)
            shares = _parse_shares(row[2]) if len(row) >= 3 else None
            entry: dict[str, Any] = {
                "symbol": symbol,
                "name": name,
                "weight_pct": weight_pct,
            }
            if shares is not None:
                entry["shares"] = shares
            holdings_rows.append(entry)
        if holdings_rows:
            break

    holdings_rows.sort(key=lambda r: float(r.get("weight_pct") or 0.0), reverse=True)
    parsed_date = _extract_moneydj_date(html_text, today=today) or (today.isoformat() if holdings_rows else None)
    top_holdings = holdings_rows[: max(1, int(top_limit))]

    return {
        "as_of_date": parsed_date,
        "total_count": len(holdings_rows) if holdings_rows else None,
        "top_holdings": top_holdings,
        "source": "moneydj",
        "status": "available" if top_holdings else "pending_ingestion",
    }


def fetch_moneydj_etf_holdings(
    symbol: str,
    *,
    as_of_date: str | None = None,
    timeout_seconds: float = 10.0,
    opener=None,
    use_proxy: bool | None = None,
    top_limit: int = 20,
) -> dict[str, Any]:
    """Fetch MoneyDJ Basic0007B ETF constituent weights (proxy with direct HTTPS fallback)."""
    sym = str(symbol or "").strip().upper()
    if not looks_like_etf_code(sym) or sym.endswith(("C", "K")):
        raise ValueError(f"invalid ETF symbol: {sym}")
    url = f"{MONEYDJ_ETF_HOLDINGS_URL}?{urlencode({'etfid': f'{sym}.TW'})}"
    actual_opener = urlopen if opener is None else opener

    html_text: str | None = None
    if _should_use_proxy(opener, use_proxy):
        try:
            html_text = _fetch_text_via_proxy(
                url,
                timeout_seconds=timeout_seconds,
                opener=actual_opener,
            )
        except Exception:
            html_text = None

    if html_text is None:
        request = Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; Janus/1.0)",
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        with actual_opener(request, timeout=timeout_seconds) as response:
            body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise RuntimeError("oversized MoneyDJ ETF holdings response")
        try:
            html_text = body.decode("utf-8")
        except UnicodeDecodeError:
            html_text = body.decode("cp950", errors="replace")

    return parse_moneydj_etf_holdings(html_text, as_of_date=as_of_date, top_limit=top_limit)


def _holding_key(row: dict[str, Any]) -> str:
    sym = str(row.get("symbol") or "").strip().upper()
    if sym:
        return sym
    return str(row.get("name") or "").strip()


def _holding_display(row: dict[str, Any]) -> str:
    name = str(row.get("name") or "").strip()
    sym = str(row.get("symbol") or "").strip().upper()
    if name and sym and name != sym:
        return f"{name} ({sym})"
    return name or sym


def compute_etf_holdings_diff(
    prev_holdings: dict[str, Any] | None,
    curr_holdings: dict[str, Any],
    *,
    prev_announcements: list[dict[str, Any]] | None = None,
    weight_delta_threshold: float = 0.5,
    min_entry_weight: float = 0.5,
    max_items: int = 10,
) -> dict[str, Any]:
    """Deterministically diff two holdings snapshots to produce constituent change announcements."""
    existing_items: list[dict[str, Any]] = [
        dict(item)
        for item in (prev_announcements or [])
        if isinstance(item, dict) and item.get("title")
    ]
    new_items: list[tuple[float, dict[str, Any]]] = []

    prev_rows = (prev_holdings or {}).get("top_holdings") if isinstance(prev_holdings, dict) else None
    curr_rows = curr_holdings.get("top_holdings") if isinstance(curr_holdings, dict) else None
    prev_date = str((prev_holdings or {}).get("as_of_date") or "").strip()[:10]
    curr_date = str(curr_holdings.get("as_of_date") or "").strip()[:10]

    if (
        isinstance(prev_rows, list)
        and isinstance(curr_rows, list)
        and prev_rows
        and curr_rows
        and curr_date
        and prev_date
        and prev_date != curr_date
    ):
        prev_map = {_holding_key(r): r for r in prev_rows if isinstance(r, dict) and _holding_key(r)}
        curr_map = {_holding_key(r): r for r in curr_rows if isinstance(r, dict) and _holding_key(r)}

        for key, row in curr_map.items():
            w_curr = float(row.get("weight_pct") or 0.0)
            if key not in prev_map:
                if w_curr >= min_entry_weight:
                    new_items.append((
                        w_curr + 100.0,
                        {
                            "category": "新增成分股",
                            "title": f"新增成分股：{_holding_display(row)}（權重 {w_curr:.2f}%）",
                            "date": curr_date,
                        },
                    ))
            else:
                w_prev = float(prev_map[key].get("weight_pct") or 0.0)
                delta = round(w_curr - w_prev, 2)
                if abs(delta) >= weight_delta_threshold:
                    sign = "+" if delta > 0 else ""
                    new_items.append((
                        abs(delta),
                        {
                            "category": "權重調整",
                            "title": f"{_holding_display(row)} 權重 {w_prev:.2f}% → {w_curr:.2f}%（{sign}{delta:.2f}%）",
                            "date": curr_date,
                        },
                    ))

        for key, row in prev_map.items():
            if key not in curr_map:
                w_prev = float(row.get("weight_pct") or 0.0)
                if w_prev >= min_entry_weight:
                    new_items.append((
                        w_prev + 100.0,
                        {
                            "category": "剔除成分股",
                            "title": f"剔除成分股：{_holding_display(row)}（原權重 {w_prev:.2f}%）",
                            "date": curr_date,
                        },
                    ))

    new_items.sort(key=lambda pair: pair[0], reverse=True)
    combined = [item for _, item in new_items] + existing_items

    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for item in combined:
        sig = (
            str(item.get("date") or ""),
            str(item.get("category") or ""),
            str(item.get("title") or ""),
        )
        if sig in seen:
            continue
        seen.add(sig)
        deduped.append(item)
        if len(deduped) >= max(1, int(max_items)):
            break

    has_holdings = curr_holdings.get("status") == "available"
    return {
        "items": deduped,
        "source": "moneydj_snapshot_diff",
        "status": "available" if (deduped or has_holdings) else "pending_ingestion",
    }


def merge_etf_profile_with_holdings(
    base_profile: dict[str, Any],
    *,
    prev_profile: dict[str, Any] | None = None,
    fetched_holdings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge base TWSE strategy profile with MoneyDJ holdings & snapshot diff, preserving last-success."""
    merged = dict(base_profile)
    prev_holdings = prev_profile.get("holdings") if isinstance(prev_profile, dict) else None
    prev_ann = prev_profile.get("announcements") if isinstance(prev_profile, dict) else None
    prev_ann_items = prev_ann.get("items") if isinstance(prev_ann, dict) else None

    if isinstance(fetched_holdings, dict) and fetched_holdings.get("status") == "available":
        merged["holdings"] = fetched_holdings
        merged["announcements"] = compute_etf_holdings_diff(
            prev_holdings if isinstance(prev_holdings, dict) else None,
            fetched_holdings,
            prev_announcements=prev_ann_items if isinstance(prev_ann_items, list) else None,
        )
    elif isinstance(prev_holdings, dict) and prev_holdings.get("status") == "available":
        # Preserve last-success holdings & announcements on upstream failure or budget skip.
        merged["holdings"] = prev_holdings
        if isinstance(prev_ann, dict):
            merged["announcements"] = prev_ann

    strategy_ok = isinstance(merged.get("strategy"), dict) and merged["strategy"].get("status") == "available"
    holdings_ok = isinstance(merged.get("holdings"), dict) and merged["holdings"].get("status") == "available"
    merged["data_status"] = "available" if (strategy_ok and holdings_ok) else "partial"
    return merged
