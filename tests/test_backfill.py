"""补录 API 集成测试：历史锚点校验、重放校正、冲突退回、旧库迁移。

每个用例使用独立临时 SQLite（monkeypatch 替换 db.DB_PATH），互不影响。
"""

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "backfill.db"))
    db.init_db()
    return TestClient(app)


def zeros(w, h):
    return [[0] * w for _ in range(h)]


def target_with(w, h, changes):
    b = zeros(w, h)
    for r, c, v in changes:
        b[r][c] = v
    return b


def register(client, w=4, h=4):
    r = client.post("/screen/register", json={"width": w, "height": h, "bitmap": zeros(w, h)})
    assert r.status_code == 201


def make_order(client, w, h, changes, statuses):
    """开单并按 statuses 逐框回报结单，返回单号。"""
    r = client.post("/orders", json={"width": w, "height": h, "bitmap": target_with(w, h, changes)})
    assert r.status_code == 201
    order = r.json()
    r = client.post(f"/orders/{order['order_no']}/report", json={"statuses": statuses})
    assert r.status_code == 200
    return order["order_no"]


def possible(client, r, c):
    return client.get("/screen").json()["possible"][r][c]


# ---------------------------------------------------------------- 基本校验
def test_backfill_unknown_order_404(client):
    register(client)
    r = client.post("/orders/WO-9999/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 404


def test_backfill_not_registered_409(client):
    r = client.post("/orders/WO-0001/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 409


def test_backfill_open_order_409(client):
    register(client)
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": target_with(4, 4, [(0, 0, 1)])})
    assert r.status_code == 201
    ono = r.json()["order_no"]
    r = client.post(f"/orders/{ono}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 1}]})
    assert r.status_code == 409
    assert "尚未结单" in r.json()["detail"]


def test_backfill_request_validation_422(client):
    register(client)
    ono = make_order(client, 4, 4, [(0, 0, 1)], ["brushed"])
    # 空批
    r = client.post(f"/orders/{ono}/backfill", json={"cells": []})
    assert r.status_code == 422
    # 非法取值
    r = client.post(f"/orders/{ono}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 2}]})
    assert r.status_code == 422
    # 越界格位
    r = client.post(f"/orders/{ono}/backfill", json={"cells": [{"row": 4, "col": 0, "value": 0}]})
    assert r.status_code == 422
    r = client.post(f"/orders/{ono}/backfill", json={"cells": [{"row": 0, "col": -1, "value": 0}]})
    assert r.status_code == 422


# ---------------------------------------------------------------- 成功与校正
def test_backfill_success_corrects_screen_and_affects_next_order(client):
    register(client)
    # WO-0001 把 (0,0) 刷 1，回报 unknown -> {0,1}
    ono1 = make_order(client, 4, 4, [(0, 0, 1)], ["unknown"])
    # WO-0002 再刷 (0,0)=1，回报 not_brushed -> 仍 {0,1}
    ono2 = make_order(client, 4, 4, [(0, 0, 1)], ["not_brushed"])
    assert sorted(possible(client, 0, 0)) == [0, 1]

    # 展务员在 WO-0001 结单后抄得 (0,0)=0，事后补录
    r = client.post(f"/orders/{ono1}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 201
    body = r.json()
    assert body["backfill"]["order_no"] == ono1
    assert body["backfill"]["cells"] == [{"row": 0, "col": 0, "value": 0}]
    # 校正后的当前屏面一起入账：穿过 WO-0002 的 not_brushed 仍为 [0]
    assert body["screen"]["possible"][0][0] == [0]
    assert body["screen"]["known_grid"][0][0] is True
    assert possible(client, 0, 0) == [0]

    # 补录影响换图：目标全 0 现在无需刷新（补录前必须开单刷 (0,0)）
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": zeros(4, 4)})
    assert r.status_code == 200
    assert r.json()["created"] is False

    # 台账：工单详情与全局列表都可见该批次
    detail = client.get(f"/orders/{ono1}").json()
    assert [b["id"] for b in detail["backfills"]] == [body["backfill"]["id"]]
    listing = client.get("/backfills").json()
    assert len(listing) == 1
    assert listing[0]["order_no"] == ono1
    assert client.get(f"/orders/{ono2}").json()["backfills"] == []


def test_backfill_later_brushed_overwrites_reading(client):
    """已刷的格照单覆盖：补录值只影响其后的未刷区间。"""
    register(client)
    ono1 = make_order(client, 4, 4, [(0, 0, 1)], ["unknown"])       # {0,1}
    make_order(client, 4, 4, [(0, 0, 1)], ["brushed"])              # -> {1}
    assert possible(client, 0, 0) == [1]
    # 补录 WO-0001 结单后 (0,0)=0：当时成立，但之后已被 WO-0002 刷成 1
    r = client.post(f"/orders/{ono1}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 201
    assert r.json()["screen"]["possible"][0][0] == [1]              # 当前屏面照单覆盖


def test_backfill_during_open_order_keeps_issued_frames(client):
    """核算期间照常开单结单：已下发的框照原单回报，补录照常入账。"""
    register(client)
    ono1 = make_order(client, 4, 4, [(0, 0, 1)], ["unknown"])       # (0,0) {0,1}
    # 开新单（未结），框按当时屏面计算
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": target_with(4, 4, [(0, 0, 1)])})
    assert r.status_code == 201
    ono2 = r.json()["order_no"]
    issued_cells = r.json()["rectangles"][0]["cells"]

    # 有未结单时仍可补录更早的已结单
    r = client.post(f"/orders/{ono1}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 201
    assert r.json()["screen"]["current_order_no"] == ono2           # 未结单不受影响
    assert possible(client, 0, 0) == [0]

    # 已下发的框和格值照原单回报
    detail = client.get(f"/orders/{ono2}").json()
    assert detail["rectangles"][0]["cells"] == issued_cells
    r = client.post(f"/orders/{ono2}/report", json={"statuses": ["not_brushed"]})
    assert r.status_code == 200
    assert possible(client, 0, 0) == [0]                            # 未刷，保持补录后的值


# ---------------------------------------------------------------- 冲突退回
def test_backfill_contradicts_anchor_state_409(client):
    register(client)
    ono = make_order(client, 4, 4, [(0, 0, 1)], ["brushed"])        # (0,0) 确定为 1
    r = client.post(f"/orders/{ono}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["conflicts"] == [
        {"order_no": ono, "row": 0, "col": 0, "value": 0, "possible": [1]}
    ]
    # 整批退回：屏面不变、无入账批次
    assert possible(client, 0, 0) == [1]
    assert client.get("/backfills").json() == []


def test_backfill_same_batch_readings_must_agree(client):
    """同单读数也要相符：同批同格两个不同值 -> 整批退回。"""
    register(client)
    ono = make_order(client, 4, 4, [(0, 0, 1)], ["unknown"])        # {0,1}
    r = client.post(
        f"/orders/{ono}/backfill",
        json={"cells": [{"row": 0, "col": 0, "value": 0}, {"row": 0, "col": 0, "value": 1}]},
    )
    assert r.status_code == 409
    conflicts = r.json()["detail"]["conflicts"]
    assert conflicts[0]["order_no"] == ono
    assert (conflicts[0]["row"], conflicts[0]["col"]) == (0, 0)
    assert client.get("/backfills").json() == []
    # 同值重复不矛盾，可入账
    r = client.post(
        f"/orders/{ono}/backfill",
        json={"cells": [{"row": 0, "col": 0, "value": 0}, {"row": 0, "col": 0, "value": 0}]},
    )
    assert r.status_code == 201


def test_backfill_must_not_invalidate_later_backfill(client):
    """新批次不得推翻已入账的后续批次：冲突单号指向被推翻批次的锚点单。"""
    register(client)
    ono1 = make_order(client, 4, 4, [(0, 0, 1)], ["unknown"])       # {0,1}
    ono2 = make_order(client, 4, 4, [(0, 0, 1)], ["not_brushed"])   # 仍 {0,1}
    # 先录 WO-0002 结单后的目击：(0,0)=1
    r = client.post(f"/orders/{ono2}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 1}]})
    assert r.status_code == 201
    assert possible(client, 0, 0) == [1]
    # 再补录更早的 WO-0001：(0,0)=0 会使 WO-0002 锚点处的 1 不再成立 -> 409
    r = client.post(f"/orders/{ono1}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 409
    conflicts = r.json()["detail"]["conflicts"]
    assert conflicts[0]["order_no"] == ono2
    assert (conflicts[0]["row"], conflicts[0]["col"], conflicts[0]["value"]) == (0, 0, 1)
    # 整批退回：已有批次与屏面都不变
    assert possible(client, 0, 0) == [1]
    assert len(client.get("/backfills").json()) == 1


def test_backfill_multi_cell_batch_atomic(client):
    """一批多格：任一格矛盾整批退回，其余格也不入账。"""
    register(client)
    ono = make_order(client, 4, 4, [(0, 0, 1), (3, 3, 1)], ["brushed", "brushed"])
    cells = [
        {"row": 1, "col": 1, "value": 0},   # 合法（未动过的格为 0）
        {"row": 0, "col": 0, "value": 0},   # 矛盾：已刷为 1
    ]
    r = client.post(f"/orders/{ono}/backfill", json={"cells": cells})
    assert r.status_code == 409
    assert client.get("/backfills").json() == []
    assert possible(client, 1, 1) == [0]


# ---------------------------------------------------------------- 旧库迁移
def _simulate_legacy_db():
    """删掉补录基线，模拟旧版本留下的库（无 meta 基线概念）。"""
    with db.session() as conn:
        conn.execute("DELETE FROM meta")


def test_legacy_db_migration_baseline(client):
    register(client)
    ono1 = make_order(client, 4, 4, [(0, 0, 1)], ["brushed"])       # 升级前最后一张已结单
    _simulate_legacy_db()
    db.init_db()  # 升级启动：迁移，快照当前屏面与最后已结单

    # 基线 = 当时最后一张已结单：可补
    r = client.post(f"/orders/{ono1}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 1}]})
    assert r.status_code == 201
    assert r.json()["screen"]["possible"][0][0] == [1]
    # 升级后新结的单：可补
    ono2 = make_order(client, 4, 4, [(0, 0, 1), (1, 1, 1)], ["unknown"])
    r = client.post(f"/orders/{ono2}/backfill", json={"cells": [{"row": 1, "col": 1, "value": 0}]})
    assert r.status_code == 201
    assert possible(client, 1, 1) == [0]


def test_legacy_db_rejects_pre_upgrade_orders(client):
    register(client)
    ono1 = make_order(client, 4, 4, [(0, 0, 1)], ["brushed"])
    ono2 = make_order(client, 4, 4, [(0, 0, 1), (1, 1, 1)], ["brushed"])  # 升级前最后一张已结单
    _simulate_legacy_db()
    db.init_db()

    # 早于基线的已结单：拒收（422）
    r = client.post(f"/orders/{ono1}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 1}]})
    assert r.status_code == 422
    assert ono2 in r.json()["detail"]
    # 基线单及之后结单：收
    r = client.post(f"/orders/{ono2}/backfill", json={"cells": [{"row": 1, "col": 1, "value": 1}]})
    assert r.status_code == 201
    ono3 = make_order(client, 4, 4, [(0, 0, 1), (1, 1, 1), (2, 2, 1)], ["unknown"])
    r = client.post(f"/orders/{ono3}/backfill", json={"cells": [{"row": 2, "col": 2, "value": 0}]})
    assert r.status_code == 201
    assert possible(client, 2, 2) == [0]


def test_backfill_persisted_in_db(client):
    """补录批次与校正后的屏面落库：重连后仍在。"""
    register(client)
    ono = make_order(client, 4, 4, [(0, 0, 1)], ["unknown"])
    r = client.post(f"/orders/{ono}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    assert r.status_code == 201
    with db.session() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM backfills").fetchone()["n"]
        assert n == 1
        row = conn.execute(
            "SELECT b.cells, o.order_no FROM backfills b JOIN orders o ON o.id = b.anchor_order_id"
        ).fetchone()
        assert row["order_no"] == ono
        mask = conn.execute("SELECT mask FROM screens WHERE id = 1").fetchone()["mask"]
        assert mask[0] == 1  # bit0：只可能为 0


def test_incremental_mask_always_equals_full_replay(client):
    """开单/结单/补录按落库先后生效：任意交错操作后，增量维护的屏面 == 全量重放。"""
    from app import service

    register(client)
    ono1 = make_order(client, 4, 4, [(0, 0, 1), (3, 3, 1)], ["unknown", "brushed"])
    # 有未结单时补录更早的已结单
    r = client.post("/orders", json={"width": 4, "height": 4, "bitmap": target_with(4, 4, [(0, 0, 1), (1, 1, 1), (3, 3, 1)])})
    assert r.status_code == 201
    ono2 = r.json()["order_no"]
    assert len(r.json()["rectangles"]) == 2  # (0,0)、(1,1) 两个 1x1 框
    client.post(f"/orders/{ono1}/backfill", json={"cells": [{"row": 0, "col": 0, "value": 0}]})
    # 结单在补录之后落库
    client.post(f"/orders/{ono2}/report", json={"statuses": ["unknown", "unknown"]})
    # 再补录刚结的单：(1,1) 当时 {0,1}，补 1
    r = client.post(f"/orders/{ono2}/backfill", json={"cells": [{"row": 1, "col": 1, "value": 1}]})
    assert r.status_code == 201
    # 再开单结单：不明格 (0,0) 与新目标格 (2,2) 两个框
    ono3 = make_order(client, 4, 4, [(0, 0, 1), (1, 1, 1), (2, 2, 1), (3, 3, 1)], ["brushed", "brushed"])

    with db.session() as conn:
        current = conn.execute("SELECT mask FROM screens WHERE id = 1").fetchone()["mask"]
        replayed, conflicts = service._replay_mask(conn)
    assert conflicts == []
    assert bytes(current) == replayed
