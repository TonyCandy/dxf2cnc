# -*- coding: utf-8 -*-
"""左侧三视图（分组/列表/图层）+ 右侧参数面板。"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from model import (Feature, Contour, FeatureParams, ToolLibrary,
                   RuleParams,
                   THROUGH_HOLE, COUNTERBORE, DRILL, CIRCULAR_POCKET,
                   RECT_POCKET, POCKET, ON_VECTOR, OUTLINE, UNKNOWN,
                   SPIRAL, DIRECT_PLUNGE, OFFSET_POCKET, PARALLEL_POCKET,
                   CONTOUR, VECTOR_CUT)

STRATEGIES = [("螺旋下刀", SPIRAL), ("直下刀", DIRECT_PLUNGE),
              ("偏置清槽", OFFSET_POCKET), ("平行清槽", PARALLEL_POCKET),
              ("轮廓", CONTOUR), ("沿矢量加工", VECTOR_CUT)]

KIND_ORDER = {"": 99}


class LeftViews(ttk.Notebook):
    """三标签：分组 / 列表（左板件栏+右特征表）/ 图层。"""

    def __init__(self, master):
        super().__init__(master, width=370)
        # 分组树
        self.tree_group = ttk.Treeview(self, show="tree")
        self.add(self.tree_group, text=" 分组 ")
        # 列表 = 左侧板件栏 + 右侧特征表格（原"板件"独立标签页移入此处）
        frm = ttk.Frame(self)
        self.tree_board = ttk.Treeview(frm, show="tree", selectmode="browse")
        self.tree_board.column("#0", width=78)
        self.tree_board.pack(side=tk.LEFT, fill=tk.Y)
        right = ttk.Frame(frm)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        cols = ("kind", "layer", "center", "enabled", "tool", "depth", "order")
        self.tree_list = ttk.Treeview(right, columns=cols, show="headings")
        headings = {"kind": "类型", "layer": "图层", "center": "中心",
                    "enabled": "启用",
                    "tool": "刀", "depth": "深", "order": "序"}
        widths = {"kind": 60, "layer": 60, "center": 70, "enabled": 20,
                  "tool": 20, "depth": 30, "order": 26}
        for k in cols:
            self.tree_list.heading(k, text=headings[k])
            self.tree_list.column(k, width=widths[k], anchor=tk.W)
        self.tree_list.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        xs = ttk.Scrollbar(right, orient=tk.HORIZONTAL, command=self.tree_list.xview)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        self.tree_list.configure(xscrollcommand=xs.set)
        self.add(frm, text=" 列表 ")
        # 图层
        self.tree_layer = ttk.Treeview(self, show="tree")
        self.add(self.tree_layer, text=" 图层 ")

        # 序号调整：双击"序"列键入目标位置；右键菜单上移/下移/置首/置尾
        self.on_reorder = None      # 回调 (fid, action, value)
        self.on_regroup = None      # 回调 (fid, new_group_key)：转移到其他分组
        self.on_reverse = None      # 回调 (fid)：开放链矢量反向
        self.on_board = None        # 回调 (board_index)：点列表页左侧板件切换活动板
        self._tip = None            # 板件悬浮 tooltip
        self._tip_after = None
        self.tree_board.bind("<ButtonRelease-1>", self._on_board_click)
        self.tree_board.bind("<Motion>", self._on_board_hover)
        self.tree_board.bind("<Leave>", self._cancel_tip)
        self.tree_list.bind("<Double-1>", self._on_dclick_order)
        self.tree_list.bind("<Button-3>", self._on_rclick_order)
        self.tree_group.bind("<Button-3>", self._on_rclick_group)

        # 多选拖动排序（023）：Ctrl/Shift 跳选多行后按住其中一行拖到目标行，
        # 松开 → 整块移动到目标行前/后（按释放点在目标行上半/下半决定）
        # 注：ttk.Treeview 默认 selectmode 已是 extended，此处显式声明防误改
        self.tree_list.configure(selectmode="extended")
        self.on_reorder_block = None     # 回调 (fids列表, 目标fid, before: bool)
        self._drag = None                # {"row": 按下行, "active": 是否已拖动}
        self.tree_list.bind("<Button-1>", self._on_drag_press, add="+")
        self.tree_list.bind("<B1-Motion>", self._on_drag_motion, add="+")
        self.tree_list.bind("<ButtonRelease-1>", self._on_drag_release, add="+")

    def _on_drag_press(self, ev):
        row = self.tree_list.identify_row(ev.y)
        if row:
            # 捕获按下瞬间的选块：本绑定先于 Treeview 类绑定执行，此刻
            # 多选尚未被塌缩（类绑定在 press 后会把选块清成按下的单行——
            # 023 复盘实测坑，release 时再取 selection 就只剩一行了）
            self._drag = {"row": row, "active": False,
                          "sel": set(self.tree_list.selection())}
        else:
            self._drag = None

    def _on_drag_motion(self, ev):
        if not self._drag or not self._drag["row"]:
            return
        row = self.tree_list.identify_row(ev.y)
        if row and row != self._drag["row"]:
            self._drag["active"] = True
            self.tree_list.configure(cursor="hand2")
        elif not row:
            self._drag["active"] = False
            self.tree_list.configure(cursor="")

    def _on_drag_release(self, ev):
        drag, tr = self._drag, self.tree_list
        try:
            tr.configure(cursor="")
        except Exception:
            pass
        if not drag or not drag["active"] or not self.on_reorder_block:
            self._drag = None
            return
        press_row = drag["row"]
        self._drag = None
        target = tr.identify_row(ev.y)
        if not target or target == press_row:
            return                       # 拖回原行/空白 → 不动
        # 块 = 按下瞬间捕获的选块（native press 已把多选塌缩，不能取当前 selection）
        sel = drag["sel"] if press_row in drag["sel"] else {press_row}
        box = tr.bbox(target)
        before = bool(box) and ev.y < box[1] + box[3] / 2   # 上半=插前面
        fids = [r for r in tr.get_children("") if r in sel]  # 块内保持现有顺序
        self.on_reorder_block(fids, target, before)
        self.tree_list.selection_set([r for r in fids if tr.exists(r)])  # 移动后保持选块

    def _on_dclick_order(self, ev):
        tr = self.tree_list
        if tr.identify_column(ev.x) != "#7":   # 第 7 列 = 序（023：图层列插入后右移一位）
            return
        fid = tr.identify_row(ev.y)
        if not fid or not self.on_reorder:
            return
        cur = tr.set(fid, "order") or "?"
        from tkinter import simpledialog
        n = simpledialog.askinteger(
            "调整序号", f"移动到第几号？（当前 {cur}）\n其余特征自动顺延",
            parent=self, minvalue=1, maxvalue=99999)
        if n:
            self.on_reorder(fid, "set", n)

    def _on_rclick_order(self, ev):
        tr = self.tree_list
        fid = tr.identify_row(ev.y)
        if not fid:
            return
        tr.selection_set(fid)
        tr.focus(fid)
        m = tk.Menu(self, tearoff=0)
        if self.on_reorder:
            for label, act in (("上移", "up"), ("下移", "down"),
                               ("置首", "first"), ("置尾", "last")):
                m.add_command(label=label,
                              command=lambda a=act: self.on_reorder(fid, a, None))
        try:
            m.tk_popup(ev.x_root, ev.y_root)
        finally:
            m.grab_release()

    def _on_rclick_group(self, ev):
        """分组选项卡：子项右键 → 转移到其他分组。"""
        if not self.on_regroup:
            return
        fid = self.tree_group.identify_row(ev.y)
        fids = {f.id for f in getattr(self, "_features", [])}
        if not fid or fid not in fids:
            return
        self.tree_group.selection_set(fid)
        f = next(f for f in self._features if f.id == fid)
        cur = f.group_key or f.kind
        m = tk.Menu(self, tearoff=0)
        # 开放链：矢量反向（画布箭头立即变向）
        closed = getattr(self, "_closed_of", {}).get(f.contour_id)
        if self.on_reverse and closed is False:
            m.add_command(label="矢量反向", command=lambda: self.on_reverse(fid))
            m.add_separator()
        sub = tk.Menu(m, tearoff=0)
        for g in getattr(self, "_group_names", []):
            if g and g != cur:
                sub.add_command(label=g, command=lambda gg=g: self.on_regroup(fid, gg))
        if sub.index("end") is None:
            return
        m.add_cascade(label="转移到分组", menu=sub)
        try:
            m.tk_popup(ev.x_root, ev.y_root)
        finally:
            m.grab_release()

    def _on_board_click(self, ev):
        row = self.tree_board.identify_row(ev.y)
        if row and self.on_board:
            self.on_board(int(row))

    # ------------------------------------------------------ 板件悬浮提示
    def _on_board_hover(self, ev):
        """板件栏悬浮 600ms 后显示完整文件名 tooltip（文件名过长时可见全名）。"""
        row = self.tree_board.identify_row(ev.y)
        if not row:
            self._cancel_tip()
            return
        if row == getattr(self, "_tip_row", None):
            return                       # 同一行：等待中或已显示
        self._cancel_tip()
        self._tip_row = row
        self._tip_after = self.after(600, lambda: self._show_tip(row))

    def _show_tip(self, row):
        if not self.tree_board.exists(row):
            self._cancel_tip()
            return
        self._tip = tw = tk.Toplevel(self)
        tw.wm_overrideredirect(True)     # 无边框小黄框
        tw.wm_geometry(f"+{self.winfo_pointerx() + 12}"
                       f"+{self.winfo_pointery() + 18}")
        ttk.Label(tw, text=self.tree_board.item(row, "text"),
                  background="#ffffe0", relief=tk.SOLID, borderwidth=1,
                  padding=(4, 2)).pack()

    def _cancel_tip(self, _e=None):
        self._tip_row = None
        if getattr(self, "_tip_after", None):
            self.after_cancel(self._tip_after)
            self._tip_after = None
        tip = getattr(self, "_tip", None)
        if tip is not None:
            tip.destroy()
            self._tip = None

    def fill_boards(self, names: list[str], active: int):
        tb = self.tree_board
        tb.delete(*tb.get_children(""))
        for i, n in enumerate(names):
            tb.insert("", "end", iid=str(i), text=n)
        if 0 <= active < len(names):
            tb.selection_set(str(active))

    # ---------------------------------------------------------- 填充
    def fill_features(self, features: list[Feature], contours: list[Contour],
                      all_features: list[Feature] | None = None,
                      board_of: dict[str, str] | None = None):
        """列表 = 当前活动板；分组 = 跨板聚合（批量作业时子项带 -板名）。"""
        by_id = {c.id: c for c in contours}
        grp_src = all_features if all_features is not None else features
        self._features = grp_src      # 跨板集合（分组右键/转移分组用）
        self._group_names = sorted({f.group_key or f.kind for f in grp_src})
        # 分组（跨板：同几何签名聚一组，子项标注所属板）
        tg = self.tree_group
        tg.delete(*tg.get_children(""))
        groups: dict[str, list[Feature]] = {}
        for f in grp_src:
            groups.setdefault(f.group_key or f.kind, []).append(f)
        for gname in sorted(groups):
            gfs = groups[gname]
            parent = tg.insert("", "end", text=f"{gname} ({len(gfs)})",
                               open=False, values=())
            for f in gfs:
                label = self._row_label(f, by_id)
                # 023：本次导入了多块板 → 所有组（含单板组）都加后缀；
                # 单文件导入（len(board_of)==1）不加——没有歧义，后缀反而啰嗦
                if board_of and len(board_of) > 1:
                    label = f"{label}-{board_of.get(f.id, '')}"
                tg.insert(parent, "end", iid=f.id, text=label,
                          values=(f.id,), tags=(f.id,))
        # 列表（右侧特征表；图层列=参数来源线索（023），启用列 √/空）
        tl = self.tree_list
        tl.delete(*tl.get_children(""))
        for f in sorted(features, key=lambda x: x.order or 999):
            c = by_id.get(f.contour_id)
            ctr = f"({c.centroid[0]:.0f},{c.centroid[1]:.0f})" if c else ""
            layer = c.layer if c else ""
            tl.insert("", "end", iid=f.id,
                      values=(f.kind_cn(), layer, ctr,
                              "√" if f.params.enabled else "",
                              f.params.tool_id,
                              f"{f.params.depth:g}" if f.params.depth else "!",
                              f.order or ""),
                      tags=(f.id,))

    def fill_layers(self, layer_roles: dict[str, str], counts: dict[str, int]):
        tl = self.tree_layer
        tl.delete(*tl.get_children(""))
        role_cn = {"drill": "钻孔", "tool": "刀号", "section": "剖面",
                   "ignore": "忽略", "geom": "几何", "zero": "图层0",
                   "island": "避让岛"}
        for name in sorted(layer_roles):
            r = layer_roles[name]
            mark = " [忽略]" if r == "ignore" else ""
            tl.insert("", "end",
                      text=f"{name} ({counts.get(name, 0)}) → {role_cn.get(r, r)}{mark}")

    @staticmethod
    def _row_label(f: Feature, by_id) -> str:
        return f.label or f.id

    # ---------------------------------------------------------- 同步
    def selected_feature_ids(self) -> set[str]:
        """当前活动页对应树的选择集合。

        017 修复：不再取分组树+列表树两棵树 selection 的并集——ttk 的
        selection 跨页持久，在分组页点过的组切到列表页后仍残留，导致
        "列表单选一个序 → 应用到选中"把残留组一起覆盖（用户实测
        加工错误.baoyuan：17 个特征策略被串改）。按活动页取树：
        分组页=分组树（父节点展开为子项）、列表页=列表树、图层页=空。
        画布点选经 show_selection 两树同步设置，不受影响。
        """
        try:
            cur = self.index(self.select())
        except Exception:   # noqa: BLE001 —— 无活动页兜底为空
            return set()
        if cur == 0:
            trees = (self.tree_group,)
        elif cur == 1:
            trees = (self.tree_list,)
        else:
            return set()    # 图层页：无特征选择
        out = set()
        for tree in trees:
            for iid in tree.selection():
                if tree.get_children(iid):
                    # 分组父节点：选全部子节点
                    for child in tree.get_children(iid):
                        out.add(child)
                else:
                    out.add(iid)   # 特征行（id 带板名前缀也正确）
        return out

    def show_selection(self, fids: set[str]):
        for tree in (self.tree_group, self.tree_list):
            tree.selection_set([i for i in fids if tree.exists(i)])
            # 展开分组父节点
            for parent in self.tree_group.get_children(""):
                for child in self.tree_group.get_children(parent):
                    if child in fids:
                        self.tree_group.item(parent, open=True)
                        break


class ParamsPanel(ttk.Frame):
    """右侧参数面板：当前选中（多选时批量写）。"""

    def __init__(self, master, lib: ToolLibrary):
        super().__init__(master, padding=8)
        self.lib = lib
        self.features: list[Feature] = []

        ttk.Label(self, text="参数（选中特征）", font=("Segoe UI", 10, "bold")
                  ).grid(row=0, column=0, columnspan=2, sticky=tk.W, pady=(0, 6))

        def row(r, label):
            lab = ttk.Label(self, text=label)
            lab.grid(row=r, column=0, sticky=tk.W, pady=2)
            w = ttk.Frame(self)
            w.grid(row=r, column=1, sticky=tk.EW, pady=2)
            w._label = lab
            return w

        # 刀具
        w = row(1, "刀具")
        self.var_tool = tk.StringVar()
        self.cb_tool = ttk.Combobox(w, textvariable=self.var_tool, state="readonly",
                                    values=list(self.lib.tools.keys()), width=8)
        self.cb_tool.pack(side=tk.LEFT)
        # 深度
        w = row(2, "总深度 mm")
        self.ent_depth = ttk.Entry(w, width=10)
        self.ent_depth.pack(side=tk.LEFT)
        # 分刀
        w = row(3, "分刀")
        self.var_pass_mode = tk.StringVar(value="passes")
        rb1 = ttk.Radiobutton(w, text="次数", variable=self.var_pass_mode,
                              value="passes")
        self.ent_passes = ttk.Entry(w, width=4)
        rb2 = ttk.Radiobutton(w, text="步距", variable=self.var_pass_mode,
                              value="step")
        self.ent_stepdown = ttk.Entry(w, width=6)
        rb1.pack(side=tk.LEFT)
        self.ent_passes.pack(side=tk.LEFT, padx=(2, 6))
        rb2.pack(side=tk.LEFT)
        self.ent_stepdown.pack(side=tk.LEFT, padx=2)
        # 铣削方向（通用：顺铣/逆铣；消费点：孔螺旋、偏置清槽、轮廓）
        w = row(4, "铣削方向")
        self.var_climb = tk.BooleanVar(value=True)
        ttk.Radiobutton(w, text="顺铣", variable=self.var_climb,
                        value=True).pack(side=tk.LEFT)
        ttk.Radiobutton(w, text="逆铣", variable=self.var_climb,
                        value=False).pack(side=tk.LEFT, padx=(6, 0))
        # 策略
        w = row(5, "策略")
        self.var_strategy = tk.StringVar()
        self.cb_strategy = ttk.Combobox(w, textvariable=self.var_strategy,
                                        state="readonly",
                                        values=[s[0] for s in STRATEGIES], width=10)
        self.cb_strategy.pack(side=tk.LEFT)
        self.cb_strategy.bind("<<ComboboxSelected>>",
                              lambda _e: self._update_strategy_rows())
        # 行距（偏置/平行清槽时显示）
        w = row(6, "行距")
        self._row_step = w
        self.var_step_mode = tk.StringVar(value="90%")
        cb3 = ttk.Combobox(w, textvariable=self.var_step_mode, state="readonly",
                           values=["50%", "60%", "70%", "80%", "90%", "自定义"],
                           width=6)
        cb3.pack(side=tk.LEFT)
        cb3.bind("<<ComboboxSelected>>", lambda _e: self._update_strategy_rows())
        self.ent_step_mm = ttk.Entry(w, width=6)
        self.ent_step_mm.pack(side=tk.LEFT, padx=(4, 0))
        ttk.Label(w, text="mm").pack(side=tk.LEFT)
        self._lbl_step_mm = w.winfo_children()[-1]
        # 平行方向（平行清槽时显示）
        w = row(7, "平行方向")
        self._row_axis = w
        self.var_axis = tk.StringVar(value="X")
        ttk.Combobox(w, textvariable=self.var_axis, state="readonly",
                     values=["X", "Y"], width=4).pack(side=tk.LEFT)
        # 起刀方向（偏置清槽时显示：外→内 / 内→外）
        w = row(8, "起刀方向")
        self._row_pdir = w
        self.var_pdir = tk.StringVar(value="从外到内")
        ttk.Combobox(w, textvariable=self.var_pdir, state="readonly",
                     values=["从外到内", "从内到外"], width=8).pack(side=tk.LEFT)
        # 刀位（沿矢量：矢量左/右/居中；轮廓：自动/轮廓内侧/轮廓外侧）
        w = row(9, "刀位")
        self._row_side = w
        self.var_side = tk.StringVar(value="居中")
        self.cb_side = ttk.Combobox(w, textvariable=self.var_side,
                                    state="readonly",
                                    values=["矢量左侧", "矢量右侧", "居中"],
                                    width=8)
        self.cb_side.pack(side=tk.LEFT)
        # 启用
        w = row(10, "启用")
        self.var_enabled = tk.BooleanVar(value=True)
        ttk.Checkbutton(w, text="生成刀路", variable=self.var_enabled).pack(side=tk.LEFT)
        # 信息
        self.info = tk.StringVar(value="未选中")
        ttk.Label(self, textvariable=self.info, foreground="#447",
                  wraplength=220, justify=tk.LEFT).grid(
            row=11, column=0, columnspan=2, sticky=tk.W, pady=(10, 2))
        # 警告
        self.warn = tk.StringVar()
        ttk.Label(self, textvariable=self.warn, foreground="#b33",
                  wraplength=220, justify=tk.LEFT).grid(
            row=12, column=0, columnspan=2, sticky=tk.W)
        # 按钮
        bar = ttk.Frame(self)
        bar.grid(row=13, column=0, columnspan=2, sticky=tk.EW, pady=(10, 0))
        self.btn_apply = ttk.Button(bar, text="应用到选中", command=self._apply)
        self.btn_apply_group = ttk.Button(bar, text="应用到全组",
                                          command=self._apply_group)
        self.btn_apply.pack(side=tk.LEFT, padx=(0, 4))
        self.btn_apply_group.pack(side=tk.LEFT)
        self.columnconfigure(1, weight=1)

        self.on_change = None          # 回调：参数变化后刷新
        self._closed_of: dict[str, bool] = {}   # contour_id → 是否闭合（App 注入，跨板）
        self._update_strategy_rows()

    # ---------------------------------------------------------- 行距/方向显隐
    def _update_strategy_rows(self):
        code = dict(STRATEGIES).get(self.var_strategy.get(), SPIRAL)
        pocket = code in (OFFSET_POCKET, PARALLEL_POCKET)
        if pocket:
            self._row_step.grid(); self._row_step._label.grid()
            if code == PARALLEL_POCKET:
                self._row_axis.grid(); self._row_axis._label.grid()
            else:
                self._row_axis.grid_remove(); self._row_axis._label.grid_remove()
            if code == OFFSET_POCKET:
                self._row_pdir.grid(); self._row_pdir._label.grid()
            else:
                self._row_pdir.grid_remove(); self._row_pdir._label.grid_remove()
        else:
            self._row_step.grid_remove(); self._row_step._label.grid_remove()
            self._row_axis.grid_remove(); self._row_axis._label.grid_remove()
            self._row_pdir.grid_remove(); self._row_pdir._label.grid_remove()
        # 刀位行：沿矢量=矢量左/右/居中；轮廓=自动/轮廓内/轮廓外；其余隐藏
        if code == VECTOR_CUT:
            side_opts = ["矢量左侧", "矢量右侧", "居中"]
            self._row_side.grid(); self._row_side._label.grid()
        elif code == CONTOUR:
            side_opts = ["自动", "轮廓内侧", "轮廓外侧"]
            self._row_side.grid(); self._row_side._label.grid()
        else:
            side_opts = None
            self._row_side.grid_remove(); self._row_side._label.grid_remove()
        if side_opts is not None:
            self.cb_side.configure(values=side_opts)
            if self.var_side.get() not in side_opts:
                self.var_side.set("居中" if code == VECTOR_CUT else "自动")
        custom = self.var_step_mode.get() == "自定义"
        self.ent_step_mm.configure(state=tk.NORMAL if custom else tk.DISABLED)
        self._lbl_step_mm.configure(
            foreground="#000" if custom else "#aaa")

    # ---------------------------------------------------------- 显示
    def show(self, features: list[Feature]):
        self.features = features
        if not features:
            self.info.set("未选中")
            self.warn.set("")
            self.cb_strategy.configure(values=[s[0] for s in STRATEGIES])
            return
        f = features[0]
        p = f.params
        # 沿矢量加工仅对开放链特征开放
        open_chain = any(self._closed_of.get(fs.contour_id) is False
                         for fs in features)
        self.cb_strategy.configure(values=[
            s[0] for s in STRATEGIES if open_chain or s[1] != VECTOR_CUT])
        self.var_tool.set(p.tool_id)
        self.var_climb.set(p.climb)   # 铣削方向回填
        self.ent_depth.delete(0, tk.END)
        self.ent_depth.insert(0, f"{p.depth:g}" if p.depth else "")
        if p.n_passes:
            self.var_pass_mode.set("passes")
            self.ent_passes.delete(0, tk.END)
            self.ent_passes.insert(0, str(p.n_passes))
        else:
            self.var_pass_mode.set("step")
            self.ent_stepdown.delete(0, tk.END)
            self.ent_stepdown.insert(0, f"{p.stepdown:g}" if p.stepdown else "")
        for cn, code in STRATEGIES:
            if code == p.strategy:
                self.var_strategy.set(cn)
                break
        else:
            self.var_strategy.set(STRATEGIES[0][0])
        # 行距 / 平行方向回填
        if p.stepover_mm:
            self.var_step_mode.set("自定义")
            self.ent_step_mm.delete(0, tk.END)
            self.ent_step_mm.insert(0, f"{p.stepover_mm:g}")
        else:
            pct = round(p.stepover_factor * 100)
            if pct in (50, 60, 70, 80, 90):
                self.var_step_mode.set(f"{pct}%")
            else:   # 非标准系数：折算为等效 mm 回填
                t = self.lib.tools.get(p.tool_id)
                mm = p.stepover_factor * t.diameter if t else 0.0
                self.var_step_mode.set("自定义")
                self.ent_step_mm.delete(0, tk.END)
                self.ent_step_mm.insert(0, f"{mm:g}" if mm else "")
        self.var_axis.set(p.parallel_axis or "X")
        self.var_pdir.set("从内到外" if p.pocket_direction == "inside_out"
                          else "从外到内")
        # 刀位回填：轮廓用 contour_side，其余（含沿矢量）用 vector_side
        if p.strategy == CONTOUR:
            self.var_side.set({"inside": "轮廓内侧", "outside": "轮廓外侧"}.get(
                p.contour_side, "自动"))
        else:
            self.var_side.set({"left": "矢量左侧", "right": "矢量右侧"}.get(
                p.vector_side, "居中"))
        self._update_strategy_rows()
        self.var_enabled.set(p.enabled)
        multi = f"（{len(features)} 项，批量为首项参数）" if len(features) > 1 else ""
        self.info.set(f"{f.kind_cn()} {f.label} {multi}")
        self.warn.set("\n".join(f.warnings[:3]))

    # ---------------------------------------------------------- 应用
    def refresh_tools(self):
        """刀具库变化后刷新下拉（保留当前选择，失效则回 T1）。"""
        cur = self.var_tool.get()
        self.cb_tool.configure(values=list(self.lib.tools.keys()))
        self.var_tool.set(cur if cur in self.lib.tools else
                          (next(iter(self.lib.tools), "T1")))

    def _collect(self) -> FeatureParams | None:
        try:
            depth = float(self.ent_depth.get() or 0)
        except ValueError:
            self.warn.set("深度不是数字")
            return None
        n_passes = None
        stepdown = 0.0
        if self.var_pass_mode.get() == "passes":
            try:
                n_passes = int(self.ent_passes.get() or 1)
            except ValueError:
                n_passes = 1
        else:
            try:
                stepdown = float(self.ent_stepdown.get() or 0)
            except ValueError:
                stepdown = 0.0
        strategy = dict(STRATEGIES).get(self.var_strategy.get(), SPIRAL)
        sm = self.var_step_mode.get()
        if sm == "自定义":
            try:
                v = float(self.ent_step_mm.get() or 0)
                step_mm = v if v > 0 else None
            except ValueError:
                step_mm = None
            step_factor = 0.9
        else:
            step_mm = None
            step_factor = int(sm[:-1]) / 100.0
        # 刀位：轮廓 contour_side / 沿矢量 vector_side 互斥收集，
        # 其余策略收默认值防脏值
        if strategy == CONTOUR:
            contour_side = {"轮廓内侧": "inside", "轮廓外侧": "outside"}.get(
                self.var_side.get(), "auto")
            vector_side = "center"
        elif strategy == VECTOR_CUT:
            contour_side = "auto"
            vector_side = {"矢量左侧": "left", "矢量右侧": "right"}.get(
                self.var_side.get(), "center")
        else:
            contour_side = "auto"
            vector_side = "center"
        return FeatureParams(tool_id=self.var_tool.get(), depth=depth,
                             n_passes=n_passes, stepdown=stepdown,
                             strategy=strategy, enabled=self.var_enabled.get(),
                             climb=self.var_climb.get(),
                             stepover_factor=step_factor, stepover_mm=step_mm,
                             parallel_axis=self.var_axis.get(),
                             pocket_direction=("inside_out"
                                               if self.var_pdir.get() == "从内到外"
                                               else "outside_in"),
                             vector_side=vector_side,
                             contour_side=contour_side)

    def _write_params(self, targets: list[Feature], p: FeatureParams):
        """统一参数应用入口：把表单参数写到目标特征列表。

        11 个规则级工艺字段经 RuleParams.onto 一次写入（全项目唯一逐字段
        赋值点，杜绝 018 式漏抄）；enabled/vector_side 是 UI-only 字段
        （不进规则集），在此单独写。
        """
        rp = RuleParams(tool=p.tool_id, depth=p.depth, n_passes=p.n_passes,
                        stepdown=p.stepdown, strategy=p.strategy,
                        climb=p.climb, contour_side=p.contour_side,
                        stepover_factor=p.stepover_factor,
                        stepover_mm=p.stepover_mm,
                        parallel_axis=p.parallel_axis,
                        pocket_direction=p.pocket_direction)
        for f in targets:
            rp.onto(f.params)
            f.params.enabled = p.enabled            # UI-only
            f.params.vector_side = p.vector_side    # UI-only

    def _apply(self):
        """应用到选中：把表单参数写到当前选中特征（多选=批量）。"""
        p = self._collect()
        if p is None or not self.features:
            return
        self._write_params(self.features, p)
        if self.on_change:
            self.on_change()

    def _apply_group(self):
        """应用到全组：同 group_key 的全部特征（跨板）统一写参数。"""
        if not self.features:
            return
        groups = {f.group_key for f in self.features}
        p = self._collect()
        if p is None:
            return
        # 找同组全部
        all_fs = getattr(self, "_all_features", [])
        self._write_params([f for f in all_fs if f.group_key in groups], p)
        if self.on_change:
            self.on_change()
