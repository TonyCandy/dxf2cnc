# -*- coding: utf-8 -*-
"""CAM 管线：DXF → 识别 → 排序 → 刀路 → 按刀分组导出（单刀单文件）。

无状态设计（重构）：不再有 CamJob 全局可变会话——每块板自带完整状态
（Board 私有本子：data/result/ordered/刀路缓存），本模块只提供
"输入板 + 配置 → 输出"的函数，不保存任何状态，切换板零拷贝，
从结构上杜绝串板（历史 bug 018/019）。

GUI 与测试共用此模块，保证两条路径行为一致。
"""
from __future__ import annotations

from pathlib import Path

from model import (JobConfig, Tool, ToolLibrary, Move, Feature, Contour,
                   RAPID, FEED, PLUNGE, RETRACT)
import io_dxf
import geom
import recognize
import sort as sortmod
import toolpath
import post_baoyuan
from io_dxf import DxfData
from recognize import Rules, RecognitionResult


# ----------------------------------------------------------------------------
# 板：一块板的私有状态容器
# ----------------------------------------------------------------------------

class Board:
    """一块板 = 一个 DXF 的识别结果 + 排序 + 刀路快照（私有本子）。

    板的全部可变状态都在这里：切板 = 换指针，不存在"存回/恢复"。
    """

    def __init__(self, name: str, path: str, result, ordered: list,
                 data=None, layer_counts: dict | None = None,
                 ignored_objs: list | None = None,
                 moves_cache: dict | None = None,
                 feature_cache: dict | None = None,
                 cfg: JobConfig | None = None,
                 lib: ToolLibrary | None = None,
                 sort_mode: str = "around"):
        self.name = name
        self.path = path
        self.result = result
        self.ordered = ordered
        # 过程文件板的空 DXF 数据壳（每板独立实例，防类属性共享 mutate）
        self.data = data if data is not None else DxfData()
        self.layer_counts = layer_counts or {}
        # 忽略层显示对象列表（画布"忽略层"开关用）：
        # {"kind": "polyline"/"circle"/"text"/"point", ...}
        self.ignored_objs = ignored_objs or []
        # 刀路快照 {tool_id: [Move]}（baoyuan 恢复后画布可复查刀轨）
        self.moves_cache = moves_cache or {}
        # 按特征分组刀路快照 {feature_id: [Move]}（覆盖区点选高亮复查一致性）
        self.feature_cache = feature_cache or {}
        # 板级配置/刀具库快照（来自 .baoyuan）；None=跟随 App 全局，
        # 全局改刀立即生效。混选打开时快照存这里，不再静默丢弃。
        self.cfg = cfg
        self.lib = lib
        # 板级排序策略（多板各自独立保留；新板默认绕板）
        self.sort_mode = sort_mode or "around"


# ----------------------------------------------------------------------------
# 管线：无状态函数（板与配置全部由参数传入）
# ----------------------------------------------------------------------------

def load_board(dxf_path: str | Path, cfg: JobConfig,
               rules: Rules | None = None) -> Board:
    """读 DXF → 识别 → 返回带完整状态的 Board（ordered 初始为空）。"""
    data = io_dxf.read_dxf(dxf_path, cfg)
    result = recognize.recognize(data, cfg, rules)
    return Board(Path(dxf_path).stem, str(dxf_path), result, [], data)


def sort_board(board: Board, strategy: str = "around") -> list[Feature]:
    """对 board.result.features 排序，写入并返回 board.ordered。"""
    board.ordered = sortmod.sort_features(
        board.result.features, board.result.contours, strategy)
    return board.ordered


def moves_by_tool(board: Board, lib: ToolLibrary,
                  cfg: JobConfig) -> dict[str, list[Move]]:
    """board.ordered → {tool_id: Move[]}。跳过 enabled=False。

    板内无排序时按绕板（around）现排（与历史行为一致）。
    刀具库/配置板级优先（.baoyuan 快照），全局兜底。
    """
    eff_lib = board.lib or lib
    eff_cfg = board.cfg or cfg
    if not board.ordered:
        sort_board(board, board.sort_mode)
    by_id = {c.id: c for c in board.result.contours}
    out: dict[str, list[Move]] = {}
    for f in board.ordered:
        if not f.params.enabled:
            continue
        c = by_id.get(f.contour_id)
        if c is None or f.params.depth <= 0:
            continue
        try:
            tool = eff_lib.get(f.params.tool_id)
        except KeyError:
            f.warnings.append(f"未知刀具 {f.params.tool_id}，跳过")
            continue
        mv = toolpath.gen_feature_moves(f, c, board.result.contours, tool,
                                        eff_cfg)
        if mv:
            out.setdefault(f.params.tool_id, []).extend(mv)
    return out


def moves_by_feature(board: Board, lib: ToolLibrary,
                     cfg: JobConfig) -> dict[str, list[Move]]:
    """已排序特征 → {feature_id: Move[]}（全部启用特征，不分刀）。

    过滤规则与 moves_by_tool 一致（enabled / 有轮廓 / depth>0 / 已知刀具），
    供覆盖区按特征高亮、baoyuan 快照按特征存刀路使用。
    刀具库/配置板级优先（.baoyuan 快照），全局兜底。
    """
    eff_lib = board.lib or lib
    eff_cfg = board.cfg or cfg
    if not board.ordered:
        sort_board(board, board.sort_mode)
    by_id = {c.id: c for c in board.result.contours}
    out: dict[str, list[Move]] = {}
    for f in board.ordered:
        if not f.params.enabled:
            continue
        c = by_id.get(f.contour_id)
        if c is None or f.params.depth <= 0:
            continue
        try:
            tool = eff_lib.get(f.params.tool_id)
        except KeyError:
            continue          # 警告已在 moves_by_tool 记过，不重复
        mv = toolpath.gen_feature_moves(f, c, board.result.contours, tool,
                                        eff_cfg)
        if mv:
            out[f.id] = mv
    return out


def export_by_tool(board: Board, out_dir: str | Path, lib: ToolLibrary,
                   cfg: JobConfig, basename: str | None = None) -> dict[str, str]:
    """每把刀一个 .cnc 文件：{basename}-{tool}.cnc。返回 {tool_id: 路径}。

    basename 缺省用板名；单板导出时由 GUI 传用户选择的文件名。
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    basename = basename or board.name
    written: dict[str, str] = {}
    eff_lib = board.lib or lib
    eff_cfg = board.cfg or cfg
    for tool_id, moves in moves_by_tool(board, lib, cfg).items():
        tool = eff_lib.get(tool_id)
        path = out_dir / f"{basename}-{tool_id}.cnc"
        post_baoyuan.write_cnc(str(path), moves, tool, eff_cfg)
        written[tool_id] = str(path)
    return written
