"""Central configuration, loaded from .env."""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Settings:
    client_id: str = os.getenv("CTRADER_CLIENT_ID", "")
    client_secret: str = os.getenv("CTRADER_CLIENT_SECRET", "")
    access_token: str = os.getenv("CTRADER_ACCESS_TOKEN", "")
    env: str = os.getenv("CTRADER_ENV", "demo").lower()
    account_id: int = int(os.getenv("CTRADER_ACCOUNT_ID") or 0)

    risk_per_trade_pct: float = float(os.getenv("RISK_PER_TRADE_PCT", "1.0"))
    max_daily_loss_pct: float = float(os.getenv("MAX_DAILY_LOSS_PCT", "3.0"))

    # The only instruments this bot trades.
    symbols: tuple = ("XAUUSD", "XAGUSD")

    def validate(self):
        missing = [
            name
            for name, value in [
                ("CTRADER_CLIENT_ID", self.client_id),
                ("CTRADER_CLIENT_SECRET", self.client_secret),
                ("CTRADER_ACCESS_TOKEN", self.access_token),
            ]
            if not value
        ]
        if missing:
            raise SystemExit(
                f"Missing in .env: {', '.join(missing)}.\n"
                "See README.md -> Setup for how to get them."
            )


settings = Settings()
