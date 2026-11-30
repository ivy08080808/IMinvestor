"""Exercise lock ordering with separate committed PostgreSQL connections."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from threading import Barrier

from app import clock, fees
from app.constants import ACCOUNT_FROZEN, ORDER_CANCELLED, ORDER_FILLED, ORDER_PENDING, SIDE_SELL
from app.errors import AppError
from app.services import admin_service, order_service, settlement
from test_orders import FRI, MON, add_bar, hold, place


def compete(make_conn, *actions):
    """Release all workers together, return domain errors and propagate failures."""
    barrier = Barrier(len(actions), timeout=5)

    def run(action):
        with make_conn() as conn:
            barrier.wait()
            try:
                return action(conn)
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        futures = [pool.submit(run, action) for action in actions]
        return [future.result(timeout=10) for future in futures]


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
        order_id = place(tdb)["order_id"]

        def cancel(conn):
            return order_service.cancel_order(conn, 1, order_id)["status"]

        cancelled, result = compete(make_conn, cancel, settle)
        row = tdb.execute(
            """SELECT o.status, t.trade_id FROM orders o LEFT JOIN trade t USING (order_id)
               WHERE o.order_id = %s""",
            (order_id,),
        ).fetchone()
        if cancelled == ORDER_CANCELLED:
            assert result == settlement.SettleResult(0, 0)
            assert row == {"status": ORDER_CANCELLED, "trade_id": None}
        else:
            assert cancelled == "NOT_CANCELLABLE"
            assert result == settlement.SettleResult(1, 0)
            assert row["status"] == ORDER_FILLED and row["trade_id"] is not None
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

    # Hold the account lock until a second connection has reached placement.
    # The waiting placement must read the newly committed frozen status.
    ready = Barrier(2, timeout=5)

    def place_after_freeze():
        with make_conn() as conn:
            ready.wait()
            try:
                place(conn)
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=1) as pool:
        with tdb.transaction():
            freeze(tdb)
            future = pool.submit(place_after_freeze)
            ready.wait()
        assert future.result(timeout=10) == "ACCOUNT_FROZEN"


def test_future_holiday_cannot_strand_a_pending_order(tdb, make_conn, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 5, 10))
    add_bar(tdb)

    def close_day(conn):
        return admin_service.upsert_calendar_day(conn, MON, False)["is_trading_day"]

    placed, changed = compete(make_conn, place, close_day)
    if changed is False:
        assert placed in ("CALENDAR_MISSING", "CALENDAR_CHANGED")
        assert order_service.list_orders(tdb, 1) == []
    else:
        assert changed == "HAS_PENDING_ORDERS"
        assert placed["belong_date"] == MON
    day = admin_service.list_calendar(tdb, MON, MON)[0]
    assert day["is_trading_day"] == (changed == "HAS_PENDING_ORDERS")
