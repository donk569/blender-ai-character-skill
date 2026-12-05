"""阶段一一键入口：角色图 → 切图 → 图生 3D → 导入 Blender → 渲染四视图。

三方都能换：角色是什么、用哪家图生 3D、产物放哪里，全部由参数决定。

用法
----
    # 完整跑（BUDDY_TOKEN 由 WorkBuddy 运行时下发，短期有效）
    BUDDY_TOKEN=tk_xxx python run_stage1.py 三视图.png --height 1.68 --name girl

    # 任意图生 3D CLI（Tripo / Meshy / 混元 / 自建服务）
    python run_stage1.py 三视图.png --name hero --height 1.8 \
        --backend command --cmd "tripo3d image --in {image} --out {out}"

    # 任意 Python 钩子（自己写胶水代码调云 API）
    python run_stage1.py 三视图.png --hook my_gen.py:generate

    # 只切图 + 等你自己放模型（不碰云端）
    python run_stage1.py 三视图.png --skip-generate

    # 已经有模型，只做导入和渲染
    python run_stage1.py 三视图.png --model 已有.glb --height 1.68

    # 干跑：只切图、校验 3D 参数，不提交
    BUDDY_TOKEN=x python run_stage1.py 三视图.png --dry-run

产物
----
    <work>/ref/front.png  side.png  back.png  cut_report.json
    <work>/model.glb  model.json
    <work>/renders/front.png  side.png  back.png  three_quarter.png  face.png
    <work>/model.blend
    交接目录（默认 ~/charpipe_out，可用 --handoff-root 改）/01_model/

跑完必须停下来给人看四视图 —— 这是阶段一的卡点。
"""

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def run(cmd, **kw):
    print("\n$ " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **kw)
    tail = (r.stdout or "")[-1500:]
    if tail.strip():
        print(tail)
    if r.returncode != 0:
        print((r.stderr or "")[-1500:], file=sys.stderr)
        raise SystemExit("命令失败：%s" % " ".join(cmd))
    return r.stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image", help="三视图合成图，或单张图")
    ap.add_argument("--work", default=None, help="工作目录，默认 ./char_<name>")
    ap.add_argument("--name", default="char")
    ap.add_argument("--height", type=float, default=None, help="目标身高(米)")
    ap.add_argument("--model", default=None, help="已有模型，跳过生成")
    ap.add_argument("--skip-generate", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--backend", default="auto",
                    choices=["auto", "workbuddy", "command", "python"])
    ap.add_argument("--cmd", default=None, help="command 后端命令模板，{image} {out} {faces}")
    ap.add_argument("--hook", default=None, help="python 后端钩子，形如 my_gen.py:generate")
    ap.add_argument("--handoff-root", default=None,
                    help="交接根目录，默认 ~/charpipe_out（也可用 CHARPIPE_HANDOFF_ROOT）")
    ap.add_argument("--no-handoff", action="store_true", help="只出渲染，不进交接目录")
    ap.add_argument("--samples", type=int, default=48)
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args()

    work = os.path.abspath(args.work or os.path.join(".", "char_" + args.name))
    ref = os.path.join(work, "ref")
    os.makedirs(work, exist_ok=True)
    py = args.python

    # 交接目录：命令行参数优先，其次环境变量，脚本里再兜底
    if args.handoff_root:
        os.environ["CHARPIPE_HANDOFF_ROOT"] = os.path.abspath(args.handoff_root)

    # ---- 1) 切图
    run([py, os.path.join(HERE, "stage1_cut.py"), os.path.abspath(args.image), "--out", ref])
    cut = json.load(open(os.path.join(ref, "cut_report.json"), encoding="utf-8"))
    front = next(v["path"] for v in cut["views"] if v["name"] == "front")

    # ---- 2) 图生 3D
    glb = args.model and os.path.abspath(args.model)
    if not glb and not args.skip_generate:
        gcmd = [py, os.path.join(HERE, "stage1_generate.py"), front,
                "--out", os.path.join(work, "model.glb"), "--preview",
                "--backend", args.backend]
        for flag, val in (("--cmd", args.cmd), ("--hook", args.hook)):
            if val:
                gcmd += [flag, val]
        if args.dry_run:
            gcmd.append("--dry-run")
        run(gcmd)
        if not args.dry_run:
            glb = os.path.join(work, "model.glb")

    if args.dry_run:
        print("\n[dry-run] 切图和 3D 参数都正常。去掉 --dry-run 就会真提交。")
        return
    if not glb or not os.path.exists(glb):
        print("\n没有模型文件。两种走法：\n"
              "  1) 设 BUDDY_TOKEN 后重跑（走内置 3D）\n"
              "  2) 自己生成一个 glb，再用 --model 指定\n"
              "切好的三视图在：%s" % ref)
        return

    # ---- 3) 导入 + 渲染
    params = {"glb": glb, "out": os.path.join(work, "renders"),
              "blend": os.path.join(work, "model.blend"), "samples": args.samples,
              "character": args.name}
    if args.height:
        params["height"] = args.height
    if args.handoff_root:
        params["handoff_root"] = os.path.abspath(args.handoff_root)
    if args.no_handoff:
        params["handoff"] = False
    out = run([py, os.path.join(HERE, "blender_bridge.py"), "run",
               os.path.join(HERE, "stage1_import.py"), json.dumps(params, ensure_ascii=False)])
    if "STAGE1_IMPORT_ERROR" in out:
        raise SystemExit("导入失败，见上面的 trace")

    summary = {"work": work, "ref": ref, "model": glb,
               "renders": os.path.join(work, "renders"),
               "blend": params["blend"],
               "next": "看 renders/ 四视图确认像不像 → 阶段二 stage_rig"}
    print("\n" + json.dumps(summary, ensure_ascii=False, indent=2))
    print("\n[卡点] 先看四视图，确认比例/配色/服装对了，再进阶段二。")


if __name__ == "__main__":
    main()
