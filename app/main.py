"""FastAPI entry point for Leadline."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
from pathlib import Path
import socket
import sys
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import ValidationError

from app.ai_analyzer import analyze_backtest_with_openrouter
from app.backtester import (
    normalize_ohlcv_bars,
    run_counterfactual_pass,
    run_four_pass_backtest,
)
from app.cmc_client import CMCAPIError, CMCClient, parse_token_option
from app.config import Settings, get_settings
from app.guards import SlidingWindowLimiter, TTLCache, client_ip_from_request
from app.radar import build_radar_snapshot
from app.schemas import (
    AIStructuredAnalysis,
    BacktestPassResult,
    BacktestRequest,
    OOSValidationSummary,
    RadarRequest,
    RadarResponse,
    SimulationArtifact,
    TokenOption,
    TokenResolveResponse,
)
from app.ws_relay import relay_dex_stream

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
MAX_WS_CONNECTIONS = 16
MAX_BACKTEST_SPAN_DAYS = 1825
logger = logging.getLogger("uvicorn.error")


def _detect_lan_ipv4() -> str | None:
    """Detect the host's primary private/LAN IPv4 address without sending packets."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return None


def _resolve_listen_port() -> int:
    for idx, arg in enumerate(sys.argv[1:], start=1):
        if arg.startswith("--port="):
            try:
                return int(arg.split("=", 1)[1])
            except ValueError:
                break
        if arg == "--port" and idx + 1 < len(sys.argv):
            try:
                return int(sys.argv[idx + 1])
            except ValueError:
                break
    try:
        return int(os.getenv("PORT", "8000"))
    except ValueError:
        return 8000


def _is_lan_bound() -> bool:
    for idx, arg in enumerate(sys.argv[1:], start=1):
        if arg.startswith("--host="):
            host = arg.split("=", 1)[1].strip()
            return host in ("0.0.0.0", "::", "")
        if arg == "--host" and idx + 1 < len(sys.argv):
            return sys.argv[idx + 1].strip() in ("0.0.0.0", "::", "")
    return os.getenv("HOST", "127.0.0.1").strip() in ("0.0.0.0", "::")


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Manage shared HTTP client pool across app lifecycle."""
    http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, connect=10.0),
        limits=httpx.Limits(max_connections=40, max_keepalive_connections=15),
    )
    application.state.http_client = http_client
    application.state.ws_active_connections = 0
    lan_ip = _detect_lan_ipv4()
    if lan_ip:
        port = _resolve_listen_port()
        if _is_lan_bound():
            logger.info("Leadline LAN URL: http://%s:%d", lan_ip, port)
        else:
            logger.info(
                "Leadline LAN IP: http://%s:%d (bind with --host 0.0.0.0 or `python -m app.main` for LAN access)",
                lan_ip,
                port,
            )
    try:
        yield
    finally:
        await http_client.aclose()
        if getattr(application.state, "http_client", None) is http_client:
            delattr(application.state, "http_client")


app = FastAPI(
    title="Leadline",
    description="CEX-DEX Execution Radar & Quantitative AI Backtester powered by CoinMarketCap API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Attach baseline HTTP security headers and prevent caching of API payloads."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self' ws: wss:; object-src 'none'; base-uri 'self'; "
        "frame-ancestors 'none'; form-action 'self'",
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _get_http_client() -> httpx.AsyncClient | None:
    return getattr(app.state, "http_client", None)


def get_cmc_client(settings: Settings = Depends(get_settings)) -> CMCClient:
    """Provide a shared CMC client refreshed whenever resolved Settings change."""
    cached_client = getattr(app.state, "cmc_client", None)
    cached_settings = getattr(app.state, "cmc_client_settings", None)
    if cached_client is None or cached_settings != settings:
        cached_client = CMCClient(settings, http_client=_get_http_client())
        app.state.cmc_client = cached_client
        app.state.cmc_client_settings = settings
    return cached_client


def _get_guards(
    settings: Settings | None = None,
) -> tuple[
    SlidingWindowLimiter,
    SlidingWindowLimiter,
    SlidingWindowLimiter,
    SlidingWindowLimiter,
    TTLCache,
]:
    if not hasattr(app.state, "radar_limiter"):
        app.state.radar_limiter = SlidingWindowLimiter(max_requests=25, window_seconds=60)
    if not hasattr(app.state, "backtest_limiter"):
        app.state.backtest_limiter = SlidingWindowLimiter(max_requests=12, window_seconds=60)
    if not hasattr(app.state, "token_limiter"):
        app.state.token_limiter = SlidingWindowLimiter(max_requests=45, window_seconds=60)
    if not hasattr(app.state, "ws_limiter"):
        app.state.ws_limiter = SlidingWindowLimiter(max_requests=10, window_seconds=60)
    ttl = max(settings.cmc_cache_ttl_seconds, 1) if settings else 90
    if not hasattr(app.state, "backtest_cache") or (
        settings is not None and app.state.backtest_cache.ttl_seconds != ttl
    ):
        app.state.backtest_cache = TTLCache(ttl_seconds=ttl, max_entries=64)
    return (
        app.state.radar_limiter,
        app.state.backtest_limiter,
        app.state.token_limiter,
        app.state.ws_limiter,
        app.state.backtest_cache,
    )


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    """Serve the Leadline developer-terminal frontend."""
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend static/index.html not found.")
    return FileResponse(str(index_path))


@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon() -> FileResponse:
    """Serve the Leadline SVG favicon for browsers requesting /favicon.ico."""
    favicon_path = STATIC_DIR / "favicon.svg"
    if not favicon_path.exists():
        raise HTTPException(status_code=404, detail="Favicon not found.")
    return FileResponse(str(favicon_path), media_type="image/svg+xml")


@app.get("/api/health")
async def health_check(
    settings: Settings = Depends(get_settings),
    client: CMCClient = Depends(get_cmc_client),
) -> dict[str, Any]:
    """Return sanitized CMC & OpenRouter configuration health."""
    cmc_raw = await client.health_check()
    cmc_status: dict[str, Any] = {
        "cmc_configured": bool(cmc_raw.get("cmc_configured")),
        "cmc_reachable": bool(cmc_raw.get("cmc_reachable")),
    }
    if cmc_raw.get("detail") and not cmc_status["cmc_reachable"]:
        cmc_status["detail"] = str(cmc_raw["detail"])
    return {
        "status": "ok",
        "app": "Leadline",
        "cmc": cmc_status,
        "openrouter": {
            "configured": settings.is_openrouter_configured,
            "model": settings.openrouter_model,
        },
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/tokens/top", response_model=list[TokenOption])
async def list_top_tokens(
    request: Request,
    limit: int = Query(default=100, ge=10, le=200),
    settings: Settings = Depends(get_settings),
    client: CMCClient = Depends(get_cmc_client),
) -> list[TokenOption]:
    """Fetch the live top N cryptocurrencies by market cap from CoinMarketCap."""
    _, _, token_limiter, _, _ = _get_guards(settings)
    token_limiter.check(client_ip_from_request(request, settings.trusted_proxies))
    try:
        rows, _ = await client.get_top_tokens(limit=limit)
        return [TokenOption(**row) for row in rows]
    except CMCAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _looks_like_contract(query: str) -> bool:
    q = query.strip()
    if q.lower().startswith("0x") and len(q) >= 20:
        return True
    return len(q) >= 32 and " " not in q and q.isalnum()


@app.get("/api/tokens/resolve", response_model=TokenResolveResponse)
async def resolve_token(
    request: Request,
    q: str = Query(..., min_length=1, max_length=128),
    settings: Settings = Depends(get_settings),
    client: CMCClient = Depends(get_cmc_client),
) -> TokenResolveResponse:
    """Resolve a token by ticker, name, or smart contract address via CMC."""
    _, _, token_limiter, _, _ = _get_guards(settings)
    token_limiter.check(client_ip_from_request(request, settings.trusted_proxies))

    query = q.strip()
    if not query:
        raise HTTPException(status_code=422, detail="Token query cannot be blank.")
    q_lower = query.lower()
    endpoints_used: list[str] = []

    try:
        top_rows, top_ep = await client.get_top_tokens(limit=100)
        endpoints_used.append(top_ep)
        for row in top_rows:
            contract = (row.get("contract_address") or "").lower()
            if (
                (contract and contract == q_lower)
                or row["symbol"].lower() == q_lower
                or row["name"].lower() == q_lower
            ):
                return TokenResolveResponse(
                    query=query,
                    matched_by="top100",
                    token=TokenOption(**row),
                    endpoints_used=endpoints_used,
                )
    except CMCAPIError as exc:
        if exc.status_code in (401, 403, 429):
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    try:
        if _looks_like_contract(query):
            info, ep = await client.resolve_token_by_contract(query)
            endpoints_used.append(ep)
            return TokenResolveResponse(
                query=query,
                matched_by="contract",
                token=TokenOption(**info),
                endpoints_used=endpoints_used,
            )

        entry, ep = await client.get_quote_latest(query)
        endpoints_used.append(ep)
        token = TokenOption(**parse_token_option(entry, fallback_symbol=query))
        return TokenResolveResponse(
            query=query,
            matched_by="symbol",
            token=token,
            endpoints_used=endpoints_used,
        )
    except CMCAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.post("/api/radar", response_model=RadarResponse)
async def radar_snapshot(
    req: RadarRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    client: CMCClient = Depends(get_cmc_client),
) -> RadarResponse:
    """Fetch live CEX market pairs & DEX pools and compute execution spread/slippage."""
    radar_limiter, _, _, _, _ = _get_guards(settings)
    radar_limiter.check(client_ip_from_request(request, settings.trusted_proxies))
    try:
        return await build_radar_snapshot(client, req)
    except CMCAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _parse_iso_dt(raw: str, field_name: str) -> datetime:
    """Parse an ISO date or timestamp string and normalize to UTC."""
    normalized = raw.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid {field_name}: {raw}") from exc
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


async def _fetch_backtest_inputs(
    client: CMCClient,
    req: BacktestRequest,
    sym: str,
    start_dt: datetime,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, int],
    dict[str, float],
    list[str],
    list[str],
]:
    """Fetch asset OHLCV, BTC benchmark, Fear & Greed, and BTC dominance concurrently."""
    endpoints_used: list[str] = []
    warnings: list[str] = []

    async def safe_btc() -> tuple[list[dict[str, Any]], str | None]:
        if sym == "BTC":
            return [], None
        try:
            return await client.get_ohlcv_historical(
                "BTC", req.time_start, req.time_end, interval=req.interval
            )
        except CMCAPIError as exc:
            warnings.append(f"BTC benchmark fallback: {exc.message}")
            return [], None

    async def safe_fg() -> tuple[dict[str, int], str | None]:
        try:
            return await client.get_fear_greed_historical(limit=500)
        except CMCAPIError as exc:
            warnings.append(f"Fear & Greed unavailable: {exc.message}")
            return {}, None

    dom_start = req.time_start[:10]
    dom_end = req.time_end[:10]
    if dom_start == dom_end:
        dom_start = (start_dt - timedelta(days=1)).strftime("%Y-%m-%d")

    async def safe_dom() -> tuple[dict[str, float], str | None]:
        try:
            return await client.get_global_metrics_historical(dom_start, dom_end)
        except CMCAPIError as exc:
            warnings.append(f"Global Metrics dominance unavailable: {exc.message}")
            return {}, None

    asset_task = client.get_ohlcv_historical(
        sym, req.time_start, req.time_end, cmc_id=req.cmc_id, interval=req.interval
    )
    (asset_raw, asset_ep), (btc_raw, btc_ep), (fg_map, fg_ep), (dom_map, dom_ep) = (
        await asyncio.gather(asset_task, safe_btc(), safe_fg(), safe_dom())
    )

    for ep in (asset_ep, btc_ep, fg_ep, dom_ep):
        if ep and ep not in endpoints_used:
            endpoints_used.append(ep)
    if sym == "BTC":
        btc_raw = asset_raw

    return asset_raw, btc_raw, fg_map, dom_map, endpoints_used, warnings


async def _run_oos_and_ai(
    settings: Settings,
    req: BacktestRequest,
    sym: str,
    bars: list[Any],
    passes: list[BacktestPassResult],
    btc_bench_ret: float,
    http_client: httpx.AsyncClient | None,
) -> tuple[AIStructuredAnalysis, OOSValidationSummary]:
    """Run 60/40 out-of-sample split + OpenRouter critique or in-sample short-window mode."""
    use_oos = len(bars) >= 20 and req.strategy != "custom_csv"
    if use_oos:
        split_idx = int(len(bars) * 0.60)
        is_bars = bars[:split_idx]
        oos_bars = bars[split_idx:]
        try:
            is_passes = await asyncio.to_thread(run_four_pass_backtest, is_bars, req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        is_btc_ret = round(((is_bars[-1].btc_close / is_bars[0].btc_close) - 1.0) * 100.0, 2)
        ai_analysis = await analyze_backtest_with_openrouter(
            settings=settings,
            symbol=sym,
            strategy=req.strategy,
            execution_cost_bps=req.execution_cost_bps,
            btc_return_pct=is_btc_ret,
            passes=is_passes,
            http_client=http_client,
        )
        oos_baseline = await asyncio.to_thread(run_four_pass_backtest, oos_bars, req)
        oos_ai = await asyncio.to_thread(
            run_counterfactual_pass, oos_bars, req, ai_analysis.recommended_params
        )
        return ai_analysis, OOSValidationSummary(
            validation_mode="out_of_sample_60_40",
            split_date=oos_bars[0].date,
            in_sample_bars=len(is_bars),
            oos_bars=len(oos_bars),
            oos_net_pass4_metrics=oos_baseline[3].metrics,
            oos_ai_pass5_metrics=oos_ai.metrics,
        )

    ai_analysis = await analyze_backtest_with_openrouter(
        settings=settings,
        symbol=sym,
        strategy=req.strategy,
        execution_cost_bps=req.execution_cost_bps,
        btc_return_pct=btc_bench_ret,
        passes=passes,
        http_client=http_client,
    )
    return ai_analysis, OOSValidationSummary(
        validation_mode="in_sample_short_window",
        split_date=None,
        in_sample_bars=len(bars),
        oos_bars=0,
    )


@app.post("/api/backtest", response_model=SimulationArtifact)
async def run_backtest(
    req: BacktestRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    client: CMCClient = Depends(get_cmc_client),
) -> SimulationArtifact:
    """Run 4-pass quantitative backtest on live CMC history and analyze via OpenRouter."""
    _, backtest_limiter, _, _, backtest_cache = _get_guards(settings)
    backtest_limiter.check(client_ip_from_request(request, settings.trusted_proxies))

    start_dt = _parse_iso_dt(req.time_start, "time_start")
    end_dt = _parse_iso_dt(req.time_end, "time_end")
    if end_dt <= start_dt:
        raise HTTPException(status_code=422, detail="time_end must be after time_start.")
    if (end_dt - start_dt).days > MAX_BACKTEST_SPAN_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"Time span cannot exceed {MAX_BACKTEST_SPAN_DAYS} days.",
        )

    sym = req.symbol.upper().strip()
    csv_hash = hashlib.sha256((req.trades_csv or "").encode("utf-8")).hexdigest()
    cache_key = (
        f"{sym}|{req.cmc_id}|{req.time_start}|{req.time_end}|{req.interval}|"
        f"{req.initial_capital_usd}|{req.strategy}|{req.execution_cost_bps}|{csv_hash}"
    )
    if settings.cmc_cache_ttl_seconds > 0:
        cached_artifact = backtest_cache.get(cache_key)
        if cached_artifact is not None:
            return cached_artifact

    try:
        asset_raw, btc_raw, fg_map, dom_map, endpoints_used, warnings = await _fetch_backtest_inputs(
            client, req, sym, start_dt
        )
    except CMCAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    bars = await asyncio.to_thread(
        normalize_ohlcv_bars, asset_raw, btc_raw, fg_map, dom_map, interval=req.interval
    )
    if len(bars) < 5:
        raise HTTPException(
            status_code=422,
            detail=f"Only {len(bars)} bars found for {sym} ({req.interval}). Choose a wider range or finer interval.",
        )

    try:
        passes = await asyncio.to_thread(run_four_pass_backtest, bars, req)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if len(bars) < 20:
        warnings.append(
            f"Low sample size ({len(bars)} bars < 20): annualized Sharpe/Sortino and 95% VaR are indicative only."
        )
    elif passes and passes[0].metrics.trade_count < 3 and req.strategy != "buy_and_hold":
        tc = passes[0].metrics.trade_count
        warnings.append(
            f"Low trade count ({tc} {'trade' if tc == 1 else 'trades'} < 3): profit factor and win rate are statistically noisy."
        )

    btc_bench_ret = round(((bars[-1].btc_close / bars[0].btc_close) - 1.0) * 100.0, 2)
    ai_analysis, oos_validation = await _run_oos_and_ai(
        settings=settings,
        req=req,
        sym=sym,
        bars=bars,
        passes=passes,
        btc_bench_ret=btc_bench_ret,
        http_client=_get_http_client(),
    )
    ai_counterfactual = await asyncio.to_thread(
        run_counterfactual_pass, bars, req, ai_analysis.recommended_params
    )

    artifact = SimulationArtifact(
        schema_version="1.0",
        app_name="Leadline",
        generated_at=datetime.now(timezone.utc).isoformat(),
        symbol=sym,
        time_start=req.time_start,
        time_end=req.time_end,
        interval=req.interval,
        initial_capital_usd=req.initial_capital_usd,
        execution_cost_bps=req.execution_cost_bps,
        strategy=req.strategy,
        btc_benchmark_return_pct=btc_bench_ret,
        endpoints_used=endpoints_used,
        warnings=warnings,
        passes=passes,
        ai_analysis=ai_analysis,
        ai_counterfactual_pass=ai_counterfactual,
        oos_validation=oos_validation,
    )
    if (
        settings.cmc_cache_ttl_seconds > 0
        and ai_analysis.ai_status != "fallback"
        and not warnings
    ):
        backtest_cache.set(cache_key, artifact)
    return artifact


@app.post("/api/simulation/validate", response_model=SimulationArtifact)
async def validate_simulation_json(
    payload: dict[str, Any],
    request: Request,
    settings: Settings = Depends(get_settings),
) -> SimulationArtifact:
    """Validate an imported `.json` simulation artifact for replay/preview."""
    _, _, token_limiter, _, _ = _get_guards(settings)
    token_limiter.check(client_ip_from_request(request, settings.trusted_proxies))
    try:
        return SimulationArtifact.model_validate(payload)
    except ValidationError as exc:
        err_count = exc.error_count()
        raise HTTPException(
            status_code=422,
            detail=f"Invalid Leadline simulation JSON ({err_count} schema validation error(s)).",
        ) from exc


@app.websocket("/ws/dex")
async def ws_dex_endpoint(
    websocket: WebSocket,
    network_slug: str = Query(..., min_length=1, max_length=48),
    pair_address: str = Query(..., min_length=1, max_length=96),
    settings: Settings = Depends(get_settings),
) -> None:
    """Relay CMC on-chain DEX WebSocket events to the browser with connection & rate limits."""
    _, _, _, ws_limiter, _ = _get_guards(settings)
    try:
        ws_limiter.check(client_ip_from_request(websocket, settings.trusted_proxies))  # type: ignore[arg-type]
    except HTTPException:
        await websocket.close(code=1008)
        return

    active = getattr(app.state, "ws_active_connections", 0)
    if active >= MAX_WS_CONNECTIONS:
        await websocket.close(code=1013)
        return

    app.state.ws_active_connections = active + 1
    try:
        await relay_dex_stream(
            websocket,
            settings,
            network_slug=network_slug,
            pair_address=pair_address,
            allowed_origins=settings.ws_allowed_origins,
        )
    finally:
        app.state.ws_active_connections = max(0, getattr(app.state, "ws_active_connections", 1) - 1)


if __name__ == "__main__":
    import uvicorn

    os.environ.setdefault("HOST", "0.0.0.0")
    listen_host = os.getenv("HOST", "0.0.0.0")
    try:
        listen_port = int(os.getenv("PORT", "8000"))
    except ValueError:
        listen_port = 8000
    reload_enabled = os.getenv("RELOAD", "1").strip().lower() in ("1", "true", "yes")
    uvicorn.run("app.main:app", host=listen_host, port=listen_port, reload=reload_enabled)
