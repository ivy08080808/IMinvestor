"""Exercise lock ordering with separate committed PostgreSQL connections."""

from concurrent.futures import Future
from datetime import date, datetime
from decimal import Decimal
from threading import Barrier, Thread

from app import clock, fees
from app.constants import ACCOUNT_FROZEN, ORDER_CANCELLED, ORDER_FILLED, ORDER_PENDING, SIDE_SELL
from app.errors import AppError
from app.services import admin_service, order_service, settlement
from test_orders import FRI, MON, add_bar, hold, place


def compete(make_conn, *actions):
    """Release all workers together, return domain errors and propagate failures."""
    barrier = Barrier(len(actions), timeout=5)

    def run(action, result):
        try:
            with make_conn() as conn:
                barrier.wait()
                outcome = action(conn)
        except AppError as exc:
            result.set_result(exc.code)
        except BaseException as exc:
            result.set_exception(exc)
        else:
            result.set_result(outcome)

    results = [Future() for _ in actions]
    workers = [Thread(target=run, args=(action, result)) for action, result in zip(actions, results)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)
    return [result.result(timeout=0) for result in results]


def test_concurrent_sells_cannot_over_reserve_shares(tdb, make_conn):
    hold(tdb, qty=1000)

    def sell(conn):
        return place(conn, SIDE_SELL, qty=600)["status"]

    assert sorted(compete(make_conn, sell, sell)) == sorted([ORDER_PENDING, "INSUFFICIENT_SHARES"])
    assert tdb.execute("SELECT frozen_quantity FROM holding").fetchone()["frozen_quantity"] == 600


def test_concurrent_buys_cannot_over_reserve_cash(tdb, make_conn):
    need = fees.buy_freeze_amount(Decimal("100"), 10)
    tdb.execute("UPDATE account SET available_cash = %s", (3 * need,))

    def buy(conn):
        return place(conn)["status"]

    outcomes = compete(make_conn, *([buy] * 10))
    assert outcomes.count(ORDER_PENDING) == 3
    assert outcomes.count("INSUFFICIENT_CASH") == 7
    assert tdb.execute("SELECT available_cash, frozen_cash FROM account").fetchone() == {
        "available_cash": 0, "frozen_cash": 3 * need,
    }


def test_cancel_and_settlement_finish_each_order_once(tdb, make_conn):
    add_bar(tdb)

    def settle(conn):
        return settlement.settle_day(conn, FRI)

    for _ in range(30):
        order_uid = place(tdb)["order_uid"]

        def cancel(conn):
            return order_service.cancel_order(conn, 1, order_uid)["status"]

        cancelled, result = compete(make_conn, cancel, settle)
        row = tdb.execute(
            """SELECT o.status, t.trade_uid FROM orders o LEFT JOIN trade t USING (order_uid)
               WHERE o.order_uid = %s""",
            (order_uid,),
        ).fetchone()
        if cancelled == ORDER_CANCELLED:
            assert result == settlement.SettleResult(0, 0)
            assert row == {"status": ORDER_CANCELLED, "trade_uid": None}
        else:
            assert cancelled == "NOT_CANCELLABLE"
            assert result == settlement.SettleResult(1, 0)
            assert row["status"] == ORDER_FILLED and row["trade_uid"] is not None
        assert tdb.execute("SELECT frozen_cash FROM account").fetchone()["frozen_cash"] == 0


def test_freeze_and_placement_share_the_account_lock(tdb, make_conn):
    def freeze(conn):
        return admin_service.set_account_status(conn, 1, ACCOUNT_FROZEN)["status"]

    def buy(conn):
        return place(conn)["status"]

    frozen, placed = compete(make_conn, freeze, buy)
    assert frozen == ACCOUNT_FROZEN
    assert placed in (ORDER_PENDING, "ACCOUNT_FROZEN")
    assert len(order_service.list_orders(tdb, 1, ORDER_PENDING)) == (placed == ORDER_PENDING)
    assert compete(make_conn, buy) == ["ACCOUNT_FROZEN"]


def test_future_holiday_cannot_strand_a_pending_order(tdb, make_conn, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 5, 10))
    add_bar(tdb)
    next_day = date(2031, 1, 7)
    admin_service.upsert_calendar_day(tdb, next_day, True)

    def close_day(conn):
        return admin_service.upsert_calendar_day(conn, MON, False)["is_trading_day"]

    placed, changed = compete(make_conn, place, close_day)
    assert changed is False
    assert admin_service.list_calendar(tdb, MON, MON)[0]["is_trading_day"] is False

    if placed == "CALENDAR_CHANGED":
        assert order_service.list_orders(tdb, 1) == []
        placed = place(tdb)
    assert isinstance(placed, dict)
    pending, = order_service.list_orders(tdb, 1, ORDER_PENDING)
    assert pending == dict(placed, belong_date=next_day)


def test_concurrent_closures_move_pending_orders_past_both_holidays(tdb, make_conn, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 5, 10))
    add_bar(tdb)
    tuesday, wednesday = date(2031, 1, 7), date(2031, 1, 8)
    admin_service.upsert_calendar_day(tdb, tuesday, True)
    admin_service.upsert_calendar_day(tdb, wednesday, True)
    order = place(tdb)

    def close_monday(conn):
        return admin_service.upsert_calendar_day(conn, MON, False)["is_trading_day"]

    def close_tuesday(conn):
        return admin_service.upsert_calendar_day(conn, tuesday, False)["is_trading_day"]

    assert compete(make_conn, close_monday, close_tuesday) == [False, False]
    assert order_service.list_orders(tdb, 1, ORDER_PENDING) == [dict(order, belong_date=wednesday)]
