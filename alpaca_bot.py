"""Alpaca PAPER-trading track: the same daily metals trend strategy,
executed on GLD (gold ETF) while cTrader KYC clears.

Usage:
  python alpaca_bot.py            # evaluate once and exit (cron-friendly)
  python alpaca_bot.py --loop     # keep running, evaluates once per UTC day

Strategy = the deployed Phase-4 baseline: daily EMA20/50 long-only
trend, 2*ATR(14) stop, 3*ATR take-profit, 1% risk per trade, -3% daily
lockout. Signals are computed on COMPLETED daily bars; entries go out as
GTC bracket orders, so an after-close signal fills at the next open -
identical to the backtest's accounting.

SAFETY: hardwired to Alpaca's paper endpoint. There is no flag to make
this file trade a live account.

.env additions:
  ALPACA_API_KEY=...     (from the paper dashboard)
  ALPACA_SECRET_KEY=...
"""
import argparse
import datetime as dt
import logging
import math
import os
import sys
import time

import pandas as pd
from dotenv import load_dotenv

from bot.baseline import ATR_N, FAST, SLOW, STOP_ATR, TP_ATR
from bot.features import atr, ema
from bot.risk import RiskManager
from config import settings as bot_settings

log = logging.getLogger("alpaca")

# Validated on real ETF bars 2020-2026: GLD PF 7.8 (10 trades),
# SLV PF 1.71 (20 trades). Both metals can be long at once, so worst
# case concurrent risk is 2 x 1% on correlated assets - accepted.
TRADE_SYMBOLS = ("GLD", "SLV")
MIN_HISTORY_BARS = SLOW + 10
PAPER = True                  # do not touch


def make_clients():
    load_dotenv()
    key = os.getenv("ALPACA_API_KEY", "")
    sec = os.getenv("ALPACA_SECRET_KEY", "")
    if not key or not sec:
        raise SystemExit("Missing ALPACA_API_KEY / ALPACA_SECRET_KEY in .env "
                         "(create them in the PAPER dashboard).")
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.trading.client import TradingClient
    return TradingClient(key, sec, paper=PAPER), StockHistoricalDataClient(key, sec)


def daily_bars(data_client, symbol, days=400):
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame
    end = dt.datetime.now(dt.timezone.utc)
    req = StockBarsRequest(
        symbol_or_symbols=symbol,
        timeframe=TimeFrame.Day,
        start=end - dt.timedelta(days=int(days * 1.6)),
        end=end,
        feed=DataFeed.IEX,  # free-plan feed; SIP needs a paid subscription
    )
    bars = data_client.get_stock_bars(req).df
    if bars.empty:
        raise RuntimeError(f"No bars returned for {symbol}")
    df = bars.xs(symbol).rename(columns=str.lower)[
        ["open", "high", "low", "close", "volume"]
    ]
    df.index = pd.to_datetime(df.index, utc=True)
    # drop today's still-forming bar so signals use completed days only
    today = dt.datetime.now(dt.timezone.utc).date()
    return df[df.index.date < today]


def detect_cross(df, lookback=3):
    """Report a cross that happened within the last `lookback` completed
    bars, so one or two missed evaluation days (Mac off/asleep) don't
    lose the signal forever. Position/pending-order guards upstream make
    acting on the same cross twice impossible."""
    fast, slow = ema(df["close"], FAST), ema(df["close"], SLOW)
    above = (fast > slow).to_numpy()
    a = float(atr(df, ATR_N).iloc[-1])
    changes = (above[1:] != above[:-1]).nonzero()[0] + 1
    if len(changes) and changes[-1] >= len(above) - lookback:
        return ("golden" if above[changes[-1]] else "death"), a
    return None, a


def evaluate(trading, data, risk):
    account = trading.get_account()
    equity = float(account.equity)
    risk.set_balance(equity)
    # daily lockout using the broker's own day-over-day equity
    day_pnl = equity - float(account.last_equity)
    if day_pnl < 0:
        risk.realized_pnl_today = min(risk.realized_pnl_today, day_pnl)

    positions = {p.symbol: p for p in trading.get_all_positions()}
    pending = open_order_symbols(trading)
    for symbol in TRADE_SYMBOLS:
        try:
            evaluate_symbol(trading, data, risk, symbol, equity, positions,
                            pending)
        except Exception:
            log.exception("%s evaluation failed; continuing with the rest",
                          symbol)


def open_order_symbols(trading):
    """Symbols with unfilled orders - never stack a second entry on one."""
    from alpaca.trading.enums import QueryOrderStatus
    from alpaca.trading.requests import GetOrdersRequest
    req = GetOrdersRequest(status=QueryOrderStatus.OPEN)
    return {o.symbol for o in trading.get_orders(req)}


def evaluate_symbol(trading, data, risk, symbol, equity, positions,
                    pending=frozenset()):
    df = daily_bars(data, symbol)
    if len(df) < MIN_HISTORY_BARS:
        log.warning("%s: only %d daily bars - need %d.",
                    symbol, len(df), MIN_HISTORY_BARS)
        return
    cross, a = detect_cross(df)
    close = df["close"].iloc[-1]
    log.info("%s: close=%.2f atr=%.2f -> %s", symbol, close, a,
             cross or "no cross")

    held = positions.get(symbol)
    if cross == "death" and held:
        log.info("Death cross -> closing %s shares of %s", held.qty, symbol)
        trading.close_position(symbol)
        return
    if cross != "golden":
        return
    if held:
        log.info("%s: golden cross but position already open.", symbol)
        return
    if symbol in pending:
        log.info("%s: entry order already pending - not stacking another.",
                 symbol)
        return

    allowed, why = risk.trading_allowed()
    if not allowed:
        log.warning("Risk manager blocked entry: %s", why)
        return

    sl_dist = STOP_ATR * a
    tp_dist = TP_ATR * a
    qty = math.floor(risk.position_size_units(equity, sl_dist))
    if qty < 1:
        log.warning("%s: 1%% risk with a $%.2f stop sizes below 1 whole "
                    "share (bracket orders need whole shares). Skipping.",
                    symbol, sl_dist)
        return

    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import (
        MarketOrderRequest, StopLossRequest, TakeProfitRequest,
    )
    order = MarketOrderRequest(
        symbol=symbol,
        qty=qty,
        side=OrderSide.BUY,
        time_in_force=TimeInForce.GTC,
        order_class="bracket",
        stop_loss=StopLossRequest(stop_price=round(close - sl_dist, 2)),
        take_profit=TakeProfitRequest(limit_price=round(close + tp_dist, 2)),
    )
    log.info("Golden cross -> BUY %d %s (bracket: SL %.2f / TP %.2f)",
             qty, symbol, close - sl_dist, close + tp_dist)
    trading.submit_order(order)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--loop", action="store_true",
                    help="run forever, evaluating once per UTC day")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler("logs/alpaca.log")],
    )
    trading, data = make_clients()
    acct = trading.get_account()
    log.info("Connected to Alpaca PAPER account %s - equity $%s",
             acct.account_number, acct.equity)
    risk = RiskManager(bot_settings)

    last_eval = None
    while True:
        today = dt.datetime.now(dt.timezone.utc).date()
        if last_eval != today:
            last_eval = today
            try:
                evaluate(trading, data, risk)
            except Exception:
                log.exception("evaluate() failed; will retry next cycle")
                last_eval = None
        if not args.loop:
            break
        time.sleep(1800)


if __name__ == "__main__":
    main()
