import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.update({
    "ANCHORLINE_SKIP_DOTENV": "1",  # tests never read the real .env
    "DATABASE_URL": "sqlite://",
    "SCHEDULER_ENABLED": "false",
    "LLM_PROVIDER": "none",
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
    "GEMINI_API_KEY": "",
    "RESEND_API_KEY": "",
    "EMAIL_PROVIDER": "smtp",
    "CRON_SECRET": "",
    "KARTHIK_PASSWORD": "k-pass",
    "ANAND_PASSWORD": "a-pass",
    "FAMILY_PASSWORD": "f-pass",
    "AUTHORIZED_INSTRUCTION_SENDERS": "squad_1@pg27.mesaschool.co",
    "EMAIL_ADDRESS": "",
    "EMAIL_PASSWORD": "",
})

from app import config, db as dbmod  # noqa: E402

config.reload_settings()


@pytest.fixture()
def db():
    dbmod.configure_engine("sqlite://")
    dbmod.Base.metadata.drop_all(dbmod.engine)
    dbmod.init_db()
    session = dbmod.SessionLocal()
    from app.seed import seed

    seed(session)
    session.commit()
    yield session
    session.close()


class FakeAlpaca:
    """In-memory stand-in for the Alpaca paper API. Market orders fill instantly at the set price."""

    def __init__(self, equity=100000.0, cash=100000.0, prices=None, is_open=True):
        self.cash = cash
        self.start_equity = equity
        self.prices = prices or {}
        self.is_open = is_open
        self.orders: dict[str, dict] = {}
        self.positions: dict[str, dict] = {}
        self.submit_calls = 0
        self.timeout_next_submit = False
        self.fill_orders = True

    def equity(self):
        return self.cash + sum(p["qty"] * self.prices[s] for s, p in self.positions.items())

    def get_account(self):
        eq = self.equity()
        return {"equity": str(eq), "cash": str(self.cash), "last_equity": str(self.start_equity), "buying_power": str(self.cash * 2), "long_market_value": str(eq - self.cash)}

    def get_clock(self):
        return {"is_open": self.is_open}

    def get_calendar(self, start, end):
        out, d = [], start
        while d <= end:
            if d.weekday() < 5 and d != date(2026, 12, 25):
                out.append({"date": d.isoformat(), "open": "09:30", "close": "16:00"})
            d += timedelta(days=1)
        return out

    def get_asset(self, symbol):
        return {"symbol": symbol, "tradable": True, "status": "active", "class": "us_equity"}

    def list_positions(self):
        out = []
        for s, p in self.positions.items():
            px = self.prices[s]
            out.append({"symbol": s, "qty": str(p["qty"]), "current_price": str(px), "market_value": str(px * p["qty"]),
                        "unrealized_pl": str((px - p["avg"]) * p["qty"])})
        return out

    def list_orders(self, status="open", limit=200):
        return [o for o in self.orders.values() if o["status"] not in {"filled", "canceled", "rejected"}]

    def get_order(self, oid):
        return next((o for o in self.orders.values() if o["id"] == oid), None)

    def get_order_by_client_id(self, cid):
        return self.orders.get(cid)

    def submit_order(self, symbol, qty, side, client_order_id, type="market", time_in_force="day"):
        from app.services.alpaca import AlpacaError, AlpacaTimeout

        self.submit_calls += 1
        if client_order_id in self.orders:
            raise AlpacaError("dup", 422, {"message": "client_order_id must be unique"})
        px = self.prices[symbol]
        order = {"id": f"oid-{len(self.orders) + 1}", "client_order_id": client_order_id, "symbol": symbol, "qty": str(qty),
                 "side": side, "status": "accepted", "filled_qty": "0", "filled_avg_price": None, "filled_at": None}
        self.orders[client_order_id] = order
        if self.fill_orders:
            order.update(status="filled", filled_qty=str(qty), filled_avg_price=str(px), filled_at=datetime.now(timezone.utc).isoformat())
            if side == "buy":
                self.cash -= px * qty
                p = self.positions.setdefault(symbol, {"qty": 0, "avg": px})
                p["qty"] += qty
            else:
                self.cash += px * qty
                self.positions[symbol]["qty"] -= qty
                if self.positions[symbol]["qty"] <= 0:
                    del self.positions[symbol]
        if self.timeout_next_submit:
            self.timeout_next_submit = False
            raise AlpacaTimeout("simulated timeout after the broker accepted the order")
        return dict(order)

    def snapshots(self, symbols):
        return {s: {"latestTrade": {"p": self.prices[s]}, "prevDailyBar": {"c": self.prices[s] / 1.01}} for s in symbols if s in self.prices}

    def news(self, start, limit=50, page_token=None):
        return {"news": [], "next_page_token": None}


@pytest.fixture()
def fake():
    return FakeAlpaca(prices={"AAPL": 200.0, "MSFT": 400.0, "NVDA": 100.0})
