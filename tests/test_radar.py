"""Unit tests for Leadline Radar calculations and CMCClient resilience."""

from __future__ import annotations

import asyncio
import json
import httpx
import pytest

from app.cmc_client import CMCAPIError, CMCClient, _parse_cmc_date
from app.config import Settings
from app.radar import (
    _estimate_slippage_bps,
    _extract_cex_venues,
    _extract_dex_venues,
    build_radar_snapshot,
)
from app.schemas import BacktestRequest, MAX_EXECUTION_COST_BPS, RadarRequest


def _settings(cache_ttl: int = 0) -> Settings:
    return Settings(
        cmc_api_key="cmc-test-key",
        openrouter_api_key="",
        openrouter_model="inclusionai/ling-3.0-flash",
        cmc_base_url="https://pro-api.coinmarketcap.com",
        cmc_ws_url="wss://pro-stream.coinmarketcap.com/v1",
        openrouter_url="https://openrouter.ai/api/v1/chat/completions",
        cmc_cache_ttl_seconds=cache_ttl,
    )


def test_estimate_slippage_bps_modes_and_cap() -> None:
    # Depth-based AMM / book impact
    assert _estimate_slippage_bps(10_000.0, 500_000.0, 0.0, is_dex=True) == pytest.approx(130.0)
    assert _estimate_slippage_bps(10_000.0, 500_000.0, 0.0, is_dex=False) == pytest.approx(110.0)
    # 2500 bps cap
    assert _estimate_slippage_bps(10_000_000.0, 100.0, 0.0, is_dex=True) == 2500.0
    # Volume-turnover fallback
    vol_slip = _estimate_slippage_bps(10_000.0, None, 10_000_000.0, is_dex=False)
    assert vol_slip == pytest.approx(10.0 + (10_000.0 / 200_000.0) * 10_000.0 * 0.25, abs=0.01)
    # Zero depth & zero volume fallback
    assert _estimate_slippage_bps(10_000.0, None, 0.0, is_dex=True) == 50.0
    assert _estimate_slippage_bps(10_000.0, None, 0.0, is_dex=False) == 15.0


def test_extract_cex_and_dex_venues_handles_nested_and_null_fields() -> None:
    cex_rows = [
        {
            "exchange": None,
            "market_pair": None,
            "quote": {"USD": {"price": 100.2, "volume_24h": 500_000.0, "depth_positive_two": 50_000.0, "depth_negative_two": 50_000.0}},
        },
        {"exchange": {"name": "NullUsd"}, "quote": {"USD": None}},
        {"exchange": {"name": "NaNRow"}, "quote": {"USD": {"price": float("nan")}}},
        {"exchange": {"name": "ZeroPx"}, "quote": {"USD": {"price": 0.0}}},
    ]
    cex = _extract_cex_venues(cex_rows, ref_price=100.0, order_size_usd=1_000.0)
    assert len(cex) == 1
    assert cex[0].exchange_name == "Unknown CEX"
    assert cex[0].pair == "SPOT"
    assert cex[0].liquidity_usd == 100_000.0

    dex_rows = [
        {
            "dex_slug": None,
            "dex_name": None,
            "name": None,
            "base_asset_symbol": "SOL",
            "network_slug": "solana",
            "contract_address": "pool1",
            "quote": [{"USD": {"price": 100.5, "volume_24h": 2_000_000.0, "liquidity": 400_000.0}}],
        },
        {
            "dex_slug": "uniswap-v3",
            "name": "SOL/USDC",
            "network_slug": "ethereum",
            "contract_address": "pool2",
            "quote": {"USD": {"price": 100.1, "volume_24h": 3_000_000.0, "liquidity": 900_000.0}},
        },
        {"dex_slug": "bad", "quote": [{"USD": None}]},
    ]
    dex = _extract_dex_venues(dex_rows, ref_price=100.0, order_size_usd=1_000.0)
    assert len(dex) == 2
    assert dex[0].exchange_name == "uniswap-v3"
    assert dex[1].exchange_name == "DEX Pool"
    assert dex[1].pair == "SOL/USD"


def test_build_radar_snapshot_network_mapping_and_contract_clear() -> None:
    calls: list[tuple[str, str | None, str | None]] = []

    class StubClient:
        async def get_quote_latest(self, symbol: str, cmc_id: int | None = None):
            return (
                {
                    "id": 1975,
                    "name": "Chainlink",
                    "symbol": "LINK",
                    "platform": {
                        "slug": "  Optimism-Ethereum ",
                        "token_address": "0xOP_TOKEN",
                    },
                    "quote": {"USD": {"price": 15.0, "percent_change_24h": 2.5, "volume_24h": 1e8, "market_cap": 9e9}},
                },
                "GET /v2/cryptocurrency/quotes/latest",
            )

        async def get_market_pairs_latest(self, symbol: str, limit: int = 25, cmc_id: int | None = None):
            return ([], "GET /v2/cryptocurrency/market-pairs/latest")

        async def get_dex_token_pools(
            self,
            symbol: str,
            network_slug: str | None = None,
            contract_address: str | None = None,
        ):
            calls.append((symbol, network_slug, contract_address))
            return ([], "GET /v4/dex/spot-pairs/latest")

    # Inheriting network from platform maps "Optimism-Ethereum" -> "optimism" and preserves contract_address
    resp_same = asyncio.run(build_radar_snapshot(StubClient(), RadarRequest(symbol="LINK", order_size_usd=5000)))
    assert calls[-1] == ("LINK", "optimism", "0xOP_TOKEN")
    assert any("No top-50 volume DEX spot pools matched" in w for w in resp_same.warnings)

    # Explicit network_slug override to another chain clears platform contract_address
    asyncio.run(
        build_radar_snapshot(
            StubClient(),
            RadarRequest(symbol="LINK", order_size_usd=5000, network_slug="arbitrum-one"),
        )
    )
    assert calls[-1] == ("LINK", "arbitrum", None)


def test_cmc_client_dex_base_only_keyless_fallback_and_cache_isolation() -> None:
    seen_requests: list[tuple[str, dict[str, str], bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        has_key = "X-CMC_PRO_API_KEY" in request.headers
        seen_requests.append((request.url.path, dict(request.url.params), has_key))

        if request.url.path == "/v4/dex/spot-pairs/latest":
            if "base_asset_contract_address" in request.url.params:
                return httpx.Response(400, json={"status": {"error_code": 400}})
            return httpx.Response(403, json={"status": {"error_code": 1006}})

        if request.url.path == "/public-api/v4/dex/spot-pairs/latest":
            assert not has_key
            return httpx.Response(
                200,
                json={
                    "status": {"error_code": 0},
                    "data": [
                        {
                            "name": "BONK/SOL",
                            "base_asset_symbol": "BONK",
                            "quote_asset_symbol": "SOL",
                            "base_asset_contract_address": "bonk_addr",
                            "quote_asset_contract_address": "0xTARGET",
                            "network_slug": "solana",
                            "contract_address": "pool_quote_side",
                        },
                        {
                            "name": "SOL/USDC",
                            "base_asset_symbol": "SOL",
                            "quote_asset_symbol": "USDC",
                            "base_asset_contract_address": "0xTARGET",
                            "quote_asset_contract_address": "usdc_addr",
                            "network_slug": "solana",
                            "contract_address": "pool_base_side",
                        },
                    ],
                },
            )

        if request.url.path == "/v1/cryptocurrency/listings/latest":
            return httpx.Response(
                200,
                json={
                    "status": {"error_code": 0},
                    "data": [{"id": 5426, "symbol": "SOL", "name": "Solana", "cmc_rank": 5}],
                },
            )

        return httpx.Response(404, json={"status": {"error_code": 404}})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            client = CMCClient(_settings(cache_ttl=60), http_client=http_client)
            pools, ep = await client.get_dex_token_pools(
                "SOL", network_slug="solana", contract_address="0xTARGET"
            )
            assert ep == "GET /public-api/v4/dex/spot-pairs/latest"
            assert len(pools) == 1
            assert pools[0]["contract_address"] == "pool_base_side"

            # Cache key must isolate send_api_key=True vs send_api_key=False
            await client._get("/v1/cryptocurrency/listings/latest", {"limit": 1}, send_api_key=True)
            await client._get("/v1/cryptocurrency/listings/latest", {"limit": 1}, send_api_key=False)
            listing_calls = [r for r in seen_requests if r[0] == "/v1/cryptocurrency/listings/latest"]
            assert len(listing_calls) == 2
            assert listing_calls[0][2] is True
            assert listing_calls[1][2] is False

    asyncio.run(run())


def test_cmc_client_quote_latest_propagates_auth_and_rate_limit() -> None:
    for code in (401, 429):
        def handler(_req: httpx.Request, status_code: int = code) -> httpx.Response:
            return httpx.Response(status_code, json={"status": {"error_code": 1001 if status_code == 401 else 1008}})

        async def run() -> None:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
                client = CMCClient(_settings(), http_client=http_client)
                with pytest.raises(CMCAPIError) as exc_info:
                    await client.get_quote_latest("SOL")
                assert exc_info.value.status_code == code

        asyncio.run(run())


def test_parse_cmc_date_epochs_and_offsets() -> None:
    assert _parse_cmc_date(1727740800) == "2024-10-01"
    assert _parse_cmc_date(1727740800000) == "2024-10-01"
    assert _parse_cmc_date("1727740800000") == "2024-10-01"
    assert _parse_cmc_date("2026-10-01T22:00:00-05:00") == "2026-10-02"
    assert _parse_cmc_date(-10) is None
    assert _parse_cmc_date(True) is None


def test_ohlcv_and_quote_fall_through_plan_403_to_supported_version() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/cryptocurrency/quotes/latest":
            return httpx.Response(403, json={"status": {"error_code": 1006, "error_message": "Plan upgrade required"}})
        if request.url.path == "/v1/cryptocurrency/quotes/latest":
            return httpx.Response(
                200,
                json={"status": {"error_code": 0}, "data": {"SOL": {"id": 5426, "symbol": "SOL", "name": "Solana"}}},
            )
        if request.url.path in ("/v5/cryptocurrency/ohlcv/historical", "/v2/cryptocurrency/ohlcv/historical"):
            return httpx.Response(403, json={"status": {"error_code": 1006, "error_message": "Plan upgrade required"}})
        if request.url.path == "/v3/cryptocurrency/quotes/historical":
            return httpx.Response(
                200,
                json={
                    "status": {"error_code": 0},
                    "data": {"5426": {"quotes": [{"timestamp": "2026-10-01T00:00:00Z", "quote": {"USD": {"price": 150.0}}}]}},
                },
            )
        return httpx.Response(404, json={"status": {"error_code": 404}})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            client = CMCClient(_settings(), http_client=http_client)
            q_entry, q_ep = await client.get_quote_latest("SOL")
            assert q_ep == "GET /v1/cryptocurrency/quotes/latest"
            assert q_entry["id"] == 5426

            rows, ohlcv_ep = await client.get_ohlcv_historical("SOL", "2026-10-01", "2026-10-02")
            assert ohlcv_ep == "GET /v3/cryptocurrency/quotes/historical"
            assert len(rows) == 1

    asyncio.run(run())


def test_cmc_client_accepts_string_zero_error_code_for_fear_and_greed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/fear-and-greed/historical":
            return httpx.Response(
                200,
                json={
                    "status": {"error_code": "0", "error_message": "SUCCESS"},
                    "data": [{"timestamp": "1727740800", "value": 42}],
                },
            )
        return httpx.Response(404, json={"status": {"error_code": 404}})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            client = CMCClient(_settings(), http_client=http_client)
            fg_map, ep = await client.get_fear_greed_historical(limit=10)
            assert ep == "GET /v3/fear-and-greed/historical"
            assert fg_map == {"2024-10-01": 42}

    asyncio.run(run())


def test_cmc_startup_plan_cex_exchange_fallback_and_dex_slug() -> None:
    seen_dex_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/cryptocurrency/market-pairs/latest":
            return httpx.Response(
                403,
                json={"status": {"error_code": 1006, "error_message": "Your API Key subscription plan doesn't support this endpoint."}},
            )
        if request.url.path == "/v1/exchange/market-pairs/latest":
            slug = request.url.params.get("slug", "")
            if slug == "binance":
                return httpx.Response(
                    200,
                    json={
                        "status": {"error_code": 0},
                        "data": {
                            "id": 270,
                            "name": "Binance",
                            "slug": "binance",
                            "market_pairs": [
                                {
                                    "market_pair": "SOL/USDT",
                                    "market_pair_base": {"currency_id": 5426, "currency_symbol": "SOL"},
                                    "depth_positive_two": 1_200_000.0,
                                    "depth_negative_two": 1_100_000.0,
                                    "quote": {"USD": {"price": 180.1, "volume_24h": 450_000_000.0}},
                                }
                            ],
                        },
                    },
                )
            return httpx.Response(200, json={"status": {"error_code": 0}, "data": {"name": slug, "market_pairs": []}})

        if request.url.path == "/v4/dex/spot-pairs/latest":
            params = dict(request.url.params)
            seen_dex_params.append(params)
            assert params.get("dex_slug")
            return httpx.Response(
                200,
                json={
                    "status": {"error_code": 0},
                    "data": [
                        {
                            "name": "SOL/USDC",
                            "base_asset_symbol": "SOL",
                            "dex_slug": params["dex_slug"],
                            "network_slug": params["network_slug"],
                            "contract_address": f"pool_{params['dex_slug']}",
                            "quote": [{"price": 180.3, "volume_24h": 80_000_000.0, "liquidity": 12_000_000.0}],
                        }
                    ],
                },
            )
        return httpx.Response(404, json={"status": {"error_code": 404}})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            client = CMCClient(_settings(), http_client=http_client)
            cex_rows, cex_ep = await client.get_market_pairs_latest("SOL", cmc_id=5426)
            assert cex_ep == "GET /v1/exchange/market-pairs/latest"
            assert len(cex_rows) == 1
            venues = _extract_cex_venues(cex_rows, ref_price=180.0, order_size_usd=10_000.0)
            assert venues[0].exchange_name == "Binance"
            assert venues[0].liquidity_usd == 2_300_000.0

            dex_rows, dex_ep = await client.get_dex_token_pools("SOL")
            assert dex_ep == "GET /v4/dex/spot-pairs/latest"
            assert len(dex_rows) >= 1
            assert all("dex_slug" in p for p in seen_dex_params)

    asyncio.run(run())


def test_cmc_public_cex_orderbook_fallback_when_cmc_pairs_403() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == "pro-api.coinmarketcap.com":
            return httpx.Response(
                403,
                json={"status": {"error_code": 1006, "error_message": "Your API Key subscription plan doesn't support this endpoint."}},
            )
        if host == "data-api.binance.vision" and path == "/api/v3/ticker/24hr":
            return httpx.Response(200, json={"lastPrice": "180.0", "quoteVolume": "250000000"})
        if host == "data-api.binance.vision" and path == "/api/v3/depth":
            return httpx.Response(
                200,
                json={
                    "bids": [["179.5", "100"], ["170.0", "500"]],
                    "asks": [["180.5", "120"], ["195.0", "500"]],
                },
            )
        if host == "api.exchange.coinbase.com" and path.endswith("/ticker"):
            return httpx.Response(200, json={"price": "180.2", "volume": "500000"})
        if host == "api.exchange.coinbase.com" and path.endswith("/book"):
            return httpx.Response(200, json={"bids": [["179.8", "50", 1]], "asks": [["180.4", "60", 1]]})
        return httpx.Response(404, json={})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            client = CMCClient(_settings(), http_client=http_client)
            cex_rows, cex_ep = await client.get_market_pairs_latest("SOL")
            assert cex_ep == "GET public-cex-orderbooks (Binance/Coinbase/OKX/Kraken)"
            assert len(cex_rows) == 2
            venues = _extract_cex_venues(cex_rows, ref_price=180.1, order_size_usd=10_000.0)
            binance_v = next(v for v in venues if v.exchange_name == "Binance")
            # +/-2% excludes 170.0 (<176.4) and 195.0 (>183.6)
            assert binance_v.liquidity_usd == pytest.approx(179.5 * 100 + 180.5 * 120, abs=0.05)

    asyncio.run(run())


def test_cmc_dex_wrapped_alias_and_dexscreener_fallback() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "pro-api.coinmarketcap.com":
            if request.url.path == "/v4/dex/networks/list":
                return httpx.Response(200, json={"status": {"error_code": 0}, "data": [{"network_slug": "bsc"}]})
            return httpx.Response(400, json={"status": {"error_code": 400, "error_message": "The network is not supported."}})
        if request.url.host == "api.dexscreener.com":
            return httpx.Response(
                200,
                json={
                    "pairs": [
                        {
                            "chainId": "bsc",
                            "dexId": "pancakeswap",
                            "pairAddress": "0xWBNB_PAIR",
                            "baseToken": {"symbol": "WBNB", "address": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"},
                            "quoteToken": {"symbol": "USDT"},
                            "priceUsd": "560.8",
                            "volume": {"h24": 12_000_000.0},
                            "liquidity": {"usd": 4_500_000.0},
                        },
                        {
                            "chainId": "bsc",
                            "dexId": "pancakeswap",
                            "pairAddress": "0xMEME_WBNB",
                            "baseToken": {"symbol": "MEME", "address": "0xmeme"},
                            "quoteToken": {"symbol": "WBNB"},
                            "priceUsd": "0.001",
                            "volume": {"h24": 99_000_000.0},
                            "liquidity": {"usd": 9_000_000.0},
                        },
                    ]
                },
            )
        return httpx.Response(404, json={})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            client = CMCClient(_settings(), http_client=http_client)
            pools, ep = await client.get_dex_token_pools("BNB")
            assert ep == "GET dexscreener-public-dex"
            assert len(pools) == 1
            assert pools[0]["contract_address"] == "0xWBNB_PAIR"
            venues = _extract_dex_venues(pools, ref_price=560.5, order_size_usd=10_000.0)
            assert venues[0].exchange_name == "pancakeswap"
            assert venues[0].liquidity_usd == 4_500_000.0

    asyncio.run(run())


def test_malformed_and_non_finite_dexscreener_and_radar_fields_do_not_crash() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "pro-api.coinmarketcap.com":
            return httpx.Response(400, json={"status": {"error_code": 400, "error_message": "unsupported"}})
        if request.url.host == "api.dexscreener.com":
            return httpx.Response(
                200,
                json={
                    "pairs": [
                        {
                            "chainId": "bsc",
                            "dexId": "pancakeswap",
                            "pairAddress": "0xBAD_TYPES",
                            "baseToken": {"symbol": "BNB", "address": "0x1"},
                            "quoteToken": {"symbol": "USDT"},
                            "priceUsd": "100.0",
                            "liquidity": "not-a-dict",
                            "volume": ["bad"],
                        },
                        {
                            "chainId": "bsc",
                            "dexId": "pancakeswap",
                            "pairAddress": "0xNAN_LIQ",
                            "baseToken": {"symbol": "BNB", "address": "0x1"},
                            "quoteToken": {"symbol": "USDT"},
                            "priceUsd": "100.0",
                            "liquidity": {"usd": "NaN"},
                            "volume": {"h24": "inf"},
                        },
                        {
                            "chainId": "bsc",
                            "dexId": "pancakeswap",
                            "pairAddress": "0xGOOD",
                            "baseToken": {"symbol": "BNB", "address": "0x1"},
                            "quoteToken": {"symbol": "USDC"},
                            "priceUsd": "560.0",
                            "liquidity": {"usd": "250000"},
                            "volume": {"h24": "900000"},
                        },
                    ]
                },
            )
        return httpx.Response(404, json={})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            client = CMCClient(_settings(), http_client=http_client)
            pools, _ = await client.get_dex_token_pools("BNB")
            assert [p["contract_address"] for p in pools] == ["0xGOOD"]

    asyncio.run(run())

    bad_cex = _extract_cex_venues(
        [
            {
                "exchange": {"name": "Odd"},
                "market_pair": "SOL/USD",
                "quote": {
                    "USD": {
                        "price": "180.0",
                        "volume_24h": "not-a-num",
                        "depth_positive_two": "NaN",
                        "depth_negative_two": "50000",
                    }
                },
            },
            {
                "exchange": {"name": "InfPx"},
                "quote": {"USD": {"price": "inf"}},
            },
        ],
        ref_price=180.0,
        order_size_usd=1000.0,
    )
    assert len(bad_cex) == 1
    assert bad_cex[0].volume_24h_usd == 0.0
    assert bad_cex[0].liquidity_usd is None

    bad_dex = _extract_dex_venues(
        [
            {
                "dex_slug": "raydium",
                "name": "SOL/USDC",
                "network_slug": "solana",
                "contract_address": "pool1",
                "quote": [{"price": "180.0", "volume_24h": "inf", "liquidity": "bad"}],
            }
        ],
        ref_price=180.0,
        order_size_usd=1000.0,
    )
    assert len(bad_dex) == 1
    assert bad_dex[0].volume_24h_usd == 0.0
    assert bad_dex[0].liquidity_usd is None

    class NonFiniteStub:
        async def get_quote_latest(self, symbol: str, cmc_id: int | None = None):
            return (
                {
                    "id": 5426,
                    "name": "Solana",
                    "symbol": symbol,
                    "quote": {
                        "USD": {
                            "price": "NaN",
                            "percent_change_24h": "bad",
                            "volume_24h": float("inf"),
                            "market_cap": "-100",
                        }
                    },
                },
                "GET /v2/cryptocurrency/quotes/latest",
            )

        async def get_market_pairs_latest(self, symbol: str, limit: int = 25, cmc_id: int | None = None):
            return ([], "GET /v2/cryptocurrency/market-pairs/latest")

        async def get_dex_token_pools(self, symbol: str, network_slug=None, contract_address=None):
            return ([], "GET /v4/dex/spot-pairs/latest")

    snap = asyncio.run(build_radar_snapshot(NonFiniteStub(), RadarRequest(symbol="SOL", order_size_usd=5000)))
    assert snap.reference_price_usd == 0.0
    assert snap.change_24h_pct == 0.0
    assert snap.volume_24h_usd == 0.0
    assert snap.market_cap_usd == 0.0


def test_recommended_cost_bps_clamped_to_backtest_max() -> None:
    class ExtremeSlippageStub:
        async def get_quote_latest(self, symbol: str, cmc_id: int | None = None):
            return (
                {
                    "id": 5426,
                    "name": "Solana",
                    "symbol": symbol,
                    "quote": {"USD": {"price": 100.0, "percent_change_24h": 1.0, "volume_24h": 1e6, "market_cap": 1e9}},
                },
                "GET /v2/cryptocurrency/quotes/latest",
            )

        async def get_market_pairs_latest(self, symbol: str, limit: int = 25, cmc_id: int | None = None):
            return (
                [
                    {
                        "exchange": {"name": "ThinCEX"},
                        "market_pair": f"{symbol}/USDT",
                        "quote": {
                            "USD": {
                                "price": 103.0,  # +300 bps spread + 2500 bps slippage = 2800 bps
                                "volume_24h": 50_000.0,
                                "depth_positive_two": 50.0,
                                "depth_negative_two": 50.0,
                            }
                        },
                    }
                ],
                "GET /v2/cryptocurrency/market-pairs/latest",
            )

        async def get_dex_token_pools(self, symbol: str, network_slug=None, contract_address=None):
            return ([], "GET /v4/dex/spot-pairs/latest")

    snap = asyncio.run(
        build_radar_snapshot(ExtremeSlippageStub(), RadarRequest(symbol="SOL", order_size_usd=100_000.0))
    )
    assert snap.venues[0].est_total_cost_bps > MAX_EXECUTION_COST_BPS
    assert snap.recommended_cost_bps == MAX_EXECUTION_COST_BPS
    assert any("capped" in w for w in snap.warnings)
    # Must pass BacktestRequest Pydantic validation without HTTP 422
    bt_req = BacktestRequest(
        symbol=snap.symbol,
        time_start="2026-09-01",
        time_end="2026-10-01",
        execution_cost_bps=snap.recommended_cost_bps,
    )
    assert bt_req.execution_cost_bps == MAX_EXECUTION_COST_BPS
