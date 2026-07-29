"""Turn raw FRED series into leak-free model features.

Lag policy: every series is shifted forward by its publication lag
(business days, defined in download_macro.SERIES) BEFORE being aligned
to candle timestamps. A feature for bar t therefore only uses numbers
that were actually public before t.
"""
import numpy as np
import pandas as pd

from download_macro import SERIES


def load_macro(path="data/macro.parquet"):
    raw = pd.read_parquet(path)
    cols = {}
    for _sid, (name, lag) in SERIES.items():
        s = raw[name].dropna()
        if lag:
            # weekend observations shifted by BusinessDay collide on the
            # same Monday; keep the latest and dedupe
            s = pd.Series(s.to_numpy(), index=s.index + pd.offsets.BusinessDay(lag))
            s = s[~s.index.duplicated(keep="last")]
        cols[name] = s
    return pd.concat(cols, axis=1).sort_index().ffill()


def macro_features(index):
    """Features aligned to a (tz-aware) candle index."""
    m = load_macro()
    m.index = m.index.tz_localize("UTC")
    m = m.reindex(index.normalize().unique().union(m.index)).ffill()
    m = m.reindex(index.normalize())
    m.index = index  # same order, per-bar

    f = pd.DataFrame(index=index)
    f["dxy_chg_5"] = m["dxy"].pct_change(5)
    f["dxy_chg_20"] = m["dxy"].pct_change(20)
    f["real_10y"] = m["real_10y"]
    f["real_10y_chg_5"] = m["real_10y"].diff(5)
    f["real_10y_chg_20"] = m["real_10y"].diff(20)
    f["breakeven_chg_5"] = m["breakeven_10y"].diff(5)
    f["curve"] = m["nom_10y"] - m["fed_funds"]
    f["vix"] = m["vix"]
    f["vix_z"] = (m["vix"] - m["vix"].rolling(60).mean()) / m["vix"].rolling(60).std()
    f["cpi_yoy"] = m["cpi"].pct_change(252)  # ~1y of business days
    return f
