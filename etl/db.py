"""PostgreSQL connection helpers for separate Staging DB and Business DB."""
from __future__ import annotations

from pathlib import Path
import psycopg2

from etl.config import DbConfig


def connect_db(cfg: DbConfig, autocommit: bool = False):
    """Open a psycopg2 connection using keyword args (safe for special password chars)."""
    conn = psycopg2.connect(**cfg.connect_kwargs())
    conn.autocommit = autocommit
    return conn


def run_sql_file(conn, sql_path: Path) -> None:
    """Execute a DDL/SQL script file inside a transaction."""
    content = sql_path.read_text(encoding="utf-8")
    with conn.cursor() as cur:
        cur.execute(content)
    conn.commit()
