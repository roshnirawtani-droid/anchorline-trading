"""Source trust learning.

After each closed trade the source that triggered it is scored. Trust is a smoothed win rate,
nudged by average return, starting at a neutral prior. A source that keeps leading the system
wrong drifts below `min_source_trust` and its news stops producing trades.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.audit import audit
from app.db import utcnow
from app.models import SourcePerformance, Trade

PRIOR_WINS = 3.0
PRIOR_TRADES = 6.0  # i.e. a neutral 0.5 prior worth six trades


def compute_trust(wins: int, trades: int, total_return_pct: float) -> float:
    base = (wins + PRIOR_WINS) / (trades + PRIOR_TRADES)
    avg_ret = total_return_pct / trades if trades else 0.0
    adj = max(-0.1, min(0.1, avg_ret / 50.0))  # +-0.1 for a +-5% average return
    return round(max(0.0, min(1.0, base + adj)), 4)


def get_trust(db: Session, source_key: str) -> float:
    row = db.get(SourcePerformance, source_key)
    return row.trust if row else compute_trust(0, 0, 0.0)


def learn_from_trade(db: Session, trade: Trade) -> None:
    if trade.learned or trade.status != "closed" or trade.return_pct is None or not trade.source_key:
        return
    row = db.get(SourcePerformance, trade.source_key)
    if row is None:
        row = SourcePerformance(source_key=trade.source_key, trades=0, wins=0, losses=0, total_return_pct=0.0, trust=0.5)
        db.add(row)
    old = row.trust
    row.trades += 1
    if trade.return_pct > 0:
        row.wins += 1
    else:
        row.losses += 1
    row.total_return_pct += trade.return_pct
    row.trust = compute_trust(row.wins, row.trades, row.total_return_pct)
    row.updated_at = utcnow()
    trade.learned = True
    audit(
        db, "system", "source_trust_updated", "source", trade.source_key,
        {"trade_id": trade.id, "return_pct": round(trade.return_pct, 3), "old_trust": old, "new_trust": row.trust},
    )
