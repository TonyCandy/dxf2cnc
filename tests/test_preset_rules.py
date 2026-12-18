# -*- coding: utf-8 -*-
"""023 单测：预设规则匹配 / 启用开关 / rules.json 兼容加载与播种。

运行：python -m pytest tests/test_preset_rules.py -v
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from model import RuleParams, migrate_strategy  # noqa: E402
from recognize import (Rules, LayerDefault, match_layer_rule,  # noqa: E402
                       match_preset_rule, _preset_seed_defaults)


def test_migrate_strategy():
    """023-3：沿中心线并入沿矢量加工（刀位居中，行为零变化）。"""
    assert migrate_strategy("on_vector") == "vector_cut"
    assert migrate_strategy("vector_cut") == "vector_cut"
    assert migrate_strategy("spiral") == "spiral"    # 其它策略不动


def test_old_rules_json_on_vector_migrated(tmp_path):
    """旧 rules.json 含 on_vector → 加载时自动迁移为 vector_cut。"""
    old = {"standard_holes": [], "layer_defaults": {},
           "preset_rules": [{"name": "开放链",
                             "params": {"depth": 5.0, "strategy": "on_vector"}}]}
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    r = Rules.load(p)
    assert r.preset_rules["开放链"].params.strategy == "vector_cut"
    # 种子开放链也是 vector_cut（沿矢量加工 + 居中 = 原沿中心线行为）
    assert _preset_seed_defaults()["开放链"].params.strategy == "vector_cut"


def _ld(depth: float, enabled: bool = True) -> LayerDefault:
    return LayerDefault(enabled=enabled, params=RuleParams(depth=depth))


def test_match_layer_rule_exact_first():
    """精确名优先；精确命中停用 → 落包含匹配（023 修正：精确命中也要查 enabled）。"""
    rules = {"轮廓外": _ld(20.0), "轮廓外 深22": _ld(22.0)}
    assert match_layer_rule(rules, "轮廓外 深22").params.depth == 22.0
    rules2 = {"轮廓外": _ld(20.0), "轮廓外 深22": _ld(22.0, enabled=False)}
    # 精确键停用 → 不直接返回，落包含匹配 → 命中短名
    assert match_layer_rule(rules2, "轮廓外 深22").params.depth == 20.0


def test_match_layer_rule_containment_order():
    """包含匹配按列表顺序先到先得（图层名同时含两个规则名时顺序定胜负）。"""
    # 图层名 "T01 区域清除" 同时包含 "区域清除" 与 "T01" → 先到先得
    clearing_first = {"区域清除": _ld(10.0), "T01": _ld(3.0)}
    tool_first = {"T01": _ld(3.0), "区域清除": _ld(10.0)}
    assert match_layer_rule(clearing_first, "T01 区域清除").params.depth == 10.0
    assert match_layer_rule(tool_first, "T01 区域清除").params.depth == 3.0
    # 嵌套场景（§8.2）：图层 "轮廓外 深22" 精确命中长名；长名缺失时落短名包含
    rules = {"轮廓外": _ld(20.0)}
    assert match_layer_rule(rules, "轮廓外 深22").params.depth == 20.0


def test_match_layer_rule_disabled_skip():
    """停用规则跳过 → 落到下一优先级（返回 None 则由调用方走预设/兜底）。"""
    rules = {"孔 深22": _ld(22.0, enabled=False)}
    assert match_layer_rule(rules, "孔 深22") is None
    assert match_layer_rule(rules, "孔 深33") is None   # 停用规则不做包含匹配
    rules2 = {"孔 深22": _ld(22.0, enabled=False), "孔": _ld(11.0)}
    assert match_layer_rule(rules2, "孔 深22").params.depth == 11.0


def test_match_preset_rule_branch_lookup():
    """分支预设（023-2）：按分支名精确取，停用/未配置分支 → None。"""
    presets = {"圆槽": _ld(11.0), "剖面孔": _ld(5.0, enabled=False)}
    assert match_preset_rule(presets, "圆槽").params.depth == 11.0
    assert match_preset_rule(presets, "剖面孔") is None      # 停用分支跳过
    assert match_preset_rule(presets, "矩形沉槽") is None    # 未配置分支 → 兜底


def test_load_old_rules_json_compat(tmp_path):
    """旧 rules.json（无 enabled/preset_rules）→ 全按启用处理 + 预设自动播种。"""
    old = {"standard_holes": [{"diameter": 11.0, "kind": "THROUGH_HOLE",
                               "params": {"depth": 20.0, "n_passes": 2}}],
           "layer_defaults": {"孔 深22": {"params": {"depth": 22.0,
                                                     "strategy": "contour"}}}}
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    r = Rules.load(p)
    assert r.standard_holes[0].enabled is True
    assert r.layer_defaults["孔 深22"].enabled is True
    assert r.layer_defaults["孔 深22"].params.depth == 22.0
    # 播种：7 条分支种子按 R 序，且与 _preset_seed_defaults 同源
    assert list(r.preset_rules) == list(_preset_seed_defaults())
    assert r.preset_rules["圆槽"].params.depth == 0.0
    assert r.preset_rules["圆槽"].params.strategy == "spiral"
    assert list(r.preset_rules)[:5] == ["圆槽", "矩形沉槽", "凹槽", "开放链", "外框"]


def test_load_normalizes_and_drops_bad_entries(tmp_path):
    """enabled 非 bool → True；preset 坏条目（无名/非对象）剔除。"""
    data = {"standard_holes": [{"diameter": 11.0, "kind": "THROUGH_HOLE",
                                "enabled": "yes", "params": {"depth": 20.0}}],
            "layer_defaults": {},
            "preset_rules": [{"name": "", "params": {}},          # 空名剔除
                             {"name": "凹槽", "enabled": 1,        # 非 bool → True
                              "params": {"depth": 3.0}},
                             "junk"]}                              # 非对象剔除
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    r = Rules.load(p)
    assert r.standard_holes[0].enabled is True
    assert list(r.preset_rules) == ["凹槽"]
    assert r.preset_rules["凹槽"].enabled is True
    assert r.preset_rules["凹槽"].params.depth == 3.0


def test_load_preset_order_preserved(tmp_path):
    """preset_rules 加载保序（分支预设顺序仅展示用，不影响匹配）。"""
    data = {"standard_holes": [], "layer_defaults": {},
            "preset_rules": [
                {"name": "圆槽", "params": {"depth": 7.0}},
                {"name": "开放链", "params": {"depth": 9.0}}]}
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    r = Rules.load(p)
    assert list(r.preset_rules) == ["圆槽", "开放链"]
    assert match_preset_rule(r.preset_rules, "圆槽").params.depth == 7.0


def test_current_repo_rules_json_valid():
    """仓库实际 rules.json：可加载、enabled 齐全、轮廓外 长名在前、种子 7 分支。"""
    p = ROOT / "config" / "rules.json"
    r = Rules.load(p)
    assert all(h.enabled for h in r.standard_holes)
    keys = list(r.layer_defaults)
    assert "轮廓外" in keys and "轮廓外 深22" in keys
    # 顺序由用户在图层 Tab 拖动决定（023 复盘：用户业务数据不进顺序断言）；
    # 长名优先于短名的顺序语义由 test_match_layer_rule_containment_order 在合成数据上验证
    assert r.layer_defaults["孔 深22"].params.depth == 22.0
    assert list(r.preset_rules) == list(_preset_seed_defaults())   # R1-R8 序
    assert list(r.preset_rules)[:5] == ["圆槽", "矩形沉槽", "凹槽", "开放链", "外框"]
