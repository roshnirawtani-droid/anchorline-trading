"""Background jobs, so the pilot runs with nobody awake. All times are New York time.

US open 09:30 ET = 20:00 IST. The daily report goes out at 08:40 ET (19:10 IST).
"""
from __future__ import annotations

import logging
import threading
import traceback
from typing import Callable

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app import config
from app.audit import audit
from app.db import session_scope, utcnow
from app.models import JobRun

log = logging.getLogger("anchorline.scheduler")
_client = None
_calendar = None
_cal_day = None
_lock = threading.Lock()


def get_client():
    global _client
    if _client is None and config.settings.alpaca_configured:
        from app.services.alpaca import AlpacaClient

        _client = AlpacaClient()
    return _client


def get_calendar():
    """Trading calendar, refreshed daily."""
    global _calendar, _cal_day
    from app.services.market_calendar import TradingCalendar, ny_today

    today = ny_today()
    if _calendar is None or _cal_day != today:
        _calendar = TradingCalendar.from_client(get_client(), today)
        _cal_day = today
    return _calendar


def run_job(name: str, fn: Callable, needs_alpaca: bool = True) -> dict | None:
    """Run one job in its own DB transaction, recording success or failure."""
    if needs_alpaca and get_client() is None:
        _record(name, "skipped", "Alpaca keys not configured")
        return None
    with session_scope() as db:
        jr = db.get(JobRun, name) or JobRun(job_name=name)
        db.add(jr)
        jr.last_started = utcnow()
    try:
        with session_scope() as db:
            result = fn(db)
        _record(name, "ok", str(result)[:900] if result else "")
        return result
    except Exception as e:  # noqa: BLE001
        log.exception("job %s failed", name)
        _record(name, "error", f"{e}\n{traceback.format_exc()[-1500:]}")
        with session_scope() as db:
            audit(db, "scheduler", "job_failed", "job", name, {"error": str(e)[:800]}, level="error")
        return None


def _record(name: str, status: str, message: str) -> None:
    with session_scope() as db:
        jr = db.get(JobRun, name) or JobRun(job_name=name, run_count=0, error_count=0)
        db.add(jr)
        jr.last_finished = utcnow()
        jr.last_status = status
        jr.last_message = message
        jr.run_count = (jr.run_count or 0) + 1
        if status == "error":
            jr.error_count = (jr.error_count or 0) + 1


# ------------------------------------------------------------------ jobs
def job_ingest_news():
    from app.services.news import ingest_all

    return run_job("ingest_news", lambda db: ingest_all(db, get_client()))


def job_analyse_news():
    from app.services.analysis import run_analysis_cycle

    return run_job("analyse_news", lambda db: run_analysis_cycle(db, get_client()))


def job_trading_cycle():
    from app.services.trading import run_trading_cycle

    with _lock:  # never let two cycles place orders at the same time
        return run_job("trading_cycle", lambda db: run_trading_cycle(db, get_client(), get_calendar()))


def job_sync_orders():
    from app.services.execution import sync_orders

    with _lock:
        return run_job("sync_orders", lambda db: sync_orders(db, get_client(), get_calendar()))


def job_monitor_positions():
    from app.services.execution import monitor_positions

    def _run(db):
        if not get_client().get_clock().get("is_open"):
            return {"skipped": "market closed"}
        return monitor_positions(db, get_client())

    with _lock:
        return run_job("monitor_positions", _run)


def job_reconcile():
    from app.services.execution import reconcile

    with _lock:
        return run_job("reconcile", lambda db: reconcile(db, get_client()))


def job_snapshot():
    from app.services.portfolio import take_snapshot

    return run_job("snapshot", lambda db: {"equity": take_snapshot(db, get_client()).equity})


def job_check_inbox():
    from app.services.instructions import process_inbox

    return run_job("check_inbox", process_inbox, needs_alpaca=False)


def job_daily_report():
    from app.services.report import send_daily_report

    def _run(db):
        log_row = send_daily_report(db, get_client())
        return {"status": log_row.status, "subject": log_row.subject}

    return run_job("daily_report", _run, needs_alpaca=False)


def job_daily_costs():
    from app.services.portfolio import record_hosting_cost

    return run_job("record_costs", lambda db: record_hosting_cost(db), needs_alpaca=False)


JOBS = {
    "ingest_news": job_ingest_news,
    "analyse_news": job_analyse_news,
    "trading_cycle": job_trading_cycle,
    "sync_orders": job_sync_orders,
    "monitor_positions": job_monitor_positions,
    "reconcile": job_reconcile,
    "snapshot": job_snapshot,
    "check_inbox": job_check_inbox,
    "daily_report": job_daily_report,
    "record_costs": job_daily_costs,
}


def start_scheduler() -> BackgroundScheduler:
    tz = "America/New_York"
    sched = BackgroundScheduler(timezone=tz, job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300})
    weekdays_market = dict(day_of_week="mon-fri", hour="9-15", timezone=tz)
    sched.add_job(job_ingest_news, IntervalTrigger(minutes=5), id="ingest_news")
    sched.add_job(job_analyse_news, CronTrigger(minute="2-59/5", timezone=tz), id="analyse_news")  # offset from ingest
    sched.add_job(job_trading_cycle, CronTrigger(minute="*/5", **weekdays_market), id="trading_cycle")
    sched.add_job(job_sync_orders, IntervalTrigger(minutes=1), id="sync_orders")
    sched.add_job(job_monitor_positions, CronTrigger(minute="*/2", day_of_week="mon-fri", hour="9-16", timezone=tz), id="monitor_positions")
    sched.add_job(job_reconcile, CronTrigger(minute="*/15", **weekdays_market), id="reconcile")
    sched.add_job(job_snapshot, CronTrigger(minute="*/15", day_of_week="mon-fri", hour="9-16", timezone=tz), id="snapshot")
    sched.add_job(job_snapshot, CronTrigger(hour="8", minute="30", day_of_week="mon-fri", timezone=tz), id="snapshot_premarket")
    sched.add_job(job_check_inbox, IntervalTrigger(minutes=3), id="check_inbox")
    sched.add_job(job_daily_report, CronTrigger(hour="8", minute="40", day_of_week="mon-fri", timezone=tz), id="daily_report")
    sched.add_job(job_daily_costs, CronTrigger(hour="0", minute="5", timezone=tz), id="record_costs")
    sched.start()
    log.info("scheduler started with %d jobs", len(sched.get_jobs()))
    return sched
