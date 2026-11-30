# 展馆电子纸屏刷工单服务

FastAPI + SQLite 实现的电子纸（E-Paper）黑白格屏面刷新工单系统。屏面不超过 **32×32**，
每格取值 0（白）/1（黑）。系统负责登记初始画面、按目标图计算刷新工单、按回报结果记账，
并对“刷没刷成功不知道”的情况做不确定性追踪。

## 1. 业务规则与设计说明

### 1.1 何时必须刷某一格

屏面记录里每格保存的是**当前可能取值集合** `possible ⊆ {0,1}`，而不是单一值：

- 初始登记：每格只有一个确定值，`possible = {登记值}`；
- 回报 `brushed`：该格确定为工单上要写的值，`possible = {写入值}`；
- 回报 `not_brushed`：保持原状，集合不变；
- 回报 `unknown`（结果不明）：刷前的可能值与本单要写的值都保留，
  即 `possible = possible ∪ {写入值}`。

换图时，只有当格的可能集合**恰好等于目标单值**时才能保证不刷也正确；
否则该格必须刷。因此不明格（`possible = {0,1}`）无论下一张目标图是 0 还是 1 都会被纳入工单。

### 1.2 工单矩形规划（核心算法）

工单至多包含 **2 个互不重叠的轴对齐矩形**，每个矩形给出框坐标和框内**每格要写入的值**
（即目标图对应位置的值）。优化目标：被覆盖格的总数（两矩形面积之和）最小。

- 无需刷新（所有格都已确定且等于目标值）→ 不开单，返回 `created=false`；
- 单包围盒即可时只开 1 个框；
- 两个不相交的轴对齐矩形之间必然存在一条水平或竖直的网格分界线
  （否则行列区间同时相交 → 两框重叠）。算法枚举刷新集合包围盒内的全部水平/竖直切线，
  取切线两侧各自包围盒面积和的最小值，与单包围盒方案比较，得到全局最优；
- 面积相同时优先框数更少、位置更靠上靠左的方案，保证结果确定可复现。

算法正确性有暴力枚举对拍测试（`tests/test_planner.py::test_optimal_against_bruteforce`）。

### 1.3 工单生命周期

`open`（未结）→ 逐框回报后 → `reported`（已结）。

- 同一时间最多一张未结单，未结时再开单返回 **409**；
- 回报必须按框数逐框给状态，数量不符返回 **422**；
- 已结工单重报返回 **409**，屏面记录不发生任何变化；
- 单号格式 `WO-0001`、`WO-0002`…… 全局递增；
- 所有写操作在进程内加锁并包在单个 SQLite 事务中，屏面、工单、回报同事务原子落库。

## 2. API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/screen/register` | 登记屏面与初始黑白图（仅一次，重复 409） |
| `GET`  | `/screen` | 屏面记录：每格 `possible` 可能值、`known_grid` 是否确定、当前未结单号 |
| `POST` | `/orders` | 提交目标图换图；无需刷新返回 200 `created=false`，开单返回 201 |
| `GET`  | `/orders` | 全部工单台账 |
| `GET`  | `/orders/{order_no}` | 工单详情（框、逐格值、回报记录） |
| `POST` | `/orders/{order_no}/report` | 逐框回报 `brushed` / `not_brushed` / `unknown` |
| `GET`  | `/health` | 健康检查 |
| `GET`  | `/docs` | Swagger UI，可直接手工调用上述接口 |

### 请求/响应要点

- 位图：`{"width": 1..32, "height": 1..32, "bitmap": [[0,1,...], ...]}`，
  行列数必须与声明尺寸一致，元素只能是 0/1，否则 422；
- 工单矩形坐标：`row`/`col` 为顶左角（0 基，含），`width`/`height` 为尺寸，`area` 为格数；
- 回报体：`{"statuses": ["brushed", "not_brushed"]}`，数组顺序对应 `frame_index`。

## 3. 用 Docker Compose 启动

```bash
docker compose up --build -d
# 查看
docker compose ps
docker compose logs -f
# 停止并保留数据（命名卷 epaper-data）
docker compose down
# 停止并清空数据
docker compose down -v
```

启动后：

- API：<http://localhost:8000>
- 交互文档：<http://localhost:8000/docs>
- SQLite 数据：容器内 `/data/epaper.db`，持久化在 `epaper-data` 卷。

## 4. 在 /docs 手工演练“中断后的补刷”

1. **登记**：`POST /screen/register`，示例体
   ```json
   {"width": 8, "height": 8, "bitmap": [[0,0,0,0,0,0,0,0],[0,0,0,0,0,0,0,0],[0,0,0,0,0,0,0,0],[0,0,0,0,0,0,0,0],[0,0,0,0,0,0,0,0],[0,0,0,0,0,0,0,0],[0,0,0,0,0,0,0,0],[0,0,0,0,0,0,0,0]]}
   ```
2. **开单**：`POST /orders`，把 `(0,0)` 与 `(7,7)` 置 1，其余 0。
   响应为 `WO-0001`，含两个 1×1 框，`total_cells=2`。
3. **模拟中断**：`POST /orders/WO-0001/report`，体
   `{"statuses": ["brushed", "not_brushed"]}`——第一个框刷成，第二个框没刷。
4. `GET /screen` 核对：`(0,0)` 可能值为 `[1]`，`(7,7)` 仍为 `[0]`，`current_order_no` 已清空。
5. **重报旧单**：再调一次 report，得到 409，屏面不变。
6. **补刷开单**：再次 `POST /orders` 提交同一目标图，这次只剩 `(7,7)` 一个 1×1 框（`WO-0002`）。
7. **结果不明**：对 `WO-0002` 回报 `{"statuses": ["unknown"]}`，
   `GET /screen` 可见 `(7,7)` 的 `possible=[0,1]`、`known_grid=false`。
8. **再开单**：同一目标图，不明格仍被强制纳入工单；这次回报 `{"statuses": ["brushed"]}`，
   该格重新确定为 `[1]`。
9. `GET /orders` 查看完整台账与每单的回报状态。

也可以运行自动化演示脚本（服务已启动时）：

```bash
python3 scripts/demo.py http://localhost:8000
```

## 5. 本地开发与自测

```bash
pip install -r requirements-dev.txt
PYTHONPATH=. pytest -q
```

测试使用独立临时 SQLite（`tests/conftest.py` 通过 `EPD_DB_PATH` 指向临时目录），
不影响运行库。共 25 个用例，覆盖：

- 规划算法：空集、单格、连通块单框、对角双格双 1×1、横竖切线、200 组随机覆盖校验、
  100 组与暴力枚举对拍的最优性；
- API：尺寸/取值/行列一致性校验、重复登记 409、无需刷不开单、未结单冲突、
  中断（brushed+not_brushed）、重报 409 且屏面不变、unknown 集合累积、
  不明格强制再刷、brushed 收敛为确定值、32 边界与 33 拒绝、落库持久化。

## 6. 文件结构

```
app/
  main.py       FastAPI 路由与异常处理
  schemas.py    Pydantic 请求/响应模型与校验
  service.py    业务逻辑：登记、开单、回报记账（线程锁 + 事务）
  planner.py    至多两个不相交矩形的最小面积规划
  db.py         SQLite 连接、建表脚本
tests/          pytest 单元与集成测试
scripts/demo.py 端到端演示脚本
Dockerfile / docker-compose.yml / requirements*.txt
```

## 7. 数据模型（SQLite）

- `screens`：单行，屏尺寸 + 每格 1 字节掩码（bit0=可能为 0，bit1=可能为 1）+ 当前未结单；
- `orders`：单号、尺寸、目标图 BLOB、状态、时间戳；
- `rects`：每框坐标与框内逐格 `(row,col,value)` 三元组 BLOB；
- `reports`：每单至多一条，逐框状态 JSON。
