# -*- coding: utf-8 -*-
"""把**渲染出来的**字面量 Markdown 星号换成中文引号（界面不渲染 Markdown）。

只动 JSX 正文（跳过注释和 JSDoc，那些是给开发者看的，`**加粗**` 在编辑器里是正常写法）。
用户 2026-09:设置页/内容页里直接显示 `**……**` 很扎眼，之前手工改过几次还漏。

用法：app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\fix_ui_markdown.py [--apply]
不带 --apply 只报告。
"""
import argparse
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAIR = re.compile(r"\*\*(.+?)\*\*")


def is_comment(line: str) -> bool:
    s = line.lstrip()
    # 注意 `{/* ... */}` 是 JSX 注释，**不会渲染**，不用改（改了反而动了开发者注释）
    return s.startswith("//") or s.startswith("*") or s.startswith("/*") or s.startswith("{/*")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    files = sorted(glob.glob(os.path.join(ROOT, "src", "*.tsx"))) + sorted(
        glob.glob(os.path.join(ROOT, "src", "*.ts"))
    )
    total = 0
    for p in files:
        with open(p, encoding="utf-8") as f:
            lines = f.readlines()
        changed = False
        for i, line in enumerate(lines):
            if "**" not in line or is_comment(line):
                continue
            new = PAIR.sub(lambda m: "「" + m.group(1) + "」", line)
            if new != line:
                total += 1
                print(f"{os.path.basename(p)}:{i + 1}: {line.strip()[:90]}")
                if a.apply:
                    lines[i] = new
                changed = True
        if a.apply and changed:
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.writelines(lines)
    print(f"\n{'已修改' if a.apply else '将修改'} {total} 处")
    if not a.apply and total:
        print("加 --apply 真的改。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
