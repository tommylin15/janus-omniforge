"""Deterministic calculations and official parsers for Stock Detail v2 (L337-L347).

Pure standard-library module (no network, database, or private Owner fields).
Missing values stay ``None``; never fabricate denominators or historical highs.
"""
from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import io
import math
import re
from statistics import median
from typing import Any, Iterable, Mapping

TW_INDUSTRY_CODES: dict[str, str] = {
    "01": "水泥工業",
    "02": "食品工業",
    "03": "塑膠工業",
    "04": "紡織纖維",
    "05": "電機機械",
    "06": "電器電纜",
    "07": "化學生技醫療",
    "08": "玻璃陶瓷",
    "09": "造紙工業",
    "10": "鋼鐵工業",
    "11": "橡膠工業",
    "12": "汽車工業",
    "13": "電子工業",
    "14": "建材營造業",
    "15": "航運業",
    "16": "觀光餐旅",
    "17": "金融保險業",
    "18": "貿易百貨業",
    "19": "綜合",
    "20": "其他業",
    "21": "化學工業",
    "22": "生技醫療業",
    "23": "油電燃氣業",
    "24": "半導體業",
    "25": "電腦及週邊設備業",
    "26": "光電業",
    "27": "通信網路業",
    "28": "電子零組件業",
    "29": "電子通路業",
    "30": "資訊服務業",
    "31": "其他電子業",
    "32": "文化創意業",
    "33": "農業科技業",
    "34": "電子商務",
    "35": "綠能環保",
    "36": "數位雲端",
    "37": "運動休閒",
    "38": "居家生活",
}

_SYMBOL_RE = re.compile(r"^[1-9][0-9]{3}(?:[0-9]{2})?$")
_CONF_DATE_RE = re.compile(r"召開法人說明會之日期[：:]\s*(\d{2,4})[/\-年](\d{1,2})[/\-月](\d{1,2})")
_CONF_TIME_RE = re.compile(r"召開法人說明會之時間[：:]\s*([^\r\n]+)")
_CONF_LOC_RE = re.compile(r"召開法人說明會之地點[：:]\s*([^\r\n]+)")

_EMPTY_TEXT = frozenset({"", "-", "--", "－", "N/A", "null", "None", "無"})


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text in _EMPTY_TEXT:
        return None
    return text


def _clean_foreign_reg(value: Any) -> str | None:
    text = _clean_text(value)
    if text is None or text.replace("－", "").replace("-", "").strip() == "":
        return None
    return text


def _parse_decimal(value: Any) -> Decimal | None:
    text = _clean_text(value)
    if text is None:
        return None
    text = text.replace(",", "").replace("%", "").strip()
    if not text or text in _EMPTY_TEXT:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _parse_int(value: Any) -> int | None:
    dec = _parse_decimal(value)
    if dec is None:
        return None
    try:
        return int(dec)
    except (ValueError, OverflowError):
        return None


def _q2(value: Decimal | None) -> float | None:
    if value is None or not value.is_finite():
        return None
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _q4(value: Decimal | None) -> float | None:
    if value is None or not value.is_finite():
        return None
    return float(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _parse_iso_or_roc_date(value: Any) -> str | None:
    text = _clean_text(value)
    if text is None:
        return None
    cleaned = text.replace("/", "-").replace("年", "-").replace("月", "-").replace("日", "").strip()
    if cleaned.isdigit():
        if len(cleaned) == 8:
            try:
                return date(int(cleaned[:4]), int(cleaned[4:6]), int(cleaned[6:8])).isoformat()
            except ValueError:
                return None
        if len(cleaned) == 7:
            try:
                return date(int(cleaned[:3]) + 1911, int(cleaned[3:5]), int(cleaned[5:7])).isoformat()
            except ValueError:
                return None
        if len(cleaned) == 6:
            try:
                return date(int(cleaned[:2]) + 1911, int(cleaned[2:4]), int(cleaned[4:6])).isoformat()
            except ValueError:
                return None
        return None
    parts = cleaned.split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
        if year < 1911:
            year += 1911
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    try:
        return date.fromisoformat(cleaned[:10]).isoformat()
    except ValueError:
        return None


def _normalize_industry(code_raw: Any) -> tuple[str | None, str | None]:
    text = _clean_text(code_raw)
    if text is None:
        return None, None
    if text.isdigit():
        code = text.zfill(2)
        return code, TW_INDUSTRY_CODES.get(code)
    for code, name in TW_INDUSTRY_CODES.items():
        if text == name:
            return code, name
    return None, text


def parse_company_profile_row(
    item: Mapping[str, Any],
    *,
    market: str,
    source_id: str,
    as_of_date: str,
) -> dict[str, Any] | None:
    """Parse one TWSE ``t187ap03_L`` or TPEx ``mopsfin_t187ap03_O`` row."""
    norm_market = str(market).strip().upper()
    if norm_market == "TWSE":
        symbol = _clean_text(item.get("公司代號"))
        stock_name = _clean_text(item.get("公司簡稱"))
        company_name = _clean_text(item.get("公司名稱")) or stock_name
        industry_code, industry_name = _normalize_industry(item.get("產業別"))
        incorporation_date = _parse_iso_or_roc_date(item.get("成立日期"))
        listing_date = _parse_iso_or_roc_date(item.get("上市日期"))
        par_value_text = _clean_text(item.get("普通股每股面額"))
        paid_in_capital = _parse_decimal(item.get("實收資本額"))
        issued_shares = _parse_int(item.get("已發行普通股數或TDR原股發行股數"))
        foreign_reg = _clean_foreign_reg(item.get("外國企業註冊地國"))
        website = _clean_text(item.get("網址"))
        business_summary = _clean_text(item.get("主要經營業務"))
    else:
        symbol = _clean_text(item.get("SecuritiesCompanyCode"))
        stock_name = _clean_text(item.get("CompanyAbbreviation"))
        company_name = _clean_text(item.get("CompanyName")) or stock_name
        industry_code, industry_name = _normalize_industry(item.get("SecuritiesIndustryCode"))
        incorporation_date = _parse_iso_or_roc_date(item.get("DateOfIncorporation"))
        listing_date = _parse_iso_or_roc_date(item.get("DateOfListing"))
        par_value_text = _clean_text(item.get("ParValueOfCommonStock"))
        paid_in_capital = _parse_decimal(item.get("Paidin.Capital.NTDollars"))
        issued_shares = _parse_int(item.get("IssueShares"))
        foreign_reg = _clean_foreign_reg(item.get("Registration"))
        website = _clean_text(item.get("WebAddress"))
        business_summary = _clean_text(item.get("BusinessScope"))

    if not symbol or not _SYMBOL_RE.fullmatch(symbol) or not stock_name:
        return None
    if paid_in_capital is not None and paid_in_capital < 0:
        paid_in_capital = None
    if issued_shares is not None and issued_shares <= 0:
        issued_shares = None
    if par_value_text:
        par_value_text = re.sub(r"\s+", " ", par_value_text)

    return {
        "symbol": symbol,
        "stock_name": stock_name,
        "market": norm_market,
        "company_name": company_name,
        "industry_code": industry_code,
        "industry_name": industry_name,
        "incorporation_date": incorporation_date,
        "listing_date": listing_date,
        "par_value_text": par_value_text,
        "paid_in_capital_twd": str(paid_in_capital.quantize(Decimal("0.01"))) if paid_in_capital is not None else None,
        "issued_shares": issued_shares,
        "foreign_registration": foreign_reg,
        "website": website,
        "business_summary": business_summary,
        "source_id": source_id,
        "as_of_date": as_of_date,
    }


def _tdcc_bucket(level: int) -> str | None:
    if 1 <= level <= 4:
        return "le_10"
    if 5 <= level <= 7:
        return "10_50"
    if 8 <= level <= 11:
        return "50_400"
    if 12 <= level <= 14:
        return "400_1000"
    if level == 15:
        return "gt_1000"
    return None


def parse_tdcc_csv(
    raw_bytes: bytes,
    *,
    allowed_symbols: set[str] | frozenset[str] | None = None,
) -> tuple[str | None, dict[str, list[dict[str, Any]]]]:
    """Parse TDCC ``smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5`` CSV."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    by_symbol: dict[str, list[dict[str, Any]]] = {}
    data_date: str | None = None
    for row in reader:
        cleaned = {str(k or "").strip(): (str(v or "").strip()) for k, v in row.items()}
        symbol = cleaned.get("證券代號", "").strip().upper()
        if not symbol:
            continue
        if allowed_symbols is not None and symbol not in allowed_symbols:
            continue
        if allowed_symbols is None and not _SYMBOL_RE.fullmatch(symbol):
            continue
        raw_date = cleaned.get("資料日期")
        iso_date = _parse_iso_or_roc_date(raw_date)
        if iso_date and (data_date is None or iso_date > data_date):
            data_date = iso_date
        level = _parse_int(cleaned.get("持股分級"))
        holders = _parse_int(cleaned.get("人數"))
        shares = _parse_int(cleaned.get("股數"))
        pct = _parse_decimal(cleaned.get("占集保庫存數比例%"))
        if level is None:
            continue
        by_symbol.setdefault(symbol, []).append({
            "level": level,
            "holders": holders or 0,
            "shares": shares or 0,
            "pct": float(pct) if pct is not None else 0.0,
        })
    return data_date, by_symbol


def compute_tdcc_chips_v1(
    symbol_levels: Iterable[Mapping[str, Any]],
    *,
    data_date: str,
    previous_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate 15 TDCC holding tiers into 5 buckets and stealth-selling rule."""
    buckets = {
        "le_10": {"label": "10張以下(散戶)", "holders": 0, "shares": 0, "pct": Decimal("0")},
        "10_50": {"label": "10-50張", "holders": 0, "shares": 0, "pct": Decimal("0")},
        "50_400": {"label": "50-400張", "holders": 0, "shares": 0, "pct": Decimal("0")},
        "400_1000": {"label": "400-1000張(大戶)", "holders": 0, "shares": 0, "pct": Decimal("0")},
        "gt_1000": {"label": "1000張以上(超大戶)", "holders": 0, "shares": 0, "pct": Decimal("0")},
    }
    total_holders_17: int | None = None
    total_shares_17: int | None = None
    sum_holders = 0
    sum_shares = 0

    for item in symbol_levels:
        level = int(item.get("level") or 0)
        holders = int(item.get("holders") or 0)
        shares = int(item.get("shares") or 0)
        pct = _parse_decimal(item.get("pct")) or Decimal("0")
        if level == 17:
            total_holders_17 = holders
            total_shares_17 = shares
            continue
        bucket = _tdcc_bucket(level)
        if bucket is None:
            continue
        buckets[bucket]["holders"] += holders
        buckets[bucket]["shares"] += shares
        buckets[bucket]["pct"] += pct
        sum_holders += holders
        sum_shares += shares

    total_holders = total_holders_17 if total_holders_17 is not None and total_holders_17 > 0 else sum_holders
    total_shares = total_shares_17 if total_shares_17 is not None and total_shares_17 > 0 else sum_shares

    major_400_pct = _q2(buckets["400_1000"]["pct"] + buckets["gt_1000"]["pct"])
    major_1000_pct = _q2(buckets["gt_1000"]["pct"])
    retail_10_pct = _q2(buckets["le_10"]["pct"])

    history_map: dict[str, dict[str, Any]] = {}
    if isinstance(previous_payload, Mapping):
        for entry in previous_payload.get("history") or ():
            if isinstance(entry, Mapping) and entry.get("date"):
                d = str(entry["date"])[:10]
                history_map[d] = {
                    "date": d,
                    "major_400_pct": entry.get("major_400_pct"),
                    "major_1000_pct": entry.get("major_1000_pct"),
                    "retail_10_pct": entry.get("retail_10_pct"),
                    "total_holders": entry.get("total_holders"),
                }
    history_map[data_date] = {
        "date": data_date,
        "major_400_pct": major_400_pct,
        "major_1000_pct": major_1000_pct,
        "retail_10_pct": retail_10_pct,
        "total_holders": total_holders,
    }
    history = [history_map[k] for k in sorted(history_map.keys())][-12:]

    major_400_delta: float | None = None
    major_1000_delta: float | None = None
    retail_10_delta: float | None = None
    holders_delta: int | None = None
    previous_date: str | None = None

    if len(history) >= 2:
        prev = history[-2]
        previous_date = prev["date"]
        if major_400_pct is not None and prev.get("major_400_pct") is not None:
            major_400_delta = round(major_400_pct - float(prev["major_400_pct"]), 2)
        if major_1000_pct is not None and prev.get("major_1000_pct") is not None:
            major_1000_delta = round(major_1000_pct - float(prev["major_1000_pct"]), 2)
        if retail_10_pct is not None and prev.get("retail_10_pct") is not None:
            retail_10_delta = round(retail_10_pct - float(prev["retail_10_pct"]), 2)
        if total_holders is not None and prev.get("total_holders") is not None:
            holders_delta = int(total_holders) - int(prev["total_holders"])

        if major_400_delta is not None and retail_10_delta is not None:
            detected = (major_400_delta <= -0.3) and (retail_10_delta >= 0.2)
            stealth_selling = {
                "status": "detected" if detected else "not_detected",
                "detected": detected,
                "rule_version": "tdcc-stealth-v1",
                "criteria": "400張以上週變動 <= -0.3% 且 10張以下週變動 >= +0.2%",
                "previous_date": previous_date,
                "major_400_delta_pct": major_400_delta,
                "retail_10_delta_pct": retail_10_delta,
            }
        else:
            stealth_selling = {
                "status": "insufficient_history",
                "detected": False,
                "rule_version": "tdcc-stealth-v1",
                "criteria": "400張以上週變動 <= -0.3% 且 10張以下週變動 >= +0.2%",
                "previous_date": previous_date,
            }
    else:
        stealth_selling = {
            "status": "insufficient_history",
            "detected": False,
            "rule_version": "tdcc-stealth-v1",
            "criteria": "400張以上週變動 <= -0.3% 且 10張以下週變動 >= +0.2%",
            "previous_date": None,
        }

    return {
        "schema_version": "tdcc-chips.v1",
        "data_date": data_date,
        "previous_date": previous_date,
        "source_id": "tdcc",
        "total_holders": total_holders,
        "total_shares": total_shares,
        "holders_delta": holders_delta,
        "major_400_pct": major_400_pct,
        "major_1000_pct": major_1000_pct,
        "retail_10_pct": retail_10_pct,
        "major_400_delta_pct": major_400_delta,
        "major_1000_delta_pct": major_1000_delta,
        "retail_10_delta_pct": retail_10_delta,
        "stealth_selling": stealth_selling,
        "buckets": [
            {
                "key": key,
                "label": buckets[key]["label"],
                "holders": buckets[key]["holders"],
                "shares": buckets[key]["shares"],
                "pct": _q2(buckets[key]["pct"]),
            }
            for key in ("le_10", "10_50", "50_400", "400_1000", "gt_1000")
        ],
        "history": history,
    }


def _extract_conf_event(row: Mapping[str, Any], *, market: str, source_id: str) -> tuple[str, dict[str, Any]] | None:
    symbol = _clean_text(row.get("公司代號") if market == "TWSE" else row.get("SecuritiesCompanyCode"))
    if not symbol or not _SYMBOL_RE.fullmatch(symbol):
        return None
    subject = _clean_text(row.get("主旨 ") or row.get("主旨")) or ""
    clause = _clean_text(row.get("符合條款")) or ""
    body = _clean_text(row.get("說明")) or ""
    blob = f"{subject}\n{body}"
    is_conf = ("12" in clause and "第12款" in clause) or clause.strip() == "12" or "法人說明會" in blob or "法說會" in blob
    if not is_conf:
        return None

    conf_date: str | None = None
    m_date = _CONF_DATE_RE.search(body)
    if m_date:
        yr, mo, dy = int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3))
        if yr < 1911:
            yr += 1911
        try:
            conf_date = date(yr, mo, dy).isoformat()
        except ValueError:
            conf_date = None
    if not conf_date:
        conf_date = _parse_iso_or_roc_date(row.get("事實發生日"))
    if not conf_date:
        return None

    m_time = _CONF_TIME_RE.search(body)
    m_loc = _CONF_LOC_RE.search(body)
    announced_date = _parse_iso_or_roc_date(row.get("發言日期") or row.get("出表日期") or row.get("Date"))

    return symbol, {
        "conference_date": conf_date,
        "conference_time": _clean_text(m_time.group(1))[:60] if m_time and _clean_text(m_time.group(1)) else None,
        "location": _clean_text(m_loc.group(1))[:120] if m_loc and _clean_text(m_loc.group(1)) else None,
        "subject": subject[:140] or "法人說明會",
        "announced_date": announced_date,
        "clause": clause[:24] or "第12款",
        "source_id": source_id,
    }


def parse_investor_conferences(
    twse_rows: Iterable[Mapping[str, Any]],
    tpex_rows: Iterable[Mapping[str, Any]],
    *,
    as_of_date: str,
) -> dict[str, list[dict[str, Any]]]:
    """Extract Clause 12 investor-conference announcements from TWSE/TPEx material info."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in twse_rows or ():
        if not isinstance(row, Mapping):
            continue
        parsed = _extract_conf_event(row, market="TWSE", source_id="twse")
        if parsed:
            grouped.setdefault(parsed[0], []).append(parsed[1])
    for row in tpex_rows or ():
        if not isinstance(row, Mapping):
            continue
        parsed = _extract_conf_event(row, market="TPEX", source_id="tpex")
        if parsed:
            grouped.setdefault(parsed[0], []).append(parsed[1])
    return grouped


def merge_investor_conferences(
    existing_payload: Mapping[str, Any] | None,
    new_events: Iterable[Mapping[str, Any]],
    *,
    as_of_date: str,
) -> dict[str, Any]:
    """Deduplicate conference history, retaining past 180 days + upcoming (max 10)."""
    today = date.fromisoformat(as_of_date)
    dedup: dict[tuple[str, str], dict[str, Any]] = {}

    def _add(item: Mapping[str, Any]) -> None:
        cdate = _parse_iso_or_roc_date(item.get("conference_date"))
        if not cdate:
            return
        try:
            d = date.fromisoformat(cdate)
        except ValueError:
            return
        if (today - d).days > 180:
            return
        subj = str(item.get("subject") or "法人說明會")[:140]
        key = (cdate, subj[:40])
        dedup[key] = {
            "conference_date": cdate,
            "conference_time": item.get("conference_time"),
            "location": item.get("location"),
            "subject": subj,
            "announced_date": item.get("announced_date"),
            "clause": item.get("clause") or "第12款",
            "source_id": item.get("source_id") or "mops",
        }

    if isinstance(existing_payload, Mapping):
        for old in existing_payload.get("events") or ():
            if isinstance(old, Mapping):
                _add(old)
    for ev in new_events or ():
        if isinstance(ev, Mapping):
            _add(ev)

    events = sorted(dedup.values(), key=lambda x: (x["conference_date"], x["subject"]), reverse=False)
    # Prefer all upcoming plus the most recent past events up to 10 total.
    upcoming = [e for e in events if date.fromisoformat(e["conference_date"]) >= today]
    past = [e for e in events if date.fromisoformat(e["conference_date"]) < today]
    kept = sorted((past[-max(0, 10 - len(upcoming)):] if len(upcoming) < 10 else []) + upcoming[:10],
                  key=lambda x: x["conference_date"])

    next_conf = None
    if upcoming:
        nxt = upcoming[0]
        next_conf = {
            **nxt,
            "days_until": (date.fromisoformat(nxt["conference_date"]) - today).days,
        }

    return {
        "schema_version": "investor-conferences.v1",
        "as_of_date": as_of_date,
        "status": "available" if kept else "missing",
        "next_conference": next_conf,
        "events": kept,
        "source_note": "取自 TWSE/TPEx 每日重大訊息（第12款法人說明會公告）累積整理",
    }


def _extract_statement_key(row: Mapping[str, Any]) -> tuple[str, int, int] | None:
    symbol = _clean_text(row.get("公司代號") or row.get("SecuritiesCompanyCode"))
    if not symbol or not _SYMBOL_RE.fullmatch(symbol):
        return None
    year = _parse_int(row.get("年度") or row.get("Year"))
    quarter = _parse_int(row.get("季別") or row.get("Season"))
    if year is None or quarter is None or not 1 <= quarter <= 4:
        return None
    if year < 1911:
        year += 1911
    return symbol, year, quarter


def _pick_decimal(row: Mapping[str, Any], *keys: str) -> Decimal | None:
    for key in keys:
        if key in row:
            val = _parse_decimal(row.get(key))
            if val is not None:
                return val
    return None


def compute_financial_ratios_v1(
    income_rows: Iterable[Mapping[str, Any]],
    balance_rows: Iterable[Mapping[str, Any]],
    *,
    as_of_date: str,
    existing_by_symbol: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute profitability/leverage ratios from official TWSE/TPEx income + balance sheets."""
    income_map: dict[tuple[str, int, int], Mapping[str, Any]] = {}
    balance_map: dict[tuple[str, int, int], Mapping[str, Any]] = {}
    symbols: set[str] = set()

    for row in income_rows or ():
        if not isinstance(row, Mapping):
            continue
        k = _extract_statement_key(row)
        if k:
            income_map[k] = row
            symbols.add(k[0])
    for row in balance_rows or ():
        if not isinstance(row, Mapping):
            continue
        k = _extract_statement_key(row)
        if k:
            balance_map[k] = row
            symbols.add(k[0])

    keys_by_symbol: dict[str, list[tuple[int, int]]] = {}
    for sym, yr, q in set(income_map.keys()) | set(balance_map.keys()):
        keys_by_symbol.setdefault(sym, []).append((yr, q))

    out: dict[str, dict[str, Any]] = {}
    for sym in sorted(symbols):
        quarters_map: dict[str, dict[str, Any]] = {}
        existing = (existing_by_symbol or {}).get(sym)
        if isinstance(existing, Mapping):
            for entry in existing.get("quarters") or ():
                if isinstance(entry, Mapping) and entry.get("period"):
                    quarters_map[str(entry["period"])] = dict(entry)

        for yr, q in sorted(set(keys_by_symbol.get(sym, ()))):
            inc = income_map.get((sym, yr, q), {})
            bal = balance_map.get((sym, yr, q), {})
            revenue = _pick_decimal(inc, "營業收入", "淨收益", "收益")
            op_inc = _pick_decimal(inc, "營業利益（損失）", "營業利益")
            pretax = _pick_decimal(inc, "稅前淨利（淨損）", "繼續營業單位稅前淨利（淨損）", "繼續營業單位稅前損益")
            net_inc = _pick_decimal(inc, "本期淨利（淨損）", "繼續營業單位本期淨利（淨損）")
            net_parent = _pick_decimal(inc, "淨利（淨損）歸屬於母公司業主") or net_inc
            total_assets = _pick_decimal(bal, "資產總計")
            total_liab = _pick_decimal(bal, "負債總計")
            equity_parent = _pick_decimal(bal, "歸屬於母公司業主之權益合計") or _pick_decimal(bal, "權益總計")
            bvps = _pick_decimal(bal, "每股參考淨值")

            def _ratio(num: Decimal | None, den: Decimal | None, *, require_pos_den: bool = True) -> float | None:
                if num is None or den is None:
                    return None
                if require_pos_den and den <= 0:
                    return None
                if not require_pos_den and den == 0:
                    return None
                return _q2(num / den * Decimal("100"))

            roe_ytd = _ratio(net_parent, equity_parent)
            roa_ytd = _ratio(net_inc, total_assets)
            ann_factor = Decimal("4") / Decimal(str(q))
            roe_ann = _q2(Decimal(str(roe_ytd)) * ann_factor) if roe_ytd is not None else None
            roa_ann = _q2(Decimal(str(roa_ytd)) * ann_factor) if roa_ytd is not None else None

            period = f"{yr}Q{q}"
            quarters_map[period] = {
                "period": period,
                "fiscal_year": yr,
                "fiscal_quarter": q,
                "basis": "ytd_cumulative",
                "core_business_ratio_pct": _ratio(op_inc, pretax),
                "profit_margin_pct": _ratio(net_inc, revenue),
                "operating_margin_pct": _ratio(op_inc, revenue),
                "roe_ytd_pct": roe_ytd,
                "roe_annualized_pct": roe_ann,
                "roa_ytd_pct": roa_ytd,
                "roa_annualized_pct": roa_ann,
                "debt_ratio_pct": _ratio(total_liab, total_assets),
                "book_value_per_share": _q2(bvps),
            }

        quarters = [quarters_map[k] for k in sorted(quarters_map.keys())][-8:]
        if not quarters:
            continue
        out[sym] = {
            "schema_version": "financial-ratios.v1",
            "as_of_date": as_of_date,
            "status": "available",
            "latest": quarters[-1],
            "quarters": quarters,
            "basis_note": "官方 OpenAPI 財報累季口徑計算（分母 ≤ 0 或缺欄位時保留空值）；年化欄為累季線性換算參考",
        }
    return out


def _percentile_value(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        raise ValueError("empty percentile input")
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * p
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def compute_peer_pe_v1(
    valuations_by_symbol: Mapping[str, Mapping[str, Any]],
    profiles_by_symbol: Mapping[str, Mapping[str, Any]],
    *,
    as_of_date: str,
) -> dict[str, dict[str, Any]]:
    """Compute per-industry positive PE median/quartiles (peer_count >= 3)."""
    by_industry: dict[str, list[float]] = {}
    industry_names: dict[str, str | None] = {}
    for sym, prof in profiles_by_symbol.items():
        code = _clean_text(prof.get("industry_code"))
        if not code:
            continue
        industry_names[code] = _clean_text(prof.get("industry_name")) or TW_INDUSTRY_CODES.get(code)
        val = valuations_by_symbol.get(sym) or {}
        pe = _parse_decimal(val.get("pe_ratio"))
        if pe is not None and Decimal("0") < pe < Decimal("500"):
            by_industry.setdefault(code, []).append(float(pe))

    stats_by_ind: dict[str, dict[str, Any]] = {}
    for code, vals in by_industry.items():
        vals_sorted = sorted(vals)
        if len(vals_sorted) >= 3:
            stats_by_ind[code] = {
                "peer_count": len(vals_sorted),
                "peer_pe_median": round(float(median(vals_sorted)), 2),
                "peer_pe_p25": round(_percentile_value(vals_sorted, 0.25), 2),
                "peer_pe_p75": round(_percentile_value(vals_sorted, 0.75), 2),
            }
        else:
            stats_by_ind[code] = {
                "peer_count": len(vals_sorted),
                "peer_pe_median": None,
                "peer_pe_p25": None,
                "peer_pe_p75": None,
            }

    out: dict[str, dict[str, Any]] = {}
    for sym, prof in profiles_by_symbol.items():
        code = _clean_text(prof.get("industry_code"))
        val = valuations_by_symbol.get(sym) or {}
        sym_pe_dec = _parse_decimal(val.get("pe_ratio"))
        sym_pe = float(sym_pe_dec) if sym_pe_dec is not None and sym_pe_dec > 0 else None
        if not code or code not in stats_by_ind:
            out[sym] = {
                "schema_version": "peer-pe.v1",
                "as_of_date": as_of_date,
                "status": "insufficient_peers",
                "industry_code": code,
                "industry_name": _clean_text(prof.get("industry_name")) or (TW_INDUSTRY_CODES.get(code) if code else None),
                "peer_count": 0,
                "peer_pe_median": None,
                "peer_pe_p25": None,
                "peer_pe_p75": None,
                "symbol_pe": round(sym_pe, 2) if sym_pe is not None else None,
                "relative_to_peer_pct": None,
            }
            continue
        st = stats_by_ind[code]
        med = st["peer_pe_median"]
        rel = round((sym_pe / med - 1.0) * 100.0, 2) if sym_pe is not None and med is not None and med > 0 else None
        out[sym] = {
            "schema_version": "peer-pe.v1",
            "as_of_date": as_of_date,
            "status": "available" if med is not None else "insufficient_peers",
            "industry_code": code,
            "industry_name": industry_names.get(code),
            "peer_count": st["peer_count"],
            "peer_pe_median": med,
            "peer_pe_p25": st["peer_pe_p25"],
            "peer_pe_p75": st["peer_pe_p75"],
            "symbol_pe": round(sym_pe, 2) if sym_pe is not None else None,
            "relative_to_peer_pct": rel,
        }
    return out


def _midrank_percentiles(values_by_symbol: Mapping[str, float | None]) -> dict[str, float]:
    valid = [(sym, float(v)) for sym, v in values_by_symbol.items() if v is not None and math.isfinite(float(v))]
    n = len(valid)
    if n == 0:
        return {}
    if n == 1:
        return {valid[0][0]: 50.0}
    valid.sort(key=lambda kv: kv[1])
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and valid[j + 1][1] == valid[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0
        pct = avg_rank / (n - 1) * 100.0
        for k in range(i, j + 1):
            out[valid[k][0]] = round(pct, 2)
        i = j + 1
    return out


def _mean_if_enough(values: list[float | None], *, min_count: int = 2) -> float | None:
    present = [v for v in values if v is not None]
    if len(present) < min_count:
        return None
    return round(sum(present) / len(present), 1)


def compute_attributes_v1(
    market_inputs: Mapping[str, Mapping[str, Any]],
    peer_pe_map: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    as_of_date: str,
) -> dict[str, dict[str, Any]]:
    """Compute cross-sectional attribute scores v1 and short-term feature table."""
    peers = peer_pe_map or {}

    def _neg(v: Any) -> float | None:
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return -f if math.isfinite(f) else None

    def _flt(v: Any) -> float | None:
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) else None

    pct_maps = {
        "dt20": _midrank_percentiles({s: _flt(d.get("avg_day_trade_shares_20d")) for s, d in market_inputs.items()}),
        "vol20": _midrank_percentiles({s: _flt(d.get("avg_volume_shares_20d")) for s, d in market_inputs.items()}),
        "ret5": _midrank_percentiles({s: _flt(d.get("return_5d_pct")) for s, d in market_inputs.items()}),
        "amp": _midrank_percentiles({s: _flt(d.get("daily_amplitude_pct")) for s, d in market_inputs.items()}),
        "rev_yoy": _midrank_percentiles({s: _flt(d.get("revenue_yoy_pct")) for s, d in market_inputs.items()}),
        "eps_yoy": _midrank_percentiles({s: _flt(d.get("eps_yoy_pct")) for s, d in market_inputs.items()}),
        "rel_pe_inv": _midrank_percentiles({s: _neg((peers.get(s) or {}).get("relative_to_peer_pct")) for s in market_inputs}),
        "ret60": _midrank_percentiles({s: _flt(d.get("return_60d_pct")) for s, d in market_inputs.items()}),
        "dy": _midrank_percentiles({s: _flt(d.get("dividend_yield_percent")) for s, d in market_inputs.items()}),
        "eps_stab": _midrank_percentiles({s: _neg(d.get("eps_std_12q")) for s, d in market_inputs.items()}),
        "low_vol": _midrank_percentiles({s: _neg(d.get("volatility_20d_pct")) for s, d in market_inputs.items()}),
        "pb_inv": _midrank_percentiles({s: _neg(d.get("pb_ratio")) for s, d in market_inputs.items()}),
    }

    out: dict[str, dict[str, Any]] = {}
    cohort_size = len(market_inputs)
    for sym, d in market_inputs.items():
        short_term = _mean_if_enough([
            pct_maps["dt20"].get(sym),
            pct_maps["vol20"].get(sym),
            pct_maps["ret5"].get(sym),
            pct_maps["amp"].get(sym),
        ])
        swing = _mean_if_enough([
            pct_maps["rev_yoy"].get(sym),
            pct_maps["eps_yoy"].get(sym),
            pct_maps["rel_pe_inv"].get(sym),
            pct_maps["ret60"].get(sym),
        ])
        dividend = _mean_if_enough([
            pct_maps["dy"].get(sym),
            pct_maps["eps_stab"].get(sym),
            pct_maps["low_vol"].get(sym),
            pct_maps["pb_inv"].get(sym),
        ])
        out[sym] = {
            "schema_version": "attributes.v1",
            "as_of_date": as_of_date,
            "calculation_version": "attributes-percentile-v1",
            "cohort_size": cohort_size,
            "scores": {
                "short_term_score": short_term,
                "swing_value_score": swing,
                "dividend_score": dividend,
            },
            "short_term_features": {
                "avg_day_trade_shares_20d": _flt(d.get("avg_day_trade_shares_20d")),
                "avg_volume_shares_20d": _flt(d.get("avg_volume_shares_20d")),
                "return_5d_pct": _flt(d.get("return_5d_pct")),
                "daily_amplitude_pct": _flt(d.get("daily_amplitude_pct")),
                "volume_change_5d_pct": _flt(d.get("volume_change_5d_pct")),
            },
            "note": "全市場橫斷面百分位平均（自有規則 v1），至少需 2 項有效因子才計分。",
        }
    return out


def compute_bull_bear_v1(
    symbol_facts: Mapping[str, Any],
    peer_pe: Mapping[str, Any] | None = None,
    *,
    as_of_date: str,
) -> dict[str, Any]:
    """Evaluate 6 bullish + 6 bearish versioned deterministic rules (v1)."""
    peer = peer_pe or {}

    def _rule(rule_id: str, label: str, side: str, cond: bool | None, evidence: str | None) -> dict[str, Any]:
        status = "unavailable" if cond is None else ("matched" if cond else "not_matched")
        return {
            "id": rule_id,
            "label": label,
            "side": side,
            "status": status,
            "evidence": evidence,
        }

    f5 = symbol_facts.get("foreign_net_5d_shares")
    t5 = symbol_facts.get("trust_net_5d_shares")
    rev_yoy = symbol_facts.get("revenue_yoy_pct")
    close = symbol_facts.get("latest_close")
    ma20 = symbol_facts.get("ma20")
    rel_pe = peer.get("relative_to_peer_pct")
    dy = symbol_facts.get("dividend_yield_percent")
    margin_chg = symbol_facts.get("margin_balance_change_5d")
    ret5 = symbol_facts.get("return_5d_pct")
    sbl_chg = symbol_facts.get("sbl_short_change_5d")
    dt_ratio = symbol_facts.get("day_trade_ratio_pct")

    rules = [
        _rule("bull_foreign_5d", "外資近 5 日合計買超", "bull",
              None if f5 is None else f5 > 0,
              None if f5 is None else f"{int(round(f5 / 1000)):+,d} 張"),
        _rule("bull_trust_5d", "投信近 5 日合計買超", "bull",
              None if t5 is None else t5 > 0,
              None if t5 is None else f"{int(round(t5 / 1000)):+,d} 張"),
        _rule("bull_rev_yoy", "最新月營收年增為正", "bull",
              None if rev_yoy is None else rev_yoy > 0,
              None if rev_yoy is None else f"{rev_yoy:+.2f}%"),
        _rule("bull_above_ma20", "收盤價站上 20 日均線", "bull",
              None if close is None or ma20 is None else close > ma20,
              None if close is None or ma20 is None else f"收 {close:.2f} / MA20 {ma20:.2f}"),
        _rule("bull_pe_below_peer", "本益比低於同業中位數", "bull",
              None if rel_pe is None else rel_pe < 0,
              None if rel_pe is None else f"相對同業 {rel_pe:+.1f}%"),
        _rule("bull_yield_high", "殖利率達 4% 以上", "bull",
              None if dy is None else dy >= 4.0,
              None if dy is None else f"{dy:.2f}%"),
        _rule("bear_foreign_5d", "外資近 5 日合計賣超", "bear",
              None if f5 is None else f5 < 0,
              None if f5 is None else f"{int(round(f5 / 1000)):+,d} 張"),
        _rule("bear_rev_yoy_neg", "最新月營收年增轉負", "bear",
              None if rev_yoy is None else rev_yoy < 0,
              None if rev_yoy is None else f"{rev_yoy:+.2f}%"),
        _rule("bear_below_ma20", "收盤價跌破 20 日均線", "bear",
              None if close is None or ma20 is None else close < ma20,
              None if close is None or ma20 is None else f"收 {close:.2f} / MA20 {ma20:.2f}"),
        _rule("bear_margin_up_price_down", "融資 5 日增加且股價下跌", "bear",
              None if margin_chg is None or ret5 is None else (margin_chg > 0 and ret5 < 0),
              None if margin_chg is None or ret5 is None else f"融資 {margin_chg:+.0f} 張 / 5日 {ret5:+.2f}%"),
        _rule("bear_sbl_up", "借券賣出餘額 5 日增加", "bear",
              None if sbl_chg is None else sbl_chg > 0,
              None if sbl_chg is None else f"{int(round(sbl_chg / 1000)):+,d} 張"),
        _rule("bear_day_trade_hot", "當沖佔成交量逾 45%", "bear",
              None if dt_ratio is None else dt_ratio >= 45.0,
              None if dt_ratio is None else f"{dt_ratio:.1f}%"),
    ]

    bull_rules = [r for r in rules if r["side"] == "bull"]
    bear_rules = [r for r in rules if r["side"] == "bear"]
    return {
        "schema_version": "bull-bear.v1",
        "rule_version": "bull-bear-rules-v1",
        "as_of_date": as_of_date,
        "bull_matched": sum(1 for r in bull_rules if r["status"] == "matched"),
        "bull_evaluated": sum(1 for r in bull_rules if r["status"] != "unavailable"),
        "bull_total": len(bull_rules),
        "bear_matched": sum(1 for r in bear_rules if r["status"] == "matched"),
        "bear_evaluated": sum(1 for r in bear_rules if r["status"] != "unavailable"),
        "bear_total": len(bear_rules),
        "rules": rules,
    }
