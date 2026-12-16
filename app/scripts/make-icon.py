#!/usr/bin/env python
"""把一张方形/近方形的图片做成 Windows 多尺寸图标（用户 2026-09 换图标时用）。

用法（在项目根目录）：
    app\runtime\venv\Scripts\python.exe app\scripts\make-icon.py <源图片> [--bg R,G,B]

做三件事：
  1. 非正方形时按四角均值颜色补成正方形（避免出现黑边或拉伸变形）；
  2. 生成 app/src-tauri/icons/icon.ico（16/24/32/48/64/128/256 七个尺寸，Windows 用）；
  3. 生成 app/src-tauri/icons/icon.png（1024，其它平台/文档用）。

依赖 Pillow（仅打包图标时需要，不是运行时依赖）：
    app\runtime\venv\Scripts\python.exe -m pip install pillow
"""
import argparse
import os
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ICON_DIR = os.path.join(ROOT, "app", "src-tauri", "icons")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("source", help="源图片路径")
    ap.add_argument("--bg", help="补边颜色 R,G,B（默认取四角均值）")
    args = ap.parse_args()

    if not os.path.isfile(args.source):
        print(f"找不到源图片：{args.source}")
        return 1

    im = Image.open(args.source).convert("RGBA")
    w, h = im.size
    if args.bg:
        bg = tuple(int(x) for x in args.bg.split(",")) + (255,)
    else:
        corners = [im.getpixel(p) for p in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]]
        bg = tuple(sum(c[i] for c in corners) // 4 for i in range(3)) + (255,)
    print(f"源图 {w}x{h}，补边颜色 {bg[:3]}")

    side = max(w, h)
    sq = Image.new("RGBA", (side, side), bg)
    sq.paste(im, ((side - w) // 2, (side - h) // 2), im)
    if (w, h) != (side, side):
        print(f"已补成正方形 {side}x{side}")

    os.makedirs(ICON_DIR, exist_ok=True)
    ico = os.path.join(ICON_DIR, "icon.ico")
    png = os.path.join(ICON_DIR, "icon.png")
    sq.resize((256, 256), Image.LANCZOS).save(
        ico, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    )
    sq.resize((1024, 1024), Image.LANCZOS).save(png, "PNG")
    print(f"已写 {ico}（{os.path.getsize(ico)} 字节）")
    print(f"已写 {png}（{os.path.getsize(png)} 字节）")
    print("提示：图标换完要重新构建（app\\scripts\\build.ps1）；Tauri 的 exe 图标由")
    print("      tauri-build 在构建时嵌入，若没变化就删掉 target\\release\\build\\transnote-app-* 再构建。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
