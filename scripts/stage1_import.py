"""阶段一 · 在 Blender 里收尾：导入 → 归一化尺寸 → 修材质 → 布光 → 渲染四视图。

通过桥执行（推荐）
------------------
    python blender_bridge.py run scripts/stage1_import.py '{"glb":"D:/x/model.glb","height":1.68}'

参数（PARAMS）
--------------
    glb        必填，模型路径（glb / gltf / fbx / obj）
    height     目标身高（米）。不给就用实测高度
    out        渲染输出目录，默认 <模型目录>/renders
    blend      另存的 .blend 路径，默认 <模型目录>/model.blend
    samples    渲染采样，默认 48

为什么这几步必须做
------------------
1. **必须归一化尺寸**：图生 3D 出来的尺度是随机的（0.3m 到 3m 都见过）。
2. **必须修材质**：GLB 里 metallic/roughness 是打包贴图，Blender 解释后金属度接近 1，
   渲染出来是铬金属人。断开贴图、metallic=0、roughness≈0.62 才正常。
3. **必须烘焙变换**：不烘焙的话后面挂骨架会整体错位（骨骼是世界坐标，
   Armature 修改器在局部空间生效）。
4. **灯光要按尺寸重算**：小模型用大能量会全白，大模型用小能量会全黑。
"""

import json
import math
import os
import sys

import bpy
from mathutils import Matrix, Vector

PARAMS = globals().get("PARAMS") or {}


def _scripts_dir():
    """bridge 通过 exec 执行时没有 __file__，按三路兜底定位脚本目录"""
    d = globals().get("SCRIPTS_DIR")
    if d and os.path.isdir(d):
        return d
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        pass
    for p in sys.path:
        if os.path.isfile(os.path.join(p, "handoff.py")):
            return p
    return os.getcwd()


SCRIPTS_DIR = _scripts_dir()
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)


def _arg(name, default=None):
    if name in PARAMS:
        return PARAMS[name]
    flag = "--" + name.replace("_", "-")
    if flag in sys.argv:
        return sys.argv[sys.argv.index(flag) + 1]
    return default


def _view_layer():
    win = getattr(bpy.context, "window", None)
    if win is not None and getattr(win, "view_layer", None) is not None:
        return win.view_layer
    vl = getattr(bpy.context, "view_layer", None)
    return vl or bpy.context.scene.view_layers[0]


def _enter_edit(active):
    vl = _view_layer()
    vl.objects.active = active
    try:
        active.select_set(True)
    except Exception:
        pass
    if bpy.context.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except RuntimeError:
            pass


def clear_scene(keep_cameras=False):
    for o in list(bpy.data.objects):
        if keep_cameras and o.type in ("CAMERA", "LIGHT"):
            continue
        bpy.data.objects.remove(o, do_unlink=True)


def import_model(path):
    ext = os.path.splitext(path)[1].lower()
    before = set(bpy.data.objects)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext in (".obj",):
        try:
            bpy.ops.wm.obj_import(filepath=path)
        except AttributeError:
            bpy.ops.import_scene.obj(filepath=path)
    else:
        raise ValueError("不支持的格式：%s" % ext)
    new = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    if not new:
        raise RuntimeError("导入后没有网格对象")
    return new


def join_meshes(meshes):
    if len(meshes) == 1:
        return meshes[0]
    big = max(meshes, key=lambda o: len(o.data.vertices))
    _enter_edit(big)
    for o in meshes:
        o.select_set(True)
    _view_layer().objects.active = big
    try:
        bpy.ops.object.join()
    except RuntimeError:
        pass
    return big


def normalize(mesh_obj, target_height=None):
    """把对象变换烘进数据，再缩放到目标身高、水平居中、脚底贴 0"""
    mw = mesh_obj.matrix_world.copy()
    mesh_obj.data.transform(mw)
    mesh_obj.matrix_world = Matrix.Identity(4)

    co = [Vector(v.co) for v in mesh_obj.data.vertices]
    xs = [c.x for c in co]
    ys = [c.y for c in co]
    zs = [c.z for c in co]
    h = max(zs) - min(zs) or 1.0
    s = (target_height / h) if target_height else 1.0
    cx = (max(xs) + min(xs)) / 2.0
    cy = (max(ys) + min(ys)) / 2.0
    z0 = min(zs)

    M = Matrix.Diagonal((s, s, s, 1.0)) @ Matrix.Translation((-cx, -cy, -z0))
    mesh_obj.data.transform(M)
    mesh_obj.data.update()
    return {"scale": s, "origin_height": h, "height": h * s, "center": [cx, cy, z0]}


def fix_materials(mesh_obj):
    """断开 metallic/roughness 贴图，压掉 GLB 自带的金属感"""
    touched = []
    for slot in mesh_obj.material_slots:
        mat = slot.material
        if not mat:
            continue
        if not mat.use_nodes:
            mat.use_nodes = True
        bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if not bsdf:
            continue
        for key, val in (("Metallic", 0.0), ("Roughness", 0.62)):
            inp = bsdf.inputs.get(key)
            if not inp:
                continue
            for link in list(inp.links):
                mat.node_tree.links.remove(link)
            try:
                inp.default_value = val
            except TypeError:
                pass
        base = bsdf.inputs.get("Base Color")
        if base:
            for link in base.links:
                img = getattr(link.from_node, "image", None)
                if img and img.colorspace_settings.name != "sRGB":
                    img.colorspace_settings.name = "sRGB"
        mat.use_backface_culling = False
        touched.append(mat.name)
    return touched


def setup_world(scene, strength=0.45, color=(0.94, 0.94, 0.96)):
    if scene.world is None:
        scene.world = bpy.data.worlds.new("StageWorld")
    w = scene.world
    if not w.use_nodes:
        w.use_nodes = True
    # 中文界面下节点名不是 "Background"，必须按 type 找
    bg = next((n for n in w.node_tree.nodes if n.type == "BACKGROUND"), None)
    if bg:
        bg.inputs[0].default_value = (*color, 1.0)
        bg.inputs[1].default_value = strength
    return bool(bg)


def setup_lights(H, scene):
    """灯光能量按身高平方缩放：0.28m 用 4W，1.68m 用约 130W"""
    base = 6.0 * (H / 0.28) ** 2
    specs = [
        ("Key", (-1.6, -1.9, 1.9), base, 2.2, (1.0, 0.97, 0.94)),
        ("Fill", (1.9, -1.5, 1.1), base * 0.40, 2.6, (0.72, 0.82, 1.0)),
        ("Rim", (1.2, 1.8, 1.7), base * 0.85, 2.0, (0.62, 0.86, 1.0)),
        ("Top", (0.0, 0.3, 2.6), base * 0.22, 1.8, (0.9, 0.92, 1.0)),
    ]
    made = []
    for name, pos, energy, size, color in specs:
        old = bpy.data.objects.get(name)
        if old:
            bpy.data.objects.remove(old, do_unlink=True)
        data = bpy.data.lights.new(name, type="AREA")
        data.energy = energy
        data.size = size
        data.color = color
        ob = bpy.data.objects.new(name, data)
        scene.collection.objects.link(ob)
        ob.location = (pos[0] * H, pos[1] * H, pos[2] * H)
        d = Vector((0, 0, H * 0.5)) - ob.location
        ob.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
        made.append(name)
    return made


def setup_camera(H, fwd=-1):
    cam = bpy.data.objects.get("StageCam")
    if cam is None:
        data = bpy.data.cameras.new("StageCam")
        cam = bpy.data.objects.new("StageCam", data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data.type = "ORTHO"
    bpy.context.scene.camera = cam
    return cam


# (名称, 相机位置(按身高倍数), 旋转角度, 正交视野(按身高倍数))
VIEWS = (
    ("front", (0.0, -2.6, 0.52), (90, 0, 0), 1.30),
    ("side", (2.6, 0.0, 0.52), (90, 0, 90), 1.30),
    ("back", (0.0, 2.6, 0.52), (90, 0, 180), 1.30),
    ("three_quarter", (1.9, -2.3, 0.58), (84, 0, 40), 1.55),
)


def render_views(scene, cam, H, out_dir, fwd=-1, samples=48, face=True):
    os.makedirs(out_dir, exist_ok=True)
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
        scene.view_settings.view_transform = "Standard"   # AgX 会把霓虹冲成白
        scene.view_settings.look = "None"
        scene.view_settings.exposure = 0.25
    except Exception:
        pass

    # VIEWS 的坐标是按「角色朝 -Y」写的；朝 +Y 时绕 Z 镜像
    ys = 1.0 if fwd < 0 else -1.0
    out = []
    for name, pos, rot, sc in VIEWS:
        cam.location = (pos[0] * H * ys, pos[1] * H * ys, pos[2] * H)
        zrot = rot[2] if fwd < 0 else 180 - rot[2]
        cam.rotation_euler = (math.radians(rot[0]), math.radians(rot[1]), math.radians(zrot))
        cam.data.ortho_scale = H * sc
        path = os.path.join(out_dir, name + ".png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        out.append(path)

    if face:
        cam.location = (0.0, -2.0 * H * ys, 0.90 * H)
        cam.rotation_euler = (math.radians(90), 0, 0 if fwd < 0 else math.radians(180))
        cam.data.ortho_scale = H * 0.30
        path = os.path.join(out_dir, "face.png")
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        out.append(path)
    return out


def _detect_forward(mesh_obj):
    """贴地体型（肚子也是接触块）的脚判据会失效，可用 forward 参数强制"""
    forced = _arg("forward")
    if forced:
        return (-1 if str(forced).strip().lower() in ("-y", "ny", "-1", "front_neg") else 1), None
    try:
        import measure
        m = measure.measure(mesh_obj)
        return int(m["forward_sign"]), m
    except Exception:
        return -1, None


def _issues(v):
    """known_issues 允许 list 或 "a|b" 字符串"""
    if not v:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [s.strip() for s in str(v).replace("；", "|").replace(";", "|").split("|") if s.strip()]


def _handoff_model(mesh, H, glb):
    """把底模按约定放进交接目录 01_model，并写同名清单"""
    import handoff as H_

    if _arg("handoff_root"):
        H_.set_root(_arg("handoff_root"))
    character = _arg("character") or os.path.splitext(os.path.basename(glb))[0]
    H_.normalize_materials([mesh])          # 导出前再压一次 metallic/roughness

    manifest = H_.build_manifest(
        character=character,
        source_image=_arg("source_image") or "",
        generator=_arg("generator") or "image-to-3d",
        face_count=len(mesh.data.polygons),
        fmt="GLB",
        has_pbr=True,
        has_rig=False,
        has_anim=False,
        estimated_height_m=H,
        known_issues=_issues(_arg("known_issues")),
        notes=_arg("notes") or "底模，未绑骨",
    )
    base = os.path.splitext(H_.make_name(character, "glb"))[0]
    rec = H_.deliver("model", base, [mesh], manifest)
    rec.pop("manifest_data", None)
    return rec


def main():
    glb = _arg("glb") or _arg("model")
    if not glb:
        raise SystemExit("缺少 glb 参数：PARAMS 里给 {'glb': '路径'}")
    glb = os.path.abspath(glb)
    base_dir = os.path.dirname(glb)
    out_dir = os.path.abspath(_arg("out") or os.path.join(base_dir, "renders"))
    blend_path = os.path.abspath(_arg("blend") or os.path.join(base_dir, "model.blend"))
    target_h = _arg("height")
    target_h = float(target_h) if target_h else None
    samples = int(_arg("samples") or 48)
    do_handoff = str(_arg("handoff", "true")).lower() not in ("0", "false", "no", "off")
    do_render = str(_arg("render", "true")).lower() not in ("0", "false", "no", "off")

    scene = bpy.context.scene
    clear_scene(keep_cameras=False)
    meshes = import_model(glb)
    mesh = join_meshes(meshes)
    mesh.name = "CharacterMesh"

    norm = normalize(mesh, target_h)
    H = norm["height"]
    mats = fix_materials(mesh)
    world_ok = setup_world(scene)
    lights = setup_lights(H, scene)
    fwd, meas = _detect_forward(mesh)
    cam = setup_camera(H, fwd)
    renders = render_views(scene, cam, H, out_dir, fwd=fwd, samples=samples) if do_render else []

    os.makedirs(os.path.dirname(blend_path) or ".", exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=blend_path)

    record = None
    if do_handoff:
        record = _handoff_model(mesh, H, glb)

    summary = {
        "ok": True,
        "mesh": mesh.name,
        "verts": len(mesh.data.vertices),
        "tris": len(mesh.data.polygons),
        "materials": mats,
        "height_m": round(H, 4),
        "normalize": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in norm.items()},
        "forward_sign": fwd,
        "light_energy_base_w": round(6.0 * (H / 0.28) ** 2, 1),
        "world_background_node": world_ok,
        "renders": renders,
        "blend": blend_path,
        "handoff": record,
        "next": "看四视图确认像不像，然后跑阶段二绑骨",
    }
    if meas:
        summary["measure"] = {"crotch": round(meas["crotch"], 3),
                              "forward_detect": meas["forward_detect"]}
    print("STAGE1_IMPORT_RESULT " + json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__" or True:
    try:
        main()
    except Exception as e:
        import traceback
        print("STAGE1_IMPORT_ERROR " + json.dumps(
            {"ok": False, "error": repr(e), "trace": traceback.format_exc()[-1200:]},
            ensure_ascii=False))
