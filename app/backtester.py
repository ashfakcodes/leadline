"""Deterministic 4-pass quantitative backtester & trade journal counterfactual engine."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import math
import re
from typing import Any
import numpy as np

from app.schemas import (
    AICounterfactualParams,
    BacktestPassResult,
    BacktestRequest,
    EquityPoint,
    PassMetrics,
    TradeEntry,
    TradeReplayRow,
)

CRYPTO_TRADING_DAYS = 365.0
MAX_CSV_TRADES = 2000
PERIODS_PER_YEAR: dict[str, float] = {
    "5m": 365.0 * 24.0 * 12.0,
    "15m": 365.0 * 24.0 * 4.0,
    "1h": 365.0 * 24.0,
    "4h": 365.0 * 6.0,
    "1d": 365.0,
}


def periods_per_year_for(interval: str) -> float:
    """Return annualization factor matching bar granularity."""
    return PERIODS_PER_YEAR.get(interval, CRYPTO_TRADING_DAYS)


@dataclass(frozen=True)
class AlignedBar:
    """Normalized daily market bar merged with sentiment and BTC context."""

    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    btc_close: float
    fear_greed: int | None
    btc_dominance: float | None


def _format_bar_key(ts: Any, interval: str) -> str | None:
    """Normalize ISO or Unix (s/ms) bar timestamp to UTC YYYY-MM-DD or YYYY-MM-DDTHH:MM."""
    if ts is None or isinstance(ts, bool):
        return None
    dt: datetime | None = None
    if isinstance(ts, (int, float)) or (isinstance(ts, str) and ts.strip().isdigit()):
        try:
            epoch = float(ts)
            if not math.isfinite(epoch) or epoch < 0:
                return None
            if epoch >= 10**11:
                epoch /= 1000.0
            dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(ts, str):
        s = ts.strip()
        if not s:
            return None
        if s.endswith(("Z", "z")):
            s = f"{s[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(s)
            dt = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            if len(s) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", s[:10]):
                return s[:10] if interval == "1d" else s[:16]
            return None
    else:
        return None
    return dt.strftime("%Y-%m-%d") if interval == "1d" else dt.strftime("%Y-%m-%dT%H:%M")


def normalize_ohlcv_bars(
    asset_quotes: list[dict[str, Any]],
    btc_quotes: list[dict[str, Any]],
    fear_greed_by_date: dict[str, int],
    dominance_by_date: dict[str, float],
    interval: str = "1d",
) -> list[AlignedBar]:
    """Align asset OHLCV with BTC benchmark, Fear & Greed, and BTC dominance."""

    def extract_map(raw_quotes: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for row in raw_quotes:
            if not isinstance(row, dict):
                continue
            ts = row.get("time_open") or row.get("timestamp") or row.get("time_close")
            bar_key = _format_bar_key(ts, interval)
            if not bar_key:
                continue
            usd = (row.get("quote") or {}).get("USD") or {}
            if not isinstance(usd, dict):
                continue
            close = float(usd.get("close") or usd.get("price") or 0.0)
            if not math.isfinite(close) or close <= 0:
                continue
            out[bar_key] = {
                "open": float(usd.get("open") or close),
                "high": float(usd.get("high") or close),
                "low": float(usd.get("low") or close),
                "close": close,
                "volume": float(usd.get("volume") or usd.get("volume_24h") or 0.0),
            }
        return out

    asset_map = extract_map(asset_quotes)
    btc_map = extract_map(btc_quotes)
    sorted_keys = sorted(asset_map.keys())

    # Backfill initial BTC close from the earliest valid BTC bar so missing leading BTC bars don't spike alpha
    first_btc: float | None = None
    for k in sorted_keys:
        if k in btc_map:
            first_btc = btc_map[k]["close"]
            break
    if first_btc is None and btc_map:
        first_btc = btc_map[sorted(btc_map.keys())[0]]["close"]

    bars: list[AlignedBar] = []
    last_fg: int | None = None
    last_dom: float | None = None
    last_btc: float | None = first_btc

    for bar_key in sorted_keys:
        a = asset_map[bar_key]
        day_key = bar_key[:10]
        if day_key in fear_greed_by_date:
            last_fg = fear_greed_by_date[day_key]
        if day_key in dominance_by_date:
            last_dom = dominance_by_date[day_key]
        if bar_key in btc_map:
            last_btc = btc_map[bar_key]["close"]
        btc_close = last_btc if last_btc is not None else a["close"]
        bars.append(
            AlignedBar(
                date=bar_key,
                open=a["open"],
                high=a["high"],
                low=a["low"],
                close=a["close"],
                volume=a["volume"],
                btc_close=btc_close,
                fear_greed=last_fg,
                btc_dominance=last_dom,
            )
        )
    return bars


def _parse_csv_date_utc(raw: str, row_idx: int, col_name: str) -> str:
    """Validate YYYY-MM-DD or ISO-8601 date string and return UTC YYYY-MM-DD."""
    s = raw.strip()
    if not s:
        raise ValueError(f"Row {row_idx}: missing {col_name}.")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", s) and not re.match(r"^\d{4}-\d{2}-\d{2}[T ]", s):
        raise ValueError(f"Row {row_idx}: invalid {col_name} ({raw!r}); expected YYYY-MM-DD.")
    if len(s) == 10:
        try:
            return datetime.strptime(s, "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"Row {row_idx}: invalid {col_name} ({raw!r}).") from exc
    norm = f"{s[:-1]}+00:00" if s.endswith(("Z", "z")) else s
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError as exc:
        raise ValueError(f"Row {row_idx}: invalid {col_name} ({raw!r}).") from exc
    dt_utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return dt_utc.strftime("%Y-%m-%d")


def parse_trades_csv(csv_text: str) -> list[TradeEntry]:
    """Parse user-uploaded CSV trade logs into normalized TradeEntry rows."""
    cleaned = csv_text.strip()
    if not cleaned:
        raise ValueError("Trades CSV is empty.")

    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        raise ValueError("CSV must contain a header row (e.g., entry_date,exit_date,side).")

    norm_fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    if "entry_date" not in norm_fields or "exit_date" not in norm_fields:
        raise ValueError("CSV requires 'entry_date' and 'exit_date' columns (YYYY-MM-DD).")

    entries: list[TradeEntry] = []
    for idx, row in enumerate(reader, start=2):
        if len(entries) >= MAX_CSV_TRADES:
            raise ValueError(f"CSV exceeds maximum of {MAX_CSV_TRADES} trades.")
        entry_date = _parse_csv_date_utc(row.get(norm_fields["entry_date"]) or "", idx, "entry_date")
        exit_date = _parse_csv_date_utc(row.get(norm_fields["exit_date"]) or "", idx, "exit_date")
        if exit_date < entry_date:
            raise ValueError(f"Row {idx}: exit_date ({exit_date}) precedes entry_date ({entry_date}).")

        side_raw = (row.get(norm_fields.get("side", "")) or "").strip().upper()
        if not side_raw or side_raw in ("LONG", "BUY"):
            side = "LONG"
        elif side_raw in ("SHORT", "SELL"):
            side = "SHORT"
        else:
            raise ValueError(
                f"Row {idx}: invalid side {side_raw!r}; expected LONG/BUY or SHORT/SELL."
            )

        def opt_float(col: str) -> float | None:
            raw = (row.get(norm_fields.get(col, "")) or "").strip()
            if not raw:
                return None
            cleaned_num = raw.replace("$", "").replace(",", "").strip()
            if not cleaned_num:
                return None
            try:
                val = float(cleaned_num)
            except ValueError as exc:
                raise ValueError(f"Row {idx}: invalid {col} value ({raw!r}).") from exc
            if not math.isfinite(val) or val <= 0:
                raise ValueError(f"Row {idx}: {col} must be a positive finite number ({raw!r}).")
            return val

        entries.append(
            TradeEntry(
                entry_date=entry_date,
                exit_date=exit_date,
                side=side,
                entry_price=opt_float("entry_price"),
                exit_price=opt_float("exit_price"),
                size_usd=opt_float("size_usd"),
            )
        )

    if not entries:
        raise ValueError("No trade rows found in CSV.")
    return entries


def compute_metrics(
    equity: np.ndarray,
    trade_returns_pct: np.ndarray,
    btc_total_return_pct: float,
    mfe_list: list[float],
    mae_list: list[float],
    periods_per_year: float = CRYPTO_TRADING_DAYS,
) -> PassMetrics:
    """Compute Sharpe, Sortino, Profit Factor, 95% VaR/CVaR, Drawdown, and Alpha."""
    if len(equity) < 2:
        return PassMetrics(
            total_return_pct=0.0,
            cagr_pct=0.0,
            sharpe_ratio=0.0,
            sortino_ratio=0.0,
            profit_factor=0.0,
            var_95_pct=0.0,
            cvar_95_pct=0.0,
            max_drawdown_pct=0.0,
            win_rate_pct=0.0,
            alpha_vs_btc_pct=round(-btc_total_return_pct, 2),
            avg_mfe_pct=0.0,
            avg_mae_pct=0.0,
            trade_count=0,
        )

    bar_ret = np.diff(equity) / np.maximum(equity[:-1], 1e-12)
    total_ret_pct = float((equity[-1] / equity[0] - 1.0) * 100.0)
    n_bars = max(len(equity) - 1, 1)
    years = n_bars / max(periods_per_year, 1.0)
    eff_years = max(years, 1.0 / CRYPTO_TRADING_DAYS)
    ratio = max(float(equity[-1]) / max(float(equity[0]), 1e-12), 1e-9)
    log_cagr = min(max(math.log(ratio) / eff_years, -50.0), 50.0)
    cagr = math.expm1(log_cagr) * 100.0

    mean_r = float(np.mean(bar_ret))
    std_r = float(np.std(bar_ret, ddof=1)) if len(bar_ret) > 1 else 0.0
    sharpe = (mean_r / std_r) * math.sqrt(periods_per_year) if std_r > 1e-12 else 0.0

    downside = np.minimum(bar_ret, 0.0)
    downside_dev = float(np.sqrt(np.mean(downside ** 2)))
    sortino = (mean_r / downside_dev) * math.sqrt(periods_per_year) if downside_dev > 1e-12 else 0.0

    # 95% Historical VaR and Expected Shortfall (CVaR) as positive per-bar loss magnitudes
    q5 = float(np.percentile(bar_ret, 5))
    var_95 = max(0.0, -q5 * 100.0)
    tail = bar_ret[bar_ret <= q5]
    cvar_95 = max(0.0, -float(np.mean(tail)) * 100.0) if len(tail) > 0 else var_95

    peaks = np.maximum.accumulate(equity)
    drawdowns = (equity - peaks) / np.maximum(peaks, 1e-12) * 100.0
    max_dd = float(np.min(drawdowns))

    # Profit factor & win rate from trade-level returns (fallback to bar returns if 0 closed trades)
    perf_series = trade_returns_pct if len(trade_returns_pct) > 0 else bar_ret * 100.0
    wins = perf_series[perf_series > 0]
    losses = perf_series[perf_series < 0]
    gross_win = float(np.sum(wins)) if len(wins) > 0 else 0.0
    gross_loss = abs(float(np.sum(losses))) if len(losses) > 0 else 0.0
    if gross_loss > 1e-12:
        profit_factor = gross_win / gross_loss
    elif gross_win > 0:
        profit_factor = 99.99
    else:
        profit_factor = 0.0

    win_rate = (len(wins) / len(perf_series) * 100.0) if len(perf_series) > 0 else 0.0
    avg_mfe = float(np.mean(mfe_list)) if mfe_list else 0.0
    avg_mae = float(np.mean(mae_list)) if mae_list else 0.0

    return PassMetrics(
        total_return_pct=round(total_ret_pct, 2),
        cagr_pct=round(float(cagr), 2),
        sharpe_ratio=round(float(sharpe), 3),
        sortino_ratio=round(float(sortino), 3),
        profit_factor=round(float(min(profit_factor, 99.99)), 3),
        var_95_pct=round(var_95, 2),
        cvar_95_pct=round(cvar_95, 2),
        max_drawdown_pct=round(max_dd, 2),
        win_rate_pct=round(float(win_rate), 2),
        alpha_vs_btc_pct=round(total_ret_pct - btc_total_return_pct, 2),
        avg_mfe_pct=round(avg_mfe, 2),
        avg_mae_pct=round(avg_mae, 2),
        trade_count=int(len(trade_returns_pct)),
    )


def _rolling_sma(values: np.ndarray, window: int) -> np.ndarray:
    out = np.full(len(values), np.nan, dtype=float)
    if window <= 0 or len(values) < window:
        return out
    csum = np.cumsum(np.insert(values, 0, 0.0))
    out[window - 1 :] = (csum[window:] - csum[:-window]) / window
    return out


def _generate_signal_weights(
    bars: list[AlignedBar],
    strategy: str,
    fast_window: int = 7,
    slow_window: int = 21,
) -> np.ndarray:
    """Compute base signal weights in [0, 1] using strictly lagged (t-1) information."""
    n = len(bars)
    closes = np.array([b.close for b in bars], dtype=float)
    raw = np.zeros(n, dtype=float)

    if strategy == "buy_and_hold":
        raw[:] = 1.0
    elif strategy == "momentum_crossover":
        eff_fast = fast_window if n > slow_window else max(2, min(fast_window, max(n // 4, 2)))
        eff_slow = slow_window if n > slow_window else max(eff_fast + 2, min(slow_window, max(n // 2, 4)))
        fast = _rolling_sma(closes, eff_fast)
        slow = _rolling_sma(closes, eff_slow)
        for i in range(n):
            if not np.isnan(fast[i]) and not np.isnan(slow[i]):
                raw[i] = 1.0 if fast[i] > slow[i] else 0.0
    elif strategy == "mean_reversion":
        base_win = max(fast_window, 10)
        win = base_win if n > base_win + 2 else max(2, min(base_win, max(n // 2, 4), n - 2))
        in_pos = False
        for i in range(win, n):
            slice_c = closes[i - win + 1 : i + 1]
            mu = float(np.mean(slice_c))
            sigma = float(np.std(slice_c, ddof=1))
            z = (closes[i] - mu) / sigma if sigma > 1e-12 else 0.0
            if not in_pos and z < -0.75:
                in_pos = True
            elif in_pos and z >= 0.25:
                in_pos = False
            raw[i] = 1.0 if in_pos else 0.0

    # Lag signal by 1 bar so bar t return uses bar t-1 close signal (no lookahead bias)
    lagged = np.zeros(n, dtype=float)
    if n > 1:
        lagged[1:] = raw[:-1]
    return lagged


def compute_regime_breakdown(pass_result: BacktestPassResult) -> dict[str, Any]:
    """Compute per-regime performance across Fear/Neutral/Greed and Volatility halves."""
    curve = pass_result.equity_curve
    if len(curve) < 2:
        return {"sentiment": {}, "volatility": {}}

    bar_rows: list[tuple[float, int | None, float]] = []
    for i in range(1, len(curve)):
        prev_eq = max(curve[i - 1].equity, 1e-12)
        eq_ret = (curve[i].equity / prev_eq) - 1.0
        prev_px = max(curve[i - 1].price, 1e-12)
        px_move = abs((curve[i].price / prev_px) - 1.0)
        bar_rows.append((eq_ret, curve[i - 1].fear_greed, px_move))

    def summarize(rets: list[float]) -> dict[str, Any]:
        if not rets:
            return {"bars": 0, "cum_return_pct": 0.0, "mean_bar_pct": 0.0, "win_bar_pct": 0.0, "worst_bar_pct": 0.0}
        arr = np.array(rets, dtype=float)
        cum = float((np.prod(1.0 + arr) - 1.0) * 100.0)
        active = arr[arr != 0.0]
        win_pct = float(np.sum(active > 0) / len(active) * 100.0) if len(active) > 0 else 0.0
        return {
            "bars": int(len(arr)),
            "cum_return_pct": round(cum, 2),
            "mean_bar_pct": round(float(np.mean(arr) * 100.0), 3),
            "win_bar_pct": round(win_pct, 1),
            "worst_bar_pct": round(float(np.min(arr) * 100.0), 2),
        }

    fear_rets = [r for r, fg, _ in bar_rows if fg is not None and fg <= 30]
    neutral_rets = [r for r, fg, _ in bar_rows if fg is not None and 30 < fg < 70]
    greed_rets = [r for r, fg, _ in bar_rows if fg is not None and fg >= 70]
    unlabeled_rets = [r for r, fg, _ in bar_rows if fg is None]

    med_vol = float(np.median([v for _, _, v in bar_rows]))
    low_vol_rets = [r for r, _, v in bar_rows if v <= med_vol]
    high_vol_rets = [r for r, _, v in bar_rows if v > med_vol]

    sentiment = {
        "fear_le_30": summarize(fear_rets),
        "neutral_31_69": summarize(neutral_rets),
        "greed_ge_70": summarize(greed_rets),
    }
    if unlabeled_rets:
        sentiment["unlabeled"] = summarize(unlabeled_rets)

    return {
        "sentiment": sentiment,
        "volatility": {
            "low_vol_half": summarize(low_vol_rets),
            "high_vol_half": summarize(high_vol_rets),
        },
    }


def _weight_side(weight: float) -> int:
    return 1 if weight > 0.0 else (-1 if weight < 0.0 else 0)


def _close_tracked_trade(
    bars: list[AlignedBar],
    weights: np.ndarray,
    open_idx: int,
    exit_idx: int,
    open_side: int,
    cost_bps: float,
) -> TradeReplayRow:
    active_slice = np.abs(weights[open_idx + 1 : exit_idx + 1])
    eff_weight = float(np.mean(active_slice)) if len(active_slice) > 0 else abs(float(weights[open_idx]))
    side = "SHORT" if open_side < 0 else "LONG"
    return _build_trade_row(
        bars,
        open_idx,
        exit_idx,
        eff_weight,
        cost_bps,
        side,
        include_entry_bar=False,
    )


def _simulate_weights(
    bars: list[AlignedBar],
    weights: np.ndarray,
    initial_capital: float,
    cost_bps: float,
    pass_id: str,
    name: str,
    description: str,
    periods_per_year: float = CRYPTO_TRADING_DAYS,
    override_trades: list[TradeReplayRow] | None = None,
    extra_bar_returns: np.ndarray | None = None,
) -> BacktestPassResult:
    """Simulate daily portfolio equity and extract trade-level MFE/MAE replay rows."""
    n = len(bars)
    closes = np.array([b.close for b in bars], dtype=float)
    btc_closes = np.array([b.btc_close for b in bars], dtype=float)

    equity = np.zeros(n, dtype=float)
    equity[0] = initial_capital
    btc_equity = initial_capital * (btc_closes / max(btc_closes[0], 1e-12))

    cost_rate = cost_bps / 10_000.0
    trades: list[TradeReplayRow] = []
    open_idx: int | None = None
    open_side = 0
    track_trades = override_trades is None

    for i in range(1, n):
        # Portfolio starts in cash at bar 0 close; entry into weights[1] incurs initial turnover
        prev_w = 0.0 if i == 1 else float(weights[i - 1])
        w = float(weights[i])
        asset_ret = (float(closes[i]) / max(float(closes[i - 1]), 1e-12)) - 1.0
        turnover = abs(w - prev_w)
        fee_drag = turnover * cost_rate
        extra_ret = float(extra_bar_returns[i]) if extra_bar_returns is not None else 0.0
        port_ret = (w * asset_ret) + extra_ret - fee_drag
        equity[i] = max(equity[i - 1] * (1.0 + port_ret), 1e-6)

        if track_trades:
            prev_side = _weight_side(prev_w)
            curr_side = _weight_side(w)
            if prev_side != 0 and curr_side != prev_side and open_idx is not None:
                trades.append(
                    _close_tracked_trade(bars, weights, open_idx, i - 1, open_side, cost_bps)
                )
                open_idx = None
                open_side = 0
            if curr_side != 0 and open_idx is None:
                open_idx = i - 1
                open_side = curr_side

    if track_trades and open_idx is not None and n - 1 > open_idx:
        trades.append(
            _close_tracked_trade(bars, weights, open_idx, n - 1, open_side, cost_bps)
        )

    final_trades = override_trades if override_trades is not None else trades

    peaks = np.maximum.accumulate(equity)
    dd_series = (equity - peaks) / np.maximum(peaks, 1e-12) * 100.0

    curve = [
        EquityPoint(
            date=bars[i].date,
            equity=round(float(equity[i]), 2),
            drawdown_pct=round(float(dd_series[i]), 2),
            price=round(bars[i].close, 6),
            fear_greed=bars[i].fear_greed,
            btc_dominance=round(bars[i].btc_dominance, 2) if bars[i].btc_dominance is not None else None,
            btc_equity=round(float(btc_equity[i]), 2),
        )
        for i in range(n)
    ]

    btc_total_ret = float((btc_closes[-1] / btc_closes[0] - 1.0) * 100.0) if n > 1 else 0.0
    trade_rets = np.array([t.net_return_pct for t in final_trades], dtype=float)
    metrics = compute_metrics(
        equity=equity,
        trade_returns_pct=trade_rets,
        btc_total_return_pct=btc_total_ret,
        mfe_list=[t.mfe_pct for t in final_trades],
        mae_list=[t.mae_pct for t in final_trades],
        periods_per_year=periods_per_year,
    )
    return BacktestPassResult(
        pass_id=pass_id,
        name=name,
        description=description,
        metrics=metrics,
        equity_curve=curve,
        trades=final_trades,
    )


def _build_trade_row(
    bars: list[AlignedBar],
    entry_idx: int,
    exit_idx: int,
    weight: float,
    cost_bps: float,
    side: str,
    custom_entry_price: float | None = None,
    custom_exit_price: float | None = None,
    *,
    include_entry_bar: bool = True,
) -> TradeReplayRow:
    entry_p = custom_entry_price if custom_entry_price is not None else bars[entry_idx].close
    exit_p = custom_exit_price if custom_exit_price is not None else bars[exit_idx].close
    entry_denom = max(entry_p, 1e-12)
    excursion_start = entry_idx + 1 if (not include_entry_bar and exit_idx > entry_idx) else entry_idx
    window = bars[excursion_start : exit_idx + 1]
    highs = [b.high for b in window]
    lows = [b.low for b in window]

    if side == "SHORT":
        gross_ret = ((entry_p - exit_p) / entry_denom) * 100.0
        mfe = ((entry_p - min(lows)) / entry_denom) * 100.0
        mae = ((entry_p - max(highs)) / entry_denom) * 100.0
    else:
        gross_ret = ((exit_p - entry_p) / entry_denom) * 100.0
        mfe = ((max(highs) - entry_p) / entry_denom) * 100.0
        mae = ((min(lows) - entry_p) / entry_denom) * 100.0

    # Round-trip execution cost drag = 2 * one-way cost_bps
    round_trip_pct = (2.0 * cost_bps) / 100.0
    net_ret = (gross_ret - round_trip_pct) * weight
    btc_denom = max(bars[entry_idx].btc_close, 1e-12)
    btc_ret = ((bars[exit_idx].btc_close / btc_denom) - 1.0) * 100.0

    return TradeReplayRow(
        entry_date=bars[entry_idx].date,
        exit_date=bars[exit_idx].date,
        side="SHORT" if side == "SHORT" else "LONG",
        entry_price=round(entry_p, 6),
        exit_price=round(exit_p, 6),
        position_weight=round(weight, 3),
        gross_return_pct=round(gross_ret, 2),
        net_return_pct=round(net_ret, 2),
        mfe_pct=round(mfe, 2),
        mae_pct=round(mae, 2),
        fear_greed_entry=bars[entry_idx].fear_greed,
        btc_return_pct=round(btc_ret, 2),
    )


def sentiment_multiplier(
    fear_greed: int | None,
    fear_threshold_boost: int = 30,
    greed_threshold_cut: int = 75,
) -> float:
    """Return position-sizing multiplier for a Fear & Greed reading."""
    if fear_greed is None:
        return 1.0
    if fear_greed <= fear_threshold_boost:
        return 1.25
    if fear_greed >= greed_threshold_cut:
        return 0.50
    return 1.0


def realized_vol_scalar(
    rets: np.ndarray,
    idx: int,
    target_vol_pct: float = 35.0,
    max_leverage: float = 1.25,
    periods_per_year: float = CRYPTO_TRADING_DAYS,
    default_vol: float | None = None,
) -> float:
    """Compute inverse-volatility position scalar from trailing 14-bar returns."""
    win = rets[max(1, idx - 13) : idx + 1]
    if len(win) < 3:
        if default_vol is None:
            return 1.0
        realized = default_vol
    else:
        realized = float(np.std(win, ddof=1)) * math.sqrt(periods_per_year)
    if realized <= 1e-6:
        if default_vol is None:
            return 1.0
        realized = 1e-6
    target_annual = target_vol_pct / 100.0
    return min(max(target_annual / realized, 0.25), max_leverage)


def _sentiment_scale_weights(
    bars: list[AlignedBar],
    base_weights: np.ndarray,
    fear_threshold_boost: int = 30,
    greed_threshold_cut: int = 75,
) -> np.ndarray:
    scaled = base_weights.copy()
    for i, b in enumerate(bars):
        if scaled[i] > 0:
            scaled[i] *= sentiment_multiplier(
                b.fear_greed,
                fear_threshold_boost=fear_threshold_boost,
                greed_threshold_cut=greed_threshold_cut,
            )
    return scaled


def _volatility_kelly_weights(
    bars: list[AlignedBar],
    base_weights: np.ndarray,
    target_vol_pct: float = 35.0,
    max_leverage: float = 1.25,
    periods_per_year: float = CRYPTO_TRADING_DAYS,
) -> np.ndarray:
    closes = np.array([b.close for b in bars], dtype=float)
    rets = np.zeros(len(closes), dtype=float)
    if len(closes) > 1:
        rets[1:] = np.diff(closes) / np.maximum(closes[:-1], 1e-12)

    scaled = base_weights.copy()
    for i in range(len(bars)):
        if scaled[i] <= 0 or i < 3:
            continue
        scaled[i] *= realized_vol_scalar(
            rets,
            i,
            target_vol_pct=target_vol_pct,
            max_leverage=max_leverage,
            periods_per_year=periods_per_year,
        )
    return scaled


def _run_csv_journal_passes(
    bars: list[AlignedBar],
    trades: list[TradeEntry],
    req: BacktestRequest,
) -> list[BacktestPassResult]:
    """Replay explicit user CSV trades across 4 counterfactual lenses."""
    ppy = periods_per_year_for(req.interval)
    date_to_idx = {b.date: idx for idx, b in enumerate(bars)}
    n = len(bars)

    first_day = bars[0].date[:10]
    last_day = bars[-1].date[:10]
    in_range_trades = [
        tr for tr in trades if not (tr.exit_date < first_day or tr.entry_date > last_day)
    ]
    if not in_range_trades:
        raise ValueError(
            f"No CSV trades fall within the fetched bar range ({first_day} to {last_day})."
        )

    def resolve_idx(target_date: str, nearest_after: bool) -> int:
        if target_date in date_to_idx:
            return date_to_idx[target_date]
        last_ok: int | None = None
        for idx, b in enumerate(bars):
            bar_key = b.date[: len(target_date)]
            if nearest_after and bar_key >= target_date:
                return idx
            if not nearest_after and bar_key <= target_date:
                last_ok = idx
        if not nearest_after:
            return last_ok if last_ok is not None else 0
        return n - 1

    # Build daily weights and exact fill-price/same-day return adjustments from CSV trades
    base_w = np.zeros(n, dtype=float)
    sent_w = np.zeros(n, dtype=float)
    vol_w = np.zeros(n, dtype=float)
    base_extra = np.zeros(n, dtype=float)
    sent_extra = np.zeros(n, dtype=float)
    vol_gross_extra = np.zeros(n, dtype=float)
    vol_net_extra = np.zeros(n, dtype=float)

    closes = np.array([b.close for b in bars], dtype=float)
    daily_rets = np.zeros(n, dtype=float)
    if n > 1:
        daily_rets[1:] = np.diff(closes) / np.maximum(closes[:-1], 1e-12)

    replay_rows_pass1: list[TradeReplayRow] = []
    replay_rows_pass2: list[TradeReplayRow] = []
    replay_rows_pass3: list[TradeReplayRow] = []
    replay_rows_pass4: list[TradeReplayRow] = []
    net_round_trip_rate = (2.0 * req.execution_cost_bps) / 10_000.0

    for tr in in_range_trades:
        e_idx = resolve_idx(tr.entry_date, nearest_after=True)
        x_idx = max(e_idx, resolve_idx(tr.exit_date, nearest_after=False))
        dir_sign = -1.0 if tr.side == "SHORT" else 1.0
        base_size = min((tr.size_usd / req.initial_capital_usd), 1.5) if tr.size_usd else 1.0

        fg_mult = sentiment_multiplier(bars[e_idx].fear_greed)
        vol_mult = realized_vol_scalar(
            daily_rets,
            e_idx,
            target_vol_pct=35.0,
            max_leverage=1.25,
            periods_per_year=ppy,
            default_vol=0.45,
        )
        s_sent = base_size * fg_mult
        s_vol = base_size * vol_mult

        if e_idx == x_idx:
            # Same-bar trade: never leak pre-entry bar [e_idx-1 -> e_idx], and still count bar-0 trades
            target_bar = max(x_idx, 1) if n > 1 else 0
            entry_p = tr.entry_price if tr.entry_price is not None else float(closes[e_idx])
            exit_p = tr.exit_price if tr.exit_price is not None else float(closes[x_idx])
            unit_ret = dir_sign * ((exit_p / max(entry_p, 1e-12)) - 1.0)
            base_extra[target_bar] += base_size * unit_ret
            sent_extra[target_bar] += s_sent * unit_ret
            vol_gross_extra[target_bar] += s_vol * unit_ret
            vol_net_extra[target_bar] += s_vol * (unit_ret - net_round_trip_rate)
        else:
            for j in range(e_idx + 1, x_idx + 1):
                base_w[j] += dir_sign * base_size
                sent_w[j] += dir_sign * s_sent
                vol_w[j] += dir_sign * s_vol

            if tr.entry_price is not None or tr.exit_price is not None:
                c_e = max(float(closes[e_idx]), 1e-12)
                c_x = float(closes[x_idx])
                entry_p = max(tr.entry_price if tr.entry_price is not None else c_e, 1e-12)
                exit_p = tr.exit_price if tr.exit_price is not None else c_x
                if x_idx == e_idx + 1:
                    unit_delta = ((exit_p / entry_p) - 1.0) - ((c_x / c_e) - 1.0)
                    for arr, sz in (
                        (base_extra, base_size),
                        (sent_extra, s_sent),
                        (vol_gross_extra, s_vol),
                        (vol_net_extra, s_vol),
                    ):
                        arr[x_idx] += dir_sign * sz * unit_delta
                else:
                    entry_delta = (float(closes[e_idx + 1]) / entry_p) - (float(closes[e_idx + 1]) / c_e)
                    c_prev_x = max(float(closes[x_idx - 1]), 1e-12)
                    exit_delta = (exit_p - c_x) / c_prev_x
                    for arr, sz in (
                        (base_extra, base_size),
                        (sent_extra, s_sent),
                        (vol_gross_extra, s_vol),
                        (vol_net_extra, s_vol),
                    ):
                        arr[e_idx + 1] += dir_sign * sz * entry_delta
                        arr[x_idx] += dir_sign * sz * exit_delta

        replay_rows_pass1.append(
            _build_trade_row(bars, e_idx, x_idx, base_size, 0.0, tr.side, tr.entry_price, tr.exit_price)
        )
        replay_rows_pass2.append(
            _build_trade_row(bars, e_idx, x_idx, s_sent, 0.0, tr.side, tr.entry_price, tr.exit_price)
        )
        replay_rows_pass3.append(
            _build_trade_row(bars, e_idx, x_idx, s_vol, 0.0, tr.side, tr.entry_price, tr.exit_price)
        )
        replay_rows_pass4.append(
            _build_trade_row(bars, e_idx, x_idx, s_vol, req.execution_cost_bps, tr.side, tr.entry_price, tr.exit_price)
        )

    # Cap concurrent overlapping CSV exposure so stacked positions cannot blow up portfolio equity
    base_w = np.clip(base_w, -1.5, 1.5)
    sent_w = np.clip(sent_w, -2.0, 2.0)
    vol_w = np.clip(vol_w, -2.0, 2.0)

    configs = [
        ("pass_1_journal_gross", "Pass 1: Logged Trades (Gross)", "Exact CSV entries replayed at 0 bps friction.", base_w, 0.0, replay_rows_pass1, base_extra),
        ("pass_2_sentiment_scaled", "Pass 2: Sentiment-Filtered", "Scales entry weight 1.25x in Fear (<=30) and 0.5x in Greed (>=75).", sent_w, 0.0, replay_rows_pass2, sent_extra),
        ("pass_3_vol_targeted", "Pass 3: Vol-Targeted Sizing", "Normalizes each entry by 14d realized volatility (35% target).", vol_w, 0.0, replay_rows_pass3, vol_gross_extra),
        ("pass_4_cost_adjusted", f"Pass 4: Net @ Current {req.execution_cost_bps} bps", f"Stress-tests Pass 3 using current {req.execution_cost_bps} bps CEX/DEX friction assumption.", vol_w, req.execution_cost_bps, replay_rows_pass4, vol_net_extra),
    ]

    return [
        _simulate_weights(
            bars,
            w_arr,
            req.initial_capital_usd,
            bps,
            pid,
            title,
            desc,
            periods_per_year=ppy,
            override_trades=t_rows,
            extra_bar_returns=extra_arr,
        )
        for pid, title, desc, w_arr, bps, t_rows, extra_arr in configs
    ]


def run_four_pass_backtest(
    bars: list[AlignedBar],
    req: BacktestRequest,
) -> list[BacktestPassResult]:
    """Run 4 comparative quantitative backtest passes on aligned CMC history."""
    if len(bars) < 5:
        raise ValueError("Need at least 5 OHLCV bars to run quantitative backtesting.")

    if req.strategy == "custom_csv":
        if not req.trades_csv:
            raise ValueError("strategy='custom_csv' requires trades_csv content.")
        parsed_trades = parse_trades_csv(req.trades_csv)
        return _run_csv_journal_passes(bars, parsed_trades, req)

    ppy = periods_per_year_for(req.interval)
    base_w = _generate_signal_weights(bars, req.strategy)
    sent_w = _sentiment_scale_weights(bars, base_w)
    vol_w = _volatility_kelly_weights(bars, base_w, periods_per_year=ppy)
    # Pass 4 combines vol-targeted sizing + real observed execution cost from Radar
    net_w = vol_w.copy()

    return [
        _simulate_weights(
            bars,
            base_w,
            req.initial_capital_usd,
            0.0,
            "pass_1_baseline",
            "Pass 1: Baseline Signal",
            f"Unfiltered {req.strategy} with fixed 100% sizing and 0 bps friction.",
            periods_per_year=ppy,
        ),
        _simulate_weights(
            bars,
            sent_w,
            req.initial_capital_usd,
            0.0,
            "pass_2_sentiment",
            "Pass 2: Fear & Greed Scaled",
            "Boosts exposure 1.25x in Fear (<=30) and trims to 0.5x in Greed (>=75).",
            periods_per_year=ppy,
        ),
        _simulate_weights(
            bars,
            vol_w,
            req.initial_capital_usd,
            0.0,
            "pass_3_vol_kelly",
            "Pass 3: Volatility-Targeted",
            "Scales exposure inversely to 14-bar realized volatility (35% annual vol target).",
            periods_per_year=ppy,
        ),
        _simulate_weights(
            bars,
            net_w,
            req.initial_capital_usd,
            req.execution_cost_bps,
            "pass_4_net_execution",
            f"Pass 4: Net @ Current {req.execution_cost_bps} bps",
            f"Stress-tests Pass 3 with today's {req.execution_cost_bps} bps CEX/DEX friction assumption.",
            periods_per_year=ppy,
        ),
    ]


def run_counterfactual_pass(
    bars: list[AlignedBar],
    req: BacktestRequest,
    params: AICounterfactualParams,
) -> BacktestPassResult:
    """Deterministically simulate the AI-recommended parameters on real historical bars."""
    ppy = periods_per_year_for(req.interval)
    strategy = "momentum_crossover" if req.strategy == "custom_csv" else req.strategy
    eff_slow = max(params.slow_window, params.fast_window + 2)
    base_w = _generate_signal_weights(
        bars,
        strategy=strategy,
        fast_window=params.fast_window,
        slow_window=eff_slow,
    )
    sent_w = _sentiment_scale_weights(
        bars,
        base_w,
        fear_threshold_boost=params.fear_threshold_boost,
        greed_threshold_cut=params.greed_threshold_cut,
    )
    vol_w = _volatility_kelly_weights(
        bars,
        sent_w,
        target_vol_pct=params.target_vol_pct,
        max_leverage=params.max_leverage,
        periods_per_year=ppy,
    )
    return _simulate_weights(
        bars,
        vol_w,
        req.initial_capital_usd,
        req.execution_cost_bps,
        "pass_5_ai_counterfactual",
        "AI Counterfactual Replay",
        (
            f"Fast={params.fast_window}/Slow={eff_slow}, "
            f"F&G[{params.fear_threshold_boost},{params.greed_threshold_cut}], "
            f"VolTarget={params.target_vol_pct}% @ current {req.execution_cost_bps} bps assumption"
        ),
        periods_per_year=ppy,
    )
