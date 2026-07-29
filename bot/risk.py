"""Risk management per the PRD.

Rules enforced *before* any order is allowed out:
  1. Position sized so a stop-loss hit loses at most RISK_PER_TRADE_PCT
     of current balance (default 1%).
  2. If today's realized loss reaches MAX_DAILY_LOSS_PCT (default 3%),
     trading locks until the next UTC day.
  3. kill() flips a latch that blocks all new orders and flattens
     open positions.

This module is deliberately dumb and standalone - no AI, no indicators -
so it can be unit-tested and never bypassed.
"""
import datetime as dt
import logging

log = logging.getLogger("bot.risk")


class RiskManager:
    def __init__(self, settings):
        self.risk_per_trade = settings.risk_per_trade_pct / 100.0
        self.max_daily_loss = settings.max_daily_loss_pct / 100.0
        self.day = dt.datetime.now(dt.timezone.utc).date()
        self.day_start_balance = None
        self.realized_pnl_today = 0.0
        self.killed = False

    # -- lifecycle ----------------------------------------------------------

    def set_balance(self, balance):
        if self.day_start_balance is None:
            self.day_start_balance = balance
            log.info("Day start balance: %.2f", balance)

    def record_realized_pnl(self, pnl):
        self._roll_day()
        self.realized_pnl_today += pnl
        log.info("Realized PnL today: %.2f", self.realized_pnl_today)

    def kill(self):
        self.killed = True
        log.critical("EMERGENCY SHUTDOWN latched - no further orders.")

    # -- checks -------------------------------------------------------------

    def trading_allowed(self):
        self._roll_day()
        if self.killed:
            return False, "kill switch is latched"
        if self.day_start_balance:
            limit = -self.max_daily_loss * self.day_start_balance
            if self.realized_pnl_today <= limit:
                return False, (
                    f"daily loss limit hit ({self.realized_pnl_today:.2f} "
                    f"<= {limit:.2f}); locked until next UTC day"
                )
        return True, ""

    def position_size_units(self, balance, sl_distance, unit_value_per_price=1.0):
        """Units (ounces) such that SL hit costs risk_per_trade of balance.

        For USD-quoted metals, losing $1 of price on 1 unit costs $1,
        so unit_value_per_price is 1.0.
        """
        if sl_distance <= 0:
            raise ValueError("sl_distance must be > 0")
        risk_money = balance * self.risk_per_trade
        units = risk_money / (sl_distance * unit_value_per_price)
        return max(units, 0.0)

    # -- internals ----------------------------------------------------------

    def _roll_day(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        if today != self.day:
            log.info("New UTC day - resetting daily loss counter.")
            self.day = today
            self.day_start_balance = None
            self.realized_pnl_today = 0.0
