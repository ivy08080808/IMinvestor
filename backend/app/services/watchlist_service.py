"""Watchlist. Owner: 模組 C 帳務與管理."""

from __future__ import annotations

from typing import Any, Dict, List

import psycopg

from app.constants import SECURITY_ACTIVE
from app.errors import AppError
from app.services import quote_service


def list_watchlist(conn: psycopg.Connection, user_id: int) -> List[Dict[str, Any]]:
    """Fetch quotes for the user's active watchlist entries."""
    rows = conn.execute(
        """SELECT w.security_id FROM watchlist w JOIN security s USING (security_id)
           WHERE w.user_id = %s AND s.status = %s ORDER BY w.security_id""",
        (user_id, SECURITY_ACTIVE),
    ).fetchall()
    return quote_service.get_quotes(conn, [row["security_id"] for row in rows])


def add(conn: psycopg.Connection, user_id: int, security_id: str) -> None:
    """Add an active security, accepting an existing watchlist entry."""
    row = conn.execute(
        """WITH active AS (
               SELECT security_id FROM security WHERE security_id = %s AND status = %s
           ), added AS (
               INSERT INTO watchlist (user_id, security_id)
               SELECT %s, security_id FROM active ON CONFLICT DO NOTHING
           )
           SELECT EXISTS (SELECT 1 FROM active) AS found""",
        (security_id, SECURITY_ACTIVE, user_id),
    ).fetchone()
    if not row["found"]:
        raise AppError("NOT_FOUND", "找不到啟用中的證券。", 404)


def remove(conn: psycopg.Connection, user_id: int, security_id: str) -> None:
    """Remove a watchlist entry if it exists."""
    conn.execute("DELETE FROM watchlist WHERE user_id = %s AND security_id = %s", (user_id, security_id))
