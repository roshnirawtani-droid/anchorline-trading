"""Check every external connection the pilot depends on. Places no orders and sends no email by default.

    python scripts/check_connections.py                    # read-only checks
    python scripts/check_connections.py --pipeline         # also collect + analyse real news into the DB (no trading)
    python scripts/check_connections.py --send-test-email  # also send one email to the system's own address

Secrets are never printed.
"""
from __future__ import annotations

import argparse
import imaplib
import smtplib
import ssl
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str):
    def wrap(fn):
        def run(*a, **kw):
            try:
                detail = fn(*a, **kw) or "ok"
                RESULTS.append((name, True, detail))
            except Exception as e:  # noqa: BLE001
                RESULTS.append((name, False, f"{type(e).__name__}: {str(e)[:300]}"))
                if "--verbose" in sys.argv:
                    traceback.print_exc()
        return run
    return wrap


@check("Settings present")
def check_settings():
    s = config.settings
    need = {
        "ALPACA_API_KEY": s.alpaca_api_key, "ALPACA_SECRET_KEY": s.alpaca_secret_key,
        "EMAIL_ADDRESS": s.email_address, "EMAIL_PASSWORD": s.email_password,
    }
    if not s.open_access:
        need.update({"KARTHIK_PASSWORD": s.karthik_password, "ANAND_PASSWORD": s.anand_password,
                     "FAMILY_PASSWORD": s.family_password})
    missing = [k for k, v in need.items() if not v]
    if s.llm_active_provider == "rules":
        missing.append("GEMINI_API_KEY (or OPENAI_API_KEY / ANTHROPIC_API_KEY)")
    if s.email_provider == "resend" and not s.resend_api_key:
        missing.append("RESEND_API_KEY")
    if not s.cron_secret:
        missing.append("CRON_SECRET")
    if s.database_url.startswith("sqlite"):
        missing.append("DATABASE_URL (Neon Postgres for deployment; SQLite is local only)")
    if s.app_secret_key == "dev-only-insecure-secret":
        missing.append("APP_SECRET_KEY")
    if "example.com" in s.sec_user_agent:
        missing.append("SEC_USER_AGENT (needs a real contact email)")
    if missing:
        raise RuntimeError("missing: " + ", ".join(missing))
    return f"AI provider: {s.llm_active_provider}"


@check("Database")
def check_db():
    from app.db import init_db, session_scope
    from app.models import User
    from app.seed import seed

    init_db()
    with session_scope() as db:
        seed(db)
        return f"{config.settings.database_url.split('://')[0]} ok, {db.query(User).count()} dashboard users"


@check("Alpaca paper account")
def check_alpaca():
    from app.services.alpaca import AlpacaClient

    c = AlpacaClient()
    a = c.get_account()
    if a.get("trading_blocked") or a.get("account_blocked"):
        raise RuntimeError(f"account blocked (status {a.get('status')})")
    clock = c.get_clock()
    return (f"status {a.get('status')}, equity ${float(a['equity']):,.2f}, cash ${float(a['cash']):,.2f}; "
            f"market {'OPEN' if clock.get('is_open') else 'closed'}, next open {clock.get('next_open')}")


@check("Alpaca trading calendar")
def check_calendar():
    from app.services.alpaca import AlpacaClient

    days = AlpacaClient().get_calendar(date.today(), date.today() + timedelta(days=10))
    return "next sessions: " + ", ".join(d["date"] for d in days[:5])


@check("Alpaca market data")
def check_data():
    from app.services.alpaca import AlpacaClient, snapshot_price

    price, move = snapshot_price(AlpacaClient().snapshots(["AAPL"]).get("AAPL"))
    if price is None:
        raise RuntimeError("no AAPL price returned")
    return f"AAPL ${price:,.2f} ({move:+.2f}% vs prev close)" if move is not None else f"AAPL ${price:,.2f}"


@check("Alpaca news feed")
def check_news():
    from app.db import utcnow
    from app.services.alpaca import AlpacaClient
    from app.services.news import fetch_alpaca_news

    items = fetch_alpaca_news(AlpacaClient(), utcnow() - timedelta(hours=12), max_pages=1)
    return f"{len(items)} articles in the last 12h" + (f", e.g. \"{items[0]['headline'][:70]}\"" if items else "")


@check("SEC EDGAR 8-K feed")
def check_sec():
    from app.services.news import fetch_sec_8k

    items = fetch_sec_8k()
    return f"{len(items)} recent 8-K filings from listed companies"


@check("Finnhub (optional)")
def check_finnhub():
    from app.services.news import fetch_finnhub_general

    if not config.settings.finnhub_api_key:
        return "not configured (optional, skipped)"
    return f"{len(fetch_finnhub_general())} articles"


@check("AI model")
def check_llm():
    from app.services.llm import complete_json

    if config.settings.llm_active_provider == "rules":
        raise RuntimeError("no AI key set; the keyword fallback would be used")
    r = complete_json('Reply with JSON only: {"ok": true}', "ping", max_tokens=20)
    if not r.data.get("ok"):
        raise RuntimeError(f"unexpected reply {r.data}")
    return f"{r.provider}/{r.model} answered ({r.input_tokens}+{r.output_tokens} tokens, ${r.cost_usd:.6f})"


@check("Email: send")
def check_smtp():
    s = config.settings
    if s.email_provider == "resend":
        import httpx

        r = httpx.get("https://api.resend.com/domains", headers={"Authorization": f"Bearer {s.resend_api_key}"}, timeout=20)
        r.raise_for_status()
        doms = [(d["name"], d.get("status")) for d in r.json().get("data", [])]
        sender_dom = (s.email_from or s.email_address or "").split("@")[-1]
        if not any(n == sender_dom and st == "verified" for n, st in doms):
            raise RuntimeError(f"Resend has no verified domain '{sender_dom}' (has: {doms or 'none'}); it cannot send to outside addresses")
        return f"Resend key ok, domain {sender_dom} verified"
    ctx = ssl.create_default_context()
    if s.smtp_port == 465:
        with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=ctx, timeout=20) as smtp:
            smtp.login(s.email_address, s.email_password)
    else:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            smtp.starttls(context=ctx)
            smtp.login(s.email_address, s.email_password)
    return f"logged in to {s.smtp_host} as the system address"


@check("Email: read (IMAP login)")
def check_imap():
    s = config.settings
    with imaplib.IMAP4_SSL(s.imap_host) as imap:
        imap.login(s.email_address, s.email_password)
        imap.select("INBOX", readonly=True)
        _, data = imap.search(None, "UNSEEN")
        return f"inbox readable, {len(data[0].split())} unread (left unread)"


@check("Email: test message to self")
def send_test_email():
    from app.db import session_scope
    from app.services.email_io import send_email

    with session_scope() as db:
        log = send_email(db, [config.settings.email_address], "Anchorline pilot: connection test",
                         "This is a connection test from the Anchorline AI pilot.", kind="other")
        if log.status != "sent":
            raise RuntimeError(log.result.get("error", log.status))
    return "sent to the system's own address"


@check("Pipeline: collect + analyse real news (no trading)")
def run_pipeline():
    from app.db import session_scope
    from app.services.alpaca import AlpacaClient
    from app.services.analysis import run_analysis_cycle
    from app.services.news import ingest_all
    from app.services.portfolio import take_snapshot

    c = AlpacaClient()
    with session_scope() as db:
        got = ingest_all(db, c)
        analysed = run_analysis_cycle(db, c)
        snap = take_snapshot(db, c)
    return f"ingested {got}, {analysed}; snapshot equity ${snap.equity:,.2f}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pipeline", action="store_true")
    ap.add_argument("--send-test-email", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    check_settings()
    check_db()
    if config.settings.alpaca_configured:
        check_alpaca(); check_calendar(); check_data(); check_news()
    else:
        RESULTS.append(("Alpaca", False, "ALPACA_API_KEY / ALPACA_SECRET_KEY not set"))
    check_sec()
    check_finnhub()
    check_llm()
    if config.settings.email_configured:
        check_smtp(); check_imap()
        if args.send_test_email:
            send_test_email()
    else:
        RESULTS.append(("Email", False, "EMAIL_ADDRESS / EMAIL_PASSWORD not set"))
    if args.pipeline and config.settings.alpaca_configured:
        run_pipeline()

    width = max(len(n) for n, _, _ in RESULTS)
    for name, ok, detail in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {detail}")
    failed = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"\n{len(RESULTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
