"""US trading calendar helpers, built on Alpaca's /v2/calendar (handles weekends,
holidays and early closes). Times in the calendar are New York local time."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app import config

NY = ZoneInfo("America/New_York")
EXIT_BUFFER = timedelta(minutes=15)  # forced exits happen this long before the close


@dataclass(frozen=True)
class Session:
    day: date
    open_utc: datetime  # naive UTC
    close_utc: datetime  # naive UTC


def _to_utc(day: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":")[:2])
    local = datetime.combine(day, time(h, m), tzinfo=NY)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def parse_calendar(rows: list[dict]) -> list[Session]:
    out = []
    for r in rows:
        d = date.fromisoformat(r["date"])
        out.append(Session(d, _to_utc(d, r["open"]), _to_utc(d, r["close"])))
    return sorted(out, key=lambda s: s.day)


class TradingCalendar:
    def __init__(self, sessions: list[Session]):
        self.sessions = sessions
        self._by_day = {s.day: s for s in sessions}

    @classmethod
    def from_client(cls, client, around: date | None = None) -> "TradingCalendar":
        around = around or datetime.now(NY).date()
        rows = client.get_calendar(around - timedelta(days=10), around + timedelta(days=30))
        return cls(parse_calendar(rows))

    def session(self, day: date) -> Session | None:
        return self._by_day.get(day)

    def is_trading_day(self, day: date) -> bool:
        return day in self._by_day

    def sessions_from(self, day: date) -> list[Session]:
        return [s for s in self.sessions if s.day >= day]

    def last_session_before(self, day: date) -> Session | None:
        prior = [s for s in self.sessions if s.day < day]
        return prior[-1] if prior else None

    def holding_deadline(self, entry_utc: datetime, max_days: int) -> datetime:
        """Latest time a position opened at entry_utc may still be held.

        The entry day counts as trading day 1, so with max_days=3 a Monday entry must be
        sold before Wednesday's close. Exits are forced EXIT_BUFFER before the close.
        If FLATTEN_AT_PILOT_END is on, the deadline never runs past the pilot's last session.
        """
        entry_day = entry_utc.replace(tzinfo=timezone.utc).astimezone(NY).date()
        upcoming = self.sessions_from(entry_day)
        if not upcoming:
            raise ValueError("calendar does not cover the entry date")
        idx = min(max_days, len(upcoming)) - 1
        deadline = upcoming[idx].close_utc - EXIT_BUFFER
        s = config.settings
        if s.flatten_at_pilot_end:
            last = [x for x in self.sessions if x.day <= s.pilot_end]
            if last and last[-1].day >= entry_day:
                deadline = min(deadline, last[-1].close_utc - EXIT_BUFFER)
        return deadline


def ny_today() -> date:
    return datetime.now(NY).date()


def to_ny(dt_utc: datetime | None) -> str:
    if dt_utc is None:
        return "-"
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(NY).strftime("%a %d %b %H:%M ET")
