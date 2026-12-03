"""FastAPI endpoint tests for Leadline with mocked external CMC & OpenRouter calls."""

from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
import pytest

from app.main import app, get_cmc_client
from app.config import Settings, get_settings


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


@pytest.fixture(autouse=True)
def _isolated_app_state():
    _reset_app_guards()
    app.dependency_overrides[get_cmc_client] = lambda: FakeCMCClient()
    app.dependency_overrides[get_settings] = _override_settings
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        _reset_app_guards()


class FakeCMCClient:
    """Deterministic test double for CMCClient."""

    async def health_check(self) -> dict:
        return {"cmc_configured": True, "cmc_reachable": True, "plan_name": "Startup"}

    async def get_top_tokens(self, limit: int = 100) -> tuple[list[dict], str]:
        return (
            [
                {
                    "cmc_id": 1,
                    "symbol": "BTC",
                    "name": "Bitcoin",
                    "rank": 1,
                    "platform_name": None,
                    "contract_address": None,
                },
                {
                    "cmc_id": 5426,
                    "symbol": "SOL",
                    "name": "Solana",
                    "rank": 5,
                    "platform_name": None,
                    "contract_address": None,
                },
            ],
            "GET /v1/cryptocurrency/listings/latest",
        )

    async def resolve_token_by_contract(self, address: str) -> tuple[dict, str]:
        return (
            {
                "cmc_id": 24478,
                "symbol": "PEPE",
                "name": "Pepe",
                "rank": 25,
                "platform_name": "Ethereum",
                "contract_address": address,
            },
            "GET /v2/cryptocurrency/info",
        )

    async def get_quote_latest(self, symbol: str, cmc_id: int | None = None) -> tuple[dict, str]:
        return (
            {
                "id": 5426,
                "name": "Solana",
                "symbol": symbol,
                "quote": {
                    "USD": {
                        "price": 180.0,
                        "percent_change_24h": 4.2,
                        "volume_24h": 3_200_000_000.0,
                        "market_cap": 85_000_000_000.0,
                    }
                },
            },
            "GET /v2/cryptocurrency/quotes/latest",
        )

    async def get_market_pairs_latest(
        self, symbol: str, limit: int = 25, cmc_id: int | None = None
    ) -> tuple[list[dict], str]:
        return (
            [
                {
                    "exchange": {"name": "Binance"},
                    "market_pair": f"{symbol}/USDT",
                    "quote": {
                        "USD": {
                            "price": 180.05,
                            "volume_24h": 800_000_000.0,
                            "depth_positive_two": 2_500_000.0,
                            "depth_negative_two": 2_400_000.0,
                        }
                    },
                }
            ],
            "GET /v2/cryptocurrency/market-pairs/latest",
        )

    async def get_dex_token_pools(
        self,
        symbol: str,
        network_slug: str | None = None,
        contract_address: str | None = None,
    ) -> tuple[list[dict], str]:
        return (
            [
                {
                    "name": f"{symbol}/USDC",
                    "base_asset_symbol": symbol,
                    "dex_slug": "raydium",
                    "network_slug": "solana",
                    "contract_address": "0xSOLPOOL",
                    "quote": [{"price": 180.25, "volume_24h": 150_000_000.0, "liquidity": 22_000_000.0}],
                }
            ],
            "GET /v4/dex/spot-pairs/latest",
        )

    async def get_ohlcv_historical(
        self,
        symbol: str,
        time_start: str,
        time_end: str,
        cmc_id: int | None = None,
        interval: str = "1d",
    ) -> tuple[list[dict], str]:
        start = datetime.strptime(time_start[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        end = datetime.strptime(time_end[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        step = timedelta(hours=1) if interval == "1h" else timedelta(days=1)
        count = 35 if interval == "1h" else max(5, min(35, (end - start).days))
        rows = []
        price = 120.0 if symbol != "BTC" else 60000.0
        for i in range(count):
            dt = (start + step * i).strftime("%Y-%m-%dT%H:%M:%SZ")
            price *= 1.005 if i % 3 != 0 else 0.992
            rows.append(
                {
                    "time_open": dt,
                    "quote": {
                        "USD": {
                            "open": price * 0.995,
                            "high": price * 1.02,
                            "low": price * 0.98,
                            "close": price,
                            "volume": 500_000_000.0,
                        }
                    },
                }
            )
        return rows, "GET /v5/cryptocurrency/ohlcv/historical"

    async def get_fear_greed_historical(self, limit: int = 500) -> tuple[dict[str, int], str]:
        return {"2026-09-01": 28, "2026-09-15": 76}, "GET /v3/fear-and-greed/historical"

    async def get_global_metrics_historical(self, time_start: str, time_end: str) -> tuple[dict[str, float], str]:
        return {"2026-09-01": 54.0}, "GET /v1/global-metrics/quotes/historical"


def _override_settings() -> Settings:
    return Settings(
        cmc_api_key="cmc-test",
        openrouter_api_key="",
        openrouter_model="inclusionai/ling-3.0-flash",
        cmc_base_url="https://pro-api.coinmarketcap.com",
        cmc_ws_url="wss://pro-stream.coinmarketcap.com/v1",
        openrouter_url="https://openrouter.ai/api/v1/chat/completions",
        cmc_cache_ttl_seconds=0,
    )


def test_api_routes_end_to_end() -> None:
    client = TestClient(app)

    home = client.get("/")
    assert home.status_code == 200
    assert "leadline" in home.text
    assert "cmc-status-text" not in home.text
    assert home.headers["X-Content-Type-Options"] == "nosniff"
    assert home.headers["X-Frame-Options"] == "DENY"
    assert home.headers["Referrer-Policy"] == "no-referrer"
    assert "Content-Security-Policy" in home.headers

    for asset_path in ("/static/app.js", "/static/styles.css", "/favicon.ico"):
        asset = client.get(asset_path)
        assert asset.status_code == 200

    top_tokens = client.get("/api/tokens/top?limit=100")
    assert top_tokens.status_code == 200
    assert top_tokens.headers["Cache-Control"] == "no-store"
    assert len(top_tokens.json()) == 2

    resolved = client.get("/api/tokens/resolve?q=0x6982508145454Ce325dDbE47a25d4ec3d2311933")
    assert resolved.status_code == 200
    assert resolved.json()["matched_by"] == "contract"
    assert resolved.json()["token"]["cmc_id"] == 24478

    blank_resolve = client.get("/api/tokens/resolve?q=%20%20%20")
    assert blank_resolve.status_code == 422

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.headers["Cache-Control"] == "no-store"
    h_cmc = health.json()["cmc"]
    assert h_cmc["cmc_configured"] is True
    assert h_cmc["cmc_reachable"] is True
    assert "credits_left" not in h_cmc
    assert "plan_name" not in h_cmc

    radar = client.post("/api/radar", json={"symbol": "SOL", "order_size_usd": 10000})
    assert radar.status_code == 200
    r_data = radar.json()
    assert r_data["best_cex"]["exchange_name"] == "Binance"
    assert r_data["best_dex"]["exchange_name"] == "raydium"
    assert r_data["cex_dex_spread_bps"] is not None

    bt = client.post(
        "/api/backtest",
        json={
            "symbol": "SOL",
            "time_start": "2026-09-01",
            "time_end": "2026-10-06",
            "initial_capital_usd": 10000,
            "strategy": "momentum_crossover",
            "execution_cost_bps": r_data["recommended_cost_bps"],
        },
    )
    assert bt.status_code == 200
    artifact = bt.json()
    assert len(artifact["passes"]) == 4
    assert artifact["ai_counterfactual_pass"] is not None
    oos = artifact["oos_validation"]
    assert oos["validation_mode"] == "out_of_sample_60_40"
    assert oos["in_sample_bars"] == 21
    assert oos["oos_bars"] == 14
    assert oos["oos_net_pass4_metrics"] is not None
    assert oos["oos_ai_pass5_metrics"] is not None
    assert oos["split_date"] == artifact["passes"][0]["equity_curve"][21]["date"]

    reimport = client.post("/api/simulation/validate", json=artifact)
    assert reimport.status_code == 200
    assert reimport.json()["symbol"] == "SOL"

    bt_csv = client.post(
        "/api/backtest",
        json={
            "symbol": "SOL",
            "time_start": "2026-09-01",
            "time_end": "2026-10-06",
            "initial_capital_usd": 10000,
            "strategy": "custom_csv",
            "execution_cost_bps": 15.0,
            "trades_csv": "entry_date,exit_date,side,size_usd\n2026-09-03,2026-09-12,LONG,5000\n",
        },
    )
    assert bt_csv.status_code == 200
    assert bt_csv.json()["oos_validation"]["validation_mode"] == "in_sample_short_window"

    bt_intraday = client.post(
        "/api/backtest",
        json={
            "symbol": "SOL",
            "time_start": "2026-10-01T00:00:00Z",
            "time_end": "2026-10-02T11:00:00Z",
            "interval": "1h",
            "initial_capital_usd": 10000,
            "strategy": "momentum_crossover",
            "execution_cost_bps": 15.0,
        },
    )
    assert bt_intraday.status_code == 200
    assert bt_intraday.json()["interval"] == "1h"

    bt_short = client.post(
        "/api/backtest",
        json={
            "symbol": "SOL",
            "time_start": "2026-10-01",
            "time_end": "2026-10-11",
            "initial_capital_usd": 10000,
            "strategy": "momentum_crossover",
            "execution_cost_bps": 15.0,
        },
    )
    assert bt_short.status_code == 200
    short_data = bt_short.json()
    assert short_data["oos_validation"]["validation_mode"] == "in_sample_short_window"
    assert any("Low sample size" in w for w in short_data["warnings"])

    bt_invalid_date = client.post(
        "/api/backtest",
        json={
            "symbol": "SOL",
            "time_start": "2026-02-30",
            "time_end": "2026-03-10",
            "initial_capital_usd": 10000,
            "strategy": "momentum_crossover",
            "execution_cost_bps": 15.0,
        },
    )
    assert bt_invalid_date.status_code == 422

    bt_reversed = client.post(
        "/api/backtest",
        json={
            "symbol": "SOL",
            "time_start": "2026-10-10",
            "time_end": "2026-10-01",
            "initial_capital_usd": 10000,
            "strategy": "momentum_crossover",
            "execution_cost_bps": 15.0,
        },
    )
    assert bt_reversed.status_code == 422

    bt_huge_span = client.post(
        "/api/backtest",
        json={
            "symbol": "SOL",
            "time_start": "2018-01-01",
            "time_end": "2026-01-01",
            "initial_capital_usd": 10000,
            "strategy": "momentum_crossover",
            "execution_cost_bps": 15.0,
        },
    )
    assert bt_huge_span.status_code == 422
    assert "1825" in bt_huge_span.json()["detail"]
