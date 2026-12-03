"""Unit tests for OpenRouter JSON parsing, fallback handling, and SimulationArtifact schema."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

from app.ai_analyzer import _build_compact_summary, analyze_backtest_with_openrouter, strip_json_fences
from app.backtester import compute_regime_breakdown, run_four_pass_backtest
from app.config import Settings
from app.schemas import AICounterfactualParams, BacktestRequest, SimulationArtifact
from tests.test_backtester import _make_bars


def _test_settings(openrouter_key: str = "sk-or-test") -> Settings:
    return Settings(
        cmc_api_key="cmc-test",
        openrouter_api_key=openrouter_key,
        openrouter_model="inclusionai/ling-3.0-flash",
        cmc_base_url="https://pro-api.coinmarketcap.com",
        cmc_ws_url="wss://pro-stream.coinmarketcap.com/v1",
        openrouter_url="https://openrouter.ai/api/v1/chat/completions",
        cmc_cache_ttl_seconds=0,
    )


def test_strip_json_fences() -> None:
    fenced = 'Here is the analysis:\n```json\n{"executive_summary": "ok"}\n```'
    assert strip_json_fences(fenced) == '{"executive_summary": "ok"}'


def test_ai_analyzer_unavailable_when_key_missing() -> None:
    bars = _make_bars(25)
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
    )
    passes = run_four_pass_backtest(bars, req)
    res = asyncio.run(
        analyze_backtest_with_openrouter(
            _test_settings(openrouter_key=""),
            "SOL",
            "momentum_crossover",
            15.0,
            5.0,
            passes,
        )
    )
    assert res.ai_status == "unavailable"
    assert res.model == "inclusionai/ling-3.0-flash"


def test_ai_analyzer_parses_openrouter_fenced_json() -> None:
    bars = _make_bars(25)
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
    )
    passes = run_four_pass_backtest(bars, req)

    fake_llm_json = """```json
    {
      "executive_summary": "Volatility targeting preserved Sharpe while cutting drawdown.",
      "best_pass_id": "pass_3_vol_kelly",
      "weakest_regime": "Extreme Greed (>75)",
      "regime_diagnostics": [
        {"regime": "Extreme Greed", "observation": "Late entries decayed.", "impact_summary": "Trim size to 0.5x."}
      ],
      "recommended_params": {
        "fast_window": 6,
        "slow_window": 18,
        "fear_threshold_boost": 28,
        "greed_threshold_cut": 72,
        "target_vol_pct": 32.0,
        "max_leverage": 1.0,
        "rationale": "Tighter window improves responsiveness."
      },
      "actionable_rules": ["Avoid full size above F&G 72."]
    }
    ```"""

    class FakeResp:
        status_code = 200

        def json(self) -> dict:
            return {"choices": [{"message": {"content": fake_llm_json}}]}

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=FakeResp())):
        res = asyncio.run(
            analyze_backtest_with_openrouter(
                _test_settings(),
                "SOL",
                "momentum_crossover",
                15.0,
                5.0,
                passes,
            )
        )

    assert res.ai_status == "ok"
    assert res.recommended_params.fast_window == 6

    artifact = SimulationArtifact(
        generated_at="2026-11-29T12:00:00Z",
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
        initial_capital_usd=10000.0,
        execution_cost_bps=15.0,
        strategy="momentum_crossover",
        btc_benchmark_return_pct=5.0,
        passes=passes,
        ai_analysis=res,
    )
    roundtrip = SimulationArtifact.model_validate_json(artifact.model_dump_json())
    assert roundtrip.schema_version == "1.0"
    assert roundtrip.symbol == "SOL"


def test_regime_breakdown_included_in_ai_summary() -> None:
    bars = _make_bars(40)
    req = BacktestRequest(symbol="SOL", time_start=bars[0].date, time_end=bars[-1].date)
    passes = run_four_pass_backtest(bars, req)
    rb = compute_regime_breakdown(passes[0])
    assert "sentiment" in rb and "volatility" in rb
    summary = _build_compact_summary("SOL", "momentum_crossover", 15.0, 5.0, passes)
    assert "regime_breakdown" in summary
    assert "net_pass_4" in summary["regime_breakdown"]


def test_ai_analyzer_handles_null_optional_fields() -> None:
    bars = _make_bars(25)
    req = BacktestRequest(
        symbol="SOL",
        time_start=bars[0].date,
        time_end=bars[-1].date,
    )
    passes = run_four_pass_backtest(bars, req)

    fake_json = json.dumps(
        {
            "executive_summary": "Volatility sizing stabilized drawdowns.",
            "best_pass_id": None,
            "weakest_regime": None,
            "regime_diagnostics": None,
            "recommended_params": None,
            "actionable_rules": None,
        }
    )

    class FakeResp:
        status_code = 200

        def json(self) -> dict:
            return {"choices": [{"message": {"content": fake_json}}]}

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=FakeResp())):
        res = asyncio.run(
            analyze_backtest_with_openrouter(
                _test_settings(),
                "SOL",
                "momentum_crossover",
                15.0,
                5.0,
                passes,
            )
        )
    assert res.ai_status == "ok"
    assert res.best_pass_id == passes[-1].pass_id
    assert res.weakest_regime == "Unclassified"
    assert res.recommended_params == AICounterfactualParams()
    assert res.regime_diagnostics == []
    assert res.actionable_rules == []


def test_strip_json_fences_malformed_unclosed_fence() -> None:
    unclosed = '```json\n{"executive_summary": "ok"}\n'
    assert strip_json_fences(unclosed) == '{"executive_summary": "ok"}'

    prose = 'Analysis below:\n{"executive_summary": "done"}\nEnd.'
    assert strip_json_fences(prose) == '{"executive_summary": "done"}'


def test_ai_analyzer_filters_null_recommended_param_subkeys() -> None:
    bars = _make_bars(25)
    req = BacktestRequest(symbol="SOL", time_start=bars[0].date, time_end=bars[-1].date)
    passes = run_four_pass_backtest(bars, req)

    fake_json = json.dumps(
        {
            "executive_summary": "Partial params handled safely.",
            "recommended_params": {
                "fast_window": None,
                "slow_window": 18,
                "target_vol_pct": None,
            },
        }
    )

    class FakeResp:
        status_code = 200

        def json(self) -> dict:
            return {"choices": [{"message": {"content": fake_json}}]}

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=FakeResp())):
        res = asyncio.run(
            analyze_backtest_with_openrouter(
                _test_settings(), "SOL", "momentum_crossover", 15.0, 5.0, passes
            )
        )
    assert res.ai_status == "ok"
    assert res.recommended_params.fast_window == 7
    assert res.recommended_params.slow_window == 18
    assert res.recommended_params.target_vol_pct == 35.0


def test_ai_analyzer_fallbacks_on_empty_choices_null_content_and_http_error() -> None:
    bars = _make_bars(25)
    req = BacktestRequest(symbol="SOL", time_start=bars[0].date, time_end=bars[-1].date)
    passes = run_four_pass_backtest(bars, req)

    for body in ({"choices": []}, {"choices": [{"message": {"content": None}}]}):
        class FakeResp:
            status_code = 200

            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def json(self) -> dict:
                return self._payload

        with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=FakeResp(body))):
            res = asyncio.run(
                analyze_backtest_with_openrouter(
                    _test_settings(), "SOL", "momentum_crossover", 15.0, 5.0, passes
                )
            )
        assert res.ai_status == "fallback"
        assert res.raw_error is not None

    class ErrorResp:
        status_code = 500
        text = "secret-upstream-token-leak"

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=ErrorResp())):
        res = asyncio.run(
            analyze_backtest_with_openrouter(
                _test_settings(), "SOL", "momentum_crossover", 15.0, 5.0, passes
            )
        )
    assert res.ai_status == "fallback"
    assert res.raw_error == "OpenRouter HTTP 500"
    assert "secret-upstream-token-leak" not in res.raw_error
