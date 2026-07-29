"""Rule-based baseline strategy (Phase 4) - the bar the AI must beat.

Trend-following on 1h bars:
  - LONG when EMA20 crosses above EMA50, SHORT on the opposite cross
  - only enter 07:00-20:00 UTC (London/NY liquidity)
  - stop-loss  = 2.0 * ATR(14) from entry
  - take-profit= 3.0 * ATR(14) from entry
  - an opposite cross closes the position even before SL/TP

Signals at bar t use only data through bar t; the backtester fills at
the OPEN of bar t+1, so there is no lookahead.
"""
from dataclasses import dataclass

from bot.features import atr, ema

FAST, SLOW, ATR_N = 20, 50, 14
STOP_ATR, TP_ATR = 2.0, 3.0
ENTRY_HOURS = range(7, 21)  # inclusive of 20:xx


@dataclass
class Signal:
    side: int          # +1 long, -1 short, 0 flat/exit
    stop_dist: float   # SL distance in price units (entry signals only)
    tp_dist: float


def compute_signals(df):
    """Vectorised: one Signal-ish row set per bar of a 1h OHLCV frame.

    Returns a DataFrame with columns: cross (+1/-1/0), atr, in_session.
    """
    fast, slow = ema(df["close"], FAST), ema(df["close"], SLOW)
    above = fast > slow
    cross = above.astype(int).diff().fillna(0)  # +1 golden, -1 death
    out = df[[]].copy()
    out["cross"] = cross
    out["atr"] = atr(df, ATR_N)
    out["in_session"] = df.index.hour.isin(ENTRY_HOURS)
    return out
