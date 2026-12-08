import io
import json
from urllib.parse import urlsplit

import pytest

from packages.taiwan_proxy import (
    PROXY_BODY_TRUNCATION_LIMIT,
    ProxyFetchError,
    fetch_bytes_via_proxy,
    proxy_base_url,
    should_use_official_proxy,
)


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self, amt: int | None = None) -> bytes:
        return self._buf.read() if amt is None else self._buf.read(amt)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _mock_opener(envelope: dict, *, calls: list[dict] | None = None):
    def _open(request, timeout=None):
        host = urlsplit(request.full_url).hostname
        if host == "metadata.google.internal":
            return _FakeResponse(b"fake-id-token")
        if calls is not None:
            calls.append(
                {
                    "url": request.full_url,
                    "auth": request.get_header("Authorization"),
                    "body": json.loads(request.data.decode("utf-8")),
                    "timeout": timeout,
                }
            )
        return _FakeResponse(json.dumps(envelope).encode("utf-8"))

    return _open


def test_should_use_official_proxy_gates_by_runtime_and_host(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("CLOUD_RUN_JOB", raising=False)
    monkeypatch.delenv("JANUS_EXCHANGE_PROXY_FORCE", raising=False)
    monkeypatch.setenv("JANUS_EXCHANGE_PROXY_ENABLED", "true")
    assert should_use_official_proxy("https://www.twse.com.tw/rwd/zh/fund/T86") is False

    monkeypatch.setenv("CLOUD_RUN_JOB", "janus-ingestion-core")
    assert should_use_official_proxy("https://www.twse.com.tw/rwd/zh/fund/T86") is True
    assert should_use_official_proxy("https://www.tpex.org.tw/www/zh-tw/margin/balance") is True
    assert should_use_official_proxy("https://api.finmindtrade.com/api/v4/data") is False
    assert should_use_official_proxy("http://www.twse.com.tw/rwd/zh/fund/T86") is False

    monkeypatch.setenv("JANUS_EXCHANGE_PROXY_ENABLED", "false")
    assert should_use_official_proxy("https://www.twse.com.tw/rwd/zh/fund/T86") is False


def test_proxy_base_url_rejects_unapproved_host(monkeypatch):
    monkeypatch.setenv("JANUS_SHIOAJI_PROXY_URL", "https://evil.example.com")
    with pytest.raises(ProxyFetchError):
        proxy_base_url()


def test_fetch_bytes_via_proxy_handles_json_and_bom():
    calls = []
    opener = _mock_opener(
        {"status": "success", "http_status": 200, "body": "\ufeff{\"ok\":1}"},
        calls=calls,
    )
    raw = fetch_bytes_via_proxy(
        "https://www.twse.com.tw/rwd/zh/fund/T86?response=json",
        timeout_seconds=12.0,
        require_json=True,
        opener=opener,
    )
    assert json.loads(raw.decode("utf-8-sig")) == {"ok": 1}
    assert calls[0]["url"].endswith("/fetch")
    assert calls[0]["auth"] == "Bearer fake-id-token"


def test_fetch_bytes_via_proxy_rejects_truncation_errors_and_bad_hosts():
    opener_trunc = _mock_opener(
        {"status": "success", "http_status": 200, "body": "[" + ("x" * PROXY_BODY_TRUNCATION_LIMIT)},
    )
    with pytest.raises(ProxyFetchError, match="truncated"):
        fetch_bytes_via_proxy("https://www.twse.com.tw/rwd/zh/fund/T86", opener=opener_trunc)

    opener_err = _mock_opener({"status": "upstream_error", "http_status": 307, "body": "redirect"})
    with pytest.raises(ProxyFetchError):
        fetch_bytes_via_proxy("https://www.twse.com.tw/rwd/zh/fund/T86", opener=opener_err)

    opener_html = _mock_opener({"status": "success", "http_status": 200, "body": "<html>rate limit</html>"})
    with pytest.raises(ProxyFetchError, match="non-JSON"):
        fetch_bytes_via_proxy(
            "https://www.twse.com.tw/rwd/zh/fund/T86",
            require_json=True,
            opener=opener_html,
        )

    with pytest.raises(ProxyFetchError, match="unapproved"):
        fetch_bytes_via_proxy("https://api.finmindtrade.com/api/v4/data", opener=_mock_opener({}))
