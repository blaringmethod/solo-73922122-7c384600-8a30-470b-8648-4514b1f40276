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

CREATE TABLE IF NOT EXISTS backfills (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    anchor_order_id INTEGER NOT NULL,           -- 巡查时的已结工单（读数锚点）
    cells           BLOB    NOT NULL,           -- 扁平三元组 (r,c,value)*n
    created_at      TEXT    NOT NULL,
    FOREIGN KEY (anchor_order_id) REFERENCES orders(id)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# 补录基线：重放历史事件计算屏面时的起点
#   backfill_base_order_id —— 可补录的最早锚点工单 id（0 表示自登记起全部可补）
#   backfill_base_mask     —— 基线屏面掩码（十六进制），即该已结单结单后的屏面
_BASE_ORDER_KEY = "backfill_base_order_id"
_BASE_MASK_KEY = "backfill_base_mask"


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
        migrate_backfill_baseline(conn)


def migrate_backfill_baseline(conn: sqlite3.Connection) -> None:
    """旧库升级迁移：以升级时的屏面为补录起点。

    已登记屏面但还没有补录基线 => 本库由旧版本创建。快照当前屏面掩码，
    并记录当时最后一张已结工单：之后只收该单及之后结单工单的补录读数。
    新库在登记时由 register_screen 直接写入基线（起点 0 + 登记屏面）。
    """
    screen = conn.execute("SELECT mask FROM screens WHERE id = 1").fetchone()
    if screen is None:
        return
    has_base = conn.execute(
        "SELECT 1 FROM meta WHERE key = ?", (_BASE_ORDER_KEY,)
    ).fetchone()
    if has_base is not None:
        return
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS k FROM orders WHERE status = 'reported'"
    ).fetchone()
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)", (_BASE_ORDER_KEY, str(row["k"]))
    )
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)", (_BASE_MASK_KEY, screen["mask"].hex())
    )
