"""Order execution, order-state sync, exits and reconciliation.

Duplicate-order safety:
  * every order gets a deterministic client_order_id before it is sent;
  * on a timeout we look the order up by that id instead of resending;
  * an order whose fate is unknown blocks any new order for the same trade until it is resolved.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app import config
from app.audit import audit
from app.db import utcnow
from app.models import FINAL_ORDER_STATES, Order, Trade, TradeSignal
from app.rules import get_rules
from app.services.alpaca import AlpacaError, AlpacaTimeout, parse_ts
from app.services.learning import learn_from_trade
from app.services.market_calendar import to_ny


def _apply(order: Order, data: dict) -> None:
    order.alpaca_order_id = data.get("id") or order.alpaca_order_id
    order.status = data.get("status") or order.status
    order.filled_qty = float(data.get("filled_qty") or 0)
    price = data.get("filled_avg_price")
    order.filled_avg_price = float(price) if price else None
    order.filled_at = parse_ts(data.get("filled_at"))
    order.raw = data


def submit(db: Session, client, order: Order) -> None:
    """Send an order exactly once. Safe to call again: it does nothing unless pending_submit."""
    if order.status != "pending_submit":
        return
    order.attempts += 1
    order.submitted_at = utcnow()
    if config.settings.dry_run:
        order.status, order.last_error = "failed", "DRY_RUN: order not sent"
        audit(db, "execution", "order_dry_run", "order", order.client_order_id, {"ticker": order.ticker, "side": order.side, "qty": order.qty})
        return
    try:
        data = client.submit_order(order.ticker, order.qty, order.side, order.client_order_id)
        _apply(order, data)
        audit(db, "execution", "order_submitted", "order", order.client_order_id,
              {"ticker": order.ticker, "side": order.side, "qty": order.qty, "purpose": order.purpose, "status": order.status})
    except AlpacaTimeout as e:
        order.last_error = str(e)
        order.status = "unknown"
        try:
            existing = client.get_order_by_client_id(order.client_order_id)
        except AlpacaError:
            existing = None
        if existing:
            _apply(order, existing)
        audit(db, "execution", "order_submit_timeout", "order", order.client_order_id,
              {"resolved_status": order.status, "note": "looked up by client_order_id; not resent"}, level="warning")
    except AlpacaError as e:
        body = str(e.body or e)
        if e.status == 422 and "client_order_id" in body:
            existing = client.get_order_by_client_id(order.client_order_id)
            if existing:
                _apply(order, existing)
                return
        order.status, order.last_error = "rejected", str(e)[:1000]
        audit(db, "execution", "order_rejected", "order", order.client_order_id, {"error": str(e)[:1000]}, level="error")


def open_entry(db: Session, client, signal: TradeSignal, qty: int) -> Trade:
    trade = Trade(signal_id=signal.id, ticker=signal.ticker, source_key=signal.article.source_key, status="pending_entry", initial_qty=qty)
    db.add(trade)
    db.flush()
    order = Order(
        trade_id=trade.id,
        client_order_id=f"anc-s{signal.id}-entry",
        ticker=signal.ticker,
        side="buy",
        qty=qty,
        purpose="entry",
        reason=f"News: {signal.article.headline[:300]} | {signal.analysis.reasoning[:600]}",
    )
    db.add(order)
    db.flush()
    submit(db, client, order)
    if order.status in {"rejected", "failed"}:
        trade.status = "cancelled"
        signal.status = "rejected"
        signal.rejection_reasons = f"broker rejected order: {order.last_error}"
    else:
        signal.status = "executed"
    return trade


def _has_live_order(db: Session, trade: Trade) -> bool:
    return (
        db.query(Order.id)
        .filter(Order.trade_id == trade.id, Order.status.notin_(FINAL_ORDER_STATES))
        .first()
        is not None
    )


def request_exit(db: Session, client, trade: Trade, reason: str, qty: int | None = None, purpose: str = "exit") -> Order | None:
    if trade.qty <= 0 or _has_live_order(db, trade):
        return None
    n = db.query(Order).filter(Order.trade_id == trade.id, Order.purpose == purpose).count() + 1
    q = int(qty or trade.qty)
    order = Order(
        trade_id=trade.id,
        client_order_id=f"anc-t{trade.id}-{purpose}-{n}",
        ticker=trade.ticker,
        side="sell",
        qty=q,
        purpose=purpose,
        reason=reason,
    )
    db.add(order)
    db.flush()
    if purpose == "exit":
        trade.status = "closing"
        trade.exit_reason = reason
    submit(db, client, order)
    if order.status in {"rejected", "failed"} and purpose == "exit":
        trade.status = "open"  # retried on the next monitor pass
    return order


def account_fill(db: Session, order: Order, calendar, client=None) -> None:
    """Apply a (final or filled) order to its Trade exactly once."""
    if order.accounted:
        return
    trade = order.trade
    final = order.status in FINAL_ORDER_STATES
    filled = int(order.filled_qty or 0)
    if order.purpose == "entry":
        if not final:
            return
        if filled > 0:
            trade.qty = trade.initial_qty = filled
            trade.entry_price = order.filled_avg_price
            trade.entry_at = order.filled_at or utcnow()
            trade.status = "open"
            max_days = get_rules(db)["max_holding_days"]
            trade.deadline_at = calendar.holding_deadline(trade.entry_at, max_days)
            audit(db, "execution", "position_opened", "trade", trade.id,
                  {"ticker": trade.ticker, "qty": filled, "price": trade.entry_price, "deadline": to_ny(trade.deadline_at)})
        else:
            trade.status = "cancelled"
            if trade.signal:
                trade.signal.rejection_reasons = f"entry order {order.status} without a fill"
            audit(db, "execution", "entry_unfilled", "trade", trade.id, {"status": order.status}, level="warning")
        order.accounted = True
        return

    if not final:
        return
    if filled > 0 and trade.entry_price is not None:
        trade.realized_pnl += (float(order.filled_avg_price) - trade.entry_price) * filled
        trade.qty -= filled
    order.accounted = True
    if order.purpose == "exit":
        if trade.qty <= 0:
            trade.qty = 0
            trade.status = "closed"
            trade.exit_price = order.filled_avg_price
            trade.exit_at = order.filled_at or utcnow()
            cost = (trade.entry_price or 0) * (trade.initial_qty or 0)
            trade.return_pct = trade.realized_pnl / cost * 100 if cost else 0.0
            audit(db, "execution", "position_closed", "trade", trade.id,
                  {"ticker": trade.ticker, "exit_price": trade.exit_price, "pnl": round(trade.realized_pnl, 2),
                   "return_pct": round(trade.return_pct, 3), "reason": trade.exit_reason})
            learn_from_trade(db, trade, client)
        else:
            trade.status = "open"  # partial or failed exit; monitor will try again
    else:
        audit(db, "execution", "position_trimmed", "trade", trade.id, {"sold": filled, "remaining": trade.qty})


def sync_orders(db: Session, client, calendar) -> dict:
    updated = 0
    live = db.query(Order).filter((Order.status.notin_(FINAL_ORDER_STATES)) | (Order.accounted.is_(False))).all()
    for order in live:
        if order.status == "pending_submit":
            continue
        if order.status not in FINAL_ORDER_STATES:
            try:
                data = client.get_order(order.alpaca_order_id) if order.alpaca_order_id else client.get_order_by_client_id(order.client_order_id)
            except AlpacaError as e:
                order.last_error = str(e)[:500]
                continue
            if data is None:
                if order.status == "unknown" and order.submitted_at and utcnow() - order.submitted_at > timedelta(minutes=10):
                    order.status = "failed"
                    order.last_error = "never reached the broker (not found by client_order_id after 10 min)"
                    audit(db, "execution", "order_never_arrived", "order", order.client_order_id, {}, level="warning")
                else:
                    continue
            else:
                _apply(order, data)
            updated += 1
        account_fill(db, order, calendar, client)
    return {"orders_checked": len(live), "updated": updated}


def monitor_positions(db: Session, client, now: datetime | None = None) -> dict:
    """Enforce holding deadlines, stop-loss, take-profit, news-driven exits and the per-stock cap."""
    now = now or utcnow()
    rules = get_rules(db)
    positions = {p["symbol"]: p for p in client.list_positions()}
    equity = float(client.get_account()["equity"])
    actions = []
    for trade in db.query(Trade).filter(Trade.status == "open").all():
        pos = positions.get(trade.ticker)
        if not pos or not trade.entry_price:
            continue
        price = float(pos["current_price"])
        change = (price - trade.entry_price) / trade.entry_price * 100
        reason = None
        if trade.deadline_at and now >= trade.deadline_at:
            reason = f"Holding-period limit: must be sold by {to_ny(trade.deadline_at)} (max {rules['max_holding_days']} trading days)."
        elif trade.exit_requested_reason:
            reason = trade.exit_requested_reason
        elif change <= -rules["stop_loss_pct"]:
            reason = f"Stop-loss: down {change:.2f}% from entry ${trade.entry_price:.2f} (limit -{rules['stop_loss_pct']}%)."
        elif change >= rules["take_profit_pct"] and not rules["trading_paused"]:
            reason = f"Take-profit: up {change:.2f}% from entry ${trade.entry_price:.2f} (target +{rules['take_profit_pct']}%)."
        if reason:
            if request_exit(db, client, trade, reason):
                actions.append((trade.ticker, "exit", reason))
            continue
        cap = equity * rules["max_position_pct"] / 100
        mv = abs(float(pos["market_value"]))
        if mv > cap:
            excess = math.ceil((mv - cap * 0.97) / price)
            if 1 <= excess < trade.qty:
                msg = f"Trim: position grew to {mv / equity * 100:.2f}% of equity, above the {rules['max_position_pct']}% cap."
                if request_exit(db, client, trade, msg, qty=excess, purpose="trim"):
                    actions.append((trade.ticker, "trim", msg))
    return {"actions": actions}


def reconcile(db: Session, client) -> dict:
    """Compare local open trades with the broker's positions and log any difference."""
    positions = {p["symbol"]: p for p in client.list_positions()}
    issues = []
    local = db.query(Trade).filter(Trade.status.in_(["open", "closing"])).all()
    local_syms = {t.ticker for t in local}
    for sym, p in positions.items():
        if sym not in local_syms:
            issues.append(f"untracked broker position {sym} qty {p.get('qty')}")
            audit(db, "reconcile", "untracked_position", "position", sym, {"qty": p.get("qty")}, level="warning")
    for t in local:
        p = positions.get(t.ticker)
        if p is None:
            if _has_live_order(db, t) or (t.entry_at and utcnow() - t.entry_at < timedelta(minutes=5)):
                continue
            t.status = "closed"
            t.exit_at = utcnow()
            t.exit_reason = (t.exit_reason + " | " if t.exit_reason else "") + "Position not found at broker during reconciliation."
            issues.append(f"{t.ticker} missing at broker; trade #{t.id} marked closed")
            audit(db, "reconcile", "position_missing", "trade", t.id, {"ticker": t.ticker}, level="warning")
            continue
        broker_qty = int(float(p.get("qty", 0)))
        if broker_qty != t.qty and not _has_live_order(db, t):
            issues.append(f"{t.ticker} qty local {t.qty} vs broker {broker_qty}")
            audit(db, "reconcile", "qty_mismatch", "trade", t.id, {"local": t.qty, "broker": broker_qty}, level="warning")
            t.qty = broker_qty
    return {"issues": issues}
