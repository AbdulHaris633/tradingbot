"""SQLite store for OHLCV candles.

The base timeframe is 1m (what we download from Dukascopy and what the
live bot will build from ticks). Higher timeframes (5m, 15m, 1h, 4h, 1d)
are resampled on demand with plain SQL so we never store data twice.

All timestamps are UTC epoch milliseconds of the candle *open*.
"""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "candles.sqlite"

TF_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


class CandleStore:
    def __init__(self, db_path=DB_PATH):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS candles_1m (
                symbol TEXT NOT NULL,
                ts_ms  INTEGER NOT NULL,
                open REAL, high REAL, low REAL, close REAL, volume REAL,
                PRIMARY KEY (symbol, ts_ms)
            ) WITHOUT ROWID;
            -- one row per (symbol, utc day) so downloads can resume
            CREATE TABLE IF NOT EXISTS downloaded_days (
                symbol TEXT NOT NULL,
                day    TEXT NOT NULL,   -- YYYY-MM-DD
                rows   INTEGER NOT NULL,
                PRIMARY KEY (symbol, day)
            ) WITHOUT ROWID;
            """
        )

    def upsert_day(self, symbol, day, rows):
        """Store one day of 1m candles. rows = [(ts_ms, o, h, l, c, v), ...]"""
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO candles_1m VALUES (?,?,?,?,?,?,?)",
                [(symbol, *r) for r in rows],
            )
            self.db.execute(
                "INSERT OR REPLACE INTO downloaded_days VALUES (?,?,?)",
                (symbol, day, len(rows)),
            )

    def have_day(self, symbol, day):
        row = self.db.execute(
            "SELECT 1 FROM downloaded_days WHERE symbol=? AND day=?",
            (symbol, day),
        ).fetchone()
        return row is not None

    def candles(self, symbol, tf="1m", start_ms=None, end_ms=None):
        """Return [(ts_ms, o, h, l, c, v)] for symbol, resampled to tf."""
        if tf not in TF_MS:
            raise ValueError(f"unknown timeframe {tf!r}, want one of {list(TF_MS)}")
        where, params = "symbol=?", [symbol]
        if start_ms is not None:
            where += " AND ts_ms>=?"
            params.append(start_ms)
        if end_ms is not None:
            where += " AND ts_ms<?"
            params.append(end_ms)
        if tf == "1m":
            sql = (
                f"SELECT ts_ms, open, high, low, close, volume FROM candles_1m"
                f" WHERE {where} ORDER BY ts_ms"
            )
        else:
            bucket = TF_MS[tf]
            # open/close via min/max timestamp inside each bucket
            sql = f"""
                SELECT b.bucket, o.open, b.high, b.low, c.close, b.volume
                FROM (
                    SELECT (ts_ms/{bucket})*{bucket} AS bucket,
                           MIN(ts_ms) AS first_ts, MAX(ts_ms) AS last_ts,
                           MAX(high) AS high, MIN(low) AS low,
                           SUM(volume) AS volume
                    FROM candles_1m WHERE {where} GROUP BY bucket
                ) b
                JOIN candles_1m o ON o.symbol=? AND o.ts_ms=b.first_ts
                JOIN candles_1m c ON c.symbol=? AND c.ts_ms=b.last_ts
                ORDER BY b.bucket
            """
            params += [symbol, symbol]
        return self.db.execute(sql, params).fetchall()

    def coverage(self, symbol):
        """(first_day, last_day, day_count, candle_count) or None."""
        row = self.db.execute(
            "SELECT MIN(day), MAX(day), COUNT(*), COALESCE(SUM(rows),0)"
            " FROM downloaded_days WHERE symbol=?",
            (symbol,),
        ).fetchone()
        return row if row and row[0] else None
