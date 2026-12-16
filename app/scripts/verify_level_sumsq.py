# -*- coding: utf-8 -*-
"""验 `_level_add` 里 `np.dot(a, a)`（int16）会不会静默溢出。

背景：审计时为了省一次 float64 复制，把
    np.dot(a.astype(np.float64), a.astype(np.float64))
改成
    np.dot(a, a)              # a 是 int16
并在注释里写"直接 int64 累加即可"。但 numpy 的 dot **不会**自动升到 int64：
整型 dot 的输出类型就是输入类型，于是 4800 个 32767² 直接溢出回 int16。
电平条（live_level 的 rms）就是靠这个 sumsq 算的。

用法：app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_level_sumsq.py
"""
import sys

import numpy as np

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except AttributeError:
        pass

    rng = np.random.default_rng(7)
    #: 一块 100ms @48kHz 的"有声音"数据（幅度 ±8000，接近说话电平）
    a = (rng.normal(0, 3000, 4800)).astype(np.int16)

    exact = float(np.dot(a.astype(np.float64), a.astype(np.float64)))
    fast = float(np.dot(a, a))
    good = float(np.multiply(a, a, dtype=np.int64).sum())
    rms_exact = (exact / a.size) ** 0.5
    rms_fast = (fast / a.size) ** 0.5 if fast >= 0 else float("nan")
    rms_good = (good / a.size) ** 0.5

    print(f"块大小 {a.size} 采样，幅度 ±{int(np.abs(a).max())}")
    print(f"  float64 点积        = {exact:.0f}  → rms {rms_exact:.1f}（基准）")
    print(f"  np.dot(a, a) int16  = {fast:.0f}  → rms {rms_fast:.1f}（**溢出**）")
    print(f"  multiply(int64).sum = {good:.0f}  → rms {rms_good:.1f}（现在用的写法）")

    check(fast != exact, "抓得到 np.dot(a,a) 会溢出（这条就是当初被漏掉的坑）")
    check(good == exact, "multiply(int64).sum 与 float64 基准完全一致")
    check(abs(rms_good - rms_exact) < 1e-9, "rms 与基准一致")

    # 极端情况：满幅方波（int16 溢出最严重的样子）
    b = np.full(4800, 32767, dtype=np.int16)
    print(f"满幅方波：float64={float(np.dot(b.astype(np.float64), b.astype(np.float64))):.0f} "
          f"int16={float(np.dot(b, b)):.0f} "
          f"multiply(int64)={float(np.multiply(b, b, dtype=np.int64).sum()):.0f}")
    check(float(np.multiply(b, b, dtype=np.int64).sum()) > 0, "满幅输入的 sumsq 为正且不溢出")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败 —— np.dot(int16, int16) 会溢出，必须升 dtype：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（int16 点积没有溢出）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
