"""Discover XAUUSD / XAGUSD symbol ids and their full contract specs.

We need the full ProtoOASymbol details (digits, lotSize, min/step volume)
to size positions correctly - gold on cTrader is quoted per-ounce and
volumes are sent in 1/100 units, so hard-coding anything here is how
people blow up demo accounts.
"""
import logging

from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOASymbolByIdReq,
    ProtoOASymbolByIdRes,
    ProtoOASymbolsListReq,
    ProtoOASymbolsListRes,
)

log = logging.getLogger("bot.symbols")


class SymbolBook:
    def __init__(self, client, wanted_names):
        self.client = client
        self.wanted = {name.upper() for name in wanted_names}
        self.by_name = {}   # "XAUUSD" -> ProtoOALightSymbol
        self.by_id = {}     # symbolId -> "XAUUSD"
        self.details = {}   # symbolId -> ProtoOASymbol (full spec)
        self._on_loaded_callbacks = []
        client.on_message(self._handle)

    def on_loaded(self, cb):
        self._on_loaded_callbacks.append(cb)

    def load(self):
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = self.client.account_id
        self.client.send(req)

    @property
    def loaded(self):
        return len(self.details) >= len(self.wanted)

    def spec(self, name):
        light = self.by_name[name.upper()]
        return self.details[light.symbolId]

    # -- internals ----------------------------------------------------------

    def _handle(self, _ptype, msg):
        if isinstance(msg, ProtoOASymbolsListRes):
            for sym in msg.symbol:
                if sym.symbolName.upper() in self.wanted:
                    self.by_name[sym.symbolName.upper()] = sym
                    self.by_id[sym.symbolId] = sym.symbolName.upper()
            missing = self.wanted - set(self.by_name)
            if missing:
                log.error(
                    "Symbols not found on this account: %s. "
                    "Check the exact names in the cTrader app.", missing
                )
            if self.by_name:
                req = ProtoOASymbolByIdReq()
                req.ctidTraderAccountId = self.client.account_id
                req.symbolId.extend(s.symbolId for s in self.by_name.values())
                self.client.send(req)

        elif isinstance(msg, ProtoOASymbolByIdRes):
            for full in msg.symbol:
                self.details[full.symbolId] = full
                name = self.by_id.get(full.symbolId, full.symbolId)
                log.info(
                    "%s: digits=%d lotSize=%s minVolume=%s stepVolume=%s",
                    name, full.digits, full.lotSize, full.minVolume, full.stepVolume,
                )
            if self.loaded:
                for cb in self._on_loaded_callbacks:
                    cb()
