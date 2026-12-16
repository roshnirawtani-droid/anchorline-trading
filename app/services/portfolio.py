"""Portfolio snapshots, performance metrics, family shares and daily costs."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app import config
from app.db import utcnow
from app.models import Family, PortfolioSnapshot, SystemCost, Trade
from app.services.market_calendar import ny_today


def take_snapshot(db: Session, client) -> PortfolioSnapshot:
    acct = client.get_account()
    positions = client.list_positions()
    snap = PortfolioSnapshot(
        equity=float(acct["equity"]),
        cash=float(acct["cash"]),
        buying_power=float(acct.get("buying_power") or 0),
        long_market_value=float(acct.get("long_market_value") or 0),
        unrealized_pnl=sum(float(p.get("unrealized_pl") or 0) for p in positions),
        open_positions=len(positions),
    )
    db.add(snap)
    db.flush()
    return snap


def latest_snapshot(db: Session) -> PortfolioSnapshot | None:
    return db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.taken_at.desc()).first()


def equity_series(db: Session, limit: int = 500) -> list[dict]:
    rows = db.query(PortfolioSnapshot).order_by(PortfolioSnapshot.taken_at.desc()).limit(limit).all()
    return [{"t": r.taken_at.isoformat() + "Z", "equity": round(r.equity, 2)} for r in reversed(rows)]


def overview(db: Session) -> dict:
    start = config.settings.starting_capital
    snap = latest_snapshot(db)
    equity = snap.equity if snap else start
    closed = db.query(Trade).filter(Trade.status == "closed", Trade.return_pct.isnot(None)).all()
    wins = [t for t in closed if (t.return_pct or 0) > 0]
    realized = sum(t.realized_pnl for t in closed)
    return {
        "equity": round(equity, 2),
        "cash": round(snap.cash, 2) if snap else start,
        "buying_power": round(snap.buying_power, 2) if snap else start,
        "unrealized_pnl": round(snap.unrealized_pnl, 2) if snap else 0.0,
        "realized_pnl": round(realized, 2),
        "total_pnl": round(equity - start, 2),
        "return_pct": round((equity - start) / start * 100, 3),
        "open_positions": db.query(Trade).filter(Trade.status.in_(["open", "closing"])).count(),
        "completed_trades": len(closed),
        "target_trades": 20,
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "best_trade": max((t.return_pct for t in closed), default=None),
        "worst_trade": min((t.return_pct for t in closed), default=None),
        "as_of": snap.taken_at.isoformat() + "Z" if snap else None,
        "starting_capital": start,
    }


def family_view(db: Session, family: Family) -> dict:
    """A family's share of the pooled pilot portfolio, pro rata to its allocation."""
    share = family.allocation_pct / 100.0
    ov = overview(db)
    start = config.settings.starting_capital * share
    value = ov["equity"] * share
    series = [{"t": p["t"], "value": round(p["equity"] * share, 2)} for p in equity_series(db)]
    holdings = []
    for t in db.query(Trade).filter(Trade.status.in_(["open", "closing"])).all():
        if t.entry_price:
            holdings.append({"ticker": t.ticker, "shares_equivalent": round(t.qty * share, 4),
                             "cost_basis_share": round(t.qty * t.entry_price * share, 2)})
    return {
        "family": {"id": family.id, "name": family.name, "allocation_pct": family.allocation_pct},
        "allocated_capital": round(start, 2),
        "current_value": round(value, 2),
        "pnl": round(value - start, 2),
        "return_pct": ov["return_pct"],
        "series": series,
        "holdings": holdings,
        "completed_trades": ov["completed_trades"],
        "as_of": ov["as_of"],
    }


def record_hosting_cost(db: Session, day: date | None = None) -> None:
    day = day or ny_today()
    exists = db.query(SystemCost).filter(SystemCost.day == day, SystemCost.category == "hosting").first()
    if not exists and config.settings.hosting_cost_per_day_usd > 0:
        db.add(SystemCost(day=day, category="hosting", description="Server + database (pro-rated)", amount_usd=config.settings.hosting_cost_per_day_usd))


def daily_costs(db: Session, days: int = 14) -> list[dict]:
    since = ny_today() - timedelta(days=days)
    rows = (
        db.query(SystemCost.day, SystemCost.category, func.sum(SystemCost.amount_usd), func.count(SystemCost.id))
        .filter(SystemCost.day >= since)
        .group_by(SystemCost.day, SystemCost.category)
        .all()
    )
    out: dict[date, dict] = defaultdict(lambda: {"llm": 0.0, "hosting": 0.0, "data": 0.0, "email": 0.0, "llm_calls": 0})
    for day, cat, total, n in rows:
        out[day][cat] = out[day].get(cat, 0.0) + float(total)
        if cat == "llm":
            out[day]["llm_calls"] += n
    result = []
    for day in sorted(out, reverse=True):
        d = out[day]
        result.append({"day": day.isoformat(), **{k: round(v, 4) if isinstance(v, float) else v for k, v in d.items()},
                       "total": round(sum(v for k, v in d.items() if k != "llm_calls"), 4)})
    return result


def trades_closed_since(db: Session, since) -> list[Trade]:
    return db.query(Trade).filter(Trade.status == "closed", Trade.exit_at >= since).order_by(Trade.exit_at).all()


def trades_opened_since(db: Session, since) -> list[Trade]:
    return (
        db.query(Trade)
        .filter(Trade.entry_at.isnot(None), Trade.entry_at >= since)
        .order_by(Trade.entry_at)
        .all()
    )


def now_utc():
    return utcnow()
