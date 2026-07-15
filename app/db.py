from __future__ import annotations

import sqlite3
import os
from pathlib import Path


DEFAULT_DB_PATH = Path("sales_demo.db")
SCHEMA_PATH = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"


def db_path() -> Path:
    return Path(os.getenv("COMMERCE_DEMO_DB_PATH") or DEFAULT_DB_PATH)


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    conn.execute("PRAGMA cache_size=-20000;")
    return conn


def init_db() -> None:
    conn = get_connection()
    try:
        ddl = SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(ddl)
        conn.commit()
    finally:
        conn.close()
