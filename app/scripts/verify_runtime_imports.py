# -*- coding: utf-8 -*-
"""把 runtime\\*.py 逐个**真的导入一遍**，抓"语法没错、一启动就炸"的错。

为什么必须有这个检查（血的教训）：
  2026-09-26 的代码审计里，有人把 asr_worker.py 中段的
  `import queue / threading / wave` 当成"重复导入"删掉了 —— 其实全文件只有那一份。
  `py_compile`（语法检查）**照样通过**，`build.ps1` 也通过（Rust 不管 Python），
  但 worker 一启动就 `NameError: name 'threading' is not defined`，
  整个转写 / 翻译 / 实时字幕全废。是靠真跑一遍 verify_bilingual_asr.py 才发现
  （现象只是"worker 提前退出"）。
  → 语法检查不够，**导入**才是"能不能起来"的最小验证。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_runtime_imports.py
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
RUNTIME = os.path.join(ROOT, "runtime")
PY = os.path.join(RUNTIME, "venv", "Scripts", "python.exe")

#: 导入会真的起副作用的模块（比如启动线程/读 stdin），跳过并说明原因
SKIP = {
    # 没有需要跳过的：asr_worker 顶层的 Recorder() 只建锁和 Event，不起线程。
}


def main():
    # 自己的输出也要钉 UTF-8：中文 Windows 的 stdout 默认 gbk，而本脚本最后那行
    # 带 ✅ 的总结在这种环境下会直接 UnicodeEncodeError ——
    # 2026-09-29 实跑踩到：**检查本身全过了，却因为打印总结而报错退出**。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    files = sorted(
        f for f in os.listdir(RUNTIME)
        if f.endswith(".py") and not f.startswith("_")
    )
    print(f"导入检查 {len(files)} 个模块（用 {PY}）")
    bad = []
    for f in files:
        if f in SKIP:
            print(f"  --   {f}（有意跳过：{SKIP[f]}）")
            continue
        # 每个模块单独一个进程：一个炸了不影响其它，也能给出干净的 traceback
        p = subprocess.run(
            [PY, "-c", f"import {f[:-3]}"],
            cwd=RUNTIME, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=300,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        )
        if p.returncode == 0:
            print(f"  OK   {f}")
        else:
            tail = (p.stderr or "").strip().splitlines()[-4:]
            print(f"  FAIL {f}")
            for line in tail:
                print("       | " + line[:160])
            bad.append((f, tail))

    print()
    if bad:
        print(f"{len(bad)} 个模块导入失败：")
        for f, _ in bad:
            print("  - " + f)
        return 1
    print("全部模块都能导入 ✅（语法检查查不出这一类问题，见文件头说明）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
