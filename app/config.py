"""Application settings, read once from environment variables.

Secrets (API keys, passwords) are only ever read from the environment.
Never hard-code them and never commit a real .env file.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date


def _load_dotenv(path: str | None = None) -> None:
    """Load KEY=VALUE lines from the project's .env file without overriding real environment variables."""
    path = path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.environ.get("ANCHORLINE_SKIP_DOTENV") or not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.split(" #", 1)[0].strip().strip('"').strip("'")
            os.environ.setdefault(key.strip(), value)


_load_dotenv()


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _bool(name: str, default: bool) -> bool:
    value = _env(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    value = _env(name)
    return float(value) if value is not None else default


def _int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value is not None else default


def _list(name: str, default: str = "") -> list[str]:
    value = _env(name, default) or ""
    return [item.strip().lower() for item in value.split(",") if item.strip()]


@dataclass
class Settings:
    app_secret_key: str = field(default_factory=lambda: _env("APP_SECRET_KEY", "dev-only-insecure-secret"))
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "sqlite:///./anchorline.db"))
    public_base_url: str = field(default_factory=lambda: _env("PUBLIC_BASE_URL", "http://localhost:8000"))

    # Alpaca: paper trading only. The base URL is validated in AlpacaClient.
    alpaca_api_key: str | None = field(default_factory=lambda: _env("ALPACA_API_KEY"))
    alpaca_secret_key: str | None = field(default_factory=lambda: _env("ALPACA_SECRET_KEY"))
    alpaca_base_url: str = field(default_factory=lambda: _env("ALPACA_BASE_URL", "https://paper-api.alpaca.markets"))
    alpaca_data_url: str = field(default_factory=lambda: _env("ALPACA_DATA_URL", "https://data.alpaca.markets"))
    alpaca_data_feed: str = field(default_factory=lambda: _env("ALPACA_DATA_FEED", "iex"))

    # AI analysis. Provider "auto" picks whichever key is configured.
    llm_provider: str = field(default_factory=lambda: (_env("LLM_PROVIDER", "auto") or "auto").lower())
    openai_api_key: str | None = field(default_factory=lambda: _env("OPENAI_API_KEY"))
    openai_model: str = field(default_factory=lambda: _env("OPENAI_MODEL", "gpt-4o-mini"))
    gemini_api_key: str | None = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _env("GEMINI_MODEL", "gemini-3.1-flash-lite"))
    anthropic_api_key: str | None = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    anthropic_model: str = field(default_factory=lambda: _env("ANTHROPIC_MODEL", "claude-haiku-5-5"))
    # USD per million tokens. Set these from your provider's current price list.
    llm_input_cost_per_mtok: float = field(default_factory=lambda: _float("LLM_INPUT_COST_PER_MTOK", 1.0))
    llm_output_cost_per_mtok: float = field(default_factory=lambda: _float("LLM_OUTPUT_COST_PER_MTOK", 4.0))
    max_analyses_per_cycle: int = field(default_factory=lambda: _int("MAX_ANALYSES_PER_CYCLE", 15))

    # News sources
    finnhub_api_key: str | None = field(default_factory=lambda: _env("FINNHUB_API_KEY"))
    sec_user_agent: str = field(default_factory=lambda: _env("SEC_USER_AGENT", "Anchorline Pilot research-bot admin@example.com"))
    enable_sec: bool = field(default_factory=lambda: _bool("ENABLE_SEC", True))

    # Email (SMTP to send, IMAP to read). Gmail: use an App Password.
    email_address: str | None = field(default_factory=lambda: _env("EMAIL_ADDRESS"))
    email_password: str | None = field(default_factory=lambda: _env("EMAIL_PASSWORD"))
    smtp_host: str = field(default_factory=lambda: _env("SMTP_HOST", "smtp.gmail.com"))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 465))
    imap_host: str = field(default_factory=lambda: _env("IMAP_HOST", "imap.gmail.com"))
    # Sending: "smtp" (Gmail etc.) or "resend". Resend needs a domain you verified in Resend.
    email_provider: str = field(default_factory=lambda: (_env("EMAIL_PROVIDER", "smtp") or "smtp").lower())
    resend_api_key: str | None = field(default_factory=lambda: _env("RESEND_API_KEY"))
    email_from: str | None = field(default_factory=lambda: _env("EMAIL_FROM"))  # defaults to EMAIL_ADDRESS
    # Serverless hosting (Vercel): jobs are triggered by calling /api/cron/tick with this secret.
    cron_secret: str | None = field(default_factory=lambda: _env("CRON_SECRET"))
    serverless: bool = field(default_factory=lambda: bool(_env("VERCEL")) or _bool("SERVERLESS", False))
    report_recipients: list[str] = field(default_factory=lambda: _list("REPORT_RECIPIENTS", "squad_1@pg27.mesaschool.co"))
    authorized_senders: list[str] = field(default_factory=lambda: _list("AUTHORIZED_INSTRUCTION_SENDERS", "squad_1@pg27.mesaschool.co"))
    require_email_auth_pass: bool = field(default_factory=lambda: _bool("REQUIRE_EMAIL_AUTH_PASS", True))

    # Pilot
    starting_capital: float = field(default_factory=lambda: _float("STARTING_CAPITAL", 100000.0))
    pilot_start: date = field(default_factory=lambda: date.fromisoformat(_env("PILOT_START", "2026-12-14")))
    pilot_end: date = field(default_factory=lambda: date.fromisoformat(_env("PILOT_END", "2026-12-18")))
    flatten_at_pilot_end: bool = field(default_factory=lambda: _bool("FLATTEN_AT_PILOT_END", True))
    hosting_cost_per_day_usd: float = field(default_factory=lambda: _float("HOSTING_COST_PER_DAY_USD", 0.50))

    scheduler_enabled: bool = field(default_factory=lambda: _bool("SCHEDULER_ENABLED", True))
    dry_run: bool = field(default_factory=lambda: _bool("DRY_RUN", False))

    # Dashboard logins (seeded on first start). Leave empty to get random ones printed to the log.
    # Open access: the login page shows one-click buttons for every view (no passwords).
    # Each view still shows only what that role may see; manual job runs are switched off.
    open_access: bool = field(default_factory=lambda: _bool("OPEN_ACCESS", False))
    karthik_password: str | None = field(default_factory=lambda: _env("KARTHIK_PASSWORD"))
    anand_password: str | None = field(default_factory=lambda: _env("ANAND_PASSWORD"))
    family_password: str | None = field(default_factory=lambda: _env("FAMILY_PASSWORD"))

    @property
    def llm_active_provider(self) -> str:
        if self.llm_provider == "openai" and self.openai_api_key:
            return "openai"
        if self.llm_provider == "anthropic" and self.anthropic_api_key:
            return "anthropic"
        if self.llm_provider == "gemini" and self.gemini_api_key:
            return "gemini"
        if self.llm_provider == "auto":
            if self.gemini_api_key:
                return "gemini"
            if self.openai_api_key:
                return "openai"
            if self.anthropic_api_key:
                return "anthropic"
        return "rules"

    @property
    def email_configured(self) -> bool:
        """Can read the inbox (IMAP). The system must read the same address it sends from."""
        return bool(self.email_address and self.email_password)

    @property
    def can_send_email(self) -> bool:
        if self.email_provider == "resend":
            return bool(self.resend_api_key and (self.email_from or self.email_address))
        return self.email_configured

    @property
    def alpaca_configured(self) -> bool:
        return bool(self.alpaca_api_key and self.alpaca_secret_key)


settings = Settings()


def reload_settings() -> Settings:
    """Re-read the environment (used by tests)."""
    global settings
    settings = Settings()
    return settings
