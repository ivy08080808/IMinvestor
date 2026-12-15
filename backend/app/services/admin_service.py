"""Admin (業務經營者) functions. Owner: 模組 C 帳務與管理.

Users are never deleted: freezing the ACCOUNT is the only way to disable one
(plan §7). Securities are never deleted either: set status '停用'.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import psycopg

from psycopg import sql
from psycopg.errors import ForeignKeyViolation, NumericValueOutOfRange, UniqueViolation

from app import clock, jobs, market
from app.constants import ORDER_EXPIRED, ORDER_FILLED, ORDER_PENDING, SETTLEMENT_OVERDUE_TIME, SETTLEMENT_TIME
from app.errors import AppError
from app.services.quote_service import _escape_like


def _get_security(conn: psycopg.Connection, security_id: str) -> Dict[str, Any]:
    """Return the security with its category name."""
    row = conn.execute(
        """SELECT s.security_id, s.security_name, s.category_id, c.category_name, s.status
           FROM security s JOIN security_category c USING (category_id)
           WHERE s.security_id = %s""",
        (security_id,),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", "找不到證券。", 404)
    return row


# ---- securities ---------------------------------------------------------------
def list_securities(
    conn: psycopg.Connection, keyword: Optional[str], limit: int = 50, offset: int = 0
) -> List[Dict[str, Any]]:
    """All securities including disabled ones (``SecurityOut`` dicts)."""
    pattern = _escape_like((keyword or "").strip())
    return conn.execute(
        """SELECT s.security_id, s.security_name, s.category_id, c.category_name, s.status
           FROM security s JOIN security_category c USING (category_id)
           WHERE s.security_id LIKE %(prefix)s OR s.security_name ILIKE %(name)s
           ORDER BY s.security_id LIMIT %(limit)s OFFSET %(offset)s""",
        {"prefix": pattern + "%", "name": "%" + pattern + "%", "limit": limit, "offset": offset},
    ).fetchall()


def create_security(conn: psycopg.Connection, data: Dict[str, Any]) -> Dict[str, Any]:
    """INSERT a security; duplicate id -> AppError("DUPLICATE", 409)."""
    try:
        with conn.transaction():
            conn.execute(
                """INSERT INTO security (security_id, security_name, category_id, status)
                   VALUES (%(security_id)s, %(security_name)s, %(category_id)s, %(status)s)""",
                data,
            )
            return _get_security(conn, data["security_id"])
    except UniqueViolation as exc:
        raise AppError("DUPLICATE", "證券代號已存在。", 409) from exc
    except (ForeignKeyViolation, NumericValueOutOfRange) as exc:
        raise AppError("INVALID_CATEGORY", "找不到證券類別。", 400) from exc


def update_security(conn: psycopg.Connection, security_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """UPDATE name / category / status (only the provided fields)."""
    fields = [name for name in ("security_name", "category_id", "status") if name in data]
    if not fields:
        return _get_security(conn, security_id)
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(name)) for name in fields
    )
    try:
        with conn.transaction():
            conn.execute(
                sql.SQL("UPDATE security SET {} WHERE security_id = %s").format(assignments),
                [data[name] for name in fields] + [security_id],
            )
            return _get_security(conn, security_id)
    except (ForeignKeyViolation, NumericValueOutOfRange) as exc:
        raise AppError("INVALID_CATEGORY", "找不到證券類別。", 400) from exc


# ---- trading calendar ---------------------------------------------------------
def list_calendar(conn: psycopg.Connection, date_from: date, date_to: date) -> List[Dict[str, Any]]:
    """Calendar rows in a range (``CalendarDayOut`` dicts)."""
    return conn.execute(
        """SELECT calendar_date,
                  (is_trading_day AND EXTRACT(ISODOW FROM calendar_date) < 6) AS is_trading_day
           FROM trading_calendar
           WHERE calendar_date BETWEEN %s AND %s ORDER BY calendar_date""",
        (date_from, date_to),
    ).fetchall()


def upsert_calendar_day(conn: psycopg.Connection, calendar_date: date, is_trading_day: bool) -> Dict[str, Any]:
    """Change a calendar day and reassign affected pending orders atomically."""
    if calendar_date.weekday() >= 5 and is_trading_day:
        raise AppError("WEEKEND_CLOSED", "週六、週日固定休市。", 400)
    with conn.transaction():
        market.lock_calendar_assignment(conn, editing=True)
        today = clock.today()
        has_pending = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM orders WHERE belong_date = %s AND status = %s) AS pending",
            (calendar_date, ORDER_PENDING),
        ).fetchone()["pending"]
        if calendar_date <= today:
            # Allow correcting an erroneous historical opening even after all
            # affected orders have been cancelled.
            if calendar_date == today or is_trading_day:
                raise AppError("PAST_DATE", "歷史日期僅能更正為休市。", 400)
            claimed = conn.execute(
                "SELECT pg_try_advisory_xact_lock(%s, %s) AS locked",
                (jobs.SETTLEMENT_LOCK_NAMESPACE, calendar_date.toordinal()),
            ).fetchone()["locked"]
            if not claimed:
                raise AppError("SETTLING", "此日期正在結算，請稍後再試。", 409)
            if market.has_daily_prices(conn, calendar_date):
                raise AppError("PAST_DATE", "已匯入行情的歷史日期不可修改。", 400)
            historical_day = conn.execute(
                """SELECT is_trading_day,
                          EXISTS (SELECT 1 FROM orders JOIN trade USING (order_uid)
                                  WHERE belong_date = %s) AS has_trades
                   FROM trading_calendar WHERE calendar_date = %s""",
                (calendar_date, calendar_date),
            ).fetchone()
            if not historical_day or not historical_day["is_trading_day"] or historical_day["has_trades"]:
                raise AppError("PAST_DATE", "只能更正已登錄且無成交紀錄的歷史交易日。", 400)

        # Insert missing days before locking so concurrent creators use the
        # same row lock as edits, even when the date was initially absent.
        inserted = conn.execute(
            """INSERT INTO trading_calendar (calendar_date, is_trading_day) VALUES (%s, %s)
               ON CONFLICT (calendar_date) DO NOTHING RETURNING calendar_date, is_trading_day""",
            (calendar_date, is_trading_day),
        ).fetchone()
        existing = inserted or conn.execute(
            """SELECT calendar_date, is_trading_day FROM trading_calendar
               WHERE calendar_date = %s FOR UPDATE""",
            (calendar_date,),
        ).fetchone()
        if not is_trading_day and has_pending:
            # Lock calendar rows in date order before touching pending orders.
            next_day = market.next_trading_day(conn, calendar_date, lock=True)
            conn.execute(
                """UPDATE orders SET belong_date = %s
                   WHERE belong_date = %s AND status = %s""",
                (next_day, calendar_date, ORDER_PENDING),
            )
        elif is_trading_day and (inserted is not None or not existing["is_trading_day"]):
            # Only orders submitted between the previous trading cutoff and the
            # reopened day's cutoff now belong to this day.
            conn.execute(
                """UPDATE orders SET belong_date = %(day)s
                   WHERE status = %(pending)s
                     AND belong_date = (
                         SELECT MIN(calendar_date) FROM trading_calendar
                         WHERE calendar_date > %(day)s AND is_trading_day
                           AND EXTRACT(ISODOW FROM calendar_date) < 6
                     )
                     AND submit_time < %(cutoff)s
                     AND submit_time >= COALESCE((
                         SELECT MAX(calendar_date) + %(cutoff_time)s::time
                         FROM trading_calendar WHERE calendar_date < %(day)s AND is_trading_day
                           AND EXTRACT(ISODOW FROM calendar_date) < 6
                     ), '-infinity'::timestamp)""",
                {"day": calendar_date, "pending": ORDER_PENDING,
                 "cutoff": datetime.combine(calendar_date, SETTLEMENT_TIME), "cutoff_time": SETTLEMENT_TIME},
            )
        return conn.execute(
            """UPDATE trading_calendar SET is_trading_day = %s WHERE calendar_date = %s
               RETURNING calendar_date, is_trading_day""",
            (is_trading_day, calendar_date),
        ).fetchone()


# ---- users / accounts ---------------------------------------------------------
def list_users(
    conn: psycopg.Connection, keyword: Optional[str], limit: int = 50, offset: int = 0
) -> List[Dict[str, Any]]:
    """Users with account status and cash (``UserSummaryOut`` dicts)."""
    pattern = "%" + _escape_like((keyword or "").strip()) + "%"
    return conn.execute(
        """SELECT u.user_id, u.user_name, u.email, u.role, a.status AS account_status,
                  a.available_cash, a.frozen_cash
           FROM users u LEFT JOIN account a USING (user_id)
           WHERE u.user_name ILIKE %(pattern)s OR u.email ILIKE %(pattern)s
           ORDER BY u.user_id LIMIT %(limit)s OFFSET %(offset)s""",
        {"pattern": pattern, "limit": limit, "offset": offset},
    ).fetchall()


def set_account_status(conn: psycopg.Connection, user_id: int, status: str) -> Dict[str, Any]:
    """Freeze or unfreeze the account under the same row lock as placement."""
    with conn.transaction():
        account = conn.execute("SELECT user_id FROM account WHERE user_id = %s FOR UPDATE", (user_id,)).fetchone()
        if account is None:
            raise AppError("NOT_FOUND", "找不到資金帳戶。", 404)
        return conn.execute(
            """UPDATE account SET status = %s WHERE user_id = %s
               RETURNING user_id, available_cash, frozen_cash, status""",
            (status, user_id),
        ).fetchone()


# ---- statistics ---------------------------------------------------------------
def security_stats(
    conn: psycopg.Connection, date_from: date, date_to: date, limit: int = 50
) -> List[Dict[str, Any]]:
    """Compute fill rate among filled and expired orders, excluding pending and cancelled."""
    return conn.execute(
        """SELECT o.security_id, s.security_name, COUNT(*) AS order_count,
                  COUNT(*) FILTER (WHERE o.status = %(filled)s) AS filled_count,
                  ROUND(COUNT(*) FILTER (WHERE o.status = %(filled)s)::numeric
                        / NULLIF(COUNT(*) FILTER (WHERE o.status IN (%(filled)s, %(expired)s)), 0), 4)
                    AS fill_rate,
                  COALESCE(SUM(o.quantity) FILTER (WHERE o.status = %(filled)s), 0) AS filled_shares
           FROM orders o JOIN security s USING (security_id)
           WHERE o.belong_date BETWEEN %(start)s AND %(end)s
           GROUP BY o.security_id, s.security_name
           ORDER BY order_count DESC, o.security_id LIMIT %(limit)s""",
        {"filled": ORDER_FILLED, "expired": ORDER_EXPIRED, "start": date_from, "end": date_to, "limit": limit},
    ).fetchall()


# ---- overdue orders ----------------------------------------------------------
def _overdue_through() -> date:
    now = clock.now()
    return now.date() if now.time() >= SETTLEMENT_OVERDUE_TIME else now.date() - timedelta(days=1)


def list_overdue_order_days(
    conn: psycopg.Connection, limit: int = 50, offset: int = 0
) -> List[Dict[str, Any]]:
    """Count pending orders per overdue belong date, newest date first."""
    return conn.execute(
        """
        SELECT belong_date, COUNT(*) AS pending_count FROM orders
        WHERE belong_date <= %s AND status = %s
        GROUP BY belong_date ORDER BY belong_date DESC LIMIT %s OFFSET %s
        """,
        (_overdue_through(), ORDER_PENDING, limit, offset),
    ).fetchall()


def list_overdue_orders(
    conn: psycopg.Connection, belong_date: date, limit: int = 50, offset: int = 0
) -> List[Dict[str, Any]]:
    """Return only orders that are still pending on the requested overdue date."""
    if belong_date > _overdue_through():
        return []
    return conn.execute(
        """
        SELECT o.order_uid, u.user_name, o.security_id, s.security_name, o.side,
               o.price, o.quantity, o.submit_time, o.belong_date, o.status, o.expiry_reason
        FROM orders o JOIN users u USING (user_id) JOIN security s USING (security_id)
        WHERE o.belong_date = %s AND o.status = %s
        ORDER BY o.submit_time DESC, o.order_uid DESC LIMIT %s OFFSET %s
        """,
        (belong_date, ORDER_PENDING, limit, offset),
    ).fetchall()
