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
                   filter_keys, migrate_strategy,
                   THROUGH_HOLE, COUNTERBORE, DRILL, CIRCULAR_POCKET,
                   RECT_POCKET, POCKET, ON_VECTOR, OUTLINE, UNKNOWN,
                   SPIRAL, OFFSET_POCKET, CONTOUR, VECTOR_CUT)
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
    """孔规则 = 匹配条件（直径 + 孔类型）+ 加工参数（RuleParams）+ 启用开关。"""
    diameter: float
    kind: str = THROUGH_HOLE
    enabled: bool = True
    params: RuleParams = field(default_factory=hole_params_defaults)


@dataclass
class LayerDefault:
    """图层/预设规则 = 加工参数 + 启用开关（图层名/规则名作为 dict 键，不占字段）。"""
    enabled: bool = True
    params: RuleParams = field(default_factory=layer_params_defaults)


def _preset_seed_defaults() -> dict[str, LayerDefault]:
    """分支预设种子（023-2，按分支匹配）：rules.json 无 preset_rules 时播种，
    不自动写回文件。键 = R 分支名（与 recognize 各兜底分支一一对应），
    参数 = 该分支当前硬编码默认（depth=0 + 警告），在规则集窗口可编辑——
    编辑后该分支所有特征用此参数，与图层名无关（图层差异化走图层规则）。"""
    return {
        "圆槽":    LayerDefault(params=RuleParams(depth=0.0, strategy=SPIRAL)),          # R4 圆兜底
        "矩形沉槽": LayerDefault(params=RuleParams(depth=0.0, strategy=OFFSET_POCKET)),  # R5 兜底
        "凹槽":    LayerDefault(params=RuleParams(depth=0.0, strategy=OFFSET_POCKET)),   # R6 兜底
        "开放链":  LayerDefault(params=RuleParams(depth=0.0, strategy=VECTOR_CUT)),      # R7（023-3：沿中心线并入沿矢量加工，刀位居中）
        "外框":    LayerDefault(params=RuleParams(depth=0.0, strategy=CONTOUR)),          # R8
        "剖面孔":  LayerDefault(params=RuleParams(depth=0.0, strategy=SPIRAL)),           # 剖面角色圆
        "非标孔":  LayerDefault(params=RuleParams(depth=0.0, strategy=SPIRAL)),           # 钻孔角色圆
    }


def _containment_match(rules: dict, layer: str):
    """包含匹配（单一来源）：跳过停用规则，规则名含于图层名先到先得。"""
    for name, r in rules.items():
        if not getattr(r, "enabled", True):
            continue
        if name and name in layer:
            return r
    return None


def match_layer_rule(layer_defaults: dict, layer: str):
    """图层规则匹配：精确名优先，其次按规则列表顺序做「规则名含于图层名」的
    包含匹配，先到先得——列表顺序即优先级（规则集里可置顶/上移/下移）。
    停用规则跳过（精确命中停用也跳，落下一优先级）。
    （023 新建：此前 R5/R6 是 dict.get 纯精确匹配。）"""
    if layer in layer_defaults:
        ld = layer_defaults[layer]
        if getattr(ld, "enabled", True):
            return ld
    return _containment_match(layer_defaults, layer)


def match_preset_rule(preset_rules: dict, branch: str):
    """分支预设匹配（023-2）：按 R 分支名精确取该分支的参数配置，
    停用/未配置 → None（调用方走原硬编码兜底）。与图层名无关。"""
    pr = preset_rules.get(branch)
    if pr is not None and getattr(pr, "enabled", True):
        return pr
    return None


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
        return {"standard_holes": [], "layer_defaults": {},
                "preset_rules": []}, problems

    def _fix_enabled(v: dict, where: str) -> None:
        """enabled 缺失/非 bool → True（023 §3.2：停用必须是显式 false）。"""
        if "enabled" in v and not isinstance(v["enabled"], bool):
            problems.append(f"{where}.enabled 应为布尔，已按启用处理")
            v["enabled"] = True

    def _migrate_strategy(pd: dict, where: str) -> None:
        """旧文件策略迁移（023-3）：on_vector → vector_cut（沿中心线并入沿矢量）。"""
        s = pd.get("strategy")
        if isinstance(s, str):
            ms = migrate_strategy(s)
            if ms != s:
                problems.append(f"{where}.strategy '{s}' 已迁移为 '{ms}'")
                pd["strategy"] = ms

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
                _fix_enabled(h, f"standard_holes[{i}]")
                hpd = h.get("params")
                _migrate_strategy(hpd if isinstance(hpd, dict) else h,
                                  f"standard_holes[{i}]")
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
            _fix_enabled(v, f"layer_defaults['{k}']")
            _migrate_strategy(pd, f"layer_defaults['{k}']")
            for f in num_fields:
                val = pd.get(f)
                if isinstance(val, bool) or (
                        val is not None and not isinstance(val, (int, float))):
                    dv = getattr(defaults, f)
                    problems.append(
                        f"layer_defaults['{k}'].{f} 应为数字，已取默认 {dv:g}")
                    pd[f] = dv
    presets = data.get("preset_rules")
    if not isinstance(presets, list):
        if "preset_rules" in data:
            problems.append("preset_rules 应为数组，已置空")
        data["preset_rules"] = []
    else:
        keep = []
        for i, p in enumerate(presets):
            if not isinstance(p, dict) or not isinstance(p.get("name"), str) \
                    or not p.get("name"):
                problems.append(f"preset_rules[{i}] 应为带非空 name 的对象，已剔除")
                continue
            _fix_enabled(p, f"preset_rules[{i}]")
            ppd = p.get("params")
            _migrate_strategy(ppd if isinstance(ppd, dict) else p,
                              f"preset_rules[{i}]")
            keep.append(p)
        data["preset_rules"] = keep
    return data, problems


@dataclass
class Rules:
    standard_holes: list[HoleRule] = field(default_factory=lambda: [
        HoleRule(11.0, THROUGH_HOLE),
        HoleRule(23.0, COUNTERBORE,
                 params=RuleParams(depth=4.0, n_passes=1)),
        HoleRule(5.5, DRILL,
                 params=RuleParams(tool="T2", depth=15.0,
                                   n_passes=3, stepdown=5.0)),
    ])
    layer_defaults: dict[str, LayerDefault] = field(default_factory=lambda: {
        "T01": LayerDefault(params=RuleParams(depth=3.0, n_passes=1)),
        "T02": LayerDefault(params=RuleParams(depth=10.0, n_passes=2)),
    })
    preset_rules: dict[str, LayerDefault] = field(
        default_factory=_preset_seed_defaults)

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
                cond, pd = split_params(v)   # cond=去掉 params 的副本（含 enabled）
                layers[k] = LayerDefault(**filter_keys(LayerDefault, cond),
                                         params=_rule_params_from_json(pd))
            presets = {}
            for item in data["preset_rules"]:
                cond, pd = split_params(item)
                cond.pop("name", None)   # name 作 dict 键，不进 LayerDefault
                presets[item["name"]] = LayerDefault(
                    **filter_keys(LayerDefault, cond),
                    params=_rule_params_from_json(pd))
            # preset_rules 缺失/空 → 播种（不写回文件，[写入文件] 后落盘）
            if not presets:
                presets = _preset_seed_defaults()
            return Rules(standard_holes=holes or Rules().standard_holes,
                         layer_defaults=layers, preset_rules=presets)
        except Exception as e:  # noqa: BLE001 —— 坏文件不阻塞启动
            RULES_ISSUES.append(f"rules.json 加载失败: {e}")
            return Rules()

    def match_hole(self, d: float, snap: float = 0.15) -> HoleRule | None:
        best = None
        best_dd = snap
        for h in self.standard_holes:
            if not h.enabled:            # 停用孔规则跳过 → 该直径圆落下一优先级
                continue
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


_WARN_DEPTH_ZERO = "深度为 0：请确认参数"


def _warn_depth_zero(f: Feature) -> None:
    """规则命中但深度未填：统一追加一次通用告警（原地修改 f.warnings）。

    收敛 recognize 各规则分支里重复内联的「深度为 0 的通用告警」，
    避免同一含义的告警在 5 处分支各写一遍、后续改文案出现漂移。
    """
    if f.params.depth <= 0:
        f.warnings.append(_WARN_DEPTH_ZERO)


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
            # R7 开放链：图层规则 → 分支预设（开放链）→ 默认（023）
            ld = match_layer_rule(rules.layer_defaults, c.layer)
            pr = match_preset_rule(rules.preset_rules, "开放链")
            src = ld or pr
            p = src.params.onto(FeatureParams()) if src is not None \
                else FeatureParams(strategy=VECTOR_CUT)   # 023-3：居中=原沿中心线
            f = new_feature(ON_VECTOR, c, p, f"开放链 {len(c.pts)}点", "开放链")
            f.warnings.append("开放轮廓：需手动确认沿矢量加工")
            continue

        if c.is_stock_outline:
            # R8 外框：保持默认停用行为，仅参数来源变化（023）
            ld = match_layer_rule(rules.layer_defaults, c.layer)
            pr = match_preset_rule(rules.preset_rules, "外框")
            src = ld or pr
            p = src.params.onto(FeatureParams()) if src is not None \
                else FeatureParams(strategy=CONTOUR)
            f = new_feature(OUTLINE, c, p, "外框（默认跳过）", "外框")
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
                # ② 图层规则 → ③ 分支预设（按 R 分支取，023-2）→ ④ 硬编码兜底
                ld = match_layer_rule(rules.layer_defaults, c.layer)
                if ld is not None:
                    p = ld.params.onto(FeatureParams())
                    f = new_feature(CIRCULAR_POCKET, c, p,
                                    f"φ{d_raw:.1f} 孔·图层规则 @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                                    f"φ{d_raw:.1f} 圆槽")
                    _warn_depth_zero(f)
                    continue
                # ③/④：按角色分支取预设；未配置该分支预设 → 原硬编码兜底（原样保留）
                if role == ROLE_SECTION:
                    pr = match_preset_rule(rules.preset_rules, "剖面孔")
                    p = pr.params.onto(FeatureParams()) if pr is not None \
                        else FeatureParams(strategy=SPIRAL)
                    f = new_feature(DRILL, c, p, f"φ{d_raw:.1f} 剖面孔",
                                    "剖面钻孔")
                    if pr is None:
                        f.warnings.append("剖面线层圆：请确认刀号与深度")
                    else:
                        _warn_depth_zero(f)
                elif role == ROLE_DRILL:
                    pr = match_preset_rule(rules.preset_rules, "非标孔")
                    p = pr.params.onto(FeatureParams()) if pr is not None \
                        else FeatureParams(strategy=SPIRAL)
                    f = new_feature(THROUGH_HOLE, c, p, f"φ{d_raw:.1f} 孔",
                                    f"φ{d_raw:.1f} 孔")
                    if pr is None:
                        f.warnings.append(f"φ{d_raw:.1f} 非标准孔径：请确认参数")
                    else:
                        _warn_depth_zero(f)
                else:
                    pr = match_preset_rule(rules.preset_rules, "圆槽")
                    p = pr.params.onto(FeatureParams()) if pr is not None \
                        else FeatureParams(strategy=SPIRAL)
                    f = new_feature(CIRCULAR_POCKET, c, p,
                                    f"φ{d_raw:.1f} 圆槽 @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                                    f"φ{d_raw:.1f} 圆槽")
                    if pr is None:
                        f.warnings.append("圆槽：深度需手填")
                    else:
                        _warn_depth_zero(f)
            continue

        # 矩形 / 一般闭环
        if c.is_rect and c.size:
            w, h = c.size
            # 图层默认：精确→顺序包含匹配（023 升级），未命中落预设规则，再兜底
            ld = match_layer_rule(rules.layer_defaults, c.layer)
            if ld is not None:
                p = ld.params.onto(FeatureParams())
            else:
                pr = match_preset_rule(rules.preset_rules, "矩形沉槽")
                if pr is not None:
                    p = pr.params.onto(FeatureParams())
                else:
                    p = FeatureParams(strategy=OFFSET_POCKET)
            r_txt = f" R{c.corner_r:g}" if c.corner_r else ""
            f = new_feature(RECT_POCKET, c, p,
                            f"{w:g}×{h:g}{r_txt} @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                            f"{w:g}×{h:g} 沉槽")
            if ld is None and p.depth <= 0:
                # 规则全未命中 → 原"矩形沉槽：深度需手填"；规则命中但 depth=0 → 通用提示
                f.warnings.append("矩形沉槽：深度需手填" if pr is None
                                  else _WARN_DEPTH_ZERO)
        else:
            # R6 一般凹槽：非矩形闭环同样查图层默认规则（023：精确→包含 + 分支预设）
            ld = match_layer_rule(rules.layer_defaults, c.layer)
            pr = match_preset_rule(rules.preset_rules, "凹槽")
            src = ld or pr
            if src is not None:
                p = src.params.onto(FeatureParams())
                f = new_feature(POCKET, c, p,
                                f"{c.layer} 凹槽 {c.area:.0f}mm² @ ({c.centroid[0]:.1f}, {c.centroid[1]:.1f})",
                                f"{c.layer} 凹槽")
                _warn_depth_zero(f)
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
