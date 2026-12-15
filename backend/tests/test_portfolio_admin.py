"""Portfolio calculations, watchlist and administrative operations."""

from datetime import date, datetime
from decimal import Decimal as D

from app import clock, fees
from app.constants import ACCOUNT_ACTIVE, ACCOUNT_FROZEN, ROLE_ADMIN, SECURITY_ACTIVE, SECURITY_DISABLED, SIDE_SELL
from app.services import admin_service, order_service, portfolio_service, settlement, watchlist_service
from test_orders import FRI, MON, add_bar, hold, place, rejected


def test_admin_overdue_orders_use_belong_date_and_taipei_cutoff(tdb, monkeypatch):
    previous_date = date(2031, 1, 2)
    previous, today, today_second, future, cancelled = [place(tdb) for _ in range(5)]
    for order, assigned in ((previous, previous_date), (future, MON)):
        tdb.execute("UPDATE orders SET belong_date = %s WHERE order_uid = %s", (assigned, order["order_uid"]))
    order_service.cancel_order(tdb, 1, cancelled["order_uid"])

    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 3, 16, 59, 59))
    assert admin_service.list_overdue_order_days(tdb) == [{"belong_date": previous_date, "pending_count": 1}]
    assert admin_service.list_overdue_orders(tdb, FRI) == []
    assert admin_service.list_overdue_orders(tdb, MON) == []

    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 3, 17, 0))
    days = admin_service.list_overdue_order_days(tdb)
    assert days == [{"belong_date": FRI, "pending_count": 2}, {"belong_date": previous_date, "pending_count": 1}]
    assert admin_service.list_overdue_order_days(tdb, limit=1, offset=1) == days[1:]
    rows = admin_service.list_overdue_orders(tdb, FRI)
    assert {o["order_uid"] for o in rows} == {today["order_uid"], today_second["order_uid"]}
    assert {o["user_name"] for o in rows} == {"trader"}
    assert admin_service.list_overdue_orders(tdb, FRI, limit=1, offset=1) == rows[1:]

    for row in rows:
        order_service.cancel_order(tdb, 1, row["order_uid"])
    assert admin_service.list_overdue_orders(tdb, FRI) == []
    assert admin_service.list_overdue_order_days(tdb) == days[1:]


def test_portfolio_profit_and_missing_quotes(tdb):
    hold(tdb, qty=100, cost=90)
    hold(tdb, qty=1, sid="NOPRICE", cost=30)
    hold(tdb, qty=1, sid="0050", cost=0)
    hold(tdb, qty=0, sid="00679B")
    place(tdb, qty=5)
    add_bar(tdb, close=104)

    p = portfolio_service.get_portfolio(tdb, 1)
    assert p["holdings_value"] == D("10450")
    assert p["total_assets"] == D("1010450")
    assert (p["available_cash"], p["frozen_cash"]) == (D("999499"), D("501"))
    etf, stock, unpriced = p["holdings"]
    assert etf["return_rate"] is None and etf["today_pnl"] is None
    assert stock == dict(
        security_id="2330", security_name="測試股", quantity=100, frozen_quantity=0,
        average_cost=D(90), current_price=D(104), market_value=D(10400),
        unrealized_pnl=D(1355), return_rate=D("0.1506"), today_pnl=D(400),
    )
    assert unpriced["security_id"] == "NOPRICE"
    assert all(unpriced[k] is None for k in
               ("current_price", "market_value", "unrealized_pnl", "return_rate", "today_pnl"))


def test_trade_amounts_and_pagination(tdb):
    hold(tdb, qty=100, sid="0050", cost=45)
    buy = place(tdb, qty=100)
    sell = place(tdb, SIDE_SELL, price="50", qty=100, sid="0050")
    add_bar(tdb)
    add_bar(tdb, "0050", close=50, low=48, high=52)
    assert settlement.settle_day(tdb, FRI) == settlement.SettleResult(2, 0)
    tdb.execute("UPDATE trade SET trade_time = trade_time + interval '1 second' WHERE order_uid = %s",
                (sell["order_uid"],))
    sale, purchase = portfolio_service.list_trades(tdb, 1)
    assert sale["order_uid"] == sell["order_uid"] and purchase["order_uid"] == buy["order_uid"]
    assert sale["fee"] == fees.commission(D("5000"))
    assert sale["tax"] == fees.transaction_tax(D("5000"), D("0.001"))
    assert sale["net_amount"] == fees.sell_credit(D("50"), 100, D("0.001"))
    assert purchase["tax"] == 0 and purchase["fee"] == fees.commission(D("10000"))
    assert purchase["net_amount"] == -fees.buy_freeze_amount(D("100"), 100)
    assert portfolio_service.list_trades(tdb, 1, limit=1, offset=1) == [purchase]


def test_history_date_filters_include_both_endpoints_before_pagination(tdb):
    orders = [place(tdb) for _ in range(4)]
    add_bar(tdb)
    assert settlement.settle_day(tdb, FRI) == settlement.SettleResult(4, 0)
    before = datetime(2031, 1, 2, 23, 59, 59, 999999)
    start = datetime(2031, 1, 3)
    end = datetime(2031, 1, 3, 23, 59, 59, 999999)
    after = datetime(2031, 1, 4)
    for order, submitted, traded in zip(orders, (before, start, end, after), (start, end, after, after)):
        uid = order["order_uid"]
        tdb.execute("UPDATE orders SET submit_time = %s WHERE order_uid = %s", (submitted, uid))
        tdb.execute(
            "UPDATE trade SET trade_time = %s WHERE order_uid = %s", (traded, uid),
        )

    filtered_orders = order_service.list_orders(tdb, 1, limit=1, offset=1, date_from=FRI, date_to=FRI)
    assert [row["order_uid"] for row in filtered_orders] == [orders[1]["order_uid"]]
    assert len(order_service.list_orders(tdb, 1, date_from=FRI)) == 3
    assert len(order_service.list_orders(tdb, 1, date_to=FRI)) == 3

    filtered_trades = portfolio_service.list_trades(tdb, 1, date_from=FRI, date_to=FRI)
    assert [row["order_uid"] for row in filtered_trades] == [orders[1]["order_uid"], orders[0]["order_uid"]]


def test_watchlist_add_hide_remove(tdb):
    watchlist_service.add(tdb, 1, "2330")
    watchlist_service.add(tdb, 1, "2330")
    watchlist_service.add(tdb, 1, "0050")
    rows = watchlist_service.list_watchlist(tdb, 1)
    assert [(r["security_id"], r["open_price"]) for r in rows] == [("0050", D(50)), ("2330", D(100))]
    admin_service.update_security(tdb, "0050", {"status": SECURITY_DISABLED})
    assert [r["security_id"] for r in watchlist_service.list_watchlist(tdb, 1)] == ["2330"]
    for sid in ("notFound", "0050"):
        assert rejected("NOT_FOUND", watchlist_service.add, tdb, 1, sid).status_code == 404
    watchlist_service.remove(tdb, 1, "2330")
    watchlist_service.remove(tdb, 1, "2330")
    assert watchlist_service.list_watchlist(tdb, 1) == []


def test_admin_security_creation_edits_and_search(tdb):
    data = dict(security_id="TEST", security_name="100%_" + chr(92), category_id=1, status=SECURITY_ACTIVE)
    created = admin_service.create_security(tdb, data)
    assert created == dict(data, category_name="普通股")
    assert rejected("DUPLICATE", admin_service.create_security, tdb, data).status_code == 409
    rejected("INVALID_CATEGORY", admin_service.create_security, tdb,
             dict(data, security_id="bad", category_id=90000))
    rejected("INVALID_CATEGORY", admin_service.update_security, tdb, "TEST", {"category_id": 4})
    assert admin_service.update_security(tdb, "TEST", {}) == created
    updated = admin_service.update_security(tdb, "TEST", {"category_id": 2, "status": SECURITY_DISABLED})
    assert updated == dict(data, category_id=2, status=SECURITY_DISABLED, category_name="ETF")
    for query in ("TES", "%", "_", "\\"):
        assert admin_service.list_securities(tdb, query) == [updated]
    rejected("NOT_FOUND", admin_service.update_security, tdb, "missing", {"category_id": 2})


def test_weekend_cannot_be_opened_by_admin(tdb):
    sunday = date(2031, 1, 5)
    tdb.execute("UPDATE trading_calendar SET is_trading_day = true WHERE calendar_date = %s", (sunday,))
    rejected("WEEKEND_CLOSED", admin_service.upsert_calendar_day, tdb, sunday, True)
    assert admin_service.list_calendar(tdb, sunday, sunday) == [
        {"calendar_date": sunday, "is_trading_day": False},
    ]


def test_admin_corrects_past_non_trading_day_after_orders_cancelled(tdb, monkeypatch):
    order = place(tdb)
    cancelled = order_service.cancel_order(tdb, 1, order["order_uid"])
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 6, 10))

    assert admin_service.upsert_calendar_day(tdb, FRI, False) == {
        "calendar_date": FRI, "is_trading_day": False,
    }
    assert order_service.list_orders(tdb, 1) == [cancelled]
    rejected("PAST_DATE", admin_service.upsert_calendar_day, tdb, date(2031, 1, 2), False)


def test_reopening_calendar_day_restores_only_eligible_pending_orders(tdb, monkeypatch):
    next_day = date(2031, 1, 7)
    admin_service.upsert_calendar_day(tdb, next_day, True)
    add_bar(tdb)
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 5, 10))
    postponed = place(tdb)
    admin_service.upsert_calendar_day(tdb, MON, False)
    submitted_during_closure = place(tdb)
    assert submitted_during_closure["belong_date"] == next_day
    cancelled = order_service.cancel_order(tdb, 1, place(tdb)["order_uid"])
    # A pending order at the reopened day's cutoff belongs to the next day.
    later = place(tdb)
    tdb.execute("UPDATE orders SET submit_time = %s WHERE order_uid = %s",
                (datetime(2031, 1, 6, 15), later["order_uid"]))

    admin_service.upsert_calendar_day(tdb, MON, True)

    orders = {row["order_uid"]: row for row in order_service.list_orders(tdb, 1)}
    assert orders[postponed["order_uid"]]["belong_date"] == MON
    assert orders[submitted_during_closure["order_uid"]]["belong_date"] == MON
    assert orders[cancelled["order_uid"]]["belong_date"] == next_day
    assert orders[later["order_uid"]]["belong_date"] == next_day


def test_admin_calendar_moves_pending_orders_to_next_trading_day(tdb, monkeypatch):
    rejected("PAST_DATE", admin_service.upsert_calendar_day, tdb, FRI, False)
    next_day = date(2031, 1, 9)
    admin_service.upsert_calendar_day(tdb, date(2031, 1, 7), False)
    admin_service.upsert_calendar_day(tdb, date(2031, 1, 8), False)
    admin_service.upsert_calendar_day(tdb, next_day, True)
    add_bar(tdb)
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 5, 10))
    hold(tdb)
    cancelled = place(tdb)
    cancelled = order_service.cancel_order(tdb, 1, cancelled["order_uid"])
    buy = place(tdb)
    sell = place(tdb, SIDE_SELL)
    assert buy["belong_date"] == sell["belong_date"] == cancelled["belong_date"] == MON
    account = portfolio_service.get_account(tdb, 1)
    holding = tdb.execute("SELECT quantity, frozen_quantity FROM holding").fetchone()

    assert admin_service.upsert_calendar_day(tdb, MON, False) == {
        "calendar_date": MON, "is_trading_day": False,
    }

    expected = [dict(sell, belong_date=next_day), dict(buy, belong_date=next_day), cancelled]
    assert {o["order_uid"]: o for o in order_service.list_orders(tdb, 1)} == {
        o["order_uid"]: o for o in expected
    }
    assert portfolio_service.get_account(tdb, 1) == account
    assert tdb.execute("SELECT quantity, frozen_quantity FROM holding").fetchone() == holding
    assert settlement.settle_day(tdb, MON) == settlement.SettleResult(0, 0)
    add_bar(tdb, day=next_day)
    assert settlement.settle_day(tdb, next_day) == settlement.SettleResult(2, 0)


def test_admin_calendar_without_destination_preserves_pending_order(tdb, monkeypatch):
    add_bar(tdb)
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 5, 10))
    order = place(tdb)
    assert order["belong_date"] == MON

    rejected("CALENDAR_MISSING", admin_service.upsert_calendar_day, tdb, MON, False)

    assert admin_service.list_calendar(tdb, MON, MON) == [{"calendar_date": MON, "is_trading_day": True}]
    assert order_service.list_orders(tdb, 1) == [order]


def test_admin_users_and_account_status(tdb):
    user, admin = admin_service.list_users(tdb, None)
    assert user["account_status"] == ACCOUNT_ACTIVE
    assert admin["role"] == ROLE_ADMIN
    assert all(admin[k] is None for k in ("account_status", "available_cash", "frozen_cash"))
    assert admin_service.list_users(tdb, "MANAGER@") == [admin]
    rejected("NOT_FOUND", admin_service.set_account_status, tdb, admin["user_id"], ACCOUNT_FROZEN)
    assert admin_service.set_account_status(tdb, 1, ACCOUNT_FROZEN)["status"] == ACCOUNT_FROZEN
    assert admin_service.set_account_status(tdb, 1, ACCOUNT_ACTIVE)["status"] == ACCOUNT_ACTIVE


def test_statistics_include_all_orders_in_count_and_only_settled_in_rate(tdb):
    place(tdb, qty=40)
    place(tdb, price="95")
    add_bar(tdb)
    settlement.settle_day(tdb, FRI)
    cancelled = place(tdb)
    order_service.cancel_order(tdb, 1, cancelled["order_uid"])
    place(tdb)
    place(tdb, sid="0050", price="50")
    assert admin_service.security_stats(tdb, FRI, FRI) == [
        dict(security_id="2330", security_name="測試股", order_count=4, filled_count=1,
             fill_rate=D("0.5000"), filled_shares=40),
        dict(security_id="0050", security_name="測試 ETF", order_count=1, filled_count=0,
             fill_rate=None, filled_shares=0),
    ]
