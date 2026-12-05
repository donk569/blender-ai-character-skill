"""产物交接：把模型 / 成品按约定命名放进交接目录，并写同名 .json 清单。

交接根目录**不写死**，按下面优先级解析（换机器、换盘、换用户都不用改代码）：

    1. 调用方显式指定     handoff.set_root("D:/assets/characters")
    2. 环境变量           CHARPIPE_HANDOFF_ROOT=/path/to/handoff
    3. 默认值             ~/charpipe_out

目录结构固定（下游按这个约定取件）：

    <root>/01_model/    ← 未绑骨的底模
    <root>/02_final/    ← 已绑骨 / 带动画的成品（glb + 预览 gif）
    <root>/03_archive/  ← **只读**：本模块拒绝写入、拒绝删除

文件命名：`<角色名>_<yyyymmdd_HHMM>.<ext>`，旁边必须有同名 `.json`。

    <root>/01_model/girl_20261106_2310.glb
    <root>/01_model/girl_20261106_2310.json
"""

import datetime
import json
import os
import re

DEFAULT_ROOT = os.path.join(os.path.expanduser("~"), "charpipe_out")
SUBDIR = {
    "model": "01_model",
    "final": "02_final",
    "archive": "03_archive",
}

_ROOT = None

MANIFEST_FIELDS = (
    "character", "created_at", "source_image", "generator", "face_count",
    "format", "has_pbr", "has_rig", "has_anim", "estimated_height_m",
    "known_issues", "notes",
)


# --------------------------------------------------------------------- 目录
def set_root(path):
    """运行期指定交接根目录；传 None 恢复默认解析顺序"""
    global _ROOT
    _ROOT = os.path.abspath(os.path.expanduser(path)) if path else None
    return root()


def root():
    """交接根目录：set_root() > CHARPIPE_HANDOFF_ROOT > ~/charpipe_out"""
    if _ROOT:
        return _ROOT
    env = os.environ.get("CHARPIPE_HANDOFF_ROOT")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.abspath(DEFAULT_ROOT)


def target_dir(kind):
    if kind not in SUBDIR:
        raise ValueError("未知交接类型：%s（可选 %s）" % (kind, list(SUBDIR)))
    if kind == "archive":
        # 03_archive 由下游管理，这里只允许读路径，不允许写入
        raise PermissionError("03_archive 是只读目录，本流水线不写入、不删除")
    d = os.path.join(root(), SUBDIR[kind])
    os.makedirs(d, exist_ok=True)
    return d


def guard(path):
    """任何写入前的最后一道检查：绝不落进 03_archive"""
    p = os.path.abspath(path)
    archive = os.path.abspath(os.path.join(root(), SUBDIR["archive"]))
    if p == archive or p.startswith(archive + os.sep):
        raise PermissionError("拒绝写入 03_archive：%s" % p)
    return p


# --------------------------------------------------------------------- 命名
def _safe(name):
    """文件名安全化：保留中日韩字符与字母数字，其它替换成下划线（中文角色名可直接用）"""
    s = re.sub(r"[^\w.-]+", "_", (name or "character").strip(), flags=re.UNICODE)
    return s.strip("._-") or "character"


def stamp(when=None):
    dt = when or datetime.datetime.now()
    return dt.strftime("%Y%m%d_%H%M")


def make_name(character, ext, when=None):
    return "%s_%s.%s" % (_safe(character), stamp(when), ext.lstrip("."))


def unique_path(directory, filename):
    """同分钟重复生成时追加 _2 / _3，不覆盖已有文件"""
    directory = guard(directory)
    base, ext = os.path.splitext(filename)
    path = os.path.join(directory, filename)
    k = 2
    while os.path.exists(path):
        path = os.path.join(directory, "%s_%d%s" % (base, k, ext))
        k += 1
    return guard(path)


# --------------------------------------------------------------------- 清单
def build_manifest(character, source_image="", generator="image-to-3d",
                   face_count=0, fmt="GLB", has_pbr=True, has_rig=False,
                   has_anim=False, estimated_height_m=None,
                   known_issues=None, notes="", when=None):
    dt = when or datetime.datetime.now().astimezone()
    return {
        "character": _safe(character),
        "created_at": dt.isoformat(timespec="seconds"),
        "source_image": source_image or "",
        "generator": generator,
        "face_count": int(face_count or 0),
        "format": (fmt or "GLB").upper(),
        "has_pbr": bool(has_pbr),
        "has_rig": bool(has_rig),
        "has_anim": bool(has_anim),
        "estimated_height_m": round(float(estimated_height_m), 3) if estimated_height_m else None,
        "known_issues": list(known_issues or []),
        "notes": notes or "",
    }


def write_manifest(asset_path, data):
    """在资产旁边写同名 .json（字段顺序固定，方便下游解析）"""
    asset_path = guard(asset_path)
    out = dict((k, data.get(k)) for k in MANIFEST_FIELDS)
    json_path = os.path.splitext(asset_path)[0] + ".json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return json_path


# --------------------------------------------------------------------- 材质
def normalize_materials(objects, metallic=0.0, roughness=0.62):
    """导出前把 metallic/roughness 压到约定值。

    GLB 里这两项常是打包贴图，下游按 metallic=1 渲染会变成铬金属人。
    这里断开贴图链接并写死数值 —— 只动这两个输入，不碰 base color。
    """
    touched = []
    for obj in objects:
        for slot in getattr(obj, "material_slots", []):
            mat = slot.material
            if not mat or not mat.use_nodes:
                continue
            bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if not bsdf:
                continue
            for key, val in (("Metallic", metallic), ("Roughness", roughness)):
                inp = bsdf.inputs.get(key)
                if not inp:
                    continue
                for link in list(inp.links):
                    mat.node_tree.nodes.id_data.links.remove(link)
                try:
                    inp.default_value = val
                except TypeError:
                    pass
            mat.use_backface_culling = False
            touched.append(mat.name)
    return touched


# --------------------------------------------------------------------- 导出
def _supported(keys):
    try:
        import bpy
        return set(bpy.ops.export_scene.gltf.get_rna_type().properties.keys())
    except Exception:
        return set(keys)


def export_glb(path, objects, animations=False, apply_modifiers=True, animation_mode="ACTIONS"):
    """导出内嵌贴图的 GLB。参数按 Blender 版本能力自动裁剪。"""
    import bpy
    try:
        import ctx
    except ImportError:
        from . import ctx  # type: ignore

    path = guard(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    vl = ctx.view_layer()
    for o in bpy.data.objects:
        try:
            o.select_set(False)
        except Exception:
            pass
    picked = [o for o in objects if o and o.name in bpy.data.objects]
    for o in picked:
        o.select_set(True)
    if picked:
        vl.objects.active = picked[0]

    kwargs = {
        "filepath": path,
        "export_format": "GLB",          # 内嵌贴图，不额外产出 .bin/.png
        "use_selection": True,
        "export_materials": "EXPORT",
        "export_image_format": "AUTO",
        "export_yup": True,
        "export_animations": bool(animations),
    }
    if animations:
        # ACTIONS 模式会把 bpy.data 里所有 action 都导出（含 *_prev 备份动作），
        # 下游会拿到几十条垃圾动画。用 NLA_TRACKS：只导出预先搭好的 NLA 轨道。
        kwargs.update({"export_animation_mode": animation_mode,
                       "export_bake_animation": True})
    elif apply_modifiers:
        kwargs["export_apply"] = True

    supported = _supported(kwargs.keys())
    kwargs = dict((k, v) for k, v in kwargs.items() if k in supported or k == "filepath")

    with ctx.ov(active=picked[0] if picked else None, objects=picked):
        bpy.ops.export_scene.gltf(**kwargs)

    if not os.path.exists(path):
        raise RuntimeError("GLB 导出失败：%s" % path)
    return path


# --------------------------------------------------------------------- 组合
def deliver(kind, base_name, objects, manifest, preview=None, animation_mode="ACTIONS"):
    """导出 GLB + 写清单（+ 可选预览 gif）。返回交接记录。"""
    d = target_dir(kind)
    glb_path = unique_path(d, base_name + ".glb")
    real_base = os.path.splitext(os.path.basename(glb_path))[0]

    export_glb(glb_path, objects, animations=bool(manifest.get("has_anim")),
               animation_mode=animation_mode)

    record = {
        "glb": glb_path,
        "glb_name": os.path.basename(glb_path),
        "dir": d,
    }

    if preview and os.path.exists(preview):
        gif_path = unique_path(d, real_base + ".gif")
        with open(preview, "rb") as src, open(gif_path, "wb") as dst:
            dst.write(src.read())
        record["gif"] = gif_path
        record["gif_name"] = os.path.basename(gif_path)

    m = dict(manifest)
    m["format"] = "GLB"
    record["manifest"] = write_manifest(glb_path, m)
    record["manifest_data"] = dict((k, m.get(k)) for k in MANIFEST_FIELDS)
    return record


def describe(record):
    """给对话用的一行摘要"""
    line = "%s → %s" % (record.get("glb_name"), record.get("glb"))
    if record.get("gif"):
        line += "\n%s → %s" % (record["gif_name"], record["gif"])
    if record.get("manifest"):
        line += "\n清单 → %s" % record["manifest"]
    return line
