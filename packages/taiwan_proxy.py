"""Client helper for routing approved official Taiwan exchange reads through shioaji-quote-proxy."""
from __future__ import annotations

import json
import os
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

DEFAULT_SHIOAJI_PROXY_URL = "https://shioaji-quote-proxy-131494961796.asia-east1.run.app"
OFFICIAL_PROXY_HOSTS = frozenset({
    "www.twse.com.tw",
    "openapi.twse.com.tw",
    "isin.twse.com.tw",
    "mis.twse.com.tw",
    "mops.twse.com.tw",
    "www.tpex.org.tw",
    "www.taifex.com.tw",
})
PROXY_BODY_TRUNCATION_LIMIT = 1_999_990


class ProxyFetchError(RuntimeError):
    """Raised when the asia-east1 official exchange proxy cannot serve an upstream URL."""


def should_use_official_proxy(url: str) -> bool:
    """Return True only for allowlisted HTTPS official hosts inside Cloud Run or forced runs."""
    if os.getenv("JANUS_EXCHANGE_PROXY_ENABLED", "true").lower() != "true":
        return False
    in_cloud_runtime = bool(
        os.getenv("K_SERVICE")
        or os.getenv("CLOUD_RUN_JOB")
        or os.getenv("JANUS_EXCHANGE_PROXY_FORCE", "").lower() == "true"
    )
    if not in_cloud_runtime:
        return False
    parsed = urlsplit(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and host in OFFICIAL_PROXY_HOSTS and parsed.port in (None, 443)


def proxy_base_url() -> str:
    """Resolve and validate the pinned Cloud Run proxy base URL."""
    raw = os.getenv("JANUS_SHIOAJI_PROXY_URL", DEFAULT_SHIOAJI_PROXY_URL).strip().rstrip("/")
    parsed = urlsplit(raw)
    expected = urlsplit(DEFAULT_SHIOAJI_PROXY_URL)
    if parsed.scheme != "https" or parsed.hostname != expected.hostname or parsed.path not in ("", "/"):
        raise ProxyFetchError("unapproved exchange proxy endpoint")
    return raw


def proxy_identity_token(audience: str, *, opener=None) -> str:
    """Fetch a Cloud Run IAM identity token from the GCE metadata server."""
    actual_opener = urlopen if opener is None else opener
    endpoint = (
        "http://metadata.google.internal/computeMetadata/v1/instance/"
        "service-accounts/default/identity?" + urlencode({"audience": audience, "format": "full"})
    )
    request = Request(endpoint, headers={"Metadata-Flavor": "Google"})
    try:
        with actual_opener(request, timeout=2.0) as response:
            token = response.read(8192).decode("utf-8").strip()
    except Exception as exc:
        raise ProxyFetchError(f"exchange proxy identity token failed: {type(exc).__name__}") from exc
    if not token or len(token) >= 8192:
        raise ProxyFetchError("exchange proxy identity token unavailable")
    return token


def fetch_bytes_via_proxy(
    url: str,
    *,
    timeout_seconds: float = 20.0,
    require_json: bool = False,
    opener=None,
) -> bytes:
    """Fetch an allowlisted official exchange HTTPS URL through shioaji-quote-proxy /fetch."""
    actual_opener = urlopen if opener is None else opener
    parsed = urlsplit(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in OFFICIAL_PROXY_HOSTS or parsed.port not in (None, 443):
        raise ProxyFetchError(f"unapproved proxy upstream host: {host or 'empty'}")

    base_url = proxy_base_url()
    token = proxy_identity_token(base_url, opener=actual_opener)
    upstream_timeout = max(2.0, min(25.0, float(timeout_seconds)))
    request_timeout = max(float(timeout_seconds) + 5.0, 10.0)
    payload = json.dumps({"url": url, "timeout": upstream_timeout}).encode("utf-8")
    request = Request(
        base_url + "/fetch",
        data=payload,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with actual_opener(request, timeout=request_timeout) as response:
            raw_envelope = response.read(4_500_001)
    except Exception as exc:
        raise ProxyFetchError(f"exchange proxy request failed: {type(exc).__name__}") from exc

    if len(raw_envelope) > 4_500_000:
        raise ProxyFetchError("oversized exchange proxy response")
    try:
        envelope = json.loads(raw_envelope.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProxyFetchError("invalid exchange proxy envelope JSON") from exc

    if (
        not isinstance(envelope, dict)
        or envelope.get("status") != "success"
        or envelope.get("http_status") != 200
        or not isinstance(envelope.get("body"), str)
    ):
        http_status = envelope.get("http_status") if isinstance(envelope, dict) else None
        status = envelope.get("status") if isinstance(envelope, dict) else None
        raise ProxyFetchError(f"exchange proxy upstream failed (status={status}, http_status={http_status})")

    body = envelope["body"]
    if len(body) >= PROXY_BODY_TRUNCATION_LIMIT:
        raise ProxyFetchError("proxy response truncated at 2MB cap")

    raw = body.encode("utf-8")
    if require_json:
        trimmed = raw.lstrip(b"\xef\xbb\xbf").lstrip()
        if not trimmed or trimmed[:1] not in {b"[", b"{"}:
            raise ProxyFetchError("proxy upstream returned non-JSON payload")
    return raw
