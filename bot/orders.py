"""Trade execution: market orders with stop-loss / take-profit attached.

Volume rules (cTrader):
  - `volume` is sent in 1/100 of units. For metals, units = ounces.
  - 1 standard lot XAUUSD = 100 oz  -> volume 10_000
  - 1 standard lot XAGUSD = 5000 oz -> volume 500_000
  We always derive this from the symbol's own lotSize/minVolume/stepVolume
  instead of hard-coding.

SL/TP are sent as *relative* distances (relativeStopLoss/TakeProfit) in
1/100000 of price, which avoids race conditions with the fill price.
"""
import logging

from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAClosePositionReq,
    ProtoOAAmendPositionSLTPReq,
    ProtoOAExecutionEvent,
    ProtoOANewOrderReq,
    ProtoOAReconcileReq,
    ProtoOAReconcileRes,
)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
    ProtoOAExecutionType,
    ProtoOAOrderType,
    ProtoOATradeSide,
)

log = logging.getLogger("bot.orders")

REL_SCALE = 100_000  # relative SL/TP are in 1/100000 of price


class OrderManager:
    def __init__(self, client, symbol_book):
        self.client = client
        self.symbols = symbol_book
        self.open_positions = {}  # positionId -> ProtoOAPosition
        self._fill_callbacks = []
        client.on_message(self._handle)

    def on_fill(self, cb):
        self._fill_callbacks.append(cb)

    # -- queries ------------------------------------------------------------

    def reconcile(self):
        """Ask the server for currently open positions/orders."""
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = self.client.account_id
        self.client.send(req)

    # -- actions ------------------------------------------------------------

    def market_order(self, symbol_name, side, volume_units,
                     sl_distance, tp_distance, label="metals-bot"):
        """Place a market order.

        symbol_name: "XAUUSD" | "XAGUSD"
        side: "BUY" | "SELL"
        volume_units: size in units (ounces), e.g. 10 = 10 oz gold
        sl_distance / tp_distance: price distance, e.g. 5.0 = $5 away
        """
        light = self.symbols.by_name[symbol_name.upper()]
        spec = self.symbols.details[light.symbolId]

        volume = int(round(volume_units * 100))
        # snap to the symbol's step and clamp to min/max
        step = spec.stepVolume or 1
        volume = max(spec.minVolume, (volume // step) * step)
        volume = min(volume, spec.maxVolume)

        req = ProtoOANewOrderReq()
        req.ctidTraderAccountId = self.client.account_id
        req.symbolId = light.symbolId
        req.orderType = ProtoOAOrderType.MARKET
        req.tradeSide = (
            ProtoOATradeSide.BUY if side.upper() == "BUY" else ProtoOATradeSide.SELL
        )
        req.volume = volume
        req.relativeStopLoss = int(round(sl_distance * REL_SCALE))
        req.relativeTakeProfit = int(round(tp_distance * REL_SCALE))
        req.label = label
        req.comment = f"{side} {symbol_name} auto"

        log.info(
            "ORDER -> %s %s volume=%s (units=%.2f) SL=%.2f TP=%.2f",
            side, symbol_name, volume, volume / 100, sl_distance, tp_distance,
        )
        self.client.send(req)

    def close_position(self, position_id, volume):
        req = ProtoOAClosePositionReq()
        req.ctidTraderAccountId = self.client.account_id
        req.positionId = position_id
        req.volume = volume
        self.client.send(req)

    def close_all(self):
        """Emergency: flatten everything."""
        log.warning("EMERGENCY CLOSE-ALL (%d positions)", len(self.open_positions))
        for pid, pos in list(self.open_positions.items()):
            self.close_position(pid, pos.tradeData.volume)

    def amend_sltp(self, position_id, stop_loss=None, take_profit=None):
        req = ProtoOAAmendPositionSLTPReq()
        req.ctidTraderAccountId = self.client.account_id
        req.positionId = position_id
        if stop_loss is not None:
            req.stopLoss = stop_loss
        if take_profit is not None:
            req.takeProfit = take_profit
        self.client.send(req)

    # -- internals ----------------------------------------------------------

    def _handle(self, _ptype, msg):
        if isinstance(msg, ProtoOAReconcileRes):
            self.open_positions = {p.positionId: p for p in msg.position}
            log.info("Reconciled: %d open position(s)", len(self.open_positions))

        elif isinstance(msg, ProtoOAExecutionEvent):
            et = msg.executionType
            name = ProtoOAExecutionType.Name(et)
            if et == ProtoOAExecutionType.ORDER_FILLED:
                pos = msg.position
                if pos.positionId:
                    # position opened or fully/partially closed
                    if pos.tradeData.volume > 0:
                        self.open_positions[pos.positionId] = pos
                    else:
                        self.open_positions.pop(pos.positionId, None)
                deal = msg.deal
                px = deal.executionPrice if deal else 0
                log.info("FILL: position=%s price=%s", pos.positionId, px)
                for cb in self._fill_callbacks:
                    cb(msg)
            elif et in (
                ProtoOAExecutionType.ORDER_REJECTED,
                ProtoOAExecutionType.ORDER_CANCELLED,
                ProtoOAExecutionType.ORDER_EXPIRED,
            ):
                log.warning("Order %s (errorCode=%s)", name, msg.errorCode)
            else:
                log.debug("Execution event: %s", name)
