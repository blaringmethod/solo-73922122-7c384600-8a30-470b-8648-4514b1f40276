"""规划算法单元测试：至多两个不相交矩形、面积最小。"""

from app.planner import Rect, bounding_box, plan_rectangles


def area_of(rects):
    return sum(r.area for r in rects)


def test_empty():
    assert plan_rectangles([]) == []


def test_single_cell():
    assert plan_rectangles([(0, 0)]) == [Rect(0, 0, 1, 1)]


def test_single_rect_when_connected_block():
    cells = [(r, c) for r in range(2, 5) for c in range(3, 6)]
    rects = plan_rectangles(cells)
    assert rects == [Rect(2, 3, 3, 3)]
    assert area_of(rects) == 9


def test_diagonal_two_cells_prefer_two_singles():
    # 单包围盒面积 4，两个 1x1 面积 2
    rects = plan_rectangles([(0, 0), (2, 2)])
    assert len(rects) == 2
    assert area_of(rects) == 2
    assert not rects[0].overlaps(rects[1])
    covered = {p for r in rects for p in r.cells()}
    assert {(0, 0), (2, 2)} <= covered


def test_u_shape_two_rect_limit_cannot_avoid_hole():
    # 3x3 去掉中心：仅允许两个不相交矩形时，任何切分都躲不开中心空洞，
    # 最优面积为 9（与单包围盒并列，按确定性规则取单盒）
    cells = [(r, c) for r in range(3) for c in range(3) if (r, c) != (1, 1)]
    rects = plan_rectangles(cells)
    assert len(rects) == 1
    covered = {p for r in rects for p in r.cells()}
    assert set(cells) <= covered
    assert area_of(rects) == 9


def test_vertical_split():
    # 左右两列、中间空列：整盒 12，两个 1x4 = 8
    cells = [(r, 0) for r in range(4)] + [(r, 2) for r in range(4)]
    rects = plan_rectangles(cells)
    assert len(rects) == 2
    assert area_of(rects) == 8


def test_two_rectangles_always_cover_all():
    import random

    random.seed(42)
    for _ in range(200):
        n = random.randint(1, 40)
        cells = {(random.randrange(10), random.randrange(10)) for _ in range(n)}
        rects = plan_rectangles(cells)
        assert 1 <= len(rects) <= 2
        covered = {p for r in rects for p in r.cells()}
        assert cells <= covered
        if len(rects) == 2:
            assert not rects[0].overlaps(rects[1])


def test_optimal_against_bruteforce():
    """小规模暴力枚举所有切线方案，验证规划结果面积等于最优。"""
    import itertools
    import random

    random.seed(7)
    for _ in range(100):
        rows = random.randint(1, 4)
        cols = random.randint(1, 4)
        cells = {
            (r, c)
            for r in range(rows)
            for c in range(cols)
            if random.random() < 0.5
        }
        if not cells:
            continue
        full = bounding_box(sorted(cells))
        best = full.area  # 单盒
        for cut_r in range(rows + 1):
            for cut_c in range(cols + 1):
                # 允许只用一条切线（另一条取边界），枚举水平/竖直切分
                groups = []
                top = {p for p in cells if p[0] < cut_r}
                bottom = cells - top
                if top and bottom:
                    groups.append((top, bottom))
                left = {p for p in cells if p[1] < cut_c}
                right = cells - left
                if left and right:
                    groups.append((left, right))
                for g1, g2 in groups:
                    b1, b2 = bounding_box(sorted(g1)), bounding_box(sorted(g2))
                    if b1 is not None and b2 is not None and not b1.overlaps(b2):
                        best = min(best, b1.area + b2.area)
        rects = plan_rectangles(cells)
        assert area_of(rects) == best, (cells, rects, best)


def test_bounding_box():
    assert bounding_box([(1, 2), (3, 5)]) == Rect(1, 2, 4, 3)
    assert bounding_box([]) is None
