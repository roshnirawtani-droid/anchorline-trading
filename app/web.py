"""Dashboard pages and JSON API. Every route checks the user's role on the server."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app import config
from app.auth import current_user, require_roles, verify_password
from app.db import get_db
from app.models import (AuditLog, EmailLog, Family, JobRun, RuleChangeLog, SourcePerformance, Trade, TradeSignal, User)
from app.rules import RULE_SPECS, get_rules
from app.services.market_calendar import to_ny
from app.services.portfolio import daily_costs, equity_series, family_view, overview

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["ny"] = to_ny
templates.env.filters["money"] = lambda v: "-" if v is None else f"${v:,.2f}"
templates.env.filters["pct"] = lambda v: "-" if v is None else f"{v:+.2f}%"

KARTHIK = require_roles("karthik")
OWNER_VIEW = require_roles("karthik", "anand")
FAMILY = require_roles("family")


# ------------------------------------------------------------------ serialisers
def trade_dict(t: Trade) -> dict:
    sig = t.signal
    art = sig.article if sig else None
    an = sig.analysis if sig else None
    cost = (t.entry_price or 0) * (t.initial_qty or 0)
    return {
        "id": t.id, "ticker": t.ticker, "company": t.company or "", "status": t.status, "qty": t.qty, "initial_qty": t.initial_qty,
        "entry_price": t.entry_price, "entry_at": t.entry_at, "exit_price": t.exit_price, "exit_at": t.exit_at,
        "deadline_at": t.deadline_at, "exit_reason": t.exit_reason, "realized_pnl": round(t.realized_pnl, 2),
        "return_pct": t.return_pct, "cost": round(cost, 2),
        "news": {"headline": art.headline, "url": art.url, "source": art.source_name, "provider": art.provider,
                 "published_at": art.published_at} if art else None,
        "analysis": {"summary": an.summary, "reasoning": an.reasoning, "risks": an.risks, "event_type": an.event_type,
                     "sentiment": an.sentiment, "confidence": an.confidence, "sector": an.sector,
                     "model": f"{an.provider}/{an.model}"} if an else None,
        "risk_checks": sig.risk_checks if sig else [],
        "source_trust": sig.source_trust if sig else None,
    }


def signal_dict(s: TradeSignal) -> dict:
    return {
        "id": s.id, "ticker": s.ticker, "side": s.side, "status": s.status, "confidence": s.confidence,
        "source_trust": s.source_trust, "score": s.score, "created_at": s.created_at, "decided_at": s.decided_at,
        "rejection_reasons": s.rejection_reasons, "headline": s.article.headline, "url": s.article.url,
        "source": s.article.source_name, "published_at": s.article.published_at, "reasoning": s.analysis.reasoning,
        "risk_checks": s.risk_checks,
    }


def jsonable(obj):
    from datetime import date, datetime

    if isinstance(obj, dict):
        return {k: jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [jsonable(v) for v in obj]
    if isinstance(obj, datetime):
        return obj.isoformat() + "Z"
    if isinstance(obj, date):
        return obj.isoformat()
    return obj


# ------------------------------------------------------------------ auth pages
def _login_context(db: Session, error: str | None = None) -> dict:
    ctx: dict = {"error": error, "open_access": config.settings.open_access, "families": []}
    if config.settings.open_access:
        users = db.query(User).filter(User.role == "family").order_by(User.username).all()
        ctx["families"] = [{"username": u.username, "name": u.family.name if u.family else u.username} for u in users]
    return ctx


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "login.html", _login_context(db))


@router.post("/login/open")
def login_open(request: Request, username: str = Form(...), db: Session = Depends(get_db)):
    """Name-only entry to a view, only when OPEN_ACCESS is on.

    Accepts the login name (karthik, anand, family01..), "Mr Anand", or a family's name.
    """
    if not config.settings.open_access:
        raise HTTPException(status_code=404)
    name = " ".join(username.strip().lower().split())
    for prefix in ("mr ", "mr. ", "ms ", "mrs "):
        if name.startswith(prefix):
            name = name[len(prefix):]
    m = re.fullmatch(r"family\s*#?\s*0*(\d{1,2})", name)
    if m:  # "family 1", "Family1", "family 01" -> family01
        name = f"family{int(m.group(1)):02d}"
    user = db.query(User).filter(User.username == name.replace(" ", "")).first()
    if not user:
        fam = db.query(Family).filter(Family.name.ilike(name)).first()
        if fam:
            user = db.query(User).filter(User.family_id == fam.id).first()
    if not user:
        msg = "We don't recognise that name. Try Karthik, Anand, or your family login such as family03."
        return templates.TemplateResponse(request, "login.html", _login_context(db, msg), status_code=404)
    request.session.clear()
    request.session["user_id"] = user.id
    return RedirectResponse("/", status_code=303)


@router.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == username.strip().lower()).first()
    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(request, "login.html", _login_context(db, "Wrong username or password."), status_code=401)
    request.session.clear()
    request.session["user_id"] = user.id
    return RedirectResponse("/", status_code=303)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@router.get("/")
def home(user: User = Depends(current_user)):
    target = {"karthik": "/dashboard/karthik", "anand": "/dashboard/anand", "family": "/dashboard/family"}[user.role]
    return RedirectResponse(target, status_code=303)


@router.get("/health")
def health(db: Session = Depends(get_db)):
    jobs = {j.job_name: j.last_status for j in db.query(JobRun).all()}
    return {"status": "ok", "scheduler": config.settings.scheduler_enabled, "jobs": jobs}


# ------------------------------------------------------------------ dashboards
@router.get("/dashboard/karthik", response_class=HTMLResponse)
def karthik_dashboard(request: Request, user: User = Depends(KARTHIK), db: Session = Depends(get_db)):
    trades = db.query(Trade).filter(Trade.status != "cancelled").order_by(Trade.created_at.desc()).all()
    signals = db.query(TradeSignal).order_by(TradeSignal.created_at.desc()).limit(60).all()
    ctx = {
        "user": user,
        "ov": overview(db),
        "series": equity_series(db),
        "open_trades": [trade_dict(t) for t in trades if t.status in {"open", "closing", "pending_entry"}],
        "closed_trades": [trade_dict(t) for t in trades if t.status == "closed"],
        "signals": [signal_dict(s) for s in signals],
        "rules": get_rules(db),
        "rule_specs": RULE_SPECS,
        "rule_changes": db.query(RuleChangeLog).order_by(RuleChangeLog.created_at.desc()).limit(30).all(),
        "emails": db.query(EmailLog).order_by(EmailLog.created_at.desc()).limit(30).all(),
        "costs": daily_costs(db),
        "jobs": db.query(JobRun).order_by(JobRun.job_name).all(),
        "sources": db.query(SourcePerformance).order_by(SourcePerformance.trust.desc()).all(),
        "audit": db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(60).all(),
        "settings": config.settings,
    }
    return templates.TemplateResponse(request, "karthik.html", ctx)


@router.get("/dashboard/anand", response_class=HTMLResponse)
def anand_dashboard(request: Request, user: User = Depends(OWNER_VIEW), db: Session = Depends(get_db)):
    recent = db.query(Trade).filter(Trade.status == "closed").order_by(Trade.exit_at.desc()).limit(10).all()
    return templates.TemplateResponse(request, "anand.html", {
        "user": user, "ov": overview(db), "series": equity_series(db),
        "recent": [trade_dict(t) for t in recent],
    })


def _family_for(user: User, db: Session, family_id: int | None) -> Family:
    """Families may only ever see their own family. Karthik may look at any family."""
    if user.role == "family":
        if family_id is not None and family_id != user.family_id:
            raise HTTPException(status_code=403, detail="You can only view your own family's portfolio.")
        family_id = user.family_id
    elif user.role != "karthik":
        raise HTTPException(status_code=403, detail="You do not have access to family views.")
    fam = db.get(Family, family_id or 1)
    if fam is None:
        raise HTTPException(status_code=404, detail="Family not found")
    return fam


@router.get("/dashboard/family", response_class=HTMLResponse)
def family_dashboard(request: Request, family_id: int | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    fam = _family_for(user, db, family_id)
    families = db.query(Family).order_by(Family.id).all() if user.role == "karthik" else []
    return templates.TemplateResponse(request, "family.html", {"user": user, "fv": family_view(db, fam), "families": families})


# ------------------------------------------------------------------ JSON API
@router.get("/api/overview")
def api_overview(user: User = Depends(OWNER_VIEW), db: Session = Depends(get_db)):
    return overview(db)


@router.get("/api/performance")
def api_performance(user: User = Depends(OWNER_VIEW), db: Session = Depends(get_db)):
    return equity_series(db)


@router.get("/api/trades")
def api_trades(user: User = Depends(KARTHIK), db: Session = Depends(get_db)):
    return jsonable([trade_dict(t) for t in db.query(Trade).order_by(Trade.created_at.desc()).all()])


@router.get("/api/signals")
def api_signals(user: User = Depends(KARTHIK), db: Session = Depends(get_db)):
    return jsonable([signal_dict(s) for s in db.query(TradeSignal).order_by(TradeSignal.created_at.desc()).limit(300).all()])


@router.get("/api/rules")
def api_rules(user: User = Depends(KARTHIK), db: Session = Depends(get_db)):
    return get_rules(db)


@router.get("/api/rule-changes")
def api_rule_changes(user: User = Depends(KARTHIK), db: Session = Depends(get_db)):
    rows = db.query(RuleChangeLog).order_by(RuleChangeLog.created_at.desc()).all()
    return jsonable([{"key": r.key, "old": r.old_value.get("v"), "new": r.new_value.get("v"), "by": r.changed_by,
                      "email_log_id": r.email_log_id, "reason": r.reason, "at": r.created_at} for r in rows])


@router.get("/api/costs")
def api_costs(user: User = Depends(KARTHIK), db: Session = Depends(get_db)):
    return daily_costs(db, days=60)


@router.get("/api/audit")
def api_audit(user: User = Depends(KARTHIK), db: Session = Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(500).all()
    return jsonable([{"at": r.created_at, "actor": r.actor, "action": r.action, "entity": r.entity,
                      "entity_id": r.entity_id, "level": r.level, "details": r.details} for r in rows])


@router.get("/api/family/me")
def api_family_me(user: User = Depends(FAMILY), db: Session = Depends(get_db)):
    return family_view(db, _family_for(user, db, None))


@router.get("/api/family/{family_id}")
def api_family(family_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return family_view(db, _family_for(user, db, family_id))


@router.api_route("/api/cron/tick", methods=["GET", "POST"])
def api_cron_tick(request: Request, phase: str = "news"):
    """Called by GitHub Actions / Vercel Cron with 'Authorization: Bearer <CRON_SECRET>'."""
    import hmac

    from app.tick import run_tick

    secret = config.settings.cron_secret
    if not secret:
        raise HTTPException(status_code=503, detail="CRON_SECRET is not configured")
    given = request.headers.get("authorization", "")
    if not hmac.compare_digest(given.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(status_code=401, detail="bad cron secret")
    if phase not in {"news", "trade", "mail", "report"}:
        raise HTTPException(status_code=400, detail="phase must be news, trade, mail or report")
    return run_tick(phase)


@router.post("/api/jobs/{name}/run")
def api_run_job(name: str, user: User = Depends(KARTHIK)):
    from app.scheduler import JOBS

    if config.settings.open_access:
        raise HTTPException(status_code=403, detail="manual job runs are switched off while dashboards are open to everyone")
    if name not in JOBS:
        raise HTTPException(status_code=404, detail="unknown job")
    return {"job": name, "result": str(JOBS[name]())}
