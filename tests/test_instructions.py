from app.models import RuleChangeLog
from app.rules import get_rules
from app.services.instructions import check_sender, parse_fallback, process_message

GOOD_AUTH = ["mx.google.com; dkim=pass header.i=@pg27.mesaschool.co; spf=pass smtp.mailfrom=squad_1@pg27.mesaschool.co; dmarc=pass"]


def msg(body, subject="Change to pilot conditions", sender="squad_1@pg27.mesaschool.co", auth=None, mid="<m1@x>"):
    return {"message_id": mid, "from": sender, "from_addr": sender, "subject": subject, "body": body,
            "auth_results": GOOD_AUTH if auth is None else auth}


def keys(parsed):
    return {(c["key"], str(c["value"])) for c in parsed["changes"]}


def test_parse_common_instructions():
    assert ("max_position_pct", "5.0") in keys(parse_fallback("", "Please reduce the maximum allocation per stock to 5% from now on."))
    assert ("max_position_pct", "7.0") in keys(parse_fallback("", "No single stock may be more than 7% of the portfolio."))
    assert ("buying_paused", "True") in keys(parse_fallback("", "Pause buying until further notice."))
    assert ("blocked_tickers", "['TSLA']") in keys(parse_fallback("", "Do not buy TSLA anymore."))
    assert ("stop_loss_pct", "2.0") in keys(parse_fallback("", "Use a stop loss of 2%."))
    sec = parse_fallback("", "Only trade technology and healthcare stocks.")["changes"]
    assert sec[0]["key"] == "allowed_sectors" and set(sec[0]["value"]) == {"technology", "healthcare"}
    p = parse_fallback("", "Sell everything today.")
    assert p["actions"] and p["actions"][0]["action"] == "close_all"


def test_vague_instruction_is_flagged_not_guessed():
    p = parse_fallback("", "Please be more careful with risk this week.")
    assert p["ambiguous"] and not p["changes"]


def test_sender_must_be_authorised_and_verified():
    assert check_sender(msg("x"))[0]
    assert not check_sender(msg("x", sender="attacker@example.com"))[0]
    assert not check_sender(msg("x", auth=["mx.google.com; dkim=fail; spf=fail; dmarc=fail"]))[0]
    assert not check_sender(msg("x", auth=[]))[0]


def test_valid_instruction_applied_and_logged(db):
    log = process_message(db, msg("Please reduce the max allocation per stock to 5%."))
    assert log.status == "applied"
    assert get_rules(db)["max_position_pct"] == 5.0
    change = db.query(RuleChangeLog).one()
    assert change.old_value == {"v": 10.0} and change.new_value == {"v": 5.0} and change.email_log_id == log.id
    # an outgoing confirmation is logged (it fails to send here because SMTP isn't configured)
    from app.models import EmailLog

    assert db.query(EmailLog).filter(EmailLog.direction == "out", EmailLog.kind == "reply").count() == 1


def test_out_of_bounds_value_rejected(db):
    log = process_message(db, msg("Max allocation per stock 80%.", mid="<m2@x>"))
    assert log.status == "rejected"
    assert get_rules(db)["max_position_pct"] == 10.0


def test_spoofed_sender_ignored(db):
    log = process_message(db, msg("Pause buying.", sender="someone@evil.test", mid="<m3@x>"))
    assert log.status == "ignored" and not log.authorized
    assert get_rules(db)["buying_paused"] is False


def test_same_email_processed_once(db):
    process_message(db, msg("Pause buying.", mid="<dup@x>"))
    process_message(db, msg("Pause buying.", mid="<dup@x>"))
    assert db.query(RuleChangeLog).count() == 1


def test_quoted_history_not_reapplied(db):
    body = "Thanks, noted.\n\nOn Mon, 14 Dec 2026, Bot wrote:\n> Pause buying."
    log = process_message(db, msg(body, mid="<q@x>"))
    assert get_rules(db)["buying_paused"] is False
    assert log.status == "answered"
