"""API 全流程集成测试（临时 SQLite，隔离数据）。"""

import os

from fastapi.testclient import TestClient

from app.main import app
from app.service import BIT

client = TestClient(app)


def zeros(w, h):
    return [[0] * w for _ in range(h)]


def test_00_health():
    r = client.get("/health")
    assert r.status_code == 200


def test_01_validation():
    r = client.post("/screen/register", json={"width": 33, "height": 8, "bitmap": [[0] * 33] * 8})
    assert r.status_code == 422
    r = client.post("/screen/register", json={"width": 2, "height": 2, "bitmap": [[0, 1], [1, 2]]})
    assert r.status_code == 422
    r = client.post("/screen/register", json={"width": 3, "height": 2, "bitmap": [[0, 0], [1, 1]]})
    assert r.status_code == 422
    r = client.post("/screen/register", json={"width": 0, "height": 2, "bitmap": [[], []]})
    assert r.status_code == 422


def test_02_register_duplicate_conflict():
    bmp = zeros(4, 4)
    r = client.post("/screen/register", json={"width": 4, "height": 4, "bitmap": bmp})
    assert r.status_code == 201
    body = r.json()
    assert body["registered"] is True
    assert body["possible"][0][0] == [0]
    assert body["known_grid"][0][0] is True

    r = client.post("/screen/register", json={"width": 4, "height": 4, "bitmap": bmp})
    assert r.status_code == 409


def test_03_no_change_no_order():
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": zeros(4, 4)})
    assert r.status_code == 200
    body = r.json()
    assert body["created"] is False
    assert client.get("/orders").json() == []


def test_04_order_two_separated_cells_uses_two_rects():
    target = zeros(4, 4)
    target[0][0] = 1
    target[3][3] = 1
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": target})
    assert r.status_code == 201
    order = r.json()
    assert order["status"] == "open"
    assert order["order_no"].startswith("WO-")
    assert len(order["rectangles"]) == 2
    total = 0
    rects = []
    for f in order["rectangles"]:
        rc = f["rect"]
        rects.append((rc["row"], rc["col"], rc["width"], rc["height"]))
        total += rc["area"]
        # 框内每格写入值必须等于目标图对应格
        for cell in f["cells"]:
            assert cell["value"] == target[cell["row"]][cell["col"]]
    assert total == 2  # 两个 1x1，而不是 4x4 包围盒 16
    assert client.get("/screen").json()["current_order_no"] == order["order_no"]


def test_05_open_order_blocks_new_one():
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": zeros(4, 4)})
    assert r.status_code == 409
    assert "未结单" in r.json()["detail"]


def test_06_report_wrong_count():
    order_no = client.get("/screen").json()["current_order_no"]
    r = client.post(f"/orders/{order_no}/report", json={"statuses": ["brushed"]})
    assert r.status_code == 422


def test_07_interrupt_partial_not_brushed_keeps_state():
    order_no = client.get("/screen").json()["current_order_no"]
    # 中断：第一个框已刷，第二个框未刷
    r = client.post(
        f"/orders/{order_no}/report", json={"statuses": ["brushed", "not_brushed"]}
    )
    assert r.status_code == 200
    order = r.json()
    assert order["status"] == "reported"
    assert order["report"]["statuses"] == ["brushed", "not_brushed"]

    screen = client.get("/screen").json()
    assert screen["current_order_no"] is None
    # (0,0) 已刷为 1；(3,3) 未刷，仍为初始 0
    assert screen["possible"][0][0] == [1]
    assert screen["possible"][3][3] == [0]


def test_08_re_report_old_order_rejected():
    r = client.post(
        "/orders/WO-0001/report", json={"statuses": ["brushed", "brushed"]}
    )
    assert r.status_code == 409
    # 屏面记录未变
    screen = client.get("/screen").json()
    assert screen["possible"][0][0] == [1]
    assert screen["possible"][3][3] == [0]


def test_09_unknown_accumulates_possible_values():
    # 目标：把 (3,3) 刷成 1；回报 unknown -> 该格可能为 {0,1}
    target = zeros(4, 4)
    target[0][0] = 1  # 已经是 1，无需刷
    target[3][3] = 1
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": target})
    assert r.status_code == 201
    order = r.json()
    assert len(order["rectangles"]) == 1
    r = client.post(
        f"/orders/{order['order_no']}/report", json={"statuses": ["unknown"]}
    )
    assert r.status_code == 200
    screen = client.get("/screen").json()
    assert sorted(screen["possible"][3][3]) == [0, 1]
    assert screen["known_grid"][3][3] is False


def test_10_unknown_cell_must_refresh_for_either_target():
    # (3,3) 取值不明 {0,1}：无论下一目标是 0 还是 1，都与“可能集合”不符，必须刷
    for v in (0, 1):
        target = zeros(4, 4)
        target[0][0] = 1
        target[3][3] = v
        r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": target})
        assert r.status_code == 201
        order = r.json()
        touched = {
            (cell["row"], cell["col"])
            for f in order["rectangles"]
            for cell in f["cells"]
        }
        assert (3, 3) in touched
        client.post(
            f"/orders/{order['order_no']}/report",
            json={"statuses": ["not_brushed"] * len(order["rectangles"])},
        )
        # 未刷后仍是不明
        screen = client.get("/screen").json()
        assert sorted(screen["possible"][3][3]) == [0, 1]


def test_11_unknown_then_brushed_resolves_singleton():
    target = zeros(4, 4)
    target[0][0] = 1
    target[3][3] = 1
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": target})
    order = r.json()
    r = client.post(
        f"/orders/{order['order_no']}/report", json={"statuses": ["brushed"]}
    )
    assert r.status_code == 200
    screen = client.get("/screen").json()
    assert screen["possible"][3][3] == [1]
    assert screen["known_grid"][3][3] is True


def test_12_dimension_mismatch():
    r = client.post("/orders", json={"width": 3, "height": 4, "bitmap": zeros(3, 4)})
    assert r.status_code == 422


def test_13_order_detail_and_listing():
    orders = client.get("/orders").json()
    assert len(orders) >= 3
    no = orders[0]["order_no"]
    d = client.get(f"/orders/{no}").json()
    assert d["order_no"] == no
    assert client.get("/orders/NOPE").status_code == 404


def test_14_size_boundary_32():
    # 屏已登记为 4x4，32x32 请求走尺寸校验，验证模型本身接受 32
    r = client.post("/orders", json={"width": 32, "height": 32, "bitmap": zeros(32, 32)})
    assert r.status_code == 422
    # 33 在 Pydantic 层即被拒
    r = client.post("/orders", json={"width": 33, "height": 33, "bitmap": zeros(33, 33)})
    assert r.status_code == 422


def test_15_persistence_reopen_db():
    # 重新连接同一 SQLite 文件，数据仍在
    from app import db

    with db.session() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"]
        assert n >= 3
        m = conn.execute("SELECT mask FROM screens WHERE id = 1").fetchone()["mask"]
        assert m[0] == BIT[1]          # (0,0) 已确定为 1
        assert m[3 * 4 + 3] == BIT[1]  # (3,3) 已刷确定为 1
