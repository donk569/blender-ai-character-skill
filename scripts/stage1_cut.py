"""阶段一 · 切图：把一张三视图合成图切成 front / side / back 三张单图。

用法
----
    python stage1_cut.py 三视图.png --out ref/
    python stage1_cut.py front.png side.png back.png --out ref/
    python stage1_cut.py 单张图.png --out ref/          # 只有一张时只产出 front.png

为什么不按固定百分比切
----------------------
不同来源的三视图排版差异很大（有的等宽、有的留白不均、有的带标题栏）。
这里按「竖直空白列」找分隔，只有在找不到 2 条以上空白带时才退化成三等分。

输出
----
    ref/front.png  ref/side.png  ref/back.png
    ref/cut_report.json     每块的尺寸、非背景像素占比、切分方式
"""

import argparse
import json
import os
import sys

try:
    from PIL import Image
except ImportError:
    sys.exit("需要 Pillow：pip install pillow")


def _bg_color(im, patch=10):
    """用四角小块的中位数估计背景色"""
    w, h = im.size
    px = im.load()
    samples = []
    for (x0, y0) in ((0, 0), (w - patch, 0), (0, h - patch), (w - patch, h - patch)):
        for y in range(y0, min(y0 + patch, h), 2):
            for x in range(x0, min(x0 + patch, w), 2):
                samples.append(px[x, y])
    if not samples:
        return (255, 255, 255)
    return tuple(sorted(s[c] for s in samples)[len(samples) // 2] for c in range(3))


def _column_ink(im, bg, tol=18):
    """每列有多少比例的像素明显偏离背景"""
    w, h = im.size
    small = im.resize((w, min(h, 400)), Image.BILINEAR)
    sw, sh = small.size
    px = small.load()
    ink = []
    for x in range(sw):
        n = 0
        for y in range(sh):
            r, g, b = px[x, y][:3]
            if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > tol * 3:
                n += 1
        ink.append(n / sh)
    return ink, sw


def _segments(ink, min_cover=0.004, min_gap=0.012):
    """把有内容的列合并成段，返回 [(start, end), ...]（归一化 0~1）"""
    n = len(ink)
    filled = [v > min_cover for v in ink]
    segs, start = [], None
    gap = 0
    min_gap_px = max(2, int(n * min_gap))
    for i, f in enumerate(filled):
        if f:
            if start is None:
                start = i
            gap = 0
        else:
            if start is not None:
                gap += 1
                if gap >= min_gap_px:
                    segs.append((start, i - gap))
                    start = None
    if start is not None:
        segs.append((start, n - 1))
    return [(s / n, (e + 1) / n) for s, e in segs if (e - s) > n * 0.02]


def _group_to_n(segs, n=3):
    """段数多于 n 时按「离等分中心最近」合并；少于 n 时返回原样"""
    if len(segs) <= n:
        return segs
    centres = [(i + 0.5) / n for i in range(n)]
    buckets = [[] for _ in range(n)]
    for s in segs:
        c = (s[0] + s[1]) / 2
        j = min(range(n), key=lambda k: abs(c - centres[k]))
        buckets[j].append(s)
    out = []
    for b in buckets:
        if b:
            out.append((min(x[0] for x in b), max(x[1] for x in b)))
    return out


def _row_ink(im, bg, tol=18):
    w, h = im.size
    small = im.resize((min(w, 300), h), Image.BILINEAR)
    sw, sh = small.size
    px = small.load()
    out = []
    for y in range(sh):
        n = 0
        for x in range(sw):
            r, g, b = px[x, y][:3]
            if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > tol * 3:
                n += 1
        out.append(n / sw)
    return out


def _trim_bottom_label(im, bg):
    """切掉底部说明文字（"Front" / "Side" 之类）。

    三视图排版常在脚下写标签，图生 3D 会把它当成物体的一部分。
    做法：在下方区域找「最后一条足够宽的空白横带」，它下面如果只剩一行矮文字
    （高度 < 15% 图高），就把整条切掉。
    """
    rows = _row_ink(im, bg)
    n = len(rows)
    blank = [r < 0.01 for r in rows]
    min_gap = max(3, int(n * 0.012))

    runs = []
    y = int(n * 0.5)
    while y < n:
        if blank[y]:
            s = y
            while y < n and blank[y]:
                y += 1
            if y - s >= min_gap:
                runs.append((s, y))
        else:
            y += 1

    # 从最靠下的空白带往上找：下面必须还有内容（标签），且那部分够矮
    for s, e in reversed(runs):
        below = rows[e:]
        if len(below) < 2:
            continue
        if sum(below) / len(below) < 0.004:
            continue
        if (n - e) > n * 0.15:
            continue
        return im.crop((0, 0, im.size[0], s))
    return im


def cut_sheet(path, out_dir, n=3):
    im = Image.open(path).convert("RGB")
    bg = _bg_color(im)
    h0 = im.size[1]
    im = _trim_bottom_label(im, bg)
    W, H = im.size
    ink, sw = _column_ink(im, bg)

    # 用「列覆盖阈值」扫一遍：三视图之间可能被飘带、尾巴、地面阴影连住，
    # 固定阈值切不开，抬高阈值才能把它们断开。取第一个刚好切出 n 段的结果。
    trials = []
    segs, method = None, "equal_thirds"
    for cover in (0.004, 0.008, 0.012, 0.018, 0.025, 0.035, 0.05):
        s = _segments(ink, min_cover=cover)
        trials.append({"cover": cover, "segments": len(s)})
        if len(s) == n:
            segs, method = s, "gaps(cover=%.3f)" % cover
            break
        if len(s) > n and segs is None:
            segs, method = _group_to_n(s, n), "gaps_merged(cover=%.3f)" % cover
            if len(segs) == n:
                break

    if segs is None or len(segs) < n:
        segs = [(i / n, (i + 1) / n) for i in range(n)]
        method = "equal_thirds"

    names = ["front", "side", "back"][:len(segs)]
    os.makedirs(out_dir, exist_ok=True)
    report = {"source": os.path.abspath(path), "size": [W, H],
              "origin_height": h0, "trimmed_bottom_px": h0 - H,
              "background": list(bg), "method": method, "trials": trials, "views": []}
    for name, (x0, x1) in zip(names, segs):
        pad = int(W * 0.01)
        box = (max(0, int(x0 * W) - pad), 0, min(W, int(x1 * W) + pad), H)
        crop = im.crop(box)
        dst = os.path.join(out_dir, name + ".png")
        crop.save(dst)
        report["views"].append({
            "name": name, "path": os.path.abspath(dst),
            "size": list(crop.size), "box": list(box),
        })
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("images", nargs="+")
    ap.add_argument("--out", default="ref")
    ap.add_argument("--views", type=int, default=3)
    args = ap.parse_args()

    if len(args.images) >= 2:
        os.makedirs(args.out, exist_ok=True)
        names = ["front", "side", "back"]
        views = []
        for i, src in enumerate(args.images[:3]):
            im = Image.open(src).convert("RGB")
            dst = os.path.join(args.out, names[i] + ".png")
            im.save(dst)
            views.append({"name": names[i], "path": os.path.abspath(dst), "size": list(im.size)})
        report = {"source": "multi", "method": "given_separately", "views": views}
    else:
        report = cut_sheet(args.images[0], args.out, n=args.views)

    rp = os.path.join(args.out, "cut_report.json")
    with open(rp, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if len(report["views"]) < 2:
        print("\n[提醒] 只切出 1 张。如果原图确实是三视图，用 equal_thirds 兜底："
              "\n        python stage1_cut.py 图.png --out ref/ --views 3", file=sys.stderr)


if __name__ == "__main__":
    main()
