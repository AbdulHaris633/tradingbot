"""Live spot prices for gold & silver + tick logging.

cTrader sends prices as integers scaled by 1e5 (e.g. XAUUSD 2410.55
arrives as 241055000). We convert once here and nowhere else.

Ticks are appended to data/ticks.sqlite so that from day one you are
building your *own* dataset alongside any downloaded history.
"""
import logging
import sqlite3
import time
from pathlib import Path

from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOASpotEvent,
    ProtoOASubscribeSpotsReq,
)

log = logging.getLogger("bot.market_data")

PRICE_SCALE = 100_000
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ticks.sqlite"


class MarketData:
    def __init__(self, client, symbol_book):
        self.client = client
        self.symbols = symbol_book
        self.last = {}  # "XAUUSD" -> {"bid": float, "ask": float, "ts": int}
        self._tick_callbacks = []
        self._db = self._open_db()
        client.on_message(self._handle)

    def on_tick(self, cb):
        """cb(symbol_name, bid, ask, timestamp_ms)"""
        self._tick_callbacks.append(cb)

    def subscribe(self):
        req = ProtoOASubscribeSpotsReq()
        req.ctidTraderAccountId = self.client.account_id
        req.symbolId.extend(
            s.symbolId for s in self.symbols.by_name.values()
        )
        self.client.send(req)
        log.info("Subscribed to spots: %s", list(self.symbols.by_name))

    def mid(self, name):
        q = self.last.get(name.upper())
        return (q["bid"] + q["ask"]) / 2 if q else None

    # -- internals ----------------------------------------------------------

    def _open_db(self):
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(DB_PATH)
        db.execute(
            "CREATE TABLE IF NOT EXISTS ticks ("
            " ts_ms INTEGER, symbol TEXT, bid REAL, ask REAL)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS ix_ticks ON ticks(symbol, ts_ms)")
        return db

    def _handle(self, _ptype, msg):
        if not isinstance(msg, ProtoOASpotEvent):
            return
        name = self.symbols.by_id.get(msg.symbolId)
        if name is None:
            return

        prev = self.last.get(name, {})
        bid = msg.bid / PRICE_SCALE if msg.HasField("bid") else prev.get("bid")
        ask = msg.ask / PRICE_SCALE if msg.HasField("ask") else prev.get("ask")
        if bid is None or ask is None:
            return
        ts = msg.timestamp if msg.HasField("timestamp") else int(time.time() * 1000)

        self.last[name] = {"bid": bid, "ask": ask, "ts": ts}
        self._db.execute(
            "INSERT INTO ticks VALUES (?,?,?,?)", (ts, name, bid, ask)
        )
        self._db.commit()

        for cb in self._tick_callbacks:
            cb(name, bid, ask, ts)
