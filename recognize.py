# -*- coding: utf-8 -*-
"""L3：特征识别。确定性规则 R1–R9（见《项目需求总结更新》§4），
结合图层角色提示与 rules.json 标准孔表。识别结果用户可在 GUI 改。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from model import (Contour, Feature, FeatureParams, JobConfig, RuleParams,
                   filter_keys,
                   THROUGH_HOLE, COUNTERBORE, DRILL, CIRCULAR_POCKET,
                   RECT_POCKET, POCKET, ON_VECTOR, OUTLINE, UNKNOWN,
                   SPIRAL, OFFSET_POCKET, CONTOUR)
import geom
from io_dxf import (DxfData, ROLE_DRILL, ROLE_TOOL, ROLE_SECTION,
                    ROLE_ZERO, ROLE_GEOM, ROLE_ISLAND,
                    layer_diameter_hint)


# ----------------------------------------------------------------------------
# 规则配置（rules.json）
# ----------------------------------------------------------------------------

def hole_params_defaults() -> RuleParams:
    """孔规则默认加工参数（与历史 HoleRule 字段默认一致）。"""
    return RuleParams(depth=25.0, n_passes=3)


def layer_params_defaults() -> RuleParams:
    """图层默认加工参数（与历史 LayerDefault 字段默认一致）。"""
    return RuleParams(depth=0.0, n_passes=None, strategy=OFFSET_POCKET)


def _rule_params_from_json(d: dict | None) -> RuleParams:
    """JSON → RuleParams：多余字段过滤并告警，不崩溃（旧文件兼容）。"""
    return RuleParams(**filter_keys(RuleParams, dict(d or {})))


def split_params(d: dict) -> tuple[dict, dict]:
    """把规则 JSON 条目拆成 (匹配条件, RuleParams 字典)。

    新嵌套格式：params 键内含加工参数；旧平铺格式：加工参数混在顶层，
    按 RuleParams 字段名自动迁出。
    """
    d = dict(d)
    pd = d.pop("params", None)
    if pd is None:
        pd = {k: d.pop(k) for k in RuleParams.json_fields() if k in d}
    return d, dict(pd or {})


@dataclass
class HoleRule:
    """孔规则 = 匹配条件（直径 + 孔类型）+ 加工参数（RuleParams）。"""
    diameter: float
    kind: str = THROUGH_HOLE
    params: RuleParams = field(default_factory=hole_params_defaults)


@dataclass
class LayerDefault:
    """图层默认规则 = 加工参数（图层名作为 dict 键，不占字段）。"""
    params: RuleParams = field(default_factory=layer_params_defaults)


# rules.json 加载告警暂存（normalize/解析失败的问题清单）。
# GUI 状态栏启动回放后清空——warnings.warn 走 stderr，pythonw 下不可见，
# 故以本清单为 GUI 可见性的唯一来源。
RULES_ISSUES: list[str] = []


def _normalize_rules_data(data) -> tuple[dict, list[str]]:
    """rules.json 结构归一（返回安全 data）+ 问题清单。

    与其"校验后只告警"，不如把坏数据归一成合法形状：
    非 dict 顶层 → 置空、standard_holes 非 list（含 null）→ 置空、
    坏条目剔除、数字字段坏值回默认——保证 Rules.load 的循环
    永不因脏数据崩溃（历史：{"standard_holes": null} → TypeError）。"""
    problems: list[str] = []
    if not isinstance(data, dict):
        if data is not None:
            problems.append("rules.json 顶层应为对象，已按空配置处理")
        return {"standard_holes": [], "layer_defaults": {}}, problems
    holes = data.get("standard_holes")
    if not isinstance(holes, list):
        if "standard_holes" in data:
            problems.append("standard_holes 应为数组，已置空")
        data["standard_holes"] = []
    else:
        keep: list = []
        for i, h in enumerate(holes):
            if not isinstance(h, dict):
                problems.append(f"standard_holes[{i}] 应为对象，已剔除")
            elif isinstance(h.get("diameter"), bool) \
                    or not isinstance(h.get("diameter"), (int, float)):
                problems.append(f"standard_holes[{i}].diameter 应为数字，已剔除")
            else:
                keep.append(h)
        data["standard_holes"] = keep
    lds = data.get("layer_defaults")
    if not isinstance(lds, dict):
        if "layer_defaults" in data:
            problems.append("layer_defaults 应为对象，已置空")
        data["layer_defaults"] = {}
    else:
        num_fields = ("depth", "stepdown", "stepover_factor", "stepover_mm")
        defaults = RuleParams()
        for k in list(lds.keys()):
            v = lds[k]
            if not isinstance(v, dict):
                problems.append(f"layer_defaults['{k}'] 应为对象，已剔除")
                del lds[k]
                continue
            pd = v.get("params")
            pd = pd if isinstance(pd, dict) else v
            for f in num_fields:
                val = pd.get(f)
                if isinstance(val, bool) or (
                        val is not None and not isinstance(val, (int, float))):
                    dv = getattr(defaults, f)
                    problems.append(
                        f"layer_defaults['{k}'].{f} 应为数字，已取默认 {dv:g}")
                    pd[f] = dv
    return data, problems


@dataclass
class Rules:
    standard_holes: list[HoleRule] = field(default_factory=lambda: [
        HoleRule(11.0, THROUGH_HOLE),
        HoleRule(23.0, COUNTERBORE, RuleParams(depth=4.0, n_passes=1)),
        HoleRule(5.5, DRILL, RuleParams(tool="T2", depth=15.0,
                                        n_passes=3, stepdown=5.0)),
    ])
    layer_defaults: dict[str, LayerDefault] = field(default_factory=lambda: {
        "T01": LayerDefault(RuleParams(depth=3.0, n_passes=1)),
        "T02": LayerDefault(RuleParams(depth=10.0, n_passes=2)),
    })

    @staticmethod
    def load(path: str | Path) -> "Rules":
        p = Path(path)
        if not p.exists():
            return Rules()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data, problems = _normalize_rules_data(data)
            RULES_ISSUES.extend(problems)
            holes = []
            for h in data["standard_holes"]:
                cond, pd = split_params(h)
                holes.append(HoleRule(**filter_keys(HoleRule, cond),
                                      params=_rule_params_from_json(pd)))
            layers = {}
            for k, v in data["layer_defaults"].items():
                _, pd = split_params(v)
                layers[k] = LayerDefault(params=_rule_params_from_json(pd))
            return Rules(standard_holes=holes or Rules().standard_holes,
                         layer_defaults=layers)
        except Exception as e:  # noqa: BLE001 —— 坏文件不阻塞启动
            RULES_ISSUES.append(f"rules.json 加载失败: {e}")
            return Rules()

    def match_hole(self, d: float, snap: float = 0.15) -> HoleRule | None:
        best = None
        best_dd = snap
        for h in self.standard_holes:
            dd = abs(h.diameter - d)
            if dd <= best_dd:
                best, best_dd = h, dd
        return best


# ----------------------------------------------------------------------------
# 识别结果
# ----------------------------------------------------------------------------

@dataclass
class RecognitionResult:
    contours: list[Contour] = field(default_factory=list)
    features: list[Feature] = field(default_factory=list)
    stock: Contour | None = None
    warnings: list[str] = field(default_factory=list)


def snap_diameter(d: float, standard: list[float], tol: float) -> float:
    best = d
    best_dd = tol
    for s in standard:
        dd = abs(s - d)
        if dd <= best_dd:
            best, best_dd = s, dd
    return best


def recognize(data: DxfData, cfg: JobConfig | None = None,
              rules: Rules | None = None) -> RecognitionResult:
    """L1 → L2 → L3 主流程。"""
    cfg = cfg or JobConfig()
    rules = rules or Rules()
    res = RecognitionResult()

    # L2
    contours = geom.build_contours(data.entities, cfg)
    stock = geom.mark_stock_outline(contours)
    res.contours = contours
    res.stock = stock
    if stock is not None and stock.is_rect and stock.size:
        res.warnings.append(
            f"已识别外框 {stock.size[0]:.0f}×{stock.size[1]:.0f}（默认不加工）")

    by_id = {c.id: c for c in contours}

    # 避让岛图层打标：口袋清料时避让、不生成独立特征（岛上孔等由其它图层设定）
    for c in contours:
        if data.layer_roles.get(c.layer) == ROLE_ISLAND:
            c.is_island = True

    # ---- 同心分组（并查集） ----
    circles = [c for c in contours if c.closed and c.is_circle and c.area > 0]
    loc_dsu = geom._DSU()
    for i, a in enumerate(circles):
        for b in circles[i + 1:]:
            if math.dist(a.centroid, b.centroid) <= cfg.eps_concentric:
                loc_dsu.union(id(a), id(b))
    # 槽包含孔 → 同站
    pockets = [c for c in contours if c.closed and not c.is_circle
               and not c.is_stock_outline and c.area > 0]
    for p in pockets:
        for c in circles:
            if geom.point_in_ring(c.centroid, p.pts):
                loc_dsu.union(id(p), id(c))

    def loc_of(c: Contour) -> str:
        return f"L{loc_dsu.find(id(c)) % 100000:05d}"

    # ---- 逐环分类 ----
    feat_n = 0

    def new_feature(kind: str, c: Contour, params: FeatureParams,
                    label: str, group: str) -> Feature:
        nonlocal feat_n
        f = Feature(id=f"F{feat_n:03d}", kind=kind, contour_id=c.id,
                    label=label, group_key=group, location_id=loc_of(c),
                    params=params)
        feat_n += 1
        res.features.append(f)
        return f

    std = [h.diameter for h in rules.standard_holes] + cfg.standard_holes

    for c in contours:
        if c.is_island:
            # 避让岛：不生成独立加工特征（口袋清料时作为岛避让）
            continue
        if not c.closed:
            # R7 开放链
            f = new_feature(ON_VECTOR, c, FeatureParams(strategy="on_vector"),
                            f"开放链 {len(c.pts)}点", "开放链")
            f.warnings.append("开放轮廓：需手动确认沿矢量加工")
            continue

        if c.is_stock_outline:
            # R8 外框
            f = new_feature(OUTLINE, c, FeatureParams(strategy=CONTOUR),
                            "外框（默认跳过）", "外框")
            f.params.enabled = False
            continue

        role = data.layer_roles.get(c.layer, ROLE_GEOM)

        if c.is_circle and c.diameter:
            d_raw = c.diameter
            d = snap_diameter(d_raw, std, cfg.diameter_snap)
            rule = rules.match_hole(d, cfg.diameter_snap)

            # 图层提示：φ11/φ23 强制直径
            d_hint = layer_diameter_hint(c.layer)
            if d_hint is not None:
                d = snap_diameter(d_hint, std, cfg.diameter_snap) \
                    if any(abs(s - d_hint) <= cfg.diameter_snap for s in std) else d_hint
                rule = rules.match_hole(d, cfg.diameter_snap)

            if rule is not None and rule.kind == THROUGH_HOLE:
                # R1 通孔
                new_feature(THROUGH_HOLE, c, rule.params.onto(FeatureParams()),
                            f"φ{d:g} @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                            f"φ{d:g} 通孔")
            elif rule is not None and rule.kind == COUNTERBORE:
                # R2 候选：等同心配对后再定（先记为 COUNTERBORE）
                new_feature(COUNTERBORE, c, rule.params.onto(FeatureParams()),
                            f"φ{d:g} 沉孔 @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                            f"φ{d:g} 沉孔")
            elif rule is not None and rule.kind == DRILL:
                # R3 钻孔
                new_feature(DRILL, c, rule.params.onto(FeatureParams()),
                            f"φ{d:g} 钻孔 @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                            f"φ{d:g} 钻孔")
            else:
                # 图层角色提示
                if role == ROLE_SECTION:
                    p = FeatureParams(strategy=SPIRAL)
                    f = new_feature(DRILL, c, p, f"φ{d_raw:.1f} 剖面孔",
                                    "剖面钻孔")
                    f.warnings.append("剖面线层圆：请确认刀号与深度")
                elif role == ROLE_DRILL:
                    p = FeatureParams(strategy=SPIRAL)
                    f = new_feature(THROUGH_HOLE, c, p, f"φ{d_raw:.1f} 孔",
                                    f"φ{d_raw:.1f} 孔")
                    f.warnings.append(f"φ{d_raw:.1f} 非标准孔径：请确认参数")
                else:
                    # R4 圆形凹槽
                    p = FeatureParams(strategy=SPIRAL)
                    f = new_feature(CIRCULAR_POCKET, c, p,
                                    f"φ{d_raw:.1f} 圆槽 @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                                    f"φ{d_raw:.1f} 圆槽")
                    f.warnings.append("圆槽：深度需手填")
            continue

        # 矩形 / 一般闭环
        if c.is_rect and c.size:
            w, h = c.size
            # 图层刀号默认（T01/T02）
            # 图层默认：精确按图层名匹配 rules.json layer_defaults
            ld = rules.layer_defaults.get(c.layer)
            if ld is not None:
                p = ld.params.onto(FeatureParams())
            else:
                p = FeatureParams(strategy=OFFSET_POCKET)
            r_txt = f" R{c.corner_r:g}" if c.corner_r else ""
            f = new_feature(RECT_POCKET, c, p,
                            f"{w:g}×{h:g}{r_txt} @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                            f"{w:g}×{h:g} 沉槽")
            if ld is None:
                f.warnings.append("矩形沉槽：深度需手填")
        else:
            # R6 一般凹槽：非矩形闭环同样查图层默认规则（与矩形分支一致）
            ld = rules.layer_defaults.get(c.layer)
            if ld is not None:
                p = ld.params.onto(FeatureParams())
                f = new_feature(POCKET, c, p,
                                f"{c.layer} 凹槽 {c.area:.0f}mm² @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                                f"{c.layer} 凹槽")
            else:
                p = FeatureParams(strategy=OFFSET_POCKET)
                f = new_feature(POCKET, c, p,
                                f"凹槽 {c.area:.0f}mm² @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                                "一般凹槽")
                f.warnings.append("一般凹槽：深度需手填")

    # ---- 同心配对：THROUGH_HOLE + 同心 COUNTERBORE → paired ----
    holes = [f for f in res.features if f.kind == THROUGH_HOLE]
    bores = [f for f in res.features if f.kind == COUNTERBORE]
    for f in holes:
        c1 = by_id[f.contour_id]
        for g in bores:
            c2 = by_id[g.contour_id]
            if (c2.diameter or 0) > (c1.diameter or 0) and \
               math.dist(c1.centroid, c2.centroid) <= cfg.eps_concentric:
                f.paired_ids.append(g.id)
                g.paired_ids.append(f.id)

    # 无同伴的 COUNTERBORE 独立存在时保持原类型（浅孔）
    res.warnings.extend(data.warnings)
    return res
