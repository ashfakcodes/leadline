"""Tests for guards (rate limiter, TTL cache, trusted proxy IP), strict schemas, config, and /ws/dex."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from starlette.websockets import WebSocketDisconnect

from app.config import _env_csv_set, _env_int, Settings, get_settings
from app.guards import SlidingWindowLimiter, TTLCache, client_ip_from_request
from app.main import app
from app.schemas import BacktestRequest, RadarRequest


def _reset_app_guards() -> None:
    for attr in (
        "radar_limiter",
        "backtest_limiter",
        "token_limiter",
        "ws_limiter",
        "backtest_cache",
        "ws_active_connections",
    ):
        if hasattr(app.state, attr):
            delattr(app.state, attr)


def test_sliding_window_limiter_enforces_429_and_evicts_clients() -> None:
    limiter = SlidingWindowLimiter(max_requests=2, window_seconds=60, max_clients=2)
    limiter.check("1.1.1.1", now=100.0)
    limiter.check("1.1.1.1", now=110.0)

    with pytest.raises(HTTPException) as exc:
        limiter.check("1.1.1.1", now=120.0)
    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) == 40

    # Window expires
    limiter.check("1.1.1.1", now=161.0)

    # Add second client and trigger max_clients eviction (stale "1.1.1.1" pruned at t=230)
    limiter.check("2.2.2.2", now=220.0)
    limiter.check("3.3.3.3", now=230.0)
    assert "1.1.1.1" not in limiter._hits
    assert set(limiter._hits.keys()) == {"2.2.2.2", "3.3.3.3"}

    # Evicts oldest active client when none are stale
    limiter.check("4.4.4.4", now=235.0)
    assert len(limiter._hits) == 2
    assert "2.2.2.2" not in limiter._hits


def test_ttl_cache_expiry_and_eviction() -> None:
    cache = TTLCache(ttl_seconds=30, max_entries=2)
    cache.set("a", 1, now=10.0)
    cache.set("b", 2, now=15.0)
    assert cache.get("a", now=39.0) == 1
    assert cache.get("a", now=40.0) is None

    # Fill to capacity and verify oldest active is evicted
    cache.set("a", 10, now=50.0)
    cache.set("c", 30, now=55.0)
    assert len(cache._store) == 2
    assert cache.get("b", now=55.0) is None
    assert cache.get("a", now=55.0) == 10


def test_client_ip_from_request_trusted_proxies() -> None:
    def make_req(peer: str, xff: str = "") -> SimpleNamespace:
        return SimpleNamespace(
            client=SimpleNamespace(host=peer),
            headers={"x-forwarded-for": xff} if xff else {},
        )

    # Untrusted peer cannot spoof X-Forwarded-For
    assert client_ip_from_request(make_req("198.51.100.7", "8.8.8.8")) == "198.51.100.7"

    # Trusted proxy walks right-to-left, skipping trusted proxies & invalid entries
    proxies = frozenset({"10.0.0.1", "10.0.0.2"})
    req = make_req("10.0.0.1", "9.9.9.9, bad_ip, 203.0.113.42, 10.0.0.2")
    assert client_ip_from_request(req, trusted_proxies=proxies) == "203.0.113.42"

    # Falls back to peer IP when all hops are invalid
    assert client_ip_from_request(make_req("10.0.0.1", "not_an_ip"), trusted_proxies=proxies) == "10.0.0.1"


def test_strict_model_rejects_nan_and_inf() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            RadarRequest(symbol="SOL", order_size_usd=bad)
        with pytest.raises(ValidationError):
            BacktestRequest(
                symbol="SOL",
                time_start="2026-09-01",
                time_end="2026-10-01",
                execution_cost_bps=bad,
            )


def test_config_env_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CMC_CACHE_TTL_SECONDS", "")
    assert _env_int("CMC_CACHE_TTL_SECONDS", 45, min_val=0) == 45
    monkeypatch.setenv("CMC_CACHE_TTL_SECONDS", "not-an-int")
    assert _env_int("CMC_CACHE_TTL_SECONDS", 45, min_val=0) == 45
    monkeypatch.setenv("CMC_CACHE_TTL_SECONDS", "-5")
    assert _env_int("CMC_CACHE_TTL_SECONDS", 45, min_val=0) == 0

    monkeypatch.setenv("WS_ALLOWED_ORIGINS", " https://A.Example , , http://localhost:8000 ")
    assert _env_csv_set("WS_ALLOWED_ORIGINS", lower=True) == frozenset(
        {"https://a.example", "http://localhost:8000"}
    )

    get_settings.cache_clear()
    try:
        monkeypatch.setenv("CMC_CACHE_TTL_SECONDS", "")
        settings = get_settings()
        assert settings.cmc_cache_ttl_seconds == 45
    finally:
        get_settings.cache_clear()


def _test_settings(cmc_key: str = "cmc-test-key") -> Settings:
    return Settings(
        cmc_api_key=cmc_key,
        openrouter_api_key="",
        openrouter_model="inclusionai/ling-3.0-flash",
        cmc_base_url="https://pro-api.coinmarketcap.com",
        cmc_ws_url="wss://pro-stream.coinmarketcap.com/v1",
        openrouter_url="https://openrouter.ai/api/v1/chat/completions",
        cmc_cache_ttl_seconds=0,
    )


def test_ws_dex_validation_and_relay() -> None:
    _reset_app_guards()
    app.dependency_overrides[get_settings] = lambda: _test_settings(cmc_key="")
    try:
        client = TestClient(app)

        # Missing CMC API key -> error frame + close 1008
        with client.websocket_connect("/ws/dex?network_slug=solana&pair_address=0xABC123") as ws:
            err = ws.receive_json()
            assert err["type"] == "error"
            assert "CMC_PRO_API_KEY" in err["message"]
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_text()
            assert exc.value.code == 1008

        # Invalid network_slug -> error frame + close 1008
        app.dependency_overrides[get_settings] = lambda: _test_settings(cmc_key="cmc-test-key")
        with client.websocket_connect("/ws/dex?network_slug=BAD_NET!&pair_address=0xABC123") as ws:
            err = ws.receive_json()
            assert err["type"] == "error"
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_text()
            assert exc.value.code == 1008

        # Disallowed Origin rejected before accept with 1008
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(
                "/ws/dex?network_slug=solana&pair_address=0xABC123",
                headers={"Origin": "https://evil.example"},
            ):
                pass
        assert exc.value.code == 1008

        # Mocked upstream relay decodes JSON text, binary bytes (incl. invalid UTF-8), and raw text
        class FakeUpstream:
            def __init__(self) -> None:
                self.sent: list[str] = []
                self._frames = iter(
                    [
                        json.dumps({"event": "swap", "px": 180.5}),
                        b'{"event":"liq","usd":500000}',
                        b"\xff\xfe",
                    ]
                )

            async def send(self, payload: str) -> None:
                self.sent.append(payload)

            def __aiter__(self):
                return self

            async def __anext__(self):
                try:
                    return next(self._frames)
                except StopIteration as stop:
                    raise StopAsyncIteration from stop

        class FakeConnectCtx:
            def __init__(self, upstream: FakeUpstream) -> None:
                self._upstream = upstream

            async def __aenter__(self) -> FakeUpstream:
                return self._upstream

            async def __aexit__(self, exc_type, exc, tb) -> bool:
                return False

        fake_upstream = FakeUpstream()
        with patch("app.ws_relay.websockets.connect", return_value=FakeConnectCtx(fake_upstream)):
            with client.websocket_connect("/ws/dex?network_slug=solana&pair_address=0xABC123") as ws:
                status_msg = ws.receive_json()
                assert status_msg["type"] == "status"
                assert "solana:0xABC123" in status_msg["message"]

                ev1 = ws.receive_json()
                assert ev1 == {"type": "event", "payload": {"event": "swap", "px": 180.5}}

                ev2 = ws.receive_json()
                assert ev2 == {"type": "event", "payload": {"event": "liq", "usd": 500000}}

                ev3 = ws.receive_json()
                assert ev3["type"] == "event"
                assert "raw" in ev3["payload"]

        assert len(fake_upstream.sent) == 1
        sub = json.loads(fake_upstream.sent[0])
        assert sub["method"] == "subscribe"
        assert "onchain@token_agg_event:solana:0xABC123" in sub["params"]
    finally:
        app.dependency_overrides.clear()
        _reset_app_guards()
