"""Order placement, cancellation and order history. Owner: 模組 B 交易核心.

Lock order (plan §5.1) — every write path in the system follows it:

    TRADING_CALENDAR (SHARE) -> ORDERS -> ACCOUNT -> HOLDING

Placement never locks existing ORDERS rows, so it cannot deadlock with
cancel / settlement. Use READ COMMITTED (default) + explicit FOR UPDATE.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Dict, List, Optional
from uuid import UUID

import psycopg

from app import clock, fees, market
from app.constants import (
    ACCOUNT_FROZEN, ORDER_CANCELLED, ORDER_EXPIRED, ORDER_FILLED, ORDER_PENDING,
    SECURITY_DISABLED, SIDE_BUY,
)
from app.errors import AppError


def place_order(
    conn: psycopg.Connection,
    user_id: int,
    security_id: str,
    side: str,
    price: Decimal,
    quantity: int,
) -> Dict[str, Any]:
    """Create a limit order and freeze the corresponding cash or shares."""
    with conn.transaction():
        market.lock_calendar_assignment(conn)
        t = clock.now()
        belong = market.order_belong_date(conn, t)
        # Coordinate with Admin calendar changes before locking the account.
        day = conn.execute(
            "SELECT is_trading_day FROM trading_calendar WHERE calendar_date = %s FOR SHARE",
            (belong,),
        ).fetchone()
        if day is None or not day["is_trading_day"]:
            raise AppError("CALENDAR_CHANGED", "交易日曆已變更，請重新下單。", 409)

        account = conn.execute(
            "SELECT available_cash, status FROM account WHERE user_id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        if account is None:
            raise AppError("NOT_FOUND", "找不到資金帳戶。", 404)
        if account["status"] == ACCOUNT_FROZEN:
            raise AppError("ACCOUNT_FROZEN", "帳戶已凍結，無法下單。", 400)

        security = conn.execute(
            "SELECT security_name, status FROM security WHERE security_id = %s",
            (security_id,),
        ).fetchone()
        if security is None:
            raise AppError("NOT_FOUND", "找不到證券。", 404)
        if security["status"] == SECURITY_DISABLED:
            raise AppError("SECURITY_DISABLED", "此證券已停用。", 400)
        ref = market.reference_price(conn, security_id, belong)
        if ref is None:
            raise AppError("NO_PRICE", "此證券尚無行情資料。", 400)
        low, high = fees.price_limits(ref)
        if not low <= price <= high:
            raise AppError("PRICE_OUT_OF_RANGE", f"委託價須介於 {low} ～ {high}。", 400)

        if side == SIDE_BUY:
            need = fees.buy_freeze_amount(price, quantity)
            if account["available_cash"] < need:
                raise AppError("INSUFFICIENT_CASH", "可用餘額不足。", 400)
            conn.execute(
                """UPDATE account SET available_cash = available_cash - %s,
                   frozen_cash = frozen_cash + %s WHERE user_id = %s""",
                (need, need, user_id),
            )
        else:
            holding = conn.execute(
                """SELECT quantity, frozen_quantity FROM holding
                   WHERE user_id = %s AND security_id = %s FOR UPDATE""",
                (user_id, security_id),
            ).fetchone()
            if holding is None or holding["quantity"] - holding["frozen_quantity"] < quantity:
                raise AppError("INSUFFICIENT_SHARES", "可用持股不足。", 400)
            conn.execute(
                """UPDATE holding SET frozen_quantity = frozen_quantity + %s, updated_at = %s
                   WHERE user_id = %s AND security_id = %s""",
                (quantity, t, user_id, security_id),
            )

        order = conn.execute(
            """INSERT INTO orders (user_id, security_id, side, price, quantity,
                                   submit_time, belong_date, status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING order_uid, security_id, side, price, quantity,
                         submit_time, belong_date, status, expiry_reason""",
            (user_id, security_id, side, price, quantity, t, belong, ORDER_PENDING),
        ).fetchone()
        return dict(order, security_name=security["security_name"])


def _release_freeze(conn: psycopg.Connection, order: Dict[str, Any], user_id: int) -> None:
    """Release a pending order's reservation while its row is locked."""
    if order["side"] == SIDE_BUY:
        amount = fees.buy_freeze_amount(order["price"], order["quantity"])
        conn.execute(
            """UPDATE account SET frozen_cash = frozen_cash - %s,
               available_cash = available_cash + %s WHERE user_id = %s""",
            (amount, amount, user_id),
        )
    else:
        updated = conn.execute(
            """UPDATE holding SET frozen_quantity = frozen_quantity - %s, updated_at = %s
               WHERE user_id = %s AND security_id = %s""",
            (order["quantity"], clock.now(), user_id, order["security_id"]),
        )
        if updated.rowcount != 1:
            raise RuntimeError("Pending sell order has no holding")


def cancel_order(conn: psycopg.Connection, user_id: int, order_uid: UUID) -> Dict[str, Any]:
    """Cancel a pending order, including when the account is frozen."""
    with conn.transaction():
        # Settlement and cancellation arbitrate on the same order row.
        order = conn.execute(
            """SELECT o.order_uid, o.security_id, s.security_name, o.side, o.price,
                      o.quantity, o.submit_time, o.belong_date, o.status, o.expiry_reason
               FROM orders o JOIN security s USING (security_id)
               WHERE o.order_uid = %s AND o.user_id = %s FOR UPDATE OF o""",
            (order_uid, user_id),
        ).fetchone()
        if order is None:
            raise AppError("NOT_FOUND", "找不到委託。", 404)
        if order["status"] != ORDER_PENDING:
            raise AppError("NOT_CANCELLABLE", f"此委託目前為{order['status']}，無法取消。", 409)
        _release_freeze(conn, order, user_id)
        conn.execute("UPDATE orders SET status = %s WHERE order_uid = %s", (ORDER_CANCELLED, order_uid))
        return dict(order, status=ORDER_CANCELLED)


def list_orders(
    conn: psycopg.Connection,
    user_id: Optional[int],
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    *,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """List orders newest first, bounded by inclusive Taipei submission dates."""
    if status is not None and status not in (ORDER_PENDING, ORDER_FILLED, ORDER_CANCELLED, ORDER_EXPIRED):
        raise AppError("INVALID_STATUS", "無效的委託狀態。", 400)
    return conn.execute(
        """SELECT o.order_uid, o.security_id, s.security_name, o.side, o.price,
                  o.quantity, o.submit_time, o.belong_date, o.status, o.expiry_reason
           FROM orders o JOIN security s USING (security_id)
           WHERE (%(uid)s::bigint IS NULL OR o.user_id = %(uid)s)
             AND (%(status)s::text IS NULL OR o.status = %(status)s)
             AND (%(date_from)s::date IS NULL OR o.submit_time >= %(date_from)s::date)
             AND (%(date_to)s::date IS NULL OR o.submit_time < %(date_to)s::date + 1)
           ORDER BY o.submit_time DESC, o.order_uid DESC LIMIT %(limit)s OFFSET %(offset)s""",
        {"uid": user_id, "status": status, "date_from": date_from, "date_to": date_to,
         "limit": limit, "offset": offset},
    ).fetchall()
