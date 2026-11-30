"""Regression tests for the crawler's DB writes (no network: TWSE calls are mocked).

The 15:00 job passes a dict_row connection (app.db) while scripts pass a
default tuple-row connection; both must work.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterator, List
from unittest.mock import Mock

import psycopg
import pytest

from app import clock, market
from app.config import settings
from crawler import holidays, prices, securities, twse_client

DAY = date(2031, 2, 3)   # far-future date so real data never collides

ISIN_ROWS: List[Dict[str, Any]] = [
    {"security_id": "9990", "security_name": "測試股", "cfi_code": "ESVUFR"},
    {"security_id": "00999B", "security_name": "測試債", "cfi_code": "CEOGBU"},
    {"security_id": "9991A", "security_name": "測試特別股", "cfi_code": "EPNRAR"},  # skipped
]

MI_INDEX: Dict[str, Any] = {
    "stat": "OK",
    "tables": [
        {"title": "價格指數", "fields": ["指數"], "data": [["x"]]},
        {
            "title": "每日收盤行情(全部(不含權證、牛熊證、可展延牛熊證))",
            "fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額",
                       "開盤價", "最高價", "最低價", "收盤價"],
            "data": [
                ["9990", "測試股", "1,234,000", "10", "0", "100.00", "105.00", "99.50", "104.00"],
                ["00999B", "測試債", "0", "0", "0", "--", "--", "--", "--"],   # no trade
                ["8888", "不在 SECURITY", "1,000", "1", "0", "10", "10", "10", "10"],
            ],
        },
    ],
}


@pytest.fixture
def tuple_conn() -> Iterator[psycopg.Connection]:
    """A default (tuple-row) connection, as scripts/backfill.py uses; rolled back."""
    try:
        c = psycopg.connect(settings.database_url)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL not available (see README 安裝)")
    with c:
        with c.transaction(force_rollback=True):
            yield c


def _mock_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(securities, "fetch_isin_list", lambda: ISIN_ROWS)
    monkeypatch.setattr(prices, "fetch_mi_index", lambda d, use_cache=True: MI_INDEX)


def _sync_and_import(conn: psycopg.Connection) -> int:
    assert securities.sync_securities(conn) == 2          # special share skipped
    assert securities.sync_securities(conn) == 0          # idempotent: no new rows
    return prices.import_daily_prices(conn, DAY)


@pytest.mark.parametrize("fixture_name", ["conn", "tuple_conn"])
def test_sync_and_import_work_with_any_row_factory(
    fixture_name: str, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = request.getfixturevalue(fixture_name)
    _mock_network(monkeypatch)

    assert _sync_and_import(conn) == 1                    # only 9990 traded and is known
    row = conn.execute(
        "SELECT open_price, high_price, low_price, close_price, volume "
        "FROM daily_price WHERE security_id = '9990' AND trade_date = %s",
        (DAY,),
    ).fetchone()
    assert tuple(row.values() if isinstance(row, dict) else row) == (
        Decimal("100.00"), Decimal("105.00"), Decimal("99.50"), Decimal("104.00"), 1234000,
    )
    # re-import is idempotent
    assert prices.import_daily_prices(conn, DAY) == 0


def test_holidays_fill_gap_when_twse_only_lists_next_year(conn, monkeypatch):
    friday = date(2031, 11, 28)
    monday = date(2031, 12, 1)
    holiday = date(2032, 1, 1)
    monkeypatch.setattr(clock, "now", lambda: datetime(2031, 11, 28, 15))
    monkeypatch.setattr(holidays, "_fetch_holiday_rows", lambda: [[holiday.isoformat(), "開國紀念日"]])
    conn.execute("INSERT INTO trading_calendar VALUES (%s, false)", (date(2031, 12, 2),))

    holidays.sync_holidays(conn)

    assert market.next_trading_day(conn, friday) == monday
    assert not market.is_trading_day(conn, date(2031, 12, 2))
    assert not market.is_trading_day(conn, holiday)


def test_import_reports_empty_market_response(conn, monkeypatch):
    monkeypatch.setattr(prices, "fetch_mi_index", lambda _day: {"stat": "no data"})
    with pytest.raises(prices.DailyPricesUnavailable):
        prices.import_daily_prices(conn, DAY)


def test_retry_replaces_cached_ok_response_without_prices(tmp_path, monkeypatch):
    monkeypatch.setattr(twse_client, "CACHE_DIR", tmp_path)
    path = tmp_path / "MI_INDEX" / f"{DAY:%Y%m%d}.json"
    path.parent.mkdir()
    path.write_text('{"stat":"OK","tables":[]}', encoding="utf-8")
    get = Mock()
    get.return_value.json.return_value = MI_INDEX
    monkeypatch.setattr(twse_client, "get", get)

    assert prices.fetch_mi_index(DAY) == MI_INDEX
    assert prices.fetch_mi_index(DAY) == MI_INDEX
    get.assert_called_once()
