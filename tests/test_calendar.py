from datetime import date, datetime

from app.services.market_calendar import TradingCalendar, parse_calendar


def cal(days):
    return TradingCalendar(parse_calendar([{"date": d, "open": "09:30", "close": "16:00"} for d in days]))


def test_three_trading_days_skips_weekend(monkeypatch):
    from app import config

    monkeypatch.setattr(config.settings, "flatten_at_pilot_end", False)
    c = cal(["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16"])
    # Entry Thursday 10 Dec 15:00 UTC (10:00 ET) -> day1 Thu, day2 Fri, day3 Mon 14 Dec
    deadline = c.holding_deadline(datetime(2026, 12, 10, 15, 0), 3)
    assert deadline == datetime(2026, 12, 14, 20, 45)  # 15:45 ET in winter = 20:45 UTC


def test_holiday_is_skipped(monkeypatch):
    from app import config

    monkeypatch.setattr(config.settings, "flatten_at_pilot_end", False)
    c = cal(["2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29"])  # 25 Dec holiday + weekend
    deadline = c.holding_deadline(datetime(2026, 12, 23, 15, 0), 3)
    assert deadline.date() == date(2026, 12, 28)


def test_deadline_capped_at_pilot_end(monkeypatch):
    from app import config

    monkeypatch.setattr(config.settings, "flatten_at_pilot_end", True)
    monkeypatch.setattr(config.settings, "pilot_end", date(2026, 12, 18))
    c = cal(["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"])
    deadline = c.holding_deadline(datetime(2026, 12, 17, 15, 0), 3)
    assert deadline.date() == date(2026, 12, 18)
