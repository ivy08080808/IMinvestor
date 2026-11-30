"""Limit orders, cash/share reservations and per-order settlement."""

from datetime import date, datetime
from decimal import Decimal as D

import psycopg
import pytest

from app import clock, fees
from app.constants import (
    ACCOUNT_FROZEN, ORDER_CANCELLED, ORDER_EXPIRED, ORDER_FILLED, ORDER_PENDING,
    RUN_DONE, SECURITY_DISABLED, SIDE_BUY, SIDE_SELL,
)
from app.errors import AppError
from app.services import admin_service, order_service, portfolio_service, settlement

FRI = date(2031, 1, 3)
MON = date(2031, 1, 6)


def place(db, side=SIDE_BUY, price="100", qty=10, sid="2330"):
    return order_service.place_order(db, 1, sid, side, D(price), qty)


def add_bar(db, sid="2330", day=FRI, close=100, low=95, high=105):
    db.execute(
        """INSERT INTO daily_price (security_id, trade_date, open_price, high_price,
                                    low_price, close_price, volume)
           VALUES (%s, %s, %s, %s, %s, %s, 1000)""",
        (sid, day, close, high, low, close),
    )


def hold(db, qty=10, sid="2330", cost=90):
    db.execute("INSERT INTO holding (user_id, security_id, quantity, average_cost) VALUES (1, %s, %s, %s)",
               (sid, qty, cost))


def rejected(code, action, *args, **kwargs):
    with pytest.raises(AppError) as caught:
        action(*args, **kwargs)
    assert caught.value.code == code
    return caught.value


def test_buy_reserves_cash_and_lists_order(tdb):
    order = place(tdb)
    need = fees.buy_freeze_amount(D("100"), 10)
    account = portfolio_service.get_account(tdb, 1)
    assert (account["available_cash"], account["frozen_cash"]) == (D("1000000") - need, need)
    assert (order["belong_date"], order["status"]) == (FRI, ORDER_PENDING)
    assert order_service.list_orders(tdb, None) == [order]
    assert order_service.list_orders(tdb, 1, ORDER_PENDING) == [order]
    assert order_service.list_orders(tdb, 1, ORDER_PENDING, offset=1) == []
    assert order_service.list_orders(tdb, 1, ORDER_CANCELLED) == []
    rejected("INVALID_STATUS", order_service.list_orders, tdb, 1, "invalid")


@pytest.mark.parametrize(("boundary", "outside"), [("90", "89.99"), ("110", "110.01")])
def test_price_limits(tdb, boundary, outside):
    assert place(tdb, price=boundary)["price"] == D(boundary)
    rejected("PRICE_OUT_OF_RANGE", place, tdb, price=outside)


def test_insufficient_cash_and_shares(tdb):
    rejected("INSUFFICIENT_CASH", place, tdb, qty=10001)
    rejected("INSUFFICIENT_SHARES", place, tdb, SIDE_SELL)
    hold(tdb, 10)
    rejected("INSUFFICIENT_SHARES", place, tdb, SIDE_SELL, qty=11)
    order = place(tdb, SIDE_SELL, qty=6)
    rejected("INSUFFICIENT_SHARES", place, tdb, SIDE_SELL, qty=5)
    order_service.cancel_order(tdb, 1, order["order_id"])
    assert place(tdb, SIDE_SELL, qty=10)["status"] == ORDER_PENDING


def test_frozen_account_can_cancel(tdb):
    oid = place(tdb)["order_id"]
    admin_service.set_account_status(tdb, 1, ACCOUNT_FROZEN)
    rejected("ACCOUNT_FROZEN", place, tdb)
    assert order_service.cancel_order(tdb, 1, oid)["status"] == ORDER_CANCELLED
    assert portfolio_service.get_account(tdb, 1)["available_cash"] == D("1000000")


def test_disabled_and_missing_prices(tdb):
    rejected("SECURITY_DISABLED", place, tdb, sid="9999")
    rejected("NO_PRICE", place, tdb, sid="NOPRICE")
    assert rejected("NOT_FOUND", place, tdb, sid="absent").status_code == 404


def test_cutoff_requires_run_prices_and_no_pending_orders(tdb, monkeypatch):
    pending = place(tdb)
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 3, 15, 1))
    rejected("SETTLING", place, tdb)
    tdb.execute("INSERT INTO settlement_run (trade_date, started_at, status) VALUES (%s, %s, %s)",
                (FRI, clock.now(), RUN_DONE))
    rejected("SETTLING", place, tdb)
    add_bar(tdb, close=105, high=108)
    rejected("SETTLING", place, tdb)
    assert settlement.settle_day(tdb, FRI).filled == 1
    assert place(tdb, price="115")["belong_date"] == MON


def test_cancel_ownership_and_status(tdb):
    tdb.execute("""INSERT INTO users (user_name, password_hash, email, role)
                   VALUES ('other', %s, 'other@example.test', 'User')""", ("x" * 60,))
    tdb.execute("INSERT INTO account (user_id, available_cash) VALUES (3, 1000000)")
    oid = place(tdb)["order_id"]
    assert rejected("NOT_FOUND", order_service.cancel_order, tdb, 3, oid).status_code == 404
    assert order_service.cancel_order(tdb, 1, oid)["status"] == ORDER_CANCELLED
    assert rejected("NOT_CANCELLABLE", order_service.cancel_order, tdb, 1, oid).status_code == 409


def test_buy_fill_strict_boundary_and_moving_average(tdb):
    hold(tdb, qty=100, cost=90)
    higher = place(tdb, price="95.01", qty=50)
    equal = place(tdb, price="95")
    add_bar(tdb)
    assert settlement.settle_day(tdb, FRI) == settlement.SettleResult(1, 1)
    rows = order_service.list_orders(tdb, 1)
    assert [(r["order_id"], r["status"]) for r in rows] == [
        (equal["order_id"], ORDER_EXPIRED), (higher["order_id"], ORDER_FILLED),
    ]
    position = portfolio_service.get_portfolio(tdb, 1)["holdings"][0]
    assert position["quantity"] == 150
    assert position["average_cost"] == fees.new_average_cost(D("90"), 100, D("95.01"), 50)
    trades = portfolio_service.list_trades(tdb, 1)
    assert len(trades) == 1 and trades[0]["realized_profit"] is None
    assert settlement.settle_day(tdb, FRI) == settlement.SettleResult(0, 0)


@pytest.mark.parametrize(("sid", "price", "expected_tax"), [
    ("2330", 100, 300), ("0050", 50, 50), ("00679B", 30, 0),
])
def test_sell_fill_strict_boundary_and_tax(tdb, sid, price, expected_tax):
    hold(tdb, qty=2000, sid=sid, cost=price - 5)
    fills = place(tdb, SIDE_SELL, str(price), 1000, sid)
    equal = place(tdb, SIDE_SELL, str(price + 2), 1000, sid)
    add_bar(tdb, sid, close=price, high=price + 2, low=price - 2)
    assert settlement.settle_day(tdb, FRI) == settlement.SettleResult(1, 1)
    assert order_service.list_orders(tdb, 1, ORDER_EXPIRED)[0]["order_id"] == equal["order_id"]
    trade, = portfolio_service.list_trades(tdb, 1)
    rate = D(expected_tax) / (price * 1000)
    credit = fees.sell_credit(D(price), 1000, rate)
    assert (trade["order_id"], trade["tax"], trade["net_amount"]) == (fills["order_id"], expected_tax, credit)
    assert trade["realized_profit"] == fees.realized_profit(D(price), 1000, rate, D(price - 5))
    portfolio = portfolio_service.get_portfolio(tdb, 1)
    assert portfolio["available_cash"] == D("1000000") + credit
    assert portfolio["holdings"][0]["quantity"] == 1000


@pytest.mark.parametrize("reason", ["halted", "frozen", "disabled"])
def test_expiration_releases_cash_and_shares(tdb, reason):
    hold(tdb)
    place(tdb)
    place(tdb, SIDE_SELL)
    if reason != "halted":
        add_bar(tdb)
    if reason == "frozen":
        admin_service.set_account_status(tdb, 1, ACCOUNT_FROZEN)
    if reason == "disabled":
        admin_service.update_security(tdb, "2330", {"status": SECURITY_DISABLED})
    assert settlement.settle_day(tdb, FRI) == settlement.SettleResult(0, 2)
    assert portfolio_service.get_account(tdb, 1)["available_cash"] == D("1000000")


def test_zero_position_is_retained_and_cost_resets_on_repurchase(tdb, monkeypatch):
    hold(tdb)
    place(tdb, SIDE_SELL)
    add_bar(tdb)
    settlement.settle_day(tdb, FRI)
    assert tdb.execute("SELECT quantity, average_cost FROM holding").fetchone() == {
        "quantity": 0, "average_cost": D("90"),
    }
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 6, 10))
    place(tdb)
    add_bar(tdb, day=MON)
    settlement.settle_day(tdb, MON)
    assert tdb.execute("SELECT quantity, average_cost FROM holding").fetchone() == {
        "quantity": 10, "average_cost": fees.new_average_cost(D(0), 0, D(100), 10),
    }


def test_fill_rolls_back_before_fallback_expiry(tdb, monkeypatch):
    add_bar(tdb)
    failed = place(tdb)
    place(tdb)
    original = settlement._settle_one

    def fail_after_fill(conn, oid, day):
        result = original(conn, oid, day)
        if oid == failed["order_id"]:
            raise psycopg.IntegrityError("simulated write failure")
        return result

    monkeypatch.setattr(settlement, "_settle_one", fail_after_fill)
    assert settlement.settle_day(tdb, FRI) == settlement.SettleResult(1, 1)
    assert order_service.list_orders(tdb, 1, ORDER_EXPIRED)[0]["order_id"] == failed["order_id"]
    assert len(portfolio_service.list_trades(tdb, 1)) == 1
    assert portfolio_service.get_portfolio(tdb, 1)["holdings"][0]["quantity"] == 10
