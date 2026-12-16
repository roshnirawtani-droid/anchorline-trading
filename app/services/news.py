"""News collection from public sources.

Sources the system follows:
  * Alpaca news API (Benzinga wire) - company news tagged with tickers; free with the paper keys.
  * SEC EDGAR "current 8-K filings" feed - official company announcements to the regulator.
  * Finnhub general market news (optional, needs FINNHUB_API_KEY).
Every stored article keeps its original URL, source and publication time as evidence.
"""
from __future__ import annotations

import hashlib
import html
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy.orm import Session

from app import config
from app.audit import audit
from app.db import utcnow
from app.models import NewsArticle
from app.services.alpaca import parse_ts

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    return WS_RE.sub(" ", html.unescape(TAG_RE.sub(" ", text))).strip()


def headline_hash(headline: str) -> str:
    norm = re.sub(r"[^a-z0-9]+", " ", headline.lower()).strip()
    return hashlib.sha256(norm.encode()).hexdigest()


# ---------------------------------------------------------------- sources
def fetch_alpaca_news(client, since: datetime, max_pages: int = 4) -> list[dict]:
    items: list[dict] = []
    token = None
    for _ in range(max_pages):
        page = client.news(start=since, limit=50, page_token=token)
        for n in page.get("news", []):
            items.append(
                {
                    "provider": "alpaca",
                    "source_name": (n.get("source") or "alpaca").lower(),
                    "external_id": str(n["id"]),
                    "url": n.get("url") or "",
                    "headline": n.get("headline") or "",
                    "summary": strip_html(n.get("summary")),
                    "content": strip_html(n.get("content"))[:8000],
                    "symbols": [s.upper() for s in (n.get("symbols") or [])],
                    "published_at": parse_ts(n.get("created_at")) or utcnow(),
                }
            )
        token = page.get("next_page_token")
        if not token:
            break
    return items


SEC_FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include&start=0&count=100&output=atom"
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
ATOM = "{http://www.w3.org/2005/Atom}"
_cik_cache: dict = {"at": 0.0, "map": {}}


def _cik_to_ticker(http: httpx.Client) -> dict[int, str]:
    if _cik_cache["map"] and time.time() - _cik_cache["at"] < 86400:
        return _cik_cache["map"]
    r = http.get(SEC_TICKERS)
    r.raise_for_status()
    mapping: dict[int, str] = {}
    for row in r.json().values():
        mapping.setdefault(int(row["cik_str"]), row["ticker"].upper())
    _cik_cache.update(at=time.time(), map=mapping)
    return mapping


def parse_sec_feed(xml_text: str, cik_map: dict[int, str]) -> list[dict]:
    root = ET.fromstring(xml_text)
    items = []
    for entry in root.findall(f"{ATOM}entry"):
        title = entry.findtext(f"{ATOM}title") or ""
        m = re.search(r"^(\S+)\s+-\s+(.*?)\s+\((\d{10})\)", title)
        if not m:
            continue
        form, company, cik = m.group(1), m.group(2), int(m.group(3))
        if form not in {"8-K", "8-K/A"}:
            continue
        ticker = cik_map.get(cik)
        if not ticker:
            continue  # not a listed company we can trade
        link = entry.find(f"{ATOM}link")
        url = link.get("href") if link is not None else ""
        summary = strip_html(entry.findtext(f"{ATOM}summary"))
        items_found = re.findall(r"Item\s+(\d+\.\d+):?\s*([^I]*)", summary)
        item_text = "; ".join(f"Item {code}: {desc.strip()}" for code, desc in items_found) or summary
        items.append(
            {
                "provider": "sec",
                "source_name": "sec edgar 8-k",
                "external_id": entry.findtext(f"{ATOM}id") or url,
                "url": url,
                "headline": f"{company} files {form}: {item_text[:200]}",
                "summary": summary,
                "content": f"{company} ({ticker}) filed a Form {form} with the SEC. {item_text}",
                "symbols": [ticker],
                "published_at": parse_ts(entry.findtext(f"{ATOM}updated")) or utcnow(),
                "sec_items": [code for code, _ in items_found],
            }
        )
    return items


def fetch_sec_8k() -> list[dict]:
    s = config.settings
    headers = {"User-Agent": s.sec_user_agent, "Accept-Encoding": "gzip, deflate"}
    with httpx.Client(headers=headers, timeout=20.0) as http:
        cik_map = _cik_to_ticker(http)
        r = http.get(SEC_FEED)
        r.raise_for_status()
        return parse_sec_feed(r.text, cik_map)


def fetch_finnhub_general() -> list[dict]:
    s = config.settings
    if not s.finnhub_api_key:
        return []
    r = httpx.get("https://finnhub.io/api/v1/news", params={"category": "general", "token": s.finnhub_api_key}, timeout=20.0)
    r.raise_for_status()
    items = []
    for n in r.json():
        symbols = [x.strip().upper() for x in (n.get("related") or "").split(",") if x.strip()]
        items.append(
            {
                "provider": "finnhub",
                "source_name": (n.get("source") or "finnhub").lower(),
                "external_id": str(n.get("id")),
                "url": n.get("url") or "",
                "headline": n.get("headline") or "",
                "summary": strip_html(n.get("summary")),
                "content": strip_html(n.get("summary")),
                "symbols": symbols,
                "published_at": datetime.fromtimestamp(int(n.get("datetime", 0)), tz=timezone.utc).replace(tzinfo=None),
            }
        )
    return items


# ---------------------------------------------------------------- storage
def store_articles(db: Session, items: list[dict]) -> int:
    """Insert new articles, skipping exact duplicates and the same headline seen from another source."""
    added = 0
    recent_cutoff = utcnow() - timedelta(days=3)
    for it in items:
        if not it.get("headline") or not it.get("url"):
            continue
        exists = (
            db.query(NewsArticle.id)
            .filter(NewsArticle.provider == it["provider"], NewsArticle.external_id == it["external_id"])
            .first()
        )
        if exists:
            continue
        h = headline_hash(it["headline"])
        dup = (
            db.query(NewsArticle.id)
            .filter(NewsArticle.headline_hash == h, NewsArticle.fetched_at >= recent_cutoff)
            .first()
        )
        art = NewsArticle(
            provider=it["provider"],
            source_name=it["source_name"],
            external_id=it["external_id"],
            url=it["url"],
            headline=it["headline"][:1000],
            summary=it.get("summary", "")[:4000],
            content=it.get("content", "")[:8000],
            symbols=it.get("symbols", []),
            headline_hash=h,
            published_at=it["published_at"],
        )
        if dup:
            art.status = "filtered"
            art.filter_reason = f"duplicate of article #{dup[0]}"
        db.add(art)
        db.flush()
        added += 1
    return added


def ingest_all(db: Session, client) -> dict:
    """Pull every configured source. A failing source is logged and skipped, never fatal."""
    since = utcnow() - timedelta(hours=24)
    result: dict[str, object] = {}
    sources = [("alpaca", lambda: fetch_alpaca_news(client, since) if client else [])]
    if config.settings.enable_sec:
        sources.append(("sec", fetch_sec_8k))
    if config.settings.finnhub_api_key:
        sources.append(("finnhub", fetch_finnhub_general))
    for name, fn in sources:
        try:
            items = fn()
            result[name] = store_articles(db, items)
        except Exception as e:  # noqa: BLE001 - keep other sources running
            result[name] = f"error: {e}"
            audit(db, "system", "news_source_failed", "source", name, {"error": str(e)[:500]}, level="warning")
    return result
