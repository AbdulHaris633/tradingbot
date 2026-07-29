"""Download historical 1-minute candles for gold & silver from Dukascopy.

Dukascopy publishes free historical data as one LZMA-compressed file per
instrument per UTC day:
    https://datafeed.dukascopy.com/datafeed/{SYMBOL}/{YYYY}/{MM}/{DD}/BID_candles_min_1.bi5
where MM is ZERO-based (00 = January). Each file holds 1440 rows of
24 bytes, big-endian: seconds-offset, open, close, low, high (ints,
price * 1000 for metals) and volume (float32).

Run:  python download_history.py --start 2016-01-01
Progress is saved per day, so it is safe to stop and re-run; already
downloaded days are skipped.
"""
import argparse
import concurrent.futures
import datetime as dt
import logging
import lzma
import struct
import sys
import time

import requests

from bot.candles import CandleStore

log = logging.getLogger("download")

BASE = "https://datafeed.dukascopy.com/datafeed"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
}
PRICE_SCALE = {"XAUUSD": 1000, "XAGUSD": 1000}
ROW = struct.Struct(">5if")  # secs, open, close, low, high, volume
WORKERS = 6
RETRIES = 4


def day_url(symbol, day):
    return (
        f"{BASE}/{symbol}/{day.year}/{day.month - 1:02d}/{day.day:02d}"
        "/BID_candles_min_1.bi5"
    )


def fetch_day(session, symbol, day):
    """Return decoded rows [(ts_ms, o, h, l, c, v)] for one UTC day.

    Empty file / 404 means market closed (weekend, holiday) -> [].
    """
    url = day_url(symbol, day)
    for attempt in range(RETRIES):
        try:
            resp = session.get(url, headers=HEADERS, timeout=30)
            if resp.status_code == 404:
                return []
            resp.raise_for_status()
            raw = resp.content
            break
        except requests.RequestException as exc:
            if attempt == RETRIES - 1:
                raise
            wait = 2 ** attempt
            log.warning("%s %s: %s - retrying in %ss", symbol, day, exc, wait)
            time.sleep(wait)
    if not raw:
        return []
    data = lzma.decompress(raw)
    scale = PRICE_SCALE[symbol]
    day_ms = int(
        dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp()
        * 1000
    )
    rows = []
    for i in range(len(data) // ROW.size):
        secs, o, c, l, h, v = ROW.unpack_from(data, i * ROW.size)
        # Skip padding: closed-market minutes come zero-filled or as flat
        # zero-volume candles repeating the last price.
        if o == 0 or (v == 0 and o == h == l == c):
            continue
        rows.append(
            (day_ms + secs * 1000, o / scale, h / scale, l / scale, c / scale, v)
        )
    return rows


def download(symbols, start, end):
    store = CandleStore()
    todo = [
        (sym, start + dt.timedelta(days=i))
        for sym in symbols
        for i in range((end - start).days + 1)
    ]
    todo = [(s, d) for s, d in todo if not store.have_day(s, d.isoformat())]
    if not todo:
        log.info("Nothing to do - all days already downloaded.")
        return
    log.info("Downloading %d symbol-days with %d workers...", len(todo), WORKERS)

    session = requests.Session()
    done = failed = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        futures = {
            pool.submit(fetch_day, session, sym, day): (sym, day)
            for sym, day in todo
        }
        for fut in concurrent.futures.as_completed(futures):
            sym, day = futures[fut]
            try:
                rows = fut.result()
            except Exception as exc:
                failed += 1
                log.error("%s %s failed for good: %s", sym, day, exc)
                continue
            # SQLite writes happen only on this thread.
            store.upsert_day(sym, day.isoformat(), rows)
            done += 1
            if done % 200 == 0:
                rate = done / (time.time() - t0)
                eta_min = (len(todo) - done) / rate / 60
                log.info(
                    "%d/%d days done (%.0f/min, ~%.0f min left)",
                    done, len(todo), rate * 60, eta_min,
                )

    for sym in symbols:
        cov = store.coverage(sym)
        if cov:
            log.info("%s: %s -> %s, %d trading days, %d candles",
                     sym, cov[0], cov[1], cov[2], cov[3])
    if failed:
        log.warning("%d days failed - re-run to retry just those.", failed)
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start", default="2016-01-01", type=dt.date.fromisoformat)
    ap.add_argument(
        "--end",
        type=dt.date.fromisoformat,
        default=dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1),
        help="last UTC day to fetch (default: yesterday)",
    )
    ap.add_argument("--symbols", nargs="+", default=["XAUUSD", "XAGUSD"])
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    download(args.symbols, args.start, args.end)


if __name__ == "__main__":
    main()
