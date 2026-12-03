"""Unit tests for Leadline quantitative backtester & CSV replay."""

from datetime import datetime, timedelta, timezone
import math
import numpy as np
import pytest

from app.backtester import (
    AlignedBar,
    _simulate_weights,
    compute_metrics,
    normalize_ohlcv_bars,
    parse_trades_csv,
    run_counterfactual_pass,
    run_four_pass_backtest,
)
from app.schemas import AICounterfactualParams, BacktestRequest


def _make_bars(days: int = 60) -> list[AlignedBar]:
    start = datetime(2026, 8, 1, tzinfo=timezone.utc)
    bars: list[AlignedBar] = []
    price = 100.0
    btc = 60000.0
    for i in range(days):
        dt = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        # Oscillating uptrend so momentum crossover generates multiple trades
        step = 0.018 * np.sin(i / 4.0) + 0.004
        price = price * (1.0 + step)
        btc = btc * (1.0 + 0.002)
        fg = 22 if i % 15 < 5 else (82 if i % 15 > 10 else 50)
        bars.append(
            AlignedBar(
                date=dt,
                open=float(price * 0.995),
                high=float(price * 1.02),
                low=float(price * 0.98),
                close=float(price),
                volume=1_000_000.0,
                btc_close=float(btc),
                fear_greed=fg,
                btc_dominance=54.5,
            )
        )
    return bars


def test_compute_metrics_risk_measures() -> None:
    equity = np.array([10000.0, 10200.0, 9900.0, 10400.0, 10100.0, 10800.0])
    trade_rets = np.array([2.0, -2.94, 5.05, -2.88, 6.93])
    m = compute_metrics(
        equity=equity,
        trade_returns_pct=trade_rets,
        btc_total_return_pct=4.0,
        mfe_list=[3.0, 1.0, 6.0, 0.5, 7.5],
        mae_list=[-0.5, -3.5, -1.0, -3.0, -0.2],
    )
    assert m.total_return_pct == pytest.approx(8.0, abs=0.01)
    assert m.alpha_vs_btc_pct == pytest.approx(4.0, abs=0.01)
    assert m.profit_factor > 1.0
    assert m.var_95_pct > 0.0
    assert m.cvar_95_pct >= m.var_95_pct
    assert m.max_drawdown_pct < 0.0
    assert m.sharpe_ratio != 0.0
    assert m.sortino_ratio != 0.0
    assert m.trade_count == 5


def test_four_pass_backtest_and_cost_drag() -> None:
    bars = _make_bars(60)
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="momentum_crossover",
        execution_cost_bps=35.0,
    )
    passes = run_four_pass_backtest(bars, req)
    assert len(passes) == 4
    assert passes[3].metrics.trade_count > 0
    # Pass 3 (0 bps) and Pass 4 (35 bps) share the same sizing weights, so Pass 4 net return < Pass 3
    assert passes[3].metrics.total_return_pct < passes[2].metrics.total_return_pct

    cf = run_counterfactual_pass(
        bars,
        req,
        AICounterfactualParams(
            fast_window=5,
            slow_window=15,
            fear_threshold_boost=25,
            greed_threshold_cut=78,
            target_vol_pct=30.0,
            max_leverage=1.0,
        ),
    )
    assert cf.pass_id == "pass_5_ai_counterfactual"
    assert len(cf.equity_curve) == len(bars)


def test_parse_csv_and_replay_four_passes() -> None:
    bars = _make_bars(40)
    csv_text = (
        "entry_date,exit_date,side,size_usd\n"
        f"{bars[2].date},{bars[10].date},LONG,5000\n"
        f"{bars[15].date},{bars[28].date},SHORT,5000\n"
    )
    parsed = parse_trades_csv(csv_text)
    assert len(parsed) == 2
    assert parsed[1].side == "SHORT"

    req = BacktestRequest(
        symbol="ETH",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="custom_csv",
        execution_cost_bps=20.0,
        trades_csv=csv_text,
    )
    passes = run_four_pass_backtest(bars, req)
    assert len(passes) == 4
    assert all(p.metrics.trade_count == 2 for p in passes)


def test_normalize_ohlcv_bars_aligns_context() -> None:
    asset = [
        {"time_open": "2026-10-01T00:00:00Z", "quote": {"USD": {"open": 10, "high": 12, "low": 9, "close": 11, "volume": 100}}},
        {"time_open": "2026-10-02T00:00:00Z", "quote": {"USD": {"open": 11, "high": 13, "low": 10, "close": 12, "volume": 120}}},
    ]
    btc = [
        {"time_open": "2026-10-01T00:00:00Z", "quote": {"USD": {"close": 60000}}},
    ]
    bars = normalize_ohlcv_bars(
        asset,
        btc,
        fear_greed_by_date={"2026-10-01": 42},
        dominance_by_date={"2026-10-01": 55.2},
    )
    assert len(bars) == 2
    assert bars[1].fear_greed == 42
    assert bars[1].btc_close == 60000.0


def test_normalize_quotes_historical_fallback_shape() -> None:
    asset = [
        {"timestamp": "2026-10-01T00:00:00Z", "quote": {"USD": {"price": 150.0, "volume_24h": 5000.0}}},
        {"timestamp": "2026-10-02T00:00:00Z", "quote": {"USD": {"price": 155.0, "volume_24h": 6000.0}}},
    ]
    bars = normalize_ohlcv_bars(asset, asset, fear_greed_by_date={}, dominance_by_date={})
    assert len(bars) == 2
    assert bars[0].close == 150.0
    assert bars[1].volume == 6000.0


def test_normalize_intraday_preserves_hourly_bars() -> None:
    asset = [
        {"time_open": "2026-10-01T01:00:00Z", "quote": {"USD": {"close": 150.0}}},
        {"time_open": "2026-10-01T02:00:00Z", "quote": {"USD": {"close": 152.0}}},
        {"time_open": "2026-10-01T03:00:00Z", "quote": {"USD": {"close": 151.0}}},
    ]
    bars = normalize_ohlcv_bars(
        asset,
        asset,
        fear_greed_by_date={"2026-10-01": 55},
        dominance_by_date={},
        interval="1h",
    )
    assert len(bars) == 3
    assert [b.date for b in bars] == ["2026-10-01T01:00", "2026-10-01T02:00", "2026-10-01T03:00"]
    assert all(b.fear_greed == 55 for b in bars)


def test_short_window_momentum_generates_trades() -> None:
    bars = _make_bars(7)
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="momentum_crossover",
        execution_cost_bps=15.0,
    )
    passes = run_four_pass_backtest(bars, req)
    assert len(passes) == 4
    assert passes[0].metrics.trade_count >= 1


def test_csv_exit_date_resolves_to_nearest_prior_bar() -> None:
    bars = _make_bars(10)
    missing_date = bars[5].date
    expected_exit = bars[4].date
    del bars[5]

    csv_text = f"entry_date,exit_date,side,size_usd\n{bars[1].date},{missing_date},LONG,5000\n"
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="custom_csv",
        execution_cost_bps=15.0,
        trades_csv=csv_text,
    )
    passes = run_four_pass_backtest(bars, req)
    assert passes[0].trades[0].exit_date == expected_exit


def test_parse_trades_csv_currency_formatting_and_bad_numbers() -> None:
    csv_ok = (
        "entry_date,exit_date,side,entry_price,exit_price,size_usd\n"
        '2026-08-01,2026-08-05,LONG,"$1,250.50","$1,400","$5,000"\n'
    )
    rows = parse_trades_csv(csv_ok)
    assert rows[0].entry_price == 1250.5
    assert rows[0].exit_price == 1400.0
    assert rows[0].size_usd == 5000.0

    csv_bad = (
        "entry_date,exit_date,side,size_usd\n"
        "2026-08-01,2026-08-05,LONG,not_a_number\n"
    )
    with pytest.raises(ValueError, match="Row 2: invalid size_usd"):
        parse_trades_csv(csv_bad)


def test_mean_reversion_minimum_five_bars() -> None:
    bars = _make_bars(5)
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="mean_reversion",
        execution_cost_bps=15.0,
    )
    passes = run_four_pass_backtest(bars, req)
    assert len(passes) == 4
    assert all(len(p.equity_curve) == 5 for p in passes)


def test_run_four_pass_requires_five_bars() -> None:
    bars = _make_bars(4)
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
    )
    with pytest.raises(ValueError, match="at least 5 OHLCV bars"):
        run_four_pass_backtest(bars, req)


def test_compute_metrics_large_cagr_no_overflow_and_edge_cases() -> None:
    # Large ratio over 1 bar clamps log_cagr instead of raising OverflowError
    huge = compute_metrics(
        equity=np.array([100.0, 1e12]),
        trade_returns_pct=np.array([999.0]),
        btc_total_return_pct=0.0,
        mfe_list=[10.0],
        mae_list=[0.0],
    )
    assert math.isfinite(huge.cagr_pct)
    assert huge.profit_factor == 99.99

    single = compute_metrics(
        equity=np.array([10000.0]),
        trade_returns_pct=np.array([]),
        btc_total_return_pct=5.0,
        mfe_list=[],
        mae_list=[],
    )
    assert single.total_return_pct == 0.0
    assert single.alpha_vs_btc_pct == -5.0


def test_csv_validation_rejects_bad_values_and_filters_out_of_range() -> None:
    for bad_num in ("inf", "nan", "-50", "0"):
        csv_bad = f"entry_date,exit_date,side,size_usd\n2026-08-01,2026-08-05,LONG,{bad_num}\n"
        with pytest.raises(ValueError, match="positive finite number"):
            parse_trades_csv(csv_bad)

    with pytest.raises(ValueError, match="invalid side"):
        parse_trades_csv("entry_date,exit_date,side\n2026-08-01,2026-08-05,HOLD\n")

    with pytest.raises(ValueError, match="precedes entry_date"):
        parse_trades_csv("entry_date,exit_date,side\n2026-08-10,2026-08-05,LONG\n")

    bars = _make_bars(10)
    req_all_outside = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        strategy="custom_csv",
        trades_csv="entry_date,exit_date,side\n2025-01-01,2025-01-05,LONG\n",
    )
    with pytest.raises(ValueError, match="No CSV trades fall within"):
        run_four_pass_backtest(bars, req_all_outside)

    req_partial = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        strategy="custom_csv",
        trades_csv=(
            "entry_date,exit_date,side,size_usd\n"
            "2025-01-01,2025-01-05,LONG,5000\n"
            f"{bars[1].date},{bars[6].date},LONG,5000\n"
        ),
    )
    passes = run_four_pass_backtest(bars, req_partial)
    assert passes[0].metrics.trade_count == 1


def test_normalize_ohlcv_bars_non_utc_offset_and_btc_backfill() -> None:
    asset = [
        {"time_open": "2026-10-01T23:00:00-02:00", "quote": {"USD": {"close": 100.0}}},
        {"time_open": "2026-10-03T00:00:00Z", "quote": {"USD": {"close": 110.0}}},
    ]
    # First asset bar (2026-10-02 UTC) has no BTC bar yet; should backfill from 2026-10-03 BTC close
    btc = [
        {"time_open": "2026-10-03T00:00:00Z", "quote": {"USD": {"close": 65000.0}}},
    ]
    bars_1d = normalize_ohlcv_bars(asset, btc, {}, {}, interval="1d")
    assert [b.date for b in bars_1d] == ["2026-10-02", "2026-10-03"]
    assert bars_1d[0].btc_close == 65000.0

    bars_1h = normalize_ohlcv_bars(asset, btc, {}, {}, interval="1h")
    assert bars_1h[0].date == "2026-10-02T01:00"


def test_simulate_weights_exact_exit_bar_excludes_flat_and_pre_entry_bars() -> None:
    bars = [
        # Bar 0: signal forms at close=100; pre-entry intraday extremes (70..130) must NOT leak into MFE/MAE
        AlignedBar("2026-10-01", 95.0, 130.0, 70.0, 100.0, 1000.0, 50000.0, 50, 55.0),
        # Bar 1: active interval [0 -> 1]
        AlignedBar("2026-10-02", 100.0, 112.0, 96.0, 108.0, 1000.0, 51000.0, 50, 55.0),
        # Bar 2: active interval [1 -> 2], exit at close=110
        AlignedBar("2026-10-03", 108.0, 115.0, 102.0, 110.0, 1000.0, 52000.0, 50, 55.0),
        # Bar 3: flat (weight=0.0) crashes to 50; must NOT affect closed trade's exit_date, return, or MAE
        AlignedBar("2026-10-04", 110.0, 140.0, 40.0, 50.0, 1000.0, 40000.0, 50, 55.0),
    ]
    weights = np.array([0.0, 0.5, 1.5, 0.0], dtype=float)
    res = _simulate_weights(
        bars,
        weights,
        initial_capital=10000.0,
        cost_bps=0.0,
        pass_id="p_test",
        name="Test",
        description="Test exact exit bar",
    )
    assert len(res.trades) == 1
    tr = res.trades[0]
    assert tr.entry_date == "2026-10-01"
    assert tr.exit_date == "2026-10-03"
    assert tr.entry_price == 100.0
    assert tr.exit_price == 110.0
    assert tr.gross_return_pct == pytest.approx(10.0, abs=0.01)
    assert tr.position_weight == pytest.approx(1.0, abs=0.001)
    assert tr.net_return_pct == pytest.approx(10.0, abs=0.01)
    assert tr.mfe_pct == pytest.approx(15.0, abs=0.01)
    assert tr.mae_pct == pytest.approx(-4.0, abs=0.01)
    assert tr.btc_return_pct == pytest.approx(4.0, abs=0.01)


def test_simulate_weights_handles_reversal_without_skipping_leg() -> None:
    bars = _make_bars(5)
    weights = np.array([0.0, 1.0, -1.0, -1.0, 0.0], dtype=float)
    res = _simulate_weights(
        bars,
        weights,
        initial_capital=10000.0,
        cost_bps=0.0,
        pass_id="p_flip",
        name="Flip",
        description="Reversal test",
    )
    assert len(res.trades) == 2
    assert res.trades[0].side == "LONG"
    assert res.trades[0].entry_date == bars[0].date
    assert res.trades[0].exit_date == bars[1].date
    assert res.trades[1].side == "SHORT"
    assert res.trades[1].entry_date == bars[1].date
    assert res.trades[1].exit_date == bars[3].date


def test_buy_and_hold_records_trade_and_applies_entry_cost() -> None:
    bars = [
        AlignedBar("2026-10-01", 99.0, 120.0, 80.0, 100.0, 1000.0, 50000.0, 50, 55.0),
        AlignedBar("2026-10-02", 100.0, 106.0, 98.0, 105.0, 1000.0, 50500.0, 50, 55.0),
        AlignedBar("2026-10-03", 105.0, 112.0, 103.0, 110.0, 1000.0, 51000.0, 50, 55.0),
        AlignedBar("2026-10-04", 110.0, 115.0, 108.0, 112.0, 1000.0, 51500.0, 50, 55.0),
        AlignedBar("2026-10-05", 112.0, 125.0, 110.0, 120.0, 1000.0, 52000.0, 50, 55.0),
    ]
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="buy_and_hold",
        execution_cost_bps=50.0,
    )
    passes = run_four_pass_backtest(bars, req)
    p1 = passes[0]
    assert p1.metrics.trade_count == 1
    assert len(p1.trades) == 1
    tr = p1.trades[0]
    assert tr.entry_date == "2026-10-01"
    assert tr.exit_date == "2026-10-05"
    assert tr.entry_price == 100.0
    assert tr.exit_price == 120.0
    assert tr.gross_return_pct == pytest.approx(20.0, abs=0.01)
    assert tr.mfe_pct == pytest.approx(25.0, abs=0.01)
    assert tr.mae_pct == pytest.approx(-2.0, abs=0.01)
    # Pass 4 (50 bps) must strictly trail Pass 3 (0 bps) due to entry cost drag
    assert passes[3].metrics.total_return_pct < passes[2].metrics.total_return_pct
    assert passes[3].trades[0].net_return_pct < passes[2].trades[0].net_return_pct

    # Direct all-ones weights must still track 1 trade and charge entry turnover
    ones_zero_cost = _simulate_weights(bars, np.ones(len(bars)), 10000.0, 0.0, "p0", "P0", "D")
    ones_with_cost = _simulate_weights(bars, np.ones(len(bars)), 10000.0, 50.0, "pc", "PC", "D")
    assert ones_with_cost.metrics.trade_count == 1
    assert ones_with_cost.metrics.total_return_pct < ones_zero_cost.metrics.total_return_pct


def test_csv_same_day_bar0_overlap_cap_and_custom_fill_reconciliation() -> None:
    bars = [
        AlignedBar("2026-10-01", 100.0, 112.0, 95.0, 100.0, 1000.0, 50000.0, 50, 55.0),
        AlignedBar("2026-10-02", 100.0, 160.0, 95.0, 150.0, 1000.0, 50500.0, 50, 55.0),
        AlignedBar("2026-10-03", 150.0, 155.0, 115.0, 120.0, 1000.0, 51000.0, 50, 55.0),
        AlignedBar("2026-10-04", 120.0, 125.0, 105.0, 110.0, 1000.0, 51500.0, 50, 55.0),
        AlignedBar("2026-10-05", 110.0, 115.0, 100.0, 105.0, 1000.0, 52000.0, 50, 55.0),
    ]
    # Bar-0 same-day LONG (+10% via custom fills) must count on equity (not dropped!)
    req_bar0 = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="custom_csv",
        execution_cost_bps=25.0,
        trades_csv="entry_date,exit_date,side,entry_price,exit_price,size_usd\n2026-10-01,2026-10-01,LONG,100,110,10000\n",
    )
    res_bar0 = run_four_pass_backtest(bars, req_bar0)
    assert res_bar0[0].equity_curve[0].equity == 10000.0
    assert res_bar0[0].metrics.total_return_pct == pytest.approx(10.0, abs=0.05)
    assert res_bar0[3].metrics.total_return_pct < res_bar0[2].metrics.total_return_pct

    # Mid-window same-day trade on bar 2 (where close fell 150->120) must NOT leak prior bar move
    req_mid = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="custom_csv",
        execution_cost_bps=0.0,
        trades_csv="entry_date,exit_date,side,entry_price,exit_price,size_usd\n2026-10-03,2026-10-03,LONG,120,132,10000\n",
    )
    res_mid = run_four_pass_backtest(bars, req_mid)
    assert res_mid[0].metrics.total_return_pct == pytest.approx(10.0, abs=0.05)

    # Multi-bar SHORT with custom entry/exit fills reconciles with portfolio equity
    req_short = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="custom_csv",
        execution_cost_bps=0.0,
        trades_csv="entry_date,exit_date,side,entry_price,exit_price,size_usd\n2026-10-02,2026-10-04,SHORT,155,100,10000\n",
    )
    res_short = run_four_pass_backtest(bars, req_short)
    assert res_short[0].trades[0].gross_return_pct == pytest.approx((155 - 100) / 155 * 100, abs=0.05)
    assert res_short[0].metrics.total_return_pct > 25.0

    # Ten concurrent overlapping trades must stay portfolio-capped and survive -20% drop without wiping to 1e-6
    rows = "\n".join(
        f"{bars[0].date},{bars[4].date},LONG,15000" for _ in range(10)
    )
    req_overlap = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        strategy="custom_csv",
        execution_cost_bps=15.0,
        trades_csv=f"entry_date,exit_date,side,size_usd\n{rows}\n",
    )
    res_overlap = run_four_pass_backtest(bars, req_overlap)
    assert min(pt.equity for pt in res_overlap[0].equity_curve) > 1000.0
