"""Automatic settlement recovery with a rolled-back PostgreSQL connection."""

from contextlib import nullcontext
from datetime import date, datetime, time
from unittest.mock import Mock

import pytest

from app import clock, jobs, market
from app.constants import ORDER_EXPIRED, ORDER_FILLED, ORDER_PENDING, SIDE_SELL
from app.db import connect_direct
from app.services.settlement import SettleResult
from app.services import admin_service, order_service
from crawler import prices
from test_orders import add_bar, hold, place

FRI = date(2099, 11, 27)
MON = date(2099, 11, 30)
TUE = date(2099, 12, 1)


def at(d, hour):
    return datetime.combine(d, time(hour))


def insert_price(conn, d):
    conn.execute(
        """INSERT INTO daily_price (security_id, trade_date, open_price, high_price, low_price, close_price, volume)
           VALUES ('TSTJOB', %s, 100, 100, 100, 100, 1000)""", (d,),
    )


def insert_pending(conn, d):
    uid = conn.execute(
        "INSERT INTO users (user_name, password_hash, email, role) VALUES (%s, %s, %s, 'User') RETURNING user_id",
        ("settlement_test", "x" * 60, "settlement-test@example.test"),
    ).fetchone()["user_id"]
    conn.execute("INSERT INTO account (user_id, available_cash) VALUES (%s, 1000000)", (uid,))
    return conn.execute(
        """INSERT INTO orders (user_id, security_id, side, price, quantity, submit_time, belong_date)
           VALUES (%s, 'TSTJOB', '買', 100, 1, %s, %s) RETURNING order_uid""", (uid, at(d, 14), d),
    ).fetchone()["order_uid"]


@pytest.fixture
def db(conn, monkeypatch):
    monkeypatch.setattr(jobs, "connection", lambda: nullcontext(conn))
    monkeypatch.setattr(clock, "now", lambda: at(MON, 15))
    for d in (FRI, MON, TUE):
        conn.execute("INSERT INTO trading_calendar VALUES (%s, true)", (d,))
    conn.execute("INSERT INTO security (security_id, security_name, category_id) VALUES ('TSTJOB', '測試股', 1)")
    insert_price(conn, FRI)
    return conn


def test_catch_up_finds_missing_prices_between_imported_days(db):
    insert_price(db, TUE)
    assert jobs._due_days(db, at(TUE, 16)) == [MON]


def test_empty_market_data_never_starts_settlement(db, monkeypatch):
    settle = Mock()
    monkeypatch.setattr(jobs.settlement, "settle_day", settle)
    monkeypatch.setattr(prices, "fetch_mi_index", lambda _day: {"stat": "no prices"})

    with pytest.raises(RuntimeError, match="2099-11-30"):
        jobs.catch_up()
    assert jobs._due_days(db, at(MON, 16)) == [MON]
    assert not market.market_status(db, at(MON, 16)).can_place_order
    status = market.market_status(db, at(TUE, 9))
    assert status.can_place_order
    assert status.order_belong_date == TUE
    settle.assert_not_called()

    insert_price(db, MON)
    jobs.catch_up()
    assert market.order_belong_date(db, at(MON, 16)) == TUE
    settle.assert_not_called()


def test_catch_up_retries_failed_or_incomplete_settlement_without_refetching(db, monkeypatch):
    insert_price(db, MON)
    pending = insert_pending(db, MON)
    fetch = Mock(side_effect=AssertionError("already imported"))
    monkeypatch.setattr(prices, "import_daily_prices", fetch)
    settle = Mock(side_effect=[RuntimeError("temporary failure"), SettleResult(0, 0)])
    monkeypatch.setattr(jobs.settlement, "settle_day", settle)

    for _ in range(2):
        with pytest.raises(RuntimeError, match="2099-11-30"):
            jobs.catch_up()
        assert jobs._due_days(db, at(MON, 16)) == [MON]
        assert not market.market_status(db, at(MON, 16)).can_place_order
        status = market.market_status(db, at(TUE, 9))
        assert status.can_place_order
        assert status.order_belong_date == TUE
    assert settle.call_count == 2

    def settle_pending(conn, _day):
        conn.execute("UPDATE orders SET status = %s WHERE order_uid = %s", (ORDER_EXPIRED, pending))
        return SettleResult(0, 1)

    monkeypatch.setattr(jobs.settlement, "settle_day", Mock(side_effect=settle_pending))
    jobs.catch_up()
    jobs.catch_up()
    jobs.settlement.settle_day.assert_called_once_with(db, MON)
    assert jobs._due_days(db, at(MON, 16)) == []
    assert market.order_belong_date(db, at(MON, 16)) == TUE
    fetch.assert_not_called()


def test_catch_up_continues_to_next_date_after_failure(db, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: at(TUE, 16))
    run = Mock(side_effect=[RuntimeError("temporary failure"), None])
    monkeypatch.setattr(jobs, "run_for_date", run)

    with pytest.raises(RuntimeError, match="2099-11-30"):
        jobs.catch_up()
    assert [call.args[0] for call in run.call_args_list] == [MON, TUE]


@pytest.mark.parametrize("already_closed", [False, True])
def test_overdue_sell_orders_on_closed_day_settle_on_next_trading_day(
    tdb, make_conn, monkeypatch, already_closed
):
    sunday, monday, tuesday = (date(2031, 1, day) for day in (5, 6, 7))
    monkeypatch.setattr(jobs, "connection", make_conn)
    tdb.execute("UPDATE trading_calendar SET is_trading_day = true WHERE calendar_date = %s", (sunday,))
    add_bar(tdb)
    add_bar(tdb, day=monday)
    hold(tdb, 20)
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 4, 22))
    sells = [place(tdb, SIDE_SELL), place(tdb, SIDE_SELL)]
    assert all(order["belong_date"] == monday for order in sells)
    # Reproduce legacy assignments created before weekends were fixed.
    tdb.execute("UPDATE orders SET belong_date = %s", (sunday,))
    admin_service.upsert_calendar_day(tdb, tuesday, True)

    monkeypatch.setattr(clock, "now", lambda: at(tuesday, 9))
    future_order = place(tdb)
    if already_closed:
        tdb.execute("UPDATE trading_calendar SET is_trading_day = false WHERE calendar_date = %s", (sunday,))

    jobs.catch_up()
    orders = {row["order_uid"]: row for row in order_service.list_orders(tdb, 1)}
    for sell in sells:
        assert orders[sell["order_uid"]]["belong_date"] == monday
        assert orders[sell["order_uid"]]["status"] == ORDER_FILLED
    assert orders[future_order["order_uid"]]["status"] == ORDER_PENDING


def test_concurrent_worker_cannot_lock_same_day(db, monkeypatch):
    fetch = Mock()
    monkeypatch.setattr(prices, "import_daily_prices", fetch)
    lock = (jobs.SETTLEMENT_LOCK_NAMESPACE, MON.toordinal())
    with connect_direct() as other:
        other.execute("SELECT pg_advisory_lock(%s, %s)", lock)
        jobs.run_for_date(MON)

    fetch.assert_not_called()
