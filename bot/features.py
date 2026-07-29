"""Indicators + feature engineering (Phase 3).

Pure pandas/numpy - no TA-Lib C library to install. Every function takes
and returns pandas objects indexed by UTC candle-open time, so the same
code computes features for backtests and, later, for the live bot.

Convention: features at row t use ONLY data up to and including bar t
(no lookahead). Labels (forward returns) are the only columns allowed to
peek forward, and they are built separately in `label()`.
"""
import numpy as np
import pandas as pd

from bot.candles import CandleStore


def load_frame(symbol, tf="1h", store=None):
    """Candles from the store as a DataFrame indexed by UTC time."""
    store = store or CandleStore()
    rows = store.candles(symbol, tf)
    df = pd.DataFrame(rows, columns=["ts_ms", "open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime(df.pop("ts_ms"), unit="ms", utc=True)
    df.index.name = "time"
    return df


# -- indicators -------------------------------------------------------------

def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(close, n=14):
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50.0)


def atr(df, n=14):
    prev_close = df["close"].shift()
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def macd(close, fast=12, slow=26, signal=9):
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def bollinger_pct_b(close, n=20, k=2.0):
    mid = close.rolling(n).mean()
    sd = close.rolling(n).std()
    return (close - (mid - k * sd)) / (2 * k * sd)


# -- feature matrix ---------------------------------------------------------

def compute_features(df):
    """Model features from an OHLCV frame. Returns a new DataFrame."""
    c = df["close"]
    f = pd.DataFrame(index=df.index)

    # returns over several lookbacks (log, so they add)
    logc = np.log(c)
    for n in (1, 4, 12, 24, 72):
        f[f"ret_{n}"] = logc.diff(n)

    # trend: price vs EMAs, EMA slopes
    for n in (20, 50, 200):
        e = ema(c, n)
        f[f"ema{n}_dist"] = c / e - 1
        f[f"ema{n}_slope"] = e.pct_change(5)
    f["ema_20_50"] = ema(c, 20) / ema(c, 50) - 1

    # momentum / mean-reversion
    f["rsi_14"] = rsi(c, 14)
    line, sig, hist = macd(c)
    f["macd_hist"] = hist / c
    f["bb_pct_b"] = bollinger_pct_b(c)

    # volatility
    a = atr(df, 14)
    f["atr_pct"] = a / c
    f["atr_ratio"] = a / atr(df, 72).replace(0, np.nan)
    f["range_pct"] = (df["high"] - df["low"]) / c

    # volume vs its own recent norm
    vol_ma = df["volume"].rolling(72).mean()
    f["vol_rel"] = df["volume"] / vol_ma.replace(0, np.nan)

    # clock features (metals have strong session structure)
    hours = df.index.hour + df.index.minute / 60
    f["hod_sin"] = np.sin(2 * np.pi * hours / 24)
    f["hod_cos"] = np.cos(2 * np.pi * hours / 24)
    f["dow"] = df.index.dayofweek

    return f


def label(df, horizons=(1, 4, 24)):
    """Forward log-returns - the prediction targets. NaN near the end."""
    logc = np.log(df["close"])
    out = pd.DataFrame(index=df.index)
    for n in horizons:
        out[f"fwd_ret_{n}"] = logc.shift(-n) - logc
    return out
