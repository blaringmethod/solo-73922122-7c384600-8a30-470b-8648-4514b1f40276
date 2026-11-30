"""请求/响应模型。"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

FrameStatus = Literal["brushed", "not_brushed", "unknown"]


class BitmapIn(BaseModel):
    width: int = Field(ge=1, le=32)
    height: int = Field(ge=1, le=32)
    bitmap: List[List[int]]

    @field_validator("bitmap")
    @classmethod
    def _check(cls, v: List[List[int]], info) -> List[List[int]]:
        if not v:
            raise ValueError("bitmap 不能为空")
        if any(len(row) != len(v[0]) for row in v):
            raise ValueError("bitmap 各行长度必须一致")
        for row in v:
            for x in row:
                if x not in (0, 1):
                    raise ValueError("bitmap 只能包含 0 或 1")
        return v

    @model_validator(mode="after")
    def _check_dimensions(self):
        if len(self.bitmap) != self.height:
            raise ValueError("bitmap 行数必须等于 height")
        if self.bitmap and len(self.bitmap[0]) != self.width:
            raise ValueError("bitmap 列数必须等于 width")
        return self


class RegisterScreenIn(BitmapIn):
    pass


class TargetIn(BitmapIn):
    pass


class RectOut(BaseModel):
    row: int
    col: int
    width: int
    height: int
    area: int


class FrameOut(BaseModel):
    frame_index: int
    rect: RectOut
    cells: List["CellValue"]


class CellValue(BaseModel):
    row: int
    col: int
    value: int


class ReportIn(BaseModel):
    statuses: List[FrameStatus]


class ReportOut(BaseModel):
    statuses: List[FrameStatus]
    created_at: str


class OrderOut(BaseModel):
    order_no: str
    status: Literal["open", "reported"]
    width: int
    height: int
    target: List[List[int]]
    total_cells: int
    rectangles: List[FrameOut]
    report: Optional[ReportOut] = None
    created_at: str
    reported_at: Optional[str] = None


class ScreenOut(BaseModel):
    registered: bool
    width: Optional[int] = None
    height: Optional[int] = None
    # possible[r][c]：当前物理屏该格可能取值集合；known_grid 标记是否唯一确定
    possible: Optional[List[List[List[int]]]] = None
    known_grid: Optional[List[List[bool]]] = None
    current_order_no: Optional[str] = None


FrameOut.model_rebuild()
