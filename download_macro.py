"""Phase 6: macro data that actually moves gold & silver, from FRED (free).

Run:  python download_macro.py
Writes data/macro.parquet - one wide daily DataFrame of RAW series.

Publication lags are NOT applied here; they are applied at feature-build
time (bot/macro_features.py) so the policy is explicit and testable.
"""
import io
import urllib.request

import pandas as pd

# series id -> (column name, business-day publication lag to avoid lookahead)
SERIES = {
    "DTWEXBGS": ("dxy", 5),        # broad USD index; FRED posts ~1wk late
    "DFII10": ("real_10y", 1),     # 10y TIPS real yield - gold's arch-driver
    "DGS10": ("nom_10y", 1),       # 10y nominal
    "T10YIE": ("breakeven_10y", 1),# inflation expectations
    "VIXCLS": ("vix", 1),          # risk appetite
    "DFF": ("fed_funds", 1),       # policy rate
    "CPIAUCSL": ("cpi", 45),       # monthly CPI, published mid-next-month
}


def fetch(series_id):
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    csv = urllib.request.urlopen(req, timeout=30).read().decode()
    s = pd.read_csv(io.StringIO(csv), index_col=0, parse_dates=True).iloc[:, 0]
    return pd.to_numeric(s, errors="coerce")


def main():
    frames = {}
    for sid, (name, _lag) in SERIES.items():
        s = fetch(sid)
        frames[name] = s
        print(f"{sid:12} -> {name:14} {s.dropna().index[0].date()} .. "
              f"{s.dropna().index[-1].date()}  ({s.notna().sum()} obs)")
    df = pd.DataFrame(frames)
    df.index.name = "date"
    df.to_parquet("data/macro.parquet")
    print(f"\nSaved data/macro.parquet  {df.shape[0]} days x {df.shape[1]} series")


if __name__ == "__main__":
    main()
