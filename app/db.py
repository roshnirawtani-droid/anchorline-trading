"""Database engine and session helpers. SQLite locally, PostgreSQL in production."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app import config


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC timestamp. Every datetime in the database is naive UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _normalise_url(url: str) -> str:
    # Render and Heroku hand out postgres:// URLs; SQLAlchemy wants postgresql://
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg2://" + url[len("postgresql://"):]
    return url


engine = None
SessionLocal: sessionmaker | None = None


def configure_engine(url: str | None = None) -> None:
    global engine, SessionLocal
    url = _normalise_url(url or config.settings.database_url)
    kwargs: dict = {"pool_pre_ping": True}
    if config.settings.serverless and not url.startswith("sqlite"):
        from sqlalchemy.pool import NullPool

        kwargs["poolclass"] = NullPool  # short-lived functions: no idle pooled connections
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url or url == "sqlite://":
            from sqlalchemy.pool import StaticPool

            kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


_ready = False


def init_db() -> None:
    from app import models  # noqa: F401  (registers tables)

    global _ready
    if engine is None:
        configure_engine()
    Base.metadata.create_all(engine)
    _add_missing_columns()
    _ready = True


def _add_missing_columns() -> None:
    """Tiny forward-only migration for columns added after the first deploy."""
    from sqlalchemy import inspect, text

    wanted = {"trades": {"company": "VARCHAR(200) DEFAULT ''"}}
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in wanted.items():
            have = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in cols.items():
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def ensure_ready() -> None:
    """Create tables and seed users once per process (serverless has no reliable startup hook)."""
    if _ready:
        return
    init_db()
    from app.seed import seed

    db = SessionLocal()
    try:
        seed(db)
        db.commit()
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    if SessionLocal is None:
        configure_engine()
    ensure_ready()
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db() -> Iterator[Session]:
    if SessionLocal is None:
        configure_engine()
    ensure_ready()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
