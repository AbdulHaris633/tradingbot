"""Backtest the baseline strategy over the downloaded history.

Run:  python backtest.py                # both metals, 1h bars, $10k each
      python backtest.py --start 2022-01-01

Honest-accounting rules:
  - signals on bar t are filled at the OPEN of bar t+1 (no lookahead)
  - spread charged on every round trip (IC Markets-like raw spreads)
  - if a bar's range touches both SL and TP, the STOP is assumed hit
  - PRD risk rules enforced: 1% risk per trade, -3% daily loss lockout
"""
import argparse
import math

import numpy as np
import pandas as pd

from bot.baseline import STOP_ATR, TP_ATR
from bot.baseline import compute_signals
from bot.features import load_frame

SPREAD = {"XAUUSD": 0.30, "XAGUSD": 0.03}   # typical raw spread, price units
LOT_STEP = {"XAUUSD": 1.0, "XAGUSD": 50.0}  # 0.01 lot = 1 oz gold / 50 oz silver
START_EQUITY = 10_000.0
RISK_PCT = 1.0
DAILY_LOCKOUT_PCT = 3.0


def run(symbol, start=None, tf="1h", long_only=False):
    df = load_frame(symbol, tf)
    if start:
        df = df[df.index >= pd.Timestamp(start, tz="UTC")]
    sig = compute_signals(df)
    if tf in ("4h", "1d"):
        sig["in_session"] = True  # session filter only makes sense intraday
    return simulate(df, sig, symbol, long_only)


def simulate(df, sig, symbol, long_only=False):
    """Run any signal frame (columns: cross, atr, in_session) through the
    same honest accounting. Returns (trades_df, equity_curve)."""
    equity = START_EQUITY
    pos = None            # dict(side, size, entry, sl, tp)
    trades = []
    curve = []            # (time, equity)
    day = None
    day_start_equity = equity
    locked = False
    spread = SPREAD[symbol]
    step = LOT_STEP[symbol]

    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    times = df.index
    cross = sig["cross"].to_numpy()
    atrs = sig["atr"].to_numpy()
    in_sess = sig["in_session"].to_numpy()

    def close_pos(price, t, reason):
        nonlocal equity, pos
        pnl = pos["side"] * (price - pos["entry"]) * pos["size"]
        pnl -= spread * pos["size"]  # round-trip spread cost
        equity += pnl
        trades.append({"exit_time": t, "pnl": pnl, "reason": reason})
        pos = None

    for i in range(1, len(df)):
        t = times[i]
        # new UTC day -> reset lockout
        if t.date() != day:
            day = t.date()
            day_start_equity = equity
            locked = False

        o, h, l = opens[i], highs[i], lows[i]

        # 1) manage open position on this bar
        if pos:
            if cross[i - 1] != 0 and cross[i - 1] != pos["side"]:
                close_pos(o, t, "flip")            # opposite cross: out at open
            elif pos["side"] == 1 and l <= pos["sl"]:
                close_pos(pos["sl"], t, "stop")    # stop assumed before target
            elif pos["side"] == -1 and h >= pos["sl"]:
                close_pos(pos["sl"], t, "stop")
            elif pos["side"] == 1 and h >= pos["tp"]:
                close_pos(pos["tp"], t, "target")
            elif pos["side"] == -1 and l <= pos["tp"]:
                close_pos(pos["tp"], t, "target")

        # daily lockout check on realized equity
        if not locked and equity <= day_start_equity * (1 - DAILY_LOCKOUT_PCT / 100):
            locked = True

        # 2) enter on last bar's signal at this bar's open
        c = cross[i - 1]
        if (pos is None and not locked and c != 0 and in_sess[i - 1]
                and not (long_only and c < 0)):
            a = atrs[i - 1]
            if not math.isnan(a) and a > 0:
                side = int(c)
                stop_dist = STOP_ATR * a
                risk = equity * RISK_PCT / 100
                size = math.floor(risk / stop_dist / step) * step
                if size > 0:
                    entry = o + spread if side == 1 else o  # bid candles
                    pos = {
                        "side": side,
                        "size": size,
                        "entry": entry,
                        "sl": entry - side * stop_dist,
                        "tp": entry + side * TP_ATR * a,
                    }

        curve.append((t, equity if pos is None else
                      equity + pos["side"] * (df["close"].iloc[i] - pos["entry"]) * pos["size"]))

    if pos:
        close_pos(df["close"].iloc[-1], times[-1], "eod")

    return pd.DataFrame(trades), pd.Series(
        [e for _, e in curve], index=[t for t, _ in curve], name="equity"
    )


def metrics(trades, curve):
    daily = curve.resample("1D").last().dropna()
    rets = daily.pct_change().dropna()
    years = (curve.index[-1] - curve.index[0]).days / 365.25
    total = curve.iloc[-1] / START_EQUITY - 1
    dd = (curve / curve.cummax() - 1).min()
    wins = trades[trades.pnl > 0]
    losses = trades[trades.pnl <= 0]
    return {
        "final_equity": round(curve.iloc[-1], 2),
        "total_return_pct": round(total * 100, 1),
        "cagr_pct": round(((1 + total) ** (1 / years) - 1) * 100, 2),
        "max_drawdown_pct": round(dd * 100, 1),
        "sharpe": round(rets.mean() / rets.std() * np.sqrt(252), 2) if rets.std() else 0,
        "trades": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if len(trades) else 0,
        "profit_factor": round(wins.pnl.sum() / -losses.pnl.sum(), 2)
        if losses.pnl.sum() < 0 else float("inf"),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbols", nargs="+", default=["XAUUSD", "XAGUSD"])
    ap.add_argument("--start", default=None)
    ap.add_argument("--tf", default="1h", choices=["1h", "4h", "1d"])
    ap.add_argument("--long-only", action="store_true")
    args = ap.parse_args()

    for sym in args.symbols:
        trades, curve = run(sym, args.start, args.tf, args.long_only)
        curve.to_csv(f"data/backtest_{sym}.csv")
        mode = "long-only" if args.long_only else "long/short"
        print(f"\n=== {sym} baseline ({args.tf} EMA20/50 {mode}, "
              f"{RISK_PCT}% risk, {DAILY_LOCKOUT_PCT}% lockout) ===")
        for k, v in metrics(trades, curve).items():
            print(f"  {k:18} {v}")
        by = trades.groupby("reason").pnl.agg(["count", "sum"]).round(0)
        print(by.to_string())


if __name__ == "__main__":
    main()
