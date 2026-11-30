"""业务逻辑：登记、换图开单、回报入账。"""

from __future__ import annotations

import json
import sqlite3
import struct
import threading
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from .db import session
from .planner import Rect, plan_rectangles

# 格值 -> 掩码位
BIT = (1, 2)  # value 0 -> bit0, value 1 -> bit1

_lock = threading.RLock()


class ServiceError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _idx(r: int, c: int, width: int) -> int:
    return r * width + c


def _encode_cells(cells: List[Tuple[int, int, int]]) -> bytes:
    return b"".join(struct.pack(">HHB", r, c, v) for r, c, v in cells)


def _decode_cells(blob: bytes) -> List[Tuple[int, int, int]]:
    out = []
    for i in range(0, len(blob), 5):
        r, c = struct.unpack(">HH", blob[i : i + 4])
        v = blob[i + 4]
        out.append((r, c, v))
    return out


def _get_screen(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM screens WHERE id = 1").fetchone()


def _get_order_by_no(conn: sqlite3.Connection, order_no: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()


# ---------------------------------------------------------------- 登记
def register_screen(width: int, height: int, bitmap: List[List[int]]) -> dict:
    with _lock, session() as conn:
        if _get_screen(conn) is not None:
            raise ServiceError(409, "电子纸屏已登记，重复登记被拒绝")
        mask = bytearray(width * height)
        for r in range(height):
            for c in range(width):
                mask[_idx(r, c, width)] = BIT[bitmap[r][c]]
        ts = _now()
        conn.execute(
            "INSERT INTO screens (id, width, height, mask, current_order_id, created_at, updated_at)"
            " VALUES (1, ?, ?, ?, NULL, ?, ?)",
            (width, height, bytes(mask), ts, ts),
        )
        return get_screen_state(conn)


# ---------------------------------------------------------------- 查询
def get_screen_state(conn: Optional[sqlite3.Connection] = None) -> dict:
    if conn is not None:
        return _screen_state(conn)
    with session() as own_conn:
        return _screen_state(own_conn)


def _screen_state(conn: sqlite3.Connection) -> dict:
    row = _get_screen(conn)
    if row is None:
        return {"registered": False}
    w, h = row["width"], row["height"]
    mask = row["mask"]
    possible: List[List[List[int]]] = []
    known: List[List[bool]] = []
    for r in range(h):
        prow, krow = [], []
        for c in range(w):
            m = mask[_idx(r, c, w)]
            vals = [v for v in (0, 1) if m & BIT[v]]
            prow.append(vals)
            krow.append(len(vals) == 1)
        possible.append(prow)
        known.append(krow)
    order_no = None
    if row["current_order_id"] is not None:
        o = conn.execute(
            "SELECT order_no FROM orders WHERE id = ?", (row["current_order_id"],)
        ).fetchone()
        order_no = o["order_no"] if o else None
    return {
        "registered": True,
        "width": w,
        "height": h,
        "possible": possible,
        "known_grid": known,
        "current_order_no": order_no,
    }


def _order_to_dict(conn: sqlite3.Connection, order: sqlite3.Row) -> dict:
    w, h = order["width"], order["height"]
    target = [
        [order["target"][_idx(r, c, w)] for c in range(w)] for r in range(h)
    ]
    rect_rows = conn.execute(
        "SELECT * FROM rects WHERE order_id = ? ORDER BY frame_index", (order["id"],)
    ).fetchall()
    rectangles = []
    total = 0
    for rr in rect_rows:
        cells = [
            {"row": r, "col": c, "value": v} for r, c, v in _decode_cells(rr["cells"])
        ]
        total += rr["width"] * rr["height"]
        rectangles.append(
            {
                "frame_index": rr["frame_index"],
                "rect": {
                    "row": rr["row"],
                    "col": rr["col"],
                    "width": rr["width"],
                    "height": rr["height"],
                    "area": rr["width"] * rr["height"],
                },
                "cells": cells,
            }
        )
    report = None
    rep = conn.execute(
        "SELECT * FROM reports WHERE order_id = ?", (order["id"],)
    ).fetchone()
    if rep is not None:
        report = {"statuses": json.loads(rep["statuses"]), "created_at": rep["created_at"]}
    return {
        "order_no": order["order_no"],
        "status": order["status"],
        "width": w,
        "height": h,
        "target": target,
        "total_cells": total,
        "rectangles": rectangles,
        "report": report,
        "created_at": order["created_at"],
        "reported_at": order["reported_at"],
    }


def list_orders() -> List[dict]:
    with session() as conn:
        rows = conn.execute("SELECT * FROM orders ORDER BY id").fetchall()
        return [_order_to_dict(conn, o) for o in rows]


def get_order(order_no: str) -> dict:
    with session() as conn:
        order = _get_order_by_no(conn, order_no)
        if order is None:
            raise ServiceError(404, f"工单 {order_no} 不存在")
        return _order_to_dict(conn, order)


# ---------------------------------------------------------------- 换图开单
def create_order(width: int, height: int, bitmap: List[List[int]]) -> Tuple[dict, bool]:
    """返回 (工单或空响应体, created)。无需刷新时 created=False。"""
    with _lock, session() as conn:
        screen = _get_screen(conn)
        if screen is None:
            raise ServiceError(409, "电子纸屏尚未登记，无法开单")
        if screen["width"] != width or screen["height"] != height:
            raise ServiceError(
                422,
                f"图像尺寸 {width}x{height} 与屏面 {screen['width']}x{screen['height']} 不一致",
            )
        if screen["current_order_id"] is not None:
            o = conn.execute(
                "SELECT order_no FROM orders WHERE id = ?", (screen["current_order_id"],)
            ).fetchone()
            raise ServiceError(
                409, f"已有未结工单 {o['order_no']}，同一时间最多一张未结单"
            )

        w = screen["width"]
        mask = screen["mask"]
        target_blob = bytearray(width * height)
        mismatch: List[Tuple[int, int]] = []
        for r in range(height):
            for c in range(width):
                v = bitmap[r][c]
                target_blob[_idx(r, c, w)] = v
                # 格的可能取值不恰好等于目标值 -> 刷后才可能符合，必须刷
                if mask[_idx(r, c, w)] != BIT[v]:
                    mismatch.append((r, c))

        if not mismatch:
            return (
                {
                    "created": False,
                    "reason": "no_change_needed",
                    "message": "当前屏面记录与目标图一致，无需刷新，不开工单",
                    "screen": get_screen_state(conn),
                },
                False,
            )

        rects: List[Rect] = plan_rectangles(mismatch)
        ts = _now()
        cur = conn.execute(
            "INSERT INTO orders (order_no, width, height, target, status, created_at)"
            " VALUES (?, ?, ?, ?, 'open', ?)",
            (f"WO-{_next_order_seq(conn):04d}", width, height, bytes(target_blob), ts),
        )
        order_id = cur.lastrowid
        order_no = conn.execute(
            "SELECT order_no FROM orders WHERE id = ?", (order_id,)
        ).fetchone()["order_no"]

        for i, rect in enumerate(rects):
            cells = [
                (r, c, bitmap[r][c])
                for r in range(rect.row, rect.row_end)
                for c in range(rect.col, rect.col_end)
            ]
            conn.execute(
                "INSERT INTO rects (order_id, frame_index, row, col, width, height, cells)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    order_id,
                    i,
                    rect.row,
                    rect.col,
                    rect.width,
                    rect.height,
                    _encode_cells(cells),
                ),
            )

        conn.execute(
            "UPDATE screens SET current_order_id = ?, updated_at = ? WHERE id = 1",
            (order_id, ts),
        )
        body = _order_to_dict(
            conn, _get_order_by_no(conn, order_no)  # type: ignore[arg-type]
        )
        return body, True


def _next_order_seq(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 AS n FROM orders").fetchone()
    return int(row["n"])


# ---------------------------------------------------------------- 回报
def report_order(order_no: str, statuses: List[str]) -> dict:
    with _lock, session() as conn:
        order = _get_order_by_no(conn, order_no)
        if order is None:
            raise ServiceError(404, f"工单 {order_no} 不存在")
        if order["status"] != "open":
            # 重报旧单：直接拒绝，屏面记录不变
            raise ServiceError(409, f"工单 {order_no} 已结单，重报不会改变屏面记录")

        rect_rows = conn.execute(
            "SELECT * FROM rects WHERE order_id = ? ORDER BY frame_index", (order["id"],)
        ).fetchall()
        if len(statuses) != len(rect_rows):
            raise ServiceError(
                422, f"本单含 {len(rect_rows)} 个框，回报状态数应为 {len(rect_rows)}"
            )

        screen = _get_screen(conn)
        assert screen is not None
        w = screen["width"]
        mask = bytearray(screen["mask"])

        for rr, status in zip(rect_rows, statuses):
            if status == "not_brushed":
                continue  # 未刷：保持原状
            for r, c, v in _decode_cells(rr["cells"]):
                i = _idx(r, c, w)
                if status == "brushed":
                    mask[i] = BIT[v]  # 已刷：按单上格值入账
                else:  # unknown：刷前可能值与本单要写的值都保留
                    mask[i] = mask[i] | BIT[v]

        ts = _now()
        conn.execute(
            "UPDATE screens SET mask = ?, current_order_id = NULL, updated_at = ? WHERE id = 1",
            (bytes(mask), ts),
        )
        conn.execute(
            "UPDATE orders SET status = 'reported', reported_at = ? WHERE id = ?",
            (ts, order["id"]),
        )
        conn.execute(
            "INSERT INTO reports (order_id, statuses, created_at) VALUES (?, ?, ?)",
            (order["id"], json.dumps(statuses), ts),
        )
        return _order_to_dict(
            conn, _get_order_by_no(conn, order_no)  # type: ignore[arg-type]
        )
