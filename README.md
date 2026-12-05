# blender-ai-character-skill

> 给 AI 助手用的 Blender 角色流水线：**角色图 → 模型 → 骨架 → 动画**，每个阶段强制停下来让人确认。
>
> A Blender pipeline for AI assistants: **character sheet → mesh → rig → animation**, with a human checkpoint at every stage. Works for any body type, any image-to-3D backend, any directory.

一套在 Blender 里用 Python 做完整角色资产的**可复用方法论 + 工具脚本**。不是教程，是踩完坑之后的成品流程——每一条结论都有实测数据支撑。

![cyberpunk girl](docs/demo_cyberpunk_girl.jpg)

**三个"随便"是设计前提**：

- **随便什么角色**：标准人形、Q 版、四足动物、贴地的胖仓鼠、没有肢体的史莱姆，都是先量体型再生成骨架。没有一行按头身比写死的参数。
- **随便什么图生 3D**：自带通道、任意命令行工具（Tripo / Meshy / 混元 / 自建）、任意 Python 钩子、或者你已有的模型文件。
- **随便什么目录**：交接根目录走参数或环境变量，换机器、换盘、换用户都不用改代码。

## 阶段一的卡点长这样

左边是 Blender 里的底模和骨架位置，右边是喂进去的三视图。**每次都要停下来看四视图，确认比例/配色/服装对得上才继续**：

![三视图对照](docs/demo_three_view_to_model.jpg)

## 快速开始：扔一张三视图

```bash
# 切图 → 图生 3D → 导入 → 渲染四视图，一条命令
BUDDY_TOKEN=tk_xxx python scripts/run_stage1.py 三视图.png --height 1.68 --name girl

# 换成任意图生 3D CLI（占位符 {image} {out} {faces}）
python scripts/run_stage1.py 三视图.png --name hero --height 1.8 \
    --backend command --cmd "tripo3d image --in {image} --out {out}"

# 自己写十行胶水代码调云 API
python scripts/run_stage1.py 三视图.png --hook my_gen.py:generate

# 先不碰云端（自己给模型）
python scripts/run_stage1.py 三视图.png --model 已有.glb --height 1.68
```

跑完会得到 `char_girl/ref/`（切好的三视图）、`char_girl/model.glb`、`char_girl/renders/`
（四个视角 + 面部特写），以及交接目录里的底模 GLB + 清单。**然后停下来看四视图**，确认像不像再进骨架阶段。

> `BUDDY_TOKEN` 是 WorkBuddy 宿主运行时下发的短期凭证，不能写进配置文件。
> 长期部署用 `--backend command` / `--backend python` 接你自己的服务，**后两个阶段（骨架、蒙皮、动画）完全本地，不需要任何凭证**。

## 为什么需要它

用代码在 Blender 里做角色动画，绝大多数人（包括 AI）会掉进同样的坑：

**坑一：用几何体拼人。** 圆柱当胳膊、球当脑袋。做出来永远是"积木人"，调多少参数都救不回来。

**坑二：直接用骨骼热权重。** AI 生成的网格有几千个分离壳体，热权重会全部返回 0 权重——它需要水密流形。

**坑三：动画靠手调数值。** 关键帧数字看着对，动起来抽搐、顺拐、脚飘。因为真正的原因是**插值方法、坐标系、相位定义**，不是参数。

**坑四：把"标准人形"的骨架参数套到别的体型上。** 0.28m 的仓鼠按 1.68m 的比例套，腿已经伸直到 99.4%，一步都迈不出去。

**坑五：模板骨架建完就用。** 比例大致对，不代表骨在肉里。长体型动物用模板，头骨能偏出 13.7cm、前腿偏 10cm——蒙皮看着像对的，一动就散。

## 三阶段流程

```
角色图 ──▶ 阶段一 建模 ──▶ ⛔ 确认 ──▶ 阶段二 骨架 ──▶ ⛔ 确认 ──▶ 阶段三 动画 ──▶ 交付
```

| 阶段 | 产物 | 卡点 |
|---|---|---|
| 一、建模 | `.blend` + 四视图渲染 | 像不像？确认才继续 |
| 二、骨架 | `_rig.blend` + 静止/姿势对照图 + X 光图 | 摆姿势会不会撕裂？骨在不在肉里？ |
| 三、动画 | `_anim.blend` + `.glb` + GIF + 指标表 | 动作自不自然？ |

**每个阶段必须停下来让用户看，确认后才能进下一阶段。** 一次性跑完三段再给结果，等于让人在错误的模型上雕刻。

## 通用化：怎么做到"任意体型"

```python
m    = measure.measure(mesh_obj)                    # 量体型
arch, why = measure.guess_archetype(m)             # humanoid / biped_small / quadruped / blob
spec = archetypes.build_spec(m, arch)              # 按实测比例生成骨骼清单
spec = fit_rig.fit_spec(spec, mesh_obj)            # 关节级落点拟合：把骨推进肉里
rig  = rig_build.build_armature(spec)              # 建骨架（零约束纯 FK）
rig_build.attach_mesh(mesh_obj, rig)               # 烘焙变换 + 挂 Armature
weights.auto_weights(mesh_obj, rig, spec)           # 包络权重
feas = measure.feasibility(m, spec)                # 能不能迈步 → 决定动画方案
```

四个决定性的判断：

| 判断 | 信号 | 反面教材 |
|---|---|---|
| 正方朝向 | **脚掌接触块**相对髋部偏前（脚一定朝前伸） | 用头部重心判 → 长发/耳朵把它带反，整副骨架落到背后 |
| 人形 vs 矮胖 | 裆高：横截面**分成左右两簇**的最高高度 | 从下往上找中线顶点 → 挂饰命中，裆高测成 0 |
| 两足 vs 四足 | 接触块的**前后跨度** > 25%H | 数接触块数量 → 正常人也能测出 4 块 |
| 能否迈步 | `leg_extend` / `horiz_margin` / `belly_clearance` | 直接按"步幅 0.5m"设计 → 触地脚悬空 21.5mm |

**骨架落点拟合**（`fit_rig.py`）解决"模板不准"这一层：BVH 射线奇偶判内外，把骨骼端点当关节（子骨 head 与父骨 tail 共享位移），朝"表面内侧安全距离"迭代收敛，再左右镜像。配一张 X 光图——模型不透明、骨柱自发光，只有穿出体外的骨会亮，一眼定位问题骨。

**两个验证案例**（同一套 API，没有按体型写死的参数）：

| | 仓鼠（直立，贴地） | 赛博朋克少女 |
|---|---|---|
| 身高 / 顶点 | 0.280 m / 149,978 | 1.680 m / 188,019 |
| 拓扑 | 单壳体 | 2,456 壳体 |
| 分类 | `biped_small`（裆高 0%H） | `humanoid`（裆高 55%H） |
| 骨骼 | 28 骨 / 27 变形 | 23 骨 / 22 变形 |
| 蒙皮 | 0 漏权，全骨生效 | 0 漏权，22 骨全生效 |
| 可行性 | 腿已伸至 99.4%、腹离地 1mm → **原地踏步** | 宽松 → 可迈步 |

## 核心经验（摘自踩坑记录）

### 建模

用图生 3D（混元 / Tripo / Meshy）出底模，再在 Blender 里修材质、对齐。手搓代码建模的天花板是"能看出是这个角色"。

必须做的一步：**图生 3D 导出的 GLB 里 metallic/roughness 是打包贴图**，Blender 解释后金属度接近 1，渲染成铬金属人。断开贴图 link，改 `metallic=0`、`roughness=0.62`。

另一个常被忽略的：三视图下方常印着 "Front / Side / Back" 标签，图生 3D 会把文字当成物体建进去。切图时顺手切掉。

### 绑骨

- **别用 Rigify**：metarig 是 T-pose，与 A-pose 模型不符；且算子在这个上下文里拿不到 active_object
- **别直接算热权重**：2456 个壳体的 AI 网格会全部返回 0；代理体也是越细越失败（细体素保留了伪毛发薄片），0.008 在 1.68m 上是甜点
- **默认用包络权重**：只看顶点到骨骼线段的距离，与拓扑无关。实测 0 漏权、全骨生效
- **必须先烘焙网格变换**：AI 模型常带 1.44 倍缩放 + −90° 旋转，不烘焙就整体错位、模型缩水到 1/7
- **模板骨架必须做落点拟合**：`fit_rig.check_spec` 出问题骨清单，`fit_rig.fit_spec` 修正，X 光图复核

### 动画

五个根因覆盖 90% 的问题：

| 根因 | 症状 | 修法 |
|---|---|---|
| action 已挂载时摆姿势 | 数值对不上、首帧错乱 | 构建期间 `action=None`，先记录后写帧 |
| 分段余弦插值 | 动作一顿一顿 | 换单调三次 Hermite（C1 连续） |
| 坐标系用错 | 人歪着走、双臂挤胸前 | 扭转写 Y 轴不写 Z；摆臂用世界方向 |
| 相位形状不匹配 | 顺拐 | `arm_wave(q) = -cos(2π(q - stance))` |
| IK 无 pole / 进奇异区 | 膝盖肘部单帧翻 40-160° | 解析两骨 IK + `dmin=0.185` |

**几组实测数据**：

- 换插值后，跑步摆动相的脚速从 `6 → 36 → 24 → 51 → 60 → 23 → 52 → 84`（锯齿）变成 `10 → 24 → 38 → 41 → 45 → 49 → 56 → 59`（平滑钟形）
- 修顺拐后，`corr(同侧腿,臂)` 从 −0.530 变成 **−0.965**，`corr(对侧)` 从 +0.479 变成 **+0.979**
- Attack 的力量感来自**速度对比**不是角度：蓄力 14mm/帧 → 爆发 153mm/帧 → 命中骤停 7mm/帧（10.7 倍）

## 目录

```
SKILL.md                     入口：三阶段流程 + 确认卡点 + 验收指标
docs/                        演示图（三视图对照、角色成品）
references/
  00-generic-pipeline.md     通用化：测量、体型分类、包络权重、上下文兜底
  01-modeling.md             图生 3D、材质修复、尺寸对齐
  02-rigging.md              骨架结构、代理体热权重、权重整形、壳体收尾、自定义骨架
  03-animation.md            相位设计、解析 IK、C1 插值、贴地、爆发曲线
  troubleshooting.md         症状 → 根因 速查表
scripts/
  run_stage1.py              阶段一一键入口（切图 → 3D → 导入 → 四视图）
  stage1_cut.py              三视图切分 + 底部标签裁切
  stage1_generate.py         图生 3D：command / python 钩子 / 内置通道 + 断点续传
  stage1_import.py           Blender 内：归一化、修材质、布光、渲染、交底模
  stage_finalize.py          Blender 内：导出带动画的成品 GLB + 预览 gif
  handoff.py                 交接库：可配置根目录、命名、清单、GLB 导出
  frames_to_gif.py           渲染帧 → 循环 GIF
  measure.py                 体型测量 / 体型分类 / 可行性预检
  archetypes.py              骨骼模板与 spec 生成（4 种体型）
  fit_rig.py                 骨架落点校验 / 关节级拟合 / X 光渲染
  rig_build.py               建骨架、烘焙变换、挂 Armature
  envelope.py                包络权重（默认蒙皮）
  weights.py                 热权重 / 代理体 / 解析权重 / 校验
  grounding.py               脚部落点、世界方向瞄准、贴地
  gait.py                    正负号标定、步态规划、写 Action
  ctx.py                     bpy.ops 上下文兜底
  gspline.py                 C1 连续单调三次插值
  blender_bridge.py          socket 桥接（不需要 MCP 工具注册）
  boot_blender.py            无 UI 自动拉起 Blender + 启动服务
  pipeline_common.py         骨骼工具：aim / 解析 IK / 记录写帧 / 贴地
  verify.py                  动画验收指标
  bcommon.py                 建模辅助（放样、管体、材质）
```

## 用法

**前提**：Blender 4.2+。走 socket 桥需要一个开了服务的 Blender（`mcp-for-blender` 插件，addon 名 `blender_mcp`）；不装插件也可以 `blender -b --python 脚本.py` 直接跑。

```bash
# 1. Blender 没开时自动拉起
blender.exe --python scripts/boot_blender.py

# 2. 确认连通
python scripts/blender_bridge.py scene

# 3. 执行任意 bpy 脚本（脚本落盘再执行，别用命令行传大段代码）
python scripts/blender_bridge.py run my_step.py '{"apply": true}'
```

在 Blender 内用管线：

```python
import sys
sys.path.insert(0, r"<repo>/scripts")
import measure, archetypes, rig_build, weights, fit_rig, grounding, gait, ctx

m = measure.measure(mesh_obj)
print(measure.report(m, *measure.guess_archetype(m)))
```

## 产物交接

产物按约定交给下游（另一个工具）取件。根目录**不写死**：

```bash
export CHARPIPE_HANDOFF_ROOT=/path/to/handoff                     # Linux / macOS
set CHARPIPE_HANDOFF_ROOT=D:\assets\handoff                        # Windows
python scripts/run_stage1.py 图.png --handoff-root D:/assets/handoff   # 单次覆盖
```

| 目录 | 内容 |
|---|---|
| `<root>/01_model/` | 未绑骨的底模 GLB |
| `<root>/02_final/` | 已绑骨 / 带动画的 GLB + 预览 GIF |
| `<root>/03_archive/` | 下游归档，**本流水线只读** |

命名 `<角色名>_<yyyymmdd_HHMM>.glb`（中文角色名直接可用），旁边写同名 `.json` 清单（character / created_at /
source_image / generator / face_count / format / has_pbr / has_rig / has_anim /
estimated_height_m / known_issues / notes）。导出统一走 GLB 内嵌贴图，
metallic=0、roughness=0.62；带动画时用 NLA_TRACKS 模式，避免把 `*_prev` 备份动作一起导出。

## 已知限制

这套流程做不到的（提前知道比事后返工好）：

- **包络权重对复杂分层服装会拉伸**：连帽衫的帽/下摆与袖子是同一张连续面，转臂时会被拉成"帘子"。这类资产建议 `method="heat"` 或手工补权重
- **腿已伸直的模型做不出真实步幅**，只能原地踏步；要真迈步得改模型（腿加长 / 腹部抬高）
- **重叠薄片会导致"重影"**：AI 网格常带位置重合的重复面片，摆姿势时各自飞到不同位置（几何问题，权重只能缓解）
- **模板骨架不是万能的**：极端体型（长颈、多足、机械）要手写 bones，`fit_rig` 只能修正落点、不能发明结构
- 没有手指骨，握拳做不出来；没有表情骨（脸是贴图）
- 极限姿势下肩/肘/胯仍有轻微挤压（无 corrective shape key）
- 程序化动画仍缺真人动捕的不规则性

## License

MIT
