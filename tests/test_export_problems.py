# -*- coding: utf-8 -*-
"""_collect_export_problems 纯函数单测（022）：无深度 / 深度超板厚 / 刀径过大。

运行：python -m pytest tests/test_export_problems.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cnc_gui import _collect_export_problems  # noqa: E402
from model import (Contour, Feature, FeatureParams, Tool, ToolLibrary,  # noqa: E402
                   THROUGH_HOLE, RECT_POCKET)


def _circle_contour(cid: str = "C1", dia: float = 11.0) -> Contour:
    return Contour(id=cid, closed=True, is_circle=True, diameter=dia)


def _hole(label: str = "φ11 通孔", depth: float = 11.0, order: int = 3,
          tool_id: str = "T1", enabled: bool = True,
          contour_id: str = "C1", kind: str = THROUGH_HOLE) -> Feature:
    return Feature(id="F", kind=kind, contour_id=contour_id, label=label,
                   order=order,
                   params=FeatureParams(depth=depth, tool_id=tool_id,
                                        enabled=enabled))


def _lib(dia: float = 6.0, tool_id: str = "T1") -> ToolLibrary:
    lib = ToolLibrary()
    lib.tools[tool_id] = Tool(id=tool_id, diameter=dia)
    return lib


def test_disabled_skipped():
    """disabled 特征直接跳过，不产生任何问题。"""
    feats = [_hole(enabled=False, depth=0.0)]  # 又禁用又无深度
    assert _collect_export_problems(feats, [], _lib(), 20.0) == []


def test_no_depth_and_over_thickness():
    """depth<=0 记"无深度"；depth>板厚 记"深度超板厚…检查工序深度设置"。"""
    probs = _collect_export_problems([_hole(depth=0.0)], [], _lib(), 20.0)
    assert probs == ["φ11 通孔（序 3）：无深度"]

    probs = _collect_export_problems(
        [_hole(depth=25.0)], [], _lib(), 20.0, prefix="[板A] ")
    assert len(probs) == 1
    assert probs[0] == ("[板A] φ11 通孔（序 3）："
                        "深度超板厚（25.00 > 20.00），检查工序深度设置")


def test_depth_equal_thickness_ok():
    """depth == 板厚（切透）合法，不记问题。"""
    assert _collect_export_problems([_hole(depth=20.0)], [], _lib(),
                                    20.0) == []
    # 浮点边界：20.000000001 也在 1e-9 容差内
    assert _collect_export_problems([_hole(depth=20.0 + 5e-10)], [], _lib(),
                                    20.0) == []


def test_tool_too_large():
    """刀径 > 圆直径 − 0.2 记"刀径过大（需要 ≤φ…）"。"""
    probs = _collect_export_problems([_hole()], [_circle_contour(dia=11.0)],
                                     _lib(dia=11.0), 20.0)
    assert probs == ["φ11 通孔（序 3）：刀径过大（需要 ≤φ10.8）"]
    # 刀径恰好等于上限：合法
    probs = _collect_export_problems([_hole()], [_circle_contour(dia=11.0)],
                                     _lib(dia=10.8), 20.0)
    assert probs == []


def test_prefix_and_order():
    """prefix 拼在每条前；order=0 不拼"（序 N）"；order 非 0 拼上。"""
    no_order = _hole(order=0, depth=0.0)
    probs = _collect_export_problems([no_order], [], _lib(), 20.0,
                                     prefix="[板B] ")
    assert probs == ["[板B] φ11 通孔：无深度"]
    with_order = _hole(order=7, depth=0.0)
    probs = _collect_export_problems([with_order], [], _lib(), 20.0,
                                     prefix="[板B] ")
    assert probs == ["[板B] φ11 通孔（序 7）：无深度"]


def test_non_circle_toolsize_not_checked():
    """非圆轮廓不做刀径检查（矩形沉槽等不受刀径闸门）。"""
    rect = Contour(id="C2", closed=True, is_rect=True, size=(100.0, 60.0))
    f = _hole(label="矩形沉槽", kind=RECT_POCKET, contour_id="C2")
    assert _collect_export_problems([f], [rect], _lib(dia=50.0), 20.0) == []


def test_pure_function_no_mutation():
    """纯函数：不修改特征与轮廓入参。"""
    f = _hole(depth=25.0)
    ct = _circle_contour()
    before = (f.params.depth, f.order, f.label, ct.diameter)
    _collect_export_problems([f], [ct], _lib(), 20.0)
    assert (f.params.depth, f.order, f.label, ct.diameter) == before
