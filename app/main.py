"""展馆电子纸屏刷工单服务。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Dict

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import service
from .db import init_db
from .schemas import (
    BackfillAcceptedOut,
    BackfillIn,
    BackfillOut,
    OrderOut,
    RegisterScreenIn,
    ReportIn,
    ScreenOut,
    TargetIn,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="展馆电子纸屏刷工单 API",
    version="1.1.0",
    description=(
        "登记不超过 32×32 的黑白格图作为初始画面；换图时生成至多两个互不重叠"
        "矩形的刷新工单，使刷总格数最少；支持中断回报与结果不明的不确定性记账；"
        "支持展务员事后按已结工单号补录巡查读数，重放历史校正当前屏面。"
    ),
    lifespan=lifespan,
)

# 模块导入即建表（幂等），保证 TestClient 不触发 lifespan 时也可用
init_db()


@app.exception_handler(service.ServiceError)
async def _service_error_handler(_: Request, exc: service.ServiceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok"}


@app.post("/screen/register", response_model=ScreenOut, status_code=201)
def register_screen(body: RegisterScreenIn) -> Any:
    """登记电子纸屏并写入初始黑白画面（仅允许登记一次）。"""
    return service.register_screen(body.width, body.height, body.bitmap)


@app.get("/screen", response_model=ScreenOut)
def get_screen() -> Any:
    """查看屏面记录：每格当前可能取值集合及是否唯一确定、当前未结单号。"""
    return service.get_screen_state()


@app.post("/orders", status_code=201)
def create_order(body: TargetIn) -> Any:
    """提交新目标图换图。

    - 无需刷新：返回 200 + created=false，不开单；
    - 正常开单：返回 201 及至多两个互不重叠矩形的工单；
    - 已有未结单：返回 409。
    每个矩形给出框坐标及框内每格要写入的格值（即目标图对应格的值）。
    """
    data, created = service.create_order(body.width, body.height, body.bitmap)
    if not created:
        return JSONResponse(status_code=200, content=data)
    return data


@app.get("/orders", response_model=list[OrderOut])
def list_orders() -> Any:
    return service.list_orders()


@app.get("/orders/{order_no}", response_model=OrderOut)
def get_order(order_no: str) -> Any:
    return service.get_order(order_no)


@app.post("/orders/{order_no}/report", response_model=OrderOut)
def report_order(order_no: str, body: ReportIn) -> Any:
    """逐框回报：brushed 已刷 / not_brushed 未刷 / unknown 结果不明。

    - 已刷格按单上格值入账；未刷格保持原状；
    - 不明格保留刷前可能值与本单要写值，供下次换图判定；
    - 回报后工单结单；重报已结旧单返回 409，屏面记录不变。
    """
    return service.report_order(order_no, body.statuses)


@app.post("/orders/{order_no}/backfill", response_model=BackfillAcceptedOut, status_code=201)
def backfill_order(order_no: str, body: BackfillIn) -> Any:
    """补录巡查读数：按巡查时的已结工单号，提交一批格位与黑白值。

    - 工单须已结单；读数须符合该单结单后的可能值，同批读数也须互相相符；
    - 读数落入历史锚点后，按原逐框回报规则重放后续事件：已刷的格照单覆盖，
      不明格并集，未刷格保持；不得与已入账的后续补录批次矛盾；
    - 任一格有矛盾：返回 409 及冲突单号与格位，整批退回，屏面记录不变；
    - 成功：读数与校正后的当前屏面一起入账（201）。
    """
    cells = [(c.row, c.col, c.value) for c in body.cells]
    return service.backfill_order(order_no, cells)


@app.get("/backfills", response_model=list[BackfillOut])
def list_backfills() -> Any:
    """补录台账：全部已入账的读数批次（按落库先后）。"""
    return service.list_backfills()
