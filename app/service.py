"""业务逻辑：登记、换图开单、回报入账、补录入账。"""

from __future__ import annotations

import json
import sqlite3
import struct
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .db import _BASE_MASK_KEY, _BASE_ORDER_KEY, session
from .planner import Rect, plan_rectangles

# 格值 -> 掩码位
BIT = (1, 2)  # value 0 -> bit0, value 1 -> bit1

_lock = threading.RLock()


class ServiceError(Exception):
    def __init__(self, status_code: int, detail: Any):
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
        # 新库补录基线：自登记屏面起，全部已结工单都可作为补录锚点
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, '0')", (_BASE_ORDER_KEY,)
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (_BASE_MASK_KEY, bytes(mask).hex()),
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
    backfills = [
        _backfill_row_to_dict(b, order["order_no"])
        for b in conn.execute(
            "SELECT * FROM backfills WHERE anchor_order_id = ? ORDER BY id",
            (order["id"],),
        ).fetchall()
    ]
    return {
        "order_no": order["order_no"],
        "status": order["status"],
        "width": w,
        "height": h,
        "target": target,
        "total_cells": total,
        "rectangles": rectangles,
        "report": report,
        "backfills": backfills,
        "created_at": order["created_at"],
        "reported_at": order["reported_at"],
    }


def _backfill_row_to_dict(row: sqlite3.Row, order_no: str) -> dict:
    return {
        "id": row["id"],
        "order_no": order_no,
        "cells": [
            {"row": r, "col": c, "value": v} for r, c, v in _decode_cells(row["cells"])
        ],
        "created_at": row["created_at"],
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


# ---------------------------------------------------------------- 补录
def _backfill_baseline(conn: sqlite3.Connection) -> Tuple[int, bytes]:
    """补录基线：(可补录的最早锚点工单 id, 基线屏面掩码)。

    新库在登记时写入；旧库在启动迁移时写入。若仍缺失（异常路径），
    按旧库规则就地补齐：以当前屏面为起点、当时最后一张已结单为最早锚点。
    """
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (_BASE_ORDER_KEY,)
    ).fetchone()
    if row is not None:
        mask_hex = conn.execute(
            "SELECT value FROM meta WHERE key = ?", (_BASE_MASK_KEY,)
        ).fetchone()["value"]
        return int(row["value"]), bytes.fromhex(mask_hex)
    screen = _get_screen(conn)
    assert screen is not None
    k = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS k FROM orders WHERE status = 'reported'"
    ).fetchone()["k"]
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)", (_BASE_ORDER_KEY, str(k))
    )
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)", (_BASE_MASK_KEY, screen["mask"].hex())
    )
    return int(k), screen["mask"]


def _replay_mask(
    conn: sqlite3.Connection,
    extra: Optional[Tuple[int, str, List[Tuple[int, int, int]]]] = None,
) -> Tuple[bytes, List[Dict[str, Any]]]:
    """从补录基线重放全部已落库事件，返回 (重放后的屏面掩码, 冲突列表)。

    事件顺序：基线屏面 -> 逐张工单（结单回报，再施加锚在该单的补录批次，
    同锚点批次按落库先后）。extra 为试算的待录批次 (锚点工单 id, 单号, 读数)，
    排在其锚点已落库批次之后。回报按原逐框规则施加（brushed 照单覆盖 /
    not_brushed 保持 / unknown 并集），不会产生矛盾；补录读数要求落在当时
    可能值集合内，否则记一条冲突（不中断，收集全部冲突）。
    """
    base_id, base_mask = _backfill_baseline(conn)
    screen = _get_screen(conn)
    assert screen is not None
    w = screen["width"]
    mask = bytearray(base_mask)
    conflicts: List[Dict[str, Any]] = []

    def apply_readings(cells: List[Tuple[int, int, int]], order_no: str) -> None:
        for r, c, v in cells:
            i = _idx(r, c, w)
            if mask[i] & BIT[v]:
                mask[i] = BIT[v]  # 目击读数：该格在当时确定为所读值
            else:
                conflicts.append(
                    {
                        "order_no": order_no,
                        "row": r,
                        "col": c,
                        "value": v,
                        "possible": [x for x in (0, 1) if mask[i] & BIT[x]],
                    }
                )

    bf_by_anchor: Dict[int, List[sqlite3.Row]] = {}
    for b in conn.execute(
        "SELECT b.*, o.order_no AS order_no FROM backfills b"
        " JOIN orders o ON o.id = b.anchor_order_id ORDER BY b.id"
    ).fetchall():
        bf_by_anchor.setdefault(b["anchor_order_id"], []).append(b)

    def apply_anchor(anchor_id: int) -> None:
        for b in bf_by_anchor.get(anchor_id, []):
            apply_readings(_decode_cells(b["cells"]), b["order_no"])
        if extra is not None and extra[0] == anchor_id:
            apply_readings(extra[2], extra[1])

    apply_anchor(base_id)  # 基线工单（旧库升级时最后一张已结单）锚点上的批次
    orders = conn.execute(
        "SELECT * FROM orders WHERE id > ? ORDER BY id", (base_id,)
    ).fetchall()
    for o in orders:
        if o["status"] == "reported":
            rep = conn.execute(
                "SELECT statuses FROM reports WHERE order_id = ?", (o["id"],)
            ).fetchone()
            statuses = json.loads(rep["statuses"])
            rect_rows = conn.execute(
                "SELECT * FROM rects WHERE order_id = ? ORDER BY frame_index", (o["id"],)
            ).fetchall()
            for rr, status in zip(rect_rows, statuses):
                if status == "not_brushed":
                    continue
                for r, c, v in _decode_cells(rr["cells"]):
                    i = _idx(r, c, w)
                    if status == "brushed":
                        mask[i] = BIT[v]  # 已刷的格照单覆盖
                    else:
                        mask[i] = mask[i] | BIT[v]  # unknown：并集
        apply_anchor(o["id"])
    return bytes(mask), conflicts


def backfill_order(order_no: str, cells: List[Tuple[int, int, int]]) -> dict:
    """补录：按巡查时的已结工单号，提交一批格位与黑白读数。

    读数插入该单结单后的历史锚点，重放后续事件校正当前屏面；
    任一格矛盾则整批退回（409 + 冲突单号与格位），成功则读数与
    校正后的当前屏面同事务入账。
    """
    with _lock, session() as conn:
        screen = _get_screen(conn)
        if screen is None:
            raise ServiceError(409, "电子纸屏尚未登记，无法补录")
        order = _get_order_by_no(conn, order_no)
        if order is None:
            raise ServiceError(404, f"工单 {order_no} 不存在")
        if order["status"] != "reported":
            raise ServiceError(409, f"工单 {order_no} 尚未结单，补录只能对应已结工单")
        base_id, _ = _backfill_baseline(conn)
        if order["id"] < base_id:
            base_no = conn.execute(
                "SELECT order_no FROM orders WHERE id = ?", (base_id,)
            ).fetchone()["order_no"]
            raise ServiceError(
                422,
                f"旧库以升级时屏面为起点，只收 {base_no} 及之后结单工单的读数，"
                f"{order_no} 早于该起点",
            )
        w, h = screen["width"], screen["height"]
        for r, c, _v in cells:
            if not (0 <= r < h and 0 <= c < w):
                raise ServiceError(422, f"格位 ({r},{c}) 超出屏面 {w}x{h} 范围")

        new_mask, conflicts = _replay_mask(conn, extra=(order["id"], order_no, cells))
        if conflicts:
            raise ServiceError(
                409,
                {
                    "message": "补录读数与已入账记录矛盾，整批退回",
                    "conflicts": conflicts,
                },
            )

        ts = _now()
        cur = conn.execute(
            "INSERT INTO backfills (anchor_order_id, cells, created_at) VALUES (?, ?, ?)",
            (order["id"], _encode_cells(cells), ts),
        )
        conn.execute(
            "UPDATE screens SET mask = ?, updated_at = ? WHERE id = 1", (new_mask, ts)
        )
        return {
            "backfill": {
                "id": cur.lastrowid,
                "order_no": order_no,
                "cells": [{"row": r, "col": c, "value": v} for r, c, v in cells],
                "created_at": ts,
            },
            "screen": _screen_state(conn),
        }


def list_backfills() -> List[dict]:
    with session() as conn:
        rows = conn.execute(
            "SELECT b.*, o.order_no AS order_no FROM backfills b"
            " JOIN orders o ON o.id = b.anchor_order_id ORDER BY b.id"
        ).fetchall()
        return [_backfill_row_to_dict(b, b["order_no"]) for b in rows]
