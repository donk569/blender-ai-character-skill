"""骨架落点校验与拟合：让任意体型的骨架真正长在身体里。

为什么需要这一步
----------------
模板骨架（`archetypes.build_spec`）只保证"比例大致对"，不保证"骨在肉里"。
长体型动物、贴地胖体型、多壳体的 AI 网格，模板一定偏：实测一只 0.28m 的猫，
头骨偏 13.7cm、前腿偏 10cm、后腿偏 8cm —— 蒙皮看起来像对的，一动就散。

本模块把这件事做成可量化、可视化的两步：

1. **内外判定**：BVH 求交 + 10 方向射线奇偶投票，判定任意点是否在网格内部。
2. **关节级内缩拟合**：把骨骼端点当"关节"（子骨 head 与父骨 tail 共享同一个点），
   对体外 / 贴面过近的采样点，沿最近表面法线往体内推，迭代收敛后再左右镜像。

为什么不按"骨"整体平移
----------------------
链式连接会把子骨 head 强制拉回父骨 tail，整体平移会被直接抵消；
只有把端点当关节、让父子共享位移，拟合才真的生效。

一行用法（Blender 内）
----------------------
    spec = fit_spec(spec, mesh_obj)        # 返回修正后的 spec
    rig  = rig_build.build_armature(spec)  # 用修正后的 spec 建骨
    xray_render(spec, mesh_obj, "work/xray")   # 不透明模型 + 自发光骨柱

通过桥执行（建骨后想回头修骨架）：
    python blender_bridge.py run scripts/fit_rig.py '{"apply": true, "out": "work/xray"}'
"""

import json
import math
import os
import sys

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

# 十个近似均匀的方向（球面斐波那契），比六轴更不容易出现擦边漏判
_DIRS = []
_N_RAY = 10
for _i in range(_N_RAY):
    _z = 1.0 - 2.0 * (_i + 0.5) / _N_RAY
    _r = math.sqrt(max(0.0, 1.0 - _z * _z))
    _phi = math.pi * (1.0 + 5.0 ** 0.5) * _i
    _DIRS.append(Vector((_r * math.cos(_phi), _r * math.sin(_phi), _z)).normalized())


# --------------------------------------------------------------------- 网格
def world_verts(mesh_obj):
    """变形后（含修改器）的世界坐标顶点，N×3"""
    deps = bpy.context.evaluated_depsgraph_get()
    ev = mesh_obj.evaluated_get(deps)
    me = ev.to_mesh()
    try:
        n = len(me.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        mw = np.array(ev.matrix_world)
        return co @ mw[:3, :3].T + mw[:3, 3]
    finally:
        ev.to_mesh_clear()


def build_bvh(mesh_obj, verts=None):
    """用变形后的三角网格建 BVH（世界坐标）"""
    verts = world_verts(mesh_obj) if verts is None else verts
    me = mesh_obj.data
    me.calc_loop_triangles()
    polys = [tuple(t.vertices) for t in me.loop_triangles]
    if not polys:
        polys = [tuple(p.vertices) for p in me.polygons]
    return BVHTree.FromPolygons([tuple(v) for v in verts], polys)


def _parity_hits(bvh, p, d, max_steps=128, eps=1e-5):
    """沿方向 d 的穿面次数。注意 ray_cast 第三个参数是最大射程，不传才是无限远"""
    n = 0
    origin = p.copy()
    for _ in range(max_steps):
        loc, _nor, _idx, _dist = bvh.ray_cast(origin, d)
        if loc is None:
            break
        n += 1
        origin = loc + d * eps
    return n


def inside_flags(bvh, points, min_votes=6):
    """射线奇偶投票：odd >= min_votes 判为体内"""
    out = []
    for p in points:
        odd = 0
        for d in _DIRS:
            if _parity_hits(bvh, Vector(p), d) % 2 == 1:
                odd += 1
        out.append(odd >= min_votes)
    return np.array(out, dtype=bool)


def surface_distance(bvh, points):
    """每个点到最近表面的距离、法线（朝外）与最近表面点"""
    dist, normals, locs = [], [], []
    for p in points:
        loc, nor, _idx, d = bvh.find_nearest(Vector(p))
        if loc is None:
            dist.append(float("inf"))
            normals.append(Vector((0.0, 0.0, 1.0)))
            locs.append(Vector(p))
        else:
            dist.append(float(d))
            normals.append(nor)
            locs.append(loc)
    return np.array(dist), normals, locs


# --------------------------------------------------------------------- spec
def spec_from_rig(rig):
    """从已建好的骨架反推 spec（世界坐标 = 骨架局部坐标 × matrix_world）"""
    mw = rig.matrix_world
    bones = []
    for b in rig.data.bones:
        head = tuple(mw @ b.head_local)
        tail = tuple(mw @ b.tail_local)
        bones.append([b.name, head, tail, b.parent.name if b.parent else None, bool(b.use_deform)])
    spec = {"bones": bones}
    names = [b[0] for b in bones]

    def chain(prefixes):
        return [n for n in names if any(n.startswith(p) for p in prefixes)]

    spec["leg_chain"] = chain(["thigh.L", "shin.L", "foot.L"])
    spec["arm_chain"] = chain(["shoulder.L", "upper_arm.L", "forearm.L", "hand.L"])
    spec["tail"] = [n for n in names if n.startswith("tail")]
    spec["key_bones"] = [b[0] for b in bones if b[4]]
    spec["archetype"] = "from_rig"
    _refresh(spec)
    return spec


def _refresh(spec):
    spec["bone_head"] = {b[0]: tuple(b[1]) for b in spec["bones"]}
    spec["bone_len"] = {b[0]: math.dist(b[1], b[2]) for b in spec["bones"]}
    names = {b[0] for b in spec["bones"]}
    spec.setdefault("leg_chains", {})
    spec.setdefault("arm_chains", {})
    return spec


def _joint_key(p, nd=4):
    return tuple(round(float(v), nd) for v in p)


# 非表演骨（原点/控制骨）不参与拟合：它们本来就可以在体外，移动反而会破坏动画基准
IGNORE_PREFIX = ("root", "ctrl_", "ctrl.")


def _skip_bone(name):
    return name.startswith(IGNORE_PREFIX)


def _bone_safety(name, safety, finger_safety=0.0):
    """脚掌/手掌的安全距离设 0：否则会被推离地面 → 角色悬浮"""
    low = ("foot", "toe", "hand", "palm", "hoof")
    return finger_safety if name.startswith(low) else safety


def fit_spec(spec, mesh_obj, safety=None, iters=10, samples=15,
             damping=0.8, mirror=True, log=print):
    """关节级内缩拟合，返回修正后的 spec（不修改传入对象）。

    safety   : 骨骼离体表的最小安全距离（米），默认按身高 0.5%
    iters    : 迭代轮数
    samples  : 每根骨的采样点数量（自动包含 t=0 与 t=1，别漏骨端）
    damping  : 每轮位移阻尼，防止震荡
    mirror   : 收敛后左右镜像，保证对称
    """
    H = _height_of(mesh_obj)
    safety = float(safety if safety is not None else max(H * 0.005, 0.0015))

    bvh = build_bvh(mesh_obj)

    # 关节去重：子骨 head 与父骨 tail 落在同一点时共用同一个关节 id
    joints, key2id = [], {}
    ends = {}                                   # 骨名 -> (head_id, tail_id)
    for name, head, tail, parent, deform in spec["bones"]:
        ids = []
        for p in (head, tail):
            k = _joint_key(p)
            if k not in key2id:
                key2id[k] = len(joints)
                joints.append({"pos": np.array(p, dtype=np.float64), "bones": set()})
            jid = key2id[k]
            joints[jid]["bones"].add(name)
            ids.append(jid)
        ends[name] = (ids[0], ids[1])

    ts = np.linspace(0.0, 1.0, max(2, samples))
    moved_total = 0.0
    for it in range(iters):
        corr = [np.zeros(3) for _ in joints]
        wsum = [0.0 for _ in joints]

        for name, head, tail, parent, deform in spec["bones"]:
            sa = _bone_safety(name, safety)
            if sa <= 0.0 or _skip_bone(name):
                continue
            jh, jt = ends[name]
            head_p, tail_p = joints[jh]["pos"], joints[jt]["pos"]
            pts = [head_p + (tail_p - head_p) * t for t in ts]
            inside = inside_flags(bvh, pts)
            dist, normals, locs = surface_distance(bvh, pts)
            for t, p, ins, d, nor, loc in zip(ts, pts, inside, dist, normals, locs):
                if ins and d >= sa:
                    continue
                # 目标点是「表面点沿法线向内 sa」——朝目标收敛，不会像按距离硬推那样来回震荡
                target = np.array([loc.x, loc.y, loc.z]) - np.array([nor.x, nor.y, nor.z]) * sa
                v = target - p
                for jid, w in ((jh, 1.0 - t), (jt, t)):
                    if w <= 0.0:
                        continue
                    corr[jid] += v * w
                    wsum[jid] += w

        step_max = max(H * 0.01, 1e-4)
        moved = 0.0
        for jid, j in enumerate(joints):
            if wsum[jid] <= 1e-9:
                continue
            v = corr[jid] / wsum[jid] * damping
            ln = float(np.linalg.norm(v))
            if ln > step_max:
                v = v / ln * step_max
                ln = step_max
            j["pos"] = j["pos"] + v
            moved += ln
        moved_total += moved
        log("  iter %02d  修正位移 %.2f mm" % (it + 1, moved * 1000.0))
        if moved < H * 1e-4:
            break

    if mirror:
        _mirror_joints(joints, spec, H)

    out = {"bones": [], "archetype": spec.get("archetype", "custom")}
    for name, head, tail, parent, deform in spec["bones"]:
        jh, jt = ends[name]
        out["bones"].append([name, tuple(joints[jh]["pos"]),
                             tuple(joints[jt]["pos"]), parent, deform])
    for key in ("leg_chain", "arm_chain", "leg_chains", "arm_chains", "tail", "key_bones"):
        if key in spec:
            out[key] = spec[key]
    _refresh(out)
    log("  拟合完成：累计位移 %.1f mm，安全距离 %.1f mm"
        % (moved_total * 1000.0, safety * 1000.0))
    return out


def _mirror_joints(joints, spec, H):
    """左右对称：按 x=axis_x 把 .L / .R 关节拉成镜像，避免一侧骨穿出手臂"""
    axis = _axis_x(spec, H)
    grouped = {}
    for j in joints:
        names = sorted(j["bones"])
        base = names[0][:-2] if names[0].endswith((".L", ".R")) else None
        if base is None:
            continue
        side = names[0][-1]
        grouped.setdefault((base, round(float(j["pos"][1]), 4), round(float(j["pos"][2]), 4)),
                           []).append((side, j))
    for (_, _y, _z), items in grouped.items():
        if len(items) != 2:
            continue
        (s1, j1), (s2, j2) = items
        dx = (abs(j1["pos"][0] - axis) + abs(j2["pos"][0] - axis)) * 0.5
        j1["pos"][0] = axis + dx if s1 == "L" else axis - dx
        j2["pos"][0] = axis + dx if s2 == "L" else axis - dx


def _height_of(mesh_obj):
    v = world_verts(mesh_obj)
    return float(v[:, 2].max() - v[:, 2].min()) or 1.0


def _axis_x(spec, H):
    xs = [b[1][0] for b in spec["bones"] if not b[0].startswith(("tail",))]
    return float(np.median(xs)) if xs else 0.0


# --------------------------------------------------------------------- 校验
def check_spec(spec, mesh_obj, safety=None, samples=15):
    """逐骨报告：有多少采样点在体外 / 贴面过近，最严重的骨排前面"""
    H = _height_of(mesh_obj)
    safety = float(safety if safety is not None else max(H * 0.005, 0.0015))
    bvh = build_bvh(mesh_obj)
    ts = np.linspace(0.0, 1.0, max(2, samples))
    rows = []
    for name, head, tail, parent, deform in spec["bones"]:
        h, t = np.array(head), np.array(tail)
        pts = [h + (t - h) * x for x in ts]
        inside = inside_flags(bvh, pts)
        dist, _normals, _locs = surface_distance(bvh, pts)
        sa = _bone_safety(name, safety)
        if _skip_bone(name):
            continue          # 原点 / 控制骨不参与验收，它们本来就可以在体外
        out_n = int((~inside).sum())
        near_n = int((inside & (dist < sa)).sum()) if sa > 0 else 0
        rows.append({"bone": name,
                     "outside": out_n,
                     "too_close": near_n,
                     "min_dist_mm": round(float(np.min(dist)) * 1000.0, 1),
                     "samples": len(ts),
                     "len_m": round(float(np.linalg.norm(t - h)), 4)})
    rows.sort(key=lambda r: (-(r["outside"] * 10 + r["too_close"]), r["min_dist_mm"]))
    bad = [r for r in rows if r["outside"] or r["too_close"]]
    return {"height_m": round(H, 4), "safety_mm": round(safety * 1000.0, 1),
            "bones": len(rows), "problem_bones": len(bad), "worst": bad[:12],
            "ok": not bad}


# --------------------------------------------------------------------- 可视化
def _emissive_mat(name="XRayBone", color=(1.0, 0.06, 0.02, 1.0), strength=4.0):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf:
        for key, val in (("Base Color", color), ("Emission Color", color),
                         ("Emission Strength", strength), ("Roughness", 0.4)):
            inp = bsdf.inputs.get(key)
            if inp is not None:
                try:
                    inp.default_value = val
                except TypeError:
                    pass
    return mat


def _stick_mesh(name, radius, depth):
    """用 bmesh 建一根圆柱（不依赖 bpy.ops 上下文）"""
    import bmesh

    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=8,
                          radius1=radius, radius2=radius, depth=depth)
    bm.to_mesh(me)
    bm.free()
    return me


def bone_sticks(spec, radius=None, mat=None):
    """沿每根骨生成一根细圆柱（自发光），用于 X 光透视。

    只有穿出体表的骨段才会被看见 —— 模型不透明，体外的骨亮得刺眼，一眼定位问题骨。
    """
    H = _height_of_from_spec(spec)
    radius = radius or max(H * 0.006, 0.0012)
    mat = mat or _emissive_mat()
    scene = bpy.context.scene
    made = []
    for name, head, tail, parent, deform in spec["bones"]:
        h, t = Vector(head), Vector(tail)
        d = t - h
        L = d.length
        if L < 1e-6:
            continue
        me = _stick_mesh("XRayMesh_" + name, radius, L)
        ob = bpy.data.objects.new("XRay_" + name, me)
        scene.collection.objects.link(ob)
        ob.location = (h + t) * 0.5
        ob.rotation_mode = "QUATERNION"
        ob.rotation_quaternion = Vector((0, 0, 1)).rotation_difference(d)
        ob.data.materials.append(mat)
        made.append(ob)
    return made


def _height_of_from_spec(spec):
    zs = [b[1][2] for b in spec["bones"]] + [b[2][2] for b in spec["bones"]]
    return (max(zs) - min(zs)) or 1.0


def _setup_stage(H, samples=32):
    scene = bpy.context.scene
    try:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    except TypeError:
        scene.render.engine = "BLENDER_EEVEE"
    try:
        scene.eevee.taa_render_samples = samples
    except Exception:
        pass
    scene.render.resolution_x = 900
    scene.render.resolution_y = 1200
    scene.render.film_transparent = False
    try:
        scene.view_settings.view_transform = "Standard"
    except Exception:
        pass

    if scene.world is None:
        scene.world = bpy.data.worlds.new("XRayWorld")
    scene.world.use_nodes = True
    bg = next((n for n in scene.world.node_tree.nodes if n.type == "BACKGROUND"), None)
    if bg:
        bg.inputs[0].default_value = (0.03, 0.035, 0.045, 1.0)
        bg.inputs[1].default_value = 0.6

    base = 6.0 * (H / 0.28) ** 2
    for nm, pos, energy, size in (("XRayKey", (-1.6, -1.9, 1.9), base, 2.2),
                                  ("XRayFill", (1.9, -1.5, 1.1), base * 0.45, 2.6),
                                  ("XRayRim", (1.2, 1.8, 1.7), base * 0.8, 2.0)):
        old = bpy.data.objects.get(nm)
        if old:
            bpy.data.objects.remove(old, do_unlink=True)
        data = bpy.data.lights.new(nm, type="AREA")
        data.energy = energy
        data.size = size
        ob = bpy.data.objects.new(nm, data)
        scene.collection.objects.link(ob)
        ob.location = (pos[0] * H, pos[1] * H, pos[2] * H)
        ob.rotation_euler = (Vector((0, 0, H * 0.5)) - ob.location).to_track_quat("-Z", "Y").to_euler()

    cam = bpy.data.objects.get("XRayCam")
    if cam is None:
        data = bpy.data.cameras.new("XRayCam")
        cam = bpy.data.objects.new("XRayCam", data)
        scene.collection.objects.link(cam)
    cam.data.type = "ORTHO"
    scene.camera = cam
    return scene, cam


def xray_render(spec, mesh_obj, out_dir, views=("front", "side"), samples=32, keep=False):
    """渲染 X 光图：模型不透明、骨柱自发光。返回渲染文件路径列表。

    keep=True 时保留临时骨柱对象，方便在 Blender 里继续看。
    """
    H = _height_of(mesh_obj)
    scene, cam = _setup_stage(H, samples)
    sticks = bone_sticks(spec)
    os.makedirs(out_dir, exist_ok=True)
    out = []
    views_def = {
        "front": ((0.0, -2.6, 0.52), (90, 0, 0), 1.30),
        "side": ((2.6, 0.0, 0.52), (90, 0, 90), 1.30),
        "three_quarter": ((1.9, -2.3, 0.58), (84, 0, 40), 1.55),
    }
    try:
        for name in views:
            pos, rot, sc = views_def.get(name, views_def["front"])
            cam.location = (pos[0] * H, pos[1] * H, pos[2] * H)
            cam.rotation_euler = (math.radians(rot[0]), math.radians(rot[1]), math.radians(rot[2]))
            cam.data.ortho_scale = H * sc
            path = os.path.join(out_dir, "xray_" + name + ".png")
            scene.render.filepath = path
            bpy.ops.render.render(write_still=True)
            out.append(path)
    finally:
        if not keep:
            for ob in sticks:
                try:
                    bpy.data.objects.remove(ob, do_unlink=True)
                except Exception:
                    pass
    return out


# --------------------------------------------------------------------- 桥入口
# 通过 blender_bridge 执行时，PARAMS 由桥注入；直接 import 时本模块保持纯函数
_INJECTED = globals().get("PARAMS") is not None
PARAMS = globals().get("PARAMS") or {}


def _arg(name, default=None):
    v = PARAMS.get(name, default)
    return default if v is None else v


def main():
    import rig_build

    mesh = bpy.data.objects.get(_arg("mesh", "CharacterMesh")) or next(
        (o for o in bpy.data.objects if o.type == "MESH"), None)
    rig = bpy.data.objects.get(_arg("rig", "Rig")) or next(
        (o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    if mesh is None:
        raise RuntimeError("场景里没有网格")

    spec = spec_from_rig(rig) if rig else _arg("spec")
    if not spec:
        raise RuntimeError("既没有骨架，也没有传 spec")

    before = check_spec(spec, mesh, safety=_arg("safety"), samples=int(_arg("samples", 15)))
    out_dir = os.path.abspath(_arg("out", os.path.join(os.path.dirname(bpy.data.filepath) or ".", "xray")))
    renders_before = xray_render(spec, mesh, os.path.join(out_dir, "before"),
                                 samples=int(_arg("render_samples", 24))) if _arg("render", True) else []

    result = {"ok": True, "before": before, "xray_before": renders_before}
    if str(_arg("fit", True)).lower() not in ("0", "false", "no", "off"):
        fitted = fit_spec(spec, mesh, safety=_arg("safety"),
                          iters=int(_arg("iters", 10)), samples=int(_arg("samples", 15)))
        after = check_spec(fitted, mesh, safety=_arg("safety"), samples=int(_arg("samples", 15)))
        result["after"] = after
        result["xray_after"] = (xray_render(fitted, mesh, os.path.join(out_dir, "after"),
                                            samples=int(_arg("render_samples", 24)))
                                if _arg("render", True) else [])
        if str(_arg("apply", False)).lower() not in ("0", "false", "no", "off"):
            new_rig = rig_build.build_armature(fitted, name=rig.name if rig else "Rig")
            rig_build.attach_mesh(mesh, new_rig)
            result["applied"] = new_rig.name
            result["bones"] = len(new_rig.data.bones)
    print("FIT_RIG_RESULT " + json.dumps(result, ensure_ascii=False))
    return result


if __name__ == "__main__" or _INJECTED:
    try:
        main()
    except Exception as e:                                  # noqa: BLE001
        import traceback
        print("FIT_RIG_ERROR " + json.dumps(
            {"ok": False, "error": repr(e), "trace": traceback.format_exc()[-1200:]},
            ensure_ascii=False))
