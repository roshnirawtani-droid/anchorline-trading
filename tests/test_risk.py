from datetime import datetime, timedelta

from app.risk import RiskContext, evaluate_buy
from app.rules import RULE_SPECS

NOW = datetime(2026, 12, 16, 16, 0)


def rules(**over):
    r = {k: s.default for k, s in RULE_SPECS.items()}
    r.update(over)
    return r


def ctx(**over):
    base = dict(
        rules=rules(), now=NOW, ticker="AAPL", confidence=0.8, source_trust=0.6, sector="technology",
        has_evidence=True, news_published_at=NOW - timedelta(hours=2), price=200.0, move_pct=1.0,
        asset_tradable=True, market_open=True, equity=100000.0, cash=100000.0, last_equity=100000.0,
        deadline_if_opened=NOW + timedelta(days=2),
    )
    base.update(over)
    return RiskContext(**base)


def failed(dec):
    return {c["name"] for c in dec.checks if not c["passed"]}


def test_good_proposal_is_approved_and_sized_under_cap():
    dec = evaluate_buy(ctx())
    assert dec.approved, dec.reasons
    assert dec.notional <= 10000
    assert dec.qty == int(dec.notional // 200)


def test_never_exceeds_ten_percent_even_with_existing_holding_value():
    dec = evaluate_buy(ctx(rules=rules(target_position_pct=25, max_position_pct=10)))
    assert dec.notional <= 100000 * 0.10


def test_lower_cap_from_karthik_is_enforced():
    dec = evaluate_buy(ctx(rules=rules(max_position_pct=3)))
    assert dec.approved and dec.notional <= 3000


def test_cash_reserve_and_pending_orders_limit_size():
    dec = evaluate_buy(ctx(cash=9000.0, pending_buy_notional=3000.0))
    # spendable = 9000 - 3000 - 5000 reserve = 1000 -> at most 4 shares at $200 with slippage buffer
    assert dec.approved and dec.qty <= 4


def test_no_cash_rejects():
    dec = evaluate_buy(ctx(cash=4000.0))
    assert not dec.approved and "cash_available" in failed(dec)
    assert dec.retryable


def test_ai_confidence_cannot_override_rules():
    dec = evaluate_buy(ctx(confidence=0.99, rules=rules(buying_paused=True)))
    assert not dec.approved and "buying_not_paused" in failed(dec)


def test_blocked_and_allowed_tickers_and_sectors():
    assert "ticker_permitted" in failed(evaluate_buy(ctx(rules=rules(blocked_tickers=["AAPL"]))))
    assert "ticker_permitted" in failed(evaluate_buy(ctx(rules=rules(allowed_tickers=["MSFT"]))))
    assert "sector_permitted" in failed(evaluate_buy(ctx(rules=rules(blocked_sectors=["technology"]))))
    assert "sector_permitted" in failed(evaluate_buy(ctx(rules=rules(allowed_sectors=["energy"]))))


def test_low_confidence_low_trust_stale_chasing_are_rejected():
    assert "min_confidence" in failed(evaluate_buy(ctx(confidence=0.5)))
    assert "min_source_trust" in failed(evaluate_buy(ctx(source_trust=0.2)))
    assert "news_fresh" in failed(evaluate_buy(ctx(news_published_at=NOW - timedelta(hours=30))))
    assert "not_chasing" in failed(evaluate_buy(ctx(move_pct=12.0)))


def test_missing_evidence_rejected_and_not_retryable():
    dec = evaluate_buy(ctx(has_evidence=False))
    assert not dec.approved and not dec.retryable


def test_duplicate_position_rejected():
    assert "no_existing_position" in failed(evaluate_buy(ctx(positions_value={"AAPL": 5000.0})))
    assert "no_existing_position" in failed(evaluate_buy(ctx(pending_tickers={"AAPL"})))


def test_daily_loss_breaker():
    assert "daily_loss_breaker" in failed(evaluate_buy(ctx(equity=96000.0, last_equity=100000.0, cash=96000.0)))


def test_too_close_to_deadline():
    assert "time_before_deadline" in failed(evaluate_buy(ctx(deadline_if_opened=NOW + timedelta(minutes=30))))
