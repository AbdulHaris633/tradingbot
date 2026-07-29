"""Offline tests for the live trading engine - no broker, no network.

Run:  python -m tests.test_engine
"""
import datetime as dt
import tempfile
from pathlib import Path
from types import SimpleNamespace

from bot.candles import CandleStore
from bot.engine import LABEL, TRADE_SYMBOL, TradingEngine
from bot.risk import RiskManager

SETTINGS = SimpleNamespace(env="demo", risk_per_trade_pct=1.0,
                           max_daily_loss_pct=3.0)


class FakeOrders:
    def __init__(self):
        self.open_positions = {}
        self.placed = []
        self.closed = []

    def market_order(self, symbol, side, units, sl, tp, label=""):
        self.placed.append((symbol, side, units, sl, tp, label))
        pos = SimpleNamespace(
            positionId=len(self.placed),
            tradeData=SimpleNamespace(volume=int(units * 100), label=label),
        )
        self.open_positions[pos.positionId] = pos

    def close_position(self, pid, volume):
        self.closed.append((pid, volume))
        self.open_positions.pop(pid, None)


def make_engine(store, orders=None, balance=10_000.0):
    orders = orders or FakeOrders()
    risk = RiskManager(SETTINGS)
    risk.set_balance(balance)
    eng = TradingEngine(SETTINGS, store, orders, risk, None, lambda: balance)
    return eng, orders, risk


def seed_daily_history(store, closes, start=dt.date(2025, 1, 1)):
    """One synthetic 1m candle per day is enough to form daily bars."""
    for i, c in enumerate(closes):
        day = start + dt.timedelta(days=i)
        ts = int(dt.datetime(day.year, day.month, day.day, 12,
                             tzinfo=dt.timezone.utc).timestamp() * 1000)
        store.upsert_day(TRADE_SYMBOL, day.isoformat(),
                         [(ts, c, c + 1, c - 1, c, 10.0)])
    return start + dt.timedelta(days=len(closes))


def test_tick_aggregation(tmp):
    store = CandleStore(tmp / "c1.sqlite")
    eng, _, _ = make_engine(store)
    t0 = 1_700_000_040_000  # some minute boundary
    eng.on_tick("XAUUSD", 4000.0, 4000.3, t0)
    eng.on_tick("XAUUSD", 4005.0, 4005.3, t0 + 10_000)
    eng.on_tick("XAUUSD", 3999.0, 3999.3, t0 + 20_000)
    eng.on_tick("XAUUSD", 4002.0, 4002.3, t0 + 61_000)  # next minute -> flush
    rows = store.candles("XAUUSD", "1m")
    assert len(rows) == 1, rows
    ts, o, h, l, c, v = rows[0]
    assert (ts, o, h, l, c, v) == (t0, 4000.0, 4005.0, 3999.0, 3999.0, 3.0), rows[0]
    # stale-flush via timer
    eng.on_timer(dt.datetime.fromtimestamp((t0 + 250_000) / 1000, dt.timezone.utc))
    assert len(store.candles("XAUUSD", "1m")) == 2
    print("ok: tick aggregation")


def cross_path(direction):
    """Daily closes: long flat base, then a strong move that crosses EMAs."""
    if direction == "up":
        return [2000.0] * 70 + [2000 + 8 * i for i in range(1, 26)]
    # gentle uptrend (fast EMA above slow), then a hard drop -> death cross
    return [2200.0 + i for i in range(70)] + [2270 - 12 * i for i in range(1, 26)]


def test_golden_cross_buys(tmp):
    store = CandleStore(tmp / "c2.sqlite")
    # rising path: EMA20 crosses above EMA50 somewhere -> engine should buy
    # exactly once (subsequent days: no new cross, position already open)
    closes = cross_path("up")
    end = seed_daily_history(store, closes)
    eng, orders, _ = make_engine(store)
    bought_days = 0
    for i in range(len(closes) - 60, len(closes)):
        day = dt.date(2025, 1, 1) + dt.timedelta(days=i + 1)
        eng.evaluate_daily(dt.datetime(day.year, day.month, day.day,
                                       0, 5, tzinfo=dt.timezone.utc))
        bought_days = len(orders.placed)
    assert bought_days == 1, f"expected exactly 1 entry, got {bought_days}"
    sym, side, units, sl, tp, label = orders.placed[0]
    assert sym == TRADE_SYMBOL and side == "BUY" and label == LABEL
    assert units > 0 and tp > sl > 0
    # 1% risk: units * sl ~= 100 (1% of 10k), allow rounding
    assert abs(units * sl - 100.0) < 1.0, (units, sl)
    print(f"ok: golden cross buys once ({units:.2f} oz, SL ${sl:.2f})")


def test_death_cross_closes(tmp):
    store = CandleStore(tmp / "c3.sqlite")
    closes = cross_path("down")
    seed_daily_history(store, closes)
    eng, orders, _ = make_engine(store)
    # pretend we already hold a bot-labelled position
    pos = SimpleNamespace(positionId=99,
                          tradeData=SimpleNamespace(volume=500, label=LABEL))
    orders.open_positions[99] = pos
    for i in range(len(closes) - 60, len(closes)):
        day = dt.date(2025, 1, 1) + dt.timedelta(days=i + 1)
        eng.evaluate_daily(dt.datetime(day.year, day.month, day.day,
                                       0, 5, tzinfo=dt.timezone.utc))
    assert orders.closed == [(99, 500)], orders.closed
    assert orders.placed == [], "must not re-enter after a death-cross exit"
    print("ok: death cross closes the labelled position")


def test_risk_lockout_blocks_entry(tmp):
    store = CandleStore(tmp / "c4.sqlite")
    closes = cross_path("up")
    seed_daily_history(store, closes)
    eng, orders, risk = make_engine(store)
    risk.record_realized_pnl(-400)  # -4% of 10k -> beyond -3% lockout
    for i in range(len(closes) - 60, len(closes)):
        day = dt.date(2025, 1, 1) + dt.timedelta(days=i + 1)
        eng.evaluate_daily(dt.datetime(day.year, day.month, day.day,
                                       0, 5, tzinfo=dt.timezone.utc))
    assert orders.placed == [], orders.placed
    print("ok: daily-loss lockout blocks entries")


def test_non_demo_refused(tmp):
    store = CandleStore(tmp / "c5.sqlite")
    closes = cross_path("up")
    seed_daily_history(store, closes)
    eng, orders, _ = make_engine(store)
    eng.settings = SimpleNamespace(**{**SETTINGS.__dict__, "env": "live"})
    for i in range(len(closes) - 60, len(closes)):
        day = dt.date(2025, 1, 1) + dt.timedelta(days=i + 1)
        eng.evaluate_daily(dt.datetime(day.year, day.month, day.day,
                                       0, 5, tzinfo=dt.timezone.utc))
    assert orders.placed == [], "live env must refuse to trade"
    print("ok: non-demo environment refused")


def main():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_tick_aggregation(tmp)
        test_golden_cross_buys(tmp)
        test_death_cross_closes(tmp)
        test_risk_lockout_blocks_entry(tmp)
        test_non_demo_refused(tmp)
    print("\nALL ENGINE TESTS PASSED")


if __name__ == "__main__":
    main()
