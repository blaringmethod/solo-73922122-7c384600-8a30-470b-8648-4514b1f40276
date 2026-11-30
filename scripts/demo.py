#!/usr/bin/env python3
"""端到端演示：登记 -> 换图开单 -> 中断回报 -> 重报被拒 -> 不明格 -> 补刷 -> 对账。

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
print("\n演示完成。")
