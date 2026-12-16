"""Deterministic risk engine. Pure functions: no AI, no network, no database.

Every proposal is run through every check, and every check's result is stored with the
signal, so Karthik can see exactly why something was approved or rejected.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

from app.rules import TICKER_RE

# Failures caused by the current state of the portfolio rather than by the proposal itself.
# A signal that fails only these may be re-evaluated later while its news is still fresh.
RETRYABLE = {
    "market_open", "trading_not_paused", "buying_not_paused", "max_open_positions",
    "max_new_trades_per_day", "daily_loss_breaker", "cash_available", "time_before_deadline",
    "medium_confidence_verification",  # the market may confirm the news later while it is still fresh
}

# Extra evidence a medium-confidence proposal needs before it may trade.
MEDIUM_MIN_TRUST = 0.5        # source trust at least neutral
MEDIUM_MAX_NEWS_AGE_H = 6.0   # news still very fresh
MEDIUM_MIN_MOVE_PCT = 0.0     # price is not falling today, so the market is not contradicting the news

SLIPPAGE_BUFFER = 1.02  # assume a market order may fill up to 2% above the last price


@dataclass
class RiskContext:
    rules: dict
    now: datetime
    ticker: str
    confidence: float
    source_trust: float
    sector: str
    has_evidence: bool
    news_published_at: datetime
    price: float | None
    move_pct: float | None
    asset_tradable: bool
    market_open: bool
    equity: float
    cash: float
    last_equity: float
    positions_value: dict[str, float] = field(default_factory=dict)  # ticker -> market value held
    pending_buy_notional: float = 0.0  # cash committed to unfilled buy orders
    pending_tickers: set[str] = field(default_factory=set)
    open_positions_count: int = 0
    trades_opened_today: int = 0
    deadline_if_opened: datetime | None = None


@dataclass
class RiskDecision:
    approved: bool
    qty: int
    notional: float
    checks: list[dict]
    retryable: bool

    @property
    def failed(self) -> list[dict]:
        return [c for c in self.checks if not c["passed"]]

    @property
    def reasons(self) -> str:
        return "; ".join(f"{c['name']}: {c['detail']}" for c in self.failed)


def evaluate_buy(ctx: RiskContext) -> RiskDecision:
    r = ctx.rules
    checks: list[dict] = []

    def check(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    check("evidence", ctx.has_evidence, "linked to a stored article with URL, timestamp and written reasoning" if ctx.has_evidence else "missing news evidence or reasoning")
    check("trading_not_paused", not r["trading_paused"], "trading is paused by rule" if r["trading_paused"] else "ok")
    check("buying_not_paused", not r["buying_paused"], "buying is paused by rule" if r["buying_paused"] else "ok")
    check("market_open", ctx.market_open, "market is open" if ctx.market_open else "market is closed")
    valid_sym = bool(TICKER_RE.match(ctx.ticker or "")) and ctx.asset_tradable
    check("tradable_asset", valid_sym, "active, tradable US equity" if valid_sym else f"{ctx.ticker} is not tradable on Alpaca")

    allowed, blocked = r["allowed_tickers"], r["blocked_tickers"]
    ok = ctx.ticker not in blocked and (not allowed or ctx.ticker in allowed)
    check("ticker_permitted", ok, "ok" if ok else (f"{ctx.ticker} is blocked" if ctx.ticker in blocked else f"{ctx.ticker} not in allowed list {allowed}"))

    a_sec, b_sec = r["allowed_sectors"], r["blocked_sectors"]
    if a_sec:
        ok = ctx.sector in a_sec
        detail = "ok" if ok else f"sector '{ctx.sector}' not in allowed sectors {a_sec}"
    else:
        ok = ctx.sector not in b_sec
        detail = "ok" if ok else f"sector '{ctx.sector}' is blocked"
    check("sector_permitted", ok, detail)

    # Confidence tiers: high = eligible; medium = eligible only after extra verification; low = no trade.
    high = max(r.get("high_confidence", r["min_confidence"]), r["min_confidence"])
    tier = "high" if ctx.confidence >= high else ("medium" if ctx.confidence >= r["min_confidence"] else "low")
    check("min_confidence", tier != "low",
          f"AI confidence {ctx.confidence:.2f} is {tier} (low < {r['min_confidence']:.2f} = no trade; high >= {high:.2f} = eligible; in between = verify)")
    if tier == "medium":
        age = (ctx.now - ctx.news_published_at).total_seconds() / 3600
        problems = []
        if ctx.source_trust < MEDIUM_MIN_TRUST:
            problems.append(f"source trust {ctx.source_trust:.2f} < {MEDIUM_MIN_TRUST}")
        if age > MEDIUM_MAX_NEWS_AGE_H:
            problems.append(f"news {age:.1f}h old > {MEDIUM_MAX_NEWS_AGE_H:.0f}h")
        if ctx.move_pct is None:
            problems.append("no price data to confirm the news")
        elif ctx.move_pct < MEDIUM_MIN_MOVE_PCT:
            problems.append(f"price down {ctx.move_pct:+.2f}% today, market does not confirm")
        check("medium_confidence_verification", not problems,
              "verified: trusted source, fresh news, market not contradicting it" if not problems else "; ".join(problems))
    check("min_source_trust", ctx.source_trust >= r["min_source_trust"], f"source trust {ctx.source_trust:.2f} vs minimum {r['min_source_trust']:.2f}")

    age_h = (ctx.now - ctx.news_published_at).total_seconds() / 3600
    check("news_fresh", age_h <= r["max_news_age_hours"], f"news is {age_h:.1f}h old (max {r['max_news_age_hours']}h)")

    price_ok = ctx.price is not None and ctx.price >= r["min_price"]
    check("min_price", price_ok, f"price {ctx.price} vs minimum {r['min_price']}" if ctx.price else "no current price")

    if ctx.move_pct is None:
        check("not_chasing", True, "no intraday move data; not checked")
    else:
        check("not_chasing", abs(ctx.move_pct) <= r["max_chase_pct"], f"already moved {ctx.move_pct:+.2f}% today (max {r['max_chase_pct']}%)")

    dup = ctx.ticker in ctx.positions_value or ctx.ticker in ctx.pending_tickers
    check("no_existing_position", not dup, f"already hold or have an open order in {ctx.ticker}" if dup else "ok")
    check("max_open_positions", ctx.open_positions_count < r["max_open_positions"], f"{ctx.open_positions_count} open (max {r['max_open_positions']})")
    check("max_new_trades_per_day", ctx.trades_opened_today < r["max_new_trades_per_day"], f"{ctx.trades_opened_today} opened today (max {r['max_new_trades_per_day']})")

    day_change = (ctx.equity - ctx.last_equity) / ctx.last_equity * 100 if ctx.last_equity else 0.0
    check("daily_loss_breaker", day_change > -r["max_daily_loss_pct"], f"equity {day_change:+.2f}% today (breaker at -{r['max_daily_loss_pct']}%)")

    if ctx.deadline_if_opened is not None:
        mins = (ctx.deadline_if_opened - ctx.now).total_seconds() / 60
        check("time_before_deadline", mins >= 60, f"{mins:.0f} min until forced exit (need >= 60)")

    # ---- sizing (only meaningful if we have a price and equity)
    qty, notional = 0, 0.0
    if ctx.price and ctx.equity > 0:
        pos_pct = min(r["target_position_pct"], r["max_position_pct"])
        scale = max(0.5, min(1.0, 0.5 + ctx.confidence * ctx.source_trust))
        target = ctx.equity * pos_pct / 100 * scale
        cap = ctx.equity * r["max_position_pct"] / 100 * 0.98 - ctx.positions_value.get(ctx.ticker, 0.0)
        reserve = ctx.equity * r["min_cash_reserve_pct"] / 100
        spendable = ctx.cash - ctx.pending_buy_notional - reserve
        budget = min(target, cap, spendable / SLIPPAGE_BUFFER)
        qty = max(0, math.floor(budget / ctx.price))
        notional = qty * ctx.price
        check("position_cap", notional <= ctx.equity * r["max_position_pct"] / 100,
              f"order ${notional:,.0f} = {notional / ctx.equity * 100:.2f}% of equity (max {r['max_position_pct']}%)")
        check("cash_available", qty >= 1 and notional * SLIPPAGE_BUFFER <= spendable,
              f"spendable cash after {r['min_cash_reserve_pct']}% reserve and pending orders: ${spendable:,.0f}; order needs ${notional * SLIPPAGE_BUFFER:,.0f}"
              if qty >= 1 else f"not enough spendable cash (${spendable:,.0f}) for one share at ${ctx.price:,.2f}")
    else:
        check("position_cap", False, "cannot size without a price and equity")

    failed = [c for c in checks if not c["passed"]]
    approved = not failed and qty >= 1
    retryable = bool(failed) and all(c["name"] in RETRYABLE for c in failed)
    return RiskDecision(approved, qty if approved else 0, notional if approved else 0.0, checks, retryable)
