---
name: blender-character-pipeline
description: 把任意角色图（三视图或单张）变成可动画 3D 角色的 Blender 流水线——建模、绑骨、动画三阶段，每阶段强制人工确认。不预设头身比与骨骼结构：人形、Q 版、四足、无肢体史莱姆、机械体都先量体型再生成骨架，非标体型可手写 bones 并用落点拟合修正。图生 3D 后端可插拔（任意 CLI / Python 钩子 / 已有模型）。当用户给出角色图要求"按图建模""绑骨骼""做走路跑步动画""生成带动画的角色"，或需要把参考图变成可用的 .blend/.glb 资产时使用。
---

# Blender 角色流水线（任意角色 / 任意后端）

把一张（或三张）角色图变成可动画的 3D 角色。**三阶段，每阶段结束必须停下来给用户看，确认后才继续。**

```
角色图 ──▶ ① 建模 ──▶ ⛔ 确认 ──▶ ② 骨架+蒙皮 ──▶ ⛔ 确认 ──▶ ③ 动画 ──▶ 交付
```

三个"随便"是本流水线的设计前提：

| 随便什么 | 怎么做到 |
|---|---|
| **角色** —— 人形、Q 版、四足、无肢体、机械、怪物 | 先量体型再生成骨架，见 `scripts/measure.py` |
| **图生 3D 服务** —— 任意 CLI、任意云 API、已有模型 | 后端可插拔，见 `scripts/stage1_generate.py` |
| **目录 / 机器** —— 换盘、换用户、换系统 | 交接根目录走环境变量或参数，不写死 |

## 六条铁律

1. **不假设体型。** 没有任何"标准人形"参数可以套。头身比 1:3 的 Q 版、四足动物、贴地的胖仓鼠，都靠测量决定骨架比例。
2. **不假设朝向。** 面的正前方不一定是 `-Y`。用脚（脚掌一定朝前伸）判定，不要用头（长发/耳朵/角会反向）。
3. **不假设网格是好的。** AI 生成的网格常见几千个壳体、重叠薄片、非流形边。所有算法必须对这种网格成立。
4. **不假设骨架是准的。** 模板只保证比例大致对，不保证骨在肉里。非直立体型必须手写 bones，且建完骨架必做落点校验（`fit_rig.py`）。
5. **每阶段先备份。** 另存 `*_model.blend` / `*_rig.blend` / `*_anim.blend`，不覆盖上一阶段。
6. **不靠"脚本跑通"验收。** 必须渲染出图看，并用数值指标（角度跳变、脚底高度、权重覆盖率）交叉验证。

## 环境准备

- Blender **4.2+**（5.x 有 API 变化，见阶段三）。本仓库的实测基线是 5.0.1。
- `scripts/*.py` 既可以在 Blender 内 `import`，也可以通过桥远程执行。

**方式 A：socket 桥**（Blender 里装了 MCP 插件，端口 9876）

```bash
blender.exe --python scripts/boot_blender.py     # 自动启用插件、开服务、加载工程
python scripts/blender_bridge.py scene                     # 看场景
python scripts/blender_bridge.py run path/to/script.py '{"参数":"值"}'   # 在 Blender 里执行
```

**方式 B：不装插件，直接后台跑**（适合批量/服务器）

```bash
blender -b scene.blend --python scripts/xxx.py    # 脚本里自行给 PARAMS 赋值
```

脚本里 `import` 本 skill 的模块：

```python
import sys; sys.path.insert(0, r"<skill>/scripts")
import measure, archetypes, rig_build, weights, envelope, grounding, gait, fit_rig, ctx
```

---

## 阶段一：建模

**目标**：拿到一个比例、配色、服装都对得上参考图的网格。目标不是可交付的成品模型。

**收到图就直接跑这一条**（切图 → 图生 3D → 导入 → 渲染四视图，全自动）：

```bash
# 三视图合成图（最常见），走 WorkBuddy 内置通道
BUDDY_TOKEN=tk_xxx python scripts/run_stage1.py 三视图.png --height 1.68 --name girl

# 任意图生 3D CLI（Tripo / Meshy / 混元 / 自建服务，占位符 {image} {out} {faces}）
python scripts/run_stage1.py 三视图.png --name hero --height 1.8 \
    --backend command --cmd "tripo3d image --in {image} --out {out}"

# 任意 Python 钩子（自己写十行胶水调云 API）
python scripts/run_stage1.py 三视图.png --hook my_gen.py:generate

# 只有一张正视图 / 或先不碰云端
python scripts/run_stage1.py 图.png --skip-generate        # 只切图，等你给模型
python scripts/run_stage1.py 图.png --model 已有.glb --height 1.68

# 干跑：只切图 + 校验 3D 参数，不提交
BUDDY_TOKEN=x python scripts/run_stage1.py 图.png --dry-run
```

分步执行（要单独调某一步时）：

```bash
python scripts/stage1_cut.py 三视图.png --out work/ref/      # 按空白列切 front/side/back，切掉底部标签
python scripts/stage1_generate.py work/ref/front.png --out work/model.glb --preview
python scripts/blender_bridge.py run scripts/stage1_import.py '{"glb":"work/model.glb","height":1.68}'
```

脚本已经处理掉的部分（别重复踩）：

- **切图**：按竖直空白列分三段，切不开时自动抬高列覆盖阈值；顺手切掉脚下的 "Front / Side" 标签（图生 3D 会把文字当成物体）。
- **下载**：`Range: bytes=pos-` 断点续传 + 重试，几十 MB 一次请求常断。
- **归一化**：按包围盒缩放到目标身高、水平居中、脚底贴 z=0，并把对象变换烘进顶点数据。
- **材质**：GLB 打包的 metallic/roughness 是贴图，Blender 解释后金属度接近 1 → 铬金属人。脚本会断开这两路贴图、`metallic=0`、`roughness=0.62`。
- **布光**：灯能量按 `身高²` 缩放（0.28m 用 6W，1.68m 约 216W），世界背景按 `node.type == "BACKGROUND"` 找（中文界面下节点名不是 "Background"）。
- **相机**：四视图 + 面部特写，正交视野按视图分别给（3/4 视角要放宽，否则尾巴出画）。

**⛔ 停。** 给用户看四视图，逐条列出"对上了什么"和"没做到什么"（缺件、破面、比例偏差），等确认。

详见 `references/01-modeling.md`。

## 阶段二：骨架 + 蒙皮

**目标**：任意体型都能自动生成骨架并蒙皮，且摆姿势不撕裂。

```python
m    = measure.measure(mesh_obj)                       # 量体型
arch, why = measure.guess_archetype(m)                # humanoid / biped_small / quadruped / blob
spec = archetypes.build_spec(m, arch)                 # 生成骨骼清单（世界坐标）
spec = fit_rig.fit_spec(spec, mesh_obj)               # 落点拟合：把骨推进肉里（非标体型必跑）
rig  = rig_build.build_armature(spec, name="Rig")     # 建骨架（纯 FK，零约束）
rig_build.attach_mesh(mesh_obj, rig)                  # 烘焙变换 + 挂 Armature
stats = weights.auto_weights(mesh_obj, rig, spec)      # 默认包络权重
feas = measure.feasibility(m, spec)                   # 能不能迈步（阶段三要用）
```

支持的角色类型（同一套 API，没有按体型写死的参数）：

| 类型 | 判定信号 | 默认骨架 |
|---|---|---|
| `humanoid` | 裆高 ≥ 34%H | 躯干 + 双臂 + 双腿 + 脚趾 |
| `biped_small` | 两足但裆低（含贴地胖体型） | 简化人形 + 耳朵 + 尾巴 |
| `quadruped` | 接触点 ≥3 且前后跨度 > 25%H | 水平脊柱 + 四肢 + 尾巴 |
| `blob` | 无肢体（史莱姆/幽灵/球） | 只留脊柱与头，靠形变表演 |
| **自定义** | 以上都不像（长颈、机械、多足、翼龙） | 按实测坐标**手写 bones**，模板只做参考 |

- **先用 `measure.report()` 打印全部测量值**，检查裆高、朝向、接触块是否符合肉眼判断。测错则整条链都错。
- **⛔ `build_spec` 的比例是"按身高缩放"的，对长体型的动物会严重失准**。四足（猫狗）体长≈2×身高，模板却把整条脊柱压进前半身：实测一只 0.28m 高的猫，头骨偏 13.7cm、前腿偏 10cm、后腿偏 8cm，肉眼就是"骨架和腿完全对不上"。非直立体型必须手写 bones 列表。
- **⚠️ 手写坐标同样会偏**。无论模板还是手写，建完骨架必须做落点校验（`fit_rig`），否则蒙皮长得像对的、一动就散。
- 骨架是**纯 FK、零约束**。IK 约束没有 pole target 会在某些角度突然翻膝（单帧 46°，人眼即"抽搐"），解析式两骨 IK 写成 FK 才是稳的。
- 蒙皮默认**包络权重**（`envelope.py`）：只看顶点到骨骼线段的距离，与网格拓扑无关。热权重在 AI 网格上要么全 0、要么一根骨吃掉 60%，只作为可选（`method="heat"`）。
- 摆极限姿势渲染（抬臂、抬腿、转腰、甩尾）逐张看。

### 骨架落点校验（别跳过）

肉眼看渲染图判断不了骨骼是否穿出体表，要做成数值 + 可视化两件事，`scripts/fit_rig.py` 已经实现：

```python
import fit_rig
print(fit_rig.check_spec(spec, mesh_obj))        # 数值：哪些骨在体外、离表面多远
fit_rig.xray_render(spec, mesh_obj, "work/xray") # 可视化：模型不透明 + 骨柱自发光
spec = fit_rig.fit_spec(spec, mesh_obj)          # 关节级内缩拟合
```

算法要点（踩过的坑都在里面）：

1. **内外判定**：`BVHTree.FromPolygons` + 10 个方向的射线奇偶投票（`odd >= 6` 判内）。射线 `ray_cast` 的第三个参数是**最大射程**，传 1e-5 会导致一条都打不中——必须不传。
2. **关节级内缩拟合**：不要按"骨"整体平移（链式连接会把子骨 head 强制拉回父骨 tail，优化直接原地抵消）。把每个端点当**关节**，子骨 head 与父骨 tail 共享同一个关节，每轮对体外/过近的采样点朝"表面内侧安全距离"收敛。
   - 采样点必须**包含两端 t=0 和 t=1**（`linspace(0,1,15)`），只采中间会把骨端漏掉，渲染时骨尖戳出体外。
   - 安全距离要大于调试渲染的骨柱半径（约身高 0.6%），否则视觉上仍会蹭到表面。
   - 脚掌/手掌的安全距离设 0，否则会被推离地面导致角色悬浮。
   - `root` / `ctrl_*` 不参与拟合：它们本来就可以在体外。
3. **可视化验收**：模型**不透明**、骨骼用高强度自发光材质 → 只有穿出体外的骨段才显示成亮色，一眼定位问题骨。比半透明叠图有效得多。

**⛔ 停。** 给用户看"静止 vs 姿势"对照图 + X 光图，报告权重覆盖率与越界位移，等确认。

详见 `references/02-rigging.md`。

## 阶段三：动画

**目标**：物理与解剖都成立的循环动画，且每个量都有实测依据。

**先做可行性预检**（`measure.feasibility`），它决定这一阶段的所有设计：

| 实测 | 含义 | 采取的方案 |
|---|---|---|
| `leg_extend ≈ 1.0`（>0.99） | 腿已伸直，没有弯膝余量 | 不能迈步 → 改原地踏步 `in_place_march` |
| `horiz_margin < 3mm` | 脚向前迈会够不到地面 | 同上，步幅归零 |
| `belly_clearance < 5mm` | 肚子贴地，抬髋就穿模 | 起伏交给脚，不给髋 |
| 三项都宽松 | 正常双足 | `step`：支撑相脚钉地、摆动相前摆 |

```python
signs = gait.calibrate_signs(rig, spec)   # 旋转正负号必须实测标定，别凭直觉
plan  = gait.plan_gait(feas, m["height"], "walk")
```

动画制作的六条硬规则：

1. **先记录后写帧**：构建期间 `rig.animation_data.action = None`，逐帧摆姿势记录 loc/quat，最后统一写关键帧。否则 `view_layer.update()` 会用旧关键帧把手摆的姿势冲掉。
2. **插值用 C1 连续单调三次样条**（`gspline.smooth_table`），不要用 `0.5-0.5cos(πt)` 分段缓动——后者在每个控制点导数归零，动作会一顿一顿。
3. **骨骼轴要标定**：扭转走 `rotation_euler[1]`（沿骨轴），俯仰 `[0]`，侧倾 `[2]`。写错轴会让"扭转"变成"歪着走"。
4. **摆臂用世界方向瞄准**（`grounding.aim_matrix`），不要用欧拉角——骨骼 roll 会让正负角都朝前，出现双臂挤胸、同手同脚。
5. **脚掌世界朝向单独控制**（`grounding.place_feet`）：IK 只固定踝位置，脚骨仍随小腿翻转。
6. **逐帧贴地闭环**：量变形后网格最低点，修正脚目标高度迭代直到 |z| < 1mm。

### Blender 版本差异（会直接把脚本打挂）

- **`action.fcurves` 在 4.4+ 已移除**（改成分层插槽式）。遍历 fcurve 要写：
  ```python
  for layer in act.layers:
      for strip in layer.strips:
          for bag in strip.channelbags:
              for fc in bag.fcurves: ...
  ```
- `bpy.ops.export_scene.fbx` 的参数名仍是 `bake_anim_*`（未被精简），
  NLA 轨道导出用 `bake_anim_use_nla_strips=True` + 每条轨道一个 strip，轨道名即 Unity 里的剪辑名。
- EEVEE 引擎名在 4.2+ 是 `BLENDER_EEVEE_NEXT`，旧版是 `BLENDER_EEVEE`，脚本里要 try/except 兜底。

### 四足姿势的常见错误（实测教训）

- **坐姿 / 趴卧不是"整体下沉"**。只压 root 会让前腿够不到地、被迫折成 Z 形（看起来像趴着做俯卧撑）。
  正确做法：`hips` 给**负值抬胸**（脊柱上翘），root 只负责降后半身，前腿才能保持竖直。
  调参前先用数值探测（给定 root/hips/spine 角度 → 打印肩高/髋高），比反复渲染快一个数量级。
- **四足行走是侧序步态**：左后 → 左前 → 右后 → 右前，相位偏移 0 / 0.25 / 0.5 / 0.75，别用对角小跑。
- **循环动画的相位必须是整数周期**：`phase = i/N * 2π * 整数`，否则首尾不闭合，
  播完会看到一次弹跳。写完用下面的自检脚本确认。

### 动画自检（每批动画都跑）

逐帧采样，一次报出全部硬伤（`verify.py`）：

| 检查 | 判据 |
|---|---|
| 脚穿地 | 四只脚末端世界 z 的最小值 > -6mm（含插值帧，不能只查关键帧） |
| 头穿地 | 头骨末端 z > -6mm（低头动作最容易踩） |
| 根节点原地 | `root.location` 的 x/y 恒为 0（原地动画交给引擎位移） |
| 循环闭合 | 首帧与末帧的骨骼旋转逐通道差值 < 0.02 rad |
| 帧率 | `scene.render.fps == 目标` |

**⛔ 停。** 交付循环预览 GIF（至少 3 个周期）+ 关键帧条 + 指标表，等确认。

详见 `references/03-animation.md`。

## 验收指标（每阶段都要报）

| 指标 | 合格线 | 测法 |
|---|---|---|
| 单帧最大角跳变 | < 20°/帧（非循环动作 < 40°） | 逐帧相邻骨骼世界四元数夹角 |
| 地面 min_z | > -3mm | 变形后网格逐帧最低点 |
| 漏权顶点 | 0 | 顶点权重和 < 0.01 的个数 |
| 无权重骨 | 0 | 该骨最大权重 < 0.15 |
| 骨在体内 | `fit_rig.check_spec` 的 `problem_bones` 为 0 | 射线奇偶 + 最近表面距离 |
| 交叉协调 corr(腿L, 臂L) | < -0.9（循环动作） | 逐帧世界位置或速度的相关系数 |
| 循环接缝 | < 15° / < 100mm | 末帧 vs 首帧 |
| 根通道 fcurve | 0 条 | 原地动画不得有 root 位移 |

## 产物交接（交给下游工具）

交接根目录**不写死**，按优先级解析：`handoff.set_root(path)` > 环境变量 `CHARPIPE_HANDOFF_ROOT` > 默认 `~/charpipe_out`。

```bash
export CHARPIPE_HANDOFF_ROOT=/path/to/handoff        # Linux/macOS
set CHARPIPE_HANDOFF_ROOT=D:\assets\handoff           # Windows

python scripts/run_stage1.py 图.png --handoff-root D:/assets/handoff   # 单次覆盖
```

| 目录 | 放什么 | 权限 |
|---|---|---|
| `<root>/01_model/` | 未绑骨的底模 GLB | 可写 |
| `<root>/02_final/` | 已绑骨 / 带动画的 GLB + 预览 GIF | 可写 |
| `<root>/03_archive/` | 下游自己归档 | **只读，禁止写入与删除** |

命名：`<角色名>_<yyyymmdd_HHMM>.glb`（支持中文角色名），旁边必须有同名 `.json`：

```
<root>/01_model/girl_20261106_2310.glb
<root>/01_model/girl_20261106_2310.json
```

清单字段固定（`handoff.py` 里 `MANIFEST_FIELDS` 是唯一真相）：

```json
{
  "character": "girl",
  "created_at": "2026-11-06T23:10:00+08:00",
  "source_image": "D:\\...\\front.png",
  "generator": "image-to-3d",
  "face_count": 300000,
  "format": "GLB",
  "has_pbr": true,
  "has_rig": false,
  "has_anim": false,
  "estimated_height_m": 1.68,
  "known_issues": ["脸上有 UV 接缝", "手指粘连"],
  "notes": "任意补充说明"
}
```

三条硬规则：

1. **格式必须 GLB**（内嵌贴图），不给裸 FBX/OBJ。
2. **导出前 metallic=0、roughness=0.62**：GLB 里这两项常是打包贴图，下游按 metallic=1 会渲成铬金属人。`handoff.normalize_materials()` 负责断开贴图并写死数值。
3. **动作只导该导的**：`ACTIONS` 模式会把 `bpy.data.actions` 里所有动作都塞进 GLB（迭代过的工程常有几十个 `*_prev` 备份）。`stage_finalize.py` 先把目标动作搭成 NLA 轨道，再用 `NLA_TRACKS` 模式导出。

两个入口：

```bash
# 底模（阶段一收尾时自动执行）
python blender_bridge.py run scripts/stage1_import.py '{"glb":"work/model.glb","height":1.68,"character":"girl"}'

# 成品（阶段三收尾）
python blender_bridge.py run scripts/stage_finalize.py '{"character":"girl","source_image":"work/ref/front.png","known_issues":["脸上有 UV 接缝"]}'
```

**每次交付必须在对话里报出：文件名 + 完整路径**（含 .glb / .json / .gif）。

## 脚本清单

| 文件 | 职责 |
|---|---|
| `run_stage1.py` | **阶段一一键入口**：切图 → 图生 3D → 导入 → 渲染四视图 |
| `stage1_cut.py` | 三视图切分（空白列检测 + 底部标签裁切） |
| `stage1_generate.py` | 图生 3D：后端可插拔（command / python 钩子 / 内置通道），断点续传下载 |
| `stage1_import.py` | Blender 内：导入、归一化、修材质、布光、渲染四视图、交底模 |
| `stage_finalize.py` | Blender 内：导出带动画的成品 GLB + 预览 gif + 清单 |
| `handoff.py` | 交接库：可配置根目录、命名、清单、GLB 导出、材质归一 |
| `frames_to_gif.py` | 渲染帧合成循环 GIF（系统 Python + Pillow） |
| `measure.py` | 体型测量、体型分类、可行性预检、报告 |
| `archetypes.py` | 骨骼模板与 spec 生成（人形/矮胖/四足/无肢体） |
| `fit_rig.py` | **骨架落点校验与拟合**：内外判定、关节级内缩、X 光渲染 |
| `rig_build.py` | 建骨架、烘焙网格变换、挂 Armature |
| `envelope.py` | 包络权重（默认蒙皮） |
| `weights.py` | 热权重/代理体/解析权重（可选路径）+ 校验 |
| `grounding.py` | 脚部落点、世界朝向瞄准、贴地 |
| `gait.py` | 正负号标定、步态规划、周期函数、写 Action |
| `gspline.py` | C1 连续单调三次插值 |
| `verify.py` | 动画验收指标 |
| `ctx.py` | `bpy.ops` 上下文兜底（open_mainfile 后 window 为 None 的坑） |
| `blender_bridge.py` | socket 桥接（params 用 json.loads 还原，布尔值不会挂） |
| `boot_blender.py` | 无 UI 拉起 Blender 并开服务 |
| `pipeline_common.py` | 骨骼工具：aim / 解析 IK / 记录写帧 / 贴地 |
| `bcommon.py` | 建模辅助（放样、管体、材质） |

## 已知边界（必须向用户说明）

1. **包络权重对复杂分层服装会拉伸**：连帽衫的帽/下摆与袖子是同一张连续面，转臂时会被拉成"帘子"。这类资产建议 `method="heat"` 或手工补权重。
2. **腿已伸直的模型做不出真实步幅**，只能原地踏步；要真迈步得改模型（腿加长 / 腹部抬高）。
3. **重叠薄片会导致"重影"**：AI 网格常带位置重合的重复面片，摆姿势时各自飞到不同位置。`envelope.unify_coincident` / 权重按位置统一能缓解，但几何本身还是多股。
4. **没有手指骨、表情骨**：手掌是单骨，脸是贴图。要手指/表情得自己补骨并重新蒙皮。
5. **模板骨架不是万能的**：极端体型（长颈、多足、机械）必须手写 bones，`fit_rig` 只能修正落点、不能发明结构。
6. 程序化动画缺少真人动捕的细微不规则；要再上一个台阶需 BVH 重定向。
