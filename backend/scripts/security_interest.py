"""Rank securities by search and detail-view events for the analytics report."""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path

from psycopg.types.json import Jsonb

from app import clock
from app.db import connect_direct, mongo
from app.services.behavior_log import COLLECTION

SQL_PATH = Path(__file__).resolve().parents[1] / "sql" / "analysis" / "a5_security_interest.sql"
OUTPUT_COLUMNS = ("security_id", "security_name", "search_count", "view_count", "interest_count")


def aggregate_event_totals(db, since: datetime, until: datetime) -> list[dict]:
    """Group existing events using the naive Taipei bounds used by the writer."""
    pipeline = [
        {"$match": {
            "ts": {"$gte": since, "$lt": until},
            "$or": [
                {"type": "search", "query": {"$type": "string"}},
                {"type": "view_security", "security_id": {"$type": "string"}},
            ],
        }},
        {"$group": {
            "_id": {
                "event_type": "$type",
                "keyword": {"$cond": [{"$eq": ["$type", "search"]}, "$query", "$security_id"]},
            },
            "event_count": {"$sum": 1},
        }},
        {"$project": {
            "_id": 0,
            "event_type": "$_id.event_type",
            "keyword": "$_id.keyword",
            "event_count": 1,
        }},
    ]
    with db[COLLECTION].aggregate(pipeline, allowDiskUse=True) as cursor:
        return list(cursor)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7, help="days of events to include")
    parser.add_argument("--limit", type=int, default=20, help="maximum securities to show")
    args = parser.parse_args()
    if args.days < 1 or args.limit < 1:
        parser.error("--days and --limit must be positive integers")

    db = mongo()
    if db is None:
        raise SystemExit("MongoDB is not reachable; check MONGO_URL")

    until = clock.now()
    event_totals = aggregate_event_totals(db, until - timedelta(days=args.days), until)
    with connect_direct() as conn:
        rows = conn.execute(SQL_PATH.read_text(encoding="utf-8"), (Jsonb(event_totals), args.limit))
        writer = csv.writer(sys.stdout)
        writer.writerow(OUTPUT_COLUMNS)
        writer.writerows([row[column] for column in OUTPUT_COLUMNS] for row in rows)


if __name__ == "__main__":
    main()
