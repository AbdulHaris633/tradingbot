"""Build the ML training dataset (Phase 5 input) from stored candles.

Run:  python build_features.py            # both metals, 1h bars
Writes data/features_{SYMBOL}_1h.parquet with ~25 leak-free features
plus forward-return labels (fwd_ret_1/4/24). Rows with incomplete
indicator warm-up or missing labels are dropped.
"""
import argparse

from bot.features import compute_features, label, load_frame


def build(symbol, tf="1h"):
    df = load_frame(symbol, tf)
    feats = compute_features(df)
    labels = label(df)
    out = feats.join(labels).dropna()
    path = f"data/features_{symbol}_{tf}.parquet"
    out.to_parquet(path)
    print(f"{symbol} {tf}: {out.shape[0]:,} rows x {out.shape[1]} cols "
          f"({out.index[0]:%Y-%m-%d} -> {out.index[-1]:%Y-%m-%d}) -> {path}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbols", nargs="+", default=["XAUUSD", "XAGUSD"])
    ap.add_argument("--tf", default="1h")
    args = ap.parse_args()
    for sym in args.symbols:
        build(sym, args.tf)


if __name__ == "__main__":
    main()
