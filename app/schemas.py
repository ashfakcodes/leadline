"""Pydantic data contracts for Leadline Radar, Backtester, AI Analysis, and JSON Artifacts."""

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    """Base schema rejecting non-finite (NaN / Inf) floating-point values."""

    model_config = ConfigDict(allow_inf_nan=False)


MAX_EXECUTION_COST_BPS = 2000.0


class TokenOption(StrictModel):
    """Normalized token metadata for Top-100 dropdown & contract resolution."""

    cmc_id: int
    symbol: str
    name: str
    rank: int | None = None
    platform_name: str | None = None
    contract_address: str | None = None


class TokenResolveResponse(StrictModel):
    """Result of resolving a symbol, name, or smart contract address via CMC."""

    query: str
    matched_by: Literal["top100", "contract", "symbol"]
    token: TokenOption
    endpoints_used: list[str] = Field(default_factory=list)


class RadarRequest(StrictModel):
    """Input payload for CEX-DEX liquidity and execution cost analysis."""

    symbol: str = Field(
        ...,
        min_length=1,
        max_length=24,
        pattern=r"^[A-Za-z0-9._-]{1,24}$",
        description="Token ticker symbol, e.g. SOL",
    )
    cmc_id: int | None = Field(default=None, gt=0)
    order_size_usd: float = Field(default=10000.0, ge=10.0, le=100_000_000.0)
    network_slug: str | None = Field(
        default=None,
        min_length=1,
        max_length=48,
        pattern=r"^[a-z0-9-]{1,48}$",
    )

    @field_validator("symbol", mode="before")
    @classmethod
    def _strip_symbol(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("network_slug", mode="before")
    @classmethod
    def _normalize_network_slug(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or None
        return value


class VenueQuote(StrictModel):
    """Normalized execution venue row (CEX pair or DEX pool)."""

    venue_type: Literal["CEX", "DEX"]
    exchange_name: str
    pair: str
    network: str = "centralized"
    pair_address: str | None = None
    network_slug: str | None = None
    price_usd: float
    volume_24h_usd: float = 0.0
    liquidity_usd: float | None = None
    spread_vs_ref_bps: float = 0.0
    est_slippage_bps: float = 0.0
    est_total_cost_bps: float = 0.0
    effective_price_usd: float = 0.0


class RadarResponse(StrictModel):
    """Live CEX vs DEX execution radar snapshot."""

    symbol: str
    name: str
    cmc_id: int | None = None
    reference_price_usd: float
    change_24h_pct: float = 0.0
    volume_24h_usd: float = 0.0
    market_cap_usd: float = 0.0
    order_size_usd: float
    best_cex: VenueQuote | None = None
    best_dex: VenueQuote | None = None
    cex_dex_spread_bps: float | None = None
    recommended_cost_bps: float = 15.0
    venues: list[VenueQuote] = Field(default_factory=list)
    endpoints_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    fetched_at: str


class TradeEntry(StrictModel):
    """Normalized single trade for CSV journal replay."""

    entry_date: str
    exit_date: str
    side: Literal["LONG", "SHORT"] = "LONG"
    entry_price: float | None = None
    exit_price: float | None = None
    size_usd: float | None = None


class BacktestRequest(StrictModel):
    """Input payload for 4-pass mathematical backtesting + AI analysis."""

    symbol: str = Field(
        ...,
        min_length=1,
        max_length=24,
        pattern=r"^[A-Za-z0-9._-]{1,24}$",
    )
    cmc_id: int | None = Field(default=None, gt=0)
    time_start: str = Field(
        ...,
        max_length=35,
        pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})?)?$",
    )
    time_end: str = Field(
        ...,
        max_length=35,
        pattern=r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})?)?$",
    )
    interval: Literal["5m", "15m", "1h", "4h", "1d"] = "1d"
    initial_capital_usd: float = Field(default=10000.0, ge=100.0, le=1_000_000_000.0)
    strategy: Literal[
        "momentum_crossover",
        "mean_reversion",
        "buy_and_hold",
        "custom_csv",
    ] = "momentum_crossover"
    execution_cost_bps: float = Field(default=15.0, ge=0, le=MAX_EXECUTION_COST_BPS)
    trades_csv: str | None = Field(default=None, max_length=256_000)

    @field_validator("symbol", mode="before")
    @classmethod
    def _strip_symbol(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class PassMetrics(StrictModel):
    """Quantitative risk & performance metrics for one backtest pass."""

    total_return_pct: float
    cagr_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    profit_factor: float
    var_95_pct: float
    cvar_95_pct: float
    max_drawdown_pct: float
    win_rate_pct: float
    alpha_vs_btc_pct: float
    avg_mfe_pct: float
    avg_mae_pct: float
    trade_count: int


class EquityPoint(StrictModel):
    """Single bar point on the backtest equity & market context curve."""

    date: str
    equity: float
    drawdown_pct: float
    price: float
    fear_greed: int | None = None
    btc_dominance: float | None = None
    btc_equity: float | None = None


class TradeReplayRow(StrictModel):
    """Single executed or replayed trade with MFE/MAE & sentiment context."""

    entry_date: str
    exit_date: str
    side: Literal["LONG", "SHORT"] = "LONG"
    entry_price: float
    exit_price: float
    position_weight: float
    gross_return_pct: float
    net_return_pct: float
    mfe_pct: float
    mae_pct: float
    fear_greed_entry: int | None = None
    btc_return_pct: float | None = None


class BacktestPassResult(StrictModel):
    """Complete output of a single backtest pass."""

    pass_id: str
    name: str
    description: str
    metrics: PassMetrics
    equity_curve: list[EquityPoint]
    trades: list[TradeReplayRow] = Field(default_factory=list)


class AICounterfactualParams(StrictModel):
    """Structured strategy parameters proposed by the AI for deterministic re-simulation."""

    fast_window: int = Field(default=7, ge=2, le=60)
    slow_window: int = Field(default=21, ge=5, le=180)
    fear_threshold_boost: int = Field(default=30, ge=5, le=50)
    greed_threshold_cut: int = Field(default=75, ge=50, le=95)
    target_vol_pct: float = Field(default=35.0, ge=5.0, le=150.0)
    max_leverage: float = Field(default=1.0, ge=0.1, le=2.0)
    rationale: str = ""


class AIRegimeNote(StrictModel):
    """Regime-specific diagnostic note from the AI analyzer."""

    regime: str
    observation: str
    impact_summary: str


class AIStructuredAnalysis(StrictModel):
    """Structured JSON analysis returned from OpenRouter."""

    ai_status: Literal["ok", "unavailable", "fallback"]
    model: str
    executive_summary: str
    best_pass_id: str
    weakest_regime: str
    regime_diagnostics: list[AIRegimeNote] = Field(default_factory=list)
    recommended_params: AICounterfactualParams
    actionable_rules: list[str] = Field(default_factory=list)
    raw_error: str | None = None


class OOSValidationSummary(StrictModel):
    """Walk-forward 60/40 out-of-sample evaluation for AI-proposed parameters."""

    validation_mode: Literal["out_of_sample_60_40", "in_sample_short_window"]
    split_date: str | None = None
    in_sample_bars: int
    oos_bars: int
    oos_net_pass4_metrics: PassMetrics | None = None
    oos_ai_pass5_metrics: PassMetrics | None = None


class SimulationArtifact(StrictModel):
    """Self-contained, exportable and re-importable JSON simulation bundle."""

    schema_version: Literal["1.0"] = "1.0"
    app_name: Literal["Leadline"] = "Leadline"
    generated_at: str
    symbol: str
    time_start: str
    time_end: str
    interval: str = "1d"
    initial_capital_usd: float
    execution_cost_bps: float
    strategy: str
    btc_benchmark_return_pct: float
    endpoints_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    passes: list[BacktestPassResult]
    ai_analysis: AIStructuredAnalysis
    ai_counterfactual_pass: BacktestPassResult | None = None
    oos_validation: OOSValidationSummary | None = None
