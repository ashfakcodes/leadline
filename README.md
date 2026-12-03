<p align="center">
  <img src="./assets/readme/hero.svg" width="100%" alt="Leadline — CEX-DEX Execution Radar & Quantitative AI Backtester overview showing live slippage comparison and 4-pass stress curves">
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> ·
  <a href="#how-it-works">Pipeline</a> ·
  <a href="#live-market-data--fallbacks">CMC &amp; Fallback Feeds</a> ·
  <a href="#csv-trade-journal-replay">CSV Journal Format</a> ·
  <a href="#api-surface">API</a>
</p>

**Leadline** is a full-cycle crypto execution desk built for **Build with CMC: API Hackathon, Round 2** (*Markets and Trading Tools*). Instead of assuming zero-slippage historical fills, it measures real-time CEX orderbook and DEX pool execution drag in basis points (`bps`) and replays that live friction across a 4-pass `numpy` quantitative backtester and AI counterfactual simulator.

---

## Why Leadline Exists

Backtests usually lie about execution: a strategy that looks profitable at mid-price bleeds out once real AMM pool depth, CEX–DEX spread, and volatility regimes are priced in. Leadline couples pre-trade venue discovery with post-trade stress testing in one developer terminal:

1. **Scan live venues (`[01] cex-dex radar`)** for any Top-100 token or resolved smart contract (`0x...` / Solana mint), ranking CEX books against on-chain DEX pools by total spread + estimated depth impact (`bps`).
2. **Transfer observed cost (`snapshot → backtester`)** straight into the backtester with one click — preserving token `cmc_id`, order size, and capped execution friction (`bps`).
3. **Stress-test causal signals or CSV journals (`[02] replay & backtest`)** through four progressive `numpy` overlays, 60/40 out-of-sample (OOS) validation, and AI counterfactual re-simulation (`Pass 5`).

---

## How It Works

<p align="center">
  <img src="./assets/readme/pipeline.svg" width="100%" alt="Leadline four-stage pipeline: Live Ingestion, CEX-DEX Radar, 4-Pass Stress Sim, and AI Pass 5 with 60/40 OOS Replay">
</p>

### 4-Pass Quantitative Stress Pipeline + AI Pass 5

| Pass | Role | What Changes |
| :--- | :--- | :--- |
| **Pass 1** | Baseline Signal / Journal | Evaluates strictly causal (`t - 1` lagged) `momentum_crossover`, `mean_reversion`, `buy_and_hold`, or `custom_csv` fills at `0 bps` friction. |
| **Pass 2** | Fear &amp; Greed Scaling | Scales active sizing (`1.25x` in Fear `≤ 30`, `0.50x` in Greed `≥ 75`) using live CoinMarketCap sentiment history. |
| **Pass 3** | Volatility-Targeted Sizing | Normalizes exposure inversely to 14-bar realized volatility (`35%` annualized target) before slippage. |
| **Pass 4** | Net @ Observed Cost | Applies real CEX/DEX execution cost (`bps`) from Radar on every turnover event, exposing net edge vs. Pass 3 in the Execution Drag strip. |
| **Pass 5** | AI Counterfactual Replay | Sends the 4-pass summary &amp; regime breakdown (`metrics`, `Fear/Greed`, `Volatility halves`) to OpenRouter (or deterministic fallback), validates structured JSON via Pydantic, and deterministically re-simulates the recommended parameters (`60/40 OOS` split when `bars ≥ 20` on signal modes). |

**Metrics computed per pass:** Total Return, CAGR, Annualized Sharpe &amp; Sortino, Profit Factor, 95% Historical Bar VaR &amp; CVaR, Max Drawdown, Win Rate, Avg MFE / MAE, and Alpha vs. BTC benchmark.

---

## Quick Start

### 1. Configure Environment Variables

```bash
cp .env.example .env
```

Set your API keys in `.env`:

| Variable | Required | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `CMC_PRO_API_KEY` | Yes | — | CoinMarketCap Pro / Startup tier REST &amp; WebSocket feeds |
| `OPENROUTER_API_KEY` | Optional | — | Enables live LLM Pass 5 counterfactual critique; deterministic quantitative fallback runs automatically if omitted |
| `OPENROUTER_MODEL` | Optional | `inclusionai/ling-3.0-flash` | OpenRouter model identifier |
| `CMC_CACHE_TTL_SECONDS` | Optional | `45` | Bounded in-memory TTL cache duration (`0` disables caching) |
| `TRUSTED_PROXIES` | Optional | empty | Comma-separated proxy IPs allowed for `X-Forwarded-For` rate-limit attribution |
| `WS_ALLOWED_ORIGINS` | Optional | empty | Comma-separated explicit WebSocket `Origin` allowlist beyond same-host checks |

### 2. Install Dependencies

```bash
python -m pip install -r requirements.txt
```

### 3. Start the Server

Run locally with auto-reload, or bind to all interfaces to test from phones/tablets on your LAN (Leadline automatically detects and logs the LAN URL at startup):

```bash
# Local development
python -m uvicorn app.main:app --reload --port 8000

# LAN accessible (logs http://<LAN-IP>:8000)
python -m app.main
```

Then open **`http://localhost:8000`** (or the logged LAN URL), scan **`SOL`** on Tab 1, and try **Import `.json`** with the included sample artifact [`examples/leadline-sample-sol.json`](./examples/leadline-sample-sol.json).

### 4. Run the Test Suite

```bash
python -m pytest -v
```

---

## Live Market Data &amp; Fallbacks

Leadline is engineered for CoinMarketCap Hackathon Startup-tier quotas and gracefully falls through when higher-tier endpoints return `402`/`403` or empty pools:

| Signal | Primary CMC Endpoint | Automatic Fallback Chain |
| :--- | :--- | :--- |
| **Top 100 &amp; Contracts** | `GET /v1/cryptocurrency/listings/latest`, `GET /v2/cryptocurrency/info` | Top-100 symbol/contract lookup → contract resolver → quote lookup |
| **Reference Quote** | `GET /v2/cryptocurrency/quotes/latest` | `GET /v1/cryptocurrency/quotes/latest` |
| **CEX Depth (±2%)** | `GET /v2/cryptocurrency/market-pairs/latest` | `GET /v1/exchange/market-pairs/latest` → live Binance Vision, Coinbase, OKX &amp; Kraken L2 orderbooks |
| **On-Chain DEX Pools** | `GET /v4/dex/spot-pairs/latest` | Dynamic `/v4/dex/networks/list` + native wrapped lookup (`WSOL`/`WETH`/`WBNB`) → keyless `/public-api/v4/...` → DexScreener pairs |
| **Historical OHLCV** | `GET /v5/cryptocurrency/ohlcv/historical` | `/v2/cryptocurrency/ohlcv/historical` → `/v3/cryptocurrency/quotes/historical` → `/v1/...` |
| **Sentiment &amp; Dominance** | `GET /v3/fear-and-greed/historical`, `GET /v1/global-metrics/quotes/historical` | Aligned UTC forward-fill per bar (`5m`..`1d`) |
| **Live DEX Tape** | `WSS wss://pro-stream.coinmarketcap.com/v1` | FastAPI `/ws/dex` relay with origin validation, frame caps, and zero browser key exposure |

---

## CSV Trade Journal Replay

Select **Trade Journal CSV** (`custom_csv`) in Tab 2 to audit historical executions across all 4 risk/friction lenses (`max 2000 trades`, `256 KB` payload cap):

```csv
entry_date,exit_date,side,entry_price,exit_price,size_usd
2026-09-03,2026-09-12,LONG,175.00,192.40,5000
2026-09-15,2026-09-22,SHORT,198.00,184.50,5000
```

- **Required columns:** `entry_date`, `exit_date` (`YYYY-MM-DD` or ISO-8601 normalized to UTC).
- **Optional columns:** `side` (`LONG`/`BUY` or `SHORT`/`SELL`, default `LONG`), `entry_price`, `exit_price`, `size_usd` (`$` and `,` stripped automatically).

---

## API Surface

<details>
<summary>View FastAPI REST &amp; WebSocket endpoints + project layout</summary>

### Endpoints

- `GET /` — Developer terminal frontend (`static/index.html`)
- `GET /api/health` — Sanitized CoinMarketCap &amp; OpenRouter configuration status
- `GET /api/tokens/top?limit=100` — Live Top-N CMC assets
- `GET /api/tokens/resolve?q=...` — Symbol, name, `0x` EVM, or Solana contract resolver
- `POST /api/radar` — Live CEX + DEX venue comparison (`RadarResponse`)
- `POST /api/backtest` — 4-pass NumPy simulation + 60/40 OOS + AI Pass 5 (`SimulationArtifact`)
- `POST /api/simulation/validate` — Re-validate imported `.json` simulation artifacts
- `WS /ws/dex?network_slug=...&amp;pair_address=...` — Authenticated backend relay for live DEX trades &amp; liquidity events

### Repository Layout

```text
app/
├── main.py          # FastAPI routes, security headers, rate limiters, LAN URL logger
├── config.py        # Environment settings & key detection
├── schemas.py       # StrictModel (NaN/Inf-safe) request & artifact contracts
├── cmc_client.py    # CoinMarketCap REST client, bounded cache & L2/DEX fallbacks
├── radar.py         # Execution spread & depth-based slippage ranking engine
├── backtester.py    # 4-pass NumPy simulator, CSV parser, VaR/CVaR & OOS splits
├── ai_analyzer.py   # OpenRouter LLM integration + deterministic quantitative fallback
└── ws_relay.py      # Origin-checked WebSocket proxy to CMC pro-stream
static/              # Vanilla HTML/CSS/SVG/JS terminal UI (zero build step)
examples/            # Ready-to-import SimulationArtifact JSON
tests/               # Pytest suite covering Radar, Backtester, AI, WS, Guards & API
assets/readme/       # Vector diagrams for README
```

</details>
