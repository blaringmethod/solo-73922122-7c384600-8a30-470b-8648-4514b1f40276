"""矩形工单规划：用至多两个互不重叠的轴对齐矩形覆盖所有需刷新格，
使被覆盖的总格数（面积之和）最少。

正确性依据：两个不相交的轴对齐矩形，行区间与列区间不可能同时相交，
否则其交区域非空。因此任意两矩形方案之间必存在一条水平或竖直的网格
分界线把二者分开。枚举刷新集合包围盒内的所有水平/竖直切线，取两侧
各自包围盒面积和的最小值，即可得到全局最优；单包围盒方案作为
切线退化情形一并参与比较。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Set, Tuple


@dataclass(frozen=True)
class Rect:
    row: int  # 顶行（含）
    col: int  # 左列（含）
    width: int
    height: int

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def row_end(self) -> int:
        return self.row + self.height

    @property
    def col_end(self) -> int:
        return self.col + self.width

    def cells(self) -> Iterable[Tuple[int, int]]:
        for r in range(self.row, self.row_end):
            for c in range(self.col, self.col_end):
                yield r, c

    def overlaps(self, other: "Rect") -> bool:
        return not (
            self.row_end <= other.row
            or other.row_end <= self.row
            or self.col_end <= other.col
            or other.col_end <= self.col
        )


def bounding_box(cells: Sequence[Tuple[int, int]]) -> Optional[Rect]:
    if not cells:
        return None
    rmin = min(r for r, _ in cells)
    rmax = max(r for r, _ in cells)
    cmin = min(c for _, c in cells)
    cmax = max(c for _, c in cells)
    return Rect(rmin, cmin, cmax - cmin + 1, rmax - rmin + 1)


def _signature(rects: Tuple[Rect, ...]) -> tuple:
    return tuple((x.row, x.col, x.width, x.height) for x in rects)


def plan_rectangles(mismatch: Iterable[Tuple[int, int]]) -> List[Rect]:
    """返回覆盖 mismatch 全部格的 1~2 个互不重叠矩形；空集合返回空列表。"""
    cells = sorted(set(mismatch))
    if not cells:
        return []

    full = bounding_box(cells)
    assert full is not None
    # 候选评分：(总面积, 矩形数, 确定性签名)，逐级取小
    best: Tuple[int, int, tuple, Tuple[Rect, ...]] = (
        full.area,
        1,
        _signature((full,)),
        (full,),
    )

    def consider(r1: Rect, r2: Rect) -> None:
        nonlocal best
        if r1.overlaps(r2):
            return
        rects = tuple(sorted((r1, r2), key=lambda x: (x.row, x.col, x.height, x.width)))
        cand = (r1.area + r2.area, 2, _signature(rects), rects)
        if cand[:3] < best[:3]:
            best = cand

    cell_set: Set[Tuple[int, int]] = set(cells)

    # 水平切线：行号 <= cut 的格归上侧
    for cut in range(full.row, full.row_end - 1):
        top = [p for p in cells if p[0] <= cut]
        bottom = [p for p in cells if p[0] > cut]
        if top and bottom:
            consider(bounding_box(top), bounding_box(bottom))  # type: ignore[arg-type]

    # 竖直切线：列号 <= cut 的格归左侧
    for cut in range(full.col, full.col_end - 1):
        left = [p for p in cells if p[1] <= cut]
        right = [p for p in cells if p[1] > cut]
        if left and right:
            consider(bounding_box(left), bounding_box(right))  # type: ignore[arg-type]

    return list(best[3])
