# -*- coding: utf-8 -*-
"""麦克风列表自查：把"系统里真实存在的输入设备"和"程序给设置页的列表"并排打出来。

为什么需要（用户 2026-10-03 报"检测不到我耳机的麦克风"）：
设备列表有两层过滤（PortAudio 的 hostapi + 我们自己的去重/丢垃圾规则），
用户看到"列表里没有我的耳机"时，必须能一眼分清是哪种情况：

  · 系统里根本没有这个输入设备（耳机只在 A2DP/音乐模式、没切到免提通话模式；
    或者驱动没装）→ 不是程序的问题；
  · 系统里有、但被程序过滤掉了 → 是程序的问题，这份输出里会写明"跳过的原因"。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_mic_list.py
  ... --json     # 只输出程序给界面的那份列表（便于脚本断言）

退出码：0 = 列表里至少有 1 个可用设备；2 = 一个都没有（录音必然失败）。
"""
import argparse
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
sys.path.insert(0, os.path.join(ROOT, "runtime"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="只打印程序给界面的列表（JSON）")
    a = ap.parse_args()

    import asr_worker  # noqa: E402  （放在 sys.path 补好之后）

    # 借 worker 的 emitter 收一份它真正发给界面的数据
    captured = {}
    orig_emit = asr_worker.emit

    def fake_emit(obj):
        captured.update(obj)

    asr_worker.emit = fake_emit
    try:
        asr_worker.handle_audio_devices({"id": "probe"})
    finally:
        asr_worker.emit = orig_emit

    if a.json:
        import json
        print(json.dumps(captured, ensure_ascii=False, indent=2))
        return 0 if captured.get("devices") else 2

    import sounddevice as sd
    apis = sd.query_hostapis()
    devs = sd.query_devices()

    print("=" * 78)
    print("① 系统里所有【输入】设备（PortAudio 原始列表，未经过滤）")
    print("=" * 78)
    n_raw = 0
    for i, d in enumerate(devs):
        if d["max_input_channels"] > 0:
            n_raw += 1
            print(f"  [{i:2d}] {d['name'][:44]:44s} {apis[d['hostapi']]['name']:16s} "
                  f"ch={d['max_input_channels']} sr={int(d['default_samplerate'])}")
    print(f"  共 {n_raw} 条（同一支麦克风在不同 hostapi 下会各占一条）")

    print()
    print("=" * 78)
    print("② 程序给设置页的列表（去重 + 丢垃圾之后）")
    print("=" * 78)
    for d in captured.get("devices", []):
        print(f"  idx={d['index']:2d} {d['name'][:44]:44s} {d['hostapi']:16s} "
              f"ch={d['channels']} sr={d['default_samplerate']}")
    print(f"  默认设备 index = {captured.get('default_index')}")

    print()
    print("=" * 78)
    print("③ 怎么判断'我的耳机麦克风'")
    print("=" * 78)
    print("  · 如果 ① 里有你的耳机（常见关键字：耳机 / Headset / 免提 / Hands-Free /")
    print("    bthhfenum / Bluetooth），而 ② 里没有 → 是程序过滤掉了，把这份输出发给作者；")
    print("  · 如果 ① 里也没有 → 系统层面就没有这个输入设备：")
    print("      - 蓝牙耳机默认是「音乐(A2DP)」模式，**这个模式下没有麦克风**；")
    print("        只有在 App 打开麦克风时系统才切到「免提(Hands-Free)」模式 ——")
    print("        可以先用 Windows「录音机」App 试一句，看它能不能录到耳机麦克风；")
    print("      - 检查 设置 → 系统 → 声音 → 输入 里是否启用；")
    print("      - 隐私和安全性 → 麦克风 → 允许桌面应用访问。")

    devices = captured.get("devices", [])
    if not devices:
        print("\n结论：列表是空的，录音一定失败 ❌")
        return 2
    print(f"\n结论：{len(devices)} 个可用设备 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
