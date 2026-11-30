#!/usr/bin/env python3
"""端到端演示：登记 -> 换图开单 -> 中断回报 -> 重报被拒 -> 不明格 -> 补刷 -> 对账
-> 补录巡查读数 -> 历史重放校正屏面 -> 补录影响换图。

用法: python3 scripts/demo.py [BASE_URL]
"""

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
W = H = 8


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, headers={"Content-Type": "application/json"}, method=method
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def show(title, status, body, limit=None):
    print(f"\n== {title} -> HTTP {status}")
    text = json.dumps(body, ensure_ascii=False, indent=2)
    print(text if limit is None else text[:limit] + (" ..." if len(text) > limit else ""))


def bitmap(changes):
    b = [[0] * W for _ in range(H)]
    for r, c, v in changes:
        b[r][c] = v
    return b


target = bitmap([(0, 0, 1), (7, 7, 1)])

show("1. 登记 8x8 初始画面（全 0）", *call("POST", "/screen/register",
     {"width": W, "height": H, "bitmap": bitmap([])}))
show("2. 重复登记应 409", *call("POST", "/screen/register",
     {"width": W, "height": H, "bitmap": bitmap([])}))
show("3. 相同画面换图：无需刷新不开单", *call("POST", "/orders",
     {"width": W, "height": H, "bitmap": bitmap([])}))

status, order = call("POST", "/orders", {"width": W, "height": H, "bitmap": target})
show("4. 换图开单：两个对角格变 1（期望 2 个 1x1 框，共刷 2 格）", status, order)
ono = order["order_no"]

show("5. 未结单期间再次开单应 409", *call("POST", "/orders",
     {"width": W, "height": H, "bitmap": bitmap([])}))
show("6. 回报框数不符应 422", *call("POST", f"/orders/{ono}/report",
     {"statuses": ["brushed"]}))
show("7. 中断回报：框0 已刷 / 框1 未刷", *call("POST", f"/orders/{ono}/report",
     {"statuses": ["brushed", "not_brushed"]}))
show("8. 重报旧单应 409，屏面记录不变", *call("POST", f"/orders/{ono}/report",
     {"statuses": ["brushed", "brushed"]}))

status, order2 = call("POST", "/orders", {"width": W, "height": H, "bitmap": target})
show("9. 补刷开单：只剩右下格需刷（1 个框）", status, order2)
ono2 = order2["order_no"]
show("10. 回报 unknown：刷前可能值与写入值都保留", *call(
    "POST", f"/orders/{ono2}/report", {"statuses": ["unknown"]}))

_, screen = call("GET", "/screen")
print(
    "\n== 11. 屏面记录 ==\n"
    f"(0,0) possible={screen['possible'][0][0]}\n"
    f"(7,7) possible={screen['possible'][7][7]} known={screen['known_grid'][7][7]}\n"
    f"current_order={screen['current_order_no']}"
)

status, order3 = call("POST", "/orders", {"width": W, "height": H, "bitmap": target})
show("12. 不明格无论目标 0/1 都必须再刷（本单应再次覆盖 (7,7)）", status, order3,
     limit=400)
touched = {(c["row"], c["col"]) for f in order3["rectangles"] for c in f["cells"]}
assert (7, 7) in touched, "不明格未被纳入刷新工单！"
ono3 = order3["order_no"]
call("POST", f"/orders/{ono3}/report", {"statuses": ["brushed"]})

_, screen = call("GET", "/screen")
print(
    "\n== 13. brushed 后右下格确定为 1 ==\n"
    f"(7,7) possible={screen['possible'][7][7]} known={screen['known_grid'][7][7]}"
)
_, orders = call("GET", "/orders")
print("\n== 14. 工单台账 ==")
for o in orders:
    rep = o["report"]["statuses"] if o["report"] else None
    print(f"{o['order_no']} {o['status']:8s} frames={len(o['rectangles'])} "
          f"cells={o['total_cells']} report={rep}")

# ---------------------------------------------------------------- 第二幕：补录
print("\n" + "=" * 60 + "\n第二幕：展务员巡查补录\n" + "=" * 60)

target2 = bitmap([(0, 0, 1), (7, 7, 1), (3, 3, 1)])
status, order4 = call("POST", "/orders", {"width": W, "height": H, "bitmap": target2})
show("15. 换图开单：中央 (3,3) 变 1", status, order4)
ono4 = order4["order_no"]
show("16. 回报 unknown：(3,3) 刷没刷成不明", *call(
    "POST", f"/orders/{ono4}/report", {"statuses": ["unknown"]}))

status, order5 = call("POST", "/orders", {"width": W, "height": H, "bitmap": target2})
ono5 = order5["order_no"]
show("17. 补刷开单后回报 not_brushed：(3,3) 仍不明", *call(
    "POST", f"/orders/{ono5}/report", {"statuses": ["not_brushed"]}))

# 补录前：目标图要求 (3,3)=0，不明格必须开单刷
status, order6 = call("POST", "/orders", {"width": W, "height": H, "bitmap": target})
show("18. 【补录前】目标 (3,3)=0：不明格被强制纳入工单", status, order6, limit=300)
ono6 = order6["order_no"]
call("POST", f"/orders/{ono6}/report", {"statuses": ["unknown"]})

# 展务员在 WO-0004 结单后、下次刷新前抄下 (3,3)=0，回值班室补录
status, bf = call("POST", f"/orders/{ono4}/backfill",
                  {"cells": [{"row": 3, "col": 3, "value": 0}]})
show("19. 补录：按 WO-0004 提交 (3,3)=0（读数+校正后屏面一起入账）", status, bf, limit=560)
assert status == 201 and bf["screen"]["possible"][3][3] == [0]

status, conflict = call("POST", f"/orders/{ono4}/backfill",
                        {"cells": [{"row": 0, "col": 0, "value": 0}]})
show("20. 冲突演示：(0,0) 在 WO-0004 结单后确定为 1，补 0 整批退回", status, conflict)
assert status == 409 and conflict["detail"]["conflicts"][0]["order_no"] == ono4

status, no_change = call("POST", "/orders", {"width": W, "height": H, "bitmap": target})
show("21. 【补录后】同一目标图：屏面已确定，无需刷新不开单", status, no_change, limit=300)
assert status == 200 and no_change["created"] is False

_, backfills = call("GET", "/backfills")
print("\n== 22. 补录台账 ==")
for b in backfills:
    cells = ", ".join(f"({c['row']},{c['col']})={c['value']}" for c in b["cells"])
    print(f"#{b['id']} 锚定 {b['order_no']}  cells: {cells}  @ {b['created_at']}")
_, detail = call("GET", f"/orders/{ono4}")
print(f"\n== 23. 工单 {ono4} 详情内嵌补录批次 ==\n"
      + json.dumps(detail["backfills"], ensure_ascii=False, indent=2))
print("\n演示完成。")
