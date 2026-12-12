"""Benchmark PostgreSQL indexes on a temporary local copy of project data."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import clock
from app.config import settings
from app.db import mongo
from scripts.security_interest import SQL_PATH as INTEREST_SQL
from scripts.security_interest import aggregate_event_totals

SQL_DIR = Path(__file__).resolve().parents[1] / "sql"
TABLE_COLUMNS = {
    "security_category": "category_id category_name tax_rate",
    "security": "security_id security_name category_id status",
    "trading_calendar": "calendar_date is_trading_day",
    "daily_price": "security_id trade_date open_price high_price low_price close_price volume",
    "orders": "order_uid user_id security_id side price quantity submit_time belong_date status",
    "holding": "user_id security_id quantity frozen_quantity average_cost updated_at",
}
SAMPLES = 5


@contextmanager
def scratch_server(pg_bin: Path):
    """Start a private Unix-socket server and clean it up on exit."""
    with TemporaryDirectory(prefix="im-index-", dir="/tmp") as tmp:
        data = str(Path(tmp) / "data")
        subprocess.run(
            [pg_bin / "initdb", "-D", data, "-A", "trust", "-U", "bench",
             "--encoding=UTF8", "--no-locale"],
            check=True, stdout=subprocess.DEVNULL,
        )
        pg_ctl = [pg_bin / "pg_ctl", "-D", data, "-w", "-t", "20"]
        subprocess.run(
            [*pg_ctl, "-l", str(Path(tmp) / "postgres.log"), "-o", f"-h '' -k {tmp}", "start"],
            check=True, stdout=subprocess.DEVNULL,
        )
        try:
            with psycopg.connect(
                host=tmp, dbname="postgres", user="bench", autocommit=True, row_factory=dict_row,
            ) as conn:
                yield conn
        finally:
            subprocess.run([*pg_ctl, "-m", "fast", "stop"], check=True, stdout=subprocess.DEVNULL)


def load_snapshot(target: psycopg.Connection) -> dict[str, int]:
    """Copy benchmark columns from one read-only source snapshot."""
    target.execute((SQL_DIR / "00_schema.sql").read_text(encoding="utf-8"))
    with psycopg.connect(
        settings.database_url, connect_timeout=10,
        options="-c default_transaction_read_only=on -c statement_timeout=180000",
    ) as source, target.transaction():
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        ids = source.execute(
            "SELECT user_id FROM public.orders UNION SELECT user_id FROM public.holding"
        ).fetchall()
        # Recreate only the foreign keys needed by orders and holdings.
        with target.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO users (user_id, user_name, password_hash, email, role)
                   VALUES (%s, %s, repeat('x', 60), %s, 'User')""",
                [(uid, str(uid), f"{uid}@benchmark.invalid") for (uid,) in ids],
            )
            cursor.executemany("INSERT INTO account (user_id, available_cash) VALUES (%s, 0)", ids)

        counts = {}
        for table, fields in TABLE_COLUMNS.items():
            relation = sql.Identifier("public", table)
            columns = sql.SQL(", ").join(sql.Identifier(field) for field in fields.split())
            export = sql.SQL("COPY {} ({}) TO STDOUT").format(relation, columns)
            load = sql.SQL("COPY {} ({}) FROM STDIN").format(relation, columns)
            with source.cursor().copy(export) as reader, target.cursor() as writer:
                with writer.copy(load) as copy:
                    batch = bytearray()
                    for block in reader:
                        batch.extend(block)
                        if len(batch) >= 512 * 1024:
                            copy.write(batch)
                            batch.clear()
                    if batch:
                        copy.write(batch)
                counts[table] = writer.rowcount
            print(f"Copied {table}: {counts[table]:,} rows", file=sys.stderr, flush=True)
    target.execute("VACUUM (ANALYZE)")
    return counts


def index_queries(conn: psycopg.Connection) -> dict:
    sample = conn.execute("""
        SELECT (SELECT MAX(trade_date) FROM daily_price) AS price_date,
               (SELECT MAX(belong_date) FROM orders) AS order_date,
               (SELECT belong_date FROM orders WHERE status = '待成交'
                GROUP BY belong_date ORDER BY COUNT(*) DESC, belong_date DESC LIMIT 1) AS pending_date,
               (SELECT user_id FROM orders
                GROUP BY user_id ORDER BY COUNT(*) DESC, user_id LIMIT 1) AS user_id
    """).fetchone()
    order_date = sample["order_date"] or clock.today()
    start = order_date - timedelta(days=29)
    security = conn.execute("""
        SELECT security_id FROM orders WHERE belong_date BETWEEN %s AND %s
        GROUP BY security_id ORDER BY COUNT(*) DESC, security_id LIMIT 1
    """, (start, order_date)).fetchone()
    return {
        "idx_orders_pending_belong": (
            "查某日待成交委託",
            "SELECT order_uid FROM orders WHERE belong_date = %s AND status = '待成交' ORDER BY submit_time, order_uid",
            (sample["pending_date"] or order_date,),
        ),
        "idx_orders_user_submit": (
            "查個人最近 50 筆委託",
            """SELECT o.*, s.security_name FROM orders o JOIN security s USING (security_id)
               WHERE o.user_id = %s ORDER BY o.submit_time DESC, o.order_uid DESC LIMIT 50""",
            (sample["user_id"],),
        ),
        "idx_orders_security": (
            "查單檔證券近 30 日委託量",
            "SELECT COUNT(*) FROM orders WHERE security_id = %s AND belong_date BETWEEN %s AND %s",
            (security["security_id"] if security else None, start, order_date),
        ),
        "idx_daily_price_date": (
            "查最近交易日全市場行情",
            "SELECT security_id, close_price, volume FROM daily_price WHERE trade_date = %s",
            (sample["price_date"],),
        ),
        "idx_calendar_trading": (
            "查下一個交易日",
            "SELECT MIN(calendar_date) FROM trading_calendar WHERE calendar_date > %s AND is_trading_day",
            (sample["price_date"],),
        ),
        "idx_security_name_trgm": (
            "依代號或名稱搜尋台積電",
            """SELECT s.security_id, s.security_name, s.category_id, c.category_name, s.status
               FROM security s JOIN security_category c USING (category_id)
               WHERE s.status = '啟用' AND (s.security_id LIKE %s OR s.security_name ILIKE %s)
               ORDER BY (s.security_id = %s) DESC, s.security_id LIMIT 20""",
            ("台積電%", "%台積電%", "台積電"),
        ),
    }


def plan_steps(node: dict):
    if "Relation Name" in node or "Index Name" in node:
        yield f"{node['Node Type']} {node.get('Index Name') or node['Relation Name']}"
    for child in node.get("Plans", ()):
        yield from plan_steps(child)


def measure(conn: psycopg.Connection, query: str, params: tuple) -> tuple:
    explain = "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query
    results = [
        conn.execute(explain, params or None, prepare=False).fetchone()["QUERY PLAN"][0]
        for _ in range(SAMPLES + 1)
    ][1:]  # Discard the warm-up.
    representative = sorted(results, key=lambda result: result["Execution Time"])[SAMPLES // 2]
    root = representative["Plan"]
    buffers = median(
        result["Plan"].get("Shared Hit Blocks", 0) + result["Plan"].get("Shared Read Blocks", 0)
        for result in results
    )
    return representative["Execution Time"], buffers, "; ".join(dict.fromkeys(plan_steps(root)))


def print_comparison(label: str, before: tuple, after: tuple) -> None:
    time_before, buffers_before, plan_before = before
    time_after, buffers_after, plan_after = after
    speedup = f"{time_before / time_after:.2f}×" if time_after else "—"
    print(f"| {label} | {time_before:.3f} | {time_after:.3f} | {speedup} | "
          f"{buffers_before} → {buffers_after} | {plan_before or '—'} | {plan_after or '—'} |")


def run_benchmarks(conn: psycopg.Connection, analyses: dict) -> None:
    indexes_sql = (SQL_DIR / "02_indexes.sql").read_text(encoding="utf-8")
    definitions = {
        match[1]: match[0]
        for match in re.finditer(r"CREATE INDEX IF NOT EXISTS (\w+)[^;]+;", indexes_sql)
    }
    cases = index_queries(conn)
    if definitions.keys() != cases.keys():
        raise ValueError("Update index_queries to match sql/02_indexes.sql")

    header = ("| 查詢 | 無索引 ms | 有索引 ms | 加速倍數 | 共用緩衝頁（前 → 後） | 主要存取前 | 主要存取後 |\n"
              "| --- | ---: | ---: | ---: | ---: | --- | --- |")
    print("### 逐一加上目標索引\n")
    print(header)
    for index, (label, query, params) in cases.items():
        before = measure(conn, query, params)
        conn.execute(definitions[index])
        after = measure(conn, query, params)
        conn.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(index)))
        print_comparison(f"{label}（`{index}`）", before, after)

    baseline = {label: measure(conn, query, params) for label, (query, params) in analyses.items()}
    conn.execute(indexes_sql)
    print("\n### 五項管理分析的 PostgreSQL 查詢\n")
    print(header)
    for label, (query, params) in analyses.items():
        print_comparison(label, baseline[label], measure(conn, query, params))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, help="directory containing initdb and pg_ctl")
    args = parser.parse_args()
    version_bin = Path("/Library/PostgreSQL/18/bin")
    pg_bin = args.pg_bin.resolve() if args.pg_bin else version_bin if version_bin.is_dir() else Path()

    until = clock.now()
    analyses = {
        path.stem: (path.read_text(encoding="utf-8"), ())
        for path in sorted((SQL_DIR / "analysis").glob("a[1-4]_*.sql"))
    }
    db = mongo()
    if db is not None:
        events = aggregate_event_totals(db, until - timedelta(days=7), until)
        analyses[INTEREST_SQL.stem] = (INTEREST_SQL.read_text(encoding="utf-8"), (Jsonb(events), 20))
        print(f"MongoDB 最近七天搜尋與個股瀏覽事件共 {sum(e['event_count'] for e in events):,} 筆。")
    else:
        print("MongoDB 無法連線，第 5 項分析未測量。", file=sys.stderr)

    with scratch_server(pg_bin) as conn:
        counts = load_snapshot(conn)
        version = conn.execute("SHOW server_version").fetchone()["server_version"]
        print(f"量測時間（台北） {until:%Y-%m-%d %H:%M}，量測用 PostgreSQL {version}。")
        print("快照資料量 " + "、".join(f"`{table}` {count:,} 筆" for table, count in counts.items()) + "。")
        print()
        with conn.transaction():
            run_benchmarks(conn, analyses)


if __name__ == "__main__":
    main()
