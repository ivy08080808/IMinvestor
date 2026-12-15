"""Settle pending orders after the automatic job has imported daily prices."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, Optional
from uuid import UUID

import psycopg

from app import clock, fees
from app.constants import (
    ACCOUNT_FROZEN, ORDER_EXPIRED, ORDER_FILLED, ORDER_PENDING, SECURITY_DISABLED, SIDE_BUY,
    OrderExpiryReason,
)
from app.services.order_service import _release_freeze

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SettleResult:
    """Counts for the orders handled by this attempt."""

    filled: int
    expired: int


def settle_day(conn: psycopg.Connection, d: date) -> SettleResult:
    """Settle each pending order in its own transaction."""
    rows = conn.execute(
        """SELECT order_uid FROM orders WHERE belong_date = %s AND status = %s
           ORDER BY submit_time, order_uid""",
        (d, ORDER_PENDING),
    ).fetchall()
    filled = expired = 0
    for row in rows:
        order_uid = row["order_uid"]
        try:
            with conn.transaction():
                result = _settle_one(conn, order_uid, d)
        except Exception:
            log.exception("Settlement failed for order %s", order_uid)
            try:
                # At this point the failed fill has rolled back completely.
                with conn.transaction():
                    result = _expire_if_pending(conn, order_uid, d)
            except Exception:
                log.exception("Could not expire order %s", order_uid)
                result = "skipped"
        filled += result == "filled"
        expired += result == "expired"
    return SettleResult(filled=filled, expired=expired)


def _lock_pending(conn: psycopg.Connection, order_uid: UUID, d: date) -> Optional[Dict[str, Any]]:
    """Read the current order state after acquiring its row lock."""
    order = conn.execute(
        """SELECT order_uid, user_id, security_id, side, price, quantity, status, belong_date
           FROM orders WHERE order_uid = %s FOR UPDATE""",
        (order_uid,),
    ).fetchone()
    if order is not None and order["status"] == ORDER_PENDING and order["belong_date"] == d:
        return order
    return None


def _expire(conn: psycopg.Connection, order: Dict[str, Any], reason: OrderExpiryReason) -> str:
    """Release the reservation and record why the locked order expired."""
    _release_freeze(conn, order, order["user_id"])
    conn.execute(
        "UPDATE orders SET status = %s, expiry_reason = %s WHERE order_uid = %s",
        (ORDER_EXPIRED, reason.value, order["order_uid"]),
    )
    return "expired"


def _expire_if_pending(conn: psycopg.Connection, order_uid: UUID, d: date) -> str:
    """Recheck pending status after a failed settlement transaction."""
    order = _lock_pending(conn, order_uid, d)
    return "skipped" if order is None else _expire(conn, order, OrderExpiryReason.SETTLEMENT_ERROR)


def _settle_one(conn: psycopg.Connection, order_uid: UUID, d: date) -> str:
    """Lock order, account, then holding as needed and settle atomically."""
    order = _lock_pending(conn, order_uid, d)
    if order is None:
        return "skipped"
    uid, sid = order["user_id"], order["security_id"]
    account = conn.execute("SELECT status FROM account WHERE user_id = %s FOR UPDATE", (uid,)).fetchone()
    security = conn.execute(
        """SELECT s.status, c.tax_rate FROM security s JOIN security_category c USING (category_id)
           WHERE s.security_id = %s""",
        (sid,),
    ).fetchone()
    bar = conn.execute(
        "SELECT high_price, low_price FROM daily_price WHERE security_id = %s AND trade_date = %s",
        (sid, d),
    ).fetchone()
    if account["status"] == ACCOUNT_FROZEN:
        return _expire(conn, order, OrderExpiryReason.ACCOUNT_FROZEN)
    if security["status"] == SECURITY_DISABLED:
        return _expire(conn, order, OrderExpiryReason.SECURITY_DISABLED)
    if bar is None:
        return _expire(conn, order, OrderExpiryReason.NO_DAILY_PRICE)

    price, qty = order["price"], order["quantity"]
    buy = order["side"] == SIDE_BUY
    crosses = price > bar["low_price"] if buy else price < bar["high_price"]
    if not crosses:
        return _expire(conn, order, OrderExpiryReason.PRICE_NOT_MET)

    now = clock.now()
    if buy:
        conn.execute(
            """INSERT INTO holding (user_id, security_id, updated_at) VALUES (%s, %s, %s)
               ON CONFLICT (user_id, security_id) DO NOTHING""",
            (uid, sid, now),
        )
    holding = conn.execute(
        """SELECT quantity, average_cost FROM holding
           WHERE user_id = %s AND security_id = %s FOR UPDATE""",
        (uid, sid),
    ).fetchone()

    profit = None
    if buy:
        need = fees.buy_freeze_amount(price, qty)
        avg = fees.new_average_cost(holding["average_cost"], holding["quantity"], price, qty)
        conn.execute("UPDATE account SET frozen_cash = frozen_cash - %s WHERE user_id = %s", (need, uid))
        conn.execute(
            """UPDATE holding SET quantity = quantity + %s, average_cost = %s, updated_at = %s
               WHERE user_id = %s AND security_id = %s""",
            (qty, avg, now, uid, sid),
        )
    else:
        tax_rate = security["tax_rate"]
        profit = fees.realized_profit(price, qty, tax_rate, holding["average_cost"])
        credit = fees.sell_credit(price, qty, tax_rate)
        conn.execute(
            """UPDATE holding SET quantity = quantity - %s,
               frozen_quantity = frozen_quantity - %s, updated_at = %s
               WHERE user_id = %s AND security_id = %s""",
            (qty, qty, now, uid, sid),
        )
        conn.execute("UPDATE account SET available_cash = available_cash + %s WHERE user_id = %s", (credit, uid))

    conn.execute(
        "INSERT INTO trade (order_uid, realized_profit, trade_time) VALUES (%s, %s, %s)",
        (order_uid, profit, now),
    )
    conn.execute("UPDATE orders SET status = %s WHERE order_uid = %s", (ORDER_FILLED, order_uid))
    return "filled"
