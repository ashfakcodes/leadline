"""CEX-DEX Liquidity & Execution Cost Radar calculations."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import math
from typing import Any, Literal

from app.cmc_client import CMCAPIError, CMCClient, safe_float
from app.schemas import MAX_EXECUTION_COST_BPS, RadarRequest, RadarResponse, VenueQuote


def _optional_nonneg_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    parsed = safe_float(value, default=-1.0)
    return parsed if parsed >= 0.0 else None


PLATFORM_TO_DEX_NETWORK: dict[str, str] = {
    "bnb-smart-chain": "bsc",
    "binance-smart-chain": "bsc",
    "arbitrum-one": "arbitrum",
    "avalanche-c-chain": "avalanche",
    "polygon-ecosystem-token": "polygon",
    "matic-network": "polygon",
    "optimism-ethereum": "optimism",
}


def _estimate_slippage_bps(
    order_size_usd: float,
    liquidity_usd: float | None,
    volume_24h_usd: float,
    is_dex: bool,
) -> float:
    """Estimate execution slippage in basis points from pool depth or 24h turnover."""
    if liquidity_usd and liquidity_usd > 0:
        # Constant-product AMM / orderbook depth approximation: impact ~ size / (2 * effective_depth)
        impact_bps = (order_size_usd / (2.0 * liquidity_usd)) * 10_000.0
        base_fee_bps = 30.0 if is_dex else 10.0
        return round(min(max(base_fee_bps + impact_bps, base_fee_bps), 2500.0), 2)

    if volume_24h_usd > 0:
        # Fallback proxy when depth isn't reported: daily turnover ratio
        turnover_impact = (order_size_usd / max(volume_24h_usd * 0.02, 1.0)) * 10_000.0
        base_fee_bps = 30.0 if is_dex else 10.0
        return round(min(max(base_fee_bps + turnover_impact * 0.25, base_fee_bps), 2500.0), 2)

    return 50.0 if is_dex else 15.0


def _build_venue_quote(
    *,
    venue_type: Literal["CEX", "DEX"],
    exchange_name: str,
    pair: str,
    network: str,
    price: float,
    ref_price: float,
    order_size_usd: float,
    volume_24h_usd: float,
    liquidity_usd: float | None,
    pair_address: str | None = None,
    network_slug: str | None = None,
) -> VenueQuote:
    """Compute spread, slippage, and effective execution price for a CEX or DEX venue."""
    spread_raw = ((price - ref_price) / ref_price) * 10_000.0 if ref_price > 0 else 0.0
    spread_bps = spread_raw if math.isfinite(spread_raw) else 0.0
    slip_bps = _estimate_slippage_bps(
        order_size_usd,
        liquidity_usd,
        volume_24h_usd,
        is_dex=(venue_type == "DEX"),
    )
    total_bps = round(abs(spread_bps) + slip_bps, 2)
    eff_price = price * (1.0 + slip_bps / 10_000.0)
    return VenueQuote(
        venue_type=venue_type,
        exchange_name=exchange_name,
        pair=pair,
        network=network,
        pair_address=pair_address,
        network_slug=network_slug,
        price_usd=round(price, 8),
        volume_24h_usd=round(volume_24h_usd, 2),
        liquidity_usd=round(liquidity_usd, 2) if liquidity_usd is not None else None,
        spread_vs_ref_bps=round(spread_bps, 2),
        est_slippage_bps=slip_bps,
        est_total_cost_bps=total_bps,
        effective_price_usd=round(eff_price, 8),
    )


def _extract_cex_venues(
    pairs: list[dict[str, Any]],
    ref_price: float,
    order_size_usd: float,
) -> list[VenueQuote]:
    venues: list[VenueQuote] = []
    for row in pairs:
        if not isinstance(row, dict):
            continue
        raw_quote = row.get("quote")
        quote_usd = raw_quote.get("USD") if isinstance(raw_quote, dict) else None
        if not isinstance(quote_usd, dict):
            continue
        price = safe_float(quote_usd.get("price"))
        if price <= 0:
            continue
        raw_vol = quote_usd.get("volume_24h")
        if raw_vol is None:
            raw_vol = row.get("volume_24h")
        vol_24h = max(0.0, safe_float(raw_vol))
        depth_pos = quote_usd.get("depth_positive_two")
        if depth_pos is None:
            depth_pos = row.get("depth_positive_two")
        depth_neg = quote_usd.get("depth_negative_two")
        if depth_neg is None:
            depth_neg = row.get("depth_negative_two")
        pos_val = _optional_nonneg_float(depth_pos)
        neg_val = _optional_nonneg_float(depth_neg)
        liquidity = (pos_val + neg_val) if (pos_val is not None and neg_val is not None) else None

        exch_raw = row.get("exchange")
        exch_name = exch_raw.get("name") if isinstance(exch_raw, dict) else None
        exch = str(exch_name or "Unknown CEX")
        pair_name = str(row.get("market_pair") or "SPOT")
        venues.append(
            _build_venue_quote(
                venue_type="CEX",
                exchange_name=exch,
                pair=pair_name,
                network="centralized",
                price=price,
                ref_price=ref_price,
                order_size_usd=order_size_usd,
                volume_24h_usd=vol_24h,
                liquidity_usd=liquidity,
            )
        )
    venues.sort(key=lambda v: v.est_total_cost_bps)
    return venues


def _extract_dex_venues(
    dex_rows: list[dict[str, Any]],
    ref_price: float,
    order_size_usd: float,
) -> list[VenueQuote]:
    venues: list[VenueQuote] = []
    for row in dex_rows:
        if not isinstance(row, dict):
            continue
        quote_list = row.get("quote") or []
        raw_quote = (
            quote_list[0]
            if isinstance(quote_list, list) and quote_list
            else (quote_list.get("USD") or {} if isinstance(quote_list, dict) else {})
        )
        quote_usd = (
            raw_quote.get("USD", raw_quote)
            if isinstance(raw_quote, dict) and isinstance(raw_quote.get("USD"), dict)
            else (raw_quote if isinstance(raw_quote, dict) else {})
        )
        price = safe_float(quote_usd.get("price"))
        if price <= 0:
            continue
        vol_24h = max(0.0, safe_float(quote_usd.get("volume_24h")))
        liquidity = _optional_nonneg_float(quote_usd.get("liquidity"))

        venues.append(
            _build_venue_quote(
                venue_type="DEX",
                exchange_name=str(row.get("dex_slug") or row.get("dex_name") or "DEX Pool"),
                pair=str(row.get("name") or f"{row.get('base_asset_symbol') or '?'}/USD"),
                network=str(row.get("network_slug") or "on-chain"),
                pair_address=row.get("contract_address") if isinstance(row.get("contract_address"), str) else None,
                network_slug=row.get("network_slug") if isinstance(row.get("network_slug"), str) else None,
                price=price,
                ref_price=ref_price,
                order_size_usd=order_size_usd,
                volume_24h_usd=vol_24h,
                liquidity_usd=liquidity,
            )
        )
    venues.sort(key=lambda v: v.est_total_cost_bps)
    return venues


async def build_radar_snapshot(client: CMCClient, req: RadarRequest) -> RadarResponse:
    """Query live CEX pairs and DEX pools from CMC and compute execution cost spread."""
    sym = req.symbol.upper().strip()
    endpoints_used: list[str] = []
    warnings: list[str] = []

    quote_entry, quote_ep = await client.get_quote_latest(sym, cmc_id=req.cmc_id)
    endpoints_used.append(quote_ep)

    raw_quote_map = quote_entry.get("quote")
    usd_quote = raw_quote_map.get("USD") if isinstance(raw_quote_map, dict) else {}
    if not isinstance(usd_quote, dict):
        usd_quote = {}
    ref_price = safe_float(usd_quote.get("price"))
    platform = quote_entry.get("platform") or {}
    plat_dict = platform if isinstance(platform, dict) else {}
    plat_slug_raw = plat_dict.get("slug")
    plat_slug_norm = (
        plat_slug_raw.strip().lower()
        if isinstance(plat_slug_raw, str) and plat_slug_raw.strip()
        else None
    )
    plat_dex_net = (
        PLATFORM_TO_DEX_NETWORK.get(plat_slug_norm, plat_slug_norm)
        if plat_slug_norm
        else None
    )

    raw_network = req.network_slug or plat_slug_norm
    norm_network = (
        raw_network.strip().lower()
        if isinstance(raw_network, str) and raw_network.strip()
        else None
    )
    inferred_network = (
        PLATFORM_TO_DEX_NETWORK.get(norm_network, norm_network)
        if norm_network
        else None
    )
    contract_addr = plat_dict.get("token_address")
    if req.network_slug and plat_dex_net and inferred_network != plat_dex_net:
        contract_addr = None

    async def safe_pairs() -> tuple[list[dict[str, Any]], str | None]:
        try:
            rows, ep = await client.get_market_pairs_latest(sym, limit=25, cmc_id=req.cmc_id)
            return rows, ep
        except CMCAPIError as exc:
            warnings.append(f"CEX market-pairs unavailable: {exc.message}")
            return [], None

    async def safe_dex() -> tuple[list[dict[str, Any]], str | None]:
        try:
            rows, ep = await client.get_dex_token_pools(
                sym,
                network_slug=inferred_network,
                contract_address=contract_addr,
            )
            return rows, ep
        except CMCAPIError as exc:
            warnings.append(f"DEX spot-pairs unavailable on current CMC tier: {exc.message}")
            return [], None

    (cex_raw, cex_ep), (dex_raw, dex_ep) = await asyncio.gather(safe_pairs(), safe_dex())
    if cex_ep:
        endpoints_used.append(cex_ep)
    if dex_ep and dex_ep not in endpoints_used:
        endpoints_used.append(dex_ep)

    cex_venues = _extract_cex_venues(cex_raw, ref_price, req.order_size_usd)
    dex_venues = _extract_dex_venues(dex_raw, ref_price, req.order_size_usd)

    if not dex_venues and not warnings:
        warnings.append(
            f"No top-50 volume DEX spot pools matched '{sym}' directly; try specifying a network_slug or testing a major on-chain pair."
        )

    all_venues = sorted(cex_venues[:15] + dex_venues[:15], key=lambda v: v.est_total_cost_bps)
    best_cex = cex_venues[0] if cex_venues else None
    best_dex = dex_venues[0] if dex_venues else None

    cex_dex_spread_bps: float | None = None
    if best_cex and best_dex and best_cex.price_usd > 0:
        cex_dex_spread_bps = round(
            ((best_dex.price_usd - best_cex.price_usd) / best_cex.price_usd) * 10_000.0,
            2,
        )

    raw_recommended_bps = (
        all_venues[0].est_total_cost_bps if all_venues else 15.0
    )
    recommended_cost_bps = round(
        min(max(raw_recommended_bps, 0.0), MAX_EXECUTION_COST_BPS),
        2,
    )
    if raw_recommended_bps > MAX_EXECUTION_COST_BPS:
        warnings.append(
            f"Best venue total cost ({raw_recommended_bps:.1f} bps) exceeds backtester limit; snapshot cost capped at {MAX_EXECUTION_COST_BPS:.0f} bps."
        )

    return RadarResponse(
        symbol=sym,
        name=str(quote_entry.get("name") or sym),
        cmc_id=quote_entry.get("id") if isinstance(quote_entry.get("id"), int) else None,
        reference_price_usd=round(ref_price, 8),
        change_24h_pct=round(safe_float(usd_quote.get("percent_change_24h")), 2),
        volume_24h_usd=round(max(0.0, safe_float(usd_quote.get("volume_24h"))), 2),
        market_cap_usd=round(max(0.0, safe_float(usd_quote.get("market_cap"))), 2),
        order_size_usd=req.order_size_usd,
        best_cex=best_cex,
        best_dex=best_dex,
        cex_dex_spread_bps=cex_dex_spread_bps,
        recommended_cost_bps=recommended_cost_bps,
        venues=all_venues,
        endpoints_used=endpoints_used,
        warnings=warnings,
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )
