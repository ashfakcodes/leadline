"""Unit tests for rate limiting, TTL caching, multi-network DEX fan-out, and sample JSON."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
import pytest

from app.cmc_client import CMCAPIError, CMCClient
from app.config import Settings
from app.guards import SlidingWindowLimiter, TTLCache
from app.schemas import SimulationArtifact


def test_sliding_window_limiter_enforces_and_expires() -> None:
    limiter = SlidingWindowLimiter(max_requests=2, window_seconds=10)
    limiter.check("1.2.3.4", now=100.0)
    limiter.check("1.2.3.4", now=105.0)
    with pytest.raises(HTTPException) as exc:
        limiter.check("1.2.3.4", now=108.0)
    assert exc.value.status_code == 429

    # Different IP is unaffected; original IP clears once window slides past t=100
    limiter.check("5.6.7.8", now=108.0)
    limiter.check("1.2.3.4", now=111.0)


def test_ttl_cache_expires_and_evicts() -> None:
    cache = TTLCache(ttl_seconds=10, max_entries=2)
    cache.set("a", 1, now=100.0)
    assert cache.get("a", now=105.0) == 1
    assert cache.get("a", now=110.0) is None

    cache.set("b", 2, now=111.0)
    cache.set("c", 3, now=112.0)
    cache.set("d", 4, now=113.0)
    assert cache.get("b", now=114.0) is None
    assert cache.get("d", now=114.0) == 4


def test_dex_pools_keyless_fallback_and_dedup() -> None:
    settings = Settings(
        cmc_api_key="test-key",
        openrouter_api_key="",
        openrouter_model="inclusionai/ling-3.0-flash",
        cmc_base_url="https://pro-api.coinmarketcap.com",
        cmc_ws_url="wss://pro-stream.coinmarketcap.com/v1",
        openrouter_url="https://openrouter.ai/api/v1/chat/completions",
        cmc_cache_ttl_seconds=0,
    )
    client = CMCClient(settings)

    async def fake_get(path: str, params: dict | None = None, use_cache: bool = True, send_api_key: bool = True):
        if path == "/v4/dex/spot-pairs/latest":
            raise CMCAPIError(403, "Plan excludes this endpoint", path)
        if path == "/v4/dex/networks/list":
            return {"data": [{"network_slug": n} for n in ("solana", "ethereum", "base", "bsc")]}
        return {
            "data": [
                {
                    "name": "JUP/USDC",
                    "base_asset_symbol": "JUP",
                    "network_slug": (params or {}).get("network_slug", "solana"),
                    "contract_address": "0xPOOL1",
                    "quote": [{"price": 1.1, "volume_24h": 500000.0, "liquidity": 250000.0}],
                }
            ]
        }

    with patch.object(client, "_get", new=AsyncMock(side_effect=fake_get)):
        rows, ep = asyncio.run(client.get_dex_token_pools("JUP"))

    assert ep == "GET /public-api/v4/dex/spot-pairs/latest"
    assert len(rows) == 4  # solana, ethereum, base, bsc distinct pools


def test_sample_json_artifact_validates() -> None:
    sample_path = Path(__file__).resolve().parent.parent / "examples" / "leadline-sample-sol.json"
    payload = json.loads(sample_path.read_text(encoding="utf-8"))
    artifact = SimulationArtifact.model_validate(payload)
    assert artifact.schema_version == "1.0"
    assert artifact.symbol == "SOL"
