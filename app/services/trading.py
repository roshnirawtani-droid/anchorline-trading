"""Trading cycle: take AI proposals, run each through the risk engine, place approved orders."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.audit import audit
from app.db import utcnow
from app.models import FINAL_ORDER_STATES, Order, Trade, TradeSignal
from app.risk import RiskContext, evaluate_buy
from app.rules import get_rules
from app.services.alpaca import snapshot_price
from app.services.execution import open_entry
from app.services.market_calendar import NY


def _today_open_utc(now: datetime) -> datetime:
    ny = now.replace(tzinfo=timezone.utc).astimezone(NY)
    start = ny.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def run_trading_cycle(db: Session, client, calendar, now: datetime | None = None) -> dict:
    now = now or utcnow()
    clock = client.get_clock()
    if not clock.get("is_open"):
        return {"skipped": "market closed"}
    rules = get_rules(db)

    # 1. News-driven exits: negative news on something we hold marks it for sale.
    for sig in db.query(TradeSignal).filter(TradeSignal.status == "proposed", TradeSignal.side == "sell").all():
        trade = db.query(Trade).filter(Trade.ticker == sig.ticker, Trade.status == "open").first()
        sig.decided_at = now
        if trade:
            trade.exit_requested_reason = (
                f"Negative news: \"{sig.article.headline[:200]}\" ({sig.article.url}). AI view: {sig.analysis.reasoning[:400]}"
            )
            sig.status = "approved"
            audit(db, "risk", "exit_requested_by_news", "trade", trade.id, {"signal_id": sig.id})
        else:
            sig.status, sig.rejection_reasons = "rejected", "no open position to sell"

    # 2. Portfolio state for the risk engine.
    acct = client.get_account()
    equity, cash, last_equity = float(acct["equity"]), float(acct["cash"]), float(acct.get("last_equity") or acct["equity"])
    positions = client.list_positions()
    pos_value = {p["symbol"]: abs(float(p["market_value"])) for p in positions}
    live_entries = (
        db.query(Order).filter(Order.purpose == "entry", Order.status.notin_(FINAL_ORDER_STATES)).all()
    )
    pending_buy = 0.0
    pending_tickers = set()
    for o in live_entries:
        ref = (o.trade.signal.ref_price if o.trade and o.trade.signal else None) or 0.0
        pending_buy += (o.qty - (o.filled_qty or 0)) * ref
        pending_tickers.add(o.ticker)
    for o in client.list_orders("open"):
        pending_tickers.add(o["symbol"])
    opened_today = (
        db.query(Trade).filter(Trade.created_at >= _today_open_utc(now), Trade.status != "cancelled").count()
    )
    open_count = len(pos_value) + len(pending_tickers - set(pos_value))

    # 3. Evaluate buy proposals, best first.
    cutoff = now - timedelta(hours=rules["max_news_age_hours"])
    sigs = (
        db.query(TradeSignal)
        .filter(TradeSignal.status.in_(["proposed", "deferred"]), TradeSignal.side == "buy")
        .order_by(TradeSignal.score.desc())
        .all()
    )
    tickers = sorted({s.ticker for s in sigs})
    snaps = client.snapshots(tickers) if tickers else {}
    asset_cache: dict[str, bool] = {}
    names: dict[str, str] = {}
    try:
        deadline_if_opened = calendar.holding_deadline(now, rules["max_holding_days"])
    except ValueError:
        deadline_if_opened = None

    summary = {"approved": 0, "rejected": 0, "deferred": 0, "expired": 0}
    for sig in sigs:
        art, an = sig.article, sig.analysis
        if art.published_at < cutoff:
            sig.status, sig.decided_at = "expired", now
            sig.rejection_reasons = sig.rejection_reasons or "news became too old before the proposal could be executed"
            summary["expired"] += 1
            continue
        if sig.ticker not in asset_cache:
            asset = client.get_asset(sig.ticker)
            names[sig.ticker] = (asset or {}).get("name") or ""
            asset_cache[sig.ticker] = bool(asset and asset.get("tradable") and asset.get("status") == "active" and asset.get("class", "us_equity") == "us_equity")
        price, move = snapshot_price(snaps.get(sig.ticker))
        ctx = RiskContext(
            rules=rules, now=now, ticker=sig.ticker, confidence=sig.confidence, source_trust=sig.source_trust,
            sector=an.sector, has_evidence=bool(art.url and art.published_at and an.reasoning),
            news_published_at=art.published_at, price=price, move_pct=move, asset_tradable=asset_cache[sig.ticker],
            market_open=True, equity=equity, cash=cash, last_equity=last_equity, positions_value=pos_value,
            pending_buy_notional=pending_buy, pending_tickers=pending_tickers, open_positions_count=open_count,
            trades_opened_today=opened_today, deadline_if_opened=deadline_if_opened,
        )
        dec = evaluate_buy(ctx)
        previous = sig.status
        sig.evaluations += 1
        sig.risk_checks = dec.checks
        sig.rules_snapshot = rules
        sig.ref_price = price
        sig.decided_at = now
        if dec.approved:
            sig.status, sig.approved_qty, sig.rejection_reasons = "approved", dec.qty, ""
            audit(db, "risk", "signal_approved", "signal", sig.id, {"ticker": sig.ticker, "qty": dec.qty, "notional": round(dec.notional, 2)})
            trade = open_entry(db, client, sig, dec.qty)
            if trade is not None:
                trade.company = names.get(sig.ticker, "")[:200]
            if sig.status == "executed":
                pending_buy += dec.notional
                pending_tickers.add(sig.ticker)
                open_count += 1
                opened_today += 1
            summary["approved"] += 1
        elif dec.retryable:
            sig.status, sig.rejection_reasons = "deferred", dec.reasons
            if previous != "deferred":
                audit(db, "risk", "signal_deferred", "signal", sig.id, {"reasons": dec.reasons})
            summary["deferred"] += 1
        else:
            sig.status, sig.rejection_reasons = "rejected", dec.reasons
            audit(db, "risk", "signal_rejected", "signal", sig.id, {"ticker": sig.ticker, "reasons": dec.reasons})
            summary["rejected"] += 1
        db.flush()
    return summary


def request_close(db: Session, tickers: list[str] | None, reason: str) -> list[str]:
    """Mark open trades for sale (all, or the given tickers). The monitor executes it when the market is open."""
    q = db.query(Trade).filter(Trade.status.in_(["open", "pending_entry"]))
    if tickers:
        q = q.filter(Trade.ticker.in_(tickers))
    marked = []
    for t in q.all():
        t.exit_requested_reason = reason
        marked.append(t.ticker)
    return marked
