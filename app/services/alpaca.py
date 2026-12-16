"""Thin Alpaca REST client (paper trading + market data + news).

Refuses to start against anything except the paper-trading endpoint.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import httpx

from app import config


class AlpacaError(Exception):
    def __init__(self, message: str, status: int | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


class AlpacaTimeout(AlpacaError):
    """The request may or may not have reached Alpaca. Never assume it failed."""


def parse_ts(value: str | None) -> datetime | None:
    """Parse an RFC3339 timestamp into naive UTC."""
    if not value:
        return None
    v = value.replace("Z", "+00:00")
    # Alpaca sends nanoseconds; Python handles at most microseconds.
    if "." in v:
        head, rest = v.split(".", 1)
        frac = "".join(ch for ch in rest if ch.isdigit())
        tz = rest[len(frac):]
        v = f"{head}.{frac[:6]}{tz}"
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


class AlpacaClient:
    def __init__(self, s: config.Settings | None = None, timeout: float = 15.0):
        s = s or config.settings
        if "paper-api.alpaca.markets" not in s.alpaca_base_url:
            raise RuntimeError("Refusing to run: ALPACA_BASE_URL must be the paper-trading endpoint.")
        if not s.alpaca_configured:
            raise RuntimeError("Alpaca keys are not configured")
        headers = {"APCA-API-KEY-ID": s.alpaca_api_key, "APCA-API-SECRET-KEY": s.alpaca_secret_key}
        self.trading = httpx.Client(base_url=s.alpaca_base_url, headers=headers, timeout=timeout)
        self.data = httpx.Client(base_url=s.alpaca_data_url, headers=headers, timeout=timeout)
        self.feed = s.alpaca_data_feed

    # -- plumbing ---------------------------------------------------------
    def _req(self, client: httpx.Client, method: str, path: str, **kw) -> Any:
        try:
            r = client.request(method, path, **kw)
        except httpx.TimeoutException as e:
            raise AlpacaTimeout(f"timeout on {method} {path}") from e
        except httpx.HTTPError as e:
            raise AlpacaError(f"network error on {method} {path}: {e}") from e
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = r.text
            raise AlpacaError(f"{method} {path} -> {r.status_code}: {body}", r.status_code, body)
        if r.status_code == 204 or not r.content:
            return {}
        return r.json()

    # -- account ----------------------------------------------------------
    def get_account(self) -> dict:
        return self._req(self.trading, "GET", "/v2/account")

    def get_clock(self) -> dict:
        return self._req(self.trading, "GET", "/v2/clock")

    def get_calendar(self, start: date, end: date) -> list[dict]:
        return self._req(self.trading, "GET", "/v2/calendar", params={"start": start.isoformat(), "end": end.isoformat()}) or []

    def get_asset(self, symbol: str) -> dict | None:
        return self._req(self.trading, "GET", f"/v2/assets/{symbol}")

    def list_positions(self) -> list[dict]:
        return self._req(self.trading, "GET", "/v2/positions") or []

    def list_orders(self, status: str = "open", limit: int = 200) -> list[dict]:
        return self._req(self.trading, "GET", "/v2/orders", params={"status": status, "limit": limit, "nested": "false"}) or []

    def get_order(self, order_id: str) -> dict | None:
        return self._req(self.trading, "GET", f"/v2/orders/{order_id}")

    def get_order_by_client_id(self, client_order_id: str) -> dict | None:
        return self._req(self.trading, "GET", "/v2/orders:by_client_order_id", params={"client_order_id": client_order_id})

    def submit_order(self, symbol: str, qty: int, side: str, client_order_id: str, type: str = "market", time_in_force: str = "day") -> dict:
        payload = {
            "symbol": symbol,
            "qty": str(int(qty)),
            "side": side,
            "type": type,
            "time_in_force": time_in_force,
            "client_order_id": client_order_id,
        }
        return self._req(self.trading, "POST", "/v2/orders", json=payload)

    # -- market data ------------------------------------------------------
    def snapshots(self, symbols: list[str]) -> dict[str, dict]:
        if not symbols:
            return {}
        out = self._req(self.data, "GET", "/v2/stocks/snapshots", params={"symbols": ",".join(symbols), "feed": self.feed})
        return out or {}

    def bars(self, symbol: str, start: datetime, limit: int = 1, timeframe: str = "1Min") -> list[dict]:
        params = {"timeframe": timeframe, "limit": limit, "feed": self.feed, "adjustment": "raw",
                  "start": start.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")}
        out = self._req(self.data, "GET", f"/v2/stocks/{symbol}/bars", params=params)
        return (out or {}).get("bars") or []

    def news(self, start: datetime, limit: int = 50, page_token: str | None = None) -> dict:
        params: dict[str, Any] = {
            "start": start.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
            "limit": limit,
            "sort": "desc",
            "include_content": "true",
            "exclude_contentless": "false",
        }
        if page_token:
            params["page_token"] = page_token
        return self._req(self.data, "GET", "/v1beta1/news", params=params) or {}


def snapshot_price(snap: dict | None) -> tuple[float | None, float | None]:
    """Return (last price, % move vs previous close) from an Alpaca snapshot."""
    if not snap:
        return None, None
    price = None
    for key in ("latestTrade", "minuteBar", "dailyBar"):
        node = snap.get(key) or {}
        price = node.get("p") or node.get("c")
        if price:
            break
    prev = (snap.get("prevDailyBar") or {}).get("c")
    move = None
    if price and prev:
        move = (float(price) - float(prev)) / float(prev) * 100.0
    return (float(price) if price else None), move
