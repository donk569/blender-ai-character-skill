"""把一串渲染帧合成循环 GIF（系统 Python + Pillow 跑，不在 Blender 里跑）。

用法
----
    python frames_to_gif.py <帧目录> <输出.gif> [--duration 60] [--size 420]

帧按文件名排序；目录里若同时有多个动作，会被合成一条（调用方负责分目录）。
"""

import argparse
import glob
import os
import sys

try:
    from PIL import Image
except ImportError:
    sys.exit("需要 Pillow：pip install pillow")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("frames_dir")
    ap.add_argument("out")
    ap.add_argument("--duration", type=int, default=60, help="每帧毫秒")
    ap.add_argument("--size", type=int, default=420, help="长边像素")
    ap.add_argument("--pattern", default="*.png")
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(args.frames_dir, args.pattern)))
    if not files:
        sys.exit("没有帧：%s" % args.frames_dir)

    imgs = []
    for f in files:
        im = Image.open(f).convert("RGB")
        im.thumbnail((args.size, args.size), Image.LANCZOS)
        imgs.append(im)

    w = max(i.width for i in imgs)
    h = max(i.height for i in imgs)
    canvas = [(w, h), ]
    fixed = []
    for im in imgs:
        if im.size != (w, h):
            bg = Image.new("RGB", (w, h), (24, 26, 32))
            bg.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
            fixed.append(bg)
        else:
            fixed.append(im)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    fixed[0].save(args.out, save_all=True, append_images=fixed[1:],
                  duration=args.duration, loop=0, optimize=True)
    print("gif: %s (%d 帧, %d KB)" % (args.out, len(fixed), os.path.getsize(args.out) // 1024))


if __name__ == "__main__":
    main()
