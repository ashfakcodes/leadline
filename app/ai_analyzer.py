"""OpenRouter AI analyzer using inclusionai/ling-3.0-flash with strict JSON validation."""

from __future__ import annotations

import json
from typing import Any
import httpx
from pydantic import ValidationError

from app.backtester import compute_regime_breakdown
from app.config import Settings
from app.schemas import (
    AICounterfactualParams,
    AIRegimeNote,
    AIStructuredAnalysis,
    BacktestPassResult,
)


def strip_json_fences(raw_text: str) -> str:
    """Extract clean JSON object from markdown fences or surrounding prose."""
    text = raw_text.strip()
    fence_start = text.find("```")
    if fence_start != -1:
        newline_after = text.find("\n", fence_start + 3)
        body_start = newline_after + 1 if newline_after != -1 else fence_start + 3
        fence_end = text.rfind("```", body_start)
        if fence_end != -1:
            text = text[body_start:fence_end].strip()
    first = text.find("{")
    last = text.rfind("}")
    if first != -1 and last != -1 and last > first:
        return text[first : last + 1]
    return text


def _build_compact_summary(
    symbol: str,
    strategy: str,
    execution_cost_bps: float,
    btc_return_pct: float,
    passes: list[BacktestPassResult],
) -> dict[str, Any]:
    """Summarize backtest numbers and regime breakdowns concisely for LLM analysis."""
    baseline = passes[0] if passes else None
    net_pass = passes[-1] if passes else None
    return {
        "symbol": symbol,
        "strategy": strategy,
        "execution_cost_bps": execution_cost_bps,
        "btc_benchmark_return_pct": round(btc_return_pct, 2),
        "regime_breakdown": {
            "baseline_pass_1": compute_regime_breakdown(baseline) if baseline else {},
            "net_pass_4": compute_regime_breakdown(net_pass) if net_pass else {},
        },
        "passes": [
            {
                "pass_id": p.pass_id,
                "name": p.name,
                "metrics": p.metrics.model_dump(),
                "sample_trades": [t.model_dump() for t in p.trades[:8]],
            }
            for p in passes
        ],
    }


def _fallback_analysis(
    model: str,
    passes: list[BacktestPassResult],
    status: str,
    error_msg: str | None = None,
) -> AIStructuredAnalysis:
    if not passes:
        return AIStructuredAnalysis(
            ai_status="unavailable" if status == "unavailable" else "fallback",
            model=model,
            executive_summary="Deterministic quantitative fallback (no backtest passes available).",
            best_pass_id="pass_1_baseline",
            weakest_regime="Unclassified",
            regime_diagnostics=[],
            recommended_params=AICounterfactualParams(
                fast_window=6,
                slow_window=20,
                fear_threshold_boost=28,
                greed_threshold_cut=74,
                target_vol_pct=30.0,
                max_leverage=1.0,
                rationale="Conservative deterministic counterfactual defaults.",
            ),
            actionable_rules=[],
            raw_error=error_msg,
        )
    best = max(passes, key=lambda p: p.metrics.sharpe_ratio)
    net_regimes = compute_regime_breakdown(passes[-1]) if passes else {"sentiment": {}, "volatility": {}}
    sent_items = [
        (k, v) for k, v in net_regimes.get("sentiment", {}).items() if v.get("bars", 0) > 0
    ]
    weakest_name = "High volatility / extreme sentiment transitions"
    diagnostics = [
        AIRegimeNote(
            regime="Volatility & Execution Drag",
            observation=f"Best pass max drawdown {best.metrics.max_drawdown_pct}% vs BTC alpha {best.metrics.alpha_vs_btc_pct}%.",
            impact_summary="Volatility targeting and execution-cost discipline govern net expectancy.",
        )
    ]
    if sent_items:
        weakest_key, weakest_stats = min(sent_items, key=lambda kv: kv[1]["cum_return_pct"])
        weakest_name = f"{weakest_key} ({weakest_stats['cum_return_pct']}% across {weakest_stats['bars']} bars)"
        diagnostics = [
            AIRegimeNote(
                regime=k,
                observation=(
                    f"{v['bars']} bars, cum return {v['cum_return_pct']}%, "
                    f"win-bar {v['win_bar_pct']}%, worst bar {v['worst_bar_pct']}%."
                ),
                impact_summary="Computed deterministically from Fear & Greed bucket splits.",
            )
            for k, v in sent_items
        ]
    return AIStructuredAnalysis(
        ai_status="unavailable" if status == "unavailable" else "fallback",
        model=model,
        executive_summary=(
            f"Deterministic quantitative summary: '{best.name}' achieved the highest "
            f"risk-adjusted return (Sharpe {best.metrics.sharpe_ratio}, Sortino {best.metrics.sortino_ratio}, "
            f"Profit Factor {best.metrics.profit_factor}, 95% Bar VaR {best.metrics.var_95_pct}%)."
        ),
        best_pass_id=best.pass_id,
        weakest_regime=weakest_name,
        regime_diagnostics=diagnostics,
        recommended_params=AICounterfactualParams(
            fast_window=6,
            slow_window=20,
            fear_threshold_boost=28,
            greed_threshold_cut=74,
            target_vol_pct=30.0,
            max_leverage=1.0,
            rationale="Conservative deterministic counterfactual defaults.",
        ),
        actionable_rules=[
            "Keep position weights capped when 14d realized volatility spikes above target.",
            "Reduce turnover when CEX-DEX execution cost exceeds expected trade alpha.",
        ],
        raw_error=error_msg,
    )


async def analyze_backtest_with_openrouter(
    settings: Settings,
    symbol: str,
    strategy: str,
    execution_cost_bps: float,
    btc_return_pct: float,
    passes: list[BacktestPassResult],
    http_client: httpx.AsyncClient | None = None,
) -> AIStructuredAnalysis:
    """Send 4-pass backtest math to OpenRouter and parse strict structured JSON."""
    model = settings.openrouter_model
    if not settings.is_openrouter_configured:
        return _fallback_analysis(
            model,
            passes,
            status="unavailable",
            error_msg="OPENROUTER_API_KEY is not configured in .env.",
        )
    api_key = settings.openrouter_api_key

    summary = _build_compact_summary(symbol, strategy, execution_cost_bps, btc_return_pct, passes)
    system_prompt = (
        "You are a quantitative crypto execution analyst. Analyze the 4-pass stress metrics "
        "(Sharpe, Sortino, Profit Factor, 95% VaR, Max Drawdown, MFE/MAE, BTC Alpha) AND the "
        "deterministic `regime_breakdown` (Fear/Neutral/Greed & Volatility halves). Cite exact "
        "numbers from `regime_breakdown` in `regime_diagnostics`, and return STRICT JSON ONLY "
        "matching this exact schema with no extra commentary:\n"
        "{\n"
        '  "executive_summary": string,\n'
        '  "best_pass_id": string,\n'
        '  "weakest_regime": string,\n'
        '  "regime_diagnostics": [{"regime": string, "observation": string, "impact_summary": string}],\n'
        '  "recommended_params": {\n'
        '    "fast_window": integer (2..60),\n'
        '    "slow_window": integer (5..180),\n'
        '    "fear_threshold_boost": integer (5..50),\n'
        '    "greed_threshold_cut": integer (50..95),\n'
        '    "target_vol_pct": number (5..150),\n'
        '    "max_leverage": number (0.1..2.0),\n'
        '    "rationale": string\n'
        "  },\n"
        '  "actionable_rules": [string]\n'
        "}"
    )

    body = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(summary)},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost:8000",
        "X-Title": "Leadline Quant Desk",
    }

    try:
        if http_client is not None:
            resp = await http_client.post(settings.openrouter_url, headers=headers, json=body)
        else:
            async with httpx.AsyncClient(timeout=35.0) as client:
                resp = await client.post(settings.openrouter_url, headers=headers, json=body)
        if resp.status_code >= 400:
            return _fallback_analysis(
                model,
                passes,
                status="fallback",
                error_msg=f"OpenRouter HTTP {resp.status_code}",
            )
        payload = resp.json()
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ValueError("OpenRouter response missing choices.")
        first_choice = choices[0] if isinstance(choices[0], dict) else {}
        message = first_choice.get("message") if isinstance(first_choice.get("message"), dict) else {}
        raw_content = message.get("content")
        if not isinstance(raw_content, str) or not raw_content.strip():
            raise ValueError("OpenRouter response missing text content.")

        cleaned_json = strip_json_fences(raw_content)
        parsed = json.loads(cleaned_json)
        if not isinstance(parsed, dict):
            raise ValueError("OpenRouter JSON response must be an object.")

        exec_summary = parsed.get("executive_summary")
        if not isinstance(exec_summary, str) or not exec_summary.strip():
            raise ValueError("OpenRouter JSON missing executive_summary.")

        raw_diag = parsed.get("regime_diagnostics")
        diag_list: list[AIRegimeNote] = []
        if isinstance(raw_diag, list):
            for item in raw_diag:
                if not isinstance(item, dict):
                    continue
                try:
                    diag_list.append(AIRegimeNote(**item))
                except ValidationError:
                    continue

        raw_rec = parsed.get("recommended_params")
        clean_rec = (
            {k: v for k, v in raw_rec.items() if v is not None}
            if isinstance(raw_rec, dict)
            else {}
        )
        rec_params = AICounterfactualParams(**clean_rec)

        raw_rules = parsed.get("actionable_rules")
        rules_list = (
            [str(r) for r in raw_rules if r is not None]
            if isinstance(raw_rules, list)
            else []
        )

        default_pass_id = passes[-1].pass_id if passes else "pass_4_net_execution"
        return AIStructuredAnalysis(
            ai_status="ok",
            model=model,
            executive_summary=exec_summary.strip(),
            best_pass_id=str(parsed.get("best_pass_id") or default_pass_id),
            weakest_regime=str(parsed.get("weakest_regime") or "Unclassified"),
            regime_diagnostics=diag_list,
            recommended_params=rec_params,
            actionable_rules=rules_list,
        )
    except (
        httpx.HTTPError,
        KeyError,
        IndexError,
        AttributeError,
        ValueError,
        ValidationError,
        TypeError,
    ) as exc:
        return _fallback_analysis(
            model,
            passes,
            status="fallback",
            error_msg=f"OpenRouter parse/network fallback ({type(exc).__name__})",
        )
