"""Active trading rules: defaults, hard bounds, validation and change logging.

Karthik can change these by email. A change is applied only if the key is in RULE_SPECS
and the value passes validation inside the hard bounds below. Nothing here can switch the
system to live trading, enable margin or enable short selling: those are not rules at all.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.audit import audit
from app.db import utcnow
from app.models import RuleChangeLog, SystemRule

SECTORS = [
    "technology",
    "healthcare",
    "financials",
    "consumer_discretionary",
    "consumer_staples",
    "energy",
    "industrials",
    "materials",
    "utilities",
    "real_estate",
    "communication_services",
]

SECTOR_ALIASES = {
    "tech": "technology", "it": "technology", "information technology": "technology", "software": "technology",
    "semiconductors": "technology", "semis": "technology", "chips": "technology",
    "health": "healthcare", "health care": "healthcare", "pharma": "healthcare", "biotech": "healthcare",
    "pharmaceuticals": "healthcare", "biotechnology": "healthcare",
    "finance": "financials", "financial": "financials", "banks": "financials", "banking": "financials",
    "consumer discretionary": "consumer_discretionary", "retail": "consumer_discretionary", "autos": "consumer_discretionary",
    "consumer staples": "consumer_staples", "staples": "consumer_staples",
    "oil": "energy", "oil and gas": "energy", "oil & gas": "energy",
    "industrial": "industrials", "defense": "industrials", "aerospace": "industrials",
    "material": "materials", "mining": "materials", "chemicals": "materials",
    "utility": "utilities",
    "real estate": "real_estate", "reits": "real_estate", "reit": "real_estate",
    "communication services": "communication_services", "communications": "communication_services",
    "media": "communication_services", "telecom": "communication_services",
}

TICKER_RE = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")


@dataclass(frozen=True)
class RuleSpec:
    type: str  # bool | float | int | tickers | sectors
    default: Any
    description: str
    min: float | None = None
    max: float | None = None


RULE_SPECS: dict[str, RuleSpec] = {
    "buying_paused": RuleSpec("bool", False, "If true, no new positions are opened. Exits still run."),
    "trading_paused": RuleSpec("bool", False, "If true, no new entries and no take-profit sells; holding-period exits and stop-losses still run."),
    "max_position_pct": RuleSpec("float", 10.0, "Maximum share of portfolio equity in any one stock (%).", 0.5, 25.0),
    "target_position_pct": RuleSpec("float", 8.0, "Target size of a new position (% of equity), before scaling by confidence and source trust.", 0.5, 25.0),
    "min_cash_reserve_pct": RuleSpec("float", 5.0, "Cash that must always remain uninvested (% of equity). Our own reserve policy: the assignment sets no figure.", 2.0, 95.0),
    "max_open_positions": RuleSpec("int", 12, "Maximum number of positions open at once.", 1, 40),
    "max_new_trades_per_day": RuleSpec("int", 8, "Maximum new positions opened per trading day.", 0, 50),
    "max_holding_days": RuleSpec("int", 3, "Positions are sold before the close of this trading day (entry day = day 1).", 1, 10),
    "take_profit_pct": RuleSpec("float", 5.0, "Sell when a position is up this much (%).", 0.5, 100.0),
    "stop_loss_pct": RuleSpec("float", 3.0, "Sell when a position is down this much (%).", 0.5, 50.0),
    "min_confidence": RuleSpec("float", 0.6, "Low/medium boundary: below this AI confidence (0-1) there is no trade. From here up to high_confidence the proposal needs extra verification.", 0.0, 1.0),
    "high_confidence": RuleSpec("float", 0.7, "High-confidence tier: at or above this AI confidence (0-1) a proposal is eligible without extra verification.", 0.0, 1.0),
    "min_source_trust": RuleSpec("float", 0.35, "Minimum learned trust (0-1) of the news source.", 0.0, 1.0),
    "max_news_age_hours": RuleSpec("float", 18.0, "Ignore news older than this many hours.", 1.0, 96.0),
    "max_chase_pct": RuleSpec("float", 6.0, "Do not buy if the stock already moved more than this today (%).", 0.5, 50.0),
    "min_price": RuleSpec("float", 5.0, "Do not buy stocks priced below this (USD).", 0.0, 10000.0),
    "max_daily_loss_pct": RuleSpec("float", 3.0, "Stop opening positions if equity fell this much since yesterday's close (%).", 0.5, 50.0),
    "allowed_tickers": RuleSpec("tickers", [], "If not empty, only these tickers may be bought."),
    "blocked_tickers": RuleSpec("tickers", [], "These tickers may never be bought."),
    "allowed_sectors": RuleSpec("sectors", [], "If not empty, only these sectors may be bought."),
    "blocked_sectors": RuleSpec("sectors", [], "These sectors may never be bought."),
}


class RuleError(ValueError):
    pass


def normalise_sector(raw: str) -> str | None:
    s = raw.strip().lower().replace("-", " ")
    s = SECTOR_ALIASES.get(s, s).replace(" ", "_")
    return s if s in SECTORS else None


def validate_value(key: str, raw: Any) -> Any:
    """Return the cleaned value or raise RuleError with a human-readable reason."""
    spec = RULE_SPECS.get(key)
    if spec is None:
        raise RuleError(f"'{key}' is not a rule the system allows to be changed")
    if spec.type == "bool":
        if isinstance(raw, bool):
            return raw
        if str(raw).strip().lower() in {"true", "yes", "on", "1", "paused"}:
            return True
        if str(raw).strip().lower() in {"false", "no", "off", "0", "resumed", "resume"}:
            return False
        raise RuleError(f"{key} must be true or false, got {raw!r}")
    if spec.type in {"float", "int"}:
        try:
            text = str(raw).strip().rstrip("%").replace(",", "")
            value = float(text)
        except (TypeError, ValueError):
            raise RuleError(f"{key} must be a number, got {raw!r}") from None
        if spec.type == "int":
            if value != int(value):
                raise RuleError(f"{key} must be a whole number, got {raw!r}")
            value = int(value)
        if spec.min is not None and value < spec.min:
            raise RuleError(f"{key} = {value} is below the hard minimum of {spec.min}")
        if spec.max is not None and value > spec.max:
            raise RuleError(f"{key} = {value} is above the hard maximum of {spec.max}")
        return value
    if spec.type == "tickers":
        items = raw if isinstance(raw, list) else re.split(r"[,\s]+", str(raw))
        out: list[str] = []
        for item in items:
            t = str(item).strip().upper().lstrip("$")
            if not t:
                continue
            if not TICKER_RE.match(t):
                raise RuleError(f"'{item}' is not a valid US ticker symbol")
            if t not in out:
                out.append(t)
        return out
    if spec.type == "sectors":
        items = raw if isinstance(raw, list) else re.split(r"[,;]+", str(raw))
        out = []
        for item in items:
            if not str(item).strip():
                continue
            s = normalise_sector(str(item))
            if s is None:
                raise RuleError(f"'{item}' is not a recognised sector ({', '.join(SECTORS)})")
            if s not in out:
                out.append(s)
        return out
    raise RuleError(f"unsupported rule type for {key}")


def get_rules(db: Session) -> dict[str, Any]:
    rules = {k: spec.default for k, spec in RULE_SPECS.items()}
    for row in db.query(SystemRule).all():
        if row.key in rules:
            rules[row.key] = row.value.get("v")
    return rules


def apply_change(
    db: Session,
    key: str,
    raw_value: Any,
    changed_by: str,
    reason: str = "",
    op: str = "set",
    email_log_id: int | None = None,
) -> tuple[Any, Any]:
    """Validate and apply one change. Returns (old, new). Raises RuleError."""
    spec = RULE_SPECS.get(key)
    if spec is None:
        raise RuleError(f"'{key}' is not a rule the system allows to be changed")
    current = get_rules(db)[key]
    if op in {"add", "remove"}:
        if spec.type not in {"tickers", "sectors"}:
            raise RuleError(f"'{op}' only applies to list rules, not {key}")
        items = validate_value(key, raw_value)
        if op == "add":
            new = list(current) + [i for i in items if i not in current]
        else:
            new = [i for i in current if i not in items]
    elif op == "set":
        new = validate_value(key, raw_value)
    else:
        raise RuleError(f"unknown operation '{op}'")

    if new == current:
        return current, new

    row = db.get(SystemRule, key)
    if row is None:
        row = SystemRule(key=key, value={"v": new}, updated_by=changed_by)
        db.add(row)
    else:
        row.value = {"v": new}
        row.updated_by = changed_by
        row.updated_at = utcnow()
    db.add(
        RuleChangeLog(
            key=key,
            old_value={"v": current},
            new_value={"v": new},
            changed_by=changed_by,
            email_log_id=email_log_id,
            reason=reason,
        )
    )
    audit(db, changed_by, "rule_changed", "rule", key, {"old": current, "new": new, "reason": reason, "email_log_id": email_log_id})
    db.flush()
    return current, new
