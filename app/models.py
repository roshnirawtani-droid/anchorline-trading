"""Database tables.

The chain that explains every trade:
  NewsArticle -> AIAnalysis -> TradeSignal (with risk-check result) -> Order(s) -> Trade
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, utcnow


class Family(Base):
    __tablename__ = "families"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    contact_name: Mapped[str] = mapped_column(String(120), default="")
    allocation_pct: Mapped[float] = mapped_column(Float)  # share of the pilot portfolio, 0-100


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))  # karthik | anand | family
    family_id: Mapped[int | None] = mapped_column(ForeignKey("families.id"), nullable=True)
    family: Mapped[Family | None] = relationship()


class NewsArticle(Base):
    __tablename__ = "news_articles"
    __table_args__ = (UniqueConstraint("provider", "external_id", name="uq_article_provider_extid"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(40))  # alpaca | sec | finnhub
    source_name: Mapped[str] = mapped_column(String(120))  # e.g. benzinga, SEC EDGAR 8-K
    external_id: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text)
    headline: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[str] = mapped_column(Text, default="")
    symbols: Mapped[list] = mapped_column(JSON, default=list)
    headline_hash: Mapped[str] = mapped_column(String(64), index=True)
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(20), default="new", index=True)  # new|filtered|analyzed|error|failed
    filter_reason: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)

    @property
    def source_key(self) -> str:
        return f"{self.provider}/{self.source_name}".lower()


class AIAnalysis(Base):
    __tablename__ = "ai_analyses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("news_articles.id"), index=True)
    article: Mapped[NewsArticle] = relationship()
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(80))
    ticker: Mapped[str | None] = mapped_column(String(12), nullable=True)
    event_type: Mapped[str] = mapped_column(String(40), default="other")
    sentiment: Mapped[str] = mapped_column(String(10), default="neutral")
    sector: Mapped[str] = mapped_column(String(40), default="unknown")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    summary: Mapped[str] = mapped_column(Text, default="")
    reasoning: Mapped[str] = mapped_column(Text, default="")
    risks: Mapped[list] = mapped_column(JSON, default=list)
    proposed_action: Mapped[str] = mapped_column(String(10), default="none")  # buy | sell | none
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    valid: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str] = mapped_column(Text, default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class TradeSignal(Base):
    """A proposal produced by the AI. The risk engine, not the AI, decides its fate."""

    __tablename__ = "trade_signals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("ai_analyses.id"), index=True)
    analysis: Mapped[AIAnalysis] = relationship()
    article_id: Mapped[int] = mapped_column(ForeignKey("news_articles.id"), index=True)
    article: Mapped[NewsArticle] = relationship()
    ticker: Mapped[str] = mapped_column(String(12), index=True)
    side: Mapped[str] = mapped_column(String(4))  # buy | sell
    confidence: Mapped[float] = mapped_column(Float)
    source_trust: Mapped[float] = mapped_column(Float, default=0.5)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    # proposed -> deferred (retry later) -> approved | rejected | expired; approved -> executed
    status: Mapped[str] = mapped_column(String(12), default="proposed", index=True)
    risk_checks: Mapped[list] = mapped_column(JSON, default=list)
    rejection_reasons: Mapped[str] = mapped_column(Text, default="")
    rules_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    evaluations: Mapped[int] = mapped_column(Integer, default=0)
    approved_qty: Mapped[int] = mapped_column(Integer, default=0)
    ref_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Trade(Base):
    """One round trip in one stock: entry fill to exit fill."""

    __tablename__ = "trades"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("trade_signals.id"), nullable=True, index=True)
    signal: Mapped[TradeSignal | None] = relationship()
    ticker: Mapped[str] = mapped_column(String(12), index=True)
    company: Mapped[str] = mapped_column(String(200), default="")
    source_key: Mapped[str] = mapped_column(String(160), default="")
    initial_qty: Mapped[int] = mapped_column(Integer, default=0)
    qty: Mapped[int] = mapped_column(Integer, default=0)  # shares still held
    entry_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    entry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    exit_reason: Mapped[str] = mapped_column(Text, default="")
    exit_requested_reason: Mapped[str] = mapped_column(Text, default="")
    # pending_entry | open | closing | closed | cancelled
    status: Mapped[str] = mapped_column(String(16), default="pending_entry", index=True)
    realized_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    return_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    learned: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("trades.id"), index=True)
    trade: Mapped[Trade] = relationship()
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    alpaca_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ticker: Mapped[str] = mapped_column(String(12))
    side: Mapped[str] = mapped_column(String(4))
    qty: Mapped[int] = mapped_column(Integer)
    purpose: Mapped[str] = mapped_column(String(10))  # entry | exit | trim
    reason: Mapped[str] = mapped_column(Text, default="")
    # pending_submit | unknown | new | accepted | partially_filled | filled | canceled | expired | rejected | failed
    status: Mapped[str] = mapped_column(String(20), default="pending_submit", index=True)
    filled_qty: Mapped[float] = mapped_column(Float, default=0.0)
    filled_avg_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    filled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    accounted: Mapped[bool] = mapped_column(Boolean, default=False)  # fill applied to the Trade
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


FINAL_ORDER_STATES = {"filled", "canceled", "expired", "rejected", "failed", "done_for_day", "replaced"}


class PortfolioSnapshot(Base):
    __tablename__ = "portfolio_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    equity: Mapped[float] = mapped_column(Float)
    cash: Mapped[float] = mapped_column(Float)
    buying_power: Mapped[float] = mapped_column(Float, default=0.0)
    long_market_value: Mapped[float] = mapped_column(Float, default=0.0)
    unrealized_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    open_positions: Mapped[int] = mapped_column(Integer, default=0)


class SystemRule(Base):
    __tablename__ = "system_rules"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)  # stored as {"v": value}
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(120), default="system")


class RuleChangeLog(Base):
    __tablename__ = "rule_change_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(60))
    old_value: Mapped[dict] = mapped_column(JSON)
    new_value: Mapped[dict] = mapped_column(JSON)
    changed_by: Mapped[str] = mapped_column(String(120))
    email_log_id: Mapped[int | None] = mapped_column(ForeignKey("email_logs.id"), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class EmailLog(Base):
    __tablename__ = "email_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    direction: Mapped[str] = mapped_column(String(3))  # in | out
    message_id: Mapped[str] = mapped_column(String(255), default="", index=True)
    from_addr: Mapped[str] = mapped_column(String(255), default="")
    to_addr: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(30), default="")  # daily_report | instruction | reply | other
    # received | applied | partially_applied | needs_clarification | rejected | ignored | answered | sent | failed
    status: Mapped[str] = mapped_column(String(24), default="received")
    authorized: Mapped[bool] = mapped_column(Boolean, default=False)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class SystemCost(Base):
    __tablename__ = "system_costs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    category: Mapped[str] = mapped_column(String(30))  # llm | hosting | data | email
    description: Mapped[str] = mapped_column(Text, default="")
    amount_usd: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(60))
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity: Mapped[str] = mapped_column(String(40), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    level: Mapped[str] = mapped_column(String(10), default="info")  # info | warning | error
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class SourcePerformance(Base):
    """How far the system trusts each news source. Updated after every closed trade."""

    __tablename__ = "source_performance"
    source_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    trades: Mapped[int] = mapped_column(Integer, default=0)
    wins: Mapped[int] = mapped_column(Integer, default=0)
    losses: Mapped[int] = mapped_column(Integer, default=0)
    total_return_pct: Mapped[float] = mapped_column(Float, default=0.0)
    trust: Mapped[float] = mapped_column(Float, default=0.5)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class JobRun(Base):
    __tablename__ = "job_runs"
    job_name: Mapped[str] = mapped_column(String(60), primary_key=True)
    last_started: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_finished: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str] = mapped_column(String(10), default="never")  # ok | error | skipped
    last_message: Mapped[str] = mapped_column(Text, default="")
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
