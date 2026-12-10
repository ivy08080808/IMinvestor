"""Account, holdings with live P&L, and trade history. Owner: 模組 C 帳務與管理.

P&L is computed at query time and never stored (report §1.1.1 (五)):

* current price  = close of the latest DAILY_PRICE row
* unrealized P&L = current×qty − est. sell fee − est. tax − avg_cost×qty
  (use ``fees.commission`` / ``fees.transaction_tax`` with the category tax rate)
* return rate    = unrealized P&L ÷ (avg_cost × qty)
* today P&L      = (current − previous close) × qty
* total assets   = available_cash + frozen_cash + Σ current×qty
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

import psycopg

from app import fees
from app.constants import SIDE_BUY
from app.errors import AppError


def get_account(conn: psycopg.Connection, user_id: int) -> Dict[str, Any]:
    """Return the ``AccountOut`` dict (implemented: needed by the status bar)."""
    row = conn.execute(
        "SELECT user_id, available_cash, frozen_cash, status FROM account WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", "找不到資金帳戶。", status_code=404)
    return row


def get_portfolio(conn: psycopg.Connection, user_id: int) -> Dict[str, Any]:
    """Holdings with quantity > 0 plus totals. Returns a ``PortfolioOut`` dict."""
    with conn.transaction():
        # A settlement updates cash and positions together. Hold the account's
        # share lock while reading both so a fill cannot split this snapshot.
        conn.execute("SELECT user_id FROM account WHERE user_id = %s FOR SHARE", (user_id,))
        account = get_account(conn, user_id)
        holdings = conn.execute(
            """SELECT h.security_id, s.security_name, h.quantity, h.frozen_quantity, h.average_cost,
                      c.tax_rate, p.close_price AS current_price, p.prev_close
               FROM holding h
               JOIN security s USING (security_id)
               JOIN security_category c USING (category_id)
               LEFT JOIN LATERAL (
                   SELECT d.close_price, LEAD(d.close_price) OVER (ORDER BY d.trade_date DESC) AS prev_close
                   FROM (
                       SELECT trade_date, close_price FROM daily_price
                       WHERE security_id = h.security_id ORDER BY trade_date DESC LIMIT 2
                   ) d
                   ORDER BY d.trade_date DESC LIMIT 1
               ) p ON true
               WHERE h.user_id = %s AND h.quantity > 0
               ORDER BY h.security_id""",
            (user_id,),
        ).fetchall()

    holdings_value = Decimal("0.00")
    for holding in holdings:
        tax_rate = holding.pop("tax_rate")
        prev_close = holding.pop("prev_close")
        price, quantity = holding["current_price"], holding["quantity"]
        value = pnl = rate = today_pnl = None
        if price is not None:
            value = fees.trade_amount(price, quantity)
            holdings_value += value
            cost = holding["average_cost"] * quantity
            pnl = (fees.sell_credit(price, quantity, tax_rate) - cost).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP,
            )
            if cost:
                rate = (pnl / cost).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            if prev_close is not None:
                today_pnl = fees.trade_amount(price - prev_close, quantity)
        holding.update(market_value=value, unrealized_pnl=pnl, return_rate=rate, today_pnl=today_pnl)

    available, frozen = account["available_cash"], account["frozen_cash"]
    return dict(holdings=holdings, available_cash=available, frozen_cash=frozen,
                holdings_value=holdings_value, total_assets=available + frozen + holdings_value)


def list_trades(
    conn: psycopg.Connection, user_id: int, limit: int = 50, offset: int = 0,
    *, date_from: Optional[date] = None, date_to: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """Trade history newest first, bounded by inclusive Taipei trade dates.

    TRADE stores only order_id / realized_profit / trade_time; price, quantity,
    side come from ORDERS, and amount / fee / tax are recomputed with ``app.fees``
    (report §2.2: derived values are not stored).
    """
    rows = conn.execute(
        """SELECT t.trade_id, o.order_uid AS order_id, o.security_id, s.security_name, o.side, o.price,
                  o.quantity, c.tax_rate, t.realized_profit, t.trade_time
           FROM trade t JOIN orders o USING (order_id)
           JOIN security s ON s.security_id = o.security_id
           JOIN security_category c ON c.category_id = s.category_id
           WHERE o.user_id = %(uid)s
             AND (%(date_from)s::date IS NULL OR t.trade_time >= %(date_from)s::date)
             AND (%(date_to)s::date IS NULL OR t.trade_time < %(date_to)s::date + 1)
           ORDER BY t.trade_time DESC, t.trade_id DESC LIMIT %(limit)s OFFSET %(offset)s""",
        {"uid": user_id, "date_from": date_from, "date_to": date_to, "limit": limit, "offset": offset},
    ).fetchall()
    for row in rows:
        tax_rate = row.pop("tax_rate")
        amount = fees.trade_amount(row["price"], row["quantity"])
        fee = fees.commission(amount)
        buy = row["side"] == SIDE_BUY
        tax = Decimal("0") if buy else fees.transaction_tax(amount, tax_rate)
        row.update(amount=amount, fee=fee, tax=tax, net_amount=-(amount + fee) if buy else amount - fee - tax)
    return rows
