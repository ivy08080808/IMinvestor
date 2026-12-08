"""The market dashboard ranks securities from one trading date."""

from datetime import date
from decimal import Decimal

from app.constants import CATEGORY_STOCK, SECURITY_ACTIVE, SECURITY_DISABLED
from app.services.quote_service import get_top_volume_quotes


def test_top_volume_uses_latest_date_and_active_securities(conn):
    previous = date(2099, 12, 1)
    latest = date(2099, 12, 2)
    ids = [f"TOP{rank:02}" for rank in range(1, 13)]
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO trading_calendar VALUES (%s, true)", [(previous,), (latest,)])
        securities = [(sid, sid, CATEGORY_STOCK, SECURITY_ACTIVE) for sid in [*ids, "TOPOLD"]]
        securities.append(("TOPSTOP", "停用測試股", CATEGORY_STOCK, SECURITY_DISABLED))
        cur.executemany(
            "INSERT INTO security (security_id, security_name, category_id, status) VALUES (%s, %s, %s, %s)",
            securities,
        )
        prices = [(sid, latest, 102, 1200 - max(1, index) * 10) for index, sid in enumerate(ids)]
        prices.extend([
            ("TOPOLD", previous, 100, 5000),
            (ids[0], previous, 100, 1000),
            ("TOPSTOP", latest, 102, 5000),
        ])
        cur.executemany(
            """
            INSERT INTO daily_price (security_id, trade_date, open_price, high_price, low_price, close_price, volume)
            VALUES (%s, %s, 101, 105, 95, %s, %s)
            """,
            prices,
        )

    rows = get_top_volume_quotes(conn)

    assert [row["security_id"] for row in rows] == ids[:10]
    assert {row["trade_date"] for row in rows} == {latest}
    assert rows[0]["prev_close"] == Decimal("100.00")
    assert rows[0]["change_pct"] == Decimal("2.00")
    assert rows[1]["prev_close"] is None
