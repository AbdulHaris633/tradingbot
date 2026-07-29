"""Phase 5: LightGBM prediction engine with walk-forward evaluation.

Run:  python train_model.py

For each symbol:
  - features/labels from bot.features on 1h bars (target: 24h fwd return)
  - walk-forward: retrain every calendar year on ALL history before that
    year (minus a 24-bar embargo so no label straddles the split), then
    predict that year. Out-of-sample predictions cover 2019 -> mid-2026.
  - trade rule: long while prediction is in the top quantile of the
    train-set predictions, short in the bottom quantile, else no entry.
    Entries/exits/SL/TP/risk go through backtest.simulate - identical
    accounting to the baseline.
  - report predictive metrics (IC, directional accuracy) and economic
    metrics vs the baseline over the SAME out-of-sample window.

Models for live use are saved to models/{SYMBOL}_lgbm.txt (final fold,
trained on everything).
"""
import argparse
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from backtest import metrics, run, simulate
from bot.baseline import ATR_N, ENTRY_HOURS
from bot.features import atr, compute_features, label, load_frame

HORIZON = 24          # predict 24h forward log-return
EMBARGO = HORIZON     # bars dropped at train end so labels don't straddle
FIRST_TEST_YEAR = 2019
Q_HI, Q_LO = 0.85, 0.15

PARAMS = dict(
    n_estimators=400,
    learning_rate=0.03,
    num_leaves=31,
    min_child_samples=200,
    subsample=0.8,
    subsample_freq=1,
    colsample_bytree=0.8,
    random_state=42,
    verbose=-1,
)


def cross_features(symbol, index, tf):
    """The other metal's momentum + the gold/silver ratio - real cross-asset
    signal that a single-symbol model can't see."""
    other = "XAGUSD" if symbol == "XAUUSD" else "XAUUSD"
    oc = load_frame(other, tf)["close"].reindex(index).ffill()
    sc = load_frame(symbol, tf)["close"].reindex(index).ffill()
    x = pd.DataFrame(index=index)
    lo = np.log(oc)
    for n in (1, 5, 20):
        x[f"x_ret_{n}"] = lo.diff(n)
    ratio = np.log(sc / oc)
    x["ratio_z"] = (ratio - ratio.rolling(60).mean()) / ratio.rolling(60).std()
    return x


def walk_forward(symbol, tf="1h", horizon=HORIZON, use_cross=False,
                 use_macro=False):
    df = load_frame(symbol, tf)
    X = compute_features(df)
    if use_cross:
        X = X.join(cross_features(symbol, df.index, tf))
    if use_macro:
        from bot.macro_features import macro_features
        X = X.join(macro_features(df.index))
    y = label(df, horizons=(horizon,))[f"fwd_ret_{horizon}"]
    ok = X.notna().all(axis=1) & y.notna()
    X, y = X[ok], y[ok]

    preds = pd.Series(np.nan, index=X.index)
    hi_thr = pd.Series(np.nan, index=X.index)
    lo_thr = pd.Series(np.nan, index=X.index)
    model = None
    for year in range(FIRST_TEST_YEAR, X.index[-1].year + 1):
        t0 = pd.Timestamp(f"{year}-01-01", tz="UTC")
        t1 = pd.Timestamp(f"{year + 1}-01-01", tz="UTC")
        tr = X.index < t0
        te = (X.index >= t0) & (X.index < t1)
        if not te.any():
            continue
        Xtr, ytr = X[tr].iloc[:-horizon], y[tr].iloc[:-horizon]
        model = lgb.LGBMRegressor(**PARAMS).fit(Xtr, ytr)
        preds[te] = model.predict(X[te])
        # thresholds chosen on TRAIN predictions only
        ptr = model.predict(Xtr)
        hi_thr[te] = np.quantile(ptr, Q_HI)
        lo_thr[te] = np.quantile(ptr, Q_LO)

    # save a live-ready model trained on all data
    Path("models").mkdir(exist_ok=True)
    final = lgb.LGBMRegressor(**PARAMS).fit(X.iloc[:-horizon], y.iloc[:-horizon])
    final.booster_.save_model(f"models/{symbol}_lgbm.txt")

    oos = preds.notna()
    return df, X, y, preds[oos], hi_thr[oos], lo_thr[oos], model


def evaluate(symbol, tf="1h", horizon=HORIZON, use_cross=False, use_macro=False):
    df, X, y, preds, hi, lo, last_model = walk_forward(symbol, tf, horizon, use_cross, use_macro)

    yo = y.loc[preds.index]
    ic = spearmanr(preds, yo).statistic
    hit = float(np.mean(np.sign(preds - preds.median()) == np.sign(yo)))

    # build a signal frame over the OOS window and simulate
    dfo = df.loc[preds.index[0]:]
    sig = dfo[[]].copy()
    p = preds.reindex(dfo.index)
    sig["cross"] = np.where(p > hi.reindex(dfo.index), 1,
                     np.where(p < lo.reindex(dfo.index), -1, 0))
    sig["atr"] = atr(dfo, ATR_N)
    sig["in_session"] = (True if tf == "1d"
                     else dfo.index.hour.isin(ENTRY_HOURS))
    trades, curve = simulate(dfo, sig, symbol)

    # baseline over the SAME window for a fair fight
    base_trades, base_curve = run(symbol, start=str(preds.index[0].date()),
                                  tf="1d", long_only=True)

    print(f"\n=== {symbol} - LightGBM {tf}/H{horizon}{'+cross' if use_cross else ''}{'+macro' if use_macro else ''} walk-forward OOS "
          f"({preds.index[0].date()} -> {preds.index[-1].date()}) ===")
    print(f"  information coefficient (spearman): {ic:.4f}")
    print(f"  directional hit rate vs median:     {hit:.3f}")
    print("  -- model, traded through simulate() --")
    for k, v in metrics(trades, curve).items():
        print(f"    {k:18} {v}")
    print("  -- baseline (1d long-only) same window --")
    for k, v in metrics(base_trades, base_curve).items():
        print(f"    {k:18} {v}")

    imp = pd.Series(last_model.feature_importances_, index=X.columns)
    print("  top features:", ", ".join(imp.nlargest(6).index))
    curve.to_csv(f"data/model_equity_{symbol}.csv")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbols", nargs="+", default=["XAUUSD", "XAGUSD"])
    ap.add_argument("--tf", default="1h", choices=["1h", "4h", "1d"])
    ap.add_argument("--horizon", type=int, default=HORIZON)
    ap.add_argument("--cross", action="store_true")
    ap.add_argument("--macro", action="store_true")
    args = ap.parse_args()
    for sym in args.symbols:
        evaluate(sym, args.tf, args.horizon, args.cross, args.macro)


if __name__ == "__main__":
    main()
