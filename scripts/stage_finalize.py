"""阶段三收尾：把已绑骨 / 带动画的成品按约定放进 02_final，并写清单 + 预览 gif。

通过桥执行：
    python blender_bridge.py run scripts/stage_finalize.py '{"character":"girl","source_image":"...front.png"}'

参数（PARAMS）
--------------
    character          角色名，决定文件名前缀
    source_image       参考图绝对路径（写进清单）
    generator          生成器标识，默认按 stage1 记录的生成器
    known_issues       list 或 "a|b" 字符串
    notes              任意补充
    gif                是否出预览 gif，默认 true
    frames_per_action  每个动作采样帧数，默认 6
    python_exe         用来跑 frames_to_gif.py 的系统 Python（Blender 自带 Python 没有 Pillow）

做的事
------
1. 找骨架与网格，统计 action
2. 压 metallic=0 / roughness=0.62
3. 导出内嵌贴图的 GLB 到 02_final
4. 渲染关键帧 → 合成 gif → 一起放 02_final
5. 写同名 .json 清单（has_rig / has_anim 自动置位）

不碰 03_archive（handoff 会拒绝写入）。
"""

import json
import math
import os
import subprocess
import sys

import bpy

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


HERE = _scripts_dir()
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import handoff  # noqa: E402
import ctx      # noqa: E402


def _arg(name, default=None):
    if name in PARAMS:
        return PARAMS[name]
    flag = "--" + name.replace("_", "-")
    if flag in sys.argv:
        return sys.argv[sys.argv.index(flag) + 1]
    return default


def _issues(v):
    if not v:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [s.strip() for s in str(v).replace("；", "|").replace(";", "|").split("|") if s.strip()]


def find_rig_mesh():
    rig = next((o for o in bpy.data.objects if o.type == "ARMATURE"), None)
    mesh = None
    if rig:
        for o in bpy.data.objects:
            if o.type == "MESH" and any(m.type == "ARMATURE" and m.object == rig for m in o.modifiers):
                mesh = o
                break
    if mesh is None:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        mesh = max(meshes, key=lambda o: len(o.data.vertices)) if meshes else None
    return rig, mesh


def usable_actions(rig):
    """排除备份动作（*_old / *_prev / *_v2 / *PROTECTED）"""
    bad = ("_old", "_prev", "_v2", "_v3", "_v4", "_v5", "PROTECTED")
    acts = []
    for a in bpy.data.actions:
        n = a.name
        if any(b in n for b in bad):
            continue
        r = a.frame_range
        if r[1] - r[0] < 1:
            continue
        acts.append(a)
    order = {"idle": 0, "walk": 1, "run": 2, "attack": 3}
    acts.sort(key=lambda a: (order.get(a.name.lower(), 9), a.name))
    return acts


def stash_nla(rig, acts):
    """把要导出的动作各搭一条 NLA 轨道。

    glTF 的 ACTIONS 模式会导出 bpy.data.actions 里**所有**动作 —— 迭代过的工程里
    常留着几十个 *_prev 备份，下游会收到一长串垃圾动画。NLA_TRACKS 模式只认轨道。
    """
    ad = rig.animation_data_create()
    prev_action = ad.action
    made = []
    for act in acts:
        tr = ad.nla_tracks.new()
        tr.name = act.name
        st = tr.strips.new(act.name, int(act.frame_range[0]), act)
        st.name = act.name
        made.append(tr)
    ad.action = None
    return ad, made, prev_action


def unstash_nla(ad, made, prev_action):
    for tr in made:
        try:
            ad.nla_tracks.remove(tr)
        except Exception:
            pass
    try:
        ad.action = prev_action
    except Exception:
        pass


def world_height(mesh):
    if not mesh:
        return None
    mw = mesh.matrix_world
    zs = [(mw @ v.co).z for v in mesh.data.vertices]
    return round(max(zs) - min(zs), 3) if zs else None


def prep_render(H):
    """预览渲染的最低配置：EEVEE + Standard + 一台正交 3/4 相机 + 两盏灯"""
    sc = bpy.context.scene
    sc.render.resolution_x, sc.render.resolution_y = 540, 640
    try:
        sc.eevee.taa_render_samples = 24
    except Exception:
        pass
    try:
        sc.view_settings.view_transform = "Standard"
        sc.view_settings.exposure = 0.2
    except Exception:
        pass

    cam = bpy.data.objects.get("StageCam") or next((o for o in bpy.data.objects if o.type == "CAMERA"), None)
    if cam is None:
        cam = bpy.data.objects.new("StageCam", bpy.data.cameras.new("StageCam"))
        sc.collection.objects.link(cam)
    cam.data.type = "ORTHO"
    cam.data.ortho_scale = H * 1.55
    cam.location = (1.9 * H, -2.3 * H, 0.60 * H)
    cam.rotation_euler = (math.radians(84), 0, math.radians(40))
    sc.camera = cam

    if not any(o.type == "LIGHT" for o in bpy.data.objects):
        for name, pos, energy, size in (("Key", (-1.6, -1.9, 1.9), 6.0 * (H / 0.28) ** 2, 2.2),
                                        ("Fill", (1.9, -1.5, 1.1), 2.4 * (H / 0.28) ** 2, 2.6)):
            data = bpy.data.lights.new(name, type="AREA")
            data.energy = energy
            data.size = size
            ob = bpy.data.objects.new(name, data)
            sc.collection.objects.link(ob)
            ob.location = (pos[0] * H, pos[1] * H, pos[2] * H)
            from mathutils import Vector
            d = Vector((0, 0, H * 0.5)) - ob.location
            ob.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    return cam


def render_preview(rig, acts, H, frames_dir, per_action=6):
    os.makedirs(frames_dir, exist_ok=True)
    sc = bpy.context.scene
    prep_render(H)
    n = 0
    for act in acts:
        rig.animation_data_create()
        rig.animation_data.action = act
        f0, f1 = int(act.frame_range[0]), int(act.frame_range[1])
        span = max(1, f1 - f0)
        for i in range(per_action):
            f = f0 + int(round(span * i / float(per_action)))
            sc.frame_set(f)
            sc.render.filepath = os.path.join(frames_dir, "%s_%02d.png" % (act.name, i))
            with ctx.ov():
                bpy.ops.render.render(write_still=True)
            n += 1
    return n


def main():
    if _arg("handoff_root"):
        handoff.set_root(_arg("handoff_root"))
    rig, mesh = find_rig_mesh()
    if not mesh:
        raise RuntimeError("场景里没有网格，无法导出成品")
    H = world_height(mesh) or 1.0
    acts = usable_actions(rig)
    has_rig = rig is not None
    has_anim = bool(acts) and has_rig

    character = _arg("character") or mesh.name.split(".")[0]
    frames_dir = _arg("work") or os.path.join(os.path.dirname(bpy.data.filepath) or ".", "_preview_frames")
    frames_dir = os.path.abspath(os.path.join(frames_dir, "frames"))

    handoff.normalize_materials([mesh])

    # ---- 预览 gif
    gif_path = None
    do_gif = str(_arg("gif", "true")).lower() not in ("0", "false", "no", "off")
    if do_gif and has_anim:
        per = int(_arg("frames_per_action") or 6)
        try:
            n = render_preview(rig, acts, H, frames_dir, per)
            gif_out = os.path.join(frames_dir, "preview.gif")
            py = _arg("python_exe") or sys.executable
            script = os.path.join(HERE, "frames_to_gif.py")
            subprocess.run([py, script, frames_dir, gif_out, "--duration", "70", "--size", "420"],
                           check=True, capture_output=True, timeout=180)
            gif_path = gif_out
        except Exception as e:
            print("PREVIEW_GIF_SKIPPED " + json.dumps({"error": repr(e)}, ensure_ascii=False))
            gif_path = None

    manifest = handoff.build_manifest(
        character=character,
        source_image=_arg("source_image") or "",
        generator=_arg("generator") or "image-to-3d",
        face_count=len(mesh.data.polygons),
        fmt="GLB",
        has_pbr=True,
        has_rig=has_rig,
        has_anim=has_anim,
        estimated_height_m=H,
        known_issues=_issues(_arg("known_issues")),
        notes=_arg("notes") or ("已绑骨" + ("，含 %d 套动画" % len(acts) if acts else "")),
    )

    objects = [mesh] + ([rig] if rig else [])
    base = os.path.splitext(handoff.make_name(character, "glb"))[0]

    ad = made = prev = None
    if has_anim:
        ad, made, prev = stash_nla(rig, acts)
    try:
        rec = handoff.deliver("final", base, objects, manifest, preview=gif_path,
                              animation_mode="NLA_TRACKS")
    finally:
        if ad is not None:
            unstash_nla(ad, made, prev)
    rec.pop("manifest_data", None)

    out = {
        "ok": True,
        "has_rig": has_rig,
        "has_anim": has_anim,
        "actions": [a.name for a in acts],
        "bones": len(rig.data.bones) if rig else 0,
        "height_m": H,
        "handoff": rec,
    }
    print("STAGE_FINALIZE_RESULT " + json.dumps(out, ensure_ascii=False))


if __name__ == "__main__" or True:
    try:
        main()
    except Exception as e:
        import traceback
        print("STAGE_FINALIZE_ERROR " + json.dumps(
            {"ok": False, "error": repr(e), "trace": traceback.format_exc()[-1200:]},
            ensure_ascii=False))
