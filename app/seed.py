"""First-start data: the 14 families, their allocations, and dashboard logins."""
from __future__ import annotations

import logging
import secrets

from sqlalchemy.orm import Session

from app import config
from app.auth import hash_password
from app.models import Family, User

log = logging.getLogger("anchorline")

# Share of the pooled $100,000 pilot portfolio held for each family (sums to 100%).
FAMILY_ALLOCATIONS = [10, 9, 8, 8, 7, 7, 7, 7, 7, 6, 6, 6, 6, 6]


def _password(value: str | None, who: str) -> str:
    if value:
        return value
    pw = secrets.token_urlsafe(10)
    log.warning("No password set for %s; generated one-time password: %s (set it in the environment to keep it stable)", who, pw)
    return pw


def seed(db: Session) -> None:
    s = config.settings
    if db.query(Family).count() == 0:
        assert abs(sum(FAMILY_ALLOCATIONS) - 100) < 1e-9
        for i, pct in enumerate(FAMILY_ALLOCATIONS, 1):
            db.add(Family(id=i, name=f"Family {i:02d}", contact_name=f"Point of contact, Family {i:02d}", allocation_pct=pct))
        db.flush()
    if db.query(User).count() == 0:
        db.add(User(username="karthik", password_hash=hash_password(_password(s.karthik_password, "karthik")), role="karthik"))
        db.add(User(username="anand", password_hash=hash_password(_password(s.anand_password, "anand")), role="anand"))
        fam_pw = _password(s.family_password, "family01..family14")
        for fam in db.query(Family).order_by(Family.id).all():
            db.add(User(username=f"family{fam.id:02d}", password_hash=hash_password(fam_pw), role="family", family_id=fam.id))
        db.flush()
        return
    # Passwords set in the environment always win, so they can be added or rotated after the first start.
    from app.auth import verify_password

    for user in db.query(User).all():
        wanted = {"karthik": s.karthik_password, "anand": s.anand_password, "family": s.family_password}[user.role]
        if wanted and not verify_password(wanted, user.password_hash):
            user.password_hash = hash_password(wanted)
