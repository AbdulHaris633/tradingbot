"""Market session awareness.

Spot gold/silver trade ~24 hours Mon-Fri with a daily maintenance break
around 22:00-23:00 UTC (5pm New York) and a full weekend close from
Friday ~22:00 UTC to Sunday ~23:00 UTC. Exact times shift with US
daylight saving; the broker's ProtoOASymbol.schedule is the source of
truth, but this simple UTC approximation keeps the bot from trying to
trade into a dead market.
"""
import datetime as dt


def market_open(now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    wd, hour = now.weekday(), now.hour  # Mon=0 ... Sun=6

    if wd == 5:                      # Saturday - closed all day
        return False
    if wd == 4 and hour >= 22:       # Friday after ~22:00 UTC
        return False
    if wd == 6 and hour < 23:        # Sunday before ~23:00 UTC
        return False
    if hour == 22:                   # daily maintenance break
        return False
    return True
