"""阶段一 · 图生 3D：提交 → 轮询 → 断点续传下载。

后端可插拔（任何图生 3D 服务都能接，不绑定厂商）
-----------------------------------------------
    workbuddy    WorkBuddy 内置通道（BUDDY_TOKEN 由宿主运行时下发，很短期，不能存盘）
    command      任意命令行工具：--cmd "tripo image2model --image {image} --out {out}"
    python       任意 Python 钩子：--hook my_gen.py:generate
    from-file    已经有模型，只做登记（--from-file old.glb）
    auto         自动挑：有 BUDDY_TOKEN 走 workbuddy，否则看 --hook / --cmd

为什么要单独一个脚本
--------------------
图生 3D 的图片要以 base64 走参数，Windows 命令行上限 32KB，直接 shell 传会截断。
这里在 Python 内部构造 argv，绕过命令行长度限制；下载必须支持断点续传，
几十 MB 的 GLB 一次 http 请求经常中途断掉。

用法
----
    # WorkBuddy 内置通道
    BUDDY_TOKEN=tk_xxx python stage1_generate.py ref/front.png --out model.glb

    # 只校验参数、不真发请求
    BUDDY_TOKEN=x python stage1_generate.py ref/front.png --out model.glb --dry-run

    # 跳过生成：已经有模型文件，只做登记
    python stage1_generate.py --from-file old.glb --out model.glb

    # 任意本地 / 云端 CLI（Tripo、Meshy、混元、自建服务都行）
    python stage1_generate.py ref/front.png --out model.glb \
        --backend command --cmd "tripo3d image --in {image} --out {out}"

    # 任意 Python 钩子（自己写 10 行调用 API）
    python stage1_generate.py ref/front.png --out model.glb \
        --backend python --hook my_gen.py:generate

输出
----
    model.glb / model.fbx（+ model.json 记录来源、面数、原始链接、预览图）
"""

import argparse
import base64
import glob
import json
import os
import shutil
import sys
import time
import urllib.request

def find_cloud_script(hint=None):
    """定位 buddy-cloud.py。

    不能写死安装路径：WorkBuddy 可能装在 C:/D:/任意盘，也可能换机器。
    优先级：参数 > 环境变量 > 常见安装位置（含跨盘 glob）。
    """
    if hint and os.path.isfile(hint):
        return hint
    env = os.environ.get("CHARPIPE_CLOUD_SCRIPT")
    if env and os.path.isfile(env):
        return env

    tail = os.path.join("resources", "app.asar.unpacked", "resources", "plugins",
                        "workbuddy-builtin", "skills", "buddy-multimodal-generation",
                        "scripts", "buddy-cloud.py")
    pats = [
        os.path.expanduser("~/.workbuddy/plugins/**/buddy-cloud.py"),
        os.path.expanduser("~/.workbuddy/**/buddy-cloud.py"),
        os.path.expanduser("~/Library/Application Support/WorkBuddy/" + tail),
        "/Applications/WorkBuddy.app/Contents/" + tail,
        "C:/Program Files/WorkBuddy/" + tail,
        "D:/LenovoSoftstore/Install/WorkBuddy/" + tail,
    ]
    # 跨盘扫一遍常见国产应用商店路径（Windows 盘符不固定）
    pats += ["%s:/LenovoSoftstore/Install/WorkBuddy/%s" % (d, tail)
             for d in "CDEFGHIJ"]
    pats += ["%s:/Program Files/WorkBuddy/%s" % (d, tail) for d in "CDEFGHIJ"]

    for p in pats:
        if os.path.isfile(p):
            return p
        for hit in glob.glob(p, recursive=True):
            return hit
    return None


def submit_workbuddy(image_path, faces=300000, model="3.1", fmt="FBX",
                     token=None, cloud_script=None, dry_run=False):
    """在进程内调用 buddy-cloud.py，把 base64 直接放进 argv"""
    if not token:
        sys.exit("缺少 token：设环境变量 BUDDY_TOKEN，或 --token-stdin 从标准输入读")
    script = find_cloud_script(cloud_script)
    if not script and not dry_run:
        sys.exit("找不到 buddy-cloud.py，用 --cloud-script 指定路径")

    b64 = base64.b64encode(open(image_path, "rb").read()).decode("ascii")
    argv = [script, "3d", "--image-base64", b64, "--enable-pbr",
            "--face-count", str(faces), "--model", model,
            "--result-format", fmt, "--token-stdin"]

    if dry_run:
        return {"dry_run": True, "script": script, "image": os.path.abspath(image_path),
                "b64_len": len(b64), "argv_without_image": [a if a != b64 else "<b64 %d 字符>" % len(b64)
                                                            for a in argv]}

    import io
    import runpy
    old_argv, old_stdin, old_stdout = sys.argv, sys.stdin, sys.stdout
    buf = io.StringIO()
    sys.argv = argv
    sys.stdin = io.StringIO(token)
    sys.stdout = buf
    try:
        runpy.run_path(script, run_name="__main__")
    finally:
        sys.argv, sys.stdin, sys.stdout = old_argv, old_stdin, old_stdout
    raw = buf.getvalue()
    i = raw.find("{")
    if i < 0:
        sys.exit("生成服务没有返回 JSON：\n" + raw[:800])
    return json.loads(raw[i:])


MODEL_EXTS = (".glb", ".gltf", ".fbx", ".obj", ".ply")


def _newest_model(directory, since):
    """目录里 since 之后新生成的模型文件（用于没写 {out} 的命令行工具）"""
    best = None
    if not os.path.isdir(directory):
        return None
    for name in os.listdir(directory):
        if not name.lower().endswith(MODEL_EXTS):
            continue
        p = os.path.join(directory, name)
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue
        if m + 1e-6 < since:
            continue
        if best is None or m > best[0]:
            best = (m, p)
    return best[1] if best else None


def _copy_result(src, out_path):
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    if os.path.abspath(src) != os.path.abspath(out_path):
        shutil.copyfile(src, out_path)


def run_command_backend(cmd_tpl, image_path, out_path, faces=300000, dry_run=False):
    """任意图生 3D 命令行工具：模板里的 {image} / {out} / {faces} 会被替换。

    没写 {out} 时，从输入图所在目录找最新生成的模型文件（适配只吃输入路径的 CLI）。
    """
    import subprocess
    import time

    image_abs = os.path.abspath(image_path)
    out_abs = os.path.abspath(out_path)
    cmd = (cmd_tpl.replace("{image}", image_abs)
                  .replace("{out}", out_abs)
                  .replace("{faces}", str(faces)))
    info = {"backend": "command", "cmd": cmd, "image": image_abs, "output": out_abs}
    if dry_run:
        info["dry_run"] = True
        return info

    os.makedirs(os.path.dirname(out_abs) or ".", exist_ok=True)
    started = time.time() - 2
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit("生成命令失败（退出码 %d）：\n%s\n%s"
                 % (r.returncode, (r.stdout or "")[-1200:], (r.stderr or "")[-1200:]))
    if "{out}" not in cmd_tpl or not os.path.exists(out_abs):
        found = (_newest_model(os.path.dirname(image_abs), started)
                 or _newest_model(os.getcwd(), started))
        if not found:
            sys.exit("命令执行成功，但找不到输出模型。请在 --cmd 里显式写 {out}。")
        _copy_result(found, out_abs)
        info["picked_from"] = found
    return info


def _load_hook(hook):
    """支持 'my_gen.py:generate' 与 'mypkg.my_gen:generate' 两种写法"""
    import importlib
    import importlib.util

    mod_part, _, fn_name = hook.partition(":")
    if not fn_name:
        sys.exit("--hook 需要写成 '文件或模块:函数名'，例如 my_gen.py:generate")
    if mod_part.endswith(".py") or os.sep in mod_part or "/" in mod_part:
        path = os.path.abspath(mod_part)
        if not os.path.isfile(path):
            sys.exit("找不到钩子文件：%s" % path)
        spec = importlib.util.spec_from_file_location("charpipe_hook", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    else:
        mod = importlib.import_module(mod_part)
    fn = getattr(mod, fn_name, None)
    if not callable(fn):
        sys.exit("钩子 %s 里没有可调用的 %s" % (mod_part, fn_name))
    return fn


def run_hook_backend(hook, image_path, out_path, faces=300000, dry_run=False):
    """任意 Python 钩子，契约：

        def generate(image, out, faces=300000, **kw):
            # 调你自己的云 API / 本地模型，把结果存到 out，
            # 或者返回 {"files": [路径]} / {"path": 路径} / 路径字符串
            return {"files": ["/tmp/raw.glb"]}

    返回的文件会自动搬到 out。这样接任何服务都只是 10 行胶水代码。
    """
    image_abs = os.path.abspath(image_path)
    out_abs = os.path.abspath(out_path)
    info = {"backend": "python", "hook": hook, "image": image_abs, "output": out_abs}
    if dry_run:
        info["dry_run"] = True
        return info

    fn = _load_hook(hook)
    os.makedirs(os.path.dirname(out_abs) or ".", exist_ok=True)
    res = fn(image=image_abs, out=out_abs, faces=faces)

    src = None
    if isinstance(res, str):
        src = res
    elif isinstance(res, dict):
        files = res.get("files") or res.get("paths") or []
        src = (files[0] if files else None) or res.get("file") or res.get("path")
    if src and os.path.isfile(src):
        _copy_result(src, out_abs)
    if not os.path.exists(out_abs):
        sys.exit("钩子没有产出 %s（返回值里也没有可用的文件路径）" % out_abs)
    info["result"] = res if isinstance(res, (dict, list)) else str(res)
    return info


def extract_files(result):
    """从返回体里挖出 ResultFile3Ds（不同后端字段位置不一样）"""
    node = result
    for key in ("raw_result", "result", "data"):
        if isinstance(node, dict) and key in node:
            node = node[key] or {}
    files = node.get("ResultFile3Ds") or node.get("result_files") or []
    return files


def download(url, out_path, tries=8, timeout=45):
    """断点续传：Range: bytes=pos-"""
    for k in range(tries):
        pos = os.path.getsize(out_path) if os.path.exists(out_path) else 0
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                   "Range": "bytes=%d-" % pos})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r, \
                    open(out_path, "ab" if pos else "wb") as f:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
            return os.path.getsize(out_path)
        except Exception as e:
            print("  第 %d 次下载中断（已 %d 字节）：%s" % (k + 1, pos, repr(e)[:90]), file=sys.stderr)
            time.sleep(2)
    raise RuntimeError("下载失败：%s" % url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image", nargs="?", help="正视图路径")
    ap.add_argument("--out", default="model.glb")
    ap.add_argument("--faces", type=int, default=300000)
    ap.add_argument("--model", default="3.1")
    ap.add_argument("--format", default="FBX", choices=["FBX", "GLB", "OBJ"])
    ap.add_argument("--backend", default="auto",
                    choices=["auto", "workbuddy", "command", "python", "from-file"])
    ap.add_argument("--cmd", default=None,
                    help="command 后端：任意生成命令，占位符 {image} {out} {faces}")
    ap.add_argument("--hook", default=None,
                    help="python 后端：'文件或模块:函数名'，函数签名为 generate(image, out, faces)")
    ap.add_argument("--token-stdin", action="store_true")
    ap.add_argument("--cloud-script", default=None)
    ap.add_argument("--from-file", default=None, help="跳过生成，登记已有模型")
    ap.add_argument("--preview", action="store_true", help="顺便下载预览图")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    backend = args.backend
    if args.from_file:
        backend = "from-file"
    elif backend == "auto":
        if args.hook:
            backend = "python"
        elif args.cmd:
            backend = "command"
        elif os.environ.get("BUDDY_TOKEN") or args.token_stdin:
            backend = "workbuddy"
        else:
            sys.exit("没有可用的生成后端。三选一：\n"
                     "  1) BUDDY_TOKEN=... 走内置通道\n"
                     "  2) --backend command --cmd \"<你的图生3D命令> {image} {out}\"\n"
                     "  3) --backend python --hook my_gen.py:generate\n"
                     "  （或者 --from-file 已有模型.glb 直接登记）")

    if backend == "from-file":
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        shutil.copyfile(args.from_file, args.out)
        meta = {"backend": "from-file", "source": os.path.abspath(args.from_file)}
    elif backend == "command":
        if not args.cmd:
            sys.exit("command 后端需要 --cmd，例如 --cmd \"tripo3d image --in {image} --out {out}\"")
        meta = run_command_backend(args.cmd, args.image, args.out,
                                   faces=args.faces, dry_run=args.dry_run)
    elif backend == "python":
        if not args.hook:
            sys.exit("python 后端需要 --hook，例如 --hook my_gen.py:generate")
        meta = run_hook_backend(args.hook, args.image, args.out,
                                faces=args.faces, dry_run=args.dry_run)
    else:
        token = os.environ.get("BUDDY_TOKEN") or (sys.stdin.readline().strip() if args.token_stdin else None)
        res = submit_workbuddy(args.image, args.faces, args.model, args.format,
                               token=token, cloud_script=args.cloud_script, dry_run=args.dry_run)
        if args.dry_run:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return
        files = extract_files(res)
        if not files:
            sys.exit("返回里没有模型文件：\n" + json.dumps(res, ensure_ascii=False)[:800])

        want = args.format.upper()
        pick = next((f for f in files if (f.get("Type") or "").upper() == want), files[0])
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        size = download(pick["Url"], args.out)
        meta = {"backend": "workbuddy", "type": pick.get("Type"),
                "url": pick["Url"], "bytes": size,
                "all_files": [f.get("Type") for f in files]}
        if args.preview:
            pv = next((f.get("PreviewImageUrl") for f in files if f.get("PreviewImageUrl")), None)
            if pv:
                pp = os.path.splitext(args.out)[0] + "_preview.png"
                download(pv, pp)
                meta["preview"] = os.path.abspath(pp)

    if args.dry_run and not os.path.exists(args.out):
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return

    meta["output"] = os.path.abspath(args.out)
    meta["bytes"] = os.path.getsize(args.out)
    mp = os.path.splitext(args.out)[0] + ".json"
    with open(mp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
