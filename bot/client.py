"""Connection + authentication layer over the official cTrader Open API SDK.

Flow: TCP connect -> ProtoOAApplicationAuthReq -> (optionally discover
accounts) -> ProtoOAAccountAuthReq -> ready. After that, other modules
(market_data, orders) send requests and receive events through this class.
"""
import logging

from ctrader_open_api import Client, EndPoints, Protobuf, TcpProtocol
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq,
    ProtoOAAccountAuthRes,
    ProtoOAApplicationAuthReq,
    ProtoOAApplicationAuthRes,
    ProtoOAErrorRes,
    ProtoOAGetAccountListByAccessTokenReq,
    ProtoOAGetAccountListByAccessTokenRes,
    ProtoOATraderReq,
    ProtoOATraderRes,
)

log = logging.getLogger("bot.client")


class CTraderClient:
    """Owns the socket, auth handshake, and event fan-out."""

    def __init__(self, settings):
        self.settings = settings
        host = (
            EndPoints.PROTOBUF_DEMO_HOST
            if settings.env == "demo"
            else EndPoints.PROTOBUF_LIVE_HOST
        )
        self.client = Client(host, EndPoints.PROTOBUF_PORT, TcpProtocol)
        self.account_id = settings.account_id
        self._message_handlers = []  # callables(payload_type, message)
        self._on_ready_callbacks = []
        self.ready = False
        self.balance = None  # account balance in deposit currency
        self.money_digits = 2

        self.client.setConnectedCallback(self._on_connected)
        self.client.setDisconnectedCallback(self._on_disconnected)
        self.client.setMessageReceivedCallback(self._on_message)

    # -- public API ---------------------------------------------------------

    def on_ready(self, cb):
        """Register a callback fired once account auth succeeds."""
        self._on_ready_callbacks.append(cb)

    def on_message(self, cb):
        """Register a raw message handler: cb(payload_type, extracted_msg)."""
        self._message_handlers.append(cb)

    def send(self, request):
        """Send a protobuf request; returns a Deferred."""
        d = self.client.send(request)
        d.addErrback(self._on_send_error)
        return d

    def start(self):
        self.client.startService()

    # -- internals ----------------------------------------------------------

    def _on_connected(self, _client):
        log.info("TCP connected (%s). Authenticating application...", self.settings.env)
        req = ProtoOAApplicationAuthReq()
        req.clientId = self.settings.client_id
        req.clientSecret = self.settings.client_secret
        self.send(req)

    def _on_disconnected(self, _client, reason):
        self.ready = False
        log.warning("Disconnected: %s (SDK will reconnect)", reason)

    def _on_send_error(self, failure):
        log.error("Request failed: %s", failure)

    def _on_message(self, _client, message):
        msg = Protobuf.extract(message)
        ptype = message.payloadType

        if isinstance(msg, ProtoOAApplicationAuthRes):
            log.info("Application authenticated.")
            if self.account_id:
                self._auth_account()
            else:
                self._discover_accounts()
        elif isinstance(msg, ProtoOAGetAccountListByAccessTokenRes):
            self._print_accounts(msg)
        elif isinstance(msg, ProtoOAAccountAuthRes):
            log.info("Account %s authenticated.", msg.ctidTraderAccountId)
            self._fetch_trader()
        elif isinstance(msg, ProtoOATraderRes):
            t = msg.trader
            self.money_digits = t.moneyDigits
            self.balance = t.balance / (10 ** t.moneyDigits)
            log.info("Account balance: %.2f", self.balance)
            if not self.ready:
                self.ready = True
                for cb in self._on_ready_callbacks:
                    cb()
        elif isinstance(msg, ProtoOAErrorRes):
            log.error("API error %s: %s", msg.errorCode, msg.description)

        for handler in self._message_handlers:
            handler(ptype, msg)

    def _discover_accounts(self):
        log.info("No CTRADER_ACCOUNT_ID set - listing accounts for this token...")
        req = ProtoOAGetAccountListByAccessTokenReq()
        req.accessToken = self.settings.access_token
        self.send(req)

    def _print_accounts(self, msg):
        print("\nAccounts available to this access token:")
        for acc in msg.ctidTraderAccount:
            kind = "LIVE" if acc.isLive else "DEMO"
            print(f"  ctidTraderAccountId={acc.ctidTraderAccountId}  ({kind})")
        print("\nPut the DEMO id in .env as CTRADER_ACCOUNT_ID and restart.\n")

    def _auth_account(self):
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = self.account_id
        req.accessToken = self.settings.access_token
        self.send(req)

    def _fetch_trader(self):
        req = ProtoOATraderReq()
        req.ctidTraderAccountId = self.account_id
        self.send(req)
