"""Automatic settlement recovery with a rolled-back PostgreSQL connection."""

from contextlib import nullcontext
from datetime import date, datetime
from unittest.mock import Mock

import pytest

from app import clock, jobs, market
from app.constants import ORDER_EXPIRED, RUN_DONE, RUN_FAILED, RUN_RUNNING
from app.db import connect_direct
from crawler import prices

FRI = date(2099, 11, 27)
MON = date(2099, 11, 30)
TUE = date(2099, 12, 1)


def at(d, hour):
    return datetime.combine(d, datetime.min.time()).replace(hour=hour)


def insert_price(conn, d):
    conn.execute(
        """
        INSERT INTO daily_price (security_id, trade_date, open_price, high_price, low_price, close_price, volume)
        VALUES ('TSTJOB', %s, 100, 100, 100, 100, 1000)
        """,
        (d,),
    )


@pytest.fixture
def db(conn, monkeypatch):
    monkeypatch.setattr(jobs, "connection", lambda: nullcontext(conn))
    monkeypatch.setattr(clock, "now", lambda: at(MON, 15))
    for d in (FRI, MON, TUE):
        conn.execute("INSERT INTO trading_calendar VALUES (%s, true)", (d,))
    conn.execute("INSERT INTO security (security_id, security_name, category_id) VALUES ('TSTJOB', '測試股', 1)")
    insert_price(conn, FRI)
    return conn


def run_record(conn, d):
    return conn.execute("SELECT * FROM settlement_run WHERE trade_date = %s", (d,)).fetchone()


def test_catch_up_finds_hole_before_first_recorded_run(db):
    insert_price(db, TUE)
    db.execute("INSERT INTO settlement_run (trade_date, status, started_at) VALUES (%s, %s, %s)",
               (TUE, RUN_DONE, at(TUE, 15)))

    assert jobs._due_days(db, at(TUE, 16)) == [MON]


def test_catch_up_retries_failure_with_prices_already_imported(db, monkeypatch):
    insert_price(db, MON)
    fetch = Mock(side_effect=AssertionError("already imported"))
    settle = Mock(side_effect=[RuntimeError("temporary failure"), None])
    monkeypatch.setattr(prices, "import_daily_prices", fetch)
    monkeypatch.setattr(jobs.settlement, "settle_day", settle)

    jobs.run_for_date(MON)
    assert run_record(db, MON)["status"] == RUN_FAILED
    assert not market.market_status(db, at(MON, 16)).can_place_order
    assert not market.market_status(db, at(TUE, 9)).can_place_order

    jobs.catch_up()
    jobs.catch_up()
    assert run_record(db, MON)["status"] == RUN_DONE
    assert run_record(db, MON)["price_rows"] == 1
    assert market.order_belong_date(db, at(MON, 16)) == TUE
    assert settle.call_count == 2
    fetch.assert_not_called()


def test_empty_market_data_never_starts_settlement(db, monkeypatch):
    settle = Mock()
    monkeypatch.setattr(jobs.settlement, "settle_day", settle)
    monkeypatch.setattr(prices, "fetch_mi_index", lambda _day: {"stat": "no prices"})
    # An older version recorded this as complete even though the date had no prices.
    db.execute("INSERT INTO settlement_run (trade_date, status, started_at) VALUES (%s, %s, %s)",
               (MON, RUN_DONE, at(MON, 15)))

    jobs.catch_up()
    record = run_record(db, MON)
    assert record["status"] == RUN_FAILED
    assert record["price_rows"] == 0
    assert "行情匯入失敗" in record["message"]
    assert market.market_status(db, at(MON, 16)).phase == market.SETTLING
    settle.assert_not_called()

    insert_price(db, MON)
    jobs.catch_up()
    assert run_record(db, MON)["status"] == RUN_DONE
    settle.assert_called_once_with(db, MON)


def test_catch_up_resumes_orphaned_run_and_checks_pending_orders(db, monkeypatch):
    insert_price(db, MON)
    db.execute("INSERT INTO settlement_run (trade_date, status, started_at) VALUES (%s, %s, %s)",
               (MON, RUN_RUNNING, at(MON, 15)))
    uid = db.execute(
        "INSERT INTO users (user_name, password_hash, email, role) VALUES (%s, %s, %s, 'User') RETURNING user_id",
        ("settlement_test", "x" * 60, "settlement-test@example.test"),
    ).fetchone()["user_id"]
    db.execute("INSERT INTO account (user_id, available_cash) VALUES (%s, 1000000)", (uid,))
    pending = db.execute(
        """
        INSERT INTO orders (user_id, security_id, side, price, quantity, submit_time, belong_date)
        VALUES (%s, 'TSTJOB', '買', 100, 1, %s, %s) RETURNING order_uid
        """,
        (uid, at(MON, 14), MON),
    ).fetchone()["order_uid"]
    monkeypatch.setattr(jobs.settlement, "settle_day", Mock())
    jobs.catch_up()
    assert run_record(db, MON)["status"] == RUN_FAILED
    assert "1 筆待成交" in run_record(db, MON)["message"]

    def settle(conn, _day):
        conn.execute("UPDATE orders SET status = %s WHERE order_uid = %s", (ORDER_EXPIRED, pending))

    monkeypatch.setattr(jobs.settlement, "settle_day", settle)
    jobs.catch_up()
    assert run_record(db, MON)["status"] == RUN_DONE
    assert run_record(db, MON)["expired_count"] == 1


def test_concurrent_worker_cannot_claim_same_day(db, monkeypatch):
    settle = Mock()
    monkeypatch.setattr(jobs.settlement, "settle_day", settle)
    lock = (jobs.SETTLEMENT_LOCK_NAMESPACE, MON.toordinal())
    with connect_direct() as other:
        other.execute("SELECT pg_advisory_lock(%s, %s)", lock)
        jobs.run_for_date(MON)

    assert run_record(db, MON) is None
    settle.assert_not_called()
