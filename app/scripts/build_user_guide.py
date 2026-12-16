# -*- coding: utf-8 -*-
"""把 app/docs/使用说明/使用说明.src.html 合成为**单文件**「使用说明.html」（图片内嵌成 data URI）。

为什么单文件：用户双击就能用浏览器打开，不会因为少拷一个 img 文件夹而全是破图；
卸载时安装程序也只需要删一个文件（installer.nsi 删 $INSTDIR\\TransNote\\*.html）。

用法：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\build_user_guide.py <输出文件路径>
make-installer.ps1 会自动调用。

自检（失败就非零退出，打包随之失败）：
  · 原稿里引用的每张图都存在，且全部被替换成 data URI（不能留下相对路径 → 包里就是破图）；
  · 原稿里没有不该公开的东西（本机路径、Key 样式的字符串）。
"""
import base64
import os
import re
import sys

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(APP, "docs", "使用说明")
SRC = os.path.join(SRC_DIR, "使用说明.src.html")
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    out = sys.argv[1]
    html = open(SRC, encoding="utf-8").read()

    missing = []

    def inline(m: re.Match) -> str:
        rel = m.group(1)
        path = os.path.join(SRC_DIR, rel.replace("/", os.sep))
        ext = os.path.splitext(path)[1].lower()
        if not os.path.isfile(path) or ext not in MIME:
            missing.append(rel)
            return m.group(0)
        data = base64.b64encode(open(path, "rb").read()).decode("ascii")
        return f'src="data:{MIME[ext]};base64,{data}"'

    html = re.sub(r'src="(img/[^"]+)"', inline, html)
    if missing:
        print("缺图：", ", ".join(missing))
        return 1
    if re.search(r'src="(?!data:)[^"]+"', html):
        print("还有没内嵌的外部引用（包里会是破图）")
        return 1
    for bad in (r"\bsk-[A-Za-z0-9]{16,}", r"C:\\Users\\"):
        if re.search(bad, html, re.I):
            print(f"说明里出现了不该公开的内容：{bad}")
            return 1

    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    print(f"使用说明已生成：{out}（{os.path.getsize(out) // 1024} KB，{html.count('data:image/')} 张图）")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
