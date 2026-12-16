# -*- coding: utf-8 -*-
"""验麦克风电平的上报频率与"静音秒数"（用户 2026-09-27 要求刷新率提到 60 帧）。

背景：
  * 原来 `_level_pump()` 固定**每秒**发一条 `live_level`，界面上的电平条自然一秒跳一下。
  * 用户要求"刷新率提高到 60 帧"。真正的 60fps 由前端 requestAnimationFrame 平滑补出
    （见 src/RecordFooter.tsx）；后端要做的只是**把数据喂密**（100ms 一次，10Hz）——
    音频回调本身就是 ~100ms 一块，发得再密也只是重复同一个数。
  * 顺带把"连续没声音多少秒"改成**后端按真实时间算**（`silent_sec`）：
    原来前端把"收到几条 live_level"当秒数，间隔一改就会差 10 倍。

这个脚本用合成 PCM 驱动 `Recorder._level_add()`，真跑一遍 `_level_pump()` 线程，
断言频率与静音秒数。不需要麦克风。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_level_pump.py
"""
import os
import sys
import threading
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "runtime"))

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def chunk(rms_target, frames=4800, seed=0):
    """造一块 100ms 的 int16 PCM，幅度约等于指定的 rms"""
    rng = np.random.default_rng(seed)
    a = rng.normal(0, max(1.0, rms_target), frames)
    return np.clip(a, -32768, 32767).astype(np.int16).tobytes()


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    import asr_worker

    msgs = []
    asr_worker.emit = lambda m: msgs.append(m)   # 截获协议消息（不再打 stdout）

    r = asr_worker.Recorder()
    print(f"上报间隔 LEVEL_EMIT_INTERVAL = {asr_worker.LEVEL_EMIT_INTERVAL}s，"
          f"静音阈值 SILENT_RMS = {asr_worker.SILENT_RMS}")

    pump = threading.Thread(target=r._level_pump, daemon=True)
    pump.start()

    print("\n① 连续说话 1 秒：应当发 ~10 条（不是 1 条），且 silent_sec 一直是 0")
    t0 = time.time()
    while time.time() - t0 < 1.0:
        r._level_add(chunk(3000, seed=int(time.time() * 1000) % 997))
        time.sleep(0.1)
    loud = [m for m in msgs if m.get("type") == "live_level"]
    n1 = len(loud)
    print(f"     1 秒内收到 {n1} 条 live_level（旧的 1Hz 实现只有 1 条）")
    check(n1 >= 8, f"频率提到 ≥8Hz（实得 {n1}）")
    check(all(m.get("silent_sec") == 0 for m in loud), "有声音时 silent_sec 保持 0")
    check(all(m.get("rms", 0) > asr_worker.SILENT_RMS for m in loud),
          f"rms 正常上报（最后一条 {loud[-1].get('rms') if loud else '—'}）")

    print("\n② 随后完全静音 0.6 秒：silent_sec 应当**按真实秒数**增长（不是按条数）")
    msgs.clear()
    t0 = time.time()
    while time.time() - t0 < 0.6:
        r._level_add(chunk(2, seed=1))
        time.sleep(0.1)
    quiet = [m for m in msgs if m.get("type") == "live_level"]
    last = quiet[-1].get("silent_sec") if quiet else None
    print(f"     静音 0.6 秒 → 最后一条 silent_sec = {last}（收到 {len(quiet)} 条）")
    check(last is not None and 0.3 <= last <= 0.9,
          f"silent_sec 与真实时间一致（0.6 秒左右，实得 {last}）")
    check(len(quiet) >= 4, f"静音期间照样上报（不然电平条会僵住，实得 {len(quiet)} 条）")

    print("\n③ 恢复说话：silent_sec 立刻回到 0")
    msgs.clear()
    t0 = time.time()
    while time.time() - t0 < 0.3:
        r._level_add(chunk(3000, seed=7))
        time.sleep(0.1)
    back = [m for m in msgs if m.get("type") == "live_level"]
    print(f"     恢复后最后一条 silent_sec = {back[-1].get('silent_sec') if back else '—'}")
    check(bool(back) and back[-1].get("silent_sec") == 0, "silent_sec 归零")

    print("\n④ 没有数据时不上报（暂停 / 还没开始）")
    msgs.clear()
    time.sleep(0.35)
    check(not [m for m in msgs if m.get("type") == "live_level"],
          "无数据期间一条都不发（避免误报「没声音」）")

    r._stop.set()
    pump.join(timeout=2)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（电平上报 ~10Hz 且静音秒数按真实时间）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
