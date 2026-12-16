"""End to end with a fake broker: news -> analysis -> proposal -> risk -> order -> fill -> exit -> learning -> report."""
from datetime import timedelta

from app.db import utcnow
from app.models import NewsArticle, Order, SourcePerformance, Trade, TradeSignal
from app.services.analysis import run_analysis_cycle
from app.services.execution import monitor_positions, submit, sync_orders
from app.services.market_calendar import TradingCalendar
from app.services.news import store_articles
from app.services.report import build_report
from app.services.trading import run_trading_cycle


def article(ext="1", headline="Apple beats earnings estimates and raises guidance", symbols=("AAPL",), source="benzinga"):
    return {"provider": "alpaca", "source_name": source, "external_id": ext, "url": f"https://example.com/news/{ext}",
            "headline": headline, "summary": "Revenue topped expectations.", "content": "", "symbols": list(symbols),
            "published_at": utcnow() - timedelta(hours=1)}


def calendar(fake):
    from datetime import date

    return TradingCalendar.from_client(fake, date.today())


def test_duplicate_news_stored_once(db):
    assert store_articles(db, [article("1")]) == 1
    assert store_articles(db, [article("1")]) == 0
    store_articles(db, [{**article("2"), "provider": "finnhub"}])  # same headline, other source
    dup = db.query(NewsArticle).filter(NewsArticle.provider == "finnhub").one()
    assert dup.status == "filtered" and "duplicate" in dup.filter_reason


def test_full_cycle(db, fake):
    cal = calendar(fake)
    store_articles(db, [article("1"), article("9", "Top 10 stocks to watch this week", ("AAPL", "MSFT", "NVDA", "AMD"))])
    run_analysis_cycle(db)
    sig = db.query(TradeSignal).one()
    assert sig.ticker == "AAPL" and sig.side == "buy"

    out = run_trading_cycle(db, fake, cal)
    assert out["approved"] == 1
    trade = db.query(Trade).one()
    sync_orders(db, fake, cal)
    db.refresh(trade)
    assert trade.status == "open" and trade.entry_price == 200.0 and trade.deadline_at is not None
    assert trade.qty * 200 <= 10000  # within 10%

    # price rises above take-profit -> exit
    fake.prices["AAPL"] = 212.0
    monitor_positions(db, fake)
    sync_orders(db, fake, cal)
    db.refresh(trade)
    assert trade.status == "closed" and trade.return_pct > 5 and "Take-profit" in trade.exit_reason
    assert db.query(SourcePerformance).one().trust > 0.5

    subject, text, _ = build_report(db, fake)
    assert "AAPL" in text and "https://example.com/news/1" in text and "1 buy" in subject


def test_holding_deadline_forces_exit(db, fake):
    cal = calendar(fake)
    store_articles(db, [article("1")])
    run_analysis_cycle(db)
    run_trading_cycle(db, fake, cal)
    sync_orders(db, fake, cal)
    trade = db.query(Trade).one()
    monitor_positions(db, fake, now=trade.deadline_at + timedelta(minutes=1))
    sync_orders(db, fake, cal)
    db.refresh(trade)
    assert trade.status == "closed" and "Holding-period" in trade.exit_reason


def test_losing_source_loses_trust(db, fake):
    cal = calendar(fake)
    store_articles(db, [article("1", source="shadywire")])
    run_analysis_cycle(db)
    run_trading_cycle(db, fake, cal)
    sync_orders(db, fake, cal)
    fake.prices["AAPL"] = 190.0  # -5% -> stop-loss
    monitor_positions(db, fake)
    sync_orders(db, fake, cal)
    assert db.get(SourcePerformance, "alpaca/shadywire").trust < 0.5


def test_timeout_does_not_double_submit(db, fake):
    cal = calendar(fake)
    store_articles(db, [article("1")])
    run_analysis_cycle(db)
    fake.timeout_next_submit = True
    run_trading_cycle(db, fake, cal)
    order = db.query(Order).one()
    assert fake.submit_calls == 1
    assert order.status == "filled"  # found by client_order_id, not resent
    submit(db, fake, order)  # calling again is a no-op
    assert fake.submit_calls == 1


def test_no_trade_report_explains(db):
    subject, text, _ = build_report(db)
    assert "no trades" in subject
    assert "NO TRADES SINCE THE LAST REPORT" in text


def test_market_closed_no_orders(db, fake):
    fake.is_open = False
    store_articles(db, [article("1")])
    run_analysis_cycle(db)
    assert run_trading_cycle(db, fake, calendar(fake)) == {"skipped": "market closed"}
    assert fake.submit_calls == 0
