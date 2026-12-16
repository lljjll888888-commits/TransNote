# -*- coding: utf-8 -*-
"""死代码扫描：找出**定义了但全项目没人用**的函数/结构体/常量。

为什么需要它：Rust 编译器只会警告"私有项没人用"，`pub` 的一律不管 ——
而这个项目里 `pub` 满天飞（跨模块调用），于是像 `load_transcript_cues`
那种"定义了没人调"的函数能一直躺着（2026-09 清理时才发现）。
TS 那边 `tsc --noUnusedLocals` 能管局部变量，但**导出的**符号同样管不着。

做法（保守，只报高置信度的）：
  1. 从 .rs 里抽出顶层定义（pub 与否都抽），记录 `文件:行号`；
  2. 在**全项目**（rs/ts/tsx/py/ps1/mjs/cmd/md）里数这个名字出现次数；
  3. 只有"定义处之外 0 次"才报 —— 名字出现在注释/文档里也算引用（避免误报）。
  4. 额外排除：Tauri 命令（按字符串注册在 invoke_handler 里，名字必然出现）、
     `mod tests` 里的函数、`main`/`new`/`fmt` 这类约定名、被 `#[derive]` 用到的。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\audit_dead_code.py
  ... --all        # 连"只在测试/文档里出现"的也列出来，人工判断
"""
import argparse
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
REPO = os.path.dirname(ROOT)                                          # TransNote\
RS_DIR = os.path.join(ROOT, "src-tauri", "src")

SCAN_EXT = (".rs", ".ts", ".tsx", ".py", ".ps1", ".mjs", ".cmd", ".md", ".json", ".toml")
SKIP_DIRS = {"target", "node_modules", "dist", "__pycache__", "venv", ".git", "data"}

#: 这些名字是约定/框架要求的，不参与"没人用"判断
IGNORE = {
    "main", "new", "default", "fmt", "from", "into", "clone", "drop", "eq", "cmp",
    "serialize", "deserialize", "error", "init", "run", "start", "stop",
}

DEF_RE = re.compile(
    r"^(?P<pub>pub(?:\([^)]*\))?\s+)?"
    r"(?:async\s+|unsafe\s+|const\s+|extern\s+\"[^\"]*\"\s+)*"
    r"(?P<kind>fn|struct|enum|const|static|type|trait)\s+"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)",
)


def iter_files():
    for base, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f.endswith(SCAN_EXT):
                yield os.path.join(base, f)


WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="连只在注释/文档里出现的也列出来")
    a = ap.parse_args()

    # 一次遍历：读文件 + 统计每个文件里的**标识符出现次数**。
    # 为什么不"每个符号扫一遍全项目"：那是 O(符号数 × 文件数) 次正则扫描，
    # 在几百个符号上直接把脚本拖成分钟级（第一版就是这么慢的）。
    corpus = {}
    counts = {}       # path -> Counter(标识符)
    code_counts = {}  # 只算代码文件（.md 里的提及不算"被使用"）
    for p in iter_files():
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        corpus[p] = text
        c = {}
        for w in WORD_RE.findall(text):
            c[w] = c.get(w, 0) + 1
        counts[p] = c
        if not p.endswith(".md"):
            code_counts[p] = c

    def total_of(name, table):
        return sum(c.get(name, 0) for c in table.values())

    defs = defaultdict(list)  # name -> [(file, line, kind, pub)]
    for base, _dirs, files in os.walk(RS_DIR):
        for f in files:
            if not f.endswith(".rs"):
                continue
            p = os.path.join(base, f)
            for i, line in enumerate(corpus.get(p, "").splitlines(), 1):
                m = DEF_RE.match(line)
                if not m:
                    continue
                name = m.group("name")
                if name in IGNORE:
                    continue
                defs[name].append((p, i, m.group("kind"), bool(m.group("pub"))))

    dead, doc_only = [], []
    for name, places in sorted(defs.items()):
        uses = total_of(name, counts) - len(places)
        uses_code = total_of(name, code_counts) - len(places)
        if uses <= 0:
            dead.append((name, places))
        elif uses_code <= 0:
            doc_only.append((name, places, uses))

    def show(items, title):
        print(f"\n=== {title}（{len(items)} 项）===")
        for item in items:
            name, places = item[0], item[1]
            kind, pub = places[0][2], places[0][3]
            loc = "、".join(f"{os.path.relpath(p, REPO)}:{i}" for p, i, _k, _pb in places[:3])
            extra = f"（只在文档/注释里出现 {item[2]} 次）" if len(item) > 2 else ""
            print(f"  {kind:6} {'pub ' if pub else '    '}{name:36} {loc}{extra}")

    show(dead, "全项目零引用（高置信度死代码）")
    if a.all:
        show(doc_only, "只在文档/注释里出现（可能是遗留说明）")
    print("\n提示：Tauri 命令按字符串注册，天然会有引用；测试里用到的也算引用，")
    print("      所以这里只列**真的一次都没被提到**的。改动前仍要人工确认一次。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
