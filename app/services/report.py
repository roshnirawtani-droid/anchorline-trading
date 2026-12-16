"""Daily pre-market email report for Karthik."""
from __future__ import annotations

import html
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app import config
from app.db import utcnow
from app.models import AIAnalysis, AuditLog, EmailLog, JobRun, NewsArticle, RuleChangeLog, Trade, TradeSignal
from app.rules import get_rules
from app.services.email_io import send_email
from app.services.market_calendar import NY, to_ny
from app.services.portfolio import daily_costs, overview

IST = ZoneInfo("Asia/Kolkata")


def _window_start(db: Session, now: datetime) -> datetime:
    last = (
        db.query(EmailLog)
        .filter(EmailLog.direction == "out", EmailLog.kind == "daily_report", EmailLog.status == "sent")
        .order_by(EmailLog.created_at.desc())
        .first()
    )
    if last and now - last.created_at < timedelta(days=4):
        return last.created_at
    return now - timedelta(hours=24)


def _evidence(trade: Trade) -> tuple[str, str]:
    sig = trade.signal
    if not sig:
        return "(no linked news: reconciled position)", ""
    a = sig.article
    news = f"\"{a.headline[:180]}\" - {a.source_name}, published {to_ny(a.published_at)}\n     Link: {a.url}"
    return news, sig.analysis.reasoning


def build_report(db: Session, client=None, now: datetime | None = None) -> tuple[str, str, str]:
    now = now or utcnow()
    since = _window_start(db, now)
    ov = overview(db)
    rules = get_rules(db)
    ny_now = now.replace(tzinfo=timezone.utc).astimezone(NY)
    ist_now = now.replace(tzinfo=timezone.utc).astimezone(IST)

    prices: dict[str, float] = {}
    if client is not None:
        try:
            prices = {p["symbol"]: float(p["current_price"]) for p in client.list_positions()}
        except Exception:  # noqa: BLE001
            prices = {}

    bought = db.query(Trade).filter(Trade.entry_at.isnot(None), Trade.entry_at >= since).order_by(Trade.entry_at).all()
    sold = db.query(Trade).filter(Trade.status == "closed", Trade.exit_at >= since).order_by(Trade.exit_at).all()
    still_open = [t for t in db.query(Trade).filter(Trade.status.in_(["open", "closing"])).all() if t not in bought]
    rule_changes = db.query(RuleChangeLog).filter(RuleChangeLog.created_at >= since).order_by(RuleChangeLog.created_at).all()

    L: list[str] = []
    L.append(f"ANCHORLINE AI PILOT - DAILY REPORT for {ny_now:%A %d %b %Y}")
    L.append(f"Sent {ist_now:%H:%M} IST / {ny_now:%H:%M} ET, before the US market opens. Covers activity since {to_ny(since)}.")
    L.append("")
    L.append(f"Portfolio value: ${ov['equity']:,.2f} ({ov['return_pct']:+.2f}% vs the ${ov['starting_capital']:,.0f} start)")
    L.append(f"Cash: ${ov['cash']:,.2f} | Open positions: {ov['open_positions']} | Unrealised P&L: ${ov['unrealized_pnl']:+,.2f}")
    win = f"{ov['win_rate']:.0f}%" if ov["win_rate"] is not None else "n/a"
    L.append(f"Completed trades: {ov['completed_trades']} of the 20 needed | Realised P&L: ${ov['realized_pnl']:+,.2f} | Win rate: {win}")

    L.append("")
    L.append("BOUGHT")
    if bought:
        for i, t in enumerate(bought, 1):
            news, why = _evidence(t)
            value = (t.entry_price or 0) * (t.initial_qty or 0)
            L.append(f"{i}. {t.ticker}: {t.initial_qty} shares at ${t.entry_price:,.2f} on {to_ny(t.entry_at)} (${value:,.0f})")
            L.append(f"   Why: {why}")
            L.append(f"   News: {news}")
            L.append(f"   Must be sold by: {to_ny(t.deadline_at)}")
    else:
        L.append("Nothing bought.")

    L.append("")
    L.append("SOLD")
    if sold:
        for i, t in enumerate(sold, 1):
            news, _ = _evidence(t)
            px = f"${t.exit_price:,.2f}" if t.exit_price else "n/a"
            ret = f"{t.return_pct:+.2f}%" if t.return_pct is not None else "n/a"
            L.append(f"{i}. {t.ticker}: sold at {px} on {to_ny(t.exit_at)}; P&L ${t.realized_pnl:+,.2f} ({ret})")
            L.append(f"   Exit reason: {t.exit_reason}")
            L.append(f"   Originally bought on: {news}")
    else:
        L.append("Nothing sold.")

    if not bought and not sold:
        L.append("")
        L.append("NO TRADES SINCE THE LAST REPORT. Why:")
        L += ["   " + line for line in _no_trade_reasons(db, since, now)]

    L.append("")
    L.append("EARLIER TRADES STILL OPEN")
    if still_open:
        for t in still_open:
            cur = prices.get(t.ticker)
            move = f", now ${cur:,.2f} ({(cur - t.entry_price) / t.entry_price * 100:+.2f}%)" if cur and t.entry_price else ""
            L.append(f"- {t.ticker}: {t.qty} shares bought at ${t.entry_price or 0:,.2f} on {to_ny(t.entry_at)}{move}; sell by {to_ny(t.deadline_at)}")
    else:
        L.append("None.")

    due_today = [t for t in db.query(Trade).filter(Trade.status.in_(["open", "closing"])).all()
                 if t.deadline_at and t.deadline_at.replace(tzinfo=timezone.utc).astimezone(NY).date() == ny_now.date()]
    L.append("")
    L.append("TODAY")
    L.append("Positions that must be sold today: " + (", ".join(t.ticker for t in due_today) if due_today else "none"))
    status = "PAUSED" if rules["trading_paused"] else ("buying paused" if rules["buying_paused"] else "active")
    L.append(f"Trading status: {status}. Limits: max {rules['max_position_pct']}% per stock, keep {rules['min_cash_reserve_pct']}% cash, "
             f"stop-loss {rules['stop_loss_pct']}%, take-profit {rules['take_profit_pct']}%, sell within {rules['max_holding_days']} trading days.")

    L.append("")
    L.append("RULE CHANGES")
    if rule_changes:
        for c in rule_changes:
            L.append(f"- {c.key}: {c.old_value.get('v')} -> {c.new_value.get('v')} (by {c.changed_by}, {to_ny(c.created_at)})")
    else:
        L.append("None.")

    L.append("")
    L.append("SYSTEM")
    costs = daily_costs(db, days=3)
    if costs:
        c = costs[0]
        L.append(f"Running cost on {c['day']}: ${c['total']:.2f} (AI ${c.get('llm', 0):.2f} over {c.get('llm_calls', 0)} calls, hosting ${c.get('hosting', 0):.2f})")
    issues = _issues(db, since)
    L.append("Issues: " + ("; ".join(issues) if issues else "none"))
    L.append(f"Dashboard: {config.settings.public_base_url}")
    L.append("")
    L.append("Paper trading only. No real money. This is a learning exercise, not investment advice.")

    text = "\n".join(L)
    n_b, n_s = len(bought), len(sold)
    activity = f"{n_b} buy{'s' if n_b != 1 else ''}, {n_s} sell{'s' if n_s != 1 else ''}" if (n_b or n_s) else "no trades"
    subject = f"Anchorline AI Pilot daily report {ny_now:%a %d %b}: {activity} | ${ov['equity']:,.0f} ({ov['return_pct']:+.2f}%)"
    return subject, text, _to_html(text)


def _no_trade_reasons(db: Session, since: datetime, now: datetime) -> list[str]:
    n_art = db.query(NewsArticle).filter(NewsArticle.fetched_at >= since).count()
    n_an = db.query(AIAnalysis).filter(AIAnalysis.created_at >= since).count()
    sigs = db.query(TradeSignal).filter(TradeSignal.created_at >= since, TradeSignal.side == "buy").all()
    out = [f"{n_art} news items collected, {n_an} analysed in depth, {len(sigs)} buy proposals made."]
    if not sigs:
        out.append("No news item was a specific, fresh, positive catalyst strong enough to propose a trade.")
        return out
    counter: Counter = Counter()
    for s in sigs:
        for part in (s.rejection_reasons or "").split("; "):
            name = part.split(":")[0].strip()
            if name:
                counter[name] += 1
    if counter:
        out.append("Proposals were stopped by the risk rules: " + ", ".join(f"{k} ({v})" for k, v in counter.most_common(5)) + ".")
    pending = [s for s in sigs if s.status in {"proposed", "deferred"}]
    if pending:
        out.append(f"{len(pending)} proposals are waiting for the market to open and will be checked again then.")
    return out


def _issues(db: Session, since: datetime) -> list[str]:
    issues = []
    for j in db.query(JobRun).filter(JobRun.last_status == "error").all():
        issues.append(f"job {j.job_name} last failed: {j.last_message[:120]}")
    errs = db.query(AuditLog).filter(AuditLog.created_at >= since, AuditLog.level == "error").count()
    warns = db.query(AuditLog).filter(AuditLog.created_at >= since, AuditLog.level == "warning").count()
    if errs:
        issues.append(f"{errs} errors logged")
    if warns:
        issues.append(f"{warns} warnings logged (see dashboard audit log)")
    return issues


def _to_html(text: str) -> str:
    esc = html.escape(text)
    esc = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', esc)
    return f'<div style="font-family:Consolas,Menlo,monospace;font-size:13px;white-space:pre-wrap;line-height:1.45">{esc}</div>'


def send_daily_report(db: Session, client=None) -> EmailLog:
    subject, text, body_html = build_report(db, client)
    return send_email(db, config.settings.report_recipients, subject, text, body_html, kind="daily_report")
