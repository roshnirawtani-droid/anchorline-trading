"""Serverless scheduling. On Vercel nothing runs between requests, so an external timer
(GitHub Actions every 5 minutes, plus a daily Vercel Cron backup) calls /api/cron/tick.
Each call runs the jobs that are due right now, in one of three phases so each phase fits
inside one function invocation:

  phase=news   collect news, then AI analysis
  phase=trade  order sync; in market hours also trading cycle, position monitor, reconcile, snapshot
  phase=mail   read Karthik's inbox; send the daily report if due and not yet sent today
"""
from __future__ import annotations

from datetime import datetime, time, timezone

from app import scheduler
from app.db import session_scope, utcnow
from app.models import EmailLog
from app.services.market_calendar import NY

REPORT_WINDOW = (time(8, 35), time(9, 25))  # ET, before the 09:30 open (19:05-19:55 IST in December)


def _ny(now: datetime) -> datetime:
    return now.replace(tzinfo=timezone.utc).astimezone(NY)


def report_sent_today(now: datetime) -> bool:
    today = _ny(now).date()
    with session_scope() as db:
        rows = (
            db.query(EmailLog.created_at)
            .filter(EmailLog.direction == "out", EmailLog.kind == "daily_report", EmailLog.status == "sent")
            .order_by(EmailLog.created_at.desc())
            .limit(3)
            .all()
        )
    return any(_ny(r[0]).date() == today for r in rows)


def run_tick(phase: str, now: datetime | None = None) -> dict:
    now = now or utcnow()
    ny = _ny(now)
    weekday = ny.weekday() < 5
    market_window = weekday and time(9, 0) <= ny.time() < time(17, 0)
    ran: dict[str, object] = {}

    if phase == "news":
        ran["ingest_news"] = scheduler.job_ingest_news()
        ran["analyse_news"] = scheduler.job_analyse_news()
    elif phase == "trade":
        ran["sync_orders"] = scheduler.job_sync_orders()
        if market_window:
            ran["trading_cycle"] = scheduler.job_trading_cycle()
            ran["monitor_positions"] = scheduler.job_monitor_positions()
            ran["sync_orders_after"] = scheduler.job_sync_orders()
            ran["reconcile"] = scheduler.job_reconcile()
            ran["snapshot"] = scheduler.job_snapshot()
        elif weekday and time(8, 25) <= ny.time() < time(8, 35):
            ran["snapshot"] = scheduler.job_snapshot()  # fresh numbers for the report
    elif phase == "mail":
        ran["check_inbox"] = scheduler.job_check_inbox()
        ran["record_costs"] = scheduler.job_daily_costs()
        if weekday and REPORT_WINDOW[0] <= ny.time() <= REPORT_WINDOW[1] and not report_sent_today(now):
            ran["daily_report"] = scheduler.job_daily_report()
    elif phase == "report":  # manual send, e.g. to test email delivery (still needs the cron secret)
        ran["daily_report"] = scheduler.job_daily_report()
    else:
        raise ValueError(f"unknown phase {phase!r}")
    return {"phase": phase, "ny_time": ny.strftime("%a %H:%M ET"), "ran": {k: str(v)[:300] for k, v in ran.items()}}
