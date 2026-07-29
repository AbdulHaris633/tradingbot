"""Phase 1 entrypoint: connect, authenticate, stream live gold & silver.

Usage:
  python main.py                 # connect + stream live prices (no trading)
  python main.py --test-order    # ALSO place ONE tiny demo BUY on XAUUSD
                                 # (refuses to run unless CTRADER_ENV=demo)
  python main.py --trade         # run the deployed strategy (demo-only):
                                 # daily EMA trend on gold via bot/engine.py
"""
import argparse
import logging
import sys

from twisted.internet import reactor

from config import settings
from bot.client import CTraderClient
from bot.market_data import MarketData
from bot.orders import OrderManager
from bot.risk import RiskManager
from bot.session import market_open
from bot.symbols import SymbolBook

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("logs/bot.log"),
    ],
)
log = logging.getLogger("main")


def build(test_order=False, trade=False):
    settings.validate()
    client = CTraderClient(settings)
    symbols = SymbolBook(client, settings.symbols)
    md = MarketData(client, symbols)
    orders = OrderManager(client, symbols)
    risk = RiskManager(settings)

    state = {"test_order_sent": False}
    engine = None
    if trade:
        from bot.candles import CandleStore
        from bot.engine import TradingEngine
        engine = TradingEngine(settings, CandleStore(), orders, risk,
                               md, lambda: client.balance)

        def on_engine_fill(msg):
            deal = msg.deal
            if deal and deal.HasField("closePositionDetail"):
                # gross profit arrives in cents of account currency
                risk.record_realized_pnl(deal.closePositionDetail.grossProfit / 100)

        orders.on_fill(on_engine_fill)
        md.on_tick(engine.on_tick)

    def on_ready():
        risk.set_balance(client.balance)
        symbols.load()

    def on_symbols_loaded():
        orders.reconcile()
        md.subscribe()
        if engine and not state.get("engine_loop_started"):
            state["engine_loop_started"] = True
            from twisted.internet.task import LoopingCall
            LoopingCall(engine.on_timer).start(60, now=True)
            log.info("Trading engine armed: daily EMA trend on XAUUSD, "
                     "demo-only, risk rules active.")
        if not market_open():
            log.warning("Market appears CLOSED right now - prices won't tick "
                        "until it reopens (metals trade 24/5, not 24/7).")

    def on_tick(name, bid, ask, ts):
        spread = ask - bid
        log.info("%s bid=%.3f ask=%.3f spread=%.3f", name, bid, ask, spread)

        if test_order and not state["test_order_sent"] and name == "XAUUSD":
            state["test_order_sent"] = True
            place_test_order(bid)

    def place_test_order(price):
        if settings.env != "demo":
            log.error("--test-order is demo-only. Refusing on env=%s", settings.env)
            return
        allowed, why = risk.trading_allowed()
        if not allowed:
            log.error("Risk manager blocked order: %s", why)
            return
        sl_distance = round(price * 0.002, 2)   # 0.2% away
        tp_distance = round(price * 0.004, 2)   # 0.4% away
        units = risk.position_size_units(client.balance, sl_distance)
        log.info("Placing DEMO test order: %.2f oz XAUUSD, SL $%.2f, TP $%.2f",
                 units, sl_distance, tp_distance)
        orders.market_order("XAUUSD", "BUY", units, sl_distance, tp_distance,
                            label="phase1-test")

    client.on_ready(on_ready)
    symbols.on_loaded(on_symbols_loaded)
    md.on_tick(on_tick)
    return client


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-order", action="store_true",
                        help="place one tiny demo order to verify the pipeline")
    parser.add_argument("--trade", action="store_true",
                        help="run the deployed daily-trend strategy (demo-only)")
    args = parser.parse_args()

    client = build(test_order=args.test_order, trade=args.trade)
    client.start()
    reactor.run()


if __name__ == "__main__":
    main()
