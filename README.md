# Anchorline Capital: AI news-driven paper-trading pilot

An autonomous system that reads public company news and SEC filings, has an AI model propose trades
with written reasons, runs every proposal through a deterministic risk engine, places approved orders
in an **Alpaca paper account** (no real money), sells every position within three trading days, emails
Karthik a pre-market report each day, takes rule changes from Karthik by email, and shows three
dashboards (Karthik, family, Mr Anand).

This is a learning exercise. Nothing here is investment advice.

## How the brief maps to the build

| Requirement (assignment PDF) | Where it is handled |
|---|---|
| Runs on its own for the whole pilot (14 to 18 Dec 2026) | `app/scheduler.py`: APScheduler jobs inside the web process, on an always-on host |
| Every position opened because of a specific news event | `NewsArticle → AIAnalysis → TradeSignal → Order → Trade` chain; risk check `evidence` |
| Sold within three trading days | `market_calendar.holding_deadline` (Alpaca trading calendar: weekends and holidays); `monitor_positions` force-sells 15 min before the close of day 3 |
| No stock above 10% of the portfolio | risk check `position_cap` sizes under the cap; monitor **trims** a position that grows above it |
| Never run out of cash | sizing uses `cash` (never margin buying power) minus a 5% reserve minus pending orders, plus a 2% slippage buffer |
| At least 20 completed trades, but no forced trades | up to 8 new trades a day plus take-profit and stop-loss exits recycle capital; weak proposals are rejected and the reason is logged |
| Written, checkable reason for every trade, with the news link | stored on the signal and shown on Karthik's dashboard and in the daily email |
| System picks its sources and how far to trust each | Alpaca/Benzinga news, SEC EDGAR 8-K feed, optional Finnhub; `services/learning.py` scores each source after each closed trade |
| Learn from closed trades so a source that keeps leading it wrong counts for less | trust = smoothed win rate ± average return; low trust shrinks position size and, below `min_source_trust`, blocks the source |
| Follow Karthik's emailed change of conditions | `services/instructions.py`: sender check (address plus SPF/DKIM/DMARC), AI or regex parsing, validation against hard bounds, applied and logged, confirmation reply |
| Other emails may arrive | unauthorised senders are logged and ignored; Karthik's questions get a status reply; vague requests get a clarification request, not a guess |
| Evening email before the US open, including quiet days | `services/report.py`, sent 08:40 ET (19:10 IST) Mon to Fri; a no-trade day states why |
| Dashboard: Karthik (everything plus daily running cost), family (own share only), Anand (summary) | `app/web.py` plus `app/templates/`; roles are enforced on the server |
| Paper account only | `AlpacaClient` refuses any base URL that is not `paper-api.alpaca.markets` |

## Architecture

One FastAPI application (a modular monolith): it serves the dashboards and runs the scheduler.
One database (PostgreSQL in production, SQLite locally). No microservices, queues or extra services.

```
news sources ──> ingest ──> AI analysis ──> trade proposal ──> RISK ENGINE (Python, deterministic)
  Alpaca/Benzinga   dedupe     ticker, event,        signal                │ approved only
  SEC EDGAR 8-K     store      sentiment, reasoning                        v
  Finnhub (opt.)    evidence                                 Alpaca PAPER order (idempotent client_order_id)
                                                                           │
            position monitor (3-day deadline, stop-loss, take-profit, cap trim, news exits)
                                                                           │
   source-trust learning <── closed trade ──> daily email + 3 dashboards + audit log
                         Karthik's email ──> validate ──> rules (logged)
```

The AI never places an order. It only proposes, and its output is validated: the ticker must be one
the article is tagged with, every field must be in range, and a buy needs positive sentiment and
written reasoning. Then **every** proposal goes through the same checks: evidence, pause flags,
market open, tradable asset, allowed/blocked tickers and sectors, confidence, source trust, news age,
minimum price, not chasing a move, no duplicate position, position count, daily trade limit,
daily-loss breaker, time left before the forced exit, the per-stock cap, and cash. All checks and
their results are stored with the signal.

### Order safety
* Each order gets a deterministic `client_order_id` (`anc-s{signal}-entry`, `anc-t{trade}-exit-{n}`).
* On a timeout the order is **looked up**, never resent. An order of unknown status blocks new orders for that trade.
* Orders sync every minute; positions are reconciled against Alpaca every 15 minutes, and differences are logged.
* If news, AI or broker data fail, no new positions open, but deadline exits keep running.

### Rules Karthik can change by email
`buying_paused`, `trading_paused`, `max_position_pct`, `target_position_pct`, `min_cash_reserve_pct`,
`max_open_positions`, `max_new_trades_per_day`, `max_holding_days`, `take_profit_pct`, `stop_loss_pct`,
`min_confidence`, `min_source_trust`, `max_news_age_hours`, `max_chase_pct`, `min_price`,
`max_daily_loss_pct`, `allowed_tickers`, `blocked_tickers`, `allowed_sectors`, `blocked_sectors`,
plus actions *close all* and *close one stock*. Each rule has hard bounds (see `app/rules.py`).
Live trading, margin and short selling are not rules, so no email can switch them on.

Example emails it understands: "Reduce the maximum allocation per stock to 5%", "Pause buying",
"Do not buy TSLA", "Only trade technology and healthcare", "Use a 2% stop loss", "Sell everything".

### Family view
The 14 families share one pooled $100,000 paper portfolio, split by allocation (see `app/seed.py`:
10, 9, 8, 8, 7, 7, 7, 7, 7, 6, 6, 6, 6, 6 %). A family's view is its allocation multiplied by the
pooled portfolio. A family login can only reach its own family: the server returns 403 for any other
family ID (tested in `tests/test_access.py`).

## Run locally

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env      # then fill in the keys
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```
Open http://localhost:8000 and sign in as `karthik`, `anand` or `family01` to `family14`
(passwords from `.env`; if empty, random ones are printed in the server log on first start).

Run the tests (37 tests: risk rules, calendar, email instructions, full pipeline with a fake broker,
family isolation):
```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Karthik can trigger any job by hand for a demo: `POST /api/jobs/{name}/run` while signed in
(`ingest_news`, `analyse_news`, `trading_cycle`, `sync_orders`, `monitor_positions`, `reconcile`,
`snapshot`, `check_inbox`, `daily_report`).

## Deploy (Render)

1. Push this folder to a GitHub repository.
2. In Render, choose **New → Blueprint** and pick the repository; `render.yaml` creates the web service and the database.
3. Fill in the secret environment variables (Alpaca paper keys, OpenAI key, email address and App Password, `SEC_USER_AGENT`, `PUBLIC_BASE_URL`, the three dashboard passwords).
4. Keep the web service on an **always-on plan with one instance**. Free web services sleep when idle, which would stop trading and emails.
5. Open `/health` to confirm it is up, then sign in and check the System section on Karthik's dashboard.

### Email setup (Gmail)
Create a dedicated Gmail account for the system, turn on 2-step verification, create an **App Password**
and use it as `EMAIL_PASSWORD`. IMAP is on by default in Gmail. Only `AUTHORIZED_INSTRUCTION_SENDERS`
can change rules, and Gmail's `Authentication-Results` header must show SPF or DKIM passing.

## Schedule (New York time; IST = ET + 10:30 in December)

| Job | When |
|---|---|
| News collection | every 5 min |
| AI analysis | every 5 min (offset 2 min) |
| Trading cycle | every 5 min, 09:00 to 15:59, Mon to Fri (acts only while the market is open) |
| Position monitor | every 2 min, 09:00 to 16:59, Mon to Fri |
| Order sync | every minute |
| Reconciliation | every 15 min during market hours |
| Portfolio snapshot | every 15 min in market hours, plus 08:30 |
| Inbox check | every 3 min |
| Daily report | 08:40 ET = 19:10 IST, Mon to Fri |
| Hosting cost entry | 00:05 daily |

## Submission checklist
- [ ] Live dashboard URL (Render) opens, and a login for the assessors is provided
- [ ] GitHub repository URL
- [ ] Alpaca **paper** key pair entered in the faculty form
- [ ] System email address (sends reports and reads instructions)
- [ ] Daily report arriving at squad_1@pg27.mesaschool.co
- [ ] Orders, positions and fills visible in the Alpaca paper account

## Known limits
* The family split is pro rata on one pooled account, not 14 separate brokerage accounts.
* Sector rules rely on the AI's sector label for each stock.
* Without an AI key the system falls back to a keyword analyser (it still trades, with low confidence); set a key for the pilot.
* Market orders on the free IEX data feed: fills are at real Alpaca paper prices, but reference prices can lag slightly.
