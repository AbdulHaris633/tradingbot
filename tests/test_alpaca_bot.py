"""Offline tests for the Alpaca paper-trading track - no network, no keys.

Run:  python -m tests.test_alpaca_bot
"""
import datetime as dt
from types import SimpleNamespace

import numpy as np
import pandas as pd

import alpaca_bot
from bot.risk import RiskManager

SETTINGS = SimpleNamespace(risk_per_trade_pct=1.0, max_daily_loss_pct=3.0)


class FakeTrading:
    def __init__(self, equity=10_000.0, last_equity=10_000.0, positions=()):
        self._acct = SimpleNamespace(equity=str(equity),
                                     last_equity=str(last_equity),
                                     account_number="PA-TEST")
        self._positions = list(positions)
        self.submitted = []
        self.closed = []

    def get_account(self):
        return self._acct

    def get_all_positions(self):
        return self._positions

    def get_orders(self, _req=None):
        return self.pending_orders

    pending_orders = ()

    def submit_order(self, order):
        self.submitted.append(order)

    def close_position(self, symbol):
        self.closed.append(symbol)


def synthetic_bars(direction):
    if direction == "up":
        closes = [370.0] * 70 + [370 + 0.9 * i for i in range(1, 26)]
    else:
        closes = [370.0 + 0.2 * i for i in range(70)] + \
                 [384 - 1.5 * i for i in range(1, 26)]
    idx = pd.date_range("2025-01-01", periods=len(closes), freq="D", tz="UTC")
    c = pd.Series(closes, index=idx)
    return pd.DataFrame(
        {"open": c, "high": c + 0.5, "low": c - 0.5, "close": c,
         "volume": 1e6}, index=idx)


def with_bars(df):
    alpaca_bot.daily_bars = lambda *a, **k: df


def single_symbol():
    alpaca_bot.TRADE_SYMBOLS = ("GLD",)


def test_golden_cross_submits_bracket():
    single_symbol()
    trading = FakeTrading()
    risk = RiskManager(SETTINGS)
    # walk day by day over the rising tail; must buy exactly once overall
    full = synthetic_bars("up")
    buys = 0
    for cut in range(60, len(full) + 1):
        with_bars(full.iloc[:cut])
        alpaca_bot.evaluate(trading, None, risk)
        if trading.submitted and not trading._positions:
            # simulate the fill so later days see an open position
            trading._positions = [SimpleNamespace(symbol="GLD", qty="12")]
        buys = len(trading.submitted)
    assert buys == 1, f"expected exactly 1 bracket order, got {buys}"
    o = trading.submitted[0]
    assert o.symbol == "GLD" and o.qty >= 1 and o.order_class == "bracket"
    assert o.stop_loss.stop_price < o.take_profit.limit_price
    print(f"ok: golden cross -> one bracket order ({o.qty} shares, "
          f"SL {o.stop_loss.stop_price}, TP {o.take_profit.limit_price})")


def test_death_cross_closes():
    single_symbol()
    trading = FakeTrading(positions=[SimpleNamespace(symbol="GLD", qty="12")])
    risk = RiskManager(SETTINGS)
    full = synthetic_bars("down")
    for cut in range(60, len(full) + 1):
        with_bars(full.iloc[:cut])
        alpaca_bot.evaluate(trading, None, risk)
        if trading.closed:
            trading._positions = []
    assert trading.closed == ["GLD"], trading.closed
    assert trading.submitted == [], "must not buy on the way down"
    print("ok: death cross closes the position")


def test_daily_lockout_blocks():
    # broker reports equity down 4% vs yesterday -> lockout must block buys
    trading = FakeTrading(equity=9_600.0, last_equity=10_000.0)
    risk = RiskManager(SETTINGS)
    full = synthetic_bars("up")
    for cut in range(60, len(full) + 1):
        with_bars(full.iloc[:cut])
        alpaca_bot.evaluate(trading, None, risk)
    assert trading.submitted == [], trading.submitted
    print("ok: -3% daily lockout blocks entries")


def test_both_symbols_independent():
    # GLD trending up (should buy), SLV trending down while held (should sell)
    alpaca_bot.TRADE_SYMBOLS = ("GLD", "SLV")
    trading = FakeTrading(positions=[SimpleNamespace(symbol="SLV", qty="80")])
    risk = RiskManager(SETTINGS)
    up, down = synthetic_bars("up"), synthetic_bars("down")
    alpaca_bot.daily_bars = lambda _d, sym, **k: up if sym == "GLD" else down
    bought = closed = False
    for cut_off in range(0, 26):
        up_cut, down_cut = up.iloc[:70 + cut_off], down.iloc[:70 + cut_off]
        alpaca_bot.daily_bars = (
            lambda _d, sym, **k: up_cut if sym == "GLD" else down_cut)
        alpaca_bot.evaluate(trading, None, risk)
        if trading.submitted and not any(p.symbol == "GLD" for p in trading._positions):
            trading._positions.append(SimpleNamespace(symbol="GLD", qty="12"))
        if trading.closed:
            trading._positions = [p for p in trading._positions if p.symbol != "SLV"]
    assert [o.symbol for o in trading.submitted] == ["GLD"], trading.submitted
    assert trading.closed == ["SLV"], trading.closed
    print("ok: GLD buys while SLV closes - symbols independent")


def main():
    real = alpaca_bot.daily_bars
    real_syms = alpaca_bot.TRADE_SYMBOLS
    try:
        test_golden_cross_submits_bracket()
        test_death_cross_closes()
        test_daily_lockout_blocks()
        test_both_symbols_independent()
    finally:
        alpaca_bot.daily_bars = real
        alpaca_bot.TRADE_SYMBOLS = real_syms
    print("\nALL ALPACA TESTS PASSED")


if __name__ == "__main__":
    main()
