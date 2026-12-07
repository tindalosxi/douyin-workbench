"""把 SQLite 工作台库复制到 PostgreSQL。

用途：
  python tools/sqlite_to_pg.py --dry-run
  python tools/sqlite_to_pg.py --pg-url postgresql://user:pass@host:5432/lct

只做 schema + 数据复制，不切换运行中的服务；切换前请先停写并备份。
需要 psycopg：pip install "psycopg[binary]"。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from core import db  # noqa: E402


INTEGER_TYPES = {"INTEGER", "INT", "BIGINT", "SMALLINT", "TINYINT"}
REAL_TYPES = {"REAL", "FLOAT", "DOUBLE", "NUMERIC", "DECIMAL"}
BLOB_TYPES = {"BLOB"}


def quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def sqlite_tables(connection):
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row[0] for row in rows]


def column_ddl(connection, table, column, allow_primary=True):
    name, ctype, notnull, default, pk = column[1], (column[2] or "").upper(), column[3], column[4], column[5]
    base = ctype.split("(")[0].strip()
    if base in INTEGER_TYPES:
        pgtype = "BIGINT"
    elif base in REAL_TYPES:
        pgtype = "DOUBLE PRECISION"
    elif base in BLOB_TYPES:
        pgtype = "BYTEA"
    else:
        pgtype = "TEXT"
    pieces = [quote_ident(name)]
    if pk == 1 and base in INTEGER_TYPES and allow_primary:
        pieces = [quote_ident(name), "BIGSERIAL"]
    else:
        pieces.append(pgtype)
    if notnull and not (pk == 1 and base in INTEGER_TYPES and allow_primary):
        pieces.append("NOT NULL")
    if default is not None and not (pk == 1 and base in INTEGER_TYPES and allow_primary):
        raw = str(default).strip()
        if raw.upper() in ("CURRENT_TIMESTAMP", "CURRENT_DATE", "CURRENT_TIME"):
            pieces.append("DEFAULT " + raw.upper())
        elif raw.upper() == "NULL":
            pieces.append("DEFAULT NULL")
        elif raw.replace(".", "", 1).lstrip("-").isdigit():
            pieces.append("DEFAULT " + raw)
        elif raw.startswith("'") and raw.endswith("'"):
            pieces.append("DEFAULT " + raw)
        else:
            # SQLite 表达式（如 datetime('now')）不直接搬运，交给应用层默认值。
            pass
    if pk == 1 and allow_primary:
        pieces.append("PRIMARY KEY")
    return " ".join(pieces)


def build_schema(connection):
    """返回 (DDL 列表, 索引 DDL 列表)。不依赖 psycopg，方便单测。"""
    tables = sqlite_tables(connection)
    table_ddls, index_ddls = [], []
    for table in tables:
        columns = connection.execute("PRAGMA table_info(%s)" % quote_ident(table)).fetchall()
        if not columns:
            continue
        pk_cols = [column[1] for column in columns if column[5]]
        single_pk = len(pk_cols) <= 1
        defs = [column_ddl(connection, table, column, allow_primary=single_pk) for column in columns]
        # 复合主键
        if len(pk_cols) > 1:
            defs.append("PRIMARY KEY (%s)" % ", ".join(quote_ident(c) for c in pk_cols))
        table_ddls.append("CREATE TABLE IF NOT EXISTS %s (\n  %s\n);" % (
            quote_ident(table), ",\n  ".join(defs)))
        # 普通索引和唯一索引
        indexes = connection.execute("PRAGMA index_list(%s)" % quote_ident(table)).fetchall()
        for index in indexes:
            index_name, unique, origin = index[1], index[2], index[3]
            if origin == "pk" or str(index_name).startswith("sqlite_autoindex"):
                continue
            cols = [row[2] for row in connection.execute(
                "PRAGMA index_info(%s)" % quote_ident(index_name)).fetchall() if row[2]]
            if not cols:
                continue
            index_ddls.append("CREATE %sINDEX IF NOT EXISTS %s ON %s (%s);" % (
                "UNIQUE " if unique else "", quote_ident(index_name), quote_ident(table),
                ", ".join(quote_ident(c) for c in cols)))
    return table_ddls, index_ddls


def copy_table(sqlite_connection, pg_connection, table, batch=500):
    columns = [row[1] for row in sqlite_connection.execute(
        "PRAGMA table_info(%s)" % quote_ident(table)).fetchall()]
    if not columns:
        return 0
    column_sql = ", ".join(quote_ident(c) for c in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    select_sql = "SELECT %s FROM %s" % (column_sql, quote_ident(table))
    insert_sql = "INSERT INTO %s (%s) VALUES (%s) ON CONFLICT DO NOTHING" % (
        quote_ident(table), column_sql, placeholders)
    total = 0
    cursor = sqlite_connection.execute(select_sql)
    with pg_connection.cursor() as pg_cursor:
        while True:
            rows = cursor.fetchmany(batch)
            if not rows:
                break
            pg_cursor.executemany(insert_sql, [tuple(row) for row in rows])
            total += len(rows)
    return total


def reset_sequences(pg_connection, tables):
    with pg_connection.cursor() as cursor:
        for table in tables:
            cursor.execute(
                "SELECT pg_get_serial_sequence(%s, 'id')", (table,))
            seq = cursor.fetchone()[0]
            if not seq:
                continue
            cursor.execute(
                "SELECT setval(%s, COALESCE((SELECT MAX(id) FROM {table}), 1), "
                "(SELECT COUNT(*) FROM {table}) > 0)".format(table=quote_ident(table)),
                (seq,))


def migrate(sqlite_path, pg_url, dry_run=False, truncate=False):
    import psycopg  # 可选依赖，只有真正迁移时需要

    sqlite_connection = sqlite3.connect("file:%s?mode=ro" % sqlite_path, uri=True)
    sqlite_connection.row_factory = sqlite3.Row
    try:
        tables = sqlite_tables(sqlite_connection)
        table_ddls, index_ddls = build_schema(sqlite_connection)
        if dry_run:
            print("\n".join(table_ddls + index_ddls))
            return {"tables": len(tables), "rows": None, "dry_run": True}
        with psycopg.connect(pg_url) as pg_connection:
            with pg_connection.cursor() as cursor:
                for statement in table_ddls + index_ddls:
                    cursor.execute(statement)
                if truncate:
                    for table in reversed(tables):
                        cursor.execute("TRUNCATE TABLE %s CASCADE" % quote_ident(table))
            pg_connection.commit()
            counts = {}
            for table in tables:
                counts[table] = copy_table(sqlite_connection, pg_connection, table)
            pg_connection.commit()
            reset_sequences(pg_connection, [
                table for table in tables
                if any(row[1] == "id" for row in sqlite_connection.execute(
                    "PRAGMA table_info(%s)" % quote_ident(table)).fetchall())
            ])
            pg_connection.commit()
        return {"tables": len(tables), "rows": counts, "dry_run": False}
    finally:
        sqlite_connection.close()


def main():
    parser = argparse.ArgumentParser(description="SQLite -> PostgreSQL 迁移")
    parser.add_argument("--sqlite", default=db.DB_PATH, help="SQLite 路径，默认 data/workbench.db")
    parser.add_argument("--pg-url", default=os.environ.get("LCT_PG_URL", ""),
                        help="PostgreSQL DSN；默认读 LCT_PG_URL")
    parser.add_argument("--dry-run", action="store_true", help="只打印 DDL")
    parser.add_argument("--truncate", action="store_true", help="迁移前清空目标表（谨慎）")
    args = parser.parse_args()
    if not os.path.isfile(args.sqlite):
        print("SQLite 不存在：%s" % args.sqlite, file=sys.stderr)
        return 2
    if not args.dry_run and not args.pg_url:
        print("缺少 --pg-url 或 LCT_PG_URL。", file=sys.stderr)
        return 2
    try:
        result = migrate(args.sqlite, args.pg_url, dry_run=args.dry_run, truncate=args.truncate)
    except Exception as error:  # noqa: BLE001 - CLI 统一错误
        print("迁移失败：%s" % error, file=sys.stderr)
        return 1
    if args.dry_run:
        print("DDL 预演完成。")
    else:
        print("迁移完成：%d 张表，%s 行。" % (result["tables"], result["rows"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
