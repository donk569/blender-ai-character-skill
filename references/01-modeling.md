# 阶段一：建模

## 结论先行

代码建模有两条路，都试过：

| 路线 | 结果 | 代价 |
|---|---|---|
| 基础几何体拼装（球、圆柱、圆环） | "积木人"，永远不像 | 低 |
| metaball 雕塑 + 体素重构 | "人体模特"，结构对但没有风格细节 | 高（要大量手调） |
| **图生 3D 出底模 + Blender 后处理** | **能直接看出是这个角色** | **中（一次成功，服装/发型/配色都到位）** |

正路是第三条。前两条只在没有可用图生 3D 服务时作为备选。

---

## 步骤

### 1. 切出单张正视图

三视图通常是一张图里三格。按比例切开：

```python
from PIL import Image
im = Image.open(src).convert("RGB")
W, H = im.size
boxes = {
    "front": (int(W*0.05), int(H*0.02), int(W*0.35), int(H*0.93)),
    "side":  (int(W*0.35), int(H*0.02), int(W*0.63), int(H*0.93)),
    "back":  (int(W*0.63), int(H*0.02), int(W*0.99), int(H*0.93)),
}
for k, b in boxes.items():
    im.crop(b).save(f"ref/{k}.png")
```

切完**先看一眼正视图像不像**，构图歪了（人物没居中、被裁到）就调整 box 再切。

### 2. 图生 3D

用云服务（混元 3D / Tripo / Meshy / Rodin 任选）。参数经验：

- `--enable-pbr`：开，否则没贴图
- `--face-count 300000`：单人角色够用
- `--result-format`：GLB 或 FBX 都行，GLB 带贴图更完整

**Windows 上的坑**：把图片转 base64 塞进命令行参数会超过 32KB 限制。要在 Python 内部构造 `sys.argv` 再 `runpy`，而不是拼 shell 命令。

**下载的坑**：30-50MB 的 GLB 一次 `curl` 会断（schannel 报错）。必须断点续传：

```python
for attempt in range(6):
    pos = os.path.getsize(out) if os.path.exists(out) else 0
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0", "Range": f"bytes={pos}-"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(out, "ab" if pos else "wb") as f:
            while chunk := r.read(1 << 15):
                f.write(chunk)
        break
    except Exception as e:
        time.sleep(1)
```

### 3. 导入并对齐

```python
bpy.ops.import_scene.gltf(filepath=glb_path)
obj = [o for o in bpy.context.selected_objects if o.type == "MESH"][0]

# 按包围盒缩放到目标身高
bb = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
zs = [v.z for v in bb]
height = max(zs) - min(zs)
scale = 1.68 / height          # 目标身高
obj.scale = (scale, scale, scale)
bpy.context.view_layer.update()

# 脚底贴 z=0 + 水平居中
bb = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
xs = [v.x for v in bb]; ys = [v.y for v in bb]; zs = [v.z for v in bb]
obj.location.x -= (max(xs) + min(xs)) / 2
obj.location.y -= (max(ys) + min(ys)) / 2
obj.location.z -= min(zs)
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
```

### 4. 修材质（必做，否则渲染成铬金属人）

图生 3D 导出的 GLB，metallic/roughness 通常是打包贴图。Blender 的 glTF 导入器会把它们接到 Principled BSDF 上，解释出来金属度接近 1 → 整个人像不锈钢。

```python
for mat in bpy.data.materials:
    if not mat.use_nodes:
        continue
    for node in mat.node_tree.nodes:
        if node.type != "BSDF_PRINCIPLED":
            continue
        for name, value in (("Metallic", 0.0), ("Roughness", 0.62)):
            inp = node.inputs.get(name)
            if inp is None:
                continue
            # 断开所有连到该口的 link
            for link in list(inp.links):
                mat.node_tree.links.remove(link)
            inp.default_value = value
```

### 5. 渲染四视图

正交相机，四个机位（front / side / back / three-quarter），EEVEE + `view_transform="Standard"`。

> **色彩管理**：必须用 `Standard` 而不是 AgX。AgX 会把高亮发光冲成白色，霓虹材质全变白。

---

## 验收标准

- 角色比例对（身高、头身比）
- 服装/发型/配色能对上参考
- 四个视角都没有明显破面
- 渲染不是金属质感

## 已知限制

图生 3D 的典型缺陷，需要提前告诉用户：

- 脸上常有一条 UV 接缝横线
- 头发偏扁，像一整块壳
- 手指、鞋带这类细节是贴图撑的，近看会软
- 发光材质是烘死在贴图里的，不会真的亮（想让它亮要单独做发光几何或颜色遮罩）

---

## 九、阶段一已经脚本化（2026-11）

上面写的是手工步骤，现在封装成 4 个脚本，一条命令跑完：

```bash
# 内置通道 / 任意 CLI / 任意 Python 钩子 / 已有模型，四选一
BUDDY_TOKEN=tk_xxx python scripts/run_stage1.py 三视图.png --height 1.68 --name girl
python scripts/run_stage1.py 三视图.png --backend command --cmd "tripo3d image --in {image} --out {out}"
python scripts/run_stage1.py 三视图.png --hook my_gen.py:generate
python scripts/run_stage1.py 三视图.png --model 已有.glb --height 1.68
```

| 脚本 | 职责 | 关键实现 |
|---|---|---|
| `run_stage1.py` | 编排 | 失败即停，输出 `work/` 目录结构 + 卡点提示 |
| `stage1_cut.py` | 切三视图 | 竖直空白列聚类 + 底部标签裁切 |
| `stage1_generate.py` | 图生 3D | base64 在进程内构造（绕 32KB 命令行限制）+ 断点续传 |
| `stage1_import.py` | Blender 内收尾 | 归一化 / 修材质 / 布光 / 四视图 |

### 踩过的三个坑

**1. 切图不能按固定百分比。**
不同来源的排版差异很大。按「每列有多少像素偏离背景色」找竖直空白带，切不开时
（飘带、尾巴、地面阴影把三视图连住）逐级抬高列覆盖阈值 0.004 → 0.05，
取第一个刚好切成 3 段的结果。实测两个案例：0.28m 的仓鼠图在 cover=0.008 时切开，
1.68m 的少女图在 0.004（案例只用来标定阈值区间，不是写死参数）。

**2. 脚下有 "Front / Side" 标签。**
图生 3D 会把文字当成物体的一部分。做法：在下方区域找「最后一条空白横带」，
若它下面只剩一条高度 < 15% 图高的内容带，就整体裁掉。实测两张图各裁掉 86px / 79px。

**3. 相机镜像方向写反了。**
`VIEWS` 的坐标按「角色朝 −Y」写。若检测到朝 +Y，Y 轴取反即可 ——
第一版把 `pos[1] * H * fwd` 又乘了一次 `fwd`，相机跑到了模型背面，渲出来一片灰。
另：3/4 视角的正交视野要比正视图宽（1.30H → 1.55H），否则长尾巴出画。

### 3D 生成的后端与凭证

`stage1_generate.py` 把"图生 3D"抽象成一个后端接口，**不绑定任何厂商**：

| 后端 | 用法 | 说明 |
|---|---|---|
| `workbuddy` | `BUDDY_TOKEN=tk_xxx` | 宿主运行时下发，与会话绑定、很短命，**不能写进脚本或配置文件** |
| `command` | `--backend command --cmd "... {image} ... {out}"` | 任意 CLI：Tripo / Meshy / 腾讯云 / 自建服务；没写 `{out}` 时自动找最新生成的模型 |
| `python` | `--backend python --hook my_gen.py:generate` | 自己写十行胶水：函数返回 `{"files": [...]}` 或直接写 `out` |
| `from-file` | `--from-file old.glb` | 已经有模型，只做登记 |

后两个阶段（骨架、动画）完全本地，**不需要任何凭证** —— 所以即使 3D 这一环没接好，
管线的主体能力也能用（`--skip-generate` + `--model 已有.glb`）。
