"""Import market prices and settle each due trading day automatically."""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import List

import psycopg

from app import clock, market
from app.constants import ORDER_PENDING
from app.db import connection
from app.services import settlement
from crawler import prices

log = logging.getLogger(__name__)

SETTLEMENT_LOCK_NAMESPACE = 1


def _import_and_settle(conn: psycopg.Connection, d: date) -> None:
    if market.settlement_finished(conn, d):
        return

    if not market.has_daily_prices(conn, d):
        prices.import_daily_prices(conn, d)
        if not market.has_daily_prices(conn, d):
            raise prices.DailyPricesUnavailable(f"{d}：資料庫沒有當日可用行情。")

    result = settlement.settle_day(conn, d)
    if not market.settlement_finished(conn, d):
        raise RuntimeError(f"{d}：結算尚未完成，仍有待成交委託或行情未就緒。")
    log.info("settlement %s: 完成 (filled=%s expired=%s)", d, result.filled, result.expired)


def run_for_date(d: date) -> None:
    """Import and settle one day, allowing only one worker to process it at a time."""
    with connection() as conn:
        # A session lock survives the individual order transactions and is
        # released by PostgreSQL if the worker loses its connection.
        lock = (SETTLEMENT_LOCK_NAMESPACE, d.toordinal())
        locked = conn.execute("SELECT pg_try_advisory_lock(%s, %s) AS locked", lock).fetchone()["locked"]
        if not locked:
            return
        try:
            _import_and_settle(conn, d)
        finally:
            try:
                conn.execute("SELECT pg_advisory_unlock(%s, %s)", lock)
            except psycopg.Error:
                conn.close()  # Never return a connection holding a session lock to the pool.
                raise


def _due_days(conn: psycopg.Connection, now: datetime) -> List[date]:
    """Find due orders and gaps since the earliest day with market data."""
    last_due = market.latest_due_trade_date(conn, now)
    if last_due is None:
        return []

    rows = conn.execute(
        """
        SELECT c.calendar_date AS d FROM trading_calendar c
        WHERE c.is_trading_day AND c.calendar_date BETWEEN
              (SELECT MIN(trade_date) FROM daily_price) AND %(last_due)s
          AND NOT EXISTS (SELECT 1 FROM daily_price p WHERE p.trade_date = c.calendar_date)
        UNION
        SELECT %(last_due)s::date AS d
        WHERE NOT EXISTS (SELECT 1 FROM daily_price WHERE trade_date = %(last_due)s)
        UNION
        SELECT belong_date AS d FROM orders
        WHERE belong_date <= %(last_due)s AND status = %(pending)s
        ORDER BY d
        """,
        {"last_due": last_due, "pending": ORDER_PENDING},
    ).fetchall()
    return [row["d"] for row in rows]


def catch_up() -> None:
    """Try every due date, then mark the scheduled job failed if any date needs retrying."""
    with connection() as conn:
        days = _due_days(conn, clock.now())
    failed = []
    for d in days:
        try:
            run_for_date(d)
        except Exception:
            log.exception("settlement %s: 失敗", d)
            failed.append(d.isoformat())
    if failed:
        raise RuntimeError("結算未完成：" + "、".join(failed))
