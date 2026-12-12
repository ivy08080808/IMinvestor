"""Upgrade populated trading tables using their legacy integer foreign key."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest


MIGRATIONS = Path(__file__).resolve().parents[1] / "sql/migrations"


@pytest.mark.parametrize("existing_order_uids", [False, True])
def test_uuid_keys_preserve_existing_trades(tdb, existing_order_uids):
    with tdb.transaction(force_rollback=True):
        tdb.execute("""
            CREATE SCHEMA legacy_trading;
            SET LOCAL search_path = legacy_trading, public;
            CREATE TABLE orders (order_id bigserial PRIMARY KEY, side varchar(2) NOT NULL);
            CREATE TABLE trade (
                trade_id bigserial PRIMARY KEY,
                order_id bigint NOT NULL UNIQUE REFERENCES orders (order_id),
                realized_profit numeric(16,4),
                trade_time timestamp NOT NULL
            );
            INSERT INTO orders (order_id, side) VALUES (10, '賣'), (40, '買'), (70, '買');
            INSERT INTO trade (trade_id, order_id, realized_profit, trade_time) VALUES
                (100, 40, NULL, '2031-01-03 15:01'), (250, 10, 12.34, '2031-01-03 15:02');
        """)
        if existing_order_uids:
            tdb.execute((MIGRATIONS / "0002_order_uid.sql").read_text())
            original_uids = tdb.execute("SELECT order_uid FROM orders ORDER BY order_id").fetchall()

        upgrade = (MIGRATIONS / "0003_trading_uuid_keys.sql").read_text()
        tdb.execute(upgrade)
        trades = tdb.execute("SELECT * FROM trade ORDER BY trade_time").fetchall()
        assert len(trades) == 2
        assert all(t["trade_uid"].version == 4 for t in trades)
        assert trades[0]["trade_uid"] != trades[1]["trade_uid"]
        assert set(trades[0]) == {"trade_uid", "order_uid", "realized_profit", "trade_time"}
        assert [(t["realized_profit"], t["trade_time"]) for t in trades] == [
            (None, datetime(2031, 1, 3, 15, 1)),
            (Decimal("12.34"), datetime(2031, 1, 3, 15, 2)),
        ]
        orders = tdb.execute("SELECT side, order_uid FROM orders").fetchall()
        assert len(orders) == 3
        assert next(o["order_uid"] for o in orders if o["side"] == "賣") == trades[1]["order_uid"]
        if existing_order_uids:
            assert {o["order_uid"] for o in orders} == {o["order_uid"] for o in original_uids}
            assert trades[0]["order_uid"] == original_uids[1]["order_uid"]
            assert trades[1]["order_uid"] == original_uids[0]["order_uid"]

        assert tdb.execute("""
            SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint
            WHERE conrelid IN ('orders'::regclass, 'trade'::regclass) AND contype = 'p'
            ORDER BY definition
        """).fetchall() == [
            {"definition": "PRIMARY KEY (order_uid)"}, {"definition": "PRIMARY KEY (trade_uid)"},
        ]
        tdb.execute(upgrade)
        assert tdb.execute("SELECT * FROM trade ORDER BY trade_time").fetchall() == trades

        order = tdb.execute("INSERT INTO orders (side) VALUES ('買') RETURNING order_uid").fetchone()
        with pytest.raises(psycopg.errors.CheckViolation), tdb.transaction():
            tdb.execute("INSERT INTO trade (order_uid, realized_profit, trade_time) VALUES (%s, 1, now())",
                        (order["order_uid"],))
        with pytest.raises(psycopg.errors.ForeignKeyViolation), tdb.transaction():
            tdb.execute("INSERT INTO trade (order_uid, trade_time) VALUES (%s, now())", (uuid4(),))
        with pytest.raises(psycopg.errors.UniqueViolation), tdb.transaction():
            tdb.execute("INSERT INTO trade (order_uid, trade_time) VALUES (%s, now())", (trades[0]["order_uid"],))
        trade = tdb.execute("INSERT INTO trade (order_uid, trade_time) VALUES (%s, now()) RETURNING trade_uid",
                            (order["order_uid"],)).fetchone()
        assert trade["trade_uid"].version == 4
