# Metals Bot

Autonomous gold trend-following bot, running natively on macOS.
Built per the AI Autonomous Forex Trading Platform PRD, scoped to
metals only.

**Broker: Alpaca (paper trading).** The bot trades GLD and SLV
(gold/silver ETFs) via `alpaca_bot.py` — see "Alpaca paper-trading
track" below. That is the live path; everything else in this repo is
research infrastructure (10y spot-metals dataset, feature engine,
backtester, ML pipeline).

Strategy (chosen by backtests, 2016-2026): daily EMA20/50 long-only
trend, 2xATR stop, 3xATR target, 1% risk per trade, -3% daily lockout.
Validated on real ETF bars 2020-2026: GLD 10 trades, 80% wins, PF 7.8,
maxDD -1.8%; SLV 20 trades, 55% wins, PF 1.71, maxDD -3.3% (small
samples - read as "clearly positive", not a promise). Both metals can
be long simultaneously: worst-case concurrent risk 2 x 1% on
correlated assets.

> **Note:** the cTrader/IC Markets integration (`main.py`, `bot/client.py`,
> `bot/orders.py`, `bot/market_data.py`, `bot/symbols.py`, `get_token.py`)
> is **dormant** — built and unit-tested, but abandoned before live
> verification because cTrader's app KYC gated all token issuance. Kept
> in case a spot-metals broker is wanted later. The cTrader setup steps
> below apply only to that dormant path.

## Setup (one time, ~10 minutes)

1. **Install** (Python 3.10+):
   ```bash
   cd metals-bot
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   ```

2. **Create an Open API application.** Go to https://openapi.ctrader.com,
   log in with your cTrader ID (the one your IC Markets demo account is
   under), click *Applications → Add new app*. Set the Redirect URI to
   exactly `http://localhost:8000/callback`. When approved you get a
   **Client ID** and **Client Secret** — put them in `.env`.

   > New apps start as **Submitted** and cannot issue tokens until
   > cTrader's KYC review marks them **Active** (up to 3 business days).
   > Steps 3–4 wait for that; the historical download below works now.

3. **Get an access token:**
   ```bash
   python get_token.py
   ```
   Follow the printed steps (browser approval → paste code). Put the
   printed `CTRADER_ACCESS_TOKEN=...` line into `.env`.

4. **Find your account id.** Run the bot once:
   ```bash
   python main.py
   ```
   It lists your accounts with their `ctidTraderAccountId`. Put the
   **DEMO** id into `.env` as `CTRADER_ACCOUNT_ID` and run again.

## Run

```bash
python main.py               # stream live XAUUSD/XAGUSD prices, no trading
python main.py --test-order  # also place ONE tiny risk-sized demo BUY
                             # (hard-refuses unless CTRADER_ENV=demo)
python main.py --trade       # run the deployed strategy autonomously:
                             # daily EMA20/50 long-only trend on gold,
                             # 2xATR stop / 3xATR target (demo-only)
python -m tests.test_engine  # offline engine tests (no broker needed)
```

`--trade` aggregates live ticks into 1m candles in the same store as
the downloaded history (indicators warm from 10y of data at startup),
evaluates the daily strategy at each UTC day close, and routes every
entry through the risk manager. Top up history first
(`python download_history.py`) if the store is stale.

Ticks are stored in `data/ticks.sqlite`; logs in `logs/bot.log`.

Note: metals trade **24/5**, not 24/7 — closed weekends and a daily
~1h break around 22:00 UTC. Outside those hours you'll see no ticks;
that's the market, not a bug.

## Historical data (Phase 2)

```bash
python download_history.py                    # 2016 -> yesterday, XAU + XAG
python download_history.py --start 2020-01-01 # custom range
```

Downloads free 1-minute candles from Dukascopy into
`data/candles.sqlite` (~7,700 files; progress is saved per day, so
Ctrl-C and re-run resumes where it left off). Closed-market padding
candles are filtered out. Read them back via `bot/candles.py`:

```python
from bot.candles import CandleStore
store = CandleStore()
bars = store.candles("XAUUSD", "1h")   # 1m, 5m, 15m, 1h, 4h, 1d
```

## Features & baseline (Phases 3-4)

```bash
python build_features.py        # ML dataset -> data/features_*_1h.parquet
python backtest.py --tf 1d --long-only   # the baseline benchmark
python backtest.py --tf 1h               # any variant: --tf 1h/4h/1d, --long-only
```

`bot/features.py` computes ~22 leak-free indicator features (returns,
EMA trend, RSI, MACD, Bollinger %B, ATR, volume, session clock) plus
forward-return labels. `bot/baseline.py` + `backtest.py` implement the
rule-based benchmark with honest accounting: next-bar-open fills,
spread costs, stop-before-target on ambiguous bars, and the PRD risk
rules (1% risk/trade, -3% daily lockout).

**Baseline results, 2016 -> mid-2026, $10k, 1% risk:** intraday EMA
trend-following loses after costs on both metals (PF 0.5-0.85). The
defensible benchmark is **daily EMA20/50 long-only**: gold PF 1.99,
Sharpe 0.47, max DD -2.7%; silver roughly flat (PF 1.08). This is the
bar the AI model has to beat; anything worse than "slow long-only gold
trend" is not worth deploying.

## Alpaca paper-trading track (no KYC wait)

While cTrader reviews the app, the same daily strategy can paper-trade
the gold ETF (GLD) on Alpaca - paper keys are issued instantly:

1. https://app.alpaca.markets -> switch to **Paper** -> generate API key
2. Add to `.env`:  `ALPACA_API_KEY=...` and `ALPACA_SECRET_KEY=...`
3. ```bash
   python alpaca_bot.py           # evaluate once (cron-friendly)
   python alpaca_bot.py --loop    # keep running, once per UTC day
   python -m tests.test_alpaca_bot  # offline tests, no keys needed
   ```

Entries go out as GTC bracket orders (whole shares, stop + target
attached) after the daily close, filling at the next open - the same
accounting the backtest used. The file is hardwired to the paper
endpoint; it cannot trade a live account.

## What's already enforced (PRD risk rules)

- Position sizing so a stop-loss hit costs ≤ 1% of balance
- Daily loss lockout at −3% (until next UTC day)
- Every order carries a server-side SL and TP
- `RiskManager.kill()` + `OrderManager.close_all()` = emergency shutdown

## Roadmap (next phases)

1. Broker integration — code done, waiting on cTrader app KYC approval
2. ~~Historical data engine~~ — 10y of 1m XAUUSD/XAGUSD candles from
   Dukascopy in `data/candles.sqlite`
3. ~~Indicator + feature engineering~~ — `bot/features.py`, parquet datasets
4. ~~Rule-based baseline strategy~~ — daily EMA trend + backtester
5. AI prediction engine — **two honest rounds done** (`train_model.py`):
   LightGBM, walk-forward 2019→2026, yearly retrain, train-only
   thresholds, publication-lagged macro. Verdict: no deployable edge yet
   (best: gold 1d+macro IC 0.027, hit 52% — real yields/curve/CPI rank
   top, economically sensible, but loses to costs when traded). The
   deployed strategy is therefore the Phase-4 baseline; the model stays
   research-only until it beats it out-of-sample.
6. ~~Macro data feed~~ — `download_macro.py` (FRED: USD index, real
   yields, breakevens, VIX, Fed funds, CPI) with anti-lookahead
   publication lags in `bot/macro_features.py`. Still todo: scheduled
   news-event blackout windows (FOMC/CPI/NFP release minutes).
7. ~~Backtesting~~ — `backtest.py` on the 10-year dataset
8. **Live engine built** (`bot/engine.py` + `main.py --trade`, offline
   tests in `tests/`): waiting on cTrader KYC to begin demo trading.
   Weeks of demo/paper trading before any live decision. ← **you are here**
