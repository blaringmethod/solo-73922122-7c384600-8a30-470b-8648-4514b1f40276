"""SQLite 连接与建表。"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from typing import Iterator

DB_PATH = os.environ.get("EPD_DB_PATH", os.path.join(os.getcwd(), "epaper.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS screens (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    width            INTEGER NOT NULL,
    height           INTEGER NOT NULL,
    mask             BLOB    NOT NULL,          -- 每格 1 字节：bit0=可能为0, bit1=可能为1
    current_order_id INTEGER,
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL,
    FOREIGN KEY (current_order_id) REFERENCES orders(id)
);

CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no    TEXT    NOT NULL UNIQUE,
    width       INTEGER NOT NULL,
    height      INTEGER NOT NULL,
    target      BLOB    NOT NULL,               -- 目标图，每格 1 字节 0/1
    status      TEXT    NOT NULL DEFAULT 'open', -- open | reported
    created_at  TEXT    NOT NULL,
    reported_at TEXT
);

CREATE TABLE IF NOT EXISTS rects (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL,
    frame_index INTEGER NOT NULL,               -- 0 或 1
    row         INTEGER NOT NULL,
    col         INTEGER NOT NULL,
    width       INTEGER NOT NULL,
    height      INTEGER NOT NULL,
    cells       BLOB    NOT NULL,               -- 扁平三元组 (r,c,value)*n
    FOREIGN KEY (order_id) REFERENCES orders(id)
);

CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL UNIQUE,
    statuses    TEXT    NOT NULL,               -- JSON: 逐框 brushed/not_brushed/unknown
    created_at  TEXT    NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id)
);
"""


def connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with session() as conn:
        conn.executescript(SCHEMA)
