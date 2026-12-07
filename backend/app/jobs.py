"""Import market prices and settle each due trading day automatically."""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import List

import psycopg

from app import clock, market
from app.constants import ORDER_EXPIRED, ORDER_FILLED, ORDER_PENDING, RUN_DONE, RUN_FAILED, RUN_RUNNING
from app.db import connection
from app.errors import NotImplementedYet
from app.services import settlement
from crawler import prices

log = logging.getLogger(__name__)

SETTLEMENT_LOCK_NAMESPACE = 1


def _claim(conn: psycopg.Connection, d: date, now: datetime) -> bool:
    """Start a run while holding its advisory lock, including after a crash."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO trading_calendar (calendar_date, is_trading_day)
            VALUES (%s, true) ON CONFLICT (calendar_date) DO NOTHING
            """,
            (d,),
        )
        row = conn.execute(
            """
            INSERT INTO settlement_run (trade_date, status, started_at)
            VALUES (%(d)s, %(running)s, %(now)s)
            ON CONFLICT (trade_date) DO UPDATE
                SET status = EXCLUDED.status, started_at = EXCLUDED.started_at,
                    finished_at = NULL, message = NULL
                WHERE settlement_run.status <> %(done)s
                   OR NOT EXISTS (SELECT 1 FROM daily_price WHERE trade_date = %(d)s)
                   OR EXISTS (SELECT 1 FROM orders WHERE belong_date = %(d)s AND status = %(pending)s)
            RETURNING trade_date
            """,
            {"d": d, "running": RUN_RUNNING, "now": now, "done": RUN_DONE, "pending": ORDER_PENDING},
        ).fetchone()
    return row is not None


def _describe(exc: Exception) -> str:
    return exc.message if isinstance(exc, NotImplementedYet) else str(exc)


def _price_count(conn: psycopg.Connection, d: date) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM daily_price WHERE trade_date = %s", (d,)).fetchone()["n"]


def _settle_claimed_day(conn: psycopg.Connection, d: date) -> None:
    price_rows = 0
    stage = "行情匯入"
    message = None
    try:
        price_rows = _price_count(conn, d)
        if not price_rows:
            prices.import_daily_prices(conn, d)
            price_rows = _price_count(conn, d)
        if not price_rows:
            raise prices.DailyPricesUnavailable(f"{d}：資料庫沒有當日可用行情。")

        stage = "結算"
        settlement.settle_day(conn, d)
    except Exception as exc:  # Record the failure so the scheduler can retry.
        message = f"{stage}失敗：{_describe(exc)}"
        log.warning("%s: %s", d, message)

    with conn.transaction():
        counts = conn.execute(
            """
            SELECT COUNT(*) FILTER (WHERE status = %(filled)s) AS filled,
                   COUNT(*) FILTER (WHERE status = %(expired)s) AS expired,
                   COUNT(*) FILTER (WHERE status = %(pending)s) AS pending
            FROM orders WHERE belong_date = %(d)s
            """,
            {"d": d, "filled": ORDER_FILLED, "expired": ORDER_EXPIRED, "pending": ORDER_PENDING},
        ).fetchone()
        if message is None and counts["pending"]:
            message = f"結算未完成：尚有 {counts['pending']} 筆待成交委託。"
        status = RUN_DONE if message is None else RUN_FAILED
        conn.execute(
            """
            UPDATE settlement_run
            SET status = %s, finished_at = %s, price_rows = %s,
                filled_count = %s, expired_count = %s, message = %s
            WHERE trade_date = %s
            """,
            (status, clock.now(), price_rows, counts["filled"], counts["expired"], message, d),
        )
    log.info("settlement %s: %s (prices=%s filled=%s expired=%s)",
             d, status, price_rows, counts["filled"], counts["expired"])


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
            if _claim(conn, d, clock.now()):
                _settle_claimed_day(conn, d)
        finally:
            try:
                conn.execute("SELECT pg_advisory_unlock(%s, %s)", lock)
            except psycopg.Error:
                conn.close()  # Never return a connection holding a session lock to the pool.
                raise


def _due_days(conn: psycopg.Connection, now: datetime) -> List[date]:
    """Find gaps and unfinished runs after the initial historical backfill."""
    last_due = market.latest_due_trade_date(conn, now)
    if last_due is None:
        return []

    rows = conn.execute(
        """
        WITH first_run AS (
            SELECT MIN(trade_date) AS d FROM settlement_run
        ), backfill_end AS (
            SELECT MAX(trade_date) AS d FROM daily_price
            WHERE trade_date < COALESCE((SELECT d FROM first_run), %(last_due)s)
        ), candidates AS (
            SELECT %(last_due)s::date AS d
            UNION
            SELECT calendar_date FROM trading_calendar
            WHERE is_trading_day AND calendar_date <= %(last_due)s
              AND ((SELECT d FROM backfill_end) < calendar_date
                   OR ((SELECT d FROM backfill_end) IS NULL AND (SELECT d FROM first_run) IS NOT NULL))
            UNION
            SELECT trade_date FROM settlement_run WHERE trade_date <= %(last_due)s AND status <> %(done)s
            UNION
            SELECT belong_date FROM orders WHERE belong_date <= %(last_due)s AND status = %(pending)s
        )
        SELECT candidates.d FROM candidates
        LEFT JOIN settlement_run AS run ON run.trade_date = candidates.d
        WHERE run.status IS DISTINCT FROM %(done)s
           OR NOT EXISTS (SELECT 1 FROM daily_price WHERE trade_date = candidates.d)
           OR EXISTS (SELECT 1 FROM orders WHERE belong_date = candidates.d AND status = %(pending)s)
        ORDER BY candidates.d
        """,
        {"last_due": last_due, "done": RUN_DONE, "pending": ORDER_PENDING},
    ).fetchall()
    return [row["d"] for row in rows]


def catch_up() -> None:
    """Run due settlements in date order, including the 15:00 run and retries."""
    with connection() as conn:
        days = _due_days(conn, clock.now())
    for d in days:
        run_for_date(d)
