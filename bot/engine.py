"""Live trading engine: ticks -> candles -> strategy -> risk -> orders.

Deployed strategy (chosen by the Phase 4/5 backtests): daily EMA20/50
long-only trend on XAUUSD, 2*ATR(14) stop, 3*ATR take-profit. Silver and
the ML model stayed research-only - neither beat this after costs.

Design notes:
  - Live ticks are aggregated into 1m candles and written into the SAME
    store as the downloaded history, so EMAs are warm from 10 years of
    data at startup and the dataset keeps growing while the bot runs.
  - Candles use BID prices, matching the Dukascopy history and the
    backtester's accounting.
  - Strategy is evaluated once per completed UTC day (the bar the
    backtest traded on). All entries pass RiskManager; exits on death
    cross; SL/TP live server-side from order placement.
  - No Twisted imports here: `on_tick(...)` and `on_timer(now)` are
    plain methods, so the whole engine is testable offline by replay.
"""
import datetime as dt
import logging

from bot.candles import CandleStore
from bot.features import atr, ema
from bot.baseline import ATR_N, FAST, SLOW, STOP_ATR, TP_ATR
from bot.session import market_open

log = logging.getLogger("bot.engine")

TRADE_SYMBOL = "XAUUSD"
LABEL = "metals-bot-baseline"
MIN_HISTORY_BARS = SLOW + 10
STALE_DAYS_WARN = 4


class TradingEngine:
    def __init__(self, settings, store, orders, risk, market, get_balance):
        self.settings = settings
        self.store = store
        self.orders = orders
        self.risk = risk
        self.market = market            # MarketData (for .last quotes); may be None in tests
        self.get_balance = get_balance  # callable -> account balance
        self._building = {}             # symbol -> current 1m candle dict
        self._last_eval_day = None
        self._check_history()

    # -- tick -> 1m candles -------------------------------------------------

    def on_tick(self, symbol, bid, _ask, ts_ms):
        minute = ts_ms - ts_ms % 60_000
        cur = self._building.get(symbol)
        if cur and cur["ts"] != minute:
            self._flush(symbol)
            cur = None
        if cur is None:
            self._building[symbol] = {
                "ts": minute, "o": bid, "h": bid, "l": bid, "c": bid, "n": 1,
            }
        else:
            cur["h"] = max(cur["h"], bid)
            cur["l"] = min(cur["l"], bid)
            cur["c"] = bid
            cur["n"] += 1

    def _flush(self, symbol):
        cur = self._building.pop(symbol, None)
        if not cur:
            return
        day = dt.datetime.fromtimestamp(
            cur["ts"] / 1000, dt.timezone.utc
        ).date().isoformat()
        with self.store.db:
            self.store.db.execute(
                "INSERT OR REPLACE INTO candles_1m VALUES (?,?,?,?,?,?,?)",
                (symbol, cur["ts"], cur["o"], cur["h"], cur["l"], cur["c"],
                 float(cur["n"])),  # volume = tick count for live bars
            )

    # -- periodic strategy evaluation ---------------------------------------

    def on_timer(self, now=None):
        """Call ~once a minute. Flushes stale candles; at the first call
        of a new UTC day, evaluates the daily strategy."""
        now = now or dt.datetime.now(dt.timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        for symbol, cur in list(self._building.items()):
            if now_ms - cur["ts"] >= 120_000:  # minute is long over
                self._flush(symbol)

        today = now.date()
        if self._last_eval_day != today:
            self._last_eval_day = today
            self.evaluate_daily(now)

    def evaluate_daily(self, now):
        """Trend logic on COMPLETED daily bars (yesterday and back)."""
        day_start_ms = int(
            dt.datetime(now.year, now.month, now.day,
                        tzinfo=dt.timezone.utc).timestamp() * 1000
        )
        rows = self.store.candles(TRADE_SYMBOL, "1d", end_ms=day_start_ms)
        if len(rows) < MIN_HISTORY_BARS:
            log.warning("Only %d daily bars in store - need %d. Run "
                        "download_history.py first.", len(rows), MIN_HISTORY_BARS)
            return
        import pandas as pd
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        fast = ema(df["close"], FAST)
        slow = ema(df["close"], SLOW)
        above_now = fast.iloc[-1] > slow.iloc[-1]
        above_prev = fast.iloc[-2] > slow.iloc[-2]
        golden = above_now and not above_prev
        death = above_prev and not above_now
        a = atr(df, ATR_N).iloc[-1]
        log.info("Daily eval %s: close=%.2f ema%d=%.2f ema%d=%.2f atr=%.2f "
                 "%s", TRADE_SYMBOL, df['close'].iloc[-1], FAST, fast.iloc[-1],
                 SLOW, slow.iloc[-1], a,
                 "GOLDEN-CROSS" if golden else "DEATH-CROSS" if death else "no cross")

        my_positions = {
            pid: p for pid, p in self.orders.open_positions.items()
            if p.tradeData.label == LABEL
        }

        if death and my_positions:
            log.info("Death cross -> closing %d position(s)", len(my_positions))
            for pid, p in my_positions.items():
                self.orders.close_position(pid, p.tradeData.volume)
            return

        if golden and not my_positions:
            self.open_long(a)

    def open_long(self, atr_value):
        if self.settings.env != "demo":
            log.error("Engine is demo-only for now. Refusing on env=%s.",
                      self.settings.env)
            return
        if not market_open():
            log.info("Signal fired but market is closed; will not chase.")
            return
        allowed, why = self.risk.trading_allowed()
        if not allowed:
            log.warning("Risk manager blocked entry: %s", why)
            return
        sl = STOP_ATR * atr_value
        tp = TP_ATR * atr_value
        units = self.risk.position_size_units(self.get_balance(), sl)
        if units <= 0:
            log.warning("Position size rounded to zero - balance too small "
                        "for this stop distance.")
            return
        log.info("Golden cross -> BUY %.2f oz %s (SL $%.2f, TP $%.2f)",
                 units, TRADE_SYMBOL, sl, tp)
        self.orders.market_order(TRADE_SYMBOL, "BUY", units, sl, tp, label=LABEL)

    # -- internals ----------------------------------------------------------

    def _check_history(self):
        cov = self.store.coverage(TRADE_SYMBOL)
        if not cov:
            log.warning("Candle store is EMPTY - run download_history.py, "
                        "otherwise the strategy cannot evaluate.")
            return
        age = (dt.datetime.now(dt.timezone.utc).date()
               - dt.date.fromisoformat(cov[1])).days
        if age > STALE_DAYS_WARN:
            log.warning("Candle history ends %s (%d days ago). Run "
                        "download_history.py to top up before trading.",
                        cov[1], age)
