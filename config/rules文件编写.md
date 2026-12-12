# rules.json 编写指南

## 一、rules.json 是什么

它是**识别规则表**，软件启动时读一次（[cnc_gui.py](file:///e:/AI/AI编程/AI编程-dxf2cnc刀路trae/cnc_gui.py)），**改完必须重启才生效**。里面只有两张表，作用对象完全不同：

**`standard_holes`——标准孔径表，只对“圆”生效**（识别规则 R1–R4）

| 字段 | 含义 | 注意 |
|---|---|---|
| `diameter` | 标称直径 | 匹配容差 0.15mm（取最接近的一条；新孔径要和现有孔径相差 >0.15，否则会撞） |
| `kind` | `THROUGH_HOLE` 通孔 / `COUNTERBORE` 沉孔 / `DRILL` 钻孔 | 大写枚举，决定识别类型 |
| `tool` / `depth` | 刀号 / 总深 | 深度 >0 才会出刀路 |
| `n_passes` / `stepdown` | 分几层 / 每层切深 | **二选一**：`n_passes: 2` = 2 层均分；`stepdown: 5.0` = 每层 5mm 切到底；都为 0/null = 一层切完 |
| `strategy` | 刀路策略 | 小写：`spiral` / `direct` / `offset_pocket` / `parallel_pocket` / `contour` / `vector_cut`（直下刀是 `direct`，不是 `direct_plunge`） |
| `climb` | 铣削方向 | `true` 顺铣（默认）/ `false` 逆铣；消费点：孔螺旋下刀旋向、偏置清槽墙/岛环定向、轮廓闭合偏置环定向（平行清槽/直下刀/沿矢量不读） |
| `contour_side` | 轮廓刀位（仅 `contour` 策略有意义） | `auto` 自动（外框外切/内部图形内切，默认）/ `inside` 内侧 / `outside` 外侧 |
| `stepover_factor` / `stepover_mm` | 行距系数（×刀径）/ 绝对行距 mm | 清槽类策略用；`stepover_mm` 非 null 时优先于系数 |
| `parallel_axis` | 平行清槽走刀方向 | `X` / `Y` |
| `pocket_direction` | 偏置清槽起刀方向 | `outside_in` 外→内 / `inside_out` 内→外 |

另外图层名带 φ数字（如 `φ11`）会强制直径并重新匹配这张表。

**`layer_defaults`——图层默认参数，只对“矩形沉槽”等闭环槽生效**

- 键名两种写法：`"T01"`（图层名叫 T01，自动按刀号层匹配）或图层原名（如 `"粗实线层"`）。查找顺序：先按图层名里的 `T+数字` 抽出 `"T01"` 查，查不到再按图层原名查
- 值是 `params` 对象，字段与 `standard_holes` 条目的加工参数部分**完全一致**（对齐 [rules.schema.json](file:///e:/AI/AI编程/AI编程-dxf2cnc刀路trae/config/rules.schema.json) 的 `$defs.ruleParams`，共 11 个）：
  `tool` / `depth` / `n_passes` / `stepdown` / `strategy` / `climb`（true|false）/ `contour_side`（auto|inside|outside）/ `stepover_factor` / `stepover_mm` / `parallel_axis`（X|Y）/ `pocket_direction`（outside_in|inside_out）
  —— 这是 GUI 规则集窗体落盘后的扩展，早期版本只有 `depth`/`n_passes`/`strategy`/`tool` 四个字段，现以 schema 为准
- **按图层匹配、不按尺寸**：同图层所有矩形共享一套参数，规则只认图层、不认尺寸和圆角（圆角 R 值只是几何检测结果，不参与匹配）

## 二、写规则要注意什么

1. **字段是白名单，多写不会崩但会告警**：运行时由 `recognize._normalize_rules_data` 做归一容错——未知字段忽略、坏值回默认、脏结构降级，**不会启动崩溃**；问题清单会显示在 GUI 状态栏“配置告警”里。`$schema` 顶层键（编辑器关联用）即被安全忽略。改完仍建议先跑文末自检
2. 枚举值大小写敏感，`strategy` 里直下刀是 `"direct"`；`kind` 必须大写
3. 忽略层优先：图层名含 `dim/center/虚线/细实线/标注` 或在忽略列表里的，根本不进识别，规则写了也白写
4. 圆只能走 `standard_holes`（按直径），矩形只能走 `layer_defaults`（按图层）——没有第三张表

## 三、台阶槽怎么写（图层即工艺）

想表达“外大矩形浅、内小矩形深”这类台阶槽，**作图时分图层**：外矩形画到 `T01` 层、内矩形画到 `T02` 层，然后 `layer_defaults` 里 T01/T02 各写一条（默认模板正是这么设计的：T01 深 3、T02 深 10）。

- 同图层上的两个同尺寸矩形**无法用规则区分**（只认图层不认尺寸），写两条也会合并成一条
- 若坚持不动作图习惯、要“按尺寸写矩形规则”（如 70.5×111.5 → 深 3），软件目前没有这张表，需要加代码实现

## 四、三层分工

| 层 | 文件 | 职责 |
|---|---|---|
| 字段形状契约 | [rules.schema.json](file:///e:/AI/AI编程/AI编程-dxf2cnc刀路trae/config/rules.schema.json) | 编辑器补全/悬停（rules.json 顶部 `$schema` 关联），人读字段字典 |
| 语义与坑位 | rules文件编写.md（本文件） | 匹配逻辑、枚举值、容差、作图约定 |
| 运行时容错 | `recognize._normalize_rules_data` | 脏数据降级不崩溃，problems 清单反馈到 GUI 状态栏 |

## 五、改完自检

```powershell
python -c "import json,sys; sys.path.insert(0,r'e:\AI\AI编程\AI编程-dxf2cnc刀路trae'); from recognize import Rules; Rules.load(r'e:\AI\AI编程\AI编程-dxf2cnc刀路trae\config\rules.json'); print('OK')"
```

输出 `OK` 即格式合法；有告警会打印问题清单，按清单修字段。
