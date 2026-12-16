"""Source trust learning.

Two parts, both our own design choices (the assignment fixes no scores):

1. A starting trust by kind of source: official SEC filings highest, company press-release wires and
   established financial publications next, news aggregators neutral, anything unknown lower.
2. After each closed trade the source is re-scored on whether its news signal was useful, not on raw
   profit. The trade's return is compared with the market (SPY) over the same holding period, so a stock
   that only rose because the whole market rose does not earn its source credit, and one that fell less
   than a falling market is not punished. The prior counts as six trades, so one result moves trust only a
   little; a source has to lead the system wrong repeatedly before it drops below `min_source_trust`.
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.orm import Session

from app.audit import audit
from app.db import utcnow
from app.models import SourcePerformance, Trade

log = logging.getLogger(__name__)

PRIOR_TRADES = 6.0
BENCHMARK = "SPY"

OFFICIAL_WIRES = ("business wire", "businesswire", "globenewswire", "pr newswire", "prnewswire", "accesswire", "newsfile")
ESTABLISHED = ("reuters", "bloomberg", "wall street journal", "wsj", "dow jones", "financial times", "associated press",
               "cnbc", "marketwatch", "barron")
AGGREGATORS = ("benzinga", "fiscal.ai", "zacks", "seeking alpha", "motley fool", "investing.com", "yahoo")


def prior_for(source_key: str) -> tuple[float, str]:
    """Starting trust for a source before it has any closed trades, with the reason."""
    key = (source_key or "").lower()
    name = key.split("/", 1)[-1]
    if key.startswith("sec/"):
        return 0.70, "official regulatory filing (SEC EDGAR)"
    if any(w in name for w in OFFICIAL_WIRES):
        return 0.60, "official company announcement (press-release wire)"
    if any(w in name for w in ESTABLISHED):
        return 0.60, "established financial publication"
    if any(w in name for w in AGGREGATORS):
        return 0.50, "news aggregator / summary service"
    return 0.45, "unverified or unknown source"


def compute_trust(useful: int, trades: int, total_excess_pct: float, prior: float = 0.5) -> float:
    base = (useful + prior * PRIOR_TRADES) / (trades + PRIOR_TRADES)
    avg = total_excess_pct / trades if trades else 0.0
    adj = max(-0.1, min(0.1, avg / 50.0))  # +-0.1 for a +-5% average return beyond the market
    return round(max(0.0, min(1.0, base + adj)), 4)


def get_trust(db: Session, source_key: str) -> float:
    row = db.get(SourcePerformance, source_key)
    return row.trust if row else prior_for(source_key)[0]


def _price_at(client, symbol: str, when: datetime) -> float | None:
    bars = client.bars(symbol, start=when, limit=1)
    return float(bars[0]["c"]) if bars else None


def market_return_pct(client, start: datetime | None, end: datetime | None) -> float | None:
    """SPY's return over the same window, or None if it cannot be fetched."""
    if client is None or start is None or end is None or not hasattr(client, "bars"):
        return None
    try:
        a, b = _price_at(client, BENCHMARK, start), _price_at(client, BENCHMARK, end)
        return (b - a) / a * 100 if a and b else None
    except Exception as e:  # noqa: BLE001 - learning must never break exits
        log.warning("benchmark lookup failed: %s", e)
        return None


def learn_from_trade(db: Session, trade: Trade, client=None) -> None:
    if trade.learned or trade.status != "closed" or trade.return_pct is None or not trade.source_key:
        return
    prior, why = prior_for(trade.source_key)
    row = db.get(SourcePerformance, trade.source_key)
    if row is None:
        row = SourcePerformance(source_key=trade.source_key, trades=0, wins=0, losses=0, total_return_pct=0.0, trust=prior)
        db.add(row)
    market = market_return_pct(client, trade.entry_at, trade.exit_at)
    excess = trade.return_pct - (market or 0.0)
    old = row.trust
    row.trades += 1
    if excess > 0:
        row.wins += 1
    else:
        row.losses += 1
    row.total_return_pct += excess
    row.trust = compute_trust(row.wins, row.trades, row.total_return_pct, prior)
    row.updated_at = utcnow()
    trade.learned = True
    audit(
        db, "system", "source_trust_updated", "source", trade.source_key,
        {"trade_id": trade.id, "return_pct": round(trade.return_pct, 3),
         "market_return_pct": None if market is None else round(market, 3), "excess_return_pct": round(excess, 3),
         "signal_useful": excess > 0, "prior": prior, "prior_reason": why, "old_trust": old, "new_trust": row.trust},
    )
