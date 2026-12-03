"""Async CoinMarketCap Pro API client with short-TTL caching."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import math
import re
from typing import Any
import httpx

from app.config import Settings
from app.guards import TTLCache


def safe_float(value: Any, default: float = 0.0) -> float:
    """Parse finite numeric values safely, returning default on null, malformed, or NaN/Inf."""
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


class CMCAPIError(Exception):
    """Raised when CoinMarketCap API rejects or fails a request."""

    def __init__(self, status_code: int, message: str, endpoint: str = "") -> None:
        self.status_code = status_code
        self.message = message
        self.endpoint = endpoint
        super().__init__(f"CMC API error ({status_code}) on {endpoint}: {message}")


def _unwrap_symbol_entry(data: Any, symbol: str, cmc_id: int | None = None) -> dict[str, Any]:
    """Handle CMC v2/v3 responses where `data` may be keyed by ID or symbol."""
    if not isinstance(data, dict):
        return {}
    entry = None
    if cmc_id is not None:
        entry = data.get(str(cmc_id))
    if entry is None:
        entry = data.get(symbol.upper()) or data.get(symbol)
    if isinstance(entry, list):
        return entry[0] if entry else {}
    if isinstance(entry, dict):
        return entry
    # Fallback: first value in data dict
    for val in data.values():
        if isinstance(val, list) and val:
            return val[0]
        if isinstance(val, dict):
            return val
    return {}


def parse_token_option(
    entry: dict[str, Any],
    fallback_symbol: str = "",
    fallback_address: str | None = None,
) -> dict[str, Any]:
    """Normalize a CMC cryptocurrency entry into TokenOption fields."""
    plat = entry.get("platform") or {}
    plat_dict = plat if isinstance(plat, dict) else {}
    return {
        "cmc_id": int(entry["id"]),
        "symbol": str(entry.get("symbol") or fallback_symbol).upper(),
        "name": str(entry.get("name") or fallback_symbol),
        "rank": entry.get("cmc_rank"),
        "platform_name": plat_dict.get("name"),
        "contract_address": plat_dict.get("token_address") or fallback_address,
    }


def _parse_cmc_error_code(error_code: Any) -> int:
    """Parse CMC `status.error_code` (which v3/v4 endpoints may return as `'0'`)."""
    if error_code is None or error_code == "":
        return 0
    if isinstance(error_code, bool):
        return 1 if error_code else 0
    try:
        return int(error_code)
    except (TypeError, ValueError):
        return -1


def _map_cmc_error_code(error_code: Any, http_status: int) -> int:
    """Map CMC `status.error_code` values to semantic HTTP status codes."""
    code = _parse_cmc_error_code(error_code)
    if code in (1001, 1002):
        return 401
    if code == 1006:
        return 403
    if code in (1008, 1009, 1010, 1011):
        return 429
    return http_status if http_status >= 400 else 400


TOP_CEX_EXCHANGES: tuple[str, ...] = (
    "binance",
    "coinbase-exchange",
    "bybit",
    "okx",
    "kraken",
)

NETWORK_DEX_SLUGS: dict[str, tuple[str, ...]] = {
    "solana": ("raydium", "orca"),
    "ethereum": ("uniswap-v3", "uniswap-v2"),
    "base": ("uniswap-v3", "aerodrome-slipstream"),
    "bsc": ("pancakeswap-v3", "pancakeswap-v3-bsc"),
    "arbitrum": ("uniswap-v3", "camelot-v3"),
    "polygon": ("uniswap-v3", "quickswap-v3"),
    "avalanche": ("trader-joe-v2", "uniswap-v3"),
    "optimism": ("uniswap-v3", "velodrome-v2"),
}

NATIVE_DEX_SYMBOLS: dict[str, set[str]] = {
    "SOL": {"SOL", "WSOL"},
    "ETH": {"ETH", "WETH"},
    "BNB": {"BNB", "WBNB"},
    "AVAX": {"AVAX", "WAVAX"},
    "MATIC": {"MATIC", "WMATIC", "POL", "WPOL"},
    "POL": {"POL", "WPOL", "MATIC", "WMATIC"},
}

NATIVE_WRAPPED_CONTRACTS: dict[str, str] = {
    "SOL": "So11111111111111111111111111111111111111112",
    "ETH": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
    "BNB": "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c",
}


def _compute_book_depth_2pct(
    bids: Any, asks: Any, mid_price: float
) -> tuple[float | None, float | None]:
    """Compute +/-2% USD orderbook depth from L2 [price, size, ...] levels."""
    if mid_price <= 0:
        return None, None
    pos_depth = 0.0
    neg_depth = 0.0
    has_asks = False
    has_bids = False
    if isinstance(asks, list):
        ask_cap = mid_price * 1.02
        for level in asks:
            if not isinstance(level, (list, tuple)) or len(level) < 2:
                continue
            px = safe_float(level[0])
            qty = safe_float(level[1])
            if px > 0 and qty > 0 and px <= ask_cap:
                pos_depth += px * qty
                has_asks = True
    if isinstance(bids, list):
        bid_floor = mid_price * 0.98
        for level in bids:
            if not isinstance(level, (list, tuple)) or len(level) < 2:
                continue
            px = safe_float(level[0])
            qty = safe_float(level[1])
            if px > 0 and qty > 0 and px >= bid_floor:
                neg_depth += px * qty
                has_bids = True
    return (
        round(pos_depth, 2) if has_asks else None,
        round(neg_depth, 2) if has_bids else None,
    )


class CMCClient:
    """Async CoinMarketCap REST client with a bounded in-memory TTL response cache."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        ttl = max(settings.cmc_cache_ttl_seconds, 1)
        self._cache = TTLCache(ttl_seconds=ttl, max_entries=256)
        self._http_client = http_client
        self._lock = asyncio.Lock()

    def _require_key(self) -> str:
        if not self._settings.is_cmc_configured:
            raise CMCAPIError(
                401,
                "CMC_PRO_API_KEY is missing or unconfigured in .env.",
                "config",
            )
        return self._settings.cmc_api_key

    async def _request_get(
        self, url: str, headers: dict[str, str], params: dict[str, Any]
    ) -> httpx.Response:
        if self._http_client is not None:
            return await self._http_client.get(url, headers=headers, params=params)
        async with httpx.AsyncClient(timeout=20.0) as client:
            return await client.get(url, headers=headers, params=params)

    async def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        use_cache: bool = True,
        send_api_key: bool = True,
    ) -> Any:
        params = params or {}
        cache_key = f"{path}?{sorted(params.items())}|auth={send_api_key}"

        if use_cache and self._settings.cmc_cache_ttl_seconds > 0:
            async with self._lock:
                cached = self._cache.get(cache_key)
                if cached is not None:
                    return cached

        url = f"{self._settings.cmc_base_url}{path}"
        headers = {"Accept": "application/json"}
        if send_api_key:
            headers["X-CMC_PRO_API_KEY"] = self._require_key()
        try:
            resp = await self._request_get(url, headers=headers, params=params)
        except httpx.HTTPError as exc:
            raise CMCAPIError(
                502,
                f"Network error contacting CoinMarketCap ({type(exc).__name__}).",
                path,
            ) from exc

        payload: dict[str, Any]
        try:
            parsed = resp.json()
            if not isinstance(parsed, dict):
                raise ValueError("CMC response must be a JSON object")
            payload = parsed
        except ValueError as exc:
            raise CMCAPIError(
                resp.status_code if resp.status_code >= 400 else 502,
                f"Invalid JSON response from CoinMarketCap (HTTP {resp.status_code}).",
                path,
            ) from exc

        status = payload.get("status")
        status_dict = status if isinstance(status, dict) else {}
        raw_err_code = status_dict.get("error_code", 0)
        parsed_err_code = _parse_cmc_error_code(raw_err_code)
        raw_err_msg = status_dict.get("error_message")
        err_suffix = (
            f": {raw_err_msg.strip()[:160]}"
            if isinstance(raw_err_msg, str) and raw_err_msg.strip()
            else "."
        )

        if resp.status_code >= 400:
            mapped_status = _map_cmc_error_code(parsed_err_code, resp.status_code)
            raise CMCAPIError(
                mapped_status,
                f"CoinMarketCap API error on {path} (HTTP {mapped_status}){err_suffix}",
                path,
            )

        if parsed_err_code != 0:
            mapped_status = _map_cmc_error_code(parsed_err_code, 400)
            raise CMCAPIError(
                mapped_status,
                f"CoinMarketCap API rejected {path} (status {mapped_status}, code {raw_err_code}){err_suffix}",
                path,
            )

        if use_cache and self._settings.cmc_cache_ttl_seconds > 0:
            async with self._lock:
                self._cache.set(cache_key, payload)

        return payload

    async def health_check(self) -> dict[str, Any]:
        """Verify CMC API key works using key-info or lightweight global metrics."""
        if not self._settings.is_cmc_configured:
            return {"cmc_configured": False, "cmc_reachable": False, "detail": "CMC_PRO_API_KEY not set"}
        try:
            payload = await self._get("/v1/key/info", use_cache=True)
            data = payload.get("data", {})
            plan = data.get("plan", {}) if isinstance(data, dict) else {}
            usage = data.get("usage", {}) if isinstance(data, dict) else {}
            current_month = usage.get("current_month") if isinstance(usage, dict) else None
            credits_left = (
                current_month.get("credits_left") if isinstance(current_month, dict) else None
            )
            return {
                "cmc_configured": True,
                "cmc_reachable": True,
                "plan_name": plan.get("name", "active") if isinstance(plan, dict) else "active",
                "credits_left": credits_left,
            }
        except CMCAPIError as exc:
            return {
                "cmc_configured": True,
                "cmc_reachable": False,
                "detail": exc.message,
                "status_code": exc.status_code,
            }

    async def get_top_tokens(self, limit: int = 100) -> tuple[list[dict[str, Any]], str]:
        """Fetch top cryptocurrencies by market cap from CMC listings."""
        path = "/v1/cryptocurrency/listings/latest"
        payload = await self._get(path, {"start": 1, "limit": limit, "convert": "USD"})
        rows = payload.get("data", [])
        out: list[dict[str, Any]] = []
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and row.get("id") is not None:
                    out.append(parse_token_option(row))
        return out, f"GET {path}"

    async def resolve_token_by_contract(self, address: str) -> tuple[dict[str, Any], str]:
        """Resolve a smart contract address via `/v2/cryptocurrency/info?address=...`."""
        addr = address.strip()
        path = "/v2/cryptocurrency/info"
        payload = await self._get(path, {"address": addr, "aux": "platform"})
        data = payload.get("data", {})
        entry = _unwrap_symbol_entry(data, addr)
        if not entry or not entry.get("id"):
            raise CMCAPIError(404, f"No token found for contract '{addr}'.", path)
        return parse_token_option(entry, fallback_address=addr), f"GET {path}"

    async def get_quote_latest(
        self, symbol: str, cmc_id: int | None = None
    ) -> tuple[dict[str, Any], str]:
        """Fetch latest quote by CMC ID (preferred) or symbol."""
        sym = symbol.upper().strip()
        query: dict[str, Any] = {"id": str(cmc_id), "convert": "USD"} if cmc_id else {"symbol": sym, "convert": "USD"}
        last_err: CMCAPIError | None = None
        for path in ("/v2/cryptocurrency/quotes/latest", "/v1/cryptocurrency/quotes/latest"):
            try:
                payload = await self._get(path, query)
                entry = _unwrap_symbol_entry(payload.get("data", {}), sym, cmc_id=cmc_id)
                if entry:
                    return entry, f"GET {path}"
            except CMCAPIError as exc:
                if exc.status_code in (401, 429):
                    raise
                last_err = exc
                continue
        if last_err is not None and last_err.status_code in (402, 403, 502):
            raise last_err
        raise CMCAPIError(404, f"Symbol '{sym}' not found on CoinMarketCap.", "/v2/cryptocurrency/quotes/latest")

    async def _get_market_pairs_via_exchanges(
        self, sym: str, limit: int, cmc_id: int | None = None
    ) -> tuple[list[dict[str, Any]], str]:
        """Fallback for Startup/Basic tiers lacking `/v2/cryptocurrency/market-pairs/latest`."""

        async def fetch_exchange(ex_slug: str) -> list[dict[str, Any]]:
            payload = await self._get(
                "/v1/exchange/market-pairs/latest",
                {"slug": ex_slug, "limit": 250, "category": "spot", "convert": "USD"},
            )
            data = payload.get("data")
            if not isinstance(data, dict):
                return []
            ex_name = str(data.get("name") or ex_slug.replace("-", " ").title())
            raw_pairs = data.get("market_pairs")
            if not isinstance(raw_pairs, list):
                return []

            matched: list[dict[str, Any]] = []
            for mp in raw_pairs:
                if not isinstance(mp, dict):
                    continue
                base_obj = mp.get("market_pair_base")
                base_dict = base_obj if isinstance(base_obj, dict) else {}
                base_sym = str(base_dict.get("currency_symbol") or "").upper()
                base_id = base_dict.get("currency_id")
                pair_label = str(mp.get("market_pair") or "")
                left_sym = pair_label.split("/", 1)[0].strip().upper() if "/" in pair_label else ""
                is_match = (
                    (cmc_id is not None and base_id == cmc_id)
                    or base_sym == sym
                    or left_sym == sym
                )
                if not is_match:
                    continue
                row = dict(mp)
                row["exchange"] = {"name": ex_name, "slug": ex_slug}
                matched.append(row)
            return matched

        results = await asyncio.gather(
            *(fetch_exchange(ex) for ex in TOP_CEX_EXCHANGES),
            return_exceptions=True,
        )
        pairs: list[dict[str, Any]] = []
        first_err: CMCAPIError | None = None
        any_ok = False
        for res in results:
            if isinstance(res, CMCAPIError):
                if first_err is None:
                    first_err = res
                continue
            if isinstance(res, Exception):
                continue
            any_ok = True
            pairs.extend(res)

        if not any_ok and first_err is not None:
            raise first_err

        def _vol_key(item: dict[str, Any]) -> float:
            q_usd = (item.get("quote") or {}).get("USD")
            val = q_usd.get("volume_24h") if isinstance(q_usd, dict) else item.get("volume_24h")
            try:
                return float(val or 0.0)
            except (TypeError, ValueError):
                return 0.0

        pairs.sort(key=_vol_key, reverse=True)
        return pairs[:limit], "GET /v1/exchange/market-pairs/latest"

    async def _public_json(
        self, url: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json", "User-Agent": "Leadline/1.0"}
        if self._http_client is not None:
            resp = await self._http_client.get(url, headers=headers, params=params, timeout=5.0)
        else:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url, headers=headers, params=params)
        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}")
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")
        return data

    async def _get_market_pairs_via_public_cex(
        self, sym: str, limit: int
    ) -> list[dict[str, Any]]:
        """Query live Tier-1 public CEX tickers + L2 depth when CMC key lacks market-pairs/latest."""
        if not sym.isalnum():
            return []
        cache_key = f"public-cex:{sym}"
        if self._settings.cmc_cache_ttl_seconds > 0:
            async with self._lock:
                cached = self._cache.get(cache_key)
                if isinstance(cached, list):
                    return cached[:limit]

        async def fetch_binance() -> dict[str, Any] | None:
            pair = f"{sym}USDT"
            t_data, d_data = await asyncio.gather(
                self._public_json("https://data-api.binance.vision/api/v3/ticker/24hr", {"symbol": pair}),
                self._public_json("https://data-api.binance.vision/api/v3/depth", {"symbol": pair, "limit": 100}),
            )
            price = float(t_data.get("lastPrice") or 0.0)
            vol = float(t_data.get("quoteVolume") or 0.0)
            if price <= 0:
                return None
            pos_d, neg_d = _compute_book_depth_2pct(d_data.get("bids"), d_data.get("asks"), price)
            return {
                "exchange": {"name": "Binance", "slug": "binance"},
                "market_pair": f"{sym}/USDT",
                "quote": {
                    "USD": {
                        "price": price,
                        "volume_24h": vol,
                        "depth_positive_two": pos_d,
                        "depth_negative_two": neg_d,
                    }
                },
            }

        async def fetch_coinbase() -> dict[str, Any] | None:
            prod = f"{sym}-USD"
            t_data, d_data = await asyncio.gather(
                self._public_json(f"https://api.exchange.coinbase.com/products/{prod}/ticker"),
                self._public_json(f"https://api.exchange.coinbase.com/products/{prod}/book", {"level": 2}),
            )
            price = float(t_data.get("price") or 0.0)
            base_vol = float(t_data.get("volume") or 0.0)
            if price <= 0:
                return None
            pos_d, neg_d = _compute_book_depth_2pct(d_data.get("bids"), d_data.get("asks"), price)
            return {
                "exchange": {"name": "Coinbase Exchange", "slug": "coinbase-exchange"},
                "market_pair": f"{sym}/USD",
                "quote": {
                    "USD": {
                        "price": price,
                        "volume_24h": base_vol * price,
                        "depth_positive_two": pos_d,
                        "depth_negative_two": neg_d,
                    }
                },
            }

        async def fetch_okx() -> dict[str, Any] | None:
            inst = f"{sym}-USDT"
            t_wrap, d_wrap = await asyncio.gather(
                self._public_json("https://www.okx.com/api/v5/market/ticker", {"instId": inst}),
                self._public_json("https://www.okx.com/api/v5/market/books", {"instId": inst, "sz": 100}),
            )
            t_row = (t_wrap.get("data") or [{}])[0]
            d_row = (d_wrap.get("data") or [{}])[0]
            price = float(t_row.get("last") or 0.0)
            vol = float(t_row.get("volCcy24h") or 0.0)
            if price <= 0:
                return None
            pos_d, neg_d = _compute_book_depth_2pct(d_row.get("bids"), d_row.get("asks"), price)
            return {
                "exchange": {"name": "OKX", "slug": "okx"},
                "market_pair": f"{sym}/USDT",
                "quote": {
                    "USD": {
                        "price": price,
                        "volume_24h": vol,
                        "depth_positive_two": pos_d,
                        "depth_negative_two": neg_d,
                    }
                },
            }

        async def fetch_kraken() -> dict[str, Any] | None:
            kpair = f"{sym}USD"
            t_wrap, d_wrap = await asyncio.gather(
                self._public_json("https://api.kraken.com/0/public/Ticker", {"pair": kpair}),
                self._public_json("https://api.kraken.com/0/public/Depth", {"pair": kpair, "count": 100}),
            )
            if t_wrap.get("error"):
                return None
            t_res = t_wrap.get("result") or {}
            d_res = d_wrap.get("result") or {}
            t_row = next(iter(t_res.values()), {}) if isinstance(t_res, dict) else {}
            d_row = next(iter(d_res.values()), {}) if isinstance(d_res, dict) else {}
            last_arr = t_row.get("c") or []
            vol_arr = t_row.get("v") or []
            price = float(last_arr[0]) if last_arr else 0.0
            base_vol_24h = float(vol_arr[1]) if len(vol_arr) > 1 else 0.0
            if price <= 0:
                return None
            pos_d, neg_d = _compute_book_depth_2pct(d_row.get("bids"), d_row.get("asks"), price)
            return {
                "exchange": {"name": "Kraken", "slug": "kraken"},
                "market_pair": f"{sym}/USD",
                "quote": {
                    "USD": {
                        "price": price,
                        "volume_24h": base_vol_24h * price,
                        "depth_positive_two": pos_d,
                        "depth_negative_two": neg_d,
                    }
                },
            }

        raw_results = await asyncio.gather(
            fetch_binance(),
            fetch_coinbase(),
            fetch_okx(),
            fetch_kraken(),
            return_exceptions=True,
        )
        rows = [r for r in raw_results if isinstance(r, dict)]
        rows.sort(
            key=lambda item: float(((item.get("quote") or {}).get("USD") or {}).get("volume_24h") or 0.0),
            reverse=True,
        )
        if rows and self._settings.cmc_cache_ttl_seconds > 0:
            async with self._lock:
                self._cache.set(cache_key, rows)
        return rows[:limit]

    async def get_market_pairs_latest(
        self, symbol: str, limit: int = 25, cmc_id: int | None = None
    ) -> tuple[list[dict[str, Any]], str]:
        """Fetch CEX active market pairs via CMC endpoints or public L2 orderbook fallback."""
        sym = symbol.upper().strip()
        path = "/v2/cryptocurrency/market-pairs/latest"
        query: dict[str, Any] = {"limit": limit, "convert": "USD"}
        if cmc_id:
            query["id"] = str(cmc_id)
        else:
            query["symbol"] = sym
        try:
            payload = await self._get(path, query)
            entry = _unwrap_symbol_entry(payload.get("data", {}), sym, cmc_id=cmc_id)
            pairs = entry.get("market_pairs", []) if isinstance(entry, dict) else []
            return (pairs if isinstance(pairs, list) else []), f"GET {path}"
        except CMCAPIError as exc:
            if exc.status_code in (402, 403):
                try:
                    return await self._get_market_pairs_via_exchanges(sym, limit, cmc_id=cmc_id)
                except CMCAPIError as ex_err:
                    if ex_err.status_code in (402, 403):
                        public_rows = await self._get_market_pairs_via_public_cex(sym, limit)
                        if public_rows:
                            return public_rows, "GET public-cex-orderbooks (Binance/Coinbase/OKX/Kraken)"
                        raise ex_err
                    raise
            raise

    async def _resolve_v4_network_slug(self, net: str) -> str:
        """Resolve local network alias against live CMC `/v4/dex/networks/list` slugs."""
        try:
            payload = await self._get("/v4/dex/networks/list", {})
            rows = payload.get("data") or []
            if not isinstance(rows, list) or not rows:
                return net
            candidates: dict[str, str] = {}
            for r in rows:
                if not isinstance(r, dict):
                    continue
                slug = str(r.get("network_slug") or r.get("slug") or "").strip().lower()
                name = str(r.get("name") or "").strip().lower()
                if slug:
                    candidates[slug] = slug
                if name and slug:
                    candidates[name] = slug
            alias_order = [net]
            if net == "bsc":
                alias_order.extend(["bnb-smart-chain", "binance-smart-chain", "bnb", "binance chain"])
            for alias in alias_order:
                if alias in candidates:
                    return candidates[alias]
        except CMCAPIError:
            pass
        return net

    async def _get_dex_pools_via_dexscreener(
        self,
        sym: str,
        accepted_syms: set[str],
        network_slug: str | None,
        contract_address: str | None,
    ) -> list[dict[str, Any]]:
        """Public on-chain DEX fallback when CMC v4 returns 0 matches or unsupported network."""
        lookup_addr = contract_address or (NATIVE_WRAPPED_CONTRACTS.get(sym) if not network_slug else None)
        cache_key = f"dexscreener:{sym}:{network_slug or 'auto'}:{lookup_addr or ''}"
        if self._settings.cmc_cache_ttl_seconds > 0:
            async with self._lock:
                cached = self._cache.get(cache_key)
                if isinstance(cached, list):
                    return cached

        raw_pairs: list[dict[str, Any]] = []
        try:
            if lookup_addr:
                data = await self._public_json(f"https://api.dexscreener.com/latest/dex/tokens/{lookup_addr}")
                if isinstance(data.get("pairs"), list):
                    raw_pairs = data["pairs"]
            if not raw_pairs and sym.isalnum():
                data = await self._public_json(
                    "https://api.dexscreener.com/latest/dex/search",
                    {"q": sym},
                )
                if isinstance(data.get("pairs"), list):
                    raw_pairs = data["pairs"]
        except Exception:
            return []

        addr_l = (lookup_addr or "").lower()
        target_net = network_slug.strip().lower() if network_slug else None
        out: list[dict[str, Any]] = []
        for p in raw_pairs:
            if not isinstance(p, dict):
                continue
            chain_id = str(p.get("chainId") or "").strip().lower()
            if target_net and chain_id != target_net:
                continue
            base_tok = p.get("baseToken") or {}
            quote_tok = p.get("quoteToken") or {}
            if not isinstance(base_tok, dict) or not isinstance(quote_tok, dict):
                continue
            base_sym = str(base_tok.get("symbol") or "").upper()
            base_addr = str(base_tok.get("address") or "").lower()
            quote_sym = str(quote_tok.get("symbol") or "").upper()
            if not ((addr_l and base_addr == addr_l) or base_sym in accepted_syms):
                continue
            raw_liq = p.get("liquidity")
            raw_vol = p.get("volume")
            liq_usd = safe_float(raw_liq.get("usd")) if isinstance(raw_liq, dict) else 0.0
            vol_24h = safe_float(raw_vol.get("h24")) if isinstance(raw_vol, dict) else 0.0
            price_usd = safe_float(p.get("priceUsd"))
            if price_usd <= 0 or liq_usd < 5_000.0:
                continue
            out.append(
                {
                    "dex_slug": p.get("dexId") or "dex",
                    "name": f"{base_sym}/{quote_sym}" if quote_sym else f"{base_sym}/USD",
                    "base_asset_symbol": base_sym,
                    "quote_asset_symbol": quote_sym,
                    "base_asset_contract_address": base_tok.get("address"),
                    "network_slug": chain_id or "on-chain",
                    "contract_address": p.get("pairAddress"),
                    "quote": [{"price": price_usd, "volume_24h": vol_24h, "liquidity": liq_usd}],
                }
            )

        out.sort(
            key=lambda row: safe_float(((row.get("quote") or [{}])[0]).get("volume_24h")),
            reverse=True,
        )
        out = out[:25]
        if out and self._settings.cmc_cache_ttl_seconds > 0:
            async with self._lock:
                self._cache.set(cache_key, out)
        return out

    async def get_dex_token_pools(
        self,
        symbol: str,
        network_slug: str | None = None,
        contract_address: str | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        """Fetch matching DEX spot pools via CMC v4 (with wrapped/network resolution) + public DEX fallback."""
        sym = symbol.upper().strip()
        accepted_syms = NATIVE_DEX_SYMBOLS.get(sym, {sym})
        effective_contract = contract_address or (
            NATIVE_WRAPPED_CONTRACTS.get(sym) if not network_slug else None
        )
        native_network_map = {
            "SOL": "solana",
            "ETH": "ethereum",
            "WETH": "ethereum",
            "BNB": "bsc",
            "WBNB": "bsc",
            "AVAX": "avalanche",
            "MATIC": "polygon",
            "POL": "polygon",
        }

        single_network_mode = bool(network_slug or sym in native_network_map)
        if network_slug:
            networks = [network_slug.strip().lower()]
        elif sym in native_network_map:
            networks = [native_network_map[sym]]
        else:
            networks = ["solana", "ethereum", "base", "bsc"]

        resolved_nets = await asyncio.gather(*(self._resolve_v4_network_slug(n) for n in networks))

        async def discover_dex_slugs() -> list[str]:
            try:
                payload = await self._get(
                    "/v4/dex/listings/quotes",
                    {"sort": "volume_24h", "sort_dir": "desc", "limit": 12},
                )
                rows = payload.get("data") or []
                return [
                    str(r["slug"]).strip().lower()
                    for r in rows
                    if isinstance(r, dict) and r.get("slug")
                ][:3]
            except CMCAPIError:
                return []

        async def fetch_dex_pool(raw_net: str, v4_net: str, dex_slug: str) -> tuple[list[dict[str, Any]], str]:
            base_params: dict[str, Any] = {
                "network_slug": v4_net,
                "dex_slug": dex_slug,
                "limit": 50,
                "sort": "volume_24h",
                "sort_dir": "desc",
                "convert": "USD",
            }
            if effective_contract:
                base_params["base_asset_contract_address"] = effective_contract

            try:
                payload = await self._get("/v4/dex/spot-pairs/latest", base_params)
                return payload.get("data", []), "GET /v4/dex/spot-pairs/latest"
            except CMCAPIError as exc:
                # Retry without contract filter if rejected; then retry without network_slug if network mismatch
                if effective_contract and exc.status_code == 400:
                    fallback_params = {
                        k: v for k, v in base_params.items() if k != "base_asset_contract_address"
                    }
                    try:
                        payload = await self._get("/v4/dex/spot-pairs/latest", fallback_params)
                        return payload.get("data", []), "GET /v4/dex/spot-pairs/latest"
                    except CMCAPIError as retry_exc:
                        exc = retry_exc
                if exc.status_code == 400:
                    dex_only_params = {
                        k: v
                        for k, v in base_params.items()
                        if k not in ("base_asset_contract_address", "network_slug")
                    }
                    try:
                        payload = await self._get("/v4/dex/spot-pairs/latest", dex_only_params)
                        rows = payload.get("data", [])
                        if isinstance(rows, list) and raw_net:
                            rows = [
                                r for r in rows
                                if isinstance(r, dict)
                                and str(r.get("network_slug") or "").lower() in (raw_net, v4_net, "")
                            ]
                        return rows, "GET /v4/dex/spot-pairs/latest"
                    except CMCAPIError as retry_exc2:
                        exc = retry_exc2
                if exc.status_code in (402, 403):
                    pub_params = {
                        k: v for k, v in base_params.items() if k != "base_asset_contract_address"
                    }
                    payload = await self._get(
                        "/public-api/v4/dex/spot-pairs/latest",
                        pub_params,
                        send_api_key=False,
                    )
                    return payload.get("data", []), "GET /public-api/v4/dex/spot-pairs/latest"
                raise

        targets: list[tuple[str, str, str]] = []
        unknown_networks: list[tuple[str, str]] = []
        for raw_net, v4_net in zip(networks, resolved_nets):
            slugs = NETWORK_DEX_SLUGS.get(raw_net) or NETWORK_DEX_SLUGS.get(v4_net)
            if slugs:
                picked = slugs[:2] if single_network_mode else slugs[:1]
                for slug in picked:
                    targets.append((raw_net, v4_net, slug))
            else:
                unknown_networks.append((raw_net, v4_net))

        if unknown_networks:
            top_slugs = await discover_dex_slugs()
            for raw_net, v4_net in unknown_networks:
                for slug in (top_slugs or ["uniswap-v3"]):
                    targets.append((raw_net, v4_net, slug))

        results = await asyncio.gather(
            *(fetch_dex_pool(raw_n, v4_n, slug) for raw_n, v4_n, slug in targets),
            return_exceptions=True,
        )

        raw_rows: list[dict[str, Any]] = []
        used_eps: list[str] = []
        first_err: CMCAPIError | None = None
        for res in results:
            if isinstance(res, CMCAPIError):
                if first_err is None:
                    first_err = res
                continue
            if isinstance(res, Exception):
                continue
            rows, ep = res
            if ep not in used_eps:
                used_eps.append(ep)
            if isinstance(rows, list):
                raw_rows.extend(rows)

        seen: set[tuple[str, str]] = set()
        matched: list[dict[str, Any]] = []
        addr_l = (effective_contract or "").lower()
        for item in raw_rows:
            if not isinstance(item, dict):
                continue
            base = (item.get("base_asset_symbol") or "").upper()
            base_addr = (item.get("base_asset_contract_address") or "").lower()
            is_match = bool(addr_l and base_addr == addr_l) or base in accepted_syms
            if not is_match:
                continue
            dedup_key = (
                str(item.get("network_slug") or ""),
                str(item.get("contract_address") or item.get("name") or ""),
            )
            if dedup_key not in seen:
                seen.add(dedup_key)
                matched.append(item)

        if not matched:
            ds_rows = await self._get_dex_pools_via_dexscreener(
                sym=sym,
                accepted_syms=accepted_syms,
                network_slug=network_slug.strip().lower() if network_slug else None,
                contract_address=effective_contract,
            )
            if ds_rows:
                return ds_rows, "GET dexscreener-public-dex"
            if not raw_rows and first_err is not None:
                raise first_err

        used_ep = ", ".join(used_eps) if used_eps else "GET /v4/dex/spot-pairs/latest"
        return matched, used_ep

    async def get_ohlcv_historical(
        self,
        symbol: str,
        time_start: str,
        time_end: str,
        cmc_id: int | None = None,
        interval: str = "1d",
    ) -> tuple[list[dict[str, Any]], str]:
        """Fetch historical OHLCV (v5/v2/v1) or fallback quotes (v3) at requested interval."""
        sym = symbol.upper().strip()
        resolved_id = cmc_id
        if resolved_id is None:
            quote_entry, _ = await self.get_quote_latest(sym)
            if quote_entry.get("id"):
                resolved_id = int(quote_entry["id"])

        legacy_interval = "daily" if interval == "1d" else interval
        attempts: list[tuple[str, dict[str, Any]]] = []
        if resolved_id is not None and interval in ("15m", "1h", "4h", "1d"):
            attempts.append(
                (
                    "/v5/cryptocurrency/ohlcv/historical",
                    {
                        "id": str(resolved_id),
                        "time_start": time_start,
                        "time_end": time_end,
                        "interval": interval,
                    },
                )
            )

        id_or_sym = {"id": str(resolved_id)} if resolved_id is not None else {"symbol": sym}
        for path in (
            "/v2/cryptocurrency/ohlcv/historical",
            "/v3/cryptocurrency/quotes/historical",
            "/v1/cryptocurrency/ohlcv/historical",
        ):
            attempts.append(
                (
                    path,
                    {
                        **id_or_sym,
                        "time_start": time_start,
                        "time_end": time_end,
                        "interval": legacy_interval,
                        "convert": "USD",
                    },
                )
            )

        last_err: CMCAPIError | None = None
        for path, params in attempts:
            try:
                payload = await self._get(path, params)
                data = payload.get("data", {})
                if isinstance(data, dict) and "quotes" in data and data["quotes"]:
                    return data["quotes"], f"GET {path}"
                entry = _unwrap_symbol_entry(data, sym, cmc_id=resolved_id)
                quotes = entry.get("quotes", []) if isinstance(entry, dict) else []
                if quotes:
                    return quotes, f"GET {path}"
            except CMCAPIError as exc:
                if exc.status_code in (401, 429):
                    raise
                last_err = exc
                continue

        if last_err is not None:
            raise last_err
        raise CMCAPIError(
            404,
            f"No historical OHLCV or quote bars returned for '{sym}' between {time_start} and {time_end}.",
            "/v5/cryptocurrency/ohlcv/historical",
        )

    async def get_fear_greed_historical(
        self, limit: int = 500
    ) -> tuple[dict[str, int], str]:
        """Fetch historical daily Fear & Greed values mapped by YYYY-MM-DD."""
        path = "/v3/fear-and-greed/historical"
        payload = await self._get(path, {"limit": limit})
        items = payload.get("data", [])
        by_date: dict[str, int] = {}
        if isinstance(items, list):
            for row in items:
                ts = row.get("timestamp")
                val = row.get("value")
                if ts is None or val is None:
                    continue
                date_str = _parse_cmc_date(ts)
                if date_str:
                    by_date[date_str] = int(val)
        return by_date, f"GET {path}"

    async def get_global_metrics_historical(
        self, time_start: str, time_end: str
    ) -> tuple[dict[str, float], str]:
        """Fetch historical BTC dominance mapped by YYYY-MM-DD."""
        path = "/v1/global-metrics/quotes/historical"
        payload = await self._get(
            path,
            {"time_start": time_start, "time_end": time_end, "interval": "1d", "convert": "USD"},
        )
        data = payload.get("data", {})
        quotes = data.get("quotes", []) if isinstance(data, dict) else []
        by_date: dict[str, float] = {}
        for row in quotes:
            ts = row.get("timestamp")
            dom = row.get("btc_dominance")
            date_str = _parse_cmc_date(ts)
            if date_str and dom is not None:
                by_date[date_str] = float(dom)
        return by_date, f"GET {path}"


def _parse_cmc_date(ts: Any) -> str | None:
    """Convert unix timestamp (s or ms) or ISO timestamp to UTC YYYY-MM-DD."""
    if ts is None or isinstance(ts, bool):
        return None
    if isinstance(ts, (int, float)) or (isinstance(ts, str) and ts.strip().isdigit()):
        try:
            epoch = float(ts)
            if epoch < 0:
                return None
            if epoch >= 10**11:
                epoch /= 1000.0
            dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
            return dt.strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(ts, str):
        s = ts.strip()
        if not s:
            return None
        if s.endswith(("Z", "z")):
            s = f"{s[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(s)
            dt_utc = (
                parsed.replace(tzinfo=timezone.utc)
                if parsed.tzinfo is None
                else parsed.astimezone(timezone.utc)
            )
            return dt_utc.strftime("%Y-%m-%d")
        except ValueError:
            return s[:10] if re.match(r"^\d{4}-\d{2}-\d{2}$", s[:10]) else None
    return None
