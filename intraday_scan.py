"""Scan classic short-term strategy archetypes on 10y of 15m metal bars.

Run:  python intraday_scan.py

Archetypes (fixed a priori - nothing is tuned to the data):
  rsi_mr    - RSI(14) mean reversion: long when RSI recrosses UP through
              30, short when it recrosses DOWN through 70
  bb_fade   - Bollinger(20,2) fade: long on first close below the lower
              band, short on first close above the upper
  brk20     - 20-bar breakout: long on a new 20-bar high close, short on
              a new 20-bar low close (short-term momentum)

All go through backtest.simulate(): next-bar-open fills, spread charged,
stop-before-target, 1% risk, -3% daily lockout. Entries restricted to
the liquid US/London overlap. Mean-reversion exits are symmetric
(SL 1.5*ATR / TP 1.5*ATR); breakout keeps the trend 2/3 profile.
"""
import numpy as np
import pandas as pd

import backtest
from backtest import metrics, simulate
from bot.features import atr, bollinger_pct_b, load_frame, rsi

SESSION_HOURS = range(12, 20)  # ~London/NY overlap, UTC


def base_frame(symbol):
    df = load_frame(symbol, "15m")
    sig = df[[]].copy()
    sig["atr"] = atr(df, 14)
    sig["in_session"] = df.index.hour.isin(SESSION_HOURS)
    return df, sig


def sig_rsi_mr(df):
    r = rsi(df["close"], 14)
    up = (r > 30) & (r.shift() <= 30)
    dn = (r < 70) & (r.shift() >= 70)
    return np.where(up, 1, np.where(dn, -1, 0))


def sig_bb_fade(df):
    b = bollinger_pct_b(df["close"], 20, 2.0)
    lo = (b < 0) & (b.shift() >= 0)
    hi = (b > 1) & (b.shift() <= 1)
    return np.where(lo, 1, np.where(hi, -1, 0))


def sig_brk20(df):
    c = df["close"]
    hi = c >= c.rolling(20).max()
    lo = c <= c.rolling(20).min()
    new_hi = hi & ~hi.shift().fillna(False).astype(bool)
    new_lo = lo & ~lo.shift().fillna(False).astype(bool)
    return np.where(new_hi, 1, np.where(new_lo, -1, 0))


STRATS = {
    "rsi_mr": (sig_rsi_mr, 1.5, 1.5),
    "bb_fade": (sig_bb_fade, 1.5, 1.5),
    "brk20": (sig_brk20, 2.0, 3.0),
}


def main():
    rows = []
    for symbol in ("XAUUSD", "XAGUSD"):
        df, base = base_frame(symbol)
        for name, (fn, sl_mult, tp_mult) in STRATS.items():
            backtest.STOP_ATR, backtest.TP_ATR = sl_mult, tp_mult
            sig = base.copy()
            sig["cross"] = fn(df)
            trades, curve = simulate(df, sig, symbol)
            m = metrics(trades, curve)
            hold = None
            rows.append({"symbol": symbol, "strategy": name, **m})
            print(f"{symbol} {name:8} PF={m['profit_factor']:<5} "
                  f"win%={m['win_rate_pct']:<5} trades={m['trades']:<5} "
                  f"ret={m['total_return_pct']}% maxDD={m['max_drawdown_pct']}% "
                  f"sharpe={m['sharpe']}")
    pd.DataFrame(rows).to_csv("data/intraday_scan.csv", index=False)


if __name__ == "__main__":
    main()
