"""Shared fixtures. DB tests run inside a transaction that is always rolled back."""

from __future__ import annotations

from typing import Iterator

import psycopg
import pytest

from app.db import connect_direct


@pytest.fixture
def conn() -> Iterator[psycopg.Connection]:
    """A connection whose changes are discarded after the test (skips if no DB)."""
    try:
        c = connect_direct()
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL not available (see README 安裝)")
    with c:
        with c.transaction(force_rollback=True):
            yield c


@pytest.fixture(scope="session")
def trading_dsn():
    """Create a unique database for tests that need real commits."""
    from pathlib import Path
    from uuid import uuid4

    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from app.config import settings

    try:
        maintenance = psycopg.connect(settings.database_url, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL not available")
    dbname = "iminvestor_test_" + uuid4().hex
    dsn = make_conninfo(settings.database_url, dbname=dbname)
    with maintenance:
        maintenance.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
        try:
            with psycopg.connect(dsn, autocommit=True) as setup:
                sql_dir = Path(__file__).resolve().parents[1] / "sql"
                for prefix in ("00", "01", "02", "03"):
                    script = next(sql_dir.glob(prefix + "_*.sql"))
                    setup.execute(script.read_text(encoding="utf-8"))
            yield dsn
        finally:
            maintenance.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


@pytest.fixture
def make_conn(trading_dsn):
    """Return a fresh connection with bounded waits for concurrency tests."""
    from psycopg.rows import dict_row

    def connect():
        return psycopg.connect(trading_dsn, autocommit=True, row_factory=dict_row,
                               options="-c statement_timeout=5000")

    return connect


@pytest.fixture
def tdb(make_conn, monkeypatch):
    """Seed committed data and check reservations after each trading test."""
    from datetime import datetime

    from app import clock, fees
    from app.constants import ORDER_PENDING, SECURITY_DISABLED, SIDE_BUY, SIDE_SELL

    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 1, 3, 10))
    with make_conn() as db:
        db.execute("""TRUNCATE settlement_run, trade, orders, watchlist, holding, account,
                    users, daily_price, security, trading_calendar RESTART IDENTITY""")
        db.execute("""INSERT INTO trading_calendar VALUES ('2031-01-02', true),
                    ('2031-01-03', true), ('2031-01-04', false), ('2031-01-05', false),
                    ('2031-01-06', true)""")
        db.execute("""INSERT INTO security (security_id, security_name, category_id)
                    VALUES ('2330', '測試股', 1), ('0050', '測試 ETF', 2),
                    ('00679B', '測試債券 ETF', 3), ('9999', '停用證券', 1),
                    ('NOPRICE', '無行情', 1)""")
        db.execute("UPDATE security SET status = %s WHERE security_id = '9999'", (SECURITY_DISABLED,))
        db.execute("""INSERT INTO daily_price
                    (security_id, trade_date, open_price, high_price, low_price, close_price, volume)
                    SELECT sid, '2031-01-02', close, close + 2, close - 2, close, 1000
                    FROM (VALUES ('2330', 100), ('0050', 50), ('00679B', 30)) AS p(sid, close)""")
        db.execute("""INSERT INTO users (user_name, password_hash, email, role)
                    VALUES ('trader', %s, 'trader@example.test', 'User'),
                           ('manager', %s, 'manager@example.test', 'Admin')""", ("x" * 60, "x" * 60))
        db.execute("INSERT INTO account (user_id, available_cash) VALUES (1, 1000000)")
        yield db

        pending = db.execute(
            "SELECT user_id, security_id, side, price, quantity FROM orders WHERE status = %s", (ORDER_PENDING,)
        ).fetchall()
        accounts = db.execute("SELECT user_id, frozen_cash FROM account").fetchall()
        positions = db.execute("SELECT user_id, security_id, frozen_quantity FROM holding").fetchall()
        assert {o["user_id"] for o in pending} <= {a["user_id"] for a in accounts}
        assert {(o["user_id"], o["security_id"]) for o in pending if o["side"] == SIDE_SELL} <= {
            (h["user_id"], h["security_id"]) for h in positions
        }
        for a in accounts:
            assert a["frozen_cash"] == sum(fees.buy_freeze_amount(o["price"], o["quantity"])
                                           for o in pending if o["side"] == SIDE_BUY
                                           and o["user_id"] == a["user_id"])
        for h in positions:
            assert h["frozen_quantity"] == sum(o["quantity"] for o in pending if o["side"] == SIDE_SELL
                                               and o["user_id"] == h["user_id"]
                                               and o["security_id"] == h["security_id"])
