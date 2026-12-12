# -*- coding: utf-8 -*-
"""旋向标准断言（020 收尾补测；021 补平行清槽接线 / 投影起点断言）。

教科书定义（M3 主轴、右刃立铣刀、俯视 XY）：顺铣 = 材料在行进方向右侧。
推论：
- outside 侧（外轮廓/外形，材料在环内）：顺铣 CW、逆铣 CCW
- inside 侧（内孔/内槽壁，材料在环外）：顺铣 CCW、逆铣 CW
基准：ArtCAM 四样例（φ30 圆 + 刀6：内顺 CCW / 内逆 CW / 外顺 CW / 外逆 CCW）。

运行：python -m pytest tests/test_direction.py -v
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import toolpath  # noqa: E402
from model import (Contour, Feature, FeatureParams, JobConfig,  # noqa: E402
                   Tool, PARALLEL_POCKET, RECT_POCKET)


def test_ring_direction_four_combinations():
    """四种组合钉死方向标准，任何改动破坏判定式立即变红。"""
    assert toolpath._ring_is_clockwise("outside", True) is True    # 外轮廓+顺铣 = CW
    assert toolpath._ring_is_clockwise("outside", False) is False  # 外轮廓+逆铣 = CCW
    assert toolpath._ring_is_clockwise("inside", True) is False    # 内孔+顺铣 = CCW
    assert toolpath._ring_is_clockwise("inside", False) is True    # 内孔+逆铣 = CW


def test_orient_ring_enforces_direction():
    """_orient_ring 按目标方向反转环（防反转逻辑被误删）。"""
    # 逆时针正方形（面积>0）：目标 CW 应反转，目标 CCW 应保持原顺序
    ccw_sq = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert toolpath._orient_ring(ccw_sq, cw=True) == list(reversed(ccw_sq))
    assert toolpath._orient_ring(ccw_sq, cw=False) == ccw_sq


# ----------------------------------------------------------------------------
# 021：平行清槽精修环 —— climb 定向接线 + 边投影起点
# ----------------------------------------------------------------------------

def test_trim_rings_wiring():
    """_trim_rings 接线验证：输出环 == _orient_ring(原环, _ring_is_clockwise(side, climb))。

    Polygon(outer, [hole])：exterior 验 wall/inside，interiors[0] 验 island/outside，
    两侧别分开断言；climb=True/False 对同一环产出方向相反的两版。
    """
    from shapely.geometry import Polygon
    outer = [(0.0, 0.0), (100.0, 0.0), (100.0, 60.0), (0.0, 60.0)]   # 口袋墙
    hole = [(40.0, 20.0), (60.0, 20.0), (60.0, 40.0), (40.0, 40.0)]  # 岛边
    poly = Polygon(outer, [hole])
    for climb in (True, False):
        rings = {side: pts for pts, side in toolpath._trim_rings(poly, climb)}
        assert set(rings) == {"inside", "outside"}
        for side, base in (("inside", outer), ("outside", hole)):
            exp = toolpath._orient_ring(base, toolpath._ring_is_clockwise(side, climb))
            assert rings[side] == exp, f"side={side} climb={climb} 接线不符"
    # climb 翻转 → 同一环方向相反
    t = {side: pts for pts, side in toolpath._trim_rings(poly, True)}
    f = {side: pts for pts, side in toolpath._trim_rings(poly, False)}
    assert t["inside"] != f["inside"] and t["outside"] != f["outside"]


def test_gen_feature_moves_passes_climb(monkeypatch):
    """传参链：gen_feature_moves 的 PARALLEL_POCKET 分支把 p.climb 传给 parallel_moves。"""
    captured: list[bool] = []
    real = toolpath.parallel_moves

    def spy(ring, islands, tool, depths, cfg, **kw):
        captured.append(kw.get("climb"))
        return real(ring, islands, tool, depths, cfg, **kw)

    monkeypatch.setattr(toolpath, "parallel_moves", spy)
    c = Contour(id="C1", closed=True,
                pts=[(0, 0), (100, 0), (100, 60), (0, 60), (0, 0)],
                area=6000.0, is_rect=True, size=(100.0, 60.0))
    for climb in (True, False):
        f = Feature(id="F1", kind=RECT_POCKET, contour_id="C1",
                    params=FeatureParams(depth=5.0, strategy=PARALLEL_POCKET,
                                         climb=climb))
        toolpath.gen_feature_moves(f, c, [c], Tool(), JobConfig())
    assert captured == [True, False], f"climb 传参链断裂: {captured}"


def test_ring_start_nearest_projection():
    """环首 = 最近边投影点；端点重合退化为顶点；无重复点；退化环原样返回。"""
    sq = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]  # 开口环
    # 边中点投影：p=(10,5) → 右边 x=10 上的 (10,5)
    out = toolpath._ring_start_nearest(sq, (10.0, 5.0))
    assert out[0] == (10.0, 5.0)
    assert any(math.dist(a, b) < 1e-9 for a, b in zip(out, out[1:])) is False
    # 环首落在对应边上（右边缘 x=10，y∈[0,10]）
    assert out[0][0] == 10.0 and 0.0 <= out[0][1] <= 10.0
    # 覆盖全部 4 顶点 + 环首：投影进环首、出原顶点不重不漏
    assert len(out) == 5 and sum(1 for v in out if v in sq) == 4
    # 投影点恰在端点 → 退化为顶点行为
    assert toolpath._ring_start_nearest(sq, (0.0, 0.0))[0] == (0.0, 0.0)
    # 相邻重合点去重：环首无重复
    for a, b in zip(out, out[1:]):
        assert math.dist(a, b) > 1e-9
    # 退化环兜底：<3 点原样返回
    assert toolpath._ring_start_nearest([(0.0, 0.0), (5.0, 5.0)],
                                        (1.0, 1.0)) == [(0.0, 0.0), (5.0, 5.0)]
