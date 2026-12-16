# -*- coding: utf-8 -*-
"""前端的"没人用的导出"扫描（tsc 的 noUnusedLocals **看不见** export）。

为什么需要：`npx tsc --noEmit --noUnusedLocals` 只报"文件内部定义了没用"，
导出的东西它一律认为"可能给别人用"。于是删掉所有调用点之后，
函数/类型会安静地留在那里（死代码），谁也不知道还能不能删。

做法：把 src 下所有 .ts/.tsx 里 `export` 出来的名字收集起来，再在每个文件里
去掉定义行以后数名字出现次数；只出现一次（就是定义本身）也没被 import 过 → 报告。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\audit_ts_exports.py
"""
import os
import re
import sys

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")

#: 有意保留、允许"零引用"的导出（每条都要写原因，否则就成了藏死代码的垃圾桶）
ALLOW = {
    # 给外部/未来用，且是公开类型面的一部分
    "PlayerCue": "播放器组件的公开 props 类型（App 会 import 类型）",
}


def collect(files):
    defs = []          # (file, name, kind)
    for f in files:
        text = open(os.path.join(SRC, f), encoding="utf-8").read()
        for m in re.finditer(
            r"^export\s+(?:default\s+)?(?:async\s+)?"
            r"(function|const|let|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
            text, re.M,
        ):
            defs.append((f, m.group(2), m.group(1)))
        # export { a, b as c };
        for m in re.finditer(r"^export\s*\{([^}]*)\}", text, re.M):
            for part in m.group(1).split(","):
                part = part.strip()
                if not part:
                    continue
                name = part.split(" as ")[-1].strip()
                if name:
                    defs.append((f, name, "re-export"))
    return defs


def main():
    files = sorted(f for f in os.listdir(SRC) if f.endswith((".ts", ".tsx")))
    texts = {f: open(os.path.join(SRC, f), encoding="utf-8").read() for f in files}
    defs = collect(files)

    dead = []
    for f, name, kind in defs:
        hits = 0
        for g, text in texts.items():
            hits += len(re.findall(r"\b" + re.escape(name) + r"\b", text))
        # 定义本身占 1 次；类型/接口被 import 也算命中
        if hits <= 1 and name not in ALLOW:
            dead.append((f, name, kind))

    print(f"扫描 {len(files)} 个文件，导出 {len(defs)} 个")
    if not dead:
        print("没有零引用的导出 ✅")
        return 0
    print(f"零引用的导出 {len(dead)} 个：")
    for f, name, kind in dead:
        print(f"  - {f}: {kind} {name}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
